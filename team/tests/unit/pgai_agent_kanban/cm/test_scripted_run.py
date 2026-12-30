"""Tests of team/pgai_agent_kanban/cm/scripted_run.py: the version a scripted CM release is run and closed with."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.scripted_run import EXIT_REFUSED, load_task, main

PROJECT = "demo"
TASK_ID = "CM-20261201-004-release"


def _task(root: pathlib.Path, *, version: str = "", active_rc: str = "none", started: tuple[str, ...] = ()) -> None:
    """A release task of *version* (none when blank), Active RC *active_rc*, and a start line per *started* run."""
    project = root / "projects" / PROJECT
    task = project / "tasks" / TASK_ID
    (task / "logs").mkdir(parents=True)
    readme = f"# Task\n\n## Task ID\n{TASK_ID}\n\n## Role\nCM\n\n## Operation\nrelease\n"
    if version:
        readme += f"\n## Release Version\n{version}\n"
    (task / "README.md").write_text(readme, encoding="utf-8")
    (task / "status.md").write_text(f"# Status\n\n## Task\n{TASK_ID}\n\n## State\nWORKING\n", encoding="utf-8")
    (project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{active_rc}\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
        encoding="utf-8",
    )
    log = "2026-12-01T09:00:00+00:00 an agent's own note\n"
    for n, run in enumerate(started):
        log += f"2026-12-01T10:0{n}:00+00:00 scripted run started: release {run} for task {TASK_ID}\n"
    (task / "logs" / "progress.log").write_text(log, encoding="utf-8")


@pytest.mark.rule("REL-38")
@pytest.mark.parametrize(
    ("readme", "started", "expected"),
    [
        pytest.param("", ("v0.1.0",), "v0.1.0", id="no-readme-version"),
        pytest.param("", ("v0.1.0", "v0.2.0"), "v0.2.0", id="the-last-of-two-start-lines"),
        pytest.param("v0.1.0", ("v0.0.9",), "v0.1.0", id="the-readme-version-wins"),
    ],
)
def test_the_steps_after_a_run_take_the_version_of_its_start_line_once_active_rc_is_none(
    tmp_path, readme, started, expected
):
    _task(tmp_path, version=readme, started=started)

    task = load_task(tmp_path, PROJECT, TASK_ID, "release", after_run=True)

    assert task.version == expected


@pytest.mark.rule("REL-38")
@pytest.mark.parametrize("command", ["run", "commands"])
def test_a_run_with_no_version_in_the_readme_or_active_rc_is_refused_whatever_the_log_holds(
    tmp_path, capsys, command
):
    _task(tmp_path, started=("v0.1.0",))
    argv = [command, "--kanban-root", str(tmp_path), "--project", PROJECT, "--task-id", TASK_ID]
    argv += ["--operation", "release"]

    status = main(argv)

    assert status == EXIT_REFUSED
    assert "scripted_run.version_missing" in capsys.readouterr().err
    assert not (tmp_path / "projects" / PROJECT / "tasks" / TASK_ID / "logs" / "release.log").exists()


@pytest.mark.rule("REL-38")
def test_a_run_of_a_task_with_no_readme_version_takes_active_rc(tmp_path):
    _task(tmp_path, active_rc="v0.3.0", started=("v0.1.0",))

    assert load_task(tmp_path, PROJECT, TASK_ID, "release").version == "v0.3.0"
