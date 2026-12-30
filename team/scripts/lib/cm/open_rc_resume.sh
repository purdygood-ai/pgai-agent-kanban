#!/usr/bin/env bash
# team/scripts/lib/cm/open_rc_resume.sh
#
# CM open-rc re-entry: lets cm/open-rc.sh continue an open that stopped part
# way -- a kill, a crash, a lost host -- instead of refusing it. Without it,
# an open stopped after its release-state.md write leaves an Active RC that
# the re-run refuses (cm-open-rc.active-rc-exists), and one stopped after
# the branch cut also meets the branch-exists refusals.
#
# A resumable open: release-state.md's Active RC is the version given and
# its RC Opened By Task is the task id given (open-rc's default,
# "cm/open-rc.sh (manual)", when none is given). Any other Active RC --
# another version, another task id, or no task id while the field names
# one -- is not resumable and open-rc refuses exactly as before.
#
# A resumed open runs every step a first open runs, with these differences:
#   - the branch-exists refusals (local and remote) for the version's branch
#     are passed; the tag and version guards still apply;
#   - release-state.md is rewritten with the RC Opened At it already holds,
#     so its four fields read as the interrupted open left them;
#   - an existing local RC branch is kept and checked out, not cut again;
#   - the measured-pace refresh is not run again when the kept branch
#     already carries its commit (the Kanban-Script-Commit:
#     measured-pace-refresh trailer, script_commit_marker.sh);
#   - an in_progress per-RC record for the version is kept byte for byte:
#     the archive, the bundle-family attempt and the write are skipped;
#   - a remote branch already at the local branch's commit is not pushed
#     again.
# It then ends as a first open does, exit 0.
#
# Rollback scope: open-rc's rollback_on_exit removes only what its flags
# say this run created. A resumed run never sets RC_BRANCH_CREATED for a
# kept branch, RC_STATE_WRITTEN for a kept record, or RC_BRANCH_PUSHED for
# a remote branch that existed at run start, so the rollback keeps all
# three; release-state.md's fields go back to their content at run start,
# every block appended since kept, as on a first open.
# cm_open_rc_resume_rollback, called from the trap, names what was kept
# and returns the dev tree to the main branch when this run
# checked the kept branch out.
#
# Public entry points
# -------------------
# Each prints nothing, changes nothing and returns 1 (or 0 for the two that
# always succeed) unless cm_open_rc_resume_detect found a resumable open.
#
#   cm_open_rc_resume_detect <active_rc> <version> <task_id> <repo_root> <rc_branch> <remote> <push_to_remote>
#       Called by open-rc's Active RC guard when Active RC is not none.
#       Returns 0 for a resumable open, after printing
#       "[cm-open-rc] resuming the open of <version> (RC Opened By Task: <task_id>)"
#       and one line for each of the local and remote branch it found; the
#       remote is asked (git ls-remote) only when <push_to_remote> is true
#       and PGAI_AGENT_ROLE is cm or unset; under another role the skip is
#       narrated (pp_agent_role_may_contact_remote) and the remote branch
#       is treated as unknown, so nothing is kept for it.
#       Returns 1, printing nothing, otherwise.
#   cm_open_rc_resuming
#       Returns 0 when this run is a resumed open.
#   cm_open_rc_resume_keep_opened_at
#       Sets OPENED_AT to release-state.md's RC Opened At when resuming and
#       that field holds a value. Always returns 0.
#   cm_open_rc_resume_kept_branch
#       Returns 0 when resuming and the local RC branch existed at run
#       start: the caller checks it out instead of cutting it.
#   cm_open_rc_resume_refresh_done <repo_root> <main_branch> <rc_branch>
#       Returns 0, after one line naming the commit, when resuming and
#       <rc_branch> already carries a measured-pace refresh commit that
#       <main_branch> does not.
#   cm_open_rc_resume_kept_record <record> <version>
#       Returns 0, after one line naming the record and its attempt, when
#       resuming and <record> is an in_progress per-RC record for <version>.
#   cm_open_rc_resume_remote_current <repo_root> <remote> <rc_branch>
#       Returns 0, after one line, when resuming and the remote branch is at
#       the local branch's commit: the push is skipped. Never asks the
#       remote under a PGAI_AGENT_ROLE other than cm.
#   cm_open_rc_resume_mark_pushed
#       Sets RC_BRANCH_PUSHED=1 just before the push, so a signal while it
#       runs still has the rollback delete what reached the remote, unless
#       this run is a resumed open and the remote branch existed at run
#       start (it is not this run's to delete). Always returns 0.
#   cm_open_rc_resume_rollback <repo_root> <main_branch>
#       Called by rollback_on_exit on a failed run. When resuming, prints
#       what was kept because it existed at run start, and checks out
#       <main_branch> when this run checked the kept branch out. Best
#       effort; always returns 0.
#
# Reads, by call time: RELEASE_STATE (read_field). Sets OPENED_AT and
# RC_BRANCH_PUSHED as described above. Uses read_field (common.sh),
# pp_run_ops (JSON field reads of the per-RC record), the role gates
# pp_agent_role_may_contact_remote and pp_agent_role_is_non_cm
# (project_paths.sh, which the caller sources),
# SCRIPT_COMMIT_TRAILER_KEY (script_commit_marker.sh) and git_checkout
# (git_checkout.sh), both sourced below. Safe under the
# caller's `set -euo pipefail`; adds no refusal site and no exit.

# Guard against double-sourcing.
if declare -F cm_open_rc_resume_detect >/dev/null 2>&1; then
  return 0
fi

# read_field, which the detection reads RC Opened By Task with.
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
# SCRIPT_COMMIT_TRAILER_KEY, which marks the measured-pace refresh commit.
# shellcheck source=../script_commit_marker.sh
source "$(dirname "${BASH_SOURCE[0]}")/../script_commit_marker.sh"
# git_checkout, which returns the dev tree to the main branch: a checkout git
# made counts as made when only the post-checkout hook failed.
if ! declare -F git_checkout >/dev/null 2>&1; then
  # shellcheck source=../git_checkout.sh
  source "$(dirname "${BASH_SOURCE[0]}")/../git_checkout.sh"
fi

_OPEN_RC_RESUMING=0             # 1 once cm_open_rc_resume_detect finds a resumable open
_OPEN_RC_RESUME_LOCAL_SHA=""    # the local RC branch's commit at run start, empty when absent
_OPEN_RC_RESUME_REMOTE_SHA=""   # the remote RC branch's commit at run start, empty when absent or not asked
_OPEN_RC_RESUME_RC_BRANCH=""    # the RC branch the resume is for
_OPEN_RC_RESUME_REMOTE=""       # the remote named for it
_OPEN_RC_RESUME_RECORD=""       # the in_progress per-RC record kept, empty until one is
_OPEN_RC_RESUME_CHECKED_OUT=0   # 1 once this run checks the kept branch out

# cm_open_rc_resume_detect -- entry point (see header doc above).
cm_open_rc_resume_detect() {
  local active_rc="$1" version="$2" task_id="$3" repo_root="$4" rc_branch="$5" remote="$6" push="$7"
  [[ "$active_rc" == "$version" ]] || return 1
  local opened_by=""
  opened_by="$(read_field "RC Opened By Task" 2>/dev/null)" || return 1
  [[ -n "$task_id" && "$opened_by" == "$task_id" ]] || return 1

  _OPEN_RC_RESUMING=1
  _OPEN_RC_RESUME_RC_BRANCH="$rc_branch"
  _OPEN_RC_RESUME_REMOTE="$remote"
  echo "[cm-open-rc] resuming the open of ${version} (RC Opened By Task: ${task_id})"

  _OPEN_RC_RESUME_LOCAL_SHA="$(git -C "$repo_root" rev-parse --verify --quiet "refs/heads/${rc_branch}^{commit}" 2>/dev/null)" \
    || _OPEN_RC_RESUME_LOCAL_SHA=""
  if [[ -n "$_OPEN_RC_RESUME_LOCAL_SHA" ]]; then
    echo "[cm-open-rc] resume: keeping the local branch ${rc_branch} at ${_OPEN_RC_RESUME_LOCAL_SHA:0:12}."
  else
    echo "[cm-open-rc] resume: no local branch ${rc_branch}; it is cut from the main branch as on a first open."
  fi

  if [[ "$push" == "true" ]] && \
     pp_agent_role_may_contact_remote "[cm-open-rc] resume:" "git ls-remote --heads ${remote} ${rc_branch}"; then
    local heads=""
    heads="$(git -C "$repo_root" ls-remote --heads "$remote" "$rc_branch" 2>/dev/null)" || heads=""
    _OPEN_RC_RESUME_REMOTE_SHA="${heads%%[[:space:]]*}"
    if [[ -n "$_OPEN_RC_RESUME_REMOTE_SHA" ]]; then
      echo "[cm-open-rc] resume: ${remote} already holds ${rc_branch} at ${_OPEN_RC_RESUME_REMOTE_SHA:0:12}; kept."
    fi
  fi
  return 0
}

# cm_open_rc_resuming -- entry point (see header doc above).
cm_open_rc_resuming() {
  [[ $_OPEN_RC_RESUMING -eq 1 ]]
}

# cm_open_rc_resume_keep_opened_at -- entry point (see header doc above).
cm_open_rc_resume_keep_opened_at() {
  [[ $_OPEN_RC_RESUMING -eq 1 ]] || return 0
  local recorded=""
  recorded="$(read_field "RC Opened At" 2>/dev/null)" || return 0
  if [[ -n "$recorded" && "$recorded" != "none" ]]; then
    OPENED_AT="$recorded"
  fi
  return 0
}

# cm_open_rc_resume_kept_branch -- entry point (see header doc above).
cm_open_rc_resume_kept_branch() {
  [[ $_OPEN_RC_RESUMING -eq 1 && -n "$_OPEN_RC_RESUME_LOCAL_SHA" ]] || return 1
  echo "Checking out the kept branch ${_OPEN_RC_RESUME_RC_BRANCH}..."
  _OPEN_RC_RESUME_CHECKED_OUT=1
  return 0
}

# cm_open_rc_resume_refresh_done -- entry point (see header doc above).
cm_open_rc_resume_refresh_done() {
  local repo_root="$1" main_branch="$2" rc_branch="$3"
  [[ $_OPEN_RC_RESUMING -eq 1 && -n "$_OPEN_RC_RESUME_LOCAL_SHA" ]] || return 1
  local sha=""
  sha="$(git -C "$repo_root" log -1 --format=%h --fixed-strings \
    --grep="${SCRIPT_COMMIT_TRAILER_KEY}: measured-pace-refresh" \
    "refs/heads/${main_branch}..refs/heads/${rc_branch}" 2>/dev/null)" || sha=""
  [[ -n "$sha" ]] || return 1
  echo "[cm-open-rc] resume: the measured-pace commit ${sha} is already on ${rc_branch}; the refresh is not run again."
  return 0
}

# cm_open_rc_resume_kept_record -- entry point (see header doc above).
cm_open_rc_resume_kept_record() {
  local record="$1" version="$2"
  [[ $_OPEN_RC_RESUMING -eq 1 && -s "$record" ]] || return 1
  local outcome="" rc="" attempt=""
  outcome="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$record" outcome 2>/dev/null)" || return 1
  rc="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$record" rc 2>/dev/null)" || return 1
  [[ "$outcome" == "in_progress" && "$rc" == "$version" ]] || return 1
  attempt="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$record" attempt 2>/dev/null)" || attempt="?"
  _OPEN_RC_RESUME_RECORD="$record"
  echo "  Per-RC release-state JSON kept: $record (in_progress, attempt ${attempt}; not rewritten)"
  return 0
}

# cm_open_rc_resume_remote_current -- entry point (see header doc above).
cm_open_rc_resume_remote_current() {
  local repo_root="$1" remote="$2" rc_branch="$3"
  [[ $_OPEN_RC_RESUMING -eq 1 && -n "$_OPEN_RC_RESUME_REMOTE_SHA" ]] || return 1
  # The detection never records a remote commit under a non-CM role; checked
  # again so no ls-remote here can run under one.
  pp_agent_role_is_non_cm && return 1
  local local_sha="" heads="" remote_sha=""
  local_sha="$(git -C "$repo_root" rev-parse --verify --quiet "refs/heads/${rc_branch}^{commit}" 2>/dev/null)" || return 1
  heads="$(git -C "$repo_root" ls-remote --heads "$remote" "$rc_branch" 2>/dev/null)" || return 1
  remote_sha="${heads%%[[:space:]]*}"
  [[ -n "$local_sha" && "$remote_sha" == "$local_sha" ]] || return 1
  echo "[cm-open-rc] resume: ${remote} already holds ${rc_branch} at ${local_sha:0:12}; not pushed again."
  return 0
}

# cm_open_rc_resume_mark_pushed -- entry point (see header doc above).
cm_open_rc_resume_mark_pushed() {
  if [[ $_OPEN_RC_RESUMING -eq 1 && -n "$_OPEN_RC_RESUME_REMOTE_SHA" ]]; then
    return 0
  fi
  RC_BRANCH_PUSHED=1
  return 0
}

# cm_open_rc_resume_rollback -- entry point (see header doc above). Runs
# inside rollback_on_exit, under set +eu, with stderr possibly unwritable.
cm_open_rc_resume_rollback() {
  local repo_root="$1" main_branch="$2"
  [[ $_OPEN_RC_RESUMING -eq 1 ]] || return 0
  local -a kept=()
  [[ -n "$_OPEN_RC_RESUME_LOCAL_SHA" ]] && kept+=("local branch ${_OPEN_RC_RESUME_RC_BRANCH}")
  [[ -n "$_OPEN_RC_RESUME_REMOTE_SHA" ]] && kept+=("${_OPEN_RC_RESUME_REMOTE} branch ${_OPEN_RC_RESUME_RC_BRANCH}")
  [[ -n "$_OPEN_RC_RESUME_RECORD" ]] && kept+=("per-RC record ${_OPEN_RC_RESUME_RECORD}")
  if [[ ${#kept[@]} -gt 0 ]]; then
    local joined
    joined="$(printf '%s, ' "${kept[@]}")"
    echo "  Kept, because they existed at run start: ${joined%, }." >&2
  fi
  if [[ $_OPEN_RC_RESUME_CHECKED_OUT -eq 1 ]]; then
    if git_checkout --silent "$repo_root" "$main_branch"; then
      echo "  Rolled back: dev tree returned to $main_branch." >&2
    else
      echo "  WARNING: could not check out $main_branch in $repo_root. Needs Human: yes" >&2
    fi
  fi
  return 0
}
