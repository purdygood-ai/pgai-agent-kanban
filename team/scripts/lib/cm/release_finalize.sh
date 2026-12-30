#!/usr/bin/env bash
# team/scripts/lib/cm/release_finalize.sh
#
# CM release finalize stage: the token-usage aggregator, the pre-tag hook,
# the post-tag hook's resolution and git tag creation, then the post-tag
# steps of release_close.sh. Sourced by team/scripts/cm/release.sh;
# extracted from that script's former inline Steps 12b through 16c (plus the
# closing summary block) so release.sh's own body stays a thin driver over
# sourced lib stages. Behavior-preserving: no stdout/stderr line, exit code,
# HALT-file write, release-state.md content, or metrics CSV row changes as a
# result of this file existing — it is one stage of a driver split for
# focused, testable units.
#
# Public entry point
# -------------------
#   cm_release_finalize <pre_tag_hook_step_fn> <post_tag_hook_step_fn>
#       Runs, in this order: 12b token aggregator; the pre-tag hook (via
#       callback #1); the post-tag hook's resolution (callback #2 called
#       with "resolve", so a required post-tag hook that cannot resolve
#       HALTs before any tag exists); 13 tag creation (remote tag check
#       push_to_remote-gated -- a tag already on the remote is an inbox
#       entry and exit 6, no HALT; pre-tag VERSION gate, then the close
#       marker, just before the cut). Then, as soon as the tag exists,
#       cm_release_close (release_close.sh) with no step skipped: it marks
#       verification
#       complete (_CM_VERIFICATION_COMPLETE=1, so no later stop rolls main
#       back from under the tag) and runs every post-tag step -- 13a's push
#       narration line, the post-tag hook run (callback #2 with no argument,
#       logged-warning-only), the "verification complete" narration, 9, 10,
#       10.5, 11, 12 and its post-writes, 12c, 13c, 13d, 14, 15, 16, 16b,
#       16c and the closing summary, which ends with `exit 0`; that file's
#       header names each step. Every remote step and hint names
#       pp_git_remote_name's answer, refused first when invalid. Must be
#       called directly (never via command substitution) — the pre-tag
#       VERSION gate, cm_halt, and the final line all call `exit` directly.
#
# The close marker
# ----------------
# Once every pre-tag stop has passed, Step 13 writes
# <project root>/release-state/<version>.closing (cm_release_close_marker_write,
# release_close_marker.sh) immediately before `git tag`, or where it finds
# the tag already at main's head; a failed `git tag` removes it, so a release
# that stops before its tag leaves none. release_close.sh records each
# post-tag step on it as the step ends and removes it after the closing
# summary. release_close_marker.sh's header names its path, contents and
# lifetime in full.
#
# Why two callbacks (pre_tag_hook_step_fn, post_tag_hook_step_fn)
# ------------------------------------------------------------------
# The pre-tag and post-tag hook blocks fall inside this stage's step range,
# but each is one of the three `cm_resolve_and_enforce_hook` call sites
# team/tests/unit/test_ship_rc_hooks.py counts directly in release.sh's own
# file text (exactly three, non-comment: pre-squash, pre-tag, post-tag).
# Moving either call site's text here would drop that count below three and
# fail the pre-existing structural test — the same reasoning that keeps the
# pre-squash hook step inline in release.sh (see release_ship_policy.sh's
# "Why a callback" for the precedent). Both hook steps stay defined in
# release.sh as small named functions (`_cm_run_pre_tag_hook_step`,
# `_cm_run_post_tag_hook_step`) and are threaded through here by name so
# cm_release_finalize invokes each at exactly the right point, preserving
# the original step order and stdout without duplicating either hook body.
# The post-tag callback is called twice: with "resolve" before the tag is
# cut (resolution and required-flag enforcement), then, through
# cm_release_close, with no argument after it (running what was resolved).
# A callback may ignore the argument.
#
# The post-tag steps and their helpers (Step 10.5's
# _cm_remove_stale_worktrees_for_branch, and through release_close.sh's own
# sourcing Step 16b's release_fixed_in.sh and Step 16c's release_archive.sh)
# are in release_close.sh, which this file sources itself.
# The hook runner the hook-step callbacks call (_run_release_hook, and the
# runner check cm_release_hook_runner_check) is in release_hook_runner.sh,
# which this file also sources itself.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's entry point is called)
# -----------------------------------------------------------------------
#   team/scripts/lib/cm/release_preflight.sh — cm_halt (and, through it,
#     release_stop_inbox.sh's two inbox helpers), and
#     cm_release_preflight must already have run so PROJECT_NAME,
#     REPO_ROOT, MAIN_BRANCH, RC_BRANCH, ACTIVE_RC, RELEASE_STATE,
#     PROJECT_HOOKS_DIR, _CM_PROJECT_ROOT, _CM_PUSH_TO_REMOTE,
#     _CM_AUTORESOLVE_LOG are set.
#   team/scripts/lib/cm/release_notes.sh — _CLEAN_RELEASE_VERSION (read by
#     the pre-tag VERSION gate below) must already be set.
#   team/scripts/lib/cm_release_hooks.sh — cm_resolve_and_enforce_hook
#     (called by the caller-supplied hook-step callbacks, not directly here).
#   team/scripts/lib/pp_run_ops.sh / lib/project_paths.sh — pp_pythonpath
#     (the hook runner), pp_prefix_tag, pp_strip_prefix_from_tag,
#     pp_git_remote_name.
#   team/scripts/lib/error_contract.sh — pgai_emit_error_contract (the
#     hook runner's refusals in release_hook_runner.sh).
#   Everything release_close.sh's own Dependencies list names, for the
#     post-tag steps.
#   team/scripts/cm/release.sh itself — git_step and the two hook-step
#     callback functions named above; all three only need to exist by call
#     time, since bash resolves function names at call time, not source time.
#
# The caller must also have `set -euo pipefail` enabled — this file relies
# on strict-mode error propagation exactly as the inline code it replaces did.

# Guard against double-sourcing.
if declare -F cm_release_finalize >/dev/null 2>&1; then
    return 0
fi

# The post-tag steps (release_close.sh) and the hook runner the hook-step
# callbacks call (release_hook_runner.sh) live in sibling stages, sourced here
# so a caller that sources only this file still resolves them; release_close.sh
# sources Step 16b's and Step 16c's helpers itself. Step 13's tag-on-remote
# resolution (trigger 7) is in release_resolve.sh. Each carries its own guard.
# shellcheck source=release_close.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_close.sh"
# shellcheck source=release_resolve.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_resolve.sh"
# shellcheck source=release_hook_runner.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_hook_runner.sh"

# -----------------------------------------------------------------------
# cm_release_finalize <pre_tag_hook_step_fn> <post_tag_hook_step_fn>
# entry point (see header doc above).
# -----------------------------------------------------------------------
cm_release_finalize() {
  local pre_tag_hook_step_fn="$1"
  local post_tag_hook_step_fn="$2"

  # BLOCK-WORTHY (docs/blocking-site-census.md): an invalid git_remote_name would misdirect every remote step.
  # CENSUS-ANCHOR: release-finalize-git-remote-name-01
  local _fin_remote; _fin_remote="$(pp_git_remote_name "$PROJECT_NAME")" || exit 1

  # --- Step 12b: Run token usage aggregator (per-RC roll-up) ---
  # Runs AFTER the squash-to-main commits (Steps 7-8) and BEFORE the tag (Step 12).
  # Produces projects/<name>/usage/rc/<ACTIVE_RC>-tokens.json from every task that
  # contributed to this RC (identified by ## Release Version in task README.md).
  #
  # The aggregator is NON-BLOCKING: if it exits non-zero, the failure is logged
  # and the release continues to the tag step.  Per the autonomy principle:
  # ship the release, do not stop on a metrics-collection failure.
  echo "[Step 12b] Running token usage aggregator for $ACTIVE_RC..."
  _agg_script="$KANBAN_ROOT/pm-agent/aggregate_tokens.py"
  if [[ -f "$_agg_script" ]]; then
    (
      set +e
      python3 "$_agg_script" \
        --project "$PROJECT_NAME" \
        --rc "$ACTIVE_RC" \
        --kanban-root "$KANBAN_ROOT" \
        2>&1 | sed 's/^/[aggregate_tokens] /'
      _agg_rc=$?
      if [[ $_agg_rc -ne 0 ]]; then
        echo "[aggregate_tokens] WARNING: aggregator exited with code $_agg_rc — token roll-up may be incomplete; release continues." >&2
      fi
    ) || true
  else
    echo "[Step 12b] WARNING: aggregate_tokens.py not found at $_agg_script — skipping token roll-up." >&2
  fi

  "$pre_tag_hook_step_fn"

  # Resolve the post-tag hook while no tag exists yet: a required post-tag hook
  # that cannot resolve HALTs here, the rollback guard returns main to its
  # pre-release commit, and the re-run after the hook is added starts clean.
  "$post_tag_hook_step_fn" resolve

  # --- Step 13: git tag <RELEASE_TAG> ---
  # Tag is created HERE, after the squash commit and release-notes commit on main, so that
  # `git describe --tags` on main returns the clean tag (e.g. v0.17.1) with
  # no trailing commit offset.
  # RELEASE_TAG is the prefixed tag name (e.g. ai_v0.31.0 in hybrid mode,
  # or v0.31.0 in pure-AI mode where prefix is empty).
  RELEASE_TAG="$(pp_prefix_tag "$PROJECT_NAME" "$ACTIVE_RC")"
  echo "[Step 13] Tagging $RELEASE_TAG on the final commit on main..."

  # Idempotency: check local tag first.
  #   - Local tag exists AND points at HEAD: already done, continue (log audit line).
  #   - Local tag exists AND points at a DIFFERENT commit: HALT (genuine divergence, Trigger 5b).
  #   - Local tag absent: proceed to the remote check, then create.
  _local_tag_sha="$(git -C "$REPO_ROOT" rev-parse "${RELEASE_TAG}^{}" 2>/dev/null)" || _local_tag_sha=""
  if [[ -n "$_local_tag_sha" ]]; then
    _current_head_sha="$(git -C "$REPO_ROOT" rev-parse "$MAIN_BRANCH")"
    if [[ "$_local_tag_sha" == "$_current_head_sha" ]]; then
      echo "[Step 13] step 13: already complete, continuing — local tag $RELEASE_TAG already exists and points at the expected commit ($(echo "$_local_tag_sha" | cut -c1-7))."
      cm_release_close_marker_write
    else
      cm_halt \
        "cm-release.trigger-5b.tag-points-at-wrong-commit" \
        "Trigger 5b: local tag ${RELEASE_TAG} exists but points at $(echo "$_local_tag_sha" | cut -c1-7) instead of the expected $(echo "$_current_head_sha" | cut -c1-7) (${MAIN_BRANCH} HEAD), indicating a diverged re-run." \
        "Inspect the local tag with 'git show ${RELEASE_TAG}' in ${REPO_ROOT}; delete it with 'git tag -d ${RELEASE_TAG}' if it is stale, then re-run scripts/cm/release.sh."
    fi
  else
    # Local tag absent: check the remote (Trigger 7: inbox entry, exit 6) before creating; local-only runs never ask it.
    if [[ "$_CM_PUSH_TO_REMOTE" == "true" ]] && git -C "$REPO_ROOT" ls-remote --exit-code --tags "$_fin_remote" "refs/tags/${RELEASE_TAG}" >/dev/null 2>&1; then
      cm_release_resolve_tag_on_remote "$_fin_remote"
    fi

    # --- Pre-tag VERSION gate ---
    # Assert that VERSION on disk equals the tag about to be cut.  This is the
    # single gate that prevents a committed VERSION from lying about the release.
    # Fires AFTER VERSION is written (Step 11d) and BEFORE git tag — on mismatch
    # the release exits non-zero without creating the tag and without pushing anything.
    _pretag_version_on_disk=""
    if [[ -f "$REPO_ROOT/VERSION" ]]; then
      _pretag_version_on_disk="$(cat "$REPO_ROOT/VERSION" 2>/dev/null || true)"
    fi
    # Strip trailing newline from on-disk read for comparison (printf '%s\n' wrote one).
    _pretag_version_trimmed="${_pretag_version_on_disk%$'\n'}"
    # _CLEAN_RELEASE_VERSION was set in Step 11d; fall back to computing it here for
    # re-entry paths where Step 11d was skipped (VERSION already correct).
    _pretag_expected="${_CLEAN_RELEASE_VERSION:-$(pp_strip_prefix_from_tag "$PROJECT_NAME" "$ACTIVE_RC" 2>/dev/null || echo "$ACTIVE_RC")}"
    if [[ "$_pretag_version_trimmed" != "$_pretag_expected" ]]; then
      cm_release_version_gate_report "$_pretag_version_trimmed" "$_pretag_expected"
      # BLOCK-WORTHY: a tag whose committed VERSION disagrees with it would
      # publish a release that misreports its own version.
      # CENSUS-ANCHOR: release-finalize-pretag-version-mismatch-01
      exit 1
    fi
    echo "[Step 13] Pre-tag VERSION gate: OK — VERSION='${_pretag_version_trimmed}' matches tag '${_pretag_expected}'."

    # Every pre-tag stop has passed: the close marker, then the tag.
    cm_release_close_marker_write
    _tag_rc=0
    # --no-sign: the lightweight tag whatever tag.gpgSign says (it would make
    # an annotated tag and open an editor for its message).
    git -C "$REPO_ROOT" tag --no-sign "$RELEASE_TAG" || _tag_rc=$?
    if [[ $_tag_rc -ne 0 ]]; then
      cm_release_close_marker_remove
      echo "" >&2
      echo "ERROR: git tag ${RELEASE_TAG} failed (rc=${_tag_rc})" >&2
      echo "The release-state.md has NOT been modified." >&2
      # CENSUS-ANCHOR: release-finalize-git-tag-failure-01
      exit 1
    fi
  fi

  # Everything after the tag: the post-tag hook run, RC teardown, release-state.md,
  # promotion, auto-push, metrics, cleanup, Fixed-In stamp, archive and the
  # closing summary, which ends the run with `exit 0`. See release_close.sh.
  cm_release_close "$_fin_remote" "$post_tag_hook_step_fn"
}
