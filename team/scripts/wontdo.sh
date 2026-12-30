#!/usr/bin/env bash
# team/scripts/wontdo.sh
# CLI wrapper: mark a task as WONT-DO.
#
# Usage: wontdo.sh [OPTIONS]
#   --key TASK_ID     Task ID (the folder name under tasks/) — required
#   --project NAME    Project name (default: $PGAI_PROJECT_NAME)
#   --note TEXT       Why the task is retired; recorded in the task's
#                     status.md under ## Close Note (as close.sh's --note
#                     is for intake items).  Optional: without it the
#                     status.md write is the state change alone.
#   --help, -h        Show help and exit
#
# Thin adapter: parses --key, --project and --note via operator_args.sh,
# resolves the project's tasks directory via project_paths.sh, and delegates
# the state mutation to wontdo_item in pgai_agent_kanban.ops.write (Python).
# No mutation logic lives in this file.
#
# This wrapper produces WONT-DO only.  It cannot set DONE under any argument
# combination.  It is the operator's abandon verb: use it to retire a task
# that will not be worked rather than marking it complete.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_WONTDO_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_WONTDO_LIB_DIR="${_WONTDO_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_WONTDO_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_WONTDO_LIB_DIR}/project_paths.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_WONTDO_LIB_DIR}/pp_run_ops.sh"

# --- Source the dual-channel error emitter ---
# shellcheck source=lib/error_contract.sh
source "${_WONTDO_LIB_DIR}/error_contract.sh"

# --- Declare accepted flags for this script ---
OPERATOR_VALID_FLAGS=(project key note help)

# --- Parse arguments (--note is outside the canonical operator_args.sh
#     value-flag vocabulary, so it is added for this parse only) ---
operator_args_parse --extra-value-flags "note" "$@"

# --- The help block: printed by --help, and on stderr after an unknown flag ---
declare -A OPERATOR_FLAG_HELP=(
    [note]="  --note TEXT        Why the task is retired, recorded in its status.md under ## Close Note (optional)"
)
_wontdo_help() {
    operator_args_render_help_for_flags "wontdo.sh" \
        "Mark a task as WONT-DO, retiring it cleanly without marking it DONE." \
        OPERATOR_VALID_FLAGS \
        "" \
        "This script produces WONT-DO only and cannot set DONE through any" \
        "argument combination.  Use close.sh to mark a task as DONE." \
        "" \
        "Example:" \
        "  wontdo.sh --project myproject --key HUMAN-APPROVE-vX.Y.Z-NNN \\" \
        "            --note 'rejected: the verification report shows a regression'"
}

# --- Handle --help ---
if argparse_has help; then
    _wontdo_help
    exit 0
fi

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve project ---
_project_raw="$(operator_args_project)"
if [[ -z "${_project_raw}" ]]; then
    printf 'wontdo.sh: --project is required (or set $PGAI_PROJECT_NAME)\n' >&2
    exit 1
fi

# --- Resolve project name by exact match then unambiguous prefix ---
_project="$(pp_resolve_project_name "${_project_raw}")" || exit 1

# --- Validate --key ---
_key="$(operator_args_get key)"
if [[ -z "${_key}" ]]; then
    printf 'wontdo.sh: --key is required\n' >&2
    exit 1
fi

# --- Validate --note: optional, but when given it must carry a reason ---
if argparse_missing note; then
    # AGENT-RESOLVABLE (docs/blocking-site-census.md): a malformed call is
    # refused before the task is resolved or written; the caller re-runs
    # with the reason, or without --note.
    pgai_emit_error_contract \
        "wontdo.note_required" \
        "wontdo.sh: --note requires a value (the reason the task is retired); nothing was changed." \
        "$(printf '%q' "${KANBAN_ROOT}/scripts/wontdo.sh") --project $(printf '%q' "${_project}") --key $(printf '%q' "${_key}") --note 'superseded by the next ticket'"
    # CENSUS-ANCHOR: wontdo-note-required-01
    exit 1
fi
_note="$(operator_args_get note)"

# --- Reject any flag not in the declared vocabulary: the flag, then the usage.
#     The --note refusal above runs first, so a bare --note keeps its own words
#     and error key; nothing has been written before this point. ---
if ! operator_args_validate_known "wontdo.sh" OPERATOR_VALID_FLAGS; then
    printf '\n' >&2
    _wontdo_help >&2
    exit 1
fi

# --- Resolve project root ---
_project_root="$(pp_project_root "${_project}")" || exit 1

# --- Execute the operation via the Python library ---
# pp_run_ops pgai_agent_kanban.ops wontdo_item PROJECT_ROOT KEY [NOTE]
# Exit codes: 0 success, 1 error, 2 ambiguous, 3 not found, 4 mutation failed.
# Its stderr is held and passed on as printed, so a refusal block it prints
# (error/message/remedy) stays the last thing printed: the summary line
# below is added only for a failure that printed no block of its own.
_wontdo_rc=0
_wontdo_err=""
{ _wontdo_err="$(pp_run_ops pgai_agent_kanban.ops wontdo_item "${_project_root}" "${_key}" "${_note}" \
    2>&1 >&3 3>&-)"; } 3>&1 || _wontdo_rc=$?
[[ -z "${_wontdo_err}" ]] || printf '%s\n' "${_wontdo_err}" >&2

case "${_wontdo_rc}" in
    0)
        printf 'wontdo: task %s marked WONT-DO\n' "${_key}"
        exit 0
        ;;
    2)
        # Ambiguous key (nothing changed; every candidate listed) — stderr already printed by wontdo_item.
        exit 2
        ;;
    *)
        if ! grep -qE '^remedy:' <<< "${_wontdo_err}"; then
            printf 'wontdo: failed to mark task %s as WONT-DO (rc=%d)\n' \
                "${_key}" "${_wontdo_rc}" >&2
        fi
        exit "${_wontdo_rc}"
        ;;
esac
