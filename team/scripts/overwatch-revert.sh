#!/usr/bin/env bash
# team/scripts/overwatch-revert.sh
#
# OVERWATCH revert tool — restore files from a timestamped backup directory.
#
# Each OVERWATCH action that modifies a file first calls overwatch_backup_file,
# which stores a copy keyed on the source's own path:
#   $KANBAN_ROOT/projects/<project>/overwatch/backups/<TIMESTAMP>/project-root/<path in the project>
#   $KANBAN_ROOT/projects/<project>/overwatch/backups/<TIMESTAMP>/absolute/<absolute path>
#
# This script is the operator escape hatch: given a TIMESTAMP, it reads the
# matching entries from actions.log and copies each backed-up file back to
# the source path recorded in its backup path (older backups, stored by
# basename, fall back to locating the original from the row's target). A row
# whose backup column lists several comma-separated backups restores every
# one of them, and rows are undone newest first, so a file two actions in
# one firing touched ends at its pre-firing content.
#
# Each actions.log line is split at exactly its tabs into six fields, so an
# empty field stays empty and never shifts the fields after it
# (_or_read_record). A comma in the backup column separates two backups only
# where the text before it names a backup file, so a backup path that itself
# holds a comma -- under a kanban root such as /srv/k,root -- is restored
# whole (_or_split_backups).
#
# Usage:
#   overwatch-revert.sh [OPTIONS] <TIMESTAMP>
#   overwatch-revert.sh --list
#   overwatch-revert.sh --show <TIMESTAMP>
#
# Modes:
#   <TIMESTAMP>          Restore all files backed up under backups/<TIMESTAMP>/
#   --list               List all timestamps that have backup directories
#   --show <TIMESTAMP>   Print action-log entries for <TIMESTAMP>; no changes made
#
# Options:
#   --project <name>     OVERWATCH project name (required unless OVERWATCH_PROJECT
#                        env var is set; no silent default)
#   --kanban-root <path> Kanban root directory (default: $PGAI_AGENT_KANBAN_ROOT_PATH,
#                        else read from this install's shell-env)
#   --dry-run            Show what would be restored without making any changes
#   --force              Restore even over a target changed since the firing
#   -h, --help           Print the usage summary to stdout and exit 0
#
# Safety:
#   - A live revert takes the project's repo lock (holder overwatch-revert,
#     op overwatch-revert:<TIMESTAMP>, task none) and refuses, exit 2, while
#     a wake chain or an OVERWATCH fix holds it.
#   - A target modified more than a couple of seconds after the action-log
#     row that backed it up has changed since the firing: the revert refuses,
#     exit 2, naming every such file and restoring nothing, unless --force.
#   - The operator inbox is never copied back. Only the entries the firing
#     added (named by its rows, "inbox entry INBOX-NNNN written") are
#     removed; entries and answers written later stay. An entry of the
#     firing's that has been answered or closed since counts as changed.
#
# Idempotency:
#   Running twice with the same TIMESTAMP is safe. On the second run the script
#   finds the first run's revert-completed row whose target is exactly that
#   TIMESTAMP in actions.log (a row for TIMESTAMP/<task> does not count),
#   logs a revert-noop entry, and exits 0 without comparing any file contents.
#
# Constraints:
#   - Refuses to run if backups/<TIMESTAMP>/ does not exist
#   - Never deletes backup directories — only reads from them
#   - Appends a revert record to actions.log for every non-dry-run restore
#   - Exit 0 on success; non-zero on error or bad arguments
#
# Exit codes:
#   0  success (or idempotent no-op)
#   1  usage error (missing argument, bad option, etc.)
#   2  runtime error (backup dir missing, log write failure, etc.), or a
#      refusal (repo lock held, a target changed since the firing)
#
# Environment variables:
#   KANBAN_ROOT           — absolute path to kanban root (overrides default)
#   OVERWATCH_PROJECT      — project name, used when --project is not given
#                            (--project wins; there is no default)


set -euo pipefail
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Source required libraries for project name resolution
# ---------------------------------------------------------------------------
_OR_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]:-$0}")")" && pwd)"
# shellcheck source=lib/project_paths.sh
source "${_OR_SCRIPT_DIR}/lib/project_paths.sh"
# shellcheck source=lib/projects.sh
source "${_OR_SCRIPT_DIR}/lib/projects.sh"
# shellcheck source=lib/overwatch_protocol.sh
source "${_OR_SCRIPT_DIR}/lib/overwatch_protocol.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_OR_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/lock_provenance.sh
source "${_OR_SCRIPT_DIR}/lib/lock_provenance.sh"
unset _OR_SCRIPT_DIR

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCRIPT_NAME="$(basename "${BASH_SOURCE[0]:-$0}")"
readonly SCRIPT_NAME

# Results of the two record readers below, read by their callers.
_OR_RECORD=()    # _or_read_record: the six fields of one actions.log line
_OR_BACKUPS=()   # _or_split_backups: the backup paths one backup column lists

# ---------------------------------------------------------------------------
# _or_usage_text
# Print the usage summary to stdout.
# ---------------------------------------------------------------------------
_or_usage_text() {
    cat <<EOF
Usage: ${SCRIPT_NAME} [OPTIONS] <TIMESTAMP>
       ${SCRIPT_NAME} --list
       ${SCRIPT_NAME} --show <TIMESTAMP>

Restore files from an OVERWATCH backup directory created at <TIMESTAMP>.

Modes:
  <TIMESTAMP>          Restore all files backed up under backups/<TIMESTAMP>/
  --list               List all available backup timestamps
  --show <TIMESTAMP>   Show action-log entries for <TIMESTAMP> without restoring

Options:
  --project <name>     Project name (required unless \$OVERWATCH_PROJECT is set)
  --kanban-root <path> Kanban root directory
  --dry-run            Show what would be restored; make no changes
  --force              Restore even over a target changed since the firing
  -h, --help           Print this help and exit 0

A live revert takes the project's repo lock and refuses while it is held.
It refuses, restoring nothing, when a target was modified after the firing
wrote it, unless --force. The operator inbox is never copied back: only the
entries the firing added are removed, and later entries and answers stay.

Examples:
  ${SCRIPT_NAME} --list
  ${SCRIPT_NAME} --show 2026-05-10T12:00:00Z
  ${SCRIPT_NAME} 2026-05-10T12:00:00Z
  ${SCRIPT_NAME} --dry-run 2026-05-10T12:00:00Z
EOF
}

# ---------------------------------------------------------------------------
# _or_usage
# Print the usage summary to stderr and exit 1 — the response to a usage
# error (missing argument, unknown option, no mode).
# ---------------------------------------------------------------------------
_or_usage() {
    _or_usage_text >&2
    exit 1
}

# ---------------------------------------------------------------------------
# _or_err <message>
# Print an error message to stderr.
# ---------------------------------------------------------------------------
_or_err() {
    echo "${SCRIPT_NAME}: error: $*" >&2
}

# ---------------------------------------------------------------------------
# _or_info <message>
# Print an informational message to stdout.
# ---------------------------------------------------------------------------
_or_info() {
    echo "${SCRIPT_NAME}: $*"
}

# ---------------------------------------------------------------------------
# _or_resolve_env
# Resolve KANBAN_ROOT and OVERWATCH_PROJECT from the environment or defaults.
# Sets both variables in the calling scope.
# Returns 0 on success, 1 on failure.
# ---------------------------------------------------------------------------
_or_resolve_env() {
    # KANBAN_ROOT: prefer env var, then command-line override (set before call),
    
    if [[ -z "${KANBAN_ROOT:-}" ]]; then
        KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
    fi

    if [[ ! -d "${KANBAN_ROOT}" ]]; then
        _or_err "KANBAN_ROOT does not exist: ${KANBAN_ROOT}"
        return 1
    fi

    # OVERWATCH_PROJECT: --project, applied by the caller before this call,
    # overrides the env var.
    # No silent default — a restore tool must never guess which project to restore.
    if [[ -z "${OVERWATCH_PROJECT:-}" ]]; then
        _or_err "no project specified and none resolvable from --project or \$OVERWATCH_PROJECT"
        _or_err "  Pass --project <name> or set \$OVERWATCH_PROJECT"
        return 1
    fi

    return 0
}

# ---------------------------------------------------------------------------
# _or_state_dir
# Echo the absolute path to the project's overwatch state directory.
# ---------------------------------------------------------------------------
_or_state_dir() {
    echo "${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}/overwatch"
}

# ---------------------------------------------------------------------------
# _or_backup_base_dir
# Echo the absolute path to the backups/ directory.
# ---------------------------------------------------------------------------
_or_backup_base_dir() {
    echo "$(_or_state_dir)/backups"
}

# ---------------------------------------------------------------------------
# _or_actions_log
# Echo the absolute path to actions.log.
# ---------------------------------------------------------------------------
_or_actions_log() {
    echo "$(_or_state_dir)/actions.log"
}

# ---------------------------------------------------------------------------
# _or_read_record <line>
# Split one actions.log line into its six fields --
#   timestamp name target action backups reason
# -- and store them in _OR_RECORD (indices 0..5). The line is cut at exactly
# its first five tabs, so an empty field stays empty and the fields after it
# keep their places; `IFS=$'\t' read` cannot do this, because tab is an IFS
# whitespace character and a run of tabs is read as one separator. Every byte
# of a field is kept, spaces and commas included. Anything after the fifth
# tab is the reason. A line with fewer than five tabs leaves its missing
# trailing fields empty, and one trailing CR (a CRLF-converted log) is
# dropped. Always stores exactly six fields.
# ---------------------------------------------------------------------------
_or_read_record() {
    local rest="${1%$'\r'}" i
    _OR_RECORD=()
    for (( i = 0; i < 5; i++ )); do
        if [[ "${rest}" == *$'\t'* ]]; then
            _OR_RECORD+=("${rest%%$'\t'*}")
            rest="${rest#*$'\t'}"
        else
            _OR_RECORD+=("${rest}")
            rest=""
        fi
    done
    _OR_RECORD+=("${rest}")
}

# ---------------------------------------------------------------------------
# _or_split_backups <backup_column>
# Store in _OR_BACKUPS the backup paths a record's backup column lists. The
# column holds one path, or several joined by commas when the fix backed up
# more than one file -- and one path may itself hold a comma, because the
# kanban root it sits under does. So the column is cut at every comma into
# segments, and from each starting segment the LONGEST run of segments that,
# rejoined with their commas, names an existing file is one backup: the
# whole column is tried before any split, and a comma reads as a separator
# only where the text before it names a backup file. Whitespace after a
# separator comma is tolerated (a run that names no file as written is tried
# again with its leading whitespace removed).
#
# A path that names no file in any run (its backup was cleaned up) is taken
# up to the next segment that starts an absolute path, leading whitespace
# removed, and is still listed, so the caller can report it missing. A
# column naming no file at all -- "none", say -- is listed as one entry.
# Always stores at least one entry.
# ---------------------------------------------------------------------------
_or_split_backups() {
    local rest="$1"
    local -a segments=() runs=()
    while [[ "${rest}" == *,* ]]; do
        segments+=("${rest%%,*}")
        rest="${rest#*,}"
    done
    segments+=("${rest}")

    _OR_BACKUPS=()
    local count=${#segments[@]} start=0 j k taken piece candidate trimmed
    while (( start < count )); do
        # runs[k] is segments start..start+k rejoined with their commas.
        runs=("${segments[start]}")
        for (( j = start + 1; j < count; j++ )); do
            runs+=("${runs[-1]},${segments[j]}")
        done

        taken=-1
        for (( k = ${#runs[@]} - 1; k >= 0; k-- )); do
            candidate="${runs[k]}"
            trimmed="${candidate#"${candidate%%[![:space:]]*}"}"
            if [[ -f "${candidate}" ]]; then
                piece="${candidate}"
            elif [[ "${trimmed}" != "${candidate}" && -f "${trimmed}" ]]; then
                piece="${trimmed}"
            else
                continue
            fi
            taken=${k}
            break
        done

        if (( taken < 0 )); then
            # No run names a file: end the path where the next one starts.
            taken=0
            for (( j = start + 1; j < count; j++ )); do
                trimmed="${segments[j]#"${segments[j]%%[![:space:]]*}"}"
                [[ "${trimmed}" == /* ]] && break
                taken=$(( taken + 1 ))
            done
            piece="${runs[taken]}"
            piece="${piece#"${piece%%[![:space:]]*}"}"
        fi

        _OR_BACKUPS+=("${piece}")
        start=$(( start + taken + 1 ))
    done
}

# ---------------------------------------------------------------------------
# _or_list_timestamps
# List all timestamps that have subdirectories under backups/.
# Output: one timestamp per line, sorted lexicographically (ISO-8601 sorts chronologically).
# Returns 0 if any timestamps found, 1 if none.
# ---------------------------------------------------------------------------
_or_list_timestamps() {
    local backup_base
    backup_base="$(_or_backup_base_dir)"

    if [[ ! -d "${backup_base}" ]]; then
        _or_err "backups directory does not exist: ${backup_base}"
        return 2
    fi

    local count=0
    local ts
    while IFS= read -r ts; do
        [[ -z "${ts}" ]] && continue
        echo "${ts}"
        count=$(( count + 1 ))
    done < <(
        find "${backup_base}" -mindepth 1 -maxdepth 1 -type d 2>/dev/null \
            | sed 's|.*/||' \
            | sort
    )

    if (( count == 0 )); then
        echo "(no backups found)" >&2
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _or_show_timestamp <TIMESTAMP>
# Print all action-log entries that reference backups/<TIMESTAMP>/.
# Makes no changes. Returns 0 if entries found, 1 if none, 2 on error.
# ---------------------------------------------------------------------------
_or_show_timestamp() {
    local ts="$1"
    local backup_base log_file backup_dir
    backup_base="$(_or_backup_base_dir)"
    log_file="$(_or_actions_log)"
    backup_dir="${backup_base}/${ts}"

    # Validate backup directory
    if [[ ! -d "${backup_dir}" ]]; then
        _or_err "backup directory not found: ${backup_dir}"
        return 2
    fi

    if [[ ! -f "${log_file}" ]]; then
        _or_err "actions.log does not exist: ${log_file}"
        return 2
    fi

    local count=0
    local line

    echo "Action-log entries for timestamp: ${ts}"
    echo "Backup directory:                 ${backup_dir}"
    echo ""
    echo "TIMESTAMP                 NAME                          TARGET                         ACTION                  BACKUP_PATH"
    echo "$(printf '%0.s-' {1..120})"

    # Each record is read field for field (_or_read_record); the backup
    # column is shown whole, every path it lists included.
    local ts_field name target action backup_path
    while IFS= read -r line || [[ -n "${line}" ]]; do
        _or_read_record "${line}"
        ts_field="${_OR_RECORD[0]}" name="${_OR_RECORD[1]}" target="${_OR_RECORD[2]}"
        action="${_OR_RECORD[3]}" backup_path="${_OR_RECORD[4]}"
        # Filter: backup_path must contain /backups/<TIMESTAMP>/
        if [[ "${backup_path}" == *"/backups/${ts}/"* ]] || [[ "${backup_path}" == *"/backups/${ts}" ]]; then
            printf '%-26s  %-30s  %-31s  %-22s  %s\n' \
                "${ts_field}" \
                "${name}" \
                "${target}" \
                "${action}" \
                "${backup_path}"
            count=$(( count + 1 ))
        fi
    done < "${log_file}"

    echo ""
    echo "Total matching entries: ${count}"

    if (( count == 0 )); then
        echo ""
        echo "Note: backup directory exists but no action-log entries reference it."
        echo "      Files in the backup directory:"
        find "${backup_dir}" -type f 2>/dev/null | sort | while IFS= read -r f; do
            echo "  ${f}"
        done
    fi

    return 0
}

# ---------------------------------------------------------------------------
# _or_find_original_path <backup_path> <target> <backup_dir>
# Determine where to restore a backup file.
#
# Strategy (in order):
#   1. If <target> is an absolute file path whose parent directory exists,
#      use it directly. This covers check-empty-files and similar scripts
#      where target IS the original file path.
#   2. If <target> looks like a task ID (alphanumeric-dashes pattern) and
#      the backup basename is "status.md", construct the task status path.
#   3. If <target> looks like a task ID and the backup basename is a queue
#      file, search the queues directory for that filename.
#   4. If none of the above, use backup basename to search the kanban tree
#      relative to <target> as a directory hint.
#
# Echoes the original file path on success.
# Returns 0 on success, 1 if the original path cannot be determined.
# ---------------------------------------------------------------------------
_or_find_original_path() {
    local backup_path="$1"
    local target="$2"
    local backup_dir="$3"
    local basename
    basename="$(basename "${backup_path}")"

    local project_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"

    # Strategy 0: the backup path records its own source (the path-keyed
    # layout overwatch_backup_file writes): .../backups/<ts>/project-root/<rel>
    # or .../backups/<ts>/absolute/<abs>. The first such segment after
    # /backups/ wins.
    local rest="${backup_path#*/backups/}" best="" best_len=-1 marker before
    for marker in project-root absolute; do
        before="${rest%%/${marker}/*}"
        [[ "${before}" == "${rest}" ]] && continue
        if (( best_len < 0 || ${#before} < best_len )); then
            best_len=${#before}
            best="${marker}:${rest#"${before}/${marker}/"}"
        fi
    done
    if [[ -n "${best}" ]]; then
        case "${best}" in
            project-root:*) echo "${project_root}/${best#project-root:}" ;;
            absolute:*)     echo "/${best#absolute:}" ;;
        esac
        return 0
    fi

    # Strategy 1: target is an absolute path.
    # The file might not exist yet (it was moved/deleted), but the parent dir should.
    if [[ "${target}" == /* ]]; then
        local parent_dir
        parent_dir="$(dirname "${target}")"
        if [[ -d "${parent_dir}" ]]; then
            echo "${target}"
            return 0
        fi
        # Parent dir doesn't exist either — still try if target looks plausible
        # (the OVERWATCH action may have moved or deleted it, leaving no directory).
        # Accept it as-is since we can only go by what the log records.
        echo "${target}"
        return 0
    fi

    # Strategy 2: target is a task ID and the backup file is status.md.
    # Original path: <tasks_root>/<task_id>/status.md
    local tasks_root="${project_root}/tasks"
    if [[ "${basename}" == "status.md" ]]; then
        local candidate="${tasks_root}/${target}/status.md"
        local candidate_dir
        candidate_dir="$(dirname "${candidate}")"
        if [[ -d "${candidate_dir}" ]]; then
            echo "${candidate}"
            return 0
        fi
    fi

    # Strategy 3: target is a task ID and the backup file is a queue file (*.md
    # that doesn't match status.md). Search queues/ for a file with this basename.
    local queues_dir="${tasks_root}/queues"
    if [[ -d "${queues_dir}" && "${basename}" != "status.md" && "${basename}" == *.md ]]; then
        local queue_file
        queue_file="$(find "${queues_dir}" -maxdepth 3 -name "${basename}" -type f 2>/dev/null | head -n1)"
        if [[ -n "${queue_file}" ]]; then
            echo "${queue_file}"
            return 0
        fi
    fi

    # Strategy 4: search the entire project tree for a file with this basename
    # that lives under the target-named directory (if target is a subpath hint).
    local found
    found="$(find "${project_root}" -maxdepth 5 -name "${basename}" -type f 2>/dev/null | head -n1)"
    if [[ -n "${found}" ]]; then
        echo "${found}"
        return 0
    fi

    # Cannot determine original path.
    return 1
}

# ---------------------------------------------------------------------------
# _or_append_log <name> <target> <action> <backup_path> <reason>
# Append one record to actions.log, built by overwatch_action_record
# (lib/overwatch_protocol.sh) exactly as overwatch_log_action builds its own:
# one LF-terminated line of six tab-separated fields, whatever any argument
# holds -- name, action and reason are flattened to one line
# (overwatch_flatten_field); target and backup_path are kept byte for byte
# unless they hold a tab, CR or LF, and are flattened whole when they do.
#
# Format: timestamp<TAB>name<TAB>target<TAB>action<TAB>backup_path<TAB>reason
# ---------------------------------------------------------------------------
_or_append_log() {
    local name="$1"
    local target="$2"
    local action="$3"
    local backup_path="$4"
    local reason="$5"
    local log_file
    log_file="$(_or_actions_log)"

    local state_dir
    state_dir="$(_or_state_dir)"
    if [[ ! -d "${state_dir}" ]]; then
        _or_err "overwatch state dir does not exist: ${state_dir}"
        return 2
    fi

    local timestamp
    timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

    overwatch_action_record "${timestamp}" "${name}" "${target}" "${action}" "${backup_path}" "${reason}" \
        >> "${log_file}" || {
        _or_err "write failed to ${log_file}"
        return 2
    }

    return 0
}

# ---------------------------------------------------------------------------
# _or_check_idempotent <TIMESTAMP>
# Check whether a revert for exactly this argument was already completed.
# Returns 0 (true) if a "revert-completed" row's target field equals
# TIMESTAMP; a row for TIMESTAMP/<task> does not count for TIMESTAMP, so
# the rest of a firing is still reverted after one of its tasks was.
# Returns 1 (false) if not yet reverted.
# ---------------------------------------------------------------------------
_or_check_idempotent() {
    local ts="$1"
    local log_file
    log_file="$(_or_actions_log)"

    [[ -f "${log_file}" ]] || return 1

    # Look for an overwatch-revert row with action "revert-completed" whose
    # target is this exact argument. Each record is read field for field
    # (_or_read_record), so an empty field elsewhere in the log never shifts
    # the name, target or action read here.
    local line
    while IFS= read -r line || [[ -n "${line}" ]]; do
        _or_read_record "${line}"
        if [[ "${_OR_RECORD[1]}" == "overwatch-revert" ]] \
           && [[ "${_OR_RECORD[3]}" == "revert-completed" ]] \
           && [[ "${_OR_RECORD[2]}" == "${ts}" ]]; then
            return 0
        fi
    done < "${log_file}"

    return 1
}

# ---------------------------------------------------------------------------
# What changed since the firing
#
# A firing's fix writes a file within moments of the action-log row that
# lists its backup (just before or just after it), so a target modified more
# than _OR_WRITE_SLACK_SECONDS after that row was written to by someone else
# since. The operator inbox is shared: it is never copied back, and only the
# entries the firing added are removed (pgai_agent_kanban.overwatch.inbox
# undo-firing).
# ---------------------------------------------------------------------------
_OR_WRITE_SLACK_SECONDS=2

# Set by _or_do_revert for _or_undo_inbox: whether the firing touched the
# inbox at all, its (first) inbox backup -- none when the inbox did not
# exist before the firing -- the entry IDs its rows say it wrote, and the
# newest inbox row's epoch.
_OR_INBOX_UNDO=0
_OR_INBOX_BACKUP=""
_OR_INBOX_IDS=()
_OR_INBOX_WRITTEN_BY=""

# _or_epoch <iso-time>
# Echo the epoch seconds of an action-log timestamp, or nothing when it
# cannot be read.
_or_epoch() {
    [[ -n "$1" ]] || return 0
    date -u -d "$1" +%s 2>/dev/null || true
}

# _or_changed_since <file> <row-epoch>
# Return 0 when <file> exists and was modified more than
# _OR_WRITE_SLACK_SECONDS after <row-epoch>; 1 otherwise (no file, or no
# readable row time, which cannot show a change).
_or_changed_since() {
    local file="$1" row_epoch="$2" mtime
    [[ -f "${file}" && "${row_epoch}" =~ ^[0-9]+$ ]] || return 1
    mtime="$(stat -c %Y "${file}" 2>/dev/null)" || return 1
    (( mtime > row_epoch + _OR_WRITE_SLACK_SECONDS ))
}

# _or_inbox_ids_written <row-reason>
# Echo, one per line, the inbox entries an action-log row says it wrote
# ("inbox entry INBOX-0007 written"); an entry it found "still open" was
# not the firing's.
_or_inbox_ids_written() {
    grep -oiE 'inbox entry +INBOX-[0-9]+ +written' <<< "$1" | grep -oiE 'INBOX-[0-9]+' || true
}

# _or_undo_inbox <dry_run> <force>
# Run the inbox module's undo-firing for this firing and echo its report:
# one "removed|would-remove|changed <ID>" line per entry it considered.
# Returns non-zero when the module refused or failed (its message on stderr).
_or_undo_inbox() {
    local -a args=(undo-firing --kanban-root "${KANBAN_ROOT}" --project "${OVERWATCH_PROJECT}")
    [[ -n "${_OR_INBOX_BACKUP}" ]] && args+=(--before "${_OR_INBOX_BACKUP}")
    local id
    for id in "${_OR_INBOX_IDS[@]}"; do
        args+=(--id "${id}")
    done
    if (( ${#_OR_INBOX_IDS[@]} == 0 )) && [[ -n "${_OR_INBOX_WRITTEN_BY}" ]]; then
        args+=(--written-by "$(date -u -d "@$(( _OR_INBOX_WRITTEN_BY + _OR_WRITE_SLACK_SECONDS ))" +%Y-%m-%dT%H:%M:%SZ)")
    fi
    (( $1 == 1 )) && args+=(--dry-run)
    (( $2 == 1 )) && args+=(--force)
    pp_run_ops pgai_agent_kanban.overwatch.inbox "${args[@]}"
}

# _or_refuse_changed_since <ts> <dry_run> <target>...
# Refuse the revert of <ts> dual-channel, naming every target changed since
# the firing; nothing has been restored. A dry run narrates the refusal it
# would make and returns 0; a live run logs a revert-refused row and
# returns 2.
_or_refuse_changed_since() {
    local ts="$1" dry_run="$2"
    shift 2
    local list
    list="$(printf '%s; ' "$@")"
    list="${list%; }"
    if (( dry_run == 1 )); then
        _or_info "[dry-run] Would refuse: changed since the firing: ${list} (re-run with --force to restore anyway)"
        return 0
    fi
    # BLOCK-WORTHY: restoring a whole-file backup over a file written since
    # the firing destroys that later work; the revert stops with nothing
    # restored until the operator checks the file and forces it.
    # CENSUS-ANCHOR: overwatch-revert-changed-since-01
    pgai_emit_error_contract "overwatch_revert.changed_since_firing" \
        "the revert of ${ts} would overwrite work written after the firing: ${list}. Nothing was restored." \
        "$(printf '%q' "${KANBAN_ROOT}/scripts/overwatch-revert.sh") --project $(printf '%q' "${OVERWATCH_PROJECT}") --force $(printf '%q' "${ts}")" \
        "${OVERWATCH_PROJECT}"
    _or_append_log "overwatch-revert" "${ts}" "revert-refused" "none" \
        "Revert for ${ts} refused: changed since the firing: ${list}" || true
    return 2
}

# _or_take_repo_lock <ts>
# Take the project's repo lock -- the one every wake chain and OVERWATCH
# fix holds while it writes the project -- for the revert of <ts>,
# recording holder/pid/op/task; the fd lands in _OR_LOCK_FD and the path in
# _OR_LOCK_FILE. Refuses dual-channel and returns 2 when it is held or
# cannot be taken.
_OR_LOCK_FD=""
_OR_LOCK_FILE=""
_or_take_repo_lock() {
    local ts="$1"
    _OR_LOCK_FILE="$(pp_repo_lock_path "${OVERWATCH_PROJECT}")" || return 2
    local rc=0
    pgai_lock_acquire "${_OR_LOCK_FILE}" "overwatch-revert" "$$" "overwatch-revert:${ts}" "none" _OR_LOCK_FD || rc=$?
    if (( rc != 0 )); then
        # BLOCK-WORTHY: a wake chain or an OVERWATCH fix holds the project's
        # repo lock and may be writing the very files the revert restores;
        # copying over them now would race it. Nothing is restored.
        # CENSUS-ANCHOR: overwatch-revert-lock-busy-01
        pgai_emit_error_contract "overwatch_revert.repo_lock_busy" \
            "the repo lock of project ${OVERWATCH_PROJECT} (${_OR_LOCK_FILE}) is held or could not be taken; the revert of ${ts} restored nothing. Re-run it once the holder is done." \
            "cat $(printf '%q' "${_OR_LOCK_FILE}")" \
            "${OVERWATCH_PROJECT}"
        _OR_LOCK_FD=""
        return 2
    fi
    return 0
}

# _or_release_repo_lock
# Release the lock _or_take_repo_lock took, if any.
_or_release_repo_lock() {
    if [[ -n "${_OR_LOCK_FD}" ]]; then
        pgai_lock_release "${_OR_LOCK_FILE}" "${_OR_LOCK_FD}" || true
        _OR_LOCK_FD=""
    fi
}

# ---------------------------------------------------------------------------
# _or_do_revert <TIMESTAMP> <dry_run> [force]
# Core revert logic: scan actions.log for entries referencing backups/<TIMESTAMP>/,
# restore each backed-up file to its original location.
#
# Args:
#   $1  ts      — TIMESTAMP string (e.g. "2026-05-10T12:00:00Z")
#   $2  dry_run — "1" for dry-run, "0" for live
#   $3  force   — "1" to restore over targets changed since the firing
#
# A target whose modification time is later than the newest row that backed
# it up (plus _OR_WRITE_SLACK_SECONDS) changed after the firing wrote it;
# so did an inbox entry the firing added that has been answered or closed
# since. Either refuses the whole revert, nothing restored, unless forced.
#
# Returns 0 on success, 2 on error or refusal.
# ---------------------------------------------------------------------------
_or_do_revert() {
    local ts="$1"
    local dry_run="$2"
    local force="${3:-0}"
    local backup_base log_file backup_dir

    backup_base="$(_or_backup_base_dir)"
    log_file="$(_or_actions_log)"
    backup_dir="${backup_base}/${ts}"

    # Guard: backup directory must exist
    if [[ ! -d "${backup_dir}" ]]; then
        _or_err "backup directory not found: ${backup_dir}"
        _or_err "Use --list to see available timestamps."
        return 2
    fi

    # Guard: actions.log must exist
    if [[ ! -f "${log_file}" ]]; then
        _or_err "actions.log not found: ${log_file}"
        return 2
    fi

    # Idempotency check
    if (( dry_run == 0 )) && _or_check_idempotent "${ts}"; then
        _or_info "Revert for timestamp ${ts} was already completed (idempotent no-op)."
        # Log the second-run no-op
        _or_append_log \
            "overwatch-revert" \
            "${ts}" \
            "revert-noop" \
            "none" \
            "Second revert attempt for ${ts}; already completed; no changes made" \
        || true
        return 0
    fi

    # Collect all action-log entries that reference this timestamp's backup dir.
    # Each entry: backup_path -> target
    local restore_count=0
    local error_count=0
    local skipped_count=0
    # Backups the log lists under this timestamp, whether or not the file is
    # still there: zero means no row references the timestamp at all.
    local referenced_count=0

    # Build a list of (backup_path, target, row time, row reason) records
    # from the log, four array slots per record, in log order.
    local restore_pairs=()
    local line name target backup_list backup_path row_time row_reason

    # Each record is read field for field (_or_read_record): an empty name,
    # target or action stays empty and the backup column stays field 5.
    while IFS= read -r line || [[ -n "${line}" ]]; do
        _or_read_record "${line}"
        name="${_OR_RECORD[1]}" target="${_OR_RECORD[2]}" backup_list="${_OR_RECORD[4]}"
        row_time="${_OR_RECORD[0]}" row_reason="${_OR_RECORD[5]}"

        # Skip entries that are themselves revert actions (don't recurse)
        if [[ "${name}" == "overwatch-revert" ]]; then
            continue
        fi

        # A row naming no backup under this timestamp has nothing to split.
        if [[ "${backup_list}" != *"/backups/${ts}"* ]]; then
            continue
        fi

        # A row's backup column holds one backup path, or several separated
        # by commas when the fix backed up more than one file; a comma
        # inside one path is kept (_or_split_backups).
        _or_split_backups "${backup_list}"
        for backup_path in "${_OR_BACKUPS[@]}"; do
            # Skip entries that don't reference this timestamp's backup dir
            if [[ "${backup_path}" != *"/backups/${ts}/"* ]] && \
               [[ "${backup_path}" != *"/backups/${ts}" ]]; then
                continue
            fi
            referenced_count=$(( referenced_count + 1 ))

            # Skip entries where backup_path doesn't exist (file may have been cleaned up)
            if [[ ! -f "${backup_path}" ]]; then
                _or_info "Backup file not found (skipping): ${backup_path}"
                skipped_count=$(( skipped_count + 1 ))
                continue
            fi

            restore_pairs+=("${backup_path}" "${target}" "${row_time}" "${row_reason}")
        done
    done < "${log_file}"

    # No row references this timestamp: report what the backup directory
    # holds, since its files cannot be restored without a recorded source.
    # Rows that reference it but whose every backup is missing skip this and
    # reach the summary below, which counts them as skipped and records the
    # revert as nothing to restore.
    if (( referenced_count == 0 )); then
        _or_info "No action-log entries reference timestamp ${ts}."
        _or_info "Checking backup directory for files to restore..."

        # Cannot determine original paths without log entries — inform and exit
        local backup_files_count=0
        while IFS= read -r f; do
            [[ -z "${f}" ]] && continue
            backup_files_count=$(( backup_files_count + 1 ))
        done < <(find "${backup_dir}" -type f 2>/dev/null)

        if (( backup_files_count == 0 )); then
            _or_info "Backup directory is empty: ${backup_dir}"
            return 0
        fi

        _or_err "Cannot restore ${backup_files_count} file(s) without action-log entries."
        _or_err "The action-log has no entries referencing backup_path under ${backup_dir}."
        _or_err "Manual restore may be required."
        return 2
    fi

    # Resolve where each backup goes. The project's operator inbox is never
    # copied back (later entries and answers would go with it): its backup
    # only tells _or_undo_inbox which entries the firing added. For every
    # other file, remember the newest row that backed it up -- the end of
    # what the firing wrote to it.
    local project_root="${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}"
    local inbox_file="${project_root}/operator-inbox.md"
    local -a orig_paths=()
    local -A newest_row=()
    _OR_INBOX_BACKUP="" _OR_INBOX_IDS=() _OR_INBOX_WRITTEN_BY="" _OR_INBOX_UNDO=0
    local j bp tgt orig_path epoch id
    for (( j = 0; j < ${#restore_pairs[@]}; j += 4 )); do
        bp="${restore_pairs[j]}" tgt="${restore_pairs[j + 1]}"
        if ! orig_path="$(_or_find_original_path "${bp}" "${tgt}" "${backup_dir}")"; then
            orig_path=""
        fi
        orig_paths+=("${orig_path}")
        epoch="$(_or_epoch "${restore_pairs[j + 2]}")"
        # A row that wrote an inbox entry names it, whether or not the inbox
        # existed (and so was backed up) before the firing.
        while IFS= read -r id; do
            [[ -n "${id}" ]] && _OR_INBOX_IDS+=("${id}") && _OR_INBOX_UNDO=1
        done < <(_or_inbox_ids_written "${restore_pairs[j + 3]}")
        [[ -n "${orig_path}" ]] || continue
        if [[ "${orig_path}" == "${inbox_file}" ]]; then
            _OR_INBOX_BACKUP="${_OR_INBOX_BACKUP:-${bp}}"
            _OR_INBOX_UNDO=1
            [[ -n "${epoch}" ]] && _OR_INBOX_WRITTEN_BY="${epoch}"
        else
            newest_row["${orig_path}"]="${epoch}"
        fi
    done

    # Refuse, unless forced, when a target changed after the firing wrote it.
    local -a changed=()
    for orig_path in "${!newest_row[@]}"; do
        if _or_changed_since "${orig_path}" "${newest_row[${orig_path}]}"; then
            changed+=("${orig_path}")
        fi
    done
    local inbox_report="" inbox_line
    if (( _OR_INBOX_UNDO == 1 )); then
        inbox_report="$(_or_undo_inbox 1 0)" || {
            _or_err "cannot read the operator inbox ${inbox_file}; nothing was restored"
            return 2
        }
        while IFS= read -r inbox_line; do
            [[ "${inbox_line}" == "changed "* ]] \
                && changed+=("${inbox_file} (entry ${inbox_line#changed } was answered or closed since the firing)")
        done <<< "${inbox_report}"
    fi
    if (( ${#changed[@]} > 0 && force == 0 )); then
        _or_refuse_changed_since "${ts}" "${dry_run}" "${changed[@]}"
        return $?
    fi
    if (( ${#changed[@]} > 0 )); then
        _or_info "--force: restoring over ${#changed[@]} target(s) changed since the firing: ${changed[*]}"
    fi

    # Process each record, newest row first: undoing the firing's actions in
    # reverse order leaves a file that two actions touched at the content its
    # earliest backup holds.
    local i=$(( ${#restore_pairs[@]} - 4 ))
    while (( i >= 0 )); do
        bp="${restore_pairs[$i]}"
        tgt="${restore_pairs[$((i + 1))]}"
        orig_path="${orig_paths[$(( i / 4 ))]}"
        i=$(( i - 4 ))

        # Determine the original file path
        if [[ -z "${orig_path}" ]]; then
            _or_info "Cannot determine original path for backup: ${bp} (target: ${tgt}) — skipping"
            skipped_count=$(( skipped_count + 1 ))
            continue
        fi
        # The inbox is undone entry by entry below, never copied back.
        [[ "${orig_path}" == "${inbox_file}" ]] && continue

        if (( dry_run == 1 )); then
            _or_info "[dry-run] Would restore: ${bp} -> ${orig_path}"
            restore_count=$(( restore_count + 1 ))
            continue
        fi

        # Ensure the destination directory exists
        local orig_dir
        orig_dir="$(dirname "${orig_path}")"
        if [[ ! -d "${orig_dir}" ]]; then
            _or_info "Destination directory does not exist: ${orig_dir} — skipping ${bp}"
            skipped_count=$(( skipped_count + 1 ))
            continue
        fi

        # Perform the restore: copy backup -> original location, keeping the
        # backup's times. A restored file then carries its pre-firing time,
        # so after an interrupted revert, running the same command again
        # does not read the files the first run restored as changed since
        # the firing (_or_changed_since).
        if ! cp -p "${bp}" "${orig_path}"; then
            _or_err "Copy failed: ${bp} -> ${orig_path}"
            error_count=$(( error_count + 1 ))
            continue
        fi

        _or_info "Restored: ${bp} -> ${orig_path}"
        restore_count=$(( restore_count + 1 ))
    done

    # The inbox: remove only the entries the firing added.
    local inbox_removed=0
    if (( _OR_INBOX_UNDO == 1 )); then
        if ! inbox_report="$(_or_undo_inbox "${dry_run}" "${force}")"; then
            _or_err "Inbox undo failed for ${inbox_file}"
            error_count=$(( error_count + 1 ))
            inbox_report=""
        fi
        while IFS= read -r inbox_line; do
            case "${inbox_line}" in
                "removed "*)
                    _or_info "Inbox entry removed: ${inbox_line#removed } (entries and answers written since are kept)"
                    inbox_removed=$(( inbox_removed + 1 ))
                    ;;
                "would-remove "*)
                    _or_info "[dry-run] Would remove inbox entry: ${inbox_line#would-remove }"
                    inbox_removed=$(( inbox_removed + 1 ))
                    ;;
            esac
        done <<< "${inbox_report}"
        restore_count=$(( restore_count + inbox_removed ))
    fi

    # Summary
    echo ""
    echo "Revert summary for timestamp: ${ts}"
    echo "  Files restored: $(( restore_count - inbox_removed ))"
    (( _OR_INBOX_UNDO == 1 )) && echo "  Inbox entries removed: ${inbox_removed}"
    echo "  Skipped:        ${skipped_count}"
    echo "  Errors:         ${error_count}"

    if (( dry_run == 1 )); then
        _or_info "[dry-run] No changes made."
        return 0
    fi

    if (( error_count > 0 )); then
        _or_err "Revert completed with ${error_count} error(s)."
        # Log a partial revert
        _or_append_log \
            "overwatch-revert" \
            "${ts}" \
            "revert-partial" \
            "none" \
            "Partial revert for ${ts}: ${restore_count} restored, ${skipped_count} skipped, ${error_count} errors" \
        || true
        return 2
    fi

    if (( restore_count == 0 )); then
        _or_info "Nothing to restore for timestamp: ${ts}"
        _or_append_log \
            "overwatch-revert" \
            "${ts}" \
            "revert-completed" \
            "none" \
            "Revert for ${ts}: no restorable files found (${skipped_count} skipped)" \
        || true
        return 0
    fi

    # Log the completed revert
    _or_append_log \
        "overwatch-revert" \
        "${ts}" \
        "revert-completed" \
        "none" \
        "Revert for ${ts}: $(( restore_count - inbox_removed )) file(s) restored, ${inbox_removed} inbox entr(ies) removed, ${skipped_count} skipped" \
    || {
        _or_err "Revert succeeded but failed to write to actions.log"
        return 2
    }

    _or_info "Revert completed successfully."
    return 0
}

# ---------------------------------------------------------------------------
# main
# Parse arguments and dispatch to the appropriate mode.
# ---------------------------------------------------------------------------
main() {
    local mode=""           # "revert" | "list" | "show"
    local timestamp=""
    local dry_run=0
    local force=0
    local project_override=""
    local kanban_root_override=""

    # Parse arguments
    if (( $# == 0 )); then
        _or_usage
    fi

    local args=("$@")
    local i=0
    while (( i < ${#args[@]} )); do
        local arg="${args[$i]}"
        case "${arg}" in
            --list)
                mode="list"
                ;;
            --show)
                mode="show"
                i=$(( i + 1 ))
                if (( i >= ${#args[@]} )); then
                    _or_err "--show requires a TIMESTAMP argument"
                    _or_usage
                fi
                timestamp="${args[$i]}"
                ;;
            --dry-run)
                dry_run=1
                ;;
            --force)
                force=1
                ;;
            --project)
                i=$(( i + 1 ))
                project_override="${args[$i]:-}"
                if [[ -z "$project_override" || "$project_override" == --* ]]; then
                    source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/error_contract.sh"
                    # BLOCK-WORTHY (docs/blocking-site-census.md): an empty --project would revert another project
                    PGAI_PROJECT_NAME="" pgai_emit_error_contract "overwatch_revert.project_needs_value" \
                        "overwatch-revert.sh: --project needs a value (see overwatch-revert.sh --help)" \
                        "$(printf '%q' "$(readlink -f "${BASH_SOURCE[0]}")") --help"
                    # CENSUS-ANCHOR: overwatch-revert-project-needs-value-01
                    exit 1
                fi
                ;;
            --kanban-root)
                i=$(( i + 1 ))
                if (( i >= ${#args[@]} )); then
                    _or_err "--kanban-root requires an argument"
                    _or_usage
                fi
                kanban_root_override="${args[$i]}"
                ;;
            --help|-h)
                _or_usage_text
                exit 0
                ;;
            -*)
                _or_err "Unknown option: ${arg}"
                _or_usage
                ;;
            *)
                # Positional argument: TIMESTAMP for revert mode
                if [[ -z "${mode}" ]]; then
                    mode="revert"
                    timestamp="${arg}"
                else
                    _or_err "Unexpected argument: ${arg}"
                    _or_usage
                fi
                ;;
        esac
        i=$(( i + 1 ))
    done

    # Validate mode
    if [[ -z "${mode}" ]]; then
        _or_err "No mode specified. Provide a TIMESTAMP, --list, or --show <TIMESTAMP>."
        _or_usage
    fi

    # Apply overrides before resolving env
    if [[ -n "${kanban_root_override}" ]]; then
        KANBAN_ROOT="${kanban_root_override}"
        export KANBAN_ROOT
    fi
    if [[ -n "${project_override}" ]]; then
        OVERWATCH_PROJECT="${project_override}"
        export OVERWATCH_PROJECT
    fi

    # Resolve environment (sets KANBAN_ROOT and OVERWATCH_PROJECT if not already set)
    _or_resolve_env || exit 2

    # Dispatch to the requested mode
    case "${mode}" in
        list)
            _or_list_timestamps
            ;;
        show)
            if [[ -z "${timestamp}" ]]; then
                _or_err "--show requires a TIMESTAMP argument"
                _or_usage
            fi
            _or_show_timestamp "${timestamp}"
            ;;
        revert)
            if [[ -z "${timestamp}" ]]; then
                _or_err "Revert mode requires a TIMESTAMP argument"
                _or_usage
            fi
            if (( dry_run == 1 )); then
                _or_do_revert "${timestamp}" 1 "${force}"
            else
                _or_take_repo_lock "${timestamp}" || exit 2
                local revert_rc=0
                _or_do_revert "${timestamp}" 0 "${force}" || revert_rc=$?
                _or_release_repo_lock
                return "${revert_rc}"
            fi
            ;;
        *)
            _or_err "Internal error: unknown mode: ${mode}"
            exit 2
            ;;
    esac
}

# Run only when executed; sourcing the script defines its functions and runs
# nothing, so a test can call one (the action-log writer, say) on its own.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
