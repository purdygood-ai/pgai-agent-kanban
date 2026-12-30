"""Tests of team/scripts/close.sh and of the other verbs that end an item: wontdo.sh and delete.sh."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


@pytest.fixture
def board(tmp_path: pathlib.Path) -> ArchiveSandbox:
    """A registered project with empty queues."""
    sandbox = ArchiveSandbox(tmp_path)
    (sandbox.root / "projects.cfg").write_text(
        f"[project:{sandbox.project}]\npriority=1\nenabled=true\n", encoding="utf-8"
    )
    return sandbox


def _run(tmp_path: pathlib.Path, board: ArchiveSandbox, script: str, key: str, arguments: str = "") -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(board.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/{script} --project {board.project} --key {key} {arguments}", base_env=env)


def _add_task(board: ArchiveSandbox, state: str, number: int = 1, marker: str = " ") -> pathlib.Path:
    task = board.add_task(board.task_id("CODER", number), state)
    board.add_queue_line("coder", task.name, marker=marker)
    return task


def _section(path: pathlib.Path, heading: str) -> str:
    """The first line of the section *heading* of the file at *path*."""
    return path.read_text(encoding="utf-8").split(f"\n## {heading}\n", 1)[1].splitlines()[0]


def _queue_lines(board: ArchiveSandbox, agent: str) -> list[str]:
    lines = board.queue_file(agent).read_text(encoding="utf-8").split("## Queue\n", 1)[1].splitlines()
    return [line for line in lines if line]


def _contents(board: ArchiveSandbox) -> dict[str, bytes]:
    """Every file under the kanban root with its bytes."""
    files = (path for path in board.root.rglob("*") if path.is_file())
    return {path.relative_to(board.root).as_posix(): path.read_bytes() for path in files}


def _archived(board: ArchiveSandbox, task: pathlib.Path) -> pathlib.Path:
    return board.root / "archive" / board.project / "tasks" / task.name


@pytest.mark.rule("TASK-12")
@pytest.mark.parametrize(("arguments", "state"), [("", "DONE"), ("--state wont-do", "WONT-DO")])
def test_close_ends_a_task_as_done_or_retires_it(
    tmp_path: pathlib.Path, board: ArchiveSandbox, arguments: str, state: str
) -> None:
    task = _add_task(board, "BLOCKED", marker="B")

    result = _run(tmp_path, board, "close.sh", task.name, arguments)

    assert result.returncode == 0, result.stderr
    assert _section(task / "status.md", "State") == state
    assert _queue_lines(board, "coder") == [f"- [x] {task.name}"]


@pytest.mark.rule("TASK-12")
@pytest.mark.parametrize(
    ("arguments", "status"),
    [
        ("", "done"),
        ("--state wont-do", "wont-do"),
        ("--state duplicate --note 'duplicate of BUG-0002'", "duplicate"),
    ],
)
def test_close_gives_an_intake_item_the_closed_state_asked_for(
    tmp_path: pathlib.Path, board: ArchiveSandbox, arguments: str, status: str
) -> None:
    bug = board.add_bug(1, "open")
    survivor = board.add_bug(2, "open")
    board.add_queue_line("bug", bug.stem, marker=" ")

    result = _run(tmp_path, board, "close.sh", "BUG-0001", arguments)

    assert result.returncode == 0, result.stderr
    assert (_section(bug, "Status"), _section(survivor, "Status")) == (status, "open")
    assert _queue_lines(board, "bug") == [f"- [x] {bug.stem}"]
    if status == "duplicate":
        assert _section(bug, "Close Note") == "duplicate of BUG-0002"


@pytest.mark.rule("TASK-12")
def test_a_duplicate_that_names_no_survivor_is_refused_with_nothing_written(
    tmp_path: pathlib.Path, board: ArchiveSandbox
) -> None:
    bug = board.add_bug(1, "open")
    board.add_queue_line("bug", bug.stem, marker=" ")
    before = board.snapshot()

    for note in ("", "--note 'duplicate of BUG-0001'"):
        result = _run(tmp_path, board, "close.sh", "BUG-0001", f"--state duplicate {note}")

        assert result.returncode == 1, note
        assert "close.duplicate_pointer_missing" in result.stderr, note
        assert board.snapshot() == before, note


@pytest.mark.rule("TASK-12")
def test_a_second_close_of_a_done_task_changes_no_content(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    task = _add_task(board, "BACKLOG")
    first = _run(tmp_path, board, "close.sh", task.name)
    assert (first.returncode, _section(task / "status.md", "State")) == (0, "DONE"), first.stderr
    before = _contents(board)

    second = _run(tmp_path, board, "close.sh", task.name)

    assert second.returncode == 0, second.stderr
    assert _contents(board) == before


@pytest.mark.rule("TASK-12")
def test_a_second_close_of_a_done_task_writes_nothing(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    task = _add_task(board, "BACKLOG")
    first = _run(tmp_path, board, "close.sh", task.name)
    assert (first.returncode, _section(task / "status.md", "State")) == (0, "DONE"), first.stderr
    before = board.snapshot()

    second = _run(tmp_path, board, "close.sh", task.name)

    assert second.returncode == 0, second.stderr
    assert board.snapshot() == before


@pytest.mark.rule("TASK-12")
def test_a_second_wontdo_with_the_same_note_writes_nothing(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    task = _add_task(board, "BACKLOG")
    first = _run(tmp_path, board, "wontdo.sh", task.name, "--note 'not needed'")
    assert (first.returncode, _section(task / "status.md", "State")) == (0, "WONT-DO"), first.stderr
    before = board.snapshot()

    second = _run(tmp_path, board, "wontdo.sh", task.name, "--note 'not needed'")

    assert second.returncode == 0, second.stderr
    assert board.snapshot() == before


@pytest.mark.rule("TASK-12")
def test_a_second_close_still_writes_what_changed(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    task = _add_task(board, "DONE")
    status = task / "status.md"
    status.write_text(status.read_text(encoding="utf-8") + "\n## Needs Human\nyes\n", encoding="utf-8")

    result = _run(tmp_path, board, "close.sh", task.name, "--note 'closed after the release'")

    assert result.returncode == 0, result.stderr
    assert _section(status, "Needs Human") == "no"
    assert _section(status, "Close Note") == "closed after the release"
    assert (task / "logs" / "finalize.record").is_file()


@pytest.mark.rule("TASK-12")
def test_wontdo_retires_a_task_and_takes_no_other_state(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    task = _add_task(board, "BACKLOG")
    before = board.snapshot()

    asked_for_done = _run(tmp_path, board, "wontdo.sh", task.name, "--state DONE")

    assert asked_for_done.returncode != 0
    assert board.snapshot() == before

    plain = _run(tmp_path, board, "wontdo.sh", task.name)

    assert plain.returncode == 0, plain.stderr
    assert _section(task / "status.md", "State") == "WONT-DO"
    assert _queue_lines(board, "coder") == [f"- [x] {task.name}"]


@pytest.mark.rule("TASK-12")
@pytest.mark.parametrize(("script", "arguments"), [("close.sh", ""), ("wontdo.sh", ""), ("delete.sh", "--force")])
def test_an_ambiguous_or_unknown_key_is_refused_with_nothing_written(
    tmp_path: pathlib.Path, board: ArchiveSandbox, script: str, arguments: str
) -> None:
    for slug in ("one", "two"):
        task = board.add_task(board.task_id("CODER", 1, slug=slug), "BACKLOG")
        board.add_queue_line("coder", task.name, marker=" ")
    before = board.snapshot()

    ambiguous = _run(tmp_path, board, script, "CODER-20260301-001", arguments)
    unknown = _run(tmp_path, board, script, "CODER-20260301-009", arguments)

    assert (ambiguous.returncode, unknown.returncode) == (2, 3), ambiguous.stderr + unknown.stderr
    assert board.snapshot() == before


@pytest.mark.rule("TASK-12")
def test_delete_and_its_dry_run_both_refuse_an_item_that_is_not_closed(
    tmp_path: pathlib.Path, board: ArchiveSandbox
) -> None:
    keys = [_add_task(board, "BLOCKED", marker="B").name, board.add_bug(1, "open").stem]
    before = board.snapshot()

    for key in keys:
        for arguments in ("--dry-run", ""):
            result = _run(tmp_path, board, "delete.sh", key, arguments)

            assert result.returncode == 2, (key, arguments, result.stderr)
            assert board.snapshot() == before, (key, arguments)


@pytest.mark.rule("TASK-12")
def test_only_a_real_delete_archives_a_closed_task_or_removes_a_closed_intake_file(
    tmp_path: pathlib.Path, board: ArchiveSandbox
) -> None:
    tasks = [_add_task(board, state, number, "x") for number, state in enumerate(("DONE", "WONT-DO"), 1)]
    status_files = [(task / "status.md").read_bytes() for task in tasks]
    duplicate = board.add_bug(1, "duplicate")
    before = board.snapshot()

    dry_run = _run(tmp_path, board, "delete.sh", tasks[0].name, "--dry-run")

    assert dry_run.returncode == 0, dry_run.stderr
    assert board.snapshot() == before

    results = [_run(tmp_path, board, "delete.sh", key) for key in (tasks[0].name, tasks[1].name, duplicate.stem)]

    assert [result.returncode for result in results] == [0, 0, 0], [result.stderr for result in results]
    assert [item.exists() for item in (*tasks, duplicate)] == [False, False, False]
    assert [(_archived(board, task) / "status.md").read_bytes() for task in tasks] == status_files
    assert _queue_lines(board, "coder") == []


@pytest.mark.rule("TASK-12")
def test_a_forced_delete_retires_an_unfinished_task_into_the_archive_and_its_dry_run_changes_nothing(
    tmp_path: pathlib.Path, board: ArchiveSandbox
) -> None:
    task = _add_task(board, "BLOCKED", marker="B")
    before = board.snapshot()

    dry_run = _run(tmp_path, board, "delete.sh", task.name, "--force --dry-run")

    assert dry_run.returncode == 0, dry_run.stderr
    assert board.snapshot() == before

    result = _run(tmp_path, board, "delete.sh", task.name, "--force")

    assert result.returncode == 0, result.stderr
    assert not task.exists()
    assert _section(_archived(board, task) / "status.md", "State") == "WONT-DO"
    assert _queue_lines(board, "coder") == []


@pytest.mark.rule("TASK-12")
def test_a_dry_run_of_close_changes_nothing(tmp_path: pathlib.Path, board: ArchiveSandbox) -> None:
    keys = [_add_task(board, "BLOCKED", marker="B").name, board.add_bug(1, "open").stem]
    before = board.snapshot()

    for key in keys:
        result = _run(tmp_path, board, "close.sh", key, "--dry-run")

        assert result.returncode == 0, result.stderr
        assert board.snapshot() == before, key
