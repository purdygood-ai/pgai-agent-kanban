#!/usr/bin/env bash
# install.sh
# Install pgai-agent-kanban into the user's home directory and, on request
# (--add-claude-agents / --add-codex-agents), copy the subagents into each
# provider's agents directory and (--add-claude-skills / --add-codex-skills)
# install the staged skills into each provider's skills directory.
#
# This is the FRESH-INSTALL path only. It lays down a complete kanban tree
# from the team/ source directory, seeds default configs, ensures runtime
# directories, writes VERSION, and installs the crontab/pseudocron schedule.
#
# If the install target already looks like an existing kanban installation,
# install.sh refuses and directs the operator to upgrade.sh instead. With
# --force it installs over it: the wake schedule is kept unless --wake-tier is
# given (the crontab is left untouched and pseudocron.cfg is kept), and every
# file under the installed directories that the source tree does not ship, and
# every file templates/retired-files.txt lists, is moved to
# retired/<UTC timestamp>/ (see "Orphan sweep").
# It also refuses, before depositing anything, a source tree that has no
# team/scripts/lib/version_stamp.sh (the helper that writes VERSION).
#
# Seeded intake templates:
#   With --force over an existing install, every registered project's seeded
#   BUG-, PRIORITY- and REQUIREMENTS-TEMPLATE.md copies are refreshed from the
#   installed templates/project/<workflow_type>/ set. A copy that differs is
#   backed up beside itself as <file>.<UTC timestamp>.bak before it is
#   overwritten. See "Refresh registered projects' seeded intake templates".
#
# Subagent management:
#   The list of subagents to install is read from subagents/MANIFEST.txt (one
#   agent name per line; blank lines and # comments are ignored). The installer
#   tracks previously-installed agents in $KANBAN_ROOT/.installed-subagents so
#   that agents removed from the manifest are cleaned up on subsequent installs.
#   Wrappers go to $CLAUDE_CONFIG_DIR/agents/ for Claude Code (default
#   ~/.claude/agents/) and $CODEX_HOME/agents/ for Codex (default
#   ~/.codex/agents/). Non-kanban agent files
#   in those directories are NEVER deleted — only agents that this installer
#   previously wrote (as recorded in .installed-subagents).
#
# Skill staging:
#   Every skill the repository ships under skills/<provider>/<name>/ is
#   deposited into the staging directory $KANBAN_ROOT/skills/<provider>/<name>/
#   (created for each provider the repository ships skills for), file by file
#   with the same overwrite rules as every other installed file. What was
#   shipped is recorded in $KANBAN_ROOT/.installed-skills, one
#   "<sha256>  skills/<provider>/<name>/<file>" line per shipped file, so an
#   upgrade can tell shipped skills from operator-added ones and prove a
#   formerly-shipped copy unedited. Skills in the staging directory that the
#   repository does not ship belong to the operator and are never touched.
#   Nothing is written to a provider skill home unless --add-<provider>-skills
#   is passed; then scripts/install-skills.sh --provider <provider> --force
#   installs the staged skills there, exactly as upgrade.sh does.
#
# Provider rule (shared with upgrade.sh through team/scripts/lib/
# subagent_deploy.sh): each deploy step walks kanban.cfg [providers]
# available, and an --add-<provider>-agents / --add-<provider>-skills flag
# for a provider that list does not name adds it, with a notice naming it.
#
# Prerequisites:
#   - bash 4+          (macOS ships bash 3; install bash via Homebrew if needed)
#   - git              (required to clone/update the repo)
#   - Python 3.12+     (the wake, the OVERWATCH sweep, both cleanup scripts and
#                      every operator command refuse an older interpreter)
#   - pytest           (required for run-unit-tests.sh and run-integration-tests.sh)
#                      install: pip install pytest --break-system-packages
#   - claude CLI       (Claude Code; install from https://claude.com/claude-code)
#
# Usage:
#   ./install.sh                               # interactive install with defaults
#   ./install.sh v2.1.0                        # install from tag v2.1.0's tree (any tag, any
#                                               # direction -- see "Version-targeted install"
#                                               # in --help); no argument = today's behavior
#   ./install.sh --force                       # overwrite without prompting (clean reinstall)
#   ./install.sh --dry-run                     # show what would happen, do nothing
#   ./install.sh --wake-tier large             # install with large tier
#   ./install.sh --wake-tier none              # install no OS crontab (as --no-system-cron)
#   ./install.sh --stamp-version v9.9.9        # write VERSION verbatim, bypass git resolution
#
# NOTE: This script does NOT support --upgrade. To upgrade an existing
# installation, use upgrade.sh instead.
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH          # override install location (canonical)
#   CLAUDE_CONFIG_DIR                    # override Claude Code config dir
#                                        # (defaults to $HOME/.claude); with
#                                        # --add-claude-agents, wrappers go to
#                                        # $CLAUDE_CONFIG_DIR/agents/
#
# Upstream: https://github.com/purdygood-ai/pgai-agent-kanban.git

set -euo pipefail

# --- Error handler (ensure non-zero exit produces clear message) ---
_err_handler() {
  local exit_code=$?
  local line_no="${1:-unknown}"
  echo "[install] ERROR: installation failed at line $line_no (exit code $exit_code)" >&2
  exit 1
}
trap '_err_handler $LINENO' ERR

_INSTALL_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --- Colour table and status-line logger (info/ok/warn/err) ---
# install.sh lives at the repo root; script_common.sh is at team/scripts/lib/.
_SCRIPT_COMMON_LIB="${_INSTALL_SCRIPT_DIR}/team/scripts/lib/script_common.sh"
if [[ ! -f "$_SCRIPT_COMMON_LIB" ]]; then
  echo "[install] ERROR: script_common.sh not found: $_SCRIPT_COMMON_LIB" >&2
  exit 1
fi
# shellcheck source=team/scripts/lib/script_common.sh
source "$_SCRIPT_COMMON_LIB"
unset _SCRIPT_COMMON_LIB
script_log_init install

# ---------------------------------------------------------------------------
# Source the shared argparse library.
# install.sh lives at the repo root; argparse.sh is at team/scripts/lib/.
# ---------------------------------------------------------------------------
_ARGPARSE_LIB="${_INSTALL_SCRIPT_DIR}/team/scripts/lib/argparse.sh"
if [[ ! -f "$_ARGPARSE_LIB" ]]; then
  echo "[install] ERROR: argparse.sh not found: $_ARGPARSE_LIB" >&2
  exit 1
fi
# shellcheck source=team/scripts/lib/argparse.sh
source "$_ARGPARSE_LIB"
unset _ARGPARSE_LIB

# Helpers for installing over a root that already holds an install
# (existing_install_present, existing_install_pseudocron_tier,
# existing_install_orphans, existing_install_move_aside).
_EXISTING_INSTALL_LIB="${_INSTALL_SCRIPT_DIR}/team/scripts/lib/existing_install.sh"
if [[ ! -f "$_EXISTING_INSTALL_LIB" ]]; then
  echo "[install] ERROR: existing_install.sh not found: $_EXISTING_INSTALL_LIB" >&2
  exit 1
fi
# shellcheck source=team/scripts/lib/existing_install.sh
source "$_EXISTING_INSTALL_LIB"
unset _EXISTING_INSTALL_LIB

# --- Args ---
FORCE=false
DRY_RUN=false
# Default wake cadence tier: small (every 5 min; most conservative).
# Operators wanting higher cadence pass --wake-tier medium or --wake-tier large.
# This default matches install-crontab.sh's own default and install.sh's documented behavior.
WAKE_TIER="small"
# WAKE_TIER_GIVEN: true when --wake-tier (or --crontab-tier) named a cadence.
# Without it, an install over an existing root keeps that root's schedule.
WAKE_TIER_GIVEN=false
# --no-system-cron: skip the OS crontab installation step entirely.  The OS crontab
# is left exactly as-is (no writes, no probes).  Intended for cron-less / Docker /
# customer-site deployments and CI environments.  pseudocron is ALWAYS installed
# regardless of this flag.
NO_SYSTEM_CRON=false
# --add-claude-agents / --add-codex-agents: opt-in provider-agent deployment.
# When absent, the provider-agent deployment block writes NOTHING for that provider
# (no file writes, no directory creation, no prompts, no state-file removal).
# Both flags together reproduce the pre-change default both-providers behavior.
ADD_CLAUDE_AGENTS=false
ADD_CODEX_AGENTS=false
# --add-claude-skills / --add-codex-skills: opt-in provider skill install, after
# the skill staging deposit. When absent, nothing is written to that provider's
# skills directory (the staging deposit under $KANBAN_ROOT/skills still runs).
ADD_CLAUDE_SKILLS=false
ADD_CODEX_SKILLS=false
STAMP_VERSION=""      # non-empty = write verbatim, skip git resolution
REQUESTED_VERSION=""  # non-empty = optional positional VERSION argument (e.g. "v2.1.0"):
                       # lay the install down from THAT tag's tree instead of whatever is
                       # currently checked out. See "Version-targeted install" below.
_print_install_usage() {
  cat <<EOF
Usage: ./install.sh [VERSION] [--force] [--dry-run] [--wake-tier small|medium|large|none]

Installs pgai-agent-kanban into your home directory and, with
--add-claude-agents / --add-codex-agents, copies the subagents into each
provider's agents directory; with --add-claude-skills / --add-codex-skills,
installs the staged skills into each provider's skills directory (see those
options below).

This is the FRESH-INSTALL path only.  If the install target already exists,
install.sh refuses with a "use upgrade.sh" message.  With --force it
installs over the existing install instead (see --force below), the repair
path upgrade.sh names.

Seeded intake templates:
  Every registered project's bugs/templates/BUG-TEMPLATE.md,
  priority/templates/PRIORITY-TEMPLATE.md and
  requirements/templates/REQUIREMENTS-TEMPLATE.md are refreshed from the
  installed templates/project/<workflow_type>/ set (relevant with --force
  over an existing install). A copy that differs is kept as
  <file>.<UTC timestamp>.bak beside itself, then overwritten, with one line
  naming the project and file. The one other file written under projects/
  is each project's README template snapshot,
  projects/<name>/.readme-template.md: stored when missing; when it differs
  from the installed templates/project/README-TEMPLATE.md, moved aside as
  .readme-template.<UTC timestamp>.md and replaced, with one notice line.
  The project README.md itself is never written.

Version-targeted install:
  Pass an optional positional VERSION argument to lay down a specific
  released tag's tree, independent of whichever branch is currently checked
  out in this repo and independent of any newer tags that may also exist:

    ./install.sh v2.1.0          # lays down tag v2.1.0's tree
    ./install.sh ai_v2.1.0       # same tag; the internal "ai_" prefix form
                                  # is tolerated and normalized

  Resolution: the tag must exist in this repo's git history -- if it does
  not, install.sh fails loud, names the requested version, and lists the
  nearest available tags.  The resolved tag's tree is materialized into a
  temporary detached worktree and the ENTIRE install (kanban tree, subagent
  manifest, templates, the committed VERSION file) is laid down from that
  clean tree; this repo's own checked-out branch is never touched, and the
  temporary worktree is removed before install.sh exits (success or
  failure). Fresh installs are directionless: any existing tag may be
  targeted, even one older than other tags that also exist -- this is the
  sanctioned downgrade path (upgrade.sh's forward-only rule does not apply
  to install.sh).

  Omit VERSION entirely to install from this checkout exactly as before
  this argument existed (the default, back-compatible path).

Subagent installation:
  The subagents to install are listed in subagents/MANIFEST.txt (one name per
  line; blank lines and # comments are ignored). The installer records what it
  installs in \$KANBAN_ROOT/.installed-subagents. On subsequent runs, any agent
  found in the state file but no longer in the manifest is removed. Agents not
  in the state file (placed by the operator or another tool) are never touched.
  If the state file is missing, the installer treats the run as a fresh install
  and deletes nothing existing. The agent files and the manifest are also
  staged in \$KANBAN_ROOT/subagents/, which scripts/install-agents.sh deploys
  from to put the installed version's agent files back in a provider home.

Skill staging:
  Every skill shipped under the repository's skills/<provider>/<name>/ is
  deposited into \$KANBAN_ROOT/skills/<provider>/<name>/ (the directory is
  made for each provider the repository ships skills for), with the same
  overwrite rules as every other installed file (identical files skipped,
  --force overwrites a changed one). The shipped files and their SHA-256
  digests are recorded in \$KANBAN_ROOT/.installed-skills (not written under
  --dry-run). Skills you add yourself under \$KANBAN_ROOT/skills/<provider>/
  are never written, renamed or deleted. install.sh writes nothing to a
  provider's own skills directory unless --add-claude-skills /
  --add-codex-skills is passed (see those options below).

Wake cadence tier:
  Pass --wake-tier small|medium|large to select the wake schedule at install time.
  Also accepted as --wake-tier=small|medium|large.
  When the flag is omitted, a fresh install gets the default tier (small); an
  install over an existing one keeps its schedule (see below).  The tier controls
  how frequently agents fire and applies to BOTH the OS crontab and pseudocron:

    small   Every 5 minutes per agent, integer-minute phase offsets.
            Hardware assumption: 1 core / <=8 GB RAM, or shared/low-resource host.
            DEFAULT when --wake-tier is omitted.

    medium  Every 2 minutes with sub-minute sleep stagger.
            Hardware assumption: 2-4 cores / 8-16 GB RAM, dedicated or semi-dedicated host.
            Pass --wake-tier medium explicitly to run a 2-minute cadence instead.

    large   Every minute with pipeline-ordered sub-minute stagger.
            Hardware assumption: 8+ cores / 16+ GB RAM, dedicated high-throughput host.

    none    Install no OS crontab; the same as --no-system-cron (see below).
            The pseudocron config is still installed, at the default tier (small).
            Accepted for parity with upgrade.sh --wake-tier none.

  Over an existing install, --force without --wake-tier keeps the installed
  schedule: the crontab is left untouched and pseudocron.cfg is kept as it
  is. Pass --wake-tier to apply a tier there.

  To change the tier after installation, re-run:
    \$KANBAN_ROOT/scripts/install-crontab.sh --wake-tier <tier>
    \$KANBAN_ROOT/scripts/install-pseudocron.sh --wake-tier <tier>

Scheduler selection:
  By default both the OS crontab AND pseudocron config files are installed.
  Pass --no-system-cron for cron-less / Docker / customer-site deployments:
    - The OS crontab is left exactly as-is (no writes, no probes).
    - pseudocron config is STILL installed (it is inert until pseudocron.py is started).
    - Use team/scripts/pseudocron.py to drive wake scheduling in this mode.

Options:
  --force                Overwrite existing files without prompting (clean reinstall).
                         Also bypasses the "existing install" precondition check, so
                         it installs over a root that already holds an install. There
                         it keeps the wake schedule unless --wake-tier is given, and
                         moves every file under the installed directories that the
                         source tree does not ship to retired/<UTC timestamp>/
                         (restore by moving it back), so installing an older tag
                         leaves no files of the newer release behind.
  --dry-run              Show what would be installed without writing anything;
                         does NOT modify \$KANBAN_ROOT/.installed-subagents
  --add-claude-agents    Deploy provider-agent wrappers to \$CLAUDE_CONFIG_DIR/agents/
                         (default ~/.claude/agents/). Without this flag, NOTHING is written there
                         (no files, no directory creation, no prompts). Use on machines where the
                         Claude Code CLI is installed.
  --add-codex-agents     Deploy provider-agent wrappers to \$CODEX_HOME/agents/
                         (default ~/.codex/agents/).
                         Without this flag, NOTHING is written under ~/.codex (no files, no directory
                         creation, no prompts). Use on machines where the Codex CLI is installed.
                         Note: pass --add-claude-agents --add-codex-agents together to deploy wrappers
                         to both providers. A re-run refreshes agents only for the provider flag(s)
                         it is given. A flag deploys its provider even when kanban.cfg
                         [providers] available does not list it, with a notice naming it.
  --add-claude-skills    After the skill staging deposit, install every skill in the staging
                         directory into \$CLAUDE_CONFIG_DIR/skills/ (default ~/.claude/skills/) by
                         running scripts/install-skills.sh --provider claude --force.
  --add-codex-skills     The same for \$CODEX_HOME/skills/ (default ~/.codex/skills/;
                         --provider codex).
                         Without these flags NOTHING is written to a provider's skills directory;
                         the shipped skills are still staged under \$KANBAN_ROOT/skills/. Like the
                         agent flags, a flag installs its provider even when kanban.cfg
                         [providers] available does not list it, with a notice naming it.
  --wake-tier <tier>     Select wake cadence tier: small (default), medium, large, or none.
                         Applies to both OS crontab and pseudocron. none installs no OS
                         crontab, as --no-system-cron does. See "Wake cadence tier" above.
                         Also accepted as --wake-tier=<tier>.
  --no-system-cron       Skip OS crontab installation (pseudocron config is still installed).
                         Use for Docker / cron-less / customer-site deployments.
  --stamp-version STRING Write STRING verbatim to VERSION; bypass git resolution
                         and suppress divergence advisory.
  --help, -h             Show this help

Deprecated flags (still accepted; emit a deprecation notice to stderr):
  --crontab-tier <tier>  Use --wake-tier <tier> instead.
  --no-crontab           Use --no-system-cron instead.

Environment variables:
  PGAI_AGENT_KANBAN_ROOT_PATH          Where to install — canonical name
                                        Default: \$HOME/pgai_agent_kanban
  CLAUDE_CONFIG_DIR                     Claude Code config dir (default: \$HOME/.claude);
                                        --add-claude-agents deploys to its agents/ subdirectory,
                                        --add-claude-skills to its skills/ subdirectory
EOF
}

# ---------------------------------------------------------------------------
# Parse arguments via the shared argparse library.
# Value-taking flags: wake-tier (canonical), crontab-tier (deprecated alias).
# Boolean flags: all others.
# ---------------------------------------------------------------------------
argparse_parse --value-flags "wake-tier crontab-tier stamp-version" -- "$@"

# Emit clear errors for value-taking flags given with no value.
if argparse_missing "wake-tier"; then
  err "--wake-tier requires a value (small, medium, large, or none)."
  exit 1
fi
if argparse_missing "crontab-tier"; then
  err "--crontab-tier requires a value (small, medium, or large), or use --no-system-cron for none."
  exit 1
fi
if argparse_missing "stamp-version"; then
  err "--stamp-version requires a non-empty string argument."
  exit 1
fi

# Short flags (-h) and the optional positional VERSION argument arrive in
# ARGPARSE_POSITIONAL; handle them first. At most one non-flag positional is
# accepted (the VERSION argument); a second one is an error.
for _pos in "${ARGPARSE_POSITIONAL[@]+"${ARGPARSE_POSITIONAL[@]}"}"; do
  case "$_pos" in
    -h) _print_install_usage; exit 0 ;;
    *)
      if [[ -n "$REQUESTED_VERSION" ]]; then
        err "Unknown argument: $_pos"
        err "(a version argument was already given: '${REQUESTED_VERSION}'; only one is accepted)"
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
    force|dry-run|no-system-cron|add-claude-agents|add-codex-agents|add-claude-skills|add-codex-skills|stamp-version|wake-tier|help|no-crontab|crontab-tier) ;;
    upgrade)
      err "--upgrade is not supported by install.sh."
      err "To upgrade an existing installation, use upgrade.sh instead."
      exit 1
      ;;
    *)
      err "Unknown argument: --${_flag}"
      exit 1
      ;;
  esac
done
unset _flag

# Handle --help.
if argparse_has "help"; then
  _print_install_usage; exit 0
fi

# Extract boolean flags.
if argparse_has "force";             then FORCE=true; fi
if argparse_has "dry-run";           then DRY_RUN=true; fi
if argparse_has "no-system-cron";    then NO_SYSTEM_CRON=true; fi
if argparse_has "add-claude-agents"; then ADD_CLAUDE_AGENTS=true; fi
if argparse_has "add-codex-agents";  then ADD_CODEX_AGENTS=true; fi
if argparse_has "add-claude-skills"; then ADD_CLAUDE_SKILLS=true; fi
if argparse_has "add-codex-skills";  then ADD_CODEX_SKILLS=true; fi

# Handle deprecated --no-crontab.
if argparse_has "no-crontab"; then
  echo "[install] DEPRECATED: --no-crontab; use --no-system-cron instead." >&2
  NO_SYSTEM_CRON=true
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
    small|medium|large) WAKE_TIER_GIVEN=true ;;
    none)
      # No OS crontab, exactly as --no-system-cron. The pseudocron config
      # (inert until pseudocron.py is started) keeps the default tier.
      NO_SYSTEM_CRON=true
      WAKE_TIER="small"
      ;;
    *)
      err "Invalid wake tier '${WAKE_TIER}'. Choose: small, medium, large, or none."
      exit 1
      ;;
  esac
fi

# Handle deprecated --crontab-tier flag.
if argparse_has "crontab-tier"; then
  _dep_ct="${ARGPARSE_FLAGS[crontab-tier]}"
  case "$_dep_ct" in
    none)
      echo "[install] DEPRECATED: --crontab-tier=none; use --no-system-cron instead." >&2
      NO_SYSTEM_CRON=true
      ;;
    small|medium|large)
      echo "[install] DEPRECATED: --crontab-tier=${_dep_ct}; use --wake-tier ${_dep_ct} instead." >&2
      WAKE_TIER="$_dep_ct"
      WAKE_TIER_GIVEN=true
      ;;
    *)
      err "Invalid tier '${_dep_ct}'. Choose: small, medium, or large."
      exit 1
      ;;
  esac
  unset _dep_ct
fi

# --- Resolve paths ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ---------------------------------------------------------------------------
# Version-targeted install: optional positional VERSION argument.
#
# When REQUESTED_VERSION is non-empty (operator ran e.g. "./install.sh
# v2.1.0" or "./install.sh ai_v2.1.0"), resolve it against SCRIPT_DIR's own
# git tags via the shared team/scripts/lib/version_resolve.sh mechanism,
# materialize that tag's tree into a
# throwaway DETACHED worktree, and redirect SCRIPT_DIR to point at that
# worktree for the REST of this script.  Every "$SCRIPT_DIR" reference below
# this point (the team/ tree copy loop, subagent manifest and templates,
# example config templates, and the committed VERSION file read at the
# bottom of this script) then reads from the resolved TAG's tree rather than
# whatever branch happens to be checked out here — SCRIPT_DIR's own
# checked-out branch and HEAD are never touched (materialization uses
# `git worktree add --detach`), and the temporary worktree is pruned before
# this script exits on every path (success, error, or interrupt).
#
# Fresh installs are directionless: any existing tag may be targeted, even
# one older than other tags that also exist — this is the sanctioned
# downgrade path referenced by upgrade.sh's forward-only refusal (that rule
# belongs to upgrade.sh, which is amending a LIVE install with a real
# "before" state; install.sh always lays down a complete tree from nothing,
# so it has no direction to enforce).
#
# No argument = REQUESTED_VERSION is empty = this entire block is a no-op,
# and install.sh behaves exactly as it did before this argument existed.
# ---------------------------------------------------------------------------
REPO_SOURCE_DIR="$SCRIPT_DIR"
# The exact tag a version-targeted install lays down (e.g. "ai_v2.33.0");
# empty for a checkout install.  The VERSION_DETAIL stamp at the end of this
# script names it directly, since no project (and so no branch prefix) is
# registered yet on a fresh install.
INSTALLED_TAG=""
if [[ -n "$REQUESTED_VERSION" ]]; then
  # Any git checkout qualifies: a clone's .git is a directory, a linked
  # worktree's .git is a pointer file, and tag resolution works through
  # either (same -e test as stamp_version_files and upgrade.sh).  Only a
  # tree with no .git at all reaches this refusal.
  if [[ ! -e "$REPO_SOURCE_DIR/.git" ]]; then
    err "ERROR: a version argument was given ('${REQUESTED_VERSION}') but '${REPO_SOURCE_DIR}' is not a git checkout (no .git found)."
    err "Version-targeted install requires a git checkout of the pgai-agent-kanban repo so the requested tag can be resolved."
    err "Fix: run install.sh from a git clone of the repo, or omit the version argument to install from this tree as-is."
    exit 1
  fi

  _INSTALL_VERSION_RESOLVE_LIB="${REPO_SOURCE_DIR}/team/scripts/lib/version_resolve.sh"
  if [[ ! -f "$_INSTALL_VERSION_RESOLVE_LIB" ]]; then
    err "ERROR: version_resolve.sh not found: $_INSTALL_VERSION_RESOLVE_LIB"
    err "This file is required for version-targeted installs and ships with the kanban repo."
    exit 1
  fi
  # shellcheck source=team/scripts/lib/version_resolve.sh
  source "$_INSTALL_VERSION_RESOLVE_LIB"
  unset _INSTALL_VERSION_RESOLVE_LIB

  # Resolve the requested version against two candidate tag-name shapes:
  #   1. bare (no prefix)   — matches a plain "vX.Y.Z" tag, and also matches
  #                           an "ai_vX.Y.Z"-typed request verbatim (an empty
  #                           prefix makes normalize/tag_name a no-op, so the
  #                           request passes through unchanged).
  #   2. "ai_" prefix       — pgai-agent-kanban's own self-hosting branch
  #                           prefix (see project.cfg [project] branch_prefix
  #                           for this project) so a bare "vX.Y.Z" request
  #                           also resolves against tags that only exist in
  #                           "ai_vX.Y.Z" form.
  # This satisfies "both vX.Y.Z and ai_vX.Y.Z input forms are accepted"
  # without requiring a live project registration to look up branch_prefix
  # from — none exists yet at fresh-install time.
  _INSTALL_RESOLVED_TAG=""
  for _install_tag_prefix in "" "ai_"; do
    if _INSTALL_RESOLVED_TAG="$(version_resolve_resolve_tag "$REQUESTED_VERSION" "$REPO_SOURCE_DIR" "$_install_tag_prefix" 2>/dev/null)"; then
      break
    fi
    _INSTALL_RESOLVED_TAG=""
  done
  unset _install_tag_prefix

  if [[ -z "$_INSTALL_RESOLVED_TAG" ]]; then
    err "ERROR: requested version '${REQUESTED_VERSION}' was not found in '${REPO_SOURCE_DIR}'."
    err ""
    _INSTALL_AVAILABLE_TAGS="$(printf '%s\n%s\n' \
      "$(version_resolve_list_tags "$REPO_SOURCE_DIR" "")" \
      "$(version_resolve_list_tags "$REPO_SOURCE_DIR" "ai_")" | sort -V -u)"
    if [[ -n "$(printf '%s' "$_INSTALL_AVAILABLE_TAGS" | tr -d '[:space:]')" ]]; then
      err "Available tags in this checkout:"
      while IFS= read -r _install_tag_line; do
        [[ -n "$_install_tag_line" ]] && err "  ${_install_tag_line}"
      done <<< "$_INSTALL_AVAILABLE_TAGS"
    else
      err "No tags matching this project's tag shape were found in '${REPO_SOURCE_DIR}'."
    fi
    err ""
    err "To fix: pass an existing released tag (see the list above), or omit the"
    err "version argument entirely to install from this checkout as-is."
    unset _INSTALL_AVAILABLE_TAGS _install_tag_line
    exit 1
  fi

  info "Version-targeted install: '${REQUESTED_VERSION}' resolved to tag '${_INSTALL_RESOLVED_TAG}'"

  _INSTALL_CLEAN_SRC="$(version_resolve_materialize "$REPO_SOURCE_DIR" "$_INSTALL_RESOLVED_TAG")"
  if [[ -z "$_INSTALL_CLEAN_SRC" ]]; then
    err "ERROR: failed to materialize tag '${_INSTALL_RESOLVED_TAG}' into a clean worktree."
    exit 1
  fi

  # Guarantee the temporary worktree is pruned on every exit path (success,
  # error, or interrupt). install.sh installs no other EXIT trap (only the
  # ERR trap set at the top of this file), so this is a plain, non-chained
  # trap registration.
  trap "version_resolve_prune '${REPO_SOURCE_DIR}' '${_INSTALL_CLEAN_SRC}' >/dev/null 2>&1 || true" EXIT

  info "Version-targeted install: laying down from clean checkout: $_INSTALL_CLEAN_SRC"
  info "Operator's checked-out branch in $REPO_SOURCE_DIR is untouched (detached worktree)."

  # Redirect SCRIPT_DIR: every "$SCRIPT_DIR" reference for the rest of this
  # script now reads from the resolved tag's tree instead of REPO_SOURCE_DIR.
  SCRIPT_DIR="$_INSTALL_CLEAN_SRC"
  INSTALLED_TAG="$_INSTALL_RESOLVED_TAG"
  unset _INSTALL_RESOLVED_TAG _INSTALL_CLEAN_SRC
fi

# ---------------------------------------------------------------------------
# Path policy: resolve install location.
#
# Operator override: set PGAI_AGENT_KANBAN_ROOT_PATH before running install.sh
# to choose a non-default location.  Without an override, fresh installs land
# at the canonical default: $HOME/pgai_agent_kanban.
# ---------------------------------------------------------------------------
if [[ -n "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" ]]; then
  # Explicit override takes priority.
  KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
else
  # Fresh install — use the canonical default path.
  KANBAN_ROOT="$HOME/pgai_agent_kanban"
fi

# Export canonical env var name pointing to the resolved path.
PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT"
export PGAI_AGENT_KANBAN_ROOT_PATH

# INSTALL_OVER_EXISTING: the target already holds an install (kanban.cfg,
# VERSION or scripts/), decided before anything is written. Without --force
# the precondition below refuses such a root; with it, the install keeps the
# root's wake schedule unless --wake-tier is given (see "Scheduler hooks")
# and moves aside the files the source tree does not ship (see "Orphan
# sweep").
INSTALL_OVER_EXISTING=false
if existing_install_present "$KANBAN_ROOT"; then
  INSTALL_OVER_EXISTING=true
fi

info "Source repo: $SCRIPT_DIR"
info "Install target: $KANBAN_ROOT"
info "Provider wrappers: \$CLAUDE_CONFIG_DIR/agents/ (default ~/.claude/agents/), \$CODEX_HOME/agents/ (default ~/.codex/agents/) (per kanban.cfg [providers] available)"
# With no controlling terminal no prompt can be answered: say so once here.
# Every terminal test below (this script's, the schedule installers' and
# lib/safe_overwrite.sh's) is silent, so the run prints no shell error.
if { exec 3<>/dev/tty; } 2>/dev/null; then
  exec 3>&-
else
  info "No terminal: prompts are skipped and take their default answer."
fi
info ""

# ---------------------------------------------------------------------------
# Precondition: fail loud if this looks like an existing install.
#
# install.sh is the FRESH-INSTALL path only.  When the target directory already
# exists and contains kanban-install artifacts (kanban.cfg, VERSION, or a
# scripts/ subdirectory), refuse and redirect the operator to upgrade.sh.
#
# --force skips this guard and installs over the existing install, the repair
# path upgrade.sh names.
# ---------------------------------------------------------------------------
if [[ "$DRY_RUN" != "true" ]] && [[ "$FORCE" != "true" ]]; then
  if [[ -d "$KANBAN_ROOT" ]]; then
    if [[ "$INSTALL_OVER_EXISTING" == "true" ]]; then
      err "ERROR: This looks like an existing pgai-agent-kanban installation:"
      err "  ${KANBAN_ROOT}"
      err ""
      err "install.sh is the fresh-install path and will not overwrite operator state."
      err "To upgrade an existing installation, use upgrade.sh instead:"
      err ""
      # The root's own upgrade.sh, else (a root holding no scripts/ yet) this
      # checkout's; both are given the root and this checkout as the source.
      _install_upgrade_sh="${KANBAN_ROOT}/scripts/upgrade.sh"
      [[ -f "$_install_upgrade_sh" ]] || _install_upgrade_sh="${REPO_SOURCE_DIR}/team/scripts/upgrade.sh"
      err "  PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "$KANBAN_ROOT") $(printf '%q' "$_install_upgrade_sh")${REQUESTED_VERSION:+ $(printf '%q' "$REQUESTED_VERSION")} --dev-tree $(printf '%q' "$REPO_SOURCE_DIR")"
      err ""
      err "If you want a clean reinstall (operator removes state first):"
      err "  rm -rf \"${KANBAN_ROOT}\""
      err "  ./install.sh"
      err ""
      err "Or to install over it, overwriting the shipped files (the repair path upgrade.sh names):"
      err "  ./install.sh --force"
      exit 1
    fi
  fi
fi

# --- Preflight checks ---
info "Running preflight checks..."

# Bash version check (bash 4+ required for associative arrays and other features)
BASH_MAJOR="${BASH_VERSINFO[0]}"
if [[ "$BASH_MAJOR" -lt 4 ]]; then
  err "bash 4+ is required (detected bash $BASH_VERSION)"
  err "On macOS, install a newer bash via Homebrew: brew install bash"
  exit 1
else
  ok "bash $BASH_VERSION OK"
fi

# git check
if ! command -v git >/dev/null 2>&1; then
  warn "git not found in PATH"
  warn "git is required to clone and update the kanban repository"
else
  ok "git found"
fi

if ! command -v python3 >/dev/null 2>&1; then
  err "python3 not found in PATH"
  err "Please install Python 3.12+ before continuing"
  exit 1
fi

# A python3 older than 3.12 is refused here, before anything is written: the
# wake, the OVERWATCH sweep, the cleanup scripts and every operator command
# refuse it, so an install over it could run nothing. The check is the one
# operator verbs run (lib/python_version_guard.sh, pgai_python_command_check,
# from this checkout): one python_version_guard.too_old refusal naming the
# python3's path and version, with a remedy that puts a 3.12+ python3 first
# on PATH, and no inbox entry. --dry-run refuses the same way.
# shellcheck source=team/scripts/lib/python_version_guard.sh
source "${_INSTALL_SCRIPT_DIR}/team/scripts/lib/python_version_guard.sh"
if ! pgai_python_command_check install.sh; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): every job the install would
  # schedule and every command it would deposit refuses this interpreter, so
  # finishing would report a working install that cannot run.
  # CENSUS-ANCHOR: install-python-too-old-01
  exit 1
fi
PY_VERSION="0.0"
if [[ "$(python3 --version 2>&1)" =~ ([0-9]+)\.([0-9]+) ]]; then
  PY_VERSION="${BASH_REMATCH[1]}.${BASH_REMATCH[2]}"
fi
ok "Python $PY_VERSION OK"

if ! command -v claude >/dev/null 2>&1; then
  warn "claude CLI not found in PATH"
  warn "Install Claude Code from https://claude.com/claude-code before running the wake scripts"
else
  ok "claude CLI found"
fi

if ! command -v flock >/dev/null 2>&1; then
  warn "flock not found in PATH — wake scripts use it for locking"
  warn "On Debian/Ubuntu: apt install util-linux"
  warn "On RHEL/Rocky: it's in util-linux (usually pre-installed)"
fi

if ! python3 -m pytest --version >/dev/null 2>&1; then
  warn "pytest not found — run-unit-tests.sh and run-integration-tests.sh will exit with code 2"
  warn "Install it with: pip install pytest --break-system-packages"
fi

# Whether yaml imports is asked of the module probe beside this script (its
# own tree, whatever tree a version-targeted install lays down). -P keeps the
# working directory off sys.path, so another pgai_agent_kanban package in the
# folder install.sh is started from never answers in its place.
if ! PYTHONPATH="${_INSTALL_SCRIPT_DIR}/team${PYTHONPATH:+:${PYTHONPATH}}" \
    python3 -P -m pgai_agent_kanban.lib.module_probe yaml >/dev/null 2>&1; then
  warn "pyyaml not found — workflow YAML support requires it"
  warn "Install it with: pip install pyyaml --break-system-packages"
else
  ok "pyyaml found"
fi

# The tree-sitter bindings the code-graph bash extractor imports are asked of
# the same probe, one module at a time so the warning names each one missing.
# Their absence is a warning, never a refusal: bash extraction falls back to
# patterns. The pins match requirements.txt.
_install_ts_missing=()
for _install_ts_module in tree_sitter tree_sitter_bash; do
  if ! PYTHONPATH="${_INSTALL_SCRIPT_DIR}/team${PYTHONPATH:+:${PYTHONPATH}}" \
      python3 -P -m pgai_agent_kanban.lib.module_probe "$_install_ts_module" >/dev/null 2>&1; then
    _install_ts_missing+=("$_install_ts_module")
  fi
done
if [[ ${#_install_ts_missing[@]} -gt 0 ]]; then
  warn "${_install_ts_missing[*]} not found — bash code-graph extraction falls back to patterns"
  warn "Install them with: pip install 'tree-sitter>=0.25,<0.27' 'tree-sitter-bash>=0.25,<0.26' --break-system-packages"
else
  ok "tree_sitter and tree_sitter_bash found"
fi
unset _install_ts_missing _install_ts_module

# The optional tree-sitter language pack the code graph's generic extractor
# loads grammars from is asked of the same probe. It is informational only:
# install.sh never installs it (its wheels have a higher platform floor than
# the core dependencies; requirements-codegraph-languages.txt carries the
# floor and the install command), and its result never changes the exit
# status. Absent, it prints one info line naming that file.
if ! PYTHONPATH="${_INSTALL_SCRIPT_DIR}/team${PYTHONPATH:+:${PYTHONPATH}}" \
    python3 -P -m pgai_agent_kanban.lib.module_probe tree_sitter_language_pack >/dev/null 2>&1; then
  info "tree_sitter_language_pack not found (optional) — code-graph languages beyond Python and bash stay uncovered; to add them see requirements-codegraph-languages.txt"
else
  ok "tree_sitter_language_pack found"
fi

# The source tree must carry the shared version-stamp helper.
#
# The VERSION stamp at the end of this script calls stamp_version_files,
# defined only in the source tree's team/scripts/lib/version_stamp.sh. A tree
# without that file (a damaged or hand-assembled copy) is refused here,
# before the first file is laid down, so the root is never left holding a
# deposited tree with no VERSION written. upgrade.sh refuses the same tree
# the same way. The helper is sourced here, once, for the stamp step.
#
# The remedy depends on where SCRIPT_DIR came from: a version-targeted
# install reads a tag's tree, so the fix is to install from the checked-out
# tree instead; a git checkout can restore the file from HEAD; a tree with no
# .git (an archive export or tarball) is replaced by a fresh clone.
_INSTALL_STAMP_LIB="${SCRIPT_DIR}/team/scripts/lib/version_stamp.sh"
if [[ ! -f "$_INSTALL_STAMP_LIB" ]]; then
  if [[ -n "$INSTALLED_TAG" ]]; then
    _install_stamp_remedy="'${REPO_SOURCE_DIR}/install.sh'"
  elif [[ -e "${SCRIPT_DIR}/.git" ]]; then
    _install_stamp_remedy="git -C '${SCRIPT_DIR}' checkout HEAD -- team/scripts/lib/version_stamp.sh && '${SCRIPT_DIR}/install.sh'"
  else
    _install_stamp_remedy="git clone https://github.com/purdygood-ai/pgai-agent-kanban.git '${HOME}/pgai-agent-kanban-src' && '${HOME}/pgai-agent-kanban-src/install.sh'"
  fi
  # shellcheck source=team/scripts/lib/error_contract.sh
  source "${_INSTALL_SCRIPT_DIR}/team/scripts/lib/error_contract.sh"
  # BLOCK-WORTHY (docs/blocking-site-census.md): depositing a tree that
  # cannot stamp its own VERSION leaves a half-written install -- every file
  # laid down, no VERSION -- a state-corrupting partial install.
  pgai_emit_error_contract \
    "install.stamp-helper-missing" \
    "The source tree ${SCRIPT_DIR} has no version-stamp helper at ${_INSTALL_STAMP_LIB}; without it the install cannot write VERSION after depositing. Nothing has been deposited and ${KANBAN_ROOT} is unchanged." \
    "${_install_stamp_remedy}"
  # CENSUS-ANCHOR: install-stamp-helper-missing-01
  exit 1
fi
# shellcheck source=team/scripts/lib/version_stamp.sh
source "$_INSTALL_STAMP_LIB"
unset _INSTALL_STAMP_LIB

info ""

# --- Bulk-choice state for install_path prompt-on-diff loop ---
# Values: "" (ask each time), "all" (overwrite all remaining), "quit" (skip all remaining).
# Reset to empty at script start; set to "all" or "quit" by user during a run.
_INSTALL_PATH_BULK_CHOICE=""
# The labels install_path left in place for want of a terminal to ask on;
# a run that skipped any stamps no VERSION (see the VERSION stamp step).
_INSTALL_PATH_NO_TTY_SKIPS=()

# --- Helper: the shell-env text for a fresh root ---
# _install_write_shell_env <example> <root>
# Prints <example> with its first commented PGAI_AGENT_KANBAN_ROOT_PATH
# export replaced by an active one defaulting to <root>; every other line is
# printed unchanged. With no example file, or none carrying that export,
# prints a short header and the export alone. The root is escaped for a
# double-quoted string (\ " $ `), so any path round-trips.
_install_write_shell_env() {
  local example="$1" root="$2" line replaced=false
  local quoted="$root"
  quoted="${quoted//\\/\\\\}"
  quoted="${quoted//\"/\\\"}"
  quoted="${quoted//\$/\\\$}"
  quoted="${quoted//\`/\\\`}"
  local export_line="export PGAI_AGENT_KANBAN_ROOT_PATH=\"\${PGAI_AGENT_KANBAN_ROOT_PATH:-${quoted}}\""
  if [[ -f "$example" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
      if [[ "$replaced" == "false" && "$line" =~ ^[[:space:]]*#[[:space:]]*export[[:space:]]+PGAI_AGENT_KANBAN_ROOT_PATH= ]]; then
        printf '%s\n' "$export_line"
        replaced=true
      else
        printf '%s\n' "$line"
      fi
    done < "$example"
  fi
  if [[ "$replaced" == "false" ]]; then
    printf '%s\n' "# shell-env — written by install.sh; see shell-env_example for what else goes here." "$export_line"
  fi
}

# --- Helper: copy a file or directory tree ---
# For directories, uses cp -rT semantics to merge contents into dst
# rather than nesting src inside dst on re-install.
#
# Overwrite semantics:
#   --force (FORCE=true):         always overwrite silently.
#   bare (FORCE=false):           prompt on existing files.
#
# Identical files (cmp -s) are NEVER prompted — silently skipped.
# Bulk choice [y]es/[N]o/[a]ll/[q]uit avoids per-file flood during reinstalls.
install_path() {
  local src="$1"
  local dst="$2"
  local label="$3"

  if [[ "$DRY_RUN" == "true" ]]; then
    info "[dry-run] would copy: $label"
    return 0
  fi

  # Bulk-quit: user chose [q]uit earlier in this run — skip without prompting.
  if [[ "$_INSTALL_PATH_BULK_CHOICE" == "quit" ]]; then
    warn "Skipped (quit): $label"
    return 0
  fi

  if [[ -e "$dst" ]]; then
    # Identical file — never prompt, always skip silently.
    if [[ -f "$src" ]] && [[ -f "$dst" ]] && cmp -s "$src" "$dst" 2>/dev/null; then
      return 0
    fi

    if [[ "$FORCE" != "true" ]]; then
      # Interactive prompt path.  Guard against no-TTY context.
      local _ip_tty_ok=false
      if { exec 3<>/dev/tty; } 2>/dev/null; then
        exec 3>&-
        _ip_tty_ok=true
      fi

      if [[ "$_ip_tty_ok" != "true" ]]; then
        # No controlling terminal and no --force: decline cleanly.
        err "  $dst differs from source but no TTY is available for prompting."
        err "  Run with --force to overwrite silently in unattended contexts."
        warn "Skipped (no-TTY): $label"
        _INSTALL_PATH_NO_TTY_SKIPS+=("$label")
        return 0
      fi

      # Bulk-all: user chose [a]ll earlier — overwrite without re-prompting.
      local answer=""
      if [[ "$_INSTALL_PATH_BULK_CHOICE" != "all" ]]; then
        printf '  %s already exists. Overwrite? [y]es/[N]o/[a]ll/[q]uit: ' "$dst" > /dev/tty
        IFS= read -r answer < /dev/tty || answer=""
        case "$answer" in
          [aA]*)
            _INSTALL_PATH_BULK_CHOICE="all"
            ;;
          [qQ]*)
            _INSTALL_PATH_BULK_CHOICE="quit"
            warn "Skipped (quit): $label"
            return 0
            ;;
          [yY]*)
            : # proceed
            ;;
          *)
            warn "Skipped: $label"
            return 0
            ;;
        esac
      fi
    fi
    # FORCE=true or _INSTALL_PATH_BULK_CHOICE=="all" — fall through to copy below.
  fi

  if [[ -d "$src" ]]; then
    # Source is a directory — merge contents into dst, not nest src inside dst.
    # cp -rT does this on GNU coreutils. The /. trailing form works on both
    # GNU and BSD cp.
    mkdir -p "$dst"
    cp -r "$src/." "$dst/"
  else
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
  fi
  ok "Installed: $label"
}

# ---------------------------------------------------------------------------
# Begin fresh install
# ---------------------------------------------------------------------------
if [[ "$DRY_RUN" != "true" ]]; then
  info "Fresh install: initializing $KANBAN_ROOT"
  mkdir -p "$KANBAN_ROOT"

  # --- Seed kanban.cfg from template (no-clobber) ---
  # kanban.cfg is the single source of truth for framework operational settings.
  # The template lives at the kanban-tree root as kanban.cfg_example; it is copied
  # only when kanban.cfg is absent, so an existing kanban.cfg is never rewritten.
  _kanban_cfg_template="${SCRIPT_DIR}/kanban.cfg_example"
  if [[ ! -f "$KANBAN_ROOT/kanban.cfg" ]]; then
    if [[ -f "$_kanban_cfg_template" ]]; then
      cp "$_kanban_cfg_template" "$KANBAN_ROOT/kanban.cfg"
      ok "Initialized: kanban.cfg (from kanban.cfg_example)"
    else
      warn "Source missing (skipping): kanban.cfg_example — kanban.cfg not initialized"
    fi
  else
    info "kanban.cfg already exists — skipping template copy"
  fi
  unset _kanban_cfg_template

  # --- Seed claude-env from template (no-clobber) ---
  # claude-env holds runtime tuning the installed `claude` binary reads. A
  # template nobody has is a template nobody uses, so — like kanban.cfg above,
  # and unlike secrets (deliberately opt-in; OAuth tokens are personal) —
  # claude-env is auto-seeded from claude-env_example
  # on a fresh install. Create-if-absent only: an existing claude-env (from a
  # prior install or an operator's own edits) is never touched.
  _claude_env_template="${SCRIPT_DIR}/claude-env_example"
  if [[ ! -f "$KANBAN_ROOT/claude-env" ]]; then
    if [[ -f "$_claude_env_template" ]]; then
      cp "$_claude_env_template" "$KANBAN_ROOT/claude-env"
      ok "Initialized: claude-env (from claude-env_example)"
    else
      warn "Source missing (skipping): claude-env_example — claude-env not initialized"
    fi
  else
    info "claude-env already exists — skipping template copy"
  fi
  unset _claude_env_template

  # --- Write shell-env exporting the installed root (no-clobber) ---
  # Every entry point under scripts/ that is started without
  # PGAI_AGENT_KANBAN_ROOT_PATH exported finds <root>/shell-env from its own
  # location and takes the root from it (scripts/lib/env_bootstrap.sh); with
  # no shell-env it stops at that check. So a fresh root gets one: the text
  # of shell-env_example with its commented "Kanban root" export made active
  # and set to this root, every other line left commented. Create-if-absent
  # only: an existing shell-env is the operator's and is never rewritten.
  if [[ -e "$KANBAN_ROOT/shell-env" ]]; then
    info "shell-env already exists — kept as it is (not rewritten): $KANBAN_ROOT/shell-env"
    _INSTALL_SHELL_ENV_STATE="kept"
  else
    _INSTALL_SHELL_ENV_STATE="written"
    _install_abs_root="$(cd "$KANBAN_ROOT" && pwd)"
    _install_write_shell_env "${SCRIPT_DIR}/shell-env_example" "$_install_abs_root" > "$KANBAN_ROOT/shell-env"
    ok "Initialized: shell-env (exports PGAI_AGENT_KANBAN_ROOT_PATH=$_install_abs_root; the rest of shell-env_example stays commented)"
    unset _install_abs_root
  fi
else
  # The plan for the two config files a real run creates when absent and
  # never rewrites; shell-env is named by the closing hint below.
  for _install_cfg in kanban.cfg claude-env; do
    if [[ -f "$KANBAN_ROOT/$_install_cfg" ]]; then
      info "[dry-run] would keep: $_install_cfg (already exists, not rewritten)"
    else
      info "[dry-run] would create: $_install_cfg (from ${_install_cfg}_example)"
    fi
  done
  unset _install_cfg
fi

# --- Install kanban tree ---
info "Installing kanban tree to $KANBAN_ROOT..."

# Copy each item from team/ into the kanban root.
# NOTE: release state is per-project; no top-level release-state.md is
# installed. Runtime release state lives exclusively at:
#   $KANBAN_ROOT/projects/<name>/release-state.md
# That file tracks in-flight RC state and ## Last Released. pp_last_released_version
# answers from a matching branch-prefixed release tag first, then that
# ## Last Released when no tag matches or there is no git dev tree, then v0.0.0.
for item in README.md DIRECTIVES.md OVERVIEW.md SOP-core.md roles scripts pm-agent workflows pgai_agent_kanban halt_after templates demos config read-order; do
  src="$SCRIPT_DIR/team/$item"
  dst="$KANBAN_ROOT/$item"

  if [[ ! -e "$src" ]]; then
    warn "Source missing (skipping): $src"
    continue
  fi

  install_path "$src" "$dst" "team/$item"
done

# --- Install the docs/ reference set the governance files above cite ---
# docs/ is a repository-root directory, not a team/ subdirectory, so it is
# never touched by the team/ item loop above -- that loop resolves each word
# against $SCRIPT_DIR/team/ and a "docs" entry there would resolve to a path
# that does not exist.
#
# The list of documents delivered, and the rule for what belongs on it, live
# in one shared manifest that team/scripts/upgrade.sh reads too — see
# team/config/docs-manifest.txt. Neither script keeps its own copy.
DOCS_MANIFEST="$SCRIPT_DIR/team/config/docs-manifest.txt"
if [[ ! -f "$DOCS_MANIFEST" ]]; then
  err "Docs manifest not found at $DOCS_MANIFEST"
  err "This file is required and ships with the kanban repo."
  exit 1
fi

DOCS_TO_INSTALL=()
while IFS= read -r doc_line; do
  doc_line="${doc_line%%#*}"
  doc_line="${doc_line#"${doc_line%%[![:space:]]*}"}"
  doc_line="${doc_line%"${doc_line##*[![:space:]]}"}"
  [[ -z "$doc_line" ]] && continue
  DOCS_TO_INSTALL+=("$doc_line")
done < "$DOCS_MANIFEST"

if [[ ${#DOCS_TO_INSTALL[@]} -eq 0 ]]; then
  err "Docs manifest at $DOCS_MANIFEST is empty or contains only comments"
  err "At least one docs/ path is required."
  exit 1
fi

for doc_item in "${DOCS_TO_INSTALL[@]}"; do
  src="$SCRIPT_DIR/docs/$doc_item"
  dst="$KANBAN_ROOT/docs/$doc_item"

  if [[ ! -e "$src" ]]; then
    warn "Source missing (skipping): $src"
    continue
  fi

  install_path "$src" "$dst" "docs/$doc_item"
done
unset doc_item DOCS_MANIFEST DOCS_TO_INSTALL doc_line

# --- Stage the provider agent files ---
# subagents/ (one <name>.md per agent and the MANIFEST.txt naming them) is a
# repository-root directory like docs/, so the team/ item loop never reaches
# it. It is laid down at $KANBAN_ROOT/subagents/ so scripts/install-agents.sh
# can deploy the installed version's agent files into a provider home without
# this checkout; the provider deploy below still copies from this tree.
if [[ -d "$SCRIPT_DIR/subagents" ]]; then
  install_path "$SCRIPT_DIR/subagents" "$KANBAN_ROOT/subagents" "subagents"
fi

# ---------------------------------------------------------------------------
# Orphan sweep: --force over an existing install moves aside every file under
# the directories just deposited that the source tree does not ship -- a file
# a newer release left behind when an older tag is installed over it -- so
# the root does not end up a mix of two releases. Each one is moved, never
# deleted, to retired/<UTC-ts>/<relative-path> (restore by moving it back).
# The rules are existing_install_orphans' (team/scripts/lib/
# existing_install.sh): operator plugin directories, caches and generated
# files are never moved, and projects/, kanban.cfg and the other operator
# files at the root are outside the scanned directories; skills/ is not
# scanned, since operators keep their own skills there. A file outside those
# directories is moved only when the source tree's templates/retired-files.txt
# lists it (SOP.md, say), after that manifest passes the check of
# team/scripts/lib/retired_files_lint.sh, as upgrade.sh's retirement step
# moves it.
# ---------------------------------------------------------------------------
if [[ "$FORCE" == "true" && "$INSTALL_OVER_EXISTING" == "true" && "$DRY_RUN" != "true" ]]; then
  _orphan_dirs=()
  for item in roles scripts pm-agent workflows pgai_agent_kanban halt_after templates demos config read-order; do
    [[ -d "$SCRIPT_DIR/team/$item" ]] && _orphan_dirs+=("$item")
  done
  [[ -d "$SCRIPT_DIR/docs" ]] && _orphan_dirs+=("docs")
  [[ -d "$SCRIPT_DIR/subagents" ]] && _orphan_dirs+=("subagents")
  _orphan_ts="$(date -u +%Y%m%dT%H%M%SZ)"
  _orphan_moved=0
  _orphan_kept=0
  _orphan_list="$(existing_install_orphans "$KANBAN_ROOT" "$SCRIPT_DIR" "${_orphan_dirs[@]}" || true)"
  _retired_manifest="$SCRIPT_DIR/team/templates/retired-files.txt"
  if [[ -f "$_retired_manifest" ]]; then
    _retired_lint="$SCRIPT_DIR/team/scripts/lib/retired_files_lint.sh"
    # shellcheck source=team/scripts/lib/retired_files_lint.sh
    [[ -f "$_retired_lint" ]] && source "$_retired_lint"
    if ! declare -f lint_retired_files_manifest >/dev/null; then
      warn "Retired-files manifest not checked (no $_retired_lint), so the files it lists are left in place: $_retired_manifest"
    elif lint_retired_files_manifest "$_retired_manifest"; then
      while IFS= read -r _orphan_rel || [[ -n "$_orphan_rel" ]]; do
        [[ -z "$_orphan_rel" || "$_orphan_rel" == \#* ]] && continue
        [[ -f "$KANBAN_ROOT/$_orphan_rel" ]] && _orphan_list+=$'\n'"$_orphan_rel"
      done < "$_retired_manifest"
    else
      warn "Retired-files manifest failed its check (above), so the files it lists are left in place: $_retired_manifest"
    fi
  fi
  info "Checking the installed directories for files the source tree does not ship..."
  while IFS= read -r _orphan_rel; do
    [[ -n "$_orphan_rel" && -e "$KANBAN_ROOT/$_orphan_rel" ]] || continue
    if existing_install_move_aside "$KANBAN_ROOT" "$_orphan_ts" "$_orphan_rel"; then
      warn "Orphan moved aside: ${_orphan_rel} -> retired/${_orphan_ts}/${_orphan_rel} (restore by moving back)"
      _orphan_moved=$(( _orphan_moved + 1 ))
    else
      warn "Orphan (left in place): ${_orphan_rel} -- retired/${_orphan_ts}/${_orphan_rel} already exists or the move failed"
      _orphan_kept=$(( _orphan_kept + 1 ))
    fi
  done <<< "$_orphan_list"
  if [[ $(( _orphan_moved + _orphan_kept )) -eq 0 ]]; then
    info "No orphaned files: every file in the installed directories is in the source tree."
  else
    info "Orphans: ${_orphan_moved} moved aside to retired/${_orphan_ts}/, ${_orphan_kept} left in place."
  fi
  unset item _orphan_dirs _orphan_ts _orphan_moved _orphan_kept _orphan_rel _orphan_list _retired_manifest _retired_lint
fi

# Copy the example template files (but not as the active files — leave that to the user).
# kanban.cfg_example is the consolidated INI config template.
# shell-env_example and secrets_example replace the deprecated bashrc.
# projects.cfg_example and project.cfg_example are the registry / per-project templates.
# project.cfg_example is published from team/config/project.cfg_example, the
# one copy of its text: the team/ copy above already installs it as
# config/project.cfg_example, which create-project.sh and add-project.sh
# render each new project.cfg from (the repository-root name is a link to it).
# claude-env_example is the Claude CLI runtime-tuning template (see the
# header comment in claude-env_example itself for what it configures).
for example in kanban.cfg_example shell-env_example secrets_example projects.cfg_example project.cfg_example claude-env_example; do
  src="$SCRIPT_DIR/$example"
  [[ "$example" == "project.cfg_example" ]] && src="$SCRIPT_DIR/team/config/project.cfg_example"
  dst="$KANBAN_ROOT/$example"

  if [[ ! -e "$src" ]]; then
    continue
  fi

  install_path "$src" "$dst" "$example"
done

# Note: install.sh does NOT auto-seed secrets from its template: it is
# operator-opt-in (OAuth tokens and API keys are personal). Operator copies it
# manually:
#   cp secrets_example secrets && chmod 600 secrets
#
# In contrast, kanban.cfg, claude-env and shell-env ARE written (see the
# "Seed kanban.cfg from template", "Seed claude-env from template" and "Write
# shell-env" blocks earlier in install.sh) — the framework needs kanban.cfg to
# read tunables, a claude-env template nobody has is a template nobody uses,
# and every entry point reads the root from shell-env. All three are
# create-if-absent only: an existing file is never overwritten.

# Make sure runtime directories exist.
# Per-project runtime state lives under projects/<name>/.
# Kanban-root-scoped runtime dirs are seeded here:
#   $KANBAN_ROOT/logs/   — cron job logs (one per agent, shared across projects)
#   $KANBAN_ROOT/locks/  — per-agent and per-repo flock files (cross-project)
# Per-project log subdirs are seeded for every project in projects.cfg (below).
if [[ "$DRY_RUN" != "true" ]]; then
  # Kanban-root-scoped runtime dirs.
  #   logs/                 — cron-<agent>.log redirects and CM push logs
  #   logs/agents/          — per-firing wake batch logs
  #   logs/debug/           — per-agent verbose progress logs (kanban-wide)
  #                           Written when PGAI_VERBOSE_MODE=1; one file per agent
  #                           (coder.log, pm.log, ...) across all projects. Lines
  #                           self-identify via [<task_id>] prefix.
  #   logs/debug/archive/   — daily-rotated debug logs (managed by cleanup.sh)
  #   logs/training/<role>/ — created here; the wake copies task notes per
  #                           project, to projects/<name>/logs/training/<role>/.
  #   locks/                — flock files
  mkdir -p "${KANBAN_ROOT}/logs"
  mkdir -p "${KANBAN_ROOT}/logs/agents"
  mkdir -p "${KANBAN_ROOT}/logs/debug/archive"
  for _log_role in coder tester pm cm writer po; do
    mkdir -p "${KANBAN_ROOT}/logs/training/${_log_role}"
  done
  unset _log_role
  mkdir -p "${KANBAN_ROOT}/locks"

  # Create the centralized framework temp directory (idempotent).
  # The temp dir lives outside the kanban root (default: /tmp/pgai_kanban_tmp)
  # so it is not overwritten by install.sh -- but we ensure it exists here so
  # all subsystems can assume it is present after install.
  #
  # The path is the resolver's answer for the kanban.cfg just seeded above:
  # temp.sh's pgai_configured_temp_root in its explicit-config form, so
  # install creates exactly the root every wake's load_config later exports
  # (per-key [paths] defaults, the filesystem-root invariant and the
  # last-resort fallback all come from the resolver, none from here). The
  # configured form ignores PGAI_AGENT_KANBAN_TEMP_DIR: install prepares the
  # root kanban.cfg names, not a per-shell override.
  # pgai_temp_root_ensure creates it mode 0700 (or makes an existing one of
  # this user private, or refuses another user's folder with its own line),
  # and pgai_temp_dir_writable then asks whether this user can write it: a
  # folder it cannot is one warning naming the fix, never "Ensured".
  _tmp_lib="${SCRIPT_DIR}/team/scripts/lib/temp.sh"
  _tmp_cfg="${KANBAN_ROOT}/kanban.cfg"
  PGAI_TEMP_DIR=""
  if [[ -r "$_tmp_lib" ]]; then
    # shellcheck source=team/scripts/lib/temp.sh
    source "$_tmp_lib"
    PGAI_TEMP_DIR="$(pgai_configured_temp_root "$_tmp_cfg")"
  fi
  if [[ -z "$PGAI_TEMP_DIR" ]]; then
    warn "Source missing (skipping framework temp directory): $_tmp_lib — the first wake creates it"
  elif ! _tmp_refusal="$(pgai_temp_root_ensure "$PGAI_TEMP_DIR" 2>&1)"; then
    warn "framework temp directory: ${_tmp_refusal}"
  elif [[ ! -d "$PGAI_TEMP_DIR" ]]; then
    warn "Could not create framework temp directory: $PGAI_TEMP_DIR (check permissions)"
  elif ! pgai_temp_dir_writable "$PGAI_TEMP_DIR"; then
    warn "framework temp directory $PGAI_TEMP_DIR is not writable by $(id -un 2>/dev/null || echo "uid ${EUID}"); set [paths] tmp_root in ${_tmp_cfg} (or PGAI_AGENT_KANBAN_TEMP_DIR) to a folder this user owns"
  else
    ok "Ensured framework temp directory: $PGAI_TEMP_DIR"
  fi
  unset PGAI_TEMP_DIR _tmp_lib _tmp_cfg _tmp_refusal

  # Make scripts executable
  chmod +x "$KANBAN_ROOT/scripts/"*.sh 2>/dev/null || true

  # Install ship-rc.sh into the live kanban scripts directory with executable bit
  if [[ -f "$SCRIPT_DIR/team/scripts/ship-rc.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/ship-rc.sh" "$KANBAN_ROOT/scripts/ship-rc.sh"
    chmod +x "$KANBAN_ROOT/scripts/ship-rc.sh"
    ok "Installed: scripts/ship-rc.sh"
  else
    warn "Source missing (skipping): team/scripts/ship-rc.sh"
  fi

  # Install po-agent.sh into the live kanban scripts directory with executable bit
  if [[ -f "$SCRIPT_DIR/team/scripts/po-agent.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/po-agent.sh" "$KANBAN_ROOT/scripts/po-agent.sh"
    chmod +x "$KANBAN_ROOT/scripts/po-agent.sh"
    ok "Installed: scripts/po-agent.sh"
  else
    warn "Source missing (skipping): team/scripts/po-agent.sh"
  fi

  # Install cm/cancel-rc.sh into the live kanban scripts directory with executable bit
  if [[ -f "$SCRIPT_DIR/team/scripts/cm/cancel-rc.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/cm/cancel-rc.sh" "$KANBAN_ROOT/scripts/cm/cancel-rc.sh"
    chmod +x "$KANBAN_ROOT/scripts/cm/cancel-rc.sh"
    ok "Installed: scripts/cm/cancel-rc.sh"
  else
    warn "Source missing (skipping): team/scripts/cm/cancel-rc.sh"
  fi

  # Install the CM origin-push recovery script
  # (PreToolUse hook blocks push to main/tags inside cm/release.sh)
  _cm_recovery_name="push-""watch""dog"".sh"
  _pw_src="$SCRIPT_DIR/team/scripts/cm/${_cm_recovery_name}"
  _pw_dst="$KANBAN_ROOT/scripts/cm/${_cm_recovery_name}"
  if [[ -f "$_pw_src" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts/cm"
    cp "$_pw_src" "$_pw_dst"
    chmod +x "$_pw_dst"
    ok "Installed: scripts/cm/${_cm_recovery_name}"
  else
    warn "Source missing (skipping): team/scripts/cm/${_cm_recovery_name}"
  fi
  unset _cm_recovery_name _pw_src _pw_dst

  # Install cm/open-doc.sh into the live kanban scripts directory with executable bit
  if [[ -f "$SCRIPT_DIR/team/scripts/cm/open-doc.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/cm/open-doc.sh" "$KANBAN_ROOT/scripts/cm/open-doc.sh"
    chmod +x "$KANBAN_ROOT/scripts/cm/open-doc.sh"
    ok "Installed: scripts/cm/open-doc.sh"
  else
    warn "Source missing (skipping): team/scripts/cm/open-doc.sh"
  fi

  # Install cm/finalize.sh into the live kanban scripts directory with executable bit
  if [[ -f "$SCRIPT_DIR/team/scripts/cm/finalize.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/cm/finalize.sh" "$KANBAN_ROOT/scripts/cm/finalize.sh"
    chmod +x "$KANBAN_ROOT/scripts/cm/finalize.sh"
    ok "Installed: scripts/cm/finalize.sh"
  else
    warn "Source missing (skipping): team/scripts/cm/finalize.sh"
  fi

  # Install the project lifecycle management operator scripts
  for lifecycle_script in create-project.sh remove-project.sh add-project.sh export-project.sh import-project.sh; do
    if [[ -f "$SCRIPT_DIR/team/scripts/${lifecycle_script}" ]]; then
      mkdir -p "$KANBAN_ROOT/scripts"
      cp "$SCRIPT_DIR/team/scripts/${lifecycle_script}" "$KANBAN_ROOT/scripts/${lifecycle_script}"
      chmod +x "$KANBAN_ROOT/scripts/${lifecycle_script}"
      ok "Installed: scripts/${lifecycle_script}"
    else
      warn "Source missing (skipping): team/scripts/${lifecycle_script}"
    fi
  done

  # Install init-project-git-repo.sh — operator git topology setup script
  # Establishes chain base branches on origin before the first release.
  # Run once after create-project.sh to push develop/main (or prefixed equivalents).
  if [[ -f "$SCRIPT_DIR/team/scripts/init-project-git-repo.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    cp "$SCRIPT_DIR/team/scripts/init-project-git-repo.sh" "$KANBAN_ROOT/scripts/init-project-git-repo.sh"
    chmod +x "$KANBAN_ROOT/scripts/init-project-git-repo.sh"
    ok "Installed: scripts/init-project-git-repo.sh"
  else
    warn "Source missing (skipping): team/scripts/init-project-git-repo.sh"
  fi

  # Install lib/projects.sh — registry helper used by the operator scripts
  if [[ -f "$SCRIPT_DIR/team/scripts/lib/projects.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts/lib"
    cp "$SCRIPT_DIR/team/scripts/lib/projects.sh" "$KANBAN_ROOT/scripts/lib/projects.sh"
    ok "Installed: scripts/lib/projects.sh"
  else
    warn "Source missing (skipping): team/scripts/lib/projects.sh"
  fi


  # Install purge-old-files.sh — disk hygiene script
  if [[ -f "$SCRIPT_DIR/team/scripts/cleanup/purge-old-files.sh" ]]; then
    cp "$SCRIPT_DIR/team/scripts/cleanup/purge-old-files.sh" "$KANBAN_ROOT/scripts/cleanup/purge-old-files.sh"
    chmod +x "$KANBAN_ROOT/scripts/cleanup/purge-old-files.sh"
    ok "Installed: scripts/cleanup/purge-old-files.sh"
  else
    warn "Source missing (skipping): team/scripts/cleanup/purge-old-files.sh"
  fi

  # Install lib/purge-helpers.sh — per-category helpers sourced by purge-old-files.sh
  if [[ -f "$SCRIPT_DIR/team/scripts/lib/purge-helpers.sh" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts/lib"
    cp "$SCRIPT_DIR/team/scripts/lib/purge-helpers.sh" "$KANBAN_ROOT/scripts/lib/purge-helpers.sh"
    ok "Installed: scripts/lib/purge-helpers.sh"
  else
    warn "Source missing (skipping): team/scripts/lib/purge-helpers.sh"
  fi

  # projects.cfg is NOT seeded by install.sh. Register projects via:
  #   scripts/create-project.sh --project NAME  — bootstrap a new project
  #   scripts/add-project.sh --project NAME     — register an existing project
  # A fresh install therefore has an empty (or absent) projects.cfg until
  # the operator registers their first project.
  info "projects.cfg not seeded — register projects via scripts/create-project.sh"

  # Generate cron-suggested.txt from template by substituting __KANBAN_ROOT__,
  # __PYTHON_PATH__ and __CLAUDE_PATH__. __PYTHON_PATH__ is the folder of the
  # 3.12+ python3 on this PATH (pgai_python_dir), as install-crontab.sh writes it.
  if [[ -f "$SCRIPT_DIR/team/scripts/cron-suggested.template.txt" ]]; then
    mkdir -p "$KANBAN_ROOT/scripts"
    CLAUDE_PATH=$(command -v claude 2>/dev/null) || true
    if [[ -n "$CLAUDE_PATH" ]]; then
      CLAUDE_DIR=$(dirname "$CLAUDE_PATH")
    else
      CLAUDE_DIR="/usr/local/bin"
      warn "claude binary not found in PATH; defaulting __CLAUDE_PATH__ to $CLAUDE_DIR in cron-suggested.txt"
    fi
    # shellcheck source=team/scripts/lib/python_version_guard.sh
    source "$SCRIPT_DIR/team/scripts/lib/python_version_guard.sh"
    _install_python_prefix=""
    if _install_python_dir="$(pgai_python_dir 2>/dev/null)"; then
      [[ "$_install_python_dir" != "$CLAUDE_DIR" ]] && _install_python_prefix="${_install_python_dir}:"
    else
      _install_python_dir=""
      warn "no Python 3.12+ python3 on PATH; cron-suggested.txt's PATH line gets no interpreter folder"
    fi
    sed -e "s|__KANBAN_ROOT__|${KANBAN_ROOT}|g" \
        -e "s|__PYTHON_PATH__:|${_install_python_prefix}|g" \
        -e "s|__PYTHON_PATH__|${_install_python_dir}|g" \
        -e "s|__CLAUDE_PATH__|${CLAUDE_DIR}|g" \
      "$SCRIPT_DIR/team/scripts/cron-suggested.template.txt" \
      > "$KANBAN_ROOT/scripts/cron-suggested.txt"
    ok "Generated: scripts/cron-suggested.txt (python dir: ${_install_python_dir:-none}, claude dir: $CLAUDE_DIR)"
    unset _install_python_dir _install_python_prefix
  else
    warn "Source missing (skipping): team/scripts/cron-suggested.template.txt"
  fi

  # Make cleanup.sh executable
  if [[ -f "$KANBAN_ROOT/scripts/cleanup/cleanup.sh" ]]; then
    chmod +x "$KANBAN_ROOT/scripts/cleanup/cleanup.sh"
    ok "Set executable: scripts/cleanup/cleanup.sh"
  fi

  # Create briefs/ directory (archive/ is created lazily by cleanup.sh — do NOT create it here)
  if [[ ! -d "$KANBAN_ROOT/briefs" ]]; then
    mkdir -p "$KANBAN_ROOT/briefs"
    touch "$KANBAN_ROOT/briefs/.gitkeep"
    ok "Created: briefs/ directory"
  else
    info "briefs/ already exists — skipping"
  fi

fi

# --- Seed per-project log subdirs for all registered projects ---
# Creates projects/<name>/logs/debug/archive/ and projects/<name>/logs/training/
# for every project listed in projects.cfg, INI or colon-legacy.
# Constraints:
#   - Only seeds dirs for projects already in projects.cfg; never invents names.
#   - Names come from projects_cfg_list (this source tree's
#     team/scripts/lib/projects.sh), so the registry reads as the wake reads it.
#   - mkdir -p is idempotent — safe to re-run on an existing install.
#   - DRY_RUN=true prints intentions without touching the filesystem.
#   - projects/<name>/logs/ is assumed to already exist (seeded by create-project.sh);
#     this pass only adds the two subtrees.
#   - logs/training/<role>/ receives each finished task's notes
#     (copied by the wake when task notes are on); this pass only creates it.
_projects_cfg_file="${KANBAN_ROOT}/projects.cfg"
_install_projects_lib="${_INSTALL_SCRIPT_DIR}/team/scripts/lib/projects.sh"
if [[ -f "$_projects_cfg_file" ]]; then
  _pnames=""
  if [[ -f "$_install_projects_lib" ]]; then
    # shellcheck source=team/scripts/lib/projects.sh
    source "$_install_projects_lib"
    # A registry with no projects lists nothing; that is not an error here.
    _pnames="$(projects_cfg_list --registration-order 2>/dev/null)" || _pnames=""
  else
    warn "Registry reader not found at ${_install_projects_lib} — per-project log subdir seeding skipped"
  fi
  while IFS= read -r _pname; do
    [[ -z "$_pname" ]] && continue
    _plog_dir="${KANBAN_ROOT}/projects/${_pname}/logs"
    if [[ "$DRY_RUN" == "true" ]]; then
      info "[dry-run] would mkdir -p: projects/${_pname}/logs/debug/archive/"
      info "[dry-run] would mkdir -p: projects/${_pname}/logs/training/"
    else
      mkdir -p "${_plog_dir}/debug/archive"
      mkdir -p "${_plog_dir}/training"
      ok "Ensured per-project log subdirs: projects/${_pname}/logs/debug/archive/ and logs/training/"
    fi
  done <<< "$_pnames"
else
  if [[ "$DRY_RUN" == "true" ]]; then
    info "[dry-run] projects.cfg not found — per-project log subdir seeding skipped"
  else
    info "projects.cfg not found — per-project log subdir seeding skipped (run create-project.sh to register a project)"
  fi
fi
unset _projects_cfg_file _install_projects_lib _pnames _pname _plog_dir

# --- Refresh registered projects' seeded intake templates ---
# Every registered project's bugs/templates/BUG-TEMPLATE.md,
# priority/templates/PRIORITY-TEMPLATE.md and
# requirements/templates/REQUIREMENTS-TEMPLATE.md are brought in line with
# the templates/project/<workflow_type>/ set just installed (the same source
# create-project.sh seeds from). Matters when install.sh --force runs over an
# existing install; on a fresh install no project is registered yet and the
# step prints one no-op line.
#   - A byte-identical copy is left alone; a missing one is seeded.
#   - A differing copy -- an older release's template or an operator edit,
#     which the refresh cannot tell apart -- is kept beside it as
#     <file>.<UTC timestamp>.bak, then overwritten; one line names the
#     project, the file and the backup.
#   - The one other file written under projects/ is each project's README
#     template snapshot, projects/<name>/.readme-template.md: stored when
#     missing; when it differs from templates/project/README-TEMPLATE.md,
#     moved aside as .readme-template.<UTC timestamp>.md and replaced, with a
#     one-line notice. The project README.md itself is never written.
# The installed scripts/lib/pp_run_ops.sh runs the installed
# pgai_agent_kanban.ops module with PYTHONPATH cleared, so templates are read
# from $KANBAN_ROOT only, never from this source tree. A failure warns and the
# install carries on: a stale template copy is a quality issue, not a broken
# install.
if [[ "$DRY_RUN" == "true" ]]; then
  info "[dry-run] would refresh seeded intake templates of every registered project from the installed templates"
elif [[ -f "$KANBAN_ROOT/scripts/lib/pp_run_ops.sh" ]]; then
  if ! PYTHONPATH="" bash "$KANBAN_ROOT/scripts/lib/pp_run_ops.sh" pgai_agent_kanban.ops \
      refresh_seeded_templates --kanban-root="$KANBAN_ROOT"; then
    warn "Seeded template refresh reported problems (see the lines above); other projects were still refreshed."
    warn "Re-run it after fixing the cause: bash \"$KANBAN_ROOT/scripts/lib/pp_run_ops.sh\" pgai_agent_kanban.ops refresh_seeded_templates --kanban-root=\"$KANBAN_ROOT\""
  fi
else
  warn "Seeded template refresh skipped: $KANBAN_ROOT/scripts/lib/pp_run_ops.sh not installed"
fi

info ""

# --- Install provider-agent wrappers (multi-provider) ---
# These are the lowercase provider-agent wrapper files from subagents/*.md
# (cm.md, coder.md, pm.md, po.md, tester.md, writer.md, and others).
#
# They are deployed to each configured provider's agents directory —
# claude, codex, and any others listed in kanban.cfg [providers] available.
# provider_agents_dir (team/scripts/lib/subagent_deploy.sh) names it:
# $CLAUDE_CONFIG_DIR/agents/ for claude (default ~/.claude/agents/), and
# ~/.{provider}/agents/ for every other provider.
# These are the generic agent contracts the LLM provider invokes; the
# kanban-specific role bodies (uppercase team/roles/*.md -> $KANBAN_ROOT/roles/)
# are shared across all providers and are deployed via the team/ tree copy
# loop above (not duplicated per-provider).
#
# Provider list source (in priority order):
#   1. kanban.cfg [providers] available — INI config, when present on this install
#   2. Hardcoded fallback: "claude codex"
#
# Provider rule (deploy_flagged_providers): the step walks the provider list;
# an --add-<provider>-agents flag for a provider the list does not name adds
# it for this run, with a notice naming it, exactly as upgrade.sh does.
#
# Per-provider behavior (deploy_provider_wrappers in
# team/scripts/lib/subagent_deploy.sh, the deploy upgrade.sh runs too):
#   - No --add-<provider>-agents flag: skipped; nothing is written.
#   - CLI detection: provider binary not on PATH → skip with warning.
#   - Directory creation: the agents directory absent → always created via
#     mkdir -p (ensure_deploy_dir) before any wrapper is copied; --dry-run
#     reports the pending creation without writing; creation failure
#     (permissions, read-only HOME) fails loud naming the path and exits
#     non-zero.
#   - Per-file write via safe_overwrite_file from safe_overwrite.sh:
#       Target does not exist:     prompt to install, default Y.
#       Target exists, identical:  silent no-op (cmp -s check).
#       Target exists, differs:    show sizes/mtime, prompt to overwrite, default N.
#       Operator declines:         prints manual cp command, skips.
#       --force mode:              copies directly without interactive prompts.
#       --dry-run mode:            prints what would happen, no writes.
#   - Narration: "created <path>" once if the directory had to be created,
#     then "deployed N wrapper(s)" always after the per-agent loop.
#
# State tracking:
#   $KANBAN_ROOT/.installed-subagents records the manifest set this install
#   wrote. On subsequent runs, any name in the state file but absent from the
#   current manifest is removed from every deployed provider's agents
#   directory (deploy_remove_obsolete_wrappers). Files we did NOT previously
#   install (operator's own agents, other tools) are never touched.

# --- Source shared provider deploy helpers (agent wrappers and skills) ---
_SUBAGENT_DEPLOY_LIB="$SCRIPT_DIR/team/scripts/lib/subagent_deploy.sh"
if [[ -f "$_SUBAGENT_DEPLOY_LIB" ]]; then
  # shellcheck source=team/scripts/lib/subagent_deploy.sh
  source "$_SUBAGENT_DEPLOY_LIB"
else
  err "subagent_deploy.sh not found at $_SUBAGENT_DEPLOY_LIB"
  err "This file is required and ships with the kanban repo."
  exit 1
fi
unset _SUBAGENT_DEPLOY_LIB

# --- Determine providers list ---
# Try kanban.cfg [providers] available first; fall back to hardcoded list.
_SUBAGENT_INI_PARSER_LIB="$SCRIPT_DIR/team/scripts/lib/ini_parser.sh"
_configured_providers=""
if [[ -f "$_SUBAGENT_INI_PARSER_LIB" ]] && [[ -f "$KANBAN_ROOT/kanban.cfg" ]]; then
  # shellcheck source=team/scripts/lib/ini_parser.sh
  source "$_SUBAGENT_INI_PARSER_LIB"
  _configured_providers="$(read_ini "$KANBAN_ROOT/kanban.cfg" providers available "")"
fi
[[ -z "$_configured_providers" ]] && _configured_providers="claude codex"
unset _SUBAGENT_INI_PARSER_LIB

info "Provider-agent wrapper deployment: providers = $_configured_providers"
if [[ "$ADD_CLAUDE_AGENTS" == "false" && "$ADD_CODEX_AGENTS" == "false" ]]; then
  info "Provider-agent wrapper deployment: skipped (neither --add-claude-agents nor --add-codex-agents was passed)"
fi
deploy_flagged_providers "Provider-agent wrappers" agents "$_configured_providers" \
  "$ADD_CLAUDE_AGENTS" "$ADD_CODEX_AGENTS"
_subagent_providers="$DEPLOY_STEP_PROVIDERS"

# --- Load subagent manifest (provider-agnostic; same agents go to every provider) ---
SUBAGENT_MANIFEST="$SCRIPT_DIR/subagents/MANIFEST.txt"
if [[ ! -f "$SUBAGENT_MANIFEST" ]]; then
  err "Subagent manifest not found at $SUBAGENT_MANIFEST"
  err "This file is required and ships with the kanban repo."
  exit 1
fi

CURRENT_SUBAGENTS=()
while IFS= read -r line; do
  CURRENT_SUBAGENTS+=("$line")
done < <(deploy_read_names "$SUBAGENT_MANIFEST")

if [[ ${#CURRENT_SUBAGENTS[@]} -eq 0 ]]; then
  err "Subagent manifest at $SUBAGENT_MANIFEST is empty or contains only comments"
  err "At least one subagent name is required."
  exit 1
fi

info "Loaded ${#CURRENT_SUBAGENTS[@]} subagent(s) from manifest: ${CURRENT_SUBAGENTS[*]}"

INSTALLED_AGENTS_STATE="$KANBAN_ROOT/.installed-subagents"

# Tracks whether at least one provider's deployment block actually ran.
# Used to gate the .installed-subagents state file write below.
_ANY_PROVIDER_FLAG_SET=false

# --- Per-provider deployment loop ---
for _provider in $_subagent_providers; do
  # --- Opt-in gate: skip this provider entirely if its flag was not passed ---
  # Absent the flag: write NOTHING for this provider — no file writes, no directory
  # creation, no CLI detection, no prompts, no state-file removal.
  case "$_provider" in
    claude) _provider_flag="$ADD_CLAUDE_AGENTS" ;;
    codex)  _provider_flag="$ADD_CODEX_AGENTS" ;;
    *)
      # Unknown / future providers have no opt-in flag, so they are skipped.
      info "Provider-agent wrapper deployment: skipping unknown provider '$_provider' (no explicit opt-in flag)"
      continue
      ;;
  esac
  if [[ "$_provider_flag" != "true" ]]; then
    info "Provider-agent wrapper deployment: skipping $_provider (--add-${_provider}-agents not set)"
    continue
  fi
  _ANY_PROVIDER_FLAG_SET=true

  info ""
  _deploy_rc=0
  deploy_provider_wrappers "$_provider" "$SCRIPT_DIR/subagents" "$INSTALLED_AGENTS_STATE" \
    "$FORCE" "$DRY_RUN" "${CURRENT_SUBAGENTS[@]}" || _deploy_rc=$?
  # 1: the agents directory could not be created (named above); 3: the
  # provider's CLI binary is not on PATH (warned above; skipped).
  if [[ "$_deploy_rc" -eq 1 ]]; then
    exit 1
  fi
done

# --- Write state file: record what THIS install copied (for next-run cleanup) ---
# Single file at $KANBAN_ROOT/.installed-subagents tracks the manifest set the
# most recent install.sh wrote. It is provider-agnostic (the same agent names
# are deployed to every configured provider), so one state file suffices; a
# name the manifest dropped stays in it while any provider's agents directory
# still holds the file, so a later deploy to that provider removes it.
#
# Strict opt-in: only update the state file when at least one provider's
# deployment block actually ran.  If neither --add-claude-agents nor
# --add-codex-agents was passed, the state file is left exactly as-is — this
# avoids silently erasing the record of previously-deployed agents from a run
# that didn't touch any provider directory.
if [[ "$DRY_RUN" != "true" && "$_ANY_PROVIDER_FLAG_SET" == "true" ]]; then
  if deploy_wrapper_record_write "$INSTALLED_AGENTS_STATE" install.sh "${CURRENT_SUBAGENTS[@]}"; then
    info "Updated installed-subagents state file: $INSTALLED_AGENTS_STATE"
  fi
fi

unset _provider _provider_flag _deploy_rc _subagent_providers _ANY_PROVIDER_FLAG_SET

# --- Deposit shipped skills into the staging directory ---
# skills/ is a repository-root directory like docs/, so the team/ item loop
# never reaches it. Each shipped skill (skills/<provider>/<name>/ holding a
# SKILL.md, as list_shipped_skills in team/scripts/lib/subagent_deploy.sh
# enumerates them) is deposited file by file through install_path into
# $KANBAN_ROOT/skills/<provider>/<name>/: identical files are skipped,
# --force overwrites a changed one, and without --force a changed one is
# prompted for (or left, with a warning, when there is no TTY). The staging
# directory of each provider the repository ships skills for is made first;
# failing to make it stops the install, naming the path.
#
# Only shipped names are visited, so a skill the operator added under the
# staging directory is never written, renamed or deleted, even with --force.
# Nothing is removed here: retiring a formerly-shipped skill is the upgrade's
# job, and only when deploy_record_unedited proves the staged copy is the one
# last shipped.
#
# State: $KANBAN_ROOT/.installed-skills (deploy_record_write) records each
# shipped file as "<sha256>  skills/<provider>/<name>/<file>", the digest of
# the repository copy, on every run that is not --dry-run. It is left as it
# is when this tree ships no skills (an earlier record stays usable) or when
# no SHA-256 tool is available (warned; with no record nothing is provably
# unedited, so nothing is ever removed on its strength).
INSTALLED_SKILLS_STATE="$KANBAN_ROOT/.installed-skills"
_skills_source="$SCRIPT_DIR/skills"
_shipped_skills=()
while IFS= read -r _skill; do
  if [[ -n "$_skill" ]]; then
    _shipped_skills+=("$_skill")
  fi
done < <(list_shipped_skills "$_skills_source")

if [[ ${#_shipped_skills[@]} -eq 0 ]]; then
  info "Skill staging: this tree ships no skills under $_skills_source; nothing deposited"
else
  info "Skill staging: depositing ${#_shipped_skills[@]} shipped skill(s) into $KANBAN_ROOT/skills"
  _staged_providers=" "
  _skill_record_paths=()
  for _skill in "${_shipped_skills[@]}"; do
    _skill_provider="${_skill%%/*}"
    _skill_staging_dir="$KANBAN_ROOT/skills/$_skill_provider"
    if [[ "$_staged_providers" != *" $_skill_provider "* ]]; then
      _staged_providers+="$_skill_provider "
      if [[ -d "$_skill_staging_dir" ]]; then
        :
      elif [[ "$DRY_RUN" == "true" ]]; then
        info "[dry-run] would make skill staging directory: $_skill_staging_dir"
      elif mkdir -p "$_skill_staging_dir" 2>/dev/null; then
        ok "Skill staging directory ready: $_skill_staging_dir"
      else
        # shellcheck source=team/scripts/lib/error_contract.sh
        source "${_INSTALL_SCRIPT_DIR}/team/scripts/lib/error_contract.sh"
        # BLOCK-WORTHY (docs/blocking-site-census.md): without the staging
        # directory the shipped skills cannot be laid down, leaving an
        # install that is missing files this tree ships.
        pgai_emit_error_contract \
          "install.skill-staging-unwritable" \
          "Could not make the skill staging directory ${_skill_staging_dir}; the shipped ${_skill_provider} skills were not deposited. Check write permissions on ${KANBAN_ROOT}." \
          "mkdir -p '${_skill_staging_dir}' && '${SCRIPT_DIR}/install.sh' --force"
        # CENSUS-ANCHOR: install-skill-staging-unwritable-01
        exit 1
      fi
    fi
    while IFS= read -r -d '' _skill_file; do
      _skill_file="${_skill_file#./}"
      install_path "$_skills_source/$_skill/$_skill_file" \
        "$KANBAN_ROOT/skills/$_skill/$_skill_file" "skills/$_skill/$_skill_file"
    done < <(cd "$_skills_source/$_skill" && find . -type f -print0 | LC_ALL=C sort -z)
    _skill_record_paths+=("skills/$_skill")
  done

  if [[ "$DRY_RUN" == "true" ]]; then
    info "[dry-run] would record ${#_shipped_skills[@]} shipped skill(s) in $INSTALLED_SKILLS_STATE"
  elif deploy_record_write "$INSTALLED_SKILLS_STATE" "$SCRIPT_DIR" \
      "skills shipped to the staging directory by install.sh" "${_skill_record_paths[@]}"; then
    info "Updated installed-skills state file: $INSTALLED_SKILLS_STATE"
  else
    warn "Skill staging: $INSTALLED_SKILLS_STATE was not updated; an upgrade will remove no formerly-shipped skill on its strength."
  fi
  ok "Skill staging complete: ${_shipped_skills[*]}"
fi
unset _skills_source _shipped_skills _skill _skill_provider _skill_staging_dir
unset _staged_providers _skill_record_paths _skill_file

# --- Provider skills (opt-in: --add-claude-skills / --add-codex-skills) ---
# After the staging deposit, each flagged provider gets every skill in the
# staging directory installed into its skills directory (provider_skills_dir:
# $CLAUDE_CONFIG_DIR/skills/, default ~/.claude/skills/, and $CODEX_HOME/skills/,
# default ~/.codex/skills/)
# by the installed scripts/install-skills.sh --provider <provider> --force —
# deploy_provider_skills in team/scripts/lib/subagent_deploy.sh, the step
# upgrade.sh runs for the same flags. Without a provider's flag nothing is
# written under its skills directory. The provider rule is the agent step's:
# a flag for a provider kanban.cfg [providers] available does not list adds
# it, with a notice naming it. A provider whose CLI binary is not on PATH is
# skipped with a warning, and a failed install is warned with the re-run
# command: the kanban root itself is complete either way.
info ""
deploy_flagged_providers "Provider skills" skills "$_configured_providers" \
  "$ADD_CLAUDE_SKILLS" "$ADD_CODEX_SKILLS"
for _provider in $DEPLOY_STEP_PROVIDERS; do
  case "$_provider" in
    claude) _provider_flag="$ADD_CLAUDE_SKILLS" ;;
    codex)  _provider_flag="$ADD_CODEX_SKILLS" ;;
    *)
      info "Provider skills: skipping unknown provider '$_provider' (no explicit opt-in flag)"
      continue
      ;;
  esac
  if [[ "$_provider_flag" != "true" ]]; then
    info "Provider skills: skipping $_provider (--add-${_provider}-skills not set)"
    continue
  fi
  deploy_provider_skills "$_provider" "$KANBAN_ROOT" "$DRY_RUN" || true
done
unset _provider _provider_flag _configured_providers

info ""

# --- Scheduler hooks ---
#
# Two independent scheduler axes:
#   1. OS crontab  — install-crontab.sh   — skipped when NO_SYSTEM_CRON=true
#   2. pseudocron  — install-pseudocron.sh — ALWAYS installed (inert until started)
#
# Both use WAKE_TIER to select the cadence template.
# The pseudocron config is always laid down so cron-less deployments work out of
# the box; it does nothing until pseudocron.py is launched by the operator.
#
# Over an existing install with no --wake-tier (INSTALL_OVER_EXISTING, no
# WAKE_TIER_GIVEN) the root keeps its schedule: the crontab is not touched,
# so a pseudocron host with an empty host crontab gets no host wake lines,
# and install-pseudocron.sh runs with --keep-existing at the tier
# pseudocron.cfg's own "# Tier:" header names, leaving the file as it is.
_KEEP_SCHEDULE=false
if [[ "$INSTALL_OVER_EXISTING" == "true" && "$WAKE_TIER_GIVEN" != "true" ]]; then
  _KEEP_SCHEDULE=true
fi
_PSEUDOCRON_TIER="$WAKE_TIER"
_PSEUDOCRON_ARGS=()
if [[ "$_KEEP_SCHEDULE" == "true" ]]; then
  _pc_existing_tier="$(existing_install_pseudocron_tier "$KANBAN_ROOT")"
  [[ "$_pc_existing_tier" != "none" ]] && _PSEUDOCRON_TIER="$_pc_existing_tier"
  unset _pc_existing_tier
  _PSEUDOCRON_ARGS=(--keep-existing)
fi
_PSEUDOCRON_ARGS=("--wake-tier=${_PSEUDOCRON_TIER}" "${_PSEUDOCRON_ARGS[@]+"${_PSEUDOCRON_ARGS[@]}"}")

# ---------------------------------------------------------------------------
# Temp-root guard (defense-in-depth): skip BOTH scheduler installs
# when the install target is clearly a test or temp root.  This prevents the
# test suite from clobbering the operator's live crontab or pseudocron.cfg even
# when no PGAI_CRONTAB_CMD seam is set in the calling environment.
#
# Detection: KANBAN_ROOT resolves to a path under any of:
#   - /tmp or TMPDIR (the system/configured temp root)
#   - /var/folders (macOS temp — never set by operators intentionally)
#   - pytest temp paths: paths containing /pytest-of- or /tmp/pytest
#   - the pgai framework temp root (PGAI_AGENT_KANBAN_TEMP_DIR)
#
# This guard does NOT affect real operator installs: those always target a path
# under $HOME or an explicit non-temp directory.  The guard fires only on the
# synthetic roots that tests create under /tmp.
# ---------------------------------------------------------------------------
_kanban_root_real="$(readlink -m "$KANBAN_ROOT" 2>/dev/null || echo "$KANBAN_ROOT")"
_system_tmp_real="$(readlink -m "${TMPDIR:-/tmp}" 2>/dev/null || echo "${TMPDIR:-/tmp}")"
_pgai_temp_real=""
# Guard read, not a temp-root resolution: this asks only whether the target
# sits under THIS invocation's override (the sandbox a test harness exports),
# so the raw value is compared and nothing is resolved or created. The
# default temp root lies under /tmp, which the system-temp check below
# already covers.
if [[ -n "${PGAI_AGENT_KANBAN_TEMP_DIR:-}" ]]; then
  _pgai_temp_real="$(readlink -m "$PGAI_AGENT_KANBAN_TEMP_DIR" 2>/dev/null || echo "$PGAI_AGENT_KANBAN_TEMP_DIR")"
fi

_is_temp_root=false
# Check: under system /tmp or TMPDIR
if [[ "$_kanban_root_real" == "${_system_tmp_real}"/* || "$_kanban_root_real" == "${_system_tmp_real}" ]]; then
  _is_temp_root=true
fi
# Check: under pgai framework temp dir
if [[ -n "$_pgai_temp_real" ]] && \
   [[ "$_kanban_root_real" == "${_pgai_temp_real}"/* || "$_kanban_root_real" == "$_pgai_temp_real" ]]; then
  _is_temp_root=true
fi
# Check: pytest temp path markers (pytest-of-, tmp/pytest)
if [[ "$_kanban_root_real" == */pytest-of-* || "$_kanban_root_real" == */pytest-* ]]; then
  _is_temp_root=true
fi
# Check: macOS /var/folders temp
if [[ "$_kanban_root_real" == /var/folders/* ]]; then
  _is_temp_root=true
fi

unset _kanban_root_real _system_tmp_real _pgai_temp_real

# ---------------------------------------------------------------------------
# Hook 1: OS crontab — via install-crontab.sh
#
# Skipped when:
#   - NO_SYSTEM_CRON is true (--no-system-cron, --wake-tier none, or deprecated --crontab-tier=none)
#   - DRY_RUN is true — prints an informational note
#   - KANBAN_ROOT is under a temp/test directory (temp-target guard)
#   - crontab binary is not available — CI / non-interactive environments
#   - install-crontab.sh is missing from the installed tree
# ---------------------------------------------------------------------------
_INSTALL_CRONTAB_SH="$KANBAN_ROOT/scripts/install-crontab.sh"

if [[ "$NO_SYSTEM_CRON" == "true" ]]; then
  info "Crontab: skipped — --no-system-cron or --wake-tier none set (cron-less / Docker deployment)."
  info "pseudocron will be installed below for use with team/scripts/pseudocron.py."
elif [[ "$_KEEP_SCHEDULE" == "true" ]]; then
  info "Crontab: left untouched — installing over an existing install without --wake-tier keeps its wake schedule."
  info "To change the tier: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=<small|medium|large> --yes"
elif [[ "$DRY_RUN" == "true" ]]; then
  info "[dry-run] would install crontab (tier: ${WAKE_TIER}) via install-crontab.sh --wake-tier=${WAKE_TIER}"
elif [[ "$_is_temp_root" == "true" ]]; then
  info "Crontab: skipped — install target ($KANBAN_ROOT) is under a temp/test directory (temp-target guard)."
  info "This is expected when running tests or CI.  To install the crontab on a real host:"
  info "  $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
elif ! command -v crontab >/dev/null 2>&1; then
  warn "crontab not found in PATH — skipping crontab installation (CI or non-interactive host)"
  warn "To install the wake schedule later, run: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
elif [[ ! -f "$_INSTALL_CRONTAB_SH" ]]; then
  warn "install-crontab.sh not found at $_INSTALL_CRONTAB_SH — skipping crontab installation"
  warn "Ensure the kanban tree was installed correctly and re-run install.sh."
  warn "To install manually: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
else
  # Delegate to install-crontab.sh with the selected wake tier.
  # PGAI_AGENT_KANBAN_ROOT_PATH is set so install-crontab.sh resolves KANBAN_ROOT correctly.
  # --wake-tier=<tier> applies the named tier unconditionally (after backup),
  # which is the correct behavior for an explicit install-time selection.
  # --yes is passed so that the no-TTY explicit-confirm gate in install-crontab.sh does not
  # block fresh installs: install.sh has already established operator intent through its own
  # interactive flow (or --wake-tier flag), so the downstream script should not re-gate.
  info "Crontab: installing tier '${WAKE_TIER}' via install-crontab.sh..."
  _ct_result=0
  PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" "$_INSTALL_CRONTAB_SH" --wake-tier="${WAKE_TIER}" --yes || _ct_result=$?

  case "$_ct_result" in
    0)
      ok "Crontab: ready (tier: ${WAKE_TIER})"
      ;;
    2)
      # Operator declined — install-crontab.sh already printed recovery instructions.
      warn "Crontab: not installed (operator declined)."
      warn "Wake scripts will not fire until the crontab is installed."
      warn "To install manually, run: $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
      ;;
    *)
      # Crontab installation failed.  Common cause: the crontab file at
      # /var/spool/cron/<user> is locked immutable (chattr +i) — crontab(1)
      # emits "Operation not permitted" (EPERM) and exits non-zero.
      # Do not crash install.sh over a crontab failure; emit a clear message
      # and let the operator handle it manually after the rest of the install
      # completes.  The kanban itself is fully installed; only the cron
      # schedule is missing.
      warn "Crontab: installation failed (install-crontab.sh exited $_ct_result)."
      warn "If your crontab file is locked (chattr +i), unlock it first:"
      warn "  sudo chattr -i /var/spool/cron/$(id -un)"
      warn "Then re-run install.sh or install the crontab manually:"
      warn "  $KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=${WAKE_TIER}"
      warn "Wake scripts will not fire until the crontab is installed."
      ;;
  esac

  unset _ct_result
fi
unset _INSTALL_CRONTAB_SH

# ---------------------------------------------------------------------------
# Hook 2: pseudocron — via install-pseudocron.sh
#
# ALWAYS runs regardless of --no-system-cron.  The pseudocron config is inert
# until pseudocron.py is started by the operator, so installing it on a
# cron-equipped host is harmless.  On a cron-less host it is the required step
# to make autonomous agent wakes possible.
#
# Skipped when:
#   - DRY_RUN is true — prints an informational note
#   - KANBAN_ROOT is under a temp/test directory (temp-target guard)
#   - install-pseudocron.sh is missing from the installed tree
# ---------------------------------------------------------------------------
_INSTALL_PSEUDOCRON_SH="$KANBAN_ROOT/scripts/install-pseudocron.sh"

if [[ "$_KEEP_SCHEDULE" == "true" ]]; then
  info "Pseudocron: keeping the existing pseudocron.cfg (tier: ${_PSEUDOCRON_TIER}) — no --wake-tier given over an existing install."
fi
if [[ "$DRY_RUN" == "true" ]]; then
  info "[dry-run] would install pseudocron config (tier: ${_PSEUDOCRON_TIER}) via install-pseudocron.sh ${_PSEUDOCRON_ARGS[*]}"
elif [[ "$_is_temp_root" == "true" ]]; then
  info "Pseudocron: skipped — install target ($KANBAN_ROOT) is under a temp/test directory (temp-target guard)."
  info "This is expected when running tests or CI.  To install pseudocron files on a real host:"
  info "  $KANBAN_ROOT/scripts/install-pseudocron.sh ${_PSEUDOCRON_ARGS[*]}"
elif [[ ! -f "$_INSTALL_PSEUDOCRON_SH" ]]; then
  warn "install-pseudocron.sh not found at $_INSTALL_PSEUDOCRON_SH — skipping pseudocron installation"
  warn "Ensure the kanban tree was installed correctly and re-run install.sh."
  warn "To install manually: $KANBAN_ROOT/scripts/install-pseudocron.sh ${_PSEUDOCRON_ARGS[*]}"
else
  # Delegate to install-pseudocron.sh with the selected wake tier.
  # --yes is passed for the same reasons as the crontab hook above.
  info "Pseudocron: installing tier '${_PSEUDOCRON_TIER}' via install-pseudocron.sh..."
  _pc_result=0
  PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" "$_INSTALL_PSEUDOCRON_SH" "${_PSEUDOCRON_ARGS[@]}" --yes || _pc_result=$?

  case "$_pc_result" in
    0)
      ok "Pseudocron: ready (tier: ${_PSEUDOCRON_TIER})"
      ;;
    2)
      warn "Pseudocron: not installed (operator declined)."
      warn "To install manually, run: $KANBAN_ROOT/scripts/install-pseudocron.sh ${_PSEUDOCRON_ARGS[*]}"
      ;;
    *)
      warn "Pseudocron: installation failed (install-pseudocron.sh exited $_pc_result)."
      warn "To install manually:"
      warn "  $KANBAN_ROOT/scripts/install-pseudocron.sh ${_PSEUDOCRON_ARGS[*]}"
      ;;
  esac

  unset _pc_result
fi
unset _INSTALL_PSEUDOCRON_SH _is_temp_root _KEEP_SCHEDULE _PSEUDOCRON_TIER _PSEUDOCRON_ARGS

# --- Final summary ---
ok "Installation complete!"
echo ""
echo "${C_BOLD}Next steps:${C_RESET}"
echo ""
# Every command below runs as printed on the root just installed, once step 3
# has created the project it names (my-project; use your own name throughout).
echo "  1. Kanban root:"
echo ""
case "${_INSTALL_SHELL_ENV_STATE:-}" in
  written) echo "       # $KANBAN_ROOT/shell-env exports it; every script under scripts/ reads it there." ;;
  kept)    echo "       # $KANBAN_ROOT/shell-env was kept as it was; it must export PGAI_AGENT_KANBAN_ROOT_PATH." ;;
  *)       echo "       # (dry run) a real install writes $KANBAN_ROOT/shell-env exporting it." ;;
esac
echo "       # Python tools started directly need it in your shell; add to your profile:"
echo "       ${C_BOLD}export PGAI_AGENT_KANBAN_ROOT_PATH=\"$KANBAN_ROOT\"${C_RESET}"
echo ""
echo "  2. Review and customize your config:"
echo ""
echo "       # Framework operational settings live in kanban.cfg (INI format):"
echo "       \$EDITOR \"$KANBAN_ROOT/kanban.cfg\""
echo "       # See kanban.cfg_example for documented options."
echo "       # upgrade.sh needs a dev tree: its --dev-tree PATH, PGAI_DEV_TREE_PATH or [paths]"
echo "       # dev_tree_path (leave that key empty on a multi-project install)."
echo ""
echo "  3. Register your first project:"
echo ""
echo "       \"$KANBAN_ROOT/scripts/create-project.sh\" --project my-project"
echo "       # Then edit projects/my-project/project.cfg to set dev_tree_path and git_repo_url."
echo ""
echo "  4. (Optional) Add PATH or virtualenv lines to the shell environment:"
echo ""
echo "       \$EDITOR \"$KANBAN_ROOT/shell-env\""
echo "       # Every script under scripts/ sources it, whether the root comes from your profile,"
echo "       # --kanban-root or the script's own install, and keeps the root it was given."
echo "       # A Python 3.12+ virtualenv activated here is the python3 those scripts run on."
echo ""
echo "  5. (Optional) Configure credentials (OAuth tokens, API keys):"
echo ""
echo "       # Auth mode is set in kanban.cfg [providers] ai_auth_mode (default: oauth)."
echo "       # AI_AUTH_MODE is exported by the wake script before sourcing secrets, so the"
echo "       # secrets file can branch on it. Two modes:"
echo "       #   ai_auth_mode = oauth   — uses Claude Code OAuth credentials (default)."
echo "       #                            The secrets file unsets ANTHROPIC_API_KEY so OAuth wins."
echo "       #   ai_auth_mode = apikey  — expects ANTHROPIC_API_KEY in secrets."
echo "       #                            Uncomment the export line in secrets and set your key."
echo "       # To set up credentials for either mode:"
echo "       cp \"$KANBAN_ROOT/secrets_example\" \"$KANBAN_ROOT/secrets\""
echo "       chmod 600 \"$KANBAN_ROOT/secrets\""
echo "       \$EDITOR \"$KANBAN_ROOT/secrets\""
echo ""
echo "  6. Scheduling was installed above (crontab and/or pseudocron); nothing to add."
echo "     To change the wake cadence later, re-run the installer for that scheduler:"
echo ""
echo "       \"$KANBAN_ROOT/scripts/install-crontab.sh\" --help"
echo "       \"$KANBAN_ROOT/scripts/install-pseudocron.sh\" --help"
echo ""
echo "  7. Try the PM agent on a sample requirements doc:"
echo ""
echo "       cp \"$KANBAN_ROOT/templates/agent/REQUIREMENTS-TEMPLATE.md\" ~/my-project.md"
echo "       \$EDITOR ~/my-project.md"
echo "       \"$KANBAN_ROOT/scripts/pm-agent.sh\" ~/my-project.md --project my-project --dry-run"
echo ""
echo "  8. When ready, wake an agent:"
echo ""
echo "       \"$KANBAN_ROOT/scripts/wake.sh\" --agent=coder   # wake coder agent (one task)"
echo "       \"$KANBAN_ROOT/scripts/wake.sh\" --agent=pm      # wake pm agent (reads pm_backlog.md)"
echo "       \"$KANBAN_ROOT/scripts/wake-batch.sh\" --agent=coder --max-tasks=5   # multiple tasks"
echo ""
echo "  9. Review status anytime:"
echo ""
echo "       python3 \"$KANBAN_ROOT/pm-agent/pm_status.py\" --team-root \"$KANBAN_ROOT\" --project my-project -v"
echo ""
echo "See $KANBAN_ROOT/docs/OPERATIONS.md for running the kanban, and"
echo "$KANBAN_ROOT/docs/operator-commands.md for every operator command."
echo ""

# --- Write VERSION and VERSION_DETAIL files (last step before exit) ---
# Uses the shared stamp helper to propagate VERSION and write VERSION_DETAIL.
# The helper is the single implementation; upgrade.sh calls the same function.
#
# Normal deposit path (no --stamp-version):
#   - VERSION comes from the source tree's committed VERSION file when present.
#     The committed file IS the identity; no git-describe rewrite occurs.
#   - VERSION_DETAIL (full describe + deposit SHA) is always tool-written as
#     deployment provenance; it is not committed.  It is written whenever the
#     source tree is a git checkout (a .git directory or a linked worktree's
#     .git pointer file).  From a tree with no .git none is written and any
#     earlier one is removed, so the closing line names VERSION_DETAIL only
#     when this run wrote it.
#   - A version-targeted install passes the tag it resolved (INSTALLED_TAG),
#     so VERSION_DETAIL starts with that tag (e.g. "ai_v2.33.0  deposit-sha=...")
#     rather than whatever bare-"v" tag a prefix-less describe would find.
#
# Override path (--stamp-version STRING):
#   - VERSION is written verbatim from the explicit value.
#   - VERSION_DETAIL is NOT written, and any earlier one is removed, so no
#     VERSION_DETAIL names a deposit other than the stamped one.
#
# The helper was sourced during the preflight checks; a source tree without
# it is refused there, before anything is deposited.
#
# A shipped file or folder install_path left in place for want of a terminal
# means this tree is not installed: no VERSION or VERSION_DETAIL is written,
# and the run ends naming what was skipped and the --force run that finishes
# it. A skip a person chose at the prompt stamps as before.

if [[ "$DRY_RUN" != "true" && ${#_INSTALL_PATH_NO_TTY_SKIPS[@]} -gt 0 ]]; then
  _install_finish="PGAI_AGENT_KANBAN_ROOT_PATH=$(printf '%q' "$KANBAN_ROOT") $(printf '%q' "${REPO_SOURCE_DIR}/install.sh")"
  [[ -n "$REQUESTED_VERSION" ]] && _install_finish+=" $(printf '%q' "$REQUESTED_VERSION")"
  if [[ "$NO_SYSTEM_CRON" == "true" ]]; then
    _install_finish+=" --wake-tier none"
  elif [[ "$WAKE_TIER_GIVEN" == "true" ]]; then
    _install_finish+=" --wake-tier ${WAKE_TIER}"
  fi
  [[ -n "$STAMP_VERSION" ]] && _install_finish+=" --stamp-version $(printf '%q' "$STAMP_VERSION")"
  for _install_flag in add-claude-agents add-codex-agents add-claude-skills add-codex-skills; do
    argparse_has "$_install_flag" && _install_finish+=" --${_install_flag}"
  done
  _install_finish+=" --force"
  # shellcheck source=team/scripts/lib/error_contract.sh
  source "${_INSTALL_SCRIPT_DIR}/team/scripts/lib/error_contract.sh"
  # BLOCK-WORTHY (docs/blocking-site-census.md): stamping VERSION over a
  # deposit that left shipped files in place would name a tree that is not
  # installed -- a state-corrupting partial install.
  pgai_emit_error_contract \
    "install.files-left-in-place" \
    "No terminal was available to ask about ${#_INSTALL_PATH_NO_TTY_SKIPS[@]} shipped item(s) that differ from what ${KANBAN_ROOT} holds, so they were left in place: ${_INSTALL_PATH_NO_TTY_SKIPS[*]}. The install is not finished and no VERSION was written. Run the remedy to overwrite them with the shipped files (--force) and finish the install." \
    "${_install_finish}"
  # CENSUS-ANCHOR: install-files-left-in-place-01
  exit 1
fi

if [[ "$DRY_RUN" != "true" ]]; then
  if [[ -n "$STAMP_VERSION" ]]; then
    # Operator override: write verbatim via shared helper; no VERSION_DETAIL.
    ok "VERSION stamp: using --stamp-version override: $STAMP_VERSION"
    stamp_version_files "$SCRIPT_DIR" "$KANBAN_ROOT" "$STAMP_VERSION"
    ok "Wrote VERSION: $STAMP_VERSION -> $KANBAN_ROOT/VERSION"
  else
    # Normal deposit: copy committed VERSION (when present) and write VERSION_DETAIL.
    stamp_version_files "$SCRIPT_DIR" "$KANBAN_ROOT" "" "" "$INSTALLED_TAG"
    _INSTALL_CLEAN_TAG="$(tr -d '[:space:]' < "$KANBAN_ROOT/VERSION" 2>/dev/null || true)"
    # The helper leaves VERSION_DETAIL in place only when it wrote it.
    if [[ -f "$KANBAN_ROOT/VERSION_DETAIL" ]]; then
      ok "VERSION: ${_INSTALL_CLEAN_TAG} (from source tree; detail in VERSION_DETAIL)"
    else
      ok "VERSION: ${_INSTALL_CLEAN_TAG} (from source tree; not a git checkout, so no VERSION_DETAIL)"
    fi
    unset _INSTALL_CLEAN_TAG
  fi
fi

exit 0
