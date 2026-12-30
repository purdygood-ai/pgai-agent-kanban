#!/usr/bin/env bash
# team/scripts/delete.sh
# CLI wrapper: delete a task or intake item by key.
#
# Usage: delete.sh [OPTIONS]
#   --key KEY         Item key to delete (required): task folder name or
#                     intake file base name (e.g. BUG-NNNN, CODER-20260622-001-foo)
#   --project NAME    Project name (default: $PGAI_PROJECT_NAME)
#   --force           Override terminal-state guard and delete regardless of state
#   --dry-run         Report what the same run without --dry-run would do,
#                     removing nothing
#   --help, -h        Show help and exit
#
# GUARD (the safety-critical property):
#   delete_item refuses to delete an item unless its state is terminal: DONE,
#   WONT-DO or DUPLICATE, or the retired SUPERSEDED, which reads as WONT-DO
#   (any case). Use --force to override. Use --dry-run to preview without
#   side effects: it resolves the key and applies the guard as the real run
#   does, so a refusal (exit 2 for a guarded state or an ambiguous key, 3 for
#   no match) is the real run's refusal, and "would delete" is printed only
#   when the real run would delete.
#
# WHAT A DELETE DOES:
#   A task's folder moves to the project's archive (archive/<project>/tasks/,
#   with a ledger row; archive.sh restores it, and archive.sh --help says
#   how) and its queue line moves to the archive's queue file, marked [x], so
#   a restored task needs reset.sh to run again. An unfinished task deleted
#   with --force is retired (## State WONT-DO) first. A delete that stopped
#   after the folder moved is finished by the same command run again. An
#   intake file is removed, not archived.
#
# KEY RESOLUTION:
#   The key is resolved against the project's tasks/ directory first, then
#   bugs/, priority/, and requirements/ (intake items).
#
# Thin adapter: parses arguments via operator_args.sh, resolves the project
# root via project_paths.sh, and delegates to delete_item in
# pgai_agent_kanban.ops.write (Python).  No mutation logic lives in this file.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_DELETE_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_DELETE_LIB_DIR="${_DELETE_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_DELETE_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_DELETE_LIB_DIR}/project_paths.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_DELETE_LIB_DIR}/pp_run_ops.sh"

# --- Declare accepted flags for this script ---
OPERATOR_VALID_FLAGS=(project key force dry-run help)

# --- Parse arguments ---
operator_args_parse "$@"

# --- Handle --help ---
if argparse_has help; then
    operator_args_render_help_for_flags "delete.sh" \
        "Delete a task or intake item by key, with a terminal-state safety guard." \
        OPERATOR_VALID_FLAGS \
        "" \
        "Guard: deletion is refused unless the item is in a terminal state:" \
        "DONE, WONT-DO or DUPLICATE (or the retired SUPERSEDED, read as WONT-DO)." \
        "Use --force to bypass the guard; an unfinished task is retired (WONT-DO) first." \
        "A deleted task moves to the project's archive, and archive.sh restores it" \
        "(archive.sh --help says how); a deleted intake file is removed, with no undo." \
        "Use --dry-run to preview: it applies the same guard and refusals as the" \
        "real run and removes nothing."
    exit 0
fi

# --- Reject any flag not in the declared vocabulary ---
operator_args_validate_known "delete.sh" OPERATOR_VALID_FLAGS || exit 1

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve project ---
_project_raw="$(operator_args_project)"
if [[ -z "${_project_raw}" ]]; then
    printf 'delete.sh: --project is required (or set $PGAI_PROJECT_NAME)\n' >&2
    exit 1
fi

# --- Resolve project name by exact match then unambiguous prefix ---
_project="$(pp_resolve_project_name "${_project_raw}")" || exit 1

# --- Validate --key (required) ---
_key="$(operator_args_get key)"
if [[ -z "${_key}" ]]; then
    printf 'delete.sh: --key is required\n' >&2
    exit 1
fi

# --- Resolve --force ---
_force="0"
if argparse_has force; then
    _force="1"
fi

# --- Resolve --dry-run ---
_dry_run=0
if argparse_has dry-run; then
    _dry_run=1
fi

# --- Resolve project root ---
_project_root="$(pp_project_root "${_project}")" || exit 1

# --- Dry-run mode: report what the real run would do, deleting nothing ---
if [[ "${_dry_run}" -eq 1 ]]; then
    # delete_item itself, in its dry-run mode: the same resolution and
    # terminal-state guard the real run applies, so a refusal here (its
    # stderr and exit code) is the real run's refusal, and the preview names
    # exactly the item the real run would delete. Prints type, path and
    # state, one per line, when the real run would delete.
    _preview_out=""
    _preview_rc=0
    _preview_out="$(pp_run_ops pgai_agent_kanban.ops delete_item \
        "${_project_root}" "${_key}" "${_force}" 1)" || _preview_rc=$?

    if [[ "${_preview_rc}" -ne 0 ]]; then
        if [[ "${_preview_rc}" -eq 3 ]]; then
            printf 'delete.sh (dry-run): item not found for key: %s\n' "${_key}" >&2
        fi
        exit "${_preview_rc}"
    fi

    _found_type="$(printf '%s\n' "${_preview_out}" | sed -n '1p')"
    _found_path="$(printf '%s\n' "${_preview_out}" | sed -n '2p')"
    _found_state="$(printf '%s\n' "${_preview_out}" | sed -n '3p')"

    printf 'delete.sh (dry-run): would delete %s: %s (state: %s)\n' \
        "${_found_type}" "${_found_path}" "${_found_state}"
    if [[ "${_force}" == "1" ]]; then
        printf 'delete.sh (dry-run): --force is set — guard would be bypassed\n'
    fi
    exit 0
fi

# --- Execute the operation via the Python library ---
# pp_run_ops pgai_agent_kanban.ops delete_item PROJECT_ROOT KEY [FORCE] [DRY_RUN]
# Exit codes: 0 success, 1 error, 2 guard refused, 3 not found, 4 filesystem error.
_rc=0
pp_run_ops pgai_agent_kanban.ops delete_item "${_project_root}" "${_key}" "${_force}" \
    || _rc=$?

case "${_rc}" in
    0)
        printf 'delete: item %s deleted\n' "${_key}"
        exit 0
        ;;
    1)
        # Argument/configuration error — stderr already printed by delete_item.
        exit 1
        ;;
    2)
        # Guard refused, or an ambiguous key (nothing deleted; every
        # candidate listed) — stderr already printed by delete_item.
        exit 2
        ;;
    3)
        # Item not found — stderr already printed by delete_item.
        exit 3
        ;;
    4)
        # Filesystem error — stderr already printed by delete_item.
        exit 4
        ;;
    *)
        printf 'delete.sh: unexpected return code from delete_item: %d\n' "${_rc}" >&2
        exit 1
        ;;
esac
