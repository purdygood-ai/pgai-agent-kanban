#!/usr/bin/env bash
# team/scripts/lib/wake_driver_usage_recovery.sh
# Usage-recovery stage of the shared wake pipeline: reads a provider call's
# usage from the CLI's own session records, so a call whose output did not
# parse, or that the per-task watchdog killed, still has its usage and cost
# merged into the task's tokens.json. Sourced by wake_driver_invoke.sh itself
# (self-located, like its other stages), and kept separate so the invoke
# stage stays under the engine-decomposition line ceiling
# (team/scripts/lint_engine_size_dupe.py).
#
# Public entry points
# -------------------
#   wd_call_session_report <session id>
#       Prints the session reader's one-line report for <session id>, with
#       ${SUBAGENT} as the role (pgai_agent_kanban.lib.claude_session_usage;
#       its wrapper, role_agent and other_agents parts fill the call's
#       dispatches entry), and returns 0. Prices from ${KANBAN_ROOT}'s
#       scripts/lib/token_pricing.json when KANBAN_ROOT is set, else from the
#       reader's own default. Returns 1, printing nothing, when the id is
#       blank, the provider is not claude, or the CLI kept no records for the
#       id; the caller narrates what that means for the call.
#   wd_recover_killed_call_usage
#       Called by wd_invoke_task after the per-task watchdog killed the
#       provider's process group. Waits up to KILL_GRACE_SECONDS for the
#       group (${_provider_pgid}) to have no member, then merges one
#       tokens.json entry for every id in the session ids file
#       (${task_log_dir}/dispatch-sessions.txt) that no dispatches entry names
#       yet: the calls a SIGKILL ended before their own capture ran. A call
#       its own capture already merged is never merged again (token_capture
#       unmerged-sessions). A line with an empty id (codex, which learns its
#       session id from its own output) counts too: each one the dispatch's
#       call ids list does not account for is merged with session id null.
#       Each entry is killed, exit code 137 (128 + SIGKILL),
#       elapsed from the call's start time; with session records it carries
#       their usage and cost (cost_source session-record or estimated),
#       without them captured:false and zero cost. Each such call is also
#       added to the dispatch's call ids list (wd_call_ids_record,
#       wake_driver_prompt_files.sh), so the returned ledger record names
#       it. One log line per call; a failed read or merge is narrated and
#       never fails the dispatch. Returns 0.
#   wd_recover_linger_stopped_call_usage
#       Called by wd_invoke_task after the watchdog stopped a provider whose
#       task had been DONE or WONT-DO for [wake] done_linger_seconds
#       (wake_done_linger.sh). Merges every unmerged call exactly as
#       wd_recover_killed_call_usage does -- a call that handled SIGTERM has
#       already merged itself -- each one killed, exit code 137, with a reason
#       naming the stop. Returns 0.
#   wd_recover_signal_stopped_call_usage <exit code>
#       The exit trap's usage hook (CLEANUP_ON_EXIT_USAGE_HOOK,
#       script_common.sh) while wd_invoke_task runs a provider with no
#       watchdog: a SIGTERM, SIGINT or SIGHUP that stops the wake mid-call
#       ends the call before its own capture runs. The trap stops the agent
#       run first, then calls this, which merges every unmerged call exactly
#       as wd_recover_killed_call_usage does, each one killed with <exit
#       code> (the wake's own, 128 + the signal number; default 143) and a
#       reason naming the stop. Returns 0.
#
# Reads (dynamic scope, wd_invoke_task's and process_one_task's): task_id
# task_log_dir task_artifact_dir SUBAGENT selected_model selected_effort
# LOG_FILE PROVIDER_NAME KANBAN_ROOT KILL_GRACE_SECONDS _provider_pgid
# _wd_call_ids_file.
# Dependencies: pp_run_ops (pp_run_ops.sh), dispatch_prompt_sessions_file
# (dispatch_prompt_files.sh), wd_call_ids_record (wake_driver_prompt_files.sh),
# token_capture_merge_into_task_artifacts /
# token_record_model (token_capture.sh), get_release_state_field
# (wake_autonomous_scan.sh) and log() (wake_bootstrap.sh) -- all defined
# before use.

wd_call_session_report() {
  local _ur_id="${1:-}"
  [[ -n "$_ur_id" && "${PROVIDER_NAME:-}" == "claude" ]] || return 1
  local -a _ur_root=()
  [[ -z "${KANBAN_ROOT:-}" ]] || _ur_root=(--kanban-root "$KANBAN_ROOT")
  pp_run_ops pgai_agent_kanban.lib.claude_session_usage "$_ur_id" --role "${SUBAGENT:-}" "${_ur_root[@]}" 2>/dev/null
}

wd_recover_signal_stopped_call_usage() {
  local _ur_exit="${1:-143}"
  [[ "$_ur_exit" =~ ^[0-9]+$ ]] || _ur_exit=143
  _wd_recover_unmerged_call_usage "$_ur_exit" \
    "stopped with the wake (exit ${_ur_exit}) before its own capture ran" \
    "usage recovery after the wake was stopped"
}

wd_recover_killed_call_usage() {
  _wd_recover_unmerged_call_usage 137 \
    "killed by the per-task timeout before its own capture ran" \
    "usage recovery after the kill"
}

wd_recover_linger_stopped_call_usage() {
  _wd_recover_unmerged_call_usage 137 \
    "stopped after its task reached a terminal state, before its own capture ran" \
    "usage recovery after the post-terminal-state stop"
}

# _wd_recover_unmerged_call_usage <exit code> <reason> <log prefix> (private)
# The merge both entry points above share: waits for the watchdog's group
# when there is one, then merges each unmerged call killed with <exit code>,
# its captured:false usage saying <reason>, narrating "<log prefix>: ...".
_wd_recover_unmerged_call_usage() {
  local _ur_exit="$1" _ur_reason="$2" _ur_say="$3"
  [[ -n "${task_log_dir:-}" && -n "${task_artifact_dir:-}" ]] || return 0
  local _ur_pg="${_provider_pgid:-}" _ur_grace="${KILL_GRACE_SECONDS:-30}" _ur_deadline
  # Records are read once no member of the group can write to them.
  if [[ -n "$_ur_pg" ]]; then
    _ur_deadline=$(( $(date +%s) + _ur_grace ))
    while kill -0 -- "-${_ur_pg}" 2>/dev/null && (( $(date +%s) < _ur_deadline )); do
      sleep 1
    done
  fi

  local _ur_sessions _ur_calls="" _ur_listed=()
  _ur_sessions="$(dispatch_prompt_sessions_file "$task_log_dir")"
  [[ -z "${_wd_call_ids_file:-}" || ! -f "${_wd_call_ids_file}" ]] || _ur_listed=(--call-ids "$_wd_call_ids_file")
  _ur_calls="$(pp_run_ops pgai_agent_kanban.lib.token_capture unmerged-sessions "${_ur_listed[@]}" \
    "$_ur_sessions" "${task_artifact_dir}/tokens.json" 2>>"${LOG_FILE:-/dev/null}")" || _ur_calls=""
  if [[ -z "$_ur_calls" ]]; then
    log "task ${task_id}: ${_ur_say}: no call in ${_ur_sessions} lacks its tokens.json entry"
    return 0
  fi

  local _ur_model _ur_rc="" _ur_line _ur_id _ur_seconds _ur_report
  local _ur_usage
  _ur_usage="$(printf '{"captured":false,"reason":"%s"}' "$_ur_reason")"
  _ur_model="$(token_record_model "${selected_model:-}" 2>>"${LOG_FILE:-/dev/null}")"
  _ur_rc="$(get_release_state_field "Active RC" 2>/dev/null)" || _ur_rc=""
  [[ -n "$_ur_rc" ]] || _ur_rc="none"
  while IFS= read -r _ur_line; do
    [[ -n "$_ur_line" ]] || continue
    _ur_id="${_ur_line%%$'\t'*}" _ur_seconds="${_ur_line#*$'\t'}"
    wd_call_ids_record "$_ur_id"
    _ur_report="$(wd_call_session_report "$_ur_id")" || _ur_report=""
    token_capture_merge_into_task_artifacts "$_ur_usage" "$task_artifact_dir" \
      "$_ur_model" "${PROVIDER_NAME:-claude}" "${SUBAGENT:-unknown}" "${_ur_seconds:-0}" "$_ur_rc" \
      "${selected_effort:-}" "$_ur_id" "$_ur_exit" true "$_ur_report" "" 2>>"${LOG_FILE:-/dev/null}"
    if [[ -z "$_ur_id" ]]; then
      log "task ${task_id}: ${_ur_say}: a call with no session id (its stream was lost with it) merged as captured:false with zero cost"
    elif [[ -n "$_ur_report" ]]; then
      log "task ${task_id}: ${_ur_say}: session ${_ur_id} merged from its session records"
    else
      log "task ${task_id}: ${_ur_say}: session ${_ur_id} has no session records; merged as captured:false with zero cost"
    fi
  done <<< "$_ur_calls"
  return 0
}
