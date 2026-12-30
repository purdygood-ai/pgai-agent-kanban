#!/usr/bin/env bash
# team/scripts/lib/wake_cm_scripted.sh
#
# Scripted-CM stage of the shared wake pipeline: the kanban.cfg
# [release] scripted_cm key reader, the predicate that marks a CM task
# as a scripted operation -- one whose script the wake runs itself rather
# than dispatch the CM agent -- and the dispatch body of a marked task.
# Sourced by wake_driver_prep.sh, whose wd_prepare_task sets the mark, by
# wake_driver_invoke.sh, whose dispatch body runs wd_cm_scripted_run for a
# marked task, and by wake_driver_finalize.sh, whose wd_finalize_task asks
# wd_cm_scripted_task_marked and wd_cm_scripted_is_model_stamp. Marking
# changes no prompt, task file, state or queue marker: with the key false,
# absent or invalid nothing is marked and the dispatch is exactly the agent
# dispatch.
#
# A scripted operation is exactly: ## Role CM dispatched to the cm subagent,
# a ## Constraints line naming cm_operation open-rc or release
# (get_cm_operation_from_readme, wake_readme_meta.sh) and a ## Workflow
# Type of release or absent (get_workflow_type_from_readme,
# wake_driver_task_setup.sh, reads an absent field as release). cancel-rc,
# open-doc, finalize and CM tasks of any other workflow type are never
# marked. Nor is a scripted operation while the project has a HALT-AFTER
# file (pgai_halt_after_resolve_scope_root, halt_after_invoke.sh; one at
# the kanban root is ignored): that task goes to the agent as before.
#
# Public entry points
# -------------------
#   wd_cm_scripted_key_enabled
#       Returns 0 when kanban.cfg [release] scripted_cm, in the kanban.cfg
#       the most recent load_config read (config_get), is exactly true;
#       1 otherwise. Kanban-wide only: project.cfg is never consulted, so a
#       scripted_cm line there has no effect. Absent, empty or false reads
#       as false silently. Any other value (True, on, yes) is refused the
#       first time this process meets it: the dual-channel error
#       wake_cm_scripted.scripted_cm.not_a_boolean, naming the key, the
#       value and the file, with a sed remedy that writes false into the
#       [release] section, goes to stderr and to LOG_FILE when that is set;
#       the value reads as false, so every CM task goes to the agent and the
#       wake goes on. A wake batch is one process, so one refusal per batch.
#       Returns 1 when config_get is not defined (no loader sourced). Call
#       it directly, never in $( ): the once-only flag lives in this shell.
#
#   wd_cm_scripted_is_operation <role> <subagent> <cm-operation> <readme>
#       Returns 0 when the task is a scripted operation by definition
#       (above), whatever the key and any HALT-AFTER; 1 otherwise.
#
#   wd_cm_scripted_mark_task <role> <subagent> <cm-operation> <readme> \
#                            <project-root> <kanban-root> <task-id>
#       Sets WD_CM_SCRIPTED_OPERATION to the operation (open-rc or release)
#       when the key is on, the task is a scripted operation and no
#       HALT-AFTER is pending; to "" otherwise. Logs one line when it marks
#       and one when a HALT-AFTER keeps a scripted operation unmarked;
#       nothing when the key is off. Always returns 0.
#
#   wd_cm_scripted_task_marked
#       Returns 0 when the task wd_prepare_task last prepared is marked
#       (WD_CM_SCRIPTED_OPERATION non-empty); 1 otherwise. wd_finalize_task
#       asks it before the transient check of an agent_unclassified block:
#       a marked task's block -- a release HALT, or whatever a diagnosis
#       dispatch left -- is never reclassified transient and retried.
#
#   wd_cm_scripted_model_value <model>
#       Prints the ## Model value wd_invoke_task stamps before the dispatch:
#       "none (scripted)" for a marked task, else <model> unchanged.
#
#   wd_cm_scripted_is_model_stamp <model>
#       Returns 0 when <model> is the ## Model a scripted run stamps
#       ("none (scripted)"), which names no model; 1 otherwise.
#       narrate_model_mismatch (wake_driver_finalize.sh) asks it, so a
#       scripted task's stamp is never compared with tokens.json.
#
#   wd_cm_scripted_run
#       The dispatch body of a marked task: wd_invoke_task's dispatch body
#       calls it in place of the provider, inside the same watchdog and
#       budget, so the script inherits the task environment (PGAI_TASK_ID,
#       PGAI_AGENT_WAKE_ACTIVE=1, the CM git boundary) and the chain's held
#       repo lock exactly as an agent would. Through
#       pgai_agent_kanban.cm.scripted_run it runs the commands into
#       logs/<operation>.log (run), merges the tokens.json script record
#       (tokens) and records the outcome (record), with the progress.log
#       start, command, exit and outcome lines those write. Sets
#       PROVIDER_AGENT_EXIT_CODE to the operation script's exit code, 124
#       when the watchdog's SIGTERM ended the run (_wd_call_terminated), so
#       the dispatch ledger's returned record carries it. When the run is
#       finished with -- an outcome recorded, or a timeout the wake's
#       timeout path records -- it corrects the dispatched ledger record's
#       reserved session id to null, no session having run. Any other
#       outcome (diagnose, or a record step that printed no outcome) is a
#       diagnosis dispatch, in the same body and remaining budget: ## Model
#       is stamped back to the resolved model, the prompt is rebuilt by
#       _wd_build_task_prompt with the CM diagnosis reminder
#       (wd_role_reminder cm diagnosis: no operation script is run, and the
#       diagnosis is done once the state CM.md gives the exit is written
#       with its cause) plus one paragraph naming the command, exit code
#       and log and saying to record the task's state and not run
#       open-rc.sh or release.sh, and the provider runs
#       (_wd_run_provider_with_telemetry_safeguard_retry) with
#       PGAI_CM_DIAGNOSIS=1 exported for that call alone, so
#       PROVIDER_AGENT_EXIT_CODE is then the provider's. The call's usage
#       merges into tokens.json after the script's entry. Always returns 0.
#
# Globals
# -------
#   WD_CM_SCRIPTED_OPERATION   the mark: "" or the scripted operation.
#                              wd_prepare_task resets it on entry, so an
#                              early exit never leaves a stale mark.
#
# wd_cm_scripted_run reads (dynamic scope, wd_invoke_task's and
# process_one_task's variables): task_id task_dir task_status LOG_FILE
# KANBAN_ROOT _CURRENT_PROJECT selected_model _wd_call_terminated
# PROVIDER_NEXT_SESSION_ID; a diagnosis dispatch rewrites wd_invoke_task's
# prompt locals through _wd_build_task_prompt, its own local role_reminder
# shadowing the global for that build.
#
# Dependencies
# ------------
#   log() (wake_bootstrap.sh) when defined, else lines go to stderr.
#   config_get (config_loader.sh) when defined; without it the key reads
#   false. get_workflow_type_from_readme (wake_driver_task_setup.sh) and
#   pgai_halt_after_resolve_scope_root (halt_after_invoke.sh), each sourced
#   from beside this file unless the caller already defines it.
#   wd_cm_scripted_run also calls pp_run_ops (pp_run_ops.sh, sourced the
#   same way), stamp_model_field (wake_task_state.sh) and, when defined,
#   dispatch_record_amend_session (overwatch_protocol.sh); a diagnosis
#   dispatch calls wd_role_reminder (wake_driver_prep.sh),
#   _wd_build_task_prompt (wake_driver_prompt.sh) and
#   _wd_run_provider_with_telemetry_safeguard_retry (wake_driver_invoke.sh).

_WD_CM_SCRIPTED_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WD_CM_SCRIPTED_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WD_CM_SCRIPTED_LIB_DIR="."
# shellcheck source=wake_driver_task_setup.sh
declare -F get_workflow_type_from_readme >/dev/null \
  || source "${_WD_CM_SCRIPTED_LIB_DIR}/wake_driver_task_setup.sh"
# shellcheck source=halt_after_invoke.sh
declare -F pgai_halt_after_resolve_scope_root >/dev/null \
  || source "${_WD_CM_SCRIPTED_LIB_DIR}/halt_after_invoke.sh"
# shellcheck source=pp_run_ops.sh
declare -F pp_run_ops >/dev/null || source "${_WD_CM_SCRIPTED_LIB_DIR}/pp_run_ops.sh"
unset _WD_CM_SCRIPTED_LIB_DIR

WD_CM_SCRIPTED_OPERATION=""

# The ## Model a scripted task carries (scripted_run.py's SCRIPTED_MODEL).
_WD_CM_SCRIPTED_MODEL="none (scripted)"

# Set once wd_cm_scripted_key_enabled has refused a value other than true or
# false in this process, so a wake batch prints that refusal exactly once.
_WD_CM_SCRIPTED_KEY_REFUSED=""

# _wd_cm_scripted_log <line>
# One line through the wake's log() when it is defined, else to stderr.
_wd_cm_scripted_log() {
  if declare -F log >/dev/null; then
    log "$1"
  else
    printf '%s\n' "$1" >&2
  fi
}

wd_cm_scripted_key_enabled() {
  declare -F config_get >/dev/null || return 1
  local value
  value="$(config_get release scripted_cm "false" 2>/dev/null)" || return 1
  case "$value" in
    true) return 0 ;;
    false | "") return 1 ;;
  esac
  [[ -z "$_WD_CM_SCRIPTED_KEY_REFUSED" ]] || return 1
  _WD_CM_SCRIPTED_KEY_REFUSED=1
  local cfg="${_CONFIG_LOADER_CFG_PATH:-kanban.cfg}" message fix
  if declare -F _config_loader_section_remedy >/dev/null; then
    fix="$(_config_loader_section_remedy "$cfg" release scripted_cm false)"
  else
    fix="sed -i 's/^[[:space:]]*scripted_cm[[:space:]]*=.*/scripted_cm = false/' $(printf '%q' "$cfg")"
  fi
  message="wd_cm_scripted_key_enabled: [release] scripted_cm in ${cfg} is '${value}', which is not an accepted value; it must be true or false ('True', 'on' and 'yes' are not accepted spellings), so it reads as false and every CM task is dispatched to the agent."
  if ! declare -F pgai_emit_error_contract >/dev/null; then
    _wd_cm_scripted_log "${message} Set it with: ${fix}"
    return 1
  fi
  # CONVERT (docs/blocking-site-census.md): the refused value reads as the
  # default false, which keeps every CM task on the agent dispatch, so the
  # wake goes on; the refusal reaches the batch log as well as stderr.
  # CENSUS-ANCHOR: wake-cm-scripted-key-01
  if [[ -n "${LOG_FILE:-}" ]]; then
    pgai_emit_error_contract "wake_cm_scripted.scripted_cm.not_a_boolean" "$message" "$fix" 2>&1 \
      | tee -a "$LOG_FILE" >&2 || true
  else
    pgai_emit_error_contract "wake_cm_scripted.scripted_cm.not_a_boolean" "$message" "$fix" || true
  fi
  return 1
}

wd_cm_scripted_is_operation() {
  local role="$1" subagent="$2" operation="$3" readme="$4"
  [[ "$role" == "CM" && "$subagent" == "cm" ]] || return 1
  case "$operation" in
    open-rc | release) ;;
    *) return 1 ;;
  esac
  [[ "$(get_workflow_type_from_readme "$readme")" == "release" ]]
}

wd_cm_scripted_mark_task() {
  local role="$1" subagent="$2" operation="$3" readme="$4"
  local project_root="$5" kanban_root="$6" task="$7" scope
  WD_CM_SCRIPTED_OPERATION=""
  [[ "$subagent" == "cm" ]] || return 0
  wd_cm_scripted_key_enabled || return 0
  wd_cm_scripted_is_operation "$role" "$subagent" "$operation" "$readme" || return 0
  if scope="$(pgai_halt_after_resolve_scope_root "$project_root" "$kanban_root")"; then
    _wd_cm_scripted_log "task ${task}: scripted operation ${operation} not marked: a HALT-AFTER is pending at ${scope}/HALT-AFTER; dispatching to the agent"
    return 0
  fi
  WD_CM_SCRIPTED_OPERATION="$operation"
  _wd_cm_scripted_log "task ${task}: marked as scripted operation ${operation} ([release] scripted_cm = true)"
  return 0
}

wd_cm_scripted_task_marked() {
  [[ -n "$WD_CM_SCRIPTED_OPERATION" ]]
}

wd_cm_scripted_model_value() {
  if wd_cm_scripted_task_marked; then
    printf '%s\n' "$_WD_CM_SCRIPTED_MODEL"
  else
    printf '%s\n' "$1"
  fi
}

wd_cm_scripted_is_model_stamp() {
  [[ "${1:-}" == "$_WD_CM_SCRIPTED_MODEL" ]]
}

# _wd_cm_scripted_release_session
# No provider session ran under the id reserved for the dispatch's first
# call: clears the reservation and corrects the dispatched ledger record to
# name no session id (null). Best effort; always returns 0.
_wd_cm_scripted_release_session() {
  local reserved="${PROVIDER_NEXT_SESSION_ID:-}"
  PROVIDER_NEXT_SESSION_ID=""
  [[ -n "$reserved" ]] || return 0
  if declare -F dispatch_record_amend_session >/dev/null \
      && dispatch_record_amend_session "${task_dir:-}" "$reserved" "" 2>>"${LOG_FILE:-/dev/null}"; then
    _wd_cm_scripted_log "task ${task_id}: no provider session ran; the dispatch ledger's dispatched record names no session id"
  else
    _wd_cm_scripted_log "WARNING: task ${task_id}: no provider session ran, but the dispatch ledger's dispatched record (${task_dir:-}/logs/dispatch.jsonl) could not be corrected; it still names ${reserved}"
  fi
  return 0
}

wd_cm_scripted_run() {
  local op="$WD_CM_SCRIPTED_OPERATION" started rc=0 record="" outcome="" reason="" killed=()
  local args=(--kanban-root "${KANBAN_ROOT:-}" --project "$_CURRENT_PROJECT" --task-id "$task_id" --operation "$op")
  _wd_cm_scripted_log "task ${task_id}: scripted operation ${op}: running its script in place of the agent (output: ${task_dir}/logs/${op}.log)"
  started="$(date +%s)"
  pp_run_ops pgai_agent_kanban.cm.scripted_run run "${args[@]}" >>"${LOG_FILE:-/dev/null}" 2>&1 || rc=$?
  if [[ "${_wd_call_terminated:-false}" == "true" ]]; then
    rc=124
    killed=(--killed)
  fi
  PROVIDER_AGENT_EXIT_CODE="$rc"
  pp_run_ops pgai_agent_kanban.cm.scripted_run tokens "${args[@]}" --elapsed-seconds "$(( $(date +%s) - started ))" \
      --exit-code "$rc" ${killed[@]+"${killed[@]}"} 2>>"${LOG_FILE:-/dev/null}" \
    || _wd_cm_scripted_log "WARNING: task ${task_id}: scripted operation ${op}: the tokens.json script record was not written (see ${LOG_FILE:-the batch log})"
  record="$(pp_run_ops pgai_agent_kanban.cm.scripted_run record "${args[@]}" --exit-code "$rc" 2>>"${LOG_FILE:-/dev/null}")" \
    || record=""
  [[ $'\n'"$record" =~ $'\n'outcome=([a-z]+) ]] && outcome="${BASH_REMATCH[1]}"
  [[ $'\n'"$record" =~ $'\n'reason=([^$'\n']*) ]] && reason="${BASH_REMATCH[1]}"
  record="${record//$'\n'/; }"
  _wd_cm_scripted_log "task ${task_id}: scripted operation ${op} exited ${rc}: ${record:-the record step printed no outcome}"
  if [[ "${_wd_call_terminated:-false}" == "true" || "$outcome" == "recorded" || "$outcome" == "timeout" ]]; then
    _wd_cm_scripted_release_session
    return 0
  fi
  stamp_model_field "$task_status" "${selected_model:-<provider default>}"
  _wd_cm_scripted_log "task ${task_id}: scripted operation ${op}: outcome ${outcome:-unreadable} after exit ${rc}; ## Model stamped back to '${selected_model:-<provider default>}' and the agent dispatched in the same body"
  _wd_cm_scripted_diagnose "$op" "$rc" "$reason" "${args[@]}"
  return 0
}

# _wd_cm_scripted_diagnosis_paragraph <operation> <exit-code> <reason> <scripted_run args...>
# Prints the paragraph a diagnosis prompt carries after the CM reminder: the
# operation script's command (scripted_run's commands, last line; the
# script's absolute path when that cannot be read), its exit code, its log
# and the wake's reading of the exit, then what to do and what not to run.
_wd_cm_scripted_diagnosis_paragraph() {
  local op="$1" rc="$2" reason="$3" command
  shift 3
  command="$(pp_run_ops pgai_agent_kanban.cm.scripted_run commands "$@" 2>>"${LOG_FILE:-/dev/null}" | tail -n 1)" \
    || command=""
  [[ -n "$command" ]] || command="${KANBAN_ROOT:-}/scripts/cm/${op}.sh"
  printf '%s\n' "Diagnosis dispatch: the wake ran this task's ${op} operation itself, in place of the agent, and the run ended without an outcome the wake records (${reason:-the record step printed no reading}). Command: ${command}. Exit code: ${rc}. Log: ${task_dir}/logs/${op}.log. Read the log, find what the exit means, and record the task's state in ${task_status} with the cause in ## Summary. Do not run open-rc.sh or release.sh: PGAI_CM_DIAGNOSIS=1 is set in your environment and both refuse under it."
}

# _wd_cm_scripted_diagnose <operation> <exit-code> <reason> <scripted_run args...>
# The diagnosis dispatch: rebuilds the prompt with the CM diagnosis
# reminder and the diagnosis paragraph, then runs the provider
# with PGAI_CM_DIAGNOSIS=1, unset again once the call returns so no later
# dispatch of the batch inherits it.
_wd_cm_scripted_diagnose() {
  local op="$1" rc="$2" reason="$3" role_reminder
  role_reminder="$(wd_role_reminder cm diagnosis)"$'\n\n'"$(_wd_cm_scripted_diagnosis_paragraph "$@")"
  _wd_build_task_prompt
  _wd_cm_scripted_log "task ${task_id}: diagnosis dispatch after ${op} exit ${rc}: the CM agent runs with PGAI_CM_DIAGNOSIS=1 (log: ${task_dir}/logs/${op}.log)"
  export PGAI_CM_DIAGNOSIS=1
  _wd_run_provider_with_telemetry_safeguard_retry
  unset PGAI_CM_DIAGNOSIS
  return 0
}
