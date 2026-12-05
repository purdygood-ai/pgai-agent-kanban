"""
rank.py — a deterministic, PageRank-style rank for every node of a code graph.

A node's rank says how much of the graph refers to it. It is a random walk
over the reference edges: from each node the walk follows one of its outgoing
references, chosen in proportion to how many edges name that target, with
probability :data:`DAMPING`, and jumps to any node at all otherwise. A node
with no outgoing reference spreads its share over every node. The rank is
where the walk spends its time after :data:`ITERATIONS` steps from an even
start; the ranks of a graph sum to 1.

Which edges vote
----------------
Only references vote: ``calls``, ``imports``, ``sources`` and ``invokes``
(:data:`VOTING_EDGE_KINDS`). ``defines`` (a file or class holding its members)
and ``tests`` (a test naming what it covers) do not, so neither containment nor
test coverage moves a rank. An edge from a node to itself, and an edge whose
source or target is not one of the graph's qualified names, are left out.

Determinism
-----------
Nodes are keyed by qualified name, so nodes that share one share a rank. The
walk visits names and edges in sorted order whatever order they were given in,
and adds whole edge counts, so the same names and the same multiset of edges
always give bit-identical ranks. :func:`ordered` sorts ranks highest first and
breaks a tie by qualified name.

Public API
----------
``DAMPING``, ``ITERATIONS``       the walk's fixed damping factor and step count.
``VOTING_EDGE_KINDS``            the edge kinds that vote.
``rank(names, links)``           ranks from qualified names and ``(source, target, kind, count)`` links.
``rank_edges(names, edges)``     the same from :class:`~.model.Edge` records.
``ordered(ranks)``               ``(qualified_name, rank)`` pairs, highest rank first, ties by name.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable, Mapping

from pgai_agent_kanban.codegraph.model import Edge, EdgeKind

__all__ = ["DAMPING", "ITERATIONS", "VOTING_EDGE_KINDS", "ordered", "rank", "rank_edges"]

#: The chance, at each step, that the walk follows a reference rather than jumping anywhere.
DAMPING = 0.85
#: The number of steps the walk takes; fixed, so the work and the answer never depend on convergence.
ITERATIONS = 40
#: The edge kinds that vote for their target.
VOTING_EDGE_KINDS = frozenset({EdgeKind.CALLS, EdgeKind.IMPORTS, EdgeKind.SOURCES, EdgeKind.INVOKES})

_VOTING_KIND_TEXT = frozenset(kind.value for kind in VOTING_EDGE_KINDS)


def rank(names: Iterable[str], links: Iterable[tuple[str, str, str, int]]) -> dict[str, float]:
    """The rank of each qualified name in *names*, from *links* of ``(source, target, kind, count)``.

    *count* is how many edges of *kind* run from *source* to *target*; a pair
    may appear more than once and its counts add. Only the kinds in
    :data:`VOTING_EDGE_KINDS` count (*kind* is the edge kind's text or member).
    An empty *names* gives an empty result.
    """
    vertices = sorted(set(names))
    if not vertices:
        return {}
    position = {name: index for index, name in enumerate(vertices)}
    weights: collections.Counter[tuple[int, int]] = collections.Counter()
    for source, target, kind, count in links:
        if str(kind) not in _VOTING_KIND_TEXT or source == target or count <= 0:
            continue
        s, t = position.get(source), position.get(target)
        if s is not None and t is not None:
            weights[(s, t)] += count

    size = len(vertices)
    outgoing: list[list[tuple[int, int]]] = [[] for _ in range(size)]
    for (s, t), count in sorted(weights.items()):
        outgoing[s].append((t, count))
    out_weight = [sum(count for _, count in targets) for targets in outgoing]
    dangling = [index for index in range(size) if not outgoing[index]]

    scores = [1.0 / size] * size
    for _ in range(ITERATIONS):
        spread = DAMPING * sum(scores[index] for index in dangling) / size
        following = [(1.0 - DAMPING) / size + spread] * size
        for s, targets in enumerate(outgoing):
            if targets:
                share = DAMPING * scores[s] / out_weight[s]
                for t, count in targets:
                    following[t] += share * count
        scores = following
    return dict(zip(vertices, scores, strict=True))


def rank_edges(names: Iterable[str], edges: Iterable[Edge]) -> dict[str, float]:
    """:func:`rank` of *names* with each of *edges* as one link."""
    return rank(names, ((edge.source, edge.target, edge.kind.value, 1) for edge in edges))


def ordered(ranks: Mapping[str, float]) -> list[tuple[str, float]]:
    """*ranks* as ``(qualified_name, rank)`` pairs, highest rank first, a tie broken by qualified name."""
    return sorted(ranks.items(), key=lambda item: (-item[1], item[0]))
