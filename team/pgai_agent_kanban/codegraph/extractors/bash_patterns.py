"""
bash_patterns.py — the shared bash definition and ``source`` patterns, and the pattern extractor for bash.

This module imports only the standard library, so it works where ``tree_sitter``
cannot be imported. It holds two things.

The lint patterns
-----------------
:data:`CONVENTIONAL_FUNCTION_DEF_RE` and :data:`QUOTED_SOURCE_PREFIX_RE` are the
line patterns the shell lints match with; every lint that needs them imports
them from here. They are deliberately narrow, and their matching set is part of
each lint's contract:

``CONVENTIONAL_FUNCTION_DEF_RE``  ``name()`` at column 0 with ``name`` matching
                                  ``[a-z][a-z0-9_]*``; group 1 is the name.
``QUOTED_SOURCE_PREFIX_RE``       a line's leading ``source "`` or ``. "``, up to and
                                  including the opening double quote of the argument.

The pattern extractor
---------------------
:class:`BashPatternExtractor` (name ``patterns``, so a file it reads records the
extraction mode ``patterns``) claims ``.sh`` and ``.bash`` files and files whose
``#!`` line names ``bash``, ``sh`` or ``dash``. It registers into
:data:`~.base.REGISTRY` as a *fallback* when imported: it claims only what no
other extractor claims, and a tree-sitter bash extractor registering later takes
those claims over.

Its recognition is broader than the lint patterns. A scanner reads each file
quote-aware — single and double quotes, ``$'...'``, ``$(...)`` and backtick
substitutions (read as commands of their own), ``${...}``, ``$((...))``, ``((...))``,
``[[ ... ]]``, comments, line continuations, here-documents and ``case``
patterns — and finds each simple command's first word. Text inside a quoted
string or a here-document is never read as code, except the command
substitutions bash runs there: those are read as commands wherever they sit.

Nodes
-----
``script``    one per file, named by the file's base name, with the file's path as
              its qualified name, spanning line 1 to the last line.
``function``  every definition, wherever it sits: ``name()``, ``name ()``,
              ``function name``, ``function name()``, indented or at column 0, any
              name made of letters, digits and ``_ : . -`` that starts with a letter
              or ``_``. The qualified name is ``<path>::<name>``. The lines run from
              the definition to the line that closes its body; a body the scanner
              cannot see closed ends on the definition's own line. Its ``doc`` is
              the first line of the comment block directly above the definition
              (see "Header comments"); its ``signature`` is empty.
``external``  a command name this file calls but never defines, one node per name,
              carrying the line of its first call.

Edges
-----
Each edge starts from the innermost function whose body holds it, else from the
script node.

``defines``  to each function; resolved.
``calls``    for the first word of each simple command that is a plain name (not a
             keyword, an assignment or a declaration command such as ``local`` or ``unset``): to
             the function of that name in this file, resolved — the last definition
             at or above the call, else the first — or to an ``external`` node.
``sources``  for ``source <path>`` and ``. <path>``: to the path as written with its
             outer quotes removed; unresolved (resolving a path needs the whole root).
``invokes``  for ``bash <path>`` and ``sh <path>`` (the first argument that is not an
             option; ``-c`` invokes nothing), a command word starting with ``./``, and
             ``python3 -m <module>`` (any ``python`` interpreter name); unresolved.

Header comments
---------------
A function's header comment is the unbroken run of comment-only lines that
ends on the line just above the line its definition starts on; a blank line,
a line of code or a ``#!`` first line ends the run. Its doc is the first line
of the run, top down, with its leading ``#`` marks removed and its whitespace
collapsed, skipping lines with no letter or digit (``#``, ``# ----``) and
``shellcheck`` directives. With no such line the doc is empty. It is read from
the file's text by line number, so both bash extractors give one function
the same doc.

Confidence
----------
A quote, substitution, ``${...}`` or here-document the file never closes is one
error region: the scanner reads the rest of the file as part of it, records a
diagnostic naming the line, and the file is ``error-nodes(N)``. Every other file
is ``clean``. :meth:`BashPatternExtractor.extract` never raises.

Shared with the tree-sitter extractor
-------------------------------------
What a command means — which first word is a call or an invocation, which
arguments are sourced or invoked — and how one file's findings become nodes,
edges and a confidence are stated once, here, and the tree-sitter bash
extractor imports them. The two extractors differ only in how they find
commands and definitions, so their graphs of the same file differ only where
their reading of it does.

Public API
----------
``CONVENTIONAL_FUNCTION_DEF_RE``  the lints' function-definition pattern.
``QUOTED_SOURCE_PREFIX_RE``       the lints' ``source``/``.`` line prefix.
``BashPatternExtractor``          the extractor class.
``EXTRACTOR``                     the registered instance.
``function_qualified_name(path, name) -> str``  the qualified name of a function.
``Definition``, ``Reference``     a function found, and a call, source or invocation found.
``is_function_name(word) -> bool``              a name a function may carry.
``command_word_reference(word)``                what a command's first word references.
``argument_reference(command, arguments)``      what a command's arguments name.
``build_result(path, data, definitions, references, errors, error_lines=()) -> ExtractResult``
                                  one file's nodes, edges, diagnostics, confidence and error spans.
``Scan``, ``scan(data) -> Scan``  what the scanner finds in one file, as the extractor reads it.
"""

from __future__ import annotations

import bisect
import dataclasses
import pathlib
import re
from collections.abc import Sequence

from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractResult, Extractor, line_count
from pgai_agent_kanban.codegraph.model import Confidence, Edge, EdgeKind, Node, NodeKind

__all__ = [
    "CONVENTIONAL_FUNCTION_DEF_RE",
    "EXTRACTOR",
    "QUOTED_SOURCE_PREFIX_RE",
    "BashPatternExtractor",
    "Definition",
    "Reference",
    "Scan",
    "argument_reference",
    "build_result",
    "command_word_reference",
    "function_qualified_name",
    "is_function_name",
    "scan",
]

#: A function defined the conventional way: ``name()`` at column 0, ``name`` lower case. Group 1 is the name.
CONVENTIONAL_FUNCTION_DEF_RE: re.Pattern[str] = re.compile(r"^([a-z][a-z0-9_]*)\(\)")

#: The leading ``source "`` or ``. "`` of a line, through the argument's opening double quote.
QUOTED_SOURCE_PREFIX_RE: re.Pattern[str] = re.compile(r'^\s*(?:source|\.)\s+"')

_LANGUAGE = "bash"
_QUALIFIER = "::"

# A function name the extractor accepts, and a command word it records a call for.
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_:.-]*")
# NAME=, NAME+=, NAME[index]= at the start of a word: an assignment, not a command.
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
_PYTHON_RE = re.compile(r"python[\d.]*")

# Characters that never end a word and need no special reading. Only the blanks ``_Lexer.tokens_of``
# skips end a word: any other space (a non-breaking space, a form feed, a vertical tab) is part of it,
# as it is in bash, so a word always holds at least one character.
_PLAIN_RUN_RE = re.compile(r"[^ \t\r\n'\"\\$`;&|()<>]+")
# Longest first, so ``;;`` is never read as two ``;``.
_OPERATORS = (
    ";;&", "&>>", "<<<", "<<-",
    ";;", ";&", "&&", "||", "|&", "&>", ">>", "<<", "<>", ">|", "<&", ">&",
    ";", "&", "|", "(", ")", "<", ">",
)  # fmt: skip
_REDIRECTS = frozenset({"&>>", "<<<", "<<-", "&>", ">>", "<<", "<>", ">|", "<&", ">&", "<", ">"})
_COMMAND_SEPARATORS = frozenset({";", "&", "&&", "||", "|", "|&"})
_CASE_CLAUSE_ENDS = frozenset({";;", ";&", ";;&"})
# A here-document opener: ``<<`` or ``<<-``, then a quoted or bare delimiter word.
_EXPANSION_START_RE = re.compile(r"[\\`$]")
_HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|((?:\\.|[^\s'\"<>|&;()])+))")

# Words that keep the scanner at a command's start: the next word is a command name.
_PREFIX_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "time", "coproc", "{"})
# Words after which the rest of the command is arguments or a closing.
_CLOSING_KEYWORDS = frozenset({"fi", "done", "esac", "}"})
_LOOP_KEYWORDS = frozenset({"for", "select"})
_DECLARATION_BUILTINS = frozenset({"local", "declare", "typeset", "export", "readonly", "unset", "unsetenv"})
_SOURCE_COMMANDS = frozenset({"source", "."})
# Bash's reserved words: never a command name, however a reader came to see one there.
_RESERVED_WORDS = frozenset(
    {"if", "then", "else", "elif", "fi", "case", "esac", "for", "select", "while", "until", "do", "done", "in"}
    | {"function", "time", "coproc", "{", "}", "!", "[[", "]]"}
)
_SHELL_COMMANDS = frozenset({"bash", "sh"})
# A comment line that says something: it holds a letter or a digit.
_WORDED_RE = re.compile(r"[^\W_]")
# A ``# shellcheck disable=...`` style directive: never a function's doc.
_SHELLCHECK_DIRECTIVE_RE = re.compile(r"shellcheck\s+\w+\s*=", re.IGNORECASE)


def function_qualified_name(path: str, name: str) -> str:
    """The qualified name of function *name* defined in *path*: ``<path>::<name>``."""
    return f"{path}{_QUALIFIER}{name}"


@dataclasses.dataclass(frozen=True, slots=True)
class _Token:
    """One word or operator. ``substitutions`` are the ``(start, end)`` offsets of the
    command substitutions inside a word, each read as commands of its own."""

    kind: str  # "word", "op", "newline", or "heredoc" (here-document bodies: only substitutions)
    text: str
    line: int
    substitutions: tuple[tuple[int, int], ...] = ()


class _Text:
    """The file's text with its line index and the error regions found while scanning it."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.size = len(text)
        self._newlines = [match.start() for match in re.finditer("\n", text)]
        # Keyed by message: a region skipped by an outer scan is read again inside its substitution.
        self.errors: dict[str, None] = {}
        # Each error region's first and last line, keyed as the errors are.
        self.error_lines: dict[str, tuple[int, int]] = {}

    def line_of(self, offset: int) -> int:
        """The 1-based line *offset* sits on."""
        return bisect.bisect_left(self._newlines, offset) + 1

    def last_line(self) -> int:
        """The 1-based line the text's last character sits on (1 for an empty text)."""
        return self.line_of(max(self.size - 1, 0))

    def unclosed(self, what: str, offset: int) -> int:
        """Record *what* opened at *offset* as never closed and return the end of the text."""
        line = self.line_of(offset)
        message = f"line {line}: {what} is never closed; the rest of the file was read as part of it"
        self.errors[message] = None
        self.error_lines[message] = (line, max(line, self.last_line()))
        return self.size

    def line_end(self, offset: int) -> int:
        """The offset of the newline ending the line *offset* is on, or the end of the text."""
        end = self.text.find("\n", offset)
        return self.size if end < 0 else end

    # -- skipping quoted and nested regions; each returns the offset just past the region --

    def skip_single_quoted(self, offset: int) -> int:
        """Past the ``'...'`` opening at *offset*."""
        end = self.text.find("'", offset + 1)
        return self.unclosed("a single-quoted string", offset) if end < 0 else end + 1

    def skip_ansi_c_quoted(self, offset: int) -> int:
        """Past the ``$'...'`` whose ``'`` is at *offset*; a backslash escapes the next character."""
        index = offset + 1
        while index < self.size:
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == "'":
                return index + 1
            else:
                index += 1
        return self.unclosed("a $'...' string", offset)

    def skip_backquoted(self, offset: int) -> int:
        """Past the backtick substitution opening at *offset*."""
        index = offset + 1
        while index < self.size:
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == "`":
                return index + 1
            else:
                index += 1
        return self.unclosed("a backtick substitution", offset)

    def skip_double_quoted(self, offset: int, substitutions: list[tuple[int, int]]) -> int:
        """Past the ``"..."`` opening at *offset*, adding the command substitutions inside it."""
        index = offset + 1
        while index < self.size:
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == '"':
                return index + 1
            elif char == "$" and self.text.startswith("(", index + 1):
                index = self.skip_dollar_paren(index, substitutions)
            elif char == "$" and self.text.startswith("{", index + 1):
                index = self.skip_braces(index + 1, substitutions)
            elif char == "`":
                index = self.skip_backquoted_substitution(index, substitutions)
            else:
                index += 1
        return self.unclosed("a double-quoted string", offset)

    def skip_backquoted_substitution(self, offset: int, substitutions: list[tuple[int, int]]) -> int:
        """Past the backtick substitution opening at *offset*, adding it to *substitutions*."""
        end = self.skip_backquoted(offset)
        substitutions.append((offset + 1, end - 1))
        return end

    def skip_dollar_paren(self, offset: int, substitutions: list[tuple[int, int]]) -> int:
        """Past the ``$(...)`` or ``$((...))`` at *offset*.

        A command substitution is added to *substitutions*; for arithmetic, the
        substitutions inside it are.
        """
        if self.text.startswith("((", offset + 1):
            return self.skip_parens(offset + 1, arithmetic=True, substitutions=substitutions)
        end = self.skip_parens(offset + 1)
        substitutions.append((offset + 2, end - 1))
        return end

    def skip_braces(self, offset: int, substitutions: list[tuple[int, int]]) -> int:
        """Past the ``{...}`` opening at *offset* (the brace of a ``${...}``), adding the substitutions inside."""
        depth = 0
        index = offset
        while index < self.size:
            char = self.text[index]
            if char == "\\":
                index += 2
                continue
            if char == "'":
                index = self.skip_single_quoted(index)
                continue
            if char == '"':
                index = self.skip_double_quoted(index, substitutions)
                continue
            if char == "$" and self.text.startswith("(", index + 1):
                index = self.skip_dollar_paren(index, substitutions)
                continue
            if char == "`":
                index = self.skip_backquoted_substitution(index, substitutions)
                continue
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        return self.unclosed("a ${...} expansion", offset)

    def skip_parens(
        self, offset: int, arithmetic: bool = False, substitutions: list[tuple[int, int]] | None = None
    ) -> int:
        """Past the ``(...)`` opening at *offset*: quotes, comments, nesting and here-document bodies included.

        In *arithmetic* (``$((...))``, ``((...))``) ``<<`` is a shift, never a here-document.
        With *substitutions* (a group no one reads again as commands: arithmetic,
        an array's values) the command substitutions inside are added to it.
        """
        depth = 0
        index = offset
        heredocs: list[tuple[str, bool, bool]] = []
        while index < self.size:
            char = self.text[index]
            if char == "\\":
                index += 2
                continue
            if char == "'":
                index = self.skip_single_quoted(index)
                continue
            if char == '"':
                index = self.skip_double_quoted(index, [] if substitutions is None else substitutions)
                continue
            if char == "`":
                if substitutions is None:
                    index = self.skip_backquoted(index)
                else:
                    index = self.skip_backquoted_substitution(index, substitutions)
                continue
            if char == "$" and substitutions is not None and self.text.startswith("(", index + 1):
                index = self.skip_dollar_paren(index, substitutions)
                continue
            if char == "$" and substitutions is not None and self.text.startswith("{", index + 1):
                index = self.skip_braces(index + 1, substitutions)
                continue
            if char == "#" and self.text[index - 1] in " \t\n;":
                index = self.line_end(index)
                continue
            if char == "<" and not arithmetic:
                opener = self.heredoc_at(index)
                if opener is not None:
                    delimiter, strip_tabs, expands, index = opener
                    heredocs.append((delimiter, strip_tabs, expands))
                    continue
            if char == "\n" and heredocs:
                index = self.skip_heredoc_bodies(index + 1, heredocs, substitutions)
                heredocs.clear()
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        return self.unclosed("a parenthesised group or $(...) substitution", offset)

    # -- here-documents --

    def heredoc_at(self, offset: int) -> tuple[str, bool, bool, int] | None:
        """``(delimiter, strip_tabs, expands, end)`` for a here-document opener at *offset*, else ``None``.

        ``expands`` is true for an unquoted delimiter, whose body bash expands.
        """
        if self.text.startswith("<<<", offset):
            return None
        match = _HEREDOC_RE.match(self.text, offset)
        if match is None:
            return None
        quoted = match.group(2) if match.group(2) is not None else match.group(3)
        bare = match.group(4)
        if quoted is not None:
            return quoted, bool(match.group(1)), False, match.end()
        expands = "\\" not in bare and "'" not in bare and '"' not in bare
        return bare.replace("\\", "").strip("'\""), bool(match.group(1)), expands, match.end()

    def skip_heredoc_bodies(
        self, offset: int, heredocs: list[tuple[str, bool, bool]], substitutions: list[tuple[int, int]] | None
    ) -> int:
        """Past the bodies of *heredocs*, in order, starting at the line that begins at *offset*.

        With *substitutions*, the command substitutions in each body bash expands are added to it.
        """
        index = offset
        for delimiter, strip_tabs, expands in heredocs:
            opened_at = index
            while True:
                if index >= self.size:
                    return self.unclosed(f"a here-document ending at {delimiter!r}", max(opened_at - 1, 0))
                end = self.line_end(index)
                line = self.text[index:end]
                if strip_tabs:
                    line = line.lstrip("\t")
                if line.rstrip() == delimiter:
                    if expands and substitutions is not None:
                        self.collect_expansions(opened_at, index, substitutions)
                    index = end + 1
                    break
                index = end + 1
        return min(index, self.size)

    def collect_expansions(self, start: int, end: int, substitutions: list[tuple[int, int]]) -> None:
        """Add the command substitutions in ``text[start:end]``, text whose quotes are literal."""
        index = start
        while index < end:
            special = _EXPANSION_START_RE.search(self.text, index, end)
            if special is None:
                return
            index = special.start()
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == "`":
                index = self.skip_backquoted_substitution(index, substitutions)
            elif self.text.startswith("(", index + 1):
                index = self.skip_dollar_paren(index, substitutions)
            elif self.text.startswith("{", index + 1):
                index = self.skip_braces(index + 1, substitutions)
            else:
                index += 1


class _Lexer:
    """Splits ``text[start:end]`` into words, operators and newlines."""

    def __init__(self, text: _Text, start: int, end: int) -> None:
        self.text = text
        self.end = end
        self.index = start
        self.tokens: list[_Token] = []
        self._heredocs: list[tuple[str, bool, bool]] = []

    def tokens_of(self) -> list[_Token]:
        """Every token in the region, in order."""
        raw = self.text.text
        while self.index < self.end:
            char = raw[self.index]
            if char in " \t\r":
                self.index += 1
            elif char == "\\" and raw.startswith("\n", self.index + 1):
                self.index += 2
            elif char == "\n":
                line = self.text.line_of(self.index)
                self.tokens.append(_Token("newline", "\n", line))
                self.index += 1
                if self._heredocs:
                    bodies: list[tuple[int, int]] = []
                    self.index = min(self.text.skip_heredoc_bodies(self.index, self._heredocs, bodies), self.end)
                    self._heredocs.clear()
                    if bodies:
                        self.tokens.append(_Token("heredoc", "", line + 1, tuple(bodies)))
            elif char == "#":
                self.index = min(self.text.line_end(self.index), self.end)
            elif char in "<>" and raw.startswith("(", self.index + 1):
                self._process_substitution()
            elif raw.startswith("((", self.index):
                # An arithmetic command: no command names inside but its substitutions'.
                line = self.text.line_of(self.index)
                inside: list[tuple[int, int]] = []
                self.index = min(self.text.skip_parens(self.index, arithmetic=True, substitutions=inside), self.end)
                self.tokens.append(_Token("word", "((", line, tuple(inside)))
            else:
                self._operator_or_word()
        return self.tokens

    def _process_substitution(self) -> None:
        """``<(...)`` or ``>(...)``: one word whose inside is read as commands."""
        line = self.text.line_of(self.index)
        start = self.index
        self.index = min(self.text.skip_parens(self.index + 1), self.end)
        self.tokens.append(_Token("word", self.text.text[start : self.index], line, ((start + 2, self.index - 1),)))

    def _operator_or_word(self) -> None:
        raw = self.text.text
        line = self.text.line_of(self.index)
        if raw[self.index] == "<":
            opener = self.text.heredoc_at(self.index)
            if opener is not None:
                delimiter, strip_tabs, expands, after = opener
                self.tokens.append(_Token("op", "<<", line))
                self.tokens.append(_Token("word", delimiter, line))
                self._heredocs.append((delimiter, strip_tabs, expands))
                self.index = after
                return
        for operator in _OPERATORS:
            if raw.startswith(operator, self.index):
                self.tokens.append(_Token("op", operator, line))
                self.index += len(operator)
                return
        self._word(line)

    def _word(self, line: int) -> None:
        """One word, its quoting and substitutions included."""
        raw = self.text.text
        start = self.index
        substitutions: list[tuple[int, int]] = []
        index = self.index
        while index < self.end:
            char = raw[index]
            plain = _PLAIN_RUN_RE.match(raw, index)
            if plain is not None:
                index = plain.end()
            elif char == "\\":
                index += 2
            elif char == "'":
                index = self.text.skip_single_quoted(index)
            elif char == '"':
                index = self.text.skip_double_quoted(index, substitutions)
            elif char == "`":
                index = self.text.skip_backquoted_substitution(index, substitutions)
            elif char == "$":
                index = self._dollar(index, substitutions)
            elif char == "(" and index > start and raw[index - 1] in "=@!+*?":
                # An array assignment ``name=(...)`` or an extended glob ``@(...)``: values, not commands.
                index = self.text.skip_parens(index, substitutions=substitutions)
            else:
                break
        self.index = min(index, self.end)
        text = raw[start : self.index]
        if text.isdigit() and raw.startswith(("<", ">"), self.index):
            return  # A file-descriptor number belongs to the redirection after it.
        self.tokens.append(_Token("word", text, line, tuple(substitutions)))

    def _dollar(self, index: int, substitutions: list[tuple[int, int]]) -> int:
        raw = self.text.text
        following = raw[index + 1 : index + 2]
        if following == "(":
            return self.text.skip_dollar_paren(index, substitutions)
        if following == "{":
            return self.text.skip_braces(index + 1, substitutions)
        if following == "'":
            return self.text.skip_ansi_c_quoted(index + 1)
        return index + 1


@dataclasses.dataclass(eq=False, slots=True)
class Definition:
    """A function an extractor found, ``line_start`` to ``line_end``; ``owner`` is the function whose body holds it."""

    name: str
    line_start: int
    line_end: int
    owner: Definition | None


@dataclasses.dataclass(frozen=True, slots=True)
class Reference:
    """A call, source or invocation of *target* on *line*, from the function *owner* (``None``: the script)."""

    kind: EdgeKind
    owner: Definition | None
    target: str
    line: int


@dataclasses.dataclass(eq=False, slots=True)
class _Frame:
    """An open compound command: ``{``, ``(``, ``if``, ``case`` or a loop's ``do``.

    ``definition`` is the function this frame is the body of; ``case_state`` is
    ``head``, ``pattern`` or ``body`` for a ``case`` frame.
    """

    kind: str
    definition: Definition | None = None
    case_state: str = ""


class _Collector:
    """What every parser of one file adds to: the definitions and references found."""

    def __init__(self, text: _Text) -> None:
        self.text = text
        self.definitions: list[Definition] = []
        self.references: list[Reference] = []


class _Parser:
    """Walks one region's tokens, tracking command starts, and records definitions and references."""

    def __init__(self, collector: _Collector, owner: Definition | None) -> None:
        self.collector = collector
        self.base_owner = owner
        self.frames: list[_Frame] = []
        self.command_start = True
        self.awaiting_body: Definition | None = None
        self.in_test = False
        self.skip_word = False
        self.expect_function_name = False
        self.argument_of = ""
        self.arguments: list[_Token] = []

    def owner(self) -> Definition | None:
        """The innermost function whose body is open, else the region's own owner."""
        for frame in reversed(self.frames):
            if frame.definition is not None:
                return frame.definition
        return self.base_owner

    def parse(self, start: int, end: int) -> None:
        """Read ``text[start:end]``; substitutions inside its words are read as regions of their own."""
        tokens = _Lexer(self.collector.text, start, end).tokens_of()
        index = 0
        while index < len(tokens):
            token = tokens[index]
            for sub_start, sub_end in token.substitutions:
                _Parser(self.collector, self.owner()).parse(sub_start, sub_end)
            if token.kind == "word":
                index = self._word(tokens, index)
            elif token.kind == "heredoc":
                index += 1
            else:
                self._operator(token)
                index += 1
        self._end_command()

    # -- commands and their arguments --

    def _end_command(self) -> None:
        """Record what the finished command's arguments name (a sourced or invoked path)."""
        command, arguments = self.argument_of, self.arguments
        self.argument_of, self.arguments = "", []
        if not command:
            return
        found = argument_reference(command, [(argument.text, argument.line) for argument in arguments])
        if found is not None:
            self._reference(*found)

    def _reference(self, kind: EdgeKind, target: str, line: int) -> None:
        if target:
            self.collector.references.append(Reference(kind, self.owner(), target, line))

    # -- frames --

    def _push(self, kind: str) -> _Frame:
        frame = _Frame(kind)
        if self.awaiting_body is not None:
            frame.definition = self.awaiting_body
            self.awaiting_body = None
        self.frames.append(frame)
        return frame

    def _pop(self, kind: str, line: int) -> None:
        """Close the innermost open *kind* frame and any left open inside it."""
        for position in range(len(self.frames) - 1, -1, -1):
            if self.frames[position].kind == kind:
                for frame in self.frames[position:]:
                    if frame.definition is not None:
                        frame.definition.line_end = line
                del self.frames[position:]
                return

    def _case(self) -> _Frame | None:
        """The innermost frame when it is a ``case``."""
        return self.frames[-1] if self.frames and self.frames[-1].kind == "case" else None

    # -- tokens --

    def _operator(self, token: _Token) -> None:
        text = token.text
        if self.in_test:
            return
        if token.kind == "newline":
            case = self._case()
            if case is None or case.case_state == "body":
                self._end_command()
                self.command_start = True
            return
        if text in _REDIRECTS:
            self.skip_word = True
            return
        case = self._case()
        if case is not None and case.case_state != "body":
            if text == ")" and case.case_state == "pattern":
                case.case_state = "body"
                self.command_start = True
            return
        if case is not None and text in _CASE_CLAUSE_ENDS:
            self._end_command()
            case.case_state = "pattern"
            return
        if text == "(":
            self._end_command()
            self._push("(")
            self.command_start = True
        elif text == ")":
            self._end_command()
            self._pop("(", token.line)
            self.command_start = False
        else:
            self._end_command()
            self.command_start = text in _COMMAND_SEPARATORS or text in _CASE_CLAUSE_ENDS

    def _word(self, tokens: list[_Token], index: int) -> int:
        """Handle the word at *index*; return the index of the next token to read."""
        token = tokens[index]
        text = token.text
        if self.skip_word:
            self.skip_word = False
            return index + 1
        if self.in_test:
            if text == "]]":
                self.in_test = False
                self.command_start = False
            return index + 1
        case = self._case()
        if case is not None and case.case_state == "head":
            if text == "in":
                case.case_state = "pattern"
            return index + 1
        if case is not None and case.case_state == "pattern":
            if text == "esac":
                self._pop("case", token.line)
                self.command_start = False
            return index + 1
        if self.expect_function_name:
            self.expect_function_name = False
            return self._define(tokens, index)
        if not self.command_start:
            if self.argument_of:
                self.arguments.append(token)
            return index + 1
        return self._command_word(tokens, index)

    def _command_word(self, tokens: list[_Token], index: int) -> int:
        """The word at *index* stands where a command name may: a keyword, assignment, definition or call."""
        token = tokens[index]
        text = token.text
        if _ASSIGNMENT_RE.match(text):
            return index + 1
        if text in _PREFIX_KEYWORDS:
            if text in ("if", "{"):
                self._push(text)
            elif text == "do":
                self._push("do")
            return index + 1
        if text in _CLOSING_KEYWORDS:
            self._pop({"fi": "if", "done": "do", "esac": "case", "}": "{"}[text], token.line)
            self.command_start = False
            return index + 1
        if text == "case":
            self._push("case").case_state = "head"
            return index + 1
        if text == "[[":
            self.in_test = True
            return index + 1
        if text == "function":
            self.expect_function_name = True
            return index + 1
        self.command_start = False
        self.awaiting_body = None
        if text in _LOOP_KEYWORDS or text in _DECLARATION_BUILTINS:
            return index + 1
        if _is_definition_parens(tokens, index + 1) and is_function_name(text):
            return self._define(tokens, index)
        if text in _SOURCE_COMMANDS or text in _SHELL_COMMANDS or _PYTHON_RE.fullmatch(text):
            self.argument_of = text
        found = command_word_reference(text)
        if found is not None:
            self._reference(found[0], found[1], token.line)
        return index + 1

    def _define(self, tokens: list[_Token], index: int) -> int:
        """Record the function named at *index*, skip its ``()``, and wait for its body."""
        token = tokens[index]
        definition = Definition(token.text, token.line, token.line, self.owner())
        if is_function_name(token.text):
            self.collector.definitions.append(definition)
            self.awaiting_body = definition
        index += 1
        if _is_definition_parens(tokens, index):
            index += 2
        self.command_start = True
        return index


def _is_definition_parens(tokens: list[_Token], index: int) -> bool:
    """True when the tokens at *index* are the ``(`` ``)`` of a function definition."""
    return (
        index + 1 < len(tokens)
        and tokens[index].kind == "op"
        and tokens[index].text == "("
        and tokens[index + 1].kind == "op"
        and tokens[index + 1].text == ")"
    )


def _unquote(word: str) -> str:
    """*word* with its outer quoting removed; quotes inside ``$(...)`` and ``${...}`` are kept."""
    out: list[str] = []
    depth = 0
    index = 0
    while index < len(word):
        char = word[index]
        if char == "\\" and depth == 0 and index + 1 < len(word):
            out.append(word[index + 1])
            index += 2
            continue
        if char == "$" and word[index + 1 : index + 2] in ("(", "{"):
            depth += 1
            out.append(word[index : index + 2])
            index += 2
            continue
        if depth and char in "({":
            depth += 1
        elif depth and char in ")}":
            depth -= 1
        elif depth == 0 and char in "'\"":
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


# -- shared with the tree-sitter extractor: what a command means, and the result both build --


_NOT_CALLS = _SOURCE_COMMANDS | _DECLARATION_BUILTINS | _RESERVED_WORDS


def is_function_name(word: str) -> bool:
    """True when *word* is a name a bash function may carry and a call may name.

    Letters, digits and ``_ : . -``, starting with a letter or ``_``.
    """
    return _NAME_RE.fullmatch(word) is not None


def command_word_reference(word: str) -> tuple[EdgeKind, str] | None:
    """What a command's first word, as written, references: ``(kind, target)`` or ``None``.

    A word starting with ``./`` invokes that path (outer quotes removed); any
    other function name is a call candidate, except ``source`` and ``.``, a
    declaration command (``local``, ``declare``, ``export``, ``readonly``,
    ``typeset``, ``unset``) and a reserved word. A word that is none of these
    (a quoted string, an expansion, ``[``) references nothing.
    """
    if word.startswith("./") and len(word) > 2:
        target = _unquote(word)
        return (EdgeKind.INVOKES, target) if target else None
    if is_function_name(word) and word not in _NOT_CALLS:
        return EdgeKind.CALLS, word
    return None


def argument_reference(command: str, arguments: Sequence[tuple[str, int]]) -> tuple[EdgeKind, str, int] | None:
    """What *command*'s *arguments* — ``(word as written, line)`` pairs, redirections excluded — name.

    Returns ``(kind, target, line)`` or ``None``:

    - ``source`` and ``.``: ``sources`` the first argument.
    - ``bash`` and ``sh``: ``invokes`` the first argument that is not an option;
      ``-c`` before it invokes nothing.
    - any ``python`` interpreter name: ``invokes`` the module after ``-m``, on the line of the ``-m``.

    The target is the word with its outer quotes removed; an empty one references nothing.
    """
    found: tuple[EdgeKind, str, int] | None = None
    if command in _SOURCE_COMMANDS:
        if arguments:
            found = EdgeKind.SOURCES, _unquote(arguments[0][0]), arguments[0][1]
    elif command in _SHELL_COMMANDS:
        for word, line in arguments:
            if word == "-c":
                break
            if not word.startswith("-"):
                found = EdgeKind.INVOKES, _unquote(word), line
                break
    elif _PYTHON_RE.fullmatch(command):
        for position, (word, line) in enumerate(arguments[:-1]):
            if word == "-m":
                found = EdgeKind.INVOKES, _unquote(arguments[position + 1][0]), line
                break
    return found if found is not None and found[1] else None


def _resolve_call(definitions: dict[str, list[Definition]], name: str, line: int) -> Definition | None:
    """The definition of *name* a call on *line* reaches: the last at or above it, else the first."""
    candidates = definitions.get(name)
    if not candidates:
        return None
    earlier = [definition for definition in candidates if definition.line_start <= line]
    return earlier[-1] if earlier else candidates[0]


def _header_comment(lines: Sequence[str], line: int) -> str:
    """The doc of a function defined on 1-based *line* of *lines*: its header comment's first line, or empty.

    The module docstring's "Header comments" says which comment that is.
    """
    block: list[str] = []
    index = line - 2
    while 0 <= index < len(lines):
        stripped = lines[index].strip()
        if not stripped.startswith("#") or (index == 0 and stripped.startswith("#!")):
            break
        block.append(stripped.lstrip("#"))
        index -= 1
    for text in reversed(block):
        if _WORDED_RE.search(text) and not _SHELLCHECK_DIRECTIVE_RE.match(text.strip()):
            return " ".join(text.split())
    return ""


def build_result(
    path: str,
    data: bytes,
    definitions: Sequence[Definition],
    references: Sequence[Reference],
    errors: Sequence[str],
    error_lines: Sequence[tuple[int, int]] = (),
) -> ExtractResult:
    """The nodes, edges, diagnostics and confidence of one bash file, as the module docstring lays them out.

    *definitions* and *references* are what an extractor found in *path*
    (content *data*); *errors* is one plain-language message per error region,
    each becoming a diagnostic prefixed with *path* and together the file's
    ``error-nodes(N)`` confidence; *error_lines* is each region's line span, the
    result's ``error_lines``.
    """
    script = Node(NodeKind.SCRIPT, pathlib.PurePosixPath(path).name, path, path, 1, line_count(data), _LANGUAGE)
    nodes: list[Node] = [script]
    edges: list[Edge] = []
    by_name: dict[str, list[Definition]] = {}

    def qualified(definition: Definition | None) -> str:
        return path if definition is None else function_qualified_name(path, definition.name)

    lines = data.decode("utf-8", errors="replace").split("\n") if definitions else []

    for definition in definitions:
        by_name.setdefault(definition.name, []).append(definition)
        nodes.append(
            Node(
                NodeKind.FUNCTION,
                definition.name,
                qualified(definition),
                path,
                definition.line_start,
                max(definition.line_end, definition.line_start),
                _LANGUAGE,
                doc=_header_comment(lines, definition.line_start),
            )
        )
        edges.append(
            Edge(
                qualified(definition.owner),
                qualified(definition),
                EdgeKind.DEFINES,
                definition.line_start,
                True,
                path,
            )
        )
    externals: dict[str, Node] = {}
    for reference in references:
        source = qualified(reference.owner)
        if reference.kind is not EdgeKind.CALLS:
            edges.append(Edge(source, reference.target, reference.kind, reference.line, False, path))
            continue
        callee = _resolve_call(by_name, reference.target, reference.line)
        if callee is not None:
            edges.append(Edge(source, qualified(callee), EdgeKind.CALLS, reference.line, True, path))
            continue
        if reference.target not in externals:
            externals[reference.target] = Node(
                NodeKind.EXTERNAL,
                reference.target,
                reference.target,
                path,
                reference.line,
                reference.line,
                _LANGUAGE,
            )
        edges.append(Edge(source, reference.target, EdgeKind.CALLS, reference.line, False, path))
    nodes.extend(externals.values())
    return ExtractResult(
        nodes=nodes,
        edges=edges,
        diagnostics=tuple(f"{path}: {error}" for error in errors),
        confidence=Confidence.from_error_count(len(errors)),
        error_lines=tuple(error_lines),
    )


@dataclasses.dataclass(frozen=True)
class Scan:
    """What the scanner found in one file: its definitions and references, and its error regions' messages and
    line spans (one span per message)."""

    definitions: tuple[Definition, ...]
    references: tuple[Reference, ...]
    errors: tuple[str, ...]
    error_lines: tuple[tuple[int, int], ...]


def scan(data: bytes) -> Scan:
    """Read *data* with the quote-aware scanner (see the module docstring); never raises."""
    text = _Text(data.decode("utf-8", errors="replace"))
    collector = _Collector(text)
    try:
        _Parser(collector, None).parse(0, text.size)
    except RecursionError:
        message = "the file nests substitutions too deeply to read; what was read before is kept"
        text.errors[message] = None
        text.error_lines[message] = (1, text.last_line())
    return Scan(
        tuple(collector.definitions),
        tuple(collector.references),
        tuple(text.errors),
        tuple(text.error_lines[message] for message in text.errors),
    )


class BashPatternExtractor(Extractor):
    """Reads bash with a quote-aware scanner and no parser library; see the module docstring.

    A fallback: it claims only what no other extractor claims, and yields its
    claims to a non-fallback bash extractor that registers later.
    """

    name = "patterns"
    language = _LANGUAGE
    extensions = (".sh", ".bash")
    interpreters = ("bash", "sh", "dash")
    fallback = True

    def extract(self, path: str, data: bytes) -> ExtractResult:
        """Scan *data*, the content of *path*, into nodes and edges; never raises."""
        found = scan(data)
        return build_result(path, data, found.definitions, found.references, found.errors, found.error_lines)


#: The registered instance: the registry hands bash files to it until a non-fallback bash extractor registers.
EXTRACTOR = REGISTRY.register(BashPatternExtractor())
