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
#             "unknown (the wake environment could not be loaded)" when
#             shell-env, claude-env or secrets could not be loaded, so the
#             tool was not looked for (its login then reads unknown);
#             "(not on the scheduler's PATH)" after it when the PATH the
#             scheduled wakes run with -- the crontab job line's PATH= with
#             shell-env sourced over it, or the bundled scheduler's
#             environment -- lacks it, followed by a remedy line: the
#             export PATH line to add to shell-env
#   version   the version number its --version prints
#   login     logged in / not logged in / unknown, and the method, asked
#             through the tool's own status command (claude auth status,
#             codex login status); for a key-based Codex provider -- the
#             Codex configuration file a wake reads ($CODEX_HOME/config.toml,
#             else ~/.codex/config.toml) has a model_provider naming a
#             [model_providers.<id>] table with an env_key -- "key provider
#             (<VARIABLE> set)", or the variable and the root's secrets and
#             claude-env to export it in when it is unset or empty; codex
#             login status is then not asked (--json state: key-provider).
#             A configuration file that is not valid TOML leaves the login
#             check as it is and adds one warning naming the file
#   paused    only while the provider's usage-limit pause is in force
#             (provider-pause/<provider>.pause, read and left in place):
#             "at its usage limit until <resumes_at> (<signature>);
#             dispatch resumes by itself then"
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
# or token; of a key-based provider's key variable only whether it is set is
# asked, never its value. No model is called, no server is contacted (a
# ready key-based provider is configured, not proven to answer), and
# nothing is written. When that environment cannot be loaded -- a syntax
# error in claude-env or secrets, or lib/wake_env_exec.sh not finishing in
# time -- one "warning:" line says why: for a refusal its error key, message
# and remedy, never a line of the file.
#
# After the provider blocks, one "scheduler:" line states which scheduler
# drives the root -- crontab, bundled scheduler, or none configured -- and,
# for the bundled scheduler, "running (pid N)" or "not running", with the
# age of the last "fired" line in logs/pseudocron.log when there is one.
# When the scheduler's PATH cannot be read because no scheduler is set up,
# the bundled scheduler is not running and pseudocron.env sets no PATH, or
# the bundled scheduler is running (its lock held) in a process whose
# environment this host cannot read and pseudocron.env sets no PATH, a
# "note:" line says each tool is judged on the caller's PATH alone; only a
# PATH that cannot be read for a fault (shell-env failing to apply) is a
# "warning:" line.
#
# --json prints the same report as one JSON object; each provider's
# tool_state field is found, missing or unknown (installed is true for
# found alone), its paused_until field carries the pause's resumes_at (null with no pause in
# force), its scheduler_path field the scheduler fact (found, source, remedy),
# and the top-level scheduler object the root's scheduler state (kind,
# running, pid, last_fired_at, last_fired_age_seconds, path_read, reason).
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
#   0   the active provider is ready: installed, logged in (a key-based
#       Codex provider: its key variable set and non-empty), on the
#       scheduler's PATH (when that PATH can be read), and not paused
#   3   it is not: not installed, its tool unknown (the wake environment
#       could not be loaded), not logged in, its login unknown, its key
#       variable unset or empty, its tool not on the scheduler's PATH, or
#       paused at its usage limit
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
        "A key-based Codex provider -- the Codex config.toml a wake reads (\$CODEX_HOME, else" \
        "~/.codex) has a model_provider naming a [model_providers.<id>] table with an env_key --" \
        "has no Codex login: its login reads \"key provider (<VARIABLE> set)\" (--json state" \
        "key-provider) and it is ready when that variable is set and non-empty in the wake" \
        "environment; unset or empty, the line names it and the secrets and claude-env files to" \
        "export it in. Its value is never printed. A config.toml that is not valid TOML leaves" \
        "the codex login check as it is and adds one warning naming the file." \
        "A tool missing from the PATH the scheduled wakes run with (the crontab job line's PATH=" \
        "with shell-env sourced over it, or the bundled scheduler's environment) is marked" \
        "\"(not on the scheduler's PATH)\" with the shell-env export PATH line that fixes it." \
        "A scheduler: line states which scheduler drives the root (crontab, bundled scheduler" \
        "or none configured) and whether the bundled scheduler runs, with its last fired age." \
        "A provider whose usage-limit pause is in force gets a paused: line naming the time" \
        "dispatch resumes (--json: paused_until); the pause marker is read, never changed." \
        "When shell-env, claude-env or secrets cannot be loaded, each tool reads \"unknown (the" \
        "wake environment could not be loaded)\" and its login unknown (--json tool_state" \
        "unknown), with one warning: line naming why and, for a refusal, its remedy." \
        "No model is called, no server is contacted; nothing is written." \
        "" \
        "Examples:" \
        "  provider-status.sh" \
        "  provider-status.sh --json" \
        "" \
        "Exit codes:" \
        "  0  the active provider is installed, logged in (key-based: its key variable set), on" \
        "     the scheduler's PATH and not paused" \
        "  3  it is not (not installed, tool unknown because the wake environment could not be" \
        "     loaded, not logged in, login unknown, key variable unset or empty, not on the" \
        "     scheduler's PATH, or paused at its usage limit)" \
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
