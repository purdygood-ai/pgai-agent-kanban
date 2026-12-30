#!/usr/bin/env bash
# docker/entrypoint.sh
# Minimal workspace entrypoint for the pgai-agent-kanban container.
#
# The launcher (team/scripts/container-shell.sh) promises this script three
# things before it ever starts the container: the kanban root is bind-mounted
# at its host path and exported as PGAI_AGENT_KANBAN_ROOT_PATH, the operator's
# home is bind-mounted at its host path and exported as HOME, and the
# directory presented as the kanban root is one install.sh has populated —
# never a raw repository checkout. This script enforces all three at startup,
# with this user's read and write access to the kanban root, and refuses
# loud, naming the unmet condition, the offending path, and a
# remedy the reader can run on the host, before it does anything else. It
# does not pick a startup mode: once the contract holds, it cd's into the
# kanban root and execs the shell. Starting pseudocron and the dashboard is
# the operator's job, using the same commands as running the kanban on a
# host.
#
# On a terminal (stdin and stderr both a tty) the shell is
#   bash --rcfile /team/scripts/lib/container_prompt.sh -i
# which reads the start-up files a login shell reads and then sets the
# container's prompt (kanban.cfg [docker] shell_prompt; that file's header
# has the rules). Otherwise, or when the image carries no such file, it is
# "bash -l", unchanged. container-shell.sh runs this script again when it
# attaches to the running container, so both shells get the same prompt.
#
# Usage:
#   entrypoint.sh            # the container invokes this script directly
#   entrypoint.sh --help     # print this usage and exit 0

set -euo pipefail

# -h/--help prints the header comment above and exits 0 before any condition
# is checked or any shell starts. The image carries this file and the shared
# emitter only, without the rest of the scripts lib tree, so the header is
# printed here rather than through lib/header_help.sh: every line after the
# shebang up to the first line that is not a comment.
for _arg in "$@"; do
    case "$_arg" in
        -h|--help)
            awk 'NR == 1 && /^#!/ { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "${BASH_SOURCE[0]}"
            exit 0
            ;;
    esac
done
unset _arg

# ---------------------------------------------------------------------------
# The shared dual-channel emitter (team/scripts/lib/error_contract.sh).
#
# It is found at one place relative to this file: team/scripts/lib/ under
# the parent of the directory holding this script. In the repository that
# parent is the repository root (docker/entrypoint.sh). In the image this
# file is /entrypoint.sh, whose directory and parent are both /, and every
# Dockerfile copies the emitter to /team/scripts/lib/error_contract.sh, so
# the same rule finds the image's own copy. Nothing is read from the
# mounted kanban root, which may be missing or a checkout. The emitter
# loads without its optional sibling helpers, which the image does not
# carry.
# ---------------------------------------------------------------------------
_ENTRYPOINT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The trailing / is stripped before joining and after resolving: for / the
# parent is then the empty prefix, giving /team/scripts/lib rather than a
# path starting //, which bash's pwd would otherwise keep.
_LAYOUT_ROOT="$(cd "${_ENTRYPOINT_DIR%/}/.." && pwd)"
_LAYOUT_ROOT="${_LAYOUT_ROOT%/}"
# shellcheck source=../team/scripts/lib/error_contract.sh
source "${_LAYOUT_ROOT}/team/scripts/lib/error_contract.sh"

# Where install.sh puts a kanban install by default; the remedies below name
# it as the concrete example. It is written for the host shell to expand.
# shellcheck disable=SC2016
_DEFAULT_INSTALL='"$HOME/pgai_agent_kanban"'
# The image docker/build.sh tags by default. The launcher's own default tag
# is not one docker/build.sh produces, so every remedy names this one.
_IMAGE_TAG='pgai-kanban:latest'

# _launch_remedy ROOT: the host command that starts the launcher on ROOT,
# with the root both exported and passed as --kanban-root and the image tag
# named. ROOT is inserted as given (already quoted for the host shell).
_launch_remedy() {
    printf 'PGAI_AGENT_KANBAN_ROOT_PATH=%s team/scripts/container-shell.sh --kanban-root %s --image-tag %s' \
        "$1" "$1" "${_IMAGE_TAG}"
}

# The host command that installs from the current checkout into install.sh's
# default location and then starts the launcher on that install.
_INSTALL_THEN_LAUNCH="PGAI_AGENT_KANBAN_ROOT_PATH=${_DEFAULT_INSTALL} ./install.sh --no-system-cron && $(_launch_remedy "${_DEFAULT_INSTALL}")"

# Every refusal below fires before any project is resolved, so it records
# into no project's refusal ledger: the emitter is called with
# PGAI_PROJECT_NAME empty. Each exits 1 and its remedy runs on the host.

# ---------------------------------------------------------------------------
# Condition 1: PGAI_AGENT_KANBAN_ROOT_PATH names an existing directory this
# user can read and write.
#
# Four faults are told apart. The variable is unset, or the path does not
# exist in the container: entrypoint.kanban_root_missing. The path exists
# but this user cannot reach, read or write it -- under docker the image's
# fixed user id differs from the host user's, so a mode-700 home or the
# root itself is closed to it: entrypoint.kanban_root_access_denied, naming
# both numeric ids. A path is "unreachable" rather than absent when an
# ancestor of it exists and this user cannot search it. The root's owner
# and mode let this user read, write and search it, it can read and search
# it, and the write is still refused: the mount or file system is
# read-only (a bind mount given ':ro'), which no mode change can lift:
# entrypoint.kanban_root_read_only, whose remedy mounts the root writable.
# ---------------------------------------------------------------------------

# _unsearchable_ancestor PATH: echoes the nearest existing ancestor of PATH
# this user cannot search (which hides PATH from it), or nothing when PATH
# is simply absent.
_unsearchable_ancestor() {
    local dir="$1"
    while :; do
        dir="$(dirname -- "${dir}")"
        if [[ -e "${dir}" ]]; then
            [[ -d "${dir}" && ! -x "${dir}" ]] && printf '%s\n' "${dir}"
            return 0
        fi
        [[ "${dir}" == "/" || "${dir}" == "." ]] && return 0
    done
}

# _owner_uid PATH: the numeric owner id of PATH, or "unknown".
_owner_uid() {
    stat -c '%u' -- "$1" 2>/dev/null || ls -nd -- "$1" 2>/dev/null | awk '{ print $3 }' || echo unknown
}

# _owner_gid PATH: the numeric group id of PATH, or "unknown".
_owner_gid() {
    stat -c '%g' -- "$1" 2>/dev/null || ls -nd -- "$1" 2>/dev/null | awk '{ print $4 }' || echo unknown
}

# _mode_lets_in PATH UID OWNER MODE: succeeds when MODE (PATH's mode as
# `stat -c %A` prints it, e.g. drwxr-xr-x) grants UID read, write and search
# permission on PATH. The owner's triplet applies when UID owns PATH, the
# group's when PATH's group is one of this user's groups, everyone else's
# otherwise; uid 0 is granted whatever the mode. A MODE that is not a mode
# string ("unknown") grants nothing.
_mode_lets_in() {
    local path="$1" uid="$2" owner="$3" mode="$4" owner_bits group_bits other_bits bits group
    [[ "${uid}" == 0 ]] && return 0
    [[ "${mode}" =~ ^.(...)(...)(...) ]] || return 1
    owner_bits="${BASH_REMATCH[1]}" group_bits="${BASH_REMATCH[2]}" other_bits="${BASH_REMATCH[3]}"
    if [[ "${owner}" == "${uid}" ]]; then
        bits="${owner_bits}"
    else
        group="$(stat -c '%g' -- "${path}" 2>/dev/null || true)"
        if [[ -n "${group}" && " $(id -G 2>/dev/null || true) " == *" ${group} "* ]]; then
            bits="${group_bits}"
        else
            bits="${other_bits}"
        fi
    fi
    [[ "${bits}" =~ ^rw[xst]$ ]]
}

_KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
_DENIED_DIR=""
if [[ -n "${_KANBAN_ROOT}" ]]; then
    if [[ -d "${_KANBAN_ROOT}" ]]; then
        if [[ ! -r "${_KANBAN_ROOT}" || ! -w "${_KANBAN_ROOT}" || ! -x "${_KANBAN_ROOT}" ]]; then
            _DENIED_DIR="${_KANBAN_ROOT}"
        fi
    else
        _DENIED_DIR="$(_unsearchable_ancestor "${_KANBAN_ROOT}")"
    fi
fi

if [[ -n "${_DENIED_DIR}" ]]; then
    _uid="$(id -u)"
    _owner="$(_owner_uid "${_DENIED_DIR}")"
    _mode="$(stat -c '%A' -- "${_DENIED_DIR}" 2>/dev/null || echo unknown)"
    if [[ "${_DENIED_DIR}" == "${_KANBAN_ROOT}" ]]; then
        _what="the kanban root '${_KANBAN_ROOT}' exists, but this container user (uid ${_uid}) cannot read and write it"
    else
        _what="the kanban root '${_KANBAN_ROOT}' is hidden from this container user (uid ${_uid}), which cannot search the folder '${_DENIED_DIR}' above it"
    fi
    _error_key="entrypoint.kanban_root_access_denied"
    if [[ "${_DENIED_DIR}" == "${_KANBAN_ROOT}" && -r "${_KANBAN_ROOT}" && -x "${_KANBAN_ROOT}" ]] \
        && _mode_lets_in "${_KANBAN_ROOT}" "${_uid}" "${_owner}" "${_mode}"; then
        _error_key="entrypoint.kanban_root_read_only"
        _message="entrypoint.sh refused: ${_what}. '${_KANBAN_ROOT}' is owned by uid ${_owner} and its mode ${_mode} lets this user write, yet the write is refused: the kanban root is mounted read-only (a bind mount given ':ro', or a read-only file system). Mount it writable -- the bind mount without ':ro', e.g. --volume $(printf '%q' "${_KANBAN_ROOT}"):$(printf '%q' "${_KANBAN_ROOT}"). Run the remedy on the host, from a pgai-agent-kanban checkout: the launcher mounts the kanban root writable."
        _remedy="$(_launch_remedy "$(printf '%q' "${_KANBAN_ROOT}")")"
    elif [[ "${_owner}" == "${_uid}" ]]; then
        _message="entrypoint.sh refused: ${_what}. '${_DENIED_DIR}' is owned by uid ${_owner} (this user) and its mode ${_mode} denies it. Run the remedy on the host to give the owner read, write and search permission."
        _remedy="$(printf 'chmod u+rwx %q' "${_DENIED_DIR}")"
    elif [[ "${_owner}" == "0" ]]; then
        # No image is built for uid 0 (docker/build.sh refuses --uid 0), so
        # the way out is an ordinary host user with an install of its own;
        # the launch alone would name the folder that was just refused.
        _message="entrypoint.sh refused: ${_what}. '${_DENIED_DIR}' is owned by root (uid 0, mode ${_mode}). No image is built for root: under docker the image's user id must equal your host user's id, so the container path needs an ordinary host user. Run the remedy on the host as an ordinary user, from a pgai-agent-kanban checkout that user can read: it installs the kanban into that user's home and starts the container on it. A folder of an ordinary user that root wrote goes back to that user with chown -R USER: FOLDER."
        _remedy="${_INSTALL_THEN_LAUNCH}"
    else
        # The folder's group goes into the build beside its owner, so files
        # the container writes keep the owner's group; a group id of 0 or
        # one that cannot be read is left out, so the remedy still runs.
        _group="$(_owner_gid "${_DENIED_DIR}")"
        _ids="uid ${_owner}" _build_ids="$(printf -- '--uid %q' "${_owner}")" _options="--uid"
        if [[ "${_group}" =~ ^[0-9]+$ && "${_group}" != 0 ]]; then
            _ids="uid ${_owner} and gid ${_group}" _build_ids+="$(printf -- ' --gid %q' "${_group}")" _options="--uid and --gid"
        fi
        _message="entrypoint.sh refused: ${_what}. '${_DENIED_DIR}' is owned by uid ${_owner}, gid ${_group} (mode ${_mode}). Under docker the image's user id must equal your host user's id (id -u on the host). Two ways out: run the container with podman (kanban.cfg [docker] docker_exe = podman), whose launcher maps your host user onto the image's user; or build the image for ${_ids} with docker/build.sh ${_options} and start it again -- the remedy, run on the host from a pgai-agent-kanban checkout, does that for the debian flavor."
        _remedy="docker/build.sh debian ${_build_ids} && $(_launch_remedy "$(printf '%q' "${_KANBAN_ROOT}")")"
    fi
    # BLOCK-WORTHY: invariant by design -- the launcher's mount contract;
    # a root this user cannot write fails on the first write of any shell
    # or scheduler started in it, so nothing is started. One site, two keys:
    # entrypoint.kanban_root_access_denied (mode or ownership) and
    # entrypoint.kanban_root_read_only (a read-only mount).
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "${_error_key}" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: entrypoint-kanban-root-access-01
    exit 1
fi

if [[ -z "${_KANBAN_ROOT}" || ! -d "${_KANBAN_ROOT}" ]]; then
    _message="entrypoint.sh refused: PGAI_AGENT_KANBAN_ROOT_PATH is not set to an existing directory: '${_KANBAN_ROOT}'. The launcher bind-mounts the kanban install at its host path and exports this variable. Run the remedy on the host, from a pgai-agent-kanban checkout, naming your kanban install (install.sh's default is shown)."
    _remedy="$(_launch_remedy "${_DEFAULT_INSTALL}")"
    # BLOCK-WORTHY: invariant by design -- the launcher's mount contract;
    # with no kanban root there is no directory to start the shell in.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "entrypoint.kanban_root_missing" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: entrypoint-kanban-root-01
    exit 1
fi

# ---------------------------------------------------------------------------
# Condition 2: HOME names an existing directory.
#
# The launcher mounts the operator's real $HOME at a matching container path
# and exports HOME to match, so the login shell below sources the operator's
# real dotfiles and the provider CLI reads real credentials from ~/.claude.
# A missing or unmounted HOME leaves that login shell sourcing nothing.
# ---------------------------------------------------------------------------
_CONTAINER_HOME="${HOME:-}"
if [[ -z "${_CONTAINER_HOME}" || ! -d "${_CONTAINER_HOME}" ]]; then
    # shellcheck disable=SC2016
    _message="entrypoint.sh refused: HOME is not set to an existing directory: '${_CONTAINER_HOME}'. team/scripts/container-shell.sh mounts and exports your host \$HOME automatically; when invoking the container engine directly, pass -v \"\$HOME:\$HOME\" -e \"HOME=\$HOME\". Run the remedy on the host, from a pgai-agent-kanban checkout."
    _remedy="$(_launch_remedy "$(printf '%q' "${_KANBAN_ROOT}")")"
    # BLOCK-WORTHY: invariant by design -- the launcher's mount contract;
    # without the operator's home the login shell has no dotfiles or
    # provider credentials.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "entrypoint.home_missing" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: entrypoint-home-01
    exit 1
fi

# ---------------------------------------------------------------------------
# Condition 3: the kanban root is an install.sh-populated install, not a raw
# repository checkout.
#
# The two layouts put helpers at different paths: install.sh copies
# team/scripts/ (source layout) to scripts/ (install layout) at the kanban
# root, so scripts/pseudocron.py exists only in an install. A repository
# checkout keeps its helpers at team/scripts/ instead and has no top-level
# scripts/ at all — mounted in an install's place, none of the runbook
# commands in docs/docker.md resolve.
# ---------------------------------------------------------------------------
if [[ ! -e "${_KANBAN_ROOT}/scripts/pseudocron.py" ]]; then
    if [[ -d "${_KANBAN_ROOT}/team/scripts" ]]; then
        _error_key="entrypoint.root_is_checkout"
        _message="entrypoint.sh refused: '${_KANBAN_ROOT}' looks like a raw repository checkout, not an install.sh-populated kanban install: helpers were found at team/scripts/ (checkout layout) instead of scripts/ (install layout, e.g. scripts/pseudocron.py). Run the remedy on the host: it installs from this checkout into install.sh's default location and mounts that install instead of the checkout."
        _remedy="$(printf 'cd %q' "${_KANBAN_ROOT}") && ${_INSTALL_THEN_LAUNCH}"
    else
        _error_key="entrypoint.root_not_install"
        _message="entrypoint.sh refused: '${_KANBAN_ROOT}' is not an install.sh-populated kanban install: scripts/pseudocron.py is missing. Run the remedy on the host, from a pgai-agent-kanban checkout: it installs into install.sh's default location and mounts that install instead."
        _remedy="${_INSTALL_THEN_LAUNCH}"
    fi
    # BLOCK-WORTHY: invariant by design -- the launcher's mount contract;
    # a checkout or a non-install has none of the install-layout helpers
    # the container's runbook commands call.
    PGAI_PROJECT_NAME="" pgai_emit_error_contract "${_error_key}" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: entrypoint-install-root-01
    exit 1
fi

cd "${_KANBAN_ROOT}"

# The container prompt is applied only to a shell on a terminal; a shell
# reading piped or closed stdin is the login shell it always was, so no
# script's output changes. The start-up file sits beside the emitter.
_PROMPT_RC="${_LAYOUT_ROOT}/team/scripts/lib/container_prompt.sh"
if [[ -t 0 && -t 2 && -r "${_PROMPT_RC}" ]]; then
    exec bash --rcfile "${_PROMPT_RC}" -i
fi
exec bash -l
