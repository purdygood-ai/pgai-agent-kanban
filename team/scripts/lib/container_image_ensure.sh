#!/usr/bin/env bash
# team/scripts/lib/container_image_ensure.sh
#
# The image a container command is about to start: present, built on demand,
# or refused -- one implementation for every script that starts the kanban
# container (container-up.sh, container-shell.sh) -- and the one check that
# an image, or a running container, is a kanban image at all.
#
# What it decides
# ---------------
#   A kanban image name is pgai-kanban:TAG (a "localhost/" prefix, as podman
#   prints it, is accepted; a name without a tag is :latest). Only such a
#   name is ever built, and only by calling this root's own
#   scripts/container-build.sh, which builds through the checkout's
#   docker/build.sh. Nothing is ever pulled.
#
#   With build mode "none" (no --build or --rebuild) nothing is built: a
#   present image is used; a missing one is refused (exit 1) and the remedy
#   is runnable as printed:
#     - pgai-kanban:latest, or pgai-kanban:FLAVOR for a flavor this root
#       knows (one config/container-images.txt declares, or, from a checkout,
#       a docker/FLAVOR/ folder of it holding a Dockerfile): the caller's own
#       command with --build;
#     - any other pgai-kanban tag (it names no flavor): build the first
#       declared flavor and tag its image with the name asked for,
#       "container-build.sh FIRST && ENGINE tag pgai-kanban:FIRST IMAGE";
#     - an image that is not a kanban image name: "container-build.sh FIRST"
#       (the caller's image option takes a kanban image, never a base image).
#
#   With build mode "build" a present image is used as it is; a missing
#   kanban image is built, then used. With "rebuild" a kanban image is built
#   even when present. Which build runs:
#     - pgai-kanban:FLAVOR: "container-build.sh FLAVOR". A tag this root does
#       not know as a flavor is passed on all the same: container-build.sh
#       checks it against the checkout and refuses a name the checkout has no
#       flavor for, which stops the caller here.
#     - pgai-kanban:latest, missing: the first declared flavor, and the
#       default tag set to it ("container-build.sh FIRST --latest FIRST").
#     - pgai-kanban:latest, present (rebuild): the flavor the default tag
#       names now, read from one "<engine> images" listing by
#       pgai_agent_kanban.container.image_catalog, and the default tag moved
#       to the rebuilt image ("container-build.sh FLAVOR --latest FLAVOR");
#       the first declared flavor when the default tag names none.
#   Asked to build an image that is not a kanban image name -- missing under
#   "build", or under "rebuild" at all -- it builds and pulls nothing and
#   refuses (exit 1). A build that fails stops the caller (exit 1) before
#   anything is started, naming the flavor and container-build.sh's exit; its
#   remedy is the build, with --dev-tree and an example checkout path when
#   no configured checkout holds docker/build.sh.
#   Inside an agent wake a build never runs: the container tier is
#   operator-only, so the caller's whole command prints one SKIPPED line and
#   exits 0 having built and started nothing (lib/container_tier.sh). A
#   build that exits 0 is only "built" when the image is then in the store;
#   otherwise the caller is refused (exit 1) before anything is started.
#
#   Whatever the name, the image that is about to run must be a kanban image:
#   one whose configured entrypoint is ["/entrypoint.sh"], which every
#   docker/<flavor>/Dockerfile sets. A base image (the FROM line a flavor
#   builds on) or any other image is refused (exit 1) before it is run; the
#   remedy builds a flavor and starts it, "container-up.sh --flavor FLAVOR
#   --build" (--rebuild when the image refused is pgai-kanban:FLAVOR itself),
#   FLAVOR being the flavor whose Dockerfile's last FROM line names the
#   image, else the first declared flavor.
#
# Prerequisites (the caller sources them first): lib/error_contract.sh,
# lib/docker_use.sh (pgai_docker), lib/container_tier.sh
# (container_tier_manifest_images, container_tier_require_outside_wake and the
# docker/ directory it finds), lib/dev_tree.sh (script_dir_is_checkout),
# lib/pp_run_ops.sh and lib/container_common.sh (container_first_line,
# container_kv_get).
#
# Public API
# ----------
#   container_image_ensure MODE PREFIX COMMAND...
#       MODE is none, build or rebuild. PREFIX is the caller's error-key
#       prefix (container_up, container_shell): the refusals' keys are
#       PREFIX.image_missing, PREFIX.image_not_buildable and
#       PREFIX.build_failed. COMMAND is the caller's command as typed (its
#       path, then its arguments), from which the "--build" remedy is made.
#       Reads the caller's ENGINE, IMAGE, _WORK, _SCRIPT_NAME, _SCRIPT_DIR
#       and _KANBAN_ROOT. Returns 0 when IMAGE is ready to run (after a
#       build when one ran) and is a kanban image (container_image_require_kanban);
#       every refusal exits 1.
#
#   container_image_require_kanban PREFIX INSPECT_FILE IMAGE [CONTAINER]
#       Returns 0 when the engine's inspect output in INSPECT_FILE -- of
#       IMAGE, or with CONTAINER of that running container, started from
#       IMAGE -- configures the entrypoint ["/entrypoint.sh"]. Otherwise it
#       refuses with PREFIX.not_kanban_image and exits 1; with CONTAINER
#       the remedy stops that container (container-down.sh) first. Output it
#       cannot read is narrated on stderr and let through: the engine, not
#       this check, then has the last word.
#
#   container_image_kanban_tag IMAGE
#       Echoes TAG when IMAGE is a kanban image name; returns 1 otherwise.
#
#   container_image_is_flavor NAME
#       0 when NAME is a flavor this root knows (see above).
#
#   container_image_first_flavor
#       Echoes the first declared flavor (debian when the manifest is
#       missing or empty).

_CONTAINER_IMAGE_REPOSITORY="pgai-kanban"
_CONTAINER_IMAGE_DEFAULT_TAG="latest"
_CONTAINER_IMAGE_FALLBACK_FLAVOR="debian"
_CONTAINER_IMAGE_CATALOG="pgai_agent_kanban.container.image_catalog"
# The example checkout path container-build.sh's no-checkout remedy names.
_CONTAINER_IMAGE_EXAMPLE_DEV_TREE="/srv/develop/pgai-agent-kanban"

container_image_kanban_tag() {
    local image="$1" repo tag
    repo="${image}"
    tag="${_CONTAINER_IMAGE_DEFAULT_TAG}"
    # A ':' after the last '/' separates the tag; one before it is a registry port.
    if [[ "${image##*/}" == *:* ]]; then
        repo="${image%:*}"
        tag="${image##*:}"
    fi
    repo="${repo#localhost/}"
    [[ "${repo}" == "${_CONTAINER_IMAGE_REPOSITORY}" && -n "${tag}" ]] || return 1
    printf '%s\n' "${tag}"
}

container_image_is_flavor() {
    local name="$1" declared
    [[ "${name}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || return 1
    while IFS= read -r declared; do
        [[ "${declared}" == "${name}" ]] && return 0
    done < <(container_tier_manifest_images || true)
    script_dir_is_checkout "${_SCRIPT_DIR}" && [[ -f "${_SCRIPT_DIR%/team/scripts}/docker/${name}/Dockerfile" ]]
}

container_image_first_flavor() {
    local first=""
    first="$(container_tier_manifest_images 2>/dev/null | head -n 1)" || first=""
    printf '%s\n' "${first:-${_CONTAINER_IMAGE_FALLBACK_FLAVOR}}"
}

# _container_image_present: 0 when IMAGE is in the engine's image store (its
# inspect output in ${_WORK}/image.json; the engine's error, when it is not,
# in ${_WORK}/image.err).
_container_image_present() {
    pgai_docker "${ENGINE}" image inspect "${IMAGE}" >"${_WORK}/image.json" 2>"${_WORK}/image.err"
}

# _container_image_quoted ARGS...: ARGS shell-quoted, space-separated.
_container_image_quoted() {
    local text
    text="$(printf '%q ' "$@")"
    printf '%s\n' "${text% }"
}

# _container_image_default_flavor: echoes the flavor pgai-kanban:latest names
# now (empty when none does or the store cannot be read).
_container_image_default_flavor() {
    local answer="" repo_root="${_KANBAN_ROOT}"
    pgai_docker "${ENGINE}" images --no-trunc --format '{{.Repository}}|{{.Tag}}|{{.ID}}|{{.CreatedAt}}' \
        >"${_WORK}/images.out" 2>"${_WORK}/images.err" || return 0
    # From a checkout the flavor order is that checkout's; from an install it
    # is the order the install's config/container-images.txt declares. A tie
    # between tags on one image that names no declared flavor goes by name.
    script_dir_is_checkout "${_SCRIPT_DIR}" && repo_root="${_SCRIPT_DIR%/team/scripts}"
    answer="$(pp_run_ops "${_CONTAINER_IMAGE_CATALOG}" default-tag --repo-root "${repo_root}" \
        --images "${_WORK}/images.out" 2>/dev/null)" || return 0
    case "${answer}" in
        "present -") ;;
        present\ *) printf '%s\n' "${answer#present }" ;;
    esac
}

# _container_image_repo_root: echoes the checkout whose docker/<flavor>/
# Dockerfile files name each flavor's base image (lib/container_tier.sh
# finds its docker/), or nothing when none is known.
_container_image_repo_root() {
    local dir
    dir="$(_container_tier_docker_dir 2>/dev/null)" || return 0
    [[ -n "${dir}" && -d "${dir}" ]] && printf '%s\n' "$(dirname "${dir}")"
    return 0
}

container_image_require_kanban() {
    local prefix="$1" inspect="$2" image="$3" running="${4:-}"
    local answer repo_root verdict entrypoint flavor based="" mode=--build message remedy
    local -a where=()
    repo_root="$(_container_image_repo_root)"
    [[ -n "${repo_root}" ]] && where=(--repo-root "${repo_root}")
    answer="$(pp_run_ops "${_CONTAINER_IMAGE_CATALOG}" entrypoint --inspect "${inspect}" --image "${image}" \
        ${where[@]+"${where[@]}"} 2>"${_WORK}/entrypoint.err")" || answer=""
    verdict="$(container_kv_get kanban "${answer}")"
    case "${verdict}" in
        yes) return 0 ;;
        no) ;;
        *)
            echo "${_SCRIPT_NAME}: note: the configured entrypoint of ${image} could not be read from the engine's inspect output; it is not checked" >&2
            return 0
            ;;
    esac
    entrypoint="$(container_kv_get entrypoint "${answer}")"
    [[ "${entrypoint}" == "null" ]] && entrypoint="none"
    flavor="$(container_kv_get flavor "${answer}")"
    if [[ -n "${flavor}" ]]; then
        based=" (the base image docker/${flavor}/Dockerfile builds on)"
    else
        flavor="$(container_image_first_flavor)"
    fi
    [[ "$(container_image_kanban_tag "${image}" || true)" == "${flavor}" ]] && mode=--rebuild
    local up="${_SCRIPT_DIR}/container-up.sh"
    message="${_SCRIPT_NAME} refused: image '${image}'${based} is not a kanban image: its configured entrypoint is ${entrypoint}, not [\"/entrypoint.sh\"]. A kanban image is built from docker/FLAVOR/Dockerfile (docker/build.sh FLAVOR, or this root's container-build.sh FLAVOR), which adds /entrypoint.sh, the kanban user and the pinned provider tools to the flavor's base image; the image option takes a kanban image, never a base image."
    if [[ -n "${running}" ]]; then
        remedy="$(_container_image_quoted "${_SCRIPT_DIR}/container-down.sh" --name "${running}") && $(_container_image_quoted "${up}" --name "${running}" --flavor "${flavor}" "${mode}")"
        message+=" Container '${running}' runs it, so no shell was opened in it: the remedy stops it, then builds flavor ${flavor} and starts it."
    else
        remedy="$(_container_image_quoted "${up}" --flavor "${flavor}" "${mode}")"
        message+=" The remedy builds flavor ${flavor} and starts it. Nothing was started."
    fi
    # BLOCK-WORTHY: invariant by design -- only a kanban image is run; any other has no entrypoint, user or tools.
    pgai_emit_error_contract "${prefix}.not_kanban_image" "${message}" "${remedy}"
    # CENSUS-ANCHOR: container-image-ensure-not-kanban-01
    exit 1
}

container_image_ensure() {
    local mode="$1" prefix="$2"
    shift 2
    local -a command=("$@")
    local present=0 tag first builder message remedy
    _container_image_present && present=1
    if [[ "${present}" -eq 1 && "${mode}" != "rebuild" ]]; then
        container_image_require_kanban "${prefix}" "${_WORK}/image.json" "${IMAGE}"
        return 0
    fi

    first="$(container_image_first_flavor)"
    builder="${_SCRIPT_DIR}/container-build.sh"
    if ! tag="$(container_image_kanban_tag "${IMAGE}")"; then
        remedy="$(_container_image_quoted "${builder}" "${first}")"
        if [[ "${mode}" == "none" ]]; then
            message="${_SCRIPT_NAME} refused: image '${IMAGE}' is not in the ${ENGINE} image store ($(container_first_line "${_WORK}/image.err")). It is not a kanban image name (pgai-kanban:TAG), and the image option takes a kanban image, never a base image: build one with the remedy, then start it with --flavor ${first}. Nothing was built, pulled or started."
            # BLOCK-WORTHY: there is no image to run, and this command never builds or pulls one unasked.
            pgai_emit_error_contract "${prefix}.image_missing" "${message}" "${remedy}"
            # CENSUS-ANCHOR: container-image-ensure-missing-01
            exit 1
        fi
        message="${_SCRIPT_NAME} refused: --${mode} builds only a kanban image name (pgai-kanban:TAG), and '${IMAGE}' is not one; the image option takes a kanban image, never a base image. Build one with the remedy, then start it with --flavor ${first}. Nothing was built, pulled or started."
        # BLOCK-WORTHY: invariant by design -- only a kanban image is ever built, and nothing is pulled.
        pgai_emit_error_contract "${prefix}.image_not_buildable" "${message}" "${remedy}"
        # CENSUS-ANCHOR: container-image-ensure-not-buildable-01
        exit 1
    fi

    if [[ "${mode}" == "none" ]]; then
        message="${_SCRIPT_NAME} refused: image '${IMAGE}' is not in the ${ENGINE} image store ($(container_first_line "${_WORK}/image.err")). Without --build this command never builds or pulls"
        if [[ "${tag}" == "${_CONTAINER_IMAGE_DEFAULT_TAG}" ]]; then
            remedy="$(_container_image_quoted "${command[@]}" --build)"
            message+="; with --build it builds the first declared flavor, ${first}, through ${builder}, sets ${IMAGE} to it, then starts it. Nothing was started."
        elif container_image_is_flavor "${tag}"; then
            remedy="$(_container_image_quoted "${command[@]}" --build)"
            message+="; with --build it builds flavor ${tag} through ${builder} first, then starts it. Nothing was started."
        else
            remedy="$(_container_image_quoted "${builder}" "${first}") && $(_container_image_quoted "${ENGINE}" tag "${_CONTAINER_IMAGE_REPOSITORY}:${first}" "${IMAGE}")"
            message+=", and tag '${tag}' names no flavor this root knows: the remedy builds the first declared flavor, ${first}, and tags its image '${IMAGE}'. If '${tag}' is a flavor folder of your checkout, build it instead with $(_container_image_quoted "${builder}" "${tag}"). Nothing was started."
        fi
        # BLOCK-WORTHY: there is no image to run, and this command never builds or pulls one unasked.
        pgai_emit_error_contract "${prefix}.image_missing" "${message}" "${remedy}"
        # CENSUS-ANCHOR: container-image-ensure-missing-02
        exit 1
    fi

    local flavor="${tag}" set_default=0 note
    if [[ "${tag}" == "${_CONTAINER_IMAGE_DEFAULT_TAG}" ]]; then
        set_default=1
        flavor=""
        [[ "${present}" -eq 1 ]] && flavor="$(_container_image_default_flavor)"
        if [[ -n "${flavor}" ]]; then
            note="rebuilding ${flavor}, the flavor ${IMAGE} names, and moving ${IMAGE} to the new image"
        else
            flavor="${first}"
            if [[ "${present}" -eq 1 ]]; then
                note="${IMAGE} names no flavor image; building ${flavor}, the first declared flavor, and setting ${IMAGE} to it"
            else
                note="${IMAGE} is not in the image store; building ${flavor}, the first declared flavor, and setting ${IMAGE} to it"
            fi
        fi
    elif [[ "${present}" -eq 1 ]]; then
        note="rebuilding ${IMAGE} (--rebuild)"
    else
        note="${IMAGE} is not in the image store; building it (--build)"
    fi
    local -a build_args=("${flavor}")
    [[ "${set_default}" -eq 1 ]] && build_args+=(--latest "${flavor}")
    # Inside an agent wake container-build.sh builds nothing, so the whole
    # command is skipped here, before any build is announced.
    container_tier_require_outside_wake "${command[@]}"
    echo "${_SCRIPT_NAME}: ${note}: $(_container_image_quoted "${builder}" "${build_args[@]}")"

    local rc=0 checkout
    bash "${builder}" "${build_args[@]}" || rc=$?
    if [[ "${rc}" -ne 0 ]]; then
        message="${_SCRIPT_NAME} refused: building flavor ${flavor} for image '${IMAGE}' failed (container-build.sh exit ${rc}; its output above names the failing step). Nothing was started."
        remedy="$(_container_image_quoted "${builder}" "${build_args[@]}")"
        # With no checkout to build from, container-build.sh refused before any
        # build; the remedy names one with --dev-tree, as its own remedy does.
        checkout="$(resolve_global_dev_tree "${_KANBAN_ROOT}/kanban.cfg" 2>/dev/null)"
        if [[ -z "${checkout}" || ! -f "${checkout%/}/docker/build.sh" ]]; then
            remedy+=" $(_container_image_quoted --dev-tree "${_CONTAINER_IMAGE_EXAMPLE_DEV_TREE}")"
        fi
        # BLOCK-WORTHY: an unusable build -- the image asked for could not be built, so nothing starts.
        pgai_emit_error_contract "${prefix}.build_failed" "${message}" "${remedy}"
        # CENSUS-ANCHOR: container-image-ensure-build-failed-01
        exit 1
    fi
    if ! _container_image_present; then
        message="${_SCRIPT_NAME} refused: container-build.sh exited 0 for flavor ${flavor}, but image '${IMAGE}' is still not in the ${ENGINE} image store ($(container_first_line "${_WORK}/image.err")), so nothing was built for it (container-build.sh builds nothing when it prints SKIPPED). Nothing was started."
        remedy="$(_container_image_quoted "${builder}" "${build_args[@]}")"
        # BLOCK-WORTHY: there is no image to run, and a build that produced none is never reported as built.
        pgai_emit_error_contract "${prefix}.image_missing" "${message}" "${remedy}"
        # CENSUS-ANCHOR: container-image-ensure-missing-03
        exit 1
    fi
    container_image_require_kanban "${prefix}" "${_WORK}/image.json" "${IMAGE}"
    echo "${_SCRIPT_NAME}: built ${flavor}; starting ${IMAGE}"
    return 0
}
