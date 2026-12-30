#!/usr/bin/env bash
# pm-agent.sh
# Validate a requirements document and drop a PM decomposition ticket into
# the pm_backlog queue. The PM subagent processes it when wake-batch.sh --agent=pm
# is invoked.
#
# This is a one-shot human-initiated tool. You run it when you want to queue
# a project spec for decomposition into kanban tickets. A requirements file in
# the project's requirements/ folder is recorded as queued once its ticket is
# in pm_backlog: its ## Status becomes running and its ## PM Task names the
# ticket (a done or wont-do file keeps its status), so the release that ships
# it marks it done. A running file whose PM task still has its task folder
# and a pm_backlog line that is not [x] is already queued: the script names
# that ticket, queues nothing and exits 0 (a line whose task folder is gone,
# as a delete that stopped half way leaves it, holds nothing). So is a running
# file, or one outside requirements/, whose ## Target Version has tickets in
# work (a task of that version not DONE or WONT-DO with a queue line): the
# script names the version, queues nothing and exits 0.
# It does NOT start execution — that's a separate decision (run wake-batch.sh --agent=pm
# after reviewing the queue).
#
# Usage:
#   pm-agent.sh <requirements.md>                          # queue PM ticket (ceiling enforced; on a
#                                                          #  semver project the version in a
#                                                          #  vX.Y.Z-<slug>.md name is the target --
#                                                          #  only --auto resolves an auto version)
#   pm-agent.sh <requirements.md> --dry-run                # preview only, don't write ticket
#   pm-agent.sh <requirements.md> --max-tasks 10           # limit task count (stored in ticket)
#   pm-agent.sh <requirements.md> --override-ceiling       # queue even if Target Version exceeds ceiling
#   pm-agent.sh --auto                                     # run discovery pipeline until idle or blocked
#                                                          # (scans bugs/, priority/, and requirements/
#                                                          #  looping until no more work or Active RC guard)
#   pm-agent.sh --auto --project <name>                    # the same for that one project alone
#
# Configuration:
#   PGAI_AGENT_KANBAN_ROOT_PATH  — kanban root (when unset, read from this install's shell-env)
#   PM_MAX_TASKS                         — task ceiling written into the PM ticket's Constraints (default: 15)
#
# Optional sourced files (in kanban root):
#   bashrc  — personal shell config
#   env     — wake script tunables (PM_MAX_TASKS lives here too)

# --- Bootstrap: self-locate → source shell-env → fail loud ---
# Must happen before the first use of PGAI_AGENT_KANBAN_ROOT_PATH so the
# script runs from a fresh shell without manual pre-sourcing.  Explicit
# operator exports win via env_bootstrap.sh's idempotency guard.
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh" || exit 1

# --- Resolve kanban root ---
# PGAI_AGENT_KANBAN_ROOT_PATH is now set by env_bootstrap.sh or the operator.
TEAM_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"

# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$TEAM_ROOT" && ! -d "$TEAM_ROOT" ]]; then
  echo "ERROR: kanban root not found: $TEAM_ROOT" >&2
  echo "Set PGAI_AGENT_KANBAN_ROOT_PATH or run install.sh" >&2
  exit 1
fi

# --- Source optional config files ---
# This MUST happen before `set -euo pipefail`. User bashrc files commonly
# contain unset variable references, conditional aliases that return non-zero,
# or interactive-only checks that would trip strict mode and silently kill
# the script. We accept whatever the user sources, then enable strict mode
# for our own code.
[[ -f "$TEAM_ROOT/bashrc" ]] && source "$TEAM_ROOT/bashrc"
[[ -f "$TEAM_ROOT/env" ]] && source "$TEAM_ROOT/env"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=lib/config_loader.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config_loader.sh"
config_startup_prelude "$TEAM_ROOT"
# Source: kanban.cfg [paths] — INI format replaces legacy config.cfg
# Source ini_parser.sh directly since project_paths.sh has not been sourced yet.
_PM_SCRIPT_DIR_TMP="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
[[ -f "${_PM_SCRIPT_DIR_TMP}/lib/ini_parser.sh" ]] && source "${_PM_SCRIPT_DIR_TMP}/lib/ini_parser.sh"
# shellcheck source=lib/dev_tree.sh
source "${_PM_SCRIPT_DIR_TMP}/lib/dev_tree.sh"
unset _PM_SCRIPT_DIR_TMP
# --- The python3 check, on its own ahead of the first Python step (the
#     dev-tree lookup below, whose subshell would print the guard's refusal
#     and forget it): a python3 older than 3.12 gets the guard's
#     python_version_guard.too_old refusal as the only error. --help and -h
#     run no Python step this check guards, so they skip it. ---
# shellcheck source=lib/pp_run_ops.sh
declare -F pp_python_check >/dev/null 2>&1 || source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/pp_run_ops.sh"
case " $* " in
  *" --help "* | *" -h "*) ;;
  *)
    if ! pp_python_check pgai_agent_kanban.lib.dev_tree; then
      # BLOCK-WORTHY (docs/blocking-site-census.md): the decomposition runs in
      # package Python this python3 cannot run; the guard printed its
      # dual-channel refusal and nothing was read or written.
      # CENSUS-ANCHOR: pm-agent-python-too-old-01
      exit 1
    fi
    ;;
esac
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"
# Classification (a): pm-agent only reads/writes $KANBAN_ROOT task queue files;
# no dev tree access required. Global require_dev_tree removed (D5).

# --- Now enable strict mode for our own code ---
set -euo pipefail

# --- Source project paths helper ---
KANBAN_ROOT="$TEAM_ROOT"
export KANBAN_ROOT
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
if [[ -f "$_SCRIPT_DIR/lib/project_paths.sh" ]]; then
    source "$_SCRIPT_DIR/lib/project_paths.sh"
fi

# --- Source project registry helpers (projects_cfg_list, pp_project_halted) ---
# Must be sourced AFTER project_paths.sh (it uses pp_* helpers internally).
if [[ -f "$_SCRIPT_DIR/lib/projects.sh" ]]; then
    source "$_SCRIPT_DIR/lib/projects.sh"
fi

# --- Source shared task-ID helper ---
if [[ -f "$_SCRIPT_DIR/lib/task_ids.sh" ]]; then
    source "$_SCRIPT_DIR/lib/task_ids.sh"
fi

# --- Source shared argument parser ---
# shellcheck source=lib/argparse.sh
source "${_SCRIPT_DIR}/lib/argparse.sh"

# --- Source workflow dispatcher ---
# Required for wf_load_plugin / wf_version_semantics in the ceiling check.
# Include-guarded so re-sourcing (e.g. in test shells) is safe.
if ! declare -F wf_load_plugin >/dev/null 2>&1; then
    # shellcheck source=lib/workflow.sh
    source "${_SCRIPT_DIR}/lib/workflow.sh"
fi

# --- Defaults ---
MAX_TASKS="${PM_MAX_TASKS:-15}"
DRY_RUN=false
REQUIREMENTS_FILE=""
AUTO=false
OVERRIDE_CEILING=false
TARGET_AS_WRITTEN=false

# --- Parse args ---
# Value-taking flags: max-tasks.  Boolean flags: dry-run, override-ceiling,
# target-as-written, auto, help, h.
_pm_print_usage() {
  cat <<EOF
Usage: pm-agent.sh <requirements.md> [options]
       pm-agent.sh --auto [--project <name>]

Three operating modes:
  1. Manual:       pm-agent.sh <requirements.md>
                   Queue a specific requirements doc for PM decomposition.
                   Bypasses the discovery pipeline but still enforces version
                   ceilings from project.cfg. Use --override-ceiling to bypass.
                   On a semver project the version in a vX.Y.Z-<slug>.md
                   name is the target: an empty or absent ## Target Version,
                   or the template's vX.Y.Z placeholder, takes it and it is
                   written into the doc; a dotted version (v optional) is
                   written back in the vX.Y.Z form. A dotted version other
                   than the name's is refused (requirements.target_version_mismatch),
                   and so are auto and next-patch (exit 1, nothing written),
                   because only the discovery pipeline (--auto) resolves the
                   next patch, writing it into the doc before it queues PM.
                   A doc in the project's requirements/ folder then reads
                   ## Status running with its ## PM Task naming the ticket
                   (a done or wont-do doc keeps its status); a running doc
                   whose PM ticket is still queued is not queued again, and
                   neither is a running doc, or one outside requirements/,
                   whose version has tickets in work (a task of that version
                   not DONE or WONT-DO with a queue line).
  2. One-shot:     pm-agent.sh --auto
                   Run the discovery pipeline until idle or blocked. Loops
                   through bugs/, priority/, and requirements/ in order,
                   advancing one step per iteration until nothing remains
                   to process or Active RC blocks further work. Equivalent
                   to running multiple cron iterations in one command.
                   While any task in a role queue is unfinished (or an RC
                   is open) each iteration exits idle before scanning.
                   Scans run without the project's repo lock; a write
                   (bundle, PM ticket) takes it first, waiting up to
                   [wake] lock_wait_seconds (default 120) for a holder
                   to let go; if it is still held after that, the write
                   is left for the next run.
  3. Continuous:   (set up cron with wake-batch.sh --agent=pm)
                   The same pipeline as --auto, but driven by cron and
                   running one iteration per cron firing over time.

Options:
  --auto               Run discovery pipeline until idle or blocked (no requirements file needed);
                       every registered project, or only the one --project names
  --dry-run            Preview the ticket that would be created without writing anything
                       (manual mode only — has no effect with --auto)
  --max-tasks N        Task ceiling written into the PM ticket's Constraints (default: 15);
                       a README constraint for the PM agent, not enforced by any script.
                       Also accepted as --max-tasks=N.
  --override-ceiling   Bypass the version ceiling check for this invocation. A warning
                       is emitted to stderr when the ceiling is exceeded but --override-ceiling
                       is passed; the PM ticket is created anyway. Without this flag, a
                       requirements file whose Target Version exceeds the project ceiling
                       (max_minor, max_major, max_patch in project.cfg; an absent key is its
                       default 13, 0 or 21, and only 'none' lifts a cap), or whose project
                       has an unreadable ceiling value, causes the script to exit non-zero
                       without creating any task folder or backlog entry.
  --target-as-written  Take a ## Target Version vX.Y.Z as written even when it differs
                       from the version in the file name, instead of refusing it.
  --project <name>     Project name (required when PGAI_PROJECT_NAME is not set in manual
                       mode). With --auto it limits the run, and the PM wake it starts, to
                       that one project; PGAI_PROJECT_NAME does not. Resolved as an exact
                       name, then an unambiguous prefix; an unregistered name is refused
                       (project_resolve.not_found, exit 1)
  --help, -h           Show this help

The PM agent does NOT start execution. After queueing, run:
  wake-batch.sh --agent=pm
to have the PM subagent process the ticket and decompose it into tasks.
EOF
}

argparse_parse --value-flags "max-tasks project" -- "$@"

# Emit clear error for value-taking flags given with no value.
if argparse_missing "max-tasks"; then
  echo "ERROR: --max-tasks requires a value." >&2
  exit 1
fi
if argparse_missing "project"; then
  echo "ERROR: --project requires a project name." >&2
  exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
  _pm_print_usage; exit 0
fi

# Reject unknown flags.
for _flag in "${!ARGPARSE_FLAGS[@]}"; do
  case "$_flag" in
    max-tasks|dry-run|override-ceiling|target-as-written|auto|help|h|project) ;;
    *)
      echo "ERROR: Unknown option: --${_flag}" >&2
      exit 1 ;;
  esac
done
unset _flag

# Extract positional arguments (first positional = REQUIREMENTS_FILE; no others allowed).
for _pos in "${ARGPARSE_POSITIONAL[@]+"${ARGPARSE_POSITIONAL[@]}"}"; do
  case "$_pos" in
    -h) _pm_print_usage; exit 0 ;;
    -*)
      echo "ERROR: Unknown option: $_pos" >&2
      exit 1 ;;
    *)
      if [[ -z "$REQUIREMENTS_FILE" ]]; then
        REQUIREMENTS_FILE="$_pos"
      else
        echo "ERROR: Unexpected argument: $_pos" >&2
        exit 1
      fi
      ;;
  esac
done
unset _pos

# Extract boolean flags.
if argparse_has "dry-run";           then DRY_RUN=true; fi
if argparse_has "override-ceiling";  then OVERRIDE_CEILING=true; fi
if argparse_has "target-as-written"; then TARGET_AS_WRITTEN=true; fi
if argparse_has "auto";              then AUTO=true; fi

# Extract value flags.
if argparse_has "max-tasks"; then MAX_TASKS="${ARGPARSE_FLAGS[max-tasks]}"; fi
_PM_PROJECT_ARG=""
if argparse_has "project"; then _PM_PROJECT_ARG="${ARGPARSE_FLAGS[project]}"; fi

if [[ "$AUTO" == "true" ]]; then
  # --- Auto mode: run the discovery pipeline until idle or blocked. ---
  # Each iteration advances the pipeline by one step (bugs → priority →
  # requirements → idle). We loop while any registered project still has work
  # (DISCOVERY_LAST_STATUS == produced_work) so that a single --auto invocation
  # achieves what multiple cron firings do over time, without changing the
  # pipeline's single-iteration semantics.
  #
  # Multi-project iteration:
  # Loops over all projects registered in projects.cfg via projects_cfg_list,
  # or over the one project --project names (resolved as manual mode resolves
  # it: exact name, then an unambiguous prefix; a name no project is
  # registered under is refused, project_resolve.not_found, exit 1, before
  # anything is read or written). PGAI_PROJECT_NAME does not limit the run.
  # For each
  # project:
  #   - projects.cfg enabled=false (projects_cfg_enabled) skips that project.
  #   - Per-project HALT (projects/<name>/HALT) skips that project.
  #   - Global HALT ($TEAM_ROOT/HALT) exits the entire auto mode.
  #   - MAX_AUTO_ITERS is enforced PER PROJECT so project A cannot starve B.
  #
  # The cron-driven path (wake-batch.sh) calls discovery_run_pipeline
  # directly and is NOT affected by this loop — it only calls the function once
  # per cron firing, as before.
  #
  # Repo lock: discovery_run_pipeline is called here with no
  # DISCOVERY_WRITE_LOCK_HOOK, so discovery takes the project's repo lock
  # itself at its first write -- waiting up to [wake] lock_wait_seconds
  # (LOCK_WAIT_SECONDS, default 120) for a holder to let go -- and releases
  # it before returning (see lib/discovery.sh, "Repo-lock scope"). It is
  # free again by the time the post-discovery wake-batch.sh call below
  # takes it for the PM dispatch.

  if [[ -n "$_PM_PROJECT_ARG" ]]; then
    _PM_PROJECT_ARG="$(pp_resolve_project_name "$_PM_PROJECT_ARG")" || exit 1
  fi

  if [[ -f "$_SCRIPT_DIR/lib/discovery.sh" ]]; then
    # shellcheck source=lib/discovery.sh
    source "$_SCRIPT_DIR/lib/discovery.sh"
  else
    echo "ERROR: discovery.sh not found at $_SCRIPT_DIR/lib/discovery.sh" >&2
    exit 1
  fi

  # Safety cap per project. Applied independently so one project's activity
  # cannot exhaust the budget for other registered projects.
  MAX_AUTO_ITERS="${MAX_AUTO_ITERS:-10}"

  echo "=== PM Agent: --auto (discovery pipeline until idle or blocked) ==="

  # Global HALT check: if the global halt flag is present, exit before the loop.
  # Per-project HALT is checked inside the loop (project-by-project).
  if [[ -f "${TEAM_ROOT}/HALT" ]]; then
    echo "--- auto: global HALT flag present at ${TEAM_ROOT}/HALT; stopping ---"
    exit 0
  fi

  # Per-project iteration counters (associative array keyed by project name).
  # Tracks how many iterations we have run for each project so MAX_AUTO_ITERS
  # is enforced independently per project.
  declare -A _pm_auto_iters=()
  # Per-project done flag: set to 1 when a project reaches idle or blocked or
  # exceeds MAX_AUTO_ITERS. Once done, the project is skipped in all subsequent
  # rounds without logging redundant messages.
  declare -A _pm_auto_done=()

  # Outer loop: each pass visits all projects once. Exits when every registered
  # project is done (idle / blocked / capped) or when no project produced work
  # in the most recent pass (quiescence guard).
  while true; do
    _round_any_produced=false
    _round_all_done=true

    while IFS= read -r _pm_proj; do
      [[ -z "$_pm_proj" ]] && continue

      # Skip projects already marked done in a previous round.
      if [[ "${_pm_auto_done[$_pm_proj]:-0}" == "1" ]]; then
        continue
      fi

      _round_all_done=false

      # Global HALT re-check inside the loop: honor a HALT dropped mid-run.
      if [[ -f "${TEAM_ROOT}/HALT" ]]; then
        echo "--- auto: global HALT detected mid-run; stopping ---"
        exit 0
      fi

      # Disabled project (projects.cfg enabled=false): skipped before any
      # discovery scan or repo lock, and marked done so the skip line is
      # narrated once per run, not once per round.
      if ! projects_cfg_enabled "$_pm_proj"; then
        echo "--- auto: $(projects_cfg_disabled_skip_line "$_pm_proj") ---"
        _pm_auto_done[$_pm_proj]=1
        continue
      fi

      # Per-project HALT check.
      if pp_project_halted "$_pm_proj" 2>/dev/null; then
        echo "--- auto: project ${_pm_proj}: per-project HALT present, skipping ---"
        _pm_auto_done[$_pm_proj]=1
        continue
      fi

      # Per-project iteration cap.
      _pm_auto_iters[$_pm_proj]=$(( ${_pm_auto_iters[$_pm_proj]:-0} + 1 ))
      _pm_proj_iter="${_pm_auto_iters[$_pm_proj]}"

      if [[ "$_pm_proj_iter" -gt "$MAX_AUTO_ITERS" ]]; then
        echo "WARNING: project ${_pm_proj}: --auto hit MAX_AUTO_ITERS (${MAX_AUTO_ITERS}); stopping for this project to prevent infinite loop." >&2
        _pm_auto_done[$_pm_proj]=1
        continue
      fi

      echo "--- auto project=${_pm_proj} iteration=${_pm_proj_iter} ---"
      discovery_run_pipeline "$_pm_proj"

      case "${DISCOVERY_LAST_STATUS:-idle}" in
        produced_work)
          # Pipeline did something; this project may have more work next round.
          echo "--- project ${_pm_proj} iteration ${_pm_proj_iter}: produced_work ---"
          _round_any_produced=true

          # --- Post-discovery iteration ---
          # When discovery Step 3 queued a PM task (chain was idle), immediately
          # process the fresh task via wake-batch.sh --agent=pm --max-tasks 1 rather
          # than waiting for the next cron firing. Mirrors the same fix in
          # run_project_chain. Bounded to ONE task. Three safety gates:
          #   Gate 1: HALT re-check (HALT could arrive between discovery and now)
          #   Gate 2: Active RC re-check (defense-in-depth against Step 1/2 false positives)
          #   Gate 3: wake-batch.sh pm's own empty-queue guard (natural fallback)
          if [[ -f "${TEAM_ROOT}/HALT" ]]; then
            echo "--- project ${_pm_proj}: post-discovery iteration: HALT flag present, skipping ---"
          else
            _pm_post_disc_active_rc="$(_disc_active_rc_value "$_pm_proj")" || _pm_post_disc_active_rc="unreadable"
            if [[ -n "$_pm_post_disc_active_rc" && "$_pm_post_disc_active_rc" != "none" ]]; then
              echo "--- project ${_pm_proj}: post-discovery iteration: Active RC=${_pm_post_disc_active_rc}, skipping (safety gate) ---"
            else
              echo "--- project ${_pm_proj}: post-discovery iteration: chain idle, processing fresh PM task ---"
              _wake_script="${_SCRIPT_DIR}/wake-batch.sh"
              if [[ -x "$_wake_script" ]]; then
                # --max-tasks 1: process exactly one task (the freshly-queued PM task).
                # STOP_REASON in that invocation will be "reached MAX_TASKS_PER_WAKE"
                # (not "no more BACKLOG tasks"), so discovery does NOT re-fire inside it.
                # With --project the wake starts a batch for that project alone
                # (PGAI_WAKE_BATCH_PROJECT); without it, one for every project.
                PGAI_WAKE_BATCH_PROJECT="$_PM_PROJECT_ARG" "$_wake_script" --agent=pm --max-tasks 1
              else
                echo "--- WARNING: wake-batch.sh not executable at ${_wake_script}; PM task queued but not processed in this firing ---" >&2
              fi
            fi
          fi
          ;;
        blocked)
          echo "--- project ${_pm_proj}: pipeline blocked (Active RC in flight or HALT); done for this project ---"
          _pm_auto_done[$_pm_proj]=1
          ;;
        idle|*)
          echo "--- project ${_pm_proj}: pipeline idle; nothing more to do ---"
          _pm_auto_done[$_pm_proj]=1
          ;;
      esac
    done < <(if [[ -n "$_PM_PROJECT_ARG" ]]; then
               printf '%s\n' "$_PM_PROJECT_ARG"
             else
               projects_cfg_list 2>/dev/null
             fi)

    # Exit if every project is done (all produced nothing or all halted/capped).
    if [[ "$_round_all_done" == "true" || "$_round_any_produced" == "false" ]]; then
      echo "--- auto: all projects idle or blocked; exiting ---"
      exit 0
    fi
  done
fi

# --- Manual mode: validate requirements file ---
if [[ -z "$REQUIREMENTS_FILE" ]]; then
  echo "ERROR: Requirements file is required (or use --auto for one-shot pipeline mode)." >&2
  echo "Usage: pm-agent.sh <requirements.md> [--dry-run] [--max-tasks N]" >&2
  echo "       pm-agent.sh --auto" >&2
  exit 1
fi

if [[ ! -f "$REQUIREMENTS_FILE" ]]; then
  echo "ERROR: Requirements file not found: $REQUIREMENTS_FILE" >&2
  exit 1
fi

# Resolve to absolute path so the subagent can read it from any cwd
REQUIREMENTS_FILE="$(cd "$(dirname "$REQUIREMENTS_FILE")" && pwd)/$(basename "$REQUIREMENTS_FILE")"

# --- Extract Target Version from requirements file ---
# Read through read_md_field (lib/md_field.sh), which tolerates the shapes an
# editor leaves (blank lines before the value, an inline
# "## Target Version: v1.2.3"); the value is the section's first line, with a
# whole-line **bold** or __bold__ wrapper removed. On a label project a
# value starting v<digit> (or V<digit>, written back as v) is the version
# carried into the ticket's ## Release Version and anything else reads as
# "none"; a semver project reads it together with the file name below.
# _PM_TARGET_SECTION keeps that line for the semver reading and
# _RAW_TARGET_VERSION the line without whitespace; an absent field reads as
# empty.
if ! declare -F read_md_field >/dev/null 2>&1; then
    # shellcheck source=lib/md_field.sh
    source "${_SCRIPT_DIR}/lib/md_field.sh"
fi
_RAW_TARGET_VERSION="$(read_md_field --end-at-subheading --closed-fences "$REQUIREMENTS_FILE" "Target Version" 2>/dev/null)" || _RAW_TARGET_VERSION=""
_RAW_TARGET_VERSION="${_RAW_TARGET_VERSION%%$'\n'*}"
_RAW_TARGET_VERSION="${_RAW_TARGET_VERSION%"${_RAW_TARGET_VERSION##*[![:space:]]}"}"
if [[ "$_RAW_TARGET_VERSION" =~ ^\*\*(.+)\*\*$ || "$_RAW_TARGET_VERSION" =~ ^__(.+)__$ ]]; then
    _RAW_TARGET_VERSION="${BASH_REMATCH[1]}"
fi
_PM_TARGET_SECTION="$_RAW_TARGET_VERSION"
_RAW_TARGET_VERSION="$(printf '%s' "$_RAW_TARGET_VERSION" | tr -d '[:space:]')"
if [[ "$_RAW_TARGET_VERSION" =~ ^[vV][0-9] ]]; then
    TARGET_VERSION="v${_RAW_TARGET_VERSION:1}"
else
    TARGET_VERSION="none"
fi

# --- Resolve target project ---
# Resolution order (highest to lowest precedence):
#   1. --project <name> CLI flag (captured in _PM_PROJECT_ARG above)
#   2. $PGAI_PROJECT_NAME environment variable (set by discovery.sh or operator)
#   3. FAIL — no silent default to the first registered project.
# Absent an explicit project, the PM agent cannot determine where to write the
# task folder, the pm_backlog marker, or the materializer --team-root.
# The name is then resolved against projects.cfg (exact name, then an
# unambiguous prefix): a name no project is registered under is refused
# (project_resolve.not_found) before anything is written.
_PM_EFFECTIVE_PROJECT="${_PM_PROJECT_ARG:-${PGAI_PROJECT_NAME:-}}"
_TARGET_PROJECT="$(pp_require_project_context "$_PM_EFFECTIVE_PROJECT")" || {
    echo "ERROR: no project specified; pass --project <name> or set PGAI_PROJECT_NAME" >&2
    exit 1
}
_TARGET_PROJECT="$(pp_resolve_project_name "$_TARGET_PROJECT")" || exit 1

# --- Version semantics (sentinel and ceiling checks below) ---
# Ceiling checks and the auto-sentinel refusal are semver consumption
# checkpoints — they are meaningless for label or none projects where
# versions are names, not numbers. Load the workflow plugin to query the
# project's declared version_semantics (mirrors the equivalent gate in
# discovery eligibility).
_pm_wf_type="$(pp_workflow_type "$_TARGET_PROJECT" 2>/dev/null)" || _pm_wf_type="release"
_pm_wf_load_exit=0
set +e
wf_load_plugin "$_pm_wf_type"
_pm_wf_load_exit=$?
set -e
if [[ $_pm_wf_load_exit -ne 0 ]]; then
    # Plugin load failed — default to semver (safe: enforces ceiling rather
    # than skipping it; matches the analogous fallback in discovery.sh).
    _pm_version_semantics="semver"
else
    _pm_version_semantics="$(wf_version_semantics)"
fi

# --- Target Version on a semver project ---
# The rule discovery and intake follow (requirements_target in
# pgai_agent_kanban.lib.filename_contract): the version in a
# vX.Y.Z-<slug>.md name is the target. An absent or empty section, the
# template's vX.Y.Z placeholder or any other non-version value takes it; a
# dotted section (v optional) names it; auto / next-patch -- or no version
# anywhere -- ask for the next free patch, which only discovery resolves; a
# dotted section other than the name's asks for two versions and is refused.
# A name carrying no version whose section is some other text (a copied
# template's comment) is queued as it always was, Release Version none.
# The chosen vX.Y.Z goes into the ticket's ## Release Version and, when the
# section does not already read it, into the section (below, once nothing
# else can refuse) -- as discovery writes it before it runs this script.
# --target-as-written takes a dotted section as written even when it
# differs from the name; a section written as a version without exactly
# three numbers (v0.4) is refused with or without it. Discovery does not pass it: it renames an auto file
# to the version it resolved before it runs this script.
_PM_TARGET_WRITE=""
if [[ "$_pm_version_semantics" == "semver" ]]; then
    declare -F pp_run_ops >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
    _pm_target_kind="" _pm_target_chosen="" _pm_name_version="" _pm_mismatch_reason=""
    {
        IFS= read -r _pm_target_kind
        IFS= read -r _pm_target_chosen
        IFS= read -r _pm_name_version
        IFS= read -r _pm_mismatch_reason || true
    } < <(pp_run_ops pgai_agent_kanban.lib.filename_contract target \
            "$(basename "$REQUIREMENTS_FILE")" "$_PM_TARGET_SECTION")
    # A section without exactly three numbers (v0.4) names no version to
    # take as written: it stays a mismatch.
    if [[ "$_pm_target_kind" == "mismatch" && "$TARGET_AS_WRITTEN" == "true" \
        && "$_pm_target_chosen" =~ ^[vV]?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        _pm_target_kind="explicit"
    fi
    case "$_pm_target_kind" in
        explicit|from-name)
            TARGET_VERSION="$_pm_target_chosen"
            read -r _pm_section_token _ <<< "$_PM_TARGET_SECTION" || true
            if [[ "${_pm_section_token:-}" != "$TARGET_VERSION" ]]; then
                _PM_TARGET_WRITE="$TARGET_VERSION"
            fi
            ;;
        mismatch)
            _pm_req_base="$(basename "$REQUIREMENTS_FILE")"
            if [[ "$_pm_target_chosen" =~ ^[vV]?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
                _pm_renamed="$(dirname "$REQUIREMENTS_FILE")/${_pm_target_chosen}-${_pm_req_base#*-}"
                _pm_mismatch_remedy="Rename the file to the version its ## Target Version names, then re-run: mv $(printf '%q' "$REQUIREMENTS_FILE") $(printf '%q' "$_pm_renamed") && $(printf '%q' "${_SCRIPT_DIR}/pm-agent.sh") $(printf '%q' "$_pm_renamed") --project $(printf '%q' "$_TARGET_PROJECT")"
            else
                # A section without exactly three numbers (v0.4): set it to
                # the name's version, or to auto (resolved by --auto) when
                # the name carries none.
                _pm_fix="${_pm_name_version:-auto}"
                _pm_digits="${_pm_target_chosen#[vV]}"
                _pm_digits="${_pm_digits//./\\.}"
                _pm_sed="/^##[[:space:]]+Target[[:space:]]+Version/,/^##[[:space:]]/ s/^([[:space:]]*)[vV]?${_pm_digits}([[:space:]].*)?\$/\\1${_pm_fix}/"
                _pm_rerun="$(printf '%q' "$REQUIREMENTS_FILE")"
                [[ -z "$_pm_name_version" ]] && _pm_rerun="--auto"
                _pm_mismatch_remedy="Set its ## Target Version to ${_pm_fix}, then re-run: sed -i -E $(printf '%q' "$_pm_sed") $(printf '%q' "$REQUIREMENTS_FILE") && $(printf '%q' "${_SCRIPT_DIR}/pm-agent.sh") ${_pm_rerun} --project $(printf '%q' "$_TARGET_PROJECT")"
            fi
            # BLOCK-WORTHY: approval/invariant-by-design -- the file asks for
            # two versions, or for one no version can be planned from;
            # planning the name's releases the work under a version the
            # operator did not name. Nothing has been written.
            pgai_emit_error_contract \
                "requirements.target_version_mismatch" \
                "pm-agent.sh: refusing ${_pm_req_base}: ${_pm_mismatch_reason}. Nothing was written." \
                "$_pm_mismatch_remedy" \
                "${_TARGET_PROJECT}"
            # CENSUS-ANCHOR: pm-agent-target-version-mismatch-01
            exit 1
            ;;
        next-patch)
            _raw_tv_lc="$(printf '%s' "$_RAW_TARGET_VERSION" | tr '[:upper:]' '[:lower:]')"
            if [[ -z "$_pm_name_version" && -n "$_raw_tv_lc" && "$_raw_tv_lc" != "auto" && "$_raw_tv_lc" != "next-patch" ]]; then
                # A name carrying no version and a section naming none (a
                # copied template's comment): queued as before, with the
                # version read from the section by the label rule above.
                _pm_target_kind="as-read"
            fi
            ;;
    esac
    if [[ "$_pm_target_kind" != "as-read" && "$_pm_target_kind" != "explicit" && "$_pm_target_kind" != "from-name" ]]; then
        _pm_not_explicit_why=""
        [[ -z "$_pm_name_version" ]] && _pm_not_explicit_why=", and its file name carries no version to take"
        # An auto / next-patch section, a name carrying no version with no
        # dotted section, or an unreadable answer: only discovery (--auto,
        # or the cron pipeline) resolves the next patch, writing it into
        # the file under the repo lock before it runs this script. Queued
        # as-is, the ticket would carry Release Version none and the
        # materializer would refuse the plan, so refuse before writing.
        # BLOCK-WORTHY: invariant by design -- only an explicit version reaches PM
        # and the materializer; nothing has been written when this fires.
        pgai_emit_error_contract \
            "pm-agent.target-version-not-explicit" \
            "pm-agent.sh will not queue PM for ${REQUIREMENTS_FILE}: its ## Target Version is '${_RAW_TARGET_VERSION:-(absent)}', not an explicit version (expected vX.Y.Z)${_pm_not_explicit_why}. Only discovery resolves an auto version, writing it into the file before PM is queued." \
            "Let discovery resolve it and queue PM: ${_SCRIPT_DIR}/pm-agent.sh --auto --project ${_TARGET_PROJECT} -- or write an explicit version (for example v1.0.1) under ## Target Version in ${REQUIREMENTS_FILE} and re-run ${_SCRIPT_DIR}/pm-agent.sh ${REQUIREMENTS_FILE} --project ${_TARGET_PROJECT}" \
            "${_TARGET_PROJECT}"
        # CENSUS-ANCHOR: pm-agent-01
        exit 1
    fi
fi

# --- Version ceiling check (manual mode) ---
# Reuses pp_version_within_ceiling from project_paths.sh — the same helper the
# autonomous discovery pipeline uses — so both paths enforce an identical rule.
# A Target Version of "none" (a non-version value on a label project) skips
# the check. The ceilings are read once, up front, with their stderr left
# visible: an absent key is its documented default, an explicit `none` lifts
# that cap, and a malformed value (its accessor prints one line naming the
# file, key and value) fails the check like an exceeded ceiling — never
# "no ceiling".
if [[ "$TARGET_VERSION" != "none" ]]; then
    if [[ "$_pm_version_semantics" != "semver" ]]; then
        # Label or none project: versions are names, not numbers.
        # Ceiling arithmetic does not apply — skip the ceiling block entirely.
        true
    else
        _ceil_unreadable=""
        _ceil_max_major="$(pp_max_major "$_TARGET_PROJECT")" || _ceil_unreadable=1
        _ceil_max_minor="$(pp_max_minor "$_TARGET_PROJECT")" || _ceil_unreadable=1
        _ceil_max_patch="$(pp_max_patch "$_TARGET_PROJECT")" || _ceil_unreadable=1

        _ceil_detail=""
        if [[ -n "$_ceil_unreadable" ]]; then
            _ceil_detail="a version ceiling in the project config is unreadable (named above); inspect the ceiling lines with $(pp_version_ceiling_inspect_command "$_TARGET_PROJECT")"
        elif ! pp_version_within_ceiling "$_TARGET_PROJECT" "$TARGET_VERSION"; then
            # Semver project whose Target Version exceeds the ceiling in effect.
            # Determine which component was violated for a precise error message.

            # Extract and validate version components before arithmetic.
            # A malformed semver on a semver project (e.g. garbage string) must
            # produce a named parse error, never an unbound-variable crash.
            _v_clean="${TARGET_VERSION#v}"; _v_clean="${_v_clean#V}"
            _v_major="${_v_clean%%.*}"
            _v_rest="${_v_clean#*.}"; _v_minor="${_v_rest%%.*}"; _v_patch="${_v_rest#*.}"

            # Guard: only use arithmetic when each component is a non-negative integer.
            # A component that contains non-digit characters (e.g. a hyphen from a
            # label suffix) is not a valid semver field; skip the per-component detail
            # and fall through to the generic ceiling message instead of crashing.
            if [[ "$_v_major" =~ ^[0-9]+$ && "$_v_minor" =~ ^[0-9]+$ && "$_v_patch" =~ ^[0-9]+$ ]]; then
                if [[ -n "$_ceil_max_major" ]] && (( 10#$_v_major > 10#$_ceil_max_major )); then
                    _ceil_detail="major version ${_v_major} exceeds max_major=${_ceil_max_major}"
                elif [[ -n "$_ceil_max_minor" ]] && (( 10#$_v_minor > 10#$_ceil_max_minor )); then
                    _ceil_detail="minor version ${_v_minor} exceeds max_minor=${_ceil_max_minor}"
                elif [[ -n "$_ceil_max_patch" ]] && (( 10#$_v_patch > 10#$_ceil_max_patch )); then
                    _ceil_detail="patch version ${_v_patch} exceeds max_patch=${_ceil_max_patch}"
                else
                    _ceil_detail="version exceeds configured project ceiling"
                fi
            else
                _ceil_detail="version '${TARGET_VERSION}' could not be parsed as semver (expected vX.Y.Z)"
            fi
        fi

        if [[ -n "$_ceil_detail" ]]; then
            if [[ "$OVERRIDE_CEILING" == "true" ]]; then
                echo "WARNING: Target Version ${TARGET_VERSION} ceiling check failed: ${_ceil_detail}" >&2
                echo "WARNING: --override-ceiling was passed; proceeding despite ceiling violation." >&2
            else
                echo "ERROR: Target Version ${TARGET_VERSION} ceiling check failed: ${_ceil_detail}" >&2
                echo "       To override: rerun with --override-ceiling" >&2
                # BLOCK-WORTHY: approval/invariant-by-design -- an unreadable
                # or exceeded ceiling stops the manual queue the way it stops
                # discovery; reading a malformed value as "no ceiling" would
                # remove the operator's version gate without a word.
                # CENSUS-ANCHOR: pm-agent-ceiling-unreadable-01
                exit 1
            fi
        fi
    fi
fi

# --- Validate dependencies ---
command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 not found"; exit 1; }

# --- A requirement already queued for PM is not queued twice ---
# Only a file in the project's own requirements/ folder is recorded as queued
# (after the ticket is in pm_backlog, below), so only such a file is checked
# here: ## Status running with a ## PM Task whose pm_backlog line is not [x] is
# a ticket still on its way while its task folder is there, whatever its
# status.md reads; a line whose folder is gone names a task that plans nothing
# (_disc_pm_task_folder_gone). A PM task marked [x] has usually planned the
# tickets now being worked, so the next test asks about those tickets.
_PM_REQ_DIR="$(pp_requirements_dir "$_TARGET_PROJECT")"
_PM_RECORDS_STATUS=false
_pm_req_status=""
if [[ -d "$_PM_REQ_DIR" && "$(cd "$(dirname "$REQUIREMENTS_FILE")" && pwd -P)" == "$(cd "$_PM_REQ_DIR" && pwd -P)" ]]; then
    _PM_RECORDS_STATUS=true
    # shellcheck source=lib/discovery_state.sh
    declare -F _disc_update_bundle_pm_queued >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/discovery_state.sh"
    _pm_req_status="$(_disc_read_status_word "$REQUIREMENTS_FILE")"
    if [[ "$_pm_req_status" == "running" ]]; then
        _pm_queued_task="$(_disc_read_bundle_field "$REQUIREMENTS_FILE" "PM Task" 2>/dev/null)" || _pm_queued_task=""
        _pm_queued_task="${_pm_queued_task%%[[:space:]]*}"
        _pm_queued_backlog="$(pp_queue_path "$_TARGET_PROJECT" "pm")"
        if [[ -n "$_pm_queued_task" && "$_pm_queued_task" != "none" && -f "$_pm_queued_backlog" ]]; then
            _pm_queued_line="$(grep -F -- "$_pm_queued_task" "$_pm_queued_backlog" | head -n1 || true)"
            if [[ -n "$_pm_queued_line" ]] && ! grep -qE '^\s*-\s+\[x\]' <<< "$_pm_queued_line" \
                && ! _disc_pm_task_folder_gone "$_pm_queued_line" "$(pp_tasks_dir "$_TARGET_PROJECT")/${_pm_queued_task}"; then
                echo "PM ticket already queued for ${REQUIREMENTS_FILE}: ${_pm_queued_task} (its pm_backlog line is not [x]); nothing queued."
                exit 0
            fi
        fi
    fi
fi

# --- A version with tickets in work is not planned again ---
# A file that reads running, or one outside requirements/ (which records no
# status), is not queued while a task of its ## Target Version is unfinished
# and has a queue line: the PM ticket or a ticket it planned is still in work,
# and a second plan would be refused. Tickets all DONE or WONT-DO, a ticket
# folder a stopped plan left without a queue line, or a file that reads open
# (as after reset.sh) get a new ticket.
if [[ "$_PM_RECORDS_STATUS" != "true" || "$_pm_req_status" == "running" ]]; then
    declare -F get_state >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/wake_task_state.sh"
    declare -F _wd_pm_version_has_tasks >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/wake_pm_materialize.sh"
    if _wd_pm_version_has_tasks "$(pp_tasks_dir "$_TARGET_PROJECT")" "$REQUIREMENTS_FILE" "" queued; then
        echo "${TARGET_VERSION} already has tickets in work (an unfinished task of that version has a queue line); nothing queued for ${REQUIREMENTS_FILE}."
        exit 0
    fi
fi

# --- Generate ticket ID ---
# Format: PM-YYYYMMDD-NNN-decompose-<short-name>  (new format, no PARTICIPANT prefix)
# short-name is derived from the requirements filename (no extension, kebab-case).
DATE_STAMP="$(date +%Y%m%d)"
REQ_BASENAME="$(basename "$REQUIREMENTS_FILE")"
REQ_NOEXT="${REQ_BASENAME%.*}"
# Convert to lowercase kebab-case, strip non-alphanumeric except hyphens, truncate
SHORT_NAME="$(echo "$REQ_NOEXT" | tr '[:upper:]' '[:lower:]' | tr '_' '-' | tr -cs 'a-z0-9-' '-' | sed 's/--*/-/g; s/^-//; s/-$//' | cut -c1-30)"

# Find next available sequence number using the shared task-ID helper.
# The helper scans the <ROLE>-<date>-* folders (here PM-<date>-*) so that
# consecutive PM tasks on the same date receive distinct sequence numbers.
# A missing tasks/ folder numbers 001; only the real run below creates it.
TASKS_DIR="$(pp_tasks_dir "$_TARGET_PROJECT")"
TASK_ID="$(kanban_task_id "$TASKS_DIR" "PM" "$DATE_STAMP" "decompose-${SHORT_NAME}")"
TASK_DIR="${TASKS_DIR}/${TASK_ID}"
PM_BACKLOG="$(pp_queue_path "$_TARGET_PROJECT" "pm")"

# Resolve the project root path once so we can bake it into the PM task's
# README template.  Using the literal path (rather than \$PGAI_PROJECT_ROOT)
# ensures the PM subagent always runs the materializer against the correct
# project even if it is processed in a context where PGAI_PROJECT_ROOT has
# been reset (e.g. processed via another registered project's own chain
# because the PM task was found there).
_BAKED_PROJECT_ROOT="$(pp_project_root "$_TARGET_PROJECT")"

# --- Set content variables ---
TICKET_GOAL="Decompose this requirements file into kanban tickets"
TICKET_INPUTS="- ${REQUIREMENTS_FILE}"
TICKET_NOTES="Queued by pm-agent.sh on $(date -Iseconds). Requirements file: ${REQUIREMENTS_FILE}"

# The materializer command the ticket tells PM to run, runnable as printed:
# each literal path is quoted for the shell with %q, and the two variable
# references PM's shell expands ($PGAI_AGENT_KANBAN_ROOT_PATH, ${TASK_DIR})
# are double-quoted when the path they stand for needs quoting (a space in
# the kanban root). With a root that needs none the line reads exactly as
# the unquoted form always has.
_pm_materializer_script='$PGAI_AGENT_KANBAN_ROOT_PATH/pm-agent/pm_materialize.py'
_pm_plan_path='${TASK_DIR}/artifacts/plan.json'
if [[ "$(printf '%q' "$TEAM_ROOT")" != "$TEAM_ROOT" ]]; then
    _pm_materializer_script='"$PGAI_AGENT_KANBAN_ROOT_PATH"/pm-agent/pm_materialize.py'
fi
if [[ "$(printf '%q' "$TASK_DIR")" != "$TASK_DIR" ]]; then
    _pm_plan_path='"${TASK_DIR}"/artifacts/plan.json'
fi
_PM_MATERIALIZE_CMD="python3 ${_pm_materializer_script} --team-root $(printf '%q' "$_BAKED_PROJECT_ROOT") --requirements-path $(printf '%q' "$REQUIREMENTS_FILE") ${_pm_plan_path}"

# --- Preview in dry-run mode ---
if [[ "$DRY_RUN" == "true" ]]; then
  echo "=== DRY-RUN: PM Ticket Preview ==="
  echo ""
  echo "Task ID    : $TASK_ID"
  echo "Task Dir   : $TASK_DIR"
  echo "Requirements: $REQUIREMENTS_FILE"
  echo "Max Tasks  : $MAX_TASKS"
  echo "PM Backlog : $PM_BACKLOG"
  if [[ -n "$_PM_TARGET_WRITE" ]]; then
    echo "Target Version: ${_PM_TARGET_WRITE} would be written into the requirements file"
  fi
  echo ""
  echo "README.md would contain:"
  echo "---"
  cat <<EOF
# Task: Decompose requirements into kanban tickets

## Task ID
${TASK_ID}

## Owner
CLAUDE

## Role
PM

## Assigned Agent
PM

## Working Directory
none

## Git Repo
none

## Source Branch
none

## Feature Branch
none

## Goal
${TICKET_GOAL}

## Inputs
${TICKET_INPUTS}

## Context Paths

## Required Output
Produce a JSON plan file at \${TASK_DIR}/artifacts/plan.json with the structure described in team/roles/PM.md "Output Format" section. After writing the JSON, you MUST invoke the materializer directly via Bash:
  ${_PM_MATERIALIZE_CMD}
The materializer will create the task folders in \$PGAI_PROJECT_ROOT/tasks/ and append entries to the appropriate per-agent queue files (writer_backlog.md, coder_backlog.md, etc.) AND inject CM bookends (cm-open-rc, cm-release) and TESTER tasks for release workflows. PM does NOT write task folders or queue files directly. PM does NOT inject bookends — that's the materializer's job. See team/roles/PM.md for full guidance.

## Release Version
${TARGET_VERSION}

## Constraints
- Hard ceiling (safety limit, not a target): ${MAX_TASKS} tasks — design to the twelve-ticket cap in team/roles/PM.md "Decomposition standards".

## Acceptance Criteria
- [ ] Tasks have been decomposed from the requirements file
- [ ] Each task has a README.md and a status.md the materializer wrote (BACKLOG, or WAITING when it has unmet prerequisites)
- [ ] Tasks have been appended to the appropriate backlog queue

## Prerequisites
none

## Notes
${TICKET_NOTES}
EOF
  echo "---"
  echo ""
  echo "Dry run complete. No files written."
  echo "To queue the ticket: run pm-agent.sh without --dry-run"
  exit 0
fi
mkdir -p "$TASKS_DIR"

# --- Write the chosen Target Version into the requirements file ---
# Every later reader (PM, the materializer, the release close) then sees the
# version this ticket carries, exactly as after discovery's own write.
if [[ -n "$_PM_TARGET_WRITE" ]]; then
    declare -F pgai_mktemp >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/temp.sh"
    declare -F pgai_atomic_write >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/atomic_write.sh"
    if ! pgai_atomic_write "$REQUIREMENTS_FILE" pp_run_ops pgai_agent_kanban.lib.md_fields \
            render-value "$REQUIREMENTS_FILE" "Target Version" "$_PM_TARGET_WRITE"; then
        # BLOCK-WORTHY: state-corrupting -- a ticket queued while the file
        # still names no version would hand PM, and through it the
        # materializer, a version it refuses. No ticket has been written.
        pgai_emit_error_contract \
            "pm-agent.target-version-write-failed" \
            "pm-agent.sh chose Target Version ${_PM_TARGET_WRITE} for ${REQUIREMENTS_FILE} but could not write it into the file, so no PM ticket was queued; the file is unchanged." \
            "Check that the requirements directory is writable, then re-run: ls -ld $(printf '%q' "$(dirname "$REQUIREMENTS_FILE")") && $(printf '%q' "${_SCRIPT_DIR}/pm-agent.sh") $(printf '%q' "$REQUIREMENTS_FILE") --project $(printf '%q' "$_TARGET_PROJECT")" \
            "${_TARGET_PROJECT}"
        # CENSUS-ANCHOR: pm-agent-target-version-write-failed-01
        exit 1
    fi
    echo "Target Version ${_PM_TARGET_WRITE} written into ${REQUIREMENTS_FILE}" >&2
fi

# --- Create the PM ticket ---
echo "=== PM Agent: Queueing decomposition ticket ==="
echo ""
echo "Task ID     : $TASK_ID"
echo "Requirements: $REQUIREMENTS_FILE"
echo "Max Tasks   : $MAX_TASKS"
echo ""

mkdir -p "${TASK_DIR}/artifacts"
mkdir -p "${TASK_DIR}/logs"

# Write README.md
cat > "${TASK_DIR}/README.md" <<EOF
# Task: Decompose requirements into kanban tickets

## Task ID
${TASK_ID}

## Owner
CLAUDE

## Role
PM

## Assigned Agent
PM

## Working Directory
none

## Git Repo
none

## Source Branch
none

## Feature Branch
none

## Goal
${TICKET_GOAL}

## Inputs
${TICKET_INPUTS}

## Context Paths

## Required Output
Produce a JSON plan file at \${TASK_DIR}/artifacts/plan.json with the structure described in team/roles/PM.md "Output Format" section. After writing the JSON, you MUST invoke the materializer directly via Bash:
  ${_PM_MATERIALIZE_CMD}
The materializer will create the task folders in \$PGAI_PROJECT_ROOT/tasks/ and append entries to the appropriate per-agent queue files (writer_backlog.md, coder_backlog.md, etc.) AND inject CM bookends (cm-open-rc, cm-release) and TESTER tasks for release workflows. PM does NOT write task folders or queue files directly. PM does NOT inject bookends — that's the materializer's job. See team/roles/PM.md for full guidance.

## Release Version
${TARGET_VERSION}

## Constraints
- Hard ceiling (safety limit, not a target): ${MAX_TASKS} tasks — design to the twelve-ticket cap in team/roles/PM.md "Decomposition standards".

## Acceptance Criteria
- [ ] Tasks have been decomposed from the requirements file
- [ ] Each task has a README.md and a status.md the materializer wrote (BACKLOG, or WAITING when it has unmet prerequisites)
- [ ] Tasks have been appended to the appropriate backlog queue

## Prerequisites
none

## Notes
${TICKET_NOTES}
EOF

# Write initial status.md
cat > "${TASK_DIR}/status.md" <<EOF
# Status

## Task
${TASK_ID}

## Participant
CLAUDE

## Role
PM

## State
BACKLOG

## Summary
Task created by pm-agent.sh. Waiting for PM subagent to pull from backlog and begin work.

## Artifacts
none

## Blockers
none

## Blocked By Agent
none

## Blocked Reason
none

## Needs Human
no

## Next Recommended Step
Run wake-batch.sh --agent=pm to have the PM subagent process this ticket.

## Instruction Conflicts
none
EOF

# Ensure pm_backlog.md exists (it may be empty or not exist yet)
mkdir -p "$(dirname "$PM_BACKLOG")"
if [[ ! -f "$PM_BACKLOG" ]]; then
  cat > "$PM_BACKLOG" <<EOF
# PM Agent Backlog

Tasks for the pm subagent (project decomposition).
EOF
fi

# Append the task ID to the pm_backlog, holding the queue lock from the read
# to the atomic write so a marker another writer sets at the same moment is
# kept (ops append_queue_lines; a line already present is not added twice).
declare -F pp_run_ops >/dev/null 2>&1 || source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
pp_run_ops pgai_agent_kanban.ops append_queue_lines "$PM_BACKLOG" "- [ ] ${TASK_ID}"

# --- Record the requirement as queued ---
# The ticket is queued, so the file reads running with its ## PM Task, as
# after a discovery pass (discovery writes the same two values again). A done
# or wont-do file keeps its status. A failed write is a warning: the ticket is
# queued, and an error exit would have discovery queue a second one.
if [[ "$_PM_RECORDS_STATUS" == "true" ]]; then
    case "$_pm_req_status" in
        done|wont-do|duplicate|superseded) ;;
        *)
            if _disc_update_bundle_pm_queued "$REQUIREMENTS_FILE" "$TASK_ID"; then
                echo "Requirements file marked running (PM task: ${TASK_ID})" >&2
            else
                echo "WARNING: PM ticket ${TASK_ID} is queued, but ${REQUIREMENTS_FILE} could not be marked running; set its ## Status to running and its ## PM Task to ${TASK_ID} (ls -ld $(printf '%q' "$(dirname "$REQUIREMENTS_FILE")"))" >&2
            fi
            ;;
    esac
fi

echo "PM ticket created:"
echo "  Folder  : $TASK_DIR"
echo "  Backlog : $PM_BACKLOG"
echo ""
echo "To process it, run:"
echo "  wake-batch.sh --agent=pm"
echo ""
echo "=== PM Agent Complete ==="
