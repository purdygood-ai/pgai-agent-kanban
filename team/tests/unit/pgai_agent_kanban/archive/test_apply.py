"""pgai_agent_kanban/archive/apply.py: what a deleted task takes into the archive and what a restore brings back."""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.archive.apply import RESULT_OK, archive_deleted_task, restore
from pgai_agent_kanban.archive.move import ArchiveMoveError
from pgai_agent_kanban.ops import write

pytestmark = pytest.mark.rule("CLEAN-15")

PROJECT = "project-a"
TASK = "WRITER-20260115-001-guide"
LINE = f"- [B] {TASK} — fix the [brackets] guide"

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


def _quiet(_line: str) -> None:
    """A log that keeps the narration out of the test output."""


@pytest.fixture
def task(two_project_root: pathlib.Path) -> pathlib.Path:
    """project-a's DONE writer task, its line in writer_backlog.md behind another task's."""
    folder = two_project_root / "projects" / PROJECT / "tasks" / TASK
    folder.mkdir()
    (folder / "status.md").write_text(f"# Status\n\n## Task\n{TASK}\n\n## State\nDONE\n", encoding="utf-8")
    with _live_queue(two_project_root).open("a", encoding="utf-8") as queue:
        queue.write(f"\n- [ ] WRITER-20260115-002-other — text\n{LINE}\n")
    return folder


def _live_queue(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / "tasks" / "queues" / "writer_backlog.md"


def _archive_queue(root: pathlib.Path) -> pathlib.Path:
    return root / "archive" / PROJECT / "tasks" / "queues" / "writer_backlog.md"


def _lines(queue: pathlib.Path, key: str) -> list[str]:
    return write.queue_entries(queue, key)


def test_a_deleted_tasks_line_goes_to_the_archive_marked_done_and_a_restore_brings_it_back(two_project_root, task):
    archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)

    assert _lines(_archive_queue(two_project_root), TASK) == [f"- [x] {TASK} — fix the [brackets] guide"]
    assert not task.exists()
    write.remove_marker(_live_queue(two_project_root), TASK)  # what delete_item does next

    result = restore(PROJECT, TASK, kanban_root=two_project_root, log=_quiet)

    assert result.status == RESULT_OK
    assert _lines(_live_queue(two_project_root), TASK) == [f"- [x] {TASK} — fix the [brackets] guide"]
    assert _lines(_archive_queue(two_project_root), TASK) == []


def test_a_task_id_deleted_twice_keeps_each_line_under_its_own_archive_name(two_project_root, task):
    first = two_project_root / "archive" / PROJECT / "tasks" / TASK
    first.mkdir(parents=True)
    (first / "status.md").write_text("## State\nDONE\n", encoding="utf-8")
    _archive_queue(two_project_root).parent.mkdir()
    _archive_queue(two_project_root).write_text(f"- [x] {TASK} — the first one\n", encoding="utf-8")

    archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)
    write.remove_marker(_live_queue(two_project_root), TASK)
    restore(PROJECT, f"{TASK}-2", kanban_root=two_project_root, log=_quiet)

    assert _lines(_live_queue(two_project_root), f"{TASK}-2") == [f"- [x] {TASK}-2 — fix the [brackets] guide"]
    assert _lines(_live_queue(two_project_root), TASK) == []
    assert _lines(_archive_queue(two_project_root), TASK) == [f"- [x] {TASK} — the first one"]


def test_a_line_an_earlier_failed_delete_left_in_the_archive_is_replaced_not_doubled(two_project_root, task):
    _archive_queue(two_project_root).parent.mkdir(parents=True)
    _archive_queue(two_project_root).write_text(f"- [ ] {TASK} — fix the [brackets] guide\n", encoding="utf-8")

    archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)

    assert _lines(_archive_queue(two_project_root), TASK) == [f"- [x] {TASK} — fix the [brackets] guide"]


def test_a_task_without_a_queue_line_is_archived_without_one(two_project_root, task):
    _live_queue(two_project_root).write_text("# writer\n\n## Queue\n\n", encoding="utf-8")

    archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)

    assert (two_project_root / "archive" / PROJECT / "tasks" / TASK / "status.md").is_file()
    assert not _archive_queue(two_project_root).exists()


@needs_file_permissions
def test_a_line_that_cannot_be_written_to_the_archive_moves_nothing(two_project_root, task):
    queues = _archive_queue(two_project_root).parent
    queues.mkdir(parents=True)
    queues.chmod(0o555)
    before = _live_queue(two_project_root).read_bytes()
    try:
        with pytest.raises(OSError):
            archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)
    finally:
        queues.chmod(0o755)

    assert (task / "status.md").is_file()
    assert _live_queue(two_project_root).read_bytes() == before
    assert not _archive_queue(two_project_root).exists()


@needs_file_permissions
def test_a_folder_that_cannot_be_moved_leaves_no_archived_line(two_project_root, task):
    archive_tasks = two_project_root / "archive" / PROJECT / "tasks"
    _archive_queue(two_project_root).parent.mkdir(parents=True)
    archive_tasks.chmod(0o555)
    try:
        with pytest.raises(ArchiveMoveError):
            archive_deleted_task(PROJECT, task, kanban_root=two_project_root, log=_quiet)
    finally:
        archive_tasks.chmod(0o755)

    assert (task / "status.md").is_file()
    assert _lines(_live_queue(two_project_root), TASK) == [LINE]
    assert _lines(_archive_queue(two_project_root), TASK) == []
