#!/usr/bin/env bash
# team/scripts/dashboard/lib/snapshot.sh
#
# Per-tick render snapshot cache shared by twin dashboard views.
#
# WHY THIS EXISTS
# ----------------
# Several regions of the board render the same underlying data twice: the
# operator window's aggregated board columns and the visibility window's
# per-column panes run the literal same column-render.sh invocation (same
# subcommand/label/rows/width/--all-projects args) in two independent
# cadence-loop.sh processes, and a drill-N window's queues/progress panes
# re-scan the same project's tasks/ directory (via data.sh) that the
# overview window's per-project loop already scanned. Without sharing, every
# tick pays for the same scan twice (or more), and the two renders can
# disagree when their scans land on either side of a state change (a task
# flips WORKING -> DONE between the two independent scans).
#
# This library gives every twin ONE shared per-tick snapshot to read instead
# of two independent scans that merely happen to agree: the first pane to
# render after the snapshot stopped being current computes and caches;
# every other twin that renders while it is current reads the cached bytes
# verbatim. Parity is by construction (same cached string), not by
# coincidence.
#
# CURRENTNESS
# ------------
# A snapshot is printed only while it is current (dashboard_snapshot_current):
#   1. it is younger than its TTL, compared to the microsecond (stat's
#      "%.6Y" against EPOCHREALTIME);
#   2. it was built after the rendering pane's previous gather. A refresh
#      loop exports its gather stamp as PGAI_DASHBOARD_GATHER_STAMP and,
#      for the length of a render, keeps the previous gather's stamp at
#      "<stamp>.before" (lib/cadence_redraw.sh); the snapshot must be newer
#      than that file. A renderer run standalone (no exported stamp), or a
#      loop's first render (no "<stamp>.before"), skips this test;
#   3. nothing in its input set changed since its build started: every
#      member its input manifest lists still exists and is older than the
#      snapshot (an equal time counts as changed).
# Any other snapshot is treated exactly like a missing one: it is never
# read, the caller re-computes directly, and the miss is narrated to stderr.
#
# INPUT MANIFEST
# ---------------
# Beside every snapshot sits its input manifest, "<snapshot>.inputs": one
# path per line, the members of its input set that existed when its build
# started, as lib/pane_inputs.sh expands them -- files plus the folders
# holding them, so a member added, removed, or moved in with an old time
# changes a listed folder's time. The manifest is staged before the build
# reads anything, and the snapshot's modification time is set to the
# manifest's, so both carry the build's start. A snapshot whose manifest has
# another time belongs to another build and is not current; a snapshot with
# no manifest is unusable. Members are compared with [[ -nt ]], to the
# nanosecond, with builtins only: reading a snapshot starts no program for
# the test.
#
# Which set a snapshot records: dashboard_snapshot_render records the set
# lib/pane_inputs.sh declares for the renderer script running it (its $0,
# e.g. show-progress.sh). Called from a shell that is no renderer script
# (a test harness), it records an empty set, so the snapshot is current on
# tests 1 and 2 alone; a renderer with no declaration, or one declared
# periodic, writes no snapshot at all. A caller whose $0 does not name its
# set passes it with --inputs: show-multi.sh records its mode's declared
# set ("show-multi.sh --mode queues") for the main window's shared
# snapshot, which every one of its three modes reads. The board snapshot
# (lib/dashboard/column_render_board.sh) records the board columns' set,
# listed in its Python build's own process
# (pgai_agent_kanban.dashboard.pane_inputs, the twin of pane_inputs.sh's
# expansion), after a start stamp its bash caller writes as the build
# starts.
#
# STALENESS BOUND
# ----------------
# The TTL is resolved by dashboard_snapshot_ttl_seconds() below:
#   1. PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS (env override, testing/operator)
#   2. kanban.cfg [dashboard] snapshot_ttl_seconds
#   3. Default: 30 seconds (config_loader.sh's Key Registry). A value that
#      is not a positive integer also falls back to 30.
# No pane ever renders a snapshot older than this bound silently.
#
# MISSING / PARTIAL / UNREADABLE DEGRADE
# ----------------------------------------
# dashboard_snapshot_render() is the entry point every caller uses. It never
# blanks a pane and never propagates a crash from a stale cache: a missing,
# stale, or unreadable snapshot falls back to computing the content directly
# (the exact pre-snapshot code path) and narrates the fallback to STDERR
# ONLY -- never stdout. Because narration never touches stdout, a cache MISS
# renders byte-identical stdout to a cache HIT (and to the pre-snapshot
# direct-render path), which is what keeps existing render goldens intact
# after this library was introduced.
#
# NARRATION VOLUME
# ------------------
# A cache miss caused by ordinary expiry -- past the TTL, or built before a
# change to its inputs -- is the design's routine case: the first twin to
# render after a change finds no current snapshot BY DESIGN, not because
# anything is wrong. Stamping
# that at the same volume as a real problem turns a pane's stderr (now
# routed to its debug log by cadence.sh -- see cadence-loop.sh /
# lib/cadence.sh) into a per-tick metronome that buries genuine signal.
# dashboard_snapshot_read() below distinguishes the reason with its exit
# code (0 hit, 1 missing/unreadable, 2 not current) so
# dashboard_snapshot_render() can tag the two cases differently:
#   - not current:           "[dashboard-snapshot-debug]" -- routine, demoted
#   - missing or unreadable: "[dashboard-snapshot]"        -- normal volume
# A failed dashboard_snapshot_write() (a twin's cache refresh could not be
# persisted) also narrates at normal volume -- callers depending on the
# cache next tick need to know it is not being kept warm.
#
# ATOMIC WRITES
# --------------
# dashboard_snapshot_write() writes to a temp file in the SAME directory as
# the final snapshot path (mktemp "${path}.XXXXXX"), gives it the staged
# manifest's time (touch -r), renames the manifest into place, and then
# renames the snapshot into place with `mv -f` -- each a single rename(2)
# syscall on the same filesystem, which keeps the file's time.
# A concurrent reader therefore always observes either the complete previous
# snapshot or the complete new one; a half-written file is never observable
# (see team/tests/unit/test_dashboard_snapshot.py for the concurrent
# write/read proof).
#
# STORAGE / CLEANUP
# -------------------
# Snapshots live in the dashboard state folder,
# $(dashboard_state_dir snapshots) -- <kanban root>/logs/dashboard/snapshots
# (lib/state_dir.sh), never under the temp root, so a purge of the temp root
# under a live session leaves them in place. kill.sh removes the whole
# state folder (snapshots included) when the last dashboard session goes,
# with no additional wiring needed here.
#
# PUBLIC ENTRY POINTS
# ---------------------
#   dashboard_snapshot_ttl_seconds
#       Echo the resolved staleness bound in seconds (positive integer).
#   dashboard_snapshot_current <snapshot path> <ttl_seconds>
#       Return 0 when the snapshot file is current (see "CURRENTNESS"), 1
#       when it is missing or has no manifest, 2 when it is not current.
#   dashboard_snapshot_unchanged <snapshot path>
#       Tests 2 and 3 of "CURRENTNESS" alone, with builtins only: 0, or 1
#       (no manifest) or 2 (another build's manifest, built before the
#       previous gather, or an input changed).
#   dashboard_snapshot_stage_inputs <snapshot path> <staging file> <renderer key>
#       Write the members of <renderer key>'s input set (lib/pane_inputs.sh)
#       to <staging file>, as a build starts. Return 1, staging nothing,
#       when the renderer has no declaration, is declared periodic, or its
#       set cannot be expanded.
#   dashboard_snapshot_render <key> <ttl_seconds> <label> [--inputs <renderer key>] -- <command...>
#       Print the rendered content for <key>: a fresh cached snapshot when
#       one exists, otherwise run <command...>, print its output, and
#       (best-effort) refresh the cache, recording the input set of
#       <renderer key> (default: the renderer script running it, $0). This is the function every caller
#       (data.sh readers, column-render.sh) uses; the lower-level
#       read/write/path functions below exist mainly for its own use and
#       for direct test coverage.
#   dashboard_snapshot_read <key> <ttl_seconds>
#       Print cached content and return 0 on a current hit. On a miss, print
#       nothing and return 1 (missing or unreadable/partial) or 2 (present
#       but not current) -- the two codes dashboard_snapshot_render
#       uses to pick a narration volume; see "NARRATION VOLUME" above.
#   dashboard_snapshot_write <key> [staging file]
#       Read content from stdin, write it atomically to <key>'s snapshot
#       path, with the manifest staged at [staging file] (moved into place)
#       or, without one, an empty manifest written now.
#   dashboard_snapshot_path <key>
#       Echo the resolved on-disk path for <key> (does not create the file).
#   dashboard_snapshot_dir
#       Echo (and create) the snapshot storage directory.

# Include guard: safe to source multiple times.
[[ -n "${_PGAI_DASHBOARD_SNAPSHOT_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_SNAPSHOT_SH_LOADED=1

_PGAI_DASHBOARD_SNAPSHOT_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Dependencies: dashboard_state_dir (lib/state_dir.sh) and read_ini
# (team/scripts/lib/ini_parser.sh). Source only if not already available,
# so a standalone test harness sourcing this file alone still works.
if ! command -v dashboard_state_dir >/dev/null 2>&1; then
    # shellcheck source=state_dir.sh
    source "${_PGAI_DASHBOARD_SNAPSHOT_SH_DIR}/state_dir.sh"
fi
if ! command -v read_ini >/dev/null 2>&1; then
    # shellcheck source=../../lib/ini_parser.sh
    source "${_PGAI_DASHBOARD_SNAPSHOT_SH_DIR}/../../lib/ini_parser.sh"
fi

#: The staleness bound when PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS and
#: [dashboard] snapshot_ttl_seconds are both unset or invalid (the Key
#: Registry in lib/config_loader.sh states the same default).
_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT=30

# ---------------------------------------------------------------------------
# dashboard_snapshot_dir
# ---------------------------------------------------------------------------
dashboard_snapshot_dir() {
    dashboard_state_dir snapshots
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_ttl_seconds
# See the "STALENESS BOUND" header comment above for the resolution order.
# ---------------------------------------------------------------------------
dashboard_snapshot_ttl_seconds() {
    local ttl="${PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS:-}"

    if [[ -z "$ttl" ]]; then
        local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
        if [[ -n "$root" && -f "${root}/kanban.cfg" ]]; then
            ttl="$(read_ini "${root}/kanban.cfg" dashboard snapshot_ttl_seconds "$_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT" 2>/dev/null \
                || echo "$_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT")"
        fi
    fi

    [[ -z "$ttl" ]] && ttl="$_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT"
    if ! [[ "$ttl" =~ ^[0-9]+$ ]] || (( 10#$ttl <= 0 )); then
        ttl="$_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT"
    fi
    echo "$(( 10#$ttl ))"
}

# ---------------------------------------------------------------------------
# _dashboard_snapshot_hash <key>
# Internal: collapse an arbitrary cache-key string into a filesystem-safe
# basename. Prefers sha1sum (coreutils, present on every target host);
# falls back to md5sum, then to cksum so this never hard-fails on a stripped
# environment that has neither.
# ---------------------------------------------------------------------------
_dashboard_snapshot_hash() {
    local key="$1"
    if command -v sha1sum >/dev/null 2>&1; then
        printf '%s' "$key" | sha1sum | awk '{print $1}'
    elif command -v md5sum >/dev/null 2>&1; then
        printf '%s' "$key" | md5sum | awk '{print $1}'
    else
        printf '%s' "$key" | cksum | awk '{print $1 "-" $2}'
    fi
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_path <key>
# ---------------------------------------------------------------------------
dashboard_snapshot_path() {
    local key="$1"
    local dir hash
    dir="$(dashboard_snapshot_dir)"
    hash="$(_dashboard_snapshot_hash "$key")"
    echo "${dir}/${hash}.snap"
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_stage_inputs <snapshot path> <staging file> <renderer key>
# Writes the members of <renderer key>'s input set, as lib/pane_inputs.sh
# declares and expands it, to <staging file>, one per line. Call it as a
# build starts, before the build reads anything: the staging file's time is
# the build's start (see "INPUT MANIFEST"). Sources lib/pane_inputs.sh on
# first need; its expansion marker is "<snapshot path>.inputs.expanded".
# Returns 0 when staged; 1, staging nothing, when the renderer has no
# declaration, is declared periodic, or its set cannot be expanded or
# written.
# ---------------------------------------------------------------------------
dashboard_snapshot_stage_inputs() {
    local snapshot="$1" staging="$2" key="${3:-}"
    [[ -n "$snapshot" && -n "$staging" && -n "$key" ]] || return 1
    if ! declare -F pane_inputs_init >/dev/null 2>&1; then
        # shellcheck source=pane_inputs.sh
        source "${_PGAI_DASHBOARD_SNAPSHOT_SH_DIR}/pane_inputs.sh" 2>/dev/null || return 1
    fi
    pane_inputs_init "${snapshot}.inputs" "$key" 2>/dev/null || return 1
    [[ "$PANE_INPUTS_KINDS" != "periodic" ]] || return 1
    { pane_inputs_members >| "$staging"; } 2>/dev/null || return 1
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_unchanged <snapshot path>
# Tests 2 and 3 of "CURRENTNESS", with builtins only (no program, no
# subshell). Returns 0 when the snapshot was built after the rendering
# pane's previous gather (when one is exported) and no member of its input
# manifest changed since its build started; 1 when it has no manifest; 2
# when its manifest belongs to another build, it was not built after the
# previous gather, or a member is gone or not older than it.
# ---------------------------------------------------------------------------
dashboard_snapshot_unchanged() {
    local path="$1" manifest="${1}.inputs" previous member
    local -a members=()
    [[ -e "$manifest" ]] || return 1
    # One build's snapshot and manifest carry the same time: its start.
    [[ "$manifest" -nt "$path" || "$path" -nt "$manifest" ]] && return 2
    if [[ -n "${PGAI_DASHBOARD_GATHER_STAMP:-}" ]]; then
        previous="${PGAI_DASHBOARD_GATHER_STAMP}.before"
        [[ -e "$previous" && ! "$path" -nt "$previous" ]] && return 2
    fi
    { mapfile -t members < "$manifest"; } 2>/dev/null || return 1
    for member in ${members[@]+"${members[@]}"}; do
        [[ -e "$member" && "$path" -nt "$member" ]] || return 2
    done
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_current <snapshot path> <ttl_seconds>
# Returns 0 when the snapshot file is current (see "CURRENTNESS"): younger
# than <ttl_seconds> to the microsecond -- the comparison
# board_snapshot.read_snapshot makes -- and dashboard_snapshot_unchanged.
# Returns 1 when it is missing, unreadable or has no manifest, 2 when it is
# present but not current. One program (stat) runs.
# ---------------------------------------------------------------------------
dashboard_snapshot_current() {
    local path="$1" ttl="${2:-$_PGAI_DASHBOARD_SNAPSHOT_TTL_DEFAULT}" out mtime now
    [[ -f "$path" && -r "$path" ]] || return 1
    [[ "$ttl" =~ ^[0-9]+$ ]] || return 1
    # %.6Y and EPOCHREALTIME both carry six fractional digits; stripping
    # every non-digit (a locale's decimal comma included) leaves microseconds.
    if out="$(stat -c '%.6Y' -- "$path" 2>/dev/null)"; then
        mtime="${out//[!0-9]/}"
    elif out="$(stat -f '%m' "$path" 2>/dev/null)"; then
        mtime="${out//[!0-9]/}000000"
    else
        return 1
    fi
    [[ -n "$mtime" && "$mtime" != "000000" ]] || return 1
    now="${EPOCHREALTIME//[!0-9]/}"
    # Strict "<": a snapshot exactly at the bound is not current.
    (( now - mtime < 10#$ttl * 1000000 )) || return 2
    dashboard_snapshot_unchanged "$path"
}

# _dashboard_snapshot_write_path <snapshot path> [staging file]
# dashboard_snapshot_write for a resolved path (see its contract below).
_dashboard_snapshot_write_path() {
    local path="$1" staging="${2:-}"
    local dir tmpfile
    dir="${path%/*}"
    mkdir -p "$dir" 2>/dev/null || return 1

    tmpfile="$(mktemp "${path}.XXXXXX" 2>/dev/null)" || return 1

    if ! cat > "$tmpfile" 2>/dev/null; then
        rm -f "$tmpfile" 2>/dev/null
        return 1
    fi

    # Without a staged manifest the build starts now, with an empty set.
    if [[ -z "$staging" ]]; then
        staging="${path}.inputs.${BASHPID}"
        if ! { : >| "$staging"; } 2>/dev/null; then
            rm -f "$tmpfile" 2>/dev/null
            return 1
        fi
    fi

    # The snapshot takes its build's start, the staged manifest's time;
    # then the manifest and the snapshot are renamed into place, in that
    # order. A reader between the two renames sees two times that differ
    # and misses, never a snapshot paired with another build's manifest.
    # Each rename is atomic on the same filesystem: a reader mid-flight
    # sees the old complete file or the new complete file, never a partial
    # one.
    if ! touch -r "$staging" -- "$tmpfile" 2>/dev/null \
        || ! mv -f -- "$staging" "${path}.inputs" 2>/dev/null; then
        rm -f -- "$tmpfile" "$staging" 2>/dev/null
        return 1
    fi
    if ! mv -f -- "$tmpfile" "$path" 2>/dev/null; then
        rm -f -- "$tmpfile" 2>/dev/null
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_write <key> [staging file]
# Reads full content from stdin; writes it atomically to <key>'s path, with
# [staging file] -- a manifest dashboard_snapshot_stage_inputs staged as
# the build started -- moved into place as its input manifest and its time
# given to the snapshot. Without [staging file] the manifest is empty and
# the build's start is now. Returns 0 on success, 1 on any I/O failure
# (never removes an existing valid snapshot on failure -- the temp file is
# discarded, the prior snapshot, if any, is left untouched).
# ---------------------------------------------------------------------------
dashboard_snapshot_write() {
    local key="$1" path
    path="$(dashboard_snapshot_path "$key")"
    _dashboard_snapshot_write_path "$path" "${2:-}"
}

# _dashboard_snapshot_read_path <snapshot path> <ttl_seconds>
# dashboard_snapshot_read for a resolved path (see its contract below).
_dashboard_snapshot_read_path() {
    local path="$1" ttl="$2" rc content
    dashboard_snapshot_current "$path" "$ttl" && rc=0 || rc=$?
    [[ "$rc" -eq 0 ]] || return "$rc"
    content="$(cat "$path" 2>/dev/null)" || return 1
    [[ -n "$content" ]] || return 1   # empty file reads as unreadable/partial

    printf '%s' "$content"
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_read <key> <ttl_seconds>
# Prints cached content and returns 0 on a current hit (see "CURRENTNESS").
# On a miss, prints nothing and returns a code that tells the caller WHY,
# so dashboard_snapshot_render can narrate at the right volume (see
# "NARRATION VOLUME" above):
#   1 -- missing, unreadable/partial, or without a manifest (real-problem
#        miss; normal volume)
#   2 -- present but not current: older than <ttl_seconds>, built before
#        the pane's previous gather, or built before a change to its
#        inputs (routine; debug volume)
# ---------------------------------------------------------------------------
dashboard_snapshot_read() {
    local key="$1" ttl="${2:-}" path
    [[ -n "$ttl" ]] || ttl="$(dashboard_snapshot_ttl_seconds)"
    path="$(dashboard_snapshot_path "$key")"
    _dashboard_snapshot_read_path "$path" "$ttl"
}

# _dashboard_snapshot_stage_for_renderer <snapshot path> <staging file> [renderer key]
# Stage the input manifest of [renderer key], else of the renderer script
# running this shell ($0; see "INPUT MANIFEST"): its declared set, or an
# empty one when $0 is no renderer script. Returns 1 when that renderer's
# set cannot be recorded.
_dashboard_snapshot_stage_for_renderer() {
    local path="$1" staging="$2" script="${3:-}"
    if [[ -z "$script" ]]; then
        script="${0##*/}"
        if [[ "$script" != *.sh ]]; then
            { : >| "$staging"; } 2>/dev/null
            return
        fi
    fi
    dashboard_snapshot_stage_inputs "$path" "$staging" "$script"
}

# ---------------------------------------------------------------------------
# dashboard_snapshot_render <key> <ttl_seconds> <label> [--inputs <renderer key>] -- <command...>
# See the module header for the full contract.
# ---------------------------------------------------------------------------
dashboard_snapshot_render() {
    local key="$1" ttl="$2" label="$3" inputs=""
    shift 3
    if [[ "${1:-}" == "--inputs" ]]; then
        inputs="${2:-}"
        shift 2
    fi
    [[ "${1:-}" == "--" ]] && shift

    local path
    path="$(dashboard_snapshot_path "$key")"

    # `cmd && rc=0 || rc=$?` rather than a bare `var=$(cmd); rc=$?`: every
    # real caller runs under `set -euo pipefail` (column-render.sh,
    # show-queues.sh, show-progress.sh), and a failing command-substitution
    # ASSIGNMENT aborts the calling script right there under `set -e` --
    # before the `rc=$?` line this miss-reason branch depends on ever runs.
    # The compound form always exits 0 for `set -e` purposes, matching this
    # function's own "a miss is handled here, never propagated" contract.
    local cached read_rc
    cached="$(_dashboard_snapshot_read_path "$path" "$ttl")" && read_rc=0 || read_rc=$?
    if [[ "$read_rc" -eq 0 ]]; then
        printf '%s\n' "$cached"
        return 0
    fi

    # Miss: narrate to stderr ONLY -- stdout stays byte-identical to the
    # pre-snapshot direct-render path (see "MISSING / PARTIAL / UNREADABLE
    # DEGRADE" above). Volume depends on the reason (see "NARRATION VOLUME"
    # above): a snapshot that is no longer current (read_rc 2) is the
    # design's normal case and is demoted to debug volume; a missing or
    # unreadable snapshot (read_rc 1) is narrated at normal volume.
    if [[ "$read_rc" -eq 2 ]]; then
        echo "[dashboard-snapshot-debug] ${label}: snapshot older than ${ttl}s or built before a change to its inputs -- rendering directly (routine expiry)" >&2
    else
        echo "[dashboard-snapshot] ${label}: no fresh snapshot (missing or unreadable) -- rendering directly" >&2
    fi

    # The build starts here: its input manifest is staged before the
    # command reads anything.
    local staging="${path}.inputs.${BASHPID}" recorded=1
    _dashboard_snapshot_stage_for_renderer "$path" "$staging" "$inputs" || recorded=0

    local output
    if ! output="$("$@")"; then
        [[ "$recorded" -eq 0 ]] || rm -f -- "$staging" 2>/dev/null
        return 1
    fi

    printf '%s\n' "$output"
    if [[ "$recorded" -eq 0 ]]; then
        # A snapshot whose inputs cannot be recorded could never be shown
        # current, so none is written; every twin renders directly.
        echo "[dashboard-snapshot] ${label}: the input set of ${inputs:-${0##*/}} could not be recorded (no declaration in lib/pane_inputs.sh, declared periodic, or not expandable) -- no snapshot written" >&2
        return 0
    fi
    if ! _dashboard_snapshot_write_path "$path" "$staging" <<<"$output" 2>/dev/null; then
        # A failed cache refresh is a real problem for this key's next
        # reader (it will miss again next tick even though this render
        # succeeded) -- normal volume, not demoted.
        echo "[dashboard-snapshot] ${label}: failed to write snapshot for twin readers" >&2
    fi
    return 0
}

# ---------------------------------------------------------------------------
# dashboard_data_snapshot_get <data.sh-path> [args...]
# Twin-parity wrapper for team/scripts/dashboard/data.sh -- the per-project
# scanner both show-queues.sh and show-progress.sh call. The overview
# window's per-project loop (show-multi.sh --mode queues|progress, one
# data.sh call per registered project) and a drill-N window's own
# queues/progress panes for that SAME project are twins: without sharing,
# each ticks its own independent `data.sh --project X` scan. This wrapper
# caches data.sh's full key=value stdout, keyed by its exact argv, so two
# callers invoking data.sh with identical arguments (same project, same
# --kanban-root) read one shared per-tick scan instead of each re-scanning
# tasks/ on its own.
# ---------------------------------------------------------------------------
dashboard_data_snapshot_get() {
    local data_sh="$1"
    shift
    local key="data.sh $*"
    local ttl
    ttl="$(dashboard_snapshot_ttl_seconds)"
    dashboard_snapshot_render "$key" "$ttl" "data.sh $*" -- "$data_sh" "$@"
}
