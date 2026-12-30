#!/usr/bin/env bash
# team/scripts/lib/wake_queue_snapshot.sh
#
# One queue snapshot per pass: the wake's four scans of an agent backlog
# and the id gate's four malformed-line checks come from one Python start,
# `pgai_agent_kanban.lib.queue_scan snapshot QUEUE TASKS_ROOT ID_PATTERN`
# (its docstring has the sections and their framing), kept while nothing it
# read has changed. Sourced by wake_task_id_gate.sh, so every file that
# loads the gate (wake_task_state.sh, wake_idle_stamp.sh) has it.
#
# Functions
# ---------
#   wake_queue_snapshot_scan VAR SECTION QUEUE TASKS_ROOT
#       SECTION is pending, waiting, blocked or active. Sets VAR to what
#       VAR="$(pp_run_ops pgai_agent_kanban.ops scan_queue QUEUE TASKS_ROOT
#       "$(kanban_task_id_pattern)" LIMIT RULE...)" sets it to, prints that
#       call's stderr, and returns its exit status. LIMIT and RULEs are the
#       section's (_wake_queue_snapshot_section): pending 1 ' B=,BACKLOG';
#       waiting 0 'W=,WAITING,BACKLOG,WORKING' ' []=WAITING'; blocked 0 'B=BLOCKED'; active 0 'A=*'
#       'BW []=DONE,WONT-DO'. Returns 2, naming the four, for any other SECTION.
#   wake_queue_snapshot_malformed VAR QUEUE MARKER_CLASS
#       Sets VAR to what VAR="$(_malformed_queue_entries QUEUE MARKER_CLASS
#       "$(kanban_task_id_pattern)")" sets it to (wake_task_id_gate.sh) and
#       prints that call's stderr; returns 0. MARKER_CLASS ' B', 'W ', 'B'
#       or 'A' is read from the snapshot of QUEUE and ${TASKS_ROOT:-}; any
#       other class makes that call.
#
# When a snapshot is kept
# -----------------------
# Before each snapshot call a stamp file is written by builtin redirection:
# <temp root>/wake-queue-snapshot-<agent>.stamp (PGAI_AGENT_KANBAN_TEMP_DIR,
# AGENT or "wake"), holding a token for this shell and this snapshot. A
# later use with the same working directory, QUEUE, TASKS_ROOT and id
# pattern serves the kept snapshot while the stamp still holds that token,
# before and after the checks, and while QUEUE and the folder of every task
# a non-done queue line names exist and are older than the stamp (bash's
# -ot, strict), as is that folder's status.md when it exists. Anything else
# takes a new snapshot: a missing stamp, queue file or task folder counts as
# changed, so any write (the wake's own or another process's) is seen by the
# next use. The token keeps a snapshot from being served once a subshell or
# another wake rewrote the stamp. With no temp root, a stamp that cannot be
# written, or a queue line bash cannot split as Python does, nothing is
# kept and every use takes a new snapshot. A file rewritten with an older
# modification time than the stamp (cp -p, touch -d) is not seen.
#
# A failed snapshot
# -----------------
# When the call exits non-zero or prints anything but the eight sections in
# order (its own stderr is discarded), each use makes the separate call it
# stands for, so output and exit status are that call's; the failure is
# kept under the rule above, so the snapshot is not retried until something
# it reads changes.
#
# The kept snapshot is plain shell variables (_WQS_*), never exported; a
# snapshot taken in a subshell ($(get_first_pending_task)) ends with it.
#
# Dependencies, from wake_task_id_gate.sh: pp_run_ops (the caller's own, as
# the scans always used), kanban_task_id_pattern (task_ids.sh) and
# _malformed_queue_entries. python3 on PATH.

_WQS_SEQ=0
_WQS_STATE=""
_WQS_KEY=""
_WQS_TOKEN=""
_WQS_STAMP=""
_WQS_RC=0
_WQS_OUT=""
_WQS_FIELDS=()
_WQS_INPUTS=()
_WQS_STATUS_FILES=()

# _wake_queue_snapshot_section <at_var> <rules_var> <section>: set <at_var>
# to the section's place in the snapshot (0-7) and the array <rules_var> to
# the LIMIT and RULEs of its separate call (none for a malformed section).
# Return 1 for a name the snapshot does not hold.
_wake_queue_snapshot_section() {
  local -n _wqs_at_ref="$1" _wqs_rules_ref="$2"
  case "$3" in
    pending) _wqs_at_ref=0 _wqs_rules_ref=(1 ' B=,BACKLOG') ;;
    waiting) _wqs_at_ref=1 _wqs_rules_ref=(0 'W=,WAITING,BACKLOG,WORKING' ' []=WAITING') ;;
    blocked) _wqs_at_ref=2 _wqs_rules_ref=(0 'B=BLOCKED') ;;
    active) _wqs_at_ref=3 _wqs_rules_ref=(0 'A=*' 'BW []=DONE,WONT-DO') ;;
    malformed-pending) _wqs_at_ref=4 _wqs_rules_ref=() ;;
    malformed-waiting) _wqs_at_ref=5 _wqs_rules_ref=() ;;
    malformed-blocked) _wqs_at_ref=6 _wqs_rules_ref=() ;;
    malformed-active) _wqs_at_ref=7 _wqs_rules_ref=() ;;
    *) return 1 ;;
  esac
}

# _wake_queue_snapshot_run <queue> <tasks_root> <id_pattern>: the snapshot
# call's stdout, then its exit status as one more NUL-terminated field.
_wake_queue_snapshot_run() {
  local rc=0
  pp_run_ops pgai_agent_kanban.lib.queue_scan snapshot "$1" "$2" "$3" 2>/dev/null || rc=$?
  printf '%s\0' "$rc"
}

# _wake_queue_snapshot_note_inputs <queue> <tasks_root> <id_pattern>: record
# what the kept snapshot read -- the queue file and the folder of every task
# a non-done line names (_WQS_INPUTS), each folder's status.md
# (_WQS_STATUS_FILES). A line is read as liberally as Python's _QUEUE_LINE_RE
# could match it: the key is the first run of id characters after the first
# "]", checked when it has the canonical shape, and only a marker that is "x"
# skips the line. Return 1 when the queue cannot be read or a line holds a
# separator Python's splitlines splits on and bash does not.
_wake_queue_snapshot_note_inputs() {
  local LC_ALL=C line rest marker key dir
  local separator_re=$'[\v\f\r\x1c\x1d\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]'
  local key_re='^[^A-Za-z0-9]*([A-Za-z0-9_.-]+)'
  _WQS_INPUTS=("$1") _WQS_STATUS_FILES=()
  [[ -f "$1" && -r "$1" ]] || return 1
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ ! "$line" =~ $separator_re ]] || return 1
    [[ "$line" == *"["*"]"* ]] || continue
    rest="${line#*\[}"
    marker="${rest%%\]*}"
    [[ "${marker//[[:space:]]/}" != "x" ]] || continue
    rest="${rest#*\]}"
    [[ "$rest" =~ $key_re ]] || continue
    key="${BASH_REMATCH[1]}"
    [[ "$key" =~ $3 ]] || continue
    dir="${2:+${2%/}/}${key}"
    _WQS_INPUTS+=("$dir") _WQS_STATUS_FILES+=("${dir}/status.md")
  done < "$1" 2>/dev/null
}

# _wake_queue_snapshot_fresh <key>: 0 when the kept snapshot was taken for
# <key> and nothing it read has changed since (this file's header).
_wake_queue_snapshot_fresh() {
  [[ -n "$_WQS_STATE" && -n "$_WQS_TOKEN" && "$1" == "$_WQS_KEY" ]] || return 1
  local token="" path
  { IFS= read -r token < "$_WQS_STAMP"; } 2>/dev/null && [[ "$token" == "$_WQS_TOKEN" ]] || return 1
  for path in "${_WQS_INPUTS[@]}"; do
    [[ -e "$path" && "$path" -ot "$_WQS_STAMP" ]] || return 1
  done
  for path in "${_WQS_STATUS_FILES[@]}"; do
    [[ ! -e "$path" || "$path" -ot "$_WQS_STAMP" ]] || return 1
  done
  token=""
  { IFS= read -r token < "$_WQS_STAMP"; } 2>/dev/null && [[ "$token" == "$_WQS_TOKEN" ]]
}

# _wake_queue_snapshot_take <key> <queue> <tasks_root> <id_pattern>: write
# the stamp, take a snapshot and keep it (_WQS_STATE ok) or its failure
# (_WQS_STATE failed).
_wake_queue_snapshot_take() {
  local token dir="${PGAI_AGENT_KANBAN_TEMP_DIR:-}" i ok=true
  local -a fields=() names=(pending waiting blocked active
    malformed-pending malformed-waiting malformed-blocked malformed-active)
  _WQS_SEQ=$((_WQS_SEQ + 1))
  token="${BASHPID}:${_WQS_SEQ}"
  _WQS_KEY="$1" _WQS_STATE="" _WQS_TOKEN="" _WQS_STAMP="" _WQS_FIELDS=()
  if [[ -n "$dir" ]]; then
    _WQS_STAMP="${dir%/}/wake-queue-snapshot-${AGENT:-wake}.stamp"
    { printf '%s\n' "$token" > "$_WQS_STAMP"; } 2>/dev/null && _WQS_TOKEN="$token"
  fi
  mapfile -d '' fields < <(_wake_queue_snapshot_run "$2" "$3" "$4")
  if [[ ${#fields[@]} -eq 33 && "${fields[32]}" == "0" ]]; then
    for i in "${!names[@]}"; do
      [[ "${fields[4 * i]}" == "${names[i]}" && "${fields[4 * i + 1]}" =~ ^[0-9]+$ ]] || ok=false
    done
  else
    ok=false
  fi
  if [[ "$ok" == true ]]; then
    _WQS_STATE=ok _WQS_FIELDS=("${fields[@]:0:32}")
  else
    _WQS_STATE=failed
  fi
  [[ -z "$_WQS_TOKEN" ]] || _wake_queue_snapshot_note_inputs "$2" "$3" "$4" || _WQS_TOKEN=""
}

# _wake_queue_snapshot_use <queue> <tasks_root> <id_pattern> <at>: serve
# section <at> of a fresh snapshot -- its stderr printed, _WQS_RC and _WQS_OUT
# (trailing newlines dropped, as $(...) drops them) set -- or return 1 when
# the snapshot failed.
_wake_queue_snapshot_use() {
  local key="${PWD}"$'\n'"$1"$'\n'"$2"$'\n'"$3"
  _wake_queue_snapshot_fresh "$key" || _wake_queue_snapshot_take "$key" "$1" "$2" "$3"
  [[ "$_WQS_STATE" == ok ]] || return 1
  [[ -z "${_WQS_FIELDS[4 * $4 + 3]}" ]] || printf '%s' "${_WQS_FIELDS[4 * $4 + 3]}" >&2
  _WQS_RC="${_WQS_FIELDS[4 * $4 + 1]}" _WQS_OUT="${_WQS_FIELDS[4 * $4 + 2]}"
  while [[ "$_WQS_OUT" == *$'\n' ]]; do _WQS_OUT="${_WQS_OUT%$'\n'}"; done
}

wake_queue_snapshot_scan() {
  local _wqs_var="$1" _wqs_queue="$3" _wqs_tasks="$4" _wqs_pattern _wqs_at=0 _wqs_out _wqs_rc=0
  local -a _wqs_rules=()
  if [[ "$2" == malformed-* ]] || ! _wake_queue_snapshot_section _wqs_at _wqs_rules "$2"; then
    echo "wake_queue_snapshot_scan: unknown section '$2'; expected pending, waiting, blocked or active" >&2
    return 2
  fi
  _wqs_pattern="$(kanban_task_id_pattern)"
  if _wake_queue_snapshot_use "$_wqs_queue" "$_wqs_tasks" "$_wqs_pattern" "$_wqs_at"; then
    printf -v "$_wqs_var" '%s' "$_WQS_OUT"
    return "$_WQS_RC"
  fi
  _wqs_out="$(pp_run_ops pgai_agent_kanban.ops scan_queue \
    "$_wqs_queue" "$_wqs_tasks" "$_wqs_pattern" "${_wqs_rules[@]}")" || _wqs_rc=$?
  printf -v "$_wqs_var" '%s' "$_wqs_out"
  return "$_wqs_rc"
}

wake_queue_snapshot_malformed() {
  local _wqs_var="$1" _wqs_queue="$2" _wqs_pattern _wqs_at=-1 _wqs_section=""
  local -a _wqs_rules=()
  case "$3" in
    ' B') _wqs_section=malformed-pending ;;
    'W ') _wqs_section=malformed-waiting ;;
    'B') _wqs_section=malformed-blocked ;;
    'A') _wqs_section=malformed-active ;;
  esac
  _wqs_pattern="$(kanban_task_id_pattern)"
  if [[ -n "$_wqs_section" ]] && _wake_queue_snapshot_section _wqs_at _wqs_rules "$_wqs_section" \
    && _wake_queue_snapshot_use "$_wqs_queue" "${TASKS_ROOT:-}" "$_wqs_pattern" "$_wqs_at"; then
    printf -v "$_wqs_var" '%s' "$_WQS_OUT"
    return 0
  fi
  printf -v "$_wqs_var" '%s' "$(_malformed_queue_entries "$_wqs_queue" "$3" "$_wqs_pattern")"
  return 0
}
