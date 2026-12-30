"""Tests of team/scripts/undefer.sh: clearing a campaign, and clearing one that is not there."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _undefer(tmp_path: pathlib.Path, root: pathlib.Path, args: str = "--project project-a") -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/undefer.sh {args}", base_env=env)


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.rule("HALT-14")
def test_clearing_twice_removes_the_campaign_and_then_says_there_was_nothing_to_clear(tmp_path, two_project_root):
    never_armed = _files(two_project_root)
    campaign = two_project_root / "projects" / "project-a" / "DEFER-LOW-BUGS"
    campaign.write_text("until=v2.14.0\n", encoding="utf-8")

    first = _undefer(tmp_path, two_project_root)
    assert first.returncode == 0, first.stderr
    assert not campaign.exists()

    second = _undefer(tmp_path, two_project_root)
    assert second.returncode == 0, second.stderr
    assert "project-a" in second.stdout
    assert second.stdout != first.stdout
    assert _files(two_project_root) == never_armed


@pytest.mark.rule("HALT-14")
@pytest.mark.parametrize(
    ("args", "error"),
    [
        pytest.param("", "undefer.project_required", id="no-project"),
        pytest.param("--project project", "project_resolve.ambiguous", id="ambiguous-prefix"),
    ],
)
def test_a_call_that_names_no_single_project_is_refused_and_clears_no_campaign(tmp_path, two_project_root, args, error):
    campaigns = [two_project_root / "projects" / name / "DEFER-LOW-BUGS" for name in ("project-a", "project-b")]
    for campaign in campaigns:
        campaign.write_text("until=v2.14.0\n", encoding="utf-8")

    result = _undefer(tmp_path, two_project_root, args)

    assert result.returncode == 1
    for part in (error, "message:", "remedy:"):
        assert part in result.stderr
    assert [campaign.read_text(encoding="utf-8") for campaign in campaigns] == ["until=v2.14.0\n"] * 2


@pytest.mark.rule("HALT-14", "COMMON-11")
def test_with_several_projects_the_remedy_for_a_missing_project_is_help(tmp_path, two_project_root):
    result = _undefer(tmp_path, two_project_root, "")

    assert result.returncode == 1
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert ("project-a" in message, "project-b" in message) == (True, True)
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert shlex.split(remedy.removeprefix("remedy:")) == [str(two_project_root / "scripts" / "undefer.sh"), "--help"]
