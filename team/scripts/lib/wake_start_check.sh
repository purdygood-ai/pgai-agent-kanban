#!/usr/bin/env bash
# team/scripts/lib/wake_start_check.sh
# Ask whether a wake on a kanban root would refuse to start, without starting
# one: run the wake's own first checks and print the refusal they give.
#
# Usage:
#   wake_start_check.sh KANBAN_ROOT
#
# The checks are the wake bootstrap's (lib/wake_bootstrap.sh), from the same
# code and in its order: lib/env_bootstrap.sh sources KANBAN_ROOT's shell-env
# and then its claude-env; wake_secrets_source (lib/wake_secrets.sh) checks
# KANBAN_ROOT's secrets with `bash -n` and sources it; config_startup_prelude
# sources the operator's user config; load_config reads and checks
# KANBAN_ROOT/kanban.cfg. The accepted values are load_config's own.
#
# Run it with the caller's environment cleared down to HOME, PATH, USER and
# LOGNAME, as a scheduled wake starts: load_config takes a set variable over
# the kanban.cfg key, so a value exported in an operator's shell would hide
# the value a wake reads (pgai_agent_kanban.lib.wake_start_refusal does so).
#
# Read-only: before kanban.cfg is loaded, mkdir and chmod are made to do
# nothing, so load_config's temp-root step (pgai_temp_root_ensure, which
# makes a missing temp root and narrows its mode) changes nothing; and
# PGAI_PROJECT_NAME is unset, so a refusal is recorded in no project's
# refusal ledger. Nothing the sourced files print reaches
# stdout, and a file that fails `bash -n` is named by its path and line
# number only.
#
# Exit codes:
#   0    a wake would start: the environment loads and load_config accepts
#        kanban.cfg
#   3    load_config refused kanban.cfg: what it printed is on stdout -- any
#        warnings, then the refusal's error:, message: and remedy: lines, or
#        its one `ERROR: load_config: ...` line
#   125  the wake environment could not be built (no kanban root, or a
#        claude-env or secrets file with a syntax error): the refusal's
#        error:, message: and remedy: lines are the last lines on stderr
#   2    usage error

set -uo pipefail

if [[ $# -ne 1 || -z "${1:-}" ]]; then
    echo "usage: wake_start_check.sh KANBAN_ROOT" >&2
    exit 2
fi

_wsc_lib="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
export PGAI_AGENT_KANBAN_ROOT_PATH="$1"
unset PGAI_PROJECT_NAME
# env_bootstrap.sh reads the arguments it is sourced with; the root is not one.
set --

{
    # Refusal class: BLOCK-WORTHY (docs/blocking-site-census.md) -- every
    # wake stops here too; the refusal is on stderr for the caller to read.
    # CENSUS-ANCHOR: wake-start-check-env-01
    # shellcheck source=env_bootstrap.sh
    source "${_wsc_lib}/env_bootstrap.sh" || exit 125
    # shellcheck source=ini_parser.sh
    source "${_wsc_lib}/ini_parser.sh"
    # shellcheck source=wake_secrets.sh
    source "${_wsc_lib}/wake_secrets.sh"
    set +u
    unset PGAI_PROJECT_NAME
    # Refusal class: BLOCK-WORTHY (docs/blocking-site-census.md) -- the
    # wake's own refusal (wake-bootstrap-secrets-syntax-01), reported, not
    # acted on; wake_secrets.syntax_error is already on stderr.
    # CENSUS-ANCHOR: wake-start-check-secrets-syntax-01
    wake_secrets_source "${PGAI_AGENT_KANBAN_ROOT_PATH}" || exit 125
} >&2

# The check reads and changes nothing: from here on mkdir and chmod do
# nothing, so load_config's temp-root step (pgai_temp_root_ensure) neither
# makes a missing temp root nor narrows its mode.
mkdir() { :; }
chmod() { :; }

{
    # shellcheck source=config_loader.sh
    source "${_wsc_lib}/config_loader.sh"
    config_startup_prelude "${PGAI_AGENT_KANBAN_ROOT_PATH}"
} >/dev/null 2>&1
unset PGAI_PROJECT_NAME

_wsc_out="$(load_config "${PGAI_AGENT_KANBAN_ROOT_PATH}/kanban.cfg" 2>&1 >/dev/null)" && exit 0
printf '%s\n' "${_wsc_out}"
# Refusal class: BLOCK-WORTHY (docs/blocking-site-census.md) -- the wake's
# own refusal (wake-bootstrap-load-config-failure-01), reported, not acted
# on; what load_config printed is on stdout.
# CENSUS-ANCHOR: wake-start-check-load-config-01
exit 3
