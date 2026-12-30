"""Tests of team/scripts/lib/metrics_csv_writer.py."""

from __future__ import annotations

import csv
import fcntl
import os
import pathlib
import threading

import pytest

from scripts.lib.metrics_csv_writer import append_rc_row
from tests.fixtures.deadline_wait import wait_until

pytestmark = pytest.mark.rule("TOK-08")

#: The column list of docs/OPERATIONS.md, "Cumulative `history.csv`".
COLUMNS = [
    *("rc", "project", "workflow_type", "opened_at", "closed_at", "wall_time_minutes"),
    *("outcome", "tasks_total", "tasks_pm", "tasks_coder", "tasks_writer", "tasks_tester"),
    *("tasks_cm", "input_tokens", "output_tokens", "cache_read_tokens"),
    *("cache_write_tokens", "cache_hit_rate_pct", "bugs_filed_during", "operator_waivers"),
    "blocked_minutes",
]
HEADER = ",".join(COLUMNS) + "\n"


@pytest.fixture
def history(tmp_path: pathlib.Path) -> pathlib.Path:
    """The path of a history.csv that does not exist yet."""
    return tmp_path / "metrics" / "history.csv"


def rollup(rc: str, blocked_minutes: int | None = 12, coder_tasks: int = 3) -> dict:
    """The per-RC roll-up of one shipped release."""
    return {
        "rc": rc,
        "project": "demo",
        "workflow_type": "release",
        "opened_at": "2026-05-18T01:04:37Z",
        "closed_at": "2026-05-18T02:30:15Z",
        "wall_time_minutes": 86,
        "blocked_minutes": blocked_minutes,
        "outcome": "SHIPPED",
        "tasks": {
            "total": coder_tasks + 5,
            "by_agent": {"pm": 1, "coder": coder_tasks, "writer": 1, "tester": 1, "cm": 2},
        },
        "tokens": {"total": {"input": 100, "output": 20, "cache_read": 300, "cache_write": 40}},
        "bugs_filed_during_verification": ["BUG-0001", "BUG-0002"],
        "operator_interventions": [{"reason": "accepted"}],
    }


def rows(history: pathlib.Path) -> list[dict[str, str]]:
    """The rows of *history* as a reader keyed by its header sees them."""
    with history.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_first_close_writes_the_header_and_one_row(history: pathlib.Path):
    append_rc_row(history, rollup("v1.2.3"))
    assert history.read_text(encoding="utf-8").startswith(HEADER)
    values = ["v1.2.3", "demo", "release", "2026-05-18T01:04:37Z", "2026-05-18T02:30:15Z", "86", "SHIPPED"]
    values += ["8", "1", "3", "1", "1", "2", "100", "20", "300", "40", "75.0", "2", "1", "12"]
    assert rows(history) == [dict(zip(COLUMNS, values, strict=True))]


def test_a_later_close_adds_one_row_and_changes_nothing_before_it(history: pathlib.Path):
    append_rc_row(history, rollup("v1.2.3"))
    before = history.read_bytes()
    append_rc_row(history, rollup("v1.3.0"))
    after = history.read_bytes()
    assert after.startswith(before)
    assert after[len(before) :].count(b"\n") == 1
    assert [row["rc"] for row in rows(history)] == ["v1.2.3", "v1.3.0"]


@pytest.mark.parametrize(("blocked", "cell"), [(0, "0"), (None, "")], ids=["never-blocked", "no-usable-value"])
def test_blocked_minutes_tells_a_real_zero_from_no_value(history: pathlib.Path, blocked: int | None, cell: str):
    append_rc_row(history, rollup("v1.2.3", blocked_minutes=blocked))
    assert rows(history)[0]["blocked_minutes"] == cell


def test_a_header_that_lacks_the_newest_column_is_completed_in_place(history: pathlib.Path):
    old_row = "v1.0.0,demo,release,,,10,SHIPPED,1,0,1,0,0,0,5,6,7,8,58.3,0,0\n"
    newer_row = "v1.1.0,demo,release,,,10,SHIPPED,1,0,1,0,0,0,5,6,7,8,58.3,0,0,4\n"
    history.parent.mkdir()
    history.write_text(",".join(COLUMNS[:-1]) + "\n" + old_row + newer_row, encoding="utf-8")
    append_rc_row(history, rollup("v1.2.3"))
    assert history.read_text(encoding="utf-8").startswith(HEADER + old_row + newer_row)
    # The row written before the column existed has no value there, not a zero.
    blocked = {row["rc"]: row["blocked_minutes"] for row in rows(history)}
    assert blocked == {"v1.0.0": None, "v1.1.0": "4", "v1.2.3": "12"}


@pytest.mark.parametrize(
    "columns",
    [
        pytest.param(COLUMNS[:-1], id="short-header"),
        pytest.param(COLUMNS, id="full-header"),
    ],
)
def test_a_last_row_with_no_line_ending_stays_a_row_of_its_own(history: pathlib.Path, columns: list[str]):
    old_row = "v1.0.0,demo,release,,,10,SHIPPED,1,0,1,0,0,0,5,6,7,8,58.3,0,0"
    history.parent.mkdir()
    history.write_text(",".join(columns) + "\n" + old_row, encoding="utf-8")
    append_rc_row(history, rollup("v1.2.3"))
    assert old_row in history.read_text(encoding="utf-8").splitlines()
    assert [row["rc"] for row in rows(history)] == ["v1.0.0", "v1.2.3"]
    # A file that does end with a line break grows by exactly one line.
    lines = history.read_text(encoding="utf-8").count("\n")
    append_rc_row(history, rollup("v1.3.0"))
    assert history.read_text(encoding="utf-8").count("\n") == lines + 1
    assert history.read_text(encoding="utf-8").endswith("\n") and "\n\n" not in history.read_text(encoding="utf-8")


def test_releasing_a_shipped_version_again_adds_no_row(history: pathlib.Path):
    append_rc_row(history, rollup("v1.2.3"))
    append_rc_row(history, rollup("v1.3.0"))
    before = history.read_bytes()
    append_rc_row(history, rollup("v1.2.3", coder_tasks=9))
    assert history.read_bytes() == before


def someone_waits_for_the_lock_on(path: pathlib.Path) -> bool:
    """True when the kernel lists a blocked lock request on *path*."""
    inode = f":{path.stat().st_ino} "
    locks = pathlib.Path("/proc/locks").read_text(encoding="utf-8")
    return any("->" in line and inode in line for line in locks.splitlines())


@pytest.mark.parametrize(
    ("other_close", "waiting_rc", "expected"),
    [
        ("appends", "v1.3.0", ["v1.0.0", "v1.2.3", "v1.3.0"]),
        ("appends", "v1.2.3", ["v1.0.0", "v1.2.3"]),
        ("replaces the file", "v1.3.0", ["v1.0.0", "v1.2.3", "v1.3.0"]),
    ],
    ids=["another-release", "the-same-release", "the-header-was-completed-meanwhile"],
)
def test_a_close_waits_for_the_one_that_holds_the_file(
    tmp_path: pathlib.Path, history: pathlib.Path, other_close: str, waiting_rc: str, expected: list[str]
):
    append_rc_row(history, rollup("v1.0.0"))
    finished = tmp_path / "finished.csv"
    finished.write_bytes(history.read_bytes())
    append_rc_row(finished, rollup("v1.2.3"))
    waiting = threading.Thread(target=append_rc_row, args=(history, rollup(waiting_rc)), daemon=True)
    with history.open("ab") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        waiting.start()
        wait_until(lambda: someone_waits_for_the_lock_on(history), what="the second close to wait for the lock")
        assert [row["rc"] for row in rows(history)] == ["v1.0.0"]
        if other_close == "appends":
            held.write(finished.read_bytes().removeprefix(history.read_bytes()))
        else:
            os.replace(finished, history)
    waiting.join(timeout=5)
    assert not waiting.is_alive()
    assert history.read_text(encoding="utf-8").startswith(HEADER)
    assert [row["rc"] for row in rows(history)] == expected
