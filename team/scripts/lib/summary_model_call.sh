#!/usr/bin/env bash
# team/scripts/lib/summary_model_call.sh
# Make one model call of the active provider for project-summary.sh --llm and
# print the model's answer.
#
# Usage:
#   summary_model_call.sh PROMPT
#
# Started once per summarized item by pgai_agent_kanban/reports/project_summary.py,
# which finds it through PGAI_SUMMARY_CALL. scripts/project-summary.sh sets
# that and the variables below after it has loaded the wake environment
# (shell-env, claude-env, then secrets through wake_secrets_source) and run
# load_config, so this script inherits that environment and loads none of it
# again:
#
#   PGAI_AGENT_KANBAN_ROOT_PATH  the kanban root; its kanban.cfg, when present,
#                                is the file the provider library reads
#                                [providers] llm_thinking_enabled from
#   PGAI_SUMMARY_PROVIDER        the active provider: claude or codex
#   PGAI_SUMMARY_MODEL           the model (config_summary_model); empty passes
#                                no model option and the CLI chooses
#   PGAI_SUMMARY_MODEL_SOURCE    where the model came from, for the call's log
#
# The provider library (lib/provider_<provider>.sh, provider_dispatch then
# provider_parse_output) builds and runs the CLI call exactly as it does for
# a wake turn, with no effort option and no subagent, in a scratch folder of
# its own under the kanban temp root that is removed afterwards. The CLI's
# log, argv dump and raw output stay in that folder.
#
# Output: the model's answer as text on stdout. On a failed call, the CLI's
# own error output (at most its last 20 lines) on stderr. A call this script
# refuses (an unknown provider, no scratch folder, an unreadable answer)
# prints one error / message / remedy block on stderr instead; it is recorded
# in no project's refusal ledger, since the report goes on without the item.
#
# Exit codes:
#   0    the call answered
#   2    usage error: no PROMPT, or a PGAI_SUMMARY_PROVIDER other than claude
#        or codex (the module was not started by project-summary.sh)
#   otherwise the CLI's own non-zero exit status; 1 when it exited 0 but its
#        answer could not be read
#   143  stopped by SIGTERM (the module's 60-second bound)

set -uo pipefail

_smc_lib="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
_smc_root="${PGAI_AGENT_KANBAN_ROOT_PATH:-$(cd "${_smc_lib}/../.." && pwd)}"
# shellcheck source=error_contract.sh
source "${_smc_lib}/error_contract.sh"

_smc_prompt="${1:-}"
_smc_provider="${PGAI_SUMMARY_PROVIDER:-}"
if [[ -z "$_smc_prompt" ]]; then
    echo "usage: summary_model_call.sh PROMPT" >&2
    exit 2
fi
case "$_smc_provider" in
    claude | codex) ;;
    *)
        # CONVERT: one item's call is refused; the report keeps that item's offline one-liner.
        # CENSUS-ANCHOR: summary-model-call-provider-01
        PGAI_PROJECT_NAME="" pgai_emit_error_contract "summary_model_call.provider_unknown" \
            "summary_model_call.sh: PGAI_SUMMARY_PROVIDER is '${_smc_provider}', not claude or codex; project-summary.sh --llm sets it, and this script was started without it" \
            "Run: ${_smc_root}/scripts/project-summary.sh ${PGAI_PROJECT_NAME:+--project ${PGAI_PROJECT_NAME} }--llm"
        exit 2
        ;;
esac

# The provider library reads SCRIPT_DIR (its own lib folder) and AGENT (the
# name in its log lines) from its caller.
SCRIPT_DIR="$_smc_lib"
AGENT=summary
# shellcheck source=config_loader.sh
source "${_smc_lib}/config_loader.sh"
[[ ! -f "${PGAI_AGENT_KANBAN_ROOT_PATH:-}/kanban.cfg" ]] || config_use_file "${PGAI_AGENT_KANBAN_ROOT_PATH}/kanban.cfg"
# shellcheck source=provider_claude.sh
source "${_smc_lib}/provider_${_smc_provider}.sh"

_smc_dir="$(pgai_mktemp_d summary-call)" || {
    _smc_tmp="$(pgai_temp_dir 2>/dev/null)" || _smc_tmp=""
    # A refused root prints nothing on stdout; name it from the override,
    # else the configured root (read-only, never empty).
    _smc_tmp="${_smc_tmp:-${PGAI_AGENT_KANBAN_TEMP_DIR:-$(pgai_configured_temp_root 2>/dev/null)}}"
    # CONVERT: one item's call is refused; the report keeps that item's offline one-liner.
    # CENSUS-ANCHOR: summary-model-call-scratch-01
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "summary_model_call.scratch_unavailable" \
        "summary_model_call.sh: cannot create a scratch folder under ${_smc_tmp} for $(id -un 2>/dev/null); the call was not made" \
        "Run: ls -ld ${_smc_tmp} && df -h ${_smc_tmp} -- make the folder writable for $(id -un 2>/dev/null) or free space on it, then run the report again"
    exit 1
}
trap 'rm -rf -- "$_smc_dir"; exit 143' TERM
: >"${_smc_dir}/log"

# provider_dispatch narrates the model on stdout and in the log; only the
# answer belongs on stdout, so its own output is dropped here.
PROVIDER_WORK_DIR="$_smc_dir"
provider_dispatch "$_smc_prompt" "${PGAI_SUMMARY_MODEL:-}" "${PGAI_SUMMARY_MODEL_SOURCE:-provider CLI default for summary}" \
    "" "" project-summary "${_smc_dir}/log" "" "${_smc_dir}/raw" >/dev/null
_smc_rc="$PROVIDER_AGENT_EXIT_CODE"

if [[ "$_smc_rc" -ne 0 ]]; then
    tail -c +"$(( ${PROVIDER_OUTPUT_LOG_OFFSET:-0} + 1 ))" "${_smc_dir}/log" 2>/dev/null | tail -n 20 >&2
    rm -rf -- "$_smc_dir"
    exit "$_smc_rc"
fi
if ! provider_parse_output "${_smc_dir}/raw" "${_smc_dir}/text" "${PGAI_SUMMARY_MODEL:-}" >/dev/null 2>&1; then
    rm -rf -- "$_smc_dir"
    # CONVERT: one item's call failed; the report keeps that item's offline one-liner.
    # CENSUS-ANCHOR: summary-model-call-answer-01
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "summary_model_call.answer_unreadable" \
        "summary_model_call.sh: the ${PROVIDER_CLI} CLI exited 0 but its answer could not be read" \
        "Run: ${_smc_root}/scripts/provider-status.sh"
    exit 1
fi
cat "${_smc_dir}/text"
rm -rf -- "$_smc_dir"
exit 0
