"""
test_codegraph_query.py
=======================
Unit tests for pgai_agent_kanban.codegraph.query — the code-graph questions
answered from a root's cached graph:

  - On the Python-plus-bash fixture, where, callers, callees, file and
    tests-for return the expected hits, each with kind, name, file, line and
    confidence; depth walks callers and callees that many levels (default 1);
    an unresolved bare-name call is a caller with resolved false.
  - On the mixed fixture, a symbol defined only in the uncovered file answers
    not_indexed naming where it appears there, and the callers of a covered
    script invoked only from the uncovered file report the coverage gap and
    an incomplete answer, never a bare empty one. A covered, defined symbol
    with no callers answers with no hits and the coverage figures.
  - Through a package re-export (one, or a chain of two) callers and
    tests-for list the caller and test that import the name from the package,
    and the caller's callee is the definition; an import cycle leaves the
    name unresolved with no caller made up.
  - A Python file the parser rejects counts as not indexed: status shows 7
    of 8 files indexed and names it, callers of a name it mentions are
    incomplete, and file answers not indexed with the parser's message.
  - status reports the state and its reason, the root, files indexed over
    files seen, node and edge counts, the coverage and size census (equal to
    an independent count of the fixture) and the last build or refresh time,
    and the seconds the last cold build took when the graph records them.
    Its last key, docs, carries the docs state the build recorded with the
    doc tables' counts on the pydocs fixture; off with doc_links = false;
    not indexed with the reason when the doc pass is shimmed to fail, when the
    graph recorded no docs state, and for a root with no graph, an unreadable
    graph or an unavailable project, every figure then zero.
  - An unavailable project (main language uncovered, enabled = false after a
    build) reports the state and reason from status and unavailable from
    every other question; a root with no graph answers not_built with the
    build command, the installed scripts/code-graph.sh under the kanban root
    run as printed; an unreadable graph answers not_built too.
  - recorded_status answers from the cache alone, with the root's listing
    and walk patched to fail: for a built graph exactly what status answers;
    for an unavailable build the verdict and census it recorded; with no
    graph and no record, unavailable when the settings turn the graph off and
    not_built otherwise; an unreadable graph not_built saying why.
  - With the generic extractor skipped for want of the language pack, a C
    file's language says why in every answer: its coverage entry's reason,
    the partial state reason, and the file answer; ruby, which no shipped
    query covers, keeps its wording. A graph and a verdict.json whose census
    was recorded without language reasons still answer status, each reason
    empty.
  - Every result is plain JSON data, and asking writes nothing: not in the
    checkout root (git status and file contents unchanged) and not in the
    cache.
  - Test data the census leaves out never makes an answer incomplete; a
    file in an unread language outside test data still does. In a bash
    file read with error regions the functions after the misread line
    answer, and callers of a name on those lines are incomplete. A
    submodule and a nested repository are named by status and make callers
    incomplete; a repository with neither answers complete.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/
under tmp_path, and each kanban root a throwaway directory under tmp_path
passed explicitly.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import sqlite3
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, query
from pgai_agent_kanban.codegraph.extractors.base import ExtractorRegistry
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor
from pgai_agent_kanban.codegraph.store import GraphStore

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "scripts"
_PROJECT = "sample"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")
_HIT_FIELDS = {"kind", "name", "file", "line", "confidence"}
_LANGUAGE_BY_SUFFIX = {".py": "python", ".sh": "bash"}


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a plain fixture copy is walked, not listed by git."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _copy(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


@pytest.fixture
def pybash(tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture, built."""
    root = _copy(tmp_path, "pybash")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.fixture
def mixed(tmp_path, kanban) -> pathlib.Path:
    """The mixed fixture (one uncovered Ruby file), built."""
    root = _copy(tmp_path, "mixed")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _ask(question: str, subject: str, root: pathlib.Path, kanban: pathlib.Path, **kwargs) -> dict:
    return query.ask(question, _PROJECT, subject, root=root, kanban_root=kanban, **kwargs)


def _where_lines(result: dict) -> list[tuple]:
    return [(hit["kind"], hit["name"], hit["file"], hit["line"], hit["confidence"]) for hit in result["hits"]]


def _edge_lines(result: dict) -> list[tuple]:
    return [
        (hit["depth"], hit["kind"], hit["qualified_name"], hit["file"], hit["line"], hit["relation"], hit["resolved"])
        for hit in result["hits"]
    ]


# -- the Python-plus-bash fixture ------------------------------------------------


def test_where_lists_every_definition_of_a_name_at_its_first_line(pybash, kanban):
    result = _ask("where", "area", pybash, kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert _where_lines(result) == [
        ("function", "area", "shapes/geometry.py", 4, "clean"),
        ("method", "area", "shapes/geometry.py", 21, "clean"),
    ]
    assert result["complete"] is True
    assert result["coverage"]["line"] == "coverage: python 100% bash 100%"


@pytest.mark.parametrize(
    "symbol, expected",
    [
        ("greet", [("function", "greet", "lib/common.sh", 8, "clean")]),
        ("lib/common.sh::greet", [("function", "greet", "lib/common.sh", 8, "clean")]),
        ("shapes.geometry.Rectangle", [("class", "Rectangle", "shapes/geometry.py", 14, "clean")]),
        ("bin/cleanup.sh", [("script", "cleanup.sh", "bin/cleanup.sh", 1, "clean")]),
    ],
)
def test_where_matches_a_name_or_a_qualified_name_exactly(pybash, kanban, symbol, expected):
    assert _where_lines(_ask("where", symbol, pybash, kanban)) == expected


@pytest.mark.parametrize(
    "depth, expected",
    [
        (
            1,
            [
                (1, "script", "bin/cleanup.sh", "bin/cleanup.sh", 6, "calls", True),
                (1, "function", "lib/common.sh::greet", "lib/common.sh", 9, "calls", True),
            ],
        ),
        (
            2,
            [
                (1, "script", "bin/cleanup.sh", "bin/cleanup.sh", 6, "calls", True),
                (1, "function", "lib/common.sh::greet", "lib/common.sh", 9, "calls", True),
                (2, "function", "bin/run_report.sh::main", "bin/run_report.sh", 8, "calls", True),
                (2, "script", "tests/test_common.sh", "tests/test_common.sh", 5, "calls", True),
            ],
        ),
    ],
)
def test_callers_walk_depth_levels_up_each_at_its_call_site(pybash, kanban, depth, expected):
    result = _ask("callers", "log_info", pybash, kanban, depth=depth)
    assert result["outcome"] == "answered", result["reason"]
    assert result["depth"] == depth
    assert _edge_lines(result) == expected


def test_callers_default_to_one_level(pybash, kanban):
    default = query.callers(_PROJECT, "log_info", root=pybash, kanban_root=kanban)
    assert default == query.callers(_PROJECT, "log_info", depth=1, root=pybash, kanban_root=kanban)
    assert {hit["depth"] for hit in default["hits"]} == {1}


def test_an_unresolved_attribute_call_is_a_caller_marked_unresolved(pybash, kanban):
    result = _ask("callers", "shapes.geometry.Rectangle.area", pybash, kanban)
    assert _edge_lines(result) == [(1, "function", "shapes.report.describe", "shapes/report.py", 8, "calls", False)]


@pytest.mark.parametrize(
    "depth, expected",
    [
        (
            1,
            [
                (1, "external", "python3", "bin/run_report.sh", 9, "calls", False),
                (1, "function", "lib/common.sh::greet", "lib/common.sh", 8, "calls", True),
                (1, "module", "shapes.report", "shapes/report.py", 1, "invokes", True),
            ],
        ),
        (
            2,
            [
                (1, "external", "python3", "bin/run_report.sh", 9, "calls", False),
                (1, "function", "lib/common.sh::greet", "lib/common.sh", 8, "calls", True),
                (1, "module", "shapes.report", "shapes/report.py", 1, "invokes", True),
                (2, "function", "lib/common.sh::log_info", "lib/common.sh", 4, "calls", True),
                (2, "function", "shapes.report.main", "shapes/report.py", 11, "calls", True),
            ],
        ),
    ],
)
def test_callees_walk_depth_levels_down_each_at_its_definition(pybash, kanban, depth, expected):
    result = _ask("callees", "bin/run_report.sh::main", pybash, kanban, depth=depth)
    assert result["outcome"] == "answered", result["reason"]
    assert _edge_lines(result) == expected


def test_file_lists_its_definitions_by_line_with_its_record(pybash, kanban):
    result = _ask("file", "shapes/geometry.py", pybash, kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert [(hit["kind"], hit["name"], hit["line"]) for hit in result["hits"]] == [
        ("module", "geometry", 1),
        ("function", "area", 4),
        ("function", "perimeter", 9),
        ("class", "Rectangle", 14),
        ("method", "__init__", 17),
        ("method", "area", 21),
        ("method", "perimeter", 24),
    ]
    assert {hit["file"] for hit in result["hits"]} == {"shapes/geometry.py"}
    assert result["file"]["language"] == "python"
    assert result["file"]["lines"] == 25
    assert result["file"]["confidence"] == "clean"


@pytest.mark.parametrize("spelling", ["./shapes/geometry.py", "shapes//geometry.py", "{root}/shapes/geometry.py"])
def test_file_accepts_a_dotted_doubled_or_absolute_path_inside_the_root(pybash, kanban, spelling):
    result = _ask("file", spelling.format(root=pybash), pybash, kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert result["file"]["path"] == "shapes/geometry.py"


@pytest.mark.parametrize(
    "path, reason_part",
    [
        ("notes.txt", "not a source file"),
        ("shapes/missing.py", "is not a file under"),
        ("../outside.py", "is not under the checkout root"),
    ],
)
def test_file_outside_the_graph_answers_not_indexed(pybash, kanban, path, reason_part):
    result = _ask("file", path, pybash, kanban)
    assert result["outcome"] == "not_indexed"
    assert reason_part in result["reason"]
    assert result["hits"] == []


@pytest.mark.parametrize(
    "symbol, expected",
    [
        ("area", [(1, "test", "tests.test_geometry.test_area", "tests/test_geometry.py", 5, "tests", True)]),
        (
            "Rectangle",
            [
                (
                    1,
                    "test",
                    "tests.test_geometry.test_rectangle_perimeter",
                    "tests/test_geometry.py",
                    10,
                    "tests",
                    True,
                )
            ],
        ),
        ("greet", [(1, "script", "tests/test_common.sh", "tests/test_common.sh", 5, "calls", True)]),
    ],
)
def test_tests_for_lists_the_tests_that_reach_a_symbol(pybash, kanban, symbol, expected):
    result = _ask("tests-for", symbol, pybash, kanban)
    assert result["outcome"] == "answered", result["reason"]
    assert _edge_lines(result) == expected


def test_tests_for_at_depth_two_adds_the_tests_of_its_callers(pybash, kanban):
    assert _ask("tests-for", "log_info", pybash, kanban)["hits"] == []
    deeper = _ask("tests-for", "log_info", pybash, kanban, depth=2)
    assert _edge_lines(deeper) == [(2, "script", "tests/test_common.sh", "tests/test_common.sh", 5, "calls", True)]


@pytest.mark.parametrize(
    "question, subject",
    [
        ("where", "perimeter"),
        ("callers", "perimeter"),
        ("callees", "shapes.report.main"),
        ("file", "bin/run_report.sh"),
        ("tests-for", "area"),
    ],
)
def test_every_hit_carries_kind_name_file_line_and_confidence(pybash, kanban, question, subject):
    result = _ask(question, subject, pybash, kanban)
    assert result["hits"], result["reason"]
    for hit in result["hits"]:
        assert _HIT_FIELDS <= hit.keys(), hit
        assert hit["confidence"] == "clean"


def test_a_defined_symbol_with_no_callers_answers_with_no_hits_and_the_coverage(pybash, kanban):
    result = _ask("callers", "shapes.geometry.Rectangle.__init__", pybash, kanban)
    assert result["outcome"] == "answered"
    assert result["hits"] == []
    assert result["complete"] is True
    assert [match["qualified_name"] for match in result["matches"]] == ["shapes.geometry.Rectangle.__init__"]
    assert result["coverage"]["files_indexed"] == result["coverage"]["files_seen"] == 10
    assert result["coverage"]["line"] == "coverage: python 100% bash 100%"


def test_a_symbol_defined_nowhere_answers_not_indexed_with_suggestions(pybash, kanban):
    result = _ask("where", "rectangle_area", pybash, kanban)
    assert result["outcome"] == "not_indexed"
    assert result["hits"] == []
    assert "is not defined in any indexed file" in result["reason"]
    missing = _ask("where", "Rect", pybash, kanban)
    assert missing["suggestions"][0] == "shapes.geometry.Rectangle"


def test_a_name_only_called_answers_where_not_indexed_but_lists_its_callers(pybash, kanban):
    where = _ask("where", "printf", pybash, kanban)
    assert where["outcome"] == "not_indexed"
    assert "referenced in 1 indexed file but defined in none" in where["reason"]
    callers = _ask("callers", "printf", pybash, kanban)
    assert callers["outcome"] == "answered"
    assert _edge_lines(callers) == [(1, "function", "lib/common.sh::log_info", "lib/common.sh", 5, "calls", False)]


# -- the mixed fixture: not indexed versus no callers ---------------------------


@pytest.mark.parametrize("question", ["where", "callers", "callees", "tests-for"])
def test_a_symbol_defined_only_in_an_uncovered_file_answers_not_indexed(mixed, kanban, question):
    result = _ask(question, "audit_levels", mixed, kanban)
    assert result["outcome"] == "not_indexed"
    assert result["hits"] == []
    assert result["complete"] is False
    assert result["gap"]["files_not_indexed"] == 1
    assert result["gap"]["languages"] == [{"language": "ruby", "files": 1}]
    assert [(m["file"], m["line"]) for m in result["gap"]["mentions"]] == [
        ("tools/audit.rb", 3),
        ("tools/audit.rb", 11),
    ]
    assert "tools/audit.rb:3" in result["reason"]


def test_callers_of_a_covered_script_invoked_from_an_uncovered_file_report_the_gap(mixed, kanban):
    result = _ask("callers", "bin/restock.sh", mixed, kanban)
    assert result["outcome"] == "answered"
    assert result["hits"] == []
    assert result["complete"] is False
    assert result["gap"]["mentions"] == [
        {"file": "tools/audit.rb", "language": "ruby", "line": 8, "text": 'system("bash", "bin/restock.sh")'}
    ]
    assert "1 file is not indexed (ruby) and could call it" in result["reason"]
    assert "tools/audit.rb:8" in result["reason"]
    assert result["coverage"]["line"] == "coverage: python 100% bash 100% ruby 0% (1 file not indexed)"


def test_in_a_partial_graph_callers_found_are_still_an_incomplete_answer(mixed, kanban):
    result = _ask("callers", "needs_restock", mixed, kanban)
    assert result["state"] == "partial"
    assert [(hit["qualified_name"], hit["line"]) for hit in result["hits"]] == [
        ("inventory.report.restock_list", 9),
        ("tests.test_stock.test_needs_restock_at_the_level", 9),
    ]
    assert result["complete"] is False
    assert result["gap"]["mentions"] == []


def test_callees_and_file_of_covered_code_are_complete_in_a_partial_graph(mixed, kanban):
    assert _ask("callees", "run_report", mixed, kanban)["complete"] is True
    assert _ask("file", "bin/restock.sh", mixed, kanban)["complete"] is True


def test_an_uncovered_file_answers_not_indexed_with_its_record(mixed, kanban):
    result = _ask("file", "tools/audit.rb", mixed, kanban)
    assert result["outcome"] == "not_indexed"
    assert "ruby, which no extractor reads" in result["reason"]
    assert result["file"]["extractor"] is None
    assert result["file"]["confidence"] == "unparsed"


# -- a name reached through a package re-export ------------------------------------

_REEXPORT_TREE = {
    "pkg/core.py": "def target():\n    return 1\n",
    "pkg/__init__.py": "from pkg.core import target\n",
    "pkg/app.py": "from pkg import target\n\n\ndef app_main():\n    return target()\n",
    "tests/test_app.py": "from pkg import target\n\n\ndef test_via_package():\n    assert target() == 1\n",
}


def _tree(root: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "init",
    [_REEXPORT_TREE["pkg/__init__.py"], "from pkg.mid import target\n"],
    ids=["one-re-export", "two-re-exports"],
)
def test_callers_callees_and_tests_for_follow_a_package_re_export(tmp_path, kanban, init):
    files = {**_REEXPORT_TREE, "pkg/__init__.py": init, "pkg/mid.py": "from pkg.core import target\n"}
    root = _tree(tmp_path / "tree", files)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built

    callers = _ask("callers", "target", root, kanban)
    assert [(hit["qualified_name"], hit["file"], hit["line"]) for hit in callers["hits"]] == [
        ("pkg.app.app_main", "pkg/app.py", 5),
        ("tests.test_app.test_via_package", "tests/test_app.py", 5),
    ], callers
    tests = _ask("tests-for", "target", root, kanban)
    assert [hit["file"] for hit in tests["hits"]] == ["tests/test_app.py"]
    callees = _ask("callees", "app_main", root, kanban)
    assert [(hit["kind"], hit["qualified_name"], hit["resolved"]) for hit in callees["hits"]] == [
        ("function", "pkg.core.target", True)
    ]


def test_a_re_export_cycle_answers_with_the_unresolved_name_and_no_wrong_caller(tmp_path, kanban):
    files = {"pkg/__init__.py": "from pkg.a import loop\n", "pkg/a.py": "from pkg import loop\n",
             "go.py": "from pkg import loop\n\n\ndef run():\n    loop()\n"}  # fmt: skip
    root = _tree(tmp_path / "tree", files)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built

    callees = _ask("callees", "run", root, kanban)
    assert [(hit["kind"], hit["qualified_name"], hit["resolved"]) for hit in callees["hits"]] == [
        ("external", "pkg.loop", False)
    ]


# -- a Python file the parser rejects -----------------------------------------------

_SEVEN_MODULES = {f"m{n}.py": f"def f{n}():\n    return {n}\n" for n in range(1, 8)}


def test_a_python_file_the_parser_rejects_is_not_indexed_and_every_answer_says_so(tmp_path, kanban):
    root = _tree(tmp_path / "tree", _SEVEN_MODULES)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    _tree(root, {"broken.py": "from m1 import f1\n\n\ndef g(:\n    f1()\n"})
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built

    status = query.status(_PROJECT, root=root, kanban_root=kanban)
    assert status["files"] == {"indexed": 7, "seen": 8}
    assert status["state"] == "partial"
    assert "python (1 file, python_ast could not parse broken.py:4: " in status["state_reason"], status
    callers = _ask("callers", "f1", root, kanban)
    assert (callers["outcome"], callers["complete"]) == ("answered", False)
    assert callers["gap"]["mentions"][0]["file"] == "broken.py"
    unread = _ask("file", "broken.py", root, kanban)
    assert unread["outcome"] == "not_indexed"
    assert unread["reason"].startswith("broken.py was not read: python_ast could not parse broken.py:4: "), unread
    assert unread["reason"].endswith("; it is not indexed")
    assert (unread["file"]["extractor"], unread["file"]["confidence"]) == (None, "unparsed")


# -- status ------------------------------------------------------------------------


def _independent_sizes(root: pathlib.Path) -> dict:
    """The size census of a Python-and-bash tree counted directly: files, lines, code lines, tests."""
    languages: dict[str, dict] = {}
    tests = {"files": 0, "lines": 0, "functions": 0}
    for path in sorted(root.rglob("*")):
        language = _LANGUAGE_BY_SUFFIX.get(path.suffix)
        if language is None or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        code = [line for line in lines if line.strip() and not line.strip().startswith("#")]
        entry = languages.setdefault(language, {"language": language, "files": 0, "lines": 0, "code_lines": 0})
        entry["files"] += 1
        entry["lines"] += len(lines)
        entry["code_lines"] += len(code)
        if "tests" in path.relative_to(root).parts[:-1]:
            tests["files"] += 1
            tests["lines"] += len(lines)
            if language == "python":
                # A test module and every function in it are test nodes.
                functions = [
                    n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
                ]
                tests["functions"] += 1 + len(functions)
    ordered = sorted(languages.values(), key=lambda item: (-item["code_lines"], -item["files"], item["language"]))
    return {"languages": ordered, "tests": tests}


def _table_counts(graph: str) -> tuple[int, int]:
    conn = sqlite3.connect(graph)
    try:
        return tuple(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("nodes", "edges"))
    finally:
        conn.close()


def test_status_reports_the_state_figures_and_last_build_of_the_fixture(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    build = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    result = query.status(_PROJECT, root=root, kanban_root=kanban)
    assert result["outcome"] == "answered"
    assert (result["state"], result["rule"]) == ("available", "all_covered")
    assert result["reason"] == "every source language is indexed: python, bash"
    assert result["root"] == str(root.resolve())
    assert result["built"] is True
    assert result["graph"] == build.graph
    assert result["files"] == {"indexed": 10, "seen": 10}
    assert (result["nodes"], result["edges"]) == _table_counts(build.graph) == (build.nodes, build.edges)
    assert result["sizes"] == _independent_sizes(root)
    assert [(item["language"], item["pct"], item["mode"]) for item in result["coverage"]["languages"]] == [
        ("python", 100.0, "ast"),
        ("bash", 100.0, "tree-sitter"),
    ]
    assert result["coverage"]["bash_mode"] == "tree-sitter"
    assert result["built_at"] == result["updated_at"] == build.built_at


def test_status_reports_a_refresh_as_the_last_update_and_the_edited_figures(pybash, kanban):
    before = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    (pybash / "shapes" / "geometry.py").write_text(
        (pybash / "shapes" / "geometry.py").read_text(encoding="utf-8")
        + "\n\ndef volume(w, h, d):\n    return w * h * d\n",
        encoding="utf-8",
    )
    refreshed = builder.refresh(_PROJECT, pybash, kanban_root=kanban)
    after = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    assert after["updated_at"] == refreshed.built_at
    assert after["built_at"] == before["built_at"]
    assert after["sizes"] == _independent_sizes(pybash)
    assert after["sizes"]["languages"][1] == before["sizes"]["languages"][1]
    assert after["nodes"] == before["nodes"] + 1


def test_status_carries_the_cold_build_seconds_the_graph_records_and_omits_them_when_none(pybash, kanban):
    graph = builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path
    with GraphStore(graph) as store:
        recorded = float(store.get_meta(builder.META_COLD_BUILD_SECONDS))
    result = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    assert result["cold_build_seconds"] == recorded
    keys = list(result)
    assert keys[keys.index("updated_at") + 1] == "cold_build_seconds"

    conn = sqlite3.connect(graph)
    conn.execute("DELETE FROM meta WHERE key = ?", (builder.META_COLD_BUILD_SECONDS,))
    conn.commit()
    conn.close()
    assert "cold_build_seconds" not in query.status(_PROJECT, root=pybash, kanban_root=kanban)


def test_status_of_a_git_checkout_names_its_commit(tmp_path, kanban):
    root = _copy(tmp_path, "pybash")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert query.status(_PROJECT, root=root, kanban_root=kanban)["commit"] == _git(root, "rev-parse", "HEAD").strip()


def _docs_of(root: pathlib.Path, kanban: pathlib.Path) -> dict:
    return query.status(_PROJECT, root=root, kanban_root=kanban)["docs"]


def test_status_reports_the_docs_the_doc_tables_hold_last_of_its_keys(tmp_path, kanban):
    root = _copy(tmp_path, "pydocs")
    build = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    result = query.status(_PROJECT, root=root, kanban_root=kanban)
    with GraphStore(build.graph) as store:
        counts = store.doc_counts()
        recorded = builder.read_docs_state(store)
    assert list(result)[-1] == "docs"
    assert result["docs"] == {
        "state": "indexed",
        "reason": "",
        "files": counts["doc_files"],
        "skipped": recorded.skipped,
        "mentions": counts["doc_mentions"],
        "unresolved": counts["doc_unresolved"],
    }
    assert (counts["doc_files"], counts["doc_mentions"], counts["doc_unresolved"]) == (5, 8, 1)


def _raise_in_link_docs(*args, **kwargs):
    raise RuntimeError("shimmed doc pass failure")


@pytest.mark.parametrize(
    "variant, expected",
    [
        ("off", {"state": "off", "reason": ""}),
        ("fails", {"state": "not indexed", "reason": "the doc pass failed: RuntimeError: shimmed doc pass failure"}),
    ],
)
def test_status_reports_docs_off_or_not_indexed_with_the_reason_and_zero_figures(
    tmp_path, kanban, monkeypatch, variant, expected
):
    root = _copy(tmp_path, "pydocs")
    if variant == "off":
        (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\ndoc_links = false\n")
    else:
        monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    assert _docs_of(root, kanban) == {**expected, "files": 0, "skipped": 0, "mentions": 0, "unresolved": 0}


def test_status_of_a_graph_that_recorded_no_docs_state_reads_not_indexed(tmp_path, kanban):
    root = _copy(tmp_path, "pydocs")
    build = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    conn = sqlite3.connect(build.graph)
    conn.execute("DELETE FROM meta WHERE key = ?", (builder.META_DOCS,))
    conn.commit()
    conn.close()
    docs = _docs_of(root, kanban)
    assert (docs["state"], docs["mentions"]) == ("not indexed", 0)
    assert docs["reason"] == "the last build recorded no docs state; a refresh does"


# -- graphs that cannot answer ---------------------------------------------------


_QUESTIONS = [("where", "main"), ("callers", "main"), ("callees", "main"), ("file", "server/Main.hs")]
_QUESTIONS += [("tests-for", "main")]


@pytest.mark.parametrize("question, subject", _QUESTIONS)
def test_an_unavailable_project_reports_status_and_answers_unavailable_with_its_reason(
    tmp_path, kanban, question, subject
):
    root = _copy(tmp_path, "main_uncovered")
    assert not builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    state = query.status(_PROJECT, root=root, kanban_root=kanban)
    assert (state["outcome"], state["state"], state["rule"]) == (
        "unavailable",
        "unavailable",
        "main_language_uncovered",
    )
    assert "the main language, haskell" in state["reason"]
    assert state["built"] is False
    assert state["coverage"]["line"] == "coverage: haskell 0% bash 100% python 100% (1 file not indexed)"
    answer = _ask(question, subject, root, kanban)
    assert (answer["outcome"], answer["state"], answer["reason"]) == ("unavailable", "unavailable", state["reason"])
    assert answer["hits"] == []
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


@pytest.mark.parametrize("question, subject", [("status", ""), ("where", "area"), ("callers", "area")])
def test_enabled_false_after_a_build_makes_the_built_graph_unavailable(pybash, kanban, question, subject):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    result = _ask(question, subject, pybash, kanban)
    assert (result["outcome"], result["rule"]) == ("unavailable", "disabled")
    assert "enabled = false" in result["reason"]


@pytest.mark.parametrize("question, subject", [("status", ""), ("where", "area"), ("file", "shapes/report.py")])
def test_a_root_with_no_graph_answers_not_built_naming_the_build_and_writes_nothing(
    tmp_path, kanban, question, subject
):
    root = _copy(tmp_path, "pybash")
    result = _ask(question, subject, root, kanban)
    assert result["outcome"] == "not_built"
    assert result["state"] == "available"
    verb = kanban / "scripts" / "code-graph.sh"
    assert result["remedy"] == f"{verb} --project {_PROJECT} --root {root.resolve()} refresh"
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)
    assert shutil.which(shlex.split(result["remedy"])[0]) == str(verb)
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists()


def test_an_unreadable_graph_answers_not_built_saying_why(pybash, kanban):
    graph = builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path
    graph.write_bytes(b"not a database")
    result = _ask("where", "area", pybash, kanban)
    assert result["outcome"] == "not_built"
    assert "cannot be read" in result["reason"]
    assert graph.read_bytes() == b"not a database"


@pytest.mark.parametrize("case", ["no-graph", "unreadable", "unavailable", "disabled"])
def test_a_root_that_cannot_answer_reports_its_docs_not_indexed_with_a_reason(tmp_path, kanban, case):
    root = _copy(tmp_path, "main_uncovered" if case == "unavailable" else "pydocs")
    if case != "no-graph":
        builder.cold_build(_PROJECT, root, kanban_root=kanban)
    if case == "unreadable":
        builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.write_bytes(b"not a database")
    if case == "disabled":
        (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n")
    result = query.status(_PROJECT, root=root, kanban_root=kanban)
    expected = "the code graph is unavailable" if result["outcome"] == "unavailable" else result["reason"]
    assert result["outcome"] == ("not_built" if case in ("no-graph", "unreadable") else "unavailable")
    assert result["docs"] == {
        "state": "not indexed",
        "reason": expected,
        "files": 0,
        "skipped": 0,
        "mentions": 0,
        "unresolved": 0,
    }
    assert expected


# -- a language the missing language pack leaves uncovered --------------------------

_GENERIC_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"
_PACK_ABSENT = "language pack not installed"


@pytest.fixture
def no_pack(monkeypatch):
    """The shipped registry as it loads without the language pack: Python and bash read, the generic module skipped."""
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    skipped = {_GENERIC_MODULE: "tree_sitter_language_pack would not import (made unimportable by the test)"}
    monkeypatch.setattr(builder, "_registry", lambda given: (given, {}) if given is not None else (registry, skipped))


def test_a_language_the_missing_pack_leaves_uncovered_says_why_in_every_answer(tmp_path, kanban, no_pack):
    root = _copy(tmp_path, "mixed")
    (root / "lib" / "probe.c").write_text("int probe(void) { return 0; }\n", encoding="utf-8")
    # Two of eight files uncovered is below the default floor; the partial rule is the one under test.
    project_cfg = kanban / "projects" / _PROJECT / "project.cfg"
    project_cfg.write_text("[codegraph]\nmin_coverage_pct = 50\n", encoding="utf-8")
    build = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    assert (build.verdict.state.value, build.verdict.rule) == ("partial", "languages_uncovered")
    assert "ruby (1 file), c (1 file, language pack not installed)" in build.verdict.reason

    for result in (
        query.status(_PROJECT, root=root, kanban_root=kanban),
        _ask("where", "audit_levels", root, kanban),
        _ask("callers", "cleanup", root, kanban),
    ):
        reasons = {item["language"]: item["reason"] for item in result["coverage"]["languages"]}
        assert reasons == {"python": "", "bash": "", "ruby": "", "c": _PACK_ABSENT}, result["question"]
        assert result["state_reason"] == build.verdict.reason

    c_file = _ask("file", "lib/probe.c", root, kanban)
    assert c_file["reason"] == (
        "lib/probe.c is c, which no extractor reads (language pack not installed); it is not indexed"
    )
    ruby_file = _ask("file", "tools/audit.rb", root, kanban)
    assert ruby_file["reason"] == "tools/audit.rb is ruby, which no extractor reads; it is not indexed"


def _strip_reasons(census: dict) -> dict:
    """*census* as a build before language reasons recorded it: no ``reason`` key in any coverage entry."""
    for entry in census["coverage"]:
        entry.pop("reason")
    return census


def test_a_graph_recorded_without_language_reasons_still_answers_status(pybash, kanban):
    expected = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    with GraphStore(builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path) as store:
        census = _strip_reasons(json.loads(store.get_meta(builder.META_CENSUS)))
        store.set_meta(builder.META_CENSUS, json.dumps(census, sort_keys=True))
    result = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    assert result == expected
    assert [item["reason"] for item in result["coverage"]["languages"]] == ["", ""]


def test_a_verdict_recorded_without_language_reasons_still_answers_status(tmp_path, kanban):
    root = _copy(tmp_path, "main_uncovered")
    assert not builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    expected = query.recorded_status(_PROJECT, root=root, kanban_root=kanban)
    path = builder.locate(_PROJECT, root, kanban_root=kanban).verdict_path
    record = json.loads(path.read_text(encoding="utf-8"))
    record["census"] = _strip_reasons(record["census"])
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    result = query.recorded_status(_PROJECT, root=root, kanban_root=kanban)
    assert result == expected
    assert (result["outcome"], result["census_source"]) == ("unavailable", "last_build")
    assert {item["reason"] for item in result["coverage"]["languages"]} == {""}


# -- recorded_status: the cache alone --------------------------------------------


@pytest.fixture
def no_listing(monkeypatch):
    """Make listing, walking or assessing a checkout root fail the test."""

    def refuse(*args, **kwargs):
        raise AssertionError(f"recorded_status read the checkout root: {args!r}")

    for name in ("list_files", "_walk", "assess"):
        monkeypatch.setattr(builder, name, refuse)


def _recorded(root: pathlib.Path, kanban: pathlib.Path) -> dict:
    return query.recorded_status(_PROJECT, root=root, kanban_root=kanban)


@pytest.mark.parametrize("fixture", ["pybash", "mixed"])
def test_recorded_status_of_a_built_graph_is_status_with_its_census_source(tmp_path, kanban, fixture, monkeypatch):
    root = _copy(tmp_path, fixture)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    expected = query.status(_PROJECT, root=root, kanban_root=kanban)
    for name in ("list_files", "_walk", "assess"):
        monkeypatch.setattr(builder, name, lambda *a, **k: pytest.fail("the checkout root was read"))
    assert _recorded(root, kanban) == {**expected, "census_source": "graph"}


def test_recorded_status_of_an_unavailable_build_reads_the_recorded_verdict_and_census(tmp_path, kanban, monkeypatch):
    root = _copy(tmp_path, "main_uncovered")
    built = builder.cold_build(_PROJECT, root, kanban_root=kanban)
    live = query.status(_PROJECT, root=root, kanban_root=kanban)
    recorded_at = builder.read_verdict(builder.locate(_PROJECT, root, kanban_root=kanban)).recorded_at
    for name in ("list_files", "_walk", "assess"):
        monkeypatch.setattr(builder, name, lambda *a, **k: pytest.fail("the checkout root was read"))

    result = _recorded(root, kanban)

    assert (result["outcome"], result["state"], result["rule"]) == ("unavailable", "unavailable", built.verdict.rule)
    assert result["reason"] == built.verdict.reason == live["reason"]
    assert (result["coverage"], result["sizes"], result["files"]) == (live["coverage"], live["sizes"], live["files"])
    assert (result["census_source"], result["updated_at"], result["built"]) == ("last_build", recorded_at, False)


def test_recorded_status_with_the_graph_turned_off_and_no_build_is_unavailable_with_no_census(
    tmp_path, kanban, no_listing
):
    root = _copy(tmp_path, "pybash")
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    result = _recorded(root, kanban)
    assert (result["outcome"], result["rule"], result["census_source"]) == ("unavailable", "disabled", "none")
    assert "enabled = false" in result["reason"]
    assert (result["files"], result["nodes"], result["edges"]) == ({"indexed": 0, "seen": 0}, 0, 0)


def test_recorded_status_with_no_graph_and_no_record_is_not_built_and_writes_nothing(tmp_path, kanban, no_listing):
    root = _copy(tmp_path, "pybash")
    result = _recorded(root, kanban)
    assert (result["outcome"], result["census_source"], result["rule"]) == ("not_built", "none", "")
    verb = kanban / "scripts" / "code-graph.sh"
    assert result["remedy"] == f"{verb} --project {_PROJECT} --root {root.resolve()} refresh"
    assert "has recorded a census" in result["state_reason"]
    assert json.loads(json.dumps(result)) == result
    assert not (kanban / "projects" / _PROJECT / "codegraph").exists()


def test_recorded_status_of_an_unreadable_graph_is_not_built_saying_why(pybash, kanban, no_listing):
    builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path.write_bytes(b"not a database")
    result = _recorded(pybash, kanban)
    assert (result["outcome"], result["census_source"]) == ("not_built", "none")
    assert "cannot be read" in result["reason"]


# -- the result's form, and what asking writes ----------------------------------


@pytest.mark.parametrize(
    "fixture, question, subject",
    [
        ("pybash", "status", ""),
        ("pybash", "callers", "area"),
        ("pybash", "file", "shapes/geometry.py"),
        ("mixed", "where", "audit_levels"),
        ("mixed", "tests-for", "needs_restock"),
        ("main_uncovered", "callees", "main"),
    ],
)
def test_every_result_is_plain_json_data_with_the_common_fields(tmp_path, kanban, fixture, question, subject):
    root = _copy(tmp_path, fixture)
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    depth = {"depth": 2} if question in {"callers", "tests-for"} else {}
    result = _ask(question, subject, root, kanban, **depth)
    assert json.loads(json.dumps(result)) == result
    for field in ("question", "subject", "project", "root", "outcome", "reason", "state", "coverage", "sizes"):
        assert field in result, field
    assert result["question"] == question


def _snapshot(directory: pathlib.Path) -> dict[str, str]:
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(directory).parts
    }


def test_asking_writes_nothing_in_the_checkout_or_the_cache(tmp_path, kanban):
    root = _copy(tmp_path, "mixed")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    builder.cold_build(_PROJECT, root, kanban_root=kanban)
    checkout, cache = _snapshot(root), _snapshot(kanban)
    mtimes = {path: os.stat(path).st_mtime_ns for path in kanban.rglob("*") if path.is_file()}
    for question, subject in [*_QUESTIONS, ("status", ""), ("where", "audit_levels"), ("file", "tools/audit.rb")]:
        _ask(question, subject, root, kanban, **({"depth": 3} if question in {"callers", "callees"} else {}))
    assert _git(root, "status", "--porcelain", "--ignored") == ""
    assert _snapshot(root) == checkout
    assert _snapshot(kanban) == cache
    assert {path: os.stat(path).st_mtime_ns for path in kanban.rglob("*") if path.is_file()} == mtimes


@pytest.mark.parametrize("spelling", ["tests_for", "TESTS-FOR", " tests-for "])
def test_ask_reads_a_question_name_liberally(pybash, kanban, spelling):
    assert _ask(spelling, "area", pybash, kanban) == query.tests_for(_PROJECT, "area", root=pybash, kanban_root=kanban)


@pytest.mark.parametrize(
    "question, subject, depth, message",
    [
        ("whence", "area", 1, "is not one of: where, callers"),
        ("callers", "  ", 1, "is blank"),
        ("callers", "area", 0, "at least 1"),
        ("callees", "area", "two", "at least 1"),
        ("tests-for", "area", True, "at least 1"),
    ],
)
def test_a_bad_question_subject_or_depth_is_refused_naming_it(pybash, kanban, question, subject, depth, message):
    with pytest.raises(ValueError, match=message):
        _ask(question, subject, pybash, kanban, depth=depth)


def test_a_depth_given_as_digits_is_read_as_a_number(pybash, kanban):
    assert _ask("callers", "log_info", pybash, kanban, depth="2") == _ask(
        "callers", "log_info", pybash, kanban, depth=2
    )


def test_a_project_the_kanban_does_not_hold_is_refused_by_the_builder(tmp_path, kanban):
    with pytest.raises(builder.BuildRefused) as refused:
        query.status("absent", root=_copy(tmp_path, "pybash"), kanban_root=kanban)
    assert refused.value.error == "codegraph_build.project_missing"


# -- test data, partly read files and directories the build did not enter --------

_PY_APP = {
    "app/main.py": "def handler():\n    return helper()\n\n\ndef helper():\n    return 1\n",
    "tests/test_main.py": "from app.main import handler\n\n\ndef test_handler():\n    assert handler() == 1\n",
    "tests/fixtures/sample.rb": "def handler\n  1\nend\n",
    "tests/fixtures/app.js": "function handler() { return 1; }\n",
}


def test_test_data_the_census_leaves_out_never_makes_an_answer_incomplete(tmp_path, kanban):
    root = _tree(tmp_path / "app", _PY_APP)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    for question in ("where", "callers", "tests-for"):
        result = _ask(question, "handler", root, kanban)
        assert result["complete"] is True, (question, result["reason"])
        assert result["gap"]["files_not_indexed"] == 0
        assert "incomplete" not in result["reason"] and "not indexed" not in result["reason"]


def test_a_file_in_an_unread_language_outside_test_data_still_makes_an_answer_incomplete(tmp_path, kanban):
    # Ruby outside a test directory makes ruby a project language, so the Ruby test fixture counts as well;
    # enough Python beside them keeps the coverage above the default floor.
    more = {f"app/part_{n}.py": f"def part_{n}():\n    return {n}\n" for n in range(8)}
    root = _tree(tmp_path / "app", {**_PY_APP, **more, "tools/audit.rb": "handler\n"})
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    result = _ask("where", "handler", root, kanban)
    assert result["complete"] is False
    assert result["gap"]["files_not_indexed"] == 2
    assert result["gap"]["languages"] == [{"language": "ruby", "files": 2}]
    assert [(m["file"], m["line"]) for m in result["gap"]["mentions"]] == [
        ("tests/fixtures/sample.rb", 1),
        ("tools/audit.rb", 1),
    ]
    assert "2 files are not indexed (ruby)" in result["reason"]


# The grammar misreads the parameter expansion on line 7 and recovers over the rest of the file.
_MISREAD_SCRIPT = """\
#!/bin/bash
first() {
    echo first
}
note() {
    local rest="$1"
    marker="${rest%%\\]*}"
    echo "$marker"
}
after_one() {
    echo one
}
after_two() {
    first
}
"""


def test_functions_in_a_bash_error_region_answer_and_the_partly_read_file_makes_them_incomplete(tmp_path, kanban):
    pytest.importorskip("tree_sitter_bash", reason="the error regions come from the tree-sitter grammar")
    root = _tree(tmp_path / "bashy", {"a.sh": _MISREAD_SCRIPT})
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    status = query.status(_PROJECT, root=root, kanban_root=kanban)
    assert status["files_partly_read"] == 1
    where = _ask("where", "after_one", root, kanban)
    assert where["outcome"] == "answered"
    assert [(hit["name"], hit["line"]) for hit in where["hits"]] == [("after_one", 10)]
    callers = _ask("callers", "first", root, kanban)
    assert [(hit["name"], hit["line"]) for hit in callers["hits"]] == [("after_two", 14)]
    assert callers["complete"] is False
    assert callers["gap"]["files_not_indexed"] == 0
    assert callers["gap"]["files_partly_read"] == 1
    assert ("a.sh", 14) in [(m["file"], m["line"]) for m in callers["gap"]["partly_read_mentions"]]
    assert "1 file is partly read and could call it" in callers["reason"]
    assert "a.sh:" in callers["reason"]


def test_a_name_off_every_error_region_answers_complete_in_a_partly_read_file(tmp_path, kanban):
    pytest.importorskip("tree_sitter_bash", reason="the error regions come from the tree-sitter grammar")
    root = _tree(tmp_path / "bashy", {"a.sh": _MISREAD_SCRIPT})
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    unrelated = _ask("where", "nowhere_named", root, kanban)
    assert unrelated["gap"]["files_partly_read"] == 0
    assert unrelated["gap"]["partly_read_mentions"] == []
    first = _ask("callees", "after_two", root, kanban)
    assert first["complete"] is True


def _repository(root: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    _tree(root, files)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return root


_OUTER = {
    "app/main.py": "def handler():\n    return 1\n",
    "app/use.py": "from app.main import handler\n\n\ndef use():\n    return handler()\n",
}
_INNER = {"lib/inner.py": "from app.main import handler\n\n\ndef inner():\n    return handler()\n"}


def test_a_submodule_and_a_nested_repository_are_named_unread_and_make_answers_incomplete(tmp_path, kanban):
    root = _repository(tmp_path / "outer", _OUTER)
    _repository(root / "vendor" / "sub", _INNER)
    _git(root, "add", "vendor/sub")
    _git(root, "commit", "-q", "-m", "add the submodule")
    _repository(root / "nested", _INNER)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    status = query.status(_PROJECT, root=root, kanban_root=kanban)
    assert status["unread_directories"] == [
        {"path": "nested", "kind": "nested repository"},
        {"path": "vendor/sub", "kind": "submodule"},
    ]
    assert status["files"] == {"indexed": 2, "seen": 2}
    callers = _ask("callers", "handler", root, kanban)
    assert [hit["name"] for hit in callers["hits"]] == ["use"]
    assert callers["complete"] is False
    assert callers["gap"]["directories_not_read"] == status["unread_directories"]
    assert (
        "2 directories are not read (nested, a nested repository; vendor/sub, a submodule) and could call it"
        in callers["reason"]
    )


def test_a_repository_with_no_submodule_or_nested_repository_names_none_and_answers_complete(tmp_path, kanban):
    root = _repository(tmp_path / "outer", _OUTER)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    assert query.status(_PROJECT, root=root, kanban_root=kanban)["unread_directories"] == []
    callers = _ask("callers", "handler", root, kanban)
    assert callers["complete"] is True
    assert callers["gap"]["directories_not_read"] == []
    assert "not read" not in callers["reason"]
