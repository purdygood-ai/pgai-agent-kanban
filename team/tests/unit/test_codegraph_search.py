"""
test_codegraph_search.py
========================
Unit tests for pgai_agent_kanban.codegraph.search — the definitions whose name
or qualified name contains every word of a text:

  - On the Python-plus-bash fixture, built once with the trigram index and once
    without, the text form of a search matches the golden files (the default
    limit and limit 3), and a limit of 3 on five matches shows three, reports 2
    cut and ends with ``more: 2 not shown`` and the coverage line.
  - A whole name lists that definition first; a name's beginning lists it
    before a definition that only contains the text; a second word removes the
    hits that lack it and keeps the rest in the same order; changing the text's
    ASCII letter case changes nothing for a name, and for a qualified name
    lists that definition first and prints the same lines and JSON at every
    limit, even when two qualified names differ only in case.
  - The same root built with and without the trigram index gives the same
    result and the same lines for texts of one, two, three and ten characters.
  - kinds [class] gives only classes and kinds [class, function] both; no
    external or file node is ever a hit, though search_symbols returns them.
  - A text no listed definition matches answers not_indexed with where's
    reason, matches, gap and suggestions for the same text, and prints what a
    where miss prints; definitions the kinds filter removes answer the same
    shape with a reason naming the kinds asked.
  - Blank text, kind nonsense and a limit outside 1-200 are refused naming the
    value, before any graph is opened.
  - An unavailable graph answers unavailable and builds nothing; a root with
    no graph answers not_built with the build command. A search writes nothing
    to the graph, and every result is plain JSON data.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/ in
tmp_path, and the kanban root is a throwaway directory under tmp_path. A store
without the trigram index is built by making the host's FTS5 trigram check
answer no for the build.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sqlite3

import pytest

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import builder, query, search
from pgai_agent_kanban.codegraph import store as store_module
from pgai_agent_kanban.codegraph.model import Node, NodeKind
from pgai_agent_kanban.codegraph.store import SEARCH_FTS5, SEARCH_LIKE, GraphStore, fts5_trigram_available

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_GOLDEN = _FIXTURES / "golden"
_PROJECT = "sample"
_COVERAGE = "coverage: python 100% bash 100%"


def _host_has_fts() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        return fts5_trigram_available(conn)
    finally:
        conn.close()


_MODES = [
    pytest.param(
        SEARCH_FTS5,
        marks=pytest.mark.skipif(not _host_has_fts(), reason="host SQLite lacks FTS5 with the trigram tokenizer"),
    ),
    SEARCH_LIKE,
]


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """Point the modules at a throwaway kanban root, and keep git from finding a repository above tmp_path."""
    kanban = tmp_path / "kanban"
    (kanban / "projects" / _PROJECT).mkdir(parents=True)
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    return tmp_path / "kanban"


def _copy(tmp_path: pathlib.Path, name: str, fixture: str = "pybash") -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / fixture, root)
    return root


def _build(monkeypatch, root: pathlib.Path, kanban: pathlib.Path, mode: str) -> None:
    """Build *root*'s graph from nothing with the trigram index (``fts5``) or without it (``like``)."""
    with monkeypatch.context() as patch:
        if mode == SEARCH_LIKE:
            patch.setattr(store_module, "fts5_trigram_available", lambda conn: False)
        assert builder.rebuild(_PROJECT, root, kanban_root=kanban).built
    with GraphStore(_graph_path(root, kanban)) as built:
        assert built.search_mode == mode


def _graph_path(root: pathlib.Path, kanban: pathlib.Path) -> pathlib.Path:
    return builder.locate(_PROJECT, root, kanban_root=kanban).graph_path


@pytest.fixture(params=_MODES)
def pybash(request, monkeypatch, tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture, built in each store mode in turn."""
    root = _copy(tmp_path, "pybash")
    _build(monkeypatch, root, kanban, request.param)
    return root


def _search(text: str, root: pathlib.Path, kanban: pathlib.Path, **kwargs) -> dict:
    return search.search(_PROJECT, text, root=root, kanban_root=kanban, **kwargs)


def _names(text: str, root: pathlib.Path, kanban: pathlib.Path, **kwargs) -> list[str]:
    return [hit["qualified_name"] for hit in _search(text, root, kanban, **kwargs)["hits"]]


def _text(result: dict) -> str:
    """The lines as a command line prints them, each ending in a newline."""
    return "".join(line + "\n" for line in search.search_lines(result))


def _project_cfg(kanban: pathlib.Path, text: str) -> None:
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(text, encoding="utf-8")


# -- the golden lines and the limit ---------------------------------------------------


def test_the_search_lines_match_the_golden_and_end_with_the_coverage_line(pybash, kanban):
    result = _search("rect", pybash, kanban)
    assert result["outcome"] == query.Outcome.ANSWERED.value
    assert (result["question"], result["subject"], result["depth"]) == ("search", "rect", None)
    assert _text(result) == (_GOLDEN / "pybash-search-rect.txt").read_text(encoding="utf-8")
    assert (result["limit"], result["not_shown"], result["complete"]) == (search.DEFAULT_LIMIT, 0, True)
    assert result["kinds"] == list(search.LISTED_KINDS)


def test_limit_3_on_five_matches_shows_three_and_reports_two_cut(pybash, kanban):
    assert len(_search("rect", pybash, kanban)["hits"]) == 5
    result = _search("rect", pybash, kanban, limit=3)
    assert (len(result["hits"]), result["not_shown"], result["limit"]) == (3, 2, 3)
    assert search.search_lines(result)[-2:] == ["more: 2 not shown", _COVERAGE]
    assert _text(result) == (_GOLDEN / "pybash-search-rect-limit-3.txt").read_text(encoding="utf-8")


def test_the_json_hits_are_the_text_lines_in_the_same_order(pybash, kanban):
    result = _search("e", pybash, kanban, limit=4)
    lines = search.search_lines(result)
    assert len(lines) == len(result["hits"]) + 2
    for hit, line in zip(result["hits"], lines, strict=False):
        assert line.startswith(f"{hit['kind']} {hit['qualified_name']} {hit['file']}:{hit['line']}")
        assert line.endswith(hit["signature"])
    assert result["matches"] == result["hits"]
    assert json.loads(json.dumps(result)) == result


# -- match and order --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, first",
    [("Rectangle", ["shapes.geometry.Rectangle"]), ("describe", ["shapes.report.describe"])],
)
def test_a_whole_name_lists_that_definition_first(pybash, kanban, text, first):
    assert _names(text, pybash, kanban)[: len(first)] == first


def test_a_names_beginning_lists_it_before_a_definition_that_only_contains_the_text(pybash, kanban):
    names = _names("peri", pybash, kanban)
    contains_only = names.index("tests.test_geometry.test_rectangle_perimeter")
    assert names.index("shapes.geometry.perimeter") < contains_only
    assert names.index("shapes.geometry.Rectangle.perimeter") < contains_only


@pytest.mark.parametrize("first, second", [("rect", "peri"), ("e", "area"), ("sh", "main"), ("re", "GEOM")])
def test_a_second_word_removes_the_hits_that_lack_it_and_keeps_the_order(pybash, kanban, first, second):
    one_word = _search(first, pybash, kanban, limit=search.MAX_LIMIT)["hits"]
    word = second.lower()
    expected = [hit for hit in one_word if word in hit["name"].lower() or word in hit["qualified_name"].lower()]
    assert expected, "the second word keeps at least one hit"
    assert len(expected) < len(one_word), "the second word removes at least one hit"
    assert _search(f"{first} {second}", pybash, kanban, limit=search.MAX_LIMIT)["hits"] == expected


@pytest.mark.parametrize("text", ["rect", "Rect peri", "area", "test_", "rectangle"])
def test_changing_the_texts_ascii_letter_case_changes_nothing(pybash, kanban, text):
    expected = search.search_lines(_search(text, pybash, kanban))
    for spelling in (text.upper(), text.lower(), text.swapcase()):
        assert search.search_lines(_search(spelling, pybash, kanban)) == expected, spelling


def _assert_every_case_gives_the_same_output(text: str, root: pathlib.Path, kanban: pathlib.Path) -> None:
    """Upper, lower and swapped case of *text* print the same lines and JSON as *text* at every limit.

    ``subject`` and ``reason`` repeat the text as given, so they are compared with that spelling put back.
    """
    total = len(_search(text, root, kanban, limit=search.MAX_LIMIT)["hits"])
    for limit in range(1, total + 2):
        expected = _search(text, root, kanban, limit=limit)
        for spelling in (text.upper(), text.lower(), text.swapcase()):
            result = _search(spelling, root, kanban, limit=limit)
            assert result["subject"] == spelling
            assert _text(result) == _text(expected), (spelling, limit)
            restored = dict(result, subject=text, reason=result["reason"].replace(spelling, text, 1))
            assert json.dumps(restored, indent=2) == json.dumps(expected, indent=2), (spelling, limit)


@pytest.mark.parametrize(
    "text, first",
    [
        ("shapes.geometry", "shapes.geometry"),
        ("shapes.geometry.Rectangle", "shapes.geometry.Rectangle"),
        ("shapes.geometry.rectangle", "shapes.geometry.Rectangle"),
        ("shapes.report", "shapes.report"),
    ],
)
def test_a_qualified_name_in_any_case_lists_that_definition_first_and_prints_the_same(pybash, kanban, text, first):
    for spelling in (text, text.upper(), text.swapcase()):
        assert _names(spelling, pybash, kanban, limit=1) == [first], spelling
    _assert_every_case_gives_the_same_output(text, pybash, kanban)


@pytest.mark.parametrize("mode", _MODES)
def test_qualified_names_that_differ_only_in_case_keep_one_order_for_every_case(monkeypatch, tmp_path, kanban, mode):
    root = tmp_path / "cased"
    root.mkdir()
    (root / "pair.py").write_text("class Foo:\n    pass\n\n\ndef foo():\n    pass\n", encoding="utf-8")
    _build(monkeypatch, root, kanban, mode)
    assert sorted(_names("pair.foo", root, kanban)[:2]) == ["pair.Foo", "pair.foo"]
    _assert_every_case_gives_the_same_output("pair.foo", root, kanban)


# -- both store modes -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["a", "E", "re", "Ar", "are", "REC", "Rectangle.", "_rectangle", "rect peri", "sh MAIN", "zz", "nothing_at"],
)
@pytest.mark.skipif(not _host_has_fts(), reason="host SQLite lacks FTS5 with the trigram tokenizer")
def test_the_same_root_with_and_without_the_trigram_index_gives_the_same_answer(monkeypatch, tmp_path, kanban, text):
    root = _copy(tmp_path, "pybash")
    answers = []
    for mode in (SEARCH_FTS5, SEARCH_LIKE):
        _build(monkeypatch, root, kanban, mode)
        for kwargs in ({}, {"limit": 2}, {"kinds": ["function", "test"]}):
            result = _search(text, root, kanban, **kwargs)
            answers.append((mode, kwargs, result, search.search_lines(result)))
    indexed, scanned = answers[:3], answers[3:]
    for (_, kwargs, result, lines), (_, _, like_result, like_lines) in zip(indexed, scanned, strict=True):
        assert like_result == result, kwargs
        assert like_lines == lines, kwargs


# -- listed kinds ---------------------------------------------------------------------------


def test_kinds_class_gives_only_classes_and_class_function_gives_both(pybash, kanban):
    classes = _search("re", pybash, kanban, kinds=["class"])
    assert {hit["kind"] for hit in classes["hits"]} == {"class"}
    assert classes["kinds"] == ["class"]
    both = _search("re", pybash, kanban, kinds=["function", "class"])
    assert {hit["kind"] for hit in both["hits"]} == {"class", "function"}
    assert both["kinds"] == ["function", "class"]
    every = _search("re", pybash, kanban)["hits"]
    assert both["hits"] == [hit for hit in every if hit["kind"] in {"class", "function"}]


def test_a_kind_is_read_with_its_ends_stripped_and_case_ignored(pybash, kanban):
    assert _search("re", pybash, kanban, kinds=" Class ")["kinds"] == ["class"]


def test_no_external_or_file_node_is_ever_a_hit(pybash, kanban):
    with GraphStore(_graph_path(pybash, kanban)) as stored:
        stored.add_nodes(
            [Node(NodeKind.FILE, "area_notes.txt", "docs/area_notes.txt", "docs/area_notes.txt", 1, 3, "")]
        )
        kinds = {node.kind for node in stored.search_symbols("area", limit=None)}
    assert {NodeKind.EXTERNAL, NodeKind.FILE} <= kinds, "search_symbols returns both, so the filter is exercised"
    for text in ("area", "a", "area_notes"):
        hits = _search(text, pybash, kanban, limit=search.MAX_LIMIT)["hits"]
        assert all(hit["kind"] in search.LISTED_KINDS for hit in hits), text
    # Matching only a file node is no match at all, not a match of another kind.
    only_file = _search("area_notes", pybash, kanban)
    assert only_file["reason"] == query.where(_PROJECT, "area_notes", root=pybash, kanban_root=kanban)["reason"]


# -- no match ----------------------------------------------------------------------------------

_MISS_FIELDS = ("reason", "matches", "gap", "suggestions", "complete")


@pytest.mark.parametrize("fixture, text", [("pybash", "nothing_here"), ("pybash", "rect zzz"), ("pybash", "print")])
def test_a_text_with_no_match_answers_what_where_answers(monkeypatch, tmp_path, kanban, fixture, text):
    root = _copy(tmp_path, fixture, fixture)
    _build(monkeypatch, root, kanban, SEARCH_LIKE)
    _assert_where_miss(text, root, kanban)


def test_a_miss_in_a_partial_graph_names_the_mentions_where_names(tmp_path, kanban):
    root = _copy(tmp_path, "mixed", "mixed")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _assert_where_miss("audit_levels", root, kanban)
    assert result["gap"]["mentions"], "the uncovered file mentions the name"


def _assert_where_miss(text: str, root: pathlib.Path, kanban: pathlib.Path) -> dict:
    result = _search(text, root, kanban)
    where = query.where(_PROJECT, text, root=root, kanban_root=kanban)
    assert result["outcome"] == where["outcome"] == query.Outcome.NOT_INDEXED.value
    assert {field: result[field] for field in _MISS_FIELDS} == {field: where[field] for field in _MISS_FIELDS}
    assert (result["hits"], result["not_shown"]) == ([], 0)
    assert search.search_lines(result) == cli._question_lines(where)
    return result


def test_definitions_the_kinds_remove_answer_not_indexed_naming_the_kinds(pybash, kanban):
    result = _search("rect", pybash, kanban, kinds=["function", "module"])
    miss = query.where(_PROJECT, "rect", root=pybash, kanban_root=kanban)
    assert result["outcome"] == query.Outcome.NOT_INDEXED.value
    assert result["reason"] == "no function or module matches rect; 5 definitions of other kinds do"
    assert set(result) == set(_search("nothing_here", pybash, kanban))
    assert (result["gap"], result["suggestions"]) == (miss["gap"], miss["suggestions"])
    assert search.search_lines(result)[0] == f"not indexed: {result['reason']}"


# -- refusals ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, named",
    [
        ({"text": ""}, "''"),
        ({"text": "   "}, "'   '"),
        ({"text": "rect", "kinds": ["nonsense"]}, "'nonsense'"),
        ({"text": "rect", "kinds": ["class", "external"]}, "'external'"),
        ({"text": "rect", "kinds": "file"}, "'file'"),
        ({"text": "rect", "limit": 0}, "0"),
        ({"text": "rect", "limit": 201}, "201"),
        ({"text": "rect", "limit": "many"}, "'many'"),
        ({"text": "rect", "limit": True}, "True"),
        ({"text": "rect", "limit": 2.5}, "2.5"),
    ],
)
def test_a_blank_text_an_unlisted_kind_and_a_limit_outside_1_to_200_are_refused(tmp_path, kanban, kwargs, named):
    root = _copy(tmp_path, "pybash")  # never built: the refusal comes before any graph is opened
    with pytest.raises(ValueError) as refused:
        search.search(_PROJECT, root=root, kanban_root=kanban, **kwargs)
    message = str(refused.value)
    assert named in message
    if "kinds" in kwargs:
        assert ", ".join(search.LISTED_KINDS) in message
    elif "limit" in kwargs:
        assert "from 1 to 200" in message
    else:
        assert "blank" in message


@pytest.mark.parametrize("limit, used", [(" 5 ", 5), (1, 1), (200, 200)])
def test_a_limit_from_1_to_200_is_accepted_and_a_digit_string_too(pybash, kanban, limit, used):
    assert _search("a", pybash, kanban, limit=limit)["limit"] == used


# -- a graph that cannot answer, and reading only ---------------------------------------------------


def test_an_unavailable_graph_answers_unavailable_and_builds_nothing(tmp_path, kanban):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    root = _copy(tmp_path, "pybash")
    result = _search("rect", root, kanban, limit=3)
    assert (result["outcome"], result["hits"], result["not_shown"], result["limit"]) == ("unavailable", [], 0, 3)
    lines = search.search_lines(result)
    assert lines[0].startswith("unavailable: ") and "enabled = false" in lines[0]
    assert lines[-1] == _COVERAGE
    assert not _graph_path(root, kanban).exists()


def test_a_root_with_no_graph_answers_not_built_with_the_build_command(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    result = _search("rect", root, kanban)
    assert result["outcome"] == query.Outcome.NOT_BUILT.value
    lines = search.search_lines(result)
    assert lines[0].startswith("not built: ") and lines[1].startswith("build it: ") and lines[1].endswith(" refresh")
    assert len(lines) == 3


def test_a_search_writes_nothing_to_the_graph(pybash, kanban):
    graph = _graph_path(pybash, kanban)
    before = hashlib.sha256(graph.read_bytes()).hexdigest()
    for text in ("rect", "a", "nothing_here"):
        _search(text, pybash, kanban)
    assert hashlib.sha256(graph.read_bytes()).hexdigest() == before
