#!/usr/bin/env bash
# team/scripts/lib/provider_claude_login.sh
#
# The Claude CLI's login state, asked before a wake dispatches. Sourced by
# provider_claude.sh (after pp_run_ops.sh), whose provider_model_preflight
# calls claude_preflight_login; kept in its own file so the provider lib
# stays under the engine-decomposition line ceiling
# (team/scripts/lint_engine_size_dupe.py).
#
#   claude_login_state
#       Prints the claude CLI's login state -- logged-in, logged-out,
#       unknown or not-installed -- asked in this process's environment (a
#       wake's) through the one shared reader,
#       `pgai_agent_kanban.ops.provider_status login-state`: the
#       `claude auth status --json` question provider-status.sh asks, read
#       by the same function. Local and cheap: no model is called. Prints
#       unknown when the reader cannot be run or prints anything else.
#
#   claude_preflight_login <log_file> <installed_version>
#       Returns 1 when the CLI reports itself logged out: a logged-out CLI
#       fails every dispatch at once, so the wake dispatches nothing. Sets
#       PROVIDER_PREFLIGHT_FAILURE=cli, PROVIDER_PREFLIGHT_CAUSE=
#       not-logged-in and PROVIDER_PREFLIGHT_REMEDY to the login command,
#       so the wake's refusal (wake_dispatch_gates.sh) names logging in,
#       and logs one FAIL line to <log_file>. When ANTHROPIC_BASE_URL is set
#       and ANTHROPIC_AUTH_TOKEN is empty or unset (a private model server
#       with no token) the CLI answers logged out too, and logging in is not
#       the fix: the cause stays empty, PROVIDER_PREFLIGHT_KEY_VARIABLE is set to
#       ANTHROPIC_AUTH_TOKEN, and the FAIL line and the remedy (an editor
#       on the kanban root's secrets) name that variable and the root's
#       secrets and claude-env instead, so the wake's refusal asks for the
#       token and not a login. Neither variable's value is printed. Nothing
#       is memoed: the next wake asks again and dispatches once the CLI
#       reports it is logged in.
#       Returns 0 for a logged-in CLI, silently, and for a login state the
#       CLI cannot report (the status command fails, prints no JSON, or no
#       boolean loggedIn), after logging one line saying the login could not
#       be checked.
#
# Dependencies: pp_run_ops (pp_run_ops.sh); PROVIDER_CLI, AGENT and
# KANBAN_ROOT (or PGAI_AGENT_KANBAN_ROOT_PATH, TEAM_ROOT, else SCRIPT_DIR)
# from the caller. No inline Python.

claude_login_state() {
    local _state=""
    if declare -F pp_run_ops >/dev/null 2>&1; then
        _state="$(pp_run_ops pgai_agent_kanban.ops.provider_status login-state --provider claude 2>/dev/null)" \
            || _state=""
    fi
    case "$_state" in
        logged-in|logged-out|not-installed) printf '%s\n' "$_state" ;;
        *) printf 'unknown\n' ;;
    esac
}

claude_preflight_login() {
    local log_file="${1:-/dev/stderr}" installed="${2:-}" cli="${PROVIDER_CLI:-claude}" root files
    PROVIDER_PREFLIGHT_KEY_VARIABLE=""
    case "$(claude_login_state)" in
        logged-in)
            return 0
            ;;
        logged-out)
            PROVIDER_PREFLIGHT_FAILURE="cli"
            if [[ -n "${ANTHROPIC_BASE_URL:-}" && -z "${ANTHROPIC_AUTH_TOKEN:-}" ]]; then
                # A private model server with no token reads as logged out: the token is the fix, not a login.
                root="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-${TEAM_ROOT:-${SCRIPT_DIR%/*/*}}}}"
                files="${root}/secrets or ${root}/claude-env"
                PROVIDER_PREFLIGHT_KEY_VARIABLE="ANTHROPIC_AUTH_TOKEN"
                PROVIDER_PREFLIGHT_REMEDY="\${EDITOR:-vi} $(printf '%q' "${root}/secrets")  # the private model server ANTHROPIC_BASE_URL names reads its token from ANTHROPIC_AUTH_TOKEN: set it in ${files}, any value if the server asks for none; the model config needs no change"
                echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — the installed ${cli} CLI ${installed:-(version unknown)} reports loggedIn false while ANTHROPIC_BASE_URL is set and ANTHROPIC_AUTH_TOKEN is empty: the private model server's token is read from ANTHROPIC_AUTH_TOKEN, not a model problem; not dispatching this wake: set ANTHROPIC_AUTH_TOKEN in ${files} (any value if the server asks for none) and the next firing dispatches" | tee -a "$log_file"
                return 1
            fi
            PROVIDER_PREFLIGHT_CAUSE="not-logged-in"
            PROVIDER_PREFLIGHT_REMEDY="claude auth login && claude auth status --json"
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — the installed ${cli} CLI ${installed:-(version unknown)} is not logged in ('${cli} auth status' reports loggedIn false), not a model problem; not dispatching this wake: log in with '${cli} auth login' and the next firing dispatches" | tee -a "$log_file"
            return 1
            ;;
        *)
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: the ${cli} CLI's login could not be checked ('${cli} auth status --json' gave no readable loggedIn); dispatching as before" | tee -a "$log_file"
            return 0
            ;;
    esac
}
