#!/usr/bin/env bash
# team/scripts/lib/cm/release_approval_gate.sh
#
# CM release approval-gate stage: cm/release.sh refuses an RC whose approval
# gate is not DONE, before the ship policy, the squash or any other write.
# The wake holds a release task behind a gate that is not DONE
# (wake_task_id_gate.sh); this stage makes the release itself check it, so
# a run by hand, by the CM agent or by the wake's scripted path all stop
# alike.
#
# Which HUMAN-APPROVE tasks count -- only the gate of the RC's current open,
# so a gate an earlier, cancelled open of the same version left behind never
# holds a re-cut RC -- is pgai_agent_kanban.cm.approval_gate (its module
# docstring, "Which gates count"), reached through pp_run_ops. An RC with no
# gate (its brief said auto) passes with one narrated line.
#
# Public entry point
# -------------------
#   cm_release_approval_gate_check
#       Called by release.sh right after cm_release_preflight. Returns 0
#       when no gate counts or every counted gate is DONE. Otherwise prints
#       the dual-channel cm-release.approval-gate-not-done block naming each
#       gate and its state, and exits 1 (9 under --detailed-exit). A check
#       that cannot be read refuses the same way with
#       cm-release.approval-gate-unreadable: an approval invariant fails
#       closed. The key, message and remedy of the not-DONE refusal are
#       pgai_agent_kanban.cm.approval_gate's (gate_refusal, "The refusal"),
#       the text ship-rc prints too: approve each undecided gate with
#       scripts/close.sh, then -- for the wake's own run, which sets
#       PGAI_CM_SCRIPTED_RELEASE_TASK to the release task -- requeue that
#       task with scripts/reset.sh so the wake releases, or, for a run by
#       hand, re-run release.sh; or cancel with scripts/cm/cancel-rc.sh.
#       Before refusing it returns the project's working copy to the branch
#       this run found it on (Step 4a checked out the RC branch). Under
#       --decide-only the block is printed without a refusal-ledger record
#       and the run exits 1, as any preflight refusal does there.
#
# Globals read: PROJECT_NAME, ACTIVE_RC, RC_BRANCH, MAIN_BRANCH, REPO_ROOT,
# _CM_PROJECT_ROOT, RELEASE_STATE, KANBAN_ROOT (cm_release_preflight and
# release.sh), _CM_DETAILED_EXIT (release.sh), _CM_DECIDE_ONLY
# (release_decide_only.sh), PGAI_CM_SCRIPTED_RELEASE_TASK (environment; set
# by pgai_agent_kanban.cm.scripted_run for the wake's own release run).
#
# Dependencies (sourced by the caller): team/scripts/lib/pp_run_ops.sh
# (pp_run_ops, _PP_RUN_OPS_OWN_ROOT), team/scripts/lib/error_contract.sh
# (pgai_emit_error_contract, pgai_format_error_contract).

# Guard against double-sourcing.
if declare -F cm_release_approval_gate_check >/dev/null 2>&1; then
  return 0
fi

# git_checkout, which returns the working copy to where the run found it: a
# checkout git made counts as made when only the post-checkout hook failed.
if ! declare -F git_checkout >/dev/null 2>&1; then
  # shellcheck source=../git_checkout.sh
  source "$(dirname "${BASH_SOURCE[0]}")/../git_checkout.sh"
fi

# Helper: return the project's working copy to where it was before
# cm_release_preflight's Step 4a checked out the RC branch, so a refusal
# here leaves the checkout as the run found it. The newest HEAD reflog entry
# is that checkout ("checkout: moving from <start> to <RC branch>", written
# even when the copy was already on the RC branch); an entry older than this
# run, or of another kind, is not trusted and the copy stays where it is,
# with one line saying so. A decide-only run never checked out.
# Usage: _cm_release_gate_restore_checkout
_cm_release_gate_restore_checkout() {
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0
  local entry started=$((EPOCHSECONDS - SECONDS - 1)) moved_at from
  entry="$(git -C "$REPO_ROOT" reflog -1 --date=unix --format='%gd %gs' HEAD 2>/dev/null)" || entry=""
  if [[ "$entry" =~ ^HEAD@\{([0-9]+)\}\ checkout:\ moving\ from\ (.+)\ to\ (.+)$ \
        && "${BASH_REMATCH[3]}" == "$RC_BRANCH" ]]; then
    moved_at="${BASH_REMATCH[1]}"
    from="${BASH_REMATCH[2]}"
    if (( moved_at >= started )); then
      [[ "$from" == "$RC_BRANCH" ]] && return 0
      if git_checkout --silent "$REPO_ROOT" -q "$from"; then
        echo "  Returned the working copy at ${REPO_ROOT} to ${from}, where this run found it."
        return 0
      fi
    fi
  fi
  echo "WARNING: the working copy at ${REPO_ROOT} could not be returned to the branch this run found it on; it is on ${RC_BRANCH}; check out the branch you want there by hand." >&2
}

# Helper: refuse the release at the approval gate (see the header doc).
# Usage: cm_release_approval_gate_check
cm_release_approval_gate_check() {
  local tasks_dir="${_CM_PROJECT_ROOT}/tasks" out="" rc=0 unmet="" line key="" message="" remedy=""
  local -a gates=() task_arg=()
  [[ -n "${PGAI_CM_SCRIPTED_RELEASE_TASK:-}" ]] && task_arg=(--release-task "$PGAI_CM_SCRIPTED_RELEASE_TASK")
  echo "[Step 4a2] Checking ${ACTIVE_RC}'s approval gate..."
  out="$(pp_run_ops pgai_agent_kanban.cm.approval_gate refusal --release-state "${RELEASE_STATE:-}" \
    --kanban-root "$KANBAN_ROOT" --project "$PROJECT_NAME" --rc-branch "$RC_BRANCH" \
    --main-branch "$MAIN_BRANCH" ${task_arg[@]+"${task_arg[@]}"} -- "$tasks_dir" "$ACTIVE_RC")" || rc=$?
  while IFS= read -r line; do
    case "$line" in
      gate=*) gates+=("${line#gate=}") ;;
      unmet=*) unmet="${line#unmet=}" ;;
      error=*) key="${line#error=}" ;;
      message=*) message="${line#message=}" ;;
      remedy=*) remedy="${line#remedy=}" ;;
    esac
  done <<<"$out"

  if [[ $rc -eq 0 && "$unmet" == "none" ]]; then
    if [[ ${#gates[@]} -eq 0 ]]; then
      echo "  No approval gate holds ${ACTIVE_RC}: its current open has none."
    else
      echo "  Approval gate DONE: ${gates[*]}"
    fi
    return 0
  fi

  if [[ $rc -ne 0 || -z "$unmet" || -z "$key" || -z "$remedy" ]]; then
    key="cm-release.approval-gate-unreadable"
    message="${ACTIVE_RC} is not released: the approval-gate check over ${tasks_dir} failed (exit ${rc}), so whether the RC's approval gate is DONE is unknown. Nothing was changed: ${RC_BRANCH}, ${MAIN_BRANCH} and the tags are as they were."
    remedy="python3 $(printf '%q' "${_PP_RUN_OPS_OWN_ROOT}/pgai_agent_kanban/cm/approval_gate.py") check --release-state $(printf '%q' "${RELEASE_STATE:-}") -- $(printf '%q' "$tasks_dir") $(printf '%q' "$ACTIVE_RC")"
  fi

  _cm_release_gate_restore_checkout
  echo "" >&2
  if [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]]; then
    pgai_format_error_contract "$key" "$message" "$remedy" >&2
    echo "" >&2
  else
    pgai_emit_error_contract "$key" "$message" "$remedy" "$PROJECT_NAME"
  fi
  local status=1
  [[ "${_CM_DETAILED_EXIT:-false}" == "true" && "${_CM_DECIDE_ONLY:-false}" != "true" ]] && status=9
  # BLOCK-WORTHY: an approval invariant by design -- a release whose brief
  # asked for human approval ships only once that approval is given (DONE).
  # CENSUS-ANCHOR: release-approval-gate-01
  exit "$status"
}
