#!/usr/bin/env bash
# team/scripts/lib/cm/codegraph_prebuild.sh
#
# CM open-rc stage: build or refresh the code graph of a project's dev tree
# root at the RC base commit, within the dispatch build time box, so the first
# dispatch that reads that root (a PM dispatch, the dashboard's code-graph
# rows) pays a refresh rather than a cold build. Sourced by
# team/scripts/cm/open-rc.sh, which calls it once the RC is opened and the dev
# tree is back on the main branch, whose HEAD is the commit the RC branch was
# cut from.
#
# Public entry point
# -------------------
#   cm_prebuild_codegraph <repo_root> <project_name> <kanban_root>
#       Runs the build of the module pgai_agent_kanban.codegraph.dispatch
#       (through pp_run_ops) for checkout root <repo_root> of <project_name>,
#       with the cache under <kanban_root>/projects/<project_name>/codegraph/.
#       The build is bounded by kanban.cfg [codegraph] dispatch_build_seconds
#       (default 60) and records the root's HEAD commit in the cache. The
#       prompt text the module prints is discarded; its stderr lines (any
#       warning, then `codegraph: <state> root=<path> build=<seconds>s`) are
#       printed on stdout prefixed `[cm-open-rc] `. A failed build reads
#       `codegraph: unavailable (the build failed with exit status N: ...)`,
#       one past the box `codegraph: unavailable (build exceeded N s)`.
#       When the module itself cannot run (no python3, an import error) the
#       one line is `codegraph: unavailable (the graph call failed with exit
#       status N: <last stderr line>) root=<repo_root> build=0.0s`.
#
#       Quality class: always returns 0, adds no refusal site, and never
#       stops the caller. Nothing is written inside <repo_root>: the builder
#       keeps its cache under the kanban root and lists files with
#       GIT_OPTIONAL_LOCKS=0, so the dev tree's git status is unchanged.
#       The build runs with PGAI_TASK_ID unset, so the CM task running
#       open-rc is never charged an agent query for it.
#
# Dependencies: pp_run_ops (pp_run_ops.sh, sourced from beside this lib
# directory when not already defined). Safe under the caller's
# `set -euo pipefail`; every failing command is caught here.

# Guard against double-sourcing.
if declare -F cm_prebuild_codegraph >/dev/null 2>&1; then
  return 0
fi

_CM_CODEGRAPH_PREBUILD_MODULE="pgai_agent_kanban.codegraph.dispatch"
_CM_CODEGRAPH_PREBUILD_PREFIX="[cm-open-rc]"

# This file's directory, resolved once at load so nothing depends on the
# caller's current directory.
_CM_CODEGRAPH_PREBUILD_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" \
  || _CM_CODEGRAPH_PREBUILD_LIB_DIR=""

if ! declare -F pp_run_ops >/dev/null 2>&1 && [[ -n "$_CM_CODEGRAPH_PREBUILD_LIB_DIR" ]]; then
  # shellcheck source=../pp_run_ops.sh
  source "${_CM_CODEGRAPH_PREBUILD_LIB_DIR}/../pp_run_ops.sh" 2>/dev/null || true
fi

cm_prebuild_codegraph() {
  local repo_root="${1:-}" project="${2:-}" kanban_root="${3:-}"
  local prefix="$_CM_CODEGRAPH_PREBUILD_PREFIX"

  if ! declare -F pp_run_ops >/dev/null 2>&1; then
    echo "${prefix} codegraph: unavailable (pp_run_ops is not loaded, so the graph call could not run) root=${repo_root:-none} build=0.0s"
    return 0
  fi

  local -a args=(--project "$project" --root "$repo_root")
  [[ -n "$kanban_root" ]] && args+=(--kanban-root "$kanban_root")

  # stdout (the prompt text) is dropped and stderr captured; the subshell
  # keeps the PGAI_TASK_ID unset to the build alone.
  local err="" rc=0
  err="$( (unset PGAI_TASK_ID; pp_run_ops "$_CM_CODEGRAPH_PREBUILD_MODULE" "${args[@]}" </dev/null >/dev/null) 2>&1 )" \
    || rc=$?

  local line tail=""
  local -a lines=()
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -n "${line//[[:space:]]/}" ]] || continue
    lines+=("$line")
    tail="$line"
  done <<< "$err"

  if [[ $rc -ne 0 ]]; then
    echo "${prefix} codegraph: unavailable (the graph call failed with exit status ${rc}: ${tail:-no output}) root=${repo_root:-none} build=0.0s"
    return 0
  fi
  for line in "${lines[@]}"; do
    echo "${prefix} ${line}"
  done
  return 0
}
