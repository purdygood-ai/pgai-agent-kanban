#!/usr/bin/env bash
# session_name.sh — the one resolution of the dashboard's tmux session name.
#
# Provides the session-name resolution and the install ownership of a
# session:
#
#   dashboard_resolve_session_name <flag_value> <kanban_root>
#
#     Prints the tmux session name a dashboard script acts on, taking the
#     first non-empty value of, in order:
#
#       1. <flag_value>                   — the script's own --session argument
#       2. $PGAI_DASHBOARD_SESSION_NAME   — the per-invocation environment override
#       3. [dashboard] session_name       — from <kanban_root>/kanban.cfg
#       4. pgai-kanban-dashboard          — the built-in default
#
#     A missing kanban.cfg, a missing key and a blank value all fall through
#     to the next tier. Always returns 0.
#
#   dashboard_root_stamp_value <kanban_root>
#
#     Prints <kanban_root> as the root stamp holds it: absolute, no trailing
#     slash (realpath -m). Always returns 0.
#
#   dashboard_session_foreign_root <session_name> <kanban_root>
#
#     create.sh stamps its session with the kanban root of the install that
#     built it, as the tmux user option @pgai_kanban_root. Prints the stamped
#     root and returns 0 when <session_name> is stamped with a root other
#     than <kanban_root>. Returns 1, printing nothing, when the session is
#     stamped with <kanban_root>, carries no stamp (a session an earlier
#     version built, read as this install's), or cannot be read.
#
#   dashboard_foreign_session_message <session_name> <stamped_root> <kanban_root> <action>
#   dashboard_foreign_session_remedy <script> <kanban_root> <session_name>
#
#     The message and remedy of the refusal create.sh, attach.sh, detach.sh
#     and kill.sh emit for a session of another install. <action> names what
#     was refused ("attaching to it"); <script> is the refusing script's file
#     name. The remedy names the --session option and [dashboard]
#     session_name with a concrete name for this install
#     (dashboard_suggested_session_name).
#
#   dashboard_suggested_session_name <kanban_root> <taken_name>
#
#     Prints a session name for this install: the default name followed by
#     the root's last path component, any character other than a letter,
#     digit, '_' or '-' made '-'; "-2" is added when that is <taken_name>.
#
#   dashboard_attach_session <session_name>
#
#     Puts the operator's terminal on <session_name> and does not return
#     when it attaches. Outside tmux it execs "tmux attach-session". Inside
#     a tmux session ($TMUX set), where attaching would nest one client in
#     another and tmux refuses, it switches the current client to the
#     session ("tmux switch-client") and returns switch-client's status.
#     create.sh and attach.sh end with it.
#
# create.sh, attach.sh, detach.sh and kill.sh all call the resolution, so the
# four scripts cannot disagree about which session they mean, and all four
# refuse a session stamped with another install's root.
#
# Safety: no top-level side effects when sourced beyond making read_ini
# available (sourced from scripts/lib/ini_parser.sh when the caller has not
# already defined it).

if ! declare -f read_ini >/dev/null 2>&1; then
    # shellcheck source=../../lib/ini_parser.sh
    source "$(dirname "${BASH_SOURCE[0]}")/../../lib/ini_parser.sh"
fi

DASHBOARD_DEFAULT_SESSION_NAME="pgai-kanban-dashboard"

dashboard_resolve_session_name() {
    local flag_value="${1:-}"
    local kanban_root="${2:-}"
    local cfg_value=""

    if [[ -n "$flag_value" ]]; then
        printf '%s\n' "$flag_value"
        return 0
    fi
    if [[ -n "${PGAI_DASHBOARD_SESSION_NAME:-}" ]]; then
        printf '%s\n' "$PGAI_DASHBOARD_SESSION_NAME"
        return 0
    fi
    if [[ -n "$kanban_root" && -f "${kanban_root}/kanban.cfg" ]]; then
        cfg_value="$(read_ini "${kanban_root}/kanban.cfg" dashboard session_name pgai-kanban-dashboard 2>/dev/null || true)"
    fi
    if [[ -n "$cfg_value" ]]; then
        printf '%s\n' "$cfg_value"
        return 0
    fi
    printf '%s\n' "$DASHBOARD_DEFAULT_SESSION_NAME"
    return 0
}

# The tmux user option create.sh stamps on its session: the kanban root of the
# install that built it (dashboard_root_stamp_value form).
DASHBOARD_ROOT_STAMP_OPTION="@pgai_kanban_root"

dashboard_root_stamp_value() {
    local root="${1:-}"
    realpath -m -- "$root" 2>/dev/null || printf '%s\n' "$root"
    return 0
}

dashboard_session_foreign_root() {
    local session_name="${1:-}" kanban_root="${2:-}" stamp
    [[ -n "$session_name" && -n "$kanban_root" ]] || return 1
    # "=NAME" targets exactly that session; a bare name would prefix-match another.
    stamp="$(tmux show-options -qv -t "=${session_name}:" "$DASHBOARD_ROOT_STAMP_OPTION" 2>/dev/null)" || return 1
    [[ -n "$stamp" ]] || return 1
    if [[ "$(dashboard_root_stamp_value "$stamp")" == "$(dashboard_root_stamp_value "$kanban_root")" ]]; then
        return 1
    fi
    printf '%s\n' "$stamp"
}

dashboard_suggested_session_name() {
    local kanban_root="${1:-}" taken="${2:-}" leaf name
    leaf="$(basename -- "$(dashboard_root_stamp_value "$kanban_root")")"
    leaf="${leaf//[^A-Za-z0-9_-]/-}"
    name="${DASHBOARD_DEFAULT_SESSION_NAME}-${leaf:-2}"
    [[ "$name" == "$taken" ]] && name="${name}-2"
    printf '%s\n' "$name"
}

dashboard_foreign_session_message() {
    local session_name="$1" stamped_root="$2" kanban_root="$3" action="$4"
    printf "tmux session '%s' belongs to another kanban install: its %s stamp names %s, and this install's root is %s. Not %s, so the other install's dashboard is left as it is." \
        "$session_name" "$DASHBOARD_ROOT_STAMP_OPTION" "$stamped_root" "$(dashboard_root_stamp_value "$kanban_root")" "$action"
}

dashboard_foreign_session_remedy() {
    local script="$1" kanban_root="$2" session_name="$3" name create_cmd script_cmd
    name="$(dashboard_suggested_session_name "$kanban_root" "$session_name")"
    create_cmd="$(printf '%q' "${kanban_root}/scripts/dashboard/create.sh") --session $(printf '%q' "$name")"
    script_cmd="$(printf '%q' "${kanban_root}/scripts/dashboard/${script}") --session $(printf '%q' "$name")"
    if [[ "$script" == "create.sh" ]]; then
        printf 'Build this install its own dashboard session with the --session option: %s' "$create_cmd"
    elif [[ "$script" != "attach.sh" ]]; then
        printf "Name this install's own dashboard session with the --session option: %s" "$script_cmd"
    else
        printf "Name this install's own dashboard session with the --session option: %s (build it first with %s if it does not exist)" \
            "$script_cmd" "$create_cmd"
    fi
    printf '; to make that name the default for every dashboard command of this install, set session_name = %s under [dashboard] in %s' \
        "$name" "$(printf '%q' "${kanban_root}/kanban.cfg")"
}

dashboard_attach_session() {
    local session_name="$1"
    # "=NAME" targets exactly that session; a bare name would prefix-match another.
    if [[ -n "${TMUX:-}" ]]; then
        echo "Switching this tmux client to session '${session_name}'..."
        tmux switch-client -t "=${session_name}"
        return
    fi
    echo "Attaching to session '${session_name}'..."
    exec tmux attach-session -t "=${session_name}"
}
