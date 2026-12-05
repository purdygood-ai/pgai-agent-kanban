"""
test_codegraph_rank.py
======================
Unit tests for pgai_agent_kanban.codegraph.rank — the PageRank-style rank of
a code graph's nodes:

  - A definition that is the target of several calls edges ranks above one
    that is the target of none; each of calls, imports, sources and invokes
    votes, and defines and tests edges change no rank at all.
  - The ranks are deterministic: the same names and edges in any order, as
    edges or as counted links, give bit-identical ranks, and ordered() breaks
    a tie by qualified name.
  - The ranks of a graph sum to 1; an empty graph has none; a self-reference,
    a non-positive count and an edge to a name outside the graph are left out.
  - The walk takes exactly ITERATIONS steps with damping DAMPING: no steps
    leaves the even start.

Every graph is built in memory from Edge records.
"""

from __future__ import annotations

import math
import random

import pytest

from pgai_agent_kanban.codegraph import rank as rank_module
from pgai_agent_kanban.codegraph.model import Edge, EdgeKind
from pgai_agent_kanban.codegraph.rank import DAMPING, ITERATIONS, VOTING_EDGE_KINDS, ordered, rank, rank_edges

# A small graph: three callers of pkg.popular, nothing calls pkg.lonely.
_NAMES = ["pkg", "pkg.a", "pkg.b", "pkg.c", "pkg.popular", "pkg.lonely", "tests.test_pkg"]


def _edge(source: str, target: str, kind: EdgeKind | str = EdgeKind.CALLS, line: int = 1) -> Edge:
    return Edge(source, target, kind, line, True, "pkg.py")


_CALLS = [
    _edge("pkg.a", "pkg.popular"),
    _edge("pkg.b", "pkg.popular"),
    _edge("pkg.c", "pkg.popular"),
    _edge("pkg.lonely", "pkg.a"),
]


def test_the_target_of_several_calls_ranks_above_the_target_of_none():
    ranks = rank_edges(_NAMES, _CALLS)
    assert ranks["pkg.popular"] > ranks["pkg.lonely"]
    assert ordered(ranks)[0][0] == "pkg.popular"


@pytest.mark.parametrize("kind", sorted(VOTING_EDGE_KINDS))
def test_each_reference_kind_votes_for_its_target(kind):
    without = rank_edges(["x", "y"], [])
    with_vote = rank_edges(["x", "y"], [_edge("x", "y", kind)])
    assert with_vote["y"] > without["y"]
    assert with_vote["y"] > with_vote["x"]


def test_the_voting_kinds_are_the_four_reference_kinds():
    assert VOTING_EDGE_KINDS == {EdgeKind.CALLS, EdgeKind.IMPORTS, EdgeKind.SOURCES, EdgeKind.INVOKES}


@pytest.mark.parametrize("kind", [EdgeKind.DEFINES, EdgeKind.TESTS])
def test_defines_and_tests_edges_change_no_rank(kind):
    extra = [_edge("pkg", name, kind) for name in _NAMES if name != "pkg"]
    extra += [_edge("tests.test_pkg", "pkg.lonely", kind), _edge("tests.test_pkg", "pkg.lonely", kind, 9)]
    assert rank_edges(_NAMES, _CALLS + extra) == rank_edges(_NAMES, _CALLS)


def test_the_same_graph_in_any_order_gives_bit_identical_ranks():
    expected = rank_edges(_NAMES, _CALLS)
    shuffler = random.Random(7)
    for _ in range(5):
        names, edges = list(_NAMES), list(_CALLS)
        shuffler.shuffle(names)
        shuffler.shuffle(edges)
        assert rank_edges(names, edges) == expected


def test_counted_links_rank_the_same_as_the_edges_they_count():
    edges = [*_CALLS, _edge("pkg.a", "pkg.popular", line=5), _edge("pkg", "pkg.b", EdgeKind.IMPORTS)]
    links = [
        ("pkg.a", "pkg.popular", "calls", 2),
        ("pkg.b", "pkg.popular", "calls", 1),
        ("pkg.c", "pkg.popular", "calls", 1),
        ("pkg.lonely", "pkg.a", "calls", 1),
        ("pkg", "pkg.b", "imports", 1),
    ]
    assert rank(_NAMES, links) == rank_edges(_NAMES, edges)


def test_more_edges_to_the_same_target_carry_more_weight():
    once = rank(["s", "t", "u"], [("s", "t", "calls", 1), ("s", "u", "calls", 1)])
    thrice = rank(["s", "t", "u"], [("s", "t", "calls", 3), ("s", "u", "calls", 1)])
    assert once["t"] == once["u"]
    assert thrice["t"] > thrice["u"]


def test_ties_order_by_qualified_name():
    # Two leaves called by one caller each: a symmetric graph, so the leaves tie and the callers tie.
    names = ["z.leaf", "a.leaf", "m.caller", "b.caller"]
    ranks = rank_edges(names, [_edge("m.caller", "z.leaf"), _edge("b.caller", "a.leaf")])
    assert ranks["z.leaf"] == ranks["a.leaf"] and ranks["m.caller"] == ranks["b.caller"]
    assert [name for name, _ in ordered(ranks)] == ["a.leaf", "z.leaf", "b.caller", "m.caller"]


def test_ranks_sum_to_one_and_an_empty_graph_has_none():
    assert math.isclose(sum(rank_edges(_NAMES, _CALLS).values()), 1.0)
    assert rank_edges([], []) == {}


def test_self_references_unknown_names_and_empty_counts_are_left_out():
    plain = rank(["x", "y"], [("x", "y", "calls", 1)])
    noisy = rank(
        ["x", "y", "x"],
        [
            ("x", "y", "calls", 1),
            ("y", "y", "calls", 4),
            ("x", "elsewhere", "calls", 2),
            ("elsewhere", "x", "calls", 2),
            ("y", "x", "calls", 0),
        ],
    )
    assert noisy == plain


def test_the_walk_takes_the_fixed_step_count(monkeypatch):
    assert 0 < DAMPING < 1 and isinstance(ITERATIONS, int) and ITERATIONS > 0
    monkeypatch.setattr(rank_module, "ITERATIONS", 0)
    assert set(rank_edges(_NAMES, _CALLS).values()) == {1 / len(_NAMES)}
