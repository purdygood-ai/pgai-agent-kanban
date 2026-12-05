#!/usr/bin/env bash
# team/scripts/lib/wake_env_exec.sh
# Run one command in the environment a wake gives its provider CLI, or print
# named variables of that environment.
#
# Usage:
#   wake_env_exec.sh --exec KANBAN_ROOT COMMAND [ARG ...]
#   wake_env_exec.sh --vars KANBAN_ROOT NAME [NAME ...]
#
# The environment is built the way a wake builds it, from the same code:
# lib/env_bootstrap.sh sources KANBAN_ROOT's shell-env and then its
# claude-env, and lib/wake_secrets.sh's wake_secrets_source pre-reads
# AI_AUTH_MODE and sources KANBAN_ROOT's secrets. Whatever those files
# print goes to stderr, so a command's stdout carries only its own output.
#
#   --exec  execs COMMAND with ARGs in that environment; the exit status is
#           the command's own (127 when it cannot be found).
#   --vars  prints one NAME=VALUE line per NAME, an unset name as NAME=.
#           Callers ask only for names that carry no credential (PATH, the
#           PGAI_<ROLE>_MODEL and PGAI_<ROLE>_EFFORT overrides); this
#           script prints nothing else from the environment.
#
# Used by pgai_agent_kanban.ops.provider_status, which asks each provider
# CLI for its version and login state through it, so provider-status.sh
# reports what a wake would see rather than what the operator's own shell
# sees.
#
# Exit codes:
#   125  usage error, or the environment could not be loaded (a claude-env
#        with a syntax error: env_bootstrap.sh's refusal is on stderr)
#   otherwise --exec returns COMMAND's status and --vars returns 0

set -uo pipefail

_wee_lib="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

if [[ $# -lt 3 || ( "$1" != "--exec" && "$1" != "--vars" ) ]]; then
    echo "usage: wake_env_exec.sh --exec KANBAN_ROOT COMMAND [ARG ...] | --vars KANBAN_ROOT NAME [NAME ...]" >&2
    exit 125
fi
_wee_mode="$1"
export PGAI_AGENT_KANBAN_ROOT_PATH="$2"
shift 2
_wee_args=("$@")
# env_bootstrap.sh reads the arguments it is sourced with (--kanban-root,
# --help); the command's own arguments are not for it.
set --

{
    # shellcheck source=env_bootstrap.sh
    source "${_wee_lib}/env_bootstrap.sh" || exit 125
    # shellcheck source=ini_parser.sh
    source "${_wee_lib}/ini_parser.sh"
    # shellcheck source=wake_secrets.sh
    source "${_wee_lib}/wake_secrets.sh"
    set +u
    wake_secrets_source "${PGAI_AGENT_KANBAN_ROOT_PATH}"
    set -u
} >&2

if [[ "${_wee_mode}" == "--vars" ]]; then
    for _wee_name in "${_wee_args[@]}"; do
        [[ "${_wee_name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        printf '%s=%s\n' "${_wee_name}" "${!_wee_name-}"
    done
    exit 0
fi

exec "${_wee_args[@]}"
