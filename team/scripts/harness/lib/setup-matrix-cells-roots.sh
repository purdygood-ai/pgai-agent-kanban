#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-roots.sh
#
# The kanban-root cells of harness/setup-matrix-check.sh: where an install
# lives and how many there are.
#
#   space-in-root   The cell's home, kanban root and dev tree paths each hold
#                   a space. After install.sh, install-crontab.sh installs the
#                   small tier into the cell's crontab; then every job line of
#                   that crontab and of the install's scripts/cron-suggested.txt
#                   must parse under /bin/sh -n -c with its first word the full
#                   path of a script in the root. Then the probe list, then a
#                   dashboard whose every pane has reported armed.
#   two-installs    A second install, with --no-system-cron, in the same home
#                   and temp root as the first, with a project of its own. The
#                   probe list runs on the first. A real cleanup.sh of each
#                   root leaves the other root's project temp subtree, locks
#                   and task folders unchanged; the second's dashboard/kill.sh
#                   is refused for the first's session and leaves it running
#                   when it kills its own; why.sh run from either root's
#                   folder, with no root exported, reports that root's own
#                   project and not the other's.
#
# A failing crontab job line is named in the cell's FAIL line as the probe
# cron-job-line:<file>:<line number>, <file> being "crontab" (the cell's
# crontab table) or the installed path relative to the root
# (scripts/cron-suggested.txt, which install.sh writes line for line from
# team/scripts/cron-suggested.template.txt).

[[ -n "${_SETUP_MATRIX_CELLS_ROOTS_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_ROOTS_SH_LOADED=1

# The second install's folder name (under the cell's home), its project and
# its dashboard session.
SETUP_MATRIX_SECOND_ROOT_NAME="pgai_agent_kanban_second"
SETUP_MATRIX_SECOND_PROJECT="matrix-second"
SETUP_MATRIX_DASHBOARD_SESSION="pgai-kanban-dashboard"
SETUP_MATRIX_SECOND_DASHBOARD_SESSION="pgai-kanban-dashboard-second"

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# _setup_matrix_roots_move_home <new home>
# Moves the cell's (still empty but for .gitconfig) home to <new home> and
# runs the cell's commands from there. Records the cell's environment again,
# so the cell log's last cell-env lines are the ones its probes see.
_setup_matrix_roots_move_home() {
    local home="$1"
    mkdir -p "$home" || return 1
    mv -- "${SETUP_MATRIX_CELL_HOME}/.gitconfig" "${home}/.gitconfig" || return 1
    rmdir -- "$SETUP_MATRIX_CELL_HOME" 2>/dev/null || true
    SETUP_MATRIX_CELL_HOME="$home"
    SETUP_MATRIX_CELL_CWD="$home"
}

# _setup_matrix_roots_dashboard_create <probe> <session>
# dashboard/create.sh of the current root on a terminal, on the cell's tmux.
_setup_matrix_roots_dashboard_create() {
    local probe="$1" session="$2"
    setup_matrix_probe "$probe" 0 \
        "${SETUP_MATRIX_REPO_ROOT}/team/scripts/harness/lib/setup-matrix-terminal.sh" \
        "${SETUP_MATRIX_CELL_ROOT}/scripts/dashboard/create.sh" --session "$session"
}

# Whether the cell's tmux server holds a session named $1.
_setup_matrix_roots_session_live() {
    if setup_matrix_cell_exec tmux has-session -t "=${1}" </dev/null 2>/dev/null; then
        echo "tmux session ${1} is on the cell's server"
        return 0
    fi
    echo "no tmux session ${1} on the cell's server"
    return 1
}

_setup_matrix_roots_session_gone() {
    ! _setup_matrix_roots_session_live "$1"
}

# ---------------------------------------------------------------------------
# space-in-root
# ---------------------------------------------------------------------------

# _setup_matrix_roots_job_first_word <command>
# The first word of a crontab job's command as a shell splits it (quotes
# removed); xargs applies the same quoting rules and runs nothing but printf.
_setup_matrix_roots_job_first_word() {
    printf '%s\n' "$1" | xargs -n1 printf '%s\n' 2>/dev/null | sed -n 1p
}

# _setup_matrix_roots_check_cron_file <label> <file>
# Every job line of <file> parses under /bin/sh -n -c, and its first word is
# the full path of an executable inside the cell's kanban root. Comment,
# blank and NAME=value lines are not job lines. A file with no job line
# fails too: an installed crontab always has some. The first bad line
# fails the cell as cron-job-line:<label>:<line number>.
_setup_matrix_roots_check_cron_file() {
    local label="$1" file="$2" root="$SETUP_MATRIX_CELL_ROOT"
    local n=0 jobs=0 line cmd word err

    printf '\n=== assert cron-job-lines %s (%s)\n' "$label" "$file" >>"$SETUP_MATRIX_CELL_LOG"
    if [[ ! -f "$file" ]]; then
        _setup_matrix_fail "cron-job-line:${label}" 1 "${file} does not exist"
        return 1
    fi
    while IFS= read -r line || [[ -n "$line" ]]; do
        n=$((n + 1))
        line="${line%$'\r'}"
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        [[ "$line" =~ ^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*[[:space:]]*= ]] && continue
        if [[ "$line" =~ ^[[:space:]]*@[A-Za-z]+[[:space:]]+(.*)$ ]]; then
            cmd="${BASH_REMATCH[1]}"
        elif [[ "$line" =~ ^[[:space:]]*([^[:space:]]+[[:space:]]+){5}(.*)$ ]]; then
            cmd="${BASH_REMATCH[2]}"
        else
            _setup_matrix_fail "cron-job-line:${label}:${n}" 1 "line ${n} is neither a comment, a setting nor a job: ${line}"
            return 1
        fi
        jobs=$((jobs + 1))
        if ! err="$(/bin/sh -n -c "$cmd" 2>&1)"; then
            _setup_matrix_fail "cron-job-line:${label}:${n}" 1 \
                "line ${n} does not parse under /bin/sh -n -c (${err//$'\n'/ }): ${line}"
            return 1
        fi
        word="$(_setup_matrix_roots_job_first_word "$cmd")"
        if [[ "$word" != "${root}/"* || ! -f "$word" || ! -x "$word" ]]; then
            _setup_matrix_fail "cron-job-line:${label}:${n}" 1 \
                "line ${n}'s first word '${word}' is not the full path of a script in ${root}: ${line}"
            return 1
        fi
        printf 'line %s: ok, runs %s\n' "$n" "$word" >>"$SETUP_MATRIX_CELL_LOG"
    done <"$file"
    if [[ "$jobs" -eq 0 ]]; then
        _setup_matrix_fail "cron-job-line:${label}" 1 "${file} holds no job line"
        return 1
    fi
    printf -- '--- ok (%s job lines)\n' "$jobs" >>"$SETUP_MATRIX_CELL_LOG"
}

# _setup_matrix_roots_panes_armed <session>
# Every pane of <session> on the cell's tmux server has written its armed
# marker (lib/pane_readiness.sh: <root>/logs/dashboard/armed/<session>/<label>,
# holding the pane's id).
_setup_matrix_roots_panes_armed() {
    local session="$1" armed="${SETUP_MATRIX_CELL_ROOT}/logs/dashboard/armed/${1}"
    local marker id pane panes=0 unarmed=0
    local -A marked=()
    if [[ ! -d "$armed" ]]; then
        echo "no armed-marker folder ${armed}"
        return 1
    fi
    for marker in "$armed"/*; do
        [[ -f "$marker" ]] || continue
        id=""
        IFS= read -r id <"$marker" || true
        [[ -n "$id" ]] && marked["$id"]="${marker##*/}"
    done
    while IFS= read -r pane; do
        [[ -n "$pane" ]] || continue
        panes=$((panes + 1))
        if [[ -z "${marked[$pane]:-}" ]]; then
            echo "pane ${pane} has no armed marker"
            unarmed=$((unarmed + 1))
        fi
    done < <(setup_matrix_cell_exec tmux list-panes -s -t "=${session}" -F '#{pane_id}' </dev/null 2>/dev/null)
    echo "${panes} pane(s) in ${session}, ${#marked[@]} armed marker(s), ${unarmed} pane(s) unarmed"
    [[ "$panes" -gt 0 && "$unarmed" -eq 0 ]]
}

setup_matrix_cell_space_in_root() {
    _setup_matrix_roots_move_home "${SETUP_MATRIX_CELL_DIR}/scratch home" || return 1
    SETUP_MATRIX_CELL_ROOT="${SETUP_MATRIX_CELL_HOME}/pgai kanban"
    SETUP_MATRIX_CELL_WORK="${SETUP_MATRIX_CELL_DIR}/dev trees"
    mkdir -p "$SETUP_MATRIX_CELL_WORK" || return 1
    setup_matrix_cell_record_env

    setup_matrix_probe_install || return 1
    # install.sh leaves the crontab alone for a root under a test folder
    # (its temp-target guard); install-crontab.sh is what it runs otherwise.
    setup_matrix_probe install-crontab 0 "${SETUP_MATRIX_CELL_ROOT}/scripts/install-crontab.sh" \
        --wake-tier=small --yes || return 1
    _setup_matrix_roots_check_cron_file crontab "$SETUP_MATRIX_CRONTAB_TABLE" || return 1
    _setup_matrix_roots_check_cron_file scripts/cron-suggested.txt \
        "${SETUP_MATRIX_CELL_ROOT}/scripts/cron-suggested.txt" || return 1

    setup_matrix_probe_list || return 1

    local session="$SETUP_MATRIX_DASHBOARD_SESSION"
    _setup_matrix_roots_dashboard_create dashboard-create-armed "$session" || return 1
    setup_matrix_assert dashboard-panes-armed "a dashboard pane never reported armed" \
        _setup_matrix_roots_panes_armed "$session" || return 1
    setup_matrix_probe dashboard-kill-armed 0 "${SETUP_MATRIX_CELL_ROOT}/scripts/dashboard/kill.sh" \
        --session "$session" || return 1
}

# ---------------------------------------------------------------------------
# two-installs
# ---------------------------------------------------------------------------

# _setup_matrix_roots_state <root> <project>
# What another install's cleanup must not change: the project's temp subtree,
# the root's locks folder, and the project's locks and tasks folders. One
# "<part> <type> <path>" line per entry and an md5 line per file.
_setup_matrix_roots_state() {
    local root="$1" project="$2" part dir
    local -a parts=(
        "temp-subtree=${SETUP_MATRIX_CELL_TEMP}/projects/${project}"
        "root-locks=${root}/locks"
        "project-locks=${root}/projects/${project}/locks"
        "tasks=${root}/projects/${project}/tasks"
    )
    for part in "${parts[@]}"; do
        dir="${part#*=}"
        part="${part%%=*}"
        if [[ ! -d "$dir" ]]; then
            echo "${part} absent ${dir}"
            continue
        fi
        (
            cd "$dir" || exit 1
            find . -printf "${part} %y %p\n" | LC_ALL=C sort
            find . -type f -exec md5sum {} + | LC_ALL=C sort | sed "s/^/${part} md5 /"
        )
    done
}

# _setup_matrix_roots_snapshot <file> <root> <project>
# Records the state above, and fails when the project's temp subtree or task
# folder is absent (an unchanged absence proves nothing).
_setup_matrix_roots_snapshot() {
    local file="$1" root="$2" project="$3"
    _setup_matrix_roots_state "$root" "$project" >"$file" || return 1
    if grep -E '^(temp-subtree|tasks) absent ' "$file"; then
        return 1
    fi
    echo "recorded $(wc -l <"$file") line(s) of ${project}'s state in ${root}"
}

# _setup_matrix_roots_unchanged <file> <root> <project>
_setup_matrix_roots_unchanged() {
    local file="$1" root="$2" project="$3"
    if diff -u "$file" <(_setup_matrix_roots_state "$root" "$project"); then
        echo "${project}'s temp subtree, locks and task folders in ${root} are unchanged"
        return 0
    fi
    return 1
}

# _setup_matrix_roots_why_names <own project> <other project> <why output>
# The why.sh output reports <own project> and does not mention <other project>.
_setup_matrix_roots_why_names() {
    local own="$1" other="$2" out="$3"
    cat -- "$out"
    grep -q -E "^${own}:" "$out" || { echo "why.sh does not report ${own}"; return 1; }
    if grep -q -E "(^|[^A-Za-z0-9_-])${other}([^A-Za-z0-9_-]|$)" "$out"; then
        echo "why.sh mentions ${other}, the other install's project"
        return 1
    fi
}

# The second install's project: a scratch repository and bare remote, then
# create-project.sh, init-project-git-repo.sh, intake.sh and one PM wake, so
# it has a temp subtree, locks and a task folder of its own.
_setup_matrix_roots_second_project() {
    local root="$SETUP_MATRIX_CELL_ROOT" project="$SETUP_MATRIX_SECOND_PROJECT"
    local repo="${SETUP_MATRIX_CELL_WORK}/second-src" remote="${SETUP_MATRIX_CELL_WORK}/second-remote.git"
    local intake="${SETUP_MATRIX_CELL_WORK}/second-intake/${SETUP_MATRIX_PROJECT_VERSION}-matrix-second.md"

    mkdir -p "$(dirname "$intake")" || return 1
    _setup_matrix_write_requirements "$intake"
    setup_matrix_probe scratch-repo-second 0 bash -c \
        'git init -q --bare "$1" && git init -q -b main "$2" && git -C "$2" commit -q --allow-empty -m "first commit" && git -C "$2" remote add origin "$1"' \
        _ "$remote" "$repo" || return 1
    setup_matrix_probe create-project-second 0 "${root}/scripts/create-project.sh" --project "$project" \
        --workflow-type release --dev-tree "$repo" --git-repo "$remote" || return 1
    setup_matrix_probe init-project-git-repo-second 0 "${root}/scripts/init-project-git-repo.sh" \
        --project "$project" || return 1
    setup_matrix_probe intake-second 0 "${root}/scripts/intake.sh" --project "$project" --file "$intake" || return 1
    setup_matrix_probe wake-pm-second 0 "${root}/scripts/wake.sh" --agent=pm || return 1
}

setup_matrix_cell_two_installs() {
    local first="$SETUP_MATRIX_CELL_ROOT" second="${SETUP_MATRIX_CELL_HOME}/${SETUP_MATRIX_SECOND_ROOT_NAME}"
    local project="$SETUP_MATRIX_PROJECT" second_project="$SETUP_MATRIX_SECOND_PROJECT"
    local session="$SETUP_MATRIX_DASHBOARD_SESSION" second_session="$SETUP_MATRIX_SECOND_DASHBOARD_SESSION"
    local snaps="${SETUP_MATRIX_CELL_DIR}/snapshots"
    mkdir -p "$snaps" || return 1

    setup_matrix_probe_install || return 1
    SETUP_MATRIX_CELL_ROOT="$second"
    setup_matrix_probe install-second 0 bash "${SETUP_MATRIX_REPO_ROOT}/install.sh" --no-system-cron || return 1
    SETUP_MATRIX_CELL_ROOT="$first"
    setup_matrix_probe_list || return 1
    SETUP_MATRIX_CELL_ROOT="$second"
    _setup_matrix_roots_second_project || return 1

    # A real cleanup.sh of each root leaves the other's state as it was.
    setup_matrix_assert second-state-recorded "the second install's project has no temp subtree or task folder" \
        _setup_matrix_roots_snapshot "${snaps}/second.state" "$second" "$second_project" || return 1
    SETUP_MATRIX_CELL_ROOT="$first"
    setup_matrix_probe cleanup-first 0 "${first}/scripts/cleanup/cleanup.sh" || return 1
    setup_matrix_assert second-unchanged-by-first-cleanup \
        "cleanup.sh of the first root changed the second root's project temp subtree, locks or task folders" \
        _setup_matrix_roots_unchanged "${snaps}/second.state" "$second" "$second_project" || return 1
    setup_matrix_assert first-state-recorded "the first install's project has no temp subtree or task folder" \
        _setup_matrix_roots_snapshot "${snaps}/first.state" "$first" "$project" || return 1
    SETUP_MATRIX_CELL_ROOT="$second"
    setup_matrix_probe cleanup-second 0 "${second}/scripts/cleanup/cleanup.sh" || return 1
    setup_matrix_assert first-unchanged-by-second-cleanup \
        "cleanup.sh of the second root changed the first root's project temp subtree, locks or task folders" \
        _setup_matrix_roots_unchanged "${snaps}/first.state" "$first" "$project" || return 1

    # One dashboard per install on the cell's tmux server; the second's
    # kill.sh never takes the first's session.
    SETUP_MATRIX_CELL_ROOT="$first"
    _setup_matrix_roots_dashboard_create dashboard-create-first "$session" || return 1
    SETUP_MATRIX_CELL_ROOT="$second"
    _setup_matrix_roots_dashboard_create dashboard-create-second "$second_session" || return 1
    setup_matrix_probe dashboard-kill-refused 1 "${second}/scripts/dashboard/kill.sh" --session "$session" || return 1
    setup_matrix_assert kill-refusal-names-other-install \
        "the second install's kill.sh did not refuse the first's session as another install's" \
        grep -F 'dashboard_kill.session_of_another_install' "$(_setup_matrix_last_probe_out dashboard-kill-refused)" \
        || return 1
    setup_matrix_assert first-session-survives-refused-kill "the first install's session is gone after the refused kill" \
        _setup_matrix_roots_session_live "$session" || return 1
    setup_matrix_probe dashboard-kill-second 0 "${second}/scripts/dashboard/kill.sh" --session "$second_session" \
        || return 1
    setup_matrix_assert second-session-gone "the second install's session outlived its own kill.sh" \
        _setup_matrix_roots_session_gone "$second_session" || return 1
    setup_matrix_assert first-session-survives-second-kill \
        "the second install's kill.sh of its own session took the first's too" \
        _setup_matrix_roots_session_live "$session" || return 1
    SETUP_MATRIX_CELL_ROOT="$first"
    setup_matrix_probe dashboard-kill-first 0 "${first}/scripts/dashboard/kill.sh" --session "$session" || return 1
    setup_matrix_assert first-session-gone "the first install's session outlived its own kill.sh" \
        _setup_matrix_roots_session_gone "$session" || return 1

    # A command run from a root's own folder, with no root exported, acts on
    # that install.
    SETUP_MATRIX_CELL_EXPORT_ROOT=0
    SETUP_MATRIX_CELL_CWD="$second"
    setup_matrix_probe why-from-second-folder 2 ./scripts/why.sh || return 1
    setup_matrix_assert second-folder-acts-on-second-install \
        "why.sh run from the second root's folder did not report the second install's project alone" \
        _setup_matrix_roots_why_names "$second_project" "$project" \
        "$(_setup_matrix_last_probe_out why-from-second-folder)" || return 1
    SETUP_MATRIX_CELL_CWD="$first"
    setup_matrix_probe why-from-first-folder 2 ./scripts/why.sh || return 1
    setup_matrix_assert first-folder-acts-on-first-install \
        "why.sh run from the first root's folder did not report the first install's project alone" \
        _setup_matrix_roots_why_names "$project" "$second_project" \
        "$(_setup_matrix_last_probe_out why-from-first-folder)" || return 1
    SETUP_MATRIX_CELL_EXPORT_ROOT=1
    SETUP_MATRIX_CELL_CWD="$SETUP_MATRIX_CELL_HOME"
}

setup_matrix_register_cell space-in-root setup_matrix_cell_space_in_root \
    "kanban root, home and dev tree paths each hold a space"
setup_matrix_register_cell two-installs setup_matrix_cell_two_installs \
    "a second install, --no-system-cron, in the same home and temp root"
