"""Tests of team/scripts/lib/defer_posture.sh: what a DEFER-LOW-BUGS campaign file does to the posture."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _resolve(tmp_path: pathlib.Path, root: pathlib.Path) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, "source scripts/lib/defer_posture.sh && resolve_defer_posture project-a", base_env=env)


def _posture(result: BashResult) -> dict[str, str]:
    """The resolved values by field, without the tier each came from."""
    assert result.returncode == 0, result.stderr
    fields = (line.partition("=") for line in result.stdout.splitlines())
    return {name: value.partition("|")[0] for name, _, value in fields}


def _campaign(folder: pathlib.Path, text: str) -> pathlib.Path:
    path = folder / "DEFER-LOW-BUGS"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.rule("HALT-14")
@pytest.mark.parametrize(
    ("armed_at", "until"),
    [(["project"], "v1.2.0"), (["root"], "v3.0.0"), (["project", "root"], "v1.2.0")],
    ids=["project", "root", "both"],
)
def test_a_campaign_defers_low_bugs_until_its_release_and_the_projects_own_comes_first(
    tmp_path, two_project_root, armed_at, until
):
    files = {}
    if "project" in armed_at:
        files["project"] = _campaign(two_project_root / "projects" / "project-a", "# mine\nuntil=v1.2.0\n")
    if "root" in armed_at:
        files["root"] = _campaign(two_project_root, "until=v3.0.0\n")

    posture = _posture(_resolve(tmp_path, two_project_root))

    assert posture["deferred_bugs"] == "true"
    assert posture["deferred_bug_level"] == "low"
    assert posture["until"] == until
    assert posture["campaign_file"] == str(files[armed_at[0]])


@pytest.mark.rule("HALT-14")
def test_a_campaign_defers_low_bugs_only_whatever_the_configuration_says(tmp_path, two_project_root):
    project = two_project_root / "projects" / "project-a"
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[release]\ndeferred_bugs = false\ndeferred_bug_level = high\n")
    _campaign(project, "until=v1.2.0\n")

    posture = _posture(_resolve(tmp_path, two_project_root))

    assert (posture["deferred_bugs"], posture["deferred_bug_level"]) == ("true", "low")


@pytest.mark.rule("HALT-14")
def test_another_projects_campaign_defers_nothing_here(tmp_path, two_project_root):
    _campaign(two_project_root / "projects" / "project-b", "until=v1.2.0\n")

    posture = _posture(_resolve(tmp_path, two_project_root))

    assert (posture["deferred_bugs"], posture["until"], posture["campaign_file"]) == ("false", "", "")


@pytest.mark.rule("HALT-14")
@pytest.mark.parametrize(
    "body",
    ["", "low bugs can wait\n", "until=\n", "until=v1.2\n", "until=next\n"],
    ids=["empty", "no-until-line", "until-blank", "until-partial", "until-a-word"],
)
def test_a_campaign_file_that_cannot_be_parsed_is_refused_by_name(tmp_path, two_project_root, body):
    # A good campaign at the root does not stand in for the broken file of the project.
    _campaign(two_project_root, "until=v3.0.0\n")
    broken = _campaign(two_project_root / "projects" / "project-a", body)

    result = _resolve(tmp_path, two_project_root)

    assert result.returncode != 0
    assert result.stdout == ""
    for part in ("error:", "message:", "remedy:", str(broken)):
        assert part in result.stderr
    assert broken.read_text(encoding="utf-8") == body


@pytest.mark.rule("DISC-07")
@pytest.mark.parametrize("key", ["deferred_max_count", "deferred_max_age_days"])
def test_a_bound_in_the_global_file_that_is_no_whole_number_is_refused_by_name(tmp_path, two_project_root, key):
    cfg = two_project_root / "kanban.cfg"
    cfg.write_text(f"[release]\n{key} = five\n", encoding="utf-8")

    result = _resolve(tmp_path, two_project_root)

    assert result.returncode != 0
    assert result.stdout == ""
    for part in ("error:", "message:", "remedy:", f"defer_posture.invalid_{key}", "five", str(cfg)):
        assert part in result.stderr
