#!/usr/bin/env bash
# regenerate-changelog.sh
# Operator-invoked script to rebuild a project's CHANGELOG.md from its
# release notes, in the format the release's own changelog step writes.
#
# Usage:
#   regenerate-changelog.sh --project <name> [--output <path>]
#
# Options:
#   --project NAME         Registered project name. Required.
#   --output PATH          Output path for CHANGELOG.md.
#                          Default: CHANGELOG.md beside the release-notes/
#                          folder that was read (the dev tree's, normally).
#   --help, -h             Print this help and exit
#
# The script:
#   1. Resolves the project folder, $KANBAN_ROOT/projects/<name>/.
#   2. Finds the release notes where the release writes them: the project's
#      dev tree (pp_dev_tree_path) when it holds release-notes/, else the
#      project folder's own release-notes/.
#   3. Renders CHANGELOG.md through pgai_agent_kanban.cm.regenerate_changelog,
#      which runs the release's changelog writer (changelog_writer) over the
#      folder holding release-notes/ and the project's bug ledger
#      (projects/<name>/bugs): every release-notes/v*.md newest first, the
#      PUBLISHED manifest, and the published CHANGELOG.md beside
#      release-notes/. The output is byte-identical to the release's render
#      of the same notes. Like the release, a Public ID the writer assigns is
#      written back to its bug file.
#   4. Writes the result to the output path and exits 0.
#
# Exits non-zero on error (missing --project, project not found, no
# release-notes/ folder in the dev tree or the project folder).

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# Source operator_args.sh for parsing and uniform --help.
# shellcheck source=lib/operator_args.sh
source "${SCRIPT_DIR}/lib/operator_args.sh"
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/lib/project_paths.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${SCRIPT_DIR}/lib/pp_run_ops.sh"

# Resolve kanban root.
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"

# Declared flag vocabulary for all flags this command accepts.
OPERATOR_VALID_FLAGS=(project help output h)

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
# Value-taking: project, output.
# Boolean: help.
operator_args_argparse \
    --value-flags "project output" \
    -- "$@"

# Emit error for value-taking flags given with no value.
if argparse_missing "project"; then
    echo "regenerate-changelog.sh: error: --project requires a value" >&2
    exit 1
fi
if argparse_missing "output"; then
    echo "regenerate-changelog.sh: error: --output requires a value" >&2
    exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
    operator_args_render_help_for_flags "regenerate-changelog.sh" \
        "Rebuild a project's CHANGELOG.md from its release notes (the dev tree's release-notes/, else the project folder's), as the release renders it." \
        OPERATOR_VALID_FLAGS \
        "" \
        "  --output PATH      Output path (default: CHANGELOG.md beside the release-notes/ folder read)"
    exit 0
fi

# Reject unexpected positional arguments (hard-cut: no positional project name).
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    echo "regenerate-changelog.sh: error: unexpected positional argument: ${ARGPARSE_POSITIONAL[0]}" >&2
    echo "Usage: regenerate-changelog.sh --project <name> [--output <path>]" >&2
    exit 1
fi

# Reject any flag not in the declared vocabulary.
operator_args_validate_known "regenerate-changelog.sh" OPERATOR_VALID_FLAGS || exit 1

# ---------------------------------------------------------------------------
# Extract flag values
# ---------------------------------------------------------------------------
PROJECT_NAME=""
OUTPUT_PATH=""

if argparse_has "project"; then PROJECT_NAME="${ARGPARSE_FLAGS[project]}"; fi
if argparse_has "output";  then OUTPUT_PATH="${ARGPARSE_FLAGS[output]}"; fi

# ---------------------------------------------------------------------------
# Validate required --project argument
# ---------------------------------------------------------------------------
PROJECT_NAME="$(operator_args_project)"
if [[ -z "$PROJECT_NAME" ]]; then
    echo "regenerate-changelog.sh: error: --project is required (or set PGAI_PROJECT_NAME)" >&2
    echo "Usage: regenerate-changelog.sh --project <name> [--output <path>]" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Resolve the project folder and the release notes
# ---------------------------------------------------------------------------
PROJECT_DIR="${KANBAN_ROOT}/projects/${PROJECT_NAME}"

if [[ ! -d "$PROJECT_DIR" ]]; then
    echo "regenerate-changelog.sh: error: project '${PROJECT_NAME}' not found (expected: ${PROJECT_DIR})" >&2
    exit 1
fi

# The release writes release-notes/ into the project's dev tree; the project
# folder's own release-notes/ is read only when the dev tree has none.
DEV_TREE="$(pp_dev_tree_path "$PROJECT_NAME" 2>/dev/null)" || DEV_TREE=""
NOTES_ROOT=""
if [[ -n "$DEV_TREE" && -d "${DEV_TREE}/release-notes" ]]; then
    NOTES_ROOT="$DEV_TREE"
elif [[ -d "${PROJECT_DIR}/release-notes" ]]; then
    NOTES_ROOT="$PROJECT_DIR"
else
    echo "regenerate-changelog.sh: error: no release-notes/ directory for project '${PROJECT_NAME}'" >&2
    echo "  looked in the dev tree: ${DEV_TREE:-(no dev_tree_path in ${PROJECT_DIR}/project.cfg)}${DEV_TREE:+/release-notes}" >&2
    echo "  and in the project folder: ${PROJECT_DIR}/release-notes" >&2
    echo "  Set [project] dev_tree_path in ${PROJECT_DIR}/project.cfg to the repository the release writes its notes into." >&2
    exit 1
fi

if [[ -z "$OUTPUT_PATH" ]]; then
    OUTPUT_PATH="${NOTES_ROOT}/CHANGELOG.md"
fi

# ---------------------------------------------------------------------------
# Render: the release's changelog writer, run by the Python module
# ---------------------------------------------------------------------------
PYTHONHASHSEED=0 pp_run_ops pgai_agent_kanban.cm.regenerate_changelog \
    "$NOTES_ROOT" "${PROJECT_DIR}/bugs" "$OUTPUT_PATH"
