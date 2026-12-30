#!/usr/bin/env bash
# git-recent-tags.sh
# Prints a Recent Tags listing for all registered release/feature projects.
#
# Designed to run under `cadence-loop.sh --interval 10 -- git-recent-tags.sh` in the
# right pane of the tmux `git` window created by dashboard/create.sh.
#
# For each registered project whose workflow_type is "release" (or "feature"),
# a labeled section is rendered showing the 10 most recent semver tags
# (newest first), one per line with the tag date shown alongside each tag.
#
# Document-workflow projects (workflow_type=document) are omitted.
# A release project whose dev tree is missing, unconfigured, or not a git
# repo renders a clear-error line ("git tree not available: <path>") for
# that project's section, and one whose tags git cannot list (a damaged
# packed-refs, say) renders "git tags could not be read: <path>"; either
# way the script continues to the next project, without breaking the
# window or performing any network git operation.
#
# All tag data rendered by this script comes from local tag refs only
# (`git tag --list`, `git log -1`) — no fetch, pull, push, clone, or
# ls-remote is ever invoked here.
#
# Usage:
#   git-recent-tags.sh [--kanban-root <path>] [--project <name>]
#
# Options:
#   --kanban-root <path>  Override the kanban root (default: $PGAI_AGENT_KANBAN_ROOT_PATH)
#   --project <name>      Render only this project (omits all others). Useful for testing.
#   -h, --help            Show this help and exit
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH   Path to the kanban root
#   NO_COLOR                      Set non-empty to disable ANSI colors
#   TERM=dumb                     Also disables ANSI colors
#
# When a project's dev tree path does not exist or is not a git repository, the
# script prints a clear degraded section for that project and continues to the
# next project.  The overall exit code is always 0, even for a degraded project.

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
# Parse arguments
# ---------------------------------------------------------------------------
KANBAN_ROOT_ARG=""
PROJECT_FILTER=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --kanban-root)
      KANBAN_ROOT_ARG="${2:-}"
      shift 2
      ;;
    --project)
      PROJECT_FILTER="${2:-}"
      if [[ -z "$PROJECT_FILTER" || "$PROJECT_FILTER" == --* ]]; then
        source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/error_contract.sh"
        # BLOCK-WORTHY (docs/blocking-site-census.md): an empty --project would show every project
        PGAI_PROJECT_NAME="" pgai_emit_error_contract "dashboard_git_recent_tags.project_needs_value" \
          "git-recent-tags.sh: --project needs a value (see git-recent-tags.sh --help)" \
          "$(printf '%q' "$(readlink -f "${BASH_SOURCE[0]}")") --help"
        # CENSUS-ANCHOR: dashboard-git-recent-tags-project-needs-value-01
        exit 1
      fi
      shift 2
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      echo "Usage: $0 [--kanban-root <path>] [--project <name>]" >&2
      exit 1
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Resolve kanban root and load project_paths + projects helpers
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB_DIR="${SCRIPT_DIR}/../lib"

KANBAN_ROOT="${KANBAN_ROOT_ARG:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
export KANBAN_ROOT

# Source project_paths lib for pp_* helpers and _pp_* internals.
# shellcheck source=../lib/project_paths.sh
source "${LIB_DIR}/project_paths.sh"
# Source projects lib for projects_cfg_list.
# shellcheck source=../lib/projects.sh
source "${LIB_DIR}/projects.sh"
# Source shared ANSI color primitive (single home for the color-name ->
# escape-code table -- see team/scripts/lib/script_common.sh).
# shellcheck source=../lib/script_common.sh
source "${LIB_DIR}/script_common.sh"

# ---------------------------------------------------------------------------
# ANSI color support (honor NO_COLOR and TERM=dumb)
# ---------------------------------------------------------------------------
USE_COLOR=true
if [[ -n "${NO_COLOR:-}" ]] || [[ "${TERM:-}" == "dumb" ]]; then
  USE_COLOR=false
fi

RESET="$(ansi_code reset)"
BOLD="$(ansi_code bold)"
DIM="$(ansi_code dim)"
CYAN="$(ansi_code cyan)"
GREEN="$(ansi_code green)"
YELLOW="$(ansi_code yellow)"

# ---------------------------------------------------------------------------
# render_project_recent_tags <project_name> <dev_tree> <branch_prefix>
# Renders the recent tags block for one project. Gracefully degrades when
# the dev tree is missing or not a git repo, or when git cannot list its
# tags — prints a warning naming the tree and returns 0.
# ---------------------------------------------------------------------------
render_project_recent_tags() {
  local proj_name="$1"
  local dev_tree="$2"
  local branch_prefix="$3"

  # Project header
  printf '\n'
  printf '%s%s%s\n' "${CYAN}${BOLD}" "=== Recent Tags (newest first): ${proj_name} ===" "$RESET"
  printf '%s%s%s\n' "$DIM" "$(printf '─%.0s' {1..60})" "$RESET"
  printf '\n'

  # -------------------------------------------------------------------------
  # Validate dev tree — clear-error render, never a prompt or hang.
  # -------------------------------------------------------------------------
  if [[ -z "$dev_tree" ]]; then
    printf '%sgit tree not available: (dev tree path not configured for project %s)%s\n' "$YELLOW" "$proj_name" "$RESET"
    printf '\n'
    return 0
  fi

  if [[ ! -d "$dev_tree" ]]; then
    printf '%sgit tree not available: %s%s\n' "$YELLOW" "$dev_tree" "$RESET"
    printf '\n'
    return 0
  fi

  # Verify it is a git repository (local check only — never touches network)
  if ! git -C "$dev_tree" rev-parse --git-dir &>/dev/null; then
    printf '%sgit tree not available: %s%s\n' "$YELLOW" "$dev_tree" "$RESET"
    printf '\n'
    return 0
  fi

  # -------------------------------------------------------------------------
  # Build the git tag --list pattern:
  #   - When prefix is empty, use '*' to match all tags (passing '' matches nothing).
  #   - When prefix is set, use '${branch_prefix}*' to match only project-owned tags.
  # -------------------------------------------------------------------------
  local tag_pattern
  if [[ -z "$branch_prefix" ]]; then
    tag_pattern="*"
  else
    tag_pattern="${branch_prefix}*"
  fi

  # -------------------------------------------------------------------------
  # List the 10 most recent semver tags, newest first
  # Uses --sort=-version:refname so tags sort correctly (version sort handles
  # v0.2.0 > v0.10.0 correctly; naive string sort would not).
  # -------------------------------------------------------------------------
  # The list is cut to ten after git has exited, so a git that fails is told
  # apart from a repository with no matching tag.
  local tags_output
  local -a newest_tags=()
  if ! tags_output="$(git -C "$dev_tree" tag --list "$tag_pattern" --sort=-version:refname 2>/dev/null)"; then
    printf '%sgit tags could not be read: %s%s\n' "$YELLOW" "$dev_tree" "$RESET"
    printf '\n'
    return 0
  fi
  if [[ -n "$tags_output" ]]; then
    mapfile -t -n 10 newest_tags <<< "$tags_output"
    printf -v tags_output '%s\n' "${newest_tags[@]}"
  fi

  if [[ -z "$tags_output" ]]; then
    printf '  %s(no tags found)%s\n' "$DIM" "$RESET"
  else
    while IFS= read -r tag; do
      [[ -z "$tag" ]] && continue
      # Get the tag date — dereference annotated tags to the tag object itself.
      # %(*objectname) is empty for lightweight tags; fall back to commit date.
      local tag_date
      tag_date="$(git -C "$dev_tree" log -1 --format="%ai" "${tag}" -- 2>/dev/null \
                  | cut -c1-10 || echo "unknown")"
      printf '  %s%-30s%s  %s%s%s\n' \
        "${GREEN}${BOLD}" "$tag" "$RESET" \
        "$DIM" "${tag_date:-unknown}" "$RESET"
    done <<< "$tags_output"
  fi

  printf '\n'
}

# ---------------------------------------------------------------------------
# Main: enumerate registered projects, filter to release/feature, render each
# ---------------------------------------------------------------------------

# Build the list of projects to render.
# If --project was given, render only that project; otherwise render all.
_PROJECTS=()
if [[ -n "$PROJECT_FILTER" ]]; then
  _PROJECTS=("$PROJECT_FILTER")
else
  while IFS= read -r _p; do
    [[ -z "$_p" ]] && continue
    _PROJECTS+=("$_p")
  done < <(KANBAN_ROOT="$KANBAN_ROOT" projects_cfg_list 2>/dev/null || true)
fi

# If no projects found at all (empty registry or no projects.cfg), emit a
# single informational message and exit 0 rather than fail the render.
if [[ ${#_PROJECTS[@]} -eq 0 ]]; then
  printf '%s%s%s\n' "${YELLOW}${BOLD}" "=== Recent Tags ===" "$RESET"
  printf '\n'
  printf '%sNo projects registered in projects.cfg.%s\n' "$YELLOW" "$RESET"
  printf '%sRegister a project via scripts/create-project.sh or add-project.sh.%s\n' "$DIM" "$RESET"
  exit 0
fi

_rendered_count=0
for _proj in "${_PROJECTS[@]}"; do
  [[ -z "$_proj" ]] && continue

  # Resolve the project config file via pp layer (handles both project.cfg and PROJECT.cfg)
  _proj_root="${KANBAN_ROOT}/projects/${_proj}"
  _proj_cfg_file="$(_pp_project_cfg_file "${_proj_root}" 2>/dev/null || true)"

  # Read workflow_type from config (default: release)
  _wf_type="release"
  if [[ -n "$_proj_cfg_file" && -f "$_proj_cfg_file" ]]; then
    _wf_type="$(_pp_read_cfg_key "$_proj_cfg_file" project workflow_type "release" 2>/dev/null || echo "release")"
  fi

  # Skip document-workflow projects — they have no git lifecycle.
  if [[ "$_wf_type" == "document" ]]; then
    continue
  fi

  # The project's own repository (pp_dev_tree_path): its release tags live
  # in no other, so the global dev_tree_path fallback is not consulted.
  _dev_tree="$(pp_dev_tree_path "$_proj" 2>/dev/null)" || _dev_tree=""

  # Resolve branch_prefix for this project (pp_branch_prefix). An invalid
  # value, which pp_branch_prefix refuses, renders with no prefix -- a
  # render never refuses.
  _branch_prefix="$(pp_branch_prefix "$_proj" 2>/dev/null)" || _branch_prefix=""

  # Render the recent tags block for this project.
  render_project_recent_tags "$_proj" "$_dev_tree" "$_branch_prefix"
  _rendered_count=$(( _rendered_count + 1 ))
done

# If no release-workflow projects were found (all were document-workflow), emit a message.
if [[ "$_rendered_count" -eq 0 ]]; then
  printf '%s%s%s\n' "${YELLOW}${BOLD}" "=== Recent Tags ===" "$RESET"
  printf '\n'
  printf '%sNo release-workflow projects found in projects.cfg.%s\n' "$YELLOW" "$RESET"
  printf '%sDocument-workflow projects are excluded from the git window.%s\n' "$DIM" "$RESET"
fi

# ---------------------------------------------------------------------------
# Footer: timestamp
# ---------------------------------------------------------------------------
NOW="$(date '+%Y-%m-%d %H:%M:%S')"
printf '%supdated %s%s\n' "$DIM" "$NOW" "$RESET"
