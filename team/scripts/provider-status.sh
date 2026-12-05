#!/usr/bin/env bash
# team/scripts/provider-status.sh
# Read-only operator verb: show, per agent provider, whether a wake can use
# it -- its CLI and version, whether it is logged in and how, the model and
# effort a dispatch would use, and the agent sessions of it running now.
#
# Usage:
#   provider-status.sh [--json]
#   provider-status.sh --help
#
# One block per provider named in kanban.cfg [providers] available, the
# active one ([providers] active) marked:
#
#   tool      the CLI's path on the PATH a wake has, or "not installed";
#             "(not on the scheduler's PATH)" after it when the PATH the
#             scheduled wakes run with -- the crontab job line's PATH= with
#             shell-env sourced over it, or the bundled scheduler's
#             environment -- lacks it, followed by a remedy line: the
#             export PATH line to add to shell-env
#   version   the version number its --version prints
#   login     logged in / not logged in / unknown, and the method, asked
#             through the tool's own status command (claude auth status,
#             codex login status)
#   model     the model each role's dispatch would run on: [models.<provider>]
#             default, and each role whose key (or exported
#             PGAI_<ROLE>_MODEL) differs from it
#   effort    [providers] llm_effort, or the provider's default, and each
#             role an exported PGAI_<ROLE>_EFFORT changes
#   sessions  how many agent sessions of the provider run now, with role
#             and task ID: the liveness records under
#             $PGAI_AGENT_KANBAN_ROOT_PATH/locks/task-liveness/ (the source
#             container-status.sh reads) whose process runs on this host
#
# Every question goes to the tool in the environment a wake gives it: the
# root's shell-env, claude-env and secrets are loaded first, by the code the
# wake itself uses (lib/wake_env_exec.sh), so a token kept in secrets counts
# here as it does for a dispatch. Only the login state and method are
# printed -- never an account name, an email address, or any part of a key
# or token. No model is called; nothing is written.
#
# When the scheduler's PATH cannot be read (no crontab job runs this root's
# scripts and no bundled scheduler is configured), a warning line says so
# and each tool is judged on the caller's PATH alone.
#
# --json prints the same report as one JSON object; each provider's
# scheduler_path field carries the scheduler fact (found, source, remedy).
#
# Rendering is pgai_agent_kanban.ops.provider_status's provider_status,
# reached through pp_run_ops; any other surface calls that function and
# gets the same fields: GET /providers returns the --json object, and
# why.sh --details prints one line per provider from it.
#
# Environment:
#   PGAI_PROVIDER_TOOL_PATH   set and not blank: look the provider CLIs up on
#                             this colon-separated path instead of the wake
#                             environment's PATH (a tool found there still
#                             runs in the wake's environment). The test suite
#                             points it at stubs or an empty directory.
#   PGAI_CRONTAB_CMD          the crontab command the scheduler's PATH is read
#                             through ("<cmd> -l"); default crontab.
#
# Exit codes:
#   0   the active provider is ready: installed, logged in, and on the
#       scheduler's PATH (when that PATH can be read)
#   3   it is not: not installed, not logged in, its login unknown, or its
#       tool not on the scheduler's PATH
#   2   usage error (an unknown argument)

set -euo pipefail
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

_PS_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_PS_LIB_DIR="${_PS_SCRIPT_DIR}/lib"

# shellcheck source=lib/operator_args.sh
source "${_PS_LIB_DIR}/operator_args.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_PS_LIB_DIR}/pp_run_ops.sh"

# Declared flag vocabulary: drives --help and the unknown-argument check.
OPERATOR_VALID_FLAGS=(json help)

declare -A OPERATOR_FLAG_HELP=(
    [json]="  --json             Print the report as one JSON object"
)

operator_args_parse "$@"

if argparse_has help; then
    operator_args_render_help_for_flags "provider-status.sh" \
        "Show each agent provider as a wake sees it: CLI and version, login state and method, model and effort, running sessions." \
        OPERATOR_VALID_FLAGS \
        "" \
        "One block per provider in kanban.cfg [providers] available, the active one marked." \
        "The tools are asked in the environment a wake has (shell-env, claude-env and secrets" \
        "loaded first) through their own status commands: claude auth status, codex login" \
        "status. Only the login state and method are printed, never an account, email address" \
        "or credential. Sessions are the liveness records whose process runs on this host." \
        "A tool missing from the PATH the scheduled wakes run with (the crontab job line's PATH=" \
        "with shell-env sourced over it, or the bundled scheduler's environment) is marked" \
        "\"(not on the scheduler's PATH)\" with the shell-env export PATH line that fixes it." \
        "No model is called; nothing is written." \
        "" \
        "Examples:" \
        "  provider-status.sh" \
        "  provider-status.sh --json" \
        "" \
        "Exit codes:" \
        "  0  the active provider is installed, logged in and on the scheduler's PATH" \
        "  3  it is not (not installed, not logged in, login unknown, or not on the scheduler's PATH)" \
        "  2  usage error"
    exit 0
fi

operator_args_validate_known "provider-status.sh" OPERATOR_VALID_FLAGS || exit 2
if [[ "${#ARGPARSE_POSITIONAL[@]}" -gt 0 ]]; then
    printf 'provider-status.sh: unknown argument: %s\n' "${ARGPARSE_POSITIONAL[0]}" >&2
    exit 2
fi

_ps_args=(--kanban-root "${PGAI_AGENT_KANBAN_ROOT_PATH}")
argparse_has json && _ps_args+=(--json)

_ps_rc=0
pp_run_ops pgai_agent_kanban.ops.provider_status provider_status "${_ps_args[@]}" || _ps_rc=$?
exit "${_ps_rc}"
