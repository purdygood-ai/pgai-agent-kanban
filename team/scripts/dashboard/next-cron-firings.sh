#!/usr/bin/env bash
# next-cron-firings.sh
# Emits the 'Next Agent Wake (incl. stagger)' pane content for the pgai kanban
# dashboard.
#
# Reads crontab -l (or, on a host with no kanban crontab entries, the kanban
# root's pseudocron.cfg -- lib/schedule_text.sh), parses agent-targeted cron
# lines, computes next work-start
# time per agent (cron fire delta + --sleep=N stagger offset, using
# team/pm-agent/lib/cron_parser.py), and prints the rendered pane content in
# roster order -- each agent's first-seen position in the crontab, pm first.
#
# Designed to run under `cadence-loop.sh --interval N -- next-cron-firings.sh` in
# the CRON pane (middle row, right side) of each drill window created by
# dashboard/create.sh. `create.sh --no-tmux` also prints it once.
#
# Output format (default geometry -- the full roster packs into a compact
# columnar band, at most two rows):
#   === Next Agent Wake (incl. stagger) ===
#
#   PM :00 (in 0:40) · CODER :12 (in 0:52) · WRITER :24 (in 1:16) ·
#   TESTER :36 (in 1:28) · CM :48 (in 1:04) · OVERWATCH Thu 3am · CLEANUP Sun 4am
#
#   (HALT: on — firings will skip work)    <- only when HALT marker is set
#
# With pseudocron.cfg as the schedule and the bundled scheduler not running,
# the roster is one line instead: "bundled scheduler not running; start it
# with PGAI_AGENT_KANBAN_ROOT_PATH=<root> python3 <root>/scripts/pseudocron.py
# (a scheduler inside a container running this root is not visible from here)".
#
# One footer line per halt scope the status bar shows (status-bottom.sh's
# own reader, lib/halt_scope.sh dashboard_halt_rows, over the same project
# list), after the roster:
#   (HALT: on — firings will skip work)                  kanban-root HALT
#   (HALT <project>: on — its firings will skip work)    a project's HALT
#   (HALT-AFTER <scope> <event> — draining; firings still run until it
#    converts to HALT)                                    a HALT-AFTER
#   (HALT: unknown — halt state could not be read)        a failed read
#
# Each sub-hour entry carries its fire mark (":MM", the minute-of-hour it
# next fires at) and a live M:SS countdown (e.g. "0:42", "4:32"). Entries
# with more than one hour remaining display a day+time hint (e.g. "Sun
# 4am") instead. When the hosting pane is too narrow for the band to fit
# in two rows, output falls back to one entry per line -- see lib/
# roster_band.sh -- with a trailing "+N more" line when even that does not
# fit the pane's queryable height.
#
# Entries render in fixed roster order -- pm first, then every other agent
# in the order it first appears in the crontab -- the same ordering
# mechanism show-header.sh's window-0 tile uses, so both next-fire homes
# agree on entry order and identity between renders.  This is an ordering
# change from time-remaining: an entry's position no longer reflects how
# soon it fires, so watch the countdown value itself for urgency, not
# position.  Each pane refresh recomputes each entry's own
# remaining time from the system clock; only the values change on refresh,
# never the order.
#
# The roster is every agent entry team/pm-agent/lib/cron_parser.py finds in
# the crontab -- never a fixed list -- so it grows or shrinks with the
# installed schedule.  At default geometry the whole roster packs into a
# compact columnar band across at most two rows (see
# team/scripts/lib/dashboard_constants.sh's PGAI_ROSTER_BAND_MAX_ROWS),
# through the shared renderer at lib/roster_band.sh.  When the hosting
# pane is too narrow for the band to fit in that many rows, the renderer
# falls back to the vertical one-entry-per-line list and fits THAT to the
# pane's queryable height: rows are dropped from the BOTTOM of the
# roster-ordered list -- i.e. the agents nearest the end of the crontab
# (weekly entries such as OVERWATCH and CLEANUP first, then working back
# up toward CM, TESTER, WRITER, CODER) are truncated first, regardless of
# which of them is actually about to fire soonest -- and a trailing
# '+N more' line names exactly how many were cut (never a silent loss).
# Outside tmux, when pane geometry cannot be queried (piped output,
# --no-tmux one-shot mode, a plain terminal), the band is treated as
# unconstrained and every entry renders untruncated.
#
# When neither the crontab nor a pseudocron.cfg has an agent entry:
#   === Next Cron Firings ===
#
#   no cron entries found — manual mode only
#
# When roster_entries.py fails (exits non-zero), the roster was not read and
# the pane says so instead of "manual mode only":
#   roster could not be read (roster_entries.py failed)
#
# When python3 is not on PATH, or cron_parser.py is missing, neither the
# schedule nor the halt state can be read; the pane names what is missing
# and says the halt state is unknown:
#   schedule could not be read (python3 not found)
#
#   (HALT: unknown — halt state could not be read)
#
# Usage:
#   next-cron-firings.sh [--kanban-root <path>] [--no-color]
#
# Options:
#   --kanban-root <path>   Override the kanban root directory
#   --no-color             Disable ANSI color output
#   -h, --help             Show this help and exit
#
# Environment variables:
#   PGAI_AGENT_KANBAN_ROOT_PATH  Kanban root override
#   PGAI_CRONTAB_CMD             Command run as "<cmd> -l" to read the
#                                crontab; unset or empty means 'crontab'
#   NO_COLOR                            Set non-empty to disable colors
#   TERM=dumb                           Also disables colors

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
# Resolve script directory and library path
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
CRON_PARSER_LIB="${TEAM_DIR}/pm-agent/lib/cron_parser.py"
ROSTER_ENTRIES_PY="${TEAM_DIR}/pgai_agent_kanban/dashboard/roster_entries.py"

# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"
# Source shared pane-geometry query + row-fit-with-marker helpers — the
# same functions show-header.sh's next-fire tile uses, so both next-fire
# homes truncate identically rather than drifting apart.
# shellcheck source=lib/next_fire_viewport.sh
source "${SCRIPT_DIR}/lib/next_fire_viewport.sh"
# Source the shared roster band renderer — the single "one renderer, two
# call sites" home for packing the roster into a columnar band or falling
# back to the vertical list, also used by show-header.sh's window-0 tile.
# shellcheck source=lib/roster_band.sh
source "${SCRIPT_DIR}/lib/roster_band.sh"
# The schedule text every schedule reader parses: the crontab, or on a
# pseudocron host its pseudocron.cfg written as crontab lines.
# shellcheck source=lib/schedule_text.sh
source "${SCRIPT_DIR}/lib/schedule_text.sh"
# Source shared dashboard layout constants (PGAI_ROSTER_BAND_MAX_ROWS,
# PGAI_ROSTER_BAND_SEPARATOR) — single source of truth, never hardcoded
# independently here.
# shellcheck source=../lib/dashboard_constants.sh
source "${SCRIPT_DIR}/../lib/dashboard_constants.sh"
# Source the shared halt-scope helper: dashboard_halt_rows is the status
# bar's own halt reader (one status_line facts call over the same project
# list), so this footer shows every scope the bar shows.
# shellcheck source=lib/halt_scope.sh
source "${SCRIPT_DIR}/lib/halt_scope.sh"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
NO_COLOR_ARG=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT="${2:-$KANBAN_ROOT}"
      shift 2
      ;;
    --no-color)
      NO_COLOR_ARG=true
      shift
      ;;
    *)
      # Unknown arguments silently ignored for forward compatibility
      shift
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Color support (honor NO_COLOR, --no-color, and TERM=dumb)
# ---------------------------------------------------------------------------
USE_COLOR=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]] || [[ "$NO_COLOR_ARG" == "true" ]]; then
  USE_COLOR=false
fi

RESET="$(ansi_code reset)"
BOLD="$(ansi_code bold)"
DIM="$(ansi_code dim)"
CYAN="$(ansi_code cyan)"
RED="$(ansi_code red)"
YELLOW="$(ansi_code yellow)"

# The footer line of a halt state that could not be read.
HALT_UNKNOWN_LINE="$(printf '%s(HALT: unknown \xe2\x80\x94 halt state could not be read)%s' "${RED}" "$RESET")"

# ---------------------------------------------------------------------------
# Print section header
# ---------------------------------------------------------------------------
printf '%s%s%s\n' "${CYAN}${BOLD}" "=== Next Agent Wake (incl. stagger) ===" "$RESET"
printf '\n'

# _schedule_unread_exit <what is missing>: the schedule and the halt state
# cannot be read without it. Say so -- never "manual mode only", which means
# no schedule is installed -- and exit 0 as every render does.
_schedule_unread_exit() {
  printf '%sschedule could not be read (%s)%s\n' "${RED}" "$1" "$RESET"
  printf '\n'
  printf '%s\n' "$HALT_UNKNOWN_LINE"
  exit 0
}

# ---------------------------------------------------------------------------
# Verify python3 is available
# ---------------------------------------------------------------------------
if ! command -v python3 &>/dev/null; then
  _schedule_unread_exit "python3 not found"
fi

# ---------------------------------------------------------------------------
# Verify cron_parser.py library exists
# ---------------------------------------------------------------------------
if [[ ! -f "$CRON_PARSER_LIB" ]]; then
  _schedule_unread_exit "cron_parser.py not found at ${CRON_PARSER_LIB}"
fi

# ---------------------------------------------------------------------------
# Read the schedule: the crontab (none installed reads as empty), or, when it
# schedules no kanban entry and the kanban root has a pseudocron.cfg, that
# schedule (lib/schedule_text.sh).
# ---------------------------------------------------------------------------
CRONTAB_TEXT="$(dashboard_schedule_text "$KANBAN_ROOT" "$CRON_PARSER_LIB")"

# ---------------------------------------------------------------------------
# Capture a single reference timestamp so all per-agent computations in this
# render tick use the same "now".  Passed to the Python script as argv[2].
# ---------------------------------------------------------------------------
NOW_TS="$(date +%s)"

# ---------------------------------------------------------------------------
# Build the roster via the shared renderer's entry fetcher
# (roster_entries.py, invoked by roster_band_fetch_entries in
# lib/roster_band.sh) — the same data path show-header.sh's window-0 tile
# uses, so the two next-fire homes can never disagree about which entries
# exist, their order, or their fire-mark/countdown text. Populates
# ROSTER_BAND_DISPLAY (roster order, pm first) — empty when the crontab
# has no kanban entries.
#
# A pseudocron schedule the bundled scheduler is not running has no next
# wake: one line says so and names the command that starts it, and no
# roster is fetched.
# ---------------------------------------------------------------------------
if dashboard_schedule_stopped_notice "$CRONTAB_TEXT"; then
  ROW_LINES=("$(printf '%s%s%s' "${YELLOW}" "$DASHBOARD_SCHEDULE_STOPPED_NOTICE" "$RESET")")
else
  roster_band_fetch_entries "$ROSTER_ENTRIES_PY" "$CRON_PARSER_LIB" "$CRONTAB_TEXT" "$NOW_TS"

  ROW_LINES=("${ROSTER_BAND_DISPLAY[@]}")
  if [[ "$ROSTER_BAND_READ_FAILED" == "true" ]]; then
    # The roster was not read: never report that as "manual mode only".
    ROW_LINES=("$(printf '%sroster could not be read (roster_entries.py failed)%s' "${RED}" "$RESET")")
  elif [[ ${#ROW_LINES[@]} -eq 0 ]]; then
    ROW_LINES+=("$(printf '%sno cron entries found \xe2\x80\x94 manual mode only%s' "${DIM}" "$RESET")")
  fi
fi

# ---------------------------------------------------------------------------
# HALT footer — one line per halt scope the status bar shows, read by the
# bar's own reader (dashboard_halt_rows): a halted scope says its firings
# will skip work; a draining HALT-AFTER gets its own notice, since firings
# still run until it converts; a failed read says the state is unknown.
# Displayed even when agents are listed. Reserved out of the fit budget
# below (2 header lines always, +1 blank and +1 per footer line when the
# footer will print) so the footer itself is never what pushes a roster row
# off the bottom uncounted.
# ---------------------------------------------------------------------------
HALT_FOOTER_LINES=()
while IFS=$'\t' read -r _halt_state _halt_scope _halt_described; do
  case "$_halt_state" in
    halted)
      if [[ "$_halt_scope" == "GLOBAL" ]]; then
        HALT_FOOTER_LINES+=("$(printf '%s(HALT: on \xe2\x80\x94 firings will skip work)%s' "${RED}" "$RESET")")
      else
        HALT_FOOTER_LINES+=("$(printf '%s(HALT %s: on \xe2\x80\x94 its firings will skip work)%s' \
          "${RED}" "$_halt_scope" "$RESET")")
      fi
      ;;
    draining)
      HALT_FOOTER_LINES+=("$(printf '%s(%s \xe2\x80\x94 draining; firings still run until it converts to HALT)%s' \
        "${YELLOW}" "$(dashboard_halt_row_text draining "$_halt_scope" "$_halt_described")" "$RESET")")
      ;;
    unknown)
      HALT_FOOTER_LINES+=("$HALT_UNKNOWN_LINE")
      ;;
  esac
done < <(dashboard_halt_rows "$KANBAN_ROOT")
unset _halt_state _halt_scope _halt_described

RESERVED_ROWS=2  # "=== ... ===" title + the blank line already printed above
if [[ ${#HALT_FOOTER_LINES[@]} -gt 0 ]]; then
  RESERVED_ROWS=$(( RESERVED_ROWS + 1 + ${#HALT_FOOTER_LINES[@]} ))  # blank + footer lines
fi

PANE_HEIGHT="$(next_fire_pane_height)"
if [[ -n "$PANE_HEIGHT" ]]; then
  BUDGET=$(( PANE_HEIGHT - RESERVED_ROWS ))
  (( BUDGET < 0 )) && BUDGET=0
else
  BUDGET=""
fi

# ---------------------------------------------------------------------------
# Render: the shared roster band renderer packs ROW_LINES into a compact
# columnar band (at most PGAI_ROSTER_BAND_MAX_ROWS rows) when the pane's
# queryable width allows it, or falls back to the vertical one-entry-per-
# line list fitted to BUDGET (the pre-existing height-based fit, unchanged)
# when it does not — see lib/roster_band.sh.
# ---------------------------------------------------------------------------
PANE_WIDTH="$(next_fire_pane_width)"
roster_band_render "$PANE_WIDTH" "$PGAI_ROSTER_BAND_MAX_ROWS" \
  "$PGAI_ROSTER_BAND_SEPARATOR" "$BUDGET" "${ROW_LINES[@]}"

if [[ ${#HALT_FOOTER_LINES[@]} -gt 0 ]]; then
  printf '\n'
  printf '%s\n' "${HALT_FOOTER_LINES[@]}"
fi
