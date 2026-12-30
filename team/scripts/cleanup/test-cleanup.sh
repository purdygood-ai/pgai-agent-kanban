#!/usr/bin/env bash
# team/scripts/cleanup/test-cleanup.sh
#
# Garbage-collect the kanban's own leaked test folders and end the private
# tmux servers a killed test run left running.
#
# A test run that exited abnormally before its EXIT trap fired (e.g., the
# process was SIGKILLed) may leave its scratch folders behind. This script
# finds folders older than 60 minutes, owned by the current user, that the
# kanban's tests made:
#   - pgai-test-run.* -- the unit runner's per-run scratch root -- in the
#     kanban temp root's test-runs/ folder, where the runner makes it, and
#     directly in the system temp folder (${TMPDIR:-/tmp}) or the kanban
#     temp root, where earlier versions made it;
#   - tmp.* (a bare mktemp -d) directly in the kanban temp root
#     (PGAI_AGENT_KANBAN_TEMP_DIR, default /tmp/pgai_kanban_tmp).
# A tmp.* folder directly in the system temp folder may belong to any
# program and is never listed or removed; neither is a folder another user
# owns. When the kanban temp root is the system temp folder itself, only
# pgai-test-run.* folders are looked for there. The scheduled temp purge
# (cleanup/cleanup.sh) also removes an old test-runs/pgai-test-run.* folder
# no process works in; this script is the manual sweep of all three places.
#
# A pgai-test-run.* folder whose runner is still running is never listed for
# removal, however old it looks: the runner record it holds (.runner-record,
# written by gated_runner_scratch_root_create) names a pid that is still the
# same live process. One line names the folder and the run. A long run can
# leave its scratch root's own timestamp untouched for over an hour while
# its pytest basetemp inside is in use.
#
# Every wake and agent runs with TMPDIR set to the kanban temp root, so a
# running task can own a tmp.* folder there. While any wake lock of the
# install is held -- a locks/repo-wake-*.lock or locks/wake-batch-*.lock
# whose recorded holder is still running -- --delete removes nothing,
# says how many folders it left and which lock is held, and a later run
# removes them once no wake lock is held. Lock files are only read, never
# changed. The kanban root is PGAI_AGENT_KANBAN_ROOT_PATH, else
# KANBAN_ROOT, else the install this script lives in.
#
# Several installs may share one temp root. A folder inside a project temp
# subtree whose owner marker (.kanban-root, written by pgai_project_temp_dir)
# names another install -- or names none -- is that install's: it is
# never listed for removal, and one line names it and the root (and install
# id) its marker names.
#
# Leftover private tmux servers. A test's private tmux server runs on a
# socket named pgai-test-<pid>-<hex>, <pid> being the test process that
# started it; a run killed before its teardown leaves the server running.
# Before the folder scan, the script looks in the user's tmux directory
# ($TMUX_TMPDIR/tmux-<uid>, /tmp when TMUX_TMPDIR is unset) and in each
# per-test tmux directory (tmx-*/tmux-<uid> under /tmp/pgai_kanban_tmp, or
# under PGAI_TEST_TMUX_ROOT when that is set) for a server on such a socket
# whose <pid> is no live process. The dry run prints one "Would end
# leftover tmux server <socket> ..." line for each; --delete ends each
# (tmux kill-server), removes its socket and prints one "Ended leftover
# tmux server <socket> ..." line; with none, one line says so. A server
# whose <pid> is a live process is never ended, and no server on a socket
# under any other name is ever ended. This step runs also when no stale
# folder is found and also while a wake lock is held -- a running wake's
# test servers carry live pids, and the wake-lock rule governs folders
# only. It never changes the exit code. The rules live in
# pgai_agent_kanban.testing.tmux_sockets (end-leftovers).
#
# Usage:
#   bash team/scripts/cleanup/test-cleanup.sh          # dry-run: list what would be removed or ended
#   bash team/scripts/cleanup/test-cleanup.sh --delete  # actually remove the folders and end the servers
#
# Options:
#   --delete    Remove the listed folders and end the leftover tmux servers
#               (default: dry run, list only).
#   --help, -h  Print this usage and exit 0 without scanning, removing or ending anything.
#
# Exit codes:
#   0 — scan finished (informational output only, folders left while a
#       wake runs included), or --help
#   1 — unknown argument, or no kanban root could be found; nothing is
#       scanned, removed or ended

set -euo pipefail

# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
# shellcheck source=../lib/error_contract.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
# shellcheck source=../lib/temp.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/temp.sh"

DRY_RUN=true
for arg in "$@"; do
    case "$arg" in
        --help|-h)
            header_help_print "${BASH_SOURCE[0]}"
            exit 0
            ;;
        --delete)
            DRY_RUN=false
            ;;
        *)
            # BLOCK-WORTHY: an argument this script does not define (a
            # mistyped --delete, say) may mean the operator expected a
            # different run than the default dry run; refused before
            # anything is scanned or removed rather than ignored.
            pgai_emit_error_contract "test_cleanup.unknown_argument" \
                "test-cleanup.sh: unknown argument '$arg'. Usage: test-cleanup.sh [--delete]. Accepted: --delete, --help. Nothing was scanned or removed." \
                "bash $(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/test-cleanup.sh"
            exit 1
            ;;
    esac
done

# The kanban root, for its wake locks: the environment, else the install
# this script lives in; with none the prelude prints its error and exits 1.
# shellcheck source=../lib/env_bootstrap.sh
# BLOCK-WORTHY (docs/blocking-site-census.md): no kanban root resolves, so
# there are no wake locks to check; env_bootstrap.sh printed its own refusal.
# CENSUS-ANCHOR: test-cleanup-root-unresolved-01
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1
# shellcheck source=../lib/lock_provenance.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/lock_provenance.sh"
# shellcheck source=../lib/pp_run_ops.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/pp_run_ops.sh"

# _end_leftover_tmux_servers: name (dry run) or end (--delete) every leftover
# pgai-test-* tmux server, one line each (see the header). Runs before the
# folder scan and its early exit, whatever wake lock is held; a failure
# prints one "skipped" line and never changes the exit code.
_end_leftover_tmux_servers() {
    local -a mode=()
    $DRY_RUN && mode=(--dry-run)
    pp_run_ops pgai_agent_kanban.testing.tmux_sockets end-leftovers ${mode[@]+"${mode[@]}"} 2>&1 \
        || echo "Leftover tmux servers: skipped (the server step exited non-zero; nothing was ended by it)."
}
_end_leftover_tmux_servers

SYSTEM_TMP="${TMPDIR:-/tmp}"
KANBAN_TMP="$(pgai_temp_dir)"

# _held_wake_locks: print one line, "<lock file name> (<provenance>)", for
# each wake lock of the install whose recorded holder is still running. A
# lock left by a process that has ended, or one whose file cannot be read,
# is not counted. Reads only (pgai_lock_held_wake_locks).
_held_wake_locks() {
    local state name _pid _op _task description
    while IFS=$'\t' read -r state name _pid _op _task description; do
        [[ "$state" == "held" ]] || continue
        printf '%s (%s)\n' "$name" "$description"
    done < <(pgai_lock_held_wake_locks "$PGAI_AGENT_KANBAN_ROOT_PATH")
}

# _stale_test_dirs <dir> <name-glob>...: print, NUL-terminated, each folder
# directly in <dir> matching one of the globs, owned by the current user and
# not modified in the last 60 minutes. A missing <dir> prints nothing.
_stale_test_dirs() {
    local dir="$1"
    shift
    [[ -d "$dir" ]] || return 0
    local -a names=()
    local glob
    for glob in "$@"; do
        [[ ${#names[@]} -gt 0 ]] && names+=(-o)
        names+=(-name "$glob")
    done
    find "$dir" -mindepth 1 -maxdepth 1 -type d \( "${names[@]}" \) \
        -user "$(id -u)" -mmin +60 -print0 2>/dev/null || true
}

STALE_DIRS=()
mapfile -d '' -t STALE_DIRS < <(_stale_test_dirs "$SYSTEM_TMP" 'pgai-test-run.*')
mapfile -d '' -t -O "${#STALE_DIRS[@]}" STALE_DIRS < <(_stale_test_dirs "${KANBAN_TMP%/}/test-runs" 'pgai-test-run.*')
if [[ "$(realpath -m -- "$KANBAN_TMP")" != "$(realpath -m -- "$SYSTEM_TMP")" ]]; then
    mapfile -d '' -t -O "${#STALE_DIRS[@]}" STALE_DIRS < <(_stale_test_dirs "$KANBAN_TMP" 'tmp.*' 'pgai-test-run.*')
fi

# Leave out every folder another install's owner marker covers, one line each.
FOREIGN_LINES=()
OWN_DIRS=()
for stale in ${STALE_DIRS[@]+"${STALE_DIRS[@]}"}; do
    if owner="$(pgai_temp_foreign_owner "$stale")"; then
        FOREIGN_LINES+=("Kept ${stale}: it is inside ${owner%%$'\t'*}, whose owner marker names kanban root ${owner#*$'\t'}, not this one (${PGAI_AGENT_KANBAN_ROOT_PATH}).")
    else
        OWN_DIRS+=("$stale")
    fi
done
STALE_DIRS=(${OWN_DIRS[@]+"${OWN_DIRS[@]}"})
if [[ ${#FOREIGN_LINES[@]} -gt 0 ]]; then
    printf '%s\n' "${FOREIGN_LINES[@]}"
fi

# Leave out every scratch root whose runner is still running, one line each:
# its pytest basetemp is in use whatever the folder's own timestamp says.
LIVE_RUN_LINES=()
IDLE_DIRS=()
for stale in ${STALE_DIRS[@]+"${STALE_DIRS[@]}"}; do
    record=""
    if [[ "${stale##*/}" == pgai-test-run.* && -f "${stale}/.runner-record" ]]; then
        record="$(pgai_lock_read_provenance "${stale}/.runner-record")"
    fi
    if [[ -n "$record" && "$(pgai_lock_pid_liveness_verdict "$record")" == "held" ]]; then
        LIVE_RUN_LINES+=("Kept ${stale}: the test run using it is still running ($(pgai_lock_describe_provenance "$record")).")
    else
        IDLE_DIRS+=("$stale")
    fi
done
STALE_DIRS=(${IDLE_DIRS[@]+"${IDLE_DIRS[@]}"})
if [[ ${#LIVE_RUN_LINES[@]} -gt 0 ]]; then
    printf '%s\n' "${LIVE_RUN_LINES[@]}"
fi

WHERE="in ${SYSTEM_TMP}, ${KANBAN_TMP} or ${KANBAN_TMP%/}/test-runs"
if [[ ${#STALE_DIRS[@]} -eq 0 ]]; then
    echo "No stale kanban test directories found ${WHERE} (older than 60 minutes)."
    exit 0
fi

COUNT=${#STALE_DIRS[@]}
NOUN="director$([ "$COUNT" -eq 1 ] && echo y || echo ies)"

HELD_LOCKS=()
mapfile -t HELD_LOCKS < <(_held_wake_locks)
WAKE_RUNNING=""
if [[ ${#HELD_LOCKS[@]} -gt 0 ]]; then
    WAKE_RUNNING="a wake is running (${#HELD_LOCKS[@]} wake lock(s) held: $(printf '%s; ' "${HELD_LOCKS[@]}" | sed 's/; $//'))"
fi

if $DRY_RUN; then
    echo "Dry run: $COUNT stale kanban test ${NOUN} found ${WHERE} (older than 60 minutes)."
    if [[ -n "$WAKE_RUNNING" ]]; then
        echo "--delete would leave them in place now: ${WAKE_RUNNING}."
    else
        echo "Run with --delete to remove them."
    fi
    echo ""
    printf '%s\n' "${STALE_DIRS[@]}"
elif [[ -n "$WAKE_RUNNING" ]]; then
    # A running wake's agent may still be using any of these folders.
    echo "Left $COUNT stale kanban test ${NOUN} in place because ${WAKE_RUNNING}."
    echo "A later run removes them once no wake lock is held."
    echo ""
    printf '%s\n' "${STALE_DIRS[@]}"
else
    # Removes exactly the folders listed above, never a second, wider scan.
    echo "Removing $COUNT stale kanban test ${NOUN} older than 60 minutes..."
    for stale in "${STALE_DIRS[@]}"; do
        rm -rf -- "$stale" 2>/dev/null || true
    done
    echo "Done."
fi
