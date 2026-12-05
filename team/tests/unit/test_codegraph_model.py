"""
test_codegraph_model.py
=======================
Unit tests for pgai_agent_kanban.codegraph.model — the code graph's records:

  - The node kinds, edge kinds, confidence values and graph states are exactly
    the vocabularies the graph is defined over, and an unknown value is
    refused naming the accepted set.
  - Node and edge records carry the fields the graph's definitions list (a
    node's signature and doc are optional and empty by default, so the
    seven-field constructor still works), and every record, the doc-link
    records included, survives to_dict()/from_dict(), ignoring keys it does
    not declare.
  - Confidence renders and parses ``clean``, ``error-nodes(N)`` and
    ``unparsed``, reading liberally and refusing what it cannot read.
  - The census reports coverage per language and round-trips through a dict,
    each language's reason included; a census recorded without that field
    reads it as empty.
  - is_test_path() marks files under a tests directory or named test_*/*_test.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from pgai_agent_kanban.codegraph.model import (
    CLEAN,
    UNPARSED,
    Census,
    Confidence,
    ConfidenceKind,
    DocFile,
    DocMention,
    Edge,
    EdgeKind,
    FileRecord,
    GraphState,
    LanguageCoverage,
    LanguageSize,
    Node,
    NodeKind,
    StateVerdict,
    TestSize,
    UnresolvedMention,
    is_test_path,
)


def _node(**overrides) -> Node:
    fields = dict(
        kind="function",
        name="parse",
        qualified_name="pkg.mod.parse",
        file="pkg/mod.py",
        line_start=3,
        line_end=9,
        language="python",
    )
    fields.update(overrides)
    return Node(**fields)


def _edge(**overrides) -> Edge:
    fields = dict(
        source="pkg.mod.main", target="pkg.mod.parse", kind="calls", line=12, resolved=True, file="pkg/mod.py"
    )
    fields.update(overrides)
    return Edge(**fields)


# ---------------------------------------------------------------------------
# Vocabularies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("enum_cls", "expected"),
    [
        (NodeKind, ["file", "module", "script", "function", "method", "class", "test", "external"]),
        (EdgeKind, ["defines", "calls", "imports", "sources", "invokes", "tests"]),
        (GraphState, ["available", "partial", "unavailable"]),
        (ConfidenceKind, ["clean", "error-nodes", "unparsed"]),
    ],
)
def test_vocabulary_is_exactly_the_defined_set(enum_cls, expected):
    assert [member.value for member in enum_cls] == expected


def test_node_refuses_an_unknown_kind_naming_the_accepted_kinds():
    with pytest.raises(ValueError, match=r"node kind 'lambda' is not one of: file, module, .*external"):
        _node(kind="lambda")


def test_edge_refuses_an_unknown_kind_naming_the_accepted_kinds():
    with pytest.raises(ValueError, match=r"edge kind 'uses' is not one of: defines, calls, .*tests"):
        _edge(kind="uses")


def test_state_verdict_coerces_text_and_refuses_unknown_states():
    verdict = StateVerdict("partial", "rust is not indexed", "languages_uncovered")
    assert verdict.state is GraphState.PARTIAL
    assert verdict.to_dict() == {"state": "partial", "reason": "rust is not indexed", "rule": "languages_uncovered"}
    assert StateVerdict.from_dict(json.loads(json.dumps(verdict.to_dict()))) == verdict
    assert StateVerdict("available", "ok").rule == ""
    with pytest.raises(ValueError, match="graph state 'degraded'"):
        StateVerdict("degraded", "x")


# ---------------------------------------------------------------------------
# Node and edge fields
# ---------------------------------------------------------------------------


def test_node_carries_the_defined_fields():
    names = [f.name for f in dataclasses.fields(Node)]
    assert names == [
        "kind",
        "name",
        "qualified_name",
        "file",
        "line_start",
        "line_end",
        "language",
        "signature",
        "doc",
    ]


def test_a_node_built_from_the_seven_required_fields_has_an_empty_signature_and_doc():
    node = Node("function", "area", "m.area", "m.py", 1, 2, "python")
    assert (node.signature, node.doc) == ("", "")
    without_them = {key: value for key, value in node.to_dict().items() if key not in ("signature", "doc")}
    assert Node.from_dict(without_them) == node


def test_edge_carries_the_defined_fields_and_its_owning_file():
    names = [f.name for f in dataclasses.fields(Edge)]
    assert names[:5] == ["source", "target", "kind", "line", "resolved"]
    assert "file" in names


def test_node_kind_text_is_coerced_to_the_enum():
    assert _node(kind="method").kind is NodeKind.METHOD


def test_edge_resolved_is_a_bool():
    assert _edge(resolved=0).resolved is False


@pytest.mark.parametrize(
    "record",
    [
        _node(),
        _node(kind="external", name="curl", qualified_name="curl", file="run.sh", language="bash"),
        _node(signature="def area(w, h)", doc="The area of a box."),
        _edge(),
        _edge(kind="sources", target="lib/common.sh", resolved=False),
        FileRecord("a/b.py", "python", "ab" * 32, 10, 7, False, "python_ast", Confidence.from_error_count(2)),
        FileRecord("main.rs", "rust", "cd" * 32, 40, 30, False, None, UNPARSED),
        DocFile("docs/guide.md", "ef" * 32, 12),
        DocMention("docs/guide.md", 4, "geometry.area", "shapes.geometry.area", "shapes/geometry.py", 3),
        UnresolvedMention("docs/guide.md", 9, "scripts/gone.sh"),
    ],
    ids=[
        "node",
        "external-node",
        "described-node",
        "edge",
        "unresolved-edge",
        "covered-file",
        "uncovered-file",
        "doc-file",
        "doc-mention",
        "unresolved-mention",
    ],
)
def test_record_round_trips_through_json_and_ignores_unknown_keys(record):
    data = json.loads(json.dumps(record.to_dict()))
    data["added_by_a_newer_build"] = "ignored"
    assert type(record).from_dict(data) == record


def test_file_record_covered_follows_its_extractor():
    assert FileRecord("x.py", "python", "0" * 64, 1, 1, False, "python_ast").covered
    assert not FileRecord("x.rs", "rust", "0" * 64, 1, 1, False, None, UNPARSED).covered


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("confidence", "text"),
    [(CLEAN, "clean"), (UNPARSED, "unparsed"), (Confidence(ConfidenceKind.ERROR_NODES, 4), "error-nodes(4)")],
)
def test_confidence_renders_its_canonical_text_and_parses_it_back(confidence, text):
    assert str(confidence) == text
    assert Confidence.parse(text) == confidence


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("  Clean ", CLEAN),
        ("UNPARSED\t", UNPARSED),
        ("error_nodes( 3 )", Confidence(ConfidenceKind.ERROR_NODES, 3)),
        ("Error-Nodes(12)", Confidence(ConfidenceKind.ERROR_NODES, 12)),
        ("error-nodes(0)", CLEAN),
    ],
)
def test_confidence_parse_is_liberal(text, expected):
    assert Confidence.parse(text) == expected


@pytest.mark.parametrize("text", ["", "dirty", "error-nodes()", "error-nodes(-1)", "error-nodes(x)"])
def test_confidence_parse_refuses_unknown_text(text):
    with pytest.raises(ValueError, match="clean, error-nodes"):
        Confidence.parse(text)


def test_confidence_from_error_count():
    assert Confidence.from_error_count(0) is CLEAN
    assert str(Confidence.from_error_count(5)) == "error-nodes(5)"
    with pytest.raises(ValueError, match="negative"):
        Confidence.from_error_count(-1)


@pytest.mark.parametrize(
    ("kind", "regions"),
    [(ConfidenceKind.ERROR_NODES, 0), (ConfidenceKind.CLEAN, 2), (ConfidenceKind.UNPARSED, 1)],
)
def test_confidence_refuses_a_region_count_that_contradicts_its_kind(kind, regions):
    with pytest.raises(ValueError):
        Confidence(kind, regions)


def test_file_record_reads_confidence_text():
    record = FileRecord("x.sh", "bash", "0" * 64, 3, 2, False, "bash", "error-nodes(1)")
    assert record.confidence == Confidence(ConfidenceKind.ERROR_NODES, 1)


# ---------------------------------------------------------------------------
# Census
# ---------------------------------------------------------------------------


def _census() -> Census:
    return Census(
        commit="0123abcd",
        coverage=(
            LanguageCoverage("python", 9, 0, "python_ast"),
            LanguageCoverage("bash", 3, 0, "patterns"),
            LanguageCoverage("rust", 0, 4),
        ),
        sizes=(LanguageSize("python", 9, 900, 700), LanguageSize("bash", 3, 120, 90), LanguageSize("rust", 4, 80, 60)),
        tests=TestSize(files=2, lines=150, functions=11),
        bash_mode="patterns",
    )


def test_census_reports_coverage_per_language():
    census = _census()
    assert census.coverage_for("python").coverage_pct == 100.0
    assert census.coverage_for("rust").coverage_pct == 0.0
    assert census.coverage_for("go") is None
    assert census.uncovered_languages() == ("rust",)


def test_census_totals_and_main_language():
    census = _census()
    assert (census.covered_files, census.total_files) == (12, 16)
    assert census.coverage_pct == 75.0
    assert census.main_language() == "python"
    assert census.size_for("bash") == LanguageSize("bash", 3, 120, 90)
    assert census.size_for("go") is None


@pytest.mark.parametrize(
    ("sizes", "main"),
    [
        ((), None),
        ((LanguageSize("go", 2, 50, 40), LanguageSize("bash", 5, 50, 40)), "bash"),
        ((LanguageSize("ruby", 2, 50, 40), LanguageSize("go", 2, 50, 40)), "go"),
    ],
    ids=["no-source", "tie-goes-to-more-files", "then-to-the-first-name"],
)
def test_main_language_has_the_most_code_lines_and_breaks_ties(sizes, main):
    assert Census(commit="", sizes=sizes).main_language() == main


def test_an_empty_census_is_fully_covered():
    assert Census(commit="").coverage_pct == 100.0


def test_language_coverage_percent_of_a_partly_covered_language():
    assert LanguageCoverage("bash", 3, 1).coverage_pct == 75.0
    assert LanguageCoverage("bash", 0, 0).coverage_pct == 100.0


def test_census_round_trips_through_json():
    census = _census()
    assert Census.from_dict(json.loads(json.dumps(census.to_dict()))) == census


def test_a_language_reason_round_trips_and_a_census_recorded_without_one_reads_it_as_empty():
    census = dataclasses.replace(_census(), coverage=(LanguageCoverage("c", 0, 4, "", "language pack not installed"),))
    data = json.loads(json.dumps(census.to_dict()))
    assert data["coverage"][0]["reason"] == "language pack not installed"
    assert Census.from_dict(data) == census
    del data["coverage"][0]["reason"]
    assert Census.from_dict(data).coverage == (LanguageCoverage("c", 0, 4, ""),)
    assert Census.from_dict(data).coverage[0].reason == ""


def test_census_from_an_empty_dict_is_an_empty_census():
    assert Census.from_dict({}) == Census(commit="")


# ---------------------------------------------------------------------------
# is_test_path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/unit/helpers.py", True),
        ("pkg/test/data.sh", True),
        ("test_parser.py", True),
        ("src/parser_test.go", True),
        ("scripts/test_run.sh", True),
        ("src/Tests/Thing.cs", True),
        ("src/parser.py", False),
        ("src/testing/runner.py", False),
        ("src/latest.py", False),
        ("tests", False),
        ("", False),
    ],
)
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected
