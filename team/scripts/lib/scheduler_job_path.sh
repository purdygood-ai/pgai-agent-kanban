#!/usr/bin/env bash
# team/scripts/lib/scheduler_job_path.sh
# Print the PATH the kanban's scheduled jobs run with, by the rules
# lib/crontab_python_path.sh holds: the starting PATH with the root's
# shell-env sourced over it, as every kanban entry point does.
#
# Usage:
#   scheduler_job_path.sh --crontab KANBAN_ROOT
#   scheduler_job_path.sh --base KANBAN_ROOT BASE_PATH
#
#   --crontab  Reads "<cmd> -l" (cmd: $PGAI_CRONTAB_CMD, else crontab), finds
#              the PATH= assignment in force for the first kanban job line of
#              KANBAN_ROOT -- one running a script under KANBAN_ROOT/scripts/,
#              a "cd KANBAN_ROOT && bash scripts/..." line included
#              (crontab_kanban_job_path; cron's default /usr/bin:/bin when
#              the crontab sets none), and
#              prints that PATH with KANBAN_ROOT/shell-env sourced over it
#              (crontab_job_env_path). Exits 1, printing nothing, when there
#              is no crontab command, no crontab, or no job line for the root.
#   --base     Prints BASE_PATH with KANBAN_ROOT/shell-env sourced over it:
#              the PATH a job started with BASE_PATH runs with (the bundled
#              scheduler's environment).
#
# KANBAN_ROOT is resolved through symlinks first, as install-crontab.sh
# writes it into the job lines. Nothing is written.
#
# Used by pgai_agent_kanban.ops.scheduler_path, which provider-status.sh,
# GET /providers and switch-provider.sh judge a provider tool's reach on.
#
# Exit codes:
#   0  the PATH is on stdout
#   1  --crontab: no crontab job line runs this root's scripts
#   2  usage error

set -uo pipefail

_sjp_lib="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=crontab_python_path.sh
source "${_sjp_lib}/crontab_python_path.sh"

_sjp_usage() {
    echo "usage: scheduler_job_path.sh --crontab KANBAN_ROOT | --base KANBAN_ROOT BASE_PATH" >&2
    exit 2
}

[[ $# -ge 2 ]] || _sjp_usage
_sjp_mode="$1"
_sjp_root="$(readlink -f "$2" 2>/dev/null || printf '%s' "$2")"

case "$_sjp_mode" in
    --crontab)
        [[ $# -eq 2 ]] || _sjp_usage
        _sjp_cmd="${PGAI_CRONTAB_CMD:-crontab}"
        command -v "$_sjp_cmd" >/dev/null 2>&1 || exit 1
        _sjp_text="$("$_sjp_cmd" -l 2>/dev/null)" || exit 1
        _sjp_where="$(crontab_kanban_job_path "$_sjp_root" <<<"$_sjp_text")" || exit 1
        IFS=$'\t' read -r _sjp_line _sjp_in_block _sjp_path <<<"$_sjp_where"
        crontab_job_env_path "$_sjp_root" "$_sjp_path"
        ;;
    --base)
        [[ $# -eq 3 ]] || _sjp_usage
        crontab_job_env_path "$_sjp_root" "$3"
        ;;
    *) _sjp_usage ;;
esac
