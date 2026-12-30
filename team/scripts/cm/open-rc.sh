#!/usr/bin/env bash
# team/scripts/cm/open-rc.sh
# Human-invoked or CM-agent-invoked: opens a release candidate branch from main.
#
# Usage:
#   cm/open-rc.sh [--project <name>] [--detailed-exit] <version> [task-id] [--help]
#
# --project <name>   explicit project name (overrides PGAI_PROJECT_NAME env var)
# --detailed-exit    the cm-open-rc.active-rc-exists refusal exits 8 instead of 1
# --kanban-root DIR  kanban root to act on, anywhere on the command line;
#                    consumed by lib/env_bootstrap.sh before the argument loop
# --help, -h         print full usage and exit 0
# <version>          must be in format vX.Y.Z (e.g. v0.4.0)
# [task-id]          optional: the CM agent task ID that invoked this script.
#                    Recorded as "RC Opened By Task" in release-state.md.
#                    Defaults to "cm/open-rc.sh (manual)" if not provided.
#                    Re-running with the same task id resumes an interrupted
#                    open (Re-entry, below).
#
# Project context resolution (highest to lowest precedence):
#   1. --project <name> flag
#   2. PGAI_PROJECT_NAME environment variable
#   3. FAIL — prints error naming both knobs, exits non-zero
#
# Behavior:
#   1. Validates version format
#   1a. Takes the project's repo lock (pp_repo_lock_path) and holds it until
#       exit, so the writers that append to release-state.md under that lock
#       (HALT-AFTER promotion, the OVERWATCH decision executor, the
#       resolution stage) cannot write between the snapshot, the field write
#       and the rollback (lib/cm/open_rc_lock.sh). An open run by the wake
#       chain -- the recorded holder pid is this process or an ancestor, or
#       the record names the task id given and its pid is alive -- runs
#       under the chain's hold without waiting. Any other holder is waited
#       for, with backoff, up to [wake] lock_wait_seconds (LOCK_WAIT_SECONDS
#       when exported, default 120; 0 = one attempt), narrating
#         [cm-open-rc] waiting up to <S>s (lock_wait_seconds) for the repo lock <path>, held by <record>
#       and still held then, refuses (cm-open-rc.repo-lock-busy, exit 1,
#       nothing changed; the remedy re-runs with a 600-second wait). A lock
#       that cannot be taken at all (an unwritable locks directory) refuses
#       cm-open-rc.repo-lock-unavailable the same way.
#   2. Reads project-scoped release-state.md ($KANBAN_ROOT/projects/<name>/release-state.md)
#   3. Refuses if Active RC != none, unless the open is resumable (Re-entry)
#   3a. Decides the push policy through the shared resolver (pp_push_policy):
#       only a project registered in projects.cfg whose own project.cfg names
#       dev_tree_path may push. An unresolved project logs one line
#         [cm-open-rc] skipped-unresolved-project: project '<name>': missing <piece>: ...
#       and then runs exactly like push_to_remote=false: no fetch, ls-remote,
#       pull or push, and no remote contacted. REPO_ROOT or PGAI_DEV_TREE_PATH
#       in the environment never makes a project pushable.
#   3b. Resolves the remote every fetch, ls-remote, pull and push below
#       names: project.cfg [project] git_remote_name, origin when absent or
#       blank (pp_git_remote_name). An invalid value refuses dual-channel
#       (git_remote_name.invalid) and exits 1 before any git command.
#   4. Checks rc/<version> does not already exist locally or on the remote
#      (the remote check, and the version lookup's tag fetch, are skipped
#      when the project does not push; the remote check is also skipped,
#      with a narrated line, when PGAI_AGENT_ROLE names a role other than
#      cm -- its answer is unknown and the check passes), and that the release tag
#      <branch_prefix><version> (e.g. ai_v0.4.0) does not exist locally
#   4a. On a project that does not push, refuses (cm-open-rc.main-branch-missing,
#       exit 1, nothing changed) when <prefix>main exists neither locally nor
#       as <remote>/<prefix>main; the remedy is the `git branch` command that
#       creates it at the tip of the branch the dev tree has checked out.
#       A pushing project makes the same test after step 5's fetch, under the
#       same key; its remedy is init-project-git-repo.sh --project <name>
#   5. git fetch <remote>                    (skipped when push_to_remote=false, and
#                                              skipped with a narrated line when
#                                              PGAI_AGENT_ROLE names a role other than
#                                              cm -- only CM touches the remote)
#   6. git checkout main, then bring <remote>/main in (skipped when
#      push_to_remote=false; pgai_agent_kanban.cm.remote_main): a fast-forward,
#      or a "Merge <remote>/main into main" commit when local main holds
#      commits of its own. A conflicting merge is aborted, main and the
#      working tree are as before, and one operator inbox entry names the
#      files and the command to run again (a second try adds none); a remote
#      main that no longer holds commits local main took from it is not
#      merged. Either stops the open (exit 1, rolled back below)
#   7. Updates project-scoped release-state.md fields in place (appended blocks kept)
#      Writes the three RC-tracking fields (Active RC, RC Opened At, RC Opened
#      By Task) plus the pre-existing Last Released field, read from the file
#      being overwritten and carried forward unchanged (or "none" if absent).
#      The canonical "what version are we at" answer is still the git tag
#      created by cm/release.sh (via pp_last_released_version); Last Released
#      in release-state.md is a narrower, latching field consumed only by the
#      HALT-AFTER rc:vX.Y.Z drain check.
#   8. git checkout -b rc/<version>
#   8a. Regenerates the measured-pace blocks in the dev tree's README.md and
#       HOW_TO.md from the project's shipped rollups (the release that just
#       shipped wrote its rollup at release.sh Step 15a) and commits them on
#       rc/<version>, so the RC opens with blocks naming the newest shipped
#       rollup (lib/cm/measured_pace_refresh.sh). Quality class: a project
#       whose docs carry no measured-pace block, docs with uncommitted
#       changes, or a failed render or commit narrate one line, change no
#       file, and the open continues.
#   9. git push -u <remote> rc/<version>
#  10. git checkout main
#  10a. Builds or refreshes the code graph of the dev tree root, now at the
#       RC base commit (main's HEAD, which the rc branch was cut from), under
#       kanban.cfg [codegraph] dispatch_build_seconds, so the first dispatch
#       reading that root pays a refresh, not a cold build
#       (lib/cm/codegraph_prebuild.sh). Quality class: a failed or over-time
#       build is one [cm-open-rc] codegraph: line; the exit status,
#       release-state.md and the branches are unchanged, and the rollback
#       below no longer applies once the RC is open.
#  11. Prints success message and exits 0
#
# The operator's ignored files outlast the checkouts and merges: just before
# Step 6 each ignored file of the dev tree that main, <remote>/main or the RC
# branch tracks a file in the place of is copied under the dev tree's git
# folder, and on every exit, after any rollback, a file that is gone is put
# back with one line and the copy of a file a branch replaced is kept and
# named in one line (pgai_agent_kanban.cm.ignored_files). Neither changes the
# exit status, and with no such file neither prints a line.
#
# A checkout of Steps 6, 8 and 10, and the rollback's, that git made counts
# as made when only the repository's post-checkout hook failed: the hook
# runs as before, one stderr line names it and git's exit status, and the
# open goes on (lib/git_checkout.sh). A checkout git refused -- a changed
# file the branch would overwrite, a locked index, unmerged paths -- still
# stops the open as before.
#
# Re-entry (lib/cm/open_rc_resume.sh): an open stopped part way -- killed
# after its release-state.md write, the branch cut, the measured-pace
# commit, the per-RC record or the push -- is resumed by re-running it with
# the same version and task id. The open is resumable when Active RC is
# that version and RC Opened By Task is that task id (with no task id, the
# default "cm/open-rc.sh (manual)" must match); any other Active RC refuses
# (cm-open-rc.active-rc-exists, exit 1) as above. A resumed open prints
# "[cm-open-rc] resuming the open of <version> (RC Opened By Task: <task>)",
# passes the local and remote branch-exists checks for that version's
# branch (the tag and version guards still apply), rewrites release-state.md
# with the RC Opened At already recorded, keeps an existing local RC branch,
# does not run the measured-pace refresh again when that branch carries its
# commit, keeps an in_progress per-RC record byte for byte (the attempt is
# not recomputed), does not push a remote branch already at the local
# commit, and ends as a first open does, exit 0. Its rollback removes only
# what the run itself created: a branch, remote branch or per-RC record that
# existed at run start is kept, and release-state.md's fields go back to
# their content at run start (the rollback below).
#
# Release-state.md is the project-scoped live install file only:
#   $KANBAN_ROOT/projects/<name>/release-state.md
# The dev tree's team/release-state.md is NOT read or written by this script.
#
# On any failure mid-sequence (before Step 10a), the rollback_on_exit trap
# attempts rollback:
#   - Deletes rc/<version> from the remote if this run pushed it, a push a
#     signal stopped included
#   - Removes the per-RC record release-state/<version>.json if this run
#     wrote it, an empty or partial file left by a failed write included; a
#     record the run never reached is left as it was, and a cancelled record
#     the run archived to release-state/history/ stays archived
#   - A cancelled record the run could not archive to release-state/history/
#     refuses the open (cm-open-rc.cancelled-record-not-archived, Needs
#     Human: yes) before the new record is written, so it stays in its slot
#     byte for byte and the rollback below never touches it
#   - Deletes local rc/<version> branch if this run cut it, a cut a signal
#     stopped included
#   - Puts the project-scoped release-state.md fields back as they were at
#     run start: the field region above the first appended block is taken
#     from the run-start copy, byte for byte, and every block appended
#     since (a ## HALT Event, an ## OVERWATCH Decision) is kept
#     (write_rc_state.py restore-fields). With nothing appended, the file
#     is back to its run-start bytes, final newline included
# and then exits 1, whatever status the failing command returned (git's 128,
# say); the rollback line names that status ("FAILED (exit 1; a step exited
# 128)").
# The rollback runs to completion when stderr cannot be written -- a closed
# terminal, a closed stderr (2>&-), a pipe whose reader has gone: a message
# that fails to write is lost, the rollback steps still run, and the exit
# status is unchanged. A further SIGINT, SIGTERM or SIGHUP arriving while
# the trap runs does not cut it short.
#
# SIGINT (Ctrl-C) exits 130, SIGTERM (kill, a supervising timeout) exits 143
# and SIGHUP (a closed terminal or SSH session) exits 129, each through the
# same trap: before Step 10a it takes the rollback above, the per-RC record
# included; during Step 10a,
# once the RC is open, it prints one stderr line, "--- scripts/cm/open-rc.sh
# stopped (exit N) after rc/<version> was opened; nothing rolled back ---",
# and keeps the rc branch, release-state.md and the per-RC record as opened
# (with stderr unwritable the line is lost and the exit is still non-zero).
# SIGKILL cannot be trapped, and neither can a signal open-rc was started
# with ignored (nohup's SIGHUP, for one): a SIGKILL rolls nothing back and
# prints nothing, and an ignored signal does not stop the script.
#
# Configuration:
#   PGAI_PROJECT_NAME — project name (required when --project flag not used)
#   REPO_ROOT         — override path to the repository root (normally derived
#                       from the project's project.cfg dev_tree_path)
#   LOCK_WAIT_SECONDS — seconds to wait for a repo lock another process holds
#                       (overrides kanban.cfg [wake] lock_wait_seconds, 120)
#   PGAI_CM_DIAGNOSIS — 1 in a diagnosis session: every run but --help is
#                       refused (exit 1) before anything is read or written;
#                       the refusal names the wake's run log, the task's
#                       logs/open-rc.log (lib/cm/detailed_exit.sh)

# The shared start-up runs before the argument loop so it can consume
# --kanban-root DIR wherever it sits on the command line and export the root;
# the loop never sees the option.
# shellcheck source=../lib/env_bootstrap.sh
# BLOCK-WORTHY: the prelude refused and printed its own dual-channel block;
# without the root it names no RC can be opened against the intended install.
# CENSUS-ANCHOR: open-rc-env-bootstrap-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

# --- Argument parsing ---
# Done before strict mode so error messages are clean.
PROJECT_ARG=""
VERSION=""
TASK_ID=""
_POSITIONAL=()
DETAILED_EXIT_ARG="false" # --detailed-exit: the active-RC refusal exits 8

_cm_open_rc_usage() {
  echo "Usage: $(basename "$0") [--project <name>] [--detailed-exit] <version> [task-id] [--help]" >&2
  echo "" >&2
  echo "  --project <name>  project name (required when PGAI_PROJECT_NAME not set)" >&2
  echo "  <version>         RC version to open (required; format: vX.Y.Z)" >&2
  echo "  [task-id]         CM agent task ID logged in release-state.md (optional)" >&2
  echo "  --detailed-exit   the active-RC refusal exits 8 instead of 1" >&2
  env_bootstrap_kanban_root_help >&2 || true
  echo "  --help, -h        print full usage and exit 0" >&2
}

_cm_open_rc_help() {
  cat <<HELPTEXT
Usage: $(basename "$0") [--project <name>] [--detailed-exit] <version> [task-id] [--help]

Open a release candidate branch from the project main branch.

Push policy: the rc branch is pushed to the project's remote -- project.cfg
[project] git_remote_name, origin when absent or blank -- only for a project
registered in projects.cfg whose own project.cfg names dev_tree_path and
does not set push_to_remote = false. A git_remote_name that is not a valid
remote name refuses (git_remote_name.invalid) before any git command. Any other project opens the RC
locally and contacts no remote; an unresolved one logs a
skipped-unresolved-project line naming the missing piece.

Main branch: a project that does not push cuts the RC from its local
<branch_prefix>main (ai_main with the default prefix). When that branch
exists neither locally nor as <remote>/<branch_prefix>main, the open refuses
(cm-open-rc.main-branch-missing) before any checkout and names the
git branch command that creates it. A pushing project whose main branch is
found neither locally nor among the branches fetched from its remote gets
the same refusal after the fetch; its remedy is
init-project-git-repo.sh --project <name>, which creates the branch and
pushes it.

Measured-pace blocks: right after the rc branch is cut, the README.md and
HOW_TO.md measured-pace blocks are regenerated from the project's shipped
rollups and committed on the rc branch. A project whose docs carry no such
block, or a render that fails, changes no file and the open continues.

Re-entry: an interrupted open is resumed by re-running it with the same
version and task id. While Active RC names that version and RC Opened By
Task names that task id (with no task id given, the default must match),
the open continues instead of refusing: it keeps the RC branch, the remote
branch and the in_progress per-RC record it already made, does not repeat
the measured-pace commit or a push already done, and exits 0 as a first
open does. Any other Active RC still refuses. A failed resumed run rolls
back only what it created itself.

Repo lock: the open takes the project's repo lock before it reads
release-state.md and holds it until it exits, so no other writer of that
file runs in between. Run by the wake chain, it runs under the chain's own
hold. Any other holder is waited for up to kanban.cfg [wake]
lock_wait_seconds (default 120); still held then, the open refuses
(cm-open-rc.repo-lock-busy) and changes nothing. A failed open puts the
release-state.md fields back as they were and keeps every block appended
to the file meanwhile.

Code graph: once the RC is open and the dev tree is back on the main branch
(the RC base commit), the dev tree's code graph is built or refreshed within
kanban.cfg [codegraph] dispatch_build_seconds (default 60) and one
"[cm-open-rc] codegraph: <state> root=<path> build=<seconds>s" line is
printed. A failed or over-time build changes neither the exit status nor
release-state.md.

Arguments:
  --project <name>  project name; overrides PGAI_PROJECT_NAME env var
  <version>         RC version to open (required; format: vX.Y.Z, e.g. v0.4.0)
  [task-id]         CM agent task ID recorded as "RC Opened By Task" in
                    release-state.md (default: cm/open-rc.sh (manual));
                    the same task id resumes an interrupted open
  --detailed-exit   the active-RC refusal (another RC is open) exits 8
                    instead of 1; every other status keeps its meaning. For
                    a scripted caller; agents do not pass it.
$(env_bootstrap_kanban_root_help)
  --help, -h        print this message and exit 0

Project context resolution (highest to lowest precedence):
  1. --project <name> flag
  2. PGAI_PROJECT_NAME environment variable
  3. FAIL — prints error naming both knobs, exits non-zero

Exit codes:
  0  RC branch opened successfully (or --help requested)
  1  Validation failure, pre-condition error, or mid-sequence git error
     (rollback attempted on non-zero exit; a failing command's own status,
     such as git's 128, still exits 1); under PGAI_CM_DIAGNOSIS=1 every
     run but --help is refused with 1 before anything is read or written
  8  --detailed-exit only: another RC is already open (Active RC names a
     version this run cannot resume); the refusal is recorded in the
     project's refusal-ledger.md and nothing else is changed

Example:
  scripts/cm/open-rc.sh --project my-project v1.5.0
  scripts/cm/open-rc.sh --project my-project v1.5.0 CM-YYYYMMDD-NNN-open-rc

Configuration:
  PGAI_PROJECT_NAME  fallback project name (when --project flag not used)
  REPO_ROOT          override path to the repository root
  LOCK_WAIT_SECONDS  seconds to wait for a repo lock another process holds
                     (overrides kanban.cfg [wake] lock_wait_seconds)
  PGAI_CM_DIAGNOSIS  set to 1 in a diagnosis session: every run but --help is
                     refused (exit 1) before anything is read or written; the
                     wake's run is in the task's logs/open-rc.log
                     (\$KANBAN_ROOT/projects/<name>/tasks/\$PGAI_TASK_ID/
                     logs/open-rc.log)
HELPTEXT
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --help|-h)
      _cm_open_rc_help
      exit 0
      ;;
    --project)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --project requires a value" >&2
        echo "" >&2
        _cm_open_rc_usage
        exit 1
      fi
      PROJECT_ARG="$2"
      shift 2
      ;;
    --detailed-exit)
      DETAILED_EXIT_ARG="true"
      shift
      ;;
    --*)
      echo "ERROR: unknown flag: $1" >&2
      echo "" >&2
      _cm_open_rc_usage
      exit 1
      ;;
    *)
      _POSITIONAL+=("$1")
      shift
      ;;
  esac
done

VERSION="${_POSITIONAL[0]:-}"
TASK_ID="${_POSITIONAL[1]:-cm/open-rc.sh (manual)}"

if [[ -z "$VERSION" ]]; then
  echo "ERROR: missing required argument <version>" >&2
  echo "" >&2
  _cm_open_rc_usage
  exit 1
fi

# A diagnosis session (PGAI_CM_DIAGNOSIS=1) looks into an open the wake
# already ran, so this run is refused before any project or repository state
# is read (lib/cm/detailed_exit.sh); --help has already run above.
# shellcheck source=../lib/error_contract.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
# shellcheck source=../lib/cm/detailed_exit.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/detailed_exit.sh"
if cm_diagnosis_session_active; then
  cm_diagnosis_session_refusal "$(basename "$0")" "cm-open-rc.diagnosis-session-refused" "$(basename "$0") --help" \
    "${PROJECT_ARG:-${PGAI_PROJECT_NAME:-}}"
  # BLOCK-WORTHY: an approval-by-design invariant -- a diagnosis session
  # reads the run it looks into and must not make a second one over it.
  # CENSUS-ANCHOR: open-rc-diagnosis-refused-01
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
# The global dev tree: PGAI_DEV_TREE_PATH, else kanban.cfg [paths] dev_tree_path.
# shellcheck source=lib/dev_tree.sh
declare -F resolve_global_dev_tree >/dev/null || source "${SCRIPT_DIR}/../lib/dev_tree.sh"
if [[ -f "$TEAM_ROOT/kanban.cfg" ]]; then
    export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree "$TEAM_ROOT/kanban.cfg")}"
fi

# --- Source project path helpers ---
# shellcheck source=lib/project_paths.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/project_paths.sh"

# --- Source semver helpers ---
# shellcheck source=lib/semver.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/semver.sh"

# --- Source the measured-pace block refresh (Step 8a) ---
# shellcheck source=../lib/cm/measured_pace_refresh.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/measured_pace_refresh.sh"

# --- Source the dev tree code-graph prebuild (Step 10a) ---
# shellcheck source=../lib/cm/codegraph_prebuild.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/codegraph_prebuild.sh"

# --- Source the re-entry of an interrupted open (lib/cm/open_rc_resume.sh) ---
# shellcheck source=../lib/cm/open_rc_resume.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/open_rc_resume.sh"

# --- Source the checkout that reads where git ended (lib/git_checkout.sh) ---
# A checkout git made counts as made when only the repository's
# post-checkout hook failed; one stderr line names the hook.
# shellcheck source=../lib/git_checkout.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/git_checkout.sh"

# --- Source the repo-lock serialisation (lib/cm/open_rc_lock.sh) ---
# shellcheck source=../lib/cm/open_rc_lock.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/open_rc_lock.sh"

# --- Source pp_run_ops (JSON field reads of the per-RC state records) ---
# shellcheck source=lib/pp_run_ops.sh
declare -F pp_run_ops >/dev/null || source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/pp_run_ops.sh"

# --- Enable strict mode for our own code ---
set -euo pipefail

# --- Resolve project context ---
# Resolution order: --project flag > PGAI_PROJECT_NAME env var > error.
# pp_require_project_context prints a diagnostic and returns 1 when neither is set.
PROJECT_NAME="$(pp_require_project_context "${PROJECT_ARG:-}")" || {
  echo "" >&2
  echo "ERROR: project context is required." >&2
  echo "  Set PGAI_PROJECT_NAME=<name> in the environment, or pass --project <name>." >&2
  pgai_emit_error_contract "cm-open-rc.project-required" \
    "open-rc.sh was given no project (no --project flag and no PGAI_PROJECT_NAME), so $VERSION was not opened and nothing was changed. Name the project to open it for.$(pp_registered_projects_note)" \
    "$(pp_remedy_project writes "" "$(_pp_shell_quote "$KANBAN_ROOT/scripts/cm/open-rc.sh")" --project '{project}' "$(_pp_shell_quote "$VERSION")")"
  # BLOCK-WORTHY: with no project there is no release-state.md to read and
  # no dev tree to cut the RC from; nothing has been read or written.
  # CENSUS-ANCHOR: open-rc-project-required-01
  exit 1
}

# --- Push decision (shared resolver), taken before any git command ---
# pp_push_policy asks pp_push_decision: only a project registered in
# projects.cfg whose own project.cfg names dev_tree_path may push. An
# unresolved project logs one skipped-unresolved-project line here and runs
# the local-only path (_CM_PUSH_TO_REMOTE=false): no fetch, no ls-remote, no
# push. A REPO_ROOT or PGAI_DEV_TREE_PATH from the environment never makes a
# project pushable. Decided before REPO_ROOT so the line is logged even when
# the dev tree cannot be resolved below.
pp_push_policy "$PROJECT_NAME" "[cm-open-rc]"
_CM_PUSH_TO_REMOTE="$PP_PUSH_TO_REMOTE"

# --- Resolve REPO_ROOT from project.cfg dev_tree_path ---
# REPO_ROOT may be overridden by the environment; otherwise derive from project.cfg.
if [[ -z "${REPO_ROOT:-}" ]]; then
  if ! pp_load_project_repo_root "$PROJECT_NAME"; then
    pgai_emit_error_contract "cm-open-rc.dev-tree-unresolved" \
      "open-rc.sh could not resolve the dev tree for project '$PROJECT_NAME' from its project.cfg (the reason is above), so $VERSION was not opened and nothing was changed. Set dev_tree_path in that file to the project's git checkout, then run the remedy." \
      "'$KANBAN_ROOT/scripts/cm/open-rc.sh' --project '$PROJECT_NAME' '$VERSION'" \
      "$PROJECT_NAME"
    # BLOCK-WORTHY: without the project's dev tree there is no repository to
    # cut the RC branch from; nothing has been read or written.
    # CENSUS-ANCHOR: open-rc-dev-tree-unresolved-01
    exit 1
  fi
  REPO_ROOT="$PP_REPO_ROOT"
fi

# --- Resolve base branch name via pp_prefix_branch ---
# For projects with branch_prefix=ai_, MAIN_BRANCH=ai_main.
# For projects with no branch_prefix, MAIN_BRANCH=main unchanged.
MAIN_BRANCH="$(pp_prefix_branch "$PROJECT_NAME" "main")"

# --- Resolve the remote every git network step below names ---
# project.cfg [project] git_remote_name, origin when absent or blank. Resolved
# on the local-only path too, so its narration names the configured remote.
if ! GIT_REMOTE="$(pp_git_remote_name "$PROJECT_NAME")"; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): a git_remote_name that
  # cannot name a remote would point the fetch, the RC-branch check and the
  # push at a destination nobody configured; pp_git_remote_name has printed
  # the dual-channel block naming the key and the file.
  # CENSUS-ANCHOR: open-rc-git-remote-name-01
  exit 1
fi

# --- Narrate the push policy decided above ---
# A resolved project with no push_to_remote key pushes the rc branch (the
# default); push_to_remote = false completes the open-rc locally without any
# git push to the remote. An unresolved project already logged its skip line.
if [[ "$PP_PUSH_DECISION" == "push" ]]; then
  echo "[cm-open-rc] Push policy: push_to_remote=true — rc branch will be pushed to ${GIT_REMOTE}."
elif [[ "$PP_PUSH_DECISION" == "no-push" ]]; then
  echo "[cm-open-rc] Push policy: push_to_remote=false — rc branch stays local. Operator must push manually."
fi

# --- Rollback state tracking ---
# These flags are set as the atomic sequence progresses so that
# rollback_on_exit knows how far we got and what to undo.
RC_BRANCH_CREATED=0     # set to 1 just before the local rc branch is cut
RC_BRANCH_PUSHED=0      # set to 1 just before the rc branch is pushed to the remote
RELEASE_STATE_WRITTEN=0 # set to 1 just before project-scoped release-state.md is written
RELEASE_STATE_ORIGINAL="" # populated with original content before we overwrite
RC_STATE_WRITTEN=0      # set to 1 just before the per-RC record write creates or overwrites the slot
RC_OPENED=0             # set to 1 once the RC is fully open; nothing after it rolls back
ACTIVE_RC_REFUSED=0     # set to 1 just before the --detailed-exit active-RC refusal exits 8

# --- Cleanup / rollback on exit ---
# On non-zero exit, rolls back partial state from the atomic sequence.
# Sets Needs Human: yes in a status note if rollback itself fails.
rollback_on_exit() {
  local step_status=$? exit_code step_note=""
  # Best effort to the end, whatever happens to the diagnostics: with stderr
  # on a hung-up terminal, closed (2>&-) or a pipe whose reader is gone, an
  # echo below fails, and under errexit that failure would end the trap
  # before the rollback ran. Ignoring SIGPIPE turns a write to a gone reader
  # into a failed echo rather than the shell's death. A further INT, TERM or
  # HUP while the trap runs is absorbed by the shell, so the rollback is not
  # cut short; a child it runs still receives the signal at its default
  # disposition.
  set +eu
  trap '' PIPE
  trap ':' INT TERM HUP
  # The exit table is 0, 1 and 8, plus 130, 143 and 129 when a signal stops
  # the run: a failing command's own status (git's 128, say) exits 1, and 8
  # is kept only for the --detailed-exit active-RC refusal. Each rollback
  # line below names the status the script exits with.
  case "$step_status" in
    0|1|129|130|143) exit_code=$step_status ;;
    8) exit_code=1; [[ "$ACTIVE_RC_REFUSED" -eq 1 ]] && exit_code=8 ;;
    *) exit_code=1 ;;
  esac
  [[ $step_status -ne $exit_code ]] && step_note="; a step exited $step_status"
  if [[ $exit_code -ne 0 && $RC_OPENED -eq 1 ]]; then
    # Only Step 10a runs after the open completes; an interrupt there keeps the RC.
    echo "--- scripts/cm/open-rc.sh stopped (exit ${exit_code}${step_note}) after $RC_BRANCH was opened; nothing rolled back ---" >&2
  elif [[ $exit_code -ne 0 ]]; then
    echo "" >&2
    echo "--- scripts/cm/open-rc.sh FAILED (exit ${exit_code}${step_note}) — attempting rollback ---" >&2

    # Rollback: delete rc branch from the remote if it was pushed. The flag
    # is set before the push, so the branch is deleted only when the remote
    # holds it: ls-remote exits 2 when the remote answered without it (a
    # refused push), and a remote that does not answer is still tried.
    local remote_has_branch=0
    if [[ $RC_BRANCH_PUSHED -eq 1 ]]; then
      git -C "$REPO_ROOT" ls-remote --exit-code --heads "$GIT_REMOTE" "refs/heads/$RC_BRANCH" >/dev/null 2>&1 \
        || remote_has_branch=$?
    fi
    if [[ $RC_BRANCH_PUSHED -eq 1 && $remote_has_branch -ne 2 ]]; then
      echo "  Rolling back: deleting $RC_BRANCH from ${GIT_REMOTE}..." >&2
      if git -C "$REPO_ROOT" push "$GIT_REMOTE" --delete "$RC_BRANCH" >/dev/null 2>&1; then
        echo "  Rolled back: $RC_BRANCH deleted from ${GIT_REMOTE}." >&2
      else
        echo "  WARNING: could not delete $RC_BRANCH from ${GIT_REMOTE}. Needs Human: yes" >&2
      fi
    fi

    # Rollback: remove the per-RC record this run wrote. The flag is set just
    # before the write, whose redirect creates or truncates the slot before
    # the writer runs, so an empty or partial file is removed too. A record
    # from history/ is never put back: a cancelled record archived earlier
    # in the run stays archived and the slot is left empty.
    if [[ $RC_STATE_WRITTEN -eq 1 && -n "${RC_STATE_JSON:-}" ]]; then
      echo "  Rolling back: removing per-RC record $RC_STATE_JSON..." >&2
      if rm -f -- "$RC_STATE_JSON" 2>/dev/null && [[ ! -e "$RC_STATE_JSON" ]]; then
        echo "  Rolled back: per-RC record $RC_STATE_JSON removed." >&2
      else
        echo "  WARNING: could not remove per-RC record $RC_STATE_JSON. Needs Human: yes" >&2
      fi
    fi

    # Rollback: delete local rc branch if it was created. The flag is set
    # before the cut, so the branch is deleted only when it exists. git's own
    # output is discarded: git fails a command whose stdout it cannot flush (a
    # hung-up terminal), which would report a deletion that happened as a failure.
    if [[ $RC_BRANCH_CREATED -eq 1 ]] && \
       git -C "$REPO_ROOT" show-ref --verify --quiet "refs/heads/$RC_BRANCH"; then
      echo "  Rolling back: deleting local branch $RC_BRANCH..." >&2
      if git_checkout --silent "$REPO_ROOT" "$MAIN_BRANCH" && \
         git -C "$REPO_ROOT" branch -D "$RC_BRANCH" >/dev/null 2>&1; then
        echo "  Rolled back: local branch $RC_BRANCH deleted." >&2
      else
        echo "  WARNING: could not delete local branch $RC_BRANCH. Needs Human: yes" >&2
      fi
    fi

    # A resumed open: name what was kept because it predates this run, and
    # return the dev tree to main when this run checked the kept branch out.
    cm_open_rc_resume_rollback "$REPO_ROOT" "$MAIN_BRANCH"

    # Rollback: put the project-scoped release-state.md fields back to their
    # pre-run content. Only the field region above the first appended block
    # is taken from the snapshot; every block appended since -- by a writer
    # that ran under the chain's repo lock -- is kept (write_rc_state.py
    # restore-fields). With nothing appended the file is back to its
    # run-start bytes.
    if [[ $RELEASE_STATE_WRITTEN -eq 1 && -n "$RELEASE_STATE_ORIGINAL" && -n "${RELEASE_STATE:-}" ]]; then
      echo "  Rolling back: restoring project-scoped release-state.md..." >&2
      if printf '%s' "$RELEASE_STATE_ORIGINAL" | \
         pp_run_ops pgai_agent_kanban.cm.write_rc_state restore-fields "$RELEASE_STATE" --snapshot - >/dev/null 2>&1; then
        echo "  Rolled back: project-scoped release-state.md restored." >&2
      else
        echo "  WARNING: could not restore project-scoped release-state.md. Needs Human: yes" >&2
      fi
    fi

    echo "--- Rollback complete. Inspect repository state before retrying. ---" >&2
    echo "--- If rollback warnings appeared above, set Needs Human: yes and do not update state. ---" >&2
  fi

  jobs -p 2>/dev/null | xargs -r kill 2>/dev/null || true
  wait 2>/dev/null || true
  [[ -n "${REPO_ROOT:-}" ]] && pp_run_ops pgai_agent_kanban.cm.ignored_files put-back --repo "$REPO_ROOT" --label "[cm-open-rc]"
  # The repo lock this run took (none when it ran under its chain's hold).
  cm_open_rc_release_repo_lock
  exit $exit_code
}
trap rollback_on_exit EXIT
# Route SIGINT, SIGTERM and SIGHUP through exit, with the shell's 128+N
# status (130, 143, 129), so rollback_on_exit sees a non-zero status. With no
# trap for a signal, bash runs the EXIT trap with $? still 0 and then dies by
# the signal, so neither the kept-RC notice nor the rollback would run.
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# --- Paths ---
# Canonical release state file: project-scoped live install path.
# This is the ONLY file cm/open-rc.sh reads from and writes to.
# The dev tree's team/release-state.md is NOT consulted.
RELEASE_STATE="$(pp_release_state "$PROJECT_NAME")"

# --- Validate version format ---
VERSION_REGEX='^v[0-9]+\.[0-9]+\.[0-9]+$'
if [[ ! "$VERSION" =~ $VERSION_REGEX ]]; then
  echo "ERROR: invalid version format: '$VERSION'" >&2
  echo "Expected format: vX.Y.Z (e.g. v0.4.0)" >&2
  pgai_emit_error_contract "cm-open-rc.version-format-invalid" \
    "'$VERSION' is not a version of the form vX.Y.Z, so no RC was opened and nothing was changed. Re-run with the version you meant; v0.4.0 in the remedy is an example." \
    "'$KANBAN_ROOT/scripts/cm/open-rc.sh' --project '$PROJECT_NAME' v0.4.0" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: an argument-validation refusal -- a malformed version
  # cannot name an RC branch, a tag or a release the loop could ship.
  # CENSUS-ANCHOR: open-rc-version-format-invalid-01
  exit 1
fi

RC_BRANCH="$(pp_prefix_branch "$PROJECT_NAME" "rc/$VERSION")"

# --- Validate release-state.md exists ---
if [[ ! -f "$RELEASE_STATE" ]]; then
  echo "ERROR: project-scoped release-state.md not found: $RELEASE_STATE" >&2
  echo "Expected path: \$KANBAN_ROOT/projects/<name>/release-state.md" >&2
  echo "Ensure PGAI_AGENT_KANBAN_ROOT_PATH is set and the project directory exists." >&2
  pgai_emit_error_contract "cm-open-rc.release-state-missing" \
    "project '$PROJECT_NAME' has no release-state.md at $RELEASE_STATE, so $VERSION was not opened and nothing was changed. Check that PGAI_AGENT_KANBAN_ROOT_PATH names the kanban root and that the project directory holds its release-state.md, then re-run open-rc.sh." \
    "ls -la '$(dirname "$RELEASE_STATE")'" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: release-state.md is the only record of whether an RC is
  # already open; opening without it could start a second RC.
  # CENSUS-ANCHOR: open-rc-release-state-missing-01
  exit 1
fi

# --- Serialise with the project's other release-state.md writers ---
# The repo lock is taken before release-state.md is read and held until
# exit, so no writer that holds it (HALT-AFTER promotion, the OVERWATCH
# decision executor, the resolution stage) appends between the snapshot
# below, the field write and the rollback. An open run by the wake chain
# runs under the chain's own hold without waiting; any other holder is
# waited for up to [wake] lock_wait_seconds (lib/cm/open_rc_lock.sh).
_lock_rc=0
cm_open_rc_take_repo_lock "$PROJECT_NAME" "$TASK_ID" || _lock_rc=$?
_lock_rerun="'$KANBAN_ROOT/scripts/cm/open-rc.sh' --project '$PROJECT_NAME' '$VERSION'"
[[ "$TASK_ID" != "cm/open-rc.sh (manual)" ]] && _lock_rerun+=" '$TASK_ID'"
if [[ $_lock_rc -eq 1 ]]; then
  echo "ERROR: the repo lock of project '$PROJECT_NAME' is still held after ${CM_OPEN_RC_LOCK_WAIT}s" >&2
  pgai_emit_error_contract "cm-open-rc.repo-lock-busy" \
    "the repo lock of project '$PROJECT_NAME' ($CM_OPEN_RC_LOCK_FILE) is held by $CM_OPEN_RC_LOCK_HOLDER and was not let go within ${CM_OPEN_RC_LOCK_WAIT}s (lock_wait_seconds), so $VERSION was not opened and nothing was changed. That holder may write release-state.md; the remedy re-runs the open with a 600-second wait." \
    "LOCK_WAIT_SECONDS=600 $_lock_rerun" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: opening while another process holds the repo lock would
  # let that writer's release-state.md block land between the snapshot and
  # the rollback, or the field write replace it; nothing has been written.
  # CENSUS-ANCHOR: open-rc-repo-lock-busy-01
  exit 1
elif [[ $_lock_rc -ne 0 ]]; then
  echo "ERROR: could not take the repo lock of project '$PROJECT_NAME' (${CM_OPEN_RC_LOCK_FILE:-path unresolved})" >&2
  _lock_dir="$(dirname "${CM_OPEN_RC_LOCK_FILE:-$KANBAN_ROOT/locks/repo-wake.lock}")"
  pgai_emit_error_contract "cm-open-rc.repo-lock-unavailable" \
    "open-rc.sh could not take the repo lock of project '$PROJECT_NAME' (${CM_OPEN_RC_LOCK_FILE:-the path did not resolve}; the reason is above), so $VERSION was not opened and nothing was changed. Make $_lock_dir a writable directory, then run the remedy." \
    "mkdir -p '$_lock_dir' && $_lock_rerun" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: without the lock the open cannot keep the project's other
  # release-state.md writers out; nothing has been written.
  # CENSUS-ANCHOR: open-rc-repo-lock-unavailable-01
  exit 1
fi

# Capture original content before any modification (used by rollback).
# Command substitution strips trailing newlines, so a sentinel character is
# appended inside it and removed after: the rollback writes back exactly the
# bytes read, final newline included. A failed cat still fails the capture.
RELEASE_STATE_ORIGINAL="$(cat "$RELEASE_STATE" && printf '.')"
RELEASE_STATE_ORIGINAL="${RELEASE_STATE_ORIGINAL%.}"

# --- Read a named field from release-state.md ---
# read_field <field_heading>: the value under "## <field_heading>" in
# RELEASE_STATE, or "none" (lib/cm/common.sh).
# shellcheck source=../lib/cm/common.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/cm/common.sh"

ACTIVE_RC="$(read_field "Active RC")"

# A resumable open (Active RC is this version and RC Opened By Task is this
# task id) continues instead of refusing (lib/cm/open_rc_resume.sh).
if [[ "$ACTIVE_RC" != "none" ]] && \
   ! cm_open_rc_resume_detect "$ACTIVE_RC" "$VERSION" "$TASK_ID" "$REPO_ROOT" "$RC_BRANCH" "$GIT_REMOTE" "$_CM_PUSH_TO_REMOTE"; then
  echo "ERROR: an active RC already exists: $ACTIVE_RC" >&2
  echo "Close the existing RC before opening a new one." >&2
  pgai_emit_error_contract "cm-open-rc.active-rc-exists" \
    "$ACTIVE_RC is still the active RC of project '$PROJECT_NAME' ($RELEASE_STATE), so $VERSION was not opened and nothing was changed. Ship $ACTIVE_RC with cm/release.sh or cancel it with cm/cancel-rc.sh, then re-run open-rc.sh; the remedy checks that RC's state first." \
    "'$KANBAN_ROOT/scripts/verify-rc-state.sh' '$PROJECT_NAME'" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: an RC-state invariant -- a project has one open RC at a
  # time; a second would split the release state across two branches.
  # With --detailed-exit the same refusal exits 8, so a scripted caller can
  # tell it from every other refusal here.
  # CENSUS-ANCHOR: open-rc-active-rc-exists-02
  [[ "$DETAILED_EXIT_ARG" == "true" ]] && ACTIVE_RC_REFUSED=1 && exit 8
  # CENSUS-ANCHOR: open-rc-active-rc-exists-01
  exit 1
fi

# Read the pre-existing Last Released value so the rewrite below can carry it
# forward unchanged. This field is monotonic and latching (roles/CM.md
# "Release state") -- open-rc must never clear or alter it, only preserve it.
# read_field returns "none" when the heading is absent or empty (fresh
# project that has never shipped), which is itself a valid schema value.
# Named distinctly from LAST_RELEASED (Guard 2 below) -- that variable holds
# pp_last_released_version's git-tag-derived answer, a different value used
# only for the version-collision check, not the release-state.md field value.
RELEASE_STATE_LAST_RELEASED="$(read_field "Last Released")"

# --- Check rc/<version> does not already exist locally ---
# A resumed open keeps the branch it already cut, so this check is passed.
if ! cm_open_rc_resuming && git -C "$REPO_ROOT" rev-parse --verify "refs/heads/$RC_BRANCH" >/dev/null 2>&1; then
  echo "ERROR: branch '$RC_BRANCH' already exists locally" >&2
  pgai_emit_error_contract "cm-open-rc.branch-exists-local" \
    "branch '$RC_BRANCH' already exists in $REPO_ROOT, so $VERSION was not opened and nothing was changed. Ship or cancel the RC that branch belongs to, or open a different version." \
    "git -C '$REPO_ROOT' log --oneline -3 '$RC_BRANCH'" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: an RC-state invariant -- cutting the RC again would
  # collide with an RC branch release-state.md does not record as open.
  # CENSUS-ANCHOR: open-rc-branch-exists-local-01
  exit 1
fi

# --- Check rc/<version> does not already exist on the remote ---
# Only a pushing project asks the remote; the local-only path contacts none.
# A resumed open keeps the branch it already pushed, so this check is passed.
# Under a PGAI_AGENT_ROLE other than cm the remote is not asked either
# (pp_agent_role_may_contact_remote narrates the skip): the answer is
# unknown, and the check is passed as for a branch the remote does not hold.
if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]] && ! cm_open_rc_resuming && \
   pp_agent_role_may_contact_remote "" "git ls-remote --heads ${GIT_REMOTE} ${RC_BRANCH}" && \
   git -C "$REPO_ROOT" ls-remote --exit-code --heads "$GIT_REMOTE" "$RC_BRANCH" >/dev/null 2>&1; then
  echo "ERROR: branch '$RC_BRANCH' already exists on ${GIT_REMOTE}" >&2
  pgai_emit_error_contract "cm-open-rc.branch-exists-remote" \
    "branch '$RC_BRANCH' already exists on ${GIT_REMOTE}, so $VERSION was not opened and nothing was changed. Ship or cancel the RC that branch belongs to, or open a different version." \
    "git -C '$REPO_ROOT' ls-remote --heads '$GIT_REMOTE' '$RC_BRANCH'" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: an RC-state invariant -- pushing the new RC branch would
  # collide with one the remote already holds.
  # CENSUS-ANCHOR: open-rc-branch-exists-remote-01
  exit 1
fi

# --- Guard 1: reject if the release tag for this version already exists ---
# A pre-existing tag means cm/release.sh would fail at the `git tag` step.
# The tag checked is the one the release cuts, pp_prefix_tag's
# <branch_prefix><version> (ai_vX.Y.Z on a prefixed project), so a prefixed
# lane sees its own shipped release and is not stopped by another lane's
# bare vX.Y.Z tag.
RELEASE_TAG="$(pp_prefix_tag "$PROJECT_NAME" "$VERSION")"
if git -C "$REPO_ROOT" rev-parse --verify "refs/tags/$RELEASE_TAG" >/dev/null 2>&1; then
  echo "ERROR: git tag '$RELEASE_TAG' already exists in $REPO_ROOT" >&2
  echo "  Opening an RC at a version that is already tagged would collide with" >&2
  echo "  the existing release. Choose a version that has not yet been tagged." >&2
  pgai_emit_error_contract "cm-open-rc.tag-exists" \
    "release tag '$RELEASE_TAG' already exists in $REPO_ROOT, so $VERSION was not opened and nothing was changed. Open a version that has not been tagged." \
    "git -C '$REPO_ROOT' tag --list --sort=-v:refname | head -5" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: a tag/version gate -- cm/release.sh could never tag this
  # RC, so opening it would start a release that cannot ship.
  # CENSUS-ANCHOR: open-rc-tag-exists-01
  exit 1
fi

# --- Guard 2: reject if VERSION is not strictly greater than last released ---
# pp_last_released_version returns the highest semver tag merged into
# <remote>/<prefix>main (the same remote, pp_git_remote_name) or into local
# <prefix>main, whichever is higher, so an unpushed release still counts.
# On the local-only path PGAI_GIT_LOCAL_ONLY skips its best-effort tag fetch,
# so the lookup reads local refs and contacts no remote.
if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]]; then
  LAST_RELEASED="$(pp_last_released_version "$PROJECT_NAME")"
else
  LAST_RELEASED="$(PGAI_GIT_LOCAL_ONLY=1 pp_last_released_version "$PROJECT_NAME")"
fi
if ! semver_gt "$VERSION" "$LAST_RELEASED"; then
  echo "ERROR: version '$VERSION' is not strictly greater than the last released version '$LAST_RELEASED'" >&2
  echo "  The RC version must be greater than the last release to avoid collision." >&2
  echo "  Last released: $LAST_RELEASED" >&2
  echo "  Requested RC:  $VERSION" >&2
  echo "  Choose a version greater than $LAST_RELEASED (e.g. the next patch, minor, or major)." >&2
  _next_patch="v0.4.0"
  if [[ "$LAST_RELEASED" =~ ^v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]; then
    _next_patch="v${BASH_REMATCH[1]}.${BASH_REMATCH[2]}.$((BASH_REMATCH[3] + 1))"
  fi
  pgai_emit_error_contract "cm-open-rc.version-not-greater" \
    "$VERSION is not greater than the last released version $LAST_RELEASED, so it was not opened and nothing was changed. The remedy opens the next patch version; choose a minor or major version instead when the release calls for one." \
    "'$KANBAN_ROOT/scripts/cm/open-rc.sh' --project '$PROJECT_NAME' '$_next_patch'" \
    "$PROJECT_NAME"
  # BLOCK-WORTHY: a tag/version gate -- an RC at or below the last release
  # would collide with a shipped tag or move the version line backwards.
  # CENSUS-ANCHOR: open-rc-version-not-greater-01
  exit 1
fi

# --- Check the main branch exists on a local-only project ---
# A project that does not push cuts every RC from its local <prefix>main, and
# nothing on the local-only path creates it (init-project-git-repo.sh pushes,
# so it is not used there). Refused here, before any checkout or write, with
# the `git branch` command that creates it at the tip of the branch the dev
# tree has checked out. A remote-tracking <remote>/<prefix>main is enough:
# the checkout below creates the local branch from it. A dev tree that is not
# a git repository is left to the checkout, which names the path itself.
# A pushing project makes the same test after its fetch, below.
_cm_open_rc_main_branch_missing() {
  git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1 && \
    ! git -C "$REPO_ROOT" rev-parse --verify -q "refs/heads/$MAIN_BRANCH" >/dev/null 2>&1 && \
    ! git -C "$REPO_ROOT" rev-parse --verify -q "refs/remotes/$GIT_REMOTE/$MAIN_BRANCH" >/dev/null 2>&1
}
# Refuses with MESSAGE and REMEDY under the one key both kinds of project share.
_cm_open_rc_refuse_main_branch_missing() {
  echo "ERROR: branch '$MAIN_BRANCH' does not exist in $REPO_ROOT" >&2
  pgai_emit_error_contract "cm-open-rc.main-branch-missing" "$1" "$2" "$PROJECT_NAME"
  # BLOCK-WORTHY: no base branch means there is nothing to cut the RC
  # branch from; the checkout below would fail after nothing was written.
  # CENSUS-ANCHOR: open-rc-main-branch-missing-01
  exit 1
}
if [[ "$_CM_PUSH_TO_REMOTE" != "true" ]] && _cm_open_rc_main_branch_missing; then
  if git -C "$REPO_ROOT" rev-parse --verify -q HEAD >/dev/null 2>&1; then
    _main_base="$(git -C "$REPO_ROOT" symbolic-ref -q --short HEAD 2>/dev/null || git -C "$REPO_ROOT" rev-parse --short HEAD)"
    _main_remedy="git -C '$REPO_ROOT' branch '$MAIN_BRANCH' '$_main_base'"
    _main_where="at the tip of '$_main_base'"
  else
    # An unborn HEAD has no commit to branch from; the remedy makes the
    # empty first commit the demo setup steps make, then the branch.
    _main_remedy="git -C '$REPO_ROOT' commit --allow-empty -m 'initial empty commit' && git -C '$REPO_ROOT' branch '$MAIN_BRANCH'"
    _main_where="after an empty first commit, since the repository has no commit yet"
  fi
  _cm_open_rc_refuse_main_branch_missing \
    "branch '$MAIN_BRANCH' does not exist in $REPO_ROOT, so $VERSION was not opened and nothing was changed. Project '$PROJECT_NAME' does not push, so every RC is cut from its local '$MAIN_BRANCH' and nothing creates that branch for it; the remedy creates it $_main_where. Then re-run open-rc.sh." \
    "$_main_remedy"
fi

# --- git fetch (gated by push_to_remote: no remote traffic in local-only mode) ---
# Also skipped, with a narrated line, when PGAI_AGENT_ROLE names a role other
# than cm (pp_agent_role_is_non_cm): CM is the only role that touches the
# remote, and the boundary guard would refuse a non-CM fetch anyway -- running
# it would change nothing and only spend an evidence record. An unset role (an
# operator's own shell) keeps the fetch.
if [[ "$_CM_PUSH_TO_REMOTE" != "true" ]]; then
  echo "push_to_remote=false — skipping git fetch ${GIT_REMOTE} (local-only install)."
elif pp_agent_role_is_non_cm; then
  echo "PGAI_AGENT_ROLE=${PGAI_AGENT_ROLE} — skipping git fetch ${GIT_REMOTE} (only the cm role touches the remote; local refs are used as-is)."
else
  echo "Fetching ${GIT_REMOTE}..."
  git -C "$REPO_ROOT" fetch "$GIT_REMOTE"
fi

# --- Check the main branch exists on a pushing project ---
# A main branch only on the remote is enough: the fetch above made
# <remote>/<prefix>main and the checkout below creates the local branch from
# it. Found in neither place, the checkout would end with git's pathspec
# error; init-project-git-repo.sh creates the branch from HEAD and pushes it.
if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]] && _cm_open_rc_main_branch_missing; then
  if pp_agent_role_is_non_cm; then
    _main_where="does not exist in $REPO_ROOT, and the remote '$GIT_REMOTE' was not asked: PGAI_AGENT_ROLE=$PGAI_AGENT_ROLE skips the fetch, since only the cm role touches the remote"
  else
    _main_where="was found neither in $REPO_ROOT nor among the branches fetched from the remote '$GIT_REMOTE'"
  fi
  _cm_open_rc_refuse_main_branch_missing \
    "branch '$MAIN_BRANCH' $_main_where, so $VERSION was not opened and nothing was changed. Project '$PROJECT_NAME' pushes, so every RC is cut from '$MAIN_BRANCH' as the remote holds it; the remedy creates the branch from HEAD and pushes it to '$GIT_REMOTE'. Then re-run open-rc.sh." \
    "$(printf '%q' "$KANBAN_ROOT/scripts/init-project-git-repo.sh") --project $PROJECT_NAME"
fi

# --- Checkout main and pull ---
# Gated by push_to_remote flag: taking the remote's main in is skipped
# when push_to_remote=false ($GIT_REMOTE/$MAIN_BRANCH need not exist).  The checkout
# still runs — the rc branch is cut from MAIN_BRANCH as current HEAD.
# pgai_agent_kanban.cm.remote_main fast-forwards main, or merges the remote's
# main in when local main holds unpushed commits of its own; a conflict
# (aborted, one inbox entry) or a rewritten remote main exits 1 with main
# unmoved, and the rollback below runs.
echo "Checking out $MAIN_BRANCH and pulling..."
pp_run_ops pgai_agent_kanban.cm.ignored_files set-aside --repo "$REPO_ROOT" --label "[cm-open-rc]" \
  "$MAIN_BRANCH" "$GIT_REMOTE/$MAIN_BRANCH" "$RC_BRANCH" || true
git_checkout "$REPO_ROOT" "$MAIN_BRANCH"
if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]]; then
  pp_run_ops pgai_agent_kanban.cm.remote_main --repo "$REPO_ROOT" --remote "$GIT_REMOTE" \
    --main-branch "$MAIN_BRANCH" --kanban-root "$KANBAN_ROOT" --project "$PROJECT_NAME" --version "$VERSION"
else
  echo "push_to_remote=false — skipping ff-only pull from ${GIT_REMOTE}/$MAIN_BRANCH (local-only install)."
fi

# --- Update project-scoped release-state.md fields in place ---
# The shared field writer (write_rc_state.py release-state) changes only the
# four schema fields and keeps every other line -- including appended HALT,
# override, campaign-spend and decision blocks -- byte-for-byte, writing
# atomically. Written directly to the live install path.
# The three RC-tracking fields are refreshed for the new RC; Last Released is
# carried forward unchanged from RELEASE_STATE_LAST_RELEASED (read above) --
# open-rc never computes or fabricates that value, it only preserves whatever
# was already on disk (an absent heading is written as 'none').
# The dev tree's team/release-state.md is NOT modified.
OPENED_AT="$(date -Iseconds)"
# A resumed open keeps the RC Opened At the interrupted open recorded.
cm_open_rc_resume_keep_opened_at

echo "Updating project-scoped release-state.md fields in place..."
# Set before the write: a signal while it runs still restores the fields.
RELEASE_STATE_WRITTEN=1
pp_run_ops pgai_agent_kanban.cm.write_rc_state release-state "$RELEASE_STATE" \
  --active-rc "$VERSION" \
  --rc-opened-at "$OPENED_AT" \
  --rc-opened-by-task "$TASK_ID" \
  --last-released "$RELEASE_STATE_LAST_RELEASED"

# --- Atomic sequence: create rc branch and push ---
# Each rollback flag is set just before the step it records, so a signal
# while the step runs still has rollback_on_exit undo what the step made.
# Any failure in this block halts the script (set -e) and triggers rollback.
# release-state.md is written to the project-scoped live install path only;
# no git commit of release-state.md is made in the dev tree.

# Create the RC branch from main (or the prefixed equivalent). A resumed
# open checks out the branch it already cut; RC_BRANCH_CREATED stays 0, so
# the rollback keeps it.
if cm_open_rc_resume_kept_branch; then
  git_checkout "$REPO_ROOT" "$RC_BRANCH"
else
  echo "Creating branch $RC_BRANCH from $MAIN_BRANCH..."
  RC_BRANCH_CREATED=1
  git_checkout "$REPO_ROOT" -b "$RC_BRANCH"
fi

# --- Step 8a: regenerate the measured-pace blocks on the new RC branch ---
# The shipped release's rollup exists by now, so the blocks committed here
# name it. Quality class: always returns 0 (lib/cm/measured_pace_refresh.sh).
# A resumed open whose kept branch already carries the refresh commit does
# not run it again.
if ! cm_open_rc_resume_refresh_done "$REPO_ROOT" "$MAIN_BRANCH" "$RC_BRANCH"; then
  cm_refresh_measured_pace_docs "$REPO_ROOT" "$PROJECT_NAME" "$KANBAN_ROOT"
fi

# --- Write per-RC release-state JSON ---
# Written after successful RC branch creation so it is only present when
# the branch actually exists, and removed by a rollback before the RC is
# open (RC_STATE_WRITTEN). Overwritten on recovery re-runs, except the
# in_progress record a resumed open keeps.
# Schema: { "rc", "opened_at", "closed_at", "outcome", "attempt", "family_key", "cargo" }
# attempt/family_key/cargo are the retry-counter fields — see
# pgai_agent_kanban/cm/bundle_family.py for how they are computed.
# All timestamps are ISO8601 UTC (date -u +%Y-%m-%dT%H:%M:%SZ).
RC_STATE_DIR="$(pp_project_root "$PROJECT_NAME")/release-state"
RC_STATE_JSON="${RC_STATE_DIR}/${VERSION}.json"
OPENED_AT_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
mkdir -p "$RC_STATE_DIR"

# A resumed open keeps an in_progress record for this version byte for byte:
# no archive, no attempt recomputed, no write, and RC_STATE_WRITTEN stays 0,
# so the rollback keeps it (lib/cm/open_rc_resume.sh).
if ! cm_open_rc_resume_kept_record "$RC_STATE_JSON" "$VERSION"; then
  # If a prior cancelled JSON exists at this slot, archive it to history/ first
  # so the audit trail is preserved and the fresh record does not overwrite it.
  # This is the freeing-semantics step: a cancelled version's history record is
  # moved to history/ by cancel-rc.sh, but if it wasn't (an older cancel left
  # it in the slot) it is moved here as well. Idempotent — no-op when absent.
  # When the archive fails, or leaves the record in the slot, the open is
  # refused before the new record is written: the cancelled record stays in
  # its slot byte for byte (where bundle_family.py still finds it), the
  # refusal's message ends "Needs Human: yes", and the rollback deletes the rc
  # branch and restores release-state.md without touching the slot.
  if [[ -f "$RC_STATE_JSON" ]]; then
    # The record's outcome field; empty when absent or the file is not a
    # readable JSON object.
    _prior_outcome="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$RC_STATE_JSON" outcome 2>/dev/null)" \
      || _prior_outcome=""
    if [[ "$_prior_outcome" == "cancelled" ]]; then
      _archive_status=0
      pp_run_ops pgai_agent_kanban.cm.write_rc_state archive-cancelled \
        "$RC_STATE_JSON" "$VERSION" "$OPENED_AT_UTC" 2>&1 || _archive_status=$?
      if [[ $_archive_status -ne 0 || -e "$RC_STATE_JSON" ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): writing the new record
        # now would overwrite the only copy of a cancelled record, losing the
        # audit trail and the prior attempt bundle_family.py counts -- refused
        # before the write, with the record left in its slot.
        declare -F pgai_emit_error_contract >/dev/null || \
          source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
        pgai_emit_error_contract "cm-open-rc.cancelled-record-not-archived" \
          "could not archive the cancelled per-RC record $RC_STATE_JSON to ${RC_STATE_DIR}/history/ (archive exit status ${_archive_status}; its output is above), so $VERSION was not opened: the record stays in its slot and the rollback below undoes the open. Make ${RC_STATE_DIR}/history a writable directory, then run the remedy. Needs Human: yes" \
          "python3 '$KANBAN_ROOT/pgai_agent_kanban/cm/write_rc_state.py' archive-cancelled '$RC_STATE_JSON' '$VERSION' '$OPENED_AT_UTC' && '$KANBAN_ROOT/scripts/cm/open-rc.sh' --project '$PROJECT_NAME' '$VERSION'" \
          "$PROJECT_NAME"
        # CENSUS-ANCHOR: open-rc-cancelled-record-not-archived-01
        exit 1
      fi
    elif [[ "$_prior_outcome" == "in_progress" ]]; then
      # A live in_progress JSON already exists — this should not happen because
      # open-rc blocks on Active RC != none. Warn and overwrite so recovery runs proceed.
      echo "  WARNING: stale in_progress JSON found at $RC_STATE_JSON; overwriting (recovery run)." >&2
    fi
  fi

  # --- Compute bundle family + retry attempt (the retry counter) ---
  # Locates the requirements bundle for $VERSION (same glob CM.md documents for
  # the Step 16b promotion / release-notes generator: <version>-*.md under
  # requirements/) and derives a family key from its sorted cargo set (bundled
  # item basenames). Family identity survives cancel -> rebundle: the same
  # cargo set coming back under a new patch number is attempt N+1, not a fresh
  # attempt 1. An operator-authored requirements doc (no ## Bundled Items, or
  # one listing only its ride-along bugs) keys its family on its own file name,
  # so its retries count too; only a version
  # with no requirements file at all has no family and always starts at
  # attempt 1.
  REQUIREMENTS_DIR="$(pp_requirements_dir "$PROJECT_NAME")"
  BUNDLE_FAMILY_JSON="$(pp_run_ops pgai_agent_kanban.cm.bundle_family compute \
    "$REQUIREMENTS_DIR" "$VERSION" "$RC_STATE_DIR")"
  RC_ATTEMPT="$(pp_run_ops pgai_agent_kanban.lib.json_field "$BUNDLE_FAMILY_JSON" attempt)"
  RC_FAMILY_KEY="$(pp_run_ops pgai_agent_kanban.lib.json_field --null none "$BUNDLE_FAMILY_JSON" family_key)"
  RC_CARGO_JSON="$(pp_run_ops pgai_agent_kanban.lib.json_field --json "$BUNDLE_FAMILY_JSON" cargo)"

  # From here the slot holds this run's record, or an empty or partial one if
  # the write fails, so the rollback removes it.
  RC_STATE_WRITTEN=1
  pp_run_ops pgai_agent_kanban.cm.write_rc_state open-with-attempt \
    "$VERSION" "$OPENED_AT_UTC" "$RC_ATTEMPT" "$RC_FAMILY_KEY" "$RC_CARGO_JSON" > "$RC_STATE_JSON"
  echo "  Per-RC release-state JSON written: $RC_STATE_JSON (attempt ${RC_ATTEMPT}, family ${RC_FAMILY_KEY})"
fi

# Push rc branch to the remote (gated by push_to_remote flag)
# A resumed open does not push a remote branch already at the local commit,
# and never marks for deletion a remote branch that existed at run start.
if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]] && cm_open_rc_resume_remote_current "$REPO_ROOT" "$GIT_REMOTE" "$RC_BRANCH"; then
  :
elif [[ "$_CM_PUSH_TO_REMOTE" == "true" ]]; then
  echo "Pushing $RC_BRANCH to ${GIT_REMOTE}..."
  cm_open_rc_resume_mark_pushed  # RC_BRANCH_PUSHED=1, unless the remote branch predates this run
  git -C "$REPO_ROOT" push -u "$GIT_REMOTE" "$RC_BRANCH"
else
  echo "[push_to_remote=false] skipping ${GIT_REMOTE} push for ${PROJECT_NAME}: git push -u ${GIT_REMOTE} $RC_BRANCH"
fi

# Switch back to main
echo "Switching back to $MAIN_BRANCH..."
git_checkout "$REPO_ROOT" "$MAIN_BRANCH"
RC_OPENED=1

# --- Step 10a: prebuild the dev tree's code graph at the RC base commit ---
# The dev tree is on main, whose HEAD the rc branch was cut from. Quality
# class: always returns 0, one log line (lib/cm/codegraph_prebuild.sh).
cm_prebuild_codegraph "$REPO_ROOT" "$PROJECT_NAME" "$KANBAN_ROOT"

echo ""
echo "RC branch opened successfully."
echo "  Project:    $PROJECT_NAME"
echo "  Branch:     $RC_BRANCH"
echo "  Repo root:  $REPO_ROOT"
echo "  Opened at:  $OPENED_AT"
echo "  State file: $RELEASE_STATE"
echo "  RC state:   $RC_STATE_JSON"
echo ""
echo "Next: run pm-agent.sh to decompose the release work."
exit 0
