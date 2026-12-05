"""
test_cleanup_skip_streak.py
===========================
Behavioral unit tests for pgai_agent_kanban.cleanup.skip_streak, the counter
of the temp purge's skipped install-wide sweeps in a row.

Locked contracts:

  1. Seven skips in a row write exactly one operator inbox entry, source
     ``temp-purge``; the eighth writes none.
  2. A swept outcome ends the streak, so seven further skips write one new
     entry.
  3. The entry goes to the project whose lock was held last: a project's
     chain, overwatch and wake-batch locks name it by file name; a
     kanban-wide lock names it through its provenance task= or op=; a lock
     that names no project leaves an earlier skip's project, else the first
     registered project.
  4. A failed inbox write is narrated, records no entry and is retried by the
     next skip; nothing is raised.
  5. The record lives in <kanban root>/logs/, outside the temp root, and an
     unreadable record starts the streak again.
  6. A dry ``swept`` with no streak writes nothing, and the CLI exits 0 for
     both outcomes.

The counter does not probe the lock it is given (the purge already did), so
these lock files carry provenance without a holder; the cleanup-run tests in
test_cleanup_per_project.py hold real flocks from a second process. Every
test builds its own kanban root under tmp_path.
"""

import datetime
import json
import pathlib

import pytest

from pgai_agent_kanban.cleanup import skip_streak
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox

_PROJECTS = ("alpha", "beta")


def _root(tmp_path: pathlib.Path, names=_PROJECTS) -> pathlib.Path:
    root = tmp_path / "kanban_root"
    for name in names:
        (root / "projects" / name / "tasks").mkdir(parents=True)
    (root / "locks").mkdir(parents=True)
    (root / "projects.cfg").write_text(
        "".join(f"[project:{name}]\npriority = {i}\n\n" for i, name in enumerate(names, start=1)), encoding="utf-8"
    )
    return root


def _lock(root: pathlib.Path, name: str, *, op: str = "wake-chain", task: str = "none") -> pathlib.Path:
    path = root / "locks" / name
    path.write_text(f"holder=coder\npid=4242\nop={op}\ntask={task}\n", encoding="utf-8")
    return path


def _open_entries(root: pathlib.Path, project: str) -> list[inbox.InboxEntry]:
    return [e for e in inbox.list_open(OpsContext(kanban_root=root), project) if e.source == skip_streak.INBOX_SOURCE]


def _skip(root: pathlib.Path, lock: pathlib.Path, times: int = 1, *, now=None) -> list[str]:
    notes: list[str] = []
    for _ in range(times):
        notes += skip_streak.record_skipped(root, lock, now=now)
    return notes


def test_seven_skips_write_one_entry_and_the_eighth_writes_none(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    lock = _lock(root, "repo-wake-beta.lock", op="wake-chain:beta")

    _skip(root, lock, 6)
    assert not _open_entries(root, "beta"), "an entry was written before the seventh skip"

    seventh = _skip(root, lock)
    entries = _open_entries(root, "beta")
    assert len(entries) == 1, entries
    assert any(entries[0].entry_id in note and "written to project beta" in note for note in seventh), seventh
    assert "7 cleanup runs in a row" in entries[0].question
    assert str(lock) in entries[0].question and "op=wake-chain:beta" in entries[0].question

    eighth = _skip(root, lock)
    assert len(_open_entries(root, "beta")) == 1, "the eighth skip wrote a second entry"
    assert any("8 in a row" in note and entries[0].entry_id in note for note in eighth), eighth
    assert not _open_entries(root, "alpha")


def test_a_swept_run_ends_the_streak_and_seven_more_skips_write_one_new_entry(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    lock = _lock(root, "repo-wake-alpha.lock", op="wake-chain:alpha")
    # Each streak starts on its own day, as on a real install; the entry's
    # question names the streak's first skip.
    first_day = datetime.datetime(2026, 1, 1, 4, 30, tzinfo=datetime.UTC)
    _skip(root, lock, 7, now=first_day)
    first = _open_entries(root, "alpha")
    assert len(first) == 1

    notes = skip_streak.record_swept(root)
    assert not skip_streak.streak_path(root).exists(), "a swept run left the streak record"
    assert any("skip streak of 7" in note for note in notes), notes

    later_day = first_day + datetime.timedelta(days=9)
    _skip(root, lock, 6, now=later_day)
    assert len(_open_entries(root, "alpha")) == 1, "the new streak wrote an entry before its seventh skip"
    _skip(root, lock, 2, now=later_day)
    entries = _open_entries(root, "alpha")
    assert len(entries) == 2, entries
    assert entries[1].entry_id != first[0].entry_id
    assert "since 2026-01-10T04:30:00+00:00" in entries[1].question, entries[1].question


@pytest.mark.parametrize(
    ("lock_name", "op", "task", "expected"),
    [
        ("repo-wake-beta.lock", "wake-chain:beta", "none", "beta"),
        ("overwatch-beta.lock", "overwatch", "none", "beta"),
        ("wake-batch-coder-beta.lock", "wake-batch:coder:beta", "none", "beta"),
        ("wake-batch-coder.lock", "wake-batch:coder", "CODER-20260101-001-beta-task", "beta"),
        ("some-kanban-wide.lock", "wake-chain:beta", "none", "beta"),
        ("some-kanban-wide.lock", "anything", "none", ""),
    ],
    ids=["chain-lock", "overwatch-lock", "wake-batch-lock", "provenance-task", "provenance-op", "names-no-project"],
)
def test_a_held_lock_resolves_to_the_project_it_belongs_to(
    tmp_path: pathlib.Path, lock_name: str, op: str, task: str, expected: str
) -> None:
    root = _root(tmp_path)
    (root / "projects" / "beta" / "tasks" / "CODER-20260101-001-beta-task").mkdir()
    lock = _lock(root, lock_name, op=op, task=task)
    assert skip_streak.lock_project(root, lock, list(_PROJECTS)) == expected


def test_a_lock_naming_no_project_keeps_the_streaks_last_resolved_project(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _skip(root, _lock(root, "repo-wake-beta.lock", op="wake-chain:beta"), 3)
    _skip(root, _lock(root, "some-kanban-wide.lock", op="other"), 4)
    assert len(_open_entries(root, "beta")) == 1
    assert not _open_entries(root, "alpha")


def test_a_streak_of_locks_naming_no_project_goes_to_the_first_registered_project(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _skip(root, _lock(root, "some-kanban-wide.lock", op="other"), 7)
    assert len(_open_entries(root, "alpha")) == 1
    assert not _open_entries(root, "beta")


def test_a_failed_inbox_write_is_narrated_and_the_next_skip_retries(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    lock = _lock(root, "repo-wake-beta.lock", op="wake-chain:beta")
    inbox_file = inbox.inbox_path(OpsContext(kanban_root=root), "beta")
    inbox_file.mkdir()  # a directory where the inbox file goes: the write fails

    notes = _skip(root, lock, 7)
    assert any(note.startswith("WARNING:") and "was not written" in note for note in notes), notes
    record = json.loads(skip_streak.streak_path(root).read_text(encoding="utf-8"))
    assert record["count"] == 7 and record["entry"] == "", record

    inbox_file.rmdir()
    _skip(root, lock)
    assert len(_open_entries(root, "beta")) == 1, "the skip after a failed write did not write the entry"


def test_the_record_lives_under_logs_and_an_unreadable_one_starts_again(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    path = skip_streak.streak_path(root)
    assert path == root / "logs" / "temp-purge-install-skip.streak"
    path.parent.mkdir(parents=True)
    path.write_text("not json\n", encoding="utf-8")

    when = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
    notes = skip_streak.record_skipped(root, _lock(root, "repo-wake-alpha.lock"), now=when)
    assert any("not a streak record" in note for note in notes), notes
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["count"] == 1 and record["since"] == "2026-01-02T03:04:05+00:00", record
    assert not skip_streak.streak_lock_path(root).exists(), "the streak lock was left behind"


def test_cli_records_both_outcomes_and_exits_zero(tmp_path: pathlib.Path, capsys) -> None:
    root = _root(tmp_path)
    assert skip_streak.main(["--kanban-root", str(root), "swept"]) == 0
    assert capsys.readouterr().out == "", "a swept run with no streak narrated something"
    assert not skip_streak.streak_path(root).exists()

    lock = _lock(root, "repo-wake-alpha.lock")
    assert skip_streak.main(["--kanban-root", str(root), "skipped", "--lock", str(lock)]) == 0
    assert "1 in a row" in capsys.readouterr().out
    assert skip_streak.main(["--kanban-root", str(root), "swept"]) == 0
    assert "skip streak of 1" in capsys.readouterr().out
    with pytest.raises(SystemExit) as refused:
        skip_streak.main(["--kanban-root", str(root), "skipped"])
    assert refused.value.code == 2
