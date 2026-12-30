#!/usr/bin/env bash
# create.sh
# Creates the pgai-kanban tmux dashboard session and attaches to it (run from
# inside another tmux session, it switches that client to it instead).
#
# Layout (Window "main" — dashboard overview):
#   ┌─────────────────────────────────────────┬──────────────────────────────┐
#   │ LEFT column (~75% width)                │ RIGHT column (~25% width)    │
#   │ HEADER (top ~11% height)                │                              │
#   ├─────────────────────────────────────────┤ QUEUES / per-project status  │
#   │ LIVE LOGS (middle ~40% — logs.sh)       │ (full height)                │
#   ├─────────────────────────────────────────┤ show-multi --mode queues     │
#   │ PROGRESS (full width of left column)    │ all projects' 5-agent        │
#   │ show-multi --mode progress              │ breakdown + working task     │
#   └─────────────────┴───────────────────────┴──────────────────────────────┘
#
# QUEUES right pane is full-height so all registered projects fit without
# clipping. The left column is subdivided into HEADER (top), LOGS (middle
# ~40%), and PROGRESS (bottom, full column width — the CRON pane that used to
# share this row now lives in its own "schedule" window, see below).
#
# Auxiliary windows (in creation order — see team/config/dashboard_windows.census
# for the authoritative, machine-readable window/pane list this comment
# summarizes in prose; the census is what create.sh is checked against):
#   operator       — the board plus a command line, three stacked rows,
#                           and a workbench column beside the top two:
#                           Rationale: inside a container attach there is no "just open another
#                           terminal" — this window is the container operator's whole workspace:
#                           watch the board and run commands, one screen.
#                           Top row (board), chosen by [dashboard] operator_board_agents:
#                             merged (default) — BUGS, PRIORITIES, REQUIREMENTS and one
#                               AGENTS column listing every task of the five role backlogs
#                               (column-render.sh --column-type agents);
#                             split — the visibility window's eight columns, running the
#                               same column-render.sh commands.
#                           Middle row (cmdline, 15% height, min 3 rows, board width):
#                             interactive bash login shell with shell-env sourced,
#                             cwd = $KANBAN_ROOT; pane title "operator".
#                           Right column (workbench, [dashboard] operator_workbench_pct
#                             of the width, default 40; board and cmdline height): the
#                             same interactive shell, pane title "workbench". Not built
#                             when the percentage is 0, the window is narrower than
#                             [dashboard] operator_workbench_min_cols (default 160), or a
#                             board column would get fewer than 15 columns beside it.
#                             The same test runs again whenever the window changes size
#                             (a client attaching at another width, a terminal resize):
#                             too narrow, the workbench moves to its own window named
#                             "workbench" and the board takes the full width; wide
#                             enough, it moves back (dashboard/board-reflow.sh).
#                           Bottom row: the visibility window's 1-row legend bar, full width.
#                           Both windows are built by lib/board_window.sh's
#                           dashboard_build_board_window, so their columns cannot drift.
#   visibility     — unified 3+5 visibility window (Dashboard 2.1); always the
#                           eight columns, whatever operator_board_agents says
#                           LEFT region (~40%): bugs / priority / requirements
#                           RIGHT region (~60%): pm / coder / writer / tester / cm
#                           Side-by-side horizontal split
#                           Each pane runs: cadence-loop.sh --interval <interval> --redraw change -- dashboard/column-render.sh <args>
#                           Designed for 120-char-wide terminals
#   attention      — cadence-loop.sh --redraw change+slow -- dashboard/attention.sh (BLOCKED tasks)
#   schedule       — cron/schedule content, split out of window "main"'s former
#                           CRON FIRINGS pane into its own window: two
#                           full-width bands stacked top to bottom.
#                           Top band (list, one row per roster agent plus
#                             its header, re-applied on resize and attach):
#                             status-band.sh — per-agent LAST FIRED /
#                             LAST RESULT / NEXT.
#                           Bottom band (event, remaining height):
#                             event-band.sh — merged, signal-only,
#                             chronologic wake-log stream across every agent.
#   git            — two vertical panes, each under cadence-loop.sh at a 10s
#                           active-window interval (visibility-aware: no render
#                           while hidden, visibility re-checked every interval x
#                           PGAI_DASHBOARD_HIDDEN_MULTIPLIER, immediate render on
#                           activation — see lib/cadence.sh):
#                           Left:  dashboard/git-status.sh, redrawn every tick
#                                  (--redraw periodic)
#                                  (branch, sync status, uncommitted changes, rc/* branches,
#                                   recent commits on main)
#                           Right: dashboard/git-recent-tags.sh, redrawn on a change
#                                  (--redraw change)
#                                  (Recent Tags listing, >=10 newest tags)
#   metadata       — single pane running dashboard/metadata.sh under
#                           cadence-loop.sh at a 10s active-window interval,
#                           redrawn on a change and on the slow tick
#                           (--redraw change+slow; visibility-aware — see
#                           lib/cadence.sh); shows
#                           kanban version, PM mode, HALT, and per-project rows
#                           (workflow type, active RC, last released, max_minor, max_major)
#   rc-metrics     — two vertical panes (history and current-RC economics),
#                           each under cadence-loop.sh at the standard
#                           $REFRESH_INTERVAL active-window interval, redrawn
#                           on a change and on the slow tick (--redraw
#                           change+slow; visibility-aware — see lib/cadence.sh):
#                           Left:  dashboard/metrics.sh
#                                  shows today's per-project metrics (RCs shipped and touched, wall time, tokens, tasks)
#                                  and current-RC progress (tasks done, elapsed, tokens so far)
#                           Right: show-metrics.sh
#                                  shows historical RC metrics from history.csv (last 10 RCs)
#   agent-metrics  — two vertical panes running agent-metrics.sh (average wall
#                           time, tokens, task count and totals per agent, per project;
#                           thousands-separated; CLI twin of the REST endpoint), each under
#                           cadence-loop.sh at the standard $REFRESH_INTERVAL active-window
#                           interval, redrawn on a change and on the slow tick
#                           (--redraw change+slow; visibility-aware — see lib/cadence.sh):
#                           Left:  live table over the newest 10 shipped RCs (the default span)
#                           Right: full-history report over every shipped RC (--all)
#   logs           — Logs full-screen — dashboard/logs.sh
#   debug-logs     — single-pane unified merged stream of all agents' debug logs
#                           ($KANBAN_ROOT/projects/<project>/logs/debug/<agent>.log)
#                           color-coded per agent; gated per project by project.cfg
#                           [debug] verbose_mode = true
#                           missing log files tolerated (tail -F waits for them)
#   training-logs  — single-pane unified view of all agents' newest training traces
#                           ($KANBAN_ROOT/projects/<project>/logs/training/<agent>/<ts>-<task-id>.md)
#                           color-coded per agent, sorted by mtime (newest at top)
#                           gated per project by project.cfg [training]
#                           reasoning_trace = true (PGAI_REASONING_TRACE=1 is
#                           deprecated and still shows every project); runs under cadence-loop.sh
#                           at a 30s active-window interval, redrawn on a change
#                           (--redraw change; visibility-aware — see lib/cadence.sh)
#   terminal       — two panes: the live log stream (logs.sh) on the left, one
#                           interactive shell at $KANBAN_ROOT on the right
#   human-review   — two vertical panes:
#                           Left (Approvals, ~65%): listing of all pending HUMAN-APPROVE
#                             gate tasks across ALL projects; one row per pending gate
#                             (project, RC, age, show content, approve cmd, reject cmd).
#                             Empty state: "no approvals pending." Unchanged from before
#                             (human-review.sh itself is untouched — byte-identical behavior).
#                           Right (Auto-Resolutions, ~35%): read-only listing of OVERWATCH's
#                             autonomous resolution ledger entries across ALL projects
#                             (RC, attempt N/M, decision, outcome, evidence links).
#                             Empty state: "no auto-resolutions." No action affordances —
#                             informs only, never approves or mutates state.
#                           Both panes run under cadence-loop.sh at the standard
#                           $REFRESH_INTERVAL active-window interval, redrawn on a
#                           change and on the slow tick (--redraw change+slow;
#                           visibility-aware — see lib/cadence.sh).
#   drill-N (N=1,2,...) — one window per registered project (all workflow types),
#                           numbered in projects.cfg priority order (drill-1, drill-2, ...).
#                           Release/feature projects: 5-pane release layout scoped to
#                           project N (header / queues / progress / cron / logs).
#                           Document-workflow projects: 2-pane document layout —
#                           top pane: show-document-drill.sh (artifact version library +
#                           document-pipeline progress); bottom pane: shared logs.
#                           Each drill-N window tab is colored with its project's
#                           dashboard_color.
#
# CENSUS-GENERATED:BEGIN window-order
# generated by team/scripts/dashboard/generate_window_docs.py from
# team/config/dashboard_windows.census. Do not hand-edit between
# these markers; run 'python3 team/scripts/dashboard/generate_window_docs.py'
# (from the repo root) and commit the result instead.
# Window order: main, operator, visibility, attention, schedule, git, metadata,
#               rc-metrics, agent-metrics, logs, debug-logs, training-logs,
#               terminal, human-review, drill-1, drill-2, ...
# CENSUS-GENERATED:END window-order
#
# Per-project drill/overview toggle (Feature 4):
#   Key binding: prefix + p
#   Cycles through: dashboard (overview)  →  drill-1  →  drill-2  →  ...  →  dashboard
#   Implemented by dashboard/project-toggle.sh.
#   With 1 project: cycles dashboard → drill-1 → dashboard (drill == overview).
#   With 2+ projects: each drill-N shows only project N's panes.
#
# One install per session: the session is stamped with this install's kanban
# root (tmux user option @pgai_kanban_root), and every pane, loop, hook and key
# binding runs with this install's root, KANBAN_ROOT, temp root and session
# name, whatever the tmux server's own environment holds. A session of the
# same name stamped with another install's root is refused (exit 1, error
# dashboard_create.session_of_another_install), never attached to; an
# unstamped session (built by an earlier version) is this install's.
#
# Usage:
#   create.sh [--no-tmux] [--print-schedule-floors] [--kanban-root <path>] [--session <name>]
#
# Flags:
#   --no-tmux               One-shot non-interactive output (print all panes to stdout)
#   --print-schedule-floors Diagnostic dry-run: print the schedule window's
#                           roster-derived heights (SCHEDULE_ROSTER_COUNT,
#                           HEADER_MIN_H, STATUS_BAND_MIN_H, SCHED_LIST_H,
#                           SCHED_EVENT_MIN_H) and exit before any tmux
#                           session is touched
#   --kanban-root           Override the kanban root path
#   --session               Override the tmux session name. Resolved as --session,
#                           then PGAI_DASHBOARD_SESSION_NAME, then kanban.cfg
#                           [dashboard] session_name, then pgai-kanban-dashboard.
#                           A name holding '.' or ':' is refused before anything
#                           is created (exit 1, error
#                           dashboard_create.session_name_invalid)
#   -h, --help              Show this help and exit
#
# Environment variables:
#   PGAI_DASHBOARD_REFRESH_SECONDS  Refresh interval in seconds (default: 5, range: 1-3600)
#   PGAI_DASHBOARD_SESSION_NAME     tmux session name when --session is not given
#                                   (outranks kanban.cfg [dashboard] session_name)
#   DASHBOARD_ROWS_PER_COLUMN       Rows each board column renders; outranks kanban.cfg
#                                   [dashboard] rows_per_column (default: 21)
#
# Requirements:
#   tmux >= 3.1

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Resolve script directory
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source project_paths lib for pp_* helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Source shared dashboard palette lib for DASHBOARD_TMUX_ACTIVE_WINDOW_STYLE
# (single home for the active-window tmux markup used in both
# status-format templates below).
# shellcheck source=../lib/dashboard_palette.sh
source "${SCRIPT_DIR}/../lib/dashboard_palette.sh"

# Source projects lib for projects_cfg_* helpers (multi-project registry)
# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/../lib/projects.sh"

# Source dev_tree helper (resolve_global_dev_tree / require_dev_tree)
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"

# Source shared dashboard constants (PGAI_WINDOW0_RIGHT_COL_PCT, etc.)
# shellcheck source=lib/dashboard_constants.sh
source "${SCRIPT_DIR}/../lib/dashboard_constants.sh"

# Source pane signal-safety + all-armed readiness handshake (trap-first-line
# preamble every pane command goes through, and the blocking wait create.sh's
# return is gated on below). See lib/pane_readiness.sh for the full design.
# shellcheck source=lib/pane_readiness.sh
source "${SCRIPT_DIR}/lib/pane_readiness.sh"

# Source the session-scoped activation-hook lifecycle (install/remove).
# Installed only after the all-armed handshake below succeeds — see
# lib/activation_hook.sh for the full design and why installing any
# earlier would reopen the race the handshake exists to close.
# shellcheck source=lib/activation_hook.sh
source "${SCRIPT_DIR}/lib/activation_hook.sh"
# shellcheck source=lib/schedule_layout.sh
source "${SCRIPT_DIR}/lib/schedule_layout.sh"
# The one session-name resolution create, attach, detach and kill share.
# shellcheck source=lib/session_name.sh
source "${SCRIPT_DIR}/lib/session_name.sh"

# Source the shared board-window builder: the one split ladder and
# absolute-width resize pass both the operator and visibility windows are
# built from (see lib/board_window.sh's header for the sizing rules).
# shellcheck source=lib/board_window.sh
source "${SCRIPT_DIR}/lib/board_window.sh"

# Source the operator shell start-up sequence: login shell, re-armed pane
# signal trap, guarded ~/.bashrc, shell-env after it, screen clear, pane
# title (see lib/operator_shell.sh's header for the ordering rules).
# shellcheck source=lib/operator_shell.sh
source "${SCRIPT_DIR}/lib/operator_shell.sh"

# Source the redraw_on_change off-switch resolution the panes' loops use
# (dashboard_cadence_redraw_on_change), so the status bar follows the same
# switch: under redraw_on_change = false it keeps the periodic bar.
# shellcheck source=lib/cadence_redraw.sh
source "${SCRIPT_DIR}/lib/cadence_redraw.sh"

# Source the dual-channel error-contract emitter for the incomplete-session
# and all-armed timeout refusals below (both BLOCK-WORTHY; see each refusal
# site for the classification argument).
# shellcheck source=../lib/error_contract.sh
source "${SCRIPT_DIR}/../lib/error_contract.sh"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
# The --session value; the session name itself is resolved after kanban.cfg
# is known (dashboard_resolve_session_name, below).
SESSION_FLAG=""
NO_TMUX=false
PRINT_SCHEDULE_FLOORS=false

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-tmux)
      NO_TMUX=true
      shift
      ;;
    --print-schedule-floors)
      # Diagnostic dry-run: print SCHEDULE_ROSTER_COUNT, HEADER_MIN_H,
      # STATUS_BAND_MIN_H, SCHED_LIST_H and SCHED_EVENT_MIN_H and exit before
      # any tmux session is touched. Exists so
      # team/tests/unit/test_schedule_roster_completeness.py can pin the
      # creation-time roster floors against a fixture crontab without
      # spinning up a real tmux session; no production call site uses this
      # flag.
      PRINT_SCHEDULE_FLOORS=true
      shift
      ;;
    --kanban-root)
      KANBAN_ROOT="${2:-$KANBAN_ROOT}"
      shift 2
      ;;
    --session)
      SESSION_FLAG="${2:-$SESSION_FLAG}"
      shift 2
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      echo "Usage: $0 [--no-tmux] [--print-schedule-floors] [--kanban-root <path>] [--session <name>]" >&2
      exit 1
      ;;
  esac
done

# Pass kanban-root through to renderer scripts
RENDERER_ARGS=(--kanban-root "$KANBAN_ROOT")

# ---------------------------------------------------------------------------
# Establish framework environment — shell-env (mirrors wake_common.sh)
#
# PRINCIPLE: every kanban entry point must establish its own environment by
# sourcing shell-env before spawning child processes.  env_bootstrap.sh,
# sourced at the top of this script, has already sourced the root's shell-env
# once, so pane scripts (logs.sh, debug-logs.sh, next-cron-firings.sh, etc.)
# inherit PGAI_AGENT_KANBAN_ROOT_PATH, PATH, the Python venv activation, and
# model vars — without relying on the operator's interactive shell having
# pre-loaded any of these values.  A second source here, under strict mode,
# would stop on a shell-env that tests an unset variable.
#
# shell-env is optional — the dashboard works without it if the operator's shell
# already carries the required vars, or if the operator prefers not to use it.
# ---------------------------------------------------------------------------
# Export PGAI_AGENT_KANBAN_ROOT_PATH so spawned pane child processes inherit it
# even when shell-env does not re-export it (belt-and-suspenders).
export PGAI_AGENT_KANBAN_ROOT_PATH

# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
# ---------------------------------------------------------------------------
# Source config — INI format (kanban.cfg) replaces legacy config.cfg
# read_ini available via project_paths.sh (sourced above).
# ---------------------------------------------------------------------------
if [[ -f "${KANBAN_ROOT}/kanban.cfg" ]]; then
    export PGAI_DASHBOARD_REFRESH_SECONDS="${PGAI_DASHBOARD_REFRESH_SECONDS:-$(read_ini "${KANBAN_ROOT}/kanban.cfg" dashboard refresh_seconds 5)}"
    _raw_workbench_pct="$(read_ini "${KANBAN_ROOT}/kanban.cfg" dashboard operator_workbench_pct "")"
    _raw_workbench_min_cols="$(read_ini "${KANBAN_ROOT}/kanban.cfg" dashboard operator_workbench_min_cols "")"
    _raw_board_agents="$(read_ini "${KANBAN_ROOT}/kanban.cfg" dashboard operator_board_agents merged)"
    DASHBOARD_ROWS_PER_COLUMN="$(config_dashboard_rows_per_column "${KANBAN_ROOT}/kanban.cfg")"
fi
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# Session name: --session, then PGAI_DASHBOARD_SESSION_NAME, then kanban.cfg
# [dashboard] session_name, then the default (lib/session_name.sh). Exported
# so every child this script starts sees the session it is building.
SESSION_NAME="$(dashboard_resolve_session_name "$SESSION_FLAG" "$KANBAN_ROOT")"
if [[ "$SESSION_NAME" == *[.:]* ]]; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): tmux stores a session name
  # holding '.' or ':' under another name ('kb.1' becomes 'kb_1'), so the
  # build could not find the session it created and kill.sh, attach.sh and
  # detach.sh could not name it. Refused before anything is created; the
  # remedy is the same command with those characters made '-'.
  _session_name_safe="${SESSION_NAME//[.:]/-}"
  pgai_emit_error_contract \
    "dashboard_create.session_name_invalid" \
    "tmux session name '${SESSION_NAME}' holds '.' or ':', which tmux does not keep in a session name (it would store another name), so the dashboard could not find or kill the session it built. Nothing was created." \
    "$(printf '%q' "$(realpath -m -s -- "$KANBAN_ROOT")/scripts/dashboard/create.sh") --session $(printf '%q' "$_session_name_safe")"
  # CENSUS-ANCHOR: dashboard-create-session-name-invalid-01
  exit 1
fi
export PGAI_DASHBOARD_SESSION_NAME="$SESSION_NAME"
unset SESSION_FLAG

# ---------------------------------------------------------------------------
# Install scope — the root, KANBAN_ROOT, temp root and session name every
# pane, loop, hook and key binding of this dashboard runs with. The tmux
# server's own environment may be another install's (whichever client
# started the server), so none of them is left to it: create.sh exports the
# four here for its own children, every pane's first command exports them
# (DASHBOARD_PANE_INSTALL_ENV, lib/pane_readiness.sh "INSTALL SCOPE"), and
# the session's environment is set to them right after new-session, with
# every live name (PGAI_PROJECT_ROOT, STOP_FILE, ...) set to this run's own
# value or removed. The root is this run's own --kanban-root, made absolute,
# so a shell-env sourced above that names another root does not move it.
# ---------------------------------------------------------------------------
KANBAN_ROOT="$(realpath -m -s -- "$KANBAN_ROOT")"
export KANBAN_ROOT
export PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT"
PGAI_AGENT_KANBAN_TEMP_DIR="$(pgai_temp_dir)"
export PGAI_AGENT_KANBAN_TEMP_DIR
DASHBOARD_PANE_INSTALL_ENV="$(dashboard_install_env_export "$KANBAN_ROOT" "$PGAI_AGENT_KANBAN_TEMP_DIR" "$SESSION_NAME")"

# ---------------------------------------------------------------------------
# Refresh interval — PGAI_DASHBOARD_REFRESH_SECONDS (default: 5)
# Must be a positive integer in [1, 3600]. Invalid values fall back to 5.
# ---------------------------------------------------------------------------
_DEFAULT_REFRESH=5
_raw_refresh="${PGAI_DASHBOARD_REFRESH_SECONDS:-}"
if [[ -z "$_raw_refresh" ]]; then
  REFRESH_INTERVAL=$_DEFAULT_REFRESH
elif [[ "$_raw_refresh" =~ ^[0-9]+$ ]] && \
     [[ "$_raw_refresh" -ge 1 ]] && \
     [[ "$_raw_refresh" -le 3600 ]]; then
  REFRESH_INTERVAL=$_raw_refresh
else
  echo "WARNING: PGAI_DASHBOARD_REFRESH_SECONDS='${_raw_refresh}' is invalid (must be integer 1-3600); defaulting to ${_DEFAULT_REFRESH}s." >&2
  REFRESH_INTERVAL=$_DEFAULT_REFRESH
fi
unset _raw_refresh _DEFAULT_REFRESH

# ---------------------------------------------------------------------------
# Operator workbench column — [dashboard] operator_workbench_pct (default 40)
# and operator_workbench_min_cols (default 160), read from kanban.cfg above.
# operator_workbench_pct is the workbench's share of the operator window's
# width, a whole number 0-99; 0 builds no workbench and leaves the window
# exactly as it is without one. operator_workbench_min_cols is the
# narrow-window guard, a whole number 0-10000: a window narrower than it
# gets no workbench (at creation the board builder prints one NOTICE line
# naming both numbers); 0 turns the guard off. Independently of it, no
# workbench is built where a board column would get fewer than 15 columns
# beside it (one NOTICE line naming the width). The session is created
# 220 columns wide; a client that attaches narrower, or a terminal resized
# narrower, re-runs both tests (dashboard/board-reflow.sh). An invalid
# value falls back to its default with one warning line naming the key.
# ---------------------------------------------------------------------------
_DEFAULT_WORKBENCH_PCT=40
_raw_workbench_pct="${_raw_workbench_pct:-}"
if [[ -z "$_raw_workbench_pct" ]]; then
  OPERATOR_WORKBENCH_PCT=$_DEFAULT_WORKBENCH_PCT
elif [[ "$_raw_workbench_pct" =~ ^[0-9]{1,3}$ ]] && [[ "$((10#$_raw_workbench_pct))" -le 99 ]]; then
  OPERATOR_WORKBENCH_PCT=$((10#$_raw_workbench_pct))
else
  echo "WARNING: [dashboard] operator_workbench_pct='${_raw_workbench_pct}' is invalid (must be a whole number 0-99); defaulting to ${_DEFAULT_WORKBENCH_PCT}." >&2
  OPERATOR_WORKBENCH_PCT=$_DEFAULT_WORKBENCH_PCT
fi
unset _raw_workbench_pct _DEFAULT_WORKBENCH_PCT

_DEFAULT_WORKBENCH_MIN_COLS=160
_raw_workbench_min_cols="${_raw_workbench_min_cols:-}"
if [[ -z "$_raw_workbench_min_cols" ]]; then
  OPERATOR_WORKBENCH_MIN_COLS=$_DEFAULT_WORKBENCH_MIN_COLS
elif [[ "$_raw_workbench_min_cols" =~ ^[0-9]{1,5}$ ]] && [[ "$((10#$_raw_workbench_min_cols))" -le 10000 ]]; then
  OPERATOR_WORKBENCH_MIN_COLS=$((10#$_raw_workbench_min_cols))
else
  echo "WARNING: [dashboard] operator_workbench_min_cols='${_raw_workbench_min_cols}' is invalid (must be a whole number 0-10000); defaulting to ${_DEFAULT_WORKBENCH_MIN_COLS}." >&2
  OPERATOR_WORKBENCH_MIN_COLS=$_DEFAULT_WORKBENCH_MIN_COLS
fi
unset _raw_workbench_min_cols _DEFAULT_WORKBENCH_MIN_COLS

# ---------------------------------------------------------------------------
# Operator board column set — [dashboard] operator_board_agents (default
# merged), read from kanban.cfg above. merged builds the operator window's
# board as BUGS, PRIORITIES, REQUIREMENTS and one AGENTS column (3 + 1);
# split builds the visibility window's eight columns (3 + 5). The
# visibility window ignores the key. Absent or blank means merged, and the
# value is matched case-insensitively; anything else falls back to merged
# with one warning line naming the key.
# ---------------------------------------------------------------------------
_DEFAULT_BOARD_AGENTS=merged
_raw_board_agents="${_raw_board_agents:-}"
case "${_raw_board_agents,,}" in
  "")
    OPERATOR_BOARD_AGENTS=$_DEFAULT_BOARD_AGENTS
    ;;
  merged|split)
    OPERATOR_BOARD_AGENTS="${_raw_board_agents,,}"
    ;;
  *)
    echo "WARNING: [dashboard] operator_board_agents='${_raw_board_agents}' is invalid (must be merged or split); defaulting to ${_DEFAULT_BOARD_AGENTS}." >&2
    OPERATOR_BOARD_AGENTS=$_DEFAULT_BOARD_AGENTS
    ;;
esac
unset _raw_board_agents _DEFAULT_BOARD_AGENTS

# ---------------------------------------------------------------------------
# Rows per column — DASHBOARD_ROWS_PER_COLUMN, else kanban.cfg [dashboard]
# rows_per_column (read above), else 21 — config_loader.sh's
# config_dashboard_rows_per_column resolves it and holds the default.
# Kanban-level (global) setting: controls how many items each column in the
# unified visibility window renders.  Not a per-project setting.
# Must be a positive integer.  Invalid values (non-integer, <=0) log a
# warning and fall back to the default.
# ---------------------------------------------------------------------------
_rows_default="$(config_dashboard_rows_per_column --default)"
_raw_rows="${DASHBOARD_ROWS_PER_COLUMN:-}"
if [[ -z "$_raw_rows" ]]; then
  DASHBOARD_ROWS_PER_COLUMN=$_rows_default
elif [[ "$_raw_rows" =~ ^[0-9]+$ ]] && [[ "$_raw_rows" -gt 0 ]]; then
  DASHBOARD_ROWS_PER_COLUMN=$_raw_rows
else
  echo "WARNING: DASHBOARD_ROWS_PER_COLUMN / [dashboard] rows_per_column='${_raw_rows}' is invalid (must be a positive integer); defaulting to ${_rows_default}." >&2
  DASHBOARD_ROWS_PER_COLUMN=$_rows_default
fi
export DASHBOARD_ROWS_PER_COLUMN
unset _raw_rows _rows_default

# ---------------------------------------------------------------------------
# Right-column width percentage — sourced from the shared dashboard constant.
# The value (25%) is defined once in lib/dashboard_constants.sh and shared
# by both the layout (here) and verify-window0-geometry.sh so they cannot
# diverge.
# ---------------------------------------------------------------------------
QUEUES_PCT="${PGAI_WINDOW0_RIGHT_COL_PCT}"
export QUEUES_PCT

# ---------------------------------------------------------------------------
# --no-tmux mode: one-shot output to stdout
# ---------------------------------------------------------------------------
if [[ "$NO_TMUX" == "true" ]]; then
  SEPARATOR="════════════════════════════════════════════════════════════════════════"

  echo "$SEPARATOR"
  echo "  HEADER"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/show-multi.sh" --mode header "${RENDERER_ARGS[@]}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  QUEUES"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/show-multi.sh" --mode queues "${RENDERER_ARGS[@]}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  PROGRESS"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/show-multi.sh" --mode progress "${RENDERER_ARGS[@]}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  NEXT CRON FIRINGS"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/next-cron-firings.sh" --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  ATTENTION (BLOCKED TASKS)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/attention.sh" "${RENDERER_ARGS[@]}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  VISIBILITY — DISCOVERY PIPELINE (all projects, mixed)"
  echo "$SEPARATOR"
  # --all-projects mode: render each column from all registered projects.
  # Placeholder positional args ("none") satisfy arg-parsing requirements
  # but are ignored when --all-projects is set.
  for _col_label in BUGS PRIORITIES REQUIREMENTS; do
    "${SCRIPT_DIR}/column-render.sh" input none none \
      --label "${_col_label}" --kanban-root "${KANBAN_ROOT}" --all-projects || true
    echo ""
  done

  echo ""
  echo "$SEPARATOR"
  echo "  VISIBILITY — AGENT QUEUES (all projects, mixed)"
  echo "$SEPARATOR"
  for _q in PM CODER WRITER TESTER CM; do
    "${SCRIPT_DIR}/column-render.sh" queue none \
      --label "${_q}" --kanban-root "${KANBAN_ROOT}" --all-projects || true
    echo ""
  done

  echo ""
  echo "$SEPARATOR"
  echo "  VISIBILITY LEGEND"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/legend-render.sh" --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  CRON LOGS (last 10 lines each)"
  echo "$SEPARATOR"
  # --no-tmux mode: cron-tail.sh is designed for persistent tmux panes
  # (it blocks indefinitely).  Use direct one-shot tail here instead.
  # cron-<agent>.log files are at $KANBAN_ROOT/logs/ — the cron
  # template redirects there directly, not into any project subdir.
  _CRON_LOG_DIR="${KANBAN_ROOT}/logs"
  for _a in pm cm coder writer tester; do
    _CRON_LOG="${_CRON_LOG_DIR}/cron-${_a}.log"
    echo "--- cron-${_a}.log ---"
    if [[ -f "$_CRON_LOG" ]]; then
      tail -n 10 "$_CRON_LOG" 2>/dev/null || true
    else
      echo "(no log yet)"
    fi
    echo ""
  done

  echo ""
  echo "$SEPARATOR"
  echo "  GIT STATUS"
  echo "$SEPARATOR"
  PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-}" "${SCRIPT_DIR}/git-status.sh" || true

  echo ""
  echo "$SEPARATOR"
  echo "  METRICS HISTORY (show-metrics.sh)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/show-metrics.sh" --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  AGENT METRICS (live table, agent-metrics.sh)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/agent-metrics.sh" --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  AGENT METRICS (full-history report, agent-metrics.sh --all)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/agent-metrics.sh" --all --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  RECENT LOGS"
  echo "$SEPARATOR"
  # Tail recent activity from both cron logs ($KANBAN_ROOT/logs/cron-*.log)
  # and per-firing wake batch logs ($KANBAN_ROOT/logs/agents/*-batch-*.log).
  LOG_FILES=()
  while IFS= read -r f; do
    LOG_FILES+=("$f")
  done < <(ls -t "${KANBAN_ROOT}/logs"/cron-*.log "${KANBAN_ROOT}/logs/agents"/*-batch-*.log 2>/dev/null | head -5 || true)

  if [[ ${#LOG_FILES[@]} -gt 0 ]]; then
    tail -n 30 "${LOG_FILES[@]}" 2>/dev/null | "${SCRIPT_DIR}/../log-filter.sh" || true
  else
    echo "(no log files found)"
  fi

  echo ""
  echo "$SEPARATOR"
  echo "  HUMAN-REVIEW (PENDING APPROVALS)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/human-review.sh" --kanban-root "${KANBAN_ROOT}" || true

  echo ""
  echo "$SEPARATOR"
  echo "  HUMAN-REVIEW (AUTO-RESOLUTIONS)"
  echo "$SEPARATOR"
  "${SCRIPT_DIR}/auto-resolutions.sh" --kanban-root "${KANBAN_ROOT}" || true

  exit 0
fi

# ---------------------------------------------------------------------------
# tmux mode: check requirements
# ---------------------------------------------------------------------------
if ! command -v tmux &>/dev/null; then
  echo "ERROR: tmux is not installed or not in PATH." >&2
  echo "  Please install tmux 2.0+ and re-run this script." >&2
  echo "  On RHEL/Rocky Linux: sudo dnf install -y tmux" >&2
  exit 1
fi

# Check tmux version >= 3.1 (split-window -l N% requires 3.1+). The version
# is read by pgai_agent_kanban.lib.tmux_version, the reader the cold image
# test uses too: "tmux 3.3a" reads 3.3, "tmux next-3.4" reads 3.4.
# shellcheck source=../lib/pp_run_ops.sh
source "${SCRIPT_DIR}/../lib/pp_run_ops.sh"
TMUX_VERSION="$(pp_run_ops pgai_agent_kanban.lib.tmux_version "$(tmux -V 2>/dev/null || true)" 2>/dev/null || true)"
TMUX_MAJOR=""
TMUX_MINOR=0
if [[ "$TMUX_VERSION" =~ ^([0-9]+)\.([0-9]+)$ ]]; then
  TMUX_MAJOR="${BASH_REMATCH[1]}"
  TMUX_MINOR="${BASH_REMATCH[2]}"
fi
if [[ -z "$TMUX_MAJOR" ]] || \
   [[ "$TMUX_MAJOR" -lt 3 ]] || \
   { [[ "$TMUX_MAJOR" -eq 3 ]] && [[ "$TMUX_MINOR" -lt 1 ]]; }; then
  echo "tmux >= 3.1 required (found ${TMUX_VERSION:-unknown}): the dashboard uses split-window -l N% sizing" >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# Schedule roster count — resolved ONCE, here, for every home that needs a
# roster-derived pane height: window-0's HEADER tile and window-4's list
# band (status-band.sh) — see further below for both. Both are sized so the
# FULL roster fits without a runtime "+N more" truncation marker (HEADER
# tile) or a dropped agent row (list band) ever firing. Uses the same team/pm-agent/lib/cron_parser.py
# next_firings() the renderers themselves call on every pane refresh — never
# a hardcoded count, and never the pre-OVERWATCH literal five.
# ---------------------------------------------------------------------------
SCHEDULE_CRON_PARSER_LIB="${SCRIPT_DIR}/../../pm-agent/lib/cron_parser.py"
SCHEDULE_ROSTER_COUNT="$(dashboard_schedule_roster_count "$SCHEDULE_CRON_PARSER_LIB" "$KANBAN_ROOT")"
[[ "$SCHEDULE_ROSTER_COUNT" =~ ^[0-9]+$ ]] || SCHEDULE_ROSTER_COUNT=0

# HEADER_MIN_H, STATUS_BAND_MIN_H and SCHED_LIST_H — the roster-derived
# pane heights that make window-0's HEADER tile and window-4's list band
# tall enough for the FULL roster (see the resize blocks further below,
# which use these values and never recompute them — single source of
# truth, matching every other constant in lib/dashboard_constants.sh).
# Pure arithmetic on SCHEDULE_ROSTER_COUNT plus each renderer's own
# reserved-row constant; none depend on a live tmux window's size, so all
# are resolved here, before any tmux session query. SCHED_LIST_H is the
# list band's exact height (lib/schedule_layout.sh), the value the
# window's resize/attach hooks re-apply; SCHED_EVENT_MIN_H is the event
# band height the window is laid out to leave below it, the band that
# shrinks first when the window is shorter.
HEADER_MIN_H=$(( SCHEDULE_ROSTER_COUNT + PGAI_SCHEDULE_HEADER_RESERVED_ROWS ))
STATUS_BAND_MIN_H=$(( SCHEDULE_ROSTER_COUNT + PGAI_STATUS_BAND_RESERVED_ROWS ))
SCHED_LIST_H="$(dashboard_schedule_list_rows "$SCHEDULE_ROSTER_COUNT")"
SCHED_EVENT_MIN_H="$PGAI_SCHEDULE_EVENT_MIN_ROWS"

if [[ "$PRINT_SCHEDULE_FLOORS" == "true" ]]; then
  printf 'SCHEDULE_ROSTER_COUNT=%s\n' "$SCHEDULE_ROSTER_COUNT"
  printf 'HEADER_MIN_H=%s\n' "$HEADER_MIN_H"
  printf 'STATUS_BAND_MIN_H=%s\n' "$STATUS_BAND_MIN_H"
  printf 'SCHED_LIST_H=%s\n' "$SCHED_LIST_H"
  printf 'SCHED_EVENT_MIN_H=%s\n' "$SCHED_EVENT_MIN_H"
  exit 0
fi

# ---------------------------------------------------------------------------
# If session already exists, attach and exit -- only to a finished build
# ---------------------------------------------------------------------------
# "=NAME" targets exactly that session; a bare name would prefix-match another.
# The build's last step sets the session's @pgai_build_complete option to 1
# (just before the final attach, below). A session without it is one whose
# build stopped after new-session -- a pane-arm timeout, any failure, an
# interrupt -- or is still running in another terminal: missing panes, no
# activation hook. It is never attached to; the run names the rebuild.
if tmux has-session -t "=$SESSION_NAME" 2>/dev/null; then
  # A session stamped with another install's root (@pgai_kanban_root, set
  # right after new-session below) is that install's dashboard: attaching
  # would hand this install's operator the other install's panes. An
  # unstamped session, built by an earlier version, is read as this
  # install's (lib/session_name.sh, dashboard_session_foreign_root).
  if _foreign_root="$(dashboard_session_foreign_root "$SESSION_NAME" "$KANBAN_ROOT")"; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): attaching acts on another
    # install's dashboard under this install's name. The remedy gives this
    # install a session of its own, runnable as printed.
    pgai_emit_error_contract \
      "dashboard_create.session_of_another_install" \
      "$(dashboard_foreign_session_message "$SESSION_NAME" "$_foreign_root" "$KANBAN_ROOT" "attaching to it")" \
      "$(dashboard_foreign_session_remedy create.sh "$KANBAN_ROOT" "$SESSION_NAME")"
    # CENSUS-ANCHOR: dashboard-create-session-of-another-install-01
    exit 1
  fi
  if [[ "$(tmux show-options -qv -t "=${SESSION_NAME}:" @pgai_build_complete 2>/dev/null)" == "1" ]]; then
    echo "Session '$SESSION_NAME' already exists — attaching."
    dashboard_attach_session "$SESSION_NAME"
    exit
  fi
  # BLOCK-WORTHY (docs/blocking-site-census.md): attaching would hand the
  # operator a session that does not satisfy the dashboard's invariants
  # (every pane built and armed, the activation hook installed), and tearing
  # it down unasked could kill a build still running elsewhere or the state
  # an operator is inspecting. The remedy is the rebuild, runnable as printed.
  _incomplete_create_cmd="$(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/create.sh") --session $(printf '%q' "${SESSION_NAME}")"
  pgai_emit_error_contract \
    "dashboard_create.session_incomplete" \
    "tmux session '${SESSION_NAME}' exists but its dashboard build never finished (no @pgai_build_complete marker): an earlier create.sh stopped after creating it, or one is still building it, so it may be missing panes and the activation hook. Not attaching." \
    "If no other create.sh is still building it, rebuild it: $(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/kill.sh") --session $(printf '%q' "${SESSION_NAME}") && ${_incomplete_create_cmd}"
  # CENSUS-ANCHOR: dashboard-create-session-incomplete-01
  exit 1
fi

# ---------------------------------------------------------------------------
# Build per-pane shell commands
# ---------------------------------------------------------------------------
# Every path a pane command, hook or key binding carries is written
# shell-quoted (printf %q): the commands are typed into a pane's shell, or run
# by tmux through one, so an unquoted path holding a space would split into
# two words. A path with no such character reads the same either way.
Q_SCRIPT_DIR="$(printf '%q' "$SCRIPT_DIR")"
Q_KANBAN_ROOT="$(printf '%q' "$KANBAN_ROOT")"
Q_RENDERER_ARGS="$(printf '%q ' "${RENDERER_ARGS[@]}")"
Q_RENDERER_ARGS="${Q_RENDERER_ARGS% }"
HEADER_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-multi.sh --mode header ${Q_RENDERER_ARGS}"
QUEUES_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-multi.sh --mode queues ${Q_RENDERER_ARGS}"
PROGRESS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-multi.sh --mode progress ${Q_RENDERER_ARGS}"
ATTENTION_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/attention.sh --kanban-root ${Q_KANBAN_ROOT}"
# The log panes stream forever (logs.sh follows its logs with tail -F), so
# they run under cadence-loop.sh --stream: the stream is stopped while its
# pane is hidden and continued when it is visible again (lib/cadence.sh).
LOGS_PANE_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --stream --interval ${REFRESH_INTERVAL} -- ${Q_SCRIPT_DIR}/logs.sh --kanban-root ${Q_KANBAN_ROOT}"
LOGS_WIN_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --stream --interval ${REFRESH_INTERVAL} -- ${Q_SCRIPT_DIR}/logs.sh --kanban-root ${Q_KANBAN_ROOT}"

# Visibility window — unified 8-column mixed-project layout (Dashboard 2.1)
#
# All 8 columns render data from EVERY registered project simultaneously.
# The --all-projects flag is passed to column-render.sh; the
# per-project directory/file placeholders ("none") are positional
# requirements only — the renderer ignores them and reads projects.cfg instead.
#
# Width guidance (40/60 split at ~220-char terminal, leaving room for borders):
#   Input cols (3, left 40%):  floor(0.4 * 220 / 3) ≈ 29 chars each
#   Queue cols (5, right 60%): floor(0.6 * 220 / 5) ≈ 26 chars each
# Exact widths are computed post-creation by resize-pane (see below).
# The placeholder widths here are for while-loop pane commands; they control
# Python's truncation budget.  We use conservative estimates so truncation
# does not clip during the resize window.
#
# Dashboard re-reads projects.cfg on each iteration: column-render.sh
# reads projects.cfg on every refresh cycle.  No cached project list is embedded
# in the command.
#
# IMPORTANT — why cadence-loop.sh, not watch:
#   procps-ng watch(1) with -c / --color only preserves basic 16-color ANSI
#   sequences (\033[3Xm, \033[9Xm).  It silently drops 24-bit truecolor sequences
#   (\033[38;2;R;G;Bm) that project_tag_color() emits for per-project ■ glyphs.
#   cadence-loop.sh's render step (lib/cadence.sh dashboard_cadence_render_once)
#   is watch-equivalent but passes all ANSI sequences through to tmux unmodified,
#   so per-project display_color values render correctly — and additionally
#   makes every one of these panes visibility-aware (hidden windows tick
#   PGAI_DASHBOARD_HIDDEN_MULTIPLIER-times slower, refresh-on-activate wakes
#   them immediately) and staggers their first render with a bounded per-pane
#   jitter. Cleanup: tmux pane exit kills the shell running the loop; no
#   orphaned processes.
_vis_render_script="${Q_SCRIPT_DIR}/column-render.sh"
# Render widths of the board's input and queue columns, and the same widths
# declared to every board column with --board-widths: whichever column builds
# a tick pre-renders all eight at these widths, so the other seven print
# their pre-rendered slice without starting Python (column-render.sh header;
# lib/dashboard/column_render_board_serve.sh). Change a width here and both
# follow.
_vis_input_width=29
_vis_queue_width=26
_all_proj_flags="--all-projects --kanban-root ${Q_KANBAN_ROOT} --board-widths input=${_vis_input_width},queue=${_vis_queue_width}"

# Top row: discovery pipeline columns — input subcommand with placeholder paths.
# "none" placeholders satisfy positional arg requirements; --all-projects overrides.
#
# Cadence: each of these now runs under cadence-loop.sh (visibility-aware
# interval, refresh-on-activate, per-pane stagger jitter — see
# lib/cadence.sh) instead of a hand-rolled "clear; while true; do ...;
# sleep; done" loop with a flat interval. The renderer invocation after
# `--` is unchanged; cadence-loop.sh's render step reproduces the exact
# same flicker-free tput redraw the old inline loop body used. Every board
# column and the legend redraw only when their inputs change (--redraw
# change, the class their census C records declare).
VIS_BUGS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label BUGS ${_all_proj_flags}"
VIS_PRIORITY_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label PRIORITIES ${_all_proj_flags}"
VIS_REQUIREMENTS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label REQUIREMENTS ${_all_proj_flags}"

# Bottom row: agent queue columns — queue subcommand with placeholder path.
VIS_PM_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label PM ${_all_proj_flags}"
VIS_CODER_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label CODER ${_all_proj_flags}"
VIS_WRITER_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label WRITER ${_all_proj_flags}"
VIS_TESTER_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label TESTER ${_all_proj_flags}"
VIS_CM_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label CM ${_all_proj_flags}"

# Merged operator board (operator_board_agents = merged): the three input
# columns, then one AGENTS column listing every task of the five role
# backlogs (column-render.sh --column-type agents). The AGENTS render width
# fits a project glyph, a space and a right-aligned CODER-YYYYMMDD-NNN key
# with room to spare; at 220 columns beside the default 40% workbench the
# builder makes the AGENTS pane 32 columns wide. The four commands declare
# one width set that adds agents= to the input and queue widths, so
# whichever of them builds a tick pre-renders the AGENTS column too, and the
# other three print their slice without starting Python. The input commands
# are the VIS_* ones above with only that --board-widths value changed.
_op_agents_width=30
_op_merged_proj_flags="--all-projects --kanban-root ${Q_KANBAN_ROOT} --board-widths input=${_vis_input_width},queue=${_vis_queue_width},agents=${_op_agents_width}"
OP_BUGS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label BUGS ${_op_merged_proj_flags}"
OP_PRIORITY_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label PRIORITIES ${_op_merged_proj_flags}"
OP_REQUIREMENTS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label REQUIREMENTS ${_op_merged_proj_flags}"
OP_AGENTS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_op_agents_width} --label AGENTS --column-type agents ${_op_merged_proj_flags}"

# Legend bar: persistent color legend beneath the board columns.
# Runs under cadence-loop.sh (not watch) to preserve the 24-bit truecolor
# sequences legend-render.sh emits for per-project color swatches.
VIS_LEGEND_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change -- ${Q_SCRIPT_DIR}/legend-render.sh --kanban-root ${Q_KANBAN_ROOT}"

# Operator window aggregated commands:
# Each command combines all columns for its region into a single pane — stacked vertically
# within one refresh loop — using the same _vis_render_script and _all_proj_flags as the
# VIS_*_CMD variables above (same code path; fixture string-compare targets these variables).
# The combined renderer sequence is wrapped in `bash -c '{ ...; }'` so it is
# passed to cadence-loop.sh as a single argv element cadence-loop.sh's
# render step can execute directly (see lib/cadence.sh
# dashboard_cadence_render_once), exactly reproducing the old inline
# compound-group body. No current layout sends either aggregate to a pane,
# so neither maps to a census pane: both redraw every tick (--redraw periodic).
#
# Left aggregate: bugs + priority + requirements (mirrors Visibility window left region).
OP_VIS_LEFT_AGG_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw periodic -- bash -c '{ ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label BUGS ${_all_proj_flags}; echo; ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label PRIORITIES ${_all_proj_flags}; echo; ${_vis_render_script} input none none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_input_width} --label REQUIREMENTS ${_all_proj_flags}; }'"
# Right aggregate: pm + coder + writer + tester + cm (mirrors Visibility window right region).
OP_VIS_RIGHT_AGG_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw periodic -- bash -c '{ ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label PM ${_all_proj_flags}; echo; ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label CODER ${_all_proj_flags}; echo; ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label WRITER ${_all_proj_flags}; echo; ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label TESTER ${_all_proj_flags}; echo; ${_vis_render_script} queue none ${DASHBOARD_ROWS_PER_COLUMN} ${_vis_queue_width} --label CM ${_all_proj_flags}; }'"

# Git window — two vertical panes, each under cadence-loop.sh at a 10s
# active-window interval (visibility-aware — see lib/cadence.sh).
# Left pane: git-status.sh (branch/working-tree/remotes), redrawn every tick
# (--redraw periodic).
# Right pane: git-recent-tags.sh (recent tags >=10, newest first), redrawn on
# a change (--redraw change).
# Both scripts are multi-project-aware and resolve each project's dev_tree_path from
# per-project config (project.cfg); neither depends on the global PGAI_DEV_TREE_PATH.
GIT_STATUS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval 10 --redraw periodic -- ${Q_SCRIPT_DIR}/git-status.sh --kanban-root ${Q_KANBAN_ROOT}"
GIT_RECENT_TAGS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval 10 --redraw change -- ${Q_SCRIPT_DIR}/git-recent-tags.sh --kanban-root ${Q_KANBAN_ROOT}"

# Metadata window — single pane running metadata.sh under
# cadence-loop.sh at a 10s active-window interval, redrawn on a change and
# on the slow tick (--redraw change+slow; visibility-aware — see
# lib/cadence.sh). Shows kanban-wide state (version, PM mode, HALT)
# and per-project rows (workflow type, active RC, last released, max_minor,
# max_major).
METADATA_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval 10 --redraw change+slow -- ${Q_SCRIPT_DIR}/metadata.sh --kanban-root ${Q_KANBAN_ROOT}"

# Metrics window — left pane running metrics.sh under
# cadence-loop.sh (visibility-aware — see lib/cadence.sh).
# Shows today's per-project metrics (RCs shipped and touched, wall time, tokens with cache
# hit %, task count) and current-RC progress (tasks done, elapsed, tokens so
# far).  Computes today (the UTC day) from the tasks' tokens.json and reads
# metrics/rc/<v>.json.
# Uses the same refresh interval as other dashboard panes, redrawn on a
# change and on the slow tick (--redraw change+slow).
METRICS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/metrics.sh --kanban-root ${Q_KANBAN_ROOT}"

# Human-review window — left pane listing pending HUMAN-APPROVE gate tasks.
HUMAN_REVIEW_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/human-review.sh --kanban-root ${Q_KANBAN_ROOT}"

# Human-review window — right pane: read-only OVERWATCH auto-resolutions
# ledger listing (RC, attempt N/M, decision, outcome, evidence links).
# Beside Approvals; informs only, never approves or mutates state. Its
# entries print in file order, oldest first, so it paints its last rows
# (--tail).
AUTO_RESOLUTIONS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow --tail -- ${Q_SCRIPT_DIR}/auto-resolutions.sh --kanban-root ${Q_KANBAN_ROOT}"

# Metrics window — right pane running show-metrics.sh under cadence-loop.sh.
# Shows historical RC metrics from history.csv (last 10 RCs): rc, wall time,
# input/output/cache tokens, cache hit rate, task count.
# Uses the same refresh interval as other dashboard panes, redrawn on a
# change and on the slow tick (--redraw change+slow).
SHOW_METRICS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-metrics.sh --kanban-root ${Q_KANBAN_ROOT}"

# Debug-logs and training-logs windows — the helper scripts resolve log paths
# internally via pp_project_root.  We only need to pass
# KANBAN_ROOT (via --kanban-root) and the relevant env-var gates at invocation.
#
# PGAI_VERBOSE_MODE and PGAI_REASONING_TRACE are passed through the environment
# at session-creation time so pane commands respect the operator's current
# settings. training-logs.sh reads PGAI_REASONING_TRACE as a global override,
# deprecated in favour of each project's project.cfg [training] reasoning_trace;
# debug-logs.sh gates on each project's project.cfg [debug] verbose_mode.
_VERBOSE_MODE="${PGAI_VERBOSE_MODE:-}"
_REASONING_TRACE="${PGAI_REASONING_TRACE:-}"

# ---------------------------------------------------------------------------
# Create the session (detached) with Window 0 — dashboard
# Split sequence (full-height right pane for per-project status):
#   Step 1: session created  — pane 0 fills full window
#   Step 2: split pane 0 -h -l $QUEUES_PCT% — pane 0=left ~75%, right ~25% (QUEUES, full height)
#   Step 3: split pane 0 -v -l 40%  — left-top ~60%, left-bottom 40% (becomes PROGRESS)
#   Step 4: split pane 0 -v -l 82%  — pane 0=HEADER (~11% of left), middle-left below it (becomes LOGS)
#   Step 5: resize every pane to absolute sizes, then send commands to all panes
#
# Cron/schedule content (the former CRON FIRINGS pane) now lives in its own
# "schedule" window instead of a pane here — the PROGRESS pane takes the
# full width of the bottom-left row.
#
# Target proportions at 120-char terminal:
#   pane 3 (QUEUES/per-project): ~30 chars wide, full height
#   Left column (~89 chars):
#     pane 0 (HEADER):    full left-column width, ~11% height (roster-floored)
#     pane 1 (LOGS):      full left-column width, middle row, ~40% height
#     pane 2 (PROGRESS):  full left-column width, bottom row, remaining height
#
# Final pane indices after all splits (tmux numbers them top-to-bottom,
# left-to-right):
#   0 = HEADER (top-left, ~11% height)
#   1 = LOGS (middle-left, ~40% height)
#   2 = PROGRESS (bottom-left, full width of left column)
#   3 = QUEUES / per-project status (right column, ~25% width, full height)
#
# Drill-N windows: left as-is with the original 5-pane layout (HEADER-top /
# LOGS-middle / QUEUES, PROGRESS and CRON side by side along the bottom).
# Drill windows scope to ONE project, so the multi-project overflow problem that
# motivated this change does not apply there. Drill-N geometry consistency with
# window 0 is nice-to-have and deferred to a future ticket if desired.
# ---------------------------------------------------------------------------
tmux new-session -d -s "$SESSION_NAME" -n "main" -x "220" -y "50"

# The session belongs to this install: stamp it with this install's root
# (the option create, attach, detach and kill compare against, see
# lib/session_name.sh), and set the install values in its environment, with
# each live name set to this run's own value or removed, so every pane, hook
# and run-shell the session starts from here on carries this install's paths
# and none of the server's. The session's first pane was started by
# new-session with the server's environment; respawning it, before anything
# is typed into it, restarts its shell with the session's, and with the pane
# environment every dashboard pane is started with (PGAI_DASHBOARD_PANE_ENV).
tmux set-option -t "$SESSION_NAME" "$DASHBOARD_ROOT_STAMP_OPTION" "$(dashboard_root_stamp_value "$KANBAN_ROOT")"
tmux set-option -t "$SESSION_NAME" @pgai_dashboard_scripts "$SCRIPT_DIR"
dashboard_set_session_install_env "$SESSION_NAME" "$KANBAN_ROOT" "$PGAI_AGENT_KANBAN_TEMP_DIR"
tmux respawn-pane "${PGAI_DASHBOARD_PANE_ENV[@]}" -k -t "${SESSION_NAME}:main.0"

# ---------------------------------------------------------------------------
# Pane signal-safety: readiness directory + armed-pane tracking
#
# Every pane command below is dispatched through dashboard_send_armed_keys
# (never a bare `tmux send-keys` for a pane's FIRST command) so the trap
# installation in lib/pane_readiness.sh's dashboard_pane_wrap_cmd is that
# pane's literal first executed statement, ahead of env_bootstrap.sh
# sourcing (which happens later, inside the invoked scripts) and ahead of
# the cadence-loop.sh or shell command itself. See lib/pane_readiness.sh for
# the full design and the empirical proof of the bug it closes.
# ---------------------------------------------------------------------------
PANE_ARMED_DIR="$(dashboard_pane_armed_dir "$KANBAN_ROOT" "$SESSION_NAME")"
# Fresh state for this invocation: a marker left by an earlier run under
# this same session name must never make the all-armed handshake below
# pass falsely for a pane this run has not actually armed yet.
find "$PANE_ARMED_DIR" -mindepth 1 -delete 2>/dev/null || true

# The exact set of pane labels this run has dispatched a wrapped command
# to; the all-armed handshake at the end of pane creation polls precisely
# this set. Populated exclusively by dashboard_send_armed_keys.
PANE_ARMED_LABELS=()

# dashboard_send_armed_keys <pane-target-without-session> <inner-command> [--defer-marker]
# Wraps <inner-command> via dashboard_pane_wrap_cmd (whose line already ends
# with the typed-line source tag dashboard_typed_line appends) and sends it to
# "${SESSION_NAME}:<pane-target>" as that pane's first command, recording
# <pane-target> in PANE_ARMED_LABELS. This is the ONLY call site in this
# file that types a pane's FIRST command — every window below routes its
# initial per-pane command through this function so no pane can skip the
# trap. A pane's SUBSEQUENT send-keys calls (e.g. the operator shell pane's
# bashrc/shell-env re-source lines in lib/operator_shell.sh, typed into
# the shell after its first command already installed the trap) use
# plain `tmux send-keys` directly, each line composed through
# dashboard_typed_line so it carries the same source tag —
# the ignored disposition this function's wrap installs survives fork(2)
# and exec(2) (POSIX), so it is already in effect for anything that shell
# goes on to run and does not need reinstalling.
#
# --defer-marker: for the two panes whose first command ends in a bare
# `exec env -u HISTFILE bash` / `... bash -l` (see lib/pane_readiness.sh's
# dashboard_pane_wrap_cmd_no_marker header for why that exec drops the
# ignore trap this function would otherwise install). Wraps via
# dashboard_pane_wrap_cmd_no_marker instead — trap only, no armed-report
# touch — and still records <pane-target> in PANE_ARMED_LABELS, so
# create.sh's own handshake correctly BLOCKS on this pane until its
# caller's own re-arm send-keys (typed into the actually-resident shell)
# touches the marker itself. Never used directly by the caller to decide
# armed-ness; only the marker file is that proof.
dashboard_send_armed_keys() {
    local pane_target="$1" inner_cmd="$2" mode="${3:-}"
    local wrapped
    if [[ "$mode" == "--defer-marker" ]]; then
        wrapped="$(dashboard_pane_wrap_cmd_no_marker "$inner_cmd")"
    else
        wrapped="$(dashboard_pane_wrap_cmd "$PANE_ARMED_DIR" "$pane_target" "$inner_cmd")"
    fi
    tmux send-keys -t "${SESSION_NAME}:${pane_target}" "$wrapped" Enter
    PANE_ARMED_LABELS+=("$pane_target")
}

# dashboard_dispatch_board_panes <window> [<column_set>]
# Sends the board's first commands to a window dashboard_build_board_window
# (lib/board_window.sh) has just laid out with the same <column_set>, and
# the legend command to the legend pane the builder recorded in
# DASHBOARD_BOARD_LEGEND_PANE:
#   split  (default) the eight column commands to panes 0-7 — BUGS,
#          PRIORITIES, REQUIREMENTS, PM, CODER, WRITER, TESTER, CM
#   merged the four column commands to panes 0-3 — BUGS, PRIORITIES,
#          REQUIREMENTS, AGENTS
# The operator and visibility windows both call this, so a board of either
# column set always runs the same commands. A shell row or workbench, when
# the window has one, is left for the caller to start.
dashboard_dispatch_board_panes() {
    local board_win="$1" column_set="${2:-split}"
    if [[ "$column_set" == "merged" ]]; then
        dashboard_send_armed_keys "${board_win}.0" "${OP_BUGS_CMD}"
        dashboard_send_armed_keys "${board_win}.1" "${OP_PRIORITY_CMD}"
        dashboard_send_armed_keys "${board_win}.2" "${OP_REQUIREMENTS_CMD}"
        dashboard_send_armed_keys "${board_win}.3" "${OP_AGENTS_CMD}"
    else
        dashboard_send_armed_keys "${board_win}.0" "${VIS_BUGS_CMD}"
        dashboard_send_armed_keys "${board_win}.1" "${VIS_PRIORITY_CMD}"
        dashboard_send_armed_keys "${board_win}.2" "${VIS_REQUIREMENTS_CMD}"
        dashboard_send_armed_keys "${board_win}.3" "${VIS_PM_CMD}"
        dashboard_send_armed_keys "${board_win}.4" "${VIS_CODER_CMD}"
        dashboard_send_armed_keys "${board_win}.5" "${VIS_WRITER_CMD}"
        dashboard_send_armed_keys "${board_win}.6" "${VIS_TESTER_CMD}"
        dashboard_send_armed_keys "${board_win}.7" "${VIS_CM_CMD}"
    fi
    dashboard_send_armed_keys "${board_win}.${DASHBOARD_BOARD_LEGEND_PANE}" "${VIS_LEGEND_CMD}"
}

# ---------------------------------------------------------------------------
# DASHBOARD_ONE_SHOT_STATIC_PANES — the pane-refresh census exemption list.
#
# Every pane's first command sent through dashboard_send_armed_keys above
# must, once running, keep refreshing on its own — either wrapped in
# cadence-loop.sh (the shared visibility-aware refresh cadence every
# renderer column below uses, and --stream for the log panes that follow
# their logs) or named here by its EXACT pane-target
# string (the same literal text passed as dashboard_send_armed_keys's
# first argument, unresolved variable references included, e.g.
# "terminal.1"). A pane in neither category is a bare
# renderer invocation: create.sh types its command once, the render
# prints and returns, and the pane's shell falls through to an
# interactive prompt underneath — a shell prompt and the echoed command
# sitting in a dashboard pane. That shape shipped once, undetected,
# because the schedule window's five per-agent columns carried the
# trap/armed-marker preamble (so the readiness handshake never noticed)
# but not the refresh wrap. team/scripts/dashboard/lint_pane_refresh_cadence.py
# is the check that now catches it: it fails on any pane meeting neither
# rule, and this list is the one place that grants the "meets rule 2"
# exemption.
#
# Panes named below are genuinely one-shot by design: the operator
# window's shell and workbench panes and the terminal shell pane are
# interactive login shells meant to sit at a prompt. (The log panes, which
# stream forever, run under cadence-loop.sh --stream like every other
# rendering pane.) The two operator window shells' first commands are sent
# from dashboard_init_operator_shell (lib/operator_shell.sh), which the
# lint does not read; their entries, the pane targets create.sh passes to
# that function, record each pane as an interactive shell by design.
#
# This is plain DATA, read by lint_pane_refresh_cadence.py as text between
# the two markers below — never executed, so a pane-target expression
# referencing a variable this script assigns further down (${OP_SHELL_PANE},
# ${_DRILL_WIN}, ...) can be named here in its literal, unexpanded form
# without tripping `set -u` at a point in the script before that variable
# is ever assigned. One pane-target string per line; leading/trailing
# whitespace on each line is not significant.
# CENSUS-EXEMPT-PANES:BEGIN
#   operator.${OP_SHELL_PANE}
#   operator.${OP_WORKBENCH_PANE}
#   terminal.1
# CENSUS-EXEMPT-PANES:END

# ---------------------------------------------------------------------------
# Session options — scoped so no other tmux session on the server changes
#
# dashboard_apply_session_options <session> <refresh_interval>
#
# Every option below is a SESSION option set on <session> alone (never -g,
# which would hand every session on the server the dashboard's three-line
# status bar), except terminal-overrides, which tmux keeps per server and
# which is therefore appended only when the server does not already carry
# the entry -- re-creating the dashboard never stacks duplicates.
# default-terminal is a server option too, so it is not set at all: each
# pane is started with TERM=tmux-256color instead (PGAI_DASHBOARD_PANE_ENV,
# lib/dashboard_constants.sh), leaving other sessions' terminal type. The
# window-status-style the status formats reference is a window option tmux
# cannot scope to a session; dashboard_apply_window_status_style sets it on
# each of this session's windows once they exist. @pgai_dashboard marks the
# session as a dashboard: the prefix+p binding and kill.sh key on it.
#
# Truecolor (24-bit) support — required for project tag color rendering.
# column-render.sh and legend-render.sh emit ANSI 24-bit truecolor
# sequences (\033[38;2;R;G;Bm) to render each project's configured
# display_color from projects.cfg. Without TERM=tmux-256color in every
# pane (which carries the Tc flag) and the Tc/RGB terminal-overrides for the
# outer xterm-256color client, tmux strips those sequences and every
# project tag square ■ renders in the default terminal color. Basic
# 8-color ANSI (status colors: green/amber/red) is unaffected.
#
# Status bar — three-line layout:
# Line 0 (top):    session name on left + FRAMEWORK windows only (main through
#                  human-review, index 0-13: names NOT starting with drill-).
#                  Drills excluded so the framework window list never truncates.
# Line 1 (middle): DRILL windows only (index 14+, names starting with drill-).
#                  Each drill tab uses its project's dashboard_color via the
#                  per-window tab-color option set at creation time (see below).
#                  Renders blank (no error) when no drill windows exist.
# Line 2 (bottom): project/version/workflow/RC/PM/HALT/time rendered by
#                  status-bottom.sh into the session's
#                  @pgai_status_bottom option by status-bottom-loop.sh.
#
# Line 0's #{W:...} iterates all windows; the inner
# #{?#{m:drill-*,#{window_name}},,OUTPUT} conditional emits output only for
# windows whose name does NOT start with drill-. Active window is
# highlighted bold/white; inactive windows use their window-status-style
# (fg=colour250 grey) — drill-N windows are excluded here so their
# per-window window-status-style does not appear on this line.
# Line 1's conditional is the inverse: drill windows only, each inactive
# tab in its project's dashboard_color (set-window-option
# window-status-style, done for each drill-N window below). With no drill
# window the line renders blank — no error.
# Line 2 is the session's @pgai_status_bottom option, which tmux expands
# with no fork. One background loop (status-bottom-loop.sh), started below
# with the session and exiting when the session ends, renders
# status-bottom.sh into that option. A #() job here would be re-run by tmux
# on almost every status redraw, once per attached client. The bar has two
# forms, chosen once per session by dashboard_status_bar_clock_by_tmux:
#   - tmux draws the clock: status-format[2] reads
#     #{T:@pgai_status_bottom}, the loop runs status-bottom.sh
#     --tmux-format (the clock as its strftime form, every other % and #
#     escaped) under --redraw change+slow, and tmux fills in the date and
#     time -- the tmux server's local time -- on every status redraw. The
#     loop renders only when the bar's inputs change, a slow tick or full
#     repaint is due, or the activation signal arrives.
#   - otherwise (a tmux without the T: format modifier, or
#     [dashboard] redraw_on_change = false): status-format[2] reads
#     #{@pgai_status_bottom} and the loop renders status-bottom.sh every
#     REFRESH_INTERVAL seconds while a client is attached.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# dashboard_status_bar_clock_by_tmux <session>
#
# True when tmux draws the status bar's clock for <session>: the
# redraw_on_change off-switch is not set (dashboard_cadence_redraw_on_change,
# lib/cadence_redraw.sh) and the session's tmux expands the T: format
# modifier. T: support is probed, not read from the version: #{T:@pgai_dashboard}
# reads back the marker dashboard_apply_session_options sets ("1"), while a
# tmux without the modifier expands it to nothing. Call it after
# @pgai_dashboard is set.
# ---------------------------------------------------------------------------
dashboard_status_bar_clock_by_tmux() {
  local session="$1" probe
  dashboard_cadence_redraw_on_change || return 1
  probe="$(tmux display-message -p -t "$session" '#{T:@pgai_dashboard}' 2>/dev/null)" || return 1
  [[ "$probe" == "1" ]]
}

# DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX: 1 when dashboard_apply_session_options
# chose the tmux-drawn clock for status-format[2], else 0. The status loop
# below starts in the matching mode.
DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX=0

dashboard_apply_session_options() {
  local session="$1" interval="$2" override existing bottom='#{@pgai_status_bottom}'
  tmux set-option -t "$session" @pgai_dashboard 1
  existing="$(tmux show-options -sv terminal-overrides 2>/dev/null || true)"
  for override in "xterm-256color:Tc" "xterm-256color:RGB"; do
    grep -qF -- "$override" <<< "$existing" || tmux set-option -sa terminal-overrides ",${override}"
  done

  tmux set-option -t "$session" status 3
  tmux set-option -t "$session" status-style "bg=#2a2a2a,fg=white"
  tmux set-option -t "$session" status-interval "${interval}"
  tmux set-option -t "$session" "status-format[0]" \
    "#[bg=#2a2a2a,fg=cyan,bold][#S]#[default,bg=#2a2a2a] #{W:#{?#{m:drill-*,#{window_name}},,#{?window_active,${DASHBOARD_TMUX_ACTIVE_WINDOW_STYLE},#[window-status-style]}#{window_index}:#{window_name}#{?window_active,*,} }}"
  tmux set-option -t "$session" "status-format[1]" \
    "#[bg=#2a2a2a,fg=colour250]#{W:#{?#{m:drill-*,#{window_name}},#{?window_active,${DASHBOARD_TMUX_ACTIVE_WINDOW_STYLE},#[window-status-style]}#{window_index}:#{window_name}#{?window_active,*,} ,}}"
  DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX=0
  if dashboard_status_bar_clock_by_tmux "$session"; then
    DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX=1
    bottom='#{T:@pgai_status_bottom}'
  fi
  tmux set-option -t "$session" "status-format[2]" \
    "#[bg=#1a1a1a,fg=colour250]${bottom}#[default]"
}

# ---------------------------------------------------------------------------
# dashboard_apply_window_status_style <session>
#
# Give each of <session>'s windows that has no window-status-style of its
# own (a drill window carries its project's color) the dashboard's grey
# inactive-tab style, window by window -- the per-session stand-in for a
# global window option, which would restyle every session's tabs.
# ---------------------------------------------------------------------------
dashboard_apply_window_status_style() {
  local session="$1" window_id
  while IFS= read -r window_id; do
    [[ -n "$window_id" ]] || continue
    [[ -n "$(tmux show-options -wqv -t "$window_id" window-status-style 2>/dev/null)" ]] && continue
    tmux set-option -w -t "$window_id" window-status-style "fg=colour250"
  done < <(tmux list-windows -t "$session" -F '#{window_id}' 2>/dev/null || true)
}

# ---------------------------------------------------------------------------
# dashboard_start_status_loop <session> <refresh_interval> <kanban_root>
#
# Start <session>'s status-bottom-loop.sh in the background, in the mode
# dashboard_apply_session_options chose for status-format[2]
# (DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX): change+slow over
# status-bottom.sh --tmux-format for the tmux-drawn clock, else the
# periodic loop over the plain renderer.
# ---------------------------------------------------------------------------
dashboard_start_status_loop() {
  local session="$1" interval="$2" root="$3"
  if [[ "$DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX" == "1" ]]; then
    nohup "${SCRIPT_DIR}/status-bottom-loop.sh" --session "$session" \
      --interval "$interval" --option "@pgai_status_bottom" --redraw change+slow \
      -- "${SCRIPT_DIR}/status-bottom.sh" --tmux-format "$root" </dev/null >/dev/null 2>&1 &
  else
    nohup "${SCRIPT_DIR}/status-bottom-loop.sh" --session "$session" \
      --interval "$interval" --option "@pgai_status_bottom" \
      -- "${SCRIPT_DIR}/status-bottom.sh" "$root" </dev/null >/dev/null 2>&1 &
  fi
  disown
}

dashboard_apply_session_options "$SESSION_NAME" "$REFRESH_INTERVAL"
dashboard_start_status_loop "$SESSION_NAME" "$REFRESH_INTERVAL" "$KANBAN_ROOT"

# Step 2: split full window horizontally — right ~25% (full height, eventually QUEUES).
# This creates the full-height right-column pane.
# At this point: pane 0 = left ~75%, pane 1 = right ~25%.
# NOTE: after subsequent left-column vertical splits (steps 3-4), tmux renumbers panes
# in top-to-bottom, left-to-right order — the right-column pane ends up as pane 4, NOT pane 1.
# QUEUES_PCT is sourced from lib/dashboard_constants.sh (value 25).
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:main.0" -h -l "${QUEUES_PCT}%"

# Step 3: split the left area (pane 0) vertically — left-bottom 40% (becomes PROGRESS).
# After split: left-top (pane 0), left-bottom (pane 1), right (pane 2 after renumber).
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:main.0" -v -l 40%

# Step 4: split the top-left area (pane 0) vertically — HEADER at top (~11%), middle below.
# After split: pane 0=HEADER(top-left), pane 1=middle-left (LOGS), pane 2=bottom-left
# (PROGRESS), pane 3=RIGHT.
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:main.0" -v -l 82%

# After steps 2-4, tmux renumbers panes in top-to-bottom, left-to-right order,
# producing the final 4-pane layout directly (no further split needed now that
# CRON has its own "schedule" window):
#   pane 0=HEADER, pane 1=LOGS(middle,full-width), pane 2=PROGRESS(bottom-left,
#   full width of the left column), pane 3=QUEUES(right,full-height)

# ---------------------------------------------------------------------------
# Post-creation explicit resize for window 0 — absolute widths and heights.
# Mirrors the window-2 approach: use explicit post-creation resize rather than
# chained percentage splits.
#
# WHY NEEDED: chained "split-window -l N%" applies each percentage against the
# shrinking remainder of the prior split, not the original window size.  Under
# tmux 3.2a, integer rounding compounds at each step and produces scrambled
# proportions.
#
# SIZING APPROACH:
#   1. All 4 panes are already created above with rough percentage splits
#      (exact creation-time sizes do not matter).
#   2. Capture the true window width and height after all splits.
#   3. Force-resize every pane to an absolute character width/height:
#
#   WIDTH (25/75 SPLIT — constant 25%; single-sourced via lib/dashboard_constants.sh):
#     QUEUES_BUDGET = floor(MAIN_WIDTH * QUEUES_PCT / 100)  — right column budget
#     LEFT_W        = MAIN_WIDTH - QUEUES_BUDGET - 1        — left column (-1 divider)
#     PROGRESS now spans the full left-column width (no CRON sibling to share
#     the row with — CRON has its own "schedule" window): PROG_W = LEFT_W.
#
#   HEIGHT (three left-column rows: HEADER / LOGS / PROGRESS):
#     LEFT_CONTENT_H = MAIN_HEIGHT - 2   — 2 borders for 3 stacked rows
#     HEADER_H       = floor(MAIN_HEIGHT * 11 / 100)   — ~11% for header row
#     LOGS_H         = floor(LEFT_CONTENT_H * 40 / 100) — ~40% for LOGS row (middle)
#     MID_H          = LEFT_CONTENT_H - HEADER_H - LOGS_H — remainder for PROGRESS row (bottom)
#     QUEUES_H       = MAIN_HEIGHT - 1   — full height minus top border
#
#   Minimums enforced: LEFT_W >= 30, QUEUES_BUDGET >= 20,
#     HEADER_H >= max(5, SCHEDULE_ROSTER_COUNT + PGAI_SCHEDULE_HEADER_RESERVED_ROWS)
#       — roster-sized: never smaller than the current cron roster's row
#         count plus show-header.sh's own reserved-lines accounting
#         (lib/dashboard_constants.sh), so the HEADER tile's cron-firings
#         column shows the full roster without truncation on a
#         freshly-created pane,
#     MID_H >= 5, LOGS_H >= 5, QUEUES_H >= 15, PROG_W >= 15.
#
#   All 4 panes receive an explicit -x and -y resize — no pane absorbs a
#   tmux remainder implicitly.
# ---------------------------------------------------------------------------
MAIN_WIDTH=$(tmux display-message -t "${SESSION_NAME}:main" -p '#{window_width}')
MAIN_HEIGHT=$(tmux display-message -t "${SESSION_NAME}:main" -p '#{window_height}')

# Guard: fall back to safe minima if tmux query returns empty or zero
MAIN_WIDTH=${MAIN_WIDTH:-120}
MAIN_HEIGHT=${MAIN_HEIGHT:-24}
[[ "$MAIN_WIDTH"  -lt 50 ]] && MAIN_WIDTH=50
[[ "$MAIN_HEIGHT" -lt 17 ]] && MAIN_HEIGHT=17   # 17 = 5+5+5 rows + 2 borders + 0 legend

# Compute column widths with 25/75 split and explicit border accounting.
# QUEUES_PCT sourced from lib/dashboard_constants.sh (value 25).
#
# Right column (QUEUES, pane 3):
#   QUEUES_BUDGET = floor(MAIN_WIDTH * QUEUES_PCT / 100)
#
# Left column (panes 0/1/2):
#   LEFT_W = MAIN_WIDTH - QUEUES_BUDGET - 1  (subtract 1 for left/right divider)
#
# PROGRESS (pane 2) now spans the full left-column width — CRON moved to its
# own "schedule" window, so there is no sibling to share the bottom row with.
QUEUES_BUDGET=$(( MAIN_WIDTH * QUEUES_PCT / 100 ))
[[ "$QUEUES_BUDGET" -lt 20 ]] && QUEUES_BUDGET=20
LEFT_W=$(( MAIN_WIDTH - QUEUES_BUDGET - 1 ))
[[ "$LEFT_W" -lt 30 ]] && LEFT_W=30

PROG_W="$LEFT_W"
[[ "$PROG_W" -lt 15 ]] && PROG_W=15

# Compute row heights for the left column.
# Row order: HEADER (top) / LOGS (middle) / PROGRESS (bottom).
#
# Three stacked rows (HEADER / LOGS / PROGRESS) share the full window height with
# 2 inter-row borders:
#   LEFT_CONTENT_H = MAIN_HEIGHT - 2
#   HEADER_H       = floor(MAIN_HEIGHT * 11 / 100)   (~11% — small header row, top)
#   LOGS_H         = floor(LEFT_CONTENT_H * 40 / 100) (~40% — LOGS row, middle)
#   MID_H          = LEFT_CONTENT_H - HEADER_H - LOGS_H  (remainder — PROGRESS row, bottom)
#
# QUEUES (pane 3, right column) is full height; it uses MAIN_HEIGHT - 1 (top border).
LEFT_CONTENT_H=$(( MAIN_HEIGHT - 2 ))
[[ "$LEFT_CONTENT_H" -lt 15 ]] && LEFT_CONTENT_H=15

HEADER_H=$(( MAIN_HEIGHT * 11 / 100 ))
[[ "$HEADER_H" -lt 5 ]] && HEADER_H=5
# Roster floor: the HEADER tile's cron-firings column reserves
# PGAI_SCHEDULE_HEADER_RESERVED_ROWS lines (project/version, blank, title —
# lib/dashboard_constants.sh) above its per-agent rows, so the pane needs at
# least that many plus one row per current roster agent (SCHEDULE_ROSTER_COUNT,
# resolved once above from the live crontab) to show every agent without
# show-header.sh's own "+N more" truncation marker firing on creation.
# HEADER_MIN_H itself is resolved once, above, alongside SCHEDULE_ROSTER_COUNT
# (single source of truth — this block only clamps up to it).
[[ "$HEADER_H" -lt "$HEADER_MIN_H" ]] && HEADER_H="$HEADER_MIN_H"

LOGS_H=$(( LEFT_CONTENT_H * 40 / 100 ))
[[ "$LOGS_H" -lt 5 ]] && LOGS_H=5

MID_H=$(( LEFT_CONTENT_H - HEADER_H - LOGS_H ))
[[ "$MID_H" -lt 5 ]] && MID_H=5

QUEUES_H=$(( MAIN_HEIGHT - 1 ))
[[ "$QUEUES_H" -lt 15 ]] && QUEUES_H=15

# Resize all 4 window-0 panes to their absolute target dimensions.
# Pane index → role mapping (tmux renumbers in top-to-bottom, left-to-right
# order after all splits; verified by tmux list-panes inspection):
#   pane 0 = HEADER        — left column, top row
#   pane 1 = LOGS          — left column, middle row (full-width)
#   pane 2 = PROGRESS      — left column, bottom row (full width of left column)
#   pane 3 = QUEUES        — right column, full height  ← physically rightmost (largest pane_left)
tmux resize-pane -t "${SESSION_NAME}:main.0" -x "${LEFT_W}"        -y "${HEADER_H}"
tmux resize-pane -t "${SESSION_NAME}:main.1" -x "${LEFT_W}"        -y "${LOGS_H}"
tmux resize-pane -t "${SESSION_NAME}:main.2" -x "${PROG_W}"        -y "${MID_H}"
tmux resize-pane -t "${SESSION_NAME}:main.3" -x "${QUEUES_BUDGET}" -y "${QUEUES_H}"

# Step 6: send commands to all panes
# Pane mapping (physical positions verified by tmux list-panes pane_left inspection):
#   0=HEADER(top-left), 1=LOGS(middle-left,full-width), 2=PROGRESS(bottom-left,
#   full width of the left column), 3=QUEUES(right,full-height — physically rightmost ~35%)
dashboard_send_armed_keys "main.0" "${HEADER_CMD}"
dashboard_send_armed_keys "main.1" "${LOGS_PANE_CMD}"
dashboard_send_armed_keys "main.2" "${PROGRESS_CMD}"
dashboard_send_armed_keys "main.3" "${QUEUES_CMD}"

# ---------------------------------------------------------------------------
# Window: Operator — the board plus a command line and a workbench
#
# Rationale: inside a container attach there is no "just open another terminal"
# — this window is the container operator's whole workspace: watch the board
# and run commands, one screen.
#
# Layout (a board and the visibility window's legend, with an interactive
# shell row inserted between them and, on a wide enough window, a tall
# interactive workbench column on the far right spanning the board and the
# shell row). The board is OPERATOR_BOARD_AGENTS's column set ([dashboard]
# operator_board_agents). merged (the default) — the three input columns and
# one AGENTS column:
#   ┌────────────────────────────────────────────────────┬─────────────────┐
#   │ LEFT ~75% (Inputs)                 │ RIGHT ~25%    │ WORKBENCH       │
#   │ bugs(0) prio(1) req(2)             │ agents(3)     │ (pane 5)        │
#   │                                    │               │ interactive     │
#   ├────────────────────────────────────┴───────────────┤ bash login      │
#   │ CMDLINE (pane 4) — interactive bash login shell,   │ shell, title    │
#   │ PGAI_OPERATOR_SHELL_PCT of window height (floor),  │ "workbench"     │
#   │ at least PGAI_OPERATOR_SHELL_MIN_ROWS rows         │                 │
#   ├────────────────────────────────────────────────────┴─────────────────┤
#   │ LEGEND (pane 6) — PROJECT: ■ name ... | STATUS: open  running ...    │
#   └──────────────────────────────────────────────────────────────────────┘
# split — the visibility window's eight columns, then the same rows:
#   ┌────────────────────────────────────────────────────┬─────────────────┐
#   │ LEFT ~40% (Inputs)    │ RIGHT ~60% (Agent Queues)  │ WORKBENCH       │
#   │ bugs(0) prio(1) req(2)│ pm(3) coder(4) writ(5)     │ (pane 9)        │
#   │                       │ test(6) cm(7)              │                 │
#   ├───────────────────────┴────────────────────────────┤                 │
#   │ CMDLINE (pane 8)                                   │                 │
#   ├────────────────────────────────────────────────────┴─────────────────┤
#   │ LEGEND (pane 10)                                                     │
#   └──────────────────────────────────────────────────────────────────────┘
#
# The workbench is OPERATOR_WORKBENCH_PCT of the window width ([dashboard]
# operator_workbench_pct). With it 0, the window narrower than
# OPERATOR_WORKBENCH_MIN_COLS ([dashboard] operator_workbench_min_cols), or
# a board column left fewer than 15 columns beside it, no workbench is
# built: the board and shell row take the full width and the legend takes
# the workbench's pane index (5 merged, 9 split). The window's reflow hook
# (installed with the other hooks at the end of this script) re-applies the
# builder's column widths whenever the window changes size and, when a
# workbench was built, repeats that test.
#
# The splits, column widths and row heights all come from
# dashboard_build_board_window (lib/board_window.sh) — the same builder the
# Visibility window below uses. Under split, panes 0-7 and the legend have
# exactly the visibility window's widths when there is no workbench, and the
# same proportions of the narrower board region when there is.
# dashboard_dispatch_board_panes sends the column commands of the same column
# set and the legend command both windows share.
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "operator"
dashboard_build_board_window "${SESSION_NAME}" "operator" \
    "${PGAI_OPERATOR_SHELL_PCT}" "${PGAI_OPERATOR_SHELL_MIN_ROWS}" \
    "${OPERATOR_WORKBENCH_PCT}" "${OPERATOR_WORKBENCH_MIN_COLS}" \
    "${OPERATOR_BOARD_AGENTS}"

# Track the shell and workbench pane indices (recorded by the builder) in
# variables rather than hardcoding pane numbers at every use site below; they
# follow the column set (4 / 5 merged, 8 / 9 split). OP_WORKBENCH_PANE is
# empty when the builder built no workbench.
OP_SHELL_PANE="${DASHBOARD_BOARD_SHELL_PANE}"
OP_WORKBENCH_PANE="${DASHBOARD_BOARD_WORKBENCH_PANE}"

dashboard_dispatch_board_panes "operator" "${OPERATOR_BOARD_AGENTS}"

# Shell row (between the board and the legend) and workbench column: each
# an interactive bash login shell, cwd = KANBAN_ROOT, started by the one
# start-up sequence every operator shell pane uses (lib/operator_shell.sh):
# the armed first command, the trap re-arm with the armed-marker touch, the
# guarded ~/.bashrc source, the shell-env re-source, the screen clear that
# leaves only the prompt, and the title.
dashboard_init_operator_shell "operator.${OP_SHELL_PANE}" "operator"
if [[ -n "${OP_WORKBENCH_PANE}" ]]; then
    dashboard_init_operator_shell "operator.${OP_WORKBENCH_PANE}" "workbench"
fi

# Make the shell pane the window's active pane: entering the operator
# window should land the operator on the command line, not on a
# read-only column pane or the workbench. The last split performed above
# (building the column ladder) leaves an unrelated column pane as this
# window's remembered "active" pane, and the `select-pane -T` inside
# dashboard_init_operator_shell above sets only the pane's border title --
# it does not change which pane is active. An explicit selection, via the tracked OP_SHELL_PANE
# variable rather than a hardcoded literal, is required so this keeps
# tracking the shell pane even if the column ladder changes later.
tmux select-pane -t "${SESSION_NAME}:operator.${OP_SHELL_PANE}"

# ---------------------------------------------------------------------------
# Window: Visibility — unified 3+5 pane layout + legend (Dashboard 2.1)
#
# Three discovery-pipeline columns on the LEFT (~40% width) and five
# agent-queue columns on the RIGHT (~60% width), arranged side-by-side
# (horizontal split), with a one-line persistent legend at the bottom.
# Designed for 120-char-wide terminals; a board narrower than 127 columns
# shares its width evenly between the eight columns (lib/board_window.sh,
# SIZING), and the window's reflow hook re-applies the widths whenever the
# window changes size.
#
# Final layout (pane indices):
#   ┌──────────────────────────────┬──────────────────────────────────────────┐
#   │ LEFT ~40% (Inputs)           │ RIGHT ~60% (Agent Queues)                │
#   │ bugs (0) │ prio (1) │req (2) │ pm (3) │coder(4)│writ(5)│test(6)│cm (7) │
#   ├──────────────────────────────┴──────────────────────────────────────────┤
#   │ LEGEND (pane 8) — PROJECT: ■ name ... | STATUS: open  running ...      │
#   └──────────────────────────────────────────────────────────────────────────┘
#
# The split ladder and the absolute-width resize pass (every column sized
# against the full window width, not a shrinking chained-percentage
# remainder) live in dashboard_build_board_window (lib/board_window.sh),
# shared with the Operator window above; shell_pct 0 builds the board and
# legend only. This window always gets the builder's and the dispatcher's
# default column set, split (3 + 5): [dashboard] operator_board_agents
# shapes the Operator window alone.
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "visibility"
dashboard_build_board_window "${SESSION_NAME}" "visibility" 0
dashboard_dispatch_board_panes "visibility"

# ---------------------------------------------------------------------------
# Window: Attention — blocked tasks panel (attention.sh)
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "attention"
dashboard_send_armed_keys "attention" "${ATTENTION_CMD}"

# ---------------------------------------------------------------------------
# Window: schedule — cron/schedule content, split out of window 0's former
# CRON FIRINGS pane into its own named window (v2 census). Two full-width
# bands stacked top to bottom.
#
# Top band (list): status-band.sh — one row per roster agent (LAST FIRED /
#   LAST RESULT / NEXT) under its column header. Exactly SCHED_LIST_H rows
#   (lib/schedule_layout.sh: header + one row per roster agent + one row
#   of headroom), derived from SCHEDULE_ROSTER_COUNT above, never a fixed
#   count. tmux resizes panes proportionally when a client attaches with a
#   different terminal size or the window is resized, which would squeeze
#   the list below its rows; the hooks installed at the end of this script
#   (dashboard_install_schedule_layout_hook) re-apply SCHED_LIST_H. This
#   window's own window-layout-changed hook runs after tmux has applied a
#   new size, so it covers the first view after a client attaches at
#   another size and a live terminal resize; the session hooks cover an
#   explicit resize-window and a window switch. Nothing is re-applied while
#   the window is zoomed.
# Bottom band (event, takes the remaining height): event-band.sh — the
#   merged, chronologic, signal-only wake-log stream across every agent
#   (the raw per-agent logs remain available via the "logs" window and the
#   standalone per-agent tail script for forensics — this is a second,
#   filtered view, not a replacement). When the window is too short for
#   both, this band shrinks first; the list keeps its rows.
#
# The next-agent-wake countdown (next-cron-firings.sh) is not in this
# window: the list's NEXT column carries the same information, one agent
# per row. Window 0's HEADER tile and the drill windows keep their own.
#
# Each band is routed through cadence-loop.sh, same as every other
# renderer pane in this file — the trap/armed-marker preamble
# dashboard_send_armed_keys installs stays exactly where it already lives
# (ahead of this command, in the wrap), and cadence-loop.sh's one-time
# per-pane jitter plus its `clear` before the first render are what a bare
# renderer invocation would otherwise be missing (see
# lint_pane_refresh_cadence.py). Both bands redraw on a change and on the
# slow tick (--redraw change+slow). The event band prints a whole day's
# signal lines oldest first, so it paints its last rows (--tail).
#
# Split sequence:
#   Step 1: window created → pane 0 (full)
#   Step 2: split pane 0 -v → pane 0=list (top), pane 1=event (bottom); the
#           resize below sets the list to SCHED_LIST_H and the event band
#           takes the rest.
# ---------------------------------------------------------------------------
SCHED_STATUS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/status-band.sh --kanban-root ${Q_KANBAN_ROOT}"
SCHED_EVENT_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow --tail -- ${Q_SCRIPT_DIR}/event-band.sh --kanban-root ${Q_KANBAN_ROOT}"

tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "schedule"

# Step 2: list band on top, event band below.
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:schedule.0" -v
# Final: 0=list 1=event

SCHED_WIDTH=$(tmux display-message -t "${SESSION_NAME}:schedule" -p '#{window_width}')
SCHED_WIDTH=${SCHED_WIDTH:-120}
[[ "$SCHED_WIDTH"  -lt 60 ]] && SCHED_WIDTH=60    # status-band.sh's fixed-width columns need this much
tmux resize-pane -t "${SESSION_NAME}:schedule.0" -x "${SCHED_WIDTH}" -y "${SCHED_LIST_H}"

dashboard_send_armed_keys "schedule.0" "${SCHED_STATUS_CMD}"
dashboard_send_armed_keys "schedule.1" "${SCHED_EVENT_CMD}"

# ---------------------------------------------------------------------------
# Window: Git — two vertical panes
#
# Left pane:  git-status.sh, under cadence-loop.sh at a 10s
#   active-window interval, redrawn every tick (--redraw periodic;
#   visibility-aware: no render while hidden,
#   visibility re-checked every interval x PGAI_DASHBOARD_HIDDEN_MULTIPLIER,
#   immediate render on activation — see lib/cadence.sh)
#   Shows live git state of the dev tree:
#     - Current branch + sync-with-origin status
#     - Uncommitted changes summary
#     - In-flight rc/* branches
#     - Recent commits on <branch_prefix>main (top 5)
#
# Right pane: git-recent-tags.sh, same cadence-loop.sh 10s cadence,
#   redrawn on a change (--redraw change)
#   Shows Recent Tags listing (>=10 newest tags, newest first).
#
# Both panes are multi-project-aware and resolve each project's dev_tree_path
# from per-project config (project.cfg).  Neither depends on PGAI_DEV_TREE_PATH.
#
# Split sequence:
#   Step 1: window created  → pane 0 (full width)
#   Step 2: split pane 0 -h -l 35% → pane 0=left (~65%), pane 1=right (~35%)
#   The right pane is sized to show 10 tags comfortably; the left pane keeps
#   the wider view for the full git-status output.
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "git"
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:git.0" -h -l 35%
dashboard_send_armed_keys "git.0" "${GIT_STATUS_CMD}"
dashboard_send_armed_keys "git.1" "${GIT_RECENT_TAGS_CMD}"

# ---------------------------------------------------------------------------
# Window: Metadata — kanban-wide state + per-project pacing (single pane)
#
# Shows kanban version, PM_MODE, HALT, and per-project rows including
# workflow type, active RC, last released, max_minor, max_major.
# Runs under cadence-loop.sh at a 10s active-window interval, redrawn on a
# change and on the slow tick (--redraw change+slow; visibility-aware — see
# lib/cadence.sh).
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "metadata"
dashboard_send_armed_keys "metadata" "${METADATA_CMD}"

# ---------------------------------------------------------------------------
# Window: rc-metrics — two vertical panes (history and current-RC economics)
#
# Left pane:  metrics.sh, under cadence-loop.sh at the standard
#   $REFRESH_INTERVAL active-window interval, redrawn on a change and on the
#   slow tick (--redraw change+slow; visibility-aware — see lib/cadence.sh)
#   Shows today's per-project metrics (RCs shipped and touched, wall time, tokens with
#   cache hit %, task count) and current-RC block (tasks done, elapsed wall
#   time, tokens so far).  Computes today (the UTC day) from the tasks'
#   tokens.json and reads metrics/rc/<v>.json.
#
# Right pane: show-metrics.sh, same cadence-loop.sh interval and redraw class
#   Shows historical RC metrics from history.csv (last 10 RCs):
#   rc, wall time, input/output/cache tokens, cache hit rate, task count.
#
# Split sequence:
#   Step 1: window created → pane 0 (full width)
#   Step 2: split pane 0 -h -l 60% → pane 0=left ~40% (metrics.sh), pane 1=right ~60% (show-metrics.sh)
#   show-metrics.sh table pane gets ~60% so the cache-write column
#   does not get truncated by tmux.
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "rc-metrics"
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:rc-metrics.0" -h -l 60%
dashboard_send_armed_keys "rc-metrics.0" "${METRICS_CMD}"
dashboard_send_armed_keys "rc-metrics.1" "${SHOW_METRICS_CMD}"

# ---------------------------------------------------------------------------
# Window: agent-metrics — two vertical panes of average wall time, tokens,
# task count and totals per agent, per project (agent-metrics.sh).
#
# Left pane:  the live table over agent-metrics.sh's default span (the
#   newest 10 shipped RCs).
# Right pane: the full-history report over every shipped RC
#   (agent-metrics.sh --all).
#
# Both panes run under cadence-loop.sh at the standard $REFRESH_INTERVAL
# active-window interval, redrawn on a change and on the slow tick
# (--redraw change+slow; visibility-aware — see lib/cadence.sh), so a
# hidden window slows down like every other interval pane.
#
# Split sequence (same shape as the rc-metrics window above):
#   Step 1: window created → pane 0 (full width)
#   Step 2: split pane 0 -h -l 50% → pane 0=left ~50% (live table),
#           pane 1=right ~50% (full-history report)
# ---------------------------------------------------------------------------
AGENT_METRICS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/agent-metrics.sh --kanban-root ${Q_KANBAN_ROOT}"
AGENT_METRICS_ALL_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/agent-metrics.sh --all --kanban-root ${Q_KANBAN_ROOT}"
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "agent-metrics"
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:agent-metrics.0" -h -l 50%
dashboard_send_armed_keys "agent-metrics.0" "${AGENT_METRICS_CMD}"
dashboard_send_armed_keys "agent-metrics.1" "${AGENT_METRICS_ALL_CMD}"

# ---------------------------------------------------------------------------
# Window: Logs full-screen (named "logs")
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "logs"
dashboard_send_armed_keys "logs" "${LOGS_WIN_CMD}"

# ---------------------------------------------------------------------------
# Window: debug-logs — unified, merged, color-coded debug log stream
#
# Single pane showing all agents' central debug logs in one interleaved,
# color-coded stream (same color scheme as logs.sh).
# When at least one project has project.cfg [debug] verbose_mode = true: tails
# those projects' agents' debug logs merged via tail -F.
# When none has: shows a placeholder and re-checks every 30 seconds.
#
# Debug log files: $KANBAN_ROOT/projects/<project>/logs/debug/<agent>.log
# Missing log files are tolerated (tail -F waits for them to appear).
#
# Layout: single pane (full window).
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "debug-logs"

# Single pane: send the unified merged stream command.
# env passes PGAI_VERBOSE_MODE through; debug-logs.sh's own gate is project.cfg.
dashboard_send_armed_keys "debug-logs.0" \
  "${Q_SCRIPT_DIR}/cadence-loop.sh --stream --interval ${REFRESH_INTERVAL} -- env PGAI_VERBOSE_MODE=${_VERBOSE_MODE} ${Q_SCRIPT_DIR}/debug-logs.sh --kanban-root ${Q_KANBAN_ROOT}"

# ---------------------------------------------------------------------------
# Window: training-logs — unified, merged, color-coded training trace viewer
#
# Single pane showing all agents' newest training traces in one color-coded
# view (same color scheme as logs.sh), checked every 30 seconds and redrawn
# when a trace changed.
# When a project has [training] reasoning_trace = true or an existing
#   training folder, or PGAI_REASONING_TRACE=1 (deprecated; every project
#   shows): shows each agent's newest trace per
#   project, sorted by modification time (newest first, at the top).
# When none of those holds: shows a placeholder message.
#
# Trace file location: $KANBAN_ROOT/projects/<project>/logs/training/<agent>/<ts>-<task-id>.md
# Missing training directories are tolerated gracefully.
#
# Layout: single pane (full window).
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "training-logs"

# Single pane: send the unified merged trace command under cadence-loop.sh
# (30s active-window interval, redrawn on a change with --redraw change;
# visibility-aware — see lib/cadence.sh).
# env passes the deprecated PGAI_REASONING_TRACE so the helper script still sees it at startup.
dashboard_send_armed_keys "training-logs.0" \
  "${Q_SCRIPT_DIR}/cadence-loop.sh --interval 30 --redraw change -- env PGAI_REASONING_TRACE=${_REASONING_TRACE} ${Q_SCRIPT_DIR}/training-logs.sh --kanban-root ${Q_KANBAN_ROOT}"

# ---------------------------------------------------------------------------
# Window: Terminal — two-pane split: live logs (left) + KANBAN_ROOT shell (right)
#
# Left pane (0):  live log stream via logs.sh (same feed as the "logs" window).
# Right pane (1): a single interactive bash shell started at $KANBAN_ROOT.
#                 NOT pre-cd'd into any per-project task/queue subdirectory.
#
# Layout: horizontal split, logs occupy 60% of width on the left.
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "terminal"
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:terminal.0" -h -l 40%

dashboard_send_armed_keys "terminal.0" "${LOGS_WIN_CMD}"
# --defer-marker: see "WHY THE RE-ARM" in lib/operator_shell.sh's header,
# the operator shell's matching first command -- the armed-report touch must
# wait for the re-arm below, not land here ahead of the `exec` of bash that
# drops the ignore trap this line installs.
# The resident shell starts without the pane's empty HISTFILE, so it keeps
# the user's history; see "WHY HISTORY IS OFF UNTIL THE LAST LINE" in the
# same header for the re-arm line's history settings.
dashboard_send_armed_keys "terminal.1" "cd ${Q_KANBAN_ROOT} && exec env -u HISTFILE bash" --defer-marker
# Re-arm after the exec: the `exec` above starts a brand new bash that
# does NOT keep the ignore trap the wrapped first command installed (see
# "WHY THE RE-ARM" in lib/operator_shell.sh's header for the empirical
# proof). A `trap` builtin call typed into the now-resident shell, not
# another exec, so it takes hold immediately. The armed-report touch is
# folded into this SAME typed line (never a separate send-keys call) so the
# marker can never exist ahead of this specific, actually-resident
# process's own trap install -- the same header says why that ordering is
# load-bearing. History is off from right after the trap to the end of the
# line, so the line is not recorded, and on again after it, which loads the
# user's history file again.
tmux send-keys -t "${SESSION_NAME}:terminal.1" "$(dashboard_typed_line "trap '' ${PGAI_DASHBOARD_PANE_SIGNAL}; set +o history; history -c; $(dashboard_pane_arm_report "$PANE_ARMED_DIR" "terminal.1"); set -o history")" Enter

# ---------------------------------------------------------------------------
# Window: human-review — Approvals (left) + Auto-Resolutions (right)
#
# Left pane (Approvals): lists every pending HUMAN-APPROVE task across ALL
# registered projects.  Renders: project, target RC, age, show content,
# approve command, reject command.  Empty state: "no approvals pending."
# human-review.sh itself is unchanged — its rendered output is
# byte-identical to before this pane gained a neighbor.
#
# Right pane (Auto-Resolutions): read-only listing of OVERWATCH's
# autonomous resolution ledger entries across ALL registered projects
# (RC, attempt N/M, decision, outcome, evidence links).  Empty state:
# "no auto-resolutions."  No action affordances — informs, never
# approves or mutates state.
#
# Split sequence:
#   Step 1: window created → pane 0 (full width)
#   Step 2: split pane 0 -h -l 35% → pane 0=left Approvals (~65%),
#           pane 1=right Auto-Resolutions (~35%)
#   The narrower right pane matches the Git window's tags-pane sizing
#   convention (a compact secondary listing beside the primary one).
#
# Both panes run under cadence-loop.sh at the standard $REFRESH_INTERVAL
# active-window interval, redrawn on a change and on the slow tick
# (--redraw change+slow; visibility-aware — see lib/cadence.sh).
# ---------------------------------------------------------------------------
tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "human-review"
tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:human-review.0" -h -l 35%
dashboard_send_armed_keys "human-review.0" "${HUMAN_REVIEW_CMD}"
dashboard_send_armed_keys "human-review.1" "${AUTO_RESOLUTIONS_CMD}"

# ---------------------------------------------------------------------------
# Windows drill-N (N=1,2,...): Per-project drill windows (Feature 4 — per-project view selector)
#
# One window named "drill-<N>" is created for each project registered in
# projects.cfg.  A release/feature drill window carries the main window's
# HEADER / LOGS / QUEUES / PROGRESS panes plus a CRON pane (five panes) and
# filters its pane commands to a single project by passing --project <name>
# to the show-* scripts; a document drill window has two panes (below).
#
# With a single registered project, drill-1 is effectively identical to the
# main overview — no error, just one view.
#
# The prefix+p key binding (registered below) cycles through the windows:
#   main  →  drill-1  →  drill-2  →  ...  →  main
#
# Split sequence per drill window (uses a single-project layout;
# drill windows scope to ONE project and do not need the multi-project overflow
# handling used by window 0):
#   Step A: window created → pane 0 (full)
#   Step B: split pane 0 -v -l 40% → pane 0 (top 60%), pane 1 (bottom row 40%)
#   Step C: split pane 0 -v -l 82% → pane 0 (HEADER ~11%), pane 1 (middle ~49%,
#           LOGS); the bottom row renumbers to pane 2
#   Step D: split pane 2 -h -l 70% → pane 2 (QUEUES ~30% of the bottom row), pane 3 (right 70%)
#   Step E: split pane 3 -h -l 36% → pane 3 (PROGRESS ~45%), pane 4 (CRON ~25%)
#
# Final pane indices:
#   0 = HEADER (top ~11%)                — scoped to project N
#   1 = LOGS (middle ~49%, full width)   — shared (log stream not project-gated)
#   2 = QUEUES (bottom left ~30%)        — scoped to project N
#   3 = PROGRESS (bottom center ~45%)    — scoped to project N
#   4 = CRON FIRINGS (bottom right ~25%) — shared (cron is a system schedule)
# ---------------------------------------------------------------------------

# Read registered projects (priority-sorted) from projects.cfg.
# If projects.cfg is absent or empty, _DRILL_PROJECTS stays empty and no
# drill windows are created (graceful degradation).
_DRILL_PROJECTS=()
while IFS= read -r _p; do
  [[ -z "$_p" ]] && continue
  _DRILL_PROJECTS+=("$_p")
done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)

_DRILL_IDX=1
for _DRILL_PROJ in "${_DRILL_PROJECTS[@]}"; do

  # ---------------------------------------------------------------------------
  # Determine workflow type for this project so we can route to the correct
  # drill layout: release/feature → release-shaped (5 panes), document → document-
  # shaped (2 panes: artifact library + pipeline on top, logs on bottom).
  # ---------------------------------------------------------------------------
  _drill_proj_root="${KANBAN_ROOT}/projects/${_DRILL_PROJ}"
  _drill_cfg_file="$(_pp_project_cfg_file "${_drill_proj_root}")"
  _drill_wftype="release"
  if [[ -n "$_drill_cfg_file" ]]; then
    _drill_wftype="$(_pp_read_cfg_key "$_drill_cfg_file" project workflow_type "release" 2>/dev/null || echo "release")"
  fi

  _DRILL_WIN="drill-${_DRILL_IDX}"

  # ---------------------------------------------------------------------------
  # Look up the project's registered dashboard_color (with palette fallback)
  # and apply it as window-status-style so the drill tab in the tmux status
  # bar is visually colored per project.
  # ---------------------------------------------------------------------------
  _drill_proj_color="$(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_color "${_DRILL_PROJ}" 2>/dev/null || echo "")"

  _DRILL_LOGS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --stream --interval ${REFRESH_INTERVAL} -- ${Q_SCRIPT_DIR}/logs.sh --kanban-root ${Q_KANBAN_ROOT}"

  if [[ "$_drill_wftype" == "document" ]]; then
    # ---------------------------------------------------------------------------
    # Document-workflow drill: 2-pane layout
    #   Pane 0 (top ~55%): artifact version library + document-pipeline progress
    #   Pane 1 (bottom ~45%): shared log stream
    #
    # This replaces the release-shaped drill (RC state / agent queues / task
    # progress) which would show empty or misleading data for a document project.
    # show-document-drill.sh renders artifact basenames from
    # projects/<name>/artifacts/ and WRITER/TESTER/CM task-state summaries,
    # redrawn on a change and on the slow tick (--redraw change+slow).
    # ---------------------------------------------------------------------------
    _DRILL_DOC_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-document-drill.sh --project ${_DRILL_PROJ} ${Q_RENDERER_ARGS}"

    tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "${_DRILL_WIN}"

    # Split: bottom 45% = LOGS, top 55% = document drill pane
    tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:${_DRILL_WIN}.0" -v -l 45%

    dashboard_send_armed_keys "${_DRILL_WIN}.0" "${_DRILL_DOC_CMD}"
    dashboard_send_armed_keys "${_DRILL_WIN}.1" "${_DRILL_LOGS_CMD}"

  else
    # ---------------------------------------------------------------------------
    # Release/feature-workflow drill: 5-pane layout (original behavior, unchanged)
    #
    # Per-project cadence-loop.sh pane commands — scoped to project N where applicable,
    # each redrawn on a change and on the slow tick (--redraw change+slow).
    # CRON FIRINGS is shared: cron entries are registered system-wide against the
    # host crontab and are not per-project; showing the same next-firing countdown
    # in every drill window gives operators consistent orientation regardless of
    # which project drill they are viewing.
    # ---------------------------------------------------------------------------
    _DRILL_HEADER_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-header.sh --project ${_DRILL_PROJ} ${Q_RENDERER_ARGS}"
    _DRILL_QUEUES_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-queues.sh --project ${_DRILL_PROJ} ${Q_RENDERER_ARGS}"
    _DRILL_PROGRESS_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/show-progress.sh --project ${_DRILL_PROJ} ${Q_RENDERER_ARGS}"
    _DRILL_CRON_CMD="${Q_SCRIPT_DIR}/cadence-loop.sh --interval ${REFRESH_INTERVAL} --redraw change+slow -- ${Q_SCRIPT_DIR}/next-cron-firings.sh --kanban-root ${Q_KANBAN_ROOT}"

    tmux new-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}" -n "${_DRILL_WIN}"

    # Step B: bottom 40% = the QUEUES / PROGRESS / CRON row
    tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:${_DRILL_WIN}.0" -v -l 40%
    # Step C: split top area — HEADER at top (~11%), LOGS in the middle below
    tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:${_DRILL_WIN}.0" -v -l 82%
    # Step D: split the bottom row — QUEUES left (~30%), right 70%
    tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:${_DRILL_WIN}.2" -h -l 70%
    # Step E: split right half — PROGRESS (~45% total), CRON right (~25% total)
    tmux split-window "${PGAI_DASHBOARD_PANE_ENV[@]}" -t "${SESSION_NAME}:${_DRILL_WIN}.3" -h -l 36%

    dashboard_send_armed_keys "${_DRILL_WIN}.0" "${_DRILL_HEADER_CMD}"
    dashboard_send_armed_keys "${_DRILL_WIN}.2" "${_DRILL_QUEUES_CMD}"
    dashboard_send_armed_keys "${_DRILL_WIN}.3" "${_DRILL_PROGRESS_CMD}"
    dashboard_send_armed_keys "${_DRILL_WIN}.4" "${_DRILL_CRON_CMD}"
    dashboard_send_armed_keys "${_DRILL_WIN}.1" "${_DRILL_LOGS_CMD}"
  fi

  # Rename the window to include the project name for operator clarity.
  # The window is created and wired using the plain drill-N name (avoiding colon
  # ambiguity in tmux target syntax), then renamed to "drill-N: <project>" once
  # all splits and send-keys are in place. Its panes reported armed under the
  # plain name, so that name is pinned first as the window's @pgai_arm_label:
  # activation-hook-sender.sh looks the armed markers up under it, since the
  # renamed window's own name never matches one.
  tmux set-option -w -t "${SESSION_NAME}:${_DRILL_WIN}" @pgai_arm_label "${_DRILL_WIN}"
  tmux rename-window -t "${SESSION_NAME}:${_DRILL_WIN}" "${_DRILL_WIN}: ${_DRILL_PROJ}"

  # Pin the label so tmux's automatic-rename does not overwrite it as the
  # long-lived cadence-loop.sh commands run in the panes.
  # allow-rename off also blocks application-driven OSC title escapes.
  tmux set-window-option -t "${SESSION_NAME}:${_DRILL_WIN}" automatic-rename off
  tmux set-window-option -t "${SESSION_NAME}:${_DRILL_WIN}" allow-rename off

  # Apply dashboard_color to the drill window's tab in the status bar.
  # window-status-style is referenced as #[window-status-style] in status-format[0]
  # for inactive windows, so this color appears in the tmux tab bar for this project.
  if [[ -n "$_drill_proj_color" ]]; then
    tmux set-window-option -t "${SESSION_NAME}:${_DRILL_WIN}" \
      window-status-style "fg=${_drill_proj_color}"
  fi

  _DRILL_IDX=$(( _DRILL_IDX + 1 ))
done

# ---------------------------------------------------------------------------
# Key binding: prefix + p — per-project drill/overview toggle (Feature 4)
#
# Cycles the current window through:
#   dashboard (overview)  →  drill-1  →  drill-2  →  ...  →  dashboard
#
# project-toggle.sh handles the logic; run-shell executes it in
# the background so tmux does not wait for it.
#
# Key bindings are server-wide, so the binding is conditional: in a session
# marked @pgai_dashboard (dashboard_apply_session_options) it toggles that
# session; in every other session it is tmux's own prefix+p,
# previous-window. The toggle it runs is the one of the install that built
# the session (its @pgai_dashboard_scripts option, set after new-session),
# whichever install bound the key last; a session built before that option
# existed runs this install's. run-shell takes the session's environment, so
# the toggle runs with that install's root. kill.sh restores the plain default once no dashboard
# session remains.
# ---------------------------------------------------------------------------
dashboard_apply_window_status_style "$SESSION_NAME"
# The scripts folder and session name are shell-quoted when the binding runs
# (tmux's #{q:...}; this install's fallback with printf %q) and the command
# is tmux-quoted, so a path holding a space reaches the toggle whole.
# shellcheck disable=SC2016  # '#{...}' is a tmux format, not a shell expansion
_toggle_cmd="$(printf '#{?@pgai_dashboard_scripts,#{q:@pgai_dashboard_scripts},%s}/project-toggle.sh --session #{q:session_name}' "${Q_SCRIPT_DIR}")"
tmux bind-key -T prefix p if-shell -F '#{@pgai_dashboard}' \
  "run-shell $(dashboard_tmux_quote "$_toggle_cmd")" previous-window
unset _toggle_cmd

# ---------------------------------------------------------------------------
# All-armed readiness handshake — create.sh's return is gated on this.
#
# Every pane command dispatched above went through dashboard_send_armed_keys,
# so PANE_ARMED_LABELS names every pane this run is responsible for. Block
# here, polling lib/pane_readiness.sh's dashboard_wait_all_armed (a real
# wait, never a fixed sleep — a fixed sleep is precisely the race this
# ticket exists to remove) until every one of those panes has installed its
# trap and reported armed, or the bound below elapses with no further pane
# reporting armed. The bound is a stall bound — each newly armed pane
# restarts it — so a loaded host that arms panes slowly but steadily is
# never refused; only a dashboard whose arming has stopped is.
#
# PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS, else kanban.cfg [dashboard]
# arm_timeout_seconds (config_export_tunables), sets the bound (seconds
# allowed to pass without any further pane reporting armed); a
# non-positive-integer value falls back to the default rather than
# disabling the bound (an unbounded wait would hang create.sh forever on a
# pane whose script never starts).
# ---------------------------------------------------------------------------
_ARM_TIMEOUT_DEFAULT=20
config_export_tunables "$KANBAN_ROOT/kanban.cfg"
_arm_timeout_raw="$PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS"
if [[ "$_arm_timeout_raw" =~ ^[0-9]+$ ]] && [[ "$_arm_timeout_raw" -ge 1 ]]; then
  ARM_TIMEOUT_SECONDS="$_arm_timeout_raw"
else
  ARM_TIMEOUT_SECONDS="$_ARM_TIMEOUT_DEFAULT"
fi
unset _arm_timeout_raw _ARM_TIMEOUT_DEFAULT

_ARM_PENDING="$(dashboard_wait_all_armed "$PANE_ARMED_DIR" "$ARM_TIMEOUT_SECONDS" "${PANE_ARMED_LABELS[@]}")" \
  && _ARM_STATUS=0 || _ARM_STATUS=$?

if [[ "$_ARM_STATUS" -ne 0 ]]; then
  # BLOCK-WORTHY (docs/blocking-site-census.md): a pane that never reports
  # armed within the bound never got its signal trap installed, so it is
  # still exactly as vulnerable to the dies-on-first-signal failure the
  # trap preamble exists to prevent — attaching the operator to a session
  # with one or more panes in that state is the very race the readiness
  # handshake exists to prevent, and a future activation-hook signal to
  # that pane would kill it. The session is left running (not torn down)
  # so the operator can inspect the stalled pane's script directly; the
  # remedy below names both the diagnostic path and the retry path.
  _arm_pending_oneline="$(printf '%s, ' $_ARM_PENDING)"
  _arm_pending_oneline="${_arm_pending_oneline%, }"
  # The first still-unarmed pane names a real capture-pane target, and a
  # doubled bound a real retry value, so the remedy runs as printed. The
  # half-built session must go first: create.sh refuses a session whose
  # build never finished (dashboard_create.session_incomplete), so the
  # rebuild is kill.sh then create.sh, both naming this session.
  _arm_first_pending="${_arm_pending_oneline%%, *}"
  _session_q="$(printf '%q' "${SESSION_NAME}")"
  _rebuild_cmd="$(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/kill.sh") --session ${_session_q} && PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS=$(( ARM_TIMEOUT_SECONDS * 2 )) $(printf '%q' "${KANBAN_ROOT}/scripts/dashboard/create.sh") --session ${_session_q}"
  pgai_emit_error_contract \
    "dashboard_create.pane_arm_timeout" \
    "create.sh gave up after ${ARM_TIMEOUT_SECONDS}s with no further pane reporting its signal trap armed; still-unarmed pane(s): ${_arm_pending_oneline}." \
    "Inspect the stalled pane first (tmux capture-pane -t $(printf '%q' "${SESSION_NAME}:${_arm_first_pending}") -p shows why its script has not reached its first line), then tear the session down and rebuild it with a doubled bound: ${_rebuild_cmd}"
  # CENSUS-ANCHOR: dashboard-create-pane-arm-timeout-01
  exit 1
fi
unset _ARM_PENDING _ARM_STATUS

# ---------------------------------------------------------------------------
# Session-scoped activation hook — installed only now, strictly after the
# all-armed handshake above has succeeded for every pane this run
# dispatched. Installing any earlier (e.g. during pane creation) would
# reopen the exact race the handshake exists to close: a hook firing
# against a pane whose signal trap has not landed yet kills it outright
# under the OS default disposition. Session-scoped (`-t "$SESSION_NAME"`,
# never `-g`) so the hook can never fire against an unrelated tmux session
# sharing this server. See lib/activation_hook.sh for the full design.
# ---------------------------------------------------------------------------
dashboard_install_activation_hook "$KANBAN_ROOT" "$SESSION_NAME" "$SCRIPT_DIR"

# Schedule window layout hooks — re-apply the list band's SCHED_LIST_H on
# every window resize, client resize, client attach and window switch, so
# a smaller terminal never squeezes the per-agent list below its rows.
# Installed after the activation hook: that install sets index 0 of the
# client-attached and session-window-changed hooks (clearing the array),
# and these occupy index 1 of the same two. See lib/schedule_layout.sh.
dashboard_install_schedule_layout_hook "$SESSION_NAME" "$SCHED_LIST_H"

# Board window reflow hooks — the operator window (with or without a
# workbench) and the visibility window re-apply the builder's column widths
# whenever the window changes size: the session is created 220 columns
# wide, so a client attaching from a narrower terminal, or a terminal
# resized narrower, would otherwise take the whole difference from one
# column while the others keep their 220-column widths. Where the operator
# window has a workbench the workbench decision runs again too: too narrow,
# the workbench moves to its own window and the board takes the full width;
# wide enough again, it moves back. Window-scoped (`set-hook -w`), so they
# share no hook array with the session hooks above. See
# lib/board_window.sh, "RESIZE".
dashboard_install_board_reflow_hook "${SESSION_NAME}:operator" "${SCRIPT_DIR}/board-reflow.sh"
dashboard_install_board_reflow_hook "${SESSION_NAME}:visibility" "${SCRIPT_DIR}/board-reflow.sh"

# ---------------------------------------------------------------------------
# Mark the build complete, return focus to main window and attach
# ---------------------------------------------------------------------------
# The last build step: a later create.sh attaches to this session only when
# the marker is set (the existing-session check above).
tmux set-option -t "$SESSION_NAME" @pgai_build_complete 1
tmux select-window -t "${SESSION_NAME}:main"
tmux select-pane -t "${SESSION_NAME}:main.0"

# Inside another tmux session the client is switched instead of nested
# (lib/session_name.sh, dashboard_attach_session).
dashboard_attach_session "$SESSION_NAME"
