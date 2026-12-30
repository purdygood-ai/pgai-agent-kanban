#!/usr/bin/env bash
# cadence_redraw.sh — when a visible render-loop pane renders, and how its
# frame is painted.
#
# WHAT THIS DOES
# --------------
# dashboard_cadence_run_loop (lib/cadence.sh) asks this file two things on
# every visible tick: is a render due, and -- when one is -- what to paint.
#
# A pane runs under one redraw class (cadence-loop.sh --redraw):
#   periodic      every visible tick renders (the default).
#   change        a visible tick renders only when something in the pane's
#                 input sets changed since its last gather
#                 (lib/pane_inputs.sh pane_inputs_changed).
#   change+slow   as change, and also once a slow tick is due:
#                 PGAI_DASHBOARD_SLOW_REFRESH_SECONDS ([dashboard]
#                 slow_refresh_seconds, default 30) have passed since the
#                 last render, so the time-driven text a pane prints (a
#                 countdown, an elapsed figure) still moves.
# A tick with no render due writes nothing at all: the pane keeps the frame
# its last render painted, and nothing rewrites the time that frame shows.
#
# SAFETY NETS
# -----------
# A skipped render must never leave a pane looking current when it is not,
# so a visible change or change+slow pane also renders:
#   - once PGAI_DASHBOARD_FULL_REPAINT_SECONDS ([dashboard]
#     full_repaint_seconds, default 60) have passed since its last render,
#     whatever changed;
#   - at once on the activation signal, and on a resize (SIGWINCH): the
#     loop's handler cuts the wait short and the next visible check renders
#     (dashboard_cadence_run_loop);
#   - on the tick after a failed render.
# A render fails when its renderer exits non-zero or prints nothing. The
# pane then shows its last good frame with that frame's last line replaced
# by one footer line, cut to the pane width, naming the exit status, the
# time and the pane's debug log; the frame never gains a line. The gather
# stamp is put back exactly as it was before the render (its modification
# time unchanged), so the change test still sees what the failed render
# missed, and the next successful render paints over the footer.
#
# THE OFF-SWITCH
# --------------
# PGAI_DASHBOARD_REDRAW_ON_CHANGE, else [dashboard] redraw_on_change in
# kanban.cfg, else true (dashboard_cadence_redraw_on_change). Set to false,
# every pane renders on every visible tick whatever its --redraw class, and
# each render is painted as it is printed, one tput call per line
# (dashboard_cadence_render_lines): no gather stamp is kept, no input set
# is expanded, no output is captured, and none of the safety nets above
# runs. A value other than true or false reads as true, narrated to the
# pane's debug log.
#
# THE GATHER STAMP
# ----------------
# Every loop keeps one gather stamp file beside its registry record
# (dashboard_cadence_gather_stamp_path). Its modification time is set with
# a builtin redirection just before each render starts, so a change that
# lands while a render runs is newer than the stamp and makes the next tick
# render. The stamp's path is exported to the renderer as
# PGAI_DASHBOARD_GATHER_STAMP; during a render its time is that render's
# start. The stamp and its expansion marker (<stamp>.expanded) are removed
# when the loop exits.
#
# PROCESS COST OF AN IDLE TICK
# ----------------------------
# The change test is builtins only ([[ -nt ]], [[ -e ]] and globs), and the
# slow-tick test is bash arithmetic on EPOCHSECONDS. An idle tick of a
# change or change+slow pane starts the interval sleep and the visibility
# check's command substitution and nothing else; only a change to
# K/projects.cfg makes a tick expand the sets again (pp_* resolvers).
#
# PAINTING A FRAME
# ----------------
# The cursor-home, clear-to-end-of-line and clear-below strings are
# resolved with tput once per loop (dashboard_cadence_terminal_strings),
# never once per printed line. dashboard_cadence_render_once (lib/cadence.sh)
# captures the renderer's whole output first and then paints it in one
# write (dashboard_cadence_paint_frame): cursor-home, the first line and
# clear-to-end-of-line, then for each further line a newline, the line and
# clear-to-end-of-line, then clear-below. No newline follows the last line,
# so the pane never scrolls: a frame as tall as the pane keeps its first
# line on the top row. At most as many lines as the pane has rows are
# painted (tput lines, read once per paint, so an idle tick starts no
# tput); a taller frame shows its first rows, or its last rows when the
# loop runs with --tail (dashboard_cadence_set_tail), for a renderer that
# prints oldest first. When the row count cannot be read every line is
# painted, still with no newline after the last. A final line with no
# newline is dropped as before. The paint costs in proportion to the
# frame's size, so a renderer printing thousands of lines (the event band
# prints a whole day's signal lines) adds only milliseconds to its render.
# The last good frame is kept for the failure footer.
#
# SOURCE THIS FILE from lib/cadence.sh; do not execute it. create.sh also
# sources it alone, for dashboard_cadence_redraw_on_change. The change and
# change+slow classes also need lib/pane_inputs.sh, which cadence-loop.sh
# sources only for those classes, so a periodic pane pays nothing for it.

[[ -n "${_PGAI_DASHBOARD_CADENCE_REDRAW_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_CADENCE_REDRAW_SH_LOADED=1

_PGAI_DASHBOARD_CADENCE_REDRAW_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

#: The redraw classes cadence-loop.sh --redraw accepts.
PGAI_DASHBOARD_REDRAW_CLASSES="change change+slow periodic"

#: The slow tick when PGAI_DASHBOARD_SLOW_REFRESH_SECONDS and [dashboard]
#: slow_refresh_seconds are both unset (config_loader.sh's Key Registry).
_PGAI_CADENCE_SLOW_DEFAULT_SECONDS=30
#: The full repaint when PGAI_DASHBOARD_FULL_REPAINT_SECONDS and
#: [dashboard] full_repaint_seconds are both unset (the Key Registry).
_PGAI_CADENCE_FULL_REPAINT_DEFAULT_SECONDS=60
#: The footer width when the pane's width cannot be read.
_PGAI_CADENCE_FOOTER_DEFAULT_COLUMNS=80

# The loop's redraw state: its class, gather stamp, the epoch second of its
# last gather, the slow tick and full repaint in seconds, and the terminal
# strings.
_PGAI_CADENCE_REDRAW="periodic"
_PGAI_CADENCE_STAMP=""
_PGAI_CADENCE_LAST_GATHER=0
_PGAI_CADENCE_SLOW_SECONDS="$_PGAI_CADENCE_SLOW_DEFAULT_SECONDS"
_PGAI_CADENCE_FULL_REPAINT_SECONDS="$_PGAI_CADENCE_FULL_REPAINT_DEFAULT_SECONDS"
_PGAI_CADENCE_TERMINAL_RESOLVED=0
_PGAI_CADENCE_HOME=""
_PGAI_CADENCE_EL=""
_PGAI_CADENCE_ED=""
#: 1 when a frame taller than the pane shows its last rows (--tail), else 0.
_PGAI_CADENCE_TAIL=0
#: The pane's row count the current paint read (empty when unreadable).
_PGAI_CADENCE_PANE_ROWS=""
#: The exit status of the last render's renderer.
_PGAI_CADENCE_RENDER_STATUS=0
#: 1 when the last render succeeded (exit 0 and some output), else 0.
_PGAI_CADENCE_RENDER_OK=1
#: The lines the last successful render painted, each ending in a newline.
_PGAI_CADENCE_LAST_FRAME=""
#: The last failure footer, whole and cut to the pane width.
_PGAI_CADENCE_FOOTER=""
_PGAI_CADENCE_FOOTER_CUT=""
#: 1 after a failed render, until a render succeeds: the next tick renders.
_PGAI_CADENCE_RETRY=0
# What dashboard_cadence_gather set aside, for dashboard_cadence_settle to
# put back after a failed render: whether the stamp was moved to its
# ".before" file, and the previous gather second.
_PGAI_CADENCE_STAMP_SET_ASIDE=0
_PGAI_CADENCE_PREVIOUS_GATHER=0
#: 1 when the redraw classes and safety nets run, 0 under the off-switch,
#: empty until dashboard_cadence_redraw_on_change resolves it.
_PGAI_CADENCE_ON_CHANGE=""
#: Why the off-switch value was not used as written (empty when it was).
_PGAI_CADENCE_ON_CHANGE_NOTE=""

# ---------------------------------------------------------------------------
# dashboard_cadence_redraw_class_valid <class>
# True when <class> is one of PGAI_DASHBOARD_REDRAW_CLASSES.
# ---------------------------------------------------------------------------
dashboard_cadence_redraw_class_valid() {
    [[ -n "${1:-}" && " ${PGAI_DASHBOARD_REDRAW_CLASSES} " == *" $1 "* ]]
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_read_kanban_cfg <section> <key>
# Echoes <key> under [<section>] of the kanban root's kanban.cfg
# (PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT), or nothing when it is
# unset, the root is unknown or the file cannot be read. Sources
# lib/ini_parser.sh (function definitions only) when read_ini is not yet
# defined.
# ---------------------------------------------------------------------------
_dashboard_cadence_read_kanban_cfg() {
    local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-${KANBAN_ROOT:-}}"
    [[ -n "$root" ]] || return 0
    if ! declare -F read_ini >/dev/null 2>&1; then
        # shellcheck source=../../lib/ini_parser.sh
        source "${_PGAI_DASHBOARD_CADENCE_REDRAW_SH_DIR}/../../lib/ini_parser.sh" 2>/dev/null || return 0
    fi
    read_ini "${root}/kanban.cfg" "$1" "$2" "" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# dashboard_cadence_redraw_on_change
# True when the redraw classes and the safety nets run; false under the
# off-switch. Reads PGAI_DASHBOARD_REDRAW_ON_CHANGE, else [dashboard]
# redraw_on_change in kanban.cfg, else true, once per loop: later calls
# return the first answer. A value other than true or false reads as true
# and leaves the reason in _PGAI_CADENCE_ON_CHANGE_NOTE for the loop to
# narrate.
# ---------------------------------------------------------------------------
dashboard_cadence_redraw_on_change() {
    if [[ -z "$_PGAI_CADENCE_ON_CHANGE" ]]; then
        local value="${PGAI_DASHBOARD_REDRAW_ON_CHANGE:-}"
        if [[ -z "$value" ]]; then
            value="$(_dashboard_cadence_read_kanban_cfg dashboard redraw_on_change)"
        fi
        case "${value:-true}" in
            true) _PGAI_CADENCE_ON_CHANGE=1 ;;
            false) _PGAI_CADENCE_ON_CHANGE=0 ;;
            *)
                _PGAI_CADENCE_ON_CHANGE=1
                printf -v _PGAI_CADENCE_ON_CHANGE_NOTE \
                    'cadence-loop: redraw_on_change %q is not true or false; using true' "$value"
                ;;
        esac
    fi
    [[ "$_PGAI_CADENCE_ON_CHANGE" == "1" ]]
}

# ---------------------------------------------------------------------------
# dashboard_cadence_gather_stamp_path <pane-id> <pid>
# Echoes the gather stamp path of loop <pid> running in tmux pane
# <pane-id>: beside the pane's registry record
# (dashboard_cadence_loop_registry_path), "<record>.<pid>.gather". The pid
# keeps a loop that replaces another in the same pane from sharing, or
# removing, the other's stamp. Outside tmux pass any stable label, such as
# "no-pane".
# ---------------------------------------------------------------------------
dashboard_cadence_gather_stamp_path() {
    local pane_id="${1:?dashboard_cadence_gather_stamp_path: pane id required}"
    local pid="${2:?dashboard_cadence_gather_stamp_path: pid required}"
    local record
    record="$(dashboard_cadence_loop_registry_path "$pane_id")" || return 1
    printf '%s.%s.gather\n' "$record" "$pid"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_terminal_strings
# Resolves the cursor-home (tput cup 0 0), clear-to-end-of-line (tput el)
# and clear-below (tput ed) strings into _PGAI_CADENCE_HOME, _EL and _ED,
# once: later calls return at once. A terminal tput cannot describe leaves
# a string empty, as the per-line tput calls printed nothing there either.
# ---------------------------------------------------------------------------
dashboard_cadence_terminal_strings() {
    [[ "$_PGAI_CADENCE_TERMINAL_RESOLVED" == "1" ]] && return 0
    _PGAI_CADENCE_HOME="$(tput cup 0 0 2>/dev/null)"
    _PGAI_CADENCE_EL="$(tput el 2>/dev/null)"
    _PGAI_CADENCE_ED="$(tput ed 2>/dev/null)"
    _PGAI_CADENCE_TERMINAL_RESOLVED=1
}

# ---------------------------------------------------------------------------
# dashboard_cadence_set_tail <0|1>
# 1: a frame taller than the pane shows its last rows (cadence-loop.sh
# --tail, for a renderer that prints oldest first); 0 (the default): its
# first rows.
# ---------------------------------------------------------------------------
dashboard_cadence_set_tail() {
    if [[ "${1:-0}" == "1" ]]; then
        _PGAI_CADENCE_TAIL=1
    else
        _PGAI_CADENCE_TAIL=0
    fi
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_read_rows
# Sets _PGAI_CADENCE_PANE_ROWS to the pane's row count (tput lines, the
# terminal the loop runs in), or to "" when it cannot be read: also when
# the loop's stdout is not a terminal, where tput would answer its
# terminfo default rather than a pane's size. Called once per paint, never
# on an idle tick. LINES and COLUMNS are unset for the tput call: tput
# prefers an exported LINES over the terminal, and an inherited one (a
# parent that exported its own size) names some other window's height.
# ---------------------------------------------------------------------------
_dashboard_cadence_read_rows() {
    _PGAI_CADENCE_PANE_ROWS=""
    [[ -t 1 ]] || return 0
    _PGAI_CADENCE_PANE_ROWS="$(unset LINES COLUMNS; tput lines 2>/dev/null)" || _PGAI_CADENCE_PANE_ROWS=""
    [[ "$_PGAI_CADENCE_PANE_ROWS" =~ ^[0-9]+$ ]] && (( _PGAI_CADENCE_PANE_ROWS > 0 )) || _PGAI_CADENCE_PANE_ROWS=""
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_fit_lines <array name> <rows>
# Cuts the named array to at most <rows> elements: its first ones, or its
# last ones under --tail. An empty <rows> keeps every element.
# ---------------------------------------------------------------------------
_dashboard_cadence_fit_lines() {
    local -n _dcfl_lines="$1"
    local rows="${2:-}"
    [[ -n "$rows" ]] && (( ${#_dcfl_lines[@]} > rows )) || return 0
    if (( rows <= 0 )); then
        _dcfl_lines=()
    elif [[ "$_PGAI_CADENCE_TAIL" == "1" ]]; then
        _dcfl_lines=("${_dcfl_lines[@]: -rows}")
    else
        _dcfl_lines=("${_dcfl_lines[@]:0:rows}")
    fi
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_write_lines <array name>
# Writes the named array's lines in one write: cursor-home, the first line
# and clear-to-end-of-line, then for each further line a newline, the line
# and clear-to-end-of-line, then clear-below. No newline follows the last
# line, so the pane never scrolls.
# ---------------------------------------------------------------------------
_dashboard_cadence_write_lines() {
    local -n _dcwl_lines="$1"
    local painted="" el
    if (( ${#_dcwl_lines[@]} > 0 )); then
        # The clear-to-end-of-line string goes into printf's format, so its
        # backslashes and percent signs are escaped to print as themselves.
        el="${_PGAI_CADENCE_EL//\\/\\\\}"
        el="${el//%/%%}"
        printf -v painted "\n%s${el}" "${_dcwl_lines[@]}"
        painted="${painted#$'\n'}"
    fi
    printf '%s%s%s' "$_PGAI_CADENCE_HOME" "$painted" "$_PGAI_CADENCE_ED"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_paint_frame <frame>
# Paints <frame> -- whole lines, each ending in a newline, or nothing -- in
# one write (see "PAINTING A FRAME"): at most the pane's row count of lines,
# its first ones or under --tail its last ones, with no newline after the
# last. The lines are split by mapfile and joined by one printf, so the
# cost grows with the frame's size; one pattern substitution over the whole
# frame grows with its square, and on a frame of ten thousand lines took
# seconds of CPU per render.
# ---------------------------------------------------------------------------
dashboard_cadence_paint_frame() {
    local frame="$1" body
    local -a lines=()
    if [[ -n "$frame" ]]; then
        { mapfile -t lines <<<"${frame%$'\n'}"; } 2>/dev/null
        if (( ${#lines[@]} == 0 )); then
            # The here-string could not be made (no writable temp folder for
            # a large frame): paint with the substitution instead, every
            # line, still with no newline after the last.
            body="${frame%$'\n'}"
            printf '%s%s%s%s' "$_PGAI_CADENCE_HOME" "${body//$'\n'/"${_PGAI_CADENCE_EL}"$'\n'}" \
                "$_PGAI_CADENCE_EL" "$_PGAI_CADENCE_ED"
            return 0
        fi
        _dashboard_cadence_read_rows
        _dashboard_cadence_fit_lines lines "$_PGAI_CADENCE_PANE_ROWS"
    fi
    _dashboard_cadence_write_lines lines
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_slow_seconds <kanban root> <debug log>
# Echoes the slow tick: PGAI_DASHBOARD_SLOW_REFRESH_SECONDS, else [dashboard]
# slow_refresh_seconds in <kanban root>/kanban.cfg (when read_ini is
# defined), else the default. A value that is not a whole number of at
# least 1 falls back to the default, narrated to <debug log>.
# ---------------------------------------------------------------------------
_dashboard_cadence_slow_seconds() {
    local root="$1" debug_log="$2" value="${PGAI_DASHBOARD_SLOW_REFRESH_SECONDS:-}"
    if [[ -z "$value" && -n "$root" ]] && declare -F read_ini >/dev/null 2>&1; then
        value="$(read_ini "${root}/kanban.cfg" dashboard slow_refresh_seconds "" 2>/dev/null)" || value=""
    fi
    [[ -n "$value" ]] || value="$_PGAI_CADENCE_SLOW_DEFAULT_SECONDS"
    if [[ ! "$value" =~ ^[0-9]+$ ]] || (( 10#$value < 1 )); then
        printf 'cadence-loop: slow_refresh_seconds %q is not a whole number of seconds >= 1; using %s\n' \
            "$value" "$_PGAI_CADENCE_SLOW_DEFAULT_SECONDS" >>"$debug_log" 2>/dev/null
        value="$_PGAI_CADENCE_SLOW_DEFAULT_SECONDS"
    fi
    printf '%s\n' "$(( 10#$value ))"
}

# ---------------------------------------------------------------------------
# _dashboard_cadence_full_repaint_seconds <debug log>
# Echoes the full repaint: PGAI_DASHBOARD_FULL_REPAINT_SECONDS, else
# [dashboard] full_repaint_seconds in kanban.cfg, else the default. A value
# that is not a whole number of at least 1 falls back to the default,
# narrated to <debug log>.
# ---------------------------------------------------------------------------
_dashboard_cadence_full_repaint_seconds() {
    local debug_log="$1" value="${PGAI_DASHBOARD_FULL_REPAINT_SECONDS:-}"
    if [[ -z "$value" ]]; then
        value="$(_dashboard_cadence_read_kanban_cfg dashboard full_repaint_seconds)"
    fi
    [[ -n "$value" ]] || value="$_PGAI_CADENCE_FULL_REPAINT_DEFAULT_SECONDS"
    if [[ ! "$value" =~ ^[0-9]+$ ]] || (( 10#$value < 1 )); then
        printf 'cadence-loop: full_repaint_seconds %q is not a whole number of seconds >= 1; using %s\n' \
            "$value" "$_PGAI_CADENCE_FULL_REPAINT_DEFAULT_SECONDS" >>"$debug_log" 2>/dev/null
        value="$_PGAI_CADENCE_FULL_REPAINT_DEFAULT_SECONDS"
    fi
    printf '%s\n' "$(( 10#$value ))"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_redraw_init <class> <stamp> <debug log> -- <renderer argv...>
# Sets up the loop's redraw class: records <stamp> as its gather stamp
# (empty: no stamp could be resolved) and exports it as
# PGAI_DASHBOARD_GATHER_STAMP, then, for change and change+slow, expands
# the renderer's input sets (pane_inputs_init) and resolves the slow tick.
# What pane_inputs_init narrates goes to <debug log>. A pane whose renderer
# has no declared sets, whose kanban root cannot be resolved, or whose loop
# has no stamp or no pane_inputs.sh, renders on every tick, narrated to
# <debug log>. Returns 2 for a class outside PGAI_DASHBOARD_REDRAW_CLASSES.
# ---------------------------------------------------------------------------
dashboard_cadence_redraw_init() {
    local class="${1:-}" stamp="${2:-}" debug_log="${3:-/dev/null}"
    shift 3 || shift $#
    [[ "${1:-}" == "--" ]] && shift
    if ! dashboard_cadence_redraw_class_valid "$class"; then
        echo "cadence-loop: --redraw '${class}' is not one of: ${PGAI_DASHBOARD_REDRAW_CLASSES}" >&2
        return 2
    fi
    _PGAI_CADENCE_REDRAW="$class"
    _PGAI_CADENCE_STAMP="$stamp"
    _PGAI_CADENCE_LAST_GATHER=0
    [[ -z "$stamp" ]] || export PGAI_DASHBOARD_GATHER_STAMP="$stamp"
    [[ "$class" == "periodic" ]] && return 0

    if ! declare -F pane_inputs_init >/dev/null 2>&1; then
        printf 'cadence-loop: --redraw %s needs lib/pane_inputs.sh, which is not loaded; the pane renders on every tick\n' \
            "$class" >>"$debug_log" 2>/dev/null
        _PGAI_CADENCE_REDRAW="periodic"
        return 0
    fi
    if [[ -z "$stamp" ]]; then
        printf 'cadence-loop: no gather stamp path could be resolved; the pane renders on every tick\n' \
            >>"$debug_log" 2>/dev/null
        _PGAI_CADENCE_REDRAW="periodic"
        return 0
    fi
    # Init's own narration (an undeclared renderer, an unresolvable root)
    # lands in the debug log; either leaves PANE_INPUTS_KINDS "periodic",
    # so pane_inputs_changed reads as changed on every tick.
    pane_inputs_init "$stamp" "$@" 2>>"$debug_log"
    local note
    for note in ${PANE_INPUTS_NOTES[@]+"${PANE_INPUTS_NOTES[@]}"}; do
        printf 'cadence-loop: %s\n' "$note" >>"$debug_log" 2>/dev/null
    done
    if [[ "$class" == "change+slow" ]]; then
        _PGAI_CADENCE_SLOW_SECONDS="$(_dashboard_cadence_slow_seconds "${_PANE_INPUTS_KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}" "$debug_log")"
    fi
    _PGAI_CADENCE_FULL_REPAINT_SECONDS="$(_dashboard_cadence_full_repaint_seconds "$debug_log")"
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_cadence_gather
# Call just before a render starts. Sets the gather stamp's time with a
# builtin redirection (it holds the epoch second) -- through
# pane_inputs_gather for change and change+slow, which also records the
# members that exist now -- and records the second as the last gather.
# Without a stamp it records the second only.
#
# The stamp as it was is first moved aside to "<stamp>.before" (a rename
# keeps its modification time), so dashboard_cadence_settle can put it back
# if the render fails. That move is the one program a render adds.
# ---------------------------------------------------------------------------
dashboard_cadence_gather() {
    _PGAI_CADENCE_PREVIOUS_GATHER="$_PGAI_CADENCE_LAST_GATHER"
    _PGAI_CADENCE_LAST_GATHER="$EPOCHSECONDS"
    _PGAI_CADENCE_STAMP_SET_ASIDE=0
    [[ -n "$_PGAI_CADENCE_STAMP" ]] || return 0
    if [[ -e "$_PGAI_CADENCE_STAMP" ]] \
       && mv -f -- "$_PGAI_CADENCE_STAMP" "${_PGAI_CADENCE_STAMP}.before" 2>/dev/null; then
        _PGAI_CADENCE_STAMP_SET_ASIDE=1
    fi
    if [[ "$_PGAI_CADENCE_REDRAW" == "periodic" ]]; then
        { printf '%s\n' "$EPOCHSECONDS" >| "$_PGAI_CADENCE_STAMP"; } 2>/dev/null
        return 0
    fi
    pane_inputs_gather
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_cadence_settle
# Call just after a render. After a successful one (_PGAI_CADENCE_RENDER_OK
# 1) it clears the retry. After a failed one it puts the gather stamp back
# as it was before the render -- the set-aside file renamed back, or no
# stamp at all when there was none -- restores the last gather second, and
# sets the retry, so the next visible tick renders again and the change
# test still compares against the last good render.
# ---------------------------------------------------------------------------
dashboard_cadence_settle() {
    if [[ "$_PGAI_CADENCE_RENDER_OK" == "1" ]]; then
        _PGAI_CADENCE_RETRY=0
        return 0
    fi
    _PGAI_CADENCE_RETRY=1
    _PGAI_CADENCE_LAST_GATHER="$_PGAI_CADENCE_PREVIOUS_GATHER"
    [[ -n "$_PGAI_CADENCE_STAMP" ]] || return 0
    if [[ "$_PGAI_CADENCE_STAMP_SET_ASIDE" == "1" ]]; then
        mv -f -- "${_PGAI_CADENCE_STAMP}.before" "$_PGAI_CADENCE_STAMP" 2>/dev/null
    else
        rm -f -- "$_PGAI_CADENCE_STAMP" 2>/dev/null
    fi
    _PGAI_CADENCE_STAMP_SET_ASIDE=0
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_cadence_render <debug log> -- <renderer argv...>
# One render with the redraw classes on: the gather, the render
# (dashboard_cadence_render_once, lib/cadence.sh) and its settling.
# ---------------------------------------------------------------------------
dashboard_cadence_render() {
    dashboard_cadence_gather
    dashboard_cadence_render_once "$@"
    dashboard_cadence_settle
}

# ---------------------------------------------------------------------------
# dashboard_cadence_render_due
# True when this visible tick should render: always for periodic; for
# change and change+slow after a failed render, once the full repaint is
# due, or when pane_inputs_changed says the sets changed since the gather
# stamp; for change+slow also when the slow tick is due. Builtins only,
# except the set re-expansion pane_inputs_changed runs after an input of
# the expansion changes (K/projects.cfg; for a pane watching a dev tree,
# also kanban.cfg, a project's project.cfg, or the tree appearing or
# going; lib/pane_inputs.sh, EXPANSION).
# ---------------------------------------------------------------------------
dashboard_cadence_render_due() {
    [[ "$_PGAI_CADENCE_REDRAW" == "periodic" ]] && return 0
    [[ "$_PGAI_CADENCE_RETRY" == "1" ]] && return 0
    (( EPOCHSECONDS - _PGAI_CADENCE_LAST_GATHER >= _PGAI_CADENCE_FULL_REPAINT_SECONDS )) && return 0
    pane_inputs_changed && return 0
    [[ "$_PGAI_CADENCE_REDRAW" == "change+slow" ]] \
        && (( EPOCHSECONDS - _PGAI_CADENCE_LAST_GATHER >= _PGAI_CADENCE_SLOW_SECONDS ))
}

# ---------------------------------------------------------------------------
# dashboard_cadence_failure_footer <status> <debug log>
# Sets _PGAI_CADENCE_FOOTER to the line a failed render shows: what failed
# (the exit status, or that the renderer printed nothing), the time, and
# <debug log>, which holds the renderer's stderr -- in full, for the
# narration -- and _PGAI_CADENCE_FOOTER_CUT to that line cut to the pane
# width. The width is `tput cols` (the pane's own size, or COLUMNS when
# set), else 80; it is read only here, so a loop whose renders succeed
# starts no tput for it.
# ---------------------------------------------------------------------------
dashboard_cadence_failure_footer() {
    local status="$1" debug_log="$2" columns what now
    columns="$(tput cols 2>/dev/null)" || columns=""
    [[ "$columns" =~ ^[0-9]+$ ]] && (( columns > 0 )) || columns="$_PGAI_CADENCE_FOOTER_DEFAULT_COLUMNS"
    if [[ "$status" == "0" ]]; then
        what="render printed nothing (exit 0)"
    else
        what="render failed (exit ${status})"
    fi
    printf -v now '%(%H:%M:%S)T' -1
    _PGAI_CADENCE_FOOTER="${what} at ${now}; log: ${debug_log}"
    _PGAI_CADENCE_FOOTER_CUT="${_PGAI_CADENCE_FOOTER:0:columns}"
}

# ---------------------------------------------------------------------------
# dashboard_cadence_paint_failure <status> <debug log>
# Paints the last good frame (_PGAI_CADENCE_LAST_FRAME) with its last line
# replaced by the failure footer, in one write, as a render paints: the
# frame keeps its number of lines (one line, the footer, when there is no
# good frame yet). When the frame fills the pane (as many lines as it has
# rows, or more), the frame's first rows-minus-one lines -- its last ones
# under --tail -- are painted and the footer takes the last row, so the
# footer is always seen. Narrates the failure, with the whole footer, to
# <debug log>.
# ---------------------------------------------------------------------------
dashboard_cadence_paint_failure() {
    local status="$1" debug_log="$2"
    local -a lines=()
    dashboard_cadence_failure_footer "$status" "$debug_log"
    printf 'cadence-loop: %s; showing the last good frame\n' "$_PGAI_CADENCE_FOOTER" >>"$debug_log" 2>/dev/null
    if [[ -n "$_PGAI_CADENCE_LAST_FRAME" ]]; then
        { mapfile -t lines <<<"${_PGAI_CADENCE_LAST_FRAME%$'\n'}"; } 2>/dev/null
    fi
    _dashboard_cadence_read_rows
    if [[ -n "$_PGAI_CADENCE_PANE_ROWS" ]] && (( ${#lines[@]} >= _PGAI_CADENCE_PANE_ROWS )); then
        _dashboard_cadence_fit_lines lines $(( _PGAI_CADENCE_PANE_ROWS - 1 ))
    elif (( ${#lines[@]} > 0 )); then
        unset 'lines[-1]'
    fi
    lines+=("$_PGAI_CADENCE_FOOTER_CUT")
    _dashboard_cadence_write_lines lines
}

# ---------------------------------------------------------------------------
# dashboard_cadence_render_lines <debug log> -- <renderer argv...>
# The render under the off-switch: cursor-home, then each line of the
# renderer's stdout as it is printed, followed by a clear-to-end-of-line
# and preceded by a newline for every line but the first, then clear-below
# -- one tput call for each. No newline follows the last line, and lines
# past the pane's row count (tput lines, read once per render) are not
# painted, so the pane never scrolls. Under --tail the output is captured
# and painted through dashboard_cadence_paint_frame, which keeps its last
# rows. The renderer's stderr goes to <debug log>.
# ---------------------------------------------------------------------------
dashboard_cadence_render_lines() {
    local debug_log="${1:?dashboard_cadence_render_lines: debug_log_path required}"
    shift
    [[ "${1:-}" == "--" ]] && shift

    if [[ "$_PGAI_CADENCE_TAIL" == "1" ]]; then
        local output
        dashboard_cadence_terminal_strings
        { output="$("$@" 2>>"$debug_log"; printf '.')"; } 2>>"$debug_log"
        output="${output%.}"
        [[ "$output" == *$'\n'* ]] && output="${output%$'\n'*}"$'\n' || output=""
        dashboard_cadence_paint_frame "$output"
        return 0
    fi

    _dashboard_cadence_read_rows
    tput cup 0 0
    local _line count=0
    while IFS= read -r _line; do
        if [[ -n "$_PGAI_CADENCE_PANE_ROWS" ]] && (( count >= _PGAI_CADENCE_PANE_ROWS )); then
            # Past the last row: read the rest without painting it, so the
            # renderer is never cut off mid-write.
            continue
        fi
        (( count == 0 )) || printf '\n'
        printf '%s' "$_line"
        tput el
        count=$(( count + 1 ))
    done < <("$@" 2>>"$debug_log")
    tput ed
}

# ---------------------------------------------------------------------------
# dashboard_cadence_redraw_cleanup
# Removes the loop's gather stamp, its set-aside copy and its expansion
# marker. The loop's EXIT trap calls it.
# ---------------------------------------------------------------------------
dashboard_cadence_redraw_cleanup() {
    [[ -n "$_PGAI_CADENCE_STAMP" ]] || return 0
    rm -f -- "$_PGAI_CADENCE_STAMP" "${_PGAI_CADENCE_STAMP}.before" "${_PGAI_CADENCE_STAMP}.expanded" 2>/dev/null
    return 0
}
