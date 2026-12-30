#!/usr/bin/env bash
# team/scripts/lib/wake_task_liveness_stop.sh
#
# A dispatch ended from outside -- the wake stopped by SIGTERM, SIGINT or
# SIGHUP, or the host restarted under it -- is not the task's fault, so it
# is not counted as a zero-progress cycle. This file records such a stop on
# the task's dispatch-liveness record (task_liveness_record,
# wake_task_state.sh: locks/task-liveness/<task_id>.record) and reads it
# back for the stale-active sweep (reconcile_stale_active,
# wake_reconcile_sweeps.sh).
#
#   task_liveness_mark_stopped <task_id> <signal>
#       Adds stopped_by=<signal> (TERM, INT, HUP; a leading SIG is dropped)
#       and stopped_at=<UTC ISO-8601> to the task's liveness record,
#       replacing any earlier pair. Returns 1 when there is no record to
#       mark or it cannot be rewritten; never prints.
#
#   task_liveness_stop_cause <task_id>
#       Echoes why the task's dispatch ended from outside, and returns 0:
#       "the wake was stopped by SIG<signal>" when the record carries
#       stopped_by, else "the host restarted" when its boot_id is set and
#       differs from this boot's (pgai_boot_id, lock_provenance.sh). Echoes
#       nothing and returns 1 otherwise, or when there is no record. A
#       record without the two stop lines reads exactly as before.
#
#   requeue_after_outside_stop <task_id> <task_status> <cause>
#       Returns the orphaned task to BACKLOG (transition_task_state) with a
#       wake note naming <cause>, leaving ## Zero Progress unchanged, and
#       echoes BACKLOG. A failed move is a WARNING log line, both surfaces
#       left as they were; it echoes WORKING and returns 1, and the next
#       sweep tries again.
#
#   wd_liveness_stop_arm <task_id> / wd_liveness_stop_disarm
#       Name the task a dispatch is running, for the wake's exit trap
#       (cleanup_on_exit, script_common.sh). Arming chains
#       _wd_liveness_stop_exit_hook onto CLEANUP_ON_EXIT_PRE_HOOK once per
#       process, ahead of the hooks already there, so the record is marked
#       before the project lock is released. The hook marks the record when
#       the exit code is 128 plus SIGTERM, SIGINT or SIGHUP, then calls the
#       hook it displaced.
#
# Requires, at call time: task_liveness_record_path (wake_task_state.sh),
# pgai_lock_read_provenance / pgai_lock_field / pgai_boot_id
# (lock_provenance.sh), and for the requeue transition_task_state
# (wake_task_transition.sh), normalize_status_file (wake_task_state.sh),
# pgai_atomic_write (atomic_write.sh), pp_run_ops and log(). Defines
# functions only; sourcing it has no side effect.

task_liveness_mark_stopped() {
  local task_id="${1:-}" signal="${2:-}" record_path stamp
  signal="${signal#SIG}"
  [[ "$signal" =~ ^[A-Z0-9]+$ ]] || return 1
  record_path="$(task_liveness_record_path "$task_id" 2>/dev/null)" || return 1
  [[ -f "$record_path" ]] || return 1
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  {
    grep -v -E '^stopped_(by|at)=' "$record_path" 2>/dev/null
    printf 'stopped_by=%s\nstopped_at=%s\n' "$signal" "$stamp"
  } > "${record_path}.stop.$$" 2>/dev/null \
    && mv -f -- "${record_path}.stop.$$" "$record_path" 2>/dev/null && return 0
  rm -f -- "${record_path}.stop.$$" 2>/dev/null
  return 1
}

task_liveness_stop_cause() {
  local record_path content stopped boot current
  record_path="$(task_liveness_record_path "${1:-}" 2>/dev/null)" || return 1
  [[ -f "$record_path" ]] || return 1
  content="$(pgai_lock_read_provenance "$record_path" 2>/dev/null)"
  stopped="$(pgai_lock_field "$content" stopped_by 2>/dev/null)"
  stopped="${stopped#SIG}"
  if [[ "$stopped" =~ ^[A-Z0-9]+$ ]]; then
    echo "the wake was stopped by SIG${stopped}"
    return 0
  elif [[ -n "$stopped" ]]; then
    echo "the wake was stopped by a signal"
    return 0
  fi
  boot="$(pgai_lock_field "$content" boot_id 2>/dev/null)"
  current="$(pgai_boot_id 2>/dev/null)"
  if [[ -n "$boot" && -n "$current" && "$boot" != "$current" ]]; then
    echo "the host restarted"
    return 0
  fi
  return 1
}

requeue_after_outside_stop() {
  local task_id="${1:-}" task_status="${2:-}" cause="${3:-}"
  if transition_task_state "$task_id" "$task_status" "BACKLOG"; then
    pgai_atomic_write "$task_status" pp_run_ops pgai_agent_kanban.task_status render "$task_status" \
      --wake-note="Returned to BACKLOG by wake reconciliation: ${cause} while the agent ran (a stop from outside, not task progress — zero-progress count unchanged)."
    log "task ${task_id}: ${cause} while its agent ran — returned to BACKLOG without counting a zero-progress cycle"
    normalize_status_file "$task_status"
    printf 'BACKLOG\n'
    return 0
  fi
  log "task ${task_id}: WARNING atomic transition to BACKLOG failed after ${cause}; status.md/marker left as they were (no partial update)"
  printf 'WORKING\n'
  return 1
}

_wd_liveness_stop_exit_hook() {
  local code="${1:-0}" task="${_WD_LIVENESS_STOP_TASK:-}" signal=""
  # Cleared first: the EXIT trap re-enters cleanup_on_exit after a signal trap's exit.
  _WD_LIVENESS_STOP_TASK=""
  if [[ -n "$task" && "$code" =~ ^[0-9]+$ ]] && (( code > 128 )); then
    signal="$(kill -l $(( code - 128 )) 2>/dev/null)" || signal=""
    case "${signal#SIG}" in
      TERM|INT|HUP) task_liveness_mark_stopped "$task" "${signal#SIG}" || true ;;
    esac
  fi
  if [[ -n "${_WD_LIVENESS_STOP_PRIOR_HOOK:-}" ]]; then
    "$_WD_LIVENESS_STOP_PRIOR_HOOK" "$@" || true
  fi
}

wd_liveness_stop_arm() {
  _WD_LIVENESS_STOP_TASK="${1:-}"
  [[ -z "${_WD_LIVENESS_STOP_CHAINED:-}" ]] || return 0
  _WD_LIVENESS_STOP_CHAINED=1
  if [[ "${CLEANUP_ON_EXIT_PRE_HOOK:-}" != "_wd_liveness_stop_exit_hook" ]]; then
    _WD_LIVENESS_STOP_PRIOR_HOOK="${CLEANUP_ON_EXIT_PRE_HOOK:-}"
  fi
  CLEANUP_ON_EXIT_PRE_HOOK=_wd_liveness_stop_exit_hook
}

wd_liveness_stop_disarm() {
  _WD_LIVENESS_STOP_TASK=""
}
