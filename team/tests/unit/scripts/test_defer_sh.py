"""Tests of team/scripts/defer.sh: the campaign file it arms, and what it refuses before it writes."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("HALT-14")

ARMED = "# low bugs wait, agreed with the team\nuntil=v2.14.0\n"


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of project-a, whose campaign runs until v2.14.0; project-b has none."""
    path = two_project_root / "projects" / "project-a"
    (path / "DEFER-LOW-BUGS").write_text(ARMED, encoding="utf-8")
    return path


def _defer(tmp_path: pathlib.Path, root: pathlib.Path, *args: str) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/defer.sh {shlex.join(args)}", base_env=env)


def _files(root: pathlib.Path) -> dict[str, bytes]:
    """Every file under *root* with its bytes, without the record of the latest refusal."""
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.name != "refusal-ledger.md"
    }


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--until", "v2.15.0"], "defer.project_required"),
        (["--project", "project", "--until", "v2.15.0"], "project_resolve.ambiguous"),
        (["--project", "project-a"], "defer.until_required"),
        (["--project", "project-a", "--until", ""], "defer.until_required"),
        (["--project", "project-a", "--until", "v2.15"], "defer.until_malformed"),
        (["--project", "project-b", "--until", "next"], "defer.until_malformed"),
    ],
    ids=["no-project", "ambiguous-prefix", "no-until", "empty-until", "partial-until", "until-a-word"],
)
def test_a_refused_arm_writes_nothing(tmp_path, project, args, error):
    root = project.parents[1]
    before = _files(root)

    result = _defer(tmp_path, root, *args)

    assert result.returncode == 1
    assert result.stdout == ""
    for part in (error, "message:", "remedy:"):
        assert part in result.stderr
    assert _files(root) == before


@pytest.mark.parametrize("until", ["v2.14.0", "2.14.0"])
def test_arming_the_same_target_again_keeps_the_file(tmp_path, project, until):
    campaign = project / "DEFER-LOW-BUGS"
    before = campaign.stat()

    result = _defer(tmp_path, project.parents[1], "--project", "project-a", "--until", until)

    assert result.returncode == 0, result.stderr
    assert campaign.read_text(encoding="utf-8") == ARMED
    after = campaign.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_arming_another_target_leaves_one_campaign_that_runs_until_it(tmp_path, project):
    result = _defer(tmp_path, project.parents[1], "--project", "project-a", "--until", "v2.15.0")

    assert result.returncode == 0, result.stderr
    assert [path.name for path in project.iterdir() if "DEFER-LOW-BUGS" in path.name] == ["DEFER-LOW-BUGS"]
    lines = (project / "DEFER-LOW-BUGS").read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith("until=")] == ["until=v2.15.0"]


@pytest.mark.rule("HALT-14", "COMMON-11")
def test_with_several_projects_the_remedy_for_a_missing_project_is_help(tmp_path, project):
    root = project.parents[1]

    result = _defer(tmp_path, root, "--until", "v2.15.0")

    assert result.returncode == 1
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert ("project-a" in message, "project-b" in message) == (True, True)
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert shlex.split(remedy.removeprefix("remedy:")) == [str(root / "scripts" / "defer.sh"), "--help"]
