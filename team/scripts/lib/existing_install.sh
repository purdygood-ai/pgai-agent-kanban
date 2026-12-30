#!/usr/bin/env bash
# team/scripts/lib/existing_install.sh
# Helpers for laying a source tree over a kanban root that already holds an
# install: install.sh --force over a live root, and upgrade.sh.
#
# Source this file to get the functions below:
#   source "$(dirname "${BASH_SOURCE[0]}")/existing_install.sh"
#
# Functions
# ---------
#   existing_install_present <root>
#       Returns 0 when <root> holds a kanban install: a kanban.cfg, a VERSION
#       file or a scripts/ directory.
#
#   existing_install_pseudocron_tier <root>
#       Echoes small|medium|large from the first "# Tier: <x>" line of
#       <root>/pseudocron.cfg, or "none" when the file or the header is absent.
#
#   existing_install_orphans <root> <source_repo> <dir>...
#       Prints, one per line in sorted order, the root-relative path of every
#       file or symlink under <root>/<dir> (each <dir> a directory the caller
#       deposited from <source_repo>/team/<dir>, "docs" for the docs manifest
#       set, or "subagents" from <source_repo>/subagents) that the source tree
#       does not contain -- a file left
#       behind by another release. Never listed: Python bytecode and test
#       caches, scripts/cron-suggested.txt (install.sh renders it), and files
#       inside an operator plugin directory (workflows/<name>/ or
#       templates/project/<name>/ whose <name> the source tree does not ship).
#       A docs/ path counts as shipped when it is, or sits under, an entry of
#       <source_repo>/team/config/docs-manifest.txt that exists under
#       <source_repo>/docs/.
#
#   existing_install_move_aside <root> <ts> <rel>
#       Moves <root>/<rel> to <root>/retired/<ts>/<rel>, creating parents.
#       Never deletes and never overwrites: returns 1, moving nothing, when
#       the destination exists or the move fails. Restore by moving it back.

existing_install_present() {
    local root="$1" artifact
    [[ -d "$root" ]] || return 1
    for artifact in kanban.cfg VERSION scripts; do
        [[ -e "${root}/${artifact}" ]] && return 0
    done
    return 1
}

existing_install_pseudocron_tier() {
    local cfg="${1%/}/pseudocron.cfg" tier=""
    [[ -f "$cfg" ]] || { echo "none"; return 0; }
    tier="$(grep -iE '^[[:space:]]*#[[:space:]]*Tier:[[:space:]]*(small|medium|large)([[:space:]]|$)' "$cfg" \
        | head -1 \
        | sed -E 's/^[[:space:]]*#[[:space:]]*Tier:[[:space:]]*//' \
        | awk '{print tolower($1)}')" || true
    case "$tier" in
        small|medium|large) echo "$tier" ;;
        *) echo "none" ;;
    esac
}

# _existing_install_docs_entries <source_repo>: the docs manifest's entries.
_existing_install_docs_entries() {
    local manifest="$1/team/config/docs-manifest.txt" line
    [[ -f "$manifest" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        [[ -n "$line" ]] && printf '%s\n' "$line"
    done < "$manifest"
}

# _existing_install_shipped <source_repo> <rel> <docs entry>...
_existing_install_shipped() {
    local repo="$1" rel="$2" entry src
    shift 2
    if [[ "$rel" == docs/* ]]; then
        src="${repo}/${rel}"
        [[ -e "$src" || -L "$src" ]] || return 1
        for entry in "$@"; do
            [[ "$rel" == "docs/${entry}" || "$rel" == "docs/${entry}/"* ]] && return 0
        done
        return 1
    fi
    # subagents/ lies at the top of the source tree, as docs/ does.
    [[ "$rel" == subagents/* ]] && src="${repo}/${rel}" || src="${repo}/team/${rel}"
    [[ -e "$src" || -L "$src" ]]
}

# _existing_install_exempt <source_repo> <rel>
_existing_install_exempt() {
    local repo="$1" rel="$2" plugin_root rest
    [[ "$rel" == "scripts/cron-suggested.txt" ]] && return 0
    for plugin_root in workflows templates/project; do
        [[ "$rel" == "${plugin_root}/"*/* ]] || continue
        rest="${rel#"${plugin_root}/"}"
        [[ -e "${repo}/team/${plugin_root}/${rest%%/*}" ]] || return 0
    done
    return 1
}

existing_install_orphans() {
    local root="${1%/}" repo="${2%/}" dir path rel
    shift 2
    local -a docs_entries=()
    mapfile -t docs_entries < <(_existing_install_docs_entries "$repo")
    for dir in "$@"; do
        # A symlinked or missing directory is not scanned: what it points at
        # is not a tree the caller laid down.
        [[ -d "${root}/${dir}" && ! -L "${root}/${dir}" ]] || continue
        while IFS= read -r -d '' path; do
            rel="${path#"${root}/"}"
            _existing_install_exempt "$repo" "$rel" && continue
            _existing_install_shipped "$repo" "$rel" "${docs_entries[@]+"${docs_entries[@]}"}" && continue
            printf '%s\n' "$rel"
        done < <(find "${root}/${dir}" \( -name __pycache__ -o -name '*.pyc' -o -name .pytest_cache \) -prune \
                   -o \( -type f -o -type l \) -print0 2>/dev/null | LC_ALL=C sort -z)
    done
}

existing_install_move_aside() {
    local root="${1%/}" ts="$2" rel="$3"
    local dest="${root}/retired/${ts}/${rel}"
    [[ -e "$dest" || -L "$dest" ]] && return 1
    mkdir -p "$(dirname "$dest")" || return 1
    mv -- "${root}/${rel}" "$dest" || return 1
    return 0
}
