"""Tests of team/scripts/archive.sh."""

from __future__ import annotations

import pathlib
import shlex
from collections.abc import Callable

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> ArchiveSandbox:
    """A project with v1.4.0 open and v1.3.0 released, with two done bugs, 1 and 9."""
    board = ArchiveSandbox(tmp_path, active_rc="v1.4.0", last_released="v1.3.0")
    (board.root / "projects.cfg").write_text(f"[project:{board.project}]\npriority=1\nenabled=true\n", encoding="utf-8")
    board.add_bug(1)
    board.add_bug(9)
    return board


def _run(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox, arguments: str = "--count 1", *, project: str | None = None
) -> BashResult:
    """Run archive.sh with *arguments* for *project* (default the sandbox's own; "" names none)."""
    project = sandbox.project if project is None else project
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    named = f"--project {project} " if project else ""
    return run_bash(tmp_path, f"bash scripts/archive.sh {named}{arguments}", base_env=env)


def _archived(sandbox: ArchiveSandbox, live: pathlib.Path) -> pathlib.Path:
    """Where the archive holds what was at *live*."""
    return sandbox.root / "archive" / sandbox.project / live.relative_to(sandbox.project_root)


def _relative(sandbox: ArchiveSandbox, path: pathlib.Path) -> str:
    return path.relative_to(sandbox.root).as_posix()


def _ledger(sandbox: ArchiveSandbox) -> list[list[str]]:
    """The ledger's rows as [category, id, from, to]."""
    path = sandbox.root / "archive" / sandbox.project / "ARCHIVE-LEDGER.tsv"
    return [line.split("\t")[2:] for line in path.read_text(encoding="utf-8").splitlines()]


def _file_contents(folder: pathlib.Path) -> list[bytes]:
    return sorted(path.read_bytes() for path in folder.rglob("*") if path.is_file())


@pytest.mark.rule("CLEAN-02")
def test_finished_items_beyond_the_newest_n_move_with_one_ledger_row_each(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox
) -> None:
    tasks = [sandbox.add_task(sandbox.task_id("CODER", n), "DONE", release_version="v1.3.0") for n in (1, 2, 3)]
    items = {
        "bugs": [sandbox.project_root / "bugs/BUG-0001-item-1.md", sandbox.add_bug(2, "wont-do")],
        "priority": [sandbox.add_priority(1), sandbox.add_priority(2, "wont-do")],
        "requirements": [sandbox.add_requirement("v1.1.0"), sandbox.add_requirement("v1.2.0", "shipped")],
        "tasks": tasks[:2],
    }
    newest = [
        sandbox.project_root / "bugs/BUG-0009-item-9.md",
        sandbox.add_priority(3),
        sandbox.add_requirement("v1.3.0"),
        tasks[2],
    ]
    ids = {
        "bugs": ["BUG-0001", "BUG-0002"],
        "priority": ["PRIORITY-0001", "PRIORITY-0002"],
        "requirements": ["v1.1.0-feature.md", "v1.2.0-feature.md"],
        "tasks": [task.name for task in tasks[:2]],
    }
    before = _file_contents(sandbox.root)

    result = _run(tmp_path, sandbox)

    assert result.returncode == 0, result.stderr
    assert [item.name for item in newest if not item.exists()] == []
    moved = [item for group in items.values() for item in group]
    assert [item.name for item in moved if item.exists() or not _archived(sandbox, item).exists()] == []
    assert sorted(_ledger(sandbox)) == sorted(
        [category, item_id, _relative(sandbox, item), _relative(sandbox, _archived(sandbox, item))]
        for category, group in items.items()
        for item_id, item in zip(ids[category], group, strict=True)
    )
    after = _file_contents(sandbox.root)
    assert [content for content in before if content not in after] == []


@pytest.mark.rule("CLEAN-02")
def test_the_newest_n_tasks_are_counted_per_role(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    pm = [sandbox.add_task(sandbox.task_id("PM", n), "DONE", release_version="v1.3.0") for n in (1, 2)]
    coder = [sandbox.add_task(sandbox.task_id("CODER", n), "DONE", release_version="v1.3.0") for n in (150, 151)]

    result = _run(tmp_path, sandbox)

    assert result.returncode == 0, result.stderr
    assert [task.exists() for task in (*pm, *coder)] == [False, True, False, True]


@pytest.mark.rule("CLEAN-02")
def test_queue_lines_and_training_logs_follow_their_item(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    old, newest = (sandbox.add_task(sandbox.task_id("CODER", n), "DONE", release_version="v1.3.0") for n in (1, 2))
    moved = {
        "coder": sandbox.add_queue_line("coder", old.name, description="an old task"),
        "bug": sandbox.add_queue_line("bug", "BUG-0001-item-1"),
    }
    stays = {
        "coder": sandbox.add_queue_line("coder", newest.name, description="the newest task"),
        "bug": sandbox.add_queue_line("bug", "BUG-0009-item-9"),
    }
    old_log = sandbox.add_training_log("coder", old.name)
    newest_log = sandbox.add_training_log("coder", newest.name)

    result = _run(tmp_path, sandbox)

    assert result.returncode == 0, result.stderr
    for agent in ("coder", "bug"):
        live = sandbox.queue_file(agent).read_text(encoding="utf-8").splitlines()
        archived = _archived(sandbox, sandbox.queue_file(agent)).read_text(encoding="utf-8").splitlines()
        assert (moved[agent] in live, stays[agent] in live) == (False, True)
        assert (moved[agent] in archived, stays[agent] in archived) == (True, False)
    assert (old_log.exists(), _archived(sandbox, old_log).exists(), newest_log.exists()) == (False, True, True)


def _unfinished_task(sandbox: ArchiveSandbox) -> pathlib.Path:
    sandbox.add_task(sandbox.task_id("CODER", 3), "DONE", release_version="v1.3.0")
    return sandbox.add_task(sandbox.task_id("CODER", 2), "WORKING", release_version="v1.3.0")


def _bug_without_a_status(sandbox: ArchiveSandbox) -> pathlib.Path:
    return sandbox.add_bug(2, None)


def _done_bug_that_is_not_utf_8(sandbox: ArchiveSandbox) -> pathlib.Path:
    bug = sandbox.add_bug(2, "done")
    bug.write_bytes(bug.read_bytes() + b"caf\xe9\n")
    return bug


def _done_task_of_the_active_rc(sandbox: ArchiveSandbox) -> pathlib.Path:
    sandbox.add_task(sandbox.task_id("CODER", 3), "DONE", release_version="v1.4.0")
    return sandbox.add_task(sandbox.task_id("CODER", 2), "DONE", release_version="v1.4.0")


def _task_when_the_active_rc_is_unreadable(sandbox: ArchiveSandbox) -> pathlib.Path:
    sandbox.add_task(sandbox.task_id("CODER", 3), "DONE", release_version="v1.3.0")
    sandbox.set_release_state(text="# Release State\n\n## Last Released\nv1.3.0\n")
    return sandbox.add_task(sandbox.task_id("CODER", 2), "DONE", release_version="v1.3.0")


def _prerequisite_of_a_waiting_task(sandbox: ArchiveSandbox) -> pathlib.Path:
    task = sandbox.add_task(sandbox.task_id("CODER", 2), "DONE", release_version="v1.3.0")
    sandbox.add_task(sandbox.task_id("CODER", 3), "WAITING", release_version="v1.3.0", prerequisites=[task.name])
    return task


def _bug_listed_in_an_open_bundle(sandbox: ArchiveSandbox) -> pathlib.Path:
    bug = sandbox.add_bug(2, "done")
    sandbox.add_requirement("v1.4.0", "running", slug="bugfix-bundle-1", bundled=[bug])
    return bug


def _shipped_bundle_with_a_carried_item(sandbox: ArchiveSandbox) -> pathlib.Path:
    sandbox.add_requirement("v1.3.0")
    carried = sandbox.add_bug(2, "running")
    return sandbox.add_requirement("v1.2.0", slug="bugfix-bundle-1", bundled=[carried])


@pytest.mark.rule("CLEAN-02")
@pytest.mark.parametrize(
    "held",
    [
        _unfinished_task,
        _bug_without_a_status,
        _done_bug_that_is_not_utf_8,
        _done_task_of_the_active_rc,
        _task_when_the_active_rc_is_unreadable,
        _prerequisite_of_a_waiting_task,
        _bug_listed_in_an_open_bundle,
        _shipped_bundle_with_a_carried_item,
    ],
)
def test_an_item_that_is_unfinished_unreadable_or_still_needed_stays_live(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox, held: Callable[[ArchiveSandbox], pathlib.Path]
) -> None:
    item = held(sandbox)

    result = _run(tmp_path, sandbox)

    assert result.returncode == 0, result.stderr
    assert [row[1] for row in _ledger(sandbox)] == ["BUG-0001"]
    assert (item.exists(), _archived(sandbox, item).exists()) == (True, False)


@pytest.mark.rule("CLEAN-02")
def test_a_link_to_a_folder_in_a_moved_task_is_kept_as_a_link(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    target = tmp_path / "shared"
    target.mkdir()
    (target / "file.txt").write_text("shared\n", encoding="utf-8")
    task = sandbox.add_task(sandbox.task_id("CODER", 1), "DONE", release_version="v1.3.0")
    sandbox.add_task(sandbox.task_id("CODER", 2), "DONE", release_version="v1.3.0")
    (task / "artifacts/shared").symlink_to(target)

    result = _run(tmp_path, sandbox)

    assert result.returncode == 0, result.stderr
    assert not task.exists()
    assert (_archived(sandbox, task) / "artifacts/shared").readlink() == target
    assert (target / "file.txt").read_text(encoding="utf-8") == "shared\n"


@pytest.mark.rule("CLEAN-02")
def test_a_second_run_moves_nothing(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    sandbox.add_queue_line("bug", "BUG-0001-item-1")
    first = _run(tmp_path, sandbox)
    folders = (sandbox.root / "projects", sandbox.root / "archive")
    before = [_file_contents(folder) for folder in folders]

    second = _run(tmp_path, sandbox)

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    assert [row[1] for row in _ledger(sandbox)] == ["BUG-0001"]
    assert [_file_contents(folder) for folder in folders] == before


@pytest.mark.rule("CLEAN-02")
def test_restore_puts_one_item_back_with_its_queue_lines(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    bug = sandbox.project_root / "bugs/BUG-0001-item-1.md"
    other = sandbox.add_bug(2)
    text = bug.read_text(encoding="utf-8")
    line = sandbox.add_queue_line("bug", bug.stem)
    archive_run = _run(tmp_path, sandbox)
    assert (archive_run.returncode, bug.exists(), other.exists()) == (0, False, False), archive_run.stderr

    result = _run(tmp_path, sandbox, "--restore BUG-0001")

    assert result.returncode == 0, result.stderr
    assert bug.read_text(encoding="utf-8") == text
    assert line in sandbox.queue_file("bug").read_text(encoding="utf-8").splitlines()
    assert (_archived(sandbox, bug).exists(), other.exists()) == (False, False)
    row = ["restore", "BUG-0001", _relative(sandbox, _archived(sandbox, bug)), _relative(sandbox, bug)]
    assert _ledger(sandbox)[-1] == row


@pytest.mark.rule("CLEAN-02")
def test_restore_is_refused_when_the_live_path_is_taken(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    archive_run = _run(tmp_path, sandbox)
    assert archive_run.returncode == 0, archive_run.stderr
    bug = sandbox.add_bug(1, "open")
    folders = (sandbox.root / "projects", sandbox.root / "archive")
    before = [_file_contents(folder) for folder in folders]

    result = _run(tmp_path, sandbox, "--restore BUG-0001")

    assert result.returncode == 1, result.stdout
    assert "archive.restore_live_exists" in result.stderr
    assert (bug.exists(), _archived(sandbox, bug).exists()) == (True, True)
    assert [_file_contents(folder) for folder in folders] == before


@pytest.mark.rule("CLEAN-02")
def test_a_dry_run_names_what_would_move_and_moves_nothing(tmp_path: pathlib.Path, sandbox: ArchiveSandbox) -> None:
    before = sandbox.snapshot()

    result = _run(tmp_path, sandbox, "--count 1 --dry-run")

    assert result.returncode == 0, result.stderr
    assert "BUG-0001" in result.stdout
    assert sandbox.snapshot() == before


@pytest.mark.rule("CLEAN-02")
def test_reconciling_moves_the_queue_lines_of_archived_items_and_no_item(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox
) -> None:
    archive_run = _run(tmp_path, sandbox)
    assert archive_run.returncode == 0, archive_run.stderr
    left_behind = sandbox.add_queue_line("bug", "BUG-0001-item-1")
    of_a_live_item = sandbox.add_queue_line("bug", "BUG-0009-item-9")
    rows = _ledger(sandbox)

    result = _run(tmp_path, sandbox, "--reconcile-queues")

    assert result.returncode == 0, result.stderr
    queue = sandbox.queue_file("bug")
    live = queue.read_text(encoding="utf-8").splitlines()
    assert (left_behind in live, of_a_live_item in live) == (False, True)
    assert left_behind in _archived(sandbox, queue).read_text(encoding="utf-8").splitlines()
    assert _ledger(sandbox) == rows


@pytest.mark.rule("CLEAN-02", "COMMON-11")
def test_a_refusal_for_a_missing_value_offers_a_dry_run_of_the_project_given_or_registered(
    tmp_path: pathlib.Path, sandbox: ArchiveSandbox
) -> None:
    with (sandbox.root / "projects.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[project:other]\npriority=2\nenabled=true\n")
    before = sandbox.snapshot()

    unnamed = _run(tmp_path, sandbox, "--count", project="")
    named = _run(tmp_path, sandbox, "--count", project="my-app")

    assert (unnamed.returncode, named.returncode) == (1, 1)
    assert "other" in unnamed.stderr
    remedies = [_remedy(result) for result in (unnamed, named)]
    assert [arguments for _script, *arguments in remedies] == [
        ["--project", sandbox.project, "--dry-run", "--count", "55"],
        ["--project", "my-app", "--dry-run", "--count", "55"],
    ]
    pasted = _run(tmp_path, sandbox, " ".join(remedies[0][1:]), project="")
    assert pasted.returncode == 0, pasted.stderr
    assert sandbox.snapshot() == before


def _remedy(result: BashResult) -> list[str]:
    """The words of the remedy line on stderr."""
    line = next(text for text in result.stderr.splitlines() if text.startswith("remedy:"))
    return shlex.split(line.removeprefix("remedy:"))
