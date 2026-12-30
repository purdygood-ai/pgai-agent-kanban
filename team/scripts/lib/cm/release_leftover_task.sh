#!/usr/bin/env bash
# team/scripts/lib/cm/release_leftover_task.sh
#
# A release task ships its own version or nothing. Sourced by
# release_preflight.sh, whose cm_release_preflight calls the first function
# below right after it resolves RELEASE_STATE, before any git command, and
# the second at Step 2 when no RC branch exists.
#
#   cm_release_leftover_task_check
#       The release task this run is for is named by
#       PGAI_CM_SCRIPTED_RELEASE_TASK (the wake's scripted run), else by
#       PGAI_TASK_ID (a CM session); only a CM-* task counts. When that
#       task's README names a ## Release Version vX.Y.Z and release-state.md
#       names another version as the Active RC, nothing is shipped and no
#       branch, tag or state file changes: one line
#         [cm-release] Leftover release task: <sentence>
#       names both versions, the dual-channel cm-release.leftover-release-task
#       notice follows, and the run exits
#         6  when the task's version is already released (its release tag
#            <prefix><version> exists locally): the task closes DONE;
#         5  when it is not: the task is set WONT-DO first.
#       Returns 0, having printed nothing, in every other case: no task in
#       the environment, a task that is not CM-*, no task README, no
#       ## Release Version, Active RC none (left to
#       cm_release_leftover_task_check_none_open at Step 2), the task's
#       version is the Active RC, or a --decide-only run (it ships nothing).
#
#   cm_release_leftover_task_check_none_open
#       Step 2's test, run when no RC branch exists and
#       cm_release_resume_close has resumed nothing. When the same release
#       task names a version whose release tag exists locally and the Active
#       RC is none (the release shipped by another hand: a forced or plain
#       release.sh run by the operator, or an OVERWATCH ship), nothing
#       changes: the same Leftover release task line names the version and
#       its tag, the same notice follows, and the run exits 6: the task
#       closes DONE. Returns 0, having printed nothing, in every other case:
#       no such task, a version without its tag, an Active RC that is not
#       none, or a --decide-only run; Step 2 then stops on the missing RC
#       branch as before.
#
# Reads, by call time: PROJECT_NAME, KANBAN_ROOT, RELEASE_STATE, REPO_ROOT,
# _CM_PROJECT_ROOT, PGAI_TASKS_DIR (the task folder's parent when the
# project's own tasks/ does not hold it), _CM_DECIDE_ONLY. Uses read_field
# (common.sh), read_md_field (md_field.sh), pp_prefix_tag, pp_run_ops and
# pgai_emit_error_contract. No inline Python: the WONT-DO is written by
# pgai_agent_kanban.task_status.

# Guard against double-sourcing.
if declare -F cm_release_leftover_task_check >/dev/null 2>&1; then
    return 0
fi

# _cm_release_leftover_task: set _CM_LEFTOVER_TASK and _CM_LEFTOVER_VERSION
# to this run's CM-* release task and its ## Release Version; return 1 when
# there is none (no task, not CM-*, no README, no well-formed version).
_cm_release_leftover_task() {
  _CM_LEFTOVER_TASK="${PGAI_CM_SCRIPTED_RELEASE_TASK:-${PGAI_TASK_ID:-}}"
  _CM_LEFTOVER_VERSION=""
  [[ "$_CM_LEFTOVER_TASK" == CM-* ]] || return 1
  local readme="${_CM_PROJECT_ROOT:-}/tasks/${_CM_LEFTOVER_TASK}/README.md"
  [[ -f "$readme" ]] || readme="${PGAI_TASKS_DIR:-}/${_CM_LEFTOVER_TASK}/README.md"
  [[ -f "$readme" ]] || return 1
  _CM_LEFTOVER_VERSION="$(read_md_field --value "$readme" "Release Version" 2>/dev/null)" || return 1
  [[ "$_CM_LEFTOVER_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

# _cm_release_leftover_tag <version>: print the version's release tag
# <prefix><version>; return 0 when that tag exists locally, 1 when not.
_cm_release_leftover_tag() {
  local tag
  tag="$(pp_prefix_tag "$PROJECT_NAME" "$1" 2>/dev/null)" || tag="$1"
  echo "$tag"
  git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/tags/${tag}^{commit}" >/dev/null 2>&1
}

cm_release_leftover_task_check() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  _cm_release_leftover_task || return 0
  local task="$_CM_LEFTOVER_TASK" version="$_CM_LEFTOVER_VERSION" active tag sentence
  active="$(read_field "Active RC" 2>/dev/null)" || return 0
  [[ "$active" == "none" || "$active" == "$version" ]] && return 0
  local code=5
  if tag="$(_cm_release_leftover_tag "$version")"; then
    code=6
    sentence="${task} is for ${version}, which is already released as tag ${tag}; the open release is ${active}, so nothing was shipped and the task closes DONE."
  else
    sentence="${task} is for ${version}, which is not released (no tag ${tag}) and is not the open release ${active}, so nothing was shipped and the task is closed WONT-DO."
    pp_run_ops pgai_agent_kanban.task_status --project "$PROJECT_NAME" --key "$task" --state WONT-DO \
      --needs-human no --summary "Release of ${version} not run: ${sentence}" >/dev/null 2>&1 \
      || echo "[cm-release] WARNING: ${task} could not be set to WONT-DO; set it with: bash ${KANBAN_ROOT}/scripts/task-status.sh --project ${PROJECT_NAME} --key ${task} --state WONT-DO --needs-human no" >&2
  fi
  echo "[cm-release] Leftover release task: ${sentence}"
  # BLOCK-WORTHY: a release task ships its own version or nothing; shipping
  # the open release under it would publish a release nobody finished.
  pgai_emit_error_contract "cm-release.leftover-release-task" \
    "${sentence} The open release ${active} ships from its own release task." \
    "env -u PGAI_TASK_ID -u PGAI_CM_SCRIPTED_RELEASE_TASK $(printf '%q' "${KANBAN_ROOT}/scripts/cm/release.sh") --project $(printf '%q' "$PROJECT_NAME") --decide-only"
  # CENSUS-ANCHOR: release-leftover-task-01
  exit "$code"
}

cm_release_leftover_task_check_none_open() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  _cm_release_leftover_task || return 0
  local task="$_CM_LEFTOVER_TASK" version="$_CM_LEFTOVER_VERSION" active tag sentence
  active="$(read_field "Active RC" 2>/dev/null)" || return 0
  [[ "$active" == "none" ]] || return 0
  tag="$(_cm_release_leftover_tag "$version")" || return 0
  sentence="${task} is for ${version}, which is already released as tag ${tag}; no release is open, so nothing was shipped and the task closes DONE."
  echo "[cm-release] Leftover release task: ${sentence}"
  # BLOCK-WORTHY: a release task ships its own version or nothing; with no
  # RC branch there is nothing to ship, and the version shipped already.
  pgai_emit_error_contract "cm-release.leftover-release-task" \
    "${sentence} The next release opens from its own release task." \
    "git -C $(printf '%q' "$REPO_ROOT") log -1 --oneline $(printf '%q' "$tag")"
  # CENSUS-ANCHOR: release-leftover-task-02
  exit 6
}
