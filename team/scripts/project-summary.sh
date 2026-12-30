#!/usr/bin/env bash
# team/scripts/project-summary.sh
# Comprehensive historical audit report for a named project.
#
# Thin bash wrapper around team/pgai_agent_kanban/reports/project_summary.py.
# The wrapper itself answers -h/--help with this header (no kanban root
# needed) and parses --kanban-root; it resolves the kanban root, activates the
# venv when present, and passes every other argument to the Python module,
# which does the remaining argument parsing, data loading, and rendering.
#
# Usage:
#   project-summary.sh [options]
#
# Options:
#   --project <name>      Project to report on (required when multiple projects
#                         are registered; auto-detected when only one exists).
#   --project all         Report on every registered project plus aggregate totals.
#   --days N              Limit "recent" sections to the last N days.
#   --brief               Counts only — no per-item summaries.
#   --all                 Show all items in every section (override truncation).
#   --llm                 One model call per item for the summaries: the active
#                         provider's CLI ([providers] active) with the summary
#                         model, in the wake environment. Needs no key
#                         variable of its own.
#   --format text|md|json Output format (default: text).
#   --output FILE         Write to FILE instead of stdout.
#   --kanban-root <path>  Override PGAI_AGENT_KANBAN_ROOT_PATH.
#   -h, --help            Show this help and exit.
#
# Environment:
#   PGAI_AGENT_KANBAN_ROOT_PATH         Kanban root (when unset, read from this install's shell-env).
#
#   The root's shell-env and claude-env are sourced on every run
#   (lib/env_bootstrap.sh). With --llm the module then runs in the
#   environment a wake gives its provider CLI: AI_AUTH_MODE and the root's
#   secrets file are loaded by wake_secrets_source (lib/wake_secrets.sh, the
#   code lib/wake_env_exec.sh runs), whatever it prints going to stderr.
#   Without --llm no secrets file is read and no provider CLI is started.
#
# LLM mode (--llm):
#   kanban.cfg is loaded once (load_config). Each summary is one model call
#   of the active provider, built and run by the provider library
#   (lib/provider_claude.sh, lib/provider_codex.sh) as a wake turn is, with
#   no effort option, in a scratch folder of its own (lib/summary_model_call.sh,
#   started by the module once per item). The model is [models.<provider>]
#   summary, else that section's default, else none: no model option is
#   passed and the CLI chooses. The prompt carries the first 4000 characters
#   of the item. A call that fails, or does not answer within 60 seconds,
#   prints one WARNING naming the item, which keeps its offline one-liner;
#   the report is still printed and the exit status is the report's own.
#   With no CLI of the active provider on that PATH the run refuses before
#   reading any item (project_summary.provider_cli_missing).
#
# Exit codes:
#   0  Success.
#   1  Usage error or unrecoverable configuration failure, including a
#      claude-env with a bash syntax error
#      (env_bootstrap.claude_env_syntax_error) and, with --llm, a secrets
#      file with one (wake_secrets.syntax_error), a kanban.cfg load_config
#      refuses, or no CLI of the active provider
#      (project_summary.provider_cli_missing); each stops the run before
#      any model call.

set -euo pipefail

# -h/--help prints this header and exits 0 before anything needs a kanban
# root, so the usage is readable with PGAI_AGENT_KANBAN_ROOT_PATH unset.
# shellcheck source=lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/header_help.sh"
header_help_exit_if_requested "$(readlink -f "${BASH_SOURCE[0]}")" "$@"

ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

# ---------------------------------------------------------------------------
# Resolve script location and module path
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
TEAM_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${TEAM_DIR}/.." && pwd)"

# Source shared Python-helper resolver (the install's own copy only).
# The resolver lives in dashboard/lib/ relative to scripts/.
# shellcheck source=dashboard/lib/helper_resolver.sh
source "${SCRIPT_DIR}/dashboard/lib/helper_resolver.sh"

# ---------------------------------------------------------------------------
# Parse --kanban-root early (before delegating to Python)
# ---------------------------------------------------------------------------
KANBAN_ROOT_OVERRIDE=""
PASS_THROUGH_ARGS=()
_i=0
_args=("$@")
while [[ $_i -lt ${#_args[@]} ]]; do
    arg="${_args[$_i]}"
    if [[ "$arg" == "--kanban-root" ]]; then
        _i=$(( _i + 1 ))
        if [[ $_i -ge ${#_args[@]} ]]; then
            echo "ERROR: --kanban-root requires a path argument" >&2
            exit 1
        fi
        KANBAN_ROOT_OVERRIDE="${_args[$_i]}"
    else
        PASS_THROUGH_ARGS+=("$arg")
    fi
    _i=$(( _i + 1 ))
done

# ---------------------------------------------------------------------------
# Export kanban root for the Python module
# ---------------------------------------------------------------------------
_KANBAN_ROOT_RESOLVED="${KANBAN_ROOT_OVERRIDE:-${PGAI_AGENT_KANBAN_ROOT_PATH}}"
export PGAI_AGENT_KANBAN_ROOT_PATH="$_KANBAN_ROOT_RESOLVED"
unset _KANBAN_ROOT_RESOLVED

# ---------------------------------------------------------------------------
# With --llm: AI_AUTH_MODE and the secrets file, as a wake loads them
# ---------------------------------------------------------------------------
# env_bootstrap.sh above sourced shell-env and claude-env; wake_secrets_source
# (lib/wake_secrets.sh, the code lib/wake_env_exec.sh runs) adds AI_AUTH_MODE
# and the root's secrets file, so the model calls run in a wake's environment.
# --llm is looked for as the module reads its arguments: the word after
# --project, --days, --format or --output is that option's value. Without
# --llm nothing is loaded here and a broken secrets file stops nothing.
_PS_LLM=""
_ps_value_next=""
for arg in "${PASS_THROUGH_ARGS[@]+"${PASS_THROUGH_ARGS[@]}"}"; do
    if [[ -n "$_ps_value_next" ]]; then
        _ps_value_next=""
        continue
    fi
    case "$arg" in
        --project | --days | --format | --output) _ps_value_next=1 ;;
        --llm) _PS_LLM=1 ;;
    esac
done
unset _ps_value_next
if [[ -n "$_PS_LLM" ]]; then
    # shellcheck source=lib/ini_parser.sh
    source "${SCRIPT_DIR}/lib/ini_parser.sh"
    # shellcheck source=lib/wake_secrets.sh
    source "${SCRIPT_DIR}/lib/wake_secrets.sh"
    set +u  # operator files are not written for nounset
    if ! wake_secrets_source "$PGAI_AGENT_KANBAN_ROOT_PATH" >&2; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): model calls made on a
        # half-applied secrets file may bill a key the file meant to unset;
        # wake_secrets.syntax_error is already on stderr and no CLI started.
        # CENSUS-ANCHOR: project-summary-secrets-syntax-01
        exit 1
    fi
    set -u
    [[ -z "$WAKE_SECRETS_MODE_WARNING" ]] || echo "$WAKE_SECRETS_MODE_WARNING" >&2
    unset WAKE_SECRETS_MODE_WARNING

    # The active provider and the summary model, as a wake resolves them:
    # load_config checks kanban.cfg once for the whole run (with no kanban.cfg
    # the provider is claude and no model option is passed), and
    # config_summary_model reads [models.<provider>] summary, else default.
    # shellcheck source=lib/config_loader.sh
    source "${SCRIPT_DIR}/lib/config_loader.sh"
    _PS_PROVIDER="claude"
    if [[ -f "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg" ]]; then
        if ! load_config "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg" >&2; then
            # BLOCK-WORTHY (docs/blocking-site-census.md): calls made on a
            # kanban.cfg load_config refuses would run with settings no wake
            # has; its refusal is already on stderr and no CLI started.
            # CENSUS-ANCHOR: project-summary-config-01
            exit 1
        fi
        # shellcheck source=lib/active_provider.sh
        declare -F read_active_provider >/dev/null 2>&1 || source "${SCRIPT_DIR}/lib/active_provider.sh"
        _PS_PROVIDER="$(read_active_provider "$PGAI_AGENT_KANBAN_ROOT_PATH")"
    fi
    _PS_MODEL="$(config_summary_model)"
    # The provider library names the provider's CLI (PROVIDER_CLI); it reads
    # SCRIPT_DIR and AGENT from its caller. Each summary is one call of it,
    # made by lib/summary_model_call.sh, which the module starts per item.
    _PS_SCRIPT_DIR="$SCRIPT_DIR"
    SCRIPT_DIR="${_PS_SCRIPT_DIR}/lib"
    AGENT=summary
    # shellcheck source=lib/provider_claude.sh
    source "${SCRIPT_DIR}/provider_${_PS_PROVIDER}.sh"
    SCRIPT_DIR="$_PS_SCRIPT_DIR"
    if ! command -v "$PROVIDER_CLI" >/dev/null 2>&1; then
        # BLOCK-WORTHY (docs/blocking-site-census.md): with --llm and no CLI
        # of the active provider on the wake's PATH no summary can be made;
        # the run stops before any item is read rather than print a report
        # whose every summary is an error.
        pgai_emit_error_contract "project_summary.provider_cli_missing" \
            "project-summary.sh --llm: the active provider is ${_PS_PROVIDER} ([providers] active), and its CLI '${PROVIDER_CLI}' is not on the PATH a wake gets (shell-env, claude-env, secrets). No item was read." \
            "${PGAI_AGENT_KANBAN_ROOT_PATH}/scripts/provider-status.sh  # shows whether ${PROVIDER_CLI} is installed and on the wake's PATH; install it, or run the report without --llm, which needs no CLI"
        # CENSUS-ANCHOR: project-summary-provider-cli-01
        exit 1
    fi
    export PGAI_SUMMARY_CALL="${SCRIPT_DIR}/lib/summary_model_call.sh"
    export PGAI_SUMMARY_PROVIDER="$_PS_PROVIDER"
    export PGAI_SUMMARY_MODEL="${_PS_MODEL%%|*}"
    export PGAI_SUMMARY_MODEL_SOURCE="${_PS_MODEL#*|}"
    unset _PS_PROVIDER _PS_MODEL _PS_SCRIPT_DIR
fi
unset _PS_LLM

# ---------------------------------------------------------------------------
# Activate venv when available (mirrors the pattern used by other scripts)
# ---------------------------------------------------------------------------
VENV_ACTIVATE="${PGAI_AGENT_KANBAN_ROOT_PATH}/venv/bin/activate"
if [[ -f "$VENV_ACTIVATE" ]]; then
    # shellcheck source=/dev/null
    source "$VENV_ACTIVATE"
fi

# ---------------------------------------------------------------------------
# Locate the Python module in the install through the shared helper resolver.
# ---------------------------------------------------------------------------
# resolve_dashboard_helper finds $PGAI_AGENT_KANBAN_ROOT_PATH/pgai_agent_kanban/<rel>
# only; a dev tree is never searched. When the module is missing it prints one
# stderr line naming the missing install path, and this script exits 1.
MODULE_PATH="$(resolve_dashboard_helper \
    "$PGAI_AGENT_KANBAN_ROOT_PATH" \
    "reports/project_summary.py")"

if [[ -z "$MODULE_PATH" ]]; then
    exit 1
fi

# ---------------------------------------------------------------------------
# Delegate to Python
# ---------------------------------------------------------------------------
# PYTHONPATH must point at the parent of pgai_agent_kanban/ so the module's
# package imports (task_status) resolve.
PYTHONPATH="$(dirname "$(dirname "$(dirname "$MODULE_PATH")")")${PYTHONPATH:+:${PYTHONPATH}}" \
    exec python3 "$MODULE_PATH" "${PASS_THROUGH_ARGS[@]+"${PASS_THROUGH_ARGS[@]}"}"
