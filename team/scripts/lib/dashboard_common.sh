#!/usr/bin/env bash
# team/scripts/lib/dashboard_common.sh
# Single home for the small helpers the dashboard panes and kanban-status.sh
# share: reading one KEY=VALUE pair from data.sh's output, and printing a
# section header. Sourcing it only defines functions -- it sets no shell
# options, installs no trap, and parses no arguments.
#
# SOURCING
# --------
# This file does not self-locate; the caller sources it relative to its own
# directory, like every other lib/ file:
#
#   # From team/scripts/dashboard/*.sh:
#   # shellcheck source=../lib/dashboard_common.sh
#   source "${SCRIPT_DIR}/../lib/dashboard_common.sh"
#
#   # From a script directly under team/scripts/ (kanban-status.sh):
#   # shellcheck source=lib/dashboard_common.sh
#   source "${SCRIPT_DIR}/lib/dashboard_common.sh"
#
# FUNCTIONS
# ---------
# get_val <key> [default]
#   Prints the value of <key> from the caller's DATA variable, which holds
#   data.sh's KEY=VALUE output (one pair per line). The value is everything
#   after the first "=", with any further "=" kept. Prints [default] (empty
#   when omitted) when no line carries <key>. Reads the caller's DATA.
#
# section_header [--rule] <title>
#   Prints a pane section header in the caller's CYAN/BOLD/RESET colours:
#     section_header "Today"          ->  === Today ===
#     section_header --rule "Repos"   ->  Repos
#                                         ──────────...  (60 chars, in DIM)
#   Reads the caller's CYAN, BOLD, RESET and (with --rule) DIM variables;
#   each may be empty when colour is off.
#
# progress_bar_into <bar var> <pct var> <done> <total>
#   Sets <bar var> to the 20-character progress bar for <done> of <total>
#   tickets -- full blocks then light shades, or "#" then "." unless the
#   caller's USE_COLOR is "true" -- and <pct var> to the whole percentage
#   done. With <total> 0 the bar is all empty and the percentage 0. Its own
#   locals start "_pbi_", so any other variable name can be set.
#
# progress_compact_line <total> <done> <working> <blocked>
#   Prints the one-line progress summary the progress panes show:
#     Progress: ██████████░░░░░░░░░░ 50%  (1/2 done, 1 working, 1 blocked)
#   The working and blocked counts appear only when above 0. Reads the
#   caller's USE_COLOR, C_LABL, C_DONE and RESET variables.

# Guard against double-sourcing.
[[ -n "${_PGAI_DASHBOARD_COMMON_SH_LOADED:-}" ]] && return 0
_PGAI_DASHBOARD_COMMON_SH_LOADED=1

get_val() {
  local key="$1"
  local default="${2:-}"
  echo "$DATA" | awk -F= -v k="$key" 'NR==1{OFS="="} $1 == k { $1=""; sub(/^=/, ""); print; found=1 } END { if (!found) print "'"$default"'" }'
}

section_header() {
  local rule=false
  if [[ "${1:-}" == "--rule" ]]; then
    rule=true
    shift
  fi
  local title="$1"
  if [[ "$rule" == "true" ]]; then
    printf '%s%s%s\n' "${CYAN}${BOLD}" "$title" "$RESET"
    printf '%s%s%s\n' "$DIM" "$(printf '─%.0s' {1..60})" "$RESET"
  else
    printf '%s%s%s\n' "${CYAN}${BOLD}" "=== ${title} ===" "$RESET"
  fi
}

progress_bar_into() {
  local _pbi_bar_var="$1" _pbi_pct_var="$2" _pbi_done="$3" _pbi_total="$4"
  local _pbi_width=20 _pbi_filled _pbi_pct _pbi_empty _pbi_fill_char _pbi_empty_char _pbi_bar="" _pbi_i
  if [[ "$_pbi_total" -gt 0 ]]; then
    _pbi_filled=$(( _pbi_done * _pbi_width / _pbi_total ))
    _pbi_pct=$(( _pbi_done * 100 / _pbi_total ))
  else
    _pbi_filled=0
    _pbi_pct=0
  fi
  _pbi_empty=$(( _pbi_width - _pbi_filled ))
  if [[ "${USE_COLOR:-}" == "true" ]]; then
    _pbi_fill_char=$'\xe2\x96\x88'   # UTF-8: U+2588 FULL BLOCK
    _pbi_empty_char=$'\xe2\x96\x91'  # UTF-8: U+2591 LIGHT SHADE
  else
    _pbi_fill_char="#"
    _pbi_empty_char="."
  fi
  for (( _pbi_i = 0; _pbi_i < _pbi_filled; _pbi_i++ )); do _pbi_bar="${_pbi_bar}${_pbi_fill_char}"; done
  for (( _pbi_i = 0; _pbi_i < _pbi_empty; _pbi_i++ )); do _pbi_bar="${_pbi_bar}${_pbi_empty_char}"; done
  printf -v "$_pbi_bar_var" '%s' "$_pbi_bar"
  printf -v "$_pbi_pct_var" '%s' "$_pbi_pct"
}

progress_compact_line() {
  local _total="$1" _done="$2" _working="$3" _blocked="$4" _bar _pct _detail
  # Local names progress_bar_into's own locals do not shadow.
  progress_bar_into _bar _pct "$_done" "$_total"
  _detail="${_done}/${_total} done"
  if [[ "$_working" -gt 0 ]]; then
    _detail="${_detail}, ${_working} working"
  fi
  if [[ "$_blocked" -gt 0 ]]; then
    _detail="${_detail}, ${_blocked} blocked"
  fi
  printf '%sProgress:%s %s%s%s %d%%  (%s)\n' \
    "${C_LABL:-}" "${RESET:-}" \
    "${C_DONE:-}" "$_bar" "${RESET:-}" \
    "$_pct" "$_detail"
}
