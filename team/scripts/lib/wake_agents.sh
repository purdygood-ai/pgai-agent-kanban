#!/usr/bin/env bash
# team/scripts/lib/wake_agents.sh
#
# The agent names a wake may run, and the one reader of the agent a wake
# argument list names: the provider wake entry (lib/wake_entry.sh) and
# wake-batch.sh's single-instance guard (lib/wake_batch_guard.sh) both read
# the agent through wake_agent_from_args and validate it against
# WAKE_VALID_AGENTS, so the guard and the wake it starts never disagree.
#
# SOURCE THIS FILE; do not execute it directly. Sourcing defines one
# variable and two functions and nothing else.
#
#   WAKE_VALID_AGENTS
#       The agent names, space-separated.
#
#   wake_agent_known <name>
#       Return 0 when <name> is exactly one of WAKE_VALID_AGENTS, 1
#       otherwise (an empty name included).
#
#   wake_agent_from_args <args...>
#       Read the agent a wake argument list names: --agent=X, --agent X or
#       -a X anywhere, the last one winning, else the one non-option word
#       (the deprecated positional form) wherever it stands. The
#       value-taking options --sleep / -s and --max-tasks consume their
#       value in the space-separated form, so `-s 21 coder` names coder, not
#       21; every other word starting with '-' is skipped. Sets four
#       variables and returns 0 when an agent was named (not yet validated:
#       see wake_agent_known), 1 when none was:
#         WAKE_AGENT_ARGS_AGENT       the agent, or empty
#         WAKE_AGENT_ARGS_FROM        option (an --agent form named it),
#                                     positional, or empty
#         WAKE_AGENT_ARGS_POSITIONAL  the first non-option word, or empty
#         WAKE_AGENT_ARGS_FAULT       why no agent was named, or empty:
#                                     missing_value (an --agent or -a with
#                                     no value after it) or
#                                     extra_positional (two or more
#                                     non-option words)
#       An --agent form names the agent even when a positional word is
#       present too; an --agent= with an empty value names none.

WAKE_VALID_AGENTS="pm coder writer tester cm bug po overwatch"

wake_agent_known() {
    local name="${1:-}" known
    [[ -n "$name" ]] || return 1
    for known in $WAKE_VALID_AGENTS; do
        [[ "$name" == "$known" ]] && return 0
    done
    return 1
}

wake_agent_from_args() {
    local explicit=false agent="" positional="" fault=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --agent=*) explicit=true; agent="${1#--agent=}"; shift ;;
            --agent|-a)
                explicit=true
                if [[ -z "${2:-}" ]]; then
                    fault="missing_value"
                    agent=""
                else
                    agent="$2"
                fi
                shift
                [[ $# -gt 0 ]] && shift
                ;;
            --sleep|-s|--max-tasks) shift; [[ $# -gt 0 ]] && shift ;;
            -*) shift ;;
            *)
                if [[ -z "$positional" ]]; then
                    positional="$1"
                else
                    fault="extra_positional"
                fi
                shift
                ;;
        esac
    done
    [[ "$explicit" == true ]] || agent="$positional"
    [[ -z "$fault" ]] || agent=""
    WAKE_AGENT_ARGS_FROM=""
    if [[ -n "$agent" ]]; then
        WAKE_AGENT_ARGS_FROM="positional"
        [[ "$explicit" == true ]] && WAKE_AGENT_ARGS_FROM="option"
    fi
    WAKE_AGENT_ARGS_AGENT="$agent"
    WAKE_AGENT_ARGS_POSITIONAL="$positional"
    WAKE_AGENT_ARGS_FAULT="$fault"
    [[ -n "$agent" ]]
}
