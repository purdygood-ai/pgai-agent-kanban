#!/usr/bin/env bash
# team/scripts/lib/cm/release_ship_policy_report.sh
#
# CM release ship-policy readers: the TESTER-report and TESTER-task readers
# that supply the ship-policy decision matrix (cm_ship_policy,
# release_ship_policy.sh) with its inputs. Sourced by release_ship_policy.sh
# itself; split out of that file so it stays under the shared per-file size
# ceiling (docs/coding-standards.md; enforced by
# team/scripts/lint_engine_size_dupe.py) rather than because reading the
# report is a separate release step — the production calls are all in
# cm_release_apply_ship_policy's Step 4d.
#
# Public entry points
# -------------------
#   read_ship_policy_finding_dimensions <report_path>
#       Prints "<regression> <integrity>" as its one and only stdout line;
#       narration goes to stderr ahead of it. Never fails. The field
#       contract and the merge rule across findings are in the function's
#       own header doc below.
#
#   read_ship_policy_report_values <report_path>
#       Prints one "key=value" line per key, in this fixed order:
#         recommendation=<pass|ship-with-concerns|ship-with-serious-concerns|none|unparseable>
#         recommendation_raw=<the raw value line, or "none" when absent>
#         systemic_risk=<low|medium|high|none|unparseable>
#         systemic_risk_raw=<the raw value line, or "none" when absent>
#         has_large_fix_effort=<yes|no>
#       The two *_raw lines carry the report's value line as written
#       (Markdown decorations kept, HTML comments removed) so a caller
#       filing a bug can quote it verbatim. The normalized token is what
#       the matrix reads; the normalization rules are in the function's own
#       header doc below. has_large_fix_effort is read from each finding's
#       own Fix Effort field — never a whole-report grep, which would match
#       negations ("not large"), "larger", the template legend
#       ("small / medium / large") and prose. Never fails: a missing or
#       unreadable report prints recommendation=none, systemic_risk=none,
#       has_large_fix_effort=no. Narration goes to stderr.
#
#   check_last_three_non_functional <release_notes_dir> [<active_rc>]
#       Step 4c's reader: prints its result lines and exits 0 when the last
#       three shipped releases (by semver order, the active RC's own notes
#       and any still-PENDING-RELEASE file passed over) all carry
#       ## Status NON-FUNCTIONAL, 1 otherwise. Its own header doc below.
#
#   cm_non_functional_pattern_window <check output>
#   cm_non_functional_pattern_window_acknowledged <window>
#   cm_record_non_functional_pattern_window <window>
#       Step 4c's halted-window record (their own header doc below): the
#       window a trigger-8 HALT fired on is recorded -- by a full run and by a
#       --decide-only run that reports the HALT alike -- and a re-run over the
#       same three releases passes only once a HALT on it was in place and
#       has been cleared.
#
#   read_ship_policy_tester_lookup <tasks_dir> <active_rc> [<release_state>]
#       Locates the TESTER task for <active_rc> under <tasks_dir> in one
#       pass and prints "key=value" lines:
#         tester_task_dir=<absolute path, or empty>
#         tester_task_id=<folder basename, or "none">
#         tester_state=<status.md ## State, or "none">
#         tester_report_path=<path to artifacts/report.md, or empty>
#         tester_task_found=<yes|no|unreadable>  (unreadable: the lookup
#           failed, so whether a TESTER task exists is unknown)
#         mismatch_field=<Role|Release Version>      (zero or more triples,
#         mismatch_raw=<raw field text>                each triple in this
#         mismatch_path=<README.md path>               order)
#       Selection rule: every task whose README ## Role is TESTER and
#       ## Release Version is <active_rc> is a candidate; the most recently
#       created DONE candidate wins, else the most recently created
#       candidate of any state. Task IDs embed a zero-padded date+sequence,
#       so ascending folder-name order is creation order. Given
#       <release_state> (the project's release-state.md), candidates created
#       before the RC's current open (its ## RC Opened By Task, else the day
#       of ## RC Opened At) are left out, unless none dates from it; the
#       full rule is the lookup module's docstring.
#       Matching is by NORMALIZED token: bold markers, backticks, trailing
#       annotations and letter case are ignored, and a bare "X.Y.Z" reads
#       as "vX.Y.Z". A candidate that matched only after normalization is a
#       Role / Release Version MISMATCH: it is still selected (the RC is
#       not treated as untested), the mismatch is narrated on stderr naming
#       the README path, the field and its raw text, and one mismatch_*
#       triple is printed for the caller to file a bug from. A TESTER-role
#       task whose Release Version is present but not version-shaped is
#       reported the same way and never selected — it cannot be tied to any
#       RC. A Release Version that reads "none" is a task that targets no RC
#       (a document-workflow task) and is skipped silently. The lookup
#       reads the project's archived task folders too, so a deleted TESTER
#       task decides as it did before the delete.
#
#   read_ship_policy_tester_task_dir <tasks_dir> <task_id>
#       Prints the folder of the TESTER task <task_id>: <tasks_dir>/<id>
#       when that folder exists, else the project's archived folder
#       (<kanban_root>/archive/<project>/tasks/<id>, where delete.sh moves a
#       task) when that one exists, else <tasks_dir>/<id>. Works from the ID
#       alone, as a resumed release has it; no process start. Never fails.
#
# Dependencies
# ------------
#   python3 on PATH. The two report readers and the TESTER-task lookup run
#   the package module pgai_agent_kanban.cm.ship_policy_report_inputs
#   through pp_run_ops (pp_run_ops.sh, sourced here, self-located). That
#   module takes every report value from the one TESTER-report parser,
#   pgai_agent_kanban.reports.tester_report (parse_report), so the matrix
#   reads a report by that module's documented rules and nothing in this
#   file matches report text. Its lookup reads task README.md and status.md
#   fields through pgai_agent_kanban.cm.read_state_field — the
#   release-state field reading lib/cm/common.sh's read_field also applies —
#   and normalises Release Version through
#   pgai_agent_kanban.cm.release_version; the release-notes reader
#   carries its own. This file reads no shell globals, so it can be sourced
#   on its own. It also sources script_commit_marker.sh, whose
#   script_commit_trailer marks Step 4e's release-notes stamp commit as a
#   script commit. release_ship_policy.sh sources it, so a caller that sources
#   only that file still resolves every function here.

# Guard against double-sourcing.
if declare -F read_ship_policy_finding_dimensions >/dev/null 2>&1; then
    return 0
fi

if ! declare -F pp_pythonpath >/dev/null 2>&1; then
    # shellcheck source=../pp_run_ops.sh
    source "$(dirname "${BASH_SOURCE[0]}")/../pp_run_ops.sh"
fi
# script_commit_trailer, for Step 4e's release-notes stamp commit on the RC
# branch (release_ship_policy.sh); sourced here to keep that file under the
# size ceiling.
# shellcheck source=../script_commit_marker.sh
source "$(dirname "${BASH_SOURCE[0]}")/../script_commit_marker.sh"

# Helper: read the regression/integrity-damage dimensions cm_ship_policy
# needs for a systemic_risk=high report. Usage: read_ship_policy_finding_dimensions <report_path>
# Prints "<regression> <integrity>" for cm_ship_policy's is_regression/
# integrity_damage arguments as its one and only stdout line. Never fails — a
# missing/unreadable report, a report with no finding, or a report
# predating these fields all print "unknown unknown" (the "not clear to ship"
# default), failing loud like every other input on the systemic_risk=high row.
#
# Narration goes to stderr, written and flushed before the stdout line so a
# caller merging both streams always finds the values on the last line. Today
# the one narration is the zero-finding case: a readable report in which the
# parser finds no finding gets a line naming the report path and stating
# that regression/integrity defaulted to unknown for that reason, so an
# operator can tell a report-shape problem from a finding that genuinely
# reads unknown. A report with findings narrates nothing.
#
# Report field contract. TESTER writes a Regression and an Integrity field
# line inside each finding, alongside the Category, Fix Effort, Systemic
# Risk and Filed As fields (team/roles/TESTER.md Step 9). What starts and
# ends a finding, how a field line is recognised and how its value reduces
# to a token are the parser's rules, stated once in the docstring of
# pgai_agent_kanban.reports.tester_report (Rules 1 to 5): in short, the
# finding heading may sit at any level from 2 down, bold markers, quotes and
# backticks around a label or value are ignored, the label is
# case-insensitive, and an annotation after the token is ignored ("no
# (predates the RC)" reads as "no"). A finding nested inside another is read
# with its own fields and consulted like any other; the outer finding keeps
# its own.
#   Regression: yes|no — "yes" when this RC's own work introduced the
#     finding, "no" when it predates this RC; TESTER states this directly
#     from its knowledge of the RC's diff and history, never guessed here.
#   Integrity: breakage|destructive|none — bound to two of CM.md's four
#     "HALT is reserved for system-breaking states" classes (a breakage-class
#     suite failure, or a destructive-path failure), or "none" for neither.
#     The other two named classes there — verification unable to run, and a
#     defect too severe to absorb — are already covered by cm_ship_policy's
#     other inputs, so this field does not re-encode them.
#
# Only findings whose OWN Systemic Risk is "high" are consulted, so an
# unrelated low-risk finding's Regression value never leaks into the
# decision. Across every consulted finding the worst value wins: "yes" over
# "unknown" over "no", "breakage"/"destructive" over "unknown" over "none" —
# any one high-risk finding carrying the stronger value keeps the release
# from shipping, and a consulted finding whose value is absent/unrecognized
# counts as "unknown", so another finding's "no"/"none" never clears it.
# The merge is pgai_agent_kanban.cm.ship_policy_report_inputs.finding_dimensions.
read_ship_policy_finding_dimensions() {
  local report_path="$1"
  pp_run_ops pgai_agent_kanban.cm.ship_policy_report_inputs dims "$report_path"
}

# Helper: read the report-level Recommendation and Systemic Risk values the
# matrix's DONE rows read, normalized, plus the per-finding large-fix-effort
# flag. Usage: read_ship_policy_report_values <report_path>
# Output shape: see the file header. Never fails.
#
# Normalization is the parser's (pgai_agent_kanban.reports.tester_report,
# "Report level" and Rule 4), the same rule for both fields: the value is
# the first non-blank line of the report's Recommendation / Systemic Risk
# section, the template's HTML comment skipped; bold markers, backticks and
# a "Label:" prefix ("Recommendation: PASS", "**Decision:** PASS") are
# ignored; case is ignored and an underscore inside a token reads as a dash;
# the token must lead the value, and an annotation after it ("High —
# dashboard breaks", "low (isolated)") is ignored; and a line that still
# lists alternatives ("PASS | SHIP-WITH-CONCERNS", "low / medium / high") is
# the template's own placeholder, never a value.
# A token in the field's accepted set is printed as that token. An absent
# field (no section, no value line, or the literal "none") prints "none".
# Anything else prints "unparseable" — the caller decides what an
# unparseable value costs (cm_ship_policy floors it to SHIP-WITH-CONCERNS;
# Step 4d files a bug quoting the *_raw line and the report path).
read_ship_policy_report_values() {
  local report_path="$1"
  pp_run_ops pgai_agent_kanban.cm.ship_policy_report_inputs values "$report_path"
}

# Helper: locate the TESTER task for a release version in one pass.
# Usage: read_ship_policy_tester_lookup <tasks_dir> <active_rc> [<release_state>]
# Output shape and selection rule: see the file header. Without
# <release_state> every candidate is considered. Never fails: a
# missing <tasks_dir> prints tester_task_found=no with the "none"/empty
# values. A lookup that exits non-zero or prints no tester_task_found= line
# is narrated on stderr and ends with tester_task_found=unreadable, never
# "no" (the no-TESTER-task row ships FUNCTIONAL). The lookup is
# pgai_agent_kanban.cm.ship_policy_report_inputs.tester_task_lookup.
read_ship_policy_tester_lookup() {
  local tasks_dir="$1"
  local active_rc="$2"
  local release_state="${3:-}"
  local out="" rc=0
  local -a scope=()
  [[ -n "$release_state" ]] && scope=(--release-state "$release_state")
  out="$(pp_run_ops pgai_agent_kanban.cm.ship_policy_report_inputs lookup "${scope[@]}" -- "$tasks_dir" "$active_rc")" || rc=$?
  [[ -n "$out" ]] && printf '%s\n' "$out"
  if [[ $rc -ne 0 || $'\n'"$out" != *$'\n'"tester_task_found="* ]]; then
    echo "the TESTER-task lookup over ${tasks_dir} failed (exit ${rc}), so whether ${active_rc} has a TESTER task is unknown" >&2
    echo "tester_task_found=unreadable"
  fi
  return 0
}

# Helper: the folder of a TESTER task, live else archived (file header).
# Usage: read_ship_policy_tester_task_dir <tasks_dir> <task_id>
# The archive is the one beside the live projects/ folder <tasks_dir> sits
# in (<root>/projects/<project>/tasks -> <root>/archive/<project>/tasks);
# a <tasks_dir> not of that shape has no archive and reads its own folder.
read_ship_policy_tester_task_dir() {
  local tasks_dir="${1%/}" task_id="$2" project root
  if [[ ! -d "${tasks_dir}/${task_id}" && -n "$task_id" && "$tasks_dir" == */projects/*/tasks ]]; then
    project="${tasks_dir%/tasks}"
    root="${project%/projects/*}"
    project="${project##*/}"
    if [[ -d "${root}/archive/${project}/tasks/${task_id}" ]]; then
      printf '%s\n' "${root}/archive/${project}/tasks/${task_id}"
      return 0
    fi
  fi
  printf '%s\n' "${tasks_dir}/${task_id}"
  return 0
}

# Helper: scan release-notes/ directory to detect the last-3-NON-FUNCTIONAL pattern.
# Usage: check_last_three_non_functional <release_notes_dir> [<active_rc>]
# Reads the Status of the three newest shipped releases (by semver order)
# through the shared release-notes Status reader
# (pgai_agent_kanban.cm.notes_status_section non-functional-pattern): the
# value is the section's first visible line with HTML comments removed and
# Markdown emphasis ignored, so the template's guidance comment kept above
# the value never hides it. <active_rc>'s own notes, and any file still at
# PENDING-RELEASE, are not shipped releases and are passed over.
# Returns exit code 0 if pattern is detected (last 3 are all NON-FUNCTIONAL), 1 otherwise.
# Prints the result lines to stdout for the caller to log, ending with
# "NON-FUNCTIONAL pattern window: a.md,b.md,c.md" naming the three read.
check_last_three_non_functional() {
  local notes_dir="$1"
  local active_rc="${2:-}"
  local -a _rc_args=()
  [[ -n "$active_rc" ]] && _rc_args=(--active-rc "$active_rc")
  pp_run_ops pgai_agent_kanban.cm.notes_status_section non-functional-pattern "$notes_dir" "${_rc_args[@]}"
}

# Step 4c's halted-window record: once the trigger-8 guard halts on a window
# of three NON-FUNCTIONAL releases, the window is written here, and clearing
# the HALT is the acknowledgment -- a later run that reads the same three
# releases passes, and a newer NON-FUNCTIONAL release forms a new window that
# halts again. Per-install CM state beside release-state.md.
#
# The record's first line is the window. A full run writes a second line,
# "halt-written": its cm_halt writes the HALT right after, so the record alone
# shows a HALT was in place, and any later absence of the HALT (unhalt.sh or
# a removal by hand) clears it. A --decide-only run writes the window alone:
# it writes no HALT -- CM writes that one by hand (roles/CM.md, "The HALT
# procedure") and never makes the full run -- so its record is acknowledged
# only once the sentinel-writes log shows the project HALT removed at or after
# the record was written (unhalt.sh, OVERWATCH's chain-HALT clear; a by-hand
# rm is not logged and leaves the window halting). A second decide-only run
# with no HALT placed and cleared in between therefore reports the HALT again.
cm_non_functional_pattern_window_file() {
  printf '%s\n' "${_CM_PROJECT_ROOT}/release-state/non-functional-pattern-halted-window"
}

# Usage: cm_non_functional_pattern_window <check_last_three_non_functional output>
# Prints the window ("a.md,b.md,c.md") the output names, or nothing.
cm_non_functional_pattern_window() {
  local line
  while IFS= read -r line; do
    if [[ "$line" =~ NON-FUNCTIONAL[[:space:]]+pattern[[:space:]]+window:[[:space:]]*([^[:space:]]+) ]]; then
      printf '%s\n' "${BASH_REMATCH[1]}"
      return 0
    fi
  done <<< "$1"
}

# Usage: cm_non_functional_pattern_window_acknowledged <window>
# Status 0 when <window> is non-empty, is the window the guard last halted on,
# and a HALT on it was in place and has been cleared: the project HALT is
# absent now, and either the record says its run wrote the HALT or the
# sentinel-writes log records the HALT's removal at or after the record's
# mtime. Status 1 otherwise; when the window is the recorded one but is not
# acknowledged, one narration line says why. Reads only.
cm_non_functional_pattern_window_acknowledged() {
  local window="$1" file recorded="" written_by="" halt_file since removed=""
  [[ -n "$window" ]] || return 1
  file="$(cm_non_functional_pattern_window_file)"
  [[ -f "$file" ]] || return 1
  { IFS= read -r recorded; IFS= read -r written_by; } < "$file" || true
  [[ "$recorded" == "$window" ]] || return 1
  halt_file="${_CM_PROJECT_ROOT}/HALT"
  if [[ -e "$halt_file" ]]; then
    echo "  Pattern already reported on this window (${window}), but its HALT is still in place at ${halt_file}."
    return 1
  fi
  [[ "$written_by" == "halt-written" ]] && return 0
  since="$(stat -c %Y -- "$file" 2>/dev/null)" || since=""
  if [[ -n "$since" ]]; then
    removed="$(pp_run_ops pgai_agent_kanban.lib.sentinel_provenance removed-since "$halt_file" --since "$since" 2>/dev/null)" || removed=""
  fi
  [[ "$removed" == "yes" ]] && return 0
  echo "  Pattern already reported on this window (${window}), but no HALT on it has been cleared since (no unhalt of ${halt_file} is logged after ${file} was written)."
  return 1
}

# Usage: cm_record_non_functional_pattern_window <window>
# Records <window> as the one the guard halts on, under a full run and a
# decide-only run alike; this record is the one write a decide-only run
# makes. A full run (_CM_DECIDE_ONLY not "true") adds the "halt-written" line,
# since its cm_halt writes the HALT next. Writes nothing for an empty window; a
# failed write is narrated and never stops the HALT that follows (or the
# decision a decide-only run prints).
cm_record_non_functional_pattern_window() {
  local window="$1" file body
  [[ -n "$window" ]] || return 0
  file="$(cm_non_functional_pattern_window_file)"
  body="${window}"$'\n'
  [[ "${_CM_DECIDE_ONLY:-false}" == "true" ]] || body+="halt-written"$'\n'
  if mkdir -p "$(dirname "$file")" && printf '%s' "$body" > "${file}.tmp.$$" && mv -f "${file}.tmp.$$" "$file"; then
    return 0
  fi
  rm -f "${file}.tmp.$$" 2>/dev/null || true
  echo "WARNING: could not record the NON-FUNCTIONAL pattern window at ${file}; the next run halts on it again." >&2
  return 0
}
