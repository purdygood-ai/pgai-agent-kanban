#!/usr/bin/env bash
# team/scripts/lib/active_provider.sh
# Active-provider read helper for the pgai-agent-kanban framework.
#
# Source this file to get read_active_provider in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/active_provider.sh"
#
# The active provider is read from kanban.cfg [providers] active.
#
# Valid values: claude, codex -- the providers with a wake script,
# wake/<provider>.sh, for wake-batch.sh to dispatch to.
# Case-insensitive input; canonicalized to lowercase on output.
# Surrounding whitespace (spaces, tabs, newlines) is stripped before
# canonicalization and comparison.
#
# Default behaviour
# -----------------
# When kanban.cfg is missing, [providers] active is unset, or the value is
# unrecognized, read_active_provider returns 'claude' and logs a warning to
# stderr. It never exits non-zero; callers can always count on receiving a
# valid provider name.
#
# Performance
# -----------
# The function reads kanban.cfg through one ini_parser.sh load scope: one
# awk for the file, none when the caller already holds a scope on it, and
# no other program. Every wake firing on the inactive provider pays this
# once and then fast-exits.
#
# Functions
# ---------
#   read_active_provider <kanban_root>
#       Echo the active provider name (claude|codex).
#       kanban_root: path to the kanban root directory (required).
#   active_provider_scope_open <kanban_root>
#       Open an ini_parser.sh load scope on <kanban_root>/kanban.cfg, the
#       path read_active_provider reads, sourcing ini_parser.sh first when
#       its scope is not defined yet. A caller that reads kanban.cfg several
#       times opens it once around those reads, so read_active_provider and
#       every later scope on the same path answer from one read of the file.
#       Pair it with ini_scope_close "<kanban_root>/kanban.cfg". Prints
#       nothing; status 0 (no ini_parser.sh: no scope, reads go to the file).

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet; bash has just opened this file by that path, so a relative one still
# resolves.
_ACTIVE_PROVIDER_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_ACTIVE_PROVIDER_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _ACTIVE_PROVIDER_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_ACTIVE_PROVIDER_LIB_DIR}/path_builtins.sh"

# This file's directory, as an absolute path resolved once at load (empty
# when it cannot be entered): no function depends on the caller's current
# directory or on whether this file was named by a relative path.
path_abs_dir_into _ACTIVE_PROVIDER_LIB_DIR "${BASH_SOURCE[0]}" 2>/dev/null || _ACTIVE_PROVIDER_LIB_DIR=""

# ---------------------------------------------------------------------------
# read_active_provider <kanban_root>
# Echo the active provider: 'claude' | 'codex'.
# Defaults to 'claude' with a warning logged to stderr when kanban.cfg is
# missing or [providers] active is unset/invalid.
# ---------------------------------------------------------------------------
read_active_provider() {
    local kanban_root="${1:-}"
    if [[ -z "$kanban_root" ]]; then
        echo "active_provider.sh: read_active_provider: kanban_root argument is required" >&2
        echo "claude"
        return 0
    fi

    local cfg="${kanban_root}/kanban.cfg"
    if [[ ! -f "$cfg" ]]; then
        echo "active_provider.sh: kanban.cfg not found at '${cfg}'; defaulting to 'claude'" >&2
        echo "claude"
        return 0
    fi

    # Source ini_parser.sh if its load scope and read_ini_into aren't already
    # defined (defensive — most callers already have it sourced via
    # project_paths.sh).
    if ! command -v read_ini_into >/dev/null 2>&1 || ! command -v ini_scope_open >/dev/null 2>&1; then
        local ini_parser
        ini_parser="${_ACTIVE_PROVIDER_LIB_DIR}/ini_parser.sh"
        if [[ -f "$ini_parser" ]]; then
            # shellcheck source=/dev/null
            source "$ini_parser"
        else
            echo "active_provider.sh: ini_parser.sh not found at '${ini_parser}'; defaulting to 'claude'" >&2
            echo "claude"
            return 0
        fi
    fi

    # One load scope on kanban.cfg for this read: one awk for the file, or
    # none when the caller already holds a scope on it. An unreadable file
    # reads as empty, read_ini's own message on stderr.
    local raw
    ini_scope_open "$cfg"
    read_ini_into raw "$cfg" providers active "" || raw=""
    ini_scope_close "$cfg"
    # Drop every ASCII whitespace character (space, tab, newline, vertical
    # tab, form feed, carriage return), then lowercase the ASCII letters --
    # byte by byte under the C locale, so a value holding other characters
    # is named in the warning below with those characters as written.
    local value LC_ALL=C
    ascii_lower_into value "${raw//[$' \t\n\v\f\r']/}"

    case "$value" in
        claude|codex)
            echo "$value"
            ;;
        "")
            echo "active_provider.sh: kanban.cfg [providers] active is unset or empty; defaulting to 'claude'" >&2
            echo "claude"
            ;;
        *)
            echo "active_provider.sh: unrecognized provider '${value}' in kanban.cfg [providers] active; valid values: claude codex; defaulting to 'claude'" >&2
            echo "claude"
            ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# active_provider_scope_open <kanban_root>
# Open a load scope on <kanban_root>/kanban.cfg (see the header).
# ---------------------------------------------------------------------------
active_provider_scope_open() {
    local kanban_root="${1:-}"
    [[ -n "$kanban_root" ]] || return 0
    if ! command -v ini_scope_open >/dev/null 2>&1; then
        [[ -f "${_ACTIVE_PROVIDER_LIB_DIR}/ini_parser.sh" ]] || return 0
        # shellcheck source=ini_parser.sh
        source "${_ACTIVE_PROVIDER_LIB_DIR}/ini_parser.sh"
    fi
    ini_scope_open "${kanban_root}/kanban.cfg"
    return 0
}
