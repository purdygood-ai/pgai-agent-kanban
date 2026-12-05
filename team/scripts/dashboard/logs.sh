#!/usr/bin/env bash
# logs.sh
# Merged, color-coded log stream for the dashboard's log panes: the LOGS
# pane of window 0 (main) and of each drill window, window 9 (logs), and the
# left pane of window 12 (terminal).
#
# Tails all 8 cron log files (pm, coder, writer, tester, cm, the two
# cleanup jobs' cron-cleanup.log / cron-cleanup-logs.log, and the OVERWATCH
# sweep's cron-overwatch-sweep.log) and merges them into a single
# interleaved stream with tail -F style following.
# Each line is tagged with the agent name and current time in HH:MM:SS format.
# Lines replayed when the stream continues after being stopped (its window
# was hidden) are preceded by one line naming the hidden span, e.g.
#   --- pane hidden 03:12:04 to 09:00:01 (5h 48m); lines written meanwhile follow ---
# (lib/log_stream.sh).
#
# Color scheme (ANSI, suppressed when NO_COLOR=1 or TERM=dumb):
#   pm      = cyan
#   coder   = green
#   writer  = yellow
#   tester  = blue
#   cm      = magenta
#   cleanup, cleanup-logs, overwatch-sweep = dim
#
# Usage:
#   logs.sh [--kanban-root <path>] [--stdout] [-h|--help]
#
# Flags:
#   --kanban-root <path>   Override the kanban root path
#   --stdout               Print the last 30 lines of each log file once to stdout
#                          and exit 0. The blocking tail -F pipeline is NOT started.
#                          Safe to call standalone from a terminal without tmux.
#   -h, --help             Print this usage and exit 0. Nothing else runs: no
#                          root resolution, no log-directory wait, no tail.
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   NO_COLOR                            — set to 1 to disable color
#
# Missing log files are handled gracefully (skipped with a warning on stderr).

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

# Not using set -euo pipefail — we are a long-running tail pipeline and pipe
# closes should not abort the process.
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1
# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=../lib/script_common.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/script_common.sh"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT_OVERRIDE=""
STDOUT_MODE=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT_OVERRIDE="${2:-}"
      shift 2
      ;;
    --stdout)
      STDOUT_MODE=true
      shift
      ;;
    --*)
      # Discard unrecognized flags silently
      shift
      ;;
    *)
      shift
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Resolve kanban root
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
if [[ -n "$KANBAN_ROOT_OVERRIDE" ]]; then
  KANBAN_ROOT="$KANBAN_ROOT_OVERRIDE"
fi

# Source project_paths lib for pp_* helpers
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/project_paths.sh
source "${_SCRIPT_DIR}/../lib/project_paths.sh"
# shellcheck source=lib/state_dir.sh
source "${_SCRIPT_DIR}/lib/state_dir.sh"
# shellcheck source=lib/log_stream.sh
source "${_SCRIPT_DIR}/lib/log_stream.sh"
unset _SCRIPT_DIR

# cron-<agent>.log files live at $KANBAN_ROOT/logs/ — that's where the
# cron-suggested.txt template redirects each wake/claude.sh firing's stdout.
# (Per-firing batch logs live separately at $KANBAN_ROOT/logs/agents/.)
LOG_DIR="${KANBAN_ROOT}/logs"

# ---------------------------------------------------------------------------
# Color support
# ---------------------------------------------------------------------------
USE_COLOR=true
if [[ "${TERM:-}" == "dumb" ]] || [[ "${NO_COLOR:-}" == "1" ]]; then
  USE_COLOR=false
fi

C_CYAN="$(ansi_code cyan)"
C_GREEN="$(ansi_code green)"
C_YELLOW="$(ansi_code yellow)"
C_BLUE="$(ansi_code blue)"
C_MAGENTA="$(ansi_code magenta)"
C_DIM="$(ansi_code dim)"
C_RESET="$(ansi_code reset)"

# ---------------------------------------------------------------------------
# Log file definitions: agent_name:log_filename
# ---------------------------------------------------------------------------
# Verify which log files exist and collect tail targets.
# Log files: cron-pm.log, cron-coder.log, cron-writer.log, cron-tester.log,
#            cron-cm.log, cron-cleanup.log, cron-cleanup-logs.log,
#            cron-overwatch-sweep.log (the names the cron templates write the
#            cleanup jobs' and the OVERWATCH sweep's output to)
# ---------------------------------------------------------------------------
declare -A AGENT_COLOR
AGENT_COLOR[pm]="$C_CYAN"
AGENT_COLOR[coder]="$C_GREEN"
AGENT_COLOR[writer]="$C_YELLOW"
AGENT_COLOR[tester]="$C_BLUE"
AGENT_COLOR[cm]="$C_MAGENTA"
AGENT_COLOR[cleanup]="$C_DIM"
AGENT_COLOR[cleanup-logs]="$C_DIM"
AGENT_COLOR[overwatch-sweep]="$C_DIM"

declare -A AGENT_LOGFILE
AGENT_LOGFILE[pm]="${LOG_DIR}/cron-pm.log"
AGENT_LOGFILE[coder]="${LOG_DIR}/cron-coder.log"
AGENT_LOGFILE[writer]="${LOG_DIR}/cron-writer.log"
AGENT_LOGFILE[tester]="${LOG_DIR}/cron-tester.log"
AGENT_LOGFILE[cm]="${LOG_DIR}/cron-cm.log"
AGENT_LOGFILE[cleanup]="${LOG_DIR}/cron-cleanup.log"
AGENT_LOGFILE[cleanup-logs]="${LOG_DIR}/cron-cleanup-logs.log"
AGENT_LOGFILE[overwatch-sweep]="${LOG_DIR}/cron-overwatch-sweep.log"

AGENT_ORDER=(pm coder writer tester cm cleanup cleanup-logs overwatch-sweep)

# ---------------------------------------------------------------------------
# --stdout mode: print the last 30 lines of each log file once, then exit.
# This provides a standalone snapshot of recent log activity suitable for
# terminal inspection without a running tmux session.
# ---------------------------------------------------------------------------
if [[ "$STDOUT_MODE" == "true" ]]; then
  printf '=== Recent Cron Logs (last 30 lines each) ===\n'
  for agent in "${AGENT_ORDER[@]}"; do
    logfile="${AGENT_LOGFILE[$agent]}"
    color="${AGENT_COLOR[$agent]}"
    printf '\n%s--- %s ---%s\n' "${color}" "$agent" "${C_RESET:-}"
    if [[ -f "$logfile" ]]; then
      tail -n 30 "$logfile" 2>/dev/null | \
        awk -v color="${color}" -v reset="${C_RESET:-}" -v agent="$agent" \
          '{printf "%s[%s]%s %s\n", color, agent, reset, $0}'
    else
      printf '  (no log file yet: %s)\n' "$logfile"
    fi
  done
  exit 0
fi

# ---------------------------------------------------------------------------
# Build the list of (agent, logfile) pairs that exist or can be waited on.
# tail -F will wait for files that don't exist yet and begin following when
# they appear, so we always include all 8 paths regardless of current existence.
# We do emit a notice to stderr for completely absent directories.
# ---------------------------------------------------------------------------
if [[ ! -d "$LOG_DIR" ]]; then
  echo "WARNING: log directory does not exist: ${LOG_DIR}" >&2
  echo "         Waiting for it to be created..." >&2
fi

# ---------------------------------------------------------------------------
# Use a file in the dashboard state folder (<kanban root>/logs/dashboard,
# lib/state_dir.sh) to pass the color/agent mapping into awk.
# Format: agent<TAB>color_escape<TAB>reset_escape
# ---------------------------------------------------------------------------
_DASH_STATE="$(PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" dashboard_state_dir)"
AGENT_MAP_FILE="$(mktemp "${_DASH_STATE}/logs-agents.XXXXXX")"
# The heartbeat file tail -F follows with the logs, so a stopped stream is
# told apart from a quiet one (lib/log_stream.sh); "" when it cannot be made.
HEARTBEAT_FILE="$(mktemp "${_DASH_STATE}/logs-heartbeat.XXXXXX" 2>/dev/null)" || HEARTBEAT_FILE=""
unset _DASH_STATE
trap 'log_stream_heartbeat_stop; rm -f "$AGENT_MAP_FILE"' EXIT

for agent in "${AGENT_ORDER[@]}"; do
  logfile="${AGENT_LOGFILE[$agent]}"
  color="${AGENT_COLOR[$agent]}"
  printf '%s\t%s\t%s\n' "$agent" "$color" "$C_RESET" >> "$AGENT_MAP_FILE"
done

# ---------------------------------------------------------------------------
# Build the tail -F argument list.
# All 8 paths are passed; tail -F handles missing files gracefully by waiting.
# The heartbeat file follows them when its ticker started.
# ---------------------------------------------------------------------------
TAIL_ARGS=()
for agent in "${AGENT_ORDER[@]}"; do
  TAIL_ARGS+=("${AGENT_LOGFILE[$agent]}")
done
if log_stream_heartbeat_start "$HEARTBEAT_FILE"; then
  TAIL_ARGS+=("$HEARTBEAT_FILE")
else
  HEARTBEAT_FILE=""
fi

# ---------------------------------------------------------------------------
# Line timestamps and the hidden-pane mark without a process per line
# (lib/log_stream.sh): pane_ts() stamps each line, pane_note_input() marks
# the replay after the stream was stopped. A pane resumed after hours hidden
# replays its whole backlog through this program, so a per-line fork would
# cost one process per replayed line.
# ---------------------------------------------------------------------------
PANE_TS_AWK="$(log_stream_clock_awk)"

# ---------------------------------------------------------------------------
# Run tail -F and pipe through awk for agent tagging and colorization.
#
# tail -F prints a header line "==> <filename> <==" each time it switches
# between files. We use these headers to track which agent is currently
# active, then prefix each subsequent line with [agent HH:MM:SS].
# ---------------------------------------------------------------------------
tail -F "${TAIL_ARGS[@]}" 2>/dev/null | \
awk \
  -v use_color="$USE_COLOR" \
  -v agent_map_file="$AGENT_MAP_FILE" \
  -v c_reset="$C_RESET" \
  -v c_dim="$C_DIM" \
  -v heartbeat_file="$HEARTBEAT_FILE" \
  -v hidden_after="$LOG_STREAM_HIDDEN_AFTER_SECONDS" \
  "${PANE_TS_AWK}"'
  BEGIN {
    # Load agent -> (color, reset) map from file
    while ((getline line < agent_map_file) > 0) {
      n = split(line, parts, "\t")
      if (n >= 3) {
        agent_color[parts[1]] = parts[2]
        agent_reset[parts[1]] = parts[3]
      } else if (n == 2) {
        agent_color[parts[1]] = parts[2]
        agent_reset[parts[1]] = ""
      }
    }
    close(agent_map_file)

    # Filename suffix -> agent name mapping
    # cron-pm.log -> pm, cron-cleanup.log -> cleanup, etc.
    file_to_agent["cron-pm.log"]      = "pm"
    file_to_agent["cron-coder.log"]   = "coder"
    file_to_agent["cron-writer.log"]  = "writer"
    file_to_agent["cron-tester.log"]  = "tester"
    file_to_agent["cron-cm.log"]      = "cm"
    file_to_agent["cron-cleanup.log"] = "cleanup"
    file_to_agent["cron-cleanup-logs.log"] = "cleanup-logs"
    file_to_agent["cron-overwatch-sweep.log"] = "overwatch-sweep"

    current_agent = ""
  }
  {
    # Every input, the heartbeat included, first: a long gap since the
    # previous one prints the hidden-pane mark.
    pane_note_input()
    line = $0

    # Detect tail -F file-switch header: ==> /path/to/file <==
    if (line ~ /^==> .* <==$/) {
      # Extract the filename (basename)
      path = line
      sub(/^==> /, "", path)
      sub(/ <==$/, "", path)
      # The heartbeat file carries only blank lines: keep the current agent
      if (heartbeat_file != "" && path == heartbeat_file) next
      # Get basename
      n = split(path, parts, "/")
      basename = parts[n]
      if (basename in file_to_agent) {
        current_agent = file_to_agent[basename]
      } else {
        current_agent = basename
      }
      # Do not print the header line itself — just track the agent
      next
    }

    # Skip blank lines
    if (line ~ /^[[:space:]]*$/) next

    # Build the prefix tag [agent HH:MM:SS]
    ts = pane_ts()

    tag = "[" current_agent " " ts "]"

    if (use_color == "true" && current_agent != "" && current_agent in agent_color) {
      color  = agent_color[current_agent]
      reset  = agent_reset[current_agent]
      printf "%s%s%s %s\n", color, tag, reset, line
    } else {
      printf "%s %s\n", tag, line
    }
  }'

# If tail exits (e.g., signal), print a reconnect message.
log_stream_heartbeat_stop
echo "(log stream ended — restart pane to reconnect)"
sleep 10
