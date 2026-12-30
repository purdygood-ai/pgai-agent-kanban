#!/usr/bin/env bash
# team/scripts/halt-after.sh
# CLI wrapper: arm the HALT-AFTER soft-drain signal for a project.
#
# Usage: halt-after.sh [OPTIONS]
#   --project NAME    Project to arm (default: $PGAI_PROJECT_NAME)
#   --key TOKEN       Drain event token (default: rc)
#   --until vX.Y.Z    Arm the versioned rc:vX.Y.Z token directly (rc scope
#                      only). A leading 'v' is optional and normalised,
#                      matching defer.sh's --until handling.
#   --help, -h        Show help and exit
#
# Thin adapter: parses --project, --key, and --until via operator_args.sh,
# resolves the project root via project_paths.sh, and delegates the on-disk
# change to the Python halt_after function in pgai_agent_kanban.ops.write.
# No mutation logic lives in this file. The arm removes an rc-gate latch
# (HALT-AFTER.rc-gate) left with no HALT-AFTER beside it before writing, so
# a drain latched against a removed sentinel never promotes this arm.
#
# Provenance: a write that changes the sentinel also appends one record --
# time, op, path, entry, pid, parent (this script's command line), user --
# to ${KANBAN_ROOT}/logs/sentinel-writes.log, so the gated runners' sentinel
# check can tell this arm from a test leak. The sentinel's bytes, this
# script's output and its exit codes are unchanged; a record that cannot
# be written is one stderr warning, never a failure.
#
# HALT-AFTER semantics:
#   The HALT-AFTER file is evaluated by the Python halt_after module each
#   wake cycle.  When the drain condition for TOKEN is satisfied, the module
#   promotes the sentinel to a hard HALT.  The wake loop does NOT check
#   HALT-AFTER directly.
#
#   Supported tokens:
#     rc      — drain after current RC ships (default)
#     rc:vX.Y.Z — drain once a release at or past vX.Y.Z ships
#     pm, coder, writer, tester, cm
#             — drain only when no task of that role is WORKING, BACKLOG or
#               WAITING, and no PM task is WORKING, BACKLOG or WAITING (PM may
#               still be decomposing work into that role's queue)
#
#   Tokens are matched in any case. Any other token is refused by
#   ops.write.halt_after before the sentinel is touched (dual-channel
#   halt-after.token_invalid, exit 2): an existing HALT-AFTER keeps its
#   bytes and none is created.
#
#   --until vX.Y.Z writes the SAME versioned token drain.py's own in-flight
#   RC capture produces (rc:vX.Y.Z) -- it is not a second drain mode, just
#   a second way to fill in the one existing token. It only ever binds to
#   the rc scope: the five role tokens (pm/coder/writer/tester/cm) drain on
#   task state and have no version boundary for --until to name, so
#   combining --until with a --key naming one of them refuses rather than
#   silently ignoring one of the two flags.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_HALT_AFTER_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_HALT_AFTER_LIB_DIR="${_HALT_AFTER_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_HALT_AFTER_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_HALT_AFTER_LIB_DIR}/project_paths.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_HALT_AFTER_LIB_DIR}/pp_run_ops.sh"

# --- Source the dual-channel error-contract emitter ---
# shellcheck source=lib/error_contract.sh
source "${_HALT_AFTER_LIB_DIR}/error_contract.sh"

# --- Declare accepted flags for this script ---
OPERATOR_VALID_FLAGS=(project key until help)

# --- Parse arguments (--until is outside the canonical operator_args.sh
#     value-flag vocabulary, so it is added for this parse only) ---
operator_args_parse --extra-value-flags "until" "$@"

# --- Handle --help ---
# --key here takes a drain event token, not the shared built-in's arbitrary
# key, so this script supplies its own --key help line.
declare -A OPERATOR_FLAG_HELP=(
    [key]="  --key TOKEN        Drain event token: rc (default), rc:vX.Y.Z, pm, coder, writer, tester or cm; any other token is refused (exit 2)"
)
if argparse_has help; then
    operator_args_render_help_for_flags "halt-after.sh" \
        "Arm the HALT-AFTER soft-drain signal for a project." \
        OPERATOR_VALID_FLAGS \
        "" \
        "The --key flag sets the drain event token (default: rc)." \
        "Supported tokens: rc  rc:vX.Y.Z  pm  coder  writer  tester  cm (any case)" \
        "Any other token is refused (exit 2) and nothing is written." \
        "--until vX.Y.Z arms the versioned rc:vX.Y.Z token directly (rc scope only)."
    exit 0
fi

# --- Reject any flag not in the declared vocabulary ---
operator_args_validate_known "halt-after.sh" OPERATOR_VALID_FLAGS || exit 1

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- This script as installed under the resolved kanban root, shell-quoted,
#     so a remedy that names it runs as printed from any directory. Quoted
#     as Python's shlex.quote does (_pp_shell_quote), so the remedy is
#     byte-identical to the one POST /operations/halt-after builds. ---
_halt_after_cmd="$(_pp_shell_quote "${KANBAN_ROOT}/scripts/halt-after.sh")"

# --- Resolve the raw --until and --key values up front. The scope-mismatch
#     refusal immediately below applies whether or not a project was named,
#     so it must run before the project-required check that follows it. ---
_until_raw="$(operator_args_get until)"
_key_raw="$(operator_args_get key)"

# --- Refuse --until combined with any non-rc scope. "Given" is asked of the
#     parser, not read from the value: an empty --until is still a --until. ---
if argparse_has until && [[ -n "${_key_raw}" ]]; then
    _key_lower="${_key_raw,,}"
    if [[ "${_key_lower}" != "rc" ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): --until names a
        # release boundary; the five role tokens (pm/coder/writer/tester/cm)
        # drain on task state and have no version boundary for --until to
        # bind to. Honouring the flag here would mean either silently
        # ignoring --until or silently promoting the scope to rc, and both
        # reinterpret the operator's arm request instead of obeying it.
        # With a project named (--project, else $PGAI_PROJECT_NAME) both
        # remedy commands carry what the operator gave -- the project, the
        # key and the --until value as typed -- so each runs as printed.
        # With none, the message names both ways out and the remedy is the
        # key's own drain for the only registered project, else --help.
        _mismatch_project="$(operator_args_project)"
        _mismatch_message="halt-after.sh: --until targets a release boundary; scope '${_key_raw}' has none."
        if [[ -n "${_mismatch_project}" ]]; then
            _mismatch_project_arg="$(_pp_shell_quote "${_mismatch_project}")"
            _mismatch_remedy="Drop --until to arm the ${_key_raw} scope's own drain (${_halt_after_cmd} --project ${_mismatch_project_arg} --key $(_pp_shell_quote "${_key_raw}")), or drop --key ${_key_raw} to arm the versioned rc scope (${_halt_after_cmd} --project ${_mismatch_project_arg} --until $(_pp_shell_quote "${_until_raw}"))."
        else
            _mismatch_message+=" Drop --until to arm the ${_key_raw} scope's own drain, or drop --key ${_key_raw} to arm the versioned rc scope, and name the project.$(pp_registered_projects_note)"
            _mismatch_remedy="$(pp_remedy_project writes "" "${_halt_after_cmd}" --project '{project}' --key "$(_pp_shell_quote "${_key_raw}")")"
        fi
        pgai_emit_error_contract \
            "halt-after.until_scope_mismatch" \
            "${_mismatch_message}" \
            "${_mismatch_remedy}"
        # CENSUS-ANCHOR: halt-after-until-scope-mismatch-01
        exit 1
    fi
fi

# --- Resolve project ---
_project_raw="$(operator_args_project)"
if [[ -z "${_project_raw}" ]]; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): the HALT-AFTER sentinel,
    # its drain evaluation, and its promotion audit trail are always
    # per-project -- arming with no project named has no location to write
    # to, an invariant-by-design stop rather than a judgement call.
    pgai_emit_error_contract \
        "halt-after.project_required" \
        "halt-after.sh: no project named -- the HALT-AFTER sentinel is always per-project. Pass --project or set \$PGAI_PROJECT_NAME.$(pp_registered_projects_note)" \
        "$(pp_remedy_project writes "" "${_halt_after_cmd}" --project '{project}')"
    # CENSUS-ANCHOR: halt-after-project-required-01
    exit 1
fi

# --- Validate a supplied --until value at write time, the earlier of the
#     two validation points: a malformed target is refused before it ever
#     reaches disk. Normalise an optional leading 'v'/'V', matching
#     defer.sh. A --until given with an empty value is malformed, never
#     read as no --until. ---
_until_normalised=""
if argparse_has until; then
    _until_normalised="${_until_raw#v}"
    _until_normalised="${_until_normalised#V}"
    _until_normalised="v${_until_normalised}"
    if ! [[ "${_until_normalised}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): the same invariant
        # defer.sh's write-time --until check enforces -- a malformed
        # version is refused rather than resolved to a guessed one.
        pgai_emit_error_contract \
            "halt-after.until_malformed" \
            "halt-after.sh: --until value '${_until_raw}' is not well-formed semver (expected vX.Y.Z)." \
            "Re-run with a well-formed version, e.g. --until v1.2.3."
        # CENSUS-ANCHOR: halt-after-until-malformed-01
        exit 1
    fi
fi

# --- Resolve project name by exact match then unambiguous prefix ---
_project="$(pp_resolve_project_name "${_project_raw}")" || exit 1

# --- Resolve drain token: a validated --until writes the versioned rc
#     token, byte-identical to drain.py's own in-flight-RC capture;
#     otherwise fall back to --key (default: rc), unchanged from before
#     --until existed. ---
if [[ -n "${_until_normalised}" ]]; then
    _token="rc:${_until_normalised}"
else
    _token="${_key_raw:-rc}"
fi

# --- Resolve project root path ---
_project_root="$(pp_project_root "${_project}")" || exit 1

# --- The python3 check, on its own ahead of the arm: a python3 older than
#     3.12 gets the guard's python_version_guard.too_old refusal as the only
#     error, never this script's own failure line below. ---
if ! pp_python_check pgai_agent_kanban.ops; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): the arm runs in package
    # Python this python3 cannot run; the guard printed its dual-channel
    # refusal and no HALT-AFTER was written.
    # CENSUS-ANCHOR: halt-after-python-too-old-01
    exit 1
fi

# --- Render the token for the arm confirmation through the one shared
#     "until vX.Y.Z" definition (pgai_agent_kanban.halt_after.token.
#     describe_token) rather than composing the phrase locally -- why.sh
#     --details' posture section (pgai_agent_kanban.ops.verdict) calls the
#     same function. Falls back to the raw token when PYTHONPATH cannot be
#     resolved (never blocks the arm itself on a describe-only failure). ---
_halt_after_describe_token() {
    local token="$1"
    pp_run_ops pgai_agent_kanban.halt_after.describe describe "${token}" 2>/dev/null || printf '%s' "${token}"
}

# --- Execute the operation via Python library. Exit 2 is the unsupported-
#     token refusal, already printed dual-channel by ops.write.halt_after
#     and passed through unchanged; any other failure exits 1. ---
_arm_rc=0
pp_run_ops pgai_agent_kanban.ops halt_after "${_project_root}" "${_token}" || _arm_rc=$?
if [[ "${_arm_rc}" -eq 0 ]]; then
    _described="$(_halt_after_describe_token "${_token}")"
    if [[ "${_described}" != "${_token}" ]]; then
        printf 'halt-after: HALT-AFTER signal armed for project %s (token: %s, %s, path: %s/HALT-AFTER)\n' \
            "${_project}" "${_token}" "${_described}" "${_project_root}"
    else
        printf 'halt-after: HALT-AFTER signal armed for project %s (token: %s, path: %s/HALT-AFTER)\n' \
            "${_project}" "${_token}" "${_project_root}"
    fi
    exit 0
elif [[ "${_arm_rc}" -eq 2 ]]; then
    exit 2
else
    printf 'halt-after: failed to arm HALT-AFTER signal for project %s\n' "${_project}" >&2
    exit 1
fi
