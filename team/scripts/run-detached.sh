#!/usr/bin/env bash
# run-detached.sh
# Start a long command detached, then wait on it in bounded calls that each
# return inside a 120-second tool timeout.
#
# Usage:
#   run-detached.sh start [--name N] [--wait] [--seconds S] [--lines L] -- COMMAND [ARG...]
#   run-detached.sh wait NAME [--seconds S] [--lines L]
#   run-detached.sh status NAME
#   run-detached.sh tail NAME [--lines L]
#   run-detached.sh stop NAME [--grace S]
#   run-detached.sh --help
#
# Forms:
#   start   Start COMMAND (everything after --) detached in the current
#           directory and print its state line. With --wait it then waits
#           exactly as wait does. A name that is still running is refused
#           (exit 65); the directory of a finished, stopped or lost job of
#           that name is replaced.
#   wait    Return as soon as the job ends, or after the wait bound.
#           Running: print the state line and the newest output line.
#           Finished, stopped or lost: print the state line and the last L
#           lines.
#   status  Print the state line.
#   tail    Print the last L lines of the job's output.
#   stop    When the job is alive: write stopped, send SIGTERM to the job's
#           process group, SIGKILL after the grace, then stop anything still
#           carrying the job's PGAI_DETACHED_RUN value. A job that has already
#           ended is not signalled. Then print the state line.
#
# Flags:
#   --name N     Job name: letters, digits, '.', '_', '-', at most 40
#                characters. Default: generated as r<N>, unique within the
#                task.
#   --wait       (start) Wait after starting, exactly as wait does.
#   --seconds S  Wait bound, a whole number of seconds from 1 to 3600. Default:
#                kanban.cfg [testing] detached_wait_seconds, else 110. An
#                invalid key value prints one warning line and uses 110. A
#                bound above 110 needs a tool timeout of at least S + 60.
#   --lines L    Lines printed from the end of the output, 1 to 400
#                (default 60).
#   --grace S    (stop) Seconds from SIGTERM to SIGKILL, 0 to 120 (default 10).
#   --help, -h   Print this text and exit 0.
#
# State line:
#   run NAME: running elapsed=Ss log=PATH
#   run NAME: finished exit=N elapsed=Ss log=PATH
#   run NAME: stopped exit=N elapsed=Ss log=PATH
#   run NAME: lost log=PATH
# lost means no exit was recorded and neither the job's supervisor nor its
# group leader is alive. Every printed line is cut at 500 characters, and one
# call prints at most 24 KB.
#
# Job directory: <project temp dir>/detached/<task>/<name>/, where the
# project temp dir is pgai_project_temp_dir's answer (the install-wide temp
# root outside a project) and <task> is $PGAI_TASK_ID, or no-task-<uid> when
# that is unset. output.log there holds the command's stdout and stderr.
#
# Exit codes:
#   0                 wait, status, start or stop while the job is running (a
#                     wait that reaches its bound is a normal exit 0); tail
#   command's status  wait, status, start --wait or stop once the job finished
#                     or was stopped (128 plus the signal for a signalled job)
#   64                usage error
#   65                start: the name is still running
#   66                no job of that name
#   67                the job is lost
#   71                the job directory or supervisor could not be created,
#                     or stopped could not be written
#   1                 the kanban root could not be resolved (a message on
#                     stderr names the shell-env file to fix)
# A command can itself exit with any of these: the state line, not the exit
# code, tells a runner error from the command's own status. Every runner
# error from 64 to 71 prints an error/message/remedy block on stderr.
#
# Example (the gated suites, waited until the state line no longer reads
# running):
#   bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" start --name gated --wait -- bash team/scripts/run-gated-suites.sh
#   bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" wait gated
#
# A thin entry over pgai_agent_kanban.lib.detached_run, reached through
# pp_run_ops: this script resolves the job-directory base and the default
# wait bound, and the module does everything else. COMMAND gets the
# environment this script was called with, plus PGAI_DETACHED_RUN; nothing
# this script or pp_run_ops sets for the module (PYTHONPATH included)
# reaches it.

set -euo pipefail

_RD_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# --- Help first, before anything that needs an installed kanban root ---
# Only the arguments before -- are this script's; a --help after it belongs
# to COMMAND. Note whether --seconds was given while scanning.
_rd_has_seconds=false
for _rd_arg in "$@"; do
    case "$_rd_arg" in
        --)
            break
            ;;
        -h|--help)
            # shellcheck source=lib/header_help.sh
            source "${_RD_SCRIPT_DIR}/lib/header_help.sh"
            header_help_print "${BASH_SOURCE[0]}"
            exit 0
            ;;
        --seconds|--seconds=*)
            _rd_has_seconds=true
            ;;
    esac
done

# --- The job's environment: the caller's, captured before anything changes it ---
# The bootstrap below may export the kanban root and source shell-env, and
# pp_run_ops gives the module a PYTHONPATH of its own; none of that belongs
# to the job. For start, env -0 snapshots the environment now onto a
# descriptor, and PGAI_DETACHED_CALLER_ENV_FD (exported after the snapshot,
# so the job never sees it) names that descriptor to the module.
if [[ "${1:-}" == "start" ]]; then
    exec {_rd_env_fd}< <(env -0)
    export PGAI_DETACHED_CALLER_ENV_FD="${_rd_env_fd}"
fi

# --- Bootstrap: self-locate -> source shell-env -> fail loud ---
# shellcheck source=lib/env_bootstrap.sh
source "${_RD_SCRIPT_DIR}/lib/env_bootstrap.sh" || exit 1
# shellcheck source=lib/temp.sh
source "${_RD_SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/config_loader.sh
source "${_RD_SCRIPT_DIR}/lib/config_loader.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_RD_SCRIPT_DIR}/lib/pp_run_ops.sh"

_rd_base="$(pgai_project_temp_dir "${PGAI_PROJECT_NAME:-}")"

# start and wait take the default bound from kanban.cfg when no --seconds was
# given. It goes straight after the form name, so any spelling of --seconds
# later on the line would still win.
_rd_args=("$@")
if [[ "$_rd_has_seconds" == "false" && ( "${1:-}" == "start" || "${1:-}" == "wait" ) ]]; then
    _rd_seconds="$(config_testing_detached_wait_seconds "${PGAI_AGENT_KANBAN_ROOT_PATH}/kanban.cfg")"
    _rd_args=("$1" --seconds "$_rd_seconds" "${@:2}")
fi

_rd_rc=0
pp_run_ops pgai_agent_kanban.lib.detached_run --base "$_rd_base" "${_rd_args[@]}" || _rd_rc=$?
exit "$_rd_rc"
