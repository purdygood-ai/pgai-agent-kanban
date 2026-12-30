#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-stale-worktrees.sh
#
# OVERWATCH Tier-1 detection module: find git worktrees whose backing task
# has finished AND that are older than an age threshold, and remove the ones
# that hold nothing a removal would lose.
#
# Detection:
#   - Run `git worktree list --porcelain` in the dev tree to enumerate all
#     worktrees.
#   - For each worktree whose path contains a known task-ID pattern
#     (or is under the framework's worktree temp directory), look up the
#     corresponding task status.md.
#   - A worktree is "stale" when BOTH conditions are true:
#     1. The task has finished: DONE or WONT-DO. Every other state keeps its
#        worktree — a BLOCKED task's worktree holds the work a human was
#        asked to look at, and a task requeued to BACKLOG will be resumed.
#     2. The worktree directory's mtime is older than OVERWATCH_STALE_WORKTREE_THRESHOLD_DAYS
#        (default: 7 days).
#
# Bug-file path (branch-carrying worktree):
#   - If the worktree branch has commits no integration branch holds — main
#     and <branch_prefix>main, rc/* and <branch_prefix>rc/*, with
#     branch_prefix read from the project's project.cfg — file a bug report
#     through intake (overwatch_deposit_bug) and log it. Intake claims the
#     bug's number; a report for a task whose earlier report is still live
#     is refused as the same defect and filed no second time.
#   - Never auto-remove a branch-carrying worktree.
#
# Report path (worktree holding changes):
#   - The finished-worktree assessment block triage's residue rules use
#     (pgai_agent_kanban.overwatch.worktree_residue assess-finished) keeps any
#     worktree holding uncommitted or untracked changes, a locked one, or one
#     reaching commits no other ref holds. It is reported — dual-channel on
#     stderr and a "worktree-kept:<why>" action-log row — never removed.
#
# Auto-fix path (removal), only for a worktree the assessment calls removable:
#   - Runs inside overwatch_halt_first_fix, so it holds the project's repo
#     lock and is deferred (sentinel 5, nothing changed) while a HALT is
#     present.
#   - Under the lock it re-reads the task's state; a task that is no longer
#     DONE or WONT-DO (requeued since the scan) keeps its worktree.
#   - worktree_residue remove-finished re-checks the worktree, then runs
#     `git worktree remove <path>` (never --force) and `git worktree prune`.
#     No branch or commit is deleted.
#   - Logs "auto-fix:worktree-pruned" naming the removed entry (its HEAD and
#     branch).
#
# Module contract:
#   - Sourceable without side effects.
#   - Exports: overwatch_check_stale_worktrees
#   - Zero arguments. All context from environment variables.
#   - Returns 0 on success (regardless of whether anomalies were found or fixed).
#   - Returns 1 on internal error.
#
# Required environment variables:
#   KANBAN_ROOT       — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# Optional:
#   PGAI_DEV_TREE_PATH — fallback dev tree path
#   OVERWATCH_STALE_WORKTREE_THRESHOLD_DAYS — age threshold in days (default: 7)
#
# Usage (standalone):
#   bash check-stale-worktrees.sh [--dry-run]
#
#   --dry-run  scan, report and narrate what would be removed or bug-filed;
#              nothing is removed, filed or locked.
#
# Exit codes:
#   0 — completed (anomalies found and handled, or none found)
#   1 — internal error

# The lib directory above this file, as an absolute path
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CSW_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)" || _CSW_LIB_DIR=""

# overwatch_registered_projects and overwatch_branch_prefix: the shared
# projects.cfg and branch_prefix readers; overwatch_deposit_bug: filing
# through intake.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"

# ---------------------------------------------------------------------------
# _csw_resolve_env
# Resolve KANBAN_ROOT, OVERWATCH_PROJECT, dev tree, and task paths.
# Sets _CSW_DEV_TREE, _CSW_TASKS_ROOT, _CSW_THRESHOLD_SECONDS in calling scope.
# Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_csw_resolve_env() {
    overwatch_resolve_check_project check-stale-worktrees || return 1

    # Resolve dev tree path from project.cfg.
    local _proj_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"
    local _cfg_file=""
    if [[ -f "${_proj_root}/project.cfg" ]]; then
        _cfg_file="${_proj_root}/project.cfg"
    elif [[ -f "${_proj_root}/PROJECT.cfg" ]]; then
        _cfg_file="${_proj_root}/PROJECT.cfg"
    fi

    _CSW_DEV_TREE=""
    # The documented dev_tree_path chain (overwatch_dev_tree, overwatch_config.sh):
    # project.cfg, then PGAI_DEV_TREE_PATH, then kanban.cfg [paths].
    _CSW_DEV_TREE="$(overwatch_dev_tree "${OVERWATCH_PROJECT}")" || _CSW_DEV_TREE=""

    # Resolve this project's configured branch_prefix through the shared
    # reader (pp_branch_prefix, the source pp_prefix_branch uses), so
    # integration-branch detection recognizes <prefix>rc/*
    # for a project configured with any prefix, not just the literal "ai_"
    # this repo happens to ship with. Empty when unconfigured (no prefix).
    _CSW_BRANCH_PREFIX=""
    if [[ -n "${_cfg_file}" ]]; then
        _CSW_BRANCH_PREFIX="$(overwatch_branch_prefix "${OVERWATCH_PROJECT}")" || return 1
    fi

    # Tasks root for this project.
    _CSW_TASKS_ROOT="${_proj_root}/tasks"

    # Age threshold in seconds (default 7 days = 604800 seconds).
    local _threshold_days="${OVERWATCH_STALE_WORKTREE_THRESHOLD_DAYS:-7}"
    _CSW_THRESHOLD_SECONDS=$(( _threshold_days * 86400 ))

    return 0
}

# ---------------------------------------------------------------------------
# _csw_load_protocol
# Ensure the libraries this check calls are defined: overwatch_log_action and
# overwatch_halt_first_fix (overwatch_protocol.sh), pgai_emit_error_contract
# (error_contract.sh) and pp_run_ops (pp_run_ops.sh). A library is sourced
# only when the caller has not already defined what it provides (a caller's
# own copy, or a test stub, wins). Every path resolves from this file's own
# directory. Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_csw_load_protocol() {
    local lib_dir
    lib_dir="${_CSW_LIB_DIR}"
    [[ -n "${lib_dir}" ]] || {
        echo "check-stale-worktrees: cannot resolve lib dir" >&2
        return 1
    }
    local -a wanted=(
        "overwatch_halt_first_fix:overwatch_protocol.sh"
        "pgai_emit_error_contract:error_contract.sh"
        "pp_run_ops:pp_run_ops.sh"
    )
    local entry fn file
    for entry in "${wanted[@]}"; do
        fn="${entry%%:*}"
        file="${entry#*:}"
        declare -F "${fn}" >/dev/null 2>&1 && continue
        if [[ ! -f "${lib_dir}/${file}" ]]; then
            echo "check-stale-worktrees: ${file} not found at ${lib_dir}/${file}" >&2
            return 1
        fi
        # shellcheck source=/dev/null
        source "${lib_dir}/${file}" || {
            echo "check-stale-worktrees: cannot load ${lib_dir}/${file}" >&2
            return 1
        }
    done
    return 0
}

# ---------------------------------------------------------------------------
# _csw_extract_task_id_from_path <worktree_path>
# Attempt to extract a task ID from a worktree path.
# Task IDs match the pattern: [A-Z]+-[0-9]{8}-[0-9]+-[a-z0-9-]+
# Echoes the first match found in the path components, or empty string.
# ---------------------------------------------------------------------------
_csw_extract_task_id_from_path() {
    local wt_path="$1"
    # Strip common prefix components and look for the task-ID pattern.
    local basename_part
    basename_part="$(basename "${wt_path}")"
    # Task ID pattern: ROLE-YYYYMMDD-NNN-slug
    if [[ "${basename_part}" =~ ^([A-Z]+-[0-9]{8}-[0-9]+-[a-z0-9-]+)$ ]]; then
        echo "${BASH_REMATCH[1]}"
        return 0
    fi
    # Also check within path components (worktree may be under a directory named with the task ID)
    local path_part
    path_part="${wt_path}"
    while [[ "${path_part}" != "/" && "${path_part}" != "." ]]; do
        local component
        component="$(basename "${path_part}")"
        if [[ "${component}" =~ ^([A-Z]+-[0-9]{8}-[0-9]+-[a-z0-9-]+)$ ]]; then
            echo "${BASH_REMATCH[1]}"
            return 0
        fi
        path_part="$(dirname "${path_part}")"
    done
    echo ""
}

# ---------------------------------------------------------------------------
# _csw_load_md_field
# Make read_md_field (../md_field.sh, the one bash section reader) available,
# sourcing it from this file's own lib directory on first use unless the
# caller already defines it. A pp_run_ops the caller defined before the
# load (its own copy, or a test wrapper) stays the active one: md_field.sh
# leaves it in place, and it is also saved and put back here. Returns 0
# when read_md_field is defined.
# ---------------------------------------------------------------------------
_csw_load_md_field() {
    declare -F read_md_field >/dev/null 2>&1 && return 0
    local runner=""
    runner="$(declare -f pp_run_ops 2>/dev/null)" || runner=""
    # shellcheck source=../md_field.sh
    source "${_CSW_LIB_DIR}/md_field.sh" || return 1
    [[ -n "${runner}" ]] && eval "${runner}"
    declare -F read_md_field >/dev/null 2>&1
}

# ---------------------------------------------------------------------------
# _csw_task_state <tasks_root> <task_id>
# Echo the task's ## State value, upper-cased with whitespace removed;
# empty when there is no status.md or no State section. The section is read
# by read_md_field: the heading may carry trailing spaces and blank lines
# may sit between it and its value, which is the first non-blank line.
# ---------------------------------------------------------------------------
_csw_task_state() {
    local status_file="${1}/${2}/status.md"
    [[ -f "${status_file}" ]] || return 0
    _csw_load_md_field || return 0
    local state=""
    state="$(read_md_field "${status_file}" State 2>/dev/null)" || state=""
    state="${state%%$'\n'*}"
    printf '%s' "${state}" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]'
}

# ---------------------------------------------------------------------------
# _csw_task_is_finished <tasks_root> <task_id>
# Returns 0 (true) if the task's state is DONE or WONT-DO, the two states in
# which no one will come back to the task's worktree.
# Returns 1 (false) otherwise — BLOCKED (a human was asked to look at the
# work), WORKING, BACKLOG, WAITING, or no status file.
# ---------------------------------------------------------------------------
_csw_task_is_finished() {
    case "$(_csw_task_state "$1" "$2")" in
        DONE|WONT-DO) return 0 ;;
        *) return 1 ;;
    esac
}

# ---------------------------------------------------------------------------
# _csw_worktree_age_seconds <wt_path>
# Echo the age of the worktree directory in seconds (current time - mtime).
# Echoes 0 on failure (treats unknown age as "not stale").
# ---------------------------------------------------------------------------
_csw_worktree_age_seconds() {
    local wt_path="$1"

    if [[ ! -e "${wt_path}" ]]; then
        echo "0"
        return 0
    fi

    local mtime now age
    mtime="$(stat -c '%Y' "${wt_path}" 2>/dev/null || echo "0")"
    now="$(date +%s 2>/dev/null || echo "0")"

    if [[ "${mtime}" == "0" || "${now}" == "0" ]]; then
        echo "0"
        return 0
    fi

    age=$(( now - mtime ))
    if (( age < 0 )); then
        age=0
    fi
    echo "${age}"
}

# ---------------------------------------------------------------------------
# _csw_worktree_has_extra_commits <dev_tree> <wt_path> <branch_ref> <branch_prefix>
# Returns 0 (true) if the worktree branch has commits not reachable from
# any branch other than itself (i.e., it "carries commits").
# Returns 1 (false) if the worktree is safe to prune.
# ---------------------------------------------------------------------------
_csw_worktree_has_extra_commits() {
    local dev_tree="$1"
    local wt_path="$2"
    local branch_ref="$3"
    local branch_prefix="${4:-}"

    if [[ -z "${dev_tree}" || ! -d "${dev_tree}" ]]; then
        # No dev tree — cannot determine; treat as safe to prune.
        return 1
    fi

    if [[ -z "${branch_ref}" ]]; then
        # Detached HEAD or no branch info — check if HEAD is reachable from any named branch.
        local wt_head
        wt_head="$(git -C "${wt_path}" rev-parse HEAD 2>/dev/null || true)"
        if [[ -z "${wt_head}" ]]; then
            return 1
        fi
        local reachable
        reachable="$(git -C "${dev_tree}" branch --contains "${wt_head}" 2>/dev/null | head -n1 || true)"
        if [[ -z "${reachable}" ]]; then
            # HEAD not reachable from any branch — has unique commits
            return 0
        fi
        return 1
    fi

    # Extract just the branch name from refs/heads/<name>
    local branch_name="${branch_ref#refs/heads/}"

    # Find commits on this branch not yet merged into any integration branch.
    # Integration branches are derived from this project's branch_prefix:
    # <branch_prefix>main and <branch_prefix>rc/*, with the bare main and
    # rc/* always tested alongside them, never in place of them, so an
    # unprefixed project and a pre-prefix leftover branch both still match.
    # If any integration branch contains all commits from this branch,
    # return 1 (safe to prune).
    local integration_branches=()
    local _b
    while IFS= read -r _b; do
        _b="${_b#  }"    # strip leading spaces
        _b="${_b#[*+] }" # strip the "* " current-branch / "+ " other-worktree marker
        _b="${_b//[[:space:]]/}"
        [[ -z "${_b}" ]] && continue
        if [[ "${_b}" == "main" || "${_b}" == "${branch_prefix}main" \
            || "${_b}" == rc/* || "${_b}" == "${branch_prefix}rc/"* ]]; then
            integration_branches+=("${_b}")
        fi
    done < <(git -C "${dev_tree}" branch 2>/dev/null)

    if (( ${#integration_branches[@]} == 0 )); then
        # No integration branches found — cannot safely determine; treat as carrying commits.
        return 0
    fi

    # For each integration branch, count commits ahead.
    # If ANY integration branch has 0 commits ahead, the branch is already merged.
    local _base_branch
    for _base_branch in "${integration_branches[@]}"; do
        local _extra_count
        _extra_count="$(git -C "${dev_tree}" rev-list --count \
            "${_base_branch}..${branch_name}" 2>/dev/null || echo "1")"
        if [[ "${_extra_count}" =~ ^[0-9]+$ ]] && (( _extra_count == 0 )); then
            # Branch has no commits ahead of this integration branch — safe to prune.
            return 1
        fi
    done

    # All integration branches show commits ahead — branch carries unique commits.
    return 0
}

# ---------------------------------------------------------------------------
# _csw_bug_slug <task_id>
# Echo the slug a branch-carrying worktree's report is filed under: the task
# ID in lower-case kebab between fixed words, ending in a word, so reports
# for two tasks never read to intake as one defect filed again with a
# trailing counter.
# ---------------------------------------------------------------------------
_csw_bug_slug() {
    local id="${1:-unknown}"
    local slug="stale-worktree-${id//[^A-Za-z0-9]/-}-carries-commits"
    slug="${slug,,}"
    while [[ "${slug}" == *--* ]]; do
        slug="${slug//--/-}"
    done
    printf '%s\n' "${slug}"
}

# ---------------------------------------------------------------------------
# _csw_file_bug <project_name> <task_id> <wt_path> <reason>
# File a bug report for a branch-carrying stale worktree through intake
# (overwatch_deposit_bug): intake claims its number, and a report for a task
# whose earlier report is still live is refused as the same defect and filed
# no second time.
# Echoes one line and returns overwatch_deposit_bug's code:
#   0 -- filed: the deposited bug's path
#   2 -- already filed: the live bug's path (or ID)
#   1 -- not filed (intake's message is on stderr; nothing echoed)
# ---------------------------------------------------------------------------
_csw_file_bug() {
    local project_name="$1"
    local task_id="${2:-unknown}"
    local wt_path="$3"
    local reason="$4"
    local timestamp
    timestamp="$(date -u +%Y%m%dT%H%M%SZ)"

    overwatch_deposit_bug check-stale-worktrees "${project_name}" \
        "$(_csw_bug_slug "${task_id}")" \
        "Stale worktree of finished task ${task_id} carries commits" <<EOF
**Severity:** medium

## Status
open

## Filed By
overwatch/check-stale-worktrees

## Filed At
${timestamp}

## Task
${task_id}

## Worktree Path
${wt_path}

## Reason
${reason}

## Description
OVERWATCH detected a stale worktree whose backing task has finished (DONE or
WONT-DO) but which carries local commits not reachable from any other branch. The worktree
cannot be auto-pruned. Manual inspection is required to determine whether the
commits should be merged, abandoned, or preserved.
EOF
}

# ---------------------------------------------------------------------------
# _csw_do_remove
# The wrapped removal, run by overwatch_halt_first_fix (repo lock held, no
# HALT present) for one worktree. Reads _CSW_FIX_TASK_ID, _CSW_FIX_WT_PATH,
# _CSW_FIX_DEV_TREE, _CSW_FIX_TASKS_ROOT and _CSW_FIX_AGE from the
# environment and sets _CSW_FIX_OUTCOME to "removed" or "kept".
#
# Re-reads the task's state first: a task that is no longer DONE or WONT-DO
# (requeued between the scan and now) keeps its worktree. Then
# worktree_residue remove-finished re-checks the worktree and removes it
# with `git worktree remove` (never --force) and `git worktree prune`; when
# that re-check finds work, it refuses dual-channel itself and the worktree
# is kept.
# Returns 0 when the worktree was removed or deliberately kept, 1 when the
# removal failed partway (narrated on stderr).
# ---------------------------------------------------------------------------
_csw_do_remove() {
    local task_id="${_CSW_FIX_TASK_ID}" wt_path="${_CSW_FIX_WT_PATH}"
    local state
    state="$(_csw_task_state "${_CSW_FIX_TASKS_ROOT}" "${task_id}")"
    if ! _csw_task_is_finished "${_CSW_FIX_TASKS_ROOT}" "${task_id}"; then
        _CSW_FIX_OUTCOME="kept"
        # CONVERT: a report, not a stop -- the task was requeued since the
        # scan, so its worktree is kept exactly as found.
        # CENSUS-ANCHOR: stale-worktrees-state-changed-01
        pgai_emit_error_contract "overwatch.stale_worktree_kept" \
            "the old worktree of task ${task_id} at ${wt_path} was kept: the task is ${state:-in no readable state} now, no longer DONE or WONT-DO." \
            "git -C $(printf '%q' "${wt_path}") status --short" "${OVERWATCH_PROJECT:-}" || true
        overwatch_log_action "check-stale-worktrees" "${wt_path}" "worktree-kept:task-not-finished" "none" \
            "Task ${task_id} is ${state:-unreadable} under the repo lock, no longer finished; worktree kept" || true
        return 0
    fi

    local out rc=0
    out="$(pp_run_ops pgai_agent_kanban.overwatch.worktree_residue remove-finished \
        --repo "${_CSW_FIX_DEV_TREE}" --path "${wt_path}" --project "${OVERWATCH_PROJECT:-}")" || rc=$?
    if (( rc == 3 )); then
        _CSW_FIX_OUTCOME="kept"
        overwatch_log_action "check-stale-worktrees" "${wt_path}" "worktree-kept:holds-work" "none" \
            "Stale worktree for finished task ${task_id} kept: the re-check under the repo lock refused the removal (see the sweep log)" || true
        return 0
    elif (( rc != 0 )); then
        echo "check-stale-worktrees: ${task_id}: worktree removal of ${wt_path} failed (exit ${rc})" >&2
        return 1
    fi
    _CSW_FIX_OUTCOME="removed"
    overwatch_log_action "check-stale-worktrees" "${wt_path}" "auto-fix:worktree-pruned" "none" \
        "Stale worktree for finished task ${task_id} (${state}) removed under the repo lock without --force, age=${_CSW_FIX_AGE}s; no branch or commit deleted; was ${out#*$'\t'}" || true
    return 0
}

# ---------------------------------------------------------------------------
# overwatch_check_stale_worktrees [--dry-run]
# Main detection and action function.
# Returns 0 on success (including finding and handling anomalies), 1 on error.
# ---------------------------------------------------------------------------
overwatch_check_stale_worktrees() {
    local dry_run=0
    local arg
    for arg in "$@"; do
        if [[ "${arg}" == "--dry-run" ]]; then
            dry_run=1
        fi
    done

    _csw_resolve_env || return 1
    _csw_load_protocol || return 1

    local project_name="${OVERWATCH_PROJECT}"
    local project_root="${KANBAN_ROOT}/projects/${project_name}"
    local tasks_root="${_CSW_TASKS_ROOT}"
    local dev_tree="${_CSW_DEV_TREE:-}"
    local branch_prefix="${_CSW_BRANCH_PREFIX:-}"
    local threshold_secs="${_CSW_THRESHOLD_SECONDS}"

    if [[ ! -d "${project_root}" ]]; then
        echo "check-stale-worktrees: project root does not exist: ${project_root}" >&2
        return 1
    fi

    if [[ -z "${dev_tree}" ]]; then
        echo "check-stale-worktrees: no dev tree configured; skipping worktree scan" >&2
        overwatch_log_action \
            "check-stale-worktrees" \
            "${project_name}" \
            "skipped-no-dev-tree" \
            "none" \
            "No dev_tree_path configured; cannot enumerate worktrees" \
        || true
        return 0
    fi

    if [[ ! -d "${dev_tree}" ]]; then
        echo "check-stale-worktrees: dev tree does not exist: ${dev_tree}; skipping" >&2
        return 0
    fi

    echo "check-stale-worktrees: enumerating worktrees in ${dev_tree}" >&2

    # Enumerate worktrees using --porcelain format.
    # Each worktree block:
    #   worktree <path>
    #   HEAD <sha>
    #   branch <refs/heads/name>   (or 'detached')
    #   (blank line)
    local worktree_entries
    worktree_entries="$(git -C "${dev_tree}" worktree list --porcelain 2>/dev/null || true)"

    if [[ -z "${worktree_entries}" ]]; then
        echo "check-stale-worktrees: no worktrees found" >&2
        return 0
    fi

    # Parse --porcelain output into arrays.
    local wt_paths=()
    local wt_branches=()
    local current_path="" current_branch=""

    while IFS= read -r line; do
        if [[ "${line}" =~ ^worktree[[:space:]]+(.+)$ ]]; then
            if [[ -n "${current_path}" ]]; then
                wt_paths+=("${current_path}")
                wt_branches+=("${current_branch}")
            fi
            current_path="${BASH_REMATCH[1]}"
            current_branch=""
        elif [[ "${line}" =~ ^branch[[:space:]]+(.+)$ ]]; then
            current_branch="${BASH_REMATCH[1]}"
        elif [[ "${line}" == "detached" ]]; then
            current_branch=""
        fi
    done <<< "${worktree_entries}"
    # Don't forget the last entry
    if [[ -n "${current_path}" ]]; then
        wt_paths+=("${current_path}")
        wt_branches+=("${current_branch}")
    fi

    echo "check-stale-worktrees: found ${#wt_paths[@]} worktree(s)" >&2

    local pruned_count=0
    local kept_count=0
    local bug_count=0
    local i

    for (( i=0; i<${#wt_paths[@]}; i++ )); do
        local wt_path="${wt_paths[$i]}"
        local wt_branch="${wt_branches[$i]}"

        # Skip the main worktree (the dev tree itself).
        if [[ "${wt_path}" == "${dev_tree}" ]]; then
            continue
        fi

        # Extract task ID from the worktree path.
        local task_id
        task_id="$(_csw_extract_task_id_from_path "${wt_path}")"

        if [[ -z "${task_id}" ]]; then
            echo "check-stale-worktrees: worktree ${wt_path}: no task ID found in path; skipping" >&2
            continue
        fi

        # Only a finished task's worktree is ever a candidate.
        if ! _csw_task_is_finished "${tasks_root}" "${task_id}"; then
            echo "check-stale-worktrees: worktree ${wt_path}: task ${task_id} is not finished (state $(_csw_task_state "${tasks_root}" "${task_id}" | sed 's/^$/unknown/')); skipping" >&2
            continue
        fi

        # Check age threshold.
        local age_secs
        age_secs="$(_csw_worktree_age_seconds "${wt_path}")"
        if (( age_secs < threshold_secs )); then
            local threshold_days=$(( threshold_secs / 86400 ))
            echo "check-stale-worktrees: worktree ${wt_path}: age=${age_secs}s < threshold=${threshold_secs}s (${threshold_days}d); skipping" >&2
            continue
        fi

        echo "check-stale-worktrees: worktree ${wt_path}: task=${task_id} is finished and age=${age_secs}s >= threshold; inspecting" >&2

        # Check for extra commits before deciding on auto-fix vs bug-file.
        if _csw_worktree_has_extra_commits "${dev_tree}" "${wt_path}" "${wt_branch}" "${branch_prefix}"; then
            # Carries commits — bug-file, never auto-prune.
            echo "check-stale-worktrees: worktree ${wt_path}: carries commits; bug-filing" >&2
            if (( dry_run == 0 )); then
                local bug_path="" deposit_rc=0
                bug_path="$(_csw_file_bug "${project_name}" "${task_id}" "${wt_path}" \
                    "Stale worktree for finished task ${task_id} carries local commits; manual inspection required")" \
                    || deposit_rc=$?
                case "${deposit_rc}" in
                    0)
                        overwatch_log_action \
                            "check-stale-worktrees" \
                            "${wt_path}" \
                            "bug-filed:branch-carrying-worktree" \
                            "none" \
                            "Stale worktree for finished task ${task_id} carries commits; bug filed at ${bug_path}" \
                        || true
                        bug_count=$(( bug_count + 1 ))
                        echo "check-stale-worktrees: bug filed at ${bug_path}" >&2
                        ;;
                    2)
                        overwatch_log_action \
                            "check-stale-worktrees" \
                            "${wt_path}" \
                            "bug-filed:branch-carrying-worktree" \
                            "none" \
                            "Stale worktree for finished task ${task_id} carries commits; already filed as ${bug_path}, not filed again" \
                        || true
                        echo "check-stale-worktrees: already filed as ${bug_path}; not filed again" >&2
                        ;;
                    *)
                        echo "check-stale-worktrees: bug report for ${wt_path} not filed (see the intake message above)" >&2
                        ;;
                esac
            else
                echo "check-stale-worktrees: [dry-run] would bug-file worktree ${wt_path} (carries commits)" >&2
                overwatch_log_action \
                    "check-stale-worktrees" \
                    "${wt_path}" \
                    "dry-run-would-bug-file-branch-carrying-worktree" \
                    "none" \
                    "Stale worktree for finished task ${task_id} carries commits; dry-run, no action" \
                2>/dev/null || true
            fi
        else
            # No extra commits: removable only if the shared finished-worktree
            # assessment finds nothing a removal would lose.
            local verdict verdict_detail
            verdict="$(pp_run_ops pgai_agent_kanban.overwatch.worktree_residue assess-finished \
                --repo "${dev_tree}" --path "${wt_path}" 2>/dev/null)" || verdict=""
            verdict_detail="${verdict#*$'\t'}"
            verdict="${verdict%%$'\t'*}"
            if [[ "${verdict}" != "removable" ]]; then
                [[ -n "${verdict}" ]] || verdict_detail="the worktree could not be assessed"
                kept_count=$(( kept_count + 1 ))
                if (( dry_run == 1 )); then
                    echo "check-stale-worktrees: [dry-run] would keep and report worktree ${wt_path}: ${verdict_detail}" >&2
                    continue
                fi
                # CONVERT: a report, not a stop -- the worktree is kept exactly
                # as found and the sweep carries on.
                # CENSUS-ANCHOR: stale-worktrees-kept-01
                pgai_emit_error_contract "overwatch.stale_worktree_kept" \
                    "the old worktree of finished task ${task_id} at ${wt_path} was kept, not removed: ${verdict_detail}" \
                    "git -C $(printf '%q' "${wt_path}") status --short" "${project_name}" || true
                overwatch_log_action \
                    "check-stale-worktrees" \
                    "${wt_path}" \
                    "worktree-kept:holds-work" \
                    "none" \
                    "Stale worktree for finished task ${task_id} kept: ${verdict_detail}" \
                || true
                continue
            fi

            echo "check-stale-worktrees: worktree ${wt_path}: no extra commits, nothing uncommitted; removal candidate" >&2
            if (( dry_run == 1 )); then
                echo "check-stale-worktrees: [dry-run] would remove worktree ${wt_path} (no extra commits, clean)" >&2
                overwatch_log_action \
                    "check-stale-worktrees" \
                    "${wt_path}" \
                    "dry-run-would-prune-worktree" \
                    "none" \
                    "Stale worktree for finished task ${task_id} at ${wt_path}; dry-run, would remove" \
                2>/dev/null || true
                continue
            fi

            export _CSW_FIX_TASK_ID="${task_id}" _CSW_FIX_WT_PATH="${wt_path}" _CSW_FIX_DEV_TREE="${dev_tree}"
            export _CSW_FIX_TASKS_ROOT="${tasks_root}" _CSW_FIX_AGE="${age_secs}"
            _CSW_FIX_OUTCOME=""
            local fix_exit=0
            overwatch_halt_first_fix _csw_do_remove || fix_exit=$?
            unset _CSW_FIX_TASK_ID _CSW_FIX_WT_PATH _CSW_FIX_DEV_TREE _CSW_FIX_TASKS_ROOT _CSW_FIX_AGE

            if (( fix_exit == 3 )); then
                echo "check-stale-worktrees: HALT_OVERWATCH guard tripped; aborting" >&2
                break
            elif (( fix_exit == 4 )); then
                echo "check-stale-worktrees: per-repo flock contended; aborting" >&2
                break
            elif (( fix_exit == 5 )); then
                echo "check-stale-worktrees: fix deferred: HALT present; aborting" >&2
                break
            elif (( fix_exit != 0 )); then
                echo "check-stale-worktrees: removal of ${wt_path} failed (exit ${fix_exit}); worktree left in place" >&2
                continue
            fi
            if [[ "${_CSW_FIX_OUTCOME}" == "removed" ]]; then
                pruned_count=$(( pruned_count + 1 ))
                echo "check-stale-worktrees: removed and pruned worktree ${wt_path}" >&2
            else
                kept_count=$(( kept_count + 1 ))
            fi
        fi
    done

    echo "check-stale-worktrees: complete; removed=${pruned_count}, kept=${kept_count}, bug-filed=${bug_count}" >&2
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation entry point.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
    overwatch_check_stale_worktrees "$@"
    exit $?
fi
