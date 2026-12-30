#!/usr/bin/env bash
# team/scripts/lib/wake_env_exec.sh
# Run one command in the environment a wake gives its provider CLI, or print
# named variables of that environment, or whether they are set.
#
# Usage:
#   wake_env_exec.sh --exec KANBAN_ROOT COMMAND [ARG ...]
#   wake_env_exec.sh --vars KANBAN_ROOT NAME [NAME ...]
#   wake_env_exec.sh --is-set KANBAN_ROOT NAME [NAME ...]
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
#           Callers ask only for names that carry no credential (PATH,
#           HOME, CODEX_HOME, the PGAI_<ROLE>_MODEL and PGAI_<ROLE>_EFFORT
#           overrides); this script prints nothing else from the
#           environment.
#   --is-set prints one NAME=yes line per NAME set to a non-empty value,
#           NAME=no otherwise, and never the value: the way to ask about a
#           variable that holds a credential (the key variable a key-based
#           Codex provider names).
#
# Used by pgai_agent_kanban.ops.provider_status, which asks each provider
# CLI for its version and login state through it, so provider-status.sh
# reports what a wake would see rather than what the operator's own shell
# sees. The commands that call a model outside a wake (scripts/po-agent.sh,
# scripts/project-summary.sh --llm, scripts/canary-subagent-prompt.sh) load
# the same environment in their own shell instead, by sourcing the same two
# libraries in the same order.
#
# Exit codes:
#   125  usage error, or the environment could not be loaded (a claude-env
#        or a secrets file with a syntax error: the refusal,
#        env_bootstrap.claude_env_syntax_error or wake_secrets.syntax_error,
#        is on stderr)
#   otherwise --exec returns COMMAND's status, and --vars and --is-set return 0

set -uo pipefail

_wee_lib="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

if [[ $# -lt 3 || ( "$1" != "--exec" && "$1" != "--vars" && "$1" != "--is-set" ) ]]; then
    echo "usage: wake_env_exec.sh --exec KANBAN_ROOT COMMAND [ARG ...] | --vars KANBAN_ROOT NAME [NAME ...]" \
        "| --is-set KANBAN_ROOT NAME [NAME ...]" >&2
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
    # Refusal class: BLOCK-WORTHY (docs/blocking-site-census.md) -- no kanban
    # root, or a claude-env with a syntax error, leaves no wake environment to
    # report; env_bootstrap.sh printed its refusal on stderr.
    # CENSUS-ANCHOR: wake-env-exec-env-01
    # shellcheck source=env_bootstrap.sh
    source "${_wee_lib}/env_bootstrap.sh" || exit 125
    # shellcheck source=ini_parser.sh
    source "${_wee_lib}/ini_parser.sh"
    # shellcheck source=wake_secrets.sh
    source "${_wee_lib}/wake_secrets.sh"
    set +u
    # Refusal class: BLOCK-WORTHY (docs/blocking-site-census.md) -- a probe
    # run on a half-applied secrets file would report an environment no wake
    # has; wake_secrets.syntax_error is already on stderr.
    # CENSUS-ANCHOR: wake-env-exec-secrets-syntax-01
    wake_secrets_source "${PGAI_AGENT_KANBAN_ROOT_PATH}" || exit 125
    set -u
} >&2

if [[ "${_wee_mode}" == "--vars" ]]; then
    for _wee_name in "${_wee_args[@]}"; do
        [[ "${_wee_name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        printf '%s=%s\n' "${_wee_name}" "${!_wee_name-}"
    done
    exit 0
fi

if [[ "${_wee_mode}" == "--is-set" ]]; then
    for _wee_name in "${_wee_args[@]}"; do
        [[ "${_wee_name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        if [[ -n "${!_wee_name-}" ]]; then
            printf '%s=yes\n' "${_wee_name}"
        else
            printf '%s=no\n' "${_wee_name}"
        fi
    done
    exit 0
fi

exec "${_wee_args[@]}"
