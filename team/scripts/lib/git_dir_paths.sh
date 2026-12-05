#!/usr/bin/env bash
# team/scripts/lib/git_dir_paths.sh
#
# Find a dev tree's git dir and common dir without running git: the one
# resolver for the readers that watch a checkout's ref files by
# modification time only (the wake's idle stamp, lib/wake_idle_stamp.sh,
# and the dashboard's pane input sets, dashboard/lib/pane_inputs.sh).
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines the one
# function below and nothing else.
#
#   git_dir_paths_resolve <dev_tree>
#       Set GIT_DIR_PATHS_GIT_DIR and GIT_DIR_PATHS_COMMON_DIR for
#       <dev_tree>, both absolute; return 1, leaving both empty, when
#       <dev_tree> holds no git dir. The git dir is
#         <dev_tree>/.git          when that is a folder (a plain checkout);
#         the path a `gitdir:` line in a <dev_tree>/.git file names (a
#                                  worktree checkout; a relative path is
#                                  read from <dev_tree>);
#         <dev_tree> itself        when it is a bare repository (it holds
#                                  HEAD and refs/).
#       The common dir is the git dir, or the folder a `commondir` file in
#       the git dir names (a worktree's main repository git dir; a relative
#       path is read from the git dir).
#
# It reads only the .git and commondir files: it runs no git and no other
# program except the subshells that make the two paths absolute (cd and
# pwd are builtins). The caller resolves <dev_tree> through
# pp_dev_tree_path or pp_resolve_dev_tree (project_paths.sh), never from a
# literal path.

GIT_DIR_PATHS_GIT_DIR=""
GIT_DIR_PATHS_COMMON_DIR=""

git_dir_paths_resolve() {
    local dev="$1" dot="$1/.git" line="" common=""
    GIT_DIR_PATHS_GIT_DIR="" GIT_DIR_PATHS_COMMON_DIR=""
    local git_dir=""
    if [[ -d "$dot" ]]; then
        git_dir="$dot"
    elif [[ -f "$dot" ]]; then
        IFS= read -r line < "$dot" 2>/dev/null || true
        line="${line%$'\r'}"
        [[ "$line" =~ ^gitdir:[[:space:]]*(.*[^[:space:]])[[:space:]]*$ ]] || return 1
        git_dir="${BASH_REMATCH[1]}"
        [[ "$git_dir" == /* ]] || git_dir="${dev}/${git_dir}"
    elif [[ -f "${dev}/HEAD" && -d "${dev}/refs" ]]; then
        git_dir="$dev"
    else
        return 1
    fi
    # cd and pwd are builtins: the folders are named without "..".
    git_dir="$(cd "$git_dir" 2>/dev/null && pwd)" || return 1
    local common_dir="$git_dir"
    if [[ -f "${git_dir}/commondir" ]]; then
        IFS= read -r common < "${git_dir}/commondir" 2>/dev/null || true
        common="${common%$'\r'}"
        if [[ -n "$common" ]]; then
            [[ "$common" == /* ]] || common="${git_dir}/${common}"
            common_dir="$(cd "$common" 2>/dev/null && pwd)" || return 1
        fi
    fi
    GIT_DIR_PATHS_GIT_DIR="$git_dir"
    GIT_DIR_PATHS_COMMON_DIR="$common_dir"
    return 0
}
