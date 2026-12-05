#!/usr/bin/env bash
# team/scripts/lib/provider_claude.sh
# Claude implementation of the five-function wake provider interface.
#
# Sourced by lib/wake_entry.sh, which wake/claude.sh names it to (after
# argument parsing and the active-provider fast-exit check, before sourcing
# wake_common.sh / wake_driver.sh). It defines the provider identity
# constants, exactly the five interface functions below and the two
# optional ones — no pipeline logic. The shared pipeline lives in lib/wake_driver.sh and its sibling
# stage files (wake_driver_prep.sh, wake_driver_worktree.sh,
# wake_driver_invoke.sh, wake_driver_finalize.sh); those files call the
# functions below, every one but provider_env_preflight (wake_entry.sh calls
# it at startup), and hold no Claude-specific code themselves.
#
# Provider Interface Contract
# ----------------------------
# Every wake provider lib (provider_claude.sh, and any future sibling such
# as provider_codex.sh) MUST define exactly these five functions, MAY define
# the optional ones after them, and defines nothing pipeline-shaped:
#
#   provider_env_preflight()
#       Verify the provider CLI is on PATH. Exits the process with status 1
#       and a stderr message when missing. Called once at wake-script
#       startup, before wake_driver.sh / wake_common.sh is sourced (so it
#       must not depend on log() or any wake_common.sh state).
#
#   provider_model_preflight <selected_model> <log_file>
#       Validate the resolved model is usable before any task in this
#       wake's queue moves to WORKING. Returns 0 (proceed) or 1 (skip task
#       dispatch for this wake — the queue is left untouched). Writes its
#       verdict to <log_file> via `tee` so the operator sees it in both the
#       batch log and (via caller redirection) stdout/stderr. A failure may
#       set PROVIDER_PREFLIGHT_FAILURE to timeout, limit, cli (the CLI could
#       not run; PROVIDER_PREFLIGHT_REMEDY may name its install or login
#       command), cli-too-old (the CLI runs but is below the version the
#       model needs; PROVIDER_PREFLIGHT_REMEDY may name its update command)
#       or rejected; the wake's refusal (wake_dispatch_gates.sh) reads an
#       unset kind as a rejected model.
#
#   provider_dispatch <prompt> <selected_model> <model_source>
#                      <selected_effort> <effort_source> <task_id>
#                      <log_file> <subagent> <raw_output_file>
#       Build and run the provider CLI invocation for one task turn.
#       <prompt> is the path of the first prompt file when [providers]
#       prompt_files is on: the driver (wake_driver_prompt_files.sh) has
#       written the body to <task dir>/logs/dispatch-prompt.md[, .2.md, ...]
#       and the provider delivers it from there, never through argv or the
#       batch log (dispatch_prompt_files.sh names the parts, the task's
#       status file and the session ids file, and appends the one line each
#       call adds to that file). Otherwise <prompt> is the body itself,
#       delivered as the CLI's prompt argument (dispatch_prompt_is_first_part
#       tells the two apart). Claude starts each prompt-file call with a
#       fresh --session-id and -p "<hand-over>", the text
#       pgai_agent_kanban.lib.dispatch_prompt handover prints, which tells
#       the wrapper session to give the <subagent> subagent the prompt files.
#       When <raw_output_file> is non-empty, stdout is captured there and
#       stderr is appended to <log_file> (the token-capture path). When
#       <raw_output_file> is empty (the caller could not create a temp
#       file), stdout+stderr are merged and appended to <log_file> instead
#       (the no-token-capture fallback path) — both paths are provider-owned
#       because the CLI invocation shape differs only in output routing,
#       not in command construction. Sets PROVIDER_AGENT_EXIT_CODE (global)
#       to the CLI's exit status either way. Both paths background the CLI
#       invocation and record its pid via task_liveness_record
#       (wake_task_state.sh, best-effort — see that function's own header)
#       before waiting on it, so the wake reconciliation sweeps can later
#       answer "is <task_id>'s own agent still running" from that specific
#       pid instead of a `pgrep -f "$task_id"` command-line substring
#       search across every process on the host, which false-positives on
#       any unrelated process that merely mentions the task id.
#       Sets PROVIDER_OUTPUT_LOG_OFFSET (global) to the byte length of
#       <log_file> just after the argv dump, just before the CLI starts:
#       everything past it is the provider's own output, never the prompt
#       or the dump, and is what the documentation-feedback safeguard retry
#       reads (wake_driver_invoke.sh). Left blank when the CLI never starts.
#       Sets PROVIDER_SESSION_ID (global) to the call's --session-id, blank
#       for an argv call and for a provider that learns the id only from
#       its own output (provider_codex.sh); the wake merges it into the
#       call's tokens.json entry and reads the call's session records under
#       it. A prompt-file
#       call runs under PROVIDER_NEXT_SESSION_ID when it is set (see
#       provider_reserve_session_id below) and mints its own id otherwise;
#       every call clears PROVIDER_NEXT_SESSION_ID, so a reserved id names
#       one call at most. When PROVIDER_STACK_FILE (global) is non-empty --
#       the stack file provider_stack_file wrote for this dispatch, see
#       below -- the command carries
#       --append-subagent-system-prompt-file <that path>, whatever the
#       prompt delivery; blank (the default) adds nothing. A signal the
#       caller traps ends the wait early; the CLI is then waited for again
#       until it exits, so its exit status and session records are final.
#
#   provider_parse_output <raw_output_file> <result_text_file> [selected_model]
#       Parse the raw CLI output <raw_output_file> that provider_dispatch
#       captured. Writes the agent's plain-text response to
#       <result_text_file> and prints a compact usage JSON record
#       (input_tokens, output_tokens, cache_read_input_tokens,
#       cache_creation_input_tokens, and optionally canonical_model_id and
#       session_id -- the call's session id when only the output names it,
#       which the wake records when PROVIDER_SESSION_ID is blank) on
#       stdout for the caller to merge into tokens.json. Returns 0 on
#       success; on parse failure returns 1 and still prints an explicit
#       {"captured":false,"reason":"..."} sentinel on stdout so the caller
#       always has valid JSON to merge.
#
#   provider_dispatch_refused <task_id>
#       Returns 0 when the most recent provider_dispatch for <task_id> was
#       refused by the provider CLI before any work began — an
#       infrastructure condition (the CLI cannot run the configured model
#       at all), never task progress — and 1 otherwise. Answered from a
#       per-task memo file provider_dispatch writes, not a shell variable,
#       because the dispatch runs inside the per-task watchdog's background
#       subshell while the finalize stage that asks lives in the parent
#       shell. The driver returns such a task to BACKLOG without touching
#       its zero-progress record and dispatches no further task this wake.
#
# Two optional functions. A provider whose CLI takes the session id from its
# caller defines the first; one that learns the id only from its own output
# (provider_codex.sh) does not, and the driver then reserves nothing. A
# provider whose CLI can put a file in the role agent's system prompt
# defines the second; one that cannot (provider_codex.sh) does not, and the
# driver then leaves the role agent to read its governance stack itself.
#
#   provider_reserve_session_id
#       Sets PROVIDER_NEXT_SESSION_ID (global) to a fresh session id, the
#       one the next prompt-file provider_dispatch runs under, so the driver
#       can record the id of a dispatch's first call before that call
#       starts (wd_reserve_first_session_id, wake_driver_prompt_files.sh).
#       Returns 1, leaving it blank, when no id can be produced.
#
#   provider_stack_file <task_id> <log_file> <out> <file> [<file> ...]
#       Writes the stack file <out> from every <file> in order (each after
#       a "# File: <absolute path>" line) and sets PROVIDER_STACK_FILE
#       (global) to its absolute path, which the dispatch's provider_dispatch
#       calls then put in the role agent's system prompt. The prompt stage
#       (wake_driver_prompt.sh) calls it once per dispatch, only with
#       [providers] stack_in_system_prompt true, and clears
#       PROVIDER_STACK_FILE first either way. Logs one line naming <out>,
#       its size and sha256 -- never its contents. When <out> cannot be
#       written, logs one line naming <out> and the error, leaves no <out>
#       and PROVIDER_STACK_FILE blank, and returns 1: the dispatch then goes
#       ahead as with the key false. A provider that defines it also sets
#       PROVIDER_STACK_FLAG_REJECTED (global) in provider_dispatch: "true"
#       when the call exited non-zero because the CLI refused
#       --append-subagent-system-prompt-file as an unknown option, blank
#       for any other result. The driver then makes the call once more
#       without the flag (wake_driver_stack_fallback.sh).
#
# Everything else — temp-file bookkeeping around dispatch/parse, elapsed-time
# measurement, rc_version resolution, calling
# token_capture_merge_into_task_artifacts, and the per-task hard-timeout
# watchdog — is provider-neutral and lives in wake_driver_invoke.sh's
# _wd_run_provider_and_capture_tokens. None of that belongs here: it was
# duplicated near-verbatim between this file's predecessor
# (wake_claude_provider.sh) and wake_codex_provider.sh before this
# decomposition, and centralizing it is the point of the shared driver.

# Provider identity constants
PROVIDER_NAME="claude"
PROVIDER_CLI="claude"

# The reasoning-effort levels `claude --effort` accepts. config_loader.sh
# reads this one-line declaration from this file at config load (without
# sourcing it) and refuses an llm_effort / PGAI_<ROLE>_EFFORT value the
# active provider does not list, so keep it a single literal assignment of
# space-separated values.
PROVIDER_EFFORT_VALUES="low medium high xhigh max"

# Source token capture helper (Claude-specific parse logic lives in
# token_capture_parse_result, which provider_parse_output wraps below).
# SCRIPT_DIR must be set by the calling wake script before sourcing this file.
# shellcheck source=scripts/lib/token_capture.sh
source "${SCRIPT_DIR}/../lib/token_capture.sh"

# Source temp helpers so pgai_temp_dir / pgai_mktemp are available.
# shellcheck source=scripts/lib/temp.sh
source "${SCRIPT_DIR}/../lib/temp.sh"

# Source the dual-channel emitter and the semver helpers this file's own
# refusal sites use (pgai_emit_error_contract; semver_lt — version order is
# never compared inline).
# shellcheck source=scripts/lib/error_contract.sh
source "${SCRIPT_DIR}/../lib/error_contract.sh"
# shellcheck source=scripts/lib/semver.sh
source "${SCRIPT_DIR}/../lib/semver.sh"
# The prompt-file names provider_dispatch reads (dispatch_prompt_is_first_part,
# dispatch_prompt_parts, dispatch_prompt_status_file, dispatch_prompt_record_session).
# shellcheck source=scripts/lib/dispatch_prompt_files.sh
source "${SCRIPT_DIR}/../lib/dispatch_prompt_files.sh"
# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_PROVIDER_CLAUDE_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PROVIDER_CLAUDE_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _PROVIDER_CLAUDE_LIB_DIR="."
# shellcheck source=scripts/lib/path_builtins.sh
source "${_PROVIDER_CLAUDE_LIB_DIR}/path_builtins.sh"
path_dirname_into _PROVIDER_CLAUDE_LIB_DIR "${BASH_SOURCE[0]}"
# pp_run_ops runs pgai_agent_kanban.lib.dispatch_prompt (and provider_home)
# from this tree's own package root, whatever the working directory.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=scripts/lib/pp_run_ops.sh
    source "${_PROVIDER_CLAUDE_LIB_DIR}/pp_run_ops.sh"
fi
unset _PROVIDER_CLAUDE_LIB_DIR

# ---------------------------------------------------------------------------
# claude_cli_version
# Prints the installed Claude CLI's version (the first X.Y.Z that
# `claude --version` reports), or nothing when the CLI cannot report one.
# Always returns 0: an unreadable version reads as "unknown" to the callers
# below rather than failing the wake on its own.
# ---------------------------------------------------------------------------
claude_cli_version() {
    local _v
    _v="$("$PROVIDER_CLI" --version 2>/dev/null </dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
    printf '%s' "$_v"
    return 0
}

# ---------------------------------------------------------------------------
# claude_cli_too_old_for_model <text>
#
# The CLI-too-old-for-model signature, named once. When <text> — one
# dispatch's provider output — carries it, prints "<installed> <required>"
# (each "unknown" when the text did not name it) and returns 0; returns 1
# and prints nothing otherwise. Either line of the pair the CLI prints
# qualifies on its own:
#
#   [claude-code:unrecognized_model] {"model":"...","query_source":"sdk"}
#   API Error: 400 Claude Code 2.1.276 does not support this model;
#   version 2.1.280 or newer is required.
#
# A transient provider error (5xx, overloaded, rate limit), a safeguard
# refusal, or any other 400 never matches — those keep their own handling.
# ---------------------------------------------------------------------------
claude_cli_too_old_for_model() {
    local _text="${1:-}"
    [[ -n "$_text" ]] || return 1
    if ! grep -qiE 'unrecognized_model|does[[:space:]]+not[[:space:]]+support[[:space:]]+this[[:space:]]+model' <<< "$_text"; then
        return 1
    fi
    local _installed _required
    _installed="$(printf '%s' "$_text" | grep -oiE 'Claude Code[[:space:]]+[0-9]+\.[0-9]+\.[0-9]+' | head -n1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
    _required="$(printf '%s' "$_text" | grep -oiE 'version[[:space:]]+[0-9]+\.[0-9]+\.[0-9]+[[:space:]]+or[[:space:]]+newer' | head -n1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
    printf '%s %s' "${_installed:-unknown}" "${_required:-unknown}"
    return 0
}

# ---------------------------------------------------------------------------
# claude_cli_rejected_stack_flag <text>
#
# The unknown-stack-flag signature. True (exit 0) when <text> -- one
# dispatch's provider output -- refuses --append-subagent-system-prompt-file
# the way a CLI's option parser refuses a flag it does not know. The
# signature is defined once, in pgai_agent_kanban.lib.stack_flag_refusal
# (its module docstring states it: the flag and "unknown"/"unrecognized"
# "option"/"argument"/"flag" on one line, never a line that starts with "{"
# or "[", which is a JSON payload); this function hands <text> to that
# module on stdin through pp_run_ops, and the subagent-prompt canary
# (pgai_agent_kanban.lib.subagent_prompt_canary) imports the same predicate,
# so an output is a refusal to both or to neither. False (exit 1) for any
# other output, and when the module cannot run. Never matches the
# CLI-too-old signature (claude_cli_too_old_for_model), which names no flag,
# and that signature never matches this one.
# ---------------------------------------------------------------------------
claude_cli_rejected_stack_flag() {
    pp_run_ops pgai_agent_kanban.lib.stack_flag_refusal <<< "${1:-}" || return 1
}

# ---------------------------------------------------------------------------
# _claude_dispatch_output <log_file> <log_offset> <raw_output_file> (private)
#
# Prints one dispatch's own output: the stderr appended to <log_file> past
# <log_offset>, then the stdout captured in <raw_output_file> (either stream
# may carry a refusal). Either part may be absent.
# ---------------------------------------------------------------------------
_claude_dispatch_output() {
    local log_file="${1:-}" log_offset="${2:-0}" raw_output_file="${3:-}" _output=""
    if [[ -f "$log_file" ]]; then
        _output="$(tail -c +"$(( log_offset + 1 ))" "$log_file" 2>/dev/null || true)"
    fi
    if [[ -n "$raw_output_file" && -f "$raw_output_file" ]]; then
        _output="${_output}"$'\n'"$(cat "$raw_output_file" 2>/dev/null || true)"
    fi
    printf '%s' "$_output"
}

# ---------------------------------------------------------------------------
# claude_required_cli_memo / claude_dispatch_refusal_memo <task_id>
#
# Paths of the two memo files a CLI-too-old refusal leaves under the
# framework temp root (temp.sh's pgai_temp_dir, never bare /tmp):
#   required_cli_version         — "<model><TAB><required-version>", read by
#                                  provider_model_preflight on the next wake
#                                  so the refusal moves ahead of dispatch
#   dispatch_refused.<task_id>   — the per-task flag provider_dispatch_refused
#                                  answers from; cleared at each dispatch
# ---------------------------------------------------------------------------
claude_required_cli_memo() {
    printf '%s/provider_claude/required_cli_version' "$(pgai_temp_dir)"
}

claude_dispatch_refusal_memo() {
    printf '%s/provider_claude/dispatch_refused.%s' "$(pgai_temp_dir)" "${1:-none}"
}

# ---------------------------------------------------------------------------
# claude_refuse_if_cli_too_old <task_id> <selected_model> <log_file>
#                               <log_offset> <raw_output_file>
#
# BLOCK-WORTHY (verification unable to run, SOP "Gates and Refusals"): the
# installed CLI cannot run the configured model at all, so no agent ran and
# dispatching again changes nothing until the CLI is updated. The stop is
# scoped to this wake's dispatching — no task state is written here; the
# driver returns the task to BACKLOG without spending its zero-progress
# budget (never BLOCKED, never Needs Human), and provider_model_preflight
# refuses ahead of dispatch on later wakes until `claude --version`
# satisfies the required version.
#
# Reads the output this one dispatch produced — the stderr appended to
# <log_file> past <log_offset> plus the stdout captured in
# <raw_output_file> (either stream may carry the signature) — and, when it
# carries the CLI-too-old-for-model signature, narrates the dual-channel
# refusal into <log_file> and stderr, leaves both memo files, and returns
# 0. Returns 1 silently for any other output.
# ---------------------------------------------------------------------------
claude_refuse_if_cli_too_old() {
    local task_id="${1:-}" selected_model="${2:-}" log_file="${3:-}"
    local log_offset="${4:-0}" raw_output_file="${5:-}"
    local _output
    _output="$(_claude_dispatch_output "$log_file" "$log_offset" "$raw_output_file")"
    local _versions
    _versions="$(claude_cli_too_old_for_model "$_output")" || return 1
    local _installed="${_versions%% *}" _required="${_versions##* }"
    local _model="${selected_model:-<provider CLI default>}"

    local _memo_dir
    _memo_dir="$(dirname "$(claude_required_cli_memo)")"
    mkdir -p "$_memo_dir" 2>/dev/null || true
    printf '%s\t%s\n' "$selected_model" "$_required" > "$(claude_required_cli_memo)" 2>/dev/null || true
    : > "$(claude_dispatch_refusal_memo "$task_id")" 2>/dev/null || true

    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: ${PROVIDER_CLI} CLI ${_installed} refused the dispatch before any work began — model '${_model}' needs CLI ${_required} or newer (infrastructure condition, not task progress)" | tee -a "$log_file" >&2
    local _refusal
    # CENSUS-ANCHOR: provider-claude-01
    _refusal="$(pgai_emit_error_contract \
        "provider-claude-cli-too-old-for-model" \
        "task ${task_id}: the installed Claude Code CLI ${_installed} does not support the configured model '${_model}'; version ${_required} or newer is required. The provider refused before any work began, so this dispatch is an infrastructure condition, not task progress: the task returns to BACKLOG with its zero-progress count unchanged, and no further task is dispatched this wake." \
        "claude update && claude --version" 2>&1)"
    printf '%s\n' "$_refusal" | tee -a "$log_file" >&2
    return 0
}

# ---------------------------------------------------------------------------
# provider_env_preflight
# Check that the provider CLI is available in PATH.
# Called by lib/wake_entry.sh before wake_common.sh / wake_driver.sh are sourced.
# ---------------------------------------------------------------------------
provider_env_preflight() {
    command -v "$PROVIDER_CLI" >/dev/null 2>&1 || {
        # log() may not be available yet if this is called before wake_common.sh
        # is sourced; fall back to stderr.
        echo "ERROR: ${PROVIDER_CLI} CLI not found in PATH" >&2
        exit 1
    }
}

# ---------------------------------------------------------------------------
# provider_model_preflight <selected_model> <log_file>
#
# Validate the configured model before task processing begins.
#
# Claude provider behavior: the Claude CLI exposes no cheap model listing or
# validation endpoint, and a full `claude -p "ok"` is too expensive to run
# as a preflight, so model support is verified on the first dispatch
# (claude_refuse_if_cli_too_old). What IS cheap is `claude --version`, and
# a previous dispatch's CLI-too-old refusal leaves the required version in
# the memo claude_required_cli_memo names. When that memo names the model
# this wake would dispatch with and the installed CLI is still below the
# required version, this preflight refuses dual-channel and returns 1 so
# the wake dispatches nothing (the queue is left untouched) instead of
# burning a 3-second failed dispatch per task; once the installed CLI
# satisfies it, the memo is cleared and the preflight passes.
#
# Arguments:
#   $1  selected_model — resolved model string (may be empty: CLI default)
#   $2  log_file       — path to the wake batch log file
#
# Returns:
#   0  — proceed; the installed CLI version is narrated to the log
#   1  — the installed CLI is known too old for this model; skip dispatch
#        for this wake. The dual-channel refusal has been written to
#        log_file, PROVIDER_PREFLIGHT_FAILURE is cli-too-old and
#        PROVIDER_PREFLIGHT_REMEDY is the update command, so the wake's
#        refusal names updating the CLI rather than changing the model.
#        A pass leaves both empty.
# ---------------------------------------------------------------------------
provider_model_preflight() {
    local selected_model="${1:-}"
    local log_file="${2:-/dev/stderr}"
    local _pf_model="${selected_model:-<provider CLI default>}"
    local _pf_installed
    PROVIDER_PREFLIGHT_FAILURE=""
    PROVIDER_PREFLIGHT_REMEDY=""
    _pf_installed="$(claude_cli_version)"

    local _pf_memo _pf_memo_model="" _pf_memo_required=""
    _pf_memo="$(claude_required_cli_memo)"
    if [[ -f "$_pf_memo" ]]; then
        IFS=$'\t' read -r _pf_memo_model _pf_memo_required < "$_pf_memo" || true
    fi
    if [[ -f "$_pf_memo" && "$_pf_memo_model" == "$selected_model" && -n "$_pf_memo_required" && -n "$_pf_installed" ]]; then
        if semver_lt "$_pf_installed" "$_pf_memo_required"; then
            PROVIDER_PREFLIGHT_FAILURE="cli-too-old"
            PROVIDER_PREFLIGHT_REMEDY="claude update && claude --version"
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — installed ${PROVIDER_CLI} CLI ${_pf_installed} is below the ${_pf_memo_required} a previous dispatch reported as required for model '${_pf_model}'; not dispatching this wake" | tee -a "$log_file"
            # BLOCK-WORTHY (verification unable to run): the same condition
            # claude_refuse_if_cli_too_old classifies, caught before dispatch.
            # CENSUS-ANCHOR: provider-claude-02
            pgai_emit_error_contract \
                "provider-claude-cli-too-old-for-model" \
                "the installed Claude Code CLI ${_pf_installed} does not support the configured model '${_pf_model}'; version ${_pf_memo_required} or newer is required (reported by the provider on an earlier dispatch). No task is dispatched this wake; the queue is untouched." \
                "claude update && claude --version" 2>&1 | tee -a "$log_file" >&2
            return 1
        fi
        rm -f "$_pf_memo" 2>/dev/null || true
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: installed ${PROVIDER_CLI} CLI ${_pf_installed} now satisfies the ${_pf_memo_required} required for model '${_pf_model}'; memo cleared" | tee -a "$log_file"
    fi

    claude_warn_on_canary_memo "$log_file" "$_pf_installed"
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: claude provider — installed CLI ${_pf_installed:-unknown}; support for model '${_pf_model}' is verified on first dispatch (no cheap validation endpoint)" | tee -a "$log_file"
    return 0
}

# ---------------------------------------------------------------------------
# _PROVIDER_CLAUDE_CANARY_MEMO_CHECKED -- set once claude_warn_on_canary_memo
# has read the canary memo in this process, so a wake batch (one process,
# one preflight per project chain) checks it, and warns, at most once.
# ---------------------------------------------------------------------------
_PROVIDER_CLAUDE_CANARY_MEMO_CHECKED=""

# ---------------------------------------------------------------------------
# claude_warn_on_canary_memo <log_file> <installed_version>
#
# With [providers] stack_in_system_prompt true (config_loader.sh's
# config_stack_in_system_prompt_enabled), reads the subagent-prompt canary
# memo <kanban root>/logs/canary-subagent-prompt.json
# (pgai_agent_kanban.lib.subagent_prompt_canary writes it) the first time
# this process asks, and logs one WARNING naming the memo and the canary
# script when the memo is missing or unreadable, holds a verdict other than
# PASS, or names a CLI version (its first X.Y.Z) other than
# <installed_version>. A PASS memo for the installed version logs nothing.
# A key that is false, absent or invalid reads no memo.
# Not a gate: the dispatch goes ahead with the flag either way, and a CLI
# that refuses it is retried without it (wake_driver_stack_fallback.sh).
# ---------------------------------------------------------------------------
claude_warn_on_canary_memo() {
    local log_file="${1:-/dev/stderr}" installed="${2:-}"
    [[ -n "$_PROVIDER_CLAUDE_CANARY_MEMO_CHECKED" ]] && return 0
    declare -F config_stack_in_system_prompt_enabled >/dev/null 2>&1 || return 0
    [[ "$(config_stack_in_system_prompt_enabled)" == "true" ]] || return 0
    _PROVIDER_CLAUDE_CANARY_MEMO_CHECKED=1
    local root="${KANBAN_ROOT:-${TEAM_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-}}}"
    local memo="${root}/logs/canary-subagent-prompt.json" reason="" verdict="" version=""
    if [[ ! -f "$memo" ]]; then
        reason="does not exist (the canary has not run on this install)"
    elif ! verdict="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$memo" verdict 2>/dev/null)" \
        || ! version="$(pp_run_ops pgai_agent_kanban.lib.json_field --file "$memo" cli_version 2>/dev/null)"; then
        reason="cannot be read (not a JSON object with verdict and cli_version)"
    elif [[ "$verdict" != "PASS" ]]; then
        reason="holds verdict ${verdict:-(blank)}, not PASS"
    else
        version="$(grep -oE '[0-9]+\.[0-9]+\.[0-9]+' <<< "$version" | head -n1 || true)"
        [[ -n "$installed" && "$version" == "$installed" ]] \
            || reason="is for CLI ${version:-(none)}, not the installed ${installed:-(unknown)}"
    fi
    [[ -n "$reason" ]] || return 0
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): WARNING: [providers] stack_in_system_prompt is true but the subagent-prompt canary memo ${memo} ${reason}; dispatching with --append-subagent-system-prompt-file anyway. Check the flag with: bash ${root}/scripts/canary-subagent-prompt.sh" | tee -a "$log_file" >&2
    return 0
}

# ---------------------------------------------------------------------------
# provider_dispatch <prompt> <selected_model> <model_source> <selected_effort>
#                    <effort_source> <task_id> <log_file> <subagent>
#                    <raw_output_file>
#
# Build the Claude CLI invocation and run it. See the interface contract
# above for the two output-routing modes selected by <raw_output_file>.
# Logs a WARNING, and still dispatches, when <subagent>'s agent definition
# (<claude agents dir>/<subagent>.md) is not installed.
#
# When <prompt> is the first prompt file, the command ends
# `--dangerously-skip-permissions --session-id <uuid> -p "<hand-over>"
# --output-format json` (stdin /dev/null either way), and the session id and
# the call's start time are appended to the session ids file beside the
# prompt files just before launch. When the hand-over or the session id
# cannot be produced, the failure is logged and the call fails
# (PROVIDER_AGENT_EXIT_CODE=1) without starting the CLI.
#
# The session id is PROVIDER_NEXT_SESSION_ID when provider_reserve_session_id
# set it, else a fresh one; PROVIDER_NEXT_SESSION_ID is cleared on entry
# either way, an argv call included. A call that does not run under a set
# PROVIDER_NEXT_SESSION_ID -- an argv call, or a hand-over that cannot be
# built -- leaves PROVIDER_SESSION_ID blank, which is how the driver learns
# the reservation went unused (wd_provider_dispatch).
#
# A non-empty PROVIDER_STACK_FILE (provider_stack_file) adds
# `--append-subagent-system-prompt-file <stack file>` just before
# `--dangerously-skip-permissions`, for an argv call and a prompt-file call
# alike; the argv dump names the path, never the file's contents.
#
# Sets PROVIDER_AGENT_EXIT_CODE to the CLI exit code on return,
# PROVIDER_OUTPUT_LOG_OFFSET to the log offset just after the argv dump,
# PROVIDER_SESSION_ID to the call's session id (blank without one), and
# PROVIDER_STACK_FLAG_REJECTED to "true" when the call carried the stack
# flag, exited non-zero and its output refuses the flag as an unknown option
# (claude_cli_rejected_stack_flag) -- never for a CLI-too-old refusal --
# else blank.
# The CLI starts in PROVIDER_WORK_DIR, set by the driver (wd_provider_work_dir,
# wake_driver_invoke.sh: the task's worktree, else its task folder); blank
# starts it in the caller's own directory. A subshell changes directory and
# execs the CLI, so the wake's own directory is untouched and $! is still the
# CLI's pid. Every path the CLI is given is absolute.
# ---------------------------------------------------------------------------
provider_dispatch() {
  local prompt="$1"
  local selected_model="$2"
  local model_source="$3"
  local selected_effort="$4"
  local effort_source="$5"
  local task_id="$6"
  local log_file="$7"
  local subagent="$8"
  local raw_output_file="$9"

  PROVIDER_AGENT_EXIT_CODE=0
  PROVIDER_OUTPUT_LOG_OFFSET=""
  PROVIDER_SESSION_ID=""
  PROVIDER_STACK_FLAG_REJECTED=""
  # Each dispatch starts with no refusal on record for this task — see
  # provider_dispatch_refused for the memo this clears.
  rm -f "$(claude_dispatch_refusal_memo "$task_id")" 2>/dev/null || true

  # A prompt-file call hands the wrapper session the hand-over in place of the
  # body, under the reserved session id or a fresh one (see this function's
  # header).
  local _pd_session_id="" _pd_handover="" _pd_reserved_id="${PROVIDER_NEXT_SESSION_ID:-}"
  PROVIDER_NEXT_SESSION_ID=""
  if dispatch_prompt_is_first_part "$prompt"; then
    local -a _pd_parts
    mapfile -t _pd_parts < <(dispatch_prompt_parts "$prompt")
    _pd_session_id="$_pd_reserved_id"
    if ! _pd_handover="$(pp_run_ops pgai_agent_kanban.lib.dispatch_prompt handover "$subagent" "$task_id" \
          "$(dispatch_prompt_status_file "$prompt")" "${_pd_parts[@]}" 2>&1)" \
        || { [[ -z "$_pd_session_id" ]] \
          && ! _pd_session_id="$(pp_run_ops pgai_agent_kanban.lib.dispatch_prompt session-id 2>&1)"; }; then
      [[ "$_pd_session_id" != "$_pd_reserved_id" ]] || _pd_session_id=""   # name only a failed mint's error
      echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: ERROR: cannot build the hand-over for ${prompt}: ${_pd_handover}${_pd_session_id}; the call fails without starting ${PROVIDER_CLI}" | tee -a "$log_file" >&2
      PROVIDER_AGENT_EXIT_CODE=1
      return 0
    fi
    PROVIDER_SESSION_ID="$_pd_session_id"
  fi

  # Build claude invocation: --model flag MUST appear before -p and the prompt
  local claude_cmd
  claude_cmd=(claude)
  if [[ -n "${selected_model:-}" ]]; then
    echo "[$(date -Iseconds)] wake(${AGENT}): model: ${selected_model} (from ${model_source})" | tee -a "$log_file"
    claude_cmd+=(--model "${selected_model}")
  else
    echo "[$(date -Iseconds)] wake(${AGENT}): model: ${model_source}" | tee -a "$log_file"
  fi

  # --effort flag: appended only when a non-empty reasoning-effort value was
  # resolved (config_loader.sh's resolve_role_effort — [providers] llm_effort
  # cfg or PGAI_<ROLE>_EFFORT env). Absent effort appends no flag at all,
  # preserving today's assembled command byte-identically. Positioned
  # immediately after --model, consistent with the --model flag's ordering
  # before -p and the prompt.
  if [[ -n "${selected_effort:-}" ]]; then
    echo "[$(date -Iseconds)] wake(${AGENT}): effort: ${selected_effort} (from ${effort_source})" | tee -a "$log_file"
    claude_cmd+=(--effort "${selected_effort}")
  fi
  # The prompt names the <subagent> subagent, whose definition is deployed
  # only on request (install.sh --add-claude-agents on a fresh install,
  # scripts/install-agents.sh --provider claude on an existing one). A
  # missing one is logged, never a block: the dispatch goes ahead without
  # it. The warning names the install-agents.sh command, which works on
  # the install this wake runs from.
  local _pd_agents_dir _pd_agents_root
  if [[ -n "$subagent" ]] && _pd_agents_dir="$(pp_run_ops pgai_agent_kanban.lib.provider_home claude agents 2>/dev/null)" \
      && [[ -n "$_pd_agents_dir" && ! -f "${_pd_agents_dir}/${subagent}.md" ]]; then
    _pd_agents_root="${PGAI_AGENT_KANBAN_ROOT_PATH:-${KANBAN_ROOT:-}}"
    echo "[$(date -Iseconds)] wake(${AGENT}): WARNING: agent definition ${_pd_agents_dir}/${subagent}.md is not installed; the ${subagent} subagent the prompt names is unavailable to this dispatch (deploy it with ${_pd_agents_root:+${_pd_agents_root%/}/}scripts/install-agents.sh --provider claude)" | tee -a "$log_file" >&2
  fi
  # [providers] llm_thinking_enabled, as load_config checked it
  # (config_llm_thinking_enabled): "false" appends --thinking disabled to
  # tell the Claude CLI to suppress extended-thinking blocks (required on
  # proxies that reject them); "true" -- an absent key, and an invalid value
  # load_config already warned about -- adds nothing.
  if [[ "$(config_llm_thinking_enabled)" == "false" ]]; then
    claude_cmd+=(--thinking disabled)
  fi
  # [providers] stack_in_system_prompt: the stack file provider_stack_file
  # wrote for this dispatch goes in every subagent's system prompt. Blank
  # (the key false, or a stack file that could not be written) adds nothing.
  if [[ -n "${PROVIDER_STACK_FILE:-}" ]]; then
    claude_cmd+=(--append-subagent-system-prompt-file "$PROVIDER_STACK_FILE")
  fi

  if [[ -n "$_pd_session_id" ]]; then
    claude_cmd+=(--dangerously-skip-permissions --session-id "$_pd_session_id" -p "$_pd_handover")
  else
    claude_cmd+=(--dangerously-skip-permissions -p "$prompt")
  fi

  # Add --output-format json for structured token usage capture.
  # NOTE: changes to this block cannot benefit the RC that introduces them.
  # The RC runs the pre-upgrade live install, so the new code is only effective
  # once upgrade.sh installs it into the live tree (i.e., in the RC after the
  # one that ships this change). This is expected and unavoidable.
  claude_cmd+=(--output-format json)

  # Byte offset of log_file just after the argv dump, just before launch:
  # everything appended past it is this dispatch's own output, which
  # claude_refuse_if_cli_too_old and the safeguard retry read.
  local _pd_log_offset=0
  if [[ -n "$_pd_session_id" ]] && ! dispatch_prompt_record_session "$(dirname "$prompt")" "$_pd_session_id" 2>/dev/null; then
    echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: WARNING: could not append session ${_pd_session_id} to $(dispatch_prompt_sessions_file "$(dirname "$prompt")")" | tee -a "$log_file" >&2
  fi
  set +e
  if [[ -n "$raw_output_file" ]]; then
    # Debug: log claude_cmd contents before invocation
    {
      echo "[token_capture] claude_cmd array (${#claude_cmd[@]} elements):"
      local _tc_i
      for _tc_i in "${!claude_cmd[@]}"; do
        echo "  [$_tc_i]: ${claude_cmd[$_tc_i]}"
      done
    } >>"$log_file" 2>/dev/null || true

    # Stream separation: route stdout (JSON) to the raw-output file, stderr
    # to the log. Backgrounded (rather than run in the foreground) so this
    # invocation's own pid ($!) can be recorded as task_id's dispatch-
    # liveness record (task_liveness_record, wake_task_state.sh) before
    # waiting on it: the reconciliation sweeps later ask "is this task's
    # agent still running" by probing THIS pid specifically (kill -0),
    # never by `pgrep -f "$task_id"` substring-searching every process on
    # the host.
    _pd_log_offset="$(wc -c < "$log_file" 2>/dev/null || echo 0)"
    PROVIDER_OUTPUT_LOG_OFFSET="$_pd_log_offset"
    ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${claude_cmd[@]}" ) </dev/null >"$raw_output_file" 2>>"$log_file" &
  else
    # No raw-output file (caller could not create temp files) — merge
    # stdout+stderr and append to the log directly. A live `cmd | tee`
    # pipeline would make $! name tee's pid rather than claude's, and the
    # dispatch-liveness record below must name the actual CLI process, so
    # this degraded path forgoes the previous live-tee-to-stdout narration
    # (the invocation is still fully visible in the log file, just not
    # streamed live) in exchange for a genuine, checkable dispatch pid.
    _pd_log_offset="$(wc -c < "$log_file" 2>/dev/null || echo 0)"
    PROVIDER_OUTPUT_LOG_OFFSET="$_pd_log_offset"
    ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${claude_cmd[@]}" ) </dev/null >>"$log_file" 2>&1 &
  fi
  local _pd_dispatch_pid=$!
  # Best-effort: task_liveness_record may be undefined when this function
  # is exercised by a narrower test harness that sources provider_claude.sh
  # without wake_task_state.sh -- see that function's own header for the
  # conservative "undetermined" default a missing record degrades to.
  if declare -F task_liveness_record >/dev/null 2>&1; then
    task_liveness_record "$task_id" "$PROVIDER_NAME" "$_pd_dispatch_pid" "dispatch" || true
  fi
  # A signal the caller traps (the watchdog's SIGTERM) returns wait early
  # with 128+N while the CLI may still be exiting: wait for it again.
  wait "$_pd_dispatch_pid"
  PROVIDER_AGENT_EXIT_CODE=$?
  while (( PROVIDER_AGENT_EXIT_CODE > 128 )) && kill -0 "$_pd_dispatch_pid" 2>/dev/null; do
    wait "$_pd_dispatch_pid"
    PROVIDER_AGENT_EXIT_CODE=$?
  done
  # A non-zero exit whose output says the CLI is too old for the model is an
  # infrastructure refusal, not a failed run: narrate it and leave the memos
  # provider_dispatch_refused / provider_model_preflight read. Otherwise, a
  # call that carried the stack flag and whose output refuses it as an
  # unknown option sets PROVIDER_STACK_FLAG_REJECTED, which the driver's
  # fallback reads (wake_driver_stack_fallback.sh).
  if [[ "$PROVIDER_AGENT_EXIT_CODE" -ne 0 ]]; then
    if claude_refuse_if_cli_too_old "$task_id" "$selected_model" "$log_file" "$_pd_log_offset" "$raw_output_file"; then
      :
    elif [[ -n "${PROVIDER_STACK_FILE:-}" ]] \
        && claude_cli_rejected_stack_flag "$(_claude_dispatch_output "$log_file" "$_pd_log_offset" "$raw_output_file")"; then
      PROVIDER_STACK_FLAG_REJECTED=true
    fi
  fi
  set -e
}

# ---------------------------------------------------------------------------
# provider_parse_output <raw_output_file> <result_text_file> [selected_model]
#
# Parse the Claude CLI's --output-format json response captured by
# provider_dispatch. Thin wrapper over token_capture_parse_result (which
# already implements the Claude JSON schema and canonical_model_id
# selection); kept as its own function so the call site is provider-neutral.
# ---------------------------------------------------------------------------
provider_parse_output() {
  local raw_output_file="$1"
  local result_text_file="$2"
  local selected_model="${3:-}"

  token_capture_parse_result "$raw_output_file" "$result_text_file" "$selected_model"
}

# ---------------------------------------------------------------------------
# provider_dispatch_refused <task_id>
#
# True (exit 0) when the most recent provider_dispatch for <task_id> was
# refused by the CLI before any work began — see the interface contract
# above and claude_refuse_if_cli_too_old, which leaves the per-task memo
# this reads (provider_dispatch clears it at the start of every dispatch,
# so a stale memo from an earlier run never answers for a later one).
# ---------------------------------------------------------------------------
provider_dispatch_refused() {
  local task_id="${1:-}"
  [[ -n "$task_id" && -f "$(claude_dispatch_refusal_memo "$task_id")" ]]
}

# ---------------------------------------------------------------------------
# provider_reserve_session_id
#
# The optional interface function (see the contract above): sets
# PROVIDER_NEXT_SESSION_ID to a fresh session id from the same minter
# provider_dispatch uses (pgai_agent_kanban.lib.dispatch_prompt session-id).
# The next prompt-file provider_dispatch runs under it. Returns 1, leaving
# PROVIDER_NEXT_SESSION_ID blank, when no id can be produced; that call then
# mints its own as usual.
# ---------------------------------------------------------------------------
provider_reserve_session_id() {
  PROVIDER_NEXT_SESSION_ID=""
  local _rs_id
  _rs_id="$(pp_run_ops pgai_agent_kanban.lib.dispatch_prompt session-id 2>/dev/null)" && [[ -n "$_rs_id" ]] || return 1
  PROVIDER_NEXT_SESSION_ID="$_rs_id"
}

# ---------------------------------------------------------------------------
# provider_stack_file <task_id> <log_file> <out> <file> [<file> ...]
#
# The second optional interface function (see the contract above): writes
# the stack file <out> through pgai_agent_kanban.lib.dispatch_prompt stack
# and sets PROVIDER_STACK_FILE to the absolute path that verb reports, so
# provider_dispatch adds --append-subagent-system-prompt-file for it. Logs
#   governance stack: <path> (<N> bytes, sha256 <hex>) goes in the subagent system prompt
# to <log_file>. When <out> cannot be written (a file unreadable, no space,
# an unwritable folder), the verb leaves no <out>; this logs one WARNING
# naming <out> and the verb's error, leaves PROVIDER_STACK_FILE blank and
# returns 1, and the caller delivers the dispatch as with the key false.
# Not a refusal: the role agent can still read the stack itself.
# ---------------------------------------------------------------------------
provider_stack_file() {
  local task_id="${1:-}" log_file="${2:-/dev/null}" out="${3:-}"
  shift 3 || true
  PROVIDER_STACK_FILE=""
  local _sf_out="" _sf_line _sf_path="" _sf_bytes="" _sf_sha=""
  if _sf_out="$(pp_run_ops pgai_agent_kanban.lib.dispatch_prompt stack "$out" "$@" 2>&1)"; then
    while IFS= read -r _sf_line; do
      case "$_sf_line" in
        "stack "*) _sf_path="${_sf_line#stack }" ;;
        "bytes "*) _sf_bytes="${_sf_line#bytes }" ;;
        "sha256 "*) _sf_sha="${_sf_line#sha256 }" ;;
      esac
    done <<< "$_sf_out"
  fi
  if [[ -z "$_sf_path" ]]; then
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: WARNING: cannot write the governance stack file ${out}: ${_sf_out:-no output}; this dispatch goes ahead as with [providers] stack_in_system_prompt false (no --append-subagent-system-prompt-file; the role agent reads the stack itself)" | tee -a "$log_file" >&2
    return 1
  fi
  PROVIDER_STACK_FILE="$_sf_path"
  echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: governance stack: ${_sf_path} (${_sf_bytes:-?} bytes, sha256 ${_sf_sha:-?}) goes in the subagent system prompt" | tee -a "$log_file" >&2
  return 0
}
