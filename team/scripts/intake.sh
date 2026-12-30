#!/usr/bin/env bash
# team/scripts/intake.sh
# CLI operator tool: deposit a staged intake file into a project's intake directory.
#
# Usage: intake.sh --project <name> [--file] <source_file> [--help]
#
#   --project NAME    Project name (default: $PGAI_PROJECT_NAME)
#   --file PATH       Path to the staged intake file (may also be a positional arg)
#   --help, -h        Show help and exit
#
# Routes by filename prefix (case-sensitive):
#   BUG-*       -> projects/<name>/bugs/
#   PRIORITY-*  -> projects/<name>/priority/
#   v[0-9]*.md  -> projects/<name>/requirements/
#   (any other) -> REFUSED with a clear message; nothing is copied
#
# BUG-* drafts claim their number atomically (the same O_EXCL claim bug
# filers use).  The name must follow the ledger filename contract,
# BUG-NNNN-<slug>.md (lower-case kebab slug, optional -YYYYMMDD- after the
# number), or it is refused (exit 2) before anything is written.  A free
# number is deposited as named; a taken one -- held by a live bug or by one
# in archive/<name>/bugs/ -- is deposited as the next free number, with the
# file's "# BUG-NNNN-<slug>" title line and "**Bug ID:**" line rewritten to
# match, and the new name is what the one stdout line prints.
#
# A BUG-* draft that reports the same defect as a live bug (status open,
# running or needs-operator) is refused (exit 5) before anything is written,
# its message naming that bug's ID: the draft's body cites the bug as the
# defect it reports ("same defect as BUG-NNNN", "duplicate of BUG-NNNN",
# "recurrence of BUG-NNNN"), or its slug differs from the bug's slug only by
# re-file markers at its start or end.  The markers: a re-file word (again,
# redux, recurring, repeat, repeats, repeated, repeating, refile, refiles,
# refiled, refiling), an ordinal of two or more (second through tenth, 2nd,
# 3rd, ...), or one trailing counter (the -3 in lock-leak-3).  Two slugs
# that end in two different numbers name two defects, so login-returns-404
# and login-returns-500 are distinct.  Every other word or number names the
# defect, so pane-shows-3-columns and pane-shows-4-columns are distinct, and
# so are slugs differing by first, once or another.  An ID mentioned in passing, or a remark on another bug's
# status, is not a citation.  The rule is
# pgai_agent_kanban.lib.bug_filing.find_same_defect.
#
# A BUG-* draft that is a copy of a closed bug's file (status done, wont-do
# or duplicate) is refused the same way (exit 5), naming the closed bug: the
# same slug, and the same body apart from the title and **Bug ID:** lines and
# the sections the pipeline writes (Status, Fixed In, Close Note, Operator
# Answers).  A draft with that slug and a changed body is deposited as a new
# bug.  The rule is pgai_agent_kanban.lib.bug_filing.find_closed_redraft.
#
# A PRIORITY-* name must follow the same ledger filename contract,
# PRIORITY-NNNN-<slug>.md (lower-case kebab slug, optional -YYYYMMDD- after
# the number), or it is refused (exit 2, intake.priority_filename_malformed)
# before anything is written; the remedy renames it to a valid name.
#
# A requirements name must be one discovery's requirements scan plans, for
# the project's version_semantics (its workflow type's, semver when
# unreadable): vX.Y.Z-<slug>.md on a semver project, any v<digit>...md name
# on a label one. Any other is refused (exit 2,
# intake.requirements_filename_malformed) before anything is written. The
# rule is pgai_agent_kanban.lib.filename_contract.filename_semantics_eligible,
# the one discovery runs.
#
# A requirements file's vX.Y.Z-<slug>.md name carries its target version.
# One whose "## Target Version" names a different dotted version is refused
# (exit 2) before anything is written, its message naming both versions; an
# absent, empty or placeholder section, auto or next-patch is deposited.
# The rule is pgai_agent_kanban.lib.filename_contract.requirements_target.
#
# On a semver project a requirements file whose version (from the name or a
# dotted "## Target Version"; auto and next-patch are not checked) is at or
# below the project's last release, or at or below the Active RC while an RC
# is open, is refused (exit 2, intake.requirements_version_released), and so
# is one whose version another file in requirements/ or
# archive/<name>/requirements/ already carries in its name, whatever that
# file's status (exit 2, intake.requirements_version_taken). Nothing is
# written; the message names the last release, the holder or the Active RC,
# and the remedy renames the file to the next free patch version above all of
# them, rewriting a dotted "## Target Version".
#
# Thin delegator: all mutation logic lives in deposit_intake() in
# pgai_agent_kanban.ops.write (Python).  This script does only argument
# parsing, project-root resolution, invocation via the Python module,
# and output/exit-code propagation.  No mutation logic here.
#
# Exit codes:
#   0   File deposited successfully; prints the deposited path.
#   1   Usage error, source file problem, or destination directory missing.
#   2   Refused: filename does not match a known intake prefix, is not a bare
#       file name, is a BUG-* or PRIORITY-* name off the ledger filename
#       contract, or is a requirements file whose name discovery would skip,
#       whose ## Target Version differs from its name's, or whose version is
#       taken, already released or at or below the Active RC.
#   3   PRIORITY-* or requirements target already exists (no clobber), or
#       an archived item (archive/<name>/priority/ or requirements/) holds
#       the name; the message names that path.
#   4   Filesystem error during copy.
#   5   Refused: the BUG-* draft reports the same defect as a live bug, or is
#       a copy of a closed bug's file; the message names that bug's ID.
#       Nothing is written.

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# --- Locate the lib directory relative to this script ---
_INTAKE_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_INTAKE_LIB_DIR="${_INTAKE_SCRIPT_DIR}/lib"

# --- Source the standard argument layer ---
# shellcheck source=lib/operator_args.sh
source "${_INTAKE_LIB_DIR}/operator_args.sh"

# --- Source the project path helpers ---
# shellcheck source=lib/project_paths.sh
source "${_INTAKE_LIB_DIR}/project_paths.sh"

# --- Source the shared Python invocation helper ---
# shellcheck source=lib/pp_run_ops.sh
source "${_INTAKE_LIB_DIR}/pp_run_ops.sh"

# ---------------------------------------------------------------------------
# Declared flag vocabulary for this script.
# intake accepts: --project --file --help
# (source_file may also be supplied as a positional argument)
# ---------------------------------------------------------------------------
OPERATOR_VALID_FLAGS=(project file help)

# ---------------------------------------------------------------------------
# Usage / --help
# ---------------------------------------------------------------------------
_intake_usage() {
    operator_args_render_help_for_flags \
        "$(basename "$0")" \
        "Deposit a staged intake file into the correct project intake directory." \
        OPERATOR_VALID_FLAGS \
        "" \
        "  <source_file> may also be supplied as a positional argument instead of --file." \
        "" \
        "Routing by filename prefix (case-sensitive):" \
        "  BUG-*        -> projects/<name>/bugs/" \
        "  PRIORITY-*   -> projects/<name>/priority/" \
        "  v[0-9]*.md   -> projects/<name>/requirements/" \
        "  (any other)  -> REFUSED; nothing is copied" \
        "" \
        "Copy semantics:" \
        "  - Source file is NOT moved or deleted (copy only)." \
        "  - Deposited copy is always mode 644." \
        "  - Copy is atomic (temp + link into place); discovery never sees a partial file." \
        "  - PRIORITY-* and requirements: REFUSED if the target already exists" \
        "    (no clobber), or if an archived item in archive/<name>/priority/ or" \
        "    archive/<name>/requirements/ holds the name (exit 3; the message" \
        "    names the archived path)." \
        "" \
        "BUG-* numbering:" \
        "  - The name must be BUG-NNNN-<slug>.md (lower-case kebab slug, optional" \
        "    -YYYYMMDD- after the number); any other BUG-* name is REFUSED (exit 2)" \
        "    before anything is written." \
        "  - The number is claimed atomically. Free: deposited as named. Taken" \
        "    (a live bug or one in archive/<name>/bugs/ holds it): deposited as" \
        "    the next free number, with the '# BUG-NNNN-<slug>' title line and" \
        "    '**Bug ID:**' line rewritten to match; the printed path names the" \
        "    new file." \
        "  - A draft reporting the same defect as a live bug (open, running or" \
        "    needs-operator) is REFUSED (exit 5) before anything is written; the" \
        "    message names that bug's ID. Same defect: the body cites the bug as" \
        "    the defect it reports ('same defect as BUG-NNNN', 'duplicate of" \
        "    BUG-NNNN', 'recurrence of BUG-NNNN'), or the slug differs from its" \
        "    slug only by re-file markers at its start or end:" \
        "      re-file words: again, redux, recurring, repeat, repeats," \
        "                     repeated, repeating, refile, refiles, refiled," \
        "                     refiling" \
        "      ordinals:      second, third, ... tenth, 2nd, 3rd, ..." \
        "      a counter:     one trailing number (the -3 in lock-leak-3)" \
        "    Two slugs that end in two different numbers name two defects:" \
        "    login-returns-404 and login-returns-500 are distinct." \
        "    Every other word or number names the defect: pane-shows-3-columns" \
        "    and pane-shows-4-columns are distinct, and so are slugs differing" \
        "    by first, once or another. An ID mentioned in passing, or a remark" \
        "    on another bug's status, is not a citation." \
        "  - A draft that is a copy of a closed bug's file (done, wont-do or" \
        "    duplicate) is REFUSED the same way (exit 5), naming the closed bug:" \
        "    the same slug, and the same body apart from the title and" \
        "    '**Bug ID:**' lines and the Status, Fixed In, Close Note and" \
        "    Operator Answers sections. The same slug with a changed body is" \
        "    deposited as a new bug." \
        "" \
        "PRIORITY-* names:" \
        "  - The name must be PRIORITY-NNNN-<slug>.md (lower-case kebab slug," \
        "    optional -YYYYMMDD- after the number), the name discovery accepts;" \
        "    any other PRIORITY-* name is REFUSED (exit 2," \
        "    intake.priority_filename_malformed) before anything is written." \
        "" \
        "Requirements files:" \
        "  - The name must be one discovery plans for the project's version" \
        "    semantics: vX.Y.Z-<slug>.md on a semver project, any v<digit>...md" \
        "    name on a label one. Any other is REFUSED (exit 2," \
        "    intake.requirements_filename_malformed) before anything is written." \
        "  - The vX.Y.Z in a vX.Y.Z-<slug>.md name is the target version. A" \
        "    '## Target Version' naming a different version is REFUSED (exit 2)" \
        "    before anything is written; the message names both. Leave the" \
        "    section empty (or vX.Y.Z) to take the name's version, or write" \
        "    auto / next-patch for the next free patch." \
        "  - On a semver project a version at or below the last release, or" \
        "    at or below the Active RC while an RC is open" \
        "    (intake.requirements_version_released), or one another file in" \
        "    requirements/ or archive/<name>/requirements/ already carries," \
        "    whatever its status (intake.requirements_version_taken), is" \
        "    REFUSED (exit 2) before anything is written; the remedy renames" \
        "    the file to the next free patch version. auto / next-patch is" \
        "    not checked." \
        "" \
        "NOTE: intake.sh does NOT validate file contents or check headings" \
        "(a BUG-* draft's body is read only for the same-defect check above," \
        "a requirements file's only for its '## Target Version')." \
        "The discovery pipeline checks names again afterwards and quarantines a" \
        "file it keeps rejecting into" \
        "projects/<name>/rejected/ (legacy fallback: <intake>/.rejected/);" \
        "list-rejected.sh and recover-rejected.sh find and restore it." \
        "" \
        "Examples:" \
        "  intake.sh --project myproject \$PGAI_AGENT_KANBAN_TEMP_DIR/BUG-NNNN-some-slug.md" \
        "  intake.sh --project myproject --file \$PGAI_AGENT_KANBAN_TEMP_DIR/PRIORITY-NNNN-urgent.md" \
        "" \
        "Exit codes:" \
        "  0  File deposited (prints the deposited path)" \
        "  1  Usage error, source file problem, or destination directory missing" \
        "  2  Refused: unknown intake prefix, not a bare file name, a BUG-* or" \
        "     PRIORITY-* name off the ledger filename contract, or a" \
        "     requirements file whose name discovery would skip, whose" \
        "     '## Target Version' differs from its name's version, or whose" \
        "     version is taken, already released or at or below the Active RC" \
        "  3  PRIORITY-* or requirements target already exists (no clobber)," \
        "     live or archived" \
        "  4  Filesystem error during copy" \
        "  5  Refused: the BUG-* draft reports the same defect as a live bug" \
        "     or is a copy of a closed bug's file (the message names its ID);" \
        "     nothing is written"
}

# ---------------------------------------------------------------------------
# Argument parsing.
# We parse manually because --file is not in the canonical operator_args
# value flags (project/key/agent/state).  The canonical --project flag and
# --help flag are handled inline.
#
# Pre-populate ARGPARSE_FLAGS for operator_args_validate_known, which requires
# argparse state to be set before it can check for unknown flags.
# ---------------------------------------------------------------------------
argparse_reset
argparse_parse --value-flags "project file" -- "$@"

_project_value=""
_file_value=""
_show_help=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            _show_help=true
            shift
            ;;
        --project)
            [[ -z "${2:-}" ]] && {
                printf 'intake.sh: --project requires a value\n' >&2
                printf '\n' >&2
                _intake_usage >&2
                exit 1
            }
            _project_value="$2"
            shift 2
            ;;
        --file)
            [[ -z "${2:-}" ]] && {
                printf 'intake.sh: --file requires a value\n' >&2
                printf '\n' >&2
                _intake_usage >&2
                exit 1
            }
            _file_value="$2"
            shift 2
            ;;
        -*)
            printf 'intake.sh: unknown argument: %s\n' "$1" >&2
            printf '\n' >&2
            _intake_usage >&2
            exit 1
            ;;
        *)
            # Positional argument: treat as the source file path.
            if [[ -z "${_file_value}" ]]; then
                _file_value="$1"
            else
                printf 'intake.sh: unexpected positional argument: %s\n' "$1" >&2
                printf '\n' >&2
                _intake_usage >&2
                exit 1
            fi
            shift
            ;;
    esac
done

# --- Show help early ---
if [[ "${_show_help}" == "true" ]]; then
    _intake_usage
    exit 0
fi

# --- Reject any flag not in the declared vocabulary ---
operator_args_validate_known "intake.sh" OPERATOR_VALID_FLAGS || exit 1

# --- Apply environment fallback for --project ---
if [[ -z "${_project_value}" ]]; then
    _project_value="${PGAI_PROJECT_NAME:-}"
fi

# --- Validate required args ---
_missing_args=()
[[ -z "${_project_value}" ]] && _missing_args+=("--project")
[[ -z "${_file_value}" ]]    && _missing_args+=("<source_file>")

if [[ ${#_missing_args[@]} -gt 0 ]]; then
    printf 'intake.sh: missing required argument(s): %s\n' "${_missing_args[*]}" >&2
    printf '\n' >&2
    _intake_usage >&2
    exit 1
fi

# --- Resolve kanban root ---
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH}"
export KANBAN_ROOT

# --- Resolve project name by exact match then unambiguous prefix ---
_project_value="$(pp_resolve_project_name "${_project_value}")" || exit 1

# --- Resolve project root ---
_project_root="$(pp_project_root "${_project_value}")" || exit 1

# --- Execute the intake operation via the Python library ---
_intake_rc=0
_deposited_path="$(pp_run_ops pgai_agent_kanban.ops deposit_intake \
    "${_project_root}" "${_file_value}")" \
    || _intake_rc=$?

case "${_intake_rc}" in
    0)
        printf 'intake: deposited %s\n' "${_deposited_path}"
        exit 0
        ;;
    1)
        # Argument/source error — stderr already printed by the Python module.
        exit 1
        ;;
    2)
        # Refused (routing or BUG-* name) — stderr already printed by the Python module.
        exit 2
        ;;
    3)
        # PRIORITY-*/requirements target exists (no clobber) — stderr already printed.
        exit 3
        ;;
    4)
        # Filesystem error — stderr already printed by the Python module.
        exit 4
        ;;
    5)
        # Same defect as a live bug — the dual-channel block naming it is
        # already on stderr.
        exit 5
        ;;
    *)
        printf 'intake.sh: unexpected return code from deposit_intake: %d\n' \
            "${_intake_rc}" >&2
        exit 1
        ;;
esac
