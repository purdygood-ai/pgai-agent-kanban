#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-stale-active-rc.sh
#
# OVERWATCH detection module: detect a stale Active RC in release-state.md.
#
# A stale Active RC is defined as:
#   - release-state.md shows "Active RC: vX.Y.Z" (non-none), AND
#   - a git tag matching that version (with branch_prefix applied) exists in
#     the dev tree, AND
#   - no local rc/<version> branch (with branch_prefix applied) exists in the
#     dev tree.
#
# Branch names and tag names are resolved using the project's branch_prefix
# from project.cfg (e.g. branch_prefix=ai_ → branch is ai_rc/vX.Y.Z, tag is
# ai_vX.Y.Z).  When branch_prefix is empty the bare names are used.
#
# This condition indicates a release completed (tag exists) but the RC state
# was never reset (branch gone, tag present, state file stuck). OVERWATCH
# corrects it by:
#   1. Backing up release-state.md
#   2. Resetting "Active RC" to "none" (clearing RC Opened At / RC Opened By Task)
#   3. Logging the action
#
# A closing RC is left alone. When the stale condition holds and a close
# marker for the version exists -- <project root>/release-state/<version>.closing,
# which cm/release.sh keeps from just before the tag until its closing summary
# -- the release's close is unfinished, and the check looks up the CM release
# task for the version:
#   - The task is CM-*-release-<version without the "v", dots as dashes>
#     (v3.18.0 -> CM-*-release-3-18-0), looked for in the project's tasks/
#     folder and in its archive, <kanban root>/archive/<project>/tasks/ (the
#     tree archive/layout.py describes).
#   - A live match whose status.md ## State is not DONE or WONT-DO (BACKLOG,
#     WAITING, WORKING, BLOCKED, or a state that cannot be read) is open: the
#     close is still someone's work, so the check changes no file, writes no
#     inbox entry and logs no action; it narrates the decision on stderr and
#     returns 0.
#   - Otherwise -- every live match DONE or WONT-DO, the task archived, or no
#     such task at all -- nobody will finish the close. The check writes one
#     operator-inbox entry naming the marker (operator_inbox_notice, written
#     --once with a question that names only the version and the marker, so
#     every later pass that meets the same marker reuses that open entry),
#     then resets exactly as above; the action row's reason also names the
#     marker. The marker itself is left in place. An inbox write that fails
#     is one stderr WARNING and the reset still runs.
# A close marker whose version's tag exists but is not at the head of the
# prefixed main branch (<prefix>main) can never be resumed: the release's
# resume needs the tag at main's head (cm/release_resume.sh). Such a marker
# gets one operator-inbox entry naming the version, the finished steps and
# the steps not done (cm_release_close_marker_report_stranded,
# cm/release_close_marker.sh, which reads the marker and records the entry in
# it, so the entry is written once per marker, never once per pass):
#   - for the stale Active RC's own marker, in place of the entry above (the
#     reset runs as described there; an open release task still leaves it
#     alone);
#   - for every other marker, whatever Active RC reads -- none included --
#     with nothing else changed: no reset, no action row.
# Otherwise only the marker's existence is read, never its contents. With no
# marker, detection, reset, backup, log lines and exit status are as
# described above.
#
# A hand-opened RC with nothing planned is the second condition, beside the
# tagged one: Active RC names a version that has no tag, RC Opened By Task
# reads "cm/open-rc.sh (manual)" (what cm/open-rc.sh writes when run with no
# task id), every entry in the project's pm, cm, coder, tester and writer
# queues is DONE or WONT-DO by its own status.md (live, else archived; no
# entries at all counts), and at least one requirements/*.md reads
# ## Status open. Discovery holds that requirement while any RC is open, and
# nothing in the chain closes an RC with no tasks. The check writes one
# operator-inbox entry (operator_inbox_notice, --once, with a question naming
# only the version, so every later pass reuses that open entry) whose
# how-to-answer is the cm/cancel-rc.sh --project <p> --key vX.Y.Z --yes that
# clears it, and logs one action row. It changes no file: no reset, no
# cancel. Under --dry-run it narrates and writes nothing.
#
# An untagged RC the chain opened (RC Opened By Task reads anything else)
# whose release task was finished without a release is the third condition:
# no live CM release task for the version is open (each is DONE or WONT-DO,
# archived, or none exists; that state is read first, so the queues are not
# read while a release is pending) and every queue entry is DONE or WONT-DO,
# whether or not a requirement waits. Nothing in the chain closes that RC.
# The check writes one operator-inbox entry (--once, with a question naming
# only the version) naming the release task by name, its reset.sh --project
# <p> --key <task> when the task is in tasks/, and the cm/cancel-rc.sh above,
# and logs one action row. It changes no file. Under --dry-run it narrates
# and writes nothing. Every queue entry's State is read in one python3 start.
#
# This script is both:
#   - Sourceable (for the OVERWATCH driver): source this file and call
#     overwatch_check_stale_active_rc [--dry-run]
#   - Directly invokable: bash check-stale-active-rc.sh [--dry-run]
#
# Required environment variables (when sourced by OVERWATCH driver):
#   KANBAN_ROOT      — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# For dev tree git plumbing, the script reads dev_tree_path from:
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/project.cfg (preferred)
#   $KANBAN_ROOT/projects/$OVERWATCH_PROJECT/PROJECT.cfg (legacy fallback)
# or falls back to $PGAI_DEV_TREE_PATH if set.
#
# When invoked directly, KANBAN_ROOT defaults to PGAI_AGENT_KANBAN_ROOT_PATH;
# with neither set the script exits non-zero with an error naming both.
# OVERWATCH_PROJECT is kept when set, else the one project projects.cfg
# registers; with several projects registered, or none, the check refuses
# (overwatch_resolve_check_project, overwatch_config.sh).
#
# Usage:
#   bash check-stale-active-rc.sh [--dry-run]
#
# Exit codes:
#   0 — completed successfully (no stale RC, or stale RC reset without error)
#   1 — internal error (missing dependencies, unreadable state dir, etc.)
#
# --dry-run: scans and logs findings but does NOT modify release-state.md.
# With a close marker present it writes nothing at all -- no release-state.md
# change, no inbox entry, no marker update, no action row -- and narrates on
# stderr the decision a live pass would take.

# This file's directory, as an absolute path
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CSARC_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || _CSARC_SELF_DIR=""

# overwatch_registered_projects and overwatch_branch_prefix: the shared
# projects.cfg and branch_prefix readers.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"

# ---------------------------------------------------------------------------
# _csarc_resolve_env
# Resolve KANBAN_ROOT, OVERWATCH_PROJECT, and the dev tree path from the env.
# Sets _CSARC_DEV_TREE in the calling scope.
# Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_csarc_resolve_env() {
    overwatch_resolve_check_project check-stale-active-rc || return 1

    # Resolve dev tree path: project.cfg takes precedence over env (falls back to PROJECT.cfg for legacy installs)
    local _proj_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"
    local cfg_file=""
    if [[ -f "${_proj_root}/project.cfg" ]]; then
        cfg_file="${_proj_root}/project.cfg"
    elif [[ -f "${_proj_root}/PROJECT.cfg" ]]; then
        cfg_file="${_proj_root}/PROJECT.cfg"
    fi
    _CSARC_DEV_TREE=""
    # The documented dev_tree_path chain (overwatch_dev_tree, overwatch_config.sh):
    # project.cfg, then PGAI_DEV_TREE_PATH, then kanban.cfg [paths].
    _CSARC_DEV_TREE="$(overwatch_dev_tree "${OVERWATCH_PROJECT}")" || _CSARC_DEV_TREE=""
    if [[ -z "${_CSARC_DEV_TREE}" ]]; then
        echo "check-stale-active-rc: cannot resolve dev tree path (set PGAI_DEV_TREE_PATH or ensure project.cfg has dev_tree_path)" >&2
        return 1
    fi
    if [[ ! -d "${_CSARC_DEV_TREE}" ]]; then
        echo "check-stale-active-rc: dev tree path does not exist: ${_CSARC_DEV_TREE}" >&2
        return 1
    fi

    # Read branch_prefix through the shared reader (pp_branch_prefix): empty
    # when unset or `branch_prefix = ""` (no prefix); an invalid value refuses.
    _CSARC_BRANCH_PREFIX=""
    if [[ -n "${cfg_file}" ]]; then
        _CSARC_BRANCH_PREFIX="$(overwatch_branch_prefix "${OVERWATCH_PROJECT}")" || return 1
    fi

    return 0
}

# release_state_value reads Active RC through the one release-state reader;
# pp_run_ops reaches the release-state writer.
# shellcheck source=../cm/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../cm/common.sh"

# operator_inbox_notice: the one operator-inbox entry a closing RC whose
# release task is closed gets (inbox module, write_entry --once).
# shellcheck source=../operator_inbox_notice.sh
source "$(dirname "${BASH_SOURCE[0]}")/../operator_inbox_notice.sh"

# cm_release_close_marker_stranded_heads / _report_stranded: the one inbox
# entry a close marker whose tag is not at main's head gets.
# shellcheck source=../cm/release_close_marker.sh
source "$(dirname "${BASH_SOURCE[0]}")/../cm/release_close_marker.sh"

# ---------------------------------------------------------------------------
# _csarc_read_active_rc <release_state_file>
# Echo the current Active RC value from release-state.md as written, or
# "none" when the file, the heading or a value is missing.
# ---------------------------------------------------------------------------
_csarc_read_active_rc() {
    release_state_value "$1" "Active RC"
}

# ---------------------------------------------------------------------------
# _csarc_tag_exists <dev_tree> <version> [prefix]
# Returns 0 if a git tag matching <prefix><version> exists in the dev tree.
# <version> is the bare version string e.g. "v0.21.42".
# <prefix> is the optional branch_prefix (e.g. "ai_"); default is empty.
# Uses git plumbing (git tag --list) per task constraints.
# ---------------------------------------------------------------------------
_csarc_tag_exists() {
    local dev_tree="$1"
    local version="$2"
    local prefix="${3:-}"
    local result
    result="$(git -C "${dev_tree}" tag --list "${prefix}${version}" 2>/dev/null)" || return 1
    [[ -n "${result}" ]]
}

# ---------------------------------------------------------------------------
# _csarc_rc_branch_exists <dev_tree> <version> [prefix]
# Returns 0 if a local branch named <prefix>rc/<version> exists in the dev tree.
# <version> is the bare version string e.g. "v0.21.42".
# <prefix> is the optional branch_prefix (e.g. "ai_"); default is empty.
# Uses git plumbing (git branch --list) per task constraints.
# ---------------------------------------------------------------------------
_csarc_rc_branch_exists() {
    local dev_tree="$1"
    local version="$2"
    local prefix="${3:-}"
    local result
    result="$(git -C "${dev_tree}" branch --list "${prefix}rc/${version}" 2>/dev/null)" || return 1
    [[ -n "${result}" ]]
}

# ---------------------------------------------------------------------------
# _csarc_release_task_name <version>
# Echo the find(1) -name pattern of the CM release task for <version>:
# CM-*-release-3-18-0 for v3.18.0 (leading "v" dropped, dots as dashes).
# ---------------------------------------------------------------------------
_csarc_release_task_name() {
    local bare="${1#[vV]}"
    printf 'CM-*-release-%s' "${bare//./-}"
}

# ---------------------------------------------------------------------------
# _csarc_task_state <status_file>
# Echo the task's ## State value upper-cased with whitespace removed; empty
# when the file or the section is missing. Read by read_md_field, the one
# bash section reader (md_field.sh, loaded by cm/common.sh).
# ---------------------------------------------------------------------------
_csarc_task_state() {
    [[ -f "$1" ]] || return 0
    local state=""
    state="$(read_md_field --value "$1" State 2>/dev/null)" || state=""
    printf '%s' "${state}" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]'
}

# ---------------------------------------------------------------------------
# _csarc_release_task_open <tasks_dir> <archive_tasks_dir> <version>
# Returns 0 when a live CM release task for <version> is open (its State is
# neither DONE nor WONT-DO, an unreadable State included), 1 otherwise.
# Either way echoes one line describing what was found, for the narration
# and the inbox entry.
# ---------------------------------------------------------------------------
_csarc_release_task_open() {
    local tasks_dir="$1" archive_tasks_dir="$2" version="$3"
    local name dir id state
    local -a closed=() archived=()
    name="$(_csarc_release_task_name "${version}")"

    while IFS= read -r dir; do
        [[ -n "${dir}" ]] || continue
        id="${dir##*/}"
        state="$(_csarc_task_state "${dir}/status.md")"
        case "${state}" in
            DONE|WONT-DO) closed+=("${id} is ${state}") ;;
            "") printf 'release task %s has no readable ## State in %s' "${id}" "${dir}/status.md"; return 0 ;;
            *) printf 'release task %s is %s' "${id}" "${state}"; return 0 ;;
        esac
    done < <(find "${tasks_dir}" -mindepth 1 -maxdepth 1 -type d -name "${name}" 2>/dev/null | sort)

    while IFS= read -r dir; do
        [[ -n "${dir}" ]] && archived+=("${dir##*/} is archived")
    done < <(find "${archive_tasks_dir}" -mindepth 1 -maxdepth 1 -type d -name "${name}" 2>/dev/null | sort)

    local -a found=("${closed[@]}" "${archived[@]}")
    if (( ${#found[@]} == 0 )); then
        printf 'no release task named %s in %s or %s' "${name}" "${tasks_dir}" "${archive_tasks_dir}"
    else
        local joined
        joined="$(printf '%s; ' "${found[@]}")"
        printf 'release task %s' "${joined%; }"
    fi
    return 1
}

# ---------------------------------------------------------------------------
# _csarc_queues_finished <project_root> <archive_tasks_dir>
# Returns 0 when every entry in the pm, cm, coder, tester and writer queues
# is DONE or WONT-DO by its own status.md (the live task folder, else the
# archived one), or the queues hold no entry; 1 when any entry is not, or
# its State cannot be read. Echoes the first unfinished entry on a 1. Every
# State is read by one read_md_fields call: one python3 start however many
# entries the queues hold.
# ---------------------------------------------------------------------------
_csarc_queues_finished() {
    local project_root="$1" archive_tasks_dir="$2"
    local agent queue line status_file state i
    local -a ids=() files=() fields=()
    for agent in pm cm coder tester writer; do
        queue="${project_root}/tasks/queues/${agent}_backlog.md"
        [[ -f "${queue}" ]] || continue
        while IFS= read -r line; do
            [[ "${line}" =~ ^[[:space:]]*-[[:space:]]*\[.?\][[:space:]]+([^[:space:]]+) ]] || continue
            status_file="${project_root}/tasks/${BASH_REMATCH[1]}/status.md"
            [[ -f "${status_file}" ]] || status_file="${archive_tasks_dir}/${BASH_REMATCH[1]}/status.md"
            ids+=("${BASH_REMATCH[1]}")
            files+=("${status_file}")
        done < "${queue}"
    done
    (( ${#files[@]} > 0 )) || return 0
    # A missing status.md is a record of status 1 and an empty value: unfinished.
    read_md_fields fields --section=State --value -- "${files[@]}" 2>/dev/null || fields=()
    for i in "${!ids[@]}"; do
        state="${fields[2 * i + 1]:-}"
        state="${state//[[:space:]]/}"
        state="${state^^}"
        case "${state}" in
            DONE|WONT-DO) ;;
            *) printf '%s (%s)' "${ids[i]}" "${state:-no readable State}"; return 1 ;;
        esac
    done
    return 0
}

# ---------------------------------------------------------------------------
# _csarc_open_requirement <project_root>
# Echoes the first requirements/*.md (README.md aside) whose ## Status reads
# open, and returns 0; returns 1 when none does. A "##" line inside a closed
# fenced code block is a sample, not a heading; an unclosed fence hides nothing.
# ---------------------------------------------------------------------------
_csarc_open_requirement() {
    local file status
    for file in "$1"/requirements/*.md; do
        [[ -f "${file}" && "${file##*/}" != "README.md" ]] || continue
        status="$(read_md_field --closed-fences --value "${file}" Status 2>/dev/null)" || status=""
        status="$(printf '%s' "${status}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
        if [[ "${status}" == "open" ]]; then
            printf '%s' "${file}"
            return 0
        fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# _csarc_hand_opened_rc <project_root> <rs_file> <active_rc> <dry_run>
# The second condition: an untagged Active RC opened by hand with nothing
# planned, while a requirement waits. Writes one operator-inbox entry and one
# action row; changes no file. Silent (status 0) when any part does not hold.
# An RC the chain opened is handed to _csarc_unreleased_rc.
# ---------------------------------------------------------------------------
_csarc_hand_opened_rc() {
    local project_root="$1" rs_file="$2" version="$3" dry_run="$4"
    local project="${OVERWATCH_PROJECT}" root="${KANBAN_ROOT}"
    local opened_by unfinished requirement entry cancel_cmd question meanwhile how_to_answer
    opened_by="$(release_state_value "${rs_file}" "RC Opened By Task" 2>/dev/null)" || opened_by=""
    if [[ "${opened_by}" != "cm/open-rc.sh (manual)" ]]; then
        _csarc_unreleased_rc "${project_root}" "${rs_file}" "${version}" "${dry_run}" "${opened_by}"
        return 0
    fi
    if ! unfinished="$(_csarc_queues_finished "${project_root}" "${root}/archive/${project}/tasks")"; then
        echo "check-stale-active-rc: ${version} was opened by hand and ${unfinished} is still queued; not a hand-opened RC with nothing planned" >&2
        return 0
    fi
    requirement="$(_csarc_open_requirement "${project_root}")" || {
        echo "check-stale-active-rc: ${version} was opened by hand with nothing planned, but no requirement waits; nothing to report" >&2
        return 0
    }
    cancel_cmd="$(printf '%q' "${root}/scripts/cm/cancel-rc.sh") --project $(printf '%q' "${project}") --key $(printf '%q' "${version}") --yes"
    if (( dry_run == 1 )); then
        echo "check-stale-active-rc: [dry-run] ${version} was opened by hand with nothing planned while ${requirement} waits; would write one operator-inbox entry naming ${cancel_cmd}" >&2
        return 0
    fi
    question="RC ${version} was opened by hand with nothing planned for it, so discovery holds every waiting requirement until it closes. Cancel it so the chain can plan and open the RC itself?"
    meanwhile="Discovery treats any open RC as a busy chain and nothing in the chain closes an RC with no tasks; ${requirement} is waiting. OVERWATCH's stale-Active-RC check changed no file."
    how_to_answer="Cancel the hand-opened RC: ${cancel_cmd} — the next PM wake then queues the requirement and the chain opens the RC. List this entry with \`$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${project}") list\` and close it with the same script's close command."
    if entry="$(operator_inbox_notice "${root}" "${project}" "rc:${version}" \
        "${question}" "${meanwhile}" "${how_to_answer}")"; then
        echo "check-stale-active-rc: operator inbox ${entry} names hand-opened RC ${version}" >&2
    else
        echo "check-stale-active-rc: WARNING: ${entry}; hand-opened RC ${version} not reported" >&2
        entry="not written"
    fi
    overwatch_log_action \
        "check-stale-active-rc" \
        "${rs_file}" \
        "hand-opened-rc-reported" \
        "none" \
        "Active RC ${version} was opened by hand (RC Opened By Task: ${opened_by}) with nothing planned while ${requirement} waits; operator inbox ${entry}; no file changed" \
    || true
    return 0
}

# ---------------------------------------------------------------------------
# _csarc_unreleased_rc <project_root> <rs_file> <active_rc> <dry_run> <opened_by>
# The third condition: an untagged Active RC the chain opened whose CM release
# task is finished (DONE, WONT-DO, archived or absent) while every queued task
# is DONE or WONT-DO, so nothing will close it. The release task's state is
# read first, so the queues are not read while a release is pending. Writes
# one operator-inbox entry naming the release task by name (with its
# reset.sh when it is in tasks/) and the cm/cancel-rc.sh that clears the RC,
# and one action row; changes no file. Silent (status 0) when any part does
# not hold.
# ---------------------------------------------------------------------------
_csarc_unreleased_rc() {
    local project_root="$1" rs_file="$2" version="$3" dry_run="$4" opened_by="$5"
    local project="${OVERWATCH_PROJECT}" root="${KANBAN_ROOT}"
    local archive="${KANBAN_ROOT}/archive/${OVERWATCH_PROJECT}/tasks"
    local finding unfinished requirement="" release_task="" waiting entry
    local cancel_cmd reset_cmd="" remedy question meanwhile how_to_answer
    if finding="$(_csarc_release_task_open "${project_root}/tasks" "${archive}" "${version}")"; then
        echo "check-stale-active-rc: ${version} was opened by the chain and ${finding}; the release is pending" >&2
        return 0
    fi
    if ! unfinished="$(_csarc_queues_finished "${project_root}" "${archive}")"; then
        echo "check-stale-active-rc: ${version}: ${finding}, but ${unfinished} is still queued; nothing to report" >&2
        return 0
    fi
    release_task="$(find "${project_root}/tasks" -mindepth 1 -maxdepth 1 -type d \
        -name "$(_csarc_release_task_name "${version}")" 2>/dev/null | sort | tail -n 1)"
    release_task="${release_task##*/}"
    requirement="$(_csarc_open_requirement "${project_root}")" || requirement=""
    cancel_cmd="$(printf '%q' "${root}/scripts/cm/cancel-rc.sh") --project $(printf '%q' "${project}") --key $(printf '%q' "${version}") --yes"
    if [[ -n "${release_task}" ]]; then
        reset_cmd="$(printf '%q' "${root}/scripts/reset.sh") --project $(printf '%q' "${project}") --key $(printf '%q' "${release_task}")"
        remedy="Put the release task ${release_task} back: ${reset_cmd} — the next CM wake runs the release. Or cancel the RC: ${cancel_cmd}"
    else
        remedy="No release task for ${version} is in tasks/, so cancel the RC: ${cancel_cmd}${requirement:+ — the next PM wake then plans the waiting work}"
    fi
    if (( dry_run == 1 )); then
        echo "check-stale-active-rc: [dry-run] ${version}: ${finding}, and nothing is queued; would write one operator-inbox entry naming ${reset_cmd:+${reset_cmd} and }${cancel_cmd}" >&2
        return 0
    fi
    waiting="${requirement:+; ${requirement##*/} is waiting}"
    question="RC ${version} is open, but its release task was finished without a release and nothing else is queued, so nothing in the chain closes it and discovery holds all new work. Put the release task back, or cancel the RC?"
    meanwhile="The chain closes its own RC with its release task; OVERWATCH's stale-Active-RC check found ${finding}${waiting}. It changed no file."
    how_to_answer="${remedy}. List this entry with \`$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${project}") list\` and close it with the same script's close command."
    if entry="$(operator_inbox_notice "${root}" "${project}" "rc:${version}" \
        "${question}" "${meanwhile}" "${how_to_answer}")"; then
        echo "check-stale-active-rc: operator inbox ${entry} names RC ${version}, whose release task was finished without a release" >&2
    else
        echo "check-stale-active-rc: WARNING: ${entry}; RC ${version} whose release task was finished without a release not reported" >&2
        entry="not written"
    fi
    overwatch_log_action \
        "check-stale-active-rc" \
        "${rs_file}" \
        "unreleased-rc-reported" \
        "none" \
        "Active RC ${version} (RC Opened By Task: ${opened_by:-none}): ${finding}, and nothing is queued; operator inbox ${entry}; no file changed" \
    || true
    return 0
}

# ---------------------------------------------------------------------------
# _csarc_report_stranded <marker> <version> <heads> <dry_run>
# The one operator-inbox entry for a close marker whose tag is not at main's
# head; <heads> is cm_release_close_marker_stranded_heads's "<tag> <main>"
# output. Narrates on stderr; under <dry_run> 1 writes nothing. Echoes the
# entry id on stdout when one is recorded; status 1 when the write failed.
# ---------------------------------------------------------------------------
_csarc_report_stranded() {
    local marker="$1" version="$2" heads="$3" dry_run="$4"
    local main_branch="${_CSARC_BRANCH_PREFIX:-}main" out="" entry=""
    if (( dry_run == 1 )); then
        echo "check-stale-active-rc: [dry-run] close marker ${marker}: ${main_branch}'s head is no longer the ${version} tag, so the close cannot be resumed; would write its one operator-inbox entry naming the steps not done" >&2
        return 0
    fi
    if ! out="$(cm_release_close_marker_report_stranded "${KANBAN_ROOT}" "${OVERWATCH_PROJECT}" "${marker}" \
        "${main_branch}" "${heads#* }" "${heads%% *}")"; then
        echo "check-stale-active-rc: WARNING: close marker ${marker}: ${main_branch}'s head is no longer the ${version} tag, and its operator-inbox entry was not written: ${out}" >&2
        return 1
    fi
    entry="$(sed -n 's/^entry_id=//p' <<< "${out}")"
    echo "check-stale-active-rc: close marker ${marker}: ${main_branch}'s head is no longer the ${version} tag, so the close cannot be resumed; operator inbox ${entry} names the steps not done ($(sed -n 's/^not_done=//p' <<< "${out}"))" >&2
    printf '%s\n' "${entry}"
}

# ---------------------------------------------------------------------------
# _csarc_report_stranded_markers <project_root> <active_rc> <dry_run>
# Runs _csarc_report_stranded for every close marker but <active_rc>'s (the
# closing-RC path below handles that one) whose tag is not at main's head.
# ---------------------------------------------------------------------------
_csarc_report_stranded_markers() {
    local dir="$1/release-state" active_rc="$2" dry_run="$3"
    [[ -d "${dir}" ]] || return 0
    local prefix="${_CSARC_BRANCH_PREFIX:-}" marker version heads
    while IFS= read -r marker; do
        [[ -n "${marker}" ]] || continue
        version="$(basename "${marker}" .closing)"
        [[ "${version}" == "${active_rc}" ]] && continue
        heads="$(cm_release_close_marker_stranded_heads "${_CSARC_DEV_TREE}" "${prefix}main" "${prefix}${version}")" \
            || continue
        _csarc_report_stranded "${marker}" "${version}" "${heads}" "${dry_run}" >/dev/null || true
    done < <(find "${dir}" -maxdepth 1 -type f -name '*.closing' 2>/dev/null | sort)
    return 0
}

# ---------------------------------------------------------------------------
# _csarc_do_closing_reset
# Inner function invoked via overwatch_halt_first_fix when a close marker
# exists and its release task is closed. Reads _CSARC_RS_FILE,
# _CSARC_ACTIVE_RC, _CSARC_CLOSE_MARKER and _CSARC_TASK_FINDING.
#
# Writes the one operator-inbox entry naming the marker, then runs
# _csarc_do_reset. The question names only the version and the marker, so
# write --once matches it on every later pass that meets the same marker.
# When _CSARC_STRANDED_HEADS is set (the tag is not at main's head, so the
# release cannot resume the close) the entry is _csarc_report_stranded's
# instead, naming the steps not done.
# ---------------------------------------------------------------------------
_csarc_do_closing_reset() {
    local version="${_CSARC_ACTIVE_RC}" marker="${_CSARC_CLOSE_MARKER}"
    local project="${OVERWATCH_PROJECT}" root="${KANBAN_ROOT}"
    local question meanwhile how_to_answer entry=""
    if [[ -n "${_CSARC_STRANDED_HEADS:-}" ]]; then
        entry="$(_csarc_report_stranded "${marker}" "${version}" "${_CSARC_STRANDED_HEADS}" 0)" || entry=""
        _CSARC_INBOX_ENTRY="${entry:-not written}"
        echo "check-stale-active-rc: the reset runs (close marker ${marker}, operator inbox ${_CSARC_INBOX_ENTRY})" >&2
        _csarc_do_reset
        return
    fi
    question="${version} is tagged but its close never finished: the close marker ${marker} is still in place and no open release task will finish it. Finish the close, or drop the marker?"
    meanwhile="OVERWATCH's stale-Active-RC check found ${_CSARC_TASK_FINDING}, so it is resetting Active RC ${version} (with RC Opened At and RC Opened By Task) to none in ${_CSARC_RS_FILE}, after a backup under overwatch/backups/, and leaving the marker in place."
    how_to_answer="To finish the close, run the release again: it resumes from the marker while Active RC reads none: $(printf '%q' "${root}/scripts/cm/release.sh") --project $(printf '%q' "${project}"). If the close should not be finished, remove the marker: rm $(printf '%q' "${marker}"). List this entry with \`$(printf '%q' "${root}/scripts/inbox.sh") --project $(printf '%q' "${project}") list\` and close it with the same script's close command."

    if entry="$(operator_inbox_notice "${root}" "${project}" "rc:${version}" \
        "${question}" "${meanwhile}" "${how_to_answer}")"; then
        echo "check-stale-active-rc: operator inbox ${entry} names close marker ${marker}" >&2
        _CSARC_INBOX_ENTRY="${entry}"
    else
        echo "check-stale-active-rc: WARNING: ${entry}; the reset runs anyway (close marker ${marker})" >&2
        _CSARC_INBOX_ENTRY="not written"
    fi

    _csarc_do_reset
}

# ---------------------------------------------------------------------------
# _csarc_do_reset
# Inner function invoked via overwatch_halt_first_fix.
# Reads _CSARC_RS_FILE and _CSARC_ACTIVE_RC from the environment.
#
# Actions:
#   1. Backup release-state.md via overwatch_backup_file
#   2. Reset Active RC, RC Opened At and RC Opened By Task to none through
#      the release-state writer (cm/write_rc_state.py release-state)
#   3. Log the action via overwatch_log_action
# ---------------------------------------------------------------------------
_csarc_do_reset() {
    local rs_file="${_CSARC_RS_FILE}"
    local stale_rc="${_CSARC_ACTIVE_RC}"
    local backup_path="none"

    # Backup before modify
    local bpath
    bpath="$(overwatch_backup_file "${rs_file}")" || {
        echo "check-stale-active-rc: backup failed for ${rs_file}" >&2
        return 1
    }
    backup_path="${bpath}"

    # Reset Active RC, RC Opened At and RC Opened By Task to none through the
    # release-state writer, which rewrites only those three fields, keeps every
    # other line (Last Released, appended event blocks), and writes atomically.
    local write_err
    if ! write_err="$(pp_run_ops pgai_agent_kanban.cm.write_rc_state release-state "${rs_file}" \
        --active-rc none --rc-opened-at none --rc-opened-by-task none 2>&1 >/dev/null)"; then
        echo "check-stale-active-rc: failed to write reset release-state.md at ${rs_file}: ${write_err}" >&2
        return 1
    fi

    # Log; a reset run for a closing RC also names its marker and inbox entry.
    local reason="Stale Active RC ${stale_rc}: prefixed tag and rc/ branch confirmed absent; reset to none"
    if [[ -n "${_CSARC_CLOSE_MARKER:-}" ]]; then
        reason+="; close marker ${_CSARC_CLOSE_MARKER} left in place (${_CSARC_TASK_FINDING:-release task closed}; operator inbox ${_CSARC_INBOX_ENTRY:-not written})"
    fi
    overwatch_log_action \
        "check-stale-active-rc" \
        "${rs_file}" \
        "active-rc-reset-to-none" \
        "${backup_path}" \
        "${reason}" \
    || true

    return 0
}

# ---------------------------------------------------------------------------
# overwatch_check_stale_active_rc [--dry-run]
# Main detection function.
# Returns 0 on success, 1 on internal error.
# ---------------------------------------------------------------------------
overwatch_check_stale_active_rc() {
    local dry_run=0
    local arg
    for arg in "$@"; do
        if [[ "${arg}" == "--dry-run" ]]; then
            dry_run=1
        fi
    done
    # Set below only when a close marker is found; never inherited.
    unset _CSARC_CLOSE_MARKER _CSARC_TASK_FINDING _CSARC_INBOX_ENTRY _CSARC_STRANDED_HEADS

    _csarc_resolve_env || return 1

    local project_name="${OVERWATCH_PROJECT}"
    local project_root="${KANBAN_ROOT}/projects/${project_name}"
    local rs_file="${project_root}/release-state.md"

    if [[ ! -f "${rs_file}" ]]; then
        echo "check-stale-active-rc: release-state.md not found at ${rs_file}" >&2
        return 1
    fi

    # Source overwatch_protocol.sh if not already loaded
    if ! declare -f overwatch_log_action >/dev/null 2>&1; then
        local lib_dir
        lib_dir="${_CSARC_SELF_DIR}"
        [[ -n "${lib_dir}" ]] || {
            echo "check-stale-active-rc: cannot resolve lib dir" >&2
            return 1
        }
        if [[ -f "${lib_dir}/../overwatch_protocol.sh" ]]; then
            # shellcheck source=/dev/null
            source "${lib_dir}/../overwatch_protocol.sh"
        else
            echo "check-stale-active-rc: overwatch_protocol.sh not found relative to ${lib_dir}" >&2
            return 1
        fi
    fi

    if (( dry_run == 0 )); then
        # Verify overwatch state dir exists for live mode
        local state_dir="${KANBAN_ROOT}/projects/${project_name}/overwatch"
        if [[ ! -d "${state_dir}" ]]; then
            echo "check-stale-active-rc: overwatch state dir missing: ${state_dir}" >&2
            return 1
        fi
    fi

    local branch_prefix="${_CSARC_BRANCH_PREFIX:-}"
    echo "check-stale-active-rc: project=${project_name} branch_prefix='${branch_prefix}'" >&2

    # Read current Active RC
    local active_rc
    active_rc="$(_csarc_read_active_rc "${rs_file}")"

    # Close markers of other versions whose close can never be resumed.
    _csarc_report_stranded_markers "${project_root}" "${active_rc:-none}" "${dry_run}"

    if [[ -z "${active_rc}" || "${active_rc}" == "none" ]]; then
        echo "check-stale-active-rc: Active RC is none; nothing to check" >&2
        return 0
    fi

    echo "check-stale-active-rc: Active RC is ${active_rc}; checking for stale state" >&2

    local prefixed_tag="${branch_prefix}${active_rc}"
    local prefixed_rc_branch="${branch_prefix}rc/${active_rc}"

    # Condition 1: tag must exist (using project's branch_prefix)
    if ! _csarc_tag_exists "${_CSARC_DEV_TREE}" "${active_rc}" "${branch_prefix}"; then
        echo "check-stale-active-rc: tag ${prefixed_tag} does not exist; no stale state" >&2
        _csarc_hand_opened_rc "${project_root}" "${rs_file}" "${active_rc}" "${dry_run}"
        return 0
    fi
    echo "check-stale-active-rc: tag ${prefixed_tag} exists" >&2

    # Condition 2: rc/ branch must NOT exist (using project's branch_prefix)
    if _csarc_rc_branch_exists "${_CSARC_DEV_TREE}" "${active_rc}" "${branch_prefix}"; then
        echo "check-stale-active-rc: branch ${prefixed_rc_branch} still exists; Active RC is not stale" >&2
        return 0
    fi
    echo "check-stale-active-rc: branch ${prefixed_rc_branch} absent — stale Active RC confirmed" >&2

    # Condition 3: a close marker for the version means the release's close
    # is unfinished; it is left alone while its release task is open.
    local close_marker="${project_root}/release-state/${active_rc}.closing"
    if [[ -e "${close_marker}" ]]; then
        local task_finding=""
        if task_finding="$(_csarc_release_task_open "${project_root}/tasks" \
            "${KANBAN_ROOT}/archive/${project_name}/tasks" "${active_rc}")"; then
            echo "check-stale-active-rc: close marker ${close_marker} exists and ${task_finding}; the close is in progress, Active RC ${active_rc} left as is" >&2
            return 0
        fi
        echo "check-stale-active-rc: close marker ${close_marker} exists and ${task_finding}; no open release task will finish the close" >&2
        if (( dry_run == 1 )); then
            echo "check-stale-active-rc: [dry-run] would write one operator-inbox entry naming ${close_marker}, then reset Active RC from ${active_rc} to none in ${rs_file}" >&2
            return 0
        fi
        export _CSARC_CLOSE_MARKER="${close_marker}"
        export _CSARC_TASK_FINDING="${task_finding}"
        local stranded_heads=""
        if stranded_heads="$(cm_release_close_marker_stranded_heads "${_CSARC_DEV_TREE}" \
            "${branch_prefix}main" "${prefixed_tag}")"; then
            export _CSARC_STRANDED_HEADS="${stranded_heads}"
        fi
    fi

    if (( dry_run == 1 )); then
        echo "check-stale-active-rc: [dry-run] would reset Active RC from ${active_rc} to none in ${rs_file}" >&2
        overwatch_log_action \
            "check-stale-active-rc" \
            "${rs_file}" \
            "dry-run-stale-active-rc-detected" \
            "none" \
            "Stale Active RC ${active_rc} detected (tag ${prefixed_tag} exists, branch ${prefixed_rc_branch} absent); dry-run, no action taken" \
        2>/dev/null || true
        return 0
    fi

    # Live mode: reset via overwatch_halt_first_fix
    export _CSARC_RS_FILE="${rs_file}"
    export _CSARC_ACTIVE_RC="${active_rc}"

    local fix_fn="_csarc_do_reset"
    [[ -n "${_CSARC_CLOSE_MARKER:-}" ]] && fix_fn="_csarc_do_closing_reset"

    local fix_exit=0
    overwatch_halt_first_fix "${fix_fn}" || fix_exit=$?

    unset _CSARC_RS_FILE _CSARC_ACTIVE_RC _CSARC_CLOSE_MARKER _CSARC_TASK_FINDING _CSARC_INBOX_ENTRY \
        _CSARC_STRANDED_HEADS

    if (( fix_exit == 3 )); then
        echo "check-stale-active-rc: HALT_OVERWATCH guard tripped; aborting reset" >&2
        return 0
    elif (( fix_exit == 4 )); then
        echo "check-stale-active-rc: per-repo flock contended; aborting reset" >&2
        return 0
    elif (( fix_exit == 5 )); then
        echo "check-stale-active-rc: fix deferred: HALT present; aborting reset" >&2
        return 0
    elif (( fix_exit != 0 )); then
        echo "check-stale-active-rc: reset failed (exit ${fix_exit})" >&2
        return 1
    fi

    echo "check-stale-active-rc: Active RC reset from ${active_rc} to none" >&2
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation entry point.
# When this script is executed directly (not sourced), call the main function.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]:-}" == "${0}" ]]; then
    overwatch_check_stale_active_rc "$@"
    exit $?
fi
