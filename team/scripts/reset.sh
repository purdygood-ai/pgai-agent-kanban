#!/usr/bin/env bash
# team/scripts/reset.sh
# Single dispatcher for all operator reset operations.
#
# DESIGN PHILOSOPHY: operator power tool — assumes intent, refuses only
# filesystem races (WORKING state, a stale worktree without --force,
# ambiguous key), warns-and-proceeds on everything else. No confirmation
# prompts.
#
# Usage:
#   reset.sh --project <name> --key <CODER-YYYYMMDD-NNN[-slug]>  (agent task, role in key prefix)
#   reset.sh --project <name> --key <BUG-NNNN>       (intake type inferred from key prefix)
#   reset.sh --project <name> --key <PRIORITY-NNNN>  (intake type inferred from key prefix)
#   reset.sh --project <name> --key <version>         (intake type inferred from key prefix)
#
# KEY is self-identifying:
#   AGENT-YYYYMMDD-NNN (task)  — resolved via resolve_item; agent extracted from key prefix.
#   BUG-*                      — bug intake reset.
#   PRIORITY-*                 — priority intake reset.
#   version/other              — requirement intake reset.
#
# Required flags (all modes):
#   --project <name>   Project name (no env fallback; key collision across
#                      projects is why this flag is mandatory)
#   --key <key>        Full item key (task ID, BUG-NNNN, PRIORITY-NNNN, or version)
#
# Optional flags (agent-task resets only):
#   --keep-artifacts   Preserve artifacts/ contents (default: clear them,
#                      except a saved patch of uncommitted work in
#                      artifacts/block-evidence/ and the journal of a plan
#                      run that never finished (.materializing.<hash>
#                      without its .materialized.<hash>), which are kept)
#   --force            Clear stale worktree (registration and/or on-disk path)
#                      before resetting; required when a prior run left a stale
#                      worktree that would block the reset.  Its uncommitted
#                      changes are saved to artifacts/block-evidence/dirty.patch
#                      first (not with --discard-branch); a file that cannot be
#                      saved stops the reset before anything is removed.
#                      Without --force, a stale worktree causes a warning and
#                      non-zero exit.
#   --discard-branch   Delete the task's feature branch even when it holds
#                      unmerged commits ("discarding N commits at <hash>").
#                      Without it such a branch is kept, its tip and commit
#                      count are printed, and the task resumes from it.  It
#                      also deletes a saved patch of uncommitted work.
#
# Optional flags (all modes):
#   --help, -h         Show this help and exit 0
#
# Agent-task actions on accepted reset (delegated to Python reset_item):
#   1. Regenerate status.md from template (State=BACKLOG, clean slate)
#   2. Clear artifacts/ and task's logs/ (skip artifacts with --keep-artifacts;
#      a saved patch in artifacts/block-evidence/ is kept and named, unless
#      --discard-branch; the journal of a plan run that never finished is
#      kept, so the next plan of its version replaces the tickets it left)
#   3. Flip queue marker to [ ] in the <agent>_backlog.md queue file
#   4. Delete feature/<AGENT>-<task-id> branch from the project dev tree (local only)
#      when every commit on it is on another branch.  A branch holding
#      unmerged commits is kept instead (tip and commit count printed), with
#      logs/progress.log and a '## Resume Mode: branch' section in status.md,
#      so the next dispatch resumes from it; --discard-branch deletes it.
#   5. Run git worktree prune on the project dev tree
#   6. Append one line to the operator reset log
#
# Stale worktree (every role, before any of the above): reset_item looks for
# the task's worktree where the wake creates it for the --project named here
# (worktree.sh pgai_worktree_base: <PGAI_WORKTREE_BASE>/<name>, else
# <kanban.cfg [paths] worktree_base>/<name>, else
# <temp root>/projects/<name>/worktrees; a worktree an earlier version made at
# <worktree_base>/<task id> and the dev tree registers is found too) and for
# its registration in the dev tree, whether or not a project config is loaded.
# Without --force it refuses naming that path; with --force it removes the
# worktree and its registration, and fails with nothing reset when either is
# still present afterwards. A successful reset therefore leaves no worktree
# for the task, a TESTER task's included.
#
# Intake actions on accepted reset (delegated to Python reset_item):
#   bug:         Rewrite ## Status to 'open'; flip [x] to [ ] in bug_backlog.md
#   priority:    Rewrite ## Status to 'open'; flip [x] to [ ] in priority_backlog.md
#   requirement: Rewrite ## Status to 'open'; clear ## PM Task to 'none';
#                pm_backlog UNTOUCHED; delete PM materializer's .materialized.<sha256>
#                hash-marker; discovery mints a fresh decompose ticket next tick.
#
# Refusals (non-zero exit, no changes):
#   agent-task resets:  WORKING state (an agent may currently hold the task)
#   agent-task resets:  stale worktree detected without --force (recipe printed to stderr)
#   all modes:          Ambiguous key, zero key matches, missing required flags,
#                       unknown flags (e.g. old --agent selector is now gone)
#
# Exit codes:
#   0  reset completed
#   1  usage error or missing argument; or --force could not save the
#      worktree's uncommitted changes, or left the worktree registered
#   2  ambiguous key; WORKING state refusal (agent-task resets only); or stale
#      worktree detected without --force (removal recipe printed to stderr;
#      agent-task resets only)
#   3  key not found
#   4  --force cleanup aborted because on-disk worktree path is a mount target
#      (blocking mount name printed to stderr; agent-task resets only)

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source shared libraries.
# shellcheck source=lib/operator_args.sh
source "${_SCRIPT_DIR}/lib/operator_args.sh"
# shellcheck source=lib/project_paths.sh
source "${_SCRIPT_DIR}/lib/project_paths.sh"
# shellcheck source=lib/worktree.sh
source "${_SCRIPT_DIR}/lib/worktree.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/script_common.sh
source "${_SCRIPT_DIR}/lib/script_common.sh"

# ---------------------------------------------------------------------------
# Declared flag vocabulary for this script.
# reset accepts: --project --key --keep-artifacts --force --discard-branch --help
# ---------------------------------------------------------------------------
OPERATOR_VALID_FLAGS=(project key keep-artifacts force discard-branch help)

# --keep-artifacts and --discard-branch are outside the canonical vocabulary,
# so their help lines are given here; --project overrides the built-in line
# because reset takes no $PGAI_PROJECT_NAME fallback.
declare -A OPERATOR_FLAG_HELP=(
    [project]="  --project NAME     Project the item lives in (required; \$PGAI_PROJECT_NAME is not read)"
    [keep-artifacts]="  --keep-artifacts   Preserve the task's artifacts/ contents (default: clear them, keeping a saved patch of uncommitted work and the journal of a plan run that never finished; agent-task resets only)"
    [discard-branch]="  --discard-branch   Delete the task's feature branch even when it holds unmerged commits, and a saved patch of uncommitted work (default: keep both and resume; agent-task resets only)"
)

# ---------------------------------------------------------------------------
# Usage / --help
# ---------------------------------------------------------------------------
# Usage text as data (per lib/script_common.sh's print_usage_and_exit contract).
_USAGE_TEXT="$(operator_args_render_help_for_flags \
    "$(basename "$0")" \
    "Reset agent tasks or intake items to re-pickable state (operator power tool)." \
    OPERATOR_VALID_FLAGS \
    "  (--force is the stale-worktree cleanup flag: clears any residual" \
    "   worktree registration and on-disk path before resetting the task," \
    "   first saving the worktree's uncommitted changes to the task's" \
    "   artifacts/block-evidence/dirty.patch (not with --discard-branch);" \
    "   a file it cannot save stops it with exit 1 before anything is" \
    "   removed.  Without --force a detected stale worktree causes a" \
    "   warning and non-zero exit.  Agent-task resets only.)" \
    "  (A feature branch holding commits no other branch has is kept by" \
    "   default: the reset prints its tip and commit count, keeps the" \
    "   task's logs/progress.log, and the next dispatch resumes from the" \
    "   branch.  --discard-branch deletes it instead, printing" \
    "   'discarding N commits at <hash>'.  A fully merged branch is always" \
    "   deleted.  Agent-task resets only.)" \
    "" \
    "         value: full item key (see formats):" \
    "                 Agent task:   ROLE-YYYYMMDD-NNN[-slug] (role in prefix)" \
    "                 Bug intake:   BUG-NNNN" \
    "                 Priority:     PRIORITY-NNNN" \
    "                 Requirement:  version string (e.g. v0.1.2)" \
    "" \
    "Examples:" \
    "  $(basename "$0") --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN-some-slug" \
    "  $(basename "$0") --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN" \
    "  $(basename "$0") --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN --discard-branch" \
    "  $(basename "$0") --project pgai-agent-kanban --key BUG-NNNN" \
    "  $(basename "$0") --project pgai-agent-kanban --key PRIORITY-NNNN" \
    "  $(basename "$0") --project pgai-agent-kanban --key v0.1.2" \
    "" \
    "Exit codes:" \
    "  0  reset completed" \
    "  1  usage error or missing argument; or --force could not save the" \
    "     uncommitted work, or left the worktree registered" \
    "  2  ambiguous key; WORKING state refusal (agent-task resets only); or" \
    "     stale worktree detected without --force (recipe printed to stderr)" \
    "  3  key not found" \
    "  4  --force aborted: on-disk worktree path is a mount target" \
    "     (blocking mount name printed to stderr)")"

# ---------------------------------------------------------------------------
# Parse arguments manually.
# We extend the canonical flag set with --keep-artifacts and --discard-branch.
# --agent is REMOVED — passing it is now an unknown-flag error.
# --bug, --priority, --requirement are REMOVED — they now exit as unknown flags.
# ---------------------------------------------------------------------------
_project_value="" # --project VALUE
_key_value=""     # --key VALUE
_keep_artifacts=false
_force=false
_discard_branch=false
_show_help=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            _show_help=true
            shift
            ;;
        --project)
            [[ -z "${2:-}" ]] && { echo "ERROR: --project requires a value" >&2; echo "" >&2; print_usage_and_exit 1 "$_USAGE_TEXT"; }
            _project_value="$2"
            shift 2
            ;;
        --key)
            [[ -z "${2:-}" ]] && { echo "ERROR: --key requires a value" >&2; echo "" >&2; print_usage_and_exit 1 "$_USAGE_TEXT"; }
            _key_value="$2"
            shift 2
            ;;
        --keep-artifacts)
            _keep_artifacts=true
            shift
            ;;
        --force)
            _force=true
            shift
            ;;
        --discard-branch)
            _discard_branch=true
            shift
            ;;
        *)
            printf 'reset.sh: unknown argument: %s\n' "$1" >&2
            printf '\n' >&2
            print_usage_and_exit 1 "$_USAGE_TEXT"
            ;;
    esac
done

# Show help early (after parsing so --help can appear anywhere).
if [[ "${_show_help}" == "true" ]]; then
    print_usage_and_exit 0 "$_USAGE_TEXT"
fi

# Reject any flag not in the declared vocabulary (belt-and-suspenders; the
# while-case parser above already catches unknowns via the *)  handler).
operator_args_validate_known "$(basename "$0")" OPERATOR_VALID_FLAGS || exit 1

# ---------------------------------------------------------------------------
# Validate: required flags --project and --key for all modes.
# ---------------------------------------------------------------------------
_missing_flags=()
[[ -z "${_project_value}" ]] && _missing_flags+=(--project)
[[ -z "${_key_value}" ]]     && _missing_flags+=(--key)

if [[ ${#_missing_flags[@]} -gt 0 ]]; then
    echo "ERROR: missing required flag(s): ${_missing_flags[*]}" >&2
    echo "" >&2
    print_usage_and_exit 1 "$_USAGE_TEXT"
fi

# ---------------------------------------------------------------------------
# Resolve kanban root and project root.
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve project name by exact match then unambiguous prefix ---
_project_value="$(pp_resolve_project_name "${_project_value}")" || exit 1

_project_root="$(pp_project_root "${_project_value}")" || exit 1

# ---------------------------------------------------------------------------
# Delegate to Python reset_item.
# The Python implementation handles all item types (task/bug/priority/requirement)
# and the refuse-on-WORKING invariant.
# Exit code mapping from Python:
#   0  success
#   1  error / argument error
#   2  WORKING state refusal OR ambiguous key (nothing changed; every candidate listed)
#   3  not found
# ---------------------------------------------------------------------------
_keep_artifacts_flag="0"
if [[ "${_keep_artifacts}" == "true" ]]; then
    _keep_artifacts_flag="1"
fi

_force_flag="0"
if [[ "${_force}" == "true" ]]; then
    _force_flag="1"
fi

_discard_branch_flag="0"
if [[ "${_discard_branch}" == "true" ]]; then
    _discard_branch_flag="1"
fi

_py_rc=0
pp_run_ops pgai_agent_kanban.ops reset_item \
    "${_project_root}" \
    "${_key_value}" \
    "${_keep_artifacts_flag}" \
    "${_force_flag}" \
    "${_discard_branch_flag}" || _py_rc=$?

if [[ "${_py_rc}" -ne 0 ]]; then
    exit "${_py_rc}"
fi

exit 0
