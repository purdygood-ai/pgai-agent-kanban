"""
query.py — answer code-graph questions from a checkout root's cached graph.

Six questions, one function each, every one returning a plain JSON-ready dict
that a command line prints and a REST route returns unchanged:

``where(project, symbol)``        the definitions of *symbol*.
``callers(project, symbol)``      what calls, sources or invokes *symbol*, ``depth`` levels up.
``callees(project, symbol)``      what *symbol* calls, sources or invokes, ``depth`` levels down.
``file(project, path)``           the definitions in one file, with its file record.
``tests_for(project, symbol)``    the tests that reach *symbol* within ``depth`` call levels.
``status(project)``               the state, coverage and size census of the root's graph.
``recorded_status(project)``      the same figures, read from the cache alone, never the checkout root.

:func:`ask` dispatches any of them by question name (``where``, ``callers``,
``callees``, ``file``, ``tests-for``, ``status``).

Reading, never writing
----------------------
The answers come from the graph the builder cached for the root
(:mod:`.builder`); nothing here builds, refreshes or writes anything, in the
cache or in the checkout root. Two things are read from the checkout root
itself: when the root has no graph, its census is taken read-only
(:func:`~.builder.assess`, as the last build left the root) so an
``unavailable`` project is still reported with its reason; and in a ``partial`` graph the files no extractor reads are
scanned for the subject's name (see "Coverage gaps"). :func:`recorded_status`
reads neither: it answers from the cache alone (see "Recorded status").

The state is decided again on every question from the census the graph was
built with and the project's current ``[codegraph]`` settings
(:func:`~.census.project_state`), so turning the graph off with
``enabled = false`` takes effect before the next build.

Outcomes
--------
Every result carries ``outcome``, which says how to read the rest:

``answered``     the graph answered. ``hits`` may be empty: a symbol that is defined
                 but has no callers answers with no hits, the coverage figures and
                 ``complete`` saying whether a file the graph does not read could add one.
``not_indexed``  the subject is not in the graph: no indexed file defines the symbol,
                 or the file is not one the graph reads. ``gap`` names the files that
                 are not indexed and where the subject's name appears in them. For
                 ``callers`` and ``tests-for`` ``hits`` holds the call sites the graph
                 knows of a name no indexed file defines; it is empty otherwise.
``unavailable``  the graph is not offered for this project; ``reason`` says why.
``not_built``    no readable graph exists for the root yet; ``remedy`` names the build.

A command line maps these to its exit codes without asking again; ``status``
uses ``answered``, ``unavailable`` or ``not_built`` the same way.

Result fields
-------------
Every result: ``question``, ``subject``, ``depth`` (``None`` where it does not
apply), ``project``, ``root``, ``outcome``, ``reason``, ``remedy`` (empty
unless there is a command to run), ``state``, ``state_reason``, ``rule`` (the
census rule that decided the state), ``coverage`` and ``sizes``.

``coverage``  ``files_seen``, ``files_indexed``, ``files_not_indexed``, ``pct``,
              ``files_test_data`` (files under a test directory left out of the
              census as test data; see :mod:`.census`), one entry
              per language (``language``, ``files``, ``indexed``, ``not_indexed``, ``pct``,
              ``mode``, ``reason``: why its files that are not indexed were not read,
              such as ``language pack not installed`` or ``go grammar could not be
              loaded: ...``, else empty), ``bash_mode`` and
              ``line``, the one-line summary a command line
              prints: ``coverage: python 100% bash 100%``, or with a gap
              ``coverage: python 100% ruby 0% (1 file not indexed)``.
``sizes``     per language ``files``, ``lines``, ``code_lines``; ``tests``: ``files``,
              ``lines`` and ``functions`` (the number of ``test`` nodes).

Each question but ``status`` adds ``matches`` (the nodes the subject named,
as hits), ``hits``, ``complete``, ``gap`` and ``suggestions`` (similar symbol
names when nothing matched). ``file`` adds ``file``, the file's record.
``status`` adds ``built``, ``graph``, ``commit``, ``built_at``, ``updated_at``
(the last build or refresh), ``cold_build_seconds`` (the seconds the graph's last
cold build took, a number; absent when the graph records none), ``files`` (``indexed`` and ``seen``),
``unread_directories`` (each submodule and nested repository the build did not
enter: ``path``, ``kind``), ``files_partly_read`` (files read with error
regions), ``nodes``,
``edges`` and ``plugin_failures``: one entry per project plugin module that
failed in the last build (``plugin``, ``path``, ``stage``, ``error``; see
:mod:`.extractors.plugins`), empty when none did. For a root with no graph,
:func:`status` names the plugins that fail to load now and each plugin whose
extraction failed in the root's last ``unavailable`` build, while the same
plugin file still claims the files it left uncovered (those files count as not
indexed, so ``state`` and ``coverage`` are that build's); and
:func:`recorded_status` names those its last ``unavailable`` build recorded.
``status`` also adds ``health``: the project's last health record exactly as
:mod:`.health` stored it in ``projects/<name>/codegraph/health.json`` (the
check of the project's dev-tree root, whatever root was asked about; its own
``root`` says which), or ``{"verdict": "not checked"}`` when there is none.
Reading it runs no probe and no repair.
``status`` ends with ``docs``, what the graph's last doc pass recorded
(:class:`~.builder.DocsState`): ``state`` (``indexed``, ``off`` or ``not
indexed``), ``reason`` (why it is not indexed, else empty), ``files`` (doc
files read), ``skipped`` (doc files over the size limit), ``mentions`` and
``unresolved``; ``files``, ``mentions`` and ``unresolved`` count the doc
tables' rows, and all four figures are zero unless the state is ``indexed``.
A graph that is not offered, or a root with no readable graph, reads ``not
indexed`` with the reason.

A hit is ``kind``, ``name``, ``qualified_name``, ``file``, ``line``,
``line_end``, ``language`` and ``confidence`` (the file's: ``clean``,
``error-nodes(N)``, ``unparsed``). A hit reached over an edge adds ``depth``
(1 for a direct caller or callee), ``relation`` (the edge kind), ``resolved``
and ``via`` (the qualified name at the edge's other end). A caller's
``file:line`` is the call site; a callee's is its definition, or the call
site for a name defined nowhere (an ``external`` node).

Matching
--------
A symbol matches the nodes whose name or qualified name it equals exactly:
``area``, ``shapes.geometry.Rectangle.area``, ``lib/common.sh::greet``,
``bin/run.sh``. A symbol no indexed file defines answers ``not_indexed`` for
every question; ``callers`` and ``tests-for`` still walk its ``external`` name,
so that answer lists the call sites the graph knows in ``hits``. Besides the resolved edges, the
callers of a definition include the unresolved references written as its bare
name in a file of the same language (an attribute call such as
``rect.area()``), with ``resolved`` false.

Coverage gaps
-------------
In a ``partial`` graph a file no extractor reads might define the subject or
call it, so an empty answer is never the whole answer there. ``gap`` carries
``files_not_indexed``, a count per ``languages`` entry, and ``mentions``: each
line of a file that is not indexed where one of the subject's names appears
as a whole word (``file``, ``language``, ``line``, ``text``), up to
:data:`MENTION_LIMIT`, with ``mentions_truncated``. A file the census leaves
out as test data (:func:`~.census.without_test_data`) is not counted.

Two more gaps leave every file indexed (:mod:`.reading_gaps`).
``partly_read_mentions`` (with ``partly_read_mentions_truncated``) lists, in the
same shape, each line where one of the subject's names appears inside an
error region of a file read with error regions, and ``files_partly_read``
counts those files. ``directories_not_read`` lists each submodule and nested
repository the build did not enter (``path``, ``kind``). Any of the three
makes the gap open. ``complete`` is false for ``where``, ``callers`` and
``tests-for`` whenever the gap is open; ``callees`` and ``file`` read only
files the graph indexed, so a gap elsewhere does not make them incomplete.
The reason names each part: ``2 files are not indexed (ruby) and could call
it``, ``1 file is partly read and could call it: ... at a.sh:21``, ``1
directory is not read (vendor/sub, a submodule) and could call it``.

Recorded status
---------------
:func:`recorded_status` answers what :func:`status` answers, from what the
cache holds, so a dashboard or REST read never lists or walks a checkout and
never runs git. For a root with a readable graph its result is exactly
:func:`status`'s. For a root with none it reads the verdict and census the last
``unavailable`` build recorded (:func:`~.builder.read_verdict`), and failing
that only the project's ``[codegraph]`` settings: ``enabled = false`` or an
invalid value answers ``unavailable``; anything else answers ``not_built``.
The state is decided again from that census and the current settings, as for
a graph. Its result adds ``census_source``: ``graph``, ``last_build`` (the
recorded census; ``updated_at`` is then when it was recorded) or ``none`` (no
census is known; every figure is zero and ``state_reason`` names the
settings or the missing build).

Public API
----------
``where``, ``callers``, ``callees``, ``file``, ``tests_for``, ``status``, ``recorded_status``, ``ask``
``Outcome``, ``Question``, ``QUESTIONS``, ``DEFAULT_DEPTH``, ``MENTION_LIMIT``

Every function takes ``root`` (the checkout root; default the project's
``[project] dev_tree_path``) and ``kanban_root`` (default ``KANBAN_ROOT``, else
``PGAI_AGENT_KANBAN_ROOT_PATH``), and raises
:class:`~.builder.BuildRefused` when :func:`~.builder.locate` refuses the
project or root, and ``ValueError`` for a blank subject or a depth below 1.
"""

from __future__ import annotations

import collections
import dataclasses
import enum
import json
import math
import os
import pathlib
import posixpath
import re
import shlex
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from pgai_agent_kanban.codegraph import builder, reading_gaps
from pgai_agent_kanban.codegraph.census import Rule, project_state, take_census, without_test_data
from pgai_agent_kanban.codegraph.extractors.plugins import PluginFailure, failures_from_json
from pgai_agent_kanban.codegraph.model import (
    Census,
    Edge,
    EdgeKind,
    FileRecord,
    GraphState,
    Node,
    NodeKind,
    StateVerdict,
)
from pgai_agent_kanban.codegraph.store import GraphStore, StoreSchemaError

__all__ = [
    "DEFAULT_DEPTH",
    "MENTION_LIMIT",
    "QUESTIONS",
    "Outcome",
    "Question",
    "ask",
    "callees",
    "callers",
    "file",
    "recorded_status",
    "status",
    "tests_for",
    "where",
]


class Outcome(enum.StrEnum):
    """How a result reads; see the module docstring."""

    ANSWERED = "answered"
    NOT_INDEXED = "not_indexed"
    UNAVAILABLE = "unavailable"
    NOT_BUILT = "not_built"


class Question(enum.StrEnum):
    """The questions :func:`ask` answers, by the name a command line or route uses."""

    WHERE = "where"
    CALLERS = "callers"
    CALLEES = "callees"
    FILE = "file"
    TESTS_FOR = "tests-for"
    STATUS = "status"


#: Every question name, in the order a command line lists them.
QUESTIONS = tuple(question.value for question in Question)
#: How many call levels ``callers``, ``callees`` and ``tests-for`` walk by default.
DEFAULT_DEPTH = 1
#: The most mentions a coverage gap lists.
MENTION_LIMIT = 50

# Edges that mean "runs": what callers and callees walk.
_CALL_KINDS = frozenset({EdgeKind.CALLS, EdgeKind.INVOKES, EdgeKind.SOURCES})
# tests-for also follows the extractor's tests edges.
_TEST_KINDS = _CALL_KINDS | {EdgeKind.TESTS}
# A file larger than this is not scanned for mentions.
_MENTION_MAX_BYTES = 4 * 1024 * 1024
_MENTION_TEXT_CHARS = 200
_SUGGESTION_LIMIT = 5


# -- the graph a question reads ------------------------------------------------


@dataclasses.dataclass
class _Graph:
    """One root's graph as a question sees it: where it lives, its census, its state, and the store when built.

    ``store`` is ``None`` when no readable graph exists; ``unreadable`` then says why
    when a graph file exists but could not be opened.
    """

    location: builder.CacheLocation
    census: Census
    verdict: StateVerdict
    store: GraphStore | None = None
    unreadable: str = ""
    plugin_failures: tuple[PluginFailure, ...] = ()
    _files: dict[str, FileRecord] | None = None
    _nodes: dict[str, list[Node]] = dataclasses.field(default_factory=dict)
    _unread_directories: tuple[reading_gaps.UnreadDirectory, ...] | None = None

    @property
    def files(self) -> dict[str, FileRecord]:
        """Every file record of the graph, by path; empty when there is no graph."""
        if self._files is None:
            self._files = {record.path: record for record in self.store.files()} if self.store else {}
        return self._files

    def uncovered(self) -> list[FileRecord]:
        """The graph's file records no extractor read, by path, less the test data the census leaves out."""
        kept, _test_data = without_test_data(self.files.values())
        return [record for record in kept if not record.covered]

    @property
    def unread_directories(self) -> tuple[reading_gaps.UnreadDirectory, ...]:
        """The submodules and nested repositories the graph's build did not enter; none without a graph."""
        if self._unread_directories is None:
            self._unread_directories = reading_gaps.read_unread_directories(self.store) if self.store else ()
        return self._unread_directories

    def partly_read(self) -> dict[str, tuple[tuple[int, int], ...]]:
        """Each file read with error regions, with the regions' line spans; empty without a graph."""
        return reading_gaps.read_partly_read(self.store) if self.store is not None else {}

    def confidence(self, path: str) -> str:
        """The confidence text of *path*; ``unparsed`` for a path the graph does not hold."""
        record = self.files.get(path)
        return str(record.confidence) if record is not None else "unparsed"

    def language(self, path: str) -> str:
        record = self.files.get(path)
        return record.language if record is not None else ""

    def is_test_file(self, path: str) -> bool:
        record = self.files.get(path)
        return record is not None and record.is_test

    def is_test(self, node: Node) -> bool:
        """Whether *node* is a test: a ``test`` node, or any node in a test file (a test script, say)."""
        return node.kind is NodeKind.TEST or self.is_test_file(node.file)

    def nodes_named(self, qualified: str) -> list[Node]:
        """The nodes whose qualified name is exactly *qualified*."""
        if qualified not in self._nodes:
            assert self.store is not None
            self._nodes[qualified] = [n for n in self.store.find_nodes(qualified) if n.qualified_name == qualified]
        return self._nodes[qualified]

    def close(self) -> None:
        if self.store is not None:
            self.store.close()


def _open_store(path: pathlib.Path) -> tuple[GraphStore | None, str]:
    """The store at *path* and ``""``, or ``None`` and why it could not be read; never creates a file."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return None, ""
        return GraphStore(path), ""
    except (StoreSchemaError, sqlite3.Error, OSError) as exc:
        return None, str(exc)


def _stored_census(store: GraphStore) -> Census:
    """The census the builder recorded; taken again from the file records when it is missing or unreadable."""
    try:
        data = json.loads(store.get_meta(builder.META_CENSUS) or "null")
    except ValueError:
        data = None
    if isinstance(data, dict):
        return Census.from_dict(data)
    tests = sum(1 for node in store.nodes() if node.kind is NodeKind.TEST)
    return take_census(store.files(), commit=store.get_meta(builder.META_COMMIT) or "", test_functions=tests)


def _open(project: str, root: str | os.PathLike[str] | None, kanban_root: str | os.PathLike[str] | None) -> _Graph:
    """The graph of *project*'s *root*, with the state its census and the current settings give it."""
    location = builder.locate(project, root, kanban_root=kanban_root)
    store, unreadable = _open_store(location.graph_path)
    if store is None:
        # As the last build left the root: a plugin whose failed extraction ruled the graph out keeps its
        # files uncovered and its failure reported, and files no extractor could read (a grammar that would
        # not load) stay uncovered with the reason, until a build tries them again.
        assessment = builder.assess(project, location.root, kanban_root=location.kanban_root, last_build=True)
        return _Graph(
            location,
            assessment.census,
            assessment.verdict,
            unreadable=unreadable,
            plugin_failures=assessment.plugin_failures,
            _unread_directories=assessment.listing.directories,
        )
    census = _stored_census(store)
    verdict = project_state(census, location.kanban_root, location.project_root)
    return _Graph(location, census, verdict, store=store, plugin_failures=_stored_plugin_failures(store))


def _stored_cold_build_seconds(store: GraphStore) -> float | None:
    """The seconds the graph's last cold build took, as the builder recorded them; None when unset or unreadable."""
    raw = (store.get_meta(builder.META_COLD_BUILD_SECONDS) or "").strip()
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _stored_plugin_failures(store: GraphStore) -> tuple[PluginFailure, ...]:
    """The plugin failures the last build recorded; none when unset or unreadable."""
    try:
        return failures_from_json(json.loads(store.get_meta(builder.META_PLUGIN_FAILURES) or "null"))
    except ValueError:
        return ()


# -- coverage and sizes --------------------------------------------------------


def _pct(covered: int, total: int) -> float:
    """*covered* as a percentage of *total*, rounded down to one decimal so a gap never reads as 100."""
    if total == 0:
        return 100.0
    return (1000 * covered // total) / 10


def _pct_text(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0") + "%"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _coverage(census: Census) -> dict[str, Any]:
    """The coverage block every result carries, with its one-line summary."""
    languages = [
        {
            "language": entry.language,
            "files": entry.total,
            "indexed": entry.covered,
            "not_indexed": entry.uncovered,
            "pct": _pct(entry.covered, entry.total),
            "mode": entry.extractor,
            "reason": entry.reason,
        }
        for entry in census.coverage
    ]
    not_indexed = census.total_files - census.covered_files
    if languages:
        line = "coverage: " + " ".join(f"{item['language']} {_pct_text(item['pct'])}" for item in languages)
    else:
        line = "coverage: no source files"
    if not_indexed:
        line += f" ({_plural(not_indexed, 'file')} not indexed)"
    return {
        "files_seen": census.total_files,
        "files_indexed": census.covered_files,
        "files_not_indexed": not_indexed,
        "files_test_data": census.test_data_files,
        "pct": _pct(census.covered_files, census.total_files),
        "languages": languages,
        "bash_mode": census.bash_mode,
        "line": line,
    }


def _sizes(census: Census) -> dict[str, Any]:
    """The size census: per language files, lines and code lines; test files, lines and ``test`` nodes."""
    return {
        "languages": [
            {"language": size.language, "files": size.files, "lines": size.lines, "code_lines": size.code_lines}
            for size in census.sizes
        ],
        "tests": {"files": census.tests.files, "lines": census.tests.lines, "functions": census.tests.functions},
    }


def _not_built_reason(graph: _Graph) -> tuple[str, str]:
    """Why a root with no readable graph cannot answer, and the command that builds one.

    The command names the installed verb under the kanban root (:func:`~.builder.verb_command`), so it runs
    as printed from any directory.
    """
    location = graph.location
    remedy = (
        f"{builder.verb_command(location.kanban_root)} --project {shlex.quote(location.project)}"
        f" --root {shlex.quote(str(location.root))} refresh"
    )
    if graph.unreadable:
        return f"the code graph of {location.root} cannot be read ({graph.unreadable}); build it again", remedy
    return f"no code graph has been built for {location.root}", remedy


def _envelope(
    question: Question, graph: _Graph, subject: str, depth: int | None, outcome: Outcome, reason: str, remedy: str = ""
) -> dict[str, Any]:
    """The fields every result carries, in the order they are written."""
    return {
        "question": question.value,
        "subject": subject,
        "depth": depth,
        "project": graph.location.project,
        "root": str(graph.location.root),
        "outcome": outcome.value,
        "reason": reason,
        "remedy": remedy,
        "state": graph.verdict.state.value,
        "state_reason": graph.verdict.reason,
        "rule": graph.verdict.rule,
        "coverage": _coverage(graph.census),
        "sizes": _sizes(graph.census),
    }


# -- hits ----------------------------------------------------------------------


def _hit(graph: _Graph, node: Node, file_path: str | None = None, line: int | None = None) -> dict[str, Any]:
    """*node* as a hit, at *file_path*:*line* (default: where the node is defined)."""
    path = node.file if file_path is None else file_path
    return {
        "kind": node.kind.value,
        "name": node.name,
        "qualified_name": node.qualified_name,
        "file": path,
        "line": node.line_start if line is None else line,
        "line_end": node.line_end,
        "language": node.language or graph.language(path),
        "confidence": graph.confidence(path),
    }


def _edge_hit(graph: _Graph, node: Node, edge: Edge, depth: int, via: str, *, at_site: bool) -> dict[str, Any]:
    """*node*, reached over *edge* at *depth*; at the edge's call site when *at_site*, else at its definition."""
    hit = _hit(graph, node, edge.file, edge.line) if at_site else _hit(graph, node)
    hit.update(depth=depth, relation=edge.kind.value, resolved=edge.resolved, via=via)
    return hit


def _stand_in(name: str, kind: NodeKind, edge: Edge, language: str) -> Node:
    """A node for an edge end the graph holds no node for (an unresolved path, say)."""
    return Node(kind, name, name, edge.file, edge.line, edge.line, language)


def _source_node(graph: _Graph, edge: Edge) -> Node:
    """The node an edge starts from: the definition in the edge's own file."""
    candidates = graph.nodes_named(edge.source)
    for node in candidates:
        if node.file == edge.file:
            return node
    if candidates:
        return candidates[0]
    return _stand_in(edge.source, NodeKind.FILE, edge, graph.language(edge.file))


def _target_nodes(graph: _Graph, edge: Edge) -> tuple[list[Node], bool]:
    """The nodes an edge ends at, and whether each is a definition (else the hit sits at the call site)."""
    candidates = graph.nodes_named(edge.target)
    definitions = [node for node in candidates if node.kind is not NodeKind.EXTERNAL]
    if edge.resolved and definitions:
        return definitions, True
    local = [node for node in candidates if node.kind is NodeKind.EXTERNAL and node.file == edge.file]
    if local:
        return local[:1], False
    return [_stand_in(edge.target, NodeKind.EXTERNAL, edge, graph.language(edge.file))], False


def _incoming(graph: _Graph, node: Node, kinds: frozenset[EdgeKind]) -> list[Edge]:
    """The edges of *kinds* into *node*: resolved ones, plus bare-name references in a file of its language."""
    assert graph.store is not None
    edges = [edge for edge in graph.store.edges_to(node.qualified_name) if edge.kind in kinds]
    if node.kind is not NodeKind.EXTERNAL and node.name != node.qualified_name:
        language = node.language or graph.language(node.file)
        edges += [
            edge
            for edge in graph.store.edges_to(node.name)
            if edge.kind in kinds and not edge.resolved and graph.language(edge.file) == language
        ]
    return edges


def _walk(
    graph: _Graph,
    starts: Sequence[Node],
    depth: int,
    *,
    upward: bool,
    kinds: frozenset[EdgeKind],
    keep: Callable[[Node, Edge], bool] | None = None,
) -> list[dict[str, Any]]:
    """Hits *depth* levels up (callers) or down (callees) from *starts*, breadth first.

    Each reference is one hit however many starts it reaches (a bare-name call
    matches every definition of that name), and a call recorded again as a
    ``tests`` edge is one hit whose relation is ``tests``. ``via`` is the end
    of the edge the walk came from, as the edge names it. Every node reached
    is walked from on the next level, whether *keep* lists it or not; an
    ``external`` node is a leaf, and no node is walked from twice.
    """
    assert graph.store is not None
    walked = {node.qualified_name for node in starts}
    frontier = list(starts)
    hits: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, str, str, int], dict[str, Any] | None] = {}
    for level in range(1, depth + 1):
        following: list[Node] = []
        for node in frontier:
            for edge, others, at_site in _steps(graph, node, upward=upward, kinds=kinds):
                for other in others:
                    key = (other.qualified_name, edge.source, edge.target, edge.file, edge.line)
                    if key in seen:
                        if seen[key] is not None and edge.kind is EdgeKind.TESTS:
                            seen[key]["relation"] = edge.kind.value
                        continue
                    if other.qualified_name not in walked and other.kind is not NodeKind.EXTERNAL:
                        walked.add(other.qualified_name)
                        following.append(other)
                    seen[key] = None
                    if keep is None or keep(other, edge):
                        via = edge.target if upward else edge.source
                        seen[key] = _edge_hit(graph, other, edge, level, via, at_site=at_site)
                        hits.append(seen[key])
        frontier = following
        if not frontier:
            break
    hits.sort(key=lambda hit: (hit["depth"], hit["file"], hit["line"], hit["qualified_name"], hit["via"]))
    return hits


def _steps(
    graph: _Graph, node: Node, *, upward: bool, kinds: frozenset[EdgeKind]
) -> list[tuple[Edge, list[Node], bool]]:
    """One level from *node*: each edge of *kinds*, the nodes at its far end, and whether the hit is the call site."""
    assert graph.store is not None
    if upward:
        return [(edge, [_source_node(graph, edge)], True) for edge in _incoming(graph, node, kinds)]
    steps = []
    for edge in graph.store.edges_from(node.qualified_name):
        if edge.kind in kinds:
            targets, defined = _target_nodes(graph, edge)
            steps.append((edge, targets, not defined))
    return steps


# -- coverage gaps -------------------------------------------------------------


def _mentions(
    root: pathlib.Path,
    records: Iterable[FileRecord],
    names: Iterable[str],
    within: Mapping[str, Sequence[tuple[int, int]]] | None = None,
) -> tuple[list[dict], bool]:
    """Lines of *records* where a name in *names* appears as a whole word, up to :data:`MENTION_LIMIT`.

    With *within*, only the lines inside a file's own spans there are read.
    """
    words = sorted({name for name in names if name.strip()}, key=len, reverse=True)
    if not words:
        return [], False
    pattern = re.compile(r"(?<![\w])(?:" + "|".join(re.escape(word) for word in words) + r")(?![\w])")
    found: list[dict[str, Any]] = []
    for record in sorted(records, key=lambda item: item.path):
        path = root / record.path
        try:
            if path.stat().st_size > _MENTION_MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        spans = within.get(record.path, ()) if within is not None else None
        for number, line in enumerate(text.splitlines(), start=1):
            if spans is not None and not any(first <= number <= last for first, last in spans):
                continue
            if pattern.search(line):
                if len(found) == MENTION_LIMIT:
                    return found, True
                found.append(
                    {
                        "file": record.path,
                        "language": record.language,
                        "line": number,
                        "text": line.strip()[:_MENTION_TEXT_CHARS],
                    }
                )
    return found, False


def _gap(graph: _Graph, names: Iterable[str] = ()) -> dict[str, Any]:
    """What the graph does not read: the files it does not index, the lines of partly read files where *names*
    appear, and the directories it never entered; see "Coverage gaps" in the module docstring."""
    names = list(names)
    root = graph.location.root
    uncovered = graph.uncovered()
    per_language = collections.Counter(record.language for record in uncovered)
    mentions, truncated = _mentions(root, uncovered, names) if uncovered else ([], False)
    partly = graph.partly_read() if names else {}
    partly_records = [graph.files[path] for path in sorted(partly) if path in graph.files]
    partly_mentions, partly_truncated = (
        _mentions(root, partly_records, names, within=partly) if partly_records else ([], False)
    )
    return {
        "files_not_indexed": len(uncovered),
        "languages": [{"language": language, "files": count} for language, count in sorted(per_language.items())],
        "mentions": mentions,
        "mentions_truncated": truncated,
        "files_partly_read": len({item["file"] for item in partly_mentions}),
        "partly_read_mentions": partly_mentions,
        "partly_read_mentions_truncated": partly_truncated,
        "directories_not_read": [directory.to_dict() for directory in graph.unread_directories],
    }


def _gap_open(gap: dict[str, Any]) -> bool:
    """Whether anything in *gap* could change the answer: a file not indexed, a mention on a partly read file's
    unread lines, or a directory not read."""
    return bool(gap["files_not_indexed"] or gap.get("files_partly_read") or gap.get("directories_not_read"))


def _places(mentions: Sequence[dict[str, Any]]) -> str:
    """``a.sh:8, b.sh:3, c.sh:9 and 2 more``: where the first three *mentions* are."""
    places = ", ".join(f"{item['file']}:{item['line']}" for item in mentions[:3])
    more = len(mentions) - 3
    return places + (f" and {more} more" if more > 0 else "")


def _gap_clause(gap: dict[str, Any], could: str) -> str:
    """``; 1 file is not indexed (ruby) and could <could>: the name appears at tools/x.rb:8``, then the same for
    partly read files and directories not read; ``""`` when *gap* is closed."""
    clause = ""
    count = gap["files_not_indexed"]
    if count:
        languages = ", ".join(item["language"] for item in gap["languages"])
        verb = "is" if count == 1 else "are"
        clause += f"; {_plural(count, 'file')} {verb} not indexed ({languages}) and could {could}"
        if gap["mentions"]:
            clause += f": the name appears at {_places(gap['mentions'])}"
    partly = gap.get("files_partly_read", 0)
    if partly:
        verb = "is" if partly == 1 else "are"
        clause += (
            f"; {_plural(partly, 'file')} {verb} partly read and could {could}: the name appears where the parser "
            f"could not read with certainty, at {_places(gap['partly_read_mentions'])}"
        )
    directories = gap.get("directories_not_read") or []
    if directories:
        named = "; ".join(f"{item['path']}, a {item['kind']}" for item in directories)
        what = "1 directory is" if len(directories) == 1 else f"{len(directories)} directories are"
        clause += f"; {what} not read ({named}) and could {could}"
    return clause


def _names(nodes: Iterable[Node], subject: str) -> set[str]:
    """The words a subject is written as in source.

    Each matched node's name; with no node, the subject after any ``::`` or
    ``/`` qualifier, plus its last dotted part unless that is three characters
    or fewer (a file extension, or too short a word to mean anything).
    """
    names = {node.name for node in nodes}
    if names:
        return names
    tail = subject.rsplit("::", 1)[-1].rsplit("/", 1)[-1]
    last = tail.rsplit(".", 1)[-1]
    return {tail, last} if len(last) > 3 else {tail}


# -- the questions -------------------------------------------------------------


def _check_subject(subject: str, what: str) -> str:
    text = (subject or "").strip()
    if not text:
        raise ValueError(f"the {what} to ask about is blank; name one, for example 'main'")
    return text


def _check_depth(depth: int | str) -> int:
    """*depth* as a whole number of at least 1; a digit string is accepted."""
    if isinstance(depth, bool):
        raise ValueError(f"depth must be a whole number of at least 1, got {depth!r}")
    try:
        value = int(str(depth).strip()) if isinstance(depth, str) else int(depth)
    except (TypeError, ValueError):
        raise ValueError(f"depth must be a whole number of at least 1, got {depth!r}") from None
    if value < 1 or (not isinstance(depth, str) and value != depth):
        raise ValueError(f"depth must be a whole number of at least 1, got {depth!r}")
    return value


def _unanswerable(question: Question, graph: _Graph, subject: str, depth: int | None) -> dict[str, Any] | None:
    """The result for a graph that cannot answer (unavailable or not built), else ``None``."""
    if graph.verdict.state is GraphState.UNAVAILABLE:
        outcome, reason, remedy = Outcome.UNAVAILABLE, graph.verdict.reason, ""
    elif graph.store is None:
        outcome = Outcome.NOT_BUILT
        reason, remedy = _not_built_reason(graph)
    else:
        return None
    result = _envelope(question, graph, subject, depth, outcome, reason, remedy)
    result.update(matches=[], hits=[], complete=False, gap=_gap(graph), suggestions=[])
    if question is Question.FILE:
        result["file"] = None
    return result


def _suggestions(graph: _Graph, symbol: str) -> list[str]:
    """Qualified names of definitions whose name contains *symbol*, best first."""
    assert graph.store is not None
    found: list[str] = []
    for node in graph.store.search_symbols(symbol, limit=_SUGGESTION_LIMIT * 4):
        if node.kind is not NodeKind.EXTERNAL and node.qualified_name not in found:
            found.append(node.qualified_name)
    return found[:_SUGGESTION_LIMIT]


def _subjects(graph: _Graph, symbol: str) -> tuple[list[Node], list[Node]]:
    """The definitions *symbol* names, and the external names it matches (one node per qualified name)."""
    assert graph.store is not None
    nodes = graph.store.find_nodes(symbol)
    definitions = [node for node in nodes if node.kind is not NodeKind.EXTERNAL]
    references: dict[str, Node] = {}
    for node in nodes:
        if node.kind is NodeKind.EXTERNAL:
            references.setdefault(node.qualified_name, node)
    return definitions, list(references.values())


def _undefined_reason(graph: _Graph, symbol: str, references: Sequence[Node]) -> str:
    """Why *symbol* is not indexed, from the graph alone: no indexed file defines it, though some may name it."""
    if references:
        assert graph.store is not None
        files = {edge.file for node in references for edge in graph.store.edges_to(node.qualified_name)}
        return f"{symbol} is referenced in {_plural(len(files), 'indexed file')} but defined in none"
    return f"{symbol} is not defined in any indexed file"


def _not_indexed(
    question: Question,
    graph: _Graph,
    symbol: str,
    depth: int | None,
    references: Sequence[Node],
    hits: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """The result for a symbol no indexed file defines; *hits* are the call sites the graph knows of it."""
    gap = _gap(graph, _names(references, symbol))
    reason = _undefined_reason(graph, symbol, references) + _gap_clause(gap, "define it")
    result = _envelope(question, graph, symbol, depth, Outcome.NOT_INDEXED, reason)
    result.update(
        matches=[_hit(graph, node) for node in references],
        hits=list(hits),
        complete=not _gap_open(gap),
        gap=gap,
        suggestions=_suggestions(graph, symbol),
    )
    return result


def _answer(
    question: Question,
    graph: _Graph,
    subject: str,
    depth: int | None,
    matches: Sequence[Node],
    hits: list[dict[str, Any]],
    *,
    noun: str,
    none_reason: str,
    could: str,
    gap_matters: bool,
) -> dict[str, Any]:
    """An ``answered`` result: *hits* found for *matches*, with the coverage gap where it could add hits."""
    gap = _gap(graph, _names(matches, subject) if gap_matters else ())
    reason = f"{_plural(len(hits), noun)} of {subject}" if hits else none_reason
    if gap_matters:
        reason += _gap_clause(gap, could)
    result = _envelope(question, graph, subject, depth, Outcome.ANSWERED, reason)
    result.update(
        matches=[_hit(graph, node) for node in matches],
        hits=hits,
        complete=not (gap_matters and _gap_open(gap)),
        gap=gap,
        suggestions=[],
    )
    return result


def _with_graph(
    question: Question,
    project: str,
    subject: str,
    depth: int | None,
    root: str | os.PathLike[str] | None,
    kanban_root: str | os.PathLike[str] | None,
    answer: Callable[[_Graph], dict[str, Any]],
) -> dict[str, Any]:
    """Open the graph, answer with *answer* when it can answer, and close it."""
    graph = _open(project, root, kanban_root)
    try:
        return _unanswerable(question, graph, subject, depth) or answer(graph)
    finally:
        graph.close()


def where(
    project: str,
    symbol: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Where *symbol* is defined: one hit per definition, at its first line."""
    symbol = _check_subject(symbol, "symbol")

    def answer(graph: _Graph) -> dict[str, Any]:
        definitions, references = _subjects(graph, symbol)
        if not definitions:
            return _not_indexed(Question.WHERE, graph, symbol, None, references)
        hits = [_hit(graph, node) for node in definitions]
        hits.sort(key=lambda hit: (hit["file"], hit["line"], hit["qualified_name"]))
        return _answer(
            Question.WHERE,
            graph,
            symbol,
            None,
            definitions,
            hits,
            noun="definition",
            none_reason="",
            could="define it too",
            gap_matters=True,
        )

    return _with_graph(Question.WHERE, project, symbol, None, root, kanban_root, answer)


def callers(
    project: str,
    symbol: str,
    *,
    depth: int | str = DEFAULT_DEPTH,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """What calls, sources or invokes *symbol*, walking *depth* levels up; each hit at its call site."""
    symbol = _check_subject(symbol, "symbol")
    levels = _check_depth(depth)

    def answer(graph: _Graph) -> dict[str, Any]:
        definitions, references = _subjects(graph, symbol)
        hits = _walk(graph, definitions or references, levels, upward=True, kinds=_CALL_KINDS)
        if not definitions:
            return _not_indexed(Question.CALLERS, graph, symbol, levels, references, hits)
        return _answer(
            Question.CALLERS,
            graph,
            symbol,
            levels,
            definitions,
            hits,
            noun="caller",
            none_reason=f"no indexed file calls {symbol}",
            could="call it",
            gap_matters=True,
        )

    return _with_graph(Question.CALLERS, project, symbol, levels, root, kanban_root, answer)


def callees(
    project: str,
    symbol: str,
    *,
    depth: int | str = DEFAULT_DEPTH,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """What *symbol* calls, sources or invokes, walking *depth* levels down; each hit at its definition."""
    symbol = _check_subject(symbol, "symbol")
    levels = _check_depth(depth)

    def answer(graph: _Graph) -> dict[str, Any]:
        definitions, references = _subjects(graph, symbol)
        if not definitions:
            return _not_indexed(Question.CALLEES, graph, symbol, levels, references)
        hits = _walk(graph, definitions, levels, upward=False, kinds=_CALL_KINDS)
        return _answer(
            Question.CALLEES,
            graph,
            symbol,
            levels,
            definitions,
            hits,
            noun="callee",
            none_reason=f"{symbol} calls nothing",
            could="",
            gap_matters=False,
        )

    return _with_graph(Question.CALLEES, project, symbol, levels, root, kanban_root, answer)


def tests_for(
    project: str,
    symbol: str,
    *,
    depth: int | str = DEFAULT_DEPTH,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The tests that reach *symbol* within *depth* call levels, each at the line that reaches it.

    A test is a ``test`` node, or any node in a test file (a test script, say).
    Depth 1 lists the tests that call or name *symbol* directly; each further
    level adds the tests of its non-test callers.
    """
    symbol = _check_subject(symbol, "symbol")
    levels = _check_depth(depth)

    def answer(graph: _Graph) -> dict[str, Any]:
        definitions, references = _subjects(graph, symbol)
        hits = _walk(
            graph,
            definitions or references,
            levels,
            upward=True,
            kinds=_TEST_KINDS,
            keep=lambda node, _edge: graph.is_test(node),
        )
        if not definitions:
            return _not_indexed(Question.TESTS_FOR, graph, symbol, levels, references, hits)
        return _answer(
            Question.TESTS_FOR,
            graph,
            symbol,
            levels,
            definitions,
            hits,
            noun="test",
            none_reason=f"no indexed test reaches {symbol}",
            could="test it",
            gap_matters=True,
        )

    return _with_graph(Question.TESTS_FOR, project, symbol, levels, root, kanban_root, answer)


def _relative_path(root: pathlib.Path, path: str) -> str | None:
    """*path* relative to *root* with ``/`` separators, or ``None`` when it points outside the root."""
    text = path.strip().replace("\\", "/")
    candidate = pathlib.PurePosixPath(text)
    if candidate.is_absolute():
        try:
            text = pathlib.Path(text).resolve().relative_to(root).as_posix()
        except ValueError:
            return None
    normal = posixpath.normpath(text)
    if normal == ".." or normal.startswith("../") or normal == ".":
        return None
    return normal


def file(
    project: str,
    path: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The definitions in the file at *path* (relative to the root, or absolute inside it), by line.

    The result's ``file`` is the file's record (``path``, ``language``,
    ``lines``, ``code_lines``, ``is_test``, ``extractor``, ``confidence``); a
    file no extractor reads answers ``not_indexed`` with its record.
    """
    path = _check_subject(path, "file")

    def answer(graph: _Graph) -> dict[str, Any]:
        assert graph.store is not None
        relative = _relative_path(graph.location.root, path)
        record = graph.files.get(relative) if relative is not None else None
        if record is None or not record.covered:
            return _file_not_indexed(graph, path, relative, record)
        nodes = [node for node in graph.store.nodes(relative) if node.kind is not NodeKind.EXTERNAL]
        hits = [_hit(graph, node) for node in nodes]
        result = _answer(
            Question.FILE,
            graph,
            path,
            None,
            (),
            hits,
            noun="definition",
            none_reason=f"{relative} defines nothing",
            could="",
            gap_matters=False,
        )
        result["reason"] = f"{_plural(len(hits), 'definition')} in {relative}" if hits else result["reason"]
        result["file"] = record.to_dict()
        return result

    return _with_graph(Question.FILE, project, path, None, root, kanban_root, answer)


def _unread_file_reason(graph: _Graph, path: str, relative: str | None, record: FileRecord | None) -> str:
    """Why the graph does not read the file at *path*: unread by its extractor, uncovered, not source, or not
    under the root.

    A file the last build recorded as one its extractor could not read (:func:`~.builder.read_unread`) says
    why, the parser's message included. The file's contents are never read; only whether it exists under the
    root is checked.
    """
    root = graph.location.root
    if relative is None:
        return f"{path} is not under the checkout root {root}"
    if record is not None and graph.store is not None:
        for entry in builder.read_unread(graph.store):
            if relative in entry.paths:
                return f"{relative} was not read: {entry.reason}; it is not indexed"
    if record is not None:
        coverage = graph.census.coverage_for(record.language)
        why = f" ({coverage.reason})" if coverage is not None and coverage.reason else ""
        return f"{relative} is {record.language}, which no extractor reads{why}; it is not indexed"
    if (root / relative).is_file():
        return (
            f"{relative} is not in the graph: it is not a source file the graph reads, "
            "or it was added after the last build (a refresh indexes new files)"
        )
    return f"{relative} is not a file under {root}"


def _file_not_indexed(graph: _Graph, path: str, relative: str | None, record: FileRecord | None) -> dict[str, Any]:
    """The result for a file the graph does not read: uncovered, not source, or not under the root."""
    reason = _unread_file_reason(graph, path, relative, record)
    result = _envelope(Question.FILE, graph, path, None, Outcome.NOT_INDEXED, reason)
    result.update(
        matches=[],
        hits=[],
        complete=False,
        gap=_gap(graph),
        suggestions=[],
        file=record.to_dict() if record is not None else None,
    )
    return result


def status(
    project: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The state of the root's graph and its reason, its figures, and when it was last built or refreshed.

    ``outcome`` is ``unavailable`` when the graph is not offered (the figures
    are then the census of the root as it is now), ``not_built`` when no
    readable graph exists yet, else ``answered``.
    """
    graph = _open(project, root, kanban_root)
    try:
        return _status_result(graph)
    finally:
        graph.close()


def _status_result(graph: _Graph) -> dict[str, Any]:
    """The :func:`status` result for *graph*."""
    remedy = ""
    if graph.verdict.state is GraphState.UNAVAILABLE:
        outcome, reason = Outcome.UNAVAILABLE, graph.verdict.reason
    elif graph.store is None:
        outcome = Outcome.NOT_BUILT
        reason, remedy = _not_built_reason(graph)
    else:
        outcome, reason = Outcome.ANSWERED, graph.verdict.reason
    result = _envelope(Question.STATUS, graph, "", None, outcome, reason, remedy)
    store = graph.store
    counts = store.counts() if store is not None else {"nodes": 0, "edges": 0}
    result.update(
        built=store is not None,
        graph=str(graph.location.graph_path) if store is not None else "",
        commit=(store.get_meta(builder.META_COMMIT) if store else graph.census.commit) or "",
        built_at=(store.get_meta(builder.META_BUILT_AT) if store else "") or "",
        updated_at=(store.get_meta(builder.META_UPDATED_AT) if store else "") or "",
    )
    cold_seconds = _stored_cold_build_seconds(store) if store is not None else None
    if cold_seconds is not None:
        result["cold_build_seconds"] = cold_seconds
    result.update(
        files={"indexed": graph.census.covered_files, "seen": graph.census.total_files},
        unread_directories=[directory.to_dict() for directory in graph.unread_directories],
        files_partly_read=len(graph.partly_read()),
        nodes=counts["nodes"],
        edges=counts["edges"],
        plugin_failures=[failure.to_dict() for failure in graph.plugin_failures],
        health=_recorded_health(graph.location),
        docs=_docs_status(graph, outcome, reason),
    )
    return result


#: The docs states a status result reports, as :mod:`.builder` records them.
_DOCS_STATES = frozenset({builder.DOCS_INDEXED, builder.DOCS_OFF, builder.DOCS_NOT_INDEXED})


def _docs_status(graph: _Graph, outcome: Outcome, reason: str) -> dict[str, Any]:
    """The ``docs`` object of a status result: what the graph's last doc pass recorded, its counts the doc tables'.

    A graph that is not offered, or a root with no readable graph, reads ``not indexed`` with the reason; so
    does a graph whose last build recorded no docs state, or one this module does not know.
    """
    store = graph.store
    if outcome is Outcome.UNAVAILABLE:
        docs = builder.DocsState(builder.DOCS_NOT_INDEXED, "the code graph is unavailable")
    elif store is None:
        docs = builder.DocsState(builder.DOCS_NOT_INDEXED, reason)
    else:
        recorded = builder.read_docs_state(store)
        if recorded is None:
            docs = builder.DocsState(builder.DOCS_NOT_INDEXED, "the last build recorded no docs state; a refresh does")
        elif recorded.state not in _DOCS_STATES:
            docs = builder.DocsState(builder.DOCS_NOT_INDEXED, f"the last build recorded docs state {recorded.state!r}")
        elif recorded.state == builder.DOCS_INDEXED:
            counts = store.doc_counts()
            docs = dataclasses.replace(
                recorded,
                files=counts["doc_files"],
                mentions=counts["doc_mentions"],
                unresolved=counts["doc_unresolved"],
            )
        else:
            docs = recorded
    return docs.to_dict()


def _recorded_health(location: builder.CacheLocation) -> dict[str, Any]:
    """The project's last health record as stored, or ``{"verdict": "not checked"}``; never probes or repairs."""
    # Imported here because the health module imports this one to run its probes.
    from pgai_agent_kanban.codegraph import health

    return health.recorded_health(location.project, kanban_root=location.kanban_root)


# The rules a project's [codegraph] settings decide on their own, whatever the census.
_SETTINGS_RULES = frozenset({Rule.CONFIG_INVALID, Rule.DISABLED})


def recorded_status(
    project: str,
    *,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """:func:`status`'s result read from the cache alone: never lists or walks the root, never runs git.

    See "Recorded status" in the module docstring for what a root with no
    graph answers; the result adds ``census_source``. Arguments and refusals
    as :func:`status`.
    """
    location = builder.locate(project, root, kanban_root=kanban_root)
    store, unreadable = _open_store(location.graph_path)
    recorded: builder.RecordedVerdict | None = None
    if store is not None:
        census = _stored_census(store)
        verdict = project_state(census, location.kanban_root, location.project_root)
        graph = _Graph(location, census, verdict, store, plugin_failures=_stored_plugin_failures(store))
        source = "graph"
    else:
        recorded = builder.read_verdict(location)
        census = recorded.census if recorded is not None else Census(commit="")
        verdict = project_state(census, location.kanban_root, location.project_root)
        if recorded is None and verdict.rule not in _SETTINGS_RULES:
            # No census is known, so only the settings can decide; the empty census's own verdict says nothing.
            verdict = StateVerdict(verdict.state, f"no build of {location.root} has recorded a census", "")
        failures = recorded.plugin_failures if recorded is not None else ()
        graph = _Graph(location, census, verdict, unreadable=unreadable, plugin_failures=failures)
        source = "last_build" if recorded is not None else "none"
    try:
        result = _status_result(graph)
    finally:
        graph.close()
    result["census_source"] = source
    if recorded is not None:
        result["updated_at"] = recorded.recorded_at
    return result


_ANSWERS: dict[Question, Callable[..., dict[str, Any]]] = {
    Question.WHERE: where,
    Question.CALLERS: callers,
    Question.CALLEES: callees,
    Question.FILE: file,
    Question.TESTS_FOR: tests_for,
}
_DEPTH_QUESTIONS = frozenset({Question.CALLERS, Question.CALLEES, Question.TESTS_FOR})


def ask(
    question: str,
    project: str,
    subject: str = "",
    *,
    depth: int | str = DEFAULT_DEPTH,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Answer the question named *question* (any case; ``tests_for`` reads as ``tests-for``) about *subject*.

    *subject* is the symbol, or for ``file`` the path; ``status`` ignores it.
    *depth* applies to ``callers``, ``callees`` and ``tests-for``.

    Raises:
        ValueError: *question* is not one of :data:`QUESTIONS`, the subject is
            blank, or *depth* is below 1.
    """
    name = (question or "").strip().lower().replace("_", "-")
    if name not in QUESTIONS:
        raise ValueError(f"question {question!r} is not one of: {', '.join(QUESTIONS)}")
    chosen = Question(name)
    if chosen is Question.STATUS:
        return status(project, root=root, kanban_root=kanban_root)
    if chosen in _DEPTH_QUESTIONS:
        return _ANSWERS[chosen](project, subject, depth=depth, root=root, kanban_root=kanban_root)
    return _ANSWERS[chosen](project, subject, root=root, kanban_root=kanban_root)
