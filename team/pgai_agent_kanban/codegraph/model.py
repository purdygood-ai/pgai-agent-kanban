"""
model.py — the code graph's records: nodes, edges, file records, doc links, confidence, census and state.

Every record is a frozen dataclass. :class:`Node`, :class:`Edge`,
:class:`FileRecord`, the doc-link records and :class:`Census` carry ``to_dict()`` and
``from_dict()``; ``from_dict`` ignores keys the record does not declare
(:func:`pgai_agent_kanban.lib.dataclass_records.from_known_fields`), so a
record written by a newer build still reads.

Vocabularies
------------
:class:`NodeKind`    ``file``, ``module``, ``script``, ``function``, ``method``, ``class``,
                     ``test``, ``external``. An ``external`` node is a name an extractor saw
                     called but never saw defined.
:class:`EdgeKind`    ``defines``, ``calls``, ``imports``, ``sources``, ``invokes``, ``tests``.
:class:`Confidence`  per file: ``clean``, ``error-nodes(N)`` (the parser recovered from N
                     error regions), ``unparsed``.
:class:`GraphState`  ``available`` (every source language covered), ``partial`` (some
                     languages uncovered), ``unavailable`` (the graph must not be offered).

Paths
-----
Every ``file`` and ``path`` field is relative to the checkout root, with ``/``
separators. :func:`is_test_path` decides a file record's ``is_test`` flag;
:func:`in_test_directory` is its directory rule alone, which the census also
uses to tell test data from project code.

Doc links
---------
:class:`DocFile`            one Markdown doc the build read: its path, hash and line count.
:class:`DocMention`         a token in a doc's code text that names one definition or file.
:class:`UnresolvedMention`  a path in a doc's code text that no file in the checkout has.

A doc-link record holds paths, lines, hashes and the token or path as
written, never other document text.

Public API
----------
``NodeKind``, ``EdgeKind``, ``GraphState``, ``ConfidenceKind``
``Confidence``, ``CLEAN``, ``UNPARSED``
``Node``, ``Edge``, ``FileRecord``
``DocFile``, ``DocMention``, ``UnresolvedMention``
``LanguageCoverage``, ``LanguageSize``, ``TestSize``, ``Census``
``StateVerdict``
``is_test_path(path) -> bool``
``in_test_directory(path) -> bool``
"""

from __future__ import annotations

import dataclasses
import enum
import pathlib
import re
from collections.abc import Mapping
from typing import Any, Self

from pgai_agent_kanban.lib.dataclass_records import from_known_fields

__all__ = [
    "CLEAN",
    "UNPARSED",
    "Census",
    "Confidence",
    "ConfidenceKind",
    "DocFile",
    "DocMention",
    "Edge",
    "EdgeKind",
    "FileRecord",
    "GraphState",
    "LanguageCoverage",
    "LanguageSize",
    "Node",
    "NodeKind",
    "StateVerdict",
    "TestSize",
    "UnresolvedMention",
    "in_test_directory",
    "is_test_path",
]


class NodeKind(enum.StrEnum):
    """What a node stands for."""

    FILE = "file"
    MODULE = "module"
    SCRIPT = "script"
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    TEST = "test"
    EXTERNAL = "external"


class EdgeKind(enum.StrEnum):
    """How an edge's source relates to its target."""

    DEFINES = "defines"
    CALLS = "calls"
    IMPORTS = "imports"
    SOURCES = "sources"
    INVOKES = "invokes"
    TESTS = "tests"


class GraphState(enum.StrEnum):
    """Whether a project's graph may be offered as an answer."""

    AVAILABLE = "available"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


class ConfidenceKind(enum.StrEnum):
    """The three shapes a file's confidence takes."""

    CLEAN = "clean"
    ERROR_NODES = "error-nodes"
    UNPARSED = "unparsed"


def _coerce_enum[E: enum.StrEnum](enum_cls: type[E], value: Any, field: str) -> E:
    """*value* as a member of *enum_cls*; a ValueError naming *field* and the accepted values otherwise."""
    try:
        return enum_cls(value)
    except ValueError:
        accepted = ", ".join(member.value for member in enum_cls)
        raise ValueError(f"{field} {value!r} is not one of: {accepted}") from None


# Liberal reading: any case, ``-`` or ``_``, optional spaces inside the parentheses.
_ERROR_NODES_RE = re.compile(r"^\s*error[-_]nodes\s*\(\s*(\d+)\s*\)\s*$", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class Confidence:
    """How much of one file the extractor could read.

    ``error_regions`` is the number of regions the parser recovered from; it is
    positive exactly when ``kind`` is ``error-nodes`` and zero otherwise.
    ``str()`` gives the canonical text: ``clean``, ``error-nodes(N)`` or ``unparsed``.
    """

    kind: ConfidenceKind
    error_regions: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _coerce_enum(ConfidenceKind, self.kind, "confidence kind"))
        if self.kind is ConfidenceKind.ERROR_NODES and self.error_regions < 1:
            raise ValueError(f"error-nodes confidence needs a positive region count, got {self.error_regions}")
        if self.kind is not ConfidenceKind.ERROR_NODES and self.error_regions != 0:
            raise ValueError(f"{self.kind} confidence carries no region count, got {self.error_regions}")

    def __str__(self) -> str:
        if self.kind is ConfidenceKind.ERROR_NODES:
            return f"error-nodes({self.error_regions})"
        return self.kind.value

    @classmethod
    def from_error_count(cls, error_regions: int) -> Confidence:
        """``clean`` for zero recovered error regions, ``error-nodes(N)`` for N > 0."""
        if error_regions < 0:
            raise ValueError(f"error region count cannot be negative, got {error_regions}")
        if error_regions == 0:
            return CLEAN
        return cls(ConfidenceKind.ERROR_NODES, error_regions)

    @classmethod
    def parse(cls, text: str) -> Confidence:
        """The confidence *text* names; case, ``-``/``_`` and surrounding spaces are tolerated.

        Raises:
            ValueError: *text* is not ``clean``, ``unparsed`` or ``error-nodes(N)``.
        """
        match = _ERROR_NODES_RE.match(text)
        if match:
            return cls.from_error_count(int(match.group(1)))
        word = text.strip().lower()
        if word == ConfidenceKind.CLEAN.value:
            return CLEAN
        if word == ConfidenceKind.UNPARSED.value:
            return UNPARSED
        raise ValueError(f"confidence {text!r} is not one of: clean, error-nodes(N), unparsed")


#: A file every region of which was read.
CLEAN = Confidence(ConfidenceKind.CLEAN)
#: A file no extractor read: uncovered, or its parse failed outright.
UNPARSED = Confidence(ConfidenceKind.UNPARSED)


class _DictRecord:
    """``to_dict()``/``from_dict()`` for a frozen dataclass record.

    ``to_dict`` writes each field's plain value: an enum member as its text,
    a :class:`Confidence` as its canonical text. ``from_dict`` passes only the
    keys the record declares, so a dict from a newer build still reads.
    """

    def to_dict(self) -> dict[str, Any]:
        """The record as a JSON-ready dict of its fields' plain values."""
        return {f.name: _plain(getattr(self, f.name)) for f in dataclasses.fields(self)}  # type: ignore[arg-type]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        """The record *data* describes; keys the record does not declare are ignored."""
        return from_known_fields(cls, data)


def _plain(value: Any) -> Any:
    """*value* as JSON-ready data: an enum as its text, a confidence as its canonical text."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Confidence):
        return str(value)
    return value


@dataclasses.dataclass(frozen=True)
class Node(_DictRecord):
    """One definition, file or external name in the graph.

    ``file`` is the path the node is defined in. For an ``external`` node it is
    the file whose extraction recorded the name, so removing that file removes
    the node too. ``line_start`` and ``line_end`` are 1-based and inclusive; an
    ``external`` node carries the line of the reference that produced it.
    ``signature`` is the definition's declaration as written (``def area(w, h)``)
    and ``doc`` the first line of its docstring or header comment; both are
    empty when the extractor records neither.
    """

    kind: NodeKind
    name: str
    qualified_name: str
    file: str
    line_start: int
    line_end: int
    language: str
    signature: str = ""
    doc: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _coerce_enum(NodeKind, self.kind, "node kind"))


@dataclasses.dataclass(frozen=True)
class Edge(_DictRecord):
    """One relationship between two nodes, named by qualified name.

    ``source`` and ``target`` are qualified names rather than row ids, so a
    file can be re-extracted without rewiring edges other files own.
    ``resolved`` is true when ``target`` names a definition the extractor
    found; an unresolved target is an ``external`` name or an unresolved path.
    ``file`` is the path whose extraction produced the edge: removing that file
    removes the edge.
    """

    source: str
    target: str
    kind: EdgeKind
    line: int
    resolved: bool
    file: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _coerce_enum(EdgeKind, self.kind, "edge kind"))
        object.__setattr__(self, "resolved", bool(self.resolved))


@dataclasses.dataclass(frozen=True)
class FileRecord(_DictRecord):
    """One file the builder saw, covered or not.

    ``lines`` counts every line; ``code_lines`` counts the non-blank,
    non-comment ones. ``is_test`` follows :func:`is_test_path`. ``extractor``
    names the extractor that read the file, or is ``None`` for a file no
    extractor claims (uncovered), whose confidence is then ``unparsed``.
    """

    path: str
    language: str
    sha256: str
    lines: int
    code_lines: int
    is_test: bool
    extractor: str | None = None
    confidence: Confidence = CLEAN

    def __post_init__(self) -> None:
        object.__setattr__(self, "is_test", bool(self.is_test))
        if isinstance(self.confidence, str):
            object.__setattr__(self, "confidence", Confidence.parse(self.confidence))

    @property
    def covered(self) -> bool:
        """True when an extractor read this file."""
        return self.extractor is not None


@dataclasses.dataclass(frozen=True)
class DocFile(_DictRecord):
    """One doc file the build read: ``path``, the ``sha256`` of its bytes and its ``lines`` count.

    A doc file is not source: it has no :class:`FileRecord`, and its content
    is never stored.
    """

    path: str
    sha256: str
    lines: int


@dataclasses.dataclass(frozen=True)
class DocMention(_DictRecord):
    """A token in doc ``doc`` at 1-based ``line`` that names one definition or file in the graph.

    ``token`` is the token as written. The definition it names is the node
    whose qualified name is ``target``, defined in ``target_file`` at
    ``target_line`` (its ``line_start``); a mention of a file names that
    file's ``module`` or ``script`` node. The target is named by value, not
    by row id, so a refresh and a cold build of the same tree record the
    same mention.
    """

    doc: str
    line: int
    token: str
    target: str
    target_file: str
    target_line: int


@dataclasses.dataclass(frozen=True)
class UnresolvedMention(_DictRecord):
    """A ``path`` as written in doc ``doc`` at 1-based ``line`` that matches no file in the checkout."""

    doc: str
    line: int
    path: str


@dataclasses.dataclass(frozen=True)
class LanguageCoverage:
    """For one language: how many files an extractor read and how many none could.

    ``extractor`` names how the covered files were read (an extractor name, or
    a mode such as ``patterns``); empty when nothing covered the language.
    ``reason`` says why the uncovered files were not read when that is known
    (``language pack not installed``, ``go grammar could not be loaded: ...``,
    ``python_ast could not parse broken.py:3: invalid syntax``); empty otherwise,
    and in a census recorded before the field existed.
    """

    language: str
    covered: int
    uncovered: int
    extractor: str = ""
    reason: str = ""

    @property
    def total(self) -> int:
        """Covered plus uncovered files."""
        return self.covered + self.uncovered

    @property
    def coverage_pct(self) -> float:
        """Covered files as a percentage of all files in the language; 100.0 when there are none."""
        if self.total == 0:
            return 100.0
        return 100.0 * self.covered / self.total


@dataclasses.dataclass(frozen=True)
class LanguageSize:
    """For one language: files, total lines and code lines (non-blank, non-comment)."""

    language: str
    files: int
    lines: int
    code_lines: int


@dataclasses.dataclass(frozen=True)
class TestSize:
    """Test files, their total lines, and the number of ``test`` nodes."""

    __test__ = False  # A record, not a pytest test class.

    files: int
    lines: int
    functions: int


@dataclasses.dataclass(frozen=True)
class Census:
    """Coverage and size per language, at the commit the graph was built from.

    ``commit`` is empty for a checkout that is not a git work tree.
    ``bash_mode`` is how bash files are read: ``tree-sitter``, ``patterns``,
    or empty when no extractor reads bash. ``test_data_files`` counts the
    files left out of every other figure as test data (see
    :func:`~pgai_agent_kanban.codegraph.census.take_census`); zero in a
    census recorded before the field existed.
    """

    commit: str
    coverage: tuple[LanguageCoverage, ...] = ()
    sizes: tuple[LanguageSize, ...] = ()
    tests: TestSize = TestSize(0, 0, 0)
    bash_mode: str = ""
    test_data_files: int = 0

    def coverage_for(self, language: str) -> LanguageCoverage | None:
        """The coverage entry for *language*, or ``None`` when the census never saw it."""
        for entry in self.coverage:
            if entry.language == language:
                return entry
        return None

    def size_for(self, language: str) -> LanguageSize | None:
        """The size entry for *language*, or ``None`` when the census never saw it."""
        for entry in self.sizes:
            if entry.language == language:
                return entry
        return None

    def uncovered_languages(self) -> tuple[str, ...]:
        """Languages with at least one uncovered file, in census order."""
        return tuple(entry.language for entry in self.coverage if entry.uncovered > 0)

    @property
    def covered_files(self) -> int:
        """Source files an extractor read, across every language."""
        return sum(entry.covered for entry in self.coverage)

    @property
    def total_files(self) -> int:
        """Source files seen, covered or not, across every language."""
        return sum(entry.total for entry in self.coverage)

    @property
    def coverage_pct(self) -> float:
        """Covered source files as a percentage of all source files; 100.0 when there are none."""
        if self.total_files == 0:
            return 100.0
        return 100.0 * self.covered_files / self.total_files

    def main_language(self) -> str | None:
        """The source language with the most code lines; ``None`` when the census saw no source file.

        A tie goes to the language with more files, then to the name that sorts first.
        """
        if not self.sizes:
            return None
        return min(self.sizes, key=lambda size: (-size.code_lines, -size.files, size.language)).language

    def to_dict(self) -> dict[str, Any]:
        """The census as a JSON-ready dict of plain lists and dicts."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Census:
        """The census *data* describes, as :meth:`to_dict` wrote it; unknown keys are ignored, missing ones default."""
        return cls(
            commit=str(data.get("commit", "")),
            coverage=tuple(from_known_fields(LanguageCoverage, item) for item in data.get("coverage", ())),
            sizes=tuple(from_known_fields(LanguageSize, item) for item in data.get("sizes", ())),
            tests=from_known_fields(TestSize, data.get("tests") or {"files": 0, "lines": 0, "functions": 0}),
            bash_mode=str(data.get("bash_mode", "")),
            test_data_files=_whole_count(data.get("test_data_files", 0)),
        )


@dataclasses.dataclass(frozen=True)
class StateVerdict:
    """A graph state, the plain-language reason for it, and the stable name of the rule that decided it.

    ``rule`` is a machine key a caller can match on (the census module names
    the rules); empty when no rule was recorded.
    """

    state: GraphState
    reason: str
    rule: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "state", _coerce_enum(GraphState, self.state, "graph state"))
        object.__setattr__(self, "rule", str(self.rule))

    def to_dict(self) -> dict[str, str]:
        """``{"state": ..., "reason": ..., "rule": ...}`` with the state as text."""
        return {"state": self.state.value, "reason": self.reason, "rule": self.rule}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StateVerdict:
        """The verdict *data* describes, as :meth:`to_dict` wrote it; unknown keys are ignored."""
        return cls(str(data.get("state", "")), str(data.get("reason", "")), str(data.get("rule", "")))


_TEST_DIR_NAMES = frozenset({"test", "tests"})


def _path_parts(path: str) -> tuple[str, ...]:
    return pathlib.PurePosixPath(path.replace("\\", "/")).parts


def _whole_count(value: Any) -> int:
    """*value* as a count of zero or more; anything that is not a whole number reads as zero."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


def in_test_directory(path: str) -> bool:
    """True when some directory on *path* is named ``test`` or ``tests`` (case ignored).

    This is the directory rule of :func:`is_test_path`; the file's own name is not looked at.
    """
    return any(part.lower() in _TEST_DIR_NAMES for part in _path_parts(path)[:-1])


def is_test_path(path: str) -> bool:
    """True when *path* is a test file: under a ``test``/``tests`` directory, or named ``test_*``/``*_test``.

    The name test looks at the file name without its extension, so ``test_x.py``,
    ``x_test.go`` and ``test_run.sh`` all count.
    """
    parts = _path_parts(path)
    if not parts:
        return False
    if in_test_directory(path):
        return True
    stem = parts[-1].split(".", 1)[0].lower()
    return stem.startswith("test_") or stem.endswith("_test")
