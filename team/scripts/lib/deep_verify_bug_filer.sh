#!/usr/bin/env bash
# team/scripts/lib/deep_verify_bug_filer.sh
# Bash-facing surface for the DEEP-VERIFY tier's failure-path bug filer.
#
# The filing logic (dedup against an existing open/running bug covering the
# same failing (engine, flavor) pair set, BUG-NNNN numbering via the shared
# claim helper, and the rendered bug-report content) lives in the Python
# module pgai_agent_kanban.deep_verify.bug_filer -- this file is a thin bash
# adapter over it, following the same shape as
# team/scripts/lib/deep_verify_ledger.sh (bash CLI + project-path
# resolution, Python owns the on-disk mutation and parsing).
#
# Source this file to get the deep_verify_bug_filer_* functions in your
# shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/deep_verify_bug_filer.sh"
#
# Public API
# ----------
#   deep_verify_bug_filer_file <project_name> <version> <commit> <captured_output_file>
#       Files a bug for a failed deep-verify run into the named project's
#       bugs/ directory (pp_bugs_dir), or cites an existing open/running bug
#       that already covers the same failing (engine, flavor) pair set --
#       or, when the output names no structured pair, the same set of
#       failing cold-lane tests. Prints "key=value" lines to stdout, one
#       field per line:
#
#         outcome=filed|duplicate|no-pairs
#         bug_id=BUG-NNNN            (empty only on internal failure)
#         bug_path=/abs/path/to/file (empty for outcome=duplicate)
#         pairs=engine/flavor[,engine/flavor...]  (empty when none extracted)
#         tests=nodeid[,nodeid...]   (failing pytest node ids; empty when
#                                     none, or when pairs were extracted)
#
#       Returns 0 on success (any of the three outcomes). Returns 1 (with a
#       diagnostic on stderr, no stdout) on an internal failure -- e.g. the
#       captured output file is unreadable. This function writes to the
#       project's bugs/ directory ONLY; it never writes release-state.md,
#       any task status.md, any queue file, or any HALT-family signal file,
#       and it never creates or deletes a branch (team/SOP-core.md,
#       "Gates and Refusals" -- "Unusable build blocks; an unavailable
#       build environment does not" — a
#       deep-verify finding files a bug like any other TESTER finding and
#       never touches whatever RC happens to be open).
#
#   deep_verify_bug_filer_file_check <project_name> <version> <commit>
#           <hook_path> <hook_source> <log_dir> <check> <reason> <log_path>
#           [<hook_arg>...]
#       Files one medium-severity bug for one failed check of a deep-verify
#       hook run into the named project's bugs/ directory, or cites the
#       open, running or needs-operator bug that already records the same
#       check name. <hook_path> and <hook_source> are the resolved hook and
#       its tier (cfg, kanban-side or in-repo); <log_path> is the log the
#       fail line named and may be empty, in which case the bug names
#       <log_dir>, the run's log folder. Every <hook_arg> is passed on in
#       order (an argument holding spaces stays one argument). Call it once
#       per failed check; a passing check is never filed. Prints
#       "key=value" lines to stdout, one field per line:
#
#         outcome=filed|duplicate
#         bug_id=BUG-NNNN            (the filed bug, or the live bug cited)
#         bug_path=/abs/path/to/file (empty for outcome=duplicate)
#         check=<check name>
#
#       Returns 0 on either outcome; 1 (diagnostic on stderr) when the
#       filer fails. Writes only into the project's bugs/ directory, like
#       deep_verify_bug_filer_file. Bugs filed for cold-build pairs or test
#       sets are never cited for or modified by a check filing.
#
# Design note (mirrors deep_verify_ledger.sh's own note): this adapter is
# pure bash plus one python3 subprocess per call -- every consumer named in
# this release (team/scripts/deep-verify.sh) is itself a bash entry point.

# Include guard: safe to source multiple times (only loads once).
[[ -n "${_PGAI_DEEP_VERIFY_BUG_FILER_SH_LOADED:-}" ]] && return 0
_PGAI_DEEP_VERIFY_BUG_FILER_SH_LOADED=1

_DEEP_VERIFY_BUG_FILER_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! declare -F pp_bugs_dir >/dev/null 2>&1; then
    # shellcheck source=project_paths.sh
    source "${_DEEP_VERIFY_BUG_FILER_SH_DIR}/project_paths.sh"
fi
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=pp_run_ops.sh
    source "${_DEEP_VERIFY_BUG_FILER_SH_DIR}/pp_run_ops.sh"
fi

# ---------------------------------------------------------------------------
# deep_verify_bug_filer_file <project_name> <version> <commit> <captured_output_file>
# See "Public API" above.
# ---------------------------------------------------------------------------
deep_verify_bug_filer_file() {
    local name="${1:-}" version="${2:-}" commit="${3:-}" output_file="${4:-}"
    name="$(pp_require_project_context "$name")" || return 1

    local bugs_dir
    bugs_dir="$(pp_bugs_dir "$name")" || return 1

    pp_run_ops pgai_agent_kanban.deep_verify.bug_filer \
        "$bugs_dir" "$name" "$version" "$commit" "$output_file"
}

# ---------------------------------------------------------------------------
# deep_verify_bug_filer_file_check <project_name> <version> <commit>
#     <hook_path> <hook_source> <log_dir> <check> <reason> <log_path>
#     [<hook_arg>...]
# See "Public API" above.
# ---------------------------------------------------------------------------
deep_verify_bug_filer_file_check() {
    local name="${1:-}" version="${2:-}" commit="${3:-}" hook_path="${4:-}" hook_source="${5:-}"
    local log_dir="${6:-}" check="${7:-}" reason="${8:-}" log_path="${9:-}"
    shift $(($# < 9 ? $# : 9))
    name="$(pp_require_project_context "$name")" || return 1

    local bugs_dir
    bugs_dir="$(pp_bugs_dir "$name")" || return 1

    # The --option=VALUE form keeps a value that starts with "-" a value.
    local -a hook_arg_opts=()
    local hook_arg
    for hook_arg in "$@"; do
        hook_arg_opts+=("--hook-arg=${hook_arg}")
    done

    pp_run_ops pgai_agent_kanban.deep_verify.bug_filer check \
        "$bugs_dir" "$name" "$version" "$commit" \
        "--check=${check}" "--reason=${reason}" "--log-path=${log_path}" "--log-dir=${log_dir}" \
        "--hook=${hook_path}" "--hook-source=${hook_source}" \
        "${hook_arg_opts[@]}"
}
