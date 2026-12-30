#!/usr/bin/env bash
# cadence.sh — visibility-aware refresh cadence for dashboard panes.
#
# WHAT THIS DOES
# --------------
# Every dashboard pane loop (cadence-loop.sh) runs through this file, and
# this file holds the ONE function that decides whether a pane is visible:
# dashboard_pane_visible. A pane is visible only when its window is the
# session's active window AND the session has at least one attached
# client. Anything else -- another window is active, or nobody is attached
# (a detached, unattended dashboard) -- is hidden.
#
# A pane renders only while it is visible:
#   1. Arrival render: a pane renders once when its loop starts, so it
#      always has content to show.
#   2. Visible: it re-renders every <interval> seconds -- or, under the
#      change and change+slow redraw classes, at a tick only when a render
#      is due (see lib/cadence_redraw.sh).
#   3. Hidden: it suspends -- no renders at all. The loop sleeps and only
#      re-checks visibility (one tmux query, no render) every
#      <interval> x PGAI_DASHBOARD_HIDDEN_MULTIPLIER seconds, as a safety
#      net behind the activation signal below.
#   4. Activation: the activation hook (lib/activation_hook.sh /
#      activation-hook-sender.sh) wakes the loops of the window that just
#      became visible -- on a window switch and when a client attaches. The
#      wake cuts the loop's sleep short; the loop re-checks visibility and
#      renders at once if visible. A pane in the window just left notices
#      it is hidden at its next tick and suspends without rendering.
#      See "HOW A LOOP IS WOKEN" below for which signal reaches the loop.
#   5. Per-pane stagger jitter: a bounded, deterministic-per-pane one-time
#      delay before a pane's first render, so panes launched together do
#      not all tick on the same wall-clock beat.
#
# Stream panes (a renderer that never returns, e.g. logs.sh following its
# logs with `tail -F`) run under dashboard_cadence_run_stream instead: the
# renderer runs in its own process group, which is stopped (SIGSTOP) while
# the pane is hidden and continued (SIGCONT) when it becomes visible, so a
# hidden stream pane does no work either. Output a stopped stream would
# have shown is caught up when it continues.
#
# HOW A LOOP IS WOKEN
# --------------------
# pane_readiness.sh installs `trap '' PGAI_DASHBOARD_PANE_SIGNAL` (ignore)
# as every pane's LITERAL FIRST statement, so the pane's shell survives the
# activation signal from the moment it starts. cadence-loop.sh runs as a
# CHILD of that shell and inherits the ignored disposition -- and bash does
# not let a non-interactive script trap a signal that was ignored when it
# started, so the loop cannot catch PGAI_DASHBOARD_PANE_SIGNAL there. The
# loop is therefore woken with its own signal, PGAI_DASHBOARD_LOOP_SIGNAL
# (default USR2), which no pane ignores:
#   1. The loop installs its handler (for both signals -- the pane signal
#      still works when the loop is started outside a pane, as tests do).
#   2. Only THEN does it register itself: it writes its pid to
#      $(dashboard_state_dir loops)/<pane-id> (lib/state_dir.sh, under
#      <kanban root>/logs/dashboard), keyed by $TMUX_PANE.
#   3. The sender signals a pane's registered loop pid -- after checking
#      that pid is still a cadence-loop.sh process -- never a pane that has
#      not registered. A loop is never signalled before its handler exists,
#      so the default (terminate) disposition is never hit.
# The registration is removed when the loop exits.
#
# WHERE PANE IDENTITY COMES FROM
# --------------------------------
# The pane is identified at RUNTIME: tmux sets $TMUX_PANE (the pane id,
# e.g. %12) in every pane's environment, and visibility is read for that
# exact pane. The window name and pane index (for the debug log label and
# the jitter offset) come from `tmux display-message`. This lets one *_CMD
# string in create.sh be sent verbatim to more than one pane target; each
# running instance discovers its own identity.

# WHY RENDER STDERR IS CAPTURED HERE
# ------------------------------------
# In a tmux pane, stderr paints the pane's own terminal exactly like stdout
# does -- there is no separate display surface for it. lib/snapshot.sh's
# cooperative-cache narration (and any other quality-class stderr a renderer
# emits) is written on stderr BY DESIGN so it never touches stdout and keeps
# render goldens byte-identical (see snapshot.sh's own header), but running
# a renderer with stderr uncaptured inside a pane loop means that narration
# lands on the pane's display anyway, stamping the rendered columns.
# dashboard_cadence_render_once() below redirects each render's stderr to a
# pane-scoped debug log file instead -- the display stream carries ONLY
# rendered columns, and the narration survives for inspection in the log.

# Include guard: safe to source multiple times.
[[ -n "${_PGAI_DASHBOARD_CADENCE_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_CADENCE_SH_LOADED=1

# The signal that wakes a registered cadence loop (see "HOW A LOOP IS
# WOKEN" above). Must differ from PGAI_DASHBOARD_PANE_SIGNAL, which every
# pane's shell -- and so every loop started from it -- ignores.
PGAI_DASHBOARD_LOOP_SIGNAL="${PGAI_DASHBOARD_LOOP_SIGNAL:-USR2}"

_PGAI_DASHBOARD_CADENCE_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Dependency: dashboard_state_dir (lib/state_dir.sh) resolves the loop
# registry and pane debug log folders in the dashboard state folder,
# <kanban root>/logs/dashboard -- never under the temp root, so a purge of
# the temp root under a live session leaves every loop's state in place.
# Source only if not already available, so a standalone sourcing of this
# file (as team/tests/unit/test_dashboard_cadence.py does) still works.
if ! command -v dashboard_state_dir >/dev/null 2>&1; then
    # shellcheck source=state_dir.sh
    source "${_PGAI_DASHBOARD_CADENCE_SH_DIR}/state_dir.sh"
fi

# The redraw classes, the gather stamp and the once-resolved terminal
# strings a render loop paints with.
# shellcheck source=cadence_redraw.sh
source "${_PGAI_DASHBOARD_CADENCE_SH_DIR}/cadence_redraw.sh"

# The size cap on the pane debug log each loop appends to, checked at most
# once a minute (copy to <log>.1, then truncate in place).
# shellcheck source=debug_log_cap.sh
source "${_PGAI_DASHBOARD_CADENCE_SH_DIR}/debug_log_cap.sh"

# ---------------------------------------------------------------------------
# dashboard_cadence_pane_debug_log_path <pane_label>
# Echoes the absolute path of the pane-scoped debug log a running
# cadence-loop.sh instance appends its renderer's stderr to. One file per
# pane label (e.g. "visibility.0"), in the dashboard state folder's logs/
# (dashboard_state_dir logs) -- removed with the rest of that folder when
# kill.sh kills the last dashboard session. The loop keeps it under
# [dashboard] pane_debug_log_max_bytes (lib/debug_log_cap.sh), keeping one
# <pane-label>.log.1 copy.
#
# <pane_label> is sanitized to a safe filesystem basename: characters
# outside [A-Za-z0-9._-] become "_", and an empty or dot-only result (e.g.
# pane identity unresolved outside tmux -- see dashboard_cadence_pane_identity)
# falls back to "unknown-pane" rather than producing "." or "..", which are
# not valid single-component filenames.
# ---------------------------------------------------------------------------
dashboard_cadence_pane_debug_log_path() {
    local pane_label="${1:-}"
    local dir
    dir="$(dashboard_state_dir logs)"

    local safe
    safe="$(printf '%s' "$pane_label" | tr -c 'A-Za-z0-9._-' '_')"
    case "$safe" in
        ""|.|..) safe="unknown-pane" ;;
    esac

    printf '%s/%s.log\n' "$dir" "$safe"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_loop_registry_path <pane-id>
# Echoes the path of the file a running loop for tmux pane <pane-id> (e.g.
# "%12", the value of $TMUX_PANE) registers its pid in. The id is
# sanitized to a safe basename ("%12" -> "_12").
# ---------------------------------------------------------------------------
dashboard_cadence_loop_registry_path() {
    local pane_id="${1:?dashboard_cadence_loop_registry_path: pane id required}"
    local dir safe
    dir="$(dashboard_state_dir loops)"
    safe="$(printf '%s' "$pane_id" | tr -c 'A-Za-z0-9._-' '_')"
    printf '%s/%s\n' "$dir" "$safe"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_status_loop_key <session>
# Echoes the registry key status-bottom-loop.sh registers under for tmux
# session <session> (its change mode only), for
# dashboard_cadence_loop_registry_path and dashboard_cadence_wake_loop. A
# pane id ("%12") never takes this form, so the two never share a record.
# ---------------------------------------------------------------------------
dashboard_cadence_status_loop_key() {
    printf 'status-bottom.%s\n' "${1:?dashboard_cadence_status_loop_key: session required}"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_wake_loop <pane-id> [<script>]
# Wakes the loop registered for <pane-id> with PGAI_DASHBOARD_LOOP_SIGNAL.
# <script> is the program the registered process must be running (default
# cadence-loop.sh; status-bottom-loop.sh for a key from
# dashboard_cadence_status_loop_key). Returns 0 when a registered,
# still-running process of <script> was signalled; 1 when the key has no
# registration, or the registered pid is gone or no longer runs <script>
# (a stale file never sends a signal to an unrelated process).
# ---------------------------------------------------------------------------
dashboard_cadence_wake_loop() {
    local pane_id="${1:-}" script="${2:-cadence-loop.sh}" registry pid cmdline
    [[ -n "$pane_id" ]] || return 1
    registry="$(dashboard_cadence_loop_registry_path "$pane_id" 2>/dev/null)" || return 1
    [[ -r "$registry" ]] || return 1
    pid="$(head -n 1 "$registry" 2>/dev/null)"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null)" || return 1
    [[ "$cmdline" == *"$script"* ]] || return 1
    kill -s "$PGAI_DASHBOARD_LOOP_SIGNAL" "$pid" 2>/dev/null
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_register_loop
# Records this loop's pid under its pane's registry path (only inside a
# tmux pane, where $TMUX_PANE is set) and removes the record when the loop
# exits -- only if it still names this loop. Call it after the activation
# handler is installed. Best-effort: an unwritable registry leaves the
# loop unwakeable (it still re-checks visibility on its own schedule).
# ---------------------------------------------------------------------------
_dashboard_cadence_register_loop() {
    [[ -n "${TMUX_PANE:-}" ]] || return 0
    _PGAI_CADENCE_REGISTRY="$(dashboard_cadence_loop_registry_path "$TMUX_PANE" 2>/dev/null)" || return 0
    { printf '%s\n' "$$" > "$_PGAI_CADENCE_REGISTRY"; } 2>/dev/null || return 0
    _pgai_cadence_unregister() {
        if [[ -n "${_PGAI_CADENCE_REGISTRY:-}" ]] \
           && [[ "$(head -n 1 "$_PGAI_CADENCE_REGISTRY" 2>/dev/null)" == "$$" ]]; then
            rm -f "$_PGAI_CADENCE_REGISTRY" 2>/dev/null
        fi
    }
    trap _pgai_cadence_unregister EXIT
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_cadence_pane_identity
# Echoes "<session>\t<window>\t<pane_label>" for the pane this function
# runs inside. Falls back to empty strings when tmux cannot resolve a
# current pane (e.g. run standalone outside any tmux pane, as the
# CPU-sample test does).
# ---------------------------------------------------------------------------
dashboard_cadence_pane_identity() {
    local session window pane_index
    local -a target=()
    [[ -n "${TMUX_PANE:-}" ]] && target=(-t "${TMUX_PANE}")
    session="$(tmux display-message -p "${target[@]}" '#S' 2>/dev/null || true)"
    window="$(tmux display-message -p "${target[@]}" '#W' 2>/dev/null || true)"
    pane_index="$(tmux display-message -p "${target[@]}" '#P' 2>/dev/null || true)"
    printf '%s\t%s\t%s.%s\n' "$session" "$window" "$window" "$pane_index"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_jitter_seconds <pane_label> <bound>
# Deterministic per-pane offset in [0, bound), computed once by the caller
# and applied only before the loop's first render — never re-rolled on
# later ticks (see dashboard_cadence_run_loop). bound <= 0 disables jitter
# (echoes 0).
#
# <pane_label> is "<window>.<pane_index>" (dashboard_cadence_pane_identity's
# shape). The offset is (hash(window) + pane_index) mod bound rather than a
# hash of the whole label string, so that within a single window, any two
# panes with consecutive tmux pane indices (the common "launched together"
# case — e.g. "visibility.0" and "visibility.1") are GUARANTEED distinct
# offsets for any bound >= 2, not merely "distinct with high probability".
# A window with more panes than <bound> still wraps (e.g. bound=3 gives
# visibility.0 and visibility.3 the same offset), which is an accepted
# trade-off against keeping the bound small enough to never meaningfully
# delay a pane's first paint.
# ---------------------------------------------------------------------------
dashboard_cadence_jitter_seconds() {
    local pane_label="${1:?dashboard_cadence_jitter_seconds: pane_label required}"
    local bound="${2:?dashboard_cadence_jitter_seconds: bound required}"

    if [[ ! "$bound" =~ ^[0-9]+$ ]] || [[ "$bound" -le 0 ]]; then
        echo 0
        return 0
    fi

    local window_part="${pane_label%.*}"
    local index_part="${pane_label##*.}"
    if [[ ! "$index_part" =~ ^[0-9]+$ ]]; then
        index_part=0
    fi

    local window_hash
    window_hash="$(printf '%s' "$window_part" | cksum | awk '{print $1}')"
    echo $(( (window_hash + index_part) % bound ))
}

# ---------------------------------------------------------------------------
# dashboard_pane_visible [<pane-target>]
# THE visibility decision for every dashboard pane. Echoes "1" when the
# pane's window is its session's active window AND the session has at
# least one attached client; echoes "0" otherwise (another window is
# active, or no client is attached -- a detached dashboard shows nobody
# anything, so every pane is hidden).
#
# <pane-target> defaults to $TMUX_PANE, the id tmux gives every pane's
# environment. One `tmux display-message` call answers both halves for
# that exact pane, so window names (which may contain spaces, as the
# "drill-N: <project>" windows do) never have to be matched.
#
# Tolerant of an unresolvable pane (no tmux context at all, or a session
# torn down mid-query): echoes "1", so a pane that cannot tell is never
# silently starved.
#
# Test-only override: PGAI_DASHBOARD_CADENCE_FORCE_STATE, when set to
# "active" or "hidden", short-circuits the tmux query; when set to
# "file:<path>", the state ("active" or "hidden") is read from <path> on
# every call, so a test can change it while a loop runs. Unset in
# production.
# ---------------------------------------------------------------------------
dashboard_pane_visible() {
    local forced="${PGAI_DASHBOARD_CADENCE_FORCE_STATE:-}"
    if [[ "$forced" == file:* ]]; then
        forced="$(cat "${forced#file:}" 2>/dev/null || true)"
        forced="${forced//[[:space:]]/}"
    fi
    case "$forced" in
        active) echo 1; return 0 ;;
        hidden) echo 0; return 0 ;;
    esac

    local target="${1:-${TMUX_PANE:-}}"
    if [[ -z "$target" ]]; then
        echo 1
        return 0
    fi

    # A plain command substitution, never a process substitution: callers
    # run this function inside `$(...)`, whose subshell exits as soon as
    # this function returns -- a process substitution's child would outlive
    # it and be left for PID 1 to reap. A command substitution is waited for
    # before the next line runs.
    local reply attached active
    reply="$(tmux display-message -p -t "$target" '#{session_attached} #{window_active}' 2>/dev/null)"
    if ! read -r attached active <<<"$reply" \
       || [[ ! "$attached" =~ ^[0-9]+$ ]]; then
        echo 1
        return 0
    fi
    if [[ "$attached" -gt 0 && "$active" == "1" ]]; then
        echo 1
    else
        echo 0
    fi
}

# ---------------------------------------------------------------------------
# dashboard_cadence_render_once <debug_log_path> -- <renderer argv...>
# Flicker-free redraw: runs the renderer to completion with its stdout
# captured, then paints the frame in one write -- cursor-home, each line of
# the output followed by a clear-to-end-of-line (erasing stale trailing
# characters from the previous, possibly-wider render) and separated from
# the next by a newline, with none after the last, then clear-below
# (dashboard_cadence_paint_frame, lib/cadence_redraw.sh). At most the
# pane's row count of lines is painted: the first ones, or the last ones
# when the loop runs with --tail (dashboard_cadence_set_tail), so the pane
# never scrolls. A last line with no newline is not painted. The three strings are
# resolved once per loop (dashboard_cadence_terminal_strings), never per
# line. The renderer's exit status is left in _PGAI_CADENCE_RENDER_STATUS.
# A renderer that exits non-zero or prints nothing has failed
# (_PGAI_CADENCE_RENDER_OK 0): what it printed is dropped and the last good
# frame is painted with the failure footer as its last line
# (dashboard_cadence_paint_failure, lib/cadence_redraw.sh).
#
# The output is captured by a plain command substitution, never a process
# substitution inside one (its child would outlive the substitution's
# subshell; see dashboard_pane_visible). A "." and the exit status follow
# the output inside the substitution, so trailing empty lines survive it.
#
# The renderer's STDERR is appended to <debug_log_path> instead of being
# left connected to this loop's own stderr (which, inside a tmux pane, IS
# the pane's display -- see this file's "WHY RENDER STDERR IS CAPTURED
# HERE" header); so is bash's own warning about a NUL byte in the output.
# <debug_log_path> is resolved once by the caller
# (dashboard_cadence_run_loop), which already verified it is writable
# (falling back to /dev/null otherwise), so the redirection here can never
# itself fail and block a render.
# ---------------------------------------------------------------------------
dashboard_cadence_render_once() {
    local debug_log="${1:?dashboard_cadence_render_once: debug_log_path required}"
    shift
    [[ "${1:-}" == "--" ]] && shift

    dashboard_cadence_terminal_strings
    local output body=""
    { output="$("$@" 2>>"$debug_log"; printf '.%s' "$?")"; } 2>>"$debug_log"
    _PGAI_CADENCE_RENDER_STATUS="${output##*.}"
    output="${output%.*}"
    if [[ "$_PGAI_CADENCE_RENDER_STATUS" != "0" || -z "$output" ]]; then
        _PGAI_CADENCE_RENDER_OK=0
        dashboard_cadence_paint_failure "$_PGAI_CADENCE_RENDER_STATUS" "$debug_log"
        return 0
    fi
    _PGAI_CADENCE_RENDER_OK=1
    [[ "$output" == *$'\n'* ]] && body="${output%$'\n'*}"$'\n'
    _PGAI_CADENCE_LAST_FRAME="$body"
    dashboard_cadence_paint_frame "$body"
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_debug_log
# Resolves this pane's debug log target ONCE for a loop's whole lifetime
# and verifies it is writable now. A pane whose target cannot be written
# (missing/unwritable parent, read-only filesystem) falls back to
# /dev/null, so it still renders -- it just loses the narration. stderr is
# suppressed on the resolution itself: dashboard_state_dir's own `mkdir -p`
# prints a diagnostic on an unwritable kanban root, and inside a real tmux
# pane this loop's stderr IS the display.
# ---------------------------------------------------------------------------
_dashboard_cadence_debug_log() {
    local pane_label="$1" path
    path="$(dashboard_cadence_pane_debug_log_path "$pane_label" 2>/dev/null)"
    if ! { : >>"$path"; } 2>/dev/null; then
        path="/dev/null"
    fi
    printf '%s\n' "$path"
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_wait <seconds>
# Sleeps <seconds>, cut short by the activation handler. Shared by both
# loop shapes; uses the caller's _pgai_cadence_activated flag and
# _pgai_cadence_sleep_pid (see dashboard_cadence_run_loop for why the flag
# and the kill together cover every point the signal can land).
# ---------------------------------------------------------------------------
_dashboard_cadence_wait() {
    local seconds="$1" sleep_pid
    [[ "$_pgai_cadence_activated" -eq 1 ]] && return 0
    sleep "$seconds" &
    _pgai_cadence_sleep_pid=$!
    sleep_pid="$_pgai_cadence_sleep_pid"
    if [[ "$_pgai_cadence_activated" -eq 0 ]]; then
        wait "$sleep_pid" 2>/dev/null
    fi
    # Forget the pid as soon as the wait is over, so the handler never
    # signals a pid this loop has already reaped.
    _pgai_cadence_sleep_pid=""
    if [[ "$_pgai_cadence_activated" -eq 1 ]]; then
        # The activation cut the interval short: make sure the sleep is
        # gone and reap it rather than leaving it behind as an orphan.
        kill "$sleep_pid" 2>/dev/null || true
        wait "$sleep_pid" 2>/dev/null || true
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_has_exited <pid>
# True when <pid> has exited: it no longer exists, or it is a zombie
# waiting for its parent to reap it. Reads /proc without forking.
# ---------------------------------------------------------------------------
_dashboard_cadence_has_exited() {
    local stat
    { read -r stat < "/proc/$1/stat"; } 2>/dev/null || return 0
    stat="${stat##*) }"
    [[ "${stat%% *}" == "Z" ]]
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_reap <grace-seconds> [<pid>...]
# Ends each <pid> -- a child of this shell -- and reaps it before
# returning: continues it (a stopped process only acts on a signal once
# continued), sends SIGTERM, waits up to <grace-seconds> (a whole number)
# for it to exit, sends SIGKILL if it has not, then `wait`s it. A pid that
# has already gone is skipped.
# ---------------------------------------------------------------------------
_dashboard_cadence_reap() {
    local grace="$1" pid tries
    shift
    [[ $# -gt 0 ]] || return 0
    kill -CONT "$@" 2>/dev/null
    kill -TERM "$@" 2>/dev/null
    tries=$(( grace * 20 ))
    for pid in "$@"; do
        while ! _dashboard_cadence_has_exited "$pid" && (( tries-- > 0 )); do
            sleep 0.05
        done
        if ! _dashboard_cadence_has_exited "$pid"; then
            kill -KILL "$pid" 2>/dev/null
            while ! _dashboard_cadence_has_exited "$pid"; do
                sleep 0.05
            done
        fi
        wait "$pid" 2>/dev/null
    done
    return 0
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_end_group <leader-pid> <grace-seconds>
# Ends every descendant of <leader-pid> and then the leader itself, from
# the leaves up, so that each one is reaped by its own parent and none is
# orphaned to PID 1 by a parent that exited first. Returns once the leader
# has exited (the caller, its parent, reaps it), or once <grace-seconds> (a
# whole number) have been spent; the group is never left stopped. Returns
# at once, leaving the leader to the caller, where the kernel does not
# provide /proc/<pid>/task/<pid>/children.
#
# Each pass freezes the leader's process group (SIGSTOP) and waits until
# every descendant has stopped, so none can start a child between the
# census and its signal. It then queues SIGTERM for the leaves -- running
# descendants with no child of their own, exited-but-unreaped ones still
# count as children -- or, once the leader has no child left, for the
# leader, and continues the group: a signalled process dies before it runs
# another instruction, while its parent, continued, reaps it.
# ---------------------------------------------------------------------------
_dashboard_cadence_end_group() {
    local leader="$1" ticks=$(( $2 * 100 )) unsettled pid line state kids
    local -a queue members leaves
    [[ -r "/proc/${leader}/task/${leader}/children" ]] || return 0
    while (( ticks > 0 )); do
        _dashboard_cadence_has_exited "$leader" && return 0
        kill -STOP -- "-${leader}" 2>/dev/null || return 0
        while true; do
            members=()
            leaves=()
            unsettled=0
            queue=("$leader")
            while [[ ${#queue[@]} -gt 0 ]]; do
                pid="${queue[0]}"
                queue=("${queue[@]:1}")
                { read -r line < "/proc/${pid}/stat"; } 2>/dev/null || continue
                read -r state _ <<<"${line##*) }"
                [[ "$state" == [TtZX] ]] || unsettled=1
                kids=""
                { read -r kids < "/proc/${pid}/task/${pid}/children"; } 2>/dev/null
                if [[ "$pid" != "$leader" ]]; then
                    members+=("$pid")
                    [[ -z "$kids" && "$state" != [ZX] ]] && leaves+=("$pid")
                fi
                [[ -n "$kids" ]] && queue+=($kids)
            done
            (( unsettled == 0 || ticks <= 0 )) && break
            sleep 0.01
            (( ticks-- ))
        done
        if [[ ${#members[@]} -eq 0 ]]; then
            kill -TERM "$leader" 2>/dev/null
        elif [[ ${#leaves[@]} -gt 0 ]]; then
            kill -TERM "${leaves[@]}" 2>/dev/null
        fi
        kill -CONT -- "-${leader}" 2>/dev/null
        sleep 0.01
        (( ticks-- ))
    done
    kill -CONT -- "-${leader}" 2>/dev/null
    return 0
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_end_loop <exit-status>
# A loop's HUP/TERM/INT handler (a pane kill ends its loop with SIGHUP):
# ends and reaps every process the loop started that is still running --
# the pending interval sleep, a renderer cut off mid-render, a stream's
# group leader -- and only then exits with <exit-status>, running the
# loop's EXIT trap. A loop that exited first would leave those children to
# PID 1, and a PID 1 that does not reap (a container started with
# `sleep infinity`) keeps every one of them as a zombie.
#
# The children are read from /proc/<pid>/task/<pid>/children; where the
# kernel does not provide that file, the recorded interval sleep and the
# last background pid stand in for it, each only while /proc still names
# this loop as its parent (a reaped pid may already belong to another
# process).
# ---------------------------------------------------------------------------
_dashboard_cadence_end_loop() {
    local status="$1" children="/proc/$$/task/$$/children" pid stat
    local -a pids=()
    if [[ -r "$children" ]]; then
        read -r -a pids < "$children" || true
    else
        for pid in "${_pgai_cadence_sleep_pid:-}" "${!:-}"; do
            [[ -n "$pid" ]] || continue
            { read -r stat < "/proc/${pid}/stat"; } 2>/dev/null || continue
            stat="${stat##*) }"
            read -r _ stat _ <<<"$stat"
            [[ "$stat" == "$$" ]] && pids+=("$pid")
        done
    fi
    _dashboard_cadence_reap 2 "${pids[@]}"
    exit "$status"
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_hidden_seconds <active_interval> <hidden_multiplier>
# The hidden re-check interval: <active_interval> x <hidden_multiplier>.
# ---------------------------------------------------------------------------
_dashboard_cadence_hidden_seconds() {
    awk -v i="$1" -v m="$2" 'BEGIN { printf "%s", i * m }'
}

# ---------------------------------------------------------------------------
# dashboard_cadence_run_loop <active_interval> <hidden_multiplier> <jitter_bound> [<redraw>] -- <renderer argv...>
# The pane's whole lifetime: one-time jitter delay, the arrival render,
# then forever: sleep, re-check visibility, and if visible render when
# <redraw> (change, change+slow or periodic, the default; see
# lib/cadence_redraw.sh) says a render is due. The
# sleep is <active_interval> while visible and <active_interval> x
# <hidden_multiplier> while hidden (a visibility re-check only -- a hidden
# pane never renders), and PGAI_DASHBOARD_PANE_SIGNAL cuts it short.
# Each render sets the gather stamp first (dashboard_cadence_gather) and
# settles it after (dashboard_cadence_settle). The safety nets: the
# activation signal and SIGWINCH also render a visible pane at once, and
# <redraw> renders after a failed render and once the full repaint is due.
# Under the off-switch (dashboard_cadence_redraw_on_change false) every
# visible tick renders through dashboard_cadence_render_lines and none of
# the above runs; see lib/cadence_redraw.sh.
# After every wait the pane debug log is held to its size cap
# (lib/debug_log_cap.sh: checked at most once a minute).
# When the loop is ended (the pane closes: SIGHUP; or SIGTERM/SIGINT) it
# reaps the pending sleep and any renderer still running before it exits,
# and removes its gather stamp.
# ---------------------------------------------------------------------------
dashboard_cadence_run_loop() {
    local active_interval="${1:?dashboard_cadence_run_loop: active_interval required}"
    local hidden_multiplier="${2:?dashboard_cadence_run_loop: hidden_multiplier required}"
    local jitter_bound="${3:?dashboard_cadence_run_loop: jitter_bound required}"
    shift 3
    local redraw="periodic"
    if [[ $# -gt 0 && "$1" != "--" ]]; then
        redraw="$1"
        shift
    fi
    if [[ "${1:-}" == "--" ]]; then
        shift
    fi
    if ! dashboard_cadence_redraw_class_valid "$redraw"; then
        echo "dashboard_cadence_run_loop: redraw class '${redraw}' is not one of: ${PGAI_DASHBOARD_REDRAW_CLASSES}" >&2
        return 2
    fi

    local identity pane_label
    identity="$(dashboard_cadence_pane_identity)"
    pane_label="$(printf '%s' "$identity" | cut -f3)"

    local pane_debug_log hidden_interval
    pane_debug_log="$(_dashboard_cadence_debug_log "$pane_label")"
    hidden_interval="$(_dashboard_cadence_hidden_seconds "$active_interval" "$hidden_multiplier")"

    # Override the ignore-disposition pane_readiness.sh's preamble already
    # installed (see this file's header docstring for why that is safe
    # here) with a real handler. The handler never renders; it records the
    # activation in a flag and kills the pending interval sleep, if one is
    # running, so the loop re-checks visibility immediately.
    #
    # The activation hook signals this loop's pid (see "HOW A LOOP IS
    # WOKEN"), never its process group, so the background sleep does not
    # die on its own and the
    # activation is honoured only if the loop notices it. The flag and the
    # kill together cover every point the signal can land:
    #   - during a render or the visibility query: the flag is reset only
    #     after the wait, so it survives until the next wait, which then
    #     returns at once.
    #   - after the sleep is spawned but before `wait` blocks: the handler
    #     kills the recorded sleep pid, so `wait` returns at once (or the
    #     flag check ahead of `wait` skips it).
    #   - during `wait`: bash interrupts the wait to run the handler.
    local _pgai_cadence_activated=0
    local _pgai_cadence_sleep_pid=""
    _pgai_cadence_on_activate() {
        _pgai_cadence_activated=1
        if [[ -n "$_pgai_cadence_sleep_pid" ]]; then
            kill "$_pgai_cadence_sleep_pid" 2>/dev/null || true
        fi
    }
    trap _pgai_cadence_on_activate "${PGAI_DASHBOARD_PANE_SIGNAL:-USR1}"
    trap _pgai_cadence_on_activate "${PGAI_DASHBOARD_LOOP_SIGNAL}"
    # Ending the loop (a pane kill sends SIGHUP) reaps the pending sleep and
    # any renderer still running before the loop exits.
    trap '_dashboard_cadence_end_loop 129' HUP
    trap '_dashboard_cadence_end_loop 143' TERM
    trap '_dashboard_cadence_end_loop 130' INT
    _dashboard_cadence_register_loop
    # The loop's exit also removes its gather stamp (after the registration
    # trap _dashboard_cadence_register_loop installed, when it installed one).
    _pgai_cadence_loop_exit() {
        if declare -F _pgai_cadence_unregister >/dev/null 2>&1; then
            _pgai_cadence_unregister
        fi
        dashboard_cadence_redraw_cleanup
    }
    trap _pgai_cadence_loop_exit EXIT
    dashboard_debug_log_cap_init "$pane_debug_log"

    # One-time stagger, applied ONLY before the first render (never
    # re-rolled per tick — see dashboard_cadence_jitter_seconds).
    local jitter
    jitter="$(dashboard_cadence_jitter_seconds "$pane_label" "$jitter_bound")"
    if [[ "$jitter" != "0" ]]; then
        sleep "$jitter" &
        wait $! 2>/dev/null
    fi

    # The off-switch (dashboard_cadence_redraw_on_change): every visible
    # tick renders through dashboard_cadence_render_lines, with no gather
    # stamp, no input sets and no safety nets.
    local on_change=0
    if dashboard_cadence_redraw_on_change; then
        on_change=1
        [[ -z "$_PGAI_CADENCE_ON_CHANGE_NOTE" ]] \
            || printf '%s\n' "$_PGAI_CADENCE_ON_CHANGE_NOTE" >>"$pane_debug_log" 2>/dev/null
        # A resize renders at once, as an activation does.
        trap _pgai_cadence_on_activate WINCH
        local stamp
        stamp="$(dashboard_cadence_gather_stamp_path "${TMUX_PANE:-no-pane}" "$$" 2>/dev/null)" || stamp=""
        dashboard_cadence_terminal_strings
        dashboard_cadence_redraw_init "$redraw" "$stamp" "$pane_debug_log" -- "$@"
    fi

    clear
    # Arrival render: the pane always has content, visible or not.
    if (( on_change )); then
        dashboard_cadence_render "$pane_debug_log" -- "$@"
    else
        dashboard_cadence_render_lines "$pane_debug_log" -- "$@"
    fi
    local visible woken
    visible="$(dashboard_pane_visible)"
    while true; do
        if [[ "$visible" == "1" ]]; then
            _dashboard_cadence_wait "$active_interval"
        else
            _dashboard_cadence_wait "$hidden_interval"
        fi
        # Reset BEFORE the visibility query and render, never after them:
        # an activation that arrives during either must still cut the next
        # wait short. An activation or resize that cut this wait short
        # renders a visible pane whatever its redraw class.
        woken="$_pgai_cadence_activated"
        _pgai_cadence_activated=0
        dashboard_debug_log_cap_tick
        visible="$(dashboard_pane_visible)"
        [[ "$visible" == "1" ]] || continue
        if (( ! on_change )); then
            dashboard_cadence_render_lines "$pane_debug_log" -- "$@"
        elif [[ "$woken" == "1" ]] || dashboard_cadence_render_due; then
            dashboard_cadence_render "$pane_debug_log" -- "$@"
        fi
    done
}

# ---------------------------------------------------------------------------
# dashboard_cadence_run_stream <active_interval> <hidden_multiplier> -- <renderer argv...>
# The lifetime of a pane whose renderer streams forever (it never returns
# for a loop to re-invoke -- e.g. logs.sh following logs with tail -F).
# The renderer runs in its own session and process group (setsid), with
# stdout on the pane and stderr in the pane's debug log. While the pane is
# hidden that whole group is stopped (SIGSTOP); when it is visible again
# the group continues (SIGCONT) and catches up. Visibility is re-checked
# every <active_interval> seconds while visible and every
# <active_interval> x <hidden_multiplier> while hidden, and at once on
# PGAI_DASHBOARD_PANE_SIGNAL. The loop ends when the renderer exits; when
# the loop itself is ended (the pane closes: SIGHUP; or SIGTERM/SIGINT) the
# renderer's group is continued, ended and reaped with it, so no stopped
# stream outlives its pane. Without setsid on PATH the renderer runs in the
# loop's own group and is never stopped (narrated once to the debug log).
# The debug log is held to its size cap as in dashboard_cadence_run_loop.
# ---------------------------------------------------------------------------
dashboard_cadence_run_stream() {
    local active_interval="${1:?dashboard_cadence_run_stream: active_interval required}"
    local hidden_multiplier="${2:?dashboard_cadence_run_stream: hidden_multiplier required}"
    shift 2
    if [[ "${1:-}" == "--" ]]; then
        shift
    fi

    local identity pane_label pane_debug_log hidden_interval
    identity="$(dashboard_cadence_pane_identity)"
    pane_label="$(printf '%s' "$identity" | cut -f3)"
    pane_debug_log="$(_dashboard_cadence_debug_log "$pane_label")"
    hidden_interval="$(_dashboard_cadence_hidden_seconds "$active_interval" "$hidden_multiplier")"

    local _pgai_cadence_activated=0
    local _pgai_cadence_sleep_pid=""
    _pgai_cadence_on_activate() {
        _pgai_cadence_activated=1
        if [[ -n "$_pgai_cadence_sleep_pid" ]]; then
            kill "$_pgai_cadence_sleep_pid" 2>/dev/null || true
        fi
    }
    trap _pgai_cadence_on_activate "${PGAI_DASHBOARD_PANE_SIGNAL:-USR1}"
    trap _pgai_cadence_on_activate "${PGAI_DASHBOARD_LOOP_SIGNAL}"
    _dashboard_cadence_register_loop

    local stream_pid="" can_pause=1
    if command -v setsid >/dev/null 2>&1; then
        # Started from a non-interactive shell (no job control), the child
        # is not a process-group leader, so setsid makes it the leader of a
        # new session and group without forking: its pid is the group id.
        setsid "$@" 2>>"$pane_debug_log" &
        stream_pid=$!
    else
        can_pause=0
        printf 'cadence-loop: setsid not on PATH; stream pane %s keeps running while hidden\n' \
            "$pane_label" >>"$pane_debug_log" 2>/dev/null
        "$@" 2>>"$pane_debug_log" &
        stream_pid=$!
    fi

    # Ends the stream's group from the leaves up, so each member is reaped
    # by its own parent, then reaps the leader (this loop's child) -- with
    # SIGKILL after a bounded grace -- and kills whatever of the group is
    # still left once the leader is gone. _dashboard_cadence_end_loop then
    # reaps the loop's other children and exits.
    _pgai_cadence_stream_stop() {
        if [[ "$can_pause" -eq 1 ]]; then
            _dashboard_cadence_end_group "$stream_pid" 2
            _dashboard_cadence_reap 2 "$stream_pid"
            kill -KILL -- "-${stream_pid}" 2>/dev/null || true
        else
            _dashboard_cadence_reap 2 "$stream_pid"
        fi
    }
    trap '_pgai_cadence_stream_stop; _dashboard_cadence_end_loop 129' HUP
    trap '_pgai_cadence_stream_stop; _dashboard_cadence_end_loop 143' TERM
    trap '_pgai_cadence_stream_stop; _dashboard_cadence_end_loop 130' INT
    # The renderer holds the debug log open in append mode, so the cap
    # truncates it in place and never renames it.
    dashboard_debug_log_cap_init "$pane_debug_log"

    local visible paused=0
    while kill -0 "$stream_pid" 2>/dev/null; do
        _pgai_cadence_activated=0
        dashboard_debug_log_cap_tick
        visible="$(dashboard_pane_visible)"
        if [[ "$can_pause" -eq 1 ]]; then
            if [[ "$visible" != "1" && "$paused" -eq 0 ]]; then
                kill -STOP -- "-${stream_pid}" 2>/dev/null && paused=1
            elif [[ "$visible" == "1" && "$paused" -eq 1 ]]; then
                kill -CONT -- "-${stream_pid}" 2>/dev/null
                paused=0
            fi
        fi
        if [[ "$visible" == "1" ]]; then
            _dashboard_cadence_wait "$active_interval"
        else
            _dashboard_cadence_wait "$hidden_interval"
        fi
    done
    wait "$stream_pid" 2>/dev/null
}
