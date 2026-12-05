#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-project-readme.sh
#
# OVERWATCH Tier-1 check: verify a project's README once, while its
# [project] verify_project flag is true, and stay silent and cheap after.
#
# Scope: every project (this header declares no OVERWATCH-CHECK-SCOPE line).
#
# What it does, for the project OVERWATCH_PROJECT names:
#   1. Reads the flag with pp_verify_project (project_paths.sh), which reads
#      projects/<name>/project.cfg [project] verify_project (or the bare key
#      in a legacy PROJECT.cfg when that is the only config file): false
#      reads false; absent, blank or any other value reads true, an
#      unrecognized value with one warning clause.
#   2. false: prints
#        check-project-readme: [<name>] verified (verify_project = false)
#      and returns. No Python is started and the README is not opened.
#   3. true: runs the README check through pp_run_ops:
#        pgai_agent_kanban.ops check_project_readme --kanban-root=<root>
#            --project=<name> --apply
#      The module compares projects/<name>/README.md with the installed
#      README template's placeholders. A failure opens one operator-inbox
#      entry with source project-readme (a later failure keeps it, opening
#      no second one) and leaves the flag true; a pass closes the open
#      entry and writes verify_project = false into the file step 1 read
#      it from. A project with no config file at all gets none created: a
#      pass closes the entry, writes nothing and ends the line
#      "; verify_project not written: no project.cfg or PROJECT.cfg"; the
#      flag still reads true, so the check runs again on every sweep and
#      logs no row for it. Setting the flag back to true by hand re-arms
#      the check. The sweep line is
#        check-project-readme: [<name>] <module line>[; inbox: <change>][; verify_project <set false|not written: ...>]
#      with pp_verify_project's warning clause appended when it gave one.
#      A README that fails (anything but "ok") appends one
#      project-readme-unverified action-log row, the row's reason being the
#      same line.
#
# HALT handling: under HALT_OVERWATCH (the environment variable, or
# $KANBAN_ROOT/HALT_OVERWATCH) or a HALT ($KANBAN_ROOT/HALT, or the
# project's own projects/<name>/HALT) the module runs without --apply: the
# README is still checked and the line printed, with a clause naming the
# HALT, but no inbox entry and no flag is written.
#
# What it writes: nothing itself but action-log rows; the module writes the
# project's operator inbox and the flag in its config file (step 3).
#
# Reporting only: nothing refuses a dispatch, a merge or a release over
# what this check finds; agents read the README as it is.
#
# Failure: a module call that exits other than 0, or prints no result line,
# is one stderr line and one project-readme-error action-log row. The
# module writes no flag when it fails, so the flag is left as it was; the
# check returns 0 and the sweep goes on to its next check.
#
# Module contract:
#   - Sourceable without side effects.
#   - Exports: overwatch_check_project_readme
#   - Zero arguments. All context from environment variables.
#   - Returns 0 always: a pass, a failure and a module error alike halt nothing.
#
# Required environment variables (set by the sweep runner):
#   KANBAN_ROOT       — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# Optional:
#   HALT_OVERWATCH    — non-empty: check without writing, as the flag file does
#
# Usage (standalone):
#   OVERWATCH_PROJECT=pgai-agent-kanban bash check-project-readme.sh
#
# Exit codes:
#   0 — always (see Failure above)

# This file's directory, and the lib directory above it, as absolute paths
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CPR_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || _CPR_SELF_DIR=""
_CPR_LIB_DIR="${_CPR_SELF_DIR%/*}"
_CPR_NAME="check-project-readme"
_CPR_MODULE="pgai_agent_kanban.ops"
_CPR_VERB="check_project_readme"

# overwatch_resolve_check_project: the shared KANBAN_ROOT / OVERWATCH_PROJECT
# resolution every check makes.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"

# ---------------------------------------------------------------------------
# _cpr_log <action> <reason>
# Append one action-log row for this check and project; best-effort, its
# debug lines kept off the sweep's output.
# ---------------------------------------------------------------------------
_cpr_log() {
    declare -F overwatch_log_action >/dev/null 2>&1 || return 0
    overwatch_log_action "${_CPR_NAME}" "${OVERWATCH_PROJECT}" "$1" "none" "$2" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _cpr_fail <reason>
# The one failure line: stderr and a project-readme-error row.
# ---------------------------------------------------------------------------
_cpr_fail() {
    local line="${_CPR_NAME}: [${OVERWATCH_PROJECT}] README check failed: $1; verify_project left as it was, the sweep goes on"
    echo "${line}" >&2
    _cpr_log "project-readme-error" "${line#"${_CPR_NAME}: "}"
}

# ---------------------------------------------------------------------------
# _cpr_halt_in_force
# Print what stops writes for this project, as "overwatch" (HALT_OVERWATCH,
# the variable or the flag file) or "halt <path>" (the fleet-wide or the
# project's HALT); print nothing when the check may write.
# ---------------------------------------------------------------------------
_cpr_halt_in_force() {
    if [[ -n "${HALT_OVERWATCH:-}" || -f "${KANBAN_ROOT}/HALT_OVERWATCH" ]]; then
        echo "overwatch"
    elif [[ -f "${KANBAN_ROOT}/HALT" ]]; then
        echo "halt ${KANBAN_ROOT}/HALT"
    elif [[ -f "${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}/HALT" ]]; then
        echo "halt ${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}/HALT"
    fi
}

# ---------------------------------------------------------------------------
# overwatch_check_project_readme
# Main entry point sourced by the OVERWATCH sweep runner. Returns 0.
# ---------------------------------------------------------------------------
overwatch_check_project_readme() {
    if ! overwatch_resolve_check_project "${_CPR_NAME}"; then
        echo "${_CPR_NAME}: README check not run: no kanban root or project resolved (see the line above); nothing changed" >&2
        return 0
    fi
    if ! declare -F pp_verify_project >/dev/null 2>&1 && [[ -f "${_CPR_LIB_DIR}/project_paths.sh" ]]; then
        # shellcheck source=../project_paths.sh
        source "${_CPR_LIB_DIR}/project_paths.sh"
    fi
    if ! declare -F pp_verify_project >/dev/null 2>&1; then
        _cpr_fail "the flag reader pp_verify_project (${_CPR_LIB_DIR}/project_paths.sh) is missing or did not load"
        return 0
    fi

    # Line 1 is the flag; a line 2 is the warning clause for a value that
    # is neither true nor false.
    local flag_out="" flag="" warning=""
    if ! flag_out="$(pp_verify_project "${OVERWATCH_PROJECT}" 2>&1)"; then
        _cpr_fail "pp_verify_project could not read the flag${flag_out:+: $(tail -n 1 <<< "${flag_out}")}"
        return 0
    fi
    flag="$(head -n 1 <<< "${flag_out}")"
    warning="$(sed -n '2p' <<< "${flag_out}")"
    if [[ "${flag}" == "false" ]]; then
        echo "${_CPR_NAME}: [${OVERWATCH_PROJECT}] verified (verify_project = false)" >&2
        return 0
    fi

    if ! declare -F pp_run_ops >/dev/null 2>&1 && [[ -f "${_CPR_LIB_DIR}/pp_run_ops.sh" ]]; then
        # shellcheck source=../pp_run_ops.sh
        source "${_CPR_LIB_DIR}/pp_run_ops.sh"
    fi
    if ! declare -F pp_run_ops >/dev/null 2>&1; then
        _cpr_fail "the module runner ${_CPR_LIB_DIR}/pp_run_ops.sh is missing or did not load"
        return 0
    fi

    local halt args=("${_CPR_VERB}" "--kanban-root=${KANBAN_ROOT}" "--project=${OVERWATCH_PROJECT}")
    halt="$(_cpr_halt_in_force)"
    [[ -n "${halt}" ]] || args+=(--apply)

    local output="" rc=0
    output="$(pp_run_ops "${_CPR_MODULE}" "${args[@]}" </dev/null 2>&1)" || rc=$?

    # The result line: ok, no README.md, or N placeholder(s) at line ...,
    # with the module's clauses after it. Anything else the module printed
    # (a warning, a traceback) is not it.
    local summary=""
    summary="$(grep -m 1 -E '^(ok|no README\.md|[0-9]+ placeholder\(s\) at line [0-9])' <<< "${output}")" \
        || summary=""
    if [[ ${rc} -ne 0 || -z "${summary}" ]]; then
        local last="" why=""
        last="$(grep -v '^[[:space:]]*$' <<< "${output}" | tail -n 1)" || last=""
        if [[ -n "${last}" ]]; then
            why="${_CPR_MODULE} ${_CPR_VERB} exited ${rc}: ${last}"
        else
            why="${_CPR_MODULE} ${_CPR_VERB} exited ${rc} and printed no result line"
        fi
        _cpr_fail "${why}"
        return 0
    fi

    local line="[${OVERWATCH_PROJECT}] ${summary}"
    if [[ -n "${halt}" ]]; then
        local held="HALT_OVERWATCH"
        [[ "${halt}" == "overwatch" ]] || held="HALT present at ${halt#halt }"
        line+="; ${held}: checked read-only, no inbox entry or flag written"
    fi
    [[ -z "${warning}" ]] || line+="; ${warning}"
    echo "${_CPR_NAME}: ${line}" >&2

    if [[ "${summary}" != ok && "${summary}" != "ok;"* ]]; then
        _cpr_log "project-readme-unverified" "${line}"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Standalone invocation support.
# When this file is executed directly (not sourced), load the libraries the
# sweep would have loaded and run the check.
# ---------------------------------------------------------------------------
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    for _lib in temp.sh project_paths.sh projects.sh overwatch_lib.sh overwatch_protocol.sh pp_run_ops.sh; do
        if [[ -f "${_CPR_LIB_DIR}/${_lib}" ]]; then
            # shellcheck source=/dev/null
            source "${_CPR_LIB_DIR}/${_lib}" 2>/dev/null || true
        fi
    done
    unset _lib

    overwatch_check_project_readme
    exit $?
fi
