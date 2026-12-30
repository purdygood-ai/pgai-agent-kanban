#!/usr/bin/env bash
# team/scripts/lib/cm/release_close_marker.sh
#
# CM release close marker: <project root>/release-state/<version>.closing,
# the file a release keeps from just before Step 13 cuts the tag until its
# closing summary. It holds what the post-tag steps read from this process's
# memory, and the post-tag steps that have finished, so a close interrupted
# after the tag can be finished from it. Sourced by release_close.sh; the
# marker is read and written by pgai_agent_kanban.cm.close_marker (its
# docstring carries the JSON layout and the CLI), through pp_run_ops, and
# every write is atomic (a killed write leaves the previous complete marker,
# or none).
#
# Lifetime
# --------
#   written  cm_release_finalize (release_finalize.sh), once every pre-tag
#            stop has passed: just before `git tag`, or, on a re-run whose
#            tag already points at main, where Step 13 reports it complete.
#            A fresh marker each time: an empty finished list, no snapshot.
#            A failed `git tag` removes it again, so a release that stops
#            before the tag leaves none. Also cm_release_resume_tagged_rc
#            (release_resume.sh), for an RC tagged at main's head with no
#            marker (ship-rc.sh writes none): a fresh marker, no saved values.
#   updated  _cm_release_close_run adds each post-tag step it ran when that
#            step ends (a skipped, unfinished or halted step is absent), with
#            the closing summary's outcome values as they then stand; Step
#            13c's bundle-promotion saves the running-bug snapshot as soon as
#            it is taken, before anything is promoted.
#   removed  by the closing summary, after its last line and before `exit 0`.
#            A HALT after the tag leaves the marker in place.
#
# What it holds (values and lists keyed by these shell variable names)
# --------------------------------------------------------------------
#   verification result   _VERIFICATION_UNVERIFIED, _VERIFICATION_CASE,
#                         _VERIFICATION_CAUSE, _VERIFICATION_REQUEUED and the
#                         TESTER report values _TESTER_STATUS,
#                         _TESTER_TASK_FOUND, _TESTER_RECOMMENDATION,
#                         _TESTER_SYSTEMIC_RISK, _TESTER_REPORT_PATH,
#                         _HAS_LARGE_FIX_EFFORT
#   ship-posture result   _SHIP_POSTURE, _SHIP_DECISION, _SHIP_HALT_KEY,
#                         _AUTO_SHIP_TRIGGER, _RELEASE_NOTES_STATUS
#   TESTER task id        _TESTER_TASK_ID
#   auto-resolve log      _CM_AUTORESOLVE_LOG
#   override event        _CM_OPERATOR_OVERRIDE_LOG
#   auto-ship events      _CM_AUTO_SHIP_EVENTS (a list)
#   campaign-spend state  the text of <project root>/DEFER-LOW-BUGS when the
#                         marker was written, or null when there was none
#   fidelity gate         _CM_FIDELITY_GATE_OUTCOME (the summary reads it)
#   step outcomes         _CM_RC_ORIGIN_DELETE_OUTCOME,
#                         _CM_RC_LOCAL_DELETE_OUTCOME, _CM_PUSH_MAIN_OUTCOME,
#                         _CM_PUSH_TAGS_OUTCOME, _CM_FIXED_IN_OUTCOME,
#                         _CM_ARCHIVE_OUTCOME, saved as each step ends
#   integration level     _CM_INTEGRATION_LEVEL, _CM_INTEGRATION_NOT_RUN,
#                         from Step 13d on (release_integration_level.sh)
#   squashed RC commit    _CM_RC_SQUASHED_COMMIT, saved as each step ends
#                         (Steps 10 and 11 read it; release_rc_branch.sh)
#   running-bug snapshot  _cm_release_bugs_dir, _CM_RUNNING_BUGS_OK and
#                         _CM_RUNNING_BUGS, from Step 13c on
#   finished steps        cm_release_close_steps names, in the order they ended
# A variable that is unset when the marker is written is left out of it.
#
# Functions
# ---------
#   cm_release_close_marker_path            prints the marker path; status 1
#                                           when no project root or version
#   cm_release_close_marker_write           starts the marker (see Lifetime)
#   cm_release_close_marker_step_done <step>
#   cm_release_close_marker_save_bug_snapshot <bugs_dir>
#   cm_release_close_marker_remove
#   cm_release_close_marker_stranded_heads <repo_root> <main_branch> <tag>
#                                           status 0 (printing both commits)
#                                           when the tag is not at main's head
#   cm_release_close_marker_report_stranded <kanban_root> <project> <marker>
#                                           <main_branch> <main_sha> <tag_sha>
#                                           the marker's one inbox entry when
#                                           its close cannot be resumed (the
#                                           release resume and OVERWATCH's
#                                           stale-RC check both call it)
# None ever fails the release: a write that fails prints one WARNING on
# stderr naming the marker and the release carries on (only a re-run after a
# kill needs the marker). With no marker on disk, step_done and
# save_bug_snapshot do nothing, so a close stage run without one (a test, a
# caller that never wrote one) is unchanged. On success none prints anything.
#
# Globals read: _CM_PROJECT_ROOT (else KANBAN_ROOT/projects/PROJECT_NAME),
# ACTIVE_RC, PROJECT_NAME, RELEASE_TAG and the variables listed above.
# Dependencies (by call time): pp_run_ops (team/scripts/lib/pp_run_ops.sh);
# git, read-only, for stranded_heads.
# No inline Python: every Python call is the close_marker module.

# Guard against double-sourcing.
if declare -F cm_release_close_marker_write >/dev/null 2>&1; then
    return 0
fi

# This file's directory, resolved once at load (release_close.sh, beside it,
# names the post-tag steps for cm_release_close_marker_report_stranded).
_CM_CLOSE_MARKER_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || _CM_CLOSE_MARKER_LIB_DIR=""

# The scalar values the marker keeps from before the tag.
_CM_CLOSE_MARKER_VALUES=(
  _VERIFICATION_UNVERIFIED _VERIFICATION_CASE _VERIFICATION_CAUSE _VERIFICATION_REQUEUED
  _TESTER_STATUS _TESTER_TASK_FOUND _TESTER_RECOMMENDATION _TESTER_SYSTEMIC_RISK
  _TESTER_REPORT_PATH _HAS_LARGE_FIX_EFFORT
  _SHIP_POSTURE _SHIP_DECISION _SHIP_HALT_KEY _AUTO_SHIP_TRIGGER _RELEASE_NOTES_STATUS
  _TESTER_TASK_ID _CM_AUTORESOLVE_LOG _CM_OPERATOR_OVERRIDE_LOG _CM_FIDELITY_GATE_OUTCOME
)

# The outcomes the closing summary reads, saved each time a step ends.
_CM_CLOSE_MARKER_OUTCOMES=(
  _CM_RC_ORIGIN_DELETE_OUTCOME _CM_RC_LOCAL_DELETE_OUTCOME _CM_PUSH_MAIN_OUTCOME
  _CM_PUSH_TAGS_OUTCOME _CM_FIXED_IN_OUTCOME _CM_ARCHIVE_OUTCOME
  _CM_INTEGRATION_LEVEL _CM_INTEGRATION_NOT_RUN _CM_RC_SQUASHED_COMMIT
)

# The project directory the marker lives under; status 1 when unknown.
_cm_release_close_marker_root() {
  if [[ -n "${_CM_PROJECT_ROOT:-}" ]]; then
    printf '%s\n' "$_CM_PROJECT_ROOT"
  elif [[ -n "${KANBAN_ROOT:-}" && -n "${PROJECT_NAME:-}" ]]; then
    printf '%s\n' "${KANBAN_ROOT}/projects/${PROJECT_NAME}"
  else
    return 1
  fi
}

cm_release_close_marker_path() {
  local root
  root="$(_cm_release_close_marker_root)" || return 1
  [[ -n "${ACTIVE_RC:-}" ]] || return 1
  printf '%s\n' "${root}/release-state/${ACTIVE_RC}.closing"
}

# Helper: append --value=NAME=VALUE to the caller's _marker_args for each
# named variable that is set. Usage: _cm_release_close_marker_add_values <name>...
_cm_release_close_marker_add_values() {
  local name
  for name in "$@"; do
    if [[ -n "${!name+set}" ]]; then
      _marker_args+=("--value=${name}=${!name}")
    fi
  done
  return 0
}

# Helper: run one close_marker command; a failure is one WARNING, never an exit.
# Usage: _cm_release_close_marker_call <what_failed> <marker> <command> [args...]
_cm_release_close_marker_call() {
  local what="$1" marker="$2" out="" rc=0
  shift 2
  out="$(pp_run_ops pgai_agent_kanban.cm.close_marker "$@" 2>&1)" || rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "[cm-release] WARNING: could not ${what} the close marker ${marker} (exit ${rc}: ${out//$'\n'/ }); the release continues, but a re-run after an interruption cannot finish this close from it." >&2
  fi
  return 0
}

cm_release_close_marker_write() {
  local marker root item
  marker="$(cm_release_close_marker_path)" || return 0
  root="$(_cm_release_close_marker_root)" || return 0
  local -a _marker_args=(write "$marker" --project "${PROJECT_NAME:-}" --version "$ACTIVE_RC"
                         "--tag=${RELEASE_TAG:-}" "--campaign-file=${root}/DEFER-LOW-BUGS"
                         --list=_CM_AUTO_SHIP_EVENTS)
  _cm_release_close_marker_add_values "${_CM_CLOSE_MARKER_VALUES[@]}"
  for item in ${_CM_AUTO_SHIP_EVENTS[@]+"${_CM_AUTO_SHIP_EVENTS[@]}"}; do
    _marker_args+=("--list-item=_CM_AUTO_SHIP_EVENTS=${item}")
  done
  _cm_release_close_marker_call write "$marker" "${_marker_args[@]}"
  return 0
}

# cm_release_close_marker_step_done <step>: <step> has ended.
cm_release_close_marker_step_done() {
  local marker
  marker="$(cm_release_close_marker_path)" || return 0
  [[ -f "$marker" ]] || return 0
  local -a _marker_args=(step-done "$marker" "$1")
  _cm_release_close_marker_add_values "${_CM_CLOSE_MARKER_OUTCOMES[@]}"
  _cm_release_close_marker_call "record step $1 in" "$marker" "${_marker_args[@]}"
  return 0
}

# cm_release_close_marker_save_bug_snapshot <bugs_dir>: Step 13c's snapshot,
# from _CM_RUNNING_BUGS_OK and _CM_RUNNING_BUGS.
cm_release_close_marker_save_bug_snapshot() {
  local marker item
  marker="$(cm_release_close_marker_path)" || return 0
  [[ -f "$marker" ]] || return 0
  local -a _marker_args=(save-bug-snapshot "$marker" "--bugs-dir=$1" --ok "${_CM_RUNNING_BUGS_OK:-0}")
  for item in ${_CM_RUNNING_BUGS[@]+"${_CM_RUNNING_BUGS[@]}"}; do
    _marker_args+=("--bug=${item}")
  done
  _cm_release_close_marker_call "save the running-bug snapshot to" "$marker" "${_marker_args[@]}"
  return 0
}

cm_release_close_marker_remove() {
  local marker
  marker="$(cm_release_close_marker_path)" || return 0
  if [[ -e "$marker" ]] && ! rm -f -- "$marker"; then
    echo "[cm-release] WARNING: could not remove the close marker ${marker}; the release is complete, so remove it by hand: rm -f $(printf '%q' "$marker")" >&2
  fi
  return 0
}

# cm_release_close_marker_stranded_heads <repo_root> <main_branch> <tag>
# Prints "<tag commit> <main head>" and returns 0 when both exist and differ:
# main's head is no longer the tag, so cm_release_resume_close
# (release_resume.sh) cannot resume that version's close. Status 1 when the
# tag or the main branch does not resolve, or the tag is at main's head.
cm_release_close_marker_stranded_heads() {
  local repo="$1" main="$2" tag="$3" tag_sha="" main_sha=""
  [[ -n "$repo" && -n "$main" && -n "$tag" ]] || return 1
  tag_sha="$(git -C "$repo" rev-parse --verify --quiet "refs/tags/${tag}^{commit}" 2>/dev/null)" || return 1
  main_sha="$(git -C "$repo" rev-parse --verify --quiet "refs/heads/${main}^{commit}" 2>/dev/null)" || return 1
  [[ -n "$tag_sha" && -n "$main_sha" && "$tag_sha" != "$main_sha" ]] || return 1
  printf '%s %s\n' "$tag_sha" "$main_sha"
}

# cm_release_close_marker_report_stranded <kanban_root> <project> <marker> <main_branch> <main_sha> <tag_sha>
# The one operator-inbox entry for a close marker whose tag is no longer at
# main's head (close_marker report-stranded): it names the version, the
# finished steps and every step of cm_release_close_steps the marker does
# not list. Written once per marker -- the marker records the entry, and a
# marker that already does writes nothing. Prints the module's
# entry_id= / written= / not_done= lines; on failure prints why on stdout
# and returns 1, never exiting the caller. The step list comes from
# cm_release_close_steps when it is loaded, else from release_close.sh
# sourced in a subshell (an OVERWATCH check loads only this file).
cm_release_close_marker_report_stranded() {
  local root="$1" project="$2" marker="$3" main="$4" main_sha="$5" tag_sha="$6"
  local -a steps=() args=()
  if declare -F cm_release_close_steps >/dev/null 2>&1; then
    mapfile -t steps < <(cm_release_close_steps)
  else
    mapfile -t steps < <(source "${_CM_CLOSE_MARKER_LIB_DIR}/release_close.sh" >/dev/null 2>&1 && cm_release_close_steps)
  fi
  if [[ ${#steps[@]} -eq 0 ]]; then
    echo "the post-tag step list could not be read from ${_CM_CLOSE_MARKER_LIB_DIR}/release_close.sh"
    return 1
  fi
  args=(report-stranded "$marker" --kanban-root "$root" --project "$project" --main-branch "$main"
        "--main-sha=${main_sha}" "--tag-sha=${tag_sha}")
  local step
  for step in "${steps[@]}"; do
    args+=("--step=${step}")
  done
  local out="" rc=0
  out="$(pp_run_ops pgai_agent_kanban.cm.close_marker "${args[@]}" 2>&1)" || rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "close_marker report-stranded exited ${rc}: ${out//$'\n'/ }"
    return 1
  fi
  printf '%s\n' "$out"
}
