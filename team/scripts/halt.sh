#!/usr/bin/env bash
# team/scripts/halt.sh
# CLI wrapper: create the HALT signal for a project.
#
# Usage: halt.sh [OPTIONS]
#   --project NAME    Project to halt (default: $PGAI_PROJECT_NAME)
#   --help, -h        Show help and exit
#
# Thin adapter: parses --project via operator_args.sh, resolves the project
# root via project_paths.sh, and delegates the on-disk change to the Python
# halt function in pgai_agent_kanban.ops.write.  No mutation logic lives here.
#
# Output: one line saying what happened -- the HALT was set; the project was
# already halted by the chain and the operator's stop is now recorded on
# that HALT (OVERWATCH leaves it in place until unhalt.sh); or the project
# was already halted by the operator and nothing changed.  Exit 0 for all
# three.
#
# Provenance: a write that changes the sentinel also appends one record --
# time, op, path, entry, pid, parent (this script's command line), user --
# to ${KANBAN_ROOT}/logs/sentinel-writes.log, so the gated runners' sentinel
# check can tell this arm from a test leak. The sentinel's bytes, this
# script's output and its exit codes are unchanged; a record that cannot
# be written is one stderr warning, never a failure.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_HALT_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_HALT_LIB_DIR="${_HALT_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_HALT_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_HALT_LIB_DIR}/project_paths.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_HALT_LIB_DIR}/pp_run_ops.sh"

# --- Declare accepted flags for this script ---
OPERATOR_VALID_FLAGS=(project help)

# --- Parse arguments ---
operator_args_parse "$@"

# --- The help block: printed by --help, and on stderr after an unknown flag ---
_halt_help() {
    operator_args_render_help_for_flags "halt.sh" \
        "Create the HALT signal for a project, stopping the wake loop cleanly." \
        OPERATOR_VALID_FLAGS
}

# --- Handle --help ---
if argparse_has help; then
    _halt_help
    exit 0
fi

# --- Reject any flag not in the declared vocabulary: the flag, then the
#     usage; nothing is halted ---
if ! operator_args_validate_known "halt.sh" OPERATOR_VALID_FLAGS; then
    printf '\n' >&2
    _halt_help >&2
    exit 1
fi

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve project ---
_project_raw="$(operator_args_project)"
if [[ -z "${_project_raw}" ]]; then
    printf 'halt.sh: --project is required (or set $PGAI_PROJECT_NAME)\n' >&2
    exit 1
fi

# --- Resolve project name by exact match then unambiguous prefix ---
_project="$(pp_resolve_project_name "${_project_raw}")" || exit 1

# --- Resolve project root path ---
_project_root="$(pp_project_root "${_project}")" || exit 1

# --- The python3 check, on its own ahead of the halt: a python3 older than
#     3.12 gets the guard's python_version_guard.too_old refusal as the only
#     error, never this script's own failure line below. ---
if ! pp_python_check pgai_agent_kanban.ops; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): the halt runs in package
    # Python this python3 cannot run; the guard printed its dual-channel
    # refusal and no HALT was written.
    # CENSUS-ANCHOR: halt-python-too-old-01
    exit 1
fi

# --- Execute the operation via Python library ---
# halt() is idempotent and decides the outcome itself: it creates a HALT,
# marks a HALT the chain wrote as the operator's (so OVERWATCH never
# clears it), or leaves the operator's own HALT unchanged. The CLI shim
# prints the one narration line for that outcome on stdout.
if _narration="$(pp_run_ops pgai_agent_kanban.ops halt "${_project_root}")"; then
    printf '%s\n' "${_narration}"
    exit 0
else
    printf 'halt: failed to set HALT signal for project %s\n' "${_project}" >&2
    exit 1
fi
