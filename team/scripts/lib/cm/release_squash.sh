#!/usr/bin/env bash
# team/scripts/lib/cm/release_squash.sh
#
# CM release squash stage: checks out the main branch (or its prefixed
# equivalent), pulls it from the remote, squash-merges the RC branch into it,
# commits the squash, and runs the post-squash fidelity gate. Sourced by
# team/scripts/cm/release.sh; extracted from that script's former inline
# Steps 5 through 7a so release.sh's own body stays a thin driver over
# sourced lib stages. This is a behavior-preserving move: no stdout/stderr
# line, exit code, HALT-file write, or git-history shape changes as a result
# of this file existing — it is one stage split out of a larger driver so
# each stays a focused, independently testable unit.
#
# Public entry point
# -------------------
#   cm_release_squash_to_main
#       Runs the original Steps 5 through 7a in their original order:
#         5.  git checkout $MAIN_BRANCH, then take in the project's
#             remote-tracking ref <remote>/$MAIN_BRANCH, where
#             <remote> is pp_git_remote_name's answer (project.cfg [project]
#             git_remote_name, origin when absent or blank; an invalid value
#             refuses dual-channel and exits 1 before the checkout)
#             (idempotency-guarded: skipped when local main is already at or
#             ahead of <remote>/main). A project that pushes takes it in
#             through pgai_agent_kanban.cm.remote_main: a fast-forward, or,
#             when each side holds commits the other lacks, this release's
#             unfinished commits come off main and a "Merge <remote>/main
#             into main" commit is made; a conflict (aborted) or a rewritten
#             remote main stops the release (git_step, exit 1) with main
#             unmoved. A project that does not push keeps git merge
#             --ff-only. The checkout is git_checkout (git_checkout.sh):
#             one git made counts as made when only the repository's
#             post-checkout hook failed, with one stderr line naming it.
#         6.  git merge --ff --squash $RC_BRANCH into $MAIN_BRANCH (UD/DU conflicts
#             are auto-resolved via _cm_autoresolve_ud_conflicts; any other
#             conflict shape is Trigger 5: the squash is backed out and the
#             RC cancelled and rebundled with an operator inbox entry naming
#             every conflicting path, exit 5, or -- when the resolution
#             matrix does not allow the cancel -- a HALT;
#             cm_release_resolve_squash_conflict, release_resolve.sh)
#         7.  git commit -m "Release $ACTIVE_RC" (idempotency-guarded: skipped
#             when the index is empty after the squash)
#       Resume: before Step 6 merges, a squash commit an interrupted run of
#       this release left on $MAIN_BRANCH is looked for
#       (_cm_release_prior_squash_commit): a commit on $MAIN_BRANCH and not on
#       $RC_BRANCH whose subject is "Release $ACTIVE_RC" and whose tree is
#       identical to $RC_BRANCH's as it is now. When there is one, Steps 6
#       and 7 are logged as already complete and nothing is merged or
#       committed. When there is none and $MAIN_BRANCH is ahead of $RC_BRANCH
#       (the RC changed since an interrupted run: a commit gained, a feature
#       taken back), that run's commits come off $MAIN_BRANCH first, by the
#       rule cancel-rc applies (python3 -m pgai_agent_kanban.cm
#       take_unfinished_release_off_main: one line names the commit main was
#       at and the commit it goes back to; a commit the release did not make
#       keeps them, with one WARNING), MAIN_SHA is read again, and the RC is
#       squashed as it is now, once. When the version's tag holds them, main
#       and the tag stay and the release HALTs with Trigger 5b, naming the tag
#       and git tag -d.
#         7a. Fidelity gate: git diff --quiet $RC_BRANCH $MAIN_BRANCH --, HALTing
#             on divergence (Trigger 11); skipped only on the resume above
#             that found the interrupted run's squash with $RC_BRANCH's
#             present tree (a squash this run made is always compared), and
#             then only when a prior run of this release already committed
#             its own release artifacts on $MAIN_BRANCH (release notes,
#             CHANGELOG, README or VERSION
#             commits for $ACTIVE_RC that the RC branch does not hold) and
#             nothing a commit it did not make changed is left on
#             $MAIN_BRANCH (_cm_release_foreign_commits,
#             _cm_release_foreign_changes_left). Records the outcome in
#             _CM_FIDELITY_GATE_OUTCOME (passed | skipped-resume) for the
#             closing summary.
#       Takes no arguments; reads REPO_ROOT, MAIN_BRANCH, RC_BRANCH, ACTIVE_RC,
#       PROJECT_NAME (all set by cm_release_preflight / release.sh) and the
#       ambient environment. Must be
#       called directly (never via command substitution) — its conflict and
#       fidelity-gate paths call `cm_halt` or exit 5, which call `exit`
#       directly, and its squash-commit failure path calls `exit 1` directly.
#
#       On return, MAIN_SHA, RC_SHA and _CM_FIDELITY_GATE_OUTCOME are set as globals — MAIN_SHA in
#       particular is read by cm_release_cleanup_on_exit (the script's EXIT
#       trap, defined in release_preflight.sh) to decide whether a rollback
#       is needed on later gate failure, and is the commit that rollback
#       resets $MAIN_BRANCH to: $MAIN_BRANCH as Step 6 found it (after taking
#       an interrupted run's commits off it), or, on a
#       resume that found the interrupted run's squash commit and no commit
#       this release did not make above the RC branch, that commit's parent
#       (main as it was before the first run). It is left as a plain
#       (non-local) assignment exactly as it was as inline script code.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's entry point is called)
# -----------------------------------------------------------------------
#   team/scripts/lib/cm/release_resolve.sh — cm_release_resolve_squash_conflict
#     (sourced below, beside this file).
#   team/scripts/lib/cm/release_preflight.sh — cm_halt,
#     _cm_autoresolve_ud_conflicts (both called below), and
#     cm_release_preflight must already have run so REPO_ROOT, MAIN_BRANCH,
#     RC_BRANCH, ACTIVE_RC are set.
#   team/scripts/cm/release.sh itself — git_step (the git-command-with-
#     step-name-on-failure helper defined inline in release.sh after strict
#     mode is enabled). git_step only needs to exist by the time
#     cm_release_squash_to_main is CALLED, not at source time, since bash
#     resolves function names at call time.
#
# The caller must have `set -euo pipefail` enabled — this file relies on
# strict-mode error propagation exactly as the inline code it replaces did.

# Guard against double-sourcing.
if declare -F cm_release_squash_to_main >/dev/null 2>&1; then
    return 0
fi

# The squash-conflict resolution (trigger 5) lives in its own stage, sourced
# here so a caller that sources only this file still resolves it.
# shellcheck source=release_resolve.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_resolve.sh"
# git_checkout, for Step 5's checkout of the main branch.
if ! declare -F git_checkout >/dev/null 2>&1; then
    # shellcheck source=../git_checkout.sh
    source "$(dirname "${BASH_SOURCE[0]}")/../git_checkout.sh"
fi

# -----------------------------------------------------------------------
# _cm_release_prior_squash_commit
#
# Prints the squash commit an interrupted run of this release left on
# $MAIN_BRANCH, or nothing: the newest commit on $MAIN_BRANCH and not on
# $RC_BRANCH whose subject is "Release $ACTIVE_RC" and whose tree is
# identical to $RC_BRANCH's as it is now (git diff --quiet). The subject
# alone is not enough: an RC that changed after the interrupted run must be
# squashed again, or the tag would lack the change.
# -----------------------------------------------------------------------
_cm_release_prior_squash_commit() {
  local _ps_sha _ps_subject _ps_log
  _ps_log="$(git -C "$REPO_ROOT" log --format='%H%x09%s' "${RC_BRANCH}..${MAIN_BRANCH}" 2>/dev/null)" || _ps_log=""
  while IFS=$'\t' read -r _ps_sha _ps_subject; do
    [[ -n "$_ps_sha" && "$_ps_subject" == "Release ${ACTIVE_RC}" ]] || continue
    if git -C "$REPO_ROOT" diff --quiet "$RC_BRANCH" "$_ps_sha" -- 2>/dev/null; then
      printf '%s\n' "$_ps_sha"
      return 0
    fi
  done <<<"$_ps_log"
  return 0
}

# _cm_release_own_commit_subjects: the subjects of the six commits a release
# of $ACTIVE_RC writes on $MAIN_BRANCH, one per line (the squash first). Any
# other reader of a release's own commits (an RC cancel) keeps the same six.
_cm_release_own_commit_subjects() {
  printf '%s\n' "Release ${ACTIVE_RC}" "Add release notes for ${ACTIVE_RC}" "Polish release notes for ${ACTIVE_RC}" \
    "Update CHANGELOG.md for ${ACTIVE_RC}" "Add committed VERSION for ${ACTIVE_RC}" "Add CHANGELOG.md reference to README.md"
}

# _cm_release_foreign_commits: the commits on $MAIN_BRANCH's first-parent line
# and not on $RC_BRANCH whose subject is none this release writes, newest
# first, one per line; nothing when there are none.
_cm_release_foreign_commits() {
  local _fc_own _fc_log _fc_sha _fc_subject
  _fc_own=$'\n'"$(_cm_release_own_commit_subjects)"$'\n'
  _fc_log="$(git -C "$REPO_ROOT" log --first-parent --format='%H%x09%s' "${RC_BRANCH}..${MAIN_BRANCH}" -- 2>/dev/null)" || _fc_log=""
  while IFS=$'\t' read -r _fc_sha _fc_subject; do
    [[ -n "$_fc_sha" && "$_fc_own" != *$'\n'"${_fc_subject}"$'\n'* ]] && printf '%s\n' "$_fc_sha"
  done <<<"$_fc_log"
  return 0
}

# _cm_release_foreign_changes_left <commit>... (newest first, as listed above)
# Status 0 when a path one of the commits changed (a merge: against its first
# parent) is on $MAIN_BRANCH neither as on $RC_BRANCH nor as just before the
# oldest of them; status 1 when nothing they changed is left. Names are read
# with -z and compared literally, so any character in a name is compared as is.
_cm_release_foreign_changes_left() {
  local _fl_before="${!#}^" _fl_sha _fl_path
  for _fl_sha in "$@"; do
    while IFS= read -r -d '' _fl_path; do
      git -C "$REPO_ROOT" --literal-pathspecs diff --quiet "$RC_BRANCH" "$MAIN_BRANCH" -- "$_fl_path" 2>/dev/null && continue
      git -C "$REPO_ROOT" --literal-pathspecs diff --quiet "$_fl_before" "$MAIN_BRANCH" -- "$_fl_path" 2>/dev/null && continue
      return 0
    done < <(git -C "$REPO_ROOT" diff --no-renames --name-only -z "${_fl_sha}^" "$_fl_sha" -- 2>/dev/null)
  done
  return 1
}

# _cm_release_fidelity_remedy <commit>... (newest first, as listed above;
# none when no commit could be named)
# Prints the fidelity stop's remedy as one line, so it reads whole in the
# HALT file and the inbox entry without the run's output. The stop's rollback
# leaves main at the commit the squash started from, so the commits stay on
# main and a plain re-run stops again; the remedy names them and gives the
# two ways out as commands, each in backticks: keep the change (merge main
# into the RC branch) or drop it (revert the commits on main, newest first,
# with -m 1 for a merge commit). With no commit named it gives the git log
# that lists what main has and the RC branch has not.
_cm_release_fidelity_remedy() {
  local _fr_git _fr_scripts _fr_sha _fr_subject _fr_m _fr_named="" _fr_drop _fr_tester _fr_task
  _fr_git="git -C $(printf '%q' "$REPO_ROOT")"
  _fr_scripts="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}/scripts"
  _fr_drop="\`${_fr_git} checkout ${MAIN_BRANCH}"
  for _fr_sha in "$@"; do
    _fr_subject="$(git -C "$REPO_ROOT" log -1 --format=%s "$_fr_sha" 2>/dev/null)" || _fr_subject=""
    _fr_m=""
    [[ "$(git -C "$REPO_ROOT" rev-list --parents -n 1 "$_fr_sha" 2>/dev/null | wc -w)" -gt 2 ]] && _fr_m=" -m 1"
    _fr_named+="${_fr_named:+, }${_fr_sha:0:12} (${_fr_subject//\`/\'})"
    _fr_drop+=" && ${_fr_git} revert --no-edit${_fr_m} ${_fr_sha}"
  done
  _fr_drop+="\`"
  if [[ $# -gt 0 ]]; then
    printf '%s' "${MAIN_BRANCH} holds commits ${RC_BRANCH} does not have, newest first: ${_fr_named}. "
  else
    printf '%s' "No commit on ${MAIN_BRANCH} could be named; \`${_fr_git} log --oneline ${RC_BRANCH}..${MAIN_BRANCH}\` lists what ${MAIN_BRANCH} has and ${RC_BRANCH} has not. "
    _fr_drop+=", then \`${_fr_git} revert --no-edit\` each commit that log lists, newest first (with -m 1 for a merge commit)"
  fi
  _fr_tester="set this release's TESTER task back to BACKLOG first"
  [[ -n "${_TESTER_TASK_ID:-}" && "${_TESTER_TASK_ID}" != "none" ]] \
    && _fr_tester="first run \`$(printf '%q' "${_fr_scripts}/task-status.sh") --project $(printf '%q' "$PROJECT_NAME") --key $(printf '%q' "$_TESTER_TASK_ID") --state BACKLOG\`"
  _fr_task="${PGAI_CM_SCRIPTED_RELEASE_TASK:-${PGAI_TASK_ID:-}}"
  [[ -n "$_fr_task" ]] && _fr_task=" (\`$(printf '%q' "${_fr_scripts}/task-status.sh") --project $(printf '%q' "$PROJECT_NAME") --key $(printf '%q' "$_fr_task") --state BACKLOG\`)"
  printf '%s' "Choose one of two ways out. Keep the change in this release: \`${_fr_git} checkout ${RC_BRANCH} && ${_fr_git} merge --no-edit ${MAIN_BRANCH}\` (the change was not verified with this release; to have it verified, ${_fr_tester}). Or drop the change: ${_fr_drop}. After either, resume the project with \`$(printf '%q' "${_fr_scripts}/unhalt.sh") --project $(printf '%q' "$PROJECT_NAME")\` and set the release task back to BACKLOG${_fr_task}."
}

# -----------------------------------------------------------------------
# cm_release_squash_to_main — entry point (see header doc above).
# -----------------------------------------------------------------------
cm_release_squash_to_main() {
  # The remote whose tracking ref Step 5 pulls from: project.cfg [project]
  # git_remote_name, origin when absent or blank (pp_git_remote_name).
  local _squash_remote
  if ! _squash_remote="$(pp_git_remote_name "$PROJECT_NAME")"; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): a git_remote_name that
    # cannot name a remote would fast-forward main from a ref nobody
    # configured; pp_git_remote_name has printed the dual-channel block.
    # CENSUS-ANCHOR: release-squash-git-remote-name-01
    exit 1
  fi

  # --- Step 5: git checkout main (or prefixed equivalent) && take <remote>/main in ---
  # Idempotency: on a re-run, local main may already be AHEAD of <remote>/main (push_to_remote=false,
  # or a partial re-run where push succeeded on the prior run).  Guard: skip the pull when local main
  # is already ahead of or equal to <remote>/main, logging the idempotent step.  Otherwise a project
  # that pushes takes <remote>/main in through pgai_agent_kanban.cm.remote_main (a fast-forward, or a
  # merge commit when both sides hold commits of their own); one that does not keeps the ff-only pull.
  echo "[Step 5] Checking out $MAIN_BRANCH and pulling..."
  git_step "git checkout $MAIN_BRANCH" git_checkout "$REPO_ROOT" "$MAIN_BRANCH"

  _main_local_sha="$(git -C "$REPO_ROOT" rev-parse "$MAIN_BRANCH" 2>/dev/null)" || _main_local_sha=""
  _main_origin_sha="$(git -C "$REPO_ROOT" rev-parse "${_squash_remote}/$MAIN_BRANCH" 2>/dev/null)" || _main_origin_sha=""
  if [[ -z "$_main_origin_sha" ]]; then
    # <remote>/main doesn't exist yet (local-only install) — skip the ff pull.
    echo "[Step 5] ${_squash_remote}/$MAIN_BRANCH not found — skipping ff-only pull (local-only or push_to_remote=false install)."
  elif [[ "$_main_local_sha" == "$_main_origin_sha" ]]; then
    echo "[Step 5] $MAIN_BRANCH already up-to-date with ${_squash_remote}/$MAIN_BRANCH — skipping ff-only pull."
  else
    # Check whether local is already ahead of the remote (merge-base == remote SHA).
    _main_merge_base="$(git -C "$REPO_ROOT" merge-base "$MAIN_BRANCH" "${_squash_remote}/$MAIN_BRANCH" 2>/dev/null)" || _main_merge_base=""
    if [[ -n "$_main_merge_base" && "$_main_merge_base" == "$_main_origin_sha" ]]; then
      echo "[Step 5] step 5: already complete, continuing — $MAIN_BRANCH is already ahead of ${_squash_remote}/$MAIN_BRANCH (re-run after partial release)."
    elif [[ "${_CM_PUSH_TO_REMOTE:-}" == "true" ]]; then
      # Behind, or each side holds commits of its own: remote_main fast-forwards
      # or merges, first taking this release's unfinished commits off main.
      git_step "git pull $MAIN_BRANCH from ${_squash_remote}" pp_run_ops pgai_agent_kanban.cm.remote_main \
        --repo "$REPO_ROOT" --remote "$_squash_remote" --main-branch "$MAIN_BRANCH" \
        --release-version "$ACTIVE_RC" --rc-branch "$RC_BRANCH" --tag "$(pp_prefix_tag "$PROJECT_NAME" "$ACTIVE_RC")"
    else
      git_step "git pull --ff-only $MAIN_BRANCH" git -C "$REPO_ROOT" merge --ff-only "${_squash_remote}/$MAIN_BRANCH"
    fi
  fi

  # --- Step 6: git merge --squash rc/<ACTIVE_RC> ---
  # Idempotency: if main already contains all of the RC's content (SHA-equality,
  # this RC's own squash commit from an interrupted run, or an empty index after
  # squash), treat the squash as already complete.
  echo "[Step 6] Squash-merging $RC_BRANCH into $MAIN_BRANCH..."
  MAIN_SHA="$(git -C "$REPO_ROOT" rev-parse "$MAIN_BRANCH")"
  RC_SHA="$(git -C "$REPO_ROOT" rev-parse "$RC_BRANCH")"
  local _prior_squash_sha="" _foreign="" _main_ahead=""
  _foreign="$(_cm_release_foreign_commits)"
  if [[ "$MAIN_SHA" != "$RC_SHA" ]]; then
    _prior_squash_sha="$(_cm_release_prior_squash_commit)"
    _main_ahead="$(git -C "$REPO_ROOT" rev-list -n 1 "${RC_BRANCH}..${MAIN_BRANCH}" -- 2>/dev/null)" || _main_ahead=""
  fi
  if [[ -n "$_main_ahead" && -z "$_prior_squash_sha" ]]; then
    # Main is ahead of the RC and holds no squash of the RC as it is now: an
    # interrupted run squashed the RC as it was then. Its commits come off
    # main by the rule cancel-rc and unwind-rc apply, and the RC is squashed
    # as it is now. A tag that already holds them stops the release here.
    local _takeoff_rc=0 _takeoff_tag
    _takeoff_tag="$(pp_prefix_tag "$PROJECT_NAME" "$ACTIVE_RC")"
    pp_run_ops pgai_agent_kanban.cm take_unfinished_release_off_main --repo "$REPO_ROOT" --version "$ACTIVE_RC" \
      --main-branch "$MAIN_BRANCH" --rc-branch "$RC_BRANCH" --tag "$_takeoff_tag" --remote "$_squash_remote" \
      || _takeoff_rc=$?
    if [[ $_takeoff_rc -eq 3 ]]; then
      # BLOCK-WORTHY (trigger 5b): the tag holds a squash of the RC as it was
      # before it changed; tagging on would publish the old RC, so main and
      # the tag stay for the operator.
      cm_halt "cm-release.trigger-5b.tag-points-at-wrong-commit" \
        "Trigger 5b: local tag ${_takeoff_tag} holds the commits an interrupted run of ${ACTIVE_RC} left on ${MAIN_BRANCH}, made from ${RC_BRANCH} as it was then; ${RC_BRANCH} has changed since, so ${MAIN_BRANCH} and the tag are left as they are." \
        "cd $(printf '%q' "$REPO_ROOT") && git tag -d ${_takeoff_tag}  # then remove the HALT and re-run scripts/cm/release.sh, which squashes ${RC_BRANCH} as it is now"
    elif [[ $_takeoff_rc -ne 0 ]]; then
      echo "[Step 6] WARNING: looking for an interrupted run of ${ACTIVE_RC} on $MAIN_BRANCH failed (exit ${_takeoff_rc}); squashing on, and the fidelity gate compares $MAIN_BRANCH with $RC_BRANCH." >&2
    fi
    MAIN_SHA="$(git -C "$REPO_ROOT" rev-parse "$MAIN_BRANCH")"
    _foreign="$(_cm_release_foreign_commits)"
  fi

  if [[ "$MAIN_SHA" == "$RC_SHA" ]]; then
    echo "[Step 6] step 6: already complete, continuing — $MAIN_BRANCH is already at $RC_BRANCH tip ($(echo "$MAIN_SHA" | cut -c1-7)). Skipping squash."
    echo "[Step 7] step 7: already complete, continuing — no commit needed ($MAIN_BRANCH already contains RC content)."
  elif [[ -n "$_prior_squash_sha" ]]; then
    # With nothing on main but the interrupted run's own commits, a later
    # failure rolls main back to where it was before that run; a commit this
    # release did not make keeps main's head as the rollback target.
    [[ -n "$_foreign" ]] \
      || MAIN_SHA="$(git -C "$REPO_ROOT" rev-parse --verify "${_prior_squash_sha}^" 2>/dev/null)" || MAIN_SHA="$_prior_squash_sha"
    echo "[Step 6] step 6: already complete, continuing — $MAIN_BRANCH already holds this RC's squash commit 'Release ${ACTIVE_RC}' ($(echo "$_prior_squash_sha" | cut -c1-7)) from an interrupted run, and its tree matches $RC_BRANCH. Skipping squash."
    echo "[Step 7] step 7: already complete, continuing — no commit needed (the squash commit is already on $MAIN_BRANCH)."
  else
    _squash_main_rc=0
    # --ff: merge.ff = false in the operator's git configuration refuses --squash.
    git -C "$REPO_ROOT" merge --ff --squash "$RC_BRANCH" || _squash_main_rc=$?
    if [[ $_squash_main_rc -ne 0 ]]; then
      # Attempt UD/DU auto-resolve first; a conflict it cannot clear is
      # never merged by hand -- the RC is cancelled and rebundled (or, when
      # the resolution matrix does not allow that, the project HALTs).
      _autoresolve_main_rc=0
      _cm_autoresolve_ud_conflicts "$REPO_ROOT" "${RC_BRANCH} into ${MAIN_BRANCH}" "$RC_BRANCH" || _autoresolve_main_rc=$?
      if [[ $_autoresolve_main_rc -ne 0 ]]; then
        cm_release_resolve_squash_conflict "$_squash_main_rc"
      fi
    fi

    # --- Step 7: git commit ---
    # Idempotency: an empty index after the squash merge means the RC's content was
    # already present on main (e.g., from a prior run that committed the squash before
    # dying, or an operator manual commit). Detect via exit code, not git prose.
    echo "[Step 7] Committing squash on $MAIN_BRANCH..."
    if git -C "$REPO_ROOT" diff --cached --quiet 2>/dev/null; then
      echo "[Step 7] step 7: already complete, continuing — index is empty after squash (main already contained release content from prior run or manual operator commit)."
    else
      _commit_main_out=""
      _commit_main_rc=0
      _commit_main_out="$(git -C "$REPO_ROOT" commit -m "Release $ACTIVE_RC" 2>&1)" || _commit_main_rc=$?
      if [[ $_commit_main_rc -ne 0 ]]; then
        echo "" >&2
        echo "ERROR: git commit (main squash) failed (rc=${_commit_main_rc})" >&2
        echo "$_commit_main_out" >&2
        echo "The release-state.md has NOT been modified." >&2
        echo "Recover manually by checking the git state and re-running or reverting as needed." >&2
        # BLOCK-WORTHY: a failed git commit mid-squash is stopped rather
        # than papered over -- release-state.md staying unmodified here
        # keeps it in agreement with the git state.
        # CENSUS-ANCHOR: release-squash-commit-failure-01
        exit 1
      else
        echo "$_commit_main_out"
      fi
    fi
  fi

  # --- Step 7a: Fidelity gate ---
  # After the squash commit on main and BEFORE the release artifacts and tag:
  # assert that rc/<ACTIVE_RC> and $MAIN_BRANCH are byte-identical. Release
  # notes the RC branch already carries arrive on main through the squash, so
  # they are on both sides and need no exclusion.
  # On divergence: print git diff --stat, write HALT, exit 1.
  # A clean gate prints a single OK line and continues.
  #
  # When divergence is detected it means an unexpected commit landed on main
  # after the RC branched from it (e.g. an operator commit mid-RC).  The squash
  # absorbed the RC's changes but the foreign commit is now present on main and
  # not in the RC — a difference the tag would silently lock in.
  #
  # Idempotency (resume): a prior run of this release that got past this gate
  # committed its own release artifacts on main (_cm_release_own_commit_subjects
  # but the squash). Main then legitimately holds more than the RC branch, so a
  # diff would falsely fire; skip it, but only when Step 6 found that run's
  # squash with the RC's present tree. Only such commits, on main and not on the
  # RC branch, count as that evidence -- and only while nothing a commit the
  # release did not make (_foreign, Step 6) changed is left on main; anything
  # left is compared as on a first run.
  _CM_FIDELITY_GATE_OUTCOME="passed"
  _fidelity_resume=0
  _fidelity_prior_subjects="$(git -C "$REPO_ROOT" log --format=%s "${RC_BRANCH}..${MAIN_BRANCH}" -- 2>/dev/null)" || true
  _fidelity_own="$(_cm_release_own_commit_subjects | tail -n +2)"
  while IFS= read -r _fidelity_subject; do
    [[ -n "$_fidelity_subject" && $'\n'"${_fidelity_own}"$'\n' == *$'\n'"${_fidelity_subject}"$'\n'* ]] && _fidelity_resume=1
  done <<<"$_fidelity_prior_subjects"
  # shellcheck disable=SC2086  # one commit id per word
  [[ -n "$_foreign" ]] && _cm_release_foreign_changes_left $_foreign && _fidelity_resume=0
  # A squash this run made is always compared.
  [[ -n "$_prior_squash_sha" ]] || _fidelity_resume=0
  if [[ $_fidelity_resume -eq 1 ]]; then
    _CM_FIDELITY_GATE_OUTCOME="skipped-resume"
    echo "[Step 7a] Fidelity gate: skipped (resume) — a prior run of ${ACTIVE_RC} already committed its release artifacts on $MAIN_BRANCH."
  else
    echo "[Step 7a] Fidelity gate: verifying rc/$ACTIVE_RC tree matches $MAIN_BRANCH after squash..."
    if git -C "$REPO_ROOT" diff --quiet "$RC_BRANCH" "$MAIN_BRANCH" -- 2>/dev/null; then
      echo "[Step 7a] Fidelity gate: OK — rc/$ACTIVE_RC and $MAIN_BRANCH are identical."
    else
      echo "" >&2
      echo "[Step 7a] Fidelity gate: DIVERGENCE DETECTED — rc/$ACTIVE_RC and $MAIN_BRANCH differ:" >&2
      git -C "$REPO_ROOT" diff --stat "$RC_BRANCH" "$MAIN_BRANCH" -- >&2 || true
      # BLOCK-WORTHY (trigger 11): tagging a main that diverges from the RC
      # would ship a tree nobody verified; the HALT also writes the operator
      # inbox (--inbox). The remedy names the commits and both ways out.
      # shellcheck disable=SC2086  # one commit id per word
      cm_halt \
        "cm-release.trigger-11.fidelity-gate-divergence" \
        "Trigger 11: the post-squash fidelity gate found ${MAIN_BRANCH} diverging from ${RC_BRANCH} after the squash — a commit landed on ${MAIN_BRANCH} mid-RC; ${MAIN_BRANCH} goes back to the commit the squash started from, which still holds it, so running the release again stops here again." \
        "$(_cm_release_fidelity_remedy $_foreign)" \
        --inbox
    fi
  fi
}
