#!/usr/bin/env bash
# schedule_text.sh — the schedule text the dashboard's schedule readers parse.
#
# Provides two functions:
#
#   dashboard_schedule_text <kanban_root> [<cron_parser_path>]
#
#     Prints the text the dashboard's next-firing and status readers parse
#     as a crontab: the lines of "${PGAI_CRONTAB_CMD:-crontab} -l" that
#     belong to <kanban_root> -- another install's kanban job lines are
#     dropped (a script path under another root, or a relative one with no
#     "cd <kanban_root> &&" before it) -- unless they schedule no kanban
#     entry and
#     <kanban_root>/pseudocron.cfg exists, in which case the pseudocron
#     schedule written as crontab lines
#     (pgai_agent_kanban/dashboard/schedule_text.py). Python starts only when
#     the crontab is not empty or pseudocron.cfg exists; a failed read prints
#     the crontab text. Always returns 0. <cron_parser_path> defaults to
#     pm-agent/lib/cron_parser.py beside this tree. When that pseudocron
#     schedule is the answer, no crontab job line runs a script of
#     <kanban_root> and its scheduler lock is not held (read, never taken),
#     the text ends with one comment line saying the bundled scheduler is not
#     running; every cron parser skips it, so the rows stay the same.
#
#   dashboard_schedule_stopped_notice <schedule_text>
#
#     When <schedule_text> (what dashboard_schedule_text printed) ends with
#     that comment line, sets DASHBOARD_SCHEDULE_STOPPED_NOTICE to the notice
#     a pane shows in place of next runs -- the scheduler is not running and
#     the command that starts it -- and returns 0; else sets it to "" and
#     returns 1. Called directly (not in "$(...)"), it starts no process.
#
# Every reader that used to run "crontab -l" itself calls this instead, so
# they all read the same schedule.
#
# Safety: no top-level side effects when sourced beyond loading
# lib/pp_run_ops.sh (function definitions only), unless the caller already has.

_DASHBOARD_SCHEDULE_TEXT_TREE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../.." && pwd)"

# pp_run_ops runs the converter module from this same tree.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=../../lib/pp_run_ops.sh
    source "${_DASHBOARD_SCHEDULE_TEXT_TREE}/scripts/lib/pp_run_ops.sh"
fi

dashboard_schedule_text() {
  local root="${1:-}" parser="${2:-${_DASHBOARD_SCHEDULE_TEXT_TREE}/pm-agent/lib/cron_parser.py}"
  local crontab_text="" converted=""
  crontab_text="$("${PGAI_CRONTAB_CMD:-crontab}" -l 2>/dev/null)" || crontab_text=""
  if [[ -n "$root" ]] && [[ -n "$crontab_text" || -f "${root%/}/pseudocron.cfg" ]] \
      && command -v python3 >/dev/null 2>&1; then
    if converted="$(printf '%s' "$crontab_text" \
        | pp_run_ops pgai_agent_kanban.dashboard.schedule_text \
            "${root%/}" "$parser" 2>/dev/null)"; then
      crontab_text="$converted"
    fi
  fi
  printf '%s' "$crontab_text"
}

# The start of the comment line schedule_text.py ends a pseudocron schedule
# with when no scheduler runs (its SCHEDULER_STOPPED_MARK).
_DASHBOARD_SCHEDULER_STOPPED_MARK="# pgai-kanban bundled scheduler not running: "

DASHBOARD_SCHEDULE_STOPPED_NOTICE=""

dashboard_schedule_stopped_notice() {
  local last="${1##*$'\n'}"
  DASHBOARD_SCHEDULE_STOPPED_NOTICE=""
  [[ "$last" == "${_DASHBOARD_SCHEDULER_STOPPED_MARK}"* ]] || return 1
  DASHBOARD_SCHEDULE_STOPPED_NOTICE="${last#"${_DASHBOARD_SCHEDULER_STOPPED_MARK}"}"
}
