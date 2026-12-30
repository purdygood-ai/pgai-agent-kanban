#!/usr/bin/env bash
# team/scripts/lib/ini_parser.sh
# Minimal awk-based bash INI parser for the pgai-agent-kanban framework.
#
# Source this file to get read_ini and write_ini in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/ini_parser.sh"
#
# Functions
# ---------
#   read_ini  <file> <section> <key> [default]
#     Read a value from an INI file.
#     Returns the value (with leading/trailing whitespace stripped).
#     Returns default (or empty string) with exit 0 if section/key is absent.
#     Returns exit 1, with a message on stderr, only on file I/O errors
#     (unreadable).
#     Comments (#, ;) and blank lines are ignored.
#     A duplicate section or key is named on stderr ("Duplicates" below).
#     An inline comment -- whitespace, then # or ;, to the end of the line --
#     is stripped from a value, and what is left, when it is # or ; then
#     whitespace then text ("pm = # note"), is a comment too and reads as
#     empty. A value that begins with # or ; not followed by whitespace
#     ("#378ADD", or a lone "#" status glyph) is kept.
#     A carriage return ending a line (a file saved with CRLF endings) is
#     stripped before any other handling, so every key, section, and
#     value reads the same as it would from an LF file.
#     Section names may contain dots (e.g., [project.foo]).
#     Values may contain '=' characters.
#     awk reads the file under LC_ALL=C, byte by byte, so a byte that is
#     not UTF-8 in a comment is cut with the comment whatever the caller's
#     locale, and a value of UTF-8 letters comes back byte for byte.
#
#   read_ini_quoted <file> <section> <key> [default]
#     read_ini, for a value that may hold '#' or ';': a value opening with a
#     double or single quote that closes on the same line is the text
#     between the quotes, '#' and ';' included, and whatever follows the
#     closing quote (an inline comment) is dropped. Any other value, an
#     unclosed quote included, reads exactly as read_ini reads it. Missing
#     file, absent key and unreadable file behave as for read_ini, with the
#     message naming read_ini_quoted. It always reads the file: a load scope
#     keeps values with inline comments already cut, so it is not consulted.
#
#   list_ini_sections <file>
#     Print every section name in the file, one per line, in file order
#     (duplicates included). Prints nothing for a missing file.
#
#   list_ini_keys <file>
#     Print every key=value line as "<section><TAB><key>", one per line, in
#     file order. A key above the first section header carries an empty
#     section name. Applies the same comment, CRLF, and whitespace rules as
#     read_ini, so what this lists is exactly what read_ini would resolve.
#     Prints nothing for a missing file.
#
#   write_ini <file> <section> <key> <value>
#     Update an existing key or add a new key=value under [section].
#     Creates the section at end-of-file if it does not exist.
#     Creates the file if it does not exist.
#     Writes to stderr and returns non-zero on write errors.
#     Drops <file>'s load-scope copy first (ini_scope_drop), so a later read
#     in this shell sees what was written.
#
#   read_ini_into <var> <file> <section> <key> [default]
#     Set the variable named <var> to what read_ini prints for the same
#     arguments and return read_ini's status; on status 1 <var> is set to ""
#     and read_ini's own message ("read_ini: cannot read file: ...") goes to
#     stderr. Inside a load scope on <file> it runs builtins only -- no
#     subshell, no program. Outside one it runs read_ini in a command
#     substitution, reading the file as read_ini does. <var> must not be one
#     of its own locals (a name starting with _ini_into_).
#
# Duplicates
# ----------
#   A file holding a duplicate section or key reads by one rule, shared with
#   the Python reader (pgai_agent_kanban.lib.ini, get_value and
#   read_line_value): the first occurrence of a key wins, and a repeated
#   section is searched again. The first duplicate in the file -- a header
#   naming a section already seen, or a key already seen in the section it
#   sits in -- is named in one line on stderr:
#     ini: duplicate section [S] in FILE at line N (first at line M); the first value of each key is used
#     ini: duplicate key K in [S] of FILE at line N (first at line M); the first value is used
#   read_ini and read_ini_quoted print it on every read of the file (they
#   read to the end of it to find one), ini_scope_open once per copy; a read
#   answered from a scope's copy prints nothing. A command substitution is
#   its own process, so a script may print it more than once.
#
# Load scope
# ----------
#   ini_scope_open <file>
#     Read <file> once, with one awk program, into this shell's memory,
#     naming a duplicate in it on stderr ("Duplicates" above).
#     Until the matching ini_scope_close, read_ini, read_ini_into,
#     list_ini_sections and list_ini_keys answer for <file> from that copy,
#     with the output, messages and status they give reading the file under
#     the rules above: first occurrence of a key wins, a repeated section is
#     searched again, a key above the first header is never found. A file
#     missing at the open answers as missing, an unreadable one as
#     unreadable (status 1 and the function's own message). An edit to the
#     file after the open is not seen until the copy is dropped or closed.
#     Opens nest: opening a file that already has a copy only counts the
#     open. Prints nothing on stdout; status 0.
#
#   ini_scope_close <file>
#     Count one close; the close matching the first open forgets the copy,
#     and the file is read on every call again. Closing a file that is not
#     open does nothing. Status 0.
#
#   ini_scope_drop <file>
#     Forget <file>'s copy but keep its open count: reads of <file> go to the
#     file on every call, as outside a scope, until a later ini_scope_open
#     reads it again. Status 0.
#
#   Scope contract:
#     - A scope is keyed by the path string exactly as passed: open, read,
#       write and close a file with the same string (an absolute path).
#     - The copy lives in this shell's variables. A subshell ($( ), a
#       pipeline element) answers from the copy it inherited, and a drop or
#       close there does not reach the parent; another script starts with
#       no scope.
#     - Only a regular file gets a copy. Anything else (a directory, a FIFO)
#       and a file name of "", "@" or "*" is read on every call, as outside a
#       scope. A section or key argument holding a backslash or a newline is
#       also answered from the file, because awk -v rewrites escapes in it.
#     - Pair every open with a close, on every return path. A missed close
#       leaves the shell answering from the copy.
#
# Safety invariants:
#   - Sourcing prints nothing and runs no command. It defines the functions
#     and declares the load scope's _INI_SCOPE_* globals without assigning
#     them, so sourcing again (from any depth) keeps every open scope.
#   - Functions change no caller variable but those globals and the <var>
#     given to read_ini_into; everything else is local.
#   - Failure messages and the duplicate line go to stderr; stdout carries
#     only the result value.

# Load-scope state. Declared, never assigned here: re-sourcing keeps it.
#   _INI_SCOPE_DEPTH[file]    open count
#   _INI_SCOPE_STATE[file]    loaded | missing | unreadable (unset: no copy)
#   _INI_SCOPE_ID[file]       serial of the loaded copy
#   _INI_SCOPE_VALUES[serial NL section NL key]   first value of the key
#   _INI_SCOPE_SECTIONS[file] list_ini_sections output
#   _INI_SCOPE_KEYS[file]     list_ini_keys output
#   _INI_SCOPE_SERIAL         last serial handed out
declare -gA _INI_SCOPE_DEPTH _INI_SCOPE_STATE _INI_SCOPE_ID _INI_SCOPE_VALUES
declare -gA _INI_SCOPE_SECTIONS _INI_SCOPE_KEYS
declare -g _INI_SCOPE_SERIAL

# ---------------------------------------------------------------------------
# read_ini <file> <section> <key> [default]
# ---------------------------------------------------------------------------
read_ini() {
    local file="$1"
    local section="$2"
    local key="$3"
    local default="${4:-}"

    # Inside a load scope the copy answers, by the same rules, with no awk.
    if _ini_scope_answers "$file" "$section" "$key"; then
        local value status=0
        read_ini_into value "$file" "$section" "$key" "$default" || status=$?
        printf '%s' "$value"
        return "$status"
    fi

    _ini_read_file read_ini 0 "$file" "$section" "$key" "$default"
}

# ---------------------------------------------------------------------------
# read_ini_quoted <file> <section> <key> [default]
# ---------------------------------------------------------------------------
read_ini_quoted() {
    _ini_read_file read_ini_quoted 1 "$1" "$2" "$3" "${4:-}"
}

# ---------------------------------------------------------------------------
# _ini_dup_awk <var>
# Sets <var> to the awk functions that find the first duplicate in a file:
#   ini_dup_header(name)  call on every section header
#   ini_dup_key(sec, key) call on every key=value line below a header
# A header naming a section already seen, or a key already seen in the
# section it sits in, is the duplicate; the first one in the file is
# reported, once, as the shared line (see "Duplicates" in the header).
# ini_dup_report is "stderr" (print the line there) or "record" (print it on
# stdout as a "D" record, then the line, for _ini_scope_load).
# ---------------------------------------------------------------------------
_ini_dup_awk() {
    printf -v "$1" '%s' '
        function ini_dup_say(line) {
            dup_done = 1
            if (ini_dup_report == "record") { print "D"; print line }
            else { print line > "/dev/stderr" }
        }
        function ini_dup_header(name) {
            if (dup_done) return
            if (name in dup_sec_first) {
                ini_dup_say("ini: duplicate section [" name "] in " FILENAME " at line " FNR \
                    " (first at line " dup_sec_first[name] "); the first value of each key is used")
                return
            }
            dup_sec_first[name] = FNR
        }
        function ini_dup_key(sec, key) {
            if (dup_done || key == "") return
            if ((sec SUBSEP key) in dup_key_first) {
                ini_dup_say("ini: duplicate key " key " in [" sec "] of " FILENAME " at line " FNR \
                    " (first at line " dup_key_first[sec SUBSEP key] "); the first value is used")
                return
            }
            dup_key_first[sec SUBSEP key] = FNR
        }
'
}

# ---------------------------------------------------------------------------
# _ini_read_file <caller> <keep_quoted> <file> <section> <key> <default>
# The file read behind read_ini (keep_quoted 0) and read_ini_quoted
# (keep_quoted 1). <caller> names the function in the unreadable-file
# message. Never consults a load scope.
# ---------------------------------------------------------------------------
_ini_read_file() {
    local caller="$1"
    local keep_quoted="$2"
    local file="$3"
    local section="$4"
    local key="$5"
    local default="$6"

    # File I/O guard: missing file is not an error — return default.
    if [[ ! -e "$file" ]]; then
        printf '%s' "$default"
        return 0
    fi

    if [[ ! -r "$file" ]]; then
        printf '%s: cannot read file: %s\n' "$caller" "$file" >&2
        return 1
    fi

    # Use a sentinel prefix "FOUND:" so we can distinguish:
    #   - key found with blank value  -> awk prints "FOUND:"
    #   - key found with value "x"   -> awk prints "FOUND:x"
    #   - key not found              -> awk prints nothing (empty string)
    # The whole file is read, past the match, so a duplicate section or key
    # anywhere in it is reported (_ini_dup_awk); the first match is printed.
    local raw_output dup_awk
    _ini_dup_awk dup_awk
    raw_output=$(LC_ALL=C awk \
        -v target_section="$section" \
        -v target_key="$key" \
        -v keep_quoted="$keep_quoted" \
        "$dup_awk"'
        # A CRLF-saved file ends every line in \r; drop it before any other
        # rule looks at the line so keys, sections, and values match an LF
        # file byte-for-byte.
        { sub(/\r$/, "") }

        # Track whether we are inside the target section.
        /^\[/ {
            # Strip brackets and surrounding whitespace to get section name.
            # Handles: [section], [ section ], [section.with.dots]
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            in_section = (secname == target_section)
            in_any = 1
            ini_dup_header(secname)
            next
        }

        # Skip blank lines and comments (# and ;) everywhere.
        /^[ \t]*$/ { next }
        /^[ \t]*[#;]/ { next }

        # Every key=value line inside a section counts for duplicates.
        in_any && index($0, "=") > 0 {
            dup_key = substr($0, 1, index($0, "=") - 1)
            gsub(/^[ \t]+|[ \t]+$/, "", dup_key)
            ini_dup_key(secname, dup_key)
        }

        # Inside the target section, look for the target key until found.
        in_section && !found {
            # Split on the first = only (value may contain = characters).
            eq_pos = index($0, "=")
            if (eq_pos == 0) { next }

            raw_key = substr($0, 1, eq_pos - 1)
            raw_val = substr($0, eq_pos + 1)

            # Strip leading and trailing whitespace from key.
            gsub(/^[ \t]+|[ \t]+$/, "", raw_key)
            # Strip leading whitespace from value, then an inline comment
            # (whitespace followed by # or ;), then trailing whitespace.
            # Requiring the whitespace means a value that starts with # or ;
            # survives intact -- unless what is left is # or ; then
            # whitespace then text ("pm = # note"), a comment with no value.
            sub(/^[ \t]+/, "", raw_val)
            # read_ini_quoted: a value opening with a quote that closes on
            # the line is the text between the quotes, # and ; included;
            # whatever follows the closing quote is dropped.
            if (keep_quoted && raw_key == target_key) {
                quote = substr(raw_val, 1, 1)
                if (quote == "\"" || quote == "\047") {
                    close_at = index(substr(raw_val, 2), quote)
                    if (close_at > 0) {
                        found = 1
                        found_val = substr(raw_val, 2, close_at - 1)
                        next
                    }
                }
            }
            sub(/[ \t]+[#;].*$/, "", raw_val)
            sub(/[ \t]+$/, "", raw_val)
            if (raw_val ~ /^[#;][ \t]+[^ \t]/) { raw_val = "" }

            if (raw_key == target_key) {
                found = 1
                found_val = raw_val
            }
        }

        # Print sentinel + value so blank values are distinguishable from
        # "not found" (bash command substitution strips trailing newlines,
        # making empty output ambiguous without a sentinel).
        END { if (found) printf "FOUND:%s", found_val }
        ' "$file")

    if [[ "$raw_output" == FOUND:* ]]; then
        # Key was found; strip sentinel and return the value (may be empty).
        printf '%s' "${raw_output#FOUND:}"
    else
        # Key was not found; return default (may be empty).
        printf '%s' "$default"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# list_ini_sections <file>
# Prints every section name, one per line, in file order.
# ---------------------------------------------------------------------------
list_ini_sections() {
    local file="$1"

    if _ini_scope_answers "$file" "" ""; then
        case "${_INI_SCOPE_STATE[$file]}" in
            missing) return 0 ;;
            unreadable)
                printf 'list_ini_sections: cannot read file: %s\n' "$file" >&2
                return 1
                ;;
        esac
        printf '%s' "${_INI_SCOPE_SECTIONS[$file]}"
        return 0
    fi

    if [[ ! -e "$file" ]]; then
        return 0
    fi
    if [[ ! -r "$file" ]]; then
        printf 'list_ini_sections: cannot read file: %s\n' "$file" >&2
        return 1
    fi

    LC_ALL=C awk '
        { sub(/\r$/, "") }
        /^\[/ {
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            print secname
        }
        ' "$file"
}

# ---------------------------------------------------------------------------
# list_ini_keys <file>
# Prints "<section><TAB><key>" for every key=value line, in file order,
# under the same comment / CRLF / whitespace rules read_ini applies.
# ---------------------------------------------------------------------------
list_ini_keys() {
    local file="$1"

    if _ini_scope_answers "$file" "" ""; then
        case "${_INI_SCOPE_STATE[$file]}" in
            missing) return 0 ;;
            unreadable)
                printf 'list_ini_keys: cannot read file: %s\n' "$file" >&2
                return 1
                ;;
        esac
        printf '%s' "${_INI_SCOPE_KEYS[$file]}"
        return 0
    fi

    if [[ ! -e "$file" ]]; then
        return 0
    fi
    if [[ ! -r "$file" ]]; then
        printf 'list_ini_keys: cannot read file: %s\n' "$file" >&2
        return 1
    fi

    LC_ALL=C awk '
        BEGIN { secname = "" }
        { sub(/\r$/, "") }
        /^\[/ {
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            next
        }
        /^[ \t]*$/ { next }
        /^[ \t]*[#;]/ { next }
        {
            eq_pos = index($0, "=")
            if (eq_pos == 0) { next }
            raw_key = substr($0, 1, eq_pos - 1)
            gsub(/^[ \t]+|[ \t]+$/, "", raw_key)
            if (raw_key == "") { next }
            printf "%s\t%s\n", secname, raw_key
        }
        ' "$file"
}

# ---------------------------------------------------------------------------
# write_ini <file> <section> <key> <value>
# ---------------------------------------------------------------------------
write_ini() {
    local file="$1"
    local section="$2"
    local key="$3"
    local value="$4"

    # This shell's copy of the file is about to be stale: forget it, so the
    # next read in this shell reads what is written.
    ini_scope_drop "$file"

    # Create the file if it does not exist.
    if [[ ! -e "$file" ]]; then
        if ! touch "$file" 2>/dev/null; then
            printf 'write_ini: cannot create file: %s\n' "$file" >&2
            return 1
        fi
    fi

    if [[ ! -w "$file" ]]; then
        printf 'write_ini: cannot write to file: %s\n' "$file" >&2
        return 1
    fi

    # Use awk to rewrite the file atomically via a temp file.
    # Strategy:
    #   - If section and key both exist: replace the value line.
    #   - If section exists but key is absent: insert after the section header.
    #   - If section is absent: append [section] + key=value at end of file.
    local tmpfile
    tmpfile=$(mktemp "${file}.XXXXXX") || {
        printf 'write_ini: cannot create temp file for: %s\n' "$file" >&2
        return 1
    }

    LC_ALL=C awk \
        -v target_section="$section" \
        -v target_key="$key" \
        -v new_value="$value" \
        '
        BEGIN {
            in_section   = 0
            found_key    = 0
            section_seen = 0
        }

        /^\[/ {
            # Entering a new section.
            # If we were in the target section and key was not yet found,
            # inject it now (just before the next section header).
            if (in_section && !found_key) {
                print target_key "=" new_value
                found_key = 1
            }
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            in_section   = (secname == target_section)
            if (in_section) section_seen = 1
            print
            next
        }

        in_section && !found_key {
            # Skip blank lines and comment lines without consuming them prematurely.
            if (/^[ \t]*$/ || /^[ \t]*[#;]/) {
                print
                next
            }
            eq_pos = index($0, "=")
            if (eq_pos > 0) {
                raw_key = substr($0, 1, eq_pos - 1)
                gsub(/^[ \t]+|[ \t]+$/, "", raw_key)
                if (raw_key == target_key) {
                    # Replace this line.
                    print target_key "=" new_value
                    found_key = 1
                    next
                }
            }
        }

        { print }

        END {
            if (!found_key) {
                if (!section_seen) {
                    # Section does not exist — append it.
                    print ""
                    print "[" target_section "]"
                }
                print target_key "=" new_value
            }
        }
        ' "$file" > "$tmpfile" && mv "$tmpfile" "$file" || {
            rm -f "$tmpfile"
            printf 'write_ini: failed to write: %s\n' "$file" >&2
            return 1
        }
    return 0
}

# ---------------------------------------------------------------------------
# read_ini_into <var> <file> <section> <key> [default]
# Sets <var> to read_ini's answer; inside a load scope, with builtins only.
# ---------------------------------------------------------------------------
read_ini_into() {
    if _ini_scope_answers "$2" "$3" "$4"; then
        case "${_INI_SCOPE_STATE[$2]}" in
            missing)
                printf -v "$1" '%s' "${5:-}"
                return 0
                ;;
            unreadable)
                printf -v "$1" '%s' ""
                printf 'read_ini: cannot read file: %s\n' "$2" >&2
                return 1
                ;;
        esac
        local _ini_into_slot="${_INI_SCOPE_ID[$2]}"$'\n'"$3"$'\n'"$4"
        if [[ -n "${_INI_SCOPE_VALUES[$_ini_into_slot]+x}" ]]; then
            printf -v "$1" '%s' "${_INI_SCOPE_VALUES[$_ini_into_slot]}"
        else
            printf -v "$1" '%s' "${5:-}"
        fi
        return 0
    fi

    # No copy: read the file as read_ini does. The trailing "x" keeps a
    # default that ends in a newline intact through the command substitution.
    local _ini_into_value _ini_into_status=0
    _ini_into_value=$(read_ini "$2" "$3" "$4" "${5:-}" && printf x) || _ini_into_status=$?
    printf -v "$1" '%s' "${_ini_into_value%x}"
    return "$_ini_into_status"
}

# ---------------------------------------------------------------------------
# ini_scope_open <file>
# Opens (or counts another open of) a load scope on <file>.
# ---------------------------------------------------------------------------
ini_scope_open() {
    local file="$1"
    local depth

    [[ -n "$file" && "$file" != [@*] ]] || return 0
    depth="${_INI_SCOPE_DEPTH[$file]:-0}"
    _INI_SCOPE_DEPTH[$file]=$((depth + 1))
    if [[ -z "${_INI_SCOPE_STATE[$file]+x}" ]]; then
        _ini_scope_load "$file"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# ini_scope_close <file>
# Counts one close; the last one forgets the copy.
# ---------------------------------------------------------------------------
ini_scope_close() {
    local file="$1"
    local depth

    [[ -n "$file" && -n "${_INI_SCOPE_DEPTH[$file]+x}" ]] || return 0
    depth="${_INI_SCOPE_DEPTH[$file]}"
    depth=$((depth - 1))
    if ((depth > 0)); then
        _INI_SCOPE_DEPTH[$file]="$depth"
        return 0
    fi
    unset '_INI_SCOPE_DEPTH[$file]'
    ini_scope_drop "$file"
    return 0
}

# ---------------------------------------------------------------------------
# ini_scope_drop <file>
# Forgets <file>'s copy; its open count stays.
# ---------------------------------------------------------------------------
ini_scope_drop() {
    local file="$1"
    local serial slot

    [[ -n "$file" && -n "${_INI_SCOPE_STATE[$file]+x}" ]] || return 0
    serial="${_INI_SCOPE_ID[$file]:-}"
    if [[ -n "$serial" ]]; then
        for slot in "${!_INI_SCOPE_VALUES[@]}"; do
            if [[ "$slot" == "$serial"$'\n'* ]]; then
                unset '_INI_SCOPE_VALUES[$slot]'
            fi
        done
    fi
    unset '_INI_SCOPE_STATE[$file]' '_INI_SCOPE_ID[$file]'
    unset '_INI_SCOPE_SECTIONS[$file]' '_INI_SCOPE_KEYS[$file]'
    return 0
}

# ---------------------------------------------------------------------------
# _ini_scope_answers <file> <section> <key>
# Status 0 when <file> has a copy that can answer this section and key.
# ---------------------------------------------------------------------------
_ini_scope_answers() {
    [[ -n "$1" && -n "${_INI_SCOPE_STATE[$1]+x}" && "$2$3" != *[$'\\\n']* ]]
}

# ---------------------------------------------------------------------------
# _ini_scope_load <file>
# Reads <file> with one awk program into the scope's arrays. A file that
# cannot be copied faithfully (not a regular file, awk failing, output cut
# short) gets no copy and is read on every call.
# ---------------------------------------------------------------------------
_ini_scope_load() {
    local file="$1"

    if [[ ! -e "$file" ]]; then
        _INI_SCOPE_STATE[$file]=missing
        return 0
    fi
    if [[ ! -r "$file" ]]; then
        _INI_SCOPE_STATE[$file]=unreadable
        return 0
    fi
    [[ -f "$file" ]] || return 0

    # One record per header ("S" then the name) and per key=value line ("K"
    # inside a section, "O" above the first header, then section, key and
    # value), one field per line, then "E". The line rules are read_ini's,
    # list_ini_sections' and list_ini_keys', in the same order. The exec keeps
    # the command substitution to one process: its own fork becomes awk.
    local records dup_awk
    _ini_dup_awk dup_awk
    records=$(LC_ALL=C exec awk -v ini_dup_report=record "$dup_awk"'
        BEGIN { secname = ""; in_any = 0 }
        { sub(/\r$/, "") }
        /^\[/ {
            secname = $0
            sub(/^\[[ \t]*/, "", secname)
            sub(/[ \t]*\].*$/, "", secname)
            in_any = 1
            ini_dup_header(secname)
            print "S"
            print secname
            next
        }
        /^[ \t]*$/ { next }
        /^[ \t]*[#;]/ { next }
        {
            eq_pos = index($0, "=")
            if (eq_pos == 0) { next }
            raw_key = substr($0, 1, eq_pos - 1)
            raw_val = substr($0, eq_pos + 1)
            gsub(/^[ \t]+|[ \t]+$/, "", raw_key)
            if (in_any) ini_dup_key(secname, raw_key)
            sub(/^[ \t]+/, "", raw_val)
            sub(/[ \t]+[#;].*$/, "", raw_val)
            sub(/[ \t]+$/, "", raw_val)
            if (raw_val ~ /^[#;][ \t]+[^ \t]/) { raw_val = "" }
            print (in_any ? "K" : "O")
            print secname
            print raw_key
            print raw_val
        }
        END { print "E" }
        ' "$file" 2>/dev/null) || return 0

    local -a lines
    mapfile -t lines <<<"$records"

    local serial=$((${_INI_SCOPE_SERIAL:-0} + 1))
    _INI_SCOPE_SERIAL="$serial"
    local sections="" keys="" slot sec key duplicate=""
    local -i i=0 n="${#lines[@]}" ended=0
    while ((i < n)); do
        case "${lines[i]}" in
            D)
                duplicate="${lines[i + 1]-}"
                i+=2
                ;;
            S)
                sections+="${lines[i + 1]-}"$'\n'
                i+=2
                ;;
            K | O)
                sec="${lines[i + 1]-}"
                key="${lines[i + 2]-}"
                if [[ -n "$key" ]]; then
                    keys+="$sec"$'\t'"$key"$'\n'
                fi
                if [[ "${lines[i]}" == K ]]; then
                    slot="$serial"$'\n'"$sec"$'\n'"$key"
                    if [[ -z "${_INI_SCOPE_VALUES[$slot]+x}" ]]; then
                        _INI_SCOPE_VALUES[$slot]="${lines[i + 3]-}"
                    fi
                fi
                i+=4
                ;;
            E)
                ended=1
                break
                ;;
            *) break ;;
        esac
    done
    if ((ended == 0)); then
        for slot in "${!_INI_SCOPE_VALUES[@]}"; do
            if [[ "$slot" == "$serial"$'\n'* ]]; then
                unset '_INI_SCOPE_VALUES[$slot]'
            fi
        done
        return 0
    fi

    [[ -z "$duplicate" ]] || printf '%s\n' "$duplicate" >&2
    _INI_SCOPE_ID[$file]="$serial"
    _INI_SCOPE_SECTIONS[$file]="$sections"
    _INI_SCOPE_KEYS[$file]="$keys"
    _INI_SCOPE_STATE[$file]=loaded
    return 0
}
