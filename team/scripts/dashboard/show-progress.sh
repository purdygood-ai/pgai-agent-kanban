#!/usr/bin/env bash
# show-progress.sh
# Renders the overall progress pane (right ~50%).
#
# Example output (default):
#   Total: 11 tickets
#   Done:    5  ████████░░░░░░░░░░  45%
#   Working: 1
#   Blocked: 0
#   Waiting: 5
#
#   Last 5 done:
#   ✓ open-rc-v0-14-0       (CM)
#   ✓ bug3-example-config   (CODER)
#   ...
#
# Example output (--compact):
#   Progress: ▓▓▓▓▓▓▓░░░░░░░░ 45%  (5/11 done, 1 working)
#
# Usage:
#   show-progress.sh [--project <name>] [--kanban-root <path>] [--compact] [-h|--help]
#
# Flags:
#   --project <name>  The project whose progress is shown; --project=<name>
#                     is the same flag as one word. Without it the project
#                     is PGAI_PROJECT_NAME. A --project with no value or an
#                     empty one, --project= included, exits 1 with
#                     dashboard_show_progress.project_needs_value on stderr
#                     and nothing on stdout.
#   --compact         One-line summary format (used by show-status-window.sh)
#   -h, --help        Print this usage and exit 0
#
# Configuration (kanban.cfg [dashboard], overridden by the environment):
#   color_done    / PGAI_DASHBOARD_COLOR_DONE     — done bar color (default: green)
#   color_working / PGAI_DASHBOARD_COLOR_WORKING  — working count color (default: yellow)
#   color_blocked / PGAI_DASHBOARD_COLOR_BLOCKED  — blocked count color (default: red)
#
# Environment:
#   TERM=dumb  — disables ANSI codes and uses ASCII progress bar (# and .)
#   NO_COLOR=1 — disables ANSI codes

# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"

# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh" || exit 1

# --- Resolve script dir ---
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source project_paths lib for pp_* helpers
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"
# shellcheck source=lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"
# Source the per-tick snapshot cache: show-progress.sh's data.sh scan is a
# twin of the same --project scan run by an overview pane (show-multi.sh
# --mode progress) and/or a drill-N pane for the same project -- see
# snapshot.sh's dashboard_data_snapshot_get for the sharing contract.
# shellcheck source=lib/snapshot.sh
source "${SCRIPT_DIR}/lib/snapshot.sh"

# --- Parse args ---
COMPACT_MODE=false
PROJECT_NAME=""
_args=("$@")
_i=0
while [[ $_i -lt ${#_args[@]} ]]; do
  arg="${_args[$_i]}"
  if [[ "$arg" == "--compact" ]]; then
    COMPACT_MODE=true
  elif [[ "$arg" == "--project" || "$arg" == --project=* ]]; then
    # --project=NAME is one word; --project NAME is two.
    if [[ "$arg" == --project=* ]]; then
      _next=$_i
      PROJECT_NAME="${arg#--project=}"
    else
      _next=$(( _i + 1 ))
      PROJECT_NAME="${_args[$_next]:-}"
    fi
    if [[ -z "$PROJECT_NAME" || "$PROJECT_NAME" == --* ]]; then
      source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
      # BLOCK-WORTHY (docs/blocking-site-census.md): an empty --project would show another project
      PGAI_PROJECT_NAME="" pgai_emit_error_contract "dashboard_show_progress.project_needs_value" \
        "show-progress.sh: --project needs a value (see show-progress.sh --help)" \
        "$(printf '%q' "$(readlink -f "${BASH_SOURCE[0]}")") --help"
      # CENSUS-ANCHOR: dashboard-show-progress-project-needs-value-01
      exit 1
    fi
    _i=$_next
  fi
  _i=$(( _i + 1 ))
done

# --- Source config (non-strict) ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
_i=0
while [[ $_i -lt ${#_args[@]} ]]; do
  if [[ "${_args[$_i]}" == "--kanban-root" ]]; then
    _next=$(( _i + 1 ))
    KANBAN_ROOT="${_args[$_next]:-$KANBAN_ROOT}"
    break
  fi
  _i=$(( _i + 1 ))
done
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT"
# Source config — INI format (kanban.cfg) replaces legacy config.cfg
# read_ini_into and the load scope are ini_parser.sh's, which config_loader.sh
# (sourced above) makes sure of. The environment wins: a colour set
# non-empty there is kept and that key is not read. Every read below answers
# from one load scope on kanban.cfg: one awk for the file.
if [[ -f "$KANBAN_ROOT/kanban.cfg" ]]; then
    _kanban_cfg="$KANBAN_ROOT/kanban.cfg"
    ini_scope_open "$_kanban_cfg"
    [[ -n "${PGAI_DASHBOARD_COLOR_DONE:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_DONE "$_kanban_cfg" dashboard color_done green
    [[ -n "${PGAI_DASHBOARD_COLOR_WORKING:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_WORKING "$_kanban_cfg" dashboard color_working yellow
    [[ -n "${PGAI_DASHBOARD_COLOR_BLOCKED:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_BLOCKED "$_kanban_cfg" dashboard color_blocked red
    [[ -n "${PGAI_DASHBOARD_COLOR_LABEL:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_LABEL "$_kanban_cfg" dashboard color_label cyan
    export PGAI_DASHBOARD_COLOR_DONE PGAI_DASHBOARD_COLOR_WORKING PGAI_DASHBOARD_COLOR_BLOCKED PGAI_DASHBOARD_COLOR_LABEL
    DASHBOARD_ROWS_PER_COLUMN="$(config_dashboard_rows_per_column "$KANBAN_ROOT/kanban.cfg")"
    export DASHBOARD_ROWS_PER_COLUMN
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

COLOR_DONE="${PGAI_DASHBOARD_COLOR_DONE:-green}"
COLOR_WORKING="${PGAI_DASHBOARD_COLOR_WORKING:-yellow}"
COLOR_BLOCKED="${PGAI_DASHBOARD_COLOR_BLOCKED:-red}"
COLOR_LABEL="${PGAI_DASHBOARD_COLOR_LABEL:-cyan}"

# ansi_code() is defined in lib/script_common.sh (sourced above).
RESET="$(ansi_code reset)"
C_DONE="$(ansi_code "$COLOR_DONE")"
C_WORK="$(ansi_code "$COLOR_WORKING")"
C_BLCK="$(ansi_code "$COLOR_BLOCKED")"
C_LABL="$(ansi_code "$COLOR_LABEL")"
C_DIM="$(ansi_code dim)"

# --- Collect data ---
# Snapshot-cached: shares one per-tick data.sh scan with any twin pane
# invoking data.sh for the same project (see lib/snapshot.sh). Built from
# the already-resolved KANBAN_ROOT/PROJECT_NAME in a FIXED flag order
# (--kanban-root then --project) rather than the caller's own raw CLI argv
# order -- two callers that agree on kanban root and project must resolve to
# the identical cache key regardless of what order their own flags arrived
# in (an overview pane's show-multi.sh-constructed argv orders these flags
# differently than a drill-N pane's own argv). Falls back to a direct
# data.sh call (with a stderr-only narration) when no fresh snapshot exists
# -- never blanks this pane.
_CANON_DATA_ARGS=(--kanban-root "$KANBAN_ROOT")
[[ -n "$PROJECT_NAME" ]] && _CANON_DATA_ARGS+=(--project "$PROJECT_NAME")
DATA="$(dashboard_data_snapshot_get "$SCRIPT_DIR/data.sh" "${_CANON_DATA_ARGS[@]}")"

# get_val reads one KEY=VALUE pair from DATA (lib/dashboard_common.sh).
# shellcheck source=../lib/dashboard_common.sh
source "${SCRIPT_DIR}/../lib/dashboard_common.sh"

TOTAL="$(get_val TOTAL_TICKETS 0)"
DONE="$(get_val DONE_COUNT 0)"
WORKING="$(get_val WORKING_COUNT 0)"
BLOCKED="$(get_val BLOCKED_COUNT 0)"
WAITING="$(get_val WAITING_COUNT 0)"
BACKLOG="$(get_val BACKLOG_COUNT 0)"

# --- Progress bar ---
# 20 chars wide; block/empty chars, or #/. for dumb terminals
# (progress_bar_into, lib/dashboard_common.sh).
progress_bar_into BAR PCT "$DONE" "$TOTAL"

# --- Compact mode: single-line format (lib/dashboard_common.sh) ---
if [[ "$COMPACT_MODE" == "true" ]]; then
  progress_compact_line "$TOTAL" "$DONE" "$WORKING" "$BLOCKED"
  exit 0
fi

# --- Render summary ---
printf '%sTotal:%s %d tickets\n' "$C_LABL" "$RESET" "$TOTAL"
printf '%sDone:%s    %-4d  %s%s%s  %d%%\n' \
  "$C_LABL" "$RESET" \
  "$DONE" \
  "$C_DONE" "$BAR" "$RESET" \
  "$PCT"
# Pair Working/Blocked on one line, Waiting/Backlog on one line
printf '%sWorking:%s %-4d  %sBlocked:%s %d\n' \
  "$C_WORK" "$RESET" "$WORKING" \
  "$C_BLCK" "$RESET" "$BLOCKED"
printf 'Waiting: %-4d  Backlog: %d\n' "$WAITING" "$BACKLOG"

# --- Last 5 done ---
echo ""
printf '%sLast 5 done:%s\n' "$C_LABL" "$RESET"

HAS_DONE=false
for i in 1 2 3 4 5; do
  task_id="$(get_val "LAST_DONE_${i}" "")"
  task_role="$(get_val "LAST_DONE_ROLE_${i}" "")"
  if [[ -z "$task_id" ]]; then
    break
  fi
  HAS_DONE=true

  # Abbreviate task ID to its whole slug: strip the role, date and
  # sequence fields (ROLE-YYYYMMDD-NNN-) and keep everything after them,
  # so a slug of several words, order-endpoint, keeps every word. An id
  # with no slug after those three fields is shown whole.
  short_id="$task_id"
  slug="$(echo "$task_id" | sed 's/^[^-]*-[^-]*-[^-]*-//')"
  [[ -n "$slug" ]] && short_id="$slug"

  if [[ "$USE_COLOR" == "true" ]]; then
    CHECKMARK=$'\xe2\x9c\x93'   # UTF-8: U+2713 CHECK MARK
  else
    CHECKMARK="+"
  fi

  printf '%s%s%s %-25s %s(%s)%s\n' \
    "$C_DONE" "$CHECKMARK" "$RESET" \
    "$short_id" \
    "$C_DIM" "$task_role" "$RESET"
done

if [[ "$HAS_DONE" == "false" ]]; then
  printf '%s(none yet)%s\n' "$C_DIM" "$RESET"
fi

# --- Last 5 shipped (tagged releases) ---
echo ""
printf '%sLast 5 shipped:%s\n' "$C_LABL" "$RESET"

HAS_SHIPPED=false
for i in 1 2 3 4 5; do
  shipped_tag="$(get_val "LAST_SHIPPED_${i}" "")"
  shipped_ago="$(get_val "LAST_SHIPPED_AGO_${i}" "")"
  if [[ -z "$shipped_tag" ]]; then
    break
  fi
  HAS_SHIPPED=true

  if [[ -n "$shipped_ago" ]]; then
    printf '  %s%-14s%s %s%s%s\n' \
      "$C_DONE" "$shipped_tag" "$RESET" \
      "$C_DIM" "$shipped_ago" "$RESET"
  else
    printf '  %s%s%s\n' "$C_DONE" "$shipped_tag" "$RESET"
  fi
done

if [[ "$HAS_SHIPPED" == "false" ]]; then
  # LAST_SHIPPED_NOTE (data.sh) says why the project's dev tree was not read.
  shipped_note="$(get_val "LAST_SHIPPED_NOTE" "")"
  printf '%s(%s)%s\n' "$C_DIM" "${shipped_note:-no tags yet}" "$RESET"
fi
