#!/usr/bin/env bash
# team/scripts/lib/container_mounts.sh
#
# The workspace container's standard mounts and environment, assembled in
# one place for every script that starts the kanban container
# (container-shell.sh, container-up.sh).
#
# What it assembles
# -----------------
#   - The operator's $HOME and the kanban root, each validated as an
#     existing directory and resolved with realpath, bind-mounted at the
#     SAME path inside the container, so no path needs translating on
#     either side of the mount.
#   - The kanban's temp root, the third standard mount: the path
#     pgai_temp_dir (lib/temp.sh) resolves for that kanban root --
#     PGAI_AGENT_KANBAN_TEMP_DIR when set, else the root's kanban.cfg
#     [paths] tmp_root / tmp_subdir, else the default temp root -- created
#     on the host with mode 700 when absent (an existing one is used as
#     found), resolved with realpath and bind-mounted at the same path, so
#     task worktrees and wake records live on the host's filesystem rather
#     than the container's own writable layer, and outlive the container.
#   - HOME exported as the mounted host home (the entrypoint's login bash
#     then sources the operator's real dotfiles, not the image-baked
#     user's), PGAI_AGENT_KANBAN_ROOT_PATH exported as the mounted
#     kanban root (docker/entrypoint.sh verifies it and cd's there), and
#     PGAI_AGENT_KANBAN_TEMP_DIR exported as the mounted temp root, so
#     host and container resolve the same temp root.
#   - Each registered project's dev tree (projects.cfg, each project's
#     dev_tree_path through pp_resolve_dev_tree, so a blank one takes the
#     install-wide [paths] dev_tree_path), which a wake of that project
#     needs: one bind mount at its resolved path, and one more from there to
#     the path as configured when the two differ (a symlink in it), each
#     left out when a folder already mounted holds it. A tree that is not a
#     directory on the host, or whose path holds a ':', adds nothing; a
#     registry that cannot be read adds nothing and prints nothing.
#   - Each extra "<host-path>:<container-path>" mount the caller was given
#     (the --mount flag), as one more bind mount after the standard ones.
#
# The mounts and environment use only flags docker and podman both accept
# ("-v H:C", "-e K=V"), so callers need no engine-specific branching. The
# one engine-specific flag is added here, not by callers: when kanban.cfg
# [docker] docker_exe names podman, the arguments start with
# "--userns=keep-id". The images run as an unprivileged user, and rootless
# podman otherwise maps that user to a host subuid that cannot write the
# operator's bind-mounted files (the operator's own files map to container
# root); keep-id maps the operator's uid and gid into the container
# unchanged. With docker (the default) the arguments carry no such flag.
# The engine NAME is read from kanban.cfg only -- whether that binary is on
# PATH is still the caller's resolve_docker_exe check, made afterwards.
# This file never calls a container engine itself: callers pass the
# assembled arguments to pgai_docker (lib/docker_use.sh), which records the
# run in the docker-use log.
#
# Validation order, and why it matters to callers
# -----------------------------------------------
#   1. kanban root   missing / not a directory      -> return 1
#   2. $HOME         missing / not a directory      -> return 1
#   3. extra mounts  a value without ':'            -> return 2
#   4. temp root     cannot be made a directory     -> return 1
# Every check is local to the arguments and the filesystem, so a caller
# runs this BEFORE resolving its container engine: a malformed --mount is
# then a usage error (exit 2) on every host, including one with no engine
# installed, rather than being masked by an unrelated engine failure. The
# temp root is created only after every argument check has passed, so a
# refused call creates nothing.
#
# Public API
# ----------
#   container_mounts_assemble <caller-name> <kanban-root> <home> [<host:container> ...]
#       Validates and resolves the three standard mount sources and the
#       extra mounts, then sets, in the caller's shell:
#         CONTAINER_MOUNTS_KANBAN_ROOT  the realpath'd kanban root
#         CONTAINER_MOUNTS_HOME         the realpath'd home directory
#         CONTAINER_MOUNTS_TEMP_ROOT    the realpath'd temp root
#         CONTAINER_MOUNTS_ARGS         array, in this order:
#             [--userns=keep-id]          (podman only, see above)
#             -v HOME:HOME -v ROOT:ROOT -v TEMP:TEMP
#             -e HOME=HOME -e PGAI_AGENT_KANBAN_ROOT_PATH=ROOT
#             -e PGAI_AGENT_KANBAN_TEMP_DIR=TEMP
#             [-v TREE:TREE | -v TREE:CONFIGURED ...]  (dev trees, above)
#             [-v EXTRA ...]
#       Each argument is one array element, so a path holding a space
#       reaches the engine as one argument.
#       Returns 0 on success; 1 when the kanban root or home is missing, or
#       the temp root cannot be made a directory; 2 when an extra mount is
#       malformed. A missing path or malformed mount puts one line on
#       stderr, prefixed "<caller-name>: " and naming the offending value;
#       a temp root that cannot be made puts the dual-channel block
#       container_mounts.temp_root_unavailable there. On failure the four
#       variables are left empty. The function returns
#       rather than exits, so callers map the status to their own exit:
#
#           container_mounts_assemble "${_SCRIPT_NAME}" \
#               "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" "${HOME:-}" \
#               "${EXTRA_MOUNTS[@]}" || exit $?
#           pgai_docker "${engine}" run --rm -it --init \
#               "${CONTAINER_MOUNTS_ARGS[@]}" "${image}"
#
#   container_mounts_engine_flags <kanban-root>
#       Print, one per line, the engine-specific run flags for the engine
#       kanban.cfg [docker] docker_exe names (default docker): the
#       user-namespace mapping for podman, nothing for docker. Never fails;
#       a missing kanban.cfg reads as docker.

[[ -n "${_PGAI_CONTAINER_MOUNTS_SH_LOADED:-}" ]] && return 0
_PGAI_CONTAINER_MOUNTS_SH_LOADED=1

# This file's directory, as an absolute path resolved once at load: no
# function depends on the caller's current directory or on whether this
# file was named by a relative path.
_CONTAINER_MOUNTS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || _CONTAINER_MOUNTS_LIB_DIR=""

# The temp-root resolver every other reader uses (pgai_temp_dir), and the
# dual-channel emitter for the temp-root refusal.
# shellcheck source=temp.sh
source "${_CONTAINER_MOUNTS_LIB_DIR}/temp.sh"
if ! declare -F pgai_emit_error_contract >/dev/null 2>&1; then
    # shellcheck source=error_contract.sh
    source "${_CONTAINER_MOUNTS_LIB_DIR}/error_contract.sh"
fi

CONTAINER_MOUNTS_KANBAN_ROOT=""
CONTAINER_MOUNTS_HOME=""
CONTAINER_MOUNTS_TEMP_ROOT=""
CONTAINER_MOUNTS_ARGS=()

container_mounts_engine_flags() {
    local kanban_root="${1:-}"
    if ! command -v read_ini >/dev/null 2>&1; then
        # shellcheck source=ini_parser.sh
        source "${_CONTAINER_MOUNTS_LIB_DIR}/ini_parser.sh" || return 0
    fi
    local engine
    engine="$(read_ini "${kanban_root}/kanban.cfg" docker docker_exe "docker" 2>/dev/null || true)"
    engine="${engine:-docker}"
    case "$(basename -- "${engine}")" in
        podman*) printf '%s\n' "--userns=keep-id" ;;
    esac
    return 0
}

container_mounts_assemble() {
    local caller="${1:-container_mounts.sh}"
    local kanban_root="${2:-}"
    local home="${3:-}"
    shift 3 2>/dev/null || shift $#

    CONTAINER_MOUNTS_KANBAN_ROOT=""
    CONTAINER_MOUNTS_HOME=""
    CONTAINER_MOUNTS_TEMP_ROOT=""
    CONTAINER_MOUNTS_ARGS=()

    if [[ -z "${kanban_root}" || ! -d "${kanban_root}" ]]; then
        echo "${caller}: PGAI_AGENT_KANBAN_ROOT_PATH is not set to an existing directory: '${kanban_root}'" >&2
        return 1
    fi
    kanban_root="$(realpath "${kanban_root}")" || return 1

    if [[ -z "${home}" || ! -d "${home}" ]]; then
        echo "${caller}: \$HOME is not set to an existing directory: '${home}'" >&2
        return 1
    fi
    home="$(realpath "${home}")" || return 1

    local extra_flags=() mount_spec
    for mount_spec in "$@"; do
        if [[ "${mount_spec}" != *:* ]]; then
            echo "${caller}: --mount value must be '<host-path>:<container-path>': '${mount_spec}'" >&2
            return 2
        fi
        extra_flags+=(-v "${mount_spec}")
    done

    local temp_root
    temp_root="$(_container_mounts_temp_root "${caller}" "${kanban_root}" "${home}")" || return 1

    local engine_flags=()
    mapfile -t engine_flags < <(container_mounts_engine_flags "${kanban_root}")

    local tree_flags=() tree_mount
    while IFS= read -r tree_mount; do
        [[ -n "${tree_mount}" ]] && tree_flags+=(-v "${tree_mount}")
    done < <(_container_mounts_dev_tree_mounts "${kanban_root}" "${home}" "${kanban_root}" "${temp_root}" \
        "${@}")

    CONTAINER_MOUNTS_KANBAN_ROOT="${kanban_root}"
    CONTAINER_MOUNTS_HOME="${home}"
    CONTAINER_MOUNTS_TEMP_ROOT="${temp_root}"
    CONTAINER_MOUNTS_ARGS=(
        "${engine_flags[@]}"
        -v "${home}:${home}"
        -v "${kanban_root}:${kanban_root}"
        -v "${temp_root}:${temp_root}"
        -e "HOME=${home}"
        -e "PGAI_AGENT_KANBAN_ROOT_PATH=${kanban_root}"
        -e "PGAI_AGENT_KANBAN_TEMP_DIR=${temp_root}"
        "${tree_flags[@]}"
        "${extra_flags[@]}"
    )
    return 0
}

# _container_mounts_dev_trees <kanban-root>
# Print the dev tree of each project registered in <kanban-root>'s
# projects.cfg, one per line as its setting spells it (pp_resolve_dev_tree:
# the project's dev_tree_path, else the install-wide one). It runs in a
# subshell with KANBAN_ROOT set to <kanban-root>, which projects.sh and
# project_paths.sh read, and keeps their notes (no registry, a project
# borrowing the install-wide tree) off the caller's output.
_container_mounts_dev_trees() {
    (
        export KANBAN_ROOT="$1"
        # shellcheck source=project_paths.sh
        source "${_CONTAINER_MOUNTS_LIB_DIR}/project_paths.sh" || exit 0
        # shellcheck source=projects.sh
        source "${_CONTAINER_MOUNTS_LIB_DIR}/projects.sh" || exit 0
        local names name
        names="$(projects_cfg_list)" || exit 0
        while IFS= read -r name; do
            [[ -n "${name}" ]] && pp_resolve_dev_tree "${name}"
        done <<< "${names}"
        exit 0
    ) 2>/dev/null
}

# _container_mounts_dev_tree_mounts <kanban-root> <mounted-dir>... [<host:container[:opts]>...]
# Print the "<source>:<destination>" bind mounts the registered projects'
# dev trees need, one per line: for each tree that is a directory on the
# host and holds no ':', its resolved path mounted at itself, then -- when
# the configured spelling is absolute and differs -- the resolved path
# mounted at that spelling. A destination is left out when it lies in a
# folder already mounted: one of the <mounted-dir>s, a --mount target
# (the value's second field), or a mount printed before it, so a tree two
# projects share is mounted once and an engine never sees a duplicate
# mount point.
_container_mounts_dev_tree_mounts() {
    local kanban_root="$1"
    shift
    local -a covered=()
    local arg rest
    for arg in "$@"; do
        if [[ "${arg}" == *:* ]]; then
            rest="${arg#*:}"
            covered+=("${rest%%:*}")
        else
            covered+=("${arg}")
        fi
    done
    local tree resolved configured destination
    while IFS= read -r tree; do
        [[ -n "${tree}" && "${tree}" != *:* && -d "${tree}" ]] || continue
        resolved="$(realpath -- "${tree}" 2>/dev/null)" || continue
        configured="${tree%"${tree##*[!/]}"}"
        for destination in "${resolved}" "${configured}"; do
            [[ "${destination}" == /* ]] || continue
            _container_mounts_covered "${destination}" "${covered[@]}" && continue
            printf '%s:%s\n' "${resolved}" "${destination}"
            covered+=("${destination}")
        done
    done < <(_container_mounts_dev_trees "${kanban_root}")
    return 0
}

# _container_mounts_covered <path> <mounted-dir>...
# Succeed when <path> is one of the <mounted-dir>s or lies inside one.
_container_mounts_covered() {
    local path="$1" dir
    shift
    for dir in "$@"; do
        dir="${dir%/}"
        [[ "${path}" == "${dir}" || "${path}" == "${dir}/"* || -z "${dir}" ]] && return 0
    done
    return 1
}

# _container_mounts_temp_root <caller-name> <kanban-root> <home>
# Print the realpath'd temp root of <kanban-root>, resolved by pgai_temp_dir
# against that root's kanban.cfg (PGAI_AGENT_KANBAN_TEMP_DIR still wins) and
# created with mode 700 when absent -- pgai_temp_dir's mkdir -p runs under
# umask 077 -- while an existing one keeps its mode. Returns 1, printing the
# dual-channel refusal on stderr, when the path is not a directory after
# that (a file is in the way, or this user cannot create it). Repeating the
# mkdir fails the same way in both cases, so the remedy instead points
# PGAI_AGENT_KANBAN_TEMP_DIR -- which outranks kanban.cfg, so it clears
# either cause -- at another location and says to rerun the caller from the
# same shell. The remedy is the first of these that applies:
#   1. a candidate under <home> this user can create or use
#      (_container_mounts_creatable_temp_root): export that path;
#   2. else, when ${TMPDIR:-/tmp} is a directory this user can write and
#      search: export the output of mktemp -d there, which creates a new
#      private (mode 700) directory when the remedy is run;
#   3. else no usable location is known: the remedy lists the home and
#      ${TMPDIR:-/tmp} with ls -ld, states that no temp root this user can
#      create was found, and names what the operator must provide -- a
#      directory this user can write, exported as PGAI_AGENT_KANBAN_TEMP_DIR.
#      It names no path as creatable.
_container_mounts_temp_root() {
    local caller="$1" kanban_root="$2" home="$3" temp_root resolved
    temp_root="$(umask 077 && pgai_temp_dir "${kanban_root}/kanban.cfg")"
    if [[ -n "${temp_root}" && -d "${temp_root}" ]] && resolved="$(realpath -- "${temp_root}")"; then
        printf '%s\n' "${resolved}"
        return 0
    fi
    local message remedy alternative scratch_dir="${TMPDIR:-/tmp}"
    message="${caller} refused: the kanban temp root '${temp_root}' (PGAI_AGENT_KANBAN_TEMP_DIR, else ${kanban_root}/kanban.cfg [paths] tmp_root / tmp_subdir) is not a directory and could not be created, so it cannot be bind-mounted into the container. Nothing was started."
    if alternative="$(_container_mounts_creatable_temp_root "${temp_root}" "${home}")"; then
        remedy="$(printf 'export PGAI_AGENT_KANBAN_TEMP_DIR=%q  # a temp root this user can create; then run %s again from this shell' \
            "${alternative}" "${caller}")"
    elif [[ -d "${scratch_dir}" && -w "${scratch_dir}" && -x "${scratch_dir}" ]]; then
        # anti-pattern-allowlist: 2 (justification: printed remedy text run by the reader; this script creates
        # nothing, and the mktemp template it prints sits under ${TMPDIR:-/tmp}, filled in by %q below)
        # shellcheck disable=SC2016  # the $(mktemp ...) is remedy text, run by the reader
        remedy="$(printf 'export PGAI_AGENT_KANBAN_TEMP_DIR="$(mktemp -d %q)"  # no temp root under %q is usable, so this creates a new private one in %q; then run %s again from this shell' \
            "${scratch_dir%/}/pgai_kanban_tmp.XXXXXX" "${home}" "${scratch_dir}" "${caller}")"
    else
        remedy="$(printf 'ls -ld -- %q %q  # no temp root this user can create was found under either; provide a directory this user can write, export PGAI_AGENT_KANBAN_TEMP_DIR naming it, then run %s again from this shell' \
            "${home}" "${scratch_dir}" "${caller}")"
    fi
    # BLOCK-WORTHY: the container's temp root would sit on its own image layer, apart from the host's; nothing starts.
    pgai_emit_error_contract "container_mounts.temp_root_unavailable" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-mounts-temp-root-01
    return 1
}

# _container_mounts_creatable_temp_root <failed-temp-root> <home>
# Print the first candidate temp root under <home> -- ~/.cache/pgai_kanban_tmp,
# then ~/pgai_kanban_tmp -- that is not <failed-temp-root> and that this user
# can use: an existing writable directory, or an absent path whose nearest
# existing ancestor is a writable, searchable directory (so a later
# mkdir -p of it succeeds), and return 0. When neither qualifies (the home
# is not writable by this user, say, or both paths are files) print nothing
# and return 1, so the caller never names an unusable path as creatable.
# Creates nothing.
_container_mounts_creatable_temp_root() {
    local failed="$1" home="$2" candidate ancestor failed_canon
    failed_canon="$(realpath -m -- "${failed}" 2>/dev/null || printf '%s' "${failed}")"
    local candidates=("${home}/.cache/pgai_kanban_tmp" "${home}/pgai_kanban_tmp")
    for candidate in "${candidates[@]}"; do
        [[ "$(realpath -m -- "${candidate}" 2>/dev/null)" == "${failed_canon}" ]] && continue
        if [[ -e "${candidate}" ]]; then
            [[ -d "${candidate}" && -w "${candidate}" && -x "${candidate}" ]] || continue
        else
            ancestor="${candidate%/*}"
            while [[ -n "${ancestor}" && ! -e "${ancestor}" ]]; do
                ancestor="${ancestor%/*}"
            done
            [[ -d "${ancestor:-/}" && -w "${ancestor:-/}" && -x "${ancestor:-/}" ]] || continue
        fi
        printf '%s\n' "${candidate}"
        return 0
    done
    return 1
}
