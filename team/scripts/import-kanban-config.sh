#!/bin/bash
# team/scripts/import-kanban-config.sh
#
# Restore the kanban root configuration from an archive produced by
# team/scripts/export-kanban-config.sh.
#
# The script is the strict counterpart to export-kanban-config.sh:
#   - it reads the MANIFEST embedded in the archive to know which files
#     to restore (and at what kanban_version the archive was created)
#   - it restores only the names export-kanban-config.sh writes: kanban.cfg,
#     projects.cfg, shell-env, claude-env, pseudocron.cfg, pseudocron.env,
#     active-provider and secrets.  Any other
#     INCLUDED_FILES entry, a path with '/' included, is refused before
#     anything is written, naming the entry
#   - it never silently clobbers existing config (use --force to allow
#     overwriting; with --force, each existing destination file is backed
#     up first to <file>.bak-<UTCstamp>)
#   - it restores secrets ONLY when the archive's MANIFEST lists the
#     secrets file in INCLUDED_FILES
#   - it rewrites the root a restored shell-env exports
#     (PGAI_AGENT_KANBAN_ROOT_PATH, and the legacy KANBAN_ROOT when it is
#     assigned) to this kanban root, in the form install.sh writes, adding
#     the export when the file has none, so a command run from this root
#     with no root exported acts on it; the output names the rewrite
#   - it prints a re-source notice when shell-env is written
#   - it never writes MANIFEST itself into KANBAN_ROOT (MANIFEST lives
#     inside the archive only)
#
# Usage:
#   import-kanban-config.sh --file <archive> [--force] [--help | -h]
#
# Options:
#   --file PATH     Path to the .tar.gz export archive (required)
#   --force         Allow overwriting existing config files.  Each existing
#                   destination file is backed up to <file>.bak-<UTCstamp>
#                   before being overwritten.  A single timestamp is used for
#                   all backups produced in one run.
#   --help / -h     Print this help and exit 0
#
# Exit codes:
#   0 — restore completed successfully (or --help)
#   1 — usage error, missing archive, malformed MANIFEST, a MANIFEST entry
#       that is not an export name, clobber without --force, or extraction
#       failure

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Capture script start time for backup stamp
# ---------------------------------------------------------------------------
START_TIMESTAMP="$(date -u '+%Y%m%dT%H%M%SZ')"

# ---------------------------------------------------------------------------
# Resolve kanban root and source operator_args.sh
# ---------------------------------------------------------------------------
# Prefer the env var; fall back to the parent directory of this script's
# own scripts/ directory (i.e., the kanban root that contains scripts/).
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"

# Source operator_args.sh for parsing and uniform --help.
# shellcheck source=lib/operator_args.sh
source "${SCRIPT_DIR}/lib/operator_args.sh"

# The staging root comes from the shared temp wrapper beside this script
# (lib/temp.sh, in the repo and the installed layout alike). A missing copy
# refuses here rather than guessing a root of its own.
_IMPORT_TEMP_SH="${SCRIPT_DIR}/lib/temp.sh"
if [[ ! -f "$_IMPORT_TEMP_SH" ]]; then
    # shellcheck source=lib/error_contract.sh
    source "${SCRIPT_DIR}/lib/error_contract.sh"
    # BLOCK-WORTHY: without temp.sh there is no resolved temp root to extract
    # the archive into, and nothing has been read or written yet.
    pgai_emit_error_contract "import-kanban-config.temp-sh-missing" \
        "import-kanban-config.sh needs the temp-root wrapper at ${_IMPORT_TEMP_SH} and it does not exist; nothing was restored." \
        "ls -l '${SCRIPT_DIR}/lib/temp.sh'"
    # CENSUS-ANCHOR: import-kanban-config-temp-sh-missing-01
    exit 1
fi
# shellcheck source=lib/temp.sh
source "$_IMPORT_TEMP_SH"
unset _IMPORT_TEMP_SH

# Final guard: if the resolved root does not look like a kanban root, bail.
# An empty root here means --help was asked for with no root (env_bootstrap.sh).
if [[ -n "$KANBAN_ROOT" && ! -d "$KANBAN_ROOT" ]]; then
    echo "ERROR: kanban root not found: $KANBAN_ROOT" >&2
    echo "Set PGAI_AGENT_KANBAN_ROOT_PATH or run from the kanban scripts/ directory." >&2
    exit 1
fi

# Declared flag vocabulary: all flags this command accepts.
OPERATOR_VALID_FLAGS=(file force help h)

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
# Value-taking: file.
# Boolean: force, help.
operator_args_argparse \
    --value-flags "file" \
    -- "$@"

# Emit error for value-taking flags given with no value.
if argparse_missing "file"; then
    echo "import-kanban-config.sh: error: --file requires a path argument" >&2
    exit 1
fi

# Handle --help / -h.
if argparse_has "help" || argparse_has "h"; then
    operator_args_render_help_for_flags "import-kanban-config.sh" \
        "Restore the kanban root configuration from an export archive." \
        OPERATOR_VALID_FLAGS
    exit 0
fi

# Reject unexpected positional arguments (hard-cut: no positional archive path).
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    echo "import-kanban-config.sh: error: unexpected positional argument: ${ARGPARSE_POSITIONAL[0]}" >&2
    echo "Usage: import-kanban-config.sh --file <archive> [--force] [--help]" >&2
    exit 1
fi

# Reject any flag not in the declared vocabulary.
operator_args_validate_known "import-kanban-config.sh" OPERATOR_VALID_FLAGS || exit 1

# ---------------------------------------------------------------------------
# Extract flag values
# ---------------------------------------------------------------------------
ARCHIVE_PATH=""
FORCE=false

if argparse_has "file";  then ARCHIVE_PATH="${ARGPARSE_FLAGS[file]}"; fi
if argparse_has "force"; then FORCE=true; fi

# ---------------------------------------------------------------------------
# Validate required --file argument
# ---------------------------------------------------------------------------
if [[ -z "$ARCHIVE_PATH" ]]; then
    echo "import-kanban-config.sh: error: --file is required" >&2
    echo "Usage: import-kanban-config.sh --file <archive> [--force] [--help]" >&2
    exit 1
fi

# Resolve to absolute path
if [[ "$ARCHIVE_PATH" != /* ]]; then
    ARCHIVE_PATH="$(pwd)/${ARCHIVE_PATH}"
fi

if [[ ! -f "$ARCHIVE_PATH" ]]; then
    echo "ERROR: archive not found: $ARCHIVE_PATH" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Build the temp staging directory and register trap for cleanup
# ---------------------------------------------------------------------------
# Under the framework temp root (pgai_temp_dir: PGAI_AGENT_KANBAN_TEMP_DIR,
# then kanban.cfg [paths], then the wrapper's own fallback).
TEMP_ROOT="$(pgai_temp_subdir import-kanban-config)"

WORK_DIR="$(mktemp -d "${TEMP_ROOT}/import-XXXXXX")"

# Clean up staging dir on exit (covers success, failure, and signals)
trap 'rm -rf "$WORK_DIR"' EXIT

STAGE_DIR="${WORK_DIR}/stage"
mkdir -p "$STAGE_DIR"

# ---------------------------------------------------------------------------
# Extract the archive into the staging directory
# ---------------------------------------------------------------------------
if ! tar xzf "$ARCHIVE_PATH" -C "$STAGE_DIR" 2>/dev/null; then
    echo "ERROR: failed to extract archive: $ARCHIVE_PATH" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Read and parse the MANIFEST
# ---------------------------------------------------------------------------
MANIFEST_FILE="${STAGE_DIR}/MANIFEST"
if [[ ! -f "$MANIFEST_FILE" ]]; then
    echo "ERROR: archive does not contain a MANIFEST file: $ARCHIVE_PATH" >&2
    exit 1
fi

# Extract kanban_version
ARCHIVE_KANBAN_VERSION=""
ARCHIVE_KANBAN_VERSION="$(grep '^kanban_version:' "$MANIFEST_FILE" | sed 's/^kanban_version:[[:space:]]*//' | tr -d '[:space:]')" || true

if [[ -z "$ARCHIVE_KANBAN_VERSION" ]]; then
    echo "ERROR: MANIFEST missing required field 'kanban_version'" >&2
    exit 1
fi

# Extract INCLUDED_FILES list (lines between INCLUDED_FILES: and the next section / end of file)
# The section is indented with two spaces per the MANIFEST schema.
INCLUDED_FILES=()
in_included=false
while IFS= read -r line; do
    if [[ "$line" == "INCLUDED_FILES:" ]]; then
        in_included=true
        continue
    fi
    if [[ "$in_included" == true ]]; then
        # A blank line or a new section header ends the list
        if [[ -z "$line" || "$line" =~ ^[A-Z_]+: ]]; then
            in_included=false
            continue
        fi
        # Strip leading whitespace and collect the filename
        fname="${line#  }"
        fname="${fname## }"
        fname="${fname%%[[:space:]]}"
        [[ -n "$fname" ]] && INCLUDED_FILES+=("$fname")
    fi
done < "$MANIFEST_FILE"

if [[ ${#INCLUDED_FILES[@]} -eq 0 ]]; then
    echo "ERROR: MANIFEST INCLUDED_FILES section is empty or missing" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Restore only the names the export writes
# ---------------------------------------------------------------------------
# export-kanban-config.sh bundles kanban.cfg, projects.cfg, shell-env,
# claude-env, pseudocron.cfg, pseudocron.env and active-provider, secrets
# with --include-secrets, and lists MANIFEST itself
# (which is never restored).  Every one is a bare name in the kanban root, so
# an entry with '/' -- a nested path, or one that climbs out through '..' and
# an archived symlink -- can only come from an archive the export did not
# write.
EXPORT_NAMES=(kanban.cfg projects.cfg shell-env claude-env pseudocron.cfg pseudocron.env active-provider secrets)
for fname in "${INCLUDED_FILES[@]}"; do
    _allowed=false
    for _name in "${EXPORT_NAMES[@]}" MANIFEST; do
        [[ "$fname" == "$_name" ]] && _allowed=true && break
    done
    [[ "$_allowed" == true ]] && continue
    # shellcheck source=lib/error_contract.sh
    source "${SCRIPT_DIR}/lib/error_contract.sh"
    # BLOCK-WORTHY: restoring a name outside the export set would create or
    # overwrite a file the config import does not own, inside the kanban root
    # or, through '..', outside it.  Nothing has been written yet.  The
    # refusal is root-level, so it records under no project.
    # CENSUS-ANCHOR: import-kanban-config-entry-not-exported-01
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "import-kanban-config.entry-not-exported" \
        "import-kanban-config.sh: MANIFEST entry '${fname}' is not a file export-kanban-config.sh writes (${EXPORT_NAMES[*]}); nothing was restored." \
        "tar -xzOf '${ARCHIVE_PATH}' MANIFEST"
    exit 1
done
unset _allowed _name

# ---------------------------------------------------------------------------
# Version mismatch warning (non-fatal)
# ---------------------------------------------------------------------------
INSTALLED_VERSION="unknown"
VERSION_FILE="${KANBAN_ROOT}/VERSION"
if [[ -f "$VERSION_FILE" ]]; then
    INSTALLED_VERSION="$(tr -d '[:space:]' < "$VERSION_FILE" 2>/dev/null)" || INSTALLED_VERSION="unknown"
    [[ -z "$INSTALLED_VERSION" ]] && INSTALLED_VERSION="unknown"
fi

if [[ "$ARCHIVE_KANBAN_VERSION" != "$INSTALLED_VERSION" ]]; then
    echo "WARN: version mismatch — archive was created with kanban ${ARCHIVE_KANBAN_VERSION}, installed version is ${INSTALLED_VERSION}" >&2
fi

# ---------------------------------------------------------------------------
# Build the list of files to restore (MANIFEST entries except MANIFEST itself)
# ---------------------------------------------------------------------------
RESTORE_FILES=()
for fname in "${INCLUDED_FILES[@]}"; do
    [[ "$fname" == "MANIFEST" ]] && continue
    # Only restore files that are actually present in the staged archive
    if [[ -f "${STAGE_DIR}/${fname}" ]]; then
        RESTORE_FILES+=("$fname")
    fi
done

if [[ ${#RESTORE_FILES[@]} -eq 0 ]]; then
    echo "INFO: archive contains no restorable config files (only MANIFEST)" >&2
    exit 0
fi

# ---------------------------------------------------------------------------
# shell-env names the exporting root. Rewrite each active assignment of
# PGAI_AGENT_KANBAN_ROOT_PATH (or the legacy KANBAN_ROOT) in the staged copy
# to export this root as its default, in install.sh's form, so a shell or
# cron job that sources it with no root exported acts on this root, not the
# old one. A file with no PGAI_AGENT_KANBAN_ROOT_PATH assignment gets one
# appended. Comment lines are left alone.
# ---------------------------------------------------------------------------
# _rewrite_shell_env_root <file> <root>: rewrites <file> in place, keeping its mode, and prints
# one "<name>: <old line>" line per assignment it replaced ("(none)" for an
# appended export).
_rewrite_shell_env_root() {
    local file="$1" root="$2" line name rewritten="${1}.rewrite" found=false
    local quoted="$root"
    quoted="${quoted//\\/\\\\}"
    quoted="${quoted//\"/\\\"}"
    quoted="${quoted//\$/\\\$}"
    quoted="${quoted//\`/\\\`}"
    local assign_re='^[[:space:]]*(export[[:space:]]+)?(PGAI_AGENT_KANBAN_ROOT_PATH|KANBAN_ROOT)='
    : > "$rewritten"
    while IFS= read -r line || [[ -n "$line" ]]; do
        # A KANBAN_ROOT alias of the canonical name (KANBAN_ROOT="$PGAI_...")
        # names no root of its own and is kept as it is.
        if [[ "$line" =~ $assign_re ]] \
            && ! [[ "${BASH_REMATCH[2]}" == KANBAN_ROOT && "$line" == *PGAI_AGENT_KANBAN_ROOT_PATH* ]]; then
            name="${BASH_REMATCH[2]}"
            printf '%s: %s\n' "$name" "$line"
            printf 'export %s="${%s:-%s}"\n' "$name" "$name" "$quoted" >> "$rewritten"
            [[ "$name" == PGAI_AGENT_KANBAN_ROOT_PATH ]] && found=true
        else
            printf '%s\n' "$line" >> "$rewritten"
        fi
    done < "$file"
    if [[ "$found" == false ]]; then
        printf 'PGAI_AGENT_KANBAN_ROOT_PATH: (none)\n'
        printf 'export PGAI_AGENT_KANBAN_ROOT_PATH="${PGAI_AGENT_KANBAN_ROOT_PATH:-%s}"\n' "$quoted" >> "$rewritten"
    fi
    # The rewritten copy keeps the archive's mode, so a private file stays private.
    chmod --reference="$file" -- "$rewritten"
    mv -f -- "$rewritten" "$file"
}

SHELL_ENV_ROOT_REWRITES=""
for fname in "${RESTORE_FILES[@]}"; do
    if [[ "$fname" == "shell-env" ]]; then
        IMPORT_ROOT_ABS="$(readlink -f "$KANBAN_ROOT" 2>/dev/null || printf '%s' "$KANBAN_ROOT")"
        SHELL_ENV_ROOT_REWRITES="$(_rewrite_shell_env_root "${STAGE_DIR}/shell-env" "$IMPORT_ROOT_ABS")"
    fi
done

# ---------------------------------------------------------------------------
# Per-file clobber guard
# Without --force: collect ALL conflicts first, then exit non-zero without
# writing anything.
# ---------------------------------------------------------------------------
CLOBBER_FILES=()
for fname in "${RESTORE_FILES[@]}"; do
    dest="${KANBAN_ROOT}/${fname}"
    if [[ -f "$dest" ]]; then
        CLOBBER_FILES+=("$fname")
    fi
done

if [[ ${#CLOBBER_FILES[@]} -gt 0 && "$FORCE" == false ]]; then
    echo "ERROR: the following files already exist in ${KANBAN_ROOT} and would be overwritten:" >&2
    for fname in "${CLOBBER_FILES[@]}"; do
        echo "  ${fname}" >&2
    done
    echo "" >&2
    echo "Run with --force to overwrite (existing files will be backed up first)." >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Restore files
# With --force: backup existing files before overwriting.
# ---------------------------------------------------------------------------
SHELL_ENV_WRITTEN=false

for fname in "${RESTORE_FILES[@]}"; do
    src="${STAGE_DIR}/${fname}"
    dest="${KANBAN_ROOT}/${fname}"

    # Backup existing file when --force is active
    if [[ -f "$dest" && "$FORCE" == true ]]; then
        backup="${dest}.bak-${START_TIMESTAMP}"
        cp "$dest" "$backup"
        echo "  backed up: ${fname} -> ${fname}.bak-${START_TIMESTAMP}"
    fi

    cp "$src" "$dest"
    echo "  restored: ${fname}"

    if [[ "$fname" == "shell-env" ]]; then
        SHELL_ENV_WRITTEN=true
    fi
done

# ---------------------------------------------------------------------------
# Shell-env re-source notice
# ---------------------------------------------------------------------------
if [[ "$SHELL_ENV_WRITTEN" == true ]]; then
    echo ""
    echo "NOTICE: shell-env was written to ${KANBAN_ROOT}/shell-env with its root default set to this root:"
    while IFS= read -r _rewrite; do
        [[ -n "$_rewrite" ]] || continue
        echo "    ${_rewrite%%: *} now defaults to ${IMPORT_ROOT_ABS} (archive line: ${_rewrite#*: })"
    done <<< "$SHELL_ENV_ROOT_REWRITES"
    echo "  To apply the new settings in your current shell, run:"
    echo "    source $(printf '%q' "${KANBAN_ROOT}/shell-env")"
    echo "  Or open a new shell for the changes to take effect automatically."
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
echo "Import complete."
echo "  archive:          ${ARCHIVE_PATH}"
echo "  kanban_version:   ${ARCHIVE_KANBAN_VERSION}"
echo "  restored files:   ${RESTORE_FILES[*]}"
