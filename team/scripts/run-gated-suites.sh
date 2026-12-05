#!/usr/bin/env bash
# run-gated-suites.sh
# Run both gated test suites -- run-unit-tests.sh and run-integration-tests.sh,
# the two runners beside this script -- from one command, splitting the
# kanban.cfg [testing] workers budget between them, at the project's
# integration test level.
#
# Usage:
#   run-gated-suites.sh [--integration off|standard|full] [--coverage] [--verbose]
#                       [--reuse-if-green] [--out-dir DIR]
#   run-gated-suites.sh --start [--name N] [the run options above]
#   run-gated-suites.sh --wait [--name N] [--seconds S]
#   run-gated-suites.sh --stop [--name N]
#   run-gated-suites.sh --help
#
# Start and wait: a run that outlasts one tool call is started detached and
# waited on in bounded calls, through run-detached.sh beside this script.
#   --start   Check the arguments, the [testing] workers budget, both runners
#             and the output directory exactly as a foreground run does,
#             remove last run's exit files, logs and level record from the
#             output directory (unless a job of that name is still running),
#             then start this script's foreground run detached as job N with
#             the same run options and the resolved --out-dir. Prints the
#             state line (run N: running ...) and returns while the suites run.
#   --wait    Wait on job N: return as soon as the run ends, or after S
#             seconds (default kanban.cfg [testing] detached_wait_seconds,
#             else 110; a bound above 110 needs a tool timeout of at least
#             S + 60). Running: prints the state line and the newest output
#             line, exits 0, and no <suite>.exit is written early. Ended:
#             prints the state line and the run's last 60 lines -- the same
#             "Integration tests: level ..." and "Gated suites: ... -> exit N"
#             lines a foreground run prints -- and exits with the run's exit
#             code. Repeat until the state line no longer reads running.
#   --stop    Stop job N: SIGTERM to the run, which stops every runner process
#             group as on an interrupt (below); whatever is left is killed
#             after 20 seconds. Exits with the run's exit code (143 when it
#             ended on the SIGTERM).
#   --name N  The job name (default gated-suites); letters, digits, '.', '_',
#             '-', at most 40 characters. A second --start of a name that is
#             still running is refused (exit 65).
# The job lives under <project temp dir>/detached/<task>/N/, its output in
# output.log there; the state line names it. Past this script's own checks
# the exit codes are run-detached.sh's (its --help): 64 a refused --name or
# --seconds, 65 the name is still running, 66 no such job, 67 lost. Outside
# an agent wake the job is stopped once it has run [wake] max_task_seconds.
#
# Integration level: the first of these that is set decides it --
#   1. --integration off|standard|full
#   2. PGAI_INTEGRATION_TESTS
#   3. [testing] integration_tests in the project.cfg of $PGAI_PROJECT_NAME
#      under the kanban root PGAI_AGENT_KANBAN_ROOT_PATH names, read by
#      pp_integration_tests (lib/project_paths.sh)
#   4. standard
# An invalid value at any step prints one warning line and reads standard;
# the level never refuses a run and never changes an exit code.
#   standard  both suites as below; integration leaves out the slow tier
#   full      both suites as below; the integration child also gets --full
#   off       only the unit suite starts, alone, with --workers <workers>
#             (the whole budget, still capped by the runner's own worker
#             budget); the integration suite is not run
#
# Worker budget: [testing] workers (config_testing_workers in
# team/scripts/lib/config_loader.sh; default 3) is the most pytest workers
# the two suites may have alive between them.
#   workers 2 or more -- both suites start at the same time. The unit suite
#       runs with --workers <workers - 1> and the integration suite with
#       --workers 1, so the two add up to exactly the budget and each gets
#       at least 1.
#   workers 0 or 1 -- the unit suite runs, then the integration suite, each
#       with --workers <workers>, i.e. single-process. Two suites cannot each
#       have a worker inside a budget of 1, so they take turns.
# A runner given --workers N uses the smaller of N and [testing] workers, so
# neither child can go over its share. The plan is made by
# team/scripts/lib/gated_suites.py; its module docstring is the full rule.
#
# Evidence: each suite writes what it writes when run on its own -- its
# findings file at ${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/findings-<suite>.json
# (per-lint files lint/*_<suite>.json beside it), its green-ledger record,
# its coverage report at ${PGAI_AGENT_KANBAN_TEMP_DIR}/coverage/<suite>.json
# when coverage is honoured. Each runner removes the files an earlier run of
# its suite left at those paths before it starts, so every file there after
# this run is this run's and none from an earlier run is read; this script
# prints those locations before the suites start and beside each exit.
# This script adds, per suite, under --out-dir (default
# ${PGAI_AGENT_KANBAN_TEMP_DIR}):
#   <suite>.log   the runner's stdout and stderr, as `runner > log 2>&1`
#   <suite>.exit  one line, the runner's exit code (written as soon as that
#                 runner exits; removed at start so a stale one is never read)
# where <suite> is unit or integration (only suites the level starts), and
# on every run:
#   integration.level  one line, the level record: <level> <not-run count>,
#                 the integration tests this run left out because of the
#                 level -- 0 at full; at standard, the tests the integration
#                 session deselected for the slow tier (team/tests/conftest.py,
#                 through PGAI_SLOW_TIER_DESELECTED_FILE, which this script
#                 points at <out-dir>/integration.slow-deselected); at off,
#                 what `run-integration-tests.sh --count --full` prints.
#                 The count is `unknown` when it cannot be taken. When
#                 PGAI_TASKS_DIR and PGAI_TASK_ID name an existing task
#                 folder, the same line goes to its
#                 artifacts/integration-level.txt. Reporting only.
# The summary prints the level line just before the closing
# `Gated suites: ...` line: `Integration tests: level standard; <N>
# slow-tier tests not run (...)`, `Integration tests: level off; not run
# (<N> tests).` or `Integration tests: level full; all run.`
#
# Running together: concurrent children get --no-scratch-sweep (a green
# runner otherwise removes ${PGAI_AGENT_KANBAN_TEMP_DIR}/tests, which the
# other suite may still be using); this script sweeps once after both exit
# 0. With --coverage they also get a COVERAGE_FILE each, so the two suites'
# pytest-cov data files never mix. The post-suite bare-/tmp and TCP-listener
# checks in each runner can still report a file or listener the other suite
# was holding when the first one finished; those checks are quality-class
# findings and never change an exit code.
#
# Shared pre-flight lints: whenever both suites start, the integration
# runner gets PGAI_GATED_PREFLIGHT_SKIP naming the quality-class pre-flight
# lints the unit runner also runs, and skips them, so each runs once and
# its findings land in lint/findings-unit.json. Both runners still run the
# fatal pre-flight gates. A value this script inherits is dropped, so only
# the plan's reaches a runner.
#
# Interrupts: each runner starts in its own session and process group
# (setsid). On SIGINT, SIGTERM or SIGHUP this script sends SIGTERM to every
# process group in each running runner's process tree -- the runner's own
# and any its children started in a session of their own -- then SIGKILL
# to whatever is left 10 seconds later, and exits 128 + the signal number.
#
# Coverage: --coverage is passed to both runners unchanged; each runner's
# own gate decides whether it is honoured ([testing] coverage = true, or
# PGAI_TESTING_COVERAGE=1 outside an agent wake). This script adds no other
# way to turn it on.
#
# Exit codes (the integration level changes none of them):
#   0  every suite that ran exited 0 (both, or unit alone at level off)
#   N  otherwise the first non-zero suite exit code, unit first, then
#      integration (1 = test failure, 2 = pytest not installed -- see each
#      runner's --help)
#   1  also: an unrecognized argument, a refused [testing] workers value, a
#      missing runner, or an --out-dir that cannot be written; no suite ran
#   1  also: --start, --wait or --stop given with a flag that form does not
#      take, or run-detached.sh missing beside this script; nothing started
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  -- kanban root holding kanban.cfg (when unset, read from this install's shell-env)
#   PGAI_AGENT_KANBAN_TEMP_DIR   -- framework temp root (default: what pgai_temp_dir in lib/temp.sh resolves)
#   PGAI_INTEGRATION_TESTS       -- the integration level, when --integration is not given
#   PGAI_PROJECT_NAME            -- the project whose [testing] integration_tests is read next
#   PGAI_TASKS_DIR, PGAI_TASK_ID -- a task folder that also receives artifacts/integration-level.txt

# --- Bootstrap: self-locate -> source shell-env -> fail loud ---
# shellcheck source=lib/env_bootstrap.sh
# BLOCK-WORTHY: an unreachable bootstrap prelude leaves the kanban root and
# temp root undefined, so neither the budget nor the evidence paths resolve.
# CENSUS-ANCHOR: run-gated-suites-env-bootstrap-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

# shellcheck source=lib/temp.sh
source "${SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/error_contract.sh
source "${SCRIPT_DIR}/lib/error_contract.sh"
# shellcheck source=lib/config_loader.sh
source "${SCRIPT_DIR}/lib/config_loader.sh"
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/lib/project_paths.sh"

set -euo pipefail

# Only the plan names the lints a runner skips (header, "Shared pre-flight lints").
unset PGAI_GATED_PREFLIGHT_SKIP

_RGS_PLANNER="${SCRIPT_DIR}/lib/gated_suites.py"
_RGS_EXAMPLE_OUT_DIR="$(pgai_temp_dir)/tester"
# The detached runner behind --start, --wait and --stop (header, "Start and wait").
_RGS_DETACHED="${SCRIPT_DIR}/run-detached.sh"
_RGS_SELF="${SCRIPT_DIR}/$(basename "${BASH_SOURCE[0]}")"

# Seconds an interrupted run gives the runners' processes to exit after
# SIGTERM before it sends SIGKILL to whatever is left. --stop gives the
# detached run ten seconds more than this before run-detached.sh kills
# what is left, so the run's own stop finishes first.
_RGS_STOP_GRACE_SECONDS=10
_RGS_DETACHED_STOP_GRACE=$((_RGS_STOP_GRACE_SECONDS + 10))

# Refuse a --start/--wait/--stop argument line this script cannot act on.
_rgs_detached_usage() {
  # CENSUS-ANCHOR: run-gated-suites-args-03
  # AGENT-RESOLVABLE: the caller corrects the start/wait/stop flags and re-runs.
  pgai_emit_error_contract "run-gated-suites.detached-usage" "$1" \
    "bash \"${_RGS_SELF}\" --wait --name gated-suites --seconds 110"
  exit 1
}

# --- Parse arguments ---
COVERAGE=false
VERBOSE=false
REUSE_IF_GREEN=false
OUT_DIR=""
INTEGRATION_FLAG=""
INTEGRATION_FLAG_GIVEN=false
INTEGRATION_FLAG_MISSING=false
# start, wait or stop (header, "Start and wait"); empty is the foreground run.
_RGS_ACTION=""
_RGS_JOB_NAME="gated-suites"
_RGS_JOB_NAME_GIVEN=false
_RGS_WAIT_SECONDS=""
# The run options as given, for the detached run --start begins; --out-dir
# is left out because --start passes the resolved one.
_RGS_RUN_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --integration)
      # A missing value is read like an invalid one: one warning, standard
      # (see "Resolve the integration level"); the next flag is not taken.
      INTEGRATION_FLAG_GIVEN=true
      if [[ $# -lt 2 || "${2:-}" == -* ]]; then
        INTEGRATION_FLAG_MISSING=true
        _RGS_RUN_ARGS+=(--integration)
        shift
      else
        INTEGRATION_FLAG="$2"
        _RGS_RUN_ARGS+=(--integration "$2")
        shift 2
      fi
      ;;
    --integration=*)
      INTEGRATION_FLAG_GIVEN=true
      INTEGRATION_FLAG="${1#--integration=}"
      _RGS_RUN_ARGS+=("$1")
      shift
      ;;
    --coverage)
      COVERAGE=true
      _RGS_RUN_ARGS+=(--coverage)
      shift
      ;;
    --verbose|-v)
      VERBOSE=true
      _RGS_RUN_ARGS+=(--verbose)
      shift
      ;;
    --reuse-if-green)
      REUSE_IF_GREEN=true
      _RGS_RUN_ARGS+=(--reuse-if-green)
      shift
      ;;
    --start|--wait|--stop)
      if [[ -n "$_RGS_ACTION" && "$_RGS_ACTION" != "${1#--}" ]]; then
        _rgs_detached_usage "--${_RGS_ACTION} and $1 cannot be combined; give one of --start, --wait or --stop."
      fi
      _RGS_ACTION="${1#--}"
      shift
      ;;
    --name|--seconds)
      if [[ -z "${2:-}" || "${2:-}" == -* ]]; then
        _rgs_detached_usage "$1 needs a value after it (got '${2:-}')."
      fi
      if [[ "$1" == "--name" ]]; then
        _RGS_JOB_NAME="$2"
        _RGS_JOB_NAME_GIVEN=true
      else
        _RGS_WAIT_SECONDS="$2"
      fi
      shift 2
      ;;
    --name=*)
      _RGS_JOB_NAME="${1#--name=}"
      _RGS_JOB_NAME_GIVEN=true
      shift
      ;;
    --seconds=*)
      _RGS_WAIT_SECONDS="${1#--seconds=}"
      shift
      ;;
    --out-dir)
      if [[ -z "${2:-}" || "${2:-}" == -* ]]; then
        # CENSUS-ANCHOR: run-gated-suites-args-02
        # AGENT-RESOLVABLE: the caller names a directory after --out-dir and re-runs.
        pgai_emit_error_contract "run-gated-suites.out-dir-missing" \
          "--out-dir needs a directory after it (got '${2:-}'); the per-suite .exit and .log files are written there." \
          "bash \"${BASH_SOURCE[0]}\" --out-dir ${_RGS_EXAMPLE_OUT_DIR}"
        exit 1
      fi
      OUT_DIR="$2"
      shift 2
      ;;
    --help|-h)
      cat <<EOF
Usage: $(basename "$0") [--integration off|standard|full] [--coverage] [--verbose]
                           [--reuse-if-green] [--out-dir DIR]
       $(basename "$0") --start [--name N] [the run options above]
       $(basename "$0") --wait [--name N] [--seconds S]
       $(basename "$0") --stop [--name N]

Run both gated test suites, run-unit-tests.sh and run-integration-tests.sh,
from one command, inside one kanban.cfg [testing] workers budget (default 3),
at the project's integration test level.

Integration level -- the first that is set decides it:
  1. --integration off|standard|full
  2. PGAI_INTEGRATION_TESTS
  3. [testing] integration_tests in projects/\$PGAI_PROJECT_NAME/project.cfg
     under the kanban root PGAI_AGENT_KANBAN_ROOT_PATH names
  4. standard
An invalid value at any step prints one warning line and reads standard.
  standard  both suites; integration leaves out the slow tier
  full      both suites; integration also gets --full (slow tier included),
            the level for the verification before a public release
  off       only unit starts, alone, with --workers <workers> (the whole
            budget); the integration suite is not run
The level never changes an exit code.

  workers 2 or more  Both suites start at the same time: unit with
                     --workers <workers - 1>, integration with --workers 1.
                     The two add up to exactly the budget.
  workers 0 or 1     Unit runs, then integration, one after the other, each
                     single-process -- two suites cannot each have a worker
                     inside a budget of 1.

Each suite writes its own evidence under the temp root (currently
$(pgai_temp_dir)), exactly as when it runs on its own:
  lint/findings-<suite>.json   the run's findings (per-lint files
                               lint/*_<suite>.json beside it)
  coverage/<suite>.json        the coverage report, when coverage is
                               honoured
Each runner removes the files an earlier run of its suite left at those
paths before it starts, so every file there after this run is this run's;
files from earlier runs are never read. The locations are printed before
the suites start and again beside each suite's exit. This script also
writes, per suite, into the output directory:
  <suite>.log    the runner's stdout and stderr
  <suite>.exit   one line: the runner's exit code
(<suite> is unit or integration, for each suite the level starts). Both
suites always run to the end, even when one fails. Every run also writes
  integration.level   one line: <level> <not-run count> -- 0 at full; at
                      standard the tests the session deselected for the
                      slow tier; at off what run-integration-tests.sh
                      --count --full prints; unknown when it cannot be taken
and, when PGAI_TASKS_DIR and PGAI_TASK_ID name an existing task folder, the
same line to its artifacts/integration-level.txt. The closing summary
prints one level line before "Gated suites: ...":
  Integration tests: level standard; <N> slow-tier tests not run (run-gated-suites.sh --integration full runs them).
  Integration tests: level off; not run (<N> tests).
  Integration tests: level full; all run.

When the suites run at the same time, each gets --no-scratch-sweep and this
script removes <temp-root>/tests once, after both pass; with --coverage each
also gets its own COVERAGE_FILE so the two suites' coverage data never mix.
A post-suite bare-/tmp or TCP-listener check in one suite can report
something the other suite still held; those are quality-class findings and
never change an exit code.

When both suites start, the quality-class pre-flight lints both runners
carry run once, in unit: integration gets PGAI_GATED_PREFLIGHT_SKIP naming
them and skips each with one line, and their findings land in
lint/findings-unit.json. Both runners still run the fatal pre-flight gates.

Each runner starts in its own process group. Interrupted (SIGINT,
SIGTERM or SIGHUP), this script stops every process group in each running
runner's process tree -- SIGTERM, then SIGKILL 10 seconds later -- and
exits 128 + the signal number, so no runner or pytest outlives it.

Start and wait -- for a run longer than one tool call. --start makes the
same checks a foreground run makes, removes last run's <suite>.exit,
<suite>.log and integration.level from the output directory (unless a job
of that name is still running), starts the foreground run detached through
run-detached.sh beside this script, prints its state line
(run gated-suites: running ...) and returns while the suites run. Then:
  $(basename "$0") --wait
returns as soon as the run ends or after its bound. While the run goes on
it prints the state line and the newest output line, exits 0, and writes
no <suite>.exit early. Once the run has ended it prints the state line and
the run's last 60 lines -- the same "Integration tests: level ..." and
"Gated suites: ... -> exit N" lines a foreground run prints -- and exits
with the run's exit code; <suite>.exit then holds each runner's exit code.
Repeat --wait until the state line no longer reads running. --stop stops
the run as an interrupt does and leaves no runner process. The job lives
under <project temp dir>/detached/<task>/<name>/ (output.log holds its
output). Past this script's own checks the exit codes are run-detached.sh's
(64 a refused --name or --seconds, 65 the name is still running, 66 no
such job, 67 lost; run-detached.sh --help). Outside an agent wake the job
is stopped once it has run [wake] max_task_seconds.

Targeted runs are not offered here: use run-unit-tests.sh --files or
run-integration-tests.sh --files.

Options:
  --integration LEVEL
                    The integration level for this run: off, standard or
                    full (see above). Outranks PGAI_INTEGRATION_TESTS and
                    the project's [testing] integration_tests.
  --coverage        Passed to both runners. Each runner's own gate decides
                    whether coverage is collected: honoured only when
                    kanban.cfg [testing] coverage = true, or when
                    PGAI_TESTING_COVERAGE=1 is set in the operator's own
                    shell outside an agent wake. Otherwise each runner
                    prints "coverage disabled by config ([testing]
                    coverage)" and runs without it.
  --verbose, -v     Passed to both runners (pytest --verbose).
  --reuse-if-green  Passed to both runners: each skips pytest when its
                    per-RC green ledger already holds a green run of this
                    exact tree (see each runner's --help).
  --out-dir DIR     Where <suite>.log, <suite>.exit and integration.level
                    are written. Created
                    if absent. Default: \${PGAI_AGENT_KANBAN_TEMP_DIR}, the
                    temp root (currently $(pgai_temp_dir)).
  --start           Start the run detached and return (see "Start and
                    wait"); takes the run options above and --name.
  --wait            Wait on the detached run for at most one bound; takes
                    --name and --seconds.
  --stop            Stop the detached run; takes --name. Its runners get
                    SIGTERM, and whatever is left 20 seconds later SIGKILL.
  --name N          The detached job's name: letters, digits, '.', '_',
                    '-', at most 40 characters. Default: gated-suites.
  --seconds S       (--wait) The wait bound, a whole number of seconds from
                    1 to 3600. Default: kanban.cfg [testing]
                    detached_wait_seconds, else 110, which returns inside a
                    120-second tool timeout; a larger S needs a tool timeout
                    of at least S + 60.
  --help, -h        Show this help and exit 0. Runs nothing and writes
                    nothing.

Exit codes (the integration level changes none of them):
  0  every suite that ran exited 0 (both, or unit alone at level off)
  N  otherwise the first non-zero suite exit code -- unit first, then
     integration (1 = test failure, 2 = pytest not installed)
  1  also: an unrecognized argument, a refused [testing] workers value, a
     missing runner, or an output directory that cannot be written -- no
     suite ran
  1  also: --start, --wait or --stop with a flag that form does not take,
     or run-detached.sh missing beside this script -- nothing started
EOF
      exit 0
      ;;
    *)
      # CENSUS-ANCHOR: run-gated-suites-args-01
      # AGENT-RESOLVABLE: the caller drops or corrects the flag and re-runs.
      pgai_emit_error_contract "run-gated-suites.unrecognized-argument" \
        "unrecognized argument '$1'; run-gated-suites.sh accepts --integration off|standard|full, --coverage, --verbose, --reuse-if-green, --out-dir DIR, --start, --wait, --stop, --name N, --seconds S and --help (a --files targeted run belongs to run-unit-tests.sh or run-integration-tests.sh)." \
        "bash \"${BASH_SOURCE[0]}\" --help"
      exit 1
      ;;
  esac
done

# --- Start and wait: check which flags go with which form ---
if [[ -z "$_RGS_ACTION" ]]; then
  if [[ "$_RGS_JOB_NAME_GIVEN" == "true" || -n "$_RGS_WAIT_SECONDS" ]]; then
    _rgs_detached_usage "--name and --seconds go with --start, --wait or --stop; a run without one of those runs in the foreground and takes neither."
  fi
elif [[ -n "$_RGS_WAIT_SECONDS" && "$_RGS_ACTION" != "wait" ]]; then
  _rgs_detached_usage "--seconds is the bound of one --wait call; --${_RGS_ACTION} takes no --seconds."
elif [[ "$_RGS_ACTION" != "start" && ( ${#_RGS_RUN_ARGS[@]} -gt 0 || -n "$OUT_DIR" ) ]]; then
  _rgs_detached_usage "--${_RGS_ACTION} takes only --name$([[ "$_RGS_ACTION" == "wait" ]] && echo " and --seconds"); the run options (${_RGS_RUN_ARGS[*]}${OUT_DIR:+ --out-dir ${OUT_DIR}}) belong to --start."
fi

# Refuse --start, --wait or --stop when the detached runner is not beside this script.
_rgs_require_detached() {
  if [[ ! -f "$_RGS_DETACHED" ]]; then
    # CENSUS-ANCHOR: run-gated-suites-detached-missing-01
    # BLOCK-WORTHY: a run that outlasts one tool call can be neither started nor waited on without it.
    pgai_emit_error_contract "run-gated-suites.detached-runner-missing" \
      "${_RGS_DETACHED} does not exist; --start, --wait and --stop run it, and nothing was started, waited on or stopped. The foreground run does not need it." \
      "ls -l \"${SCRIPT_DIR}\"/run-detached.sh"
    exit 1
  fi
}

export PGAI_AGENT_KANBAN_TEMP_DIR="$(pgai_temp_dir)"
OUT_DIR="${OUT_DIR:-$PGAI_AGENT_KANBAN_TEMP_DIR}"

# --wait and --stop act on a job already started; nothing below applies to them.
if [[ "$_RGS_ACTION" == "wait" ]]; then
  _rgs_require_detached
  _rgs_detached_args=(wait "$_RGS_JOB_NAME")
  [[ -n "$_RGS_WAIT_SECONDS" ]] && _rgs_detached_args+=(--seconds "$_RGS_WAIT_SECONDS")
  exec bash "$_RGS_DETACHED" "${_rgs_detached_args[@]}"
elif [[ "$_RGS_ACTION" == "stop" ]]; then
  _rgs_require_detached
  exec bash "$_RGS_DETACHED" stop "$_RGS_JOB_NAME" --grace "$_RGS_DETACHED_STOP_GRACE"
fi

# --- Resolve the worker budget ---
if ! _RGS_WORKERS="$(config_testing_workers "$TEAM_ROOT/kanban.cfg")"; then
  # BLOCK-WORTHY: the budget bounds how many pytest workers both suites
  # start on a shared host; config_testing_workers has already printed the
  # error/message/remedy naming the value and the sed fix.
  # CENSUS-ANCHOR: run-gated-suites-testing-config-01
  exit 1
fi

# --- Both runners must be present ---
for _rgs_runner in run-unit-tests.sh run-integration-tests.sh; do
  if [[ ! -f "${SCRIPT_DIR}/${_rgs_runner}" ]]; then
    # CENSUS-ANCHOR: run-gated-suites-runner-missing-01
    # BLOCK-WORTHY: verification cannot run without both gated runners.
    pgai_emit_error_contract "run-gated-suites.runner-missing" \
      "the gated runner ${SCRIPT_DIR}/${_rgs_runner} does not exist; run-gated-suites.sh runs the two runners that sit beside it and starts neither when one is missing." \
      "ls -l \"${SCRIPT_DIR}\"/run-*-tests.sh"
    exit 1
  fi
done
unset _rgs_runner

if ! mkdir -p "$OUT_DIR" 2>/dev/null || [[ ! -w "$OUT_DIR" ]]; then
  # CENSUS-ANCHOR: run-gated-suites-out-dir-01
  # BLOCK-WORTHY: the suites' exit codes and logs would have nowhere to go.
  pgai_emit_error_contract "run-gated-suites.out-dir-unwritable" \
    "the output directory ${OUT_DIR} cannot be created or written; each suite's .exit and .log file go there." \
    "bash \"${BASH_SOURCE[0]}\" --out-dir ${_RGS_EXAMPLE_OUT_DIR}"
  exit 1
fi

# Where the level record goes, and where the integration child's pytest
# sessions append their slow-tier deselection counts at standard.
_RGS_LEVEL_FILE="${OUT_DIR}/integration.level"
_RGS_DESELECTED_FILE="${OUT_DIR}/integration.slow-deselected"
_RGS_COUNT_LOG="${OUT_DIR}/integration.count.log"

# Remove last run's exit files, logs and level record -- for both suites,
# whichever the level starts -- so a crash never leaves an old verdict
# looking like this run's, and a level that does not start a suite never
# leaves that suite's old exit file beside this run's.
_rgs_clear_last_run() {
  rm -f "${OUT_DIR}/unit.exit" "${OUT_DIR}/integration.exit" "${OUT_DIR}/unit.log" "${OUT_DIR}/integration.log" \
    "$_RGS_LEVEL_FILE" "$_RGS_DESELECTED_FILE" "$_RGS_COUNT_LOG"
}

# --- --start: the foreground run below, started detached ---
# The checks above have passed. Last run's files go now, so no exit file
# from an earlier run sits in the output directory while this one runs --
# unless a job of this name is still running, whose files they are (start
# then refuses the name). The detached run gets the run options as given
# and the output directory as an absolute path.
if [[ "$_RGS_ACTION" == "start" ]]; then
  _rgs_require_detached
  _rgs_state="$(bash "$_RGS_DETACHED" status "$_RGS_JOB_NAME" 2>/dev/null)" || true
  [[ "$_rgs_state" == "run ${_RGS_JOB_NAME}: running "* ]] || _rgs_clear_last_run
  _rgs_rc=0
  bash "$_RGS_DETACHED" start --name "$_RGS_JOB_NAME" -- \
    bash "$_RGS_SELF" "${_RGS_RUN_ARGS[@]}" --out-dir "$(cd "$OUT_DIR" && pwd)" || _rgs_rc=$?
  if [[ "$_rgs_rc" == "0" ]]; then
    _rgs_name_opt=""
    [[ "$_RGS_JOB_NAME_GIVEN" == "true" ]] && _rgs_name_opt=" --name ${_RGS_JOB_NAME}"
    echo "Wait with: bash \"${_RGS_SELF}\" --wait${_rgs_name_opt} -- repeat until the state line no longer reads running; <suite>.exit files land in ${OUT_DIR}."
  fi
  exit "$_rgs_rc"
fi

# --- Resolve the integration level ---
# --integration, then PGAI_INTEGRATION_TESTS, then the project's [testing]
# integration_tests under the kanban root PGAI_AGENT_KANBAN_ROOT_PATH
# names, then standard. The first two are classified by the planner (which
# reads the accepted set from pgai_agent_kanban.lib.integration_level), the
# third by pp_integration_tests; each prints at most one warning line, and
# anything it cannot classify reads standard. Never a refusal.
INTEGRATION_LEVEL="standard"
_rgs_level_from="the default"
_rgs_classify_setting() {
  local source="$1" value="$2" level
  if level="$(python3 "$_RGS_PLANNER" level --source="$source" -- "$value")" \
    && [[ "$level" == "off" || "$level" == "standard" || "$level" == "full" ]]; then
    INTEGRATION_LEVEL="$level"
  else
    echo "[gated-suites] could not classify ${source} = '${value}' with ${_RGS_PLANNER} level; reading standard." >&2
    INTEGRATION_LEVEL="standard"
  fi
}
if [[ "$INTEGRATION_FLAG_GIVEN" == "true" ]]; then
  _rgs_level_from="--integration"
  if [[ "$INTEGRATION_FLAG_MISSING" == "true" ]]; then
    echo "[gated-suites] integration test level: --integration needs a level after it (off, standard or full); reading standard" >&2
  else
    _rgs_classify_setting "--integration" "$INTEGRATION_FLAG"
  fi
elif [[ -n "${PGAI_INTEGRATION_TESTS:-}" ]]; then
  _rgs_level_from="PGAI_INTEGRATION_TESTS"
  _rgs_classify_setting "PGAI_INTEGRATION_TESTS" "$PGAI_INTEGRATION_TESTS"
elif [[ -n "${PGAI_PROJECT_NAME:-}" ]]; then
  _rgs_level_from="[testing] integration_tests of project '${PGAI_PROJECT_NAME}' under ${TEAM_ROOT}"
  INTEGRATION_LEVEL="$(KANBAN_ROOT="$TEAM_ROOT" pp_integration_tests "$PGAI_PROJECT_NAME")" || INTEGRATION_LEVEL="standard"
  [[ "$INTEGRATION_LEVEL" == "off" || "$INTEGRATION_LEVEL" == "full" ]] || INTEGRATION_LEVEL="standard"
fi
echo "Integration test level: ${INTEGRATION_LEVEL} (from ${_rgs_level_from})."
unset -f _rgs_classify_setting
unset _rgs_level_from

# --- Plan the run ---
# gated_suites.py writes NUL-terminated records (its docstring, "CLI"); its
# own exit status rides in as a final record because a process
# substitution's status is otherwise lost.
_RGS_PLAN_OPTS=(plan --workers "$_RGS_WORKERS" --integration "$INTEGRATION_LEVEL"
  --deselected-file "$_RGS_DESELECTED_FILE" --coverage-root "${PGAI_AGENT_KANBAN_TEMP_DIR}/coverage")
[[ "$COVERAGE" == "true" ]] && _RGS_PLAN_OPTS+=(--coverage)
[[ "$VERBOSE" == "true" ]] && _RGS_PLAN_OPTS+=(--verbose)
[[ "$REUSE_IF_GREEN" == "true" ]] && _RGS_PLAN_OPTS+=(--reuse-if-green)

mapfile -d '' _rgs_records < <(
  python3 "$_RGS_PLANNER" "${_RGS_PLAN_OPTS[@]}"
  printf 'planner-exit\0%s\0' "$?"
)

MODE=""
SWEEP_AFTER=false
SUITE_NAMES=()
SUITE_RUNNERS=()
SUITE_ENV_STARTS=()
SUITE_ENV_COUNTS=()
SUITE_ENV=()
SUITE_ARG_STARTS=()
SUITE_ARG_COUNTS=()
SUITE_ARGS=()
_rgs_problem=""
_rgs_planner_rc=""
_rgs_i=0
_rgs_n=${#_rgs_records[@]}
while (( _rgs_i < _rgs_n )); do
  case "${_rgs_records[_rgs_i]}" in
    mode)
      MODE="${_rgs_records[_rgs_i+1]:-}"
      _rgs_i=$((_rgs_i + 2))
      ;;
    say)
      printf '%s\n' "${_rgs_records[_rgs_i+1]:-}"
      _rgs_i=$((_rgs_i + 2))
      ;;
    dir)
      mkdir -p "${_rgs_records[_rgs_i+1]}"
      _rgs_i=$((_rgs_i + 2))
      ;;
    sweep-after)
      SWEEP_AFTER=true
      _rgs_i=$((_rgs_i + 1))
      ;;
    run)
      # run <suite> <runner> <envc> <env>... <argc> <arg>...
      _rgs_envc="${_rgs_records[_rgs_i+3]:-}"
      if [[ ! "$_rgs_envc" =~ ^[0-9]+$ ]]; then
        _rgs_problem="a malformed run record"
        break
      fi
      _rgs_argc="${_rgs_records[_rgs_i+4+_rgs_envc]:-}"
      if [[ ! "$_rgs_argc" =~ ^[0-9]+$ ]] || (( _rgs_i + 5 + _rgs_envc + _rgs_argc > _rgs_n )); then
        _rgs_problem="a malformed run record"
        break
      fi
      SUITE_NAMES+=("${_rgs_records[_rgs_i+1]}")
      SUITE_RUNNERS+=("${_rgs_records[_rgs_i+2]}")
      SUITE_ENV_STARTS+=("${#SUITE_ENV[@]}")
      SUITE_ENV_COUNTS+=("$_rgs_envc")
      SUITE_ENV+=("${_rgs_records[@]:_rgs_i+4:_rgs_envc}")
      SUITE_ARG_STARTS+=("${#SUITE_ARGS[@]}")
      SUITE_ARG_COUNTS+=("$_rgs_argc")
      SUITE_ARGS+=("${_rgs_records[@]:_rgs_i+5+_rgs_envc:_rgs_argc}")
      _rgs_i=$((_rgs_i + 5 + _rgs_envc + _rgs_argc))
      ;;
    planner-exit)
      _rgs_planner_rc="${_rgs_records[_rgs_i+1]:-}"
      _rgs_i=$((_rgs_i + 2))
      ;;
    *)
      _rgs_problem="an unrecognized record '${_rgs_records[_rgs_i]}'"
      break
      ;;
  esac
done
if [[ -z "$_rgs_problem" && "$_rgs_planner_rc" != "0" ]]; then
  _rgs_problem="exit status ${_rgs_planner_rc:-unknown}"
fi
_rgs_expected_suites=2
[[ "$INTEGRATION_LEVEL" == "off" ]] && _rgs_expected_suites=1
if [[ -z "$_rgs_problem" && ( ${#SUITE_NAMES[@]} -ne $_rgs_expected_suites || ( "$MODE" != "concurrent" && "$MODE" != "sequential" ) ) ]]; then
  _rgs_problem="no usable plan"
fi
if [[ -n "$_rgs_problem" ]]; then
  # A planner problem never stops verification: run the runners the level
  # starts one after the other, as an operator would by hand, which can
  # never exceed the budget because each reads it for itself.
  _rgs_pass=()
  [[ "$COVERAGE" == "true" ]] && _rgs_pass+=(--coverage)
  [[ "$VERBOSE" == "true" ]] && _rgs_pass+=(--verbose)
  [[ "$REUSE_IF_GREEN" == "true" ]] && _rgs_pass+=(--reuse-if-green)
  MODE="sequential"
  SWEEP_AFTER=false
  SUITE_ENV=()
  SUITE_ARGS=("${_rgs_pass[@]}")
  if [[ "$INTEGRATION_LEVEL" == "off" ]]; then
    echo "[gated-suites] the run planner ${_RGS_PLANNER} returned ${_rgs_problem}; running unit alone at integration level off (python3 \"${_RGS_PLANNER}\" plan --help shows its usage)."
    SUITE_NAMES=(unit)
    SUITE_RUNNERS=(run-unit-tests.sh)
    SUITE_ENV_STARTS=(0)
    SUITE_ENV_COUNTS=(0)
    SUITE_ARG_STARTS=(0)
    SUITE_ARG_COUNTS=("${#_rgs_pass[@]}")
  else
    echo "[gated-suites] the run planner ${_RGS_PLANNER} returned ${_rgs_problem}; running unit, then integration, one after the other (python3 \"${_RGS_PLANNER}\" plan --help shows its usage)."
    SUITE_NAMES=(unit integration)
    SUITE_RUNNERS=(run-unit-tests.sh run-integration-tests.sh)
    SUITE_ENV_STARTS=(0 0)
    SUITE_ENV_COUNTS=(0 0)
    SUITE_ARG_STARTS=(0 0)
    SUITE_ARG_COUNTS=("${#_rgs_pass[@]}" "${#_rgs_pass[@]}")
    if [[ "$INTEGRATION_LEVEL" == "full" ]]; then
      SUITE_ARG_STARTS=(0 "${#_rgs_pass[@]}")
      SUITE_ARG_COUNTS=("${#_rgs_pass[@]}" "$(( ${#_rgs_pass[@]} + 1 ))")
      SUITE_ARGS=("${_rgs_pass[@]}" --full "${_rgs_pass[@]}")
    elif [[ "$INTEGRATION_LEVEL" == "standard" ]]; then
      SUITE_ENV_COUNTS=(0 1)
      SUITE_ENV=("PGAI_SLOW_TIER_DESELECTED_FILE=${_RGS_DESELECTED_FILE}")
    fi
  fi
  unset _rgs_pass
fi
unset _rgs_expected_suites
unset _rgs_records _rgs_problem _rgs_planner_rc _rgs_i _rgs_n _rgs_envc _rgs_argc

# --- Run the suites ---
SUITE_PIDS=()
SUITE_EXITS=()

_rgs_exit_file() { printf '%s/%s.exit' "$OUT_DIR" "${SUITE_NAMES[$1]}"; }
_rgs_log_file() { printf '%s/%s.log' "$OUT_DIR" "${SUITE_NAMES[$1]}"; }

# Each runner starts in its own session and process group (setsid), so its
# pid is its group id and an interrupt can stop everything it started.
# Without setsid on PATH the runners stay in this script's group, which is
# narrated once; the interrupt path then signals their processes one by one.
_RGS_SETSID=true
if ! command -v setsid >/dev/null 2>&1; then
  _RGS_SETSID=false
  echo "[gated-suites] setsid is not on PATH; the runners start in this script's own process group and an interrupt stops their processes one by one (install util-linux to get setsid)." >&2
fi

# Start suite <index> in the background; its pid goes to SUITE_PIDS[index].
# Started from this non-interactive shell (no job control) the child is not
# a process-group leader, so setsid makes it the leader of a new session
# and group without forking: the recorded pid is the runner's group id.
_rgs_start() {
  local index="$1"
  local -a env_pairs=("${SUITE_ENV[@]:${SUITE_ENV_STARTS[index]}:${SUITE_ENV_COUNTS[index]}}")
  local -a args=("${SUITE_ARGS[@]:${SUITE_ARG_STARTS[index]}:${SUITE_ARG_COUNTS[index]}}")
  local runner="${SCRIPT_DIR}/${SUITE_RUNNERS[index]}"
  local log group_note
  local -a launcher=()
  log="$(_rgs_log_file "$index")"
  if [[ "$_RGS_SETSID" == "true" ]]; then
    launcher=(setsid)
    group_note="own process group"
  else
    group_note="this script's process group"
  fi
  "${launcher[@]}" env "${env_pairs[@]}" bash "$runner" "${args[@]}" > "$log" 2>&1 &
  SUITE_PIDS[index]=$!
  echo "${SUITE_NAMES[index]}: started ${SUITE_RUNNERS[index]} ${args[*]} (pid ${SUITE_PIDS[index]}, ${group_note}${env_pairs[*]:+; ${env_pairs[*]}}); log: ${log}"
}

# Record suite <index>'s exit code <rc> and write its exit file.
_rgs_record() {
  local index="$1" rc="$2" exit_file
  SUITE_PIDS[index]=""
  SUITE_EXITS[index]="$rc"
  exit_file="$(_rgs_exit_file "$index")"
  if ! printf '%s\n' "$rc" > "$exit_file" 2>/dev/null; then
    echo "[gated-suites] could not write ${exit_file}; ${SUITE_NAMES[index]} exited ${rc}" >&2
  fi
  echo "${SUITE_NAMES[index]}: exit ${rc}; exit file: ${exit_file}; findings: ${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/findings-${SUITE_NAMES[index]}.json; coverage: ${PGAI_AGENT_KANBAN_TEMP_DIR}/coverage/${SUITE_NAMES[index]}.json"
}

# _rgs_tree_targets <pid> <own-pgid> -- what to signal to stop <pid> and
# everything descended from it, from one ps snapshot: "g <pgid>" for each
# distinct process group in that tree other than <own-pgid>, and "p <pid>"
# for each process in it that shares <own-pgid> (signalled alone, because
# signalling that group would signal this script). The tree is walked
# rather than only the runner's own group because a runner may start its
# children in a session of their own (run-integration-tests.sh starts
# pytest with setsid), where the runner's group never reaches them.
_rgs_tree_targets() {
  ps -e -o pid=,ppid=,pgid= 2>/dev/null | awk -v root="$1" -v own="$2" '
    { pgid[$1] = $3; kids[$2] = kids[$2] " " $1 }
    END {
      n = 1; queue[1] = root; seen[root] = 1
      for (i = 1; i <= n; i++) {
        p = queue[i]
        if (p in pgid) {
          if (pgid[p] == own) print "p " p
          else if (pgid[p] > 1 && !(pgid[p] in done)) { done[pgid[p]] = 1; print "g " pgid[p] }
        }
        m = split(kids[p], c, " ")
        for (j = 1; j <= m; j++) if (!(c[j] in seen)) { seen[c[j]] = 1; queue[++n] = c[j] }
      }
    }'
}

# Stop any suite still running when this script is interrupted, so no
# runner, nor the pytest and workers it started, outlives the command that
# started it: SIGTERM to every process group in each runner's tree (each
# runner leads its own), then SIGKILL to whatever is still alive after
# _RGS_STOP_GRACE_SECONDS.
_rgs_stop_children() {
  local pid own_pgid kind id signal i alive
  local -a groups=() pids=()
  own_pgid="$(ps -o pgid= -p "$$" 2>/dev/null | tr -d '[:space:]')"
  for pid in "${SUITE_PIDS[@]}"; do
    [[ -n "$pid" ]] || continue
    # The runner itself, even if ps missed it (it may still be exec'ing).
    if [[ "$_RGS_SETSID" == "true" && "$pid" != "$own_pgid" ]]; then
      groups+=("$pid")
    else
      pids+=("$pid")
    fi
    while read -r kind id; do
      case "$kind" in
        g) groups+=("$id") ;;
        p) pids+=("$id") ;;
      esac
    done < <(_rgs_tree_targets "$pid" "${own_pgid:-0}")
  done
  (( ${#groups[@]} + ${#pids[@]} > 0 )) || return 0

  for signal in TERM KILL; do
    for id in "${groups[@]}"; do kill "-${signal}" -- "-${id}" 2>/dev/null || true; done
    for id in "${pids[@]}"; do kill "-${signal}" "$id" 2>/dev/null || true; done
    [[ "$signal" == "KILL" ]] && break
    for (( i = 0; i < _RGS_STOP_GRACE_SECONDS * 10; i++ )); do
      alive=false
      for id in "${groups[@]}"; do kill -0 -- "-${id}" 2>/dev/null && { alive=true; break; }; done
      if [[ "$alive" == "false" ]]; then
        for id in "${pids[@]}"; do kill -0 "$id" 2>/dev/null && { alive=true; break; }; done
      fi
      [[ "$alive" == "true" ]] || return 0
      sleep 0.1
    done
    echo "[gated-suites] runner processes were still alive ${_RGS_STOP_GRACE_SECONDS}s after SIGTERM; sending SIGKILL." >&2
  done
}
# Exit with the shell's conventional status for the signal (128 + number).
# SIGHUP is trapped as well: a runner in its own session no longer receives
# the hangup of the terminal this script was started from, so this script
# passes it on as a stop.
_rgs_on_signal() {
  _rgs_stop_children
  exit "$((128 + $1))"
}
trap '_rgs_on_signal 1' HUP
trap '_rgs_on_signal 2' INT
trap '_rgs_on_signal 15' TERM

# Last run's files go before either suite starts (_rgs_clear_last_run).
_rgs_clear_last_run

# Name where this run's evidence lands. Each runner removes what an earlier
# run of its suite left there before it starts (its --help, "Run evidence").
for _rgs_index in "${!SUITE_NAMES[@]}"; do
  echo "${SUITE_NAMES[_rgs_index]}: this run's evidence: findings ${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/findings-${SUITE_NAMES[_rgs_index]}.json, per-lint ${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/*_${SUITE_NAMES[_rgs_index]}.json, coverage ${PGAI_AGENT_KANBAN_TEMP_DIR}/coverage/${SUITE_NAMES[_rgs_index]}.json; files an earlier run left there are removed before the suite starts and never read"
done

# Wait for suite <index> alone and record it.
_rgs_wait_one() {
  local index="$1" rc=0
  wait "${SUITE_PIDS[index]}" || rc=$?
  _rgs_record "$index" "$rc"
}

# Wait for whichever running suite exits next and record it, so each exit
# file lands as soon as its own runner exits. Needs `wait -n -p` (bash 5.1
# or later); older bash waits in suite order instead.
#
# A suite that has already exited may be gone from the shell's job table by
# the time `wait -n` runs (bash drops a reaped job once it counts as
# reported). `wait -n` then finds no job, returns 127 and leaves done_pid
# unset; its "no such job" line is discarded, and the plain `wait <pid>`
# below returns that suite's real exit status, which bash keeps for every
# background pid it has reaped.
_rgs_wait_next() {
  local done_pid="" rc=0 index
  local -a live=()
  for index in "${!SUITE_PIDS[@]}"; do
    [[ -n "${SUITE_PIDS[index]}" ]] && live+=("${SUITE_PIDS[index]}")
  done
  if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )); then
    wait -n -p done_pid "${live[@]}" 2>/dev/null || rc=$?
    for index in "${!SUITE_PIDS[@]}"; do
      if [[ -n "${done_pid:-}" && "${SUITE_PIDS[index]}" == "$done_pid" ]]; then
        _rgs_record "$index" "$rc"
        return 0
      fi
    done
  fi
  for index in "${!SUITE_PIDS[@]}"; do
    if [[ -n "${SUITE_PIDS[index]}" ]]; then
      _rgs_wait_one "$index"
      return 0
    fi
  done
}

if [[ "$MODE" == "concurrent" ]]; then
  for _rgs_index in "${!SUITE_NAMES[@]}"; do
    _rgs_start "$_rgs_index"
  done
  for _rgs_index in "${!SUITE_NAMES[@]}"; do
    _rgs_wait_next
  done
else
  for _rgs_index in "${!SUITE_NAMES[@]}"; do
    _rgs_start "$_rgs_index"
    _rgs_wait_one "$_rgs_index"
  done
fi
unset _rgs_index
trap - HUP INT TERM

# --- Combined exit code ---
if ! FINAL_EXIT="$(python3 "$_RGS_PLANNER" combine "${SUITE_EXITS[@]}")" || [[ ! "$FINAL_EXIT" =~ ^[0-9]+$ ]]; then
  # The planner could not combine; any non-zero suite still fails the run.
  FINAL_EXIT=0
  for _rgs_rc in "${SUITE_EXITS[@]}"; do
    if [[ "$_rgs_rc" != "0" ]]; then FINAL_EXIT="$_rgs_rc"; break; fi
  done
  unset _rgs_rc
fi

# --- Scratch sweep left to this script by concurrent children ---
# Green-only, as in each runner: a failing suite's scratch survives for
# debugging. A sweep problem is narrated and never changes the exit code.
if [[ "$SWEEP_AFTER" == "true" && "$FINAL_EXIT" == "0" ]]; then
  echo "Sweeping post-suite scratch under \${PGAI_AGENT_KANBAN_TEMP_DIR}/tests..."
  pgai_temp_cleanup_tests || echo "[gated-suites] the post-suite scratch sweep did not finish (see the line above); the suites' exit codes are unaffected." >&2
fi

# --- Integration level record ---
# <level> <not-run count>, written on every run to <out-dir>/integration.level
# and, inside a task, to its artifacts/integration-level.txt. At off the
# count is the full integration selection's size, from the integration
# runner's own collection count; the planner's report turns that, or the
# standard run's deselection file, into the record and the summary line.
# Reporting only: nothing here changes FINAL_EXIT.
_rgs_report_opts=(report --level "$INTEGRATION_LEVEL")
if [[ "$INTEGRATION_LEVEL" == "off" ]]; then
  _rgs_count_text=""
  if _rgs_count_text="$(bash "${SCRIPT_DIR}/run-integration-tests.sh" --count --full 2>"$_RGS_COUNT_LOG")"; then
    rm -f "$_RGS_COUNT_LOG"
  else
    echo "[gated-suites] run-integration-tests.sh --count --full printed no count; the level record says unknown (its output: ${_RGS_COUNT_LOG})." >&2
    _rgs_count_text=""
  fi
  _rgs_report_opts+=(--count-text "$_rgs_count_text")
  unset _rgs_count_text
elif [[ "$INTEGRATION_LEVEL" == "standard" ]]; then
  _rgs_report_opts+=(--deselected-file "$_RGS_DESELECTED_FILE")
fi
_rgs_level_record=""
_rgs_level_line=""
if _rgs_report="$(python3 "$_RGS_PLANNER" "${_rgs_report_opts[@]}")"; then
  _rgs_level_record="$(printf '%s\n' "$_rgs_report" | sed -n 1p)"
  _rgs_level_line="$(printf '%s\n' "$_rgs_report" | sed -n 2p)"
fi
if [[ -z "$_rgs_level_record" || -z "$_rgs_level_line" ]]; then
  _rgs_level_record="${INTEGRATION_LEVEL} unknown"
  _rgs_level_line="Integration tests: level ${INTEGRATION_LEVEL}; the not-run count is unknown (python3 \"${_RGS_PLANNER}\" report --help shows its usage)."
fi
if printf '%s\n' "$_rgs_level_record" > "$_RGS_LEVEL_FILE" 2>/dev/null; then
  echo "Integration level record: ${_rgs_level_record}; written to ${_RGS_LEVEL_FILE}"
else
  echo "[gated-suites] could not write ${_RGS_LEVEL_FILE}; the level record is: ${_rgs_level_record}" >&2
fi
# The task folder must already exist; a task ID is one path component.
if [[ -n "${PGAI_TASKS_DIR:-}" && -n "${PGAI_TASK_ID:-}" && "$PGAI_TASK_ID" != */* && "$PGAI_TASK_ID" != .* \
  && -d "${PGAI_TASKS_DIR}/${PGAI_TASK_ID}" ]]; then
  _rgs_task_record="${PGAI_TASKS_DIR}/${PGAI_TASK_ID}/artifacts/integration-level.txt"
  if mkdir -p "${_rgs_task_record%/*}" 2>/dev/null && printf '%s\n' "$_rgs_level_record" > "$_rgs_task_record" 2>/dev/null; then
    echo "Integration level record: also written to ${_rgs_task_record}"
  else
    echo "[gated-suites] could not write ${_rgs_task_record}; the level record is: ${_rgs_level_record}" >&2
  fi
  unset _rgs_task_record
fi
unset _rgs_report_opts _rgs_report _rgs_level_record

# --- Summary ---
for _rgs_index in "${!SUITE_NAMES[@]}"; do
  if [[ "${SUITE_EXITS[_rgs_index]}" != "0" ]]; then
    echo ""
    echo "Last 20 lines of the ${SUITE_NAMES[_rgs_index]} log ($(_rgs_log_file "$_rgs_index")):"
    tail -n 20 "$(_rgs_log_file "$_rgs_index")" || true
  fi
done
_rgs_summary=""
for _rgs_index in "${!SUITE_NAMES[@]}"; do
  _rgs_summary+="${_rgs_summary:+, }${SUITE_NAMES[_rgs_index]} exit ${SUITE_EXITS[_rgs_index]}"
done
echo ""
echo "$_rgs_level_line"
echo "Gated suites: ${_rgs_summary} -> exit ${FINAL_EXIT}"
unset _rgs_index _rgs_summary _rgs_level_line
exit "$FINAL_EXIT"
