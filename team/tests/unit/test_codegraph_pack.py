"""
test_codegraph_pack.py
======================
Unit tests for pgai_agent_kanban.codegraph.pack — the context pack:

  - ``--symbol area`` on the Python-plus-bash fixture matches the golden file
    byte for byte: each definition's header line and signature, doc line,
    direct callers, callees and tests, then the coverage line.
  - The same names in any order, repeated, or after a second cold build of an
    identical copy give byte-identical output.
  - A file names every definition it holds (what ``file`` lists) within the
    budget; a definition two names reach is one entry. Under a smaller
    budget the output stays within it and keeps the highest-ranked entries
    whole, in rank order.
  - The printed line count never exceeds the budget, the coverage line kept
    last and the ``not indexed:`` line next. The budget comes from the
    argument, else a positive ``pack_budget_lines``, else 150; a budget that
    is not a whole number of at least 1, no name at all, or a blank name
    raises ValueError.
  - An unknown symbol and a file the graph does not read are listed under
    ``not indexed`` with their reasons; when no name is indexed the outcome is
    ``not_indexed``. Two symbols and two files all reach the answer.
  - A hit line names at most RELATION_LIMIT hits, then ``and N more``; the
    JSON keeps every hit.
  - On the fixture whose docs mention definitions, ``--symbol
    tools/deploy.sh`` matches its golden file: a ``docs:`` line after
    ``tests:`` naming each mention's doc path and line, by path then line,
    and a ``docs`` list in the JSON entry. An entry no doc mentions has no
    ``docs:`` line and no ``docs`` key. A doc line holding two mentions is
    named once while the JSON keeps both, and the line names at most
    RELATION_LIMIT places. With ``doc_links = false``, or a doc pass that
    failed, no entry carries a mention and the pack is the docs-on pack less
    its ``docs:`` lines and keys. Under any budget the ``docs:`` line counts
    as one of its entry's lines: the output never exceeds the budget, the
    coverage line stays last and entries are kept whole.
  - With read permission removed from every source file after the build, the
    pack still matches the golden: it reads only what the graph stored.
  - The JSON entries are the text's entries, in the same order.
  - An unavailable graph answers ``unavailable`` and builds nothing; a root
    with no graph answers ``not_built``.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/ in
tmp_path, and the kanban root is a throwaway directory under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import shutil

import pytest

from pgai_agent_kanban.codegraph import builder, pack, query
from pgai_agent_kanban.codegraph.store import GraphStore

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_GOLDEN = _FIXTURES / "golden" / "pybash-pack-area.txt"
_DOCS_GOLDEN = _FIXTURES / "golden" / "pydocs-pack-deploy.txt"
_PROJECT = "sample"
_COVERAGE = "coverage: python 100% bash 100%"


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


@pytest.fixture
def pybash(tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture, built."""
    root = _copy(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.fixture
def pydocs(tmp_path, kanban) -> pathlib.Path:
    """The fixture whose docs mention definitions, built."""
    root = _copy(tmp_path, "pydocs", "pydocs")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _pack(root: pathlib.Path, kanban: pathlib.Path, *, symbols=(), files=(), budget=None) -> dict:
    return pack.pack(_PROJECT, symbols=symbols, files=files, budget_lines=budget, root=root, kanban_root=kanban)


def _text(result: dict) -> str:
    """The pack as ``code-graph.sh pack`` prints it: its lines, each ending in a newline."""
    return "".join(line + "\n" for line in pack.pack_lines(result))


def _headers(result: dict) -> list[str]:
    """The qualified names of the printed entries: every unindented line but the reason, not indexed and coverage."""
    return [
        line.split(" ")[1]
        for line in pack.pack_lines(result)
        if not line.startswith((" ", "not indexed:", "coverage:")) and line != result["reason"]
    ]


def _ranked(root: pathlib.Path, kanban: pathlib.Path, path: str) -> list[str]:
    """The qualified names of the definitions in *path*, highest stored rank first, ties by name."""
    with GraphStore(builder.locate(_PROJECT, root, kanban_root=kanban).graph_path) as store:
        ranks = dict(store.ranks())
        names = [node.qualified_name for node in store.nodes(path) if node.kind.value != "external"]
    return sorted(names, key=lambda name: (-ranks[name], name))


def _project_cfg(kanban: pathlib.Path, text: str) -> None:
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(text, encoding="utf-8")


# -- the golden pack and determinism ------------------------------------------------


def test_the_pack_of_a_known_symbol_matches_the_golden(pybash, kanban):
    result = _pack(pybash, kanban, symbols=["area"])
    assert result["outcome"] == query.Outcome.ANSWERED.value
    assert _text(result) == _GOLDEN.read_text(encoding="utf-8")
    assert result["budget"] == {"lines": pack.DEFAULT_BUDGET_LINES, "source": "default", "warnings": []}
    assert (result["truncated"], result["complete"], result["not_indexed"]) == (False, True, [])
    area = result["entries"][0]
    assert (area["signature"], area["doc"]) == ("def area(width, height)", "The area of a width-by-height rectangle.")
    assert [hit["qualified_name"] for hit in area["tests"]] == ["tests.test_geometry.test_area"]


def test_the_same_names_in_any_order_or_repeated_or_from_a_second_build_give_identical_output(tmp_path, kanban):
    first, second = _copy(tmp_path, "first"), _copy(tmp_path, "second")
    assert builder.cold_build(_PROJECT, first, kanban_root=kanban).built
    assert builder.cold_build(_PROJECT, second, kanban_root=kanban).built
    symbols, files = ["greet", "area", "nosuch"], ["shapes/report.py", "notes.txt"]
    texts = {
        _text(_pack(first, kanban, symbols=symbols, files=files)),
        _text(_pack(first, kanban, symbols=symbols[::-1], files=files[::-1])),
        _text(_pack(first, kanban, symbols=[*symbols, " area "], files=[*files, files[0]])),
        _text(_pack(second, kanban, symbols=symbols, files=files)),
    }
    assert len(texts) == 1


# -- files, names and the budget ----------------------------------------------------


def test_a_file_lists_every_definition_it_holds_within_the_budget(pybash, kanban):
    result = _pack(pybash, kanban, files=["shapes/geometry.py"])
    listed = {
        hit["qualified_name"]
        for hit in query.file(_PROJECT, "shapes/geometry.py", root=pybash, kanban_root=kanban)["hits"]
    }
    assert {entry["qualified_name"] for entry in result["entries"]} == listed
    assert _headers(result) == _ranked(pybash, kanban, "shapes/geometry.py")
    assert result["truncated"] is False and len(pack.pack_lines(result)) <= pack.DEFAULT_BUDGET_LINES


def test_a_budget_smaller_than_the_file_keeps_the_highest_ranked_entries_whole(pybash, kanban):
    full = pack.pack_lines(_pack(pybash, kanban, files=["shapes/geometry.py"]))
    ranked = _ranked(pybash, kanban, "shapes/geometry.py")
    for budget in (len(full) - 1, 12, 6, 2):
        result = _pack(pybash, kanban, files=["shapes/geometry.py"], budget=budget)
        lines = pack.pack_lines(result)
        assert len(lines) <= budget and lines[-1] == _COVERAGE
        assert result["truncated"] is True
        assert _headers(result) == ranked[: len(result["entries"])], "the kept entries are a rank-order prefix"
        assert lines[:-1] == full[: len(lines) - 1] or not result["entries"], "entries are kept whole"


def test_a_definition_two_names_reach_is_one_entry(pybash, kanban):
    result = _pack(pybash, kanban, symbols=["area", "shapes.geometry.area"], files=["shapes/geometry.py"])
    names = [entry["qualified_name"] for entry in result["entries"]]
    assert len(names) == len(set(names)) == result["symbols"]


def test_two_symbols_and_two_files_all_reach_the_answer(pybash, kanban):
    result = _pack(pybash, kanban, symbols=["greet", "describe"], files=["lib/colors.sh", "bin/cleanup.sh"])
    assert [(item["kind"], item["name"], item["indexed"]) for item in result["names"]] == [
        ("symbol", "describe", True),
        ("symbol", "greet", True),
        ("file", "bin/cleanup.sh", True),
        ("file", "lib/colors.sh", True),
    ]
    reached = {entry["qualified_name"] for entry in result["entries"]}
    assert {"shapes.report.describe", "lib/common.sh::greet", "bin/cleanup.sh", "lib/colors.sh"} <= reached
    for item in result["names"]:
        assert item["definitions"] and set(item["definitions"]) <= reached


@pytest.mark.parametrize("budget", [1, 2, 5, None])
def test_the_printed_lines_never_exceed_the_budget(pybash, kanban, budget):
    result = _pack(pybash, kanban, symbols=["area", "nosuch"], files=["shapes/report.py"], budget=budget)
    lines = pack.pack_lines(result)
    assert len(lines) <= (budget or pack.DEFAULT_BUDGET_LINES)
    assert lines[-1] == _COVERAGE
    if budget == 1:
        assert lines == [_COVERAGE]
    else:
        assert lines[-2] == "not indexed: nosuch (symbol)", "the not indexed line is kept before any entry"


def test_a_positive_pack_budget_lines_is_the_default_budget_and_zero_falls_back_to_150(pybash, kanban):
    _project_cfg(kanban, "[codegraph]\npack_budget_lines = 4\n")
    result = _pack(pybash, kanban, symbols=["greet"])
    assert (result["budget"]["lines"], len(pack.pack_lines(result))) == (4, 2)
    assert result["budget"]["source"].endswith("project.cfg")
    assert _pack(pybash, kanban, symbols=["greet"], budget=9)["budget"]["source"] == "given"
    _project_cfg(kanban, "[codegraph]\npack_budget_lines = 0\n")
    assert _pack(pybash, kanban, symbols=["greet"])["budget"] == {"lines": 150, "source": "default", "warnings": []}


def test_a_pack_budget_lines_that_is_not_a_number_warns_and_uses_the_default(pybash, kanban):
    _project_cfg(kanban, "[codegraph]\npack_budget_lines = lots\n")
    budget = _pack(pybash, kanban, symbols=["greet"])["budget"]
    assert (budget["lines"], budget["source"]) == (150, "default")
    assert len(budget["warnings"]) == 1 and "pack_budget_lines" in budget["warnings"][0]


@pytest.mark.parametrize("budget", [0, -3, "two", "", True, 2.5])
def test_a_budget_that_is_not_a_whole_number_of_at_least_1_raises(pybash, kanban, budget):
    with pytest.raises(ValueError, match="pack budget must be a whole number of at least 1"):
        _pack(pybash, kanban, symbols=["greet"], budget=budget)


@pytest.mark.parametrize("names", [{}, {"symbols": [], "files": []}, {"symbols": None, "files": None}])
def test_no_name_at_all_raises(pybash, kanban, names):
    with pytest.raises(ValueError, match="at least one name"):
        pack.pack(_PROJECT, root=pybash, kanban_root=kanban, **names)


@pytest.mark.parametrize("names, flag", [({"symbols": ["  "]}, "--symbol"), ({"files": ["area.py", ""]}, "--file")])
def test_a_blank_name_raises_naming_its_flag(pybash, kanban, names, flag):
    with pytest.raises(ValueError, match=f"a {flag} name is blank"):
        _pack(pybash, kanban, **names)


# -- names that are not indexed ------------------------------------------------------


def test_an_unknown_symbol_and_an_unread_file_are_listed_under_not_indexed(pybash, kanban):
    result = _pack(pybash, kanban, symbols=["greet", "no_such_symbol"], files=["notes.txt", "nowhere/x.py"])
    assert result["outcome"] == query.Outcome.ANSWERED.value
    assert pack.pack_lines(result)[-2:] == [
        "not indexed: no_such_symbol (symbol), notes.txt (file), nowhere/x.py (file)",
        _COVERAGE,
    ]
    reasons = {item["name"]: item["reason"] for item in result["not_indexed"]}
    assert reasons["no_such_symbol"] == "no_such_symbol is not defined in any indexed file"
    assert reasons["notes.txt"].startswith("notes.txt is not in the graph")
    assert reasons["nowhere/x.py"].startswith("nowhere/x.py is not a file under")


def test_a_pack_with_no_indexed_name_answers_not_indexed(pybash, kanban):
    result = _pack(pybash, kanban, symbols=["no_such_symbol"], files=["notes.txt"])
    assert (result["outcome"], result["entries"]) == (query.Outcome.NOT_INDEXED.value, [])
    assert pack.pack_lines(result) == ["not indexed: no_such_symbol (symbol), notes.txt (file)", _COVERAGE]


# -- hit lines -------------------------------------------------------------------


def test_a_hit_line_names_at_most_relation_limit_hits_and_the_json_keeps_them_all(pybash, kanban, monkeypatch):
    monkeypatch.setattr(pack, "RELATION_LIMIT", 1)
    result = _pack(pybash, kanban, symbols=["shapes.geometry.area"])
    assert len(result["entries"][0]["callers"]) == 3
    assert pack.pack_lines(result)[2] == "  callers: shapes.geometry.Rectangle.area shapes/geometry.py:22, and 2 more"


# -- doc mentions ---------------------------------------------------------------------


def _without_docs(result: dict) -> tuple[str, list[dict]]:
    """*result*'s text without its ``docs:`` lines, and its entries without their ``docs`` keys."""
    text = "".join(line + "\n" for line in pack.pack_lines(result) if not line.startswith("  docs: "))
    return text, [{key: value for key, value in entry.items() if key != "docs"} for entry in result["entries"]]


def _raise_in_link_docs(*args, **kwargs):
    raise RuntimeError("shimmed doc pass failure")


def test_the_pack_of_a_symbol_docs_mention_matches_the_golden_with_its_docs_line(pydocs, kanban):
    result = _pack(pydocs, kanban, symbols=["tools/deploy.sh"])
    assert result["outcome"] == query.Outcome.ANSWERED.value
    assert _text(result) == _DOCS_GOLDEN.read_text(encoding="utf-8")
    lines = pack.pack_lines(result)
    assert lines[3:5] == ["  tests: (none)", "  docs: docs/edge-cases.md:19, docs/guide.md:7"]
    assert result["entries"][0]["docs"] == [
        {"doc": "docs/edge-cases.md", "line": 19, "token": "tools/deploy.sh"},
        {"doc": "docs/guide.md", "line": 7, "token": "tools/deploy.sh"},
    ]
    assert list(result["entries"][0])[-2:] == ["tests", "docs"], "the docs list follows the tests"


def test_an_entry_no_doc_mentions_has_no_docs_line_and_no_docs_key(pydocs, kanban):
    result = _pack(pydocs, kanban, symbols=["restock", "tally"])
    by_name = {entry["qualified_name"]: entry for entry in result["entries"]}
    assert by_name["inventory.stock.restock"]["docs"] == [{"doc": "docs/guide.md", "line": 16, "token": "restock"}]
    assert "docs" not in by_name["inventory.stock.tally"] and "docs" not in by_name["inventory.stock.Ledger.tally"]
    assert [line for line in pack.pack_lines(result) if line.startswith("  docs: ")] == ["  docs: docs/guide.md:16"]


def test_a_doc_line_holding_two_mentions_is_named_once_and_the_line_names_at_most_relation_limit_places(
    pydocs, kanban, monkeypatch
):
    (pydocs / "docs" / "twice.md").write_text(
        "# Twice\n\n`restock` is `inventory.stock.restock`.\n\nSee `restock`.\n", encoding="utf-8"
    )
    assert builder.refresh(_PROJECT, pydocs, kanban_root=kanban).built
    result = _pack(pydocs, kanban, symbols=["restock"])
    assert [(item["doc"], item["line"], item["token"]) for item in result["entries"][0]["docs"]] == [
        ("docs/guide.md", 16, "restock"),
        ("docs/twice.md", 3, "inventory.stock.restock"),
        ("docs/twice.md", 3, "restock"),
        ("docs/twice.md", 5, "restock"),
    ]
    assert pack.pack_lines(result)[5] == "  docs: docs/guide.md:16, docs/twice.md:3, docs/twice.md:5"
    monkeypatch.setattr(pack, "RELATION_LIMIT", 2)
    assert pack.pack_lines(result)[5] == "  docs: docs/guide.md:16, docs/twice.md:3, and 1 more"


@pytest.mark.parametrize("case", ["doc-links-off", "docs-not-indexed"])
def test_docs_off_or_not_indexed_give_the_pack_without_any_docs_line_or_key(
    pydocs, tmp_path, kanban, monkeypatch, case
):
    names = {"symbols": ["restock", "tools/deploy.sh"], "files": ["ops/backup.sh"]}
    expected = _without_docs(_pack(pydocs, kanban, **names))
    if case == "doc-links-off":
        _project_cfg(kanban, "[codegraph]\ndoc_links = false\n")
    else:
        monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    root = _copy(tmp_path, "plain", "pydocs")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _pack(root, kanban, **names)
    assert not any(line.startswith("  docs:") for line in pack.pack_lines(result))
    assert not any("docs" in entry for entry in result["entries"])
    assert _without_docs(result) == expected


def test_the_docs_line_counts_against_the_budget_and_entries_stay_whole(pydocs, kanban):
    names = {"symbols": ["restock", "tally"], "files": ["tools/deploy.sh"]}
    full = pack.pack_lines(_pack(pydocs, kanban, **names))
    assert sum(line.startswith("  docs: ") for line in full) == 2
    for budget in range(1, len(full) + 1):
        result = _pack(pydocs, kanban, budget=budget, **names)
        lines = pack.pack_lines(result)
        assert len(lines) <= budget and lines[-1] == _COVERAGE, (budget, lines)
        assert result["truncated"] is (budget < len(full))
        kept = [line for entry in result["entries"] for line in pack._entry_lines(entry)]
        assert lines[:-1] == kept == full[: len(kept)] or not result["entries"], "entries are kept whole"
    restock = pack._entry_lines(_pack(pydocs, kanban, symbols=["restock"])["entries"][0])
    assert restock[-1] == "  docs: docs/guide.md:16"
    assert _pack(pydocs, kanban, symbols=["restock"], budget=len(restock))["entries"] == []
    assert len(_pack(pydocs, kanban, symbols=["restock"], budget=len(restock) + 1)["entries"]) == 1


# -- stored answers only ------------------------------------------------------------


def test_the_pack_matches_the_golden_with_every_source_file_unreadable(pybash, kanban):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads through a removed read permission")
    sources = [path for path in pybash.rglob("*") if path.is_file()]
    for path in sources:
        path.chmod(0o200)
    try:
        assert _text(_pack(pybash, kanban, symbols=["area"])) == _GOLDEN.read_text(encoding="utf-8")
    finally:
        for path in sources:
            path.chmod(0o644)


def test_the_json_entries_are_the_text_entries_in_the_same_order(pybash, kanban):
    for budget in (12, None):
        result = _pack(pybash, kanban, symbols=["greet"], files=["shapes/geometry.py"], budget=budget)
        assert _headers(result) == [entry["qualified_name"] for entry in result["entries"]]


# -- a graph that cannot answer -------------------------------------------------------


def test_an_unavailable_graph_answers_unavailable_cut_to_the_budget_and_builds_nothing(tmp_path, kanban):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    root = _copy(tmp_path, "pybash")
    result = _pack(root, kanban, symbols=["area"])
    assert (result["outcome"], result["entries"], result["symbols"]) == ("unavailable", [], 0)
    assert [(item["name"], item["indexed"]) for item in result["names"]] == [("area", False)]
    lines = pack.pack_lines(result)
    assert lines[0].startswith("unavailable: ") and "enabled = false" in lines[0]
    assert lines[-1] == _COVERAGE
    assert pack.pack_lines(_pack(root, kanban, symbols=["area"], budget=1)) == [_COVERAGE]
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


def test_a_root_with_no_graph_answers_not_built_with_the_build_command(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    result = _pack(root, kanban, files=["shapes/geometry.py"])
    assert result["outcome"] == "not_built"
    lines = pack.pack_lines(result)
    assert lines[0].startswith("not built: ") and lines[1].startswith("build it: ") and lines[1].endswith(" refresh")
