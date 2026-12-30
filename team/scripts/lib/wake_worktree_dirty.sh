#!/usr/bin/env bash
# team/scripts/lib/wake_worktree_dirty.sh
#
# Wake completion-gate helper: the uncommitted paths of a task worktree, with
# untracked Python virtual environments left out. An agent that builds an
# environment to install a project's dependencies and run its tests leaves a
# directory that is not work; counting it would refuse a finished task whose
# repository does not ignore that directory. Also what the wake does with
# that work before it removes a worktree (wake_worktree_save_uncommitted,
# below).
#
# Public entry points
# --------------------
#   wake_worktree_dirty_into DIRTY_VAR LEFT_OUT_VAR WORKTREE [GIT_STATUS_VAR]
#       DIRTY_VAR    = the lines of `git -C WORKTREE status --porcelain
#                      --untracked-files=normal`, one per line as git prints
#                      them, minus each untracked directory that is a virtual
#                      environment; empty when nothing else is uncommitted.
#                      --untracked-files=normal is passed so a wholly untracked
#                      directory is one "dir/" entry whatever the user's or the
#                      repository's status.showUntrackedFiles says ("all" would
#                      list its files one by one, "no" would hide it).
#       LEFT_OUT_VAR = the directories left out, as git names them (".venv/"),
#                      joined with ", "; empty when none was.
#       GIT_STATUS_VAR = (optional) the exit status of that `git status`; a
#                      caller that must tell "clean" from "unreadable" reads it.
#       Writes them through printf -v and prints nothing. Status 0 always: a
#       WORKTREE git cannot read gives two empty answers, as the bare
#       `git status --porcelain || true` it replaces did.
#
#   wake_worktree_save_uncommitted TASK_DIR WORKTREE [LOG_PREFIX]
#       Called before the wake removes the worktree of a closed task, of a
#       task whose session ended without DONE or was interrupted. Saves
#       what this file counts as uncommitted in TASK_DIR/artifacts/block-evidence/
#       as dirty.patch, untracked.txt and dirty.patch.sha256 (the files
#       OVERWATCH writes; the save-uncommitted verb of the block_gate module,
#       run through pp_run_ops, does the saving) and logs one line naming the patch.
#       A patch with the same content as one already saved is not written
#       again. Returns 0 when removing WORKTREE loses nothing (it is clean,
#       gone, or its changes are saved; a worktree whose creation stopped
#       before its index was written holds nothing to save) and 1 when it must
#       stay: git cannot read it, an untracked file is over the save limit or
#       unreadable, a folder is a git repository of its own, or the patch
#       cannot be written. On 1,
#       WAKE_WORKTREE_KEPT_REASON names the worktree and the reason for the
#       caller's one warning; it is empty after a 0. A clean worktree costs
#       one `git status` and starts no Python.
#
#   wake_worktree_keep_detached_commits LINE_VAR TASK_ID WORKTREE BRANCH
#       Called before the completion gate judges a CODER/WRITER task and
#       before a CODER/WRITER worktree is removed. A session can commit with
#       its worktree on no branch; when WORKTREE's HEAD is detached and
#       reaches commits no branch, tag or remote-tracking ref holds, they are
#       put on BRANCH (created, or moved forward), or on
#       BRANCH-detached-<short hash> when the two diverged (`python3 -m
#       pgai_agent_kanban.ops keep_detached_commits`). LINE_VAR gets one line
#       naming the branch, the count and the tip (empty when nothing was put
#       on a branch). KEPT_DETACHED_BRANCH names the branch that received
#       them (empty when none). Returns 1, with LINE_VAR naming the reason,
#       when such commits exist (or git cannot tell) and were not put on a
#       branch; 0 otherwise. Another role's worktree (a TESTER's, detached by
#       design) is never read. Costs one `git symbolic-ref` when the worktree
#       is on a branch and nothing when it is not a folder.
#
# What is left out: an untracked ("??") entry that git reports as a directory
# (trailing "/") and that holds pyvenv.cfg at its top -- the marker `python3 -m
# venv` and virtualenv write, and the one the code graph builder skips
# (_VENV_MARKER, codegraph/builder.py) -- whatever the directory is named.
# Everything else is kept exactly as git printed it, so:
#   * a virtual environment whose tracked files are staged or modified is
#     reported (its entries are "A ", "M " and the like, never "??"); one that
#     is committed and unchanged produces no `git status` line, so nothing is
#     reported for it;
#   * an untracked directory that holds an environment below its top (git
#     prints only the parent, "sub/"), or an untracked symlink to one (git
#     prints no "/"), is still reported.
# A quoted path ("dir with space/") is unquoted for the check when it carries
# no escape; one with an escape is kept.
#
# Dependencies: git on PATH; pp_run_ops (pp_run_ops.sh, sourced from this
# file's directory when absent) for the save; log() when defined, else stderr.
# Sourced by wake_lifecycle.sh when absent.

[[ "${BASH_SOURCE[0]}" == */* ]] && _WAKE_WORKTREE_DIRTY_DIR="${BASH_SOURCE[0]%/*}" || _WAKE_WORKTREE_DIRTY_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_WORKTREE_DIRTY_DIR}/path_builtins.sh"
path_abs_dir_into _WAKE_WORKTREE_DIRTY_DIR "${BASH_SOURCE[0]}"

# ---------------------------------------------------------------------------
# wake_worktree_dirty_into DIRTY_VAR LEFT_OUT_VAR WORKTREE
# ---------------------------------------------------------------------------
wake_worktree_dirty_into() {
  local _wwd_dirty_var="$1" _wwd_left_var="$2" _wwd_root="$3" _wwd_git_var="${4:-}"
  local _wwd_marker="pyvenv.cfg" _wwd_status _wwd_line _wwd_path _wwd_kept="" _wwd_left="" _wwd_git=0
  _wwd_status="$(git -C "$_wwd_root" status --porcelain --untracked-files=normal 2>/dev/null)" || _wwd_git=$?
  while IFS= read -r _wwd_line; do
    [[ -n "$_wwd_line" ]] || continue
    if [[ "$_wwd_line" == '?? '* ]]; then
      _wwd_path="${_wwd_line#'?? '}"
      if [[ "$_wwd_path" == \"*\" && "$_wwd_path" != *\\* ]]; then
        _wwd_path="${_wwd_path:1:${#_wwd_path}-2}"
      fi
      if [[ "$_wwd_path" == */ && "$_wwd_path" != \"* && -f "${_wwd_root}/${_wwd_path}${_wwd_marker}" ]]; then
        _wwd_left+="${_wwd_left:+, }${_wwd_path}"
        continue
      fi
    fi
    _wwd_kept+="${_wwd_kept:+$'\n'}${_wwd_line}"
  done <<< "$_wwd_status"
  printf -v "$_wwd_dirty_var" '%s' "$_wwd_kept"
  printf -v "$_wwd_left_var" '%s' "$_wwd_left"
  [[ -z "$_wwd_git_var" ]] || printf -v "$_wwd_git_var" '%s' "$_wwd_git"
  return 0
}

# ---------------------------------------------------------------------------
# wake_worktree_save_uncommitted TASK_DIR WORKTREE [LOG_PREFIX]
# ---------------------------------------------------------------------------
wake_worktree_save_uncommitted() {
  local _wws_task_dir="${1%/}" _wws_root="$2" _wws_prefix="${3:-wake}"
  local _wws_dirty="" _wws_left="" _wws_git=0 _wws_out="" _wws_rc=0
  WAKE_WORKTREE_KEPT_REASON=""
  [[ -d "$_wws_root" && ! -L "$_wws_root" ]] || return 0
  wake_worktree_dirty_into _wws_dirty _wws_left "$_wws_root" _wws_git
  [[ "$_wws_git" != 0 || -n "$_wws_dirty" ]] || return 0
  # shellcheck source=pp_run_ops.sh
  declare -F pp_run_ops >/dev/null || source "${_WAKE_WORKTREE_DIRTY_DIR}/pp_run_ops.sh"
  _wws_out="$(pp_run_ops pgai_agent_kanban.overwatch.block_gate save-uncommitted --worktree "$_wws_root" \
    --evidence-dir "${_wws_task_dir}/artifacts/block-evidence" </dev/null 2>&1)" || _wws_rc=$?
  if [[ $_wws_rc -ne 0 ]]; then
    WAKE_WORKTREE_KEPT_REASON="worktree ${_wws_root} kept, its uncommitted changes not saved: ${_wws_out:-the save exited ${_wws_rc}}"
    return 1
  fi
  [[ -n "$_wws_out" ]] || return 0
  if declare -F log >/dev/null; then log "${_wws_prefix}: ${_wws_out}"; else printf '%s: %s\n' "$_wws_prefix" "$_wws_out" >&2; fi
  return 0
}

# ---------------------------------------------------------------------------
# wake_worktree_keep_detached_commits LINE_VAR TASK_ID WORKTREE BRANCH
# ---------------------------------------------------------------------------
wake_worktree_keep_detached_commits() {
  local _wkd_line_var="$1" _wkd_task_id="$2" _wkd_root="$3" _wkd_branch="$4" _wkd_out="" _wkd_rc=0
  printf -v "$_wkd_line_var" '%s' ""
  KEPT_DETACHED_BRANCH=""
  case "$_wkd_task_id" in CODER-*|WRITER-*) ;; *) return 0 ;; esac
  [[ -n "$_wkd_root" && -d "$_wkd_root" && ! -L "$_wkd_root" ]] || return 0
  git -C "$_wkd_root" symbolic-ref -q HEAD >/dev/null 2>&1 && return 0
  # shellcheck source=pp_run_ops.sh
  declare -F pp_run_ops >/dev/null || source "${_WAKE_WORKTREE_DIRTY_DIR}/pp_run_ops.sh"
  _wkd_out="$(pp_run_ops pgai_agent_kanban.ops keep_detached_commits "$_wkd_root" "$_wkd_branch" </dev/null 2>&1)" \
    || _wkd_rc=$?
  if [[ $_wkd_rc -ne 0 ]]; then
    printf -v "$_wkd_line_var" '%s' "commits only the detached HEAD of ${_wkd_root} reaches were not put on a branch: ${_wkd_out:-the check exited ${_wkd_rc}}"
    return 1
  fi
  [[ -n "$_wkd_out" ]] || return 0
  local _wkd_kept _wkd_count _wkd_tip
  read -r _wkd_kept _wkd_count _wkd_tip <<< "$_wkd_out"
  KEPT_DETACHED_BRANCH="$_wkd_kept"
  printf -v "$_wkd_line_var" '%s' "${_wkd_count} commit(s) only the detached HEAD of ${_wkd_root} reached put on branch ${_wkd_kept} at ${_wkd_tip}"
  return 0
}
