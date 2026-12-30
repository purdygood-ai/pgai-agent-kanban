"""Tests of pgai_agent_kanban/codegraph/repomap.py: the line budget of the repo map, and the one resolved for the pack.

Both commands are asked through the package's command line, called in this process: the lines counted are those printed.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.__main__ import main
from tests.fixtures.codegraph_checkout import write_tree

PROJECT = "project-a"
COMMANDS = {
    "map": ("map",),
    "pack": (
        "pack",
        "--file",
        "shapes.py",
        "--symbol",
        "report",
        "--symbol",
        "no_such_name",
    ),
}

TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n\n\ndef volume(w, h, d):\n    return area(w, h) * d\n",
    "report.py": "from shapes import area\n\n\ndef report():\n    return area(1, 2)\n",
    "tests/test_shapes.py": "from shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
}


@pytest.fixture
def ask(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch,
    capsys: pytest.CaptureFixture[str],
):
    """Build the graph of TREE and any *extra* files, then answer each command line with its printed output."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.delenv("PGAI_TASK_ID", raising=False)
    checkout = tmp_path / "checkout"

    def build(extra: dict[str, str] | None = None):
        write_tree(checkout, TREE | (extra or {}))
        assert builder.cold_build(PROJECT, checkout, kanban_root=two_project_root).built

        def run(*words: str) -> str:
            capsys.readouterr()
            assert main(["--project", PROJECT, "--root", str(checkout), *words]) == 0
            return capsys.readouterr().out

        return run

    return build


@pytest.mark.rule("CG-08")
@pytest.mark.parametrize("command", COMMANDS)
def test_the_map_and_the_pack_never_print_more_lines_than_their_budget_the_coverage_line_last(
    ask, command: str
) -> None:
    run = ask()
    whole = run(*COMMANDS[command]).splitlines()

    answers = {
        budget: run(*COMMANDS[command], "--budget-lines", str(budget)).splitlines() for budget in range(1, len(whole))
    }

    assert len(whole) > 5
    wrong = {
        budget: lines
        for budget, lines in answers.items()
        if len(lines) > budget or not lines[-1].startswith("coverage: ")
    }
    assert wrong == {}


@pytest.mark.rule("CG-08")
def test_a_line_break_in_a_file_name_does_not_put_the_map_or_the_pack_over_the_budget(
    ask,
) -> None:
    run = ask({"broken\nname.py": "def odd():\n    return 1\n\n\ndef user():\n    return odd()\n"})

    printed = {
        words[0]: run(*words, "--budget-lines", "5").splitlines() for words in [("map",), ("pack", "--symbol", "odd")]
    }

    assert {command: lines for command, lines in printed.items() if len(lines) > 5} == {}
    assert [lines[-1].startswith("coverage: ") for lines in printed.values()] == [True, True]
    assert all(any("broken\\nname.py:" in line for line in lines) for lines in printed.values())
    # The JSON answer carries the file's real name.
    assert "broken\nname.py" in {entry["file"] for entry in json.loads(run("map", "--json"))["entries"]}


@pytest.mark.rule("CG-08")
def test_a_file_name_with_a_space_or_a_letter_outside_ascii_is_printed_as_it_is(ask) -> None:
    run = ask({"my file.py": "def spaced():\n    return 1\n", "café.py": "def accented():\n    return 2\n"})

    printed = run("map") + run("pack", "--symbol", "spaced", "--symbol", "accented")

    assert "my file.py:1" in printed and "café.py:1" in printed


@pytest.mark.rule("CG-08")
@pytest.mark.parametrize(("command", "default"), [("map", 200), ("pack", 150)])
def test_a_configured_budget_of_0_leaves_the_command_answering_with_the_default(
    ask, two_project_root: pathlib.Path, command: str, default: int
) -> None:
    run = ask()
    unset = run(*COMMANDS[command])
    with (two_project_root / "projects" / PROJECT / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[codegraph]\n{command}_budget_lines = 0\n")

    assert run(*COMMANDS[command]) == unset
    answer = json.loads(run(*COMMANDS[command], "--json"))
    assert answer["budget"]["lines"] == default
    assert answer["entries"]
