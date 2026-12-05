#!/usr/bin/env bash
# team/scripts/lib/wake_secrets.sh
#
# How a wake loads a kanban root's secrets file, in one function, so every
# caller that must see the environment a wake sees loads it the same way:
# the wake bootstrap (lib/wake_bootstrap.sh) and lib/wake_env_exec.sh,
# which runs a command in that environment for provider-status.sh.
#
#   wake_secrets_source <kanban_root>
#
#     1. AI_AUTH_MODE: when it is unset or empty, it is read from
#        <kanban_root>/kanban.cfg [providers] ai_auth_mode (default oauth)
#        and exported, BEFORE the secrets file is sourced, so the secrets
#        file can branch on it (for example to skip or set
#        ANTHROPIC_API_KEY). A set, non-empty AI_AUTH_MODE is kept.
#     2. <kanban_root>/secrets, when it is a file (a symlink to a file
#        counts; a dangling one is no secrets file), is sourced. Its mode
#        is read first -- the mode of the file a symlink points to -- and
#        when group or others hold any permission bit, a one-line warning
#        naming the file and the chmod that corrects it is put in
#        WAKE_SECRETS_MODE_WARNING for the caller to log or print. The file
#        is sourced either way.
#
#   WAKE_SECRETS_MODE_WARNING is set on every call: empty, or the warning.
#   Only the mode is read for it; nothing the secrets file sets is ever
#   printed by this file. Always returns 0: a missing secrets file is the
#   normal case for an install whose credentials live elsewhere (a
#   `claude login`, a `codex login`).
#
# Requires lib/ini_parser.sh (ini_scope_open, read_ini_into,
# ini_scope_close) and lib/path_builtins.sh (path_abs_dir_into) to be
# sourced first. Defines functions only; sourcing it has no side effect.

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
    # shellcheck source=/dev/null
    source "${_ws_root}/secrets"
    return 0
}
