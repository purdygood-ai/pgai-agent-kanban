"""
test_codegraph_targeted.py
==========================
Unit tests for pgai_agent_kanban.codegraph.targeted — resolving
``{tests_for_changes}`` in a targeted test command template for one checkout:

  - substitute() puts each test path, shell-quoted, in place of every
    placeholder; with no tests it removes each placeholder and the blanks
    just before it, and leaves the rest of the command (``{files}``
    included) as written.
  - In a sandbox RC (the Python-plus-bash fixture on ai_main, the Active RC
    branch cut from it, a task worktree cut from the RC): a commit touching
    a covered file resolves the placeholder to the covering test files, the
    list impact's tests-only list gives; a change no test covers, no change
    at all, no checkout root, a root that is not a git checkout, and no
    graph built each remove it, and the log line names the case.
  - The prompt line carries the resolved command; the command line prints
    the prompt line on stdout and the log line on stderr and exits 0, and
    prints nothing for a template without the placeholder.
  - Resolving writes no codegraph_queries record even with PGAI_TASK_ID and
    PGAI_TASKS_DIR naming a task folder.

Each checkout is a copy of team/tests/fixtures/codegraph/pybash under
tmp_path, and the kanban root a throwaway directory under tmp_path passed
explicitly.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.codegraph import builder, impact, targeted
from tests.fixtures.binary_guard import require_binary

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_FIXTURE = _TEAM_DIR / "tests" / "fixtures" / "codegraph" / "pybash"
_PROJECT = "sample"
_RC = "v0.1.0"
_GIT_IDENTITY = ("-c", "user.email=test@pgai.local", "-c", "user.name=PGAI Test")
_TEMPLATE = "bash run.sh --files {tests_for_changes} && bash other.sh --files {files}"
_REMOVED = "bash run.sh --files && bash other.sh --files {files}"


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    require_binary("git", label="codegraph-targeted")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _git(root: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit_all(root: pathlib.Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    project = tmp_path / "kanban" / "projects" / _PROJECT
    project.mkdir(parents=True)
    (project / "project.cfg").write_text("[project]\nbranch_prefix = ai_\n", encoding="utf-8")
    (project / "release-state.md").write_text(f"# Release State\n\n## Active RC\n{_RC}\n", encoding="utf-8")
    return project.parents[1]


@pytest.fixture
def worktree(tmp_path, kanban) -> pathlib.Path:
    """A task worktree cut from the Active RC branch of a dev tree holding the fixture; not yet built."""
    dev = tmp_path / "dev"
    shutil.copytree(_FIXTURE, dev)
    _git(dev, "init", "-q", "-b", "ai_main")
    _commit_all(dev, "the fixture")
    _git(dev, "branch", f"ai_rc/{_RC}")
    tree = tmp_path / "worktree"
    _git(dev, "worktree", "add", "-q", "-b", "ai_feature/task", str(tree), f"ai_rc/{_RC}")
    return tree


def _build(root: pathlib.Path, kanban: pathlib.Path) -> None:
    assert builder.refresh(_PROJECT, root, kanban_root=kanban).built


def _resolve(root, kanban, template: str = _TEMPLATE) -> targeted.Resolution:
    return targeted.resolve(_PROJECT, template, root, kanban_root=kanban)


# -- substitute --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "tests", "expected"),
    [
        ("run --files {tests_for_changes}", ["a.py", "b c.py"], "run --files a.py 'b c.py'"),
        ("a {tests_for_changes} && b {tests_for_changes}", ["t.py"], "a t.py && b t.py"),
        ("run --files {tests_for_changes} {files}", ["t.py"], "run --files t.py {files}"),
        ("run --files {tests_for_changes}", [], "run --files"),
        ("a  {tests_for_changes} && b\t{tests_for_changes}", [], "a && b"),
        ("{tests_for_changes} run {files}", [], "run {files}"),
        ("run --files {tests_for_changes} {files}", [], "run --files {files}"),
    ],
)
def test_substitute_replaces_every_placeholder_or_removes_it_with_the_blanks_before_it(template, tests, expected):
    assert targeted.substitute(template, tests) == expected


# -- resolve -----------------------------------------------------------------------


def test_a_committed_change_to_a_covered_file_resolves_to_the_impact_tests_only_list(worktree, kanban):
    geometry = worktree / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text().replace("width * height", "height * width"), encoding="utf-8")
    _commit_all(worktree, "task: swap the area factors")
    _build(worktree, kanban)

    result = _resolve(worktree, kanban)

    expected = impact.covering_test_files(impact.impact(_PROJECT, root=worktree, kanban_root=kanban))
    assert expected == ["tests/test_geometry.py"]
    assert result.case is targeted.Case.RESOLVED
    assert result.tests == tuple(expected)
    assert result.command == "bash run.sh --files tests/test_geometry.py && bash other.sh --files {files}"
    assert result.log_line == (
        "targeted tests: resolved {tests_for_changes} to 1 covering test file: tests/test_geometry.py "
        f"root={worktree}"
    )
    assert result.prompt_line == (
        "Targeted test command for this task, with {tests_for_changes} resolved to the 1 test file covering "
        f"its changes: {result.command}"
    )


def test_a_change_no_test_covers_removes_the_placeholder(worktree, kanban):
    (worktree / "notes.txt").write_text("more notes\n", encoding="utf-8")
    _commit_all(worktree, "task: notes only")
    _build(worktree, kanban)

    result = _resolve(worktree, kanban)

    assert (result.case, result.tests, result.command) == (targeted.Case.NO_COVERING_TESTS, (), _REMOVED)
    assert result.log_line.startswith("targeted tests: removed {tests_for_changes}: no covering tests (")
    assert result.prompt_line.endswith(f"removed (no covering tests): {_REMOVED}")


def test_a_worktree_with_no_changes_removes_the_placeholder_and_names_the_base(worktree, kanban):
    _build(worktree, kanban)

    result = _resolve(worktree, kanban)

    assert (result.case, result.command) == (targeted.Case.NO_CHANGES, _REMOVED)
    assert result.log_line.startswith(
        f"targeted tests: removed {{tests_for_changes}}: no changes (no file changed since ai_rc/{_RC} (merge base "
    )


@pytest.mark.parametrize("how", ["no_root", "not_a_checkout", "not_built"])
def test_a_graph_that_cannot_answer_removes_the_placeholder(tmp_path, worktree, kanban, how):
    root: pathlib.Path | None = worktree
    if how == "no_root":
        root = None
    elif how == "not_a_checkout":
        root = tmp_path / "plain"
        shutil.copytree(_FIXTURE, root)
        _build(root, kanban)

    result = _resolve(root, kanban)

    assert (result.case, result.tests, result.command) == (targeted.Case.UNAVAILABLE, (), _REMOVED)
    assert result.log_line.startswith("targeted tests: removed {tests_for_changes}: graph unavailable (")
    assert result.log_line.endswith(f"root={root if root is not None else 'none'}")


def test_an_unexpected_failure_removes_the_placeholder_and_names_it(monkeypatch, worktree, kanban):
    def boom(*_args, **_kwargs):
        raise RuntimeError("fixture failure")

    monkeypatch.setattr(impact, "impact", boom)
    result = _resolve(worktree, kanban)
    assert (result.case, result.command) == (targeted.Case.UNAVAILABLE, _REMOVED)
    assert "(the impact question failed: fixture failure)" in result.log_line


def test_resolving_records_no_codegraph_query_inside_a_task(monkeypatch, tmp_path, worktree, kanban):
    tasks = tmp_path / "tasks"
    (tasks / "CODER-20260101-001-probe" / "artifacts").mkdir(parents=True)
    monkeypatch.setenv("PGAI_TASK_ID", "CODER-20260101-001-probe")
    monkeypatch.setenv("PGAI_TASKS_DIR", str(tasks))
    (worktree / "shapes" / "geometry.py").write_text("def area(w, h):\n    return w * h\n", encoding="utf-8")
    _build(worktree, kanban)

    assert _resolve(worktree, kanban).case is targeted.Case.RESOLVED
    assert not (tasks / "CODER-20260101-001-probe" / "artifacts" / "codegraph_queries.json").exists()


# -- the command line ----------------------------------------------------------------


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.codegraph.targeted", "--project", _PROJECT, *args],
        capture_output=True,
        text=True,
        cwd=_TEAM_DIR,
        timeout=120,
    )


def test_the_command_line_prints_the_prompt_line_and_the_log_line(worktree, kanban):
    _build(worktree, kanban)
    done = _cli("--root", str(worktree), "--kanban-root", str(kanban), "--template", _TEMPLATE)
    assert done.returncode == 0, done.stderr
    expected = _resolve(worktree, kanban)
    assert done.stdout == expected.prompt_line + "\n"
    assert done.stderr == expected.log_line + "\n"

    as_json = _cli("--root", str(worktree), "--kanban-root", str(kanban), "--template", _TEMPLATE, "--json")
    assert json.loads(as_json.stdout) == expected.to_dict()


def test_the_command_line_prints_nothing_for_a_template_without_the_placeholder(kanban):
    done = _cli("--no-root", "--kanban-root", str(kanban), "--template", "bash run.sh --files {files}")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
