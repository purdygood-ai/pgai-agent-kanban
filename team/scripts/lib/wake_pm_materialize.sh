#!/usr/bin/env bash
# team/scripts/lib/wake_pm_materialize.sh
# PM plan stage of the wake's task finalization: once a PM task reads DONE,
# run the plan materializer on the plan the task left, and keep the task DONE
# only when its plan became tasks. Sourced by wake_driver_finalize.sh, which
# calls it after the queue-write repo-lock check and before the queue marker,
# the block trigger and the finalize record, so all three follow the state
# this stage leaves.
#
# Public entry point
# -------------------
#   wd_pm_materialize_or_block <task_id> <task_dir> <task_artifact_dir> <task_status>
#       Runs pm_materialize.py on <task_artifact_dir>/plan.json, or, when
#       there is none, on the first other *plan*.json there by name (a hidden
#       file is not a plan), with --requirements-path when the PM README's
#       ## Inputs names the requirement, logging and echoing its output.
#       Returns 0 when the PM task stays DONE, 1 after it set the task BLOCKED.
#
#       The plan ends without tasks -- and the task is blocked -- when the PM
#       README names a requirement file and one of these holds:
#         - the materializer exits with a code other than 0 and 2;
#         - it exits 0, its "Tasks created:" line reports no task (a task
#           counts whether it got a new folder or took over a cancelled one),
#           and the requirement's ## Status is not closed (done, wont-do,
#           duplicate or an alias of one: pgai_agent_kanban.lib.terminal_states
#           closed-map);
#         - there is no plan file, no other task of the project that can still
#           carry the release holds the requirement's ## Target Version under
#           ## Release Version (closed PM tasks left out, one open task or
#           tasks all DONE count, a WONT-DO among closed ones is a cancelled
#           release), and the requirement is not closed.
#       Exit 2 (the plan was already materialized), created tasks, a closed
#       requirement (a question-only plan closes its bundle) or a PM README
#       naming no requirement file leave the task DONE. The block is written
#       through block_task_with_record with reason agent_unclassified and
#       owner PM, and ## Blockers holds the materializer's own message, so
#       block triage requeues the PM task with that message quoted.
#
# Contract: reads KANBAN_ROOT, PGAI_PROJECT_ROOT, TASKS_ROOT and LOG_FILE
# from the caller's environment. Dependencies: log() (wake_bootstrap.sh),
# block_task_with_record and get_state (wake_task_state.sh), read_md_field
# (md_field.sh), block_record_evidence (block_record.sh), pp_run_ops
# (pp_run_ops.sh) and _intake_requirement_path (wake_lifecycle.sh) -- the last
# four self-sourced when the caller has not loaded them.

[[ "${BASH_SOURCE[0]}" == */* ]] && _WD_PM_LIB_DIR="${BASH_SOURCE[0]%/*}" || _WD_PM_LIB_DIR="."
source "${_WD_PM_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _WD_PM_LIB_DIR "${BASH_SOURCE[0]}"
declare -F pp_run_ops >/dev/null || source "${_WD_PM_LIB_DIR}/pp_run_ops.sh"
# shellcheck source=md_field.sh
declare -F read_md_field >/dev/null || source "${_WD_PM_LIB_DIR}/md_field.sh"
declare -F block_record_evidence >/dev/null || source "${_WD_PM_LIB_DIR}/block_record.sh"
# shellcheck source=wake_lifecycle.sh
declare -F _intake_requirement_path >/dev/null || source "${_WD_PM_LIB_DIR}/wake_lifecycle.sh"

# _wd_pm_requirement_path <task_dir> — the requirement file the PM README
# names: the first "- /absolute/path.md" bullet under ## Inputs (pm-agent.sh
# writes it there), read to the end of the line so a path holding spaces is
# whole (_intake_requirement_path), printed only when the file exists.
_wd_pm_requirement_path() {
  local _path
  [[ -f "$1/README.md" ]] || return 0
  _path="$(_intake_requirement_path "$1/README.md")" || return 0
  [[ -f "$_path" ]] && printf '%s\n' "$_path"
  return 0
}

# _wd_pm_requirement_closed <requirement> — 0 when its ## Status reads as a
# closed state (the first word, any case), 1 otherwise. A "##" line inside a
# closed fenced code block (a sample the file shows) is not a heading; a fence
# never closed hides nothing.
_wd_pm_requirement_closed() {
  local _status="" _state _reads_as
  read -r _status _ <<< "$(read_md_field --closed-fences "$1" Status 2>/dev/null)" || true
  _status="${_status,,}"
  [[ -n "$_status" ]] || return 1
  while read -r _state _reads_as; do
    [[ "$_status" == "$_state" ]] && return 0
  done < <(pp_run_ops pgai_agent_kanban.lib.terminal_states closed-map 2>/dev/null)
  return 1
}

# _wd_pm_task_dirs <tasks_root> — print one task folder name per line (queues/ excluded).
_wd_pm_task_dirs() {
  local _dir
  for _dir in "$1"/*/; do
    [[ -d "$_dir" ]] || continue
    _dir="${_dir%/}"
    [[ "${_dir##*/}" == "queues" ]] || printf '%s\n' "${_dir##*/}"
  done
}

# _wd_pm_version <text> — the X.Y.Z in <text> (so v1.2.3, 1.2.3 and ai_v1.2.3 match), or nothing.
_wd_pm_version() {
  [[ "$1" =~ ([0-9]+\.[0-9]+\.[0-9]+) ]] && printf '%s\n' "${BASH_REMATCH[1]}"
  return 0
}

# _wd_pm_has_queue_line <tasks_root> <task_id> — 0 when a queue file under
# <tasks_root>/queues/ holds a line for <task_id>, whatever its marker.
_wd_pm_has_queue_line() {
  grep -qsE -- "^[[:space:]]*-[[:space:]]+\[[^]]*\][[:space:]]+${2//./\\.}([[:space:]]|\$)" "$1"/queues/*.md
}

# _wd_pm_version_has_tasks <tasks_root> <requirement> <pm_task_id> [queued] — 0
# when tasks that can still carry the release hold the requirement's ## Target
# Version (read past closed fenced samples, as above) under ## Release Version.
# Of the tasks other than <pm_task_id> that hold it, a closed (DONE or WONT-DO)
# PM-* task is left out; then one task in any other state (a missing status.md
# included) means yes, and so do tasks all DONE; a single WONT-DO among closed
# ones means the release was cancelled, and no task at all means no. Only the
# folders whose version matches have their state read.
# With the fourth argument "queued" the answer is narrower: yes only when one
# of those tasks is in a state other than DONE or WONT-DO and has a queue line
# (a ticket folder a stopped plan left without one, or an approval gate whose
# README carries ## Retired, does not count), and tasks all DONE mean no.
_wd_pm_version_has_tasks() {
  local _want _name _have _state _done=1 _cancelled=1
  _want="$(_wd_pm_version "$(read_md_field --closed-fences "$2" "Target Version" 2>/dev/null)")"
  [[ -n "$_want" ]] || return 1
  while IFS= read -r _name; do
    [[ "$_name" == "$3" && -n "$3" ]] && continue
    _have="$(_wd_pm_version "$(read_md_field "$1/${_name}/README.md" "Release Version" 2>/dev/null)")"
    [[ "$_have" == "$_want" ]] || continue
    _state="$(get_state "$1/${_name}/status.md" 2>/dev/null)" || _state=""
    case "$_state" in
      DONE) [[ "$_name" == PM-* ]] || _done=0 ;;
      WONT-DO) [[ "$_name" == PM-* ]] || _cancelled=0 ;;
      *)
        if [[ "${4:-}" == queued ]]; then
          _wd_pm_has_queue_line "$1" "$_name" || continue
          [[ "$_name" != HUMAN-APPROVE-* || -z "$(read_md_field "$1/${_name}/README.md" Retired 2>/dev/null)" ]] \
            || continue
        fi
        return 0
        ;;
    esac
  done < <(_wd_pm_task_dirs "$1")
  [[ "${4:-}" != queued && $_done -eq 0 && $_cancelled -eq 1 ]]
}

# _wd_pm_message <output> — the materializer's own message, on one line: the
# value of its error contract's "message:" line when it printed one; else the
# text of every "ERROR: " it printed, each from after the marker up to the next
# line that starts with "[pm-materialize]", its lines trimmed and joined with
# spaces; else its last line.
_wd_pm_message() {
  local _line _last="" _message="" _errors="" _part _in_error=0
  while IFS= read -r _line; do
    [[ -n "${_line//[[:space:]]/}" ]] || continue
    _last="$_line"
    [[ "$_line" =~ ^message:[[:space:]]*(.*)$ ]] && _message="${BASH_REMATCH[1]}"
    if [[ "$_line" == *"ERROR: "* ]]; then
      _in_error=1
      _part="${_line#*ERROR: }"
    elif [[ "$_line" == "[pm-materialize]"* ]] || (( ! _in_error )); then
      _in_error=0
      continue
    else
      _part="$_line"
    fi
    _part="${_part#"${_part%%[![:space:]]*}"}"
    _errors+="${_errors:+ }${_part%"${_part##*[![:space:]]}"}"
  done <<< "$1"
  printf '%s\n' "${_message:-${_errors:-${_last:-no output}}}"
}

wd_pm_materialize_or_block() {
  local task_id="$1" task_dir="$2" task_artifact_dir="$3" task_status="$4"
  local tasks_root="${TASKS_ROOT:-${PGAI_PROJECT_ROOT:-}/tasks}"
  local script="${KANBAN_ROOT:-}/pm-agent/pm_materialize.py"
  # A source checkout keeps pm-agent/ two levels above scripts/lib/.
  [[ -f "$script" ]] || script="${_WD_PM_LIB_DIR}/../../pm-agent/pm_materialize.py"

  local requirement plan_json="" _f
  requirement="$(_wd_pm_requirement_path "$task_dir")"
  # plan.json, the name the PM ticket gives, wins; else the first *plan*.json by name.
  for _f in "$task_artifact_dir/plan.json" "$task_artifact_dir"/*plan*.json; do
    [[ -f "$_f" ]] || continue
    plan_json="$_f"
    break
  done

  local blockers=""
  if [[ -z "$plan_json" ]]; then
    log "PM task ${task_id} done: no *plan*.json found in ${task_artifact_dir}; skipping auto-materialization"
    if [[ -n "$requirement" ]] && ! _wd_pm_requirement_closed "$requirement" \
        && ! _wd_pm_version_has_tasks "$tasks_root" "$requirement" "$task_id"; then
      blockers="PM task ended DONE with no *plan*.json in ${task_artifact_dir}, no open task carries the version of ${requirement}, and that requirement is not closed: its plan never became tasks. Write the plan to the task's artifacts/ and finish again."
    fi
  else
    log "PM task ${task_id} done: found plan JSON at ${plan_json}; invoking pm_materialize.py"
    local -a req_flag=()
    if [[ -n "$requirement" ]]; then
      req_flag=(--requirements-path "$requirement")
      log "pm_materialize.py: passing --requirements-path ${requirement}"
    else
      log "pm_materialize.py: requirements path not extracted from PM README; materializer will use plan JSON field"
    fi
    local output exit_code=0
    output="$(python3 "$script" "$plan_json" --team-root "${PGAI_PROJECT_ROOT:-}" "${req_flag[@]}" 2>&1)" || exit_code=$?
    printf '%s\n' "$output" | tee -a "${LOG_FILE:-/dev/null}"
    # Exit-code contract: 0 materialized (or nothing to do), 2 already
    # materialized (an idempotent no-op), anything else a failure.
    if [[ $exit_code -eq 2 ]]; then
      log "pm_materialize.py: plan already materialized (idempotent no-op) for ${plan_json}"
    elif [[ $exit_code -ne 0 ]]; then
      log "WARNING: pm_materialize.py exited ${exit_code} for ${plan_json}"
      [[ -z "$requirement" ]] \
        || blockers="pm_materialize.py exited ${exit_code} for ${plan_json}; its plan became no tasks: $(_wd_pm_message "$output")"
    elif [[ "$output" =~ \[pm-materialize\][[:space:]]+Tasks[[:space:]]+created:[[:space:]]*0*[1-9] ]]; then
      log "pm_materialize.py completed successfully for ${plan_json}"
    else
      log "pm_materialize.py exited 0 for ${plan_json} and created no task"
      if [[ -n "$requirement" ]] && ! _wd_pm_requirement_closed "$requirement"; then
        blockers="pm_materialize.py exited 0 for ${plan_json} but created no task, and ${requirement} is not closed: $(_wd_pm_message "$output")"
      fi
    fi
  fi

  [[ -n "$blockers" ]] || return 0
  log "PM task ${task_id}: its plan ended without tasks; marking BLOCKED"
  block_task_with_record "$task_id" "$task_status" agent_unclassified PM "$blockers" \
    "$(block_record_evidence --task-dir "$task_dir" --diag-log "${LOG_FILE:-}")" "stage=pm-materialize" \
    || log "task ${task_id}: WARNING: ## State not written; queue marker set to [B] regardless"
  return 1
}
