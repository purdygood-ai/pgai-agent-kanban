#!/usr/bin/env bash
# team/scripts/lib/wake_dispatch_gates.sh
#
# Wake dispatch-gates stage: two checks every dispatch site of
# run_project_chain (wake_driver.sh) makes before it hands a task to the
# provider -- the chain's own dispatch loop, the idle pass's dispatch
# (wake_driver_idle.sh) and the post-discovery dispatch
# (wake_driver_discovery.sh). One of the single-concern lib stages
# wake_driver.sh sources, kept separate so the driver stays under the
# engine-decomposition line ceiling (team/scripts/lint_engine_size_dupe.py).
#
# Public entry points
# -------------------
#   wd_model_preflight_or_refuse <project_name> <model>
#       Runs provider_model_preflight for <model> (empty: the provider CLI's
#       default). Returns 0 when it passes. When it fails, logs the
#       "model-preflight FAILED" line, refuses dual-channel (error key
#       wake.model_preflight_failed; message and remedy name the model and
#       the [models.<provider>] <role> key of kanban.cfg it comes from) and
#       keeps one open operator-inbox entry for the project, role and model
#       (source "wake", written with --once, so later firings add no second
#       one), then returns 1. The queue is not touched; the caller skips the
#       dispatch. A failure the provider reports as a usage or rate limit
#       (PROVIDER_PREFLIGHT_FAILURE=limit) clears when the limit resets and
#       needs no config change, so it writes no contract and no entry, only
#       a log line saying the next firing retries. A failure the provider
#       reports as its CLI being unable to run (PROVIDER_PREFLIGHT_FAILURE=cli:
#       not installed, printing nothing, not logged in) is refused and kept
#       in the inbox the same way, but its log line, message, remedy and
#       entry name installing or logging in to the provider's CLI (the
#       provider's PROVIDER_PREFLIGHT_REMEDY when it set one) and never ask
#       for a model change; when the provider also sets
#       PROVIDER_PREFLIGHT_CAUSE=not-logged-in (its CLI reported itself
#       logged out) they name logging in to the CLI alone. A failure the
#       provider reports as its CLI being
#       below the version the model needs (PROVIDER_PREFLIGHT_FAILURE=
#       cli-too-old) is refused and kept in the inbox the same way, but its
#       log line, message, remedy and entry name updating the provider's CLI
#       (its PROVIDER_PREFLIGHT_REMEDY, e.g. `claude update`) and never ask
#       for a model change or name kanban.cfg. A check that timed out or met
#       an error that names no model (PROVIDER_PREFLIGHT_FAILURE=timeout or
#       provider) is refused and kept in the inbox the same way, but its log
#       line, message, remedy and entry ask to check the network and the
#       CLI's login and never ask for a model change. Any other kind
#       (rejected, or unset) is read as a rejected model. A limit covers a
#       passing provider error too (a 5xx, an overload). When the provider
#       also sets PROVIDER_PREFLIGHT_KEY_VARIABLE (a key-based setup, such as
#       a Codex model provider with an env_key, or a Claude CLI pointed at a
#       private model server with no token: there is no CLI login), the
#       log line, message, remedy and entry of a cli, timeout or provider
#       failure name that variable and the kanban root's secrets and
#       claude-env to set it in, and advise no login; the remedy is the
#       provider's PROVIDER_PREFLIGHT_REMEDY, else provider-status.sh. The
#       variable's value is never read.
#
#   wd_chain_budget_spent
#       In run_project_chain's frame (bash dynamic scoping: reads
#       WAKE_START_EPOCH, _project_start_epoch and _eff_project; writes
#       ELAPSED and STOP_REASON). Returns 0, with STOP_REASON naming the
#       budget, when the batch budget (MAX_RUNTIME_SECONDS) or the project's
#       own budget (_eff_project, from MAX_PROJECT_SECONDS) is spent, and 1
#       while both have time left. The chain's dispatch loop and the
#       post-discovery dispatch both ask it before dispatching, so neither
#       launches a task the watchdog would stop at once.
#
# Dependencies (must already be defined by the caller): log(),
# provider_model_preflight (provider_<name>.sh), wd_batch_budget_reached and
# wd_configured_max_runtime_seconds (wake_task_budget.sh), clock_epoch_into
# (path_builtins.sh), pp_project_root (project_paths.sh). error_contract.sh
# and operator_inbox_notice.sh are sourced from this file's directory when
# their functions are not yet defined.

_WAKE_DISPATCH_GATES_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_DISPATCH_GATES_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_DISPATCH_GATES_LIB_DIR="."
if ! declare -F pgai_emit_error_contract >/dev/null 2>&1; then
  # shellcheck source=error_contract.sh
  source "${_WAKE_DISPATCH_GATES_LIB_DIR}/error_contract.sh"
fi
if ! declare -F operator_inbox_notice >/dev/null 2>&1; then
  # shellcheck source=operator_inbox_notice.sh
  source "${_WAKE_DISPATCH_GATES_LIB_DIR}/operator_inbox_notice.sh"
fi
unset _WAKE_DISPATCH_GATES_LIB_DIR

# ---------------------------------------------------------------------------
# wd_model_preflight_or_refuse <project_name> <model>
# See the file header.
# ---------------------------------------------------------------------------
wd_model_preflight_or_refuse() {
  local project_name="$1" model="${2:-}" _pf_exit=0 _pf_next="fix model config and retry"
  PROVIDER_PREFLIGHT_FAILURE=""
  PROVIDER_PREFLIGHT_REMEDY=""
  PROVIDER_PREFLIGHT_CAUSE=""
  PROVIDER_PREFLIGHT_KEY_VARIABLE=""
  # `||`, not set +e: the provider may re-enable errexit.
  provider_model_preflight "$model" "${LOG_FILE:-/dev/stderr}" || _pf_exit=$?
  [[ $_pf_exit -ne 0 ]] || return 0
  local _pf_cli="${PROVIDER_CLI:-${PROVIDER_NAME:-provider}}" _pf_key="${PROVIDER_PREFLIGHT_KEY_VARIABLE:-}"
  local _pf_kind="${PROVIDER_PREFLIGHT_FAILURE:-}"
  [[ -z "$_pf_key" || ! "$_pf_kind" =~ ^(cli|timeout|provider)$ ]] || _pf_kind="key-${_pf_kind}"
  case "$_pf_kind" in
    key-cli) _pf_next="install the ${_pf_cli} CLI if it is missing, or set ${_pf_key} (the variable its API key is read from) to a key the provider accepts, and retry; the model config needs no change" ;;
    key-timeout|key-provider) _pf_next="check the network and that ${_pf_key} (the variable its API key is read from) holds a key the provider accepts, and retry; the model config needs no change" ;;
    cli)
      if [[ "${PROVIDER_PREFLIGHT_CAUSE:-}" == "not-logged-in" ]]; then
        _pf_next="the ${_pf_cli} CLI is not logged in: log in to it${PROVIDER_PREFLIGHT_REMEDY:+ (${PROVIDER_PREFLIGHT_REMEDY})} and retry"
      else
        _pf_next="install or log in to the ${_pf_cli} CLI and retry"
      fi
      ;;
    cli-too-old) _pf_next="update the ${_pf_cli} CLI${PROVIDER_PREFLIGHT_REMEDY:+ (${PROVIDER_PREFLIGHT_REMEDY})} and retry" ;;
    timeout|provider) _pf_next="check the network and the ${_pf_cli} CLI's login and retry; the model config needs no change" ;;
  esac
  log "project ${project_name}: model-preflight FAILED — skipping task processing for this wake (tasks remain queued; ${_pf_next})"
  _wd_refuse_model_preflight "$project_name" "$model"
  return 1
}

# ---------------------------------------------------------------------------
# _wd_refuse_model_preflight <project_name> <model>
# The refusal and the once-only operator-inbox entry for a failed model
# preflight, in the shape of _wake_refuse_missing_dev_tree (wake_project.sh).
# Always returns 0.
# ---------------------------------------------------------------------------
_wd_refuse_model_preflight() {
  local project_name="$1" model="${2:-}"
  local role="${AGENT:-wake}" provider="${PROVIDER_NAME:-${ACTIVE_PROVIDER:-provider}}"
  if [[ "${PROVIDER_PREFLIGHT_FAILURE:-}" == "limit" ]]; then
    log "project ${project_name}: the ${provider} model preflight met a usage or rate limit or a passing provider error, not a model problem: no operator-inbox entry; the next firing retries"
    return 0
  fi
  local root cfg key var subject origin remedy entry close_cmd message question answer cli key_var key_files
  root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-${TEAM_ROOT:-}}}"
  cfg="${root}/kanban.cfg"
  key="[models.${provider}] ${role}"
  var="PGAI_${role^^}_MODEL"
  if [[ -n "$model" ]]; then
    subject="model '${model}'"
    origin="set by ${key} (or its default) in ${cfg}, or by an exported ${var}"
    remedy="\${EDITOR:-vi} $(printf '%q' "$cfg")  # ${key} (or default) = ${model} is refused: set a model the ${provider} CLI accepts; an exported ${var} wins over the file"
  else
    subject="the ${provider} CLI's own default model"
    origin="used because ${key} and its default are both empty in ${cfg}"
    remedy="\${EDITOR:-vi} $(printf '%q' "$cfg")  # set ${key} (or default) to a model the ${provider} CLI accepts"
  fi
  message="wake(${role}): project ${project_name}: the ${provider} model preflight failed for ${subject}, ${origin}; no ${role} task is dispatched for this project until it passes, and its tasks stay queued. The model-preflight lines above give the cause."
  question="Project ${project_name}: the ${provider} model preflight fails for ${subject}, so no ${role} task runs. Change the model?"
  answer="Run ${remedy%%  #*}, set ${key} (or default) to a model the ${provider} CLI accepts, or export ${var}; the next firing runs the preflight again and dispatches once it passes."
  if [[ -n "${PROVIDER_PREFLIGHT_KEY_VARIABLE:-}" && "${PROVIDER_PREFLIGHT_FAILURE:-}" =~ ^(cli|timeout|provider)$ ]]; then
    # A key-based setup has no CLI login: the variable its API key is read from is what to check.
    key_var="${PROVIDER_PREFLIGHT_KEY_VARIABLE}"
    key_files="${root}/secrets or ${root}/claude-env"
    remedy="${PROVIDER_PREFLIGHT_REMEDY:-$(printf '%q' "${root}/scripts/provider-status.sh")  # shows whether ${key_var} is set: set it in ${key_files} to a key the ${provider} provider accepts; the model config needs no change}"
    if [[ "${PROVIDER_PREFLIGHT_FAILURE}" == "cli" ]]; then
      message="wake(${role}): project ${project_name}: the ${provider} CLI could not run for the model preflight of ${subject}, or the provider refused the API key read from ${key_var}: it is not installed, exits printing nothing, or the key in ${key_var} is missing or not accepted, and the model is not the cause; no ${role} task is dispatched for this project until the preflight passes, and its tasks stay queued. The model-preflight lines above give the cause."
      question="Project ${project_name}: the ${provider} CLI cannot run or the API key in ${key_var} is not accepted, so no ${role} task runs. Install the CLI or set ${key_var}?"
      answer="Install the ${provider} CLI if it is missing, or set ${key_var} to a key the provider accepts in ${key_files}; check with: ${remedy%%  #*}. The model config needs no change; the next firing runs the preflight again and dispatches once it passes."
    else
      message="wake(${role}): project ${project_name}: the ${provider} model preflight of ${subject} got no answer about the model (it timed out, or the provider reported an error that names no model, such as a lost network), so the model is not the cause; the provider reads its API key from ${key_var}. No ${role} task is dispatched for this project until the preflight passes, and its tasks stay queued. The model-preflight lines above give the cause."
      question="Project ${project_name}: the ${provider} model preflight gets no answer about ${subject} (network, or the API key in ${key_var}), so no ${role} task runs. Check the network and ${key_var}?"
      answer="Check the network to the ${provider} service and that ${key_var} holds a key the provider accepts (set it in ${key_files}); check with: ${remedy%%  #*}. The model config needs no change; the next firing runs the preflight again and dispatches once it passes."
    fi
  elif [[ "${PROVIDER_PREFLIGHT_FAILURE:-}" == "cli" ]]; then
    # The CLI never answered about the model, so the model is not the cause.
    cli="${PROVIDER_CLI:-$provider}"
    remedy="${PROVIDER_PREFLIGHT_REMEDY:-}"
    [[ -n "$remedy" ]] \
      || remedy="command -v $(printf '%q' "$cli")  # prints nothing: install the ${provider} CLI; prints a path: log in with its own login command"
    message="wake(${role}): project ${project_name}: the ${provider} CLI could not run for the model preflight of ${subject}: it is not installed, exits printing nothing, or is not logged in, and the model is not the cause; no ${role} task is dispatched for this project until the preflight passes, and its tasks stay queued. The model-preflight lines above give the cause."
    question="Project ${project_name}: the ${provider} CLI cannot run (not installed, or not logged in), so no ${role} task runs. Install it or log in?"
    answer="Install the ${provider} CLI if it is missing, or log in with its own login command: ${remedy}. The model config needs no change; the next firing runs the preflight again and dispatches once it passes."
    if [[ "${PROVIDER_PREFLIGHT_CAUSE:-}" == "not-logged-in" ]]; then
      # The CLI answered and said it is logged out: logging in is the fix.
      message="wake(${role}): project ${project_name}: the ${provider} CLI is not logged in, so the model preflight of ${subject} failed and the model is not the cause; no ${role} task is dispatched for this project until the CLI is logged in and the preflight passes, and its tasks stay queued. The model-preflight lines above give the CLI's answer."
      question="Project ${project_name}: the ${provider} CLI is not logged in, so no ${role} task runs. Log in to the ${provider} CLI?"
      answer="Log in to the ${provider} CLI: ${remedy}. The model config needs no change; the next firing runs the preflight again and dispatches once the CLI reports it is logged in."
    fi
  elif [[ "${PROVIDER_PREFLIGHT_FAILURE:-}" == "cli-too-old" ]]; then
    # The CLI runs but is older than the model needs: updating it is the fix.
    cli="${PROVIDER_CLI:-$provider}"
    remedy="${PROVIDER_PREFLIGHT_REMEDY:-}"
    [[ -n "$remedy" ]] \
      || remedy="$(printf '%q' "$cli") --version  # below the version the model needs: update the ${provider} CLI with its own update command"
    message="wake(${role}): project ${project_name}: the installed ${provider} CLI is older than ${subject} needs, so the model preflight failed and the model is not the cause; no ${role} task is dispatched for this project until the CLI is updated and the preflight passes, and its tasks stay queued. The model-preflight lines above give the installed and required versions."
    question="Project ${project_name}: the installed ${provider} CLI is too old for ${subject}, so no ${role} task runs. Update the ${provider} CLI?"
    answer="Update the ${provider} CLI: ${remedy}. The model config needs no change; the next firing runs the preflight again and dispatches once the installed CLI meets the required version."
  elif [[ "${PROVIDER_PREFLIGHT_FAILURE:-}" =~ ^(timeout|provider)$ ]]; then
    # The check got no answer about the model (no answer in time, or an error that names no model).
    cli="${PROVIDER_CLI:-$provider}"
    remedy="${PROVIDER_PREFLIGHT_REMEDY:-$(printf '%q' "$cli") --version}  # check the network to the ${provider} service and that the CLI is logged in; the model config needs no change"
    message="wake(${role}): project ${project_name}: the ${provider} model preflight of ${subject} got no answer about the model (it timed out, or the provider reported an error that names no model, such as a lost network), so the model is not the cause; no ${role} task is dispatched for this project until the preflight passes, and its tasks stay queued. The model-preflight lines above give the cause."
    question="Project ${project_name}: the ${provider} model preflight gets no answer about ${subject} (network or login), so no ${role} task runs. Check the network and the ${provider} login?"
    answer="Check the network to the ${provider} service and the CLI's login: ${remedy%%  #*}. The model config needs no change; the next firing runs the preflight again and dispatches once it passes."
  fi
  # BLOCK-WORTHY: a model the provider refuses, a provider CLI that cannot
  # run or is too old for the model, or a provider the check cannot reach,
  # fails every task dispatched on it, so this role dispatches
  # nothing for the project until the preflight passes; the queue is left
  # untouched and other projects run.
  # CENSUS-ANCHOR: wake-dispatch-gates-model-preflight-01
  pgai_emit_error_contract "wake.model_preflight_failed" "$message" "$remedy" "$project_name" || true
  if ! declare -F operator_inbox_notice >/dev/null 2>&1; then
    log "project ${project_name}: operator inbox entry for the failed model preflight not written: operator_inbox_notice is not loaded"
    return 0
  fi
  close_cmd="$(printf '%q' "${root}/scripts/inbox.sh") --project ${project_name} close --id"
  if entry="$(operator_inbox_notice "$root" "$project_name" "wake" "$question" \
    "Every ${role} wake for project ${project_name} skips task dispatch; its tasks stay queued and the wake log reads 'model-preflight FAILED'." \
    "${answer} Then close this entry: ${close_cmd} followed by this entry's INBOX ID.")"; then
    log "project ${project_name}: operator inbox entry ${entry} is open for the failed model preflight"
  else
    log "project ${project_name}: operator inbox entry for the failed model preflight not written: ${entry}"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# wd_chain_budget_spent
# See the file header.
# ---------------------------------------------------------------------------
wd_chain_budget_spent() {
  local _now _project_elapsed
  clock_epoch_into _now
  ELAPSED=$(( _now - ${WAKE_START_EPOCH:-$_now} ))
  if wd_batch_budget_reached "$ELAPSED"; then
    STOP_REASON="reached MAX_RUNTIME_SECONDS (batch) ($(wd_configured_max_runtime_seconds)s, batch_elapsed=${ELAPSED}s)"
    return 0
  fi
  # Each project gets its own elapsed budget, measured from its chain's start.
  _project_elapsed=$(( _now - ${_project_start_epoch:-$_now} ))
  if [[ "${_eff_project:-0}" -gt 0 && "$_project_elapsed" -ge "${_eff_project}" ]]; then
    STOP_REASON="reached MAX_PROJECT_SECONDS (project) (${_eff_project}s, project_elapsed=${_project_elapsed}s)"
    return 0
  fi
  return 1
}
