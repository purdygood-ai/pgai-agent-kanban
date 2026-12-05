#!/usr/bin/env bash
# team/scripts/lib/cleanup_result.sh
# The one result line a completed cleanup run writes, shared by
# cleanup.sh and cleanup_logs.sh.
#
# Each completed run ends its output with one timestamped line,
#   [<ISO-8601>] cleanup: result: <text>        (cleanup.sh)
#   [<ISO-8601>] cleanup_logs: result: <text>   (cleanup_logs.sh)
# which the schedule window's status band (scripts/dashboard/status-band.sh)
# shows as the cleanup row's LAST RESULT, as a wake's "done:" line is shown
# for a pipeline role. <text> is short enough for that column:
#   "nothing to do"     -- the run changed nothing
#   "cleaned <N>"       -- the run deleted, rotated, archived or purged N items
#   "would clean <N>"   -- a --dry-run that would have changed N items
#   "<F> of <P> failed" -- F of the P per-project runs failed (cleanup.sh
#                          without --project)
# and a run that stops on a failure of its own names it ("temp purge
# failed", "log bounds failed").
#
# A run that finishes inside another one adds its item count to the
# enclosing run's total through a tally file: the enclosing run names it in
# _PGAI_CLEANUP_RESULT_TALLY, each run inside appends its count as one
# line, and the enclosing run sums the lines. cleanup.sh without --project
# tallies its per-project runs this way; cleanup_logs.sh tallies the
# cleanup.sh --temp-only run it starts.
#
# Functions:
#   cleanup_result_text <count> <dry_run>  -- print the <text> for a run that
#                                             changed <count> items; <dry_run>
#                                             is true or false
#   cleanup_result_tally_add <count>       -- append <count> to the file
#                                             _PGAI_CLEANUP_RESULT_TALLY names,
#                                             when it names one
#   cleanup_result_tally_sum <file>        -- print the sum of the whole
#                                             numbers in <file>, one per line;
#                                             0 for a missing or empty file

cleanup_result_text() {
  local count="${1:-0}" dry_run="${2:-false}"
  [[ "$count" =~ ^[0-9]+$ ]] || count=0
  if (( count == 0 )); then
    printf 'nothing to do\n'
  elif [[ "$dry_run" == "true" ]]; then
    printf 'would clean %s\n' "$count"
  else
    printf 'cleaned %s\n' "$count"
  fi
}

cleanup_result_tally_add() {
  local count="${1:-0}" tally="${_PGAI_CLEANUP_RESULT_TALLY:-}"
  [[ -n "$tally" ]] || return 0
  [[ "$count" =~ ^[0-9]+$ ]] || count=0
  printf '%s\n' "$count" >> "$tally" 2>/dev/null || true
}

cleanup_result_tally_sum() {
  local tally="${1:-}" line total=0
  if [[ -n "$tally" && -r "$tally" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line//[[:space:]]/}"
      [[ "$line" =~ ^[0-9]+$ ]] && total=$(( total + 10#$line ))
    done < "$tally"
  fi
  printf '%s\n' "$total"
}
