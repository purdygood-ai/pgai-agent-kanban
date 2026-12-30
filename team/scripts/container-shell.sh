#!/usr/bin/env bash
# team/scripts/container-shell.sh
# An interactive shell in the pgai-agent-kanban workspace container.
#
# First it looks for the managed container of this kanban root -- the one
# container-up.sh runs, named by --name, else kanban.cfg [docker]
# container_name, else pgai-kanban -- with one read-only "container inspect"
# (lib/container_common.sh, as container-up.sh and container-status.sh do).
#
#   * Running: it runs the image's entrypoint inside it again ("<engine>
#     exec -it -w <kanban root> NAME /entrypoint.sh"), which opens the same
#     shell the container started with: in the kanban root, not the image's
#     own working directory, with the container's prompt (kanban.cfg
#     [docker] shell_prompt, see docker/entrypoint.sh). Its resolution line
#     says it attached and names the container. --image-tag, --flavor,
#     --build, --rebuild and --mount only apply to a new container, so any
#     of them given here is refused (exit 2) with a remedy that adds --new.
#     A container whose image is not a kanban image (its configured
#     entrypoint is not /entrypoint.sh) is refused (exit 1) before the exec;
#     the remedy stops it and starts one of a kanban image.
#   * Absent or stopped: it starts a temporary container ("<engine> run --rm
#     -it --init") with the standard workspace mounts and environment, and
#     its resolution line says it started a temporary container.
#
# Before a temporary container's run, the image step it shares with
# container-up.sh (lib/container_image_ensure.sh) checks the image is in the
# engine's store. Without --build or --rebuild nothing is built or pulled: a
# missing image is refused (exit 1), and for pgai-kanban:latest or
# pgai-kanban:FLAVOR the remedy is the same command with --build. --build
# first builds a missing kanban image (pgai-kanban:TAG) through this root's
# scripts/container-build.sh -- pgai-kanban:latest from the first declared
# flavor, which the default tag is then set to -- and --rebuild builds it
# even when present. Neither ever builds or pulls any other image, and a
# failed build stops the command before the run, naming the flavor. Inside
# an agent wake a build is never run: the command prints one SKIPPED line and
# exits 0 (lib/container_tier.sh). The image run must be a kanban image --
# its configured entrypoint is /entrypoint.sh, which every
# docker/<flavor>/Dockerfile sets; any other (a flavor's base image, say) is
# refused (exit 1) before the run, with "container-up.sh --flavor FLAVOR
# --build" as the remedy.
#
# --new skips the lookup and always starts a temporary container, beside the
# managed one when that runs. The image's ENTRYPOINT (docker/entrypoint.sh)
# verifies PGAI_AGENT_KANBAN_ROOT_PATH, cd's there, and execs the shell with
# the container's prompt -- for the temporary container this script's job is
# only to supply the mounts, env, and TTY the entrypoint depends on.
#
# The engine is kanban.cfg [docker] docker_exe (docker by default, podman
# when configured -- see team/scripts/lib/docker_engine.sh). The temporary
# run passes --init (Docker and Podman both accept it), so the engine's init
# is PID 1 and the entrypoint's shell runs as its child. PID 1 inherits
# every orphaned process in the container, and only a PID 1 that reaps them
# keeps them from staying zombies; with --init that holds whatever the
# entrypoint ends in. Under podman the flag needs the engine's init binary
# (catatonit) on the host.
#
# Usage:
#   container-shell.sh [OPTIONS]
#
# Options:
#   --new                     Always start a temporary container, even when
#                             the managed container runs.
#   --name NAME               The managed container to attach to. Default:
#                             kanban.cfg [docker] container_name, else
#                             pgai-kanban, as container-up.sh.
#   -t, --image-tag TAG       Image for a temporary container: a kanban
#                             image (pgai-kanban:TAG), never a base image.
#                             Default: kanban.cfg [docker] image, else
#                             pgai-kanban:latest, as container-up.sh.
#   --flavor FLAVOR           Short for --image-tag pgai-kanban:FLAVOR. Not
#                             with --image-tag.
#   --build                   Build a missing kanban image first with
#                             scripts/container-build.sh, then start it.
#   --rebuild                 As --build, but build even when the image is
#                             present.
#   --mount HOST:CONTAINER    Extra bind mount for a temporary container
#                             ("<host-path>:<container-path>"). Repeatable.
#   --kanban-root PATH        Override PGAI_AGENT_KANBAN_ROOT_PATH.
#   -h, --help                Print this usage and exit 0.
#
# Standard mounts of a temporary container (always applied, at matching
# host/container paths so no translation is needed on either side):
#   $HOME                          -> same path in the container
#   $PGAI_AGENT_KANBAN_ROOT_PATH   -> same path in the container
#   the kanban's temp root         -> same path in the container
#     ($PGAI_AGENT_KANBAN_TEMP_DIR, else kanban.cfg [paths] tmp_root /
#     tmp_subdir, else the default temp root; created with mode 700 when
#     absent, so it lives on the host's filesystem, not the container's
#     own writable layer)
#   each registered project's dev tree, outside the mounts above and any
#   --mount target -> its resolved path, and its configured spelling when
#   a symlink makes the two differ
#
# Environment exported into a temporary container:
#   HOME                           set to the mounted host $HOME so the
#                                  entrypoint's login bash sources the
#                                  operator's real dotfiles, not the
#                                  image-baked user's.
#   PGAI_AGENT_KANBAN_ROOT_PATH    set to the mounted kanban root.
#   PGAI_AGENT_KANBAN_TEMP_DIR     set to the mounted temp root, so host
#                                  and container use the same one.
#
# The standard mounts, the environment and the --mount extras are assembled
# by team/scripts/lib/container_mounts.sh, shared with container-up.sh, so
# every kanban container sees the same paths.
#
# Every engine call goes through pgai_docker (lib/docker_use.sh): the exec
# or the run is recorded in the docker-use log; the inspect is a read-only
# probe and is not.
#
# Exit codes:
#   0  the shell exited normally (the shell's own exit status is what the
#      caller sees)
#   1  a required path (kanban root or HOME) is missing, the temp root
#      cannot be created, the configured
#      engine binary cannot be resolved, the engine's state query for the
#      managed container failed or found it started for another kanban
#      root, the image of a temporary container is
#      missing (without --build) or cannot be built (not a kanban image
#      name, or its build failed), or the image to run or attach to is not
#      a kanban image (its entrypoint is not /entrypoint.sh)
#   2  usage error (unknown flag, missing argument, malformed --mount value,
#      --flavor with --image-tag), or --image-tag, --flavor, --build,
#      --rebuild or --mount given without --new while the managed container
#      runs

set -euo pipefail
ENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1  # this script reads --kanban-root itself
# shellcheck source=lib/env_bootstrap.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env_bootstrap.sh"

_SCRIPT_NAME="$(basename "${BASH_SOURCE[0]}")"
_SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

_SCRIPT_PATH="${_SCRIPT_DIR}/${_SCRIPT_NAME}"

# shellcheck source=lib/error_contract.sh
source "${_SCRIPT_DIR}/lib/error_contract.sh"
# shellcheck source=lib/docker_engine.sh
source "${_SCRIPT_DIR}/lib/docker_engine.sh"
# shellcheck source=lib/docker_use.sh
source "${_SCRIPT_DIR}/lib/docker_use.sh"
# shellcheck source=lib/script_common.sh
source "${_SCRIPT_DIR}/lib/script_common.sh"
# shellcheck source=lib/container_mounts.sh
source "${_SCRIPT_DIR}/lib/container_mounts.sh"
# shellcheck source=lib/ini_parser.sh
source "${_SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/temp.sh
source "${_SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/container_common.sh
source "${_SCRIPT_DIR}/lib/container_common.sh"
# shellcheck source=lib/container_tier.sh
source "${_SCRIPT_DIR}/lib/container_tier.sh"
# shellcheck source=lib/dev_tree.sh
source "${_SCRIPT_DIR}/lib/dev_tree.sh"
# shellcheck source=lib/container_image_ensure.sh
source "${_SCRIPT_DIR}/lib/container_image_ensure.sh"

_MODULE="pgai_agent_kanban.container.lifecycle"
# The managed container's name when neither --name nor kanban.cfg [docker]
# container_name gives one: the same default container-up.sh uses.
_DEFAULT_NAME="pgai-kanban"

# The image run when no --image-tag or --flavor is given and kanban.cfg
# [docker] image is unset: the same default container-up.sh uses, which
# --build sets to the first declared flavor when it is missing.
_DEFAULT_IMAGE_TAG="pgai-kanban:latest"

# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------
# Usage text as data (per lib/script_common.sh's documented convention).
# This script's usage intentionally prints to stderr on BOTH the --help
# (exit 0) and error (exit 2) paths — print_usage_and_exit's stdout-on-0
# contract does not fit that shape, so the destination is pinned here
# instead of delegated.
_USAGE_TEXT="$(cat <<EOF
Usage: ${_SCRIPT_NAME} [OPTIONS]

Opens an interactive shell in the pgai-agent-kanban container.

When the managed container (the one container-up.sh runs: --name, else
kanban.cfg [docker] container_name, else ${_DEFAULT_NAME}) is running, it
attaches: it runs the image's entrypoint (/entrypoint.sh) inside that
container with the engine's exec, which opens a shell in the kanban root
with the container's prompt, and says it attached and names the container.
--image-tag, --flavor, --build, --rebuild and --mount only apply to a new
container, so they are refused there unless --new is given.

Otherwise it starts a temporary container (removed when the shell exits)
and says so: HOME, the kanban root and the temp root are mounted at
matching host/container paths, PGAI_AGENT_KANBAN_ROOT_PATH and
PGAI_AGENT_KANBAN_TEMP_DIR are exported, and the image's entrypoint
(docker/entrypoint.sh) cd's into the kanban root and execs the shell.

Either shell shows the container's prompt: kanban.cfg [docker]
shell_prompt, else the container's name in blue and the directory in
purple; shell_prompt = none keeps your own.

Options:
  --new                      Always start a temporary container, even when
                             the managed container runs.
  --name NAME                The managed container to attach to. Default:
                             kanban.cfg [docker] container_name, else
                             ${_DEFAULT_NAME}.
  -t, --image-tag TAG        Image for a temporary container: a kanban image
                             (pgai-kanban:TAG), never a base image. Default:
                             kanban.cfg [docker] image, else
                             ${_DEFAULT_IMAGE_TAG}.
  --flavor FLAVOR            Short for --image-tag pgai-kanban:FLAVOR
                             (debian, rocky9, claude-abliterated). Not with
                             --image-tag.
  --build                    When the image is missing, build it first with
                             this root's scripts/container-build.sh, then
                             start it: pgai-kanban:FLAVOR from that flavor;
                             ${_DEFAULT_IMAGE_TAG} from the first declared
                             flavor, setting ${_DEFAULT_IMAGE_TAG} to it. A
                             present image is not rebuilt. Only a pgai-kanban
                             image is ever built; nothing is ever pulled.
  --rebuild                  As --build, but build even when the image is
                             present (${_DEFAULT_IMAGE_TAG}: the flavor it
                             names now, and the tag moves to the new image).
  --mount HOST:CONTAINER     Extra bind mount for a temporary container
                             ("<host-path>:<container-path>"). Repeatable.
  --kanban-root PATH         Override PGAI_AGENT_KANBAN_ROOT_PATH.
  -h, --help                 Print this usage and exit 0.

Standard mounts of a temporary container (always applied):
  \$HOME                          -> same path in the container
  \$PGAI_AGENT_KANBAN_ROOT_PATH   -> same path in the container
  the kanban's temp root         -> same path in the container
                                  (\$PGAI_AGENT_KANBAN_TEMP_DIR, else
                                  kanban.cfg [paths] tmp_root /
                                  tmp_subdir, else the default temp root;
                                  created with mode 700 when absent)
  each registered project's dev  -> its resolved path (and its configured
  tree outside those and any        spelling when a symlink makes the two
  --mount target                    differ)

Environment:
  PGAI_AGENT_KANBAN_ROOT_PATH   Kanban root directory. Required (or
                                --kanban-root). Must name an existing
                                directory.
  HOME                          Operator home directory. Must name an
                                existing directory.
  PGAI_AGENT_KANBAN_TEMP_DIR    Temp root, when set (above). A temporary
                                container gets it exported as the mounted
                                temp root, as it gets HOME and
                                PGAI_AGENT_KANBAN_ROOT_PATH.

The container engine (docker or podman) is resolved from kanban.cfg
[docker] docker_exe -- see team/scripts/lib/docker_engine.sh. Works
identically under either engine; the exec and run invocations use only
flags both engines share. The temporary run passes --init: the engine's
init runs as PID 1 and reaps orphaned processes, so none stays a zombie
whatever the entrypoint ends in.

Without --build or --rebuild nothing is built or pulled, and a temporary
container's missing image is refused: for ${_DEFAULT_IMAGE_TAG} or
pgai-kanban:FLAVOR the remedy is this command with --build; for a
pgai-kanban tag that names no flavor it builds the first declared flavor
with scripts/container-build.sh and tags that image with the name asked
for. A build runs only when a temporary container is about to be started,
and never inside an agent wake (the command prints SKIPPED and exits 0).

The image must be a kanban image, one whose configured entrypoint is
/entrypoint.sh (every docker/FLAVOR/Dockerfile sets it). Any other -- the
base image a flavor builds on, say -- is refused before a temporary
container is run or a shell is opened in the managed one; the remedy builds
the flavor built on that base image (else the first declared flavor) and
starts it with scripts/container-up.sh --flavor FLAVOR --build, stopping
the managed container first when it runs.

Exit codes: the shell's own status, or 0 when skipped inside an agent wake;
1 a missing path, a temp root that cannot be created, no engine, a failed
state query, a managed container of another kanban root's, a temporary
container's image missing, not buildable or
failing to build, or an image that is not a kanban image; 2 usage error
(--flavor with --image-tag included), or --image-tag, --flavor, --build,
--rebuild or --mount without --new while the managed container runs.
EOF
)"

# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

# _refuse_engine WHAT DETAIL REMEDY
# The state query for the managed container failed (anything but "no such
# container"; lib/container_common.sh calls this), so whether to attach or
# start a temporary container cannot be decided.
_refuse_engine() {
    local message="${_SCRIPT_NAME} refused: ${1} failed: ${2:-no error text}. Whether container '${NAME}' runs is unknown, so no shell was opened and nothing was started; --new skips this check and starts a temporary container."
    # BLOCK-WORTHY: verification unable to run -- the engine cannot say whether the managed container runs.
    pgai_emit_error_contract "container_shell.engine_failed" "${message}" "${3}"
    # CENSUS-ANCHOR: container-shell-engine-failed-01
    exit 1
}

# _refuse_other_root OTHER_ROOT
# Container ${NAME} was started for another kanban root that exists on
# this host (lib/container_common.sh calls this): it is that install's
# container, so this one leaves it as it is.
_refuse_other_root() {
    # BLOCK-WORTHY: invariant by design -- a shell in another install's container would act on that install's board.
    pgai_emit_error_contract "container_shell.container_of_another_root" \
        "$(container_other_root_message "$1")" "$(container_other_root_remedy)"
    # CENSUS-ANCHOR: container-shell-other-root-01
    exit 1
}

# _refuse_flavor_usage DETAIL
# --flavor cannot name the image: it was given with --image-tag, or its value
# is not a flavor name. Refused before any engine call.
_refuse_flavor_usage() {
    local message="${_SCRIPT_NAME} refused: ${1}. Nothing was built or started."
    local remedy
    remedy="$(printf '%q --help' "${_SCRIPT_PATH}")"
    # BLOCK-WORTHY: invariant by design -- an image named two ways, or by a malformed flavor, is never guessed at.
    pgai_emit_error_contract "container_shell.usage" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-shell-usage-01
    exit 2
}

# _new_container_options
# Echoes the options given that apply only to a new container (--image-tag,
# --flavor, --build, --rebuild, --mount), space-separated; empty when none.
_new_container_options() {
    local -a given=()
    [[ "${_IMAGE_TAG_GIVEN}" -eq 1 ]] && given+=(--image-tag)
    [[ -n "${FLAVOR}" ]] && given+=(--flavor)
    [[ "${BUILD_MODE}" != "none" ]] && given+=("--${BUILD_MODE}")
    [[ ${#EXTRA_MOUNTS[@]} -gt 0 ]] && given+=(--mount)
    printf '%s\n' "${given[*]}"
}

# _refuse_new_required OPTIONS
# OPTIONS (from _new_container_options) were given while the managed
# container runs. Each applies only to a new container -- its image, a build
# of that image, or its mounts -- and cannot apply to the running one, so
# none is dropped silently: the remedy repeats the command with --new.
_refuse_new_required() {
    local -a options
    read -r -a options <<<"$1"
    local given remedy count="${#options[@]}"
    if [[ "${count}" -eq 1 ]]; then
        given="${options[0]} only applies"
    else
        given="$(printf '%s, ' "${options[@]:0:count-1}")"
        given="${given%, } and ${options[count-1]} only apply"
    fi
    local message="${_SCRIPT_NAME} refused: container '${NAME}' is running, so this would attach to it, but ${given} to a new container and cannot apply to a running one. Add --new to start a temporary container instead, or drop the option to attach. Nothing was built or started."
    remedy="$(printf '%q --new' "${_SCRIPT_PATH}")$(printf ' %q' "${_ORIGINAL_ARGS[@]}")"
    # BLOCK-WORTHY: invariant by design -- options for a new container never silently drop on an attach.
    pgai_emit_error_contract "container_shell.new_required" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-shell-new-required-01
    exit 2
}

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
_ORIGINAL_ARGS=("$@")
IMAGE_TAG=""
_IMAGE_TAG_GIVEN=0
FLAVOR=""
BUILD_MODE="none"
EXTRA_MOUNTS=()
KANBAN_ROOT_OVERRIDE=""
NAME=""
NEW=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        -t|--image-tag)
            [[ $# -lt 2 ]] && { echo "${_SCRIPT_NAME}: ${1} requires a value" >&2; exit 2; }
            IMAGE_TAG="$2"
            _IMAGE_TAG_GIVEN=1
            shift 2
            ;;
        --image-tag=*)
            IMAGE_TAG="${1#--image-tag=}"
            _IMAGE_TAG_GIVEN=1
            shift
            ;;
        --flavor)
            [[ $# -lt 2 || -z "$2" ]] && { echo "${_SCRIPT_NAME}: --flavor requires a value (e.g. --flavor rocky9)" >&2; exit 2; }
            FLAVOR="$2"
            shift 2
            ;;
        --flavor=*)
            FLAVOR="${1#--flavor=}"
            [[ -z "${FLAVOR}" ]] && { echo "${_SCRIPT_NAME}: --flavor requires a value (e.g. --flavor rocky9)" >&2; exit 2; }
            shift
            ;;
        --build)
            [[ "${BUILD_MODE}" == "rebuild" ]] || BUILD_MODE="build"
            shift
            ;;
        --rebuild)
            BUILD_MODE="rebuild"
            shift
            ;;
        --new)
            NEW=1
            shift
            ;;
        --name)
            [[ $# -lt 2 || -z "$2" ]] && { echo "${_SCRIPT_NAME}: --name requires a value (e.g. --name ${_DEFAULT_NAME})" >&2; exit 2; }
            NAME="$2"
            shift 2
            ;;
        --name=*)
            NAME="${1#--name=}"
            [[ -z "${NAME}" ]] && { echo "${_SCRIPT_NAME}: --name requires a value (e.g. --name ${_DEFAULT_NAME})" >&2; exit 2; }
            shift
            ;;
        --mount)
            [[ $# -lt 2 ]] && { echo "${_SCRIPT_NAME}: --mount requires a value ('<host-path>:<container-path>')" >&2; exit 2; }
            EXTRA_MOUNTS+=("$2")
            shift 2
            ;;
        --mount=*)
            EXTRA_MOUNTS+=("${1#--mount=}")
            shift
            ;;
        --kanban-root)
            [[ $# -lt 2 ]] && { echo "${_SCRIPT_NAME}: --kanban-root requires a value" >&2; exit 2; }
            KANBAN_ROOT_OVERRIDE="$2"
            shift 2
            ;;
        --kanban-root=*)
            KANBAN_ROOT_OVERRIDE="${1#--kanban-root=}"
            shift
            ;;
        -h|--help)
            printf '%s\n' "$_USAGE_TEXT" >&2
            exit 0
            ;;
        *)
            echo "${_SCRIPT_NAME}: unknown argument: $1" >&2
            printf '%s\n' "$_USAGE_TEXT" >&2
            exit 2
            ;;
    esac
done

# --flavor FLAVOR is short for --image-tag pgai-kanban:FLAVOR, as in
# container-up.sh; the two together name the image twice.
if [[ -n "${FLAVOR}" ]]; then
    if [[ "${_IMAGE_TAG_GIVEN}" -eq 1 ]]; then
        _refuse_flavor_usage "--flavor ${FLAVOR} is short for --image-tag pgai-kanban:${FLAVOR}; give one or the other, not both"
    fi
    if [[ ! "${FLAVOR}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]]; then
        _refuse_flavor_usage "--flavor '${FLAVOR}' is not a flavor name (e.g. --flavor rocky9)"
    fi
    IMAGE_TAG="pgai-kanban:${FLAVOR}"
fi

# Apply --kanban-root override when given. env_bootstrap.sh above already
# took the root from this flag (the flag wins over every other source); this
# keeps the parsed value authoritative for the rest of the script.
if [[ -n "${KANBAN_ROOT_OVERRIDE}" ]]; then
    PGAI_AGENT_KANBAN_ROOT_PATH="${KANBAN_ROOT_OVERRIDE}"
    export PGAI_AGENT_KANBAN_ROOT_PATH
fi

# ---------------------------------------------------------------------------
# Assemble the standard mounts and environment (lib/container_mounts.sh):
# the kanban root, $HOME and the temp root (created with mode 700 when
# absent), validated and realpath'd, mounted at matching paths and exported,
# then each --mount value as an extra bind mount. A missing path, or a temp
# root that cannot be created, exits 1; a malformed --mount value exits 2,
# and is checked before the temp root is created. Every check here
# is on arguments and the filesystem, not the environment's tooling, so it
# runs before engine resolution below -- a malformed --mount value is a
# usage error (exit 2) on every host, including a host with no container
# engine on PATH at all, instead of being masked behind an unrelated exit 1.
# ---------------------------------------------------------------------------
container_mounts_assemble "${_SCRIPT_NAME}" \
    "${PGAI_AGENT_KANBAN_ROOT_PATH:-}" "${HOME:-}" "${EXTRA_MOUNTS[@]}" || exit $?
_KANBAN_ROOT="${CONTAINER_MOUNTS_KANBAN_ROOT}"
_HOST_HOME="${CONTAINER_MOUNTS_HOME}"

_CFG="${_KANBAN_ROOT}/kanban.cfg"

# No --image-tag or --flavor: the root's kanban.cfg [docker] image, else the default --
# resolved the way container-up.sh resolves its own.
if [[ -z "${IMAGE_TAG}" ]]; then
    IMAGE_TAG="$(read_ini "${_CFG}" docker image "${_DEFAULT_IMAGE_TAG}" 2>/dev/null || true)"
    IMAGE_TAG="${IMAGE_TAG:-${_DEFAULT_IMAGE_TAG}}"
fi
# No --name: the root's kanban.cfg [docker] container_name, else the default
# -- the name container-up.sh gives the managed container.
if [[ -z "${NAME}" ]]; then
    NAME="$(read_ini "${_CFG}" docker container_name "${_DEFAULT_NAME}" 2>/dev/null || true)"
    NAME="${NAME:-${_DEFAULT_NAME}}"
fi

# ---------------------------------------------------------------------------
# Resolve the container engine (docker by default, podman when configured).
# ---------------------------------------------------------------------------
ENGINE="$(resolve_docker_exe "${_KANBAN_ROOT}")" || exit 1

# ---------------------------------------------------------------------------
# Attach when the managed container runs (unless --new). The state query is
# container_query_state (lib/container_common.sh), shared with
# container-up.sh and container-status.sh; "no such container" reads as
# absent, any other failure is refused through _refuse_engine above.
# ---------------------------------------------------------------------------
_STATE=""
_WORK="$(pgai_mktemp_d container-shell)"
trap 'rm -rf "${_WORK}"' EXIT
if [[ "${NEW}" -eq 0 ]]; then
    container_query_state
fi

if [[ "${_STATE}" == "running" ]]; then
    _NEW_ONLY="$(_new_container_options)"
    [[ -z "${_NEW_ONLY}" ]] || _refuse_new_required "${_NEW_ONLY}"
    # The exec below runs /entrypoint.sh, which only a kanban image has: the
    # container's own inspect output (read by the state query) says whether
    # its image is one, through the check the temporary container's image
    # step shares (lib/container_image_ensure.sh).
    container_image_require_kanban container_shell "${_WORK}/inspect.out" "${_STATE_IMAGE:-unknown}" "${NAME}"
    echo "${_SCRIPT_NAME}: attached to running container '${NAME}' (image ${_STATE_IMAGE:-unknown}): engine=${ENGINE} kanban_root=${_KANBAN_ROOT}" >&2
    # The image's entrypoint (every flavor copies it to /entrypoint.sh)
    # opens the shell, so an attached shell gets the same prompt as the one
    # the container started with; an image older than the prompt gives a
    # plain login bash. -w: a bare exec lands in the image's own working
    # directory, not the kanban root the container mounts. The exec is
    # recorded in the docker-use log (lib/docker_use.sh); this script's exit
    # status is the shell's own.
    pgai_docker "${ENGINE}" exec -it -w "${_KANBAN_ROOT}" "${NAME}" /entrypoint.sh
    exit $?
fi

# The image step shared with container-up.sh (lib/container_image_ensure.sh):
# a present image is used; a missing one is built under --build, else
# refused with this command plus --build as the remedy; --rebuild builds it
# either way. A refusal, a failed build or an image that is not a kanban
# image exits here, before the run.
IMAGE="${IMAGE_TAG}"
container_image_ensure "${BUILD_MODE}" container_shell "${_SCRIPT_PATH}" ${_ORIGINAL_ARGS[@]+"${_ORIGINAL_ARGS[@]}"}

if [[ "${NEW}" -eq 1 ]]; then
    _reason="--new"
else
    _reason="container '${NAME}' is ${_STATE:-absent}"
fi
echo "${_SCRIPT_NAME}: started a temporary container (${_reason}): engine=${ENGINE} image=${IMAGE_TAG} kanban_root=${_KANBAN_ROOT} home=${_HOST_HOME}" >&2

# Through the shared engine helper (lib/docker_use.sh), which records the
# launch and its exit in the docker-use log; this script's exit status is
# the container shell's own. --init gives the container a reaping PID 1
# (see the header).
pgai_docker "${ENGINE}" run --rm -it --init \
    "${CONTAINER_MOUNTS_ARGS[@]}" \
    "${IMAGE_TAG}"
exit $?
