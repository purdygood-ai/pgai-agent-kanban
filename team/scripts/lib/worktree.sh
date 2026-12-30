#!/usr/bin/env bash
# team/scripts/lib/worktree.sh
# Worktree lifecycle helpers for the pgai-agent-kanban wake-script layer.
#
# Provides:
#   pgai_worktree_base                               — resolve the worktree base dir (SOT)
#   pgai_worktree_path <task_id>                     — resolve the per-task worktree path
#   pgai_worktree_legacy_path <task_id>              — where an earlier version put the task's worktree
#   pgai_worktree_existing_path <task_id> [dev_tree] — the task's worktree as it is on disk (either layout)
#   pgai_worktree_path_strictly_inside <path> <base> — canonicalised inside-base predicate
#   create_task_worktree <task_id> <rc_branch> <feature_branch> [dev_tree] [resume] [task_dir]
#   create_detached_worktree <task_id> <ref> [dev_tree]
#   teardown_task_worktree <task_id> [dev_tree]          — also removes the worktree's code-graph cache
#
# Source this file to get the functions in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/worktree.sh"
#
# This library depends on temp.sh for temp-root resolution and on
# error_contract.sh for the dual-channel refusal the delete guard speaks.
# Source both before sourcing this file, or let the include guard below
# source them automatically when their functions are not yet defined.
#
# Recursive-delete guard
# ----------------------
# The only recursive delete in this file is the leftover removal,
# _wt_clear_leftover, which the pre-clean of both create functions and
# teardown_task_worktree run on a directory at the task's worktree path that
# git does not have registered as a worktree. It runs only when
# pgai_worktree_path_strictly_inside says the candidate path is a strict
# descendant of the worktree base — both paths canonicalised first
# (realpath: symlinks resolved, '.' and '..' collapsed), then compared —
# never on a string-prefix test of the unresolved text. A candidate of
# <base>/.., a symlink inside the base that resolves outside it, or the base
# itself all fail that predicate, and the refusal is dual-channel with
# nothing deleted.
#
# Worktree base-path resolution
# -----------------------------------------
# ALL worktrees are created under a single base directory resolved by the
# named function pgai_worktree_base().  Every internal call site — creation,
# prompt builder, teardown, logs — consumes pgai_worktree_base() rather than
# inlining any path.  This eliminates the class of divergence bugs where
# different callers compute different base paths.
#
# Resolution order for pgai_worktree_base (highest precedence first):
#   1. PGAI_WORKTREE_BASE env var — override base (e.g. set by the operator
#      or a test harness).
#   2. worktree_base key under [paths] in kanban.cfg — config-driven override
#      base.
#      Under either override the base is <override>/<PP_project_name> when
#      PP_project_name is set, so two projects with a task of the same id
#      never share a worktree; <override> itself with no project context.
#   3. Default: per-project subtree when PP_project_name is set:
#        $(pgai_temp_dir)/projects/<PP_project_name>/worktrees
#      (projects/<PP_project_name>@<hash>/worktrees when another install's
#      project of the same name owns projects/<PP_project_name>; temp.sh's
#      pgai_project_temp_path_into names the folder)
#      PP_project_name is exported by pp_load_config (the existing PP project-
#      resolution path); the function reads it from the environment.
#   3b. Fallback when PP_project_name is unset: $(pgai_temp_dir)/worktrees
#       (non-project context, e.g. standalone test or operator invocation).
#
# The per-task path is always:
#   $(pgai_worktree_base)/<task_id>
#
# A worktree an earlier version made under an override at <override>/<task_id>,
# or in projects/<name>/worktrees for an install whose folder is now
# projects/<name>@<hash> (pgai_worktree_legacy_path), is still found for
# teardown and by reset.sh:
# pgai_worktree_existing_path answers it when the per-project path does not
# exist and the dev tree has it registered.
#
# BLOCKED-path feature-branch retention policy
# --------------------------------------------
# When a wake script encounters a BLOCKED task (e.g. git merge conflict,
# missing prerequisite, authentication failure) it should call
# teardown_task_worktree only AFTER the feature branch has been inspected
# and/or preserved in the main worktree for operator review.
#
# Recommended BLOCKED procedure:
#   1. Do NOT call teardown_task_worktree immediately on detecting the blocker.
#   2. Record the blocker in the task's status.md (state=BLOCKED, Needs Human=yes).
#   3. Leave the worktree in place so the operator can inspect partial work.
#   4. Optionally log the worktree path in status.md ## Artifacts so the
#      operator can locate it.
#   5. No later wake reclaims a BLOCKED worktree: the reconcile sweep
#      (reconcile_terminal_worktrees, wake_reconcile_sweeps.sh) tears down
#      only the worktrees of DONE and WONT-DO tasks and leaves every BLOCKED
#      one in place.
#
# teardown_task_worktree does NOT delete the git feature branch. On a BLOCKED
# path the feature branch must be preserved on the main worktree so the operator
# can switch to it, inspect the state, and decide how to resolve the blocker.
# The feature branch is only deleted by CODER PHASE 2 (git branch -d) after a
# successful merge into the source branch.
#
# Safety invariants:
#   - create_task_worktree: idempotent — tears down any prior worktree dir and,
#     in the default fresh resume mode, the feature branch before (re)creating,
#     so a retry after a transient interruption succeeds rather than failing on
#     the pre-existing branch.
#   - create_task_worktree: in the branch resume mode an existing feature branch
#     is attached as-is (git worktree add <path> <branch>): it is never deleted,
#     reset or re-created, so every commit on it survives the re-dispatch.
#     'git branch -D' runs only in the fresh resume mode.
#   - create_task_worktree: the orphaned-residue rm -rf runs only after
#     pgai_worktree_path_strictly_inside accepts the canonicalised candidate
#     as a strict descendant of the canonicalised worktree base; a refusal
#     is dual-channel (worktree.residue.outside-base), deletes nothing, and
#     exits non-zero.
#   - A leftover that cannot be deleted never stays in the way: its folders
#     get write permission back (folders only, never a file; links are not
#     followed) and what still cannot be deleted is moved beside itself, to
#     <path>.leftover-<UTC time>, with one stderr line naming the new place
#     (_wt_clear_leftover, _wt_move_aside).
#   - create_task_worktree, given the task's folder: before a registered
#     worktree at the task's path is replaced, its uncommitted changes are
#     saved under <task_dir>/artifacts/block-evidence/
#     (wake_worktree_save_uncommitted); when they cannot all be saved the
#     worktree is moved aside whole, and when it cannot be moved either the
#     create is refused with nothing removed.
#   - create_task_worktree: exits non-zero + stderr on missing RC branch.
#   - create_task_worktree: exits non-zero + stderr if worktree path cannot be created.
#   - create_task_worktree: git stderr from 'worktree add' flows to caller's stderr
#     (not suppressed) so diagnostics appear in the wake log.
#   - create_task_worktree and create_detached_worktree: a worktree git made
#     is kept when the repository's post-checkout hook fails; one stderr line
#     names the hook and git's exit status (git_worktree_add, git_checkout.sh).
#     A worktree git could not make still fails the create.
#   - teardown_task_worktree: idempotent (safe to call when worktree already gone).
#   - teardown_task_worktree: uses 'git worktree remove'; logs ERROR and returns 1
#     on failure, except that a folder git removed the registration of but
#     could not delete is cleared as a leftover (_wt_clear_leftover). Logs
#     "torn down" ONLY after verifying the directory is gone and git
#     registration pruned.
#   - teardown_task_worktree: never deletes the git feature branch.
#   - teardown_task_worktree: once the worktree is gone, removes its
#     code-graph root cache (best-effort; a failure never changes the return
#     code). A worktree whose removal failed keeps its cache.
#   - No top-level side effects when sourced (only function definitions +
#     include guard + one _WORKTREE_SH_DIR capture through the function-only
#     path_builtins.sh + conditional sourcing of the four function-only
#     sibling libs, temp.sh, error_contract.sh, wake_worktree_dirty.sh and
#     git_checkout.sh;
#     pp_run_ops.sh is sourced only when a cache removal or a detached HEAD
#     first needs it).
#   - create_task_worktree and teardown_task_worktree: before a CODER or
#     WRITER worktree's path is cleared or removed, commits only its detached
#     HEAD reaches are put on the task's feature branch (or on
#     <feature branch>-detached-<short hash> when the two diverged;
#     wake_worktree_keep_detached_commits); when they cannot be, the
#     worktree is kept and the function returns 1.
#
# Include guard: safe to source multiple times (only loads once).
[[ -n "${_PGAI_WORKTREE_SH_LOADED:-}" ]] && return 0
_PGAI_WORKTREE_SH_LOADED=1

# Capture the directory of this file at source time so we can locate temp.sh
# relative to this library without relying on BASH_SOURCE inside a function:
# BASH_SOURCE[0] by parameter expansion finds the path helpers
# (path_builtins.sh), which then give that directory as an absolute path.
_WORKTREE_SH_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WORKTREE_SH_DIR}" == "${BASH_SOURCE[0]}" ]] && _WORKTREE_SH_DIR="."
# shellcheck source=path_builtins.sh
source "${_WORKTREE_SH_DIR}/path_builtins.sh"
path_abs_dir_into _WORKTREE_SH_DIR "${BASH_SOURCE[0]}"

# Ensure temp.sh is loaded (idempotent — temp.sh has its own include guard).
if ! command -v pgai_temp_dir >/dev/null 2>&1; then
    # shellcheck source=temp.sh
    source "${_WORKTREE_SH_DIR}/temp.sh"
fi

# Ensure the dual-channel emitter is loaded (function-only file; the delete
# guard in create_task_worktree refuses through it).
if ! command -v pgai_emit_error_contract >/dev/null 2>&1; then
    # shellcheck source=error_contract.sh
    source "${_WORKTREE_SH_DIR}/error_contract.sh"
fi

# Ensure the detached-HEAD commit keeper is loaded (function-only file; the
# create and the teardown put such commits on the task's branch first).
if ! command -v wake_worktree_keep_detached_commits >/dev/null 2>&1; then
    # shellcheck source=wake_worktree_dirty.sh
    source "${_WORKTREE_SH_DIR}/wake_worktree_dirty.sh"
fi

# Ensure the worktree add that reads where git ended is loaded (function-only
# file; a failing post-checkout hook does not undo a worktree git made).
if ! command -v git_worktree_add >/dev/null 2>&1; then
    # shellcheck source=git_checkout.sh
    source "${_WORKTREE_SH_DIR}/git_checkout.sh"
fi

# ---------------------------------------------------------------------------
# _wt_override_base
#
# Print the override base -- PGAI_WORKTREE_BASE, else kanban.cfg [paths]
# worktree_base under PGAI_AGENT_KANBAN_ROOT_PATH -- without a trailing
# slash, or nothing when neither is set (or either names '/').
# ---------------------------------------------------------------------------
_wt_override_base() {
    local base="${PGAI_WORKTREE_BASE:-}"
    if [[ -z "$base" ]]; then
        local _cfg_dir="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
        if [[ -n "$_cfg_dir" && -r "${_cfg_dir}/kanban.cfg" ]]; then
            if ! command -v read_ini >/dev/null 2>&1; then
                # shellcheck source=ini_parser.sh
                source "${_WORKTREE_SH_DIR}/ini_parser.sh"
            fi
            base="$(read_ini "${_cfg_dir}/kanban.cfg" paths worktree_base "")"
        fi
    fi
    [[ "$base" == "/" ]] && base=""
    printf '%s' "${base%/}"
}

# ---------------------------------------------------------------------------
# pgai_worktree_base
#
# Resolve and echo the base directory under which ALL task worktrees live.
# This is the single source of truth for the worktree base path.
# Every call site — creation, prompt builder, teardown, logs — must call
# this function rather than inlining any path.
#
# Resolution order (highest precedence first):
#   1. PGAI_WORKTREE_BASE env var — override base.
#   2. worktree_base key under [paths] in kanban.cfg — override base.
#      Under either: <override>/<PP_project_name> when PP_project_name is set,
#      else <override>.
#   3. Default (per-project layout):
#        $(pgai_temp_dir)/projects/<PP_project_name>/worktrees
#      (or <PP_project_name>@<hash>/worktrees: pgai_project_temp_dir names
#      this install's folder for the project)
#      PP_project_name is resolved from the PP_project_name env var (exported
#      by pp_load_config via the existing PP project-resolution path).
#   3b. Fallback when PP_project_name is unset (non-project context):
#        $(pgai_temp_dir)/worktrees
#      This ensures standalone/test callers without a project context still work.
#
# The Python twin is _worktree_base in pgai_agent_kanban/ops/write.py; both
# give the same path for the same inputs.
#
# The resolved directory is created (mkdir -p) before being echoed: mode
# 0700 on the default tiers (3 and 3b, under the temp root), the umask's
# mode under an operator-configured override. Never returns empty or '/';
# returns 1, printing nothing, when pgai_temp_dir refuses the temp root.
#
# Usage:
#   base=$(pgai_worktree_base)
# ---------------------------------------------------------------------------
pgai_worktree_base() {
    local base override
    override="$(_wt_override_base)"

    if [[ -n "$override" ]]; then
        # Tiers 1-2: the override, separated per project.
        base="$override"
        [[ -n "${PP_project_name:-}" ]] && base="${override}/${PP_project_name}"
    elif [[ -n "${PP_project_name:-}" ]]; then
        # Tier 3: default — per-project subtree. The project subtree comes
        # from pgai_project_temp_dir, which creates it with its owner marker.
        base="$(pgai_project_temp_dir "${PP_project_name}")" || return 1
        base="${base}/worktrees"
    else
        # Tier 3b: no project context — the shared base, so standalone
        # callers and tests that load no project config still work.
        base="$(pgai_temp_dir)" || return 1
        base="${base}/worktrees"
    fi

    # Safety invariant: resolver must never return empty or root '/'.
    if [[ -z "$base" || "$base" == "/" ]]; then
        base="$(pgai_temp_dir)" || return 1
        base="${base}/worktrees"
        override=""
    fi

    if [[ -n "$override" ]]; then
        mkdir -p "$base"
    elif [[ ! -d "$base" ]]; then
        mkdir -p -m700 -- "$base"
    fi
    printf '%s\n' "$base"
}

# ---------------------------------------------------------------------------
# pgai_worktree_legacy_path <task_id>
#
# Print where an earlier version put the task's worktree:
#   - under an override base, <override>/<task_id>: the layout before the
#     base was separated per project;
#   - with no override, when this install's project folder is
#     <temp root>/projects/<PP_project_name>@<hash> (pgai_project_temp_path_into),
#     <temp root>/projects/<PP_project_name>/worktrees/<task_id>: where the
#     worktree was made before a second install with a project of the same
#     name got a folder of its own. The project's own folder name is
#     compared, never an '@' elsewhere in the path.
# Returns 1, printing nothing, when no project context is loaded or neither
# applies (the two layouts are then the same path). Creates nothing.
# The Python twin is _legacy_worktree_path in pgai_agent_kanban/ops/write.py.
# ---------------------------------------------------------------------------
pgai_worktree_legacy_path() {
    local task_id="${1:-}" override temp_root plain own_dir
    [[ -n "$task_id" && -n "${PP_project_name:-}" ]] || return 1
    override="$(_wt_override_base)"
    if [[ -n "$override" ]]; then
        printf '%s\n' "${override}/${task_id}"
        return 0
    fi
    temp_root="$(pgai_temp_dir)" || return 1
    plain="${temp_root}/projects/${PP_project_name}"
    pgai_project_temp_path_into own_dir "$temp_root" "$PP_project_name"
    [[ "$own_dir" != "$plain" ]] || return 1
    printf '%s\n' "${plain}/worktrees/${task_id}"
}

# ---------------------------------------------------------------------------
# pgai_worktree_existing_path <task_id> [dev_tree]
#
# Print the task's worktree as it is on disk: pgai_worktree_path's answer,
# unless nothing is there and the legacy path (pgai_worktree_legacy_path)
# is a directory -- registered as a worktree of <dev_tree> when one is
# given, so another project's worktree of the same task id is never
# answered. Returns 1 only when pgai_worktree_path fails.
# ---------------------------------------------------------------------------
pgai_worktree_existing_path() {
    local task_id="${1:-}" dev_tree="${2:-}" path legacy
    path="$(pgai_worktree_path "$task_id")" || return 1
    if [[ ! -e "$path" ]] && legacy="$(pgai_worktree_legacy_path "$task_id")" && [[ -d "$legacy" ]]; then
        if [[ -z "$dev_tree" ]] || _wt_registered_in "$dev_tree" "$legacy"; then
            path="$legacy"
        fi
    fi
    printf '%s\n' "$path"
}

# _wt_registered_in <dev_tree> <path>: 0 when 'git worktree list' in
# <dev_tree> names <path> (as given or canonicalised).
_wt_registered_in() {
    local dev_tree="$1" path="$2" canon listed
    canon="$(realpath -m -- "$path" 2>/dev/null)" || canon="$path"
    listed="$(git -C "$dev_tree" worktree list --porcelain 2>/dev/null)" || return 1
    grep -Fxq -e "worktree ${path}" -e "worktree ${canon}" <<< "$listed"
}

# ---------------------------------------------------------------------------
# pgai_worktree_path <task_id>
#
# Echo the absolute path for the given task's worktree:
#   $(pgai_worktree_base)/<task_id>
#
# This is a convenience wrapper so all call sites agree on the full path
# without re-implementing the base lookup and path join.
#
# Arguments:
#   task_id — the task identifier (used as the worktree directory name).
#
# Usage:
#   wt_path=$(pgai_worktree_path "$TASK_ID")
# ---------------------------------------------------------------------------
pgai_worktree_path() {
    local task_id="$1"
    if [[ -z "$task_id" ]]; then
        echo "worktree.sh: pgai_worktree_path: task_id argument is required" >&2
        return 1
    fi
    local base
    base="$(pgai_worktree_base)"
    printf '%s\n' "${base}/${task_id}"
}

# ---------------------------------------------------------------------------
# pgai_worktree_path_strictly_inside <candidate> <base>
#
# Canonicalise both paths — realpath -e: symlinks resolved, '.' and '..'
# collapsed, so both must exist — and succeed only when <candidate> is a
# strict descendant of <base>. The base itself, its parent, a sibling whose
# name merely starts with the base's name, and a symlink inside the base
# that resolves elsewhere all fail. Every recursive delete in this file is
# gated on this predicate applied to the canonical forms, never on a
# string-prefix comparison of the unresolved text (which <base>/.. passes).
#
# Returns 0 when strictly inside, 1 otherwise — including when either path
# cannot be canonicalised, or the base canonicalises to '/' or empty. Prints
# nothing.
#
# Usage:
#   if pgai_worktree_path_strictly_inside "$candidate" "$(pgai_worktree_base)"; then rm -rf -- "$candidate"; fi
# ---------------------------------------------------------------------------
pgai_worktree_path_strictly_inside() {
    local candidate="${1:-}"
    local base="${2:-}"
    [[ -n "$candidate" && -n "$base" ]] || return 1
    local canon_candidate canon_base
    canon_candidate="$(realpath -e -- "$candidate" 2>/dev/null)" || return 1
    canon_base="$(realpath -e -- "$base" 2>/dev/null)" || return 1
    [[ -n "$canon_base" && "$canon_base" != "/" ]] || return 1
    [[ "$canon_candidate" != "$canon_base" ]] || return 1
    [[ "$canon_candidate" == "${canon_base}/"* ]]
}

# ---------------------------------------------------------------------------
# _wt_clear_task_worktree_path <caller> <task_id> <worktree_path> <dev_tree> [prune]
#
# The pre-clean both create functions run before 'git worktree add', so a
# second create for the same task id succeeds instead of failing with
# "already exists": whatever sits at <worktree_path> (a worktree a previous
# attempt left, a retained TESTER worktree, or unregistered residue) is
# removed. With the literal [prune] argument (create_task_worktree, as it
# always has), 'git worktree prune' follows such a removal.
#
# Nothing is pruned without [prune], nor when the path was already clear:
# prune drops every stale registration in the repository, and one whose
# directory is gone may still hold another task's feature branch with
# commits found nowhere else -- the create that then fails is what hands it
# to OVERWATCH's worktree-residue triage, which checks for those commits
# first. A detached create clears only its own path's registration
# (create_detached_worktree's 'add --force').
#
# Removal is confined to the worktree base. Before anything is removed --
# by git or by rm -- the path's canonical form must be a strict descendant
# of the canonical worktree base (pgai_worktree_path_strictly_inside:
# symlinks resolved, '..' collapsed). A path that is the base itself, its
# parent, or a symlink leading out of it is never this function's to
# remove: the create is refused dual-channel with nothing deleted.
#
# Inside the base, 'git worktree remove --force' is tried first; a
# directory git does not know as a worktree (a .git stub left by an
# interrupted run, or what git could not delete of a worktree) is cleared
# as a leftover (_wt_clear_leftover): deleted, or moved aside to
# <path>.leftover-<UTC time> when it cannot be. A leftover that can be
# neither is non-fatal: a warning goes to stderr and the caller's 'git
# worktree add' surfaces the real error. Every git call suppresses stdout
# so nothing contaminates the path the caller captures via $(...).
#
# First, git's own lock on this one path is lifted ('git worktree unlock',
# its failure ignored: an entry that is not locked, or none). A killed
# 'git worktree add' leaves that lock, and neither one --force nor prune
# clears a locked entry, so no later create could replace it. A symlink at
# the path is skipped, so a lock on a worktree elsewhere is never opened;
# no other worktree's lock is touched.
#
# <caller> names the create function in narration. Returns 0 when the path
# is clear (or was never there), 1 on the refusal.
# ---------------------------------------------------------------------------
_wt_clear_task_worktree_path() {
    local caller="$1" task_id="$2" worktree_path="$3" dev_tree="$4" prune="${5:-}"

    [[ -L "$worktree_path" ]] || git -C "$dev_tree" worktree unlock "$worktree_path" >/dev/null 2>&1 || true

    if [[ -e "$worktree_path" || -L "$worktree_path" ]]; then
        local _wt_base
        _wt_base="$(pgai_worktree_base)"
        if ! pgai_worktree_path_strictly_inside "$worktree_path" "$_wt_base"; then
            # BLOCK-WORTHY (docs/blocking-site-census.md): the only
            # alternative is removing something outside the directory this
            # function owns — a destructive path — so the create is refused
            # outright and nothing is removed.
            pgai_emit_error_contract \
                "worktree.residue.outside-base" \
                "worktree.sh: ${caller}: '${worktree_path}' (task '${task_id}') exists, and its canonical path does not resolve strictly inside the worktree base '${_wt_base}' (it is the base itself, outside it, or a symlink leading out of it); nothing was deleted and the worktree was not created." \
                "ls -ld -- '${worktree_path}' && realpath -e -- '${worktree_path}' '${_wt_base}'"
            # CENSUS-ANCHOR: worktree-residue-outside-base-01
            return 1
        fi
        echo "worktree.sh: ${caller}: worktree dir already exists at '${worktree_path}'; removing before re-create" >&2
        if ! git -C "$dev_tree" worktree remove --force "$worktree_path" >/dev/null 2>&1; then
            # Not a registered worktree: orphaned residue. Re-checked at the
            # delete itself so the recursive delete is never ungated.
            if [[ -e "$worktree_path" || -L "$worktree_path" ]]; then
                echo "worktree.sh: ${caller}: '${worktree_path}' is not a registered worktree (orphaned residue); removing directly under worktree base '${_wt_base}'" >&2
                _wt_clear_leftover "$caller" "$worktree_path" "$_wt_base" \
                    || echo "worktree.sh: ${caller}: WARNING: orphaned residue '${worktree_path}' could not be removed or moved aside; will attempt create anyway" >&2
            fi
        fi
        # Prune stale administrative metadata after removal.
        # Suppress stdout (git worktree prune can emit informational lines).
        if [[ "$prune" == "prune" ]]; then
            git -C "$dev_tree" worktree prune >/dev/null 2>&1 || true
        fi
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _wt_move_aside <caller> <path> (private)
#
# Rename <path> beside itself, to <path>.leftover-<UTC time>
# (YYYYMMDDTHHMMSSZ; -2, -3 ... added when that name is taken), and print
# one stderr line naming the new place. The new name stays in the worktree
# base, so the temp purge removes it by the worktree age rule (no task is
# named so). WT_MOVED_ASIDE_TO names the new place (empty when not moved).
# Returns 0 when moved, 1 with one warning line when the rename failed.
# Costs one `mv`.
# ---------------------------------------------------------------------------
_wt_move_aside() {
    local caller="$1" path="$2" stamp target n=1
    WT_MOVED_ASIDE_TO=""
    TZ=UTC printf -v stamp '%(%Y%m%dT%H%M%SZ)T' -1
    target="${path}.leftover-${stamp}"
    while [[ -e "$target" || -L "$target" ]]; do
        n=$((n + 1))
        target="${path}.leftover-${stamp}-${n}"
    done
    if mv -T -- "$path" "$target" 2>/dev/null; then
        WT_MOVED_ASIDE_TO="$target"
        echo "worktree.sh: ${caller}: '${path}' moved aside, with everything in it, to '${target}'" >&2
        return 0
    fi
    echo "worktree.sh: ${caller}: WARNING: could not move '${path}' aside to '${target}'" >&2
    return 1
}

# ---------------------------------------------------------------------------
# _wt_clear_leftover <caller> <path> <base> (private)
#
# Clear a leftover at <path> -- a folder git does not have registered as a
# worktree -- so the task's path is free: each of its folders that lacks
# read, write or search permission for its owner gets it back (folders
# only, never a file, which can be a hard link into a cache outside the
# worktree; links are not followed), the leftover is deleted, and what
# still cannot be deleted (a folder of another user, say) is moved aside
# (_wt_move_aside). Nothing is changed unless <path> resolves strictly
# inside <base> (pgai_worktree_path_strictly_inside).
#
# Returns 0 when <path> is clear, 1 when it was refused or could be neither
# deleted nor moved. Costs one `find` and one `rm`, plus one `chmod` only
# when some folder lacks a permission and one `mv` only when the delete
# failed, whatever the number of files.
# ---------------------------------------------------------------------------
_wt_clear_leftover() {
    local caller="$1" path="$2" base="$3"
    pgai_worktree_path_strictly_inside "$path" "$base" || return 1
    if [[ ! -L "$path" ]]; then
        find "$path" -type d ! -perm -u=rwx -exec chmod u+rwx -- {} + 2>/dev/null || true
    fi
    if pgai_worktree_path_strictly_inside "$path" "$base"; then
        if rm -rf -- "$path" 2>/dev/null; then
            echo "worktree.sh: ${caller}: orphaned residue removed: '${path}'" >&2
            return 0
        fi
    fi
    [[ -e "$path" || -L "$path" ]] || return 0
    _wt_move_aside "$caller" "$path"
}

# ---------------------------------------------------------------------------
# _wt_keep_detached_commits <caller> <task_id> <worktree_path> <branch> (private)
#
# Before <caller> clears or removes <worktree_path>: commits only its
# detached HEAD reaches are put on <branch>, or on
# <branch>-detached-<short hash> when the two diverged
# (wake_worktree_keep_detached_commits, wake_worktree_dirty.sh); one stderr
# line names the branch, the count and the tip. KEPT_DETACHED_BRANCH names
# the branch that received them (empty when none). Returns 1 with the
# dual-channel worktree.detached-commits-not-kept refusal, nothing removed,
# when such commits exist (or git cannot tell) and were not put on a branch.
# A worktree on a branch costs one `git symbolic-ref`; a missing path, a
# TESTER's (detached by design) or any other role's costs nothing.
# ---------------------------------------------------------------------------
_wt_keep_detached_commits() {
    local caller="$1" task_id="$2" worktree_path="$3" branch="$4" line=""
    if wake_worktree_keep_detached_commits line "$task_id" "$worktree_path" "$branch"; then
        [[ -z "$line" ]] || echo "worktree.sh: ${caller}: ${line}" >&2
        return 0
    fi
    # BLOCK-WORTHY (docs/blocking-site-census.md): removing the worktree now
    # would leave commits no branch, tag or remote-tracking ref holds to be
    # garbage-collected. Refused before anything is removed.
    pgai_emit_error_contract \
        "worktree.detached-commits-not-kept" \
        "worktree.sh: ${caller}: the worktree '${worktree_path}' (task '${task_id}') is kept and nothing was removed: ${line}." \
        "git -C '${worktree_path}' branch '${branch:-feature/${task_id}}-kept' HEAD"
    # CENSUS-ANCHOR: worktree-detached-commits-not-kept-01
    return 1
}

# ---------------------------------------------------------------------------
# _wt_save_before_replace <task_id> <task_dir> <worktree_path> <dev_tree> (private)
#
# Before create_task_worktree replaces the registered worktree at
# <worktree_path>: its uncommitted changes are saved under
# <task_dir>/artifacts/block-evidence/ (wake_worktree_save_uncommitted; one
# stderr line names the paths saved and the patch). When they cannot all be
# saved, the reason is logged and the worktree is moved aside whole
# (_wt_move_aside) and its registration pruned, so the new worktree takes
# its place and no file of the old one is lost. Returns 1 with the
# dual-channel worktree.uncommitted-not-kept refusal, nothing removed, when
# it can be neither saved nor moved.
# ---------------------------------------------------------------------------
_wt_save_before_replace() {
    local task_id="$1" task_dir="$2" worktree_path="$3" dev_tree="$4"
    wake_worktree_save_uncommitted "$task_dir" "$worktree_path" "worktree.sh: create_task_worktree" >&2 && return 0
    echo "worktree.sh: create_task_worktree: ${WAKE_WORKTREE_KEPT_REASON}" >&2
    if pgai_worktree_path_strictly_inside "$worktree_path" "$(pgai_worktree_base)" \
        && _wt_move_aside create_task_worktree "$worktree_path"; then
        git -C "$dev_tree" worktree prune >/dev/null 2>&1 || true
        return 0
    fi
    # BLOCK-WORTHY (docs/blocking-site-census.md): replacing the worktree now
    # would delete uncommitted work that was neither saved nor moved aside.
    # Refused before anything is removed.
    pgai_emit_error_contract \
        "worktree.uncommitted-not-kept" \
        "worktree.sh: create_task_worktree: the worktree '${worktree_path}' (task '${task_id}') is kept and nothing was removed: its uncommitted changes could not be saved under '${task_dir}/artifacts/block-evidence' and it could not be moved aside." \
        "git -C '${worktree_path}' status --short && mv -T -- '${worktree_path}' '${worktree_path}.leftover-kept' && git -C '${dev_tree}' worktree prune"
    # CENSUS-ANCHOR: worktree-uncommitted-not-kept-01
    return 1
}

# ---------------------------------------------------------------------------
# create_task_worktree <task_id> <rc_branch> <feature_branch> [dev_tree] [resume] [task_dir]
#
# Create a git worktree for the given task at the path resolved by the
# single SOT resolver (pgai_worktree_base):
#   $(pgai_worktree_base)/<task_id>
#
# Resume modes (passed by the wake's worktree stage, wd_setup_task_worktree:
# the task's Block Record 'resume:' value, or for a task with no Block Record
# its ## Resume Mode section -- 'branch' after the wake's time budget stopped
# a dispatch, after the wake's stale-active sweep returned an orphaned task to
# BACKLOG keeping a feature branch holding unmerged commits, or after a reset
# kept such a branch, so the commits that dispatch made are kept -- else
# fresh; the stage passes fresh only when the existing feature branch holds
# no commits of its own, attaching one that does as 'branch'). Called
# directly, fresh still deletes whatever branch it finds:
#   fresh  (default; also an empty argument) — the worktree is checked out on
#          a new local <feature_branch> branched from the local <rc_branch>.
#          A pre-existing <feature_branch> is force-deleted (git branch -D)
#          first, discarding any commits on it.
#   branch — when <feature_branch> already exists locally, the worktree is
#          attached to it unchanged (git worktree add <path> <feature_branch>,
#          no -b, no branch -D), so HEAD is the branch's existing tip and every
#          commit on it is kept. When it does not exist, the worktree is
#          created fresh from <rc_branch> and one stderr line names the
#          missing branch; nothing is deleted.
# The mode is matched case-insensitively with surrounding whitespace
# ignored. Any other value is reported on stderr and handled as 'branch',
# the mode that never deletes a branch.
#
# All git / git-worktree calls use explicit '-C "$dev_tree"' so the operations
# target the canonical dev-tree repository regardless of the caller's CWD.
#
# On success:
#   - Echoes the absolute worktree path to stdout.
#   - Exits 0.
#
# On failure (non-zero exit + diagnostic message on stderr):
#   - dev_tree cannot be resolved (not passed and PGAI_DEV_TREE_PATH unset).
#   - RC branch does not exist locally.
#   - Worktree parent directory cannot be created.
#   - git worktree add fails for any reason.
#
# Arguments:
#   task_id        — unique task identifier (used as worktree directory name)
#   rc_branch      — local RC branch name (e.g. rc/v0.56.0); must exist locally
#   feature_branch — name of the task's feature branch: created in the worktree,
#                    or attached as-is in the branch resume mode when it exists
#                    (e.g. feature/CODER-20260608-052-worktree-lifecycle-helper)
#   dev_tree       — (optional) absolute path to the canonical dev-tree git repo.
#                    When omitted, falls back to $PGAI_DEV_TREE_PATH. One of the
#                    two must be non-empty; the function errors if neither is set.
#                    Pass "" to use the fallback while still passing resume.
#   resume         — (optional) 'fresh' (default) or 'branch'; see Resume modes.
#                    The wake passes 'branch' for a triage requeue whose Block
#                    Record says so, for a task its time budget stopped, and
#                    for any existing feature branch holding commits of its own.
#   task_dir       — (optional) the task's folder. When given and a worktree
#                    git has registered sits at the task's path, its
#                    uncommitted changes are saved under
#                    <task_dir>/artifacts/block-evidence/ before it is
#                    replaced (wake_worktree_save_uncommitted, one stderr line
#                    naming the patch); when they cannot all be saved the
#                    folder is moved aside whole to <path>.leftover-<UTC time>
#                    and the reason and the new place are logged; when it
#                    cannot be moved either, the create is refused
#                    (worktree.uncommitted-not-kept) with nothing removed.
#                    Without it nothing is saved. With no folder at the path
#                    this costs no process start.
#
# Usage:
#   worktree_path=$(create_task_worktree "$TASK_ID" "rc/v0.56.0" "feature/$TASK_ID" "$DEV_TREE") || exit 1
#   # or, when PGAI_DEV_TREE_PATH is exported:
#   worktree_path=$(create_task_worktree "$TASK_ID" "rc/v0.56.0" "feature/$TASK_ID") || exit 1
#   # re-dispatch onto the commits already on the feature branch (a triage
#   # requeue with resume: branch, or a task the wake's time budget stopped):
#   worktree_path=$(create_task_worktree "$TASK_ID" "rc/v0.56.0" "feature/$TASK_ID" "$DEV_TREE" branch) || exit 1
# ---------------------------------------------------------------------------
create_task_worktree() {
    local task_id="$1"
    local rc_branch="$2"
    local feature_branch="$3"
    local dev_tree="${4:-${PGAI_DEV_TREE_PATH:-}}"
    local resume_arg="${5:-}"
    local task_dir="${6:-}"

    # --- Resume mode: liberal read, canonical value ---
    local resume_mode
    resume_mode="$(printf '%s' "$resume_arg" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
    case "$resume_mode" in
        ""|fresh) resume_mode="fresh" ;;
        branch) ;;
        *)
            echo "worktree.sh: create_task_worktree: unrecognised resume mode '${resume_arg}' (expected fresh or branch); keeping any existing feature branch '${feature_branch}' as the branch mode does" >&2
            resume_mode="branch"
            ;;
    esac

    # --- Argument validation ---
    if [[ -z "$task_id" ]]; then
        echo "worktree.sh: create_task_worktree: task_id argument is required" >&2
        return 1
    fi
    if [[ -z "$rc_branch" ]]; then
        echo "worktree.sh: create_task_worktree: rc_branch argument is required" >&2
        return 1
    fi
    if [[ -z "$feature_branch" ]]; then
        echo "worktree.sh: create_task_worktree: feature_branch argument is required" >&2
        return 1
    fi
    if [[ -z "$dev_tree" ]]; then
        echo "worktree.sh: create_task_worktree: dev_tree argument is required (pass as \$4 or set PGAI_DEV_TREE_PATH)" >&2
        return 1
    fi

    # --- Verify the RC branch exists locally in the canonical dev tree ---
    if ! git -C "$dev_tree" rev-parse --verify "refs/heads/${rc_branch}" >/dev/null 2>&1; then
        echo "worktree.sh: create_task_worktree: RC branch '${rc_branch}' does not exist locally in '${dev_tree}'. CM-open-rc may not have completed, or the branch name is wrong." >&2
        return 1
    fi

    # --- Resolve the worktree path via the single SOT resolver ---
    # pgai_worktree_path calls pgai_worktree_base (env > kanban.cfg > default)
    # and appends /<task_id>. pgai_worktree_base mkdir -p's the base for us.
    local worktree_path
    if ! worktree_path="$(pgai_worktree_path "$task_id")"; then
        echo "worktree.sh: create_task_worktree: pgai_worktree_path failed for task '${task_id}'" >&2
        return 1
    fi

    # --- Idempotent teardown before create ---
    # A prior attempt interrupted mid-run (e.g. by a transient 529) may have
    # left a worktree dir and/or feature branch on disk.  Tear them down before
    # (re)creating so a second invocation succeeds rather than failing because
    # 'git worktree add -b' refuses to create a branch that already exists.
    #
    # Order: clear the worktree path first (the branch may be checked out
    # there; _wt_clear_task_worktree_path below); then, in the fresh resume
    # mode only, delete the feature branch.  Mirrors the teardown pattern in
    # reset.sh Step 4 (pgai_reset_agent_task) and the TESTER teardown in
    # pgai_reset_tester_task. Removing the directory loses no commit: commits
    # the worktree made on its branch live on that branch, and commits only
    # its detached HEAD reaches are first put on the feature branch (or on
    # <feature branch>-detached-<short hash> when the two diverged; nothing
    # is removed when that fails). A feature branch that has just received
    # them is attached as in the branch resume mode, since the fresh mode
    # would delete it below. Uncommitted changes in a registered worktree
    # there are saved first when the caller passes the task's folder, or
    # the worktree is moved aside whole (_wt_save_before_replace).
    _wt_keep_detached_commits create_task_worktree "$task_id" "$worktree_path" "$feature_branch" || return 1
    if [[ "$resume_mode" == "fresh" && "${KEPT_DETACHED_BRANCH:-}" == "$feature_branch" ]]; then
        echo "worktree.sh: create_task_worktree: attaching '${feature_branch}', which now holds the detached commits, as the branch resume mode does" >&2
        resume_mode="branch"
    fi
    if [[ -n "$task_dir" && -d "$worktree_path" && ! -L "$worktree_path" ]] \
        && _wt_registered_in "$dev_tree" "$worktree_path"; then
        _wt_save_before_replace "$task_id" "$task_dir" "$worktree_path" "$dev_tree" || return 1
    fi
    _wt_clear_task_worktree_path create_task_worktree "$task_id" "$worktree_path" "$dev_tree" prune || return 1
    # --- Feature branch: attach the existing one (branch mode) or start fresh ---
    # In the branch resume mode an existing feature branch carries work a
    # previous attempt committed; it is attached unchanged below and nothing
    # here deletes, resets or re-creates it. Only the fresh mode deletes.
    local attach_existing_branch=0
    local _fb_exists=0
    if git -C "$dev_tree" rev-parse --verify "refs/heads/${feature_branch}" >/dev/null 2>&1; then
        _fb_exists=1
    fi
    if [[ "$resume_mode" == "branch" && $_fb_exists -eq 1 ]]; then
        attach_existing_branch=1
        local _fb_tip
        _fb_tip="$(git -C "$dev_tree" rev-parse --short "refs/heads/${feature_branch}" 2>/dev/null || echo unknown)"
        echo "worktree.sh: create_task_worktree: resume mode branch: attaching existing feature branch '${feature_branch}' at ${_fb_tip}; the branch is not deleted or re-created" >&2
        # A worktree directory removed without 'git worktree remove' leaves its
        # registration behind, and git refuses to check the branch out again
        # while that stale entry still claims it. Pruning drops only entries
        # whose directory is gone; it never touches a branch or a commit.
        git -C "$dev_tree" worktree prune >/dev/null 2>&1 || true
    elif [[ "$resume_mode" == "branch" ]]; then
        echo "worktree.sh: create_task_worktree: resume mode branch: feature branch '${feature_branch}' does not exist in '${dev_tree}'; creating it fresh from '${rc_branch}' (nothing deleted)" >&2
    elif [[ $_fb_exists -eq 1 ]]; then
        echo "worktree.sh: create_task_worktree: feature branch '${feature_branch}' already exists; deleting before re-create" >&2
        # Use -D (force) because the branch may have been created but never merged —
        # soft -d would refuse it.  This is safe: we are about to recreate the branch
        # from scratch on the RC tip; any prior commits on it are from an interrupted
        # attempt and are intentionally discarded here.
        # Suppress stdout as well as stderr — git branch -D emits
        # "Deleted branch <name> (was <sha>)." to stdout, which the caller
        # captures via $(...) and prepends to the intended worktree path output.
        if ! git -C "$dev_tree" branch -D "$feature_branch" >/dev/null 2>&1; then
            echo "worktree.sh: create_task_worktree: WARNING: could not delete feature branch '${feature_branch}'; will attempt create anyway" >&2
        fi
    fi

    # --- Add the git worktree ---
    # Fresh: -b creates a new branch from rc_branch. Attach: no -b — the
    # existing branch is checked out at its current tip. Either way the
    # worktree is checked out at worktree_path.
    # Explicit -C "$dev_tree" ensures the operation targets the canonical repo,
    # not the caller's CWD.
    #
    # Suppress git's stdout ("Preparing worktree...") to prevent progress chatter
    # from contaminating the path value captured by the caller via $(...).
    # Stderr is intentionally NOT suppressed: git's diagnostic messages
    # (e.g. "fatal: branch already exists") flow to the caller's stderr/cron log
    # so failures are self-diagnosing. The caller captures only stdout, so git's
    # stderr does not contaminate _task_worktree_path.
    #
    # git_worktree_add (git_checkout.sh) counts a worktree git made as made
    # when only the repository's post-checkout hook failed, and says so in one
    # stderr line; a worktree git could not make still fails here.
    local -a _wt_add_args
    if [[ $attach_existing_branch -eq 1 ]]; then
        _wt_add_args=("$worktree_path" "$feature_branch")
    else
        _wt_add_args=(-b "$feature_branch" "$worktree_path" "$rc_branch")
    fi
    if ! git_worktree_add "$dev_tree" "${_wt_add_args[@]}" >/dev/null; then
        echo "worktree.sh: create_task_worktree: git worktree add failed for task '${task_id}' (feature branch: '${feature_branch}', rc branch: '${rc_branch}', resume mode: '${resume_mode}', path: '${worktree_path}', repo: '${dev_tree}')" >&2
        # Clean up a partially created worktree path if it exists.
        if [[ -d "$worktree_path" ]]; then
            git -C "$dev_tree" worktree remove --force "$worktree_path" 2>/dev/null || true
        fi
        return 1
    fi

    # --- Print the worktree path to stdout for the caller to capture ---
    # Use printf instead of echo: printf is immune to word-splitting quirks when
    # the path contains leading dashes or special sequences.
    printf '%s\n' "$worktree_path"
}

# ---------------------------------------------------------------------------
# create_detached_worktree <task_id> <ref> [dev_tree]
#
# Create a git worktree in DETACHED HEAD mode for the given task at the
# path resolved by the single SOT resolver (pgai_worktree_base):
#   $(pgai_worktree_base)/<task_id>
#
# The worktree is checked out at <ref> without creating a new feature branch.
# This is used when a task needs read-only access to a specific commit, tag,
# or branch tip without advancing any branch pointer.
#
# Uses `git worktree add --detach` so no feature branch is created in the
# repository.  All git calls use explicit '-C "$dev_tree"'.
#
# On success:
#   - Echoes the absolute worktree path to stdout.
#   - Exits 0.
#   - HEAD in the worktree points at the commit resolved from <ref>.
#   - No new local branches are created.
#
# An existing worktree or registration at that path (a TESTER worktree kept
# after a BLOCKED run, a previous attempt's residue, or a registration whose
# directory is gone) is replaced, strictly inside the worktree base only --
# see _wt_clear_task_worktree_path.
#
# On failure (non-zero exit + diagnostic message on stderr):
#   - dev_tree cannot be resolved (not passed and PGAI_DEV_TREE_PATH unset).
#   - <ref> does not exist locally.
#   - Something exists at the worktree path whose canonical form is not
#     strictly inside the worktree base (refused; nothing deleted).
#   - Worktree parent directory cannot be created.
#   - git worktree add fails for any reason but a failing post-checkout
#     hook (the worktree git made is kept; git_worktree_add).
#
# Arguments:
#   task_id   — unique task identifier (used as worktree directory name)
#   ref       — any git ref that exists locally (branch, tag, or commit SHA).
#               The worktree HEAD is detached at the commit resolved from ref.
#   dev_tree  — (optional) absolute path to the canonical dev-tree git repo.
#               When omitted, falls back to $PGAI_DEV_TREE_PATH.
#
# Teardown: reuse teardown_task_worktree unchanged.
#
# Usage:
#   wt=$(create_detached_worktree "$TASK_ID" "rc/v0.59.0" "$DEV_TREE") || exit 1
#   # or, when PGAI_DEV_TREE_PATH is exported:
#   wt=$(create_detached_worktree "$TASK_ID" "rc/v0.59.0") || exit 1
# ---------------------------------------------------------------------------
create_detached_worktree() {
    local task_id="$1"
    local ref="$2"
    local dev_tree="${3:-${PGAI_DEV_TREE_PATH:-}}"

    # --- Argument validation ---
    if [[ -z "$task_id" ]]; then
        echo "worktree.sh: create_detached_worktree: task_id argument is required" >&2
        return 1
    fi
    if [[ -z "$ref" ]]; then
        echo "worktree.sh: create_detached_worktree: ref argument is required" >&2
        return 1
    fi
    if [[ -z "$dev_tree" ]]; then
        echo "worktree.sh: create_detached_worktree: dev_tree argument is required (pass as \$3 or set PGAI_DEV_TREE_PATH)" >&2
        return 1
    fi

    # --- Verify the ref exists locally in the canonical dev tree ---
    if ! git -C "$dev_tree" rev-parse --verify "${ref}" >/dev/null 2>&1; then
        echo "worktree.sh: create_detached_worktree: ref '${ref}' does not exist locally in '${dev_tree}'." >&2
        return 1
    fi

    # --- Resolve the worktree path via the single SOT resolver ---
    # pgai_worktree_path calls pgai_worktree_base (env > kanban.cfg > default)
    # and appends /<task_id>. pgai_worktree_base mkdir -p's the base for us.
    local worktree_path
    if ! worktree_path="$(pgai_worktree_path "$task_id")"; then
        echo "worktree.sh: create_detached_worktree: pgai_worktree_path failed for task '${task_id}'" >&2
        return 1
    fi

    # --- Idempotent clear before create ---
    # A TESTER worktree retained on a BLOCKED path, or one an interrupted
    # attempt left, sits at this same path when the task is dispatched again;
    # 'git worktree add' would refuse it with "already exists". Cleared
    # exactly as create_task_worktree does.
    _wt_clear_task_worktree_path create_detached_worktree "$task_id" "$worktree_path" "$dev_tree" || return 1

    # --- Add the git worktree in detached HEAD mode ---
    # --detach: do not create or check out a branch; HEAD is detached at <ref>.
    # --force: with --detach, overrides only git's refusal of a path that is
    # still registered as a worktree whose directory is gone -- this task's
    # own path, just cleared above. Other registrations are not pruned and no
    # branch is involved.
    # Explicit -C "$dev_tree" ensures the operation targets the canonical repo,
    # not the caller's CWD.
    #
    # Redirect BOTH stdout and stderr of git worktree add to /dev/null.
    # git emits progress messages ("Preparing worktree...") on stderr; suppressing
    # only stdout (>/dev/null) allows those messages to leak through to the caller's
    # stderr, which the caller captures via 2>&1 into _task_worktree_path, embedding
    # progress chatter in the dispatch prompt and wake-log lines (--silent).
    # git_worktree_add (git_checkout.sh) counts a worktree git made as made
    # when only the repository's post-checkout hook failed; its one line
    # naming the hook still reaches stderr.
    if ! git_worktree_add --silent "$dev_tree" --force --detach "$worktree_path" "$ref"; then
        echo "worktree.sh: create_detached_worktree: git worktree add --detach failed for task '${task_id}' (ref: '${ref}', path: '${worktree_path}', repo: '${dev_tree}')" >&2
        # Clean up a partially created worktree path if it exists.
        if [[ -d "$worktree_path" ]]; then
            git -C "$dev_tree" worktree remove --force "$worktree_path" 2>/dev/null || true
        fi
        return 1
    fi

    # --- Print the worktree path to stdout for the caller to capture ---
    # Use printf instead of echo: printf is immune to word-splitting quirks when
    # the path contains leading dashes or special sequences.
    printf '%s\n' "$worktree_path"
}

# ---------------------------------------------------------------------------
# _wt_remove_root_cache <root> (private)
#
# Remove the code-graph cache of checkout <root> -- its
# projects/<project>/codegraph/roots/<hash>/ directory and index.tsv line --
# through the builder module's `remove-root` (pgai_agent_kanban.codegraph.builder,
# run through pp_run_ops).
# The project is PP_project_name (exported by pp_load_config), else the
# wake's _CURRENT_PROJECT; with neither, every project's cache is searched.
# The kanban root is KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH.
#
# Runs nothing when no kanban root is set or no cache directory exists for
# the project (or, with no project, for any project). Prints one stderr line
# per cache removed and passes on the module's warning for one it could not
# remove. Always returns 0.
# ---------------------------------------------------------------------------
_wt_remove_root_cache() {
    local root="${1:-}"
    local kanban="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}"
    [[ -n "$root" && -n "$kanban" ]] || return 0
    local project="${PP_project_name:-${_CURRENT_PROJECT:-}}"
    local -a args=(remove-root --root "$root" --kanban-root "$kanban")
    if [[ -n "$project" ]]; then
        [[ -d "${kanban}/projects/${project}/codegraph/roots" ]] || return 0
        args+=(--project "$project")
    else
        compgen -G "${kanban}/projects/*/codegraph/roots" >/dev/null || return 0
    fi
    if ! command -v pp_run_ops >/dev/null 2>&1; then
        # shellcheck source=pp_run_ops.sh
        source "${_WORKTREE_SH_DIR}/pp_run_ops.sh" || return 0
    fi
    local out="" rc=0 line
    out="$(pp_run_ops pgai_agent_kanban.codegraph.builder "${args[@]}" </dev/null)" || rc=$?
    while IFS= read -r line; do
        [[ -n "$line" ]] && echo "worktree.sh: teardown_task_worktree: removed code-graph cache ${line}" >&2
    done <<< "$out"
    if [[ $rc -ne 0 ]]; then
        echo "worktree.sh: teardown_task_worktree: WARNING: code-graph cache removal for '${root}' exited ${rc}; the teardown result is unchanged and cleanup.sh sweeps a cache whose root is gone" >&2
    fi
    return 0
}

# ---------------------------------------------------------------------------
# teardown_task_worktree <task_id> [dev_tree]
#
# Remove the git worktree for the given task.
#
# Path resolution: uses pgai_worktree_existing_path() — the SOT resolver used
# at creation time, falling back to a legacy <override>/<task_id> worktree this
# dev tree has registered — so the removal always targets the correct
# directory.
#
# Detached commits: before the removal, commits only a CODER or WRITER
# worktree's detached HEAD reaches are put on the task's feature branch,
# pp_prefix_branch's feature/<task_id> (or on <branch>-detached-<short hash>
# when the two diverged; _wt_keep_detached_commits). When they cannot be,
# the worktree is kept and the function returns 1.
#
# Removal: 'git worktree remove --force' is the primary mechanism. git
# deletes what it can and drops the registration even when a folder in the
# worktree cannot be deleted (a package cache without write permission, a
# file of another user); when git no longer has the path registered
# (_wt_registered_in) but the folder is still there, it is cleared as a
# leftover inside the worktree base (_wt_clear_leftover: deleted, or moved
# aside to <path>.leftover-<UTC time>). A worktree git still has registered
# (one somebody locked) is never cleared that way. If removal fails
# otherwise, the function logs ERROR to stderr and returns 1.  The caller's
# log line "worktree torn down" appears ONLY after the function returns 0
# and the directory is verified gone.
#
# All git / git-worktree calls use explicit '-C "$dev_tree"' so the operations
# target the canonical dev-tree repository regardless of the caller's CWD.
#
# This function is idempotent: if the worktree does not exist (already removed,
# or never created), it exits 0 without error, after lifting git's lock on
# that path's leftover entry so the prune drops it.
#
# A symlink at the task's path whose target resolves outside the folder
# holding it is refused (worktree.residue.outside-base) and nothing is
# removed: git would follow it and remove the worktree it leads to.
#
# This function does NOT delete the git feature branch.  The feature branch
# must be preserved on the BLOCKED path (see BLOCKED-path policy above).
# On the success path, CODER PHASE 2 deletes the feature branch explicitly
# with 'git branch -d' after a successful merge.
#
# Code-graph cache: once the worktree is gone (removed here, or already
# absent), its root cache under projects/<project>/codegraph/roots/ is
# removed with its index.tsv line (_wt_remove_root_cache). Best-effort: a
# failure prints one warning on stderr and the return code is unchanged.
#
# Arguments:
#   task_id   — the same task_id that was passed to create_task_worktree
#   dev_tree  — (optional) absolute path to the canonical dev-tree git repo.
#               When omitted, falls back to $PGAI_DEV_TREE_PATH. When neither
#               is set, the function attempts the operation without -C
#               and logs a warning to stderr.
#
# Usage:
#   teardown_task_worktree "$TASK_ID" "$DEV_TREE"
#   # or, when PGAI_DEV_TREE_PATH is exported:
#   teardown_task_worktree "$TASK_ID"
# ---------------------------------------------------------------------------
teardown_task_worktree() {
    local task_id="$1"
    local dev_tree="${2:-${PGAI_DEV_TREE_PATH:-}}"

    if [[ -z "$task_id" ]]; then
        echo "worktree.sh: teardown_task_worktree: task_id argument is required" >&2
        return 1
    fi

    if [[ -z "$dev_tree" ]]; then
        echo "worktree.sh: teardown_task_worktree: dev_tree not provided and PGAI_DEV_TREE_PATH unset; git operations may use wrong repository" >&2
        # Non-fatal: continue so teardown remains idempotent, but the caller
        # should always supply the dev_tree for correct CWD-independent behaviour.
    fi

    # --- Resolve the worktree path via the single SOT resolver ---
    # pgai_worktree_existing_path: pgai_worktree_path (env > kanban.cfg >
    # default), or the legacy <override>/<task_id> worktree registered in
    # this dev tree when only that one exists.
    local worktree_path
    if ! worktree_path="$(pgai_worktree_existing_path "$task_id" "$dev_tree")"; then
        echo "worktree.sh: teardown_task_worktree: pgai_worktree_path failed for task '${task_id}'" >&2
        return 1
    fi

    # Helper: run git with explicit repo context when available, else bare git.
    _wt_git() {
        if [[ -n "$dev_tree" ]]; then
            git -C "$dev_tree" "$@"
        else
            git "$@"
        fi
    }

    # --- Idempotency: if the path does not exist, nothing to do ---
    if [[ ! -d "$worktree_path" ]]; then
        # Prune stale worktree metadata even when the directory is gone. prune
        # skips a locked entry (a killed 'git worktree add' leaves git's lock),
        # so this path's lock is lifted first; a symlink is skipped, and a
        # failure (not locked, not registered) is ignored.
        [[ -L "$worktree_path" ]] || _wt_git worktree unlock "$worktree_path" >/dev/null 2>&1 || true
        _wt_git worktree prune 2>/dev/null || true
        _wt_remove_root_cache "$worktree_path"
        return 0
    fi

    # --- A link at the task's entry that leads out of its folder is refused ---
    # git follows a link, so removing it would remove the worktree it leads
    # to, uncommitted files and all. The folder holding the entry is the
    # worktree base (or the override for a worktree in the older place).
    if [[ -L "$worktree_path" ]] && ! pgai_worktree_path_strictly_inside "$worktree_path" "${worktree_path%/*}"; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): the removal would
        # delete a worktree outside the folder this function owns.
        pgai_emit_error_contract \
            "worktree.residue.outside-base" \
            "worktree.sh: teardown_task_worktree: '${worktree_path}' (task '${task_id}') is a symlink whose target does not resolve strictly inside '${worktree_path%/*}'; nothing was removed." \
            "ls -ld -- '${worktree_path}' && realpath -e -- '${worktree_path}' '${worktree_path%/*}'"
        # CENSUS-ANCHOR: worktree-teardown-link-outside-base-01
        return 1
    fi

    # --- Commits only a detached HEAD reaches go on the task's branch first ---
    # The branch name is built as _sweep_gate_unfinalized_done builds it; with
    # no project context to prefix it, the unprefixed name still holds them.
    local _wt_feature_branch
    _wt_feature_branch="$(pp_prefix_branch "${_CURRENT_PROJECT:-${PP_project_name:-}}" "feature/${task_id}" 2>/dev/null)" \
        || _wt_feature_branch="feature/${task_id}"
    _wt_keep_detached_commits teardown_task_worktree "$task_id" "$worktree_path" "$_wt_feature_branch" || return 1

    # --- Remove the worktree ---
    # Use 'git worktree remove' as the primary and only removal mechanism.
    # One --force handles a dirty worktree; a locked one is refused (git
    # needs --force twice), so a worktree somebody locked is kept and this
    # returns 1.
    # Do NOT use '|| true' here: failure must surface as ERROR, not be silenced.
    # A plain rm -rf fallback would hide registration problems; only a folder
    # git has dropped the registration of is cleared, as a leftover.
    if ! _wt_git worktree remove --force "$worktree_path" 2>/dev/null \
        && ! { [[ -n "$dev_tree" && -d "$worktree_path" ]] \
            && ! _wt_registered_in "$dev_tree" "$worktree_path" \
            && _wt_clear_leftover teardown_task_worktree "$worktree_path" "$(pgai_worktree_base)"; }; then
        echo "worktree.sh: teardown_task_worktree: ERROR: 'git worktree remove --force' failed for path '${worktree_path}' (task: '${task_id}'). The worktree may still be registered in .git/worktrees. Manual cleanup required." >&2
        return 1
    fi

    # --- Prune stale worktree administrative files ---
    _wt_git worktree prune 2>/dev/null || true

    # --- Verify removal: assert directory is gone and registration pruned ---
    # Log "torn down" ONLY after verification passes.
    if [[ -d "$worktree_path" ]]; then
        echo "worktree.sh: teardown_task_worktree: ERROR: 'git worktree remove' reported success but '${worktree_path}' still exists on disk. Manual cleanup required." >&2
        return 1
    fi

    _wt_remove_root_cache "$worktree_path"
    return 0
}
