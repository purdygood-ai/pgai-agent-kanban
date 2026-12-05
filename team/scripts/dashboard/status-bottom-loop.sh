#!/usr/bin/env bash
# status-bottom-loop.sh — renders the dashboard's bottom status line into a
# tmux option on a fixed cadence, so the status bar never forks a job.
#
# create.sh starts one of these per dashboard session, in the background,
# right after it creates the session. The loop renders <renderer> once at
# start, then every <interval> seconds while at least one client is attached
# to the session, and stores each rendered line in the session's
# <option> (default @pgai_status_bottom). status-format[2] reads that option
# as #{@pgai_status_bottom}, or as #{T:@pgai_status_bottom} when create.sh
# starts the loop in change mode, which tmux expands with no fork -- unlike a
# #(...) job, which tmux re-runs on almost every status redraw, once per
# attached client. While no client is attached the loop renders nothing; it
# only checks again every <interval> seconds. Whether a client is attached
# is lib/cadence.sh's dashboard_pane_visible, asked about the session's
# active pane -- the one visibility decision every dashboard loop uses.
#
# The loop ends with its session: it exits at the first check that finds the
# session gone, or a different session now carrying the same name (the
# session id it started with no longer matches). It never outlives the
# session by more than one <interval>.
#
# A render that prints nothing -- the renderer was killed, failed before it
# printed, or had nothing to say -- leaves the previous line in place: the
# option always holds the most recent non-empty render, so the bar never
# blanks between two good renders. A render that prints a line is stored
# whatever its exit status.
#
# <renderer>'s stderr is appended to
# $(dashboard_state_dir logs)/status-bottom.log (lib/state_dir.sh, under
# <kanban root>/logs/dashboard) rather than reaching
# the status bar, together with one note per empty render naming the
# renderer's exit status. The loop keeps that log under [dashboard]
# pane_debug_log_max_bytes (lib/debug_log_cap.sh): checked at most once a
# minute, an over-size log is copied to status-bottom.log.1 and truncated
# in place.
#
# CHANGE MODE (--redraw change or change+slow)
# --------------------------------------------
# Rendering every <interval> only keeps the clock moving. Once tmux draws
# the clock itself (status-format "#{T:@pgai_status_bottom}" over
# status-bottom.sh --tmux-format), the loop can skip every render that
# would print the same line. In change mode, a tick while a client is
# attached renders only when one of these holds, as lib/cadence_redraw.sh
# decides it for a change pane:
#   - a file in the renderer's input sets changed since the last render
#     (lib/pane_inputs.sh: Control, Work and Tags of every registered
#     project for status-bottom.sh), tested with builtins only;
#   - change+slow: PGAI_DASHBOARD_SLOW_REFRESH_SECONDS ([dashboard]
#     slow_refresh_seconds, default 30) have passed since the last render;
#   - PGAI_DASHBOARD_FULL_REPAINT_SECONDS ([dashboard]
#     full_repaint_seconds, default 60) have passed since the last render;
#   - the activation signal arrived: PGAI_DASHBOARD_LOOP_SIGNAL (default
#     USR2) or USR1. It cuts the wait short. The loop registers its pid
#     under lib/cadence.sh dashboard_cadence_status_loop_key, and
#     activation-hook-sender.sh wakes it on every client attach and window
#     switch;
#   - the last render failed: it exited non-zero or printed nothing.
# A render runs tmux set-option only when its line differs from the line
# the loop last set, so an idle tick starts no render and no set-option:
# only the interval sleep and the two tmux queries (session, attached):
# five processes.
# The gather stamp sits under $(dashboard_state_dir loops) and is
# removed, with the registration, when the loop exits.
#
# Under the off-switch -- PGAI_DASHBOARD_REDRAW_ON_CHANGE=false, else
# [dashboard] redraw_on_change = false in kanban.cfg -- and with
# --redraw periodic (the default), the loop renders and sets the option on
# every interval while a client is attached, as described above.
#
# Usage:
#   status-bottom-loop.sh --session NAME --interval N [--option NAME] \
#       [--redraw CLASS] -- <renderer> [args...]
#
# Flags:
#   --session NAME   The tmux session whose option is written and whose
#                    lifetime bounds the loop (required)
#   --interval N     Seconds between renders while a client is attached; a
#                    whole number from 1 to 3600 (required; create.sh passes
#                    its PGAI_DASHBOARD_REFRESH_SECONDS value). In change
#                    mode, the seconds between change tests instead.
#   --option NAME    The tmux user option to write (default:
#                    @pgai_status_bottom)
#   --redraw CLASS   periodic (default): render every interval. change:
#                    render only on a change, a full repaint, the
#                    activation signal or after a failed render.
#                    change+slow: as change, and on a slow tick too. Use
#                    change or change+slow only with a renderer whose line
#                    tmux completes (#{T:...} over --tmux-format): the loop
#                    no longer renders to move the clock.
#   -h, --help       Show this help and exit 0
#
# Exit codes:
#   0   The session ended (the normal way out), or --help.
#   1   The root prelude (lib/env_bootstrap.sh) refused, e.g. a --kanban-root
#       with no directory after it; the loop never starts.
#   2   A usage error: a missing or malformed flag, or no renderer.
#   129, 130, 143   Change mode only: ended by SIGHUP, SIGINT or SIGTERM
#                   (the pending sleep is reaped first).

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

set -uo pipefail
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/cadence.sh
source "${SCRIPT_DIR}/lib/cadence.sh"

SESSION=""
INTERVAL=""
OPTION="@pgai_status_bottom"
REDRAW="periodic"

_usage_error() {
    printf 'status-bottom-loop.sh: %s\n' "$1" >&2
    printf 'Usage: status-bottom-loop.sh --session NAME --interval N [--option NAME] [--redraw CLASS] -- <renderer> [args...]\n' >&2
    exit 2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --session)
            [[ $# -ge 2 ]] || _usage_error "--session needs a value"
            SESSION="$2"
            shift 2
            ;;
        --interval)
            [[ $# -ge 2 ]] || _usage_error "--interval needs a value"
            INTERVAL="$2"
            shift 2
            ;;
        --option)
            [[ $# -ge 2 ]] || _usage_error "--option needs a value"
            OPTION="$2"
            shift 2
            ;;
        --redraw)
            [[ $# -ge 2 ]] || _usage_error "--redraw needs a value"
            REDRAW="$2"
            shift 2
            ;;
        --)
            shift
            break
            ;;
        *)
            _usage_error "unknown argument: $1"
            ;;
    esac
done

[[ -n "$SESSION" ]] || _usage_error "--session is required"
[[ "$INTERVAL" =~ ^[0-9]+$ ]] && (( INTERVAL >= 1 && INTERVAL <= 3600 )) \
    || _usage_error "--interval must be a whole number from 1 to 3600, got '${INTERVAL}'"
[[ "$OPTION" == @* ]] || _usage_error "--option must name a tmux user option (starting with @), got '${OPTION}'"
dashboard_cadence_redraw_class_valid "$REDRAW" \
    || _usage_error "--redraw must be one of: ${PGAI_DASHBOARD_REDRAW_CLASSES}, got '${REDRAW}'"
[[ $# -gt 0 ]] || _usage_error "a renderer command is required after --"

STDERR_LOG="/dev/null"
_log_dir="$(dashboard_state_dir logs 2>/dev/null)" && [[ -w "$_log_dir" ]] \
    && STDERR_LOG="${_log_dir}/status-bottom.log"
unset _log_dir
dashboard_debug_log_cap_init "$STDERR_LOG"

# "=NAME:" names the session exactly (never as a prefix of another name)
# and resolves as a target pane too, which display-message and set-option
# take. tmux answers a query against a missing session with an empty
# expansion, so a session that is gone reads as an empty session id.
TARGET="=${SESSION}:"

SESSION_ID="$(tmux display-message -p -t "$TARGET" '#{session_id}' 2>/dev/null)" || exit 0
[[ -n "$SESSION_ID" ]] || exit 0

_render_into_option() {
    local line status
    line="$("$@" 2>>"$STDERR_LOG")"
    status=$?
    # Empty output keeps the last good line: writing it would blank the bar
    # until the next render. Only the emptiness of the output decides; a
    # non-zero exit with a line still stores the line.
    if [[ -z "$line" ]]; then
        printf '%(%Y-%m-%dT%H:%M:%S%z)T status-bottom-loop: render printed nothing (exit %d); kept the previous %s\n' \
            -1 "$status" "$OPTION" >>"$STDERR_LOG" 2>/dev/null
        return 0
    fi
    tmux set-option -q -t "$TARGET" "$OPTION" "$line" 2>/dev/null
}

# ---------------------------------------------------------------------------
# Change mode (see CHANGE MODE above). It shares lib/cadence.sh's interval
# wait and end-of-loop reaping, which read the two variables below, and
# lib/cadence_redraw.sh's render test, gather and settling.
# ---------------------------------------------------------------------------
_pgai_cadence_activated=0
_pgai_cadence_sleep_pid=""
LAST_SET=""
LAST_SET_KNOWN=0
REGISTRY=""

_on_activate() {
    _pgai_cadence_activated=1
    if [[ -n "$_pgai_cadence_sleep_pid" ]]; then
        kill "$_pgai_cadence_sleep_pid" 2>/dev/null || true
    fi
}

_change_mode_exit() {
    if [[ -n "$REGISTRY" ]] && [[ "$(head -n 1 "$REGISTRY" 2>/dev/null)" == "$$" ]]; then
        rm -f -- "$REGISTRY" 2>/dev/null
    fi
    dashboard_cadence_redraw_cleanup
}

# One render: the gather (the stamp's time set just before the renderer
# starts), the render, set-option only for a line that differs from the
# last one set, then the settling (a failed render puts the stamp back and
# makes the next tick render again).
_render_on_change() {
    local line status
    dashboard_cadence_gather
    line="$("$@" 2>>"$STDERR_LOG")"
    status=$?
    _PGAI_CADENCE_RENDER_STATUS="$status"
    _PGAI_CADENCE_RENDER_OK=1
    (( status == 0 )) || _PGAI_CADENCE_RENDER_OK=0
    if [[ -z "$line" ]]; then
        _PGAI_CADENCE_RENDER_OK=0
        printf '%(%Y-%m-%dT%H:%M:%S%z)T status-bottom-loop: render printed nothing (exit %d); kept the previous %s\n' \
            -1 "$status" "$OPTION" >>"$STDERR_LOG" 2>/dev/null
    elif [[ "$LAST_SET_KNOWN" != "1" || "$line" != "$LAST_SET" ]]; then
        if tmux set-option -q -t "$TARGET" "$OPTION" "$line" 2>/dev/null; then
            LAST_SET="$line"
            LAST_SET_KNOWN=1
        else
            _PGAI_CADENCE_RENDER_OK=0
        fi
    fi
    dashboard_cadence_settle
}

_run_change_mode() {
    local stamp woken
    [[ -z "$_PGAI_CADENCE_ON_CHANGE_NOTE" ]] \
        || printf '%s\n' "$_PGAI_CADENCE_ON_CHANGE_NOTE" >>"$STDERR_LOG" 2>/dev/null
    # shellcheck source=lib/pane_inputs.sh
    source "${SCRIPT_DIR}/lib/pane_inputs.sh"
    trap _on_activate "${PGAI_DASHBOARD_PANE_SIGNAL:-USR1}"
    trap _on_activate "$PGAI_DASHBOARD_LOOP_SIGNAL"
    trap '_dashboard_cadence_end_loop 129' HUP
    trap '_dashboard_cadence_end_loop 143' TERM
    trap '_dashboard_cadence_end_loop 130' INT
    trap _change_mode_exit EXIT
    # Registered only once the handler exists, so a wake never meets the
    # default (terminate) disposition. Best-effort: an unwritable registry
    # leaves the loop unwakeable, still rendering on its own ticks.
    REGISTRY="$(dashboard_cadence_loop_registry_path "$(dashboard_cadence_status_loop_key "$SESSION")" 2>/dev/null)" \
        && { printf '%s\n' "$$" > "$REGISTRY"; } 2>/dev/null || REGISTRY=""
    stamp="$(dashboard_cadence_gather_stamp_path "$(dashboard_cadence_status_loop_key "$SESSION")" "$$" 2>/dev/null)" \
        || stamp=""
    dashboard_cadence_redraw_init "$REDRAW" "$stamp" "$STDERR_LOG" -- "$@"

    # One render at start, so the line is there the moment a client attaches.
    _render_on_change "$@"
    while true; do
        _dashboard_cadence_wait "$INTERVAL"
        # Reset before the queries and the render: an activation that lands
        # during either still cuts the next wait short.
        woken="$_pgai_cadence_activated"
        _pgai_cadence_activated=0
        dashboard_debug_log_cap_tick
        # The redirection sits outside the substitution: inside it, bash
        # would fork once more before starting tmux.
        { _session_now="$(tmux display-message -p -t "$TARGET" '#{session_id}')"; } 2>/dev/null || break
        [[ "$_session_now" == "$SESSION_ID" ]] || break
        [[ "$(dashboard_pane_visible "$TARGET")" == "1" ]] || continue
        if [[ "$woken" == "1" ]] || dashboard_cadence_render_due; then
            _render_on_change "$@"
        fi
    done
    exit 0
}

if [[ "$REDRAW" != "periodic" ]] && dashboard_cadence_redraw_on_change; then
    _run_change_mode "$@"
fi

# One render at start, so the line is there the moment a client attaches.
_render_into_option "$@"

while sleep "$INTERVAL"; do
    dashboard_debug_log_cap_tick
    _session_now="$(tmux display-message -p -t "$TARGET" '#{session_id}' 2>/dev/null)" || break
    [[ "$_session_now" == "$SESSION_ID" ]] || break
    # The session's active pane is visible exactly when a client is attached.
    [[ "$(dashboard_pane_visible "$TARGET")" == "1" ]] || continue
    _render_into_option "$@"
done
exit 0
