#!/usr/bin/env bash
# team/scripts/lib/purge-helpers.sh
# Per-category purge functions for purge-old-files.sh.
#
# Source this file from purge-old-files.sh (the entry point) and from unit
# tests that exercise each function in isolation. cleanup.sh also sources it
# for purge_log_archives, which its Step 4 runs on the debug-log archives.
#
# All functions write output in greppable log-tagged form:
#   [WOULD PURGE]    <path>  (apply=false / dry-run mode)
#   [PURGED]         <path>  (apply=true, delete succeeded)
#   [SKIP]           <path>  (item preserved: too recent, wrong state, no status.md,
#                             a prerequisite of an unfinished task, etc.)
#   [SKIP active-RC] <path>  (task referenced by current active RC bundle — never purge)
#   [SKIP blocked]   <path>  (task in BLOCKED state; use --include-blocked to override)
#   [PURGED dir]     <path>  (empty directory removed after purge run)
#   [WOULD PURGE dir] <path> (dry-run: directory would be emptied and removed)
#
# Functions
# ---------
#   get_active_rc                <project_dir>                — public: returns active RC or ""
#   get_rc_referenced_tasks      <project_dir> <rc_version>  — public: returns task-ID list
#   purge_tasks                  <project_root> <days> <apply> <include_blocked>
#   purge_log_archives           <project_root> <days> <apply>
#   purge_shipped_bundles        <project_root> <days> <apply>
#   purge_closed_bugs            <project_root> <days> <apply>
#   purge_closed_priorities      <project_root> <days> <apply>
#   snapshot_nonempty_task_dirs  <project_root>              — returns newline list of non-empty task subdirs
#   purge_empty_task_dirs        <project_root> <snapshot> <apply>
#
# PROTECTED DIRECTORIES (never purged by any function in this file)
# -----------------------------------------------------------------------
# projects/<proj>/artifacts/  — the versioned document library.
#   This directory is written by cm/finalize.sh when PGAI_TARGET_VERSION is set.
#   Published artifacts (v<ver>-<name>.md) are permanent library entries and must
#   NOT be swept by any periodic cleanup.  None of the purge_* functions scan
#   artifacts/ — the protection is structural (they only scan tasks/, logs/,
#   requirements/, bugs/, priority/).  Future additions must maintain this invariant:
#   do not add logic that reads from or removes entries in projects/<proj>/artifacts/.
#   If WRITER task artifacts/ must be purged (they are under tasks/<id>/artifacts/
#   and handled by purge_tasks), that path is distinct from the project-level
#   artifacts/ library and does not fall under this constraint.
#
# Each purge_* category function prints per-item log lines to stdout and on
# exit echoes two values on stdout separated by a space as the final line:
#   <count> <bytes>
# where count is the number of items purged (or would-purge) and bytes is the
# total size in bytes.  Callers use these for summary accounting.
#
# Argument conventions
# --------------------
#   project_root   — absolute path to the project directory (e.g., .../projects/pgai-agent-kanban)
#   days           — integer retention threshold; items older than this many days are candidates
#   apply          — "true" to actually delete; "false" (or anything else) for dry-run
#   include_blocked— "true" to also purge BLOCKED tasks (purge_tasks only)
#
# Closed states
# -------------
#   purge_closed_bugs and purge_closed_priorities treat a file as closed only
#   when its "## Status" is in the shared closed-state list
#   (pgai_agent_kanban.lib.terminal_states: CLOSED_STATES plus
#   LEGACY_STATE_ALIASES), loaded once per call through
#   _purge_load_closed_states.  A legacy alias reads as the closed state it
#   stands for: "superseded" is purged as wont-do and its log line reads
#   "(status=wont-do; recorded as superseded)".  When the list cannot be
#   loaded, nothing reads as closed and both functions purge nothing.
#
# Needed tasks
# ------------
#   purge_tasks keeps a task folder while a task that is not DONE or WONT-DO
#   names it under "## Prerequisites": the wake reads a prerequisite with no
#   folder as unmet, so the waiting task would wait for good.  The map comes
#   from the archive planner's own reader (python3 -m pgai_agent_kanban.archive
#   needed_tasks), loaded once per call through _purge_load_needed_tasks.
#   When it cannot be read, purge_tasks purges no task folder.
#
# Output conventions
# ------------------
#   Per-item lines are emitted to stdout so callers can tee them to the run log.
#   The final stdout line of every purge_* function is "<count> <bytes>" for
#   summary accounting.  All stderr output is for diagnostic messages only.

# release_state_value reads Active RC through the one release-state reader;
# cm/common.sh also loads md_field.sh, whose read_md_field reads every
# other section here.
# shellcheck source=cm/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/cm/common.sh"
# Task folders and the task IDs a bundle names are recognised by the shared
# task-ID shape (kanban_task_id_is_canonical, kanban_task_ids_in_files), with
# or without the legacy CLAUDE- prefix.
# shellcheck source=task_ids.sh
source "$(dirname "${BASH_SOURCE[0]}")/task_ids.sh"
# purge_shipped_bundles finds a version's release notes in the project's dev
# tree through pp_dev_tree_path.
if ! declare -F pp_dev_tree_path >/dev/null 2>&1; then
    # shellcheck source=project_paths.sh
    source "$(dirname "${BASH_SOURCE[0]}")/project_paths.sh"
fi

# ---------------------------------------------------------------------------
# Internal helper: _purge_read_field <file> <field_name>
# Print the first non-blank line of the "## <field_name>" section of a
# markdown file, trimmed and otherwise as written, or an empty line when the
# heading is absent, its body is empty, or the file cannot be read. Always
# returns 0. The section is read by read_md_field (md_field.sh, loaded
# through cm/common.sh) with --exact-heading: the heading line must read
# exactly "## <field_name>" (letter case counts) and the next "##" line ends
# the section.
# ---------------------------------------------------------------------------
_purge_read_field() {
    local file="$1"
    local field="$2"
    local val
    val="$(read_md_field --exact-heading "${file}" "${field}")" || val=""
    val="${val%%$'\n'*}"
    val="${val%"${val##*[![:space:]]}"}"
    echo "${val}"
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_load_closed_states <map_name>
# Fill the caller's associative array <map_name> (declared with local -A)
# from the shared closed-state list: each closed state maps to itself and
# each legacy alias to the closed state it reads as.  Costs one python start.
# Returns 1, leaving the map empty and printing a diagnostic on stderr, when
# the list cannot be loaded -- callers then treat no status as closed.
# ---------------------------------------------------------------------------
_purge_load_closed_states() {
    local -n _purge_closed_map="$1"
    local state reads_as
    while read -r state reads_as; do
        [[ -n "${state}" && -n "${reads_as}" ]] || continue
        _purge_closed_map["${state}"]="${reads_as}"
    done < <(pp_run_ops pgai_agent_kanban.lib.terminal_states closed-map 2>/dev/null)
    if (( ${#_purge_closed_map[@]} == 0 )); then
        echo "purge-helpers: could not load the closed-state list from pgai_agent_kanban.lib.terminal_states; no file will be purged as closed" >&2
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_load_needed_tasks <map_name> <project_root>
# Fill the caller's associative array <map_name> (declared with local -A)
# with each task ID an unfinished task of <project_root> names under
# "## Prerequisites", mapped to the first task that names it.  Costs one
# python start.  Returns 1, leaving the map empty and printing one
# diagnostic on stderr, when the map cannot be read -- the caller then
# purges no task folder.
# ---------------------------------------------------------------------------
_purge_load_needed_tasks() {
    local -n _purge_needed_map="$1"
    local project_root="$2"
    local listing prerequisite waiting read_exit=0
    listing="$(pp_run_ops pgai_agent_kanban.archive needed_tasks --project-root "${project_root}" 2>/dev/null)" \
        || read_exit=$?
    if (( read_exit != 0 )); then
        echo "purge-helpers: could not read which tasks unfinished tasks of ${project_root} wait on (pgai_agent_kanban.archive needed_tasks exited ${read_exit}); no task folder will be purged" >&2
        return 1
    fi
    while read -r prerequisite waiting; do
        [[ -n "${prerequisite}" && -n "${waiting}" ]] || continue
        _purge_needed_map["${prerequisite}"]="${waiting}"
    done <<< "${listing}"
    return 0
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_status_note <recorded_status> <closed_status>
# Print the "status=..." text for a closed item's log line: the closed state,
# plus the recorded value when a legacy alias was read as that state.
# ---------------------------------------------------------------------------
_purge_status_note() {
    local recorded="$1"
    local closed="$2"
    if [[ "${recorded}" == "${closed}" ]]; then
        echo "status=${closed}"
    else
        echo "status=${closed}; recorded as ${recorded}"
    fi
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_read_active_rc <project_root>
# Echo the Active RC value from release-state.md as written, or "none" when
# the file, the heading or a value is missing.
# ---------------------------------------------------------------------------
_purge_read_active_rc() {
    local project_root="$1"
    release_state_value "${project_root}/release-state.md" "Active RC"
}

# ---------------------------------------------------------------------------
# Public helper: get_active_rc <project_dir>
# Returns the active RC version string from <project_dir>/release-state.md,
# or empty string when no active RC is set (value is "none" or file is absent).
#
# Usage:
#   active_rc=$(get_active_rc "$project_dir")
#   if [[ -n "$active_rc" ]]; then ... fi
# ---------------------------------------------------------------------------
get_active_rc() {
    local project_dir="$1"
    local val
    val="$(_purge_read_active_rc "${project_dir}")"
    if [[ "${val}" == "none" ]] || [[ -z "${val}" ]]; then
        echo ""
    else
        echo "${val}"
    fi
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_collect_active_rc_tasks <project_root> <active_rc>
# Build a newline-separated list of task IDs referenced in the active RC's
# bundle requirement files.  Returns empty string if no bundle files found.
# ---------------------------------------------------------------------------
_purge_collect_active_rc_tasks() {
    local project_root="$1"
    local active_rc="$2"
    local req_dir="${project_root}/requirements"
    if [[ -z "${active_rc}" ]] || [[ "${active_rc}" == "none" ]]; then
        echo ""
        return 0
    fi
    # Bundle files are named like: vX.Y.Z-bugfix-bundle-*.md or vX.Y.Z-priority-bundle-*.md
    # The folder and the version stay quoted so a root whose path holds a
    # space is not split; only the `*` is left to the shell.
    local referenced="" bundle_file
    for bundle_file in "${req_dir}/${active_rc}-"*bundle*.md; do
        [[ -f "${bundle_file}" ]] || continue
        local ids
        ids="$(kanban_task_ids_in_files "${bundle_file}")"
        if [[ -n "${ids}" ]]; then
            if [[ -n "${referenced}" ]]; then
                referenced="${referenced}"$'\n'"${ids}"
            else
                referenced="${ids}"
            fi
        fi
    done
    echo "${referenced}"
}

# ---------------------------------------------------------------------------
# Public helper: get_rc_referenced_tasks <project_dir> <rc_version>
# Returns a newline-separated list of task IDs referenced in the bundle
# requirements files for the given RC version.  Returns empty string when no
# bundle files are found or rc_version is empty / "none".
#
# A task ID is any text matching the shared task-ID shape
# (kanban_task_ids_in_files), with or without the legacy CLAUDE- prefix.
#
# Usage:
#   task_list=$(get_rc_referenced_tasks "$project_dir" "$rc_version")
#   if grep -qxF "$task_id" <<< "$task_list"; then ... fi
# ---------------------------------------------------------------------------
get_rc_referenced_tasks() {
    local project_dir="$1"
    local rc_version="$2"
    _purge_collect_active_rc_tasks "${project_dir}" "${rc_version}"
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_task_in_list <task_id> <newline_list>
# Returns 0 (true) if task_id appears in the newline-separated list.
# ---------------------------------------------------------------------------
_purge_task_in_list() {
    local task_id="$1"
    local list="$2"
    [[ -z "${list}" ]] && return 1
    grep -qxF "${task_id}" <<< "${list}"
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_item_size_bytes <path>
# Return size in bytes of <path> (file or directory tree) using du -sb.
# Falls back to du -sk * 1024 if -b not supported (BSD du).
# Returns 0 on error.
# ---------------------------------------------------------------------------
_purge_item_size_bytes() {
    local path="$1"
    local size
    # Try GNU du -sb first, then BSD du -sk.
    size="$(du -sb "${path}" 2>/dev/null | awk '{print $1}')" && [[ -n "${size}" ]] && echo "${size}" && return 0
    size="$(du -sk "${path}" 2>/dev/null | awk '{print $1 * 1024}')" && [[ -n "${size}" ]] && echo "${size}" && return 0
    echo "0"
}

# ---------------------------------------------------------------------------
# Internal helper: _purge_do_delete <path> <apply>
# Delete <path> (file or directory) when apply=true.
# Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_purge_do_delete() {
    local path="$1"
    local apply="$2"
    if [[ "${apply}" == "true" ]]; then
        if [[ -d "${path}" ]]; then
            rm -rf "${path}" 2>/dev/null
        else
            rm -f "${path}" 2>/dev/null
        fi
    fi
}

# ---------------------------------------------------------------------------
# purge_tasks
# Scan <project_root>/tasks/ for terminal-state task folders -- every folder
# whose name is a task ID (kanban_task_id_is_canonical; the legacy CLAUDE-
# prefix is optional) --
# (DONE or WONT-DO, and optionally BLOCKED) whose folder and every file in
# it are older than <days> days: the newest change anywhere in the folder is
# the task's age.  Respects active-RC defense: tasks referenced by the
# current RC's bundle requirements are never purged.  A task that a task
# not DONE or WONT-DO names under "## Prerequisites" is kept with a [SKIP]
# line naming that task, and is purged on a later run once nothing
# unfinished names it; when that map cannot be read no task is purged.
#
# Args:
#   $1  project_root    — absolute path to the project root directory
#   $2  days            — retention threshold in days (integer)
#   $3  apply           — "true" to delete; "false" for dry-run
#   $4  include_blocked — "true" to also purge BLOCKED tasks; "false" to skip
#
# Stdout (final line): "<count> <bytes>"
# ---------------------------------------------------------------------------
purge_tasks() {
    local project_root="$1"
    local days="$2"
    local apply="$3"
    local include_blocked="${4:-false}"

    local tasks_dir="${project_root}/tasks"
    local count=0
    local total_bytes=0

    # Guard: no tasks directory.
    if [[ ! -d "${tasks_dir}" ]]; then
        echo "0 0"
        return 0
    fi

    # Tasks an unfinished task still waits on, read once for the whole loop.
    local -A needed_by=()
    if ! _purge_load_needed_tasks needed_by "${project_root}"; then
        echo "0 0"
        return 0
    fi

    # Collect active-RC task references for the skip guard.
    local active_rc
    active_rc="$(_purge_read_active_rc "${project_root}")"
    local rc_task_list=""
    if [[ "${active_rc}" != "none" ]]; then
        rc_task_list="$(_purge_collect_active_rc_tasks "${project_root}" "${active_rc}")"
    fi

    # Find candidate task folders: named as a task ID and older than <days>
    # days. We use -maxdepth 1 on the tasks dir so we only look at immediate
    # children; anything else there (queues/, scratch) is not a task folder.
    while IFS= read -r -d '' task_dir; do
        [[ -d "${task_dir}" ]] || continue
        local task_id
        task_id="$(basename "${task_dir}")"
        kanban_task_id_is_canonical "${task_id}" || continue

        # Active-RC defense: never purge tasks referenced by the current bundle.
        if _purge_task_in_list "${task_id}" "${rc_task_list}"; then
            echo "[SKIP active-RC] ${task_dir} (referenced by active RC ${active_rc})"
            continue
        fi

        # Read task state from status.md.
        local status_file="${task_dir}/status.md"
        if [[ ! -f "${status_file}" ]]; then
            # No status.md — cannot determine state; skip safely.
            echo "[SKIP] ${task_dir} (no status.md found)"
            continue
        fi

        local task_state
        task_state="$(_purge_read_field "${status_file}" "State")"
        # Normalize to uppercase for comparison.
        task_state="${task_state^^}"

        case "${task_state}" in
            DONE|WONT-DO)
                # Terminal states eligible for purge — proceed.
                ;;
            BLOCKED)
                if [[ "${include_blocked}" == "true" ]]; then
                    : # Proceed — operator explicitly opted in.
                else
                    echo "[SKIP blocked] ${task_dir} (state=BLOCKED; use --include-blocked to purge)"
                    continue
                fi
                ;;
            *)
                # Non-terminal state (BACKLOG, WAITING, WORKING) or unknown — skip.
                echo "[SKIP] ${task_dir} (state=${task_state}; non-terminal)"
                continue
                ;;
        esac

        # A task's age is its newest change: a file changed within the
        # retention keeps the folder. Files only — removing an old log
        # renews its subfolder's time and is not work on the task.
        if [[ -n "$(find "${task_dir}" -type f -mtime "-$(( days + 1 ))" -print -quit 2>/dev/null)" ]]; then
            echo "[SKIP] ${task_dir} (holds a file changed within ${days} days)"
            continue
        fi

        # A task an unfinished task names as a prerequisite stays until that
        # task finishes: the wake reads a prerequisite with no folder as unmet.
        if [[ -n "${needed_by["${task_id}"]:-}" ]]; then
            echo "[SKIP] ${task_dir} (a prerequisite of unfinished task ${needed_by["${task_id}"]})"
            continue
        fi

        # Size before potential deletion.
        local item_bytes
        item_bytes="$(_purge_item_size_bytes "${task_dir}")"

        if [[ "${apply}" == "true" ]]; then
            _purge_do_delete "${task_dir}" "true"
            echo "[PURGED] ${task_dir} (state=${task_state})"
        else
            echo "[WOULD PURGE] ${task_dir} (state=${task_state})"
        fi
        count=$(( count + 1 ))
        total_bytes=$(( total_bytes + item_bytes ))

    done < <(find "${tasks_dir}" -maxdepth 1 -mindepth 1 -type d -mtime "+${days}" -print0 2>/dev/null)

    echo "${count} ${total_bytes}"
}

# ---------------------------------------------------------------------------
# purge_log_archives
# Scan <project_root>/logs/*/archive/ for rotated debug log files whose
# mtime is older than <days> days.  Also scans $KANBAN_ROOT/logs/ for
# purge-*.log and cleanup-*.log files beyond the threshold; with
# KANBAN_ROOT empty that second scan is skipped.  Only files inside an
# archive/ directory one level below <project_root>/logs/ are candidates,
# whatever directory names the root's own path holds.
#
# Args:
#   $1  project_root — absolute path to the project root directory
#   $2  days         — retention threshold in days (integer)
#   $3  apply        — "true" to delete; "false" for dry-run
#
# Stdout (final line): "<count> <bytes>"
# ---------------------------------------------------------------------------
purge_log_archives() {
    local project_root="$1"
    local days="$2"
    local apply="$3"

    local count=0
    local total_bytes=0

    # --- Project-level log archives: <project_root>/logs/*/archive/ ---
    local proj_logs_dir="${project_root}/logs"
    local archive_dir
    for archive_dir in "${proj_logs_dir}"/*/archive; do
        [[ -d "${archive_dir}" && ! -L "${archive_dir}" ]] || continue
        while IFS= read -r -d '' log_file; do
            [[ -f "${log_file}" ]] || continue
            local item_bytes
            item_bytes="$(_purge_item_size_bytes "${log_file}")"
            if [[ "${apply}" == "true" ]]; then
                _purge_do_delete "${log_file}" "true"
                echo "[PURGED] ${log_file}"
            else
                echo "[WOULD PURGE] ${log_file}"
            fi
            count=$(( count + 1 ))
            total_bytes=$(( total_bytes + item_bytes ))
        done < <(find "${archive_dir}" -type f -mtime "+${days}" -print0 2>/dev/null)
    done

    # --- Kanban-root log files: purge-*.log, cleanup-*.log ---
    # KANBAN_ROOT is an env var set by the caller (purge-old-files.sh, cleanup.sh).
    # Guard: only scan when the variable is set and the directory exists.
    local kanban_logs_dir="${KANBAN_ROOT:-}/logs"
    if [[ -n "${KANBAN_ROOT:-}" ]] && [[ -d "${kanban_logs_dir}" ]]; then
        # Only process purge and cleanup log files (not all logs).
        while IFS= read -r -d '' log_file; do
            [[ -f "${log_file}" ]] || continue
            local item_bytes
            item_bytes="$(_purge_item_size_bytes "${log_file}")"
            if [[ "${apply}" == "true" ]]; then
                _purge_do_delete "${log_file}" "true"
                echo "[PURGED] ${log_file}"
            else
                echo "[WOULD PURGE] ${log_file}"
            fi
            count=$(( count + 1 ))
            total_bytes=$(( total_bytes + item_bytes ))
        done < <(find "${kanban_logs_dir}" -maxdepth 1 -type f \
            \( -name 'purge-*.log' -o -name 'cleanup-*.log' \) \
            -mtime "+${days}" -print0 2>/dev/null)
    fi

    echo "${count} ${total_bytes}"
}

# ---------------------------------------------------------------------------
# purge_shipped_bundles
# Scan <project_root>/requirements/ for bundle files matching the patterns
#   *-bugfix-bundle-*.md
#   *-priority-bundle-*.md
# that are older than <days> days AND whose release version has a corresponding
# release-notes entry (confirming the bundle shipped).
#
# Detection logic: extract the version prefix (vX.Y.Z) from the filename and
# look for release-notes/vX.Y.Z.md where the release writes it, the project's
# dev tree (pp_dev_tree_path), then in <project_root>/release-notes/. A bundle
# whose notes are in neither place is skipped, never purged. The dev tree is
# looked up for the project <project_root> names: its basename, under the
# kanban root two levels above it.
#
# Carried items: a shipped bundle that lists an item whose own "## Status"
# is still "running" (pgai_agent_kanban.lib.bundle_items running-items) is
# kept, logged "[SKIP] <path> (lists running item(s) <names> ...)": it is the
# only live record of that item, and removing it would leave the item
# running with nothing to re-offer it. When the listed items cannot be read
# the bundle is kept too.
#
# Args:
#   $1  project_root — absolute path to the project root directory
#   $2  days         — retention threshold in days (integer)
#   $3  apply        — "true" to delete; "false" for dry-run
#
# Stdout (final line): "<count> <bytes>"
# ---------------------------------------------------------------------------
purge_shipped_bundles() {
    local project_root="$1"
    local days="$2"
    local apply="$3"

    local req_dir="${project_root}/requirements"
    local count=0
    local total_bytes=0

    # Guard: no requirements directory.
    if [[ ! -d "${req_dir}" ]]; then
        echo "0 0"
        return 0
    fi

    # Release-notes folders, in lookup order: the dev tree's, where the
    # release writes them, then the project folder's.
    local dev_tree=""
    dev_tree="$(KANBAN_ROOT="$(dirname "$(dirname "${project_root}")")" \
        pp_dev_tree_path "$(basename "${project_root}")" 2>/dev/null)" || dev_tree=""
    local notes_dirs=()
    [[ -n "${dev_tree}" ]] && notes_dirs+=("${dev_tree}/release-notes")
    notes_dirs+=("${project_root}/release-notes")

    # Find bundle files older than <days>.
    while IFS= read -r -d '' bundle_file; do
        [[ -f "${bundle_file}" ]] || continue
        local filename
        filename="$(basename "${bundle_file}")"

        # Skip non-bundle files (double-check the name pattern).
        case "${filename}" in
            *-bugfix-bundle-*.md|*-priority-bundle-*.md) ;;
            *) continue ;;
        esac

        # Extract version: first token split by '-' that starts with 'v'.
        # Filename format: v0.24.8-bugfix-bundle-20260501.md
        local version=""
        version="$(echo "${filename}" | grep -oE '^v[0-9]+\.[0-9]+\.[0-9]+')"
        if [[ -z "${version}" ]]; then
            echo "[SKIP] ${bundle_file} (cannot extract version from filename)"
            continue
        fi

        # Safety gate: require a release-notes entry for this version.
        local notes_dir shipped=false
        for notes_dir in "${notes_dirs[@]}"; do
            if [[ -f "${notes_dir}/${version}.md" ]]; then
                shipped=true
                break
            fi
        done
        if [[ "${shipped}" != "true" ]]; then
            echo "[SKIP] ${bundle_file} (no release-notes/${version}.md — not confirmed shipped)"
            continue
        fi

        # Hold a bundle that is still the only record of a running item.
        local running_items=""
        if ! running_items="$(pp_run_ops pgai_agent_kanban.lib.bundle_items running-items "${bundle_file}")"; then
            echo "[SKIP] ${bundle_file} (could not read the status of its bundled items — kept)"
            continue
        fi
        if [[ -n "${running_items}" ]]; then
            echo "[SKIP] ${bundle_file} (lists running item(s) ${running_items//$'\n'/, } — kept until they close)"
            continue
        fi

        local item_bytes
        item_bytes="$(_purge_item_size_bytes "${bundle_file}")"

        if [[ "${apply}" == "true" ]]; then
            _purge_do_delete "${bundle_file}" "true"
            echo "[PURGED] ${bundle_file} (shipped per release-notes/${version}.md)"
        else
            echo "[WOULD PURGE] ${bundle_file} (shipped per release-notes/${version}.md)"
        fi
        count=$(( count + 1 ))
        total_bytes=$(( total_bytes + item_bytes ))

    done < <(find "${req_dir}" -maxdepth 1 -type f \
        \( -name '*-bugfix-bundle-*.md' -o -name '*-priority-bundle-*.md' \) \
        -mtime "+${days}" -print0 2>/dev/null)

    echo "${count} ${total_bytes}"
}

# ---------------------------------------------------------------------------
# purge_closed_bugs
# Scan <project_root>/bugs/ for bug files whose "## Status" field is a
# closed state (see "Closed states" above; superseded reads as wont-do) and
# whose mtime is older than <days> days.
#
# Skips README.md and any file whose Status is not a closed state.
#
# Args:
#   $1  project_root — absolute path to the project root directory
#   $2  days         — retention threshold in days (integer)
#   $3  apply        — "true" to delete; "false" for dry-run
#
# Stdout (final line): "<count> <bytes>"
# ---------------------------------------------------------------------------
purge_closed_bugs() {
    local project_root="$1"
    local days="$2"
    local apply="$3"

    local bugs_dir="${project_root}/bugs"
    local count=0
    local total_bytes=0

    # Guard: no bugs directory.
    if [[ ! -d "${bugs_dir}" ]]; then
        echo "0 0"
        return 0
    fi

    local -A closed_as=()
    _purge_load_closed_states closed_as || true

    # Find .md files in bugs/ older than <days>.
    while IFS= read -r -d '' bug_file; do
        [[ -f "${bug_file}" ]] || continue
        local filename
        filename="$(basename "${bug_file}")"

        # Never purge README.md or template files.
        case "${filename}" in
            README.md|*.template.md) continue ;;
        esac

        # Read the ## Status field.
        local file_status
        file_status="$(_purge_read_field "${bug_file}" "Status")"
        # Normalize to lowercase for comparison.
        file_status="${file_status,,}"

        # Closed only when the shared list names the status (alias included).
        local closed_status=""
        [[ -n "${file_status}" ]] && closed_status="${closed_as[${file_status}]:-}"
        if [[ -z "${closed_status}" ]]; then
            echo "[SKIP] ${bug_file} (status=${file_status}; not closed)"
            continue
        fi

        local item_bytes status_note
        item_bytes="$(_purge_item_size_bytes "${bug_file}")"
        status_note="$(_purge_status_note "${file_status}" "${closed_status}")"

        if [[ "${apply}" == "true" ]]; then
            _purge_do_delete "${bug_file}" "true"
            echo "[PURGED] ${bug_file} (${status_note})"
        else
            echo "[WOULD PURGE] ${bug_file} (${status_note})"
        fi
        count=$(( count + 1 ))
        total_bytes=$(( total_bytes + item_bytes ))

    done < <(find "${bugs_dir}" -maxdepth 1 -type f -name '*.md' -mtime "+${days}" -print0 2>/dev/null)

    echo "${count} ${total_bytes}"
}

# ---------------------------------------------------------------------------
# purge_closed_priorities
# Scan <project_root>/priority/ for priority files whose "## Status" field
# is a closed state (superseded reads as wont-do) and whose mtime is older
# than <days> days.
# Uses the same detection logic as purge_closed_bugs.
#
# Args:
#   $1  project_root — absolute path to the project root directory
#   $2  days         — retention threshold in days (integer)
#   $3  apply        — "true" to delete; "false" for dry-run
#
# Stdout (final line): "<count> <bytes>"
# ---------------------------------------------------------------------------
purge_closed_priorities() {
    local project_root="$1"
    local days="$2"
    local apply="$3"

    local priority_dir="${project_root}/priority"
    local count=0
    local total_bytes=0

    # Guard: no priority directory.
    if [[ ! -d "${priority_dir}" ]]; then
        echo "0 0"
        return 0
    fi

    local -A closed_as=()
    _purge_load_closed_states closed_as || true

    # Find .md files in priority/ older than <days>.
    while IFS= read -r -d '' pri_file; do
        [[ -f "${pri_file}" ]] || continue
        local filename
        filename="$(basename "${pri_file}")"

        # Never purge README.md or template files.
        case "${filename}" in
            README.md|*.template.md) continue ;;
        esac

        # Read the ## Status field.
        local file_status
        file_status="$(_purge_read_field "${pri_file}" "Status")"
        # Normalize to lowercase for comparison.
        file_status="${file_status,,}"

        # Closed only when the shared list names the status (alias included).
        local closed_status=""
        [[ -n "${file_status}" ]] && closed_status="${closed_as[${file_status}]:-}"
        if [[ -z "${closed_status}" ]]; then
            echo "[SKIP] ${pri_file} (status=${file_status}; not closed)"
            continue
        fi

        local item_bytes status_note
        item_bytes="$(_purge_item_size_bytes "${pri_file}")"
        status_note="$(_purge_status_note "${file_status}" "${closed_status}")"

        if [[ "${apply}" == "true" ]]; then
            _purge_do_delete "${pri_file}" "true"
            echo "[PURGED] ${pri_file} (${status_note})"
        else
            echo "[WOULD PURGE] ${pri_file} (${status_note})"
        fi
        count=$(( count + 1 ))
        total_bytes=$(( total_bytes + item_bytes ))

    done < <(find "${priority_dir}" -maxdepth 1 -type f -name '*.md' -mtime "+${days}" -print0 2>/dev/null)

    echo "${count} ${total_bytes}"
}

# ---------------------------------------------------------------------------
# snapshot_nonempty_task_dirs <project_root>
# Print a newline-separated list of absolute paths to tasks/ subdirectories
# that currently contain at least one file (are non-empty).
# Used before the purge run to detect which directories this run empties.
#
# Args:
#   $1  project_root — absolute path to the project root directory
#
# Stdout: one absolute path per line for each non-empty tasks/ subdir.
# ---------------------------------------------------------------------------
snapshot_nonempty_task_dirs() {
    local project_root="$1"
    local tasks_dir="${project_root}/tasks"

    if [[ ! -d "${tasks_dir}" ]]; then
        return 0
    fi

    # Iterate immediate subdirectories of tasks/.
    while IFS= read -r -d '' task_dir; do
        [[ -d "${task_dir}" ]] || continue
        # Non-empty: at least one file exists anywhere under the directory.
        if find "${task_dir}" -mindepth 1 -maxdepth 3 -type f -print -quit 2>/dev/null | grep -q .; then
            echo "${task_dir}"
        fi
    done < <(find "${tasks_dir}" -maxdepth 1 -mindepth 1 -type d -print0 2>/dev/null)
}

# ---------------------------------------------------------------------------
# purge_empty_task_dirs <project_root> <nonempty_snapshot> <apply>
# Remove tasks/ subdirectories that were non-empty before this purge run
# but are now empty (i.e., were emptied by this run).
# Pre-existing empty directories are NOT removed — this function only cleans
# up directories that this specific run rendered empty.
#
# Args:
#   $1  project_root      — absolute path to the project root directory
#   $2  nonempty_snapshot — newline-separated list of paths that were non-empty
#                           before the run (from snapshot_nonempty_task_dirs)
#   $3  apply             — "true" to actually remove dirs; "false" for dry-run
#
# Stdout: one log line per directory removed (or would-remove).
# ---------------------------------------------------------------------------
purge_empty_task_dirs() {
    local project_root="$1"
    local nonempty_snapshot="$2"
    local apply="$3"

    if [[ -z "${nonempty_snapshot}" ]]; then
        return 0
    fi

    # For each directory that was non-empty before the run, check if it is
    # now empty (no files remain at any depth).
    while IFS= read -r task_dir; do
        [[ -z "${task_dir}" ]] && continue

        # If the directory was removed wholesale by purge_tasks, skip — it is
        # already gone and does not need a separate rmdir pass.
        [[ -d "${task_dir}" ]] || continue

        # Check if any files remain inside the directory.
        if find "${task_dir}" -mindepth 1 -maxdepth 3 -type f -print -quit 2>/dev/null | grep -q .; then
            # Still has files — not emptied by this run; leave alone.
            continue
        fi

        # Directory exists but is now empty (or contains only empty subdirs).
        if [[ "${apply}" == "true" ]]; then
            rm -rf "${task_dir}" 2>/dev/null \
                && echo "[PURGED dir] ${task_dir} (emptied by this run)" \
                || echo "[WARN] failed to remove empty dir: ${task_dir}"
        else
            echo "[WOULD PURGE dir] ${task_dir} (would be emptied by this run)"
        fi
    done <<< "${nonempty_snapshot}"
}
