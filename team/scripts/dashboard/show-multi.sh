#!/usr/bin/env bash
# show-multi.sh
# Multi-project orchestrator for the dashboard.
#
# Reads $KANBAN_ROOT/projects.cfg and composes a stacked view of each
# registered project in priority order. With two or more projects the
# values come from one shared main-window snapshot
# (pgai_agent_kanban.dashboard.main_window build; see "Shared gather"
# below); the per-project show-*.sh scripts, called with --project <name>,
# are the fallback.
#
# Architecture: stacked overview: every project visible at once in the
# main window's panes (the per-project drill windows are built separately by
# create.sh from the show-*.sh scripts).
#
# Layout (--mode header; queues and progress print one block per project
# in their own panes):
#   framework: v0.21.0    13:42:31 EDT    HALT: off
#   (HALT GLOBAL / HALT PROJECT while halted; HALT-AFTER PROJECT while a
#   project is draining and nothing is halted; HALT: unknown
#   when unreadable; followed by "STOP file: <path>" while the wake stop
#   file exists)
#
#   ═══ pgai-agent-kanban (priority 1) ═══
#     RC: v0.21.0    Last Released: v0.20.0    HALT(local): off
#   (HALT(local): YES while halted -- YES, HALT-AFTER <event> when a
#   HALT-AFTER is pending beside the HALT --, HALT-AFTER <event> while
#   draining, unknown when unreadable)
#
#   ═══ video-editor (priority 2) ═══
#     RC: none    Last Released: none    HALT(local): off
#
#   Next cron firings: pm: in 6 min   coder: in 1 min
#   (with pseudocron.cfg as the schedule and the bundled scheduler not
#   running: "Next cron firings: bundled scheduler not running; start it
#   with <the command that starts it> ...")
#
# When projects.cfg has a single entry, show-multi.sh delegates to the
# single-project show-header.sh (legacy single-project layout).
#
# When projects.cfg registers no project (or is missing) and
# PGAI_PROJECT_NAME is unset, every mode prints "(no projects registered)"
# and exits 0; the header prints its framework line first (and any stop
# file) and a "Register one:" line after. With PGAI_PROJECT_NAME set, each
# mode runs the single-project script for that project instead.
#
# Shared gather: with two or more registered projects the three modes read
# one main-window snapshot (lib/snapshot.sh, beside the other dashboard
# snapshots in the dashboard state folder). The first mode to find no
# current snapshot runs pgai_agent_kanban.dashboard.main_window build -- one
# Python start gathering every project's header, queue and progress values
# -- and writes it with the build's start and its input manifest (the
# mode's declared set, lib/pane_inputs.sh); the other modes read it while
# it is current, and each prints its own slice exactly as the per-mode
# gather does. The header still reads the clock and the crontab itself.
# A build that fails, or a snapshot that does not list the registered
# projects, falls back to the per-mode gather. So does any argument other
# than --kanban-root (it is meant for the per-project scripts), and
# redraw_on_change = false, which keeps the per-mode gather in every mode.
#
# Usage:
#   show-multi.sh [--kanban-root <path>] [--mode header|queues|progress] [-h|--help]
#
# Flags:
#   --kanban-root <path>  Kanban root to render (default: $PGAI_AGENT_KANBAN_ROOT_PATH);
#                         passed on to each per-project show-*.sh
#   --mode <mode>         What to render (see Modes; default: header)
#   -h, --help            Print this usage and exit 0
#   Any other argument is passed on to each per-project show-*.sh unchanged.
#
# Modes:
#   header    — render the stacked header (default)
#   queues    — render queues for each registered project
#   progress  — render progress for each registered project
#
# Configuration (kanban.cfg [dashboard], overridden by the environment):
#   color_header / PGAI_DASHBOARD_COLOR_HEADER   — header text color (default: cyan)
#   color_halt   / PGAI_DASHBOARD_COLOR_HALT     — halt warning color (default: red)
#   color_ok     / PGAI_DASHBOARD_COLOR_OK       — ok indicator color (default: green)
#   color_done, color_label / PGAI_DASHBOARD_COLOR_DONE, _LABEL
#                     — progress bar and label colors, as show-progress.sh reads them
#   redraw_on_change / PGAI_DASHBOARD_REDRAW_ON_CHANGE — false keeps the
#                     per-mode gather (default: true, the shared gather)
#   snapshot_ttl_seconds / PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS — how long the
#                     shared snapshot may be read (lib/snapshot.sh; default: 30)
#
# Environment:
#   TERM=dumb  — disables ANSI codes
#   NO_COLOR=1 — disables ANSI codes
#   PGAI_CRONTAB_CMD — command run as "<cmd> -l" to read the crontab;
#                      unset or empty means 'crontab'

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

# --- Resolve script dir ---
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Local-only render guard: this is a dashboard render path, so
# pp_last_released_version below (per-project last-released resolution) must
# never perform a network git fetch.
export PGAI_GIT_LOCAL_ONLY=1

# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/../lib/projects.sh"
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"
# shellcheck source=lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"
# shellcheck source=../lib/header_help.sh
source "${SCRIPT_DIR}/../lib/header_help.sh"
# release_state_active_rc reads each project's Active RC (lib/cm/common.sh).
# shellcheck source=../lib/cm/common.sh
source "${SCRIPT_DIR}/../lib/cm/common.sh"
# Source shared version helper (single tier-order decision point — same as show-header.sh).
# Note: lib/version.sh lives at dashboard/lib/version.sh (SCRIPT_DIR/lib/), not ../lib/.
# shellcheck source=lib/version.sh
source "${SCRIPT_DIR}/lib/version.sh"
# pp_run_ops: the halt state and the next-cron-firings line run from this
# tree's own pgai_agent_kanban package.
# shellcheck source=../lib/pp_run_ops.sh
source "${SCRIPT_DIR}/../lib/pp_run_ops.sh"
# dashboard_halt_rows: the status bar's own halt reader, over the one
# project list every halt reader uses (lib/halt_scope.sh).
# shellcheck source=lib/halt_scope.sh
source "${SCRIPT_DIR}/lib/halt_scope.sh"
# The schedule text every schedule reader parses: the crontab, or on a
# pseudocron host its pseudocron.cfg written as crontab lines.
# shellcheck source=lib/schedule_text.sh
source "${SCRIPT_DIR}/lib/schedule_text.sh"
# Source the stop-file probe: the same file every wake batch checks.
# shellcheck source=lib/stop_file.sh
source "${SCRIPT_DIR}/lib/stop_file.sh"
# The main window's shared snapshot (dashboard_snapshot_render) and the
# progress line show-progress.sh --compact prints (progress_compact_line).
# shellcheck source=lib/snapshot.sh
source "${SCRIPT_DIR}/lib/snapshot.sh"
# shellcheck source=../lib/dashboard_common.sh
source "${SCRIPT_DIR}/../lib/dashboard_common.sh"

# --- Parse args ---
MODE="header"
KANBAN_ROOT_ARG=""
PASSTHRU=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      MODE="${2:-header}"
      shift 2
      ;;
    --kanban-root)
      KANBAN_ROOT_ARG="${2:-}"
      PASSTHRU+=("--kanban-root" "$KANBAN_ROOT_ARG")
      shift 2
      ;;
    *)
      PASSTHRU+=("$1")
      shift
      ;;
  esac
done

KANBAN_ROOT="${KANBAN_ROOT_ARG:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
# Source config — INI format (kanban.cfg) replaces legacy config.cfg
# read_ini_into and the load scope are ini_parser.sh's, which config_loader.sh
# (sourced above) makes sure of. The environment wins: a colour set
# non-empty there is kept and that key is not read. Every read below answers
# from one load scope on kanban.cfg: one awk for the file.
_PROGRESS_COLOR_DONE="${PGAI_DASHBOARD_COLOR_DONE:-}"
_PROGRESS_COLOR_LABEL="${PGAI_DASHBOARD_COLOR_LABEL:-}"
# The off-switch, as the refresh loops read it: false keeps the per-mode
# gather; any other value reads as true.
_REDRAW_ON_CHANGE="${PGAI_DASHBOARD_REDRAW_ON_CHANGE:-}"
if [[ -f "$KANBAN_ROOT/kanban.cfg" ]]; then
    _kanban_cfg="$KANBAN_ROOT/kanban.cfg"
    ini_scope_open "$_kanban_cfg"
    [[ -n "${PGAI_DASHBOARD_COLOR_HEADER:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_HEADER "$_kanban_cfg" dashboard color_header cyan
    [[ -n "${PGAI_DASHBOARD_COLOR_HALT:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_HALT "$_kanban_cfg" dashboard color_halt red
    [[ -n "${PGAI_DASHBOARD_COLOR_OK:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_OK "$_kanban_cfg" dashboard color_ok green
    [[ -n "${PGAI_DASHBOARD_COLOR_DIM:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_DIM "$_kanban_cfg" dashboard color_dim white
    export PGAI_DASHBOARD_COLOR_HEADER PGAI_DASHBOARD_COLOR_HALT PGAI_DASHBOARD_COLOR_OK PGAI_DASHBOARD_COLOR_DIM
    # The progress slice's colours, read as show-progress.sh reads them but
    # not exported: the per-project scripts resolve their own.
    [[ -n "$_PROGRESS_COLOR_DONE" ]] || read_ini_into _PROGRESS_COLOR_DONE "$_kanban_cfg" dashboard color_done green
    [[ -n "$_PROGRESS_COLOR_LABEL" ]] || read_ini_into _PROGRESS_COLOR_LABEL "$_kanban_cfg" dashboard color_label cyan
    [[ -n "$_REDRAW_ON_CHANGE" ]] || read_ini_into _REDRAW_ON_CHANGE "$_kanban_cfg" dashboard redraw_on_change true
    ini_scope_close "$_kanban_cfg"
    unset _kanban_cfg
fi
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

set -euo pipefail

# --- ANSI color support ---
USE_COLOR=true
if [[ "${TERM:-}" == "dumb" ]] || [[ "${NO_COLOR:-}" == "1" ]]; then
  USE_COLOR=false
fi

COLOR_HEADER="${PGAI_DASHBOARD_COLOR_HEADER:-cyan}"
COLOR_HALT="${PGAI_DASHBOARD_COLOR_HALT:-red}"
COLOR_OK="${PGAI_DASHBOARD_COLOR_OK:-green}"
COLOR_DIM="${PGAI_DASHBOARD_COLOR_DIM:-white}"

# ansi_code() is defined in lib/script_common.sh (sourced above). The
# per-file version this replaced used printf for matched colors and echo
# for the unmatched/disabled case; every call site captures the result via
# command substitution, which strips the trailing newline either form
# leaves behind, so the shared echo-only implementation renders identically.

C_HEADER="$(ansi_code "$COLOR_HEADER")"
C_HALT="$(ansi_code "$COLOR_HALT")"
C_OK="$(ansi_code "$COLOR_OK")"
C_DIM="$(ansi_code "$COLOR_DIM")"
C_DRAIN="$(ansi_code yellow)"
C_BOLD="$(ansi_code bold)"
RESET="$(ansi_code reset)"

# --- Get list of registered projects ---
PROJECTS=()
while IFS= read -r line; do
  [[ -z "$line" ]] && continue
  PROJECTS+=("$line")
done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)

# --- Fallback: if projects.cfg is empty or missing ---
# With PGAI_PROJECT_NAME set: single-project legacy mode -- call the
# per-project script with no --project flag (it reads PGAI_PROJECT_NAME),
# preserving the single-project layout. With it unset there is no project
# to render yet (a fresh install before its first create-project.sh): every
# mode prints the no-projects state and exits 0 -- it shows no counts, so
# nothing that was not read. The header still prints the framework line
# (version, time, fleet HALT state, any stop file) below.
NO_PROJECTS=false
if [[ ${#PROJECTS[@]} -eq 0 ]]; then
  if [[ -n "${PGAI_PROJECT_NAME:-}" ]]; then
    case "$MODE" in
      header)   exec "${SCRIPT_DIR}/show-header.sh" "${PASSTHRU[@]}" ;;
      queues)   exec "${SCRIPT_DIR}/show-queues.sh" "${PASSTHRU[@]}" ;;
      progress) exec "${SCRIPT_DIR}/show-progress.sh" "${PASSTHRU[@]}" ;;
      *) echo "show-multi.sh: unknown mode '$MODE'" >&2; exit 1 ;;
    esac
  fi
  NO_PROJECTS=true
  case "$MODE" in
    header) ;;
    queues|progress) echo "(no projects registered)"; exit 0 ;;
    *) echo "show-multi.sh: unknown mode '$MODE'" >&2; exit 1 ;;
  esac
fi

# --- Single-project shortcut: if exactly one project, delegate to legacy script ---
# This keeps the single-project UX identical (richer top-line layout with
# cron firings sidebar) when only one project is registered.
if [[ ${#PROJECTS[@]} -eq 1 ]]; then
  proj="${PROJECTS[0]}"
  case "$MODE" in
    header)   exec "${SCRIPT_DIR}/show-header.sh" "${PASSTHRU[@]}" --project "$proj" ;;
    queues)   exec "${SCRIPT_DIR}/show-queues.sh" "${PASSTHRU[@]}" --project "$proj" ;;
    progress) exec "${SCRIPT_DIR}/show-progress.sh" "${PASSTHRU[@]}" --project "$proj" ;;
    *) echo "show-multi.sh: unknown mode '$MODE'" >&2; exit 1 ;;
  esac
fi

# --- The main window's shared snapshot ---
# MW_WINDOW holds the snapshot's window keys, MW_PROJECT "<project>|<KEY>"
# for each project's keys (QUEUES_LINE and QUEUES_STDERR_LINE as text, one
# newline-ended line per document line), MW_HALT_ROWS the HALT_ROW lines.
MAIN_WINDOW_SHARED=false
declare -A MW_WINDOW=() MW_PROJECT=()
MW_HALT_ROWS=""

# main_window_shared_wanted: 0 when this run may read the shared snapshot --
# the off-switch is not set and no argument other than --kanban-root is
# passed on (any other is meant for the per-project scripts, which the
# build does not run).
main_window_shared_wanted() {
  local i
  [[ "${_REDRAW_ON_CHANGE:-true}" != "false" ]] || return 1
  for (( i = 0; i < ${#PASSTHRU[@]}; i += 2 )); do
    [[ "${PASSTHRU[i]}" == "--kanban-root" ]] || return 1
  done
  return 0
}

# main_window_snapshot_load: read the current main-window snapshot, or build
# and write it (dashboard_snapshot_render), into MW_WINDOW, MW_PROJECT and
# MW_HALT_ROWS. Its key names the kanban root and everything the queue
# slices' text depends on (colour, palette and pane width). Returns 1 --
# the caller gathers per mode -- when the build fails, or the snapshot is of
# another format or does not list exactly the projects registered now. The
# input set recorded is this mode's declaration, which the three modes
# share (lib/pane_inputs.sh).
main_window_snapshot_load() {
  local key ttl document line field value section=""
  key="main_window build ${KANBAN_ROOT} color=${USE_COLOR}"
  key+=" done=${PGAI_DASHBOARD_COLOR_DONE:-} working=${PGAI_DASHBOARD_COLOR_WORKING:-}"
  key+=" blocked=${PGAI_DASHBOARD_COLOR_BLOCKED:-} waiting=${PGAI_DASHBOARD_COLOR_WAITING:-}"
  key+=" label=${PGAI_DASHBOARD_COLOR_LABEL:-} halt=${PGAI_DASHBOARD_COLOR_HALT:-}"
  key+=" width=${PGAI_AGENT_PANE_WIDTH:-}"
  ttl="$(dashboard_snapshot_ttl_seconds)"
  document="$(dashboard_snapshot_render "$key" "$ttl" "main_window build" \
    --inputs "show-multi.sh --mode ${MODE}" -- \
    pp_run_ops pgai_agent_kanban.dashboard.main_window build --kanban-root "$KANBAN_ROOT")" || {
    echo "[dashboard-snapshot] main_window build: the build failed -- gathering per mode" >&2
    return 1
  }
  while IFS= read -r line; do
    if [[ "$line" == "[project "*"]" ]]; then
      section="${line#\[project }"
      section="${section%\]}"
      continue
    fi
    [[ "$line" == *=* ]] || continue
    field="${line%%=*}"
    value="${line#*=}"
    if [[ -z "$section" ]]; then
      if [[ "$field" == "HALT_ROW" ]]; then
        MW_HALT_ROWS+="${value}"$'\n'
      else
        MW_WINDOW["$field"]="$value"
      fi
    elif [[ "$field" == "QUEUES_LINE" || "$field" == "QUEUES_STDERR_LINE" ]]; then
      MW_PROJECT["${section}|${field}"]+="${value}"$'\n'
    else
      MW_PROJECT["${section}|${field}"]="$value"
    fi
  done <<< "$document"
  if [[ "${MW_WINDOW[SNAPSHOT_FORMAT]:-}" != "1" || "${MW_WINDOW[PROJECTS]-}" != "${PROJECTS[*]}" ]]; then
    echo "[dashboard-snapshot] main_window build: the snapshot is not format 1 or does not list the registered projects (${PROJECTS[*]}) -- gathering per mode" >&2
    return 1
  fi
  return 0
}

if [[ "$NO_PROJECTS" != "true" ]] \
  && [[ "$MODE" == "header" || "$MODE" == "queues" || "$MODE" == "progress" ]] \
  && main_window_shared_wanted && main_window_snapshot_load; then
  MAIN_WINDOW_SHARED=true
fi

# --- Multi-project rendering ---
case "$MODE" in
  header)
    # Top line: kanban version + time + global HALT
    # Use the shared resolver (Tier 1 = $KANBAN_ROOT/VERSION) — same decision
    # point as show-header.sh. Do not re-derive version here.
    if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
      KANBAN_VERSION="${MW_WINDOW[KANBAN_VERSION]:-unknown}"
    else
      KANBAN_VERSION="$(get_kanban_version "$KANBAN_ROOT" "" "")"
    fi
    TIMESTAMP="$(date '+%H:%M:%S %Z')"

    # Fleet halt state from the status bar's own reader (dashboard_halt_rows,
    # the same status_line facts call over the same project list). A halt
    # wins over a drain: GLOBAL when the kanban-root HALT exists, PROJECT
    # when only projects' HALT files do; then HALT-AFTER PROJECT for a
    # draining project; none otherwise. A project's halted row comes before
    # its draining one and keeps it halted; the drain beside it is kept to
    # name too. A facts call that failed reads "unknown" and the header says
    # "HALT: unknown", never "HALT: off". The shared snapshot carries the
    # same rows.
    HALT_SUMMARY="none"
    _halt_global_drain=""
    declare -A _HALT_LOCAL_STATE=() _HALT_LOCAL_EVENT=() _HALT_LOCAL_DRAIN=()
    while IFS=$'\t' read -r _halt_state _halt_scope _halt_described; do
      case "$_halt_state" in
        unknown)
          HALT_SUMMARY="unknown"
          ;;
        halted)
          [[ "$HALT_SUMMARY" == "unknown" ]] && continue
          if [[ "$_halt_scope" == "GLOBAL" ]]; then
            HALT_SUMMARY="GLOBAL"
          elif [[ "$HALT_SUMMARY" != "GLOBAL" ]]; then
            HALT_SUMMARY="PROJECT"
          fi
          ;;
        draining)
          _halt_global_drain="HALT-AFTER PROJECT"
          ;;
      esac
      if [[ -n "$_halt_scope" && "$_halt_scope" != "GLOBAL" ]]; then
        [[ "$_halt_state" == "draining" ]] && _HALT_LOCAL_DRAIN["$_halt_scope"]=1
        if [[ "${_HALT_LOCAL_STATE[$_halt_scope]:-}" != "halted" ]]; then
          _HALT_LOCAL_STATE["$_halt_scope"]="$_halt_state"
        fi
        _HALT_LOCAL_EVENT["$_halt_scope"]="$_halt_described"
      fi
    done < <(
      if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
        printf '%s' "$MW_HALT_ROWS"
      else
        dashboard_halt_rows "$KANBAN_ROOT"
      fi
    )
    if [[ "$HALT_SUMMARY" == "none" && -n "$_halt_global_drain" ]]; then
      HALT_SUMMARY="draining"
    fi

    if [[ "$HALT_SUMMARY" == "GLOBAL" ]]; then
      HALT_GLOBAL_STR="${C_HALT}HALT GLOBAL${RESET}"
    elif [[ "$HALT_SUMMARY" == "PROJECT" ]]; then
      HALT_GLOBAL_STR="${C_HALT}HALT PROJECT${RESET}"
    elif [[ "$HALT_SUMMARY" == "draining" ]]; then
      HALT_GLOBAL_STR="${C_DRAIN}${_halt_global_drain}${RESET}"
    elif [[ "$HALT_SUMMARY" == "none" ]]; then
      HALT_GLOBAL_STR="${C_OK}HALT: off${RESET}"
    else
      HALT_GLOBAL_STR="${C_HALT}HALT: unknown${RESET}"
    fi

    # The operator's wake stop file, named after the halt state while it
    # exists: every wake batch stops at its next task boundary until it goes.
    STOP_FILE_STR=""
    if _stop_file_seen="$(dashboard_stop_file_seen "$KANBAN_ROOT")"; then
      STOP_FILE_STR="    ${C_HALT}STOP file: ${_stop_file_seen}${RESET}"
    fi
    unset _stop_file_seen

    printf '%sframework: %s%s    %s    %s%s\n' \
      "$C_BOLD" "$KANBAN_VERSION" "$RESET" \
      "$TIMESTAMP" \
      "$HALT_GLOBAL_STR" "$STOP_FILE_STR"
    echo ""

    # No project registered yet: the framework line above, then how to
    # register the first one.
    if [[ "$NO_PROJECTS" == "true" ]]; then
      echo "(no projects registered)"
      echo "Register one: scripts/create-project.sh --project <name>"
      exit 0
    fi

    # Per-project section
    for proj in "${PROJECTS[@]}"; do
      if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
        prio="${MW_PROJECT[$proj|PRIORITY]:-?}"
      else
        prio="$(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_priority "$proj" 2>/dev/null || echo "?")"
      fi
      printf '%s═══ %s (priority %s) ═══%s\n' \
        "$C_HEADER" "$proj" "$prio" "$RESET"

      # Get project-scoped data
      if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
        ACTIVE_RC="${MW_PROJECT[$proj|ACTIVE_RC]:-none}"
        LAST_RELEASED="${MW_PROJECT[$proj|LAST_RELEASED]:-none}"
      else
        RELEASE_STATE="${KANBAN_ROOT}/projects/${proj}/release-state.md"
        # A vX.Y.Z version; a missing file, an empty value or "none" reads
        # "none", and a file that could not be read or a value that is not a
        # version reads "unknown".
        ACTIVE_RC="$(release_state_active_rc "$RELEASE_STATE" none unknown)"

        # Resolve last-released via the canonical helper (pp_last_released_version).
        # Map the v0.0.0 sentinel to "none" to preserve the "no releases yet" UX.
        _raw_last="$(KANBAN_ROOT="$KANBAN_ROOT" pp_last_released_version "$proj" 2>/dev/null || echo "v0.0.0")"
        if [[ "$_raw_last" == "v0.0.0" ]]; then
          LAST_RELEASED="none"
        else
          LAST_RELEASED="$_raw_last"
        fi
      fi

      # Per-project HALT (separate from global), from the same rows.
      if [[ "$HALT_SUMMARY" == "unknown" ]]; then
        HALT_LOCAL_STR="${C_HALT}HALT(local): unknown${RESET}"
      elif [[ "${_HALT_LOCAL_STATE[$proj]:-}" == "halted" && -n "${_HALT_LOCAL_DRAIN[$proj]:-}" ]]; then
        _halt_local_event="${_HALT_LOCAL_EVENT[$proj]:-}"
        HALT_LOCAL_STR="${C_HALT}HALT(local): YES, HALT-AFTER${_halt_local_event:+ ${_halt_local_event}}${RESET}"
      elif [[ "${_HALT_LOCAL_STATE[$proj]:-}" == "halted" ]]; then
        HALT_LOCAL_STR="${C_HALT}HALT(local): YES${RESET}"
      elif [[ "${_HALT_LOCAL_STATE[$proj]:-}" == "draining" ]]; then
        _halt_local_event="${_HALT_LOCAL_EVENT[$proj]:-}"
        HALT_LOCAL_STR="${C_DRAIN}HALT(local): HALT-AFTER${_halt_local_event:+ ${_halt_local_event}}${RESET}"
      else
        HALT_LOCAL_STR="${C_DIM}HALT(local): off${RESET}"
      fi

      printf '  RC: %s    Last Released: %s    %s\n' \
        "$ACTIVE_RC" "$LAST_RELEASED" "$HALT_LOCAL_STR"
      echo ""
    done

    # Cron firings (global, rendered once at the bottom)
    CRONTAB_TEXT="$(dashboard_schedule_text "$KANBAN_ROOT" "${KANBAN_ROOT}/pm-agent/lib/cron_parser.py")"
    if dashboard_schedule_stopped_notice "$CRONTAB_TEXT"; then
      # A pseudocron schedule the bundled scheduler is not running: no firing to show.
      printf '%sNext cron firings:%s %s%s%s\n' "$C_HEADER" "$RESET" "$C_DRAIN" "$DASHBOARD_SCHEDULE_STOPPED_NOTICE" "$RESET"
    elif [[ -n "$CRONTAB_TEXT" ]]; then
      # cron_parser.py is resolved from the live-install anchor only.
      # The dev tree is DATA to the live runtime; executing python code under
      # PGAI_DEV_TREE_PATH is prohibited for live-runtime scripts.
      CRON_PARSER="${KANBAN_ROOT}/pm-agent/lib/cron_parser.py"
      if [[ -f "$CRON_PARSER" ]]; then
        printf '%sNext cron firings:%s ' "$C_HEADER" "$RESET"
        # The entries in crontab line order; on any failure the label is
        # followed by an empty line.
        pp_run_ops pgai_agent_kanban.dashboard.cron_firings --line \
          "$CRONTAB_TEXT" "$CRON_PARSER" 2>/dev/null || echo ""
      fi
    fi
    ;;

  queues)
    for proj in "${PROJECTS[@]}"; do
      printf '%s═══ %s ═══%s\n' "$C_HEADER" "$proj" "$RESET"
      if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
        # What show-queues.sh --project <proj> printed, on each stream.
        printf '%s' "${MW_PROJECT[$proj|QUEUES_LINE]:-}"
        printf '%s' "${MW_PROJECT[$proj|QUEUES_STDERR_LINE]:-}" >&2
      else
        "${SCRIPT_DIR}/show-queues.sh" "${PASSTHRU[@]}" --project "$proj" || true
      fi
      echo ""
    done
    ;;

  progress)
    if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
      # show-progress.sh --compact's colours (progress_compact_line).
      C_LABL="$(ansi_code "${_PROGRESS_COLOR_LABEL:-cyan}")"
      C_DONE="$(ansi_code "${_PROGRESS_COLOR_DONE:-green}")"
    fi
    for proj in "${PROJECTS[@]}"; do
      printf '%s═══ %s ═══%s\n' "$C_HEADER" "$proj" "$RESET"
      if [[ "$MAIN_WINDOW_SHARED" == "true" ]]; then
        progress_compact_line "${MW_PROJECT[$proj|TOTAL_TICKETS]:-0}" "${MW_PROJECT[$proj|DONE_COUNT]:-0}" \
          "${MW_PROJECT[$proj|WORKING_COUNT]:-0}" "${MW_PROJECT[$proj|BLOCKED_COUNT]:-0}"
      else
        "${SCRIPT_DIR}/show-progress.sh" "${PASSTHRU[@]}" --project "$proj" --compact || true
      fi
      echo ""
    done
    ;;

  *)
    echo "show-multi.sh: unknown mode '$MODE'" >&2
    exit 1
    ;;
esac
