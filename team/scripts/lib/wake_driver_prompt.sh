#!/usr/bin/env bash
# team/scripts/lib/wake_driver_prompt.sh
# Prompt stage of the shared wake pipeline: composes the dispatch prompt body
# -- the opening sentence, the governance sentence (and, with [providers]
# stack_in_system_prompt, the stack file), the task paths, the
# working-directory override with, for a tester, the integration test level
# line and then the code-graph paragraph beside it, the scratch line, the
# autonomy paragraph and the role reminder, then the optional verbose-mode
# and documentation-feedback-mode blocks. Sourced by
# wake_driver_invoke.sh itself (self-located, so the builder is defined
# whether the invoke stage is loaded through wake_driver.sh or sourced on its
# own by a test), and kept separate so the invoke stage stays under the
# engine-decomposition line ceiling (team/scripts/lint_engine_size_dupe.py).
#
# Public entry point
# -------------------
#   _wd_build_task_prompt
#       Called by wd_invoke_task (wake_driver_invoke.sh) before the WORKING
#       transition. Writes wd_invoke_task's `prompt`,
#       `_wd_prompt_sans_telemetry`, `_wd_prompt_sans_stack`,
#       `_wd_prompt_sans_stack_telemetry` and `_wd_telemetry_gate_active`
#       locals through bash dynamic scoping, and the PROVIDER_STACK_FILE
#       global; echoes nothing.
#
# The governance sentence follows [providers] stack_in_system_prompt. False
# -- also absent, invalid, or a provider lib without provider_stack_file --
# reads "Before starting, read the governance stack: <list>. The role file
# is your procedure." True, with the provider's stack file written to
# <task dir>/logs/governance-stack.md, reads "Your governance stack — <list>
# — is already in your system prompt; do not read those files. The role
# file is your procedure."; <list> is the composer's sentence either way.
# `_wd_prompt_sans_stack` is the body as the key false builds it, for a call
# that has to go without the stack file (wake_driver_stack_fallback.sh), and
# `_wd_prompt_sans_stack_telemetry` the same without the
# documentation-feedback block. After the CLI has refused the stack flag in
# this wake batch (the batch memo, wd_stack_flag_refused_this_batch), the key
# reads false for every later dispatch of the batch.
#
# The opening sentence (wd_prompt_opening, wake_driver_prompt_files.sh)
# follows [providers] prompt_files as wd_prompt_files_enabled answers it: true --
# also an absent key, an invalid value, or a shell without config_loader.sh --
# opens "You are the <role> agent for the kanban task at <task dir>.";
# false opens "Use the <role> subagent to process the kanban task at <task
# dir>.", and the whole body is then the argv-delivery prompt byte for byte.
#
# Dependencies (defined before this function runs): wd_codegraph_paragraph
# and _wd_codegraph_append (wake_driver_codegraph.sh), _wd_build_governance_line
# (wake_governance_composer.sh) -- both files self-sourced by
# wake_driver_invoke.sh -- pp_integration_tests (project_paths.sh, sourced by
# wake_bootstrap.sh), wake_bracket_compute_temp_subtree (wake_bracket.sh),
# _resolve_training_gate, _note_switch_read and log() (wake_bootstrap.sh), and wd_prompt_files_enabled / wd_prompt_opening
# (wake_driver_prompt_files.sh, also self-sourced by wake_driver_invoke.sh);
# config_stack_in_system_prompt_enabled (config_loader.sh),
# provider_stack_file (the provider lib) and wd_stack_flag_refused_this_batch /
# wd_stack_flag_refused_memo (wake_driver_stack_fallback.sh) when defined.
# Reads wd_invoke_task's (process_one_task's) variables: task_id task_dir
# task_readme task_status task_log_dir task_artifact_dir role SUBAGENT
# _task_worktree_path _task_feature_branch _debug_gate _CURRENT_PROJECT
# TEAM_ROOT KANBAN_ROOT role_reminder project_readme_line.

# ---------------------------------------------------------------------------
# _wd_integration_level_line (private)
# tester only: appends the integration test level line to
# _prompt_working_dir_override on a line of its own, through the append the
# code-graph stage uses (_wd_codegraph_append), so it sits directly after the
# working-directory line and before the code-graph paragraph. The level is
# pp_integration_tests for _CURRENT_PROJECT (off, standard or full; standard
# when the key is absent, invalid or unreadable, with any warning on stderr).
# Every other SUBAGENT returns at once: no read, the prompt byte for byte
# unchanged. Reporting only: the line informs the tester and nothing reads it.
# ---------------------------------------------------------------------------
_wd_integration_level_line() {
  [[ "${SUBAGENT:-}" == "tester" ]] || return 0
  local _level
  _level="$(pp_integration_tests "${_CURRENT_PROJECT:-}")" || _level="standard"
  _wd_codegraph_append "Integration test level for this release: ${_level:-standard} (project.cfg [testing] integration_tests). Run the certification command for this level; report the level and the tests it left out."
  return 0
}

# ---------------------------------------------------------------------------
# _wd_governance_stack_delivery (private)
# Clears PROVIDER_STACK_FILE, then, when [providers] stack_in_system_prompt
# reads true (config_stack_in_system_prompt_enabled) and the provider lib
# defines provider_stack_file (provider_claude.sh does, provider_codex.sh
# does not), has it write ${task_log_dir}/governance-stack.md from
# _wd_governance_stack_files and set PROVIDER_STACK_FILE to it. A key that is
# false, absent or invalid, a shell without config_loader.sh, a provider
# without the function, a CLI that refused the flag earlier in this wake
# batch (the batch memo; logged once per dispatch), or a stack file that
# cannot be written leaves it blank: no file, no flag, and the body keeps the
# read sentence. Returns 0.
# ---------------------------------------------------------------------------
_wd_governance_stack_delivery() {
  PROVIDER_STACK_FILE=""
  declare -F config_stack_in_system_prompt_enabled >/dev/null 2>&1 || return 0
  [[ "$(config_stack_in_system_prompt_enabled)" == "true" ]] || return 0
  declare -F provider_stack_file >/dev/null 2>&1 || return 0
  (( ${#_wd_governance_stack_files[@]} > 0 )) || return 0
  if declare -F wd_stack_flag_refused_this_batch >/dev/null 2>&1 && wd_stack_flag_refused_this_batch; then
    log "task ${task_id}: [providers] stack_in_system_prompt reads false for this dispatch: the CLI refused --append-subagent-system-prompt-file earlier in this wake batch ($(wd_stack_flag_refused_memo)); the role agent reads its governance stack itself"
    return 0
  fi
  mkdir -p "${task_log_dir}" 2>/dev/null || true
  provider_stack_file "${task_id}" "${LOG_FILE:-/dev/null}" "${task_log_dir}/governance-stack.md" \
    "${_wd_governance_stack_files[@]}" || PROVIDER_STACK_FILE=""
  return 0
}

# ---------------------------------------------------------------------------
# _wd_build_task_prompt (private)
# Builds the `prompt` variable (process_one_task's local), including the working-directory
# override line with the tester's level line (_wd_integration_level_line) and the
# code-graph paragraph (wd_codegraph_paragraph) beside it, the
# verbose-mode progress-logging block, and the documentation-feedback-mode block.
# ---------------------------------------------------------------------------
_wd_build_task_prompt() {
  # Build the working-directory override line for the prompt.
  # For git-workflow CODER/WRITER tasks: the agent works in the isolated worktree
  # with a feature branch.  For TESTER: the agent works in a detached worktree;
  # no feature branch is mentioned.
  local _prompt_working_dir_override=""
  if [[ -n "$_task_worktree_path" ]]; then
    if [[ "$SUBAGENT" == "tester" ]]; then
      _prompt_working_dir_override="IMPORTANT: The working directory for this task is the isolated git worktree at ${_task_worktree_path} (not the path listed in the task README's ## Working Directory field). The worktree is checked out in detached HEAD mode at the RC branch. All source reads and test runs must happen inside ${_task_worktree_path}. Do NOT create a feature branch. PGAI_DEV_TREE_PATH has been set to ${_task_worktree_path} for the duration of this task."
    else
      _prompt_working_dir_override="IMPORTANT: The working directory for this task is the isolated git worktree at ${_task_worktree_path} (not the path listed in the task README's ## Working Directory field, and whatever its ## Git Repo field says — 'none' there means no remote, not no git). All source-tree edits must happen inside ${_task_worktree_path}. The feature branch ${_task_feature_branch} is already checked out there; merge it --no-ff into the source branch and delete it with -d before you set DONE."
    fi
  fi
  _wd_integration_level_line
  wd_codegraph_paragraph

  # Resolve the per-project temp subtree at dispatch time so the emitted prompt
  # contains the absolute path rather than an unexpanded variable reference.
  local _project_temp_subtree
  _project_temp_subtree="$(wake_bracket_compute_temp_subtree "${_CURRENT_PROJECT:-}")"

  # Resolve the governance read list for the dispatched role from its
  # read-order manifest (read-order/${SUBAGENT}.txt) so that adding a
  # document to a role's wake is a manifest edit, not a code change here.
  # See _wd_build_governance_line's own header (wake_governance_composer.sh)
  # for the fallback and project-readme-splice behavior. The composer also
  # fills _wd_governance_stack_files with the same files in reading order.
  local _wd_governance_line=""
  local -a _wd_governance_stack_files=()
  _wd_build_governance_line "$SUBAGENT" "$role" "$TEAM_ROOT" "$project_readme_line"

  # The governance sentence: the agent reads the stack itself, unless the
  # provider put it in the system prompt (_wd_governance_stack_delivery).
  local _wd_governance_read="Before starting, read the governance stack: ${_wd_governance_line}. The role file is your procedure."
  local _wd_governance_sentence="$_wd_governance_read"
  _wd_governance_stack_delivery
  if [[ -n "${PROVIDER_STACK_FILE:-}" ]]; then
    _wd_governance_sentence="Your governance stack — ${_wd_governance_line} — is already in your system prompt; do not read those files. The role file is your procedure."
  fi

  # The opening sentence: the role agent reads the body itself unless
  # [providers] prompt_files is false (see this file's header).
  local _wd_prompt_opening
  _wd_prompt_opening="$(wd_prompt_opening files)"
  wd_prompt_files_enabled || _wd_prompt_opening="$(wd_prompt_opening argv)"

  prompt=$(cat <<EOF
${_wd_prompt_opening}

The task ID is ${task_id}. The kanban root is ${TEAM_ROOT}.

${_wd_governance_sentence}

Read the task README at ${task_readme} for the assignment. Read the status at ${task_status} to see what earlier sessions left: its ## Summary keeps the last session's notes, with any [wake] requeue notes below them. The wake set it to WORKING before starting you, so the state alone does not mean resume: treat this as a resume only if ${task_log_dir}/progress.log, ${task_artifact_dir} or the feature branch shows earlier work, otherwise as a fresh start, and replace any placeholder status fields before beginning. Do the work: source changes go in your working directory (the worktree named below, when there is one), and reports, notes and other task deliverables go in ${task_artifact_dir}. Update ${task_status} with the final state when done.

${_prompt_working_dir_override}
Scratch/diagnostic output goes under ${_project_temp_subtree} — never bare /tmp (SOP: Temporary File Convention).

You are running autonomously. No human is reviewing your output in real time. Your terminal states are exactly: DONE (work shipped), BLOCKED (specific named obstacle), or WONT-DO (cancelled). There is no third state for "I want a human to look at this." If you find yourself reaching for one, either name a concrete obstacle and BLOCK, or finish the work and document any concerns in the status Summary while marking DONE.

${role_reminder}
EOF
)

  # --- Verbose mode prompt injection ---
  if [[ "${_debug_gate}" == "true" ]]; then
    mkdir -p "${task_log_dir}"
    # Derive central_debug_log explicitly from _CURRENT_PROJECT so that the
    # agent-progress stream always routes per-project when a project is resolved,
    # and to root only for genuine pre-project/framework work.
    # This avoids relying on task_debug_log, which may have been captured before
    # _CURRENT_PROJECT was fully resolved in edge cases.
    local central_debug_log
    if [[ -n "${_CURRENT_PROJECT:-}" ]]; then
      central_debug_log="${KANBAN_ROOT}/projects/${_CURRENT_PROJECT}/logs/debug/${SUBAGENT}.log"
    else
      central_debug_log="${KANBAN_ROOT}/logs/debug/${SUBAGENT}.log"
    fi
    prompt="${prompt}

## Progress Logging (verbose mode)

As you work this task, append progress notes to ${task_log_dir}/progress.log AND mirror each line to the central agent debug log. After every significant action — reading a key file, making an edit, running a test, completing a subtask — write a single one-line note using this pattern:

  _msg=\"<description>\"
  echo \"\$(date -Iseconds) \${_msg}\" >> ${task_log_dir}/progress.log
  echo \"\$(date -u +%Y-%m-%dT%H:%M:%S+00:00) [${task_id}] \${_msg}\" >> ${central_debug_log}

Examples of significant actions worth logging:
- \"Read task README and identified files to modify\"
- \"Created feature branch feature/<task-id>\"
- \"Edit 1 of 3: <file> — <what changed>\"
- \"Running bash -n on modified scripts\"
- \"All tests pass; merging into RC\"
- \"Marking task DONE\"

Do not over-log. One note per significant action, not one per line of code. The operator wants to know roughly where you are in the task, not a transcript of every step."
    log "debug gate active: verbose prompt block injected; progress log: ${task_log_dir}/progress.log; central debug log: ${central_debug_log}"
  fi

  # --- Documentation-feedback mode prompt injection ---
  # Asks for task-notes.md: feedback on the task's documents in four sections
  # (the task, documents used, gaps, unclear or wrong text). Gate on the same
  # condition as wake_driver_finalize.sh's copy of the notes to the project's
  # task-notes folder (logs/training/<role>/) so that injection and copy are
  # always in sync.
  # _resolve_training_gate handles the legacy PGAI_REASONING_TRACE=1
  # env-var shim internally, so this call preserves backward compat without
  # duplicating the env-var check here. (wake_common.sh carries no
  # prompt-injection logic of its own today — it is a thin sourcing shell
  # over the staged lib files this header describes; the training-copy
  # counterpart of this gate lives in wake_driver_finalize.sh.)
  #
  # _wd_prompt_sans_telemetry and _wd_telemetry_gate_active are declared
  # local by the caller (wd_invoke_task) and written here without a local
  # of the same name, per wake_driver_invoke.sh's dynamic-scoping convention (see
  # _wd_build_governance_line in wake_governance_composer.sh) —
  # wd_invoke_task's invocation call
  # sites read both to decide whether a safeguard-refusal retry applies.
  _wd_prompt_sans_telemetry="$prompt"
  _wd_telemetry_gate_active="$(_resolve_training_gate "${_CURRENT_PROJECT:-}" "${SUBAGENT}")"
  # The gate ran in a subshell: record here that this batch has read the
  # project's [training] reasoning_trace, so a refusal is printed once.
  _note_switch_read training "${_CURRENT_PROJECT:-}"
  # One-shot deprecation-warning guard propagation (mirrors Stage-2 pattern).
  if [[ "${PGAI_REASONING_TRACE:-0}" == "1" ]]; then
      _REASONING_TRACE_DEPRECATION_WARNED=true
  fi
  if [[ "${_wd_telemetry_gate_active}" == "true" ]]; then
    mkdir -p "${task_artifact_dir}"
    prompt="${prompt}

## Documentation Feedback (documentation-feedback mode)

In addition to your normal work, write ${task_artifact_dir}/task-notes.md as you work: short feedback on the documents for this task. The operator reads it to improve the role files and task READMEs. Write plain facts about the documents, in these four sections; an empty section is a valid answer.

### 1. The task

What the task README and role file asked for, in one or two lines, and any place the written scope was ambiguous.

### 2. Documents used

Each file you read for the task, and whether it held what you needed.

### 3. Gaps

Each place the documents did not say what to do, and what was assumed in its place, stated as a fact about the documents: \"The README does not say which branch the fix lands on; assumed the RC branch.\"

### 4. Unclear or wrong text

Text that was unclear, contradictory or wrong, by file and section; and text that was clear and should be kept.

This file does not affect task state or your task outcome. Do not suggest turning the role files' principles into step-by-step procedures."
    log "training gate true (${_CURRENT_PROJECT:-<unknown>}/${SUBAGENT}): documentation-feedback prompt block injected; notes file: ${task_artifact_dir}/task-notes.md"
  fi

  # The body as [providers] stack_in_system_prompt false builds it -- the
  # read sentence in place of the stack sentence, everything else the same
  # -- for a call that has to go without the stack file. With no stack file
  # delivered it is the body itself. The second is the same copy of the body
  # without the documentation-feedback block.
  _wd_prompt_sans_stack="${prompt/"$_wd_governance_sentence"/"$_wd_governance_read"}"
  _wd_prompt_sans_stack_telemetry="${_wd_prompt_sans_telemetry/"$_wd_governance_sentence"/"$_wd_governance_read"}"
}
