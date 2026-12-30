#!/usr/bin/env bash
# team/scripts/lib/provider_codex_key.sh
#
# The advice of a failed Codex model check for a key-based setup. Sourced by
# provider_codex.sh (after pp_run_ops.sh), whose provider_model_preflight
# calls codex_key_provider_advice after a timeout, cli or provider FAIL;
# kept in its own file so the provider lib stays under the
# engine-decomposition line ceiling (team/scripts/lint_engine_size_dupe.py).
#
# A setup is key-based when the Codex configuration file a wake reads
# ($CODEX_HOME/config.toml, else ~/.codex/config.toml) selects a model
# provider whose env_key names the variable its API key is read from, as
# `pgai_agent_kanban.lib.codex_provider key-provider` (the one reader of
# that file) decides it. Such a setup has no codex login, so its advice
# names that variable and never `codex login` or `codex login status`.
#
#   codex_key_provider_advice <kind> <log_file>
#       Returns 1, doing nothing else, when the setup is not key-based (a
#       configuration file that is not valid TOML reads as not key-based,
#       the reader's one WARNING line going to <log_file>). Otherwise sets
#       PROVIDER_PREFLIGHT_KEY_VARIABLE to the variable, logs the one advice
#       line of <kind> -- timeout, cli or provider -- to <log_file> and sets
#       PROVIDER_PREFLIGHT_REMEDY to provider-status.sh (which shows whether
#       the variable is set, never its value) as a command runnable as
#       printed, with a comment naming the variable and the kanban root's
#       secrets and claude-env to set it in; for cli the comment also gives
#       the install command, since a CLI that is not installed fails the
#       same way. Returns 0. The variable's value is never read.
#
# Dependencies: pp_run_ops (pp_run_ops.sh); PROVIDER_CLI, AGENT, SCRIPT_DIR
# and KANBAN_ROOT (or PGAI_AGENT_KANBAN_ROOT_PATH, TEAM_ROOT) from the
# caller. No inline Python.

codex_key_provider_advice() {
    local kind="${1:-}" log_file="${2:-/dev/stderr}" cli="${PROVIDER_CLI:-codex}" var root files status advice remedy
    var="$(pp_run_ops pgai_agent_kanban.lib.codex_provider key-provider 2>>"$log_file")" || var=""
    [[ -n "$var" ]] || return 1
    root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-${TEAM_ROOT:-}}}"
    if [[ -n "$root" ]]; then
        files="${root}/secrets or ${root}/claude-env"
        status="$(printf '%q' "${root}/scripts/provider-status.sh")"
    else
        files="the kanban root's secrets or claude-env"
        status="$(printf '%q' "${SCRIPT_DIR%/*}/provider-status.sh")"
    fi
    case "$kind" in
        timeout)
            advice="check that '${cli} exec' runs non-interactively (network, and ${var}, the variable env_key of the Codex model provider names, set in ${files}), or raise [wake] model_preflight_timeout_seconds"
            remedy="${status}  # shows whether ${var} is set: set it in ${files} to a key the provider accepts, and check the network to the provider's server; the model config needs no change"
            ;;
        cli)
            advice="install the ${cli} CLI (npm install -g @openai/codex) if it is missing, or set ${var}, the variable env_key of the Codex model provider names, to a key the provider accepts in ${files}, then retry; the model config needs no change"
            remedy="${status}  # shows whether ${cli} is installed and ${var} is set: set it in ${files} to a key the provider accepts; when 'command -v ${cli}' prints nothing, install it first: npm install -g @openai/codex"
            ;;
        *)
            advice="check the network and that ${var}, the variable env_key of the Codex model provider names, holds a key the provider accepts (set it in ${files}), then retry; the model config needs no change"
            remedy="${status}  # shows whether ${var} is set: set it in ${files} to a key the provider accepts, and check the network to the provider's server; the model config needs no change"
            ;;
    esac
    PROVIDER_PREFLIGHT_KEY_VARIABLE="$var"
    PROVIDER_PREFLIGHT_REMEDY="$remedy"
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: ${advice}" | tee -a "$log_file"
    return 0
}
