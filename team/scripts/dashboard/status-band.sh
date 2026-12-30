#!/usr/bin/env bash
# status-band.sh
# Per-agent status band for the schedule window: one row per roster agent
# answering what that lane last did, when it last fired, and when it fires
# next -- so an operator reads a short verdict instead of a raw log tail.
#
# The roster (which agents exist, and their NEXT countdown/label) comes
# from the exact same data path the roster band renderer uses
# (team/pgai_agent_kanban/dashboard/roster_entries.py, fetched through
# lib/roster_band.sh's roster_band_fetch_entries) -- never a hardcoded
# agent tuple, and never a second copy of the NEXT computation: this
# script strips the leading "<AGENT> " token off the SAME display text
# roster_band_fetch_entries produces, so a row's NEXT column is always
# byte-identical to what the roster band shows for that agent under an
# identical crontab and clock. The schedule is the crontab, or, when it
# schedules no kanban entry and the kanban root has a pseudocron.cfg, that
# pseudocron schedule (lib/schedule_text.sh). With that pseudocron schedule
# and the bundled scheduler not running, every row stays and NEXT reads
# "not running".
#
# LAST FIRED and LAST RESULT are read from the agent's own cron log
# ($KANBAN_ROOT/logs/cron-<agent>.log, lower-cased -- the same log
# cron-tail.sh tails and event-band.sh merges). LAST RESULT is distilled
# from the wake's own terminal "done: completed=N ... reason=\"...\""
# line (team/scripts/lib/wake_driver.sh), from the firing line
# team/scripts/wake-batch.sh ends the same way when it starts no batch
# ("wake-batch(<agent>): done: completed=0 reason=\"...\""), or, when the
# wake never reached either line this firing, the line that explains why:
#   - "completed <N>"       -- done: completed=<N> with N >= 1
#   - "idle (no BACKLOG)"   -- done: completed=0, reason "no more BACKLOG
#                              tasks"
#   - "idle (unchanged)"    -- done: completed=0, reason "nothing changed
#                              since the last idle pass..." (a firing that
#                              skipped every project for its idle stamp);
#                              these two are the only reasons read as idle
#   - "HALT skip"           -- a HALT (or per-project HALT) skip line, or a
#                              done: completed=0 whose reason names HALT:
#                              "HALT flag detected at ...", "per-project
#                              HALT flag detected at ...", or the firing
#                              line's "HALT present at ..."
#   - "contended"           -- "repo lock held by ... deferring for an
#                              end-of-iteration retry" (no done: line this
#                              firing -- the lock holder pre-empted it), or
#                              a done: completed=0 whose reason is a held lock
#   - another done: completed=0 reason renders a short fixed label for each
#     known wake stop reason ("provider paused", "stop file", ...) and the
#     reason text itself, trimmed to the column, for an unknown one.
#   - "stop file"           -- also a "stop file present at ..." line of its
#                              own (team/scripts/lib/wake_common.sh stopping
#                              the batch, its retry pass, or a lock wait)
#   - a batch that entered no project (its "done: iterated 0 project(s)"
#     line is the newest) reads its own reason, never the previous batch's
#     result: "stop file", "HALT skip", "project disabled" (every project it
#     reached is enabled=false in projects.cfg) or "no project run".
#   - a cleanup run's closing "cleanup: result: <text>" or
#     "cleanup_logs: result: <text>" line (team/scripts/lib/cleanup_result.sh)
#     reads as its <text> -- "nothing to do", "cleaned 12", ... -- trimmed to
#     the column.
# The raw log line is never shown.
#
# The CLEANUP row reads both cleanup jobs' logs -- cron-cleanup.log
# (cleanup.sh) and cron-cleanup-logs.log (cleanup_logs.sh) -- and shows the
# one that fired last; its NEXT column is the roster's, as for every row.
#
# An agent whose cron log does not exist yet (a freshly installed
# schedule entry that has not fired once) renders the literal value
# "no log yet" in both columns rather than being dropped from the band.
# A cron log that exists but cannot be read (a permissions change, a
# damaged disk) renders "unknown" in both columns.
#
# Output shape (default, one line per roster agent):
#   AGENT      LAST FIRED           LAST RESULT          NEXT
#   PM         2026-09-19 02:01:11  idle (no BACKLOG)     :12 (in 0:40)
#   CODER      no log yet           no log yet            :24 (in 1:52)
#   OVERWATCH  2026-09-18 03:30:05  contended             Thu 3am
#
# When neither the crontab nor a pseudocron.cfg resolves a roster agent:
#   AGENT      LAST FIRED           LAST RESULT           NEXT
#   no roster agents found — manual mode only
#
# When roster_entries.py fails (exits non-zero), the schedule was not read
# and the band says so instead of "manual mode only":
#   schedule unknown — roster could not be read (roster_entries.py failed)
#
# Usage:
#   status-band.sh [--kanban-root <path>] [--no-color]
#
# Options:
#   --kanban-root <path>   Override the kanban root (default:
#                          PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
#   --no-color             Disable ANSI color output
#   -h, --help             Show this help and exit
#
# Log path pattern read per agent:
#   $KANBAN_ROOT/logs/cron-<agent>.log
#   (CLEANUP also reads $KANBAN_ROOT/logs/cron-cleanup-logs.log)
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root directory
#   PGAI_CRONTAB_CMD             — command run as "<cmd> -l" to read the
#                                  crontab; unset or empty means 'crontab'
#   NO_COLOR                     — set to any non-empty value to disable color
#   TERM=dumb                    — also disables color
#
# Runs standalone outside tmux: prints the current band once to stdout and
# exits 0 (no polling, no tail -F). A hosting pane re-renders it by
# re-invoking this script on its own refresh cadence, the same pattern
# every other renderer in this directory uses.

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
CRON_PARSER_LIB="${TEAM_DIR}/pm-agent/lib/cron_parser.py"
ROSTER_ENTRIES_PY="${TEAM_DIR}/pgai_agent_kanban/dashboard/roster_entries.py"

# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=../lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"

# Source the shared roster fetcher -- the SAME data path the roster band
# renderer uses (roster_entries.py, invoked via roster_band_fetch_entries)
# so this band's agent list and NEXT text can never disagree with the
# roster band's own. Only roster_band_fetch_entries is called here; the
# packing/rendering half of this library (roster_band_pack/render, which
# needs next_fire_viewport.sh) is not used -- the status band always
# renders one row per agent, never a packed multi-entry line.
# shellcheck source=lib/roster_band.sh
source "${SCRIPT_DIR}/lib/roster_band.sh"
# The schedule text every schedule reader parses: the crontab, or on a
# pseudocron host its pseudocron.cfg written as crontab lines.
# shellcheck source=lib/schedule_text.sh
source "${SCRIPT_DIR}/lib/schedule_text.sh"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT_OVERRIDE=""
NO_COLOR_ARG=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT_OVERRIDE="${2:-}"
      shift 2
      ;;
    --no-color)
      NO_COLOR_ARG=true
      shift
      ;;
    *)
      # Unknown arguments silently ignored for forward compatibility,
      # consistent with the sibling dashboard renderers.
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
LOG_DIR="${KANBAN_ROOT}/logs"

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

# ---------------------------------------------------------------------------
# Column widths -- fixed so rows line up; AGENT and LAST RESULT are sized
# for the longest known token/verdict, LAST FIRED for the fixed
# "YYYY-MM-DD HH:MM:SS" shape, NEXT is left unpadded (last column).
# ---------------------------------------------------------------------------
_COL_AGENT_W=10
_COL_FIRED_W=19
_COL_RESULT_W=18

_status_band_row() {
  local agent="$1" fired="$2" result="$3" next="$4"
  printf '%-*s %-*s %-*s %s\n' \
    "$_COL_AGENT_W" "$agent" \
    "$_COL_FIRED_W" "$fired" \
    "$_COL_RESULT_W" "$result" \
    "$next"
}

# ---------------------------------------------------------------------------
# _status_band_reason_label <reason>
#
# Sets STATUS_BAND_LAST_RESULT for a "done: completed=0" line from its
# reason="..." text, matched against the wake's own stop-reason strings
# (team/scripts/lib/wake_driver.sh, wake_driver_idle.sh, wake_project.sh)
# and the firing line's (team/scripts/wake-batch.sh: "HALT present at
# ...", "nothing changed since the last idle pass..."). Every pattern is
# anchored at the reason's own leading text, so a word inside a reason's
# arguments -- a stop-file path holding "HALT", say, or a project skipped
# for its HALT named after an idle skip -- never changes its label. Only
# "no more BACKLOG tasks" and "nothing changed since the last idle pass"
# read as idle; an unrecognised reason is shown as its own text, trimmed to
# the column, and an empty one as "completed 0".
# ---------------------------------------------------------------------------
_status_band_reason_label() {
  local reason="$1"
  case "$reason" in
    "no more BACKLOG tasks in "*" queue") STATUS_BAND_LAST_RESULT="idle (no BACKLOG)" ;;
    "nothing changed since the last idle pass"*) STATUS_BAND_LAST_RESULT="idle (unchanged)" ;;
    "HALT flag detected at "* | "HALT_OVERWATCH flag detected at "* | "per-project HALT flag detected at "*)
                                          STATUS_BAND_LAST_RESULT="HALT skip" ;;
    "HALT present at "*)                  STATUS_BAND_LAST_RESULT="HALT skip" ;;
    "provider "*" paused at its usage limit"*) STATUS_BAND_LAST_RESULT="provider paused" ;;
    "provider CLI refused"*)              STATUS_BAND_LAST_RESULT="provider refused" ;;
    "repo lock held "*)                   STATUS_BAND_LAST_RESULT="contended" ;;
    "chain lost repo lock ownership"*)    STATUS_BAND_LAST_RESULT="lost repo lock" ;;
    "blocked tasks need human attention"*) STATUS_BAND_LAST_RESULT="blocked (human)" ;;
    "stop file present"*)                 STATUS_BAND_LAST_RESULT="stop file" ;;
    "reached MAX_TASKS_PER_WAKE"*)        STATUS_BAND_LAST_RESULT="task cap" ;;
    "reached MAX_RUNTIME_SECONDS"*)       STATUS_BAND_LAST_RESULT="batch time cap" ;;
    "reached MAX_PROJECT_SECONDS"*)       STATUS_BAND_LAST_RESULT="project time cap" ;;
    "task ended in BLOCKED state"*)       STATUS_BAND_LAST_RESULT="task BLOCKED" ;;
    "unexpected exit code "*)             STATUS_BAND_LAST_RESULT="unexpected exit" ;;
    "")                                   STATUS_BAND_LAST_RESULT="completed 0" ;;
    *)
      if (( ${#reason} > _COL_RESULT_W )); then
        reason="${reason:0:_COL_RESULT_W-3}..."
      fi
      STATUS_BAND_LAST_RESULT="$reason"
      ;;
  esac
}

# ---------------------------------------------------------------------------
# _status_band_distill <log_file>
#
# Populates STATUS_BAND_LAST_FIRED and STATUS_BAND_LAST_RESULT from the
# tail of <log_file> (the most recent activity), never printing anything.
#
# LAST FIRED is the timestamp of the most recent line carrying a
# parseable leading "[ISO8601] " prefix (team/scripts/lib/wake_bootstrap.sh's
# log() function) -- the log's own last heartbeat, formatted
# "YYYY-MM-DD HH:MM:SS".
#
# LAST RESULT is distilled by scanning from the end of the file for the
# first line matching one of five shapes, in the order encountered (a
# real wake log only ever ends in one of them for a given firing):
#   1. a lock-contention deferral line               -> "contended"
#   2. a HALT / per-project-HALT skip line            -> "HALT skip"
#   3. the wake's own "done: completed=N ... reason=" line, or the
#      wake-batch.sh firing line of a firing that started no batch, which
#      ends the same way (a minute with no batch log file still has one)
#        N >= 1                                       -> "completed N"
#        N == 0                                       -> the reason's label
#          (_status_band_reason_label above)
#   4. a "stop file present at ..." line              -> "stop file"
#   5. a cleanup run's "cleanup: result: <text>" or
#      "cleanup_logs: result: <text>" line             -> <text>, trimmed
#
# A batch's own last line is "done: iterated N project(s)". When the newest
# one reads N == 0 the batch entered no project, so no line before it
# belongs to that batch's result except its reason: the scan goes on for a
# stop-file or HALT line (shapes 4 and 2) and counts disabled-project skip
# lines ("project <name>: disabled in projects.cfg ...") until it reaches
# the line that closed an earlier batch or firing (another "done:" line).
# There it stops: "project disabled" when a disabled skip was seen, else
# "no project run" -- never the earlier batch's result.
#
# Scan window is capped to the log's last 5000 lines so a years-old,
# ever-appended cron log never makes a render tick slow.
#
# The scan is one awk pass (_STATUS_BAND_SCAN_AWK below) over
# `tail -n 5000 | tac`: bash never loops over a log line, so a pass costs
# the same whether the window ends in a result line or holds none. awk
# runs in the caller's locale, as the bash matching it replaces did, and
# hands back the timestamp, the result's kind and its raw text; the labels
# and the trim to the column are made here, in bash, exactly as before.
#
# Both outputs default to "no log yet" when <log_file> does not exist,
# "unknown" when it exists and the tail of it cannot be read, and
# "no data yet" / "no result yet" when it was read but no matching line was
# found within the scan window (e.g. a firing still in progress, or a log
# that predates the timestamped log() convention) -- never blank, and
# never a raw log line.
# ---------------------------------------------------------------------------

# The backward scan over one log's window, newest line first. It prints
# four lines: LAST FIRED ("YYYY-MM-DD HH:MM:SS", or empty for none), the
# result's kind, its text, and a closing "." that keeps an empty text line
# from being stripped by the command substitution. The kinds:
#   (empty)  no result line in the window
#   label    the text is the verdict as shown ("contended", "completed 3")
#   reason   the text is a done: completed=0 line's reason, for
#            _status_band_reason_label
#   cleanup  the text is a cleanup run's result text, for the column trim
#   unread   the log could not be read; the timestamp and text are empty
#
# The caller appends one unterminated line to the window, and the scan
# reads every line but the last: a window whose final line has no newline
# (a log of one line not yet terminated) is then skipped exactly as a
# `read` loop skips it, without an awk extension to tell the two apart.
# That appended line reads "!" when the tail of the log could not be read,
# and the scan then reports the kind "unread" with no timestamp.
#
# A "done: completed=N ... reason=\"...\"" line's count is the digits after
# the line's first "done: completed=", and its reason is the text inside the
# last reason="..." that has a closing quote -- the captures a POSIX regex
# match of 'done: completed=([0-9]+).*reason="([^"]*)"' gives, taken with
# index() so no awk extension is needed. A cleanup line's text is what
# follows "result:" and its spaces, less trailing spaces, as a POSIX capture
# of 'result:[[:space:]]*(.*[^[:space:]])[[:space:]]*$' gives.
_STATUS_BAND_SCAN_AWK='
function settle(kind, text) {
  result_kind = kind
  result_text = text
}
function done_line(line,    head, count, rest, from, at, after, quote, reason) {
  match(line, /done: completed=[0-9]+/)
  head = length("done: completed=")
  count = substr(line, RSTART + head, RLENGTH - head)
  if (count ~ /^0*[1-9][0-9]*$/) {
    settle("label", "completed " count)
    return
  }
  rest = substr(line, RSTART + RLENGTH)
  reason = ""
  from = 1
  while ((at = index(substr(rest, from), "reason=\"")) > 0) {
    after = substr(rest, from + at - 1 + length("reason=\""))
    quote = index(after, "\"")
    if (quote > 0) reason = substr(after, 1, quote - 1)
    from = from + at
  }
  settle("reason", reason)
}
function scan(line,    text) {
  if (line == "") return
  if (fired == "" && line ~ /^\[[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9][^]]*\]/)
    fired = substr(line, 2, 10) " " substr(line, 13, 8)
  if (result_kind != "") return
  if (zero_batch) {
    # Inside the newest batch, one that entered no project: only its own
    # reason counts, and an earlier batch closing line ends the search.
    if (line ~ /done: /) settle("label", disabled ? "project disabled" : "no project run")
    else if (line ~ /HALT[-_A-Za-z]* flag detected/ || line ~ /per-project HALT present/) settle("label", "HALT skip")
    else if (line ~ /stop file present at /) settle("label", "stop file")
    else if (line ~ /: disabled in projects\.cfg/) disabled = 1
  } else if (line ~ /^\[[^]]*\][[:space:]]+cleanup(_logs)?:[[:space:]]+result:[[:space:]]*.*[^[:space:]][[:space:]]*$/) {
    text = line
    sub(/^\[[^]]*\][[:space:]]+cleanup(_logs)?:[[:space:]]+result:[[:space:]]*/, "", text)
    sub(/[[:space:]]+$/, "", text)
    settle("cleanup", text)
  } else if (line ~ /done: iterated 0+ project/) zero_batch = 1
  else if (line ~ /repo lock held by.*deferring for an end-of-iteration retry/) settle("label", "contended")
  else if (line ~ /HALT[-_A-Za-z]* flag detected/ || line ~ /per-project HALT present/) settle("label", "HALT skip")
  else if (line ~ /done: completed=[0-9]+.*reason="[^"]*"/) done_line(line)
  else if (line ~ /stop file present at /) settle("label", "stop file")
}
NR > 1 && (fired == "" || result_kind == "") { scan(held) }
{ held = $0 }
END {
  # A batch that entered no project, scanned back to the window start
  # without meeting an earlier closing line, still reads as its own reason.
  if (result_kind == "" && zero_batch) settle("label", disabled ? "project disabled" : "no project run")
  if (held == "!") {
    fired = ""
    settle("unread", "")
  }
  print fired
  print result_kind
  print result_text
  print "."
}
'

_status_band_distill() {
  local log_file="$1"
  STATUS_BAND_LAST_FIRED="no log yet"
  STATUS_BAND_LAST_RESULT="no log yet"

  [[ -f "$log_file" ]] || return 0

  STATUS_BAND_LAST_FIRED="no data yet"
  STATUS_BAND_LAST_RESULT="no result yet"

  # A command substitution, not a process substitution: bash waits for
  # every process of the pipeline before going on, so none outlives the
  # renderer to be left for PID 1 to reap (one zombie per render under a
  # PID 1 that never reaps). awk reads its input to the end, so tac is
  # never cut off mid-write. A tail that fails (a permissions change under
  # the pane, a read error on a damaged disk) ends the window with "!", not
  # "x", and the scan reports it as unread: an unread log is never shown as
  # an empty one.
  local _sbd_out _sbd_fields=()
  _sbd_out="$({ if tail -n 5000 "$log_file" 2>/dev/null | tac; then printf 'x'; else printf '\n!'; fi; } \
    | awk "$_STATUS_BAND_SCAN_AWK")" || true
  mapfile -t _sbd_fields <<<"$_sbd_out"
  (( ${#_sbd_fields[@]} >= 4 )) || return 0

  local _sbd_fired="${_sbd_fields[0]}" _sbd_kind="${_sbd_fields[1]}" _sbd_text="${_sbd_fields[2]}"
  [[ -n "$_sbd_fired" ]] && STATUS_BAND_LAST_FIRED="$_sbd_fired"
  case "$_sbd_kind" in
    label)
      STATUS_BAND_LAST_RESULT="$_sbd_text"
      ;;
    reason)
      _status_band_reason_label "$_sbd_text"
      ;;
    cleanup)
      STATUS_BAND_LAST_RESULT="$_sbd_text"
      if (( ${#STATUS_BAND_LAST_RESULT} > _COL_RESULT_W )); then
        STATUS_BAND_LAST_RESULT="${STATUS_BAND_LAST_RESULT:0:_COL_RESULT_W-3}..."
      fi
      ;;
    unread)
      STATUS_BAND_LAST_FIRED="unknown"
      STATUS_BAND_LAST_RESULT="unknown"
      ;;
  esac
  return 0
}

# ---------------------------------------------------------------------------
# _status_band_distill_newer <log_file>
#
# Distils <log_file> as _status_band_distill does and keeps its values in
# STATUS_BAND_LAST_FIRED / STATUS_BAND_LAST_RESULT only when it fired later
# than the log already distilled into them: a timestamp outranks "unknown"
# (a log that could not be read), which outranks "no data yet", which
# outranks "no log yet", and of two timestamps the later wins.
# ---------------------------------------------------------------------------
_status_band_fired_rank() {
  case "$1" in
    "no log yet") printf '0' ;;
    "no data yet") printf '1' ;;
    "unknown") printf '2' ;;
    *) printf '3' ;;
  esac
}

_status_band_distill_newer() {
  local kept_fired="$STATUS_BAND_LAST_FIRED" kept_result="$STATUS_BAND_LAST_RESULT"
  _status_band_distill "$1"
  local kept_rank new_rank
  kept_rank="$(_status_band_fired_rank "$kept_fired")"
  new_rank="$(_status_band_fired_rank "$STATUS_BAND_LAST_FIRED")"
  if (( new_rank < kept_rank )) \
     || { (( new_rank == kept_rank )) && ! [[ "$STATUS_BAND_LAST_FIRED" > "$kept_fired" ]]; }; then
    STATUS_BAND_LAST_FIRED="$kept_fired"
    STATUS_BAND_LAST_RESULT="$kept_result"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# Build the roster via the shared fetcher -- the same data path the roster
# band renderer uses, so agent identity, order, and NEXT text can never
# drift from what that band shows for the same crontab and clock.
# ---------------------------------------------------------------------------
CRONTAB_TEXT="$(dashboard_schedule_text "$KANBAN_ROOT" "$CRON_PARSER_LIB")"
NOW_TS="$(date +%s)"

roster_band_fetch_entries "$ROSTER_ENTRIES_PY" "$CRON_PARSER_LIB" "$CRONTAB_TEXT" "$NOW_TS"
# A pseudocron schedule no scheduler runs has no next run to show.
dashboard_schedule_stopped_notice "$CRONTAB_TEXT" || true

# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------
printf '%s%s%s\n' "${BOLD}" "$(_status_band_row AGENT 'LAST FIRED' 'LAST RESULT' 'NEXT')" "$RESET"

if [[ "$ROSTER_BAND_READ_FAILED" == "true" ]]; then
  # The schedule was not read: never report that as "manual mode only".
  printf 'schedule unknown \xe2\x80\x94 roster could not be read (roster_entries.py failed)\n'
  exit 0
fi
if [[ ${#ROSTER_BAND_AGENTS[@]} -eq 0 ]]; then
  printf '%sno roster agents found \xe2\x80\x94 manual mode only%s\n' "${DIM}" "$RESET"
  exit 0
fi

for _sb_i in "${!ROSTER_BAND_AGENTS[@]}"; do
  _sb_agent="${ROSTER_BAND_AGENTS[$_sb_i]}"
  _sb_display="${ROSTER_BAND_DISPLAY[$_sb_i]}"
  # NEXT is the same display text roster_band_fetch_entries built for this
  # agent, minus its own leading "<AGENT> " token -- never recomputed.
  _sb_next="${_sb_display#"${_sb_agent}" }"
  [[ -n "$DASHBOARD_SCHEDULE_STOPPED_NOTICE" ]] && _sb_next="not running"

  _sb_log_file="${LOG_DIR}/cron-${_sb_agent,,}.log"
  _status_band_distill "$_sb_log_file"
  # The cleanup row covers both cleanup jobs: cleanup_logs.sh logs apart.
  if [[ "${_sb_agent,,}" == "cleanup" ]]; then
    _status_band_distill_newer "${LOG_DIR}/cron-cleanup-logs.log"
  fi

  _status_band_row "$_sb_agent" "$STATUS_BAND_LAST_FIRED" "$STATUS_BAND_LAST_RESULT" "$_sb_next"
done
