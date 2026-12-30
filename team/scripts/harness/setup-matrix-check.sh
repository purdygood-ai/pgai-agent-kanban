#!/usr/bin/env bash
# team/scripts/harness/setup-matrix-check.sh
#
# Installs the kanban from this checkout into a throwaway setup ("cell")
# per row of the setup matrix, runs the same short list of real commands
# in each, and reports one line per cell. No model call, no network call,
# no container engine: claude, codex, docker, podman and crontab resolve to
# stub tools inside each cell, and tmux to the host's tmux on a server
# socket inside the cell (never the invoking user's server). Nothing outside
# the cell's scratch folder is read or written by the commands a cell runs.
#
# Usage: setup-matrix-check.sh [--cell NAME]... [--keep] [--deep-verify]
#        setup-matrix-check.sh --help
#
#   --cell NAME     Run only this cell (repeatable). With no --cell every
#                   cell runs, in registry order.
#   --keep          Leave each cell's scratch folder in place and print its
#                   path ("KEPT <cell> <path>"). Without it every scratch
#                   folder is removed when the run ends.
#   --deep-verify   For each failing cell also print one deep-verify fail
#                   line (below).
#   --help, -h      Print this help and exit 0.
#
# Cells:
#   plain           defaults: install.sh with no options, then the probe list
#   space-in-root   home, kanban root and dev tree paths each hold a space;
#                   install-crontab.sh, then every job line of the crontab
#                   and of scripts/cron-suggested.txt must parse under
#                   /bin/sh -n -c with the full script path as its first word
#                   (a bad line fails as cron-job-line:<file>:<line>); then
#                   the probe list and a dashboard whose every pane armed
#   two-installs    a second install (--no-system-cron) in the same home and
#                   temp root, with a project of its own; the probe list on
#                   the first; a real cleanup.sh of each root leaves the
#                   other's project temp subtree, locks and task folders
#                   unchanged; the second's dashboard/kill.sh is refused for
#                   the first's session and leaves it when killing its own;
#                   why.sh run from each root's folder, no root exported,
#                   reports that install's project alone
#   root-option     no root variable exported and no shell-env; every probe
#                   that runs a script of the install is given
#                   --kanban-root <root>; output refusing an argument
#                   (unknown argument, unexpected positional argument and
#                   the like) fails the probe
#   foreign-cwd     every probe runs from a folder holding a decoy
#                   pgai_agent_kanban/__init__.py that raises on import; the
#                   decoy's message in a probe's output fails it
#   no-terminal     install.sh and every probe run under setsid with standard
#                   input closed (no controlling terminal, no pseudo-terminal;
#                   the dashboard probe's own terminal wrapper aside); the
#                   install log holds no line containing /dev/tty
#   cron-path       install-crontab.sh, then the crontab PATH= line rewritten
#                   without the stub folder (and any folder holding claude or
#                   codex); the probe list with provider-status.sh expected to
#                   exit 3, and its report must not say (ready)
#   old-python      after the install and the project probes, a python3 stub
#                   reporting 3.9.18 goes first on PATH; every verb the
#                   operator verb manifest's reader returns, wake.sh,
#                   overwatch-sweep.sh, cleanup/cleanup.sh and
#                   cleanup/cleanup_logs.sh must each exit non-zero with
#                   the python_version_guard.too_old error contract printed
#                   exactly once, no other error contract and no Traceback;
#                   every command runs and the cell log lists each result (a
#                   failing one is named as verb:<verb>, wake,
#                   overwatch-sweep, cleanup or cleanup-logs, its reason
#                   naming any other error key or a repeated refusal)
#   commented-settings  every key line of kanban.cfg and config/project.cfg_example
#                   gets a trailing ' # note', both saved with CRLF line ends;
#                   the probe list passes, then read_ini and the Python reader
#                   (the pgai_agent_kanban.lib.ini module's get command through
#                   pp_run_ops.sh, line and parsed reader)
#                   return the same value for every key of kanban.cfg, the
#                   template and the project's project.cfg (a differing key
#                   fails as setting:<file>:[<section>]<key>), and no provider
#                   dispatch carries the note as an argument (fails as
#                   dispatch-carries-no-note)
#   project-variants  three more projects beside the probe list's: one with
#                   push_to_remote = false, one with an empty branch_prefix,
#                   one whose remote is named upstream (no origin remote);
#                   for each, create-project.sh, init-project-git-repo.sh,
#                   cm/open-rc.sh, then cm/cancel-rc.sh --yes succeed, the RC
#                   branch is cut and removed where the project's settings
#                   put it, and no output of the upstream project's commands
#                   names origin (each probe is named <step>:<project>)
#   container-commands  a stub engine (docker, kept as files in the cell) with
#                   no image at first; container-up.sh --flavor <first
#                   declared flavor> --build makes exactly one build and one
#                   run call, the run mounting the cell's home, kanban root
#                   and temp root (a wrong count fails as
#                   engine-calls:container-up.sh); container-status.sh
#                   reports it running; container-shell.sh attaches;
#                   container-down.sh stops and removes it; container-up.sh
#                   refuses an image that is not a kanban image. Inside an
#                   agent wake (PGAI_AGENT_WAKE_ACTIVE=1) the container
#                   commands skip by design, so the cell prints a SKIPPED line
#   upgrade-from-public  the last public version (the last line of
#                   release-notes/PUBLISHED) installed from the tag the
#                   checkout holds for it (vX.Y.Z, else *_vX.Y.Z; extracted
#                   with git archive, the checkout left untouched), with one
#                   project and a crontab PATH= line leading with the
#                   old-python stub; then its scripts/upgrade.sh <VERSION of
#                   the checkout> --force --dev-tree <a tagged scratch
#                   repository of the checkout's tree> with the four agent and
#                   skill flags exits 0, VERSION is the new one, the PATH=
#                   line now leads with a 3.12+ python3 folder and every other
#                   crontab line is unchanged, the project's ship posture is
#                   unchanged, then the probe list. A missing tag fails as
#                   public-tag:<version>; a VERSION not newer than the last
#                   public version makes the cell SKIPPED
#
# Output (standard output):
#   PASS <cell>
#   FAIL <cell> :: <first failing probe> exit <code> :: <cell log>
#   SKIPPED <cell> :: <reason> :: <cell log>
#                   (a cell that does not run in this environment; counted
#                   neither passed nor failed, and the exit code ignores it)
#   DEEP-VERIFY-FAIL setup-matrix/<cell> :: <first failing probe> exit <code> :: <cell log>
#                   (only with --deep-verify, one per failing cell)
#   DEEP-VERIFY-PARTIAL setup-matrix/<cell> skipped: <reason>
#                   (only with --deep-verify, one per skipped cell)
#   setup-matrix-check: <N> cell(s), <P> passed, <F> failed[, <S> skipped]
#                   (", <S> skipped" only when a cell was skipped)
# A probe fails when its exit code is not the expected one, or when its
# output holds a line matching Traceback, 'unbound variable', 'command not
# found', 'No such file or directory' or /dev/tty; the cell log names the
# reason. A cell stops at its first failing probe.
#
# The probe list (lib/setup-matrix-probes.sh, which also tables each
# probe's expected exit code): install.sh; create-project.sh on a scratch
# repository with a scratch bare remote; init-project-git-repo.sh; intake.sh
# of one requirements file; one wake.sh --agent=pm up to the provider stub's
# dispatch (the claude stub's log must then hold exactly one dispatch call);
# why.sh, kanban-status.sh, provider-status.sh, install-agents.sh --list,
# install-skills.sh --list, code-graph.sh status, cost-report.sh,
# overwatch-sweep.sh; cleanup/cleanup.sh --dry-run, then cleanup/cleanup.sh;
# halt.sh, why.sh (HALTED), unhalt.sh, why.sh (not HALTED);
# dashboard/create.sh on a pseudo-terminal, then dashboard/kill.sh. Each
# probe's line in the cell log reads "=== probe <name> (expects exit <N>)",
# followed by its output and "--- exit <code>". A cell's teardown stops its
# tmux server ("cell-tmux:" in the cell log).
#
# Where things go:
#   cells    <temp root>/harness/setup-matrix-check/run.XXXXXX/cells/<cell>/
#            (the temp root is lib/temp.sh's pgai_temp_dir)
#   logs     $PGAI_DEEP_VERIFY_LOG_DIR/setup-matrix-<cell>.log when that is
#            set, else run.XXXXXX/logs/<cell>.log. A run with no failing
#            cell and no --keep removes run.XXXXXX and leaves the temp root
#            as it found it.
#
# Adding a cell: write lib/setup-matrix-cells-<group>.sh (the plain cell's
# file is the pattern), add it to SETUP_MATRIX_CELL_LIBS below, and list the
# cell under "Cells" above.
#
# Exit codes:
#   0  every cell run passed (or was skipped)
#   1  one or more cells failed
#   2  usage error: an unknown option or cell name (nothing was run)
#
# Environment:
#   PGAI_AGENT_KANBAN_TEMP_DIR      temp root for the run folder (lib/temp.sh)
#   PGAI_DEEP_VERIFY_LOG_DIR        folder for the cell logs (set by deep-verify.sh)
#   PGAI_SETUP_MATRIX_EXTRA_STUBS   test seam: a folder of executables copied
#                                   into every cell's stub folder after the
#                                   harness's own stubs

set -euo pipefail

# --- Self-locate: this checkout's harness/, scripts/lib/ and root ---
_SMC_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_SMC_LIB_DIR="$(cd "${_SMC_SCRIPT_DIR}/../lib" && pwd)"
SETUP_MATRIX_REPO_ROOT="$(cd "${_SMC_SCRIPT_DIR}/../../.." && pwd)"

# shellcheck source=../lib/error_contract.sh
source "${_SMC_LIB_DIR}/error_contract.sh"
# shellcheck source=lib/throwaway-root.sh
source "${_SMC_SCRIPT_DIR}/lib/throwaway-root.sh"
# shellcheck source=lib/setup-matrix-cell.sh
source "${_SMC_SCRIPT_DIR}/lib/setup-matrix-cell.sh"
# shellcheck source=lib/setup-matrix-probes.sh
source "${_SMC_SCRIPT_DIR}/lib/setup-matrix-probes.sh"

# The cell groups, in the order their cells run.
SETUP_MATRIX_CELL_LIBS=(
    setup-matrix-cells-plain.sh
    setup-matrix-cells-roots.sh
    setup-matrix-cells-invocation.sh
    setup-matrix-cells-interpreter.sh
    setup-matrix-cells-projects.sh
    setup-matrix-cells-upgrade.sh
)
for _smc_lib in "${SETUP_MATRIX_CELL_LIBS[@]}"; do
    # shellcheck source=/dev/null
    source "${_SMC_SCRIPT_DIR}/lib/${_smc_lib}"
done
unset _smc_lib

_smc_usage_refusal() {
    # BLOCK-WORTHY: invariant by design -- an option or cell name the
    # harness does not know is never guessed at. Nothing has run.
    pgai_emit_error_contract \
        "setup_matrix_check.usage" \
        "setup-matrix-check.sh: $1. It takes --cell NAME (repeatable; cells: $(setup_matrix_cell_names | paste -sd' ' -)), --keep, --deep-verify and --help. Nothing was run." \
        "bash ${_SMC_SCRIPT_DIR}/setup-matrix-check.sh --cell plain"
    # CENSUS-ANCHOR: setup-matrix-check-usage-01
    exit 2
}

# --- Arguments ---
SMC_CELLS=()
SMC_KEEP=0
SMC_DEEP_VERIFY=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --help | -h)
            sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'
            exit 0
            ;;
        --keep) SMC_KEEP=1 ;;
        --deep-verify) SMC_DEEP_VERIFY=1 ;;
        --cell | --cell=*)
            if [[ "$1" == --cell=* ]]; then
                _smc_name="${1#--cell=}"
            elif [[ $# -ge 2 ]]; then
                _smc_name="$2"
                shift
            else
                _smc_usage_refusal "--cell needs a cell name"
            fi
            setup_matrix_cell_function "$_smc_name" >/dev/null \
                || _smc_usage_refusal "there is no cell named '${_smc_name}'"
            [[ " ${SMC_CELLS[*]-} " == *" ${_smc_name} "* ]] || SMC_CELLS+=("$_smc_name")
            ;;
        *) _smc_usage_refusal "it does not take '$1'" ;;
    esac
    shift
done
[[ ${#SMC_CELLS[@]} -eq 0 ]] && mapfile -t SMC_CELLS < <(setup_matrix_cell_names)

# --- The run folder; the parents it creates are removed again with it ---
_smc_temp_root="$(pgai_temp_dir)"
_smc_new_parents=()
for _smc_parent in "${_smc_temp_root}/harness/setup-matrix-check" "${_smc_temp_root}/harness"; do
    [[ -d "$_smc_parent" ]] || _smc_new_parents+=("$_smc_parent")
done
SMC_RUN_DIR="$(harness_new_throwaway_root setup-matrix-check)"
SMC_LOG_DIR="${SMC_RUN_DIR}/logs"
if [[ -n "${PGAI_DEEP_VERIFY_LOG_DIR:-}" ]]; then
    SMC_LOG_DIR="${PGAI_DEEP_VERIFY_LOG_DIR%/}"
fi
mkdir -p "$SMC_LOG_DIR" "${SMC_RUN_DIR}/cells"
SETUP_MATRIX_HOST_PATH="$(_setup_matrix_host_path)"

SMC_FAILED=0
SMC_PASSED=0
SMC_SKIPPED=0

# Best effort throughout: the EXIT trap below runs it outside errexit and
# then exits with the code the run had already chosen, so no failing step
# here (a process gone before its kill, a folder that will not go) can
# replace the exit code the cells decided.
_smc_cleanup() {
    local cell
    for cell in "${SMC_RUN_DIR}/cells"/*; do
        if [[ -d "$cell" ]]; then
            setup_matrix_stop_cell_processes "$cell"
        fi
    done
    if [[ "$SMC_KEEP" == 1 ]]; then
        return 0
    fi
    rm -rf -- "${SMC_RUN_DIR}/cells"
    # A failing cell's log stays readable: the run folder outlives the run
    # only while it holds a log some FAIL line names.
    if [[ "$SMC_FAILED" -eq 0 || "$SMC_LOG_DIR" != "${SMC_RUN_DIR}/logs" ]]; then
        rm -rf -- "$SMC_RUN_DIR"
        local parent
        for parent in "${_smc_new_parents[@]+"${_smc_new_parents[@]}"}"; do
            rmdir -- "$parent" 2>/dev/null || true
        done
    fi
}
trap '_smc_exit=$?; _smc_cleanup || true; exit "$_smc_exit"' EXIT
trap 'exit 130' INT TERM

# --- One cell: build it, run its function, report ---
_smc_run_cell() {
    local name="$1" fn cell_dir log rc=0
    fn="$(setup_matrix_cell_function "$name")"
    cell_dir="${SMC_RUN_DIR}/cells/${name}"
    if [[ "$SMC_LOG_DIR" == "${SMC_RUN_DIR}/logs" ]]; then
        log="${SMC_LOG_DIR}/${name}.log"
    else
        log="${SMC_LOG_DIR}/setup-matrix-${name}.log"
    fi

    if setup_matrix_cell_begin "$name" "$cell_dir" "$log"; then
        setup_matrix_cell_record_env
        "$fn" || rc=$?
        setup_matrix_cell_end
    else
        rc=1
        SETUP_MATRIX_FAIL_PROBE="cell-setup"
        SETUP_MATRIX_FAIL_EXIT=1
    fi

    if [[ "$rc" -eq 0 && -n "${SETUP_MATRIX_SKIP_REASON:-}" ]]; then
        echo "SKIPPED ${name} :: ${SETUP_MATRIX_SKIP_REASON} :: ${log}"
        [[ "$SMC_DEEP_VERIFY" == 1 ]] && echo "DEEP-VERIFY-PARTIAL setup-matrix/${name} skipped: ${SETUP_MATRIX_SKIP_REASON}"
        SMC_SKIPPED=$((SMC_SKIPPED + 1))
    elif [[ "$rc" -eq 0 ]]; then
        echo "PASS ${name}"
        SMC_PASSED=$((SMC_PASSED + 1))
    else
        local probe="${SETUP_MATRIX_FAIL_PROBE:-${fn}}" code="${SETUP_MATRIX_FAIL_EXIT:-$rc}"
        echo "FAIL ${name} :: ${probe} exit ${code} :: ${log}"
        [[ "$SMC_DEEP_VERIFY" == 1 ]] && echo "DEEP-VERIFY-FAIL setup-matrix/${name} :: ${probe} exit ${code} :: ${log}"
        SMC_FAILED=$((SMC_FAILED + 1))
    fi
    [[ "$SMC_KEEP" == 1 ]] && echo "KEPT ${name} ${cell_dir}"
    return 0
}

for _smc_cell in "${SMC_CELLS[@]}"; do
    _smc_run_cell "$_smc_cell"
done

_smc_summary="setup-matrix-check: ${#SMC_CELLS[@]} cell(s), ${SMC_PASSED} passed, ${SMC_FAILED} failed"
[[ "$SMC_SKIPPED" -eq 0 ]] || _smc_summary+=", ${SMC_SKIPPED} skipped"
echo "$_smc_summary"
# The exit code says whether a cell failed: 1 with a FAIL line, else 0 (a
# skipped cell changes nothing).
_smc_exit=0
[[ "$SMC_FAILED" -eq 0 ]] || _smc_exit=1
exit "$_smc_exit"
