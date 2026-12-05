#!/usr/bin/env bash
# team/scripts/harness/deep-verify-hook.sh
#
# The kanban's own deep-verify hook. Every run it first runs the setup
# matrix (harness/setup-matrix-check.sh --deep-verify) of the tree it lives
# in, then the cold-build lane (team/scripts/run-cold-build-tests.sh) of that
# tree, and reports both as deep-verify result lines. The matrix starts no
# container and needs no authorization; the lane is the operator-only
# container tier. deep-verify.sh runs a project's hook with the commit under
# test as working directory, and the kanban's repository carries the in-repo
# hook .pgai/hooks/deep-verify.sh, which runs this file of that checkout with
# every argument unchanged. A project whose dev tree is the kanban's source
# connects to this file by setting allow_in_repo_hooks = true under [hooks]
# in its project.cfg; it needs no kanban-side hook file. It runs it with its
# options after a bare --:
#
#   scripts/deep-verify.sh --project <name>                     (the matrix alone)
#   scripts/deep-verify.sh --project <name> -- --cell plain     (one cell)
#   PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --project <name> -- --image all
#
# Usage: deep-verify-hook.sh [--cell NAME]... [--no-matrix]
#                            [--image NAME]... [--image all] [--operator-approved]
#        deep-verify-hook.sh --help
#
#   --cell NAME          Run only this setup-matrix cell (repeatable; the
#                        names are setup-matrix-check.sh's). The run is
#                        partial for the matrix.
#   --no-matrix          Leave the setup matrix out. The run is partial for
#                        the matrix.
#   --image NAME         Build image NAME (repeatable; a comma-separated list
#                        is accepted): a flavor team/config/container-images.txt
#                        declares, or any other docker/<flavor>/Dockerfile
#                        named explicitly.
#   --image all          Build every declared image.
#   --operator-approved  Operator authorization, same as PGAI_CONTAINER_TIER=1.
#
# The setup matrix runs first, before the container tier's authorization
# gate, with --deep-verify and each --cell given; its output (one line per
# cell, its fail and partial lines, its summary) is passed through to
# standard output. A cell name the matrix does not know is refused there
# (exit 2) before anything runs.
#
# With no --image, kanban.cfg [release] container_images is the selection.
# A name neither declared nor a docker/<flavor>/Dockerfile is refused (exit
# 3) before the lane runs. Authorization, image selection and the refusal
# are team/scripts/lib/container_tier.sh's.
#
# Result lines (standard output, read by deep-verify.sh):
#   DEEP-VERIFY-FAIL setup-matrix/<cell> :: <first failing probe> exit <code> :: <cell log>
#       One per failing matrix cell (the matrix's own line, passed through).
#   DEEP-VERIFY-PARTIAL setup-matrix/<cell> skipped: <reason>
#       One per matrix cell that does not run in this environment.
#   DEEP-VERIFY-FAIL setup-matrix :: <reason> :: <log>
#       The matrix exited non-zero without a fail line of its own.
#   DEEP-VERIFY-PARTIAL matrix: <reason>
#       --cell ran only some cells, or --no-matrix left the matrix out.
#   DEEP-VERIFY-PARTIAL container tier not authorized
#       PGAI_CONTAINER_TIER=1 is not set and --operator-approved was not
#       given, or this is an agent wake. The lane does not run and no engine
#       is called; the tier's SKIPPED line follows.
#   DEEP-VERIFY-PARTIAL no image selected
#       No --image and an empty kanban.cfg [release] container_images. The
#       lane does not run; the available images are listed.
#   DEEP-VERIFY-NOTE <engine>/<flavor>: built | failed at step: <step>
#       One per engine and flavor pair the lane reached, plus
#       "DEEP-VERIFY-NOTE skipped: <reason>" per reason a pair was skipped.
#   DEEP-VERIFY-FAIL cold-build/<engine>/<flavor> :: failed at step: <step> :: <log>
#       One per pair that failed to build.
#   DEEP-VERIFY-FAIL cold-test/<test id> :: <reason> :: <log>
#       One per failing cold test; the test id is pytest's node id without
#       tests/cold/, with :: written as /.
#   DEEP-VERIFY-PARTIAL <reason>
#       A reason of the host kept the lane from trying something: an engine
#       absent, a registry unreachable, pytest missing. Never a fail line.
# The lane's translation is pgai_agent_kanban.deep_verify.classify
# (cold_lane_result_lines, its CLI's --result-lines mode). The lane's own
# output goes to standard error and to <log>: cold-build-lane.log in
# PGAI_DEEP_VERIFY_LOG_DIR when deep-verify.sh set it, else a temp file. The
# matrix writes its cell logs there too (setup-matrix-<cell>.log), and its
# standard output is kept beside them as setup-matrix.log.
#
# Exit codes:
#   0  no fail line printed (passed or partial)
#   1  one or more fail lines printed, by the matrix or the lane
#   2  an argument this hook, or the matrix, does not take (nothing run)
#   3  refused: an image name neither declared nor a docker/<flavor>/Dockerfile
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH     — kanban root whose kanban.cfg holds
#                                     [release] container_images; when unset,
#                                     PGAI_KANBAN_ROOT (set by deep-verify.sh)
#   PGAI_DEEP_VERIFY_LOG_DIR        — the run's log folder (set by deep-verify.sh)
#   PGAI_DEEP_VERIFY_COLD_LANE_CMD  — the lane command, run with bash (default:
#                                     run-cold-build-tests.sh beside this
#                                     folder); a test seam that stands in a
#                                     stub lane for the real one
#   PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD — the matrix command, run with bash
#                                     (default: setup-matrix-check.sh in this
#                                     folder); a test seam that stands in a
#                                     stub matrix for the real one

set -euo pipefail

# --- Self-locate: this tree's harness/, scripts/lib/ and repository root ---
_DVH_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_DVH_SCRIPTS_DIR="$(cd "${_DVH_SCRIPT_DIR}/.." && pwd)"
_DVH_LIB_DIR="${_DVH_SCRIPTS_DIR}/lib"
_DVH_REPO_ROOT="$(cd "${_DVH_SCRIPTS_DIR}/../.." && pwd)"

# --- The kanban root deep-verify.sh hands every hook, under the name the
# container tier reads kanban.cfg from ---
if [[ -z "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" && -n "${PGAI_KANBAN_ROOT:-}" ]]; then
    export PGAI_AGENT_KANBAN_ROOT_PATH="${PGAI_KANBAN_ROOT}"
fi

# shellcheck source=../lib/error_contract.sh
source "${_DVH_LIB_DIR}/error_contract.sh"
# shellcheck source=../lib/pp_run_ops.sh
source "${_DVH_LIB_DIR}/pp_run_ops.sh"
# shellcheck source=../lib/temp.sh
source "${_DVH_LIB_DIR}/temp.sh"
# shellcheck source=../lib/container_tier.sh
source "${_DVH_LIB_DIR}/container_tier.sh"

# _dvh_usage_refusal <message>: refuses an argument this hook does not take
# (exit 2), naming every option it does take.
_dvh_usage_refusal() {
    # BLOCK-WORTHY: invariant by design -- the hook takes only --cell,
    # --no-matrix, --image and --operator-approved, and a word it does not
    # know is never guessed at. Nothing has run; the exit is reported by
    # deep-verify.sh as the failed check "hook".
    pgai_emit_error_contract \
        "deep_verify_hook.unknown_argument" \
        "deep-verify-hook.sh $1: it takes --cell NAME (repeatable), --no-matrix, --image NAME (repeatable), --image all and --operator-approved. Nothing was run." \
        "PGAI_CONTAINER_TIER=1 bash ${_DVH_SCRIPT_DIR}/deep-verify-hook.sh --image all"
    # CENSUS-ANCHOR: deep-verify-hook-01
    exit 2
}

_DVH_ORIG_ARGS=("$@")
container_tier_take_args "$@"
set -- ${CONTAINER_TIER_REST_ARGS[@]+"${CONTAINER_TIER_REST_ARGS[@]}"}

_dvh_matrix=1
_dvh_cells=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --help | -h)
            sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'
            exit 0
            ;;
        --no-matrix)
            _dvh_matrix=0
            ;;
        --cell=*)
            [[ -n "${1#--cell=}" ]] || _dvh_usage_refusal "was given --cell with no cell name"
            _dvh_cells+=("${1#--cell=}")
            ;;
        --cell)
            [[ $# -ge 2 && -n "$2" ]] || _dvh_usage_refusal "was given --cell with no cell name"
            _dvh_cells+=("$2")
            shift
            ;;
        *)
            _dvh_usage_refusal "does not take '$1'"
            ;;
    esac
    shift
done

# --- The setup matrix: before the container tier's gate, on every run, with
# no authorization (it starts no container). Its standard output is passed
# through and kept, so its fail lines reach deep-verify.sh and decide the
# exit code; a run it did not finish cleanly becomes one fail line. ---
_dvh_matrix_failed=0

# Any exit 0 after a failing matrix -- the container tier's SKIPPED and
# "no image selected" paths exit from inside container_tier.sh -- is an
# exit 1: a fail line was printed.
_dvh_exit_for_matrix() {
    local rc=$?
    if [[ "${rc}" -eq 0 && "${_dvh_matrix_failed}" -eq 1 ]]; then
        rc=1
        exit "${rc}"
    fi
    return "${rc}"
}
# shellcheck source=../lib/exit_trap.sh
source "${_DVH_LIB_DIR}/exit_trap.sh"
exit_trap_add _dvh_exit_for_matrix

if [[ "${_dvh_matrix}" -eq 1 ]]; then
    _dvh_matrix_cmd="${PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD:-${_DVH_SCRIPT_DIR}/setup-matrix-check.sh}"
    _dvh_matrix_args=(--deep-verify)
    for _dvh_cell in ${_dvh_cells[@]+"${_dvh_cells[@]}"}; do
        _dvh_matrix_args+=(--cell "${_dvh_cell}")
    done
    unset _dvh_cell

    _dvh_matrix_log=""
    if [[ -n "${PGAI_DEEP_VERIFY_LOG_DIR:-}" ]] && mkdir -p "${PGAI_DEEP_VERIFY_LOG_DIR}" 2>/dev/null; then
        _dvh_matrix_log="${PGAI_DEEP_VERIFY_LOG_DIR%/}/setup-matrix.log"
        : >"${_dvh_matrix_log}" 2>/dev/null || _dvh_matrix_log=""
    fi
    [[ -z "${_dvh_matrix_log}" ]] && _dvh_matrix_log="$(pgai_mktemp deep_verify_setup_matrix)"

    echo "deep-verify-hook: running the setup matrix (${_dvh_cells[*]:-every cell}; tree ${_DVH_REPO_ROOT}); output in ${_dvh_matrix_log}"
    set +e
    bash "${_dvh_matrix_cmd}" "${_dvh_matrix_args[@]}" | tee "${_dvh_matrix_log}"
    _dvh_matrix_exit="${PIPESTATUS[0]}"
    set -e
    echo "deep-verify-hook: the setup matrix exited ${_dvh_matrix_exit}"

    if [[ "${_dvh_matrix_exit}" -eq 2 ]]; then
        # The matrix refused its arguments (a cell name it does not know)
        # and ran nothing; its own refusal (census anchor
        # setup-matrix-check-usage-01) is on standard error, and its exit
        # code is this hook's.
        exit "${_dvh_matrix_exit}"
    fi
    if grep -q '^DEEP-VERIFY-FAIL' "${_dvh_matrix_log}"; then
        _dvh_matrix_failed=1
    elif [[ "${_dvh_matrix_exit}" -ne 0 ]]; then
        _dvh_last="$(grep -v '^[[:space:]]*$' "${_dvh_matrix_log}" | tail -n 1 || true)"
        echo "DEEP-VERIFY-FAIL setup-matrix :: setup-matrix-check.sh exited ${_dvh_matrix_exit} with no fail line; last output line: ${_dvh_last:-(none)} :: ${_dvh_matrix_log}"
        _dvh_matrix_failed=1
        unset _dvh_last
    fi
    if [[ ${#_dvh_cells[@]} -gt 0 ]]; then
        echo "DEEP-VERIFY-PARTIAL matrix: only ${_dvh_cells[*]} ran (--cell)"
    fi
else
    echo "DEEP-VERIFY-PARTIAL matrix: not run (--no-matrix)"
fi

# --- Operator-only gate: an unauthorized call or an agent wake prints a
# partial line and stops before the lane or any engine; the tier prints its
# SKIPPED line and exits 0, which _dvh_exit_for_matrix turns into exit 1 when
# a matrix cell failed. The run is recorded partial, or failed when a
# setup-matrix cell failed. ---
if ! container_tier_authorized; then
    echo "DEEP-VERIFY-PARTIAL container tier not authorized"
fi
container_tier_require_operator "${BASH_SOURCE[0]}" ${_DVH_ORIG_ARGS[@]+"${_DVH_ORIG_ARGS[@]}"}

# --- Image selection. Nothing selected (no --image, no inherited
# selection, an empty kanban.cfg default) prints a partial line; the tier
# lists the images and exits 0 (exit 1 after a failed matrix cell), so the
# run is recorded partial, or failed when a setup-matrix cell failed. An
# undeclared name is refused there (exit 3). ---
CONTAINER_TIER_DOCKER_DIR="${_DVH_REPO_ROOT}/docker"
if [[ ${#CONTAINER_TIER_IMAGE_REQUEST[@]} -eq 0 && -z "${PGAI_CONTAINER_IMAGES:-}" ]]; then
    _dvh_default="$(_container_tier_cfg_default)"
    if [[ -z "${_dvh_default//[[:space:],]/}" ]]; then
        echo "DEEP-VERIFY-PARTIAL no image selected"
    fi
    unset _dvh_default
fi
container_tier_select_images "${BASH_SOURCE[0]}" ${_DVH_ORIG_ARGS[@]+"${_DVH_ORIG_ARGS[@]}"}
_dvh_lane_args=()
for _dvh_image in "${CONTAINER_TIER_IMAGES[@]}"; do
    _dvh_lane_args+=(--image "${_dvh_image}")
done
unset _dvh_image

# --- The lane builds this tree, whatever tree the caller named ---
export PGAI_DEV_TREE_PATH="${_DVH_REPO_ROOT}"

# --- Where the lane's output is kept: the run's log folder, else a temp file ---
_dvh_log=""
if [[ -n "${PGAI_DEEP_VERIFY_LOG_DIR:-}" ]] && mkdir -p "${PGAI_DEEP_VERIFY_LOG_DIR}" 2>/dev/null; then
    _dvh_log="${PGAI_DEEP_VERIFY_LOG_DIR%/}/cold-build-lane.log"
    : >"${_dvh_log}" 2>/dev/null || _dvh_log=""
fi
[[ -z "${_dvh_log}" ]] && _dvh_log="$(pgai_mktemp deep_verify_cold_lane)"

docker_use_session_begin "deep-verify-hook.sh" "$(IFS=,; echo "${CONTAINER_TIER_IMAGES[*]}")"

# --- Run the lane; its output goes to the log and, live, to stderr ---
_dvh_lane_cmd="${PGAI_DEEP_VERIFY_COLD_LANE_CMD:-${_DVH_SCRIPTS_DIR}/run-cold-build-tests.sh}"
echo "deep-verify-hook: running the cold-build lane for ${CONTAINER_TIER_IMAGES[*]} (tree ${_DVH_REPO_ROOT}); output in ${_dvh_log}"
set +e
bash "${_dvh_lane_cmd}" "${_dvh_lane_args[@]}" 2>&1 | tee "${_dvh_log}" >&2
_dvh_lane_exit="${PIPESTATUS[0]}"
set -e
echo "deep-verify-hook: the cold-build lane exited ${_dvh_lane_exit}"

# --- Translate the lane's outcome into result lines ---
_dvh_lines="$(pp_run_ops pgai_agent_kanban.deep_verify.classify --result-lines \
    "${_dvh_lane_exit}" "${_dvh_log}" "${_dvh_log}")"
[[ -n "${_dvh_lines}" ]] && printf '%s\n' "${_dvh_lines}"

# --- The exit code says whether a check failed: 1 with a fail line (the
# matrix's or the lane's), else 0 ---
_dvh_exit=0
grep -q '^DEEP-VERIFY-FAIL' <<<"${_dvh_lines}" && _dvh_exit=1
[[ "${_dvh_matrix_failed}" -eq 1 ]] && _dvh_exit=1
exit "${_dvh_exit}"
