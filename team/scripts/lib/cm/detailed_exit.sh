#!/usr/bin/env bash
# team/scripts/lib/cm/detailed_exit.sh
#
# What cm/release.sh and cm/open-rc.sh give a scripted caller: the exit
# status a release HALT ends with under --detailed-exit, and the refusal
# both scripts give inside a diagnosis session (PGAI_CM_DIAGNOSIS=1).
#
# --detailed-exit
# ----------------
# Without the flag every exit status is as it always was. With it, a
# release HALT (cm_halt, release_preflight.sh) exits 7 instead of 1, after
# the HALT file, the release-state.md HALT Event and the operator inbox
# entry are written exactly as before. Under --decide-only a HALT decision
# still exits 3: cm_halt hands a decide-only run to release_decide_only.sh
# before it writes anything or reaches the exit here. open-rc.sh's
# cm-open-rc.active-rc-exists refusal exits 8 under the flag, and release.sh's
# approval-gate refusal (release_approval_gate.sh) exits 9; each exit sits
# at the refusal itself. release.sh sets _CM_DETAILED_EXIT=true when it
# parses the flag; open-rc.sh keeps its own DETAILED_EXIT_ARG.
#
# Diagnosis session
# ------------------
# A session started with PGAI_CM_DIAGNOSIS=1 looks into a run the wake
# already made, and a second run would write over what it is looking at.
# Both scripts refuse before they read or write any project or repository
# state, and exit 1. --help still runs, and so does release.sh
# --decide-only, which writes nothing. The wake's own run is in the task's
# operation log, $KANBAN_ROOT/projects/<project>/tasks/<task id>/logs/
# release.log or logs/open-rc.log (the scripted CM run writes every command's
# output there), and the refusal names that file for the session's
# PGAI_TASK_ID. With PGAI_TASK_ID unset the task is not known, and the
# remedy shows the newest operation log of the project's tasks (of every
# project's, when no project was given either).
#
# Public API
# -----------
#   cm_diagnosis_session_active
#       Returns 0 when PGAI_CM_DIAGNOSIS is 1, else 1.
#   cm_diagnosis_session_refusal <script> <error_key> <still_runs> <project>
#       Prints the refusal's dual-channel block on stderr, through
#       pgai_format_error_contract: the emitter's refusal-ledger record
#       would be a write. <script> is the script's file name (release.sh or
#       open-rc.sh; its stem names the operation log), <still_runs> the
#       invocations that still run, <project> the project the run was asked
#       about (--project, else PGAI_PROJECT_NAME; empty when neither is
#       given). The caller exits 1 at its own censused site.
#   cm_release_halt_detailed_exit
#       Exits 7. cm_halt calls it last, and only under --detailed-exit.
#
# Globals read: PGAI_CM_DIAGNOSIS, PGAI_TASK_ID, PGAI_AGENT_KANBAN_ROOT_PATH
# (else KANBAN_ROOT).
#
# Dependencies (sourced by the caller): team/scripts/lib/error_contract.sh
# (pgai_format_error_contract).

# Guard against double-sourcing.
if declare -F cm_diagnosis_session_active >/dev/null 2>&1; then
  return 0
fi

# Helper: is this a diagnosis session?
cm_diagnosis_session_active() {
  [[ "${PGAI_CM_DIAGNOSIS:-}" == "1" ]]
}

# Helper: print the diagnosis-session refusal (see the header doc).
# Usage: cm_diagnosis_session_refusal <script> <error_key> <still_runs> <project>
cm_diagnosis_session_refusal() {
  local script="$1" error_key="$2" still_runs="$3" project="${4:-}"
  local root="${PGAI_AGENT_KANBAN_ROOT_PATH:-${KANBAN_ROOT:-}}"
  local op="${script%.sh}" task_id="${PGAI_TASK_ID:-}"
  local where remedy
  if [[ -n "$project" && -n "$task_id" ]]; then
    local log_path="${root}/projects/${project}/tasks/${task_id}/logs/${op}.log"
    where="The wake already ran ${script} for task ${task_id}, and that run's output is in the task's ${op} log, ${log_path}."
    remedy="tail -n 200 $(printf '%q' "$log_path")"
  else
    # No task (or no project) to name: point at the newest operation log the
    # wake's scripted runs left, matched by a glob the shell expands.
    local tasks_dir="${root}/projects/${project:-*}/tasks"
    where="The wake already ran ${script}, and its scripted run writes that run's output to the task's own logs/${op}.log under ${tasks_dir}/. PGAI_TASK_ID is not set, so this session's task is not known; the remedy shows the newest such log."
    if [[ -n "$project" ]]; then
      remedy="tail -n 200 \"\$(ls -t $(printf '%q' "${root}/projects/${project}/tasks")/*/logs/${op}.log | head -n 1)\""
    else
      remedy="tail -n 200 \"\$(ls -t $(printf '%q' "${root}/projects")/*/tasks/*/logs/${op}.log | head -n 1)\""
    fi
  fi
  echo "" >&2
  pgai_format_error_contract "$error_key" \
    "PGAI_CM_DIAGNOSIS=1 is set, so this is a diagnosis session and ${script} did not run: nothing was read or written. ${where} Read it there rather than running ${script} again. In a diagnosis session these still run: ${still_runs}." \
    "$remedy" >&2
  echo "" >&2
}

# Helper: end a release HALT with the detailed status.
cm_release_halt_detailed_exit() {
  # BLOCK-WORTHY: the status every release HALT ends with under
  # --detailed-exit -- cm_halt has written the HALT file, the HALT Event and
  # the inbox entry and printed the dual-channel block; this exit tells a
  # scripted caller the run stopped on a HALT (7, where a plain run exits 1).
  # CENSUS-ANCHOR: release-detailed-exit-halt-01
  exit 7
}
