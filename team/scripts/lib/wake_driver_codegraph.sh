#!/usr/bin/env bash
# team/scripts/lib/wake_driver_codegraph.sh
# Code-graph stage of the shared wake pipeline: once the task's worktree
# exists and before the prompt is emitted, builds or refreshes the code graph
# of the dispatch's checkout root within the build time box and puts the
# graph paragraph beside the prompt's working-directory line; for a pm
# dispatch with an available or partial graph, puts the repo map after it;
# for a coder or writer dispatch whose project's targeted test command holds
# {tests_for_changes}, puts the resolved command on the line after it; for a
# coder dispatch with an available or partial graph, puts the context pack of
# the files and symbols its task README names after those; for a writer or
# tester dispatch with an available or partial graph, puts the doc list of
# what the RC changed after those.
#
# Public entry point
# -------------------
#   wd_codegraph_paragraph
#       Called by _wd_build_task_prompt (wake_driver_prompt.sh) right after
#       it builds _prompt_working_dir_override. The checkout root is:
#         coder, writer  the task worktree (_task_worktree_path)
#         tester         its detached worktree (_task_worktree_path)
#         pm             the project's dev tree (_canonical_dev_tree_path)
#       Every other SUBAGENT (cm, po, overwatch, ...) returns at once: no
#       build, no log line, the prompt byte-for-byte unchanged. A coder,
#       writer, tester or pm dispatch with no root (a git_mode=none
#       workflow, no dev tree configured) gets the one sentence saying so.
#
#       The text comes from the module pgai_agent_kanban.codegraph.dispatch
#       (through pp_run_ops), which runs the build under kanban.cfg
#       [codegraph] dispatch_build_seconds and always exits 0: the full
#       paragraph (state, root, the code-graph.sh verb with --project and
#       --root, the coverage line, the rule) for an available or partial
#       graph, one sentence for an unavailable one. The text is appended to
#       _prompt_working_dir_override on a line of its own (it becomes the
#       whole of it when that is empty, as for pm). The module's stderr
#       lines -- any warning, then the one line
#       `codegraph: <state> root=<path> build=<seconds>s` -- are logged
#       prefixed with the task id.
#
#       Never fails the dispatch, always returns 0. When the module itself
#       cannot run (no python3, an import error) the prompt is left exactly
#       as it was and the log line reads
#       `codegraph: unavailable (the graph call failed with exit status N: ...)`.
#       The build runs with PGAI_TASK_ID unset, so a task id an earlier
#       task in the same batch exported is never charged for it.
#
#       Then, for pm only, when that text is the full paragraph of an
#       available or partial graph (it starts `Code graph: available — ` or
#       `Code graph: partial — `): the same module run with --map reads the
#       dev tree's repo map from the graph just built -- a heading, then the
#       map's lines, ending with its coverage line, never more lines in all
#       than the project's [codegraph] map_budget_lines (project.cfg, then
#       kanban.cfg, default 200; 0 adds nothing) -- and its text is
#       appended to _prompt_working_dir_override after the graph text. Its
#       stderr lines -- any budget warning, then the one line `repo map:
#       <added ...|off ...|not added (<reason>)> root=<path>` -- are logged
#       prefixed with the task id. It runs with PGAI_TASK_ID unset, so no
#       query is charged to the task. An unavailable graph, the no-root
#       sentence and every other role: no call, no line, the prompt as
#       before. When the module cannot run, nothing is appended and the log
#       line reads `repo map: not added (the map call failed with exit
#       status N: ...) root=<path>`.
#
#       Then, for coder and writer only: when the project's [testing]
#       targeted_test_command (pp_targeted_test_command) holds
#       {tests_for_changes}, the module pgai_agent_kanban.codegraph.targeted
#       resolves it for the task worktree -- the impact tests-only list of
#       the worktree's changes since impact's default base, or the
#       placeholder removed when that list is empty, nothing changed, or the
#       graph cannot answer -- and its one prompt line
#       `Targeted test command for this task, with ...: <command>` is
#       appended to _prompt_working_dir_override after the graph text. Its
#       one stderr line `targeted tests: <resolved ...|removed ...: <case>
#       (<reason>)> root=<path>` is logged prefixed with the task id. Like
#       the build it runs with PGAI_TASK_ID unset, so the task's
#       codegraph_queries are not charged. A template without the
#       placeholder, an empty one, or any other role: no call, no line, the
#       prompt byte-for-byte as before. When the module cannot run, the
#       placeholder is removed here and the log line reads
#       `targeted tests: removed {tests_for_changes}: the resolution call
#       failed with exit status N (...) root=<path>`. When this dispatch's
#       graph call failed, or its graph text is not that of an available or
#       partial graph (the build failed or timed out, the no-root sentence),
#       the module is not called: the graph on disk is an earlier build's,
#       so the placeholder is removed here, the prompt line reads `...with
#       {tests_for_changes} removed (graph unavailable): <command>` and the
#       log line `targeted tests: removed {tests_for_changes}: graph
#       unavailable (...) root=<path>`.
#
#       Then, for coder only, when the graph text is the full paragraph of an
#       available or partial graph and the task README (task_readme) exists:
#       the module pgai_agent_kanban.codegraph.dispatch run with --pack reads
#       the files under the worktree and the backticked symbols the graph
#       defines that the README's ## Inputs and ## Required Output name, and
#       prints their context pack -- a heading, then the pack's lines, ending
#       with its coverage line, never more lines in all than the project's
#       [codegraph] pack_budget_lines (project.cfg, then kanban.cfg, default
#       150; 0 adds nothing). A README that names nothing the graph indexes
#       gets nothing. Its text is appended to _prompt_working_dir_override
#       after the graph text and the targeted-test line. Its stderr lines --
#       any budget warning, then the one line `context pack: <added ...|off
#       ...|not added (<reason>)> root=<path>` -- are logged prefixed with the
#       task id. It runs with PGAI_TASK_ID unset, so no query is charged to
#       the task. Every other role, an unavailable graph, the no-root sentence
#       and a missing README: no call, no line, the prompt as before. When the
#       module cannot run, nothing is appended and the log line reads
#       `context pack: not added (the pack call failed with exit status N:
#       ...) root=<path>`.
#
#       Then, for writer and tester only, when the graph text is the full
#       paragraph of an available or partial graph: the module
#       pgai_agent_kanban.codegraph.dispatch run with --doc-list reads, from
#       the task worktree's graph as built, the docs that mention what changed
#       since the merge base of the worktree's HEAD with the project's
#       prefixed main branch -- the heading `Docs that mention this RC's
#       changes:`, one line per doc, the unresolved mentions, then the docs
#       line, never more lines in all than the project's [codegraph]
#       doc_list_budget_lines (project.cfg, then kanban.cfg, default 60; 0
#       adds nothing). An RC with no change yet, no doc mentioning the
#       change, doc_links = false and docs that are not indexed get nothing.
#       Its text is appended to _prompt_working_dir_override after the graph
#       text (and, for writer, the targeted-test line). Its stderr lines --
#       any budget warning, then the one line `doc list: <added N lines|off
#       (...)|not added (<reason>)> root=<path>` -- are logged prefixed with
#       the task id. It runs with PGAI_TASK_ID unset, so no query is charged
#       to the task. Every other role, an unavailable graph and the no-root
#       sentence: no call, no line, the prompt as before. When the module
#       cannot run, nothing is appended and the log line reads `doc list: not
#       added (the doc list call failed with exit status N: ...)
#       root=<path>`.
#
# Contract: called from within _wd_build_task_prompt's frame (itself inside
# process_one_task's); relies on bash's dynamic scoping. Reads: SUBAGENT
# task_id _task_worktree_path _canonical_dev_tree_path _CURRENT_PROJECT
# KANBAN_ROOT TEAM_ROOT LOG_FILE task_readme. Writes: _prompt_working_dir_override (the
# caller's local).
#
# Dependencies: pp_run_ops (pp_run_ops.sh, sourced by wake_driver_invoke.sh
# when not already defined), pgai_mktemp (temp.sh), log() (wake_bootstrap.sh),
# pp_targeted_test_command (project_paths.sh, sourced by wake_bootstrap.sh;
# when it is not defined the targeted-test step is skipped).

_WD_CODEGRAPH_MODULE="pgai_agent_kanban.codegraph.dispatch"
_WD_TARGETED_MODULE="pgai_agent_kanban.codegraph.targeted"
_WD_TARGETED_PLACEHOLDER="{tests_for_changes}"

# ---------------------------------------------------------------------------
# _wd_codegraph_root (private)
# Prints the checkout root this dispatch's graph is built for; empty when the
# dispatch has none. Returns 1 for a SUBAGENT that gets no graph paragraph.
# ---------------------------------------------------------------------------
_wd_codegraph_root() {
  case "${SUBAGENT:-}" in
    coder|writer|tester) printf '%s' "${_task_worktree_path:-}" ;;
    pm) printf '%s' "${_canonical_dev_tree_path:-}" ;;
    *) return 1 ;;
  esac
}

wd_codegraph_paragraph() {
  # The graph text this dispatch got, and whether its graph call failed, set by _wd_codegraph_graph_text for
  # the steps after it.
  local _wd_cg_graph_text="" _wd_cg_graph_failed=""
  _wd_codegraph_graph_text
  _wd_codegraph_repo_map
  _wd_codegraph_targeted_tests
  _wd_codegraph_context_pack
  _wd_codegraph_doc_list
  return 0
}

# ---------------------------------------------------------------------------
# _wd_codegraph_append (private)
# Appends $1 to _prompt_working_dir_override on a line of its own (the whole
# of it when that is empty).
# ---------------------------------------------------------------------------
_wd_codegraph_append() {
  if [[ -n "$_prompt_working_dir_override" ]]; then
    _prompt_working_dir_override+=$'\n'"$1"
  else
    _prompt_working_dir_override="$1"
  fi
}

# ---------------------------------------------------------------------------
# _wd_codegraph_graph_text (private)
# The graph paragraph: build within the box, log its line, append its text.
# ---------------------------------------------------------------------------
_wd_codegraph_graph_text() {
  local _cg_root
  _cg_root="$(_wd_codegraph_root)" || return 0

  local -a _cg_args=(--project "${_CURRENT_PROJECT:-}")
  local _cg_kanban="${KANBAN_ROOT:-${TEAM_ROOT:-}}"
  [[ -n "$_cg_kanban" ]] && _cg_args+=(--kanban-root "$_cg_kanban")
  if [[ -n "$_cg_root" ]]; then
    _cg_args+=(--root "$_cg_root")
  else
    _cg_args+=(--no-root)
  fi

  # stderr is captured to log each line with the task id; with no capture file it goes to the wake log as is.
  local _cg_err _cg_text _cg_rc=0
  _cg_err="$(pgai_mktemp pgai_codegraph_dispatch 2>/dev/null)" || _cg_err=""
  # The command substitution is a subshell, so the unset reaches the build alone.
  _cg_text="$(unset PGAI_TASK_ID; pp_run_ops "$_WD_CODEGRAPH_MODULE" "${_cg_args[@]}" \
    </dev/null 2>>"${_cg_err:-${LOG_FILE:-/dev/null}}")" || _cg_rc=$?

  local _cg_line _cg_tail=""
  if [[ -n "$_cg_err" ]]; then
    while IFS= read -r _cg_line || [[ -n "$_cg_line" ]]; do
      [[ -n "${_cg_line//[[:space:]]/}" ]] || continue
      _cg_tail="$_cg_line"
      [[ $_cg_rc -eq 0 ]] && log "task ${task_id}: ${_cg_line}"
    done < "$_cg_err"
    rm -f "$_cg_err" 2>/dev/null || true
  fi

  if [[ $_cg_rc -ne 0 ]]; then
    _wd_cg_graph_failed=1
    log "task ${task_id}: codegraph: unavailable (the graph call failed with exit status ${_cg_rc}: ${_cg_tail:-no output}) root=${_cg_root:-none} build=0.0s"
    return 0
  fi
  [[ -n "$_cg_text" ]] || return 0
  _wd_cg_graph_text="$_cg_text"
  _wd_codegraph_append "$_cg_text"
  return 0
}

# ---------------------------------------------------------------------------
# _wd_codegraph_repo_map (private)
# pm only, after an available or partial graph paragraph: read the dev tree's
# repo map under map_budget_lines, log its line, append its text.
# ---------------------------------------------------------------------------
_wd_codegraph_repo_map() {
  [[ "${SUBAGENT:-}" == "pm" ]] || return 0
  case "${_wd_cg_graph_text:-}" in
    "Code graph: available — "*|"Code graph: partial — "*) ;;
    *) return 0 ;;
  esac

  local _rm_root="${_canonical_dev_tree_path:-}"
  local -a _rm_args=(--map --project "${_CURRENT_PROJECT:-}" --root "$_rm_root")
  local _rm_kanban="${KANBAN_ROOT:-${TEAM_ROOT:-}}"
  [[ -n "$_rm_kanban" ]] && _rm_args+=(--kanban-root "$_rm_kanban")

  local _rm_err _rm_text _rm_rc=0
  _rm_err="$(pgai_mktemp pgai_codegraph_map 2>/dev/null)" || _rm_err=""
  # As for the build: a subshell, so the unset reaches the map alone and no task is charged.
  _rm_text="$(unset PGAI_TASK_ID; pp_run_ops "$_WD_CODEGRAPH_MODULE" "${_rm_args[@]}" \
    </dev/null 2>>"${_rm_err:-${LOG_FILE:-/dev/null}}")" || _rm_rc=$?

  local _rm_line _rm_tail=""
  if [[ -n "$_rm_err" ]]; then
    while IFS= read -r _rm_line || [[ -n "$_rm_line" ]]; do
      [[ -n "${_rm_line//[[:space:]]/}" ]] || continue
      _rm_tail="$_rm_line"
      [[ $_rm_rc -eq 0 ]] && log "task ${task_id}: ${_rm_line}"
    done < "$_rm_err"
    rm -f "$_rm_err" 2>/dev/null || true
  fi

  if [[ $_rm_rc -ne 0 ]]; then
    log "task ${task_id}: repo map: not added (the map call failed with exit status ${_rm_rc}: ${_rm_tail:-no output}) root=${_rm_root:-none}"
    return 0
  fi
  [[ -n "$_rm_text" ]] || return 0
  _wd_codegraph_append "$_rm_text"
  return 0
}

# ---------------------------------------------------------------------------
# _wd_codegraph_remove_placeholder (private)
# Prints $1 with every {tests_for_changes} removed together with the blanks
# just before it, ends trimmed: the module's own removal, for when it cannot run.
# ---------------------------------------------------------------------------
_wd_codegraph_remove_placeholder() {
  local _rp_text="$1"
  while [[ "$_rp_text" == *[[:blank:]]"$_WD_TARGETED_PLACEHOLDER"* ]]; do
    _rp_text="${_rp_text//[[:blank:]]"$_WD_TARGETED_PLACEHOLDER"/"$_WD_TARGETED_PLACEHOLDER"}"
  done
  _rp_text="${_rp_text//"$_WD_TARGETED_PLACEHOLDER"/}"
  _rp_text="${_rp_text#"${_rp_text%%[![:blank:]]*}"}"
  printf '%s' "${_rp_text%"${_rp_text##*[![:blank:]]}"}"
}

# ---------------------------------------------------------------------------
# _wd_codegraph_graph_unusable (private)
# Returns 0 when this dispatch's graph call failed or its graph text names a
# state other than available or partial: the graph on disk, if any, is one an
# earlier build left, so nothing may be read from it.
# ---------------------------------------------------------------------------
_wd_codegraph_graph_unusable() {
  [[ -n "${_wd_cg_graph_failed:-}" ]] && return 0
  case "${_wd_cg_graph_text:-}" in
    "Code graph: available — "*|"Code graph: partial — "*) return 1 ;;
    "Code graph: "*) return 0 ;;
  esac
  return 1
}

# ---------------------------------------------------------------------------
# _wd_codegraph_targeted_tests (private)
# coder/writer only: resolve {tests_for_changes} in the project's targeted
# test command for the task worktree, log the one line, append the prompt line.
# With no usable graph this dispatch, the placeholder is removed without a call.
# ---------------------------------------------------------------------------
_wd_codegraph_targeted_tests() {
  case "${SUBAGENT:-}" in
    coder|writer) ;;
    *) return 0 ;;
  esac
  declare -F pp_targeted_test_command >/dev/null 2>&1 || return 0
  local _tt_template
  _tt_template="$(pp_targeted_test_command "${_CURRENT_PROJECT:-}" 2>/dev/null)" || return 0
  [[ "$_tt_template" == *"$_WD_TARGETED_PLACEHOLDER"* ]] || return 0

  local _tt_root="${_task_worktree_path:-}"
  if _wd_codegraph_graph_unusable; then
    local _tt_removed
    _tt_removed="$(_wd_codegraph_remove_placeholder "$_tt_template")"
    log "task ${task_id}: targeted tests: removed ${_WD_TARGETED_PLACEHOLDER}: graph unavailable (this dispatch's code-graph build gave no available or partial graph) root=${_tt_root:-none}"
    _wd_codegraph_append "Targeted test command for this task, with ${_WD_TARGETED_PLACEHOLDER} removed (graph unavailable): ${_tt_removed}"
    return 0
  fi

  local -a _tt_args=(--project "${_CURRENT_PROJECT:-}" --template "$_tt_template")
  local _tt_kanban="${KANBAN_ROOT:-${TEAM_ROOT:-}}"
  [[ -n "$_tt_kanban" ]] && _tt_args+=(--kanban-root "$_tt_kanban")
  if [[ -n "$_tt_root" ]]; then
    _tt_args+=(--root "$_tt_root")
  else
    _tt_args+=(--no-root)
  fi

  local _tt_err _tt_text _tt_rc=0
  _tt_err="$(pgai_mktemp pgai_codegraph_targeted 2>/dev/null)" || _tt_err=""
  # As for the build: a subshell, so the unset reaches the resolution alone and no task is charged.
  _tt_text="$(unset PGAI_TASK_ID; pp_run_ops "$_WD_TARGETED_MODULE" "${_tt_args[@]}" \
    </dev/null 2>>"${_tt_err:-${LOG_FILE:-/dev/null}}")" || _tt_rc=$?

  # A run that exits 0 with no prompt line counts as failed, so the log still has exactly one line.
  [[ $_tt_rc -eq 0 && -z "$_tt_text" ]] && _tt_rc=1
  local _tt_line _tt_tail=""
  if [[ -n "$_tt_err" ]]; then
    while IFS= read -r _tt_line || [[ -n "$_tt_line" ]]; do
      [[ -n "${_tt_line//[[:space:]]/}" ]] || continue
      _tt_tail="$_tt_line"
      [[ $_tt_rc -eq 0 ]] && log "task ${task_id}: ${_tt_line}"
    done < "$_tt_err"
    rm -f "$_tt_err" 2>/dev/null || true
  fi

  if [[ $_tt_rc -ne 0 ]]; then
    local _tt_command
    _tt_command="$(_wd_codegraph_remove_placeholder "$_tt_template")"
    log "task ${task_id}: targeted tests: removed ${_WD_TARGETED_PLACEHOLDER}: the resolution call failed with exit status ${_tt_rc} (${_tt_tail:-no output}) root=${_tt_root:-none}"
    _tt_text="Targeted test command for this task, with ${_WD_TARGETED_PLACEHOLDER} removed (the resolution call failed): ${_tt_command}"
  fi
  _wd_codegraph_append "$_tt_text"
  return 0
}

# ---------------------------------------------------------------------------
# _wd_codegraph_context_pack (private)
# coder only, after an available or partial graph paragraph: read the context
# pack of the task README's named files and symbols from the worktree's graph
# under pack_budget_lines, log its line, append its text.
# ---------------------------------------------------------------------------
_wd_codegraph_context_pack() {
  [[ "${SUBAGENT:-}" == "coder" ]] || return 0
  case "${_wd_cg_graph_text:-}" in
    "Code graph: available — "*|"Code graph: partial — "*) ;;
    *) return 0 ;;
  esac
  [[ -n "${task_readme:-}" && -f "$task_readme" ]] || return 0

  local _cp_root="${_task_worktree_path:-}"
  local -a _cp_args=(--pack --task-readme "$task_readme" --project "${_CURRENT_PROJECT:-}" --root "$_cp_root")
  local _cp_kanban="${KANBAN_ROOT:-${TEAM_ROOT:-}}"
  [[ -n "$_cp_kanban" ]] && _cp_args+=(--kanban-root "$_cp_kanban")

  local _cp_err _cp_text _cp_rc=0
  _cp_err="$(pgai_mktemp pgai_codegraph_pack 2>/dev/null)" || _cp_err=""
  # As for the build: a subshell, so the unset reaches the pack alone and no task is charged.
  _cp_text="$(unset PGAI_TASK_ID; pp_run_ops "$_WD_CODEGRAPH_MODULE" "${_cp_args[@]}" \
    </dev/null 2>>"${_cp_err:-${LOG_FILE:-/dev/null}}")" || _cp_rc=$?

  local _cp_line _cp_tail=""
  if [[ -n "$_cp_err" ]]; then
    while IFS= read -r _cp_line || [[ -n "$_cp_line" ]]; do
      [[ -n "${_cp_line//[[:space:]]/}" ]] || continue
      _cp_tail="$_cp_line"
      [[ $_cp_rc -eq 0 ]] && log "task ${task_id}: ${_cp_line}"
    done < "$_cp_err"
    rm -f "$_cp_err" 2>/dev/null || true
  fi

  if [[ $_cp_rc -ne 0 ]]; then
    log "task ${task_id}: context pack: not added (the pack call failed with exit status ${_cp_rc}: ${_cp_tail:-no output}) root=${_cp_root:-none}"
    return 0
  fi
  [[ -n "$_cp_text" ]] || return 0
  _wd_codegraph_append "$_cp_text"
  return 0
}

# ---------------------------------------------------------------------------
# _wd_codegraph_doc_list (private)
# writer and tester only, after an available or partial graph paragraph: read
# the doc list of what the worktree's RC changed from its graph under
# doc_list_budget_lines, log its line, append its text.
# ---------------------------------------------------------------------------
_wd_codegraph_doc_list() {
  case "${SUBAGENT:-}" in
    writer|tester) ;;
    *) return 0 ;;
  esac
  case "${_wd_cg_graph_text:-}" in
    "Code graph: available — "*|"Code graph: partial — "*) ;;
    *) return 0 ;;
  esac

  local _dl_root="${_task_worktree_path:-}"
  local -a _dl_args=(--doc-list --project "${_CURRENT_PROJECT:-}" --root "$_dl_root")
  local _dl_kanban="${KANBAN_ROOT:-${TEAM_ROOT:-}}"
  [[ -n "$_dl_kanban" ]] && _dl_args+=(--kanban-root "$_dl_kanban")

  local _dl_err _dl_text _dl_rc=0
  _dl_err="$(pgai_mktemp pgai_codegraph_doc_list 2>/dev/null)" || _dl_err=""
  # As for the build: a subshell, so the unset reaches the doc list alone and no task is charged.
  _dl_text="$(unset PGAI_TASK_ID; pp_run_ops "$_WD_CODEGRAPH_MODULE" "${_dl_args[@]}" \
    </dev/null 2>>"${_dl_err:-${LOG_FILE:-/dev/null}}")" || _dl_rc=$?

  local _dl_line _dl_tail=""
  if [[ -n "$_dl_err" ]]; then
    while IFS= read -r _dl_line || [[ -n "$_dl_line" ]]; do
      [[ -n "${_dl_line//[[:space:]]/}" ]] || continue
      _dl_tail="$_dl_line"
      [[ $_dl_rc -eq 0 ]] && log "task ${task_id}: ${_dl_line}"
    done < "$_dl_err"
    rm -f "$_dl_err" 2>/dev/null || true
  fi

  if [[ $_dl_rc -ne 0 ]]; then
    log "task ${task_id}: doc list: not added (the doc list call failed with exit status ${_dl_rc}: ${_dl_tail:-no output}) root=${_dl_root:-none}"
    return 0
  fi
  [[ -n "$_dl_text" ]] || return 0
  _wd_codegraph_append "$_dl_text"
  return 0
}
