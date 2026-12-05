#!/usr/bin/env bash
# team/scripts/lib/cm/release_close.sh
#
# CM release close stage: every step cm/release.sh runs after Step 13 has
# cut the release tag -- the post-tag hook run, RC branch/worktree teardown
# (remote and local), the project-scoped release-state.md field update and
# its post-writes, bundled-item promotion, per-RC shipped-state JSON,
# best-effort auto-push of main and the release tag, metrics aggregation,
# RC temp cleanup, the ## Fixed In bug stamp, the post-release archive of
# the project's finished items, and the closing summary. Sourced by
# release_finalize.sh, whose cm_release_finalize calls cm_release_close
# right after the tag exists.
#
# Public entry points
# -------------------
#   cm_release_close <remote> <post_tag_hook_step_fn> [<skip_step>...]
#       Marks verification complete (_CM_VERIFICATION_COMPLETE=1, so no
#       later stop rolls main back from under the tag), sets each of the four
#       origin/branch outcomes the closing summary reads to not-run unless
#       already set, then runs the post-tag steps below in order. <remote> is
#       the remote pp_git_remote_name resolved; <post_tag_hook_step_fn> runs
#       the post-tag hook when called with no argument (release.sh's
#       _cm_run_post_tag_hook_step). Every further argument names a step to
#       skip; the rest still run in order. A name that is not a step below
#       refuses (cm-release.close-unknown-step, exit 1) before any step runs.
#       cm_release_finalize skips none; cm_release_resume_close
#       (release_resume.sh) skips the steps its close marker lists, having
#       restored what the marker saved. Must be called directly (never via
#       command substitution): cm_halt and the summary's final line call
#       `exit` directly.
#   cm_release_close_steps
#       Prints the step names below, one per line, in run order, running
#       nothing.
#
# Steps, in run order (name -- the step it runs)
# ----------------------------------------------
#   tag-narration            13a "tag created locally" line and who pushes it
#   post-tag-hook            the post-tag hook run (logged-warning-only)
#   finalization-narration   the "verification complete" narration and 9's
#                            "main staged locally" line
#   rc-branch-remote-delete  10 delete the RC branch on the remote
#                            (push_to_remote-gated; a refused delete is push
#                            lag, recorded as FAILED)
#   stale-worktree-removal   10.5 force-remove any worktree still pinned to
#                            RC_BRANCH (a removal failure HALTs)
#   rc-branch-local-delete   11 delete the local RC branch
#   release-state-write      12 update release-state.md fields, once Active RC
#                            reads this version or none (another version
#                            refuses, exit 1; release_resume.sh); a failed
#                            write HALTs with the write as its remedy
#   auto-resolve-event       12 post-write: the Auto-Resolve Event
#   operator-override-event  12 post-write: the Operator Override event
#   auto-ship-events         12 post-writes: the Auto-Ship Events, then the
#                            unverified-ship operator-inbox entry
#   campaign-spend           12 post-write: the campaign spend
#   halt-after-spend         12c HALT-AFTER sentinel spend
#   bundle-promotion         13c snapshot the running bugs, then promote
#                            bundled items to done (a failure warns)
#   shipped-state-json       13d read the integration test level the TESTER
#                            reported, then write the per-RC shipped-state
#                            JSON with it (release_integration_level.sh)
#   auto-push                14 best-effort auto-push of main and the tag
#                            (push_to_remote-gated), then the Push Lag Event
#                            when any push failed
#   metrics                  15 metrics aggregation, 15b history.csv append,
#                            15c reliability.json refresh
#   worktree-prune           16 RC temp cleanup (16a worktree prune only)
#   fixed-in-stamp           16b stamp ## Fixed In on the bugs this release
#                            closed, then name (read-only) each done bug
#                            still lacking it; see release_fixed_in.sh
#   archive                  16c archive this project's finished items
#                            (quality class: never blocks or delays the
#                            release); see release_archive.sh
#   summary                  the closing summary: what Step 7a's fidelity
#                            gate did (_CM_FIDELITY_GATE_OUTCOME), the
#                            integration level Step 13d recorded, Step 16b's
#                            outcome and the outcomes Steps 10, 11 and 14
#                            recorded (a push_to_remote=false release says it
#                            is local only), then `exit 0`
#
# Skipping steps: _cm_release_close_sequence calls each step's function in the
# order above through _cm_release_close_run, which skips a step named to
# cm_release_close. A caller that skips a step supplies what later steps read
# from it: fixed-in-stamp reads bundle-promotion's bug snapshot and bugs
# directory (_cm_release_bugs_dir; a snapshot already set is kept, not retaken),
# summary the outcomes of rc-branch-remote-delete, rc-branch-local-delete,
# auto-push and fixed-in-stamp. Steps read cm_release_close's locals
# (_close_remote, _close_push_note, _close_post_tag_hook_fn) through bash's
# dynamic scope. Every remote step and hint names <remote>.
#
# Close marker (release_close_marker.sh): the runner records each step it ran
# on release-state/<version>.closing when the step ends, bundle-promotion
# saves its bug snapshot there, and summary removes it before `exit 0`.
#
# Helpers, in sibling stages this file sources: Step 16b's in release_fixed_in.sh,
# 16c's in release_archive.sh, Step 14's cm_release_record_push_lag in release_resolve.sh,
# the marker's in release_close_marker.sh, Step 12's guard in release_resume.sh, the per-RC
# JSON write and integration level in release_integration_level.sh; Step 10.5's is here. A Step 12 post-write or Push Lag Event re-run after a kill appends nothing: each
# skips a record already there (release_record_once.sh, via release_resolve.sh).
#
# Dependencies (must already be sourced/defined by the caller before
# cm_release_close is called)
# ------------------------------------------------------------------
#   team/scripts/lib/cm/release_preflight.sh — cm_halt, and
#     cm_release_preflight must already have run so PROJECT_NAME,
#     REPO_ROOT, MAIN_BRANCH, RC_BRANCH, ACTIVE_RC, RELEASE_STATE,
#     _CM_PROJECT_ROOT, _CM_PUSH_TO_REMOTE, _CM_AUTORESOLVE_LOG are set.
#   RELEASE_TAG — the prefixed tag Step 13 cut (release_finalize.sh).
#   team/scripts/lib/pp_run_ops.sh / lib/project_paths.sh — pp_run_ops
#     (Steps 15c, 16b, 16c), pp_pythonpath (Step 13c), pp_project_root.
#   team/scripts/lib/error_contract.sh — pgai_emit_error_contract.
#   team/scripts/lib/cm/release_ship_posture.sh —
#     cm_release_append_auto_ship_events (Step 12 post-writes).
#   team/scripts/lib/cm/release_campaign_spend.sh —
#     cm_release_spend_campaign_file (Step 12 post-write).
#   team/scripts/lib/cm/release_halt_after_spend.sh —
#     cm_release_spend_halt_after_sentinel (Step 12c).
#   team/scripts/lib/cm/release_origin_summary.sh —
#     _cm_release_print_origin_summary_lines (the closing summary).
#   team/scripts/cm/release.sh itself — git_step and the post-tag hook-step
#     callback; both only need to exist by call time.
#
# The caller must also have `set -euo pipefail` enabled — this file relies
# on strict-mode error propagation exactly as the inline code it replaces
# did. Every step function ends in `return 0`, so a step whose last
# statement is an errexit-exempt test (`[[ ... ]] && ...`) does not hand a
# false status to its bare caller.

# Guard against double-sourcing.
if declare -F cm_release_close >/dev/null 2>&1; then
    return 0
fi

# Sibling stages with Step 16b's, 16c's, 14's, 13d's, 12's and the close marker's helpers,
# sourced so a caller of this file alone resolves them; each has its own guard.
# shellcheck source=release_fixed_in.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_fixed_in.sh"
# shellcheck source=release_archive.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_archive.sh"
# shellcheck source=release_resolve.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_resolve.sh"
# shellcheck source=release_close_marker.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_close_marker.sh"
# shellcheck source=release_resume.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_resume.sh"
# shellcheck source=release_integration_level.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_integration_level.sh"

# The scripts root, resolved once, now, while BASH_SOURCE[0] still names this
# file relative to the directory it was opened from. This stage sits two
# levels below it in both the dev tree (team/scripts/lib/cm/) and the
# installed layout (scripts/lib/cm/); Step 13c finds cm/promote_bundled_items.py
# there, so a later `cd` or a relatively named release.sh changes nothing.
_CM_RELEASE_CLOSE_SCRIPTS_ROOT="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"

# Helper: force-remove any linked worktree still checked out on the given
# branch, so a subsequent `git branch -D <branch>` does not fail with
# "cannot delete branch ... used by worktree at ...".
# Usage: _cm_remove_stale_worktrees_for_branch <repo_root> <branch_name>
#
# Per-task worktree teardown is not guaranteed to finish for every task, and
# a leftover worktree pinned to the RC branch would fail Step 11's
# `git branch -D` after the real release work succeeded. `git worktree prune`
# (Step 16a) only clears worktrees already deleted from disk; a live one
# needs `git worktree remove`.
#
# Idempotent: a silent no-op when no worktree is pinned to <branch_name> (the
# common case). Returns 0 on success, 1 when a pinning worktree could not be
# force-removed, so the caller can HALT before the branch deletion.
_cm_remove_stale_worktrees_for_branch() {
  local repo_root="$1"
  local branch_name="$2"
  local target_ref="refs/heads/${branch_name}"
  local wt_path=""
  local wt_branch=""
  local removed_count=0

  while IFS= read -r _line; do
    case "$_line" in
      "worktree "*)
        wt_path="${_line#worktree }"
        wt_branch=""
        ;;
      "branch "*)
        wt_branch="${_line#branch }"
        ;;
      "")
        # Blank line marks the end of one worktree's porcelain record.
        if [[ -n "$wt_path" && "$wt_branch" == "$target_ref" ]]; then
          if [[ "$wt_path" == "$repo_root" ]]; then
            # The main worktree itself (REPO_ROOT) is never removable via
            # `git worktree remove` and should already be on $MAIN_BRANCH by
            # this point in the script (Step 5 checked it out) — skip rather
            # than attempt a removal that would fail on the main worktree.
            echo "[cm-release] NOTE: main worktree ($wt_path) reports branch $branch_name — skipping (git worktree remove does not apply to the main worktree)." >&2
          else
            echo "[cm-release] Stale worktree detected: $wt_path is still checked out on $branch_name — force-removing before branch deletion so the release can finish."
            local _wt_rm_out _wt_rm_rc=0
            _wt_rm_out="$(git -C "$repo_root" worktree remove --force "$wt_path" 2>&1)" || _wt_rm_rc=$?
            if [[ -n "$_wt_rm_out" ]]; then
              echo "$_wt_rm_out" | sed 's/^/[worktree remove] /'
            fi
            if [[ $_wt_rm_rc -eq 0 ]]; then
              echo "[cm-release] Removed stale worktree: $wt_path"
              removed_count=$((removed_count + 1))
            else
              echo "ERROR: failed to force-remove stale worktree at $wt_path (still pinning $branch_name, rc=$_wt_rm_rc)." >&2
              return 1
            fi
          fi
        fi
        wt_path=""
        wt_branch=""
        ;;
    esac
  done < <(git -C "$repo_root" worktree list --porcelain; echo "")

  if [[ $removed_count -gt 0 ]]; then
    echo "[cm-release] Removed ${removed_count} stale worktree(s) pinned to $branch_name."
  fi
  return 0
}

# The post-tag steps, one function each, in run order.

# Step 13a: the tag is NOT pushed here (Step 14 or the operator pushes it).
_cm_release_close_tag_narration() {
  echo "[Step 13a] Tag $RELEASE_TAG created locally — ${_close_push_note}."
  return 0
}

# The post-tag hook run: the callback runs the hook cm_release_finalize
# resolved before the tag (logged-warning-only).
_cm_release_close_post_tag_hook() {
  "$_close_post_tag_hook_fn"
  return 0
}

_cm_release_close_finalization_narration() {
  # Every veto-capable gate has now run. The steps below are the only
  # destructive ones (RC branch deletion, release-state.md rewrite); see
  # cm_release_cleanup_on_exit's rollback guard for a failure before the tag.
  echo ""
  echo "[cm-release] verification complete — proceeding to finalization"
  echo ""

  # Step 9: main is NOT pushed here (Step 14 or the operator pushes it).
  echo "[Step 9] main is staged locally — ${_close_push_note}."
  return 0
}

# Step 10: git push <remote> --delete rc/<ACTIVE_RC>.
_cm_release_close_rc_branch_remote_delete() {
  # Gated by push_to_remote; idempotent when already absent; a refused delete is push lag (FAILED).
  # A non-CM PGAI_AGENT_ROLE asks no remote (narrated); the outcome stays not-run.
  echo "[Step 10] Deleting $RC_BRANCH on ${_close_remote}..."
  if [[ "$_CM_PUSH_TO_REMOTE" != "true" ]]; then
    echo "[push_to_remote=false] skipping ${_close_remote} push for ${PROJECT_NAME}: git push ${_close_remote} --delete $RC_BRANCH (Step 10)"
    _CM_RC_ORIGIN_DELETE_OUTCOME="skipped"
  elif pp_agent_role_may_contact_remote "[Step 10]" "git ls-remote --heads ${_close_remote} $RC_BRANCH and its delete"; then
    if ! git -C "$REPO_ROOT" ls-remote --exit-code --heads "$_close_remote" "$RC_BRANCH" >/dev/null 2>&1; then
      echo "[Step 10] step 10: already complete, continuing — $RC_BRANCH is already absent on ${_close_remote} (deleted in prior run or never pushed)."
      _CM_RC_ORIGIN_DELETE_OUTCOME="already-absent"
    else
      _CM_RC_ORIGIN_DELETE_OUTCOME="deleted"
      git -C "$REPO_ROOT" push "$_close_remote" --delete "$RC_BRANCH" || { _CM_RC_ORIGIN_DELETE_OUTCOME="FAILED"
        echo "[Step 10] WARNING: ${_close_remote} refused deleting $RC_BRANCH; the release continues (recorded as push lag after Step 14)." >&2; }
    fi
  fi
  return 0
}

# Step 10.5: defensively remove any worktree still pinned to $RC_BRANCH.
_cm_release_close_stale_worktree_removal() {
  # Runs before Step 11's branch deletion (via _cm_remove_stale_worktrees_for_branch,
  # defined above); idempotent no-op in the common case where nothing is pinned.
  echo "[Step 10.5] Checking for stale worktrees still pinned to $RC_BRANCH..."
  _cm_remove_stale_worktrees_for_branch "$REPO_ROOT" "$RC_BRANCH" || cm_halt \
    "cm-release.stale-worktree-blocks-branch-delete" \
    "A worktree is still checked out on ${RC_BRANCH} and could not be force-removed; Step 11 (git branch -D ${RC_BRANCH}) would fail with 'used by worktree at ...'. The worktree path is named in the [cm-release] log line above." \
    "Inspect the worktree path named above, remove it manually with 'git -C ${REPO_ROOT} worktree remove --force <path>' (or delete the directory on disk and run 'git -C ${REPO_ROOT} worktree prune'), then re-run scripts/cm/release.sh."
  return 0
}

# Step 11: git branch -D rc/<ACTIVE_RC>.
_cm_release_close_rc_branch_local_delete() {
  # Idempotent: an already-absent local RC branch (prior-run deletion) is treated as success.
  echo "[Step 11] Deleting local branch $RC_BRANCH..."
  if ! git -C "$REPO_ROOT" rev-parse --verify "refs/heads/$RC_BRANCH" >/dev/null 2>&1; then
    echo "[Step 11] step 11: already complete, continuing — local branch $RC_BRANCH is already absent (deleted in prior run)."
    _CM_RC_LOCAL_DELETE_OUTCOME="already-absent"
  else
    git_step "git branch -D $RC_BRANCH" git -C "$REPO_ROOT" branch -D "$RC_BRANCH"
    _CM_RC_LOCAL_DELETE_OUTCOME="deleted"
  fi
  return 0
}

# Step 12: update project-scoped release-state.md fields in place.
_cm_release_close_release_state_write() {
  # The shared field writer (write_rc_state.py release-state) changes only the
  # four schema fields and keeps every appended event block byte-for-byte,
  # writing atomically. Last Released is raised to ACTIVE_RC (never lowered, the rule ship.py
  # shares) so drain.py's rc:vX.Y.Z branch can read it with semver >=.
  # The tag is cut and the RC branch is gone, so a failed write cannot be
  # retried by re-running release.sh: it stops the project with a HALT
  # whose remedy is the exact write, never a silent set -e exit.
  cm_release_close_active_rc_guard "$(cm_release_close_marker_path)"
  echo "[Step 12] Updating project-scoped release-state.md..."
  # The remedy runs the install's own writer by its path, every value quoted
  # so it runs as printed on an install path that holds a space.
  _cm_release_state_cmd="python3 $(printf '%q' "${KANBAN_ROOT}/pgai_agent_kanban/cm/write_rc_state.py") release-state $(printf '%q' "$RELEASE_STATE") --active-rc none --rc-opened-at none --rc-opened-by-task none --raise-last-released $(printf '%q' "$ACTIVE_RC")"
  _cm_release_state_rc=0
  pp_run_ops pgai_agent_kanban.cm.write_rc_state release-state "$RELEASE_STATE" \
    --active-rc none --rc-opened-at none --rc-opened-by-task none \
    --raise-last-released "$ACTIVE_RC" || _cm_release_state_rc=$?
  if [[ $_cm_release_state_rc -ne 0 ]]; then
    # BLOCK-WORTHY: release-state.md still names the shipped RC as active, which wedges the lane.
    # CENSUS-ANCHOR: release-close-release-state-write-failure-01
    cm_halt "cm-release.release-state-write-failed" \
      "Step 12: ${ACTIVE_RC} is tagged (${RELEASE_TAG}) and its RC branch deleted, but writing release-state.md failed (rc=${_cm_release_state_rc}); it still names ${ACTIVE_RC} as the active RC. Steps 13c-16c (bundle promotion, shipped-state JSON, Fixed In stamp, archive) did not run." \
      "${_cm_release_state_cmd} && $(printf '%q' "${KANBAN_ROOT}/scripts/unhalt.sh") --project $(printf '%q' "${PROJECT_NAME}")"
  fi

  echo "  release-state.md updated: Active RC -> none"
  echo "  Path: $RELEASE_STATE"
  return 0
}

# Step 12 post-write: append the auto-resolve audit trail (if any).
_cm_release_close_auto_resolve_event() {
  # After Step 12's field update, when Step 6 auto-resolved UD/DU conflicts; once per version, by the log's first line.
  if [[ -n "${_CM_AUTORESOLVE_LOG:-}" ]] && cm_release_record_missing "$RELEASE_STATE" "Auto-Resolve Event" "${_CM_AUTORESOLVE_LOG%%$'\n'*}"; then
    _ar_timestamp="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    cat >> "$RELEASE_STATE" <<EOF

## Auto-Resolve Event
Timestamp: ${_ar_timestamp}
CM Task: scripts/cm/release.sh (automated)
Action: Auto-resolved modify/delete (UD/DU) conflicts by taking ${RC_BRANCH:-the RC branch}'s side.
Resolved Paths:
${_CM_AUTORESOLVE_LOG}
EOF
    echo "[cm-release] Auto-resolve audit trail appended to release-state.md."
  fi
  return 0
}

# Step 12 post-write: append the Operator Override event (--force only).
_cm_release_close_operator_override_event() {
  [[ -n "${_CM_OPERATOR_OVERRIDE_LOG:-}" ]] && cm_release_record_missing "$RELEASE_STATE" "Operator Override" \
    "Version: ${ACTIVE_RC}" && printf '%s\n' "$_CM_OPERATOR_OVERRIDE_LOG" >> "$RELEASE_STATE"
  return 0
}

# Step 12 post-writes: any Auto-Ship Event (ship_posture=always;
# release_ship_posture.sh), then an unverified ship's operator-inbox entry.
_cm_release_close_auto_ship_events() {
  cm_release_append_auto_ship_events
  return 0
}

# Step 12 post-write: spend the campaign file this release names.
_cm_release_close_campaign_spend() {
  cm_release_spend_campaign_file "$PROJECT_NAME" "$ACTIVE_RC" "$_CM_PROJECT_ROOT" "$RELEASE_STATE"
  return 0
}

# Step 12c: rationale in release_halt_after_spend.sh's header.
_cm_release_close_halt_after_spend() {
  cm_release_spend_halt_after_sentinel "$_CM_PROJECT_ROOT" "$KANBAN_ROOT"
  return 0
}

# Step 13c: promote bundled items from running -> done.
_cm_release_close_bundle_promotion() {
  # Success-path only (runs after tag creation). Locates the requirements
  # bundle file that produced this RC, promotes its own ## Status to done,
  # and — when a ## Bundled Items section exists — promotes each referenced
  # item too. This is the discovery pipeline's idempotency complement: once
  # the bundle file is 'done', discovery_step_requirements skips it forever.
  # A requirement RC's ride-along bugs are listed in that requirement's own
  # ## Bundled Items, so they are promoted (or carried) exactly as bundle
  # items; an item at needs-operator is never promoted or carried.
  echo "[Step 13c] Promoting bundled items and bundle file from 'running' to 'done'..."

  # Locate the project root for the active project (where requirements/ lives).
  _cm_project_name="$PROJECT_NAME"
  _cm_project_root="$(KANBAN_ROOT="$KANBAN_ROOT" pp_project_root "$_cm_project_name" 2>/dev/null)" || _cm_project_root=""
  _cm_requirements_dir="${_cm_project_root}/requirements"
  # Bugs at 'running' now are this RC's; Step 16b stamps those 13c closes.
  # A resumed close keeps the snapshot its marker saved, taken before promotion.
  if [[ -z "${_CM_RUNNING_BUGS_OK+set}" ]]; then
    _cm_release_bugs_dir="${_cm_project_root:-${_CM_PROJECT_ROOT}}/bugs"
    _cm_release_snapshot_running_bugs "$_cm_release_bugs_dir"
    cm_release_close_marker_save_bug_snapshot "$_cm_release_bugs_dir"
  fi

  _cm_bundle_file=""
  if [[ -n "$_cm_project_root" && -d "$_cm_requirements_dir" ]]; then
    # Matches auto-generated bundle files and operator-authored requirements
    # files alike ("${ACTIVE_RC}-*.md"); the first in code-point order, as every Python lookup picks.
    while IFS= read -r -d '' _f; do
      _cm_bundle_file="$_f"
      break
    done < <(find "$_cm_requirements_dir" -maxdepth 1 -type f \
              -name "${ACTIVE_RC}-*.md" -print0 2>/dev/null | LC_ALL=C sort -z)
  fi

  if [[ -z "$_cm_bundle_file" ]]; then
    echo "  WARNING: no requirements file found for $ACTIVE_RC in $_cm_requirements_dir" >&2
    echo "  The source requirements file's ## Status will remain at 'running'." >&2
    echo "  Run scripts/migrate/bug-status-done.sh to recover, or promote ## Status manually." >&2
  else
    echo "  Requirements file: $_cm_bundle_file"
    # Promotes the file's own ## Status (always) and, only when a
    # ## Bundled Items section exists, each referenced item's ## Status too.
    # Lives in promote_bundled_items.py so the regression suite can import it.
    # The scripts root was captured from this file's OWN location (never
    # whatever sourced it) when the file was sourced; see the top of the file.
    _cm_promote_script="${_CM_RELEASE_CLOSE_SCRIPTS_ROOT}/cm/promote_bundled_items.py"
    # Both failure branches below are warnings (exit 0), deliberately: the tag
    # is cut, the RC branch torn down and release-state.md rewritten, all
    # irreversible, and Steps 13d-16c still need to run. Step 13c only updates
    # bookkeeping metadata; a missing script or a failed run is surfaced here
    # with the command that re-runs it, never by aborting the shipped release.
    if [[ ! -f "$_cm_promote_script" ]]; then
      echo "  ERROR: promote_bundled_items.py not found at $_cm_promote_script" >&2
      echo "  Step 13c cannot promote bundled items. Check your installation." >&2
      echo "  WARNING: bundled item ## Status fields NOT promoted. Run promote_bundled_items.py manually." >&2
    else
      # tasks_dir/bugs_dir let the derivation path promote shipped bugs not
      # enumerated in ## Bundled Items; absent dirs disable that path (WARN only).
      # pp_pythonpath puts this tree's package root on PYTHONPATH (task_status import).
      _cm_tasks_dir="${_cm_project_root}/tasks"
      _cm_bugs_dir="${_cm_project_root}/bugs"
      _cm_promote_rc=0
      PYTHONPATH="$(pp_pythonpath)" python3 "$_cm_promote_script" \
        "$_cm_bundle_file" "$ACTIVE_RC" "$_cm_tasks_dir" "$_cm_bugs_dir" || _cm_promote_rc=$?
      if [[ $_cm_promote_rc -ne 0 ]]; then
        echo "  WARNING: promote_bundled_items.py exited ${_cm_promote_rc}; bundled item ## Status fields may NOT be promoted. The release continues. Re-run: PYTHONPATH=$(pp_pythonpath) python3 ${_cm_promote_script} ${_cm_bundle_file} ${ACTIVE_RC} ${_cm_tasks_dir} ${_cm_bugs_dir}" >&2
      fi
    fi
  fi
  return 0
}

# Step 13d: record shipped state in per-RC release-state JSON.
_cm_release_close_shipped_state_json() {
  # Fires unconditionally once the local tag exists (the canonical shipped
  # signal), so closed_at is populated regardless of push_to_remote mode.
  # write_ship() is idempotent, so Step 14's second write (after a successful
  # origin push) is harmless. Non-blocking: failures are logged and continue.
  # The integration level is recorded only; nothing that decides the release reads it.
  echo "[Step 13d] Recording shipped state in per-RC release-state JSON (closed_at + outcome=shipped)..."
  cm_release_integration_level_read
  cm_release_record_shipped_state_json
  return 0
}

# Step 14: best-effort auto-push of main and the release tag to the remote.
_cm_release_close_auto_push() {
  # All critical release work is already complete above this line. The tag
  # push names the release tag's own ref (refs/tags/$RELEASE_TAG), never
  # every local tag: in a repository shared with another lane, that lane's
  # unpublished tags stay local. Both pushes are best-effort (the release
  # exits 0 whatever they do) and gated by push_to_remote. The block runs as a
  # brace group with errexit suspended (not a subshell) so the two push
  # outcomes it records are still set when the closing summary reads them.
  echo "[Step 14] Attempting best-effort auto-push of main and tags to ${_close_remote}..."
  if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]]; then
  _cm_errexit_was_on=0
  [[ $- == *e* ]] && _cm_errexit_was_on=1
  {
    set +e
    # Capture output so the push-result marker can detect UP-TO-DATE.
    _push_main_out=$(git -C "$REPO_ROOT" push "$_close_remote" "$MAIN_BRANCH" 2>&1); _push_main_rc=$?
    printf '%s\n' "$_push_main_out" | sed 's/^/[cm-release auto-push] /'
    if [[ $_push_main_rc -ne 0 ]]; then
      echo "[cm-release auto-push] Push to ${_close_remote} $MAIN_BRANCH failed (rc=$_push_main_rc). Retrying in 3 seconds..."
      sleep 3
      _push_main_out=$(git -C "$REPO_ROOT" push "$_close_remote" "$MAIN_BRANCH" 2>&1); _push_main_rc=$?
      printf '%s\n' "$_push_main_out" | sed 's/^/[cm-release auto-push retry] /'
    fi
    # Emit single grep-able push-result marker for Step 14 main push.
    if [[ $_push_main_rc -ne 0 ]]; then
      _push_main_outcome=FAILED
    elif grep -q "Everything up-to-date" <<< "$_push_main_out"; then
      _push_main_outcome=UP-TO-DATE
    else
      _push_main_outcome=PUSHED
    fi
    echo "[cm-release push-result] target=$MAIN_BRANCH rc=${ACTIVE_RC} outcome=${_push_main_outcome} outcome_code=${_push_main_rc}"
    _CM_PUSH_MAIN_OUTCOME="$_push_main_outcome"

    # Push the release tag by its explicit ref — same output-capture pattern
    # and one-time retry.
    _push_tags_out=$(git -C "$REPO_ROOT" push "$_close_remote" "refs/tags/${RELEASE_TAG}" 2>&1); _push_tags_rc=$?
    printf '%s\n' "$_push_tags_out" | sed 's/^/[cm-release auto-push] /'
    if [[ $_push_tags_rc -ne 0 ]]; then
      echo "[cm-release auto-push] Push of tag ${RELEASE_TAG} failed (rc=$_push_tags_rc). Retrying in 3 seconds..."
      sleep 3
      _push_tags_out=$(git -C "$REPO_ROOT" push "$_close_remote" "refs/tags/${RELEASE_TAG}" 2>&1); _push_tags_rc=$?
      printf '%s\n' "$_push_tags_out" | sed 's/^/[cm-release auto-push retry] /'
    fi
    # Emit single grep-able push-result marker for Step 14 tags push.
    if [[ $_push_tags_rc -ne 0 ]]; then
      _push_tags_outcome=FAILED
    elif grep -q "Everything up-to-date" <<< "$_push_tags_out"; then
      _push_tags_outcome=UP-TO-DATE
    else
      _push_tags_outcome=PUSHED
    fi
    echo "[cm-release push-result] target=tags rc=${ACTIVE_RC} outcome=${_push_tags_outcome} outcome_code=${_push_tags_rc}"
    _CM_PUSH_TAGS_OUTCOME="$_push_tags_outcome"

    if [[ $_push_main_rc -ne 0 || $_push_tags_rc -ne 0 ]]; then
      echo "[cm-release auto-push] WARNING: one or more push attempts failed after retry (main rc=$_push_main_rc, tags rc=$_push_tags_rc)."
      echo "[cm-release auto-push] The release is complete locally; $(cm_release_push_lag_retry "$_close_remote")."
    else
      echo "[cm-release auto-push] main and tags pushed successfully."

      # Write/update per-RC release-state JSON with the shipped outcome —
      # only after the release tag push succeeds. Non-blocking on failure.
      cm_release_record_shipped_state_json
    fi
  }
  if [[ $_cm_errexit_was_on -eq 1 ]]; then set -e; fi
  cm_release_record_push_lag "$_close_remote"
  else
    echo "[push_to_remote=false] skipping ${_close_remote} push for ${PROJECT_NAME}: auto-push of $MAIN_BRANCH and tags (Step 14)"
    _CM_PUSH_MAIN_OUTCOME="skipped"
    _CM_PUSH_TAGS_OUTCOME="skipped"
  fi
  return 0
}

# Step 15: metrics aggregation, CSV append, reliability refresh.
_cm_release_close_metrics() {
  # 15a writes the per-RC JSON rollup (metrics/rc/<ACTIVE_RC>.json); 15b
  # appends one row to the cumulative metrics/history.csv; 15c refreshes metrics/reliability.json. All are
  # NON-BLOCKING (failures log a [metrics] WARNING and the script still
  # exits 0). Idempotent: aggregate_rc() recomputes deterministically;
  # append_rc_row() dedupes under an exclusive flock. --project/--rc are
  # always passed explicitly — neither script infers the project from cwd.
  echo "[Step 15] Running metrics aggregation for $ACTIVE_RC (non-blocking)..."

  _metrics_agg_script="$KANBAN_ROOT/scripts/lib/metrics_aggregator.py"
  _metrics_csv_script="$KANBAN_ROOT/scripts/lib/metrics_csv_writer.py"
  _metrics_rc_json=""  # set if 15a succeeds; used by 15b

  # 15a: per-RC JSON rollup
  if [[ -f "$_metrics_agg_script" ]]; then
    _metrics_agg_rc=0
    (
      set +e
      python3 "$_metrics_agg_script" \
        --project "$PROJECT_NAME" \
        --rc      "$ACTIVE_RC" \
        --kanban-root "$KANBAN_ROOT" \
        2>&1 | sed 's/^/[metrics] /'
      exit "${PIPESTATUS[0]}"
    ) || _metrics_agg_rc=$?
    if [[ $_metrics_agg_rc -ne 0 ]]; then
      echo "[metrics] WARNING: metrics_aggregator.py exited with code $_metrics_agg_rc — per-RC JSON rollup may be incomplete; release continues." >&2
    else
      # Derive the rollup path from the known output convention so 15b can read it.
      _cm_proj_dir="$(KANBAN_ROOT="$KANBAN_ROOT" pp_project_root "$PROJECT_NAME" 2>/dev/null)" || _cm_proj_dir=""
      if [[ -n "$_cm_proj_dir" ]]; then
        _metrics_rc_json="${_cm_proj_dir}/metrics/rc/${ACTIVE_RC}.json"
        if [[ ! -f "$_metrics_rc_json" ]]; then
          echo "[metrics] WARNING: expected rollup file not found after aggregation: $_metrics_rc_json" >&2
          _metrics_rc_json=""
        fi
      fi
    fi
  else
    echo "[Step 15a] WARNING: metrics_aggregator.py not found at $_metrics_agg_script — skipping per-RC JSON rollup." >&2
  fi

  # 15b: append row to cumulative history.csv
  if [[ -n "$_metrics_rc_json" && -f "$_metrics_csv_script" ]]; then
    _cm_proj_dir_csv="$(KANBAN_ROOT="$KANBAN_ROOT" pp_project_root "$PROJECT_NAME" 2>/dev/null)" || _cm_proj_dir_csv=""
    if [[ -n "$_cm_proj_dir_csv" ]]; then
      _history_csv="${_cm_proj_dir_csv}/metrics/history.csv"
      _metrics_csv_rc=0
      (
        set +e
        python3 "$_metrics_csv_script" \
          --csv-path    "$_history_csv" \
          --rollup-json "$_metrics_rc_json" \
          2>&1 | sed 's/^/[metrics] /'
        exit "${PIPESTATUS[0]}"
      ) || _metrics_csv_rc=$?
      if [[ $_metrics_csv_rc -ne 0 ]]; then
        echo "[metrics] WARNING: metrics_csv_writer.py exited with code $_metrics_csv_rc — history.csv row may not have been appended; release continues." >&2
      fi
    else
      echo "[Step 15b] WARNING: could not resolve project directory for '$PROJECT_NAME' — skipping history.csv append." >&2
    fi
  elif [[ -z "$_metrics_rc_json" ]]; then
    echo "[Step 15b] WARNING: per-RC JSON rollup was not written — skipping history.csv append." >&2
  else
    echo "[Step 15b] WARNING: metrics_csv_writer.py not found at $_metrics_csv_script — skipping history.csv append." >&2
  fi
  pp_run_ops pgai_agent_kanban.metrics.reliability refresh --project "$PROJECT_NAME" --kanban-root "$KANBAN_ROOT" 2>&1 | sed 's/^/[reliability] /' || echo "[Step 15c] WARNING: metrics/reliability.json was not refreshed; release continues. Re-run: KANBAN_ROOT=$(printf '%q' "$KANBAN_ROOT") $(printf '%q' "${KANBAN_ROOT}/scripts/lib/pp_run_ops.sh") pgai_agent_kanban.metrics.reliability refresh --project $(printf '%q' "$PROJECT_NAME") --kanban-root $(printf '%q' "$KANBAN_ROOT")" >&2  # 15c: reliability streaks; CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- best-effort, never stops the release
  return 0
}

# Step 16: success-gated RC temp cleanup (non-blocking).
_cm_release_close_worktree_prune() {
  # Runs only on the explicit success path (must never live in the EXIT
  # trap). 16a is a repo-scoped 'git worktree prune' only — the old
  # filesystem straggler-sweep was removed because a shared temp worktrees/
  # namespace let it delete another project's in-flight worktree; stale
  # on-disk dirs from abnormally-terminated tasks are now an operator
  # cleanup via pgai_temp_cleanup, scoped to this project's subtree only.
  echo "[Step 16] Success-gated RC temp cleanup (non-blocking)..."
  (
    set +e
    # 16a: prune stale worktree refs from the git registry (repo-scoped; safe).
    echo "[Step 16a] Running git worktree prune on $REPO_ROOT..."
    git -C "$REPO_ROOT" worktree prune 2>&1 | sed 's/^/[worktree prune] /' || \
      echo "[Step 16a] WARNING: git worktree prune exited non-zero — continuing." >&2
    echo "[Step 16a] git worktree prune complete (no FS sweep — safe by construction)."
  ) || true
  return 0
}

# Step 16b: stamp ## Fixed In: <ACTIVE_RC> on the bugs this release closed.
_cm_release_close_fixed_in_stamp() {
  # Only bugs that were 'running' before Step 13c and are 'done' now; an
  # already-set ## Fixed In is never overwritten. Then names (read-only)
  # every done bug still lacking ## Fixed In. Non-blocking.
  echo "[Step 16b] Stamping ## Fixed In: ${ACTIVE_RC} on bugs closed in this release..."
  _cm_release_stamp_fixed_in "$_cm_release_bugs_dir" "$ACTIVE_RC"
  return 0
}

# Step 16c: archive this project's finished items (quality class).
_cm_release_close_archive() {
  # Last, after the RC is closed (Steps 11-12). Never fails or delays the
  # release; a skipped or failed run is narrated and retried after the next
  # release. See release_archive.sh.
  echo "[Step 16c] Archiving finished items for ${PROJECT_NAME} (quality class; never blocks the release)..."
  _cm_release_archive_finished_items
  return 0
}

# The closing summary, then `exit 0`.
_cm_release_close_summary() {
  echo ""
  echo "Local release preparation complete."
  echo "  Version:     $ACTIVE_RC"
  echo "  State file:  $RELEASE_STATE"
  echo ""
  echo "Summary of what was done:"
  echo "  - $RC_BRANCH squashed to $MAIN_BRANCH (single-lane squash commit)"
  case "${_CM_FIDELITY_GATE_OUTCOME:-}" in
    passed) echo "  - Post-squash fidelity gate passed: $RC_BRANCH and $MAIN_BRANCH trees are identical" ;;
    skipped-resume) echo "  - Post-squash fidelity gate skipped (resume): a prior run of ${ACTIVE_RC} already committed its release artifacts on $MAIN_BRANCH" ;;
    *) echo "  - Post-squash fidelity gate: no outcome recorded (Step 7a did not run in this process)" ;;
  esac
  cm_release_integration_verification_line
  _cm_release_print_origin_summary_lines tag-and-branch "$_close_remote"
  echo "  - release-state.md updated: Active RC -> none"
  echo "  - release-notes/${ACTIVE_RC}.md generated and committed on $MAIN_BRANCH"
  echo "  - bundled items promoted from 'running' to 'done' (Step 13c)"
  echo "  - ${_CM_FIXED_IN_OUTCOME}"
  echo "  - metrics aggregation + history.csv append attempted (Step 15, non-blocking)"
  _cm_release_print_origin_summary_lines auto-push "$_close_remote"
  echo "  - RC temp cleanup attempted (Step 16, non-blocking — git worktree prune; no FS sweep by design)"
  echo ""
  echo "## Next Recommended Step"
  if [[ "$_CM_PUSH_TO_REMOTE" != "true" ]]; then
    echo "This release is local only (push_to_remote=false): no push or branch deletion was run against ${_close_remote}."
  elif [[ "$_CM_PUSH_MAIN_OUTCOME" != "FAILED" && "$_CM_PUSH_TAGS_OUTCOME" != "FAILED" ]]; then
    echo "The auto-push succeeded; the release is complete on ${_close_remote}."
  else
    echo "The auto-push failed (push lag, recorded in release-state.md): $(cm_release_push_lag_retry "$_close_remote"). To push now:"
    echo "    $(printf '%q' "${KANBAN_ROOT}/scripts/cm/push-watchdog.sh") --project $(printf '%q' "$PROJECT_NAME")"
  fi
  echo "The release is complete locally."
  cm_release_close_marker_remove
  exit 0
}

# _cm_release_close_run <step_name> <step_fn>
# Runs <step_fn> unless <step_name> is in cm_release_close's skip list, then
# marks it finished on the close marker. While cm_release_close_steps lists
# the sequence, prints <step_name> and runs nothing.
_cm_release_close_run() {
  local _close_step_name="$1" _close_step_fn="$2"
  if [[ "${_CM_RELEASE_CLOSE_LISTING:-0}" == "1" ]]; then
    printf '%s\n' "$_close_step_name"
    return 0
  fi
  case " ${_CM_RELEASE_CLOSE_SKIP:-} " in
    *" ${_close_step_name} "*) return 0 ;;
  esac
  "$_close_step_fn"
  cm_release_close_marker_step_done "$_close_step_name"
  return 0
}

# The post-tag steps in run order: the one place that order is written.
_cm_release_close_sequence() {
  # --- Step 13a: tag is NOT pushed here (Step 14 or the operator pushes it) ---
  _cm_release_close_run tag-narration _cm_release_close_tag_narration
  # --- Post-tag hook run (logged-warning-only) ---
  _cm_release_close_run post-tag-hook _cm_release_close_post_tag_hook
  # --- Verification complete narration; Step 9: main staged locally ---
  _cm_release_close_run finalization-narration _cm_release_close_finalization_narration
  # --- Step 10: git push <remote> --delete rc/<ACTIVE_RC> ---
  _cm_release_close_run rc-branch-remote-delete _cm_release_close_rc_branch_remote_delete
  # --- Step 10.5: defensively remove any worktree still pinned to $RC_BRANCH ---
  _cm_release_close_run stale-worktree-removal _cm_release_close_stale_worktree_removal
  # --- Step 11: git branch -D rc/<ACTIVE_RC> ---
  _cm_release_close_run rc-branch-local-delete _cm_release_close_rc_branch_local_delete
  # --- Step 12: Update project-scoped release-state.md fields in place ---
  _cm_release_close_run release-state-write _cm_release_close_release_state_write
  # --- Step 12 post-writes: Auto-Resolve, Operator Override, Auto-Ship, campaign spend ---
  _cm_release_close_run auto-resolve-event _cm_release_close_auto_resolve_event
  _cm_release_close_run operator-override-event _cm_release_close_operator_override_event
  _cm_release_close_run auto-ship-events _cm_release_close_auto_ship_events
  _cm_release_close_run campaign-spend _cm_release_close_campaign_spend
  # --- Step 12c: HALT-AFTER sentinel spend ---
  _cm_release_close_run halt-after-spend _cm_release_close_halt_after_spend
  # --- Step 13c: Promote bundled items from running -> done ---
  _cm_release_close_run bundle-promotion _cm_release_close_bundle_promotion
  # --- Step 13d: Record shipped state in per-RC release-state JSON ---
  _cm_release_close_run shipped-state-json _cm_release_close_shipped_state_json
  # --- Step 14: Best-effort auto-push of main and the release tag to the remote ---
  _cm_release_close_run auto-push _cm_release_close_auto_push
  # --- Step 15: Metrics aggregation, CSV append, reliability refresh ---
  _cm_release_close_run metrics _cm_release_close_metrics
  # --- Step 16: Success-gated RC temp cleanup (non-blocking) ---
  _cm_release_close_run worktree-prune _cm_release_close_worktree_prune
  # --- Step 16b: Stamp ## Fixed In: <ACTIVE_RC> on the bugs this release closed ---
  _cm_release_close_run fixed-in-stamp _cm_release_close_fixed_in_stamp
  # --- Step 16c: Archive this project's finished items (quality class) ---
  _cm_release_close_run archive _cm_release_close_archive
  # --- Closing summary, then exit 0 ---
  _cm_release_close_run summary _cm_release_close_summary
}

# cm_release_close_steps — entry point (see header doc above).
cm_release_close_steps() {
  local _CM_RELEASE_CLOSE_LISTING=1
  _cm_release_close_sequence
}

# cm_release_close <remote> <post_tag_hook_step_fn> [<skip_step>...]
# entry point (see header doc above).
cm_release_close() {
  local _close_remote="$1"
  local _close_post_tag_hook_fn="$2"
  shift 2

  # The tag exists from here on. Mark verification complete now, so a later
  # stop never rolls main back from under the tag (cm_release_cleanup_on_exit)
  # and its HALT footer and inbox entry name the tag.
  _CM_VERIFICATION_COMPLETE=1

  # Refuse a skip name that is not a step before any step runs: a misspelt
  # name would otherwise run, a second time, the step it meant to skip.
  local -a _close_known
  mapfile -t _close_known < <(cm_release_close_steps)
  local _close_skip
  for _close_skip in "$@"; do
    if [[ " ${_close_known[*]} " != *" ${_close_skip} "* ]]; then
      # BLOCK-WORTHY: an unknown skip name is a caller fault; running on could repeat a step's effect.
      pgai_emit_error_contract "cm-release.close-unknown-step" \
        "cm_release_close was asked to skip '${_close_skip}', which is not a post-tag step (known: ${_close_known[*]}); the tag ${RELEASE_TAG} exists and no post-tag step ran." \
        "grep -o '_cm_release_close_run [a-z-]*' $(printf '%q' "${_CM_RELEASE_CLOSE_SCRIPTS_ROOT}/lib/cm/release_close.sh")"
      # CENSUS-ANCHOR: release-close-unknown-step-01
      exit 1
    fi
  done
  local _CM_RELEASE_CLOSE_SKIP="$*"

  # Steps 13a and 9 say who pushes the tag and main, by the flag that gates Step 14; a
  # local-only lane names the manual push (finalize-release.sh contacts no remote there).
  local _close_push_note="NOT pushing to ${_close_remote} (push_to_remote = false): the tag and ${MAIN_BRANCH} stay local until pushed by hand with 'git push ${_close_remote} ${MAIN_BRANCH} ${RELEASE_TAG}'"
  [[ "$_CM_PUSH_TO_REMOTE" == "true" ]] && _close_push_note="this run pushes it to ${_close_remote} in Step 14"

  # Origin/branch outcomes, recorded by the step that performs each action
  # and read by the closing summary so it reports what actually ran:
  #   _CM_RC_ORIGIN_DELETE_OUTCOME  Step 10: deleted | already-absent | FAILED | skipped
  #   _CM_RC_LOCAL_DELETE_OUTCOME   Step 11: deleted | already-absent
  #   _CM_PUSH_MAIN_OUTCOME         Step 14: PUSHED | UP-TO-DATE | FAILED | skipped
  #   _CM_PUSH_TAGS_OUTCOME         Step 14: PUSHED | UP-TO-DATE | FAILED | skipped
  # "not-run" is the value until the owning step records its outcome; a
  # resumed close keeps the values its close marker saved.
  : "${_CM_RC_ORIGIN_DELETE_OUTCOME:=not-run}" "${_CM_RC_LOCAL_DELETE_OUTCOME:=not-run}"
  : "${_CM_PUSH_MAIN_OUTCOME:=not-run}" "${_CM_PUSH_TAGS_OUTCOME:=not-run}"

  _cm_release_close_sequence
}
