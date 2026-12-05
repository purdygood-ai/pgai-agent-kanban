#!/usr/bin/env bash
# event-band.sh
# Merged, chronologic, agent-tagged, signal-only event stream for the
# schedule window's event band.
#
# Replaces reading five separate raw cron tails to find the handful of
# lines that actually matter: this renderer reads every agent's
# cron-<agent>.log, classifies each line as SIGNAL or BOILERPLATE via the
# single shared classifier (lib/event_signal_patterns.sh — this script
# carries no pattern list of its own), keeps only today's SIGNAL lines,
# and prints them as one interleaved stream in ascending timestamp order
# regardless of which agent's log a line came from.
#
# The raw, unfiltered per-agent logs are never touched or hidden by this
# script — they remain available exactly as before via the logs window
# and cron-tail.sh for forensics. This is a second, filtered view, not a
# replacement for the raw one.
#
# Output shape (one line per SIGNAL event, oldest first):
#   [<agent> HH:MM:SS] <line text after its own leading timestamp>
#
# A line whose matching pattern declares a collapse identity in
# lib/event_signal_patterns.sh (EVENT_SIGNAL_COLLAPSE_KEYS) folds every
# occurrence sharing that identity across the WHOLE DAY's merged stream —
# every agent, not just consecutive lines — into a single row at its
# first occurrence's position, carrying the total occurrence count and
# that first-seen time:
#   [<agent> HH:MM:SS] <line text> (x<count>, first seen HH:MM:SS)
# A line with no collapse identity always renders exactly once, exactly
# as it does today.
#
# The bare "error: <key>" line for lock_provenance.sh's two dual-channel
# lock narrations (lock.provenance.contended,
# lock.stale_threshold.floor_enforced) is a special case of the above:
# recognized by exact key text, it folds not just with its own repeats
# but with its own immediately-following message:/remedy: lines into ONE
# row per occurrence, keyed by the narration name, and additionally
# carries the distinct set of agents that hit it:
#   [<agent> HH:MM:SS] <key> (x<count>, first seen HH:MM:SS, agents: <a,b,c>)
# Every OTHER dual-channel block (a HALT reason, a gate refusal, ...)
# renders its error:/message:/remedy: lines separately, exactly as
# before -- this fold is scoped to those two literal keys only.
#
# When no agent log carries a SIGNAL line from today:
#   no wake events yet today
#
# Usage:
#   event-band.sh [--kanban-root <path>] [--no-color]
#
# Options:
#   --kanban-root <path>   Override the kanban root (default:
#                          PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
#   --no-color             Disable ANSI color output
#   -h, --help             Show this help and exit
#
# Log path pattern read per agent:
#   $KANBAN_ROOT/logs/cron-<agent>.log
#
# Cost of a pass: each agent's log is read only as its last N lines
# (`tail -n`, the read bound below), so a pass costs the same on a cron
# log of any size. grep, sed and grep keep the signal lines, each untimed
# one led by the time it inherits; one awk pass, a sort and a second awk
# pass turn them into the band. bash never loops over a log line itself,
# and the pass runs in the C locale. Five 20,000-line tails, two thirds
# of them today's signal lines, measured at about three quarters of a
# second of CPU.
#
# Skip on unchanged input: the band depends only on the signal lines and
# the time each untimed one inherits (Step 1 below), today's date, the
# color setting and the renderer's own code, so a pass
# fingerprints those (SHA-256) and keeps its fingerprint and output in
#   <dashboard state folder>/event-band/last-pass
# (lib/state_dir.sh: <kanban root>/logs/dashboard). When the next pass's
# fingerprint matches -- the bounded tails hold the same signal lines,
# whatever boilerplate was appended -- it prints the kept output and does
# no line work at all:
# no awk, no sort. Any new signal line changes the fingerprint, so it is
# always rendered. With no logs/ folder, no sha256sum, or no writable
# state folder every pass renders in full; the output is the same.
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root directory
#   NO_COLOR                     — set to any non-empty value to disable color
#   TERM=dumb                    — also disables color
#   PGAI_DASHBOARD_EVENT_BAND_READ_BOUND_LINES
#     — override the per-agent tail-read bound (default:
#       kanban.cfg [dashboard] event_band_read_bound_lines, or 20000)
#
# Runs standalone outside tmux: prints the current band once to stdout
# and exits 0 (no polling, no tail -F). A hosting pane re-renders it by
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

# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table — see team/scripts/lib/script_common.sh).
# shellcheck source=../lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"

# Source temp-file helpers so the merge scratch file lives under the
# framework temp root, never bare /tmp.
# shellcheck source=../lib/temp.sh
source "${SCRIPT_DIR}/../lib/temp.sh"
# shellcheck source=../lib/exit_trap.sh
source "${SCRIPT_DIR}/../lib/exit_trap.sh"

# Source the single shared signal/boilerplate classifier. Line
# classification is delegated entirely to this library — this script
# defines no pattern list, no grep list, and no regex array of its own.
# shellcheck source=lib/event_signal_patterns.sh
source "${SCRIPT_DIR}/lib/event_signal_patterns.sh"

# Source the dashboard state folder resolver: the last pass's fingerprint
# and output are kept there (see Step 2 below).
# shellcheck source=lib/state_dir.sh
source "${SCRIPT_DIR}/lib/state_dir.sh"

# Source read_ini so the per-agent read bound (below) is an operator
# config value rather than a hardcoded constant -- safe to source
# unconditionally (function definitions only, no top-level side effects).
# shellcheck source=../lib/ini_parser.sh
source "${SCRIPT_DIR}/../lib/ini_parser.sh"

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
declare -A AGENT_COLOR
AGENT_COLOR[pm]="$(ansi_code cyan)"
AGENT_COLOR[coder]="$(ansi_code green)"
AGENT_COLOR[writer]="$(ansi_code yellow)"
AGENT_COLOR[tester]="$(ansi_code blue)"
AGENT_COLOR[cm]="$(ansi_code magenta)"

# The five agents whose cron tails the event band replaces — same roster
# as the schedule window's per-agent columns (cleanup and overwatch fire
# weekly and are not part of this window).
AGENT_ORDER=(pm coder writer tester cm)

# ---------------------------------------------------------------------------
# One pass. Each step below is a single C-level program run over a bounded
# input -- tail, grep, sed, awk, sort -- and bash itself never loops over
# a log line, so a pass costs the same on a cron log of any size.
# ---------------------------------------------------------------------------
TODAY="$(date +%F)"

# READ_BOUND caps each agent's log to its last N lines via `tail -n`,
# which (GNU coreutils) seeks backward from the end of a regular file
# rather than reading it start to finish -- the cost stays O(READ_BOUND),
# never O(file size), so an append-only, never-rotated cron log growing
# for years costs this renderer nothing extra (the pattern status-band.sh
# already uses via its own `tail -n 5000`).
#
# Resolved in the same three-tier order the sibling snapshot cache's TTL
# uses (team/scripts/dashboard/lib/snapshot.sh
# dashboard_snapshot_ttl_seconds): an env override first, for
# tests/operators; kanban.cfg [dashboard] event_band_read_bound_lines
# second; a hardcoded default last, so a fresh install with no config at
# all still renders correctly.
#
# Default sized against production volume, not fixture volume: the five
# live cron-<agent>.log files append roughly 28,000 lines/day between
# them, an average of ~5,600 lines/day per agent. 20,000 gives roughly
# 3.5x headroom over that per-agent average -- enough for one agent's
# day to run far busier than the fleet norm. A 20,000-line tail is a read
# of well under 1 MB against logs already measured in the hundreds of MB,
# and even an all-signal tail is one awk pass over at most 100,000 lines.
READ_BOUND="${PGAI_DASHBOARD_EVENT_BAND_READ_BOUND_LINES:-}"
if [[ -z "$READ_BOUND" ]]; then
  if [[ -f "${KANBAN_ROOT}/kanban.cfg" ]]; then
    READ_BOUND="$(read_ini "${KANBAN_ROOT}/kanban.cfg" dashboard event_band_read_bound_lines 20000 2>/dev/null || echo 20000)"
  else
    READ_BOUND=20000
  fi
fi
if ! [[ "$READ_BOUND" =~ ^[0-9]+$ ]] || (( READ_BOUND <= 0 )); then
  READ_BOUND=20000
fi

# One extended-regex alternation built from the shared pattern array
# (lib/event_signal_patterns.sh) -- never a pattern list of this script's
# own. It is the join of the exact same POSIX-extended-regex fragments
# dashboard_event_signal_is_signal iterates one at a time, so a line
# surviving `grep -E` with it has already matched at least one of them:
# grep's answer IS the classifier's (both speak the same regex dialect;
# none of the fragments carries a top-level `|` of its own for the join to
# mis-group, and the `^`-anchored fragments anchor per-alternative under
# POSIX ERE, exactly as they do standing alone). Nothing after the grep
# classifies a line again.
EVENT_SIGNAL_ERE="$(dashboard_event_signal_ere)"

# Placeholder written to the scratch file's collapse-key column for a
# line with no collapse identity. A capture from EVENT_SIGNAL_COLLAPSE_KEYS
# always starts with its pattern's own literal text (e.g.
# "sweep-census:"), so a bare hyphen never collides with a real identity.
NO_COLLAPSE_KEY="-"

# The library's collapse rules, handed to the line pass below as
# alternating "<signal pattern>" / "<collapse regex>" lines in
# EVENT_SIGNAL_PATTERNS order. Only patterns that declare collapse
# metadata are listed: dashboard_event_signal_collapse_key_var walks the
# patterns in this order and answers from the first one that matches AND
# declares a collapse regex that matches, so a pattern with no metadata
# never decides an identity. Passed through the environment, not `awk -v`,
# because -v processes backslash escapes and would turn the regex `\[`
# into a bracket expression.
EVENT_BAND_COLLAPSE_RULES=""
for _pattern in "${EVENT_SIGNAL_PATTERNS[@]}"; do
  _collapse="${EVENT_SIGNAL_COLLAPSE_KEYS[$_pattern]:-}"
  [[ -n "$_collapse" ]] || continue
  EVENT_BAND_COLLAPSE_RULES+="${_pattern}"$'\n'"${_collapse}"$'\n'
done

# Every program of the pass below -- grep, sed, awk, sort -- runs with
# LC_ALL=C. In a UTF-8 locale grep and awk do multibyte work on every line
# that costs several times the byte-wise work (measured: grep over 100,000
# tail lines about 0.3s of CPU against 0.03s), and none of the pass needs
# it: every pattern and every slice point is ASCII, the identity regex
# returns the same bytes, and the sort keys all share one ASCII shape, so
# byte order is collation order. Answers differ from a UTF-8 locale's in
# two corners only: a byte that is not valid UTF-8 matches `.` here, where
# a UTF-8 grep's `.` would not match it; and a non-ASCII Unicode space is
# not [[:space:]] here, so it is neither stripped after a timestamp's "]"
# nor a separator for the patterns that use the class.
#
# A wake-log line's own timestamp: a leading "[" and the date+time,
# then a "]" somewhere after it (the offset or "Z" between may vary) --
# the same test Step 3 applies. EVENT_BAND_TIME_ERE is the bare form
# Step 1 writes for a time an untimed line inherits: a timestamped line
# cut after its first "]", its stamp with no text after it, which no
# signal pattern matches.
EVENT_BAND_STAMP_ERE='^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}.*\]'
EVENT_BAND_TIME_ERE='^\[[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[^]]*\]$'

# Step 1 -- each agent's bounded tail, reduced to its signal lines, into
# its own file named for the agent (an empty file when the agent has no
# log, which renders exactly as a missing log does: no rows). A signal
# line with no timestamp of its own (a dual-channel error:/message:/
# remedy: block, written bare under the line that logged it) takes the
# time of the nearest timestamped line before it, signal or boilerplate,
# so that time travels with it as a bare time line (that line's own
# "[<date>T<time><offset>]" and nothing after it) written just ahead of
# each run of untimed lines:
#   - grep keeps the signal lines and every timestamped line, so every
#     untimed line left is a signal line;
#   - sed holds the last timestamped line and, before the first untimed
#     line after it, prints it cut after its first "]" -- the cut runs
#     only there, never once per timestamped line;
#   - grep keeps the signal lines and the bare time lines, dropping the
#     boilerplate.
# A time line is written only ahead of an untimed signal line, so
# boilerplate appended after the last signal line leaves the file as it
# was (Step 2). grep exits 1 when a tail has no signal line at all --
# expected, not a failure, so `|| true` keeps it from tripping `set -e`.
SIGNAL_DIR="$(pgai_mktemp_d event-band-signal)"
exit_trap_add 'rm -rf "$SIGNAL_DIR"'
for agent in "${AGENT_ORDER[@]}"; do
  log_file="${LOG_DIR}/cron-${agent}.log"
  if [[ -f "$log_file" ]]; then
    tail -n "$READ_BOUND" "$log_file" \
      | LC_ALL=C grep -E "${EVENT_SIGNAL_ERE}|${EVENT_BAND_STAMP_ERE}" \
      | LC_ALL=C sed -E -e "/${EVENT_BAND_STAMP_ERE}/{" -e 'h' -e 'b' -e '}' \
          -e 'x' -e '/./{' -e 's/\].*/]/' -e 'p' -e 's/.*//' -e '}' -e 'x' \
      | LC_ALL=C grep -E "${EVENT_SIGNAL_ERE}|${EVENT_BAND_TIME_ERE}" > "${SIGNAL_DIR}/${agent}" || true
  else
    : > "${SIGNAL_DIR}/${agent}"
  fi
done

# Step 2 -- skip the line work when nothing it reads has changed. The band
# is a pure function of today's date, the color setting, this script and
# the signal library, and the five signal files above (the signal lines
# and the inherited times written among them), so their SHA-256 digests
# are the pass's fingerprint: tails holding the same signal lines leave it
# the same, whatever boilerplate was appended. The last pass's
# fingerprint and output are kept together in one file,
# <dashboard state folder>/event-band/last-pass (lib/state_dir.sh), replaced
# by rename, so a reader always sees a matching pair. A pass whose
# fingerprint matches the stored one prints the stored output and exits:
# no awk, no sort. Without sha256sum, a logs/ folder, or a writable state
# folder, every pass renders in full -- the output is the same either way.
PASS_FINGERPRINT=""
PASS_STATE_FILE=""
if [[ -d "$LOG_DIR" ]] && command -v sha256sum >/dev/null 2>&1 \
  && _pass_state_dir="$(PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_ROOT" dashboard_state_dir event-band 2>/dev/null)" \
  && _pass_sums="$(sha256sum -- "$(readlink -f "${BASH_SOURCE[0]}")" \
       "${SCRIPT_DIR}/lib/event_signal_patterns.sh" "${AGENT_ORDER[@]/#/${SIGNAL_DIR}/}")"; then
  PASS_STATE_FILE="${_pass_state_dir}/last-pass"
  PASS_FINGERPRINT="event-band pass today=${TODAY} color=${USE_COLOR}"
  while read -r _pass_sum _; do
    PASS_FINGERPRINT+=" ${_pass_sum#\\}"
  done <<< "$_pass_sums"
  if [[ -f "$PASS_STATE_FILE" ]]; then
    # One open for both halves: `read` leaves the descriptor just past the
    # fingerprint line, and cat prints the rest from there.
    {
      _last_fingerprint=""
      IFS= read -r _last_fingerprint || true
      if [[ "$_last_fingerprint" == "$PASS_FINGERPRINT" ]]; then
        cat
        exit 0
      fi
    } < "$PASS_STATE_FILE"
  fi
fi

# Step 3 -- the line work, one awk pass over the five signal files in
# AGENT_ORDER (each preceded by an `agent=<name>` operand). It writes one
# scratch row per surviving line:
#   <sort_key>\t<agent>\t<display_time>\t<collapse_key>\t<show_agents>\t<line text after its own timestamp>
#
# - Timestamp: a wake-log line's own timestamp is a leading "[ISO8601] "
#   prefix (team/scripts/lib/wake_bootstrap.sh's log() function); the
#   date+time is read from it and everything up to the first "]" (offset,
#   "Z") may vary. A line without one -- a dual-channel error:/message:/
#   remedy: continuation line, which the wake log emits bare directly
#   under the line that logged it -- inherits the date+time of the last
#   timestamped line before it in the SAME agent's file: a signal line,
#   or the bare time line Step 1 wrote for the nearest boilerplate one.
#   So it displays the time the event happened and sorts next to the line
#   that logged it. A bare time line sets that date+time and is not a row
#   itself. One with no timestamped line before it in the bounded tail is
#   dropped rather than stamped with "now", which would display a time
#   absent from the input. Only lines dated TODAY are kept.
# - Lock-narration fold: the bare "error:   <key>" line of lock_provenance.
#   sh's two narrations (lock.provenance.contended, lock.stale_threshold.
#   floor_enforced; exact text -- pgai_format_error_contract's house shape)
#   absorbs the message: line right after it and, when that was found, the
#   remedy: line after that, and becomes one row keyed by the narration
#   name with show_agents=1. An error: line whose message: line did not
#   follow it (a block cut by the read bound) is that bare key row alone.
#   Every other dual-channel block renders line by line.
# - Collapse identity: from the library's rules (EVENT_BAND_COLLAPSE_RULES
#   above), computed once per distinct line text and remembered. The
#   identity is what the rule's one capture group captures, found the way
#   POSIX assigns it: the overall leftmost-longest match, then the text
#   before the group as long as possible, then the group as long as
#   possible. NO_COLLAPSE_KEY when no rule applies. Stored escaped
#   (backslash first, then tab) because a literal tab in this column, which
#   is not the last, would shift every column after it; the escaping is
#   bijective, so two distinct identities never merge, and the column only
#   feeds the fold's lookups, never the display.
# - Sort key: date+time plus a zero-padded counter of rows written so far,
#   across every agent, so no two rows share a key: `sort` below has no tie
#   to break and rows of one second land in write order -- each agent in
#   AGENT_ORDER, each agent's own lines in file order -- every time.
#
# Like every program of the pass, it runs with LC_ALL=C (see Step 1).
MERGE_FILE="$(pgai_mktemp event-band)"
SORTED_FILE="$(pgai_mktemp event-band-sorted)"
RENDER_FILE="$(pgai_mktemp event-band-render)"
exit_trap_add 'rm -f "$MERGE_FILE" "$SORTED_FILE" "$RENDER_FILE"'
_ingest_operands=()
for agent in "${AGENT_ORDER[@]}"; do
  _ingest_operands+=("agent=${agent}" "${SIGNAL_DIR}/${agent}")
done
EVENT_BAND_COLLAPSE_RULES="$EVENT_BAND_COLLAPSE_RULES" LC_ALL=C awk \
    -v today="$TODAY" \
    -v no_collapse_key="$NO_COLLAPSE_KEY" '
  # Splits re around its first capture group into G_PRE, G_BODY and
  # G_POST; returns 0 when re has no group. Bracket expressions and
  # backslash escapes are skipped so a "(" inside them is not a group.
  function split_group(re,    n, i, c, depth, start, in_bracket, first, close_at) {
    n = length(re)
    depth = 0
    start = 0
    in_bracket = 0
    for (i = 1; i <= n; i++) {
      c = substr(re, i, 1)
      if (in_bracket) {
        if (c == "[" && substr(re, i + 1, 1) ~ /[:.=]/) {
          close_at = index(substr(re, i + 2), substr(re, i + 1, 1) "]")
          if (close_at > 0) {
            i = i + close_at + 2
            continue
          }
        }
        if (c == "]" && i > first) {
          in_bracket = 0
        }
        continue
      }
      if (c == "\\") {
        i++
        continue
      }
      if (c == "[") {
        in_bracket = 1
        first = i + 1
        if (substr(re, first, 1) == "^") {
          first++
        }
        continue
      }
      if (c == "(") {
        if (start == 0) {
          start = i
        }
        depth++
        continue
      }
      if (c == ")" && start > 0) {
        depth--
        if (depth == 0) {
          G_PRE = substr(re, 1, start - 1)
          G_BODY = substr(re, start + 1, i - start - 1)
          G_POST = substr(re, i + 1)
          return 1
        }
      }
    }
    return 0
  }

  # The text rule r captures from line, or "" when it captures nothing.
  function capture(line, r,    m, len, i, j, found) {
    if (!rule_ok[r] || !match(line, rule_collapse[r])) {
      return ""
    }
    m = substr(line, RSTART, RLENGTH)
    len = length(m)
    found = -1
    for (i = (rule_pre[r] == "" ? 0 : len); i >= 0; i--) {
      if ((rule_pre[r] == "" || substr(m, 1, i) ~ rule_pre_re[r]) && substr(m, i + 1) ~ rule_rest_re[r]) {
        found = i
        break
      }
    }
    if (found < 0) {
      return ""
    }
    for (j = len - found; j >= 0; j--) {
      if (substr(m, found + 1, j) ~ rule_body_re[r] \
          && (rule_post[r] == "" ? found + j == len : substr(m, found + 1 + j) ~ rule_post_re[r])) {
        return substr(m, found + 1, j)
      }
    }
    return ""
  }

  # dashboard_event_signal_collapse_key_var: the first rule whose signal
  # pattern and collapse regex both match line answers.
  function collapse_key(line,    r) {
    for (r = 1; r <= nrules; r++) {
      if (line ~ rule_pattern[r] && line ~ rule_collapse[r]) {
        return capture(line, r)
      }
    }
    return ""
  }

  # Backslash, then tab, written as two-character escapes.
  function escape_key(s,    out, p) {
    out = ""
    while ((p = index(s, "\\")) > 0) {
      out = out substr(s, 1, p - 1) "\\\\"
      s = substr(s, p + 1)
    }
    s = out s
    out = ""
    while ((p = index(s, "\t")) > 0) {
      out = out substr(s, 1, p - 1) "\\t"
      s = substr(s, p + 1)
    }
    return out s
  }

  function emit(date_part, time_part, key, show_agents, rest) {
    printf "%s#%010d\t%s\t%s\t%s\t%s\t%s\n", date_part "T" time_part, seq, file_agent, time_part, key, show_agents, rest
    seq++
  }

  # One agent file, held in lines[1..nlines]: the lock-narration fold
  # looks one and two lines ahead within the same file.
  function flush(    i, line, rest, after, close_at, date_part, time_part, last_date, last_time, key) {
    last_date = ""
    last_time = ""
    for (i = 1; i <= nlines; i++) {
      line = lines[i]
      if (line == "") {
        continue
      }
      date_part = ""
      if (substr(line, 1, 1) == "[" && substr(line, 2, 19) ~ stamp_re) {
        after = substr(line, 21)
        close_at = index(after, "]")
        if (close_at > 0) {
          date_part = substr(line, 2, 10)
          time_part = substr(line, 13, 8)
          rest = substr(after, close_at + 1)
          sub(/^[[:space:]]+/, "", rest)
          last_date = date_part
          last_time = time_part
          # A bare time line (Step 1) carries the time for the untimed
          # lines after it and is not a row of its own.
          if (rest == "") {
            continue
          }
        }
      }
      if (date_part == "") {
        if (last_date == "") {
          continue
        }
        date_part = last_date
        time_part = last_time
        rest = line
      }
      if (date_part != today) {
        continue
      }
      key = ""
      if (rest == "error:   lock.provenance.contended") {
        key = "lock.provenance.contended"
      } else if (rest == "error:   lock.stale_threshold.floor_enforced") {
        key = "lock.stale_threshold.floor_enforced"
      }
      if (key != "") {
        if (i + 1 <= nlines && substr(lines[i + 1], 1, 8) == "message:") {
          i++
          if (i + 1 <= nlines && substr(lines[i + 1], 1, 7) == "remedy:") {
            i++
          }
        }
        emit(date_part, time_part, key, "1", key)
        continue
      }
      if (!(rest in key_cache)) {
        key = collapse_key(line)
        key_cache[rest] = (key == "") ? no_collapse_key : escape_key(key)
      }
      emit(date_part, time_part, key_cache[rest], "0", rest)
    }
    split("", lines)
    nlines = 0
  }

  BEGIN {
    stamp_re = "^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]$"
    nparts = split(ENVIRON["EVENT_BAND_COLLAPSE_RULES"], parts, "\n")
    nrules = 0
    for (p = 1; p + 1 <= nparts; p += 2) {
      if (parts[p] == "" || parts[p + 1] == "") {
        continue
      }
      nrules++
      rule_pattern[nrules] = parts[p]
      rule_collapse[nrules] = parts[p + 1]
      rule_ok[nrules] = split_group(parts[p + 1])
      if (rule_ok[nrules]) {
        rule_pre[nrules] = G_PRE
        rule_post[nrules] = G_POST
        rule_pre_re[nrules] = "^(" G_PRE ")$"
        rule_body_re[nrules] = "^(" G_BODY ")$"
        rule_post_re[nrules] = "^(" G_POST ")$"
        rule_rest_re[nrules] = "^(" G_BODY ")" (G_POST == "" ? "" : "(" G_POST ")") "$"
      }
    }
    seq = 0
    nlines = 0
  }
  FNR == 1 {
    if (nlines > 0) {
      flush()
    }
    file_agent = agent
  }
  {
    lines[++nlines] = $0
  }
  END {
    if (nlines > 0) {
      flush()
    }
  }
' "${_ingest_operands[@]}" > "$MERGE_FILE"

# Step 4 -- sort, then fold and print. Sorted into its own scratch file so
# the fold can know each collapse identity's EVENTUAL whole-day count --
# including occurrences later in the stream -- before it prints that
# identity's first occurrence. The counter suffix in each row's sort key
# (Step 3) makes every key distinct, so this sort never has a tie to
# break: rows land in ascending date+time order, and rows that share a
# date+time -- a timestamped parent and the bare continuation lines that
# inherited its stamp -- land in the order they were written, which is
# their source-file order. -s (stable) costs nothing and is kept as a
# second line of defense should a future change ever produce two equal
# keys.
LC_ALL=C sort -s -t "$(printf '\t')" -k1,1 "$MERGE_FILE" > "$SORTED_FILE"

# One awk pass over SORTED_FILE: it buffers every row, and its END block
# prints each identity's first occurrence with the whole-day count and
# skips the rest. With no row at all it prints the empty state.
#
# Passed in rather than hardcoded so the awk program carries no color
# table, agent roster, or sentinel of its own -- AGENT_COLOR, RESET,
# USE_COLOR, and NO_COLLAPSE_KEY stay declared exactly once, above.
LC_ALL=C awk -F '\t' \
    -v use_color="$USE_COLOR" \
    -v no_collapse_key="$NO_COLLAPSE_KEY" \
    -v reset="$RESET" \
    -v color_pm="${AGENT_COLOR[pm]:-}" \
    -v color_coder="${AGENT_COLOR[coder]:-}" \
    -v color_writer="${AGENT_COLOR[writer]:-}" \
    -v color_tester="${AGENT_COLOR[tester]:-}" \
    -v color_cm="${AGENT_COLOR[cm]:-}" '
  BEGIN {
    color["pm"] = color_pm
    color["coder"] = color_coder
    color["writer"] = color_writer
    color["tester"] = color_tester
    color["cm"] = color_cm
    n = 0
  }
  {
    # Field 6 (rest) is free-form line text and may itself carry a
    # literal tab -- rebuild it from every field past the fifth,
    # mirroring the overflow-into-last-field behavior this
    # row shape was designed around (see the printf that writes it).
    # Field 5 (show_agents) is a fixed "0"/"1" flag, never free-form, so
    # it stays a single field exactly like collapse_key ahead of it.
    agent = $2
    time_part = $3
    collapse_key = $4
    show_agents = $5
    rest = $6
    for (i = 7; i <= NF; i++) {
      rest = rest "\t" $i
    }
    n++
    row_agent[n] = agent
    row_time[n] = time_part
    row_key[n] = collapse_key
    row_show_agents[n] = show_agents
    row_rest[n] = rest
    if (collapse_key != no_collapse_key) {
      count[collapse_key]++
      # Build the distinct-agent list for each collapse identity, in
      # first-seen order (the same order "first seen HH:MM:SS" already
      # reports), regardless of show_agents -- cheap to always track,
      # and only ever read when show_agents=="1" at print time below.
      if (!((collapse_key, agent) in agent_seen)) {
        agent_seen[collapse_key, agent] = 1
        agent_list[collapse_key] = (collapse_key in agent_list) \
          ? agent_list[collapse_key] "," agent \
          : agent
      }
    }
  }
  END {
    if (n == 0) {
      print "no wake events yet today"
      exit
    }
    # Whole-day totals above are complete now that every row has been
    # read once; this second walk is over the in-memory arrays just
    # built, never a second read of SORTED_FILE from disk.
    for (i = 1; i <= n; i++) {
      agent = row_agent[i]
      time_part = row_time[i]
      collapse_key = row_key[i]
      show_agents = row_show_agents[i]
      rest = row_rest[i]
      if (collapse_key != no_collapse_key) {
        if (collapse_key in printed) {
          continue
        }
        printed[collapse_key] = 1
        if (show_agents == "1") {
          display_text = rest " (x" count[collapse_key] ", first seen " time_part ", agents: " agent_list[collapse_key] ")"
        } else {
          display_text = rest " (x" count[collapse_key] ", first seen " time_part ")"
        }
      } else {
        display_text = rest
      }
      if (use_color == "true") {
        printf "%s[%s %s]%s %s\n", color[agent], agent, time_part, reset, display_text
      } else {
        printf "[%s %s] %s\n", agent, time_part, display_text
      }
    }
  }
' "$SORTED_FILE" > "$RENDER_FILE"

# Step 5 -- print the band, then keep it with its fingerprint for the next
# pass (Step 2). Written beside the state file and renamed over it, so a
# pass that is killed, or one that races another, never leaves a
# fingerprint paired with someone else's output.
cat "$RENDER_FILE"
if [[ -n "$PASS_FINGERPRINT" ]]; then
  _pass_next="${PASS_STATE_FILE}.$$"
  exit_trap_add 'rm -f "$_pass_next"'
  if { printf '%s\n' "$PASS_FINGERPRINT"; cat "$RENDER_FILE"; } > "$_pass_next" 2>/dev/null; then
    mv -f -- "$_pass_next" "$PASS_STATE_FILE" 2>/dev/null || true
  fi
fi
