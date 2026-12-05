#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-upgrade.sh
#
# The upgrade cell of harness/setup-matrix-check.sh: an install of the last
# public version, upgraded in place to the version under test.
#
#   upgrade-from-public  The last public version is the last line of the
#                       checkout's release-notes/PUBLISHED; the version under
#                       test is the checkout's VERSION file. When the version
#                       under test is not newer (semver.sh) there is nothing
#                       to upgrade and the cell is SKIPPED. Otherwise:
#                         1. the tag the checkout holds for the last public
#                            version -- the bare vX.Y.Z, else one ending in
#                            _vX.Y.Z -- is found (a missing tag fails the cell
#                            as public-tag:<version>, naming both forms) and
#                            its tree extracted with git archive into the
#                            cell (read-only: the checkout's HEAD, branches,
#                            worktrees and working tree are never touched);
#                         2. that tree's install.sh, then create-project.sh
#                            registers one project (matrix-public) and
#                            install-crontab.sh installs the small tier; the
#                            managed block's PATH= line is made to lead with
#                            the old-python stub's folder
#                            (setup_matrix_write_old_python_stub), so the
#                            python3 the cron jobs reach is the 3.9 stub; the
#                            crontab and the project's ship posture (the
#                            "Ship posture:" line of kanban-status.sh) are
#                            recorded. These set-up steps of the public
#                            version check their exit code only: what the
#                            published version prints is not under test;
#                         3. the tree under test -- the checkout's tracked and
#                            untracked, not ignored, files -- is copied into a
#                            scratch git repository inside the cell and
#                            tagged with the version under test (bare, and
#                            with the project's branch_prefix when it has
#                            one); the installed scripts/upgrade.sh <version
#                            under test> --force --dev-tree <that repository>
#                            --add-claude-agents --add-claude-skills
#                            --add-codex-agents --add-codex-skills must exit 0;
#                         4. VERSION reads the version under test; the crontab
#                            PATH= line now leads with a folder whose python3
#                            is 3.12 or newer and every other crontab line is
#                            unchanged; the project's ship posture is the one
#                            recorded before; then the probe list passes.
#                       The cell log records the VERSION value, the crontab
#                       before/after diff and the ship posture before and
#                       after, each under its "=== assert" header.
#
# The scratch repository stands in for the checkout as the upgrade's dev
# tree: a version-targeted upgrade resolves its tag in the dev tree and lays
# down from a detached worktree it adds there. The checkout's own tag for
# the version under test, when it has one, names a released tree rather than
# the working tree under test, and the checkout must not gain a worktree.

[[ -n "${_SETUP_MATRIX_CELLS_UPGRADE_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_UPGRADE_SH_LOADED=1

# shellcheck source=../../lib/semver.sh
source "${SETUP_MATRIX_REPO_ROOT}/team/scripts/lib/semver.sh"

# The project the public install registers before the upgrade.
SETUP_MATRIX_PUBLIC_PROJECT="matrix-public"

# The agent and skill flags the upgrade is given.
SETUP_MATRIX_UPGRADE_FLAGS=(--add-claude-agents --add-claude-skills --add-codex-agents --add-codex-skills)

# The oldest python3 the crontab PATH line may lead with after the upgrade.
SETUP_MATRIX_PYTHON_FLOOR="v3.12.0"

# The managed crontab block's opening marker (install-crontab.sh), before its root.
SETUP_MATRIX_MANAGED_BLOCK_BEGIN="# BEGIN pgai-agent-kanban managed block:"
SETUP_MATRIX_MANAGED_BLOCK_END="# END pgai-agent-kanban managed block:"

# ---------------------------------------------------------------------------
# Versions and the checkout's tag
# ---------------------------------------------------------------------------

# _setup_matrix_upgrade_last_public
# The last non-blank, non-comment line of the checkout's
# release-notes/PUBLISHED, whitespace removed; returns 1 when there is none.
_setup_matrix_upgrade_last_public() {
    local file="${SETUP_MATRIX_REPO_ROOT}/release-notes/PUBLISHED" line last=""
    [[ -f "$file" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line//[[:space:]]/}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        last="$line"
    done <"$file"
    [[ -n "$last" ]] || return 1
    printf '%s\n' "$last"
}

# _setup_matrix_upgrade_version_under_test
# The checkout's VERSION file, whitespace removed; returns 1 when it is empty or absent.
_setup_matrix_upgrade_version_under_test() {
    local file="${SETUP_MATRIX_REPO_ROOT}/VERSION" version=""
    [[ -f "$file" ]] && version="$(tr -d '[:space:]' <"$file")"
    [[ -n "$version" ]] || return 1
    printf '%s\n' "$version"
}

# Read-only git against the checkout under test (a test runner is a
# permitted dev-tree reader; nothing here writes to it).
_setup_matrix_upgrade_checkout_git() {
    git -C "$SETUP_MATRIX_REPO_ROOT" "$@"
}

# Whether the checkout is the top of a git work tree of its own (a copy of
# it under some other repository is not).
_setup_matrix_upgrade_is_checkout() {
    local top here
    top="$(_setup_matrix_upgrade_checkout_git rev-parse --show-toplevel 2>/dev/null)" || return 1
    here="$(cd "$SETUP_MATRIX_REPO_ROOT" && pwd -P)" || return 1
    [[ "$(readlink -f "$top")" == "$here" ]]
}

# _setup_matrix_upgrade_find_public_tag <version>
# Sets _SETUP_MATRIX_PUBLIC_TAG to the tag the checkout holds for <version>:
# <version> itself, else the first tag named *_<version>. Prints what it
# found or what it looked for; returns 1 when there is no such tag.
_setup_matrix_upgrade_find_public_tag() {
    local version="$1" tag=""
    local -a prefixed=()
    _SETUP_MATRIX_PUBLIC_TAG=""
    if ! _setup_matrix_upgrade_is_checkout; then
        echo "${SETUP_MATRIX_REPO_ROOT} is not a git checkout, so it holds no tag ${version} or *_${version}"
        return 1
    fi
    if _setup_matrix_upgrade_checkout_git rev-parse -q --verify "refs/tags/${version}^{commit}" >/dev/null; then
        tag="$version"
    else
        mapfile -t prefixed < <(_setup_matrix_upgrade_checkout_git for-each-ref --format='%(refname:strip=2)' \
            "refs/tags/*_${version}")
        tag="${prefixed[0]:-}"
    fi
    if [[ -z "$tag" ]]; then
        echo "the checkout ${SETUP_MATRIX_REPO_ROOT} holds no tag ${version} or *_${version}"
        return 1
    fi
    _SETUP_MATRIX_PUBLIC_TAG="$tag"
    echo "last public version ${version}: tag ${tag} ($(_setup_matrix_upgrade_checkout_git rev-parse --short "refs/tags/${tag}^{commit}"))"
}

# _setup_matrix_upgrade_extract <tag> <dest>
# Writes <tag>'s tree from the checkout into <dest> with git archive.
_setup_matrix_upgrade_extract() {
    local tag="$1" dest="$2"
    mkdir -p "$dest" || return 1
    _setup_matrix_upgrade_checkout_git archive --format=tar "refs/tags/${tag}" | tar -x -C "$dest" || return 1
    [[ -f "${dest}/install.sh" ]] || { echo "${tag}'s tree holds no install.sh"; return 1; }
    echo "${tag}'s tree extracted to ${dest} (VERSION $(tr -d '[:space:]' <"${dest}/VERSION" 2>/dev/null))"
}

# _setup_matrix_upgrade_copy_tree <dest>
# Copies the checkout's tracked and untracked, not ignored, files (as its
# working tree holds them) into <dest>.
_setup_matrix_upgrade_copy_tree() {
    local dest="$1" root="$SETUP_MATRIX_REPO_ROOT" file
    mkdir -p "$dest" || return 1
    _setup_matrix_upgrade_checkout_git ls-files -z --cached --others --exclude-standard \
        | while IFS= read -r -d '' file; do
            [[ -e "${root}/${file}" || -L "${root}/${file}" ]] && printf '%s\0' "$file"
        done \
        | tar -C "$root" --null --no-recursion -T - -cf - \
        | tar -x -C "$dest"
}

# _setup_matrix_upgrade_tree_under_test <dest> <version> <tag>...
# The tree under test as a scratch git repository at <dest> (made in the
# cell, with the cell's git identity) whose one commit carries every <tag>.
_setup_matrix_upgrade_tree_under_test() {
    local dest="$1" version="$2" tag
    shift 2
    _setup_matrix_upgrade_copy_tree "$dest" || { echo "the checkout's tree could not be copied to ${dest}"; return 1; }
    setup_matrix_cell_exec bash -c 'git init -q -b main "$1" && git -C "$1" add -A && git -C "$1" commit -q -m "tree under test"' \
        _ "$dest" </dev/null || { echo "the copy at ${dest} could not be committed"; return 1; }
    for tag in "$@"; do
        setup_matrix_cell_exec git -C "$dest" tag "$tag" </dev/null || { echo "could not tag ${dest} ${tag}"; return 1; }
    done
    echo "tree under test (VERSION ${version}) at ${dest}, $(git -C "$dest" ls-files | wc -l) files, tagged: $*"
}

# ---------------------------------------------------------------------------
# The crontab
# ---------------------------------------------------------------------------

# _setup_matrix_upgrade_managed_path_line <table>
# The number of the first PATH= line inside a managed block of <table>, or
# return 1.
_setup_matrix_upgrade_managed_path_line() {
    local table="$1" line n=0 inside=0
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        case "$line" in
            "${SETUP_MATRIX_MANAGED_BLOCK_BEGIN}"*) inside=1 ;;
            "${SETUP_MATRIX_MANAGED_BLOCK_END}"*) inside=0 ;;
            *)
                if [[ "$inside" == 1 && "$line" =~ ^[[:space:]]*PATH[[:space:]]*= ]]; then
                    echo "$n"
                    return 0
                fi
                ;;
        esac
    done <"$table"
    return 1
}

# _setup_matrix_upgrade_path_value <table> <line number>
# The value of that PATH= line, surrounding quotes removed.
_setup_matrix_upgrade_path_value() {
    local value
    value="$(sed -n "${2}p" "$1")"
    value="${value#*=}"
    value="${value#[\"\']}"
    value="${value%[\"\']}"
    printf '%s\n' "$value"
}

# _setup_matrix_upgrade_first_python <path value>
# The first python3 on <path value>, or nothing.
_setup_matrix_upgrade_first_python() {
    local entry
    local -a entries=()
    IFS=':' read -r -a entries <<<"$1"
    for entry in "${entries[@]}"; do
        [[ -n "$entry" && -f "${entry}/python3" && -x "${entry}/python3" ]] && { echo "${entry}/python3"; return 0; }
    done
    return 1
}

# _setup_matrix_upgrade_python_version <python3>
# The X.Y.Z the interpreter reports, or 0.0.0.
_setup_matrix_upgrade_python_version() {
    local out
    out="$("$1" --version 2>&1 </dev/null)" || true
    if [[ "$out" =~ ([0-9]+\.[0-9]+\.[0-9]+) ]]; then
        echo "${BASH_REMATCH[1]}"
    else
        echo "0.0.0"
    fi
}

# _setup_matrix_upgrade_lead_with_old_python <folder>
# Rewrites the managed block's PATH= line of the cell's crontab as
# PATH=<folder>:<old value>, and checks the python3 it reaches first is the
# old-python stub.
_setup_matrix_upgrade_lead_with_old_python() {
    local folder="$1" table="$SETUP_MATRIX_CRONTAB_TABLE" n value first
    [[ -f "$table" ]] || { echo "no crontab table ${table}"; return 1; }
    n="$(_setup_matrix_upgrade_managed_path_line "$table")" \
        || { echo "the crontab's managed block holds no PATH= line"; return 1; }
    value="$(_setup_matrix_upgrade_path_value "$table" "$n")"
    echo "crontab line ${n} before: $(sed -n "${n}p" "$table")"
    awk -v n="$n" -v line="PATH=${folder}:${value}" 'NR == n { print line; next } { print }' "$table" \
        >"${table}.new" && mv -- "${table}.new" "$table" || return 1
    echo "crontab line ${n} after:  $(sed -n "${n}p" "$table")"
    first="$(_setup_matrix_upgrade_first_python "$(_setup_matrix_upgrade_path_value "$table" "$n")")" || first=""
    echo "the first python3 on it: ${first:-none} (Python $([[ -n "$first" ]] && _setup_matrix_upgrade_python_version "$first"))"
    [[ "$first" == "${folder}/python3" ]]
}

# _setup_matrix_upgrade_path_leads_with_new_python <table>
# The managed block's PATH= line's first folder holds a python3 of
# SETUP_MATRIX_PYTHON_FLOOR or newer.
_setup_matrix_upgrade_path_leads_with_new_python() {
    local table="$1" n value lead version
    n="$(_setup_matrix_upgrade_managed_path_line "$table")" \
        || { echo "the crontab's managed block holds no PATH= line"; return 1; }
    value="$(_setup_matrix_upgrade_path_value "$table" "$n")"
    lead="${value%%:*}"
    echo "crontab line ${n}: $(sed -n "${n}p" "$table")"
    if [[ ! -x "${lead}/python3" ]]; then
        echo "its first folder ${lead} holds no python3"
        return 1
    fi
    version="$(_setup_matrix_upgrade_python_version "${lead}/python3")"
    echo "its first folder ${lead} holds python3 ${version}"
    semver_gte "v${version}" "$SETUP_MATRIX_PYTHON_FLOOR"
}

# _setup_matrix_upgrade_other_lines_kept <before> <after>
# Prints the diff of the two crontabs; every line but the managed block's
# PATH= line is the same, in the same place.
_setup_matrix_upgrade_other_lines_kept() {
    local before="$1" after="$2" n_before n_after count_before count_after
    echo "crontab diff (before the upgrade, after it):"
    diff -u --label before --label after "$before" "$after" || true
    n_before="$(_setup_matrix_upgrade_managed_path_line "$before")" || n_before=0
    n_after="$(_setup_matrix_upgrade_managed_path_line "$after")" || n_after=0
    count_before="$(wc -l <"$before")"
    count_after="$(wc -l <"$after")"
    if [[ "$n_before" != "$n_after" || "$count_before" != "$count_after" ]]; then
        echo "the crontab went from ${count_before} lines (PATH= at ${n_before}) to ${count_after} (PATH= at ${n_after})"
        return 1
    fi
    if ! diff <(sed "${n_before}d" "$before") <(sed "${n_after}d" "$after") >/dev/null; then
        echo "a crontab line other than the managed PATH= line (line ${n_after}) changed"
        return 1
    fi
    echo "every line but the managed PATH= line (line ${n_after}) is unchanged"
}

# ---------------------------------------------------------------------------
# The project's ship posture and VERSION
# ---------------------------------------------------------------------------

# _setup_matrix_upgrade_posture <kanban-status output>
# The value of the output's "Ship posture:" line, or nothing.
_setup_matrix_upgrade_posture() {
    sed -n 's/^[[:space:]]*Ship posture:[[:space:]]*//p' "$1" 2>/dev/null | tail -n 1
}

_setup_matrix_upgrade_record_posture() {
    _SETUP_MATRIX_POSTURE_BEFORE="$(_setup_matrix_upgrade_posture "$1")"
    echo "ship posture of ${SETUP_MATRIX_PUBLIC_PROJECT} before the upgrade: ${_SETUP_MATRIX_POSTURE_BEFORE:-(no Ship posture line)}"
    [[ -n "$_SETUP_MATRIX_POSTURE_BEFORE" ]]
}

_setup_matrix_upgrade_posture_unchanged() {
    local after
    after="$(_setup_matrix_upgrade_posture "$1")"
    echo "ship posture of ${SETUP_MATRIX_PUBLIC_PROJECT} before the upgrade: ${_SETUP_MATRIX_POSTURE_BEFORE:-(none)}; after it: ${after:-(no Ship posture line)}"
    [[ -n "$after" && "$after" == "$_SETUP_MATRIX_POSTURE_BEFORE" ]]
}

_setup_matrix_upgrade_version_is() {
    local want="$1" got=""
    [[ -f "${SETUP_MATRIX_CELL_ROOT}/VERSION" ]] && got="$(tr -d '[:space:]' <"${SETUP_MATRIX_CELL_ROOT}/VERSION")"
    echo "VERSION after the upgrade: ${got:-(absent)} (version under test: ${want})"
    [[ "$got" == "$want" ]]
}

# The project's branch_prefix, read with the install's own ini reader.
_setup_matrix_upgrade_branch_prefix() {
    local cfg="${SETUP_MATRIX_CELL_ROOT}/projects/${SETUP_MATRIX_PUBLIC_PROJECT}/project.cfg"
    (
        # shellcheck source=/dev/null
        source "${SETUP_MATRIX_CELL_ROOT}/scripts/lib/ini_parser.sh" && read_ini "$cfg" project branch_prefix ""
    ) 2>/dev/null
}

# _setup_matrix_upgrade_public_step <probe> <command> [args...]
# One step of the public version's own set-up, run as a probe whose exit
# code is checked but whose output is not scanned: what the published
# version prints is history the version under test cannot change (the
# no-terminal cell scans the install of the version under test).
_setup_matrix_upgrade_public_step() {
    local -a SETUP_MATRIX_SCAN_PATTERNS=()
    printf '\n(public version set-up: exit code checked, output not scanned)\n' >>"$SETUP_MATRIX_CELL_LOG"
    setup_matrix_probe "$1" 0 "${@:2}"
}

# ---------------------------------------------------------------------------
# upgrade-from-public
# ---------------------------------------------------------------------------

setup_matrix_cell_upgrade_from_public() {
    local root="$SETUP_MATRIX_CELL_ROOT" work="$SETUP_MATRIX_CELL_WORK" public under_test prefix
    local old_python="${SETUP_MATRIX_CELL_DIR}/old-python"
    local -a tags=()

    if ! public="$(_setup_matrix_upgrade_last_public)"; then
        _setup_matrix_fail public-version 1 "${SETUP_MATRIX_REPO_ROOT}/release-notes/PUBLISHED names no version"
        return 1
    fi
    if ! under_test="$(_setup_matrix_upgrade_version_under_test)"; then
        _setup_matrix_fail version-under-test 1 "${SETUP_MATRIX_REPO_ROOT}/VERSION names no version"
        return 1
    fi
    printf 'last public version %s; version under test %s\n' "$public" "$under_test" >>"$SETUP_MATRIX_CELL_LOG"
    if ! semver_gt "$under_test" "$public"; then
        setup_matrix_cell_skip "the version under test ${under_test} is not newer than the last public version ${public}; there is nothing to upgrade from"
        return 0
    fi

    setup_matrix_assert "public-tag:${public}" \
        "the checkout holds no tag ${public} or *_${public} for the last line of release-notes/PUBLISHED" \
        _setup_matrix_upgrade_find_public_tag "$public" || return 1
    local public_tree="${work}/public-${public}"
    setup_matrix_assert public-tree "${_SETUP_MATRIX_PUBLIC_TAG}'s tree could not be extracted from the checkout" \
        _setup_matrix_upgrade_extract "$_SETUP_MATRIX_PUBLIC_TAG" "$public_tree" || return 1

    # The public install, one registered project, and its crontab.
    local repo="${work}/public-src" remote="${work}/public-remote.git"
    _setup_matrix_upgrade_public_step install-public bash "${public_tree}/install.sh" || return 1
    _setup_matrix_upgrade_public_step scratch-repo-public bash -c \
        'git init -q --bare "$1" && git init -q -b main "$2" && git -C "$2" commit -q --allow-empty -m "first commit" && git -C "$2" remote add origin "$1"' \
        _ "$remote" "$repo" || return 1
    _setup_matrix_upgrade_public_step create-project-public "${root}/scripts/create-project.sh" \
        --project "$SETUP_MATRIX_PUBLIC_PROJECT" --workflow-type release --dev-tree "$repo" --git-repo "$remote" || return 1
    _setup_matrix_upgrade_public_step install-crontab-public "${root}/scripts/install-crontab.sh" --wake-tier=small --yes || return 1
    setup_matrix_write_old_python_stub "$old_python" || return 1
    setup_matrix_assert crontab-path-old-python \
        "the crontab's managed PATH= line could not be made to lead with the old-python stub" \
        _setup_matrix_upgrade_lead_with_old_python "$old_python" || return 1
    cp -- "$SETUP_MATRIX_CRONTAB_TABLE" "${work}/crontab.before" || return 1
    _setup_matrix_upgrade_public_step kanban-status-public "${root}/scripts/kanban-status.sh" \
        --project "$SETUP_MATRIX_PUBLIC_PROJECT" || return 1
    setup_matrix_assert ship-posture-before "kanban-status.sh of the public install prints no Ship posture line" \
        _setup_matrix_upgrade_record_posture "$(_setup_matrix_last_probe_out kanban-status-public)" || return 1

    # The tree under test, tagged where the upgrade resolves its version.
    prefix="$(_setup_matrix_upgrade_branch_prefix)" || prefix=""
    tags=("$under_test")
    [[ -n "$prefix" ]] && tags+=("${prefix}${under_test}")
    local tree="${work}/under-test"
    setup_matrix_assert tree-under-test "the tree under test could not be made a tagged scratch repository" \
        _setup_matrix_upgrade_tree_under_test "$tree" "$under_test" "${tags[@]}" || return 1

    setup_matrix_probe upgrade 0 "${root}/scripts/upgrade.sh" "$under_test" --force --dev-tree "$tree" \
        "${SETUP_MATRIX_UPGRADE_FLAGS[@]}" || return 1
    cp -- "$SETUP_MATRIX_CRONTAB_TABLE" "${work}/crontab.after" 2>/dev/null || : >"${work}/crontab.after"

    setup_matrix_assert version-is-new "VERSION after the upgrade is not the version under test ${under_test}" \
        _setup_matrix_upgrade_version_is "$under_test" || return 1
    setup_matrix_assert crontab-path-new-python \
        "the crontab's managed PATH= line does not lead with a folder whose python3 is ${SETUP_MATRIX_PYTHON_FLOOR#v} or newer" \
        _setup_matrix_upgrade_path_leads_with_new_python "${work}/crontab.after" || return 1
    setup_matrix_assert crontab-other-lines-kept "the upgrade changed a crontab line other than the managed PATH= line" \
        _setup_matrix_upgrade_other_lines_kept "${work}/crontab.before" "${work}/crontab.after" || return 1
    setup_matrix_probe kanban-status-upgraded 0 "${root}/scripts/kanban-status.sh" \
        --project "$SETUP_MATRIX_PUBLIC_PROJECT" || return 1
    setup_matrix_assert ship-posture-unchanged "the upgrade changed ${SETUP_MATRIX_PUBLIC_PROJECT}'s ship posture" \
        _setup_matrix_upgrade_posture_unchanged "$(_setup_matrix_last_probe_out kanban-status-upgraded)" || return 1

    setup_matrix_probe_list || return 1
}

setup_matrix_register_cell upgrade-from-public setup_matrix_cell_upgrade_from_public \
    "the last public version installed from its tag, with one project and a crontab PATH line reaching the old-python stub, then upgrade.sh to the version under test"
