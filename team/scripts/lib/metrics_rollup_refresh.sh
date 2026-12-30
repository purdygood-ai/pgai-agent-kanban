#!/usr/bin/env bash
# team/scripts/lib/metrics_rollup_refresh.sh
#
# Refreshes a per-RC metrics rollup when a task's tokens.json lands after
# that rollup was already written.
#
# WHY THIS EXISTS
# ---------------
# The per-RC rollup (projects/<name>/metrics/rc/<version>.json) is written
# by metrics_aggregator.py from release finalize, and the aggregator counts
# only the tasks that already have an artifacts/tokens.json at that moment.
# The wake driver writes a task's tokens.json after its agent session ends,
# so the CM release task that runs finalize is, by construction, never in
# the rollup it just wrote: its usage lands minutes later, and every shipped
# RC under-counted CM by one task, with that task's tokens and wall time
# missing. Any other task attributed to an RC whose rollup already exists
# (a straggler finishing after ship) is missed the same way.
#
# WHAT IT DOES
# ------------
#   metrics_rollup_refresh_for_task <task_dir> <kanban_root> <project_name>
#
#   1. Reads "## Release Version" from <task_dir>/README.md -- the same
#      field metrics_aggregator.py attributes tasks by. No README, no
#      field, or a value of "none": nothing to do, return 0 silently.
#   2. Looks for <kanban_root>/projects/<project_name>/metrics/rc/<version>.json.
#      Absent: the RC has not been finalized yet; finalize will write the
#      rollup and it will already include this task. Return 0 silently.
#   3. Present: re-run the aggregator for that version so the rollup is
#      recomputed from every tokens.json now on disk, this task's included.
#      A task the rollup counted whose folder was purged since stays
#      counted from the rollup's own saved "task_figures".
#      The existing rollup's own "workflow_type" is read and passed back
#      through --workflow-type so a document-workflow rollup is not flipped
#      to the aggregator's "release" default by the refresh.
#   4. The token-usage roll-up the cost report reads,
#      <kanban_root>/projects/<project_name>/usage/rc/<version>-tokens.json,
#      gets the same treatment before step 2: present, it is rebuilt by
#      aggregate_tokens.py --rc <version>, so cost-report.sh --rc and
#      metrics-report.sh --rc count the same tasks. Absent, nothing is done.
#      It is checked on its own, whether or not the metrics rollup exists.
#
# The aggregators invoked are the copies in this file's own tree
# ("${_METRICS_ROLLUP_REFRESH_LIB_DIR}/metrics_aggregator.py" and
# "<tree>/pm-agent/aggregate_tokens.py", two levels above this file) -- each
# tree finds itself; the live install and a dev tree each run their own copy.
#
# Always returns 0. A failed token-usage refresh narrates one
# "[metrics] WARNING" line naming the roll-up and the by-hand command, and
# leaves that roll-up as it was. A failed metrics refresh -- the aggregator
# missing from beside this file, or exiting non-zero -- narrates one
# "[metrics] WARNING" line
# on stderr, leaves one operator inbox entry naming the rollup, the cause
# (a missing aggregator's path included) and the command that re-runs the
# refresh by hand (operator_inbox_notice, --once: a re-run meeting the same
# failure adds no second entry), and leaves the previously written rollup
# in place -- the task's own outcome
# never depends on metrics succeeding, exactly as release finalize's own
# metrics step is non-blocking. All narration goes to stderr; the caller
# decides where it lands (the wake driver appends it to the task log).
#
# What it deliberately does NOT do:
#   - It never scans for stale rollups. Only a tokens.json written while
#     this refresh is live triggers it; rollups written earlier keep their
#     finalize-time contents (metrics_aggregator.py, "BACKFILL DECISION").
#   - It never touches metrics/history.csv. That file is append-only and
#     its writer skips an RC that already has a row, so the row appended
#     at finalize keeps the finalize-time figures (docs/OPERATIONS.md,
#     "Cumulative history.csv").
#
# Dependencies: bash 4+, python3 (the aggregator), pp_run_ops for the
# workflow_type read (pgai_agent_kanban.lib.json_field), read_md_field
# (md_field.sh) for the Release Version read and operator_inbox_notice
# (operator_inbox_notice.sh) for the failed-refresh entry, all self-sourced
# below; safe to source standalone.

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it, which names the files
# sourced from beside it.
_METRICS_ROLLUP_REFRESH_SOURCE_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_METRICS_ROLLUP_REFRESH_SOURCE_DIR}" == "${BASH_SOURCE[0]}" ]] && _METRICS_ROLLUP_REFRESH_SOURCE_DIR="."
# shellcheck source=path_builtins.sh
source "${_METRICS_ROLLUP_REFRESH_SOURCE_DIR}/path_builtins.sh"
path_dirname_into _METRICS_ROLLUP_REFRESH_SOURCE_DIR "${BASH_SOURCE[0]}"
if ! declare -F pp_run_ops >/dev/null 2>&1; then
  # shellcheck source=pp_run_ops.sh
  source "${_METRICS_ROLLUP_REFRESH_SOURCE_DIR}/pp_run_ops.sh"
fi
# shellcheck source=md_field.sh
source "${_METRICS_ROLLUP_REFRESH_SOURCE_DIR}/md_field.sh"
# shellcheck source=operator_inbox_notice.sh
source "${_METRICS_ROLLUP_REFRESH_SOURCE_DIR}/operator_inbox_notice.sh"
unset _METRICS_ROLLUP_REFRESH_SOURCE_DIR

# This file's directory, as an absolute path resolved once at load (empty
# when it cannot be entered): no function depends on the caller's current
# directory or on whether this file was named by a relative path.
path_abs_dir_into _METRICS_ROLLUP_REFRESH_LIB_DIR "${BASH_SOURCE[0]}" 2>/dev/null || _METRICS_ROLLUP_REFRESH_LIB_DIR=""

# ---------------------------------------------------------------------------
# _metrics_rollup_read_release_version <readme_path>
#
# Prints the value under "## Release Version" in <readme_path>, or nothing.
# The field is read by read_md_field --value, the section reader's own
# reading of a task README (the one metrics_aggregator.py's
# task_status.section_value read shares): the heading may carry trailing
# whitespace, any number of blank lines may separate it from its value, the
# value is trimmed of surrounding whitespace (including a CR), and an empty
# field never reads the next section's first line as its value.
# ---------------------------------------------------------------------------
_metrics_rollup_read_release_version() {
  read_md_field --value "$1" "Release Version" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _metrics_rollup_inbox_notice <task_dir> <kanban_root> <project_name>
#     <version> <rollup> <aggregator> <workflow_type> <cause>
#
# One operator inbox entry for a refresh that did not happen, sourced as the
# task whose tokens.json landed. <cause> says why ("the aggregator exited
# 3"); the entry names <rollup> and the shell-quoted aggregator command that
# re-runs the refresh. Narrates the entry ID, or why none was written, on
# stderr; always returns 0.
# ---------------------------------------------------------------------------
_metrics_rollup_inbox_notice() {
  local task_dir="$1" kanban_root="$2" project_name="$3" version="$4"
  local rollup="$5" aggregator="$6" workflow_type="$7" cause="$8"
  local by_hand entry
  by_hand="python3 $(printf '%q' "$aggregator") --project $(printf '%q' "$project_name") --rc $(printf '%q' "$version") --kanban-root $(printf '%q' "$kanban_root") --workflow-type $(printf '%q' "$workflow_type")"
  if entry="$(operator_inbox_notice "$kanban_root" "$project_name" "$(basename "$task_dir")" \
      "The metrics rollup ${rollup} was not refreshed after $(basename "$task_dir") landed its tokens.json: ${cause}. Re-run the refresh by hand?" \
      "The rollup keeps its finalize-time contents, so ${version}'s metrics leave out this task's tokens and wall time; the task's own result is unaffected." \
      "Run \`${by_hand}\`. List this entry with \`$(printf '%q' "${kanban_root}/scripts/inbox.sh") --project $(printf '%q' "$project_name") list\` and close it with the same script's close command.")"; then
    echo "[metrics] Operator inbox: ${entry} records the refresh that failed." >&2
  else
    echo "[metrics] WARNING: ${entry}" >&2
  fi
  return 0
}

# ---------------------------------------------------------------------------
# _metrics_rollup_refresh_usage <task_dir> <kanban_root> <project_name> <version>
#
# Step 4 of the file header: rebuilds usage/rc/<version>-tokens.json with
# aggregate_tokens.py when that roll-up exists. Narrates on stderr only;
# always returns 0.
# ---------------------------------------------------------------------------
_metrics_rollup_refresh_usage() {
  local task_dir="$1" kanban_root="$2" project_name="$3" version="$4"
  local usage_rollup="${kanban_root}/projects/${project_name}/usage/rc/${version}-tokens.json"
  [[ -f "$usage_rollup" ]] || return 0

  local aggregator="${_METRICS_ROLLUP_REFRESH_LIB_DIR%/*/*}/pm-agent/aggregate_tokens.py"
  local by_hand
  by_hand="python3 $(printf '%q' "$aggregator") --project $(printf '%q' "$project_name") --rc $(printf '%q' "$version") --kanban-root $(printf '%q' "$kanban_root")"
  if [[ -z "$_METRICS_ROLLUP_REFRESH_LIB_DIR" || ! -f "$aggregator" ]]; then
    # CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- the token-usage
    # roll-up keeps its earlier contents; the task's result is unaffected.
    echo "[metrics] WARNING: usage roll-up refresh for ${version} skipped: aggregate_tokens.py not found at ${aggregator}; ${usage_rollup} keeps its earlier contents" >&2
    return 0
  fi

  echo "[metrics] usage roll-up refresh: $(basename "$task_dir") landed tokens.json for ${version}; recomputing ${usage_rollup}" >&2
  local refresh_rc=0
  (
    set +e
    python3 "$aggregator" \
      --project     "$project_name" \
      --rc          "$version" \
      --kanban-root "$kanban_root" \
      2>&1 | sed 's/^/[metrics] /' >&2
    exit "${PIPESTATUS[0]}"
  ) || refresh_rc=$?
  if [[ $refresh_rc -ne 0 ]]; then
    # CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- a failed
    # refresh is a metrics-quality finding; the earlier roll-up stays.
    echo "[metrics] WARNING: usage roll-up refresh for ${version} exited with code ${refresh_rc}; ${usage_rollup} keeps its earlier contents. Re-run by hand: ${by_hand}" >&2
  fi
  return 0
}

# ---------------------------------------------------------------------------
# metrics_rollup_refresh_for_task <task_dir> <kanban_root> <project_name>
#
# See the file header for the contract. Prints narration to stderr only;
# stdout stays empty. Always returns 0.
# ---------------------------------------------------------------------------
metrics_rollup_refresh_for_task() {
  local task_dir="${1:-}"
  local kanban_root="${2:-}"
  local project_name="${3:-}"

  if [[ -z "$task_dir" || -z "$kanban_root" || -z "$project_name" ]]; then
    echo "[metrics] rollup refresh skipped: task_dir='${task_dir}' kanban_root='${kanban_root}' project='${project_name}' -- all three are required" >&2
    return 0
  fi

  local readme="${task_dir}/README.md"
  [[ -f "$readme" ]] || return 0

  local version
  version="$(_metrics_rollup_read_release_version "$readme")"
  if [[ -z "$version" || "$version" == "none" ]]; then
    return 0
  fi
  [[ "$version" == v* ]] || version="v${version}"

  _metrics_rollup_refresh_usage "$task_dir" "$kanban_root" "$project_name" "$version"

  local rollup="${kanban_root}/projects/${project_name}/metrics/rc/${version}.json"
  [[ -f "$rollup" ]] || return 0

  # Preserve the rollup's own workflow_type across the refresh; a rollup
  # whose field cannot be read is refreshed under the aggregator's default.
  # Read before the aggregator check so a missing aggregator's inbox entry
  # carries the complete by-hand command.
  local workflow_type
  workflow_type="$(pp_run_ops pgai_agent_kanban.lib.json_field --file --string-only --default release \
    "$rollup" workflow_type 2>/dev/null)" || workflow_type=""
  [[ -n "$workflow_type" ]] || workflow_type="release"

  local aggregator
  aggregator="${_METRICS_ROLLUP_REFRESH_LIB_DIR}/metrics_aggregator.py"
  if [[ ! -f "$aggregator" ]]; then
    # CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- an install
    # missing its aggregator stops refreshing rollups; the finalize-time
    # rollup is still valid and the task's result is unaffected.
    echo "[metrics] WARNING: rollup refresh for ${version} skipped: aggregator not found at ${aggregator}; ${rollup} keeps its finalize-time contents" >&2
    _metrics_rollup_inbox_notice "$task_dir" "$kanban_root" "$project_name" "$version" "$rollup" \
      "$aggregator" "$workflow_type" "the aggregator ${aggregator} is missing (reinstall the kanban so that file is present)"
    return 0
  fi

  echo "[metrics] rollup refresh: $(basename "$task_dir") landed tokens.json for ${version}; recomputing ${rollup}" >&2

  local refresh_rc=0
  (
    set +e
    python3 "$aggregator" \
      --project       "$project_name" \
      --rc            "$version" \
      --kanban-root   "$kanban_root" \
      --workflow-type "$workflow_type" \
      2>&1 | sed 's/^/[metrics] /' >&2
    exit "${PIPESTATUS[0]}"
  ) || refresh_rc=$?

  if [[ $refresh_rc -ne 0 ]]; then
    # CENSUS CLASS: CONVERT (docs/blocking-site-census.md) -- a refresh that
    # fails is a metrics-quality finding. The rollup written at finalize is
    # still on disk and still valid; the task's result is unaffected.
    _metrics_rollup_inbox_notice "$task_dir" "$kanban_root" "$project_name" "$version" "$rollup" \
      "$aggregator" "$workflow_type" "the aggregator exited ${refresh_rc}"
    echo "[metrics] WARNING: rollup refresh for ${version} exited with code ${refresh_rc}; ${rollup} keeps its finalize-time contents. Re-run by hand: python3 ${aggregator} --project ${project_name} --rc ${version} --kanban-root ${kanban_root} --workflow-type ${workflow_type}" >&2
  fi
  return 0
}
