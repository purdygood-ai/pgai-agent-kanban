"""Tests of team/scripts/overwatch-revert.sh: a firing's files put back as they were before it."""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.fixed_clock import FIXED_NOW
from tests.fixtures.repo_wake_lock import hold_lock, repo_lock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root
from tests.unit.shell_harness import BashResult, run_bash

_FIRING = "2026-01-15T12:00:00Z"
_EARLIER_FIRING = "2026-01-15T11:00:00Z"
_TASK = "PM-20260101-001-readme"


class FiredProject:
    """A project some OVERWATCH firings changed: its files, their backups and the action-log rows."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.path = root / "projects" / "project-a"

    def read(self, name: str) -> str:
        return (self.path / name).read_text(encoding="utf-8")

    def write(self, name: str, text: str) -> None:
        """Write a file as the firing left it: its time is the firing's, so nothing changed since."""
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (FIXED_NOW.timestamp(), FIXED_NOW.timestamp()))

    def back_up(self, name: str, text: str, firing: str = _FIRING) -> str:
        """The backup of *name* holding *text*, at the documented place, with its pre-firing time; its path."""
        backup = self.path / "overwatch" / "backups" / firing / "project-root" / name
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(text, encoding="utf-8")
        os.utime(backup, (FIXED_NOW.timestamp() - 7200, FIXED_NOW.timestamp() - 7200))
        return str(backup)

    def log(self, *backups: str, target: str = _TASK, separator: str = ",", reason: str = "an example repair") -> None:
        """One action-log row, listing every file the action backed up."""
        row = [_FIRING, "check-example", target, "auto-fix", separator.join(backups), reason]
        with (self.path / "overwatch" / "actions.log").open("a", encoding="utf-8") as log:
            log.write("\t".join(row) + "\n")


@pytest.fixture
def fired(two_project_root: pathlib.Path) -> FiredProject:
    return FiredProject(two_project_root)


def _env(tmp_path: pathlib.Path, root: pathlib.Path, **extra: str) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **extra,
        },
    )


def _revert(tmp_path: pathlib.Path, fired: FiredProject, firing: str = _FIRING) -> BashResult:
    script = f"bash scripts/overwatch-revert.sh --project project-a {firing}"
    return run_bash(tmp_path, script, base_env=_env(tmp_path, fired.root))


@pytest.mark.rule("OVW-05")
def test_a_file_two_actions_changed_ends_as_it_was_before_the_firing(tmp_path, fired):
    first = fired.back_up("tasks/one/status.md", "before\n", f"{_FIRING}/TASK-1")
    second = fired.back_up("tasks/one/status.md", "after the first action\n", f"{_FIRING}/TASK-2")
    fired.log(first)
    fired.log(second)
    fired.write("tasks/one/status.md", "after both actions\n")

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    assert fired.read("tasks/one/status.md") == "before\n"


@pytest.mark.rule("OVW-05")
def test_every_file_of_the_firing_is_restored_and_no_other_firings(tmp_path, fired):
    changed = ["tasks/one/status.md", "tasks/two/status.md", "release-state.md", "bugs/BUG-0001-removed.md"]
    backups = [fired.back_up(name, f"{name} before\n") for name in changed]
    fired.log(*backups[:2])
    fired.log(*backups[2:])
    for name in changed[:3]:
        fired.write(name, "after\n")
    (fired.path / "bugs").mkdir()
    fired.log(fired.back_up("tasks/three/status.md", "before\n", _EARLIER_FIRING))
    fired.write("tasks/three/status.md", "after the earlier firing\n")

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    assert {name: fired.read(name) for name in changed} == {name: f"{name} before\n" for name in changed}
    assert fired.read("tasks/three/status.md") == "after the earlier firing\n"


@pytest.mark.rule("OVW-05")
@pytest.mark.parametrize(
    ("folder", "row"),
    [
        pytest.param("root", {"target": ""}, id="row-with-an-empty-field"),
        pytest.param("root", {"separator": ", "}, id="space-after-the-comma"),
        pytest.param("k,root", {}, id="comma-in-the-kanban-root"),
    ],
)
def test_no_backup_a_row_lists_is_missed(tmp_path, folder, row):
    fired = FiredProject(build_two_project_root(tmp_path, folder))
    changed = ["tasks/one/status.md", "tasks/queues/pm_backlog.md"]
    fired.log(*[fired.back_up(name, "before\n") for name in changed], **row)
    for name in changed:
        fired.write(name, "after\n")

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    assert [fired.read(name) for name in changed] == ["before\n", "before\n"]


@pytest.mark.rule("OVW-05")
def test_reverting_the_firing_after_one_of_its_tasks_restores_the_rest(tmp_path, fired):
    for task in ("TASK-1", "TASK-2"):
        status = f"tasks/{task}/status.md"
        fired.log(fired.back_up(status, "before\n", f"{_FIRING}/{task}"), target=task)
        fired.write(status, "after\n")

    one = _revert(tmp_path, fired, f"{_FIRING}/TASK-1")
    after_one = [fired.read("tasks/TASK-1/status.md"), fired.read("tasks/TASK-2/status.md")]
    whole = _revert(tmp_path, fired)

    assert (one.returncode, whole.returncode) == (0, 0), one.stderr + whole.stderr
    assert after_one == ["before\n", "after\n"]
    assert [fired.read("tasks/TASK-1/status.md"), fired.read("tasks/TASK-2/status.md")] == ["before\n", "before\n"]


@pytest.mark.rule("OVW-05")
def test_reverting_a_readme_bundled_repair_restores_the_task_and_its_queue_line(tmp_path, fired):
    status, queue = f"tasks/{_TASK}/status.md", "tasks/queues/pm_backlog.md"
    (fired.path / "bugs").mkdir()
    fired.write(f"tasks/{_TASK}/README.md", f"# Task: {_TASK}\n\n## Role\nPM\n\n## Inputs\n- requirements/README.md\n")
    fired.write(
        status, "# Status\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n## Blockers\nnone\n\n## Needs Human\nno\n"
    )
    fired.write(queue, f"{fired.read(queue)}- [ ] {_TASK}\n")
    before = [fired.read(status), fired.read(queue)]
    script = """\
source scripts/lib/overwatch-checks/check-readme-bundled.sh
overwatch_check_readme_bundled
"""
    env = _env(
        tmp_path,
        fired.root,
        KANBAN_ROOT=str(fired.root),
        OVERWATCH_PROJECT="project-a",
        OVERWATCH_FIRING_TIMESTAMP=_FIRING,
    )
    repair = run_bash(tmp_path, script, base_env=env)
    repaired = [fired.read(status), fired.read(queue)]

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, repair.stderr + result.stderr
    assert "WONT-DO" in repaired[0]
    assert f"- [x] {_TASK}" in repaired[1]
    assert [fired.read(status), fired.read(queue)] == before


@pytest.mark.rule("OVW-05")
def test_a_file_outside_the_project_folder_is_restored_too(tmp_path, fired):
    outside = tmp_path / "outside" / "notes.md"
    outside.parent.mkdir()
    backup = fired.path / "overwatch" / "backups" / _FIRING / "absolute" / str(outside).lstrip("/")
    backup.parent.mkdir(parents=True)
    backup.write_text("before\n", encoding="utf-8")
    fired.log(str(backup))
    outside.write_text("after\n", encoding="utf-8")
    os.utime(outside, (FIXED_NOW.timestamp(), FIXED_NOW.timestamp()))

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    assert outside.read_text(encoding="utf-8") == "before\n"


@pytest.mark.rule("OVW-05")
def test_a_backup_stored_by_its_bare_name_goes_back_to_the_task_its_row_names(tmp_path, fired):
    for task in ("TASK-1", "TASK-2"):
        fired.write(f"tasks/{task}/status.md", f"{task} after\n")
        backup = fired.path / "overwatch" / "backups" / _FIRING / task / "status.md"
        backup.parent.mkdir(parents=True)
        backup.write_text(f"{task} before\n", encoding="utf-8")
        fired.log(str(backup), target=task)

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    after = [fired.read(f"tasks/{task}/status.md") for task in ("TASK-1", "TASK-2")]
    assert after == ["TASK-1 before\n", "TASK-2 before\n"]


@pytest.mark.rule("OVW-05")
def test_a_firing_whose_files_were_not_all_put_back_is_reported_and_can_be_reverted_again(tmp_path, fired):
    names = ["tasks/one/status.md", "release-state.md"]
    fired.log(*[fired.back_up(name, "before\n") for name in names])
    fired.write("release-state.md", "after\n")
    # A folder where the file belongs, holding one more, so that nothing can be copied there.
    in_the_way = fired.path / "tasks/one/status.md/status.md"
    in_the_way.mkdir(parents=True)

    first = _revert(tmp_path, fired)
    in_the_way.rmdir()
    in_the_way.parent.rmdir()
    second = _revert(tmp_path, fired)

    assert (first.returncode, second.returncode) == (2, 0), first.stdout + second.stderr
    assert [fired.read(name) for name in names] == ["before\n", "before\n"]


@pytest.mark.rule("OVW-05")
def test_a_revert_restores_nothing_while_another_process_holds_the_projects_repo_lock(tmp_path, fired, process_holder):
    fired.log(fired.back_up("tasks/one/status.md", "before\n"))
    fired.write("tasks/one/status.md", "after\n")
    hold_lock(process_holder, tmp_path, repo_lock(fired.root))

    result = _revert(tmp_path, fired)

    assert result.returncode == 2, result.stdout
    assert "overwatch_revert.repo_lock_busy" in result.stderr
    assert fired.read("tasks/one/status.md") == "after\n"


@pytest.mark.rule("OVW-05")
def test_a_file_written_since_the_firing_refuses_the_revert_and_nothing_is_restored(tmp_path, fired):
    names = ["tasks/one/status.md", "tasks/two/status.md"]
    fired.log(*[fired.back_up(name, "before\n") for name in names])
    for name in names:
        fired.write(name, "after\n")
    later = FIXED_NOW.timestamp() + 3600
    os.utime(fired.path / names[0], (later, later))

    result = _revert(tmp_path, fired)

    assert result.returncode == 2, result.stdout
    assert "overwatch_revert.changed_since_firing" in result.stderr
    assert str(fired.path / names[0]) in result.stderr
    assert [fired.read(name) for name in names] == ["after\n", "after\n"]


@pytest.mark.rule("OVW-05")
def test_the_inbox_loses_only_the_entry_the_firing_added(tmp_path, fired):
    def ask(source: str) -> str:
        return inbox.write_entry(
            OpsContext(kanban_root=fired.root),
            "project-a",
            source=source,
            question="Push it?",
            meanwhile="Waited.",
            how_to_answer="Say yes.",
            now=FIXED_NOW,
        ).entry_id

    earlier = ask("rc:v0.1.0")
    backup = fired.back_up("operator-inbox.md", fired.read("operator-inbox.md"))
    added = ask("rc:v0.2.0")
    fired.log(backup, reason=f"inbox entry {added} written")
    later = ask("rc:v0.3.0")

    result = _revert(tmp_path, fired)

    assert result.returncode == 0, result.stderr
    entries = inbox.list_open(OpsContext(kanban_root=fired.root), "project-a")
    assert [entry.entry_id for entry in entries] == [earlier, later]


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words", [pytest.param(f'--project "" {_FIRING}', id="empty"), pytest.param(f"{_FIRING} --project", id="last-word")]
)
def test_a_project_flag_without_a_value_is_refused_and_nothing_is_restored(tmp_path, fired, words):
    fired.log(fired.back_up("tasks/one/status.md", "before\n"))
    fired.write("tasks/one/status.md", "after\n")
    env = _env(tmp_path, fired.root, OVERWATCH_PROJECT="project-a", PGAI_PROJECT_NAME="project-a")

    result = run_bash(tmp_path, f"bash scripts/overwatch-revert.sh {words}", base_env=env)

    assert result.returncode == 1, result.stdout
    assert "overwatch-revert.sh: --project needs a value (see overwatch-revert.sh --help)" in result.stderr
    assert fired.read("tasks/one/status.md") == "after\n"
