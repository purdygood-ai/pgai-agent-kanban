#!/usr/bin/env bash
# team/scripts/lib/dispatch_prompt_files.sh
# The shell side of a dispatch's prompt files and session ids file: their
# names, the order the parts are read in, and the one line each provider
# call adds to the session ids file. pgai_agent_kanban.lib.dispatch_prompt
# writes the prompt files (<task dir>/logs/dispatch-prompt.md, then
# dispatch-prompt.2.md, dispatch-prompt.3.md, ...); the prompt-file driver
# stage (wake_driver_prompt_files.sh) and the provider libs
# (provider_claude.sh, provider_codex.sh) source this file and read those
# names here, so the layout is stated once on this side.
#
# Functions
# ---------
#   dispatch_prompt_is_first_part <arg>
#       Exit 0 when <arg> is the path of an existing first prompt file (a
#       file named dispatch-prompt.md), 1 otherwise. A prompt text is never
#       one, which is how provider_dispatch tells the two apart.
#   dispatch_prompt_parts <first part>
#       Prints every part's path in reading order, one per line: <first
#       part>, then dispatch-prompt.2.md, dispatch-prompt.3.md, ... from the
#       same folder for as long as they exist. The writer removes leftover
#       parts, so this is exactly the latest body's parts.
#   dispatch_prompt_read_body <first part>
#       Prints the parts joined in order: the body, byte for byte.
#   dispatch_prompt_status_file <first part>
#       Prints the status.md of the task whose logs folder holds the parts.
#   dispatch_prompt_sessions_file <folder>
#       Prints <folder>/dispatch-sessions.txt, the session ids file.
#   dispatch_prompt_record_session <folder> <session id> [<start time>]
#       Appends "<session id><TAB><start time>" to the session ids file in
#       <folder>; the start time defaults to date -Iseconds, and an empty id
#       is written as an empty field. A codex call's line is written so and
#       gets its id once the call ends (provider_codex.sh,
#       codex_record_call_session), or the id "unknown" when its stream
#       named none; readers take "unknown" as an empty id. Returns the
#       append's exit status.
#
# Dependencies: none beyond coreutils. Logs nothing; callers narrate.

dispatch_prompt_is_first_part() {
  [[ "${1:-}" == */dispatch-prompt.md && -f "${1:-}" ]]
}

dispatch_prompt_parts() {
  local _dpf_first="$1" _dpf_dir _dpf_n=2
  _dpf_dir="$(dirname "$_dpf_first")"
  printf '%s\n' "$_dpf_first"
  while [[ -f "${_dpf_dir}/dispatch-prompt.${_dpf_n}.md" ]]; do
    printf '%s\n' "${_dpf_dir}/dispatch-prompt.${_dpf_n}.md"
    _dpf_n=$(( _dpf_n + 1 ))
  done
}

dispatch_prompt_read_body() {
  local -a _dpf_parts
  mapfile -t _dpf_parts < <(dispatch_prompt_parts "$1")
  cat -- "${_dpf_parts[@]}"
}

dispatch_prompt_status_file() {
  printf '%s/status.md' "$(dirname "$(dirname "$1")")"
}

dispatch_prompt_sessions_file() {
  printf '%s/dispatch-sessions.txt' "$1"
}

dispatch_prompt_record_session() {
  printf '%s\t%s\n' "${2:-}" "${3:-$(date -Iseconds)}" >> "$(dispatch_prompt_sessions_file "$1")"
}
