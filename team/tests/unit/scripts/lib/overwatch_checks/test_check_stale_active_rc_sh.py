"""Tests of team/scripts/lib/overwatch-checks/check-stale-active-rc.sh: when an Active RC is reset."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.cm import close_marker
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_VERSION = "v1.1.0"
_TAG = f"ai_{_VERSION}"
_BRANCH = f"ai_rc/{_VERSION}"
_RELEASE_TASK = "CM-20260101-009-release-1-1-0"
_RC_FIELDS = ("Active RC", "RC Opened At", "RC Opened By Task")
_OPEN_RC = [_VERSION, "2026-01-01T00:00:00Z", "CM-20260101-001-open-rc-1-1-0"]


@pytest.fixture
def project(two_project_root, throwaway_repo) -> pathlib.Path:
    """A project whose release state still names an Active RC, over a repository with no tag for it."""
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\n", encoding="utf-8"
    )
    (folder / "release-state.md").write_text(
        "# Release State\n\n" + "\n".join(f"## {name}\n{value}\n" for name, value in zip(_RC_FIELDS, _OPEN_RC)),
        encoding="utf-8",
    )
    return folder


def _run_check(tmp_path: pathlib.Path, project: pathlib.Path) -> None:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-stale-active-rc.sh", base_env=env)
    assert result.returncode == 0, result.stderr


def _rc_fields(project: pathlib.Path) -> list[str]:
    text = (project / "release-state.md").read_text(encoding="utf-8")
    return [task_status.section_value(text, name).strip() for name in _RC_FIELDS]


def _entries(project: pathlib.Path) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=project.parents[1]), _PROJECT)


def _close_marker(project: pathlib.Path) -> pathlib.Path:
    marker = project / "release-state" / f"{_VERSION}.closing"
    marker.parent.mkdir()
    marker.write_text("{}\n", encoding="utf-8")
    return marker


def _release_task(tasks: pathlib.Path, state: str, name: str = _RELEASE_TASK) -> None:
    status = tasks / name / "status.md"
    status.parent.mkdir(parents=True)
    status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


@pytest.mark.rule("OVW-13")
@pytest.mark.parametrize("shipped", [True, False], ids=["tag-shipped", "no-tag"])
def test_an_active_rc_is_reset_only_after_its_tag_shipped(tmp_path, project, throwaway_repo, shipped):
    if shipped:
        throwaway_repo.git("tag", _TAG)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == (["none"] * 3 if shipped else _OPEN_RC)


@pytest.mark.rule("OVW-13")
def test_an_unmerged_rc_branch_and_its_active_rc_are_kept_although_the_tag_exists(tmp_path, project, throwaway_repo):
    throwaway_repo.git("tag", _TAG)
    throwaway_repo.git("checkout", "-q", "-b", _BRANCH)
    tip = throwaway_repo.commit("work.txt", "not merged\n")
    throwaway_repo.git("checkout", "-q", "ai_main")

    _run_check(tmp_path, project)

    assert throwaway_repo.git("rev-parse", _BRANCH) == tip
    assert _rc_fields(project) == _OPEN_RC


@pytest.mark.rule("OVW-13")
@pytest.mark.parametrize("state", ["BACKLOG", "WORKING", "BLOCKED"])
def test_an_rc_with_a_close_marker_is_left_alone_while_its_release_task_is_open(
    tmp_path, project, throwaway_repo, state
):
    throwaway_repo.git("tag", _TAG)
    _close_marker(project)
    _release_task(project / "tasks", state)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == _OPEN_RC
    assert _entries(project) == ()


@pytest.mark.rule("OVW-13")
@pytest.mark.parametrize("task", ["DONE", "WONT-DO", "archived", "absent"])
def test_an_rc_whose_release_task_is_no_longer_open_is_reset_with_one_inbox_entry_naming_its_close_marker(
    tmp_path, project, throwaway_repo, task
):
    throwaway_repo.git("tag", _TAG)
    marker = _close_marker(project)
    if task == "archived":
        _release_task(project.parents[1] / "archive" / _PROJECT / "tasks", "DONE")
    elif task != "absent":
        _release_task(project / "tasks", task)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == ["none"] * 3
    (entry,) = _entries(project)
    assert str(marker) in entry.question


@pytest.mark.rule("OVW-13")
def test_a_close_marker_met_again_on_the_next_sweep_gets_no_second_inbox_entry(tmp_path, project, throwaway_repo):
    throwaway_repo.git("tag", _TAG)
    _close_marker(project)
    before = (project / "release-state.md").read_text(encoding="utf-8")
    _run_check(tmp_path, project)
    (project / "release-state.md").write_text(before, encoding="utf-8")

    _run_check(tmp_path, project)

    assert _rc_fields(project) == ["none"] * 3
    assert len(_entries(project)) == 1


@pytest.mark.rule("OVW-13")
def test_an_open_release_task_of_another_version_does_not_hold_the_reset(tmp_path, project, throwaway_repo):
    throwaway_repo.git("tag", _TAG)
    _close_marker(project)
    _release_task(project / "tasks", "WORKING", name="CM-20260102-009-release-1-2-0")

    _run_check(tmp_path, project)

    assert _rc_fields(project) == ["none"] * 3
    assert len(_entries(project)) == 1


@pytest.mark.rule("OVW-13")
def test_a_reset_with_a_close_marker_gets_its_one_inbox_entry_although_main_moved_past_the_tag(
    tmp_path, project, throwaway_repo
):
    throwaway_repo.git("tag", _TAG)
    throwaway_repo.commit("later.txt", "after the release\n")
    marker = close_marker.marker_path(project, _VERSION)
    close_marker.write_marker(marker, project=_PROJECT, version=_VERSION, release_tag=_TAG)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == ["none"] * 3
    (entry,) = _entries(project)
    assert str(marker) in entry.question


_HAND_OPENED = "cm/open-rc.sh (manual)"


def _opened_by(project: pathlib.Path, opened_by: str) -> None:
    rs_file = project / "release-state.md"
    rs_file.write_text(rs_file.read_text(encoding="utf-8").replace(_OPEN_RC[2], opened_by), encoding="utf-8")


def _queue(project: pathlib.Path, task_ids: list[str], state: str = "DONE") -> None:
    """The cm queue holding *task_ids*, each a live task in *state*."""
    queues = project / "tasks" / "queues"
    queues.mkdir(parents=True, exist_ok=True)
    (queues / "cm_backlog.md").write_text(
        "# cm\n\n## Queue\n\n" + "".join(f"- [x] {task_id}\n" for task_id in task_ids), encoding="utf-8"
    )
    for task_id in task_ids:
        _release_task(project / "tasks", state, name=task_id)


def _waiting_requirement(project: pathlib.Path) -> None:
    requirements = project / "requirements"
    requirements.mkdir(exist_ok=True)
    (requirements / "v1.2.0-search.md").write_text("# Search\n\n## Status\nopen\n", encoding="utf-8")


def _commands(project: pathlib.Path, script: str, key: str, *rest: str) -> str:
    return " ".join([str(project.parents[1] / "scripts" / script), "--project", _PROJECT, "--key", key, *rest])


@pytest.mark.rule("OVW-22")
@pytest.mark.parametrize("task", ["WONT-DO", "DONE", "deleted"])
def test_an_rc_the_chain_opened_whose_release_task_is_finished_gets_one_inbox_entry_and_no_file_changed(
    tmp_path, project, task
):
    _queue(project, ["CM-20260101-001-open-rc-1-1-0"])
    if task != "deleted":
        _release_task(project / "tasks", task)
    _waiting_requirement(project)

    _run_check(tmp_path, project)
    _run_check(tmp_path, project)

    assert _rc_fields(project) == _OPEN_RC
    (entry,) = _entries(project)
    text = " ".join([entry.question, entry.meanwhile, entry.how_to_answer])
    assert (_commands(project, "reset.sh", _RELEASE_TASK) in entry.how_to_answer) == (task != "deleted")
    assert _commands(project, "cm/cancel-rc.sh", _VERSION, "--yes") in entry.how_to_answer
    assert str(project / "tasks" / _RELEASE_TASK) not in text
    assert (_RELEASE_TASK in text) == (task != "deleted")


@pytest.mark.rule("OVW-22")
@pytest.mark.parametrize("unfinished", ["release-backlog", "release-blocked", "queued-coder-task"])
def test_an_rc_with_an_unfinished_release_task_or_queued_task_gets_no_inbox_entry(tmp_path, project, unfinished):
    if unfinished == "queued-coder-task":
        _release_task(project / "tasks", "WONT-DO")
        _queue(project, ["CODER-20260101-002-fix"], state="BACKLOG")
    else:
        _release_task(project / "tasks", unfinished.removeprefix("release-").upper())
    _waiting_requirement(project)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == _OPEN_RC
    assert _entries(project) == ()


@pytest.mark.rule("OVW-22")
def test_an_rc_opened_by_hand_with_nothing_planned_gets_its_cancel_entry_as_before(tmp_path, project):
    _opened_by(project, _HAND_OPENED)
    _queue(project, ["CM-20260101-002-done"])
    _waiting_requirement(project)

    _run_check(tmp_path, project)

    assert _rc_fields(project) == [_VERSION, _OPEN_RC[1], _HAND_OPENED]
    (entry,) = _entries(project)
    assert "opened by hand" in entry.question
    assert _commands(project, "cm/cancel-rc.sh", _VERSION, "--yes") in entry.how_to_answer
    assert "reset.sh" not in entry.how_to_answer


def _python_starts(tmp_path: pathlib.Path, project: pathlib.Path, shims) -> int:
    python = shims.add("python3", passthrough=True)
    before = len(python.calls)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[shims.bin_dir],
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-stale-active-rc.sh", base_env=env)
    assert result.returncode == 0, result.stderr
    return len(python.calls) - before


@pytest.mark.rule("OVW-22")
def test_the_check_starts_no_python_process_per_queue_entry(tmp_path, project, recording_shims):
    _release_task(project / "tasks", "WONT-DO")
    _queue(project, [f"CODER-20260101-{number:04d}-done" for number in range(10)])
    with_ten = _python_starts(tmp_path, project, recording_shims)
    (inbox_file,) = project.glob("operator-inbox.md")
    inbox_file.unlink()

    _queue(project, [f"CODER-20260101-{number:04d}-done" for number in range(10, 2010)])
    with_two_thousand = _python_starts(tmp_path, project, recording_shims)

    assert with_two_thousand <= with_ten
    assert len(_entries(project)) == 1
