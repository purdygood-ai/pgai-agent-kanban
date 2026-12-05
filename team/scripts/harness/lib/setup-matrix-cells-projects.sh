#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-projects.sh
#
# The project cells of harness/setup-matrix-check.sh: how a project talks to
# its git remote, and how the kanban runs in a container.
#
#   project-variants    After install.sh and the probe list, three more
#                       projects, each on a scratch repository with a scratch
#                       bare remote: one with push_to_remote = false, one
#                       with an empty branch_prefix, and one whose only remote
#                       is named upstream (create-project.sh --git-remote
#                       upstream). For each: create-project.sh, the setting
#                       written into its project.cfg, init-project-git-repo.sh,
#                       cm/open-rc.sh <version>, then cm/cancel-rc.sh --yes.
#                       After the open its RC branch exists in the dev tree,
#                       and on the remote exactly when the project pushes;
#                       after the cancel neither, and release-state.md reads
#                       Active RC none. No output of the upstream project's
#                       commands may name origin. Every probe and assertion
#                       is named <step>:<project>, so a FAIL line names the
#                       project.
#   container-commands  Inside an agent wake (PGAI_AGENT_WAKE_ACTIVE=1) the
#                       container commands skip by design, so the cell is
#                       SKIPPED before anything is built. Otherwise, after
#                       install.sh and the probe list, the cell's docker stub
#                       becomes a stub engine (setup_matrix_write_stub_engine)
#                       with an empty image store, and the checkout under test
#                       is the dev tree container-build.sh builds from
#                       (PGAI_DEV_TREE_PATH). The cell's crontab loses its
#                       kanban wake lines, as container-up.sh's own remedy
#                       removes them (cron and the container's scheduler never
#                       drive one board together). Then:
#                         container-up.sh --flavor <first declared flavor> --build
#                             exactly one build and one run call reach the
#                             engine, the run mounting the cell's home, kanban
#                             root and temp root (-v P:P for each); any other
#                             count fails as engine-calls:container-up.sh
#                         container-status.sh    exit 0, reports it running
#                         container-shell.sh     attaches (an exec of
#                                                /entrypoint.sh in it)
#                         container-down.sh      stops and removes it; a
#                                                container-status.sh after it
#                                                exits 3
#                         container-up.sh --image-tag <an image whose
#                         entrypoint is not /entrypoint.sh>
#                             refused, exit 1, container_up.not_kanban_image,
#                             and no run call
#
# The stub engine
# ---------------
# setup_matrix_write_stub_engine <stub file> <state folder> writes an engine
# that keeps an image store and at most one container as files in <state
# folder> and starts nothing. It logs every call as "call <args>" in
# $SETUP_MATRIX_STUB_LOG_DIR/<its name>.log, as the cell's other stubs do,
# and answers what the container commands ask: [container] inspect, image
# inspect, images (--format with {{.Repository}}, {{.Tag}}, {{.ID}},
# {{.CreatedAt}}), build (every -t tag becomes a kanban image, entrypoint
# ["/entrypoint.sh"]), tag, run, stop, rm, and exec of ps, tmux (a
# "pseudocron" session starts the scheduler, which writes one "fired
# (minute=NN)" heartbeat line to <workdir>/logs/pseudocron.log), kill and
# /entrypoint.sh. Any other command exits 125 naming itself.

[[ -n "${_SETUP_MATRIX_CELLS_PROJECTS_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_PROJECTS_SH_LOADED=1

# project-variants: "<project> <remote name> <setting written into project.cfg>".
SETUP_MATRIX_VARIANT_PROJECTS=(
    "matrix-local origin push_to_remote=false"
    "matrix-unprefixed origin branch_prefix="
    "matrix-upstream upstream -"
)
# The project whose command output may not name origin.
SETUP_MATRIX_UPSTREAM_PROJECT="matrix-upstream"
# The RC version each variant opens and cancels.
SETUP_MATRIX_VARIANT_VERSION="v0.1.0"
# What container-up.sh's remedy filters out of the crontab: the kanban wake lines.
SETUP_MATRIX_WAKE_LINE_ERE='scripts/wake(-batch|-now)?\.sh'
# A word "origin" in a command's output, as a whole word.
SETUP_MATRIX_ORIGIN_PATTERN='(^|[^A-Za-z0-9_])origin([^A-Za-z0-9_]|$)'

# container-commands: the container the commands manage (their default name)
# and an image in the stub engine's store that is not a kanban image.
SETUP_MATRIX_CONTAINER_NAME="pgai-kanban"
SETUP_MATRIX_FOREIGN_IMAGE="example.org/not-a-kanban-image:1"

# ---------------------------------------------------------------------------
# project-variants
# ---------------------------------------------------------------------------

# _setup_matrix_projects_cfg_set <project.cfg> <key> <value>
# Sets [project] <key> = <value> in place (the template writes every key
# this cell changes); prints the line it wrote.
_setup_matrix_projects_cfg_set() {
    local file="$1" key="$2" value="$3" line tmp
    [[ -f "$file" ]] || { echo "no project.cfg at ${file}"; return 1; }
    grep -q -E "^[[:space:]]*${key}[[:space:]]*=" "$file" || { echo "${file} has no ${key} line"; return 1; }
    line="${key} = ${value}"
    line="${line% }"
    tmp="${file}.setup-matrix"
    sed -E "s|^[[:space:]]*${key}[[:space:]]*=.*$|${line}|" "$file" >"$tmp" && mv -- "$tmp" "$file" || return 1
    grep -n -E "^${key}[[:space:]]*=" "$file"
}

# _setup_matrix_projects_release_state <project> <expected Active RC>
# Reads the field with the checkout's section reader (lib/md_field.sh).
_setup_matrix_projects_release_state() {
    local file="${SETUP_MATRIX_CELL_ROOT}/projects/${1}/release-state.md" want="$2" got
    [[ -f "$file" ]] || { echo "no release-state.md at ${file}"; return 1; }
    got="$(
        # shellcheck source=../../lib/md_field.sh
        source "${SETUP_MATRIX_REPO_ROOT}/team/scripts/lib/md_field.sh" && read_md_field --value "$file" "Active RC"
    )" || return 1
    echo "Active RC in ${file}: ${got:-(blank)}"
    [[ "$got" == "$want" ]]
}

# _setup_matrix_projects_branch <repo> <branch> <present|absent>
# Whether <branch> exists in the git repository <repo> (a dev tree or a bare remote).
_setup_matrix_projects_branch() {
    local repo="$1" branch="$2" want="$3" have=absent
    git -C "$repo" show-ref --verify --quiet "refs/heads/${branch}" && have=present
    echo "branch ${branch} in ${repo}: ${have}"
    [[ "$have" == "$want" ]]
}

# _setup_matrix_projects_variant <project> <remote name> <setting>
# One project of the cell, from its scratch repository to the cancelled RC.
_setup_matrix_projects_variant() {
    local project="$1" remote_name="$2" setting="$3"
    local root="$SETUP_MATRIX_CELL_ROOT" version="$SETUP_MATRIX_VARIANT_VERSION"
    local repo="${SETUP_MATRIX_CELL_WORK}/${project}-src" remote="${SETUP_MATRIX_CELL_WORK}/${project}-remote.git"
    local cfg="${root}/projects/${project}/project.cfg"
    local prefix="ai_" pushes=yes

    # The upstream project's every probe is scanned for "origin" as well;
    # the scan ends with this function.
    local -a SETUP_MATRIX_CELL_SCAN_PATTERNS=()
    [[ "$project" == "$SETUP_MATRIX_UPSTREAM_PROJECT" ]] && SETUP_MATRIX_CELL_SCAN_PATTERNS=("$SETUP_MATRIX_ORIGIN_PATTERN")

    setup_matrix_probe "scratch-repo:${project}" 0 bash -c \
        'git init -q --bare "$1" && git init -q -b main "$2" && git -C "$2" commit -q --allow-empty -m "first commit" && git -C "$2" remote add "$3" "$1"' \
        _ "$remote" "$repo" "$remote_name" || return 1
    setup_matrix_probe "create-project:${project}" 0 "${root}/scripts/create-project.sh" --project "$project" \
        --workflow-type release --dev-tree "$repo" --git-repo "$remote" --git-remote "$remote_name" || return 1
    if [[ "$setting" != "-" ]]; then
        setup_matrix_assert "configure:${project}" "${setting} could not be written into ${cfg}" \
            _setup_matrix_projects_cfg_set "$cfg" "${setting%%=*}" "${setting#*=}" || return 1
        case "$setting" in
            push_to_remote=false) pushes=no ;;
            branch_prefix=) prefix="" ;;
        esac
    fi
    setup_matrix_probe "init-project-git-repo:${project}" 0 "${root}/scripts/init-project-git-repo.sh" \
        --project "$project" || return 1

    setup_matrix_probe "open-rc:${project}" 0 "${root}/scripts/cm/open-rc.sh" --project "$project" "$version" || return 1
    setup_matrix_assert "rc-opened:${project}" "release-state.md does not record ${version} as the Active RC" \
        _setup_matrix_projects_release_state "$project" "$version" || return 1
    setup_matrix_assert "rc-branch-cut:${project}" "open-rc.sh did not leave ${prefix}rc/${version} in the dev tree" \
        _setup_matrix_projects_branch "$repo" "${prefix}rc/${version}" present || return 1
    local on_remote=absent
    [[ "$pushes" == yes ]] && on_remote=present
    setup_matrix_assert "rc-branch-remote:${project}" \
        "${prefix}rc/${version} is not ${on_remote} on the remote (the project pushes: ${pushes})" \
        _setup_matrix_projects_branch "$remote" "${prefix}rc/${version}" "$on_remote" || return 1

    setup_matrix_probe "cancel-rc:${project}" 0 "${root}/scripts/cm/cancel-rc.sh" --project "$project" \
        --key "$version" --yes || return 1
    setup_matrix_assert "rc-cancelled:${project}" "release-state.md still records an Active RC after cancel-rc.sh" \
        _setup_matrix_projects_release_state "$project" none || return 1
    setup_matrix_assert "rc-branch-removed:${project}" "cancel-rc.sh left ${prefix}rc/${version} in the dev tree" \
        _setup_matrix_projects_branch "$repo" "${prefix}rc/${version}" absent || return 1
    setup_matrix_assert "rc-branch-remote-removed:${project}" "cancel-rc.sh left ${prefix}rc/${version} on the remote" \
        _setup_matrix_projects_branch "$remote" "${prefix}rc/${version}" absent || return 1
}

setup_matrix_cell_project_variants() {
    setup_matrix_probe_install || return 1
    setup_matrix_probe_list || return 1
    local variant project remote_name setting
    for variant in "${SETUP_MATRIX_VARIANT_PROJECTS[@]}"; do
        read -r project remote_name setting <<<"$variant"
        _setup_matrix_projects_variant "$project" "$remote_name" "$setting" || return 1
    done
}

# ---------------------------------------------------------------------------
# container-commands
# ---------------------------------------------------------------------------

# setup_matrix_write_stub_engine <stub file> <state folder>
# Writes the stub engine described in this file's header.
setup_matrix_write_stub_engine() {
    local stub="$1" state="$2"
    mkdir -p "${state}/images" || return 1
    {
        echo '#!/usr/bin/env bash'
        echo '# setup-matrix stub engine: an image store and one container kept as files; it starts nothing.'
        printf 'state=%q\n' "$state"
        cat <<'STUB'
printf 'call %s\n' "$(printf '%q ' "$@")" >>"${SETUP_MATRIX_STUB_LOG_DIR}/${0##*/}.log"
images="${state}/images"
box="${state}/container"
mounts="${state}/container.mounts"
mkdir -p "$images"

_ref() { local r="$1"; [[ "${r##*/}" == *:* ]] || r="${r}:latest"; printf '%s' "$r"; }
_file() { local r; r="$(_ref "$1")"; printf '%s/%s' "$images" "${r//[\/:]/_}"; }
_json() { local s="${1//\\/\\\\}"; printf '"%s"' "${s//\"/\\\"}"; }
_get() { [[ -f "$box" ]] && sed -n "s/^$1=//p" "$box" | head -n 1; }
_set() {
    { [[ -f "$box" ]] && grep -v "^$1=" "$box"; printf '%s=%s\n' "$1" "$2"; } >"${box}.new"
    mv "${box}.new" "$box"
}
_unmodeled() { echo "setup-matrix stub engine: '$*' is not modeled" >&2; exit 125; }
_no_container() { echo "Error: No such container: $1" >&2; exit 1; }
_entrypoint_of() { local f; f="$(_file "$1")"; [[ -f "$f" ]] && sed -n 2p "$f" || echo null; }

_add_image() { # ref entrypoint id
    printf '%s\n%s\n%s\n' "$(_ref "$1")" "$2" "$3" >"$(_file "$1")"
}

_inspect_container() {
    local name="${!#}"
    [[ -f "$box" && "$(_get name)" == "$name" ]] || _no_container "$name"
    local status running=false sep="" line src
    status="$(_get status)"
    [[ "$status" == running ]] && running=true
    printf '[{"Name":%s,"State":{"Status":%s,"Running":%s,"StartedAt":%s},' \
        "$(_json "/${name}")" "$(_json "$status")" "$running" "$(_json "$(_get started)")"
    printf '"Config":{"Image":%s,"Entrypoint":%s},"Mounts":[' "$(_json "$(_get image)")" "$(_entrypoint_of "$(_get image)")"
    while IFS= read -r line; do
        [[ -n "$line" ]] || continue
        src="${line%%:*}"
        printf '%s{"Type":"bind","Source":%s,"Destination":%s}' "$sep" "$(_json "$src")" "$(_json "${line#*:}")"
        sep=","
    done <"$mounts"
    printf ']}]\n'
}

_inspect_image() {
    local ref="${!#}" f
    f="$(_file "$ref")"
    [[ -f "$f" ]] || { echo "Error: No such image: ${ref}" >&2; exit 1; }
    printf '[{"Id":%s,"RepoTags":[%s],"Created":"2026-01-01T00:00:00Z","Config":{"Entrypoint":%s}}]\n' \
        "$(_json "$(sed -n 3p "$f")")" "$(_json "$(sed -n 1p "$f")")" "$(sed -n 2p "$f")"
}

_images() {
    local format="" f ref line
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --format) format="$2"; shift ;;
            --format=*) format="${1#--format=}" ;;
        esac
        shift
    done
    for f in "$images"/*; do
        [[ -f "$f" ]] || continue
        ref="$(sed -n 1p "$f")"
        if [[ -z "$format" ]]; then
            printf '%s\n' "$ref"
            continue
        fi
        line="${format//\{\{.Repository\}\}/${ref%:*}}"
        line="${line//\{\{.Tag\}\}/${ref##*:}}"
        line="${line//\{\{.ID\}\}/$(sed -n 3p "$f")}"
        line="${line//\{\{.CreatedAt\}\}/2026-01-01 00:00:00 +0000 UTC}"
        printf '%s\n' "$line"
    done
}

_build() {
    local -a tags=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -t | --tag) tags+=("$2"); shift ;;
            --tag=*) tags+=("${1#--tag=}") ;;
        esac
        shift
    done
    [[ ${#tags[@]} -gt 0 ]] || { echo "setup-matrix stub engine: build without -t" >&2; exit 125; }
    local tag id
    id="sha256:$(printf '%s' "${tags[0]}" | md5sum | cut -c1-32)"
    for tag in "${tags[@]}"; do
        _add_image "$tag" '["/entrypoint.sh"]' "$id"
    done
    echo "setup-matrix stub engine: built ${tags[*]}"
}

_tag() {
    local src="$1" dst="$2" f
    f="$(_file "$src")"
    [[ -f "$f" ]] || { echo "Error: No such image: ${src}" >&2; exit 1; }
    _add_image "$dst" "$(sed -n 2p "$f")" "$(sed -n 3p "$f")"
}

_run() {
    local name="" image="" volume
    local -a vols=()
    while [[ $# -gt 0 && -z "$image" ]]; do
        case "$1" in
            --name) name="$2"; shift ;;
            --name=*) name="${1#--name=}" ;;
            -v | --volume) vols+=("$2"); shift ;;
            -e | --env | -w | --workdir | -u | --user) shift ;;
            -*) ;;
            *) image="$1" ;;
        esac
        shift
    done
    [[ -n "$image" ]] || { echo "setup-matrix stub engine: run without an image" >&2; exit 125; }
    [[ -f "$(_file "$image")" ]] || { echo "Unable to find image '${image}' locally (the stub engine pulls nothing)" >&2; exit 125; }
    if [[ -f "$box" ]]; then
        echo "Error: the container name \"/$(_get name)\" is already in use" >&2
        exit 125
    fi
    : >"$mounts"
    for volume in ${vols[@]+"${vols[@]}"}; do
        printf '%s\n' "$volume" >>"$mounts"
    done
    _set name "${name:-setup-matrix-stub}"
    _set image "$image"
    _set status running
    _set started "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    _set session 0
    _set scheduler 0
    echo "0123456789ab"
}

_exec() {
    local workdir="/"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -w | --workdir) workdir="$2"; shift ;;
            -e | --env | -u | --user) shift ;;
            -*) ;;
            *) break ;;
        esac
        shift
    done
    local name="${1:-}"
    shift
    [[ -f "$box" && "$(_get name)" == "$name" ]] || _no_container "$name"
    [[ "$(_get status)" == running ]] || { echo "Error: container ${name} is not running" >&2; exit 1; }
    case "${1:-}" in
        ps)
            echo "    1 /sbin/docker-init -- /entrypoint.sh"
            echo "    7 bash -l"
            [[ "$(_get scheduler)" == 1 ]] && echo "   23 python3 $(_get root)/scripts/pseudocron.py"
            ;;
        tmux)
            case "${2:-}" in
                new | new-session)
                    local now
                    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
                    mkdir -p "${workdir}/logs"
                    {
                        echo "${now} pseudocron: started by the setup-matrix stub engine"
                        echo "${now} fired (minute=$(date -u +%M)): setup-matrix stub engine heartbeat"
                    } >>"${workdir}/logs/pseudocron.log"
                    _set root "$workdir"
                    _set session 1
                    _set scheduler 1
                    ;;
                has-session)
                    [[ "$(_get session)" == 1 ]] || { echo "can't find session: pseudocron" >&2; exit 1; }
                    ;;
                kill-session)
                    [[ "$(_get session)" == 1 ]] || { echo "can't find session: pseudocron" >&2; exit 1; }
                    _set session 0
                    _set scheduler 0
                    ;;
            esac
            ;;
        kill) _set scheduler 0 ;;
        /entrypoint.sh) echo "setup-matrix stub engine: a shell in container ${name} (in ${workdir})" ;;
    esac
    exit 0
}

_stop() {
    local name="${!#}"
    [[ -f "$box" && "$(_get name)" == "$name" ]] || _no_container "$name"
    _set status exited
    _set session 0
    _set scheduler 0
    echo "$name"
}

_rm() {
    local name="${!#}"
    [[ -f "$box" && "$(_get name)" == "$name" ]] || _no_container "$name"
    rm -f -- "$box" "$mounts"
    echo "$name"
}

cmd="${1:-}"
[[ $# -gt 0 ]] && shift
case "$cmd" in
    --version | version) echo "Docker version 0.0.0 (setup-matrix stub engine)" ;;
    info) echo "setup-matrix stub engine: no daemon" ;;
    inspect) _inspect_container "$@" ;;
    container)
        sub="${1:-}"; shift
        case "$sub" in
            inspect) _inspect_container "$@" ;;
            stop) _stop "$@" ;;
            rm) _rm "$@" ;;
            *) _unmodeled container "$sub" ;;
        esac
        ;;
    image)
        sub="${1:-}"; shift
        case "$sub" in
            inspect) _inspect_image "$@" ;;
            ls | list) _images "$@" ;;
            *) _unmodeled image "$sub" ;;
        esac
        ;;
    images) _images "$@" ;;
    build) _build "$@" ;;
    tag) _tag "$@" ;;
    run) _run "$@" ;;
    exec) _exec "$@" ;;
    stop) _stop "$@" ;;
    rm) _rm "$@" ;;
    *) _unmodeled "$cmd" ;;
esac
STUB
    } >"$stub" || return 1
    chmod 0755 "$stub"
}

# _setup_matrix_projects_engine_empty <state folder>
# The stub engine's store holds no image and no container.
_setup_matrix_projects_engine_empty() {
    local state="$1" f n=0
    for f in "${state}/images"/*; do
        [[ -f "$f" ]] && n=$((n + 1))
    done
    echo "images in the stub engine: ${n}; container: $([[ -f "${state}/container" ]] && echo yes || echo none)"
    [[ "$n" -eq 0 && ! -f "${state}/container" ]]
}

# _setup_matrix_projects_first_flavor
# The first flavor the install's container-images manifest declares, read
# through the install's own reader (lib/container_tier.sh).
_setup_matrix_projects_first_flavor() {
    setup_matrix_cell_exec bash -c 'source "$1/scripts/lib/container_tier.sh" && container_tier_manifest_images' \
        _ "$SETUP_MATRIX_CELL_ROOT" </dev/null 2>/dev/null | head -n 1
}

# _setup_matrix_projects_engine_calls <engine log> <first line> <command> <run mounts: yes|no>
# The engine calls logged from line <first line> on (one container command's)
# are exactly one build and one run; with "yes" the run mounts the cell's
# home, kanban root and temp root, each at its own path.
_setup_matrix_projects_engine_calls() {
    local log="$1" first="$2" command="$3" check_mounts="$4"
    local calls builds runs run_line dir q missing=0
    calls="$(tail -n "+${first}" "$log" 2>/dev/null)"
    printf '%s\n' "$calls" | sed "s|^|${command} engine |"
    builds="$(printf '%s\n' "$calls" | grep -c '^call build ' || true)"
    runs="$(printf '%s\n' "$calls" | grep -c '^call run ' || true)"
    echo "${command}: ${builds} build call(s), ${runs} run call(s)"
    [[ "$builds" -eq 1 && "$runs" -eq 1 ]] || return 1
    [[ "$check_mounts" == yes ]] || return 0
    run_line="$(printf '%s\n' "$calls" | grep '^call run ')"
    for dir in "$SETUP_MATRIX_CELL_HOME" "$SETUP_MATRIX_CELL_ROOT" "$SETUP_MATRIX_CELL_TEMP"; do
        dir="$(realpath -- "$dir")"
        q="$(printf '%q' "${dir}:${dir}")"
        if [[ " ${run_line} " == *" -v ${q} "* ]]; then
            echo "the run mounts ${dir}"
        else
            echo "the run does not mount ${dir} at the same path"
            missing=1
        fi
    done
    [[ "$missing" -eq 0 ]]
}

# _setup_matrix_projects_no_run_since <engine log> <first line>
_setup_matrix_projects_no_run_since() {
    local runs
    runs="$(tail -n "+${1}" "$2" 2>/dev/null | grep -c '^call run ' || true)"
    echo "run calls: ${runs}"
    [[ "$runs" -eq 0 ]]
}

# _setup_matrix_projects_log_next <engine log>: the line number the next call is logged at.
_setup_matrix_projects_log_next() {
    local n=0
    [[ -f "$1" ]] && n="$(wc -l <"$1")"
    echo $((n + 1))
}

# _setup_matrix_projects_output_has <probe> <fixed text>
_setup_matrix_projects_output_has() {
    local out
    out="$(_setup_matrix_last_probe_out "$1")"
    grep -n -F -e "$2" "$out"
}

setup_matrix_cell_container_commands() {
    if [[ "${PGAI_AGENT_WAKE_ACTIVE:-0}" == "1" ]]; then
        setup_matrix_cell_skip "inside an agent wake (PGAI_AGENT_WAKE_ACTIVE=1) the container commands skip by design; nothing was installed or run"
        return 0
    fi
    setup_matrix_probe_install || return 1
    setup_matrix_probe_list || return 1

    local state="${SETUP_MATRIX_CELL_DIR}/engine" log="${SETUP_MATRIX_STUB_LOG_DIR}/docker.log"
    local scripts="${SETUP_MATRIX_CELL_ROOT}/scripts" name="$SETUP_MATRIX_CONTAINER_NAME" flavor first
    setup_matrix_write_stub_engine "${SETUP_MATRIX_CELL_STUBS}/docker" "$state" || return 1
    SETUP_MATRIX_CELL_ENV_EXTRA+=("PGAI_DEV_TREE_PATH=${SETUP_MATRIX_REPO_ROOT}")
    flavor="$(_setup_matrix_projects_first_flavor)"
    setup_matrix_assert first-declared-flavor "the install's container-images manifest declares no flavor" \
        test -n "$flavor" || return 1
    setup_matrix_assert engine-store-empty "the stub engine does not start empty" \
        _setup_matrix_projects_engine_empty "$state" || return 1

    setup_matrix_probe crontab-without-wake-lines 0 bash -c \
        'crontab -l 2>/dev/null | grep -Ev "$1" | crontab -' _ "$SETUP_MATRIX_WAKE_LINE_ERE" || return 1

    first="$(_setup_matrix_projects_log_next "$log")"
    setup_matrix_probe container-up 0 "${scripts}/container-up.sh" --flavor "$flavor" --build || return 1
    setup_matrix_assert engine-calls:container-up.sh \
        "container-up.sh did not make exactly one build and one run call mounting the home, kanban root and temp root" \
        _setup_matrix_projects_engine_calls "$log" "$first" container-up.sh yes || return 1

    setup_matrix_probe container-status 0 "${scripts}/container-status.sh" || return 1
    setup_matrix_assert container-status-reports-it "container-status.sh does not report ${name} running" \
        _setup_matrix_projects_output_has container-status running || return 1

    first="$(_setup_matrix_projects_log_next "$log")"
    setup_matrix_probe container-shell 0 "${scripts}/container-shell.sh" || return 1
    setup_matrix_assert container-shell-attached "container-shell.sh did not attach to ${name}" \
        _setup_matrix_projects_output_has container-shell "attached to running container '${name}'" || return 1
    setup_matrix_assert container-shell-exec "container-shell.sh made no exec of /entrypoint.sh in ${name}" \
        bash -c 'tail -n "+$1" "$2" | grep -E "^call exec .* $3 /entrypoint.sh $"' _ "$first" "$log" "$name" || return 1

    setup_matrix_probe container-down 0 "${scripts}/container-down.sh" || return 1
    setup_matrix_assert container-down-removed "container-down.sh left a container in the stub engine" \
        test ! -f "${state}/container" || return 1
    setup_matrix_probe container-status-down 3 "${scripts}/container-status.sh" || return 1

    printf '%s\n%s\n%s\n' "$SETUP_MATRIX_FOREIGN_IMAGE" null "sha256:setup-matrix-foreign" \
        >"${state}/images/${SETUP_MATRIX_FOREIGN_IMAGE//[\/:]/_}" || return 1
    first="$(_setup_matrix_projects_log_next "$log")"
    setup_matrix_probe container-up-foreign-image 1 "${scripts}/container-up.sh" \
        --image-tag "$SETUP_MATRIX_FOREIGN_IMAGE" || return 1
    setup_matrix_assert foreign-image-refused "container-up.sh did not refuse ${SETUP_MATRIX_FOREIGN_IMAGE} as not a kanban image" \
        _setup_matrix_projects_output_has container-up-foreign-image container_up.not_kanban_image || return 1
    setup_matrix_assert foreign-image-not-run "container-up.sh ran ${SETUP_MATRIX_FOREIGN_IMAGE}" \
        _setup_matrix_projects_no_run_since "$first" "$log" || return 1
}

setup_matrix_register_cell project-variants setup_matrix_cell_project_variants \
    "three projects: push_to_remote = false; an empty branch_prefix; a remote named upstream"
setup_matrix_register_cell container-commands setup_matrix_cell_container_commands \
    "a stub engine; no image present at first"
