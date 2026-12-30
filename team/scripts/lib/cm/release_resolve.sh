#!/usr/bin/env bash
# team/scripts/lib/cm/release_resolve.sh
#
# CM release stage: what cm/release.sh does instead of halting when a
# mechanical step fails without damage. Sourced by release_squash.sh,
# release_finalize.sh and release_close.sh (below their own double-sourcing
# guards), so a caller that sources any one resolves the function it needs.
#
# Squash conflict (trigger 5) -- cm_release_resolve_squash_conflict
#   The squash into main left unmerged paths the UD/DU auto-resolver could
#   not clear. The squash is backed out (main returns to MAIN_SHA; nothing
#   was committed), then pgai_agent_kanban.cm.release_resolve squash-conflict
#   asks the resolution matrix whether the RC may be cancelled and rebundled
#   -- the resolution stage's CANCEL-AND-REBUNDLE drill -- and writes one
#   operator inbox entry naming every conflicting path. Commits only the
#   remote's RC branch has are taken into the dev tree's first, so the entry's
#   RC tip holds them. Cancelled: no HALT, the release exits 5. Not cancelled
#   (an approval gate, the retry ceiling, remote commits that cannot be taken
#   in as a fast-forward, a failed cancel, a module that would not run): the
#   trigger 5 HALT, whose remedy is the cancel. A squash that failed with no unmerged path is not
#   a conflict this stage can name; it HALTs on trigger 5 as before.
#
# Push failure (trigger 6) -- cm_release_record_push_lag
#   Called once after Step 14 with the remote. When any push the release
#   made to the remote failed (Step 10's RC-branch delete, Step 14's main or
#   tag push), it narrates one dual-channel notice and appends one
#   "## Push Lag Event" to release-state.md naming what did not reach the
#   remote. The release still exits 0: the commits and the tag stay ahead of
#   the remote in git. The scheduled push-lag check (check-push-lag.sh)
#   pushes main and the tag once the remote accepts only for an explicit
#   push_to_remote = true; for any other value -- an absent key, which the
#   release still pushes for, included -- nothing retries the push, and the
#   notice says so and names scripts/cm/push-watchdog.sh, the command the
#   operator runs (cm_release_push_lag_retry). An RC branch left on the
#   remote is named in the event ("<branch> (still on <remote>; deletion
#   failed)") with the commit the release squashed on an "RC Tip: <commit>"
#   line, and push-watchdog.sh deletes it from there once the remote accepts
#   and main is on it -- only while its tip is that commit or an ancestor of
#   it. The event is appended once per version: a
#   re-run that finds a Push Lag Event already naming ACTIVE_RC still
#   narrates the notice but appends nothing (cm_release_record_missing,
#   release_record_once.sh).
#
# Push skipped on a refused push_to_remote -- cm_release_record_refused_push
#   Called by Step 14 instead when it pushed nothing because push_to_remote
#   is neither true nor false. One operator inbox entry, source
#   rc:<version>, names the value and the file, says that main and the tag
#   were not pushed, gives push_to_remote = true and push_to_remote = false
#   without choosing, and says that the push-lag check pushes them once the
#   value is true. Written once per release (operator_inbox_notice --once).
#
# Tag already on the remote (trigger 7) -- cm_release_resolve_tag_on_remote
#   Step 13 found the release tag on the remote before cutting it. One
#   operator inbox entry names the tag (pgai_agent_kanban.cm.release_resolve
#   tag-on-remote), and the release exits 6 without a HALT and without
#   cutting the tag; the EXIT trap (cm_release_cleanup_on_exit) returns main
#   to its pre-release commit, so no branch, tag or release-state.md changes.
#
# Globals read: PROJECT_NAME, ACTIVE_RC, KANBAN_ROOT, REPO_ROOT,
# MAIN_BRANCH, RC_BRANCH, MAIN_SHA, RC_SHA, RELEASE_TAG, RELEASE_STATE,
# PP_PUSH_CFG_FILE (the config the release's push decision read), PP_PUSH_REFUSAL
# and PP_PUSH_REFUSED_VALUE (pp_push_policy, for a refused push_to_remote),
# _CM_RC_ORIGIN_DELETE_OUTCOME, _CM_PUSH_MAIN_OUTCOME, _CM_PUSH_TAGS_OUTCOME,
# _CM_RC_SQUASHED_COMMIT (the Push Lag Event's RC Tip: line).
# Written: MAIN_SHA is cleared after a cancelled RC (main is where the cancel
# left it; the EXIT trap has nothing to roll back).
# Dependencies (sourced before these run): cm_halt (release_preflight.sh),
# pp_run_ops (pp_run_ops.sh), pgai_emit_error_contract (error_contract.sh).
# Sourced here: cm_release_record_missing (release_record_once.sh), operator_inbox_notice
# (operator_inbox_notice.sh).
# No inline Python: every Python call is a module.

# Guard against double-sourcing.
if declare -F cm_release_resolve_squash_conflict >/dev/null 2>&1; then
    return 0
fi

# shellcheck source=release_record_once.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_record_once.sh"
# shellcheck source=../operator_inbox_notice.sh
source "$(dirname "${BASH_SOURCE[0]}")/../operator_inbox_notice.sh"

# Helper: the value of one key=value line in a module's output.
# Usage: _cm_release_resolve_field <key> <output>
_cm_release_resolve_field() {
  local key="$1" line
  while IFS= read -r line; do
    if [[ "$line" == "${key}="* ]]; then
      printf '%s\n' "${line#"${key}"=}"
      return 0
    fi
  done <<< "$2"
  return 0
}

# cm_release_resolve_squash_conflict <squash_rc>
# Never returns: exits 5 after a cancelled RC, otherwise HALTs (cm_halt).
cm_release_resolve_squash_conflict() {
  local squash_rc="$1"
  local -a paths=()
  mapfile -d '' -t paths < <(git -C "$REPO_ROOT" diff -z --name-only --diff-filter=U 2>/dev/null)
  if [[ ${#paths[@]} -eq 0 ]]; then
    cm_halt \
      "cm-release.trigger-5.squash-conflict" \
      "Trigger 5: git merge --squash ${RC_BRANCH} into ${MAIN_BRANCH} failed (rc=${squash_rc}) without leaving an unmerged path the UD/DU auto-resolver could name — git state may be damaged." \
      "git -C $(printf '%q' "$REPO_ROOT") status"
  fi
  echo "[Step 6] Squash conflict on ${#paths[@]} path(s): ${paths[*]}"
  echo "[Step 6] Backing the squash out: ${MAIN_BRANCH} returns to $(echo "$MAIN_SHA" | cut -c1-7); nothing was committed."
  if ! git -C "$REPO_ROOT" reset -q --hard "$MAIN_SHA"; then
    cm_halt \
      "cm-release.trigger-5.squash-conflict" \
      "Trigger 5: git merge --squash ${RC_BRANCH} into ${MAIN_BRANCH} conflicted on ${paths[*]}, and backing the squash out (git reset --hard ${MAIN_SHA}) failed — git state may be damaged." \
      "git -C $(printf '%q' "$REPO_ROOT") status"
  fi

  local -a args=(squash-conflict --kanban-root "$KANBAN_ROOT" --project "$PROJECT_NAME" --version "$ACTIVE_RC"
                 --repo-root "$REPO_ROOT" --rc-branch "$RC_BRANCH" --main-branch "$MAIN_BRANCH"
                 --main-sha "$MAIN_SHA" --rc-tip "$RC_SHA")
  local p
  for p in "${paths[@]}"; do
    args+=(--path "$p")
  done
  local out rc=0
  out="$(pp_run_ops pgai_agent_kanban.cm.release_resolve "${args[@]}")" || rc=$?
  local outcome reason entry_id ledger
  outcome="$(_cm_release_resolve_field outcome "$out")"
  reason="$(_cm_release_resolve_field reason "$out")"
  entry_id="$(_cm_release_resolve_field entry_id "$out")"
  ledger="$(_cm_release_resolve_field ledger_entry "$out")"
  while IFS= read -r p; do
    [[ "$p" == action_error=* ]] && echo "[cm-release] WARNING: cancel-and-rebundle step reported: ${p#action_error=}" >&2
  done <<< "$out"

  if [[ $rc -eq 0 && "$outcome" == "cancelled" ]]; then
    MAIN_SHA=""
    # AGENT-RESOLVABLE: nothing shipped, and no stop was written -- the RC
    # was cancelled and its cargo returned for rebundling; the next RC
    # carries it from the current main.
    # CENSUS-ANCHOR: release-resolve-squash-conflict-01
    pgai_emit_error_contract "cm-release.squash-conflict.rebundled" \
      "${ACTIVE_RC} was not shipped: the squash of ${RC_BRANCH} into ${MAIN_BRANCH} conflicted on ${#paths[@]} path(s) (${paths[*]}), so the RC was cancelled and its cargo returned for rebundling (ledger entry ${ledger:-none}; operator inbox entry ${entry_id:-none}). No HALT was written; exit 5 means the RC is gone and its release task closed WONT-DO with it." \
      "$(printf '%q' "${KANBAN_ROOT}/scripts/inbox.sh") --project $(printf '%q' "$PROJECT_NAME") list" \
      "$PROJECT_NAME"
    exit 5
  fi

  [[ $rc -ne 0 ]] && reason="the cancel-and-rebundle module exited ${rc}; see the error block above"
  # The module's own entry already asks about this HALT; cm_halt writes one
  # only when that entry is missing.
  local inbox_flag="--inbox"
  [[ $rc -eq 0 && "$entry_id" == INBOX-* ]] && inbox_flag="--no-inbox"
  cm_halt \
    "cm-release.trigger-5.squash-conflict" \
    "Trigger 5: git merge --squash ${RC_BRANCH} into ${MAIN_BRANCH} conflicted on ${#paths[@]} path(s) (${paths[*]}); the squash was backed out (${MAIN_BRANCH} is at its pre-release commit) and the RC was not cancelled automatically: ${reason:-no reason reported}. Operator inbox entry: ${entry_id:-none}. cancel-rc.sh alone does not return the work: it leaves the release's tasks open and its requirements file running, never planned again; the inbox entry holds the full commands that return it." \
    "$(printf '%q' "${KANBAN_ROOT}/scripts/cm/cancel-rc.sh") --project $(printf '%q' "$PROJECT_NAME") --key $(printf '%q' "$ACTIVE_RC") --yes" \
    "$inbox_flag"
}

# cm_release_resolve_tag_on_remote <remote>
# Never returns: exits 6 after writing the inbox entry.
cm_release_resolve_tag_on_remote() {
  local remote="$1"
  local out rc=0 entry_id
  out="$(pp_run_ops pgai_agent_kanban.cm.release_resolve tag-on-remote --kanban-root "$KANBAN_ROOT" \
           --project "$PROJECT_NAME" --version "$ACTIVE_RC" --repo-root "$REPO_ROOT" \
           --tag "$RELEASE_TAG" --remote "$remote")" || rc=$?
  entry_id="$(_cm_release_resolve_field entry_id "$out")"
  [[ $rc -ne 0 || -z "$entry_id" ]] && entry_id="not written (see the error block above)"
  # BLOCK-WORTHY: cutting a tag the remote already publishes would put a
  # second release under one version; the release stops before the tag, but
  # writes no HALT -- the question goes to the operator inbox and nothing
  # changes locally.
  # CENSUS-ANCHOR: release-resolve-tag-on-remote-01
  pgai_emit_error_contract "cm-release.trigger-7.tag-exists-on-remote" \
    "Trigger 7: tag ${RELEASE_TAG} already exists on ${remote}, so ${ACTIVE_RC} was not tagged or shipped again. No HALT was written and nothing changes locally (${MAIN_BRANCH} returns to its pre-release commit; the RC branch and release-state.md are untouched). Operator inbox entry: ${entry_id}." \
    "git -C $(printf '%q' "$REPO_ROOT") ls-remote --tags $(printf '%q' "$remote") $(printf '%q' "refs/tags/${RELEASE_TAG}")" \
    "$PROJECT_NAME"
  exit 6
}

# cm_release_push_lag_retry <remote>
# Prints, as one clause, what retries a push <remote> refused, by the rule
# check-push-lag.sh acts on (pp_push_lag_setting, push_decision.sh): the
# check pushes main and the tag only for an explicit push_to_remote = true.
# Any other value, an absent key included, promises no retry and names the
# command the operator runs. A setting that cannot be read promises none.
cm_release_push_lag_retry() {
  local remote="$1" setting="unset"
  declare -F pp_push_lag_setting >/dev/null 2>&1 \
    || { declare -F _pp_load_push_decision >/dev/null 2>&1 && _pp_load_push_decision; }
  declare -F pp_push_lag_setting >/dev/null 2>&1 && setting="$(pp_push_lag_setting "${PP_PUSH_CFG_FILE:-}")"
  if [[ "$setting" == "true" ]]; then
    printf 'the push-lag check pushes %s and the tag once %s accepts' "$MAIN_BRANCH" "$remote"
    return 0
  fi
  printf 'nothing retries the push automatically (the push-lag check pushes only for push_to_remote = true; '
  printf "this project's is %s): once %s accepts, run %s --project %s" "$setting" "$remote" \
    "$(printf '%q' "${KANBAN_ROOT}/scripts/cm/push-watchdog.sh")" "$(printf '%q' "$PROJECT_NAME")"
}

# cm_release_record_push_lag <remote>
# Returns 0 always: a push the remote refused never fails the release.
cm_release_record_push_lag() {
  local remote="$1"
  local -a lagging=()
  [[ "${_CM_PUSH_MAIN_OUTCOME:-}" == "FAILED" ]] && lagging+=("${MAIN_BRANCH} (push failed)")
  [[ "${_CM_PUSH_TAGS_OUTCOME:-}" == "FAILED" ]] && lagging+=("refs/tags/${RELEASE_TAG} (push failed)")
  [[ "${_CM_RC_ORIGIN_DELETE_OUTCOME:-}" == "FAILED" ]] && lagging+=("${RC_BRANCH} (still on ${remote}; deletion failed)")
  [[ ${#lagging[@]} -eq 0 ]] && return 0
  local watchdog
  watchdog="$(printf '%q' "${KANBAN_ROOT}/scripts/cm/push-watchdog.sh") --project $(printf '%q' "$PROJECT_NAME")"
  # CONVERT: a push the remote refused leaves push lag, retried as
  # cm_release_push_lag_retry says; the release is complete locally and
  # never stops on it.
  # CENSUS-ANCHOR: release-resolve-push-lag-01
  pgai_emit_error_contract "cm-release.trigger-6.push-lag" \
    "${ACTIVE_RC} shipped locally (tag ${RELEASE_TAG}), but ${remote} refused: $(IFS=';'; echo "${lagging[*]}"). No HALT was written: $(cm_release_push_lag_retry "$remote")." \
    "$watchdog" \
    "$PROJECT_NAME"
  if [[ -f "$RELEASE_STATE" ]] \
      && cm_release_record_missing "$RELEASE_STATE" "Push Lag Event" "Version: ${ACTIVE_RC}"; then
    {
      printf '\n## Push Lag Event\n'
      printf 'Timestamp: %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
      printf 'Version: %s\n' "$ACTIVE_RC"
      printf 'Remote: %s\n' "$remote"
      # The commit the release squashed: the watchdog deletes the RC branch only at it or an ancestor.
      [[ "${_CM_RC_ORIGIN_DELETE_OUTCOME:-}" == "FAILED" && -n "${_CM_RC_SQUASHED_COMMIT:-}" ]] \
        && printf 'RC Tip: %s\n' "$_CM_RC_SQUASHED_COMMIT"
      printf 'Not On Remote:\n'
      printf '  - %s\n' "${lagging[@]}"
      printf 'Retry: %s\n' "$watchdog"
    } >> "$RELEASE_STATE"
    echo "[cm-release] Push Lag Event appended to release-state.md."
  fi
  return 0
}

# cm_release_record_refused_push <remote>
# Called by Step 14 when it skipped the push because push_to_remote held a
# value that is neither true nor false (PP_PUSH_REFUSAL, PP_PUSH_REFUSED_VALUE
# and PP_PUSH_CFG_FILE, set by pp_push_policy). The refusal on stderr reaches
# only the run's log, so one operator inbox entry (write_entry --once: a
# re-run of the same close leaves one) names the value and the file and
# offers both accepted values without choosing; one line names the entry,
# or why none was written. Returns 0 always.
cm_release_record_refused_push() {
  local remote="$1" cfg="${PP_PUSH_CFG_FILE:-project.cfg}" entry question meanwhile how_to_answer
  local value="'${PP_PUSH_REFUSED_VALUE:-}'"
  [[ -n "${PP_PUSH_REFUSED_VALUE:-}" ]] || value="refused (${PP_PUSH_REFUSAL:-})"
  local set_true set_false sed_key="s/^[[:space:]]*push_to_remote[[:space:]]*=.*/push_to_remote ="
  set_true="sed -i '${sed_key} true/' $(printf '%q' "$cfg")"
  set_false="sed -i '${sed_key} false/' $(printf '%q' "$cfg")"
  question="push_to_remote in ${cfg} is ${value}, which is neither true nor false, so ${ACTIVE_RC} was tagged ${RELEASE_TAG} locally and neither ${MAIN_BRANCH} nor the tag was pushed to ${remote}. Should this project push its releases to ${remote}?"
  meanwhile="${ACTIVE_RC} shipped as a local release: it is tagged and closed in ${REPO_ROOT}, and nothing was pushed. Until the value changes, every release reads it as false and pushes nothing."
  how_to_answer="Write one of the two accepted values in ${cfg}: push_to_remote = true to push releases to ${remote} (${set_true}), or push_to_remote = false to keep them local (${set_false}). Once the value is true, the scheduled push-lag check pushes ${MAIN_BRANCH} and the tag ${RELEASE_TAG} to ${remote}. Then close this entry with $(printf '%q' "${KANBAN_ROOT:-}/scripts/inbox.sh")'s close command."
  if entry="$(operator_inbox_notice "${KANBAN_ROOT:-}" "${PROJECT_NAME:-}" "rc:${ACTIVE_RC}" \
      "$question" "$meanwhile" "$how_to_answer")"; then
    echo "[Step 14] Operator inbox ${entry} names the refused push_to_remote value and the two it accepts."
  else
    echo "[Step 14] WARNING: the operator inbox entry naming the refused push_to_remote value was not written: ${entry}" >&2
  fi
  return 0
}
