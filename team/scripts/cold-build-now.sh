#!/usr/bin/env bash
# team/scripts/cold-build-now.sh
# Narrow operator verb: run the cold-build lane on demand, outside any RC
# (pre-upgrade checks, "upstream just changed, did our images survive it"
# days).
#
# A thin, named alias for deep-verify.sh: it takes --project NAME and the
# container options --image NAME (repeatable; --image all) and
# --operator-approved, and runs
#     deep-verify.sh --project NAME -- [--operator-approved] [--image NAME...]
# so the options reach the project's deep-verify hook after the bare --. The
# kanban's own hook (harness/deep-verify-hook.sh) runs the setup matrix
# first, then reads them and runs the cold-build lane; deep-verify.sh runs the
# hook, records the verdict in the project's ledger and files one bug per
# failed check. Nothing of the lane,
# the container-tier gate, the verdict or the ledger is implemented here.
#
# Usage: cold-build-now.sh --project <name> [--image <name|all>]... [--operator-approved] [--help|-h]
#
# Operator-only through the hook: without PGAI_CONTAINER_TIER=1 or
# --operator-approved, or from inside an agent wake, the kanban's hook runs
# no lane and the run is recorded partial -- or failed when a setup-matrix
# cell failed (the matrix runs first, on every run).
#
# Exit codes: deep-verify.sh's own --
#   0  = verdict passed or partial, or no hook configured or the hook was
#        skipped (no record written)
#   1  = verdict failed or timed-out (one bug per failed check filed or
#        cited), or the record could not be written, or refused (for
#        example --project did not resolve to a registered project)
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)

set -euo pipefail
# --- Bootstrap: self-locate → source shell-env → fail loud ---
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_CBN_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_CBN_LIB_DIR="${_CBN_SCRIPT_DIR}/lib"

# --- Source the container-tier flag handling (--image, --operator-approved
# are passed after -- to deep-verify.sh, whose hook owns the gate) ---
# shellcheck source=lib/container_tier.sh
source "${_CBN_LIB_DIR}/container_tier.sh"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_CBN_LIB_DIR}/operator_args.sh"

# --- Declare accepted flags for this script (the container options are taken
# out first and handed to deep-verify.sh after a bare --). ---
OPERATOR_VALID_FLAGS=(project help)

# --- Parse arguments (container-tier flags separated out first) ---
container_tier_take_args "$@"
operator_args_parse ${CONTAINER_TIER_REST_ARGS[@]+"${CONTAINER_TIER_REST_ARGS[@]}"}

# --- Handle --help ---
if argparse_has help; then
    operator_args_render_help_for_flags "cold-build-now.sh" \
        "Run the cold-build lane on demand, outside any RC." \
        OPERATOR_VALID_FLAGS \
        "  --image NAME       Passed to the project's deep-verify hook (repeatable): a" \
        "                     flavor declared in team/config/container-images.txt," \
        "                     any other docker/<flavor>/Dockerfile named explicitly," \
        "                     or all (the declared images only). Default: kanban.cfg" \
        "                     [release] container_images." \
        "  --operator-approved  Passed to the hook: operator authorization, same as" \
        "                     PGAI_CONTAINER_TIER=1." \
        "" \
        "A named alias for deep-verify.sh: it passes --project NAME on, with" \
        "--image and --operator-approved after a bare --, so they reach the" \
        "project's deep-verify hook. The kanban's own hook" \
        "(harness/deep-verify-hook.sh) runs the setup matrix first, then the" \
        "cold-build lane for the images named; deep-verify.sh records the verdict in" \
        "\$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md and files one bug per" \
        "failed check. With no hook for the project nothing runs (exit 0)." \
        "" \
        "Operator-only: without PGAI_CONTAINER_TIER=1 or --operator-approved, or" \
        "from inside an agent wake, the kanban's hook runs no lane and the run is" \
        "recorded partial -- or failed when a setup-matrix cell failed, since the" \
        "matrix runs first on every run. Operator form, e.g.:" \
        "  PGAI_CONTAINER_TIER=1 scripts/cold-build-now.sh --project pgai-agent-kanban --image all" \
        "" \
        "Exit codes: deep-verify.sh's own -- 0 = verdict passed or partial, or no" \
        "hook configured or the hook skipped (no record); 1 = verdict failed or" \
        "timed-out (a bug per failed check filed or cited), the record could not" \
        "be written, or refused (e.g. --project not a registered project)."
    exit 0
fi

# --- Reject any flag not in the declared vocabulary ---
operator_args_validate_known "cold-build-now.sh" OPERATOR_VALID_FLAGS || exit 1

# --- Resolve --project (required; delegated script re-validates and
# re-resolves it independently -- no project-registration logic is
# duplicated here). ---
_cbn_project="$(operator_args_get project)"
if [[ -z "${_cbn_project}" ]]; then
    printf 'cold-build-now.sh: --project is required (or set $PGAI_PROJECT_NAME)\n' >&2
    exit 1
fi

# --- Delegate the hook run, the verdict, the ledger record and the bugs to
# deep-verify.sh -- one implementation, two entry points. The container
# options go after the bare -- that hands them to the project's hook. ---
_cbn_hook_args=()
[[ ${#CONTAINER_TIER_PASSTHROUGH_ARGS[@]} -gt 0 ]] && _cbn_hook_args=(-- "${CONTAINER_TIER_PASSTHROUGH_ARGS[@]}")
exec bash "${_CBN_SCRIPT_DIR}/deep-verify.sh" --project "${_cbn_project}" \
    ${_cbn_hook_args[@]+"${_cbn_hook_args[@]}"}
