"""Tests of team/scripts/lib/overwatch-checks/check-block-triage.sh: what the on-BLOCK nudge starts."""

from __future__ import annotations

import fcntl
import pathlib
import shutil

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"


@pytest.fixture
def project(two_project_root) -> pathlib.Path:
    """A project with one task a wake has just blocked."""
    folder = add_registered_project(two_project_root, _PROJECT)
    task = folder / "tasks" / _TASK
    task.mkdir()
    (task / "README.md").write_text(f"# Task: {_TASK}\n\n## Role\nCODER\n", encoding="utf-8")
    (task / "status.md").write_text(
        "# Status\n\n## State\nBLOCKED\n\n## Summary\nStopped.\n\n## Blockers\nnone\n\n## Needs Human\nno\n",
        encoding="utf-8",
    )
    with (folder / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [B] {_TASK}\n")
    return folder


def _run_check(tmp_path: pathlib.Path, project: pathlib.Path, *, decision_wake: bool = True) -> None:
    """Run the check once, as the sweep the nudge starts runs it, or as the overwatch wake does."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "OVERWATCH_DECISION_WAKE": "1" if decision_wake else "",
            "OVERWATCH_FIRING_TIMESTAMP": "2026-01-15T12:00:00Z",
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-block-triage.sh", base_env=env)
    assert result.returncode == 0, result.stderr


def _is_held(lock: pathlib.Path) -> bool:
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _records(project: pathlib.Path) -> list[str]:
    """The task's status and queue files and the release state the decisions are written to."""
    files = (f"tasks/{_TASK}/status.md", "tasks/queues/coder_backlog.md", "release-state.md")
    return [(project / name).read_text(encoding="utf-8") for name in files]


@pytest.mark.rule("OVW-06")
def test_a_fresh_block_is_decided_once_the_repo_lock_is_free(tmp_path, project):
    _run_check(tmp_path, project)

    release_state = _records(project)[-1]
    assert release_state.count("## OVERWATCH Decision") == 1
    assert _TASK in release_state


@pytest.mark.rule("OVW-04")
def test_a_block_is_left_as_the_wake_wrote_it_while_a_chain_holds_the_repo_lock(tmp_path, project, process_holder):
    lock = project.parents[1] / "locks" / f"repo-wake-{_PROJECT}.lock"
    lock.touch()
    process_holder.start(["flock", str(lock), "cat"])
    wait_until(lambda: _is_held(lock), what="the repo lock to be taken")
    before = _records(project)

    _run_check(tmp_path, project)

    assert _records(project) == before


_OTHER_TASK = "CODER-20260101-002-another"
_QUEUE = "tasks/queues/coder_backlog.md"
_BLOCK_RECORD = """
## Zero Progress
3

## Block Record
reason_code: zero_progress
owner_role: CODER
attempts: 0
first_blocked_at: 2026-01-01T12:00:00+00:00
last_blocked_at: 2026-01-01T12:00:00+00:00
cooldown_until: none
evidence: none
resume: fresh
requeues: 0
requeue_reasons: none
"""


@pytest.fixture
def recorded_blocks(project) -> pathlib.Path:
    """The project with two blocked tasks whose Block Records triage requeues."""
    first, second = (project / "tasks" / task for task in (_TASK, _OTHER_TASK))
    shutil.copytree(first, second)
    (second / "README.md").write_text(f"# Task: {_OTHER_TASK}\n\n## Role\nCODER\n", encoding="utf-8")
    with (project / _QUEUE).open("a", encoding="utf-8") as queue:
        queue.write(f"- [B] {_OTHER_TASK}\n")
    for task in (first, second):
        with (task / "status.md").open("a", encoding="utf-8") as status:
            status.write(_BLOCK_RECORD)
    return project


@pytest.mark.rule("OVW-04")
def test_each_requeue_backs_up_the_status_and_queue_file_as_they_were_before_it(tmp_path, recorded_blocks):
    tasks = (_TASK, _OTHER_TASK)
    statuses = [(recorded_blocks / "tasks" / task / "status.md").read_text(encoding="utf-8") for task in tasks]
    queue = (recorded_blocks / _QUEUE).read_text(encoding="utf-8")

    _run_check(tmp_path, recorded_blocks, decision_wake=False)

    rows = [
        row.split("\t")
        for row in (recorded_blocks / "overwatch/actions.log").read_text(encoding="utf-8").splitlines()
        if "\tblock-triage:zero_progress:" in row
    ]
    assert [row[2] for row in rows] == list(tasks)
    backups = [[pathlib.Path(path).read_text(encoding="utf-8") for path in row[4].split(",")] for row in rows]
    after_the_first = queue.replace(f"- [B] {_TASK}\n", f"- [ ] {_TASK}\n")
    assert backups == [[statuses[0], queue], [statuses[1], after_the_first]]
    assert (recorded_blocks / _QUEUE).read_text(encoding="utf-8") == after_the_first.replace("- [B] ", "- [ ] ")


@pytest.mark.rule("OVW-04")
def test_a_repo_lock_held_by_a_chain_ends_the_triage_of_every_recorded_block(tmp_path, recorded_blocks, process_holder):
    lock = recorded_blocks.parents[1] / "locks" / f"repo-wake-{_PROJECT}.lock"
    lock.touch()
    process_holder.start(["flock", str(lock), "cat"])
    wait_until(lambda: _is_held(lock), what="the repo lock to be taken")
    files = [
        recorded_blocks / _QUEUE,
        *(recorded_blocks / "tasks" / task / "status.md" for task in (_TASK, _OTHER_TASK)),
    ]
    before = [path.read_bytes() for path in files]

    _run_check(tmp_path, recorded_blocks, decision_wake=False)

    assert [path.read_bytes() for path in files] == before
    refused = (recorded_blocks / "overwatch/actions.log").read_text(encoding="utf-8").count("\tblock-triage-refused\t")
    assert refused == 1


def _posture_entries(project: pathlib.Path) -> int:
    """How many inbox entries ask for the project's ship posture."""
    inbox = project / "operator-inbox.md"
    return inbox.read_text(encoding="utf-8").count("config:ship_posture") if inbox.exists() else 0


@pytest.mark.rule("SHIP-08")
def test_the_sweep_files_one_question_for_a_project_with_no_ship_posture(tmp_path, project):
    _run_check(tmp_path, project)
    _run_check(tmp_path, project)
    _run_check(tmp_path, project, decision_wake=False)

    assert _posture_entries(project) == 1


@pytest.mark.rule("SHIP-08")
def test_a_dry_run_files_no_question_for_a_project_with_no_ship_posture(tmp_path, project):
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "OVERWATCH_DECISION_WAKE": "1",
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-block-triage.sh --dry-run", base_env=env)

    assert result.returncode == 0, result.stderr
    assert "ship_posture" in result.stderr
    assert not (project / "operator-inbox.md").exists()


@pytest.mark.rule("SHIP-08")
def test_a_project_with_a_ship_posture_gets_no_question(tmp_path, project):
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[release]\nship_posture = matrix\n")

    _run_check(tmp_path, project)

    assert _posture_entries(project) == 0
