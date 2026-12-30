#!/usr/bin/env bash
# team/scripts/lib/wake_driver_prep.sh
# Task-preparation stage of the shared wake pipeline: pre-dispatch role
# assertion, per-agent debug log path, model selection, reasoning-effort
# resolution, task-state validation, prerequisite check, and the
# role-specific prompt reminder / per-project README line. Extracted from
# team/scripts/wake/claude.sh's process_one_task so the shared pipeline in
# wake_driver.sh stays under the 800-line-per-file ceiling. Behavior-
# preserving move: no log line, task-state write, or control-flow outcome
# changes as a result of this file existing.
#
# Public entry point
# -------------------
#   wd_prepare_task
#       Validates the task's Role/Assigned-Agent, resolves the dispatch
#       SUBAGENT, selects the model and reasoning effort, validates task
#       state, checks prerequisites, builds the role-specific prompt
#       reminder (wd_role_reminder) and per-project README line, and marks
#       a scripted CM operation (wd_cm_scripted_mark_task,
#       wake_cm_scripted.sh, sourced below). Always
#       returns 0 — matching the pre-decomposition monolith's own bare
#       `return 0` at each early-exit point verbatim (several tests extract
#       and run these lines in isolation, so the return code is part of the
#       preserved text, not a stage-boundary signal). The caller distinguishes
#       "already terminal" from "proceed" by checking whether
#       LAST_TASK_FINAL_STATE is non-empty after the call: every early-exit
#       path here sets it (BLOCKED, WAITING, or the current non-BACKLOG
#       state) before returning; the proceed path leaves it untouched
#       (still "" from process_one_task's own reset).
#   wd_block_task_without_status
#       Called before wd_prepare_task, for a task whose README is present.
#       A status.md that is missing or empty holds no ## State to read, so
#       the task is blocked through block_task_with_unreadable_state
#       (BLOCKED, ## Needs Human yes, Block Record invalid_state) and marked
#       [B] instead of being templated as BACKLOG and dispatched: a BLOCKED
#       task whose status.md was emptied keeps its human gate. Returns 0
#       when it blocked the task (LAST_TASK_FINAL_STATE=BLOCKED,
#       _chain_blocked_a_task=true), 1 -- writing nothing -- when status.md
#       has content, which wd_prepare_task's own state check then reads.
#   wd_role_reminder <subagent> [<cm-operation>]
#       Prints the role-specific reminder the wake prompt carries; nothing
#       for other values. CM's is chosen by <cm-operation>: release.sh's
#       exit-code contract for release or none given, an open-rc
#       prerequisite reminder for open-rc, a diagnosis reminder for
#       diagnosis (wake_cm_scripted.sh's diagnosis dispatch), and the shared
#       DONE sentence alone for any other operation.
#
# Contract: both functions are called from within process_one_task's own
# stack frame (never in a subshell) and rely on bash's dynamic scoping to
# read and write process_one_task's own `local` variables directly, exactly
# as the pre-decomposition monolith did when this code was inline.
# wd_prepare_task reads:
#   task_id task_readme task_status AGENT ACTIVE_PROVIDER _CURRENT_PROJECT
#   KANBAN_ROOT _debug_gate TEAM_ROOT PGAI_PROJECT_ROOT
# and writes (process_one_task-level locals the caller must have declared
# before calling this function):
#   role SUBAGENT selected_model model_source selected_effort effort_source
#   task_debug_log
# and (module-level globals, matching pre-decomposition behavior where these
# were assigned without `local` inside process_one_task):
#   role_reminder project_readme_line
# and WD_CM_SCRIPTED_OPERATION (wake_cm_scripted.sh's mark), reset on entry
# and set only on the proceed path.
# LAST_TASK_FINAL_STATE is the shared cross-task-result global already
# established by process_one_task itself. Every path that marks the task
# BLOCKED also sets _chain_blocked_a_task=true -- run_project_chain's local,
# again through dynamic scoping -- so the chain fires the on-BLOCK OVERWATCH
# nudge after releasing the repo lock, exactly as it does for a task the
# agent itself blocked (wd_finalize_task).
#
# Dependencies: get_role_from_readme / get_assigned_agent_from_readme /
# role_is_valid_agent / get_model_override_from_readme /
# get_cm_operation_from_readme / read_dispatch_readme_fields
# (wake_readme_meta.sh),
# set_state / set_block / normalize_status_file / get_state / mark_backlog /
# block_task_with_record / block_task_with_unreadable_state
# (wake_task_state.sh), check_prerequisites
# (wake_task_id_gate.sh), transition_task_state
# (wake_task_transition.sh), resolve_role_effort (config_loader.sh), log()
# (wake_bootstrap.sh), block_record_write / block_record_owner_role /
# block_record_evidence (block_record.sh, sourced by wake_bootstrap.sh) —
# all sourced by wake_common.sh before this file's function is called.
#
# Every BLOCKED exit here writes through block_task_with_record
# (wake_task_state.sh): ## State BLOCKED, ## Blockers, ## Needs Human yes and
# the task's ## Block Record with the reason code naming its cause —
# invalid_assignment (its evidence carries readme_unreadable=exit_<n> when
# the task README could not be read at all), invalid_effort_config or
# invalid_state — before the [B] queue marker; a refused record write is logged and never stops the
# block. A status.md whose ## State heading is missing or empty gets the
# heading inserted reading BLOCKED on every one of these exits, so the [B]
# marker never stands alone and the wake never exits on the write.

# The scripted-CM stage (wake_cm_scripted.sh), from this file's own
# directory -- BASH_SOURCE[0] by parameter expansion, so sourcing starts no
# process.
_WD_PREP_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WD_PREP_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WD_PREP_LIB_DIR="."
# shellcheck source=wake_cm_scripted.sh
source "${_WD_PREP_LIB_DIR}/wake_cm_scripted.sh"
unset _WD_PREP_LIB_DIR

wd_block_task_without_status() {
  [[ ! -s "$task_status" ]] || return 1
  block_task_with_unreadable_state "$task_id" "$task_status" "" "$AGENT" \
    || log "task ${task_id}: WARNING: ## State not written; queue marker set to [B] regardless"
  mark_backlog "$task_id" "B"
  LAST_TASK_FINAL_STATE="BLOCKED"
  _chain_blocked_a_task=true
  return 0
}

# Helper: the role-specific reminder the wake prompt carries for <subagent>
# (coder, writer, tester, cm, pm, po); prints nothing for any other value.
# For cm, <cm-operation> (the task README's cm_operation value, as
# get_cm_operation_from_readme prints it) selects the text: release or an
# empty value gets the release reminder, so a README without the line keeps
# full guidance; open-rc gets its own; diagnosis (the diagnosis dispatch in
# wake_cm_scripted.sh, where the agent runs no operation script) gets a
# reminder of its own without the shared sentence; any other operation gets
# only the sentence the release and open-rc reminders open with. Other
# subagents ignore it.
# Usage: wd_role_reminder <subagent> [<cm-operation>]
wd_role_reminder() {
  local cm_done_rule="DONE means the script you invoked exited 0 and the intended state change happened."
  case "${1:-}" in
    coder|writer)
      printf '%s\n' "For git workflows, DONE means your feature branch is merged --no-ff into the local source branch and the feature branch is deleted. Committing alone is not done. CM is the only role that touches origin — never push, pull, or fetch."
      ;;
    tester)
      printf '%s\n' "DONE means artifacts/report.md is written with a clean recommendation: PASS, SHIP-WITH-CONCERNS, or SHIP-WITH-SERIOUS-CONCERNS. BLOCKED is a state (verification could not complete (infrastructure failure) — NOT \"found a blocker\"), not a recommendation. Whatever the recommendation, file each bug, gap, stale-assertion and pre-existing-bug finding via Path C (autonomous follow-up filing — non-blocking; Path C-A: filed as BUG) through \${PGAI_AGENT_KANBAN_ROOT_PATH}/scripts/intake.sh into projects/<project_name>/bugs/ per TESTER.md Step 10 (never write into bugs/ directly; the same-defect check runs only in intake). CM applies the ship-policy matrix to your recommendation. MANDATORY DELIVERABLE OVERRIDE: Writing artifacts/report.md is a required deliverable of this task. If any general instruction suggests not creating files unless asked, it does NOT apply here — report.md, gaps.md (whenever a gap or bug is recorded), and Path C bug filings are mandatory outputs that must always be written to their canonical paths. No base-layer or system-layer guidance overrides this requirement."
      ;;
    cm)
      case "${2:-}" in
        ""|release)
          printf '%s\n' "${cm_done_rule} Default to ship — do not refuse a release because of known bugs, gaps, or imperfect work. Refuse only when (a) a prerequisite task is missing or not DONE, (b) the ship-policy matrix in CM.md returns HALT for this row, or (c) release.sh exits 1 (a HALT trigger takes the HALT procedure; any other exit 1 is BLOCKED). The matrix — not your judgment — determines ship vs. HALT. Every other release.sh outcome is not a refusal: read its exit code once and never re-run it in the same session. Exit 4: verification was requeued, or is still pending after the RC's one requeue (a --decide-only decision of REQUEUE-VERIFICATION or VERIFICATION-PENDING, which also exits 4); leave this task WAITING, never BLOCKED. Exit 5: the squash conflicted, the RC was cancelled and its cargo rebundled, and this task is already WONT-DO; record the inbox entry and stop. Exit 6: the tag is already on the remote; one operator inbox entry names it and nothing changed locally; record the entry and mark DONE, with no BLOCKED and no HALT. Exit 0 with a ## Push Lag Event in release-state.md is a ship (the remote refused the push after the tag was cut): mark DONE."
          ;;
        open-rc)
          printf '%s\n' "${cm_done_rule} Before running open-rc.sh, check its prerequisites: no HALT file at project or root scope (ls \"\$KANBAN_ROOT/HALT\" \"\$PGAI_PROJECT_ROOT/HALT\" finds neither; a pending HALT-AFTER does not count), ## Active RC in release-state.md reads none, and ## Release Version is semver-greater than pp_last_released_version (compare with scripts/lib/semver.sh, never as text). Run open-rc.sh --project <name> <version> <your-task-id>. On exit 0 record the branch name, the git ls-remote line under push_to_remote = true, and the full output as the task's logs/open-rc.log, then mark DONE. open-rc.sh writes no HALT: any non-zero exit is BLOCKED with Needs Human: yes and the exact error in ## Blockers."
          ;;
        diagnosis)
          printf '%s\n' "A diagnosis runs no operation script: the wake already ran it and recorded its exit. A diagnosis is done when the state CM.md gives that exit is written to status.md with its cause in ## Summary, without running an operation script."
          ;;
        *)
          printf '%s\n' "${cm_done_rule}"
          ;;
      esac
      ;;
    pm)
      printf '%s\n' "DONE means the JSON plan is written AND pm_materialize.py was invoked successfully. Writing the JSON alone is not done. The plan must include target_version for release workflows."
      ;;
    po)
      printf '%s\n' "DONE means three things landed: the requirements doc at projects/<name>/requirements/<target-version>-<slug>.md, the PM ticket folder, and the entry appended to pm_backlog.md. All three are required."
      ;;
  esac
}

wd_prepare_task() {
  WD_CM_SCRIPTED_OPERATION=""
  # Every README section the readers below use, read in one start
  # (read_dispatch_readme_fields); each reader decides from it as from its
  # own read, and reads the file alone when this read could not use it.
  local -a readme_fields=()
  read_dispatch_readme_fields readme_fields "$task_readme"
  # --- Pre-dispatch assertion ---
  # Role is the capability descriptor; Assigned Agent (when present) selects
  # the executing subagent. Neither may fail open to CODER: a missing or
  # invalid Role, or an Assigned Agent that is invalid or does not match the
  # queue this task was pulled from, blocks dispatch entirely. A README the
  # readers cannot read is blocked as that, never as a missing Role.
  local assigned_agent="" dispatch_role invalid_assignment_reason="" readme_read_rc=0 readme_evidence=()
  role="$(get_role_from_readme "$task_readme" readme_fields)" || readme_read_rc=$?
  [[ $readme_read_rc -ne 0 ]] || assigned_agent="$(get_assigned_agent_from_readme "$task_readme" readme_fields)" \
    || readme_read_rc=$?

  if [[ $readme_read_rc -ne 0 ]]; then
    invalid_assignment_reason="${task_readme} could not be read (README reader exit ${readme_read_rc}), so its ## Role and ## Assigned Agent are unknown; check that the file is readable by the wake's user and is UTF-8 text: ls -l ${task_readme}"
    readme_evidence=("readme_unreadable=exit_${readme_read_rc}")
  elif ! role_is_valid_agent "$role"; then
    invalid_assignment_reason="Role '${role:-<missing>}' in ${task_readme} is missing or not a recognized role (CODER, WRITER, CM, TESTER, PO, PM)."
  elif [[ -n "$assigned_agent" ]]; then
    if ! role_is_valid_agent "$assigned_agent"; then
      invalid_assignment_reason="Assigned Agent '${assigned_agent}' in ${task_readme} is not a recognized role (CODER, WRITER, CM, TESTER, PO, PM)."
    elif [[ "$assigned_agent" != "${AGENT^^}" ]]; then
      invalid_assignment_reason="Assigned Agent '${assigned_agent}' in ${task_readme} does not match the queue this task was dispatched from ('${AGENT}')."
    fi
  fi

  if [[ -n "$invalid_assignment_reason" ]]; then
    log "task ${task_id} failed pre-dispatch assertion: ${invalid_assignment_reason}"
    block_task_with_record "$task_id" "$task_status" invalid_assignment \
      "$(block_record_owner_role "$task_status" "$role" "$AGENT")" \
      "INVALID_TASK_ASSIGNMENT: ${invalid_assignment_reason}" \
      "$(block_record_evidence --diag-log "${LOG_FILE:-}")" "${readme_evidence[@]}" \
      || log "task ${task_id}: WARNING: ## State not written; queue marker set to [B] regardless"
    mark_backlog "$task_id" "B"
    LAST_TASK_FINAL_STATE="BLOCKED"
    _chain_blocked_a_task=true
    return 0
  fi

  # Assigned Agent, when present and validated above, selects the executing
  # subagent; Role remains the capability descriptor and is not required to
  # match it. When Assigned Agent is absent, Role selects the subagent —
  # this is the byte-identical path for normal, well-formed tasks.
  dispatch_role="${assigned_agent:-$role}"
  case "$dispatch_role" in
    CODER)  SUBAGENT="coder" ;;
    WRITER) SUBAGENT="writer" ;;
    CM)     SUBAGENT="cm" ;;
    TESTER) SUBAGENT="tester" ;;
    PO)     SUBAGENT="po" ;;
    PM)     SUBAGENT="pm" ;;
  esac

  # --- Per-agent debug log path (per-project) ---
  # Route to projects/<project>/logs/debug/<agent>.log to match the
  # wake_common.sh substrate (last-def-wins). Falls back to the global path
  # only if _CURRENT_PROJECT is somehow unset.
  # Writes are gated on _debug_gate; no writes when gate is false.
  local _proj_debug_root="${KANBAN_ROOT}/logs/debug"
  if [[ -n "${_CURRENT_PROJECT:-}" ]]; then
    _proj_debug_root="${KANBAN_ROOT}/projects/${_CURRENT_PROJECT}/logs/debug"
  fi
  case "$SUBAGENT" in
    pm)       task_debug_log="${_proj_debug_root}/pm.log" ;;
    po)       task_debug_log="${_proj_debug_root}/po.log" ;;
    coder)    task_debug_log="${_proj_debug_root}/coder.log" ;;
    writer)   task_debug_log="${_proj_debug_root}/writer.log" ;;
    tester)   task_debug_log="${_proj_debug_root}/tester.log" ;;
    cm)       task_debug_log="${_proj_debug_root}/cm.log" ;;
    overwatch) task_debug_log="${_proj_debug_root}/overwatch.log" ;;
    *)        task_debug_log="${_proj_debug_root}/${SUBAGENT}.log" ;;
  esac
  if [[ "${_debug_gate}" == "true" ]]; then
    mkdir -p "$(dirname "$task_debug_log")"
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) [${task_id}] wake: dispatching to ${SUBAGENT} (role=${role} project=${_CURRENT_PROJECT:-unknown})" >> "$task_debug_log"
  fi

  # --- Model Selection ---
  # Resolution order (roles/PM.md "Model overrides" 3-tier chain,
  # highest wins):
  #   1. Task-level ## Model Override in task README
  #   2. PGAI_<ROLE>_MODEL env — populated by config_loader.sh before wake
  #      runs from kanban.cfg (operator export > [models.<provider>] <role>
  #      > [models.<provider>] default), or set manually by the operator
  #   3. Provider CLI default (empty selected_model; warning logged below)
  local model_override agent_upper agent_model_var
  agent_upper="${AGENT^^}"
  agent_model_var="PGAI_${agent_upper}_MODEL"

  model_override="$(get_model_override_from_readme "$task_readme" readme_fields)"
  if [[ -n "${model_override:-}" ]]; then
    selected_model="$model_override"
    model_source="task force override"
  elif [[ -n "${!agent_model_var:-}" ]]; then
    selected_model="${!agent_model_var}"
    model_source="PGAI_${agent_upper}_MODEL env"
  else
    log "no model configured (role unset and [models.${ACTIVE_PROVIDER}] default empty) - provider CLI default will be used"
    selected_model=""
    model_source="provider CLI default for ${SUBAGENT}"
  fi

  # --- Reasoning-Effort Resolution ---
  # Resolution order (mirrors the Model Selection block above;
  # roles/PM.md "Model overrides" tier discipline, narration-source parity):
  #   1. PGAI_<ROLE>_EFFORT env — populated by config_loader.sh's load_config
  #      from [providers] llm_effort cfg or an operator-exported env var
  #   2. Neither set — absent (selected_effort empty; no --effort flag passed,
  #      byte-identical to today).
  # resolve_role_effort() re-derives both value and winning source in one call
  # (config_loader.sh already exported PGAI_<ROLE>_EFFORT during load_config;
  # calling it again here is how the wake lane recovers the narration source,
  # exactly as documented in config_loader.sh's per-role export loop).
  local _effort_resolved _effort_resolve_exit
  set +e
  _effort_resolved="$(resolve_role_effort "${AGENT}")"
  _effort_resolve_exit=$?
  set -e
  if [[ $_effort_resolve_exit -ne 0 ]]; then
    log "ERROR: task ${task_id}: invalid reasoning-effort configuration for role '${AGENT}' — see stderr above"
    block_task_with_record "$task_id" "$task_status" invalid_effort_config \
      "$(block_record_owner_role "$task_status" "$role" "$AGENT")" \
      "Invalid reasoning-effort configuration for role '${AGENT}'. Check [providers] llm_effort in kanban.cfg or PGAI_${agent_upper}_EFFORT." \
      "$(block_record_evidence --diag-log "${LOG_FILE:-}")" \
      || log "task ${task_id}: WARNING: ## State not written; queue marker set to [B] regardless"
    mark_backlog "$task_id" "B"
    LAST_TASK_FINAL_STATE="BLOCKED"
    _chain_blocked_a_task=true
    return 0
  fi
  selected_effort="${_effort_resolved%%|*}"
  effort_source="${_effort_resolved#*|}"

  # errexit is on again here, so a failed read must not be a bare
  # assignment: a status.md with no ## State heading reads as "" and is
  # blocked below like any other unreadable state, and the chain moves on.
  local current_state
  current_state="$(get_state "$task_status" 2>/dev/null)" || current_state=""
  case "$current_state" in
    BACKLOG|WAITING|WORKING|BLOCKED|DONE|WONT-DO) ;;
    *)
      log "task ${task_id} has invalid state: ${current_state:-<none>}"
      # Writes ## State BLOCKED (inserting a missing heading), Blockers,
      # Needs Human and the invalid_state Block Record before the marker.
      block_task_with_unreadable_state "$task_id" "$task_status" "$current_state" "$role" "$AGENT" \
        || log "task ${task_id}: WARNING: ## State not written; queue marker set to [B] regardless"
      mark_backlog "$task_id" "B"
      LAST_TASK_FINAL_STATE="BLOCKED"
      _chain_blocked_a_task=true
      return 0
      ;;
  esac

  # --- Marker self-correction for a task rediscovered off BACKLOG ---
  # get_first_pending_task serves only a task whose ## State reads BACKLOG
  # or cannot be read (an unreadable one is blocked above), so a valid
  # non-BACKLOG state here means ## State changed between selection and
  # preparation. The task is not prepared: its state is left as it reads,
  # and its marker is re-rendered from that state, since team/SOP-core.md
  # ("Per-Agent Queues and Marker Correctness") makes status.md the single
  # truth and the marker its rendering.
  if [[ "$current_state" != "BACKLOG" ]]; then
    log "task ${task_id} is not BACKLOG (${current_state}); normalizing marker and skipping"
    case "$current_state" in
      BLOCKED|WAITING|WORKING|DONE|WONT-DO)
        # The task's own state is not changing here — current_state is
        # already what ## State reads — so routing it through
        # transition_task_state simply re-derives and re-writes the one
        # marker that state maps to, instead of a second, independently
        # chosen mark_backlog call. WORKING renders [A]: a run that holds
        # the task keeps it, and one with no live process is reset to
        # BACKLOG by the stale-[A] reconciliation (reconcile_stale_active).
        # A failure leaves both surfaces exactly as they were
        # (transition_task_state's own atomicity contract); the task is
        # still skipped this wake either way, and the next normalization
        # pass gets another chance.
        transition_task_state "$task_id" "$task_status" "$current_state" \
          || log "task ${task_id} WARNING: marker normalization failed; status.md/marker left as they were (no partial update)"
        ;;
    esac
    LAST_TASK_FINAL_STATE="$current_state"
    return 0
  fi

  # --- Check prerequisites ---
  local unsatisfied_prereqs prereq_exit
  unsatisfied_prereqs=""
  prereq_exit=0
  set +e
  unsatisfied_prereqs=$(check_prerequisites "$task_readme")
  prereq_exit=$?
  set -e

  if [[ $prereq_exit -ne 0 ]]; then
    log "task ${task_id} has unsatisfied prerequisites; transitioning to WAITING"
    log "unsatisfied: $(echo "$unsatisfied_prereqs" | tr '\n' ' ')"
    set_state "$task_status" "WAITING"
    set_block "$task_status" "Blockers" "Waiting on prerequisites: $(echo "$unsatisfied_prereqs" | tr '\n' ' ')"
    set_block "$task_status" "Needs Human" "no"
    normalize_status_file "$task_status"
    mark_backlog "$task_id" "W"
    LAST_TASK_FINAL_STATE="WAITING"
    return 0
  fi

  # Build role-specific reminder (wd_role_reminder, above); a CM task's
  # reminder follows the cm_operation its README names. An unreadable
  # README reads as no operation, which keeps the release reminder.
  local cm_operation=""
  if [[ "$SUBAGENT" == "cm" ]]; then
    cm_operation="$(get_cm_operation_from_readme "$task_readme" readme_fields)" || cm_operation=""
  fi
  role_reminder="$(wd_role_reminder "$SUBAGENT" "$cm_operation")"
  # The scripted-operation mark (wake_cm_scripted.sh); nothing reads it with
  # [release] scripted_cm false, absent or invalid.
  wd_cm_scripted_mark_task "$role" "$SUBAGENT" "$cm_operation" "$task_readme" \
    "$PGAI_PROJECT_ROOT" "$KANBAN_ROOT" "$task_id"

  # --- Per-project README line ---
  project_readme_line=""
  local _proj_readme _team_readme _proj_real _team_real
  _proj_readme="${PGAI_PROJECT_ROOT}/README.md"
  _team_readme="${TEAM_ROOT}/README.md"
  if [[ -f "$_proj_readme" ]]; then
    _proj_real="$(realpath "$_proj_readme" 2>/dev/null || echo "$_proj_readme")"
    _team_real="$(realpath "$_team_readme" 2>/dev/null || echo "$_team_readme")"
    if [[ "$_proj_real" != "$_team_real" ]]; then
      project_readme_line=" and your project README at ${_proj_readme}"
    fi
  fi
  unset _proj_readme _team_readme _proj_real _team_real

  return 0
}
