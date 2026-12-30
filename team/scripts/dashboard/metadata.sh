#!/usr/bin/env bash
# metadata.sh
# Emits a formatted metadata overview for the pgai kanban dashboard.
#
# Designed to run under `cadence-loop.sh --interval 10 -- metadata.sh` in the
# tmux `metadata` window created by dashboard/create.sh.
#
# Output sections:
#   === Kanban Metadata ===
#     Kanban version, PM mode, HALT state: "off", or every active scope as
#     the status bar words it, comma-separated ("HALT GLOBAL",
#     "HALT-AFTER <project> until vX.Y.Z", ...), or "unknown" when the halt
#     state could not be read
#
#   === Registered projects ===
#     Per-project rows: name, workflow type (release when project.cfg sets
#     no workflow_type), active RC, last released, max minor, max major,
#     max patch, then the project's size tables (example values):
#       code     language   lines     files   in graph
#                python     512,354   1,441   100%
#                bash        68,917     421   100%
#       tests    lines     files   functions
#                460,244   1,126   14,279
#       graph    state       nodes    edges     files         refreshed
#                available   61,924   306,578   1,862/1,862   1h ago
#     code: one row per language, its code lines and files, and its graph
#     coverage ("--" for a language the graph does not cover); tests: test
#     lines, test files, test functions; graph: the state, nodes, edges,
#     files indexed over seen and the age of the last build or refresh,
#     "partial" in place of "available". Columns are aligned and the figures
#     thousands-separated. An unavailable graph prints its state alone,
#     "graph    unavailable (<reason>)".
#     A project with no code-graph cache prints "size: not built" instead.
#     An unavailable project's code and tests tables are the census its
#     last build recorded; with none recorded, only the graph row prints.
#     The figures are the size census code-graph.sh --project <name> status
#     --json reports for the project's dev-tree root, read from its cache
#     (pgai_agent_kanban.lib.metrics size_lines -- the code-graph rows
#     GET /agent-metrics returns).
#
# Usage:
#   metadata.sh [--kanban-root <path>] [--no-color]
#
# Options:
#   --kanban-root <path>   Override the kanban root directory
#   --no-color             Disable ANSI color output
#   -h, --help             Show this help and exit
#
# Environment variables:
#   PGAI_AGENT_KANBAN_ROOT_PATH  Kanban root override
#   NO_COLOR                            Set non-empty to disable colors
#   TERM=dumb                           Also disables colors
#
# Read-only: this script never modifies any kanban state, never builds or
# refreshes a code graph, and never runs a network git command.

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=../lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Resolve script directory
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
NO_COLOR_ARG=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT="${2:-$KANBAN_ROOT}"
      shift 2
      ;;
    --no-color)
      NO_COLOR_ARG=true
      shift
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      echo "Usage: $0 [--kanban-root <path>] [--no-color]" >&2
      exit 1
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Source project libraries
# ---------------------------------------------------------------------------
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/../lib/project_paths.sh"

# Local-only render guard: this is a dashboard render path, so
# pp_last_released_version below must never perform a network git fetch.
# Honored by pp_last_released_version before its `git fetch origin --tags`
# call; local tags/refs already on disk are authoritative for last-released.
export PGAI_GIT_LOCAL_ONLY=1

# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/../lib/projects.sh"

# Source dev_tree helper (resolve_global_dev_tree / require_dev_tree)
# shellcheck source=lib/dev_tree.sh
source "${SCRIPT_DIR}/../lib/dev_tree.sh"

# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=lib/script_common.sh
source "${SCRIPT_DIR}/../lib/script_common.sh"

# ---------------------------------------------------------------------------
# Source optional config files (same pattern as dashboard/status-bottom.sh)
# so PGAI_KANBAN_PM_MODE is available in subshell invocations.
# ---------------------------------------------------------------------------
[[ -f "$KANBAN_ROOT/bashrc" ]]               && source "$KANBAN_ROOT/bashrc"            2>/dev/null || true
[[ -f "$KANBAN_ROOT/env" ]]                  && source "$KANBAN_ROOT/env"               2>/dev/null || true
# Operator user config, then [chain] pm_mode (config_loader.sh).
# shellcheck source=../lib/config_loader.sh
source "${SCRIPT_DIR}/../lib/config_loader.sh"
config_startup_prelude "$KANBAN_ROOT" 2>/dev/null || true
# Source: kanban.cfg [paths/dashboard] — INI format replaces legacy config.cfg
# read_ini available via project_paths.sh (sourced above).
if [[ -f "${KANBAN_ROOT}/kanban.cfg" ]]; then
    DASHBOARD_ROWS_PER_COLUMN="$(config_dashboard_rows_per_column "${KANBAN_ROOT}/kanban.cfg")"
    export DASHBOARD_ROWS_PER_COLUMN
fi
export PGAI_DEV_TREE_PATH="${PGAI_DEV_TREE_PATH:-$(resolve_global_dev_tree)}"

# ---------------------------------------------------------------------------
# ANSI color support (honor NO_COLOR, TERM=dumb, and --no-color flag)
# ---------------------------------------------------------------------------
USE_COLOR=true
if [[ "$NO_COLOR_ARG" == "true" ]] || \
   [[ -n "${NO_COLOR:-}" ]] || \
   [[ "${TERM:-}" == "dumb" ]]; then
  USE_COLOR=false
fi

RESET="$(ansi_code reset)"
BOLD="$(ansi_code bold)"
DIM="$(ansi_code dim)"
CYAN="$(ansi_code cyan)"
GREEN="$(ansi_code green)"
YELLOW="$(ansi_code yellow)"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# _active_rc <project> none unknown -- a project's Active RC, "none", or
# "unknown" for a release-state.md that could not be read (lib/cm/common.sh).
# shellcheck source=../lib/cm/common.sh
source "${SCRIPT_DIR}/../lib/cm/common.sh"

# _ceiling_cell <accessor> <project> -- one version ceiling as the pane shows
# it: the number in effect, "none" for an explicit no-ceiling, or "invalid"
# when the accessor refuses a malformed value (its own stderr line, naming
# the file, key and value, is not discarded).
_ceiling_cell() {
  local _value
  if _value="$("$1" "$2")"; then
    printf '%s' "${_value:-none}"
  else
    printf 'invalid'
  fi
}

# ---------------------------------------------------------------------------
# Section header helper (lib/dashboard_common.sh)
# ---------------------------------------------------------------------------
# shellcheck source=../lib/dashboard_common.sh
source "${SCRIPT_DIR}/../lib/dashboard_common.sh"
# shellcheck source=../lib/pp_run_ops.sh
source "${SCRIPT_DIR}/../lib/pp_run_ops.sh"
# dashboard_halt_rows / dashboard_halt_row_text: the status bar's own halt
# reader and wording (lib/halt_scope.sh).
# shellcheck source=lib/halt_scope.sh
source "${SCRIPT_DIR}/lib/halt_scope.sh"

# ---------------------------------------------------------------------------
# Kanban-wide metadata
# ---------------------------------------------------------------------------

# Kanban version: prefer VERSION file from kanban root
KANBAN_VERSION="unknown"
VERSION_FILE="${KANBAN_ROOT}/VERSION"
if [[ -f "$VERSION_FILE" ]]; then
  KANBAN_VERSION="$(tr -d '[:space:]' < "$VERSION_FILE" 2>/dev/null)" || KANBAN_VERSION="unknown"
  [[ -z "$KANBAN_VERSION" ]] && KANBAN_VERSION="unknown"
fi

# PM mode
PM_RAW="${PGAI_KANBAN_PM_MODE:-automatic}"
if [[ "$PM_RAW" == "manual" ]]; then
  PM_DISPLAY="manual"
else
  PM_DISPLAY="automatic"
fi

# HALT state: every scope the status bar shows, from the same reader over
# the same project list -- a draining HALT-AFTER and a project's own HALT
# included -- worded as the bar words it; "off" only when that reader found
# nothing active, "unknown" when it could not read the state.
HALT_DISPLAY=""
while IFS=$'\t' read -r _halt_state _halt_scope _halt_described; do
  case "$_halt_state" in
    unknown)
      HALT_DISPLAY="unknown"
      break
      ;;
    halted|draining)
      _halt_text="$(dashboard_halt_row_text "$_halt_state" "$_halt_scope" "$_halt_described")"
      HALT_DISPLAY="${HALT_DISPLAY:+${HALT_DISPLAY}, }${_halt_text}"
      ;;
  esac
done < <(dashboard_halt_rows "$KANBAN_ROOT")
[[ -n "$HALT_DISPLAY" ]] || HALT_DISPLAY="off"
unset _halt_state _halt_scope _halt_described _halt_text

# ---------------------------------------------------------------------------
# Output — Kanban Metadata section
# ---------------------------------------------------------------------------
section_header "Kanban Metadata"
printf '%-18s %s%s%s\n' "Kanban version:" "${GREEN}${BOLD}" "$KANBAN_VERSION" "$RESET"
printf '%-18s %s\n'     "PM mode:"         "$PM_DISPLAY"
printf '%-18s %s\n'     "HALT:"            "$HALT_DISPLAY"
printf '\n'

# ---------------------------------------------------------------------------
# Output — Registered projects section
# ---------------------------------------------------------------------------
section_header "Registered projects"

# Read registered projects from projects.cfg
REGISTERED_PROJECTS=()
while IFS= read -r _p; do
  [[ -z "$_p" ]] && continue
  REGISTERED_PROJECTS+=("$_p")
done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)

# Size tables: one read of every project's code-graph row before the loop
# (one Python process per render, not one per project). Each record is
# PROJECT<TAB>LINE, one per printed line, already laid out (its spaces are
# the tables' alignment); the lines are kept per project and printed under
# the rows above. Reading never builds, refreshes or runs git.
declare -A SIZE_LINES=()
if [[ ${#REGISTERED_PROJECTS[@]} -gt 0 ]]; then
  while IFS=$'\t' read -r _size_proj _size_line; do
    [[ -z "$_size_proj" || -z "$_size_line" ]] && continue
    SIZE_LINES["$_size_proj"]+="  ${_size_line}"$'\n'
  done < <(pp_run_ops pgai_agent_kanban.lib.metrics size_lines \
             --kanban-root "$KANBAN_ROOT" "${REGISTERED_PROJECTS[@]}" || true)
fi

if [[ ${#REGISTERED_PROJECTS[@]} -eq 0 ]]; then
  printf '%s(no projects registered)%s\n' "$DIM" "$RESET"
else
  for _proj in "${REGISTERED_PROJECTS[@]}"; do
    printf '\n'
    printf '%s%s%s\n' "${BOLD}" "$_proj" "$RESET"

    # Workflow type in effect: project.cfg (or a legacy PROJECT.cfg)
    # [project] workflow_type, or "release" -- the documented default --
    # when the key, the file or the project root is absent (pp_workflow_type).
    _workflow="$(pp_workflow_type "$_proj" 2>/dev/null)" || _workflow="release"
    [[ -z "$_workflow" ]] && _workflow="release"

    # active RC
    _active_rc_val="$(_active_rc "$_proj" none unknown)"

    # last released (via pp_last_released_version — uses git tags on dev tree)
    _last_released="$(pp_last_released_version "$_proj" 2>/dev/null || echo "v0.0.0")"
    [[ -z "$_last_released" ]] && _last_released="v0.0.0"

    # Version ceilings in effect (pp_max_* apply the documented default to an
    # absent key and echo empty for an explicit `none`). A malformed value
    # shows as "invalid"; its accessor's one line naming the file, key and
    # value is left on stderr.
    _max_minor="$(_ceiling_cell pp_max_minor "$_proj")"
    _max_major="$(_ceiling_cell pp_max_major "$_proj")"
    _max_patch="$(_ceiling_cell pp_max_patch "$_proj")"

    # Print per-project row — indented 2 spaces, values aligned at col 20
    printf '  %-16s %s\n' "workflow:"      "$_workflow"
    printf '  %-16s %s\n' "active RC:"    "$_active_rc_val"
    printf '  %-16s %s\n' "last released:" "$_last_released"
    printf '  %-16s %s\n' "max minor:"    "$_max_minor"
    printf '  %-16s %s\n' "max major:"    "$_max_major"
    printf '  %-16s %s\n' "max patch:"    "$_max_patch"
    printf '%s' "${SIZE_LINES[$_proj]:-}"
  done
fi

printf '\n'

# ---------------------------------------------------------------------------
# Footer: last-updated timestamp
# ---------------------------------------------------------------------------
printf '%supdated %s%s\n' "$DIM" "$(date '+%Y-%m-%d %H:%M:%S')" "$RESET"
