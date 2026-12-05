#!/usr/bin/env bash
# team/scripts/lib/wake_lock_wait.sh
#
# Wake lock-wait stage: how a wake chain takes its project's repo lock when
# another wake chain already holds it, and the starvation guard that keeps
# one role from losing that lock firing after firing. One of the
# single-concern lib stages wake_driver.sh sources, kept separate so the
# driver stays under the engine-decomposition line ceiling
# (team/scripts/lint_engine_size_dupe.py).
#
# Waiting for a wake-chain holder
# -------------------------------
# A wake chain holds the repo lock for its whole run, and an idle chain
# (an empty queue, or a PM wake that finds nothing to discover) lets go of
# it again within a minute or two. Roles fire on a staggered cron, so a
# role that gave up at the first contended probe would find that same
# short holder in place at every firing and never run. run_project_chain
# therefore takes the lock through wlw_acquire_chain_lock, which:
#   - makes an ordinary pgai_lock_acquire attempt first, so an uncontended
#     lock is taken exactly as before;
#   - on contention, keeps retrying with backoff (pgai_lock_acquire_waiting,
#     lock_provenance.sh) for up to [wake] lock_wait_seconds (exported as
#     LOCK_WAIT_SECONDS, default 120) -- but ONLY while the holder's
#     provenance op is a wake chain's ("wake-chain:<project>"). Any other
#     holder (an OVERWATCH repair, an operator tool, a lock with no
#     provenance) is not waited on: the attempt defers at once, as before;
#   - does not wait, even for a wake-chain holder, while other projects
#     remain in the batch's first pass (the optional <others_pending>
#     count, which wake_common.sh's wake_common_run hands run_project_chain
#     as WAKE_BATCH_PROJECTS_PENDING): after one non-blocking attempt the
#     project defers at once, so the lock-free projects run first and the
#     end-of-iteration retry pass -- which passes 0 -- does the waiting.
#     Only a first pass with no project left after this one (a
#     single-project batch included) waits in place;
#   - never waits past the batch's remaining runtime budget
#     (wd_batch_budget_left, wake_task_budget.sh: MAX_RUNTIME_SECONDS from
#     WAKE_START_EPOCH, 0 = no batch bound), and stops waiting the
#     moment the operator stop file (STOP_FILE, wake_stop_file_present)
#     appears;
#   - counts the seconds waited per project in this firing
#     (_WLW_WAITED_SECONDS), so the first pass and the end-of-iteration
#     retry pass (wake_common.sh) share ONE lock_wait_seconds budget per
#     project per firing rather than waiting it out twice.
# A refusal (pgai_lock_acquire's return 2: incomplete provenance, an
# unusable lock directory) is never retried -- pgai_lock_acquire_waiting
# returns it at once -- and is never reported as contention. The wake log
# names it and its cause (a locks folder this account cannot write, say)
# with the dual-channel refusal wake.repo_lock_refused, and one open
# operator-inbox entry for the project (source "wake", written with --once,
# so later firings and other roles add no second one) says what to fix.
# The inbox's own writers' lock lives in the project folder, not in that
# locks folder, so the entry is written even while the locks folder cannot
# be; when it is not written, the log says why. The lock is taken with the same four provenance
# fields the chain always recorded (holder=$AGENT, pid=$$,
# op=wake-chain:<project>, task=none unless the caller names one), and
# every attempt is a non-blocking flock, so two roles never hold the lock
# at once.
#
# Starvation guard
# ----------------
# A role that ends a firing deferred on repo-lock contention while it has a
# BACKLOG task in its own queue adds one to a per-project, per-role count
# persisted across firings at
#     $KANBAN_ROOT/locks/lock-starvation/<project>/<role>.state
# (plain "key=value" lines: deferrals, task, updated_at). The count resets
# -- the file is removed -- when the role takes the lock, and when it
# defers with no BACKLOG task. At [wake] lock_starvation_firings (exported
# as LOCK_STARVATION_FIRINGS, default 3; 0 turns the guard off) and on
# every deferral after it, the deferring wake logs the starvation WARNING.
# From then on, until the starved role takes the lock or runs out of
# BACKLOG work, every PM wake skips its discovery pipeline
# (wlw_starved_role_ready, called by run_project_chain), so PM stops
# taking the lock for discovery while that role's task is ready. The guard
# changes no task state, writes no HALT, and refuses nothing; it only
# narrates and steps PM aside.
#
# Public entry points
# -------------------
#   wlw_acquire_chain_lock <project> <lock_file> <out_fd_var> [<others_pending>] [<task>]
#       Take the repo lock as above. <out_fd_var> names the caller's
#       `local` fd variable, exactly as for pgai_lock_acquire.
#       <others_pending> (default 0) is how many projects the batch still
#       has to reach after this one; above 0, a wake-chain holder is not
#       waited on. <task> (default the literal none) is the provenance
#       task field, for a hold scoped to one task. Returns 0 held, 1 still
#       contended (or not waited on), 2 refused (narrated as above).
#   wlw_log_contention_deferral <project> <lock_file>
#       Log the first-pass deferral line naming the lock's holder and the
#       probes it took. Always 0.
#   wlw_lock_wait_budget <project>
#       Set WLW_WAIT_BUDGET to the seconds this project may still wait in
#       this firing: lock_wait_seconds less what it already waited, capped
#       at the batch's remaining runtime budget (WLW_BATCH_LEFT; empty when
#       the batch has no bound or no clock), never below 0. Call directly,
#       not through $(...).
#   wlw_role_ready_task <project> <role>
#       Echo the first task in <role>'s queue whose own status.md reads
#       BACKLOG; return 1 when there is none, 2 (printing nothing) when the
#       queue's state reader failed, so whether one is ready is unknown.
#   wlw_starvation_note_acquired <project>
#       Reset $AGENT's starvation count for <project> (it took the lock).
#   wlw_starvation_note_deferral <project>
#       Record that $AGENT ends this firing deferred on <project>'s repo
#       lock: count it while a BACKLOG task waits, reset it otherwise
#       (left as it was, with a warning, when the queue cannot be read), and
#       log the starvation warning at and past the threshold. Always 0.
#   wlw_starved_role_ready <project>
#       Return 0 when some role's count for <project> has reached the
#       threshold and that role still has a BACKLOG task, setting
#       WLW_STARVED_ROLE, WLW_STARVED_TASK and WLW_STARVED_DEFERRALS;
#       return 1 otherwise. Call directly, not through $(...).
#
# Time is read through lock_provenance.sh's pgai_lock_wait_now and paused
# through its pgai_lock_wait_pause, the same pair pgai_lock_acquire_waiting
# uses, so a test that redefines those two drives the whole wait on a
# controlled clock.
#
# Dependencies (must already be defined by the caller)
# ----------------------------------------------------
#   lock_provenance.sh  — pgai_lock_acquire_waiting, pgai_lock_read_provenance,
#                         pgai_lock_describe_provenance, pgai_lock_field,
#                         pgai_lock_wait_now
#   discovery_guards.sh — _disc_backlog_task_states (via wake_bootstrap.sh)
#   error_contract.sh   — pgai_emit_error_contract
#   operator_inbox_notice.sh — operator_inbox_notice; sourced below from
#                         this file's own directory when the caller has not
#                         already sourced it
#   project_paths.sh    — pp_queue_path
#   wake_common.sh      — wake_stop_file_present
#   wake_bootstrap.sh   — log(), KANBAN_ROOT, AGENT, WAKE_START_EPOCH
#   wake_task_budget.sh — wd_batch_budget_left; sourced below from this
#                         file's own directory when the caller has not
#                         already sourced it

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_WAKE_LOCK_WAIT_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_LOCK_WAIT_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_LOCK_WAIT_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_LOCK_WAIT_LIB_DIR}/path_builtins.sh"
path_dirname_into _WAKE_LOCK_WAIT_LIB_DIR "${BASH_SOURCE[0]}"
declare -F wd_batch_budget_left >/dev/null \
  || source "${_WAKE_LOCK_WAIT_LIB_DIR}/wake_task_budget.sh"
declare -F operator_inbox_notice >/dev/null \
  || source "${_WAKE_LOCK_WAIT_LIB_DIR}/operator_inbox_notice.sh"
unset _WAKE_LOCK_WAIT_LIB_DIR
# The install this file sits in (<root>/scripts/lib), as an absolute path:
# named in a refusal remedy only when the wake resolved no kanban root.
path_abs_dir_into _WLW_INSTALL_ROOT "${BASH_SOURCE[0]}" 2>/dev/null || _WLW_INSTALL_ROOT="."
_WLW_INSTALL_ROOT="${_WLW_INSTALL_ROOT%/scripts/lib}"

# Seconds each project has spent waiting for its repo lock in this firing.
declare -gA _WLW_WAITED_SECONDS 2>/dev/null || true

# Per-attempt state the keep-waiting hook reads and writes.
_WLW_WAIT_PROJECT=""
_WLW_WAIT_STARTED=false
_WLW_WAIT_STOPPED=""
_WLW_OTHERS_PENDING=0

WLW_WAIT_BUDGET=0
WLW_BATCH_LEFT=""
WLW_STARVED_ROLE=""
WLW_STARVED_TASK=""
WLW_STARVED_DEFERRALS=0

# Liberal whole-number read: the value when it is decimal digits, else the
# fallback (config_loader.sh has already refused a malformed configured
# value; this only covers a caller that never loaded the config).
_wlw_int() {
  local _v="${1:-}"
  _v="${_v//[[:space:]]/}"
  if [[ "$_v" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "$(( 10#$_v ))"
  else
    printf '%s\n' "${2:-0}"
  fi
}

_wlw_lock_wait_seconds() {
  _wlw_int "${LOCK_WAIT_SECONDS:-}" 120
}

wlw_starvation_threshold() {
  _wlw_int "${LOCK_STARVATION_FIRINGS:-}" 3
}

wlw_lock_wait_budget() {
  local _project="$1"
  local _cfg _spent _left _now
  _cfg="$(_wlw_lock_wait_seconds)"
  _spent="${_WLW_WAITED_SECONDS[$_project]:-0}"
  _left=$(( _cfg - _spent ))
  WLW_BATCH_LEFT=""
  if [[ "${WAKE_START_EPOCH:-}" =~ ^[0-9]+$ ]]; then
    _now="$(pgai_lock_wait_now)"
    WLW_BATCH_LEFT="$(wd_batch_budget_left "$(( _now - WAKE_START_EPOCH ))")"
    if [[ -n "$WLW_BATCH_LEFT" ]] && (( WLW_BATCH_LEFT < _left )); then _left="$WLW_BATCH_LEFT"; fi
  fi
  (( _left >= 0 )) || _left=0
  WLW_WAIT_BUDGET="$_left"
}

# The remaining batch budget for a log line: "<N>s", or "unbounded" when
# the batch budget is 0 (no batch bound) or the wake has no batch clock.
_wlw_batch_left_text() {
  if [[ -n "$WLW_BATCH_LEFT" ]]; then printf '%ss\n' "$WLW_BATCH_LEFT"; else printf 'unbounded\n'; fi
}

# True when the lock's current provenance names a wake chain as its holder.
_wlw_holder_is_wake_chain() {
  local _op
  _op="$(pgai_lock_field "$(pgai_lock_read_provenance "$1")" op)"
  [[ "$_op" == wake-chain:* ]]
}

# PGAI_LOCK_WAIT_WHILE hook for pgai_lock_acquire_waiting: called after a
# contended attempt that still has budget, before the pause.
_wlw_keep_waiting() {
  local _lock_file="$1"
  local _desc
  _desc="$(pgai_lock_describe_provenance "$(pgai_lock_read_provenance "$_lock_file")")"
  if wake_stop_file_present; then
    _WLW_WAIT_STOPPED="stop file"
    log "project ${_WLW_WAIT_PROJECT}: not waiting for the repo lock: stop file present at ${WAKE_STOP_FILE_SEEN}"
    return 1
  fi
  if ! _wlw_holder_is_wake_chain "$_lock_file"; then
    _WLW_WAIT_STOPPED="holder"
    log "project ${_WLW_WAIT_PROJECT}: not waiting for the repo lock: its holder is not a wake chain (${_desc})"
    return 1
  fi
  if (( _WLW_OTHERS_PENDING > 0 )); then
    _WLW_WAIT_STOPPED="others pending"
    log "project ${_WLW_WAIT_PROJECT}: not waiting for the repo lock held by wake chain ${_desc}: ${_WLW_OTHERS_PENDING} other project(s) remain in this batch and go first; the end-of-iteration retry pass waits for it (lock_wait_seconds=$(_wlw_lock_wait_seconds))"
    return 1
  fi
  if [[ "$_WLW_WAIT_STARTED" != "true" ]]; then
    _WLW_WAIT_STARTED=true
    log "project ${_WLW_WAIT_PROJECT}: waiting up to ${WLW_WAIT_BUDGET}s for the repo lock held by wake chain ${_desc} (lock_wait_seconds=$(_wlw_lock_wait_seconds), batch budget left=$(_wlw_batch_left_text))"
  fi
  return 0
}

wlw_acquire_chain_lock() {
  local _wlw_project="$1" _wlw_lock_file="$2" _wlw_fd_var="$3"
  local _wlw_rc=0 _wlw_start _wlw_waited

  wlw_lock_wait_budget "$_wlw_project"
  _WLW_WAIT_PROJECT="$_wlw_project"
  _WLW_WAIT_STARTED=false
  _WLW_WAIT_STOPPED=""
  _WLW_OTHERS_PENDING="$(_wlw_int "${4:-}" 0)"
  _wlw_start="$(pgai_lock_wait_now)"

  local PGAI_LOCK_WAIT_WHILE="_wlw_keep_waiting"
  pgai_lock_acquire_waiting "$WLW_WAIT_BUDGET" "$_wlw_lock_file" "$AGENT" "$$" \
    "wake-chain:${_wlw_project}" "${5:-none}" "$_wlw_fd_var" || _wlw_rc=$?

  _wlw_waited=$(( $(pgai_lock_wait_now) - _wlw_start ))
  (( _wlw_waited >= 0 )) || _wlw_waited=0
  _WLW_WAITED_SECONDS[$_wlw_project]=$(( ${_WLW_WAITED_SECONDS[$_wlw_project]:-0} + _wlw_waited ))

  if [[ $_wlw_rc -eq 2 ]]; then
    _wlw_narrate_refusal "$_wlw_project" "$_wlw_lock_file"
  elif [[ "$_WLW_WAIT_STARTED" == "true" ]]; then
    if [[ $_wlw_rc -eq 0 ]]; then
      log "project ${_wlw_project}: repo lock acquired after waiting ${_wlw_waited}s"
    elif [[ $_wlw_rc -eq 1 && -z "$_WLW_WAIT_STOPPED" ]]; then
      log "project ${_wlw_project}: repo lock still held after waiting ${_wlw_waited}s (lock_wait_seconds=$(_wlw_lock_wait_seconds))"
    fi
  elif [[ $_wlw_rc -eq 1 && "$WLW_WAIT_BUDGET" -eq 0 && "$(_wlw_lock_wait_seconds)" -gt 0 ]]; then
    log "project ${_wlw_project}: no repo-lock wait left this firing (waited ${_WLW_WAITED_SECONDS[$_wlw_project]}s of lock_wait_seconds=$(_wlw_lock_wait_seconds), batch budget left=$(_wlw_batch_left_text))"
  fi
  return "$_wlw_rc"
}

# Set _WLW_REFUSAL_CAUSE and _WLW_REFUSAL_REMEDY for a refused take of
# <lock_file>, read from what is on disk: the lock folder missing or not
# writable, the lock file not readable, or (neither) the caller's blank
# holder or another step pgai_lock_acquire names in its own stderr line.
# The blank-holder remedy re-runs wake-batch.sh under the kanban root the
# wake resolved (KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH); with both
# unset the cause says so and the remedy names the install this file sits
# in, exporting PGAI_AGENT_KANBAN_ROOT_PATH for that one command.
_wlw_refusal_cause() {
  local _lock_file="$1" _dir _dir_q _root _root_q
  _dir="$(dirname "$_lock_file")"
  _dir_q="$(printf '%q' "$_dir")"
  if [[ ! -d "$_dir" ]]; then
    _WLW_REFUSAL_CAUSE="the lock folder ${_dir} does not exist and cannot be created by $(id -un 2>/dev/null || echo this account)"
    _WLW_REFUSAL_REMEDY="mkdir -p ${_dir_q}"
  elif [[ ! -w "$_dir" || ! -x "$_dir" ]]; then
    _WLW_REFUSAL_CAUSE="the lock folder ${_dir} cannot be written by $(id -un 2>/dev/null || echo this account)"
    _WLW_REFUSAL_REMEDY="chmod u+rwx ${_dir_q}"
  elif [[ -e "$_lock_file" && ! -r "$_lock_file" ]]; then
    _WLW_REFUSAL_CAUSE="the lock file ${_lock_file} cannot be read by $(id -un 2>/dev/null || echo this account)"
    _WLW_REFUSAL_REMEDY="chmod u+rw $(printf '%q' "$_lock_file")"
  elif [[ -z "${AGENT:-}" ]]; then
    _WLW_REFUSAL_CAUSE="the wake named no agent to record as the lock's holder"
    _root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
    if [[ -n "$_root" ]]; then
      _WLW_REFUSAL_REMEDY="$(printf '%q' "${_root}/scripts/wake-batch.sh") --agent=coder --sleep=0"
    else
      _root_q="$(printf '%q' "$_WLW_INSTALL_ROOT")"
      _WLW_REFUSAL_CAUSE+=", and neither KANBAN_ROOT nor PGAI_AGENT_KANBAN_ROOT_PATH is set"
      _WLW_REFUSAL_REMEDY="PGAI_AGENT_KANBAN_ROOT_PATH=${_root_q} ${_root_q}/scripts/wake-batch.sh --agent=coder --sleep=0"
    fi
  else
    _WLW_REFUSAL_CAUSE="pgai_lock_acquire refused it; its own stderr line above names the step that failed under ${_dir}"
    _WLW_REFUSAL_REMEDY="ls -la ${_dir_q}"
  fi
}

# Narrate a refused repo-lock take: the log line, the dual-channel
# refusal, and the one operator-inbox entry (see the file header).
_wlw_narrate_refusal() {
  local _project="$1" _lock_file="$2" _entry _root _close_cmd
  _wlw_refusal_cause "$_lock_file"
  log "project ${_project}: repo lock refused, not contended: ${_WLW_REFUSAL_CAUSE} -- skipping this project this firing; fix: ${_WLW_REFUSAL_REMEDY}"
  # BLOCK-WORTHY: a chain cannot run without its repo lock, so this
  # project is skipped this firing (verification unable to run); other
  # projects still run, and the next firing after the fix takes the lock.
  # CENSUS-ANCHOR: wake-lock-wait-repo-lock-refused-01
  pgai_emit_error_contract "wake.repo_lock_refused" \
    "wake: the repo lock ${_lock_file} for project ${_project} was refused, not contended: ${_WLW_REFUSAL_CAUSE}. No role's wake can run this project's tasks until it can be taken; this firing skipped it." \
    "${_WLW_REFUSAL_REMEDY}" "$_project" || true
  _root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
  _close_cmd="$(printf '%q' "${_root}/scripts/inbox.sh") --project ${_project} close --id"
  if _entry="$(operator_inbox_notice "$_root" "$_project" "wake" \
      "The repo lock ${_lock_file} for project ${_project} cannot be taken: ${_WLW_REFUSAL_CAUSE}. Every wake skips this project until it can. Fix it?" \
      "Every role's wake skips project ${_project} on each firing and runs none of its tasks; the wake log reads 'repo lock refused, not contended'." \
      "Run ${_WLW_REFUSAL_REMEDY}; the next firing takes the lock and runs. Then close this entry: ${_close_cmd} followed by this entry's INBOX ID.")"; then
    log "project ${_project}: operator inbox entry ${_entry} is open for the refused repo lock"
  else
    log "project ${_project}: operator inbox entry for the refused repo lock not written: ${_entry}"
  fi
  return 0
}

wlw_log_contention_deferral() {
  local _project="$1" _lock_file="$2" _provenance _probe
  _provenance="$(pgai_lock_read_provenance "$_lock_file")"
  # Probe count from lock_provenance.sh's own per-process memoization --
  # pgai_lock_acquire narrated the dual-channel lock.provenance.contended
  # block at most once for this attempt; this count is how this line still
  # names how many probes it took without re-emitting that block itself.
  _probe="$(pgai_lock_contention_probe_count "$_lock_file")"
  log "project ${_project}: repo lock held by $(pgai_lock_describe_provenance "$_provenance") -- probe ${_probe}, deferring for an end-of-iteration retry"
  return 0
}

wlw_role_ready_task() {
  local _project="$1" _role="$2"
  local _queue _id _state _states
  _queue="$(pp_queue_path "$_project" "$_role" 2>/dev/null)" || return 1
  [[ -n "$_queue" && -f "$_queue" ]] || return 1
  _states="$(_disc_backlog_task_states "$_project" "$_queue" 2>/dev/null)" || return 2
  while IFS=$'\t' read -r _id _state; do
    if [[ -n "$_id" && "$_state" == "BACKLOG" ]]; then
      printf '%s\n' "$_id"
      return 0
    fi
  done <<< "$_states"
  return 1
}

_wlw_starvation_file() {
  printf '%s/locks/lock-starvation/%s/%s.state\n' "${KANBAN_ROOT}" "$1" "$2"
}

# Echo the recorded deferral count in a state file (0 when absent or unreadable).
_wlw_starvation_count() {
  local _n=""
  [[ -f "$1" ]] && _n="$(sed -n 's/^deferrals=//p' "$1" 2>/dev/null | head -n1)"
  _wlw_int "$_n" 0
}

wlw_starvation_note_acquired() {
  local _file
  _file="$(_wlw_starvation_file "$1" "$AGENT")"
  [[ -f "$_file" ]] || return 0
  rm -f -- "$_file" 2>/dev/null || true
  log "project ${1}: lock starvation count for ${AGENT} reset: repo lock acquired"
  return 0
}

wlw_starvation_note_deferral() {
  local _project="$1"
  local _threshold _file _task _count _tmp
  _threshold="$(wlw_starvation_threshold)"
  _file="$(_wlw_starvation_file "$_project" "$AGENT")"

  local _ready_rc=0
  _task="$(wlw_role_ready_task "$_project" "$AGENT")" || _ready_rc=$?
  if [[ $_ready_rc -eq 2 ]]; then
    log "project ${_project}: WARNING: lock starvation count for ${AGENT} left as it was -- the task-state reader failed for its queue"
    return 0
  fi
  if [[ $_ready_rc -ne 0 ]]; then
    if [[ -f "$_file" ]]; then
      rm -f -- "$_file" 2>/dev/null || true
      log "project ${_project}: lock starvation count for ${AGENT} reset: no BACKLOG task"
    fi
    return 0
  fi
  (( _threshold > 0 )) || return 0

  _count=$(( $(_wlw_starvation_count "$_file") + 1 ))
  if ! mkdir -p "$(dirname "$_file")" 2>/dev/null; then
    log "project ${_project}: WARNING: lock starvation count for ${AGENT} not recorded -- cannot create $(dirname "$_file")"
    return 0
  fi
  _tmp="${_file}.tmp.$$"
  if printf 'deferrals=%s\ntask=%s\nupdated_at=%s\n' "$_count" "$_task" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$_tmp" 2>/dev/null \
      && mv -f -- "$_tmp" "$_file" 2>/dev/null; then
    :
  else
    rm -f -- "$_tmp" 2>/dev/null || true
    log "project ${_project}: WARNING: lock starvation count for ${AGENT} not recorded -- cannot write ${_file}"
    return 0
  fi

  if (( _count >= _threshold )); then
    log "project ${_project}: WARNING: lock starvation: ${AGENT} has deferred on repo-lock contention for ${_count} consecutive firing(s) while its task ${_task} is BACKLOG -- PM wakes skip discovery while that task is ready"
  else
    log "project ${_project}: lock starvation count for ${AGENT}: ${_count} of ${_threshold} consecutive contention deferral(s) with task ${_task} BACKLOG"
  fi
  return 0
}

wlw_starved_role_ready() {
  local _project="$1"
  local _threshold _dir _file _role _count _task
  WLW_STARVED_ROLE=""
  WLW_STARVED_TASK=""
  WLW_STARVED_DEFERRALS=0
  _threshold="$(wlw_starvation_threshold)"
  (( _threshold > 0 )) || return 1
  _dir="$(dirname "$(_wlw_starvation_file "$_project" x)")"
  [[ -d "$_dir" ]] || return 1
  while IFS= read -r _file; do
    [[ -n "$_file" && -f "$_file" ]] || continue
    _role="$(basename "$_file" .state)"
    _count="$(_wlw_starvation_count "$_file")"
    (( _count >= _threshold )) || continue
    _task="$(wlw_role_ready_task "$_project" "$_role")" || continue
    WLW_STARVED_ROLE="$_role"
    WLW_STARVED_TASK="$_task"
    WLW_STARVED_DEFERRALS="$_count"
    return 0
  done < <(compgen -G "${_dir}/*.state" 2>/dev/null | sort || true)
  return 1
}
