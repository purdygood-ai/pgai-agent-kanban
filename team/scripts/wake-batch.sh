#!/usr/bin/env bash
# team/scripts/wake-batch.sh
# Provider-agnostic wake dispatcher.
#
# Reads kanban.cfg [providers] active and execs the matching
# provider-specific wake script under wake/<provider>.sh, once per
# registered project (see below).
#
# All arguments are passed through verbatim to the dispatched script.
# The agent is read from them the way the provider wake scripts read it
# (lib/wake_batch_guard.sh::wake_batch_guard_agent) and must be one the
# wake entry runs (WAKE_VALID_AGENTS, lib/wake_agents.sh); when no such
# agent can be determined -- a mistyped --agent=codr included -- the firing
# refuses, exit 1, starts no provider wake script and writes nothing under
# <kanban_root>/locks/: without an agent there is no guard to take.
#
# The active provider is read once per firing from kanban.cfg
# [providers] active (via lib/active_provider.sh::read_active_provider).
# Defaults to 'claude' if unset or invalid.
#
# To switch providers without editing crontab:
#   scripts/switch-provider.sh --provider codex
# (Updates kanban.cfg [providers] active; the next cron firing
# dispatches to wake/codex.sh.)
#
# Firings of one agent never overlap within a project, while different
# projects run concurrently. One firing covers every registered, enabled
# project (projects.cfg): for each one it forks a batch that first claims
# that (project, agent) pair's single-instance guard (lib/wake_batch_guard.sh)
# -- a record under <kanban_root>/locks/ naming the batch's pid, which the
# exec of the provider wake script keeps for the whole batch -- and then
# runs the provider wake for that project alone (PGAI_WAKE_BATCH_PROJECT,
# read by wake_common_run). A pair whose earlier batch is still running gets
# one log line naming the project, that batch's pid and age, and nothing
# else; a record whose pid is dead (or reused) is taken over. The firing
# waits for the batches it started and exits with the first non-zero
# status among them, else 0. A firing started with PGAI_WAKE_BATCH_PROJECT
# set on entry (pm-agent.sh --auto --project does this) covers that one
# registered project alone: every other registered name, plain or not, is
# left out of the firing; a name the registry does not list gets no batch. Different agents never wait on each other,
# and within one project the per-project repo lock still lets only one
# agent's chain run at a time. MAX_TASKS_PER_WAKE and the [wake] runtime
# caps apply to each (project, agent) batch. A TERM, INT or HUP sent to the
# firing is forwarded to every batch it has started, from before the first
# one starts; a firing so signalled starts no further batch.
#
# The registry is read once per firing. A projects.cfg that exists but
# cannot be read is refused: the firing prints a dual-channel refusal
# naming the file, starts no provider wake script, exits 1 and leaves one
# open operator-inbox question about it. A missing projects.cfg, or one that
# registers no enabled project, is not a fault: one "nothing to wake" line,
# exit 0. A registered name that is not a plain project name (one the
# project-name rule PROJECTS_CFG_NAME_RE in lib/projects_cfg.sh accepts: a
# lowercase letter or digit, then lowercase letters, digits and '-') gets a
# log line naming it, a dual-channel refusal and one open operator-inbox question,
# and no batch; every other project is still woken. That includes a
# [project:...] section whose name the registry does not accept at all
# ([project:bad.name], [project:bad name], [project:My_App]; lib/projects.sh's
# projects_cfg_unaccepted_names), which no registry reader lists. Each question goes to
# the inbox (pgai_agent_kanban.overwatch.inbox, written with --once, so a
# firing that meets the same fault again adds no second entry) of the first
# registered project that has a directory, else of the first project
# directory under <kanban_root>/projects/ whose name the same rule accepts.
#
# ORDER OF A FIRING
# -----------------
# For a chain role (pm, coder, writer, tester, cm, po; WAKE_BATCH_CHAIN_AGENTS
# in lib/wake_batch_precheck.sh) a firing runs, in this order:
#   1. the bootstrap (lib/env_bootstrap.sh and this script's own location);
#   2. the global HALT test: <kanban_root>/HALT present ends the firing,
#      exit 0, before the provider or the registry is read -- no batch, no
#      batch log file, no guard record, no sleep, and no program started
#      beyond the bootstrap's. The blocked-interval ledger is not stamped
#      by this exit; a batch started directly stamps it as before;
#   3. the provider read and the agent check above;
#   4. the --sleep stagger, slept here rather than in the batches: a later
#      role of the same minute decides after the earlier ones have written;
#   5. the global HALT test again, ending the firing the same way;
#   6. the registry read;
#   7. the project HALT test, for every registered project with a plain
#      name, before any batch starts: a project whose
#      <kanban_root>/projects/<name>/HALT exists is skipped -- no batch,
#      no batch log file, no guard record, no program -- while its halt
#      marker <kanban_root>/locks/wake-halt-<agent>-<name>.stamp exists and
#      none of that HALT, the project's release-state.md, kanban.cfg and
#      projects.cfg is newer than the marker. Otherwise the batch starts as
#      before: it stamps the blocked-interval ledger, writes the marker
#      after the stamp and stops at its own HALT test, so a HALT costs one
#      batch per change of those files. The first batch that finds no
#      project HALT removes the marker. [wake] idle_full_pass_minutes = 0
#      (or IDLE_FULL_PASS_MINUTES=0 in the environment) turns the marker
#      off: the batch writes none and removes one it finds, so every firing
#      starts every batch. The marker is lib/wake_halt_marker.sh's; the
#      test is wake_batch_precheck_project_halt (lib/wake_batch_precheck.sh);
#   8. the nothing-changed test, for every project step 7 did not skip: a
#      project is skipped -- no batch, no batch log file, no guard record,
#      no program, no file written -- while its idle stamp
#      <kanban_root>/locks/wake-idle-<agent>-<name>.stamp stands: the stamp
#      (read with mapfile, the only file a pre-check reads besides the
#      registry) has not expired ($EPOCHSECONDS below its line 1), and every
#      path it lists still exists and none is newer than it. A stamp that
#      is missing, unreadable, empty, cut short, expired or names a missing
#      or newer path starts the batch as before. Only a clean idle pass
#      writes the stamp (lib/wake_idle_stamp.sh: no dispatch, no open entry
#      in the role's queue, no lock contention, no pause, stop file, budget
#      or HALT-AFTER), and every batch removes it before its chain runs,
#      so a role whose queue holds an open entry is never skipped. [wake]
#      idle_full_pass_minutes = 0 (or IDLE_FULL_PASS_MINUTES=0) turns the
#      stamp off. The test is wake_batch_precheck_idle_skip;
#   9. one batch per remaining project, each claiming the single-instance
#      guard as before and started with --sleep=0 after the caller's
#      arguments (the last --sleep wins), so no batch sleeps a second time.
#      A batch started directly (wake/<provider>.sh --sleep=N) still sleeps
#      as before. Steps 7 and 8 come before the guard, so a project they
#      skip is never tested against it: with the guard held and the stamp
#      standing (a batch running in the moment before it removes the stamp)
#      the firing line names the project as skipped for nothing changed,
#      not the "previous firing still running" line. A running batch has
#      removed its stamp, so otherwise the guard's line is logged as before.
# bug and overwatch firings skip steps 2, 4, 5, 7 and 8 and pass their
# arguments through unchanged.
#
# THE FIRING LINE
# ---------------
# A chain-role firing writes one summary line to stdout (the role's cron
# log): "[<ISO-8601 time>] wake-batch(<agent>): ...". A firing that starts
# no batch ends it 'done: completed=0 reason="<reason>"' -- reason
# "HALT present at <path>" (for the global HALT, or when every project the
# firing would start is skipped for its own HALT: "HALT present at <path>,
# <path>", one path per project), "nothing changed since the last idle
# pass: project <name> (idle stamp <path>)[, project <name> (idle stamp
# <path>)...]" when every project the firing would start is skipped and at
# least one for nothing changed (each project skipped for its HALT then
# follows as "; project <name> skipped: HALT present at <path>"), the
# "nothing to wake" text, or the unreadable registry -- so the schedule band
# reads a result from it. A firing that starts batches writes it just before
# the first one starts, with no "done:", so the last batch's own done: line
# stays the last result line in the log: "starting batches", followed, for
# each skipped project in registry order, by "; project <name> skipped: HALT
# present at <path>" or "; project <name> skipped: nothing changed since the
# last idle pass (idle stamp <path>)". Each batch's own lines name its
# project.
#
# This script is intentionally minimal — see wake/<provider>.sh for
# the actual wake-loop logic and wake_common.sh for shared substrate.

_wake_batch_usage() {
    cat <<'EOF'
Usage: wake-batch.sh --agent=AGENT [--sleep=N] [--max-tasks=N]
       wake-batch.sh AGENT      # legacy positional form (deprecated)

Provider-agnostic wake dispatcher.  Reads kanban.cfg [providers] active
and execs the matching provider-specific wake script under wake/<provider>.sh,
once per registered project.
All arguments are forwarded verbatim to the dispatched script.

Firings of one agent never overlap within a project, while different
projects run concurrently: one firing starts a batch for every registered,
enabled project that has no running batch of the agent, and logs one line
for each project that does, naming that batch's pid and age. Each batch
works its own project only; MAX_TASKS_PER_WAKE and the [wake] runtime caps
apply per (project, agent) batch.
With PGAI_WAKE_BATCH_PROJECT set on entry, the firing covers that one
registered project alone (pm-agent.sh --auto --project starts it so).

A projects.cfg that exists but cannot be read is refused: nothing is started
and one open operator-inbox question names the file. A registered name that
is not a plain project name (a lowercase letter or digit, then lowercase
letters, digits and '-'), a [project:...] section such as [project:bad.name]
or [project:My_App] included, is logged
by name, gets a dual-channel refusal (error wake_batch.project_name_not_plain),
no batch and one open operator-inbox question; every other project is still
woken. A firing that meets the same fault again adds no second entry.

For a chain role (pm, coder, writer, tester, cm, po) a firing tests
<kanban root>/HALT first, before it reads the provider or the registry:
present, it writes one line ending done: completed=0 reason="HALT present
at <path>" and exits 0, starting nothing. Otherwise it sleeps the --sleep
seconds itself, tests the HALT again, and starts each batch with --sleep=0
so no batch sleeps a second time; just before the first batch it writes
one line saying batches are starting.

A project whose projects/<name>/HALT exists gets no batch while its halt
marker locks/wake-halt-<agent>-<name>.stamp is newer than that HALT, the
project's release-state.md, kanban.cfg and projects.cfg; the firing line
names it ("project <name> skipped: HALT present at <path>"), and a firing
that skips every project this way ends done: completed=0 reason="HALT
present at <path>[, <path>...]". Otherwise the project's batch runs as
before, stamps the blocked-interval ledger and writes the marker; the first
batch that finds no HALT removes it. [wake] idle_full_pass_minutes = 0
turns the marker off.

A project not skipped for its HALT gets no batch while its idle stamp
locks/wake-idle-<agent>-<name>.stamp stands: a clean idle pass wrote it,
it has not expired, and none of the paths it lists is missing or newer
than it. The firing line names it ("project <name> skipped: nothing changed
since the last idle pass (idle stamp <path>)"), and a firing that starts
no batch this way ends done: completed=0 reason="nothing changed since the
last idle pass: project <name> (idle stamp <path>)[, ...]". Any change to
the project's inputs, an expired stamp, or one that cannot be read starts
the batch as before. These skips come before the single-instance guard, so
a skipped project is not tested against it. [wake] idle_full_pass_minutes
= 0 turns the stamp off. A bug or overwatch firing passes its arguments
through unchanged.

Arguments:
  --agent=AGENT        Agent role to wake: pm|coder|writer|tester|cm|po (required)
  AGENT                Legacy positional form (deprecated; emits a warning)
  --sleep=N            Seconds to sleep before running (default: 0; use for cron stagger);
                       slept once by the firing, not by each batch
  --max-tasks=N        Maximum tasks to process per invocation (default: from kanban.cfg)
  --help, -h           Print this help and exit

Exit codes:
  0   Every batch completed successfully (or nothing to process: a global
      HALT is present; every project is skipped for its own HALT or for
      nothing changed since its last idle pass;
      projects.cfg is missing or registers no enabled project; or every
      project already has a running batch of the agent). A skipped name that is not a plain
      project name does not change the exit code.
  1   Configuration error, provider script not found, projects.cfg exists
      but cannot be read, or no agent could be determined from the arguments
      (none is named, or the name is not one of pm, coder, writer, tester,
      cm, bug, po, overwatch; nothing is started and nothing is written
      under locks/); otherwise the first non-zero status among the batches
      this firing started.

Examples:
  wake-batch.sh --agent=pm
  wake-batch.sh --agent=coder --sleep=21 --max-tasks=5
  wake-batch.sh coder          # deprecated positional form

Cron examples:
  */2 * * * *    wake-batch.sh --agent=pm     --sleep=0
  */2 * * * *    wake-batch.sh --agent=cm     --sleep=21
  1-59/2 * * * * wake-batch.sh --agent=coder  --sleep=0
EOF
}

case "${1:-}" in
    --help|-h)
        _wake_batch_usage
        exit 0
        ;;
esac

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# Resolve kanban root: canonical var with default install path fallback.
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Global HALT first (see "ORDER OF A FIRING" in the header). Everything from
# here to the exit below is shell builtins: lib/wake_batch_precheck.sh starts
# no program, so a halted firing costs only the bootstrap above.
# shellcheck source=lib/wake_batch_precheck.sh
source "$SCRIPT_DIR/lib/wake_batch_precheck.sh"
wake_batch_precheck_parse "$@"
if [[ "$WAKE_BATCH_PRECHECK_HELP" != true ]] \
    && wake_batch_precheck_is_chain_agent "$WAKE_BATCH_PRECHECK_AGENT" \
    && wake_batch_precheck_global_halt "$KANBAN_ROOT"; then
    wake_batch_precheck_done_line "$WAKE_BATCH_PRECHECK_AGENT" "HALT present at ${WAKE_BATCH_PRECHECK_HALT_PATH}"
    # BLOCK-WORTHY: approval by design -- the global HALT is the operator's
    # fleet-wide stop. The firing starts nothing and exits 0. Its firing
    # line carries the reason; no dual-channel block is printed, because
    # loading the emitter (lib/error_contract.sh) starts programs and this
    # exit starts none.
    # CENSUS-ANCHOR: wake-batch-global-halt-01
    exit 0
fi

# Resolve active provider from kanban.cfg [providers] active.
# read_active_provider always returns a valid name (defaults to 'claude').
# shellcheck source=lib/active_provider.sh
source "$SCRIPT_DIR/lib/active_provider.sh"
PROVIDER="$(read_active_provider "$KANBAN_ROOT")"

WAKE_SCRIPT="$SCRIPT_DIR/wake/${PROVIDER}.sh"

if [[ ! -x "$WAKE_SCRIPT" ]]; then
    echo "wake-batch.sh: ERROR: provider wake script not found or not executable: $WAKE_SCRIPT" >&2
    echo "  Active provider: ${PROVIDER}" >&2
    echo "  Check: ls -la $SCRIPT_DIR/wake/" >&2
    # BLOCK-WORTHY: a wake firing cannot dispatch to a provider wake script
    # that does not exist or is not executable.
    # CENSUS-ANCHOR: wake-batch-provider-script-missing-01
    exit 1
fi

# Single-instance guard: one running batch per (project, agent) (see the
# header).
# shellcheck source=lib/error_contract.sh
source "$SCRIPT_DIR/lib/error_contract.sh"
# shellcheck source=lib/wake_batch_guard.sh
source "$SCRIPT_DIR/lib/wake_batch_guard.sh"
_WB_AGENT="$(wake_batch_guard_agent "$@")"
if [[ -z "$_WB_AGENT" ]]; then
    # A --help / -h after other arguments still prints the usage.
    for _wb_arg in "$@"; do
        if [[ "$_wb_arg" == "--help" || "$_wb_arg" == "-h" ]]; then
            _wake_batch_usage
            exit 0
        fi
    done
    # BLOCK-WORTHY: without an agent there is no (project, agent) guard to
    # take, so starting the provider wake script would run it unguarded;
    # the firing starts nothing and exits 1.
    ( unset PGAI_PROJECT_NAME
      pgai_emit_error_contract "wake_batch.agent_undetermined" \
        "wake-batch.sh: no agent could be determined from the arguments '${*}'; a firing needs one known agent name (one of: ${WAKE_VALID_AGENTS:-pm coder writer tester cm bug po overwatch}) given as --agent=AGENT, --agent AGENT, -a AGENT or the legacy positional AGENT, so it started no provider wake script and wrote nothing under ${KANBAN_ROOT}/locks." \
        "${SCRIPT_DIR}/wake-batch.sh --agent=coder --sleep=0" ) || true
    # CENSUS-ANCHOR: wake-batch-agent-undetermined-01
    exit 1
fi

# The stagger, slept once here for a chain role, then the global HALT test
# again: an operator's HALT written during the sleep stops this firing
# before any batch starts. Each batch gets --sleep=0 after the caller's own
# arguments (the last --sleep wins in the wake entry). A --sleep value that
# is not digits is left to the batch, which refuses it as before, and a
# --help is left to the batch's usage text.
_WB_CHAIN=false
declare -a _WB_BATCH_ARGS=()
_WB_SLEPT=""
if wake_batch_precheck_is_chain_agent "$_WB_AGENT"; then
    _WB_CHAIN=true
    if [[ "$WAKE_BATCH_PRECHECK_HELP" != true && -n "$WAKE_BATCH_PRECHECK_SLEEP" ]]; then
        if (( WAKE_BATCH_PRECHECK_SLEEP >= 60 )); then
            echo "WARNING: --sleep=${WAKE_BATCH_PRECHECK_SLEEP} is >= 60 seconds; this is likely an operator error but will proceed." >&2
        fi
        if (( WAKE_BATCH_PRECHECK_SLEEP > 0 )); then
            sleep "$WAKE_BATCH_PRECHECK_SLEEP"
            _WB_SLEPT="$WAKE_BATCH_PRECHECK_SLEEP"
        fi
        _WB_BATCH_ARGS=(--sleep=0)
    fi
    if [[ "$WAKE_BATCH_PRECHECK_HELP" != true ]] && wake_batch_precheck_global_halt "$KANBAN_ROOT"; then
        wake_batch_precheck_done_line "$_WB_AGENT" "HALT present at ${WAKE_BATCH_PRECHECK_HALT_PATH}"
        # BLOCK-WORTHY: approval by design -- the global HALT, written while
        # this firing slept its stagger. The firing starts nothing and exits
        # 0, with the same firing line and no dual-channel block, exactly as
        # the test before the stagger.
        # CENSUS-ANCHOR: wake-batch-global-halt-02
        exit 0
    fi
fi

# _wake_batch_no_batch_line <text>
# The line a firing that starts no batch ends on: for a chain role the
# firing line (done: completed=0 with <text> as its reason), otherwise the
# plain "wake-batch(<agent>): <text>" line.
_wake_batch_no_batch_line() {
    if [[ "$_WB_CHAIN" == true ]]; then
        wake_batch_precheck_done_line "$_WB_AGENT" "$1"
    else
        echo "wake-batch(${_WB_AGENT}): $1"
    fi
}

# shellcheck source=lib/projects.sh
source "$SCRIPT_DIR/lib/projects.sh"

# _wake_batch_run_project <project> <args...>
# Runs in its own forked subshell: claims the (project, agent) guard for
# this subshell's pid, then execs the provider wake script for <project>
# alone, so the record names the running batch for its whole life.
_wake_batch_run_project() {
    local project="$1"
    shift
    local guard_rc=0
    wake_batch_guard_take "$KANBAN_ROOT" "$_WB_AGENT" "$project" "$BASHPID" || guard_rc=$?
    if [[ $guard_rc -eq 1 ]]; then
        echo "wake-batch(${_WB_AGENT}): previous firing still running for project ${project} (pid ${WAKE_BATCH_GUARD_HOLDER_PID:-unknown}, age ${WAKE_BATCH_GUARD_HOLDER_AGE:-unknown}); skipping"
        # BLOCK-WORTHY: an invariant by design -- one running batch per
        # (project, agent); a second would contend with the first for that
        # project's lock and queue. This project gets no batch from this
        # firing; every other project's batch runs, and the firing exits 0.
        ( unset PGAI_PROJECT_NAME
          pgai_emit_error_contract "wake_batch.previous_firing_running" \
            "wake-batch.sh: an earlier ${_WB_AGENT} batch for project ${project} (pid ${WAKE_BATCH_GUARD_HOLDER_PID:-unknown}, running ${WAKE_BATCH_GUARD_HOLDER_AGE:-unknown}) is still running, so this firing started none for that project; the next firing after it ends runs as usual." \
            "ps -o pid,etime,args -p ${WAKE_BATCH_GUARD_HOLDER_PID:-1}" ) || true
        # CENSUS-ANCHOR: wake-batch-previous-firing-running-01
        exit 0
    elif [[ $guard_rc -ne 0 ]]; then
        echo "wake-batch(${_WB_AGENT}): single-instance guard for project ${project} under ${KANBAN_ROOT}/locks could not be read or written; running unguarded" >&2
    fi
    export PGAI_WAKE_BATCH_PROJECT="$project"
    exec "$WAKE_SCRIPT" "$@"
}

# _wake_batch_inbox_project
# Echo the project whose operator inbox a registry question goes to: the
# first registered project (in _WB_PROJECTS order), else the first project
# directory under <kanban_root>/projects/, whose name the inbox accepts and
# whose directory exists -- the inbox accepts a name the project-name rule
# (PROJECTS_CFG_NAME_RE, lib/projects_cfg.sh) accepts. Echoes nothing when
# there is none.
_wake_batch_inbox_project() {
    local -a candidates=(${_WB_PROJECTS[@]+"${_WB_PROJECTS[@]}"})
    local dir name
    for dir in "${KANBAN_ROOT}/projects"/*/; do
        [[ -d "$dir" ]] && candidates+=("$(basename "$dir")")
    done
    for name in ${candidates[@]+"${candidates[@]}"}; do
        if [[ "$name" =~ $PROJECTS_CFG_NAME_RE && -d "${KANBAN_ROOT}/projects/${name}" ]]; then
            printf '%s\n' "$name"
            return 0
        fi
    done
    return 0
}

# _wake_batch_park_question <question> <meanwhile> <how_to_answer>
# Leave <question> as one open operator-inbox entry (source "wake-batch")
# through pgai_agent_kanban.overwatch.inbox, written with --once so the same
# question met on every firing stays one entry. Logs the entry's ID, or one
# line saying why none was written; never changes the firing's outcome.
_wake_batch_park_question() {
    local question="$1" meanwhile="$2" how_to_answer="$3"
    local project out rc=0
    project="$(_wake_batch_inbox_project)"
    if [[ -z "$project" ]]; then
        echo "wake-batch(${_WB_AGENT}): no project directory under ${KANBAN_ROOT}/projects to hold an operator inbox entry; the question is in this log only"
        return 0
    fi
    how_to_answer+=" Then close this entry: $(printf '%q' "${KANBAN_ROOT}/scripts/inbox.sh") --project ${project} close --id followed by this entry's INBOX ID."
    out="$(pp_run_ops pgai_agent_kanban.overwatch.inbox write_entry --once \
        --kanban-root "$KANBAN_ROOT" --project "$project" --source "wake-batch" \
        --question "$question" --meanwhile "$meanwhile" --how-to-answer "$how_to_answer" 2>&1)" || rc=$?
    if [[ $rc -eq 0 && "$out" =~ (INBOX-[0-9]+) ]]; then
        echo "wake-batch(${_WB_AGENT}): operator inbox entry ${BASH_REMATCH[1]} in project ${project} is open for this"
    else
        echo "wake-batch(${_WB_AGENT}): could not write the operator inbox entry in project ${project} (exit ${rc}): ${out//$'\n'/ }" >&2
    fi
    return 0
}

_WB_REGISTRY="$(projects_cfg_path)"
_WB_REGISTRY_Q="$(printf '%q' "$_WB_REGISTRY")"
declare -a _WB_PROJECTS=()

# A registry that exists but cannot be read is not "nothing to wake": no
# project could be woken until it is fixed, so say so and stop.
if [[ -e "$_WB_REGISTRY" && ! -r "$_WB_REGISTRY" ]]; then
    _wake_batch_no_batch_line "projects.cfg at ${_WB_REGISTRY} exists but cannot be read; no project is woken until it can be"
    _wake_batch_park_question \
        "The project registry ${_WB_REGISTRY} exists but cannot be read by the account cron runs as, so wake-batch starts no wake for any project. Make it readable?" \
        "Every wake-batch firing refuses, with exit status 1, and starts no provider wake script for any project until the registry can be read." \
        "Run chmod u+r ${_WB_REGISTRY_Q} as the file's owner; the next firing wakes every registered project again."
    # BLOCK-WORTHY: verification unable to run -- without the registry the
    # firing cannot tell which projects to wake, so it starts nothing and
    # exits 1 rather than report "nothing to wake".
    ( unset PGAI_PROJECT_NAME
      pgai_emit_error_contract "wake_batch.registry_unreadable" \
        "wake-batch.sh: the project registry ${_WB_REGISTRY} exists but cannot be read, so this firing cannot tell which projects to wake; it started no provider wake script, and the question is parked in the operator inbox." \
        "chmod u+r ${_WB_REGISTRY_Q}" ) || true
    # CENSUS-ANCHOR: wake-batch-registry-unreadable-01
    exit 1
fi

mapfile -t _WB_PROJECTS < <(projects_cfg_list 2>/dev/null || true)
# A [project:...] section whose name the registry does not accept
# ([project:bad.name], [project:bad name], [project:]) is no project to
# projects_cfg_list, so it is read separately and refused below by name
# like any other name that is not plain.
declare -a _WB_UNACCEPTED=()
mapfile -t _WB_UNACCEPTED < <(projects_cfg_unaccepted_names 2>/dev/null || true)

# A firing started for one project (PGAI_WAKE_BATCH_PROJECT set on entry)
# keeps that registered name alone; the batches it forks set the variable
# themselves, below.
_WB_ONLY="${PGAI_WAKE_BATCH_PROJECT:-}"
declare -a _WB_CANDIDATES=()
for _wb_project in ${_WB_PROJECTS[@]+"${_WB_PROJECTS[@]}"}; do
    [[ -n "$_wb_project" && ( -z "$_WB_ONLY" || "$_wb_project" == "$_WB_ONLY" ) ]] && _WB_CANDIDATES+=("$_wb_project")
done
[[ -n "$_WB_ONLY" ]] || _WB_CANDIDATES+=(${_WB_UNACCEPTED[@]+"${_WB_UNACCEPTED[@]}"})

# A signal meant for the firing reaches every batch it started. The traps
# go in before the first fork: the loop below can spend a while per project
# (the registry reads, an inbox write), and a signal in that window must
# still reach the batches already running rather than end this script by
# the default action and leave them unsignalled. A signalled firing starts
# no further batch. Forked batches do not inherit these traps: bash resets
# them in the subshell, and the batch execs the provider wake script.
declare -a _WB_CHILDREN=()
_WB_SIGNAL_STATUS=0
_wake_batch_forward_signal() {
    case "$1" in
        INT) _WB_SIGNAL_STATUS=130 ;;
        HUP) _WB_SIGNAL_STATUS=129 ;;
        *) _WB_SIGNAL_STATUS=143 ;;
    esac
    (( ${#_WB_CHILDREN[@]} == 0 )) || kill -s "$1" "${_WB_CHILDREN[@]}" 2>/dev/null || true
}
trap '_wake_batch_forward_signal TERM' TERM
trap '_wake_batch_forward_signal INT' INT
trap '_wake_batch_forward_signal HUP' HUP

# The project pre-checks (see "ORDER OF A FIRING" in the header), made for
# every project before the first batch starts so the one firing line can
# name each project it skips: the project HALT first, then nothing changed
# since the last idle pass. Shell builtins only: a project skipped here gets
# no batch, no batch log file, no guard record and no program.
declare -A _WB_HALT_SKIP=() _WB_IDLE_SKIP=()
declare -a _WB_HALT_SKIP_ORDER=() _WB_IDLE_SKIP_ORDER=()
# The firing line's account of those skips, in registry order, after
# "starting batches": "; project <name> skipped: <why>" per project.
_wb_skip_text=""
if [[ "$_WB_CHAIN" == true ]]; then
    for _wb_project in ${_WB_CANDIDATES[@]+"${_WB_CANDIDATES[@]}"}; do
        [[ "$_wb_project" =~ $PROJECTS_CFG_NAME_RE ]] || continue
        if wake_batch_precheck_project_halt "$KANBAN_ROOT" "$_WB_AGENT" "$_wb_project"; then
            _WB_HALT_SKIP[$_wb_project]="$WAKE_BATCH_PRECHECK_HALT_PATH"
            _WB_HALT_SKIP_ORDER+=("$_wb_project")
            _wb_skip_text+="; project ${_wb_project} skipped: HALT present at ${WAKE_BATCH_PRECHECK_HALT_PATH}"
        elif wake_batch_precheck_idle_skip "$KANBAN_ROOT" "$_WB_AGENT" "$_wb_project"; then
            _WB_IDLE_SKIP[$_wb_project]="$WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH"
            _WB_IDLE_SKIP_ORDER+=("$_wb_project")
            _wb_skip_text+="; project ${_wb_project} skipped: nothing changed since the last idle pass (idle stamp ${WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH})"
        fi
    done
fi

_wb_announced=false
for _wb_project in ${_WB_CANDIDATES[@]+"${_WB_CANDIDATES[@]}"}; do
    if [[ ! "$_wb_project" =~ $PROJECTS_CFG_NAME_RE ]]; then
        echo "wake-batch(${_WB_AGENT}): project '${_wb_project}' in ${_WB_REGISTRY} is not a plain project name (one matching ${PROJECTS_CFG_NAME_RE}); skipped, every other project is still woken"
        _wake_batch_park_question \
            "The project registry ${_WB_REGISTRY} registers '${_wb_project}', which is not a plain project name (one matching ${PROJECTS_CFG_NAME_RE}), so wake-batch never wakes it. Rename or remove that entry?" \
            "Every other registered project is still woken; '${_wb_project}' is skipped on every firing until its entry is fixed." \
            "Edit ${_WB_REGISTRY_Q}: rename the entry to a plain name such as my-project, or remove it."
        # BLOCK-WORTHY: an invariant by design -- the name becomes part of
        # paths under locks/ and projects/, so only a plain name is woken.
        # This project gets no batch; every other project's batch runs, and
        # the firing's exit code is theirs.
        ( unset PGAI_PROJECT_NAME
          pgai_emit_error_contract "wake_batch.project_name_not_plain" \
            "wake-batch.sh: the project registry ${_WB_REGISTRY} registers '${_wb_project}', which is not a plain project name (one matching ${PROJECTS_CFG_NAME_RE}), so this firing started no batch for it and woke every other registered project." \
            "grep -n -F -- $(printf '%q' "$_wb_project") ${_WB_REGISTRY_Q}" ) || true
        # CENSUS-ANCHOR: wake-batch-project-name-not-plain-01
        continue
    fi
    if [[ -n "${_WB_HALT_SKIP[$_wb_project]+set}" ]]; then
        # BLOCK-WORTHY: approval by design -- the project's HALT, already
        # recorded in its blocked-interval ledger by an earlier batch (the
        # halt marker is current). This project gets no batch; the firing
        # line names it, and every other project's batch runs.
        # CENSUS-ANCHOR: wake-batch-project-halt-01
        continue
    fi
    if [[ -n "${_WB_IDLE_SKIP[$_wb_project]+set}" ]]; then
        # BLOCK-WORTHY: an invariant by design -- the project's last pass for
        # this role was a clean idle pass and no input of it has changed
        # since (its idle stamp stands), so a batch would find nothing again.
        # This project gets no batch; the firing line names it, and every
        # other project's batch runs.
        # CENSUS-ANCHOR: wake-batch-idle-skip-01
        continue
    fi
    if ! projects_cfg_enabled "$_wb_project"; then
        echo "wake-batch(${_WB_AGENT}): $(projects_cfg_disabled_skip_line "$_wb_project")"
        continue
    fi
    if (( _WB_SIGNAL_STATUS != 0 )); then
        echo "wake-batch(${_WB_AGENT}): signalled while starting batches; starting no batch for project ${_wb_project} or any after it"
        break
    fi
    # The firing line goes out just before the first batch starts (see "THE
    # FIRING LINE" in the header), so every batch's own lines follow it.
    if [[ "$_WB_CHAIN" == true && "$_wb_announced" == false ]]; then
        wake_batch_precheck_firing_line "$_WB_AGENT" \
            "${_WB_SLEPT:+slept ${_WB_SLEPT}s (--sleep stagger); }starting batches${_wb_skip_text}"
        _wb_announced=true
    fi
    _wake_batch_run_project "$_wb_project" "$@" ${_WB_BATCH_ARGS[@]+"${_WB_BATCH_ARGS[@]}"} &
    _WB_CHILDREN+=("$!")
done
unset _wb_project _wb_announced _wb_skip_text

if (( ${#_WB_CHILDREN[@]} == 0 )); then
    (( _WB_SIGNAL_STATUS == 0 )) || exit "$_WB_SIGNAL_STATUS"
    if (( ${#_WB_IDLE_SKIP_ORDER[@]} > 0 )); then
        # The reason leads with the idle skip, so the schedule band reads
        # the firing as idle; a project skipped for its HALT is named after.
        _wb_reason="nothing changed since the last idle pass:"
        _wb_sep=" "
        for _wb_project in "${_WB_IDLE_SKIP_ORDER[@]}"; do
            _wb_reason+="${_wb_sep}project ${_wb_project} (idle stamp ${_WB_IDLE_SKIP[$_wb_project]})"
            _wb_sep=", "
        done
        for _wb_project in ${_WB_HALT_SKIP_ORDER[@]+"${_WB_HALT_SKIP_ORDER[@]}"}; do
            _wb_reason+="; project ${_wb_project} skipped: HALT present at ${_WB_HALT_SKIP[$_wb_project]}"
        done
        wake_batch_precheck_done_line "$_WB_AGENT" "$_wb_reason"
        # BLOCK-WORTHY: an invariant by design -- every project this firing
        # would start is unchanged since its last clean idle pass (or under
        # its own HALT, already recorded); the firing starts nothing and
        # exits 0, its firing line naming each project.
        # CENSUS-ANCHOR: wake-batch-idle-skip-02
        exit 0
    fi
    if (( ${#_WB_HALT_SKIP_ORDER[@]} > 0 )); then
        _wb_halt_paths=""
        for _wb_project in "${_WB_HALT_SKIP_ORDER[@]}"; do
            _wb_halt_paths+="${_wb_halt_paths:+, }${_WB_HALT_SKIP[$_wb_project]}"
        done
        wake_batch_precheck_done_line "$_WB_AGENT" "HALT present at ${_wb_halt_paths}"
        # BLOCK-WORTHY: approval by design -- every project this firing
        # would start is under its own HALT, already recorded; the firing
        # starts nothing and exits 0, its firing line naming each HALT.
        # CENSUS-ANCHOR: wake-batch-project-halt-02
        exit 0
    fi
    _wake_batch_no_batch_line "no registered, enabled project in $(projects_cfg_path); nothing to wake"
    exit 0
fi

# Wait for every batch. A trapped signal interrupts `wait` with a status
# above 128 while the batch still runs; wait for it again in that case.
_wb_exit=0
for _wb_child in "${_WB_CHILDREN[@]}"; do
    while :; do
        _wb_status=0
        wait "$_wb_child" || _wb_status=$?
        if (( _wb_status > 128 )) && kill -0 "$_wb_child" 2>/dev/null; then
            continue
        fi
        break
    done
    if (( _wb_exit == 0 && _wb_status != 0 )); then
        _wb_exit=$_wb_status
    fi
done
exit "$_wb_exit"
