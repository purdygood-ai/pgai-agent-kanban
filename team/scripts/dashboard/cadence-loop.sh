#!/usr/bin/env bash
# cadence-loop.sh — visibility-aware refresh-cadence pane loop.
#
# The pane command create.sh sends for every rendering dashboard pane.
# Renders <renderer> once on arrival, then every <active_interval> seconds
# while the pane is visible -- its window is the active one AND a client is
# attached (lib/cadence.sh dashboard_pane_visible, the one visibility
# decision). Under --redraw change or change+slow a visible tick renders
# only when something the pane shows changed since its last render (or,
# for change+slow, when a slow tick is due), and otherwise writes nothing
# (lib/cadence_redraw.sh). While hidden it does not render at all: it only re-checks
# visibility every PGAI_DASHBOARD_HIDDEN_MULTIPLIER x <active_interval>
# seconds, and renders at once on the dashboard's activation-hook signal
# when its window becomes visible. Applies a bounded,
# per-pane-deterministic stagger jitter once before the first render.
#
# With --stream, <renderer> is a command that never returns (logs.sh,
# debug-logs.sh, cron-tail.sh following their logs): it is started once in
# its own process group, which is stopped while the pane is hidden and
# continued when it is visible again. See lib/cadence.sh for the full
# design and the race-safety argument for installing a real signal handler
# here.
#
# <renderer>'s STDERR is never left connected to the pane's display: it is
# appended to a pane-scoped debug log file under
# $(dashboard_state_dir logs)/<pane-label>.log, in the dashboard state
# folder <kanban root>/logs/dashboard (lib/state_dir.sh; resolved once per
# loop invocation; falls back to /dev/null if that target cannot be
# written, so a pane still renders its columns even then). This keeps
# quality-class narration a renderer writes to stderr -- e.g.
# lib/snapshot.sh's cooperative-cache cache-miss lines -- off the rendered
# columns, which is what stdout painting a tmux pane otherwise stamps it
# onto (see lib/cadence.sh's "WHY RENDER STDERR IS CAPTURED HERE" header).
# The loop keeps that log under [dashboard] pane_debug_log_max_bytes: at
# most once a minute, a log over the cap is copied to <pane-label>.log.1
# (one copy kept) and truncated in place, so a renderer holding it open
# goes on appending to it (lib/debug_log_cap.sh).
#
# Usage:
#   cadence-loop.sh --interval N [--stream] [--redraw CLASS] [--tail] \
#       [--hidden-multiplier N] [--jitter-bound N] -- <renderer> [args...]
#
# Flags:
#   --interval           Visible refresh interval in seconds (required;
#                          this is PGAI_DASHBOARD_REFRESH_SECONDS, or a
#                          pane-specific fixed interval such as the git/
#                          metadata windows' 10s or training-logs' 30s). For
#                          --stream, how often visibility is re-checked.
#   --stream             <renderer> never returns: run it once and stop/
#                          continue it with the pane's visibility
#   --redraw CLASS       When a visible tick renders (default: periodic):
#                          periodic     every tick
#                          change       only when the pane's input sets
#                                       changed since its last render
#                                       (lib/pane_inputs.sh)
#                          change+slow  as change, and also once
#                                       PGAI_DASHBOARD_SLOW_REFRESH_SECONDS
#                                       have passed since the last render
#                          Not with --stream, except periodic.
#                          change and change+slow also render once
#                          PGAI_DASHBOARD_FULL_REPAINT_SECONDS have passed
#                          since the last render; every class renders at
#                          once on the activation signal and on a resize
#                          (SIGWINCH), and again on the tick after a failed
#                          render. A render that exits non-zero or prints
#                          nothing leaves the last good frame with its last
#                          line replaced by a footer (exit status, time,
#                          debug log), cut to the pane width, and does not
#                          advance the gather stamp; the footer stays on the
#                          pane's last row when the frame fills it. Under
#                          redraw_on_change = false the class is ignored:
#                          every tick renders, painted line by line, with
#                          none of the above (lib/cadence_redraw.sh).
#   --tail               A frame taller than the pane shows its last rows,
#                          not its first: for a renderer that prints oldest
#                          first and whose newest lines must stay visible
#                          (the schedule window's event band, the
#                          auto-resolutions pane). Every frame is painted
#                          with no newline after its last line and at most
#                          as many lines as the pane has rows, so the pane
#                          never scrolls. Ignored with --stream.
#   --hidden-multiplier   Overrides PGAI_DASHBOARD_HIDDEN_MULTIPLIER (testing only)
#   --jitter-bound        Overrides PGAI_DASHBOARD_JITTER_MAX_SECONDS (testing only)
#   -h, --help            Show this help and exit
#
# Environment:
#   PGAI_DASHBOARD_PANE_SIGNAL             Signal the activation hook sends
#                                            (default: USR1)
#   PGAI_DASHBOARD_CADENCE_FORCE_STATE     Test-only: "active", "hidden", or
#                                            "file:<path>" (state read from
#                                            <path> on every check); bypasses
#                                            the real tmux visibility query
#                                            (see lib/cadence.sh)
#   PGAI_DASHBOARD_SLOW_REFRESH_SECONDS    change+slow only: the slow tick in
#                                            whole seconds (default: [dashboard]
#                                            slow_refresh_seconds in kanban.cfg,
#                                            else 30)
#   PGAI_DASHBOARD_FULL_REPAINT_SECONDS    change and change+slow: whole seconds
#                                            after which a render runs whatever
#                                            changed (default: [dashboard]
#                                            full_repaint_seconds in kanban.cfg,
#                                            else 60)
#   PGAI_DASHBOARD_REDRAW_ON_CHANGE        true or false (default: [dashboard]
#                                            redraw_on_change in kanban.cfg,
#                                            else true); false renders every
#                                            tick, painted line by line
#   PGAI_DASHBOARD_PANE_DEBUG_LOG_MAX_BYTES  The debug log's size cap in bytes
#                                            (default: [dashboard]
#                                            pane_debug_log_max_bytes in
#                                            kanban.cfg, else 1048576)
#   PGAI_DASHBOARD_DEBUG_LOG_CHECK_SECONDS Test-only: seconds between two
#                                            size checks of the debug log
#                                            (default: 60)
#   PGAI_DASHBOARD_GATHER_STAMP            Exported to <renderer>: the path of
#                                            this loop's gather stamp, a file
#                                            whose modification time is set
#                                            just before each render starts
#                                            (see lib/cadence_redraw.sh)

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

set -uo pipefail
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=../lib/dashboard_constants.sh
source "${SCRIPT_DIR}/../lib/dashboard_constants.sh"
# shellcheck source=lib/cadence.sh
source "${SCRIPT_DIR}/lib/cadence.sh"

INTERVAL=""
STREAM=false
REDRAW="periodic"
TAIL=0
HIDDEN_MULTIPLIER="${PGAI_DASHBOARD_HIDDEN_MULTIPLIER}"
JITTER_BOUND="${PGAI_DASHBOARD_JITTER_MAX_SECONDS}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --interval)
            INTERVAL="${2:-}"
            shift 2
            ;;
        --stream)
            STREAM=true
            shift
            ;;
        --redraw)
            REDRAW="${2:-}"
            shift 2
            ;;
        --tail)
            TAIL=1
            shift
            ;;
        --hidden-multiplier)
            HIDDEN_MULTIPLIER="${2:-}"
            shift 2
            ;;
        --jitter-bound)
            JITTER_BOUND="${2:-}"
            shift 2
            ;;
        --)
            shift
            break
            ;;
        *)
            echo "ERROR: Unknown argument: $1" >&2
            echo "Usage: $0 --interval N [--stream] [--redraw CLASS] [--tail] [--hidden-multiplier N] [--jitter-bound N] -- <renderer> [args...]" >&2
            exit 1
            ;;
    esac
done

if [[ -z "$INTERVAL" ]]; then
    echo "ERROR: --interval is required" >&2
    exit 1
fi

if [[ $# -eq 0 ]]; then
    echo "ERROR: a renderer command is required after --" >&2
    exit 1
fi

if ! dashboard_cadence_redraw_class_valid "$REDRAW"; then
    echo "ERROR: --redraw '${REDRAW}' is not a redraw class; use one of: ${PGAI_DASHBOARD_REDRAW_CLASSES}" >&2
    exit 1
fi

if [[ "$STREAM" == "true" && "$REDRAW" != "periodic" ]]; then
    echo "ERROR: --redraw ${REDRAW} needs a render loop; a --stream pane renders once and never re-renders" >&2
    exit 1
fi

if [[ "$REDRAW" != "periodic" ]] && dashboard_cadence_redraw_on_change; then
    # The change test and the pane's input sets (sourced only for the
    # classes that use them, so a periodic pane -- and every pane under
    # redraw_on_change = false -- pays nothing for them).
    # shellcheck source=lib/pane_inputs.sh
    source "${SCRIPT_DIR}/lib/pane_inputs.sh"
fi

dashboard_cadence_set_tail "$TAIL"

if [[ "$STREAM" == "true" ]]; then
    dashboard_cadence_run_stream "$INTERVAL" "$HIDDEN_MULTIPLIER" -- "$@"
else
    dashboard_cadence_run_loop "$INTERVAL" "$HIDDEN_MULTIPLIER" "$JITTER_BOUND" "$REDRAW" -- "$@"
fi
