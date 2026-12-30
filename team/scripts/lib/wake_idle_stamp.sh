#!/usr/bin/env bash
# team/scripts/lib/wake_idle_stamp.sh
#
# The batch's side of the idle stamp: after a clean idle pass the batch
# writes <kanban_root>/locks/wake-idle-<agent>-<project>.stamp, and after
# any other pass it removes it. wake-batch.sh's pre-check reads the stamp to
# skip a project whose inputs have not changed since that pass
# (lib/wake_batch_precheck.sh names the path:
# wake_batch_precheck_idle_stamp_path).
#
# Stamp format
# ------------
#   modification time  WAKE_BATCH_START_EPOCH - 1: one second before the
#                      batch began (wake_common.sh takes the start before it
#                      reads any input), so a change made in the same second
#                      as the start, or at any time after it, is newer than
#                      the stamp (`-nt`).
#   line 1             the expiry, epoch seconds: the earlier of the start
#                      plus [wake] idle_full_pass_minutes
#                      (IDLE_FULL_PASS_MINUTES) x 60 and the earliest end of
#                      a time-bound hold-back the pass met -- a settle
#                      window or the deferred_max_age_days bound, as
#                      discovery reported it (lib/discovery_hold_ends.sh).
#                      From it on the stamp no longer stands.
#   lines 2..          one absolute path per line: every path of the input
#                      set that existed when the stamp was written, files
#                      and folders alike (a folder's own modification time
#                      shows a file added, removed, renamed or moved in with
#                      an old time). No path holds a newline: an input set
#                      that would is not stamped.
#   Written atomically: the content goes to a temporary file in locks/,
#   which is given the stamp's time and then renamed over the stamp. A
#   reader sees the old stamp, the new one, or none, never a partial file.
#   locks/ is outside every folder of the input set, so writing the stamp
#   changes the modification time of no input.
#
# Input set (paths that exist; P = the project root, K = the kanban root,
# G = the dev tree's git dir, C = its common dir -- G itself for a plain
# checkout, the main repository's git dir for a worktree checkout):
#   files    P/HALT, P/HALT-AFTER, P/DEFER-LOW-BUGS, P/release-state.md,
#            P/project.cfg (or the legacy P/PROJECT.cfg), P/operator-inbox.md;
#            every file under P/tasks/queues/; P/requirements/*.md,
#            P/bugs/*.md, every entry of P/priority/; K/HALT-AFTER,
#            K/DEFER-LOW-BUGS, K/kanban.cfg, K/projects.cfg, K/VERSION;
#            G/HEAD and C/packed-refs.
#   folders  P, P/tasks, every folder directly under P/tasks (each task
#            folder), P/tasks/queues and its subfolders, P/requirements,
#            P/bugs, P/priority, K, K/provider-pause, K/workflows and its
#            subfolders, C/refs/tags and C/refs/heads and their subfolders
#            (a branch or tag with a slash in its name, such as rc/v1.0.0,
#            lives in a subfolder).
#   The dev tree is the project's dev_tree_path (pp_resolve_dev_tree); G
#   is <dev tree>/.git when that is a folder, the path a `gitdir:` line in
#   a .git file names (a worktree checkout), or the dev tree itself when it
#   is a bare repository. A project with no dev tree, or none on disk, has
#   no git paths in its set; the stamp is still written. A configured dev
#   tree that is not on disk adds its nearest folder that is (its parent,
#   or the parent's parent, and so on), so putting the tree back ends the
#   skip at the next firing while a still-missing tree keeps it. When a dev tree
#   is configured but adds no git path, one more log line says so and
#   why; a project with none configured logs nothing more. The stage
#   runs no git: it reads only the .git and commondir files that locate the
#   git dir, and the pre-check compares only modification times. The
#   operator's stop file is not an input: a pass that meets it writes no
#   stamp.
#
# Clean idle pass
# ---------------
# A pass is clean -- the stamp is written -- only when all of these hold:
#   - the chain ran to its end (wake_idle_stamp_note_chain was reached) and
#     stopped on the empty-queue stop ("no more BACKLOG tasks ...");
#   - it dispatched nothing (TASKS_COMPLETED 0, discovery's own dispatch
#     included) and discovery produced no work;
#   - no idle-pass write and no discovery write was deferred for want of
#     the repo lock, the chain did not lose its repo lock, and the project
#     was not deferred on lock contention at any point in the batch;
#   - at the batch's end: no stop file, no global or project HALT, no
#     project HALT-AFTER (one at the kanban root is ignored, so it does not
#     count; it stays an input, so its arrival gets one full pass and its
#     warning), no provider usage-limit pause
#     in force for the active provider, and no open entry in the role's
#     queue by the gate's rule (queue_has_open_entry, wake_task_id_gate.sh:
#     a line that is not a well-formed done line, a malformed one included,
#     or a queue it cannot read, counts as open).
# A chain that ended early because the project cannot run -- its dev tree
# is missing (_check_project_dev_tree, wake_project.sh) -- is clean too,
# whatever its queue holds: nothing in the queue can move until an input
# changes.
# Discovery that stopped on an open RC or on a version ceiling is clean:
# both clear only through an input. So is a pass that held an item back
# under a settle window or a deferral rule: the hold-back shortens the
# expiry instead. A pass that met a hold-back whose end it cannot tell
# ("unknown" in its report), or whose report is missing or unreadable,
# writes no stamp. Every other pass removes the stamp.
#
# Hold-back report: wake_idle_stamp_begin_chain points
# DISCOVERY_HOLD_ENDS_FILE at an empty per-project file under the temp
# root, discovery appends to it during the chain, wake_idle_stamp_note_chain
# stops pointing at it, and wake_idle_stamp_finish reads and removes it.
# The file is outside every folder of the input set.
# Chain roles only (WAKE_BATCH_CHAIN_AGENTS, lib/wake_batch_precheck.sh);
# every other agent's batch writes and removes nothing. With
# idle_full_pass_minutes 0, or a value that is not a whole number, no stamp
# is written and an existing one is removed.
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines one array
# and the functions below and nothing else (and sources
# lib/wake_batch_precheck.sh, lib/wake_task_id_gate.sh and
# lib/git_dir_paths.sh, which finds the git dir, when their functions are
# not yet defined).
#
#   wake_idle_stamp_begin_chain <project>
#       Before a project's first-pass chain: forget any outcome recorded
#       for it, reset discovery's per-run signals, remove its stamp, so
#       a batch that ends abnormally leaves no stamp behind, and open the
#       project's hold-back report. Always 0.
#
#   wake_idle_stamp_note_chain <project> [<cannot_run_reason>]
#       At the end of run_project_chain, in its frame (bash dynamic
#       scoping: STOP_REASON, TASKS_COMPLETED, _project_lock_lost), record
#       whether the chain's own outcome was a clean idle pass, and stop
#       reporting hold-backs to the project's report. With
#       <cannot_run_reason>, the chain ended early because the project
#       cannot run: the pass is clean unless the lock was lost, and the
#       end-of-batch queue check is waived. Always 0.
#
#   wake_idle_stamp_finish <project>...
#       At the end of wake_common_run, in its frame (_CONTENDED_PROJECTS):
#       for each project, take its hold-back report, then write the stamp
#       after a clean idle pass and remove it otherwise, logging one line
#       per project (and a second after a written stamp a configured dev
#       tree contributed no git inputs to). Best-effort: a failure logs and
#       removes the stamp.
#       Always 0.
#
#   wake_idle_stamp_resolve_inputs <project>
#       Fill WAKE_IDLE_STAMP_INPUTS with the project's input set (above),
#       and WAKE_IDLE_STAMP_DEV_NOTE with why a configured dev tree added
#       no git path (empty when it added one or none is configured).
#       Return 1, setting
#       WAKE_IDLE_STAMP_INPUTS_ERROR, when a path holds a newline or the
#       project root cannot be resolved.
#
#   wake_idle_stamp_write <stamp> <start_epoch> <expiry_epoch>
#       Atomically write <stamp> from WAKE_IDLE_STAMP_INPUTS with time
#       <start_epoch> - 1. Return 1 (and leave no stamp) on any failure.
#
# Dependencies (defined by the caller before these functions run): AGENT,
# TEAM_ROOT, STOP_FILE, STOP_FILE_SOURCE and WAKE_BATCH_START_EPOCH
# (wake_entry.sh, wake_bootstrap.sh, wake_common.sh, config_loader.sh),
# log() (wake_bootstrap.sh), the pp_*
# path helpers (project_paths.sh), queue_has_open_entry
# (wake_task_id_gate.sh, sourced above when absent), pp_run_ops
# (pp_run_ops.sh), _disc_write_deferred (discovery.sh) when
# discovery is loaded, and PGAI_AGENT_KANBAN_TEMP_DIR or pgai_temp_dir
# (temp.sh) for the hold-back report.

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_WAKE_IDLE_STAMP_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_IDLE_STAMP_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_IDLE_STAMP_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_IDLE_STAMP_LIB_DIR}/path_builtins.sh"
path_dirname_into _WAKE_IDLE_STAMP_LIB_DIR "${BASH_SOURCE[0]}"
if ! declare -F wake_batch_precheck_idle_stamp_path >/dev/null 2>&1; then
    # shellcheck source=wake_batch_precheck.sh
    source "${_WAKE_IDLE_STAMP_LIB_DIR}/wake_batch_precheck.sh"
fi
# The open-entry rule is the gate's own (wake_task_state.sh loads it in a
# wake); loaded here when absent, so a missing rule never reads as "closed".
if ! declare -F queue_has_open_entry >/dev/null 2>&1; then
    # shellcheck source=wake_task_id_gate.sh
    source "${_WAKE_IDLE_STAMP_LIB_DIR}/wake_task_id_gate.sh"
fi
# The dev tree's git dir and common dir, found without running git.
if ! declare -F git_dir_paths_resolve >/dev/null 2>&1; then
    # shellcheck source=git_dir_paths.sh
    source "${_WAKE_IDLE_STAMP_LIB_DIR}/git_dir_paths.sh"
fi
unset _WAKE_IDLE_STAMP_LIB_DIR

# Per-project outcome of this batch's chain: "clean", or why it was not.
declare -gA WAKE_IDLE_STAMP_OUTCOME=()
# Per-project reason the chain ended early because the project cannot run;
# set only for such a chain, which is clean whatever its queue holds.
declare -gA WAKE_IDLE_STAMP_CANNOT_RUN=()
# Per-project hold-back report path; empty when it could not be opened.
declare -gA WAKE_IDLE_STAMP_HOLD_REPORT=()
DISCOVERY_HOLD_ENDS_FILE=""
declare -ga WAKE_IDLE_STAMP_INPUTS=()
WAKE_IDLE_STAMP_INPUTS_ERROR=""
WAKE_IDLE_STAMP_DEV_NOTE=""

# _wake_idle_stamp_minutes: echo [wake] idle_full_pass_minutes as a base-10
# whole number, or return 1 when it is 0 or not a whole number.
_wake_idle_stamp_minutes() {
    local minutes="${IDLE_FULL_PASS_MINUTES:-10}"
    [[ "$minutes" =~ ^[0-9]+$ ]] || return 1
    minutes=$(( 10#$minutes ))
    [[ "$minutes" -gt 0 ]] || return 1
    printf '%s\n' "$minutes"
}

# _wake_idle_stamp_path <project>: echo the stamp path for (AGENT, project).
_wake_idle_stamp_path() {
    wake_batch_precheck_idle_stamp_path "$TEAM_ROOT" "$AGENT" "$1"
    printf '%s\n' "$WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH"
}

# _wake_idle_stamp_remove <stamp> <project> [reason]: remove the stamp if it
# exists; with <reason>, log one line saying why no stamp stands.
_wake_idle_stamp_remove() {
    local stamp="$1" project="$2" reason="${3:-}"
    if [[ -e "$stamp" ]] && ! rm -f "$stamp" 2>/dev/null; then
        log "project ${project}: idle stamp ${stamp} could not be removed (best-effort, ignored)"
    fi
    [[ -z "$reason" ]] || log "project ${project}: no idle stamp: ${reason}"
    return 0
}

wake_idle_stamp_begin_chain() {
    local project="$1"
    wake_batch_precheck_is_chain_agent "${AGENT:-}" || return 0
    unset 'WAKE_IDLE_STAMP_OUTCOME[$project]' 'WAKE_IDLE_STAMP_CANNOT_RUN[$project]'
    # Discovery sets these only when it runs; a chain that runs none must
    # not read the previous project's values.
    DISCOVERY_LAST_STATUS=""
    _DISC_WRITE_PHASE=""
    _wake_idle_stamp_remove "$(_wake_idle_stamp_path "$project")" "$project"
    _wake_idle_stamp_open_hold_report "$project"
}

# _wake_idle_stamp_open_hold_report <project>: point DISCOVERY_HOLD_ENDS_FILE
# at a new empty report for <project> under the temp root and record its
# path; record an empty path when it cannot be created. With
# idle_full_pass_minutes 0 no report is opened.
_wake_idle_stamp_open_hold_report() {
    local project="$1" dir="${PGAI_AGENT_KANBAN_TEMP_DIR:-}" file
    DISCOVERY_HOLD_ENDS_FILE=""
    _wake_idle_stamp_minutes >/dev/null || return 0
    if [[ -z "$dir" ]] && declare -F pgai_temp_dir >/dev/null 2>&1; then
        dir="$(pgai_temp_dir 2>/dev/null)" || dir=""
    fi
    file="${dir%/}/wake-idle-holds-${AGENT}-${project}.$$"
    if [[ -n "$dir" ]] && { : > "$file"; } 2>/dev/null; then
        DISCOVERY_HOLD_ENDS_FILE="$file"
        WAKE_IDLE_STAMP_HOLD_REPORT["$project"]="$file"
    else
        WAKE_IDLE_STAMP_HOLD_REPORT["$project"]=""
    fi
    return 0
}

# _wake_idle_stamp_take_hold_report <project>: read and remove <project>'s
# hold-back report. Set _WIS_HOLD_END to the earliest end it names and
# _WIS_HOLD_WHAT to that hold-back (both empty when it names none, or no
# report was opened for <project>). Return 1, setting _WIS_HOLD_ERROR, when
# the report could not be opened or read, or names an end that is not a
# whole number of epoch seconds.
_wake_idle_stamp_take_hold_report() {
    local project="$1" file line end what
    local -a lines=()
    _WIS_HOLD_END="" _WIS_HOLD_WHAT="" _WIS_HOLD_ERROR=""
    [[ -n "${WAKE_IDLE_STAMP_HOLD_REPORT[$project]+set}" ]] || return 0
    file="${WAKE_IDLE_STAMP_HOLD_REPORT[$project]}"
    unset 'WAKE_IDLE_STAMP_HOLD_REPORT[$project]'
    if [[ -z "$file" ]]; then
        _WIS_HOLD_ERROR="the pass's hold-back report could not be created under the temp root"
        return 1
    fi
    if [[ ! -f "$file" ]] || ! mapfile -t lines < "$file" 2>/dev/null; then
        _WIS_HOLD_ERROR="the pass's hold-back report ${file} could not be read"
        rm -f "$file" 2>/dev/null || true
        return 1
    fi
    rm -f "$file" 2>/dev/null || true
    for line in ${lines[@]+"${lines[@]}"}; do
        [[ -n "$line" ]] || continue
        end="${line%%$'\t'*}"
        what="${line#*$'\t'}"
        if [[ ! "$end" =~ ^[0-9]+$ ]]; then
            _WIS_HOLD_ERROR="the pass held back ${what} and cannot tell when that hold-back ends"
            return 1
        fi
        end=$(( 10#$end ))
        if [[ -z "$_WIS_HOLD_END" ]] || (( end < _WIS_HOLD_END )); then
            _WIS_HOLD_END="$end"
            _WIS_HOLD_WHAT="$what"
        fi
    done
    return 0
}

wake_idle_stamp_note_chain() {
    local project="$1" cannot_run="${2:-}" outcome="clean"
    wake_batch_precheck_is_chain_agent "${AGENT:-}" || return 0
    unset 'WAKE_IDLE_STAMP_CANNOT_RUN[$project]'
    if [[ "${_project_lock_lost:-false}" == "true" ]]; then
        outcome="the chain lost its repo lock"
    elif [[ -n "$cannot_run" ]]; then
        # Before anything ran: the other signals may be a previous chain's.
        WAKE_IDLE_STAMP_CANNOT_RUN["$project"]="$cannot_run"
    elif [[ "${TASKS_COMPLETED:-0}" != "0" ]]; then
        outcome="the pass dispatched ${TASKS_COMPLETED} task(s)"
    elif [[ "${STOP_REASON:-}" != *"no more BACKLOG tasks"* ]]; then
        outcome="the chain stopped on: ${STOP_REASON:-no stop reason}"
    elif [[ "${DISCOVERY_LAST_STATUS:-}" == "produced_work" ]]; then
        outcome="discovery produced work"
    elif [[ "${_WD_QUEUE_WRITES_DEFERRED:-false}" == "true" ]]; then
        outcome="an idle-pass write was deferred for want of the repo lock"
    elif declare -F _disc_write_deferred >/dev/null 2>&1 && _disc_write_deferred; then
        outcome="a discovery write was deferred for want of the repo lock"
    fi
    WAKE_IDLE_STAMP_OUTCOME["$project"]="$outcome"
    # A later chain in this batch (a contention retry) reports to no one.
    DISCOVERY_HOLD_ENDS_FILE=""
    return 0
}

# _wake_idle_stamp_provider_paused: return 0 when a usage-limit pause is in
# force for the active provider. No marker file: not paused, no program
# started. With one, the pause module decides; it removes a marker whose
# pause has ended, which changes provider-pause/ and so starts the next
# firing's batch, as a pause ending should.
_wake_idle_stamp_provider_paused() {
    local provider="${ACTIVE_PROVIDER:-claude}" out="" rc=0
    [[ -e "${TEAM_ROOT}/provider-pause/${provider}.pause" ]] || return 1
    out="$(pp_run_ops pgai_agent_kanban.lib.provider_pause check "$TEAM_ROOT" "$provider" 2>/dev/null)" || rc=$?
    [[ "$rc" -eq 3 && $'\n'"$out"$'\n' == *$'\nstate=paused\n'* ]]
}

# _wake_idle_stamp_add <path>...: append each existing path, without a
# trailing slash, to WAKE_IDLE_STAMP_INPUTS once; return 1 at the first one
# holding a newline.
_wake_idle_stamp_add() {
    local path
    for path in "$@"; do
        if [[ "$path" == *$'\n'* ]]; then
            WAKE_IDLE_STAMP_INPUTS_ERROR="an input path holds a newline: ${path%%$'\n'*}..."
            return 1
        fi
        [[ "$path" == */ && "$path" != / ]] && path="${path%/}"
        [[ -e "$path" && -z "${_WIS_SEEN[$path]+set}" ]] || continue
        _WIS_SEEN["$path"]=1
        WAKE_IDLE_STAMP_INPUTS+=("$path")
    done
    return 0
}

wake_idle_stamp_resolve_inputs() {
    local project="$1" root tasks queues dev rc=0 count
    WAKE_IDLE_STAMP_INPUTS=()
    WAKE_IDLE_STAMP_INPUTS_ERROR=""
    WAKE_IDLE_STAMP_DEV_NOTE=""
    local -A _WIS_SEEN=()
    if ! root="$(pp_project_root "$project" 2>/dev/null)" || [[ -z "$root" ]]; then
        WAKE_IDLE_STAMP_INPUTS_ERROR="the project root could not be resolved"
        return 1
    fi
    tasks="$(pp_tasks_dir "$project" 2>/dev/null)" || tasks="${root}/tasks"
    queues="${tasks}/queues"
    local restore
    # shopt -p exits non-zero when an option is off; its output is all we need.
    restore="$(shopt -p nullglob globstar dotglob)" || true
    shopt -s nullglob globstar
    shopt -u dotglob
    {
        _wake_idle_stamp_add "$root" "${root}/HALT" "${root}/HALT-AFTER" "${root}/DEFER-LOW-BUGS" \
            "${root}/release-state.md" "${root}/project.cfg" "${root}/PROJECT.cfg" "${root}/operator-inbox.md" \
            "$tasks" "$queues" "$queues"/** \
            "${root}/requirements" "${root}/requirements"/*.md "${root}/bugs" "${root}/bugs"/*.md \
            "${root}/priority" "${root}/priority"/* \
            "$TEAM_ROOT" "${TEAM_ROOT}/HALT-AFTER" "${TEAM_ROOT}/DEFER-LOW-BUGS" "${TEAM_ROOT}/kanban.cfg" \
            "${TEAM_ROOT}/projects.cfg" "${TEAM_ROOT}/VERSION" "${TEAM_ROOT}/provider-pause" \
            "${TEAM_ROOT}/workflows" || rc=1
        # Every task folder, then the workflow folder's subfolders.
        [[ "$rc" -eq 0 ]] && _wake_idle_stamp_add "$tasks"/*/ "${TEAM_ROOT}/workflows"/**/ || rc=1
    }
    eval "$restore"
    [[ "$rc" -eq 0 ]] || return 1
    # Last, the dev tree's git paths.
    count=${#WAKE_IDLE_STAMP_INPUTS[@]}
    dev="$(pp_resolve_dev_tree "$project" 2>/dev/null)" || dev=""
    # A project with no dev tree configured has none to miss: no note.
    [[ -n "$dev" ]] || return 0
    if [[ ! -d "$dev" ]]; then
        WAKE_IDLE_STAMP_DEV_NOTE="the dev tree ${dev} is not on disk"
        # Its nearest folder on disk stands in: creating, cloning or
        # mounting the tree changes that folder's time, so the next firing's
        # pre-check sees the tree come back.
        local parent="$dev"
        while [[ "$parent" == /?* ]]; do
            parent="${parent%/*}"
            [[ -n "$parent" ]] || parent=/
            [[ -d "$parent" ]] && break
        done
        if [[ "$parent" == /* && -d "$parent" ]]; then
            _wake_idle_stamp_add "$parent" || return 1
            WAKE_IDLE_STAMP_DEV_NOTE+="; its nearest folder on disk, ${parent}, is an input instead"
        fi
    elif ! git_dir_paths_resolve "$dev"; then
        WAKE_IDLE_STAMP_DEV_NOTE="the dev tree ${dev} holds no git dir"
    else
        # The ref folders and every folder below them: git rewrites a ref in
        # its own folder, so a commit on rc/v1.0.0 changes only refs/heads/rc.
        local refs="${GIT_DIR_PATHS_COMMON_DIR}/refs"
        restore="$(shopt -p nullglob globstar dotglob)" || true
        shopt -s nullglob globstar
        shopt -u dotglob
        _wake_idle_stamp_add "${GIT_DIR_PATHS_GIT_DIR}/HEAD" "${GIT_DIR_PATHS_COMMON_DIR}/packed-refs" \
            "${refs}/tags" "${refs}/heads" "${refs}/tags"/**/ "${refs}/heads"/**/ || rc=1
        eval "$restore"
        [[ "$rc" -eq 0 ]] || return 1
        [[ ${#WAKE_IDLE_STAMP_INPUTS[@]} -gt "$count" ]] \
            || WAKE_IDLE_STAMP_DEV_NOTE="the git dir of ${dev} holds no HEAD, packed-refs or ref folder"
    fi
    return 0
}

wake_idle_stamp_write() {
    local stamp="$1" start="$2" expiry="$3"
    local dir="${stamp%/*}"
    local tmp="${dir}/.${stamp##*/}.$$.tmp"
    [[ ${#WAKE_IDLE_STAMP_INPUTS[@]} -gt 0 ]] || return 1
    if [[ -d "$dir" ]] || mkdir -p "$dir" 2>/dev/null; then
        if { printf '%s\n' "$expiry" "${WAKE_IDLE_STAMP_INPUTS[@]}" > "$tmp"; } 2>/dev/null \
            && touch -d "@$(( start - 1 ))" "$tmp" 2>/dev/null \
            && mv -f "$tmp" "$stamp" 2>/dev/null; then
            return 0
        fi
    fi
    rm -f "$tmp" "$stamp" 2>/dev/null || true
    return 1
}

# _wake_idle_stamp_unclean_reason <project>: echo why the batch's end state
# rules out a stamp for <project>, or nothing when it does not.
_wake_idle_stamp_unclean_reason() {
    local project="$1" root contended
    for contended in ${_CONTENDED_PROJECTS[@]+"${_CONTENDED_PROJECTS[@]}"}; do
        if [[ "$contended" == "$project" ]]; then
            echo "the project was deferred on repo-lock contention this firing"
            return 0
        fi
    done
    if [[ -z "${WAKE_IDLE_STAMP_OUTCOME[$project]+set}" ]]; then
        echo "the project's chain did not run to its end this firing"
        return 0
    fi
    if [[ "${WAKE_IDLE_STAMP_OUTCOME[$project]}" != "clean" ]]; then
        echo "${WAKE_IDLE_STAMP_OUTCOME[$project]}"
        return 0
    fi
    if wake_stop_file_present; then
        echo "the stop file ${WAKE_STOP_FILE_SEEN} is present"
        return 0
    fi
    root="$(pp_project_root "$project" 2>/dev/null)" || root=""
    if [[ -f "${TEAM_ROOT}/HALT" ]]; then
        echo "HALT present at ${TEAM_ROOT}/HALT"
    elif [[ -n "$root" && -f "${root}/HALT" ]]; then
        echo "HALT present at ${root}/HALT"
    elif [[ -n "$root" && -e "${root}/HALT-AFTER" ]]; then
        echo "HALT-AFTER pending at ${root}/HALT-AFTER"
    elif _wake_idle_stamp_provider_paused; then
        echo "provider ${ACTIVE_PROVIDER:-claude} is paused at its usage limit"
    elif [[ -z "${WAKE_IDLE_STAMP_CANNOT_RUN[$project]:-}" ]] \
        && queue_has_open_entry "$(pp_queue_path "$project" "$AGENT" 2>/dev/null)"; then
        echo "the ${AGENT} queue holds an open entry"
    fi
    return 0
}

wake_idle_stamp_finish() {
    local project stamp minutes reason start expiry holds_read bound why
    wake_batch_precheck_is_chain_agent "${AGENT:-}" || return 0
    DISCOVERY_HOLD_ENDS_FILE=""
    for project in "$@"; do
        [[ -n "$project" ]] || continue
        stamp="$(_wake_idle_stamp_path "$project")"
        holds_read=true
        _wake_idle_stamp_take_hold_report "$project" || holds_read=false
        if ! minutes="$(_wake_idle_stamp_minutes)"; then
            _wake_idle_stamp_remove "$stamp" "$project"
            continue
        fi
        reason="$(_wake_idle_stamp_unclean_reason "$project")"
        if [[ -n "$reason" ]]; then
            _wake_idle_stamp_remove "$stamp" "$project" "$reason"
            continue
        fi
        if [[ "$holds_read" != "true" ]]; then
            _wake_idle_stamp_remove "$stamp" "$project" "$_WIS_HOLD_ERROR"
            continue
        fi
        if ! wake_idle_stamp_resolve_inputs "$project"; then
            _wake_idle_stamp_remove "$stamp" "$project" "$WAKE_IDLE_STAMP_INPUTS_ERROR"
            continue
        fi
        start="${WAKE_BATCH_START_EPOCH:-}"
        if [[ ! "$start" =~ ^[0-9]+$ ]]; then
            _wake_idle_stamp_remove "$stamp" "$project" "the batch start time is unknown"
            continue
        fi
        expiry=$(( start + minutes * 60 ))
        bound=""
        if [[ -n "$_WIS_HOLD_END" ]] && (( _WIS_HOLD_END < expiry )); then
            expiry="$_WIS_HOLD_END"
            bound=", the end of ${_WIS_HOLD_WHAT}"
        fi
        if wake_idle_stamp_write "$stamp" "$start" "$expiry"; then
            why="${WAKE_IDLE_STAMP_CANNOT_RUN[$project]:-}"
            log "project ${project}: idle stamp written at ${stamp} (clean idle pass${why:+ -- ${why}}; expires at ${expiry}${bound}, ${#WAKE_IDLE_STAMP_INPUTS[@]} input paths)"
            [[ -z "$WAKE_IDLE_STAMP_DEV_NOTE" ]] \
                || log "project ${project}: the dev tree contributed no git inputs to the idle stamp (${WAKE_IDLE_STAMP_DEV_NOTE})"
        else
            log "project ${project}: no idle stamp: ${stamp} could not be written (best-effort, ignored; the next firing runs a full pass)"
        fi
    done
    return 0
}
