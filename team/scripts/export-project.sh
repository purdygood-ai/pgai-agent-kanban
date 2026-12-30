#!/usr/bin/env bash
# team/scripts/export-project.sh
#
# Package a registered project's entire projects/<name>/ tree into a portable
# .tar.gz archive containing an embedded MANIFEST file. When the project has
# archived items -- the finished work the archive run moved to
# $KANBAN_ROOT/archive/<name>/, with its ARCHIVE-LEDGER.tsv -- that whole
# tree travels in the same archive file, so an import restores the project
# and its archive together.
#
# This script is strictly read-only: it never creates, modifies, or deletes
# anything under projects/<name>/ or archive/<name>/. The only output is the
# archive written to --out (or the default output path).
#
# A MANIFEST file is embedded inside the archive (not written into the live
# project tree). The MANIFEST captures:
#   - kanban_version: the version string from $KANBAN_ROOT/VERSION
#   - export_timestamp: UTC ISO-8601 timestamp at time of export
#   - project_name: the project's registered name
#   - project_root: the absolute path of projects/<name> at export, which
#     import-project.sh replaces with the imported project's own folder in
#     the paths its work files record
#   - registration: the verbatim [project:NAME] section from projects.cfg
#
# Archive layout:
#   <name>/                   (top-level entry — extract directly into projects/)
#   <name>/MANIFEST           (embedded; not present in the live tree)
#   <name>/ARCHIVE/           (embedded copy of $KANBAN_ROOT/archive/<name>/,
#                              present only when that directory exists;
#                              import-project.sh moves it to archive/<name>/)
#   <name>/ARCHIVE/ARCHIVE-LEDGER.tsv
#                             (and every archived bug, task, queue line and
#                              training log, under the same relative names)
#   <name>/project.cfg        (and all other files from projects/<name>/)
#   ...
#
# MANIFEST and ARCHIVE are reserved names at the top of the exported
# project: a file or directory of either name in projects/<name>/ itself is
# replaced in the export by the embedded one (when the project has an
# archive directory).
#
# Usage:
#   export-project.sh --project <name>
#   export-project.sh --project <name> --out <file>
#   export-project.sh --help
#
# Arguments:
#   --project NAME  Required. A registered project name.
#   --out FILE      Optional. Path for the output archive.
#                   Default: ./<name>-export-<UTCstamp>.tar.gz
#                   where UTCstamp = YYYYMMDDTHHMMSSZ
#   --help / -h     Print this help and exit 0.
#
# Exit codes:
#   0 — archive written successfully
#   1 — usage error or unknown option
#   2 — project name is not registered (not found in projects.cfg)
#   3 — kanban root not found (PGAI_AGENT_KANBAN_ROOT_PATH, else the shell-env of
#       the root this script is installed in; there is no default root)

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Resolve kanban root
# ---------------------------------------------------------------------------
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"

# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$KANBAN_ROOT" && ! -d "$KANBAN_ROOT" ]]; then
    echo "ERROR: kanban root not found: $KANBAN_ROOT" >&2
    echo "Set PGAI_AGENT_KANBAN_ROOT_PATH or run install.sh" >&2
    exit 3
fi

# ---------------------------------------------------------------------------
# Source helpers
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib/operator_args.sh
source "${SCRIPT_DIR}/lib/operator_args.sh"
# shellcheck source=lib/project_paths.sh
source "${SCRIPT_DIR}/lib/project_paths.sh"
# projects_cfg_has / projects_cfg_list / projects_cfg_registration (registry reads)
# shellcheck source=lib/projects.sh
source "${SCRIPT_DIR}/lib/projects.sh"
# shellcheck source=lib/temp.sh
source "${SCRIPT_DIR}/lib/temp.sh"

# Declared flag vocabulary for all flags this command accepts.
OPERATOR_VALID_FLAGS=(project help out h)

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
NAME=""
OUT_FILE=""

# Value-taking flags: project, out.
# Boolean flags: help.
operator_args_argparse --value-flags "project out" -- "$@"

# Emit clear error for value-taking flags given with no value.
if argparse_missing "out"; then
    echo "ERROR: --out requires a file path argument" >&2
    exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
    operator_args_render_help_for_flags "export-project.sh" \
        "Package a registered project's directory tree, and its archive/<name>/ tree with ARCHIVE-LEDGER.tsv, into a portable .tar.gz archive." \
        OPERATOR_VALID_FLAGS \
        "" \
        "  --out FILE           Output archive path (default: ./<name>-export-<UTCstamp>.tar.gz)"
    exit 0
fi

# Reject unexpected positional arguments (hard-cut: no positional project name).
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    echo "ERROR: unexpected positional argument: ${ARGPARSE_POSITIONAL[0]}" >&2
    echo "Usage: export-project.sh --project <name> [--out <file>]" >&2
    exit 1
fi

# Reject any flag not in the declared vocabulary.
operator_args_validate_known "export-project.sh" OPERATOR_VALID_FLAGS || exit 1

# Extract value flags.
NAME="$(operator_args_project)"
if argparse_has "out"; then OUT_FILE="${ARGPARSE_FLAGS[out]}"; fi

# ---------------------------------------------------------------------------
# Validate required argument
# ---------------------------------------------------------------------------
if [[ -z "$NAME" ]]; then
    echo "ERROR: project name is required (--project <name>)" >&2
    echo "Usage: export-project.sh --project <name> [--out <file>]" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Verify the project is registered in projects.cfg
# ---------------------------------------------------------------------------
PROJECTS_CFG="${KANBAN_ROOT}/projects.cfg"
PROJECT_DIR="${KANBAN_ROOT}/projects/${NAME}"

if [[ ! -f "$PROJECTS_CFG" ]]; then
    echo "ERROR: projects.cfg not found at: $PROJECTS_CFG" >&2
    exit 2
fi

# Check registration through the registry reader: a [project:NAME] section
# in an INI projects.cfg, or a NAME:priority line in a colon-legacy one.
if ! projects_cfg_has "$NAME"; then
    echo "ERROR: project '${NAME}' is not registered in projects.cfg" >&2
    echo "  Registered projects:" >&2
    # Every registered name, in the order projects.cfg lists them.
    _registered="$(projects_cfg_list --registration-order 2>/dev/null)" || _registered=""
    if [[ -n "$_registered" ]]; then
        printf '%s\n' "$_registered" | sed 's/^/    /' >&2
    fi
    exit 2
fi

# Verify the project directory exists on disk
if [[ ! -d "$PROJECT_DIR" ]]; then
    echo "ERROR: project '${NAME}' is registered but its directory does not exist: $PROJECT_DIR" >&2
    exit 2
fi

# ---------------------------------------------------------------------------
# Resolve output file path
# ---------------------------------------------------------------------------
if [[ -z "$OUT_FILE" ]]; then
    TIMESTAMP="$(date -u '+%Y%m%dT%H%M%SZ')"
    OUT_FILE="./${NAME}-export-${TIMESTAMP}.tar.gz"
fi

# ---------------------------------------------------------------------------
# Read kanban version from VERSION file
# ---------------------------------------------------------------------------
VERSION_FILE="${KANBAN_ROOT}/VERSION"
KANBAN_VERSION="unknown"
if [[ -f "$VERSION_FILE" ]]; then
    KANBAN_VERSION="$(tr -d '[:space:]' < "$VERSION_FILE" 2>/dev/null)" || KANBAN_VERSION="unknown"
    [[ -z "$KANBAN_VERSION" ]] && KANBAN_VERSION="unknown"
fi

# ---------------------------------------------------------------------------
# Extract the registration section from projects.cfg
# ---------------------------------------------------------------------------
# The full [project:NAME] section of an INI registry (header + all lines
# until the next section or end of file), or the single NAME line of a
# colon-legacy one, read through the registry reader and stored verbatim
# in the MANIFEST.
REGISTRATION="$(projects_cfg_registration "$NAME")" || REGISTRATION=""

# ---------------------------------------------------------------------------
# Build the MANIFEST content
# ---------------------------------------------------------------------------
EXPORT_TIMESTAMP="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"

# The project folder as the work files record it (the kanban root as
# configured, trailing slashes dropped), made absolute when the root is
# relative.
PROJECT_ROOT_AT_EXPORT="${KANBAN_ROOT%/}/projects/${NAME}"
if [[ "$PROJECT_ROOT_AT_EXPORT" != /* ]]; then
    PROJECT_ROOT_AT_EXPORT="$(cd "$PROJECT_DIR" && pwd)"
fi

MANIFEST_CONTENT="# MANIFEST
# Generated by export-project.sh
# This file is embedded in the archive only — not written into the live project tree.

kanban_version: ${KANBAN_VERSION}
export_timestamp: ${EXPORT_TIMESTAMP}
project_name: ${NAME}
project_root: ${PROJECT_ROOT_AT_EXPORT}

## registration
${REGISTRATION}
"

# ---------------------------------------------------------------------------
# Build the archive using a temporary directory
# ---------------------------------------------------------------------------
# Use framework temp resolver for temp work (per CODER.md temp hygiene rules)
TEMP_ROOT="$(pgai_temp_dir)/export-project"
mkdir -p "$TEMP_ROOT"

# Create a unique temp directory for this export run
WORK_DIR="$(mktemp -d "${TEMP_ROOT}/export-XXXXXX")"

# Ensure temp dir is cleaned up on exit
trap 'rm -rf "$WORK_DIR"' EXIT

# Write the MANIFEST to a temp file
MANIFEST_FILE="${WORK_DIR}/MANIFEST"
printf '%s' "$MANIFEST_CONTENT" > "$MANIFEST_FILE"

# ---------------------------------------------------------------------------
# Create the archive
# ---------------------------------------------------------------------------
# Strategy: tar the projects/<name>/ tree directly with -C $KANBAN_ROOT/projects
# so the archive top-level entry is <name>/. Then append the MANIFEST by
# transforming its path.
#
# GNU tar supports --transform / --add-file for appending, but for portability
# we use a two-step approach:
#   1. Create a staging directory with <name>/ as the top level
#   2. Copy the project tree into it
#   3. Add MANIFEST at <name>/MANIFEST
#   4. tar czf from the staging directory
#
# This avoids any dependency on GNU tar extensions and keeps the archive
# top-level entry as <name>/ regardless of tar version.

STAGE_DIR="${WORK_DIR}/stage"
mkdir -p "${STAGE_DIR}/${NAME}"

# Copy the project tree into the staging directory
cp -a "${PROJECT_DIR}/." "${STAGE_DIR}/${NAME}/"

# Place the MANIFEST at the top of <name>/
cp "$MANIFEST_FILE" "${STAGE_DIR}/${NAME}/MANIFEST"

# Embed the project's archive tree, ledger included, at <name>/ARCHIVE/.
# Carrying it inside the single <name>/ top-level entry keeps the archive
# file extractable straight into projects/ (the layout import-project.sh
# reads the project name from); the importer then moves ARCHIVE/ to
# $KANBAN_ROOT/archive/<name>/.
ARCHIVE_DIR="${KANBAN_ROOT}/archive/${NAME}"
ARCHIVE_INCLUDED=false
if [[ -d "$ARCHIVE_DIR" ]]; then
    rm -rf "${STAGE_DIR}/${NAME}/ARCHIVE"
    cp -a "${ARCHIVE_DIR}" "${STAGE_DIR}/${NAME}/ARCHIVE"
    ARCHIVE_INCLUDED=true
fi

# Resolve output file to absolute path before changing directories
if [[ "$OUT_FILE" != /* ]]; then
    OUT_FILE="$(pwd)/${OUT_FILE}"
fi

# Create the archive from the staging directory
# -C ensures the top-level entry is <name>/ (not <stage-dir>/<name>/)
tar czf "$OUT_FILE" -C "$STAGE_DIR" "$NAME"

# ---------------------------------------------------------------------------
# Verify the archive was written
# ---------------------------------------------------------------------------
if [[ ! -f "$OUT_FILE" ]]; then
    echo "ERROR: archive was not created at: $OUT_FILE" >&2
    exit 1
fi

ARCHIVE_SIZE="$(du -sh "$OUT_FILE" 2>/dev/null | cut -f1)"
echo "Exported project '${NAME}' to: ${OUT_FILE} (${ARCHIVE_SIZE})"
echo "  kanban_version:    ${KANBAN_VERSION}"
echo "  export_timestamp:  ${EXPORT_TIMESTAMP}"
if [[ "$ARCHIVE_INCLUDED" == true ]]; then
    echo "  archive contains:  ${NAME}/ (including MANIFEST, and ARCHIVE/ from ${ARCHIVE_DIR})"
else
    echo "  archive contains:  ${NAME}/ (including MANIFEST; the project has no archived items)"
fi
