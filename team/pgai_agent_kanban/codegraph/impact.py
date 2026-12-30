"""
impact.py — what a change touches: the changed symbols, their callers to a depth, and the tests that cover them.

:func:`impact` takes the files a change touched, each optionally with the
line ranges changed in it, and answers from the root's cached graph with one
JSON-ready dict in the result envelope every :mod:`.query` question uses.
Given no list, it reads the changed files and their changed line ranges from
git in the root, against *base* or the default base (:mod:`.changes`: the
merge base of ``HEAD`` with the project's RC branch, else with its main branch).

Reading, never writing
----------------------
Nothing here builds, refreshes or rebuilds a graph. Git runs only read-only,
and only when no list is given (:mod:`.changes`). The graph is read
through :mod:`.query` (so the state, coverage and refusals are the questions'
own), and the impact set through one recursive query on a read-only SQLite
connection to the same graph file.

Definitions
-----------
Changed symbols  every definition (any node but an ``external`` one, the file's own
                 ``module`` or ``script`` node included) whose line span intersects a
                 changed range; every definition in the file when it is given without
                 ranges (as a file added or deleted since the base is). A file given with
                 an empty range list changes nothing.
Deleted files    a deleted file the graph no longer holds is in the impact set at depth 0
                 too. A reference reaches it when the reference is unresolved and would
                 resolve to the file, or to a name inside it, were the file still in the
                 checkout, by the builder's own rules
                 (:func:`~.builder.module_references`): package roots, the referring
                 file's own directory, plain source folders and re-exports for a Python
                 module, the root-unique file name for a bash ``source`` or invoked path.
Impact set       the changed symbols and deleted files at depth 0, their direct callers at
                 depth 1 and callers of callers up to *depth*, over ``calls``, ``imports``,
                 ``sources`` and ``invokes`` edges, found with one ``WITH RECURSIVE``
                 query. An edge reaches a definition by its qualified name, or by its bare
                 name when the edge is unresolved and written in a file of the
                 definition's language (as :func:`.query.callers` reads them). Each
                 symbol counts once, at the smallest depth that reaches it, so a cycle
                 terminates and lists each member once.
Covering tests   every test (a ``test`` node, or any node in a test file) with a
                 ``tests``, ``calls``, ``sources`` or ``invokes`` edge into the impact set;
                 every test file that imports a changed module (an ``imports`` edge whose
                 target is the module or a name inside it); every test with a reference
                 that reaches a deleted file; every changed test; and, at depth 0, every
                 test file not already listed with an unresolved reference that reaches a
                 name inside a changed Python module by the builder's own rules
                 (:func:`~.builder.module_references`), one hit per file: a constant,
                 which has no node, or a function the change renamed or removed, imported
                 through a package root, a plain source folder or a re-export. A star
                 import of a changed or deleted module counts as providing every name not
                 starting with ``_`` unless the graph holds the module's literal
                 ``__all__``. These references add nothing to the callers and are not
                 walked further.

Result fields
-------------
The common fields of every :mod:`.query` result (``question`` is ``impact``,
``subject`` the changed paths joined by ``", "``, ``depth`` the depth used),
plus:

``changed``        one hit per changed symbol, by file and line, each with ``depth`` 0,
                   ``indexed`` true and ``deleted`` false; a changed file the graph does not
                   index is one hit of kind ``file`` at its path with ``indexed`` false, and
                   ``deleted`` true when the file is deleted.
``callers``        one hit per caller in the impact set that is not a test, by depth, file
                   and line, at its definition, with ``depth``, ``relation`` (the kind of the
                   edge that reached it), ``resolved`` and ``via`` (that edge's target).
``tests``          one hit per covering test, likewise; its ``depth`` is that of the symbol
                   it covers, ``relation`` is ``tests``, ``calls``, ``sources``, ``invokes``,
                   ``imports`` (a test file importing a changed module) or ``changed``.
``changed_files``  per changed file: ``path`` (relative to the root), ``given`` (as
                   passed, or as git names it), ``ranges`` (``[start, end]`` pairs, or
                   ``None`` for the whole file), ``indexed``, ``deleted``, ``language``,
                   ``symbols`` (how many changed) and ``reason`` (why it is not indexed,
                   else empty).
``base``           the base the changed files were read against, ``{"ref", "commit",
                   "source"}`` (:meth:`.changes.Base.to_dict`; ``source`` is ``given``,
                   ``rc_merge_base`` or ``main_merge_base``); ``None`` for a given list.
``complete``       false when any file, changed or not, is not indexed, a name of the impact
                   set appears on a partly read file's unread lines, or a submodule or nested
                   repository is not read: each could call a changed symbol without the graph
                   knowing (:mod:`.query`, "Coverage gaps"). A deleted file calls nothing.
``gap``            :mod:`.query`'s coverage gap, with mentions of the impact set's names.

``outcome`` is ``not_indexed`` only when every changed file is not indexed
(a deleted file is listed, never "not indexed"), else ``answered`` (no
changed files answer with empty lists); ``unavailable`` and ``not_built``
read as for every question. When a changed file is not indexed the coverage
``line`` ends naming it:
``coverage: python 100% ruby 0% (1 file not indexed); changed but not indexed: tools/x.rb``.

Public API
----------
``impact(project, changed=None, *, base=None, depth=DEFAULT_DEPTH, root=None, kanban_root=None) -> dict``
``covering_test_files(result) -> list[str]``  each covering test file once, closest first: the ``--tests-only`` list.
``ChangedFile``, ``Changes`` (the accepted forms of *changed*), ``QUESTION``, ``DEFAULT_DEPTH``

``root`` and ``kanban_root`` are as for every :mod:`.query` question, which
raises :class:`~.builder.BuildRefused` when the project or root is refused.
With *changed* ``None`` the list comes from git against *base*, and
:mod:`.changes`' refusals (a root that is not a git checkout, a base that does
not resolve) raise :class:`~.builder.BuildRefused` too; a given *changed*
replaces the git list, and *base* is then not read.
``ValueError`` is raised for a negative or non-integer depth, a blank path,
or a range that is not whole line numbers from 1 with its end at or after its
start.
"""

from __future__ import annotations

import collections
import dataclasses
import enum
import json
import os
import posixpath
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph import changes as git_changes
from pgai_agent_kanban.codegraph import query
from pgai_agent_kanban.codegraph.model import Edge, EdgeKind, Node, NodeKind

__all__ = ["DEFAULT_DEPTH", "QUESTION", "ChangedFile", "Changes", "impact", "covering_test_files"]

#: How many caller levels :func:`impact` walks by default; 0 lists only the changed symbols and their tests.
DEFAULT_DEPTH = 2


class _Question(enum.StrEnum):
    """The question name an impact result carries, in the form :mod:`.query`'s envelope reads."""

    IMPACT = "impact"


#: The ``question`` field of every impact result.
QUESTION = _Question.IMPACT.value

# Edges the impact set is walked over.
_WALK_KINDS = (EdgeKind.CALLS, EdgeKind.IMPORTS, EdgeKind.SOURCES, EdgeKind.INVOKES)
# Edges by which a test covers a symbol of the impact set (an import alone does not).
_COVER_KINDS = frozenset({EdgeKind.TESTS, EdgeKind.CALLS, EdgeKind.SOURCES, EdgeKind.INVOKES})
# A file's own node: what another file imports or sources.
_FILE_KINDS = frozenset({NodeKind.MODULE, NodeKind.SCRIPT, NodeKind.FILE})
# How a covering test was found, best first when one test is found more than one way.
_RELATION_RANK = {"changed": 0, EdgeKind.TESTS.value: 1}
_NAMED_LIMIT = 3

_KIND_LIST = ", ".join(f"'{kind.value}'" for kind in _WALK_KINDS)
# Every symbol within :depth caller levels of :starts (a JSON list of qualified names), at its smallest depth.
# One recursive SELECT, so SQLite before 3.34 runs it too; UNION drops a (symbol, depth) pair already
# reached, and the depth bound ends a cycle.
_REACH_SQL = f"""
WITH RECURSIVE reach(qualified_name, depth) AS (
    SELECT value, 0 FROM json_each(:starts)
    UNION
    SELECT e.source, r.depth + 1
      FROM reach AS r
      JOIN nodes AS n ON n.qualified_name = r.qualified_name
      JOIN edges AS e ON e.target IN (n.qualified_name, n.name)
     WHERE r.depth < :depth
       AND e.kind IN ({_KIND_LIST})
       AND (e.target = n.qualified_name
            OR (e.resolved = 0 AND n.kind <> '{NodeKind.EXTERNAL.value}' AND n.name <> n.qualified_name
                AND (SELECT f.language FROM files AS f WHERE f.path = e.file) = n.language))
)
SELECT qualified_name, min(depth) AS depth FROM reach GROUP BY qualified_name ORDER BY depth, qualified_name
"""
# The imports of one module or of a name inside it.
_IMPORTS_SQL = f"""
SELECT source, target, kind, line, resolved, file FROM edges
 WHERE kind = '{EdgeKind.IMPORTS.value}' AND (target = :module OR substr(target, 1, length(:prefix)) = :prefix)
 ORDER BY file, line, id
"""


@dataclasses.dataclass(frozen=True)
class ChangedFile:
    """One changed file: *path* (relative to the root, or absolute inside it) and its changed line *ranges*.

    ``ranges`` holds ``(start, end)`` pairs of 1-based inclusive line numbers;
    ``None`` means the whole file changed, and an empty tuple that no line did.
    ``deleted`` marks a file deleted since the base: listed as changed, never as not indexed.
    """

    path: str
    ranges: tuple[tuple[int, int], ...] | None = None
    deleted: bool = False

    def __post_init__(self) -> None:
        path = os.fspath(self.path).strip() if isinstance(self.path, (str, os.PathLike)) else ""
        if not path:
            raise ValueError(f"a changed file's path is blank or not a path, got {self.path!r}; name one, e.g. 'a.py'")
        object.__setattr__(self, "path", path)
        if self.ranges is not None:
            object.__setattr__(self, "ranges", tuple(_line_range(path, item) for item in self.ranges))

    def touches(self, node: Node) -> bool:
        """Whether *node*'s line span intersects a changed range (always, for a whole-file change)."""
        if self.ranges is None:
            return True
        return any(node.line_start <= end and start <= node.line_end for start, end in self.ranges)


#: What :func:`impact` accepts as the changed files: one path or :class:`ChangedFile`, an iterable of paths,
#: :class:`ChangedFile` records or ``(path, ranges)`` pairs, or a mapping of path to ranges (``None``: whole file).
type Changes = (
    str
    | os.PathLike[str]
    | ChangedFile
    | Iterable[str | os.PathLike[str] | ChangedFile | tuple[str, Iterable[Any] | None]]
    | Mapping[str, Iterable[Any] | None]
)


def _line_number(path: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"a changed range in {path} needs whole line numbers from 1, got {value!r}")
    return value


def _line_range(path: str, item: Any) -> tuple[int, int]:
    """*item* — one line number or a ``(start, end)`` pair — as a ``(start, end)`` pair."""
    if isinstance(item, int) and not isinstance(item, bool):
        line = _line_number(path, item)
        return line, line
    try:
        start, end = item
    except (TypeError, ValueError):
        raise ValueError(f"a changed range in {path} is a line or a (start, end) pair, got {item!r}") from None
    start, end = _line_number(path, start), _line_number(path, end)
    if end < start:
        raise ValueError(f"a changed range in {path} ends before it starts: {item!r}; write it as ({end}, {start})")
    return start, end


def _changed_files(changed: Changes) -> list[ChangedFile]:
    """*changed* as one :class:`ChangedFile` per path, in the order first given, ranges of a repeated path merged.

    Accepts a path, a :class:`ChangedFile`, a ``(path, ranges)`` pair, an
    iterable of any of those, or a mapping of path to ranges (``None`` for the
    whole file).
    """
    if isinstance(changed, (str, os.PathLike, ChangedFile)):
        changed = [changed]
    elif isinstance(changed, Mapping):
        changed = list(changed.items())
    merged: dict[str, ChangedFile] = {}
    for item in changed or ():
        if isinstance(item, ChangedFile):
            entry = item
        elif isinstance(item, (str, os.PathLike)):
            entry = ChangedFile(os.fspath(item))
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            path, ranges = item
            entry = ChangedFile(path, None if ranges is None else tuple(ranges))
        else:
            raise ValueError(f"a changed file is a path, a (path, ranges) pair or a ChangedFile, got {item!r}")
        before = merged.get(entry.path)
        if before is not None:
            deleted = before.deleted and entry.deleted
            if before.ranges is not None and entry.ranges is not None:
                entry = ChangedFile(entry.path, before.ranges + entry.ranges, deleted)
            else:
                entry = ChangedFile(entry.path, None, deleted)
        merged[entry.path] = entry
    return list(merged.values())


def _git_changed_files(changes: git_changes.GitChanges) -> list[ChangedFile]:
    """What git reports as changed, as :class:`ChangedFile` records: added and deleted files whole."""
    return [
        ChangedFile(path.path, path.ranges, path.status is git_changes.Status.DELETED) for path in changes.paths
    ]


def _check_depth(depth: int | str) -> int:
    """*depth* as a whole number of at least 0; a digit string is accepted. Impact alone allows depth 0."""
    text = depth.strip() if isinstance(depth, str) else None
    if text is not None and text.lstrip("-").isdigit():
        value = int(text)
    elif isinstance(depth, int) and not isinstance(depth, bool):
        value = depth
    else:
        raise ValueError(f"depth must be a whole number of at least 0, got {depth!r}")
    if value < 0:
        raise ValueError(f"depth must be a whole number of at least 0, got {depth!r}")
    return value


# -- reading the graph --------------------------------------------------------


def _connect(graph: query._Graph) -> sqlite3.Connection:
    """A read-only connection to *graph*'s file, for the queries :class:`~.store.GraphStore` does not offer."""
    uri = graph.location.graph_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _reach(conn: sqlite3.Connection, starts: Iterable[str], depth: int) -> dict[str, int]:
    """Every qualified name within *depth* caller levels of *starts*, with the smallest depth that reaches it."""
    rows = conn.execute(_REACH_SQL, {"starts": json.dumps(sorted(set(starts))), "depth": depth})
    return {row["qualified_name"]: row["depth"] for row in rows}


def _edge_from_row(row: sqlite3.Row) -> Edge:
    return Edge(row["source"], row["target"], row["kind"], row["line"], bool(row["resolved"]), row["file"])


def _is_test(graph: query._Graph, node: Node) -> bool:
    return node.kind is NodeKind.TEST or graph.is_test_file(node.file)


def _file_nodes(graph: query._Graph, path: str, nodes: list[Node]) -> list[Node]:
    """The nodes of *path* that stand for the file itself: its module or script, or a test file's module."""
    assert graph.store is not None
    defined = {edge.target for edge in graph.store.edges(path) if edge.kind is EdgeKind.DEFINES}
    return [
        node
        for node in nodes
        if node.kind in _FILE_KINDS or (node.kind is NodeKind.TEST and node.qualified_name not in defined)
    ]


# -- the parts of the answer ----------------------------------------------------


@dataclasses.dataclass
class _Changes:
    """What the changed files resolve to: the symbols they change, their modules, and one record per file."""

    symbols: list[Node] = dataclasses.field(default_factory=list)
    modules: list[str] = dataclasses.field(default_factory=list)
    # The changed files whose module (or script) is among the changed symbols.
    module_files: list[str] = dataclasses.field(default_factory=list)
    files: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    not_indexed: list[dict[str, Any]] = dataclasses.field(default_factory=list)

    def unindexed_paths(self) -> list[str]:
        """The changed files the graph does not index, deleted files aside."""
        return [entry["path"] for entry in self.files if not entry["indexed"] and not entry["deleted"]]

    def deleted_paths(self) -> list[str]:
        """The deleted changed files the graph no longer holds."""
        return [entry["path"] for entry in self.files if not entry["indexed"] and entry["deleted"]]


def _resolve_changes(graph: query._Graph, changes: list[ChangedFile]) -> _Changes:
    """The changed symbols of every changed file the graph indexes, and a record of every file."""
    assert graph.store is not None
    found = _Changes()
    root = graph.location.root
    for change in changes:
        relative = query._relative_path(root, change.path)
        record = graph.files.get(relative) if relative is not None else None
        entry = {
            "path": relative if relative is not None else change.path,
            "given": change.path,
            "ranges": None if change.ranges is None else [list(pair) for pair in change.ranges],
            "indexed": False,
            "deleted": change.deleted,
            "language": record.language if record is not None else "",
            "symbols": 0,
            "reason": "",
        }
        if change.deleted and (record is None or not record.covered):
            entry["reason"] = f"{entry['path']} is deleted"
            found.not_indexed.append(_unindexed_hit(graph, entry["path"], record, deleted=True))
        elif record is None or not record.covered:
            entry["reason"] = query._file_not_indexed(graph, change.path, relative, record)["reason"]
            found.not_indexed.append(_unindexed_hit(graph, entry["path"], record))
        else:
            nodes = [node for node in graph.store.nodes(relative) if node.kind is not NodeKind.EXTERNAL]
            touched = [node for node in nodes if change.touches(node)]
            found.symbols.extend(touched)
            file_nodes = _file_nodes(graph, relative, touched)
            found.modules.extend(node.qualified_name for node in file_nodes)
            if file_nodes:
                found.module_files.append(relative)
            entry.update(indexed=True, symbols=len(touched))
        found.files.append(entry)
    return found


def _unindexed_hit(graph: query._Graph, path: str, record: Any, *, deleted: bool = False) -> dict[str, Any]:
    """A changed file the graph does not index (or a deleted one), as a ``file`` hit at its path."""
    lines = record.lines if record is not None else 1
    language = record.language if record is not None else ""
    node = Node(NodeKind.FILE, posixpath.basename(path), path, path, 1, max(lines, 1), language)
    hit = query._hit(graph, node)
    hit.update(depth=0, indexed=False, deleted=deleted)
    return hit


def _members(graph: query._Graph, reached: dict[str, int], changed: list[Node]) -> dict[str, Node]:
    """One node per qualified name of the impact set: the changed node itself, else its first definition."""
    members = {node.qualified_name: node for node in reversed(changed)}
    for qualified in reached:
        if qualified not in members:
            nodes = graph.nodes_named(qualified)
            if nodes:
                members[qualified] = nodes[0]
    return members


def _callers(
    graph: query._Graph, reached: dict[str, int], members: dict[str, Node], via: Mapping[str, Edge]
) -> list[dict[str, Any]]:
    """Each non-test caller of the impact set, at its definition, with the edge that first reached it.

    *via* holds, by source, the first reference that reaches a deleted file: the edge of a depth-1 caller
    that no edge into a changed symbol reached.
    """
    assert graph.store is not None
    by_level: dict[int, set[str]] = collections.defaultdict(set)
    bare: dict[int, set[tuple[str, str]]] = collections.defaultdict(set)
    for qualified, level in reached.items():
        by_level[level].add(qualified)
        node = members.get(qualified)
        if node is not None and node.name != node.qualified_name:
            bare[level].add((node.name, node.language or graph.language(node.file)))
    hits = []
    for qualified, level in reached.items():
        if level == 0:
            continue
        edge = next(
            (
                edge
                for edge in graph.store.edges_from(qualified)
                if edge.kind in _WALK_KINDS
                and (
                    edge.target in by_level[level - 1]
                    or (not edge.resolved and (edge.target, graph.language(edge.file)) in bare[level - 1])
                )
            ),
            None,
        )
        if edge is None and level == 1:
            edge = via.get(qualified)
        if edge is None:
            node = members.get(qualified)
            if node is None or _is_test(graph, node):
                continue
            hit = query._hit(graph, node)
            hit.update(depth=level, relation="", resolved=False, via="")
        else:
            node = query._source_node(graph, edge)
            if _is_test(graph, node):
                continue
            hit = query._edge_hit(graph, node, edge, level, edge.target, at_site=False)
        hits.append(hit)
    hits.sort(key=lambda hit: (hit["depth"], hit["file"], hit["line"], hit["qualified_name"]))
    return hits


def _tests(
    graph: query._Graph,
    conn: sqlite3.Connection,
    reached: dict[str, int],
    members: dict[str, Node],
    changes: _Changes,
    deleted: Iterable[Edge] = (),
    imported: Iterable[Edge] = (),
) -> list[dict[str, Any]]:
    """Each covering test once, at its definition, by the closest symbol it covers.

    *deleted* are the references that reach a deleted file (:func:`~.builder.module_references`): a test
    holding one covers the change at depth 0. *imported* are the unresolved references that reach a name inside
    a changed module (:func:`~.builder.module_references`): the first one in a test file no other way lists
    covers the change at depth 0.
    """
    found: dict[str, tuple[tuple, dict[str, Any]]] = {}

    def offer(node: Node, hit: dict[str, Any]) -> None:
        rank = (hit["depth"], _RELATION_RANK.get(hit["relation"], 2), hit["file"], hit["line"])
        if node.qualified_name not in found or rank < found[node.qualified_name][0]:
            found[node.qualified_name] = (rank, hit)

    for node in changes.symbols:
        if _is_test(graph, node):
            hit = query._hit(graph, node)
            hit.update(depth=0, relation="changed", resolved=True, via=node.qualified_name)
            offer(node, hit)
    for qualified, member in members.items():
        for edge in query._incoming(graph, member, _COVER_KINDS):
            source = query._source_node(graph, edge)
            if _is_test(graph, source):
                level = reached.get(qualified, 0)
                offer(source, query._edge_hit(graph, source, edge, level, edge.target, at_site=False))
    for module in dict.fromkeys(changes.modules):
        for row in conn.execute(_IMPORTS_SQL, {"module": module, "prefix": module + "."}):
            edge = _edge_from_row(row)
            source = query._source_node(graph, edge)
            if _is_test(graph, source):
                offer(source, query._edge_hit(graph, source, edge, 0, edge.target, at_site=False))
    for edge in deleted:
        source = query._source_node(graph, edge)
        if _is_test(graph, source):
            offer(source, query._edge_hit(graph, source, edge, 0, edge.target, at_site=False))
    listed = {hit["file"] for _rank, hit in found.values()}
    for edge in imported:
        source = query._source_node(graph, edge)
        if edge.file not in listed and _is_test(graph, source):
            listed.add(edge.file)
            offer(source, query._edge_hit(graph, source, edge, 0, edge.target, at_site=False))
    hits = [hit for _rank, hit in found.values()]
    hits.sort(key=lambda hit: (hit["depth"], hit["file"], hit["line"], hit["qualified_name"]))
    return hits


def _named(paths: list[str]) -> str:
    """``a, b, c and 2 more``."""
    more = len(paths) - _NAMED_LIMIT
    return ", ".join(paths[:_NAMED_LIMIT]) + (f" and {more} more" if more > 0 else "")


def _since(base: dict[str, str] | None) -> str:
    """``ai_rc/v1.2.0 (merge base 1a2b3c4d5e6f)``, or ``HEAD~1 (1a2b3c4d5e6f)`` for a given base."""
    if base is None:
        return ""
    how = "" if base["source"] == git_changes.BaseSource.GIVEN.value else "merge base "
    return f"{base['ref']} ({how}{base['commit'][:12]})"


def _reason(
    changes: _Changes,
    changed: list,
    callers: list,
    tests: list,
    depth: int,
    gap: dict[str, Any],
    base: dict[str, str] | None = None,
) -> str:
    """One sentence: what changed, how far it reaches, what covers it, and what the graph cannot see."""
    indexed = sum(1 for entry in changes.files if entry["indexed"])
    unindexed = changes.unindexed_paths()
    deleted = changes.deleted_paths()
    if not changes.files:
        return f"no file changed since {_since(base)}" if base is not None else "no changed files were given"
    if not indexed and not deleted:
        return f"no changed file is indexed: {_named(unindexed)}" + query._gap_clause(gap, "call them")
    reason = (
        f"{query._plural(len(changed), 'changed symbol')} in {query._plural(indexed, 'indexed file')}, "
        f"{query._plural(len(callers), 'caller')} within depth {depth}, {query._plural(len(tests), 'covering test')}"
    )
    if unindexed:
        verb = "is" if len(unindexed) == 1 else "are"
        reason += f"; {query._plural(len(unindexed), 'changed file')} {verb} not indexed: {_named(unindexed)}"
    if deleted:
        verb = "is" if len(deleted) == 1 else "are"
        reason += f"; {query._plural(len(deleted), 'changed file')} {verb} deleted: {_named(deleted)}"
    if base is not None:
        reason += f"; changed since {_since(base)}"
    return reason + query._gap_clause(gap, "call them")


def _gap_names(members: Iterable[Node]) -> set[str]:
    """The names of the impact set worth looking for in files the graph does not read (not bare module names)."""
    return {node.name for node in members if node.kind not in (NodeKind.MODULE, NodeKind.FILE)}


# -- the question -----------------------------------------------------------------


def impact(
    project: str,
    changed: Changes | None = None,
    *,
    base: str | None = None,
    depth: int | str = DEFAULT_DEPTH,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """What *changed* touches in *project*'s graph: changed symbols, callers within *depth*, covering tests.

    With *changed* ``None``, the changed files and their line ranges are read
    from git in the root against *base*, or against the default base when
    *base* is ``None`` (:mod:`.changes`). A given *changed* replaces that list.
    See the module docstring for the definitions and the result fields.

    Raises:
        ValueError: *depth* is negative or not a whole number, or a changed
            path or range is malformed.
        BuildRefused: the project or root is refused (as for every question);
            or, reading from git, the root is not a git checkout or the base
            does not resolve.
    """
    levels = _check_depth(depth)
    changes = _changed_files(changed) if changed is not None else []
    graph = query._open(project, root, kanban_root)
    try:
        since = None
        if changed is None:
            from_git = git_changes.changed_since(graph.location, base)
            changes, since = _git_changed_files(from_git), from_git.base.to_dict()
        subject = ", ".join(change.path for change in changes)
        refused = query._unanswerable(_Question.IMPACT, graph, subject, levels)
        if refused is not None:
            for key in ("matches", "hits", "suggestions"):
                refused.pop(key, None)
            refused.update(changed=[], callers=[], tests=[], changed_files=[], base=since)
            return refused
        return _answer(graph, changes, subject, levels, since)
    finally:
        graph.close()


def _answer(
    graph: query._Graph, changes: list[ChangedFile], subject: str, depth: int, base: dict[str, str] | None = None
) -> dict[str, Any]:
    """The answered (or not_indexed) impact result for a graph that can answer."""
    found = _resolve_changes(graph, changes)
    assert graph.store is not None
    deleted = found.deleted_paths()
    references, imported = (
        builder.module_references(graph.store, deleted, found.module_files)
        if deleted or found.module_files
        else ([], [])
    )
    via: dict[str, Edge] = {}
    for edge in references:
        via.setdefault(edge.source, edge)
    conn = _connect(graph)
    try:
        reached = _reach(conn, (node.qualified_name for node in found.symbols), depth)
        if via and depth > 0:
            for qualified, level in _reach(conn, via, depth - 1).items():
                if reached.get(qualified, level + 2) > level + 1:
                    reached[qualified] = level + 1
        members = _members(graph, reached, found.symbols)
        callers = _callers(graph, reached, members, via)
        tests = _tests(graph, conn, reached, members, found, references, imported)
    finally:
        conn.close()
    changed = []
    for node in found.symbols:
        hit = query._hit(graph, node)
        hit.update(depth=0, indexed=True, deleted=False)
        changed.append(hit)
    changed.extend(found.not_indexed)
    changed.sort(key=lambda hit: (hit["file"], hit["line"], hit["qualified_name"]))
    gap = query._gap(graph, _gap_names(members.values()))
    unindexed = found.unindexed_paths()
    all_unindexed = bool(found.files) and len(unindexed) == len(found.files)
    outcome = query.Outcome.NOT_INDEXED if all_unindexed else query.Outcome.ANSWERED
    reason = _reason(found, found.symbols, callers, tests, depth, gap, base)
    result = query._envelope(_Question.IMPACT, graph, subject, depth, outcome, reason)
    if unindexed:
        result["coverage"]["line"] += f"; changed but not indexed: {_named(unindexed)}"
    result.update(
        changed=changed,
        callers=callers,
        tests=tests,
        changed_files=found.files,
        base=base,
        complete=not (query._gap_open(gap) or unindexed),
        gap=gap,
    )
    return result


def covering_test_files(result: Mapping[str, Any]) -> list[str]:
    """Each covering test file of an impact *result* once, in the order it lists its tests (closest first).

    The list ``impact --tests-only`` prints, one path relative to the root per
    entry; empty when no test covers the change or the result has no ``tests``.
    """
    return list(dict.fromkeys(hit["file"] for hit in result.get("tests") or ()))
