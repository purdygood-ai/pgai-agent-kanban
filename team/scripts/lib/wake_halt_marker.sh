#!/usr/bin/env bash
# team/scripts/lib/wake_halt_marker.sh
#
# The batch's side of the project-HALT pre-check in wake-batch.sh
# (wake_batch_precheck_project_halt, lib/wake_batch_precheck.sh): the halt
# marker <kanban_root>/locks/wake-halt-<agent>-<project>.stamp, written and
# removed only here, by the batch that stamps the blocked-interval ledger
# for a project HALT (wake_common_run's per-project HALT checks).
#
# While the marker exists and neither the project's HALT, its
# release-state.md, the install's kanban.cfg nor projects.cfg is newer than
# it, a chain-role firing starts no batch for the halted project: every such
# batch would only repeat a ledger stamp the ledger already holds and stop at
# its HALT test. Any of those files changing starts the batch once more,
# which stamps as before and writes the marker again.
#
# The marker's time is the moment the batch began its HALT test, taken
# before it read the HALT and the Active RC, so a change to either made
# while the batch ran is newer than the marker and starts the next firing's
# batch. The batch writes it only when its stamp left the ledger with no
# start still to make: a stamp that could not be written keeps every firing
# starting the batch, which retries it, as before.
#
# Chain roles only (WAKE_BATCH_CHAIN_AGENTS: pm, coder, writer, tester, cm,
# po); every other agent's batch writes and removes nothing. With [wake]
# idle_full_pass_minutes (IDLE_FULL_PASS_MINUTES) 0, or a value that is not
# a whole number, the batch writes no marker and removes one it finds, so
# every firing starts every batch.
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines the
# functions below and nothing else (and sources lib/wake_batch_precheck.sh
# when its functions are not yet defined).
#
#   wake_halt_marker_note_halt <project> <seen_at>
#       After the HALT start stamp for <project>: write the marker with time
#       <seen_at> -- epoch seconds, fractions allowed, taken just before the
#       HALT test (the caller's "${EPOCHREALTIME/,/.}") -- or remove it when the setting is 0 or the ledger still
#       lacks the start (see above). Best-effort: a failure logs one line
#       and changes nothing else. Always returns 0.
#
#   wake_halt_marker_clear <project>
#       The project has no HALT: remove its marker if one exists. Starts no
#       program when there is none. Always returns 0.
#
# Dependencies (defined by the caller before these functions run): AGENT and
# TEAM_ROOT (the wake entry), log() (wake_bootstrap.sh), and the ledger
# helpers _pgai_ledger_target, _pgai_ledger_open_versions and
# _pgai_halt_start_needed (wake_blocked_ledger.sh, sourced before this file
# by wake_common.sh).

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_WAKE_HALT_MARKER_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_HALT_MARKER_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_HALT_MARKER_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_HALT_MARKER_LIB_DIR}/path_builtins.sh"
path_dirname_into _WAKE_HALT_MARKER_LIB_DIR "${BASH_SOURCE[0]}"
if ! declare -F wake_batch_precheck_halt_marker_path >/dev/null 2>&1; then
    # shellcheck source=wake_batch_precheck.sh
    source "${_WAKE_HALT_MARKER_LIB_DIR}/wake_batch_precheck.sh"
fi
unset _WAKE_HALT_MARKER_LIB_DIR

_wake_halt_marker_enabled() {
    local minutes="${IDLE_FULL_PASS_MINUTES:-10}"
    [[ "$minutes" =~ ^[0-9]+$ ]] && (( 10#$minutes > 0 ))
}

# _wake_halt_marker_remove <marker> <project>
_wake_halt_marker_remove() {
    local marker="$1" project="$2"
    [[ -e "$marker" ]] || return 0
    rm -f "$marker" 2>/dev/null \
        || log "project ${project}: halt marker ${marker} could not be removed (best-effort, ignored)"
    return 0
}

wake_halt_marker_note_halt() {
    local project="$1" seen_at="$2"
    wake_batch_precheck_is_chain_agent "${AGENT:-}" || return 0
    wake_batch_precheck_halt_marker_path "$TEAM_ROOT" "$AGENT" "$project"
    local marker="$WAKE_BATCH_PRECHECK_MARKER_PATH"
    if ! _wake_halt_marker_enabled; then
        _wake_halt_marker_remove "$marker" "$project"
        return 0
    fi
    local _PGAI_TARGET_ROOT="" _PGAI_TARGET_LEDGER="" _PGAI_TARGET_VERSION=""
    _pgai_ledger_target "$project" || return 0
    if _pgai_halt_start_needed "$(_pgai_ledger_open_versions "$_PGAI_TARGET_LEDGER" "halt:project")" \
        "$_PGAI_TARGET_VERSION"; then
        # The start did not land: leave no marker, so the next firing
        # starts the batch and the stamp is tried again.
        _wake_halt_marker_remove "$marker" "$project"
        return 0
    fi
    if ! { mkdir -p "${marker%/*}" && touch -d "@${seen_at}" "$marker"; } 2>/dev/null; then
        log "project ${project}: halt marker ${marker} could not be written (best-effort, ignored; the next firing starts this batch again)"
    fi
    return 0
}

wake_halt_marker_clear() {
    local project="$1"
    wake_batch_precheck_is_chain_agent "${AGENT:-}" || return 0
    wake_batch_precheck_halt_marker_path "$TEAM_ROOT" "$AGENT" "$project"
    _wake_halt_marker_remove "$WAKE_BATCH_PRECHECK_MARKER_PATH" "$project"
}
