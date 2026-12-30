#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-interpreter.sh
#
# The interpreter cells of harness/setup-matrix-check.sh: what a command
# finds on PATH and in its settings files, rather than where the install
# lives or how the command is started.
#
#   cron-path           After install.sh, install-crontab.sh installs the small
#                       tier into the cell's crontab, and the crontab's PATH=
#                       line is rewritten without the stub folder (and without
#                       any other folder holding a provider tool), so the
#                       provider stub is on the shell PATH and not on the
#                       crontab's. The probe list then runs with
#                       provider-status.sh expected to exit 3; afterwards its
#                       output must not say ready and must name the tool as
#                       not on the scheduler's PATH.
#   old-python          After install.sh and the project probes (on the
#                       host's python3), a python3 stub reporting 3.9.18 goes
#                       first on PATH. Then every verb the operator verb
#                       manifest's reader (team/scripts/lib/operator_verb_manifest.sh)
#                       returns, the wake, the OVERWATCH sweep,
#                       cleanup/cleanup.sh and cleanup/cleanup_logs.sh each
#                       run once: each must exit non-zero, print the
#                       python_version_guard.too_old error contract exactly
#                       once, print no other error contract (no other
#                       "error:   <key>" line) and no Traceback. Every command
#                       runs, and the cell log lists each one ("old-python
#                       <command> exit <N> too_old <yes|no> traceback <yes|no>
#                       <ok|FAIL (<reason>)>", the reason naming any other
#                       error key, or how many times the refusal was printed);
#                       the cell fails naming the first command that did not
#                       refuse.
#   commented-settings  After install.sh, every key line of the install's
#                       kanban.cfg and of its project.cfg template
#                       (config/project.cfg_example, which create-project.sh
#                       copies) gets a trailing " # note" and both files are
#                       saved with CRLF line ends. The probe list must pass;
#                       then, for each key of kanban.cfg, the template and the
#                       project's project.cfg, read_ini (the install's
#                       scripts/lib/ini_parser.sh) and the Python reader
#                       (the pgai_agent_kanban.lib.ini module's get command,
#                       line and parsed reader, run through the install's
#                       pp_run_ops.sh) must
#                       return the same value. The cell log lists every key
#                       ("setting <file> [<section>] <key> bash=<v>
#                       python-line=<v> python-parsed=<v> <ok|FAIL>"); the cell
#                       fails naming the first key whose values differ. The
#                       provider stubs' logs must also hold at least one
#                       dispatch and no dispatch carrying the note as an
#                       argument (a "--model '# note'" the wake read from an
#                       empty, annotated key); the cell fails as
#                       dispatch-carries-no-note when one does.
#
# The old-python stub is built by setup_matrix_write_old_python_stub <folder>,
# callable from any cell: it writes <folder>/python3 and <folder>/python3.9.

[[ -n "${_SETUP_MATRIX_CELLS_INTERPRETER_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_INTERPRETER_SH_LOADED=1

# The provider tools the cron-path cell keeps off the crontab PATH line.
SETUP_MATRIX_PROVIDER_TOOLS=(claude codex)

# The version the old-python stub reports.
SETUP_MATRIX_OLD_PYTHON_VERSION="3.9.18"

# The refusal every command must print under the old python3.
SETUP_MATRIX_TOO_OLD_KEY="python_version_guard.too_old"

# The inline comment the commented-settings cell appends to every key line.
SETUP_MATRIX_SETTING_NOTE=" # note"

# ---------------------------------------------------------------------------
# cron-path
# ---------------------------------------------------------------------------

# _setup_matrix_interpreter_holds_provider <folder>
# Whether <folder> holds an executable provider tool.
_setup_matrix_interpreter_holds_provider() {
    local tool
    for tool in "${SETUP_MATRIX_PROVIDER_TOOLS[@]}"; do
        [[ -f "${1}/${tool}" && -x "${1}/${tool}" ]] && return 0
    done
    return 1
}

# _setup_matrix_interpreter_trim_cron_path
# Rewrites every PATH= line of the cell's crontab table without the stub
# folder or any other folder holding a provider tool, and checks the result:
# the crontab has a PATH= line that no longer names the stub folder, and the
# stub folder stays first on the shell PATH a cell's commands see.
_setup_matrix_interpreter_trim_cron_path() {
    local table="$SETUP_MATRIX_CRONTAB_TABLE" stubs="$SETUP_MATRIX_CELL_STUBS"
    local line entry kept lines=0
    local -a out=() entries=()
    [[ -f "$table" ]] || { echo "no crontab table ${table}"; return 1; }
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" =~ ^[[:space:]]*PATH[[:space:]]*= ]]; then
            lines=$((lines + 1))
            echo "crontab before: ${line}"
            kept=""
            IFS=':' read -r -a entries <<<"${line#*=}"
            for entry in "${entries[@]}"; do
                [[ -z "$entry" || "$entry" == "$stubs" ]] && continue
                _setup_matrix_interpreter_holds_provider "$entry" && continue
                kept="${kept:+${kept}:}${entry}"
            done
            line="PATH=${kept}"
            echo "crontab after:  ${line}"
        fi
        out+=("$line")
    done <"$table"
    [[ "$lines" -gt 0 ]] || { echo "the crontab holds no PATH= line"; return 1; }
    printf '%s\n' "${out[@]}" >"$table" || return 1

    local shell_path
    shell_path="$(setup_matrix_cell_exec printenv PATH </dev/null)" || return 1
    echo "shell PATH: ${shell_path}"
    [[ "$shell_path" == "${stubs}:"* ]] || { echo "the stub folder is not first on the shell PATH"; return 1; }
    if grep -E '^[[:space:]]*PATH[[:space:]]*=' "$table" | grep -q -F "$stubs"; then
        echo "the stub folder is still on the crontab PATH line"
        return 1
    fi
    echo "the provider stub is on the shell PATH and not on the crontab PATH line"
}

# _setup_matrix_interpreter_probe_out <probe>
# The output file of the last run of <probe> in this cell.
_setup_matrix_interpreter_probe_out() {
    local name="${1//[^A-Za-z0-9_.-]/_}" file found=""
    for file in "${SETUP_MATRIX_CELL_PROBES}"/[0-9]*-"${name}".out; do
        [[ -f "$file" ]] && found="$file"
    done
    printf '%s\n' "$found"
}

# _setup_matrix_interpreter_not_ready <provider-status output>
# provider-status.sh's report does not call the active provider "(ready)",
# and names a tool as "(not on the scheduler's PATH)".
_setup_matrix_interpreter_not_ready() {
    local out="$1"
    [[ -f "$out" ]] || { echo "no provider-status.sh output in this cell"; return 1; }
    if grep -n -F '(ready)' "$out"; then
        echo "provider-status.sh says the active provider is ready"
        return 1
    fi
    if ! grep -n -F "(not on the scheduler's PATH)" "$out"; then
        echo "provider-status.sh does not name a tool as not on the scheduler's PATH"
        return 1
    fi
    echo "provider-status.sh does not say ready"
}

setup_matrix_cell_cron_path() {
    setup_matrix_probe_install || return 1
    setup_matrix_probe install-crontab 0 "${SETUP_MATRIX_CELL_ROOT}/scripts/install-crontab.sh" \
        --wake-tier=small --yes || return 1
    setup_matrix_assert crontab-path-without-stubs "the crontab PATH line could not be kept off the provider stub" \
        _setup_matrix_interpreter_trim_cron_path || return 1

    # provider-status.sh's documented exit for a tool the scheduler's PATH
    # lacks; the probe list reads it (dynamic scope ends with this function).
    local SETUP_MATRIX_PROVIDER_STATUS_EXIT=3
    setup_matrix_probe_list || return 1
    setup_matrix_assert provider-status-not-ready \
        "provider-status.sh says the provider is ready, or does not name it as off the scheduler's PATH" \
        _setup_matrix_interpreter_not_ready "$(_setup_matrix_interpreter_probe_out provider-status)" || return 1
}

# ---------------------------------------------------------------------------
# old-python
# ---------------------------------------------------------------------------

# setup_matrix_write_old_python_stub <folder>
# Writes <folder>/python3 and <folder>/python3.9: an interpreter that answers
# --version, -V or -VV as Python 3.9.18. Any other call is
# a command running Python past the kanban's version check: the stub prints
# the Traceback a 3.9 interpreter prints on the kanban's 3.12 syntax, naming
# its arguments, and exits 1. Every call is logged as "call <args>" in
# $SETUP_MATRIX_STUB_LOG_DIR/python3.log when that variable is set.
setup_matrix_write_old_python_stub() {
    local folder="$1"
    mkdir -p "$folder" || return 1
    cat >"${folder}/python3" <<STUB
#!/usr/bin/env bash
# setup-matrix stub python3: reports ${SETUP_MATRIX_OLD_PYTHON_VERSION} and runs nothing.
if [[ -n "\${SETUP_MATRIX_STUB_LOG_DIR:-}" ]]; then
    printf 'call %s\n' "\$(printf '%q ' "\$@")" >>"\${SETUP_MATRIX_STUB_LOG_DIR}/python3.log"
fi
case "\${1:-}" in
    --version | -V | -VV) echo "Python ${SETUP_MATRIX_OLD_PYTHON_VERSION}"; exit 0 ;;
esac
{
    echo 'Traceback (most recent call last):'
    echo "  File \"<setup-matrix python3 stub>\", line 1, in <module>"
    echo "SyntaxError: setup-matrix python3 stub (${SETUP_MATRIX_OLD_PYTHON_VERSION}) was run past" \
        "the kanban's version check: \$*"
} >&2
exit 1
STUB
    cp -- "${folder}/python3" "${folder}/python3.9" || return 1
    chmod 0755 "${folder}/python3" "${folder}/python3.9"
}

# _setup_matrix_interpreter_python_is_old
# The python3 a cell's command finds first is the stub, reporting the old version.
_setup_matrix_interpreter_python_is_old() {
    local found version
    found="$(setup_matrix_cell_exec bash -c 'type -P python3' </dev/null)" || return 1
    version="$(setup_matrix_cell_exec python3 --version </dev/null 2>&1)" || return 1
    echo "python3 on the cell's PATH: ${found} (${version})"
    [[ "$found" == "${SETUP_MATRIX_CELL_STUBS}/python3" && "$version" == "Python ${SETUP_MATRIX_OLD_PYTHON_VERSION}" ]]
}

# _setup_matrix_interpreter_verb_commands
# One line per verb the manifest reader returns, in manifest order:
# "<verb> TAB <script> TAB <flags>", the script relative to the install root
# ("-" for a verb with no script yet), the flags pipe-separated.
_setup_matrix_interpreter_verb_commands() {
    (
        # shellcheck source=../../lib/operator_verb_manifest.sh
        source "${SETUP_MATRIX_REPO_ROOT}/team/scripts/lib/operator_verb_manifest.sh" || exit 1
        local verb
        while IFS= read -r verb; do
            [[ -n "$verb" ]] || continue
            printf '%s\t%s\t%s\n' "$verb" "$(ovm_verb_script "$verb")" "$(ovm_verb_flags "$verb")"
        done < <(ovm_verb_names)
    )
}

# _setup_matrix_interpreter_verb_args <verb> <flags>
# The arguments a verb is given (SETUP_MATRIX_VERB_ARGS): the ones that make
# it act on the cell's project -- its PM task, a second requirements file, a
# version -- so a refusal comes from the interpreter check, not from a
# missing argument. A verb not listed takes --project <project> when its
# manifest flags include project, else nothing. unhalt and unhalt-global get
# a HALT file to lift (SETUP_MATRIX_VERB_HALT), removed again after the verb.
_setup_matrix_interpreter_verb_args() {
    local verb="$1" flags="$2" root="$SETUP_MATRIX_CELL_ROOT" project="$SETUP_MATRIX_PROJECT" task=""
    local tasks="${root}/projects/${project}/tasks" dir
    for dir in "${tasks}"/PM-*; do
        [[ -d "$dir" ]] && task="${dir##*/}"
    done
    SETUP_MATRIX_VERB_ARGS=()
    SETUP_MATRIX_VERB_HALT=""
    [[ "|${flags}|" == *"|project|"* ]] && SETUP_MATRIX_VERB_ARGS=(--project "$project")
    case "$verb" in
        unhalt) SETUP_MATRIX_VERB_HALT="${root}/projects/${project}/HALT" ;;
        unhalt-global) SETUP_MATRIX_VERB_HALT="${root}/HALT" ;;
        wake-now) SETUP_MATRIX_VERB_ARGS+=(--agent pm) ;;
        show | reset | close | wontdo | delete) SETUP_MATRIX_VERB_ARGS+=(--key "${task:-PM-none}") ;;
        unwind-rc | ship-rc | cancel-rc) SETUP_MATRIX_VERB_ARGS+=(--key "$SETUP_MATRIX_PROJECT_VERSION") ;;
        verify-rc-state) SETUP_MATRIX_VERB_ARGS+=("$project") ;;
        intake) SETUP_MATRIX_VERB_ARGS+=(--file "$(_setup_matrix_interpreter_second_requirements)") ;;
        set-version-ceiling | set-integration-tests) SETUP_MATRIX_VERB_ARGS+=(--show) ;;
        switch-provider) SETUP_MATRIX_VERB_ARGS+=(--provider codex) ;;
        inbox) SETUP_MATRIX_VERB_ARGS+=(list) ;;
    esac
    case "$verb" in
        cancel-rc) SETUP_MATRIX_VERB_ARGS+=(--yes) ;;
    esac
    return 0
}

# _setup_matrix_interpreter_write_deep_verify_hook
# A kanban-side deep-verify hook for the cell's project, so deep-verify.sh and
# cold-build-now.sh have a hook to run and a verdict to record (with no hook
# they resolve "none configured" and exit 0 without running anything). The
# hook itself checks nothing and passes.
_setup_matrix_interpreter_write_deep_verify_hook() {
    local hook="${SETUP_MATRIX_CELL_ROOT}/projects/${SETUP_MATRIX_PROJECT}/hooks/deep-verify.sh"
    mkdir -p "${hook%/*}" || return 1
    printf '%s\n' '#!/usr/bin/env bash' 'echo "setup-matrix deep-verify hook: no check to run"' 'exit 0' \
        >"$hook" || return 1
    chmod 0755 "$hook"
    echo "kanban-side deep-verify hook ${hook}"
}

# A second requirements file for the intake verb; prints its path.
_setup_matrix_interpreter_second_requirements() {
    local file="${SETUP_MATRIX_CELL_WORK}/intake-old-python/v0.2.0-matrix-old-python.md"
    mkdir -p "${file%/*}" || return 1
    [[ -f "$file" ]] || _setup_matrix_write_requirements "$file"
    printf '%s\n' "$file"
}

# _setup_matrix_interpreter_error_keys <file>
# Prints the key of every error contract in <file>, one per line, in order:
# the value of each line that starts (after any indent) with "error:".
_setup_matrix_interpreter_error_keys() {
    sed -n -E 's/^[[:space:]]*error:[[:space:]]+([^[:space:]]+).*$/\1/p' "$1"
}

# _setup_matrix_interpreter_refusal <name> <command> [args...]
# Runs one command in the cell (stdin from /dev/null); it refuses when it
# exits non-zero, prints the python_version_guard.too_old error contract
# exactly once, prints no other error contract and no Traceback.
# Logs the command, its output and one "old-python ..." result line; records
# the first command that did not refuse in _SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL.
_setup_matrix_interpreter_refusal() {
    local name="$1"
    shift
    _SETUP_MATRIX_PROBE_SEQ=$((_SETUP_MATRIX_PROBE_SEQ + 1))
    local out rc=0 too_old=no traceback=no verdict=ok reason="" key too_old_count=0
    local -a keys=() others=()
    out="${SETUP_MATRIX_CELL_PROBES}/$(printf '%02d' "$_SETUP_MATRIX_PROBE_SEQ")-${name//[^A-Za-z0-9_.-]/_}.out"
    {
        printf '\n=== refusal %s (expects a non-zero exit with %s)\n' "$name" "$SETUP_MATRIX_TOO_OLD_KEY"
        printf '$ %s\n' "$(printf '%q ' "$@")"
    } >>"$SETUP_MATRIX_CELL_LOG"
    setup_matrix_cell_exec "$@" </dev/null >"$out" 2>&1 || rc=$?
    cat "$out" >>"$SETUP_MATRIX_CELL_LOG"
    grep -q -F "$SETUP_MATRIX_TOO_OLD_KEY" "$out" && too_old=yes
    grep -q -F 'Traceback' "$out" && traceback=yes
    mapfile -t keys < <(_setup_matrix_interpreter_error_keys "$out")
    for key in ${keys[@]+"${keys[@]}"}; do
        if [[ "$key" == "$SETUP_MATRIX_TOO_OLD_KEY" ]]; then
            too_old_count=$((too_old_count + 1))
        elif [[ " ${others[*]-} " != *" ${key} "* ]]; then
            others+=("$key")
        fi
    done
    if [[ "$rc" == 0 ]]; then
        reason="exit 0"
    elif [[ "$traceback" == yes ]]; then
        reason="a Traceback in its output"
    elif [[ "$too_old" == no ]]; then
        reason="no ${SETUP_MATRIX_TOO_OLD_KEY} in its output"
    elif [[ "${#others[@]}" -gt 0 ]]; then
        reason="another error contract besides ${SETUP_MATRIX_TOO_OLD_KEY}: ${others[*]}"
    elif [[ "$too_old_count" -gt 1 ]]; then
        reason="${SETUP_MATRIX_TOO_OLD_KEY} printed ${too_old_count} times, more than once"
    fi
    [[ -n "$reason" ]] && verdict="FAIL (${reason})"
    printf -- '--- exit %s\n' "$rc" >>"$SETUP_MATRIX_CELL_LOG"
    _SETUP_MATRIX_OLD_PYTHON_RESULTS+=(
        "old-python ${name} exit ${rc} too_old ${too_old} traceback ${traceback} ${verdict}"
    )
    if [[ -n "$reason" && -z "$_SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL" ]]; then
        _SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL="$name"
        _SETUP_MATRIX_OLD_PYTHON_FIRST_EXIT="$rc"
        _SETUP_MATRIX_OLD_PYTHON_FIRST_REASON="$reason"
    fi
    return 0
}

setup_matrix_cell_old_python() {
    local root="$SETUP_MATRIX_CELL_ROOT" verb script flags
    _SETUP_MATRIX_OLD_PYTHON_RESULTS=()
    _SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL=""

    # The install and the project run on the host's python3: an old python3
    # is what an installed root meets later, from a shell or a crontab.
    setup_matrix_probe_install || return 1
    setup_matrix_probes_project || return 1

    setup_matrix_write_old_python_stub "$SETUP_MATRIX_CELL_STUBS" || return 1
    setup_matrix_assert python3-is-old \
        "the python3 a cell's command finds first is not the ${SETUP_MATRIX_OLD_PYTHON_VERSION} stub" \
        _setup_matrix_interpreter_python_is_old || return 1

    setup_matrix_assert deep-verify-hook "the project's kanban-side deep-verify hook could not be written" \
        _setup_matrix_interpreter_write_deep_verify_hook || return 1

    local -a commands=()
    mapfile -t commands < <(_setup_matrix_interpreter_verb_commands)
    if [[ "${#commands[@]}" -eq 0 ]]; then
        _setup_matrix_fail old-python-verbs 1 "the operator verb manifest's reader returned no verb"
        return 1
    fi
    local entry
    for entry in "${commands[@]}"; do
        IFS=$'\t' read -r verb script flags <<<"$entry"
        if [[ -z "$script" || "$script" == "-" ]]; then
            _SETUP_MATRIX_OLD_PYTHON_RESULTS+=("old-python verb:${verb} not run: the manifest names no script yet")
            continue
        fi
        _setup_matrix_interpreter_verb_args "$verb" "$flags"
        [[ -n "$SETUP_MATRIX_VERB_HALT" ]] && : >"$SETUP_MATRIX_VERB_HALT"
        _setup_matrix_interpreter_refusal "verb:${verb}" "${root}/${script}" \
            ${SETUP_MATRIX_VERB_ARGS[@]+"${SETUP_MATRIX_VERB_ARGS[@]}"}
        [[ -n "$SETUP_MATRIX_VERB_HALT" ]] && rm -f -- "$SETUP_MATRIX_VERB_HALT"
    done
    _setup_matrix_interpreter_refusal wake "${root}/scripts/wake.sh" --agent=pm
    _setup_matrix_interpreter_refusal overwatch-sweep "${root}/scripts/overwatch-sweep.sh"
    _setup_matrix_interpreter_refusal cleanup "${root}/scripts/cleanup/cleanup.sh"
    _setup_matrix_interpreter_refusal cleanup-logs "${root}/scripts/cleanup/cleanup_logs.sh"

    {
        printf '\n=== old-python results\n'
        printf '%s\n' "${_SETUP_MATRIX_OLD_PYTHON_RESULTS[@]}"
    } >>"$SETUP_MATRIX_CELL_LOG"
    if [[ -n "$_SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL" ]]; then
        local why="${_SETUP_MATRIX_OLD_PYTHON_FIRST_REASON}"
        _setup_matrix_fail "$_SETUP_MATRIX_OLD_PYTHON_FIRST_FAIL" "$_SETUP_MATRIX_OLD_PYTHON_FIRST_EXIT" \
            "no refusal under python3 ${SETUP_MATRIX_OLD_PYTHON_VERSION}: ${why} (see '=== old-python results')"
        return 1
    fi
    printf -- '--- ok (%s commands refused)\n' "${#_SETUP_MATRIX_OLD_PYTHON_RESULTS[@]}" >>"$SETUP_MATRIX_CELL_LOG"
}

# ---------------------------------------------------------------------------
# commented-settings
# ---------------------------------------------------------------------------

# _setup_matrix_interpreter_annotate <file>
# Appends the note to every key line of <file> (one that read_ini resolves:
# not blank, not a comment, not a section header, holding '=') and saves it
# with CRLF line ends. Prints how many lines it annotated.
_setup_matrix_interpreter_annotate() {
    local file="$1" line n=0
    local -a out=()
    [[ -f "$file" ]] || { echo "${file} does not exist"; return 1; }
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        if [[ ! "$line" =~ ^[[:space:]]*([#;]|\[|$) && "$line" == *=* ]]; then
            line="${line}${SETUP_MATRIX_SETTING_NOTE}"
            n=$((n + 1))
        fi
        out+=("${line}"$'\r')
    done <"$file"
    printf '%s\n' "${out[@]}" >"$file" || return 1
    echo "annotated ${n} key line(s) of ${file}, saved with CRLF line ends"
    [[ "$n" -gt 0 ]]
}

# _setup_matrix_interpreter_python_values <reader> <file> <section> <key>...
# The Python reader's "section TAB key TAB state TAB value" lines, run in the
# cell through the install's pp_run_ops.sh.
_setup_matrix_interpreter_python_values() {
    local reader="$1" file="$2"
    shift 2
    local -a opt=()
    [[ "$reader" == parsed ]] && opt=(--parsed)
    setup_matrix_cell_exec "${SETUP_MATRIX_CELL_ROOT}/scripts/lib/pp_run_ops.sh" \
        pgai_agent_kanban.lib.ini get ${opt[@]+"${opt[@]}"} "$file" "$@" </dev/null
}

# _setup_matrix_interpreter_compare_file <label> <file>
# For every key read_ini resolves in <file>, the bash value and both Python
# values; one "setting ..." line each. Returns 1 at the end when any differ,
# with the first differing key in _SETUP_MATRIX_SETTINGS_FIRST_FAIL.
_setup_matrix_interpreter_compare_file() {
    local label="$1" file="$2" section key state value bash_value pairs_out
    local -a pairs=() keys=()
    local -A line_values=() parsed_values=() seen=()

    [[ -f "$file" ]] || { echo "${file} does not exist"; return 1; }
    mapfile -t keys < <(
        # shellcheck source=/dev/null
        source "${SETUP_MATRIX_CELL_ROOT}/scripts/lib/ini_parser.sh" && list_ini_keys "$file"
    )
    [[ "${#keys[@]}" -gt 0 ]] || { echo "read_ini resolves no key in ${file}"; return 1; }
    local entry
    for entry in "${keys[@]}"; do
        pairs+=("${entry%%$'\t'*}" "${entry#*$'\t'}")
    done

    local reader
    for reader in line parsed; do
        if ! pairs_out="$(_setup_matrix_interpreter_python_values "$reader" "$file" "${pairs[@]}" 2>&1)"; then
            printf '%s\n' "$pairs_out"
            echo "the Python reader (${reader}) could not read ${file}"
            _SETUP_MATRIX_SETTINGS_FIRST_FAIL="${_SETUP_MATRIX_SETTINGS_FIRST_FAIL:-setting:${label}}"
            return 1
        fi
        while IFS=$'\t' read -r section key state value; do
            [[ -n "$key" ]] || continue
            [[ "$state" == set ]] || value="(absent)"
            if [[ "$reader" == line ]]; then
                line_values["${section}"$'\n'"${key}"]="$value"
            else
                parsed_values["${section}"$'\n'"${key}"]="$value"
            fi
        done <<<"$pairs_out"
    done

    local differ=0 i id
    for ((i = 0; i < ${#pairs[@]}; i += 2)); do
        section="${pairs[i]}"
        key="${pairs[i + 1]}"
        id="${section}"$'\n'"${key}"
        [[ -n "${seen[$id]:-}" ]] && continue
        seen["$id"]=1
        bash_value="$(
            # shellcheck source=/dev/null
            source "${SETUP_MATRIX_CELL_ROOT}/scripts/lib/ini_parser.sh" \
                && read_ini "$file" "$section" "$key" "(absent)"
        )"
        local py_line="${line_values[$id]-(no answer)}" py_parsed="${parsed_values[$id]-(no answer)}" verdict=ok
        if [[ "$bash_value" != "$py_line" || "$bash_value" != "$py_parsed" ]]; then
            verdict=FAIL
            differ=$((differ + 1))
            [[ -n "$_SETUP_MATRIX_SETTINGS_FIRST_FAIL" ]] \
                || _SETUP_MATRIX_SETTINGS_FIRST_FAIL="setting:${label}:[${section}]${key}"
        fi
        printf 'setting %s [%s] %s bash=%q python-line=%q python-parsed=%q %s\n' \
            "$label" "$section" "$key" "$bash_value" "$py_line" "$py_parsed" "$verdict"
    done
    echo "${label}: ${differ} key(s) whose bash and Python values differ"
    [[ "$differ" -eq 0 ]]
}

# _setup_matrix_interpreter_dispatch_carries_no_note
# Lists every dispatch line of the provider stubs' logs and counts those
# holding the note as one argument (the stubs log arguments as printf %q
# words, so "# note" reads "\#\ note"). Fails when no dispatch was logged
# or any dispatch carries the note: an empty key annotated with the note
# must read as empty, never as the text of its comment.
_setup_matrix_interpreter_dispatch_carries_no_note() {
    local note="${SETUP_MATRIX_SETTING_NOTE#"${SETUP_MATRIX_SETTING_NOTE%%[![:space:]]*}"}"
    local quoted tool log line dispatches=0 carrying=0
    quoted="$(printf '%q' "$note")"
    for tool in "${SETUP_MATRIX_PROVIDER_TOOLS[@]}"; do
        log="${SETUP_MATRIX_STUB_LOG_DIR}/${tool}.log"
        [[ -f "$log" ]] || continue
        while IFS= read -r line || [[ -n "$line" ]]; do
            [[ "$line" == "dispatch "* ]] || continue
            dispatches=$((dispatches + 1))
            if [[ " ${line} " == *" ${quoted} "* ]]; then
                carrying=$((carrying + 1))
                echo "${tool} dispatch carries the note ${quoted}: ${line}"
            else
                echo "${tool} dispatch: ${line}"
            fi
        done <"$log"
    done
    echo "${dispatches} dispatch call(s); ${carrying} carry the note ${quoted} as an argument"
    [[ "$dispatches" -gt 0 && "$carrying" -eq 0 ]]
}

setup_matrix_cell_commented_settings() {
    local root="$SETUP_MATRIX_CELL_ROOT"
    _SETUP_MATRIX_SETTINGS_FIRST_FAIL=""

    setup_matrix_probe_install || return 1
    setup_matrix_assert annotate-kanban-cfg "kanban.cfg holds no key line to annotate" \
        _setup_matrix_interpreter_annotate "${root}/kanban.cfg" || return 1
    setup_matrix_assert annotate-project-cfg-template "config/project.cfg_example holds no key line to annotate" \
        _setup_matrix_interpreter_annotate "${root}/config/project.cfg_example" || return 1

    setup_matrix_probe_list || return 1
    setup_matrix_assert dispatch-carries-no-note \
        "a provider dispatch carries the comment ' # note' as an argument (an empty annotated key read as its comment), or no dispatch was logged" \
        _setup_matrix_interpreter_dispatch_carries_no_note || return 1

    local label file failed=0
    for label in kanban.cfg config/project.cfg_example "projects/${SETUP_MATRIX_PROJECT}/project.cfg"; do
        file="${root}/${label}"
        if ! setup_matrix_assert "settings-agree ${label}" "a key's bash and Python values differ in ${label}" \
            _setup_matrix_interpreter_compare_file "$label" "$file"; then
            failed=1
        fi
    done
    if [[ "$failed" == 1 ]]; then
        _setup_matrix_fail "${_SETUP_MATRIX_SETTINGS_FIRST_FAIL:-settings-agree}" 1 \
            "the bash and Python readers return different values (every key is under '=== assert settings-agree')"
        return 1
    fi
}

setup_matrix_register_cell cron-path setup_matrix_cell_cron_path \
    "the provider stub's folder is on the shell PATH and not on the crontab PATH line"
setup_matrix_register_cell old-python setup_matrix_cell_old_python \
    "a python3 stub reporting ${SETUP_MATRIX_OLD_PYTHON_VERSION} is first on PATH"
setup_matrix_register_cell commented-settings setup_matrix_cell_commented_settings \
    "every key of kanban.cfg and the project.cfg template carries a trailing note; both saved with CRLF"
