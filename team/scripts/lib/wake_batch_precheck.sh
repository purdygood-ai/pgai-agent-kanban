#!/usr/bin/env bash
# team/scripts/lib/wake_batch_precheck.sh
#
# The tests wake-batch.sh makes before it starts any batch, and the one
# firing line it writes per firing. Every function here runs on shell
# builtins alone: none starts a program or creates a file, and the only
# file any of them reads is the idle stamp, with mapfile (a file test, -f
# or -nt, is not a read), so a firing that stops on one of these tests
# costs only the bootstrap (lib/env_bootstrap.sh and wake-batch.sh's own
# readlink / dirname calls), and a project skipped by one costs nothing
# more.
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines one
# variable and the functions below and nothing else.
#
#   WAKE_BATCH_CHAIN_AGENTS
#       The chain roles, space-separated: the agents whose firings these
#       tests apply to. bug and overwatch firings (also in
#       WAKE_VALID_AGENTS, lib/wake_agents.sh) are not pre-checked.
#
#   wake_batch_precheck_parse <args...>
#       Read a wake-batch.sh argument list the way the provider wake entry
#       (lib/wake_entry.sh) reads it, and set:
#         WAKE_BATCH_PRECHECK_AGENT  the agent named: the last --agent=X,
#                                    --agent X or -a X, else the first
#                                    positional word; empty when none.
#                                    Not validated: wake_batch_guard_agent
#                                    (lib/wake_batch_guard.sh) stays the
#                                    authority on whether the name is known.
#         WAKE_BATCH_PRECHECK_SLEEP  the stagger in whole seconds: the last
#                                    --sleep=N, --sleep N or -s N read as
#                                    base-10 digits; 0 when none is given or
#                                    the value is empty; empty when the value
#                                    is not digits (the batch refuses it).
#         WAKE_BATCH_PRECHECK_HELP   true when --help or -h is present.
#
#   wake_batch_precheck_is_chain_agent <agent>
#       Return 0 when <agent> is one of WAKE_BATCH_CHAIN_AGENTS, else 1.
#
#   wake_batch_precheck_global_halt <kanban_root>
#       Return 0 when <kanban_root>/HALT is a file (the fleet-wide stop the
#       wake entry and wake_common_run also test), setting
#       WAKE_BATCH_PRECHECK_HALT_PATH to its path; 1 otherwise.
#
#   wake_batch_precheck_halt_marker_path <kanban_root> <agent> <project>
#       Set WAKE_BATCH_PRECHECK_MARKER_PATH to the (<agent>, <project>) halt
#       marker, <kanban_root>/locks/wake-halt-<agent>-<project>.stamp. The
#       batch writes and removes it (lib/wake_halt_marker.sh); this file
#       only tests it.
#
#   wake_batch_precheck_idle_stamp_path <kanban_root> <agent> <project>
#       Set WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH to the (<agent>, <project>)
#       idle stamp, <kanban_root>/locks/wake-idle-<agent>-<project>.stamp.
#       The batch writes and removes it; its format is stated in the header
#       of lib/wake_idle_stamp.sh.
#
#   wake_batch_precheck_project_halt <kanban_root> <agent> <project>
#       Return 0 when the firing skips <project> for its HALT: the file
#       <kanban_root>/projects/<project>/HALT exists, the halt marker exists,
#       and none of the project's HALT and release-state.md and the
#       install's kanban.cfg and projects.cfg is newer than the marker
#       (-nt). Sets WAKE_BATCH_PRECHECK_HALT_PATH to the HALT's path. Return
#       1, and the firing starts the batch as before, in every other case,
#       and also when the environment sets IDLE_FULL_PASS_MINUTES to 0 or to
#       anything that is not digits (the variable overrides [wake]
#       idle_full_pass_minutes, so the batch would remove the marker).
#       kanban.cfg is in the list because this test cannot read it: setting
#       idle_full_pass_minutes = 0 there makes it newer than the marker, the
#       next batch reads the setting and removes the marker, and every later
#       firing starts the batch. projects.cfg is in the list so that
#       disabling a halted project is narrated by the next firing as before.
#
#   wake_batch_precheck_idle_skip <kanban_root> <agent> <project>
#       Return 0 when the firing skips <project> because nothing changed
#       since its last clean idle pass: the (<agent>, <project>) idle stamp
#       is a file, read whole with mapfile; its line 1 is an expiry in epoch
#       seconds that $EPOCHSECONDS is still below; it lists at least one
#       path, every one absolute and still existing; and none is newer than
#       the stamp (-nt, to the nanosecond the file system keeps). Sets
#       WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH to the stamp's path. Return 1,
#       and the firing starts the batch as before, in every other case: no
#       stamp; one that cannot be read; an empty one; one cut short (a line
#       without its closing newline -- the writer ends every line with one);
#       an expiry that is not a whole number or has passed; a path that is
#       relative, missing or newer; and an environment IDLE_FULL_PASS_MINUTES
#       of 0 or anything that is not digits, as for the project HALT above.
#       A [wake] idle_full_pass_minutes = 0 set in kanban.cfg needs no read
#       here: kanban.cfg is in every stamp's list, so the edit makes it newer
#       and the batch that then runs removes the stamp. The queue is not read:
#       a stamp is only written after a pass that left no open entry in the
#       role's queue, or one whose project could not run at all (its dev
#       tree is missing), and any later queue write makes a listed path newer.
#       The stamp's format and its input set are lib/wake_idle_stamp.sh's.
#
#   wake_batch_precheck_firing_line <agent> <text>
#       Print "[<ISO-8601 time>] wake-batch(<agent>): <text>" to stdout, the
#       time in the form `date -Iseconds` gives, taken with printf's %(...)T.
#
#   wake_batch_precheck_done_line <agent> <reason>
#       The firing line of a firing that starts no batch:
#       "... wake-batch(<agent>): done: completed=0 reason="<reason>"", the
#       shape the schedule band (dashboard/status-band.sh) reads a result
#       from.

WAKE_BATCH_CHAIN_AGENTS="pm coder writer tester cm po"

wake_batch_precheck_parse() {
    local agent="" positional="" sleep_raw=""
    WAKE_BATCH_PRECHECK_HELP=false
    # The flag set mirrors wake_batch_guard_agent and the wake entry's own
    # argument loop: keep the value-taking options in step with theirs.
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --help|-h) WAKE_BATCH_PRECHECK_HELP=true; shift ;;
            --agent=*) agent="${1#--agent=}"; shift ;;
            --agent|-a) agent="${2:-}"; shift; [[ $# -gt 0 ]] && shift ;;
            --sleep=*) sleep_raw="${1#--sleep=}"; shift ;;
            --sleep|-s)
                sleep_raw="${2:-}"
                shift
                [[ $# -gt 0 ]] && shift
                ;;
            --max-tasks) shift; [[ $# -gt 0 ]] && shift ;;
            -*) shift ;;
            *) [[ -n "$positional" ]] || positional="$1"; shift ;;
        esac
    done
    WAKE_BATCH_PRECHECK_AGENT="${agent:-$positional}"
    if [[ -z "$sleep_raw" ]]; then
        WAKE_BATCH_PRECHECK_SLEEP=0
    elif [[ "$sleep_raw" =~ ^[0-9]+$ ]]; then
        # Digits are read as base 10: a leading zero ("08") is not octal.
        WAKE_BATCH_PRECHECK_SLEEP=$(( 10#$sleep_raw ))
    else
        WAKE_BATCH_PRECHECK_SLEEP=""
    fi
    return 0
}

wake_batch_precheck_is_chain_agent() {
    local name="${1:-}" known
    [[ -n "$name" ]] || return 1
    for known in $WAKE_BATCH_CHAIN_AGENTS; do
        [[ "$name" == "$known" ]] && return 0
    done
    return 1
}

wake_batch_precheck_global_halt() {
    WAKE_BATCH_PRECHECK_HALT_PATH="${1:-}/HALT"
    [[ -n "${1:-}" && -f "$WAKE_BATCH_PRECHECK_HALT_PATH" ]]
}

wake_batch_precheck_halt_marker_path() {
    WAKE_BATCH_PRECHECK_MARKER_PATH="${1:-}/locks/wake-halt-${2:-}-${3:-}.stamp"
}

wake_batch_precheck_idle_stamp_path() {
    WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH="${1:-}/locks/wake-idle-${2:-}-${3:-}.stamp"
}

# _wake_batch_precheck_env_allows_skip: return 1 when the environment's
# IDLE_FULL_PASS_MINUTES is 0 or not digits. The environment outranks
# kanban.cfg for the setting (config_loader.sh), so the batch would remove
# the marker or stamp; 0 when it is unset or a whole number above 0.
_wake_batch_precheck_env_allows_skip() {
    [[ -n "${IDLE_FULL_PASS_MINUTES:-}" ]] || return 0
    [[ "$IDLE_FULL_PASS_MINUTES" =~ ^[0-9]+$ ]] && (( 10#$IDLE_FULL_PASS_MINUTES > 0 ))
}

wake_batch_precheck_project_halt() {
    local kanban_root="${1:-}" agent="${2:-}" project="${3:-}" newer
    [[ -n "$kanban_root" && -n "$agent" && -n "$project" ]] || return 1
    local halt="${kanban_root}/projects/${project}/HALT"
    [[ -f "$halt" ]] || return 1
    _wake_batch_precheck_env_allows_skip || return 1
    wake_batch_precheck_halt_marker_path "$kanban_root" "$agent" "$project"
    [[ -f "$WAKE_BATCH_PRECHECK_MARKER_PATH" ]] || return 1
    for newer in "$halt" "${kanban_root}/projects/${project}/release-state.md" \
        "${kanban_root}/kanban.cfg" "${kanban_root}/projects.cfg"; do
        [[ "$newer" -nt "$WAKE_BATCH_PRECHECK_MARKER_PATH" ]] && return 1
    done
    WAKE_BATCH_PRECHECK_HALT_PATH="$halt"
    return 0
}

wake_batch_precheck_idle_skip() {
    local kanban_root="${1:-}" agent="${2:-}" project="${3:-}" line expiry path
    local -a lines=()
    [[ -n "$kanban_root" && -n "$agent" && -n "$project" ]] || return 1
    _wake_batch_precheck_env_allows_skip || return 1
    wake_batch_precheck_idle_stamp_path "$kanban_root" "$agent" "$project"
    local stamp="$WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH"
    [[ -f "$stamp" ]] || return 1
    # Without -t each element keeps its newline, which shows a cut-short line.
    { mapfile lines < "$stamp"; } 2>/dev/null || return 1
    (( ${#lines[@]} >= 2 )) || return 1
    for line in "${lines[@]}"; do
        [[ "$line" == *$'\n' ]] || return 1
    done
    expiry="${lines[0]%$'\n'}"
    # At most 18 digits, so the arithmetic below cannot overflow.
    [[ "$expiry" =~ ^[0-9]{1,18}$ && "${EPOCHSECONDS:-}" =~ ^[0-9]+$ ]] || return 1
    (( EPOCHSECONDS < 10#$expiry )) || return 1
    for line in "${lines[@]:1}"; do
        path="${line%$'\n'}"
        [[ "$path" == /* && -e "$path" ]] || return 1
        [[ "$path" -nt "$stamp" ]] && return 1
    done
    return 0
}

wake_batch_precheck_firing_line() {
    local agent="$1" text="$2" stamp
    printf -v stamp '%(%Y-%m-%dT%H:%M:%S%z)T' -1
    # %z gives +HHMM; `date -Iseconds`, which the wake's own log lines use,
    # gives +HH:MM.
    if [[ "$stamp" =~ ^(.*[+-][0-9][0-9])([0-9][0-9])$ ]]; then
        stamp="${BASH_REMATCH[1]}:${BASH_REMATCH[2]}"
    fi
    printf '[%s] wake-batch(%s): %s\n' "$stamp" "$agent" "$text"
}

wake_batch_precheck_done_line() {
    wake_batch_precheck_firing_line "$1" "done: completed=0 reason=\"$2\""
}
