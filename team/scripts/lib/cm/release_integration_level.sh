#!/usr/bin/env bash
# team/scripts/lib/cm/release_integration_level.sh
#
# CM release integration-level record: the integration test level the TESTER
# verified this release at, recorded -- never judged -- in the per-RC
# release-state JSON and printed in the closing summary. Sourced by
# cm/release.sh and by release_close.sh, whose Step 13d reads the level and
# writes the per-RC JSON here, whose Step 14 rewrites that JSON here after a
# successful push, and whose closing summary prints the line below.
#
# Reporting only. The ship-policy matrix, the release-notes status and the
# exit codes never read what this file resolves; nothing here writes release
# notes or release-state.md; and nothing here stops, fails or delays the
# release -- an unreadable source reads as the next one down.
#
# Where the level comes from (the first source that reads wins)
# ------------------------------------------------------------
#   1. The TESTER task's artifacts/integration-level.txt: the level record
#      run-gated-suites.sh writes, one line "<level> <not-run count>", the
#      count a whole number or "unknown". Recorded as written: the level is
#      its first word, lowercased; a count that is not a whole number reads
#      "unknown". A file whose first word is not a word of letters is
#      passed over.
#   2. The TESTER report's "## Integration Tests" field,
#      "<level>; <N|unknown> not run", read by the one report parser
#      (pgai_agent_kanban.reports.tester_report --integration-tests).
#   3. Neither: the level is "not reported".
# The TESTER task is the one Step 4d's ship decision read (_TESTER_TASK_ID,
# which the close marker keeps for a resumed close; "none" means there was
# none); its folder is the live one, else the archived one a delete moved it
# to (read_ship_policy_tester_task_dir). With _TESTER_TASK_ID unset -- a
# caller that never ran Step 4d -- it is located the way Step 4d locates it,
# through read_ship_policy_tester_lookup (release_ship_policy_report.sh).
#
# Public entry points
# -------------------
#   cm_release_integration_level_read
#       Sets _CM_INTEGRATION_LEVEL (the level as recorded, or "not reported")
#       and _CM_INTEGRATION_NOT_RUN (a whole number, "unknown", or empty when
#       not reported), and narrates where it read them in one line. Does
#       nothing when _CM_INTEGRATION_LEVEL is already set: a resumed close
#       restores both from the close marker (release_close_marker.sh saves
#       them with the step outcomes). Always returns 0.
#   cm_release_record_shipped_state_json
#       Writes closed_at (now, UTC) and outcome=shipped into the per-RC JSON,
#       $KANBAN_ROOT/projects/$PROJECT_NAME/release-state/$ACTIVE_RC.json,
#       through write_rc_state.py ship; once the level has been read it also
#       records integration_tests {level, not_run}, not_run null when
#       "unknown" or not reported. A failed write is one WARNING on stderr
#       and the release continues. Always returns 0.
#   cm_release_integration_verification_line
#       Prints the closing summary's line, reading the level first when
#       nothing has read it yet:
#         "  - Verification: integration tests at level <level>, <N> not run."
#         "  - Verification: integration tests not reported."
#
# Globals read: KANBAN_ROOT, PROJECT_NAME, ACTIVE_RC, _CM_PROJECT_ROOT (else
# $KANBAN_ROOT/projects/$PROJECT_NAME), RELEASE_STATE (optional, scopes the
# lookup to the RC's current open), _TESTER_TASK_ID (optional).
# Dependencies: python3; pp_run_ops, read_ship_policy_tester_lookup and
# read_ship_policy_tester_task_dir, through release_ship_policy_report.sh,
# sourced below. No inline Python.

# Guard against double-sourcing.
if declare -F cm_release_integration_level_read >/dev/null 2>&1; then
  return 0
fi

# shellcheck source=release_ship_policy_report.sh
source "$(dirname "${BASH_SOURCE[0]}")/release_ship_policy_report.sh"

# Helper: print "<level> <count>" from a level record file, or status 1 when
# it is missing, unreadable or not a level record. Usage: <path>
_cm_release_integration_level_record() {
  local path="$1" level="" count=""
  [[ -f "$path" && -r "$path" ]] || return 1
  read -r level count _ < "$path" || true
  level="${level%$'\r'}" count="${count%$'\r'}"
  level="${level,,}"
  [[ "$level" =~ ^[a-z]+$ ]] || return 1
  if [[ "$count" =~ ^[0-9]+$ ]]; then
    count="$((10#$count))"
  else
    count="unknown"
  fi
  printf '%s %s\n' "$level" "$count"
}

# Helper: the TESTER task folder this release was verified by, or nothing.
_cm_release_integration_tester_dir() {
  local tasks_dir="${_CM_PROJECT_ROOT:-${KANBAN_ROOT}/projects/${PROJECT_NAME}}/tasks" line
  if [[ -n "${_TESTER_TASK_ID:-}" ]]; then
    [[ "$_TESTER_TASK_ID" == "none" ]] || read_ship_policy_tester_task_dir "$tasks_dir" "$_TESTER_TASK_ID"
    return 0
  fi
  while IFS= read -r line; do
    [[ "$line" == tester_task_dir=?* ]] && printf '%s\n' "${line#tester_task_dir=}"
  done < <(read_ship_policy_tester_lookup "$tasks_dir" "$ACTIVE_RC" "${RELEASE_STATE:-}" 2>/dev/null)
  return 0
}

cm_release_integration_level_read() {
  [[ -z "${_CM_INTEGRATION_LEVEL:-}" ]] || return 0
  local task_dir record="" from="no TESTER task, level record or report field"
  task_dir="$(_cm_release_integration_tester_dir)"
  if [[ -n "$task_dir" ]]; then
    local level_file="${task_dir}/artifacts/integration-level.txt" report="${task_dir}/artifacts/report.md"
    from="neither ${level_file} nor a '## Integration Tests' field in ${report}"
    if record="$(_cm_release_integration_level_record "$level_file")"; then
      from="$level_file"
    elif [[ -f "$report" ]]; then
      record="$(pp_run_ops pgai_agent_kanban.reports.tester_report "$report" --integration-tests 2>/dev/null)" || record=""
      if [[ -n "$record" && "$record" != "none" ]]; then
        from="the '## Integration Tests' field of ${report}"
      else
        record=""
      fi
    fi
  fi
  if [[ -n "$record" ]]; then
    _CM_INTEGRATION_LEVEL="${record%% *}"
    _CM_INTEGRATION_NOT_RUN="${record#* }"
    echo "  Integration tests:   level ${_CM_INTEGRATION_LEVEL}, ${_CM_INTEGRATION_NOT_RUN} not run (from ${from}; recorded only)"
  else
    _CM_INTEGRATION_LEVEL="not reported"
    _CM_INTEGRATION_NOT_RUN=""
    echo "  Integration tests:   not reported (${from}; recorded only)"
  fi
  return 0
}

cm_release_record_shipped_state_json() {
  _rc_state_dir="${KANBAN_ROOT}/projects/${PROJECT_NAME}/release-state"
  _rc_state_json="${_rc_state_dir}/${ACTIVE_RC}.json"
  _closed_at_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  local -a integration_args=()
  if [[ -n "${_CM_INTEGRATION_LEVEL:-}" ]]; then
    integration_args=(--integration-level "$_CM_INTEGRATION_LEVEL")
    [[ -z "${_CM_INTEGRATION_NOT_RUN:-}" ]] || integration_args+=(--integration-not-run "$_CM_INTEGRATION_NOT_RUN")
  fi
  mkdir -p "$_rc_state_dir" 2>/dev/null || true
  pp_run_ops pgai_agent_kanban.cm.write_rc_state ship \
      "$_rc_state_json" "$ACTIVE_RC" "$_closed_at_utc" ${integration_args[@]+"${integration_args[@]}"} 2>&1 || \
    echo "[cm-release] WARNING: could not update per-RC release-state JSON at $_rc_state_json" >&2
  return 0
}

cm_release_integration_verification_line() {
  cm_release_integration_level_read >/dev/null
  if [[ "$_CM_INTEGRATION_LEVEL" == "not reported" ]]; then
    echo "  - Verification: integration tests not reported."
  else
    echo "  - Verification: integration tests at level ${_CM_INTEGRATION_LEVEL}, ${_CM_INTEGRATION_NOT_RUN} not run."
  fi
  return 0
}
