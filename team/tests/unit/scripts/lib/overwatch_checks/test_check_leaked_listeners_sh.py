"""Tests of team/scripts/lib/overwatch-checks/check-leaked-listeners.sh: which listener it stops."""

from __future__ import annotations

import pathlib
import signal
import subprocess
import sys

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"
_UNKNOWN_TASK = "CODER-20260101-002-elsewhere"
#: Listens on a loopback port the system picks, then answers each line it is sent.
_LISTENER = """
import socket, sys
server = socket.create_server(("127.0.0.1", 0))
print("listening", flush=True)
for line in sys.stdin:
    print(line, end="", flush=True)
"""


@pytest.fixture
def project(two_project_root) -> pathlib.Path:
    """A project with an empty bugs folder, on an install where a listener of any age is old enough."""
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "bugs").mkdir()
    _set_min_age(folder, 0)
    return folder


def _set_min_age(project: pathlib.Path, seconds: int) -> None:
    (project.parents[1] / "kanban.cfg").write_text(
        f"[overwatch]\nleaked_listener_min_age_seconds = {seconds}\n", encoding="utf-8"
    )


def _add_task(project: pathlib.Path, state: str) -> None:
    status = project / "tasks" / _TASK / "status.md"
    status.parent.mkdir()
    status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def _listen_in(process_holder, folder: pathlib.Path) -> subprocess.Popen:
    """A process that listens on a TCP port with *folder* as its working directory."""
    folder.mkdir(parents=True)
    listener = process_holder.start([sys.executable, "-c", _LISTENER], cwd=folder, stdout=subprocess.PIPE, text=True)
    assert listener.stdout.readline() == "listening\n"
    return listener


def _still_answers(listener: subprocess.Popen) -> bool:
    """Whether *listener* runs on: a signal sent earlier ends it before it can answer."""
    try:
        listener.stdin.write("ping\n")
        listener.stdin.flush()
    except BrokenPipeError:
        return False
    return listener.stdout.readline() == "ping\n"


def _run_check(tmp_path: pathlib.Path, project: pathlib.Path) -> str:
    """Run the check once; what it reported."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-leaked-listeners.sh", base_env=env)
    assert result.returncode == 0, result.stderr
    return result.stderr


@pytest.mark.rule("OVW-16")
def test_an_old_listener_of_a_task_that_is_not_working_is_stopped_and_files_no_bug(tmp_path, project, process_holder):
    _add_task(project, "DONE")
    listener = _listen_in(process_holder, tmp_path / "temp/projects" / _PROJECT / "worktrees" / _TASK)

    _run_check(tmp_path, project)

    assert listener.wait(timeout=5) == -signal.SIGTERM
    assert list((project / "bugs").iterdir()) == []


@pytest.mark.rule("OVW-16")
@pytest.mark.parametrize(
    ("folder", "state", "min_age"),
    [
        pytest.param(f"projects/{_PROJECT}/worktrees/{_TASK}", "WORKING", 0, id="worktree-of-a-working-task"),
        pytest.param(f"tests/{_TASK}/server", "WORKING", 0, id="test-server-of-a-working-task"),
        pytest.param(f"projects/{_PROJECT}/worktrees/{_TASK}", "DONE", 3600, id="younger-than-the-threshold"),
        pytest.param(f"projects/{_PROJECT}/worktrees/{_UNKNOWN_TASK}", "DONE", 0, id="task-without-a-folder"),
    ],
)
def test_any_other_listener_of_the_project_is_reported_and_left_alone(
    tmp_path, project, process_holder, folder, state, min_age
):
    _set_min_age(project, min_age)
    _add_task(project, state)
    listener = _listen_in(process_holder, tmp_path / "temp" / folder)

    report = _run_check(tmp_path, project)

    assert _still_answers(listener)
    assert f"pid={listener.pid} " in report
    assert list((project / "bugs").iterdir()) == []


@pytest.mark.rule("OVW-16")
@pytest.mark.parametrize("folder", ["elsewhere", "temp-of-another-tool"], ids=["elsewhere", "beside-the-temp-root"])
def test_a_listener_outside_the_temp_root_is_left_alone(tmp_path, project, process_holder, folder):
    _add_task(project, "DONE")
    listener = _listen_in(process_holder, tmp_path / folder / _TASK)

    _run_check(tmp_path, project)

    assert _still_answers(listener)


@pytest.mark.rule("OVW-16")
def test_the_listeners_of_an_unregistered_project_are_counted_in_the_report_and_left_alone(
    tmp_path, project, process_holder
):
    _add_task(project, "DONE")
    temp_root = tmp_path / "temp"
    unregistered = temp_root / "projects/unregistered"
    folders = (unregistered / "worktrees" / _UNKNOWN_TASK, unregistered / "server")
    listeners = [_listen_in(process_holder, folder) for folder in folders]

    report = _run_check(tmp_path, project)

    assert all(_still_answers(listener) for listener in listeners)
    counted = [line for line in report.splitlines() if str(temp_root) in line and "2" in line.split()]
    assert len(counted) == 1, report


@pytest.mark.rule("OVW-16")
def test_a_young_listener_is_left_alone_when_no_minimum_age_is_configured(tmp_path, project, process_holder):
    (project.parents[1] / "kanban.cfg").write_text("[overwatch]\n", encoding="utf-8")
    _add_task(project, "DONE")
    listener = _listen_in(process_holder, tmp_path / "temp/projects" / _PROJECT / "worktrees" / _TASK)

    report = _run_check(tmp_path, project)

    assert _still_answers(listener)
    assert f"pid={listener.pid} " in report


@pytest.mark.rule("OVW-16")
def test_a_listener_in_another_installs_folder_of_a_project_of_the_same_name_is_left_alone(
    tmp_path, project, process_holder
):
    _add_task(project, "DONE")
    listener = _listen_in(process_holder, tmp_path / f"temp/projects/{_PROJECT}@0badcafe/worktrees/{_TASK}")

    _run_check(tmp_path, project)

    assert _still_answers(listener)
