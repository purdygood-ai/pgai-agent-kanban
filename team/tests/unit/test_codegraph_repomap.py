"""
test_codegraph_repomap.py
=========================
Unit tests for pgai_agent_kanban.codegraph.repomap — the repo map:

  - On the Python-plus-bash fixture the text form at the default budget
    matches the golden file byte for byte and ends with the coverage line.
  - Two cold builds from identical copies of the fixture, and a refresh after
    touching every file without changing its content, give byte-identical maps.
  - The entries are the definitions by stored rank: no ``external`` name,
    each file's entries together, files ordered by their best rank and
    entries inside a file by rank; a cut budget keeps the best-ranked
    definitions.
  - The printed line count never exceeds the budget (1, 5 and the default),
    for an answered map and for one that cannot answer. The budget comes from
    the argument, else a positive ``map_budget_lines``, else 200; a budget
    that is not a whole number of at least 1 raises ValueError.
  - With read permission removed from every source file after the build,
    the map still matches the golden: it reads only what the graph stored.
  - The JSON result's entries are the text lines' entries, in the same order.
  - An unavailable graph (``enabled = false``) answers ``unavailable`` with
    no entries and builds nothing; a root with no graph answers ``not_built``.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/ in
tmp_path, and the kanban root is a throwaway directory under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import shutil

import pytest

from pgai_agent_kanban.codegraph import builder, query, repomap
from pgai_agent_kanban.codegraph.store import GraphStore

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_GOLDEN = _FIXTURES / "golden" / "pybash-map.txt"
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


def _map(root: pathlib.Path, kanban: pathlib.Path, budget: int | None = None) -> dict:
    return repomap.repo_map(_PROJECT, budget_lines=budget, root=root, kanban_root=kanban)


def _text(result: dict) -> str:
    """The map as ``code-graph.sh map`` prints it: its lines, each ending in a newline."""
    return "".join(line + "\n" for line in repomap.map_lines(result))


def _project_cfg(kanban: pathlib.Path, text: str) -> None:
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(text, encoding="utf-8")


# -- the golden map and determinism ---------------------------------------------


def test_the_pybash_map_matches_the_golden_and_ends_with_the_coverage_line(pybash, kanban):
    result = _map(pybash, kanban)
    assert result["outcome"] == query.Outcome.ANSWERED.value
    assert _text(result) == _GOLDEN.read_text(encoding="utf-8")
    assert repomap.map_lines(result)[-1] == _COVERAGE
    assert result["budget"] == {"lines": repomap.DEFAULT_BUDGET_LINES, "source": "default", "warnings": []}
    assert (result["truncated"], result["complete"]) == (False, True)


def test_two_cold_builds_of_identical_copies_and_a_touch_refresh_give_byte_identical_maps(tmp_path, kanban):
    first, second = _copy(tmp_path, "first"), _copy(tmp_path, "second")
    assert builder.cold_build(_PROJECT, first, kanban_root=kanban).built
    assert builder.cold_build(_PROJECT, second, kanban_root=kanban).built
    maps = [_text(_map(first, kanban)), _text(_map(second, kanban))]
    for path in first.rglob("*"):
        if path.is_file():
            os.utime(path, (path.stat().st_atime + 60, path.stat().st_mtime + 60))
    assert builder.refresh(_PROJECT, first, kanban_root=kanban).built
    maps.append(_text(_map(first, kanban)))
    assert maps[0] == maps[1] == maps[2] == _GOLDEN.read_text(encoding="utf-8")


def test_entries_are_definitions_grouped_by_file_in_rank_order(pybash, kanban):
    entries = _map(pybash, kanban)["entries"]
    graph = query._open(_PROJECT, pybash, kanban)
    try:
        definitions = [node for node in graph.store.nodes() if node.kind.value != "external"]
    finally:
        graph.close()
    assert len(entries) == len(definitions) == _map(pybash, kanban)["definitions"]
    assert all(entry["kind"] != "external" for entry in entries)
    files = list(dict.fromkeys(entry["file"] for entry in entries))
    groups = [[entry for entry in entries if entry["file"] == path] for path in files]
    assert [entry for group in groups for entry in group] == entries, "each file's entries are together"
    best = [group[0]["rank"] for group in groups]
    assert best == sorted(best, reverse=True)
    for group in groups:
        ranks = [entry["rank"] for entry in group]
        assert ranks == sorted(ranks, reverse=True) and max(ranks) == group[0]["rank"]


def test_a_cut_budget_keeps_the_best_ranked_definitions(pybash, kanban):
    with GraphStore(builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path) as store:
        ranks = dict(store.ranks())
        defined = {node.qualified_name for node in store.nodes() if node.kind.value != "external"}
    best = sorted(defined, key=lambda name: (-ranks[name], name))[:4]
    result = _map(pybash, kanban, budget=5)
    assert {entry["qualified_name"] for entry in result["entries"]} == set(best)
    assert result["truncated"] is True
    assert repomap.map_lines(result) == [
        "function shapes.geometry.area shapes/geometry.py:4 def area(width, height)",
        "class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle",
        "function shapes.geometry.perimeter shapes/geometry.py:9 def perimeter(width, height)",
        "function lib/common.sh::log_info lib/common.sh:4",
        _COVERAGE,
    ]


# -- the budget -------------------------------------------------------------------


@pytest.mark.parametrize("budget", [1, 5, None])
def test_the_printed_lines_never_exceed_the_budget(pybash, kanban, budget):
    lines = repomap.map_lines(_map(pybash, kanban, budget))
    assert len(lines) <= (budget or repomap.DEFAULT_BUDGET_LINES)
    assert lines[-1] == _COVERAGE
    if budget == 1:
        assert lines == [_COVERAGE]


def test_a_positive_map_budget_lines_is_the_default_budget_and_zero_falls_back_to_200(pybash, kanban):
    _project_cfg(kanban, "[codegraph]\nmap_budget_lines = 3\n")
    result = _map(pybash, kanban)
    assert (result["budget"]["lines"], len(repomap.map_lines(result))) == (3, 3)
    assert result["budget"]["source"].endswith("project.cfg")
    assert _map(pybash, kanban, budget=4)["budget"]["source"] == "given"
    _project_cfg(kanban, "[codegraph]\nmap_budget_lines = 0\n")
    assert _map(pybash, kanban)["budget"] == {"lines": 200, "source": "default", "warnings": []}


def test_a_map_budget_lines_that_is_not_a_number_warns_and_uses_the_default(pybash, kanban):
    _project_cfg(kanban, "[codegraph]\nmap_budget_lines = lots\n")
    budget = _map(pybash, kanban)["budget"]
    assert (budget["lines"], budget["source"]) == (200, "default")
    assert len(budget["warnings"]) == 1 and "map_budget_lines" in budget["warnings"][0]


@pytest.mark.parametrize("budget", [0, -3, "two", "", True, 2.5])
def test_a_budget_that_is_not_a_whole_number_of_at_least_1_raises(pybash, kanban, budget):
    with pytest.raises(ValueError, match="whole number of at least 1"):
        _map(pybash, kanban, budget)


def test_a_digit_string_budget_is_accepted(pybash, kanban):
    assert _map(pybash, kanban, " 3 ")["budget"]["lines"] == 3


# -- stored answers only ------------------------------------------------------------


def test_the_map_matches_the_golden_with_every_source_file_unreadable(pybash, kanban):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads through a removed read permission")
    sources = [path for path in pybash.rglob("*") if path.is_file()]
    for path in sources:
        path.chmod(0o200)
    try:
        assert _text(_map(pybash, kanban)) == _GOLDEN.read_text(encoding="utf-8")
    finally:
        for path in sources:
            path.chmod(0o644)


def test_the_json_entries_are_the_text_lines_in_the_same_order(pybash, kanban):
    for budget in (5, None):
        result = _map(pybash, kanban, budget)
        lines = repomap.map_lines(result)
        assert len(result["entries"]) == len(lines) - 1
        for entry, line in zip(result["entries"], lines, strict=False):
            assert line.startswith(f"{entry['kind']} {entry['qualified_name']} {entry['file']}:{entry['line']}")
            assert line.endswith(entry["signature"])


# -- a graph that cannot answer -------------------------------------------------------


def test_an_unavailable_graph_answers_unavailable_cut_to_the_budget_and_builds_nothing(tmp_path, kanban):
    _project_cfg(kanban, "[codegraph]\nenabled = false\n")
    root = _copy(tmp_path, "pybash")
    result = _map(root, kanban)
    assert (result["outcome"], result["entries"], result["definitions"]) == ("unavailable", [], 0)
    lines = repomap.map_lines(result)
    assert lines[0].startswith("unavailable: ") and "enabled = false" in lines[0]
    assert lines[-1] == _COVERAGE
    assert repomap.map_lines(_map(root, kanban, 1)) == [_COVERAGE]
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


def test_a_root_with_no_graph_answers_not_built_with_the_build_command(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    result = _map(root, kanban)
    assert result["outcome"] == "not_built"
    lines = repomap.map_lines(result)
    assert lines[0].startswith("not built: ") and lines[1].startswith("build it: ") and lines[1].endswith(" refresh")
    assert repomap.map_lines(_map(root, kanban, 2)) == [lines[0], lines[-1]]
