#!/usr/bin/env bash
# team/scripts/lib/wake_driver_stack_fallback.sh
# Stack-flag fallback stage of the shared wake pipeline: when the provider
# CLI refuses --append-subagent-system-prompt-file ([providers]
# stack_in_system_prompt true) as an unknown option, the call is made once
# more without it, and the rest of the wake batch dispatches as with the key
# false. Sourced by wake_driver_invoke.sh itself (self-located, like its
# other stages), and kept separate so the invoke stage stays under the
# engine-decomposition line ceiling (team/scripts/lint_engine_size_dupe.py).
#
# The batch memo
# --------------
# The provider runs in the per-task watchdog's background subshell, so a
# shell variable cannot carry "the CLI refused the flag" to the next
# dispatch. The fallback leaves a file instead, in the batch's own temp
# folder under the framework temp root (temp.sh's pgai_temp_dir):
#   <temp root>/wake-batch-<agent>-<WAKE_START_EPOCH>.<wake pid>/stack-flag-refused
# The folder name is this wake process's own (its start second and $$, which
# a subshell shares), so the next batch never sees it and reads the key from
# config again. The folder is left for the temp purge (temp_names.py).
#
# Public entry points
# -------------------
#   wd_batch_temp_dir
#       Prints this wake batch's temp folder (above); creates nothing.
#   wd_stack_flag_refused_memo
#       Prints the batch memo's path (above); creates nothing.
#   wd_stack_flag_refused_this_batch
#       Exit 0 when the batch memo exists: a dispatch earlier in this batch
#       found the CLI refusing the flag. The prompt stage
#       (_wd_governance_stack_delivery, wake_driver_prompt.sh) then writes
#       no stack file and keeps the read sentence.
#   _wd_run_provider_with_stack_flag_fallback
#       One provider call (_wd_run_provider_and_capture_tokens), and at most
#       one more without the flag; see its own header.
#
# Dependencies: pgai_temp_dir (temp.sh), _wd_run_provider_and_capture_tokens
# (wake_driver_invoke.sh), _wd_task_still_working (wake_safeguard_refusal.sh),
# pgai_emit_error_contract (error_contract.sh) -- all defined before use.

# ---------------------------------------------------------------------------
# wd_batch_temp_dir / wd_stack_flag_refused_memo / wd_stack_flag_refused_this_batch
# (see this file's header)
# ---------------------------------------------------------------------------
wd_batch_temp_dir() {
  local _bt_root
  _bt_root="$(pgai_temp_dir)"
  printf '%s\n' "${_bt_root%/}/wake-batch-${AGENT:-wake}-${WAKE_START_EPOCH:-0}.$$"
}

wd_stack_flag_refused_memo() {
  printf '%s/stack-flag-refused\n' "$(wd_batch_temp_dir)"
}

wd_stack_flag_refused_this_batch() {
  [[ -f "$(wd_stack_flag_refused_memo)" ]]
}

# ---------------------------------------------------------------------------
# _wd_run_provider_with_stack_flag_fallback (private)
#
# CENSUS CLASS: CONVERT -- a CLI that does not know the stack flag carries
# no risk to the task: the role agent can read its governance stack itself,
# as it does with the key false, so the refusal warns and the call goes
# ahead without the flag; it never stops the wake. See
# docs/blocking-site-census.md.
#
# Runs one provider call (_wd_run_provider_and_capture_tokens). When that
# call carried the stack flag (PROVIDER_STACK_FILE set), the provider says
# the CLI refused the flag as an unknown option
# (PROVIDER_STACK_FLAG_REJECTED=true, provider_dispatch; never set for the
# CLI-too-old refusal, which keeps its own handling) and the task's status
# still reads WORKING, it:
#   1. writes the batch memo (wd_stack_flag_refused_memo), so every later
#      dispatch of this batch reads the key as false;
#   2. logs one error contract naming [providers] stack_in_system_prompt;
#   3. clears PROVIDER_STACK_FILE and swaps `prompt` for the body the key
#      false builds -- the "read the governance stack" sentence in place of
#      the stack sentence (_wd_prompt_sans_stack; when the call ran without
#      the documentation-feedback block, the copy without both,
#      _wd_prompt_sans_stack_telemetry, which also replaces
#      _wd_prompt_sans_telemetry for a later safeguard retry);
#   4. makes the call once more. With prompt files on, the retry's files
#      replace the first call's.
# The cleared PROVIDER_STACK_FILE is what keeps it to one retry per
# dispatch: the retry carries no flag, so its failure, whatever it is, is
# returned as the call's own result. Any other result is returned as it is.
#
# Called by _wd_run_provider_with_telemetry_safeguard_retry
# (wake_driver_invoke.sh) for each of its calls, so it runs inside the same
# watchdog subshell and draws from the same MAX_TASK_SECONDS budget as the
# first call; it is never granted a budget of its own.
#
# Reads (dynamic scope, wd_invoke_task's locals): prompt
# _wd_prompt_sans_stack _wd_prompt_sans_stack_telemetry
# _wd_prompt_sans_telemetry task_id task_status LOG_FILE AGENT; may
# overwrite prompt, _wd_prompt_sans_telemetry and PROVIDER_STACK_FILE.
# Sets PROVIDER_AGENT_EXIT_CODE (global, via the capture function).
# ---------------------------------------------------------------------------
_wd_run_provider_with_stack_flag_fallback() {
  PROVIDER_STACK_FLAG_REJECTED=""
  _wd_run_provider_and_capture_tokens
  [[ -n "${PROVIDER_STACK_FILE:-}" && "${PROVIDER_STACK_FLAG_REJECTED:-}" == "true" ]] || return 0
  _wd_task_still_working "${task_status:-}" || return 0

  local _sf_exit="${PROVIDER_AGENT_EXIT_CODE:-1}" _sf_memo _sf_cfg _sf_fix
  _sf_memo="$(wd_stack_flag_refused_memo)"
  if ! { mkdir -p "${_sf_memo%/*}" && printf 'task %s: exit %s at %s\n' "$task_id" "$_sf_exit" "$(date -Iseconds)" \
      > "$_sf_memo"; } 2>/dev/null; then
    echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: WARNING: cannot write the batch memo ${_sf_memo}; later dispatches of this batch try --append-subagent-system-prompt-file again" \
      | tee -a "$LOG_FILE" >/dev/null
  fi
  # The kanban.cfg the wake loaded, else the one under the root the wake
  # resolved. With neither (no loaded config, KANBAN_ROOT and
  # PGAI_AGENT_KANBAN_ROOT_PATH both unset) no default path is assumed: the
  # message names both variables and the remedy names the kanban.cfg of the
  # install this file sits in (<root>/scripts/lib).
  local _sf_root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}" _sf_unset=""
  _sf_cfg="${_CONFIG_LOADER_CFG_PATH:-}"
  if [[ -z "$_sf_cfg" && -n "$_sf_root" ]]; then
    _sf_cfg="${_sf_root}/kanban.cfg"
  elif [[ -z "$_sf_cfg" ]]; then
    local _sf_lib="${BASH_SOURCE[0]%/*}"
    [[ "$_sf_lib" == "${BASH_SOURCE[0]}" ]] && _sf_lib="."
    _sf_cfg="${_sf_lib%/scripts/lib}/kanban.cfg"
    _sf_unset=" KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH are both unset and no kanban.cfg was loaded, so the remedy names the kanban.cfg of the install this wake runs from."
  fi
  _sf_fix="sed -i 's/^[[:space:]]*stack_in_system_prompt[[:space:]]*=.*/stack_in_system_prompt = false/' $(printf '%q' "$_sf_cfg")"
  # CENSUS-ANCHOR: wake-driver-stack-fallback-01
  pgai_emit_error_contract \
    "wake-driver-stack-flag-refused" \
    "task ${task_id}: the provider CLI refused --append-subagent-system-prompt-file as an unknown option (exit ${_sf_exit}), so [providers] stack_in_system_prompt = true cannot take effect with the installed CLI. The call is made once more without the flag, the role agent reading its governance stack itself, and every later dispatch of this wake batch reads the key as false (batch memo ${_sf_memo}); the next batch reads it from config again.${_sf_unset}" \
    "${_sf_fix}" \
    2>&1 | tee -a "$LOG_FILE" >/dev/null

  PROVIDER_STACK_FILE=""
  local _sf_sans_both="${_wd_prompt_sans_stack_telemetry:-}"
  if [[ -n "$_sf_sans_both" && "$prompt" == "${_wd_prompt_sans_telemetry:-}" ]]; then
    prompt="$_sf_sans_both"
  else
    prompt="${_wd_prompt_sans_stack:-$prompt}"
  fi
  [[ -z "$_sf_sans_both" ]] || _wd_prompt_sans_telemetry="$_sf_sans_both"
  _wd_run_provider_and_capture_tokens
  return 0
}
