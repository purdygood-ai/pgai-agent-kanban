#!/usr/bin/env bash
# team/scripts/lib/crontab_python_path.sh
#
# Reads and repairs the crontab PATH line the kanban's cron jobs take their
# python3 from. Each cron job sources its root's shell-env and runs the
# first python3 on the PATH that leaves: when shell-env puts none first, the
# one that PATH line reaches first. Source it; sourcing defines the
# functions below and the folder they find pp_run_ops.sh in, nothing else.
# No crontab is read or written here: the caller passes the crontab text on
# stdin.
#
#   crontab_tier_header
#       Prints small, medium or large from the first "# Tier: <x>" line of
#       the crontab text on stdin, or nothing.
#
#   crontab_kanban_job_path <kanban_root>
#       For the first kanban job line of <kanban_root> on stdin, prints one
#       tab-separated line:
#         <line> <in_block> <path>
#       <line> is the number of the PATH= assignment in force for that job
#       (0 when there is none and cron's default /usr/bin:/bin applies),
#       <in_block> is 1 when that assignment sits inside the managed block
#       install-crontab.sh writes for <kanban_root> ("# BEGIN
#       pgai-agent-kanban managed block: <kanban_root>" ... "# END ..."),
#       else 0, and <path> is its value with surrounding quotes removed.
#       Returns 1, printing nothing, when the crontab has no such line.
#       Which lines are the root's kanban jobs is the rule of
#       pgai_agent_kanban.container.lifecycle's crontab_job_lines, asked
#       through its crontab-job-lines verb: a line that runs a wake, sweep
#       or cleanup script under <kanban_root>/scripts/, the root written
#       out, quoted ("<root>"/scripts/...), through $HOME, ~ or a variable
#       the crontab sets above the line, or changed into first
#       (cd <root> && bash scripts/wake-batch.sh). A comment, another
#       root's line and a line naming no job script do not count. When that
#       module cannot run (no python3 able to import it), the first job line
#       holding the text <kanban_root>/scripts/ is taken instead.
#
#   crontab_kanban_job_lines <kanban_root>
#       Prints the line number of each kanban job line of <kanban_root> in
#       the crontab text on stdin, one per line in file order, by the rule
#       crontab_kanban_job_path names. Returns 3 when there is none, any
#       other non-zero status, printing nothing, when the module could not
#       run.
#
#   crontab_path_line_prepend <line> <dir>
#       Prints the crontab text on stdin with line <line> -- a PATH=
#       assignment -- rewritten as PATH=<dir>:<old value>, any other <dir>
#       entry dropped from the old value. Every other line is printed
#       byte-for-byte.
#
#   crontab_job_python <kanban_root> <cron_path>
#       Judges the python3 a kanban cron job runs: in a subshell, PATH is set
#       to <cron_path> (the crontab PATH value in force), <kanban_root>/
#       shell-env is sourced over it when present (as every entry point does
#       through env_bootstrap.sh), and the first python3 on the resulting
#       PATH is version-checked. Prints one tab-separated line:
#         <version> <decider> <python3>
#       <version> is X.Y.Z (0.0.0 when there is no python3 or it reports
#       none), <decider> is "shell-env" when shell-env changed which python3
#       is first, else "PATH line", and <python3> is that python3's path
#       (empty when there is none). Returns 0 when it is 3.12 or newer, else
#       1. Needs pgai_python_version_found (python_version_guard.sh) defined.
#       Nothing shell-env sets reaches the caller.
#
#   crontab_job_env_path <kanban_root> <cron_path>
#       Prints the PATH a kanban cron job runs with: <cron_path> (the
#       crontab PATH value in force) with <kanban_root>/shell-env sourced
#       over it when present -- the PATH crontab_job_python judges python3
#       on. Works for any starting PATH, so the bundled scheduler's
#       environment is judged the same way. Nothing shell-env sets reaches
#       the caller. Status 0.
#
#   crontab_python_remedy <kanban_root> <tier>
#       Prints the command that reinstalls the managed crontab block with a
#       3.12+ python3 folder leading its PATH line: install-crontab.sh for
#       <tier> (small, medium or large; anything else reads as small), after
#       sourcing <kanban_root>/shell-env when that file exists, since
#       install-crontab.sh takes the folder from its own PATH.
#
# Example:
#   where="$(crontab -l | crontab_kanban_job_path "$HOME/pgai_agent_kanban")"
#   IFS=$'\t' read -r line in_block path <<< "$where"

crontab_tier_header() {
    awk '
        tolower($0) ~ /^[ \t]*#[ \t]*tier:[ \t]*(small|medium|large)/ {
            line = tolower($0)
            sub(/^[ \t]*#[ \t]*tier:[ \t]*/, "", line)
            match(line, /^(small|medium|large)/)
            print substr(line, RSTART, RLENGTH)
            exit
        }'
}

# The folder holding this file, and pp_run_ops.sh beside it.
_CRONTAB_PYTHON_PATH_LIB="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

crontab_kanban_job_lines() {
    local root="$1" found line
    found="$(
        # shellcheck source=pp_run_ops.sh
        source "${_CRONTAB_PYTHON_PATH_LIB}/pp_run_ops.sh" >/dev/null 2>&1 || exit 1
        PYTHONPATH="$(pp_pythonpath)" python3 -P -m pgai_agent_kanban.container.lifecycle \
            crontab-job-lines --kanban-root "$root" 2>/dev/null
    )" || return $?
    while IFS= read -r line; do
        printf '%s\n' "${line%%$'\t'*}"
    done <<<"$found"
}

crontab_kanban_job_path() {
    local root="${1%/}" text job_line="" status=0
    local begin_marker="# BEGIN pgai-agent-kanban managed block: ${root}"
    local end_marker="# END pgai-agent-kanban managed block: ${root}"
    text="$(cat)"
    job_line="$(crontab_kanban_job_lines "$root" <<<"$text")" || status=$?
    job_line="${job_line%%$'\n'*}"
    case "$status" in
        0) [[ "$job_line" =~ ^[0-9]+$ ]] || job_line="" ;;
        3) return 1 ;;
        *) job_line="" ;;
    esac
    awk -v root="$root" -v target="$job_line" -v begin_marker="$begin_marker" -v end_marker="$end_marker" '
        function norm(s) {
            gsub(/[ \t]+/, " ", s); sub(/^ /, "", s); sub(/ $/, "", s)
            return tolower(s)
        }
        function unquote(s) {
            sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s)
            if (s ~ /^".*"$/ || s ~ /^\047.*\047$/) s = substr(s, 2, length(s) - 2)
            return s
        }
        BEGIN {
            norm_begin = norm(begin_marker); norm_end = norm(end_marker)
            path_line = 0; path_in_block = 0; path_value = "/usr/bin:/bin"
        }
        {
            n = norm($0)
            if (n == norm_begin) { in_block = 1; next }
            if (n == norm_end) { in_block = 0; next }
            if ($0 ~ /^[ \t]*(#|$)/) next
            if ($0 ~ /^[ \t]*PATH[ \t]*=/) {
                value = $0
                sub(/^[ \t]*PATH[ \t]*=/, "", value)
                path_line = NR; path_in_block = in_block ? 1 : 0; path_value = unquote(value)
                next
            }
            if ($0 ~ /^[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*=/) next
            if (target != "" ? NR == target + 0 : index($0, root "/scripts/") > 0) {
                printf "%d\t%d\t%s\n", path_line, path_in_block, path_value
                found = 1
                exit
            }
        }
        END { exit found ? 0 : 1 }' <<<"$text"
}

crontab_path_line_prepend() {
    local line="$1" dir="$2"
    awk -v target="$line" -v dir="$dir" '
        NR == target {
            value = $0
            sub(/^[ \t]*PATH[ \t]*=[ \t]*/, "", value)
            sub(/[ \t]+$/, "", value)
            if (value ~ /^".*"$/ || value ~ /^\047.*\047$/) value = substr(value, 2, length(value) - 2)
            count = split(value, parts, ":")
            out = dir
            for (i = 1; i <= count; i++)
                if (parts[i] != "" && parts[i] != dir) out = out ":" parts[i]
            print "PATH=" out
            next
        }
        { print }'
}

# Source <root>/shell-env, when present, into the current shell -- the step
# every kanban entry point takes (env_bootstrap.sh). Callers run it in a
# subshell so nothing it sets leaks out.
_crontab_source_shell_env() {
    local root="$1"
    if [[ -f "${root}/shell-env" ]]; then
        set +u
        # shellcheck source=/dev/null
        source "${root}/shell-env" >/dev/null 2>&1 </dev/null
    fi
    hash -r
}

crontab_job_env_path() {
    local root="${1%/}" cron_path="$2"
    (
        PATH="$cron_path"
        _crontab_source_shell_env "$root"
        printf '%s\n' "$PATH"
    )
}

crontab_job_python() {
    local root="${1%/}" cron_path="$2"
    (
        local line_bin bin ver decider="PATH line" status=0
        PATH="$cron_path"
        line_bin="$(type -P python3 2>/dev/null)" || line_bin=""
        _crontab_source_shell_env "$root"
        bin="$(type -P python3 2>/dev/null)" || bin=""
        [[ "$bin" == "$line_bin" ]] || decider="shell-env"
        ver="$(pgai_python_version_found 2>/dev/null)" || status=1
        printf '%s\t%s\t%s\n' "${ver:-0.0.0}" "$decider" "$bin"
        exit "$status"
    )
}

crontab_python_remedy() {
    local root="${1%/}" tier="${2:-small}"
    case "$tier" in
        small | medium | large) ;;
        *) tier="small" ;;
    esac
    local cmd
    cmd="$(printf '%q' "${root}/scripts/install-crontab.sh") --wake-tier ${tier} --yes"
    if [[ -f "${root}/shell-env" ]]; then
        cmd="source $(printf '%q' "${root}/shell-env") && ${cmd}"
    fi
    printf '%s\n' "$cmd"
}
