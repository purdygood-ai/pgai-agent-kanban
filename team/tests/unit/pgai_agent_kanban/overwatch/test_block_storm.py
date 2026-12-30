"""Tests of ``pgai_agent_kanban/overwatch/block_storm.py``: which blocks hold a whole project, and for how long."""

from __future__ import annotations

import datetime
import pathlib

import pytest

from pgai_agent_kanban.overwatch import block_storm

# The built-in settings docs/overwatch.md lists under "The scoped dispatch gate".
WINDOW = CAP = 60  # minutes
SYSTEMIC = (
    "invalid_effort_config",
    "workflow_type_unparseable",
    "plugin_load_failed",
    "branch_prefix_failed",
    "invalid_assignment",
)
NOW = datetime.datetime(2026, 1, 15, 12, 0, tzinfo=datetime.UTC)


class Gate:
    """One project's blocked tasks, and the dispatch gate the wake asks about them."""

    def __init__(self, tasks: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.tasks = tasks
        self.capsys = capsys
        (tasks / "queues").mkdir(parents=True)

    def block(self, code: str, minutes_ago: int, *, needs_human: str = "yes", blocked_at: str | None = None) -> None:
        """Add a task that blocked for *code* that long before NOW, each in another role's queue."""
        number = len(list(self.tasks.glob("*/status.md"))) + 1
        role = ("coder", "writer", "tester", "cm")[number % 4]
        task_id = f"{role.upper()}-20260115-{number:03d}-step"
        when = blocked_at or (NOW - datetime.timedelta(minutes=minutes_ago)).isoformat()
        (self.tasks / task_id).mkdir()
        (self.tasks / task_id / "status.md").write_text(
            f"# Status\n\n## State\nBLOCKED\n\n## Blockers\nstuck\n\n## Needs Human\n{needs_human}\n\n"
            f"## Block Record\nreason_code: {code}\nowner_role: {role.upper()}\nattempts: 0\n"
            f"first_blocked_at: {when}\nlast_blocked_at: {when}\ncooldown_until: none\nevidence: none\n"
            "resume: fresh\nrequeues: 0\nrequeue_reasons: none\n",
            encoding="utf-8",
        )
        with (self.tasks / "queues" / f"{role}_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"- [B] {task_id}\n")

    def held_until(self, after: int = 0, *settings: str) -> int | None:
        """Minutes from NOW at which the hold standing *after* minutes from NOW lifts; None when nothing is held."""
        clock = (NOW + datetime.timedelta(minutes=after)).isoformat()
        argv = ["decide", str(self.tasks / "queues"), str(self.tasks), "--now", clock, *settings]
        assert block_storm.main(argv) == 0
        answer = dict(line.split("=", 1) for line in self.capsys.readouterr().out.splitlines())
        if answer["verdict"] != "systemic":
            assert answer["lifts_at"] == "none"
            return None
        return int((datetime.datetime.fromisoformat(answer["lifts_at"]) - NOW).total_seconds() // 60)


@pytest.fixture
def gate(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> Gate:
    return Gate(tmp_path / "tasks", capsys)


@pytest.mark.rule("BLOCK-04")
@pytest.mark.parametrize(
    "blocks",
    [
        [("gate_dirty_worktree", 5)],
        [("gate_dirty_worktree", 5), ("per_task_timeout", 5)],
        [("per_task_timeout", WINDOW + 10), ("per_task_timeout", 5)],
        [("agent_unclassified", 5), ("agent_unclassified", 5)],
    ],
    ids=["one block", "two reasons", "one of the two before the window", "two unclassified"],
)
def test_task_local_blocks_do_not_hold_the_project(gate, blocks):
    for code, minutes_ago in blocks:
        gate.block(code, minutes_ago)

    assert gate.held_until() is None


@pytest.mark.rule("BLOCK-04")
def test_two_blocks_for_one_reason_inside_the_window_hold_the_project(gate):
    gate.block("per_task_timeout", 20)
    gate.block("per_task_timeout", 5)

    assert gate.held_until() is not None


@pytest.mark.rule("BLOCK-04")
def test_one_block_for_any_listed_systemic_reason_holds_the_project(tmp_path, capsys):
    held = []
    for code in SYSTEMIC:
        gate = Gate(tmp_path / code, capsys)
        gate.block(code, 5)
        if gate.held_until() is not None:
            held.append(code)

    assert held == list(SYSTEMIC)


@pytest.mark.rule("BLOCK-04")
def test_the_operators_list_replaces_the_systemic_reasons(gate):
    gate.block("gate_dirty_worktree", 5)

    assert gate.held_until(0, "--systemic-codes", "gate_dirty_worktree") is not None
    assert gate.held_until(0, "--systemic-codes", "plugin_load_failed") is None


@pytest.mark.rule("BLOCK-04")
@pytest.mark.parametrize(
    ("blocks", "settings"),
    [
        ([("plugin_load_failed", 0)], []),
        ([("per_task_timeout", 0), ("per_task_timeout", 0)], ["--window", "86400"]),
    ],
    ids=["systemic reason", "storm in a longer window"],
)
def test_a_hold_nobody_resolves_lifts_by_itself_after_the_cap(gate, blocks, settings):
    for code, minutes_ago in blocks:
        gate.block(code, minutes_ago)

    assert gate.held_until(CAP - 1, *settings) == CAP
    assert gate.held_until(CAP + 1, *settings) is None


@pytest.mark.rule("BLOCK-04")
def test_a_block_that_arrives_during_a_hold_does_not_extend_it(gate):
    gate.block("plugin_load_failed", 40)
    gate.block("plugin_load_failed", 10)

    assert gate.held_until() == CAP - 40
    assert gate.held_until(CAP - 40 + 1) is None


@pytest.mark.rule("BLOCK-04")
def test_the_operators_hold_cap_ends_the_hold(gate):
    gate.block("plugin_load_failed", 0)

    assert gate.held_until(0, "--hold-cap", "600") == 10
    assert gate.held_until(11, "--hold-cap", "600") is None


@pytest.mark.rule("BLOCK-04")
def test_a_storm_that_new_blocks_keep_alive_still_lifts_after_the_cap(gate):
    for minutes_ago in (80, 40, 20, 1):  # the second one began the hold
        gate.block("per_task_timeout", minutes_ago)

    assert gate.held_until() == CAP - 40
    assert gate.held_until(CAP - 40 + 1) is None


@pytest.mark.rule("BLOCK-04")
def test_one_blocked_task_listed_in_two_queues_is_no_storm(gate):
    gate.block("per_task_timeout", 5)
    (queue,) = (gate.tasks / "queues").iterdir()
    (gate.tasks / "queues" / "other_backlog.md").write_text(queue.read_text(encoding="utf-8"), encoding="utf-8")

    assert gate.held_until() is None


@pytest.mark.rule("BLOCK-04")
def test_a_block_parked_in_the_operator_inbox_holds_nothing(gate):
    gate.block("plugin_load_failed", 5, needs_human="no")

    assert gate.held_until() is None


@pytest.mark.rule("BLOCK-04")
def test_a_block_with_no_readable_time_holds_nothing(gate):
    gate.block("plugin_load_failed", 0, blocked_at="some time ago")

    assert gate.held_until() is None
