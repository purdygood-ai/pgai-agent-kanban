#!/usr/bin/env bash
# team/scripts/lib/cm/release_lock.sh
#
# CM release stage: hold the project's release lock,
# $KANBAN_ROOT/locks/release-<project>.lock, from before the release's first
# git step until it exits, so cm/release.sh, ship-rc.sh, cm/cancel-rc.sh and
# unwind-rc.sh of one project take turns (the three Python verbs take the
# same file through pgai_agent_kanban/cm/release_lock.py). Sourced by
# release_preflight.sh; cm_release_preflight calls cm_release_take_lock right
# after it sets the EXIT trap, and cm_release_cleanup_on_exit calls
# cm_release_give_back_lock last.
#
# Whose lock it is decides what the release does:
#   - free, or its holder is dead: the release takes it (holder cm, op
#     release:<project>, task PGAI_TASK_ID when it is one word, else none);
#   - held by an ancestor process of this one: the release goes on under
#     that hold and leaves the record alone;
#   - held by anyone else: one line names the holder and the release waits,
#     with backoff, up to [wake] lock_wait_seconds (LOCK_WAIT_SECONDS when
#     exported, else kanban.cfg, else 120; 0 = one attempt). Still held, it
#     exits 1 before any git step, naming the holder and the command that
#     runs it again (cm-release.release-lock-busy).
# A --decide-only run takes no lock. This is not the project's repo lock
# (locks/repo-wake-<project>.lock), which a wake chain holds for its whole
# run: a release from a shell beside such a chain starts at once.
#
# Public entry points
# -------------------
#   cm_release_take_lock
#       Reads PROJECT_NAME, KANBAN_ROOT and _CM_DECIDE_ONLY. Returns 0 when
#       the release may go on; exits 1 when the lock is still held after the
#       wait or cannot be taken at all. Sets CM_RELEASE_LOCK_FILE.
#   cm_release_give_back_lock
#       Lets the lock go when this run took it; an ancestor's hold is never
#       touched. Best effort; always returns 0.
#
# lock_provenance.sh is sourced on the first take, after the release's EXIT
# trap is in place, so it adds no EXIT or signal trap of its own.

# Guard against double-sourcing.
if declare -F cm_release_take_lock >/dev/null 2>&1; then
  return 0
fi

_CM_RELEASE_LOCK_LIB_DIR="$(dirname "${BASH_SOURCE[0]}")"
CM_RELEASE_LOCK_FILE=""
_CM_RELEASE_LOCK_FD=""

cm_release_take_lock() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  if ! declare -F pgai_lock_acquire_waiting >/dev/null 2>&1; then
    # shellcheck source=../lock_provenance.sh
    source "${_CM_RELEASE_LOCK_LIB_DIR}/../lock_provenance.sh"
  fi
  local task="${PGAI_TASK_ID:-}" budget rc=0 record _cm_rl_fd="" rerun locks_dir
  [[ "$task" =~ ^[^[:space:]]+$ ]] || task="none"
  CM_RELEASE_LOCK_FILE="${KANBAN_ROOT}/locks/release-${PROJECT_NAME}.lock"
  budget="$(_pgai_lock_wake_cfg_seconds LOCK_WAIT_SECONDS lock_wait_seconds 120)"
  local -a take=("$CM_RELEASE_LOCK_FILE" cm "$$" "release:${PROJECT_NAME}" "$task" _cm_rl_fd)

  pgai_lock_acquire "${take[@]}" 2>/dev/null || rc=$?
  if [[ $rc -eq 1 ]]; then
    record="$(pgai_lock_read_provenance "$CM_RELEASE_LOCK_FILE")"
    if pgai_lock_pid_in_own_ancestry "$(pgai_lock_field "$record" pid)"; then
      echo "[cm-release] the release lock $CM_RELEASE_LOCK_FILE is held by the command this run belongs to ($(pgai_lock_describe_provenance "$record")); going on under that hold."
      return 0
    fi
    if (( budget > 0 )); then
      echo "[cm-release] waiting up to ${budget}s (lock_wait_seconds) for the release lock $CM_RELEASE_LOCK_FILE, held by $(pgai_lock_describe_provenance "$record")"
      rc=0
      pgai_lock_acquire_waiting "$budget" "${take[@]}" 2>/dev/null || rc=$?
      if [[ $rc -eq 0 ]]; then
        echo "[cm-release] release lock taken after waiting."
      fi
    fi
  fi
  if [[ $rc -eq 0 ]]; then
    _CM_RELEASE_LOCK_FD="$_cm_rl_fd"
    return 0
  fi
  if [[ $rc -eq 1 ]]; then
    rerun="$(printf '%q' "${KANBAN_ROOT}/scripts/cm/release.sh") --project $(printf '%q' "$PROJECT_NAME")"
    echo "ERROR: the release lock of project '${PROJECT_NAME}' is still held after ${budget}s" >&2
    pgai_emit_error_contract "cm-release.release-lock-busy" \
      "the release lock of project '${PROJECT_NAME}' (${CM_RELEASE_LOCK_FILE}) is held by $(pgai_lock_describe_provenance "$(pgai_lock_read_provenance "$CM_RELEASE_LOCK_FILE")") and was not let go within ${budget}s (lock_wait_seconds), so the release did not start and nothing was changed." \
      "LOCK_WAIT_SECONDS=600 ${rerun}" "$PROJECT_NAME"
    # BLOCK-WORTHY (docs/blocking-site-census.md): another command is moving
    # this project's main, RC branch or tag; releasing beside it publishes a
    # tag without the RC's work or one not on main. No git step has run.
    # CENSUS-ANCHOR: release-lock-sh-busy-01
    exit 1
  fi
  # Refused outright (a locks directory that cannot be written): ask once
  # more with stderr shown, so the reason is printed above the refusal.
  pgai_lock_acquire "${take[@]}" || true
  locks_dir="$(printf '%q' "${KANBAN_ROOT}/locks")"
  echo "ERROR: could not take the release lock of project '${PROJECT_NAME}' (${CM_RELEASE_LOCK_FILE})" >&2
  pgai_emit_error_contract "cm-release.release-lock-unavailable" \
    "the release lock of project '${PROJECT_NAME}' (${CM_RELEASE_LOCK_FILE}) could not be taken, so the release did not start and nothing was changed." \
    "mkdir -p ${locks_dir} && ls -ld ${locks_dir}" "$PROJECT_NAME"
  # BLOCK-WORTHY (docs/blocking-site-census.md): a lock that cannot be taken
  # cannot keep the release commands apart. No git step has run.
  # CENSUS-ANCHOR: release-lock-sh-unavailable-01
  exit 1
}

cm_release_give_back_lock() {
  if [[ -n "$_CM_RELEASE_LOCK_FD" ]]; then
    pgai_lock_release "$CM_RELEASE_LOCK_FILE" "$_CM_RELEASE_LOCK_FD" 2>/dev/null || true
    _CM_RELEASE_LOCK_FD=""
  fi
  return 0
}
