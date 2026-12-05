#!/usr/bin/env bash
# debug_log_cap.sh -- keeps a dashboard loop's debug log under its size cap.
#
# Every pane loop (lib/cadence.sh) and the status-bottom loop
# (status-bottom-loop.sh) append to one debug log for their whole lifetime,
# and a stream pane's renderer holds that log open in append mode. A loop
# calls dashboard_debug_log_cap_init once with its log, then
# dashboard_debug_log_cap_tick after every interval wait. At most once per
# check interval (60 seconds) the tick reads the log's size; a log larger
# than the cap is copied to <log>.1 -- replacing an older copy, so one .1 is
# ever kept -- and then truncated in place. The log is never renamed: a
# writer holding it open in append mode goes on writing to the same file,
# at its new end.
#
# The cap, in bytes: PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES, else
# [dashboard] pane_debug_log_max_bytes in the kanban root's kanban.cfg
# (PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT), else 1048576. An absent
# or blank value takes the default; a value that is not a whole number of
# at least 1 takes the default, narrated to the log as the other
# [dashboard] keys a loop reads are.
#
# Cost: a tick between checks is builtins only. A check starts one `stat`;
# an over-size log adds one `cp`. Init checks at once, so a log a previous
# session left over the cap is capped when the loop starts.
#
# Test-only: PGAI_DASHBOARD_DEBUG_LOG_CHECK_SECONDS, a whole number of at
# least 1, replaces the 60-second check interval. Unset in production.
#
# SOURCE THIS FILE; do not execute it.

# Include guard: safe to source multiple times.
[[ -n "${_PGAI_DASHBOARD_DEBUG_LOG_CAP_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_DEBUG_LOG_CAP_SH_LOADED=1

_PGAI_DASHBOARD_DEBUG_LOG_CAP_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

#: The cap when PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES and [dashboard]
#: pane_debug_log_max_bytes are both unset (config_loader.sh's Key Registry).
_PGAI_DEBUG_LOG_CAP_DEFAULT_BYTES=1048576
#: Seconds between two size checks of the same loop's log.
_PGAI_DEBUG_LOG_CAP_CHECK_SECONDS=60

# The loop's capped log, its cap, its check interval and the epoch second
# its next size check is due.
_PGAI_DEBUG_LOG_CAP_PATH=""
_PGAI_DEBUG_LOG_CAP_MAX_BYTES="$_PGAI_DEBUG_LOG_CAP_DEFAULT_BYTES"
_PGAI_DEBUG_LOG_CAP_EVERY="$_PGAI_DEBUG_LOG_CAP_CHECK_SECONDS"
_PGAI_DEBUG_LOG_CAP_NEXT=0

# ---------------------------------------------------------------------------
# dashboard_debug_log_max_bytes <debug log>
# Echoes the cap in bytes (see the header for the resolution order). A value
# that is not a whole number of at least 1 falls back to the default,
# narrated to <debug log>.
# ---------------------------------------------------------------------------
dashboard_debug_log_max_bytes() {
    local debug_log="${1:-/dev/null}" value="${PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES:-}"
    local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-${KANBAN_ROOT:-}}"
    if [[ -z "$value" && -n "$root" ]]; then
        if ! declare -F read_ini_into >/dev/null 2>&1; then
            # shellcheck source=../../lib/ini_parser.sh
            source "${_PGAI_DASHBOARD_DEBUG_LOG_CAP_SH_DIR}/../../lib/ini_parser.sh" 2>/dev/null
        fi
        if declare -F read_ini_into >/dev/null 2>&1; then
            read_ini_into value "${root}/kanban.cfg" dashboard pane_debug_log_max_bytes 1048576 2>/dev/null \
                || value=""
        fi
    fi
    value="${value//[[:space:]]/}"
    [[ -n "$value" ]] || value="$_PGAI_DEBUG_LOG_CAP_DEFAULT_BYTES"
    if [[ ! "$value" =~ ^[0-9]+$ ]] || (( 10#$value < 1 )); then
        printf 'cadence-loop: pane_debug_log_max_bytes %q is not a whole number of bytes >= 1; using %s\n' \
            "$value" "$_PGAI_DEBUG_LOG_CAP_DEFAULT_BYTES" >>"$debug_log" 2>/dev/null
        value="$_PGAI_DEBUG_LOG_CAP_DEFAULT_BYTES"
    fi
    printf '%s\n' "$(( 10#$value ))"
}

# ---------------------------------------------------------------------------
# dashboard_debug_log_cap_apply <debug log> <max bytes>
# When <debug log> is a regular file larger than <max bytes>: copies it to
# <debug log>.1 (overwriting an older copy) and truncates it in place, then
# appends one line naming the copy. Anything that is not a regular file
# (/dev/null, a log that is gone) is left alone. A failed copy still
# truncates -- the cap protects the disk -- and says so in the log.
# ---------------------------------------------------------------------------
dashboard_debug_log_cap_apply() {
    local debug_log="$1" max_bytes="$2" size copied="copied to"
    [[ -f "$debug_log" ]] || return 0
    size="$(stat -c %s -- "$debug_log" 2>/dev/null)" || return 0
    [[ "$size" =~ ^[0-9]+$ ]] && (( size > max_bytes )) || return 0
    cp -f -- "$debug_log" "${debug_log}.1" 2>/dev/null || copied="could not copy it to"
    # Truncate through a redirection: the file keeps its inode, so a writer
    # holding it open in append mode writes on at the new end.
    { : >"$debug_log"; } 2>/dev/null || return 0
    printf '%(%Y-%m-%dT%H:%M:%S%z)T cadence-loop: debug log reached %s bytes (cap %s); %s %s and truncated it\n' \
        -1 "$size" "$max_bytes" "$copied" "${debug_log##*/}.1" >>"$debug_log" 2>/dev/null
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_debug_log_cap_init <debug log>
# Records <debug log> as this loop's capped log, resolves its cap and check
# interval, and checks it at once. Call once per loop, before its first
# interval wait.
# ---------------------------------------------------------------------------
dashboard_debug_log_cap_init() {
    _PGAI_DEBUG_LOG_CAP_PATH="${1:-}"
    _PGAI_DEBUG_LOG_CAP_MAX_BYTES="$(dashboard_debug_log_max_bytes "$_PGAI_DEBUG_LOG_CAP_PATH")"
    _PGAI_DEBUG_LOG_CAP_EVERY="$_PGAI_DEBUG_LOG_CAP_CHECK_SECONDS"
    local every="${PGAI_DASHBOARD_DEBUG_LOG_CHECK_SECONDS:-}"
    if [[ "$every" =~ ^[0-9]+$ ]] && (( 10#$every >= 1 )); then
        _PGAI_DEBUG_LOG_CAP_EVERY="$(( 10#$every ))"
    fi
    _PGAI_DEBUG_LOG_CAP_NEXT=0
    dashboard_debug_log_cap_tick
}

# ---------------------------------------------------------------------------
# dashboard_debug_log_cap_tick [<now>]
# Checks the log dashboard_debug_log_cap_init recorded once its next check
# is due, and schedules the one after. <now> (epoch seconds) defaults to
# the current time, read with a builtin. Between checks it starts no
# process. Does nothing before init.
# ---------------------------------------------------------------------------
dashboard_debug_log_cap_tick() {
    [[ -n "$_PGAI_DEBUG_LOG_CAP_PATH" ]] || return 0
    local now="${1:-}"
    [[ -n "$now" ]] || printf -v now '%(%s)T' -1
    (( now >= _PGAI_DEBUG_LOG_CAP_NEXT )) || return 0
    _PGAI_DEBUG_LOG_CAP_NEXT=$(( now + _PGAI_DEBUG_LOG_CAP_EVERY ))
    dashboard_debug_log_cap_apply "$_PGAI_DEBUG_LOG_CAP_PATH" "$_PGAI_DEBUG_LOG_CAP_MAX_BYTES"
}
