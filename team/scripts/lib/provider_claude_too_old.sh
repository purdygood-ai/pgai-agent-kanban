#!/usr/bin/env bash
# team/scripts/lib/provider_claude_too_old.sh
#
# The Claude CLI refusing a model it is too old for. Sourced by
# provider_claude.sh (after its other libs), whose provider_dispatch calls
# claude_refuse_if_cli_too_old after a non-zero exit and whose
# provider_model_preflight reads the record that refusal leaves; kept in its
# own file so the provider lib stays under the engine-decomposition line
# ceiling (team/scripts/lint_engine_size_dupe.py).
#
# Dependencies: claude_cli_version and _claude_dispatch_output
# (provider_claude.sh), pgai_temp_dir (temp.sh), pgai_emit_error_contract
# (error_contract.sh); PROVIDER_CLI and AGENT from the caller. No inline
# Python.

# ---------------------------------------------------------------------------
# claude_cli_too_old_for_model <text>
#
# The CLI-too-old-for-model signature, named once. When <text> — one
# dispatch's provider output — carries it, prints "<installed> <required>"
# (each "unknown" when the text did not name it) and returns 0; returns 1
# and prints nothing otherwise. Only the CLI's own lines qualify, either of
# the pair on its own, alone or inside the JSON result:
#
#   [claude-code:unrecognized_model] {"model":"...","query_source":"sdk"}
#   API Error: 400 Claude Code 2.1.276 does not support this model;
#   version 2.1.280 or newer is required.
#
# The bare words "does not support this model" (a session's own answer may
# hold them) do not, nor does a transient provider error (5xx, overloaded,
# rate limit), a safeguard refusal, or any other 400 — those keep their own
# handling.
# ---------------------------------------------------------------------------
claude_cli_too_old_for_model() {
    local _text="${1:-}"
    [[ -n "$_text" ]] || return 1
    if ! grep -qiE 'claude-code:unrecognized_model|Claude[[:space:]]+Code[[:space:]]+v?[0-9]+\.[0-9]+\.[0-9]+[[:space:]]+does[[:space:]]+not[[:space:]]+support[[:space:]]+this[[:space:]]+model' <<< "$_text"; then
        return 1
    fi
    local _installed _required
    _installed="$(printf '%s' "$_text" | grep -oiE 'Claude Code[[:space:]]+[0-9]+\.[0-9]+\.[0-9]+' | head -n1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
    _required="$(printf '%s' "$_text" | grep -oiE 'version[[:space:]]+[0-9]+\.[0-9]+\.[0-9]+[[:space:]]+or[[:space:]]+newer' | head -n1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' || true)"
    printf '%s %s' "${_installed:-unknown}" "${_required:-unknown}"
    return 0
}

# ---------------------------------------------------------------------------
# claude_required_cli_memo <model> / claude_dispatch_refusal_memo <task_id>
#
# Paths of the memo files a CLI-too-old refusal leaves under the framework
# temp root (temp.sh's pgai_temp_dir, never bare /tmp):
#   required_cli_version.<model> — one per refused model (characters other
#                                  than A-Z a-z 0-9 . _ - become _, an empty
#                                  model is "default"), one line read by
#                                  provider_model_preflight on later wakes
#                                  so the refusal moves ahead of dispatch:
#                                  "<model><TAB><required-version>", or
#                                  "<model><TAB>unknown<TAB><refused-version>"
#                                  when the CLI named no required version
#   dispatch_refused.<task_id>   — the per-task flag provider_dispatch_refused
#                                  answers from; cleared at each dispatch
# The model stays the record's first field, so two models whose names give
# the same file name are still told apart.
# ---------------------------------------------------------------------------
claude_required_cli_memo() {
    local _key="${1:-}"
    _key="${_key//[^A-Za-z0-9._-]/_}"
    printf '%s/provider_claude/required_cli_version.%s' "$(pgai_temp_dir)" "${_key:-default}"
}

claude_dispatch_refusal_memo() {
    printf '%s/provider_claude/dispatch_refused.%s' "$(pgai_temp_dir)" "${1:-none}"
}

# ---------------------------------------------------------------------------
# claude_refuse_if_cli_too_old <task_id> <selected_model> <log_file>
#                               <log_offset> <raw_output_file>
#
# BLOCK-WORTHY (verification unable to run, SOP "Gates and Refusals"): the
# installed CLI cannot run the model at all, so no agent ran and
# dispatching it again changes nothing until the CLI is updated. No task
# state is written here: the driver decides it (wd_finalize_task). A
# refusal of the role's own model returns the task to BACKLOG uncounted and
# ends the wake's dispatching, and provider_model_preflight refuses ahead
# of dispatch on later wakes while the record holds; a refusal of a task's
# own model counts toward that task's zero-progress bound.
#
# Reads the output this one dispatch produced — the stderr appended to
# <log_file> past <log_offset> plus the stdout captured in
# <raw_output_file> (either stream may carry the signature) — and, when it
# carries the CLI-too-old-for-model signature, narrates the dual-channel
# refusal into <log_file> and stderr, leaves both memo files, and returns
# 0. When the output names no required version, the record holds the
# version `claude --version` reports now (the one extra call, made only
# then), so the preflight refuses only while that version is installed.
# Returns 1 silently for any other output.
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

    local _memo _record _needs
    _memo="$(claude_required_cli_memo "$selected_model")"
    printf -v _record '%s\t%s' "$selected_model" "$_required"
    _needs="needs CLI ${_required} or newer"
    if [[ "$_required" == "unknown" ]]; then
        local _refused
        _refused="$(claude_cli_version)"
        [[ -n "$_refused" || "$_installed" == "unknown" ]] || _refused="$_installed"
        _installed="${_refused:-$_installed}"
        _record="${_record}"$'\t'"${_refused}"
        _needs="is not supported by CLI ${_installed}, which named no required version"
    fi
    mkdir -p "${_memo%/*}" 2>/dev/null || true
    printf '%s\n' "$_record" > "$_memo" 2>/dev/null || true
    : > "$(claude_dispatch_refusal_memo "$task_id")" 2>/dev/null || true

    local _why="version ${_required} or newer is required"
    [[ "$_required" != "unknown" ]] \
        || _why="it named no required version, so dispatch on this model waits until the installed CLI is no longer ${_installed}"
    echo "[$(date -Iseconds)] wake(${AGENT:-wake}): task ${task_id}: ${PROVIDER_CLI} CLI ${_installed} refused the dispatch before any work began — model '${_model}' ${_needs} (infrastructure condition, not task progress)" | tee -a "$log_file" >&2
    local _refusal
    # CENSUS-ANCHOR: provider-claude-01
    _refusal="$(pgai_emit_error_contract \
        "provider-claude-cli-too-old-for-model" \
        "task ${task_id}: the installed Claude Code CLI ${_installed} does not support the model '${_model}'; ${_why}. The provider refused before any work began, so this dispatch is an infrastructure condition, not task progress." \
        "claude update && claude --version" 2>&1)"
    printf '%s\n' "$_refusal" | tee -a "$log_file" >&2
    return 0
}
