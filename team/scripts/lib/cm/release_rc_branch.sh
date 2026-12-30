#!/usr/bin/env bash
# team/scripts/lib/cm/release_rc_branch.sh
#
# CM release close: Steps 10 and 11, which delete the RC branch on the remote
# and then locally -- each only while the release holds the branch's tip.
# Sourced by release_close.sh, whose _cm_release_close_sequence runs them as
# the rc-branch-remote-delete and rc-branch-local-delete steps.
#
# The squashed commit
# -------------------
# The release holds the RC commit Step 6 squashed: RC_SHA (release_squash.sh),
# copied into _CM_RC_SQUASHED_COMMIT when cm_release_close starts, so the close
# marker saves it with the step outcomes and a resumed close reads it back. A
# close with neither (a resume of a ship-rc.sh tag, or a marker written before
# the commit was saved) takes the local RC branch's tip when
# _cm_release_prior_squash_commit (release_squash.sh) finds this RC's squash on
# main with that tip's tree. With no squashed commit known, nothing is deleted:
# both branches are kept as below.
#
# Step 10 (push_to_remote-gated; a non-CM PGAI_AGENT_ROLE asks no remote and
# the outcome stays not-run):
#   - the remote tip is read with git ls-remote; no such branch is
#     already-absent; a remote that cannot be read is FAILED (push lag);
#   - a tip that is the squashed commit or an ancestor of it (a remote branch
#     behind the local one, since task merges are never pushed) is deleted
#     with a lease on that tip, --force-with-lease=refs/heads/<rc>:<tip>; a
#     refused delete is FAILED, recorded as push lag after Step 14, whose
#     Push Lag Event names the squashed commit on an "RC Tip:" line;
#   - any other tip (another clone's commit, a rewritten branch) is kept:
#     outcome "kept <tip>", one line and one operator inbox entry.
# Step 11:
#   - an absent local branch is already-absent;
#   - a tip that is the squashed commit is deleted (git branch -D);
#   - any other tip (a commit that reached the branch after the squash) is
#     renamed to unshipped/<rc branch>-<short sha>, out of <prefix>rc/* so the
#     next release's preflight does not count it: outcome "kept <new name>",
#     one line and one operator inbox entry.
#
# Globals read: REPO_ROOT, RC_BRANCH, ACTIVE_RC, PROJECT_NAME, KANBAN_ROOT,
# _CM_PUSH_TO_REMOTE, _CM_RC_SQUASHED_COMMIT, RC_SHA, and cm_release_close's
# _close_remote local through bash's dynamic scope. Sets
# _CM_RC_ORIGIN_DELETE_OUTCOME, _CM_RC_LOCAL_DELETE_OUTCOME and, when it finds
# it, _CM_RC_SQUASHED_COMMIT.
# Dependencies by call time: git_step (cm/release.sh),
# pp_agent_role_may_contact_remote (project_paths.sh); operator_inbox_notice
# is sourced below. No inline Python.

# Guard against double-sourcing.
if declare -F _cm_release_close_rc_branch_remote_delete >/dev/null 2>&1; then
    return 0
fi

# operator_inbox_notice: the one inbox entry a kept RC branch gets.
# shellcheck source=../operator_inbox_notice.sh
source "$(dirname "${BASH_SOURCE[0]}")/../operator_inbox_notice.sh"

# _cm_release_rc_branch_squashed_commit
# Sets _CM_RC_SQUASHED_COMMIT when it is empty (see "The squashed commit");
# leaves it empty when the commit cannot be known. Call it directly, never in
# a command substitution, or the value is lost.
_cm_release_rc_branch_squashed_commit() {
  [[ -n "${_CM_RC_SQUASHED_COMMIT:-}" ]] && return 0
  _CM_RC_SQUASHED_COMMIT="${RC_SHA:-}"
  [[ -n "$_CM_RC_SQUASHED_COMMIT" ]] && return 0
  declare -F _cm_release_prior_squash_commit >/dev/null 2>&1 || return 0
  local tip
  tip="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/heads/${RC_BRANCH}^{commit}" 2>/dev/null)" || return 0
  [[ -n "$(_cm_release_prior_squash_commit)" ]] && _CM_RC_SQUASHED_COMMIT="$tip"
  return 0
}

# _cm_release_rc_branch_held <tip>: status 0 when <tip> is the squashed commit
# or an ancestor of it (a commit this repository does not have is neither).
_cm_release_rc_branch_held() {
  local tip="$1" squashed="${_CM_RC_SQUASHED_COMMIT:-}"
  [[ -n "$squashed" && -n "$tip" ]] || return 1
  [[ "$tip" == "$squashed" ]] && return 0
  git -C "$REPO_ROOT" merge-base --is-ancestor "$tip" "$squashed" 2>/dev/null
}

# _cm_release_rc_branch_notice <kept> <look>
# One operator inbox entry (write_entry --once) naming the kept branch and its
# commit (<kept>, e.g. "origin/ai_rc/v1.2.3 at <sha>") and how to see it
# (<look>, a command); one line names the entry, or why none was written.
_cm_release_rc_branch_notice() {
  local kept="$1" look="$2" entry question meanwhile how_to_answer
  question="${ACTIVE_RC} shipped without ${kept}: the commit reached ${RC_BRANCH} after the release squashed ${_CM_RC_SQUASHED_COMMIT:-it}, so the branch was kept rather than deleted. Ship that work in the next release, or discard it?"
  meanwhile="${ACTIVE_RC} was tagged and closed as usual. The kept branch is left exactly as it was found; nothing reads or deletes it."
  how_to_answer="See the commit: ${look}. Merge it into the next release, or delete the branch."
  if entry="$(operator_inbox_notice "${KANBAN_ROOT:-}" "${PROJECT_NAME:-}" "rc:${ACTIVE_RC}" \
      "$question" "$meanwhile" "$how_to_answer")"; then
    echo "  Operator inbox ${entry} names the kept branch and its commit."
  else
    echo "  WARNING: the operator inbox entry naming the kept branch was not written: ${entry}" >&2
  fi
  return 0
}

# Step 10: delete the RC branch on the remote, leased on a tip the release holds.
_cm_release_close_rc_branch_remote_delete() {
  echo "[Step 10] Deleting $RC_BRANCH on ${_close_remote}..."
  if [[ "$_CM_PUSH_TO_REMOTE" != "true" ]]; then
    echo "[push_to_remote=false] skipping ${_close_remote} push for ${PROJECT_NAME}: git push ${_close_remote} --delete $RC_BRANCH (Step 10)"
    _CM_RC_ORIGIN_DELETE_OUTCOME="skipped"
    return 0
  fi
  pp_agent_role_may_contact_remote "[Step 10]" "git ls-remote --heads ${_close_remote} $RC_BRANCH and its delete" \
    || return 0
  _cm_release_rc_branch_squashed_commit
  local listing tip="" sha ref
  if ! listing="$(git -C "$REPO_ROOT" ls-remote --heads "$_close_remote" "refs/heads/${RC_BRANCH}" 2>&1)"; then
    _CM_RC_ORIGIN_DELETE_OUTCOME="FAILED"
    echo "[Step 10] WARNING: could not read $RC_BRANCH on ${_close_remote} (${listing//$'\n'/ }); the release continues (recorded as push lag after Step 14)." >&2
    return 0
  fi
  while IFS=$' \t' read -r sha ref; do
    [[ "$ref" == "refs/heads/${RC_BRANCH}" ]] && tip="$sha"
  done <<<"$listing"
  if [[ -z "$tip" ]]; then
    echo "[Step 10] step 10: already complete, continuing — $RC_BRANCH is already absent on ${_close_remote} (deleted in prior run or never pushed)."
    _CM_RC_ORIGIN_DELETE_OUTCOME="already-absent"
  elif _cm_release_rc_branch_held "$tip"; then
    _CM_RC_ORIGIN_DELETE_OUTCOME="deleted"
    git -C "$REPO_ROOT" push "--force-with-lease=refs/heads/${RC_BRANCH}:${tip}" "$_close_remote" --delete "$RC_BRANCH" \
      || { _CM_RC_ORIGIN_DELETE_OUTCOME="FAILED"
        echo "[Step 10] WARNING: ${_close_remote} refused deleting $RC_BRANCH; the release continues (recorded as push lag after Step 14)." >&2; }
  else
    _CM_RC_ORIGIN_DELETE_OUTCOME="kept ${tip}"
    echo "[Step 10] $RC_BRANCH kept on ${_close_remote}: its tip ${tip} is a commit this release does not hold (it squashed ${_CM_RC_SQUASHED_COMMIT:-an unknown commit})."
    _cm_release_rc_branch_notice "${_close_remote}/${RC_BRANCH} at ${tip}" \
      "git -C $(printf '%q' "$REPO_ROOT") fetch $(printf '%q' "$_close_remote") $(printf '%q' "refs/heads/${RC_BRANCH}") && git -C $(printf '%q' "$REPO_ROOT") log --oneline ${_CM_RC_SQUASHED_COMMIT:-$RELEASE_TAG}..FETCH_HEAD"
  fi
  return 0
}

# Step 11: delete the local RC branch at the squashed commit, else rename it.
_cm_release_close_rc_branch_local_delete() {
  echo "[Step 11] Deleting local branch $RC_BRANCH..."
  local tip short kept_as
  tip="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/heads/${RC_BRANCH}^{commit}" 2>/dev/null)" || tip=""
  if [[ -z "$tip" ]]; then
    echo "[Step 11] step 11: already complete, continuing — local branch $RC_BRANCH is already absent (deleted in prior run)."
    _CM_RC_LOCAL_DELETE_OUTCOME="already-absent"
    return 0
  fi
  _cm_release_rc_branch_squashed_commit
  if [[ "$tip" == "${_CM_RC_SQUASHED_COMMIT:-}" ]]; then
    git_step "git branch -D $RC_BRANCH" git -C "$REPO_ROOT" branch -D "$RC_BRANCH"
    _CM_RC_LOCAL_DELETE_OUTCOME="deleted"
    return 0
  fi
  short="$(git -C "$REPO_ROOT" rev-parse --short "$tip" 2>/dev/null)" || short="${tip:0:7}"
  kept_as="unshipped/${RC_BRANCH}-${short}"
  git_step "git branch -m $RC_BRANCH $kept_as" git -C "$REPO_ROOT" branch -m "$RC_BRANCH" "$kept_as"
  _CM_RC_LOCAL_DELETE_OUTCOME="kept ${kept_as}"
  echo "[Step 11] $RC_BRANCH kept locally as ${kept_as}: its tip ${tip} is a commit this release does not hold (it squashed ${_CM_RC_SQUASHED_COMMIT:-an unknown commit})."
  _cm_release_rc_branch_notice "local branch ${kept_as} at ${tip}" \
    "git -C $(printf '%q' "$REPO_ROOT") log --oneline ${_CM_RC_SQUASHED_COMMIT:-$RELEASE_TAG}..$(printf '%q' "$kept_as")"
  return 0
}
