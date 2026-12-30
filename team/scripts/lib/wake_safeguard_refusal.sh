#!/usr/bin/env bash
# team/scripts/lib/wake_safeguard_refusal.sh
#
# Wake safeguard-stop stage: the checks the documentation-feedback safeguard
# retry (_wd_run_provider_with_telemetry_safeguard_retry,
# wake_driver_invoke.sh; the block asks for task-notes.md, feedback on the
# task's documents) makes after the first provider call — whether the
# provider's own output carries its safeguard stop, as opposed to a timeout,
# network, auth or rate-limit failure or anything unrecognised, and whether
# the task's status.md still reads WORKING. One of the single-concern lib
# stages of the shared wake pipeline, sourced by wake_driver_invoke.sh itself
# (self-located, so these are defined whether the invoke stage is loaded
# through wake_driver.sh or sourced on its own by a test), and kept separate
# so the invoke stage stays under the engine-decomposition line ceiling
# (team/scripts/lint_engine_size_dupe.py).
#
# Public entry points
# -------------------
#   _wd_is_safeguard_refusal <text>
#       Exit 0 when <text> carries the provider's safeguard stop, 1
#       otherwise. Pure: reads only its argument, writes and logs nothing.
#   _wd_provider_own_output <log_file> <offset>
#       Prints the bytes of <log_file> past <offset> — the provider's own
#       output, given the offset provider_dispatch records just after its
#       argv dump (PROVIDER_OUTPUT_LOG_OFFSET). Exit 1, printing nothing,
#       when the offset is blank or not a byte count, or the log is missing.
#   _wd_task_still_working <status_file>
#       Exit 0 when <status_file>'s ## State reads WORKING (read through
#       read_md_field, md_field.sh), 1 for any other state or an unreadable
#       file.
#
# Dependencies: printf, grep, tail, and read_md_field (md_field.sh,
# self-sourced below when the caller has not loaded it).

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as an absolute path, resolved once at load.
_WAKE_SAFEGUARD_REFUSAL_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_SAFEGUARD_REFUSAL_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_SAFEGUARD_REFUSAL_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_SAFEGUARD_REFUSAL_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _WAKE_SAFEGUARD_REFUSAL_LIB_DIR "${BASH_SOURCE[0]}"
if ! declare -F read_md_field >/dev/null 2>&1; then
  # shellcheck source=md_field.sh
  source "${_WAKE_SAFEGUARD_REFUSAL_LIB_DIR}/md_field.sh"
fi
unset _WAKE_SAFEGUARD_REFUSAL_LIB_DIR

# ---------------------------------------------------------------------------
# _wd_is_safeguard_refusal <text> (private)
#
# True (exit 0) when <text> — one provider call's own output — carries the
# provider's safeguard stop in its own wording: an `API Error:` line saying
# the provider's safeguards flagged the message, or the stop's
# `[reasoning_extraction]` detail. Either may sit inside the result text a
# wrapper session relays, quoted with a leading `> `; a line is matched
# wherever on it the wording sits, so the quote needs no special case.
#
# Exclusion first, signal second: a timeout/network/auth/rate-limit
# signature disqualifies the text immediately regardless of anything else
# it contains — those are real provider failures with their own handling
# (the MAX_TASK_SECONDS watchdog; wake_driver_finalize.sh's existing
# exit-code-to-state mapping), and retrying one without the
# documentation-feedback block would mask the real failure and burn a
# second call for nothing. Text matching neither list returns false: an
# unrecognised failure is never assumed to be the block's fault.
# ---------------------------------------------------------------------------
_wd_is_safeguard_refusal() {
  local _sr_text="${1:-}"

  if [[ -z "$_sr_text" ]]; then
    return 1
  fi

  # Exclusion list: timeout / network / auth / rate-limit signatures.
  if grep -qiE \
    'time(d)?[[:space:]]*out|ETIMEDOUT|connection[[:space:]]+(refused|reset|error)|unable[[:space:]]+to[[:space:]]+connect|network[[:space:]]+error|ECONNREFUSED|getaddrinfo|name[[:space:]]+resolution|auth(entication)?[[:space:]_]+(failed|error)|unauthorized|invalid[[:space:]]+api[[:space:]]+key|\b401\b|rate[[:space:]_-]*limit|\b429\b|quota[[:space:]]+exceeded|overloaded' <<< "$_sr_text"; then
    return 1
  fi

  # Positive signal: the API Error line naming the provider's safeguards (or
  # their flag on the message), or the stop's [reasoning_extraction] detail.
  if grep -qiE \
    'API[[:space:]]+Error:.*(safeguard|flagged)|\[[[:space:]]*reasoning_extraction[[:space:]]*\]' <<< "$_sr_text"; then
    return 0
  fi

  return 1
}

# ---------------------------------------------------------------------------
# _wd_provider_own_output <log_file> <offset> (private)
#
# The provider's own output is everything appended to <log_file> past the
# offset provider_dispatch records just after its argv dump — the CLI's
# stderr and the result text the driver appends after parsing — and never
# the prompt or the dump. A blank offset (a provider that records none, or a
# call that never started the CLI) gives no output, so no stop is ever read
# from text that may hold the prompt.
# ---------------------------------------------------------------------------
_wd_provider_own_output() {
  local _po_log="${1:-}" _po_offset="${2:-}"
  [[ -n "$_po_log" && -f "$_po_log" && "$_po_offset" =~ ^[0-9]+$ ]] || return 1
  tail -c +"$(( _po_offset + 1 ))" "$_po_log" 2>/dev/null
}

# ---------------------------------------------------------------------------
# _wd_task_still_working <status_file> (private)
#
# True when the task's ## State still reads WORKING after the call: an outer
# session that recovered, or an agent that finished and quoted the stop in
# its result text, has written DONE, BLOCKED or WONT-DO, and is not retried.
# An unreadable status file is not WORKING.
# ---------------------------------------------------------------------------
_wd_task_still_working() {
  local _tw_file="${1:-}" _tw_state
  [[ -n "$_tw_file" && -f "$_tw_file" ]] || return 1
  _tw_state="$(read_md_field --value "$_tw_file" State 2>/dev/null)" || return 1
  _tw_state="${_tw_state//[[:space:]]/}"
  [[ "${_tw_state^^}" == "WORKING" ]]
}
