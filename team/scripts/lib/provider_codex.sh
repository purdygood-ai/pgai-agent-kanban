#!/usr/bin/env bash
# team/scripts/lib/provider_codex.sh
# Codex implementation of the five-function wake provider interface.
#
# Sourced by lib/wake_entry.sh, which wake/codex.sh names it to (after the
# active-provider fast-exit check, before sourcing wake_common.sh /
# wake_driver.sh). It defines the provider identity constants and exactly
# the five interface functions below — no pipeline logic. The shared
# pipeline lives in lib/wake_driver.sh and its sibling stage files
# (wake_driver_prep.sh, wake_driver_worktree.sh, wake_driver_invoke.sh,
# wake_driver_finalize.sh); those files call the five functions below and
# hold no Codex-specific code themselves. See lib/provider_claude.sh's
# header for the full interface contract this file implements the Codex
# side of.
#
# Folded out of the former wake_codex_provider.sh's single
# provider_invoke_agent function, which combined CLI invocation with the
# token-capture/merge boilerplate that now lives once in
# wake_driver_invoke.sh's _wd_run_provider_and_capture_tokens — that
# centralization is the point of this decomposition: the boilerplate was
# duplicated near-verbatim between this file's predecessor and
# provider_claude.sh's predecessor before it.
#
# Codex-only helpers kept here (used by provider_model_preflight and
# provider_parse_output, not part of the five-function interface):
#   codex_read_model_from_config   — read the configured model from
#                                     ~/.codex/config.toml when the caller
#                                     did not pin one via -m
#   codex_parse_jsonl_result       — parse the Codex JSONL event stream
#   codex_append_thinking_args     — map [providers] llm_thinking_enabled
#                                     onto a codex command
#   codex_record_call_session      — put a finished call's session id on
#                                     its line of the session ids file
#
# Everything that reads or rewrites what the CLI produced (the preflight
# scan, the config model read, the usage parse) is Python in
# pgai_agent_kanban.lib.codex_provider, called through pp_run_ops.
#
# -------------------------------------------------------------------------
# Codex CLI interface notes
# -------------------------------------------------------------------------
# - Invocation: `codex exec --json --dangerously-bypass-approvals-and-sandbox`
#   NOT `codex -p`. The -p flag maps to --profile in Codex.
# - JSON output: JSONL event stream (one JSON object per line), NOT a single
#   JSON object. Relevant event types:
#     thread.started   — session start; its "thread_id" is the call's
#                        session id (the usage record's "session_id")
#     turn.started     — turn start
#     item.completed   — agent message or tool result
#     turn.completed   — turn end; contains usage block
# - Token usage is in the turn.completed event's "usage" field:
#     { "input_tokens": N, "cached_input_tokens": N, "output_tokens": N }
#   NOTE: "input_tokens" includes cached tokens combined (not separate).
#   NOTE: "cached_input_tokens" maps to tokens.json "cache_read_input_tokens".
#   NOTE: "cache_creation_input_tokens" does NOT exist in Codex output — always 0.
# - Model identifier: NOT present in the JSONL stream. Must be read from
#   ~/.codex/config.toml (model = "...") or passed via -m/--model at invocation.
#   provider_parse_output resolves this into a "canonical_model_id" field on
#   its usage record when the caller did not pin a model, mirroring the
#   optional canonical_model_id field documented in provider_claude.sh.
# - Agent loading: no --agent CLI flag. Role identity must be embedded in the
#   prompt itself. ~/.codex/AGENTS.md is the global instruction file.
# - stdout/stderr separation: clean in --json mode.
# - Authentication: OAuth via `codex login` (ChatGPT Plus) on this host.
#   OPENAI_API_KEY env var is NOT sufficient alone; credentials are in
#   ~/.codex/auth.json managed by `codex login`.

# Provider identity constants
PROVIDER_NAME="codex"
PROVIDER_CLI="codex"

# The reasoning-effort levels codex's model_reasoning_effort accepts. config_loader.sh
# reads this one-line declaration from this file at config load (without
# sourcing it) and refuses an llm_effort / PGAI_<ROLE>_EFFORT value the
# active provider does not list, so keep it a single literal assignment of
# space-separated values.
PROVIDER_EFFORT_VALUES="minimal low medium high xhigh"

# Source token capture helper (shared with the Claude provider; Codex uses
# the flat-token schema path since it does not expose per-model cost
# breakdown). SCRIPT_DIR must be set by the calling wake script before
# sourcing this file.
# shellcheck source=scripts/lib/token_capture.sh
source "${SCRIPT_DIR}/../lib/token_capture.sh"

# Source temp helpers so pgai_temp_dir / pgai_mktemp are available.
# shellcheck source=scripts/lib/temp.sh
source "${SCRIPT_DIR}/../lib/temp.sh"

# The prompt-file names provider_dispatch reads (dispatch_prompt_is_first_part,
# dispatch_prompt_read_body, dispatch_prompt_record_session).
# shellcheck source=scripts/lib/dispatch_prompt_files.sh
source "${SCRIPT_DIR}/../lib/dispatch_prompt_files.sh"

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_PROVIDER_CODEX_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_PROVIDER_CODEX_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _PROVIDER_CODEX_LIB_DIR="."
# shellcheck source=scripts/lib/path_builtins.sh
source "${_PROVIDER_CODEX_LIB_DIR}/path_builtins.sh"
path_dirname_into _PROVIDER_CODEX_LIB_DIR "${BASH_SOURCE[0]}"
# pp_run_ops runs pgai_agent_kanban.lib.codex_provider with the package
# root this tree's own lib/ sits under, never the caller's working directory.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=scripts/lib/pp_run_ops.sh
    source "${_PROVIDER_CODEX_LIB_DIR}/pp_run_ops.sh"
fi
# The advice of a failed check for a key-based setup (codex_key_provider_advice).
# shellcheck source=scripts/lib/provider_codex_key.sh
source "${_PROVIDER_CODEX_LIB_DIR}/provider_codex_key.sh"
unset _PROVIDER_CODEX_LIB_DIR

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
# Validate that the configured Codex model is usable before any task is
# transitioned to WORKING. Called by run_project_chain at most once per
# project chain, and only when the queue holds a dispatchable task.
#
# Strategy: run a minimal codex exec with the selected model and a trivial
# prompt ("ok"). Codex emits a JSONL event stream that opens with
# thread.started and turn.started; the whole stream is read: a
# turn.completed event means the model answered and is usable, and an error
# or turn.failed event in a stream without one fails the check.
#
# That call is a real model turn, so:
#   - A PASS is remembered per model for MODEL_PREFLIGHT_TTL_SECONDS
#     (kanban.cfg [wake] model_preflight_ttl_seconds, default 3600) in the
#     memo codex_preflight_pass_memo names; inside the window the preflight
#     passes without calling codex. A FAIL is never remembered. 0 = no memo.
#   - The call is bounded by MODEL_PREFLIGHT_TIMEOUT_SECONDS ([wake]
#     model_preflight_timeout_seconds, default 60; SIGTERM, then SIGKILL 5s
#     later). It runs while the caller holds the project's repo lock, so a
#     hung CLI must not hold that lock; expiry is a FAIL. 0 = no bound.
#   - An error event that reports a usage or rate limit (codex_is_limit_error)
#     is a FAIL reported as a limit -- the model is fine, the account is
#     not -- never as a rejected model with advice to change the config.
#   - A codex that could not run (codex_is_cli_unavailable_error: it exited
#     non-zero printing nothing, as a missing command does, or printing only
#     plain text and no JSON event, as "Error: Not logged in." does, or its
#     error event says it is not logged in or its key is refused) is a FAIL
#     reported as the CLI's own problem, naming the install and `codex
#     login` steps (for a key-based setup, the install step and the key
#     variable), never the model. Plain text on a non-zero exit that names
#     the model reads as an error event would: a limit, a login problem, or
#     a rejected model.
#   - An error event whose message the provider-error signature table
#     classes transient (a 5xx, an overload; provider_signature_is, read
#     only here, after a failed check) is a FAIL reported as a passing
#     provider error, kind limit: the next firing checks again.
#   - Any other error event whose message names neither the word "model"
#     nor the model is a FAIL of kind provider (a lost network, say): its
#     advice names the network and the codex login (for a key-based setup,
#     the key variable), never the model.
#   - Only an error event (or model-naming plain text) that names the model
#     and neither a limit nor a CLI that cannot run is a rejected model; its
#     advice names [models.codex] in kanban.cfg, the key the -m model comes
#     from. A turn.completed event passes whatever error events (a reconnect
#     notice) came before it.
#
# Every FAIL sets PROVIDER_PREFLIGHT_FAILURE to its kind -- timeout, limit,
# cli, provider or rejected -- for the wake's refusal (wake_dispatch_gates.sh),
# which writes no operator-inbox entry for a limit; a cli FAIL also sets
# PROVIDER_PREFLIGHT_REMEDY to the command that installs or logs in to
# codex, a timeout or provider FAIL to `codex login status`. A PASS leaves
# them empty, and PROVIDER_PREFLIGHT_KEY_VARIABLE (below) too.
#
# A key-based setup has no codex login: for it a timeout, cli or provider
# FAIL advises no `codex login` and no `codex login status`; its second log
# line, PROVIDER_PREFLIGHT_REMEDY and PROVIDER_PREFLIGHT_KEY_VARIABLE name
# the variable env_key names instead (codex_key_provider_advice,
# provider_codex_key.sh, asked only after one of those FAILs).
#
# Arguments:
#   $1  selected_model — model string resolved by 3-tier selection (may be "")
#                        An empty string means "use codex config default"; we
#                        then read it from ~/.codex/config.toml for logging.
#   $2  log_file       — path to the wake batch log file
#
# Returns:
#   0 — model is usable; task processing may proceed
#   1 — model is NOT usable; task processing MUST be skipped for this wake
#       A clear, actionable operator message has been written to log_file.
#
# Side effects: log_file writes, at most one short codex invocation, and the
# PASS memo. Also writes the once-per-batch note that Codex ignores
# [providers] stack_in_system_prompt (codex_note_stack_key_ignored). The
# codex call carries the llm_thinking_enabled mapping
# (codex_append_thinking_args) that the dispatch carries.
# ---------------------------------------------------------------------------
provider_model_preflight() {
    local selected_model="${1:-}"
    local log_file="${2:-/dev/stderr}"
    PROVIDER_PREFLIGHT_FAILURE=""
    PROVIDER_PREFLIGHT_REMEDY=""
    PROVIDER_PREFLIGHT_KEY_VARIABLE=""

    codex_note_stack_key_ignored "$log_file"

    # Determine the model we will actually validate.
    local _pf_model
    if [[ -n "$selected_model" ]]; then
        _pf_model="$selected_model"
    else
        _pf_model="$(codex_read_model_from_config 2>>"$log_file" || echo "unknown")"
    fi

    local _pf_ttl="${MODEL_PREFLIGHT_TTL_SECONDS:-3600}"
    local _pf_timeout="${MODEL_PREFLIGHT_TIMEOUT_SECONDS:-60}"
    [[ "$_pf_ttl" =~ ^[0-9]+$ ]] || _pf_ttl=3600
    [[ "$_pf_timeout" =~ ^[0-9]+$ ]] || _pf_timeout=60
    local _pf_memo _pf_memo_age
    _pf_memo="$(codex_preflight_pass_memo "$_pf_model")"
    if (( _pf_ttl > 0 )) && [[ -f "$_pf_memo" ]]; then
        _pf_memo_age=$(( $(date +%s) - $(stat -c %Y "$_pf_memo" 2>/dev/null || echo 0) ))
        if (( _pf_memo_age >= 0 && _pf_memo_age < _pf_ttl )); then
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: PASS — model '${_pf_model}' accepted ${_pf_memo_age}s ago (remembered for ${_pf_ttl}s; no codex call)" | tee -a "$log_file"
            return 0
        fi
    fi

    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: validating model '${_pf_model}' with ${PROVIDER_CLI}" | tee -a "$log_file"

    # Build a minimal codex invocation.
    # --json: emit JSONL event stream (error events are detectable)
    # --dangerously-bypass-approvals-and-sandbox: required for non-interactive run
    local _pf_cmd
    _pf_cmd=(codex exec)
    if [[ -n "$selected_model" ]]; then
        _pf_cmd+=(-m "$selected_model")
    fi
    codex_append_thinking_args _pf_cmd "$log_file"
    _pf_cmd+=(--json --dangerously-bypass-approvals-and-sandbox "ok")
    if (( _pf_timeout > 0 )); then
        _pf_cmd=(timeout -k 5 "$_pf_timeout" "${_pf_cmd[@]}")
    fi

    # Write the JSONL output to a temp file so the scan below reads it by
    # path.
    local _pf_jsonl_file _pf_exit
    _pf_jsonl_file="$(mktemp "$(pgai_temp_dir)/pf_jsonl.XXXXXX" 2>/dev/null || echo "")"
    _pf_exit=0

    if [[ -n "$_pf_jsonl_file" ]]; then
        # Capture stdout (JSONL stream) to temp file; route stderr to log.
        set +e
        "${_pf_cmd[@]}" </dev/null >"$_pf_jsonl_file" 2>>"$log_file"
        _pf_exit=$?
        set -e
    else
        # Cannot create temp file — fall back to in-memory capture.
        local _pf_output
        set +e
        _pf_output="$("${_pf_cmd[@]}" </dev/null 2>>"$log_file")"
        _pf_exit=$?
        set -e
        # Copy it into a file under the kanban temp root so the scan below is uniform.
        # printf '%s' writes the output as captured: echo would add a newline,
        # turning "no output" into one blank line.
        _pf_jsonl_file="$(printf '%s' "$_pf_output" | pp_run_ops pgai_agent_kanban.lib.codex_provider capture-stdin 2>/dev/null || echo "")"
    fi

    # Scan the whole JSONL stream: a turn.completed passes; otherwise an error or
    # turn.failed event fails with the first such event's message; with neither, a
    # non-zero exit fails whether the CLI printed nothing, only plain text,
    # or only progress events. Prints the failure message, or nothing when
    # the model was accepted.
    local _pf_error_msg=""
    _pf_error_msg="$(pp_run_ops pgai_agent_kanban.lib.codex_provider preflight-error \
        "$_pf_model" "$_pf_exit" "${_pf_jsonl_file:-}")" || true

    rm -f "${_pf_jsonl_file:-}" 2>/dev/null || true

    # timeout(1) exits 124 when it stopped the call, 137 when the SIGKILL
    # follow-up was needed.
    if (( _pf_timeout > 0 )) && [[ "$_pf_exit" == "124" || "$_pf_exit" == "137" ]]; then
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — ${PROVIDER_CLI} did not answer within ${_pf_timeout}s (model '${_pf_model}'); stopped it, no task is dispatched this wake" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_FAILURE="timeout"
        codex_key_provider_advice timeout "$log_file" && return 1
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: check that '${PROVIDER_CLI} exec' runs non-interactively (network, codex login), or raise [wake] model_preflight_timeout_seconds" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_REMEDY="${PROVIDER_CLI} login status"
        return 1
    fi

    if [[ -n "$_pf_error_msg" ]] && codex_is_limit_error "$_pf_error_msg"; then
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — ${PROVIDER_CLI} reported a usage or rate limit, not a model problem: ${_pf_error_msg#*rejected by codex: }" | tee -a "$log_file"
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: no task is dispatched this wake; the next firing retries once the limit resets (the model config needs no change)" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_FAILURE="limit"
        return 1
    fi

    if [[ -n "$_pf_error_msg" ]] && codex_is_cli_unavailable_error "$_pf_error_msg"; then
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — the ${PROVIDER_CLI} CLI could not run, not a model problem: ${_pf_error_msg#*rejected by codex: }" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_FAILURE="cli"
        codex_key_provider_advice cli "$log_file" && return 1
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: install the ${PROVIDER_CLI} CLI (npm install -g @openai/codex) or log in with '${PROVIDER_CLI} login', then retry; the model config needs no change" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_REMEDY="${PROVIDER_CLI} login  # when 'command -v ${PROVIDER_CLI}' prints nothing, install it first: npm install -g @openai/codex"
        return 1
    fi

    # An error that is not about the model is the provider's, not the config's: one the
    # signature table classes transient (a 5xx, an overload) passes like a limit; any
    # other that names neither "model" nor the model asks to check the network and login.
    if [[ -n "$_pf_error_msg" && "$_pf_error_msg" == *"rejected by codex: "* ]]; then
        local _pf_reason="${_pf_error_msg#*rejected by codex: }"
        # shellcheck source=scripts/lib/provider_signatures.sh
        declare -F provider_signature_is >/dev/null 2>&1 || source "${SCRIPT_DIR}/../lib/provider_signatures.sh"
        if provider_signature_is transient "$_pf_reason"; then
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — ${PROVIDER_CLI} reported a passing provider error, not a model problem (model '${_pf_model}'): ${_pf_reason}" | tee -a "$log_file"
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: no task is dispatched this wake; the next firing checks again (the model config needs no change)" | tee -a "$log_file"
            PROVIDER_PREFLIGHT_FAILURE="limit"
            return 1
        fi
        local _pf_lc="${_pf_reason,,}" _pf_model_lc="${_pf_model,,}"
        if [[ ! "$_pf_lc" =~ (^|[^a-z])model ]] \
            && [[ -z "$_pf_model" || "$_pf_model" == "unknown" || "$_pf_lc" != *"$_pf_model_lc"* ]]; then
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — ${PROVIDER_CLI} reported an error that names no model, not a model problem (model '${_pf_model}'): ${_pf_reason}" | tee -a "$log_file"
            PROVIDER_PREFLIGHT_FAILURE="provider"
            codex_key_provider_advice provider "$log_file" && return 1
            echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: check the network and that '${PROVIDER_CLI} exec' runs non-interactively (codex login), then retry; the model config needs no change" | tee -a "$log_file"
            PROVIDER_PREFLIGHT_REMEDY="${PROVIDER_CLI} login status"
            return 1
        fi
    fi

    if [[ -n "$_pf_error_msg" ]]; then
        local _pf_cfg="${KANBAN_ROOT:-${PGAI_AGENT_KANBAN_ROOT_PATH:-${TEAM_ROOT:-}}}"
        _pf_cfg="${_pf_cfg:+${_pf_cfg}/}kanban.cfg"
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: FAIL — ${_pf_error_msg}" | tee -a "$log_file"
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: fix the model: set [models.${PROVIDER_NAME}] ${AGENT:-wake} (or default) in ${_pf_cfg} to a model ${PROVIDER_CLI} accepts, or export PGAI_${AGENT^^}_MODEL, then retry" | tee -a "$log_file"
        PROVIDER_PREFLIGHT_FAILURE="rejected"
        return 1
    fi

    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): model-preflight: PASS — model '${_pf_model}' accepted" | tee -a "$log_file"
    if (( _pf_ttl > 0 )); then
        mkdir -p "$(dirname "$_pf_memo")" 2>/dev/null && : > "$_pf_memo" 2>/dev/null || true
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _PROVIDER_CODEX_STACK_KEY_NOTED — set once codex_note_stack_key_ignored has
# logged its line in this process, so a wake batch (one process, one
# preflight per project chain) carries the line once.
# ---------------------------------------------------------------------------
_PROVIDER_CODEX_STACK_KEY_NOTED=""

# ---------------------------------------------------------------------------
# codex_note_stack_key_ignored <log_file>
#
# When [providers] stack_in_system_prompt reads true
# (config_loader.sh's config_stack_in_system_prompt_enabled), logs one line
# saying the Codex provider ignores it, the first time this process asks.
# Codex has no subagent system-prompt flag, so its dispatch is the same
# with the key true or false: the role agent reads its governance stack
# itself. A false, absent or invalid key, or a caller that has not sourced
# config_loader.sh, logs nothing.
# ---------------------------------------------------------------------------
codex_note_stack_key_ignored() {
    local log_file="${1:-/dev/stderr}"
    [[ -n "$_PROVIDER_CODEX_STACK_KEY_NOTED" ]] && return 0
    declare -F config_stack_in_system_prompt_enabled >/dev/null 2>&1 || return 0
    [[ "$(config_stack_in_system_prompt_enabled)" == "true" ]] || return 0
    _PROVIDER_CODEX_STACK_KEY_NOTED=1
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): [providers] stack_in_system_prompt = true is ignored by the ${PROVIDER_NAME} provider; the role agent reads its governance stack itself" | tee -a "$log_file"
    return 0
}

# Set once codex_append_thinking_args has logged its mapping line in this
# process, so a wake batch carries the line once.
_PROVIDER_CODEX_THINKING_NOTED=""

# ---------------------------------------------------------------------------
# codex_append_thinking_args <array name> <log_file>
#
# [providers] llm_thinking_enabled on Codex. The codex CLI has no switch
# that turns reasoning off (model_reasoning_effort takes levels only), so
# "false" (config_llm_thinking_enabled) maps to the options that keep
# reasoning content out of the response: appends
# -c model_reasoning_summary=none -c hide_agent_reasoning=true to the named
# command array, and logs one line naming the key and the mapping the first
# time this process does so. A true, absent or invalid key, or a caller
# that has not sourced config_loader.sh, appends and logs nothing.
# ---------------------------------------------------------------------------
codex_append_thinking_args() {
    local -n _cta_cmd="$1"
    local log_file="${2:-/dev/stderr}"
    declare -F config_llm_thinking_enabled >/dev/null 2>&1 || return 0
    [[ "$(config_llm_thinking_enabled)" == "false" ]] || return 0
    _cta_cmd+=(-c model_reasoning_summary=none -c hide_agent_reasoning=true)
    [[ -n "$_PROVIDER_CODEX_THINKING_NOTED" ]] && return 0
    _PROVIDER_CODEX_THINKING_NOTED=1
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): [providers] llm_thinking_enabled = false maps on the ${PROVIDER_NAME} provider to -c model_reasoning_summary=none -c hide_agent_reasoning=true (${PROVIDER_CLI} has no switch that turns reasoning off)" | tee -a "$log_file"
    return 0
}

# ---------------------------------------------------------------------------
# codex_record_call_session <folder> <start time> <raw_output_file> <task_id> <log_file>
#
# Once a prompt-file call has ended, puts the session id its stream named
# (the thread.started thread id, the same value as the call's tokens.json
# session_id) on the call's line of the session ids file in <folder>: the
# line provider_dispatch wrote with an empty id and <start time>. A stream
# that names none, or no <raw_output_file>, gives the id "unknown" and one
# log line. A line that cannot be filled is a WARNING line, never a failure.
# ---------------------------------------------------------------------------
codex_record_call_session() {
    local folder="$1" started="$2" stream="$3" task_id="$4" log_file="${5:-/dev/stderr}" _crs_file _crs_id
    _crs_file="$(dispatch_prompt_sessions_file "$folder")"
    if ! _crs_id="$(pp_run_ops pgai_agent_kanban.lib.codex_provider record-session \
        "$_crs_file" "$started" "$stream" 2>>"$log_file")"; then
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: WARNING: could not record this call's session id in ${_crs_file}; its line keeps an empty id" | tee -a "$log_file" >&2
    elif [[ "$_crs_id" == "unknown" ]]; then
        echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: the ${PROVIDER_CLI} stream named no session id; this call's line in ${_crs_file} reads unknown" | tee -a "$log_file"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# codex_preflight_pass_memo <model>
#
# Path of the memo a model-preflight PASS leaves for <model>, under the
# framework temp root (temp.sh's pgai_temp_dir, never bare /tmp):
#   <temp root>/provider_codex/preflight_pass.<model>
# Its mtime is when the PASS happened; provider_model_preflight trusts it
# for MODEL_PREFLIGHT_TTL_SECONDS. Each byte of the model name outside
# [A-Za-z0-9._-] is written as %XX, so two names never share one memo.
# ---------------------------------------------------------------------------
codex_preflight_pass_memo() {
    local LC_ALL=C _name="${1:-unknown}" _key="" _i _c
    for (( _i = 0; _i < ${#_name}; _i++ )); do
        _c="${_name:_i:1}"
        [[ "$_c" == [A-Za-z0-9._-] ]] || printf -v _c '%%%02X' "'$_c"
        _key+="$_c"
    done
    printf '%s/provider_codex/preflight_pass.%s' "$(pgai_temp_dir)" "$_key"
}

# ---------------------------------------------------------------------------
# codex_is_limit_error <text>
#
# True when <text> -- a codex error event's message -- reports a usage,
# rate or quota limit (HTTP 429, "rate limit", "usage limit", "too many
# requests", "quota") rather than a problem with the model itself.
# ---------------------------------------------------------------------------
codex_is_limit_error() {
    grep -qiE 'rate[ _-]?limit|usage[ _-]?limit|too many requests|quota|(^|[^0-9])429([^0-9]|$)' <<< "${1:-}"
}

# ---------------------------------------------------------------------------
# codex_is_cli_unavailable_error <text>
#
# True when <text> -- a preflight failure message from the codex_provider
# scan -- says the codex CLI itself could not run rather than that the
# model was refused: the scan's "codex exited N with no output" (a missing
# command, a crash, a CLI that prints nothing) or "codex exited N with no
# JSON output" (a non-zero exit printing only plain text), or an error event
# whose message reports a missing login or credentials ("not logged in",
# "login", "unauthorized", "authentication", "API key", "credentials",
# HTTP 401). Only the event's own message is matched, never the model name
# quoted before it.
# ---------------------------------------------------------------------------
codex_is_cli_unavailable_error() {
    local text="${1:-}"
    [[ "$text" =~ ^codex\ exited\ [0-9]+\ with\ no\ (JSON\ )?output ]] && return 0
    [[ "$text" == *"rejected by codex: "* ]] || return 1
    grep -qiE 'not[ _-]?logged[ _-]?in|log[ _-]?in|unauthori[sz]ed|authenticat|api[ _-]?key|credential|(^|[^0-9])401([^0-9]|$)' \
        <<< "${text#*rejected by codex: }"
}

# ---------------------------------------------------------------------------
# codex_read_model_from_config
# Read the configured model from the Codex CLI's config.toml: under
# $CODEX_HOME when it is set and non-empty, otherwise ~/.codex -- the same
# directory pgai_agent_kanban.lib.provider_home resolves the codex homes in.
# Echoes the model string (e.g. "gpt-5.3-codex") or "unknown" on failure.
# Never exits non-zero — always returns a usable string.
# ---------------------------------------------------------------------------
codex_read_model_from_config() {
    local config_file="${CODEX_HOME:-${HOME}/.codex}/config.toml"
    if [[ ! -f "$config_file" ]]; then
        echo "unknown"
        return 0
    fi
    # Parse model = "..." or model = '...' from TOML.
    local model_value
    model_value="$(pp_run_ops pgai_agent_kanban.lib.codex_provider config-model "$config_file" 2>/dev/null)" \
        || model_value="unknown"
    echo "${model_value:-unknown}"
}

# ---------------------------------------------------------------------------
# codex_parse_jsonl_result <jsonl_file> <result_text_file>
#
# Parse the Codex JSONL event stream captured in <jsonl_file>.
# Writes the agent's text output to <result_text_file>.
# Prints a compact JSON usage record on stdout in the form:
#   {
#     "input_tokens": N,
#     "output_tokens": N,
#     "cache_read_input_tokens": N,     -- from Codex "cached_input_tokens"
#     "cache_creation_input_tokens": 0, -- always 0; not available in Codex
#     "session_id": "<thread id>"       -- the thread.started thread_id;
#   }                                      absent when the stream names none
#
# Returns:
#   0  — success; caller may read <result_text_file> and consume stdout
#   1  — no usage captured (missing or empty stream, no turn.completed
#        event, a malformed usage block); warning emitted on stderr; a
#        {"captured":false,"reason":"..."} record on stdout, carrying the
#        stream's session_id when the parser could read one
#
# The tokens.json schema for Codex uses the flat-token schema because Codex
# does not provide per-model cost breakdown (no modelUsage equivalent).
# cache_creation_input_tokens is always 0 because Codex does not expose it.
# cache_read_input_tokens maps from Codex's "cached_input_tokens".
#
# Note: Codex's "input_tokens" field includes cached tokens in the total.
# tokens.json stores the raw Codex "input_tokens" value as input_tokens (it
# includes cache reads, unlike a Claude record's); the pricers charge only
# input_tokens less cache_read_input_tokens at the input rate, so each cache
# read is priced once (pgai_agent_kanban.lib.provider_usage.fresh_input_tokens).
# ---------------------------------------------------------------------------
codex_parse_jsonl_result() {
    local jsonl_file="$1"
    local result_text_file="$2"

    if [[ -z "$jsonl_file" || -z "$result_text_file" ]]; then
        echo "provider_codex.sh: codex_parse_jsonl_result requires two arguments" >&2
        echo '{}'
        return 1
    fi

    if [[ ! -f "$jsonl_file" || ! -s "$jsonl_file" ]]; then
        echo "provider_codex.sh: WARNING: jsonl_file '${jsonl_file}' missing or empty — no usage captured" >&2
        printf '' > "$result_text_file" 2>/dev/null || true
        echo '{"captured":false,"reason":"agent exited without usage output (raw jsonl missing or empty)"}'
        return 1
    fi

    local parse_exit=0
    local usage_json
    usage_json="$(pp_run_ops pgai_agent_kanban.lib.codex_provider parse-jsonl \
        "$jsonl_file" "$result_text_file")" || parse_exit=$?

    if [[ $parse_exit -ne 0 ]]; then
        echo "provider_codex.sh: WARNING: codex_parse_jsonl_result failed (exit ${parse_exit})" >&2
        # The parser's own captured:false record names the reason and the
        # session; the fixed one stands in when it printed nothing.
        if [[ "$usage_json" == "{"* ]]; then
            echo "$usage_json"
        else
            echo '{"captured":false,"reason":"codex_parse_jsonl_result failed (parse error)"}'
        fi
        return 1
    fi

    echo "$usage_json"
    return 0
}

# ---------------------------------------------------------------------------
# provider_dispatch <prompt> <selected_model> <model_source> <selected_effort>
#                    <effort_source> <task_id> <log_file> <subagent>
#                    <raw_output_file>
#
# Build the Codex CLI invocation and run it. See provider_claude.sh's
# interface contract for the two output-routing modes selected by
# <raw_output_file>, and for <prompt>: the path of the first prompt file
# when [providers] prompt_files is on, else the body itself. Codex has no
# wrapper session, so there is no hand-over: a prompt-file call ends the
# command with `-` and gives the CLI the joined parts on stdin, so the body
# is in neither argv nor the argv dump, and appends a line with an empty
# session id and the call's start time to the session ids file beside the
# parts just before launch; once the call ends, that line gets the id the
# stream named, or "unknown" (codex_record_call_session). A body call puts
# the body last in argv with stdin /dev/null.
#
# Invocation: codex exec --json --dangerously-bypass-approvals-and-sandbox <prompt>
#             (prompt files: ... --dangerously-bypass-approvals-and-sandbox -)
# Optional:   -m <model> when selected_model is non-empty.
# Optional:   -c model_reasoning_effort=<value> when selected_effort is non-empty.
# Optional:   -c model_reasoning_summary=none -c hide_agent_reasoning=true when
#             [providers] llm_thinking_enabled is false (codex_append_thinking_args).
#
# Sets PROVIDER_AGENT_EXIT_CODE to the CLI exit code on return, and
# PROVIDER_OUTPUT_LOG_OFFSET to the log offset just after the argv dump.
# Leaves PROVIDER_SESSION_ID blank: the session id is the stream's thread id,
# which provider_parse_output hands the wake on its usage record. A signal
# the caller traps (the watchdog's SIGTERM) ends the wait early; the CLI is
# then waited for again until it exits, so the stream and exit status are
# final before the parse reads them.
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
  PROVIDER_SESSION_ID=""   # the stream's thread id arrives on the usage record

  # A prompt-file call reads the body from the parts on stdin (see this
  # function's header); a body call reads nothing from stdin.
  local _pd_prompt_files=false
  dispatch_prompt_is_first_part "$prompt" && _pd_prompt_files=true

  # Build codex invocation
  # Usage: codex exec [OPTIONS] <PROMPT>
  local codex_cmd
  codex_cmd=(codex exec)

  if [[ -n "${selected_model:-}" ]]; then
    echo "[$(date -Iseconds)] wake(${AGENT}): model: ${selected_model} (from ${model_source})" | tee -a "$log_file"
    codex_cmd+=(-m "${selected_model}")
  else
    echo "[$(date -Iseconds)] wake(${AGENT}): model: ${model_source}" | tee -a "$log_file"
  fi

  # model_reasoning_effort config override: appended only when a non-empty
  # reasoning-effort value was resolved (config_loader.sh's
  # resolve_role_effort — [providers] llm_effort cfg or PGAI_<ROLE>_EFFORT
  # env). Absent effort appends no override at all, preserving today's
  # assembled command byte-identically. Codex has no dedicated --effort
  # flag, so the value is set via the CLI's `-c key=value` config-override
  # mechanism. Positioned immediately after -m, consistent with the model
  # flag's ordering before --json.
  if [[ -n "${selected_effort:-}" ]]; then
    echo "[$(date -Iseconds)] wake(${AGENT}): effort: ${selected_effort} (from ${effort_source})" | tee -a "$log_file"
    codex_cmd+=(-c "model_reasoning_effort=${selected_effort}")
  fi
  codex_append_thinking_args codex_cmd "$log_file"

  # --json: emit JSONL event stream to stdout
  # --dangerously-bypass-approvals-and-sandbox: run non-interactively
  codex_cmd+=(--json --dangerously-bypass-approvals-and-sandbox)

  # The prompt is the last positional argument: `-` (read it from stdin) for
  # a prompt-file call, the body itself otherwise.
  local _pd_started=""
  if [[ "$_pd_prompt_files" == "true" ]]; then
    codex_cmd+=(-)
    _pd_started="$(date -Iseconds)"
    if ! dispatch_prompt_record_session "$(dirname "$prompt")" "" "$_pd_started" 2>/dev/null; then
      echo "[$(date -Iseconds)] wake(${AGENT}): task ${task_id}: WARNING: could not append this call to $(dispatch_prompt_sessions_file "$(dirname "$prompt")")" | tee -a "$log_file" >&2
      _pd_started=""
    fi
  else
    codex_cmd+=("$prompt")
  fi

  set +e
  if [[ -n "$raw_output_file" ]]; then
    # Debug: log codex_cmd contents before invocation
    {
      echo "[token_capture] codex_cmd array (${#codex_cmd[@]} elements):"
      local _tc_i
      for _tc_i in "${!codex_cmd[@]}"; do
        echo "  [${_tc_i}]: ${codex_cmd[$_tc_i]}"
      done
    } >>"$log_file" 2>/dev/null || true

    # Stream separation: route stdout (JSONL) to the raw-output file, stderr
    # to the log. Backgrounded (rather than run in the foreground) so this
    # invocation's own pid ($!) can be recorded as task_id's dispatch-
    # liveness record (task_liveness_record, wake_task_state.sh) before
    # waiting on it: the reconciliation sweeps later ask "is this task's
    # agent still running" by probing THIS pid specifically (kill -0),
    # never by `pgrep -f "$task_id"` substring-searching every process on
    # the host. Recorded identically to provider_claude.sh's own
    # provider_dispatch -- same shared helper, same holder/pid/op/task
    # fields -- so both provider libs answer the same liveness question
    # the same way. The log offset is taken after the dump, just before
    # launch: everything past it is the CLI's own output, which the safeguard
    # retry reads (wake_driver_invoke.sh).
    PROVIDER_OUTPUT_LOG_OFFSET="$(wc -c < "$log_file" 2>/dev/null || echo 0)"
    if [[ "$_pd_prompt_files" == "true" ]]; then
      ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${codex_cmd[@]}" ) < <(dispatch_prompt_read_body "$prompt") >"$raw_output_file" 2>>"$log_file" &
    else
      ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${codex_cmd[@]}" ) </dev/null >"$raw_output_file" 2>>"$log_file" &
    fi
  else
    # No raw-output file (caller could not create temp files) — merge
    # stdout+stderr and append to the log directly. A live `cmd | tee`
    # pipeline would make $! name tee's pid rather than codex's, and the
    # dispatch-liveness record below must name the actual CLI process, so
    # this degraded path forgoes the previous live-tee-to-stdout narration
    # (the invocation is still fully visible in the log file, just not
    # streamed live) in exchange for a genuine, checkable dispatch pid.
    PROVIDER_OUTPUT_LOG_OFFSET="$(wc -c < "$log_file" 2>/dev/null || echo 0)"
    if [[ "$_pd_prompt_files" == "true" ]]; then
      ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${codex_cmd[@]}" ) < <(dispatch_prompt_read_body "$prompt") >>"$log_file" 2>&1 &
    else
      ( cd "${PROVIDER_WORK_DIR:-.}" && exec "${codex_cmd[@]}" ) </dev/null >>"$log_file" 2>&1 &
    fi
  fi
  # $! is the CLI's own pid (the subshell execs it), also when its stdin is
  # the process substitution.
  local _pd_dispatch_pid=$!
  # Best-effort: task_liveness_record may be undefined when this function
  # is exercised by a narrower test harness that sources provider_codex.sh
  # without wake_task_state.sh -- see that function's own header for the
  # conservative "undetermined" default a missing record degrades to.
  if declare -F task_liveness_record >/dev/null 2>&1; then
    task_liveness_record "$task_id" "$PROVIDER_NAME" "$_pd_dispatch_pid" "dispatch" || true
  fi
  wait "$_pd_dispatch_pid"
  PROVIDER_AGENT_EXIT_CODE=$?
  while (( PROVIDER_AGENT_EXIT_CODE > 128 )) && kill -0 "$_pd_dispatch_pid" 2>/dev/null; do
    wait "$_pd_dispatch_pid"
    PROVIDER_AGENT_EXIT_CODE=$?
  done
  if [[ -n "$_pd_started" ]]; then
    codex_record_call_session "$(dirname "$prompt")" "$_pd_started" "$raw_output_file" "$task_id" "$log_file"
  fi
  set -e
}

# ---------------------------------------------------------------------------
# provider_parse_output <raw_output_file> <result_text_file> [selected_model]
#
# Parse the Codex JSONL event stream captured by provider_dispatch. Thin
# wrapper over codex_parse_jsonl_result, with one addition: Codex never
# includes the model identifier in its JSONL stream, so when the caller did
# not pin a model (<selected_model> empty), this function resolves it from
# ~/.codex/config.toml and threads it through as "canonical_model_id" on the
# usage record — the same optional field provider_claude.sh documents,
# picked up by wake_driver_invoke.sh's _wd_run_provider_and_capture_tokens
# for tokens.json pricing lookups instead of falling back to "unknown".
# The record's "session_id" (the stream's thread id, on a captured:false
# record too) is how the call's session id reaches the wake: Codex learns
# it only from its own output, so the driver records it as the call's id
# (PROVIDER_SESSION_ID is blank) in the call's tokens.json entry and the
# dispatch ledger's returned record.
# ---------------------------------------------------------------------------
provider_parse_output() {
  local raw_output_file="$1"
  local result_text_file="$2"
  local selected_model="${3:-}"

  local usage_json parse_exit=0
  usage_json="$(codex_parse_jsonl_result "$raw_output_file" "$result_text_file")"
  parse_exit=$?

  if [[ $parse_exit -eq 0 && -z "$selected_model" ]]; then
    local _codex_model
    _codex_model="$(codex_read_model_from_config 2>/dev/null || echo "unknown")"
    if [[ -n "$_codex_model" && "$_codex_model" != "unknown" ]]; then
      usage_json="$(pp_run_ops pgai_agent_kanban.lib.codex_provider stamp-model \
        "$usage_json" "$_codex_model")"
    fi
  fi

  echo "$usage_json"
  return $parse_exit
}

# ---------------------------------------------------------------------------
# provider_dispatch_refused <task_id>
#
# Codex side of the fifth interface function (see provider_claude.sh's
# header): no Codex output signature is classified as "the CLI refused the
# dispatch before any work began" today, so this always answers 1 and the
# driver's ordinary post-exit classification applies to every Codex run.
# ---------------------------------------------------------------------------
provider_dispatch_refused() {
  return 1
}
