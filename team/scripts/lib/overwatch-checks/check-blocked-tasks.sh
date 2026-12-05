#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-blocked-tasks.sh
#
# OVERWATCH detection module, REPORT-ONLY: narrate the BLOCKED tasks that
# block triage cannot see.
#
# Block triage (check-block-triage.sh) acts only on a BLOCKED task that
# carries a ## Block Record. A BLOCKED task without one — blocked before
# block sites wrote records, or by a hand edit — is invisible to it. This
# module lists each such task (queue line marked [B], status.md ## State
# BLOCKED, no ## Block Record) on stderr, with its ## Needs Human value, so
# the sweep log shows what is left for a human.
#
# It never modifies anything: no status.md, queue, README or action-log
# write, and no backup. It always returns 0 once its environment resolves.
#
# This script is both:
#   - Sourceable (for the OVERWATCH sweep runner): source this file and call
#     overwatch_check_blocked_tasks
#   - Directly invokable: bash check-blocked-tasks.sh [--dry-run]
#     (--dry-run is accepted for symmetry with the other checks; the module
#     never writes, so it changes nothing.)
#
# Required environment variables (when sourced):
#   KANBAN_ROOT       — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
# Invoked directly, KANBAN_ROOT defaults to PGAI_AGENT_KANBAN_ROOT_PATH (an
# error naming both when neither is set); OVERWATCH_PROJECT must be set.
#
# Exit codes:
#   0 — completed (whatever was found)
#   1 — internal error (no kanban root set, OVERWATCH_PROJECT or the project
#       root missing, or the shared module runner unavailable)

# The lib directory above this file, as an absolute path
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CBT_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)" || _CBT_LIB_DIR=""

# ---------------------------------------------------------------------------
# overwatch_check_blocked_tasks [--dry-run]
# ---------------------------------------------------------------------------
overwatch_check_blocked_tasks() {
    local lib_dir
    lib_dir="${_CBT_LIB_DIR}"
    if [[ -z "${KANBAN_ROOT:-}" ]]; then
        if ! declare -F projects_kanban_root_into >/dev/null 2>&1; then
            # shellcheck source=../projects.sh
            source "${lib_dir}/projects.sh" 2>/dev/null || {
                echo "check-blocked-tasks: cannot load projects.sh from ${lib_dir:-the lib directory}" >&2
                return 1
            }
        fi
        projects_kanban_root_into KANBAN_ROOT check-blocked-tasks || return 1
    fi
    if [[ -z "${OVERWATCH_PROJECT:-}" ]]; then
        echo "check-blocked-tasks: OVERWATCH_PROJECT is not set; set it to the project to report on" >&2
        return 1
    fi
    local project_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"
    local tasks_root="${project_root}/tasks"
    if [[ ! -d "${project_root}" ]]; then
        echo "check-blocked-tasks: project root does not exist: ${project_root}" >&2
        return 1
    fi
    if ! declare -F pp_run_ops >/dev/null 2>&1; then
        # shellcheck source=../pp_run_ops.sh
        source "${lib_dir}/pp_run_ops.sh" 2>/dev/null || {
            echo "check-blocked-tasks: cannot load pp_run_ops.sh from ${lib_dir:-the lib directory}" >&2
            return 1
        }
    fi
    if ! declare -F read_md_field >/dev/null 2>&1; then
        # shellcheck source=../md_field.sh
        source "${lib_dir}/md_field.sh" 2>/dev/null || {
            echo "check-blocked-tasks: cannot load md_field.sh from ${lib_dir:-the lib directory}" >&2
            return 1
        }
    fi
    if ! declare -F kanban_task_id_pattern >/dev/null 2>&1; then
        # shellcheck source=../task_ids.sh
        source "${lib_dir}/task_ids.sh" 2>/dev/null || {
            echo "check-blocked-tasks: cannot load task_ids.sh from ${lib_dir:-the lib directory}" >&2
            return 1
        }
    fi

    local queue task_id status_file record needs_human needs_human_rc unseen=0
    local -A seen=()
    while IFS= read -r queue; do
        [[ -f "${queue}" ]] || continue
        while IFS= read -r task_id; do
            [[ -n "${task_id}" && -z "${seen[${task_id}]:-}" ]] || continue
            seen["${task_id}"]=1
            status_file="${tasks_root}/${task_id}/status.md"
            # read_md_field exits 3 for an absent heading, which reads as
            # empty here; any other failure is an unreadable status.md.
            record="$(read_md_field "${status_file}" "Block Record" 2>/dev/null)" || record=""
            [[ -z "${record//[[:space:]]/}" || "${record,,}" == "none" ]] || continue
            needs_human_rc=0
            needs_human="$(read_md_field "${status_file}" "Needs Human" 2>/dev/null)" || needs_human_rc=$?
            [[ "${needs_human_rc}" -eq 0 || "${needs_human_rc}" -eq 3 ]] || needs_human="unreadable"
            echo "check-blocked-tasks: ${task_id}: BLOCKED with no ## Block Record (Needs Human: ${needs_human:-unrecorded}); block triage cannot act on it" >&2
            unseen=$(( unseen + 1 ))
        done < <(pp_run_ops pgai_agent_kanban.ops scan_queue "${queue}" "${tasks_root}" \
            "$(kanban_task_id_pattern)" 0 'B=BLOCKED' 2>/dev/null)
    done < <(find "${tasks_root}/queues" -maxdepth 2 -name '*_backlog.md' -type f 2>/dev/null | sort)

    echo "check-blocked-tasks: ${OVERWATCH_PROJECT}: ${unseen} BLOCKED task(s) without a Block Record" >&2
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation entry point.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
    overwatch_check_blocked_tasks "$@"
    exit $?
fi
