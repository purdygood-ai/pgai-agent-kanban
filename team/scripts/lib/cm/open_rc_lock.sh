#!/usr/bin/env bash
# team/scripts/lib/cm/open_rc_lock.sh
#
# CM open-rc stage: serialise an open with the project's other
# release-state.md writers. Sourced by team/scripts/cm/open-rc.sh, which
# takes the project's repo lock ($KANBAN_ROOT/locks/repo-wake-<project>.lock,
# pp_repo_lock_path) before it reads release-state.md and holds it until it
# exits. The writers that append to release-state.md while an RC opens --
# HALT-AFTER promotion, the OVERWATCH decision executor, the resolution
# stage -- hold that same lock, so none of them can write between the
# open's snapshot, its field write and its rollback.
#
# Whose lock it is decides what the open does:
#   - free: the open takes it (holder cm, op open-rc:<project>, task the
#     task id given, or none for a manual open) and releases it on exit;
#   - held by the wake chain this run belongs to -- the recorded pid is this
#     process or one of its ancestors (pgai_lock_pid_in_own_ancestry), or
#     the record's task is the task id this open was given and its pid is
#     alive (the chain names the task it dispatched; this covers an open
#     started outside the chain's process tree) -- the open runs under that
#     hold at once, as it always has, and leaves the chain's record alone;
#   - held by anyone else: the open waits for it, with backoff, for up to
#     [wake] lock_wait_seconds (LOCK_WAIT_SECONDS when exported, else
#     kanban.cfg, else 120; 0 = one attempt), narrating the holder once.
#     Still held at the end of the wait, or refused (a locks directory that
#     cannot be written), the caller refuses the open before it has read or
#     written anything.
#
# Public entry points
# -------------------
#   cm_open_rc_take_repo_lock <project_name> <task_id>
#       Returns 0 when the open may proceed (lock taken, or the chain's own
#       hold), 1 when another process still holds the lock after the wait,
#       2 when the lock could not be taken at all. Sets
#       CM_OPEN_RC_LOCK_FILE (the lock path, empty when unresolved),
#       CM_OPEN_RC_LOCK_WAIT (the wait budget in seconds) and, on 1,
#       CM_OPEN_RC_LOCK_HOLDER (the holder's record, one line).
#   cm_open_rc_release_repo_lock
#       Releases the lock when this run took it; a chain's hold is never
#       touched. Best effort; always returns 0.
#
# Dependencies: pp_repo_lock_path (project_paths.sh, sourced by open-rc.sh)
# and lock_provenance.sh (sourced from the lib directory beside this one).
# lock_provenance.sh registers its own release-all-held sweep on EXIT;
# open-rc.sh installs its rollback trap afterwards and calls
# cm_open_rc_release_repo_lock from it, so the release runs on every exit.

# Guard against double-sourcing.
if declare -F cm_open_rc_take_repo_lock >/dev/null 2>&1; then
  return 0
fi

if ! declare -F pgai_lock_acquire_waiting >/dev/null 2>&1; then
  # shellcheck source=../lock_provenance.sh
  source "$(dirname "${BASH_SOURCE[0]}")/../lock_provenance.sh"
fi

# The task id open-rc.sh records when it is given none.
_CM_OPEN_RC_LOCK_MANUAL_TASK="cm/open-rc.sh (manual)"

CM_OPEN_RC_LOCK_FILE=""
CM_OPEN_RC_LOCK_WAIT=0
CM_OPEN_RC_LOCK_HOLDER=""
_CM_OPEN_RC_LOCK_FD=""
_CM_OPEN_RC_LOCK_WAITED=false

# _cm_open_rc_lock_task <task_id>: the task field of this open's record --
# the task id given, or none for a manual open or a value the record's
# one-word field cannot carry.
_cm_open_rc_lock_task() {
  local task="${1:-}"
  if [[ -z "$task" || "$task" == "$_CM_OPEN_RC_LOCK_MANUAL_TASK" || "$task" =~ [[:space:]] ]]; then
    printf 'none\n'
  else
    printf '%s\n' "$task"
  fi
}

# _cm_open_rc_lock_is_own_chain <record> <task_field>: 0 when the holder in
# <record> is the wake chain this run belongs to.
_cm_open_rc_lock_is_own_chain() {
  local record="$1" task="$2" pid held_task
  pid="$(pgai_lock_field "$record" pid)"
  pgai_lock_pid_in_own_ancestry "$pid" && return 0
  held_task="$(pgai_lock_field "$record" task)"
  [[ "$task" != "none" && "$held_task" == "$task" ]] || return 1
  [[ "$(pgai_lock_pid_liveness_verdict "$record")" == "held" ]]
}

# _cm_open_rc_lock_note_wait <lock_file>: PGAI_LOCK_WAIT_WHILE hook --
# narrates the holder once and keeps waiting (the budget alone bounds it).
_cm_open_rc_lock_note_wait() {
  if [[ "$_CM_OPEN_RC_LOCK_WAITED" != "true" ]]; then
    _CM_OPEN_RC_LOCK_WAITED=true
    echo "[cm-open-rc] waiting up to ${CM_OPEN_RC_LOCK_WAIT}s (lock_wait_seconds) for the repo lock $1, held by $(pgai_lock_describe_provenance "$(pgai_lock_read_provenance "$1")")"
  fi
  return 0
}

cm_open_rc_take_repo_lock() {
  local project="$1" task rc=0 record _cm_orl_fd=""
  task="$(_cm_open_rc_lock_task "${2:-}")"
  CM_OPEN_RC_LOCK_FILE="$(pp_repo_lock_path "$project" 2>/dev/null)" || CM_OPEN_RC_LOCK_FILE=""
  [[ -n "$CM_OPEN_RC_LOCK_FILE" ]] || return 2
  CM_OPEN_RC_LOCK_WAIT="$(_pgai_lock_wake_cfg_seconds LOCK_WAIT_SECONDS lock_wait_seconds 120)"

  pgai_lock_acquire "$CM_OPEN_RC_LOCK_FILE" cm "$$" "open-rc:${project}" "$task" _cm_orl_fd 2>/dev/null || rc=$?
  if [[ $rc -eq 0 ]]; then
    _CM_OPEN_RC_LOCK_FD="$_cm_orl_fd"
    return 0
  fi
  if [[ $rc -ne 1 ]]; then
    # Refused (an unusable locks directory, say): ask again with stderr
    # shown, so the reason is printed above the caller's refusal.
    rc=0
    pgai_lock_acquire "$CM_OPEN_RC_LOCK_FILE" cm "$$" "open-rc:${project}" "$task" _cm_orl_fd || rc=$?
    [[ $rc -eq 0 ]] && _CM_OPEN_RC_LOCK_FD="$_cm_orl_fd"
    return "$rc"
  fi

  record="$(pgai_lock_read_provenance "$CM_OPEN_RC_LOCK_FILE")"
  if _cm_open_rc_lock_is_own_chain "$record" "$task"; then
    echo "[cm-open-rc] the repo lock $CM_OPEN_RC_LOCK_FILE is held by the wake chain this run belongs to ($(pgai_lock_describe_provenance "$record")); opening under that hold."
    return 0
  fi

  _CM_OPEN_RC_LOCK_WAITED=false
  _cm_open_rc_lock_note_wait "$CM_OPEN_RC_LOCK_FILE"
  rc=0
  local PGAI_LOCK_WAIT_WHILE="_cm_open_rc_lock_note_wait"
  pgai_lock_acquire_waiting "$CM_OPEN_RC_LOCK_WAIT" "$CM_OPEN_RC_LOCK_FILE" cm "$$" "open-rc:${project}" "$task" _cm_orl_fd \
    2>/dev/null || rc=$?
  if [[ $rc -eq 0 ]]; then
    _CM_OPEN_RC_LOCK_FD="$_cm_orl_fd"
    echo "[cm-open-rc] repo lock acquired after waiting."
    return 0
  fi
  CM_OPEN_RC_LOCK_HOLDER="$(pgai_lock_describe_provenance "$(pgai_lock_read_provenance "$CM_OPEN_RC_LOCK_FILE")")"
  return "$rc"
}

cm_open_rc_release_repo_lock() {
  if [[ -n "$_CM_OPEN_RC_LOCK_FD" ]]; then
    pgai_lock_release "$CM_OPEN_RC_LOCK_FILE" "$_CM_OPEN_RC_LOCK_FD" 2>/dev/null || true
    _CM_OPEN_RC_LOCK_FD=""
  fi
  return 0
}
