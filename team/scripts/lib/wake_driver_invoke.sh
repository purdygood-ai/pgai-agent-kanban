#!/usr/bin/env bash
# team/scripts/lib/wake_driver_invoke.sh
# Task-invocation stage of the shared wake pipeline: builds the task prompt
# (_wd_build_task_prompt, wake_driver_prompt.sh, self-sourced below),
# performs the BACKLOG -> WORKING state transition, stamps the resolved model,
# rotates stale artifacts, activates the git remote-boundary guard for non-CM
# roles (wd_install_git_boundary_guard, wake_guard_wiring.sh), takes the pre-task
# pollution/litter snapshots, and invokes the provider CLI (through the
# five-function provider interface) in its own process group under the watchdog,
# then stops every process the run left running (agent_run_reap.sh).
#
# Public entry point
# -------------------
#   wd_invoke_task
#       Builds the prompt (wake_driver_prompt.sh), transitions the task to WORKING, stamps the
#       model, rotates stale report.md/gaps.md artifacts, takes the
#       pre-task snapshots, and runs the provider CLI (via provider_dispatch
#       / provider_parse_output, orchestrated by the private
#       _wd_run_provider_and_capture_tokens helper below), optionally under
#       the per-task deadline watchdog. Returns 0 to proceed to the finalize
#       stage, 3 for a task whose ## State no longer reads BACKLOG once the
#       prompt is built (retired, closed, blocked or deleted meanwhile; it is
#       not started, its worktree is given back), or 2 for the FATAL
#       internal-state-loss condition, matching process_one_task's own
#       (arguably overloaded, but behavior-preserving) reuse of exit code 1
#       when it in turn `return`s.
#
#   wd_give_back_task_worktree <label> [<task_folder>]
#       Gives back a TESTER's PGAI_DEV_TREE_PATH, the task's worktree and the
#       dev tree's branch for a dispatch that does not reach finalize.
#
# Contract: called from within process_one_task's own stack frame (never a
# subshell); relies on bash's dynamic scoping to read/write process_one_task's
# own `local` variables directly. Reads: task_id task_dir task_readme task_status
# task_log_dir task_artifact_dir role SUBAGENT selected_model model_source
# selected_effort effort_source _task_worktree_path _task_feature_branch
# _canonical_dev_tree_path _park_resting_branch _sweep_canonical_tree _debug_gate
# _CURRENT_PROJECT TEAM_ROOT KANBAN_ROOT SCRIPT_DIR; and reads (module-level
# globals set by the prep stage, assigned without `local`): role_reminder
# project_readme_line. Writes (process_one_task-level locals the caller must have
# declared first): task_start_ts agent_exit _task_killed _litter_snapshot_file
# _pollution_pre_snapshot _pollution_snapshot_ok. LAST_TASK_FINAL_STATE is the
# shared cross-task-result global already established by process_one_task itself;
# PROVIDER_AGENT_EXIT_CODE is the shared global the provider interface writes its
# CLI exit code to; provider_dispatch_refused <task_id> (provider_claude.sh)
# answers whether that CLI refused the dispatch before any work began.
# CLEANUP_ON_EXIT_PROCESS_GROUP (script_common.sh) is the global through which
# the provider's process group is exposed to the wake's exit trap while it may
# still have members; wd_finalize_task clears it after its drain.
# CLEANUP_ON_EXIT_USAGE_HOOK (script_common.sh) names
# wd_recover_signal_stopped_call_usage (wake_driver_usage_recovery.sh) while a
# provider runs with no watchdog, so a wake stopped mid-call still records
# that call's usage. wd_liveness_stop_arm / wd_liveness_stop_disarm
# (wake_task_liveness_stop.sh, self-sourced) bracket the dispatch, so a
# SIGTERM/SIGINT/SIGHUP stopping the wake meanwhile marks the task's liveness
# record stopped_by=<signal>, which the stale-active sweep does not count as
# a zero-progress cycle. Before the
# [A] write, task_finalize_record_clear (wake_reconcile_sweeps.sh) drops the
# previous dispatch's finalize record, so a DONE this dispatch reaches without
# the wake's own finalize is gated by the reconciliation sweeps.
#
# Dependencies: wd_pollution_pre_snapshot / wd_devtree_restore (wake_driver_devtree.sh,
# self-sourced below), wake_bracket_compute_temp_subtree / wake_bracket_pre_dispatch
# (wake_bracket.sh), _resolve_training_gate (wake_bootstrap.sh),
# mark_backlog / set_state and the model-stamp writer (wake_task_state.sh),
# wf_load_plugin / wf_git_mode (workflow.sh), teardown_task_worktree
# (worktree.sh), pp_project_root / pp_tasks_dir (project_paths.sh),
# pgai_temp_dir / pgai_mktemp (temp.sh), token_capture_merge_into_task_artifacts
# / token_record_model (token_capture.sh), get_release_state_field
# (wake_autonomous_scan.sh), provider_dispatch / provider_parse_output (the
# five-function provider interface — provider_claude.sh today), log()
# (wake_bootstrap.sh), _wd_build_governance_line (wake_governance_composer.sh,
# self-sourced below; it in turn calls read_order_resolve_role from
# read_order.sh), _wd_is_safeguard_refusal / _wd_provider_own_output /
# _wd_task_still_working (wake_safeguard_refusal.sh, self-sourced below),
# pgai_emit_error_contract (error_contract.sh), wd_install_git_boundary_guard
# (wake_guard_wiring.sh), agent_run_begin / agent_run_end (agent_run_reap.sh,
# self-sourced below), wd_codegraph_paragraph
# (wake_driver_codegraph.sh), _wd_build_task_prompt (wake_driver_prompt.sh), wd_provider_dispatch /
# wd_prompt_sessions_reset / wd_reserve_first_session_id / wd_call_ids_open / wd_call_ids_record /
# wd_call_ids_close (wake_driver_prompt_files.sh; these three self-sourced),
# wd_call_session_report / wd_recover_killed_call_usage / wd_recover_signal_stopped_call_usage /
# wd_recover_linger_stopped_call_usage (wake_driver_usage_recovery.sh, self-sourced),
# wd_done_linger_arm / wd_done_linger_due / wd_done_linger_log_stop / wd_done_linger_disarm
# (wake_done_linger.sh, which wake_task_budget.sh sources with _wd_epoch_now),
# _wd_run_provider_with_stack_flag_fallback (wake_driver_stack_fallback.sh, self-sourced),
# wd_cm_scripted_model_value / wd_cm_scripted_run (wake_cm_scripted.sh, self-sourced) — all defined before use.
#
# Telemetry-block safeguard retry: the optional documentation-feedback block
# is pure prompt-engineering instrumentation, so a provider safeguard
# refusing it must never take the whole wake down. wd_invoke_task's dispatch
# body routes through _wd_run_provider_with_telemetry_safeguard_retry (see
# its own header below) instead of the bare capture function.

# The governance composer, safeguard-refusal classifier, agent-run reaper, code-graph, prompt, prompt-file,
# usage-recovery, stack-flag fallback and scripted-CM stages are self-sourced here, not by wake_driver.sh, so
# they are defined however this stage is loaded (wake_task_state.sh does the same for atomic_write.sh).
# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as an absolute path, resolved once at load.
_WAKE_DRIVER_INVOKE_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_DRIVER_INVOKE_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_DRIVER_INVOKE_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _WAKE_DRIVER_INVOKE_LIB_DIR "${BASH_SOURCE[0]}"
# shellcheck source=wake_governance_composer.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_governance_composer.sh"
# shellcheck source=wake_safeguard_refusal.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_safeguard_refusal.sh"
# shellcheck source=agent_run_reap.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/agent_run_reap.sh"
# shellcheck source=wake_driver_codegraph.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_codegraph.sh"
# shellcheck source=wake_driver_prompt.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_prompt.sh"
# shellcheck source=wake_driver_prompt_files.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_prompt_files.sh"
# shellcheck source=wake_driver_usage_recovery.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_usage_recovery.sh"
# shellcheck source=wake_driver_stack_fallback.sh
source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_stack_fallback.sh"
# shellcheck source=wake_cm_scripted.sh
declare -F wd_cm_scripted_run >/dev/null || source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_cm_scripted.sh"
# shellcheck source=wake_driver_devtree.sh
declare -F wd_pollution_pre_snapshot >/dev/null || source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_driver_devtree.sh"
declare -F wd_liveness_stop_arm >/dev/null || source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_task_liveness_stop.sh"
declare -F wake_worktree_save_uncommitted >/dev/null || source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/wake_worktree_dirty.sh"
# The JSON field reads below go through pp_run_ops (wake_bootstrap.sh's,
# when this stage is loaded through the driver).
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=pp_run_ops.sh
    source "${_WAKE_DRIVER_INVOKE_LIB_DIR}/pp_run_ops.sh"
fi

# ---------------------------------------------------------------------------
# _wd_dispatch_without_wake_pass_env <wd_provider_dispatch args>... (private)
#
# wd_provider_dispatch with every CONFIG_LOADER_WAKE_PASS_ONLY_NAMES entry
# (config_loader.sh) un-exported for the call, so no dispatched agent, of
# any role, inherits a [wake] value only the wake's own pass reads. The wake
# shell keeps the values and re-exports each name it un-exported once the
# dispatch returns. Returns wd_provider_dispatch's status.
# ---------------------------------------------------------------------------
_wd_dispatch_without_wake_pass_env() {
  local _wd_wpe_name _wd_wpe_rc=0 _wd_wpe_hidden=()
  for _wd_wpe_name in ${CONFIG_LOADER_WAKE_PASS_ONLY_NAMES[@]+"${CONFIG_LOADER_WAKE_PASS_ONLY_NAMES[@]}"}; do
    [[ -v $_wd_wpe_name && "${!_wd_wpe_name@a}" == *x* ]] || continue
    export -n "$_wd_wpe_name"
    _wd_wpe_hidden+=("$_wd_wpe_name")
  done
  wd_provider_dispatch "$@" || _wd_wpe_rc=$?
  (( ${#_wd_wpe_hidden[@]} == 0 )) || export "${_wd_wpe_hidden[@]}"
  return "$_wd_wpe_rc"
}

# ---------------------------------------------------------------------------
# wd_provider_work_dir
#
# Print the directory the provider CLI starts in: the task's worktree
# (_task_worktree_path, from dynamic scope) when it is a directory, else the
# task folder (the folder holding task_status) -- a PM or CM task has no
# worktree. Prints nothing when neither is a directory; the CLI then starts
# in the wake's own directory. Never the dev tree the wake was started from.
# ---------------------------------------------------------------------------
wd_provider_work_dir() {
  local _dir="${_task_worktree_path:-}"
  [[ -n "$_dir" && -d "$_dir" ]] || _dir="${task_status:+${task_status%/*}}"
  [[ -n "$_dir" && -d "$_dir" ]] || return 0
  printf '%s\n' "$_dir"
}

# ---------------------------------------------------------------------------
# _wd_run_provider_and_capture_tokens (private)
#
# Provider-neutral orchestration around the two provider-owned interface
# calls: creates the raw-output/result-text temp files, calls
# provider_dispatch (through _wd_dispatch_without_wake_pass_env and
# wd_provider_dispatch, which writes the prompt files first when [providers]
# prompt_files is on) then provider_parse_output, resolves the model id to
# record (token_record_model when the output names none), merges usage into
# tokens.json via token_capture_merge_into_task_artifacts, and verifies the
# merge landed. The merge gets the call's own entry values: its session id
# (PROVIDER_SESSION_ID, else the usage record's session_id), exit code, elapsed seconds, killed flag (a SIGTERM
# reached the watchdog's wrapper subshell: _wd_call_terminated, set by its
# trap) and the session reader's report (wd_call_session_report), whose usage
# the merge records when the output did not parse. The session id is also
# added to the dispatch's call ids list (wd_call_ids_record), with or
# without token capture.
#
# Reads (dynamic scope, from wd_invoke_task's own locals, which are in turn
# process_one_task's locals): prompt selected_model model_source
# selected_effort effort_source task_id task_artifact_dir SUBAGENT LOG_FILE
# AGENT task_log_dir _wd_call_terminated _task_worktree_path task_status. Sets
# PROVIDER_AGENT_EXIT_CODE and PROVIDER_WORK_DIR (wd_provider_work_dir; globals).
# ---------------------------------------------------------------------------
_wd_run_provider_and_capture_tokens() {
  local _tc_raw_output _tc_result_text _tc_capture_dir
  _tc_capture_dir="$(pgai_temp_dir)/token_capture"
  mkdir -p "$_tc_capture_dir" 2>/dev/null || true
  _tc_raw_output="$(mktemp "${_tc_capture_dir}/raw_output.XXXXXX" 2>/dev/null || echo "")"
  _tc_result_text="$(mktemp "${_tc_capture_dir}/result_text.XXXXXX" 2>/dev/null || echo "")"

  local _tc_invocation_start
  _tc_invocation_start="$(date +%s)"

  set +e
  PROVIDER_SESSION_ID=""   # a call that never reaches provider_dispatch has none
  PROVIDER_WORK_DIR="$(wd_provider_work_dir)"   # where provider_dispatch starts the CLI
  if [[ -n "$_tc_raw_output" && -n "$_tc_result_text" ]]; then
    _wd_dispatch_without_wake_pass_env \
      "$prompt" \
      "${selected_model:-}" \
      "${model_source:-}" \
      "${selected_effort:-}" \
      "${effort_source:-}" \
      "$task_id" \
      "$LOG_FILE" \
      "$SUBAGENT" \
      "$_tc_raw_output"

    # provider_dispatch's own set+e/set-e pair (a global bash flag, not
    # function-scoped) leaves errexit reactivated here; re-assert set +e so
    # a failed provider_parse_output below cannot abort this function.
    set +e
    local _tc_usage_record _tc_parse_exit
    _tc_usage_record="$(provider_parse_output "$_tc_raw_output" "$_tc_result_text" "${selected_model:-}" 2>>"$LOG_FILE")"
    _tc_parse_exit=$?
    if [[ -f "$_tc_result_text" ]]; then
      { cat "$_tc_result_text"; [[ -z "$(tail -c 1 "$_tc_result_text")" ]] || echo; } >> "$LOG_FILE"  # always newline-ended
    fi

    # Compute elapsed seconds
    local _tc_elapsed
    _tc_elapsed=$(( $(date +%s) - _tc_invocation_start ))

    # Determine canonical model ID for tokens.json pricing lookups.
    local _tc_model _tc_canonical_model_id
    if command -v jq >/dev/null 2>&1; then
      _tc_canonical_model_id="$(printf '%s' "$_tc_usage_record" | jq -r '.canonical_model_id // ""' 2>/dev/null || echo "")"
    else
      _tc_canonical_model_id="$(pp_run_ops pgai_agent_kanban.lib.json_field "$_tc_usage_record" canonical_model_id 2>/dev/null || echo "")"
    fi
    if [[ -n "$_tc_canonical_model_id" ]]; then
      _tc_model="$_tc_canonical_model_id"
    else
      local _tc_raw_model="${selected_model:-unknown}"
      _tc_model="$(token_record_model "${selected_model:-}" 2>>"$LOG_FILE")"  # one line; "mapped" only when it differs
      if [[ "$_tc_model" != "$_tc_raw_model" ]]; then
        echo "[$(date -Iseconds)] wake(${AGENT}): token capture: mapped model shortname '${_tc_raw_model}' -> '${_tc_model}'" | tee -a "$LOG_FILE"
      fi
    fi

    local _tc_provider="${PROVIDER_NAME}"

    # Determine rc_version for tokens.json
    local _tc_rc_version
    _tc_rc_version="$(get_release_state_field "Active RC" 2>/dev/null || echo "none")"
    if [[ -z "$_tc_rc_version" || "$_tc_rc_version" == "none" ]]; then
      _tc_rc_version="none"
    fi

    # Merge usage into task artifacts/tokens.json, with this call's entry
    # values. On parse failure, _tc_usage_record is provider_parse_output's
    # captured:false sentinel: the merge marks this call captured:false and
    # keeps every earlier total and entry, and takes the call's usage from
    # its session report when the CLI kept records for it.
    local _tc_session_id="${PROVIDER_SESSION_ID:-}" _tc_report="" _tc_merge_exit=0
    if [[ -z "$_tc_session_id" ]]; then   # a provider that learns the id from its output prints it
      if command -v jq >/dev/null 2>&1; then
        _tc_session_id="$(printf '%s' "$_tc_usage_record" | jq -r 'if (.session_id | type) == "string" then .session_id else "" end' 2>/dev/null)" || _tc_session_id=""
      else
        _tc_session_id="$(pp_run_ops pgai_agent_kanban.lib.json_field --string-only "$_tc_usage_record" session_id 2>/dev/null)" || _tc_session_id=""
      fi
    fi
    wd_call_ids_record "$_tc_session_id"   # the returned ledger record's session_ids
    _tc_report="$(wd_call_session_report "$_tc_session_id")" || _tc_report=""
    if [[ $_tc_parse_exit -ne 0 && -n "$_tc_report" ]]; then
      echo "token capture: WARNING: parse_result failed (exit ${_tc_parse_exit}) — usage for ${task_id} recovered from session ${_tc_session_id}'s records" \
        | tee -a "$LOG_FILE" >&2
    elif [[ $_tc_parse_exit -ne 0 ]]; then
      echo "token capture: WARNING: parse_result failed (exit ${_tc_parse_exit}) — no usage captured for ${task_id}" \
        | tee -a "$LOG_FILE" >&2
    fi
    token_capture_merge_into_task_artifacts \
      "$_tc_usage_record" "$task_artifact_dir" \
      "$_tc_model" "$_tc_provider" "$SUBAGENT" "$_tc_elapsed" "$_tc_rc_version" \
      "${selected_effort:-}" "$_tc_session_id" "${PROVIDER_AGENT_EXIT_CODE:-}" "${_wd_call_terminated:-false}" \
      "$_tc_report" "" \
      2>>"$LOG_FILE" || _tc_merge_exit=$?

    # Verify tokens.json landed and determine capture status.
    if [[ -f "${task_artifact_dir}/tokens.json" ]]; then
      local _tc_was_captured
      if command -v jq >/dev/null 2>&1; then
        _tc_was_captured="$(jq -r '.captured | if . == null then true else . end' "${task_artifact_dir}/tokens.json" 2>/dev/null || echo "true")"
      else
        _tc_was_captured="$(pp_run_ops pgai_agent_kanban.lib.json_field --file --default true "${task_artifact_dir}/tokens.json" captured 2>/dev/null || echo "true")"
        _tc_was_captured="${_tc_was_captured,,}"
      fi
      # A dispatch the CLI refused before any work began still writes tokens.json (the attempt stays accounted for) but is never reported as success.
      if provider_dispatch_refused "$task_id"; then
        echo "token capture status: NOT STARTED (provider refused the dispatch before any work began) — tokens.json written for ${task_id}" | tee -a "$LOG_FILE" >&2
      elif [[ "$_tc_was_captured" == "false" && -n "$_tc_report" ]]; then
        echo "token capture status: RECOVERED (usage from the session records) — tokens.json written for ${task_id}" | tee -a "$LOG_FILE" >&2
      elif [[ "$_tc_was_captured" == "false" ]]; then
        echo "token capture status: INCOMPLETE (no usage emitted) — tokens.json written for ${task_id}" | tee -a "$LOG_FILE" >&2
      else
        echo "token capture status: success — tokens.json written for ${task_id}" | tee -a "$LOG_FILE" >&2
      fi
    else
      echo "token capture status: WARNING — tokens.json NOT found at ${task_artifact_dir}/tokens.json after merge (merge_exit=${_tc_merge_exit}, parse_exit=${_tc_parse_exit}) for ${task_id}" \
        | tee -a "$LOG_FILE" >&2
    fi

    rm -f "$_tc_raw_output" "$_tc_result_text" 2>/dev/null || true
  else
    # Temp file creation failed — fall back to plain invocation (no token capture)
    echo "token capture: WARNING: cannot create temp files under ${_tc_capture_dir} — token capture disabled for ${task_id}" \
      | tee -a "$LOG_FILE" >&2
    _wd_dispatch_without_wake_pass_env \
      "$prompt" \
      "${selected_model:-}" \
      "${model_source:-}" \
      "${selected_effort:-}" \
      "${effort_source:-}" \
      "$task_id" \
      "$LOG_FILE" \
      "$SUBAGENT" \
      ""
    wd_call_ids_record "${PROVIDER_SESSION_ID:-}"
  fi
  set -e
}

# ---------------------------------------------------------------------------
# _wd_run_provider_with_telemetry_safeguard_retry (private)
#
# CENSUS CLASS: CONVERT — a provider safeguard stopping a call that carries
# the optional documentation-feedback block carries zero risk to the shipped
# artefact (the block is pure prompt-engineering instrumentation; it
# contributes nothing to whether the task ships), so the stop must warn and
# continue, never stop the wake. See docs/blocking-site-census.md.
#
# Wraps _wd_run_provider_and_capture_tokens -- through
# _wd_run_provider_with_stack_flag_fallback (wake_driver_stack_fallback.sh),
# which retries a call whose CLI refused the stack flag once without it and
# is otherwise a pass-through -- with one narrowly-scoped retry.
# After the first call, whatever its exit status, it retries exactly once
# with `prompt` swapped for the copy without the block
# (_wd_prompt_sans_telemetry) when, and only when, all of these hold:
#   1. the block was in the prompt (_wd_telemetry_gate_active == true);
#   2. the provider's own output — the log past PROVIDER_OUTPUT_LOG_OFFSET,
#      which provider_dispatch records just after its argv dump, so never
#      the prompt or the dump (_wd_provider_own_output) — carries the
#      provider's safeguard stop and no timeout/network/auth/rate-limit
#      signature (_wd_is_safeguard_refusal);
#   3. the task's status.md State still reads WORKING (_wd_task_still_working);
#   4. no retry has run in this dispatch (_wd_safeguard_retry_ran, a
#      wd_invoke_task local).
# With prompt files on, the retry's files replace the first call's. A second
# stop after the block is gone is returned unchanged — never a third call.
#
# When the block was not injected (the default path, since the training
# gate is off by default), this function is a bare pass-through to
# _wd_run_provider_with_stack_flag_fallback: no output read, no pattern
# match, no extra log line.
#
# Runs inside the SAME watchdog wrapper wd_invoke_task applies to a single
# call, so the retry draws from the one MAX_TASK_SECONDS budget already in
# force rather than being granted a second budget of its own.
#
# Reads (dynamic scope, same as _wd_run_provider_and_capture_tokens, plus):
#   _wd_telemetry_gate_active _wd_prompt_sans_telemetry _wd_safeguard_retry_ran
#   task_status LOG_FILE AGENT task_id. Sets PROVIDER_AGENT_EXIT_CODE (global,
#   via _wd_run_provider_and_capture_tokens) and may overwrite `prompt`.
# ---------------------------------------------------------------------------
_wd_run_provider_with_telemetry_safeguard_retry() {
  if [[ "${_wd_telemetry_gate_active:-false}" != "true" ]]; then
    _wd_run_provider_with_stack_flag_fallback
    return 0
  fi

  PROVIDER_OUTPUT_LOG_OFFSET=""
  _wd_run_provider_with_stack_flag_fallback
  local _sr_first_exit="${PROVIDER_AGENT_EXIT_CODE:-0}" _sr_new_output=""
  [[ "${_wd_safeguard_retry_ran:-false}" != "true" ]] || return 0
  _sr_new_output="$(_wd_provider_own_output "${LOG_FILE:-}" "${PROVIDER_OUTPUT_LOG_OFFSET:-}")" || return 0

  # Not the provider's safeguard stop (a timeout, network, auth or rate-limit
  # failure, or anything else), or the task already left WORKING: follow the
  # existing path unchanged; PROVIDER_AGENT_EXIT_CODE is the call's own.
  _wd_is_safeguard_refusal "$_sr_new_output" && _wd_task_still_working "${task_status:-}" || return 0

  {
    echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: documentation-feedback block stopped by provider safeguard (exit ${_sr_first_exit}) -- verbatim provider output follows:"
    printf '%s\n' "$_sr_new_output"
    echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: skipping trace injection: provider safeguard"
  } | tee -a "$LOG_FILE" >/dev/null
  # CENSUS-ANCHOR: wake-driver-invoke-01
  pgai_emit_error_contract \
    "wake-driver-invoke-telemetry-safeguard" \
    "task ${task_id}: the provider's safeguard stopped the first call (exit ${_sr_first_exit}) while the optional documentation-feedback block was in the prompt and the task still read WORKING; the provider's own output carried its safeguard stop, not a timeout/network/auth/rate-limit signature." \
    "Read the verbatim provider output logged immediately above in ${LOG_FILE}. The task retried automatically without the block, so the retry asked for no task notes; no operator action is required unless this recurs across tasks -- if it does, reword the block built in _wd_build_task_prompt (team/scripts/lib/wake_driver_prompt.sh) so it still asks only for feedback on the task's documents." \
    2>&1 | tee -a "$LOG_FILE" >/dev/null

  _wd_safeguard_retry_ran=true
  prompt="$_wd_prompt_sans_telemetry"
  _wd_run_provider_with_stack_flag_fallback
  return 0
}

# ---------------------------------------------------------------------------
# _wd_refresh_project_lock_mtime
# Refresh the held per-project repo lock's mtime from the watchdog poll loop
# so a live mid-task chain's lock stays fresh (lock_provenance.sh, "Held-lock
# refresh"). _project_lock_file/_project_lock_fd are run_project_chain's
# locals via dynamic scope; blank outside a chain means nothing to refresh.
# Never takes or releases the flock, never fails the loop (always 0).
# ---------------------------------------------------------------------------
_wd_refresh_project_lock_mtime() {
  pgai_lock_refresh_held_mtime "${_project_lock_file:-}" "${_project_lock_fd:-}"
}

# ---------------------------------------------------------------------------
# wd_give_back_task_worktree <label> [<task_folder>]
# Gives back what a dispatch took when the task does not reach wd_finalize_task: a TESTER's
# PGAI_DEV_TREE_PATH, the task's worktree and the dev tree's branch (wd_devtree_restore <label>).
# With <task_folder>, the worktree's uncommitted work is first saved under its
# artifacts/block-evidence/ (wake_worktree_save_uncommitted); a worktree whose work cannot be saved is
# kept. The torn-down line is logged only after a teardown that returned 0. Returns 0.
# ---------------------------------------------------------------------------
wd_give_back_task_worktree() {
  local _label="$1" _evidence="${2:-}"
  [[ "${SUBAGENT:-}" != "tester" || -z "${_task_worktree_path:-}" ]] || export PGAI_DEV_TREE_PATH="${_canonical_dev_tree_path}"
  if [[ -n "${_task_worktree_path:-}" ]]; then
    if [[ -n "$_evidence" ]] && ! wake_worktree_save_uncommitted "$_evidence" "$_task_worktree_path" "task ${task_id}"; then
      log "task ${task_id}: WARNING: ${WAKE_WORKTREE_KEPT_REASON:-worktree ${_task_worktree_path} kept} (${_label})"
    elif teardown_task_worktree "$task_id" "${_canonical_dev_tree_path}"; then
      log "task ${task_id}: worktree torn down (${_label})"; _task_worktree_path=""
    else
      log "task ${task_id}: worktree teardown FAILED (left at ${_task_worktree_path})"
    fi
  fi
  wd_devtree_restore "$_label"
  return 0
}

wd_invoke_task() {
  local prompt
  local _wd_prompt_sans_telemetry="" _wd_prompt_sans_stack="" _wd_prompt_sans_stack_telemetry=""
  local _wd_telemetry_gate_active="false" _wd_safeguard_retry_ran=false   # the retry runs at most once per dispatch
  _wd_build_task_prompt

  # ## State is read again after the slow preparation steps: a task an operator retired, closed, blocked or
  # deleted meanwhile is not started, and its state, marker and finalize record stay as the operator left them.
  local _wd_state_now=""
  _wd_state_now="$(get_state "$task_status" 2>/dev/null)" || _wd_state_now=""
  if [[ "$_wd_state_now" != "BACKLOG" ]]; then
    log "task ${task_id}: ## State reads ${_wd_state_now:-nothing readable (status.md gone or unreadable)} after preparation, not BACKLOG; not starting it"
    wd_give_back_task_worktree "not started"
    LAST_TASK_FINAL_STATE="$_wd_state_now"
    return 3
  fi

  # A finalize record names the dispatch whose finalize wrote it; this one has
  # not finalized yet, so the previous record goes before the [A] is written.
  task_finalize_record_clear "$task_dir" \
    || log "task ${task_id}: WARNING: previous finalize record could not be removed ($(task_finalize_record_path "$task_dir" 2>/dev/null)); a DONE this dispatch reaches without finalize would skip the sweep's completion gate"

  # --- State transition: BACKLOG -> WORKING, marker [ ] -> [A] ---
  task_start_ts="$(date -u +%Y%m%dT%H%M%S)"
  mark_backlog "$task_id" "A"
  set_state "$task_status" "WORKING"
  log "task ${task_id}: transitioned to WORKING [A]"

  # --- Wake-stamp resolved model into status.md ## Model section ---
  # The wake holds the authoritative resolved model string here. Stamping before spawn makes the field an
  # execution record written by the party that knows, not a self-report from the agent (which cannot reliably
  # self-identify). Only ## Model is written; all other status fields are preserved. A scripted CM task
  # stamps 'none (scripted)' (wd_cm_scripted_model_value), and its model if the agent is dispatched after all.
  local _wd_model; _wd_model="$(wd_cm_scripted_model_value "${selected_model:-<provider default>}")"
  stamp_model_field "$task_status" "$_wd_model"; log "task ${task_id}: stamped ## Model = '${_wd_model}' into status.md"

  # --- Stale-artifact preservation on re-run ---
  _rotate_artifact() {
    local artifact_path="$1"
    if [[ ! -f "$artifact_path" ]]; then
      return 0
    fi
    local dir base n dest
    dir="$(dirname "$artifact_path")"
    base="$(basename "$artifact_path")"
    n=1
    while [[ -e "${dir}/${base}.previous-RUN-${n}" ]]; do
      (( n++ )) || true
    done
    dest="${dir}/${base}.previous-RUN-${n}"
    mv "$artifact_path" "$dest"
    log "task ${task_id}: stale artifact rotated: ${artifact_path} -> ${dest}"
  }
  _rotate_artifact "${task_artifact_dir}/report.md"
  _rotate_artifact "${task_artifact_dir}/gaps.md"

  log "starting task ${task_id} with subagent ${SUBAGENT} (role ${role})"

  # --- INVARIANT: _CURRENT_PROJECT must be set by run_project_chain ---
  if [[ -z "${_CURRENT_PROJECT:-}" ]]; then
    log "FATAL: _CURRENT_PROJECT unset in process_one_task — outer loop internal state lost"
    log "       Refusing to proceed; this would route a task to the wrong project."
    wd_give_back_task_worktree "FATAL early-exit"
    return 2
  fi

  # Export per-project/per-task env for subagents; PGAI_TASK_ID names the session for claim_next_bug_id's provenance record (pm-agent/lib/bug_scanner.py).
  export PGAI_PROJECT_ROOT="$(pp_project_root "$_CURRENT_PROJECT")" PGAI_TASK_ID="$task_id"
  export PGAI_PROJECT_NAME="$_CURRENT_PROJECT"
  export PGAI_TASKS_DIR="$(pp_tasks_dir "$_CURRENT_PROJECT")"
  # The project's integration test level (project.cfg [testing] integration_tests: off, standard or full),
  # for every role. Reported only: nothing in the wake reads it back to decide anything.
  export PGAI_INTEGRATION_TESTS="$(pp_integration_tests "$_CURRENT_PROJECT")"

  # Positive wake-context signal: "an agent wake is running this", read by
  # team/scripts/cm/release.sh to refuse --force (the operator-only ship
  # override) whenever an agent — CM's own automated release task included —
  # is the one invoking it. Set here as a positive signal, never inferred from
  # a TTY, a parent process name, or an incidental environment variable.
  export PGAI_AGENT_WAKE_ACTIVE=1

  # Activates the git remote-boundary guard for this dispatch; both
  # exported variables (PGAI_AGENT_ROLE, PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE)
  # are documented in wake_guard_wiring.sh, sourced by wake_driver.sh.
  wd_install_git_boundary_guard

  # --- Pre-dispatch /tmp litter snapshot ---
  _litter_snapshot_file="$(wake_bracket_pre_dispatch "$task_id")"

  # --- Pre-task pollution snapshot ---
  # Snapshot the canonical dev tree's porcelain state before the agent runs;
  # the diff is compared post-task to detect files left behind. A tree the
  # wake leaves alone (an operator's branch or uncommitted work) is not
  # watched. Best-effort: a failure logs a WARNING and never blocks the task
  # (wd_pollution_pre_snapshot, wake_driver_devtree.sh).
  wd_pollution_pre_snapshot || _pollution_snapshot_ok=false

  # --- Mark the agent run: every process it starts inherits its run id (agent_run_reap.sh) ---
  wd_prompt_sessions_reset   # the session ids file holds this dispatch's calls only
  agent_run_begin "$task_id" "${task_log_dir}/process-reap.log"

  # --- Invoke provider CLI (through the five-function provider interface) ---
  # Both paths below run the one dispatch body, _wd_run_dispatch_body. A task marked as a scripted CM
  # operation runs its script there instead (wd_cm_scripted_run, wake_cm_scripted.sh), which itself makes
  # the diagnosis dispatch after a failed run. The provider call is _wd_run_provider_with_telemetry_safeguard_retry,
  # which sets PROVIDER_AGENT_EXIT_CODE to the CLI exit code; its own header has the contract (the
  # one safeguard retry, the stack-flag fallback, the bare pass-through on the default path).
  #
  # Per-task hard preemption: when the armed limit is > 0 the invocation (retry
  # included -- it draws from this budget, never a second one) runs in a
  # background subshell launched under `set -m`. The armed limit is
  # run_project_chain's per-dispatch _task_timeout_budget_seconds -- the
  # smallest of MAX_TASK_SECONDS and the remaining project and batch budgets
  # (wake_task_budget.sh), so a task never outlives the batch that dispatched
  # it -- or the configured per-task limit alone when no chain set one
  # (wd_configured_max_task_seconds: unset reads as the registry default). Job control gives that subshell
  # -- and so the provider CLI and every tool it spawns -- its own process group
  # (PGID == the subshell's pid); an external re-exec could not carry this
  # shell's functions and dynamic scope into the child. At the deadline the
  # watchdog SIGTERMs the group, polls the GROUP (not the wrapper pid) through
  # KILL_GRACE_SECONDS, and SIGKILLs the group if anything survived. The
  # wrapper's SIGTERM handler only sets _wd_call_terminated, so token capture
  # (which records the call killed) and the exit-code file (124 on a kill)
  # finish after the group SIGTERM; a handler, unlike an ignored signal,
  # resets to default across exec, so the CLI itself still dies. Calls a
  # SIGKILL ended before their capture ran are merged after the group is
  # gone (wd_recover_killed_call_usage, below the watchdog block). The
  # _provider_* variables are process_one_task's locals, read by finalize's
  # wd_drain_provider_process_group to hold finalization until the group is
  # empty. While the poll loop runs it also refreshes the held project
  # lock's mtime every _PGAI_LOCK_HELD_REFRESH_INTERVAL_SECONDS
  # (_wd_refresh_project_lock_mtime above), so a live chain's lock never
  # ages into lock_provenance.sh's overdue-holder classification while a
  # task is running. An armed limit of 0 (every ceiling disabled) disables
  # all of it. process_one_task's _provider_timeout_seconds records the armed
  # limit so finalize reports the limit that fired, not MAX_TASK_SECONDS.
  # DISPATCH-LEDGER-BEGIN — sentinel comment marking the span a unit test
  # (team/tests/unit/test_wake_dispatch_ledger.py) extracts verbatim, through
  # the watchdog block below to DISPATCH-LEDGER-END, to exercise the ledger
  # writes with a stub provider. Purely a test-extraction anchor.
  # --- Dispatch ledger: open this task's span of the batch log ---
  # The provider's own stdout/stderr goes to LOG_FILE (the firing-scoped batch
  # log), not to the task's logs/ directory. Record which batch log this
  # dispatch writes and the byte offset its output starts at, so a later
  # reader (OVERWATCH's transient-error check) can tail exactly this task's
  # provider output. Best-effort: a ledger write failure is narrated and the
  # dispatch proceeds — the ledger informs a diagnosis, it never gates one.
  # The record names the session id reserved for the first call
  # (wd_reserve_first_session_id), corrected by wd_provider_dispatch when that
  # call does not run under it; each call adds its id to the call ids list
  # (wd_call_ids_*) that the returned record's session_ids is read from.
  local _dispatch_log_offset_start=0 _wd_call_ids_file="" _wd_call_ids=()
  if [[ -f "${LOG_FILE:-}" ]]; then
    _dispatch_log_offset_start="$(wc -c < "$LOG_FILE" 2>/dev/null || echo 0)"
  fi
  wd_call_ids_open
  wd_reserve_first_session_id
  if dispatch_record_append "$task_dir" "dispatched" "$LOG_FILE" "$_dispatch_log_offset_start" "" "" \
      "${PROVIDER_NEXT_SESSION_ID:-}"; then
    log "task ${task_id}: dispatch ledger: batch log ${LOG_FILE} from byte ${_dispatch_log_offset_start} (${task_log_dir}/dispatch.jsonl)"
  else
    log "WARNING: task ${task_id}: dispatch ledger write failed (${task_log_dir}/dispatch.jsonl); the transient-error check will skip this task until its next dispatch"
  fi

  # A signal stopping the wake from here to the disarm below marks the liveness record (its header).
  ! declare -F wd_liveness_stop_arm >/dev/null || wd_liveness_stop_arm "$task_id"
  # WATCHDOG-INVOKE-BEGIN
  # The dispatch body: the one call both paths below make to run the task.
  _wd_run_dispatch_body() {
    if [[ -n "${WD_CM_SCRIPTED_OPERATION:-}" ]]; then wd_cm_scripted_run; else _wd_run_provider_with_telemetry_safeguard_retry; fi
  }
  PROVIDER_AGENT_EXIT_CODE=0
  _task_killed=false
  # The post-terminal-state bound's state (wake_done_linger.sh, loaded with wake_task_budget.sh).
  local _wd_linger_limit=0 _wd_linger_status="" _wd_linger_record="" _wd_linger_ref="" _wd_linger_state=""
  local _wd_linger_since="" _wd_linger_stopped=false
  _provider_pgid=""; _provider_deadline_epoch=""; _provider_group_sigkilled=false
  local _max_task_cfg; _max_task_cfg="$(wd_configured_max_task_seconds)"
  _provider_timeout_seconds="${_task_timeout_budget_seconds:-${_max_task_cfg}}"
  [[ "${_provider_timeout_seconds}" =~ ^[0-9]+$ ]] || _provider_timeout_seconds="${_max_task_cfg}"
  if [[ "${_provider_timeout_seconds}" -gt 0 ]]; then
    local _limit="${_provider_timeout_seconds}" _grace="${KILL_GRACE_SECONDS:-30}" _timed_out=false
    local _limit_note=""
    if [[ "${_limit}" != "${_max_task_cfg}" ]]; then
      _limit_note="; capped from max_task_seconds=${_max_task_cfg}s by the remaining project/batch budget"
    fi
    log "task ${task_id}: per-task timeout active: ${_limit}s (kill grace: ${_grace}s; held lock mtime refreshed every ${_PGAI_LOCK_HELD_REFRESH_INTERVAL_SECONDS:-60}s${_limit_note})"

    # Temp file to receive the provider invocation exit code from the subshell.
    local _exit_code_file
    _exit_code_file="$(pgai_mktemp pgai_invoke_exit 2>/dev/null)" || _exit_code_file=""

    # Job control on for the launch only: the subshell leads a new process group.
    set -m
    (
      set +e; trap '_wd_call_terminated=true' TERM
      _wd_run_dispatch_body
      _sub_exit="${PROVIDER_AGENT_EXIT_CODE:-$?}"
      [[ -n "${_exit_code_file:-}" ]] && echo "${_sub_exit}" > "${_exit_code_file}"
    ) &
    _provider_pgid=$!
    set +m
    # Expose the group to the wake's exit trap (script_common.sh's
    # cleanup_on_exit): a SIGTERM/SIGINT/SIGHUP landing on the wake from here
    # on stops this group -- TERM, KILL_GRACE_SECONDS, KILL -- before the
    # pre-hook releases the project lock. Cleared once the group is empty
    # (below, or by finalize's drain) so a recycled pgid is never signalled.
    CLEANUP_ON_EXIT_PROCESS_GROUP="$_provider_pgid"
    # Watchdog: poll the wrapper about once a second until the wall clock
    # (_wd_epoch_now, wake_task_budget.sh) reaches an absolute deadline taken
    # at launch. Comparing against the clock rather than counting iterations
    # keeps the deadline honest under load: a slow iteration costs elapsed
    # time, never extra iterations. The wrapper, not the group, marks
    # completion: a stray left in the group is the finalize drain's to reap.
    # The held project lock's mtime is refreshed every _lock_refresh_every
    # seconds of wall-clock time; a non-positive interval disables it. Each
    # poll also asks wd_done_linger_due whether the task has been DONE or
    # WONT-DO for [wake] done_linger_seconds with the session still running;
    # if so the group is stopped below exactly as at the deadline, but the
    # call is not a timeout: _task_killed stays false and the task keeps its
    # state (wake_done_linger.sh).
    local _lock_refresh_every="${_PGAI_LOCK_HELD_REFRESH_INTERVAL_SECONDS:-60}"
    [[ "$_lock_refresh_every" =~ ^[0-9]+$ ]] || _lock_refresh_every=60
    local _launch_epoch _deadline_epoch _now_epoch _next_refresh_epoch
    _launch_epoch="$(_wd_epoch_now)"
    _deadline_epoch=$(( _launch_epoch + _limit ))
    _next_refresh_epoch=$(( _launch_epoch + _lock_refresh_every ))
    wd_done_linger_arm "${task_status:-}"
    while kill -0 "$_provider_pgid" 2>/dev/null; do
      _now_epoch="$(_wd_epoch_now)"
      (( _now_epoch < _deadline_epoch )) || break   # deadline reached
      if wd_done_linger_due "$_now_epoch"; then _wd_linger_stopped=true; break; fi
      if (( _lock_refresh_every > 0 && _now_epoch >= _next_refresh_epoch )); then
        _wd_refresh_project_lock_mtime
        _next_refresh_epoch=$(( _now_epoch + _lock_refresh_every ))
      fi
      sleep 1
    done

    if kill -0 "$_provider_pgid" 2>/dev/null; then
      # At the deadline (or the linger bound): SIGTERM the group, then poll the
      # GROUP through the grace window -- itself a wall-clock deadline, for the same reason.
      local _stop_epoch; _stop_epoch="$(_wd_epoch_now)"
      if [[ "${_wd_linger_stopped}" == "true" ]]; then
        wd_done_linger_log_stop "$_provider_pgid" "$_stop_epoch"
      else
        _provider_deadline_epoch="$_stop_epoch"
        log "task ${task_id}: timeout fired after $(( _provider_deadline_epoch - _launch_epoch ))s (limit ${_limit}s); sending SIGTERM to provider process group ${_provider_pgid}"
        _timed_out=true
      fi
      kill -TERM -- "-${_provider_pgid}" 2>/dev/null || true
      local _grace_deadline_epoch=$(( _stop_epoch + _grace ))
      while kill -0 -- "-${_provider_pgid}" 2>/dev/null; do
        (( $(_wd_epoch_now) < _grace_deadline_epoch )) || break
        sleep 1
      done
      if kill -0 -- "-${_provider_pgid}" 2>/dev/null; then
        log "task ${task_id}: grace period (${_grace}s) expired; provider process group ${_provider_pgid} still alive; sending SIGKILL to the group"
        kill -KILL -- "-${_provider_pgid}" 2>/dev/null || true
        _provider_group_sigkilled=true
      fi
    else
      _wd_linger_stopped=false   # the wrapper exited on its own after the last poll
    fi
    wd_done_linger_disarm

    # Collect the wrapper (suppress "Killed" noise on stderr).
    wait "$_provider_pgid" 2>/dev/null || true
    kill -0 -- "-${_provider_pgid}" 2>/dev/null || CLEANUP_ON_EXIT_PROCESS_GROUP=""

    # Read back the provider exit code (or 124 on timeout).
    local _raw_exit=""
    if [[ -n "${_exit_code_file:-}" && -f "${_exit_code_file}" ]]; then
      _raw_exit="$(cat "${_exit_code_file}" 2>/dev/null || echo "")"
      rm -f "${_exit_code_file}" 2>/dev/null || true
    fi
    if [[ "${_timed_out}" == "true" ]]; then
      PROVIDER_AGENT_EXIT_CODE=124
      _task_killed=true
    elif [[ -n "${_raw_exit}" && "${_raw_exit}" =~ ^[0-9]+$ ]]; then
      PROVIDER_AGENT_EXIT_CODE="${_raw_exit}"
    else
      # Could not read exit code from temp file — treat as unknown failure.
      PROVIDER_AGENT_EXIT_CODE=1
    fi
  else
    # Timeout disabled — run the dispatch body directly, unwatched. A
    # SIGTERM/SIGINT/SIGHUP stopping the wake meanwhile runs the exit trap
    # from inside this call, so the call's own capture never runs: the
    # trap's usage hook merges each unmerged call, marked killed, first.
    CLEANUP_ON_EXIT_USAGE_HOOK=wd_recover_signal_stopped_call_usage
    set +e
    _wd_run_dispatch_body
    set -e
    CLEANUP_ON_EXIT_USAGE_HOOK=""
  fi
  # WATCHDOG-INVOKE-END
  ! declare -F wd_liveness_stop_disarm >/dev/null || wd_liveness_stop_disarm
  [[ "${_task_killed}" != "true" ]] || wd_recover_killed_call_usage
  [[ "${_wd_linger_stopped}" != "true" ]] || wd_recover_linger_stopped_call_usage

  agent_exit="${PROVIDER_AGENT_EXIT_CODE:-0}"

  # --- Dispatch ledger: close the span now that the provider has exited ---
  local _dispatch_log_offset_end=""
  if [[ -f "${LOG_FILE:-}" ]]; then
    _dispatch_log_offset_end="$(wc -c < "$LOG_FILE" 2>/dev/null || echo "")"
  fi
  wd_call_ids_close _wd_call_ids
  dispatch_record_append "$task_dir" "returned" "$LOG_FILE" "$_dispatch_log_offset_start" \
    "$_dispatch_log_offset_end" "$agent_exit" ${_wd_call_ids[@]+"${_wd_call_ids[@]}"} \
    || log "WARNING: task ${task_id}: dispatch ledger close failed (${task_log_dir}/dispatch.jsonl); the open record still names the batch log"
  # DISPATCH-LEDGER-END

  # --- Reap the agent run (normal exit and timeout): no process it started outlives it ---
  agent_run_end "${KILL_GRACE_SECONDS:-30}" || true

  return 0
}
