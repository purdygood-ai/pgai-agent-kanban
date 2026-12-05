#!/usr/bin/env bash
# team/scripts/lib/wake_done_linger.sh
#
# The wake's bound on a provider session that outlives its task: once the
# task's ## State is DONE or WONT-DO and the provider is still running
# [wake] done_linger_seconds later, the per-task watchdog in
# wake_driver_invoke.sh stops the provider's process group the way its
# deadline does. A session left running by a stray tool call (a command
# waiting on input that never comes) would otherwise hold the project's
# repo lock, and so the whole lane, until max_task_seconds. The stop is not
# a failure: the task keeps the state the agent wrote, and finalize counts
# no retry and no zero-progress cycle for it.
#
# Sourced by wake_task_budget.sh, which every stage and harness that runs
# the watchdog block loads first. Kept in its own file so the invoke stage
# stays under the engine-size line ceiling (team/scripts/lint_engine_size_dupe.py).
#
# The linger record
# -----------------
# While a terminal task's session is still running, the wake keeps
# <task dir>/logs/done-linger.txt, one key=value per line:
#
#   state=<DONE|WONT-DO>
#   reached_at=<epoch second the wake first read that state>
#   stop_at=<epoch second the wake stops the session>
#
# pgai_agent_kanban.ops.verdict reads it so why.sh and GET /verdicts report
# the lane RUNNING, naming the task and when the wake will stop its session.
# The wake removes it when the session ends, by itself or by the stop; one a
# killed wake leaves behind is ignored by the verdict once stop_at is well
# past (DONE_LINGER_RECORD_SLACK_SECONDS there).
#
# Public entry points
# -------------------
#   wd_configured_done_linger_seconds
#       Prints the configured bound in whole seconds: DONE_LINGER_SECONDS
#       when set (load_config exports it from [wake] done_linger_seconds),
#       else config_wake_done_linger_seconds_default (config_loader.sh). A
#       malformed value reads as 0 (the rule off).
#
#   wd_done_linger_arm <status file>
#       Called once, before the watchdog's poll loop. Sets the caller's
#       _wd_linger_* locals (dynamic scope; the caller declares them):
#       _wd_linger_limit (0 when the bound is off or <status file> is blank or
#       missing, which makes every other entry point a no-op), _wd_linger_status,
#       _wd_linger_record, _wd_linger_ref (a stamp file whose mtime is the
#       status file's at its last read, so the state is re-read only after a
#       write), _wd_linger_state and _wd_linger_since (blank while the task
#       is not terminal). Removes a record an earlier dispatch left. Returns 0.
#
#   wd_done_linger_due <now epoch>
#       Called once per poll. Re-reads ## State when the status file changed
#       since the last read; on the first terminal read stamps
#       _wd_linger_since with <now epoch>, writes the linger record and logs
#       one line; a state that leaves DONE/WONT-DO clears both. Returns 0
#       when the task has been terminal for at least _wd_linger_limit seconds
#       (stop the session now), 1 otherwise.
#
#   wd_done_linger_log_stop <pgid> <now epoch>
#       Logs the one line that names the stop: the task, its state, the
#       seconds since the wake read it, the bound and the process group.
#
#   wd_done_linger_disarm
#       Removes the linger record and the stamp file. Called once the
#       provider's group has been waited for. Returns 0.
#
# Dependencies: log() (wake_bootstrap.sh, or the harness's), read_md_field
# (md_field.sh, sourced below when the caller has not), pgai_mktemp
# (temp.sh; without it the state is re-read on every poll),
# config_wake_done_linger_seconds_default (config_loader.sh, which
# wake_task_budget.sh loads), task_id (dynamic scope, for the log lines).

_WAKE_DONE_LINGER_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_DONE_LINGER_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_DONE_LINGER_LIB_DIR="."
# shellcheck source=md_field.sh
declare -F read_md_field >/dev/null || source "${_WAKE_DONE_LINGER_LIB_DIR}/md_field.sh"
unset _WAKE_DONE_LINGER_LIB_DIR

wd_configured_done_linger_seconds() {
  local _v="${DONE_LINGER_SECONDS:-}"
  if [[ -z "$_v" ]]; then
    _v="$(config_wake_done_linger_seconds_default 2>/dev/null)" || _v=""
  fi
  _v="${_v//[[:space:]]/}"
  if [[ "$_v" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "$_v"
  else
    printf '0\n'
  fi
}

wd_done_linger_arm() {
  _wd_linger_status="${1:-}" _wd_linger_record="" _wd_linger_ref="" _wd_linger_state="" _wd_linger_since=""
  _wd_linger_limit=0
  [[ -n "$_wd_linger_status" && -f "$_wd_linger_status" ]] || return 0
  _wd_linger_limit="$(wd_configured_done_linger_seconds)"
  (( _wd_linger_limit > 0 )) || return 0
  local _dir="${_wd_linger_status%/*}"
  [[ "$_dir" != "$_wd_linger_status" ]] || _dir="."
  _wd_linger_record="${_dir}/logs/done-linger.txt"
  rm -f "$_wd_linger_record" 2>/dev/null || true
  if declare -F pgai_mktemp >/dev/null; then
    _wd_linger_ref="$(pgai_mktemp done_linger_stamp 2>/dev/null)" || _wd_linger_ref=""
    # An epoch-0 stamp: the first poll always reads the state.
    [[ -z "$_wd_linger_ref" ]] || touch -d @0 "$_wd_linger_ref" 2>/dev/null || _wd_linger_ref=""
  fi
  return 0
}

# _wd_done_linger_read_state: the status file's ## State, upper-cased; blank when unreadable.
_wd_done_linger_read_state() {
  local _state
  _state="$(read_md_field --drop-comments "$_wd_linger_status" State 2>/dev/null)" || _state=""
  _state="${_state%%$'\n'*}"
  _state="${_state//[[:space:]]/}"
  printf '%s\n' "${_state^^}"
}

# _wd_done_linger_write_record: the linger record, written whole through a rename.
_wd_done_linger_write_record() {
  local _tmp="${_wd_linger_record}.tmp.$$"
  mkdir -p "${_wd_linger_record%/*}" 2>/dev/null || true
  if printf 'state=%s\nreached_at=%s\nstop_at=%s\n' "$_wd_linger_state" "$_wd_linger_since" \
      "$(( _wd_linger_since + _wd_linger_limit ))" > "$_tmp" 2>/dev/null; then
    mv -f "$_tmp" "$_wd_linger_record" 2>/dev/null || rm -f "$_tmp" 2>/dev/null
  fi
  return 0
}

wd_done_linger_due() {
  (( ${_wd_linger_limit:-0} > 0 )) || return 1
  local _now="${1:-0}"
  if [[ -z "$_wd_linger_ref" || "$_wd_linger_status" -nt "$_wd_linger_ref" ]]; then
    # Stamp before reading: a write that lands during the read leaves the
    # file newer than the stamp, so the next poll reads it again.
    [[ -z "$_wd_linger_ref" ]] || touch -r "$_wd_linger_status" "$_wd_linger_ref" 2>/dev/null || true
    local _state
    _state="$(_wd_done_linger_read_state)"
    if [[ "$_state" == "DONE" || "$_state" == "WONT-DO" ]]; then
      if [[ -z "$_wd_linger_since" || "$_state" != "$_wd_linger_state" ]]; then
        [[ -n "$_wd_linger_since" ]] || _wd_linger_since="$_now"
        _wd_linger_state="$_state"
        _wd_done_linger_write_record
        log "task ${task_id:-}: ${_state} read while its provider session is still running; the wake stops the session if it has not exited ${_wd_linger_limit}s after that (done_linger_seconds)"
      fi
    elif [[ -n "$_wd_linger_since" ]]; then
      _wd_linger_since="" _wd_linger_state=""
      rm -f "$_wd_linger_record" 2>/dev/null || true
    fi
  fi
  [[ -n "$_wd_linger_since" ]] && (( _now - _wd_linger_since >= _wd_linger_limit ))
}

wd_done_linger_log_stop() {
  local _pg="${1:-}" _now="${2:-0}"
  log "task ${task_id:-}: still running $(( _now - _wd_linger_since ))s after the task reached ${_wd_linger_state} (done_linger_seconds=${_wd_linger_limit}); sending SIGTERM to provider process group ${_pg}; the task keeps its ${_wd_linger_state} state"
}

wd_done_linger_disarm() {
  [[ -z "${_wd_linger_record:-}" ]] || rm -f "$_wd_linger_record" 2>/dev/null || true
  [[ -z "${_wd_linger_ref:-}" ]] || rm -f "$_wd_linger_ref" 2>/dev/null || true
  _wd_linger_since=""
  return 0
}
