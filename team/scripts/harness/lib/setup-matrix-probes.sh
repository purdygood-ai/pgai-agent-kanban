#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-probes.sh
#
# The probe list harness/setup-matrix-check.sh runs in a cell after its
# install. Every function runs in the current cell (setup-matrix-cell.sh's
# setup_matrix_cell_begin) and returns 1 at its first failing probe.
#
# Public functions
# ----------------
#   setup_matrix_probe_install [install.sh args...]
#       install.sh from the checkout under test, into the cell's kanban root.
#   setup_matrix_probe_list
#       Every probe group, in order. A cell runs this after its install.
#   setup_matrix_probes_project
#       create-project.sh for a release-workflow project on a scratch
#       repository with a scratch bare remote, then init-project-git-repo.sh;
#       intake.sh of one requirements file at a version the project's
#       ceilings allow; one wake.sh --agent=pm up to the provider stub's
#       dispatch, after which the claude stub's log must hold exactly one
#       dispatch call and the codex stub's none.
#   setup_matrix_probes_read_verbs
#       The read verbs: why.sh, kanban-status.sh, provider-status.sh,
#       install-agents.sh --list, install-skills.sh --list, code-graph.sh
#       status, cost-report.sh, overwatch-sweep.sh.
#   setup_matrix_probes_cleanup
#       cleanup/cleanup.sh --dry-run, then a real cleanup/cleanup.sh.
#   setup_matrix_probes_halt
#       halt.sh, why.sh (HALTED), unhalt.sh, why.sh (no longer HALTED).
#   setup_matrix_probes_dashboard
#       dashboard/create.sh on a terminal (lib/setup-matrix-terminal.sh)
#       then dashboard/kill.sh, on the cell's own tmux server; the session
#       is gone afterwards.
#
# The expected exit codes are each command's documented ones, for the state
# the earlier probes leave (one project, its PM task queued, nothing
# WORKING or BLOCKED):
#   why.sh                      2  IDLE (5 HALTED between halt.sh and unhalt.sh)
#   provider-status.sh          0  the active provider is ready (the stubs
#                                  answer their login-status query logged in);
#                                  a cell whose setup makes it not ready sets
#                                  SETUP_MATRIX_PROVIDER_STATUS_EXIT (3) for it
#   kanban-status.sh, install-agents.sh --list, install-skills.sh --list,
#   code-graph.sh status, cost-report.sh, overwatch-sweep.sh, cleanup.sh,
#   halt.sh, dashboard/kill.sh  0  as each one's header documents
#   unhalt.sh, dashboard/create.sh  0  (neither documents a success code)
# kanban-status.sh, halt.sh and unhalt.sh take --project: none reads a
# project from projects.cfg alone.
#
# The project the probes create is SETUP_MATRIX_PROJECT (matrix-app); its
# requirements file targets SETUP_MATRIX_PROJECT_VERSION (v0.1.0, inside
# create-project.sh's default ceilings max_major=0, max_minor=13).

[[ -n "${_SETUP_MATRIX_PROBES_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_PROBES_SH_LOADED=1

SETUP_MATRIX_PROJECT="matrix-app"
SETUP_MATRIX_PROJECT_VERSION="v0.1.0"

# The checkout's install.sh; set by setup-matrix-check.sh before any cell runs.
: "${SETUP_MATRIX_REPO_ROOT:?setup-matrix-probes.sh: SETUP_MATRIX_REPO_ROOT must name the checkout under test}"

setup_matrix_probe_install() {
    setup_matrix_probe install 0 bash "${SETUP_MATRIX_REPO_ROOT}/install.sh" "$@"
}

setup_matrix_probe_list() {
    setup_matrix_probes_project || return 1
    setup_matrix_probes_read_verbs || return 1
    setup_matrix_probes_cleanup || return 1
    setup_matrix_probes_halt || return 1
    setup_matrix_probes_dashboard || return 1
}

# The requirements file the intake probe deposits.
_setup_matrix_write_requirements() {
    local file="$1"
    cat >"$file" <<EOF
# Requirements: ${SETUP_MATRIX_PROJECT_VERSION} — setup matrix probe

## Status
open

## Target Version
${SETUP_MATRIX_PROJECT_VERSION}

## Workflow Type
release

## Category
misc

## Test Required
true

## Source Branch
main

## Human Approval Required
auto

## Summary
A one-line greeting script.

## Deliverables
1. **hello.sh** — prints hello.

## Acceptance Criteria
- [ ] the hello script prints hello

## Notes for TESTER
none

## Notes for Operator
none
EOF
}

# Counts "<kind> ..." lines in a stub log; a missing log counts zero.
_setup_matrix_stub_calls() {
    local tool="$1" kind="$2" log="${SETUP_MATRIX_STUB_LOG_DIR}/${1}.log"
    [[ -f "$log" ]] || { echo 0; return 0; }
    grep -c "^${kind} " "$log" || true
}

_setup_matrix_assert_one_pm_dispatch() {
    local claude codex
    claude="$(_setup_matrix_stub_calls claude dispatch)"
    codex="$(_setup_matrix_stub_calls codex dispatch)"
    echo "claude stub dispatch calls: ${claude}; codex stub dispatch calls: ${codex}"
    [[ "$claude" == 1 && "$codex" == 0 ]]
}

setup_matrix_probes_project() {
    local root="$SETUP_MATRIX_CELL_ROOT" project="$SETUP_MATRIX_PROJECT"
    local repo="${SETUP_MATRIX_CELL_WORK}/src" remote="${SETUP_MATRIX_CELL_WORK}/remote.git"
    local intake="${SETUP_MATRIX_CELL_WORK}/intake/${SETUP_MATRIX_PROJECT_VERSION}-matrix-probe.md"

    mkdir -p "$(dirname "$intake")"
    _setup_matrix_write_requirements "$intake"

    setup_matrix_probe scratch-repo 0 bash -c \
        'git init -q --bare "$1" && git init -q -b main "$2" && git -C "$2" commit -q --allow-empty -m "first commit" && git -C "$2" remote add origin "$1"' \
        _ "$remote" "$repo" || return 1
    setup_matrix_probe create-project 0 "${root}/scripts/create-project.sh" --project "$project" \
        --workflow-type release --dev-tree "$repo" --git-repo "$remote" || return 1
    setup_matrix_probe init-project-git-repo 0 "${root}/scripts/init-project-git-repo.sh" --project "$project" || return 1
    setup_matrix_probe intake 0 "${root}/scripts/intake.sh" --project "$project" --file "$intake" || return 1
    setup_matrix_probe wake-pm 0 "${root}/scripts/wake.sh" --agent=pm || return 1
    setup_matrix_assert wake-pm-dispatch \
        "the claude stub's log does not hold exactly one dispatch call (or the codex stub was dispatched)" \
        _setup_matrix_assert_one_pm_dispatch || return 1
}

# The output file of the probe that ran last (setup_matrix_probe's naming).
_setup_matrix_last_probe_out() {
    local name="$1"
    printf '%s/%02d-%s.out\n' "$SETUP_MATRIX_CELL_PROBES" "$_SETUP_MATRIX_PROBE_SEQ" "${name//[^A-Za-z0-9_.-]/_}"
}

# Whether a why.sh probe's output reports the HALTED verdict.
_setup_matrix_why_says_halted() {
    grep -E ': HALTED( |$)' "$1"
}

_setup_matrix_why_not_halted() {
    ! _setup_matrix_why_says_halted "$1"
}

setup_matrix_probes_read_verbs() {
    local scripts="${SETUP_MATRIX_CELL_ROOT}/scripts" project="$SETUP_MATRIX_PROJECT"

    setup_matrix_probe why 2 "${scripts}/why.sh" || return 1
    setup_matrix_probe kanban-status 0 "${scripts}/kanban-status.sh" --project "$project" || return 1
    setup_matrix_probe provider-status "${SETUP_MATRIX_PROVIDER_STATUS_EXIT:-0}" "${scripts}/provider-status.sh" || return 1
    setup_matrix_probe install-agents-list 0 "${scripts}/install-agents.sh" --list || return 1
    setup_matrix_probe install-skills-list 0 "${scripts}/install-skills.sh" --list || return 1
    setup_matrix_probe code-graph-status 0 "${scripts}/code-graph.sh" --project "$project" status || return 1
    setup_matrix_probe cost-report 0 "${scripts}/cost-report.sh" --project "$project" || return 1
    setup_matrix_probe overwatch-sweep 0 "${scripts}/overwatch-sweep.sh" || return 1
}

setup_matrix_probes_cleanup() {
    local scripts="${SETUP_MATRIX_CELL_ROOT}/scripts"

    setup_matrix_probe cleanup-dry-run 0 "${scripts}/cleanup/cleanup.sh" --dry-run || return 1
    setup_matrix_probe cleanup 0 "${scripts}/cleanup/cleanup.sh" || return 1
}

setup_matrix_probes_halt() {
    local scripts="${SETUP_MATRIX_CELL_ROOT}/scripts" project="$SETUP_MATRIX_PROJECT"

    setup_matrix_probe halt 0 "${scripts}/halt.sh" --project "$project" || return 1
    setup_matrix_probe why-halted 5 "${scripts}/why.sh" || return 1
    setup_matrix_assert why-reports-halted "why.sh after halt.sh does not report HALTED" \
        _setup_matrix_why_says_halted "$(_setup_matrix_last_probe_out why-halted)" || return 1
    setup_matrix_probe unhalt 0 "${scripts}/unhalt.sh" --project "$project" || return 1
    setup_matrix_probe why-unhalted 2 "${scripts}/why.sh" || return 1
    setup_matrix_assert why-no-longer-halted "why.sh after unhalt.sh still reports HALTED" \
        _setup_matrix_why_not_halted "$(_setup_matrix_last_probe_out why-unhalted)" || return 1
}

# Whether the cell's tmux server holds no session named $1 (the probe runs
# the tmux shim in the cell, so it addresses the cell's server alone).
_setup_matrix_no_dashboard_session() {
    local session="$1"
    if setup_matrix_cell_exec tmux has-session -t "=${session}" </dev/null 2>/dev/null; then
        echo "tmux session ${session} is still on the cell's server"
        return 1
    fi
    echo "no tmux session ${session} on the cell's server"
}

setup_matrix_probes_dashboard() {
    local dashboard="${SETUP_MATRIX_CELL_ROOT}/scripts/dashboard"
    local session="pgai-kanban-dashboard"

    setup_matrix_probe dashboard-create 0 \
        "${SETUP_MATRIX_REPO_ROOT}/team/scripts/harness/lib/setup-matrix-terminal.sh" \
        "${dashboard}/create.sh" --session "$session" || return 1
    setup_matrix_probe dashboard-kill 0 "${dashboard}/kill.sh" --session "$session" || return 1
    setup_matrix_assert dashboard-session-gone "the dashboard session outlived kill.sh on the cell's tmux server" \
        _setup_matrix_no_dashboard_session "$session" || return 1
}
