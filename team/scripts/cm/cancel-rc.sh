#!/usr/bin/env bash
# team/scripts/cm/cancel-rc.sh
# Human-invoked: cleanly abandons an active release candidate branch.
# The remote it touches is the project's git remote: project.cfg [project]
# git_remote_name, origin when absent or blank (pp_git_remote_name /
# pgai_agent_kanban.lib.git_remote); "origin" below means that remote.
#
# Usage:
#   cm/cancel-rc.sh --project <name> --key vX.Y.Z [--yes] [--force] [--help]
#
# --key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
# fallback). Positional invocation is not supported.
#
# --project <name>   project name (required unless PGAI_PROJECT_NAME is set; the
#                    flag overrides that env var)
# --key vX.Y.Z       RC version to cancel (required; format: vX.Y.Z)
# --yes              skip interactive confirmation prompt (for scripted/non-interactive use)
# --force            bypass only the Active-RC-matches-version check; never the
#                    confirmation. The RC branch and per-RC record of vX.Y.Z are
#                    cleaned up and release-state.md, which then describes a
#                    different RC, is left unchanged.
# --help             print this message and exit 0
#
# This script parses flags, prints --help, and resolves the project name
# (--project, else PGAI_PROJECT_NAME). Everything else -- the checks, the
# confirmation prompt, the git steps, the release-state.md reset and the
# per-RC archive -- is pgai_agent_kanban.cm.cancel.cancel_rc, reached through
# pp_run_ops. POST /operations/cancel-rc calls the same function in process.
#
# =============================================================================
# FOOTPRINT — what this script touches and what it deliberately leaves alone
# =============================================================================
#
# TOUCHES (modifies or deletes):
#   Linked worktrees checked out on rc/<version>
#     - Removed via `git worktree remove --force` before any branch is
#       deleted (never the main worktree). One that cannot be removed stops
#       the cancel before anything is deleted (cancel_rc.worktree_remove_failed).
#   rc/<version> branch on origin
#     - Deleted via `git push origin --delete rc/<version>` if the branch
#       exists on origin and the project pushes (see "Push decision" below).
#       Skipped (idempotent) if already absent.
#   rc/<version> branch locally
#     - Deleted via `git branch -D rc/<version>` if the branch exists locally.
#       Skipped (idempotent) if already absent.
#   $KANBAN_ROOT/projects/<name>/release-state.md
#     - Three fields are reset to `none`:
#         Active RC
#         RC Opened At
#         RC Opened By Task
#     - Skipped (idempotent) if Active RC is already `none`.
#   $KANBAN_ROOT/projects/<name>/release-state/<version>.json
#     - Marked cancelled, then moved to release-state/history/ as
#       <version>-cancelled-<timestamp>.json, freeing the version for re-use.
#   main branch (local)
#     - First, before any checkout, the uncommitted squash of rc/<version> a
#       cm/release.sh killed before its squash commit left staged on main
#       (git's SQUASH_MSG names the RC's tip): each staged file the RC
#       changed that is exactly the RC's file goes back with `git restore
#       --source=HEAD --staged --worktree`, named in one line; one changed
#       since stays, named in one WARNING.
#     - Then the dev tree switches to main when it is on the rc branch or
#       release-state.md will be reset, before anything is deleted: a switch
#       git refuses stops the cancel with both branches, main and
#       release-state.md as they were.
#     - Before any branch is deleted, the commits a killed cm/release.sh of
#       <version> left on main go: main goes back to the commit before them
#       with `git reset --keep`, and one line names the old and the new
#       commit. Main stays as it is when the version's tag holds them, and
#       stays with one WARNING when they cannot be told from other work
#       (another commit on top of or between them, origin's main has them,
#       one changes a file no commit of the RC touched, also one it took
#       back since, and a release does not write) or when
#       `git reset --keep` refuses over an uncommitted change.
#     - After resetting release-state.md, when the project pushes, the
#       script brings origin/main into main
#       (pgai_agent_kanban.cm.remote_main): `merge --ff-only origin/main`,
#       or a `Merge origin/main into main` commit when local main holds
#       commits of its own; a conflict (aborted) or a rewritten origin/main
#       stops the cancel with main unmoved.
#       This ensures the repo is on main after cancellation.
#   $KANBAN_ROOT/projects/<name>/tasks/HUMAN-APPROVE-<version>-NNN/README.md
#     - Each approval gate of the version gains a ## Retired section, so no
#       later cut of the version counts it; its status.md is not modified.
#
# DOES NOT TOUCH (explicitly preserved):
#   main branch on origin   — never pushed
#   git tags                — no tags are created, moved, or deleted
#   ## Last Released field in release-state.md
#                           — read from the file before the rewrite and
#                             written back byte-for-byte; cancel never
#                             clears, alters, or computes this value. The
#                             git tag created by cm/release.sh remains the
#                             canonical Last Released record (roles/CM.md
#                             "Release state" — the field is monotonic
#                             and latching; cm-cancel-rc must never clear it).
#   Task folders            — task status.md files, and every task folder but the
#                             approval gates' READMEs, are not modified by this
#                             script; caller is responsible for marking tasks WONT-DO
#   Queue files             — coder_backlog.md, cm_backlog.md, etc. are not modified
#   requirements/ files     — requirements files are not renamed or deleted
#   priority/ files         — priority files are not modified
#   bugs/ files             — bug files are not modified
#   Artifacts               — task artifacts/ directories are not modified
#   Dev tree source files   — no files under the git worktree are modified
#   $KANBAN_ROOT/archive/<name>/
#                           — a cancelled RC never runs the post-release
#                             archive; only cm/release.sh's finalize does,
#                             after a release ships
#
# For a full unwind (task folders, queue markers, requirements files,
# priority files, bug files) use unwind-rc.sh instead.
#
# To re-run the CM release step without deleting the rc branch, reset the CM
# release task by its task ID (CM-YYYYMMDD-NNN-release-X-Y-Z, listed by
# scripts/dashboard/show-queues.sh --project <name> --details):
# reset.sh --project <name> --key <cm-task-id>
#
# =============================================================================
#
# Behavior:
#   1.  Validates version format
#   2.  Validates repository state (must be on main or rc/<version>)
#   3.  git fetch origin   (skipped when the project does not push, and skipped
#       with a narrated line when PGAI_AGENT_ROLE names a role other than
#       cm -- only CM touches the remote; the guard would refuse the fetch)
#   4.  Reads Active RC from project-scoped release-state.md (live install) and
#       verifies Active RC = <version> (or none; --force bypasses this check)
#   5.  Lists pending tasks for the cancelled RC version
#   6.  Prompts for confirmation (unless --yes passed)
#   7.  Deletes rc/<version> branch from origin (if the project pushes and the
#       branch exists there). Under a PGAI_AGENT_ROLE other than cm the
#       origin check (git ls-remote) is skipped with a narrated line, the
#       remote branch is unknown, and its delete is skipped. An origin that
#       is asked and does not answer (git ls-remote exits with anything but
#       0 or 2) stops the cancel before anything is changed (exit 1)
#   8.  Deletes rc/<version> branch locally (if it exists)
#   9.  Resets project-scoped release-state.md: clears Active RC + RC Opened At +
#       RC Opened By Task. The ## Last Released field is read before the rewrite
#       and carried forward unchanged — the git tag created by cm/release.sh
#       remains the canonical Last Released record.
#  10.  Marks the per-RC JSON cancelled and archives it to release-state/history/
#       (the record of a version that shipped is left as it is)
#  11.  Prints success message and exits 0
#
# release-state.md is the project-scoped live install file only:
#   $KANBAN_ROOT/projects/<name>/release-state.md
# The dev tree's team/release-state.md is NOT read or written by this script.
#
# Push decision:
#   Origin is touched only for a project the shared push-decision resolver
#   (team/pgai_agent_kanban/lib/push_decision.py) answers "push" for --
#   registered in projects.cfg, with its own project.cfg naming dev_tree_path
#   and not setting push_to_remote = false. A registered project with no
#   push_to_remote key still pushes. push_to_remote = false, or an unresolved
#   project (not registered, no project.cfg, or no dev_tree_path in it),
#   contacts no remote at all: no fetch, no ls-remote, no push, no pull from
#   origin. REPO_ROOT and PGAI_DEV_TREE_PATH never make a project pushable.
#   A project that pushes, run under a PGAI_AGENT_ROLE other than cm, skips
#   the fetch, the ls-remote and the remote delete, each skip narrated: only
#   the cm role touches the remote.
#   An unresolved project logs one line naming the missing piece, before the
#   repository is resolved:
#     [cm-cancel-rc] skipped-unresolved-project: project '<name>': missing <piece>: ...
#
# Idempotency:
#   Safe to re-run if a step failed midway. Steps 7 and 8 are skipped if the
#   branch does not exist. Step 9 is skipped if Active RC is already none.
#
# Exit codes:
#   0  cancelled, or nothing left to cancel
#   1  usage error, a refused check (an origin that did not answer included),
#      or the confirmation declined
#   N  a git step failed: git's own exit code
#
# Configuration:
#   PGAI_PROJECT_NAME — fallback project name (when --project flag not used)
#   REPO_ROOT         — override path to the repository root (normally derived
#                       from the project's project.cfg dev_tree_path)
#   PGAI_AGENT_KANBAN_ROOT_PATH — path to the kanban root; when unset, read from
#                       this install's shell-env (no fallback path)

# --- Argument parsing ---
# Done before strict mode so error messages are clean.
# Sourced ahead of argument parsing: env_bootstrap.sh resolves the root and
# consumes --kanban-root, so the parser below never sees it.
# shellcheck source=../lib/env_bootstrap.sh
# BLOCK-WORTHY: the prelude refused and printed its own dual-channel block;
# without the root it names no RC can be cancelled against the intended install.
# CENSUS-ANCHOR: cancel-rc-env-bootstrap-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

PROJECT_ARG=""
VERSION=""
YES_FLAG=0
FORCE_FLAG=0

_cm_cancel_rc_usage() {
  echo "Usage: $(basename "$0") --project <name> --key vX.Y.Z [--yes] [--force] [--help]" >&2
  echo "" >&2
  echo "  --project <name>  project name (required unless PGAI_PROJECT_NAME is set)" >&2
  echo "  --key vX.Y.Z      RC version to cancel (required; format: vX.Y.Z)" >&2
  echo "  --yes             skip interactive confirmation prompt" >&2
  echo "  --force           bypass the Active-RC-matches-version check (not the prompt)" >&2
  echo "  --help            print full usage and footprint documentation" >&2
}

_cm_cancel_rc_help() {
  cat <<HELPTEXT
Usage: $(basename "$0") --project <name> --key vX.Y.Z [--yes] [--force] [--help]

Cancel an active release candidate branch and reset release-state.md.

--key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
fallback). Positional invocation is not supported.

Arguments:
  --project <name>  project name; drives project resolution via the pp layer
  --key vX.Y.Z      RC version to cancel (format: vX.Y.Z, e.g. v0.15.4)
  --yes             skip the interactive confirmation prompt
  --force           bypass only the Active-RC-matches-version check; the
                    prompt still runs unless --yes is also given. The RC
                    branch and its per-RC record are cleaned up and
                    release-state.md, which then names a different RC,
                    is left unchanged
$(env_bootstrap_kanban_root_help)
  --help            print this message and exit 0

FOOTPRINT — what this script touches vs. leaves alone. <remote> is the
project's git remote: project.cfg [project] git_remote_name, origin when
that key is absent or blank.

  TOUCHES:
    worktrees on rc/<version>    each linked worktree checked out on it is
                                 removed (git worktree remove --force) before
                                 any branch is deleted; never the main worktree
    <remote>/rc/<version>        deleted (git push <remote> --delete) only when
                                 push_to_remote is true, blank or absent (in a
                                 registered project with a dev_tree_path),
                                 PGAI_AGENT_ROLE is cm (any case) or unset, and
                                 the branch is present on <remote>; otherwise
                                 skipped with a line saying why
    local rc/<version>           deleted (git branch -D)
    release-state.md             Active RC / RC Opened At / RC Opened By Task
                                 reset to 'none'
    main branch (local)          checked out; when push_to_remote=true, <remote>'s main
                                 is taken in: a fast-forward, or a merge commit when
                                 local main holds commits of its own;
                                 first reset (git reset --keep) to the commit before
                                 the commits an unfinished release of <version> left
                                 on it, unless its tag holds them or they cannot be
                                 told from other work (one WARNING); before that,
                                 the files of rc/<version> a killed release left
                                 staged on it, exactly as the RC has them, go back
                                 (git restore); checked out before any delete
    HUMAN-APPROVE-<version>-NNN  each approval gate of the version is retired:
                                 its README gains a ## Retired section, so no
                                 later cut of the version counts it; its
                                 status.md and State are left as they are

  DOES NOT TOUCH:
    main branch on <remote>      never pushed. With push_to_remote=true the
                                 push-lag check or the next release pushes
                                 it; with push_to_remote=false the operator
                                 pushes it by hand
    git tags                     never created, moved, or deleted
    release-state.md ## Last Released field
                                 read before the rewrite and written back
                                 unchanged (canonical value comes from the
                                 git tag; cancel never clears it)
    other task folders, status.md
                                 not modified; caller must mark tasks WONT-DO
    queue files                  coder_backlog.md, cm_backlog.md, etc. not modified
    requirements/ files          not renamed or deleted
    priority/ files              not modified
    bugs/ files                  not modified
    artifacts/                   not modified
    dev tree source files        not modified

  NOTE: For a full unwind (task folders, queue markers, requirements file,
  priority files, bug files) use the top-level
  scripts/unwind-rc.sh instead.

  NOTE: To re-run the CM release step without deleting the rc branch, reset
  the CM release task by its task ID (CM-YYYYMMDD-NNN-release-X-Y-Z, listed by
  scripts/dashboard/show-queues.sh --project <name> --details):
  reset.sh --project <name> --key <cm-task-id>

Configuration:
  PGAI_PROJECT_NAME   fallback project name (when --project flag not used)
  REPO_ROOT           override path to the repository root
  PGAI_AGENT_KANBAN_ROOT_PATH
                      path to the kanban root; when unset, read from this install's shell-env
                      (no fallback path)
HELPTEXT
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h)
      _cm_cancel_rc_help
      exit 0
      ;;
    --project)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --project requires a value" >&2
        echo "" >&2
        _cm_cancel_rc_usage
        exit 1
      fi
      PROJECT_ARG="$2"
      shift 2
      ;;
    --key)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --key requires a value" >&2
        echo "" >&2
        _cm_cancel_rc_usage
        exit 1
      fi
      VERSION="$2"
      shift 2
      ;;
    --yes|-y)
      YES_FLAG=1
      shift
      ;;
    --force)
      FORCE_FLAG=1
      shift
      ;;
    --*)
      echo "ERROR: unknown flag: $1" >&2
      echo "" >&2
      _cm_cancel_rc_usage
      exit 1
      ;;
    *)
      echo "ERROR: positional arguments are not supported; use --project and --key flags" >&2
      echo "" >&2
      _cm_cancel_rc_usage
      exit 1
      ;;
  esac
done

if [[ -z "$VERSION" ]]; then
  echo "ERROR: missing required flag --key vX.Y.Z" >&2
  echo "" >&2
  _cm_cancel_rc_usage
  exit 1
fi

if [[ -z "$PROJECT_ARG" && -z "${PGAI_PROJECT_NAME:-}" ]]; then
  echo "ERROR: missing required flag --project <name>" >&2
  echo "" >&2
  _cm_cancel_rc_usage
  exit 1
fi

# --- Resolve script directory ---
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# --- Source optional config files (BEFORE strict mode) ---
# The kanban bashrc/env may have unset vars, non-zero returns, or interactive
# aliases that would trip strict mode. Source them first.
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
[[ -f "$KANBAN_ROOT/bashrc" ]] && source "$KANBAN_ROOT/bashrc"
[[ -f "$KANBAN_ROOT/env" ]] && source "$KANBAN_ROOT/env"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$TEAM_ROOT"
# Source ini_parser.sh for read_ini (needed before project_paths.sh is available).
# shellcheck source=lib/ini_parser.sh
[[ -f "${SCRIPT_DIR}/../lib/ini_parser.sh" ]] && source "${SCRIPT_DIR}/../lib/ini_parser.sh"

# --- Source the python-module runner (cwd-independent PYTHONPATH) ---
# shellcheck source=../lib/pp_run_ops.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/pp_run_ops.sh"

# --- The python3 check, once, ahead of the first Python step: a python3
# older than 3.12 gets the guard's python_version_guard.too_old refusal as
# the only error, not one from the dev-tree lookup below and another from
# cancel_rc. A python3 that passes is remembered for the steps after it. ---
if ! pp_python_check pgai_agent_kanban.cm; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): the cancel runs in package
  # Python this python3 cannot run; the guard printed its dual-channel
  # refusal and no branch or state was touched.
  # CENSUS-ANCHOR: cancel-rc-python-too-old-01
  exit 1
fi

# The global dev tree: PGAI_DEV_TREE_PATH, else kanban.cfg [paths] dev_tree_path.
# shellcheck source=lib/dev_tree.sh
declare -F resolve_global_dev_tree >/dev/null || source "${SCRIPT_DIR}/../lib/dev_tree.sh"
if [[ -f "$TEAM_ROOT/kanban.cfg" ]]; then
    export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree "$TEAM_ROOT/kanban.cfg")}"
fi

# --- Source project path helpers ---
# shellcheck source=lib/project_paths.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/project_paths.sh"

# --- Enable strict mode for our own code ---
set -euo pipefail

# --- Resolve project context ---
# Resolution order: --project flag > PGAI_PROJECT_NAME env var > error.
# pp_require_project_context prints a diagnostic and returns 1 when neither is set.
PROJECT_NAME="$(pp_require_project_context "${PROJECT_ARG:-}")" || {
  echo "" >&2
  echo "ERROR: project context is required." >&2
  echo "  Pass --project <name>, or set PGAI_PROJECT_NAME=<name> in the environment." >&2
  pgai_emit_error_contract "cm-cancel-rc.project-required" \
    "cancel-rc.sh was given no project (no --project flag and no PGAI_PROJECT_NAME), so $VERSION was not cancelled and nothing was changed. Name the project whose RC to cancel.$(pp_registered_projects_note)" \
    "$(pp_remedy_project writes "" "$(_pp_shell_quote "$SCRIPT_DIR/cancel-rc.sh")" --project '{project}' --key "$(_pp_shell_quote "$VERSION")")"
  # BLOCK-WORTHY: with no project there is no release-state.md or dev tree
  # to cancel the RC in; nothing has been read or written.
  # CENSUS-ANCHOR: cancel-rc-project-required-01
  exit 1
}

# --- Cancel ---
# cancel_rc prints the plan and the narration, asks for confirmation on this
# script's stdin unless --yes was given, and exits with the code documented
# in the header. REPO_ROOT, when set, names the repository directly instead
# of project.cfg's dev_tree_path.
CANCEL_ARGS=(--kanban-root "$KANBAN_ROOT" --project "$PROJECT_NAME" --key "$VERSION")
if [[ $YES_FLAG -eq 1 ]]; then
  CANCEL_ARGS+=(--yes)
fi
if [[ $FORCE_FLAG -eq 1 ]]; then
  CANCEL_ARGS+=(--force)
fi
if [[ -n "${REPO_ROOT:-}" ]]; then
  CANCEL_ARGS+=(--repo-root "$REPO_ROOT")
fi
pp_run_ops pgai_agent_kanban.cm cancel_rc "${CANCEL_ARGS[@]}"
