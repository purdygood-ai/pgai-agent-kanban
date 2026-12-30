"""Tests of team/scripts/lib/cm/release_campaign_spend.sh: what a release does with a deferral campaign file."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.task_status import read_section
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("REL-16")

ROOT_CAMPAIGN = "until=v1.0.0\n"

# The step as a release runs it: strict mode, with more steps to come.
SPEND_STEP = """
set -euo pipefail
source scripts/lib/pp_run_ops.sh
source scripts/lib/cm/release_campaign_spend.sh
cm_release_spend_campaign_file project-a "$SHIPPED" "$PROJECT" "$PROJECT/release-state.md"
echo the-next-step-runs
"""


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of project-a, under a root that also holds a campaign file for every project."""
    (two_project_root / "DEFER-LOW-BUGS").write_text(ROOT_CAMPAIGN, encoding="utf-8")
    return two_project_root / "projects" / "project-a"


def _campaign(project: pathlib.Path, text: str) -> pathlib.Path:
    path = project / "DEFER-LOW-BUGS"
    path.write_text(text, encoding="utf-8")
    return path


def _ship(
    tmp_path: pathlib.Path, project: pathlib.Path, version: str, path_dirs: tuple[pathlib.Path, ...] = ()
) -> BashResult:
    root = str(project.parents[1])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": root,
            "PGAI_AGENT_KANBAN_ROOT_PATH": root,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT": str(project),
            "SHIPPED": version,
        },
    )
    return run_bash(tmp_path, SPEND_STEP, base_env=env)


def _assert_release_went_on(result: BashResult) -> None:
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "the-next-step-runs"


def _state(project: pathlib.Path) -> str:
    return (project / "release-state.md").read_text(encoding="utf-8")


@pytest.mark.rule("HALT-14")
@pytest.mark.parametrize("shipped", ["v1.10.0", "v2.3.1"], ids=["at-the-target", "jump-past-the-target"])
def test_a_release_at_or_past_the_target_spends_the_projects_campaign_only(tmp_path, project, shipped):
    campaign = _campaign(project, "until=v1.10.0\n")

    result = _ship(tmp_path, project, shipped)

    _assert_release_went_on(result)
    assert not campaign.exists()
    assert _state(project).count("## Campaign Spend Event") == 1
    event = read_section(_state(project), "Campaign Spend Event") or ""
    assert shipped in event and "v1.10.0" in event
    assert (project.parents[1] / "DEFER-LOW-BUGS").read_text(encoding="utf-8") == ROOT_CAMPAIGN


def test_a_project_with_no_campaign_of_its_own_leaves_the_root_campaign_and_records_nothing(tmp_path, project):
    before = _state(project)

    result = _ship(tmp_path, project, "v1.10.0")

    _assert_release_went_on(result)
    assert (project.parents[1] / "DEFER-LOW-BUGS").read_text(encoding="utf-8") == ROOT_CAMPAIGN
    assert _state(project) == before


def test_a_release_below_the_target_leaves_the_campaign_in_force(tmp_path, project):
    campaign = _campaign(project, "until=v1.10.0\n")
    before = _state(project)

    result = _ship(tmp_path, project, "v1.9.0")

    _assert_release_went_on(result)
    assert campaign.read_text(encoding="utf-8") == "until=v1.10.0\n"
    assert _state(project) == before


@pytest.mark.parametrize("problem", ["unparseable-file", "file-that-cannot-be-removed"])
def test_a_spend_problem_leaves_the_file_with_a_warning_and_the_release_goes_on(
    tmp_path, project, recording_shims, problem
):
    text = "until=soon\n" if problem == "unparseable-file" else "until=v1.10.0\n"
    campaign = _campaign(project, text)
    before = _state(project)
    if problem == "file-that-cannot-be-removed":
        recording_shims.add("rm", stderr="rm: cannot remove the file\n", exit_code=1)

    result = _ship(tmp_path, project, "v1.10.0", (recording_shims.bin_dir,))

    _assert_release_went_on(result)
    assert campaign.read_text(encoding="utf-8") == text
    assert str(campaign) in result.stderr
    assert _state(project) == before
