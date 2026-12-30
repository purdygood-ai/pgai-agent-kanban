#!/usr/bin/env python3
"""
lint_temp_names.py
==================
Quality-class lint: compares the temp names the kanban's code creates with
the one name list, ``team/pgai_agent_kanban/lib/temp_names.py``.

The temp purge removes only what the name list names, so a name the code
makes but the list does not carry is never cleaned up, and a listed name
nothing makes is dead weight. This lint derives the creator set from the
code and reports each name found on one side only.

What counts as a creator
------------------------
Bash, every script under team/scripts and team/verification (comments and
heredoc text skipped; team/scripts/lib/temp.sh, which defines the helpers,
is read for joins only):

  - the first argument of ``pgai_mktemp`` / ``pgai_mktemp_d`` (the name is
    ``<prefix>.XXXXXX``; no argument means the ``pgai_tmp`` default) and of
    ``pgai_temp_subdir`` (its first path segment), whether the call is inside
    ``$(...)`` or a command of its own;
  - a fixed name joined to the temp root: ``$(pgai_temp_dir)/NAME``,
    ``$(pgai_project_temp_dir ...)/NAME``, ``${PGAI_AGENT_KANBAN_TEMP_DIR}/NAME``,
    ``${PP_TEMP_DIR}/NAME``, or ``${VAR}/NAME`` where every assignment of
    VAR in the file is one of those roots or empty (the "no root" fallback).
    A root may drop its trailing slash first (``${VAR%/}/NAME``);
  - a ``printf`` format that joins a fixed name to the temp root:
    ``printf '%s/NAME/...' "$(pgai_temp_dir)"``, the root being the
    argument the leading ``%s`` takes (arguments may follow on ``\\``
    continuation lines).

A join through ``projects/<project>/NAME`` makes NAME in a project subtree,
so NAME is the name matched (the same list serves both levels).

Python, every module under team/pgai_agent_kanban, team/scripts and
team/pm-agent (test directories skipped), read as a syntax tree and never
imported:

  - a ``tempfile`` call given ``dir=`` of the temp root (its ``prefix``,
    default ``tmp``, and ``suffix`` make the name);
  - a fixed name joined to the temp root with ``/``, ``os.path.join``,
    ``.joinpath`` or an f-string ``f"{root}/NAME"``.

The temp root in Python is a call to ``resolve_temp_root``,
``route_temp_root`` or ``kanban_temp_root``, or to ``ensure_temp_root``
given no path or the temp root, wrapped or not in ``str()`` /
``Path()``; a function of the same module that returns it; a variable
every assignment of which is one; or a parameter every in-module call
passes one for (so ``unwind-rc``'s backup folder, built from a parameter,
is found).

Part of a name built from a variable (``${PROJECT_NAME}-notes.patch``,
``f"{root}/unwind-rc-{version}-backup-{stamp}"``) is matched as a
wildcard. A name with no literal part at all (``pgai_mktemp "$prefix"``,
``root / name``) cannot be resolved: that call site is reported by file
and line instead.

Findings (one per instance)
---------------------------
  unlisted    a creator makes a name no list entry matches;
  uncreated   a list entry no creator makes (entries whose creator is
              ``DECLARED`` -- left by an earlier release or made outside
              the code -- are acknowledged, never reported);
  unresolved  a creator call site whose name the lint cannot resolve;
  unused      a VARIABLE_NAME_SITES entry of the name list that accepts no
              variable-name site: either it matches no site (its code
              moved or changed), or it is surplus -- every site in its file
              holding its statement is already accepted by another entry.

A call site whose name comes from a variable on purpose is accepted
rather than reported when the name list's ``VARIABLE_NAME_SITES`` names
it: its file and the command it is on (comment dropped, continuations
joined, runs of whitespace compared as one space), with the reason every
name it can make is accounted for. The match is exact, so another
variable-name call -- in the same file, or the same command in another
file -- is still reported as unresolved. One entry accepts one call site:
when its file holds the same command more than once, the entry accepts
the one on the lowest line and every further one is reported as
unresolved (a second entry with the same file and statement accepts the
next one).

How to clear a finding
----------------------
  unlisted    add the name to TEMP_NAMES in the name list, e.g.
              ``_entry("newname.*", "team/scripts/log-filter.sh", SELF),``, with
              the class and age rule that fit it;
  uncreated   remove the entry, or, when the name is still made outside
              the code (or by an earlier release), set its creator to
              ``DECLARED`` with a note saying where it comes from;
  unresolved  give the call a literal name; or, when the variable name is
              deliberate and every name it can produce is accounted for,
              add a ``VariableSite(file, statement, reason)`` to
              VARIABLE_NAME_SITES in the name list, the statement copied
              from the line the finding names and the reason saying why
              its names are covered;
  unused      for an entry matching no site, update its statement to the
              site's current command, or remove the entry when the site is
              gone; for a surplus entry, remove it (the other entry already
              accepts the site).

CONVERT (quality class, team/SOP-core.md "Gates and Refusals"): a name
missing from the list leaves litter behind, with zero runtime-failure
risk. Every finding is printed and, with --findings-file, written as a
JSON array (the shape pgai_agent_kanban.lint.findings defines); both gated
runners merge it per instance with gated_runner_merge_findings_file. The
lint reads files only; the name list is the one module it loads from the
tree it scans.

Exit codes
----------
  0   Scan ran, whatever it found.
  2   Usage error, or the repository root or its name list is missing.

Usage
-----
  python3 team/scripts/lint_temp_names.py [--repo-root PATH]
                                          [--findings-file PATH] [--verbose]

Examples
--------
  # From the repository root:
  python3 team/scripts/lint_temp_names.py

  # Record findings for a downstream merge:
  python3 team/scripts/lint_temp_names.py \\
      --findings-file "${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/temp_names.json"
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import functools
import importlib.util
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

# The finding shape lives in the team package beside scripts/; this script is
# run directly as well as imported, so the package root is put on sys.path
# from this file's own location.
_TEAM_DIR = Path(__file__).resolve().parent.parent  # team/
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))
from pgai_agent_kanban.lint.findings import quality_finding, write_findings_file  # noqa: E402

_LINT_NAME = "temp_names"
#: The name list, relative to the repository root.
NAMES_MODULE = "team/pgai_agent_kanban/lib/temp_names.py"
#: Directories whose bash scripts are read, relative to the repository root.
BASH_DIRS = ("team/scripts", "team/verification")
#: Directories whose Python modules are read, relative to the repository root.
PYTHON_DIRS = ("team/pgai_agent_kanban", "team/scripts", "team/pm-agent")
#: The library that defines the creator helpers: its own joins are the helpers' bodies.
_HELPER_LIBRARY = "team/scripts/lib/temp.sh"
#: Directory names never descended into.
_SKIPPED_DIRS = frozenset({"tests", "fixtures", "__pycache__", ".venv", "node_modules", ".git"})

#: What a variable part of a name is replaced with when the name is matched.
_PLACEHOLDER = "v1"
#: What the random part of a mktemp / tempfile name is replaced with.
_RANDOM_PART = "a1B2c3"
#: The shell's PID expansion ($$), as it appears in a matched name.
_PID_PART = "12345"


@dataclasses.dataclass(frozen=True)
class Site:
    """One place in the code that makes a top-level temp name.

    ``name`` is a sample of the name it makes (variable parts replaced by a
    placeholder), or None when the name has no literal part to match.
    """

    file: str
    line: int
    how: str
    written: str
    name: str | None
    #: The command the site is on, whitespace-collapsed; filled in for unresolved sites only.
    statement: str = ""


# ---------------------------------------------------------------------------
# Name samples
# ---------------------------------------------------------------------------


def _top_segment(sample: str, literal: str) -> tuple[str, str]:
    """The first path segment of a sample and of its literal-only twin."""
    return sample.lstrip("/").split("/", 1)[0], literal.lstrip("/").split("/", 1)[0]


def _resolved(literal: str) -> bool:
    """True when a name's literal part (variables and random runs removed) holds a letter or digit."""
    return re.search(r"[A-Za-z0-9]", re.sub(r"X{3,}", "", literal)) is not None


# ---------------------------------------------------------------------------
# Bash
# ---------------------------------------------------------------------------

_HEREDOC_RE = re.compile(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_HELPER_CALL_RE = re.compile(
    r"(?:^\s*|[;&|({!]\s*|\$\(\s*|\b(?:then|do|else|time)\s+)"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"(pgai_mktemp_d|pgai_mktemp|pgai_temp_subdir)\b(?!\s*\()(?P<rest>.*)"
)
_ROOT_FUNC_CORE = r"\$\(\s*pgai_(?:project_)?temp_dir\b[^()]*\)"
_ROOT_ENV_NAMES = ("PGAI_AGENT_KANBAN_TEMP_DIR", "PP_TEMP_DIR")
_SEGMENT_RE = r"(?:\$\{[^{}]*\}|\$\([^()]*\)|\$\$|\$[A-Za-z_][A-Za-z0-9_]*|[A-Za-z0-9._+,:@%-])+"
_BASH_VAR_PART_RE = re.compile(r"\$\{[^{}]*\}|\$\([^()]*\)|\$[A-Za-z_][A-Za-z0-9_]*")
_PYTHON_MODULE_CALL_RE = re.compile(r"(?:\bpp_run_ops|\bpython3?\s+-m)\s+(pgai_agent_kanban(?:\.\w+)+)(.*)")
_ASSIGN_RE = re.compile(
    r"(?:^\s*|[;&|]\s*|\b(?:local|export|readonly|declare(?:\s+-\w+)*)\s+)([A-Za-z_][A-Za-z0-9_]*)="
)
#: A declaration command, whose every later word may be one more assignment (``local a="$1" b=...``).
_DECLARATION_RE = re.compile(r"\b(?:local|export|readonly|declare|typeset)(?:\s+-\w+)*\s+")
#: A declaration that makes its names local to the function it runs in (group 1: its options).
_LOCAL_DECLARATION_RE = re.compile(r"\b(?:local|declare|typeset)((?:\s+-\w+)*)\s+")
#: The first line of a function definition (group 1: its indent): ``name() {`` or ``function name``.
_FUNCTION_RE = re.compile(
    r"^(\s*)(?:function\s+[A-Za-z_][A-Za-z0-9_:.-]*(?:\s*\(\s*\))?|[A-Za-z_][A-Za-z0-9_:.-]*\s*\(\s*\))"
)
_WORD_ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
#: An empty assignment value: the "no root" fallback beside a root (``|| dir=""``).
_EMPTY_VALUES = frozenset({"", '""', "''"})
#: ``printf`` and its options, ahead of the format word.
_PRINTF_RE = re.compile(r"(?<![\w.-])printf\s+(?:-v\s+\S+\s+)?(?:--\s+)?")
#: One printf conversion (``%s``, ``%05d``), or the escaped percent sign ``%%``.
_PRINTF_CONVERSION_RE = re.compile(r"%(%|[-+ #0-9.]*[A-Za-z])")
#: The path joined to a root: its first segment, and, under ``projects/``, the project and the name in it.
_JOINED_PATH = rf"({_SEGMENT_RE})(?:/({_SEGMENT_RE})/({_SEGMENT_RE}))?"
_JOINED_PATH_RE = re.compile(_JOINED_PATH)
#: The temp root's folder of project subtrees (``pgai_project_temp_dir``'s parent).
_PROJECTS_SEGMENT = "projects"


def _var_expr(names: tuple[str, ...] | list[str] | set[str]) -> str:
    """A regex matching ``$NAME`` / ``${NAME}`` / ``${NAME:-default}`` / ``${NAME%/}`` for any of *names*."""
    alt = "|".join(re.escape(n) for n in sorted(names))
    return rf"\$\{{(?:{alt})(?::?[-=][^{{}}]*|%%?/)?\}}|\$(?:{alt})\b"


def _strip_comment(line: str) -> str:
    """*line* without a trailing comment: a ``#`` outside quotes that starts a word."""
    quote = ""
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t;"):
            return line[:index]
    return line


def bash_code_lines(text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line number, code)`` for each line of a bash script that is code.

    Full-line and trailing comments are removed and heredoc bodies skipped
    (help text and quoted documents, never commands).
    """
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        code = _strip_comment(lines[index])
        yield index + 1, code
        delimiters = [m.group(2) for m in _HEREDOC_RE.finditer(code)]
        index += 1
        for delimiter in delimiters:
            while index < len(lines) and lines[index].strip() != delimiter:
                index += 1
            index += 1


def _bash_word(rest: str) -> str | None:
    """The first shell word of *rest*, quotes and ``$(...)`` / ``${...}`` kept whole, or None when it has none."""
    rest = rest.lstrip()
    if not rest or rest[0] in ";|&)`" or re.match(r"\d*[<>]", rest):
        return None
    word: list[str] = []
    stack: list[str] = []
    index = 0
    while index < len(rest):
        char = rest[index]
        pair = rest[index : index + 2]
        top = stack[-1] if stack else ""
        if top == "'":
            word.append(char)
            if char == "'":
                stack.pop()
        elif char == "\\" and index + 1 < len(rest):
            word.append(pair)
            index += 1
        elif pair in ("$(", "${"):
            stack.append(pair[1])
            word.append(pair)
            index += 1
        elif (top == '"' and char == '"') or (top == "(" and char == ")") or (top == "{" and char == "}"):
            stack.pop()
            word.append(char)
        elif top in ('"', "{"):
            word.append(char)
        elif char in "'\"":
            stack.append(char)
            word.append(char)
        elif not top and (char.isspace() or char in ";|&)`<>"):
            break
        else:
            word.append(char)
        index += 1
    return "".join(word)


def _bash_sample(written: str) -> tuple[str, str]:
    """A shell word as ``(sample, literal)``: quotes dropped, expansions replaced or removed."""
    unquoted = written.replace('"', "").replace("'", "")
    unquoted = unquoted.replace("$$", _PID_PART)
    sample = _BASH_VAR_PART_RE.sub(_PLACEHOLDER, unquoted)
    literal = _BASH_VAR_PART_RE.sub("", unquoted).replace(_PID_PART, "")
    return sample, literal


def _bash_words(rest: str) -> list[tuple[int, str]]:
    """The shell words of *rest* up to the end of its command, each as ``(offset in rest, word)``."""
    words: list[tuple[int, str]] = []
    offset = 0
    while True:
        offset += len(rest) - offset - len(rest[offset:].lstrip())
        word = _bash_word(rest[offset:])
        if not word:
            return words
        words.append((offset, word))
        offset += len(word)  # _bash_word keeps every character it consumes


def _bash_assignments(code: str) -> Iterator[tuple[str, str]]:
    """Each ``(name, value word)`` assignment on one code line, every word of a declaration included."""
    seen: set[int] = set()
    for match in _ASSIGN_RE.finditer(code):
        seen.add(match.start(1))
        yield match.group(1), _bash_word(code[match.end(1) + 1 :]) or ""
    for declaration in _DECLARATION_RE.finditer(code):
        for offset, word in _bash_words(code[declaration.end() :]):
            start = declaration.end() + offset
            match = _WORD_ASSIGN_RE.match(word)
            if match is not None and start not in seen:
                seen.add(start)
                yield match.group(1), word[match.end() :]


def _solve_roots(assignments: dict[str, list[str]], known: set[str]) -> set[str]:
    """The names in *assignments* assigned a temp root (or a *known* or found root variable), else only empty."""
    roots: set[str] = set()
    while True:
        core = rf"{_ROOT_FUNC_CORE}|{_var_expr(set(_ROOT_ENV_NAMES) | known | roots)}"
        pure = re.compile(rf'^"?(?:{core})"?$')
        grown = {
            name
            for name, values in assignments.items()
            if name not in _ROOT_ENV_NAMES
            and any(pure.match(v) for v in values)
            and all(pure.match(v) or v in _EMPTY_VALUES for v in values)
        }
        if grown <= roots:
            return roots
        roots |= grown


def _function_spans(lines: list[tuple[int, str]]) -> list[tuple[int, int]]:
    """``(first, last)`` indexes into *lines* of each top-level function body, by its closing brace's indent."""
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        start = _FUNCTION_RE.match(lines[index][1])
        if start is None:
            index += 1
            continue
        closing = re.compile(rf"^{re.escape(start.group(1))}\}}")
        end = index
        if not lines[index][1].rstrip().endswith("}"):
            end = next((j for j in range(index + 1, len(lines)) if closing.match(lines[j][1])), len(lines) - 1)
        spans.append((index, end))
        index = end + 1
    return spans


def _bash_root_scopes(lines: list[tuple[int, str]]) -> list[frozenset[str]]:
    """The temp-root variables in force on each of *lines*.

    A variable is a root when it is assigned a temp root (or another root
    variable) and is otherwise only ever assigned empty. A function's
    ``local`` variables are solved over that function's own assignments,
    so a name reused for something else in another function does not
    count against it; every other variable is solved over the whole file.
    """
    spans = _function_spans(lines)
    owner: list[int | None] = [None] * len(lines)
    for scope, (first, last) in enumerate(spans):
        owner[first : last + 1] = [scope] * (last + 1 - first)
    locals_: list[set[str]] = [set() for _ in spans]
    for index, (_, code) in enumerate(lines):
        if owner[index] is None:
            continue
        for declaration in _LOCAL_DECLARATION_RE.finditer(code):
            if "g" in declaration.group(1):  # declare -g: a global
                continue
            for _, word in _bash_words(code[declaration.end() :]):
                name = re.match(r"[A-Za-z_][A-Za-z0-9_]*(?==|$)", word)
                if name is not None:
                    locals_[owner[index]].add(name.group(0))
    file_assignments: dict[str, list[str]] = {}
    scope_assignments: list[dict[str, list[str]]] = [{} for _ in spans]
    for index, (_, code) in enumerate(lines):
        scope = owner[index]
        for name, value in _bash_assignments(code):
            local = scope is not None and name in locals_[scope]
            (scope_assignments[scope] if local else file_assignments).setdefault(name, []).append(value)
    file_roots = _solve_roots(file_assignments, set())
    in_scope = []
    for scope in range(len(spans)):
        visible = file_roots - locals_[scope]
        in_scope.append(frozenset(visible | _solve_roots(scope_assignments[scope], visible)))
    return [frozenset(file_roots) if scope is None else in_scope[scope] for scope in owner]


@functools.lru_cache(maxsize=64)
def _root_patterns(roots: frozenset[str]) -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """For root variables *roots*: the join regex, the option-handoff regex and the whole-word root regex."""
    root_expr = rf"(?:{_ROOT_FUNC_CORE}|{_var_expr(set(_ROOT_ENV_NAMES) | roots)})"
    return (
        re.compile(rf'(?<!\\){root_expr}"?/{_JOINED_PATH}'),
        re.compile(rf'--([A-Za-z][A-Za-z0-9-]*)(?:=|\s+)"?{root_expr}"?(?=[\s;)]|$)'),
        re.compile(rf'^"?{root_expr}"?$'),
    )


def _logical_lines(lines: list[tuple[int, str]]) -> Iterator[tuple[int, int, str]]:
    """``(index, line number, code)`` per command, ``\\`` continuations joined on, at the line it starts on."""
    index = 0
    while index < len(lines):
        first = index
        number, code = lines[index]
        while code.rstrip().endswith("\\") and index + 1 < len(lines):
            index += 1
            code = code.rstrip()[:-1] + " " + lines[index][1]
        yield first, number, code
        index += 1


def _joined_site(rel: str, number: int, how: str, match: re.Match, *, is_helper_library: bool) -> Site | None:
    """The site a path joined to the temp root makes (groups 1-3 of :data:`_JOINED_PATH`), or None to skip it.

    The name is the path's first segment, or, for ``projects/<project>/NAME``,
    NAME in that project's subtree. The helper library's own joins whose
    name is all variable are its helpers' bodies, not creators.
    """
    segment = match.group(1).rstrip(".,:")
    written = segment
    if segment == _PROJECTS_SEGMENT and match.group(3):
        segment = match.group(3).rstrip(".,:")
        written = f"{_PROJECTS_SEGMENT}/{match.group(2)}/{segment}"
    sample, literal = _bash_sample(re.sub(r"X{3,}", _RANDOM_PART, segment))
    literal = literal.replace(_RANDOM_PART, "")
    name = sample if _resolved(literal) else None
    if name is None and is_helper_library:
        return None
    return Site(rel, number, how, written, name)


def _printf_sites(
    rel: str, lines: list[tuple[int, str]], scopes: list[frozenset[str]], is_helper_library: bool
) -> list[Site]:
    """Each ``printf '%s/NAME...' ROOT`` in a script: a format whose leading ``%s/`` takes the temp root."""
    sites: list[Site] = []
    for index, number, code in _logical_lines(lines):
        root_re = _root_patterns(scopes[index])[2]
        for call in _PRINTF_RE.finditer(code):
            words = [word for _, word in _bash_words(code[call.end() :])]
            if len(words) < 2 or not root_re.match(words[1]):
                continue
            fmt = words[0].replace('"', "").replace("'", "")
            if not fmt.startswith("%s/"):
                continue
            path = _PRINTF_CONVERSION_RE.sub(lambda m: "%" if m.group(1) == "%" else "${v}", fmt[3:])
            match = _JOINED_PATH_RE.match(path)
            if match is not None:
                site = _joined_site(rel, number, "printf", match, is_helper_library=is_helper_library)
                if site is not None:
                    sites.append(site)
    return sites


def scan_bash(path: Path, rel: str, handoffs: dict[str, set[str]] | None = None) -> list[Site]:
    """Every temp-name creator site in one bash script.

    When *handoffs* is given, each Python module the script runs with the
    temp root as an option value (``pp_run_ops MOD --base "$root"``) is
    recorded in it as ``{module file: {option attribute}}``.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = list(bash_code_lines(text))
    sites: list[Site] = []
    is_helper_library = rel == _HELPER_LIBRARY
    if not is_helper_library:
        for number, code in lines:
            for match in _HELPER_CALL_RE.finditer(code):
                helper = match.group(1)
                word = _bash_word(match.group("rest"))
                if word is None:
                    if helper == "pgai_temp_subdir":
                        continue
                    word = "pgai_tmp"
                sample, literal = _bash_sample(word)
                if helper != "pgai_temp_subdir":
                    sample, literal = f"{sample}.{_RANDOM_PART}", f"{literal}."
                sample, literal = _top_segment(sample, literal)
                sites.append(Site(rel, number, helper, word, sample if _resolved(literal) else None))
    scopes = _bash_root_scopes(lines)
    for index, (number, code) in enumerate(lines):
        join_re, handoff_re, _ = _root_patterns(scopes[index])
        module_call = _PYTHON_MODULE_CALL_RE.search(code)
        if module_call is not None and handoffs is not None:
            module_file = "team/" + module_call.group(1).replace(".", "/") + ".py"
            for option in handoff_re.finditer(module_call.group(2)):
                handoffs.setdefault(module_file, set()).add(option.group(1).replace("-", "_"))
        for match in join_re.finditer(code):
            site = _joined_site(rel, number, "join", match, is_helper_library=is_helper_library)
            if site is not None:
                sites.append(site)
    sites.extend(_printf_sites(rel, lines, scopes, is_helper_library))
    return sites


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------

_ROOT_FUNCS = frozenset({"resolve_temp_root", "route_temp_root", "kanban_temp_root"})
#: Functions that make a folder ready and return the path they were given,
#: the temp root when given none (``ensure_temp_root()``).
_ROOT_ENSURERS = frozenset({"ensure_temp_root"})
_ROOT_WRAPPERS = frozenset({"str", "Path", "PurePath", "PosixPath", "fspath", "abspath", "realpath", "normpath"})
_ROOT_METHODS = frozenset({"resolve", "absolute", "expanduser"})
_TEMPFILE_FUNCS = frozenset(
    {
        "mkdtemp",
        "mkstemp",
        "mktemp",
        "NamedTemporaryFile",
        "TemporaryDirectory",
        "TemporaryFile",
        "SpooledTemporaryFile",
    }
)
#: tempfile functions whose third positional argument is ``dir`` (suffix, prefix, dir).
_TEMPFILE_POSITIONAL = frozenset({"mkdtemp", "mkstemp", "mktemp"})
_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _called_name(call: ast.Call) -> str | None:
    """The bare name *call* calls its function by: ``x`` in ``x()`` and in ``a.b.x()``, else None."""
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _scope_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """Every node inside *scope*, not descending into nested function or class bodies."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (*_SCOPE_TYPES, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(node))


class _PythonModule:
    """The temp-root data flow of one module, solved to a fixed point.

    A scope is the module or a function. ``roots[scope]`` holds the local
    names that are the temp root there; ``root_funcs`` the module's
    functions that return it. ``root_attrs`` names attributes that are the
    temp root anywhere in the module: the options a bash caller passes the
    temp root to (``--base`` makes ``args.base`` and ``request.base`` one).
    """

    def __init__(self, tree: ast.Module, root_attrs: frozenset[str] = frozenset()) -> None:
        self.tree = tree
        self.root_attrs = root_attrs
        self.scopes: list[ast.AST] = [tree] + [n for n in ast.walk(tree) if isinstance(n, _SCOPE_TYPES)]
        self.parent: dict[ast.AST, ast.AST] = {}
        for scope in self.scopes:
            for node in _scope_nodes(scope):
                if isinstance(node, _SCOPE_TYPES):
                    self.parent[node] = scope
                elif isinstance(node, ast.ClassDef):
                    for inner in ast.walk(node):
                        if isinstance(inner, _SCOPE_TYPES) and inner not in self.parent:
                            self.parent[inner] = scope
        self.bindings = {scope: self._bindings(scope) for scope in self.scopes}
        self.calls: list[tuple[ast.Call, ast.AST]] = [
            (node, scope) for scope in self.scopes for node in _scope_nodes(scope) if isinstance(node, ast.Call)
        ]
        self.roots: dict[ast.AST, set[str]] = {scope: set() for scope in self.scopes}
        self.root_params: dict[ast.AST, set[str]] = {scope: set() for scope in self.scopes}
        self.root_funcs: set[str] = set()
        self._solve()

    @staticmethod
    def _bindings(scope: ast.AST) -> dict[str, list[ast.AST | None]]:
        """Each local name's bound values (None for a binding the lint cannot evaluate)."""
        bound: dict[str, list[ast.AST | None]] = {}

        def add(target: ast.AST, value: ast.AST | None) -> None:
            if isinstance(target, ast.Name):
                bound.setdefault(target.id, []).append(value)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for element in target.elts:
                    add(element, None)

        for node in _scope_nodes(scope):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    add(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                add(node.target, node.value)
            elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)):
                add(node.target, None)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        add(item.optional_vars, None)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound.setdefault((alias.asname or alias.name).split(".")[0], []).append(None)
        return bound

    @staticmethod
    def _params(scope: ast.AST) -> list[str]:
        args = scope.args
        return [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]

    # -- evaluation under the current knowledge --------------------------------

    def is_root(self, node: ast.AST | None, scope: ast.AST) -> bool:
        """True when *node*, evaluated in *scope*, is the temp root."""
        if isinstance(node, ast.Call):
            name = _called_name(node)
            if name in _ROOT_FUNCS or name in self.root_funcs:
                return True
            if name in _ROOT_ENSURERS:
                given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "path"), None)
                return given is None or self.is_root(given, scope)
            if name in _ROOT_WRAPPERS and node.args:
                return self.is_root(node.args[0], scope)
            if name in _ROOT_METHODS and isinstance(node.func, ast.Attribute):
                return self.is_root(node.func.value, scope)
            return False
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            return any(self.is_root(value, scope) for value in node.values)
        if isinstance(node, ast.IfExp):
            return self.is_root(node.body, scope) or self.is_root(node.orelse, scope)
        if isinstance(node, ast.Name):
            return self._name_is_root(node.id, scope)
        if isinstance(node, ast.Attribute):
            return node.attr in self.root_attrs
        return False

    def _name_is_root(self, name: str, scope: ast.AST) -> bool:
        current: ast.AST | None = scope
        while current is not None:
            if name in self.bindings[current]:
                return name in self.roots[current]
            if current is not self.tree and name in self._params(current):
                return name in self.root_params[current]
            current = self.parent.get(current)
        return False

    def _returns_root(self, function: ast.AST) -> bool:
        values = [n.value for n in _scope_nodes(function) if isinstance(n, ast.Return)]
        roots = [v for v in values if v is not None and self.is_root(v, function)]
        others = [v for v in values if v is not None and not self.is_root(v, function)]
        return bool(roots) and all(isinstance(v, ast.Constant) and v.value is None for v in others)

    def _param_is_root(self, function: ast.AST, param: str) -> bool:
        """True when an in-module call passes the temp root for *param* and every other call does too.

        A call that forwards a parameter of its own caller unchanged
        (``job_dir(base)`` calling ``jobs_root(base)``) neither proves nor
        disproves it: the root arrives, or not, at that caller's own calls.
        """
        positional = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
        index = positional.index(param) if param in positional else None
        is_method = bool(positional) and positional[0] in ("self", "cls")
        supplied = []
        for call, caller in self.calls:
            if _called_name(call) != function.name:
                continue
            if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
                continue
            value = next((k.value for k in call.keywords if k.arg == param), None)
            if value is None and index is not None:
                position = index - (1 if is_method and isinstance(call.func, ast.Attribute) else 0)
                if 0 <= position < len(call.args):
                    value = call.args[position]
            if value is None:
                continue
            if self.is_root(value, caller):
                supplied.append(True)
            elif not self._forwards_param(value, caller):
                supplied.append(False)
        return bool(supplied) and all(supplied)

    def _forwards_param(self, value: ast.AST, caller: ast.AST) -> bool:
        """True when *value* is a parameter of the function *caller*, passed on unchanged."""
        return (
            isinstance(value, ast.Name)
            and caller is not self.tree
            and value.id in self._params(caller)
            and value.id not in self.bindings[caller]
        )

    def _solve(self) -> None:
        changed = True
        while changed:
            changed = False
            for scope in self.scopes:
                for name, values in self.bindings[scope].items():
                    if name not in self.roots[scope] and all(self.is_root(v, scope) for v in values):
                        self.roots[scope].add(name)
                        changed = True
                if scope is self.tree:
                    continue
                for param in self._params(scope):
                    if param not in self.root_params[scope] and self._param_is_root(scope, param):
                        self.root_params[scope].add(param)
                        changed = True
                if scope.name not in self.root_funcs and self._returns_root(scope):
                    self.root_funcs.add(scope.name)
                    changed = True

    # -- strings -------------------------------------------------------------------

    def string_parts(self, node: ast.AST | None, scope: ast.AST, depth: int = 0) -> tuple[str, str] | None:
        """*node* as ``(sample, literal)`` when it is a string the lint can spell, else None."""
        if node is None or depth > 8:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, node.value
        if isinstance(node, ast.JoinedStr):
            sample, literal = [], []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    sample.append(str(value.value))
                    literal.append(str(value.value))
                else:
                    sample.append(_PLACEHOLDER)
            return "".join(sample), "".join(literal)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self.string_parts(node.left, scope, depth + 1)
            right = self.string_parts(node.right, scope, depth + 1)
            if left is None or right is None:
                return None
            return left[0] + right[0], left[1] + right[1]
        if isinstance(node, ast.Name):
            return self._name_string(node.id, scope, depth)
        return None

    def _name_string(self, name: str, scope: ast.AST, depth: int) -> tuple[str, str] | None:
        current: ast.AST | None = scope
        while current is not None:
            values = self.bindings[current].get(name)
            if values is not None:
                spelled = {self.string_parts(v, current, depth + 1) for v in values}
                return spelled.pop() if len(spelled) == 1 else None
            if current is not self.tree and name in self._params(current):
                return self._param_default(current, name, depth)
            current = self.parent.get(current)
        return None

    def _param_default(self, function: ast.AST, name: str, depth: int) -> tuple[str, str] | None:
        args = function.args
        positional = [*args.posonlyargs, *args.args]
        defaults: dict[str, ast.AST] = {}
        for arg, default in zip(positional[len(positional) - len(args.defaults) :], args.defaults, strict=True):
            defaults[arg.arg] = default
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
            if default is not None:
                defaults[arg.arg] = default
        default_node = defaults.get(name)
        parent = self.parent.get(function, self.tree)
        return self.string_parts(default_node, parent, depth + 1) if default_node is not None else None


def _python_site(rel: str, node: ast.AST, how: str, parts: tuple[str, str] | None, written: str) -> Site:
    if parts is None:
        return Site(rel, node.lineno, how, written, None)
    sample, literal = _top_segment(*parts)
    return Site(rel, node.lineno, how, written, sample if _resolved(literal) else None)


def _tempfile_site(module: _PythonModule, rel: str, call: ast.Call, scope: ast.AST, imported: set[str]) -> Site | None:
    func = call.func
    name = _called_name(call)
    if name not in _TEMPFILE_FUNCS:
        return None
    if isinstance(func, ast.Attribute) and not (isinstance(func.value, ast.Name) and func.value.id == "tempfile"):
        return None
    if isinstance(func, ast.Name) and name not in imported:
        return None
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    positional = dict(zip(("suffix", "prefix", "dir"), call.args, strict=False)) if name in _TEMPFILE_POSITIONAL else {}
    directory = keywords.get("dir", positional.get("dir"))
    if not module.is_root(directory, scope):
        return None
    pieces = []
    for key, default in (("prefix", "tmp"), ("suffix", "")):
        node = keywords.get(key, positional.get(key))
        if node is None or (isinstance(node, ast.Constant) and node.value is None):
            pieces.append((default, default))
            continue
        parts = module.string_parts(node, scope)
        if parts is None:
            return Site(rel, call.lineno, f"tempfile.{name}", ast.unparse(node), None)
        pieces.append(parts)
    (prefix, prefix_literal), (suffix, suffix_literal) = pieces
    return _python_site(
        rel,
        call,
        f"tempfile.{name}",
        (prefix + _RANDOM_PART + suffix, prefix_literal + suffix_literal),
        ast.unparse(call),
    )


def _join_site(module: _PythonModule, rel: str, node: ast.AST, scope: ast.AST) -> Site | None:
    """A site when *node* joins a name to the temp root, else None."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and module.is_root(node.left, scope):
        return _python_site(rel, node, "join", module.string_parts(node.right, scope), ast.unparse(node.right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        func = node.func
        is_os_path_join = func.attr == "join" and isinstance(func.value, ast.Attribute) and func.value.attr == "path"
        if is_os_path_join and len(node.args) >= 2 and module.is_root(node.args[0], scope):
            return _python_site(rel, node, "join", module.string_parts(node.args[1], scope), ast.unparse(node.args[1]))
        if func.attr == "joinpath" and node.args and module.is_root(func.value, scope):
            return _python_site(rel, node, "join", module.string_parts(node.args[0], scope), ast.unparse(node.args[0]))
    if isinstance(node, ast.JoinedStr) and len(node.values) >= 2:
        first, second = node.values[0], node.values[1]
        if (
            isinstance(first, ast.FormattedValue)
            and module.is_root(first.value, scope)
            and isinstance(second, ast.Constant)
            and str(second.value).startswith("/")
        ):
            rest = ast.JoinedStr(values=node.values[1:])
            return _python_site(rel, node, "join", module.string_parts(rest, scope), ast.unparse(node))
    return None


def scan_python(path: Path, rel: str, root_attrs: frozenset[str] = frozenset()) -> list[Site]:
    """Every temp-name creator site in one Python module (parsed, never imported).

    *root_attrs* are option attributes a bash caller hands the temp root to.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if not root_attrs and not any(name in text for name in _ROOT_FUNCS):
        return []
    try:
        tree = ast.parse(text, filename=str(path))
    except (SyntaxError, ValueError):
        return []
    module = _PythonModule(tree, root_attrs)
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "tempfile"
        for alias in node.names
    }
    sites: list[Site] = []
    for scope in module.scopes:
        for node in _scope_nodes(scope):
            site = _join_site(module, rel, node, scope)
            if site is None and isinstance(node, ast.Call):
                site = _tempfile_site(module, rel, node, scope, imported)
            if site is not None:
                sites.append(site)
    return sites


# ---------------------------------------------------------------------------
# Tree walk and comparison
# ---------------------------------------------------------------------------


def _files(root: Path, directories: tuple[str, ...], wanted) -> Iterator[Path]:
    seen: set[Path] = set()
    for directory in directories:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path in seen or not path.is_file():
                continue
            if any(part in _SKIPPED_DIRS for part in path.relative_to(root).parts[:-1]):
                continue
            if wanted(path):
                seen.add(path)
                yield path


def _is_bash(path: Path) -> bool:
    if path.suffix == ".sh":
        return True
    if path.suffix:
        return False
    try:
        with path.open("rb") as handle:
            first = handle.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"sh" in first


def _normalized_statement(text: str) -> str:
    """*text* with every run of whitespace made one space and the ends trimmed."""
    return " ".join(text.split())


def _statement_at(path: Path, line: int) -> str:
    """The command on 1-based *line* of *path*: comment dropped, ``\\`` continuations joined, whitespace collapsed."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    index = line - 1
    if not 0 <= index < len(lines):
        return ""
    code = _strip_comment(lines[index])
    while code.rstrip().endswith("\\") and index + 1 < len(lines):
        index += 1
        code = code.rstrip()[:-1] + " " + _strip_comment(lines[index])
    return _normalized_statement(code)


def collect_sites(root: Path) -> list[Site]:
    """Every creator site under *root*, a repository root; each unresolved one carries its statement."""
    sites: list[Site] = []
    handoffs: dict[str, set[str]] = {}
    for path in _files(root, BASH_DIRS, _is_bash):
        sites.extend(scan_bash(path, path.relative_to(root).as_posix(), handoffs))
    for path in _files(root, PYTHON_DIRS, lambda p: p.suffix == ".py"):
        rel = path.relative_to(root).as_posix()
        sites.extend(scan_python(path, rel, frozenset(handoffs.get(rel, ()))))
    return [
        dataclasses.replace(site, statement=_statement_at(root / site.file, site.line)) if site.name is None else site
        for site in sites
    ]


def load_names_module(root: Path) -> ModuleType:
    """Load the scanned tree's own name list by file path (the one module the lint loads from it)."""
    path = root / NAMES_MODULE
    spec = importlib.util.spec_from_file_location("_scanned_temp_names", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


@dataclasses.dataclass
class Comparison:
    """What the creator set and the name list disagree on."""

    unlisted: list[Site]
    uncreated: list  # TempName entries
    unresolved: list[Site]
    created: int
    listed: int
    #: Variable-name sites a VARIABLE_NAME_SITES entry accepts.
    accepted: list[Site] = dataclasses.field(default_factory=list)
    #: VARIABLE_NAME_SITES entries that accept no variable-name site, surplus ones included.
    unused: list = dataclasses.field(default_factory=list)  # VariableSite entries
    #: The entries of *unused* whose file and statement match a site another entry already accepts.
    surplus: list = dataclasses.field(default_factory=list)  # VariableSite entries


def _accepting_entry(site: Site, accepted_sites: tuple, used: list) -> object | None:
    """The first VARIABLE_NAME_SITES entry naming *site*'s file and statement that is not in *used*, or None.

    An entry accepts one call site, so an entry already in *used* is passed over.
    """
    for entry in accepted_sites:
        if any(entry is u for u in used):
            continue
        if entry.file == site.file and _normalized_statement(entry.statement) == site.statement:
            return entry
    return None


def compare(sites: list[Site], names_module: ModuleType) -> Comparison:
    """Compare creator *sites* with the name list in *names_module*.

    A site whose name has no literal part is accepted when the list's
    ``VARIABLE_NAME_SITES`` names its file and statement, else unresolved.
    One entry accepts one site: the sites are taken in file and line order,
    so an entry accepts the earliest-line site in its file holding its
    statement, and each further site with that statement is unresolved
    unless another, still unused entry names it too.
    """
    names = tuple(names_module.TEMP_NAMES)
    accepted_sites = tuple(getattr(names_module, "VARIABLE_NAME_SITES", ()))
    matched: set[str] = set()
    unlisted: list[Site] = []
    for site in sites:
        if site.name is None:
            continue
        entry = names_module.lookup(site.name, names)
        if entry is None:
            unlisted.append(site)
        else:
            matched.add(entry.pattern)
    uncreated = [e for e in names if e.pattern not in matched and not e.declared]
    unresolved: list[Site] = []
    accepted: list[Site] = []
    used: list = []
    # File and line order, never scan order, decides which of several identical sites an entry accepts.
    for site in sorted(sites, key=lambda s: (s.file, s.line)):
        if site.name is not None:
            continue
        entry = _accepting_entry(site, accepted_sites, used)
        if entry is None:
            unresolved.append(site)
        else:
            accepted.append(site)
            used.append(entry)
    unused = [e for e in accepted_sites if not any(e is u for u in used)]
    # An unused entry naming a site's file and statement is surplus: every such site was taken by another entry.
    surplus = [
        e
        for e in unused
        if any(s.file == e.file and s.statement == _normalized_statement(e.statement) for s in accepted)
    ]
    resolved = len(sites) - len(unresolved) - len(accepted)
    return Comparison(unlisted, uncreated, unresolved, resolved, len(names), accepted, unused, surplus)


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


def _suggested_pattern(site: Site) -> str:
    """The list pattern a fix would add for *site*: variable and random parts as ``*``."""
    pattern = site.name or ""
    for part in (_RANDOM_PART, _PLACEHOLDER):
        pattern = pattern.replace(part, "*")
    return pattern.replace(_PID_PART, "*")


def build_findings(result: Comparison, names_path: Path, relint: str) -> list[dict]:
    """One quality finding per unlisted name, uncreated entry and unresolved site."""
    findings = []
    for site in result.unlisted:
        pattern = _suggested_pattern(site)
        cause = (
            f"{site.file}:{site.line}: {site.how} makes temp name {site.name!r} (written {site.written!r}), "
            "which no entry of the name list matches, so the temp purge never removes it"
        )
        remedy = (
            f"Add _entry({pattern!r}, {site.file!r}, SELF), to TEMP_NAMES in {names_path} "
            f"(SELF, PURGE, CONTAINER or KEEP, whichever fits), then re-run: {relint}"
        )
        findings.append(
            quality_finding(_LINT_NAME, cause, remedy, file=site.file, line=site.line, kind="unlisted", name=pattern)
        )
    for entry in result.uncreated:
        cause = f"name list entry {entry.pattern!r} (creator {entry.creator}) matches no temp name the code makes"
        remedy = (
            f"Remove the {entry.pattern!r} entry from TEMP_NAMES in {names_path}, or, when the name is still "
            "made outside the code, set its creator to DECLARED with a note saying where it comes from; "
            f"then re-run: {relint}"
        )
        findings.append(
            quality_finding(_LINT_NAME, cause, remedy, file=NAMES_MODULE, kind="uncreated", name=entry.pattern)
        )
    for site in result.unresolved:
        cause = (
            f"{site.file}:{site.line}: {site.how} builds its temp name from a variable ({site.written!r}), "
            "so the lint cannot say which name it makes"
        )
        remedy = (
            f"Give the call at {site.file}:{site.line} a literal name, or, when the variable name is deliberate "
            "and every name it can make is accounted for, add "
            f"VariableSite({site.file!r}, {site.statement!r}, reason), to VARIABLE_NAME_SITES in {names_path}, "
            f"reason being a sentence saying why every name it can make is covered; then re-run: {relint}"
        )
        findings.append(quality_finding(_LINT_NAME, cause, remedy, file=site.file, line=site.line, kind="unresolved"))
    for entry in result.unused:
        if any(entry is s for s in result.surplus):
            cause = (
                f"VARIABLE_NAME_SITES entry for {entry.file} ({entry.statement!r}) is surplus: every site in "
                "its file holding that command is already accepted by another entry, so it accepts nothing "
                "and can be removed"
            )
            remedy = (
                f"Remove this surplus entry from VARIABLE_NAME_SITES in {names_path}; the other entry with the "
                f"same file and statement keeps accepting the site; then re-run: {relint}"
            )
        else:
            cause = (
                f"VARIABLE_NAME_SITES entry for {entry.file} ({entry.statement!r}) matches no variable-name "
                "creator site, so it accepts nothing"
            )
            remedy = (
                f"In VARIABLE_NAME_SITES in {names_path}, copy the site's current command into the entry's "
                f"statement, or remove the entry when the site is gone; then re-run: {relint}"
            )
        findings.append(
            quality_finding(_LINT_NAME, cause, remedy, file=NAMES_MODULE, kind="unused", name=entry.statement)
        )
    return findings


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="lint_temp_names.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Compare the temp names the code creates with the name list "
            f"({NAMES_MODULE}). Creators: the first argument of pgai_mktemp, pgai_mktemp_d and "
            "pgai_temp_subdir in bash under team/scripts and team/verification (comments and heredocs "
            "skipped); fixed names joined to the temp root in bash and Python; Python tempfile calls given "
            "dir= of the temp root (resolve_temp_root() or ensure_temp_root()). Reports each name found on one "
            "side only, and each call site whose name is built from a variable, by file and line, unless the "
            "name list's VARIABLE_NAME_SITES accepts that site. Quality class: exits 0 whatever it finds (2 on a "
            "usage error)."
        ),
        epilog=(
            "Clearing a finding:\n"
            "  unlisted    add the name to TEMP_NAMES in the name list, for example\n"
            '              _entry("newname.*", "team/scripts/log-filter.sh", SELF), with the class and age\n'
            "              rule that fit it (see the name list's docstring)\n"
            "  uncreated   remove the entry, or set its creator to DECLARED with a note when the\n"
            "              name is still made outside the code\n"
            "  unresolved  give the call a literal name; or, when the variable name is deliberate and\n"
            "              every name it can make is accounted for, add\n"
            "              VariableSite(file, statement, reason) to VARIABLE_NAME_SITES in the name\n"
            "              list: the statement is the command on the reported line, the reason says\n"
            "              why its names are covered; only that file and command are accepted,\n"
            "              and one entry accepts one call site (the lowest line holding the command)\n"
            "  unused      a VARIABLE_NAME_SITES entry accepts no site. When it matches no site,\n"
            "              update its statement to the site's current command, or remove it when\n"
            "              the site is gone; when it is surplus (another entry already accepts\n"
            "              every site in its file holding its command), remove it\n"
            "\nExample:\n"
            "  python3 team/scripts/lint_temp_names.py \\\n"
            '      --findings-file "${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/temp_names.json"'
        ),
    )
    parser.add_argument(
        "--repo-root",
        metavar="PATH",
        help="Repository root to scan (holds team/). Default: the root this script sits in.",
    )
    parser.add_argument(
        "--findings-file",
        metavar="PATH",
        help=(
            "Write the findings as a JSON array to PATH (parent directories created; written even when "
            "empty). Findings are printed either way."
        ),
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Also print every creator site found and the entry it matched.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the lint. Exit 0 whatever it found; 2 when the root or its name list is missing."""
    args = _parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else _TEAM_DIR.parent
    names_path = root / NAMES_MODULE
    if not names_path.is_file():
        print(
            f"lint_temp_names: no name list at {names_path}; nothing was checked. "
            f"Pass --repo-root with a checkout that holds {NAMES_MODULE}, for example: "
            f"python3 {Path(__file__).resolve()} --repo-root {_TEAM_DIR.parent}",
            file=sys.stderr,
        )
        return 2
    try:
        names_module = load_names_module(root)
    except Exception as exc:  # the scanned list is data; any load failure is reported, not raised
        print(f"lint_temp_names: could not load the name list {names_path}: {exc}", file=sys.stderr)
        return 2

    sites = collect_sites(root)
    result = compare(sites, names_module)
    relint = f"python3 {root / 'team/scripts/lint_temp_names.py'} --repo-root {root}"
    findings = build_findings(result, names_path, relint)
    write_findings_file(args.findings_file, findings, lint="lint_temp_names")

    if args.verbose:
        for site in sites:
            entry = names_module.lookup(site.name, names_module.TEMP_NAMES) if site.name else None
            matched = entry.pattern if entry is not None else "accepted" if site in result.accepted else "-"
            print(f"  {site.file}:{site.line}: {site.how} {site.written!r} -> {site.name or '?'} [{matched}]")
    for finding in findings:
        print(f"lint_temp_names: {finding['kind']}: {finding['cause']}")
    print(
        f"lint_temp_names: {result.created} resolved creator site(s), {result.listed} list entries; "
        f"{len(result.unlisted)} unlisted, {len(result.uncreated)} uncreated, {len(result.unresolved)} unresolved, "
        f"{len(result.unused)} unused; {len(result.accepted)} accepted variable-name site(s) "
        "(quality class; exit status unaffected)."
    )
    if result.unlisted or result.uncreated:
        print(
            "Rule: every temp name the code makes is on the name list, and every listed name is made by the code "
            "or declared. Fix each finding as its remedy says, then re-run: " + relint
        )
    # CONVERT: findings are hygiene with zero runtime-failure risk -- printed
    # and recorded; the lint returns 0 whatever it found.
    return 0


if __name__ == "__main__":
    sys.exit(main())
