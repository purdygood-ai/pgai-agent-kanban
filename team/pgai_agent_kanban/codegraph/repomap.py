"""
repomap.py — the repo map: a root's most-referenced definitions by stored rank, grouped by file, cut at a line budget.

:func:`repo_map` answers from the root's cached graph with one JSON-ready dict
in the result envelope every :mod:`.query` question uses; :func:`map_lines`
is its text form, the lines ``code-graph.sh map`` prints. The REST twin and
the dispatch read the same two functions.

Reading, never writing
----------------------
The map reads the ranks and signatures the builder stored
(:meth:`~.store.GraphStore.ranks`, :meth:`~.store.GraphStore.nodes`). It opens
no source file and computes no rank, so it answers the same with every file of
the checkout unreadable. The graph is opened through :mod:`.query`, so the
state, coverage and refusals are the questions' own, and nothing is built.

Definitions and order
---------------------
An entry is one definition: any node but an ``external`` one, in a file the
graph holds. The definitions are ranked highest stored rank first, a tie broken
by qualified name, then file and line; the first ``budget - 1`` are kept. The
kept entries are grouped by file: a file's place is its best-ranked entry, a tie
broken by path, and inside a file the entries keep rank order, a tie broken by
qualified name, then line. The same graph therefore always gives the same map.

Text form
---------
One line per entry, ``kind qualified_name file:line``, followed by one space
and the signature when the graph has one (whitespace inside a signature is
collapsed to single spaces, so an entry is always one line); then the coverage
line::

    function shapes.geometry.area shapes/geometry.py:4 def area(width, height)
    class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
    function lib/common.sh::log_info lib/common.sh:4
    coverage: python 100% bash 100%

A graph with no definitions prints the result's reason in place of entries;
one that cannot answer prints ``unavailable: <reason>``, or ``not built:
<reason>`` and ``build it: <command>``. Every form is cut to the budget with
the coverage line kept last: the output never has more lines than the budget.

The budget
----------
*budget_lines* when given (a whole number of at least 1), else the project's
resolved ``[codegraph] map_budget_lines`` when it is positive
(:func:`~.census.resolve_budgets`: ``project.cfg``, then ``kanban.cfg``), else
:data:`DEFAULT_BUDGET_LINES`. A budget is a hard cut, never a target.

Result fields
-------------
The common fields of every :mod:`.query` result (``question`` is ``map``,
``subject`` is empty, ``depth`` is ``None``), plus:

``budget``       ``lines`` (the budget used), ``source`` (``given``, the config file the
                 value came from, or ``default``) and ``warnings`` (one line per config value
                 that is not a whole number, for the caller to print on stderr).
``entries``      one per kept definition, in output order: ``kind``, ``name``,
                 ``qualified_name``, ``file``, ``line``, ``line_end``, ``language``, ``rank``
                 and ``signature`` (empty when the graph has none).
``definitions``  how many definitions the graph holds; ``truncated`` is true when the budget
                 kept fewer of them.
``complete``     false when any file is not indexed, or a submodule or nested repository is not
                 read: its definitions are not in the map.
``gap``          :mod:`.query`'s coverage gap, with no mentions.

Public API
----------
``repo_map(project, *, budget_lines=None, root=None, kanban_root=None) -> dict``
``map_lines(result) -> list[str]``  the text form of a :func:`repo_map` result.
``QUESTION``, ``DEFAULT_BUDGET_LINES``

``root`` and ``kanban_root`` are as for every :mod:`.query` question, which
raises :class:`~.builder.BuildRefused` when the project or root is refused.
``ValueError`` is raised for a budget that is not a whole number of at least 1.
"""

from __future__ import annotations

import enum
import os
from typing import Any

from pgai_agent_kanban.codegraph import query
from pgai_agent_kanban.codegraph.census import resolve_budgets
from pgai_agent_kanban.codegraph.model import Node, NodeKind

__all__ = ["DEFAULT_BUDGET_LINES", "QUESTION", "map_lines", "one_line", "repo_map"]

#: The budget when none is given and the project's ``map_budget_lines`` is not positive.
DEFAULT_BUDGET_LINES = 200


class _Question(enum.StrEnum):
    """The question name a map result carries, in the form :mod:`.query`'s envelope reads."""

    MAP = "map"


#: The ``question`` field of every map result.
QUESTION = _Question.MAP.value


def _check_budget(budget_lines: int | str, question: str = QUESTION) -> int:
    """*budget_lines* as a whole number of at least 1; a digit string is accepted. *question* names the answer."""
    wanted = f"the {question} budget must be a whole number of at least 1, got {budget_lines!r}"
    if isinstance(budget_lines, bool):
        raise ValueError(wanted)
    try:
        value = int(budget_lines.strip()) if isinstance(budget_lines, str) else int(budget_lines)
    except (TypeError, ValueError):
        raise ValueError(wanted) from None
    if value < 1 or (not isinstance(budget_lines, str) and value != budget_lines):
        raise ValueError(wanted)
    return value


def _budget(
    graph: query._Graph, given: int | None, question: str = QUESTION, default: int = DEFAULT_BUDGET_LINES
) -> dict[str, Any]:
    """The budget block: *given*, else the project's positive ``<question>_budget_lines``, else *default*.

    *question* is ``map`` or ``pack``, the two answers :func:`~.census.resolve_budgets` resolves a budget for.
    """
    location = graph.location
    budgets = resolve_budgets(location.kanban_root, location.project_root)
    configured = getattr(budgets, f"{question}_budget_lines")
    if given is not None:
        lines, source = given, "given"
    elif configured > 0:
        lines, source = configured, getattr(budgets, f"{question}_source") or "default"
    else:
        lines, source = default, "default"
    return {"lines": lines, "source": source, "warnings": list(budgets.warnings)}


def _signature(node: Node) -> str:
    """The node's stored signature on one line, whitespace collapsed."""
    return " ".join(node.signature.split())


def _entry(graph: query._Graph, node: Node, rank: float) -> dict[str, Any]:
    return {
        "kind": node.kind.value,
        "name": node.name,
        "qualified_name": node.qualified_name,
        "file": node.file,
        "line": node.line_start,
        "line_end": node.line_end,
        "language": node.language or graph.language(node.file),
        "rank": rank,
        "signature": _signature(node),
    }


def _ranked_entries(graph: query._Graph, keep: int) -> tuple[list[dict[str, Any]], int]:
    """The best *keep* definitions grouped by file in map order, and how many definitions the graph holds."""
    assert graph.store is not None
    ranks = dict(graph.store.ranks())
    files = graph.files
    definitions = [
        (ranks.get(node.qualified_name, 0.0), node)
        for node in graph.store.nodes()
        if node.kind is not NodeKind.EXTERNAL and node.file in files
    ]
    definitions.sort(key=lambda item: (-item[0], item[1].qualified_name, item[1].file, item[1].line_start))
    kept = definitions[:keep]
    best: dict[str, float] = {}
    for rank, node in kept:
        best.setdefault(node.file, rank)
    kept.sort(
        key=lambda item: (-best[item[1].file], item[1].file, -item[0], item[1].qualified_name, item[1].line_start)
    )
    return [_entry(graph, node, rank) for rank, node in kept], len(definitions)


def _answer(graph: query._Graph, budget: dict[str, Any]) -> dict[str, Any]:
    """The answered map result for a graph that can answer."""
    entries, total = _ranked_entries(graph, budget["lines"] - 1)
    gap = query._gap(graph)
    if not total:
        reason = f"the code graph of {graph.location.root} holds no definitions"
    else:
        reason = (
            f"{query._plural(len(entries), 'definition')} of {total} by rank, "
            f"in {query._plural(len({entry['file'] for entry in entries}), 'file')}, "
            f"under a budget of {query._plural(budget['lines'], 'line')}"
        )
    result = query._envelope(_Question.MAP, graph, "", None, query.Outcome.ANSWERED, reason)
    result.update(
        budget=budget,
        entries=entries,
        definitions=total,
        truncated=len(entries) < total,
        complete=not query._gap_open(gap),
        gap=gap,
    )
    return result


def repo_map(
    project: str,
    *,
    budget_lines: int | str | None = None,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The repo map of *project*'s root under *budget_lines*; see the module docstring for the fields.

    Raises:
        ValueError: *budget_lines* is not a whole number of at least 1.
        BuildRefused: the project or root is refused (as for every question).
    """
    given = None if budget_lines is None else _check_budget(budget_lines)
    graph = query._open(project, root, kanban_root)
    try:
        budget = _budget(graph, given)
        refused = query._unanswerable(_Question.MAP, graph, "", None)
        if refused is not None:
            for key in ("matches", "hits", "suggestions"):
                refused.pop(key, None)
            refused.update(budget=budget, entries=[], definitions=0, truncated=False)
            return refused
        return _answer(graph, budget)
    finally:
        graph.close()


def one_line(text: str) -> str:
    """*text* (a file name, say) as one printable line: each character that is not printable, a line break or a
    tab among them, written as its escape (``\\n``, ``\\t``, ``\\x1b``); any other text is returned as it is."""
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else char.encode("unicode_escape").decode("ascii") for char in text)


def _entry_line(entry: dict[str, Any]) -> str:
    """``kind qualified_name file:line``, then the signature when there is one; the qualified name (made from the
    file name for a module) and the file name each on one line."""
    line = f"{entry['kind']} {one_line(entry['qualified_name'])} {one_line(entry['file'])}:{entry['line']}"
    return f"{line} {entry['signature']}" if entry["signature"] else line


def map_lines(result: dict[str, Any]) -> list[str]:
    """The text form of a :func:`repo_map` *result*: never more lines than its budget, the coverage line last."""
    outcome = result["outcome"]
    if outcome == query.Outcome.UNAVAILABLE.value:
        body = [f"unavailable: {result['reason']}"]
    elif outcome == query.Outcome.NOT_BUILT.value:
        body = [f"not built: {result['reason']}"] + ([f"build it: {result['remedy']}"] if result["remedy"] else [])
    else:
        body = [_entry_line(entry) for entry in result["entries"]] or [result["reason"]]
    return [*body[: result["budget"]["lines"] - 1], result["coverage"]["line"]]
