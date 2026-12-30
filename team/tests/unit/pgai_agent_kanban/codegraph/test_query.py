"""Tests of pgai_agent_kanban/codegraph/query.py: what a question answers when the graph cannot see its subject.

Each question is asked through the package's command line, called in this process, because the rules name its exit codes.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import shutil
import sqlite3

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.__main__ import main
from pgai_agent_kanban.codegraph.store import SCHEMA_VERSION
from tests.fixtures.two_project import build_two_project_root

PROJECT = "project-a"

# Six files the graph reads and one Ruby file it does not: a partial graph.
TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n\n\ndef unused():\n    return 1\n",
    "report.py": "from shapes import area\n\n\ndef report():\n    return area(1, 2)\n",
    "extra.py": "def extra():\n    return 2\n",
    "tests/test_shapes.py": "from shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
    "bin/run.sh": "#!/usr/bin/env bash\nruby_called\n",
    "bin/check.sh": "#!/usr/bin/env bash\nruby_called --check\n",
    "tools/totals.rb": "def ruby_only\n  1\nend\n\ndef ruby_called\n  2\nend\n",
}
RUBY_FILE = "tools/totals.rb"


@dataclasses.dataclass(frozen=True)
class Graph:
    """A built graph: its kanban root, its checkout, its project's config file and its cache file."""

    kanban_root: pathlib.Path
    checkout: pathlib.Path
    cfg: pathlib.Path
    cache: pathlib.Path


@pytest.fixture(scope="module")
def built_root(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The kanban root of the module's one built graph, its checkouts beside it. Read, never changed, by the tests."""
    kanban_root = build_two_project_root(tmp_path_factory.mktemp("codegraph_query"))
    for name in ("partial", "whole"):
        checkout = kanban_root.parent / name
        for path, text in TREE.items():
            if name == "whole" and path == RUBY_FILE:
                continue
            (checkout / path).parent.mkdir(parents=True, exist_ok=True)
            (checkout / path).write_text(text, encoding="utf-8")
        builder.cold_build(PROJECT, checkout, kanban_root=kanban_root)
    return kanban_root


def open_graph(kanban_root: pathlib.Path, checkout: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Graph:
    """The graph of *checkout*, with the environment naming *kanban_root* and no task."""
    monkeypatch.setenv("KANBAN_ROOT", str(kanban_root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban_root))
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)
    location = builder.locate(PROJECT, checkout, kanban_root=kanban_root)
    return Graph(kanban_root, checkout, location.project_root / "project.cfg", location.graph_path)


@pytest.fixture
def partial_graph(built_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Graph:
    """The shared partial graph: read it only."""
    return open_graph(built_root, built_root.parent / "partial", monkeypatch)


@pytest.fixture
def whole_graph(built_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Graph:
    """The shared graph of the same tree without its Ruby file, so an available one: read it only."""
    return open_graph(built_root, built_root.parent / "whole", monkeypatch)


@pytest.fixture
def own_graph(built_root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Graph:
    """A copy of the built kanban root this test may change, over the shared partial checkout."""
    kanban_root = tmp_path / "kanban"
    shutil.copytree(built_root, kanban_root)
    return open_graph(kanban_root, built_root.parent / "partial", monkeypatch)


def ask(graph: Graph, capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, list[str]]:
    """The exit code and the output lines of one run of the verb with *words*."""
    capsys.readouterr()
    code = main(["--project", PROJECT, "--root", str(graph.checkout), *words])
    return code, capsys.readouterr().out.splitlines()


# -- a symbol the graph cannot see ----------------------------------------------


@pytest.mark.rule("CG-03")
@pytest.mark.parametrize("question", ["search", "where", "callers", "callees", "tests-for"])
def test_a_symbol_only_an_unread_file_defines_answers_not_indexed(
    partial_graph: Graph, capsys: pytest.CaptureFixture[str], question: str
) -> None:
    code, lines = ask(partial_graph, capsys, question, "ruby_only")

    assert code == 4
    assert lines[0].startswith("not indexed: ")


@pytest.mark.rule("CG-03")
def test_a_not_indexed_answer_names_the_language_the_graph_did_not_read(
    partial_graph: Graph, whole_graph: Graph, capsys: pytest.CaptureFixture[str]
) -> None:
    _code, lines = ask(partial_graph, capsys, "where", "no_such_name")

    assert re.search(r"\bruby\b", lines[0])
    # With no unread file there is no language to name.
    _code, lines = ask(whole_graph, capsys, "where", "no_such_name")
    assert lines[0].startswith("not indexed: ") and "ruby" not in lines[0]


@pytest.mark.rule("CG-03")
@pytest.mark.parametrize("question", ["callers", "tests-for"])
def test_a_symbol_only_an_unread_file_defines_answers_not_indexed_though_a_read_file_calls_it(
    partial_graph: Graph, capsys: pytest.CaptureFixture[str], question: str
) -> None:
    before = partial_graph.cache.read_bytes()
    code, lines = ask(partial_graph, capsys, question, "ruby_called")

    assert code == 4
    assert lines[0].startswith("not indexed: ") and re.search(r"\bruby\b", lines[0])
    # The call sites the graph knows follow the first line: the two scripts call it, and no test does.
    expected = ["bin/check.sh:2", "bin/run.sh:2"] if question == "callers" else []
    assert [line.split()[2] for line in lines[1:-1]] == expected
    assert lines[-1].startswith("coverage: ")
    assert partial_graph.cache.read_bytes() == before


@pytest.mark.rule("CG-03")
def test_a_name_only_a_library_defines_answers_not_indexed_with_every_call_site(
    whole_graph: Graph, capsys: pytest.CaptureFixture[str]
) -> None:
    code, lines = ask(whole_graph, capsys, "callers", "ruby_called")

    assert code == 4
    assert lines[0].startswith("not indexed: ") and not re.search(r"\bruby\b", lines[0])
    assert [line.split()[2] for line in lines[1:-1]] == ["bin/check.sh:2", "bin/run.sh:2"]


@pytest.mark.rule("CG-03")
def test_a_search_with_no_match_answers_as_a_where_miss(
    partial_graph: Graph, capsys: pytest.CaptureFixture[str]
) -> None:
    searched = ask(partial_graph, capsys, "search", "no_such_name")

    assert searched[0] == 4
    assert searched == ask(partial_graph, capsys, "where", "no_such_name")


@pytest.mark.rule("CG-03")
@pytest.mark.parametrize(
    "words", [("where", "area"), ("callers", "unused"), ("tests-for", "unused")], ids=["where", "callers", "tests-for"]
)
def test_a_partial_answer_an_unread_file_could_change_names_its_language(
    partial_graph: Graph, whole_graph: Graph, capsys: pytest.CaptureFixture[str], words: tuple[str, ...]
) -> None:
    code, lines = ask(partial_graph, capsys, *words)
    incomplete = [line for line in lines if line.startswith("incomplete: ")]

    assert code == 0
    assert len(incomplete) == 1 and "ruby" in incomplete[0]
    # With no unread file the same question is answered whole.
    code, lines = ask(whole_graph, capsys, *words)
    assert code == 0
    assert not [line for line in lines if line.startswith("incomplete: ")]


# -- an unavailable graph, and a cache of another schema version ------------------


@pytest.mark.rule("CG-04")
def test_an_unavailable_graph_answers_every_question_with_exit_3_and_its_reason(
    own_graph: Graph, capsys: pytest.CaptureFixture[str]
) -> None:
    with own_graph.cfg.open("a", encoding="utf-8") as cfg:
        cfg.write("\n[codegraph]\nenabled = false\n")
    questions = [
        ("search", "area"),
        ("where", "area"),
        ("callers", "area"),
        ("callees", "report"),
        ("file", "shapes.py"),
        ("tests-for", "area"),
        ("impact", "--changed", "shapes.py"),
        ("map",),
        ("pack", "--symbol", "area"),
        ("docs-for", "area"),
        ("status",),
    ]

    answers = {words[0]: ask(own_graph, capsys, *words) for words in questions}

    # The reason names the file that turned the graph off.
    wrong = {
        name: (code, lines)
        for name, (code, lines) in answers.items()
        if code != 3 or not any("unavailable" in line and str(own_graph.cfg) in line for line in lines)
    }
    assert wrong == {}


@pytest.mark.rule("CG-04")
@pytest.mark.parametrize("version", [SCHEMA_VERSION - 1, SCHEMA_VERSION + 1], ids=["older", "newer"])
def test_a_question_never_reads_a_cache_of_another_schema_version(
    own_graph: Graph, capsys: pytest.CaptureFixture[str], version: int
) -> None:
    cache = sqlite3.connect(own_graph.cache)
    with cache:
        cache.execute("UPDATE nodes SET name = 'stale', qualified_name = 'shapes.stale' WHERE name = 'area'")
        cache.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(version),))
    cache.close()

    assert ask(own_graph, capsys, "where", "stale")[0] == 4
    assert ask(own_graph, capsys, "where", "area")[0] == 0
