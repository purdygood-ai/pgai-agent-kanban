#!/usr/bin/env bash
# team/scripts/lib/wake_secrets.sh
#
# How a wake loads a kanban root's secrets file, in one function, so every
# caller that must see the environment a wake sees loads it the same way:
# the wake bootstrap (lib/wake_bootstrap.sh); lib/wake_env_exec.sh, which
# runs a command in that environment for provider-status.sh; and the
# commands that call a model outside a wake, after their lib/env_bootstrap.sh:
# scripts/po-agent.sh, scripts/project-summary.sh with --llm and
# scripts/canary-subagent-prompt.sh.
#
#   wake_secrets_source <kanban_root>
#
#     1. AI_AUTH_MODE: when it is unset or empty, it is read from
#        <kanban_root>/kanban.cfg [providers] ai_auth_mode (default oauth)
#        and exported, BEFORE the secrets file is sourced, so the secrets
#        file can branch on it (for example to skip or set
#        ANTHROPIC_API_KEY). A set, non-empty AI_AUTH_MODE is kept.
#     2. <kanban_root>/secrets, when it is a file (a symlink to a file
#        counts; a dangling one is no secrets file), is checked with
#        `bash -n`, then sourced. Its mode is read first -- the mode of the
#        file a symlink points to -- and when group or others hold any
#        permission bit, a one-line warning naming the file and the chmod
#        that corrects it is put in WAKE_SECRETS_MODE_WARNING for the
#        caller to log or print. The file is sourced either way.
#     3. A secrets file that fails `bash -n` -- a non-zero exit, or an
#        error naming a line number, which bash prints for an unclosed `(`
#        while exiting 0 -- is not sourced: none of its lines runs. One error contract goes to stderr --
#        wake_secrets.syntax_error, a message naming the file and the line
#        number `bash -n` reported, a remedy to run `bash -n` on it -- and
#        the function returns 1. Only that line number is taken from the
#        `bash -n` output; no text of the file is printed.
#
#   WAKE_SECRETS_MODE_WARNING is set on every call: empty, or the warning.
#   Only the mode is read for it; nothing the secrets file sets is ever
#   printed by this file. Returns 0 when the file was sourced or there is
#   none -- a missing secrets file is the normal case for an install whose
#   credentials live elsewhere (a `claude login`, a `codex login`) -- and 1
#   on a syntax error, which its callers refuse on: the wake bootstrap,
#   po-agent.sh and project-summary.sh exit 1, the canary exits 2 and
#   lib/wake_env_exec.sh exits 125.
#
# Requires lib/ini_parser.sh (ini_scope_open, read_ini_into,
# ini_scope_close) and lib/path_builtins.sh (path_abs_dir_into) to be
# sourced first; lib/error_contract.sh is sourced from beside this file on a
# syntax error when the caller has not loaded it. Defines functions only;
# sourcing it has no side effect.

# ---------------------------------------------------------------------------
# wake_secrets_source <kanban_root>
# ---------------------------------------------------------------------------
wake_secrets_source() {
    local _ws_root="${1:-}"
    WAKE_SECRETS_MODE_WARNING=""

    if [[ -z "${AI_AUTH_MODE:-}" ]]; then
        ini_scope_open "${_ws_root}/kanban.cfg"
        read_ini_into AI_AUTH_MODE "${_ws_root}/kanban.cfg" providers ai_auth_mode oauth || :
        ini_scope_close "${_ws_root}/kanban.cfg"
    fi
    export AI_AUTH_MODE

    [[ -f "${_ws_root}/secrets" ]] || return 0

    local _ws_mode _ws_dir
    _ws_mode="$(stat -L -c '%a' -- "${_ws_root}/secrets" 2>/dev/null)" || _ws_mode=""
    if [[ "${_ws_mode}" =~ ^[0-7]+$ ]] && (( 8#${_ws_mode} & 8#077 )); then
        path_abs_dir_into _ws_dir "${_ws_root}/secrets" || _ws_dir="${_ws_root}"
        printf -v WAKE_SECRETS_MODE_WARNING \
            'WARNING: secrets file %s is open to group or others (mode %04o); it holds credentials. Restrict it to its owner: chmod 600 %q' \
            "${_ws_dir}/secrets" "$((8#${_ws_mode}))" "${_ws_dir}/secrets"
    fi
    # Checked before it is sourced: `source` runs a file's earlier lines as
    # it parses, so a broken file would half-configure the wake (an
    # `unset ANTHROPIC_API_KEY` past the error never runs).
    # Some faults (an unclosed `(`) are reported with a line number while
    # `bash -n` still exits 0, so an error naming a line counts as a failure
    # too; a warning (the locale, an unclosed here-document) does not.
    local _ws_check _ws_rc=0 _ws_line="" _ws_at="" _ws_out _ws_file _ws_edit="\${EDITOR:-vi}"
    _ws_check="$(bash -n "${_ws_root}/secrets" 2>&1 >/dev/null)" || _ws_rc=$?
    # Only the line number is kept: bash -n also echoes the bad line itself.
    while IFS= read -r _ws_out; do
        [[ "${_ws_out}" =~ :[[:space:]]*line[[:space:]]+([0-9]+):[[:space:]]*(.*)$ ]] || continue
        [[ "${BASH_REMATCH[2]}" == warning:* ]] && continue
        _ws_line="${BASH_REMATCH[1]}"
        break
    done <<<"${_ws_check}"
    if (( _ws_rc != 0 )) || [[ -n "${_ws_line}" ]]; then
        [[ -z "${_ws_line}" ]] || { _ws_at=" at line ${_ws_line}"; _ws_edit+=" +${_ws_line}"; }
        # The remedy opens the file at the line and re-checks it printing
        # line numbers only, so following it shows no text of the file.
        printf -v _ws_file '%q' "${_ws_root}/secrets"
        declare -F pgai_emit_error_contract >/dev/null \
            || source "${BASH_SOURCE[0]%/*}/error_contract.sh"
        pgai_emit_error_contract "wake_secrets.syntax_error" \
            "secrets file ${_ws_root}/secrets has a bash syntax error${_ws_at} and was not sourced." \
            "${_ws_edit} ${_ws_file} && bash -n ${_ws_file} 2>&1 | grep -o 'line [0-9][0-9]*' | uniq  # fix the line, then re-run; the check prints line numbers only, never the text of a line"
        return 1
    fi
    # shellcheck source=/dev/null
    source "${_ws_root}/secrets"
    return 0
}
