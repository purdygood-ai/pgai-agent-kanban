"""
pack.py — the context pack: what the graph knows about named symbols and files, cut at a line budget.

:func:`pack` answers from the root's cached graph with one JSON-ready dict in
the result envelope every :mod:`.query` question uses; :func:`pack_lines` is
its text form, the lines ``code-graph.sh pack`` prints. The REST twin and the
dispatch read the same two functions.

Names
-----
A pack is asked for with symbols and files. A symbol names every definition
whose name or qualified name it equals (``area``, ``shapes.geometry.area``,
``lib/common.sh::greet``), as :func:`~.query.where` matches. A file (relative
to the root, or absolute inside it) names every definition the graph holds for
it, its own ``module`` or ``script`` node included, as :func:`~.query.file`
lists. A definition two names reach is one entry. A symbol no indexed file
defines, and a file the graph does not read, are listed as not indexed. The
names are sorted and repeats dropped first, so the order they are given in
never changes the answer. At least one name is required.

Entries
-------
Each entry is one definition: its kind, qualified name, ``file:line`` and
signature, its doc first line, and three lists of hits as :mod:`.query` gives
them, each walked one level from this definition alone: ``callers`` (as
:func:`~.query.callers`, each at its call site), ``callees`` (as
:func:`~.query.callees`, each at its definition) and ``tests`` (as
:func:`~.query.tests_for`). Entries are ranked highest stored rank first, a tie
broken by qualified name, then file and line.

When the graph's docs are indexed (its docs state is ``indexed``, as
:func:`~.query.status` reports it) an entry also carries the doc mentions of
its definition, as the doc tables hold them (:mod:`.docs_for` answers from the
same rows). With ``doc_links = false``, or docs that are not indexed, no entry
carries any.

Reading, never writing
----------------------
Everything comes from the graph the builder stored: definitions, signatures,
doc lines, ranks, callers, callees, tests and doc mentions. No source file is
opened (a file that is not indexed is only checked for existence, to say why),
and nothing is built. The graph is opened through :mod:`.query`, so the state, coverage and
refusals are the questions' own.

Text form
---------
Each entry is a header line, ``kind qualified_name file:line`` and the
signature when the graph has one (as :func:`~.repomap.map_lines` prints a
definition), then indented lines: ``doc:`` when the graph has a doc line,
then always ``callers:``, ``callees:`` and ``tests:``, each listing
``qualified_name file:line`` hits, ``(none)`` when there are none, and at most
:data:`RELATION_LIMIT` of them, then ``and N more``. When at least one doc
mentions the definition, a ``docs:`` line follows ``tests:``, naming each
mention as ``doc path:line``, by path then line (a doc line holding two
mentions is named once), at most :data:`RELATION_LIMIT` of them, then
``and N more``; an entry no doc mentions has no ``docs:`` line. After the
entries comes one ``not indexed:`` line naming each name that is not indexed,
then the coverage line. For example::

    function lib/common.sh::greet lib/common.sh:8
      doc: Log a greeting for the name in $1.
      callers: bin/run_report.sh::main bin/run_report.sh:8, tests/test_common.sh tests/test_common.sh:5
      callees: lib/common.sh::log_info lib/common.sh:4
      tests: tests/test_common.sh tests/test_common.sh:5
      docs: README.md:12, docs/guide.md:3, docs/guide.md:40
    not indexed: no_such_symbol (symbol), notes.txt (file)
    coverage: python 100% bash 100%

With no entry to print, the result's reason takes their place. A graph that
cannot answer prints ``unavailable: <reason>``, or ``not built: <reason>`` and
``build it: <command>``.

The budget
----------
*budget_lines* when given (a whole number of at least 1), else the project's
resolved ``[codegraph] pack_budget_lines`` when it is positive
(:func:`~.census.resolve_budgets`: ``project.cfg``, then ``kanban.cfg``), else
:data:`DEFAULT_BUDGET_LINES`. The budget is a hard cut on the whole output:
the coverage line is always kept, the ``not indexed:`` line next, and the
entries fill what is left in rank order, whole entries only, so the
lowest-ranked are the ones left out. An entry's ``docs:`` line is one of its
lines, counted like the rest.

Result fields
-------------
The common fields of every :mod:`.query` result (``question`` is ``pack``,
``subject`` is empty, ``depth`` is 1), plus:

``budget``       ``lines``, ``source`` (``given``, the config file the value came from, or
                 ``default``) and ``warnings`` (one line per config value that is not a whole
                 number, for the caller to print on stderr).
``names``        one per name asked for, symbols then files, each sorted: ``kind`` (``symbol`` or
                 ``file``), ``name``, ``indexed``, ``reason`` (why it is not indexed, else empty)
                 and ``definitions`` (the qualified names it reaches).
``entries``      the entries the budget kept, in output order: ``kind``, ``name``,
                 ``qualified_name``, ``file``, ``line``, ``line_end``, ``language``, ``rank``,
                 ``signature``, ``doc``, ``callers``, ``callees`` and ``tests`` (the hits in full,
                 never cut at :data:`RELATION_LIMIT`), then ``docs`` only when at least one doc
                 mentions the definition: every mention, by doc path and line, as ``doc`` (the
                 doc's path), ``line`` and ``token`` (as written). An entry no doc mentions has
                 no ``docs`` key.
``not_indexed``  the ``names`` entries that are not indexed, in the same order.
``symbols``      how many definitions the names reach; ``truncated`` is true when the budget kept
                 fewer of them.
``complete``     false when any file is not indexed, or a submodule or nested repository is not
                 read: a caller or test in it is not in the pack.
``gap``          :mod:`.query`'s coverage gap, with no mentions.

``outcome`` is ``answered`` when at least one name is indexed, ``not_indexed``
when none is, else ``unavailable`` or ``not_built`` as for every question.

Public API
----------
``pack(project, *, symbols=(), files=(), budget_lines=None, root=None, kanban_root=None) -> dict``
``pack_lines(result) -> list[str]``  the text form of a :func:`pack` result.
``QUESTION``, ``DEFAULT_BUDGET_LINES``, ``RELATION_LIMIT``

``root`` and ``kanban_root`` are as for every :mod:`.query` question, which
raises :class:`~.builder.BuildRefused` when the project or root is refused.
``ValueError`` is raised for no names at all, a blank name, or a budget that is
not a whole number of at least 1.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Iterable
from typing import Any

from pgai_agent_kanban.codegraph import builder, query, repomap
from pgai_agent_kanban.codegraph.census import PACK_BUDGET_LINES_DEFAULT
from pgai_agent_kanban.codegraph.model import Node, NodeKind

__all__ = ["DEFAULT_BUDGET_LINES", "QUESTION", "RELATION_LIMIT", "pack", "pack_lines"]

#: The budget when none is given and the project's ``pack_budget_lines`` is not positive.
DEFAULT_BUDGET_LINES = PACK_BUDGET_LINES_DEFAULT
#: The most hits one ``callers:``, ``callees:``, ``tests:`` or ``docs:`` line names before ``and N more``.
RELATION_LIMIT = 10

# The hit lists of an entry, in the order the text prints them.
_RELATIONS = ("callers", "callees", "tests")
_SYMBOL, _FILE = "symbol", "file"

# A definition as a doc mention names it: qualified name, file, first line.
type _Identity = tuple[str, str, int]


class _Question(enum.StrEnum):
    """The question name a pack result carries, in the form :mod:`.query`'s envelope reads."""

    PACK = "pack"


#: The ``question`` field of every pack result.
QUESTION = _Question.PACK.value


def _check_names(names: Iterable[str] | None, kind: str) -> list[str]:
    """*names* stripped, repeats dropped and sorted; a blank one raises ValueError naming its flag."""
    checked: set[str] = set()
    for name in names or ():
        text = (name or "").strip()
        if not text:
            raise ValueError(f"a --{kind} name is blank; name one, for example --{kind} main")
        checked.add(text)
    return sorted(checked)


def _name(kind: str, name: str, definitions: list[Node], reason: str = "") -> dict[str, Any]:
    return {
        "kind": kind,
        "name": name,
        "indexed": not reason,
        "reason": reason,
        "definitions": sorted({node.qualified_name for node in definitions}),
    }


def _resolve(graph: query._Graph, symbols: list[str], files: list[str]) -> tuple[list[dict[str, Any]], list[Node]]:
    """The name records for *symbols* then *files*, and every definition they reach, each once."""
    assert graph.store is not None
    names: list[dict[str, Any]] = []
    reached: dict[tuple[str, str, int], Node] = {}
    for symbol in symbols:
        definitions, references = query._subjects(graph, symbol)
        reason = "" if definitions else query._undefined_reason(graph, symbol, references)
        names.append(_name(_SYMBOL, symbol, definitions, reason))
        for node in definitions:
            reached.setdefault((node.qualified_name, node.file, node.line_start), node)
    for path in files:
        relative = query._relative_path(graph.location.root, path)
        record = graph.files.get(relative) if relative is not None else None
        if record is None or not record.covered:
            names.append(_name(_FILE, path, [], query._unread_file_reason(graph, path, relative, record)))
            continue
        definitions = [node for node in graph.store.nodes(relative) if node.kind is not NodeKind.EXTERNAL]
        names.append(_name(_FILE, path, definitions))
        for node in definitions:
            reached.setdefault((node.qualified_name, node.file, node.line_start), node)
    return names, list(reached.values())


def _doc_mentions(graph: query._Graph) -> dict[_Identity, list[dict[str, Any]]]:
    """Each mentioned definition's doc mentions (``doc``, ``line``, ``token``), by doc path and line.

    Empty unless the graph's docs state is ``indexed``: with ``doc_links = false``, a doc pass that failed, or
    a build that recorded no docs state, no entry carries mentions.
    """
    store = graph.store
    recorded = builder.read_docs_state(store) if store is not None else None
    if recorded is None or recorded.state != builder.DOCS_INDEXED:
        return {}
    found: dict[_Identity, list[dict[str, Any]]] = {}
    for mention in store.doc_mentions():
        target = (mention.target, mention.target_file, mention.target_line)
        found.setdefault(target, []).append({"doc": mention.doc, "line": mention.line, "token": mention.token})
    return found


def _entry(
    graph: query._Graph, node: Node, rank: float, mentions: dict[_Identity, list[dict[str, Any]]]
) -> dict[str, Any]:
    """One definition with its signature, doc line, direct callers, callees and tests, and any doc mentions."""
    walk = query._walk
    entry = {
        "kind": node.kind.value,
        "name": node.name,
        "qualified_name": node.qualified_name,
        "file": node.file,
        "line": node.line_start,
        "line_end": node.line_end,
        "language": node.language or graph.language(node.file),
        "rank": rank,
        "signature": repomap._signature(node),
        "doc": " ".join(node.doc.split()),
        "callers": walk(graph, [node], 1, upward=True, kinds=query._CALL_KINDS),
        "callees": walk(graph, [node], 1, upward=False, kinds=query._CALL_KINDS),
        "tests": walk(
            graph, [node], 1, upward=True, kinds=query._TEST_KINDS, keep=lambda other, _edge: graph.is_test(other)
        ),
    }
    docs = mentions.get((node.qualified_name, node.file, node.line_start))
    if docs:
        entry["docs"] = docs
    return entry


def _relation_line(label: str, hits: list[dict[str, Any]]) -> str:
    """``  callers: name file:line, ...``, at most :data:`RELATION_LIMIT` hits, or ``(none)``."""
    if not hits:
        return f"  {label}: (none)"
    shown = ", ".join(
        f"{repomap.one_line(hit['qualified_name'])} {repomap.one_line(hit['file'])}:{hit['line']}"
        for hit in hits[:RELATION_LIMIT]
    )
    more = len(hits) - RELATION_LIMIT
    return f"  {label}: {shown}" + (f", and {more} more" if more > 0 else "")


def _docs_line(mentions: list[dict[str, Any]]) -> str:
    """``  docs: doc:line, ...``, each distinct location once in the given order, at most :data:`RELATION_LIMIT`."""
    places = list(dict.fromkeys(f"{repomap.one_line(mention['doc'])}:{mention['line']}" for mention in mentions))
    more = len(places) - RELATION_LIMIT
    return "  docs: " + ", ".join(places[:RELATION_LIMIT]) + (f", and {more} more" if more > 0 else "")


def _entry_lines(entry: dict[str, Any]) -> list[str]:
    """The text lines of one entry: its header, its doc line when it has one, its three hit lines, then its
    ``docs:`` line when a doc mentions it."""
    lines = [repomap._entry_line(entry)]
    if entry["doc"]:
        lines.append(f"  doc: {entry['doc']}")
    lines += [_relation_line(relation, entry[relation]) for relation in _RELATIONS]
    if entry.get("docs"):
        lines.append(_docs_line(entry["docs"]))
    return lines


def _not_indexed_line(not_indexed: list[dict[str, Any]]) -> list[str]:
    """``not indexed: name (kind), ...`` as a one-line list, or no line when every name is indexed."""
    if not not_indexed:
        return []
    return ["not indexed: " + ", ".join(f"{repomap.one_line(item['name'])} ({item['kind']})" for item in not_indexed)]


def _kept(graph: query._Graph, nodes: list[Node], room: int) -> list[dict[str, Any]]:
    """The entries for *nodes* in rank order, whole entries only, while their lines fit in *room*."""
    ranks = dict(graph.store.ranks()) if graph.store is not None else {}
    ranked = sorted(
        nodes, key=lambda node: (-ranks.get(node.qualified_name, 0.0), node.qualified_name, node.file, node.line_start)
    )
    mentions = _doc_mentions(graph)
    kept: list[dict[str, Any]] = []
    for node in ranked:
        entry = _entry(graph, node, ranks.get(node.qualified_name, 0.0), mentions)
        room -= len(_entry_lines(entry))
        if room < 0:
            break
        kept.append(entry)
    return kept


def _answer(graph: query._Graph, budget: dict[str, Any], symbols: list[str], files: list[str]) -> dict[str, Any]:
    """The pack result for a graph that can answer."""
    names, nodes = _resolve(graph, symbols, files)
    not_indexed = [item for item in names if not item["indexed"]]
    entries = _kept(graph, nodes, budget["lines"] - 1 - len(_not_indexed_line(not_indexed)))
    if len(not_indexed) == len(names):
        outcome = query.Outcome.NOT_INDEXED
        reason = f"no name asked for is indexed: {'; '.join(item['reason'] for item in not_indexed)}"
    else:
        outcome = query.Outcome.ANSWERED
        reason = (
            f"{query._plural(len(entries), 'symbol')} of {len(nodes)} by rank, "
            f"for {query._plural(len(names) - len(not_indexed), 'indexed name')}, "
            f"under a budget of {query._plural(budget['lines'], 'line')}"
        )
    gap = query._gap(graph)
    result = query._envelope(_Question.PACK, graph, "", 1, outcome, reason)
    result.update(
        budget=budget,
        names=names,
        entries=entries,
        not_indexed=not_indexed,
        symbols=len(nodes),
        truncated=len(entries) < len(nodes),
        complete=not query._gap_open(gap),
        gap=gap,
    )
    return result


def pack(
    project: str,
    *,
    symbols: Iterable[str] | None = (),
    files: Iterable[str] | None = (),
    budget_lines: int | str | None = None,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The context pack for *symbols* and *files* under *budget_lines*; see the module docstring for the fields.

    Raises:
        ValueError: no symbol and no file, a blank name, or a budget that is not a whole number of at least 1.
        BuildRefused: the project or root is refused (as for every question).
    """
    wanted_symbols, wanted_files = _check_names(symbols, _SYMBOL), _check_names(files, _FILE)
    if not wanted_symbols and not wanted_files:
        raise ValueError("a pack needs at least one name: give a --symbol NAME or a --file PATH")
    given = None if budget_lines is None else repomap._check_budget(budget_lines, QUESTION)
    graph = query._open(project, root, kanban_root)
    try:
        budget = repomap._budget(graph, given, QUESTION, DEFAULT_BUDGET_LINES)
        refused = query._unanswerable(_Question.PACK, graph, "", 1)
        if refused is not None:
            for key in ("matches", "hits", "suggestions"):
                refused.pop(key, None)
            names = [_name(_SYMBOL, name, []) for name in wanted_symbols]
            names += [_name(_FILE, name, []) for name in wanted_files]
            for item in names:
                item.update(indexed=False, reason=refused["reason"])
            refused.update(budget=budget, names=names, entries=[], not_indexed=[], symbols=0, truncated=False)
            return refused
        return _answer(graph, budget, wanted_symbols, wanted_files)
    finally:
        graph.close()


def pack_lines(result: dict[str, Any]) -> list[str]:
    """The text form of a :func:`pack` *result*: never more lines than its budget, the coverage line last."""
    outcome = result["outcome"]
    room = result["budget"]["lines"] - 1
    if outcome == query.Outcome.UNAVAILABLE.value:
        body = [f"unavailable: {result['reason']}"]
    elif outcome == query.Outcome.NOT_BUILT.value:
        body = [f"not built: {result['reason']}"] + ([f"build it: {result['remedy']}"] if result["remedy"] else [])
    else:
        tail = _not_indexed_line(result["not_indexed"])
        head = [line for entry in result["entries"] for line in _entry_lines(entry)]
        if not head and outcome == query.Outcome.ANSWERED.value:
            head = [result["reason"]]
        body = head[: max(room - len(tail), 0)] + tail
    return [*body[:room], result["coverage"]["line"]]
