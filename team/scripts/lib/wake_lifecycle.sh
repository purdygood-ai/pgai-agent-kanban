#!/usr/bin/env bash
# team/scripts/lib/wake_lifecycle.sh
#
# Wake task-completion-lifecycle stage: the post-exit WORKING handler, the CODER/WRITER completion
# gate, and the finalize=report intake-closure machinery (per-task closure plus the per-wake sweep
# that heals stranded items). Extracted from team/scripts/lib/wake_common.sh's former inline body so
# wake_common.sh's own remaining code stays a thinner shell over sourced lib stages.
# Behavior-preserving: no stdout/stderr line, exit code, state-transition semantics, or on-disk file
# content changes as a result of this file existing — it is one stage split out of a larger driver
# so each stays a focused, independently testable unit.
#
# Public entry point
# -------------------
#   coder_writer_completion_gate <task_id> <task_status> <subagent>
#                                 <feature_branch> <source_branch>
#                                 <worktree_path>
#       Mechanical completion gate for CODER/WRITER DONE-claims: verifies
#       the feature branch is merged into its target, the worktree is
#       clean, and the feature branch's own commits carry no empty
#       non-merge commit, BEFORE the DONE transition is accepted anywhere
#       else in wake reconciliation. Called by wd_finalize_task
#       (wake_driver_finalize.sh) immediately after final_state is read from
#       the task's status.md, and by the reconcile sweep for a DONE task its
#       wake never finalized (wake_reconcile_sweeps.sh). Censused refusal site (AGENT-RESOLVABLE class;
#       docs/blocking-site-census.md rows 6-7, plus the
#       completion-gate-empty-commit-01 inventory entry for check 3) —
#       classification, dual-channel emissions (pgai_format_error_contract),
#       and refusal/pass narration carried verbatim by this move.
#
# Other functions in this file — handle_working_after_exit,
# close_intake_on_finalize_report, sweep_running_intake_census — are shared
# primitives, not private helpers of coder_writer_completion_gate alone.
# Both wake provider scripts call all of them directly at their own points
# in the task lifecycle:
#   handle_working_after_exit        — provider-neutral WORKING-after-exit
#                                       classifier (and, in agent-block mode,
#                                       the transient check of an agent's
#                                       own catch-all block); the sole writer
#                                       of the durable ## Transient Retry record.
#   close_intake_on_finalize_report  — closure-parity helper for
#                                       finalize=report (testing-only)
#                                       workflows, invoked once a task's
#                                       sibling census goes fully terminal.
#   sweep_running_intake_census      — per-wake self-healing pass that heals
#                                       stranded "## Status: running" intake
#                                       items via the same census logic.
# Defined at source time, available as soon as this file is sourced.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's functions are called)
# -----------------------------------------------------------------------
#   wake_bootstrap.sh    — log(), KANBAN_ROOT, ACTIVE_PROVIDER.
#   wake_task_state.sh   — set_state, set_block, normalize_status_file,
#                          wake_queue_write.
#   wake_task_transition.sh — transition_task_state (handle_working_after_exit).
#   Sourced transitively by wake_bootstrap.sh:
#     overwatch_protocol.sh — transient_retry_limit/_field/_write and
#                          zero_progress_advance_or_escalate (a separate
#                          counter shared with reconcile_stale_active).
#     error_contract.sh  — pgai_format_error_contract.
#     workflow.sh        — wf_load_plugin, WF_MANIFEST_FINALIZE.
#     pp_run_ops.sh      — pp_run_ops (intake census and closure, the
#                          signature clip).
#     provider_signatures.sh — provider_signature_is / _pattern, the transient
#                          detection (loaded by overwatch_load_module_runner).
#     block_record.sh    — each BLOCKED write also records ## Block Record
#                          (transient_api_error, gate_merge_not_found,
#                          gate_merge_evidence_not_found, gate_dirty_worktree,
#                          gate_empty_commit); a refused write only logs.
#   md_field.sh          — read_md_field, every ## section read here (task README ## Inputs,
#                          requirement ## Status and ## Workflow Type; the census reads its own);
#                          loaded by wake_task_state.sh's task-id gate, and self-sourced below, from
#                          this file's directory (path_builtins.sh), when the caller has not.
#   wake_worktree_dirty.sh — wake_worktree_dirty_into (the cleanliness check); self-sourced below.
#
# python3 must be on PATH (the section reader and the lints run as Python).
# Sourced by wake_common.sh immediately after wake_task_state.sh.

[[ "${BASH_SOURCE[0]}" == */* ]] && _WAKE_LIFECYCLE_LIB_DIR="${BASH_SOURCE[0]%/*}" || _WAKE_LIFECYCLE_LIB_DIR="."
source "${_WAKE_LIFECYCLE_LIB_DIR}/path_builtins.sh"
path_dirname_into _WAKE_LIFECYCLE_LIB_DIR "${BASH_SOURCE[0]}"
# shellcheck source=md_field.sh
declare -F read_md_field >/dev/null || source "${_WAKE_LIFECYCLE_LIB_DIR}/md_field.sh"
# shellcheck source=wake_agent_block_scan.sh
declare -F agent_block_provider_lines >/dev/null || source "${_WAKE_LIFECYCLE_LIB_DIR}/wake_agent_block_scan.sh"
# shellcheck source=wake_provider_refusal.sh
declare -F wake_provider_refusal_settle >/dev/null || source "${_WAKE_LIFECYCLE_LIB_DIR}/wake_provider_refusal.sh"
# shellcheck source=wake_worktree_dirty.sh
declare -F wake_worktree_dirty_into >/dev/null || source "${_WAKE_LIFECYCLE_LIB_DIR}/wake_worktree_dirty.sh"

# ---------------------------------------------------------------------------
# handle_working_after_exit <task_id> <task_status> <log_file> <agent_exit> [agent-block]
#
# Provider-neutral WORKING-after-exit handler.  Called by both claude.sh and
# codex.sh when a task is still in WORKING state after the agent process exits.
# With a fifth argument "agent-block" it checks a task its agent left BLOCKED
# with reason_code agent_unclassified (wake_agent_block_scan.sh): a transient
# tail takes step 2 below and also rewrites the Block Record; without one it
# changes nothing, prints nothing and returns 1 (step 3 never runs).
#
# This is the ONE controller that classifies and records transient
# retry state: it is the sole writer of the durable ## Transient Retry record
# (via transient_retry_write, overwatch_protocol.sh). recheck_blocked_tasks
# below, and OVERWATCH's check-transient-api-error.sh, only ever READ this
# record — neither maintains its own counter or ceiling.
#
# Behaviour:
#   1. Class the provider's own error lines in the tail of <log_file>
#      (agent_block_provider_lines, wake_agent_block_scan.sh) against the
#      provider-error signature table (config/provider-error-signatures.txt,
#      via provider_signatures.sh). Only a transient class retries; billing
#      (insufficient_quota and the like) and refusal signatures never do, and
#      a billing or refusal provider line outranks a transient one beside it.
#      The agent's closing text is in the same log and is never classed, in
#      either direction: its prose ("429 passed", a file named rate_limit.sh)
#      is never a provider error, and a refusal or billing word in it ("403
#      Forbidden", "quota exceeded") never stops a provider 5xx retrying.
#   2. If a transient signature is found, read the previous retry_count from the
#      durable ## Transient Retry record (never from ## Blocked Reason prose —
#      that section is promotion-erased and human-narrative-only), increment
#      it, write the updated record, and:
#        - If retry_count is still BELOW the ceiling (transient_retry_limit):
#          BLOCKED + Needs Human=no
#        - If retry_count has REACHED the ceiling: BLOCKED + Needs Human=yes
#          (escalate; exactly-at-cap is never left in limbo)
#   3. If no transient signature, the task made zero observable progress this
#      cycle (state never left WORKING, and no other classification explains
#      why) — this is the SAME zero-progress concept reconcile_stale_active
#      guards in wake_reconcile_sweeps.sh, and it is counted in the SAME durable
#      ## Zero Progress record (zero_progress_field/_record/_cap,
#      overwatch_protocol.sh; see that file's header for why this is a
#      separate counter from ## Transient Retry above). Below the
#      zero-progress cap: BACKLOG (retry on the next wake). At the cap:
#      BLOCKED + Needs Human=yes.
#   4. Normalizes the status file and prints the resulting final_state
#      (BLOCKED or BACKLOG) to stdout.
# Before step 2, a WORKING exit's provider lines go to wake_provider_refusal_settle (wake_provider_refusal.sh):
# an auth, forbidden or model_not_found refusal is noticed to the operator; steps 2-4 run unchanged either way.
#
# The retry-count logic lives here exactly once and the signatures live in the
# table; the two wake scripts' local log() calls may note the outcome, but
# neither script re-implements the detection substrate.
# ---------------------------------------------------------------------------
handle_working_after_exit() {
  local task_id="${1:-}"
  local task_status="${2:-}"
  local log_file="${3:-}"
  local agent_exit="${4:-}"
  local _origin="${5:-working}" _left="left in WORKING"
  [[ "$_origin" == "agent-block" ]] && _left="blocked by its agent as agent_unclassified"

  local _transient_cap
  _transient_cap="$(transient_retry_limit)"
  local _transient_matched=false
  local _transient_sig=""
  # Default final_state: every branch below is a refusal-to-complete of one
  # shape or another. Only the zero-progress below-cap branch downgrades
  # this to BACKLOG (a retryable reset rather than a human escalation).
  local _result_state="BLOCKED"

  # --- Transient API error detection ---
  # The provider's own error lines in this task's tail of the batch log
  # (agent_dispatch_log_tail, agent_block_provider_lines) are classed
  # against the provider-error signature table through provider_signatures.sh
  # (its header, and the table's, say what each class means); the agent's
  # text in the log is never classed. Only provider lines whose class is
  # transient take the retry path below: a billing or refusal provider line
  # outranks a 5xx beside it. A table that cannot be read is logged, and the
  # tail is treated as carrying no transient signature.
  if [[ -f "$log_file" ]]; then
    local _tail_lines _class_rc=0
    _tail_lines="$(agent_block_provider_lines "$(agent_dispatch_log_tail "$(dirname "$task_status")" "$log_file")")"
    overwatch_load_module_runner || true  # the signature reader; pp_run_ops: clip counts characters, cut -c bytes
    provider_signature_is transient "$_tail_lines" || _class_rc=$?
    if [[ "$_class_rc" -eq 0 ]]; then
      _transient_matched=true
      # Here-string, not echo piped into grep (see provider_signatures.sh).
      _transient_sig="$(grep -iEo "$(provider_signature_pattern transient --extract)" <<< "$_tail_lines" \
        | tail -1 | pp_run_ops pgai_agent_kanban.task_status clip --chars 80 || true)"
      [[ -z "$_transient_sig" ]] && _transient_sig="transient provider error"
    elif [[ "$_class_rc" -ne 1 ]]; then
      log "task ${task_id} WARNING: provider-error signature reader failed (exit ${_class_rc}); transient detection skipped (stderr names the cause)"
    fi
  fi

  [[ "$_origin" != "working" ]] || ! declare -F wake_provider_refusal_settle >/dev/null \
    || wake_provider_refusal_settle "$task_id" "$task_status" "$log_file" >/dev/null || true

  if [[ "$_transient_matched" == "true" ]]; then
    # Read the previous retry_count from the durable ## Transient Retry record
    # — NOT from ## Blocked Reason prose. The record is the ONE authoritative
    # count and survives BACKLOG promotion; Blocked Reason is reset to "none"
    # by promote_blocked_to_backlog and must never be relied on for state.
    local _retry_count
    _retry_count="$(transient_retry_field "$task_status" "retry_count" "0")"
    [[ "$_retry_count" =~ ^[0-9]+$ ]] || _retry_count=0
    _retry_count=$(( _retry_count + 1 ))

    # Record the classification BEFORE branching so the durable record is
    # always up to date, regardless of which branch below fires.
    transient_retry_write "$task_status" "transient_api_error" "$_retry_count" \
      "$_transient_cap" "${ACTIVE_PROVIDER:-unknown}" "$_transient_sig"

    # Strictly-less-than the ceiling is the only
    # condition that leaves Needs Human=no. Exactly AT the ceiling escalates
    # immediately — there is no longer a limbo state where Needs Human=no but
    # retry_count has already reached the cap (recheck_blocked_tasks below
    # uses the identical "< ceiling" comparison against the same record, so
    # the two paths can never disagree).
    # NOTE: the "TRANSIENT API ERROR" prefix on ## Blocked Reason is preserved
    # verbatim (not reworded) because team/pgai_agent_kanban/dashboard/scan_attention.py's
    # _is_transient_blocked() does a case-insensitive startswith("TRANSIENT API
    # ERROR") check on this exact field to render the dashboard's TRANSIENT
    # section. The record (not this prose) is now the retry-count source of
    # truth, but the prefix itself remains a stable narrative marker.
    if [[ "$_retry_count" -lt "$_transient_cap" ]]; then
      log "task ${task_id} ${_left} after transient API error (${_transient_sig}); marking BLOCKED+TRANSIENT (retry ${_retry_count}/${_transient_cap})"
      transition_task_state "$task_id" "$task_status" "BLOCKED" \
        || log "task ${task_id} WARNING: atomic transition to BLOCKED failed; status.md/marker left as they were (no partial update)"
      set_block "$task_status" "Blocked Reason" "TRANSIENT API ERROR — ${_transient_sig} — safe to retry (retry ${_retry_count}/${_transient_cap}; see ## Transient Retry record); no human action required. See ${log_file}."
      set_block "$task_status" "Blockers" "TRANSIENT API ERROR (retry ${_retry_count}/${_transient_cap}): ${_transient_sig}. See ${log_file}."
      set_block "$task_status" "Needs Human" "no"
    else
      log "task ${task_id} ${_left} after transient API error (${_transient_sig}); retry cap reached (${_retry_count}/${_transient_cap}) — escalating to Needs Human=yes"
      transition_task_state "$task_id" "$task_status" "BLOCKED" \
        || log "task ${task_id} WARNING: atomic transition to BLOCKED failed; status.md/marker left as they were (no partial update)"
      set_block "$task_status" "Blocked Reason" "TRANSIENT API ERROR (retry cap ${_transient_cap} reached) — ${_transient_sig} — repeated transient failures; human investigation required (see ## Transient Retry record). Exit code: ${agent_exit}. See ${log_file}."
      set_block "$task_status" "Blockers" "TRANSIENT API ERROR (retry cap ${_transient_cap} reached): ${_transient_sig}. Exit code: ${agent_exit}. See ${log_file}."
      set_block "$task_status" "Needs Human" "yes"
    fi
    block_record_write "$task_status" transient_api_error "$(block_record_owner_role "$task_status" "${role:-}" "${SUBAGENT:-}")" "$(block_record_evidence --task-dir "$(dirname "$task_status")" --diag-log "$log_file")" || log "task ${task_id}: WARNING: Block Record not written"
    # Commits the interrupted session made are kept for the retry (wake_task_budget.sh).
    ! declare -F wd_record_branch_resume_if_committed >/dev/null || wd_record_branch_resume_if_committed "$task_id" "$task_status"
  elif [[ "$_origin" == "agent-block" ]]; then
    return 1  # no transient tail: the agent's own block stands as written
  else
    # Zero progress: state never left WORKING and no transient signature
    # explains why. Counted in the SAME durable ## Zero Progress record (and
    # the SAME reset-below-cap/escalate-at-cap mechanics)
    # reconcile_stale_active uses — see
    # overwatch_protocol.sh's zero_progress_advance_or_escalate. This is a
    # SEPARATE counter from ## Transient Retry above.
    _result_state="$(zero_progress_advance_or_escalate "$task_id" "$task_status" \
      "clean_exit_no_progress" \
      "agent exited without moving task state, exit code ${agent_exit}; see ${log_file}" \
      "wake.working-after-exit.zero-progress-cap")"
  fi

  normalize_status_file "$task_status"
  printf '%s\n' "$_result_state"
}

# ---------------------------------------------------------------------------
# coder_writer_completion_gate <task_id> <task_status> <subagent>
#                               <feature_branch> <source_branch> <worktree_path>
#
# Mechanical completion gate for CODER/WRITER DONE-claims. Called by
# wd_finalize_task (wake_driver_finalize.sh) immediately after final_state is
# read from the task's status.md, and by _sweep_gate_unfinalized_done
# (wake_reconcile_sweeps.sh) for a DONE task its wake never finalized,
# BEFORE the DONE transition is accepted anywhere else in
# wake reconciliation (mark_backlog, the on-BLOCK overwatch trigger, the
# task-notes copy, worktree teardown). Verifies the completion contract
# mechanically instead of trusting the agent's own done-claim:
#
#   1. Merge check — the task's feature branch must be merged into its
#      target (source/RC) branch. Checked via `git merge-base --is-ancestor`
#      when the feature branch ref still exists (the common "agent skipped
#      the merge" failure mode this gate exists to catch). When the ref is
#      already gone, the CODER/WRITER procedure's only deletion path is
#      `git branch -d` (never -D — see roles/CODER.md "Step 8"), which
#      refuses to delete a branch that is not already merged. A missing ref
#      is trusted as "merged" in either of two ways:
#        (a) the worktree's current HEAD is the expected source branch and no
#            commit its HEAD reflog holds is missing from that branch; or
#        (b) merge-evidence read from the source branch's own history,
#            independent of this worktree's HEAD state — either a merge
#            commit naming the feature branch appears in the source
#            branch's recent log (the `--no-ff` procedure in CODER.md/
#            WRITER.md always produces one), or this worktree's current
#            HEAD commit is itself an ancestor of the source branch.
#      (b) exists because git allows a branch checked out in only one
#      worktree at a time, so when a sibling task's worktree legitimately
#      holds the source/RC branch, this task's own merge --no-ff happens
#      in THAT sibling worktree, not here — this worktree merely detaches
#      so its feature-branch ref can be deleted, and its HEAD never
#      becomes the source branch even though the merge is real. Evidence
#      is read from the source branch itself (shared across every
#      worktree) so the verdict does not depend on which worktree
#      performed the merge.
#   2. Cleanliness check — the task worktree must have no uncommitted
#      changes at done-claim time (`git status --porcelain --untracked-files=normal`); an untracked
#      virtual environment is not counted and is named in one log line (wake_worktree_dirty_into).
#   3. Empty-commit check — the feature branch's own commits must contain
#      no empty non-merge commit (a stray `git commit --allow-empty`, or an
#      edit reverted to byte-identical content). Reuses
#      `lint_rc_empty_commits.py`'s `find_empty_commits` logic (never
#      reimplemented) over `<source_branch>^..<feature_branch>` — valid
#      only once the source branch's tip is confirmed, by SHA, to be this
#      task's own --no-ff merge (else skipped, narrated); reads its error key.
#
# All three checks are delivery checks — they confirm the work actually
# landed on the source branch, that nothing was left uncommitted, and that
# what landed is accounted for; that is the gate's whole job. The gate runs
# no comment-provenance lint: by gate time the merge has usually already
# landed and the feature branch is already deleted, so a wording-only
# finding would cost an operator a reword-and-reset for litter the
# TESTER-time path already catches — the gated runners' quality-class
# hygiene lint's provenance class (`lint_hygiene.py`, tree-wide, no
# diff-scope mode) scans every release and TESTER cites-or-files the
# low-severity bug.
#
# Scope: only CODER/WRITER subagents route through this gate (the call site
# in each wake provider script only invokes it for those two). Tasks with no
# worktree (workflow git_mode=none, e.g. the document workflow) pass
# trivially — there is nothing to verify. CM/TESTER/PM completion semantics
# are untouched; this function is never called for those roles.
#
# On refusal, rewrites task_status to BLOCKED with a prescriptive remedy
# naming both branches (merge failure) or the dirty paths (cleanliness
# failure), sets Needs Human=yes, and echoes "BLOCKED". On pass, the status
# file is untouched and the function echoes "DONE" — byte-identical to the
# final_state the caller already had, so a properly merged, clean
# completion adds zero friction to the golden path.
#
# Narration: every outcome (pass or any refusal) is logged as exactly one line via log(), after
# the one naming any virtual environment left out, so intermittent agent omissions become a visible pattern
# in the wake log. Each log() call here is redirected to /dev/null at the
# call site (log() tees to both LOG_FILE and its own stdout — the ONE
# legitimate way to keep the durable log write while keeping this
# function's own stdout clean for the caller's command substitution).
# ---------------------------------------------------------------------------
coder_writer_completion_gate() {
  local task_id="${1:-}"
  local task_status="${2:-}"
  local subagent="${3:-}"
  local feature_branch="${4:-}"
  local source_branch="${5:-}"
  local worktree_path="${6:-}"

  if [[ "$subagent" != "coder" && "$subagent" != "writer" ]]; then
    printf 'DONE\n'
    return 0
  fi

  if [[ -z "$worktree_path" || -z "$feature_branch" || -z "$source_branch" ]]; then
    log "completion gate: task ${task_id} has no git worktree/branch to verify (workflow git_mode=none) — pass trivially" >/dev/null
    printf 'DONE\n'
    return 0
  fi

  if [[ ! -d "$worktree_path" ]]; then
    log "completion gate: task ${task_id} WARNING: worktree ${worktree_path} not found at gate time — cannot verify; passing (best-effort; gate must run before worktree teardown)" >/dev/null
    printf 'DONE\n'
    return 0
  fi

  local kept_line="" # commits only a detached HEAD reaches go on the feature branch first (wake_worktree_dirty.sh)
  declare -F wake_worktree_keep_detached_commits >/dev/null && { wake_worktree_keep_detached_commits kept_line "$task_id" "$worktree_path" "$feature_branch" || true; }
  [[ -z "$kept_line" ]] || log "completion gate: task ${task_id}: ${kept_line}" >/dev/null
  # --- Merge check ---
  local merge_ok=false
  local feature_ref_exists=false
  local current_head=""
  local merge_evidence="" lost_commit=""
  if git -C "$worktree_path" rev-parse --verify --quiet "$feature_branch" >/dev/null 2>&1; then
    feature_ref_exists=true
    if git -C "$worktree_path" merge-base --is-ancestor "$feature_branch" "$source_branch" 2>/dev/null; then
      merge_ok=true
    fi
  else
    current_head="$(git -C "$worktree_path" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
    # The ref is gone: read merge evidence from the source branch's own history, which every
    # worktree of the repository shares whichever one performed the merge (git allows a branch
    # checked out in only one worktree, so the merge may legitimately have happened in a SIBLING
    # worktree that held the source/RC branch): a merge commit naming the feature branch.
    local _merge_log_hits _worktree_head_commit
    _merge_log_hits="$(git -C "$worktree_path" log --format=%s -50 "$source_branch" -- 2>/dev/null | grep -cF -- "$feature_branch" || true)"
    if [[ "${_merge_log_hits:-0}" -gt 0 ]]; then
      merge_ok=true
      merge_evidence="merge commit naming ${feature_branch} found in ${source_branch}'s recent history"
    elif [[ "$current_head" == "$source_branch" ]]; then
      # On the source branch with no merge commit naming the feature branch (a merge message that
      # does not name it, or nothing to merge): accepted unless a commit this worktree's HEAD was on
      # is missing from the source branch -- work deleted with its branch before any merge.
      lost_commit="$(git -C "$worktree_path" reflog --format=%H HEAD 2>/dev/null | git -C "$worktree_path" rev-list --stdin -n 1 "^${source_branch}" 2>/dev/null || true)"
      [[ -n "$lost_commit" ]] || merge_ok=true
    else
      _worktree_head_commit="$(git -C "$worktree_path" rev-parse --verify --quiet HEAD 2>/dev/null || true)"
      if [[ -n "$_worktree_head_commit" ]] && git -C "$worktree_path" merge-base --is-ancestor "$_worktree_head_commit" "$source_branch" 2>/dev/null; then
        merge_ok=true
        merge_evidence="worktree's current commit ${_worktree_head_commit} is an ancestor of ${source_branch}"
      fi
    fi
  fi

  if [[ "$merge_ok" != "true" ]]; then
    log "completion gate: task ${task_id} REFUSED — ${feature_branch} is not merged into ${source_branch}" >/dev/null
    if [[ "$feature_ref_exists" == "true" ]]; then
      set_block "$task_status" "Blockers" "$(pgai_format_error_contract \
        "wake.completion-gate.merge-not-found" \
        "The completion gate refused this DONE-claim because ${feature_branch} is not merged into ${source_branch} — the work is intact on the feature branch, but the merge step (CODER/WRITER PHASE 2 Step 7) never ran." \
        "Reset this task; on re-entry the agent merges and re-completes (or an operator can run: git checkout ${source_branch} && git merge --no-ff ${feature_branch}, then reset the task).")"
    else
      set_block "$task_status" "Blockers" "$(pgai_format_error_contract \
        "wake.completion-gate.merge-evidence-not-found" \
        "The completion gate refused this DONE-claim because ${feature_branch} no longer exists and $([[ -n "$lost_commit" ]] && echo "no merge commit in ${source_branch} names it, while commit ${lost_commit}, made in ${worktree_path}, is not in ${source_branch}" || echo "the worktree at ${worktree_path} is not on ${source_branch} (HEAD=${current_head:-detached})") — the merge cannot be confirmed." \
        "A human must inspect ${worktree_path} for the feature branch's work (check 'git reflog' / dangling commits if the branch was deleted without merging), then reset this task.")"
    fi
    set_state "$task_status" "BLOCKED"
    set_block "$task_status" "Needs Human" "yes"
    block_record_write "$task_status" "$([[ "$feature_ref_exists" == "true" ]] && echo gate_merge_not_found || echo gate_merge_evidence_not_found)" "$(block_record_owner_role "$task_status" "$subagent")" "$(block_record_evidence --worktree "$worktree_path" --branch "$feature_branch" --source "$source_branch" --diag-log "${LOG_FILE:-}")" || log "task ${task_id}: WARNING: Block Record not written" >/dev/null
    normalize_status_file "$task_status"
    printf 'BLOCKED\n'
    return 0
  fi

  # --- Cleanliness check ---
  local dirty_status venv_left_out
  wake_worktree_dirty_into dirty_status venv_left_out "$worktree_path"
  [[ -z "$venv_left_out" ]] || log "completion gate: task ${task_id} left untracked virtual environment(s) out of the cleanliness check: ${venv_left_out}" >/dev/null
  if [[ -n "$dirty_status" ]]; then
    local dirty_paths_oneline
    dirty_paths_oneline="$(printf '%s' "$dirty_status" | tr '\n' ';' | sed 's/;$//')"
    log "completion gate: task ${task_id} REFUSED — worktree ${worktree_path} has uncommitted changes" >/dev/null
    set_state "$task_status" "BLOCKED"
    set_block "$task_status" "Blockers" "$(pgai_format_error_contract \
      "wake.completion-gate.dirty-worktree" \
      "The completion gate refused this DONE-claim because the task worktree ${worktree_path} has uncommitted changes at done-claim time (dirty paths: ${dirty_paths_oneline})." \
      "Reset this task; on re-entry the agent commits or discards the changes and re-completes (or an operator can inspect ${worktree_path}, commit or discard, then reset the task). The worktree is retained (not torn down) so the dirty paths remain inspectable.")"
    set_block "$task_status" "Needs Human" "yes"
    block_record_write "$task_status" gate_dirty_worktree "$(block_record_owner_role "$task_status" "$subagent")" "$(block_record_evidence --worktree "$worktree_path" --branch "$feature_branch" --source "$source_branch" --diag-log "${LOG_FILE:-}")" || log "task ${task_id}: WARNING: Block Record not written" >/dev/null
    normalize_status_file "$task_status"
    printf 'BLOCKED\n'
    return 0
  fi

  # --- Empty-commit check ---
  # Attempted only when the feature ref still exists and source_branch's tip
  # is confirmed, by SHA, to be this task's own --no-ff merge (second parent
  # == feature tip): "<source_branch>^..<feature_branch>" is then a safe,
  # single-task range; otherwise it is skipped (narrated). The lint exits 0
  # on findings: a found commit is its "lint.rc-empty-commits" error key, and
  # a non-zero exit means the check could not run (passes best-effort).
  if [[ "$feature_ref_exists" == "true" ]]; then
    local _empty_check_feat_tip _empty_check_source_parent2
    _empty_check_feat_tip="$(git -C "$worktree_path" rev-parse --verify --quiet "$feature_branch" 2>/dev/null || true)"
    _empty_check_source_parent2="$(git -C "$worktree_path" rev-parse --verify --quiet "${source_branch}^2" 2>/dev/null || true)"
    if [[ -n "$_empty_check_feat_tip" && -n "$_empty_check_source_parent2" && "$_empty_check_source_parent2" == "$_empty_check_feat_tip" ]]; then
      local _empty_check_output=""
      local _empty_check_rc=0
      _empty_check_output="$(python3 "${REPO_TEAM_DIR}/lint_rc_empty_commits.py" \
        --repo "$worktree_path" \
        --range "${source_branch}^..${feature_branch}" 2>&1)" || _empty_check_rc=$?
      if [[ "$_empty_check_rc" -eq 0 && "$_empty_check_output" =~ error:[[:space:]]+lint\.rc-empty-commits ]]; then
        log "completion gate: task ${task_id} REFUSED — empty non-merge commit found on ${feature_branch}" >/dev/null
        set_state "$task_status" "BLOCKED"
        set_block "$task_status" "Blockers" "$(pgai_format_error_contract \
          "wake.completion-gate.empty-commit" \
          "The completion gate refused this DONE-claim because ${feature_branch} carries an empty non-merge commit -- a commit whose tree is byte-identical to its parent's, so no task work accounts for it. Detail: ${_empty_check_output}" \
          "Reset this task; on re-entry the agent inspects the commit(s) named in the Detail above by running 'git show --stat' on each sha, drops the empty one (an interactive rebase dropping just that commit, or an amend if it is the branch tip), commits the result, re-merges --no-ff into ${source_branch}, and re-completes.")"
        set_block "$task_status" "Needs Human" "yes"
        block_record_write "$task_status" gate_empty_commit "$(block_record_owner_role "$task_status" "$subagent")" "$(block_record_evidence --worktree "$worktree_path" --branch "$feature_branch" --source "$source_branch" --diag-log "${LOG_FILE:-}")" || log "task ${task_id}: WARNING: Block Record not written" >/dev/null
        normalize_status_file "$task_status"
        printf 'BLOCKED\n'
        # AGENT-RESOLVABLE (docs/blocking-site-census.md's
        # completion-gate-empty-commit-01 entry): drop the commit, re-merge, re-complete.
        # CENSUS-ANCHOR: completion-gate-empty-commit-01
        return 0
      elif [[ "$_empty_check_rc" -ne 0 ]]; then
        log "completion gate: task ${task_id} WARNING: empty-commit check could not run (lint_rc_empty_commits.py exit ${_empty_check_rc}: ${_empty_check_output}) -- passing best-effort" >/dev/null
      fi
    else
      log "completion gate: task ${task_id} empty-commit check skipped -- ${source_branch}'s tip is not confirmed as this task's own merge commit (best-effort only, not blocking)" >/dev/null
    fi
  fi

  if [[ -n "$merge_evidence" ]]; then
    log "completion gate: task ${task_id} PASS — ${feature_branch} merged into ${source_branch} via merge-evidence fallback (${merge_evidence}), worktree clean" >/dev/null
  else
    log "completion gate: task ${task_id} PASS — ${feature_branch} merged into ${source_branch}, worktree clean" >/dev/null
  fi
  printf 'DONE\n'
  return 0
}

# ---------------------------------------------------------------------------
# _intake_requirement_path <task_readme>
#
# Prints the first entry of <task_readme>'s ## Inputs that is an absolute
# .md path (one leading "-" and surrounding blanks dropped) and returns 0;
# returns 1 printing nothing when there is none, the section is absent, or
# the README cannot be read. The body ends at the next "##" line, "###"
# included.
# ---------------------------------------------------------------------------
_intake_requirement_path() {
  local body line
  body="$(read_md_field --end-at-subheading "$1" Inputs 2>/dev/null)" || return 1
  while IFS= read -r line; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    if [[ "$line" == -* ]]; then
      line="${line:1}"
      line="${line#"${line%%[![:space:]]*}"}"
    fi
    if [[ "$line" == /*.md ]]; then
      printf '%s\n' "$line"
      return 0
    fi
  done <<< "$body"
  return 1
}

# ---------------------------------------------------------------------------
# _intake_sibling_census <tasks_root> <req_path>
#
# The completion census over the task folders under <tasks_root> whose
# README ## Inputs cite <req_path>, compared after both paths are resolved
# the same way (pgai_agent_kanban.lib.intake_census, which states the rules):
# prints "ok:<count>" when every citing task is DONE or WONT-DO ("ok:0":
# none cites it), else "skip:<count> sibling(s), <n> non-terminal:
# <id>:<STATE>, ...". Returns the module's exit status.
# ---------------------------------------------------------------------------
_intake_sibling_census() {
  pp_run_ops pgai_agent_kanban.lib.intake_census sibling-census "$1" "$2"
}

# _intake_close_item <log_prefix> <project_root> <key>: close_item, logged.
_intake_close_item() {
  pp_run_ops pgai_agent_kanban.ops close_item "$2" "$3" done 2>&1 | \
    while IFS= read -r _line; do log "${1} ${_line}"; done
  return "${PIPESTATUS[0]}"
}

# ---------------------------------------------------------------------------
# close_intake_on_finalize_report
#   <task_id> <task_readme> <project_root> <tasks_root> <wf_manifest_finalize>
#   [<req_path_override>]
#
# Closure-parity helper for testing-only (finalize=report) workflows.
# Mirrors the CM intake-item closure that cm/release.sh Step 16b performs for
# release workflows via cm/promote_bundled_items.py.
#
# Root-cause evidence (observed 2026-07-14T14:04:10):
#   "finalize_mode:report not found in README constraints — skipping intake
#   closure (not a finalize=report terminal ticket)"
# The prior Guard 2 checked for a README marker that inject_simple_tester_task
# writes — but PM-authored one-ticket plans never carry it.  The fix replaces
# that marker check with a completion census: every sibling task that shares
# the same requirements path must be terminal before closure fires.  This is
# shape-blind (one-ticket, two-ticket, injected or PM-authored) and mirrors
# the same rule CM workflows implement implicitly (CM is positionally last).
#
# Parity with: cm/release.sh Step 16b + cm/promote_bundled_items.py.
#
# Behaviour:
#   1. Guard 1: <wf_manifest_finalize> must equal "report".  Any other value
#      (tag, publish, …) exits immediately — no-op for release/document paths.
#   2. Requirements path: when <req_path_override> (6th arg) is non-empty it is
#      used directly, bypassing README extraction.  Otherwise the first
#      absolute-path entry in <task_readme>'s ## Inputs section is used
#      (requirements file prepended by create_task_folder).
#   3. Completion census: scan ALL task folders under <tasks_root> whose
#      README ## Inputs cite the same requirements path (compared resolved,
#      so a symlinked root's spelling matches).  No citing task at all is not
#      "all terminal": the item stays running.  Terminal states are
#      exactly {DONE, WONT-DO}; all others (WORKING, BACKLOG, WAITING,
#      BLOCKED) are non-terminal.  If every sibling is terminal and one outside
#      ## Role PM is DONE, close.  Else log the census line (open siblings, or
#      for no work done the reset.sh/close.sh fixes) and skip.  A BLOCKED
#      sibling is non-terminal and prevents closure via the census, so no
#      separate BLOCKED-only pass is needed.
#   4. Closure: ops close_item <project_root> <requirements basename> done,
#      run through wake_queue_write, which holds the repo lock for the write.
#
# Returns 0 on success (closure fired or legitimately skipped).
# Never fails the caller — all internal error paths return 0.
# ---------------------------------------------------------------------------
close_intake_on_finalize_report() {
  local _task_id="${1:-}"
  local _task_readme="${2:-}"
  local _project_root="${3:-}"
  local _tasks_root="${4:-}"
  local _wf_finalize="${5:-}"
  local _req_path_override="${6:-}"

  # Narration prefix: when called from sweep_running_intake_census (_task_id=="sweep"),
  # use "sweep-census:" so all sweep-mode helper lines share one grep-able prefix.
  # Non-sweep callers keep the "task <id>: close_intake_on_finalize_report:" form.
  local _log_pfx
  if [[ "${_task_id}" == "sweep" ]]; then
    _log_pfx="sweep-census:"
  else
    _log_pfx="task ${_task_id}: close_intake_on_finalize_report:"
  fi

  # Guard 1: finalize capability must be "report".
  # All other values (tag, publish, none) skip this block entirely so that
  # release workflows and document workflows are byte-identical to their prior
  # behaviour.
  if [[ "$_wf_finalize" != "report" ]]; then
    return 0
  fi

  # Resolve the requirements file path.
  # When a path override is provided (sweep call site), use it directly.
  # Otherwise extract the first absolute path from the task README ## Inputs
  # (create_task_folder always prepends the requirements path as the first
  # entry when one is present).
  local _req_path=""
  if [[ -n "$_req_path_override" ]]; then
    _req_path="$_req_path_override"
  else
    _req_path="$(_intake_requirement_path "$_task_readme")" || true
  fi

  if [[ -z "$_req_path" ]]; then
    log "${_log_pfx} could not extract requirements path from README ## Inputs — skipping intake closure"
    return 0
  fi

  if [[ ! -f "$_req_path" ]]; then
    log "${_log_pfx} requirements file not found at ${_req_path} — skipping intake closure"
    return 0
  fi

  log "${_log_pfx} requirements file identified: ${_req_path}"

  # Completion census: scan ALL task folders under tasks_root whose README
  # ## Inputs cite the same requirements path.  Closure fires only when every
  # sibling (current task included, called post-transition as DONE) is
  # terminal.  Terminal states: DONE, WONT-DO.  Non-terminal: everything else
  # (WORKING, BACKLOG, WAITING, BLOCKED).  Prior-run corpses in WONT-DO are
  # terminal and do not prevent closure.
  local _census_result=""
  if [[ -d "$_tasks_root" ]]; then
    _census_result="$(_intake_sibling_census "$_tasks_root" "$_req_path")" || true
  fi

  # Parse census result: "ok:N" means all siblings are terminal; "skip:..." means not.
  if [[ "$_census_result" == "ok:0" ]]; then
    log "${_log_pfx} no task cites ${_req_path} — item stays running; skipping intake closure"
    return 0
  fi
  if [[ -z "$_census_result" || "$_census_result" == skip:* ]]; then
    local _census_detail="${_census_result#skip:}"
    log "${_log_pfx} census incomplete — skipping intake closure (${_census_detail:-tasks_root not found or unreadable})"
    return 0
  fi

  # All siblings are terminal: close the item, keyed by its basename less .md.
  local _req_key
  _req_key="$(basename "$_req_path" .md)"

  log "${_log_pfx} closing intake item '${_req_key}' (finalize=report terminal ticket complete; parity with CM Step 16b)"
  local _close_exit=0
  wake_queue_write none "intake item '${_req_key}' closure" \
    _intake_close_item "$_log_pfx" "$_project_root" "$_req_key" || _close_exit=$?
  [[ $_close_exit -ne 75 ]] || return 0  # not written: the repo lock was unavailable

  if [[ $_close_exit -eq 0 ]]; then
    log "${_log_pfx} intake item '${_req_key}' closed done"
  elif [[ $_close_exit -eq 2 ]]; then
    log "${_log_pfx} WARNING: ambiguous key '${_req_key}' — could not uniquely identify intake item; item left at running"
  elif [[ $_close_exit -eq 3 ]]; then
    log "${_log_pfx} WARNING: intake item '${_req_key}' not found — nothing to close"
  else
    log "${_log_pfx} WARNING: close_item exited ${_close_exit} for '${_req_key}'; item may not have been closed"
  fi

  return 0
}

# ---------------------------------------------------------------------------
# sweep_running_intake_census
#
# Per-wake self-healing pass: close stranded intake items whose sibling tasks
# all reached a terminal state but whose own ## Status is still "running".
# Called from the per-wake re-check sweep (alongside recheck_waiting_tasks and
# recheck_blocked_tasks) so that items whose closing moment was missed by a
# crash, restart, or clock-racing tick are healed on the next wake.
#
# Context: runs inside run_project_chain after pp_load_config, so the
# following shell variables are available:
#   _CURRENT_PROJECT — the project currently being processed
#   PGAI_PROJECT_ROOT — the project root directory
#   TASKS_ROOT — tasks/ directory for this project
#
# Resolution: workflow type and finalize capability are resolved PER ITEM from
# each requirements doc's "## Workflow Type" field, never gated on project.cfg,
# so a cfg without workflow_type or a project of mixed types is handled per item.
#
# Plugin cache: wf_load_plugin runs at most once per distinct workflow type per
# wake; an associative array keyed by type memoises the finalize value.
#
# Narration: every item-level outcome is logged at the standard log level, so
# a wake with running items logs at least one sweep-census line.
#
# Prefilter (one program): one awk over requirements/*.md lists, in glob
# order, each file with a line inside a section whose "##" heading names
# Status that could carry a running value -- the word after nothing but
# non-alphanumerics (the reader strips whitespace, Unicode included), or on the
# heading line itself (an inline value); any case, and a two-byte letter allowed
# where bash lowercases U+0130 to "i". It may over-select (a code fence that
# leaves the section open), never miss: Python (read_md_field) starts only for those files.
#
# For each running intake item where finalize=report the existing
# close_intake_on_finalize_report census logic runs: all sibling tasks must
# be terminal (DONE or WONT-DO) before the item is flipped to done.
#
# Returns 0 always (never blocks the caller).
# ---------------------------------------------------------------------------
sweep_running_intake_census() {
  # Guard: find the requirements directory for this project.
  # pp_requirements_dir echoes "<project_root>/requirements".
  local _swc_req_dir=""
  _swc_req_dir="$(pp_requirements_dir "${_CURRENT_PROJECT:-}" 2>/dev/null || true)"
  if [[ -z "$_swc_req_dir" || ! -d "$_swc_req_dir" ]]; then
    log "sweep-census: project ${_CURRENT_PROJECT:-}: skipped — no requirements directory"
    return 0
  fi

  # Per-wake plugin cache: declare -A in local scope.
  # Keys are workflow type strings; values are the resolved finalize capability.
  # "LOAD_FAILED" is stored when wf_load_plugin returns non-zero so the
  # failure is cached and not retried for subsequent items of the same type.
  declare -A _swc_finalize_cache

  local _swc_found_running=false _swc_req_file _swc_candidates=()
  mapfile -d '' -t _swc_candidates < <(LC_ALL=C awk 'FNR == 1 { s = 0 } /^[ \t]*##/ { s = /[Ss][Tt][Aa][Tt][Uu][Ss]/ }
    s && /^[^[:alnum:]]*[Rr][Uu][Nn][Nn]..?[Nn][Gg]|##.*[Rr][Uu][Nn][Nn]..?[Nn][Gg]/ { printf "%s%c", FILENAME, 0; nextfile }' \
    "$_swc_req_dir"/*.md 2>/dev/null)
  for _swc_req_file in "${_swc_candidates[@]}"; do
    [[ -f "$_swc_req_file" ]] || continue

    # Read ## Status from the requirements doc; a "##" line inside a closed
    # fenced code block is a sample, not a heading (an unclosed fence hides nothing).
    local _swc_status=""
    _swc_status="$(read_md_field --closed-fences --end-at-subheading "$_swc_req_file" Status 2>/dev/null)" || _swc_status=""
    read -r _swc_status _ <<< "$_swc_status"
    _swc_status="${_swc_status,,}"

    [[ "$_swc_status" == "running" ]] || continue

    _swc_found_running=true

    # The materializer's rule: first word, lower case, no backticks or asterisks; blank/none is release.
    local _swc_item_wf_type=""
    _swc_item_wf_type="$(read_md_field --closed-fences --free-spacing --end-at-subheading \
      "$_swc_req_file" "Workflow Type" 2>/dev/null)" || _swc_item_wf_type=""
    read -r _swc_item_wf_type _ <<< "$_swc_item_wf_type"
    _swc_item_wf_type="${_swc_item_wf_type#"${_swc_item_wf_type%%[!\`*]*}"}"
    _swc_item_wf_type="${_swc_item_wf_type%"${_swc_item_wf_type##*[!\`*]}"}"
    _swc_item_wf_type="${_swc_item_wf_type,,}"
    [[ -n "$_swc_item_wf_type" && "$_swc_item_wf_type" != none ]] || _swc_item_wf_type="release"

    # Finalize, cached per type: "+set" expands the text once (-v would run it); "-x" is no loader option.
    local _swc_item_finalize=""
    if [[ -n "${_swc_finalize_cache[$_swc_item_wf_type]+set}" ]]; then
      _swc_item_finalize="${_swc_finalize_cache[$_swc_item_wf_type]}"
    else
      local _swc_plugin_exit=0
      set +e
      [[ "$_swc_item_wf_type" != -* ]] && wf_load_plugin "${_swc_item_wf_type}" 2>/dev/null
      _swc_plugin_exit=$?
      set -e
      if [[ $_swc_plugin_exit -eq 0 ]]; then
        _swc_item_finalize="${WF_MANIFEST_FINALIZE:-}"
      else
        _swc_item_finalize="LOAD_FAILED"
      fi
      _swc_finalize_cache["$_swc_item_wf_type"]="$_swc_item_finalize"
    fi

    if [[ "$_swc_item_finalize" == "LOAD_FAILED" ]]; then
      log "sweep-census: skipped — ${_swc_req_file}: workflow type '${_swc_item_wf_type}' plugin failed to load"
      continue
    fi

    if [[ "$_swc_item_finalize" != "report" ]]; then
      log "sweep-census: skipped — ${_swc_req_file}: finalize=${_swc_item_finalize} — not report"
      continue
    fi

    log "sweep-census: project ${_CURRENT_PROJECT:-}: running intake item ${_swc_req_file}; attempting completion census"
    close_intake_on_finalize_report \
      "sweep" \
      "" \
      "${PGAI_PROJECT_ROOT:-}" \
      "${TASKS_ROOT:-}" \
      "report" \
      "$_swc_req_file"
  done

  if [[ "$_swc_found_running" == "false" ]]; then
    log "sweep-census: project ${_CURRENT_PROJECT:-}: no running intake items"
  fi

  return 0
}
