#!/usr/bin/env bash
# team/scripts/lib/container_prompt.sh
# Start-up file of the interactive shell inside the kanban container: it
# marks the shell as the container's with its own prompt.
#
# docker/entrypoint.sh, on a terminal, starts the shell as
#   bash --rcfile /team/scripts/lib/container_prompt.sh -i
# (the image's copy; every Dockerfile copies this file and ini_parser.sh
# there). An rcfile is read in place of ~/.bashrc, so this file first reads
# the start-up files a login shell reads, in the same order -- /etc/profile,
# then the first of ~/.bash_profile, ~/.bash_login and ~/.profile that
# exists -- and only then sets PS1. Whatever prompt those files set, the
# container prompt is the one shown.
#
# The prompt comes from kanban.cfg [docker] shell_prompt at the kanban root
# ($PGAI_AGENT_KANBAN_ROOT_PATH):
#   - absent or empty: the default, the container's name in blue and the
#     current directory's name in purple, for example
#     "[pgai-kanban scripts]$ ". The name is kanban.cfg [docker]
#     container_name, else pgai-kanban.
#   - none (any case): the prompt the user's start-up files set is kept.
#   - anything else: used as PS1. One pair of matching surrounding quotes
#     is removed, so a value can keep a trailing space: "\u@\h \W\$ ".
#     The key is read with read_ini_quoted (ini_parser.sh): a quoted value
#     is kept up to its closing quote, '#' and ';' included
#     ("\u@\h:\w # "); an unquoted value loses an inline comment (blanks,
#     then '#' or ';') as read_ini reads it, so a value holding '#' must be
#     quoted.
#
# The entrypoint gives it only to an interactive shell, so no script's
# output changes; read that way it leaves no function or variable of its
# own behind. Sourced by a non-interactive shell it reads no start-up file
# and sets nothing: it only defines the function below.
#
# Functions:
#   container_prompt_ps1 <kanban_root> <user_ps1>
#     Print the PS1 the rules above give: the configured or default prompt,
#     or <user_ps1> under none.

# container_prompt_ps1 <kanban_root> <user_ps1>
container_prompt_ps1() {
    local cfg="${1%/}/kanban.cfg" user_ps1="${2-}" lib_dir value name
    lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    # Read in a subshell, so the parser's functions and globals stay out of
    # the user's shell. read_ini_quoted keeps a quoted value whole, '#' and
    # ';' included, and removes its quotes; an unquoted value loses an inline
    # comment. An unreadable or missing kanban.cfg reads as absent.
    value="$(source "${lib_dir}/ini_parser.sh" && read_ini_quoted "${cfg}" docker shell_prompt "" 2>/dev/null)" \
        || value=""
    if [[ "${value,,}" == "none" ]]; then
        printf '%s' "${user_ps1}"
        return 0
    fi
    if [[ -n "${value}" ]]; then
        printf '%s' "${value}"
        return 0
    fi
    # Read in a subshell, so the parser's functions and globals stay out of
    # the user's shell. An unreadable kanban.cfg reads as absent.
    name="$(source "${lib_dir}/ini_parser.sh" && read_ini "${cfg}" docker container_name "" 2>/dev/null)" || name=""
    # A container name is letters, digits, '_', '.' and '-'; anything else
    # would be read as a prompt escape, so it is dropped.
    name="${name//[^A-Za-z0-9_.-]/}"
    name="${name:-pgai-kanban}"
    printf '%s' "[\[\e[34m\]${name}\[\e[0m\] \[\e[35m\]\W\[\e[0m\]]\\\$ "
}

# Only an interactive shell goes on to its start-up files and prompt.
[[ $- == *i* ]] || return 0

# The login start-up files, as bash -l reads them.
if [[ -r /etc/profile ]]; then
    # shellcheck source=/dev/null
    source /etc/profile
fi
for _container_prompt_file in "${HOME}/.bash_profile" "${HOME}/.bash_login" "${HOME}/.profile"; do
    if [[ -r "${_container_prompt_file}" ]]; then
        # shellcheck source=/dev/null
        source "${_container_prompt_file}"
        break
    fi
done
unset _container_prompt_file

PS1="$(container_prompt_ps1 "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" "${PS1-}")"
unset -f container_prompt_ps1
