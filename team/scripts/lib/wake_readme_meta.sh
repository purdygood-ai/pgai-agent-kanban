#!/usr/bin/env bash
# team/scripts/lib/wake_readme_meta.sh
#
# Wake README-metadata stage: pure readers for the per-task README fields
# that drive dispatch — ## Role, ## Assigned Agent, ## Force Model / ##
# Model Override, and the cm_operation line of ## Constraints — plus the
# shared role-name validator the role readers feed into. Extracted from team/scripts/lib/wake_common.sh's former inline body
# so wake_common.sh's own remaining code stays a thinner shell over sourced
# lib stages. Behavior-preserving: no stdout/stderr line, exit code, or
# on-disk file content changes as a result of this file existing — it is
# one stage split out of a larger driver so each stays a focused,
# independently testable unit.
#
# Public entry point
# -------------------
#   get_role_from_readme <readme-path> [<fields>]
#       Extracts a task README's raw ## Role value, uppercased and trimmed.
#       Called by both wake provider scripts (claude.sh, codex.sh) during
#       task dispatch, before the extracted value is validated against
#       role_is_valid_agent and used to select a subagent.
#
# Other functions in this file — get_assigned_agent_from_readme,
# role_is_valid_agent, get_model_override_from_readme,
# get_cm_operation_from_readme, read_dispatch_readme_fields — are shared
# primitives, not private helpers of get_role_from_readme alone. Both wake
# provider scripts call the first four directly during dispatch;
# wd_prepare_task (wake_driver_prep.sh) calls get_cm_operation_from_readme
# for a CM task to select its reminder. At dispatch wd_prepare_task first
# reads every section those readers use in one start
# (read_dispatch_readme_fields) and hands that read to each of them. No
# reader validates or defaults the value it extracts; callers of the role
# readers fail closed (BLOCKED, never a silent CODER fallback) on a bad or
# unrecognized value. Defined at source time, available as soon as this
# file is sourced.
#
# Dependencies
# ------------
#   md_field.sh — read_md_field and read_md_fields, the bash section
#   readers; self-sourced below unless the caller already defines
#   read_md_field. Every README section here
#   is read with the README reading: any letter case, any run of blanks
#   after "##", and the next "##" line -- a "###" subheading included --
#   ends the section. python3 on PATH (the reader runs as a module).
#
# Sourced by wake_common.sh alongside its other README-metadata-adjacent
# stages; has no dependency on wake_bootstrap.sh or wake_task_state.sh
# globals, so sourcing order relative to those two is not load-bearing.

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_WAKE_README_META_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_WAKE_README_META_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _WAKE_README_META_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_WAKE_README_META_LIB_DIR}/path_builtins.sh"
path_dirname_into _WAKE_README_META_LIB_DIR "${BASH_SOURCE[0]}"
# shellcheck source=md_field.sh
declare -F read_md_field >/dev/null || source "${_WAKE_README_META_LIB_DIR}/md_field.sh"
unset _WAKE_README_META_LIB_DIR

# get_role_from_readme <readme-path> [<fields>]
# Extracts the raw ## Role value, uppercased and trimmed; a "CODER | WRITER"
# choice list reads as its first entry. Prints an empty string when the
# section is absent or empty; returns 1, printing nothing, when the README
# cannot be read. Does NOT validate or default the value — callers must
# check the result against role_is_valid_agent and fail closed (BLOCKED,
# never a silent CODER fallback) on a bad value. [<fields>]: as
# read_dispatch_readme_fields says.
get_role_from_readme() {
  local value rc=0
  local -n _rmeta_read="${2:-_RMETA_NO_READ}"
  if [[ "${_rmeta_read[0]:-}" == "$1" && "${_rmeta_read[1]:-1}" != 1 ]]; then
    rc="${_rmeta_read[1]}" value="${_rmeta_read[2]}"
  else
    value="$(read_md_field --end-at-subheading "$1" Role)" || rc=$?
  fi
  [[ $rc -eq 1 ]] && return 1
  value="${value%%|*}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s\n' "${value^^}"
}

# get_assigned_agent_from_readme <readme-path> [<fields>]
# Extracts the raw ## Assigned Agent value, uppercased and trimmed (first
# entry of a "|" choice list, as get_role_from_readme). Prints an empty
# string when the section is absent, empty, or explicitly "none"
# (case-insensitive) — those all mean "not present" to dispatch; returns 1,
# printing nothing, when the README cannot be read. A non-empty result may
# still be invalid; callers validate with role_is_valid_agent before using
# it to select a subagent. [<fields>]: as read_dispatch_readme_fields says.
get_assigned_agent_from_readme() {
  local value rc=0
  local -n _rmeta_read="${2:-_RMETA_NO_READ}"
  if [[ "${_rmeta_read[0]:-}" == "$1" && "${_rmeta_read[3]:-1}" != 1 ]]; then
    rc="${_rmeta_read[3]}" value="${_rmeta_read[4]}"
  else
    value="$(read_md_field --end-at-subheading "$1" "Assigned Agent")" || rc=$?
  fi
  [[ $rc -eq 1 ]] && return 1
  value="${value%%|*}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  value="${value^^}"
  [[ "$value" == "NONE" ]] && value=""
  printf '%s\n' "$value"
}

# role_is_valid_agent <value>
# True (exit 0) when <value> is one of the six recognized task roles /
# subagent names. Shared by every wake provider's dispatch assertion so the
# valid-role set is defined in exactly one place.
role_is_valid_agent() {
  case "$1" in
    CODER|WRITER|CM|TESTER|PO|PM) return 0 ;;
    *) return 1 ;;
  esac
}

# get_model_override_from_readme <readme-path> [<fields>]
# Prints the ## Force Model value, or -- when that heading is absent -- the
# ## Model Override value, trimmed. Prints nothing when neither heading is
# present or the value is empty or "none" (any case); returns 1, printing
# nothing, when the README cannot be read. Both headings take any run of
# blanks between their words. [<fields>]: as read_dispatch_readme_fields
# says; it holds both headings, and ## Model Override's is still used only
# when ## Force Model is absent.
get_model_override_from_readme() {
  local readme="$1" value rc=0
  local -n _rmeta_read="${2:-_RMETA_NO_READ}"
  if [[ "${_rmeta_read[0]:-}" == "$readme" && "${_rmeta_read[5]:-1}" != 1 ]]; then
    rc="${_rmeta_read[5]}" value="${_rmeta_read[6]}"
    [[ $rc -ne 3 ]] || rc="${_rmeta_read[7]}" value="${_rmeta_read[8]}"
  else
    value="$(read_md_field --free-spacing --end-at-subheading "$readme" "Force Model")" || rc=$?
    if [[ $rc -eq 3 ]]; then
      rc=0
      value="$(read_md_field --free-spacing --end-at-subheading "$readme" "Model Override")" || rc=$?
    fi
  fi
  [[ $rc -eq 1 ]] && return 1
  [[ $rc -eq 0 && -n "$value" && "${value,,}" != "none" ]] || return 0
  printf '%s\n' "$value"
}

# get_cm_operation_from_readme <readme-path> [<fields>]
# Prints the operation a CM task README names on the "cm_operation: <op>"
# line of its ## Constraints section, lowercased, with underscores read as
# dashes (open_doc prints open-doc). The line may carry a "-" or "*" bullet,
# backticks, any letter case, "cm-operation" for "cm_operation" and any run
# of blanks around the colon; the first such line wins. Prints an empty
# string when the section or the line is absent; returns 1, printing
# nothing, when the README cannot be read. Does NOT validate the value —
# callers decide what an unrecognized operation means. [<fields>]: as
# read_dispatch_readme_fields says.
get_cm_operation_from_readme() {
  local body line value rc=0
  local op_line='^[[:space:]]*([-*+][[:space:]]+)?`?[Cc][Mm][_-][Oo][Pp][Ee][Rr][Aa][Tt][Ii][Oo][Nn][[:space:]]*:[[:space:]]*`?([^[:space:]`]+)'
  local -n _rmeta_read="${2:-_RMETA_NO_READ}"
  if [[ "${_rmeta_read[0]:-}" == "$1" && "${_rmeta_read[9]:-1}" != 1 ]]; then
    rc="${_rmeta_read[9]}" body="${_rmeta_read[10]}"
  else
    body="$(read_md_field --end-at-subheading "$1" Constraints)" || rc=$?
  fi
  [[ $rc -eq 1 ]] && return 1
  value=""
  while IFS= read -r line; do
    if [[ "$line" =~ $op_line ]]; then
      value="${BASH_REMATCH[2]}"
      break
    fi
  done <<< "$body"
  value="${value,,}"
  printf '%s\n' "${value//_/-}"
}

# read_dispatch_readme_fields <fields> <readme-path>
# Reads every section the readers above use -- ## Role, ## Assigned Agent,
# ## Force Model, ## Model Override and ## Constraints, each with the reading
# its reader uses -- in one python3 start (read_md_fields, md_field.sh), and
# sets the indexed array named <fields> (a name not starting with _rmeta_)
# to <readme-path> followed by each section's STATUS and body, in that
# order. Passing <fields> as the last argument of get_role_from_readme,
# get_assigned_agent_from_readme, get_model_override_from_readme or
# get_cm_operation_from_readme makes that reader decide from it instead of
# reading the file again, exactly as from its own read. A reader given
# <fields> filled for another README, an empty <fields>, or a section whose
# STATUS is 1 (README unreadable) reads the file alone, so an unreadable
# README still prints its one stderr line per reader, as before; this read
# prints nothing. Always returns 0; <fields> is empty when the reader could
# not run.
read_dispatch_readme_fields() {
  local -n _rmeta_fields="$1"
  local -a _rmeta_records=()
  _rmeta_fields=()
  read_md_fields _rmeta_records --section=Role --end-at-subheading \
    --section="Assigned Agent" --end-at-subheading \
    --section="Force Model" --free-spacing --end-at-subheading \
    --section="Model Override" --free-spacing --end-at-subheading \
    --section=Constraints --end-at-subheading -- "$2" 2>/dev/null || return 0
  _rmeta_fields=("$2" "${_rmeta_records[@]}")
}
