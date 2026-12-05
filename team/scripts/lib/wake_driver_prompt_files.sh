#!/usr/bin/env bash
# team/scripts/lib/wake_driver_prompt_files.sh
# Prompt-file stage of the shared wake pipeline: with [providers]
# prompt_files on, the body a dispatch composes is written to the task's
# prompt files before every provider call, and provider_dispatch gets the
# first file's path in place of the text. Sourced by wake_driver_invoke.sh
# itself (self-located, like its other stages), and kept separate so the
# invoke stage stays under the engine-decomposition line ceiling
# (team/scripts/lint_engine_size_dupe.py).
#
# Public entry points
# -------------------
#   wd_prompt_files_enabled
#       Exit 1 when [providers] prompt_files is false
#       (config_prompt_files_enabled, config_loader.sh), 0 otherwise -- an
#       absent key, an invalid value, and a shell that never sourced
#       config_loader.sh all read as on. The prompt stage keys the body's
#       opening sentence on the same answer.
#   wd_provider_dispatch <prompt> <selected_model> <model_source>
#                        <selected_effort> <effort_source> <task_id>
#                        <log_file> <subagent> <raw_output_file>
#       provider_dispatch's argument list, with the body as <prompt>; the
#       driver's call sites (wake_driver_invoke.sh) call this in place of
#       provider_dispatch. Key on: writes the body to
#       ${task_log_dir}/dispatch-prompt.md[, .2.md, ...] through
#       pgai_agent_kanban.lib.dispatch_prompt write (each call's files
#       replace the previous call's, leftover parts removed), logs one line
#           prompt: <file> (<N> bytes in <K> parts, sha256 <hex>)
#       and calls provider_dispatch with the first file's path. No part of
#       the body is logged. When the files cannot be written (no space, an
#       unwritable folder) it emits one error contract naming the folder and
#       the error, then: a body under 120,000 bytes is delivered in argv for
#       this call, as with the key false (the argv opening sentence, no
#       hand-over, no session id); a body of 120,000 bytes or more fails the
#       call as a provider that cannot start does (PROVIDER_AGENT_EXIT_CODE=1,
#       no provider started, the task left WORKING for finalize to requeue).
#       Neither outcome stops the batch. Key false: calls provider_dispatch
#       with the body itself, exactly as argv delivery does. A call entered
#       with a reserved session id (PROVIDER_NEXT_SESSION_ID, see
#       wd_reserve_first_session_id) that does not run under it -- either
#       outcome above, or a hand-over provider_dispatch cannot build, which
#       leaves PROVIDER_SESSION_ID blank -- releases the reservation: the
#       dispatch ledger's open "dispatched" record is corrected to the id the
#       call did run under, null for none (dispatch_record_amend_session,
#       overwatch_protocol.sh), before an argv call starts, and one line
#       names the released id. A correction that fails is logged and the
#       call goes on.
#   wd_prompt_opening [files|argv]
#       Prints the body's opening sentence for ${SUBAGENT} and ${task_dir}:
#       "You are the <role> agent for the kanban task at <task dir>." for
#       prompt-file delivery (the default), "Use the <role> subagent to
#       process the kanban task at <task dir>." for argv delivery. The prompt
#       stage (wake_driver_prompt.sh) opens the body with it.
#   wd_prompt_sessions_reset
#       Removes ${task_log_dir}/dispatch-sessions.txt, so the session ids
#       file holds only the calls of the dispatch about to run (each call
#       appends its own line, dispatch_prompt_files.sh). wd_invoke_task
#       calls it once per dispatch, before the first provider call.
#   wd_reserve_first_session_id
#       Sets PROVIDER_NEXT_SESSION_ID to the session id the dispatch's first
#       call will run under, so the dispatch ledger's "dispatched" record
#       can name it before that call starts: with prompt files on and a
#       provider lib defining provider_reserve_session_id (provider_claude.sh).
#       Blank otherwise: argv delivery, a provider that learns the id from
#       its own output (provider_codex.sh), or a reservation that failed,
#       which is logged and leaves the call to mint its own. A first call
#       that ends up not running under the reserved id has wd_provider_dispatch
#       correct that record, so it never names an id no session holds.
#       Returns 0.
#   wd_call_ids_open
#       Starts the dispatch's call ids list: sets the caller's
#       _wd_call_ids_file (a wd_invoke_task local) to a fresh temp file, or
#       blank, logged, when none can be made. A file, not a variable,
#       because the calls run in the watchdog's background subshell.
#   wd_call_ids_record <session id>
#       Appends <session id> to the list as one line, a blank line for a
#       call without one. A non-blank id already listed is not added again,
#       so the post-kill recovery pass can record every killed call without
#       repeating one whose own capture already did. No-op without a list.
#   wd_call_ids_close <array name>
#       Sets the named array to the list, one element per call in call
#       order (blank for a call without an id), and removes the file. The
#       array is empty without a list.
#
# Reads wd_invoke_task's (process_one_task's) task_id, task_dir,
# task_log_dir, SUBAGENT and _wd_call_ids_file through bash dynamic scoping.
# Dependencies: provider_dispatch (the provider lib),
# dispatch_record_amend_session (overwatch_protocol.sh, which the wake
# sources before this stage; when absent, a release is logged uncorrected), log()
# (wake_bootstrap.sh), pp_run_ops (pp_run_ops.sh, sourced by
# wake_driver_invoke.sh when absent), pgai_mktemp (temp.sh), and
# dispatch_prompt_files.sh and error_contract.sh (self-sourced below).

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as an absolute path, resolved once at load.
_WD_PROMPT_FILES_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WD_PROMPT_FILES_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WD_PROMPT_FILES_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WD_PROMPT_FILES_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _WD_PROMPT_FILES_LIB_DIR "${BASH_SOURCE[0]}"
# shellcheck source=dispatch_prompt_files.sh
source "${_WD_PROMPT_FILES_LIB_DIR}/dispatch_prompt_files.sh"
# shellcheck source=error_contract.sh
source "${_WD_PROMPT_FILES_LIB_DIR}/error_contract.sh"

# When the prompt files cannot be written, a body this many bytes or more is
# never put in argv: the kernel takes at most 131,072 bytes in one argument.
_WD_PROMPT_ARGV_FALLBACK_LIMIT=120000

wd_prompt_files_enabled() {
  ! { declare -F config_prompt_files_enabled >/dev/null 2>&1 \
      && [[ "$(config_prompt_files_enabled)" == "false" ]]; }
}

wd_prompt_opening() {
  if [[ "${1:-files}" == "argv" ]]; then
    printf 'Use the %s subagent to process the kanban task at %s.' "${SUBAGENT:-}" "${task_dir:-}"
  else
    printf 'You are the %s agent for the kanban task at %s.' "${SUBAGENT:-}" "${task_dir:-}"
  fi
}

wd_prompt_sessions_reset() {
  [[ -n "${task_log_dir:-}" ]] || return 0
  rm -f "$(dispatch_prompt_sessions_file "$task_log_dir")" 2>/dev/null || true
}

wd_reserve_first_session_id() {
  PROVIDER_NEXT_SESSION_ID=""
  wd_prompt_files_enabled && declare -F provider_reserve_session_id >/dev/null 2>&1 || return 0
  provider_reserve_session_id \
    || log "WARNING: task ${task_id:-}: no session id could be reserved for the first provider call; the dispatch ledger's dispatched record names none and the call mints its own"
  return 0
}

wd_call_ids_open() {
  _wd_call_ids_file="$(pgai_mktemp pgai_call_ids 2>/dev/null)" || _wd_call_ids_file=""
  [[ -n "$_wd_call_ids_file" ]] \
    || log "WARNING: task ${task_id:-}: cannot create the call ids list under the temp folder; the dispatch ledger's returned record lists no session ids"
  return 0
}

wd_call_ids_record() {
  local _ci_file="${_wd_call_ids_file:-}" _ci_id="${1:-}"
  [[ -n "$_ci_file" && -f "$_ci_file" ]] || return 0
  [[ -n "$_ci_id" ]] && grep -qxF -- "$_ci_id" "$_ci_file" 2>/dev/null && return 0
  printf '%s\n' "$_ci_id" >> "$_ci_file" 2>/dev/null || true
}

wd_call_ids_close() {
  local -n _ci_ids="$1"
  _ci_ids=()
  local _ci_file="${_wd_call_ids_file:-}"
  [[ -n "$_ci_file" ]] || return 0
  [[ ! -f "$_ci_file" ]] || mapfile -t _ci_ids < "$_ci_file"
  rm -f -- "$_ci_file" 2>/dev/null || true
  _wd_call_ids_file=""
}

# ---------------------------------------------------------------------------
# _wd_write_prompt_files <body> (private)
# Writes <body> to ${task_log_dir}'s prompt files and logs the prompt: line.
# Sets the caller's _wd_prompt_first_part to the first file's path (a
# variable, not stdout, so nothing log() prints can reach the value).
# Returns 1, logging nothing, when they cannot be written, with the caller's
# _wd_prompt_write_error set to the error on one line.
# ---------------------------------------------------------------------------
_wd_write_prompt_files() {
  local _pf_dir="${task_log_dir:-}" _pf_out _pf_line
  local _pf_first="" _pf_parts=0 _pf_bytes="" _pf_sha=""
  if [[ -z "$_pf_dir" ]]; then
    _wd_prompt_write_error="no task logs folder is set"
    return 1
  fi
  if ! _pf_out="$( { mkdir -p -- "$_pf_dir" && printf '%s' "$1" \
      | pp_run_ops pgai_agent_kanban.lib.dispatch_prompt write "$_pf_dir"; } 2>&1 )"; then
    _pf_out="${_pf_out#"dispatch_prompt write: cannot write prompt files in ${_pf_dir}: "}"
    _wd_prompt_write_error="${_pf_out//$'\n'/ }"
    return 1
  fi
  while IFS= read -r _pf_line; do
    case "$_pf_line" in
      "part "*) _pf_parts=$(( _pf_parts + 1 )); [[ -n "$_pf_first" ]] || _pf_first="${_pf_line#part }" ;;
      "bytes "*) _pf_bytes="${_pf_line#bytes }" ;;
      "sha256 "*) _pf_sha="${_pf_line#sha256 }" ;;
    esac
  done <<< "$_pf_out"
  log "prompt: ${_pf_first} (${_pf_bytes} bytes in ${_pf_parts} parts, sha256 ${_pf_sha})"
  _wd_prompt_first_part="$_pf_first"
}

# ---------------------------------------------------------------------------
# _wd_prompt_files_unwritable <body> <log_file> <provider_dispatch args 2..9>
# (private)
# The call whose prompt files _wd_write_prompt_files could not write (its
# error in the caller's _wd_prompt_write_error). Emits one error contract
# into <log_file> naming the folder and the error, then delivers a body under
# _WD_PROMPT_ARGV_FALLBACK_LIMIT bytes in argv -- the body with the argv
# opening sentence, exactly what the key false would send -- or fails a
# larger one the way a call whose provider cannot start fails: exit 1 and no
# provider output, so finalize finds the task still WORKING and requeues it
# under the zero-progress rule (handle_working_after_exit,
# wake_lifecycle.sh). It marks no dispatch refusal, writes no HALT and sets
# no BLOCKED, so the batch goes on to its next task.
# ---------------------------------------------------------------------------
_wd_prompt_files_unwritable() {
  local _pf_body="$1" _pf_log="$2" _pf_dir="${task_log_dir:-(no task logs folder set)}" _pf_bytes _pf_outcome
  shift 2
  _pf_bytes="$(printf '%s' "$_pf_body" | wc -c)"
  _pf_bytes="${_pf_bytes//[^0-9]/}"
  if (( _pf_bytes < _WD_PROMPT_ARGV_FALLBACK_LIMIT )); then
    _pf_outcome="this call carries the ${_pf_bytes}-byte prompt in argv instead, as with [providers] prompt_files = false (no hand-over, no session id)"
  else
    _pf_outcome="the ${_pf_bytes}-byte prompt is too large for argv (${_WD_PROMPT_ARGV_FALLBACK_LIMIT} bytes or more), so this call fails without starting the provider and the task is requeued like any call that cannot start"
  fi
  # CENSUS CLASS: CONVERT -- an unwritable prompt folder costs one call its
  # delivery mode at most; the lane continues (see this function's header).
  # CENSUS-ANCHOR: wake-driver-prompt-files-01
  pgai_emit_error_contract "wake-driver-prompt-files.unwritable" \
    "task ${task_id:-}: cannot write the prompt files in ${_pf_dir}: ${_wd_prompt_write_error:-unknown error}; ${_pf_outcome}." \
    "Free space on that folder's filesystem or give the wake's user write access to it, then confirm with: df -h -- ${_pf_dir@Q} && test -w ${_pf_dir@Q} && echo writable. Nothing else is needed: every later call writes its prompt files afresh." \
    2>&1 | tee -a "$_pf_log" >&2
  if (( _pf_bytes < _WD_PROMPT_ARGV_FALLBACK_LIMIT )); then
    provider_dispatch "${_pf_body/#"$(wd_prompt_opening files)"/"$(wd_prompt_opening argv)"}" "$@"
    return 0
  fi
  PROVIDER_OUTPUT_LOG_OFFSET=""
  PROVIDER_AGENT_EXIT_CODE=1
}

# ---------------------------------------------------------------------------
# _wd_release_reserved_session_id <reserved id> [session id] (private)
# The call PROVIDER_NEXT_SESSION_ID was reserved for does not run under
# <reserved id>: clears the reservation and corrects the dispatch ledger's
# open "dispatched" record to [session id], null when blank (see
# wd_provider_dispatch). Logs one line either way. Returns 0.
# ---------------------------------------------------------------------------
_wd_release_reserved_session_id() {
  local _rr_reserved="$1" _rr_actual="${2:-}"
  PROVIDER_NEXT_SESSION_ID=""
  if declare -F dispatch_record_amend_session >/dev/null 2>&1 \
      && dispatch_record_amend_session "${task_dir:-}" "$_rr_reserved" "$_rr_actual" 2>>"${LOG_FILE:-/dev/null}"; then
    log "task ${task_id:-}: the first provider call does not run under its reserved session id ${_rr_reserved}; the dispatch ledger's dispatched record names ${_rr_actual:-no session id} instead"
  else
    log "WARNING: task ${task_id:-}: the first provider call does not run under its reserved session id ${_rr_reserved}, and the dispatch ledger's dispatched record could not be corrected (${task_dir:-(no task folder set)}/logs/dispatch.jsonl); it still names ${_rr_reserved}"
  fi
  return 0
}

wd_provider_dispatch() {
  local _pf_body="$1" _pf_reserved="${PROVIDER_NEXT_SESSION_ID:-}"
  shift
  if ! wd_prompt_files_enabled; then
    provider_dispatch "$_pf_body" "$@"
  else
    local _wd_prompt_first_part="" _wd_prompt_write_error=""
    if ! _wd_write_prompt_files "$_pf_body"; then
      # An argv call, or one that fails unstarted, runs under no session id:
      # release the reservation before it starts.
      [[ -z "$_pf_reserved" ]] || _wd_release_reserved_session_id "$_pf_reserved"
      # "$6" is provider_dispatch's <log_file> once the body is shifted off.
      _wd_prompt_files_unwritable "$_pf_body" "$6" "$@"
      return 0
    fi
    provider_dispatch "$_wd_prompt_first_part" "$@"
  fi
  # provider_dispatch leaves PROVIDER_SESSION_ID blank, or names another id,
  # when the call did not run under the reservation (a hand-over it could
  # not build fails the call unstarted).
  [[ -z "$_pf_reserved" || "${PROVIDER_SESSION_ID:-}" == "$_pf_reserved" ]] \
    || _wd_release_reserved_session_id "$_pf_reserved" "${PROVIDER_SESSION_ID:-}"
  return 0
}
