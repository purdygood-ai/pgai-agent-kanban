"""
ini.py — the one INI reader for kanban.cfg, projects.cfg, project.cfg and
workflow.cfg.

Every Python module that reads one of those files calls this module rather
than building its own ``configparser`` parser, so all of them agree on what a
file says.

Reading is raw
--------------
Values are returned exactly as written (surrounding whitespace aside):
``%`` is an ordinary character, never an interpolation marker. That is what
the bash readers (``team/scripts/lib/ini_parser.sh``, ``projects.sh``) see
for the same files, so a Python reader and a bash reader never disagree.
Keys are case-insensitive; section names are case-sensitive. Every value
is read by the comment rule ``read_ini`` applies (:func:`strip_inline_comment`):
An inline comment -- whitespace, then ``#`` or ``;``, to the end of the line --
is stripped from a value, and what is left, when it is ``#`` or ``;`` then
whitespace then text (``pm = # note``), is a comment too and reads as empty.
A value that begins with ``#`` or ``;`` not followed by whitespace
(``#378ADD``, or a lone ``#`` status glyph) is kept.

Three ways to read
------------------
``load(path)``
    Parse a file and return the parser. A missing or unreadable file reads
    as an empty parser (no sections). A malformed file — a duplicate
    section or key, a line before the first section header — raises
    :data:`IniError`, so a caller decides whether that is fatal.

``get_value(path, section, key, default="")``
    One value, stripped. Returns *default* when the file is missing,
    unreadable or malformed, or the section or key is absent. For callers
    whose answer to every one of those is "not configured".

``read_line_value(path, section, key)``
    One value read line by line with the bash ``read_ini`` rules
    (``team/scripts/lib/ini_parser.sh``): the first ``key = value`` line of
    the section wins, keys match case-sensitively, ``=`` is the only
    delimiter, a comment is stripped by :func:`strip_inline_comment`
    (``pm = # note`` reads as empty), and a CRLF line ending reads as LF. A file
    :func:`load` would refuse (a duplicate key, a line before the first
    section) still answers. For a Python resolver whose answer must equal a
    bash resolver's for the same file.

Two ways to edit
----------------
``set_line_value(text, section, key, value, delimiter=" = ", add=True)``
    Return *text* with the first ``key = value`` line of *section* rewritten
    to ``<key><delimiter><value>``. When the section has no such line it is
    added after the section's last ``key = value`` line (or straight after
    its header), and a missing section is appended at the end -- unless
    ``add=False``, which raises :data:`NoOptionError` instead.

``remove_line_value(text, section, key)``
    Return *text* without the first ``key = value`` line of *section*;
    *text* unchanged when there is none.

Both edit text, not a parsed file, with the :func:`read_line_value` line
rules, so every comment, blank line, unrelated key and section keeps its
bytes. The result always ends with a newline. Callers write it back with
``lib/atomic_write.py``.

``projects_registry(kanban_root)``
    The ``[project:<name>]`` entries of ``<kanban_root>/projects.cfg`` in
    priority order — ascending ``priority``, file order breaking ties, an
    absent or non-integer priority counting as 999 — the same order
    ``projects_cfg_list`` in ``team/scripts/lib/projects.sh`` prints. Read
    by that reader's rules where they differ from :func:`load`'s: an
    indented section header is a header, and a project with two sections
    is one entry whose later values win. A section whose name fails the
    project-name rule (``[project:bad.name]``, ``[project:My_App]``,
    ``[project:]``), and a header with anything but whitespace after its
    ``]`` (``[project:alpha] # first``), is no entry, and its keys belong
    to no project. A missing projects.cfg is an empty registry; a malformed
    one raises :data:`IniError`.

``project_name_rule()`` / ``is_project_name(name)``
    The project-name rule, defined once as ``PROJECTS_CFG_NAME_RE`` in
    ``team/scripts/lib/projects_cfg.sh`` and read from there, so the bash
    and Python readers and the registry verbs hold the same rule. A tree
    missing that definition raises :class:`ProjectNameRuleError`.

``project_enabled(kanban_root, project)``
    Whether projects.cfg leaves *project* enabled -- the one answer every
    wake, discovery and OVERWATCH loop, and ``why``, act on. An inline
    comment after the value is stripped first. An absent key, an empty
    value or ``true`` (case-insensitive) leaves the project enabled;
    ``false`` disables it, and any other value disables it too, with one
    warning on stderr per process -- an operator who edited the value
    meant to change it. The bash twin is ``projects_cfg_enabled`` in
    ``team/scripts/lib/projects.sh``; a change to the rule here needs the
    same change there. :func:`parse_project_enabled` is the rule alone, on
    one raw value. Read-only listings (:func:`projects_registry`) still
    list a disabled project.

Command line
------------
``python3 -m pgai_agent_kanban.lib.ini get [--parsed] FILE SECTION KEY
[SECTION KEY ...]`` prints one line per SECTION KEY pair,
``SECTION<TAB>KEY<TAB>set<TAB>VALUE`` or ``SECTION<TAB>KEY<TAB>absent<TAB>``:
the value :func:`read_line_value` reads, or with ``--parsed`` the value
:func:`load` parses (what :func:`get_value` returns). A bash caller compares
either with ``read_ini`` for the same file. Exit 0; 2 on a usage error or,
with ``--parsed``, a file :func:`load` refuses (the parse error on stderr).

Errors
------
:data:`IniError` is the base of every parse error; :data:`NoSectionError`
and :data:`NoOptionError` are what the parser's own ``get``/``getint`` raise
for an absent section or key. They are re-exported so callers catch them
without importing ``configparser`` themselves.

Public API:
    IniParser, IniError, NoSectionError, NoOptionError
    load(path) -> IniParser
    get_value(path, section, key, default="") -> str
    read_line_value(path, section, key) -> str | None
    set_line_value(text, section, key, value, delimiter=" = ", add=True) -> str
    remove_line_value(text, section, key) -> str
    split_lines(text) -> list[str]
    strip_inline_comment(value) -> str
    ProjectEntry
    projects_registry(kanban_root) -> list[ProjectEntry]
    ProjectNameRuleError
    project_name_rule() -> re.Pattern
    is_project_name(name) -> bool
    parse_project_enabled(raw) -> tuple[bool, bool]
    project_enabled(kanban_root, project) -> bool
"""

from __future__ import annotations

import configparser
import dataclasses
import functools
import os
import pathlib
import re
import sys
from typing import Union
from collections.abc import Mapping

# Run by file path (``python3 .../ini.py``), this module has no parent
# package and the interpreter puts only its own directory on sys.path, so the
# package import below would not resolve. Put this file's own package root --
# the directory holding the pgai_agent_kanban/ this file sits in -- at the
# front of sys.path so the import resolves from the same tree, never another.
# Imported as a package member, sys.path is untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.error_contract import format_error_contract  # noqa: E402

__all__ = [
    "IniError",
    "IniParser",
    "NoOptionError",
    "NoSectionError",
    "ProjectEntry",
    "ProjectNameRuleError",
    "get_value",
    "is_project_name",
    "load",
    "parse_project_enabled",
    "project_enabled",
    "project_name_rule",
    "projects_registry",
    "read_line_value",
    "remove_line_value",
    "set_line_value",
    "split_lines",
    "strip_inline_comment",
]

#: The parser type :func:`load` returns (for annotations).
IniParser = configparser.RawConfigParser

#: Base class of every INI parse error.
IniError = configparser.Error

#: Raised by ``IniParser.get``/``getint`` for an absent section.
NoSectionError = configparser.NoSectionError

#: Raised by ``IniParser.get``/``getint`` for an absent key.
NoOptionError = configparser.NoOptionError

PathLike = Union[str, "os.PathLike[str]"]

#: Priority given to a projects.cfg entry with no usable ``priority`` key,
#: matching the bash registry reader.
DEFAULT_PROJECT_PRIORITY = 999

_PROJECT_SECTION_PREFIX = "project:"

#: The bash library that defines the project-name rule
#: (``PROJECTS_CFG_NAME_RE``), in this tree's own ``scripts/lib/`` --
#: ``team/scripts/lib/`` in a checkout, ``<kanban_root>/scripts/lib/`` in a
#: live install -- so each tree reads its own copy.
PROJECT_NAME_RULE_FILE = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "projects_cfg.sh"

#: The one ``PROJECTS_CFG_NAME_RE='...'`` assignment line in
#: :data:`PROJECT_NAME_RULE_FILE` (surrounding blanks tolerated).
_NAME_RULE_ASSIGNMENT_RE = re.compile(r"^[ \t]*PROJECTS_CFG_NAME_RE[ \t]*=[ \t]*'([^'\n]+)'[ \t]*$", re.MULTILINE)


class ProjectNameRuleError(RuntimeError):
    """The project-name rule's definition is missing or unreadable.

    The message is the dual-channel error/message/remedy block and names the
    file that was read.
    """


@functools.cache
def _load_project_name_rule(path: str) -> re.Pattern[str]:
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        found, reason = None, f"could not be read ({exc.__class__.__name__}: {exc})"
    else:
        found = _NAME_RULE_ASSIGNMENT_RE.search(text)
        reason = "holds no single-quoted PROJECTS_CFG_NAME_RE= assignment line"
    if found is None:
        # BLOCK-WORTHY (docs/blocking-site-census.md): an unusable build --
        # the tree's own project-name rule is missing, so no registry reader
        # can tell a project from a mistyped section.
        # CENSUS-ANCHOR: ini-name-rule-missing-01
        raise ProjectNameRuleError(
            format_error_contract(
                "ini.project_name_rule_missing",
                f"The project-name rule could not be loaded: {path} {reason}. Every "
                "projects.cfg reader takes the rule from that file, so none can list projects.",
                f"restore {path} from the release that installed this tree, or from " "version control in a checkout",
            )
        )
    return re.compile(found.group(1))


def project_name_rule() -> re.Pattern[str]:
    """Return the project-name rule as a compiled, anchored pattern.

    The rule is ``PROJECTS_CFG_NAME_RE`` in ``team/scripts/lib/projects_cfg.sh``
    (:data:`PROJECT_NAME_RULE_FILE`) -- its one definition, which the bash
    registry readers use directly -- read once per process. Match a whole
    name with ``fullmatch``.

    Raises:
        ProjectNameRuleError: The file is missing or unreadable, or holds no
            ``PROJECTS_CFG_NAME_RE='...'`` line.
    """
    return _load_project_name_rule(str(PROJECT_NAME_RULE_FILE))


def is_project_name(name: str) -> bool:
    """True when *name* satisfies the project-name rule (:func:`project_name_rule`).

    Raises:
        ProjectNameRuleError: As :func:`project_name_rule`.
    """
    return project_name_rule().fullmatch(name) is not None


# The read_ini line rules: a section header starts in column 0; blank lines
# and lines whose first non-blank character is '#' or ';' are skipped; an
# inline comment needs whitespace before its marker; a value left as a marker,
# whitespace and text is a comment with nothing before it.
_LINE_SECTION_OPEN_RE = re.compile(r"^\[[ \t]*")
_LINE_SECTION_CLOSE_RE = re.compile(r"[ \t]*\].*$")
_LINE_SKIP_RE = re.compile(r"^[ \t]*([#;].*)?$")
_LINE_INLINE_COMMENT_RE = re.compile(r"[ \t]+[#;].*$")
_LINE_COMMENT_ONLY_VALUE_RE = re.compile(r"^[#;][ \t]+[^ \t]")


def strip_inline_comment(value: str) -> str:
    """Return *value* as ``read_ini`` reads the text after a key's ``=``.

    Leading blanks go, then a trailing inline comment (blanks, then ``#``
    or ``;``, to the end), then trailing blanks. What is left, when it is
    ``#`` or ``;`` then blanks then text (``pm = # note``), is a comment
    with no value before it and reads as ``""``. A value that begins with
    ``#`` or ``;`` not followed by a blank (``#378ADD``, a lone ``#``) and
    a ``#`` with no blank before it (``a#b``) are kept. The one comment
    rule :func:`load`, :func:`get_value`, :func:`read_line_value` and
    :func:`projects_registry` share with ``team/scripts/lib/ini_parser.sh``.

    Args:
        value: The raw text after ``=`` on one line.

    Returns:
        The value with the comment and surrounding blanks removed; ``""``
        for a value that is only a comment.
    """
    value = value.lstrip(" \t")
    value = _LINE_INLINE_COMMENT_RE.sub("", value, count=1)
    value = value.rstrip(" \t")
    if _LINE_COMMENT_ONLY_VALUE_RE.match(value):
        return ""
    return value


def _strip_parsed_comments(parser: IniParser) -> IniParser:
    """Strip an inline comment from every value *parser* holds, in place.

    Each line of a continued (multi-line) value is stripped on its own.
    ``[DEFAULT]`` values are stripped first, so a section only rewrites a
    value it sets itself.
    """

    def clean(raw: str) -> str:
        return "\n".join(strip_inline_comment(line) for line in raw.split("\n"))

    defaults = parser.defaults()
    for key, raw in list(defaults.items()):
        if raw is not None:
            defaults[key] = clean(raw)
    for section in parser.sections():
        for key, raw in parser.items(section, raw=True):
            if raw is None:
                continue
            cleaned = clean(raw)
            if cleaned != raw:
                parser.set(section, key, cleaned)
    return parser


def load(path: PathLike) -> IniParser:
    """Parse the INI file at *path* without interpolation.

    Every value has its trailing inline comment stripped
    (:func:`strip_inline_comment`), as ``read_ini`` reads the same line.

    Args:
        path: File to read, decoded as UTF-8.

    Returns:
        The parsed file. A missing or unreadable file yields a parser with
        no sections.

    Raises:
        IniError: The file exists but is not valid INI (for example a
            duplicate section or key, or text before the first section).
        UnicodeDecodeError: The file is not valid UTF-8.
    """
    parser = IniParser()
    parser.read(os.fspath(path), encoding="utf-8")
    return _strip_parsed_comments(parser)


def get_value(path: PathLike, section: str, key: str, default: str = "") -> str:
    """Return ``[section] key`` from the INI file at *path*, stripped.

    Args:
        path:    File to read.
        section: Section name, exactly as written in the file.
        key:     Key name (case-insensitive).
        default: Returned when the file is missing, unreadable or malformed,
                 or the section or key is absent.

    Returns:
        The value with a trailing inline comment and surrounding whitespace
        removed (an empty value reads as ``""``), or *default*.
    """
    if not os.path.isfile(path):
        return default
    try:
        parser = load(path)
    except (IniError, UnicodeDecodeError):
        return default
    if not parser.has_option(section, key):
        return default
    return parser.get(section, key).strip()


def read_line_value(path: PathLike, section: str, key: str) -> str | None:
    """Return ``[section] key`` from *path* by the bash ``read_ini`` rules.

    The line-for-line Python form of ``read_ini`` in
    ``team/scripts/lib/ini_parser.sh``, for a caller whose answer must
    equal a bash resolver's for the same file. It strips an inline comment
    (``deferred_bugs = true  # on``) as :func:`get_value` does; unlike
    :func:`get_value` it matches *key* case-sensitively and reads a file
    :func:`load` would refuse as malformed.

    Args:
        path:    File to read, decoded as UTF-8 (undecodable bytes are
                 replaced).
        section: Section name; ``[ section ]`` matches ``section``.
        key:     Key name, matched exactly after trimming blanks.

    Returns:
        The first matching value with leading blanks, an inline comment and
        trailing blanks removed (``""`` for ``key =``), or ``None`` when the
        file is missing or unreadable or the section or key is absent.
    """
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_section = False
    for line in text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("["):
            name = _LINE_SECTION_CLOSE_RE.sub("", _LINE_SECTION_OPEN_RE.sub("", line, count=1), count=1)
            in_section = name == section
            continue
        if not in_section or _LINE_SKIP_RE.match(line):
            continue
        raw_key, sep, raw_value = line.partition("=")
        if not sep or raw_key.strip(" \t") != key:
            continue
        return strip_inline_comment(raw_value)
    return None


def _section_name(line: str) -> str | None:
    """Return the section a header line opens, or None for any other line."""
    if not line.startswith("["):
        return None
    return _LINE_SECTION_CLOSE_RE.sub("", _LINE_SECTION_OPEN_RE.sub("", line, count=1), count=1)


def _is_data_line(line: str) -> bool:
    """True for a ``key = value`` line (not blank, not a comment, has ``=``)."""
    return not _LINE_SKIP_RE.match(line) and "=" in line


def _line_key(line: str) -> str:
    return line.partition("=")[0].strip(" \t")


def split_lines(text: str) -> list[str]:
    """Split *text* on LF; a final newline does not start an extra line.

    These are the records awk reads from the same text. Shared by every
    module that walks a file line by line the way the shell readers do.

    A CR before the LF stays on its line, so an untouched CRLF line is
    written back byte for byte.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _join_lines(lines: list[str]) -> str:
    return "".join(f"{line}\n" for line in lines)


def _locate(lines: list[str], section: str, key: str) -> tuple[int | None, int | None, int | None]:
    """Return ``(header, last_data, match)`` line indexes for *section*/*key*.

    *header* is the section's first header line, *last_data* the last
    ``key = value`` line of that section (None when it has none), and
    *match* the first line in it whose key is *key*. Each is None when
    absent. Only the first occurrence of the section is searched.
    """
    header = last_data = match = None
    in_section = False
    for index, raw in enumerate(lines):
        line = raw[:-1] if raw.endswith("\r") else raw
        name = _section_name(line)
        if name is not None:
            if in_section:
                break
            if name == section and header is None:
                header, in_section = index, True
            continue
        if not in_section or not _is_data_line(line):
            continue
        last_data = index
        if match is None and _line_key(line) == key:
            match = index
    return header, last_data, match


def set_line_value(
    text: str,
    section: str,
    key: str,
    value: str,
    *,
    delimiter: str = " = ",
    add: bool = True,
) -> str:
    """Return *text* with ``[section] key`` set to *value*, every other line kept.

    The first ``key = value`` line of *section* (matched by the
    :func:`read_line_value` rules: header in column 0, key compared exactly
    after trimming blanks, blank and comment lines skipped) is replaced by
    ``<key><delimiter><value>``. Without one, that line is added after the
    section's last ``key = value`` line, or straight after its header when
    it has none; without the section, ``[section]`` and the line are
    appended at the end, after a blank line.

    Args:
        text:      The file's text.
        section:   Section name.
        key:       Key name.
        value:     Value to write, as is.
        delimiter: Text between key and value (``"="`` writes ``key=value``).
        add:       When False, a missing key or section raises instead of
                   being added.

    Returns:
        The edited text, ending with a newline.

    Raises:
        NoOptionError: ``add`` is False and *section* has no *key* line
            (or there is no *section*).
    """
    lines = split_lines(text)
    header, last_data, match = _locate(lines, section, key)
    new_line = f"{key}{delimiter}{value}"
    if match is not None:
        lines[match] = new_line
    elif not add:
        raise NoOptionError(key, section)
    elif header is not None:
        lines.insert((last_data if last_data is not None else header) + 1, new_line)
    else:
        if lines and lines[-1].strip(" \t\r") != "":
            lines.append("")
        lines.extend([f"[{section}]", new_line])
    return _join_lines(lines)


def remove_line_value(text: str, section: str, key: str) -> str:
    """Return *text* without the first ``[section] key`` line.

    The line is found by the same rules as :func:`set_line_value`. When
    there is none, *text* is returned exactly as given.

    Args:
        text:    The file's text.
        section: Section name.
        key:     Key name.

    Returns:
        The edited text, ending with a newline, or *text* unchanged.
    """
    lines = split_lines(text)
    _header, _last, match = _locate(lines, section, key)
    if match is None:
        return text
    del lines[match]
    return _join_lines(lines)


@dataclasses.dataclass(frozen=True)
class ProjectEntry:
    """One ``[project:<name>]`` section of projects.cfg.

    Attributes:
        name:          Project name (the text after ``project:``).
        priority:      ``priority`` as an integer; 999 when absent or not an
                       integer.
        section_index: Position of this section among ALL sections of the
                       file (0-based, other section types included) — the
                       registration order the palette fallback colours by.
        options:       Every key of the section, values as written less a
                       trailing inline comment (:func:`strip_inline_comment`).
    """

    name: str
    priority: int
    section_index: int
    options: Mapping[str, str]

    @property
    def color(self) -> str:
        """``dashboard_color``, stripped; ``""`` when absent."""
        return self.options.get("dashboard_color", "").strip()


def _parse_priority(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_PROJECT_PRIORITY
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_PROJECT_PRIORITY


# Leading whitespace before a section header. projects_cfg_list reads an
# indented header as a header; configparser would read it as a continuation
# of the previous value, so the registry reader drops the indent first.
_INDENTED_SECTION_RE = re.compile(r"^[ \t\f\v]+(?=\[)", re.M)

# A section header for the registry reader, matched against the stripped
# line. It matches exactly the lines configparser's own rule does (a "["
# then a "]" further on; "[project:broken" stays a parse error), and differs
# only in the name: a line that ends in "]" names the text up to that last
# "]", while one with text after its "]" -- "[project:alpha] # first" --
# names all of its text after the "[". Such a line still starts a section
# (whose keys belong to no project) but never one the project-name rule
# accepts, as projects_cfg_list reads it; configparser's own rule would drop
# the trailing comment and register "alpha".
_REGISTRY_SECTCRE = re.compile(r"\[(?P<header>.+(?=\]$)|.+\].*)\]?$")


def _load_registry(cfg_path: pathlib.Path) -> IniParser:
    """Parse projects.cfg by the bash registry reader's rules.

    Unlike :func:`load`, a repeated section merges into the first (later
    values win) and a repeated key keeps its last value, as
    ``projects_cfg_list`` reads them, an indented section header is a
    header, and a header with text after its closing ``]`` keeps that text
    in its section name (see ``_REGISTRY_SECTCRE``). ``#`` and ``;`` lines
    are comments and every value has its inline comment stripped, as for
    :func:`load`. An unreadable file reads as empty, as for :func:`load`.
    """
    parser = IniParser(strict=False)
    parser.SECTCRE = _REGISTRY_SECTCRE
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except OSError:
        return parser
    parser.read_string(_INDENTED_SECTION_RE.sub("", text), source=str(cfg_path))
    return _strip_parsed_comments(parser)


def projects_registry(kanban_root: PathLike) -> list[ProjectEntry]:
    """Return the projects registered in ``<kanban_root>/projects.cfg``.

    The file is read as ``projects_cfg_list`` (``team/scripts/lib/projects.sh``)
    reads it, so both list the same projects: a leading ``#`` or ``;``
    comment line, an inline comment after a value (``enabled = false  # parked``,
    stripped by :func:`strip_inline_comment`) and an indented
    ``[project:<name>]`` header are INI, and a name
    with more than one section is one entry -- at its first section's
    position, holding every key its sections set, the later section's value
    winning where both set the same key. That tolerance is this reader's
    alone; :func:`load` still refuses a duplicate section in any other file.

    A ``[project:<name>]`` section whose name fails the project-name rule
    (:func:`project_name_rule`) -- such as ``[project:bad.name]``,
    ``[project:bad name]``, ``[project:My_App]`` or ``[project:]`` -- is
    left out, as ``projects_cfg_list`` leaves it out: its keys belong to no
    project, so a ``priority`` under it moves no listed project.
    ``pgai_agent_kanban.ops.projects.unaccepted_project_names`` names such
    sections. A header line with anything but whitespace after its closing
    ``]`` (``[project:alpha] # first``) is no project section either, as for
    ``projects_cfg_list``; its keys too belong to no project.

    Args:
        kanban_root: The kanban root directory.

    Returns:
        One :class:`ProjectEntry` per registered name, sorted by
        ``(priority, section_index)``. Empty when projects.cfg is absent or
        registers no project.

    Raises:
        IniError: projects.cfg exists but is not valid INI (for example
            text before the first section header).
        UnicodeDecodeError: projects.cfg is not valid UTF-8.
        ProjectNameRuleError: The project-name rule cannot be loaded.
    """
    cfg_path = pathlib.Path(kanban_root) / "projects.cfg"
    if not cfg_path.is_file():
        return []
    parser = _load_registry(cfg_path)
    entries: list[ProjectEntry] = []
    for index, section in enumerate(parser.sections()):
        if not section.startswith(_PROJECT_SECTION_PREFIX):
            continue
        name = section[len(_PROJECT_SECTION_PREFIX) :]
        if not is_project_name(name):
            continue
        options = dict(parser.items(section))
        entries.append(
            ProjectEntry(
                name=name,
                priority=_parse_priority(options.get("priority")),
                section_index=index,
                options=options,
            )
        )
    entries.sort(key=lambda entry: (entry.priority, entry.section_index))
    return entries


#: The one ``enabled`` value that disables a project (compared lowercased).
PROJECT_DISABLED_VALUE = "false"

#: ``enabled`` values that leave a project enabled (no warning)
#: (compared lowercased); ``""`` is an absent key or an empty value.
_PROJECT_ENABLED_VALUES = frozenset({"", "true"})

#: ``(projects.cfg path, project, raw value)`` already warned about in this
#: process, so each unrecognised value is narrated once.
_ENABLED_WARNED: set[tuple[str, str, str]] = set()


def parse_project_enabled(raw: str | None) -> tuple[bool, bool]:
    """Read one raw projects.cfg ``enabled`` value.

    Args:
        raw: The value as written, or None when the key is absent. An
             inline comment after it is stripped first.

    Returns:
        ``(enabled, recognised)``. An absent key, an empty value and
        ``true`` (any case) give ``(True, True)``; ``false`` gives
        ``(False, True)``. Any other value gives ``(False, False)``: the
        project is left disabled, and the value is worth a warning.
    """
    value = strip_inline_comment(raw or "").strip().lower()
    if value == PROJECT_DISABLED_VALUE:
        return False, True
    if value in _PROJECT_ENABLED_VALUES:
        return True, True
    return False, False


def project_enabled(kanban_root: PathLike, project: str) -> bool:
    """True unless ``<kanban_root>/projects.cfg`` disables *project*.

    A project projects.cfg does not register, or a missing projects.cfg,
    reads as enabled. ``enabled=false`` disables it. An unrecognised value
    (``enabled=no``) disables it too and prints one warning per process on
    stderr naming the value and the fix.

    Raises:
        IniError: projects.cfg exists but is not valid INI.
    """
    for entry in projects_registry(kanban_root):
        if entry.name != project:
            continue
        raw = entry.options.get("enabled")
        enabled, recognised = parse_project_enabled(raw)
        if not recognised:
            key = (str(pathlib.Path(kanban_root) / "projects.cfg"), project, raw or "")
            if key not in _ENABLED_WARNED:
                _ENABLED_WARNED.add(key)
                print(
                    f"[projects.cfg] WARNING: enabled for '{project}' is '{(raw or '').strip()}' "
                    "(only true or false are recognised); treating the project as disabled "
                    "-- set enabled=true to run it or enabled=false to keep it paused and silence this warning",
                    file=sys.stderr,
                )
        return enabled
    return True


_CLI_USAGE = "usage: python3 -m pgai_agent_kanban.lib.ini get [--parsed] FILE SECTION KEY [SECTION KEY ...]"


def _cli_get(path: str, pairs: list[tuple[str, str]], parsed: bool) -> int:
    """Print one ``SECTION<TAB>KEY<TAB>set|absent<TAB>VALUE`` line per pair."""
    parser: IniParser | None = None
    if parsed:
        try:
            parser = load(path)
        except (IniError, UnicodeDecodeError) as exc:
            print(f"ini: {path} does not parse: {exc}", file=sys.stderr)
            return 2
    for section, key in pairs:
        if parser is not None:
            value = parser.get(section, key).strip() if parser.has_option(section, key) else None
        else:
            value = read_line_value(path, section, key)
        state = "absent" if value is None else "set"
        print(f"{section}\t{key}\t{state}\t{value or ''}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; see "Command line" in the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if not args or args[0] != "get":
        print(_CLI_USAGE, file=sys.stderr)
        return 2
    args = args[1:]
    parsed = "--parsed" in args
    args = [arg for arg in args if arg != "--parsed"]
    if len(args) < 3 or len(args) % 2 != 1:
        print(_CLI_USAGE, file=sys.stderr)
        return 2
    path, rest = args[0], args[1:]
    return _cli_get(path, list(zip(rest[0::2], rest[1::2])), parsed)


if __name__ == "__main__":
    sys.exit(main())
