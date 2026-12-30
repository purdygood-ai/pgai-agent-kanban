#!/usr/bin/env bash
# team/scripts/container-build.sh
# Build the kanban's container images from the installed root: one flavor,
# several, or every declared one, through the checkout's docker/build.sh.
#
# A thin front for docker/build.sh, which lives only in the source checkout
# and builds one flavor per call:
#
#   1. Finds the checkout as upgrade.sh does: --dev-tree DIR, else
#      PGAI_DEV_TREE_PATH, else kanban.cfg [paths] dev_tree_path
#      (resolve_global_dev_tree, lib/dev_tree.sh). It must hold
#      docker/build.sh.
#   2. Builds each named flavor in the order given -- or with --all every
#      flavor the checkout's team/config/container-images.txt declares, in
#      its order -- by running the checkout's
#      "docker/build.sh FLAVOR --tag FLAVOR", so a build tags only
#      pgai-kanban:FLAVOR and never moves the default tag
#      pgai-kanban:latest. --no-cache, --engine, --uid, --gid and --dry-run
#      reach every docker/build.sh call. A flavor folder the manifest does
#      not declare is built only when named.
#   3. Before the first build (--dry-run included; --list excepted) it prints
#      the checkout and its VERSION beside the installed root's VERSION, and
#      one WARNING line when the two differ or either is missing. They are
#      compared as text, never as versions, and a difference never stops the
#      builds. A flavor that fails to build does not stop the rest; the
#      closing lines name each flavor as built or FAILED.
#   4. The default tag: --latest FLAVOR tags pgai-kanban:FLAVOR as
#      pgai-kanban:latest after the builds ("<engine> tag"; nothing is
#      rebuilt). Without --latest the default tag is left on the image it
#      names; when no image holds it, it is set to the first flavor built and
#      the output says so.
#
# --list builds nothing: it prints one line per flavor with whether it is
# declared, whether pgai-kanban:FLAVOR is in the engine's image store,
# whether the default tag names it and when the image was created, then the
# flavor pgai-kanban:latest names. The facts come from one read-only
# "<engine> images" listing, read by pgai_agent_kanban.container.image_catalog
# (through pp_run_ops), which also selects the flavors a run builds.
#
# Every engine call goes through pgai_docker (lib/docker_use.sh) inside one
# docker-use session, docker/build.sh's own included. Building is
# container-tier work and operator-only (lib/container_tier.sh): typing the
# command is the authorization, and inside an agent wake it prints one
# SKIPPED line and exits 0 having touched nothing. --help and --dry-run run
# before that check and start no engine command. PGAI_CONTAINER_TIER=1 and
# --operator-approved are accepted and change nothing.
#
# Usage:
#   container-build.sh FLAVOR [FLAVOR ...] [--latest FLAVOR] [OPTIONS]
#   container-build.sh --all [FLAVOR ...] [--latest FLAVOR] [OPTIONS]
#   container-build.sh --latest FLAVOR [OPTIONS]
#   container-build.sh --list [--dev-tree DIR] [--engine docker|podman]
#   container-build.sh --help
#
# Exit codes:
#   0  every requested flavor was built (and the default tag set when asked);
#      --list, --dry-run or --help printed; or the run was SKIPPED (inside an
#      agent wake)
#   1  a flavor failed to build or the default tag could not be set; no
#      checkout resolved; the engine is not on PATH; or the image listing
#      --list reads failed
#   2  usage error, or a flavor the checkout does not have

set -euo pipefail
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
# shellcheck source=lib/container_tier.sh
source "${_SCRIPT_DIR}/lib/container_tier.sh"
# shellcheck source=lib/pp_run_ops.sh
source "${_SCRIPT_DIR}/lib/pp_run_ops.sh"
# shellcheck source=lib/ini_parser.sh
source "${_SCRIPT_DIR}/lib/ini_parser.sh"
# shellcheck source=lib/temp.sh
source "${_SCRIPT_DIR}/lib/temp.sh"
# shellcheck source=lib/container_common.sh
source "${_SCRIPT_DIR}/lib/container_common.sh"
# shellcheck source=lib/dev_tree.sh
source "${_SCRIPT_DIR}/lib/dev_tree.sh"

_MODULE="pgai_agent_kanban.container.image_catalog"
_REPOSITORY="pgai-kanban"
_DEFAULT_REF="${_REPOSITORY}:latest"
# A concrete checkout path for remedies that need one (no placeholder).
_EXAMPLE_DEV_TREE="/srv/develop/pgai-agent-kanban"
# The listing --list and the default-tag check read: one line per image.
_LISTING_FORMAT='{{.Repository}}|{{.Tag}}|{{.ID}}|{{.CreatedAt}}'

_USAGE_TEXT="$(cat <<EOF
Usage: ${_SCRIPT_NAME} FLAVOR [FLAVOR ...] [OPTIONS]
       ${_SCRIPT_NAME} --all [OPTIONS]
       ${_SCRIPT_NAME} --list [--dev-tree DIR] [--engine docker|podman]

Build kanban container images with the checkout's docker/build.sh, one
call per flavor: docker/build.sh FLAVOR --tag FLAVOR, which tags the image
${_REPOSITORY}:FLAVOR and leaves ${_DEFAULT_REF} where it is. A flavor that
fails does not stop the rest; the closing lines name each flavor as built
or FAILED, and the exit code is 0 only when every flavor was built.

Before the first build it prints the checkout and its VERSION beside the
installed root's VERSION, and one WARNING line when they differ; the
builds still run. --list prints no such header.

Arguments:
  FLAVOR                  A docker/FLAVOR/ folder of the checkout holding a
                          Dockerfile (debian, rocky9, claude-abliterated).
                          Built in the order given.

Options:
  --all                   Build every flavor the checkout's
                          team/config/container-images.txt declares, in its
                          order. A flavor it does not declare is built only
                          when named.
  --latest FLAVOR         After the builds, point ${_DEFAULT_REF} at
                          ${_REPOSITORY}:FLAVOR by tagging that image
                          ("<engine> tag ${_REPOSITORY}:FLAVOR ${_DEFAULT_REF}";
                          nothing is rebuilt). Without it the default tag
                          stays on the image it names; when no image holds
                          it, it is set to the first flavor built.
  --list                  Build nothing: print each flavor, whether it is
                          declared, whether ${_REPOSITORY}:FLAVOR is in the
                          engine's image store, whether ${_DEFAULT_REF}
                          names it and when the image was created, then the
                          flavor ${_DEFAULT_REF} names.
  --dev-tree DIR          The checkout to build from. Default:
                          PGAI_DEV_TREE_PATH, else kanban.cfg [paths]
                          dev_tree_path (as upgrade.sh resolves it).
  --no-cache              Passed to docker/build.sh: build without the
                          engine's layer cache.
  --engine docker|podman  Passed to docker/build.sh: the engine to build
                          with. Default: kanban.cfg [docker] docker_exe,
                          else docker.
  --uid N                 Passed to docker/build.sh: build the image's user
                          with id N. Without it a docker build uses your
                          host id (id -u); give --uid to build for another
                          user.
  --gid N                 Passed to docker/build.sh: build the image's
                          group with id N.
  --dry-run               Print each docker/build.sh build command (and the
                          tag command --latest would run) and run nothing.
  --operator-approved     Accepted and ignored: running the command from
                          your own shell is the authorization.
  -h, --help              Print this usage and exit 0.

Operator-only: run it from your own shell; inside an agent wake it prints
one SKIPPED line and exits 0. --help and --dry-run start no engine command.

Exit codes: 0 all built, listed, printed or skipped; 1 a flavor failed or
the default tag could not be set, no checkout, engine not on PATH, or the
image listing failed; 2 usage error or unknown flavor.
EOF
)"

# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

# _refuse_usage MESSAGE
# A command line this script cannot read is refused before anything runs.
_refuse_usage() {
    local message="${_SCRIPT_NAME} refused: $1. Nothing was built."
    local remedy
    remedy="$(printf '%q --help' "${_SCRIPT_PATH}")"
    # BLOCK-WORTHY: invariant by design -- an unreadable command line is refused.
    pgai_emit_error_contract "container_build.usage" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-build-usage-01
    exit 2
}

# _quoted_command ARGS...: this script's path and ARGS, shell-quoted.
_quoted_command() {
    local cmd
    cmd="$(printf '%q ' "${_SCRIPT_PATH}" "$@")"
    printf '%s\n' "${cmd% }"
}

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------
_ORIGINAL_ARGS=("$@")
container_tier_take_args "$@"
set -- ${CONTAINER_TIER_REST_ARGS[@]+"${CONTAINER_TIER_REST_ARGS[@]}"}

FLAVORS=()
BUILD_ALL=0
LATEST=""
LIST=0
DEV_TREE=""
ENGINE_OPT=""
USER_ID=""
GROUP_ID=""
NO_CACHE=0
DRY_RUN=0
# The arguments the operator typed, minus --dev-tree: the no-checkout
# remedy re-runs them with a --dev-tree of its own.
_ARGS_WITHOUT_DEV_TREE=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            printf '%s\n' "${_USAGE_TEXT}"
            exit 0
            ;;
        --all)
            BUILD_ALL=1; _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --list)
            LIST=1; _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --latest)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--latest requires a flavor (e.g. --latest debian)"
            LATEST="$2"; _ARGS_WITHOUT_DEV_TREE+=("$1" "$2"); shift 2
            ;;
        --latest=*)
            LATEST="${1#--latest=}"
            [[ -n "${LATEST}" ]] || _refuse_usage "--latest requires a flavor (e.g. --latest debian)"
            _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --dev-tree)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--dev-tree requires a directory (e.g. --dev-tree ${_EXAMPLE_DEV_TREE})"
            DEV_TREE="$2"; shift 2
            ;;
        --dev-tree=*)
            DEV_TREE="${1#--dev-tree=}"
            [[ -n "${DEV_TREE}" ]] || _refuse_usage "--dev-tree requires a directory (e.g. --dev-tree ${_EXAMPLE_DEV_TREE})"
            shift
            ;;
        --engine)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--engine requires a value: docker or podman"
            ENGINE_OPT="$2"; _ARGS_WITHOUT_DEV_TREE+=("$1" "$2"); shift 2
            ;;
        --engine=*)
            ENGINE_OPT="${1#--engine=}"
            [[ -n "${ENGINE_OPT}" ]] || _refuse_usage "--engine requires a value: docker or podman"
            _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --uid)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--uid requires a value (e.g. --uid 1001)"
            USER_ID="$2"; _ARGS_WITHOUT_DEV_TREE+=("$1" "$2"); shift 2
            ;;
        --uid=*)
            USER_ID="${1#--uid=}"
            [[ -n "${USER_ID}" ]] || _refuse_usage "--uid requires a value (e.g. --uid 1001)"
            _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --gid)
            [[ $# -ge 2 && -n "$2" ]] || _refuse_usage "--gid requires a value (e.g. --gid 1001)"
            GROUP_ID="$2"; _ARGS_WITHOUT_DEV_TREE+=("$1" "$2"); shift 2
            ;;
        --gid=*)
            GROUP_ID="${1#--gid=}"
            [[ -n "${GROUP_ID}" ]] || _refuse_usage "--gid requires a value (e.g. --gid 1001)"
            _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --no-cache)
            NO_CACHE=1; _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        --dry-run)
            DRY_RUN=1; _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
        -*)
            _refuse_usage "unknown option '$1'"
            ;;
        *)
            FLAVORS+=("$1"); _ARGS_WITHOUT_DEV_TREE+=("$1"); shift
            ;;
    esac
done

if [[ ${#CONTAINER_TIER_IMAGE_REQUEST[@]} -gt 0 ]]; then
    _refuse_usage "--image selects images for the container tier's harnesses; name the flavors to build as arguments (e.g. ${_SCRIPT_NAME} debian rocky9)"
fi
if [[ "${LIST}" -eq 1 ]]; then
    if [[ ${#FLAVORS[@]} -gt 0 || "${BUILD_ALL}" -eq 1 || -n "${LATEST}" || "${DRY_RUN}" -eq 1 ]]; then
        _refuse_usage "--list builds nothing, so it takes no FLAVOR, --all, --latest or --dry-run"
    fi
elif [[ ${#FLAVORS[@]} -eq 0 && "${BUILD_ALL}" -eq 0 && -z "${LATEST}" ]]; then
    _refuse_usage "nothing to build: name a FLAVOR, pass --all, or --list to see the flavors"
fi
if [[ -n "${ENGINE_OPT}" && "${ENGINE_OPT}" != "docker" && "${ENGINE_OPT}" != "podman" ]]; then
    _refuse_usage "--engine '${ENGINE_OPT}' is not docker or podman"
fi
if [[ -n "${USER_ID}" && ! "${USER_ID}" =~ ^[1-9][0-9]*$ ]]; then
    _refuse_usage "--uid '${USER_ID}' is not a whole number above 0 (e.g. --uid 1001)"
fi
if [[ -n "${GROUP_ID}" && ! "${GROUP_ID}" =~ ^[1-9][0-9]*$ ]]; then
    _refuse_usage "--gid '${GROUP_ID}' is not a whole number above 0 (e.g. --gid 1001)"
fi

# ---------------------------------------------------------------------------
# Operator-only: prints SKIPPED and exits 0 inside an agent wake. A dry run
# starts no engine command, so it runs anywhere, as docker/build.sh's does.
# ---------------------------------------------------------------------------
if [[ "${DRY_RUN}" -ne 1 ]]; then
    container_tier_require_outside_wake "${_SCRIPT_PATH}" ${_ORIGINAL_ARGS[@]+"${_ORIGINAL_ARGS[@]}"}
fi

_KANBAN_ROOT="${PGAI_AGENT_KANBAN_ROOT_PATH:-}"
_CFG="${_KANBAN_ROOT}/kanban.cfg"

# ---------------------------------------------------------------------------
# The checkout: --dev-tree, else PGAI_DEV_TREE_PATH, else kanban.cfg [paths]
# dev_tree_path. It must hold docker/build.sh.
# ---------------------------------------------------------------------------
if [[ -n "${DEV_TREE}" ]]; then
    _dev_tree_source="--dev-tree"
    CHECKOUT="${DEV_TREE}"
else
    if [[ -n "${PGAI_DEV_TREE_PATH:-}" ]]; then
        _dev_tree_source="PGAI_DEV_TREE_PATH"
    else
        _dev_tree_source="kanban.cfg [paths] dev_tree_path in ${_CFG}"
    fi
    CHECKOUT="$(resolve_global_dev_tree "${_CFG}" 2>/dev/null)"
fi
CHECKOUT="${CHECKOUT%/}"
if [[ -z "${CHECKOUT}" || ! -f "${CHECKOUT}/docker/build.sh" ]]; then
    if [[ -z "${CHECKOUT}" ]]; then
        _why="no checkout is configured: --dev-tree was not given, PGAI_DEV_TREE_PATH is unset and ${_CFG} has no [paths] dev_tree_path"
    elif [[ ! -d "${CHECKOUT}" ]]; then
        _why="the checkout '${CHECKOUT}' (from ${_dev_tree_source}) is not a directory"
    else
        _why="'${CHECKOUT}' (from ${_dev_tree_source}) holds no docker/build.sh, so it is not a pgai-agent-kanban checkout"
    fi
    _message="${_SCRIPT_NAME} refused: ${_why}. The images are built by the checkout's docker/build.sh, so a checkout is required; name yours with --dev-tree (${_EXAMPLE_DEV_TREE} is an example path). Nothing was built."
    _remedy="$(_quoted_command ${_ARGS_WITHOUT_DEV_TREE[@]+"${_ARGS_WITHOUT_DEV_TREE[@]}"} --dev-tree "${_EXAMPLE_DEV_TREE}")"
    # BLOCK-WORTHY: there is no docker/build.sh to run, so nothing can be built.
    pgai_emit_error_contract "container_build.no_checkout" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: container-build-no-checkout-01
    exit 1
fi
CHECKOUT="$(cd "${CHECKOUT}" && pwd)"
_BUILD_SH="${CHECKOUT}/docker/build.sh"

# _version_of DIR: the first non-blank line of DIR/VERSION with surrounding
# whitespace trimmed; empty when the file is missing or blank.
_version_of() {
    local value
    value="$(container_first_line "$1/VERSION")"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf '%s' "${value}"
}

# _print_version_header: the checkout this run builds from and its VERSION
# beside the installed root's VERSION, then one WARNING line when the two
# differ or either cannot be read. The values are compared as text (equal or
# different), never as versions, and a difference never stops the builds.
_print_version_header() {
    local checkout_version installed_version missing=()
    checkout_version="$(_version_of "${CHECKOUT}")"
    installed_version="$(_version_of "${_KANBAN_ROOT}")"
    echo "${_SCRIPT_NAME}: checkout ${CHECKOUT} VERSION ${checkout_version:-unknown}; installed root ${_KANBAN_ROOT} VERSION ${installed_version:-unknown}"
    [[ -n "${checkout_version}" ]] || missing+=("${CHECKOUT}/VERSION")
    [[ -n "${installed_version}" ]] || missing+=("${_KANBAN_ROOT}/VERSION")
    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "WARNING: the VERSIONs cannot be compared (missing or empty: ${missing[*]}); the images are built from the checkout, whatever the installed root runs. Building anyway."
    elif [[ "${checkout_version}" != "${installed_version}" ]]; then
        echo "WARNING: the checkout is at VERSION ${checkout_version} but the installed root is at VERSION ${installed_version}; the images are built from the checkout, not from what is installed. Building anyway."
    fi
}

# _list_remedy: the --list command for this checkout and engine.
_list_remedy() {
    local -a args=(--list)
    [[ -n "${DEV_TREE}" ]] && args+=(--dev-tree "${CHECKOUT}")
    [[ -n "${ENGINE_OPT}" ]] && args+=(--engine "${ENGINE_OPT}")
    _quoted_command "${args[@]}"
}

# _refuse_unknown_flavor DETAIL: a name the checkout has no flavor for.
_refuse_unknown_flavor() {
    local message="${_SCRIPT_NAME} refused: ${1#image_catalog: } (checkout ${CHECKOUT}). Nothing was built."
    # BLOCK-WORTHY: invariant by design -- only a docker/FLAVOR/ folder holding a Dockerfile is buildable.
    pgai_emit_error_contract "container_build.unknown_flavor" "${message}" "$(_list_remedy)"
    # CENSUS-ANCHOR: container-build-unknown-flavor-01
    exit 2
}

# ---------------------------------------------------------------------------
# The flavors this run builds (named order, or --all's manifest order), and
# the --latest flavor, checked against the checkout's flavors.
# ---------------------------------------------------------------------------
SELECTED=()
if [[ "${LIST}" -eq 0 ]]; then
    # On success the module prints the flavors and nothing else; on failure
    # it prints nothing but its one-line reason, so both streams are read.
    if [[ ${#FLAVORS[@]} -gt 0 || "${BUILD_ALL}" -eq 1 ]]; then
        _select_cmd=("${_MODULE}" select --repo-root "${CHECKOUT}")
        [[ "${BUILD_ALL}" -eq 1 ]] && _select_cmd+=(--all)
        _select_rc=0
        _selected="$(pp_run_ops "${_select_cmd[@]}" -- ${FLAVORS[@]+"${FLAVORS[@]}"} 2>&1)" || _select_rc=$?
        if [[ "${_select_rc}" -ne 0 ]]; then
            _detail="${_selected%%$'\n'*}"
            _refuse_unknown_flavor "${_detail:-the flavor selection failed (exit ${_select_rc})}"
        fi
        mapfile -t SELECTED <<< "${_selected}"
    fi
    if [[ -n "${LATEST}" ]]; then
        _latest_rc=0
        _latest_out="$(pp_run_ops "${_MODULE}" select --repo-root "${CHECKOUT}" -- "${LATEST}" 2>&1)" || _latest_rc=$?
        if [[ "${_latest_rc}" -ne 0 ]]; then
            _detail="${_latest_out%%$'\n'*}"
            _refuse_unknown_flavor "--latest: ${_detail#image_catalog: }"
        fi
    fi
fi

# The docker/build.sh options every build shares.
_PASS_ARGS=()
[[ "${NO_CACHE}" -eq 1 ]] && _PASS_ARGS+=(--no-cache)
[[ -n "${ENGINE_OPT}" ]] && _PASS_ARGS+=(--engine "${ENGINE_OPT}")
[[ -n "${USER_ID}" ]] && _PASS_ARGS+=(--uid "${USER_ID}")
[[ -n "${GROUP_ID}" ]] && _PASS_ARGS+=(--gid "${GROUP_ID}")

# ---------------------------------------------------------------------------
# --dry-run: print each build command (docker/build.sh's own --dry-run) and
# the --latest tag command; no engine command runs.
# ---------------------------------------------------------------------------
if [[ "${DRY_RUN}" -eq 1 ]]; then
    _engine_name="${ENGINE_OPT}"
    if [[ -z "${_engine_name}" ]]; then
        _engine_name="$(read_ini "${_CFG}" docker docker_exe "docker" 2>/dev/null || true)"
        _engine_name="${_engine_name:-docker}"
    fi
    _print_version_header >&2
    echo "${_SCRIPT_NAME}: dry run: nothing is built" >&2
    _dry_rc=0
    for _flavor in ${SELECTED[@]+"${SELECTED[@]}"}; do
        bash "${_BUILD_SH}" "${_flavor}" --tag "${_flavor}" ${_PASS_ARGS[@]+"${_PASS_ARGS[@]}"} --dry-run || _dry_rc=1
    done
    if [[ -n "${LATEST}" ]]; then
        printf '%q %s %q %q\n' "${_engine_name}" tag "${_REPOSITORY}:${LATEST}" "${_DEFAULT_REF}"
    fi
    exit "${_dry_rc}"
fi

# ---------------------------------------------------------------------------
# Resolve the engine: --engine, else kanban.cfg [docker] docker_exe, else
# docker. docker/build.sh resolves the same value from the same kanban.cfg.
# ---------------------------------------------------------------------------
_engine_rc=0
if [[ -n "${ENGINE_OPT}" ]]; then
    ENGINE="${ENGINE_OPT}"
    command -v "${ENGINE}" >/dev/null 2>&1 || _engine_rc=1
else
    ENGINE="$(resolve_docker_exe "${_KANBAN_ROOT}" 2>/dev/null)" || _engine_rc=$?
fi
if [[ "${_engine_rc}" -ne 0 ]]; then
    if [[ -n "${ENGINE_OPT}" ]]; then
        _wanted="${ENGINE_OPT}"
        _from="from --engine"
    else
        _wanted="$(read_ini "${_CFG}" docker docker_exe "docker" 2>/dev/null || true)"
        _wanted="${_wanted:-docker}"
        _from="kanban.cfg [docker] docker_exe in ${_CFG}, default docker"
    fi
    _message="${_SCRIPT_NAME} refused: container engine '${_wanted}' (${_from}) is not on PATH. Install it, or name an engine that is. Nothing was built."
    _remedy="command -v docker podman"
    # BLOCK-WORTHY: no engine, so nothing can be built or listed.
    pgai_emit_error_contract "container_build.engine_not_found" "${_message}" "${_remedy}"
    # CENSUS-ANCHOR: container-build-engine-not-found-01
    exit 1
fi

_WORK="$(pgai_mktemp_d container-build)"
trap 'rm -rf "${_WORK}"' EXIT
# One docker-use session covers every engine call below, docker/build.sh's
# included (START now, FINISH with this script's exit code).
if [[ "${LIST}" -eq 1 ]]; then
    docker_use_session_begin "${_SCRIPT_NAME}" "-"
else
    _session_images="$(IFS=,; printf '%s' "${SELECTED[*]:-${LATEST}}")"
    docker_use_session_begin "${_SCRIPT_NAME}" "${_session_images}"
fi

# _read_images: lists the engine's images into ${_WORK}/images.out; returns
# the engine's exit status (its error in ${_WORK}/images.err).
_read_images() {
    local rc=0
    pgai_docker "${ENGINE}" images --no-trunc --format "${_LISTING_FORMAT}" \
        >"${_WORK}/images.out" 2>"${_WORK}/images.err" || rc=$?
    return "${rc}"
}

# ---------------------------------------------------------------------------
# --list: one read-only listing, reported per flavor.
# ---------------------------------------------------------------------------
if [[ "${LIST}" -eq 1 ]]; then
    _images_rc=0
    _read_images || _images_rc=$?
    if [[ "${_images_rc}" -ne 0 ]]; then
        _message="${_SCRIPT_NAME} refused: listing the ${ENGINE} image store failed (exit ${_images_rc}): $(container_first_line "${_WORK}/images.err"). Nothing was listed."
        _remedy="$(printf '%q images' "${ENGINE}")"
        # BLOCK-WORTHY: verification unable to run -- the image store cannot be read.
        pgai_emit_error_contract "container_build.engine_failed" "${_message}" "${_remedy}"
        # CENSUS-ANCHOR: container-build-engine-failed-01
        exit 1
    fi
    echo "${_SCRIPT_NAME}: checkout ${CHECKOUT}, engine ${ENGINE}"
    pp_run_ops "${_MODULE}" list --repo-root "${CHECKOUT}" --images "${_WORK}/images.out"
    exit 0
fi

# ---------------------------------------------------------------------------
# Build each selected flavor; a failure does not stop the rest.
# ---------------------------------------------------------------------------
_print_version_header
echo "${_SCRIPT_NAME}: engine ${ENGINE}, flavors: ${SELECTED[*]:-(none; default tag only)}"
BUILT=()
FAILED=()
declare -A _BUILD_EXIT=()
for _flavor in ${SELECTED[@]+"${SELECTED[@]}"}; do
    echo "${_SCRIPT_NAME}: building ${_flavor} (${_BUILD_SH} ${_flavor} --tag ${_flavor})"
    _rc=0
    bash "${_BUILD_SH}" "${_flavor}" --tag "${_flavor}" ${_PASS_ARGS[@]+"${_PASS_ARGS[@]}"} || _rc=$?
    if [[ "${_rc}" -eq 0 ]]; then
        BUILT+=("${_flavor}")
    else
        FAILED+=("${_flavor}")
        _BUILD_EXIT["${_flavor}"]="${_rc}"
    fi
done

# _in_list NAME ITEMS...: 0 when NAME is one of ITEMS.
_in_list() {
    local name="$1" item
    shift
    for item in "$@"; do
        [[ "${item}" == "${name}" ]] && return 0
    done
    return 1
}

# _set_default_tag FLAVOR: tags pgai-kanban:FLAVOR as the default tag;
# returns the engine's exit status (its error in ${_WORK}/tag.err).
_set_default_tag() {
    local rc=0
    pgai_docker "${ENGINE}" tag "${_REPOSITORY}:$1" "${_DEFAULT_REF}" 2>"${_WORK}/tag.err" || rc=$?
    return "${rc}"
}

# ---------------------------------------------------------------------------
# The default tag: --latest moves it; otherwise it is only set when no image
# holds it. The presence check reads the whole listing, so no engine command
# names the default tag unless it is about to be set.
# ---------------------------------------------------------------------------
_DEFAULT_NOTE=""
_DEFAULT_FAILED=""
_DEFAULT_REMEDY=""
if [[ -n "${LATEST}" ]]; then
    if _in_list "${LATEST}" ${FAILED[@]+"${FAILED[@]}"}; then
        _DEFAULT_FAILED="${_DEFAULT_REF} was not moved: ${LATEST} failed to build"
    elif _set_default_tag "${LATEST}"; then
        _DEFAULT_NOTE="${_DEFAULT_REF} set to ${LATEST} (--latest)"
    else
        _DEFAULT_FAILED="${_DEFAULT_REF} could not be set to ${LATEST}: $(container_first_line "${_WORK}/tag.err")"
        _DEFAULT_REMEDY="$(_quoted_command "${LATEST}" --latest "${LATEST}" ${_PASS_ARGS[@]+"${_PASS_ARGS[@]}"} ${DEV_TREE:+--dev-tree "${CHECKOUT}"})"
    fi
elif [[ ${#BUILT[@]} -gt 0 ]]; then
    _images_rc=0
    _read_images || _images_rc=$?
    _default_state=""
    if [[ "${_images_rc}" -eq 0 ]]; then
        _default_state="$(pp_run_ops "${_MODULE}" default-tag --repo-root "${CHECKOUT}" --images "${_WORK}/images.out" 2>/dev/null || true)"
    fi
    case "${_default_state}" in
        absent)
            if _set_default_tag "${BUILT[0]}"; then
                _DEFAULT_NOTE="${_DEFAULT_REF} was not in the image store; set it to ${BUILT[0]}, the first flavor built"
            else
                _DEFAULT_FAILED="${_DEFAULT_REF} was not in the image store and could not be set to ${BUILT[0]}: $(container_first_line "${_WORK}/tag.err")"
                _DEFAULT_REMEDY="$(printf '%q tag %q %q' "${ENGINE}" "${_REPOSITORY}:${BUILT[0]}" "${_DEFAULT_REF}")"
            fi
            ;;
        "present -")
            _DEFAULT_NOTE="${_DEFAULT_REF} left as it was (on an image no flavor tag names)"
            ;;
        present\ *)
            _DEFAULT_NOTE="${_DEFAULT_REF} left on ${_default_state#present }"
            ;;
        *)
            _DEFAULT_NOTE="WARNING: the ${ENGINE} image store could not be read ($(container_first_line "${_WORK}/images.err")); ${_DEFAULT_REF} was not checked or changed"
            ;;
    esac
fi

# ---------------------------------------------------------------------------
# Closing lines: each flavor built or FAILED, then the default tag.
# ---------------------------------------------------------------------------
for _flavor in ${SELECTED[@]+"${SELECTED[@]}"}; do
    if _in_list "${_flavor}" ${BUILT[@]+"${BUILT[@]}"}; then
        echo "${_SCRIPT_NAME}: ${_flavor}: built (${_REPOSITORY}:${_flavor})"
    else
        echo "${_SCRIPT_NAME}: ${_flavor}: FAILED (docker/build.sh exit ${_BUILD_EXIT[${_flavor}]})"
    fi
done
[[ -n "${_DEFAULT_NOTE}" ]] && echo "${_SCRIPT_NAME}: ${_DEFAULT_NOTE}"
[[ -n "${_DEFAULT_FAILED}" ]] && echo "${_SCRIPT_NAME}: ${_DEFAULT_FAILED}"

if [[ ${#FAILED[@]} -eq 0 && -z "${_DEFAULT_FAILED}" ]]; then
    echo "${_SCRIPT_NAME}: done: ${#BUILT[@]} built, 0 failed"
    exit 0
fi

# Some of the run failed: say which, and how to retry just that part.
_problems=()
[[ ${#FAILED[@]} -gt 0 ]] && _problems+=("${#FAILED[@]} of ${#SELECTED[@]} flavor(s) failed to build: ${FAILED[*]} (the docker/build.sh output above names the failing step)")
[[ -n "${_DEFAULT_FAILED}" ]] && _problems+=("${_DEFAULT_FAILED}")
_message="${_SCRIPT_NAME}: $(IFS=';'; printf '%s' "${_problems[*]}"). Built: ${BUILT[*]:-none}."
if [[ ${#FAILED[@]} -gt 0 ]]; then
    _retry=("${FAILED[@]}")
    [[ -n "${LATEST}" ]] && _retry+=(--latest "${LATEST}")
    _remedy="$(_quoted_command "${_retry[@]}" ${_PASS_ARGS[@]+"${_PASS_ARGS[@]}"} ${DEV_TREE:+--dev-tree "${CHECKOUT}"})"
else
    _remedy="${_DEFAULT_REMEDY}"
fi
# BLOCK-WORTHY: a requested image did not build (an unusable build), or the default tag was not set as asked.
pgai_emit_error_contract "container_build.build_failed" "${_message}" "${_remedy}"
# CENSUS-ANCHOR: container-build-build-failed-01
exit 1
