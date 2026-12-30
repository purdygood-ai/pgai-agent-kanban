"""Tests of the two reliability streaks and of the file they are kept in."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.metrics import reliability
from pgai_agent_kanban.metrics.blocked_ledger import append_block_end, append_block_start, block_intervals

PROJECT = "alpha"
NOW = "2026-01-15T12:00:00+00:00"
TASK = "CODER-20260110-001-widget"


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root with one project folder: ``metrics/rc/`` and ``tasks/``, both empty."""
    kanban_root = tmp_path / "root"
    for folder in ("metrics/rc", "tasks"):
        (kanban_root / "projects" / PROJECT / folder).mkdir(parents=True)
    return kanban_root


def _day(day: int, hour: int = 0) -> str:
    return f"2026-01-{day:02d}T{hour:02d}:00:00+00:00"


def _ledger(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / "metrics/blocked-intervals.jsonl"


def _streak_file(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / "metrics/reliability.json"


def _stored(root: pathlib.Path) -> dict:
    return json.loads(_streak_file(root).read_text(encoding="utf-8"))


def _block(
    root: pathlib.Path,
    source: str,
    start: str,
    end: str | None,
    *,
    version: str = "v0.1.0",
    cleared_by: str = "any",
    cause: str = "chain",
    reason: str = "agent_unclassified",
) -> None:
    """One block on the ledger, closed at *end* by *cleared_by*, or left open."""
    ledger = str(_ledger(root))
    append_block_start(ledger, version, source, start, block_class="any", cause=cause, reason_code=reason)
    if end is not None:
        append_block_end(ledger, version, source, end, block_class=cleared_by, reason_code="reset")


def _rollup(root: pathlib.Path, version: str, closed_at: str, outcome: str = "shipped") -> None:
    rollup = {"rc": version, "outcome": outcome, "closed_at": closed_at}
    path = root / "projects" / PROJECT / "metrics/rc" / f"{version}.json"
    path.write_text(json.dumps(rollup), encoding="utf-8")


def _streaks(root: pathlib.Path, now: str = NOW) -> tuple[dict, dict]:
    """The Hands-off and the Clean streak at *now*."""
    document = reliability.reliability(PROJECT, kanban_root=root, now=now)
    return document["hands_off"], document["clean"]


@pytest.mark.rule("BLOCK-14")
@pytest.mark.parametrize(
    ("cause", "reason", "end"),
    [("operator", "halt_project", _day(13)), ("chain", "overwatch_repair", None)],
    ids=["operator-block", "overwatch-repair-halt"],
)
def test_an_operator_block_and_a_repair_halt_count_toward_neither_streak(
    root: pathlib.Path, cause: str, reason: str, end: str | None
) -> None:
    _block(root, f"task:{TASK}", _day(9), _day(10), cleared_by="human")
    _block(root, "halt:project", _day(12), end, cleared_by="human", cause=cause, reason=reason)

    for streak in _streaks(root):
        assert (streak["status"], streak["since"]) == ("resolved", _day(10))


@pytest.mark.rule("BLOCK-14")
def test_a_block_the_system_cleared_restarts_only_the_clean_streak(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), _day(10), cleared_by="human")
    _block(root, f"task:{TASK}", _day(12), _day(13))

    hands_off, clean = _streaks(root)

    assert (hands_off["since"], hands_off["hours"]) == (_day(10), 5 * 24 + 12)
    assert (clean["since"], clean["hours"]) == (_day(13), 2 * 24 + 12)


@pytest.mark.rule("BLOCK-14")
def test_rcs_counts_the_releases_shipped_after_the_block_but_not_its_own(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), _day(10), version="v0.2.0", cleared_by="human")
    _rollup(root, "v0.1.0", _day(8))
    _rollup(root, "v0.2.0", _day(11))
    _rollup(root, "v0.3.0", _day(12))
    _rollup(root, "v0.4.0", _day(13), outcome="Shipped")
    _rollup(root, "v0.5.0", _day(14), outcome="cancelled")

    assert [streak["rcs"] for streak in _streaks(root)] == [2, 2]


@pytest.mark.rule("BLOCK-14")
def test_clean_never_counts_more_releases_than_hands_off(root: pathlib.Path) -> None:
    # v0.2.0 is the human block's own RC, so Hands-off leaves it out; it closed after the later
    # block of v0.1.0, so it would count toward Clean alone.
    _block(root, f"task:{TASK}", _day(9), _day(10), version="v0.2.0", cleared_by="human")
    _block(root, "halt:project", _day(11), _day(12), version="v0.1.0")
    _rollup(root, "v0.2.0", _day(13))

    hands_off, clean = _streaks(root)

    assert (hands_off["rcs"], clean["rcs"]) == (0, 0)


@pytest.mark.rule("BLOCK-14")
def test_hours_run_to_the_time_asked_about_not_to_the_last_ledger_write(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), _day(10), cleared_by="human")

    assert [streak["hours"] for streak in _streaks(root, now=_day(11))] == [24, 24]
    assert [streak["hours"] for streak in _streaks(root, now=_day(12, 6))] == [54, 54]


@pytest.mark.rule("BLOCK-14")
def test_a_blocked_task_and_a_halt_the_ledger_does_not_hold_set_no_streak(root: pathlib.Path) -> None:
    project = root / "projects" / PROJECT
    (project / "tasks" / TASK).mkdir()
    (project / "tasks" / TASK / "status.md").write_text("## State\nBLOCKED\n\n## Needs Human\nyes\n", encoding="utf-8")
    (project / "HALT").write_text("", encoding="utf-8")

    for streak in _streaks(root):
        assert (streak["status"], streak["last_block"]) == ("no block on record", None)


@pytest.mark.rule("BLOCK-14")
def test_every_ledger_write_rewrites_the_streak_file(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), None)
    assert (_stored(root)["clean"]["status"], _stored(root)["clean"]["since"]) == ("open", None)

    append_block_end(str(_ledger(root)), "v0.1.0", f"task:{TASK}", _day(10), block_class="any")
    assert (_stored(root)["clean"]["status"], _stored(root)["clean"]["since"]) == ("resolved", _day(10))


@pytest.mark.rule("BLOCK-14", "BLOCK-12")
def test_a_failed_rewrite_keeps_the_previous_file_and_the_ledger_write(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _block(root, f"task:{TASK}", _day(9), None)
    before = _streak_file(root).read_bytes()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(reliability, "atomic_write", refuse)
    append_block_end(str(_ledger(root)), "v0.1.0", f"task:{TASK}", _day(10), block_class="any")

    assert _streak_file(root).read_bytes() == before
    assert block_intervals(str(_ledger(root)))[0]["end"] == _day(10)
    warnings = capsys.readouterr().err.splitlines()
    assert len(warnings) == 1
    assert "WARNING" in warnings[0]


@pytest.mark.rule("BLOCK-14")
def test_a_refresh_that_cannot_read_the_ledger_fails_and_keeps_the_previous_file(root: pathlib.Path) -> None:
    refresh = ["refresh", "--project", PROJECT, "--kanban-root", str(root), "--now", NOW]
    _block(root, f"task:{TASK}", _day(9), _day(10))
    assert reliability.main(refresh) == 0
    assert _stored(root)["computed_at"] == NOW
    before = _streak_file(root).read_bytes()
    with _ledger(root).open("a", encoding="utf-8") as ledger:
        ledger.write("not a record\n")

    assert reliability.main(refresh) == 1

    assert _streak_file(root).read_bytes() == before


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize("where", ["archived", "finished-by-hand"])
def test_a_refresh_closes_the_block_a_finished_task_left_open(root: pathlib.Path, where: str) -> None:
    _block(root, f"task:{TASK}", _day(9), None)
    if where == "archived":
        status = root / "archive" / PROJECT / "tasks" / TASK / "status.md"
    else:
        status = root / "projects" / PROJECT / "tasks" / TASK / "status.md"
    status.parent.mkdir(parents=True)
    status.write_text("## State\nDONE\n", encoding="utf-8")

    reliability.write_reliability(PROJECT, kanban_root=root, now=NOW)

    [interval] = block_intervals(str(_ledger(root)))
    assert interval["end"] is not None
    assert _stored(root)["clean"]["status"] == "resolved"


@pytest.mark.rule("BLOCK-11")
def test_a_refresh_closes_the_block_of_a_task_whose_folder_is_gone(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), None)

    reliability.write_reliability(PROJECT, kanban_root=root, now=NOW)

    [interval] = block_intervals(str(_ledger(root)))
    assert interval["end"] is not None


@pytest.mark.rule("BLOCK-11")
def test_a_refresh_leaves_open_the_block_of_a_task_that_is_still_blocked_and_of_a_halt(root: pathlib.Path) -> None:
    _block(root, f"task:{TASK}", _day(9), None)
    _block(root, "halt:project", _day(9), None)
    status = root / "projects" / PROJECT / "tasks" / TASK / "status.md"
    status.parent.mkdir()
    status.write_text("## State\nBLOCKED\n", encoding="utf-8")

    reliability.write_reliability(PROJECT, kanban_root=root, now=NOW)

    assert [interval["end"] for interval in block_intervals(str(_ledger(root)))] == [None, None]
