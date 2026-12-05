"""
test_codegraph_main.py
======================
Unit tests for pgai_agent_kanban.codegraph.__main__ — the code-graph command
line, ``python3 -m pgai_agent_kanban.codegraph``:

  - On the Python-plus-bash fixture each question subcommand prints one
    ``kind name file:line [confidence]`` line per hit and then
    ``coverage: python 100% bash 100%``, and exits 0; the shared flags work
    before or after the subcommand, and ``--depth`` walks that many levels.
  - A question on a root with no graph builds it first, writing nothing in
    the checkout; ``status`` never builds, and its ``build it:`` line names
    the installed scripts/code-graph.sh, which pasted into a shell started
    outside the kanban root builds the graph.
  - ``--json`` prints the query module's result unchanged, for every question
    and for status; refresh and rebuild print the builder's result.
  - On the mixed fixture a symbol defined only in the uncovered file exits 4
    with ``not indexed``, and the callers of a script called only from it read
    ``incomplete``, never an empty answer.
  - ``impact --tests-only`` lists a test that calls the changed function
    through a package re-export. With a Python file the parser rejects,
    callers of a name it mentions read ``incomplete``, ``file`` on it exits 4
    with the parser's message, and status shows 7 of 8 files indexed.
  - On the main-language-uncovered fixture, and with ``enabled = false``,
    every subcommand exits 3 with the reason and builds nothing.
  - status prints the figures the query module returns, and --json carries
    the last cold build's seconds and the health object (``not checked`` with
    no record). On the pydocs fixture status prints one docs line after the
    tests line, ``docs: N files, M mentions, U unresolved``, ``docs: off``
    with doc_links = false, or ``docs: not indexed (<reason>)`` with the doc
    pass shimmed to fail or no graph built, agreeing with --json's docs and
    exiting 0 in every case; refresh and rebuild
    run the builder and print what it did. With the language pack absent the
    C fixture is unavailable, its state names the missing pack and its line
    reads ``c: no extractor (language pack not installed), ...``, with the
    same reason in --json; ruby, which no shipped query covers, still reads
    ``ruby: not indexed, ...``.
  - health, on the Python-plus-bash fixture as the project's dev tree, prints
    the verdict line, one line per probe and the repairs tried: healthy with
    no repair (exit 0), repaired by one refresh after a commit (exit 0),
    degraded with --no-repair on a removed cache (exit 3, the cache untouched
    and no build scratch file), not applicable with enabled = false (exit 0).
    --json prints exactly the bytes health.json holds. An unknown flag, and
    --no-repair given to another subcommand, exit 2; --root is refused with
    the error contract and a remedy that reruns the installed verb. status
    then prints one health line from the stored record and carries the
    record as its health object, never running the check.
  - A bad flag, argument or project exits 2, with the error contract on
    stderr for the module's own refusals; a project with no configured
    checkout root, or a build that fails, exits 3. Each of the module's own
    remedies starts with the installed scripts/code-graph.sh under the kanban
    root, and pasted into a shell started outside it, runs.
  - On the call-chain fixture impact prints the changed, callers (depth N)
    and tests sections in the hit form, then the coverage line, and exits 0;
    --depth 0 is accepted for impact alone, before or after the subcommand,
    and its default is 2. --tests-only prints only the unique covering test
    files, nothing when none cover the change; --json prints the impact
    module's result unchanged, and the two together are refused. A changed
    file the graph does not index is listed under changed as not indexed;
    exit 4 only when every changed file is.
  - map on the Python-plus-bash fixture prints the golden map and exits 0;
    --budget-lines caps the printed lines, the coverage line included, and
    0 or a non-number exits 2; --json prints the repomap module's result
    unchanged; on a root with no graph it builds first; with enabled =
    false it exits 3 with the reason; a budget config warning goes to stderr.
  - pack --symbol area prints the golden pack and exits 0; every repeated
    --symbol and --file reaches the answer; --budget-lines caps the printed
    lines; --json prints the pack module's result unchanged, its entries the
    text's; no --symbol and no --file exits 2 with the error contract and a
    remedy that reruns the installed verb; every name not indexed exits 4.
  - search rect prints the golden hits and the coverage line, --limit 3 three
    hits then ``more: 2 not shown``; every --kind given is kept and only
    those; a quoted text of several words is one argument; --json prints the
    search module's result unchanged and the text is its lines; no match
    exits 4 printing what where prints; a blank text, an unknown kind and a
    limit outside 1 to 200 exit 2 with the error contract, building nothing;
    on a root with no graph it builds first; unavailable exits 3; --kind and
    --limit after any other subcommand exit 2.
  - docs-for on the pydocs fixture: SYMBOL, --file PATH, --for-changes
    --changed PATH... and --unresolved each print the golden output (one
    ``doc`` line per mention, one ``unresolved`` line per unresolved mention,
    then the docs line and the coverage line) and exit 0, building the graph
    first on a root with none; after a script the docs name is deleted, by a
    given list or from git, --for-changes lists each doc naming it on an
    ``unresolved`` line. A symbol no doc mentions prints the docs and coverage
    lines alone and exits 0; an unknown symbol or file exits 4. No form,
    two forms, or --changed/--base with another form exit 2 with the error
    contract and a remedy that reruns the installed verb, building nothing.
    --for-changes on a root that is not a git checkout, or with a --base that
    names no commit, exits 2 with the codegraph_changes key and a message that
    does not say impact; its remedy reruns docs-for --for-changes and, pasted
    into a shell started outside the kanban root, exits 0.
    enabled = false, doc_links = false and a failing doc pass exit 3. --json
    prints the docs_for module's result unchanged for each form.
  - Each subcommand's SYMBOL, PATH or TEXT argument carries help text, and
    impact's help names --changed, --base and --tests-only.
  - With project plugins (the fixtures under plugins/, in a project with a
    generated name): the .foo plugin's definition is found by where and status
    counts foo as indexed. A plugin that fails to import, raises on every
    file, or claims .py prints exactly one "plugin failed:" line in refresh,
    rebuild and status (and one plugin_failures entry in --json), every run
    exits 0, its files read as not indexed, and python stays with ast; the
    Python and bash lines equal those of a project with no plugin. status of
    a root with no graph names the plugin that fails to load and builds nothing.
    On a root of .bar files only, where bar_raises's failure leaves the main
    language unread, refresh and status both exit 3 as unavailable with the
    same reason, both print the one "plugin failed:" line and the coverage
    line "coverage: bar 0% (2 files not indexed)", and status reads bar as not
    indexed, in text and in --json alike.
  - extractors, on the Python-plus-bash fixture in a project holding the .foo
    plugin, prints one ``extractor:`` line per registered extractor (python_ast,
    the bash extractor in force, one generic_treesitter line per language when
    the language pack is installed, foo_lines as project) and ``uncovered: none``;
    --json prints the listing function's result unchanged. It names ruby as
    uncovered on the mixed fixture, and with the language pack absent the C
    fixture's c with ``no extractor (language pack not installed)``, exiting 0
    where status exits 3; a plugin that fails to load prints its
    ``plugin failed:`` line. It builds nothing.
  - Run with PGAI_TASK_ID and PGAI_TASKS_DIR naming a sandbox task folder,
    every subcommand run adds one to its count in the task's
    artifacts/codegraph_queries.json, whatever the outcome (a docs-for run
    adds one to docs-for and leaves every other count alone; a search run,
    answered, missed or refused, adds one to search); with either
    variable unset, or naming no folder, nothing is written. With the record
    unwritable, stdout, stderr and the exit code equal those of the same run
    outside a task.

Each checkout is a copy of a fixture under team/tests/fixtures/codegraph/ in
tmp_path, and the kanban root is a throwaway directory under tmp_path set
through KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH, the variables the module
reads.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import uuid

import pytest

from pgai_agent_kanban.codegraph import __main__ as cli
from pgai_agent_kanban.codegraph import (
    builder,
    docs_for,
    extractor_listing,
    health,
    impact,
    pack,
    query,
    repomap,
    search,
)
from pgai_agent_kanban.codegraph.extractors import base as extractors_base
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry, load_extractors
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor
from pgai_agent_kanban.metrics import codegraph_queries
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_MAP_GOLDEN = _FIXTURES / "golden" / "pybash-map.txt"
_PACK_GOLDEN = _FIXTURES / "golden" / "pybash-pack-area.txt"
_SEARCH_GOLDEN = _FIXTURES / "golden" / "pybash-search-rect.txt"
_SEARCH_LIMIT_3_GOLDEN = _FIXTURES / "golden" / "pybash-search-rect-limit-3.txt"
_DOCS_FOR_GOLDENS = {
    "symbol": (["docs-for", "restock"], _FIXTURES / "golden" / "pydocs-docs-for-restock.txt"),
    "file": (["docs-for", "--file", "tools/deploy.sh"], _FIXTURES / "golden" / "pydocs-docs-for-file-deploy.txt"),
    "for-changes": (
        ["docs-for", "--for-changes", "--changed", "inventory/stock.py", "tools/deploy.sh"],
        _FIXTURES / "golden" / "pydocs-docs-for-changes.txt",
    ),
    "unresolved": (["docs-for", "--unresolved"], _FIXTURES / "golden" / "pydocs-docs-for-unresolved.txt"),
}
_PYDOCS_DOCS_LINE = "docs: 5 files, 8 mentions, 1 unresolved"
_MODULE_FILE = pathlib.Path(cli.__file__).resolve()
_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "scripts"
_PROJECT = "sample"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")
_HIT_LINE = re.compile(r"^(\S+) (\S+) (\S+):(\d+) \[(\S+)\]$")
_PYBASH_COVERAGE = "coverage: python 100% bash 100%"
_MIXED_COVERAGE = "coverage: python 100% bash 100% ruby 0% (1 file not indexed)"
_CHAINS_COVERAGE = "coverage: python 100% ruby 0% (1 file not indexed)"
_CHANGED_C = ["module c chain/c.py:1 [clean]", "function step_c chain/c.py:6 [clean]"]
_CALLERS_OF_C = {
    1: ["module b chain/b.py:1 [clean]", "function step_b chain/b.py:6 [clean]"],
    2: ["module a chain/a.py:1 [clean]", "function step_a chain/a.py:6 [clean]"],
}
_TESTS_OF_C = [
    "test test_c tests/test_c.py:1 [clean]",
    "test test_step_c tests/test_c.py:4 [clean]",
    "test test_c_module tests/test_c_module.py:1 [clean]",
]
_TEST_OF_A = "test test_step_a tests/test_a.py:4 [clean]"


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """Point the module at a throwaway kanban root, and keep git from finding a repository above tmp_path."""
    kanban = tmp_path / "kanban"
    (kanban / "projects" / _PROJECT).mkdir(parents=True)
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    return tmp_path / "kanban"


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
def chains(tmp_path, kanban) -> pathlib.Path:
    """The call-chain fixture (A calls B calls C, D and E call each other, one Ruby file), built."""
    root = _copy(tmp_path, "chains")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.fixture
def mixed(tmp_path, kanban) -> pathlib.Path:
    """The mixed fixture (one uncovered Ruby file), built."""
    root = _copy(tmp_path, "mixed")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


@pytest.fixture
def pydocs(tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture with docs that name its definitions and files, built."""
    root = _copy(tmp_path, "pydocs")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    return root


def _run(capsys, root: pathlib.Path | None, *argv: str) -> tuple[int, list[str], str]:
    """Run the command line in-process; the exit code, stdout lines and stderr."""
    flags = ["--project", _PROJECT] + (["--root", str(root)] if root is not None else [])
    code = cli.main([*flags, *argv])
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


def _cache(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT / "codegraph"


def _cached_files(kanban: pathlib.Path) -> set[str]:
    """The names of the files under the project's code-graph cache."""
    return {path.name for path in _cache(kanban).rglob("*") if path.is_file()}


def _remedy(err: str) -> str:
    """The ``remedy:`` line of an error contract on stderr."""
    return next(line.removeprefix("remedy:").strip() for line in err.splitlines() if line.startswith("remedy:"))


def _assert_reruns_the_installed_verb(remedy: str, kanban: pathlib.Path) -> None:
    """The remedy's first word is the installed code-graph.sh, and it is an executable command."""
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)
    first = shlex.split(remedy)[0]
    assert first == str(kanban / "scripts" / "code-graph.sh"), remedy
    assert shutil.which(first) is not None, remedy


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout


# -- the Python-plus-bash fixture ------------------------------------------------


@pytest.mark.parametrize(
    "argv, expected",
    [
        (
            ["where", "area"],
            ["function area shapes/geometry.py:4 [clean]", "method area shapes/geometry.py:21 [clean]"],
        ),
        (
            ["callers", "log_info"],
            ["script cleanup.sh bin/cleanup.sh:6 [clean]", "function greet lib/common.sh:9 [clean]"],
        ),
        (
            ["callees", "bin/run_report.sh::main"],
            [
                "external python3 bin/run_report.sh:9 [clean]",
                "function greet lib/common.sh:8 [clean]",
                "module report shapes/report.py:1 [clean]",
            ],
        ),
        (
            ["file", "bin/cleanup.sh"],
            ["script cleanup.sh bin/cleanup.sh:1 [clean]"],
        ),
        (
            ["tests-for", "area"],
            ["test test_area tests/test_geometry.py:5 [clean]"],
        ),
    ],
)
def test_each_question_prints_one_line_per_hit_then_the_coverage_line(pybash, capsys, argv, expected):
    code, lines, _err = _run(capsys, pybash, *argv)
    assert code == cli.EXIT_ANSWERED == 0
    assert lines == [*expected, _PYBASH_COVERAGE]
    for line in lines[:-1]:
        assert _HIT_LINE.match(line), line


def test_depth_walks_that_many_levels_and_the_flags_go_before_or_after_the_subcommand(pybash, capsys):
    before = cli.main(["--project", _PROJECT, "--root", str(pybash), "--depth", "2", "callers", "log_info"])
    before_out = capsys.readouterr().out
    after = cli.main(["callers", "log_info", "--depth", "2", "--root", str(pybash), "--project", _PROJECT])
    after_out = capsys.readouterr().out
    assert before == after == 0
    assert before_out == after_out
    assert before_out.splitlines() == [
        "script cleanup.sh bin/cleanup.sh:6 [clean]",
        "function greet lib/common.sh:9 [clean]",
        "function main bin/run_report.sh:8 [clean]",
        "script test_common.sh tests/test_common.sh:5 [clean]",
        _PYBASH_COVERAGE,
    ]


def test_a_defined_symbol_with_no_callers_says_so_and_prints_the_coverage(pybash, capsys):
    code, lines, _err = _run(capsys, pybash, "callers", "shapes.geometry.Rectangle.__init__")
    assert code == 0
    assert lines == ["no indexed file calls shapes.geometry.Rectangle.__init__", _PYBASH_COVERAGE]


def test_a_symbol_defined_nowhere_exits_4_not_indexed_with_similar_names(pybash, capsys):
    code, lines, _err = _run(capsys, pybash, "where", "Rect")
    assert code == cli.EXIT_NOT_INDEXED == 4
    assert lines[0] == "not indexed: Rect is not defined in any indexed file"
    assert lines[1].startswith("similar: shapes.geometry.Rectangle")
    assert lines[-1] == _PYBASH_COVERAGE


@pytest.mark.parametrize(
    "argv",
    [
        ["where", "area"],
        ["callers", "log_info", "--depth", "2"],
        ["callees", "shapes.report.main"],
        ["file", "shapes/geometry.py"],
        ["tests-for", "greet"],
        ["where", "rectangle_area"],
        ["status"],
    ],
)
def test_json_prints_the_query_result_unchanged(pybash, kanban, capsys, argv):
    code, lines, _err = _run(capsys, pybash, *argv, "--json")
    question, subject = argv[0], argv[1] if len(argv) > 1 else ""
    depth = int(argv[3]) if "--depth" in argv else query.DEFAULT_DEPTH
    expected = query.ask(question, _PROJECT, subject, depth=depth, root=pybash, kanban_root=kanban)
    assert json.loads("\n".join(lines)) == expected
    assert code == (4 if expected["outcome"] == "not_indexed" else 0)


# -- impact ------------------------------------------------------------------------


def _sections(lines: list[str]) -> dict[str, list[str]]:
    """The lines under each ``title:`` header of an impact answer, up to the next header or the closing lines."""
    found: dict[str, list[str]] = {}
    title = None
    for line in lines:
        if line in {"changed:", "tests:"} or re.fullmatch(r"callers \(depth \d+\):", line):
            title = line.removesuffix(":")
            found[title] = []
        elif title is not None and not line.startswith(("incomplete:", "not indexed: no", "coverage:")):
            found[title].append(line)
        else:
            title = None
    return found


def test_impact_prints_changed_callers_and_tests_sections_in_the_hit_form_then_the_coverage_line(chains, capsys):
    code, lines, _err = _run(capsys, chains, "impact", "--changed", "chain/c.py")
    assert code == cli.EXIT_ANSWERED == 0
    assert _sections(lines) == {
        "changed": _CHANGED_C,
        "callers (depth 2)": _CALLERS_OF_C[1] + _CALLERS_OF_C[2],
        "tests": [*_TESTS_OF_C, _TEST_OF_A],
    }
    assert lines[:3] == ["changed:", *_CHANGED_C]
    assert lines[-2].startswith("incomplete: 2 changed symbols in 1 indexed file, 4 callers within depth 2")
    assert lines[-1] == _CHAINS_COVERAGE
    for line in lines:
        if line.endswith("]"):
            assert _HIT_LINE.match(line), line


@pytest.mark.parametrize(
    "argv, depth",
    [
        (["impact", "--changed", "chain/c.py", "--depth", "1"], 1),
        (["--depth", "1", "impact", "--changed", "chain/c.py"], 1),
        (["impact", "--changed", "chain/c.py", "--depth", "0"], 0),
        (["--depth", "0", "impact", "--changed", "chain/c.py"], 0),
    ],
)
def test_impact_depth_1_omits_a_and_depth_0_lists_only_the_changed_symbols_and_their_tests(
    chains, capsys, argv, depth
):
    code, lines, _err = _run(capsys, chains, *argv)
    assert code == 0
    assert _sections(lines) == {
        "changed": _CHANGED_C,
        f"callers (depth {depth})": _CALLERS_OF_C[1] if depth else ["(none)"],
        "tests": _TESTS_OF_C,
    }


def test_impact_terminates_on_the_cycle_and_lists_each_member_once(chains, capsys):
    code, lines, _err = _run(capsys, chains, "impact", "--changed", "chain/d.py", "--depth", "5")
    assert code == 0
    callers = _sections(lines)["callers (depth 5)"]
    assert len(callers) == len(set(callers))
    assert "function step_e chain/e.py:6 [clean]" in callers


@pytest.mark.parametrize(
    "changed, expected",
    [
        (["chain/c.py"], ["tests/test_c.py", "tests/test_c_module.py", "tests/test_a.py"]),
        (["chain/c.py", "chain/b.py"], ["tests/test_c.py", "tests/test_c_module.py", "tests/test_a.py"]),
        (["chain/e.py"], []),
        (["tools/chain_report.rb"], []),
    ],
)
def test_tests_only_prints_each_covering_test_file_once_and_nothing_else(chains, capsys, changed, expected):
    code, lines, err = _run(capsys, chains, "impact", "--tests-only", "--changed", *changed)
    assert lines == expected
    assert code == (cli.EXIT_NOT_INDEXED if changed == ["tools/chain_report.rb"] else cli.EXIT_ANSWERED)
    assert err == ""


def _tree(root: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root


def test_tests_only_lists_a_test_that_calls_the_changed_function_through_a_package_re_export(
    tmp_path, kanban, capsys
):
    root = _tree(
        tmp_path / "tree",
        {
            "pkg/core.py": "def target():\n    return 1\n",
            "pkg/__init__.py": "from pkg.core import target\n",
            "tests/test_app.py": "from pkg import target\n\n\ndef test_via_package():\n    assert target()\n",
        },
    )
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    code, lines, err = _run(capsys, root, "impact", "--changed", "pkg/core.py", "--tests-only")
    assert (code, lines, err) == (cli.EXIT_ANSWERED, ["tests/test_app.py"], "")


def test_a_python_file_the_parser_rejects_reads_incomplete_and_file_exits_not_indexed(tmp_path, capsys):
    modules = {f"m{n}.py": f"def f{n}():\n    return {n}\n" for n in range(1, 8)}
    root = _tree(tmp_path / "tree", {**modules, "broken.py": "from m1 import f1\n\n\ndef g(:\n    f1()\n"})

    code, lines, _err = _run(capsys, root, "callers", "f1")
    assert code == cli.EXIT_ANSWERED
    assert lines[0].startswith("incomplete: no indexed file calls f1; 1 file is not indexed (python)"), lines
    assert lines[-1] == "coverage: python 87.5% (1 file not indexed)"
    code, lines, _err = _run(capsys, root, "file", "broken.py")
    assert code == cli.EXIT_NOT_INDEXED == 4
    assert lines[0].startswith("not indexed: broken.py was not read: python_ast could not parse broken.py:4: "), lines
    code, lines, _err = _run(capsys, root, "status")
    assert "files: 7 indexed of 8 seen" in lines
    assert any(line.startswith("python: ast, 7 of 8 files indexed (87.5%)") for line in lines), lines


def test_tests_only_on_an_unavailable_graph_prints_nothing_and_says_why_on_stderr(tmp_path, kanban, capsys):
    root = _copy(tmp_path, "main_uncovered")
    code, lines, err = _run(capsys, root, "impact", "--changed", "server/Main.hs", "--tests-only")
    assert code == cli.EXIT_UNAVAILABLE
    assert lines == []
    assert err.splitlines()[-1].startswith("unavailable: ")


@pytest.mark.parametrize(
    "argv",
    [
        ["impact", "--changed", "chain/c.py"],
        ["impact", "--changed", "chain/c.py", "tools/chain_report.rb", "--depth", "1"],
        ["impact", "--changed", "chain/c.py", "--changed", "chain/d.py", "--depth", "0"],
        ["impact", "--changed", "tools/chain_report.rb"],
    ],
)
def test_impact_json_prints_the_impact_module_result_unchanged(chains, kanban, capsys, argv):
    code, lines, _err = _run(capsys, chains, *argv, "--json")
    changed = [word for word in argv[1:] if not word.startswith("--") and not word.isdigit()]
    depth = int(argv[argv.index("--depth") + 1]) if "--depth" in argv else impact.DEFAULT_DEPTH
    expected = impact.impact(_PROJECT, changed, depth=depth, root=chains, kanban_root=kanban)
    assert json.loads("\n".join(lines)) == expected
    assert code == (4 if expected["outcome"] == "not_indexed" else 0)


def test_a_not_indexed_changed_file_is_listed_under_changed_and_exit_4_needs_every_file_uncovered(chains, capsys):
    code, lines, _err = _run(capsys, chains, "impact", "--changed", "chain/c.py", "tools/chain_report.rb")
    assert code == 0
    assert _sections(lines)["changed"] == [*_CHANGED_C, "not indexed: tools/chain_report.rb"]
    assert lines[-1] == f"{_CHAINS_COVERAGE}; changed but not indexed: tools/chain_report.rb"

    code, lines, _err = _run(capsys, chains, "impact", "--changed", "tools/chain_report.rb")
    assert code == cli.EXIT_NOT_INDEXED == 4
    assert _sections(lines) == {
        "changed": ["not indexed: tools/chain_report.rb"],
        "callers (depth 2)": ["(none)"],
        "tests": ["(none)"],
    }
    assert lines[-2].startswith("not indexed: no changed file is indexed: tools/chain_report.rb")


def test_json_and_tests_only_together_are_refused_with_a_rerun_of_the_installed_verb(chains, kanban, capsys):
    code, lines, err = _run(capsys, chains, "impact", "--changed", "chain/c.py", "--json", "--tests-only")
    assert code == cli.EXIT_USAGE
    assert lines == []
    assert "error:   codegraph_cli.output_conflict" in err
    verb = kanban / "scripts" / "code-graph.sh"
    assert _remedy(err) == f"{verb} --project sample --root {chains} impact --changed chain/c.py --tests-only"
    _assert_reruns_the_installed_verb(_remedy(err), kanban)


# -- building --------------------------------------------------------------------


def test_a_question_on_a_root_with_no_graph_builds_it_first_and_writes_nothing_in_the_checkout(
    tmp_path, kanban, capsys
):
    root = _copy(tmp_path, "pybash")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    assert not _cache(kanban).exists()
    code, lines, err = _run(capsys, root, "where", "greet")
    assert code == 0
    assert lines == ["function greet lib/common.sh:8 [clean]", _PYBASH_COVERAGE]
    assert "built it" in err
    assert builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.is_file()
    assert _git(root, "status", "--porcelain", "--ignored") == ""


def test_json_after_building_first_is_still_the_query_result(tmp_path, kanban, capsys):
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, "--json", "file", "shapes/report.py")
    assert code == 0
    assert json.loads("\n".join(lines)) == query.file(_PROJECT, "shapes/report.py", root=root, kanban_root=kanban)


def test_status_on_a_root_with_no_graph_reports_it_and_builds_nothing(tmp_path, kanban, capsys):
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, "status")
    assert code == 0
    assert lines[0] == "state: available (every source language is indexed: python, bash)"
    assert lines[1] == f"not built: no code graph has been built for {root.resolve()}"
    verb = kanban / "scripts" / "code-graph.sh"
    assert lines[2] == f"build it: {verb} --project sample --root {root.resolve()} refresh"
    assert not _cache(kanban).exists()


def test_rebuild_and_refresh_run_the_builder_and_print_what_it_did(pybash, kanban, capsys):
    code, lines, _err = _run(capsys, pybash, "rebuild")
    assert code == 0
    assert re.fullmatch(r"rebuild: 10 files, \d+ nodes, \d+ edges in [\d.e-]+ s", lines[0]), lines[0]
    assert lines[1] == "extracted: 10, added: 10, changed: 0, removed: 0"
    assert lines[2] == f"graph: {builder.locate(_PROJECT, pybash, kanban_root=kanban).graph_path}"
    assert lines[-1] == _PYBASH_COVERAGE
    geometry = pybash / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text(encoding="utf-8") + "\n\ndef volume(w, h, d):\n    return w * h * d\n")
    code, lines, _err = _run(capsys, pybash, "refresh")
    assert code == 0
    assert lines[0].startswith("refresh: 10 files")
    assert lines[1] == "extracted: 1, added: 0, changed: 1, removed: 0"
    assert query.where(_PROJECT, "volume", root=pybash, kanban_root=kanban)["outcome"] == "answered"


@pytest.mark.parametrize(
    ("module", "library", "ending"),
    [
        (
            "pgai_agent_kanban.codegraph.extractors.generic_treesitter",
            "tree_sitter_language_pack",
            "no fallback extractor reads its languages, so they are not read: "
            + ", ".join(extractors_base.query_languages()),
        ),
        (
            "pgai_agent_kanban.codegraph.extractors.bash_treesitter",
            "tree_sitter_bash",
            "the files it would claim stay with their fallback extractor",
        ),
    ],
    ids=["generic-not-read", "bash-fallback"],
)
def test_refresh_prints_one_skipped_line_saying_what_becomes_of_the_skipped_modules_files(
    pybash, capsys, monkeypatch, module, library, ending
):
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    skipped = {module: extractors_base._skip_reason(module, library, ImportError(f"No module named '{library}'"))}
    monkeypatch.setattr(builder, "_registry", lambda given: (given, {}) if given is not None else (registry, skipped))

    code, lines, _err = _run(capsys, pybash, "refresh")

    assert code == 0
    assert [line for line in lines if line.startswith("skipped: ")] == [
        f"skipped: {module} ({library} would not import (No module named '{library}'); {ending})"
    ]


def test_refresh_json_prints_the_build_result(pybash, capsys):
    code, lines, _err = _run(capsys, pybash, "refresh", "--json")
    data = json.loads("\n".join(lines))
    assert code == 0
    assert (data["mode"], data["project"], data["root"]) == ("refresh", _PROJECT, str(pybash.resolve()))
    assert data["verdict"]["state"] == "available"


# -- status ----------------------------------------------------------------------


def test_status_prints_the_figures_the_query_module_returns(pybash, kanban, capsys):
    code, lines, _err = _run(capsys, pybash, "status")
    result = query.status(_PROJECT, root=pybash, kanban_root=kanban)
    assert code == 0
    sizes = {size["language"]: size for size in result["sizes"]["languages"]}
    tests = result["sizes"]["tests"]
    assert lines == [
        f"state: available ({result['state_reason']})",
        f"root: {result['root']}",
        f"graph: {result['graph']}",
        "commit: none",
        f"files: {result['files']['indexed']} indexed of {result['files']['seen']} seen",
        f"nodes: {result['nodes']}",
        f"edges: {result['edges']}",
        f"python: ast, 4 of 4 files indexed (100%), {sizes['python']['lines']} lines, "
        f"{sizes['python']['code_lines']} code lines",
        f"bash: tree-sitter, 6 of 6 files indexed (100%), {sizes['bash']['lines']} lines, "
        f"{sizes['bash']['code_lines']} code lines",
        f"tests: {tests['files']} files, {tests['lines']} lines, {tests['functions']} test functions",
        "docs: 0 files, 0 mentions, 0 unresolved",
        f"built: {result['built_at']}",
        f"updated: {result['updated_at']}",
        "health: not checked",
        _PYBASH_COVERAGE,
    ]


def test_status_names_the_test_data_it_left_out_and_a_query_on_it_still_answers_not_indexed(
    tmp_path, kanban, capsys
):
    root = _copy(tmp_path, "pybash")
    sample = root / "tests" / "fixtures" / "sample" / "Main.java"
    sample.parent.mkdir(parents=True)
    sample.write_text("public class Main {}\n", encoding="utf-8")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built

    code, lines, _err = _run(capsys, root, "status")
    assert code == 0
    assert lines[0] == "state: available (every source language is indexed: python, bash)"
    assert not any(line.startswith("java: ") for line in lines)
    tests_at = next(index for index, line in enumerate(lines) if line.startswith("tests: "))
    assert lines[tests_at + 1] == "test data: 1 file under a test directory left out of the census"
    assert lines[-1] == _PYBASH_COVERAGE

    code, json_lines, _err = _run(capsys, root, "status", "--json")
    assert code == 0 and json.loads("\n".join(json_lines))["coverage"]["files_test_data"] == 1

    code, lines, _err = _run(capsys, root, "file", "tests/fixtures/sample/Main.java")
    assert code == 4 and lines[0].startswith("not indexed: tests/fixtures/sample/Main.java is java")


def test_status_prints_no_test_data_line_when_none_was_left_out(pybash, capsys):
    _code, lines, _err = _run(capsys, pybash, "status")
    assert not any(line.startswith("test data: ") for line in lines)


def test_status_json_carries_the_cold_build_seconds_the_query_module_returns(pybash, kanban, capsys):
    code, lines, _err = _run(capsys, pybash, "status", "--json")
    printed = json.loads("\n".join(lines))
    assert code == 0
    assert printed["cold_build_seconds"] == query.status(_PROJECT, root=pybash, kanban_root=kanban)["cold_build_seconds"]
    assert printed["cold_build_seconds"] >= 0
    assert printed["health"] == {"verdict": "not checked"}


def _raise_in_link_docs(*args, **kwargs):
    raise RuntimeError("shimmed doc pass failure")


@pytest.mark.parametrize(
    "variant, line",
    [
        ("on", "docs: 5 files, 8 mentions, 1 unresolved"),
        ("off", "docs: off"),
        ("fails", "docs: not indexed (the doc pass failed: RuntimeError: shimmed doc pass failure)"),
    ],
)
def test_status_prints_one_docs_line_after_tests_that_agrees_with_the_json_docs(
    tmp_path, kanban, capsys, monkeypatch, variant, line
):
    root = _copy(tmp_path, "pydocs")
    if variant == "off":
        (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\ndoc_links = false\n")
    elif variant == "fails":
        monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built

    code, lines, _err = _run(capsys, root, "status")
    json_code, json_lines, _err = _run(capsys, root, "status", "--json")
    docs = json.loads("\n".join(json_lines))["docs"]

    assert code == json_code == cli.EXIT_ANSWERED
    assert [text for text in lines if text.startswith("docs: ")] == [line]
    assert lines[lines.index(line) - 1].startswith("tests: ")
    assert cli._docs_line(docs) == line
    assert docs["state"] == {"on": "indexed", "off": "off", "fails": "not indexed"}[variant]


def test_status_of_a_root_with_no_graph_prints_docs_not_indexed_with_the_reason(tmp_path, capsys):
    root = _copy(tmp_path, "pydocs")
    code, lines, _err = _run(capsys, root, "status")
    assert code == cli.EXIT_ANSWERED
    assert [text for text in lines if text.startswith("docs: ")] == [
        f"docs: not indexed (no code graph has been built for {root.resolve()})"
    ]


# -- health ----------------------------------------------------------------------


def _dev_tree(tmp_path: pathlib.Path, kanban: pathlib.Path, extra_cfg: str = "") -> pathlib.Path:
    """The Python-plus-bash fixture as a git checkout with one commit, named as the project's dev tree."""
    dev = (tmp_path / "dev").resolve()
    shutil.copytree(_FIXTURES / "pybash", dev)
    _git(dev, "init", "-q", "-b", "main")
    _git(dev, "add", "-A")
    _git(dev, "commit", "-q", "-m", "fixture")
    cfg = f"[project]\ndev_tree_path = {dev}\n{extra_cfg}"
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(cfg, encoding="utf-8")
    return dev


@pytest.fixture
def dev(tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture as the project's dev tree, its graph built."""
    root = _dev_tree(tmp_path, kanban)
    assert builder.cold_build(_PROJECT, kanban_root=kanban).built
    return root


def _health(capsys, *argv: str) -> tuple[int, list[str], str]:
    """Run ``health`` on the project's dev tree in-process; the exit code, stdout lines and stderr."""
    code = cli.main(["--project", _PROJECT, "health", *argv])
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


def _health_file(kanban: pathlib.Path) -> pathlib.Path:
    return _cache(kanban) / health.HEALTH_FILE


def _stored_record(kanban: pathlib.Path) -> dict:
    return json.loads(_health_file(kanban).read_text(encoding="utf-8"))


def _roots_snapshot(kanban: pathlib.Path) -> dict[str, bytes]:
    """Every file under the project's code-graph roots, with its bytes."""
    roots = builder.locate(_PROJECT, kanban_root=kanban).roots_dir
    return {str(path.relative_to(roots)): path.read_bytes() for path in sorted(roots.rglob("*")) if path.is_file()}


def test_health_of_a_built_graph_prints_healthy_every_probe_ok_and_no_repair(dev, kanban, capsys):
    code, lines, _err = _health(capsys)
    record = _stored_record(kanban)
    assert code == cli.EXIT_ANSWERED == 0
    assert record["verdict"] == health.VERDICT_HEALTHY
    assert lines == [
        f"health: healthy, checked {record['checked_at']}",
        *(f"{probe}: ok" for probe in health.PROBES),
        "repairs: none",
    ]


def test_health_json_prints_exactly_the_record_health_json_holds(dev, kanban, capsys):
    code = cli.main(["--project", _PROJECT, "health", "--json"])
    out = capsys.readouterr().out
    assert code == 0
    assert out == _health_file(kanban).read_text(encoding="utf-8")
    assert json.loads(out)["verdict"] == health.VERDICT_HEALTHY


def test_health_repairs_a_commit_after_the_build_and_names_the_refresh(dev, kanban, capsys):
    geometry = dev / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text(encoding="utf-8") + "\n\ndef volume(w, h, d):\n    return w * h * d\n")
    _git(dev, "commit", "-q", "-am", "add volume")

    code, lines, _err = _health(capsys)

    assert code == 0
    assert lines[0] == f"health: repaired, checked {_stored_record(kanban)['checked_at']}"
    assert lines[1:6] == ["built: ok", "current: repaired", "answers: ok", "plugins: ok", "headroom: ok"]
    assert re.fullmatch(r"repair: refresh for current: ok \(refresh: the graph is available, [\d.e-]+ s\)", lines[6])
    assert len(lines) == 7


def test_health_no_repair_on_a_repairable_fault_is_degraded_exits_3_and_builds_nothing(dev, kanban, capsys):
    location = builder.locate(_PROJECT, kanban_root=kanban)
    location.graph_path.unlink()
    cache = _roots_snapshot(kanban)

    code, lines, _err = _health(capsys, "--no-repair")

    record = _stored_record(kanban)
    assert code == cli.EXIT_UNAVAILABLE == 3
    assert (record["verdict"], record["failing_probe"], record["repairs"]) == (health.VERDICT_DEGRADED, "built", [])
    assert lines[0] == f"health: degraded ({record['reason']}), checked {record['checked_at']}"
    assert lines[1] == f"built: failed: {record['probes'][0]['reason']}"
    assert lines[2:] == [*(f"{probe}: not run" for probe in health.PROBES[1:]), "repairs: none"]
    assert _roots_snapshot(kanban) == cache, "health --no-repair changed the graph cache"
    assert not list(location.graph_dir.glob(f"{builder.GRAPH_FILE}.building-*"))


def test_health_of_a_project_with_the_graph_turned_off_is_not_applicable_and_exits_0(tmp_path, kanban, capsys):
    _dev_tree(tmp_path, kanban, "[codegraph]\nenabled = false\n")

    code, lines, _err = _health(capsys)

    assert code == 0
    assert lines[0].startswith("health: not applicable ([codegraph] enabled = false in ")
    assert lines[1:] == [*(f"{probe}: not run" for probe in health.PROBES), "repairs: none"]


@pytest.mark.parametrize("argv", [["health", "--colour"], ["status", "--no-repair"], ["--no-repair", "health"]])
def test_an_unknown_flag_to_health_and_no_repair_on_another_subcommand_exit_2(dev, kanban, capsys, argv):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--project", _PROJECT, *argv])
    assert stopped.value.code == cli.EXIT_USAGE == 2
    assert not _health_file(kanban).exists()


def test_health_refuses_a_root_with_the_error_contract_and_checks_nothing(dev, kanban, capsys):
    code, lines, err = _run(capsys, dev, "health")
    assert code == cli.EXIT_USAGE
    assert lines == []
    assert "codegraph_cli.health_root_given" in err
    assert not _health_file(kanban).exists()
    remedy = _remedy(err)
    assert remedy == f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} health"
    _assert_reruns_the_installed_verb(remedy, kanban)


def test_status_prints_one_health_line_from_the_record_and_carries_it_never_running_the_check(
    dev, kanban, capsys, monkeypatch
):
    location = builder.locate(_PROJECT, kanban_root=kanban)
    location.graph_path.unlink()
    assert _health(capsys, "--no-repair")[0] == cli.EXIT_UNAVAILABLE
    assert builder.cold_build(_PROJECT, kanban_root=kanban).built
    stored = _health_file(kanban).read_bytes()
    record = json.loads(stored)
    monkeypatch.setattr(health, "check", lambda *args, **kwargs: pytest.fail("status ran the health check"))

    code, lines, _err = _run(capsys, None, "status")

    assert code == 0
    health_lines = [line for line in lines if line.startswith("health: ")]
    assert health_lines == [f"health: degraded ({record['reason']}), checked {record['checked_at']}"]
    assert lines[lines.index(health_lines[0]) - 1].startswith("updated: ")
    code, json_lines, _err = _run(capsys, None, "status", "--json")
    assert code == 0
    assert json.loads("\n".join(json_lines))["health"] == record
    assert _health_file(kanban).read_bytes() == stored


_GENERIC_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"
_PACK_ABSENT = "language pack not installed"


@pytest.fixture
def no_pack(monkeypatch):
    """The shipped registry as it loads without the language pack: Python and bash read, the generic module skipped."""
    registry = ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])
    skipped = {_GENERIC_MODULE: "tree_sitter_language_pack would not import (made unimportable by the test)"}
    monkeypatch.setattr(builder, "_registry", lambda given: (given, {}) if given is not None else (registry, skipped))


def test_status_without_the_pack_says_the_c_fixture_has_no_extractor_and_why(tmp_path, capsys, no_pack):
    root = _copy(tmp_path, "c")
    code, lines, _err = _run(capsys, root, "status")
    assert code == cli.EXIT_UNAVAILABLE
    assert lines[0].startswith("state: unavailable (") and _PACK_ABSENT in lines[0]
    language_lines = [line for line in lines if line.startswith("c: ")]
    assert len(language_lines) == 1
    assert language_lines[0].startswith("c: no extractor (language pack not installed), 0 of 6 files indexed (0%)")

    code, json_lines, _err = _run(capsys, root, "--json", "status")
    result = json.loads("\n".join(json_lines))
    assert (result["state"], result["rule"]) == ("unavailable", "main_language_uncovered")
    assert _PACK_ABSENT in result["state_reason"]
    assert [(item["language"], item["reason"]) for item in result["coverage"]["languages"]] == [("c", _PACK_ABSENT)]


def test_status_of_a_language_no_shipped_query_covers_keeps_its_wording(mixed, capsys, no_pack):
    _code, lines, _err = _run(capsys, mixed, "status")
    assert [line.split(",")[0] for line in lines if line.startswith("ruby: ")] == ["ruby: not indexed"]
    assert not any(_PACK_ABSENT in line for line in lines)


def test_extractors_without_the_pack_names_c_uncovered_for_the_missing_pack_and_exits_0(tmp_path, capsys, no_pack):
    root = _copy(tmp_path, "c")
    code, lines, _err = _run(capsys, root, "extractors")
    assert code == cli.EXIT_ANSWERED
    assert lines == [
        "extractor: python_ast (python): shipped, extensions .py .pyi, interpreters python",
        "extractor: patterns (bash): shipped, extensions .bash .sh, interpreters bash dash sh",
        "uncovered: c, no extractor (language pack not installed), 6 files",
    ]
    assert _run(capsys, root, "status")[0] == cli.EXIT_UNAVAILABLE


# -- the mixed fixture: not indexed versus no callers ---------------------------


@pytest.mark.parametrize("question", ["where", "callers", "callees", "tests-for"])
def test_a_symbol_in_an_uncovered_file_exits_4_not_indexed(mixed, capsys, question):
    code, lines, _err = _run(capsys, mixed, question, "audit_levels")
    assert code == 4
    assert lines[0].startswith("not indexed: audit_levels is not defined in any indexed file")
    assert "tools/audit.rb:3" in lines[0]
    assert lines[-1] == _MIXED_COVERAGE


def test_callers_reached_only_from_an_uncovered_file_read_incomplete_never_empty(mixed, capsys):
    code, lines, _err = _run(capsys, mixed, "callers", "bin/restock.sh")
    assert code == 0
    assert lines[0].startswith("incomplete: ")
    assert "1 file is not indexed (ruby) and could call it" in lines[0]
    assert "tools/audit.rb:8" in lines[0]
    assert lines[-1] == _MIXED_COVERAGE


def test_hits_in_a_partial_graph_are_followed_by_the_incomplete_line(mixed, capsys):
    code, lines, _err = _run(capsys, mixed, "callers", "needs_restock")
    assert code == 0
    assert [_HIT_LINE.match(line) is not None for line in lines] == [True, True, False, False]
    assert lines[2].startswith("incomplete: 2 callers of needs_restock; 1 file is not indexed (ruby)")


def test_extractors_names_the_language_no_extractor_reads(mixed, capsys):
    code, lines, _err = _run(capsys, mixed, "extractors")
    assert code == cli.EXIT_ANSWERED
    assert [line for line in lines if line.startswith("uncovered: ")] == ["uncovered: ruby, no extractor, 1 file"]


def test_an_uncovered_file_exits_4(mixed, capsys):
    code, lines, _err = _run(capsys, mixed, "file", "tools/audit.rb")
    assert code == 4
    assert lines[0] == "not indexed: tools/audit.rb is ruby, which no extractor reads; it is not indexed"


# -- unavailable: exit 3, nothing built -----------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["where", "main"],
        ["search", "main"],
        ["callers", "main"],
        ["file", "server/Main.hs"],
        ["impact", "--changed", "server/Main.hs"],
        ["status"],
        ["refresh"],
        ["rebuild"],
    ],
)
def test_a_project_whose_main_language_is_uncovered_exits_3_with_the_reason_and_builds_nothing(
    tmp_path, kanban, capsys, argv
):
    root = _copy(tmp_path, "main_uncovered")
    code, lines, _err = _run(capsys, root, *argv)
    assert code == cli.EXIT_UNAVAILABLE == 3
    assert "the main language, haskell" in lines[0]
    assert lines[0].startswith("state: unavailable (" if argv == ["status"] else "unavailable: ")
    assert lines[-1] == "coverage: haskell 0% bash 100% python 100% (1 file not indexed)"
    assert _cached_files(kanban) <= {"verdict.json"}, "no graph is written; a build records only its verdict"


@pytest.mark.parametrize(
    "argv",
    [
        ["where", "area"],
        ["search", "area"],
        ["tests-for", "area"],
        ["impact", "--changed", "shapes/geometry.py"],
        ["status"],
        ["refresh"],
    ],
)
def test_enabled_false_exits_3_with_the_reason_and_builds_nothing(tmp_path, kanban, capsys, argv):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, *argv)
    assert code == 3
    assert "enabled = false" in lines[0]
    assert _cached_files(kanban) <= {"verdict.json"}, "no graph is written; a build records only its verdict"


def test_enabled_false_json_is_the_unavailable_result(tmp_path, kanban, capsys):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, "callers", "area", "--json")
    data = json.loads("\n".join(lines))
    assert code == 3
    assert (data["outcome"], data["rule"]) == ("unavailable", "disabled")


def test_a_project_with_no_configured_checkout_root_exits_3_with_the_error_contract(capsys):
    code, lines, err = _run(capsys, None, "where", "area")
    assert code == 3
    assert lines == []
    assert "error:   codegraph_build.root_unconfigured" in err


# -- usage errors: exit 2 --------------------------------------------------------


@pytest.mark.parametrize(
    "argv, stderr_part",
    [
        (["where"], "the following arguments are required: SYMBOL"),
        (["search"], "the following arguments are required: TEXT"),
        (["where", "area", "--kind", "class"], "unrecognized arguments"),
        (["map", "--limit", "3"], "unrecognized arguments"),
        (["callers", "area", "--depth", "0"], "at least 1"),
        (["--depth", "0", "callers", "area"], "at least 1"),
        (["--depth", "0", "tests-for", "area"], "at least 1"),
        (["callers", "area", "--depth", "two"], "at least 1"),
        (["impact", "--changed", "a.py", "--depth", "-1"], "at least 0"),
        (["impact", "--changed"], "expected at least one argument"),
        (["impact", "shapes/geometry.py"], "unrecognized arguments"),
        (["where", "area", "--changed", "shapes/geometry.py"], "unrecognized arguments"),
        (["whence", "area"], "invalid choice"),
        (["where", "area", "--frobnicate"], "unrecognized arguments"),
        ([], "the following arguments are required: SUBCOMMAND"),
    ],
)
def test_argparse_usage_errors_exit_2(pybash, capsys, argv, stderr_part):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--project", _PROJECT, "--root", str(pybash), *argv])
    assert stopped.value.code == cli.EXIT_USAGE == 2
    assert stderr_part in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv, error",
    [
        (["--root", "{root}", "where", "area"], "codegraph_cli.project_missing"),
        (["--project", "Bad_Name", "--root", "{root}", "where", "area"], "codegraph_build.project_invalid"),
        (["--project", "absent", "--root", "{root}", "where", "area"], "codegraph_build.project_missing"),
        (["--project", _PROJECT, "--root", "{root}/missing", "status"], "codegraph_build.root_missing"),
        (["--project", _PROJECT, "--root", "{root}", "where", "  "], "codegraph_cli.argument_invalid"),
    ],
)
def test_a_bad_project_root_or_subject_exits_2_with_the_error_contract(pybash, kanban, capsys, argv, error):
    code = cli.main([part.format(root=pybash) for part in argv])
    out, err = capsys.readouterr()
    assert code == 2
    assert out == ""
    assert f"error:   {error}" in err
    assert "remedy:  " in err
    if error.startswith("codegraph_cli."):
        _assert_reruns_the_installed_verb(_remedy(err), kanban)


@pytest.mark.parametrize(
    "argv, remedy",
    [
        (["--root", "{root}", "where", "area"], "{verb} --project sample --root {root} where area"),
        (["--root", "{root}", "status"], "{verb} --project sample --root {root} status"),
        (
            ["--root", "{root}", "pack", "--symbol", "area", "--file", "lib/common.sh"],
            "{verb} --project sample --root {root} pack --symbol area --file lib/common.sh",
        ),
        (["--project", _PROJECT, "--root", "{root}", "where", "  "], "{verb} --help"),
        (
            ["--root", "{root}", "search", "rect area", "--kind", "class", "--limit", "3"],
            "{verb} --project sample --root {root} search 'rect area' --kind class --limit 3",
        ),
        (["--project", _PROJECT, "--root", "{root}", "search", "rect", "--limit", "0"], "{verb} --help"),
    ],
)
def test_a_usage_refusal_remedy_reruns_the_installed_verb_with_what_was_given(pybash, kanban, capsys, argv, remedy):
    code = cli.main([part.format(root=pybash) for part in argv])
    assert code == 2
    assert _remedy(capsys.readouterr().err) == remedy.format(verb=kanban / "scripts" / "code-graph.sh", root=pybash)


def test_a_failed_build_exits_3_with_a_rebuild_remedy(pybash, kanban, monkeypatch, capsys):
    def fails(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(builder, "refresh", fails)
    code, lines, err = _run(capsys, pybash, "refresh")
    assert code == 3
    assert lines == []
    assert "error:   codegraph_cli.build_failed" in err
    remedy = _remedy(err)
    assert remedy == f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} --root {pybash} rebuild"
    _assert_reruns_the_installed_verb(remedy, kanban)


def _outside_the_kanban_root(tmp_path: pathlib.Path, kanban: pathlib.Path) -> dict[str, str]:
    """Install the verbs under *kanban* and make ``tmp_path/elsewhere``; a scrubbed environment naming *kanban*."""
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "tmp").mkdir()
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )


def test_the_project_missing_remedy_pasted_into_a_shell_outside_the_kanban_root_runs(pybash, kanban, tmp_path):
    env = _outside_the_kanban_root(tmp_path, kanban)
    refused = subprocess.run(
        ["bash", str(kanban / "scripts" / "code-graph.sh"), "--root", str(pybash), "status"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path / "elsewhere"),
        timeout=60,
        check=False,
    )
    assert refused.returncode == 2, refused.stderr
    assert "error:   codegraph_cli.project_missing" in refused.stderr

    rerun = subprocess.run(
        ["bash", "-c", _remedy(refused.stderr)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path / "elsewhere"),
        timeout=60,
        check=False,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert "No module named" not in rerun.stderr
    assert rerun.stdout.startswith("state: available")


def test_the_build_it_line_pasted_into_a_shell_outside_the_kanban_root_builds_the_graph(kanban, tmp_path):
    root = _copy(tmp_path, "pybash")
    env = _outside_the_kanban_root(tmp_path, kanban)
    assert shutil.which("code-graph.sh", path=env.get("PATH")) is None
    status = subprocess.run(
        [str(kanban / "scripts" / "code-graph.sh"), "--project", _PROJECT, "--root", str(root), "status"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path / "elsewhere"),
        timeout=60,
        check=False,
    )
    assert status.returncode == 0, status.stderr
    build_it = next(line for line in status.stdout.splitlines() if line.startswith("build it: "))

    built = subprocess.run(
        ["bash", "-c", build_it.removeprefix("build it: ")],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path / "elsewhere"),
        timeout=120,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    assert "command not found" not in built.stderr
    assert builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.is_file()


def test_no_kanban_root_in_the_environment_exits_2_naming_the_variable(pybash, monkeypatch, capsys):
    monkeypatch.delenv("KANBAN_ROOT")
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH")
    code, _lines, err = _run(capsys, pybash, "status")
    assert code == 2
    assert "error:   codegraph_cli.kanban_root_unset" in err
    assert "export PGAI_AGENT_KANBAN_ROOT_PATH=" in err


def test_help_lists_every_subcommand_and_flag(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    subcommands = ("where", "callers", "callees", "file", "tests-for", "impact", "map", "pack", "docs-for", "status")
    subcommands += ("extractors",)
    for word in (*subcommands, "refresh", "rebuild"):
        assert word in out, word
    for flag in ("--project NAME", "--root PATH", "--json", "--depth N"):
        assert flag in out, flag


def test_impact_help_names_its_own_flags_and_its_depth_rule(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["impact", "--help"])
    assert stopped.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    for flag in ("--changed PATH [PATH ...]", "--base REF", "--tests-only", "--depth N"):
        assert flag in out, flag
    assert "(default 2; 0 lists only the changed symbols and their tests)" in out


@pytest.mark.parametrize(
    "subcommand, argument, described",
    [
        ("where", "SYMBOL", "the symbol to look up"),
        ("callers", "SYMBOL", "the symbol to look up"),
        ("callees", "SYMBOL", "the symbol to look up"),
        ("file", "PATH", "the file to list"),
        ("tests-for", "SYMBOL", "the symbol to look up"),
        ("search", "TEXT", "part of a definition's name"),
    ],
)
def test_subcommand_help_describes_its_argument(capsys, subcommand, argument, described):
    with pytest.raises(SystemExit) as stopped:
        cli.main([subcommand, "--help"])
    assert stopped.value.code == 0
    positional = capsys.readouterr().out.partition("positional arguments:")[2]
    assert re.search(rf"^\s+{argument}\s+{described}", positional, re.MULTILINE), positional


# -- map -------------------------------------------------------------------------


def test_map_prints_the_golden_map_and_exits_0(pybash, capsys):
    code = cli.main(["--project", _PROJECT, "--root", str(pybash), "map"])
    out, err = capsys.readouterr()
    assert code == cli.EXIT_ANSWERED
    assert out == _MAP_GOLDEN.read_text(encoding="utf-8")
    assert out.splitlines()[-1] == _PYBASH_COVERAGE
    assert err == ""


@pytest.mark.parametrize("budget", ["1", "5", "200"])
def test_map_budget_lines_caps_the_printed_lines(pybash, capsys, budget):
    code, lines, _err = _run(capsys, pybash, "map", "--budget-lines", budget)
    assert code == 0
    assert 1 <= len(lines) <= int(budget)
    assert lines[-1] == _PYBASH_COVERAGE


@pytest.mark.parametrize("budget", ["0", "-2", "many", "1.5"])
def test_map_budget_lines_below_1_or_not_a_number_exits_2(pybash, capsys, budget):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--project", _PROJECT, "--root", str(pybash), "map", "--budget-lines", budget])
    assert stopped.value.code == cli.EXIT_USAGE
    assert "--budget-lines: must be a whole number of at least 1" in capsys.readouterr().err


def test_budget_lines_is_refused_on_any_other_subcommand(pybash, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--project", _PROJECT, "--root", str(pybash), "where", "area", "--budget-lines", "5"])
    assert stopped.value.code == cli.EXIT_USAGE
    assert "unrecognized arguments" in capsys.readouterr().err


def test_map_json_prints_the_repomap_result_unchanged_with_the_text_entries_in_order(pybash, kanban, capsys):
    code, lines, _err = _run(capsys, pybash, "map", "--json", "--budget-lines", "6")
    data = json.loads("\n".join(lines))
    assert code == 0
    assert data == repomap.repo_map(_PROJECT, budget_lines=6, root=pybash, kanban_root=kanban)
    _code, text, _err = _run(capsys, pybash, "map", "--budget-lines", "6")
    assert text == repomap.map_lines(data)
    assert [line.split(" ")[1] for line in text[:-1]] == [entry["qualified_name"] for entry in data["entries"]]


def test_map_on_a_root_with_no_graph_builds_it_first(tmp_path, capsys):
    root = _copy(tmp_path, "pybash")
    code = cli.main(["--project", _PROJECT, "--root", str(root), "map"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "no graph was built" in err
    assert out == _MAP_GOLDEN.read_text(encoding="utf-8")


def test_map_with_the_graph_turned_off_exits_3_with_the_reason(tmp_path, kanban, capsys):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, "map")
    assert code == cli.EXIT_UNAVAILABLE
    assert lines[0].startswith("unavailable: ") and "enabled = false" in lines[0]
    assert lines[-1] == _PYBASH_COVERAGE
    assert _cached_files(kanban) <= {"verdict.json"}


def test_map_prints_a_budget_config_warning_on_stderr_and_uses_the_default(pybash, kanban, capsys):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(
        "[codegraph]\nmap_budget_lines = lots\n", encoding="utf-8"
    )
    code = cli.main(["--project", _PROJECT, "--root", str(pybash), "map"])
    out, err = capsys.readouterr()
    assert code == 0
    assert out == _MAP_GOLDEN.read_text(encoding="utf-8")
    assert "map_budget_lines" in err


# -- pack ------------------------------------------------------------------------


def test_pack_of_a_known_symbol_prints_the_golden_pack_and_exits_0(pybash, capsys):
    code = cli.main(["--project", _PROJECT, "--root", str(pybash), "pack", "--symbol", "area"])
    out, err = capsys.readouterr()
    assert code == cli.EXIT_ANSWERED
    assert out == _PACK_GOLDEN.read_text(encoding="utf-8")
    assert err == ""


def test_pack_answers_for_every_repeated_symbol_and_file(pybash, kanban, capsys):
    argv = ["--symbol", "greet", "--symbol", "describe", "--file", "lib/colors.sh", "--file", "notes.txt"]
    code, lines, _err = _run(capsys, pybash, "pack", *argv, "--json")
    data = json.loads("\n".join(lines))
    assert code == 0
    assert [(item["name"], item["indexed"]) for item in data["names"]] == [
        ("describe", True),
        ("greet", True),
        ("lib/colors.sh", True),
        ("notes.txt", False),
    ]
    _code, text, _err = _run(capsys, pybash, "pack", *argv)
    assert text[-2:] == ["not indexed: notes.txt (file)", _PYBASH_COVERAGE]
    assert {"shapes.report.describe", "lib/common.sh::greet", "lib/colors.sh"} <= {line.split(" ")[1] for line in text}


@pytest.mark.parametrize("budget", ["1", "6", "150"])
def test_pack_budget_lines_caps_the_printed_lines(pybash, capsys, budget):
    code, lines, _err = _run(capsys, pybash, "pack", "--file", "shapes/geometry.py", "--budget-lines", budget)
    assert code == 0
    assert 1 <= len(lines) <= int(budget)
    assert lines[-1] == _PYBASH_COVERAGE


def test_pack_json_prints_the_pack_result_unchanged_with_the_text_entries_in_order(pybash, kanban, capsys):
    argv = ["pack", "--file", "shapes/geometry.py", "--symbol", "greet", "--budget-lines", "20"]
    code, lines, _err = _run(capsys, pybash, *argv, "--json")
    data = json.loads("\n".join(lines))
    assert code == 0
    expected = pack.pack(
        _PROJECT, symbols=["greet"], files=["shapes/geometry.py"], budget_lines=20, root=pybash, kanban_root=kanban
    )
    assert data == expected
    _code, text, _err = _run(capsys, pybash, *argv)
    assert text == pack.pack_lines(data)
    headers = [line.split(" ")[1] for line in text[:-1] if not line.startswith(" ")]
    assert headers == [entry["qualified_name"] for entry in data["entries"]]


def test_pack_with_no_symbol_and_no_file_exits_2_with_a_remedy_that_reruns_the_installed_verb(pybash, kanban, capsys):
    code, lines, err = _run(capsys, pybash, "pack", "--budget-lines", "5")
    assert (code, lines) == (cli.EXIT_USAGE, [])
    assert "error:   codegraph_cli.pack_names_missing" in err
    assert "--symbol NAME or --file PATH" in err
    remedy = _remedy(err)
    assert remedy == f"{kanban / 'scripts' / 'code-graph.sh'} --project {_PROJECT} --root {pybash} pack --symbol main"
    _assert_reruns_the_installed_verb(remedy, kanban)


def test_pack_with_no_name_on_a_root_with_no_graph_builds_nothing(tmp_path, kanban, capsys):
    root = _copy(tmp_path, "pybash")
    code, _lines, err = _run(capsys, root, "pack")
    assert code == cli.EXIT_USAGE and "codegraph_cli.pack_names_missing" in err
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists()


def test_pack_with_every_name_not_indexed_exits_4(pybash, capsys):
    code, lines, _err = _run(capsys, pybash, "pack", "--symbol", "no_such_symbol", "--file", "notes.txt")
    assert code == cli.EXIT_NOT_INDEXED
    assert lines == ["not indexed: no_such_symbol (symbol), notes.txt (file)", _PYBASH_COVERAGE]


def test_pack_on_a_root_with_no_graph_builds_it_first(tmp_path, capsys):
    root = _copy(tmp_path, "pybash")
    code = cli.main(["--project", _PROJECT, "--root", str(root), "pack", "--symbol", "area"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "no graph was built" in err
    assert out == _PACK_GOLDEN.read_text(encoding="utf-8")


def test_pack_with_the_graph_turned_off_exits_3_with_the_reason(tmp_path, kanban, capsys):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    root = _copy(tmp_path, "pybash")
    code, lines, _err = _run(capsys, root, "pack", "--symbol", "area")
    assert code == cli.EXIT_UNAVAILABLE
    assert lines[0].startswith("unavailable: ") and "enabled = false" in lines[0]
    assert _cached_files(kanban) <= {"verdict.json"}


@pytest.mark.parametrize("argv", [["where", "area", "--symbol", "area"], ["map", "--file", "shapes/geometry.py"]])
def test_symbol_and_file_are_refused_on_any_other_subcommand(pybash, capsys, argv):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--project", _PROJECT, "--root", str(pybash), *argv])
    assert stopped.value.code == cli.EXIT_USAGE
    assert "unrecognized arguments" in capsys.readouterr().err


# -- search ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv, golden", [(["rect"], _SEARCH_GOLDEN), (["rect", "--limit", "3"], _SEARCH_LIMIT_3_GOLDEN)]
)
def test_search_prints_the_golden_hits_then_more_not_shown_and_the_coverage_line(pybash, capsys, argv, golden):
    code = cli.main(["--project", _PROJECT, "--root", str(pybash), "search", *argv])
    out, err = capsys.readouterr()
    assert code == cli.EXIT_ANSWERED
    assert out == golden.read_text(encoding="utf-8")
    assert err == ""


@pytest.mark.parametrize(
    "argv, kwargs",
    [
        (["rect"], {}),
        (["rect", "--limit", "3"], {"limit": 3}),
        (["geometry", "--kind", "class", "--kind", "function"], {"kinds": ["class", "function"]}),
        (["zzz_no_such_name"], {}),
    ],
)
def test_search_json_prints_the_search_result_unchanged_and_the_text_is_its_lines(pybash, kanban, capsys, argv, kwargs):
    code, lines, _err = _run(capsys, pybash, "search", *argv, "--json")
    data = json.loads("\n".join(lines))
    assert data == search.search(_PROJECT, argv[0], root=pybash, kanban_root=kanban, **kwargs)
    assert code == cli._OUTCOME_EXITS[data["outcome"]]
    _code, text, _err = _run(capsys, pybash, "search", *argv)
    assert text == search.search_lines(data)


def test_search_keeps_every_kind_given_and_only_those_in_the_unfiltered_order(pybash, capsys):
    _code, every, _err = _run(capsys, pybash, "search", "geometry")
    code, lines, _err = _run(capsys, pybash, "search", "geometry", "--kind", "class", "--kind", "function")
    assert code == 0
    assert lines == [line for line in every if line.split(" ")[0] in {"class", "function"}] + [_PYBASH_COVERAGE]
    assert {line.split(" ")[0] for line in lines[:-1]} == {"class", "function"}
    assert "class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle" in lines


def test_search_takes_a_text_of_several_words_as_one_argument(pybash, capsys):
    code, lines, _err = _run(capsys, pybash, "search", "rect area")
    assert code == 0
    assert lines == ["method shapes.geometry.Rectangle.area shapes/geometry.py:21 def area(self)", _PYBASH_COVERAGE]


@pytest.mark.parametrize("text", ["zzz_no_such_name", "rectangl_x"])
def test_search_with_no_match_exits_4_and_prints_what_where_prints(pybash, capsys, text):
    where = _run(capsys, pybash, "where", text)
    code, lines, _err = _run(capsys, pybash, "search", text)
    assert code == where[0] == cli.EXIT_NOT_INDEXED
    assert lines == where[1]


@pytest.mark.parametrize(
    "argv, message",
    [
        ([""], "the search text is blank"),
        (["  "], "the search text is blank"),
        (["rect", "--kind", "nonsense"], "kind 'nonsense' is not one a search lists"),
        (["rect", "--limit", "0"], "a whole number from 1 to 200, got '0'"),
        (["rect", "--limit", "201"], "a whole number from 1 to 200, got '201'"),
        (["rect", "--limit", "many"], "a whole number from 1 to 200, got 'many'"),
    ],
)
def test_search_refuses_a_blank_text_an_unknown_kind_and_a_limit_out_of_range_with_the_error_contract(
    tmp_path, kanban, capsys, argv, message
):
    root = _copy(tmp_path, "pybash")
    code, lines, err = _run(capsys, root, "search", *argv)
    assert (code, lines) == (cli.EXIT_USAGE, [])
    assert [line.split(":")[0] for line in err.splitlines()] == ["error", "message", "remedy"]
    assert "error:   codegraph_cli.argument_invalid" in err
    assert message in err
    _assert_reruns_the_installed_verb(_remedy(err), kanban)
    assert not builder.locate(_PROJECT, root, kanban_root=kanban).graph_path.exists(), "a refusal builds nothing"


def test_search_on_a_root_with_no_graph_builds_it_first(tmp_path, capsys):
    root = _copy(tmp_path, "pybash")
    code = cli.main(["--project", _PROJECT, "--root", str(root), "search", "rect"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "no graph was built" in err
    assert out == _SEARCH_GOLDEN.read_text(encoding="utf-8")


def test_a_search_run_inside_a_task_adds_one_to_search_whatever_the_outcome(pybash, task_folder, capsys):
    assert _run(capsys, pybash, "search", "rect")[0] == cli.EXIT_ANSWERED
    assert codegraph_queries.load_query_counts(task_folder) == {"search": 1}
    for argv in (["zzz_no_such_name"], ["rect", "--limit", "0"], ["rect", "--json"]):
        _run(capsys, pybash, "search", *argv)
    assert codegraph_queries.load_query_counts(task_folder) == {"search": 4}


# -- docs-for ----------------------------------------------------------------------


@pytest.mark.parametrize("form", sorted(_DOCS_FOR_GOLDENS))
def test_docs_for_prints_the_golden_answer_of_each_form_and_exits_0(pydocs, capsys, form):
    argv, golden = _DOCS_FOR_GOLDENS[form]
    code = cli.main(["--project", _PROJECT, "--root", str(pydocs), *argv])
    out, err = capsys.readouterr()
    assert code == cli.EXIT_ANSWERED
    assert out == golden.read_text(encoding="utf-8")
    assert out.splitlines()[-2:] == [_PYDOCS_DOCS_LINE, _PYBASH_COVERAGE]
    assert err == ""


def test_docs_for_on_a_root_with_no_graph_builds_it_first_and_prints_the_golden_answer(tmp_path, kanban, capsys):
    root = _copy(tmp_path, "pydocs")
    argv, golden = _DOCS_FOR_GOLDENS["symbol"]
    code = cli.main(["--project", _PROJECT, "--root", str(root), *argv])
    out, err = capsys.readouterr()
    assert code == cli.EXIT_ANSWERED
    assert out == golden.read_text(encoding="utf-8")
    assert "no graph was built" in err
    assert (kanban / "projects" / _PROJECT / "codegraph").is_dir()


@pytest.mark.parametrize("how", ["given", "git"])
def test_after_a_named_script_is_deleted_for_changes_lists_each_doc_naming_it_as_unresolved(
    tmp_path, kanban, capsys, how
):
    root = _copy(tmp_path, "pydocs")
    if how == "git":
        _git(root, "init", "-q", "-b", "ai_main")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "the pydocs fixture")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built
    if how == "git":
        _git(root, "rm", "-q", "tools/deploy.sh")
        _git(root, "commit", "-q", "-m", "delete a script the docs name")
        change = ["--base", "HEAD~1"]
    else:
        (root / "tools" / "deploy.sh").unlink()
        change = ["--changed", "tools/deploy.sh"]
    assert _run(capsys, root, "refresh")[0] == cli.EXIT_ANSWERED

    code, lines, _err = _run(capsys, root, "docs-for", "--for-changes", *change)
    assert code == cli.EXIT_ANSWERED
    assert lines == [
        "unresolved docs/edge-cases.md:19 tools/deploy.sh",
        "unresolved docs/guide.md:7 tools/deploy.sh",
        "docs: 5 files, 6 mentions, 3 unresolved",
        _PYBASH_COVERAGE,
    ]


def test_docs_for_a_symbol_no_doc_mentions_prints_the_docs_and_coverage_lines_and_exits_0(pydocs, capsys):
    code, lines, err = _run(capsys, pydocs, "docs-for", "ship_release")
    assert code == cli.EXIT_ANSWERED
    assert lines == [_PYDOCS_DOCS_LINE, _PYBASH_COVERAGE]
    assert err == ""


@pytest.mark.parametrize(
    ("argv", "first"),
    [
        (["docs-for", "restoc"], "not indexed: restoc is not defined in any indexed file"),
        (["docs-for", "--file", "tools/missing.sh"], "not indexed: "),
    ],
)
def test_docs_for_an_unknown_symbol_or_file_exits_4_not_indexed(pydocs, capsys, argv, first):
    code, lines, _err = _run(capsys, pydocs, *argv)
    assert code == cli.EXIT_NOT_INDEXED == 4
    assert lines[0].startswith(first)
    assert lines[-2:] == [_PYDOCS_DOCS_LINE, _PYBASH_COVERAGE]


@pytest.mark.parametrize(
    ("argv", "error", "rerun"),
    [
        (["docs-for"], "codegraph_cli.docs_for_form_missing", ["docs-for", "--unresolved"]),
        (
            ["docs-for", "--changed", "tools/deploy.sh"],
            "codegraph_cli.docs_for_form_missing",
            ["docs-for", "--for-changes", "--changed", "tools/deploy.sh"],
        ),
        (["docs-for", "restock", "--unresolved"], "codegraph_cli.docs_for_form_conflict", ["docs-for", "restock"]),
        (
            ["docs-for", "--file", "tools/deploy.sh", "--for-changes"],
            "codegraph_cli.docs_for_form_conflict",
            ["docs-for", "--file", "tools/deploy.sh"],
        ),
        (
            ["docs-for", "--unresolved", "--base", "HEAD"],
            "codegraph_cli.docs_for_form_conflict",
            ["docs-for", "--unresolved"],
        ),
    ],
)
def test_docs_for_with_no_form_or_two_exits_2_with_the_error_contract_and_builds_nothing(
    tmp_path, kanban, capsys, argv, error, rerun
):
    root = _copy(tmp_path, "pydocs")
    code, lines, err = _run(capsys, root, *argv)
    assert code == cli.EXIT_USAGE == 2
    assert lines == []
    assert f"error:   {error}" in err
    assert "message: " in err
    remedy = _remedy(err)
    assert shlex.split(remedy)[1:] == ["--project", _PROJECT, "--root", str(root), *rerun]
    _assert_reruns_the_installed_verb(remedy, kanban)
    assert not _cache(kanban).exists(), "a refused docs-for reads and builds nothing"


@pytest.mark.parametrize(
    ("checkout", "change", "error"),
    [
        (False, [], "codegraph_changes.not_a_checkout"),
        (True, ["--base", "no-such-ref"], "codegraph_changes.base_unresolved"),
    ],
    ids=["not a checkout", "base names no commit"],
)
def test_docs_for_changes_git_cannot_give_exits_2_for_docs_for_and_the_pasted_remedy_runs(
    tmp_path, kanban, capsys, checkout, change, error
):
    root = _copy(tmp_path, "pydocs")
    if checkout:
        _git(root, "init", "-q", "-b", "ai_main")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "the pydocs fixture")
    assert builder.cold_build(_PROJECT, root, kanban_root=kanban).built

    code, lines, err = _run(capsys, root, "docs-for", "--for-changes", *change)
    assert code == cli.EXIT_USAGE == 2
    assert lines == []
    assert err.startswith(f"error:   {error}\nmessage: "), err
    message = next(line for line in err.splitlines() if line.startswith("message: "))
    assert "impact" not in message.replace(str(root), ""), message
    remedy = _remedy(err)
    words = shlex.split(remedy)
    assert words[1:7] == ["--project", _PROJECT, "--root", str(root), "docs-for", "--for-changes"], words
    if checkout:
        assert words[7:] == ["--base", _git(root, "rev-parse", "HEAD").strip()]
    else:
        assert words[7] == "--changed" and len(words) == 9 and (root / words[8]).is_file(), words

    env = _outside_the_kanban_root(tmp_path, kanban)
    rerun = subprocess.run(
        ["bash", "-c", remedy],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path / "elsewhere"),
        timeout=120,
        check=False,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert rerun.stdout.splitlines()[-2:] == [_PYDOCS_DOCS_LINE, _PYBASH_COVERAGE], rerun.stdout


def test_docs_for_a_blank_symbol_exits_2_with_the_error_contract(pydocs, capsys):
    code, _lines, err = _run(capsys, pydocs, "docs-for", " ")
    assert code == cli.EXIT_USAGE
    assert "error:   codegraph_cli.argument_invalid" in err


@pytest.mark.parametrize(
    ("config", "shim", "reason"),
    [
        ("[codegraph]\nenabled = false\n", False, "enabled = false"),
        ("[codegraph]\ndoc_links = false\n", False, "doc_links = false"),
        ("", True, "the doc pass failed: RuntimeError: shimmed doc pass failure"),
    ],
    ids=["graph off", "docs off", "doc pass fails"],
)
@pytest.mark.parametrize("form", sorted(_DOCS_FOR_GOLDENS))
def test_docs_for_with_the_graph_unavailable_or_the_docs_off_or_not_indexed_exits_3(
    tmp_path, kanban, capsys, monkeypatch, config, shim, reason, form
):
    if config:
        (kanban / "projects" / _PROJECT / "project.cfg").write_text(config, encoding="utf-8")
    if shim:
        monkeypatch.setattr(builder, "link_docs", _raise_in_link_docs)
    root = _copy(tmp_path, "pydocs")
    code, lines, _err = _run(capsys, root, *_DOCS_FOR_GOLDENS[form][0])
    assert code == cli.EXIT_UNAVAILABLE == 3
    assert lines[0].startswith("unavailable: ") and reason in lines[0]
    assert lines[-2].startswith("docs: ")
    assert lines[-1].startswith("coverage: ")


@pytest.mark.parametrize("form", sorted(_DOCS_FOR_GOLDENS))
def test_docs_for_json_prints_the_docs_for_result_unchanged(pydocs, kanban, capsys, form):
    argv = _DOCS_FOR_GOLDENS[form][0]
    code, lines, _err = _run(capsys, pydocs, *argv, "--json")
    named = {
        "symbol": {"symbol": "restock"},
        "file": {"file": "tools/deploy.sh"},
        "for-changes": {"for_changes": True, "changed": ["inventory/stock.py", "tools/deploy.sh"]},
        "unresolved": {"unresolved": True},
    }[form]
    expected = docs_for.docs_for(_PROJECT, root=pydocs, kanban_root=kanban, **named)
    assert code == cli.EXIT_ANSWERED
    assert len(lines) > 1 and json.loads("\n".join(lines)) == expected
    assert expected["form"] == form


def test_docs_for_help_names_its_forms_and_the_change_flags(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["docs-for", "--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    for word in ("SYMBOL", "--file PATH", "--for-changes", "--changed PATH", "--base REF", "--unresolved"):
        assert word in out, word


# -- the process exit code -------------------------------------------------------


def test_the_module_run_by_path_exits_with_the_outcome_code(mixed, kanban, tmp_path):
    (tmp_path / "tmp").mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    proc = subprocess.run(
        [sys.executable, str(_MODULE_FILE), "--project", _PROJECT, "--root", str(mixed), "where", "audit_levels"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert proc.returncode == 4, proc.stderr
    assert proc.stdout.startswith("not indexed: audit_levels")


# -- query counts in the task's metrics record -------------------------------------


@pytest.fixture
def task_folder(tmp_path, monkeypatch) -> pathlib.Path:
    """A sandbox task folder, named by PGAI_TASK_ID and PGAI_TASKS_DIR as the wake exports them."""
    tasks = tmp_path / "kanban" / "projects" / _PROJECT / "tasks"
    folder = tasks / "CODER-20260101-001-sample-task"
    (folder / "artifacts").mkdir(parents=True)
    monkeypatch.setenv("PGAI_TASK_ID", folder.name)
    monkeypatch.setenv("PGAI_TASKS_DIR", str(tasks))
    return folder


def _record(folder: pathlib.Path) -> pathlib.Path:
    return folder / codegraph_queries.RECORD


def test_runs_inside_a_task_count_each_subcommand_in_the_tasks_record(pybash, task_folder, capsys):
    for argv in (["where", "area"], ["where", "greet"], ["callers", "area"]):
        code, _lines, _err = _run(capsys, pybash, *argv)
        assert code == 0, argv
    record = json.loads(_record(task_folder).read_text(encoding="utf-8"))
    assert record == {"by_subcommand": {"callers": 1, "where": 2}}
    assert codegraph_queries.load_query_counts(task_folder) == {"callers": 1, "where": 2}
    assert sorted(path.name for path in (task_folder / "artifacts").iterdir()) == ["codegraph_queries.json"]


def test_every_subcommand_and_every_outcome_counts(pybash, kanban, task_folder, capsys):
    questions = (["callees", "area"], ["file", "shapes/geometry.py"], ["tests-for", "area"])
    for argv in (*questions, ["status"], ["extractors"]):
        _run(capsys, pybash, *argv)
    _run(capsys, pybash, "where", "no_such_symbol")
    _run(capsys, pybash, "impact", "--changed", "shapes/geometry.py")
    _run(capsys, pybash, "impact", "--changed", "shapes/geometry.py", "--tests-only")
    _run(capsys, pybash, "map", "--budget-lines", "3")
    _run(capsys, pybash, "pack", "--symbol", "area", "--file", "lib/common.sh")
    _run(capsys, pybash, "refresh")
    _run(capsys, pybash, "rebuild")
    assert codegraph_queries.load_query_counts(task_folder) == {
        "callees": 1,
        "file": 1,
        "tests-for": 1,
        "impact": 2,
        "map": 1,
        "pack": 1,
        "status": 1,
        "extractors": 1,
        "where": 1,
        "refresh": 1,
        "rebuild": 1,
    }


@pytest.mark.parametrize("unset", [("PGAI_TASK_ID",), ("PGAI_TASKS_DIR",), ("PGAI_TASK_ID", "PGAI_TASKS_DIR")])
def test_runs_with_the_task_variables_unset_write_no_record(pybash, task_folder, monkeypatch, capsys, unset):
    for name in unset:
        monkeypatch.delenv(name)
    for argv in (["where", "area"], ["where", "area"], ["callers", "area"]):
        assert _run(capsys, pybash, *argv)[0] == 0
    assert list((task_folder / "artifacts").iterdir()) == []


def test_a_task_id_naming_no_task_folder_writes_nothing(pybash, task_folder, monkeypatch, capsys):
    monkeypatch.setenv("PGAI_TASK_ID", "CODER-20260101-002-not-a-folder")
    assert _run(capsys, pybash, "where", "area")[0] == 0
    assert sorted(path.name for path in task_folder.parent.iterdir()) == [task_folder.name]
    assert list((task_folder / "artifacts").iterdir()) == []


def _make_record_unwritable(folder: pathlib.Path, how: str) -> None:
    if how == "record is a directory":
        _record(folder).mkdir()
    else:
        (folder / "artifacts").chmod(0o500)


@pytest.mark.parametrize("how", ["record is a directory", "artifacts folder is read-only"])
@pytest.mark.parametrize(
    "argv", [["where", "area"], ["callers", "area"], ["where", "no_such_symbol"], ["status"], ["file", "nowhere.py"]]
)
def test_an_unwritable_record_leaves_output_and_exit_code_as_outside_a_task(
    pybash, task_folder, monkeypatch, capsys, how, argv
):
    if how == "artifacts folder is read-only" and hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root writes through a read-only directory")
    with monkeypatch.context() as outside:
        outside.delenv("PGAI_TASK_ID")
        expected = _run(capsys, pybash, *argv)
    _make_record_unwritable(task_folder, how)
    try:
        assert _run(capsys, pybash, *argv) == expected
    finally:
        (task_folder / "artifacts").chmod(0o755)
    assert not _record(task_folder).is_file()


def test_a_docs_for_run_inside_a_task_adds_one_to_docs_for_and_leaves_every_other_count(
    pydocs, task_folder, monkeypatch, capsys
):
    for argv in (["where", "restock"], ["status"], ["file", "tools/deploy.sh"]):
        _run(capsys, pydocs, *argv)
    before = codegraph_queries.load_query_counts(task_folder)
    assert _run(capsys, pydocs, "docs-for", "restock")[0] == cli.EXIT_ANSWERED
    assert codegraph_queries.load_query_counts(task_folder) == {**before, "docs-for": 1}
    for argv in (["docs-for", "--unresolved"], ["docs-for", "restoc"], ["docs-for"]):
        _run(capsys, pydocs, *argv)
    assert codegraph_queries.load_query_counts(task_folder) == {**before, "docs-for": 4}

    monkeypatch.delenv("PGAI_TASK_ID")
    recorded = _record(task_folder).read_bytes()
    assert _run(capsys, pydocs, "docs-for", "restock")[0] == cli.EXIT_ANSWERED
    assert _record(task_folder).read_bytes() == recorded, "outside a task nothing is written"


def test_every_subcommand_of_the_verb_is_one_the_record_counts():
    # health is a check of the dev-tree graph rather than a question about a checkout, and is not counted.
    counted = tuple(name for name, _argument, _summary in cli._SUBCOMMANDS if name != "health")
    assert counted == codegraph_queries.SUBCOMMANDS


# -- project plugins ---------------------------------------------------------------

_PLUGINS = _FIXTURES / "plugins"
_IMPORT_ERROR = "ModuleNotFoundError: No module named 'a_library_that_is_not_installed'"


def _plugin_project(kanban: pathlib.Path, *plugins: str) -> str:
    """A project under a generated name holding the named fixture plugins, with a coverage floor of 0."""
    name = f"plugins-{uuid.uuid4().hex[:8]}"
    extractors = kanban / "projects" / name / "codegraph" / "extractors"
    extractors.mkdir(parents=True)
    for plugin in plugins:
        shutil.copy(_PLUGINS / "extractors" / f"{plugin}.py", extractors)
    (kanban / "projects" / name / "project.cfg").write_text("[codegraph]\nmin_coverage_pct = 0\n", encoding="utf-8")
    return name


@pytest.fixture
def plugin_root(tmp_path) -> pathlib.Path:
    root = tmp_path / "plugin-root"
    shutil.copytree(_PLUGINS / "root", root)
    return root


def _run_in(capsys, project: str, root: pathlib.Path, *argv: str) -> tuple[int, list[str], str]:
    """Run the command line in-process for *project*; the exit code, stdout lines and stderr."""
    code = cli.main(["--project", project, "--root", str(root), *argv])
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


def _failed_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("plugin failed: ")]


def _shipped_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(("python: ", "bash: "))]


def test_a_foo_plugin_lets_where_find_its_definition_and_counts_foo_as_indexed(kanban, plugin_root, capsys):
    project = _plugin_project(kanban, "foo_lines")
    code, lines, _err = _run_in(capsys, project, plugin_root, "where", "area")
    assert code == cli.EXIT_ANSWERED
    assert lines[0] == "function area lib/shapes.foo:1 [clean]"

    code, lines, _err = _run_in(capsys, project, plugin_root, "status")
    assert code == cli.EXIT_ANSWERED and _failed_lines(lines) == []
    assert [line.split(",")[:2] for line in lines if line.startswith("foo: ")] == [
        ["foo: foo_lines", " 2 of 2 files indexed (100%)"]
    ]
    assert lines[-1] == "coverage: python 100% bash 100% foo 100% ruby 0% (1 file not indexed)"


def test_a_plugin_that_fails_to_import_is_reported_once_and_the_shipped_extractors_still_index_the_root(
    kanban, plugin_root, capsys
):
    _code, plain, _err = _run_in(capsys, _plugin_project(kanban), plugin_root, "refresh")
    _code, plain_status, _err = _run_in(capsys, _plugin_project(kanban), plugin_root, "status")
    project = _plugin_project(kanban, "broken_import")

    code, lines, _err = _run_in(capsys, project, plugin_root, "refresh")
    assert code == cli.EXIT_ANSWERED
    assert _failed_lines(lines) == [f"plugin failed: broken_import (import): {_IMPORT_ERROR}"]

    code, lines, _err = _run_in(capsys, project, plugin_root, "status")
    assert code == cli.EXIT_ANSWERED
    assert _failed_lines(lines) == [f"plugin failed: broken_import (import): {_IMPORT_ERROR}"]
    assert [line.split(",")[:2] for line in lines if line.startswith("ruby: ")] == [
        ["ruby: not indexed", " 0 of 1 files indexed (0%)"]
    ]
    assert _shipped_lines(lines) and _shipped_lines(lines) == _shipped_lines(plain_status)

    code, json_lines, _err = _run_in(capsys, project, plugin_root, "status", "--json")
    failures = json.loads("\n".join(json_lines))["plugin_failures"]
    assert [(f["plugin"], f["stage"], f["error"]) for f in failures] == [("broken_import", "import", _IMPORT_ERROR)]
    assert failures[0]["path"] == str(kanban / "projects" / project / "codegraph" / "extractors" / "broken_import.py")


def test_status_of_a_root_with_no_graph_names_the_plugins_that_fail_to_load_and_builds_nothing(
    kanban, plugin_root, capsys
):
    project = _plugin_project(kanban, "broken_import")
    code, lines, _err = _run_in(capsys, project, plugin_root, "status")
    assert code == cli.EXIT_ANSWERED and any(line.startswith("not built: ") for line in lines)
    assert _failed_lines(lines) == [f"plugin failed: broken_import (import): {_IMPORT_ERROR}"]
    assert not (kanban / "projects" / project / "codegraph" / "roots").exists()


def test_a_plugin_whose_extract_raises_on_every_file_is_reported_once_per_build(kanban, plugin_root, capsys):
    project = _plugin_project(kanban, "bar_raises")
    expected = [
        "plugin failed: bar_raises (extract): RuntimeError: the bar reader is not finished "
        "(reading data/first.bar; 2 files left uncovered)"
    ]
    for subcommand in ("rebuild", "refresh", "refresh"):
        code, lines, _err = _run_in(capsys, project, plugin_root, subcommand)
        assert code == cli.EXIT_ANSWERED, subcommand
        assert _failed_lines(lines) == expected, subcommand

        code, lines, _err = _run_in(capsys, project, plugin_root, "status")
        assert _failed_lines(lines) == expected
        assert [line.split(",")[:2] for line in lines if line.startswith("bar: ")] == [
            ["bar: not indexed", " 0 of 2 files indexed (0%)"]
        ]

    code, json_lines, _err = _run_in(capsys, project, plugin_root, "refresh", "--json")
    assert code == cli.EXIT_ANSWERED
    assert [f["plugin"] for f in json.loads("\n".join(json_lines))["plugin_failures"]] == ["bar_raises"]


def test_a_plugin_failure_that_leaves_the_main_language_unread_reads_the_same_in_refresh_and_status(
    tmp_path, kanban, capsys
):
    root = tmp_path / "bar-root"
    root.mkdir()
    (root / "b.bar").write_text("x\n", encoding="utf-8")
    (root / "c.bar").write_text("y\n", encoding="utf-8")
    project = _plugin_project(kanban, "bar_raises")
    failed = [
        "plugin failed: bar_raises (extract): RuntimeError: the bar reader is not finished "
        "(reading b.bar; 2 files left uncovered)"
    ]
    coverage = "coverage: bar 0% (2 files not indexed)"

    code, lines, _err = _run_in(capsys, project, root, "refresh")
    assert code == cli.EXIT_UNAVAILABLE
    assert lines[0].startswith("unavailable: the main language, bar ")
    assert _failed_lines(lines) == failed and lines[-1] == coverage
    reason = lines[0].removeprefix("unavailable: ")

    for _ in range(2):
        status_code, status, _err = _run_in(capsys, project, root, "status")
        assert status_code == code
        assert status[0] == f"state: unavailable ({reason})"
        assert not any(line.startswith(("state: available", "not built: ")) for line in status)
        assert [line.split(",")[:2] for line in status if line.startswith("bar: ")] == [
            ["bar: not indexed", " 0 of 2 files indexed (0%)"]
        ]
        assert "files: 0 indexed of 2 seen" in status
        assert _failed_lines(status) == failed and status[-1] == coverage

    status_code, json_lines, _err = _run_in(capsys, project, root, "status", "--json")
    result = json.loads("\n".join(json_lines))
    assert status_code == code and (result["outcome"], result["state"]) == ("unavailable", "unavailable")
    assert result["coverage"]["line"] == coverage and result["coverage"]["files_indexed"] == 0
    assert [(f["plugin"], f["stage"]) for f in result["plugin_failures"]] == [("bar_raises", "extract")]


def test_a_plugin_claiming_py_does_not_take_it_and_status_reports_the_refused_claim(kanban, plugin_root, capsys):
    project = _plugin_project(kanban, "py_claimer")
    code, lines, _err = _run_in(capsys, project, plugin_root, "refresh")
    assert code == cli.EXIT_ANSWERED
    code, lines, _err = _run_in(capsys, project, plugin_root, "status")
    assert _failed_lines(lines) == [
        "plugin failed: py_claimer (register): extractor 'py_lines' claims extension '.py', which the shipped "
        "extractor 'python_ast' holds; shipped extractors keep their claims"
    ]
    assert [line.split(",")[:2] for line in lines if line.startswith("python: ")] == [
        ["python: ast", " 2 of 2 files indexed (100%)"]
    ]


def _bash_in_force() -> str:
    load_extractors()
    return REGISTRY.lookup("probe.sh").name


def _generic_languages_in_force() -> list[str]:
    """The languages the shipped generic tree-sitter extractor reads, sorted as listed; none without the pack."""
    load_extractors()
    return sorted(extractor.language for extractor in REGISTRY.extractors() if extractor.name == "generic_treesitter")


def test_extractors_lists_each_extractor_with_its_source_and_extensions(kanban, tmp_path, capsys):
    project, root = _plugin_project(kanban, "foo_lines"), _copy(tmp_path, "pybash")
    code, lines, _err = _run_in(capsys, project, root, "extractors")
    assert code == cli.EXIT_ANSWERED
    # With the language pack installed the shipped generic extractor lists one
    # line per language after bash and before the project plugin; without it, none.
    generic = [f"extractor: generic_treesitter ({language}): shipped, " for language in _generic_languages_in_force()]
    after_generic = 2 + len(generic)
    assert [line[: len(start)] for line, start in zip(lines[2:after_generic], generic)] == generic
    assert lines[:2] + lines[after_generic:] == [
        "extractor: python_ast (python): shipped, extensions .py .pyi, interpreters python",
        f"extractor: {_bash_in_force()} (bash): shipped, extensions .bash .sh, interpreters bash dash sh",
        "extractor: foo_lines (foo): project, plugin foo_lines, extensions .foo",
        "uncovered: none",
    ]
    assert not (kanban / "projects" / project / "codegraph" / "roots").exists()


def test_extractors_json_is_the_listing_functions_result_unchanged(kanban, plugin_root, capsys):
    project = _plugin_project(kanban, "foo_lines", "broken_import")
    code, json_lines, _err = _run_in(capsys, project, plugin_root, "--json", "extractors")
    assert code == cli.EXIT_ANSWERED
    expected = extractor_listing.list_extractors(project, root=plugin_root, kanban_root=kanban)
    assert json.loads("\n".join(json_lines)) == expected
    assert [entry["name"] for entry in expected["extractors"] if entry["source"] == "project"] == ["foo_lines"]
    assert [failure["plugin"] for failure in expected["plugin_failures"]] == ["broken_import"]


def test_extractors_prints_a_plugin_that_fails_to_load_with_its_reason(kanban, plugin_root, capsys):
    project = _plugin_project(kanban, "foo_lines", "broken_import")
    code, lines, _err = _run_in(capsys, project, plugin_root, "extractors")
    assert code == cli.EXIT_ANSWERED
    assert _failed_lines(lines) == [f"plugin failed: broken_import (import): {_IMPORT_ERROR}"]
    assert "extractor: foo_lines (foo): project, plugin foo_lines, extensions .foo" in lines
    assert "uncovered: ruby, no extractor, 1 file" in lines


def test_extractors_answers_with_the_graph_turned_off(tmp_path, kanban, capsys):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[codegraph]\nenabled = false\n", encoding="utf-8")
    code, lines, _err = _run(capsys, _copy(tmp_path, "mixed"), "extractors")
    assert code == cli.EXIT_ANSWERED
    assert lines[0].startswith("extractor: python_ast (python): shipped")
    assert not _cache(kanban).exists()
