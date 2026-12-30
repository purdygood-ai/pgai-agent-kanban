"""pgai_agent_kanban/lib/queue_scan.py: which queue lines the wake's pending scan serves."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import queue_scan

#: The wake's pending rule: ``[ ]`` and ``[B]`` lines whose task is BACKLOG or has no usable state.
PENDING = [queue_scan.parse_scan_rule(" B=,BACKLOG")]


def _task(tasks: pathlib.Path, key: str, status: str | None = "# Status\n\n## State\nBACKLOG\n") -> None:
    """A task folder holding *status* as its status.md (no status.md when None)."""
    (tasks / key).mkdir(parents=True)
    if status is not None:
        (tasks / key / "status.md").write_text(status, encoding="utf-8")


def _queue(tmp_path: pathlib.Path, keys: list[str], marker: str = " ") -> pathlib.Path:
    queue = tmp_path / "coder_backlog.md"
    queue.write_text(
        "# coder\n\n## Queue\n\n" + "".join(f"- [{marker}] {key} — text\n" for key in keys), encoding="utf-8"
    )
    return queue


@pytest.mark.rule("TASK-06")
@pytest.mark.parametrize("missing", [1, 3])
def test_a_line_whose_task_has_no_folder_is_named_and_the_task_behind_it_is_served(tmp_path, capsys, missing):
    tasks = tmp_path / "tasks"
    gone = [f"CODER-20260101-00{n}-gone" for n in range(1, missing + 1)]
    _task(tasks, "CODER-20260101-009-next")
    queue = _queue(tmp_path, [*gone, "CODER-20260101-009-next"])

    served = queue_scan.scan_queue(queue, tasks, PENDING, limit=1)

    assert served == ["CODER-20260101-009-next"]
    err = capsys.readouterr().err
    assert all(key in err for key in gone)


@pytest.mark.rule("TASK-06")
@pytest.mark.parametrize(
    "status", [None, "", "# Status\n\n## State\n\n"], ids=["no-status", "empty-file", "empty-state"]
)
def test_a_task_folder_without_a_usable_state_is_still_served_so_the_wake_blocks_it(tmp_path, capsys, status):
    tasks = tmp_path / "tasks"
    _task(tasks, "CODER-20260101-001-damaged", status)
    _task(tasks, "CODER-20260101-002-next")
    queue = _queue(tmp_path, ["CODER-20260101-001-damaged", "CODER-20260101-002-next"])

    assert queue_scan.scan_queue(queue, tasks, PENDING, limit=1) == ["CODER-20260101-001-damaged"]
    assert capsys.readouterr().err == ""


@pytest.mark.rule("TASK-06")
def test_the_scan_tests_folders_only_for_open_lines(tmp_path, monkeypatch):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    closed = [f"CODER-20250101-{n:04d}-done" for n in range(1000, 3000)]
    open_keys = [f"CODER-20260101-{n:03d}-open" for n in range(1, 11)]
    for key in open_keys:
        _task(tasks, key, "# Status\n\n## State\nWAITING\n")
    queue = tmp_path / "coder_backlog.md"
    queue.write_text(
        "".join(f"- [x] {key}\n" for key in closed) + "".join(f"- [ ] {key}\n" for key in open_keys),
        encoding="utf-8",
    )
    probed: set[str] = set()
    real_stat = pathlib.Path.stat

    def recording_stat(self, *args, **kwargs):
        if tasks in self.parents:
            probed.add(self.relative_to(tasks).parts[0])
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "stat", recording_stat)

    assert queue_scan.scan_queue(queue, tasks, PENDING) == []
    assert probed == set(open_keys)


@pytest.mark.rule("BLOCK-01")
@pytest.mark.parametrize(
    ("state", "pending", "blocked"),
    [
        ("BLOCKED: waiting for a key", False, True),
        ("BLOCKED (needs the host name)", False, True),
        ("BLOCKED", False, True),
        ("BLOCKEDISH", True, False),
        ("BACKLOG (requeued)", True, False),
    ],
)
def test_a_block_with_a_remark_after_the_word_is_read_as_blocked(tmp_path, state, pending, blocked):
    tasks = tmp_path / "tasks"
    _task(tasks, "CODER-20260101-001-held", f"# Status\n\n## State\n{state}\n")
    queue = _queue(tmp_path, ["CODER-20260101-001-held"], marker="B")

    served = queue_scan.scan_queue(queue, tasks, PENDING) == ["CODER-20260101-001-held"]
    held = queue_scan.scan_queue(queue, tasks, [queue_scan.parse_scan_rule("B=BLOCKED")]) == [
        "CODER-20260101-001-held"
    ]

    assert (served, held) == (pending, blocked)
