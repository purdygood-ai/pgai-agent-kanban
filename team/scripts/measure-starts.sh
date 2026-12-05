#!/usr/bin/env bash
# measure-starts.sh -- count what one wake batch or one dashboard pane starts.
#
# Runs the command once under `strace -f` and prints the process starts
# (forks and clones that made a process; threads are not counted), every
# program started (each successful execve, by name) with its count, and the
# Python starts (execves of python3) grouped by the module or script each
# ran.
#
# USAGE:
#   measure-starts.sh --kanban-root DIR --batch ROLE PROJECT [options]
#   measure-starts.sh --kanban-root DIR --pane WINDOW.PANE [options]
#
# TARGETS (exactly one):
#   --batch ROLE PROJECT  One batch of scripts/wake/claude.sh --agent=ROLE for
#                         PROJECT alone (PGAI_WAKE_BATCH_PROJECT), the way
#                         wake-batch.sh starts it. With DIR/HALT present it
#                         is a halted batch: it loads the start-up path and
#                         exits at the HALT test.
#   --pane WINDOW.PANE    One run of that pane's standalone command from the
#                         dashboard window census
#                         (config/dashboard_windows.census). WINDOW is the
#                         tmux window index or its name (1 or operator), PANE
#                         the pane index (1.3). The operator window (1) and
#                         the drill window (14) are listed under two variants
#                         each; WINDOW.PANE always takes the first variant in
#                         census order (operator: merged, drill-N: release)
#                         unless --variant names the other. A pane the census
#                         does not list, or one whose command is N/A (an
#                         interactive shell), is refused (exit 2).
#
# OPTIONS:
#   --kanban-root DIR     The kanban root the command runs against (required).
#                         Use a throwaway root, never a live install: a batch
#                         writes its log and ledgers under DIR.
#   --variant NAME        With --pane: the census variant (merged or split
#                         for the operator window, release or document for
#                         the drill window).
#   --project NAME        With --pane: the project a drill pane renders (its
#                         census command's <name>).
#   --scripts-dir DIR     The scripts directory whose wake/claude.sh or
#                         dashboard/ script is run. Default: the one this
#                         script is in. Point it at another tree's
#                         team/scripts to measure that tree.
#   --timeout SECONDS     End the run after SECONDS (default 300); the report
#                         then says "timed out" and counts up to that point.
#   --json                Print one JSON object instead of the text report.
#   --show-output         Pass the command's own output to stderr (default:
#                         discarded).
#   -h, --help            Show this help and exit 0.
#
# The command runs from DIR with stdin empty, in this shell's environment
# minus every PGAI_* variable but PGAI_AGENT_KANBAN_TEMP_DIR, and with
# PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT set to DIR.
#
# JSON KEYS:
#   target               what was measured ("batch coder demo",
#                        "pane 1.3 (operator merged)")
#   command              the argv run under strace
#   exit_status          the command's exit status (null when timed out)
#   timed_out            true when --timeout ended the run
#   process_starts       processes created
#   programs_total       programs started
#   programs             {program name: count}, most started first
#   python_starts_total  Python starts
#   python_starts        {module, script, -c or --version: count}
#
# EXIT CODES:
#   0  measured (the command's own status is in the report)
#   1  usage error
#   2  target refused: nothing was run
#   3  strace is not installed: nothing was run
#
# EXAMPLE:
#   S="$(mktemp -d -p "$PGAI_AGENT_KANBAN_TEMP_DIR" sandbox-XXXXXX)"
#   mkdir -p "$S/projects/demo" && touch "$S/HALT"
#   cp "$KANBAN_ROOT/kanban.cfg_example" "$S/kanban.cfg"
#   measure-starts.sh --kanban-root "$S" --batch coder demo --json

set -euo pipefail
# shellcheck source=lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/lib/pp_run_ops.sh"

_ms_usage_error() {
    echo "measure-starts.sh: $1" >&2
    echo "Run '$0 --help' for usage." >&2
    exit 1
}

_ms_root=""
_ms_scripts_dir="$SCRIPT_DIR"
_ms_target=()
_ms_options=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --kanban-root|--scripts-dir|--pane|--variant|--project|--timeout)
            [[ $# -ge 2 && -n "$2" ]] || _ms_usage_error "$1 requires a value"
            case "$1" in
                --kanban-root) _ms_root="$2" ;;
                --scripts-dir) _ms_scripts_dir="$2" ;;
                --pane)
                    [[ ${#_ms_target[@]} -eq 0 ]] || _ms_usage_error "name one target: --batch or --pane, once"
                    _ms_target=(--pane "$2")
                    ;;
                --timeout)
                    [[ "$2" =~ ^[0-9]+([.][0-9]+)?$ ]] || _ms_usage_error "--timeout takes a number of seconds; got '$2'"
                    _ms_options+=("$1" "$2")
                    ;;
                *) _ms_options+=("$1" "$2") ;;
            esac
            shift 2
            ;;
        --batch)
            [[ $# -ge 3 && -n "$2" && -n "$3" && "$2" != -* && "$3" != -* ]] \
                || _ms_usage_error "--batch requires a role and a project (--batch coder demo)"
            [[ ${#_ms_target[@]} -eq 0 ]] || _ms_usage_error "name one target: --batch or --pane, once"
            _ms_target=(--batch "$2" "$3")
            shift 3
            ;;
        --json|--show-output)
            _ms_options+=("$1")
            shift
            ;;
        *)
            _ms_usage_error "unknown argument: $1"
            ;;
    esac
done

[[ -n "$_ms_root" ]] || _ms_usage_error "--kanban-root DIR is required"
[[ ${#_ms_target[@]} -gt 0 ]] || _ms_usage_error "name a target: --batch ROLE PROJECT or --pane WINDOW.PANE"

if ! _ms_strace="$(command -v strace)"; then
    # BLOCK-WORTHY: verification unable to run -- with no strace nothing can
    # be counted, so nothing is started; the one line names the install.
    # CENSUS-ANCHOR: measure-starts-strace-missing-01
    echo "measure-starts.sh: strace is not installed, so nothing was measured; install it with: sudo dnf install -y strace" >&2
    exit 3
fi

# A target refusal is about this command line, not a project: record it in
# no project's refusal ledger.
unset PGAI_PROJECT_NAME
pp_run_ops pgai_agent_kanban.reports.process_starts \
    --strace "$_ms_strace" --scripts-dir "$_ms_scripts_dir" --kanban-root "$_ms_root" \
    "${_ms_target[@]}" ${_ms_options[@]+"${_ms_options[@]}"}
