#!/usr/bin/env bash
# team/scripts/lib/cm/release_ship_policy.sh
#
# CM release ship-policy stage: the ship-policy decision matrix
# (cm_ship_policy), the last-3-RCs-NON-FUNCTIONAL guard, the TESTER
# prerequisite lookup that feeds the decision, the release-notes
# ## Status placeholder stamp, and the squash pollution guard. Sourced by
# team/scripts/cm/release.sh, which stays a thin driver over sourced lib stages.
#
# Public entry point
# -------------------
#   cm_release_apply_ship_policy <pre_squash_hook_step_fn>
#       Runs, in the RC branch's checked-out working tree (set up by
#       cm_release_preflight's Step 4a), the original Steps 4c through 4f in
#       their original order:
#         4c. last-3-RCs-NON-FUNCTIONAL pattern check (HALT if triggered)
#         4d. TESTER prerequisite lookup + ship-policy decision (HALT only
#             on trigger 2 or 3). Both apply the project's ship posture
#             (release_ship_posture.sh): under "always", triggers 2, 3 and 8
#             ship and record an Auto-Ship Event instead of halting. A
#             TESTER report problem never HALTs under either posture
#             (release_verification_retry.sh): verification that did not
#             run is requeued once (REQUEUE-VERIFICATION, exit 4; then
#             VERIFICATION-PENDING, exit 4, until it finishes), then ships
#             NON-FUNCTIONAL; an unrecognised state or failed lookup ships KNOWN-BUGS + a bug.
#         4b. the pre-squash hook (invoked via the caller-supplied callback —
#             see "Why a callback" below; NOT a lib function in this file)
#         4e. stamp release-notes ## Status placeholder with the ship decision
#             (plus any auto-ship line under ## Known Issues)
#         4f. squash pollution guard
#       Takes no arguments other than the callback. Must be called directly
#       (never via command substitution) — several of its internal error
#       paths call `exit` or `cm_halt` directly.
#
#       On return, these globals are set for the rest of release.sh to read:
#         _SHIP_DECISION, _RELEASE_NOTES_STATUS, _TESTER_TASK_ID,
#         _TESTER_STATUS, _TESTER_RECOMMENDATION, _TESTER_SYSTEMIC_RISK
#         (normalized tokens), _TESTER_RECOMMENDATION_RAW,
#         _TESTER_SYSTEMIC_RISK_RAW (the raw report lines),
#         _TESTER_REPORT_PATH, _HAS_LARGE_FIX_EFFORT, _TESTER_TASK_FOUND,
#         _TESTER_IS_REGRESSION, _TESTER_INTEGRITY_DAMAGE,
#         _KNOWN_ISSUE_BUG_FILES (array), _KNOWN_ISSUE_NOTES_BLOCK — both
#         non-empty only on SHIP-KNOWN-ISSUE; also read by
#         cm_release_generate_notes (release_notes.sh).
#         _SKIPPED_BUG_PAIRS, _BUGS_SKIPPED_NOTES_BLOCK — "## Bugs Skipped" render.
#         _SHIP_POSTURE, _SHIP_HALT_KEY, _AUTO_SHIP_TRIGGER — release_ship_posture.sh.
#         _VERIFICATION_* — release_verification_retry.sh.
#
# Operator --force override scope: trigger-2/3, the only matrix rows left that HALT.
#
# Why a callback (pre_squash_hook_step_fn)
# -----------------------------------------
# Step 4b (the pre-squash hook) runs between Steps 4d and 4e, but its body
# stays in release.sh: team/tests/unit/test_ship_rc_hooks.py counts exactly
# three non-comment `cm_resolve_and_enforce_hook` calls in release.sh's own
# text (pre-squash, pre-tag, post-tag). It is threaded through here by name,
# keeping the original step order (and HALT precedence) without duplicating it.
#
# Other functions in this file (cm_ship_policy, cm_ship_policy_notes_status,
# _cm_ship_policy_file_input_bug) are internal helpers of
# cm_release_apply_ship_policy. The readers Step 4d
# calls — read_ship_policy_tester_lookup, read_ship_policy_report_values and
# read_ship_policy_finding_dimensions — and Step 4c's
# check_last_three_non_functional are defined in the sibling stage
# release_ship_policy_report.sh, which this file sources itself (below the
# double-sourcing guard) so that sourcing this file alone still resolves
# every one of them; it sources release_verification_retry.sh the same way.
#
# Input normalization and the unparseable-value outcome
# ------------------------------------------------------
# The matrix never reads a raw report field: read_ship_policy_report_values
# reduces Recommendation and Systemic Risk to matrix tokens through the one
# TESTER-report parser (pgai_agent_kanban.reports.tester_report; its
# docstring has the rules), so `**SHIP-WITH-SERIOUS-CONCERNS**` and
# `High — <annotation>` reach their own rows. A value that still cannot be
# parsed never HALTs and never selects SHIP-FUNCTIONAL: cm_ship_policy floors
# it to the SHIP-WITH-CONCERNS row (KNOWN-BUGS) and Step 4d files a bug
# through _cm_ship_policy_file_input_bug quoting the raw text and the report
# path. The TESTER-task lookup matches ## Role / ## Release Version by
# normalized token too: a task matched only after normalization is still
# used, and the mismatch is narrated and filed the same way. The
# has_large_fix_effort input is read from each finding's own Fix Effort field.
#
# Dependencies (must already be sourced by the caller before this file)
# -----------------------------------------------------------------------
#   team/scripts/lib/cm/release_preflight.sh — cm_halt
#     (called from Step 4c/4e below)
#   team/scripts/lib/cm/release_known_issue.sh — the SHIP-KNOWN-ISSUE
#     helpers called from Step 4e below; split out to keep this file
#     under the engine-decomposition size ceiling
#   team/scripts/lib/cm/release_operator_override.sh — _cm_apply_matrix_trigger
#   team/scripts/lib/cm/release_ship_posture.sh — the posture read, the HALT-row
#     classifier and the ship-through calls in Steps 4c/4d
#   team/scripts/lib/pp_run_ops.sh — pp_run_ops (invokes the bug filer
#     pgai_agent_kanban.cm.ship_policy_bug_filer from Step 4d below)
#   team/scripts/lib/cm/release_decide_only.sh — under _CM_DECIDE_ONLY=true:
#     the Step 4c notes copy, the bug-filer stand-in, and the stop after 4d
#   team/scripts/lib/error_contract.sh — pgai_emit_error_contract
# Sourced by this file itself (no caller action needed):
#   team/scripts/lib/cm/release_ship_policy_report.sh —
#     read_ship_policy_tester_lookup, read_ship_policy_report_values and
#     read_ship_policy_finding_dimensions (all called from Step 4d below)
#     and check_last_three_non_functional (called from Step 4c below); split
#     out to keep this file under the engine-decomposition size ceiling
# The caller must also have `set -euo pipefail` enabled, and must have
# already run cm_release_preflight (so ACTIVE_RC, RC_BRANCH, REPO_ROOT,
# MAIN_BRANCH, PROJECT_NAME are set) before calling
# cm_release_apply_ship_policy.

# Guard against double-sourcing.
if declare -F cm_release_apply_ship_policy >/dev/null 2>&1; then
    return 0
fi

# The finding-dimension reader (read_ship_policy_finding_dimensions) lives in
# its own sibling stage and is sourced here rather than by the caller, so a
# script that sources only this file still resolves all three public
# functions. The sibling carries its own double-sourcing guard.
if ! declare -F read_ship_policy_finding_dimensions >/dev/null 2>&1; then
    # shellcheck source=release_ship_policy_report.sh
    source "$(dirname "${BASH_SOURCE[0]}")/release_ship_policy_report.sh"
fi
# The verification-retry stage (Step 4d's verification-did-not-run and
# unrecognised-state rows), sourced the same way for the same reason.
if ! declare -F cm_verification_retry_apply_decision >/dev/null 2>&1; then
    # shellcheck source=release_verification_retry.sh
    source "$(dirname "${BASH_SOURCE[0]}")/release_verification_retry.sh"
fi

# Helper: apply the ship-policy decision matrix.
# Usage: cm_ship_policy <tester_state> <systemic_risk> <recommendation> <has_large_fix_effort> <task_found> <is_regression> <integrity_damage> [<report_found> [<verification_retry>]]
# Outputs one of: SHIP-FUNCTIONAL  SHIP-KNOWN-BUGS  SHIP-NON-FUNCTIONAL  SHIP-KNOWN-ISSUE
#   REQUEUE-VERIFICATION  VERIFICATION-PENDING  HALT (HALT only on trigger 2 or 3)
# report_found: "no" when the found TESTER task wrote no artifacts/report.md
#   (default "yes"). verification_retry: "spent" once the RC's one
#   verification requeue was used (release_verification_retry.sh), else
#   "available" (the default). Verification that did not run (BLOCKED, or
#   DONE with no report) decides REQUEUE-VERIFICATION while the retry is
#   available, SHIP-NON-FUNCTIONAL once it is spent; never HALT (row 8 below).
# systemic_risk / recommendation: the NORMALIZED tokens
#   read_ship_policy_report_values prints (see release_ship_policy_report.sh)
#   — never a raw report line. Recognized systemic_risk tokens: high, low,
#   medium, and none (an absent report-level field reads as not-high, the
#   template's own default being low). Recognized recommendation tokens:
#   pass, ship-with-concerns, ship-with-serious-concerns. On a DONE task
#   whose risk is not high, any other value on either field — "unparseable",
#   "none", a typo passed straight in — floors the decision to the
#   SHIP-WITH-CONCERNS row (SHIP-KNOWN-BUGS): never HALT, and never the
#   permissive SHIP-FUNCTIONAL row a garbled field used to select. A
#   recommendation stricter than that floor (ship-with-serious-concerns)
#   keeps its own row. Filing the bug that records the unreadable value is
#   Step 4d's job, not this function's.
# has_large_fix_effort: "yes" if any finding has Fix Effort=large; "no" otherwise.
# task_found: "yes" if a TESTER task was located for this Release Version (regardless
#   of its state); "no" if no TESTER task exists at all; "unreadable" if the lookup
#   failed (SHIP-KNOWN-BUGS, never the no-task SHIP-FUNCTIONAL). Passed explicitly (not
#   inferred from tester_state=="none") so a FOUND TESTER task with an empty or malformed
#   State is never confused with the "no TESTER task exists" case — see CM.md's "no TESTER
#   task for this version" and "TESTER task found, state neither DONE nor BLOCKED" rows.
# is_regression / integrity_damage: split the DONE-plus-systemic_risk=high row
#   between HALT and a ship outcome. Read from the TESTER report by
#   read_ship_policy_finding_dimensions (release_ship_policy_report.sh; see
#   its header doc), never inferred here. is_regression="yes" (this RC's own work introduced the finding) vs
#   "no" (predates this RC); only "no" clears it. integrity_damage=
#   "breakage"/"destructive" (two of CM.md's four "HALT is reserved for
#   system-breaking states" classes — the other two are already covered by
#   tester_state/task_found and systemic_risk/has_large_fix_effort) vs "none";
#   only "none" clears it. Any other value on either, including the default
#   "unknown" for an absent field, does not clear.
# Evaluation is top-to-bottom; first matching row wins (per CM.md specification).
cm_ship_policy() {
  local tester_state="${1:-none}"
  local systemic_risk="${2:-none}"
  local recommendation="${3:-none}"
  local has_large_fix_effort="${4:-no}"
  local task_found="${5:-no}"
  local is_regression="${6:-unknown}"
  local integrity_damage="${7:-unknown}"
  local report_found="${8:-yes}"
  local verification_retry="${9:-available}"

  # Normalize to lowercase for comparison robustness.
  tester_state="$(echo "$tester_state" | tr '[:upper:]' '[:lower:]')"
  systemic_risk="$(echo "$systemic_risk" | tr '[:upper:]' '[:lower:]')"
  recommendation="$(echo "$recommendation" | tr '[:upper:]' '[:lower:]')"
  has_large_fix_effort="$(echo "$has_large_fix_effort" | tr '[:upper:]' '[:lower:]')"
  task_found="$(echo "$task_found" | tr '[:upper:]' '[:lower:]')"
  is_regression="$(echo "$is_regression" | tr '[:upper:]' '[:lower:]')"
  integrity_damage="$(echo "$integrity_damage" | tr '[:upper:]' '[:lower:]')"

  # Row 1: verification did not run -- TESTER state BLOCKED, or a found
  # task that reads DONE with no report -- regardless of other fields:
  # requeue it once, then ship NON-FUNCTIONAL as unverified.
  if [[ "$tester_state" == "blocked" || ( "$tester_state" == "done" && "$task_found" == "yes" && "$report_found" == "no" ) ]]; then
    if [[ "$verification_retry" == "spent" ]]; then
      echo "SHIP-NON-FUNCTIONAL"
    else
      echo "REQUEUE-VERIFICATION"
    fi
    return 0
  fi

  # Rows 2–6: TESTER state is DONE.
  if [[ "$tester_state" == "done" ]]; then
    # Row 2: systemic_risk=high. A pre-existing, non-integrity-damaging
    # finding with no large-fix-effort finding ships as a known issue;
    # a regression, integrity damage, a large fix effort, or an
    # unrecognized/absent value on either new dimension still halts.
    if [[ "$systemic_risk" == "high" ]]; then
      if [[ "$is_regression" == "no" && "$integrity_damage" == "none" && "$has_large_fix_effort" == "no" ]]; then
        echo "SHIP-KNOWN-ISSUE"
        return 0
      fi
      echo "HALT"
      return 0
    fi
    # Rows 3–6: systemic_risk is not high. A systemic_risk token that is
    # neither low, medium nor none is an unreadable field: it cannot clear
    # the PASS row, so a PASS recommendation is floored to SHIP-WITH-CONCERNS
    # below (a stricter recommendation keeps its own row).
    if [[ "$systemic_risk" != "low" && "$systemic_risk" != "medium" && "$systemic_risk" != "none" \
          && "$recommendation" == "pass" ]]; then
      recommendation="ship-with-concerns"
    fi
    # Row 3: recommendation=PASS → SHIP-FUNCTIONAL.
    if [[ "$recommendation" == "pass" ]]; then
      echo "SHIP-FUNCTIONAL"
      return 0
    fi
    # Row 4: recommendation=SHIP-WITH-CONCERNS → SHIP-KNOWN-BUGS.
    if [[ "$recommendation" == "ship-with-concerns" ]]; then
      echo "SHIP-KNOWN-BUGS"
      return 0
    fi
    # Rows 5–6: recommendation=SHIP-WITH-SERIOUS-CONCERNS.
    if [[ "$recommendation" == "ship-with-serious-concerns" ]]; then
      if [[ "$has_large_fix_effort" == "yes" ]]; then
        # Row 6: any large fix effort → HALT.
        echo "HALT"
        return 0
      else
        # Row 5: all small/medium → SHIP-NON-FUNCTIONAL.
        echo "SHIP-NON-FUNCTIONAL"
        return 0
      fi
    fi
    # Absent or unrecognized recommendation ("none", "unparseable", a typo):
    # the field cannot be read, so under the ship-always posture the release
    # takes the SHIP-WITH-CONCERNS row — never HALT, and never the permissive
    # SHIP-FUNCTIONAL row an unreadable field used to select silently.
    echo "SHIP-KNOWN-BUGS"
    return 0
  fi

  # Row 7 (no report found): no TESTER task exists for this Release Version -- the
  # "(no report, Test Required: false) -> Ship" row; a failed lookup is SHIP-WITH-CONCERNS.
  if [[ "$task_found" != "yes" ]]; then
    if [[ "$task_found" == "unreadable" ]]; then echo "SHIP-KNOWN-BUGS"; else echo "SHIP-FUNCTIONAL"; fi
    return 0
  fi

  # Row 8: a TESTER task WAS found but its state is neither "blocked" nor
  # "done" (WONT-DO, WORKING, a typo): the SHIP-WITH-CONCERNS row (Step 4d
  # files a bug quoting the state). Once the RC's requeue is spent, a task not
  # finished yet (cm_verification_state_pending: BACKLOG, WORKING, WAITING) is
  # verification still pending; any other state did not run (NON-FUNCTIONAL).
  if [[ "$verification_retry" == "spent" ]] && cm_verification_state_pending "$tester_state"; then
    echo "VERIFICATION-PENDING"
  elif [[ "$verification_retry" == "spent" ]]; then
    echo "SHIP-NON-FUNCTIONAL"
  else
    echo "SHIP-KNOWN-BUGS"
  fi
}

# Helper: the release-notes ## Status value a ship decision stamps.
# Usage: cm_ship_policy_notes_status <ship_decision>
# Prints "" for HALT, REQUEUE-VERIFICATION and VERIFICATION-PENDING (no notes).
cm_ship_policy_notes_status() {
  case "${1:-}" in
    REQUEUE-VERIFICATION|VERIFICATION-PENDING) echo "" ;;
    SHIP-FUNCTIONAL)     echo "FUNCTIONAL" ;;
    SHIP-KNOWN-BUGS)     echo "KNOWN-BUGS" ;;
    SHIP-NON-FUNCTIONAL) echo "NON-FUNCTIONAL" ;;
    SHIP-KNOWN-ISSUE)    echo "KNOWN-ISSUE" ;;
    HALT)                echo "" ;;
    *)                   echo "FUNCTIONAL" ;;
  esac
}

# Helper: file (or cite) the bug that records one unreadable ship-policy
# input. Usage: _cm_ship_policy_file_input_bug <kind> <field> <raw_value> <source_path>
#   kind: report-value (a TESTER report field the matrix could not parse),
#         lookup-field (a TESTER task README field matched only after
#         normalization), tester-state (a TESTER state with no matrix row) or
#         release-pattern (the last three releases all NON-FUNCTIONAL) — the
#         filer's own vocabulary; it owns the dedup rule and the filed shape.
# Writes only into ${_CM_PROJECT_ROOT}/bugs. Never fails the release: a
# filer error is narrated on stderr and the decision proceeds — a bug filer
# that could stop a release would be a gate no requirement authorized.
# Prints one indented line naming the filed or cited bug, and leaves its
# BUG-NNNN id (empty when nothing was filed) in _CM_LAST_FILED_BUG_ID.
_cm_ship_policy_file_input_bug() {
  local kind="$1" field="$2" raw_value="$3" source_path="$4"
  local bugs_dir="${_CM_PROJECT_ROOT}/bugs"
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && { cm_release_decide_only_skip_bug "$field" "$source_path"; return 0; }
  local -a filer_lines=()
  local filer_rc=0 line outcome="" bug_id="" bug_path=""
  mapfile -t filer_lines < <(
    pp_run_ops pgai_agent_kanban.cm.ship_policy_bug_filer \
      "$bugs_dir" "$PROJECT_NAME" "$ACTIVE_RC" "$kind" "$field" "$raw_value" "$source_path" 2>&1
  ) || filer_rc=$?
  for line in "${filer_lines[@]}"; do
    case "$line" in
      outcome=*)  outcome="${line#outcome=}" ;;
      bug_id=*)   bug_id="${line#bug_id=}" ;;
      bug_path=*) bug_path="${line#bug_path=}" ;;
      *)          echo "  Bug filer:            ${line}" >&2 ;;
    esac
  done
  case "$outcome" in
    filed)     echo "  Bug filed:            ${bug_id} (${field} in ${source_path}) -> ${bug_path}" ;;
    duplicate) echo "  Bug already open:     ${bug_id} records ${field} in ${source_path}; no duplicate filed" ;;
    *)         echo "  Bug filer:            nothing filed for ${field} in ${source_path} (rc=${filer_rc}) — release continues" >&2 ;;
  esac
  _CM_LAST_FILED_BUG_ID="$bug_id"
  return 0
}

# -----------------------------------------------------------------------
# cm_release_apply_ship_policy <pre_squash_hook_step_fn> — entry point
# (see header doc above for the callback rationale).
# -----------------------------------------------------------------------
cm_release_apply_ship_policy() {
  local pre_squash_hook_step_fn="$1"

  # --- Step 4c: Last-3-RCs-NON-FUNCTIONAL pattern check ---
  # All of the last three shipped releases NON-FUNCTIONAL: HALT for operator review. A window whose
  # HALT was in place and then cleared passes (release_ship_policy_report.sh); a newer release forms a new one.
  echo "[Step 4c] Checking last-3-RCs-NON-FUNCTIONAL pattern..."
  cm_ship_posture_read
  local _NOTES_DIR_FOR_PATTERN_CHECK="${_CM_DECIDE_ONLY_NOTES_DIR:-$REPO_ROOT/release-notes}"
  local _PATTERN_CHECK_RESULT=""
  # Initialize to 1 (pattern NOT detected / skipped) so a missing notes dir is a safe pass.
  local _PATTERN_DETECTED=1
  if [[ -d "$_NOTES_DIR_FOR_PATTERN_CHECK" ]]; then
    # set +e / capture / set -e keeps the shell alive AND the exit code ('|| true' masks it).
    set +e
    _PATTERN_CHECK_RESULT="$(check_last_three_non_functional "$_NOTES_DIR_FOR_PATTERN_CHECK" "$ACTIVE_RC" 2>&1)"
    _PATTERN_DETECTED=$?
    set -e
    # Print each line of the check output with a two-space indent.
    while IFS= read -r _pat_line; do
      [[ -n "$_pat_line" ]] && echo "  $_pat_line"
    done <<< "$_PATTERN_CHECK_RESULT"
  else
    echo "  release-notes/ directory not found in dev tree — skipping pattern check."
  fi

  local _PATTERN_WINDOW
  _PATTERN_WINDOW="$(cm_non_functional_pattern_window "$_PATTERN_CHECK_RESULT")"
  if [[ $_PATTERN_DETECTED -ne 0 ]]; then
    echo "  Pattern check passed — not all 3 consecutive releases are NON-FUNCTIONAL."
  elif cm_non_functional_pattern_window_acknowledged "$_PATTERN_WINDOW"; then
    echo "  Pattern already halted on this window (${_PATTERN_WINDOW}) and the HALT was cleared — continuing."
  elif ! cm_ship_posture_pass_pattern_stop "$_NOTES_DIR_FOR_PATTERN_CHECK" "$_PATTERN_CHECK_RESULT"; then
    cm_record_non_functional_pattern_window "$_PATTERN_WINDOW"
    cm_halt \
      "cm-release.trigger-8.last-3-rcs-non-functional" \
      "Trigger 8: the last three consecutive releases for ${PROJECT_NAME} (${_PATTERN_WINDOW}) were all marked NON-FUNCTIONAL — the autonomous chain is shipping degraded work repeatedly without self-correcting." \
      "Review the NON-FUNCTIONAL releases under release-notes/ in the dev tree, confirm a bug was filed naming the pattern (CM.md Trigger 8 procedure), fix the root cause, then run: $(printf '%q' "${KANBAN_ROOT}/scripts/unhalt.sh") --project $(printf '%q' "${PROJECT_NAME}") (the next release passes this same window and halts again only on a new one)"
  fi

  # --- Step 4d: TESTER prerequisite check + ship-policy decision ---
  # Read the TESTER report for this RC from the project's task tree; the
  # decision is cm_ship_policy above (CM.md "Ship policy").
  echo "[Step 4d] Checking TESTER prerequisite and applying ship-policy decision matrix..."

  # Locate the TESTER task's status.md and report.md for this RC in one pass
  # (read_ship_policy_tester_lookup, release_ship_policy_report.sh). RCs can
  # be cancelled and re-cut (roles/PM.md "RC immutability" / cm/cancel-rc.sh),
  # so several TESTER attempts per Release Version are EXPECTED: the reader
  # keeps the candidates of the RC's current open (release-state.md) and
  # prefers the newest DONE one, else the newest of any state — the CURRENT
  # verification attempt, never a cancelled open's. ## Role and ## Release
  # Version are matched by normalized token; a task that matched only after
  # normalization is still selected — the RC is never treated as untested
  # because of formatting — and the mismatch is narrated and filed.
  _TESTER_STATUS="none"
  _TESTER_RECOMMENDATION="none"
  _TESTER_SYSTEMIC_RISK="none"
  _TESTER_REPORT_PATH=""
  _TESTER_TASK_ID="none"
  _TESTER_TASK_FOUND="no"
  local _CM_TASKS_DIR="${_CM_PROJECT_ROOT}/tasks"
  local -a _lookup_lines=() _lookup_mismatches=()
  local _lookup_line _lookup_key _lookup_value
  local _mismatch_field="" _mismatch_raw=""
  mapfile -t _lookup_lines < <(read_ship_policy_tester_lookup "$_CM_TASKS_DIR" "$ACTIVE_RC" "${RELEASE_STATE:-}" 2>&1)
  for _lookup_line in "${_lookup_lines[@]}"; do
    _lookup_key="${_lookup_line%%=*}"
    _lookup_value="${_lookup_line#*=}"
    case "$_lookup_key" in
      tester_task_id)    _TESTER_TASK_ID="$_lookup_value" ;;
      tester_state)      _TESTER_STATUS="$_lookup_value" ;;
      tester_report_path) _TESTER_REPORT_PATH="$_lookup_value" ;;
      tester_task_found) _TESTER_TASK_FOUND="$_lookup_value" ;;
      tester_task_dir)   ;;
      mismatch_field)    _mismatch_field="$_lookup_value" ;;
      mismatch_raw)      _mismatch_raw="$_lookup_value" ;;
      mismatch_path)     _lookup_mismatches+=("${_mismatch_field}" "${_mismatch_raw}" "${_lookup_value}") ;;
      *)                 echo "  TESTER lookup:        ${_lookup_line}" >&2 ;;
    esac
  done

  # Read the report-level values the matrix's DONE rows consult, normalized,
  # plus the per-finding large-fix-effort flag — see
  # read_ship_policy_report_values (release_ship_policy_report.sh) for the
  # normalization rules and the per-finding Fix Effort read. Narration lines
  # (a value that normalized, or could not be parsed) belong on this step's
  # own output. Without a report every value stays at its "none" default.
  _TESTER_RECOMMENDATION_RAW="none"
  _TESTER_SYSTEMIC_RISK_RAW="none"
  _HAS_LARGE_FIX_EFFORT="no"
  if [[ -n "$_TESTER_REPORT_PATH" && -f "$_TESTER_REPORT_PATH" ]]; then
    local -a _values_lines=()
    local _values_line _values_key _values_value
    mapfile -t _values_lines < <(read_ship_policy_report_values "$_TESTER_REPORT_PATH" 2>&1)
    for _values_line in "${_values_lines[@]}"; do
      _values_key="${_values_line%%=*}"
      _values_value="${_values_line#*=}"
      case "$_values_key" in
        recommendation)       _TESTER_RECOMMENDATION="$_values_value" ;;
        recommendation_raw)   _TESTER_RECOMMENDATION_RAW="$_values_value" ;;
        systemic_risk)        _TESTER_SYSTEMIC_RISK="$_values_value" ;;
        systemic_risk_raw)    _TESTER_SYSTEMIC_RISK_RAW="$_values_value" ;;
        has_large_fix_effort) _HAS_LARGE_FIX_EFFORT="$_values_value" ;;
        *)                    echo "  Report reader:        ${_values_line}" >&2 ;;
      esac
    done
  fi

  echo "  TESTER task:         ${_TESTER_TASK_ID}"
  echo "  TESTER state:        ${_TESTER_STATUS}"
  echo "  TESTER report:       ${_TESTER_REPORT_PATH:-not found}"
  echo "  Recommendation:      ${_TESTER_RECOMMENDATION} (raw: ${_TESTER_RECOMMENDATION_RAW})"
  echo "  Systemic Risk:       ${_TESTER_SYSTEMIC_RISK} (raw: ${_TESTER_SYSTEMIC_RISK_RAW})"
  echo "  Has large fix effort: ${_HAS_LARGE_FIX_EFFORT}"

  # File the bug for every input the matrix could not read. A lookup field
  # that matched only after normalization is filed whatever the state; a
  # report value is filed only on a DONE task whose report exists, the one
  # case whose rows read those values (a missing report is verification
  # that did not run: release_verification_retry.sh requeues it). "none" on
  # a DONE task's Recommendation is a report that never
  # named a value and is filed as such; "none" on
  # Systemic Risk reads as not-high (the template's own default is low) and
  # is not a defect. Each filing narrates on stderr and prints the bug it
  # filed or cited; none can stop the release.
  local _mismatch_idx
  for (( _mismatch_idx=0; _mismatch_idx<${#_lookup_mismatches[@]}; _mismatch_idx+=3 )); do
    echo "  TESTER lookup:        ${_lookup_mismatches[_mismatch_idx]} matched only after normalization in ${_lookup_mismatches[_mismatch_idx+2]}: raw value '${_lookup_mismatches[_mismatch_idx+1]}'" >&2
    _cm_ship_policy_file_input_bug "lookup-field" "${_lookup_mismatches[_mismatch_idx]}" "${_lookup_mismatches[_mismatch_idx+1]}" "${_lookup_mismatches[_mismatch_idx+2]}"
  done
  if [[ "$(echo "$_TESTER_STATUS" | tr '[:upper:]' '[:lower:]')" == "done" && -n "$_TESTER_REPORT_PATH" ]]; then
    local _report_for_bug="$_TESTER_REPORT_PATH"
    if [[ "$_TESTER_RECOMMENDATION" == "unparseable" || "$_TESTER_RECOMMENDATION" == "none" ]]; then
      echo "  Recommendation:       cannot be read from ${_report_for_bug} (raw value '${_TESTER_RECOMMENDATION_RAW}'); the matrix floors the release to SHIP-WITH-CONCERNS and a bug is filed" >&2
      _cm_ship_policy_file_input_bug "report-value" "Recommendation" "${_TESTER_RECOMMENDATION_RAW}" "${_report_for_bug}"
    fi
    if [[ "$_TESTER_SYSTEMIC_RISK" == "unparseable" ]]; then
      echo "  Systemic Risk:        cannot be read from ${_report_for_bug} (raw value '${_TESTER_SYSTEMIC_RISK_RAW}'); the matrix floors the release to SHIP-WITH-CONCERNS and a bug is filed" >&2
      _cm_ship_policy_file_input_bug "report-value" "Systemic Risk" "${_TESTER_SYSTEMIC_RISK_RAW}" "${_report_for_bug}"
    fi
  fi

  # Read the regression/integrity-damage dimensions for the report's
  # systemic_risk=high finding(s) — see read_ship_policy_finding_dimensions's
  # header doc (release_ship_policy_report.sh) for the field contract. Default "unknown" (never "no"/"none")
  # when there is no report, so a report predating these fields still fails
  # loud on the systemic_risk=high row exactly as it did before.
  _TESTER_IS_REGRESSION="unknown"
  _TESTER_INTEGRITY_DAMAGE="unknown"
  if [[ -n "$_TESTER_REPORT_PATH" && -f "$_TESTER_REPORT_PATH" ]]; then
    # The reader prints its two values as the last line of stdout and
    # narrates on stderr ahead of it (a report that yields zero finding
    # blocks says so, naming the report path), so both streams are captured
    # together: the final line carries the values and every earlier line is
    # narration that belongs on this step's own output.
    local -a _dims_lines=()
    local _dims_narration
    mapfile -t _dims_lines < <(read_ship_policy_finding_dimensions "$_TESTER_REPORT_PATH" 2>&1)
    if (( ${#_dims_lines[@]} > 0 )); then
      read -r _TESTER_IS_REGRESSION _TESTER_INTEGRITY_DAMAGE <<< "${_dims_lines[-1]}"
      for _dims_narration in "${_dims_lines[@]:0:${#_dims_lines[@]}-1}"; do
        echo "  Finding reader:       ${_dims_narration}"
      done
    fi
  fi
  echo "  Regression:           ${_TESTER_IS_REGRESSION}"
  echo "  Integrity damage:     ${_TESTER_INTEGRITY_DAMAGE}"

  # Apply the ship-policy decision matrix (table-driven, single function, no scattered if-else).
  cm_verification_retry_read  # the RC's one verification requeue: available or spent
  local _report_found="yes"
  [[ "$_TESTER_TASK_FOUND" == "yes" && -z "$_TESTER_REPORT_PATH" ]] && _report_found="no"
  _SHIP_DECISION="$(cm_ship_policy "$_TESTER_STATUS" "$_TESTER_SYSTEMIC_RISK" "$_TESTER_RECOMMENDATION" "$_HAS_LARGE_FIX_EFFORT" "$_TESTER_TASK_FOUND" "$_TESTER_IS_REGRESSION" "$_TESTER_INTEGRITY_DAMAGE" "$_report_found" "$_VERIFICATION_RETRY")"
  echo "  Ship decision:       $_SHIP_DECISION"
  # Verification that did not run (requeue once, then NON-FUNCTIONAL) and an
  # unrecognised TESTER state (KNOWN-BUGS plus a bug): release_verification_retry.sh.
  cm_verification_retry_apply_decision
  if [[ "$_SHIP_DECISION" == "REQUEUE-VERIFICATION" || "$_SHIP_DECISION" == "VERIFICATION-PENDING" ]]; then
    [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && cm_release_decide_only_requeue
    _RELEASE_NOTES_STATUS=""
    return 0  # release.sh exits 4: nothing ships until the requeued TESTER task finishes
  fi
  cm_ship_posture_apply_decision  # sets _SHIP_HALT_KEY; may ship trigger 2/3 NON-FUNCTIONAL
  cm_verification_floor_unreadable_halt  # a HALT on any row but trigger 2/3 floors to KNOWN-BUGS

  # Determine release-notes Status field value from ship decision (set before any HALT check).
  # Exported so Step 11a can use it when generating release notes.
  _RELEASE_NOTES_STATUS="$(cm_ship_policy_notes_status "$_SHIP_DECISION")"

  # Resolve the SHIP-KNOWN-ISSUE causing bug(s) and their notes block (both
  # functions live in release_known_issue.sh). Empty for every other
  # decision, so neither can leak onto an ordinary ship. Read again by Step
  # 4e below and by cm_release_generate_notes in release_notes.sh — both
  # stages run in this same shell session.
  _KNOWN_ISSUE_BUG_FILES=()
  _KNOWN_ISSUE_NOTES_BLOCK=""
  if [[ "$_SHIP_DECISION" == "SHIP-KNOWN-ISSUE" ]]; then
    mapfile -t _KNOWN_ISSUE_BUG_FILES < <(read_ship_policy_known_issue_bug_files "${_TESTER_REPORT_PATH}" "${_CM_PROJECT_ROOT}/bugs")
    echo "  Known-issue bug(s) resolved: ${#_KNOWN_ISSUE_BUG_FILES[@]}"
    [[ "${#_KNOWN_ISSUE_BUG_FILES[@]}" -gt 0 ]] && _KNOWN_ISSUE_NOTES_BLOCK="$(build_known_issue_notes_block "${_KNOWN_ISSUE_BUG_FILES[@]}")"
  fi
  cm_ship_posture_resolve_known_issues
  cm_verification_retry_resolve_known_issues

  cm_build_bugs_skipped_ship_block "${_TESTER_REPORT_PATH}" "${_CM_PROJECT_ROOT}/bugs" "${_KNOWN_ISSUE_BUG_FILES[@]}"
  echo "  Skipped-bug pair(s) resolved: $(( ${#_SKIPPED_BUG_PAIRS[@]} / 2 ))"
  # Apply HALT decisions from the policy matrix, via _cm_apply_matrix_trigger
  # (release_operator_override.sh): only triggers 2 and 3 still reach here
  # (cm_verification_floor_unreadable_halt floored every other row), and
  # both pass under --force. The row is the one cm_ship_policy_halt_key named.
  if [[ "$_SHIP_DECISION" == "HALT" ]]; then
    case "$_SHIP_HALT_KEY" in
    cm-release.trigger-2.systemic-risk-high)
      _cm_apply_matrix_trigger \
        "cm-release.trigger-2.systemic-risk-high" \
        "Trigger 2: TESTER report systemic_risk=high for ${ACTIVE_RC} (task ${_TESTER_TASK_ID}) and the finding is not clear to ship: regression=${_TESTER_IS_REGRESSION} integrity=${_TESTER_INTEGRITY_DAMAGE} has_large_fix_effort=${_HAS_LARGE_FIX_EFFORT} — a regression, integrity damage, or a large fix effort each independently refuse the release; only regression=no plus integrity=none plus has_large_fix_effort=no ships as a known issue instead." \
        "Read ${_TESTER_REPORT_PATH:-the TESTER report for this RC} for the high-risk findings, fix or triage them, re-run TESTER, then re-invoke scripts/cm/release.sh." \
        "yes" ;;
    *)
      _cm_apply_matrix_trigger \
        "cm-release.trigger-3.serious-concerns-large-fix" \
        "Trigger 3: TESTER recommendation=SHIP-WITH-SERIOUS-CONCERNS and at least one finding has Fix Effort=large for ${ACTIVE_RC} — the scope is too large to auto-ship." \
        "Review the large-effort finding(s) in ${_TESTER_REPORT_PATH:-the TESTER report for this RC}, scope the fix work (or an explicit operator decision to proceed anyway), then re-invoke scripts/cm/release.sh." \
        "yes" ;;
    esac
  fi
  # A decide-only run ends at the decision; Steps 4b, 4e and 4f do not run.
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] && return 0

  echo "  Proceeding with release: $_SHIP_DECISION (release notes Status: ${_RELEASE_NOTES_STATUS})"
  echo ""

  # --- Step 4b: Pre-squash hook (if configured); HALT on failure. ---
  # Invoked via callback — see "Why a callback" in this file's header doc.
  # This preserves the original code's execution order (4c, 4d, 4b, 4e, 4f)
  # exactly, including which HALT fires first when more than one gate would
  # otherwise trip in the same run.
  "$pre_squash_hook_step_fn"

  # --- Step 4e: Stamp release-notes ## Status with the ship-policy decision ---
  # WRITER-authored notes on the RC branch carry a "## Status" placeholder
  # (PENDING-RELEASE, two-line or one-line "## Status: <value>" form). This step
  # replaces it -- or a concrete value other than the decision's -- with
  # _RELEASE_NOTES_STATUS (Step 4d), and commits on the RC branch so the squash
  # carries the stamped notes to main. No notes file: a no-op (Step 11a generates).
  # The placeholder checks read only the "## Status" section, outside HTML comments
  # (cm_release_notes_status_has_placeholder). A Status that already reads the
  # decision is left as written (cm_release_notes_keep_status), but the Known
  # Issues / Bugs Skipped blocks and the auto-ship lines still land, so both paths
  # ship the same records; re-runs leave the file byte-identical.
  # HALT triggers: the placeholder survives under ## Status after the stamp (stamp bug);
  # the stamp exits non-zero; no recognizable ## Status line found (malformed notes).
  echo "[Step 4e] Checking for WRITER-authored release notes to stamp..."
  local _STAMP_NOTES_FILE="$REPO_ROOT/release-notes/${ACTIVE_RC}.md"
  if [[ ! -f "$_STAMP_NOTES_FILE" ]]; then
    echo "[Step 4e] No WRITER-authored release notes found at release-notes/${ACTIVE_RC}.md — skipping stamp (Step 11a will auto-generate)."
  else
    # File exists — does ## Status hold the placeholder, or a value other than the decision's?
    if ! cm_release_notes_status_needs_stamp "$_STAMP_NOTES_FILE" "${_RELEASE_NOTES_STATUS}"; then
      if [[ "$_CM_NOTES_STATUS_VERDICT" == "no-section" ]]; then
        cm_halt \
          "cm-release.trigger-9.notes-missing-status-heading" \
          "Trigger 9: release-notes/${ACTIVE_RC}.md exists but has no recognizable '## Status' heading, so the release record cannot state the actual ship decision." \
          "Inspect ${_STAMP_NOTES_FILE}, add a '## Status' heading with the value ${_RELEASE_NOTES_STATUS}, commit it on the RC branch, then re-run scripts/cm/release.sh."
      fi
      cm_release_notes_keep_status "$_STAMP_NOTES_FILE" "${_RELEASE_NOTES_STATUS}" "${_KNOWN_ISSUE_NOTES_BLOCK}" "${_BUGS_SKIPPED_NOTES_BLOCK}"
    else
      # Placeholder or differing value — stamp. cm_stamp_release_notes_status also injects
      # non-empty "## Known Issues" / "## Bugs Skipped" blocks (see its doc).
      echo "[Step 4e] Stamping release-notes/${ACTIVE_RC}.md: ${_CM_NOTES_STATUS_FROM} -> ${_RELEASE_NOTES_STATUS}..."
      # Captured in-statement: under set -e a bare non-zero call would exit before the HALT below.
      local _stamp_py_rc=0
      cm_stamp_release_notes_status "$_STAMP_NOTES_FILE" "${_RELEASE_NOTES_STATUS}" "${_KNOWN_ISSUE_NOTES_BLOCK}" "${_BUGS_SKIPPED_NOTES_BLOCK}" \
        "${_CM_NOTES_STAMP_MODE}" || _stamp_py_rc=$?
      if [[ $_stamp_py_rc -ne 0 ]]; then
        cm_halt \
          "cm-release.trigger-9.stamp-step-failed" \
          "Trigger 9: the release-notes stamp step exited non-zero (rc=${_stamp_py_rc}) for release-notes/${ACTIVE_RC}.md — the ## Status value ${_CM_NOTES_STATUS_FROM} could not be replaced." \
          "Inspect ${_STAMP_NOTES_FILE} for a malformed '## Status' block, fix it by hand, then re-run scripts/cm/release.sh."
      fi
      # The stamp has rewritten the notes; until the commit below, a HALT's
      # footer names the file as modified and uncommitted (cm_halt).
      _CM_HALT_UNCOMMITTED_FILE="$_STAMP_NOTES_FILE"

      # Guard (BLOCK-WORTHY): the placeholder must be gone from ## Status after the stamp.
      if cm_release_notes_status_has_placeholder "$_STAMP_NOTES_FILE"; then
        cm_halt \
          "cm-release.trigger-9.placeholder-survived" \
          "Trigger 9: release-notes/${ACTIVE_RC}.md still contains the literal 'PENDING-RELEASE' placeholder after the stamp step ran — the stamp logic did not apply cleanly." \
          "Inspect ${_STAMP_NOTES_FILE}, manually replace PENDING-RELEASE with ${_RELEASE_NOTES_STATUS} under '## Status', commit it, then re-run scripts/cm/release.sh."
      fi

      # Guard: a ## Status heading, by the section reader's rule, survives the stamp.
      if ! cm_release_notes_has_status_heading "$_STAMP_NOTES_FILE"; then
        cm_halt \
          "cm-release.trigger-9.stamped-notes-missing-status-heading" \
          "Trigger 9: release-notes/${ACTIVE_RC}.md has no recognizable '## Status' heading after the stamp attempt." \
          "Inspect ${_STAMP_NOTES_FILE}, add a '## Status' heading with the value ${_RELEASE_NOTES_STATUS}, commit it, then re-run scripts/cm/release.sh."
      fi
    fi
    # One auto-ship line per stop the ship posture shipped through, under
    # "## Known Issues"; nothing under matrix (release_ship_posture.sh).
    cm_ship_posture_stamp_notes "$_STAMP_NOTES_FILE"

    echo "[Step 4e] Committing stamped release notes on RC branch..."
    git_step "git add release-notes stamp" git -C "$REPO_ROOT" add --force "release-notes/${ACTIVE_RC}.md"
    if git -C "$REPO_ROOT" diff --cached --quiet 2>/dev/null; then
      echo "[Step 4e] step 4e: already complete, continuing — release notes stamp commit already present (no staged changes)."
    else
      local _stamp_commit_out="" _stamp_commit_rc=0
      _stamp_commit_out="$(git -C "$REPO_ROOT" commit -m "Stamp release-notes/${ACTIVE_RC}.md ## Status: ${_RELEASE_NOTES_STATUS}" \
        -m "$(script_commit_trailer release-notes-status-stamp)" 2>&1)" || _stamp_commit_rc=$?
      if [[ $_stamp_commit_rc -ne 0 ]]; then
        echo "" >&2
        echo "ERROR: git commit release-notes stamp failed (rc=${_stamp_commit_rc})" >&2
        echo "$_stamp_commit_out" >&2
        # CENSUS-ANCHOR: release-ship-policy-stamp-commit-failure-01
        exit 1
      else
        echo "$_stamp_commit_out"
      fi
      echo "[Step 4e] Release notes stamped and committed on ${RC_BRANCH}."
    fi
    _CM_HALT_UNCOMMITTED_FILE=""
  fi

  # --- Step 4e (continued): stamp the known-issue carry-forward marker ---
  # Independent of notes-file existence above (the marker is a bugs-
  # directory write, not a notes write) so it lands on both notes paths.
  # Fires only on SHIP-KNOWN-ISSUE. Not committed to git: bugs/ is kanban
  # process state, not a path inside REPO_ROOT — same reasoning as
  # release_close.sh Step 16b's ## Fixed In writeback, which this step
  # otherwise mirrors (idempotent, tolerant, non-fatal on error).
  echo "[Step 4e] Stamping known-issue carry-forward marker on causing bug(s)..."
  if [[ "$_SHIP_DECISION" != "SHIP-KNOWN-ISSUE" ]]; then
    echo "[Step 4e] Ship decision is ${_SHIP_DECISION} — no carry-forward marker to write (the marker is exclusive to SHIP-KNOWN-ISSUE)."
  elif [[ "${#_KNOWN_ISSUE_BUG_FILES[@]}" -eq 0 ]]; then
    echo "[Step 4e] SHIP-KNOWN-ISSUE decision but no causing bug file resolved from the TESTER report's Filed As field(s) — no marker written." >&2
  else
    ( set +e; cm_stamp_known_issue_marker "$ACTIVE_RC" "${_KNOWN_ISSUE_BUG_FILES[@]}" ) \
      || echo "[Step 4e] WARNING: known-issue carry-forward marker write encountered an error — release continues." >&2
  fi

  # --- Step 4f: Squash pollution guard ---
  # Before squashing, inspect the set of files that the RC branch introduces
  # relative to the squash target (main).  Flag any file matching a
  # non-source / stray pattern:
  #
  #   (a) repo-root artifacts/          — task scratch escaped to wrong location
  #   (c) task-ID-named paths at repo   — CODER/TESTER/etc. dirs outside
  #       root or outside projects/*/   projects/<name>/tasks/
  #   (d) PRIORITY-*.md outside         — priority-intake files outside their
  #       projects/<name>/priority/       sanctioned project priority/ directory
  #   (e) v[0-9]*.md outside            — version-named requirements-intake files
  #       projects/<name>/requirements/   (vX.Y.Z-<slug>.md) outside it and release-notes/
  #
  # Legitimate paths that MUST pass silently:
  #   projects/<name>/artifacts/**        — document deliverables
  #   projects/<name>/tasks/*/artifacts/**— per-task outputs
  #   projects/<name>/priority/PRIORITY-*.md  — correctly-placed priority files
  #   projects/<name>/requirements/v[0-9]*.md — correctly-placed requirements files
  #   release-notes/v[0-9]*.md            — a release's own notes, at the repo root
  #   team/templates/**                  — template source tree: scaffolding, not intake strays
  #
  # Default mode: warn loudly (POLLUTION-GUARD WARN) for each flagged path.
  # Strict mode  (CM_SQUASH_STRICT_POLLUTION_GUARD=true): cm_halt after listing
  # all flagged paths.
  #
  # The guard logs to stdout so the release log captures every flagged path.
  # No files are modified or removed — the guard is observation-only.
  echo "[Step 4f] Running squash pollution guard on ${RC_BRANCH}..."
  local _guard_flagged=()
  local _guard_diff_base=""

  # Compute the merge-base of main and RC so the diff covers exactly
  # what the squash would commit (files introduced or changed on the RC).
  _guard_diff_base="$(git -C "$REPO_ROOT" merge-base "$MAIN_BRANCH" "$RC_BRANCH" 2>/dev/null || true)"
  if [[ -z "$_guard_diff_base" ]]; then
    echo "[Step 4f] WARNING: could not compute merge-base for pollution guard; skipping path scan." >&2
  else
    local _gpath _basename_gpath_d _basename_gpath_e
    while IFS= read -r _gpath; do
      [[ -z "$_gpath" ]] && continue

      # --- Templates tree: location-based exclusion ---
      # Files under team/templates/ are framework scaffolding (source), not
      # deposited intake items.  Skip all pattern checks for this tree so that
      # legitimate template files (BUG-TEMPLATE.md, PRIORITY-TEMPLATE.md, etc.)
      # are never flagged — regardless of their names.  A real intake stray
      # deposited in an actual intake/backlog directory will NOT match this
      # prefix and will still be caught by the patterns below.
      if [[ "$_gpath" == team/templates/* ]]; then
        continue
      fi

      # --- Pattern (a): repo-root artifacts/ tree ---
      # Any path starting with "artifacts/" at the repo root is stray.
      # Legitimate: projects/<name>/artifacts/ (starts with "projects/")
      if [[ "$_gpath" == artifacts/* ]]; then
        _guard_flagged+=("$_gpath  [stray: repo-root artifacts/]")
        continue
      fi

      # --- Pattern (c): task-ID-named dirs outside projects/<name>/tasks/ ---
      # Matches the canonical task-ID shape: ROLE-YYYYMMDD-NNN-slug
      # Legitimate: projects/<name>/tasks/ROLE-YYYYMMDD-NNN-slug/
      # Stray: ROLE-YYYYMMDD-NNN-slug/ at repo root OR under team/ etc.
      if grep -qE '^[A-Z]+-[0-9]{8}-[0-9]+-[a-z0-9-]+/' <<< "$_gpath" ; then
        _guard_flagged+=("$_gpath  [stray: task-ID-named path outside projects/<name>/tasks/]")
        continue
      fi
      if grep -qE '^team/[A-Z]+-[0-9]{8}-[0-9]+-[a-z0-9-]+/' <<< "$_gpath" ; then
        _guard_flagged+=("$_gpath  [stray: task-ID-named path under team/ (outside projects/<name>/tasks/)]")
        continue
      fi

      # --- Pattern (d): PRIORITY-*.md misplaced intake files ---
      # Sanctioned location: projects/<name>/priority/PRIORITY-*.md
      # Any PRIORITY-*.md outside projects/<name>/priority/ is stray.
      _basename_gpath_d="$(basename "$_gpath")"
      if [[ "$_basename_gpath_d" == PRIORITY-*.md ]]; then
        if [[ "$_gpath" != projects/*/priority/PRIORITY-*.md ]]; then
          _guard_flagged+=("$_gpath  [stray: priority-intake file outside projects/<name>/priority/]")
          continue
        fi
      fi

      # --- Pattern (e): version-named requirements intake files (vX.Y.Z-<slug>.md) ---
      # Only a v-then-digit basename is version-shaped; docs/vocabulary.md is not.
      # Any v[0-9]*.md outside projects/<name>/requirements/ and root release-notes/ is stray.
      _basename_gpath_e="$(basename "$_gpath")"
      if [[ "$_basename_gpath_e" == v[0-9]*.md ]]; then
        if [[ "$_gpath" != projects/*/requirements/v[0-9]*.md && "$_gpath" != release-notes/v[0-9]*.md ]]; then
          _guard_flagged+=("$_gpath  [stray: requirements-intake file outside projects/<name>/requirements/]")
          continue
        fi
      fi

    done < <(git -C "$REPO_ROOT" diff --name-only "$_guard_diff_base" "$RC_BRANCH" -- 2>/dev/null)
  fi

  if [[ "${#_guard_flagged[@]}" -gt 0 ]]; then
    echo "" >&2
    echo "[cm-release] POLLUTION-GUARD: ${#_guard_flagged[@]} stray path(s) detected in squash set for ${ACTIVE_RC}:" >&2
    local _gf
    for _gf in "${_guard_flagged[@]}"; do
      echo "[cm-release] POLLUTION-GUARD WARN:  ${_gf}" >&2
    done
    echo "[cm-release] POLLUTION-GUARD: These paths will be committed into release history unless removed before squash." >&2
    echo "[cm-release] POLLUTION-GUARD: To prevent absorption: operator should remove/unstage the stray files and re-run." >&2
    echo "[cm-release] POLLUTION-GUARD: Set CM_SQUASH_STRICT_POLLUTION_GUARD=true to halt instead of warn." >&2
    echo ""
    if [[ "${CM_SQUASH_STRICT_POLLUTION_GUARD:-false}" == "true" ]]; then
      # BLOCK-WORTHY (trigger 10): stray paths stay out of release history; --inbox writes the inbox too.
      cm_halt \
        "cm-release.trigger-10.pollution-guard-strict" \
        "Trigger 10: the squash pollution guard (strict mode) found ${#_guard_flagged[@]} stray path(s) that would be absorbed into release history by squashing ${ACTIVE_RC}." \
        "Remove or unstage the stray path(s) listed above from ${RC_BRANCH}, commit the cleanup, then re-run scripts/cm/release.sh (or set CM_SQUASH_STRICT_POLLUTION_GUARD=false to warn instead of halt)." --inbox
    fi
  else
    echo "[Step 4f] Squash pollution guard: no stray paths detected — proceeding."
  fi
}
