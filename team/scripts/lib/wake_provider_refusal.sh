#!/usr/bin/env bash
# team/scripts/lib/wake_provider_refusal.sh
#
# Wake post-exit stage: the operator notice for a provider refusal. A
# provider that will not run a task because the login or API key is not
# accepted (label auth), because it forbids the request with a 403 (label
# forbidden: a model the login or key may not use), or because it does not
# know the model it was asked for (label model_not_found), refuses every later
# run the same way until an operator fixes it. The task itself is still handled by the usual rules
# (retry counting, the zero-progress ceiling and the transient path do not
# change); this stage makes the refusal visible from its first occurrence.
#
# Public entry points
# -------------------
#   wake_provider_refusal_settle <task_id> <task_status> <log_file>
#       Called by handle_working_after_exit (wake_lifecycle.sh) for a task
#       still WORKING after its agent exited. Takes the provider's own error
#       lines from the task's own last 50 lines of <log_file>
#       (agent_dispatch_log_tail and agent_block_provider_lines,
#       wake_agent_block_scan.sh -- never the agent's prose, never an earlier
#       task's output in the same batch log) and hands them to
#       pgai_agent_kanban.lib.provider_refusal settle, which holds the
#       signature rule, the label-to-remedy mapping and the project's record
#       (its docstring documents the record's format). On a refusal:
#         * one WARNING line in the wake log naming the provider, the label,
#           the matched line and the remedy;
#         * one operator-inbox entry in the project (operator_inbox_notice,
#           write_entry --once): the question is the same for every refusal
#           of one provider and label, so while that entry is open later
#           refusals add nothing;
#         * a "[wake] Provider refusal: ..." note in the task's ## Summary
#           naming the refusal and the remedy (render --wake-note); it
#           replaces an earlier note for the same provider and label, so the
#           Summary holds one per provider and label, and the Summary
#           trimming drops it like any other [wake] note;
#         * the project's newest-wake refusal record written
#           (projects/<project>/provider-refusal.state).
#       Returns 0. Without a refusal the record is removed (the agent ran)
#       and it returns 1. Prints nothing on stdout either way: its caller's
#       stdout is the task's final state.
#
#   wake_provider_refusal_clear
#       Removes the project's record: called by wd_finalize_task
#       (wake_driver_finalize.sh) when the agent moved its task's state
#       itself, which only an agent that ran does. Always returns 0.
#
# For a key-based setup (a Codex model provider with an env_key, which
# provider_refusal asks codex_provider's reader about only on an auth
# refusal) the auth remedy and question name the variable env_key names and
# the kanban root's secrets and claude-env to set it in, and advise no
# login; its value is never read.
#
# The model the remedy names is the one the wake asked for (selected_model,
# process_one_task's local), else the task's ## Model stamp. The project is
# _CURRENT_PROJECT, else PGAI_PROJECT_NAME; with neither, the notice still
# reaches the wake log and ## Summary, and no record or inbox entry is made.
#
# Dependencies (defined by the caller before these functions run)
# ---------------------------------------------------------------
#   wake_bootstrap.sh       -- log(), KANBAN_ROOT, ACTIVE_PROVIDER.
#   pp_run_ops.sh           -- pp_run_ops.
#   atomic_write.sh         -- pgai_atomic_write (the ## Summary append).
#   wake_agent_block_scan.sh -- agent_block_provider_lines, agent_dispatch_log_tail.
#   md_field.sh             -- read_md_field (the ## Model stamp).
#   operator_inbox_notice.sh -- operator_inbox_notice; self-sourced below.
# Sourced by wake_lifecycle.sh and wake_driver_finalize.sh when absent.

[[ "${BASH_SOURCE[0]}" == */* ]] && _WAKE_PROVIDER_REFUSAL_LIB_DIR="${BASH_SOURCE[0]%/*}" || _WAKE_PROVIDER_REFUSAL_LIB_DIR="."
# shellcheck source=operator_inbox_notice.sh
declare -F operator_inbox_notice >/dev/null || source "${_WAKE_PROVIDER_REFUSAL_LIB_DIR}/operator_inbox_notice.sh"

# _wake_provider_refusal_project -- the project the record and the inbox entry
# belong to, or nothing.
_wake_provider_refusal_project() {
  printf '%s\n' "${_CURRENT_PROJECT:-${PGAI_PROJECT_NAME:-}}"
}

# ---------------------------------------------------------------------------
# wake_provider_refusal_settle <task_id> <task_status> <log_file>
# ---------------------------------------------------------------------------
wake_provider_refusal_settle() {
  local task_id="${1:-}" task_status="${2:-}" log_file="${3:-}"
  [[ -f "$log_file" && -n "${KANBAN_ROOT:-}" ]] && declare -F pp_run_ops >/dev/null \
    && declare -F agent_block_provider_lines >/dev/null || return 1

  local _provider="${ACTIVE_PROVIDER:-claude}" _project _model="${selected_model:-}" _lines _out="" _rc=0
  _project="$(_wake_provider_refusal_project)"
  if [[ -z "$_model" && -f "$task_status" ]] && declare -F read_md_field >/dev/null; then
    _model="$(read_md_field --value "$task_status" Model 2>/dev/null)" || _model=""
  fi
  _lines="$(agent_block_provider_lines "$(agent_dispatch_log_tail "$(dirname "$task_status")" "$log_file")")"
  _out="$(pp_run_ops pgai_agent_kanban.lib.provider_refusal settle --kanban-root "$KANBAN_ROOT" \
      --project "$_project" --provider "$_provider" --role "${SUBAGENT:-${role:-}}" \
      --model "$_model" --task "$task_id" <<< "$_lines")" || _rc=$?

  local _line _key _label="" _matched="" _remedy="" _question="" _meanwhile="" _record="" _record_error=""
  while IFS= read -r _line; do
    _key="${_line%%=*}"
    case "$_key" in
      label) _label="${_line#*=}" ;;
      line) _matched="${_line#*=}" ;;
      remedy) _remedy="${_line#*=}" ;;
      question) _question="${_line#*=}" ;;
      meanwhile) _meanwhile="${_line#*=}" ;;
      record) _record="${_line#*=}" ;;
      record_error | clear_error) _record_error="${_line#*=}" ;;
      cleared) log "project ${_project}: provider refusal record cleared (${_line#*=}); this wake's agent ran" ;;
    esac
  done <<< "$_out"

  if [[ "$_rc" -ne 0 ]]; then
    [[ "$_rc" -eq 1 ]] || log "task ${task_id} WARNING: provider refusal check failed (exit ${_rc}); no refusal notice (stderr names the cause)"
    [[ -z "$_record_error" ]] || log "project ${_project} WARNING: provider refusal record not removed: ${_record_error}"
    return 1
  fi

  log "task ${task_id} WARNING: provider ${_provider} refused the run (${_label}): ${_matched} -- remedy: ${_remedy}"
  [[ -z "$_record_error" ]] || log "project ${_project} WARNING: provider refusal record not written: ${_record_error}"

  local _entry="" _inbox_note=""
  if [[ -n "$_project" ]]; then
    local _close_cmd
    _close_cmd="$(printf '%q' "${KANBAN_ROOT}/scripts/inbox.sh") --project ${_project} close --id"
    if _entry="$(operator_inbox_notice "$KANBAN_ROOT" "$_project" "wake" "$_question" "$_meanwhile" \
        "Remedy: ${_remedy}. Then close this entry: ${_close_cmd} followed by this entry's INBOX ID.")"; then
      log "project ${_project}: operator inbox entry ${_entry} is open for the ${_provider} ${_label} refusal"
      _inbox_note=" Operator inbox: ${_entry}."
    else
      log "project ${_project}: operator inbox entry for the ${_provider} ${_label} refusal not written: ${_entry}"
    fi
  fi

  if [[ -f "$task_status" ]] && declare -F pgai_atomic_write >/dev/null; then
    local _note_key="Provider refusal: ${_provider} refused this run (${_label})"
    pgai_atomic_write "$task_status" pp_run_ops pgai_agent_kanban.task_status render "$task_status" \
      --skip-missing --wake-note-replaces="$_note_key" \
      --wake-note="${_note_key}: ${_matched} Remedy: ${_remedy}.${_inbox_note}" \
      || log "task ${task_id} WARNING: provider refusal not written to ## Summary"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# wake_provider_refusal_clear
# ---------------------------------------------------------------------------
wake_provider_refusal_clear() {
  local _project _out=""
  _project="$(_wake_provider_refusal_project)"
  [[ -n "$_project" && -n "${KANBAN_ROOT:-}" ]] && declare -F pp_run_ops >/dev/null || return 0
  _out="$(pp_run_ops pgai_agent_kanban.lib.provider_refusal clear --kanban-root "$KANBAN_ROOT" \
      --project "$_project" 2>/dev/null)" || return 0
  [[ "$_out" != cleared=* ]] || log "project ${_project}: provider refusal record cleared (${_out#cleared=}); this wake's agent ran"
  return 0
}
