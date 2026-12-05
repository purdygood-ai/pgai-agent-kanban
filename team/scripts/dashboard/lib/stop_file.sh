#!/usr/bin/env bash
# stop_file.sh — whether the operator's wake stop file is present, for the
# dashboard.
#
# Provides one function:
#
#   dashboard_stop_file_seen <kanban_root>
#
#     Prints the path of the operator stop file and returns 0 while it
#     exists; prints nothing and returns 1 otherwise. The file is the one
#     every wake batch checks (team/scripts/lib/wake_common.sh,
#     wake_stop_file_present): STOP_FILE when the environment sets it, else
#     <kanban_root>/kanban.cfg [wake] stop_file, else <kanban_root>/STOP
#     (config_wake_stop_file, lib/config_loader.sh) -- and, only for that
#     default, the old place <temp root>/wakeup/stop too, printed with
#     "(old location)" after it. A blank stop_file key means no stop file.
#
# Needs config_wake_stop_file and config_wake_stop_file_source: sourced from
# lib/config_loader.sh when the caller has not already done so.
#
# Safety: no top-level side effects when sourced beyond that source.

if ! declare -F config_wake_stop_file >/dev/null 2>&1; then
  # shellcheck source=../../lib/config_loader.sh
  source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../lib/config_loader.sh"
fi

dashboard_stop_file_seen() {
  local root="${1:-}" cfg path origin old
  cfg="${root%/}/kanban.cfg"
  path="$(KANBAN_ROOT="$root" config_wake_stop_file "$cfg" 2>/dev/null)" || path=""
  if [[ -n "$path" && -f "$path" ]]; then
    printf '%s\n' "$path"
    return 0
  fi
  origin="$(KANBAN_ROOT="$root" config_wake_stop_file_source "$cfg" 2>/dev/null)" || origin=""
  [[ "$origin" == "default" && -n "$path" && -n "${PGAI_AGENT_KANBAN_TEMP_DIR:-}" ]] || return 1
  old="${PGAI_AGENT_KANBAN_TEMP_DIR%/}/wakeup/stop"
  [[ -f "$old" ]] || return 1
  printf '%s (old location)\n' "$old"
  return 0
}
