"""Tests of team/scripts/overwatch-attach-fix-rewrite.sh: its arguments, its exit status, and a refusal."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_BUG = "# BUG-0007\n\n## Status\nopen\n"


@pytest.fixture
def bug(two_project_root: pathlib.Path) -> pathlib.Path:
    path = two_project_root / "projects" / "project-a" / "bugs" / "BUG-0007-example.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(_BUG, encoding="utf-8")
    return path


def _attach(tmp_path: pathlib.Path, root: pathlib.Path, *refs: str) -> BashResult:
    argv = ["bash", "scripts/overwatch-attach-fix-rewrite.sh", "--project", "project-a", "--kanban-root", str(root)]
    argv += ["--bug-id", "BUG-0007", "--forbidden-approach", "Collect twice.", "--correct-direction", "Collect once."]
    argv += [word for ref in refs for word in ("--ground-truth-ref", ref)]
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)})
    return run_bash(tmp_path, shlex.join(argv), base_env=env)


@pytest.mark.rule("OVW-08")
def test_the_arguments_reach_the_bug_file(tmp_path, two_project_root, bug):
    result = _attach(tmp_path, two_project_root, "commit a1b2c3d", 'the line "collect $twice"')

    assert result.returncode == 0, result.stderr
    assert str(bug) in result.stdout
    added = bug.read_text(encoding="utf-8").removeprefix(_BUG)
    given = ("Collect twice.", "Collect once.", "commit a1b2c3d", 'the line "collect $twice"')
    assert [part for part in given if part not in added] == []


@pytest.mark.rule("OVW-08")
def test_a_refusal_exits_1_on_stderr_and_changes_nothing(tmp_path, two_project_root, bug):
    def tree() -> dict[pathlib.Path, bytes | None]:
        return {path: path.read_bytes() if path.is_file() else None for path in two_project_root.rglob("*")}

    before = tree()

    result = _attach(tmp_path, two_project_root)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr
    assert tree() == before
