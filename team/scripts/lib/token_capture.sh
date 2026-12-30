#!/usr/bin/env bash
# team/scripts/lib/token_capture.sh
# Token usage capture and aggregation helper for pgai-agent-kanban.
#
# Source this file to get the token_capture_* functions in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/token_capture.sh"
#
# -------------------------------------------------------------------------
# HOW TOKEN DATA IS EXTRACTED FROM claude -p
# -------------------------------------------------------------------------
# Chosen approach: --output-format json (selected over alternatives below)
#
# Claude CLI (version 2.1+) supports --output-format <format> with -p.
# When format is "json", the CLI emits a single JSON object on stdout:
#   {
#     "type": "result",
#     "result": "<agent text output>",
#     "usage": {
#       "input_tokens": N,
#       "output_tokens": N,
#       "cache_creation_input_tokens": N,
#       "cache_read_input_tokens": N,
#       ...
#     },
#     "total_cost_usd": N,
#     "modelUsage": {
#       "claude-opus-4-8": {
#         "inputTokens": N,
#         "outputTokens": N,
#         "cacheReadInputTokens": N,
#         "cacheCreationInputTokens": N,
#         "costUSD": N
#       },
#       ...
#     },
#     ...
#   }
#
# This is a single-pass, structured signal — no regex parsing, no stderr
# scraping. The "result" field contains the exact text the agent produced,
# so switching to JSON mode does not lose any agent output (we extract
# and tee the result field separately).
#
# Alternatives considered and rejected:
#   --output-format stream-json  — multiple lines, more complex to parse;
#       the last line's "usage" block would work but stream-json requires
#       buffering the entire output before usage is available anyway.
#   --verbose / --show-usage    — not present in claude 2.1; no stable flag.
#   stderr parsing              — brittle; format undocumented and changes.
#   text output + regex         — would miss cache_creation_input_tokens and
#       other fields unless claude prints them explicitly (it does not in text mode).
#
# The approach: the caller (wake/claude.sh) passes --output-format json
# to the claude_cmd array. token_capture_parse_result extracts the text
# result (for logging) and the usage block (for tokens.json). If parsing
# fails for any reason, token_capture_merge_into_task_artifacts is called
# with an empty record and emits a single warning line — the wake chain
# continues unaffected.
#
# -------------------------------------------------------------------------
# SCHEMA: tokens.json
# -------------------------------------------------------------------------
# One writer: pgai_agent_kanban.lib.token_capture write-tokens
# (write_tokens_record), reached through pp_run_ops. It writes by temp file
# and rename, so a reader, or a merge interrupted before the rename, sees
# the previous file whole. An existing file that cannot be read, is not
# JSON or is not a JSON object is renamed to tokens.json.unreadable-<n>
# (the first free n), named in one stderr line, and the new file holds only
# the new call.
#
# {
#   "provider":       "claude",
#   "agent":          "cm",
#   "rc_version":     "v0.24.3",
#   "invocations":    2,
#   "elapsed_seconds": 90,
#   "timestamp":      "2026-05-17T03:24:46Z",
#   "total_cost_usd": 0.027,
#   "model_usage": {
#     "claude-opus-4-8": {
#       "input_tokens": 12,
#       "output_tokens": 14,
#       "cache_creation_input_tokens": 0,
#       "cache_read_input_tokens": 52366,
#       "cost_usd": 0.026593
#     },
#     "claude-haiku-4-5-20251001": {
#       "input_tokens": 686,
#       "output_tokens": 26,
#       "cache_creation_input_tokens": 0,
#       "cache_read_input_tokens": 0,
#       "cost_usd": 0.000816
#     }
#   },
#   "dispatches": [
#     {
#       "session_id":      "6f1c...",     -- null when not given
#       "provider":        "claude",
#       "exit_code":       0,             -- null when not given
#       "killed":          false,
#       "elapsed_seconds": 60,
#       "cost_source":     "cli",         -- cli | session-record | estimated | none
#       "wrapper":      {"turns": 3, "input": 12, "output": 40, "cache_read": 900,
#                        "cache_write_5m": 0, "cache_write_1h": 2048, "cost_usd": 0.004},
#       "role_agent":   {...same seven figures...},
#       "other_agents": {...same seven figures...}
#     },
#     ...one entry per provider call, oldest first
#   ]
# }
#
# The top-level keys are totals over every call: total_cost_usd and each
# model_usage figure are summed, invocations counts calls, elapsed_seconds
# sums them; provider, agent and timestamp are the latest call's.
# dispatches is appended to and never rewritten: each earlier entry is
# copied unchanged. An entry's part objects are the session reader's
# (pgai_agent_kanban.lib.claude_session_usage) wrapper, role_agent and
# other_agents figures; a figure the caller does not give is null. A
# captured call with no reader report whose usage record carries token
# counts and no cost field (codex) fills role_agent with its input, output
# and cache_read counts and their cost priced from token_pricing.json
# (cost_source estimated), the other parts zero, turns and the cache-write
# split null. An old-shape file (no dispatches key) keeps its totals and
# starts the list.
#
# Legacy (flat) schema: when the CLI response lacks total_cost_usd or
# modelUsage (older CLI builds), token_capture_parse_result sets
# total_cost_usd=null and model_usage=null in the usage record, and the
# merge writes top-level model, input_tokens, output_tokens,
# cache_creation_input_tokens and cache_read_input_tokens (summed) in place
# of total_cost_usd and model_usage, so historical files remain readable.
# When the two schemas meet in one task (its calls ran on two providers),
# the flat side is converted to the per-model schema before summing, its
# cost priced from token_pricing.json, so the totals keep every call. A
# call that reports no tokens -- no model_usage and every count 0, such as
# a claude response that errored before any model answered -- leaves a
# per-model record per-model: model_usage is unchanged and total_cost_usd
# grows only by the call's own cost.
#
# A failed call (usage record {"captured":false,"reason":"..."}) merges like
# any other: captured:false and reason lead the record and describe that
# call only -- the next captured merge drops them. Its usage, if any, is
# summed; it never zeroes a total and never removes an entry.
#
# Optional "effort" field: when a caller passes a non-empty effort value to
# token_capture_merge_into_task_artifacts (the reasoning-effort in force for
# the invocation, e.g. "high"), it is written as a top-level "effort" key
# after the totals, in every shape. The key is entirely OMITTED (not null,
# not "") when no invocation for a task ever supplies an effort value. When
# one invocation for a task supplies effort and a later invocation for the
# same task omits it, the previously recorded value is preserved rather
# than cleared.
#
# -------------------------------------------------------------------------
# FUNCTIONS
# -------------------------------------------------------------------------
#   token_canonicalize_model <model_name>
#       Maps a model shortname (opus, sonnet, haiku) to the canonical model ID
#       (claude-opus-4-8, claude-sonnet-4-6, claude-haiku-4-5-20251001).
#       If the input is already a canonical ID (contains a dash), it is echoed
#       unchanged. If the input is an unrecognised shortname, emits a loud
#       warning on stderr and returns 1 (non-zero exit). Callers that need a
#       hard failure should check the return code; callers in best-effort paths
#       should treat a non-zero return as "use the raw value and warn."
#
#   token_record_model [<selected_model>]
#       Prints the one-line model id tokens.json records when the provider
#       named none: "unknown" with no model selected, else the canonical id,
#       or the unrecognised name unchanged (warning on stderr). Returns 0.
#
#   token_capture_parse_result <json_file> <result_text_file>
#       Reads the captured JSON from <json_file>, writes the agent's text
#       output to <result_text_file>, and prints a usage JSON record on
#       stdout. Returns 0 on success, 1 on parse failure (warning emitted).
#
#   token_capture_merge_into_task_artifacts <usage_record> <task_artifact_dir> \
#           <model> <provider> <agent> <elapsed_seconds> [<rc_version>] [<effort>] \
#           [<session_id>] [<exit_code>] [<killed>] [<session_usage_json>] [<cost_source>]
#       Merges a usage record (JSON string) into <task_artifact_dir>/tokens.json
#       and appends this call's dispatches entry. If tokens.json does not
#       exist, creates it. If it exists, sums the totals, increments
#       invocations, accumulates elapsed_seconds, and refreshes the
#       timestamp. On any error, emits a single warning and returns 0 (never
#       aborts the caller).
#
#       <rc_version> (optional, 7th arg): the RC version string to write as
#       rc_version in tokens.json (e.g. "v0.24.12"). Pass "none" when no RC is
#       in scope. If omitted, the field is left unchanged from an existing file
#       or set to "none" in a new file.
#
#       When the usage record contains total_cost_usd and model_usage (new CLI),
#       the per-model schema is written. When those fields are absent (old CLI),
#       the legacy schema (with top-level model/input_tokens/etc.) is written so
#       legacy environments continue to work unchanged.
#
# -------------------------------------------------------------------------
# DEPENDENCIES
# -------------------------------------------------------------------------
# The claude response parse and the tokens.json write are
# pgai_agent_kanban.lib.token_capture's parse-claude-json and write-tokens,
# reached through pp_run_ops, self-sourced below when the caller has not
# loaded it. python3 is assumed available; jq is not used.
# -------------------------------------------------------------------------

# The path helpers (path_builtins.sh), from this file's own directory --
# BASH_SOURCE[0] by parameter expansion, since the helpers are not defined
# yet -- then that directory as `dirname` prints it.
_TOKEN_CAPTURE_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_TOKEN_CAPTURE_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _TOKEN_CAPTURE_LIB_DIR="."
# shellcheck source=scripts/lib/path_builtins.sh
source "${_TOKEN_CAPTURE_LIB_DIR}/path_builtins.sh"
path_dirname_into _TOKEN_CAPTURE_LIB_DIR "${BASH_SOURCE[0]}"
# pp_run_ops runs pgai_agent_kanban.lib.token_capture with the package root
# this tree's own lib/ sits under, never the caller's working directory.
if ! declare -F pp_run_ops >/dev/null 2>&1; then
    # shellcheck source=scripts/lib/pp_run_ops.sh
    source "${_TOKEN_CAPTURE_LIB_DIR}/pp_run_ops.sh"
fi
unset _TOKEN_CAPTURE_LIB_DIR

# ---------------------------------------------------------------------------
# token_canonicalize_model <model_name>
#
# Maps a model shortname to its canonical model ID.
#
# Recognised shortnames and their canonical targets:
#   opus   -> claude-opus-4-8
#   sonnet -> claude-sonnet-4-6
#   haiku  -> claude-haiku-4-5-20251001
#
# Canonical IDs (those containing a dash) are echoed unchanged.
#
# Any unrecognised shortname (a value that contains no dash and is not in the
# map above) causes a loud error message on stderr and a non-zero return code.
# Callers in best-effort paths should emit a warning and continue; hard-failure
# callers should propagate the non-zero exit.
#
# Returns:
#   0  — success; canonical ID on stdout
#   1  — unrecognised shortname; error on stderr; raw input on stdout
# ---------------------------------------------------------------------------
token_canonicalize_model() {
    local model="$1"

    if [[ -z "$model" ]]; then
        echo "token_capture.sh: token_canonicalize_model: model argument is empty" >&2
        echo ""
        return 1
    fi

    # If the model string already contains a dash it is assumed to be a
    # canonical ID (e.g. "claude-opus-4-7") — pass through unchanged.
    if [[ "$model" == *-* ]]; then
        echo "$model"
        return 0
    fi

    # Shortname map
    case "$model" in
        opus)
            echo "claude-opus-4-8"
            return 0
            ;;
        sonnet)
            echo "claude-sonnet-4-6"
            return 0
            ;;
        haiku)
            echo "claude-haiku-4-5-20251001"
            return 0
            ;;
        *)
            echo "token_capture.sh: ERROR: unrecognised model shortname '${model}' — cannot canonicalize. Known shortnames: opus, sonnet, haiku. Add to token_canonicalize_model() if this is a new model." >&2
            echo "$model"
            return 1
            ;;
    esac
}

# ---------------------------------------------------------------------------
# token_record_model [<selected_model>]
#
# Prints, on exactly one line, the model id the wake records in tokens.json
# when the provider's output named no model: "unknown" when no model was
# selected (empty or absent argument, no error), otherwise
# token_canonicalize_model's answer — the canonical id for a recognised
# shortname or a dashed id, and the name unchanged for an unrecognised
# shortname, whose error token_canonicalize_model writes on stderr.
# Always returns 0: recording a model is best-effort.
# ---------------------------------------------------------------------------
token_record_model() {
    local selected="${1:-}" recorded=""
    if [[ -z "$selected" ]]; then
        echo "unknown"
        return 0
    fi
    recorded="$(token_canonicalize_model "$selected")" || true
    echo "${recorded:-$selected}"
}

# ---------------------------------------------------------------------------
# token_capture_parse_result <json_file> <result_text_file> [<selected_model>]
#
# Parse the claude --output-format json output captured in <json_file>.
# Writes the agent's text ("result" field) to <result_text_file>. When
# <json_file> is missing or empty (the provider printed nothing), the file
# is left empty: the wake appends it to the wake log, and an empty file
# appends no line there.
# Prints a compact JSON usage record on stdout in the form:
#   {
#     "input_tokens": N,
#     "output_tokens": N,
#     "cache_creation_input_tokens": N,
#     "cache_read_input_tokens": N,
#     "canonical_model_id": "claude-opus-4-8",
#     "total_cost_usd": 0.013704500000000001,   -- null when absent (old CLI)
#     "model_usage": {                           -- null when absent (old CLI)
#       "claude-opus-4-8": {
#         "input_tokens": N,
#         "output_tokens": N,
#         "cache_creation_input_tokens": N,
#         "cache_read_input_tokens": N,
#         "cost_usd": 0.013296500000000001
#       },
#       ...
#     }
#   }
#
# The canonical_model_id field identifies the primary model for this task.
# Selection priority (when modelUsage is present and non-empty):
#   1. selected_model (the model the wake script requested via --model), if it
#      appears as a key in modelUsage — the requested model is by definition
#      the primary; ancillary models used internally by the CLI are the others.
#   2. The modelUsage key with the greatest total token volume (input+output),
#      i.e. the model that did the most work. Robust fallback when the requested
#      model is not echoed verbatim in modelUsage.
#   3. Empty string — caller falls back to selected_model or a short alias.
# If modelUsage is absent or unparseable, canonical_model_id is set to ""
# (empty string — caller should fall back to a short alias).
#
# total_cost_usd is the CLI's authoritative per-invocation cost. Captured
# verbatim (no rounding). Set to JSON null when the CLI response omits it.
#
# model_usage is the per-model breakdown with snake_case keys (transformed from
# the CLI's camelCase: inputTokens→input_tokens, outputTokens→output_tokens,
# cacheCreationInputTokens→cache_creation_input_tokens,
# cacheReadInputTokens→cache_read_input_tokens, costUSD→cost_usd). Missing
# optional token fields default to 0. Set to JSON null when modelUsage absent.
#
# Returns:
#   0  — success; caller may read <result_text_file> and consume stdout
#   1  — parse failure; warning emitted on stderr; a {"captured":false,
#        "reason":"..."} record on stdout: the module's own record when it
#        printed one (its reason kept), else one naming the parse exit
#        status, so the merge always writes a failure record
# ---------------------------------------------------------------------------
token_capture_parse_result() {
    local json_file="$1"
    local result_text_file="$2"
    local selected_model="${3:-}"

    if [[ -z "$json_file" || -z "$result_text_file" ]]; then
        echo "token_capture.sh: token_capture_parse_result requires two arguments" >&2
        echo '{}'
        return 1
    fi

    if [[ ! -f "$json_file" || ! -s "$json_file" ]]; then
        echo "token_capture.sh: WARNING: json_file '${json_file}' missing or empty — no usage captured" >&2
        : > "$result_text_file" 2>/dev/null || true
        echo '{"captured":false,"reason":"agent exited without usage output (raw json missing or empty)"}'
        return 1
    fi

    # The parse lives in pgai_agent_kanban.lib.provider_usage.parse_claude_json;
    # see that docstring for the record's fields and canonical_model_id rule.
    local parse_exit=0
    local usage_json
    usage_json="$(pp_run_ops pgai_agent_kanban.lib.token_capture parse-claude-json -- \
        "$json_file" "$result_text_file" "${selected_model}")" || parse_exit=$?

    if [[ $parse_exit -ne 0 ]]; then
        echo "token_capture.sh: WARNING: parse_result failed (exit ${parse_exit})" >&2
        # Pass the module's captured:false record through so its reason
        # reaches tokens.json; a parse that printed none gets one here.
        if [[ "$usage_json" =~ \"captured\"[[:space:]]*:[[:space:]]*false ]]; then
            printf '%s\n' "$usage_json"
        else
            printf '{"captured":false,"reason":"usage parse failed (exit %s)"}\n' "$parse_exit"
        fi
        return 1
    fi

    echo "$usage_json"
    return 0
}

# ---------------------------------------------------------------------------
# token_capture_merge_into_task_artifacts
#         <usage_record_json> <task_artifact_dir>
#         <model> <provider> <agent> <elapsed_seconds> [<rc_version>] [<effort>]
#         [<session_id>] [<exit_code>] [<killed>] [<session_usage_json>] [<cost_source>]
#
# Merges one provider call's usage record into <task_artifact_dir>/tokens.json
# through the module's write-tokens (write_tokens_record documents the
# shapes and merge rules; the SCHEMA header above summarises them) and
# appends the call's dispatches entry.
#
# NEW SCHEMA (when usage_record contains total_cost_usd and model_usage):
#   total_cost_usd is summed across invocations.
#   model_usage entries are merged: per-model numeric fields are summed;
#   new models are added as new keys.
#   Top-level model, input_tokens, output_tokens, cache_* fields are NOT written.
#
# LEGACY SCHEMA (when total_cost_usd or model_usage is absent / null):
#   Numeric fields (input_tokens, output_tokens, cache_creation_input_tokens,
#   cache_read_input_tokens, elapsed_seconds) are summed across invocations.
#   The invocations counter is incremented by 1.
#   The model, provider, and agent fields reflect the most recent invocation.
#
# The timestamp field is always refreshed to the current UTC ISO-8601 time.
# provider, agent, and rc_version are refreshed from the most recent invocation.
#
# If <usage_record_json> is empty or '{}' (no usage captured), the function
# still increments invocations and accumulates elapsed_seconds — only token
# fields remain 0. A {"captured":false} record keeps every total and entry
# and marks the file captured:false with its reason until the next
# captured merge.
#
# Arguments:
#   $1  usage_record_json   — compact JSON string from token_capture_parse_result
#                             e.g. '{"input_tokens":100,"output_tokens":50,...}'
#   $2  task_artifact_dir   — absolute path to the task's artifacts/ directory
#   $3  model               — model name string (e.g. "claude-sonnet-4-6");
#                             used in legacy schema and as fallback when model_usage absent
#   $4  provider            — provider string (e.g. "claude")
#   $5  agent               — agent role string (e.g. "coder")
#   $6  elapsed_seconds     — integer seconds this invocation took
#   $7  rc_version          — (optional) RC version string (e.g. "v0.24.12") or "none".
#                             Written to tokens.json as the rc_version field.
#                             When omitted, existing file's rc_version is preserved;
#                             a new file gets rc_version="none".
#   $8  effort              — (optional) the reasoning-effort value in force for this
#                             invocation (e.g. "high"), as resolved by
#                             config_loader.sh's resolve_role_effort(). Written to
#                             tokens.json as the top-level effort field.
#                             When omitted (empty string, the default): if an
#                             existing tokens.json already carries an effort field
#                             (set by a prior invocation for this task), that value
#                             is preserved; otherwise NO effort key is written at
#                             all. Unlike rc_version, there is no "none" default;
#                             the field is either a real value or entirely absent.
#   $9  session_id          — (optional) the call's provider session id; the entry
#                             records null when it is empty.
#   $10 exit_code           — (optional) the provider's exit status; null when empty.
#   $11 killed              — (optional) true/1/yes when a signal ended the call;
#                             anything else, or empty, records false.
#   $12 session_usage_json  — (optional) the session reader's one-line report
#                             (pgai_agent_kanban.lib.claude_session_usage); its
#                             wrapper, role_agent and other_agents figures fill the
#                             entry's part objects, which are all null without it
#                             unless the usage record carries token counts and no
#                             cost field (codex), which the writer prices itself.
#   $13 cost_source         — (optional) cli, session-record, estimated or none;
#                             empty lets the writer choose (write-tokens --help).
#
# Returns 0 always. Errors emit a single warning line and do not propagate.
# ---------------------------------------------------------------------------
token_capture_merge_into_task_artifacts() {
    local usage_record_json="$1"
    local task_artifact_dir="$2"
    local model="${3:-unknown}"
    local provider="${4:-claude}"
    local agent="${5:-unknown}"
    local elapsed_seconds="${6:-0}"
    local rc_version="${7:-}"
    local effort="${8:-}"

    if [[ -z "$task_artifact_dir" ]]; then
        echo "token_capture.sh: WARNING: token_capture_merge_into_task_artifacts: task_artifact_dir is empty — skipping" >&2
        return 0
    fi

    # Ensure artifacts directory exists. For a task deleted during its session this makes a new folder;
    # the wake moves it into the archived one (wd_finalize_deleted_task, wake_driver_finalize.sh).
    if ! mkdir -p "$task_artifact_dir" 2>/dev/null; then
        echo "token_capture.sh: WARNING: cannot create artifacts dir '${task_artifact_dir}' — skipping token capture" >&2
        return 0
    fi

    _token_capture_merge_python \
        "$usage_record_json" "${task_artifact_dir}/tokens.json" \
        "$model" "$provider" "$agent" "$elapsed_seconds" "$rc_version" "$effort" \
        "${9:-}" "${10:-}" "${11:-}" "${12:-}" "${13:-}" \
        || echo "token_capture.sh: WARNING: tokens.json merge failed — skipping token capture" >&2

    return 0
}

# ---------------------------------------------------------------------------
# _token_capture_merge_python (internal)
# The one tokens.json write: token_capture_merge_into_task_artifacts' call
# into the module's write-tokens. The per-call inputs ($9-$13) become
# write-tokens options only when given, so an omitted one records the
# option's default.
# ---------------------------------------------------------------------------
_token_capture_merge_python() {
    local usage_json="$1"
    local tokens_json="$2"
    local model="$3"
    local provider="$4"
    local agent="$5"
    local elapsed_seconds="$6"
    local rc_version="${7:-}"
    local effort="${8:-}"
    local session_id="${9:-}" exit_code="${10:-}" killed="${11:-}"
    local session_usage="${12:-}" cost_source="${13:-}"

    local -a call_opts=()
    [[ -n "$session_id" ]] && call_opts+=("--session-id=${session_id}")
    [[ -n "$exit_code" ]] && call_opts+=("--exit-code=${exit_code}")
    case "${killed,,}" in
        true|1|yes) call_opts+=("--killed") ;;
    esac
    [[ -n "$session_usage" ]] && call_opts+=("--session-usage=${session_usage}")
    [[ -n "$cost_source" ]] && call_opts+=("--cost-source=${cost_source}")

    # pgai_agent_kanban.lib.token_capture.write_tokens_record documents the
    # record shapes and the merge rules.
    pp_run_ops pgai_agent_kanban.lib.token_capture write-tokens "${call_opts[@]}" -- \
        "$usage_json" "$tokens_json" \
        "$model" "$provider" "$agent" "$elapsed_seconds" "${rc_version:-none}" "$effort"
    return $?
}
