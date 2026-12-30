"""Tests of pgai_agent_kanban/codegraph/reading_gaps.py: an answer names what the graph saw and could not read.

Each question is asked through the package's command line, called in this process: the rule names a line it prints.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.__main__ import main
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.codegraph_checkout import write_tree

PROJECT = "project-a"

TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n",
    "report.py": "from shapes import area\n\n\ndef report():\n    return area(1, 2)\n",
    "tests/test_shapes.py": "from shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
    "lib/common.sh": "greet() {\n  echo hello\n}\n\npart() {\n  echo bye\n}\n",
    "bin/run.sh": "#!/usr/bin/env bash\nset -e\n\nrun() {\n  echo run\n  greet | other\n}\n",
}
# The same script with a sixth line the parser cannot read; it holds the word greet.
MISREAD = {"bin/run.sh": TREE["bin/run.sh"].replace("|", "| |")}

Ask = Callable[..., list[str]]


@pytest.fixture
def project_root(two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The project's directory, its kanban root in the environment and its branch prefix that of the repository."""
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)
    project = two_project_root / "projects" / PROJECT
    cfg = project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(
        text.replace("[project]\n", "[project]\nbranch_prefix = ai_\n"),
        encoding="utf-8",
    )
    return project


@pytest.fixture
def repo(project_root: pathlib.Path, throwaway_repo: ThrowawayRepo) -> ThrowawayRepo:
    """A checkout holding TREE, committed on its main branch; no graph of it is built."""
    write_tree(throwaway_repo.tree, TREE)
    commit_all(throwaway_repo)
    return throwaway_repo


@pytest.fixture
def ask(project_root: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> Ask:
    """The printed lines of one run of the verb with *words* on the checkout *root*, which exits 0."""

    def run(root: pathlib.Path, *words: str) -> list[str]:
        capsys.readouterr()
        assert main(["--project", PROJECT, "--root", str(root), *words]) == 0
        return capsys.readouterr().out.splitlines()

    return run


def commit_all(repo: ThrowawayRepo) -> None:
    """Commit everything in *repo*'s working tree."""
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "tree")


def nest_repository(root: pathlib.Path) -> None:
    """Make *root* a git repository of its own with one commit, which calls the ``area`` it defines."""
    nested = ThrowawayRepo(root, root)
    write_tree(
        root,
        {"inner.py": "def area():\n    return 0\n\n\ndef inner_caller():\n    return area()\n"},
    )
    nested.git("init", "-q", "-b", "main")
    nested.git("config", "user.name", "Nested")
    nested.git("config", "user.email", "nested@example.com")
    commit_all(nested)


def incomplete(lines: list[str]) -> list[str]:
    """The ``incomplete:`` lines of an answer."""
    return [line for line in lines if line.startswith("incomplete: ")]


@pytest.fixture
def add_gap(repo: ThrowawayRepo) -> Callable[[str], None]:
    """Add to the checkout one part the graph cannot read."""

    def add(kind: str) -> None:
        if kind == "misread lines":
            write_tree(repo.tree, MISREAD)
            return
        nest_repository(repo.tree / "vendor" / "sub")
        if kind == "submodule":
            # A tracked entry for a repository inside the checkout is what a submodule is to git.
            repo.git("-c", "advice.addEmbeddedRepo=false", "add", "vendor/sub")
            repo.git("commit", "-q", "-m", "submodule")

    return add


# Each kind of gap, and what an answer about greet names it by.
GAPS = {
    "submodule": "vendor/sub",
    "nested repository": "vendor/sub",
    "misread lines": "bin/run.sh:6",
}


@pytest.mark.rule("CG-11")
@pytest.mark.parametrize("kind", GAPS)
def test_an_answer_an_unread_part_might_change_names_that_part(
    repo: ThrowawayRepo, ask: Ask, add_gap: Callable[[str], None], kind: str
) -> None:
    questions = [
        ("where", "greet"),
        ("callers", "greet"),
        ("tests-for", "greet"),
        ("impact", "--changed", "lib/common.sh"),
    ]
    before = {words[0]: incomplete(ask(repo.tree, *words)) for words in questions}
    add_gap(kind)
    builder.refresh(PROJECT, repo.tree)

    after = {words[0]: incomplete(ask(repo.tree, *words)) for words in questions}

    assert before == {question: [] for question in before}
    unnamed = {question: lines for question, lines in after.items() if len(lines) != 1 or GAPS[kind] not in lines[0]}
    assert unnamed == {}


@pytest.mark.rule("CG-11")
@pytest.mark.parametrize("kind", GAPS)
def test_an_unread_part_changes_neither_the_state_nor_the_coverage(
    repo: ThrowawayRepo, ask: Ask, add_gap: Callable[[str], None], kind: str
) -> None:
    def state_and_coverage() -> tuple[str, str]:
        lines = ask(repo.tree, "status")
        return lines[0], lines[-1]

    builder.refresh(PROJECT, repo.tree)
    before = state_and_coverage()
    add_gap(kind)
    builder.refresh(PROJECT, repo.tree)

    assert incomplete(ask(repo.tree, "callers", "greet"))
    assert before[0].startswith("state: available") and before[1].count(" 100%") == 2
    assert state_and_coverage() == before


@pytest.mark.rule("CG-11")
def test_an_answer_the_misread_lines_cannot_change_carries_no_incomplete_line(
    repo: ThrowawayRepo, ask: Ask, add_gap: Callable[[str], None]
) -> None:
    add_gap("misread lines")
    builder.refresh(PROJECT, repo.tree)

    assert incomplete(ask(repo.tree, "callers", "greet"))
    assert incomplete(ask(repo.tree, "callers", "part")) == []


@pytest.mark.rule("CG-11")
def test_a_refresh_keeps_the_misread_lines_of_a_file_it_did_not_read_again(
    repo: ThrowawayRepo, ask: Ask, add_gap: Callable[[str], None]
) -> None:
    add_gap("misread lines")
    builder.refresh(PROJECT, repo.tree)
    write_tree(
        repo.tree,
        {"shapes.py": TREE["shapes.py"] + "\n\ndef volume():\n    return 1\n"},
    )

    again = builder.refresh(PROJECT, repo.tree)

    assert again.extracted == ("shapes.py",)
    lines = incomplete(ask(repo.tree, "callers", "greet"))
    assert len(lines) == 1 and "bin/run.sh:6" in lines[0]


@pytest.mark.rule("CG-11")
def test_a_repaired_file_is_no_longer_named_as_partly_read(
    repo: ThrowawayRepo, ask: Ask, add_gap: Callable[[str], None]
) -> None:
    add_gap("misread lines")
    builder.refresh(PROJECT, repo.tree)
    misread = incomplete(ask(repo.tree, "callers", "greet"))
    write_tree(repo.tree, {"bin/run.sh": TREE["bin/run.sh"]})
    builder.refresh(PROJECT, repo.tree)

    assert misread != []
    assert incomplete(ask(repo.tree, "callers", "greet")) == []


@pytest.mark.rule("CG-11")
def test_a_walk_outside_git_records_no_unread_directory(
    project_root: pathlib.Path,
    ask: Ask,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "plain"
    write_tree(root, TREE)
    nest_repository(root / "vendor" / "sub")

    lines = ask(root, "callers", "area")

    assert incomplete(lines) == []
    # The walk reads the nested repository's files like any others.
    assert any("inner_caller vendor/sub/inner.py" in line for line in lines)


@pytest.mark.rule("CG-11")
@pytest.mark.parametrize("change", ["deleted", "renamed"])
@pytest.mark.parametrize(
    ("path", "caller", "test"),
    [
        pytest.param("shapes.py", "report.py", "tests/test_shapes.py", id="python"),
        pytest.param("lib/common.sh", "bin/hello.sh", "tests/test_common.sh", id="bash"),
    ],
)
def test_impact_names_the_callers_and_tests_of_a_file_the_change_removed(
    repo: ThrowawayRepo, ask: Ask, change: str, path: str, caller: str, test: str
) -> None:
    sourcing = 'source "$(dirname "$0")/../lib/common.sh"\ngreet\n'
    write_tree(repo.tree, {"bin/hello.sh": sourcing, "tests/test_common.sh": sourcing})
    commit_all(repo)
    builder.refresh(PROJECT, repo.tree)
    if change == "deleted":
        repo.git("rm", "-q", path)
    else:
        repo.git(
            "mv",
            path,
            f"{path.removesuffix('.py').removesuffix('.sh')}_moved{pathlib.Path(path).suffix}",
        )
    builder.refresh(PROJECT, repo.tree)

    lines = ask(repo.tree, "impact")

    callers = lines[lines.index("callers (depth 2):") + 1 : lines.index("tests:")]
    tests = lines[lines.index("tests:") + 1 :]
    assert f"deleted: {path}" in lines
    assert any(caller in line for line in callers)
    assert any(test in line for line in tests)
