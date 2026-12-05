#!/usr/bin/env bash
# team/scripts/lib/docker_use.sh
#
# The one path from kanban code to a container engine, and the log that
# records who used it.
#
# Every kanban-originated container-engine command (docker or podman)
# runs through pgai_docker, and every container-tier run is bracketed by a
# docker-use session. Both append to one append-only log,
# $PGAI_AGENT_KANBAN_ROOT_PATH/logs/docker-use.log, so the log shows who
# reached for a container engine -- operator or agent -- not only who ran
# one. team/scripts/lint_docker_helper_path.py checks that no script calls
# an engine directly outside this file.
#
# Log line format (one event per line, UTC timestamp first):
#   <ts> <EVENT> actor=<actor> task=<task-id|-> script=<name> images=<a,b|-> [key=value ...]
#
#   EVENT    START    a container-tier run (or a standalone engine
#                     command) began
#            FINISH   it ended; adds duration=<N>s exit=<code>
#            SKIPPED  a container-tier harness was called without operator
#                     authorization and did nothing
#            REFUSED  a harness refused before building (e.g. an image
#                     name neither declared nor a docker/<flavor>/
#                     Dockerfile); adds reason=
#   actor    "operator" for a call from outside any agent wake; the agent
#            role (PGAI_AGENT_ROLE, e.g. "coder") inside one, or "agent"
#            when the role is not known
#   task     PGAI_TASK_ID inside a wake, else "-"
#
# Enforcement class: non-blocking. A log directory that is missing is
# created; one that cannot be created or written -- or no log at all,
# because PGAI_AGENT_KANBAN_ROOT_PATH is unset and no default path is
# assumed -- produces one narrated warning on stderr per process and the
# caller carries on exactly as it would have -- a log failure never changes
# an exit code.
#
# Public API
# ----------
#   docker_use_log_path
#       Echoes the log's absolute path, under PGAI_AGENT_KANBAN_ROOT_PATH.
#       With that unset it prints nothing on stdout, names the variable on
#       stderr and returns 1.
#
#   docker_use_record <event> <script-name> <images> [key=value ...]
#       Appends one event line. Always returns 0.
#
#   docker_use_root_hint
#       Echoes the fix for an unset kanban root, for a warning line. From an
#       install it names that install's root ("export
#       PGAI_AGENT_KANBAN_ROOT_PATH=<this install>"); from a checkout, whose
#       team/ folder is not a kanban root, it says no kanban root is set
#       and names the variable and --kanban-root with a placeholder path.
#       The install-or-checkout test is script_dir_is_checkout
#       (dev_tree.sh), the one the entry scripts use.
#
#   docker_use_session_begin <script-name> <images>
#       Records START and arranges for FINISH (duration, exit code) to be
#       recorded when the calling script exits, chaining any EXIT trap the
#       script already set. A nested run (a harness started by another
#       harness that already opened a session) records nothing of its
#       own: the outer session covers it. Call it once, after the run is
#       authorized and its images are selected, before the first engine
#       command.
#
#   pgai_docker <engine> <subcommand> [args...]
#       Runs "<engine> <subcommand> [args...]" and returns its exit status.
#       Inside a docker-use session it only runs the command. Outside one,
#       a state-changing command (build, run, pull, create, rm, ...) is
#       recorded as its own START/FINISH pair; read-only probes (info,
#       version, ps, images, inspect, "compose ps") are not recorded.
#
#   docker_use_last_line
#       Echoes the log's last line, or nothing when there is no log.

[[ -n "${_PGAI_DOCKER_USE_SH_LOADED:-}" ]] && return 0
_PGAI_DOCKER_USE_SH_LOADED=1

# This file's directory, as an absolute path resolved once at load: no
# function depends on the caller's current directory or on whether this
# file was named by a relative path. The path helpers (path_builtins.sh)
# are found from BASH_SOURCE[0] by parameter expansion, since they are not
# defined yet.
_DOCKER_USE_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_DOCKER_USE_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _DOCKER_USE_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_DOCKER_USE_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _DOCKER_USE_LIB_DIR "${BASH_SOURCE[0]}" 2>/dev/null || _DOCKER_USE_LIB_DIR=""

_DOCKER_USE_WARNED=0

docker_use_root_hint() {
    if ! declare -F script_dir_is_checkout >/dev/null 2>&1 && [[ -n "${_DOCKER_USE_LIB_DIR}" ]]; then
        # shellcheck source=dev_tree.sh
        source "${_DOCKER_USE_LIB_DIR}/dev_tree.sh" 2>/dev/null || true
    fi
    if [[ -n "${_DOCKER_USE_LIB_DIR}" ]] && declare -F script_dir_is_checkout >/dev/null 2>&1 \
        && ! script_dir_is_checkout "${_DOCKER_USE_LIB_DIR%/lib}"; then
        printf 'export PGAI_AGENT_KANBAN_ROOT_PATH=%q' "${_DOCKER_USE_LIB_DIR%/scripts/lib}"
        return 0
    fi
    printf 'no kanban root is set, and this script runs from a checkout, which is not one; export PGAI_AGENT_KANBAN_ROOT_PATH=/path/to/kanban-root or pass --kanban-root /path/to/kanban-root'
}

docker_use_log_path() {
    if [[ -z "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" ]]; then
        printf 'docker-use log: PGAI_AGENT_KANBAN_ROOT_PATH is unset, so there is no kanban root to log under; %s\n' \
            "$(docker_use_root_hint)" >&2
        return 1
    fi
    printf '%s/logs/docker-use.log\n' "${PGAI_AGENT_KANBAN_ROOT_PATH}"
}

_docker_use_actor() {
    if [[ "${PGAI_AGENT_WAKE_ACTIVE:-0}" == "1" || -n "${PGAI_AGENT_ROLE:-}" ]]; then
        printf '%s\n' "${PGAI_AGENT_ROLE:-agent}"
    else
        printf 'operator\n'
    fi
}

docker_use_record() {
    local event="${1:-}" script_name="${2:--}" images="${3:--}"
    shift 3 2>/dev/null || shift $#
    [[ -z "$images" ]] && images="-"
    local log_path log_dir line
    # CONVERT: no kanban root means no log to append to; one warning per
    # process names the variable, and the caller's outcome is unchanged.
    if ! log_path="$(docker_use_log_path 2>/dev/null)"; then
        if [[ "${_DOCKER_USE_WARNED}" -eq 0 ]]; then
            _DOCKER_USE_WARNED=1
            printf 'docker-use log: WARNING: PGAI_AGENT_KANBAN_ROOT_PATH is unset, so this run continues without a docker-use record. Fix: %s\n' \
                "$(docker_use_root_hint)" >&2
        fi
        return 0
    fi
    log_dir="$(dirname "$log_path")"
    line="$(date -u +%Y-%m-%dT%H:%M:%SZ) ${event} actor=$(_docker_use_actor) task=${PGAI_TASK_ID:--} script=${script_name} images=${images}"
    if [[ $# -gt 0 ]]; then
        line="${line} $*"
    fi
    if { mkdir -p "$log_dir" && printf '%s\n' "$line" >> "$log_path"; } 2>/dev/null; then
        return 0
    fi
    if [[ "${_DOCKER_USE_WARNED}" -eq 0 ]]; then
        _DOCKER_USE_WARNED=1
        printf 'docker-use log: WARNING: cannot append to %s (directory missing or not writable); this run continues without a docker-use record. Fix: mkdir -p %q && chmod u+w %q\n' \
            "$log_path" "$log_dir" "$log_dir" >&2
    fi
    return 0
}

_docker_use_on_exit() {
    local rc=$?
    local -
    set +e
    if [[ -n "${_DOCKER_USE_SESSION_SCRIPT:-}" ]]; then
        local duration=$(( $(date +%s) - ${_DOCKER_USE_SESSION_START:-$(date +%s)} ))
        docker_use_record FINISH "${_DOCKER_USE_SESSION_SCRIPT}" "${_DOCKER_USE_SESSION_IMAGES:--}" \
            "duration=${duration}s" "exit=${rc}"
        _DOCKER_USE_SESSION_SCRIPT=""
    fi
    return "$rc"
}

docker_use_session_begin() {
    local script_name="${1:?docker_use_session_begin: script name required}"
    local images="${2:--}"
    [[ -z "$images" ]] && images="-"
    if [[ -n "${PGAI_DOCKER_USE_SESSION:-}" ]]; then
        return 0
    fi
    export PGAI_DOCKER_USE_SESSION="${script_name}:$$"
    _DOCKER_USE_SESSION_SCRIPT="$script_name"
    _DOCKER_USE_SESSION_IMAGES="$images"
    _DOCKER_USE_SESSION_START="$(date +%s)"
    docker_use_record START "$script_name" "$images"

    # Chained after the caller's own EXIT trap, which still runs.
    if ! declare -F exit_trap_add >/dev/null 2>&1; then
        # shellcheck source=scripts/lib/exit_trap.sh
        source "${_DOCKER_USE_LIB_DIR}/exit_trap.sh"
    fi
    exit_trap_add _docker_use_on_exit
    return 0
}

_docker_use_read_only() {
    case "${1:-}" in
        info|version|ps|images|inspect|events|logs|stats|top) return 0 ;;
        compose) [[ "${2:-}" == "ps" || "${2:-}" == "ls" || "${2:-}" == "version" ]] && return 0 ;;
        image|container) [[ "${2:-}" == "ls" || "${2:-}" == "list" || "${2:-}" == "inspect" ]] && return 0 ;;
    esac
    return 1
}

pgai_docker() {
    local engine="${1:?pgai_docker: engine required (docker, podman, or a configured binary)}"
    shift
    if [[ -n "${PGAI_DOCKER_USE_SESSION:-}" ]] || _docker_use_read_only "$@"; then
        "$engine" "$@"
        return $?
    fi
    local caller start rc
    caller="$(basename "${BASH_SOURCE[1]:-${0}}")"
    start="$(date +%s)"
    docker_use_record START "$caller" "-" "command=$(basename "$engine")_${1:-}"
    # The && / || form keeps a caller's `set -e` from ending the script
    # before the FINISH record is written; the status is returned as-is.
    "$engine" "$@" && rc=0 || rc=$?
    docker_use_record FINISH "$caller" "-" "command=$(basename "$engine")_${1:-}" \
        "duration=$(( $(date +%s) - start ))s" "exit=${rc}"
    return "$rc"
}

docker_use_last_line() {
    local log_path
    log_path="$(docker_use_log_path 2>/dev/null)" || return 0
    [[ -r "$log_path" ]] || return 0
    tail -n 1 "$log_path" 2>/dev/null || true
}
