"""Tests of scripts/list-stale-requirements.sh: its arguments, exit status and output channel."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pathlib
import re
import shlex

import pytest

from tests.fixtures.discovery_lane import lane  # noqa: F401 -- the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("INTAKE-07")


def _list_stale(tmp_path: pathlib.Path, *arguments: str) -> BashResult:
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")})
    return run_bash(tmp_path, shlex.join(["bash", "scripts/list-stale-requirements.sh", *arguments]), base_env=env)


def test_the_stale_files_of_the_named_project_are_listed_on_stdout(tmp_path, lane):
    lane.requirement("v0.1.0-ours.md")
    neighbor = lane.root / "projects/project-a"
    (neighbor / "requirements").mkdir()
    (neighbor / "requirements/v0.1.0-theirs.md").write_text("# Requirements\n\n## Status\nopen\n", encoding="utf-8")
    (neighbor / "release-state.md").write_text("## Active RC\nnone\n\n## Last Released\nv0.1.1\n", encoding="utf-8")

    result = _list_stale(tmp_path, "--kanban-root", str(lane.root), "--project", "demo", "--no-color")

    assert result.returncode == 0, result.stderr
    assert re.findall(r"^(project|file|target|live): +(\S+)$", result.stdout, re.M) == [
        ("project", "demo"),
        ("file", "v0.1.0-ours.md"),
        ("target", "v0.1.0"),
        ("live", "v0.1.1"),
    ]


@pytest.mark.parametrize(
    ("arguments", "status", "named"),
    [(["--no-such-flag"], 1, "--no-such-flag"), (["--kanban-root", "/no/such/root"], 2, "/no/such/root")],
    ids=["unknown option", "missing kanban root"],
)
def test_a_refused_call_names_the_value_on_stderr_only(tmp_path, arguments, status, named):
    result = _list_stale(tmp_path, *(["--kanban-root", str(tmp_path)] if status == 1 else []), *arguments)

    assert result.returncode == status
    assert named in result.stderr
    assert result.stdout == ""
