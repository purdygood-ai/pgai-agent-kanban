#!/usr/bin/env bash
# team/scripts/lib/overwatch-checks/check-code-graph-health.sh
#
# OVERWATCH Tier-1 check: keep the project's dev-tree code graph built,
# current and answering, and sweep away caches of roots that are gone.
#
# Scope: every project (this header declares no OVERWATCH-CHECK-SCOPE line).
#
# What it does, for the project OVERWATCH_PROJECT names:
#   1. Runs the health module through pp_run_ops:
#        pgai_agent_kanban.codegraph.health --project <name> --sweep --line
#      The module first removes the project's caches whose root no longer
#      exists (builder.sweep_missing_roots; the dev tree's own cache and every
#      cache whose root exists are kept), then runs the five probes (built,
#      current, answers, plugins, headroom), makes at most one refresh and one
#      rebuild within kanban.cfg [codegraph] dispatch_build_seconds, and
#      writes projects/<name>/codegraph/health.json with the orphan count.
#      A build of the same root already running (a running code-graph build
#      writing its graph.sqlite.building-<pid> scratch file) is never doubled:
#      the module reports "build in progress" and the next sweep decides. A
#      scratch file no running build writes is removed first.
#   2. Prints one sweep line naming the verdict:
#        check-code-graph-health: [<name>] <verdict>...; orphan caches swept: N
#      healthy, not applicable and build in progress log nothing more.
#      repaired and degraded each append one action-log row through
#      overwatch_log_action (code-graph-health-repaired,
#      code-graph-health-degraded), the row's reason being the same line.
#   3. Before printing that line, brings the project's operator inbox in step
#      with the record, through pp_run_ops:
#        pgai_agent_kanban.codegraph.health_inbox --project <name>
#      degraded opens one entry with source code-graph-health for the failing
#      probe (the same probe failing again while its entry is open opens
#      nothing); healthy, repaired and not applicable close every open
#      code-graph-health entry, answering one that has no answer with
#      "healthy again at <UTC time>"; build in progress is skipped. What
#      changed is appended to the sweep line ("; inbox: opened INBOX-0001");
#      a project with no open entry and nothing to open is left untouched,
#      its inbox file not created.
#
# HALT handling, as the other auto-fix checks narrate it:
#   - HALT_OVERWATCH (the environment variable, or $KANBAN_ROOT/HALT_OVERWATCH):
#     the module runs with --no-repair and no sweep, so nothing is built or
#     removed, and the inbox step is skipped; a repair the graph needed is
#     narrated "HALT_OVERWATCH guard tripped" on stderr.
#   - A HALT ($KANBAN_ROOT/HALT, or the project's own projects/<name>/HALT):
#     the same read-only run, no inbox step; a repair the graph needed is narrated through
#     the shared "fix deferred: HALT present" narration of
#     overwatch_protocol.sh (dual-channel on stderr and one fix-deferred row).
#   The check reads those flags itself rather than wrapping the repair
#   in overwatch_halt_first_fix: the repair is a cache rebuild, not a change
#   to kanban state, so it takes no repo lock and writes no HALT of its own.
#
# What it writes: only under projects/<name>/codegraph/ (the record and what
# the builder's sweep, refresh and rebuild write in the cache), the
# project's operator inbox (step 3), and the action-log rows above.
#
# Failure: a module call that exits other than 0 (healthy, repaired, not
# applicable, build in progress) or 3 (degraded), or prints no summary line,
# is one stderr line and one code-graph-health-error action-log row. The
# check itself changes nothing in the cache, returns 0, and the sweep goes
# on to its next check. An inbox step that fails (the inbox module exits
# non-zero) is one "inbox not updated: <why>" clause on the sweep line and
# one code-graph-health-inbox-error action-log row; the inbox file is left as
# it was (every inbox write is atomic) and the check still returns 0.
#
# Module contract:
#   - Sourceable without side effects.
#   - Exports: overwatch_check_code_graph_health
#   - Zero arguments. All context from environment variables.
#   - Returns 0 always: a verdict, a skip and a failure alike halt nothing.
#
# Required environment variables (set by the sweep runner):
#   KANBAN_ROOT       — absolute path to the kanban root
#   OVERWATCH_PROJECT — project name (e.g. "pgai-agent-kanban")
#
# Optional:
#   HALT_OVERWATCH    — non-empty: run read-only, as the flag file does
#
# Usage (standalone):
#   OVERWATCH_PROJECT=pgai-agent-kanban bash check-code-graph-health.sh
#
# Exit codes:
#   0 — always (see Failure above)

# This file's directory, and the lib directory above it, as absolute paths
# resolved once at load: no function depends on the caller's current
# directory or on whether this file was named by a relative path.
_CCGH_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || _CCGH_SELF_DIR=""
_CCGH_LIB_DIR="${_CCGH_SELF_DIR%/*}"
_CCGH_NAME="check-code-graph-health"
_CCGH_MODULE="pgai_agent_kanban.codegraph.health"
_CCGH_INBOX_MODULE="pgai_agent_kanban.codegraph.health_inbox"

# overwatch_resolve_check_project: the shared KANBAN_ROOT / OVERWATCH_PROJECT
# resolution every check makes.
# shellcheck source=../overwatch_config.sh
source "$(dirname "${BASH_SOURCE[0]}")/../overwatch_config.sh"

# ---------------------------------------------------------------------------
# _ccgh_log <action> <reason>
# Append one action-log row for this check and project; best-effort, its
# debug lines kept off the sweep's output.
# ---------------------------------------------------------------------------
_ccgh_log() {
    declare -F overwatch_log_action >/dev/null 2>&1 || return 0
    overwatch_log_action "${_CCGH_NAME}" "${OVERWATCH_PROJECT}" "$1" "none" "$2" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
# _ccgh_fail <reason>
# The one failure line: stderr and a code-graph-health-error row.
# ---------------------------------------------------------------------------
_ccgh_fail() {
    local line="${_CCGH_NAME}: [${OVERWATCH_PROJECT}] health check failed: $1; nothing further attempted, the sweep goes on"
    echo "${line}" >&2
    _ccgh_log "code-graph-health-error" "${line#"${_CCGH_NAME}: "}"
}

# ---------------------------------------------------------------------------
# _ccgh_inbox <out-var>
# Bring the project's operator inbox in step with the health record the
# module just wrote, through pgai_agent_kanban.codegraph.health_inbox.
# Sets <out-var> to that module's one line ("-" when nothing changed).
# Returns 1 when the step failed, with <out-var> set to
# "inbox not updated: <why>"; nothing else is done about it here.
# ---------------------------------------------------------------------------
_ccgh_inbox() {
    local -n _ccgh_out="$1"
    local output="" rc=0 last=""
    output="$(pp_run_ops "${_CCGH_INBOX_MODULE}" --project "${OVERWATCH_PROJECT}" </dev/null 2>&1)" || rc=$?
    last="$(grep -v '^[[:space:]]*$' <<< "${output}" | tail -n 1)" || last=""
    if [[ ${rc} -eq 0 && -n "${last}" ]]; then
        _ccgh_out="${last}"
        return 0
    fi
    [[ "${last}" == "inbox not updated: "* ]] || last="inbox not updated: ${_CCGH_INBOX_MODULE} exited ${rc}${last:+: ${last}}"
    _ccgh_out="${last}"
    return 1
}

# ---------------------------------------------------------------------------
# _ccgh_halt_in_force
# Print what stops repairs for this project, as "overwatch" (HALT_OVERWATCH,
# the variable or the flag file) or "halt <path>" (the fleet-wide or the
# project's HALT); print nothing when repairs may run.
# ---------------------------------------------------------------------------
_ccgh_halt_in_force() {
    if [[ -n "${HALT_OVERWATCH:-}" || -f "${KANBAN_ROOT}/HALT_OVERWATCH" ]]; then
        echo "overwatch"
    elif [[ -f "${KANBAN_ROOT}/HALT" ]]; then
        echo "halt ${KANBAN_ROOT}/HALT"
    elif [[ -f "${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}/HALT" ]]; then
        echo "halt ${KANBAN_ROOT}/projects/${OVERWATCH_PROJECT}/HALT"
    fi
}

# ---------------------------------------------------------------------------
# _ccgh_narrate_halt <halt> <deferred>
# Narrate a repair the graph needed and a HALT kept from running, the way
# overwatch_halt_first_fix narrates its sentinels 3 and 5.
# ---------------------------------------------------------------------------
_ccgh_narrate_halt() {
    local halt="$1" what="the code-graph ${2//,/ and }"
    if [[ "${halt}" == "overwatch" ]]; then
        echo "${_CCGH_NAME}: [${OVERWATCH_PROJECT}] HALT_OVERWATCH guard tripped; ${what} not run, nothing built or swept" >&2
    elif declare -F _overwatch_hff_narrate_deferral >/dev/null 2>&1; then
        _overwatch_hff_narrate_deferral "${what}" "${halt#halt }"
    else
        echo "${_CCGH_NAME}: [${OVERWATCH_PROJECT}] fix deferred: HALT present at ${halt#halt }; ${what} not run, nothing changed" >&2
    fi
}

# ---------------------------------------------------------------------------
# overwatch_check_code_graph_health
# Main entry point sourced by the OVERWATCH sweep runner. Returns 0.
# ---------------------------------------------------------------------------
overwatch_check_code_graph_health() {
    if ! overwatch_resolve_check_project "${_CCGH_NAME}"; then
        echo "${_CCGH_NAME}: health check not run: no kanban root or project resolved (see the line above); nothing changed" >&2
        return 0
    fi
    if ! declare -F pp_run_ops >/dev/null 2>&1 && [[ -f "${_CCGH_LIB_DIR}/pp_run_ops.sh" ]]; then
        # shellcheck source=../pp_run_ops.sh
        source "${_CCGH_LIB_DIR}/pp_run_ops.sh"
    fi
    if ! declare -F pp_run_ops >/dev/null 2>&1; then
        _ccgh_fail "the module runner ${_CCGH_LIB_DIR}/pp_run_ops.sh is missing or did not load"
        return 0
    fi

    local halt args=(--project "${OVERWATCH_PROJECT}" --line)
    halt="$(_ccgh_halt_in_force)"
    if [[ -n "${halt}" ]]; then
        args+=(--no-repair)
    else
        args+=(--sweep)
    fi

    local output="" rc=0
    output="$(pp_run_ops "${_CCGH_MODULE}" "${args[@]}" </dev/null 2>&1)" || rc=$?

    # The summary line: a known verdict, a tab, the rest. Anything else the
    # module printed (a warning, a traceback) is not it.
    local summary=""
    summary="$(grep -m 1 -E $'^(healthy|repaired|degraded|not applicable|build in progress)\t' <<< "${output}")" \
        || summary=""
    if [[ ( ${rc} -ne 0 && ${rc} -ne 3 ) || -z "${summary}" ]]; then
        local last=""
        last="$(grep -v '^[[:space:]]*$' <<< "${output}" | tail -n 1)" || last=""
        _ccgh_fail "${_CCGH_MODULE} exited ${rc}${last:+: ${last}}"
        return 0
    fi

    local verdict deferred description
    IFS=$'\t' read -r verdict deferred description <<< "${summary}"
    local line="[${OVERWATCH_PROJECT}] ${description}"
    if [[ -n "${halt}" ]]; then
        local held="HALT_OVERWATCH"
        [[ "${halt}" == "overwatch" ]] || held="HALT present at ${halt#halt }"
        line+=" (${held}: checked read-only, nothing repaired or swept)"
    fi

    local inbox_rc=0 inbox_line=""
    if [[ -z "${halt}" && "${verdict}" != "build in progress" ]]; then
        _ccgh_inbox inbox_line || inbox_rc=$?
        if [[ -n "${inbox_line}" && "${inbox_line}" != "-" ]]; then
            line+="; ${inbox_line}"
        fi
    fi
    echo "${_CCGH_NAME}: ${line}" >&2

    case "${verdict}" in
        repaired) _ccgh_log "code-graph-health-repaired" "${line}" ;;
        degraded) _ccgh_log "code-graph-health-degraded" "${line}" ;;
    esac
    if [[ ${inbox_rc} -ne 0 ]]; then
        _ccgh_log "code-graph-health-inbox-error" "[${OVERWATCH_PROJECT}] ${inbox_line}"
    fi
    if [[ -n "${halt}" && -n "${deferred}" && "${deferred}" != "-" ]]; then
        _ccgh_narrate_halt "${halt}" "${deferred}"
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
        if [[ -f "${_CCGH_LIB_DIR}/${_lib}" ]]; then
            # shellcheck source=/dev/null
            source "${_CCGH_LIB_DIR}/${_lib}" 2>/dev/null || true
        fi
    done
    unset _lib

    overwatch_check_code_graph_health
    exit $?
fi
