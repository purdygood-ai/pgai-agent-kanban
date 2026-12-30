#!/usr/bin/env bash
# team/scripts/lib/wake_reconcile_sweeps.sh
#
# The three once-per-wake, once-per-project reconciliation sweeps —
# reconcile_stale_active, reconcile_terminal_worktrees and
# reconcile_terminal_liveness_records — kept in their own stage file so
# wake_task_state.sh stays under the 800-line-per-file ceiling
# (team/scripts/lint_engine_size_dupe.py). All three are called from
# run_project_chain's three sweep points (wake_driver.sh) and share one
# dependency set (worktree.sh, project_paths.sh, the task-liveness
# primitives in wake_task_state.sh, and pp_run_ops for the queue scan).
#
# Public entry points
# --------------------
#   reconcile_stale_active
#       Walks every [A] marker in this agent's own queue file ($BACKLOG),
#       and every [B], [W] or [ ] marker whose task reads DONE or WONT-DO,
#       and brings each into line with its task's own ## State — status.md
#       is the single truth and the marker is derived from it. Decision
#       order, per entry:
#
#         1. Read ## State first. DONE or WONT-DO is the whole answer: the
#            marker is corrected to [x] (through transition_task_state, so
#            it is derived by the one shared write path) and liveness is
#            never consulted — a finished task cannot be "actively being
#            worked" whatever any process or record says. BLOCKED under [A]
#            is the agent's own answer too: only the marker is corrected, to
#            [B]; its Blockers, Needs Human and Block Record, its worktree
#            and branch and its zero-progress count are left as they are.
#            WAITING under [A] is handled the same way, corrected to [W].
#            A [B], [W] or [ ] entry never goes past this step.
#         2. Only for a non-terminal state (or a missing status.md) ask
#            task_liveness_verdict (wake_task_state.sh) about the pid its
#            dispatch recorded:
#              held        -> keep [A]; the agent is still running.
#              unparseable -> keep [A]; a record exists (or its path cannot
#                             be resolved) and this sweep cannot prove the
#                             process dead, so it never tears down a task
#                             whose own state says it is still working.
#              stale       -> orphaned: reset to BACKLOG through the
#                             zero-progress path (below).
#              absent      -> orphaned, same path as stale. A WORKING task
#                             under [A] with no liveness record at all is
#                             NOT kept: the record is written by
#                             provider_dispatch the moment the dispatch pid
#                             is known, inside the same lock-holding chain
#                             that wrote the [A], so by the time any sweep
#                             can observe the marker the record is on disk
#                             unless its write failed (a WARNING at
#                             dispatch time) or it was removed out of band.
#                             In both cases no process can be located, and
#                             one bounded reset — the zero-progress cap
#                             escalates to BLOCKED + Needs Human after
#                             repeated resets, and the next dispatch writes
#                             a fresh record — is preferred over a marker
#                             kept forever. The log line names the absent
#                             record so the decision is never silent.
#         3. An orphaned task has any worktree the interrupted attempt left
#            torn down first, its uncommitted changes saved in the task's
#            artifacts/block-evidence/ (kept when they cannot be), then goes through
#            zero_progress_advance_or_escalate: BACKLOG below the cap,
#            BLOCKED + Needs Human at it; one ended from outside
#            (task_liveness_stop_cause, wake_task_liveness_stop.sh) goes to
#            BACKLOG uncounted. Its feature branch is deleted
#            when every commit on it is reachable from another branch, a
#            tag or a remote-tracking ref. A branch holding commits nothing
#            else reaches (the reset path's test, ops
#            unmerged_branch_commits) is kept, one log line names its tip
#            and commit count, and resume mode branch is recorded
#            (wd_record_branch_resume) so the next dispatch attaches it at
#            that tip instead of re-creating it from the source branch.
#            A branch kept because that test itself failed also gets the
#            ops exit code and the tip appended to the task's ## Summary
#            (_sweep_note_unverified_kept_branch), so the next agent and
#            the operator read why it resumes on an unverified branch.
#
#   reconcile_terminal_worktrees
#       Companion sweep, keyed off status.md's own ## State (the SOT) rather
#       than the queue marker: tears down a registered worktree whose own
#       task already reached DONE or WONT-DO but whose finalize-stage
#       teardown was skipped by a lock-loss reverification, and in the same
#       pass corrects that task's [A] marker to [x] when the entry is in
#       this agent's own queue file. See its own header below for the full
#       contract (scope, safety, and why BLOCKED is deliberately left
#       alone). Called from the same three sweep points in wake_driver.sh,
#       immediately after reconcile_stale_active.
#
#   reconcile_terminal_liveness_records
#       Removes the dispatch-liveness record of each task in this project
#       whose own ## State is DONE or WONT-DO, once its agent is no longer
#       alive and its worktree is gone. Records of BACKLOG, WAITING, WORKING
#       and BLOCKED tasks are never removed. See its own header below.
#       Called immediately after reconcile_terminal_worktrees.
#
# All three sweeps answer "is the agent that owns this task still running?"
# through the shared task_liveness_verdict / task_liveness_is_alive
# predicates (wake_task_state.sh) rather than each carrying its own
# `pgrep -f "$task_id"` guard — see those functions' headers for why a
# command-line substring search answers a strictly larger,
# false-positive-prone question. Defined at source time, available as soon
# as this file is sourced.
#
# Dependencies (must already be sourced/defined by the caller before this
# file's functions are called)
# -----------------------------------------------------------------------
#   wake_bootstrap.sh    — BACKLOG, TASKS_ROOT globals, and log().
#   wake_task_state.sh   — mark_backlog, get_state, normalize_status_file,
#     _read_status_section, set_block_or_append,
#     task_liveness_record_path, task_liveness_record, task_liveness_verdict,
#     task_liveness_is_alive; sourced immediately before this file. It
#     also self-sources wake_task_id_gate.sh, which supplies
#     queue_has_open_entry, _narrate_malformed_queue_task_ids,
#     wake_queue_snapshot_scan (the [A] scan, from the pass's kept queue
#     snapshot, wake_queue_snapshot.sh) and md_field.sh's
#     read_md_fields, the terminal sweeps' one ## State read.
#   overwatch_protocol.sh — zero_progress_advance_or_escalate
#     (reconcile_stale_active's cap-aware reset-or-escalate — a separate
#     counter from ## Transient Retry, see that file's header; the
#     function owns its own transition_task_state / status render /
#     pgai_format_error_contract calls).
#   wake_task_transition.sh — transition_task_state, called directly by
#     _sweep_correct_marker (both sweeps' marker correction)
#     and via zero_progress_advance_or_escalate above as part of
#     reconcile_stale_active's reset/escalation path; sourced by
#     wake_common.sh immediately after wake_task_state.sh.
#   worktree.sh, project_paths.sh — pgai_worktree_path, pgai_worktree_base,
#     teardown_task_worktree, pp_prefix_branch (reconcile_stale_active's git
#     teardown and reconcile_terminal_worktrees' own sweep); sourced by the
#     calling wake script before run_project_chain invokes either function;
#     wake_worktree_save_uncommitted (wake_worktree_dirty.sh) saves first.
#   wd_pm_materialize_or_block (wake_pm_materialize.sh, via wake_driver.sh).
#   pp_run_ops (wake_bootstrap.sh) — the queue snapshot and the committed-work
#     test that decides whether an orphaned task's feature branch is kept.
#   wake_task_budget.sh — wd_record_branch_resume, the resume mode a kept
#     branch needs; wake_driver.sh sources it before run_project_chain.
#     Without it a kept branch is logged and no resume mode is recorded.
#
# python3 must be on PATH (reconcile_stale_active's pp_run_ops module calls).
# Sourced by wake_common.sh immediately after wake_task_state.sh.

declare -F task_liveness_stop_cause >/dev/null || source "${BASH_SOURCE[0]%/*}/wake_task_liveness_stop.sh"

# ---------------------------------------------------------------------------
# The finalize record: <task_dir>/logs/finalize.record
#
# Evidence that the wake's own finalize (wd_finalize_task,
# wake_driver_finalize.sh) handled the task's current dispatch. Written there
# once the queue marker has been derived from the final state -- so a DONE
# has already been through the CODER/WRITER completion gate -- and removed by
# wd_invoke_task (wake_driver_invoke.sh) before a new dispatch writes [A].
# Plain key=value lines: final_state, pid (the wake process that finalized)
# and finalized_at (UTC ISO-8601). Only its presence is read.
#
# The first two sweeps below read it for one decision. A task whose
# ## State reads DONE but that has no record reached DONE without the
# wake's finalize: the wake was stopped while the agent ran, or lost its
# repo lock before the queue write. Its done-claim never met the
# completion gate (or a PM task's plan step), so _sweep_gate_unfinalized_done
# runs that same check before the marker can become [x] or the worktree goes.
#
#   task_finalize_record_path <task_dir>     echo the record's path
#   task_finalize_record_write <task_dir> <final_state>
#   task_finalize_record_clear <task_dir>    0 once no record remains
#   task_finalize_record_present <task_dir>  0 when a record exists
# Each returns 1 on a blank <task_dir>; write/clear also on an I/O failure.
# ---------------------------------------------------------------------------
task_finalize_record_path() {
  [[ -n "${1:-}" ]] || return 1
  printf '%s/logs/finalize.record\n' "${1%/}"
}

task_finalize_record_write() {
  local path
  path="$(task_finalize_record_path "${1:-}")" || return 1
  mkdir -p "$(dirname "$path")" 2>/dev/null || return 1
  printf 'final_state=%s\npid=%s\nfinalized_at=%s\n' \
    "${2:-}" "$$" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$path" 2>/dev/null
}

task_finalize_record_clear() {
  local path
  path="$(task_finalize_record_path "${1:-}")" || return 1
  rm -f -- "$path" 2>/dev/null || true
  [[ ! -e "$path" ]]
}

task_finalize_record_present() {
  local path
  path="$(task_finalize_record_path "${1:-}")" || return 1
  [[ -f "$path" ]]
}

# ---------------------------------------------------------------------------
# _sweep_gate_unfinalized_done <task_id> <task_status> <prefix>
#
# Called by both sweeps for a task whose ## State reads DONE, before either
# renders [x] or tears the worktree down. Echoes DONE when a finalize record
# exists or the check below passes now, BLOCKED when it refused the claim
# (## State, ## Blockers and the Block Record are already written; the caller
# derives [B]). A PM task's plan step is run here (wd_pm_materialize_or_block,
# wake_pm_materialize.sh): a plan that became tasks keeps DONE, a refused or
# missing one blocks. Any other role meets coder_writer_completion_gate
# (wake_lifecycle.sh) with wd_finalize_task's six arguments: the role and
# source branch from the README, pp_prefix_branch, the existing worktree. The
# gate's own scope rules pass what it cannot verify; a task folder with no
# README.md passes the same way. Each outcome is one log line.
# ---------------------------------------------------------------------------
_sweep_gate_unfinalized_done() {
  local task_id="$1" task_status="$2" prefix="$3"
  local task_dir readme
  task_dir="$(dirname "$task_status")"
  readme="${task_dir}/README.md"

  if task_finalize_record_present "$task_dir"; then
    printf 'DONE\n'
    return 0
  fi
  if [[ ! -f "$readme" ]]; then
    log "${prefix}: ${task_id} is DONE with no finalize record and no README.md naming a role or branch; nothing for the completion gate to verify" >/dev/null
    printf 'DONE\n'
    return 0
  fi

  local role source_branch="" feature_branch="" worktree_path=""
  role="$(get_role_from_readme "$readme" 2>/dev/null || true)"
  if [[ "${role^^}" == "PM" ]]; then
    log "${prefix}: ${task_id} is DONE with no finalize record (its wake did not finalize this dispatch); running its plan step" >/dev/null
    wd_pm_materialize_or_block "$task_id" "$task_dir" "${task_dir}/artifacts" "$task_status" >/dev/null && printf 'DONE\n' || printf 'BLOCKED\n'
    return 0
  fi
  source_branch="$(get_source_branch_from_readme "$readme" 2>/dev/null || true)"
  feature_branch="$(pp_prefix_branch "${_CURRENT_PROJECT:-}" "feature/${task_id}" 2>/dev/null || true)"
  worktree_path="$(pgai_worktree_existing_path "$task_id" "${PP_dev_tree_path:-${PGAI_DEV_TREE_PATH:-}}" 2>/dev/null || true)"

  log "${prefix}: ${task_id} is DONE with no finalize record (its wake did not finalize this dispatch); running the completion gate before trusting the done-claim" >/dev/null
  local gated
  gated="$(coder_writer_completion_gate "$task_id" "$task_status" "${role,,}" \
    "$feature_branch" "$source_branch" "$worktree_path")"
  if [[ "$gated" == "BLOCKED" ]]; then
    log "${prefix}: ${task_id} completion gate refused the done-claim; ## State is now BLOCKED (see its ## Blockers)" >/dev/null
    printf 'BLOCKED\n'
    return 0
  fi
  printf 'DONE\n'
}

# ---------------------------------------------------------------------------
# _sweep_mark_gate_refused <task_id> <prefix>
#
# Derives the [B] marker for a task _sweep_gate_unfinalized_done just moved to
# BLOCKED. Only this agent's own queue file ($BACKLOG) is written; a task
# whose entry lives in another agent's queue keeps its status.md BLOCKED and
# has its marker corrected by that agent's own wake. Always returns 0.
# ---------------------------------------------------------------------------
_sweep_mark_gate_refused() {
  local task_id="$1" prefix="$2"
  if [[ -n "${BACKLOG:-}" && -f "${BACKLOG:-}" ]] && mark_backlog "$task_id" "B" 2>/dev/null; then
    log "${prefix}: ${task_id} marker set to [B] after its done-claim was refused (see its ## Blockers)"
  else
    log "${prefix}: ${task_id} has no entry in ${BACKLOG:-the queue file of this agent}; its BLOCKED marker is left to the owning agent's wake"
  fi
  return 0
}

# ---------------------------------------------------------------------------
# _sweep_queue_marker <task_id>
#
# Echoes the marker of <task_id>'s first line in this agent's own queue file
# ($BACKLOG): one character, " " for [ ] and for the [] alias. Liberal match:
# optional leading dash, any whitespace inside the brackets, the task id as a
# whole word. Returns 1 when there is no $BACKLOG or no line for the task.
# ---------------------------------------------------------------------------
_sweep_queue_marker() {
  local line re="^[[:space:]]*-?[[:space:]]*\\[[[:space:]]*([^][:space:]]?)[[:space:]]*\\][[:space:]]+${1}([[:space:]]|\$)"
  [[ -n "${BACKLOG:-}" && -f "${BACKLOG:-}" ]] || return 1
  line="$(grep -E -m1 "$re" "$BACKLOG" 2>/dev/null)" || return 1
  [[ "$line" =~ $re ]] || return 1
  printf '%s\n' "${BASH_REMATCH[1]:- }"
}

# ---------------------------------------------------------------------------
# _sweep_correct_marker <task_id> <task_status> <task_state> <prefix>
#
# Shared by both sweeps: rewrites the queue marker of a task whose own
# ## State reads DONE, WONT-DO, BLOCKED or WAITING to the [x], [B] or [W]
# that state renders as. Goes through transition_task_state — the same call the agent's
# own final transition and wake prep's marker normalization make — so the
# marker is derived from ## State by the one shared write path and never
# chosen here; ## State is re-written with its current value (a no-op on the
# state, which leaves every other section as it was; a BLOCKED with a remark
# after it, "BLOCKED: why", becomes the plain word and the log line keeps the
# remark) and normalize_status_file tidies the spacing that re-write leaves behind.
# Only this agent's own queue file ($BACKLOG) is examined: a task whose
# entry lives in another agent's queue is left for that agent's own sweep.
# <prefix> is the log-line prefix of the calling sweep.
#
# Returns 0 when a marker was corrected; 1 when there was nothing to correct
# (no $BACKLOG, no entry for this task in it, another state, or a marker
# that already renders the state); 2 when the transition refused — both
# surfaces left exactly as they were, per transition_task_state's own
# atomicity contract, with a WARNING log line.
# ---------------------------------------------------------------------------
_sweep_correct_marker() {
  local task_id="$1" task_status="$2" task_state="$3" prefix="$4" from to written=""
  case "$task_state" in
    DONE|WONT-DO) to="x" ;;
    BLOCKED) to="B" ;;
    WAITING) to="W" ;;
    *) return 1 ;;
  esac
  from="$(_sweep_queue_marker "$task_id")" || return 1
  [[ "$from" != "$to" ]] || return 1
  [[ "$task_state" != BLOCKED ]] || written="$(read_md_field --drop-comments "$task_status" State 2>/dev/null)" || written=""
  [[ "${written^^}" != BLOCKED ]] || written=""
  if transition_task_state "$task_id" "$task_status" "$task_state"; then
    normalize_status_file "$task_status"
    log "${prefix}: ${task_id} is ${task_state} in status.md${written:+ (it read \"${written//$'\n'/ }\")}; corrected marker [${from}] -> [${to}]"
    return 0
  fi
  log "${prefix}: ${task_id} WARNING: marker correction [${from}] -> [${to}] failed; status.md/marker left as they were (no partial update)"
  return 2
}

# _sweep_note_unverified_kept_branch <task_id> <task_status> <branch> <exit> <tip>
# Appends a wake note to the task's ## Summary (render --wake-note, written
# after the reset or escalation, so it follows the reset's own note) that
# <branch> was kept at <tip> because ops unmerged_branch_commits failed with
# <exit>; a status.md with no ## Summary gets one first. Never fails; a
# write it cannot make is a WARNING log line.
_sweep_note_unverified_kept_branch() {
  local task_id="$1" task_status="$2" branch="$3" uc_exit="$4" tip="$5" note
  note="The wake kept feature branch ${branch} at ${tip} without knowing what it holds: its unmerged-commit check (ops unmerged_branch_commits) failed with exit ${uc_exit}, so the next dispatch resumes on that branch unverified."
  _read_status_section "$task_status" "Summary" >/dev/null 2>&1 || set_block_or_append "$task_status" "Summary" "none" || true
  if pgai_atomic_write "$task_status" pp_run_ops pgai_agent_kanban.task_status render "$task_status" --wake-note="$note"; then
    log "stale-active: ${task_id} ## Summary records the failed unmerged-commit check (exit ${uc_exit}) and the kept tip ${tip}"
  else
    log "stale-active: ${task_id} WARNING: could not record the failed unmerged-commit check (exit ${uc_exit}, tip ${tip}) in ${task_status}"
  fi
}

reconcile_stale_active() {
  # Every [A] id is checked against the canonical task-id shape before it
  # can become a worktree path, a branch name or a status path: a line
  # outside it is refused dual-channel here (wake_task_id_gate.sh) and the
  # scan below skips it, so it is never torn down, reset or re-marked.
  # A queue whose every entry is a well-formed done line has nothing to
  # reconcile: no scan is started (queue_has_open_entry, same gate file).
  queue_has_open_entry "$BACKLOG" || return 0
  _narrate_malformed_queue_task_ids "$BACKLOG" 'A' "stale-active scan"
  local stale_ids scan_exit=0
  # Every [A] key in file order that has the canonical task-id shape (the
  # shared queue scan; the rule "A=*" reads no status.md), and every [B],
  # [W], [ ] or [] key whose task reads DONE or WONT-DO. A failing scan is
  # logged and ends this reconciliation only: the wake goes on.
  # (rules "A=*" "BW []=DONE,WONT-DO", from the pass's kept queue snapshot).
  wake_queue_snapshot_scan stale_ids active "$BACKLOG" "${TASKS_ROOT:-}" || scan_exit=$?
  if [[ $scan_exit -ne 0 ]]; then
    log "WARNING: stale-active scan of ${BACKLOG} failed (exit ${scan_exit}; its error is above); no [A] marker reconciled this pass"
    return 0
  fi

  if [[ -z "$stale_ids" ]]; then
    return 0
  fi

  log "stale-active reconciliation: checking [A] markers for orphaned tasks..."

  local reconciled=0
  local corrected=0
  while IFS= read -r task_id; do
    [[ -z "$task_id" ]] && continue

    local task_status="${TASKS_ROOT}/${task_id}/status.md"
    local task_state=""
    if [[ -f "$task_status" ]]; then
      task_state="$(get_state "$task_status" 2>/dev/null || echo "")"
    fi

    # Decision 1 — the task's own ## State. A terminal state is the whole
    # answer: the marker renders ## State, so a DONE/WONT-DO task is
    # corrected to [x] without ever asking whether a process is alive, and
    # a BLOCKED or WAITING task under [A] to [B] or [W] with nothing else
    # touched (no teardown, no zero-progress cycle). A DONE its
    # wake never finalized meets the completion gate first; a refusal
    # leaves the task BLOCKED under [B] instead.
    if [[ "$task_state" == "DONE" ]]; then
      task_state="$(_sweep_gate_unfinalized_done "$task_id" "$task_status" "stale-active")"
      if [[ "$task_state" == "BLOCKED" ]]; then
        _sweep_mark_gate_refused "$task_id" "stale-active"
        continue
      fi
    fi
    case "$task_state" in
      DONE|WONT-DO|BLOCKED|WAITING)
        if _sweep_correct_marker "$task_id" "$task_status" "$task_state" "stale-active"; then
          corrected=$((corrected + 1))
        fi
        continue
        ;;
    esac
    # Only an [A] entry is asked about liveness: one the scan selected for a
    # terminal state that no longer reads terminal is left as it is.
    [[ "$(_sweep_queue_marker "$task_id" 2>/dev/null)" == "A" ]] || continue

    # Decision 2 — liveness, only now that the state is known to be
    # non-terminal (or status.md is missing). See this file's header for
    # the four verdicts and why "absent" is treated as orphaned.
    local verdict
    verdict="$(task_liveness_verdict "$task_id")"
    case "$verdict" in
      held)
        log "stale-active: ${task_id} has active process, keeping [A]"
        continue
        ;;
      unparseable)
        log "stale-active: ${task_id} liveness cannot be determined (record present but unreadable, or record path unresolvable); keeping [A]"
        continue
        ;;
      absent)
        log "stale-active: ${task_id} has no liveness record at $(task_liveness_record_path "$task_id" 2>/dev/null || echo '<unresolved>') and its own state is ${task_state:-unknown}; treating as orphaned"
        ;;
    esac

    if [[ ! -f "$task_status" ]]; then
      log "stale-active: ${task_id} missing status.md; resetting marker to [ ]"
      mark_backlog "$task_id" " "
      reconciled=$((reconciled + 1))
      continue
    fi

    # A dispatch ended from outside (a signal to the wake, a restarted host) is not counted.
    local _sa_stop_cause=""
    [[ "$verdict" != "stale" ]] || _sa_stop_cause="$(task_liveness_stop_cause "$task_id" 2>/dev/null)" || _sa_stop_cause=""
    log "stale-active: ${task_id} has no active process, resetting to [ ]/BACKLOG${_sa_stop_cause:+ (${_sa_stop_cause}; not counted as a zero-progress cycle)}"

    # --- Teardown prior worktree/branch before BACKLOG reset ---
    # The interrupted attempt's worktree is removed once its uncommitted
    # changes are saved in the task's artifacts/block-evidence/ (kept, with the
    # reason logged, when they cannot all be saved), and its branch deleted
    # unless it holds committed work, kept for the next dispatch (Step 2).
    # Best-effort: failures WARN but never block the state reset.
    # Set by Step 2 below when the feature branch is kept; reset per task.
    local _sa_unique="" _sa_uc_exit=0
    local _sa_dev_tree="${PP_dev_tree_path:-${PGAI_DEV_TREE_PATH:-}}"
    if [[ -n "$_sa_dev_tree" && -e "$_sa_dev_tree/.git" ]]; then
      # Compute the prefix-aware feature branch name (mirrors reset.sh Step 4).
      local _sa_feature_branch=""
      local _sa_fb_exit=0
      set +e
      _sa_feature_branch="$(pp_prefix_branch "${_CURRENT_PROJECT:-}" "feature/${task_id}" 2>/dev/null)"
      _sa_fb_exit=$?
      set -e
      if [[ $_sa_fb_exit -ne 0 || -z "$_sa_feature_branch" ]]; then
        _sa_feature_branch="feature/${task_id}"   # safe fallback when helper fails
      fi

      # Step 1: remove the worktree directory (branch may be checked out there).
      local _sa_wt_path=""
      if _sa_wt_path="$(pgai_worktree_existing_path "$task_id" "$_sa_dev_tree" 2>/dev/null)" && [[ -d "$_sa_wt_path" ]]; then
        log "stale-active: ${task_id} tearing down prior worktree at ${_sa_wt_path}"
        if ! wake_worktree_save_uncommitted "${TASKS_ROOT}/${task_id}" "$_sa_wt_path" stale-active; then
          log "stale-active: ${task_id} WARNING: ${WAKE_WORKTREE_KEPT_REASON}"
        elif ! teardown_task_worktree "$task_id" "$_sa_dev_tree" 2>/dev/null; then
          log "stale-active: ${task_id} WARNING: worktree teardown failed (non-fatal; create_task_worktree will retry idempotently)"
        else
          log "stale-active: ${task_id} prior worktree removed"
        fi
      fi

      # Step 2: a feature branch holding commits no other branch, tag or
      # remote-tracking ref reaches is kept, and the task resumes from it (the
      # reset path's committed-work test, ops unmerged_branch_commits, prints
      # "<count> <tip>" for such a branch and nothing otherwise). A check
      # that fails keeps the branch too: an unknown answer never deletes work.
      # Any other branch still present locally is deleted as before.
      if git -C "$_sa_dev_tree" rev-parse --verify "refs/heads/${_sa_feature_branch}" >/dev/null 2>&1; then
        set +e
        _sa_unique="$(pp_run_ops pgai_agent_kanban.ops unmerged_branch_commits "$_sa_dev_tree" "$_sa_feature_branch")"
        _sa_uc_exit=$?
        set -e
        if [[ $_sa_uc_exit -ne 0 ]]; then
          _sa_unique="-1 $(git -C "$_sa_dev_tree" rev-parse --short "refs/heads/${_sa_feature_branch}" 2>/dev/null || echo unknown)"
          log "stale-active: ${task_id} WARNING: could not check feature branch ${_sa_feature_branch} for unmerged commits (exit ${_sa_uc_exit}); keeping it"
        fi
      fi
      if [[ -n "$_sa_unique" ]]; then
        local _sa_count="" _sa_tip=""
        read -r _sa_count _sa_tip _ <<< "$_sa_unique" || true
        [[ "$_sa_count" =~ ^[0-9]+$ ]] || _sa_count="an unknown number of"
        log "stale-active: ${task_id} keeping feature branch ${_sa_feature_branch} at ${_sa_tip}: it holds ${_sa_count} commit(s) no other branch, tag or remote-tracking ref reaches; the next dispatch resumes from it"
      elif git -C "$_sa_dev_tree" rev-parse --verify "refs/heads/${_sa_feature_branch}" >/dev/null 2>&1; then
        log "stale-active: ${task_id} deleting prior feature branch ${_sa_feature_branch}"
        # Suppress stdout as well as stderr — git branch -D emits "Deleted branch ..."
        # to stdout, which would appear as stray output in cron logs.
        if git -C "$_sa_dev_tree" branch -D "$_sa_feature_branch" >/dev/null 2>&1; then
          log "stale-active: ${task_id} feature branch ${_sa_feature_branch} deleted"
        else
          log "stale-active: ${task_id} WARNING: could not delete feature branch ${_sa_feature_branch} (non-fatal)"
        fi
      fi
    else
      log "stale-active: ${task_id} no dev tree configured or accessible — skipping git teardown"
    fi

    # Zero-progress ceiling (separate from ## Transient Retry — see
    # overwatch_protocol.sh's zero_progress_* header): below cap, keep
    # resetting to BACKLOG; at cap, escalate instead. Mechanics shared with
    # handle_working_after_exit's fallback via zero_progress_advance_or_escalate.
    if [[ -n "$_sa_stop_cause" ]]; then
      ! requeue_after_outside_stop "$task_id" "$task_status" "$_sa_stop_cause" >/dev/null || reconciled=$((reconciled + 1))
    elif zero_progress_advance_or_escalate "$task_id" "$task_status" \
        "stale_active_orphan" "orphaned WORKING task, no live process" \
        "wake.reconcile.zero-progress-cap" >/dev/null; then
      reconciled=$((reconciled + 1))
    fi
    # A kept branch is useful only if the next dispatch attaches it: record
    # resume mode branch (wake_task_budget.sh) after the reset or escalation,
    # so a Block Record the escalation writes carries it as well.
    if [[ -n "${_sa_unique:-}" ]]; then
      if declare -F wd_record_branch_resume >/dev/null; then
        wd_record_branch_resume "$task_id" "$task_status"
      else
        log "stale-active: ${task_id} WARNING: wd_record_branch_resume is not loaded; no resume mode recorded, so the next dispatch re-creates the kept feature branch"
      fi
      if (( _sa_uc_exit != 0 )); then
        _sweep_note_unverified_kept_branch "$task_id" "$task_status" "$_sa_feature_branch" "$_sa_uc_exit" "$_sa_tip"
      fi
    fi
  done <<< "$stale_ids"

  if [[ $reconciled -gt 0 ]]; then
    log "stale-active reconciliation: reset ${reconciled} orphaned [A] task(s)"
  fi
  if [[ $corrected -gt 0 ]]; then
    log "stale-active reconciliation: corrected ${corrected} queue marker(s) to the state status.md names"
  fi
}

# ---------------------------------------------------------------------------
# reconcile_terminal_worktrees
#
# Companion sweep to reconcile_stale_active above, for the complementary
# leak: a task whose own status.md already reached a terminal state (DONE or
# WONT-DO) but whose worktree was never torn down. This happens when
# wd_finalize_task's own teardown step (wake_driver_finalize.sh, "Worktree
# teardown") never ran — the "merge" mutating-phase-boundary reverification
# in process_one_task (wake_driver.sh) deliberately returns before finalize
# whenever this chain lost the project repo lock while the agent was
# running, so a DIFFERENT chain that now legitimately holds the lock never
# stomps a race. That reverification is correct and stays as-is; its
# necessary side effect is that the losing chain's own finalize — and with
# it, worktree teardown — never executes for that one task. The task's own
# ## State can still read DONE (the agent wrote it before the chain lost the
# lock), so the leftover-worktree symptom recurs on every lock race,
# independent of whether the terminal-state teardown in wd_finalize_task
# itself is correct.
#
# Unlike reconcile_stale_active (keyed off a stale "[A]" queue marker),
# this function is keyed off status.md's own ## State — the SOT per
# SOP-core's "the marker is derived" — so it heals the leak regardless of
# what the queue marker shows (self-corrected by the agent or not). Having
# established that the task is terminal and that finalize never ran for
# it, the same pass also corrects the task's marker to [x] when the
# entry is in this agent's own queue file (_sweep_correct_marker,
# best-effort), and then removes the task's liveness record as
# housekeeping: a task id is never dispatched twice, so the record can
# never usefully answer a future query, and reconcile_stale_active reads
# ## State before it ever consults a record, so its absence changes no
# later decision for a terminal task.
#
# Scope and safety:
#   - Only worktrees actually registered under this project's own
#     pgai_worktree_base() are considered (git worktree list --porcelain
#     against the project dev tree, filtered to that base path) — never a
#     sibling project's worktrees, and never the canonical dev tree itself.
#   - A worktree whose task_id's own dispatch pid still answers kill -0 is
#     skipped, via the shared task_liveness_is_alive predicate that also
#     backs reconcile_stale_active's own live-process guard — never race a
#     task that is still actually running.
#   - Torn down only when the task's own ## State is DONE or WONT-DO, its uncommitted changes saved first;
#     a kept folder git cannot read for want of a .git has its registration pruned, its files left.
#   - BLOCKED is deliberately left alone: wd_finalize_task itself retains
#     a BLOCKED worktree for TESTER and for a completion-gate refusal so an
#     operator can inspect it, and this sweep cannot tell those apart from
#     an ordinary BLOCKED after the fact — retaining every BLOCKED worktree
#     here is the conservative choice that never discards evidence.
#   - WORKING, BACKLOG, WAITING, and a missing/malformed status.md are all
#     left untouched (never remove the worktree of a task still
#     WORKING).
#   - Idempotent and best-effort: teardown_task_worktree's own idempotency
#     covers an already-removed or already-pruned worktree, and a failed
#     teardown here WARNs and is retried on the next call rather than
#     failing this sweep or the chain that calls it. A `git worktree list`
#     that fails (a safe.directory refusal, a broken .git/config) is one
#     WARNING naming the dev tree and git's exit code, and the sweep
#     returns 0 — under the wake's set -euo pipefail the chain goes on.
#
# Dependencies: pgai_worktree_base, teardown_task_worktree (worktree.sh); wake_worktree_save_uncommitted (wake_worktree_dirty.sh);
# task_liveness_is_alive, task_liveness_record_path (wake_task_state.sh);
# read_md_fields (md_field.sh); _sweep_correct_marker (this file);
# TASKS_ROOT, BACKLOG, log() (wake_bootstrap.sh); PP_dev_tree_path /
# PGAI_DEV_TREE_PATH (project_paths.sh, exported by pp_load_config before
# run_project_chain calls this function).
# ---------------------------------------------------------------------------
reconcile_terminal_worktrees() {
  local dev_tree="${PP_dev_tree_path:-${PGAI_DEV_TREE_PATH:-}}"
  if [[ -z "$dev_tree" || ! -e "${dev_tree}/.git" ]]; then
    return 0
  fi

  local wt_base legacy_base=""
  wt_base="$(pgai_worktree_base 2>/dev/null)" || return 0
  [[ -n "$wt_base" && -d "$wt_base" ]] || return 0
  wt_base="${wt_base%/}"
  # Under an override base an earlier version put worktrees directly in it
  # (<override>/<task id>); those this dev tree registers are reaped too.
  if [[ -n "${PP_project_name:-}" ]]; then
    legacy_base="$(_wt_override_base 2>/dev/null)" || legacy_base=""
  fi

  local registered="" list_exit=0
  registered="$(git -C "$dev_tree" worktree list --porcelain 2>/dev/null)" || list_exit=$?
  if [[ $list_exit -ne 0 ]]; then
    log "reconcile-terminal-worktrees: WARNING: git worktree list failed in ${dev_tree} (exit ${list_exit}); no terminal-task worktree reclaimed this pass"
    return 0
  fi
  registered="$(awk '/^worktree /{print substr($0, 10)}' <<< "$registered")"
  [[ -z "$registered" ]] && return 0

  local reaped=0 i
  local wt_path task_id task_status task_state
  local -a wt_paths=() wt_task_ids=() wt_status_files=() wt_states=()
  while IFS= read -r wt_path; do
    [[ -z "$wt_path" ]] && continue
    # Only worktrees living directly under THIS project's own worktree base
    # are in scope — never the canonical dev tree, never a sibling project.
    case "$wt_path" in
      "${wt_base}"/*) : ;;
      *)
        [[ -n "$legacy_base" && "${wt_path%/*}" == "$legacy_base" ]] || continue
        ;;
    esac
    task_id="$(basename "$wt_path")"
    [[ -z "$task_id" ]] && continue

    # Never touch a task whose own dispatch pid is still alive — shared
    # predicate with reconcile_stale_active (task_liveness_is_alive, above).
    if task_liveness_is_alive "$task_id"; then
      continue
    fi

    task_status="${TASKS_ROOT}/${task_id}/status.md"
    [[ -f "$task_status" ]] || continue
    wt_paths+=("$wt_path") wt_task_ids+=("$task_id") wt_status_files+=("$task_status")
  done <<< "$registered"

  # The ## State of every candidate, read in one start as get_state reads
  # it; a state that could not be read is empty, as get_state's failure.
  [[ ${#wt_status_files[@]} -eq 0 ]] || read_md_fields wt_states --section=State --drop-comments \
    -- "${wt_status_files[@]}" 2>/dev/null || wt_states=()
  for i in "${!wt_status_files[@]}"; do
    wt_path="${wt_paths[i]}" task_id="${wt_task_ids[i]}" task_status="${wt_status_files[i]}" task_state=""
    [[ "${wt_states[2 * i]:-}" != 0 ]] || task_state="${wt_states[2 * i + 1]^^}"
    # A DONE its wake never finalized meets the completion gate before its
    # worktree -- the evidence the gate reads -- is torn down; a refusal keeps
    # the worktree for inspection, exactly as wd_finalize_task does.
    if [[ "$task_state" == "DONE" ]]; then
      task_state="$(_sweep_gate_unfinalized_done "$task_id" "$task_status" "reconcile-terminal-worktrees")"
      if [[ "$task_state" == "BLOCKED" ]]; then
        _sweep_mark_gate_refused "$task_id" "reconcile-terminal-worktrees"
        continue
      fi
    fi
    case "$task_state" in
      DONE|WONT-DO)
        log "reconcile-terminal-worktrees: ${task_id} is ${task_state} with a registered worktree at ${wt_path} (finalize teardown did not run for it); tearing down"
        if wake_worktree_save_uncommitted "${TASKS_ROOT}/${task_id}" "$wt_path" reconcile-terminal-worktrees && teardown_task_worktree "$task_id" "$dev_tree" 2>/dev/null; then
          log "reconcile-terminal-worktrees: ${task_id} worktree removed"
          reaped=$((reaped + 1))
          # Best-effort housekeeping: a task id is never dispatched again, so
          # its liveness record goes -- only after a successful teardown, since
          # a record naming a dead pid is what lets the next cycle retry a
          # failed one (an absent record reads as alive above).
          rm -f "$(task_liveness_record_path "$task_id" 2>/dev/null)" 2>/dev/null || true
        else
          log "reconcile-terminal-worktrees: WARNING: ${WAKE_WORKTREE_KEPT_REASON:-worktree teardown failed for ${task_id}} (non-fatal; will retry next cycle)"
          # A folder with no .git (a removal stopped half way) still holds its branch: drop the entry, keep the files.
          [[ ! -d "$wt_path" || -e "$wt_path/.git" ]] || git -C "$dev_tree" worktree prune 2>/dev/null || true
        fi
        # Same pass, same knowledge: the task is terminal and finalize never
        # ran for it, so the marker its wake wrote is still there whenever
        # the entry is in this agent's own queue. Best-effort; a task whose
        # entry lives in another agent's queue is left for that agent's own
        # sweep, and a refused transition leaves both surfaces untouched.
        _sweep_correct_marker "$task_id" "$task_status" "$task_state" "reconcile-terminal-worktrees" || true
        ;;
      *)
        ;;
    esac
  done

  if [[ $reaped -gt 0 ]]; then
    log "reconcile-terminal-worktrees: reaped ${reaped} terminal-task worktree(s)"
  fi
}

# ---------------------------------------------------------------------------
# reconcile_terminal_liveness_records
#
# Removes the dispatch-liveness record (task_liveness_record_path,
# wake_task_state.sh) of every task in this project whose own status.md
# reads DONE or WONT-DO. A record is written at each dispatch and nothing
# else removes it once the wake's own finalize has torn the worktree down,
# so without this pass locks/task-liveness/ grows by one file per task
# forever. Called from the same three sweep points in wake_driver.sh,
# immediately after reconcile_terminal_worktrees.
#
# The record directory is kanban-wide; this pass judges only the records
# whose task folder sits under this project's TASKS_ROOT. A record whose
# task belongs to another project is left for that project's own pass, and
# one whose task folder exists in no project (archived or deleted) is
# removed by cleanup.sh's retention sweep, never here.
#
# A record is kept when any of these holds:
#   - the task's ## State is anything but DONE or WONT-DO (BACKLOG,
#     WAITING, WORKING, BLOCKED), or status.md is missing or unreadable;
#   - task_liveness_is_alive reports the agent alive (held, or a record this
#     pass cannot read): a task can read DONE while its agent is still
#     exiting, and an unreadable record is never judged;
#   - the task's worktree directory still exists, or its path cannot be
#     resolved: reconcile_terminal_worktrees retries a failed teardown only
#     while the dead-pid record is present (an absent record reads as
#     alive), so the record outlives the worktree, never the other way.
# Removing a terminal task's record changes no later decision:
# reconcile_stale_active reads ## State before it consults a record, and a
# task id is never dispatched twice.
#
# Best-effort and idempotent: a failed removal is retried on the next call,
# and nothing here fails the chain. Logs one line when it removed anything.
#
# Dependencies: task_liveness_record_path, task_liveness_is_alive
# (wake_task_state.sh); read_md_fields (md_field.sh); pgai_worktree_path (worktree.sh); TASKS_ROOT, log()
# (wake_bootstrap.sh); path_dirname_into (path_builtins.sh); KANBAN_ROOT.
# ---------------------------------------------------------------------------
reconcile_terminal_liveness_records() {
  [[ -n "${TASKS_ROOT:-}" && -d "${TASKS_ROOT}" ]] || return 0
  # The directory comes from the one path helper, so this pass and the
  # record writer can never disagree on where records live.
  local probe_path record_dir
  probe_path="$(task_liveness_record_path "path-probe" 2>/dev/null)" || return 0
  path_dirname_into record_dir "$probe_path"
  [[ -d "$record_dir" ]] || return 0

  local removed=0 i
  local record_file task_id task_status task_state wt_path
  local -a lr_records=() lr_task_ids=() lr_status_files=() lr_states=()
  for record_file in "${record_dir}"/*.record; do
    [[ -f "$record_file" ]] || continue
    task_id="$(basename "$record_file" .record)"
    [[ -n "$task_id" && "$task_id" != .* ]] || continue
    # Only a record at exactly the path the helper gives this id is ours.
    [[ "$(task_liveness_record_path "$task_id" 2>/dev/null)" == "$record_file" ]] || continue

    task_status="${TASKS_ROOT}/${task_id}/status.md"
    [[ -f "$task_status" ]] || continue
    # Cheapest checks first: this pass runs under the project repo lock,
    # and the ## State read is the costly one.
    wt_path="$(pgai_worktree_existing_path "$task_id" "${PP_dev_tree_path:-${PGAI_DEV_TREE_PATH:-}}" 2>/dev/null)" || continue
    [[ -n "$wt_path" && ! -e "$wt_path" ]] || continue
    if task_liveness_is_alive "$task_id"; then
      continue
    fi
    lr_records+=("$record_file") lr_task_ids+=("$task_id") lr_status_files+=("$task_status")
  done

  # The ## State of every record that passed, read in one start as get_state
  # reads it; a state that could not be read is empty and keeps the record.
  [[ ${#lr_status_files[@]} -eq 0 ]] || read_md_fields lr_states --section=State --drop-comments \
    -- "${lr_status_files[@]}" 2>/dev/null || lr_states=()
  for i in "${!lr_status_files[@]}"; do
    record_file="${lr_records[i]}" task_id="${lr_task_ids[i]}" task_state=""
    [[ "${lr_states[2 * i]:-}" != 0 ]] || task_state="${lr_states[2 * i + 1]^^}"
    case "$task_state" in
      DONE|WONT-DO) : ;;
      *) continue ;;
    esac

    if rm -f -- "$record_file" 2>/dev/null && [[ ! -e "$record_file" ]]; then
      removed=$((removed + 1))
    else
      log "reconcile-terminal-liveness-records: WARNING: could not remove ${record_file} for ${task_state} task ${task_id} (non-fatal; will retry next cycle)"
    fi
  done

  if [[ $removed -gt 0 ]]; then
    log "reconcile-terminal-liveness-records: removed ${removed} liveness record(s) of DONE/WONT-DO tasks from ${record_dir}"
  fi
  return 0
}
