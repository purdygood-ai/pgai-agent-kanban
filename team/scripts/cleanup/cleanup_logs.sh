#!/usr/bin/env bash
# cleanup_logs.sh
# Prune small, low-value log files from the wake-script log directory, bound
# the cron logs and the batch-log count, then run the temp purge.
#
# Purpose: Remove log files that are both small (<1024 bytes) and stale
#          (last modified at least two whole days ago: find -mtime +1).
#          These are typically empty or near-empty wake logs that carry no
#          diagnostic value. Then bound the logs
#          (pgai_agent_kanban.cleanup.log_rotate): each
#          $KANBAN_ROOT/logs/cron-*.log larger than [cleanup]
#          cron_log_max_bytes is renamed to .1, older copies shifting and at
#          most cron_log_keep kept -- renamed only, never copied, truncated
#          or compressed, so the next cron firing (>>) opens a new file and
#          tail -F follows it by name; logs/pseudocron.log, which the
#          running scheduler keeps open, is bounded the same way but copied
#          to .1 and emptied in place -- and only the batch_log_keep newest
#          *.log files in logs/agents are kept, on top of the age and size
#          prunes. Then run the same temp sweep as cleanup.sh's
#          Step 6, by running `cleanup.sh --temp-only` from beside this
#          script (every registered project, one sweep; see cleanup.sh and
#          lib/temp_purge.sh), so a sweep the weekly run skipped because a
#          lock was held is retried the next day. Seven skipped install-wide
#          sweeps in a row, counted across cleanup.sh and cleanup_logs.sh
#          runs, write one operator inbox entry to the project whose lock
#          was held last (pgai_agent_kanban.cleanup.skip_streak); nothing
#          waits on it.
#
# Result line: a completed run ends with one
#   "[<time>] cleanup_logs: result: <text>" line (lib/cleanup_result.sh) --
#   "nothing to do", "cleaned <N>" (files pruned, cron logs rotated, batch
#   logs deleted and temp items purged together), "would clean <N>" under
#   --dry-run, or "temp purge failed" / "log bounds failed" -- which the
#   schedule window's cleanup row (scripts/dashboard/status-band.sh) shows.
#
# Cadence: Safe to run from cron at any interval (hourly, daily). Idempotent.
#
# Usage:
#   cleanup_logs.sh [--dry-run] [--help]
#
# Options:
#   --dry-run   List each file that would be deleted or renamed and each
#               temp entry the purge would remove; change nothing (passed to
#               log_rotate and the purge as --dry-run)
#   --help, -h  Print usage and exit 0 without touching anything
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH, else KANBAN_ROOT — the kanban root. With
#               neither set, lib/env_bootstrap.sh finds the root this script
#               is installed in and sources its shell-env; with no root
#               resolvable the run stops with that file's error, deleting
#               nothing.
#   DRY_RUN=1   — same as --dry-run (kept for existing cron lines)
#   kanban.cfg [cleanup], an environment variable winning over the cfg
#   (config_cleanup_tunables in lib/config_loader.sh):
#     cron_log_max_bytes  PGAI_CLEANUP_CRON_LOG_MAX_BYTES  default 52428800
#                         (rotate a cron log larger than this; 0 = off)
#     cron_log_keep       PGAI_CLEANUP_CRON_LOG_KEEP       default 4
#                         (rotated copies kept per cron log)
#     batch_log_keep      PGAI_CLEANUP_BATCH_LOG_KEEP      default 20000
#                         (newest logs/agents/*.log kept; 0 = no cap)
#   The temp purge reads cleanup.sh's own configuration ([cleanup]
#   scratch_max_days, PGAI_AGENT_KANBAN_TEMP_DIR, projects.cfg).
#
# Exit codes:
#   0 = success (including zero files pruned and a skipped sweep), or --help
#   1 = error (missing KANBAN_ROOT, log dir not found, python3 older
#       than 3.12, etc.), or a cron-log rename or batch-log deletion failed,
#       or the temp purge run failed (its exit status is logged; the steps
#       before and after a failed step still ran)
#   2 = unknown argument (nothing is deleted)

# ---------------------------------------------------------------------------
# Bootstrap: resolve paths via project_paths.sh
# ---------------------------------------------------------------------------
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_CLEANUP_LOGS_LIB_DIR="${_SCRIPT_DIR}/../lib"
# shellcheck source=lib/project_paths.sh
source "${_CLEANUP_LOGS_LIB_DIR}/project_paths.sh"
# shellcheck source=lib/operator_args.sh
source "${_CLEANUP_LOGS_LIB_DIR}/operator_args.sh"
# shellcheck source=lib/error_contract.sh
source "${_CLEANUP_LOGS_LIB_DIR}/error_contract.sh"
# shellcheck source=lib/python_version_guard.sh
source "${_CLEANUP_LOGS_LIB_DIR}/python_version_guard.sh"
# shellcheck source=lib/config_loader.sh
source "${_CLEANUP_LOGS_LIB_DIR}/config_loader.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_CLEANUP_LOGS_LIB_DIR}/pp_run_ops.sh"
# shellcheck source=lib/cleanup_result.sh
source "${_CLEANUP_LOGS_LIB_DIR}/cleanup_result.sh"
unset _CLEANUP_LOGS_LIB_DIR

set -euo pipefail

# ---------------------------------------------------------------------------
# Arguments: parsed before anything is resolved or deleted, so --help and a
# refused argument never reach the prune loop.
# ---------------------------------------------------------------------------
OPERATOR_VALID_FLAGS=(dry-run help)
declare -A OPERATOR_FLAG_HELP=(
    [dry-run]="  --dry-run          List each file and temp entry that would be deleted or renamed; change nothing"
)

operator_args_parse "$@"

if argparse_has help; then
    operator_args_render_help_for_flags "cleanup_logs.sh" \
        "Prune small (<1024 bytes), stale (2+ whole days old) *.log files from \$KANBAN_ROOT/logs/agents, bound the cron logs and the batch-log count, then run the temp purge (cleanup.sh --temp-only)." \
        OPERATOR_VALID_FLAGS \
        "" \
        "With no arguments the prune runs, then the log bounds: each" \
        "\$KANBAN_ROOT/logs/cron-*.log over [cleanup] cron_log_max_bytes (default" \
        "52428800; PGAI_CLEANUP_CRON_LOG_MAX_BYTES) is renamed to .1, older copies" \
        "shifting, at most cron_log_keep (default 4; PGAI_CLEANUP_CRON_LOG_KEEP)" \
        "kept; it is only renamed, so the next cron firing opens a new file and" \
        "tail -F follows it. \$KANBAN_ROOT/logs/pseudocron.log is bounded the same" \
        "way but copied to .1 and emptied in place, as the running scheduler keeps" \
        "it open. Only the batch_log_keep newest logs/agents/*.log" \
        "(default 20000; PGAI_CLEANUP_BATCH_LOG_KEEP) are kept. No root, no" \
        "logrotate, no compression. Then the same temp sweep as cleanup.sh's" \
        "Step 6, so a sweep skipped because a lock was held is retried the next day." \
        "Seven skipped install-wide sweeps in a row (cleanup.sh and cleanup_logs.sh" \
        "runs alike) write one operator inbox entry to the project whose lock was" \
        "held last; a completed sweep starts the count again. DRY_RUN=1 in the" \
        "environment is the same as --dry-run." \
        "" \
        "Exit codes:" \
        "  0  Success (including zero files pruned and a skipped sweep), or --help" \
        "  1  Log directory not found, python3 older than 3.12, a log rename or" \
        "     deletion failed, or the temp purge failed" \
        "  2  Unknown argument (nothing is deleted)"
    exit 0
fi

_cleanup_logs_unknown=""
for _cleanup_logs_flag in "${!ARGPARSE_FLAGS[@]}"; do
    case "${_cleanup_logs_flag}" in
        dry-run|help) ;;
        *) _cleanup_logs_unknown="--${_cleanup_logs_flag}"; break ;;
    esac
done
if [[ -z "${_cleanup_logs_unknown}" && ${#ARGPARSE_MISSING[@]} -gt 0 ]]; then
    _cleanup_logs_unknown="--${ARGPARSE_MISSING[0]}"
fi
if [[ -z "${_cleanup_logs_unknown}" && ${#ARGPARSE_POSITIONAL[@]} -gt 0 ]]; then
    _cleanup_logs_unknown="${ARGPARSE_POSITIONAL[0]}"
fi
if [[ -n "${_cleanup_logs_unknown}" ]]; then
    # BLOCK-WORTHY: an argument this script does not define may be an
    # operator expecting a narrower or safer run than the default prune;
    # refused before anything is deleted rather than ignored.
    pgai_emit_error_contract "cleanup_logs.unknown_argument" \
        "cleanup_logs.sh: unknown argument '${_cleanup_logs_unknown}'. Accepted: --dry-run, --help. Nothing was deleted." \
        "${_SCRIPT_DIR}/cleanup_logs.sh --dry-run"
    # CENSUS-ANCHOR: cleanup-logs-unknown-argument-01
    exit 2
fi

if argparse_has dry-run; then
    DRY_RUN=1
fi

# ---------------------------------------------------------------------------
# Kanban root: the shared prelude's one stated order (--kanban-root,
# PGAI_AGENT_KANBAN_ROOT_PATH, KANBAN_ROOT, then the shell-env of the install
# this script lives in, <root>/scripts/cleanup/). It prints its own error and
# stops the run when no root resolves -- before anything is deleted.
# ---------------------------------------------------------------------------
# shellcheck source=../lib/env_bootstrap.sh
# BLOCK-WORTHY (docs/blocking-site-census.md): no kanban root resolves, so
# there are no logs to prune; env_bootstrap.sh printed its own refusal.
# CENSUS-ANCHOR: cleanup-logs-root-unresolved-01
source "${_SCRIPT_DIR}/../lib/env_bootstrap.sh" || exit 1
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# Python 3.12+ check, the one every cron entry point makes. The python3
# checked is the first on the PATH the root's shell-env (sourced above)
# leaves: one shell-env puts first, else, under cron, the one the crontab
# PATH line reaches first.
if ! pgai_python_version_check; then
    # BLOCK-WORTHY: a crontab PATH line that reaches an older python3 runs
    # every kanban job on it on the wrong interpreter; this job refuses with
    # the same FATAL line as the others, before anything is deleted, so the
    # fault shows in its own log too.
    # CENSUS-ANCHOR: cleanup-logs-python-version-01
    exit 1
fi

# ---------------------------------------------------------------------------
# Resolve the log directory
# ---------------------------------------------------------------------------
# Wake batch logs live at $KANBAN_ROOT/logs/agents/.
# No project-scoped path is needed for the log directory.
LOG_DIR="${KANBAN_ROOT}/logs/agents"

if [[ ! -d "$LOG_DIR" ]]; then
    # The remedy names a real next step for both causes: at the root this
    # script is installed in the wake scripts have not logged yet, so the
    # directory is created (an empty one prunes nothing); anywhere else
    # KANBAN_ROOT most likely names the wrong tree, so the preview is pointed
    # at the install root. That root is this script's own location, two
    # levels up, taken as invoked (a symlinked root stays that root), the
    # way env_bootstrap.sh derives it (path helpers from lib/path_builtins.sh).
    path_abs_dir_into _cleanup_logs_default_root "${BASH_SOURCE[0]}"
    path_dirname_into _cleanup_logs_default_root "${_cleanup_logs_default_root}"
    path_dirname_into _cleanup_logs_default_root "${_cleanup_logs_default_root}"
    _cleanup_logs_preview="$(printf '%q' "${_SCRIPT_DIR}/cleanup_logs.sh") --dry-run"
    if [[ "${KANBAN_ROOT}" == "${_cleanup_logs_default_root}" ]]; then
        _cleanup_logs_remedy="Create the directory the wake scripts log to, then preview the prune: mkdir -p $(printf '%q' "${LOG_DIR}") && ${_cleanup_logs_preview}"
    else
        _cleanup_logs_remedy="Point KANBAN_ROOT at the kanban root whose logs/agents directory holds the wake logs, then preview the prune, for example: KANBAN_ROOT=$(printf '%q' "${_cleanup_logs_default_root}") ${_cleanup_logs_preview}"
    fi
    # BLOCK-WORTHY: the prune deletes only inside an existing
    # $KANBAN_ROOT/logs/agents; a missing one means KANBAN_ROOT names a tree
    # the wake scripts never logged to, so the run refuses rather than
    # reporting "pruned 0" for a root it was never pointed at.
    pgai_emit_error_contract "cleanup_logs.log_dir_not_found" \
        "cleanup_logs.sh: log directory not found: ${LOG_DIR} (KANBAN_ROOT=${KANBAN_ROOT}). Nothing was deleted." \
        "${_cleanup_logs_remedy}"
    # CENSUS-ANCHOR: cleanup-logs-log-dir-not-found-01
    exit 1
fi

# ---------------------------------------------------------------------------
# Result tally: log_rotate and the temp purge's cleanup.sh run each append
# the items they changed (lib/cleanup_result.sh); this run's closing result
# line adds them to the files pruned here.
# ---------------------------------------------------------------------------
_PGAI_CLEANUP_RESULT_TALLY="$(pgai_mktemp cleanup-logs-result-tally 2>/dev/null)" || _PGAI_CLEANUP_RESULT_TALLY=""
export _PGAI_CLEANUP_RESULT_TALLY
trap 'rm -f -- ${_PGAI_CLEANUP_RESULT_TALLY:+"$_PGAI_CLEANUP_RESULT_TALLY"}' EXIT

# _cleanup_logs_result <text>: the run's closing result line, timestamped
# like cleanup.sh's own lines so the status band reads when it fired.
_cleanup_logs_result() {
    echo "[$(date -Iseconds)] cleanup_logs: result: $1"
}

# ---------------------------------------------------------------------------
# Prune small + old log files
# ---------------------------------------------------------------------------
COUNT=0

while IFS= read -r -d '' file; do
    if [[ "${DRY_RUN:-0}" == "1" ]]; then
        echo "cleanup_logs: [DRY-RUN] would delete: $file"
    else
        rm -f "$file"
    fi
    COUNT=$(( COUNT + 1 ))
done < <(find "$LOG_DIR" -maxdepth 1 -type f -name '*.log' -mtime +1 -size -1024c -print0 2>/dev/null)

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo "cleanup_logs: pruned $COUNT small log files (<1024 bytes, 2+ whole days old) from $LOG_DIR"

# ---------------------------------------------------------------------------
# Log bounds: rotate oversize cron logs and cap the batch-log count
# (pgai_agent_kanban.cleanup.log_rotate), after the prune above so the cap
# counts what the age and size rules left. The [cleanup] values come from
# kanban.cfg, an environment variable winning. A failure is reported at the
# end, after the temp purge has still run.
# ---------------------------------------------------------------------------
config_cleanup_tunables "${KANBAN_ROOT}/kanban.cfg"
_cleanup_logs_rotate=(
    --kanban-root "${KANBAN_ROOT}"
    --cron-log-max-bytes "${PGAI_CLEANUP_CRON_LOG_MAX_BYTES}"
    --cron-log-keep "${PGAI_CLEANUP_CRON_LOG_KEEP}"
    --batch-log-keep "${PGAI_CLEANUP_BATCH_LOG_KEEP}"
)
[[ "${DRY_RUN:-0}" == "1" ]] && _cleanup_logs_rotate+=(--dry-run)
[[ -n "${_PGAI_CLEANUP_RESULT_TALLY}" ]] && _cleanup_logs_rotate+=(--tally "${_PGAI_CLEANUP_RESULT_TALLY}")
_cleanup_logs_rotate_rc=0
pp_run_ops pgai_agent_kanban.cleanup.log_rotate "${_cleanup_logs_rotate[@]}" </dev/null || _cleanup_logs_rotate_rc=$?

# ---------------------------------------------------------------------------
# Temp purge: the same sweep as cleanup.sh's Step 6, run through cleanup.sh
# --temp-only from beside this script (every registered project, one sweep,
# its skip streak counted). Its output goes to this job's log as it runs.
# ---------------------------------------------------------------------------
_cleanup_logs_purge=("${_SCRIPT_DIR}/cleanup.sh" --temp-only)
[[ "${DRY_RUN:-0}" == "1" ]] && _cleanup_logs_purge+=(--dry-run)
echo "cleanup_logs: running the temp purge: ${_cleanup_logs_purge[*]}"
_cleanup_logs_purge_rc=0
"${BASH:-bash}" "${_cleanup_logs_purge[@]}" </dev/null || _cleanup_logs_purge_rc=$?
if [[ $_cleanup_logs_purge_rc -ne 0 ]]; then
    _cleanup_logs_result "temp purge failed"
    # BLOCK-WORTHY: the temp purge refused or failed (cleanup.sh printed its
    # own error above -- a root mismatch, an older python3, a project run
    # that failed); the log prune before it already ran, and the job exits
    # non-zero so its cron log shows a failed run rather than a clean one.
    pgai_emit_error_contract "cleanup_logs.temp_purge_failed" \
        "cleanup_logs.sh: the temp purge (cleanup.sh --temp-only) failed with exit ${_cleanup_logs_purge_rc}; see its output above. The log prune and the log bounds before it ran$([[ $_cleanup_logs_rotate_rc -ne 0 ]] && echo " (the log bounds failed too, exit ${_cleanup_logs_rotate_rc})")." \
        "$(printf '%q' "${_SCRIPT_DIR}/cleanup.sh") --temp-only --dry-run"
    # CENSUS-ANCHOR: cleanup-logs-temp-purge-failed-01
    exit 1
fi
echo "cleanup_logs: temp purge complete"

if [[ $_cleanup_logs_rotate_rc -ne 0 ]]; then
    _cleanup_logs_result "log bounds failed"
    # BLOCK-WORTHY: a cron-log rename or a batch-log deletion failed (each
    # failure is a WARNING line above naming the file), or log_rotate could
    # not run at all; the logs stay unbounded, so the job exits non-zero and
    # its cron log shows a failed run. The prune and the temp purge ran.
    pgai_emit_error_contract "cleanup_logs.log_bounds_failed" \
        "cleanup_logs.sh: the log bounds (pgai_agent_kanban.cleanup.log_rotate) failed with exit ${_cleanup_logs_rotate_rc}; see the log_rotate lines above. The log prune and the temp purge ran." \
        "$(printf '%q' "${_SCRIPT_DIR}/cleanup_logs.sh") --dry-run"
    # CENSUS-ANCHOR: cleanup-logs-log-bounds-failed-01
    exit 1
fi

_cleanup_logs_changed=$(( COUNT + $(cleanup_result_tally_sum "${_PGAI_CLEANUP_RESULT_TALLY}") ))
_cleanup_logs_dry=false
[[ "${DRY_RUN:-0}" == "1" ]] && _cleanup_logs_dry=true
_cleanup_logs_result "$(cleanup_result_text "$_cleanup_logs_changed" "$_cleanup_logs_dry")"

exit 0
