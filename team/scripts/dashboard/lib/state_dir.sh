#!/usr/bin/env bash
# state_dir.sh -- where the dashboard keeps the state it needs while it runs.
#
# The dashboard's lasting state lives in one folder under the kanban root,
# <kanban root>/logs/dashboard/, never under the framework temp root: the
# operating system ages /tmp and the temp purge may remove the temp root
# whole, and a pane that loses its state stops rendering. The folder holds:
#
#   armed/<session>/      the panes' readiness markers (lib/pane_readiness.sh)
#   loops/                the cadence-loop registry and its gather stamps
#                         (lib/cadence.sh, lib/cadence_redraw.sh)
#   logs/                 the pane debug logs and status-bottom.log
#   snapshots/            the render snapshots, the board snapshot and its
#                         .lock / .started files (lib/snapshot.sh,
#                         lib/dashboard/column_render_board*.sh)
#   board-reflow/         the board windows' reflow locks (board-reflow.sh)
#   logs-*, debug-logs-*  the log panes' awk maps and heartbeat files
#                         (logs.sh, debug-logs.sh)
#
# kill.sh removes one session's part of it, and the whole folder when the
# last dashboard session goes, through dashboard_state_remove.
#
# A kanban root whose logs/ cannot be created (a read-only root, or a file
# named logs) does not stop the dashboard: the first dashboard_state_dir
# call that fails to create <kanban root>/logs/dashboard prints one line to
# stderr naming that folder and mkdir's reason, and keeps the state in
#   <temp root>/dashboard-state/<kanban root, every / turned into _>
# instead (temp root: PGAI_AGENT_KANBAN_TEMP_DIR, else /tmp/pgai_kanban_tmp,
# the framework's last-resort temp root).
# The temp purge may remove that folder, so this is a degraded mode, not a
# second home. Once it exists, and while <kanban root>/logs/dashboard does
# not, every call -- dashboard_state_root and dashboard_state_remove
# included -- resolves to it without retrying the kanban root.
#
# Public API
# ----------
#   dashboard_state_root
#       Echo <kanban root>/logs/dashboard (or the temp-root folder above,
#       when the state already lives there). Creates nothing.
#   dashboard_state_dir [<subpath>]
#       Echo the state folder, or <subpath> inside it, creating it when it
#       is missing. Returns non-zero, echoing nothing, when it cannot be made.
#   dashboard_state_remove <path>
#       Remove <path> -- the state folder itself or anything inside it.
#       Refuses (dual-channel, return 1, nothing removed) any other path.
#
# The kanban root is PGAI_AGENT_KANBAN_ROOT_PATH; a caller acting on another
# root sets it for the call (PGAI_AGENT_KANBAN_ROOT_PATH="$root"
# dashboard_state_dir armed). When it is unset or blank, the root is the
# install this file sits in (<root>/scripts/dashboard/lib, three folders up).
#
# Resolution uses builtins only; dashboard_state_dir starts a process only
# when it has a folder to create, because render loops call it on every tick.

# Include guard: safe to source multiple times.
[[ -n "${_PGAI_DASHBOARD_STATE_DIR_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_STATE_DIR_SH_LOADED=1

# This file's own directory, without a subshell.
_PGAI_DASHBOARD_STATE_DIR_SH_DIR="${BASH_SOURCE[0]%/*}"
[[ "$_PGAI_DASHBOARD_STATE_DIR_SH_DIR" == "${BASH_SOURCE[0]}" ]] && _PGAI_DASHBOARD_STATE_DIR_SH_DIR="."

# ---------------------------------------------------------------------------
# _dashboard_state_resolve
# Set, in this shell -- no subshell, so the two public functions below cost
# one process at most:
#   _PGAI_DASHBOARD_STATE_PRIMARY   <kanban root>/logs/dashboard (see the
#                                   header for the kanban root)
#   _PGAI_DASHBOARD_STATE_FALLBACK  <temp root>/dashboard-state/<root key>,
#                                   the folder used when the primary cannot
#                                   be created
#   _PGAI_DASHBOARD_STATE_ROOT      the folder in use: the primary when it
#                                   exists, else the fallback when that
#                                   exists, else the primary
# Returns 1 when the install root cannot be found.
# ---------------------------------------------------------------------------
_dashboard_state_resolve() {
    local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-}" temp="${PGAI_AGENT_KANBAN_TEMP_DIR:-/tmp/pgai_kanban_tmp}"
    root="${root#"${root%%[![:space:]]*}"}"
    root="${root%"${root##*[![:space:]]}"}"
    if [[ -z "$root" ]]; then
        root="$(cd "${_PGAI_DASHBOARD_STATE_DIR_SH_DIR}/../../.." 2>/dev/null && pwd)" || return 1
    fi
    while [[ "$root" == */ ]]; do
        root="${root%/}"
    done
    _PGAI_DASHBOARD_STATE_PRIMARY="${root}/logs/dashboard"
    _PGAI_DASHBOARD_STATE_FALLBACK="${temp%/}/dashboard-state/${root//\//_}"
    if [[ -d "$_PGAI_DASHBOARD_STATE_PRIMARY" || ! -d "$_PGAI_DASHBOARD_STATE_FALLBACK" ]]; then
        _PGAI_DASHBOARD_STATE_ROOT="$_PGAI_DASHBOARD_STATE_PRIMARY"
    else
        _PGAI_DASHBOARD_STATE_ROOT="$_PGAI_DASHBOARD_STATE_FALLBACK"
    fi
}

# ---------------------------------------------------------------------------
# dashboard_state_root
# ---------------------------------------------------------------------------
dashboard_state_root() {
    _dashboard_state_resolve || return 1
    printf '%s\n' "$_PGAI_DASHBOARD_STATE_ROOT"
}

# ---------------------------------------------------------------------------
# dashboard_state_dir [<subpath>]
# When the primary folder does not exist and cannot be created, switch to
# the fallback folder (see the header) with one narrated stderr line.
# ---------------------------------------------------------------------------
dashboard_state_dir() {
    local sub="${1:-}" dir err
    _dashboard_state_resolve || return 1
    sub="${sub#/}"
    sub="${sub%/}"
    dir="$_PGAI_DASHBOARD_STATE_ROOT"
    [[ -n "$sub" ]] && dir="${dir}/${sub}"
    if [[ ! -d "$dir" ]]; then
        if [[ "$_PGAI_DASHBOARD_STATE_ROOT" != "$_PGAI_DASHBOARD_STATE_PRIMARY" ]] \
            || [[ -d "$_PGAI_DASHBOARD_STATE_PRIMARY" ]]; then
            mkdir -p "$dir" || return 1
        elif ! err="$(mkdir -p -- "$dir" 2>&1)"; then
            if [[ -d "$_PGAI_DASHBOARD_STATE_PRIMARY" ]]; then
                # The folder itself exists; only <subpath> failed -- not the
                # cannot-create-the-state-folder case the fallback is for.
                printf '%s\n' "$err" >&2
                return 1
            fi
            err="${err//$'\n'/; }"
            printf 'dashboard: cannot create the state folder %s (%s); keeping dashboard state in %s instead\n' \
                "$_PGAI_DASHBOARD_STATE_PRIMARY" "$err" "$_PGAI_DASHBOARD_STATE_FALLBACK" >&2
            _PGAI_DASHBOARD_STATE_ROOT="$_PGAI_DASHBOARD_STATE_FALLBACK"
            dir="$_PGAI_DASHBOARD_STATE_ROOT"
            [[ -n "$sub" ]] && dir="${dir}/${sub}"
            mkdir -p "$dir" || return 1
        fi
    fi
    printf '%s\n' "$dir"
}

# ---------------------------------------------------------------------------
# dashboard_state_remove <path>
# Both paths are compared canonicalised (readlink -m: symlinks resolved,
# '..' collapsed, the path need not exist), so neither a '..' nor a symlink
# inside the folder reaches outside it. A path that does not exist is
# removed trivially (rm -rf succeeds on it).
# ---------------------------------------------------------------------------
dashboard_state_remove() {
    local target="${1:-}" state="" real_state real_target
    _dashboard_state_resolve && state="$_PGAI_DASHBOARD_STATE_ROOT"
    real_state=""
    [[ -n "$state" ]] && real_state="$(readlink -m -- "$state" 2>/dev/null)"
    real_target=""
    [[ -n "$target" ]] && real_target="$(readlink -m -- "$target" 2>/dev/null)"

    if [[ -z "$real_state" || "$real_state" == "/" || -z "$real_target" ]] \
        || [[ "$real_target" != "$real_state" && "$real_target" != "${real_state}/"* ]]; then
        if ! declare -F pgai_emit_error_contract >/dev/null 2>&1; then
            # shellcheck source=../../lib/error_contract.sh
            source "${_PGAI_DASHBOARD_STATE_DIR_SH_DIR}/../../lib/error_contract.sh"
        fi
        local shown_state="${state:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}/logs/dashboard}"
        pgai_emit_error_contract \
            "dashboard-state.remove-outside-state-folder" \
            "dashboard_state_remove was asked to remove '${target}', which is not the dashboard state folder ${shown_state} or a path inside it, so nothing was removed" \
            "ls -la '${shown_state}'"
        # BLOCK-WORTHY: removing a path outside the dashboard state folder
        # would delete files the dashboard does not own -- the kanban root,
        # its logs/, another project's state -- so refuse before any rm
        # (team/SOP-core.md, "Gates and Refusals").
        # CENSUS-ANCHOR: dashboard-state-remove-01
        return 1
    fi

    rm -rf -- "$target"
}
