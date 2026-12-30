#!/usr/bin/env bash
# team/scripts/lib/temp_purge.sh
# The temp purge's sweep of the framework temp root (PGAI_AGENT_KANBAN_TEMP_DIR),
# shared by cleanup.sh's Step 6 and --temp-only.
#
# What each entry's fate is comes from the planner,
# pgai_agent_kanban.cleanup.temp_plan (one Python process per directory),
# which judges every entry by the temp name list
# (pgai_agent_kanban/lib/temp_names.py): its class, its age rule, the task
# state of a worktree, a detached job's liveness, agent scratch's
# [cleanup] scratch_max_days, and the operator stop file. This file probes
# the locks, runs the planner and carries out its "remove" lines through
# temp_purge_remove, whose process scan stops what runs in a directory
# before it goes.
#
# The sweep (temp_purge_sweep):
#   - First, the private tmux servers killed test runs left running are
#     ended (temp_purge_end_tmux_servers): a server on a socket named
#     pgai-test-<pid>-<hex> whose <pid> is no live process, looked for in
#     the user's tmux directory ($TMUX_TMPDIR/tmux-<uid>, /tmp when
#     TMUX_TMPDIR is unset) and in each per-test tmux directory
#     (tmx-*/tmux-<uid> under the framework fallback temp root
#     FALLBACK_TEMP_ROOT, or under PGAI_TEST_TMUX_ROOT when set), is ended (tmux kill-server) and its
#     socket removed once it is older than the purge's age rule -- the temp
#     name list's default, one day. A server's age is the age of its socket
#     file's modification time, which tmux sets when the server starts and
#     leaves alone while it runs. A younger leftover, a server whose <pid>
#     is a live process, and every server on a socket under any other name
#     are kept. Each server ended (or, under dry-run, that would be) or
#     kept for its age is logged by name. This step runs whatever lock is
#     held -- a running wake's test servers carry live pids, and the locks
#     guard folders only -- and its failure is a WARNING line that changes
#     neither the sweep nor the run's exit status.
#   - For each project registered in projects.cfg, its subtree (PP_TEMP_DIR,
#     default <temp root>/projects/<name>, or <name>@<hash> when another
#     install's project of the same name owns that folder; with a
#     project.cfg temp_dir, the default folder too when it exists) is
#     planned with --scope project
#     against that project's own tasks dir -- unless the project's chain
#     lock (pp_repo_lock_path) is held at that moment, which skips that
#     subtree alone. A folder several projects use (one's temp_dir naming
#     another's folder) is swept once, for the first, against the tasks
#     dir of each of them, and skipped while the chain lock of any of them
#     is held. The lock is probed with a non-blocking flock that is
#     released at once: the purge never holds a chain lock while it sweeps,
#     and never releases or takes over one another process holds.
#   - The install-wide entries (every other top-level entry of the temp
#     root) are planned with --scope install, every registered subtree
#     excluded, only when no lock under <kanban root>/locks/ is held at
#     that instant; otherwise they are skipped. Their worktrees/ entries --
#     every project's, when [paths] worktree_base is shared -- are judged
#     against every registered project's tasks dir (a worktrees/<project>/
#     folder against that project's alone).
#   - The lock is probed again before each removal, and once more just
#     before rm -rf, after any process in the folder has been stopped: a
#     lock taken after the plan was made (a wake that started meanwhile)
#     keeps that entry and every later one of the plan, the log says the
#     lock is held, and the summary names the sweep as stopped. A folder
#     several projects use is guarded by every lock under locks/.
#   - TEMP_PURGE_SUMMARY is set to one line: items removed, each skipped
#     subtree with the op its lock holder recorded, whether the
#     install-wide entries were swept or skipped, and how many leftover
#     tmux servers were ended.
#   - The install-wide outcome is counted (temp_purge_record_skip_streak,
#     pgai_agent_kanban.cleanup.skip_streak): seven skips in a row, across
#     cleanup.sh and cleanup_logs.sh runs, write one operator inbox entry
#     to the project whose lock was held last, not repeated while the
#     streak lasts; a swept run ends the streak. A dry run leaves the
#     streak as it was, and so does a skipped retry (below): only
#     scheduled runs count. Nothing waits on the entry, and neither it nor
#     a failure to write it changes the sweep or the run's exit status.
#   - While the streak record exists, the end of each wake retries the
#     sweep (temp_purge_retry_after_wake, called by wake_common_run once
#     every chain lock is given back): when no lock under locks/ is held,
#     it runs cleanup.sh --temp-only with PGAI_TEMP_PURGE_RETRY=true, the
#     same sweep with every rule above. A wake that finds no record tests
#     that one file and does nothing more.
#
# Consumers set these before calling (cleanup.sh does):
#   DRY_RUN            -- "true" / "false"
#   TEAM_ROOT          -- absolute path to the kanban root (lock paths, kanban.cfg)
#   TEMP_ITEMS_PURGED  -- a counter the sweep increments per entry removed
#   log, log_action    -- the caller's logging functions
# and may set:
#   PGAI_TASKS_DIR                  -- a tasks dir the install-wide worktrees/
#                                      entries are judged against, besides
#                                      every registered project's
#   PGAI_CLEANUP_SCRATCH_MAX_DAYS   -- agent scratch's age rule in days
#                                      (default 7; 0 keeps scratch)
#   KILL_GRACE_SECONDS              -- temp_purge_remove's SIGTERM grace
#   PGAI_TEMP_PURGE_RETRY           -- "true" in a retry from the end of a
#                                      wake: a skip is not counted in the
#                                      streak (a sweep still ends it)
#
# Public functions:
#   temp_purge_sweep
#       The whole sweep described above. Always returns 0; a failed plan
#       removes nothing in its directory and is named in the summary.
#
#   temp_purge_end_tmux_servers
#       End the leftover pgai-test-* tmux servers older than the age rule
#       (see above), log each by name, and set TEMP_PURGE_TMUX_SUMMARY.
#       Always returns 0.
#
#   temp_purge_execute_plan <dir> <label> <planner argument>...
#       Plan <dir> (temp_plan --dir <dir> <planner argument>...) and carry
#       the plan out: each "remove" line through temp_purge_remove, each
#       "keep" line logged. Returns 1, removing nothing, when the planner
#       fails; 2 when the caller's _TEMP_PURGE_LOCK was taken part-way, the
#       rest of the plan kept; 0 otherwise.
#
#   temp_purge_lock_held <lock_file>
#       True when <lock_file> exists and another process holds a flock on
#       it (a non-blocking probe, released at once; a missing file is free
#       and is never created).
#
#   temp_purge_first_held_lock [lock_dir]
#       Print the first held *.lock directly in lock_dir (default
#       $TEAM_ROOT/locks) and return 0; return 1, printing nothing, when
#       none is held or lock_dir is absent.
#
#   temp_purge_lock_op <lock_file>
#       The op its holder recorded in the lock's provenance, or
#       "unknown (no provenance recorded)".
#
#   temp_purge_check_wake_locks [lock_dir]
#       Return 1, printing "temp purge: wake lock held: <path> -- aborting
#       temp purge", when a lock under lock_dir is held; 0 otherwise.
#
#   temp_purge_stop_file
#       The operator stop file the wake checks (config_wake_stop_file:
#       STOP_FILE, else [wake] stop_file in $TEAM_ROOT/kanban.cfg, else
#       <kanban root>/STOP), as a normalized absolute path; empty when
#       the configured value is blank. Resolved once per process.
#
#   temp_purge_scan_root <dir>
#       "each" when some process runs with its working directory inside
#       <dir>, else "none": one scan per directory, so temp_purge_remove
#       scans an entry only when something is rooted under the swept
#       directory.
#
#   temp_purge_record_skip_streak skipped <lock_file> | swept
#       Count one install-wide outcome in the skip streak (see above) and
#       log what the counter says. Nothing under DRY_RUN=true, and no skip
#       under PGAI_TEMP_PURGE_RETRY=true. Always returns 0.
#
#   temp_purge_retry_after_wake
#       From the end of a wake, with the streak record present: run the
#       sweep a scheduled cleanup skipped (see above) when no lock under
#       $TEAM_ROOT/locks is held, logging its output; otherwise log the
#       held lock. Always returns 0.
#
#   temp_purge_remove <path>
#       Remove one entry the plan chose. A directory is removed only after
#       every process whose working directory is inside it has been stopped
#       (SIGTERM, then SIGKILL after KILL_GRACE_SECONDS, default 30), each one
#       logged with its pid and command. A process attached to a terminal
#       (an operator's shell) is never signalled: the directory is kept and
#       the log says why. In dry-run mode it logs what it would stop and
#       removes nothing. Returns 0 when the entry is removed (or would be),
#       1 when it is kept, 2 when it is kept because the caller's
#       _TEMP_PURGE_LOCK is held.
#
# Dependencies: pp_run_ops (pp_run_ops.sh) for the planner, the process
# scan (pgai_agent_kanban.lib.process_reap) and the leftover tmux servers
# (pgai_agent_kanban.testing.tmux_sockets); config_loader.sh
# (config_wake_stop_file); lock_provenance.sh (pgai_lock_read_provenance,
# pgai_lock_field), each loaded from beside this file unless the caller
# already defines it; and, for temp_purge_sweep, the caller's
# project_paths.sh (pp_load_config, pp_tasks_dir, pp_repo_lock_path),
# projects.sh (projects_cfg_list) and temp.sh (pgai_temp_dir).
#
# Include guard: safe to source multiple times.
[[ -n "${_PGAI_TEMP_PURGE_SH_LOADED:-}" ]] && return 0
_PGAI_TEMP_PURGE_SH_LOADED=1

# shellcheck source=pp_run_ops.sh
declare -F pp_run_ops >/dev/null || source "$(dirname "${BASH_SOURCE[0]}")/pp_run_ops.sh"
# shellcheck source=config_loader.sh
declare -F config_wake_stop_file >/dev/null || source "$(dirname "${BASH_SOURCE[0]}")/config_loader.sh"
# shellcheck source=lock_provenance.sh
declare -F pgai_lock_field >/dev/null || source "$(dirname "${BASH_SOURCE[0]}")/lock_provenance.sh"

# ---------------------------------------------------------------------------
# temp_purge_lock_held <lock_file>
#
# True (0) when <lock_file> exists and a non-blocking flock on it fails,
# i.e. another process holds it. The probe's own flock, when it gets one,
# is released as soon as `true` exits. A missing file is free (1) and is
# never created.
# ---------------------------------------------------------------------------
temp_purge_lock_held() {
    local _lh_file="$1"
    [[ -e "$_lh_file" ]] || return 1
    if flock -n "$_lh_file" true 2>/dev/null; then
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# temp_purge_first_held_lock [lock_dir]
#
# Print the first *.lock directly in <lock_dir> (default $TEAM_ROOT/locks)
# that another process holds, and return 0. Return 1, printing nothing,
# when none is held or <lock_dir> does not exist.
# ---------------------------------------------------------------------------
temp_purge_first_held_lock() {
    local _fh_dir="${1:-${TEAM_ROOT:-}/locks}" _fh_file
    [[ -d "$_fh_dir" ]] || return 1
    for _fh_file in "${_fh_dir}"/*.lock; do
        [[ -e "$_fh_file" ]] || continue
        if temp_purge_lock_held "$_fh_file"; then
            printf '%s\n' "$_fh_file"
            return 0
        fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# temp_purge_lock_op <lock_file>
#
# Print the op the lock's holder recorded (its provenance op= line), or
# "unknown (no provenance recorded)" when the record names none.
# ---------------------------------------------------------------------------
temp_purge_lock_op() {
    local _lo_op
    _lo_op="$(pgai_lock_field "$(pgai_lock_read_provenance "$1")" op)"
    printf '%s\n' "${_lo_op:-unknown (no provenance recorded)}"
}

# ---------------------------------------------------------------------------
# temp_purge_check_wake_locks [lock_dir]
#
# Test whether any wake lock file in <lock_dir> (default: $TEAM_ROOT/locks)
# is currently held by an active flock.
#
# Returns:
#   0  -- no held locks found; purge may proceed
#   1  -- at least one held lock found; purge should abort
#
# When a held lock is found, prints a warning line of the form:
#   "temp purge: wake lock held: <path> — aborting temp purge"
#
# When lock_dir does not exist or contains no *.lock files, returns 0 silently.
# ---------------------------------------------------------------------------
temp_purge_check_wake_locks() {
    local _cw_held
    if _cw_held="$(temp_purge_first_held_lock "${1:-${TEAM_ROOT:-}/locks}")"; then
        echo "temp purge: wake lock held: $_cw_held — aborting temp purge"
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _temp_purge_lock_now
#
# Re-probe the lock guarding the sweep in progress: the caller's
# _TEMP_PURGE_LOCK names a project's chain lock file, or a lock directory
# whose every *.lock is probed (the install-wide sweep's <kanban root>/locks).
# Prints the held lock and returns 0 when one is held now; returns 1,
# printing nothing, when none is or _TEMP_PURGE_LOCK is unset or empty.
# Never waits: each probe is temp_purge_lock_held's non-blocking flock.
# ---------------------------------------------------------------------------
_temp_purge_lock_now() {
    local _ln_lock="${_TEMP_PURGE_LOCK:-}"
    [[ -n "$_ln_lock" ]] || return 1
    if [[ -d "$_ln_lock" ]]; then
        temp_purge_first_held_lock "$_ln_lock"
        return
    fi
    temp_purge_lock_held "$_ln_lock" || return 1
    printf '%s\n' "$_ln_lock"
}

# ---------------------------------------------------------------------------
# _temp_purge_keep_for_lock <path> <held lock>
#
# Log that <path> is kept because <held lock> is held, naming the op its
# holder recorded.
# ---------------------------------------------------------------------------
_temp_purge_keep_for_lock() {
    log "temp purge: keeping $1: the lock $2 is held (op=$(temp_purge_lock_op "$2")), taken after the plan was made; the next cleanup run sweeps it"
}

# ---------------------------------------------------------------------------
# temp_purge_remove <path>
#
# Remove <path> (rm -rf), first stopping every process whose working
# directory is <path> or inside it, so nothing keeps running from a deleted
# directory. Only processes rooted there are scanned
# (pgai_agent_kanban.lib.process_reap --cwd-under, which never signals this
# process or its ancestors); one rooted there that has a controlling
# terminal -- an operator's shell -- is never signalled, nor is this
# cleanup or a process that started it, and in either case the entry is
# kept with a log line naming it. Each stopped process is logged with its
# pid, outcome and command before the removal line.
#
# When the caller sets _TEMP_PURGE_LOCK (see _temp_purge_lock_now), the
# lock is probed before the process scan and again before rm -rf; held,
# <path> is kept and the log names the lock and its holder's op.
#
# Uses the caller's DRY_RUN and log. Returns 0 when <path> is removed (or,
# in dry-run mode, would be), 1 when it is kept, 2 when it is kept because
# the lock is held, the held lock then stored in _TEMP_PURGE_LOCK_HELD.
# ---------------------------------------------------------------------------
temp_purge_remove() {
    local _path="$1" _held
    local _grace="${KILL_GRACE_SECONDS:-30}"
    [[ "$_grace" =~ ^[0-9]+$ ]] || _grace=30
    if _held="$(_temp_purge_lock_now)"; then
        _temp_purge_keep_for_lock "$_path" "$_held"
        _TEMP_PURGE_LOCK_HELD="$_held"
        return 2
    fi
    if [[ -d "$_path" && ! -L "$_path" && "${_TEMP_PURGE_SCAN:-each}" != "none" ]]; then
        local -a _reap_args=(--cwd-under "$_path" --grace "$_grace" --skip-terminals)
        [[ "$DRY_RUN" == "true" ]] && _reap_args+=(--dry-run)
        local _reap_out _reap_rc=0 _reap_line
        _reap_out="$(pp_run_ops pgai_agent_kanban.lib.process_reap "${_reap_args[@]}" 2>&1)" || _reap_rc=$?
        while IFS= read -r _reap_line; do
            [[ -n "$_reap_line" ]] || continue
            if [[ "$_reap_line" != pid=* ]]; then
                log "temp purge: process scan of $_path: $_reap_line"
            elif [[ "$DRY_RUN" == "true" ]]; then
                log "[DRY-RUN] temp purge: would stop a process running in $_path: $_reap_line"
            else
                log "temp purge: stopped a process running in $_path before removing it: $_reap_line"
            fi
        done <<< "$_reap_out"
        if [[ $_reap_rc -eq 3 ]]; then
            log "temp purge: keeping $_path: a process running in it was left running (outcome=kept: attached to a terminal, or this cleanup or a process that started it works in it; outcome=survived: in kernel teardown); remove it once that process has exited or moved out"
            return 1
        elif [[ $_reap_rc -ne 0 ]]; then
            log "temp purge: keeping $_path: the scan for processes running in it failed (exit ${_reap_rc})"
            return 1
        fi
        # Stopping a process can take the whole grace: probe the lock again.
        if _held="$(_temp_purge_lock_now)"; then
            _temp_purge_keep_for_lock "$_path" "$_held"
            _TEMP_PURGE_LOCK_HELD="$_held"
            return 2
        fi
    fi
    if [[ "$DRY_RUN" == "false" ]]; then
        rm -rf "$_path"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# temp_purge_scan_root <dir>
#
# One process scan for a whole sweep: echoes "each" when some process has
# its working directory inside <dir> (so temp_purge_remove must scan each
# entry it removes), "none" when no process does. A sweep keeps the answer
# in a local _TEMP_PURGE_SCAN, which temp_purge_remove reads; unset, every
# entry is scanned. A scan that fails answers "each".
# ---------------------------------------------------------------------------
temp_purge_scan_root() {
    local _dir="$1" _out _rc=0
    [[ -d "$_dir" ]] || { echo "none"; return 0; }
    _out="$(pp_run_ops pgai_agent_kanban.lib.process_reap --cwd-under "$_dir" --dry-run 2>/dev/null)" || _rc=$?
    if [[ $_rc -eq 0 && -z "$_out" ]]; then
        echo "none"
    else
        echo "each"
    fi
}

# ---------------------------------------------------------------------------
# _TEMP_PURGE_STOP_FILE — temp_purge_stop_file's answer, resolved on first
# use; _TEMP_PURGE_STOP_FILE_RESOLVED says whether it has been.
# ---------------------------------------------------------------------------
_TEMP_PURGE_STOP_FILE=""
_TEMP_PURGE_STOP_FILE_RESOLVED=""

# ---------------------------------------------------------------------------
# temp_purge_stop_file
#
# Prints the operator stop file the wake checks, as config_wake_stop_file
# resolves it for ${TEAM_ROOT}/kanban.cfg (STOP_FILE, else [wake]
# stop_file, else <kanban root>/STOP), normalized lexically (no
# symlink resolution) so it compares against the swept paths. Prints an
# empty line when the configured value is blank. Resolved once per process.
# ---------------------------------------------------------------------------
temp_purge_stop_file() {
    if [[ -z "$_TEMP_PURGE_STOP_FILE_RESOLVED" ]]; then
        local _sf_cfg="" _sf_path=""
        [[ -n "${TEAM_ROOT:-}" ]] && _sf_cfg="${TEAM_ROOT}/kanban.cfg"
        _sf_path="$(config_wake_stop_file "$_sf_cfg" 2>/dev/null)" || _sf_path=""
        if [[ -n "$_sf_path" ]]; then
            _sf_path="$(realpath -ms -- "$_sf_path" 2>/dev/null)" || _sf_path=""
        fi
        _TEMP_PURGE_STOP_FILE="$_sf_path"
        _TEMP_PURGE_STOP_FILE_RESOLVED=1
    fi
    printf '%s\n' "$_TEMP_PURGE_STOP_FILE"
}

# ---------------------------------------------------------------------------
# _temp_purge_guarded <path>
#
# True when <path> is, or holds, one of the paths in the caller's
# _TEMP_PURGE_GUARDED array (the operator stop files and the registered
# project subtrees other than the one being planned). A second line of
# defence behind the planner, which already keeps them: a remove line
# naming one is refused.
# ---------------------------------------------------------------------------
_temp_purge_guarded() {
    local _gd_path="$1" _gd_kept
    for _gd_kept in ${_TEMP_PURGE_GUARDED[@]+"${_TEMP_PURGE_GUARDED[@]}"}; do
        [[ -n "$_gd_kept" ]] || continue
        if [[ "$_gd_kept" == "$_gd_path" || "$_gd_kept" == "${_gd_path}/"* ]]; then
            return 0
        fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# temp_purge_execute_plan <dir> <label> <planner argument>...
#
# Plan <dir> with `temp_plan --dir <dir> <planner argument>...` and carry
# the plan out. A "remove" line is logged (log_action, so dry-run lines
# carry [DRY-RUN]) and handed to temp_purge_remove, and TEMP_ITEMS_PURGED
# counts each entry removed (or, in dry-run, that would be). A "keep" line
# is logged with its reason; the operator stop file's line reads
# "temp purge: keeping the operator stop file: <path>".
#
# A remove line is refused, with a WARNING, when its path is not strictly
# inside <dir>, holds a ".." segment, or is or holds a path in the
# caller's _TEMP_PURGE_GUARDED array.
#
# When the caller sets _TEMP_PURGE_LOCK, it is probed before each removal
# (and by temp_purge_remove): once it is held, that entry and every later
# remove line are kept, the held lock is stored in the caller's
# _TEMP_PURGE_LOCK_TAKEN, and the plan returns 2.
#
# Returns 0 once the plan is carried out (or <dir> does not exist); 1,
# with a WARNING and nothing removed, when the planner fails; 2 when the
# lock was taken part-way. The WARNING
# ends with the planner command, PYTHONPATH included (pp_pythonpath), that
# runs as printed from any working directory.
# ---------------------------------------------------------------------------
temp_purge_execute_plan() {
    local _ep_dir="$1" _ep_label="$2"
    shift 2
    if [[ ! -d "$_ep_dir" ]]; then
        log "temp purge: directory does not exist, skipping (${_ep_label}): $_ep_dir"
        return 0
    fi
    local _ep_root
    _ep_root="$(realpath -ms -- "$_ep_dir")" || _ep_root="$_ep_dir"
    local _ep_plan="" _ep_rc=0 _ep_module="pgai_agent_kanban.cleanup.temp_plan"
    _ep_plan="$(pp_run_ops "$_ep_module" --dir "$_ep_root" "$@" </dev/null)" || _ep_rc=$?
    if [[ $_ep_rc -ne 0 ]]; then
        # The printed command carries the PYTHONPATH pp_run_ops used, so it
        # runs as printed from any working directory.
        local _ep_cmd
        _ep_cmd="$(printf 'PYTHONPATH=%q python3 -P -m %s --dir %q' "$(pp_pythonpath)" "$_ep_module" "$_ep_root")"
        [[ $# -gt 0 ]] && _ep_cmd+="$(printf ' %q' "$@")"
        log "WARNING: temp purge: planning ${_ep_label} ($_ep_root) failed (exit ${_ep_rc}); nothing in it was removed. See the planner's message above; a dry run of the planner alone: ${_ep_cmd}"
        return 1
    fi
    local _TEMP_PURGE_SCAN
    _TEMP_PURGE_SCAN="$(temp_purge_scan_root "$_ep_root")"
    local _ep_decision _ep_reason _ep_path _ep_held="" _ep_rm_rc _TEMP_PURGE_LOCK_HELD=""
    while IFS=$'\t' read -r -u 9 _ep_decision _ep_reason _ep_path; do
        [[ -n "$_ep_decision" ]] || continue
        case "$_ep_decision" in
            remove)
                if [[ "$_ep_path" != "${_ep_root}/"* || "$_ep_path" == *"/../"* || "$_ep_path" == */.. ]]; then
                    log "WARNING: temp purge (${_ep_label}): refusing a plan line outside ${_ep_root}: ${_ep_path}"
                    continue
                fi
                if _temp_purge_guarded "$_ep_path"; then
                    log "WARNING: temp purge (${_ep_label}): refusing to remove ${_ep_path}: it is or holds a stop file or a registered project subtree"
                    continue
                fi
                if [[ -z "$_ep_held" ]] && _ep_held="$(_temp_purge_lock_now)"; then
                    log "temp purge (${_ep_label}): the lock ${_ep_held} is held (op=$(temp_purge_lock_op "$_ep_held")), taken after the plan was made; nothing more of ${_ep_label} is removed this run"
                fi
                if [[ -n "$_ep_held" ]]; then
                    _temp_purge_keep_for_lock "$_ep_path" "$_ep_held"
                    continue
                fi
                log_action "temp purge (${_ep_label}): remove ${_ep_path} -- ${_ep_reason}"
                _ep_rm_rc=0
                temp_purge_remove "$_ep_path" || _ep_rm_rc=$?
                if [[ $_ep_rm_rc -eq 0 ]]; then
                    TEMP_ITEMS_PURGED=$(( TEMP_ITEMS_PURGED + 1 ))
                elif [[ $_ep_rm_rc -eq 2 ]]; then
                    _ep_held="$_TEMP_PURGE_LOCK_HELD"
                    log "temp purge (${_ep_label}): the lock ${_ep_held} was taken during the removal; nothing more of ${_ep_label} is removed this run"
                fi
                ;;
            keep)
                if [[ "${_ep_reason%%:*}" == "stop-file" ]]; then
                    log "temp purge: keeping the operator stop file: ${_ep_path}"
                else
                    log "temp purge (${_ep_label}): keep ${_ep_path} -- ${_ep_reason}"
                fi
                ;;
            *)
                log "WARNING: temp purge (${_ep_label}): ignoring a plan line with decision '${_ep_decision}': ${_ep_path}"
                ;;
        esac
    done 9<<< "$_ep_plan"
    if [[ -n "$_ep_held" ]]; then
        _TEMP_PURGE_LOCK_TAKEN="$_ep_held"
        return 2
    fi
    return 0
}

# ---------------------------------------------------------------------------
# temp_purge_record_skip_streak skipped <lock_file> | swept
#
# Report one install-wide outcome to the skip-streak counter
# (pgai_agent_kanban.cleanup.skip_streak, kept under ${TEAM_ROOT}): a skip
# blocked by <lock_file> grows the streak, and its seventh in a row writes
# one operator inbox entry; a sweep ends it. Each line the counter prints is
# logged. A dry run, or no TEAM_ROOT, counts nothing; a retry from the end
# of a wake (PGAI_TEMP_PURGE_RETRY=true) counts no skip, so only scheduled
# runs grow the streak. The counter is advisory: its failure is a WARNING
# line and this always returns 0.
# ---------------------------------------------------------------------------
temp_purge_record_skip_streak() {
    local _ss_outcome="$1" _ss_lock="${2:-}" _ss_out="" _ss_rc=0 _ss_line
    if [[ "${DRY_RUN:-false}" == "true" ]]; then
        log "[DRY-RUN] temp purge: the install-wide skip streak is left as it was (a dry run counts nothing)"
        return 0
    fi
    if [[ "$_ss_outcome" == "skipped" && "${PGAI_TEMP_PURGE_RETRY:-}" == "true" ]]; then
        log "temp purge: the install-wide skip streak is left as it was (a retry from the end of a wake counts no skip; only scheduled cleanup runs do)"
        return 0
    fi
    [[ -n "${TEAM_ROOT:-}" ]] || return 0
    local -a _ss_args=(--kanban-root "$TEAM_ROOT" "$_ss_outcome")
    [[ "$_ss_outcome" == "skipped" ]] && _ss_args+=(--lock "$_ss_lock")
    _ss_out="$(pp_run_ops pgai_agent_kanban.cleanup.skip_streak "${_ss_args[@]}" </dev/null 2>&1)" || _ss_rc=$?
    while IFS= read -r _ss_line; do
        [[ -n "$_ss_line" ]] && log "temp purge: ${_ss_line}"
    done <<< "$_ss_out"
    if [[ $_ss_rc -ne 0 ]]; then
        log "WARNING: temp purge: the install-wide skip streak was not updated (exit ${_ss_rc}); the sweep and this run's exit status are unchanged"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# temp_purge_retry_after_wake
#
# The retry of a sweep a scheduled cleanup skipped for a held lock, called
# at the end of a wake (wake_common_run) once its chain locks are given
# back, and only while the skip-streak record exists -- the caller makes
# that one file test. When a *.lock under $TEAM_ROOT/locks is held, logs
# it and runs nothing: the next wake to end with no lock held retries.
# Otherwise runs cleanup.sh --temp-only from beside this library -- the
# same sweep, every registered project and the install-wide entries -- with
# PGAI_TEMP_PURGE_RETRY=true, so a skip is not counted, and logs each line
# it prints. The wake's per-project names are cleared for that run, which
# resolves every project itself. Uses the caller's TEAM_ROOT and log.
# Always returns 0: a failed retry is a WARNING line.
# ---------------------------------------------------------------------------
temp_purge_retry_after_wake() {
    local _rw_held _rw_out="" _rw_rc=0 _rw_line
    local _rw_cleanup
    _rw_cleanup="$(cd "$(dirname "${BASH_SOURCE[0]}")/../cleanup" && pwd)/cleanup.sh"
    if _rw_held="$(temp_purge_first_held_lock "${TEAM_ROOT}/locks")"; then
        log "temp purge: the sweep a scheduled cleanup skipped waits: the lock ${_rw_held} is held (op=$(temp_purge_lock_op "$_rw_held")); the next wake to end with no lock held retries it"
        return 0
    fi
    log "temp purge: retrying the sweep a scheduled cleanup skipped (the skip streak is recorded and no lock under ${TEAM_ROOT}/locks is held): cleanup.sh --temp-only"
    _rw_out="$(env -u PGAI_PROJECT_NAME -u PGAI_PROJECT_ROOT -u PGAI_TASKS_DIR -u PP_TEMP_DIR \
            PGAI_TEMP_PURGE_RETRY=true "$_rw_cleanup" --temp-only --kanban-root "$TEAM_ROOT" </dev/null 2>&1)" || _rw_rc=$?
    while IFS= read -r _rw_line; do
        [[ -n "$_rw_line" ]] && log "$_rw_line"
    done <<< "$_rw_out"
    if [[ $_rw_rc -ne 0 ]]; then
        log "WARNING: temp purge: the retried sweep (cleanup.sh --temp-only) exited ${_rw_rc}; see its lines above. The wake's exit status is unchanged; preview it with $(printf '%q' "$_rw_cleanup") --temp-only --dry-run"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# temp_purge_end_tmux_servers
#
# End every leftover private tmux server older than the purge's age rule
# and remove its socket (pgai_agent_kanban.testing.tmux_sockets
# end-leftovers --purge-age-rule; --dry-run under DRY_RUN=true, which ends
# none). A leftover is a server on a pgai-test-<pid>-<hex> socket this user
# owns whose <pid> is no live process; its age is its socket file's
# modification time, set when the server started. The module's rules keep
# a younger leftover, a server whose <pid> is live and any server under
# another name.
#
# Each line the module prints -- one per server ended, would be ended,
# could not be ended or kept for its age, or one saying none was found --
# is logged after "temp purge: " ("[DRY-RUN] temp purge: " under dry-run).
# Sets TEMP_PURGE_TMUX_SUMMARY, e.g. "ended 2, kept 1 younger than the age
# rule" ("would end" under dry-run; ", could not end N" when some failed),
# or "skipped (...)" when the step itself failed. A failure is a WARNING
# line; it never changes the sweep or the caller's exit status. Always
# returns 0.
# ---------------------------------------------------------------------------
temp_purge_end_tmux_servers() {
    local -a _ts_args=(end-leftovers --purge-age-rule)
    local _ts_prefix="temp purge: " _ts_verb="ended"
    if [[ "${DRY_RUN:-false}" == "true" ]]; then
        _ts_args+=(--dry-run)
        _ts_prefix="[DRY-RUN] temp purge: "
        _ts_verb="would end"
    fi
    local _ts_out="" _ts_rc=0 _ts_line _ts_ended=0 _ts_young=0 _ts_failed=0 _ts_skipped=""
    _ts_out="$(pp_run_ops pgai_agent_kanban.testing.tmux_sockets "${_ts_args[@]}" </dev/null 2>&1)" || _ts_rc=$?
    while IFS= read -r _ts_line; do
        [[ -n "$_ts_line" ]] || continue
        log "${_ts_prefix}${_ts_line}"
        case "$_ts_line" in
            "Ended leftover tmux server "*|"Would end leftover tmux server "*) _ts_ended=$(( _ts_ended + 1 )) ;;
            "Kept leftover tmux server "*) _ts_young=$(( _ts_young + 1 )) ;;
            "Could not end leftover tmux server "*) _ts_failed=$(( _ts_failed + 1 )) ;;
            "Leftover tmux servers: skipped"*) _ts_skipped="$_ts_line" ;;
        esac
    done <<< "$_ts_out"
    if [[ $_ts_rc -ne 0 ]]; then
        log "WARNING: temp purge: the leftover tmux server step exited ${_ts_rc}; no server was ended by it, and the sweep and this run's exit status are unchanged"
        TEMP_PURGE_TMUX_SUMMARY="skipped (the server step exited ${_ts_rc})"
        return 0
    fi
    if [[ -n "$_ts_skipped" ]]; then
        TEMP_PURGE_TMUX_SUMMARY="skipped (see the log line above)"
        return 0
    fi
    TEMP_PURGE_TMUX_SUMMARY="${_ts_verb} ${_ts_ended}, kept ${_ts_young} younger than the age rule"
    [[ $_ts_failed -gt 0 ]] && TEMP_PURGE_TMUX_SUMMARY+=", could not end ${_ts_failed}"
    return 0
}

# ---------------------------------------------------------------------------
# _temp_purge_add_once <array name> <value>
# Append <value> to the named array unless it is already there.
# ---------------------------------------------------------------------------
_temp_purge_add_once() {
    local -n _ao_list="$1"
    local _ao_item
    for _ao_item in ${_ao_list[@]+"${_ao_list[@]}"}; do
        [[ "$_ao_item" == "$2" ]] && return 0
    done
    _ao_list+=("$2")
}

# ---------------------------------------------------------------------------
# temp_purge_sweep
#
# The temp purge Step 6 and --temp-only share (see the file header): the
# leftover tmux servers older than the age rule (temp_purge_end_tmux_servers),
# then every registered project's subtree whose chain lock is free, then the
# install-wide entries when no lock under $TEAM_ROOT/locks is held.
#
# Sets TEMP_PURGE_SUMMARY to one line, e.g.
#   removed 12 item(s); project subtrees swept: alpha; skipped: beta
#   (chain lock held, op=wake-chain:beta); install-wide entries: skipped
#   (a lock under <root>/locks is held: <path>, op=wake-chain:beta);
#   leftover tmux servers: ended 1, kept 0 younger than the age rule
# ("would remove" and "would end" under dry-run). Increments
# TEMP_ITEMS_PURGED; an ended server is not counted there.
#
# A project's subtrees are its temp dir (PP_TEMP_DIR) and, when a
# project.cfg temp_dir points that elsewhere, its default folder
# (pgai_project_temp_path_into) when that exists: worktrees, detached jobs
# and document scratch still go there. Each gets its own sweep line; the
# summary names the project once.
# A project subtree is skipped, and named in the summary, when its temp
# dir cannot be resolved (pp_load_config fails), when it is not strictly
# inside the temp root, when its chain lock is held, or when its plan
# fails. A subtree several projects use is swept once, for the first,
# against every user's tasks dir; any user's held chain lock skips it, and
# while it is swept every lock under $TEAM_ROOT/locks guards it. A
# sweep whose lock is taken part-way stops there and is named in the
# summary as "chain lock taken during the sweep" (a subtree) or "stopped"
# (the install-wide entries). The install-wide plan is given every
# registered project's tasks dir, and PGAI_TASKS_DIR when set.
# Always returns 0.
# ---------------------------------------------------------------------------
temp_purge_sweep() {
    local _sw_root _sw_root_norm
    _sw_root="$(pgai_temp_dir)"
    _sw_root_norm="$(realpath -ms -- "$_sw_root")" || _sw_root_norm="$_sw_root"
    local _sw_days="${PGAI_CLEANUP_SCRATCH_MAX_DAYS:-7}"
    if ! [[ "$_sw_days" =~ ^[0-9]+$ ]]; then
        log "WARNING: temp purge: scratch_max_days '${_sw_days}' is not a whole number of days; agent scratch is kept this run. Set [cleanup] scratch_max_days = 7 in ${TEAM_ROOT:-<kanban root>}/kanban.cfg, or export PGAI_CLEANUP_SCRATCH_MAX_DAYS=7"
        _sw_days=0
    fi
    local _sw_stop
    _sw_stop="$(temp_purge_stop_file)"
    local -a _sw_stop_args=()
    [[ -n "$_sw_stop" ]] && _sw_stop_args=(--stop-file "$_sw_stop")
    local -a _TEMP_PURGE_GUARDED=("${_sw_root_norm}/wakeup/stop")
    [[ -n "$_sw_stop" ]] && _TEMP_PURGE_GUARDED+=("$_sw_stop")
    local _sw_before="$TEMP_ITEMS_PURGED"

    # --- the leftover private tmux servers, before any folder goes ---
    local TEMP_PURGE_TMUX_SUMMARY="skipped (the server step did not run)"
    temp_purge_end_tmux_servers

    # --- the registered project subtrees ---
    # _sw_users[i]: every project whose subtree _sw_dirs[i] is, the first
    # (_sw_names[i]) first, separated by spaces (project names hold none).
    local -a _sw_names=() _sw_dirs=() _sw_users=() _sw_skipped=() _sw_swept=() _sw_all_tasks=() _sw_cands=()
    local _sw_list _sw_proj _sw_dir _sw_norm _sw_i _sw_dup _sw_owner_tasks _sw_default _sw_cand
    _sw_list="$(projects_cfg_list 2>/dev/null)" || _sw_list=""
    while IFS= read -r _sw_proj; do
        [[ -n "$_sw_proj" ]] || continue
        # Every project's tasks dir judges the install-wide worktrees/
        # entries, whether or not its own subtree is swept.
        _sw_owner_tasks="$(pp_tasks_dir "$_sw_proj" 2>/dev/null)" || _sw_owner_tasks=""
        [[ -n "$_sw_owner_tasks" ]] && _sw_all_tasks+=(--tasks-dir "$_sw_owner_tasks")
        _sw_dir="$(pp_load_config "$_sw_proj" >/dev/null 2>&1 && printf '%s' "${PP_TEMP_DIR:-}")" || _sw_dir=""
        if [[ -z "$_sw_dir" ]]; then
            log "temp purge: skipping project '${_sw_proj}': its temp dir did not resolve (pp_load_config found no project.cfg)"
            _sw_skipped+=("${_sw_proj} (temp dir not resolved)")
            continue
        fi
        _sw_norm="$(realpath -ms -- "$_sw_dir")" || _sw_norm="$_sw_dir"
        _sw_cands=()
        if [[ "$_sw_norm" != "${_sw_root_norm}/"* ]]; then
            log "WARNING: temp purge: skipping project '${_sw_proj}': its temp dir ${_sw_norm} is not inside the temp root ${_sw_root_norm}"
            _sw_skipped+=("${_sw_proj} (temp dir outside the temp root)")
        else
            _sw_cands+=("$_sw_norm")
        fi
        # A project.cfg temp_dir moves PP_TEMP_DIR, but worktrees, detached
        # jobs and document scratch still go to the project's default folder
        # (pgai_project_temp_dir): sweep that one too when it differs and
        # exists. It is never created here.
        pgai_project_temp_path_into _sw_default "$_sw_root" "$_sw_proj"
        _sw_default="$(realpath -ms -- "$_sw_default")" || _sw_default=""
        if [[ -n "$_sw_default" && "$_sw_default" != "$_sw_norm" && -d "$_sw_default" ]]; then
            _sw_cands+=("$_sw_default")
        fi
        for _sw_cand in ${_sw_cands[@]+"${_sw_cands[@]}"}; do
            _sw_dup=""
            for _sw_i in "${!_sw_dirs[@]}"; do
                [[ "${_sw_dirs[$_sw_i]}" == "$_sw_cand" ]] && _sw_dup="$_sw_i"
            done
            if [[ -n "$_sw_dup" ]]; then
                log "temp purge: project '${_sw_proj}' shares its temp dir ${_sw_cand} with project '${_sw_names[$_sw_dup]}'; swept once, for '${_sw_names[$_sw_dup]}'"
                _sw_users[$_sw_dup]+=" ${_sw_proj}"
                continue
            fi
            _sw_names+=("$_sw_proj")
            _sw_dirs+=("$_sw_cand")
            _sw_users+=("$_sw_proj")
        done
    done <<< "$_sw_list"

    local _sw_lock _sw_op _sw_tasks _sw_j _sw_rc _sw_user _sw_held _sw_held_by _TEMP_PURGE_LOCK _TEMP_PURGE_LOCK_TAKEN
    local -a _sw_excludes _sw_tasks_args
    for _sw_i in "${!_sw_names[@]}"; do
        _sw_proj="${_sw_names[$_sw_i]}"
        _sw_dir="${_sw_dirs[$_sw_i]}"
        # Every project that uses the folder has a say: its chain lock skips
        # the folder, and its tasks keep their worktrees in it.
        _sw_held="" _sw_held_by="" _sw_tasks_args=()
        for _sw_user in ${_sw_users[$_sw_i]}; do
            _sw_lock="$(pp_repo_lock_path "$_sw_user" 2>/dev/null)" || _sw_lock=""
            if [[ -z "$_sw_held" && -n "$_sw_lock" ]] && temp_purge_lock_held "$_sw_lock"; then
                _sw_held="$_sw_lock" _sw_held_by="$_sw_user"
            fi
            _sw_tasks="$(pp_tasks_dir "$_sw_user" 2>/dev/null)" || _sw_tasks=""
            [[ -n "$_sw_tasks" ]] && _sw_tasks_args+=(--tasks-dir "$_sw_tasks")
        done
        if [[ -n "$_sw_held" ]]; then
            _sw_op="$(temp_purge_lock_op "$_sw_held")"
            if [[ "${_sw_users[$_sw_i]}" == "$_sw_proj" ]]; then
                log "temp purge: skipping project subtree (project ${_sw_proj}): its chain lock ${_sw_held} is held (op=${_sw_op}); the next wake to end with no lock held, or the next cleanup run, sweeps it"
                _temp_purge_add_once _sw_skipped "${_sw_proj} (chain lock held, op=${_sw_op})"
            else
                log "temp purge: skipping project subtree (project ${_sw_proj}): ${_sw_dir} is the temp dir of projects ${_sw_users[$_sw_i]// /, }, and the chain lock ${_sw_held} of project ${_sw_held_by} is held (op=${_sw_op}); the next wake to end with no lock held, or the next cleanup run, sweeps it"
                _temp_purge_add_once _sw_skipped "${_sw_proj} (chain lock of ${_sw_held_by} held: ${_sw_held}, op=${_sw_op})"
            fi
            continue
        fi
        _sw_excludes=()
        for _sw_j in "${!_sw_dirs[@]}"; do
            [[ "$_sw_j" == "$_sw_i" ]] || _sw_excludes+=(--exclude "${_sw_dirs[$_sw_j]}")
        done
        log "temp purge: sweeping project subtree (project ${_sw_proj}): ${_sw_dir}"
        local -a _TEMP_PURGE_GUARDED_SAVED=("${_TEMP_PURGE_GUARDED[@]}")
        for _sw_j in "${!_sw_dirs[@]}"; do
            [[ "$_sw_j" == "$_sw_i" ]] || _TEMP_PURGE_GUARDED+=("${_sw_dirs[$_sw_j]}")
        done
        # One user: its chain lock guards the sweep. Several: every lock
        # under locks/, which holds each user's chain lock.
        _TEMP_PURGE_LOCK="$_sw_lock"
        [[ "${_sw_users[$_sw_i]}" == "$_sw_proj" ]] || _TEMP_PURGE_LOCK="${TEAM_ROOT:+${TEAM_ROOT}/locks}"
        _TEMP_PURGE_LOCK_TAKEN=""
        _sw_rc=0
        temp_purge_execute_plan "$_sw_dir" "project ${_sw_proj}" --scope project \
                ${_sw_tasks_args[@]+"${_sw_tasks_args[@]}"} --scratch-max-days "$_sw_days" \
                --temp-root "$_sw_root_norm" ${_sw_stop_args[@]+"${_sw_stop_args[@]}"} \
                ${_sw_excludes[@]+"${_sw_excludes[@]}"} || _sw_rc=$?
        if [[ $_sw_rc -eq 0 ]]; then
            _temp_purge_add_once _sw_swept "$_sw_proj"
        elif [[ $_sw_rc -eq 2 ]]; then
            _temp_purge_add_once _sw_skipped "${_sw_proj} (chain lock taken during the sweep, op=$(temp_purge_lock_op "$_TEMP_PURGE_LOCK_TAKEN"))"
        else
            _temp_purge_add_once _sw_skipped "${_sw_proj} (plan failed)"
        fi
        _TEMP_PURGE_LOCK=""
        _TEMP_PURGE_GUARDED=("${_TEMP_PURGE_GUARDED_SAVED[@]}")
    done

    # --- the install-wide entries ---
    local _sw_install _sw_held
    if _sw_held="$(temp_purge_first_held_lock "${TEAM_ROOT:-}/locks")"; then
        _sw_op="$(temp_purge_lock_op "$_sw_held")"
        _sw_install="skipped (a lock under ${TEAM_ROOT:-}/locks is held: ${_sw_held}, op=${_sw_op})"
        log "temp purge: skipping the install-wide entries of ${_sw_root_norm}: a lock under ${TEAM_ROOT:-}/locks is held: ${_sw_held} (op=${_sw_op}); the next wake to end with no lock held, or the next cleanup run, sweeps them"
        temp_purge_record_skip_streak skipped "$_sw_held"
    elif [[ ! -d "$_sw_root_norm" ]]; then
        _sw_install="none (the temp root ${_sw_root_norm} does not exist)"
        log "temp purge: the temp root does not exist, nothing to sweep: ${_sw_root_norm}"
    else
        _sw_excludes=()
        for _sw_j in "${!_sw_dirs[@]}"; do
            _sw_excludes+=(--exclude "${_sw_dirs[$_sw_j]}")
            _TEMP_PURGE_GUARDED+=("${_sw_dirs[$_sw_j]}")
        done
        log "temp purge: sweeping the install-wide entries of ${_sw_root_norm} (every registered project subtree excluded)"
        _TEMP_PURGE_LOCK="${TEAM_ROOT:-}/locks"
        [[ -n "${TEAM_ROOT:-}" ]] || _TEMP_PURGE_LOCK=""
        _TEMP_PURGE_LOCK_TAKEN=""
        _sw_rc=0
        temp_purge_execute_plan "$_sw_root_norm" "install-wide" --scope install \
                ${_sw_all_tasks[@]+"${_sw_all_tasks[@]}"} ${PGAI_TASKS_DIR:+--tasks-dir "$PGAI_TASKS_DIR"} \
                --temp-root "$_sw_root_norm" \
                ${_sw_stop_args[@]+"${_sw_stop_args[@]}"} ${_sw_excludes[@]+"${_sw_excludes[@]}"} || _sw_rc=$?
        _TEMP_PURGE_LOCK=""
        if [[ $_sw_rc -eq 0 ]]; then
            _sw_install="swept"
            temp_purge_record_skip_streak swept
        elif [[ $_sw_rc -eq 2 ]]; then
            _sw_op="$(temp_purge_lock_op "$_TEMP_PURGE_LOCK_TAKEN")"
            _sw_install="stopped (a lock under ${TEAM_ROOT:-}/locks was taken during the sweep: ${_TEMP_PURGE_LOCK_TAKEN}, op=${_sw_op})"
            temp_purge_record_skip_streak skipped "$_TEMP_PURGE_LOCK_TAKEN"
        else
            _sw_install="skipped (plan failed)"
        fi
    fi

    local _sw_verb="removed" _sw_swept_text="none" _sw_skipped_text="none" _sw_item
    [[ "${DRY_RUN:-false}" == "true" ]] && _sw_verb="would remove"
    if [[ ${#_sw_swept[@]} -gt 0 ]]; then
        _sw_swept_text="${_sw_swept[*]}"
        _sw_swept_text="${_sw_swept_text// /, }"
    fi
    if [[ ${#_sw_skipped[@]} -gt 0 ]]; then
        _sw_skipped_text=""
        for _sw_item in "${_sw_skipped[@]}"; do
            _sw_skipped_text+="${_sw_skipped_text:+, }${_sw_item}"
        done
    fi
    TEMP_PURGE_SUMMARY="${_sw_verb} $(( TEMP_ITEMS_PURGED - _sw_before )) item(s); project subtrees swept: ${_sw_swept_text}; skipped: ${_sw_skipped_text}; install-wide entries: ${_sw_install}; leftover tmux servers: ${TEMP_PURGE_TMUX_SUMMARY}"
    return 0
}
