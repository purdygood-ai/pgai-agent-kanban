"""
md_sections.py — the one reader of a ``## Heading`` section in a markdown file.

Every status.md, release-state.md, task README and intake-file section is
read here: :func:`read_section` finds a section body, and the value steps
(:func:`section_value`, :func:`first_value_line`, :func:`record_field`) turn
a body into a value. :mod:`pgai_agent_kanban.task_status` re-exports every
name below, and its section writers build on the same pattern
(:func:`_section_pattern`), so a reader and a writer never disagree about
where a body starts and ends. :func:`read_section`'s docstring carries the
section rules: heading match, inline ``## Heading: value``, blank lines,
end of section, missing versus empty, CRLF, fenced code.

The module imports nothing beyond the standard library's ``re``, ``os``,
``sys``, ``types`` and ``argparse`` (the last only for a plain ``read``;
``read --records`` does without it), ``pathlib`` only for a FILE path that
needs normalising, and ``lib/markdown_fence``, so a command-line read
starts without the status writer's atomic writer, dataclasses or
error-contract emitter.

Command line
------------
``python3 -m pgai_agent_kanban.lib.md_sections read [MODE] [READING...] --section HEADING [--] FILE``

    Reads FILE and writes nothing. It reads as ``task_status read --raw``
    and ``task_status read --value`` do, the two modes ``read_md_field``
    (``team/scripts/lib/md_field.sh``) uses:

    body mode (the default; ``--raw`` names it)
        Print the body of the one ``--section`` (default ``State``) exactly
        as written. ``--drop-comments`` removes every complete HTML comment
        from it first (:func:`read_section_uncommented`).
    ``--value``
        Print the first value line of each ``--section``
        (:func:`first_value_line`), one line per heading in the order named,
        an empty line for a heading with no value.

    READING is any of ``--exact-heading``, ``--free-spacing``,
    ``--comments``, ``--end-at-subheading``, ``--end-at-rule`` and
    ``--closed-fences``, the :func:`read_section` keywords of the same names.

    Exit status: 0 when every heading is present (an empty body or value
    prints an empty line); 3 when a heading is absent -- body mode prints
    nothing, ``--value`` prints every line first; 1 when FILE cannot be
    read (one plain stderr line) or for a usage error (one stderr line
    naming it). A byte that is not valid UTF-8 reads as U+FFFD.

    FILE is opened and named as ``task_status read`` opens and names it
    (:func:`command_line_path`), so ``a//b/`` reads ``a/b``.

    Example:
        python3 -m pgai_agent_kanban.lib.md_sections read --value --section=State -- status.md

``python3 -m pgai_agent_kanban.lib.md_sections read --records -- [--section=HEADING [OPTION...]]... -- FILE...``

    Reads every named section of every FILE in one start. OPTION is any of
    ``--raw``, ``--value``, ``--drop-comments`` and the READING flags, and
    applies to the ``--section`` before it, so each section has its own
    mode and reading. Prints one record per FILE then section, in the order
    named: ``STATUS<TAB>OUTPUT`` then a NUL, where STATUS (0, 3 or 1) and
    OUTPUT are the exit status and stdout of a plain ``read`` of that one
    section of that one FILE with those options -- OUTPUT keeps its
    trailing newline, and a NUL in it is dropped. An unreadable FILE gives
    ``1`` and empty OUTPUT for each of its sections, with its ``cannot
    read`` stderr line once per section. Exit 0, or 1 for a usage error
    (one stderr line, nothing on stdout); nothing is printed until every
    record is built. ``read_md_fields`` (``team/scripts/lib/md_field.sh``)
    fills a bash array from it.

    Example:
        python3 -m pgai_agent_kanban.lib.md_sections read --records -- \\
            --section=State --value --section=Goal --end-at-subheading -- a/status.md b/status.md

Public API:
    read_section(text, heading, ...) -> str | None   section body, None if absent
    section_regex(heading, ...) -> re.Pattern        read_section's compiled pattern
    section_value(text, heading, ...) -> str         first value line of a section
    mask_closed_fences(text) -> str                  text with closed code blocks' ``#`` masked
    read_section_uncommented(text, heading)          body without HTML comments
    section_lines(text, heading, max_lines, ...)     non-blank body lines, stripped
    first_value_line(body) -> str                    release-state value of a body
    is_horizontal_rule(line) -> bool                 a line of three or more dashes
    record_field(text, heading, field, default)      one ``key: value`` record value
    read_state(path) -> str                          ``## State``, uppercased
    CANONICAL_STATES                                 the six task states, in order
    read_text_plain(path, errors) -> str | None      file text, or one stderr line
    command_line_path(path) -> str                   FILE as task_status read opens it
    section_body_output / value_lines_output         a read's (status, stdout)
    parse_records_request / records_output           the read --records request and records
"""

from __future__ import annotations

import os
import re
import sys
from types import SimpleNamespace

# Run by file path (``python3 .../md_sections.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.markdown_fence import find_fence_close, is_fence_closer, match_fence_opener  # noqa: E402

#: Exit status of a read whose heading is absent.
EXIT_SECTION_ABSENT = 3

#: The six task states a ``## State`` may hold. Fixed order (not
#: alphabetical) mirrors the order documented across the project's
#: governance stack (team/SOP-core.md "Standard Task States") and the sibling
#: bash validator team/scripts/lib/validate_state.sh; both lists carry
#: exactly these six values. ``task_status`` re-exports it.
CANONICAL_STATES: tuple[str, ...] = (
    "BACKLOG",
    "WAITING",
    "WORKING",
    "BLOCKED",
    "DONE",
    "WONT-DO",
)

#: The :func:`read_section` keywords the command-line reading flags select.
READING_FLAGS: tuple[str, ...] = (
    "exact_heading",
    "free_spacing",
    "comments",
    "end_at_subheading",
    "end_at_rule",
    "closed_fences",
)

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_BOLD_VALUE_RE = re.compile(r"^(\*\*|__)(.+?)\1$")
_HORIZONTAL_RULE_RE = re.compile(r"-{3,}")


# ---------------------------------------------------------------------------
# The section pattern (shared with task_status's writers)
# ---------------------------------------------------------------------------


def _section_pattern(
    heading: str,
    *,
    end_at_subheading: bool = False,
    exact_heading: bool = False,
    free_spacing: bool = False,
    end_at_rule: bool = False,
    heading_prefix: bool = False,
) -> str:
    """Return the regex matching one ``## <heading>`` section.

    Groups: (1) the heading line without its newline, including an inline
    ``: value`` and trailing spaces, tabs or a carriage return; (2) the
    body, as newline-led lines none of which starts a level-2 heading
    (``##`` not followed by a third ``#``) — so an empty body matches empty
    and can never run into the following section, while a ``###``
    subheading inside a body stays part of that body; (3) the separator:
    the ``\\n+##`` run up to the next level-2 heading, or the trailing
    newlines at end of file.  Use with ``re.M | re.I`` (``re.M`` alone
    with *exact_heading*).

    The heading is matched liberally — any run of spaces or tabs after
    ``##``, any letter case, an optional inline ``: value`` — but whole:
    ``## State`` never matches ``## State Notes`` or ``## Status``.

    The defaults are the writers' pattern.  The keyword variants serve
    :func:`read_section` and :func:`section_regex` alone:

    - *end_at_subheading*: any line starting ``##`` ends the body, a
      ``###`` subheading included.
    - *exact_heading*: the heading line must read exactly ``## <heading>``
      apart from surrounding whitespace (one space, no inline value; letter
      case is enforced by leaving out ``re.I``), and any line whose text
      starts ``##`` after its leading whitespace ends the body.
    - *free_spacing*: ``##`` and each word of the heading may be separated
      by any run of blanks, none included (``##Output  Formats`` and
      ``## OutputFormats`` both match ``Output Formats``); no inline value.
      Combine with ``re.M | re.I``.
    - *end_at_rule*: a horizontal rule (three or more dashes starting the
      line, trailing blanks allowed) ends the body too.
    - *heading_prefix*: the heading line need only start with
      ``## <heading>`` (any run of spaces or tabs after ``##``); the rest
      of the line is part of the heading, so ``## States`` matches
      ``State`` and no inline value is read.  Combine with ``re.M | re.I``.
    """
    if sum((exact_heading, free_spacing, heading_prefix)) > 1:
        raise ValueError("exact_heading, free_spacing and heading_prefix are different heading readings; pass one")
    if exact_heading:
        head = rf"(^[^\S\n]*## {re.escape(heading)}[^\S\n]*)"
        ends = r"[^\S\n]*##"
    else:
        if free_spacing:
            words = r"[^\S\n]*".join(re.escape(word) for word in heading.split())
            head = rf"(^##[^\S\n]*{words}[^\S\n]*)"
        elif heading_prefix:
            head = rf"(^##[ \t]+{re.escape(heading)}[^\n]*)"
        else:
            head = rf"(^##[ \t]+{re.escape(heading)}(?:[ \t]*:[^\n]*)?[ \t\r]*)"
        ends = "##" if end_at_subheading else "##(?!#)"
    if end_at_rule:
        ends = rf"(?:{ends}|-{{3,}}[^\S\n]*$)"
    return head + rf"((?:\n(?!{ends})[^\n]*)*?)(\n+{ends}|\n*\Z)"


_SECTION_FLAGS = re.M | re.I

# Stands in for ``#`` on a line the reader must not treat as a heading.
_INERT_MARK = "\x00"


def _mask_inert_lines(text: str, *, fences: bool, comments: bool, closed_fences: bool = False) -> str:
    """Return *text* with every ``#`` on a fenced or commented line masked.

    A line inside a fenced code block (opener and closer included, paired
    by ``lib/markdown_fence``; an unclosed block runs to the end of the
    text) is inert when *fences* is set.  With *closed_fences* instead,
    only a block that has its closer is inert: an opener no later line
    closes is an ordinary line, so a stray fence hides nothing.  A line
    inside an HTML comment block is inert when *comments* is set: the
    block opens on a line whose text starts ``<!--`` once complete
    one-line ``<!-- ... -->`` comments are removed, and closes on the
    first later line containing ``-->``, both lines included; an unclosed
    block runs to the end of the text.

    Masking replaces characters one for one and leaves every newline in
    place, so a match found in the masked text has the same offsets in
    *text*.
    """
    if not fences and not comments and not closed_fences:
        return text

    lines = text.split("\n")
    fence_token: str | None = None
    in_comment = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        inert = False
        if fence_token is not None:
            inert = True
            if is_fence_closer(stripped, fence_token):
                fence_token = None
        elif in_comment:
            inert = True
            if "-->" in stripped:
                in_comment = False
                rest = stripped.split("-->", 1)[1]
                if _HTML_COMMENT_RE.sub("", rest).strip().startswith("<!--"):
                    in_comment = True
        else:
            opener = match_fence_opener(stripped) if fences or closed_fences else None
            if opener is not None and not fences and find_fence_close(lines, idx + 1, opener[0]) == len(lines):
                opener = None
            if opener is not None:
                fence_token, inert = opener[0], True
            elif comments and _HTML_COMMENT_RE.sub("", stripped).strip().startswith("<!--"):
                in_comment, inert = True, True
        if inert:
            lines[idx] = line.replace("#", _INERT_MARK)
    return "\n".join(lines)


def mask_closed_fences(text: str) -> str:
    """Return *text* with every ``#`` inside a closed fenced code block masked.

    The *closed_fences* masking :func:`read_section` applies, for a writer
    that searches a section itself: a match found in the result has the same
    offsets in *text*, and a ``## `` line inside a closed block (opener and
    closer included) cannot match a heading.  A fence never closed masks
    nothing.
    """
    return _mask_inert_lines(text, fences=False, comments=False, closed_fences=True)


def _split_heading_line(heading_line: str, heading: str) -> tuple[str, str]:
    """Split a matched heading line into ``(heading part, inline value)``.

    ``"## State: DONE"`` splits into ``("## State", "DONE")``; a heading
    line without a colon returns ``(heading_line, "")`` unchanged, trailing
    whitespace included, so a writer can re-emit it byte-for-byte.
    """
    name = re.match(r"##[ \t]+" + re.escape(heading), heading_line, re.I)
    if name is None:  # unreachable for a line _section_pattern matched
        return heading_line, ""
    rest = heading_line[name.end() :]
    inline = re.match(r"[ \t]*:(.*)$", rest, re.S)
    if inline is None:
        return heading_line, ""
    return heading_line[: name.end()], inline.group(1).strip()


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------


def section_regex(
    heading: str,
    *,
    end_at_subheading: bool = False,
    exact_heading: bool = False,
    free_spacing: bool = False,
    end_at_rule: bool = False,
    heading_prefix: bool = False,
) -> re.Pattern[str]:
    """Return the compiled pattern :func:`read_section` matches a section with.

    For a caller that needs the section boundary itself -- to compare it
    with another reader's, or to search text directly -- rather than a
    body. The keyword readings are :func:`read_section`'s and mean the
    same; the flags are the ones it uses (``re.M | re.I``, or ``re.M``
    alone with *exact_heading*).

    Groups: (1) the heading line, (2) the body (unstripped; an inline
    ``: value`` on the heading line is not part of it), (3) the separator
    up to the next heading that ends the body, or the trailing newlines
    at the end of the text. The pattern is applied to text as given:
    CRLF normalising and fence or comment masking are
    :func:`read_section`'s.

    Raises:
        ValueError: when more than one of *exact_heading*, *free_spacing*
            and *heading_prefix* is set.
    """
    return re.compile(
        _section_pattern(
            heading,
            end_at_subheading=end_at_subheading,
            exact_heading=exact_heading,
            free_spacing=free_spacing,
            end_at_rule=end_at_rule,
            heading_prefix=heading_prefix,
        ),
        re.M if exact_heading else _SECTION_FLAGS,
    )


def read_section(
    text: str,
    heading: str,
    *,
    end_at_subheading: bool = False,
    exact_heading: bool = False,
    free_spacing: bool = False,
    end_at_rule: bool = False,
    fences: bool = False,
    comments: bool = False,
    last: bool = False,
    heading_prefix: bool = False,
    closed_fences: bool = False,
) -> str | None:
    """Return the body of the ``## <heading>`` section in *text*, or ``None``.

    The one Python reader of a ``## Heading`` section, for status.md,
    release-state.md, task READMEs and intake files alike.  With its
    defaults it shares ``task_status.replace_section``'s regex, so the reader and
    the writer never disagree about where a body starts and ends.  The
    keyword parameters select the readings other callers need; every one
    defaults to the status.md reading.

    Rules:

    - **Heading match.**  Any letter case and any run of spaces or tabs
      after ``##``; trailing spaces, tabs or a carriage return are allowed.
      The name is matched whole: ``## State`` never matches
      ``## State Notes`` (unless *heading_prefix* is set).  The heading
      must start its line.
    - **Inline value.**  ``## Heading: value`` reads ``value`` as the
      body's first line, ahead of any lines below the heading.
    - **Blank lines.**  Any number of blank lines may sit between the
      heading and the value; they, and blank lines at the end of the body,
      are dropped with the surrounding whitespace.
    - **End of section.**  A body ends at the next level-2 heading (a line
      starting ``##`` that is not ``###``) or at the end of the text.  A
      ``###`` subheading stays inside the body.  A ``---`` horizontal rule
      does not end a section unless *end_at_rule* is set; the release-state
      readers stop at one over the returned body instead
      (:func:`first_value_line`).
    - **Missing versus empty.**  An absent heading returns ``None``; a
      heading with no body returns ``""``, never the next section's text.
    - **Last line.**  A heading on the last line of the text, with or
      without a trailing newline, returns ``""``.
    - **CRLF.**  ``\\r\\n`` line endings are normalised to ``\\n`` before
      reading, so the body comes back with ``\\n`` endings.
    - **Fenced code.**  Off by default, matching ``task_status.replace_section``.
      With *fences*, a ``## `` line inside a fenced code block (``` or
      ``~~~``, paired through ``lib/markdown_fence``) neither starts nor
      ends a section; a block never closed runs to the end of the text.
      With *closed_fences*, the intake-file reading, only a closed block
      is skipped and an unclosed fence hides nothing.
    - **First occurrence.**  A repeated heading reads its first section
      unless *last* is set.

    The body is returned as written otherwise — bold markers, HTML comments
    and trailing text are kept; :func:`section_value` is the reader that
    turns a body into a value.

    Args:
        text:    Full file contents.
        heading: Section heading name, without the ``## `` prefix.
        end_at_subheading: A ``###`` (or deeper) heading ends the section
                 too, the intake-file reading ``lib/md_fields`` uses.
        exact_heading: The heading line must read exactly ``## <heading>``
                 once its surrounding whitespace is stripped: letter case
                 counts, one space after ``##``, no inline value.  Lines
                 are matched after their leading whitespace, so an indented
                 heading is found and any line whose stripped text starts
                 ``##`` (``###`` included) ends the section.  The
                 release-state reading ``cm/read_state_field`` uses.
        free_spacing: ``##`` and each word of *heading* may be separated by
                 any run of blanks, none included (``##Artifact Name`` and
                 ``## ArtifactName`` both match ``Artifact Name``), letter
                 case is ignored, and no inline value is read.  Cannot be
                 combined with *exact_heading*.  The requirement-file reading
                 ``cm/finalize.sh`` uses.
        end_at_rule: A horizontal rule -- three or more dashes starting a
                 line, trailing blanks allowed -- ends the section too, so a
                 ``---`` rule is never part of the body.
        fences:  Fenced code blocks are skipped, as described above.
        closed_fences: Closed fenced code blocks are skipped; a fence no
                 later line closes is read as an ordinary line.  The
                 reading for requirement, bug, priority and bundle files
                 (``lib/md_fields``), whose samples must never read as
                 their own sections.
        comments: A ``## `` line inside an HTML comment block (opened by a
                 line starting ``<!--``, closed by the first later line
                 containing ``-->``) neither starts nor ends a section.
        last:    Read the last ``## <heading>`` section rather than the
                 first — for files that append one block per event under
                 a repeated heading (release-state.md's
                 ``## OVERWATCH Decision``).
        heading_prefix: The heading line need only start with
                 ``## <heading>``: ``## States`` and ``## State Notes`` both
                 match ``State``, any letter case, and the rest of the line
                 is part of the heading, so no inline value is read.  Cannot
                 be combined with *exact_heading* or *free_spacing*.  The
                 task-state reading ``ops/verdict`` uses.

    Returns:
        The section body with surrounding whitespace removed (``""`` for an
        empty section), or ``None`` when the heading is absent.
    """
    normalised = text.replace("\r\n", "\n")
    searched = _mask_inert_lines(normalised, fences=fences, comments=comments, closed_fences=closed_fences)
    pattern = section_regex(
        heading,
        end_at_subheading=end_at_subheading,
        exact_heading=exact_heading,
        free_spacing=free_spacing,
        end_at_rule=end_at_rule,
        heading_prefix=heading_prefix,
    )
    m = pattern.search(searched)
    if m is None:
        return None
    if last:
        later = pattern.search(searched, m.end(2))
        while later is not None:
            m = later
            later = pattern.search(searched, m.end(2))
    # Masking keeps offsets, so the spans index the unmasked text.
    body = normalised[m.start(2) : m.end(2)].strip()
    if exact_heading or free_spacing or heading_prefix:
        return body
    _heading_line, inline = _split_heading_line(normalised[m.start(1) : m.end(1)], heading)
    if inline:
        return f"{inline}\n{body}".strip()
    return body


def section_value(text: str, heading: str, *, fences: bool = False, closed_fences: bool = False) -> str:
    """Return the value of the ``## <heading>`` section in *text*, or ``""``.

    The value is the first non-blank line of the body once HTML comments
    (the template's ``<!-- One of: ... -->`` guidance) are removed, with a
    whole-line bold wrapper (``**DONE**``, ``__DONE__``) unwrapped and
    surrounding whitespace dropped.  Trailing text on that line is part of
    the value (``DONE (merged)`` reads as written); a caller that wants a
    single token splits it.

    Args:
        text:    Full status.md contents.
        heading: Section heading name, without the ``## `` prefix.
        fences:  A ``## `` line inside a fenced code block neither starts
                 nor ends the section (:func:`read_section`'s *fences*).
        closed_fences: The same for a closed fenced code block only; an
                 unclosed fence hides nothing (:func:`read_section`'s
                 *closed_fences*).

    Returns:
        The value, or ``""`` when the heading is absent or carries no value.
    """
    body = read_section(text, heading, fences=fences, closed_fences=closed_fences)
    if not body:
        return ""
    for line in _HTML_COMMENT_RE.sub("", body).splitlines():
        stripped = line.strip()
        if stripped:
            bold = _BOLD_VALUE_RE.match(stripped)
            return bold.group(2).strip() if bold else stripped
    return ""


def read_section_uncommented(text: str, heading: str, **reading: bool) -> str | None:
    """Return the ``## <heading>`` body of *text* without its HTML comments, or ``None``.

    :func:`read_section`'s body with every complete ``<!-- ... -->`` comment
    removed (the template's ``<!-- One of: ... -->`` line above the
    ``## State`` value) and surrounding whitespace stripped.  Everything
    else is kept as written -- bold markers, trailing text, a second line --
    so a body that reads as a task state only once reshaped still does not
    compare equal to one.  The wake's state comparisons (``get_state``, the
    queue scan) read ``## State`` through here.  *reading* takes
    :func:`read_section`'s keyword readings.

    Returns:
        The body, ``""`` for a body holding only comments or nothing, or
        ``None`` when the heading is absent.
    """
    body = read_section(text, heading, **reading)
    if body is None:
        return None
    return _HTML_COMMENT_RE.sub("", body).strip()


def section_lines(
    text: str, heading: str, max_lines: int | None = None, *, closed_fences: bool = False
) -> list[str]:
    """Return the non-blank lines of the ``## <heading>`` section in *text*.

    Each line is stripped of surrounding whitespace; blank lines are
    dropped.  Display callers (the dashboard panes) use this to show the
    first few lines of a Summary or Blockers body.

    Args:
        text:      Full status.md contents.
        heading:   Section heading name, without the ``## `` prefix.
        max_lines: Keep at most this many lines; ``None`` keeps all.
        closed_fences: A ``## `` line inside a closed fenced code block
                   neither starts nor ends the section; an unclosed fence
                   hides nothing (:func:`read_section`'s *closed_fences*).

    Returns:
        The lines, or ``[]`` when the heading is absent or the body is empty.
    """
    body = read_section(text, heading, closed_fences=closed_fences) or ""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    return lines if max_lines is None else lines[:max_lines]


def is_horizontal_rule(line: str) -> bool:
    """Return True when *line* is a markdown horizontal rule: three or more dashes.

    The whole of *line* must be dashes; the caller strips it first.
    """
    return bool(_HORIZONTAL_RULE_RE.fullmatch(line))


def first_value_line(body: str) -> str:
    """Return the first value line of a section *body*, or ``""``.

    The value step the release-state readers (``cm/read_state_field``)
    apply over a body :func:`read_section` returned.  Lines are taken in
    order, each stripped:

    - blank lines and single-``#`` comment lines are skipped;
    - an HTML comment block (``<!--`` through the first ``-->``, on one
      line or several) is skipped whole, and a complete inline
      ``<!-- ... -->`` is dropped from a line before the rest of the line
      is considered;
    - a horizontal rule (a line of three or more dashes) ends the walk
      with no value, so a ``---`` rule is never returned as the value.

    Unlike :func:`section_value`, a ``**bold**`` wrapper is kept and a
    ``#`` line is never a value.

    Args:
        body: A section body, as :func:`read_section` returns it.

    Returns:
        The first qualifying line, stripped, or ``""`` when there is none.
    """
    in_html_comment = False
    for line in body.split("\n"):
        value = line.strip()
        if in_html_comment:
            if "-->" not in value:
                continue
            in_html_comment = False
            value = value.split("-->", 1)[1].strip()
        value = _HTML_COMMENT_RE.sub("", value).strip()
        if value.startswith("<!--"):
            in_html_comment = True
            continue
        if value and is_horizontal_rule(value):
            break
        if value and not value.startswith("#"):
            return value
    return ""


def read_state(status_file: str | os.PathLike[str], *, upper: bool = True) -> str:
    """Return a task's ``## State`` value, uppercased, or ``""``.

    The canonical State reader: :func:`section_value` over the same section
    regex the writer splices with, so a value ``task_status.write_task_status``
    produced always reads back exactly.  Callers that need to tell terminal
    tasks (``DONE``/``WONT-DO``) from live ones read through here rather
    than parsing status.md themselves.

    The result is uppercased so a hand-edited ``done`` compares equal to
    ``DONE``.  It is not validated against ``task_status.CANONICAL_STATES`` — a
    reader reports what the file says and leaves the judgment to its caller.

    Args:
        status_file: Path to a task's status.md.
        upper: ``False`` returns the value with its letter case as written,
            for a caller that reports the state verbatim (the resolve shim
            prints it for bash) rather than comparing it.

    Returns:
        The state (uppercased unless *upper* is ``False``), or ``""`` when
        the file cannot be read, has no ``## State`` heading, or the
        section carries no value.  A byte that is not UTF-8 elsewhere in
        the file is replaced, never taken for an absent state.
    """
    try:
        with open(status_file, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return ""
    value = section_value(text, "State")
    return value.upper() if upper else value


# The State reader's earlier name; the bash --read-state path and existing
# library callers use it.
read_task_state = read_state


def record_field(text: str, heading: str, field: str, default: str = "") -> str:
    """Return one ``field: value`` line's value from the ``## <heading>`` record.

    A record is a section whose body is ``key: value`` lines (the durable
    ``## Transient Retry`` and ``## Zero Progress`` records). The value is
    the rest of the first line starting ``<field>:``, surrounding whitespace
    removed. Matching is exactly the record readers' long-standing rule:
    the whitespace after the colon may run onto the next line, so a field
    with an empty value reads the line after it.

    Args:
        text:    Full status.md contents.
        heading: Record section heading, without the ``## `` prefix.
        field:   Key to read (``retry_count``, ``count``, ...).
        default: Returned when the section is absent, its body is empty or
                 the literal ``none`` (any case), or the field is not present.

    Returns:
        The field value, or *default*.
    """
    body = read_section(text, heading)
    if not body or body.lower() == "none":
        return default
    m = re.search(rf"^{re.escape(field)}:\s*(.*)$", body, flags=re.M)
    return m.group(1).strip() if m else default


# ---------------------------------------------------------------------------
# Command line: ``read``
# ---------------------------------------------------------------------------

#: The options ``read --records`` takes after each ``--section``: a mode and the readings.
RECORD_OPTIONS: tuple[str, ...] = ("--raw", "--value", "--drop-comments") + tuple(
    "--" + name.replace("_", "-") for name in READING_FLAGS
)

#: Ends each ``read --records`` record; a NUL in a body is dropped so it cannot end one early.
RECORD_END = "\0"


def _read_text_or_reason(path: str | os.PathLike[str], errors: str = "strict") -> tuple[str | None, str]:
    """Return ``(text, "")``, or ``(None, reason)`` with the one line naming why *path* cannot be read."""
    try:
        with open(path, encoding="utf-8", errors=errors) as handle:
            return handle.read(), ""
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read {path}: {exc}"


def read_text_plain(path: str | os.PathLike[str], errors: str = "strict") -> str | None:
    """Return *path*'s text, or print one plain stderr line and return None.

    The command-line readers here and the wake-facing primitives of
    ``task_status`` (``read --raw``, ``render``) report an unreadable file
    this way rather than through the error-contract emitter: they are
    building blocks whose callers own the refusal (the same stance as
    ``team/scripts/lib/atomic_write.sh``).

    *errors* is the UTF-8 decoding policy. The default ``"strict"`` refuses
    a file holding a byte that is not valid UTF-8. The wake-facing readers
    and ``render`` pass ``"replace"``: such a byte reads as U+FFFD and every
    section of the file stays readable, and ``render`` writes it back as
    U+FFFD, so a status.md a session left one cut character in can still
    be moved by the wake.
    """
    text, reason = _read_text_or_reason(path, errors)
    if text is None:
        print(reason, file=sys.stderr)
    return text


def command_line_path(path: str) -> str:
    """Return the command-line FILE *path* as ``task_status read`` opens and names it.

    ``task_status`` takes its file as a :class:`pathlib.Path`, which drops
    empty and ``.`` components and a trailing slash (``a//./b/`` is
    ``a/b``, ``""`` is ``.``). Reading the same form here opens the same
    file and names it the same way in a ``cannot read`` line. A path with
    none of those components is returned as given, without importing
    pathlib.
    """
    parts = path.split("/")
    if path.startswith("/"):
        parts = parts[1:]
    if path and "" not in parts and "." not in parts:
        return path
    from pathlib import PurePath

    return str(PurePath(path))


def reading_keywords(args: object) -> dict[str, bool]:
    """The :func:`read_section` keywords the parsed reading flags in *args* select."""
    return {name: True for name in READING_FLAGS if getattr(args, name)}


def section_body_output(
    text: str, heading: str, reading: dict[str, bool], *, drop_comments: bool = False
) -> tuple[int, str]:
    """Return ``(status, stdout)`` of a body-mode read: ``(0, body + "\\n")``, or ``(3, "")`` when absent.

    *drop_comments* reads through :func:`read_section_uncommented`.
    """
    reader = read_section_uncommented if drop_comments else read_section
    body = reader(text, heading, **reading)
    if body is None:
        return EXIT_SECTION_ABSENT, ""
    return 0, f"{body}\n"


def value_lines_output(text: str, headings: list[str], reading: dict[str, bool]) -> tuple[int, str]:
    """Return ``(status, stdout)`` of a ``--value`` read: one line per heading, 3 when any is absent.

    Each line is the heading body's :func:`first_value_line`, an empty line
    for an absent or valueless heading; every line is returned whatever the
    status.
    """
    absent = False
    lines = []
    for heading in headings:
        body = read_section(text, heading.strip(), **reading)
        absent = absent or body is None
        lines.append(f"{first_value_line(body or '')}\n")
    return (EXIT_SECTION_ABSENT if absent else 0), "".join(lines)


def print_section_body(text: str, heading: str, reading: dict[str, bool], *, drop_comments: bool = False) -> int:
    """Print the ``## <heading>`` body of *text*; return 0, or 3 printing nothing when absent.

    The body mode of ``read`` here and of ``task_status read --raw``
    (:func:`section_body_output`).
    """
    status, out = section_body_output(text, heading, reading, drop_comments=drop_comments)
    print(out, end="")
    return status


def print_value_lines(text: str, headings: list[str], reading: dict[str, bool]) -> int:
    """Print the first value line of each heading's body; return 0, or 3 when any is absent.

    The ``--value`` mode of ``read`` here and of ``task_status read``
    (:func:`value_lines_output`): one line per heading in the order named,
    every line printed before the status is returned.
    """
    status, out = value_lines_output(text, headings, reading)
    print(out, end="")
    return status


def _parser():
    """The ``read`` command-line parser (argparse is imported only here)."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="md_sections",
        description=(
            "Read ## sections of a markdown file and write nothing. 'read' reads "
            "as 'task_status read --raw' (body mode) and 'task_status read --value' do."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    read_p = sub.add_parser(
        "read",
        help="Print a section's body, or the first value line of each section.",
        description=(
            "Print the body of one --section (body mode, the default), or with "
            "--value the first value line of each --section. Exit 0 when every "
            "heading is present, 3 when one is absent (body mode prints nothing; "
            "--value prints every line first), 1 for an unreadable FILE or a "
            "usage error. A byte that is not valid UTF-8 reads as U+FFFD."
        ),
    )
    read_p.add_argument("file", nargs="?", default=None, metavar="FILE", help="The markdown file to read.")
    read_p.add_argument(
        "--section",
        action="append",
        default=None,
        metavar="HEADING",
        help="Heading name without '## ' (default: State). Repeat it with --value.",
    )
    read_p.add_argument("--raw", action="store_true", help="Body mode, the default: print the body exactly as written.")
    read_p.add_argument(
        "--value",
        action="store_true",
        help=(
            "Print the first value line of each --section: blank, '#' comment and "
            "HTML comment lines are skipped and a '---' rule ends the walk."
        ),
    )
    read_p.add_argument(
        "--drop-comments",
        action="store_true",
        help="Body mode: remove every complete HTML comment from the body before printing it.",
    )
    read_p.add_argument(
        "--records",
        action="store_true",
        help=(
            "Several sections of several files in one start, written straight after 'read': "
            "read --records -- [--section=HEADING [OPTION...]]... -- FILE... Each --section takes "
            "its own --raw, --value, --drop-comments and section readings. Prints, per FILE then "
            "--section, STATUS<TAB>OUTPUT then a NUL, where STATUS and OUTPUT are the exit status "
            "and stdout of a single read of that pair (0 present, 3 absent, 1 unreadable FILE); "
            "exit 0, or 1 for a usage error."
        ),
    )
    reading = read_p.add_argument_group(
        "section readings", "How a section is found; each defaults to the status.md reading."
    )
    reading.add_argument(
        "--exact-heading",
        action="store_true",
        help="The heading line must read exactly '## HEADING' once stripped; any '##' line ends the section.",
    )
    reading.add_argument(
        "--free-spacing",
        action="store_true",
        help="'##' and each word of HEADING may be separated by any run of blanks; no inline value.",
    )
    reading.add_argument(
        "--comments",
        action="store_true",
        help="A '##' line inside an HTML comment block neither starts nor ends a section.",
    )
    reading.add_argument(
        "--end-at-subheading", action="store_true", help="A '###' (or deeper) heading ends the section too."
    )
    reading.add_argument(
        "--end-at-rule", action="store_true", help="A '---' horizontal rule starting a line ends the section too."
    )
    reading.add_argument(
        "--closed-fences",
        action="store_true",
        help="A '##' line inside a closed fenced code block neither starts nor ends a section; "
        "a fence never closed hides nothing.",
    )
    return parser


def _usage_error(args) -> str | None:
    """Return a one-line usage error for a flag combination ``read`` refuses, or None."""
    if args.value and args.raw:
        return "read: --value cannot be combined with --raw"
    if args.section and len(args.section) > 1 and not args.value:
        return "read: several --section headings need --value"
    if args.drop_comments and args.value:
        return "read: --drop-comments applies to --raw only"
    if args.exact_heading and args.free_spacing:
        return "read: --exact-heading and --free-spacing cannot be combined"
    if args.value and not args.section:
        return "read: --value needs at least one --section"
    if args.file is None:
        return "read: needs the FILE to read, e.g. md_sections read --value --section=State -- status.md"
    return None


# ---------------------------------------------------------------------------
# Command line: ``read --records``
# ---------------------------------------------------------------------------

_RECORDS_EXAMPLE = "md_sections read --records -- --section=State --value --section=Goal -- status.md"


class RecordsUsageError(ValueError):
    """A ``read --records`` request that cannot be read; its text is the one stderr line."""


def _record_spec(heading: str) -> SimpleNamespace:
    """A fresh ``--section`` request: *heading*, body mode, the status.md reading."""
    spec = SimpleNamespace(section=[heading], file="", raw=False, value=False, drop_comments=False)
    for name in READING_FLAGS:
        setattr(spec, name, False)
    return spec


def parse_records_request(args: list[str]) -> tuple[list[SimpleNamespace], list[str]]:
    """Split the arguments after ``read --records`` into section requests and FILEs.

    *args* is ``[--] [--section=HEADING [OPTION...]]... -- FILE...`` (the
    leading ``--`` may be left out; ``--section HEADING`` is accepted too).
    Each OPTION applies to the ``--section`` before it. Raises
    :class:`RecordsUsageError` naming the first problem.
    """
    rest = args[1:] if args[:1] == ["--"] else list(args)
    specs: list[SimpleNamespace] = []
    while rest and rest[0] != "--":
        token = rest.pop(0)
        if token == "--section":
            if not rest or rest[0] == "--":
                raise RecordsUsageError(f"read --records: --section needs a HEADING, e.g. {_RECORDS_EXAMPLE}")
            specs.append(_record_spec(rest.pop(0)))
        elif token.startswith("--section="):
            specs.append(_record_spec(token.partition("=")[2]))
        elif token in RECORD_OPTIONS:
            if not specs:
                raise RecordsUsageError(
                    f"read --records: {token} must follow the --section it applies to, e.g. {_RECORDS_EXAMPLE}"
                )
            setattr(specs[-1], token[2:].replace("-", "_"), True)
        elif token.startswith("-"):
            raise RecordsUsageError(
                f"read --records: unknown option '{token}'; accepted after each --section: {' '.join(RECORD_OPTIONS)}"
            )
        else:
            raise RecordsUsageError(
                f"read --records: '{token}' is not an option; end the sections with '--' and name the FILEs after it,"
                f" e.g. {_RECORDS_EXAMPLE}"
            )
    if not rest:
        raise RecordsUsageError(
            f"read --records: end the sections with '--' and name the FILEs after it, e.g. {_RECORDS_EXAMPLE}"
        )
    files = rest[1:]
    if not specs:
        raise RecordsUsageError(f"read --records: needs at least one --section, e.g. {_RECORDS_EXAMPLE}")
    if not files:
        raise RecordsUsageError(
            f"read --records: needs at least one FILE after the second '--', e.g. {_RECORDS_EXAMPLE}"
        )
    for spec in specs:
        problem = _usage_error(spec)
        if problem is not None:
            raise RecordsUsageError(f"{problem} (in read --records, at --section={spec.section[0]})")
    return specs, files


def records_output(specs: list[SimpleNamespace], files: list[str]) -> tuple[str, list[str]]:
    """Return ``read --records``' stdout and its stderr lines for *specs* over *files*.

    One record per FILE then section, in the order named:
    ``STATUS<TAB>OUTPUT`` and :data:`RECORD_END`, where STATUS and OUTPUT
    are the exit status and stdout ``read`` gives for that one section of
    that one FILE with that section's options. An unreadable FILE gives
    status 1 and empty output for each of its sections, and its
    ``cannot read`` line once per section, as that many single reads print
    it. Each FILE is read once.
    """
    records: list[str] = []
    errors: list[str] = []
    for file in files:
        text, reason = _read_text_or_reason(command_line_path(file), errors="replace")
        for spec in specs:
            if text is None:
                status, out = 1, ""
                errors.append(reason)
            elif spec.value:
                status, out = value_lines_output(text, spec.section, reading_keywords(spec))
            else:
                heading = spec.section[0].strip() or "State"
                status, out = section_body_output(
                    text, heading, reading_keywords(spec), drop_comments=spec.drop_comments
                )
            records.append(f"{status}\t{out.replace(RECORD_END, '')}{RECORD_END}")
    return "".join(records), errors


def run_records(args: list[str]) -> int:
    """Run ``read --records`` with the arguments after it; return 0, or 1 for a usage error.

    Nothing is written to stdout until every record is built, so a request
    that fails part-way prints no partial record.
    """
    try:
        specs, files = parse_records_request(args)
    except RecordsUsageError as exc:
        print(exc, file=sys.stderr)
        return 1
    out, errors = records_output(specs, files)
    for line in errors:
        print(line, file=sys.stderr)
    sys.stdout.write(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command line; return the exit status."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:2] == ["read", "--records"]:
        return run_records(argv[2:])
    args = _parser().parse_args(argv)
    if args.records:
        print(f"read: --records must come straight after 'read', e.g. {_RECORDS_EXAMPLE}", file=sys.stderr)
        return 1
    problem = _usage_error(args)
    if problem is not None:
        print(problem, file=sys.stderr)
        return 1
    text = read_text_plain(command_line_path(args.file), errors="replace")
    if text is None:
        return 1
    reading = reading_keywords(args)
    if args.value:
        return print_value_lines(text, args.section, reading)
    heading = (args.section[0].strip() if args.section else "") or "State"
    return print_section_body(text, heading, reading, drop_comments=args.drop_comments)


if __name__ == "__main__":
    sys.exit(main())
