#!/usr/bin/env bash
# canary-subagent-prompt.sh -- check, with one model call, whether the
# installed Claude CLI's hidden --append-subagent-system-prompt-file flag
# puts a file into a subagent's system prompt.
#
# Run it before setting kanban.cfg [providers] stack_in_system_prompt = true,
# and again after every `claude update`: the flag is hidden from
# `claude --help`, so only a run shows whether it still works.
#
# USAGE:
#   canary-subagent-prompt.sh [--kanban-root PATH] [--timeout SECONDS]
#
# OPTIONS:
#   --kanban-root PATH   The kanban root whose logs/ receives the memo,
#                        whose kanban.cfg names the auth mode and whose
#                        secrets file is loaded (default
#                        $PGAI_AGENT_KANBAN_ROOT_PATH, else this script's
#                        own install root).
#   --timeout SECONDS    How long the model call may take (default 300).
#   -h, --help           Show this help and exit 0.
#
# WHAT IT RUNS:
#   First AI_AUTH_MODE is resolved and exported in the order
#   lib/wake_bootstrap.sh uses before the wake's provider calls: a set,
#   non-empty AI_AUTH_MODE in the caller's environment is kept, else
#   kanban.cfg [providers] ai_auth_mode under the kanban root, else oauth.
#   When <kanban root>/secrets exists, it is then sourced by bash in that
#   environment and the CLI calls below run with it loaded, so the model
#   call has the credentials the wake's provider calls have, in either auth
#   mode. Without it they run in the caller's environment plus
#   AI_AUTH_MODE. No value from the file is printed, logged or written.
#   claude --version, then one `claude -p` call with --session-id, the flag
#   naming a scratch file that holds a nonce line, and an inline --agents
#   throwaway agent (pgai-stack-canary) asked to repeat that line from its
#   system prompt. Neither prompt carries the nonce. The scratch folder
#   (canary-subagent-prompt-* under the framework temp root) is removed when
#   the run ends. It then reads the session's wrapper record and its
#   subagents/agent-*.jsonl records with the session reader
#   (pgai_agent_kanban.lib.claude_session_usage), under
#   $CLAUDE_CONFIG_DIR/projects (default $HOME/.claude/projects).
#
# VERDICT:
#   PASS   the nonce is in the subagent's answer, the wrapper's only tool
#          call is its one subagent call (Agent or Task), and the subagent
#          made no tool call.
#   FAIL   the run completed and any of those does not hold, including a
#          CLI that refuses the flag as an unknown option and a wrapper
#          that started no subagent.
#
# OUTPUT:
#   "CLI version: <claude --version>", "Verdict: PASS|FAIL", each FAIL
#   reason, and "Memo: <path>". The memo <kanban root>/logs/canary-subagent-prompt.json
#   is replaced with one JSON object: cli_version, verdict, time (UTC,
#   YYYY-MM-DDThh:mm:ssZ), session_id and reasons.
#
# EXIT CODES:
#   0  PASS (memo written)
#   1  FAIL (memo written)
#   2  the canary could not run, or a usage error: one line on stderr and
#      the memo left as it was. "Could not run" is: <kanban root>/secrets
#      exists but sourcing it fails; no claude on PATH; claude --version
#      fails; the scratch folder cannot be made; claude -p cannot start,
#      runs past --timeout, or exits non-zero other than by refusing the
#      flag; or the CLI wrote no wrapper record for the session id. A
#      non-zero exit is reported with the CLI's own reason: its standard
#      output's last non-empty line, else its standard error's. A CLI that
#      is not logged in is named as such, with the remedy: log in, or put
#      the login in <kanban root>/secrets.
#
# EXAMPLE:
#   bash scripts/canary-subagent-prompt.sh

set -euo pipefail

_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# shellcheck source=lib/header_help.sh
source "${_SCRIPT_DIR}/lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

# shellcheck source=lib/env_bootstrap.sh
source "${_SCRIPT_DIR}/lib/env_bootstrap.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"

# Argument parsing, the run, the verdict and the memo are all the module's.
pp_run_ops pgai_agent_kanban.lib.subagent_prompt_canary "$@"
