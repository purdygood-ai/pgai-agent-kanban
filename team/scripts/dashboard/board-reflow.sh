#!/usr/bin/env bash
# board-reflow.sh
# Re-lays out a dashboard board window for the size it has now. create.sh
# sets the operator and visibility windows' window-layout-changed hooks to
# run this script whenever the window changes size — a client attaching at
# another size, a terminal resize, a resize-window — so every board column
# gets the builder's width for the new size instead of one column taking
# the whole difference. On an operator window built with a workbench, the
# workbench column also leaves the window while the board beside it would
# be too narrow for its columns, and comes back when there is room again.
# The decision, the pane moves and the sizes are lib/board_window.sh's
# (dashboard_reflow_board_window; "RESIZE" in its header).
#
# Reflows of one window run one at a time: a drag across the workbench
# threshold raises the hook many times, and two reflows breaking and joining
# panes under each other leave the board mis-laid. Each reflow takes the
# window's reflow lock (lib/lock_provenance.sh; holder "dashboard", op
# "board-reflow", task "none") in the dashboard state folder
# (<kanban root>/logs/dashboard/board-reflow, lib/state_dir.sh), named for the
# tmux server and the window id; a later reflow waits for it, up to
# BOARD_REFLOW_LOCK_WAIT_SECONDS, then re-reads the window's size. When the
# size changed while a reflow ran, it lays the window out again for the new
# size, at most BOARD_REFLOW_MAX_PASSES times, so the last size wins.
#
# Usage:
#   board-reflow.sh --window <window> [-h|--help]
#
# Flags:
#   --window      The tmux window to re-lay out: a window id such as @3, or
#                 <session>:<window>, e.g. pgai-kanban-dashboard:operator.
#                 Required.
#   -h, --help    Show this help and exit
#
# Prints nothing and exits 0 whenever --window is given, including when the
# window is gone, is not a board window, or has been rearranged by hand
# (each is left as it is): tmux shows a hook command's output in the
# attached client's pane. A board too narrow for its columns to keep 15
# columns each gets the degraded layout, and its NOTICE line is recorded in
# the window's @pgai_board_notice option rather than printed; the window's
# legend bar shows it (legend-render.sh) until a reflow clears it. An unknown
# argument or a missing --window exits 2 with an error on stderr, having
# moved and resized nothing.

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

set -uo pipefail

_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/board_window.sh
source "${_SCRIPT_DIR}/lib/board_window.sh"

# How long a reflow waits for another reflow of the same window, and how
# many times one reflow re-lays the window out when its size moved meanwhile.
BOARD_REFLOW_LOCK_WAIT_SECONDS=20
BOARD_REFLOW_MAX_PASSES=5

WINDOW=""
_usage_problem=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --window)
      WINDOW="${2:-}"
      shift
      [[ $# -gt 0 ]] && shift
      ;;
    *)
      _usage_problem="unknown argument '$1'"
      break
      ;;
  esac
done
if [[ -z "$_usage_problem" && -z "$WINDOW" ]]; then
  _usage_problem="no --window value given"
fi

if [[ -n "$_usage_problem" ]]; then
  # shellcheck source=../lib/error_contract.sh
  source "${_SCRIPT_DIR}/../lib/error_contract.sh"
  pgai_emit_error_contract "dashboard-board-reflow.usage" \
    "board-reflow.sh: ${_usage_problem}. It re-lays out exactly the one board window --window names (see --help), so nothing was moved or resized." \
    "${_SCRIPT_DIR}/board-reflow.sh --window pgai-kanban-dashboard:operator"
  # BLOCK-WORTHY: guessing a window would move the workbench pane in and
  # out of, and resize every pane of, a window nobody named; refuse before
  # any tmux call (team/SOP-core.md, "Gates and Refusals").
  # CENSUS-ANCHOR: dashboard-board-reflow-usage-01
  exit 2
fi

# shellcheck source=lib/state_dir.sh
source "${_SCRIPT_DIR}/lib/state_dir.sh"
# shellcheck source=../lib/lock_provenance.sh
source "${_SCRIPT_DIR}/../lib/lock_provenance.sh"

# The reflow lock is per window on one tmux server: window ids repeat across
# servers, so the server's pid is part of the name. A window that is gone has
# nothing to re-lay out.
_reflow_key="$(tmux display-message -p -t "$WINDOW" '#{pid}-#{window_id}' 2>/dev/null)" || exit 0
[[ "$_reflow_key" =~ ^[0-9]+-@[0-9]+$ ]] || exit 0
_reflow_dir="$(dashboard_state_dir board-reflow 2>/dev/null)" || exit 0
_reflow_lock="${_reflow_dir}/${_reflow_key/@/}.lock"

# Wait for an earlier reflow of this window by retrying the non-blocking
# acquire every 0.1s: a reflow takes well under a second, and the provenance
# helper's own backoff starts at one. Contention narration is discarded,
# since tmux paints a hook command's output onto the attached client's pane,
# and the lock is the dashboard's own, so no project records it.
_reflow_fd=""
_reflow_deadline=$(( SECONDS + BOARD_REFLOW_LOCK_WAIT_SECONDS ))
while :; do
  _reflow_rc=0
  PGAI_PROJECT_NAME="" pgai_lock_acquire "$_reflow_lock" dashboard "$BASHPID" \
    board-reflow none _reflow_fd 2>/dev/null || _reflow_rc=$?
  [[ "$_reflow_rc" -eq 1 && "$SECONDS" -lt "$_reflow_deadline" ]] || break
  sleep 0.1
done
# CONVERT: a reflow that cannot take the lock (still contended at the
# deadline, or refused) leaves the window to the reflow holding it; the
# hook raises another on the next size change. Nothing is printed.
[[ "$_reflow_rc" -eq 0 ]] || exit 0

for (( _pass = 1; _pass <= BOARD_REFLOW_MAX_PASSES; _pass++ )); do
  dashboard_reflow_board_window "$WINDOW"
  [[ -n "$DASHBOARD_BOARD_REFLOW_SIZE" ]] || break
  _now_size="$(tmux display-message -p -t "$WINDOW" '#{window_width}x#{window_height}' 2>/dev/null)" || break
  [[ "$_now_size" != "$DASHBOARD_BOARD_REFLOW_SIZE" ]] || break
done

pgai_lock_release "$_reflow_lock" "$_reflow_fd" 2>/dev/null
exit 0
