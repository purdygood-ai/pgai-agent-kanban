#!/usr/bin/env bash
# upgrade.sh — Upgrade an existing pgai-agent-kanban installation.
#
# This is the UPGRADE path only.  If the target is NOT an existing kanban
# installation, upgrade.sh refuses and directs the operator to install.sh.
#
# TWO-PHASE UPGRADE ARCHITECTURE
# --------------------------------
# When invoked WITHOUT --phase2 (the normal operator invocation), this script
# acts as the PHASE 1 BOOTSTRAP: it parses args, validates the dev tree,
# applies the no-argument forward-only check (see VERSION below), creates
# the pre-upgrade backup tarball, probes the dev-tree's upgrade.sh
# (bash -n syntax check and --phase2 support check), then hands off execution
# via exec to <dev_tree>/team/scripts/upgrade.sh with --phase2 and the
# versioned protocol flags.  Phase 1 performs NO deposit, NO config changes,
# and NO crontab work — it is a small, stable bootstrap that changes rarely.
#
# PHASE 2 (the actual upgrade — deposit, state preservation, crontab,
# destination-keyed migrations, VERSION stamp) runs inside the DEV TREE's
# upgrade.sh, which executes with full knowledge of the version being
# installed. Before the VERSION stamp, phase 2 applies every
# scripts/migrations/migrate_vX.Y.Z_to_vA.B.C.sh script whose destination
# version falls in (installed, target] via the SOURCE TREE's
# team/scripts/migrations/run-migrations.sh (the runner and migrations being
# deposited, never the installed copies) — see scripts/migrations/README.md
# for the selection rule and contract. VERSION is stamped only when they all
# pass: a failed migration exits non-zero with VERSION still naming the old
# version, so re-running the same upgrade runs that migration again.
#
# PARTIAL DEPOSIT STOPS THE RUN: when any managed item that differs is left
# undeposited — no TTY and no --force, or the operator answers N or q at a
# prompt — phase 2 stops before the scheduler hooks, the VERSION stamp and
# the migrations, lists the skipped items, and exits non-zero with the
# --force re-run command, saying what that re-run overwrites and moves aside.
# VERSION keeps the old version, so the re-run selects every migration from
# it. A managed directory whose every shipped file is already identical in
# place counts as current, not as differing.
#
# OVERWRITTEN FILES ARE NAMED: every installed file a deposit replaced while
# it differed from the shipped copy (with --force, or after a y/a answer) is
# listed, one kanban-root-relative path per line, in
# logs/upgrade-<UTC timestamp>-overwritten.txt, and the summary prints an
# "Overwritten:" line with the count, the list and the pre-upgrade tarball
# holding the old copies ("Overwritten: none", and no list, when no installed
# file differed).
#
# RUNNING WAKES ARE NAMED: just before the deposit, phase 2 reads the wake
# locks of the install (pgai_lock_held_wake_locks, from the source tree's own
# lib/lock_provenance.sh). For each project whose locks/repo-wake-<project>.lock
# is held by a live wake chain (op=wake-chain:<project>) it prints one
# warning on stderr naming the project, the task and the pid, and the
# halt-global.sh command for a quiet install, then goes on: it never stops,
# waits or asks because of a running wake, and takes or changes no lock. A
# lock held by another operation, a wake-batch-* lock alone and a lock whose
# holder has ended are not named; a lock file that cannot be read names its
# project alone.
#
# If the dev-tree script fails the bash -n probe or lacks --phase2 support,
# phase 1 fails loud with the manual-bootstrap instruction (cp + retry) and
# exits non-zero before depositing anything.
#
# Phase 2 likewise refuses, before depositing anything, a source tree that
# has no team/scripts/lib/version_stamp.sh (the helper that writes VERSION).
#
# Usage:
#   upgrade.sh [VERSION] [OPTIONS]
#
# VERSION (optional, forward-only):
#   A positional git tag to upgrade TO (e.g. "v2.2.0" or "ai_v2.2.0"; the
#   internal branch-prefix form is tolerated and normalized). When given,
#   upgrade.sh resolves the tag via the SAME shared team/scripts/lib/
#   version_resolve.sh mechanism install.sh's version-targeted install uses,
#   lays the upgrade down from that tag's clean detached-worktree tree, and
#   enforces a FORWARD-ONLY rule: the resolved target must be STRICTLY NEWER
#   (semver-aware) than the live install's committed VERSION file, or the
#   upgrade is refused before anything is deposited.
#     - Target == installed version: refused; message points to
#       `install.sh --force` as the repair path for a clean re-lay, and,
#       when --add-claude-agents or --add-codex-agents was passed, to
#       scripts/install-agents.sh, which deploys the installed version's
#       agent files without one.
#     - Target <  installed version: refused; message points to a fresh
#       install (`install.sh <VERSION>`) as the sanctioned downgrade path —
#       install.sh lays down everything from scratch and may go backwards.
#   There is no --force override for direction: --force only controls
#   per-file overwrite prompts during deposit, never which way time moves.
#   Omit VERSION to upgrade using whatever the dev tree currently has
#   checked out (the default path). The forward-only rule then takes its
#   no-argument form: the dev tree's version (its committed VERSION file,
#   or else `git describe` against the release tag pattern) must not be
#   OLDER than the installed VERSION, or the upgrade is refused before the
#   backup and before anything is deposited, naming both versions. An
#   EQUAL version is allowed (re-upgrading the same release). When either
#   version cannot be determined the run proceeds with a warning. Both
#   phases apply this check, so it holds even when the dev tree's own
#   upgrade.sh is an older release without it.
#
# OPTIONS:
#   --force                Overwrite changed managed files without prompting,
#                          a shipped file you edited included (the pre-upgrade
#                          tarball keeps the old copy; the summary's
#                          "Overwritten:" line names the list of them).
#                          Without it, a run that leaves any changed item
#                          undeposited stops before the VERSION stamp and
#                          migrations and exits non-zero (see PARTIAL DEPOSIT);
#                          with no terminal, only --force deposits a changed
#                          item. With it, orphaned files are also moved aside
#                          to retired/<UTC timestamp>/ (see ORPHAN SWEEP).
#   --no-backup           Skip the pre-upgrade backup (advanced; not recommended).
#   --wake-tier small|medium|large|none
#                          Rewrite the crontab's kanban-managed lines for this
#                          tier (other cron lines are kept; none = leave the
#                          crontab alone). When OMITTED, its tier is detected
#                          and reported only, and the crontab is left as it is
#                          unless the python3 the kanban jobs would run -- the
#                          first on their crontab PATH line with the root's
#                          shell-env sourced over it -- is older than 3.12:
#                          then a PATH line inside the managed block is
#                          repaired; otherwise the upgrade exits non-zero
#                          printing the command that fixes it.
#   --add-claude-agents    Deploy provider-agent wrappers to $CLAUDE_CONFIG_DIR/agents/
#                          (default ~/.claude/agents/).
#   --add-codex-agents     Deploy provider-agent wrappers to $CODEX_HOME/agents/
#                          (default ~/.codex/agents/).
#                          Either flag refreshes its provider even when
#                          kanban.cfg [providers] available does not list it,
#                          printing a notice that names the provider.
#   --add-claude-skills    After the deposit, install every skill in the staging
#                          directory into $CLAUDE_CONFIG_DIR/skills/ (default
#                          ~/.claude/skills/): runs
#                          scripts/install-skills.sh --provider claude --force.
#   --add-codex-skills     The same for $CODEX_HOME/skills/ (default
#                          ~/.codex/skills/; --provider codex).
#                          Like the agent flags, either one refreshes its
#                          provider even when kanban.cfg [providers] available
#                          does not list it, with a notice naming it.
#   --dev-tree PATH        Explicit path to dev tree (overrides kanban.cfg and env).
#   --stamp-version STRING Write STRING verbatim to VERSION; bypass git resolution
#                          and suppress divergence advisory.
#   --help, -h             Show this help.
#
# DEPRECATED OPTIONS (still accepted; emit a deprecation notice to stderr):
#   --crontab-tier small|medium|large|none   Use --wake-tier instead.
#
# INTERNAL (phase-2 re-exec only; do not pass by hand):
#   --phase2               Run as phase 2, the upgrade body; phase 1 passes it
#                          when it execs the dev tree's upgrade.sh.
#   --phase2-protocol N    Version of the phase-1/phase-2 handoff (phase 1
#                          passes 1); required with --phase2.
#   --kanban-root PATH     Kanban root phase 2 upgrades; required with --phase2.
#   --backup PATH          Pre-upgrade backup tarball phase 1 created (passed
#                          only when a backup was made).
#
# ENVIRONMENT:
#   PGAI_AGENT_KANBAN_ROOT_PATH   Kanban root (no default: when unset it is read from the
#                                 shell-env of the root this script is installed in)
#   PGAI_DEV_TREE_PATH            Dev tree path when --dev-tree is not given (else kanban.cfg
#                                 [paths] dev_tree_path; one of the three names the dev tree)
#   CLAUDE_CONFIG_DIR             Claude Code config dir (default: $HOME/.claude);
#                                 --add-claude-agents deploys to its agents/ subdirectory,
#                                 --add-claude-skills to its skills/ subdirectory
#
# PROTECTED SET (declared once here; never overwritten on upgrade):
#   Config files:   kanban.cfg, projects.cfg, secrets, shell-env, claude-env,
#                   pseudocron.env and each project's project.cfg
#   Install id:     .install-id, which names this install in the owner marker
#                   of each project temp folder it made (scripts/lib/temp.sh)
#   Projects dir:   projects/ (all per-project state: tasks, bugs, requirements,
#                   release-state, queues, release-notes). The one exception is
#                   each registered project's seeded intake templates -- see
#                   SEEDED INTAKE TEMPLATES below.
#   Crontab:        left untouched unless --wake-tier / --crontab-tier names a
#                   tier; then only its kanban-managed lines (the marked
#                   pgai-agent-kanban block and the template's own lines for
#                   this root) are rewritten and every other line is kept.
#                   Without a tier, the one exception is the managed block's
#                   PATH line when the python3 the kanban jobs would run --
#                   that line with the root's shell-env sourced over it -- is
#                   older than 3.12 (see "Crontab Python check")
#   pseudocron.cfg: never overwritten once it exists (it may be hand-tuned);
#                   the pseudocron hook reads its tier from the file's
#                   "# Tier:" header and is skipped when there is none
#   Agent wrappers: $CLAUDE_CONFIG_DIR/agents/ (default ~/.claude/agents/) and
#                   $CODEX_HOME/agents/ (default ~/.codex/agents/) (opt-in only; when --add-claude-agents /
#                   --add-codex-agents are NOT passed, the installed wrappers
#                   are left exactly as-is). Every upgrade still compares them,
#                   read-only, with the subagents/MANIFEST.txt wrappers it
#                   ships: each missing or differing one is warned by name,
#                   e.g. "Agent wrapper out of date: claude/coder.md (...) --
#                   refresh: <root>/scripts/upgrade.sh --add-claude-agents",
#                   and the summary says "current" when all match. A provider
#                   whose agents directory does not exist is neither compared
#                   nor created.
#   Provider skills: $CLAUDE_CONFIG_DIR/skills/ (default ~/.claude/skills/) and
#                   $CODEX_HOME/skills/ (default ~/.codex/skills/) (opt-in only; when --add-claude-skills /
#                   --add-codex-skills are NOT passed, nothing under them is
#                   written or created). Every upgrade still compares them,
#                   read-only, with the skills this tree ships under skills/:
#                   each missing or differing one is warned by name, e.g.
#                   "Skill out of date: claude/pgai-agent-kanban (...) --
#                   refresh: <root>/scripts/install-skills.sh --provider claude
#                   --force", and the summary says "current" when all match.
#                   A provider whose skills directory does not exist is
#                   neither compared nor created.
#   Operator skills: every skill under $KANBAN_ROOT/skills/<provider>/<name>/
#                   whose <name> this tree does not ship (see SKILL STAGING)
#   Example templates: *_example files are refreshed; the ACTIVE config they seed
#                      (e.g. kanban.cfg, claude-env) is preserved
#   Runtime dirs:   logs/, locks/ — ensure-if-missing; never deleted
#
# NOTE: claude-env is create-if-absent on upgrade (seeded from the freshly
#   refreshed claude-env_example when no live claude-env exists yet — e.g. an
#   install upgrading from before the file was introduced) but, like every
#   other file in the protected set, never overwritten once it exists.
#
# SEEDED INTAKE TEMPLATES (refreshed, not protected):
#   Phase 2 refreshes every registered project's bugs/templates/BUG-TEMPLATE.md,
#   priority/templates/PRIORITY-TEMPLATE.md and
#   requirements/templates/REQUIREMENTS-TEMPLATE.md from the installed
#   templates/project/<workflow_type>/ set, the source create-project.sh seeds
#   from. Identical copies are left alone; missing ones are seeded; a copy that
#   differs (an older release's template or an operator edit) is kept beside
#   itself as <file>.<UTC timestamp>.bak and then overwritten, with one line
#   naming the project, file and backup. The one other project file written
#   is the README template snapshot, projects/<name>/.readme-template.md:
#   stored when missing; when it differs from the installed
#   templates/project/README-TEMPLATE.md, moved aside as
#   .readme-template.<UTC timestamp>.md and replaced, with a one-line notice.
#   The project README.md itself is never written.
#
# SKILL STAGING (refreshed; operator skills protected):
#   Phase 2 deposits every skill the tree ships under skills/<provider>/<name>/
#   into $KANBAN_ROOT/skills/<provider>/<name>/ through the same deposit step
#   as every other managed item: an identical skill is skipped, a differing
#   one is overwritten with --force and otherwise stops the run as a partial
#   deposit naming skills/<provider>/<name>. A skill the tree no longer ships
#   but $KANBAN_ROOT/.installed-skills records as shipped is deleted only
#   when every file is byte-identical to the recorded copy and it holds no
#   other file; an edited one is kept, named, and from then on is the
#   operator's. Every other skill in the staging directory is the operator's:
#   it is listed as operator-owned and never written, renamed, moved aside or
#   deleted, with or without --force. The record is then rewritten to name the
#   skills this tree ships. A tree that ships no skills leaves the staging
#   directory and the record as they are.
#
# ORPHAN SWEEP (after the deposit and the retirement step):
#   Phase 2 lists every file under the directories it deposited into (the
#   team/ directories such as scripts/, roles/, workflows/, and the docs/
#   entries named in team/config/docs-manifest.txt) that the deposited tree
#   does not contain, for example a file left behind by an older release.
#   Without --force each orphan is reported by relative path and left in
#   place. With --force each one is moved, never deleted, to
#   retired/<UTC-ts>/<relative-path>, the same graveyard the retirement step
#   uses in the same run; restore by moving it back. The summary prints an
#   "Orphans:" line with the count. An orphan a scheduler entry of this root
#   still runs -- a non-comment line of <root>/pseudocron.cfg naming its
#   root-relative or absolute path, or a crontab job line naming its absolute
#   path -- is reported with each such entry (file and line number): with
#   --force a "Scheduled orphan:" warning per entry follows its move, and the
#   "Orphans:" line counts it as still named by a scheduler entry; without
#   --force its "Orphan (left in place):" line names the entries. Scheduler
#   files are only read. Keep scripts of your own outside the deposited
#   directories. Never scanned or moved: anything outside
#   those directories, the protected set (including projects/), Python
#   bytecode caches, files install.sh generates into them
#   (scripts/cron-suggested.txt), an operator's own plugin directories
#   (workflows/<name>/ and templates/project/<name>/ whose <name> the
#   deposited tree does not ship), and the skill staging directory skills/
#   (see SKILL STAGING).
#
# BACKUP:
#   A tarball of the whole kanban root is created before any change, excluding
#   only volatile directories (logs/, locks/, __pycache__) and *.lock files.
#   The backup INCLUDES the secrets file (cleartext credentials) — keep backups
#   out of public artifacts; gitignore *-backup-*.tar.gz.
#   The tarball is chmod 600 on creation.
#   A run that ends before the deposit starts -- a refused version, a failed
#   probe, a failed tar -- has changed nothing, so it removes the tarball it
#   made, prints one line saying so and gives no restore advice. From the
#   start of the deposit on, a failed run keeps it and prints its path and
#   the restore command.
#   PRUNING: once phase 2 has stamped VERSION, it keeps only the newest
#   [install] upgrade_backups_keep (kanban.cfg; default 3) files in $HOME named
#   exactly pgai-kanban-backup-YYYYMMDD-HHMMSS.tar.gz whose first archive entry
#   is this root's directory, and deletes the older ones, printing one line
#   with the counts. Another root's tarballs and files renamed by hand are
#   never touched; a run that fails before the stamp prunes none. A value
#   that is not a whole number of 1 or more is refused dual-channel
#   (upgrade.invalid_upgrade_backups_keep), nothing is deleted, and the
#   upgrade still exits 0. --no-backup makes no tarball and still prunes.

set -euo pipefail
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# PHASE 2 EARLY DETECTION
#
# Scan $@ before anything else.  When --phase2 is present this script is
# running as the dev-tree upgrade body: it was exec'd by the installed
# bootstrap (phase 1).  We extract --kanban-root now so that KANBAN_ROOT is
# correct for the root-relative config sourcing that follows.
#
# The phase2 flags recognised here are removed from the argument list later
# by the main argparse block; this early scan is read-only — it never shifts.
# ---------------------------------------------------------------------------
_PHASE2_MODE=false
_PHASE2_PROTOCOL=""
_PHASE2_KANBAN_ROOT=""
_PHASE2_BACKUP=""

for _p2_arg in "$@"; do
  [[ "$_p2_arg" == "--phase2" ]] && _PHASE2_MODE=true && break
done
unset _p2_arg

if [[ "$_PHASE2_MODE" == "true" ]]; then
  # Extract --kanban-root, --phase2-protocol, --backup from positional scan.
  _p2_prev=""
  for _p2_arg in "$@"; do
    case "$_p2_prev" in
      --kanban-root)    _PHASE2_KANBAN_ROOT="$_p2_arg" ;;
      --phase2-protocol) _PHASE2_PROTOCOL="$_p2_arg" ;;
      --backup)          _PHASE2_BACKUP="$_p2_arg" ;;
    esac
    _p2_prev="$_p2_arg"
  done
  unset _p2_arg _p2_prev

  # In phase 2 the kanban root comes from the --kanban-root argument (the
  # installed root), NOT from the executing dev-tree path or environment.
  if [[ -z "$_PHASE2_KANBAN_ROOT" ]]; then
    echo "[upgrade] ERROR: --phase2 requires --kanban-root <path>" >&2
    exit 1
  fi

  # Override KANBAN_ROOT immediately — all root-relative sourcing below uses it.
  KANBAN_ROOT="$_PHASE2_KANBAN_ROOT"
fi

# ---------------------------------------------------------------------------
# Resolve install location and source config helpers (BEFORE strict mode
# so that sourcing failures do not kill the script prematurely).
# ---------------------------------------------------------------------------
if [[ "$_PHASE2_MODE" != "true" ]]; then
  KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
fi

# Source optional config files.
[[ -f "$KANBAN_ROOT/bashrc"     ]] && source "$KANBAN_ROOT/bashrc"
[[ -f "$KANBAN_ROOT/env"        ]] && source "$KANBAN_ROOT/env"
# Operator user config, then [chain] pm_mode. config_loader.sh is
# self-located: in phase 2 the installed root's lib may predate it.
# shellcheck source=lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"

# Source INI parser for kanban.cfg access.
_UPG_INI_SH="${KANBAN_ROOT}/scripts/lib/ini_parser.sh"
[[ -f "$_UPG_INI_SH" ]] && source "$_UPG_INI_SH"
# The global dev tree: PGAI_DEV_TREE_PATH, else kanban.cfg [paths] dev_tree_path.
# Self-located, like config_loader.sh above.
# shellcheck source=lib/dev_tree.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/dev_tree.sh"
if [[ -f "$KANBAN_ROOT/kanban.cfg" ]]; then
    export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree "$KANBAN_ROOT/kanban.cfg")}"
fi
unset _UPG_INI_SH

# Source library helpers (project_paths, temp).
[[ -f "$KANBAN_ROOT/scripts/lib/project_paths.sh" ]] && source "$KANBAN_ROOT/scripts/lib/project_paths.sh"
[[ -f "$KANBAN_ROOT/scripts/lib/temp.sh"          ]] && source "$KANBAN_ROOT/scripts/lib/temp.sh"
# Registry reader (projects_cfg_*), after project_paths.sh as it requires.
# Self-located like config_loader.sh: _upg_resolve_branch_prefix needs
# projects_cfg_list --registration-order, which an installed lib may predate.
# Optional, as that resolver is: a missing or failing copy leaves the
# prefix "" rather than stopping the upgrade.
_UPG_PROJECTS_SH="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/projects.sh"
if [[ -f "$_UPG_PROJECTS_SH" ]]; then
  # shellcheck source=lib/projects.sh
  source "$_UPG_PROJECTS_SH" || true
fi
unset _UPG_PROJECTS_SH

# ---------------------------------------------------------------------------
# Source the shared argument parser.
# Phase 1 (installed script): BASH_SOURCE[0] is the installed upgrade.sh.
# Phase 2 (dev-tree script):  BASH_SOURCE[0] is the dev-tree upgrade.sh.
# In both cases BASH_SOURCE resolves to the correct directory — no re-exec
# indirection required since the two-phase architecture eliminated the
# self-overwrite problem that necessitated the temp-copy guard.
# ---------------------------------------------------------------------------
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_UPG_ARGPARSE_SH="${_SCRIPT_DIR}/lib/argparse.sh"
if [[ ! -f "$_UPG_ARGPARSE_SH" ]]; then
  echo "[upgrade] ERROR: argparse.sh not found: $_UPG_ARGPARSE_SH" >&2
  exit 1
fi
# shellcheck source=team/scripts/lib/argparse.sh
source "$_UPG_ARGPARSE_SH"
unset _UPG_ARGPARSE_SH
# shellcheck source=lib/script_common.sh
source "${_SCRIPT_DIR}/lib/script_common.sh"

# ---------------------------------------------------------------------------
# Repo root: install.sh lives one level above team/scripts/ (at the repo root).
# ---------------------------------------------------------------------------
REPO_ROOT="$(cd "$_SCRIPT_DIR/../.." && pwd)"
unset _SCRIPT_DIR

# --- Colour table and status-line logger (lib/script_common.sh) ---
script_log_init upgrade

# ---------------------------------------------------------------------------
# _upg_first_registered_project
#
# Echoes the first project registered in an INI projects.cfg -- the first
# [project:NAME] section in file order (projects_cfg_list
# --registration-order), not the highest priority -- or "" when no project is
# registered, projects.cfg is colon-legacy, a helper is unavailable, or lookup
# fails for any reason. The project whose branch prefix and remote the
# version reads below use.
# ---------------------------------------------------------------------------
_upg_first_registered_project() {
  local project_name=""
  if declare -f projects_cfg_list >/dev/null 2>&1; then
    local projects_cfg
    projects_cfg="$(projects_cfg_path)"
    if [[ -f "$projects_cfg" && "$(projects_cfg_format "$projects_cfg")" == "ini" ]]; then
      local names
      names="$(projects_cfg_list --registration-order 2>/dev/null)" || names=""
      project_name="${names%%$'\n'*}"
    fi
  fi
  printf '%s' "$project_name"
}

# ---------------------------------------------------------------------------
# _upg_resolve_branch_prefix
#
# Echoes the [project] branch_prefix (via pp_branch_prefix) of
# _upg_first_registered_project, or "" when there is none or the lookup
# fails for any reason. Single definition shared by the
# version-targeted-upgrade tag resolution block and the VERSION_DETAIL
# git-describe advisory further down, so the two call sites cannot drift on
# how the prefix is derived.
# ---------------------------------------------------------------------------
_upg_resolve_branch_prefix() {
  local prefix="" project_name
  if declare -f pp_branch_prefix >/dev/null 2>&1; then
    project_name="$(_upg_first_registered_project)"
    if [[ -n "$project_name" ]]; then
      prefix="$(KANBAN_ROOT="$KANBAN_ROOT" pp_branch_prefix "$project_name" 2>/dev/null || true)"
    fi
  fi
  printf '%s' "$prefix"
}

# ---------------------------------------------------------------------------
# _upg_resolve_remote_name
#
# Echoes the [project] git_remote_name (via pp_git_remote_name --quiet) of
# _upg_first_registered_project -- the remote whose <prefix>main the
# latest-published-tag advisory reads -- or "" (the caller's default remote)
# when there is none or the value is invalid. Reads config only; no remote
# is contacted.
# ---------------------------------------------------------------------------
_upg_resolve_remote_name() {
  local remote="" project_name
  if declare -f pp_git_remote_name >/dev/null 2>&1; then
    project_name="$(_upg_first_registered_project)"
    if [[ -n "$project_name" ]]; then
      remote="$(KANBAN_ROOT="$KANBAN_ROOT" pp_git_remote_name --quiet "$project_name" 2>/dev/null || true)"
    fi
  fi
  printf '%s' "$remote"
}

# ---------------------------------------------------------------------------
# _upg_version_number <version>
#
# Echoes <version> with a branch prefix taken off, so "ai_v2.4.0" reads as
# "v2.4.0" for a version comparison; any other text is echoed as given.
# ---------------------------------------------------------------------------
_upg_version_number() {
  local version="${1:-}"
  if [[ "$version" =~ ^.*_(v[0-9].*)$ ]]; then
    version="${BASH_REMATCH[1]}"
  fi
  printf '%s' "$version"
}

# ---------------------------------------------------------------------------
# _upg_installed_version
#
# Echoes the live install's VERSION file, whitespace removed and a branch
# prefix taken off (_upg_version_number), for a version comparison; "" when
# the file is absent or empty.
# ---------------------------------------------------------------------------
_upg_installed_version() {
  local version=""
  if [[ -f "$KANBAN_ROOT/VERSION" ]]; then
    version="$(tr -d '[:space:]' < "$KANBAN_ROOT/VERSION" 2>/dev/null || true)"
  fi
  _upg_version_number "$version"
}

# ---------------------------------------------------------------------------
# _upg_tree_version <tree> [<branch_prefix>]
#
# Echoes the release version <tree> would deposit, with the same precedence
# stamp_version_files applies when it writes VERSION: the tree's committed
# VERSION file when present, otherwise the nearest release tag `git describe`
# reaches (matched with git_describe_tag_pattern). Either way a branch
# prefix is taken off, so "ai_v2.4.0" reads as "v2.4.0". Echoes "" when
# neither exists -- a tree with no VERSION file that is not a git checkout,
# or has no release tag.
# ---------------------------------------------------------------------------
_upg_tree_version() {
  local tree="${1:-}"
  local prefix="${2:-}"
  local version=""

  if [[ -f "$tree/VERSION" ]]; then
    version="$(tr -d '[:space:]' < "$tree/VERSION" 2>/dev/null || true)"
  fi

  if [[ -z "$version" && -e "$tree/.git" ]] \
      && declare -f git_describe_tag_pattern >/dev/null 2>&1; then
    local -a patterns
    if [[ -n "$prefix" ]]; then
      patterns=("$(git_describe_tag_pattern "$prefix")")
    else
      # Prefix unknown: prefer a prefixed release tag, then the bare shape.
      patterns=("$(git_describe_tag_pattern '*_')" "$(git_describe_tag_pattern "")")
    fi
    local pattern tag=""
    for pattern in "${patterns[@]}"; do
      tag="$(git -C "$tree" describe --tags --abbrev=0 --match "$pattern" 2>/dev/null || true)"
      [[ -n "$tag" ]] && break
    done
    version="$tag"
  fi

  _upg_version_number "$version"
}

# ---------------------------------------------------------------------------
# _upg_noarg_forward_only_check
#
# The forward-only rule for an upgrade run WITHOUT a version argument. Such a
# run deposits whatever DEV_TREE has checked out, so it refuses -- before
# the backup and before anything is deposited -- when that tree's version
# (see _upg_tree_version) is OLDER than the live install's VERSION file.
# An EQUAL version is allowed: re-upgrading from the same release is the
# normal way to re-lay it. (A version-targeted run refuses equal versions
# too; that rule lives in the PHASE 2 DISPATCH block.)
#
# Ordering goes through semver_lt from this script's own lib/semver.sh,
# never a string compare. When either version is unknown -- no installed
# VERSION file, or a dev tree with neither a VERSION file nor a reachable
# release tag -- or is not version-shaped, there is nothing to compare: the
# check narrates why and allows the run, as a no-argument upgrade always did.
#
# Called from both phases: phase 1 (the installed script) runs it before the
# backup and the handoff, so it holds even when the dev tree's own
# upgrade.sh predates it; phase 2 (the script that deposits) runs it again.
# Reads DEV_TREE, KANBAN_ROOT, FORCE_UPGRADE, WAKE_TIER and the
# ADD_*_AGENTS and ADD_*_SKILLS flags.
# ---------------------------------------------------------------------------
_upg_noarg_forward_only_check() {
  local lib_dir
  lib_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)/lib"

  # git_describe_tag_pattern, for a dev tree that carries no VERSION file.
  if ! declare -f git_describe_tag_pattern >/dev/null 2>&1 \
      && [[ -f "$lib_dir/version_stamp.sh" ]]; then
    # shellcheck source=lib/version_stamp.sh
    source "$lib_dir/version_stamp.sh"
  fi

  local prefix dev_version installed_version=""
  prefix="$(_upg_resolve_branch_prefix)"
  dev_version="$(_upg_tree_version "$DEV_TREE" "$prefix")"
  installed_version="$(_upg_installed_version)"

  local version_shape='^v?[0-9]+\.[0-9]+'
  if [[ -z "$installed_version" ]]; then
    info "Forward-only check: no installed VERSION at $KANBAN_ROOT/VERSION; nothing to compare."
    return 0
  fi
  if [[ -z "$dev_version" ]]; then
    warn "Forward-only check skipped: the dev tree's version could not be determined (no VERSION file and no release tag reachable in $DEV_TREE)."
    return 0
  fi
  if [[ ! "$installed_version" =~ $version_shape || ! "$dev_version" =~ $version_shape ]]; then
    warn "Forward-only check skipped: cannot order dev tree version '${dev_version}' against installed version '${installed_version}' (not vX.Y.Z-shaped)."
    return 0
  fi

  # shellcheck source=lib/semver.sh
  source "$lib_dir/semver.sh"

  if semver_lt "$dev_version" "$installed_version"; then
    local checkout="" rerun remedy
    if [[ -e "$DEV_TREE/.git" ]]; then
      checkout="$(git -C "$DEV_TREE" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
      case "$checkout" in
        "")   ;;
        HEAD) checkout=" (detached HEAD)" ;;
        *)    checkout=" (branch ${checkout})" ;;
      esac
    fi
    rerun="PGAI_AGENT_KANBAN_ROOT_PATH='${KANBAN_ROOT}' '${KANBAN_ROOT}/scripts/upgrade.sh'"
    if [[ -e "$DEV_TREE/.git" ]]; then
      # The project's main branch carries the newest release. When the
      # registered prefix names no such branch here (no projects.cfg, or a
      # different project registered first), use a prefixed main branch the
      # dev tree does have.
      local main_branch="${prefix}main" candidate=""
      if ! git -C "$DEV_TREE" rev-parse --verify --quiet "refs/heads/${main_branch}" >/dev/null 2>&1; then
        candidate="$(git -C "$DEV_TREE" for-each-ref --format='%(refname:short)' 'refs/heads/*_main' 2>/dev/null | head -n1 || true)"
        [[ -n "$candidate" ]] && main_branch="$candidate"
      fi
      remedy="git -C '${DEV_TREE}' checkout ${main_branch} && ${rerun} --dev-tree '${DEV_TREE}'"
    else
      # No checkout to switch: replace the tree with a fresh clone.
      remedy="git clone https://github.com/purdygood-ai/pgai-agent-kanban.git '${HOME}/pgai-agent-kanban-src' && ${rerun} --dev-tree '${HOME}/pgai-agent-kanban-src'"
    fi
    [[ -n "$WAKE_TIER" ]] && remedy+=" --wake-tier ${WAKE_TIER}"
    [[ "$ADD_CLAUDE_AGENTS" == "true" ]] && remedy+=" --add-claude-agents"
    [[ "$ADD_CODEX_AGENTS" == "true" ]] && remedy+=" --add-codex-agents"
    [[ "$ADD_CLAUDE_SKILLS" == "true" ]] && remedy+=" --add-claude-skills"
    [[ "$ADD_CODEX_SKILLS" == "true" ]] && remedy+=" --add-codex-skills"
    [[ "$FORCE_UPGRADE" == "true" ]] && remedy+=" --force"

    # shellcheck source=lib/error_contract.sh
    source "$lib_dir/error_contract.sh"
    # BLOCK-WORTHY (docs/blocking-site-census.md): depositing an older tree
    # over a newer install corrupts it -- files the older release lacks stay
    # at the newer version beside downgraded ones, a mixed install that
    # breaks scripts at run time.
    pgai_emit_error_contract \
      "upgrade.dev-tree-older-than-installed" \
      "The dev tree ${DEV_TREE}${checkout} is at ${dev_version}, older than the installed version ${installed_version} at ${KANBAN_ROOT}. Without a version argument upgrade.sh deposits whatever the dev tree has checked out, and it never moves an installation backwards. Nothing has been deposited and ${KANBAN_ROOT} is unchanged. Check out the branch you meant to upgrade from, or pass an explicit release tag newer than ${installed_version} (upgrade.sh vX.Y.Z). A deliberate downgrade is a fresh install: install.sh ${dev_version} --force." \
      "${remedy}"
    # CENSUS-ANCHOR: upgrade-dev-tree-older-01
    exit 1
  fi

  info "Forward-only check (no version argument): dev tree ${dev_version}, installed ${installed_version}: OK"
}

# ---------------------------------------------------------------------------
# PROTECTED SET — single explicit manifest
#
# Items listed here are NEVER overwritten during an upgrade.  Any addition
# to this list must happen here and only here (not scattered inline).
#
# Semantics:
#   PROTECTED_FILES — individual file paths relative to KANBAN_ROOT that must
#                     not be overwritten.  Checked by deposit_protected_guard().
#   PROTECTED_DIRS  — directory paths relative to KANBAN_ROOT whose entire
#                     tree is preserved.  Checked by deposit_protected_guard().
#
# The projects/ directory is handled separately via _is_protected_path().
# Per-project project.cfg entries are derived dynamically from projects.cfg.
# ---------------------------------------------------------------------------
PROTECTED_FILES=(
  "kanban.cfg"
  "projects.cfg"
  "secrets"
  "shell-env"
  "claude-env"
  "pseudocron.env"
  ".install-id"
)

PROTECTED_DIRS=(
  "projects"
)

# Returns 0 (true) when a kanban-root-relative path is protected.
# Called for every deposit target; skips overwrite when true.
_is_protected_path() {
  local rel_path="$1"

  # Static file list.
  local pf
  for pf in "${PROTECTED_FILES[@]}"; do
    [[ "$rel_path" == "$pf" ]] && return 0
  done

  # Static directory list (match the dir itself or anything under it).
  local pd
  for pd in "${PROTECTED_DIRS[@]}"; do
    [[ "$rel_path" == "$pd" || "$rel_path" == "$pd/"* ]] && return 0
  done

  # Dynamic: per-project project.cfg files
  # Pattern: projects/<any-name>/project.cfg
  if [[ "$rel_path" =~ ^projects/[^/]+/project\.cfg$ ]]; then
    return 0
  fi

  return 1
}

# ---------------------------------------------------------------------------
# Argument declarations (set before argparse so cleanup can read them).
# ---------------------------------------------------------------------------
FORCE_UPGRADE=false
DO_BACKUP=true
WAKE_TIER=""          # empty = leave the crontab untouched (tier detected, reported only)
ADD_CLAUDE_AGENTS=false
ADD_CODEX_AGENTS=false
ADD_CLAUDE_SKILLS=false
ADD_CODEX_SKILLS=false
BACKUP_PATH=""
_UPG_DEPOSIT_STARTED=false  # true from the first step that can write to the root; read by _cleanup
STAMP_VERSION=""      # non-empty = write verbatim, skip git resolution
REQUESTED_VERSION=""  # non-empty = optional positional VERSION argument (e.g. "v2.2.0"):
                       # upgrade TO that tag's tree, forward-only enforced. See
                       # "Version-targeted upgrade (forward-only)" below.

# ---------------------------------------------------------------------------
# Cleanup handler — runs on EXIT (success or failure).
# On a failure from the deposit on, reports the backup path and the restore
# command. On a failure before it (_UPG_DEPOSIT_STARTED still false) nothing in
# the root was changed: the tarball this run made is removed, one line says so,
# and no restore advice is given. Tarballs of earlier runs are never touched.
# ---------------------------------------------------------------------------
_cleanup() {
  local exit_code=$?
  # Version-targeted upgrade: prune the clean-source detached worktree (if
  # one was materialized) on EVERY exit path — success, failure, or an
  # early forward-only refusal. version_resolve_prune is idempotent and a
  # no-op when no worktree was ever created (the no-argument path).
  if [[ -n "${_UPG_CLEAN_SRC_WORKTREE:-}" ]] && declare -f version_resolve_prune >/dev/null 2>&1; then
    version_resolve_prune "${_UPG_CLEAN_SRC_REPO:-}" "$_UPG_CLEAN_SRC_WORKTREE" >/dev/null 2>&1 || true
  fi
  if [[ $exit_code -ne 0 ]]; then
    err "Upgrade failed (exit code $exit_code)."
    if [[ -n "$BACKUP_PATH" && -f "$BACKUP_PATH" ]]; then
      if [[ "$_UPG_DEPOSIT_STARTED" == "true" ]]; then
        err "Your pre-upgrade backup is at: $BACKUP_PATH"
        err "Restore with: tar -xzf \"$BACKUP_PATH\" -C \"\$(dirname \"$KANBAN_ROOT\")\""
      elif rm -f -- "$BACKUP_PATH" 2>/dev/null && [[ ! -e "$BACKUP_PATH" ]]; then
        err "Removed the pre-upgrade backup $BACKUP_PATH: nothing in $KANBAN_ROOT was changed."
      else
        err "Nothing in $KANBAN_ROOT was changed; the pre-upgrade backup $BACKUP_PATH could not be removed and is not needed."
      fi
    fi
  fi
  exit $exit_code
}
trap '_cleanup' EXIT

# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------
# Usage text as data (per lib/script_common.sh's print_usage_and_exit contract).
_USAGE_TEXT="$(cat <<EOF
Usage: $(basename "$0") [VERSION] [OPTIONS]

Upgrade an existing pgai-agent-kanban installation.

This is the UPGRADE path only (phase-1 bootstrap).  It validates the dev tree,
creates a pre-upgrade backup, and hands execution to the dev tree's upgrade.sh
as phase 2 (the actual upgrade).  If the target is not an existing installation,
use install.sh instead.

Phase 2 also applies every migrations/migrate_vX.Y.Z_to_vA.B.C.sh script whose
destination version falls in (installed, target], via the source tree's
team/scripts/migrations/run-migrations.sh -- see scripts/migrations/README.md.
Most upgrades select zero scripts (most version bumps need no migration); this
is the normal, non-error case. VERSION is stamped only after every selected
migration passes: when one fails the upgrade exits non-zero with VERSION
unchanged, and re-running the same upgrade runs that migration again.

When a changed item is left undeposited (no TTY and no --force, or an N or q
answer at a prompt), the upgrade stops before the crontab/pseudocron hooks,
the VERSION stamp and the migrations, names the skipped items, and exits
non-zero; re-run with --force to finish. VERSION keeps the old version, so
the re-run applies every migration from it.

Phase 2 also refreshes every registered project's seeded intake templates
(bugs/templates/BUG-TEMPLATE.md, priority/templates/PRIORITY-TEMPLATE.md,
requirements/templates/REQUIREMENTS-TEMPLATE.md) from the installed
templates/project/<workflow_type>/ set. A copy that differs is kept as
<file>.<UTC timestamp>.bak beside itself, then overwritten, with one line
naming the project and file; the rest of projects/ stays protected.

Orphan sweep: after the deposit, phase 2 reports every file under the
directories it deposited into (the team/ directories such as scripts/,
roles/ and workflows/, and the docs/ entries named in the docs manifest) that
the deposited tree does not contain, such as a file an older release left
behind. Without --force each one is listed by relative path and left in
place. With --force each one is moved, never deleted, to
retired/<UTC timestamp>/<relative path>, the same graveyard the retirement
step uses; restore it by moving it back. The summary's "Orphans:" line gives
the count. Never touched: anything outside those directories, protected files
and projects/, Python bytecode caches, scripts/cron-suggested.txt (generated
by install.sh), and your own plugin directories under workflows/<name>/ or
templates/project/<name>/ when the deposited tree has no <name> there.
The skill staging directory skills/ is never swept.

Skill staging: phase 2 deposits every skill the tree ships under
skills/<provider>/<name>/ into the staging directory \$KANBAN_ROOT/skills/
like any other managed item (identical skipped; a changed one overwritten
with --force, otherwise left and named as a skipped item). A skill the tree
no longer ships is removed from staging only when it is byte-identical to
the copy last shipped (recorded in \$KANBAN_ROOT/.installed-skills); an
edited one is kept and named. Every other skill under skills/ is yours: it
is listed as operator-owned and never written, moved or deleted, even with
--force.

Version-targeted upgrade (forward-only):
  Pass an optional positional VERSION argument to upgrade TO a specific
  released tag's tree, instead of whatever the dev tree currently has
  checked out:

    $(basename "$0") v2.2.0          # upgrade to tag v2.2.0's tree
    $(basename "$0") ai_v2.2.0       # same tag; the internal "ai_" prefix form
                                     # is tolerated and normalized

  Resolution: the tag is resolved via the same shared team/scripts/lib/
  version_resolve.sh mechanism install.sh's version-targeted install uses --
  if the tag does not exist, upgrade.sh fails loud, names the requested
  version, and lists the nearest available tags.  On success, the resolved
  tag's tree is materialized into a temporary detached worktree and the
  ENTIRE upgrade (kanban tree, subagent manifest, templates, the committed
  VERSION file) is laid down from that clean tree; the dev tree's own
  checked-out branch is never touched, and the temporary worktree is removed
  before upgrade.sh exits (success, failure, or forward-only refusal).

  FORWARD-ONLY RULE: the resolved target must be STRICTLY NEWER (semver-
  aware comparison against the live install's committed VERSION file) than
  what is currently installed, or the upgrade is refused before anything is
  deposited:
    - Target == installed version: refused. Use \`install.sh --force\` to
      force a clean re-lay of the currently installed version.
    - Target <  installed version:  refused. The only sanctioned way to move
      an installation backwards is a fresh install (\`install.sh <VERSION>\`),
      which lays down everything from scratch and may go backwards.
  There is no --force override for direction -- --force only controls
  per-file overwrite prompts during deposit, never which way time moves.

No version argument (forward-only):
  Omit VERSION to upgrade using whatever the dev tree currently has checked
  out (the default path). The dev tree's version (its committed VERSION file,
  or else the nearest release tag) must not be OLDER than the installed
  VERSION: an older dev tree is refused before the backup and before anything
  is deposited, naming both versions and a re-run command. An EQUAL version
  is allowed, so re-upgrading the same release still works. If either version
  cannot be determined the upgrade proceeds with a warning.

OPTIONS:
  --force                 Overwrite changed managed files without prompting.
                          Without it, a run that leaves any changed item
                          undeposited stops before the VERSION stamp and
                          migrations and exits non-zero. With it, orphaned
                          files are moved aside to retired/<UTC timestamp>/
                          instead of only being reported (see Orphan sweep).
  --no-backup           Skip the pre-upgrade backup (advanced; not recommended).
  --wake-tier small|medium|large|none
                          Rewrite the crontab's kanban-managed lines for this tier;
                          every other crontab line is kept (none = leave it alone).
                          When OMITTED, the installed tier is detected and reported
                          only and the crontab is left as it is while the python3 the
                          kanban cron jobs run -- the first on their crontab PATH line
                          with the root's shell-env sourced over it -- is 3.12 or
                          newer. When it is older: with no crontab PATH line it is
                          only warned about; when shell-env puts it first the upgrade
                          exits non-zero printing a shell-env edit; a PATH line inside
                          the managed block gets the folder of the 3.12+ python3 on
                          this upgrade's own PATH put first; any other case, or a
                          repair that fails, exits non-zero printing the command that
                          fixes it. pseudocron.cfg is never overwritten by an upgrade
                          either way.
  --add-claude-agents     Deploy provider-agent wrappers to \$CLAUDE_CONFIG_DIR/agents/
                          (default ~/.claude/agents/).
  --add-codex-agents      Deploy provider-agent wrappers to \$CODEX_HOME/agents/
                          (default ~/.codex/agents/).
                          A flag refreshes its provider even when kanban.cfg
                          [providers] available does not list it: a notice
                          names the provider and the summary carries its line.
                          Without either flag the deployed wrappers are
                          protected: nothing under a provider's agents
                          directory is written or created, but each existing
                          directory is compared with the wrappers this upgrade
                          ships. A missing or differing wrapper is warned by
                          provider and file name with the refresh command
                          (upgrade.sh --add-<provider>-agents); when all match,
                          the summary reports the wrappers as current.
  --add-claude-skills     After the deposit, install every skill in the staging
                          directory into \$CLAUDE_CONFIG_DIR/skills/ (default
                          ~/.claude/skills/) by running
                          scripts/install-skills.sh --provider claude --force.
  --add-codex-skills      The same for \$CODEX_HOME/skills/ (default ~/.codex/skills/;
                          --provider codex).
                          As with the agent flags, a provider not listed in
                          kanban.cfg [providers] available is still refreshed
                          when its flag is passed, with a notice naming it.
                          Without either flag nothing under a provider's skills
                          directory is written or created; each existing one is
                          compared with the skills this upgrade ships, and a
                          missing or differing skill is warned by provider and
                          name with the refresh command
                          (install-skills.sh --provider <provider> --force).
  --dev-tree PATH         Explicit path to dev tree (overrides env and kanban.cfg).
  --stamp-version STRING  Write STRING verbatim to VERSION; bypass git resolution
                          and suppress divergence advisory.
  --help, -h              Show this help.

DEPRECATED OPTIONS (still accepted; emit a deprecation notice to stderr):
  --crontab-tier small|medium|large|none   Use --wake-tier instead.

INTERNAL (phase-2 re-exec only; do not pass by hand):
  --phase2                Run as phase 2, the upgrade body; phase 1 passes it
                          when it execs the dev tree's upgrade.sh.
  --phase2-protocol N     Version of the phase-1/phase-2 handoff (phase 1
                          passes 1); required with --phase2.
  --kanban-root PATH      Kanban root phase 2 upgrades; required with --phase2.
  --backup PATH           Pre-upgrade backup tarball phase 1 created (passed
                          only when a backup was made).

ENVIRONMENT:
  PGAI_AGENT_KANBAN_ROOT_PATH   Kanban root (no default: when unset it is read from the
                                shell-env of the root this script is installed in)
  PGAI_DEV_TREE_PATH            Dev tree path when --dev-tree is not given (else
                                kanban.cfg [paths] dev_tree_path)
  CLAUDE_CONFIG_DIR             Claude Code config dir (default: \$HOME/.claude);
                                --add-claude-agents deploys to its agents/ subdirectory,
                                --add-claude-skills to its skills/ subdirectory

EXAMPLES:
  $(basename "$0")                                      # upgrade, crontab untouched
  $(basename "$0") --force                              # upgrade silently
  $(basename "$0") --wake-tier large                   # upgrade; kanban cron lines -> large tier
  $(basename "$0") --wake-tier none                    # upgrade, skip crontab
  $(basename "$0") --add-claude-agents                 # upgrade and refresh claude wrappers
  $(basename "$0") --add-claude-skills                 # upgrade and install skills into ~/.claude/skills
  $(basename "$0") --no-backup                         # upgrade without backup (advanced)
  $(basename "$0") v2.2.0                              # forward-only upgrade to tag v2.2.0
EOF
)"

# ---------------------------------------------------------------------------
# Parse arguments
# phase2 value flags (phase2-protocol, kanban-root, backup) are registered
# here so the parser consumes them cleanly; they are validated in the phase-2
# dispatch block below.
# ---------------------------------------------------------------------------
argparse_parse --value-flags "wake-tier crontab-tier dev-tree stamp-version phase2-protocol kanban-root backup" -- "$@"

# Validate value-taking flags were given a value.
if argparse_missing "wake-tier"; then
  err "--wake-tier requires a value (small, medium, large, or none)."
  exit 1
fi
if argparse_missing "crontab-tier"; then
  err "--crontab-tier requires a value (small, medium, large, or none)."
  exit 1
fi
if argparse_missing "dev-tree"; then
  err "--dev-tree requires a path argument."
  exit 1
fi
if argparse_missing "stamp-version"; then
  err "--stamp-version requires a non-empty string argument."
  exit 1
fi
if argparse_missing "phase2-protocol"; then
  err "--phase2-protocol requires a protocol number."
  exit 1
fi
if argparse_missing "kanban-root"; then
  err "--kanban-root requires a path argument."
  exit 1
fi
if argparse_missing "backup"; then
  err "--backup requires a path argument."
  exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
  print_usage_and_exit 0 "$_USAGE_TEXT"
fi

# Handle short flags and the optional positional VERSION argument from
# ARGPARSE_POSITIONAL. At most one non-flag positional is accepted (the
# VERSION argument, forward-only enforced); a second one is an error. This
# same code path runs for BOTH phase 1 and phase 2 invocations (identical
# argv is forwarded across the --phase2 re-exec via "$@"), so REQUESTED_VERSION
# ends up populated consistently in the phase-2 process without any extra
# thread-through flag.
for _pos in "${ARGPARSE_POSITIONAL[@]+"${ARGPARSE_POSITIONAL[@]}"}"; do
  case "$_pos" in
    -h) print_usage_and_exit 0 "$_USAGE_TEXT" ;;
    -*)
      err "Unknown option: $_pos"
      err "Run '$(basename "$0") --help' for usage."
      exit 1
      ;;
    *)
      if [[ -n "$REQUESTED_VERSION" ]]; then
        err "Unknown argument: $_pos"
        err "(a version argument was already given: '${REQUESTED_VERSION}'; only one is accepted)"
        err "Run '$(basename "$0") --help' for usage."
        exit 1
      fi
      REQUESTED_VERSION="$_pos"
      ;;
  esac
done
unset _pos

# Reject unknown flags.
for _flag in "${!ARGPARSE_FLAGS[@]}"; do
  case "$_flag" in
    force|no-backup|add-claude-agents|add-codex-agents|add-claude-skills|add-codex-skills) ;;
    dev-tree|stamp-version|wake-tier|crontab-tier|help|h) ;;
    phase2|phase2-protocol|kanban-root|backup) ;;
    *)
      err "Unknown option: --${_flag}"
      err "Run '$(basename "$0") --help' for usage."
      exit 1
      ;;
  esac
done
unset _flag

# Extract boolean flags.
if argparse_has "force";             then FORCE_UPGRADE=true; fi
if argparse_has "no-backup";         then DO_BACKUP=false; fi
if argparse_has "add-claude-agents"; then ADD_CLAUDE_AGENTS=true; fi
if argparse_has "add-codex-agents";  then ADD_CODEX_AGENTS=true; fi
if argparse_has "add-claude-skills"; then ADD_CLAUDE_SKILLS=true; fi
if argparse_has "add-codex-skills";  then ADD_CODEX_SKILLS=true; fi

# Extract --dev-tree.
if argparse_has "dev-tree"; then
  PGAI_DEV_TREE_PATH="${ARGPARSE_FLAGS[dev-tree]}"
fi

# Extract --stamp-version.
if argparse_has "stamp-version"; then
  STAMP_VERSION="${ARGPARSE_FLAGS[stamp-version]}"
  if [[ -z "$STAMP_VERSION" ]]; then
    err "--stamp-version requires a non-empty string."
    exit 1
  fi
fi

# Extract canonical --wake-tier value.
if argparse_has "wake-tier"; then
  WAKE_TIER="${ARGPARSE_FLAGS[wake-tier]}"
  case "$WAKE_TIER" in
    small|medium|large|none) ;;
    *)
      err "Invalid wake tier '${WAKE_TIER}'. Choose: small, medium, large, or none."
      exit 1
      ;;
  esac
fi

# Handle deprecated --crontab-tier.
if argparse_has "crontab-tier"; then
  _dep_ct="${ARGPARSE_FLAGS[crontab-tier]}"
  case "$_dep_ct" in
    small|medium|large|none) ;;
    *)
      err "Invalid tier '${_dep_ct}' for deprecated --crontab-tier. Choose: small, medium, large, or none."
      exit 1
      ;;
  esac
  warn "DEPRECATED: --crontab-tier; use --wake-tier ${_dep_ct} instead."
  # Canonical --wake-tier wins if both were supplied.
  if [[ -z "$WAKE_TIER" ]]; then
    WAKE_TIER="$_dep_ct"
  fi
  unset _dep_ct
fi

# ---------------------------------------------------------------------------
# PHASE 2 DISPATCH
#
# When invoked with --phase2 (exec'd by the phase-1 bootstrap), skip the
# precondition check, backup creation, dev-tree validation, and the phase-1
# exec handoff — those steps already ran in phase 1.  Validate the protocol
# number, resolve KANBAN_ROOT and BACKUP_PATH from the phase-2 args, then
# fall through to the upgrade body (tier detection, deposit, scheduler hooks,
# VERSION stamp, divergence advisory).
#
# Lib sourcing is BASH_SOURCE-relative: in phase 2 BASH_SOURCE[0] is the
# dev-tree upgrade.sh and _SCRIPT_DIR resolves to its directory correctly.
#
# The manual-bootstrap instruction is the one-liner the operator can paste
# to recover from a protocol-mismatch: copy the new upgrade.sh into the
# installed scripts/ and retry.
# ---------------------------------------------------------------------------
if [[ "$_PHASE2_MODE" == "true" ]]; then
  # Validate the protocol number — only 1 is accepted in this version.
  _p2_proto="${_PHASE2_PROTOCOL:-}"
  if [[ -z "$_p2_proto" ]]; then
    err "Phase-2 error: --phase2-protocol is required."
    err "Manual bootstrap: cp \$(dirname \"\${BASH_SOURCE[0]}\")/upgrade.sh \"\$KANBAN_ROOT/scripts/\" then retry"
    exit 1
  fi
  if [[ "$_p2_proto" != "1" ]]; then
    err "Phase-2 error: unknown protocol version '$_p2_proto' (only protocol 1 is supported by this script)."
    err "Manual bootstrap: cp \$(dirname \"\${BASH_SOURCE[0]}\")/upgrade.sh \"\$KANBAN_ROOT/scripts/\" then retry"
    exit 1
  fi
  unset _p2_proto

  # KANBAN_ROOT is already set from the early detection block; confirm it is
  # accessible.  The phase-1 bootstrap already created the pre-upgrade backup,
  # so we only record its path here for the _cleanup error handler.
  if [[ -n "$_PHASE2_BACKUP" ]]; then
    BACKUP_PATH="$_PHASE2_BACKUP"
  fi

  # Infer DEV_TREE from BASH_SOURCE (this script lives at <dev_tree>/team/scripts/).
  DEV_TREE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"

  info "Phase 2 running (protocol 1): kanban root = $KANBAN_ROOT"
  info "Dev tree (BASH_SOURCE-relative): $DEV_TREE"

  # -------------------------------------------------------------------------
  # VERSION-TARGETED UPGRADE (forward-only)
  #
  # When REQUESTED_VERSION is non-empty (operator ran e.g. "upgrade.sh
  # v2.2.0"), resolve it against DEV_TREE's own git tags via the shared
  # team/scripts/lib/version_resolve.sh mechanism (the same module
  # install.sh's version-targeted install uses, so the two scripts cannot
  # drift on tag normalization/resolution/materialization), enforce the
  # forward-only rule against the live install's committed VERSION file,
  # and — on success — redirect DEV_TREE to the resolved tag's clean
  # detached worktree so every "$DEV_TREE" reference for the rest of this
  # script (the deposit loop, subagent manifest, VERSION stamp, retired-file
  # manifest, etc.) reads from that tag's tree instead of whatever DEV_TREE
  # currently has checked out — mirroring install.sh's SCRIPT_DIR redirect.
  #
  # Forward-only rule: the resolved target must be STRICTLY newer (semver-
  # aware, via version_resolve_forward_only_check) than the installed
  # version, or the upgrade is refused before anything is deposited. There
  # is no --force override for direction; --force only controls per-file
  # overwrite prompts during deposit.
  #
  # No version argument: REQUESTED_VERSION empty means DEV_TREE keeps
  # pointing at the checked-out dev tree, and the forward-only rule takes
  # its no-argument form (_upg_noarg_forward_only_check): the checked-out
  # tree's version must not be OLDER than the installed one, while an EQUAL
  # version is allowed as a re-upgrade of the same release. Phase 1 already
  # ran the same check before the handoff; running it again here makes it
  # hold in the phase that deposits.
  # -------------------------------------------------------------------------
  _UPG_TARGET_VERSION=""
  _UPG_RESOLVED_TAG=""
  _UPG_INSTALLED_VERSION=""
  if [[ -n "$REQUESTED_VERSION" ]]; then
    if [[ ! -e "$DEV_TREE/.git" ]]; then
      err "ERROR: a version argument was given ('${REQUESTED_VERSION}') but '${DEV_TREE}' is not a git checkout (no .git found)."
      err "Version-targeted upgrade requires a git checkout of the pgai-agent-kanban repo so the requested tag can be resolved."
      exit 1
    fi

    _UPG_VERSION_RESOLVE_LIB="$DEV_TREE/team/scripts/lib/version_resolve.sh"
    if [[ ! -f "$_UPG_VERSION_RESOLVE_LIB" ]]; then
      err "ERROR: version_resolve.sh not found: $_UPG_VERSION_RESOLVE_LIB"
      err "This file is required for version-targeted upgrades and ships with the kanban repo."
      exit 1
    fi
    # shellcheck source=team/scripts/lib/version_resolve.sh
    source "$_UPG_VERSION_RESOLVE_LIB"
    unset _UPG_VERSION_RESOLVE_LIB

    _UPG_BRANCH_PREFIX="$(_upg_resolve_branch_prefix)"

    if ! _UPG_RESOLVED_TAG="$(version_resolve_resolve_tag "$REQUESTED_VERSION" "$DEV_TREE" "$_UPG_BRANCH_PREFIX")"; then
      exit 1
    fi

    info "Version-targeted upgrade: '${REQUESTED_VERSION}' resolved to tag '${_UPG_RESOLVED_TAG}'"

    _UPG_ORIGINAL_DEV_TREE="$DEV_TREE"
    _UPG_CLEAN_SRC_WORKTREE="$(version_resolve_materialize "$DEV_TREE" "$_UPG_RESOLVED_TAG")"
    if [[ -z "$_UPG_CLEAN_SRC_WORKTREE" ]]; then
      err "ERROR: failed to materialize tag '${_UPG_RESOLVED_TAG}' into a clean worktree."
      exit 1
    fi
    # Read by _cleanup() (registered on the EXIT trap at the top of this
    # script) so the worktree is pruned on every exit path.
    _UPG_CLEAN_SRC_REPO="$_UPG_ORIGINAL_DEV_TREE"

    # Target version identity: the resolved tag's OWN committed VERSION file
    # (the same "committed file IS the identity" rule version_stamp.sh
    # applies at deposit time). Fall back to the normalized requested string
    # only if that tag's tree predates the committed-VERSION convention.
    if [[ -f "$_UPG_CLEAN_SRC_WORKTREE/VERSION" ]]; then
      _UPG_TARGET_VERSION="$(_upg_version_number "$(tr -d '[:space:]' < "$_UPG_CLEAN_SRC_WORKTREE/VERSION")")"
    fi
    if [[ -z "$_UPG_TARGET_VERSION" ]]; then
      _UPG_TARGET_VERSION="$(version_resolve_normalize "$REQUESTED_VERSION" "$_UPG_BRANCH_PREFIX")"
    fi

    # Installed version identity: the LIVE install's own committed VERSION
    # file, a branch prefix taken off (_upg_installed_version). Missing/empty
    # (very old installs predating VERSION tracking) degrades to v0.0.0 so
    # the comparison below still has a baseline — any real target will
    # compare newer than v0.0.0.
    _UPG_INSTALLED_VERSION="$(_upg_installed_version)"
    if [[ -z "$_UPG_INSTALLED_VERSION" ]]; then
      warn "No installed VERSION file found at $KANBAN_ROOT/VERSION; treating installed version as v0.0.0 for the forward-only comparison."
      _UPG_INSTALLED_VERSION="v0.0.0"
    fi

    # ---- Forward-only enforcement (no --force override for direction) ----
    if semver_eq "$_UPG_TARGET_VERSION" "$_UPG_INSTALLED_VERSION"; then
      # An --add-<provider>-agents flag asks for the provider agent files,
      # which the installed scripts/install-agents.sh deploys at the
      # installed version without a re-lay: the refusal names it (with
      # --force when this run was given --force) when the root has it.
      _upg_agents_provider=""
      if [[ "$ADD_CLAUDE_AGENTS" == "true" && "$ADD_CODEX_AGENTS" == "true" ]]; then
        _upg_agents_provider="all"
      elif [[ "$ADD_CLAUDE_AGENTS" == "true" ]]; then
        _upg_agents_provider="claude"
      elif [[ "$ADD_CODEX_AGENTS" == "true" ]]; then
        _upg_agents_provider="codex"
      fi
      _upg_relay_remedy="PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "$KANBAN_ROOT") $(printf '%q' "${_UPG_ORIGINAL_DEV_TREE}/install.sh") --force"
      _upg_agents_remedy=""
      if [[ -n "$_upg_agents_provider" && -f "$KANBAN_ROOT/scripts/install-agents.sh" ]]; then
        _upg_agents_remedy="PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "$KANBAN_ROOT") $(printf '%q' "$KANBAN_ROOT/scripts/install-agents.sh") --provider ${_upg_agents_provider}"
        [[ "$FORCE_UPGRADE" == "true" ]] && _upg_agents_remedy+=" --force"
      fi
      err "ERROR: refusing to re-lay: requested version '${_UPG_TARGET_VERSION}' is ALREADY the installed version '${_UPG_INSTALLED_VERSION}'."
      err ""
      err "upgrade.sh's forward-only rule refuses same-version re-lays as well as downgrades."
      err "To force a clean re-lay of the currently installed version, use install.sh's repair path instead:"
      err ""
      err "  ./install.sh --force"
      if [[ -n "$_upg_agents_remedy" ]]; then
        err ""
        err "To deploy only the provider agent files of the installed version, without a re-lay:"
        err ""
        err "  ${_upg_agents_remedy}"
      fi
      err ""
      err "Nothing has been deposited; your existing installation at ${_UPG_INSTALLED_VERSION} is unchanged."
      # shellcheck source=lib/error_contract.sh
      source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/error_contract.sh"
      # BLOCK-WORTHY (docs/blocking-site-census.md): re-laying the installed
      # version through the forward-only upgrade path is refused before
      # anything is deposited; the remedy is the command that does what the
      # operator asked without moving the version.
      pgai_emit_error_contract "upgrade.same-version-relay" \
        "Requested version ${_UPG_TARGET_VERSION} is already the installed version at ${KANBAN_ROOT}; upgrade.sh only moves forward. Nothing has been deposited.${_upg_agents_remedy:+ The provider agent files of the installed version are deployed by install-agents.sh without a re-lay.}" \
        "${_upg_agents_remedy:-${_upg_relay_remedy}}"
      # CENSUS-ANCHOR: upgrade-same-version-01
      exit 1
    elif ! version_resolve_forward_only_check "$_UPG_INSTALLED_VERSION" "$_UPG_TARGET_VERSION"; then
      err "ERROR: refusing to upgrade: requested version '${_UPG_TARGET_VERSION}' is OLDER than the installed version '${_UPG_INSTALLED_VERSION}'."
      err ""
      err "upgrade.sh enforces a forward-only rule: it never moves an existing installation backwards in version."
      err "There is no --force override for direction (--force only controls per-file overwrite prompts)."
      err "The only sanctioned way to move an installation to an older version is a fresh install, which lays"
      err "down everything from scratch and may go backwards:"
      err ""
      err "  ./install.sh ${REQUESTED_VERSION} --force"
      err ""
      err "Nothing has been deposited; your existing installation at ${_UPG_INSTALLED_VERSION} is unchanged."
      exit 1
    fi

    info "Forward-only check: ${_UPG_INSTALLED_VERSION} -> ${_UPG_TARGET_VERSION}: OK (target is newer)"
    info "Laying down from clean checkout: $_UPG_CLEAN_SRC_WORKTREE"
    info "Dev tree's checked-out branch in $_UPG_ORIGINAL_DEV_TREE is untouched (detached worktree)."

    # Redirect DEV_TREE: every "$DEV_TREE" reference for the rest of this
    # script now reads from the resolved tag's tree instead of the
    # checked-out dev tree — see block comment above.
    DEV_TREE="$_UPG_CLEAN_SRC_WORKTREE"
  else
    _upg_noarg_forward_only_check
  fi

  # Fall through to the upgrade body below — tier detection, deposit,
  # scheduler hooks, VERSION stamp, divergence advisory all proceed normally.
fi

# ---------------------------------------------------------------------------
# PHASE 1 ONLY: precondition check, dev-tree validation, no-argument
# forward-only check, backup, exec handoff.
#
# These steps run when upgrade.sh is invoked normally (no --phase2).  They
# are the full phase-1 bootstrap: validate the install and the dev tree,
# refuse a no-argument downgrade, back up, probe the dev-tree script, and
# exec into it as phase 2.  Phase 2 (the actual
# upgrade body) runs the rest of this file; these steps are skipped there.
# ---------------------------------------------------------------------------
if [[ "$_PHASE2_MODE" != "true" ]]; then

# ---------------------------------------------------------------------------
# PRECONDITION: fail loud if target is NOT an existing kanban install.
#
# upgrade.sh is the UPGRADE path only.  When the target directory does not
# exist, or does not contain any of the canonical install artifacts, the
# operator must run install.sh first.
# ---------------------------------------------------------------------------
info "Pre-flight: checking install target..."

_looks_like_install=false
if [[ -d "$KANBAN_ROOT" ]]; then
  for _artifact in kanban.cfg VERSION scripts; do
    if [[ -e "${KANBAN_ROOT}/${_artifact}" ]]; then
      _looks_like_install=true
      break
    fi
  done
fi
unset _artifact

if [[ "$_looks_like_install" != "true" ]]; then
  err "ERROR: ${KANBAN_ROOT} does not look like an existing pgai-agent-kanban installation."
  err ""
  err "upgrade.sh is the upgrade path and requires an existing installation."
  err "To install for the first time, use install.sh instead:"
  err ""
  err "  ./install.sh"
  err ""
  err "If your kanban root is in a non-default location, set:"
  err "  export PGAI_AGENT_KANBAN_ROOT_PATH=/path/to/your/kanban"
  exit 1
fi
unset _looks_like_install

ok "Install target found: $KANBAN_ROOT"

# ---------------------------------------------------------------------------
# Verify dev tree path (needed to locate install.sh and subagents/).
# ---------------------------------------------------------------------------
DEV_TREE="${PGAI_DEV_TREE_PATH:-}"
if [[ -z "$DEV_TREE" ]]; then
  # Fallback: upgrade.sh may itself live in the dev tree.
  # team/scripts/upgrade.sh → repo root is two levels up.
  # BASH_SOURCE[0] is always the installed upgrade.sh in phase 1.
  _candidate="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." 2>/dev/null && pwd)" || true
  if [[ -f "${_candidate}/install.sh" ]]; then
    DEV_TREE="$_candidate"
    info "Dev tree inferred from script location: $DEV_TREE"
  fi
  unset _candidate
fi

if [[ -z "$DEV_TREE" ]]; then
  err "dev_tree_path not configured."
  err "Set PGAI_DEV_TREE_PATH or [paths] dev_tree_path in $KANBAN_ROOT/kanban.cfg,"
  err "or use --dev-tree PATH."
  exit 1
fi

if [[ ! -d "$DEV_TREE" ]]; then
  err "Dev tree not found at: $DEV_TREE"
  exit 1
fi

# install.sh must exist in the dev tree.
INSTALL_SH="$DEV_TREE/install.sh"
if [[ ! -f "$INSTALL_SH" ]]; then
  err "install.sh not found at: $INSTALL_SH"
  err "Ensure the dev tree path is correct (--dev-tree PATH or kanban.cfg [paths] dev_tree_path)."
  exit 1
fi

ok "Dev tree: $DEV_TREE"

# ---------------------------------------------------------------------------
# NO-ARGUMENT FORWARD-ONLY CHECK (before the backup and the handoff).
#
# A run without a version argument deposits whatever the dev tree has checked
# out. The installed script refuses a dev tree OLDER than the installed
# VERSION here, because the phase-2 script it would hand off to is the dev
# tree's own copy -- an older release that may not carry this check at all.
# A version-targeted run is checked in the phase-2 dispatch block instead.
# ---------------------------------------------------------------------------
if [[ -z "$REQUESTED_VERSION" ]]; then
  _upg_noarg_forward_only_check
fi

# ---------------------------------------------------------------------------
# PRE-UPGRADE BACKUP
#
# Creates a chmod 600 tarball of the entire kanban root, excluding only
# volatile directories and files that change every minute.  The backup
# INCLUDES the secrets file so that a full restore is possible.
#
# Exclusion list (volatiles only):
#   logs/        — cron-job logs written every agent firing
#   locks/       — per-agent flock files (transient)
#   __pycache__  — Python bytecode cache (regenerated automatically)
#   *.lock       — lock files
# ---------------------------------------------------------------------------
if [[ "$DO_BACKUP" == "true" ]]; then
  TIMESTAMP=$(date +%Y%m%d-%H%M%S)
  BACKUP_PATH="$HOME/pgai-kanban-backup-${TIMESTAMP}.tar.gz"
  _KANBAN_BASENAME="$(basename "$KANBAN_ROOT")"

  info "Creating pre-upgrade backup: $BACKUP_PATH"
  info "(Backup includes secrets; tarball is chmod 600.)"

  # Touch the file and chmod 600 BEFORE writing data so the secrets file
  # is never world-readable even for a moment.
  touch "$BACKUP_PATH"
  chmod 600 "$BACKUP_PATH"

  # rc=1 from tar means "file changed as we read it" (a cron agent wrote
  # a log while tar ran) — non-fatal.  rc>=2 is a real I/O failure — abort.
  tar_rc=0
  tar -czf "$BACKUP_PATH" \
      --exclude="${_KANBAN_BASENAME}/logs" \
      --exclude="${_KANBAN_BASENAME}/locks" \
      --exclude="${_KANBAN_BASENAME}/__pycache__" \
      --exclude="${_KANBAN_BASENAME}/*.lock" \
      -C "$(dirname "$KANBAN_ROOT")" "$_KANBAN_BASENAME" \
      || tar_rc=$?
  unset _KANBAN_BASENAME

  if [[ $tar_rc -eq 1 ]]; then
    warn "Backup completed with warnings (rc=1: some files changed during archiving — non-fatal)."
  elif [[ $tar_rc -ge 2 ]]; then
    err "Backup failed: tar exited with rc=${tar_rc}.  See stderr above for details."
    exit $tar_rc
  fi
  unset tar_rc

  ok "Backup created (chmod 600): $BACKUP_PATH"
else
  warn "Skipping backup (--no-backup specified).  No recovery tarball will be available."
fi

# ---------------------------------------------------------------------------
# PHASE 1 BOOTSTRAP: probe and exec handoff to the dev-tree upgrade.sh.
#
# This is the phase-1 (bootstrap) code path.  Phase 1 performs NO deposit,
# NO config changes, and NO crontab work.  It validates the dev-tree script,
# then replaces itself (via exec) with the dev-tree script running as phase 2.
#
# Steps:
#   1. Locate <dev_tree>/team/scripts/upgrade.sh.
#   2. Run bash -n on it — a syntax error means the new script is broken;
#      fail loud before anything is deposited.
#   3. Probe for --phase2 support (grep -q) — an older or wrong script
#      without --phase2 would silently run as a standalone upgrade; fail loud.
#   4. exec the dev-tree script as phase 2, passing versioned protocol flags
#      and all original operator args.  exec replaces this process so phase 1
#      performs no deposit, no config change, no crontab work.
# ---------------------------------------------------------------------------
_DEV_UPGRADE_SH="${DEV_TREE}/team/scripts/upgrade.sh"

if [[ ! -f "$_DEV_UPGRADE_SH" ]]; then
  err "Dev-tree upgrade.sh not found: $_DEV_UPGRADE_SH"
  err "Manual bootstrap: cp ${_DEV_UPGRADE_SH} scripts/ then retry"
  exit 1
fi

info "Probing dev-tree upgrade.sh: bash -n check..."
if ! bash -n "$_DEV_UPGRADE_SH" 2>/dev/null; then
  # Run again capturing stderr for the error message.
  _bash_n_err="$(bash -n "$_DEV_UPGRADE_SH" 2>&1 || true)"
  err "Dev-tree upgrade.sh failed bash -n syntax check:"
  err "$_bash_n_err"
  err "Nothing has been deposited."
  err "Manual bootstrap: cp ${_DEV_UPGRADE_SH} scripts/ then retry"
  unset _bash_n_err _DEV_UPGRADE_SH
  exit 1
fi
info "bash -n: OK"

info "Probing dev-tree upgrade.sh: --phase2 support check..."
if ! grep -q -- '--phase2' "$_DEV_UPGRADE_SH"; then
  err "Dev-tree upgrade.sh does not appear to support --phase2 (it may be an older script or a downgrade)."
  err "Nothing has been deposited."
  err "Manual bootstrap: cp ${_DEV_UPGRADE_SH} scripts/ then retry"
  unset _DEV_UPGRADE_SH
  exit 1
fi
info "--phase2 support: OK"

# Build the --backup argument: only pass it when a backup was actually created.
_phase2_backup_args=()
if [[ -n "$BACKUP_PATH" ]]; then
  _phase2_backup_args=("--backup" "$BACKUP_PATH")
fi

info "Handing off to dev-tree upgrade.sh (phase 2, protocol 1)..."
exec bash "$_DEV_UPGRADE_SH" \
  --phase2 \
  --phase2-protocol 1 \
  --kanban-root "$KANBAN_ROOT" \
  "${_phase2_backup_args[@]+"${_phase2_backup_args[@]}"}" \
  "$@"

# End of phase-1-only block (exec above replaces this process; the fi below
# is only reached in phase 2 where the if-block was skipped entirely).
fi  # [[ "$_PHASE2_MODE" != "true" ]]

# ---------------------------------------------------------------------------
# PRE-DEPOSIT: the source tree must carry the shared version-stamp helper.
#
# The VERSION stamp that follows the deposit calls stamp_version_files and
# git_describe_tag_pattern, both defined only in the deposited tree's
# team/scripts/lib/version_stamp.sh. A tree without that file (a damaged or
# hand-assembled copy) is refused here, before the first file is laid down,
# so the root is never left holding the new tree's files beside the old
# VERSION with no migrations run. install.sh refuses the same tree the same
# way. The helper is sourced here, once, for the stamp step further down.
#
# The remedy depends on where DEV_TREE came from: a version-targeted upgrade
# reads a tag's tree, so the fix is to upgrade from the checked-out tree
# instead; a git checkout can restore the file from HEAD; a tree with no
# .git (an archive export or tarball) is replaced by a fresh clone.
# ---------------------------------------------------------------------------
_UPG_STAMP_LIB="$DEV_TREE/team/scripts/lib/version_stamp.sh"
if [[ ! -f "$_UPG_STAMP_LIB" ]]; then
  if [[ -n "${_UPG_RESOLVED_TAG:-}" ]]; then
    _upg_stamp_remedy="'${_UPG_ORIGINAL_DEV_TREE}/team/scripts/upgrade.sh' --dev-tree '${_UPG_ORIGINAL_DEV_TREE}'"
  elif [[ -e "$DEV_TREE/.git" ]]; then
    _upg_stamp_remedy="git -C '${DEV_TREE}' checkout HEAD -- team/scripts/lib/version_stamp.sh && '${DEV_TREE}/team/scripts/upgrade.sh' --dev-tree '${DEV_TREE}'"
  else
    _upg_stamp_remedy="git clone https://github.com/purdygood-ai/pgai-agent-kanban.git '${HOME}/pgai-agent-kanban-src' && '${HOME}/pgai-agent-kanban-src/team/scripts/upgrade.sh' --dev-tree '${HOME}/pgai-agent-kanban-src'"
  fi
  # shellcheck source=lib/error_contract.sh
  source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/error_contract.sh"
  # BLOCK-WORTHY (docs/blocking-site-census.md): depositing a tree that
  # cannot stamp its own VERSION leaves the root half-upgraded -- new files,
  # the old VERSION, no migrations -- a state-corrupting partial upgrade.
  pgai_emit_error_contract \
    "upgrade.stamp-helper-missing" \
    "The source tree ${DEV_TREE} has no version-stamp helper at ${_UPG_STAMP_LIB}; without it the upgrade cannot write VERSION after depositing. Nothing has been deposited and ${KANBAN_ROOT} is unchanged." \
    "${_upg_stamp_remedy}"
  # CENSUS-ANCHOR: upgrade-stamp-helper-missing-01
  exit 1
fi
# shellcheck source=team/scripts/lib/version_stamp.sh
source "$_UPG_STAMP_LIB"
unset _UPG_STAMP_LIB

# ---------------------------------------------------------------------------
# Detect the installed crontab tier (when --wake-tier was NOT supplied).
#
# The result is reported only: a plain upgrade never applies a tier, so
# detection can never turn into an applied tier (the crontab Python check
# below changes at most the managed block's PATH line).
#
# Detection order:
#   1. crontab not available, no crontab installed, or no wake job line
#      (a non-comment line running wake.sh, wake-batch.sh or wake-now.sh)
#      → "none", whatever "# Tier:" header or cleanup lines remain.
#   2. "# Tier: <x>" header line in `crontab -l`.
#   3. Body-match against tier templates in $KANBAN_ROOT/templates/install/.
#   4. Wake job lines that match no tier → "custom" (no tier is invented).
#
# The crontab is read through PGAI_CRONTAB_CMD when set (the same seam
# lib/safe_overwrite.sh uses), else the crontab on PATH.
# ---------------------------------------------------------------------------
_detect_installed_tier() {
  local _crontab_cmd="${PGAI_CRONTAB_CMD:-crontab}"
  if ! command -v "$_crontab_cmd" >/dev/null 2>&1; then
    echo "none"; return 0
  fi

  local _raw
  _raw="$("$_crontab_cmd" -l 2>/dev/null)" || true
  if [[ -z "$_raw" ]]; then
    echo "none"; return 0
  fi

  # Strategy 1: no wake job line means no wake tier is installed. A header
  # left behind with only cleanup lines (or nothing) is not a tier.
  # Here-strings, not a pipe into grep -q: under pipefail an early grep -q
  # exit would fail the writer and read as "no match".
  local _job_lines
  _job_lines="$(grep -vE '^[[:space:]]*(#|[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=)' <<< "$_raw")" || true
  if ! grep -qE 'wake(-batch|-now)?\.sh' <<< "$_job_lines"; then
    echo "none"; return 0
  fi

  # Strategy 2: canonical "# Tier: <x>" header.
  local _tier_header
  _tier_header="$(printf '%s\n' "$_raw" \
    | grep -iE '^[[:space:]]*#[[:space:]]*Tier:[[:space:]]*(small|medium|large)' \
    | head -1 \
    | sed -E 's/^[[:space:]]*#[[:space:]]*Tier:[[:space:]]*//' \
    | tr '[:upper:]' '[:lower:]' \
    | tr -d '[:space:]')" || true
  case "$_tier_header" in
    small|medium|large) echo "$_tier_header"; return 0 ;;
  esac

  # Strategy 3: match installed crontab body against tier templates.
  local _templates_dir="${KANBAN_ROOT}/templates/install"
  local _tier
  for _tier in large medium small; do
    local _tmpl="${_templates_dir}/crontab-${_tier}.example"
    [[ -f "$_tmpl" ]] || continue

    local _total=0 _all_ok=true
    while IFS= read -r _tline; do
      [[ -z "$_tline" || "$_tline" =~ ^[[:space:]]*# || "$_tline" =~ ^[[:space:]]*[A-Z_]+= ]] && continue
      [[ "$_tline" != *"wake-batch.sh"* ]] && continue

      local _cron_expr _agent_tok _sleep_tok
      _cron_expr="$(printf '%s\n' "$_tline" | awk '{print $1,$2,$3,$4,$5}')"
      _agent_tok="$(printf '%s\n' "$_tline" | grep -oE -- '--agent=[a-z]+' | head -1)" || true
      _sleep_tok="$(printf '%s\n' "$_tline" | grep -oE -- '--sleep=[0-9]+' | head -1)" || true
      [[ -z "$_agent_tok" ]] && continue
      _total=$(( _total + 1 ))

      local _found=false
      while IFS= read -r _iline; do
        [[ "$_iline" != *"wake-batch.sh"* ]] && continue
        local _i_expr
        _i_expr="$(printf '%s\n' "$_iline" | awk '{print $1,$2,$3,$4,$5}')"
        [[ "$_i_expr" != "$_cron_expr" ]] && continue
        grep -qF -- "$_agent_tok" <<< "$_iline" || continue
        if [[ -n "$_sleep_tok" ]]; then
          grep -qF -- "$_sleep_tok" <<< "$_iline" || continue
        fi
        _found=true; break
      done <<< "$_raw"

      if [[ "$_found" != "true" ]]; then _all_ok=false; break; fi
    done < "$_tmpl"

    if [[ "$_all_ok" == "true" && "$_total" -gt 0 ]]; then
      echo "$_tier"; return 0
    fi
  done

  # Strategy 4: wake job lines exist but match no shipped tier.
  echo "custom"; return 0
}

_UPG_DETECTED_TIER=""
if [[ -z "$WAKE_TIER" ]]; then
  info "Detecting installed crontab tier (--wake-tier not supplied)..."
  _UPG_DETECTED_TIER="$(_detect_installed_tier)"
  info "Detected installed tier: ${_UPG_DETECTED_TIER} (crontab left untouched; pass --wake-tier to change it)"
fi

# ---------------------------------------------------------------------------
# Shared provider deploy helpers (team/scripts/lib/subagent_deploy.sh): the
# deposit's directory-current check, the skill staging step and the
# provider-agent wrapper and provider skill steps further down all use them.
# ---------------------------------------------------------------------------
_SUBAGENT_DEPLOY_LIB="$DEV_TREE/team/scripts/lib/subagent_deploy.sh"
if [[ -f "$_SUBAGENT_DEPLOY_LIB" ]]; then
  # shellcheck source=team/scripts/lib/subagent_deploy.sh
  source "$_SUBAGENT_DEPLOY_LIB"
else
  err "subagent_deploy.sh not found at $_SUBAGENT_DEPLOY_LIB"
  err "This file is required and ships with the kanban repo."
  exit 1
fi
unset _SUBAGENT_DEPLOY_LIB

# ---------------------------------------------------------------------------
# DEPOSIT — same tree as install.sh, protected items skipped.
#
# Helper: deposit_item <src-path> <kanban-root-relative-path> <label>
#   - Skips items that are in the protected set.
#   - Skips identical files silently, and a directory whose every source file
#     is already identical in place: deploy_tree_current, where files only in
#     the destination do not count and neither do the caches named in
#     _UPG_CACHE_NAMES; a comparator that cannot run counts as differing.
#   - With FORCE_UPGRADE=true: overwrites non-protected items without prompting.
#   - Without force and with a TTY: prompts [y]es/[N]o/[a]ll/[q]uit.
#   - Without force and without a TTY: skips with a message.
#   Every differing item left undeposited (no TTY, N, q) is recorded in
#   _DEPOSIT_SKIPPED; a non-empty list stops the run before the scheduler
#   hooks, the VERSION stamp and the migrations (see "PARTIAL DEPOSIT").
#   Before it writes, every installed file it is about to replace that
#   differs from the shipped one is recorded in _UPG_OVERWRITTEN (see
#   _upg_note_overwritten).
# ---------------------------------------------------------------------------
_DEPOSIT_BULK_CHOICE=""
_DEPOSIT_SKIPPED=()
_UPG_OVERWRITTEN=()

# Python bytecode and test caches: they differ between any two trees that ran
# Python, so neither the directory-current check below nor the orphan sweep
# after the deposit treats them as content. Names are matched as globs
# against a single path component.
_UPG_CACHE_NAMES=(__pycache__ '*.pyc' .pytest_cache)

# Kanban-root-relative directories the deposit below laid down from the
# source tree (filled in by the deposit loops), and the docs/ manifest
# entries it deposited. The orphan sweep scans exactly these.
_UPG_DEPOSITED_DIRS=()
_UPG_DEPOSITED_DOCS=()

# The deposit's directory-current check (deploy_tree_current in
# team/scripts/lib/subagent_deploy.sh, the one deployed-copy comparator) skips
# the caches above: one "--exclude <glob>" pair per _UPG_CACHE_NAMES entry.
_UPG_CACHE_EXCLUDES=()
for _upg_cache_name in "${_UPG_CACHE_NAMES[@]}"; do
  _UPG_CACHE_EXCLUDES+=(--exclude "$_upg_cache_name")
done
unset _upg_cache_name

# _upg_note_overwritten <src-path> <kanban-root-relative-path>
#
# Appends to _UPG_OVERWRITTEN each kanban-root-relative path the deposit of
# <src-path> onto <path> is about to replace while it differs from the
# shipped copy: the file itself, or each regular file under a directory item
# whose installed copy exists and differs (the caches in _UPG_CACHE_NAMES
# skipped). Files only one side holds are not overwrites. Reads only.
_upg_note_overwritten() {
  local src="$1" rel="$2" dst="${KANBAN_ROOT}/$2" f sub name
  if [[ -d "$src" ]]; then
    [[ -d "$dst" ]] || return 0
    local -a prune=()
    for name in "${_UPG_CACHE_NAMES[@]}"; do
      [[ ${#prune[@]} -gt 0 ]] && prune+=(-o)
      prune+=(-name "$name")
    done
    while IFS= read -r -d '' f; do
      sub="${f#"${src%/}/"}"
      [[ -f "$dst/$sub" ]] || continue
      cmp -s "$f" "$dst/$sub" || _UPG_OVERWRITTEN+=("$rel/$sub")
    done < <(find "${src%/}/" \( "${prune[@]}" \) -prune -o -type f -print0 2>/dev/null | LC_ALL=C sort -z)
  elif [[ -f "$dst" ]]; then
    cmp -s "$src" "$dst" || _UPG_OVERWRITTEN+=("$rel")
  fi
  return 0
}

deposit_item() {
  local src="$1"
  local rel_path="$2"
  local label="$3"
  local dst="${KANBAN_ROOT}/${rel_path}"

  # Skip protected items — the whole point of upgrade vs. install.
  if _is_protected_path "$rel_path"; then
    info "Protected (preserved): $label"
    return 0
  fi

  if [[ ! -e "$src" ]]; then
    warn "Source missing (skipping): $src"
    return 0
  fi

  # Identical file — always skip silently.
  if [[ -f "$src" && -f "$dst" ]] && cmp -s "$src" "$dst" 2>/dev/null; then
    return 0
  fi
  # Directory already current — every shipped file identical in place.
  if [[ -d "$src" && -d "$dst" ]] && deploy_tree_current "${_UPG_CACHE_EXCLUDES[@]}" "$src" "$dst"; then
    return 0
  fi

  # Bulk-quit: operator chose [q]uit earlier in this run.
  if [[ "$_DEPOSIT_BULK_CHOICE" == "quit" ]]; then
    warn "Skipped (quit): $label"
    _DEPOSIT_SKIPPED+=("$label")
    return 0
  fi

  if [[ -e "$dst" && "$FORCE_UPGRADE" != "true" ]]; then
    # Interactive prompt path.
    local _tty_ok=false
    if { exec 3<>/dev/tty; } 2>/dev/null; then
      exec 3>&-
      _tty_ok=true
    fi

    if [[ "$_tty_ok" != "true" ]]; then
      # No TTY and no --force: skip cleanly.
      err "  $dst differs from source but no TTY is available for prompting."
      err "  Re-run with --force to overwrite silently."
      warn "Skipped (no-TTY): $label"
      _DEPOSIT_SKIPPED+=("$label")
      return 0
    fi

    if [[ "$_DEPOSIT_BULK_CHOICE" != "all" ]]; then
      local _answer=""
      printf '  %s already exists. Overwrite? [y]es/[N]o/[a]ll/[q]uit: ' "$dst" > /dev/tty
      IFS= read -r _answer < /dev/tty || _answer=""
      case "$_answer" in
        [aA]*) _DEPOSIT_BULK_CHOICE="all" ;;
        [qQ]*) _DEPOSIT_BULK_CHOICE="quit"; warn "Skipped (quit): $label"; _DEPOSIT_SKIPPED+=("$label"); return 0 ;;
        [yY]*) : ;; # proceed
        *)     warn "Skipped: $label"; _DEPOSIT_SKIPPED+=("$label"); return 0 ;;
      esac
    fi
  fi

  # Write the file or directory tree, noting what it replaces.
  _upg_note_overwritten "$src" "$rel_path"
  if [[ -d "$src" ]]; then
    mkdir -p "$dst"
    cp -r "$src/." "$dst/"
  else
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
  fi
  ok "Upgraded: $label"
}

# ---------------------------------------------------------------------------
# Running wakes: named, never waited for (see RUNNING WAKES ARE NAMED above).
#
# _upg_warn_running_wakes reads the held wake locks through the source tree's
# own lock library, in a subshell so its traps and settings stay there, and
# prints one warning on stderr when a wake chain holds a project's lock. Any
# failure to read is silent: the check never stops the upgrade.
# ---------------------------------------------------------------------------
_upg_warn_running_wakes() {
  local lib listing state name pid op task project
  local -a running=()
  lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/lock_provenance.sh"
  [[ -f "$lib" ]] || return 0
  listing="$( (source "$lib" && pgai_lock_held_wake_locks "$KANBAN_ROOT") 2>/dev/null )" || true
  while IFS=$'\t' read -r state name pid op task _; do
    [[ "$name" == repo-wake-*.lock ]] || continue
    project="${name#repo-wake-}"
    project="${project%.lock}"
    case "$state" in
      held)
        [[ "$op" == wake-chain:* ]] || continue
        if [[ "$task" == "-" || "$task" == "none" ]]; then
          running+=("project ${project} (pid ${pid})")
        else
          running+=("project ${project}, task ${task} (pid ${pid})")
        fi
        ;;
      unreadable) running+=("project ${project} (its lock record cannot be read)") ;;
    esac
  done <<< "$listing"
  [[ ${#running[@]} -gt 0 ]] || return 0
  local joined count="${#running[@]}"
  joined="$(printf '%s; ' "${running[@]}")"
  joined="${joined%; }"
  if [[ "$count" -eq 1 ]]; then
    warn "WARNING: 1 wake is running while its files are replaced: ${joined}." >&2
    warn "WARNING: Check that task when it ends. To upgrade a quiet install, run $(printf '%q' "$KANBAN_ROOT/scripts/halt-global.sh") first and wait for the running tasks." >&2
  else
    warn "WARNING: ${count} wakes are running while their files are replaced: ${joined}." >&2
    warn "WARNING: Check those tasks when they end. To upgrade a quiet install, run $(printf '%q' "$KANBAN_ROOT/scripts/halt-global.sh") first and wait for the running tasks." >&2
  fi
  return 0
}
_upg_warn_running_wakes

# ---------------------------------------------------------------------------
# Source tree: same items as install.sh deposits.
#
# The deposit is the first step that writes to the root: from here on a
# failed run keeps its pre-upgrade backup and _cleanup prints the restore
# command.
# ---------------------------------------------------------------------------
_UPG_DEPOSIT_STARTED=true
info ""
info "Depositing upgraded kanban tree..."

for item in README.md DIRECTIVES.md OVERVIEW.md SOP-core.md roles scripts pm-agent workflows pgai_agent_kanban halt_after templates demos config read-order; do
  src="${DEV_TREE}/team/$item"
  [[ -e "$src" ]] || { warn "Source missing (skipping): team/$item"; continue; }
  deposit_item "$src" "$item" "team/$item"
  if [[ -d "$src" ]] && ! _is_protected_path "$item"; then
    _UPG_DEPOSITED_DIRS+=("$item")
  fi
done

# ---------------------------------------------------------------------------
# docs/ reference set: same manifest install.sh reads, delivered through
# deposit_item so its backup, protected-item and identical-file-skip
# semantics apply exactly as they do to the team/ items above. docs/ is a
# repository-root directory, not a team/ subdirectory, so it needs its own
# loop here — resolving these paths against ${DEV_TREE}/team/ would look for
# files that do not exist.
# ---------------------------------------------------------------------------
DOCS_MANIFEST="${DEV_TREE}/team/config/docs-manifest.txt"
DOCS_TO_DEPOSIT=()
if [[ ! -f "$DOCS_MANIFEST" ]]; then
  # Tolerant, like every "Source missing" check in the loop above: an older
  # dev tree checked out from before this manifest existed should not fail
  # the whole upgrade over a set of reference docs it never shipped either.
  warn "Docs manifest not found (skipping docs/ deposit): $DOCS_MANIFEST"
else
  while IFS= read -r doc_line; do
    doc_line="${doc_line%%#*}"
    doc_line="${doc_line#"${doc_line%%[![:space:]]*}"}"
    doc_line="${doc_line%"${doc_line##*[![:space:]]}"}"
    [[ -z "$doc_line" ]] && continue
    DOCS_TO_DEPOSIT+=("$doc_line")
  done < "$DOCS_MANIFEST"
fi

for doc_item in "${DOCS_TO_DEPOSIT[@]}"; do
  src="${DEV_TREE}/docs/${doc_item}"
  [[ -e "$src" ]] || { warn "Source missing (skipping): docs/$doc_item"; continue; }
  deposit_item "$src" "docs/$doc_item" "docs/$doc_item"
  _UPG_DEPOSITED_DOCS+=("${doc_item%/}")
done
unset doc_item DOCS_MANIFEST DOCS_TO_DEPOSIT doc_line

# ---------------------------------------------------------------------------
# Agent-file staging: subagents/ (one <name>.md per agent and the
# MANIFEST.txt naming them) is a repository-root directory like docs/, laid
# down at $KANBAN_ROOT/subagents/ through deposit_item so scripts/
# install-agents.sh can deploy the installed version's agent files into a
# provider home without a source tree. It is not an orphan-sweep root: the
# sweep resolves its paths under team/, and install-agents.sh deploys only
# the names MANIFEST.txt lists. The provider deploy below still copies from
# ${DEV_TREE}/subagents.
# ---------------------------------------------------------------------------
if [[ -d "${DEV_TREE}/subagents" ]]; then
  deposit_item "${DEV_TREE}/subagents" "subagents" "subagents"
fi

# Refresh example templates (active configs derived from these are preserved).
# project.cfg_example is published from team/config/project.cfg_example, the
# one copy of its text (deposited above as config/project.cfg_example, which
# create-project.sh and add-project.sh render each new project.cfg from). An
# existing project's own project.cfg is never touched here.
for example in kanban.cfg_example shell-env_example secrets_example projects.cfg_example project.cfg_example claude-env_example; do
  src="${DEV_TREE}/$example"
  [[ "$example" == "project.cfg_example" ]] && src="${DEV_TREE}/team/config/project.cfg_example"
  [[ -e "$src" ]] || continue
  deposit_item "$src" "$example" "$example"
done

# ---------------------------------------------------------------------------
# Seed claude-env from template (no-clobber), same idiom as install.sh's
# fresh-install "Seed claude-env from template" block.
#
# claude-env is in PROTECTED_FILES above, so deposit_item never overwrites an
# existing one — but deposit_item also never CREATES a missing one, since
# protected paths short-circuit before the copy. An install upgrading from
# before claude-env existed as a shipped file would otherwise never get it
# at all. This block closes that gap: create-if-absent only, using the
# claude-env_example that was just refreshed above. An operator's existing
# claude-env — hand-tuned, possibly mid-upgrade-run — is never touched.
# ---------------------------------------------------------------------------
_claude_env_template="${DEV_TREE}/claude-env_example"
if [[ ! -f "${KANBAN_ROOT}/claude-env" ]]; then
  if [[ -f "$_claude_env_template" ]]; then
    cp "$_claude_env_template" "${KANBAN_ROOT}/claude-env"
    ok "Initialized: claude-env (from claude-env_example)"
  else
    warn "Source missing (skipping): claude-env_example — claude-env not initialized"
  fi
fi
unset _claude_env_template

# ---------------------------------------------------------------------------
# SKILL STAGING — refresh the shipped skills in $KANBAN_ROOT/skills/ (see
# SKILL STAGING in the header).
#
# skills/ is a repository-root directory, like docs/, so the team/ item loop
# never reaches it and the orphan sweep never scans it. Each shipped skill
# (skills/<provider>/<name>/ holding a SKILL.md, as list_shipped_skills
# enumerates them) goes through deposit_item as one directory item labelled
# skills/<provider>/<name>: identical in place is skipped (a file only the
# staged copy has does not count), --force overwrites, and otherwise a
# differing skill is prompted for or, with no TTY, recorded in
# _DEPOSIT_SKIPPED so the run stops at PARTIAL DEPOSIT naming it.
#
# Formerly shipped: a <provider>/<name> the previous record names
# (deploy_record_skills) that this tree no longer ships. It is deleted only
# when deploy_record_unedited proves the staged copy is exactly the one last
# shipped; otherwise it is kept, named, and dropped from the new record, so
# later runs treat it as the operator's. A symlinked skill is kept: what it
# points at was not laid down here.
#
# Operator-owned: every other directory under skills/<provider>/. Only
# listed; nothing below this point writes, renames or deletes under it.
#
# The record ($KANBAN_ROOT/.installed-skills, the same file install.sh
# writes) is rewritten by deploy_record_write from this tree's copies.
# A tree that ships no skills changes nothing here: no removal is made on
# its strength and the earlier record stays usable.
# ---------------------------------------------------------------------------
INSTALLED_SKILLS_STATE="$KANBAN_ROOT/.installed-skills"
_UPG_SHIPPED_SKILLS=()     # <provider>/<name> this tree ships
_UPG_SKILLS_REMOVED=()     # formerly shipped, unedited: deleted from staging
_UPG_SKILLS_KEPT=()        # formerly shipped, edited: kept in staging
_UPG_OPERATOR_SKILLS=()    # operator-owned: left alone

# _upg_skill_listed <provider/name> [<item>...]
# Returns 0 when <provider/name> is one of the items.
_upg_skill_listed() {
  local want="$1" item
  shift
  for item in "$@"; do
    [[ "$item" == "$want" ]] && return 0
  done
  return 1
}

_upg_skills_source="$DEV_TREE/skills"
while IFS= read -r _upg_skill; do
  [[ -n "$_upg_skill" ]] && _UPG_SHIPPED_SKILLS+=("$_upg_skill")
done < <(list_shipped_skills "$_upg_skills_source")

info ""
if [[ ${#_UPG_SHIPPED_SKILLS[@]} -eq 0 ]]; then
  info "Skill staging: this tree ships no skills under $_upg_skills_source; the staging directory and $INSTALLED_SKILLS_STATE are left as they are"
else
  info "Skill staging: refreshing ${#_UPG_SHIPPED_SKILLS[@]} shipped skill(s) in $KANBAN_ROOT/skills"
  for _upg_skill in "${_UPG_SHIPPED_SKILLS[@]}"; do
    deposit_item "$_upg_skills_source/$_upg_skill" "skills/$_upg_skill" "skills/$_upg_skill"
  done

  while IFS= read -r _upg_skill; do
    [[ -n "$_upg_skill" ]] || continue
    _upg_skill_listed "$_upg_skill" "${_UPG_SHIPPED_SKILLS[@]+"${_UPG_SHIPPED_SKILLS[@]}"}" && continue
    _upg_skill_dir="$KANBAN_ROOT/skills/$_upg_skill"
    [[ -e "$_upg_skill_dir" || -L "$_upg_skill_dir" ]] || continue
    if [[ ! -L "$_upg_skill_dir" && -d "$_upg_skill_dir" ]] \
        && deploy_record_unedited "$INSTALLED_SKILLS_STATE" "$KANBAN_ROOT" "skills/$_upg_skill"; then
      rm -rf -- "$_upg_skill_dir"
      ok "Removed formerly shipped skill: skills/$_upg_skill (no longer shipped; byte-identical to the copy last shipped)"
      _UPG_SKILLS_REMOVED+=("$_upg_skill")
    else
      warn "Kept formerly shipped skill: skills/$_upg_skill -- no longer shipped, but it differs from the copy last shipped (edited, or holds files that copy did not), so it is now yours. Remove it if unwanted: rm -r -- '$_upg_skill_dir'"
      _UPG_SKILLS_KEPT+=("$_upg_skill")
    fi
  done < <(deploy_record_skills "$INSTALLED_SKILLS_STATE")

  _upg_skill_record_paths=()
  for _upg_skill in "${_UPG_SHIPPED_SKILLS[@]}"; do
    _upg_skill_record_paths+=("skills/$_upg_skill")
  done
  if deploy_record_write "$INSTALLED_SKILLS_STATE" "$DEV_TREE" \
      "skills shipped to the staging directory by upgrade.sh" "${_upg_skill_record_paths[@]}"; then
    info "Updated installed-skills state file: $INSTALLED_SKILLS_STATE"
  else
    warn "Skill staging: $INSTALLED_SKILLS_STATE was not updated; a later upgrade removes no formerly shipped skill on its strength."
  fi
fi

for _upg_skill_dir in "$KANBAN_ROOT"/skills/[!.]*/[!.]*; do
  [[ -d "$_upg_skill_dir" ]] || continue
  _upg_skill="${_upg_skill_dir#"$KANBAN_ROOT/skills/"}"
  _upg_skill_listed "$_upg_skill" "${_UPG_SHIPPED_SKILLS[@]+"${_UPG_SHIPPED_SKILLS[@]}"}" && continue
  _upg_skill_listed "$_upg_skill" "${_UPG_SKILLS_KEPT[@]+"${_UPG_SKILLS_KEPT[@]}"}" && continue
  info "Operator-owned skill (left alone): skills/$_upg_skill"
  _UPG_OPERATOR_SKILLS+=("$_upg_skill")
done
unset _upg_skills_source _upg_skill _upg_skill_dir _upg_skill_record_paths

# ---------------------------------------------------------------------------
# Ensure runtime directories exist (never delete, only create if missing).
# ---------------------------------------------------------------------------
info ""
info "Ensuring runtime directories..."

for _rdir in \
    logs \
    logs/agents \
    logs/debug \
    logs/debug/archive \
    locks; do
  if [[ ! -d "${KANBAN_ROOT}/${_rdir}" ]]; then
    mkdir -p "${KANBAN_ROOT}/${_rdir}"
    ok "Created runtime dir: ${_rdir}"
  fi
done

for _log_role in coder tester pm cm writer po; do
  if [[ ! -d "${KANBAN_ROOT}/logs/training/${_log_role}" ]]; then
    mkdir -p "${KANBAN_ROOT}/logs/training/${_log_role}"
  fi
done
unset _log_role _rdir

# Seed per-project log subdirs for all registered projects (idempotent).
# Names come from projects_cfg_list (lib/projects.sh beside this script,
# sourced above), so an INI and a colon-legacy registry both seed.
_projects_cfg_file="${KANBAN_ROOT}/projects.cfg"
if [[ -f "$_projects_cfg_file" ]]; then
  _pnames=""
  if declare -F projects_cfg_list >/dev/null 2>&1; then
    # A registry with no projects lists nothing; that is not an error here.
    _pnames="$(projects_cfg_list --registration-order 2>/dev/null)" || _pnames=""
  else
    warn "Registry reader (lib/projects.sh beside upgrade.sh) not loaded — per-project log subdir seeding skipped"
  fi
  while IFS= read -r _pname; do
    [[ -z "$_pname" ]] && continue
    _plog_dir="${KANBAN_ROOT}/projects/${_pname}/logs"
    mkdir -p "${_plog_dir}/debug/archive"
    mkdir -p "${_plog_dir}/training"
  done <<< "$_pnames"
fi
unset _projects_cfg_file _pnames _pname _plog_dir

# ---------------------------------------------------------------------------
# Refresh registered projects' seeded intake templates (see SEEDED INTAKE
# TEMPLATES in the header). Runs after the deposit above, through the
# INSTALLED scripts/lib/pp_run_ops.sh with PYTHONPATH cleared, so the
# installed pgai_agent_kanban.ops module reads the installed
# templates/project/ set -- never this dev tree's. Idempotent: a re-run over
# current copies writes nothing and prints one no-op line. A failure warns
# and the upgrade carries on: a stale template copy is a quality issue, not
# a broken install.
# ---------------------------------------------------------------------------
if [[ -f "$KANBAN_ROOT/scripts/lib/pp_run_ops.sh" ]]; then
  if ! PYTHONPATH="" bash "$KANBAN_ROOT/scripts/lib/pp_run_ops.sh" pgai_agent_kanban.ops \
      refresh_seeded_templates --kanban-root="$KANBAN_ROOT"; then
    warn "Seeded template refresh reported problems (see the lines above); other projects were still refreshed."
    warn "Re-run it after fixing the cause: bash \"$KANBAN_ROOT/scripts/lib/pp_run_ops.sh\" pgai_agent_kanban.ops refresh_seeded_templates --kanban-root=\"$KANBAN_ROOT\""
  fi
else
  warn "Seeded template refresh skipped: $KANBAN_ROOT/scripts/lib/pp_run_ops.sh not installed"
fi

# ---------------------------------------------------------------------------
# Make scripts executable (idempotent).
# ---------------------------------------------------------------------------
if [[ -d "$KANBAN_ROOT/scripts" ]]; then
  chmod +x "$KANBAN_ROOT/scripts/"*.sh 2>/dev/null || true
fi

# ---------------------------------------------------------------------------
# briefs/ directory — ensure-if-missing.
# ---------------------------------------------------------------------------
if [[ ! -d "$KANBAN_ROOT/briefs" ]]; then
  mkdir -p "$KANBAN_ROOT/briefs"
  touch "$KANBAN_ROOT/briefs/.gitkeep"
  ok "Created: briefs/ directory"
fi

# ---------------------------------------------------------------------------
# Provider-agent wrapper deployment (opt-in; protected unless flag is passed).
#
# The deployed wrappers under $CLAUDE_CONFIG_DIR/agents/ (default
# ~/.claude/agents/) and $CODEX_HOME/agents/ (default ~/.codex/agents/) are in
# the protected set by default; provider_agents_dir (team/scripts/lib/subagent_deploy.sh) names
# each provider's directory.  Passing --add-claude-agents / --add-codex-agents
# explicitly OPTs IN to refreshing those wrappers for the named provider.
# Without the flag, NOTHING is written under the provider directory. The
# step walks kanban.cfg [providers] available; a flag for a provider that
# list does not name adds it for this run, with a notice naming it
# (deploy_flagged_providers), so an explicit flag is never ignored.
#
# An opted-in provider is deployed by deploy_provider_wrappers, the deploy
# and obsolete-wrapper removal install.sh runs too; both live in
# team/scripts/lib/subagent_deploy.sh.
#
# On that protected path the deployed wrappers are still compared, read-only
# (deploy_drift in team/scripts/lib/subagent_deploy.sh), with the
# ones this tree ships under subagents/: each missing or differing wrapper
# gets a warning naming provider and file plus the runnable refresh command,
# and an all-match result says the wrappers are current. A provider whose
# agents directory does not exist is neither compared nor created. The final
# summary reports one line per provider from the same results.
#
# Once opted in, the target agents directory is always created via mkdir -p
# (ensure_deploy_dir in team/scripts/lib/subagent_deploy.sh) when
# absent, before any wrapper is copied — a missing directory never causes a
# silent no-op. Creation failure (permissions, read-only HOME) fails loud
# naming the path and exits non-zero. Narration: "created <path>" once if
# the directory had to be created, then "deployed N wrapper(s)" always.
# ---------------------------------------------------------------------------
_SUBAGENT_INI_PARSER_LIB="$DEV_TREE/team/scripts/lib/ini_parser.sh"
_upg_configured_providers=""
if [[ -f "$_SUBAGENT_INI_PARSER_LIB" ]] && [[ -f "$KANBAN_ROOT/kanban.cfg" ]]; then
  # shellcheck source=team/scripts/lib/ini_parser.sh
  source "$_SUBAGENT_INI_PARSER_LIB"
  _upg_configured_providers="$(read_ini "$KANBAN_ROOT/kanban.cfg" providers available "")"
fi
[[ -z "$_upg_configured_providers" ]] && _upg_configured_providers="claude codex"
unset _SUBAGENT_INI_PARSER_LIB

# The configured providers, plus any whose --add-<provider>-agents was passed.
deploy_flagged_providers "Provider-agent wrappers" agents "$_upg_configured_providers" \
  "$ADD_CLAUDE_AGENTS" "$ADD_CODEX_AGENTS"
_subagent_providers="$DEPLOY_STEP_PROVIDERS"

SUBAGENT_MANIFEST="$DEV_TREE/subagents/MANIFEST.txt"
CURRENT_SUBAGENTS=()
while IFS= read -r line; do
  CURRENT_SUBAGENTS+=("$line")
done < <(deploy_read_names "$SUBAGENT_MANIFEST")

INSTALLED_AGENTS_STATE="$KANBAN_ROOT/.installed-subagents"

_ANY_PROVIDER_FLAG_SET=false
# One entry per provider, printed under "Protected (preserved)" in the final
# summary (e.g. "claude: current (7 wrappers match the shipped copies)").
_WRAPPER_SUMMARY_LINES=()

# _report_protected_wrapper_drift <provider>
#
# Protected path for a provider whose opt-in flag was not passed. Compares
# the deployed wrappers with $DEV_TREE/subagents/ through
# deploy_drift, which only reads, then narrates:
#   - agents directory absent: one skip line; not compared, not created.
#   - drift: one warning per missing or differing wrapper, naming
#     <provider>/<name>.md and the refresh command
#     ($KANBAN_ROOT/scripts/upgrade.sh --add-<provider>-agents, followed by
#     --dev-tree <path> when this run was given one, so it reads the same
#     source tree).
#   - no drift: one line saying the wrappers are current.
# Appends the provider's outcome to _WRAPPER_SUMMARY_LINES. Writes nothing
# under any provider agents directory.
_report_protected_wrapper_drift() {
  local provider="$1"
  local agents_dir refresh_cmd drift state name
  local -a drifted=()
  agents_dir="$(provider_agents_dir "$provider")"
  refresh_cmd="$KANBAN_ROOT/scripts/upgrade.sh --add-${provider}-agents"
  if argparse_has "dev-tree"; then
    refresh_cmd+=" --dev-tree $(printf '%q' "$(realpath -m -- "${ARGPARSE_FLAGS[dev-tree]}")")"
  fi

  if [[ ! -d "$agents_dir" ]]; then
    info "Provider-agent wrappers: skipping $provider (protected; no agents directory at $agents_dir, so nothing to compare)"
    _WRAPPER_SUMMARY_LINES+=("$provider: not compared (no agents directory at $agents_dir)")
    return 0
  fi
  if [[ ${#CURRENT_SUBAGENTS[@]} -eq 0 ]]; then
    info "Provider-agent wrappers: skipping $provider (protected; no wrappers listed in $SUBAGENT_MANIFEST to compare)"
    _WRAPPER_SUMMARY_LINES+=("$provider: not compared (no wrappers listed in subagents/MANIFEST.txt)")
    return 0
  fi

  drift="$(deploy_drift --suffix .md "$DEV_TREE/subagents" "$agents_dir" "${CURRENT_SUBAGENTS[@]}")" || drift=""
  while read -r state name; do
    [[ -n "$name" ]] || continue
    drifted+=("$provider/$name.md")
    if [[ "$state" == "missing" ]]; then
      warn "Agent wrapper out of date: $provider/$name.md (missing from $agents_dir) -- refresh: $refresh_cmd"
    else
      warn "Agent wrapper out of date: $provider/$name.md (differs from subagents/$name.md) -- refresh: $refresh_cmd"
    fi
  done <<< "$drift"

  if [[ ${#drifted[@]} -eq 0 ]]; then
    info "Provider-agent wrappers: $provider wrappers current (all ${#CURRENT_SUBAGENTS[@]} match subagents/; protected, nothing written)"
    _WRAPPER_SUMMARY_LINES+=("$provider: current (${#CURRENT_SUBAGENTS[@]} wrappers match the shipped copies)")
  else
    info "Provider-agent wrappers: $provider has ${#drifted[@]} out-of-date wrapper(s); protected, nothing written"
    local joined
    joined="$(printf '%s, ' "${drifted[@]}")"
    _WRAPPER_SUMMARY_LINES+=("$provider: ${#drifted[@]} out of date (${joined%, }) -- refresh: $refresh_cmd")
  fi
  return 0
}

info ""

for _provider in $_subagent_providers; do
  case "$_provider" in
    claude)
      if [[ "$ADD_CLAUDE_AGENTS" != "true" ]]; then
        _report_protected_wrapper_drift claude
        continue
      fi
      ;;
    codex)
      if [[ "$ADD_CODEX_AGENTS" != "true" ]]; then
        _report_protected_wrapper_drift codex
        continue
      fi
      ;;
    *)
      info "Provider-agent wrappers: skipping unknown provider '$_provider' (no explicit opt-in flag)"
      continue
      ;;
  esac
  _ANY_PROVIDER_FLAG_SET=true

  _deploy_rc=0
  deploy_provider_wrappers "$_provider" "$DEV_TREE/subagents" "$INSTALLED_AGENTS_STATE" \
    "$FORCE_UPGRADE" false "${CURRENT_SUBAGENTS[@]+"${CURRENT_SUBAGENTS[@]}"}" || _deploy_rc=$?
  case "$_deploy_rc" in
    0) _WRAPPER_SUMMARY_LINES+=("$_provider: refreshed (--add-${_provider}-agents)") ;;
    3) _WRAPPER_SUMMARY_LINES+=("$_provider: not refreshed (CLI binary not found on PATH)") ;;
    *) exit 1 ;; # the agents directory could not be created (named above)
  esac
done

# Update .installed-subagents state file when at least one provider ran.
if [[ "$_ANY_PROVIDER_FLAG_SET" == "true" ]] && [[ ${#CURRENT_SUBAGENTS[@]} -gt 0 ]]; then
  if deploy_wrapper_record_write "$INSTALLED_AGENTS_STATE" upgrade.sh "${CURRENT_SUBAGENTS[@]}"; then
    info "Updated installed-subagents state file: $INSTALLED_AGENTS_STATE"
  fi
fi

unset _provider _deploy_rc _subagent_providers _ANY_PROVIDER_FLAG_SET

# ---------------------------------------------------------------------------
# Overwritten list: every installed file the deposit replaced while it
# differed from the shipped copy, one kanban-root-relative path per line, in
# logs/upgrade-<UTC timestamp>-overwritten.txt. Written before PARTIAL
# DEPOSIT, so a run that stops there still names what it already replaced;
# nothing is written when no installed file differed. The summary's
# "Overwritten:" line names the file.
# ---------------------------------------------------------------------------
_UPG_OVERWRITTEN_LIST=""
if [[ ${#_UPG_OVERWRITTEN[@]} -gt 0 ]]; then
  _upg_overwritten_path="${KANBAN_ROOT}/logs/upgrade-$(date -u +%Y%m%dT%H%M%SZ)-overwritten.txt"
  if mkdir -p "${KANBAN_ROOT}/logs" && printf '%s\n' "${_UPG_OVERWRITTEN[@]}" > "$_upg_overwritten_path"; then
    _UPG_OVERWRITTEN_LIST="$_upg_overwritten_path"
    info "Overwritten: ${#_UPG_OVERWRITTEN[@]} installed file(s) that differed from the shipped copy; listed in ${_UPG_OVERWRITTEN_LIST}"
  else
    warn "Could not write the list of ${#_UPG_OVERWRITTEN[@]} overwritten file(s) to ${_upg_overwritten_path}; the first is ${_UPG_OVERWRITTEN[0]}"
  fi
  unset _upg_overwritten_path
fi

# ---------------------------------------------------------------------------
# PARTIAL DEPOSIT: stop before the hooks, the VERSION stamp and migrations.
#
# deposit_item records every differing item it left undeposited (no TTY and
# no --force, or an N / q answer). Stamping VERSION over such a root would
# claim a version whose files are not all in place, and the migrations for
# that version would be selected out of every later run's range. So the run
# stops here: VERSION keeps the old version, the crontab and pseudocron are
# untouched, and the --force re-run selects every migration from the old
# version.
# ---------------------------------------------------------------------------
if [[ ${#_DEPOSIT_SKIPPED[@]} -gt 0 ]]; then
  _upg_skip_list="$(printf '%s, ' "${_DEPOSIT_SKIPPED[@]:0:10}")"
  _upg_skip_list="${_upg_skip_list%, }"
  if [[ ${#_DEPOSIT_SKIPPED[@]} -gt 10 ]]; then
    _upg_skip_list+=" and $(( ${#_DEPOSIT_SKIPPED[@]} - 10 )) more"
  fi
  _upg_old_version="$(tr -d '[:space:]' < "$KANBAN_ROOT/VERSION" 2>/dev/null || true)"
  _upg_rerun_dev_tree="${_UPG_ORIGINAL_DEV_TREE:-$DEV_TREE}"
  _upg_rerun="PGAI_AGENT_KANBAN_ROOT_PATH='${KANBAN_ROOT}' '${KANBAN_ROOT}/scripts/upgrade.sh'"
  [[ -n "$REQUESTED_VERSION" ]] && _upg_rerun+=" '${REQUESTED_VERSION}'"
  _upg_rerun+=" --dev-tree '${_upg_rerun_dev_tree}'"
  [[ -n "$WAKE_TIER" ]] && _upg_rerun+=" --wake-tier ${WAKE_TIER}"
  [[ "$ADD_CLAUDE_SKILLS" == "true" ]] && _upg_rerun+=" --add-claude-skills"
  [[ "$ADD_CODEX_SKILLS" == "true" ]] && _upg_rerun+=" --add-codex-skills"
  _upg_rerun+=" --force"
  # shellcheck source=lib/error_contract.sh
  source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/error_contract.sh"
  # BLOCK-WORTHY (docs/blocking-site-census.md): stamping VERSION over a
  # partly deposited root records a version whose files are not all in
  # place and drops that version's migrations from every later run's range
  # -- a state-corrupting partial upgrade.
  pgai_emit_error_contract \
    "upgrade.partial-deposit" \
    "The upgrade left ${#_DEPOSIT_SKIPPED[@]} changed item(s) undeposited (no TTY and no --force, or an N/q answer): ${_upg_skip_list}. It stopped before the crontab/pseudocron hooks, the VERSION stamp and the migrations: VERSION is still ${_upg_old_version:-unset} and no migration ran. Re-run with --force to deposit everything and finish. That --force re-run overwrites every changed shipped file, local edits included (the pre-upgrade backup tarball keeps the old copies), and moves files the release does not ship out of the deposited directories to retired/<UTC timestamp>/." \
    "${_upg_rerun}"
  # CENSUS-ANCHOR: upgrade-partial-deposit-01
  exit 1
fi

# ---------------------------------------------------------------------------
# Provider skills (opt-in; protected unless --add-<provider>-skills is passed).
#
# Runs after PARTIAL DEPOSIT, so the staging directory it installs from holds
# every shipped skill this run deposits. The provider skill homes
# ($CLAUDE_CONFIG_DIR/skills/, default ~/.claude/skills/, and
# $CODEX_HOME/skills/, default ~/.codex/skills/, named by provider_skills_dir)
# are in the protected set by default, as the agent wrapper directories are:
#
#   - No flag: nothing under the home is written or created. An existing
#     home is compared, read-only (deploy_drift), with the skills this tree
#     ships for that provider; each missing or differing skill is warned by
#     <provider>/<name> with the refresh command, and an all-match result
#     says the skills are current. A home that does not exist is neither
#     compared nor created.
#   - --add-<provider>-skills: the installed scripts/install-skills.sh runs
#     with --provider <provider> --force against this root, installing every
#     skill in the staging directory (shipped and operator-owned) into that
#     home. A provider whose CLI binary is not on PATH is skipped with a
#     notice, as the wrapper deploy skips it. A failed install is warned with
#     the re-run command and the upgrade carries on: the kanban root is
#     already complete, and only the provider home is behind. A provider
#     kanban.cfg [providers] available does not list is still installed when
#     its flag is passed, after a notice naming it.
#
# The final summary reports one line per provider from these results.
# ---------------------------------------------------------------------------
_SKILL_SUMMARY_LINES=()
_UPG_INSTALL_SKILLS_SH="$KANBAN_ROOT/scripts/install-skills.sh"

# _report_protected_skill_drift <provider>
#
# Protected path for a provider whose --add-<provider>-skills flag was not
# passed: compares the provider skill home with $DEV_TREE/skills/<provider>/
# through deploy_drift, which only reads, narrates the result and appends the
# provider's summary line to _SKILL_SUMMARY_LINES. Writes nothing.
_report_protected_skill_drift() {
  local provider="$1"
  local home refresh_cmd drift state name skill
  local -a names=() drifted=()
  home="$(provider_skills_dir "$provider")"
  refresh_cmd="$_UPG_INSTALL_SKILLS_SH --provider $provider --force"

  for skill in "${_UPG_SHIPPED_SKILLS[@]+"${_UPG_SHIPPED_SKILLS[@]}"}"; do
    [[ "$skill" == "$provider/"* ]] && names+=("${skill#"$provider/"}")
  done
  if [[ ${#names[@]} -eq 0 ]]; then
    info "Provider skills: skipping $provider (protected; this tree ships no $provider skills to compare)"
    _SKILL_SUMMARY_LINES+=("$provider: not compared (no $provider skills shipped)")
    return 0
  fi
  if [[ ! -d "$home" ]]; then
    info "Provider skills: skipping $provider (protected; no skills directory at $home, so nothing to compare)"
    _SKILL_SUMMARY_LINES+=("$provider: not compared (no skills directory at $home) -- install: $refresh_cmd")
    return 0
  fi

  drift="$(deploy_drift "$DEV_TREE/skills/$provider" "$home" "${names[@]}")" || drift=""
  while read -r state name; do
    [[ -n "$name" ]] || continue
    drifted+=("$provider/$name")
    if [[ "$state" == "missing" ]]; then
      warn "Skill out of date: $provider/$name (missing from $home) -- refresh: $refresh_cmd"
    else
      warn "Skill out of date: $provider/$name (differs from skills/$provider/$name) -- refresh: $refresh_cmd"
    fi
  done <<< "$drift"

  if [[ ${#drifted[@]} -eq 0 ]]; then
    info "Provider skills: $provider skills current (all ${#names[@]} match skills/$provider/; protected, nothing written)"
    _SKILL_SUMMARY_LINES+=("$provider: current (${#names[@]} skill(s) match the shipped copies)")
  else
    info "Provider skills: $provider has ${#drifted[@]} out-of-date skill(s); protected, nothing written"
    local joined
    joined="$(printf '%s, ' "${drifted[@]}")"
    _SKILL_SUMMARY_LINES+=("$provider: ${#drifted[@]} out of date (${joined%, }) -- refresh: $refresh_cmd")
  fi
  return 0
}

info ""
# The configured providers, plus any whose --add-<provider>-skills was passed.
deploy_flagged_providers "Provider skills" skills "$_upg_configured_providers" \
  "$ADD_CLAUDE_SKILLS" "$ADD_CODEX_SKILLS"
_upg_skill_providers="$DEPLOY_STEP_PROVIDERS"
unset _upg_configured_providers
for _provider in $_upg_skill_providers; do
  case "$_provider" in
    claude) _upg_skill_flag="$ADD_CLAUDE_SKILLS" ;;
    codex)  _upg_skill_flag="$ADD_CODEX_SKILLS" ;;
    *)
      info "Provider skills: skipping unknown provider '$_provider' (no explicit opt-in flag)"
      continue
      ;;
  esac
  if [[ "$_upg_skill_flag" != "true" ]]; then
    _report_protected_skill_drift "$_provider"
    continue
  fi

  _upg_skill_cmd="$_UPG_INSTALL_SKILLS_SH --provider $_provider --force"
  _upg_skill_rc=0
  deploy_provider_skills "$_provider" "$KANBAN_ROOT" false || _upg_skill_rc=$?
  case "$_upg_skill_rc" in
    0) _SKILL_SUMMARY_LINES+=("$_provider: refreshed (--add-${_provider}-skills)") ;;
    3) _SKILL_SUMMARY_LINES+=("$_provider: not refreshed (CLI binary not found on PATH)") ;;
    4) _SKILL_SUMMARY_LINES+=("$_provider: not refreshed ($_UPG_INSTALL_SKILLS_SH not installed)") ;;
    *) _SKILL_SUMMARY_LINES+=("$_provider: refresh failed (install-skills.sh exit $DEPLOY_SKILLS_RC) -- re-run: $_upg_skill_cmd") ;;
  esac
done
unset _provider _upg_skill_providers _upg_skill_flag _upg_skill_cmd _upg_skill_rc _UPG_INSTALL_SKILLS_SH

# ---------------------------------------------------------------------------
# Scheduler hooks: crontab and pseudocron.
#
# Crontab: written only when --wake-tier / --crontab-tier names a tier. Then
#          install-crontab.sh rewrites the kanban-managed lines (the marked
#          pgai-agent-kanban block and the template's own lines for this
#          root) and keeps every other line. With no tier given no tier is
#          applied; the detected tier above is reported only, and the crontab
#          Python check after this hook is the one step that may rewrite the
#          managed block's PATH line.
#
# Pseudocron: the tier is read from pseudocron.cfg's own "# Tier:" header,
#          never from the host crontab (a container host runs pseudocron with
#          an empty host crontab). No file or no header means no pseudocron
#          set-up on this host: the hook is skipped. Otherwise
#          install-pseudocron.sh --keep-existing leaves pseudocron.cfg
#          byte-identical (it may be hand-tuned) and only seeds a missing
#          pseudocron.env.
# ---------------------------------------------------------------------------
info ""

# Temp-root guard: skip scheduler hooks when the target is a test directory.
_kanban_root_real="$(readlink -m "$KANBAN_ROOT" 2>/dev/null || echo "$KANBAN_ROOT")"
_system_tmp_real="$(readlink -m "${TMPDIR:-/tmp}" 2>/dev/null || echo "${TMPDIR:-/tmp}")"
_is_temp_root=false
if [[ "$_kanban_root_real" == "${_system_tmp_real}"/* || "$_kanban_root_real" == "${_system_tmp_real}" ]]; then
  _is_temp_root=true
fi
# Guard read, not a temp-root resolution: this asks only whether the target
# sits under THIS invocation's override (the sandbox a test harness exports),
# so the raw value is compared and nothing is resolved or created. The
# default temp root lies under /tmp, which the system-temp check above
# already covers.
if [[ -n "${PGAI_AGENT_KANBAN_TEMP_DIR:-}" ]]; then
  _pgai_temp_real="$(readlink -m "$PGAI_AGENT_KANBAN_TEMP_DIR" 2>/dev/null || echo "$PGAI_AGENT_KANBAN_TEMP_DIR")"
  if [[ "$_kanban_root_real" == "${_pgai_temp_real}"/* || "$_kanban_root_real" == "$_pgai_temp_real" ]]; then
    _is_temp_root=true
  fi
fi
if [[ "$_kanban_root_real" == */pytest-of-* || "$_kanban_root_real" == */pytest-* ]]; then
  _is_temp_root=true
fi
if [[ "$_kanban_root_real" == /var/folders/* ]]; then
  _is_temp_root=true
fi
unset _kanban_root_real _system_tmp_real

# _read_pseudocron_tier: echoes small|medium|large from the first
# "# Tier: <x>" line of $KANBAN_ROOT/pseudocron.cfg, or "none" when the file
# or the header is absent (existing_install_pseudocron_tier, the reader
# install.sh uses too).
# shellcheck source=lib/existing_install.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/existing_install.sh"
_read_pseudocron_tier() {
  existing_install_pseudocron_tier "$KANBAN_ROOT"
}

# Crontab hook.
_INSTALL_CRONTAB_SH="$KANBAN_ROOT/scripts/install-crontab.sh"
if [[ -z "$WAKE_TIER" ]]; then
  info "Crontab: left untouched (--wake-tier not supplied; detected tier: ${_UPG_DETECTED_TIER:-none})."
elif [[ "$WAKE_TIER" == "none" ]]; then
  info "Crontab: skipped (tier=none — cron-less / Docker deployment)."
elif [[ "$_is_temp_root" == "true" ]]; then
  info "Crontab: skipped — target is under a temp/test directory (temp-target guard)."
elif ! command -v "${PGAI_CRONTAB_CMD:-crontab}" >/dev/null 2>&1; then
  warn "Crontab: crontab not found in PATH — skipping crontab update."
elif [[ ! -f "$_INSTALL_CRONTAB_SH" ]]; then
  warn "Crontab: install-crontab.sh not found — skipping crontab update."
  warn "To install manually: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
else
  info "Crontab: applying tier '${WAKE_TIER}' to the kanban-managed lines via install-crontab.sh..."
  _ct_result=0
  PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" "$_INSTALL_CRONTAB_SH" \
    --wake-tier="${WAKE_TIER}" --yes || _ct_result=$?
  case "$_ct_result" in
    0) ok "Crontab: ready (tier: ${WAKE_TIER})" ;;
    2) warn "Crontab: not installed (operator declined)." ;;
    *)
      warn "Crontab: installation failed (exit $_ct_result)."
      warn "To install manually: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
      ;;
  esac
  unset _ct_result
fi
unset _INSTALL_CRONTAB_SH

# ---------------------------------------------------------------------------
# Crontab Python check (plain upgrade only; --wake-tier reinstalls the block).
#
# Every kanban cron job sources the root's shell-env and runs the first
# python3 on the PATH that leaves. The check judges that python3: the crontab
# PATH= line in force for the jobs (cron's default /usr/bin:/bin when there
# is none) with the root's shell-env sourced over it, in a subshell
# (crontab_job_python). When that python3 is 3.12+ the check passes, naming
# shell-env when shell-env is what puts it first, and the crontab is left
# as it is. When it is older:
#   - with no PATH= line at all, it is only warned about;
#   - when shell-env itself puts the old python3 first, no crontab change
#     can help, so the refusal below is recorded;
#   - when the PATH= line sits inside the managed block for this root, the
#     folder of the 3.12+ python3 on this upgrade's own PATH is put first on
#     it and the crontab is rewritten with that one line changed (backed up
#     first, every other line kept byte-for-byte), then judged again;
#   - otherwise, or when the repair fails, the refusal is recorded here and
#     the upgrade stops before its success summary.
# ---------------------------------------------------------------------------
_UPG_CRON_PYTHON_REFUSAL=""
_UPG_CRON_PYTHON_REMEDY=""
_UPG_CRON_PATH_REPAIRED=""
_upg_check_cron_python() {
  local lib_dir crontab_cmd="${PGAI_CRONTAB_CMD:-crontab}"
  lib_dir="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib"
  # shellcheck source=lib/python_version_guard.sh
  source "${lib_dir}/python_version_guard.sh"
  # shellcheck source=lib/crontab_python_path.sh
  source "${lib_dir}/crontab_python_path.sh"
  command -v "$crontab_cmd" >/dev/null 2>&1 || return 0
  local raw root_abs where
  raw="$("$crontab_cmd" -l 2>/dev/null)" || raw=""
  root_abs="$(readlink -f "$KANBAN_ROOT" 2>/dev/null || printf '%s' "$KANBAN_ROOT")"
  where="$(crontab_kanban_job_path "$root_abs" <<< "$raw")" || return 0
  local path_line in_block cron_path judged ver decider job_py job_desc
  IFS=$'\t' read -r path_line in_block cron_path <<< "$where"
  if judged="$(crontab_job_python "$root_abs" "$cron_path")"; then
    IFS=$'\t' read -r ver decider job_py <<< "$judged"
    if [[ "$decider" == "shell-env" ]]; then
      ok "Crontab Python: the kanban cron jobs' python3 is ${ver} (${job_py}), supplied by ${root_abs}/shell-env ahead of the crontab PATH line (${cron_path}); crontab left as it is."
    else
      ok "Crontab Python: the kanban cron jobs' python3 is ${ver} (${job_py}, PATH line: ${cron_path})."
    fi
    return 0
  fi
  IFS=$'\t' read -r ver decider job_py <<< "$judged"
  job_desc="python3 ${ver:-0.0.0}${job_py:+ (${job_py})}"
  if [[ "$decider" == "shell-env" ]]; then
    warn "Crontab Python: ${root_abs}/shell-env puts ${job_desc} first on the kanban cron jobs' PATH, older than the 3.12 they need."
  else
    warn "Crontab Python: the kanban cron jobs' PATH (${cron_path}) reaches ${job_desc}, older than the 3.12 they need."
  fi

  local tier remedy reason=""
  tier="${_UPG_DETECTED_TIER:-}"
  [[ "$tier" =~ ^(small|medium|large)$ ]] || tier="$(crontab_tier_header <<< "$raw")"
  remedy="$(crontab_python_remedy "$KANBAN_ROOT" "${tier:-small}")"
  if [[ "$path_line" == "0" ]]; then
    # No PATH= line at all: cron's default PATH applies and there is no line
    # to repair. Not an install-crontab.sh crontab, so it is narrated rather
    # than stopped on.
    warn "Crontab Python: the crontab sets no PATH= line for the kanban jobs, so cron's default applies and they would run ${job_desc}. To give them a 3.12+ python3, run: ${remedy}"
    return 0
  fi

  local py_dir=""
  py_dir="$(pgai_python_dir 2>/dev/null)" || py_dir=""

  if [[ "$decider" == "shell-env" ]]; then
    reason="${root_abs}/shell-env puts ${job_desc} first on PATH, ahead of anything the crontab PATH line names, so no crontab change can give the jobs a 3.12+ python3"
    remedy="grep -n PATH $(printf '%q' "${root_abs}/shell-env")  # edit the line(s) it lists so a 3.12+ python3 comes first, then re-run the upgrade"
  elif [[ -z "$py_dir" ]]; then
    reason="no Python 3.12+ python3 was found on this upgrade's PATH to put first on the crontab PATH line"
  elif [[ "$in_block" != "1" ]]; then
    reason="the PATH line in force for the kanban jobs is not inside the managed block for ${root_abs}, so the upgrade leaves it to the operator"
  else
    local new_text backup_file
    new_text="$(crontab_path_line_prepend "$path_line" "$py_dir" <<< "$raw")"
    backup_file="${HOME}/.crontab.before-install-$(date +%Y%m%d-%H%M%S).bak"
    # shellcheck source=lib/safe_overwrite.sh
    declare -F backup_current_crontab >/dev/null 2>&1 || source "${lib_dir}/safe_overwrite.sh"
    if ! backup_current_crontab "$backup_file" >/dev/null; then
      reason="the current crontab could not be backed up to ${backup_file}, so it was not rewritten"
    elif ! printf '%s\n' "$new_text" | "$crontab_cmd" -; then
      reason="writing the repaired crontab failed"
    else
      raw="$("$crontab_cmd" -l 2>/dev/null)" || raw=""
      where="$(crontab_kanban_job_path "$root_abs" <<< "$raw")" || where=""
      IFS=$'\t' read -r path_line in_block cron_path <<< "$where"
      if judged="$(crontab_job_python "$root_abs" "$cron_path")"; then
        IFS=$'\t' read -r ver decider job_py <<< "$judged"
        _UPG_CRON_PATH_REPAIRED="$py_dir"
        ok "Crontab Python: put ${py_dir} first on the managed block's PATH line (python3 ${ver}); every other crontab line kept. Backup: ${backup_file}"
        return 0
      fi
      IFS=$'\t' read -r ver decider job_py <<< "$judged"
      job_desc="python3 ${ver:-0.0.0}${job_py:+ (${job_py})}"
      reason="the repaired PATH line (${cron_path}) still leaves the jobs running ${job_desc}"
    fi
  fi
  _UPG_CRON_PYTHON_REFUSAL="The kanban cron jobs (the OVERWATCH sweep, cleanup) would run ${job_desc}, older than the Python 3.12 they need, and the upgrade could not fix that: ${reason}. Every such job would stop at its first step on each firing."
  _UPG_CRON_PYTHON_REMEDY="$remedy"
  warn "Crontab Python: not repaired (${reason}); the upgrade will stop before its summary."
}
if [[ -z "$WAKE_TIER" ]]; then
  _upg_check_cron_python
fi
unset -f _upg_check_cron_python

# Pseudocron hook.
_INSTALL_PSEUDOCRON_SH="$KANBAN_ROOT/scripts/install-pseudocron.sh"
_UPG_PSEUDOCRON_TIER="$(_read_pseudocron_tier)"
if [[ "$_UPG_PSEUDOCRON_TIER" == "none" ]]; then
  info "Pseudocron: skipped (no tier in $KANBAN_ROOT/pseudocron.cfg — pseudocron is not set up on this host)."
elif [[ "$_is_temp_root" == "true" ]]; then
  info "Pseudocron: skipped — target is under a temp/test directory (temp-target guard)."
elif [[ ! -f "$_INSTALL_PSEUDOCRON_SH" ]]; then
  warn "Pseudocron: install-pseudocron.sh not found — skipping."
else
  info "Pseudocron: tier '${_UPG_PSEUDOCRON_TIER}' (from pseudocron.cfg); keeping pseudocron.cfg as-is..."
  _pc_result=0
  PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" "$_INSTALL_PSEUDOCRON_SH" \
    --wake-tier="${_UPG_PSEUDOCRON_TIER}" --keep-existing --yes || _pc_result=$?
  case "$_pc_result" in
    0) ok "Pseudocron: ready (tier: ${_UPG_PSEUDOCRON_TIER}; pseudocron.cfg kept)" ;;
    2) warn "Pseudocron: not installed (operator declined)." ;;
    *)
      warn "Pseudocron: installation failed (exit $_pc_result)."
      warn "To check by hand: $KANBAN_ROOT/scripts/install-pseudocron.sh --wake-tier=${_UPG_PSEUDOCRON_TIER} --keep-existing --dry-run"
      ;;
  esac
  unset _pc_result
fi
unset _INSTALL_PSEUDOCRON_SH _is_temp_root

# ---------------------------------------------------------------------------
# Capture the pre-upgrade VERSION for the migration runner below. VERSION is
# stamped only after the migrations pass (see "Write VERSION" below), so a
# run whose migration fails leaves the old VERSION in place and re-running
# the same upgrade selects that migration again.
# Falls back to v0.0.0 (same fallback the version-targeted-upgrade forward-
# only check above uses) for a very old install that predates VERSION
# tracking -- the destination-keyed selection rule then simply selects every
# migration whose destination is <= the target, which is correct: an
# install with no VERSION file has no config layout newer migrations can
# assume already happened.
_UPG_MIGRATION_FROM_VERSION="v0.0.0"
if [[ -f "$KANBAN_ROOT/VERSION" ]]; then
  _upg_pre_version="$(tr -d '[:space:]' < "$KANBAN_ROOT/VERSION")"
  [[ -n "$_upg_pre_version" ]] && _UPG_MIGRATION_FROM_VERSION="$_upg_pre_version"
  unset _upg_pre_version
fi


# Branch prefix for the version helper (migration range and stamp below).
_UPG_BRANCH_PREFIX=""
if [[ -e "$DEV_TREE/.git" ]]; then
  # Resolve branch_prefix for this project so the git-describe --match
  # pattern uses the project's own tag shape (<prefix>v[0-9]*). Shared with
  # the version-targeted-upgrade resolution block above so the two call
  # sites cannot drift on how the prefix is derived.
  _UPG_BRANCH_PREFIX="$(_upg_resolve_branch_prefix)"
fi

# ---------------------------------------------------------------------------
# Apply destination-version-selected migrations (team/scripts/migrations/).
#
# This is the auto-runner team/scripts/migrations/README.md ("Auto-runner")
# promises: every migration script whose destination version falls in
# (installed, target] is applied automatically on upgrade, in ascending
# order, so an existing install picks up a config/layout change (e.g. the
# overwatch_resolve seed) without the operator needing to know a
# migration script exists or run it by hand.
#
# _UPG_MIGRATION_FROM_VERSION is the installed VERSION, captured above. The
# "to" version is the one the stamp after this step writes, so it names what
# this run deposited on every path -- the --stamp-version value, or the dev
# tree's committed VERSION, whether or not DEV_TREE is a git checkout. A
# deposit from a tree with no .git that carries a newer committed VERSION
# therefore selects the migrations in that range, as the same deposit from a
# checkout does. Only when the stamp leaves VERSION
# as it was (a re-deposit of the installed version, or a tree with neither a
# committed VERSION nor a .git, where the helper writes no VERSION) does
# _UPG_MIGRATION_TO_VERSION equal _UPG_MIGRATION_FROM_VERSION -- an empty
# (X, X] range selects nothing, which is correct: the installed version did
# not change.
#
# The runner is the SOURCE tree's own team/scripts/migrations/
# run-migrations.sh, so the migrations selected are the ones shipped with the
# version being stamped -- never an older installed runner's set. The root
# it migrates is passed explicitly as PGAI_AGENT_KANBAN_ROOT_PATH.
_UPG_MIGRATION_TO_VERSION="$_UPG_MIGRATION_FROM_VERSION"
_upg_post_version=""
if [[ -n "$STAMP_VERSION" ]]; then
  _upg_post_version="$STAMP_VERSION"
else
  # The version the stamp below will write: the same helper, run into a
  # scratch directory, so the range and the stamp cannot disagree. The
  # scratch root is the shared temp root (PGAI_AGENT_KANBAN_TEMP_DIR, then
  # this install's kanban.cfg [paths], then the resolver's fallback). An
  # older install being upgraded may carry no temp.sh: then this tree's own
  # copy answers, and with neither only the env var is used; an empty root,
  # or one mktemp cannot write, falls to a hidden directory under the root.
  if ! declare -F pgai_temp_dir >/dev/null 2>&1; then
    _upg_temp_sh="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/temp.sh"
    # shellcheck source=lib/temp.sh
    [[ -f "$_upg_temp_sh" ]] && { source "$_upg_temp_sh" || true; }
    unset _upg_temp_sh
  fi
  if declare -F pgai_temp_dir >/dev/null 2>&1; then
    _upg_version_tmp_root="$(pgai_temp_dir "$KANBAN_ROOT/kanban.cfg" 2>/dev/null)" || _upg_version_tmp_root=""
  else
    _upg_version_tmp_root="${PGAI_AGENT_KANBAN_TEMP_DIR:-}"
    [[ -n "$_upg_version_tmp_root" ]] && { mkdir -p "$_upg_version_tmp_root" 2>/dev/null || true; }
  fi
  _upg_version_scratch=""
  if [[ -n "$_upg_version_tmp_root" ]]; then
    _upg_version_scratch="$(mktemp -d -p "$_upg_version_tmp_root" upgrade-version.XXXXXX 2>/dev/null)" \
      || _upg_version_scratch=""
  fi
  [[ -n "$_upg_version_scratch" ]] \
    || _upg_version_scratch="$(mktemp -d -p "$KANBAN_ROOT" .upgrade-version.XXXXXX)"
  stamp_version_files "$DEV_TREE" "$_upg_version_scratch" "" "$_UPG_BRANCH_PREFIX" "${_UPG_RESOLVED_TAG:-}"
  if [[ -f "$_upg_version_scratch/VERSION" ]]; then
    _upg_post_version="$(tr -d '[:space:]' < "$_upg_version_scratch/VERSION")"
  fi
  rm -rf -- "$_upg_version_scratch"
  unset _upg_version_scratch _upg_version_tmp_root
fi
[[ -n "$_upg_post_version" ]] && _UPG_MIGRATION_TO_VERSION="$_upg_post_version"
unset _upg_post_version

_UPG_MIGRATIONS_RUNNER="$DEV_TREE/team/scripts/migrations/run-migrations.sh"
if [[ -f "$_UPG_MIGRATIONS_RUNNER" ]]; then
  # A stamped identity (--stamp-version, or --dev-tree/--stamp-version test
  # fixtures) can legitimately be any operator-chosen string, not a released
  # semver tag -- that escape hatch exists precisely to "bypass git tag
  # resolution" (see --stamp-version's own header comment above). Real
  # migrations are keyed off released vX.Y.Z tags, so a from/to pair that
  # is not well-formed semver has nothing a migration script's destination
  # could ever match; skip the check rather than fail the whole upgrade
  # on an identity migrations were never meant to reason about.
  if [[ ! "$_UPG_MIGRATION_FROM_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] \
    || [[ ! "$_UPG_MIGRATION_TO_VERSION" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    if [[ "$_UPG_MIGRATION_FROM_VERSION" != "$_UPG_MIGRATION_TO_VERSION" ]]; then
      info "Migrations: skipped -- '${_UPG_MIGRATION_FROM_VERSION}' or '${_UPG_MIGRATION_TO_VERSION}' is not a released vX.Y.Z version (stamped/test identity)."
    fi
  elif [[ "$_UPG_MIGRATION_FROM_VERSION" != "$_UPG_MIGRATION_TO_VERSION" ]]; then
    info "Checking for migrations in (${_UPG_MIGRATION_FROM_VERSION}, ${_UPG_MIGRATION_TO_VERSION}]..."
    _upg_mig_rc=0
    PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" bash "$_UPG_MIGRATIONS_RUNNER" \
      --from "$_UPG_MIGRATION_FROM_VERSION" --to "$_UPG_MIGRATION_TO_VERSION" || _upg_mig_rc=$?
    if [[ "$_upg_mig_rc" -ne 0 ]]; then
      # The same upgrade again: the deposited upgrade.sh, the same version
      # argument, dev tree and flags.
      _upg_mig_rerun="PGAI_AGENT_KANBAN_ROOT_PATH='${KANBAN_ROOT}' '${KANBAN_ROOT}/scripts/upgrade.sh'"
      [[ -n "$REQUESTED_VERSION" ]] && _upg_mig_rerun+=" '${REQUESTED_VERSION}'"
      _upg_mig_rerun+=" --dev-tree '${_UPG_ORIGINAL_DEV_TREE:-$DEV_TREE}'"
      [[ -n "$WAKE_TIER" ]] && _upg_mig_rerun+=" --wake-tier ${WAKE_TIER}"
      [[ -n "$STAMP_VERSION" ]] && _upg_mig_rerun+=" --stamp-version '${STAMP_VERSION}'"
      [[ "$FORCE_UPGRADE" == "true" ]] && _upg_mig_rerun+=" --force"
      err "ERROR: migration runner failed (exit ${_upg_mig_rc}) applying (${_UPG_MIGRATION_FROM_VERSION}, ${_UPG_MIGRATION_TO_VERSION}]."
      err "The files are deposited but VERSION was not stamped: it still reads ${_UPG_MIGRATION_FROM_VERSION}, so"
      err "re-running the same upgrade selects these migrations again. After fixing the underlying"
      err "cause, re-run: ${_upg_mig_rerun}"
      err "Migrations are additive/idempotent, so re-running is safe and already-applied ones no-op."
      unset _upg_mig_rerun
      # Classification (docs/blocking-site-census.md vocabulary): BLOCK-WORTHY
      # -- letting the upgrade report success here would silently leave an
      # existing install missing a config change a later release depends on
      # (see team/scripts/migrations/README.md, "Migration contract"); the
      # operator has no other signal that this step did not complete.
      # upgrade.sh is not on the census lint's scanned file list
      # (team/scripts/lint_gate_census_compliance.py _CENSUS_BASH_FILES) as of
      # this writing -- like every other pre-existing exit site in this file
      # (e.g. the manifest hygiene check above) -- so this is recorded in
      # prose rather than a formal CENSUS-ANCHOR / Locator Index entry.
      exit 1
    fi
    unset _upg_mig_rc
  fi
else
  warn "Migration runner not found (skipping): $_UPG_MIGRATIONS_RUNNER"
fi
unset _UPG_MIGRATIONS_RUNNER _UPG_MIGRATION_FROM_VERSION _UPG_MIGRATION_TO_VERSION

# ---------------------------------------------------------------------------
# Write VERSION and VERSION_DETAIL files.
# ---------------------------------------------------------------------------
# Uses the shared stamp helper to propagate VERSION and write VERSION_DETAIL.
# The helper is the single implementation; install.sh calls the same function.
#
# Normal deposit path (no --stamp-version):
#   - VERSION comes from the dev tree's committed VERSION file when present.
#     The committed file IS the identity; no git-describe rewrite occurs.
#   - VERSION_DETAIL (full describe + deposit SHA) is always tool-written as
#     deployment provenance; it is not committed.
#   - A version-targeted upgrade passes the tag it resolved (_UPG_RESOLVED_TAG),
#     so VERSION_DETAIL starts with that tag (e.g. "ai_v2.33.0  deposit-sha=...").
#
# Override path (--stamp-version STRING):
#   - VERSION is written verbatim from the explicit value.
#   - VERSION_DETAIL is NOT written, and any earlier one is removed, so no
#     VERSION_DETAIL names a deposit other than the stamped one.
#
# The helper was sourced before the deposit (see "PRE-DEPOSIT" above); a tree
# without it never reaches this point. The stamp runs after the migrations:
# a failed migration exits above with VERSION still naming the old version.

# The stamp is written on every path, whether or not DEV_TREE is a git
# checkout, exactly as install.sh calls the helper: the override always
# lands in VERSION, and a normal deposit always copies the tree's committed
# VERSION and replaces or removes VERSION_DETAIL (the helper skips its own
# git work when there is no .git). Only the work that needs git sits under
# the .git test below: the describe-based divergence advisory. The branch
# prefix it and the stamp use was resolved before the migrations.
#
# -e (exists), not -d (is-a-directory): a version-targeted upgrade redirects
# DEV_TREE to a detached git worktree (see "VERSION-TARGETED UPGRADE" above),
# and a dev tree may itself be a linked worktree; either way its .git is a
# FILE (a gitdir pointer), not a directory. -e accepts both shapes, as
# stamp_version_files does on every path, so VERSION_DETAIL is written from
# either; a version-targeted upgrade also passes the tag it resolved so
# VERSION_DETAIL names that tag. git -C works unchanged against either shape.

if [[ -n "$STAMP_VERSION" ]]; then
  # Operator override: write verbatim via shared helper; skip advisory.
  ok "VERSION stamp: using --stamp-version override: $STAMP_VERSION"
  stamp_version_files "$DEV_TREE" "$KANBAN_ROOT" "$STAMP_VERSION"
  ok "VERSION updated: $STAMP_VERSION"
else
  if [[ -e "$DEV_TREE/.git" ]]; then
    # Normal deposit: describe is used only for the advisory and VERSION_DETAIL,
    # not to determine VERSION.  VERSION comes from the dev tree's committed file.
    _upg_match_pattern="$(git_describe_tag_pattern "$_UPG_BRANCH_PREFIX")"
    _cur_full_describe="$(git -C "$DEV_TREE" describe --tags --match "$_upg_match_pattern" 2>/dev/null || true)"
    _cur_full_describe="${_cur_full_describe:-unknown-dev}"

    # Advisory: when the latest published tag differs from the describe result,
    # inform the operator of the staged-vs-published gap.  The advisory is one
    # line only; never a prompt or a blocking error.  It reads the project's
    # remote and branch prefix -- the release lane the describe above matches
    # -- from local refs only, and names the tag with its prefix, as the
    # describe does.
    _VER_SH="$DEV_TREE/team/scripts/dashboard/lib/version.sh"
    if [[ -f "$_VER_SH" ]]; then
      # shellcheck source=team/scripts/dashboard/lib/version.sh
      source "$_VER_SH"
      _old_answer="$(get_latest_released_tag "$DEV_TREE" "$(_upg_resolve_remote_name)" "$_UPG_BRANCH_PREFIX" || true)"
      [[ -n "$_old_answer" ]] && _old_answer="${_UPG_BRANCH_PREFIX}${_old_answer}"
      if [[ -n "$_old_answer" ]] && [[ "$_cur_full_describe" != "$_old_answer" ]]; then
        info "deploying $_cur_full_describe ; latest published tag is $_old_answer"
      fi
      unset _old_answer
    fi
    unset _VER_SH _upg_match_pattern _cur_full_describe
  fi

  # Propagate committed VERSION (when present) and write VERSION_DETAIL when
  # DEV_TREE is a git checkout. branch_prefix is passed so the describe
  # inside stamp_version_files is prefix-aware when building VERSION_DETAIL;
  # on a version-targeted upgrade the resolved tag is passed too (empty
  # otherwise), so VERSION_DETAIL names the tag actually laid down.
  stamp_version_files "$DEV_TREE" "$KANBAN_ROOT" "" "$_UPG_BRANCH_PREFIX" "${_UPG_RESOLVED_TAG:-}"
  _upg_clean_tag="$(tr -d '[:space:]' < "$KANBAN_ROOT/VERSION" 2>/dev/null || true)"
  # The helper leaves VERSION_DETAIL in place only when it wrote it, and
  # writes no VERSION at all from a tree with neither a committed VERSION
  # nor a .git -- say so rather than report the old VERSION as updated.
  if [[ -f "$KANBAN_ROOT/VERSION_DETAIL" ]]; then
    ok "VERSION updated: ${_upg_clean_tag} (from source tree; detail in VERSION_DETAIL)"
  elif [[ -f "$DEV_TREE/VERSION" ]]; then
    ok "VERSION updated: ${_upg_clean_tag} (from source tree; not a git checkout, so no VERSION_DETAIL)"
  else
    warn "VERSION unchanged: ${_upg_clean_tag:-none} (source tree has no committed VERSION and is not a git checkout; no VERSION_DETAIL)"
  fi
  unset _upg_clean_tag
fi
unset _UPG_BRANCH_PREFIX

# ---------------------------------------------------------------------------
# Pre-upgrade backup pruning (see BACKUP in the header).
#
# Runs only once VERSION is stamped, so an upgrade that fails earlier keeps
# its own tarball and every older one for the restore. Phase 2 runs from the
# new release's tree, so a tarball an older phase 1 made is pruned too.
# Candidates are files in $HOME named exactly
# pgai-kanban-backup-YYYYMMDD-HHMMSS.tar.gz (the name phase 1 writes) whose
# first archive entry lies under this root's directory name, so another
# kanban root in the same home keeps its own. They are ordered by the
# timestamp in the name and all but the newest [install] upgrade_backups_keep
# are deleted; a kept tarball is never copied or rewritten, so it stays mode
# 600. An invalid count is refused dual-channel by
# _safe_overwrite_backups_keep, nothing is deleted, and the upgrade goes on:
# the refusal gates only this deletion.
# ---------------------------------------------------------------------------
# shellcheck source=lib/safe_overwrite.sh
declare -F _safe_overwrite_backups_keep >/dev/null 2>&1 \
  || source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/safe_overwrite.sh"

# _upg_prune_upgrade_backups
_upg_prune_upgrade_backups() {
  local keep base tarball first line
  local -a own=()
  keep="$(_safe_overwrite_backups_keep "$KANBAN_ROOT" upgrade_backups_keep 3 \
    "upgrade.invalid_upgrade_backups_keep" "upgrade.sh" \
    "No pre-upgrade backup tarball was removed; the upgrade carries on.")" || return 0
  base="$(basename "$KANBAN_ROOT")"
  while IFS= read -r tarball; do
    first="$(tar -tzf "$tarball" 2>/dev/null | head -n 1)" || true
    [[ "$first" == "${base}/"* ]] && own+=("$tarball")
  done < <(_safe_overwrite_list_backups "$HOME" 'pgai-kanban-backup-*.tar.gz' \
             '^pgai-kanban-backup-[0-9]{8}-[0-9]{6}\.tar\.gz$')
  line="$(_safe_overwrite_prune_backups "$keep" pre-upgrade upgrade_backups_keep "${own[@]+"${own[@]}"}")"
  [[ -n "$line" ]] && ok "$line"
  return 0
}
_upg_prune_upgrade_backups

# ---------------------------------------------------------------------------
# Retired-file migration: move manifest-listed fossils to the graveyard.
#
# The retirement manifest ($KANBAN_ROOT/templates/retired-files.txt) lists
# kanban-root-relative paths that the framework once deposited and has since
# retired.  For each entry that exists at the live root, this step MOVES
# (never deletes) the file into $KANBAN_ROOT/retired/<UTC-ts>/<relative-path>
# so that two independent recovery layers are always available: the graveyard
# and the pre-upgrade backup tarball.
#
# Only exact manifest-listed paths are touched.  Operator-authored files
# (custom workflow plugins, wrappers, anything not listed in the manifest)
# are untouchable by construction.  A manifest entry whose path is absent
# from the live root is a silent no-op.
#
# The hygiene lint runs before any file is moved; a malformed manifest
# (glob characters, absolute paths, ".." segments) aborts the upgrade here.
# ---------------------------------------------------------------------------
_RETIRED_MANIFEST="${KANBAN_ROOT}/templates/retired-files.txt"
_RETIRED_LINT_SH="${KANBAN_ROOT}/scripts/lib/retired_files_lint.sh"
_RETIRED_TS="$(date -u +%Y%m%dT%H%M%SZ)"
_RETIRED_COUNT=0
_RETIRED_DEST_LABEL=""

# _upg_move_aside <kanban-root-relative-path>
#
# Moves $KANBAN_ROOT/<path> to $KANBAN_ROOT/retired/$_RETIRED_TS/<path>,
# creating the parent directories, so it is restored by moving it back. The
# one move both the retirement step and the orphan sweep use, so a single
# restore procedure covers both. Never deletes and never overwrites: returns
# 1, moving nothing, when the destination already exists or the move fails.
_upg_move_aside() {
  local rel="$1"
  local dst="${KANBAN_ROOT}/retired/${_RETIRED_TS}/${rel}"
  [[ -e "$dst" || -L "$dst" ]] && return 1
  mkdir -p "$(dirname "$dst")" || return 1
  mv -- "${KANBAN_ROOT}/${rel}" "$dst" || return 1
  return 0
}

if [[ -f "$_RETIRED_MANIFEST" ]]; then
  # Hygiene pre-check: abort if the manifest is malformed.
  if [[ -f "$_RETIRED_LINT_SH" ]]; then
    # shellcheck source=team/scripts/lib/retired_files_lint.sh
    source "$_RETIRED_LINT_SH"
    if ! lint_retired_files_manifest "$_RETIRED_MANIFEST"; then
      err "Manifest hygiene check failed: $_RETIRED_MANIFEST"
      err "Fix the manifest entries listed above, then re-run the upgrade."
      exit 1
    fi
  else
    warn "Retired-files lint helper not found; skipping manifest hygiene check: $_RETIRED_LINT_SH"
  fi

  # Retire each manifest-listed path that exists at the live root.
  while IFS= read -r _ret_line || [[ -n "$_ret_line" ]]; do
    # Skip blank lines and comment lines.
    [[ -z "$_ret_line" ]]       && continue
    [[ "$_ret_line" == \#* ]]   && continue

    _ret_src="${KANBAN_ROOT}/${_ret_line}"
    if [[ -f "$_ret_src" ]]; then
      if _upg_move_aside "$_ret_line"; then
        warn "Retired: ${_ret_line} -> retired/${_RETIRED_TS}/${_ret_line} (restore by moving back)"
        _RETIRED_COUNT=$(( _RETIRED_COUNT + 1 ))
        _RETIRED_DEST_LABEL="retired/${_RETIRED_TS}/"
      else
        warn "Not retired (left in place): ${_ret_line} -- retired/${_RETIRED_TS}/${_ret_line} already exists or the move failed"
      fi
    fi
  done < "$_RETIRED_MANIFEST"
fi

unset _RETIRED_MANIFEST _RETIRED_LINT_SH _ret_line _ret_src

# ---------------------------------------------------------------------------
# Orphan sweep: report, and with --force move aside, every file under the
# directories this run deposited into that the deposited tree lacks.
#
# The deposit copies over and never deletes, so a file an older release
# shipped -- or one a mis-deploy of an older tree laid down -- stays behind
# once the tree no longer has it, beside files that do not match it. The
# retirement manifest above lists only files the framework retired on
# purpose; this sweep catches the rest.
#
# Scanned: each directory in _UPG_DEPOSITED_DIRS (the team/ directories the
# deposit loop laid down) and docs/ when the docs manifest deposited
# anything there. A scanned file is in the deposited tree when its source
# path exists: $DEV_TREE/team/<path>, or for docs/ a path at or under a
# deposited manifest entry that exists under $DEV_TREE/docs/.
#
# Never an orphan (see _upg_orphan_exempt): the protected set, the skill
# staging directory skills/ (operator skills included), the caches in
# _UPG_CACHE_NAMES, the files install.sh generates into a deposited
# directory, and an operator's own plugin directory -- a <name>/ under one of
# _UPG_OPERATOR_PLUGIN_ROOTS that the deposited tree does not ship, which
# docs/public-contract.md guarantees survives upgrade.sh --force.
#
# Without --force each orphan is narrated and left in place; with --force it
# is moved by _upg_move_aside into the same retired/<UTC-ts>/ graveyard as
# the retirement step. Either way the run carries on and exits 0: an orphan
# is reported, never a reason to fail the upgrade (not a gate).
# ---------------------------------------------------------------------------
_UPG_GENERATED_FILES=(
  "scripts/cron-suggested.txt"   # install.sh renders it from cron-suggested.template.txt
)
_UPG_OPERATOR_PLUGIN_ROOTS=(
  "workflows"
  "templates/project"
)
_ORPHAN_COUNT=0
_ORPHAN_MOVED=0
_ORPHAN_KEPT=()
_ORPHAN_SCHEDULED=0

# Scheduler entries naming an orphan: read once, on the first orphan, by
# _upg_scheduler_entries. _UPG_SCHED_STATE is "unread", "ok" or "off" (the
# check could not run; orphans are then reported as before).
_UPG_SCHED_STATE="unread"
_UPG_SCHED_CRONTAB=""

# _upg_scheduler_entries <kanban-root-relative-path>
#
# Sets _UPG_SCHED_HITS to "<source>:<line number>" for each scheduler entry
# of this root that runs <path> -- a non-comment line of <root>/pseudocron.cfg naming it
# root-relative or absolute, or a job line of the current user's crontab
# naming its absolute path -- through the INSTALLED package's
# pgai_agent_kanban.container.lifecycle scheduler-entries verb, with
# PYTHONPATH cleared. The crontab is read once, through PGAI_CRONTAB_CMD
# when set (as _detect_installed_tier reads it). Neither file is written.
# When the verb cannot run, one warning says so and every later call finds
# nothing. Called directly, never in a subshell, so the state it keeps
# survives from one orphan to the next.
_UPG_SCHED_HITS=()
_upg_scheduler_entries() {
  local rel="$1" out rc=0 cmd="${PGAI_CRONTAB_CMD:-crontab}"
  _UPG_SCHED_HITS=()
  [[ "$_UPG_SCHED_STATE" == "off" ]] && return 0
  if [[ "$_UPG_SCHED_STATE" == "unread" ]]; then
    _UPG_SCHED_STATE="ok"
    if command -v "$cmd" >/dev/null 2>&1; then
      _UPG_SCHED_CRONTAB="$("$cmd" -l 2>/dev/null)" || _UPG_SCHED_CRONTAB=""
    fi
  fi
  out="$(printf '%s\n' "$_UPG_SCHED_CRONTAB" | PYTHONPATH="" bash "${KANBAN_ROOT}/scripts/lib/pp_run_ops.sh" \
    pgai_agent_kanban.container.lifecycle scheduler-entries \
    --kanban-root "$KANBAN_ROOT" --path "$rel" --crontab-file - 2>&1)" || rc=$?
  case "$rc" in
    0) mapfile -t _UPG_SCHED_HITS < <(grep -E '^(pseudocron\.cfg|crontab):[0-9]+$' <<< "$out" || true) ;;
    3) ;;
    *)
      _UPG_SCHED_STATE="off"
      warn "Scheduler check skipped: the pseudocron.cfg and crontab entries naming moved files could not be read (exit ${rc}: ${out%%$'\n'*}); check them by hand: grep -n scripts/ '${KANBAN_ROOT}/pseudocron.cfg'"
      ;;
  esac
  return 0
}

# _upg_source_path <kanban-root-relative-path>
#
# Echoes the source-tree path the deposit lays <path> down from:
# $DEV_TREE/docs/<rest> for a docs/ path, $DEV_TREE/team/<path> otherwise.
_upg_source_path() {
  local rel="$1"
  if [[ "$rel" == docs/* ]]; then
    printf '%s\n' "${DEV_TREE}/${rel}"
  else
    printf '%s\n' "${DEV_TREE}/team/${rel}"
  fi
}

# _upg_in_deposited_tree <kanban-root-relative-path>
#
# Returns 0 when the deposited tree contains <path>. A docs/ path counts only
# when a deposited docs manifest entry is the path itself or one of its
# parent directories, since docs/ is deposited entry by entry.
_upg_in_deposited_tree() {
  local rel="$1" src entry
  src="$(_upg_source_path "$rel")"
  [[ -e "$src" || -L "$src" ]] || return 1
  [[ "$rel" == docs/* ]] || return 0
  for entry in "${_UPG_DEPOSITED_DOCS[@]+"${_UPG_DEPOSITED_DOCS[@]}"}"; do
    [[ "$rel" == "docs/${entry}" || "$rel" == "docs/${entry}/"* ]] && return 0
  done
  return 1
}

# _upg_orphan_exempt <kanban-root-relative-path>
#
# Returns 0 when <path> is never treated as an orphan, whatever the deposited
# tree holds: a protected path, anything in the skill staging directory, a
# file install.sh generates, or a file inside an operator plugin directory
# the deposited tree does not ship.
_upg_orphan_exempt() {
  local rel="$1" generated plugin_root rest name
  _is_protected_path "$rel" && return 0
  # skills/: operator-added skills are never moved aside, with or without
  # --force, and the skill staging step alone refreshes and retires the
  # shipped ones. Exempt whichever directories the sweep scans.
  [[ "$rel" == skills || "$rel" == skills/* ]] && return 0
  for generated in "${_UPG_GENERATED_FILES[@]}"; do
    [[ "$rel" == "$generated" ]] && return 0
  done
  for plugin_root in "${_UPG_OPERATOR_PLUGIN_ROOTS[@]}"; do
    [[ "$rel" == "${plugin_root}/"*/* ]] || continue
    rest="${rel#"${plugin_root}/"}"
    name="${rest%%/*}"
    [[ -e "$(_upg_source_path "${plugin_root}/${name}")" ]] || return 0
  done
  return 1
}

_upg_sweep_roots=("${_UPG_DEPOSITED_DIRS[@]+"${_UPG_DEPOSITED_DIRS[@]}"}")
[[ ${#_UPG_DEPOSITED_DOCS[@]} -gt 0 ]] && _upg_sweep_roots+=("docs")
_upg_prune_expr=()
for _upg_cache_name in "${_UPG_CACHE_NAMES[@]}"; do
  [[ ${#_upg_prune_expr[@]} -gt 0 ]] && _upg_prune_expr+=(-o)
  _upg_prune_expr+=(-name "$_upg_cache_name")
done

info ""
info "Checking deposited directories for files the deposited tree does not contain..."
for _upg_sweep_root in "${_upg_sweep_roots[@]+"${_upg_sweep_roots[@]}"}"; do
  _upg_sweep_dir="${KANBAN_ROOT}/${_upg_sweep_root}"
  # A symlinked or missing directory is not scanned: what it points at is
  # not a tree this run laid down.
  [[ -d "$_upg_sweep_dir" && ! -L "$_upg_sweep_dir" ]] || continue
  while IFS= read -r -d '' _upg_orphan_path; do
    _upg_orphan_rel="${_upg_orphan_path#"${KANBAN_ROOT}/"}"
    _upg_orphan_exempt "$_upg_orphan_rel" && continue
    _upg_in_deposited_tree "$_upg_orphan_rel" && continue
    _ORPHAN_COUNT=$(( _ORPHAN_COUNT + 1 ))
    _upg_scheduler_entries "$_upg_orphan_rel"
    _upg_sched_entries=("${_UPG_SCHED_HITS[@]+"${_UPG_SCHED_HITS[@]}"}")
    if [[ "$FORCE_UPGRADE" != "true" ]]; then
      _upg_sched_note=""
      if [[ ${#_upg_sched_entries[@]} -gt 0 ]]; then
        _upg_sched_note=" -- scheduled by"
        for _upg_sched_entry in "${_upg_sched_entries[@]}"; do
          _upg_sched_note+=" ${_upg_sched_entry%:*} line ${_upg_sched_entry##*:},"
        done
        _upg_sched_note="${_upg_sched_note%,}; --force would move it"
      fi
      warn "Orphan (left in place): ${_upg_orphan_rel} -- not in the deposited tree${_upg_sched_note}"
      _ORPHAN_KEPT+=("$_upg_orphan_rel")
    elif _upg_move_aside "$_upg_orphan_rel"; then
      warn "Orphan moved aside: ${_upg_orphan_rel} -> retired/${_RETIRED_TS}/${_upg_orphan_rel} (restore by moving back)"
      _ORPHAN_MOVED=$(( _ORPHAN_MOVED + 1 ))
      for _upg_sched_entry in "${_upg_sched_entries[@]+"${_upg_sched_entries[@]}"}"; do
        warn "Scheduled orphan: ${_upg_sched_entry%:*} line ${_upg_sched_entry##*:} runs ${_upg_orphan_rel}, which was moved to retired/${_RETIRED_TS}/${_upg_orphan_rel}; that job now fails. Keep your own scripts outside the directories upgrade deposits into and point the entry there."
      done
      if [[ ${#_upg_sched_entries[@]} -gt 0 ]]; then
        _ORPHAN_SCHEDULED=$(( _ORPHAN_SCHEDULED + 1 ))
      fi
    else
      warn "Orphan (left in place): ${_upg_orphan_rel} -- retired/${_RETIRED_TS}/${_upg_orphan_rel} already exists or the move failed"
      _ORPHAN_KEPT+=("$_upg_orphan_rel")
    fi
  done < <(find "$_upg_sweep_dir" \( "${_upg_prune_expr[@]}" \) -prune \
             -o \( -type f -o -type l \) -print0 2>/dev/null | LC_ALL=C sort -z)
done

if [[ "$_ORPHAN_COUNT" -eq 0 ]]; then
  info "No orphaned files: every file in the deposited directories is in the deposited tree."
elif [[ ${#_ORPHAN_KEPT[@]} -gt 0 ]]; then
  # Remedy: a no-argument re-run with --force moves them; a version-targeted
  # run cannot be repeated at the same version, so name the move by hand.
  _upg_first_kept="${_ORPHAN_KEPT[0]}"
  if [[ "$FORCE_UPGRADE" != "true" && -z "$REQUESTED_VERSION" ]]; then
    _upg_orphan_remedy="PGAI_AGENT_KANBAN_ROOT_PATH='${KANBAN_ROOT}' '${KANBAN_ROOT}/scripts/upgrade.sh' --dev-tree '${_UPG_ORIGINAL_DEV_TREE:-$DEV_TREE}'"
    [[ -n "$WAKE_TIER" ]] && _upg_orphan_remedy+=" --wake-tier ${WAKE_TIER}"
    _upg_orphan_remedy+=" --force"
    warn "${#_ORPHAN_KEPT[@]} orphaned file(s) left in place. To move them aside to retired/<UTC timestamp>/, re-run with --force: ${_upg_orphan_remedy}"
  else
    # $ts is expanded by the operator's shell when the line is pasted, not here.
    # shellcheck disable=SC2016
    printf -v _upg_orphan_remedy \
      'ts="$(date -u +%%Y%%m%%dT%%H%%M%%SZ)" && mkdir -p %q/retired/"$ts"/%q && mv -- %q %q/retired/"$ts"/%q' \
      "$KANBAN_ROOT" "$(dirname "$_upg_first_kept")" "${KANBAN_ROOT}/${_upg_first_kept}" \
      "$KANBAN_ROOT" "$_upg_first_kept"
    warn "${#_ORPHAN_KEPT[@]} orphaned file(s) left in place. Move each one aside by hand, for example: ${_upg_orphan_remedy}"
  fi
  unset _upg_first_kept _upg_orphan_remedy
fi
unset _upg_sweep_roots _upg_sweep_root _upg_sweep_dir _upg_orphan_path _upg_orphan_rel
unset _upg_sched_entries _upg_sched_entry _upg_sched_note _UPG_SCHED_STATE _UPG_SCHED_CRONTAB _UPG_SCHED_HITS
unset _upg_prune_expr _upg_cache_name _UPG_GENERATED_FILES _UPG_OPERATOR_PLUGIN_ROOTS

# ---------------------------------------------------------------------------
# Crontab Python refusal (recorded by the crontab Python check above).
# ---------------------------------------------------------------------------
if [[ -n "$_UPG_CRON_PYTHON_REFUSAL" ]]; then
  # shellcheck source=lib/error_contract.sh
  source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/error_contract.sh"
  # BLOCK-WORTHY (docs/blocking-site-census.md): reporting success over a
  # crontab whose kanban jobs all refuse to start would leave the sweep and
  # cleanup silently stopped while the board looks healthy. The deposit,
  # VERSION stamp and migrations above stand; only the crontab needs the
  # remedy.
  pgai_emit_error_contract \
    "upgrade.cron-python-too-old" \
    "${_UPG_CRON_PYTHON_REFUSAL} The files, VERSION and migrations of this upgrade are in place; only the crontab needs the command below." \
    "${_UPG_CRON_PYTHON_REMEDY}"
  # CENSUS-ANCHOR: upgrade-cron-python-01
  exit 1
fi

# ---------------------------------------------------------------------------
# Success summary
# ---------------------------------------------------------------------------
echo ""
ok "Upgrade complete!"
if [[ -n "$REQUESTED_VERSION" ]]; then
  ok "upgraded ${_UPG_INSTALLED_VERSION} -> ${_UPG_TARGET_VERSION} (from tag ${_UPG_RESOLVED_TAG})"
fi
echo ""
echo "${C_BOLD}Summary:${C_RESET}"
echo "  Kanban root:       $KANBAN_ROOT"
if [[ -n "$BACKUP_PATH" && -f "$BACKUP_PATH" ]]; then
  echo "  Backup tarball:    $BACKUP_PATH  (chmod 600; includes secrets)"
fi
# A version-targeted upgrade lays down from a temporary worktree of the tag;
# the summary names the dev tree it was cut from and the tag, never that
# worktree, which is pruned on exit.
if [[ -n "${_UPG_CLEAN_SRC_WORKTREE:-}" ]]; then
  echo "  Dev tree:          ${_UPG_ORIGINAL_DEV_TREE} (tag ${_UPG_RESOLVED_TAG})"
else
  echo "  Dev tree:          $DEV_TREE"
fi
if [[ -n "$REQUESTED_VERSION" ]]; then
  echo "  Version:           ${_UPG_INSTALLED_VERSION} -> ${_UPG_TARGET_VERSION} (tag ${_UPG_RESOLVED_TAG})"
fi
if [[ -n "$WAKE_TIER" ]]; then
  echo "  Wake tier:         ${WAKE_TIER} (--wake-tier)"
else
  if [[ -n "$_UPG_CRON_PATH_REPAIRED" ]]; then
    echo "  Wake tier:         ${_UPG_DETECTED_TIER:-none} (detected; only the managed block's PATH line changed)"
  else
    echo "  Wake tier:         ${_UPG_DETECTED_TIER:-none} (detected; crontab untouched)"
  fi
fi
if [[ "$_RETIRED_COUNT" -gt 0 ]]; then
  echo "  Retired:           ${_RETIRED_COUNT} file(s) -> ${_RETIRED_DEST_LABEL}"
else
  echo "  Retired:           none"
fi
if [[ ${#_UPG_OVERWRITTEN[@]} -eq 0 ]]; then
  echo "  Overwritten:       none"
else
  if [[ -n "$BACKUP_PATH" && -f "$BACKUP_PATH" ]]; then
    _upg_old_copies="old copies: $BACKUP_PATH"
  else
    _upg_old_copies="no pre-upgrade backup was made"
  fi
  echo "  Overwritten:       ${#_UPG_OVERWRITTEN[@]} file(s) whose installed copy differed (list: ${_UPG_OVERWRITTEN_LIST:-not written}; ${_upg_old_copies})"
  unset _upg_old_copies
fi
# Orphans a scheduler entry still runs, moved aside by this run.
_upg_sched_suffix=""
if [[ "$_ORPHAN_SCHEDULED" -gt 0 ]]; then
  _upg_sched_suffix=", ${_ORPHAN_SCHEDULED} still named by a scheduler entry (see the Scheduled orphan lines)"
fi
if [[ "$_ORPHAN_COUNT" -eq 0 ]]; then
  echo "  Orphans:           none"
elif [[ ${#_ORPHAN_KEPT[@]} -eq 0 ]]; then
  echo "  Orphans:           ${_ORPHAN_MOVED} file(s) moved aside -> retired/${_RETIRED_TS}/${_upg_sched_suffix}"
elif [[ "$_ORPHAN_MOVED" -gt 0 ]]; then
  echo "  Orphans:           ${_ORPHAN_COUNT} file(s); ${_ORPHAN_MOVED} moved aside -> retired/${_RETIRED_TS}/, ${#_ORPHAN_KEPT[@]} left in place${_upg_sched_suffix}"
else
  echo "  Orphans:           ${_ORPHAN_COUNT} file(s) left in place (not in the deposited tree; --force moves them aside)"
fi
# _upg_join_skills <item>... — "a, b, c", or "none" with no items.
_upg_join_skills() {
  if [[ $# -eq 0 ]]; then
    printf 'none'
  else
    local joined
    joined="$(printf '%s, ' "$@")"
    printf '%s' "${joined%, }"
  fi
}
if [[ ${#_UPG_SHIPPED_SKILLS[@]} -gt 0 ]]; then
  echo "  Skills staged:     $(_upg_join_skills "${_UPG_SHIPPED_SKILLS[@]}") (skills/)"
else
  echo "  Skills staged:     none (this tree ships no skills)"
fi
if [[ ${#_UPG_SKILLS_REMOVED[@]} -gt 0 ]]; then
  echo "  Skills removed:    $(_upg_join_skills "${_UPG_SKILLS_REMOVED[@]}") (no longer shipped; unedited)"
fi
if [[ ${#_UPG_SKILLS_KEPT[@]} -gt 0 ]]; then
  echo "  Skills kept:       $(_upg_join_skills "${_UPG_SKILLS_KEPT[@]}") (no longer shipped; edited, so left in place and now yours)"
fi
echo "  Operator skills:   $(_upg_join_skills "${_UPG_OPERATOR_SKILLS[@]+"${_UPG_OPERATOR_SKILLS[@]}"}") (operator-owned; left alone)"
# The rebuild names the checkout this upgrade read, so it runs as printed on an
# install with no [paths] dev_tree_path, and --latest, because a build leaves
# pgai-kanban:latest on the old image unless told to move it. FLAVOR stays a
# word: reading the flavor pgai-kanban:latest names would need the engine.
echo "  Container images:  rebuild with '${KANBAN_ROOT}/scripts/container-build.sh' --all --latest FLAVOR --dev-tree '${_UPG_ORIGINAL_DEV_TREE:-$DEV_TREE}'"
echo "                     (FLAVOR: the flavor the container runs, e.g. debian; the same command with --list in place of --all --latest FLAVOR, run before the rebuild, shows which flavor pgai-kanban:latest names)"
echo ""
echo "${C_BOLD}Protected (preserved):${C_RESET}"
echo "  kanban.cfg, projects.cfg, secrets, shell-env, claude-env, pseudocron.env"
echo "  projects/ directory (all per-project state; seeded intake templates refreshed, see above)"
if [[ -n "$_UPG_CRON_PATH_REPAIRED" ]]; then
  echo "  crontab (detected tier: ${_UPG_DETECTED_TIER:-none}; every line kept but the managed block's PATH line, which now leads with ${_UPG_CRON_PATH_REPAIRED})"
elif [[ -z "$WAKE_TIER" ]]; then
  echo "  crontab (left untouched; detected tier: ${_UPG_DETECTED_TIER:-none})"
else
  echo "  crontab lines outside the kanban-managed block (tier ${WAKE_TIER} applied to the block)"
fi
echo "  pseudocron.cfg (kept as-is; tier: ${_UPG_PSEUDOCRON_TIER:-none})"
if [[ ${#_WRAPPER_SUMMARY_LINES[@]} -gt 0 ]]; then
  for _wrapper_line in "${_WRAPPER_SUMMARY_LINES[@]}"; do
    echo "  agent wrappers, ${_wrapper_line}"
  done
else
  echo "  agent wrappers (pass --add-claude-agents / --add-codex-agents to refresh)"
fi
if [[ ${#_SKILL_SUMMARY_LINES[@]} -gt 0 ]]; then
  for _skill_line in "${_SKILL_SUMMARY_LINES[@]}"; do
    echo "  provider skills, ${_skill_line}"
  done
else
  echo "  provider skills (pass --add-claude-skills / --add-codex-skills to install)"
fi
echo "  operator skills under skills/ (never written, moved or deleted)"
echo ""
if [[ -f "$KANBAN_ROOT/shell-env" ]]; then
  echo "shell-env: kept as it is ($KANBAN_ROOT/shell-env)."
else
  # Not created here: the root's shell-env is the operator's file. Without it
  # a script started from a shell that does not export the root stops there.
  echo "shell-env: none at $KANBAN_ROOT/shell-env, and upgrade.sh does not create one. A script started"
  echo "  without PGAI_AGENT_KANBAN_ROOT_PATH exported stops until it exists; to write it:"
  echo "  printf 'export PGAI_AGENT_KANBAN_ROOT_PATH=\"\${PGAI_AGENT_KANBAN_ROOT_PATH:-%s}\"\n' $(printf '%q' "$KANBAN_ROOT") >> $(printf '%q' "$KANBAN_ROOT/shell-env")"
fi
echo ""
# HOW_TO.md is not installed: the line names the copy in the checkout this
# upgrade read (the dev tree a version-targeted run cut its worktree from).
_upg_howto="${_UPG_ORIGINAL_DEV_TREE:-$DEV_TREE}/HOW_TO.md"
if [[ -f "$_upg_howto" ]]; then
  echo "Settings: check yours against the note 'Settings are read more strictly' in $_upg_howto."
else
  echo "Settings: check yours against the note 'Settings are read more strictly' in HOW_TO.md of the pgai-agent-kanban source."
fi
unset _upg_howto
echo "See $KANBAN_ROOT/docs/OPERATIONS.md for operating the upgraded install."
echo ""

unset _RETIRED_COUNT _RETIRED_DEST_LABEL _RETIRED_TS _WRAPPER_SUMMARY_LINES _wrapper_line
unset _ORPHAN_COUNT _ORPHAN_MOVED _ORPHAN_KEPT _ORPHAN_SCHEDULED _upg_sched_suffix
unset _UPG_OVERWRITTEN _UPG_OVERWRITTEN_LIST
unset _SKILL_SUMMARY_LINES _skill_line _UPG_SHIPPED_SKILLS _UPG_SKILLS_REMOVED _UPG_SKILLS_KEPT
unset _UPG_OPERATOR_SKILLS INSTALLED_SKILLS_STATE
unset _UPG_DETECTED_TIER _UPG_PSEUDOCRON_TIER _UPG_CRON_PATH_REPAIRED

exit 0
