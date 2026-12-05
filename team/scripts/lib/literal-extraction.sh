#!/usr/bin/env bash
# team/scripts/lib/literal-extraction.sh
#
# Helper library: extract changed string/integer literals from a git diff and
# grep test files for potential stale assertion matches.
#
# Source this file to get the literal_* functions in your shell:
#   source "$(dirname "${BASH_SOURCE[0]}")/literal-extraction.sh"
#
# This library is designed to be unit-testable in isolation.  It has no
# top-level side effects — only function definitions.
#
# Functions
# ---------
#   literal_extract_from_diff  DIFF_TEXT  — echo literals the diff removed or
#                                            changed, one per line
#   literal_is_noise            LITERAL    — returns 0 (true) if literal is a
#                                            false-positive candidate (filter it)
#   literal_grep_tests          LITERAL  TEST_DIRS... — grep test dirs for literal
#                                            in assertion contexts; echo matches
#   literal_grep_recorded_output LITERAL RECORDED_DIRS... — grep recorded-output
#                                            fixture dirs for a bare literal match
#                                            (no assertion-context constraint);
#                                            echo matches in the same shape
#   literal_format_risks        LITERAL MATCHES — format risk entry as markdown lines
#
# False-positive filters (literal_is_noise returns true for):
#   - Empty strings or strings of all whitespace
#   - Numeric literals with fewer than 4 digits (0, 1, 99, 100, 999)
#   - String literals with content shorter than 4 characters
#   - The boolean/null tokens: true, false, null, None, True, False
#
# Literal extraction rules:
#   - Only literals the diff removed or changed are candidates: a literal on a
#     removed (-) line that no added (+) line in the same diff carries.
#   - A literal found only on added (+) lines is never emitted: a value the
#     diff introduces cannot be stale anywhere else.
#   - A literal on both a removed and an added line (a reflowed or moved
#     line whose value did not change) is not emitted either: the value is
#     still in the production code.
#   - Skips the diff's ---/+++ file-header lines, recognized by position:
#     outside a hunk (before the first @@ of a file, or once a hunk's line
#     counts are used up).  Inside a hunk every -/+ line is content, so a
#     removed line whose own text starts with '--' ('--- comment "x"') or
#     an added one starting with '++' is read like any other.
#   - Extracts double-quoted strings: "..."  (non-empty, content >= 4 chars)
#   - Extracts single-quoted strings: '...'  (non-empty, content >= 4 chars)
#   - Extracts integer constants with 4+ digits
#   - Does NOT extract variables, function calls, or regex patterns
#   - Deduplicates across the whole diff
#
# Stale literal detection rationale:
#   A stale assertion happens when production code changes a value (e.g., a
#   version string from "0.0.1" to "0.0.2") but a test file still asserts the
#   old value.  To catch this, the script extracts literals from REMOVED lines
#   (old values) in the diff, drops any the diff adds back, then greps test
#   files for the rest appearing in assertion contexts.  An added-only
#   literal is new to production, so no test holding it is stale; reporting
#   it would only list every test that already agrees with the change.

set -euo pipefail

# ---------------------------------------------------------------------------
# _literal_strip_quotes VALUE
# Internal: strip surrounding single or double quotes from a value.
# ---------------------------------------------------------------------------
_literal_strip_quotes() {
    local val="$1"
    # Strip surrounding double quotes
    if [[ "$val" == '"'*'"' ]]; then
        val="${val#\"}"
        val="${val%\"}"
    # Strip surrounding single quotes
    elif [[ "$val" == "'"*"'" ]]; then
        val="${val#\'}"
        val="${val%\'}"
    fi
    echo "$val"
}

# ---------------------------------------------------------------------------
# literal_is_noise LITERAL
# Return 0 (true) if the literal should be filtered out as a false positive.
# Return 1 (false) if the literal is a candidate worth grepping for.
#
# Filters:
#   - Empty or whitespace-only
#   - Noise boolean/null tokens (exact match, case-sensitive)
#   - Pure numeric literals with fewer than 4 digits
#   - String content shorter than 4 characters
# ---------------------------------------------------------------------------
literal_is_noise() {
    local raw="$1"

    # Empty
    [[ -z "$raw" ]] && return 0

    # Strip quotes to inspect the content
    local content
    content="$(_literal_strip_quotes "$raw")"

    # Empty content (empty string literal "")
    [[ -z "$content" ]] && return 0

    # Whitespace-only content
    [[ "$content" =~ ^[[:space:]]+$ ]] && return 0

    # Boolean/null noise tokens (case-sensitive exact match)
    case "$content" in
        true|false|null|None|True|False) return 0 ;;
    esac

    # Pure numeric literal: fewer than 4 digits → noise
    if [[ "$content" =~ ^[0-9]+$ ]]; then
        [[ ${#content} -lt 4 ]] && return 0
    fi

    # String literal with content shorter than 4 characters → noise
    if [[ ${#content} -lt 4 ]]; then
        return 0
    fi

    return 1
}

# ---------------------------------------------------------------------------
# _literal_extract_from_lines LINE_PREFIX DIFF_TEXT
# Internal helper: extract literals from diff lines starting with LINE_PREFIX.
# LINE_PREFIX is '+' for added lines or '-' for removed lines.
# Outputs unique literals (with surrounding quotes), one per line.
#
# File headers are told from content by position, not by their first three
# characters: a "@@ -a,b +c,d @@" hunk header opens a hunk holding b old and
# d new lines (an omitted count is 1), and every line inside it is content.
# A "diff " line, or the counts running out, leaves the hunk; outside one, a
# line starting with '---' or '+++' is a file header and is skipped.  A hunk
# header whose counts cannot be read keeps the hunk open until the next
# "diff " or "@@" line.  Lines outside a hunk that are not headers are still
# read, so hand-written diffs with loose counts lose nothing.
# ---------------------------------------------------------------------------
_literal_extract_from_lines() {
    local line_prefix="$1"
    local diff_text="$2"

    # We use string comparison (not regex) on the prefix to avoid ERE
    # metacharacter issues with '+' and '-' in [[ =~ ]] patterns.
    local first_char="$line_prefix"
    local header_triple
    if [[ "$first_char" == "+" ]]; then
        header_triple="+++"
    else
        header_triple="---"
    fi

    # Hunk header, e.g. "@@ -12,7 +12,8 @@ optional context"; groups 2 and 4
    # are the old and new line counts when present.
    local hunk_re='^@@[[:space:]]+-[0-9]+(,([0-9]+))?[[:space:]]+[+][0-9]+(,([0-9]+))?[[:space:]]+@@'
    local in_hunk=0 counts_known=0 old_left=0 new_left=0

    declare -A seen_locals

    local line
    while IFS= read -r line; do
        if [[ "$line" == "diff "* ]]; then
            in_hunk=0
            continue
        fi
        if [[ "$line" == "@@"* ]]; then
            in_hunk=1
            if [[ "$line" =~ $hunk_re ]]; then
                counts_known=1
                old_left="${BASH_REMATCH[2]:-1}"
                new_left="${BASH_REMATCH[4]:-1}"
                (( old_left > 0 || new_left > 0 )) || in_hunk=0
            else
                counts_known=0
            fi
            continue
        fi

        if (( in_hunk )); then
            if (( counts_known )); then
                case "${line:0:1}" in
                    "-") old_left=$(( old_left - 1 )) ;;
                    "+") new_left=$(( new_left - 1 )) ;;
                    "\\") ;;
                    *) old_left=$(( old_left - 1 )); new_left=$(( new_left - 1 )) ;;
                esac
                (( old_left > 0 || new_left > 0 )) || in_hunk=0
            fi
        else
            # Outside a hunk: the ---/+++ file-boundary headers.
            [[ "${line:0:3}" == "$header_triple" ]] && continue
        fi

        # Only process lines starting with the requested prefix character
        [[ "${line:0:1}" == "$first_char" ]] || continue

        # Strip the leading prefix character
        local stripped="${line:1}"

        # Extract double-quoted string literals
        local dq_matches sq_matches int_matches
        dq_matches="$(printf '%s\n' "$stripped" | grep -oE '"[^"]*"' 2>/dev/null || true)"
        sq_matches="$(printf '%s\n' "$stripped" | grep -oE "'[^']+'" 2>/dev/null || true)"
        int_matches="$(printf '%s\n' "$stripped" | grep -oE '\b[0-9]{4,}\b' 2>/dev/null || true)"

        local match
        while IFS= read -r match; do
            [[ -z "$match" ]] && continue
            if ! literal_is_noise "$match"; then
                seen_locals["$match"]=1
            fi
        done <<< "$dq_matches"

        while IFS= read -r match; do
            [[ -z "$match" ]] && continue
            if ! literal_is_noise "$match"; then
                seen_locals["$match"]=1
            fi
        done <<< "$sq_matches"

        while IFS= read -r match; do
            [[ -z "$match" ]] && continue
            if ! literal_is_noise "$match"; then
                seen_locals["$match"]=1
            fi
        done <<< "$int_matches"
    done <<< "$diff_text"

    local lit
    for lit in "${!seen_locals[@]}"; do
        echo "$lit"
    done
}

# ---------------------------------------------------------------------------
# literal_extract_from_diff DIFF_TEXT
# Parse a git diff and emit each literal the diff removed or changed, one
# per line.  Literals are raw values including quotes (e.g., "0.0.1" or
# '0.0.1' or 1234).
#
# Input:  full text of a git diff (from git diff or a file), passed as argument
# Output: unique literals, one per line, with surrounding quotes preserved
#
# A literal is emitted when it appears on a removed (-) line and on no
# added (+) line of the same diff: the old value of a changed line, or a
# value the diff deleted outright.  Added-only literals and literals the
# diff both removes and adds back are not emitted (see the header's
# "Literal extraction rules").
# ---------------------------------------------------------------------------
literal_extract_from_diff() {
    local diff_text="$1"

    # Literals still present on added lines: the diff keeps or introduces
    # these values, so a test holding one is not stale.
    declare -A added_literals
    local added_lit
    while IFS= read -r added_lit; do
        [[ -z "$added_lit" ]] && continue
        added_literals["$added_lit"]=1
    done < <(_literal_extract_from_lines "+" "$diff_text")

    # Emit removed-line literals the diff did not add back.
    local removed_lit
    while IFS= read -r removed_lit; do
        [[ -z "$removed_lit" ]] && continue
        [[ -n "${added_literals["$removed_lit"]+set}" ]] && continue
        echo "$removed_lit"
    done < <(_literal_extract_from_lines "-" "$diff_text")
}

# ---------------------------------------------------------------------------
# literal_grep_tests LITERAL TEST_DIR [TEST_DIR...]
# Search test directories for LITERAL appearing in assertion contexts.
#
# This is one of two independent search surfaces the caller runs side by
# side (see literal_grep_recorded_output below for the other). Keeping them
# distinct is deliberate: relaxing this assertion-context constraint
# tree-wide to also catch bare data files would flood the advisory with
# incidental prose matches in ordinary test source.
#
# Assertion context patterns searched (ERE):
#   ==, !=, assert, expected, assertEqual, assertIn, assertRegex, in
#   followed by the literal content (with or without quotes)
#
# Output: matching lines in grep format (file:line:content), one per line.
#         Empty output when no matches are found.
#
# LITERAL is the raw value with surrounding quotes preserved.
# The function searches for the CONTENT (without quotes) in assertion lines.
# ---------------------------------------------------------------------------
literal_grep_tests() {
    local raw_literal="$1"
    shift
    local test_dirs=("$@")

    # Strip quotes to get content for grepping
    local content
    content="$(_literal_strip_quotes "$raw_literal")"

    # Skip empty content
    [[ -z "$content" ]] && return 0

    # Escape special regex characters in the content for safe embedding in ERE
    local escaped_content
    escaped_content="$(printf '%s' "$content" | sed 's/[.[\*^$(){}|+?]/\\&/g')"

    local results=""

    local test_dir
    for test_dir in "${test_dirs[@]}"; do
        [[ -d "$test_dir" ]] || continue

        # Pattern: assertion keyword on the same line as the literal content
        # Search in quotes ("content" or 'content') or bare (for numeric)
        local hits
        hits="$(grep -rn --include="*.py" --include="*.sh" --include="*.bats" \
            -E "(==|!=|assert[A-Za-z]*|expected)[^#]*(\"${escaped_content}\"|'${escaped_content}')" \
            "$test_dir" 2>/dev/null || true)"

        if [[ -n "$hits" ]]; then
            results="${results}${hits}"$'\n'
        fi
    done

    # Emit results (strip trailing blank line)
    printf '%s' "$results" | grep -v '^$' || true
}

# ---------------------------------------------------------------------------
# literal_grep_recorded_output LITERAL RECORDED_DIR [RECORDED_DIR...]
# Search recorded-output fixture directories for a bare occurrence of
# LITERAL's content — no assertion-context constraint.
#
# A recorded-output fixture (a captured board render, wake log, ship
# summary, or other golden) is a bare data file: its lines are the captured
# bytes, not test code, so they never carry assertion syntax (==, assert,
# expected, ...). literal_grep_tests's assertion-context pattern can
# therefore never match a line inside one — the whole file's content IS the
# expected value, so any line containing the literal is a hit. This
# function runs alongside literal_grep_tests, on a caller-selected set of
# recorded-output directories, rather than replacing or widening the
# assertion-context search: the two stay distinct so the source-file half
# of the check keeps its low false-positive rate.
#
# Output: matching lines in grep format (file:line:content), one per line —
#         the identical shape literal_grep_tests emits, so a caller can
#         concatenate results from both searches before formatting.
#         Empty output when no matches are found.
#
# LITERAL is the raw value with surrounding quotes preserved.
# The function searches for the CONTENT (without quotes) as a fixed string
# (no regex metacharacter escaping needed — grep -F takes it literally).
# ---------------------------------------------------------------------------
literal_grep_recorded_output() {
    local raw_literal="$1"
    shift
    local recorded_dirs=("$@")

    # Strip quotes to get content for grepping
    local content
    content="$(_literal_strip_quotes "$raw_literal")"

    # Skip empty content
    [[ -z "$content" ]] && return 0

    local results=""

    local recorded_dir
    for recorded_dir in "${recorded_dirs[@]}"; do
        [[ -d "$recorded_dir" ]] || continue

        # Fixed-string, bare search: no assertion keyword to anchor on, and
        # --binary-files=without-match skips any non-text fixture rather
        # than emitting a "binary file matches" line.
        local hits
        hits="$(grep -rn --binary-files=without-match -F -- "$content" "$recorded_dir" 2>/dev/null || true)"

        if [[ -n "$hits" ]]; then
            results="${results}${hits}"$'\n'
        fi
    done

    # Emit results (strip trailing blank line)
    printf '%s' "$results" | grep -v '^$' || true
}

# ---------------------------------------------------------------------------
# literal_format_risks LITERAL MATCHES
# Format a single risk entry for the markdown output.
#
# Arguments:
#   LITERAL  — the raw literal value (with quotes)
#   MATCHES  — newline-separated grep output (file:line:content)
#
# Output: formatted markdown lines for this risk entry (to stdout)
# ---------------------------------------------------------------------------
literal_format_risks() {
    local literal="$1"
    local matches="$2"

    [[ -z "$matches" ]] && return 0

    echo "- literal \`${literal}\` may be stale:"
    local line
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        # Extract file:lineno from grep output (format is file:lineno:content)
        local file_lineno content_part
        file_lineno="$(echo "$line" | cut -d: -f1-2)"
        content_part="$(echo "$line" | cut -d: -f3-)"
        echo "  - \`${file_lineno}\`: ${content_part}"
    done <<< "$matches"
}
