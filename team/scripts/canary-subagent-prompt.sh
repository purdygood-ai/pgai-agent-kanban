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
#   --kanban-root PATH   The kanban root whose logs/ receives the memo and
#                        whose shell-env, claude-env, kanban.cfg auth mode
#                        and secrets file are loaded (default
#                        $PGAI_AGENT_KANBAN_ROOT_PATH, else this script's
#                        own install root).
#   --timeout SECONDS    How long the model call may take (default 300).
#   -h, --help           Show this help and exit 0.
#
# WHAT IT RUNS:
#   First the environment a wake gives its provider CLI is loaded, by the
#   code lib/wake_env_exec.sh runs: the kanban root's shell-env, then its
#   claude-env (lib/env_bootstrap.sh), then AI_AUTH_MODE and the root's
#   secrets file (wake_secrets_source, lib/wake_secrets.sh: a set, non-empty
#   AI_AUTH_MODE is kept, else kanban.cfg [providers] ai_auth_mode, else
#   oauth, exported before secrets is sourced). The CLI calls below run in
#   that environment, so the model call has the credentials and settings
#   the wake's provider calls have, in either auth mode. Whatever secrets
#   prints goes to stderr; no value either file sets is printed, logged or
#   written. The Claude CLI is used whatever [providers] active says.
#   Then it runs claude --version, then one `claude -p` call with --session-id, the flag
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
#      the memo left as it was. "Could not run" is: no kanban root; a
#      claude-env or a secrets file under it with a bash syntax error (the
#      refusal, env_bootstrap.claude_env_syntax_error or
#      wake_secrets.syntax_error, is on stderr, and no CLI is started); no
#      claude on PATH; claude --version fails; the scratch folder cannot be
#      made; claude -p cannot start, runs past --timeout, or exits non-zero
#      other than by refusing the flag; or the CLI wrote no wrapper record
#      for the session id. A non-zero exit is reported with the CLI's own
#      reason: its standard output's last non-empty line, else its standard
#      error's. A CLI that is not logged in is named as such, with the
#      remedy: log in, or put the login in <kanban root>/secrets; with
#      ANTHROPIC_BASE_URL set and ANTHROPIC_AUTH_TOKEN empty (a private
#      model server with no token), set ANTHROPIC_AUTH_TOKEN there instead,
#      any value if the server asks for none.
#
# EXAMPLE:
#   bash scripts/canary-subagent-prompt.sh

set -euo pipefail

_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# shellcheck source=lib/header_help.sh
source "${_SCRIPT_DIR}/lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

# The wake environment: shell-env and claude-env (env_bootstrap.sh), then
# AI_AUTH_MODE and secrets (wake_secrets_source, which needs ini_parser.sh
# and the path_builtins.sh env_bootstrap.sh sourced). A refusal of either
# file means the canary could not run: exit 2, as for any other.
# BLOCK-WORTHY (docs/blocking-site-census.md): no kanban root, or a
# claude-env with a syntax error; env_bootstrap.sh printed its refusal.
# CENSUS-ANCHOR: canary-subagent-prompt-env-01
# shellcheck source=lib/env_bootstrap.sh
source "${_SCRIPT_DIR}/lib/env_bootstrap.sh" || exit 2
# shellcheck source=lib/ini_parser.sh
source "${_SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/wake_secrets.sh
source "${_SCRIPT_DIR}/lib/wake_secrets.sh"
set +u  # operator files are not written for nounset
if ! wake_secrets_source "${PGAI_AGENT_KANBAN_ROOT_PATH}" >&2; then
    # BLOCK-WORTHY (docs/blocking-site-census.md): a canary run on a
    # half-applied secrets file would judge a CLI in an environment no wake
    # has; wake_secrets.syntax_error is already on stderr and no CLI started.
    # CENSUS-ANCHOR: canary-subagent-prompt-secrets-syntax-01
    exit 2
fi
set -u
[[ -z "${WAKE_SECRETS_MODE_WARNING}" ]] || echo "${WAKE_SECRETS_MODE_WARNING}" >&2
unset WAKE_SECRETS_MODE_WARNING
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"

# Argument parsing, the run, the verdict and the memo are all the module's.
pp_run_ops pgai_agent_kanban.lib.subagent_prompt_canary "$@"
