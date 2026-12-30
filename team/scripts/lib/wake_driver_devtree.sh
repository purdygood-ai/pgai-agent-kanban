#!/usr/bin/env bash
# team/scripts/lib/wake_driver_devtree.sh
# The project dev tree around one dispatch: whether the wake parks it, the
# restore of the branch it found, and whether the pollution sweep may watch
# it. Sourced by wake_driver_worktree.sh (and, guarded, by the invoke and
# finalize stages) so the wake leaves a dev tree an operator works in as it
# found it.
#
# The rules
# ---------
#   Park      Only a dev tree whose HEAD is the task's own source or feature
#             branch, with no uncommitted change to a tracked file, is
#             switched: onto the project's resting branch (<prefix>main), or
#             to a detached HEAD at the same commit when that branch is
#             missing, is the branch to free, or cannot be checked out
#             without overwriting a file (an ignored file included: the
#             checkout runs with --no-overwrite-ignore). Git refuses a task worktree
#             (or the task's own merge) a branch the dev tree has checked
#             out; that is the one reason to park.
#   Alone     A dev tree with uncommitted changes, a detached HEAD, or a
#             branch the kanban did not create (anything but <prefix>main,
#             <prefix>rc/*, <prefix>feature/* and the task's own branches)
#             is never switched, and the pollution sweep does not watch it:
#             files that appear there during the dispatch stay where they
#             are. The log says the dev tree was left alone, and why. The
#             dispatch goes ahead; the task works in its own worktree.
#   Restore   A parked tree is put back on the branch it was found on when
#             the dispatch ends: after the worktree teardown, on each
#             early-exit path, and on a signal -- the wake's exit pre-hook
#             (CLEANUP_ON_EXIT_PRE_HOOK, script_common.sh) is chained so the
#             restore runs after the provider's process group is stopped and
#             before the wake's locks are released. A branch the task's
#             worktree still holds is checked out with
#             --ignore-other-worktrees. A branch that no longer exists (the
#             task merged and deleted its feature branch) falls back to the
#             source branch, then the resting branch, so the tree never ends
#             on a detached HEAD the wake made. Every restore checkout runs
#             with --no-overwrite-ignore: a branch that would overwrite an
#             ignored file is not checked out, the tree stays where it is
#             parked, and the log says it could not return.
#   Hooks     A checkout git made counts as made when only the repository's
#             post-checkout hook failed (git_checkout, git_checkout.sh); the
#             log has one line naming the hook and git's exit status.
#
# Public functions
# ----------------
#   wd_devtree_root_is_sandbox
#       0 when TEAM_ROOT is under /tmp or TMPDIR: an integration sandbox
#       whose dev_tree_path may name the real dev tree, never parked.
#   wd_devtree_branch <tree>
#       Prints the checked-out branch; 1, printing nothing, on a detached
#       HEAD or a tree git cannot read.
#   wd_devtree_is_dirty <tree>
#       0 when a tracked file has a staged or unstaged change, or the status
#       cannot be read; untracked files do not count.
#   wd_devtree_left_alone_reason <tree> <resting> [source] [feature]
#       Prints why the wake must leave <tree> alone and returns 0; returns 1,
#       printing nothing, when the tree is on a kanban branch and clean.
#   wd_devtree_park <task_id> <tree> <resting> <source> [feature]
#       Applies the Park/Alone rules above and records what to restore.
#       Sets the caller's _park_resting_branch (dynamic scope) to the branch
#       parked on. Always returns 0.
#   wd_devtree_restore <label>
#       Restores a parked tree (the Restore rule) and forgets it; a no-op
#       when nothing is parked. Always returns 0.
#   wd_devtree_forget <task_id> <why>
#       Forgets a parked tree without touching it, logging the branch it was
#       found on: for a chain that lost its repo lock, which must not change
#       the shared tree.
#   wd_pollution_pre_snapshot
#       The pollution sweep's pre-task snapshot of _sweep_canonical_tree:
#       sets the caller's _pollution_pre_snapshot / _pollution_snapshot_ok.
#       A tree left alone is not watched (ok stays false).
#   wd_pollution_new_lines <pre_snapshot> <post_snapshot>
#       The porcelain lines <post_snapshot> adds over <pre_snapshot> (whole lines).
#   wd_pollution_sweep
#       The post-task sweep: quarantine, the inbox notice, the tracked-file
#       finding (its own header below). Always returns 0.
#
# Reads the caller's task_id, task_status, SUBAGENT, _task_source_branch,
# _task_feature_branch, _sweep_canonical_tree, _CURRENT_PROJECT, KANBAN_ROOT,
# TEAM_ROOT and log(); uses pgai_temp_dir (temp.sh), pp_run_ops, git_checkout
# (git_checkout.sh, sourced here when not yet defined), and
# pp_prefix_branch and wf_load_plugin / wf_git_mode when defined.

[[ "${BASH_SOURCE[0]}" == */* ]] && _WD_DEVTREE_LIB_DIR="${BASH_SOURCE[0]%/*}" || _WD_DEVTREE_LIB_DIR="."
# shellcheck source=git_checkout.sh
declare -F git_checkout >/dev/null || source "${_WD_DEVTREE_LIB_DIR}/git_checkout.sh"

# What a parked tree is restored to. Globals, not process_one_task locals,
# so the exit pre-hook reads them whatever frame a signal lands in.
declare -g _WD_DEVTREE_PATH="${_WD_DEVTREE_PATH:-}" _WD_DEVTREE_RESTORE_BRANCH="${_WD_DEVTREE_RESTORE_BRANCH:-}"
declare -g _WD_DEVTREE_SOURCE="${_WD_DEVTREE_SOURCE:-}" _WD_DEVTREE_RESTING="${_WD_DEVTREE_RESTING:-}"
declare -g _WD_DEVTREE_TASK="${_WD_DEVTREE_TASK:-}" _WD_DEVTREE_PRIOR_HOOK="${_WD_DEVTREE_PRIOR_HOOK:-}"
declare -g _WD_DEVTREE_HOOK_CHAINED="${_WD_DEVTREE_HOOK_CHAINED:-}"

wd_devtree_root_is_sandbox() {
  local _sys_tmp="${TMPDIR:-/tmp}"
  _sys_tmp="${_sys_tmp%/}"
  [[ -n "${TEAM_ROOT:-}" ]] || return 1
  [[ "$TEAM_ROOT" == /tmp/* || "$TEAM_ROOT" == /tmp || "$TEAM_ROOT" == "${_sys_tmp}/"* || "$TEAM_ROOT" == "$_sys_tmp" ]]
}

wd_devtree_branch() {
  local _b
  _b="$(git -C "$1" symbolic-ref -q --short HEAD 2>/dev/null)" || return 1
  [[ -n "$_b" ]] || return 1
  printf '%s\n' "$_b"
}

wd_devtree_is_dirty() {
  local _st
  _st="$(git -C "$1" status --porcelain=v1 --untracked-files=no 2>/dev/null)" || return 0
  [[ -n "$_st" ]]
}

# _wd_devtree_is_kanban_branch <branch> <resting> [source] [feature]
_wd_devtree_is_kanban_branch() {
  local _b="$1" _resting="$2" _prefix="${2%main}"
  [[ "$_b" == "$_resting" || ( -n "${3:-}" && "$_b" == "$3" ) || ( -n "${4:-}" && "$_b" == "$4" ) ]] && return 0
  [[ "$_b" == "${_prefix}rc/"* || "$_b" == "${_prefix}feature/"* ]]
}

wd_devtree_left_alone_reason() {
  local _tree="$1" _resting="$2" _source="${3:-}" _feature="${4:-}" _head
  if ! _head="$(wd_devtree_branch "$_tree")"; then
    printf 'its HEAD is detached, not on a branch the kanban created\n'
    return 0
  fi
  if ! _wd_devtree_is_kanban_branch "$_head" "$_resting" "$_source" "$_feature"; then
    printf 'it is on branch %s, which the kanban did not create\n' "$_head"
    return 0
  fi
  if wd_devtree_is_dirty "$_tree"; then
    printf 'it has uncommitted changes on branch %s\n' "$_head"
    return 0
  fi
  return 1
}

# _wd_devtree_resting <project>: the project's resting branch, "main" when unresolvable.
_wd_devtree_resting() {
  local _r=""
  if declare -F pp_prefix_branch >/dev/null; then
    _r="$(pp_prefix_branch "${1:-}" "main" 2>/dev/null)" || _r=""
  fi
  printf '%s\n' "${_r:-main}"
}

# _wd_devtree_exit_hook <exit_code>: the restore, then whatever pre-hook was registered before it.
_wd_devtree_exit_hook() {
  wd_devtree_restore "stopped by a signal or exit" || true
  if [[ -n "${_WD_DEVTREE_PRIOR_HOOK:-}" ]]; then
    "$_WD_DEVTREE_PRIOR_HOOK" "$@" || true
  fi
}

_wd_devtree_chain_exit_hook() {
  [[ -z "${_WD_DEVTREE_HOOK_CHAINED:-}" ]] || return 0
  _WD_DEVTREE_HOOK_CHAINED=1
  if [[ "${CLEANUP_ON_EXIT_PRE_HOOK:-}" != "_wd_devtree_exit_hook" ]]; then
    _WD_DEVTREE_PRIOR_HOOK="${CLEANUP_ON_EXIT_PRE_HOOK:-}"
  fi
  CLEANUP_ON_EXIT_PRE_HOOK=_wd_devtree_exit_hook
}

wd_devtree_park() {
  local _task="$1" _tree="$2" _resting="$3" _source="$4" _feature="${5:-}" _head="" _why=""
  [[ -n "$_tree" && -e "$_tree/.git" ]] || return 0
  if ! _head="$(wd_devtree_branch "$_tree")" \
      || [[ "$_head" != "$_source" && ( -z "$_feature" || "$_head" != "$_feature" ) ]]; then
    if _why="$(wd_devtree_left_alone_reason "$_tree" "$_resting" "$_source" "$_feature")"; then
      log "task ${_task}: dev tree ${_tree} left alone: ${_why}; not switched, not watched by the pollution sweep (the task works in its own worktree)"
    else
      log "task ${_task}: dev tree ${_tree} is on ${_head}, not the task's source or feature branch; not parked"
    fi
    return 0
  fi
  if wd_devtree_is_dirty "$_tree"; then
    log "task ${_task}: dev tree ${_tree} left alone: it has uncommitted changes on branch ${_head}; not switched, not watched by the pollution sweep (the task works in its own worktree)"
    return 0
  fi
  local _parked=""
  if [[ "$_resting" != "$_head" ]] && git_checkout --silent "$_tree" -q --no-overwrite-ignore "$_resting" 2>/dev/null; then
    _parked="$_resting"
  elif ! git_checkout --silent "$_tree" -q --detach 2>/dev/null; then
    log "task ${_task}: WARNING: could not park dev tree ${_tree} off ${_head}; worktree creation or the task's merge may fail while ${_head} is checked out there"
    return 0
  fi
  _wd_devtree_log_hook_note "$_task"
  _park_resting_branch="$_parked"
  _WD_DEVTREE_PATH="$_tree"; _WD_DEVTREE_RESTORE_BRANCH="$_head"; _WD_DEVTREE_TASK="$_task"
  _WD_DEVTREE_SOURCE="$_source"; _WD_DEVTREE_RESTING="$_resting"
  _wd_devtree_chain_exit_hook
  log "task ${_task}: canonical dev tree parked on ${_parked:-<detached>} (was: ${_head}); ${_head} is restored when the dispatch ends"
  return 0
}

# _wd_devtree_log_hook_note <task>: logs the line git_checkout left when only the
# repository's post-checkout hook failed; nothing otherwise.
_wd_devtree_log_hook_note() {
  [[ -z "${GIT_CHECKOUT_HOOK_NOTE:-}" ]] || log "task ${1}: ${GIT_CHECKOUT_HOOK_NOTE}"
  return 0
}

# _wd_devtree_checkout <tree> <branch> [task]: plain, then past another worktree holding it;
# never over an ignored file the branch tracks (the checkout fails instead).
_wd_devtree_checkout() {
  git -C "$1" show-ref -q --verify "refs/heads/$2" 2>/dev/null || return 1
  if git_checkout --silent "$1" -q --no-overwrite-ignore "$2" 2>/dev/null \
      || git_checkout --silent "$1" -q --no-overwrite-ignore --ignore-other-worktrees "$2" 2>/dev/null; then
    _wd_devtree_log_hook_note "${3:-}"
    return 0
  fi
  return 1
}

wd_devtree_restore() {
  local _label="${1:-}" _want="${_WD_DEVTREE_RESTORE_BRANCH:-}"
  [[ -n "$_want" ]] || return 0
  local _tree="$_WD_DEVTREE_PATH" _task="$_WD_DEVTREE_TASK" _cand _now=""
  local -a _fallbacks=("$_WD_DEVTREE_SOURCE" "$_WD_DEVTREE_RESTING")
  # Forgotten first: a signal landing mid-restore re-enters through the exit hook.
  _WD_DEVTREE_RESTORE_BRANCH=""
  if _wd_devtree_checkout "$_tree" "$_want" "$_task"; then
    log "task ${_task}: canonical dev tree HEAD restored to ${_want} (${_label})"
    return 0
  fi
  local _why="a checkout of it failed"
  git -C "$_tree" show-ref -q --verify "refs/heads/${_want}" 2>/dev/null || _why="it is no longer a branch (merged and deleted)"
  for _cand in "${_fallbacks[@]}"; do
    [[ -n "$_cand" && "$_cand" != "$_want" ]] || continue
    if _wd_devtree_checkout "$_tree" "$_cand" "$_task"; then
      log "task ${_task}: dev tree ${_tree} could not return to ${_want}: ${_why}; left on ${_cand} instead (${_label})"
      return 0
    fi
  done
  _now="$(wd_devtree_branch "$_tree")" || _now=""
  log "task ${_task}: WARNING: dev tree ${_tree} could not return to ${_want}: ${_why}; it is on ${_now:-a detached HEAD} (${_label}). Restore it with: git -C ${_tree} checkout ${_want}"
  return 0
}

wd_devtree_forget() {
  [[ -n "${_WD_DEVTREE_RESTORE_BRANCH:-}" ]] || return 0
  log "task ${1}: dev tree ${_WD_DEVTREE_PATH} left parked (${2}); it was on ${_WD_DEVTREE_RESTORE_BRANCH}: git -C ${_WD_DEVTREE_PATH} checkout ${_WD_DEVTREE_RESTORE_BRANCH}"
  _WD_DEVTREE_RESTORE_BRANCH=""
  return 0
}

wd_pollution_pre_snapshot() {
  _pollution_pre_snapshot=""
  _pollution_snapshot_ok=false
  local _tree="${_sweep_canonical_tree:-}" _why=""
  if [[ -d "$_tree" ]]; then
    if [[ -z "${_WD_DEVTREE_RESTORE_BRANCH:-}" ]] && _why="$(wd_devtree_left_alone_reason "$_tree" \
        "$(_wd_devtree_resting "${_CURRENT_PROJECT:-}")" "${_task_source_branch:-}" "${_task_feature_branch:-}")"; then
      log "INFO: pollution sweep: dev tree ${_tree} left alone (${_why}); files that appear there are not moved"
      return 0
    fi
    if _pollution_pre_snapshot="$(git -C "$_tree" status --porcelain=v1 --untracked-files=all 2>/dev/null)"; then
      _pollution_snapshot_ok=true
    else
      log "WARNING: pollution sweep: pre-task snapshot failed for ${task_id:-}; sweep disabled for this task"
    fi
    return 0
  fi
  # No dev tree: intentional for a git_mode=none workflow or no dev_tree_path
  # configured (info); WARNING only for a git-workflow project whose
  # configured dev_tree_path does not resolve.
  local _git_mode="${WF_MANIFEST_GIT_MODE:-}"
  if [[ -z "$_git_mode" && -n "${PP_workflow_type:-}" ]] && declare -F wf_load_plugin >/dev/null \
      && wf_load_plugin "${PP_workflow_type}" 2>/dev/null; then
    _git_mode="$(wf_git_mode)"
  fi
  if [[ -z "$_tree" || "${_git_mode:-rw}" == "none" ]]; then
    log "INFO: pollution sweep: no dev tree configured for this project (${PP_workflow_type:-release} workflow; git_mode=${_git_mode:-unknown}); snapshot not applicable"
  else
    log "WARNING: pollution sweep: canonical dev tree '${_tree}' not found; pre-task snapshot skipped"
  fi
  return 0
}

# wd_pollution_new_lines <pre> <post>: each non-empty porcelain line of <post> not a WHOLE
# line of <pre> (grep -xF: a substring match hid '?? a/b.md' behind '?? a/b.md.bak').
wd_pollution_new_lines() {
  local _line
  while IFS= read -r _line; do
    [[ -n "$_line" ]] && ! grep -qxF -- "$_line" <<< "$1" 2>/dev/null && printf '%s\n' "$_line"
  done <<< "$2"
  return 0
}

# _wd_pollution_unquote_into <var> <path>: set <var> to <path> as it is on
# disk. git status prints a name with a space, a byte outside ASCII or a
# control character in double quotes with C-style escapes; those are undone
# here (builtins only). The snapshots keep git's form, one line per entry,
# so a name with a line break never splits in two.
_wd_pollution_unquote_into() {
  local _uq="$2"
  if [[ ${#_uq} -ge 2 && "$_uq" == \"*\" ]]; then
    _uq="${_uq:1:${#_uq}-2}"
    _uq="${_uq//\\\"/\"}"
    printf -v _uq '%b' "$_uq"
  fi
  printf -v "$1" '%s' "$_uq"
}

# wd_pollution_sweep: the post-task half of the pollution sweep. Compares
# _sweep_canonical_tree's porcelain state against _pollution_pre_snapshot
# (a no-op unless _pollution_snapshot_ok is true). New untracked files are
# moved to <temp root>/pollution/<task>/ and the project's operator-inbox
# notice is written (quarantine_notice.py; the temp purge keeps pollution/
# while it is open). Tracked modifications during a git-read-only task
# (tester, pm, po) log an ERROR and are appended to the task's Summary
# (_wd_append_summary_finding, wake_driver_finalize.sh); CM is exempt.
# Best-effort: a failure logs a WARNING and never blocks or fails the task.
wd_pollution_sweep() {
  [[ "${_pollution_snapshot_ok:-false}" == "true" ]] || return 0
  {
    local _pollution_post_snapshot=""
    local _pollution_sweep_err=0
    _pollution_post_snapshot="$(git -C "${_sweep_canonical_tree}" status --porcelain=v1 --untracked-files=all 2>/dev/null)" || _pollution_sweep_err=1
    if [[ $_pollution_sweep_err -ne 0 ]]; then
      log "WARNING: pollution sweep: post-task snapshot failed for ${task_id}; sweep skipped"
    else
      # Build sorted lists of pre/post lines to diff.
      local _new_untracked=()
      local _modified_tracked=()
      local _pol_line _pol_xy _pol_path
      # Only the lines the task added (wd_pollution_new_lines: whole-line compare).
      while IFS= read -r _pol_line; do
        [[ -z "$_pol_line" ]] && continue
        _pol_xy="${_pol_line:0:2}"
        _pol_path="${_pol_line:3}"
        case "$_pol_xy" in
          "??") _wd_pollution_unquote_into _pol_path "$_pol_path"
                _new_untracked+=( "$_pol_path" ) ;;     # new untracked file/dir: quarantine candidate
          *)    _modified_tracked+=( "$_pol_path" ) ;;  # tracked file with a new/changed status
        esac
      done < <(wd_pollution_new_lines "$_pollution_pre_snapshot" "$_pollution_post_snapshot")

      # --- Handle new untracked files: quarantine ---
      if [[ ${#_new_untracked[@]} -gt 0 ]]; then
        local _pol_quarantine_root
        _pol_quarantine_root="$(pgai_temp_dir)/pollution/${task_id}"
        mkdir -p "$_pol_quarantine_root" 2>/dev/null || true
        local _pol_src _pol_dst _pol_dst_dir _pol_moved=()
        for _pol_src in "${_new_untracked[@]}"; do
          # Strip trailing slash (directories show as "path/" in porcelain).
          _pol_src="${_pol_src%/}"
          local _pol_abs_src="${_sweep_canonical_tree}/${_pol_src}"
          _pol_dst="${_pol_quarantine_root}/${_pol_src}"
          _pol_dst_dir="$(dirname "$_pol_dst")"
          if [[ -e "$_pol_abs_src" ]]; then
            mkdir -p "$_pol_dst_dir" 2>/dev/null && \
              mv "$_pol_abs_src" "$_pol_dst" 2>/dev/null && \
              _pol_moved+=( "$_pol_src" ) || \
              log "WARNING: pollution sweep: could not quarantine '${_pol_src}' for task ${task_id}"
          else
            log "WARNING: pollution sweep: could not quarantine '${_pol_src}' for task ${task_id}: git listed it, but it is not in the dev tree"
          fi
        done
        if [[ ${#_pol_moved[@]} -gt 0 ]]; then
          local _pol_names
          _pol_names="$(printf ' %s' "${_pol_moved[@]}")"
          log "WARNING: pollution sweep: task ${task_id} (agent ${SUBAGENT}) left untracked file(s) in dev tree; quarantined to ${_pol_quarantine_root}:${_pol_names}"
          # The project's operator-inbox notice; the temp purge keeps pollution/ while it is open.
          log "$(pp_run_ops pgai_agent_kanban.cleanup.quarantine_notice notify --dir "${_pol_quarantine_root%/*}" --project "${_CURRENT_PROJECT:-}" \
            --task "$task_id" --dev-tree "$_sweep_canonical_tree" --kanban-root "${KANBAN_ROOT:-${TEAM_ROOT:-}}" 2>&1)"
        fi
      fi

      # --- Handle tracked modifications during git-read-only tasks ---
      # Git-read-only agents: tester, pm, po.  CM is exempt.
      if [[ ${#_modified_tracked[@]} -gt 0 ]]; then
        case "$SUBAGENT" in
          tester|pm|po)
            local _mod_names
            _mod_names="$(printf ' %s' "${_modified_tracked[@]}")"
            log "ERROR: pollution sweep: task ${task_id} (agent ${SUBAGENT}) modified tracked file(s) in dev tree:${_mod_names}"
            # Record the finding in the task's status.md Summary (append, best-effort).
            _wd_append_summary_finding "${task_status}" \
              "POLLUTION SWEEP WARNING: agent ${SUBAGENT} modified tracked file(s) during this task:${_mod_names}" \
              || log "WARNING: pollution sweep: could not append finding to ${task_status}"
            ;;
          *)
            # CM (and other agents): exempt from tracked-file check.
            ;;
        esac
      fi
    fi
  } 2>/dev/null || log "WARNING: pollution sweep: sweep error for task ${task_id}; task result is unaffected"
  return 0
}
