"""
search.py — the definitions whose name or qualified name contains every word of a text.

:func:`search` answers from the root's cached graph with one JSON-ready dict in
the result envelope every :mod:`.query` question uses; :func:`search_lines` is
its text form. A command line and a REST route call the same two functions, so
the two return the same result.

Reading, never writing
----------------------
Nothing here builds, refreshes or writes anything. The graph is opened through
:mod:`.query`, so the state, coverage and refusals are the questions' own, and
the outcomes are theirs: ``answered``, ``not_indexed``, ``unavailable`` and
``not_built``.

Match
-----
A definition of a listed kind whose name or qualified name contains every
whitespace-separated word of the text, ASCII letter case ignored. The first
word, ASCII-lowered, is looked up with :meth:`~.store.GraphStore.search_symbols`,
with no limit (the trigram index when the store has one, a scan otherwise; both
give the same nodes). Each further word only removes the hits whose name and
qualified name both lack it.

Listed kinds
------------
``function``, ``method``, ``class``, ``test``, ``module`` and ``script``
(:data:`LISTED_KINDS`). An ``external`` or ``file`` node is never a hit.
*kinds* narrows the hits to the kinds named; none named keeps every listed kind.

Order
-----
Best first, ASCII letter case ignored throughout, so changing only the text's
case changes nothing: a qualified name equal to the first word, an exact name,
a name that starts with the first word, then shorter names, then by name,
qualified name, file and line. This is the order
:meth:`~.store.GraphStore.search_symbols` gives for the lowered first word,
with every qualified name equal to it in any case moved first, keeping their
order. The limit cuts the list after every filter.

The limit
---------
At most *limit* hits, a whole number from :data:`MIN_LIMIT` to
:data:`MAX_LIMIT`; :data:`DEFAULT_LIMIT` when not given.

No match
--------
A text no listed definition matches answers ``not_indexed`` exactly as
:func:`.query.where` answers for the same text: the same ``reason``,
``matches``, ``gap`` (with the lines of files the graph does not read that
mention the name) and ``suggestions``. When definitions match but the kinds
asked remove every one, the result has the same shape and its reason names
the kinds asked.

Result fields
-------------
The common fields of every :mod:`.query` result (``question`` is ``search``,
``subject`` the text with its ends stripped, ``depth`` ``None``), then:

``matches``     the hits (for ``not_indexed``, the external names the text equals, as ``where``).
``hits``        one per match kept, in the order above: ``kind``, ``name``, ``qualified_name``,
                ``file``, ``line``, ``line_end``, ``language``, ``confidence`` and ``signature``
                (whitespace collapsed; empty when the graph has none).
``complete``    false when any file is not indexed, or a submodule or nested repository is not read:
                a file the graph does not read could hold a match.
``gap``         :mod:`.query`'s coverage gap; mentions only for ``not_indexed``.
``suggestions`` similar definition names for ``not_indexed``, as ``where``'s; else empty.
``kinds``       the kinds searched, in :data:`LISTED_KINDS` order.
``limit``       the limit used.
``not_shown``   how many matches the limit cut.

Text form
---------
One line per hit, ``kind qualified_name file:line``, followed by one space and
the signature when the graph has one; then ``more: N not shown`` when the limit
cut the list; then the coverage line::

    class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
    method shapes.geometry.Rectangle.area shapes/geometry.py:21 def area(self)
    more: 3 not shown
    coverage: python 100% bash 100%

``not_indexed`` prints ``not indexed: <reason>`` and ``similar: <names>`` when
there are suggestions, as a ``where`` miss does; a graph that cannot answer
prints ``unavailable: <reason>``, or ``not built: <reason>`` and ``build it:
<command>``. The coverage line is always last.

Refusals
--------
``ValueError``, naming the value given and what is accepted, for a blank text,
a kind outside :data:`LISTED_KINDS` and a limit that is not a whole number from
1 to 200; nothing is opened first. :class:`~.builder.BuildRefused` is raised as
for every :mod:`.query` question when the project or root is refused.

Public API
----------
``search(project, text, *, kinds=None, limit=DEFAULT_LIMIT, root=None, kanban_root=None) -> dict``
``search_lines(result) -> list[str]``  the text form of a :func:`search` result.
``QUESTION``, ``LISTED_KINDS``, ``DEFAULT_LIMIT``, ``MIN_LIMIT``, ``MAX_LIMIT``

``root`` and ``kanban_root`` are as for every :mod:`.query` question.
"""

from __future__ import annotations

import enum
import os
import string
from collections.abc import Iterable
from typing import Any

from pgai_agent_kanban.codegraph import query, repomap
from pgai_agent_kanban.codegraph.model import Node, NodeKind

__all__ = ["DEFAULT_LIMIT", "LISTED_KINDS", "MAX_LIMIT", "MIN_LIMIT", "QUESTION", "search", "search_lines"]


class _Question(enum.StrEnum):
    """The question name a search result carries, in the form :mod:`.query`'s envelope reads."""

    SEARCH = "search"


#: The ``question`` field of every search result.
QUESTION = _Question.SEARCH.value
#: The node kinds a search lists, in the order a result names them.
LISTED_KINDS = tuple(
    kind.value
    for kind in (NodeKind.FUNCTION, NodeKind.METHOD, NodeKind.CLASS, NodeKind.TEST, NodeKind.MODULE, NodeKind.SCRIPT)
)
#: The limit when none is given.
DEFAULT_LIMIT = 20
#: The smallest and largest limit accepted.
MIN_LIMIT = 1
MAX_LIMIT = 200

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


# -- refusals --------------------------------------------------------------------


def _check_text(text: str | None) -> str:
    """*text* with its ends stripped; ValueError when nothing is left."""
    stripped = (text or "").strip()
    if not stripped:
        raise ValueError(f"the search text is blank (got {text!r}); give part of a definition's name, such as 'area'")
    return stripped


def _check_kinds(kinds: str | Iterable[str] | None) -> tuple[str, ...]:
    """The kinds asked, in :data:`LISTED_KINDS` order; every listed kind when none is asked.

    One kind may be given as a plain string. Each is read with its ends stripped and ASCII case ignored.
    """
    if kinds is None:
        return LISTED_KINDS
    given = [kinds] if isinstance(kinds, str) else list(kinds)
    wanted: set[str] = set()
    for kind in given:
        value = kind.strip().translate(_ASCII_LOWER) if isinstance(kind, str) else kind
        if value not in LISTED_KINDS:
            raise ValueError(f"kind {kind!r} is not one a search lists; give one of: {', '.join(LISTED_KINDS)}")
        wanted.add(value)
    return tuple(kind for kind in LISTED_KINDS if kind in wanted) or LISTED_KINDS


def _check_limit(limit: int | str) -> int:
    """*limit* as a whole number from :data:`MIN_LIMIT` to :data:`MAX_LIMIT`; a digit string is accepted."""
    wanted = f"the search limit must be a whole number from {MIN_LIMIT} to {MAX_LIMIT}, got {limit!r}"
    if isinstance(limit, bool):
        raise ValueError(wanted)
    try:
        value = int(limit.strip()) if isinstance(limit, str) else int(limit)
    except (TypeError, ValueError):
        raise ValueError(wanted) from None
    if not MIN_LIMIT <= value <= MAX_LIMIT or (not isinstance(limit, str) and value != limit):
        raise ValueError(wanted)
    return value


# -- matching --------------------------------------------------------------------


def _contains(node: Node, word: str) -> bool:
    """Whether *node*'s name or qualified name contains *word* (already ASCII-lowered), ASCII case ignored."""
    return word in node.name.translate(_ASCII_LOWER) or word in node.qualified_name.translate(_ASCII_LOWER)


def _matches(graph: query._Graph, text: str) -> list[Node]:
    """The listed definitions that contain every word of *text*, best first, the same for any ASCII case of *text*.

    :meth:`~.store.GraphStore.search_symbols` is asked for the ASCII-lowered first word, so its order does not
    depend on the text's case; a definition whose qualified name is that word, ASCII case ignored, then moves
    first, keeping that order among the ones that move and among the rest.
    """
    assert graph.store is not None
    first, *rest = text.translate(_ASCII_LOWER).split()
    found = [node for node in graph.store.search_symbols(first, limit=None) if node.kind.value in LISTED_KINDS]
    for word in rest:
        found = [node for node in found if _contains(node, word)]
    return sorted(found, key=lambda node: node.qualified_name.translate(_ASCII_LOWER) != first)


def _hit(graph: query._Graph, node: Node) -> dict[str, Any]:
    """*node* as a :mod:`.query` hit, with its signature on one line."""
    hit = query._hit(graph, node)
    hit["signature"] = repomap._signature(node)
    return hit


# -- the result ------------------------------------------------------------------


def _not_indexed(graph: query._Graph, text: str, found: list[Node], kinds: tuple[str, ...]) -> dict[str, Any]:
    """The ``not_indexed`` result: ``where``'s miss for *text*, its reason naming *kinds* when *found* is not empty."""
    _, references = query._subjects(graph, text)
    result = query._not_indexed(_Question.SEARCH, graph, text, None, references)
    if found:
        asked = " or ".join(kinds)
        result["reason"] = (
            f"no {asked} matches {text}; {query._plural(len(found), 'definition')} of other kinds"
            + (" does" if len(found) == 1 else " do")
            + query._gap_clause(result["gap"], "define one")
        )
    return result


def _answer(graph: query._Graph, text: str, kinds: tuple[str, ...], limit: int) -> tuple[dict[str, Any], int]:
    """The search result for a graph that can answer, and how many matches the limit cut."""
    found = _matches(graph, text)
    kept = [node for node in found if node.kind.value in kinds]
    if not kept:
        return _not_indexed(graph, text, found, kinds), 0
    hits = [_hit(graph, node) for node in kept[:limit]]
    gap = query._gap(graph)
    reason = f"{text} matches {query._plural(len(kept), 'definition')}"
    if len(kept) > limit:
        reason += f", {len(hits)} shown"
    reason += query._gap_clause(gap, "define more")
    result = query._envelope(_Question.SEARCH, graph, text, None, query.Outcome.ANSWERED, reason)
    result.update(
        matches=[dict(hit) for hit in hits], hits=hits, complete=not query._gap_open(gap), gap=gap, suggestions=[]
    )
    return result, len(kept) - len(hits)


def search(
    project: str,
    text: str,
    *,
    kinds: str | Iterable[str] | None = None,
    limit: int | str = DEFAULT_LIMIT,
    root: str | os.PathLike[str] | None = None,
    kanban_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The definitions of *project*'s root that match *text*; see the module docstring for the fields.

    Raises:
        ValueError: *text* is blank, a kind is not one of :data:`LISTED_KINDS`, or *limit* is not a whole
            number from :data:`MIN_LIMIT` to :data:`MAX_LIMIT`.
        BuildRefused: the project or root is refused (as for every question).
    """
    text = _check_text(text)
    wanted = _check_kinds(kinds)
    limit = _check_limit(limit)
    graph = query._open(project, root, kanban_root)
    try:
        refused = query._unanswerable(_Question.SEARCH, graph, text, None)
        result, not_shown = (refused, 0) if refused is not None else _answer(graph, text, wanted, limit)
    finally:
        graph.close()
    result.update(kinds=list(wanted), limit=limit, not_shown=not_shown)
    return result


def search_lines(result: dict[str, Any]) -> list[str]:
    """The text form of a :func:`search` *result*: its hits, or why it has none, then the coverage line."""
    outcome = result["outcome"]
    if outcome == query.Outcome.UNAVAILABLE.value:
        lines = [f"unavailable: {result['reason']}"]
    elif outcome == query.Outcome.NOT_BUILT.value:
        lines = [f"not built: {result['reason']}"] + ([f"build it: {result['remedy']}"] if result["remedy"] else [])
    elif outcome == query.Outcome.NOT_INDEXED.value:
        lines = [f"not indexed: {result['reason']}"]
        if result["suggestions"]:
            lines.append("similar: " + ", ".join(result["suggestions"]))
    else:
        lines = [repomap._entry_line(hit) for hit in result["hits"]]
        if result["not_shown"]:
            lines.append(f"more: {result['not_shown']} not shown")
    return [*lines, result["coverage"]["line"]]
