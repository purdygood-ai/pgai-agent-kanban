#!/usr/bin/env bash
# team/scripts/lib/cm/release_resume.sh
#
# CM release resume stage: finishes the close of a release that was tagged
# but stopped before its closing summary (a kill, a crash, a lost host).
# Without it, a re-run of cm/release.sh stops at Step 2 "no RC branch"
# (release_preflight.sh) when Step 11 already deleted the RC branch, or, when
# the RC branch is still there, runs the pre-tag steps again under a tag
# that already exists; either way the steps after the stop -- release-state.md,
# bundle and bug promotion, the per-RC record, the push, metrics, Fixed In,
# the archive -- never run.
#
# Public entry points
# -------------------
#   cm_release_resume_close
#       Called by cm_release_preflight's Step 2 just before its "no RC
#       branch" stop, and by cm_release_resume_tagged_rc below. Returns 0,
#       having changed nothing and printed nothing, unless the release is
#       resumable:
#         - no <prefix>rc/* branch, or one cm_release_resume_tagged_rc found
#           already tagged,
#         - a close marker, <project root>/release-state/<version>.closing
#           (release_close_marker.sh), whose version's tag <prefix><version>
#           exists and points at the prefixed main branch's head; the marker
#           is chosen by that test, so markers of other versions (a release
#           whose close never got that far, then was cancelled or reset) do
#           not stop it: one stderr NOTE names them and they are left as they
#           are. Two markers whose tags both sit at main's head are not
#           resumable: one stderr NOTE names them and the stop follows,
#         - release-state.md's Active RC reads <version> or none.
#       Before that test, every close marker whose version's tag exists but
#       is not at main's head -- main has moved on, so that close can never
#       be resumed -- gets one operator inbox entry naming the version, the
#       finished steps and the steps not done
#       (cm_release_close_marker_report_stranded, release_close_marker.sh),
#       and one stderr NOTE naming the entry; the entry is written once per
#       marker (the marker records it), so a later run only repeats the NOTE.
#       The marker is otherwise left as it is and the run goes on as below.
#       A resumable release prints "[cm-release] resuming the close of
#       <version>", takes the version from the marker's file name, restores
#       the state the marker saved (the verification and ship-posture
#       results, the TESTER task id, the auto-resolve, override and
#       auto-ship records, the step outcomes, the running-bug snapshot), and
#       runs cm_release_close skipping every step on the marker's finished
#       list; the closing summary removes the marker and exits 0. A marker
#       that cannot be read is one stderr WARNING and the stop follows. Under
#       --decide-only it returns at once: a decide-only run never resumes.
#       When the tag is at main's head but Active RC names another version,
#       cm_release_close_active_rc_guard refuses before any step runs.
#   cm_release_resume_tagged_rc
#       Called by cm_release_preflight's Step 2 once it has found the RC
#       branch. Returns 0 at once, having changed nothing and printed
#       nothing, unless a run of either release command (this one, or
#       ship-rc.sh) already tagged this RC, as the repository shows it: the
#       tag <prefix><version> points at the prefixed main branch's head, and
#       main holds this RC's "Release <version>" commit with a tree
#       identical to the RC branch's as it is now
#       (_cm_release_prior_squash_commit, release_squash.sh; with that stage
#       not loaded the RC is not taken as tagged). When no close marker
#       release-state/<version>.closing exists (ship-rc.sh writes none), a
#       fresh one with no finished step is written
#       (cm_release_close_marker_write). It then prints one line, checks out
#       the main branch and finishes the close through
#       cm_release_resume_close, whose Step 11 deletes the RC branch: no
#       pre-tag step runs, no release file is committed and main never
#       moves back. Under --decide-only it returns at once, writing nothing.
#       Before anything else it copies each ignored file of the dev tree that
#       the RC branch or main tracks a file in the place of
#       (pgai_agent_kanban.cm.ignored_files set-aside), for every run that
#       found its RC branch; cm_release_put_back_changes settles the copies.
#   cm_release_close_active_rc_guard <marker>
#       Step 12's guard (release_close.sh calls it before its write) and the
#       resume's up-front check. Returns 0 when Active RC reads ACTIVE_RC or
#       none. Otherwise the run stops: the dual-channel
#       cm-release.close-active-rc-mismatch refusal on stderr, one operator
#       inbox entry naming <marker>, exit 1 -- no HALT file, and no file
#       written but that entry (the refusal is printed with
#       pgai_format_error_contract, which records no refusal-ledger entry),
#       so the marker still lists the finished steps.
#
# Campaign spend: when the marker's campaign-spend step has not finished,
# the campaign file is gone, the text the marker saved has an until= the
# version satisfies, and release-state.md holds no Campaign Spend Event for
# it, the interrupted run removed the file before recording the spend; the
# saved text is written back so the campaign-spend step spends it, once.
#
# The post-tag hook: a resume runs it through _cm_release_resume_post_tag_hook,
# resolved from the release tag (the RC branch is gone, and main at the tag
# holds the RC's tree), because release.sh defines its own hook-step callback
# after the preflight that calls this stage.
#
# Sourced by release_preflight.sh (whose Step 2 calls both resume entry
# points) and release_close.sh (which calls the guard at Step 12). Reads, by
# call time: PROJECT_NAME, KANBAN_ROOT, REPO_ROOT, MAIN_BRANCH, _RELEASE_PREFIX,
# RELEASE_STATE, _CM_PROJECT_ROOT, PROJECT_HOOKS_DIR, _CM_DECIDE_ONLY, and
# ACTIVE_RC and RC_BRANCH for the tagged-RC check; sets ACTIVE_RC, RC_BRANCH,
# RELEASE_TAG and the marker's saved variables. Uses git_step (release.sh),
# _cm_release_prior_squash_commit (release_squash.sh),
# pp_run_ops, pp_prefix_tag, pp_git_remote_name, pgai_format_error_contract,
# cm_release_close_marker_stranded_heads, _report_stranded and _write
# (release_close_marker.sh), cm_release_close, cm_release_record_missing, semver_gte,
# _cm_release_campaign_spend_parse_until (release_campaign_spend.sh),
# cm_resolve_and_enforce_hook and _run_release_hook. No inline Python: the
# marker is read by pgai_agent_kanban.cm.close_marker and the inbox entry
# written by pgai_agent_kanban.overwatch.inbox.

# Guard against double-sourcing.
if declare -F cm_release_resume_close >/dev/null 2>&1; then
    return 0
fi

# read_field, which the guard reads Active RC with.
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
# git_checkout, for the checkouts here and release_preflight.sh's Step 4a: a
# checkout git made counts as made when only the post-checkout hook failed.
if ! declare -F git_checkout >/dev/null 2>&1; then
    # shellcheck source=../git_checkout.sh
    source "$(dirname "${BASH_SOURCE[0]}")/../git_checkout.sh"
fi

# _cm_release_resume_tag_at_main <version>: prints the release tag
# <prefix><version> when it exists and points at the prefixed main branch's
# head; status 1 otherwise.
_cm_release_resume_tag_at_main() {
  local version="$1" tag tag_sha main_sha
  tag="$(pp_prefix_tag "$PROJECT_NAME" "$version" 2>/dev/null)" || return 1
  tag_sha="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/tags/${tag}^{commit}" 2>/dev/null)" || return 1
  main_sha="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "refs/heads/${MAIN_BRANCH}^{commit}" 2>/dev/null)" || return 1
  [[ -n "$tag_sha" && "$tag_sha" == "$main_sha" ]] || return 1
  printf '%s\n' "$tag"
}

# Prints the close marker in this project's release-state/ whose version's
# tag is at the prefixed main branch's head; status 1 when no marker's is,
# or when more than one marker's is (after a NOTE naming them). Markers of
# other versions are named in one NOTE when a marker is chosen, never
# touched.
_cm_release_resume_find_marker() {
  local dir="${_CM_PROJECT_ROOT:-}/release-state"
  [[ -n "${_CM_PROJECT_ROOT:-}" && -d "$dir" ]] || return 1
  local -a markers=() chosen=() others=()
  mapfile -t markers < <(find "$dir" -maxdepth 1 -type f -name '*.closing' 2>/dev/null | sort)
  local marker
  for marker in ${markers[@]+"${markers[@]}"}; do
    if _cm_release_resume_tag_at_main "$(basename "$marker" .closing)" >/dev/null; then
      chosen+=("$marker")
    else
      others+=("$marker")
    fi
  done
  if [[ ${#chosen[@]} -gt 1 ]]; then
    echo "[cm-release] NOTE: ${#chosen[@]} close markers in ${dir} have their version's tag at ${MAIN_BRANCH}'s head (${chosen[*]}); the close to resume is ambiguous, so none is resumed." >&2
  fi
  [[ ${#chosen[@]} -eq 1 ]] || return 1
  if [[ ${#others[@]} -gt 0 ]]; then
    echo "[cm-release] NOTE: ${#others[@]} other close marker(s) in ${dir} left in place, their version's tag not at ${MAIN_BRANCH}'s head: ${others[*]}" >&2
  fi
  printf '%s\n' "${chosen[0]}"
}

# _cm_release_resume_report_stranded: the one operator inbox entry for each
# close marker whose version's tag is not at main's head (see the header).
# Never fails the run: a write that fails is one WARNING naming the marker.
_cm_release_resume_report_stranded() {
  local dir="${_CM_PROJECT_ROOT:-}/release-state"
  [[ -n "${_CM_PROJECT_ROOT:-}" && -d "$dir" ]] || return 0
  local root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
  local -a markers=()
  mapfile -t markers < <(find "$dir" -maxdepth 1 -type f -name '*.closing' 2>/dev/null | sort)
  local marker version tag heads out entry written not_done
  for marker in ${markers[@]+"${markers[@]}"}; do
    version="$(basename "$marker" .closing)"
    tag="$(pp_prefix_tag "$PROJECT_NAME" "$version" 2>/dev/null)" || continue
    heads="$(cm_release_close_marker_stranded_heads "$REPO_ROOT" "$MAIN_BRANCH" "$tag")" || continue
    if ! out="$(cm_release_close_marker_report_stranded "$root" "$PROJECT_NAME" "$marker" "$MAIN_BRANCH" \
        "${heads#* }" "${heads%% *}")"; then
      echo "[cm-release] WARNING: the close of ${version} cannot be resumed (${MAIN_BRANCH}'s head is no longer ${tag}), and its operator inbox entry was not written: ${out}. The close marker ${marker} is left in place." >&2
      continue
    fi
    entry="$(sed -n 's/^entry_id=//p' <<< "$out")"
    written="$(sed -n 's/^written=//p' <<< "$out")"
    not_done="$(sed -n 's/^not_done=//p' <<< "$out")"
    if [[ "$written" == "yes" ]]; then
      echo "[cm-release] NOTE: the close of ${version} cannot be resumed: ${MAIN_BRANCH}'s head is no longer ${tag}. Operator inbox ${entry} names the steps not done (${not_done}); the close marker ${marker} is left in place." >&2
    else
      echo "[cm-release] NOTE: the close of ${version} cannot be resumed (${MAIN_BRANCH}'s head is no longer ${tag}); operator inbox ${entry} already names the steps not done (${not_done}); the close marker ${marker} is left in place." >&2
    fi
  done
  return 0
}

# The post-tag hook for a resumed close: resolved from the release tag, run
# logged-warning-only, as release.sh's own callback runs it.
_cm_release_resume_post_tag_hook() {
  echo "[Step 13b] Running post-tag hook (if present)..."
  CM_RESOLVED_HOOK_PATH=""
  cm_resolve_and_enforce_hook "$PROJECT_NAME" "post-tag" "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RELEASE_TAG" || {
    echo "[cm-release] WARNING: post-tag in-repo hook exists but is not executable — skipping (post-tag does not block release)" >&2
  }
  if [[ -n "$CM_RESOLVED_HOOK_PATH" ]]; then
    _run_release_hook "cm-release-post-tag" "$CM_RESOLVED_HOOK_PATH" --no-block
  fi
  [[ "${CM_RESOLVED_HOOK_IS_TEMP:-0}" == "1" ]] && rm -f "$CM_RESOLVED_HOOK_PATH"
  return 0
}

# _cm_release_resume_campaign_file <marker>: puts back a campaign file the
# interrupted run removed before recording its spend (see the header).
_cm_release_resume_campaign_file() {
  local marker="$1" campaign="${_CM_PROJECT_ROOT}/DEFER-LOW-BUGS" content="" until=""
  [[ -e "$campaign" ]] && return 0
  content="$(pp_run_ops pgai_agent_kanban.cm.close_marker campaign-content "$marker")" || return 0
  [[ -n "$content" ]] || return 0
  until="$(_cm_release_campaign_spend_parse_until <(printf '%s\n' "$content"))" || return 0
  semver_gte "$ACTIVE_RC" "$until" || return 0
  cm_release_record_missing "$RELEASE_STATE" "Campaign Spend Event" \
    "Trigger: DEFER-LOW-BUGS campaign spend at ship of ${ACTIVE_RC}" >/dev/null || return 0
  printf '%s\n' "$content" > "$campaign"
  echo "[cm-release] Campaign spend: restored ${campaign} from the close marker (the interrupted run removed it before recording its spend)."
  return 0
}

# _cm_release_resume_inbox_entry <error_key> <message> <remedy> <marker>
# One open operator inbox entry for the guard's stop (write_entry --once); a
# write that fails is one WARNING naming the command, never another exit.
_cm_release_resume_inbox_entry() {
  local key="$1" message="$2" remedy="$3" marker="$4"
  local root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
  local inbox_list
  inbox_list="$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${PROJECT_NAME:-}") list"
  local -a args=(write_entry --kanban-root "$root" --project "${PROJECT_NAME:-}" --source "rc:${ACTIVE_RC}"
    --question "${ACTIVE_RC} is tagged ${RELEASE_TAG}, but its close stopped before Step 12 (error ${key}): ${message} Close marker: ${marker}. Clear the stale Active RC and finish the close?"
    --meanwhile "scripts/cm/release.sh exited 1 without writing release-state.md or a HALT file. The close marker ${marker} keeps the post-tag steps that finished, so the next run of the release runs only the rest."
    --how-to-answer "Remedy: ${remedy}"$'\n'"List this entry with \`${inbox_list}\` and close it with the same script's close command."
    --once)
  local out="" rc=0 entry=""
  out="$(pp_run_ops pgai_agent_kanban.overwatch.inbox "${args[@]}" 2>&1)" || rc=$?
  [[ $rc -eq 0 && "$out" =~ (INBOX-[0-9]+) ]] && entry="${BASH_REMATCH[1]}"
  if [[ -n "$entry" ]]; then
    echo "[cm-release] Operator inbox: ${entry} records this stop (${key})." >&2
  else
    echo "[cm-release] WARNING: the operator inbox entry for this stop (${key}) could not be written (exit ${rc}: ${out//$'\n'/ }); the stop above stands unchanged. Write it by hand: $(printf '%q' "${root}/scripts/lib/pp_run_ops.sh") pgai_agent_kanban.overwatch.inbox $(printf '%q ' "${args[@]}")" >&2
  fi
  return 0
}

# cm_release_close_active_rc_guard <marker> -- entry point (see header doc above).
cm_release_close_active_rc_guard() {
  local marker="$1" active=""
  # An unreadable release-state.md is left to Step 12's own write, which HALTs on it.
  active="$(read_field "Active RC")" || return 0
  [[ "$active" == "none" || "$active" == "$ACTIVE_RC" ]] && return 0
  local msg remedy
  msg="${RELEASE_STATE} names ${active} as the Active RC, not ${ACTIVE_RC} or none; Step 12 would replace it with none, so the close stops before writing release-state.md. If ${active} is not open (no ${_RELEASE_PREFIX}rc/${active} branch), clear the field and run the release again; if it is, finish or cancel ${active} first."
  remedy="python3 $(printf '%q' "${KANBAN_ROOT}/pgai_agent_kanban/cm/write_rc_state.py") release-state $(printf '%q' "$RELEASE_STATE") --active-rc none --rc-opened-at none --rc-opened-by-task none && $(printf '%q' "${KANBAN_ROOT}/scripts/cm/release.sh") --project $(printf '%q' "$PROJECT_NAME")"
  echo "" >&2
  echo "[cm-release] ${ACTIVE_RC} is tagged (${RELEASE_TAG}); its close is unfinished (close marker ${marker})." >&2
  # The stderr-only formatter: on this stop the inbox entry is the one file written.
  pgai_format_error_contract "cm-release.close-active-rc-mismatch" "$msg" "$remedy" >&2
  echo "" >&2
  _cm_release_resume_inbox_entry "cm-release.close-active-rc-mismatch" "$msg" "$remedy" "$marker"
  # BLOCK-WORTHY: writing Active RC none over another version's record would
  # erase that RC's state -- an invariant, not a guess to paper over.
  # CENSUS-ANCHOR: release-resume-active-rc-mismatch-01
  exit 1
}

# cm_release_resume_tagged_rc -- entry point (see header doc above).
cm_release_resume_tagged_rc() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" || -z "${_CM_PROJECT_ROOT:-}" ]] && return 0
  pp_run_ops pgai_agent_kanban.cm.ignored_files set-aside --repo "$REPO_ROOT" --label "[cm-release]" "$RC_BRANCH" "$MAIN_BRANCH" || true
  local tag
  tag="$(_cm_release_resume_tag_at_main "$ACTIVE_RC")" || return 0
  declare -F _cm_release_prior_squash_commit >/dev/null 2>&1 || return 0
  [[ -n "$(_cm_release_prior_squash_commit)" ]] || return 0
  # The tag and the tree decide; a tag ship-rc.sh made left no marker to resume from.
  [[ -f "${_CM_PROJECT_ROOT}/release-state/${ACTIVE_RC}.closing" ]] || { RELEASE_TAG="$tag"; cm_release_close_marker_write; }
  echo "[cm-release] ${ACTIVE_RC} is already tagged ${tag} at ${MAIN_BRANCH}'s head by an interrupted run, and ${RC_BRANCH} is unchanged since; checking out ${MAIN_BRANCH} to finish its close."
  git_step "git checkout ${MAIN_BRANCH}" git_checkout "$REPO_ROOT" --quiet "$MAIN_BRANCH"
  cm_release_resume_close
}

# cm_release_resume_close -- entry point (see header doc above).
cm_release_resume_close() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  _cm_release_resume_report_stranded
  local _rs_marker _rs_version _rs_tag
  _rs_marker="$(_cm_release_resume_find_marker)" || return 0
  _rs_version="$(basename "$_rs_marker" .closing)"
  _rs_tag="$(_cm_release_resume_tag_at_main "$_rs_version")" || return 0

  local _rs_state="" _rs_steps="" _rs_rc=0
  local -a _rs_finished=()
  _rs_state="$(pp_run_ops pgai_agent_kanban.cm.close_marker shell "$_rs_marker")" || _rs_rc=$?
  [[ $_rs_rc -ne 0 ]] || _rs_steps="$(pp_run_ops pgai_agent_kanban.cm.close_marker finished-steps "$_rs_marker")" \
    || _rs_rc=$?
  [[ -z "$_rs_steps" ]] || mapfile -t _rs_finished <<< "$_rs_steps"
  if [[ $_rs_rc -ne 0 ]]; then
    echo "[cm-release] WARNING: the close marker ${_rs_marker} could not be read (exit ${_rs_rc}), so the close of ${_rs_version} is not resumed from it." >&2
    return 0
  fi

  ACTIVE_RC="$_rs_version"
  RC_BRANCH="${_RELEASE_PREFIX}rc/${_rs_version}"
  RELEASE_TAG="$_rs_tag"
  cm_release_close_active_rc_guard "$_rs_marker"

  echo "[cm-release] resuming the close of ${ACTIVE_RC}"
  eval "$_rs_state"
  [[ " ${_rs_finished[*]} " == *" campaign-spend "* ]] || _cm_release_resume_campaign_file "$_rs_marker"
  local _rs_remote
  _rs_remote="$(pp_git_remote_name --quiet "$PROJECT_NAME")" || _rs_remote="<invalid git_remote_name>"
  cm_release_close "$_rs_remote" _cm_release_resume_post_tag_hook ${_rs_finished[@]+"${_rs_finished[@]}"}
}
