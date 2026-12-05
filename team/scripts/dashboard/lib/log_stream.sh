#!/usr/bin/env bash
# log_stream.sh — line stamps and the hidden-pane mark for the dashboard's
# merged log streams (dashboard/logs.sh and dashboard/debug-logs.sh).
#
# A stream pane's whole process group is stopped while its window is hidden
# and continued when it is shown (lib/cadence.sh). On resume `tail -F`
# delivers everything appended meanwhile, and the tagging awk would stamp
# each of those lines with the time it is displayed. To tell old from new,
# the stream marks the resume: a ticker appends an empty line to a
# heartbeat file every LOG_STREAM_HEARTBEAT_SECONDS while the group runs,
# `tail -F` follows that file with the logs, and the awk program notes the
# time of every input it reads. A gap of LOG_STREAM_HIDDEN_AFTER_SECONDS or
# more between two inputs can only mean the group was stopped, so the
# first input after it is preceded by one line naming the hidden span:
#
#   --- pane hidden 03:12:04 to 09:00:01 (5h 48m); lines written meanwhile follow ---
#
# The span starts at the last input before the stop, so it may begin up to
# one heartbeat early. Lines after the mark carry the time they are shown,
# as every line does. A pane that is never stopped never shows the mark:
# the heartbeat lines are blank and its file header is skipped, so its
# output is what it was without them. Without a heartbeat (the file or the
# timer cannot be made) no gap is measured and no mark is shown.
#
# No process starts per line. Times come from awk's own systime() and
# strftime() where this awk has both (gawk, mawk, busybox); otherwise the
# current second is read with POSIX srand() (which returns the previous
# seed, itself the time of day) and `date` runs at most once per second for
# the stamp, plus twice per mark. The ticker waits with bash's own `read -t`
# on a private FIFO, so it starts no process per tick either.
#
# Functions:
#   log_stream_clock_awk
#     Prints the awk functions a tagging program puts ahead of its own text:
#       pane_ts()           the current time, HH:MM:SS (the line stamp)
#       pane_note_input()   call first for every input record; prints the
#                           hidden-pane mark when the gap since the previous
#                           input reaches hidden_after seconds
#     The program reads these awk variables (pass them with -v):
#       heartbeat_file  the heartbeat path, "" when there is none (no gap
#                       is then measured); skip its "==> <path> <==" header
#       hidden_after    LOG_STREAM_HIDDEN_AFTER_SECONDS
#       use_color, c_dim, c_reset   the mark is dim when use_color is "true"
#
#   log_stream_heartbeat_start <file>
#     Creates <file> empty and starts the background ticker that appends an
#     empty line to it every LOG_STREAM_HEARTBEAT_SECONDS until the calling
#     shell exits or log_stream_heartbeat_stop runs. Sets
#     LOG_STREAM_HEARTBEAT_PID. Returns 1, starting nothing, when <file> is
#     empty or it or its timer FIFO (<file>.timer) cannot be created.
#
#   log_stream_heartbeat_stop
#     Ends the ticker and removes <file> and its FIFO.

# The heartbeat period, and the input gap that marks a stopped stream: more
# than two periods, so a tick that runs late never reads as a stop.
LOG_STREAM_HEARTBEAT_SECONDS=5
LOG_STREAM_HIDDEN_AFTER_SECONDS=12

LOG_STREAM_HEARTBEAT_PID=""
LOG_STREAM_HEARTBEAT_FILE=""

log_stream_clock_awk() {
  if awk 'BEGIN { strftime("%H"); systime() }' >/dev/null 2>&1; then
    cat <<'AWK'
function pane_ts() { return strftime("%H:%M:%S") }
function pane_now() { return systime() }
function pane_clock(t) { return strftime("%H:%M:%S", t) }
AWK
  else
    cat <<'AWK'
function pane_ts(    now, cmd) {
  srand(); now = srand()
  if (now != pane_ts_second) {
    cmd = "date +%H:%M:%S"; cmd | getline pane_ts_value; close(cmd)
    pane_ts_second = now
  }
  return pane_ts_value
}
function pane_now() { srand(); return srand() }
function pane_clock(t,    cmd, value) {
  value = ""
  cmd = "date -d @" t " +%H:%M:%S 2>/dev/null"; cmd | getline value; close(cmd)
  return value
}
AWK
  fi
  cat <<'AWK'
function pane_span(seconds,    h, m) {
  h = int(seconds / 3600); m = int((seconds % 3600) / 60)
  if (h > 0) return h "h " sprintf("%02d", m) "m"
  if (m > 0) return m "m"
  return seconds "s"
}
function pane_note_input(    now, from, to, mark) {
  if (heartbeat_file == "") return
  now = pane_now()
  if (pane_last_input != "" && now - pane_last_input >= hidden_after + 0) {
    from = pane_clock(pane_last_input); to = pane_clock(now)
    if (from != "" && to != "") {
      mark = "--- pane hidden " from " to " to " (" pane_span(now - pane_last_input) "); lines written meanwhile follow ---"
    } else {
      mark = "--- pane hidden for " pane_span(now - pane_last_input) "; lines written meanwhile follow ---"
    }
    if (use_color == "true") {
      printf "%s%s%s\n", c_dim, mark, c_reset
    } else {
      print mark
    }
  }
  pane_last_input = now
}
AWK
}

log_stream_heartbeat_start() {
  local file="${1:-}"
  local seconds="$LOG_STREAM_HEARTBEAT_SECONDS" owner="$$"
  LOG_STREAM_HEARTBEAT_PID=""
  LOG_STREAM_HEARTBEAT_FILE=""
  [[ -n "$file" ]] || return 1
  : >"$file" 2>/dev/null || return 1
  if ! mkfifo "${file}.timer" 2>/dev/null; then
    rm -f "$file"
    return 1
  fi
  LOG_STREAM_HEARTBEAT_FILE="$file"
  (
    # The FIFO is opened for reading and writing, so `read -t` on it never
    # sees data or end-of-file: it returns when the timeout expires.
    # A stopped heartbeat would read as a stopped stream, so a timer that
    # does not time out (the FIFO would not open, or read returns early)
    # falls back to `sleep` rather than ending the ticker.
    _tick_fd=""
    exec {_tick_fd}<>"${file}.timer" || _tick_fd=""
    rm -f "${file}.timer"
    while kill -0 "$owner" 2>/dev/null; do
      if [[ -n "$_tick_fd" ]]; then
        read -r -t "$seconds" -u "$_tick_fd" _
        (($? > 128)) || sleep "$seconds"
      else
        sleep "$seconds"
      fi
      printf '\n' >>"$file" 2>/dev/null || true
    done
  ) </dev/null >/dev/null 2>&1 &
  LOG_STREAM_HEARTBEAT_PID=$!
  return 0
}

log_stream_heartbeat_stop() {
  if [[ -n "$LOG_STREAM_HEARTBEAT_PID" ]]; then
    kill "$LOG_STREAM_HEARTBEAT_PID" 2>/dev/null || true
    wait "$LOG_STREAM_HEARTBEAT_PID" 2>/dev/null || true
    LOG_STREAM_HEARTBEAT_PID=""
  fi
  if [[ -n "$LOG_STREAM_HEARTBEAT_FILE" ]]; then
    rm -f "$LOG_STREAM_HEARTBEAT_FILE" "${LOG_STREAM_HEARTBEAT_FILE}.timer"
    LOG_STREAM_HEARTBEAT_FILE=""
  fi
}
