"""Tests of pm-agent/pm_materialize.py: what a plan becomes on disk."""

from __future__ import annotations

import datetime
import pathlib
import re
import shutil

import pytest
from pgai_agent_kanban.cm.approval_gate import gate_retired
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.md_sections import section_value
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.write import close_item, delete_item, reset_item, wontdo_item
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.plan_lane import (
    Lane,
    Ticket,
    lane as lane,  # the fixture
    pm_materialize,
    release_plan,
    work,
)

REPO_URL = "git@example.com:demo.git"
VERSION = "v1.2.0"
RC_BRANCH = "ai_rc/v1.2.0"
LOGIN, LOGOUT, RESET = (
    "BUG-0001-login-hangs",
    "BUG-0002-logout-loops",
    "BUG-0003-reset-typo",
)
SPEED = "PRIORITY-0004-faster-start"
#: The ID shapes a plan may use.
TICKET_ID = re.compile(r"(?P<role>[A-Z]+)-(?P<date>\d{8})-(?P<seq>\d{3,6})-(?P<slug>[a-z0-9]+(?:-[a-z0-9]+)*)")
GATE_ID = re.compile(r"HUMAN-APPROVE-v1\.2\.0-(?P<seq>\d{3,})")


def waits_for(ticket: Ticket, tickets: dict[str, Ticket]) -> set[str]:
    """The slugs of every ticket *ticket* waits for, directly or through another."""
    by_id = {other.id: other for other in tickets.values()}
    found, todo = set(), [ticket]
    while todo:
        for task_id in todo.pop().prerequisites:
            other = by_id[task_id]
            if other.slug not in found:
                found.add(other.slug)
                todo.append(other)
    return found


# --- a refused plan writes nothing -----------------------------------


@pytest.mark.rule("PM-01")
@pytest.mark.parametrize(
    ("plan", "named"),
    [
        pytest.param(
            release_plan(work(1, "first", depends_on=[2]), work(2, "second", depends_on=[1])),
            "materialize.task-graph-invalid",
            id="dependency cycle",
        ),
        pytest.param(
            release_plan(work(1, "first"), work(2, "second", depends_on=[2])),
            "materialize.task-graph-invalid",
            id="self-reference",
        ),
        pytest.param(
            release_plan(work(1, "first"), work(2, "second", depends_on=[7])),
            "materialize.task-graph-invalid",
            id="unknown prerequisite",
        ),
        pytest.param(
            release_plan(work(1, "first"), work(2, "second", role="DESIGNER")),
            "DESIGNER",
            id="role outside the roster",
        ),
        pytest.param(
            release_plan(target_version="auto"),
            "materialize.target-version-not-explicit",
            id="version auto",
        ),
        pytest.param(
            release_plan(target_version=""),
            "materialize.target-version-not-explicit",
            id="empty version",
        ),
    ],
)
def test_a_plan_that_fails_a_check_writes_nothing(lane: Lane, plan: dict, named: str):
    lane.bug("BUG-0001-lost-click")
    question = {"item": "BUG-0001-lost-click", "question": "Which button?"}
    before = lane.snapshot()
    code, stderr = lane.run(plan | {"needs_operator": [question]})
    assert code == 1
    assert named in stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-01")
@pytest.mark.parametrize(
    ("plan", "named"),
    [
        pytest.param(
            release_plan(work(1, "first"), work(2, "second", assigned_agent="frontend")),
            "plan requests assigned_agent 'FRONTEND' but workflow_type 'release' plugin roster is: "
            "PM, CODER, WRITER, TESTER, CM.",
            id="assigned agent outside the roster",
        ),
        pytest.param(
            release_plan(work(1, "check", role="TESTER", assigned_agent="coder"), workflow_type="testing-only"),
            "plan requests assigned_agent 'CODER' but workflow_type 'testing-only' plugin roster is: PM, TESTER.",
            id="assigned agent outside a smaller roster",
        ),
        pytest.param(
            release_plan(work(1, "first", role="FRONTEND")),
            "plan requests role 'FRONTEND' but workflow_type 'release' plugin roster is: PM, CODER, WRITER, TESTER, CM.",
            id="role outside the roster",
        ),
    ],
)
def test_an_agent_outside_the_roster_is_named_in_one_roster_guard_line_and_no_queue_is_made(
    lane: Lane, plan: dict, named: str
):
    before = lane.snapshot()
    code, stderr = lane.run(plan)
    assert code == 1
    guard_lines = [line for line in stderr.splitlines() if "ROSTER GUARD" in line]
    assert len(guard_lines) == 1 and named in guard_lines[0], stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-01")
def test_a_plan_whose_last_ticket_collides_leaves_no_half_of_itself(lane: Lane):
    lane.materialize(release_plan(work(1, "add-login")))
    before = lane.snapshot()
    next_plan = release_plan(work(1, "add-logout"), work(2, "add-login"), target_version="v1.3.0")
    code, stderr = lane.run(next_plan, task="PM-20260115-901-next")
    assert code == 1
    assert "materialize.role-slug-collision" in stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-01")
def test_a_single_criterion_given_as_text_is_one_criterion(lane: Lane):
    tickets = lane.materialize(release_plan(work(1, "add-login", acceptance_criteria="The page loads.")))
    assert tickets["add-login"].section("Acceptance Criteria") == "- [ ] The page loads."


@pytest.mark.rule("PM-01")
@pytest.mark.parametrize("agent", [None, "", "  ", "none", "null"])
def test_a_null_assigned_agent_reads_as_absent(lane: Lane, agent: str | None):
    tickets = lane.materialize(release_plan(work(1, "write-guide", role="WRITER", assigned_agent=agent)))
    assert lane.queued()["writer"] == [tickets["write-guide"].id]


@pytest.mark.rule("PM-01", "PM-03")
def test_an_assigned_agent_in_the_roster_routes_the_ticket_to_its_queue(lane: Lane):
    tickets = lane.materialize(release_plan(work(1, "comment-code", assigned_agent="WRITER")))
    assert lane.queued()["writer"] == [tickets["comment-code"].id]


@pytest.mark.rule("PM-01")
def test_a_ticket_waits_for_every_ticket_that_carries_the_number_it_names(lane: Lane):
    tickets = lane.materialize(release_plan(work(1, "first"), work(1, "second"), work(2, "third", depends_on=[1])))
    assert {tickets["first"].id, tickets["second"].id} <= tickets["third"].prerequisites


@pytest.mark.rule("PM-01", "PM-09")
@pytest.mark.parametrize(
    "plan",
    [
        pytest.param(
            {
                "workflow_type": "testing-only",
                "target_version": "nightly",
                "tasks": [work(1, "smoke", role="TESTER")],
            },
            id="tester ticket without a source branch",
        ),
        pytest.param(
            release_plan(work(1, "first"), work(2, "second", source_branch="main")),
            id="release ticket naming another branch",
        ),
    ],
)
def test_a_ticket_without_a_usable_source_branch_refuses_the_plan(lane: Lane, plan: dict):
    before = lane.snapshot()
    code, stderr = lane.run(plan)
    assert code == 1
    assert plan["tasks"][-1]["slug"] in stderr
    assert lane.snapshot() == before


# --- one plan, one set of tickets ------------------------------------


@pytest.mark.rule("PM-02")
def test_a_second_run_of_a_plan_is_a_no_op(lane: Lane):
    assert lane.materialize(release_plan())
    before = lane.snapshot()
    code, _ = lane.run(release_plan())
    assert code == 2
    assert lane.snapshot() == before


@pytest.mark.rule("PM-02")
def test_a_deleted_marker_does_not_create_the_tickets_twice(lane: Lane):
    lane.materialize(release_plan())
    before = lane.snapshot()
    markers = list((lane.root / "pm-tasks").rglob(".materialized.*"))
    assert len(markers) == 1
    markers[0].unlink()
    lane.run(release_plan())
    assert lane.snapshot() == before


@pytest.mark.rule("PM-02")
def test_a_reworded_plan_of_the_same_task_creates_nothing_more(lane: Lane):
    lane.materialize(release_plan(work(1, "add-login")))
    before = lane.snapshot()
    code, _ = lane.run(release_plan(work(1, "build-the-login-page")))
    assert code == 2
    assert lane.snapshot() == before


def stop_after(monkeypatch, step: str, calls_before_the_stop: int):
    """Patch the materializer's *step* to stop the run after *calls_before_the_stop* calls of it."""
    real, calls = getattr(pm_materialize, step), []

    def stop_part_way(*args, **kwargs):
        if len(calls) == calls_before_the_stop:
            raise KeyboardInterrupt
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(pm_materialize, step, stop_part_way)


def board(lane: Lane) -> tuple[list[str], list[str]]:
    """The task folders and the queue lines (closed ones too), each sorted."""
    folders = sorted(path.name for path in lane.tasks.iterdir() if path.name != "queues")
    return folders, sorted(task_id for ids in lane.queued(closed=True).values() for task_id in ids)


def without_slug(sequence, **fields) -> dict:
    """A CODER ticket that gives no slug; *sequence* ``...`` leaves the field out."""
    ticket = work(0, "", **fields)
    del ticket["slug"]
    if sequence is ...:
        del ticket["sequence"]
    else:
        ticket["sequence"] = sequence
    return ticket


@pytest.mark.rule("PM-02")
@pytest.mark.parametrize(
    ("step", "calls_before_the_stop", "tickets_written"),
    [
        pytest.param("create_task_folder", 2, 2, id="between two tickets"),
        pytest.param("update_backlog", 0, 5, id="before the queue lines"),
    ],
)
def test_a_run_stopped_part_way_and_run_again_creates_the_rest_once(
    lane: Lane, monkeypatch, step: str, calls_before_the_stop: int, tickets_written: int
):
    with monkeypatch.context() as patch:
        stop_after(patch, step, calls_before_the_stop)
        with pytest.raises(KeyboardInterrupt):
            lane.run(release_plan())
    assert len(lane.tickets()) == tickets_written
    assert lane.queued(closed=True) == {}

    tickets = lane.materialize(release_plan())
    assert set(tickets) == {
        "open-rc-1-2-0",
        "add-login",
        "write-guide",
        "verify-1-2-0",
        "release-1-2-0",
    }
    lines = [task_id for ids in lane.queued(closed=True).values() for task_id in ids]
    assert sorted(lines) == sorted(ticket.id for ticket in tickets.values())


@pytest.mark.rule("PM-02", "PM-03")
@pytest.mark.parametrize(
    ("first", "third"),
    [
        pytest.param(1, 3, id="numbered"),
        pytest.param(None, None, id="sequence null"),
        pytest.param("Step A", "Step C", id="sequence as text"),
        pytest.param(..., ..., id="sequence left out"),
        pytest.param(1, 1, id="one sequence given twice"),
    ],
)
def test_a_ticket_without_a_slug_is_named_by_its_place_and_a_stopped_run_takes_it_over(
    lane: Lane, monkeypatch, first, third
):
    plan = release_plan(
        without_slug(first, title="Build the page", goal="Build the page."),
        work(2, "write-guide", role="WRITER"),
        without_slug(third, title="Build the footer", goal="Build the footer."),
    )
    with monkeypatch.context() as patch:
        stop_after(patch, "create_task_folder", 2)
        with pytest.raises(KeyboardInterrupt):
            lane.run(plan)
    assert len(board(lane)[0]) == 2

    lane.materialize(plan)
    folders, lines = board(lane)
    assert folders == lines
    names = sorted(TICKET_ID.fullmatch(task_id)["slug"] for task_id in folders if task_id.startswith("CODER-"))
    assert names == ["task-1", "task-3"]
    assert all(ticket.prerequisites <= set(folders) for ticket in lane.tickets().values())


def cancel(lane: Lane, *task_ids: str) -> None:
    for task_id in task_ids:
        wontdo_item(OpsContext(kanban_root=lane.root), "demo", task_id, note="Canceled by hand.")


def open_tickets(lane: Lane) -> dict[str, Ticket]:
    """The BACKLOG and WAITING tickets by ID (a canceled gate stays beside its successor)."""
    folders = (folder for folder in lane.tasks.iterdir() if folder.name != "queues")
    found = (Ticket(folder, (folder / "README.md").read_text(encoding="utf-8")) for folder in folders)
    return {ticket.id: ticket for ticket in found if ticket.state in ("BACKLOG", "WAITING")}


@pytest.mark.rule("PM-02")
@pytest.mark.parametrize("gate", [False, True], ids=["no gate", "a canceled gate"])
def test_a_stopped_run_whose_tickets_were_all_canceled_is_written_anew(lane: Lane, monkeypatch, gate: bool):
    plan = release_plan(human_approval_required="required" if gate else "auto")
    with monkeypatch.context() as patch:
        stop_after(patch, "update_backlog", 0)
        with pytest.raises(KeyboardInterrupt):
            lane.run(plan)
    stopped = board(lane)[0]
    cancel(lane, *stopped)

    code, stderr = lane.run(plan)
    assert code == 0, stderr
    again = open_tickets(lane)
    assert len(again) == len(stopped) == (6 if gate else 5)
    assert not {ticket.id for ticket in again.values()} & set(stopped)
    lines = [task_id for ids in lane.queued().values() for task_id in ids]
    assert sorted(lines) == sorted(ticket.id for ticket in again.values())
    ids = {ticket.id for ticket in again.values()}
    assert all(ticket.prerequisites <= ids for ticket in again.values())


@pytest.mark.rule("PM-02")
@pytest.mark.parametrize(
    ("step", "calls_before_the_stop", "canceled"),
    [
        pytest.param("create_task_folder", 3, "none", id="three folders, none canceled"),
        pytest.param("update_backlog", 0, "one", id="one of five canceled"),
        pytest.param("update_backlog", 0, "all but the waiting gate", id="the gate still waits"),
        pytest.param("update_backlog", 0, "every folder removed", id="no folder left"),
    ],
)
def test_a_stopped_run_with_a_ticket_still_open_is_resumed_under_its_own_ids(
    lane: Lane, monkeypatch, step: str, calls_before_the_stop: int, canceled: str
):
    plan = release_plan(human_approval_required="required" if "gate" in canceled else "auto")
    with monkeypatch.context() as patch:
        stop_after(patch, step, calls_before_the_stop)
        with pytest.raises(KeyboardInterrupt):
            lane.run(plan)
    stopped = board(lane)[0]
    journal = next((lane.root / "pm-tasks").rglob(".materializing.*")).read_text(encoding="utf-8").split()
    if canceled == "one":
        cancel(lane, stopped[0])
    elif canceled == "all but the waiting gate":
        cancel(lane, *(task_id for task_id in stopped if not task_id.startswith("HUMAN-APPROVE-")))
    elif canceled == "every folder removed":
        for task_id in stopped:
            shutil.rmtree(lane.tasks / task_id)

    code, stderr = lane.run(plan)
    assert code == 0, stderr
    folders = board(lane)[0]
    assert set(stopped) <= set(folders)
    assert sorted(folders) == sorted(journal)


@pytest.mark.rule("PM-02")
def test_a_requirement_planned_again_after_its_release_was_canceled_gets_new_tickets(
    lane: Lane,
):
    for ticket in lane.materialize(release_plan()).values():
        wontdo_item(
            OpsContext(kanban_root=lane.root),
            "demo",
            ticket.id,
            note="Release canceled.",
        )
    assert lane.queued() == {}

    code, stderr = lane.run(release_plan(), task="PM-20260115-901-again")
    assert code == 0, stderr
    again = {ticket.slug: ticket for ticket in lane.tickets().values() if ticket.state in ("BACKLOG", "WAITING")}
    assert set(again) == {
        "open-rc-1-2-0",
        "add-login",
        "write-guide",
        "verify-1-2-0",
        "release-1-2-0",
    }
    lines = [task_id for ids in lane.queued().values() for task_id in ids]
    assert sorted(lines) == sorted(ticket.id for ticket in again.values())
    assert waits_for(again["release-1-2-0"], again) == set(again) - {"release-1-2-0"}


@pytest.mark.rule("PM-02")
@pytest.mark.parametrize("state", ["done", "wont-do"])
def test_a_closed_requirement_creates_nothing(lane: Lane, state: str):
    requirement = lane.requirement(Status=state, Target_Version=VERSION)
    before = lane.snapshot()
    code, _ = lane.run(release_plan(), requirement=requirement)
    assert code == 0
    assert lane.snapshot() == before


# --- a stopped run replaced by the next plan of its version ----------

FIRST_PM, SECOND_PM = "PM-20260115-901-first", "PM-20260115-902-second"


def pm_task(lane: Lane, task_id: str, version: str | None = VERSION) -> None:
    """A PM task folder under the project's tasks/, planning *version* (``None``: no version)."""
    folder = lane.tasks / task_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text(f"# {task_id}\n\n## Release Version\n{version or 'none'}\n", encoding="utf-8")


def stopped_run(lane: Lane, plan: dict, task: str = FIRST_PM, **pm) -> list[str]:
    """Run *plan* in PM task *task* and stop it once its queue lines are written; the tickets it wrote."""
    pm_task(lane, task, **pm)
    before = set(work_tickets(lane))
    with pytest.MonkeyPatch.context() as patch:
        stop_after(patch, "write_marker_file", 0)
        with pytest.raises(KeyboardInterrupt):
            lane.run(plan, task=task, folder=lane.tasks)
    return sorted(set(work_tickets(lane)) - before)


def work_tickets(lane: Lane) -> dict[str, Ticket]:
    """Every ticket that is not a PM task, by ID."""
    folders = (folder for folder in lane.tasks.iterdir() if folder.name not in ("queues",))
    found = (Ticket(folder, (folder / "README.md").read_text(encoding="utf-8")) for folder in folders)
    return {ticket.id: ticket for ticket in found if not ticket.id.startswith("PM-")}


def open_lines_without_folder(lane: Lane) -> list[str]:
    return [task_id for ids in lane.queued().values() for task_id in ids if not (lane.tasks / task_id).is_dir()]


def states(lane: Lane, task_ids: list[str]) -> dict[str, str]:
    return {task_id: Ticket(lane.tasks / task_id, "").state for task_id in task_ids}


@pytest.mark.rule("PM-15")
@pytest.mark.parametrize("after", ["reset", "deleted", "another task"])
@pytest.mark.parametrize("wording", ["same", "reworded"])
def test_a_stopped_run_is_replaced_by_the_next_plan_of_its_version(lane: Lane, after: str, wording: str):
    stopped = stopped_run(lane, release_plan())
    ctx = OpsContext(kanban_root=lane.root)
    task = FIRST_PM
    if after == "reset":
        reset_item(ctx, "demo", FIRST_PM)
    elif after == "deleted":
        delete_item(ctx, "demo", FIRST_PM, force=True)
        pm_task(lane, FIRST_PM)
    else:
        task = SECOND_PM
        pm_task(lane, SECOND_PM)
    reworded = (work(1, "add-login", goal="Add the login page."), work(2, "write-guide", role="WRITER"))
    plan = release_plan() if wording == "same" else release_plan(*reworded)

    code, stderr = lane.run(plan, task=task, folder=lane.tasks)

    assert code == 0, stderr
    live = {ticket.id: ticket for ticket in work_tickets(lane).values() if ticket.state in ("BACKLOG", "WAITING")}
    assert sorted(ticket.slug for ticket in live.values()) == sorted(
        ["open-rc-1-2-0", "add-login", "write-guide", "verify-1-2-0", "release-1-2-0"]
    )
    assert sorted(task_id for ids in lane.queued().values() for task_id in ids) == sorted(live)
    assert open_lines_without_folder(lane) == []
    assert not list(lane.tasks.rglob(".materializing.*")) and not list(lane.root.rglob("archive/**/.materializing.*"))
    if after == "another task":
        assert set(stopped) & set(live) == set()


@pytest.mark.rule("PM-15")
@pytest.mark.parametrize("case", ["a ticket started", "a run that finished", "no release version"])
def test_a_run_that_started_finished_or_belongs_to_no_version_is_left_alone(lane: Lane, case: str):
    gated = release_plan(human_approval_required="required")
    stopped = stopped_run(lane, gated, version=None if case == "no release version" else VERSION)
    if case == "a ticket started":
        status = lane.tasks / stopped[0] / "status.md"
        status.write_text(re.sub(r"## State\n\S+", "## State\nWORKING", status.read_text(encoding="utf-8")), "utf-8")
    elif case == "a run that finished":
        journal = next(lane.tasks.rglob(".materializing.*"))
        (journal.parent / journal.name.replace("materializing", "materialized")).write_text(
            "task_ids:\n" + "".join(f"  {task_id}\n" for task_id in stopped), encoding="utf-8"
        )
    pm_task(lane, SECOND_PM, version=None if case == "no release version" else VERSION)
    before = states(lane, stopped)

    code, stderr = lane.run(release_plan(), task=SECOND_PM, folder=lane.tasks)

    assert code == 1
    assert parse_error_contract(stderr)["error"] == "materialize.role-slug-collision"
    assert states(lane, stopped) == before
    assert [gate for gate in stopped if gate_retired(str(lane.tasks / gate))] == []


@pytest.mark.rule("PM-15")
def test_a_stopped_run_of_another_version_is_left_alone(lane: Lane):
    later = release_plan(work(1, "add-search"), target_version="v1.3.0")
    stopped = stopped_run(lane, later, version="v1.3.0")
    pm_task(lane, SECOND_PM)
    before = states(lane, stopped)

    code, stderr = lane.run(release_plan(), task=SECOND_PM, folder=lane.tasks)

    assert code == 0, stderr
    assert states(lane, stopped) == before
    assert len(list(lane.tasks.rglob(".materializing.*"))) == 1


def gates(lane: Lane) -> dict[str, tuple[str, bool]]:
    """Every approval gate by ID: its State, and whether it is retired."""
    return {
        folder.name: (Ticket(folder, "").state, gate_retired(str(folder)))
        for folder in sorted(lane.tasks.glob("HUMAN-APPROVE-*"))
    }


@pytest.mark.rule("PM-15")
@pytest.mark.parametrize("approval", ["required", "auto"], ids=["the new plan asks for approval", "it asks for none"])
def test_the_gate_of_a_replaced_run_is_retired_with_its_state_kept(lane: Lane, approval: str):
    later = release_plan(work(1, "add-search"), target_version="v1.3.0", human_approval_required="required")
    standing_gate = lane.materialize(later)["gate"].id
    stopped = stopped_run(lane, release_plan(human_approval_required="required"))
    (old_gate,) = (task_id for task_id in stopped if task_id.startswith("HUMAN-APPROVE-v1.2.0"))
    before = gates(lane)
    pm_task(lane, SECOND_PM)

    code, stderr = lane.run(release_plan(human_approval_required=approval), task=SECOND_PM, folder=lane.tasks)

    assert code == 0, stderr
    after = gates(lane)
    assert after[old_gate] == (before[old_gate][0], True)
    assert after[standing_gate] == before[standing_gate]
    pending = [gate for gate, (_, retired) in after.items() if gate.startswith("HUMAN-APPROVE-v1.2.0") and not retired]
    assert len(pending) == (1 if approval == "required" else 0)


@pytest.mark.rule("PM-15", "PM-02")
def test_the_same_plan_run_again_keeps_its_gate(lane: Lane):
    plan = release_plan(human_approval_required="required")
    (gate,) = (task_id for task_id in stopped_run(lane, plan) if task_id.startswith("HUMAN-APPROVE-"))

    code, stderr = lane.run(plan, task=FIRST_PM, folder=lane.tasks)

    assert code == 0, stderr
    assert gates(lane) == {gate: ("WAITING", False)}
    assert gate in lane.queued()["human"]


def half_retired(lane: Lane, task_id: str, note: str) -> None:
    """Leave *task_id* WONT-DO with *note* and its queue line open, as a retirement stopped between its writes."""
    status = lane.tasks / task_id / "status.md"
    text = re.sub(r"## State\n\S+", f"## State\nWONT-DO\n\n## Close Note\n{note}", status.read_text(encoding="utf-8"))
    status.write_text(text, encoding="utf-8")


@pytest.mark.rule("PM-15")
@pytest.mark.parametrize("kept", [True, False], ids=["its slug planned again", "its slug dropped"])
def test_a_ticket_left_wont_do_with_an_open_line_has_the_line_closed_and_keeps_its_note(lane: Lane, kept: bool):
    stopped = stopped_run(lane, release_plan())
    guide = next(task_id for task_id in stopped if task_id.startswith("WRITER-"))
    half_retired(lane, guide, "Canceled by hand.")
    pm_task(lane, SECOND_PM)
    plan = release_plan() if kept else release_plan(work(1, "add-login"))

    code, stderr = lane.run(plan, task=SECOND_PM, folder=lane.tasks)

    assert code == 0, stderr
    assert open_lines_without_folder(lane) == []
    assert guide not in [task_id for ids in lane.queued().values() for task_id in ids]
    if not kept:
        status = (lane.tasks / guide / "status.md").read_text(encoding="utf-8")
        assert section_value(status, "State") == "WONT-DO"
        assert section_value(status, "Close Note") == "Canceled by hand."


@pytest.mark.rule("PM-15")
def test_a_dry_run_names_the_tickets_it_would_retire_and_writes_nothing(lane: Lane):
    stopped = stopped_run(lane, release_plan(human_approval_required="required"))
    pm_task(lane, SECOND_PM)
    before = lane.snapshot()

    code, stderr = lane.run(release_plan(), task=SECOND_PM, folder=lane.tasks, dry_run=True)

    assert code == 0, stderr
    def outside_the_pm_task(snapshot: dict) -> dict:
        return {path: text for path, text in snapshot.items() if SECOND_PM not in path}

    assert outside_the_pm_task(lane.snapshot()) == outside_the_pm_task(before)
    assert all(task_id in stderr for task_id in stopped if not task_id.startswith("HUMAN-APPROVE-"))


# --- a ticket whose role and slug a task folder already holds -------


def earlier_ticket(lane: Lane, task_id: str, state: str, version: str = "v1.0.0") -> pathlib.Path:
    """A task folder *task_id* left by an earlier release *version*, in *state*."""
    folder = lane.tasks / task_id
    folder.mkdir(parents=True)
    (folder / "README.md").write_text(f"# {task_id}\n\n## Release Version\n{version}\n", encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n", encoding="utf-8")
    return folder


@pytest.fixture(params=["names ascending", "names descending"])
def listing_order(request, monkeypatch) -> str:
    """The file system lists every folder's entries in one order or the other."""
    listed = pathlib.Path.iterdir
    reverse = request.param == "names descending"
    monkeypatch.setattr(pathlib.Path, "iterdir", lambda self: iter(sorted(listed(self), reverse=reverse)))
    return request.param


@pytest.mark.rule("PM-20", "PM-01")
@pytest.mark.parametrize(
    ("older", "newer", "named"),
    [
        pytest.param("DONE", "WORKING", "CODER-20260201-001-add-login", id="finished then in work"),
        pytest.param("BACKLOG", "DONE", "CODER-20260101-001-add-login", id="queued then finished"),
        pytest.param("DONE", "unreadable", "CODER-20260201-001-add-login", id="finished then unreadable"),
    ],
)
def test_an_unfinished_ticket_of_the_slug_refuses_the_plan_whatever_the_listing_order(
    lane: Lane, listing_order: str, older: str, newer: str, named: str
):
    earlier_ticket(lane, "CODER-20260101-001-add-login", older)
    newest = earlier_ticket(lane, "CODER-20260201-001-add-login", newer, version="v1.1.0")
    if newer == "unreadable":
        (newest / "status.md").unlink()
    before = lane.snapshot()

    code, stderr = lane.run(release_plan(work(1, "add-login")))

    assert code == 1
    refusal = parse_error_contract(stderr)
    assert refusal["error"] == "materialize.role-slug-collision"
    assert f"with {named} (state:" in refusal["message"]
    assert lane.snapshot() == before


@pytest.mark.rule("PM-20")
def test_finished_tickets_of_the_slug_are_left_as_they_are_and_the_plan_is_written(lane: Lane, listing_order: str):
    finished = [
        earlier_ticket(lane, "CODER-20260101-001-add-login", "DONE"),
        earlier_ticket(lane, "CODER-20260201-001-add-login", "DONE", version="v1.1.0"),
    ]
    kept = {folder.name: (folder / "status.md").read_bytes() for folder in finished}

    code, stderr = lane.run(release_plan(work(1, "add-login")))

    assert code == 0, stderr
    assert {name: (lane.tasks / name / "status.md").read_bytes() for name in kept} == kept
    new = [task_id for task_id in lane.queued()["coder"] if task_id not in kept]
    assert len(new) == 1 and new[0].endswith("-add-login")


@pytest.mark.rule("PM-20")
def test_a_canceled_ticket_of_the_slug_is_taken_over_by_the_new_ticket(lane: Lane):
    earlier_ticket(lane, "CODER-20260101-001-add-login", "WONT-DO")

    tickets = lane.materialize(release_plan(work(1, "add-login")))

    assert not (lane.tasks / "CODER-20260101-001-add-login").exists()
    assert tickets["add-login"].id != "CODER-20260101-001-add-login"
    assert tickets["add-login"].state in ("BACKLOG", "WAITING")
    assert tickets["add-login"].section("Release Version") == VERSION


@pytest.mark.rule("PM-20", "PM-01")
def test_a_ticket_in_work_alone_refuses_the_plan_and_nothing_is_written(lane: Lane):
    earlier_ticket(lane, "CODER-20260201-001-add-login", "WORKING", version="v1.1.0")
    before = lane.snapshot()

    code, stderr = lane.run(release_plan(work(1, "add-login")))

    assert code == 1
    assert "CODER-20260201-001-add-login (state: WORKING)" in parse_error_contract(stderr)["message"]
    assert lane.snapshot() == before


# --- a --team-root that names a place inside a task folder -----------

PM_TASK = "PM-20260115-900-plan"
INSIDE_A_TASK = "appears to be inside a task directory"


def queued_work(tasks: pathlib.Path) -> list[str]:
    """The CODER ticket IDs with a line in any queue under *tasks*."""
    queues = sorted((tasks / "queues").glob("*_backlog.md"))
    return [task_id for path in queues for task_id in re.findall(r"^- \[.\] (CODER-\S+)$", path.read_text("utf-8"), re.M)]


@pytest.mark.rule("PM-21")
@pytest.mark.parametrize("inside", ["artifacts", ".", "artifacts/drafts"])
@pytest.mark.parametrize("project_root_set", [True, False], ids=["PGAI_PROJECT_ROOT set", "PGAI_PROJECT_ROOT unset"])
def test_a_team_root_inside_a_task_folder_falls_back_to_one_root_for_tickets_and_queue_lines(
    lane: Lane, monkeypatch, inside: str, project_root_set: bool
):
    if project_root_set:
        monkeypatch.setenv("PGAI_PROJECT_ROOT", str(lane.project))
        tasks = lane.tasks
    else:
        tasks = lane.root / "tasks"
    wrong_root = (lane.tasks / PM_TASK / inside).resolve()
    wrong_root.mkdir(parents=True, exist_ok=True)

    code, stderr = lane.run(release_plan(work(1, "add-login")), task=PM_TASK, folder=lane.tasks, team_root=wrong_root)

    assert code == 0, stderr
    assert stderr.count(INSIDE_A_TASK) == 1
    written = [folder.name for folder in tasks.glob("CODER-*-add-login") if folder.is_dir()]
    assert len(written) == 1
    assert queued_work(tasks) == written
    other = lane.root / "tasks" if project_root_set else lane.tasks
    assert not list(other.glob("CODER-*")) and queued_work(other) == []
    if project_root_set:
        readme = (tasks / written[0] / "README.md").read_text(encoding="utf-8")
        assert section_value(readme, "Source Branch") == RC_BRANCH


@pytest.mark.rule("PM-21")
@pytest.mark.parametrize("team_root", ["none", "the project folder"])
def test_a_run_given_no_team_root_or_the_project_folder_writes_into_the_project_without_a_warning(
    lane: Lane, monkeypatch, team_root: str
):
    monkeypatch.setenv("PGAI_PROJECT_ROOT", str(lane.project))

    code, stderr = lane.run(release_plan(work(1, "add-login")), team_root=False if team_root == "none" else None)

    assert code == 0, stderr
    assert INSIDE_A_TASK not in stderr
    ticket = next(lane.tasks.glob("CODER-*-add-login"))
    assert lane.queued()["coder"] == [ticket.name]
    assert section_value((ticket / "README.md").read_text(encoding="utf-8"), "Source Branch") == RC_BRANCH


# --- a model override ------------------------------------------------


@pytest.mark.rule("PM-22")
@pytest.mark.parametrize(
    ("model", "warned"),
    [
        pytest.param("gpt-6.1-sol", True, id="a name the materializer does not know"),
        pytest.param("claude-sonnet-4-5", False, id="a Claude model name"),
        pytest.param("opus", False, id="a Claude alias"),
    ],
)
def test_a_model_override_is_written_and_only_an_unknown_one_is_warned_about_naming_no_provider(
    lane: Lane, model: str, warned: bool
):
    with (lane.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[providers]\nactive = codex\n")

    code, stderr = lane.run(release_plan(work(1, "add-login", model_override=model)))

    assert code == 0, stderr
    warnings = [line for line in stderr.splitlines() if "WARNING" in line and "model_override" in line]
    assert len(warnings) == (1 if warned else 0), stderr
    assert not any("claude CLI" in line for line in warnings)
    ticket = next(lane.tasks.glob("CODER-*-add-login"))
    assert section_value((ticket / "README.md").read_text(encoding="utf-8"), "Model Override") == model


# --- IDs, prerequisites, branches and queues -------------------------


@pytest.mark.rule("PM-03")
def test_every_ticket_gets_an_id_of_its_own_in_the_documented_shape(lane: Lane, fixed_clock):
    fixed_clock.freeze(pm_materialize)
    lane.materialize(release_plan(human_approval_required="required"))
    second = release_plan(work(1, "add-logout"), target_version="v1.3.0")
    ids = [ticket.id for ticket in lane.materialize(second, task="PM-20260115-901-next").values()]
    dated = [shape for shape in map(TICKET_ID.fullmatch, ids) if shape]
    gates = [task_id for task_id in ids if GATE_ID.fullmatch(task_id)]
    assert (len(dated), len(gates)) == (5 + 4, 1)
    assert {shape["date"] for shape in dated} == {"20260115"}
    assert len({shape["seq"] for shape in dated}) == len(dated)


@pytest.mark.rule("PM-03")
def test_prerequisites_are_written_as_full_ids(lane: Lane):
    tickets = lane.materialize(release_plan(work(1, "first"), work(2, "second", depends_on=[1])))
    assert tickets["first"].id in tickets["second"].prerequisites
    ids = {ticket.id for ticket in tickets.values()}
    assert all(ticket.prerequisites <= ids for ticket in tickets.values())


@pytest.mark.rule("PM-03")
def test_the_feature_branch_is_named_after_the_ticket_when_the_plan_names_a_repository(
    lane: Lane,
):
    lane.configure()
    tickets = lane.materialize(release_plan(work(1, "in-git"), work(2, "no-git", git_repo="none")))
    assert tickets["in-git"].section("Feature Branch") == f"feature/{tickets['in-git'].id}"
    assert not tickets["no-git"].section("Feature Branch").startswith("feature/")


@pytest.mark.rule("PM-03")
def test_every_ticket_has_one_line_in_its_own_agents_queue(lane: Lane):
    tickets = lane.materialize(
        release_plan(
            work(1, "add-login"),
            work(2, "write-guide", role="WRITER"),
            work(3, "comment-code", assigned_agent="writer"),
            human_approval_required="required",
        )
    )
    slugs = {ticket.id: slug for slug, ticket in tickets.items()}
    assert {agent: sorted(slugs[task_id] for task_id in ids) for agent, ids in lane.queued().items()} == {
        "cm": ["open-rc-1-2-0", "release-1-2-0"],
        "coder": ["add-login"],
        "human": ["gate"],
        "tester": ["verify-1-2-0"],
        "writer": ["comment-code", "write-guide"],
    }


@pytest.mark.rule("PM-03")
def test_a_plan_written_into_a_queue_keeps_the_marker_of_every_line_already_there(lane: Lane):
    queue = lane.tasks / "queues" / "coder_backlog.md"
    queue.parent.mkdir(parents=True, exist_ok=True)
    before = {
        "CODER-20260101-005-done": "x",
        "CODER-20260101-006-running": "A",
        "CODER-20260101-007-waiting": "W",
        "CODER-20260101-008-ready": " ",
        "CODER-20260101-009-blocked": "B",
    }
    lines = [f"- [{marker}] {task_id}" for task_id, marker in before.items()]
    queue.write_text("\n".join(lines) + "\n[B] CODER-20260101-010-blocked-without-dash\n", encoding="utf-8")

    tickets = lane.materialize(release_plan(work(1, "add-login")))

    written = re.findall(r"^- \[(.)\] (\S+)$", queue.read_text(encoding="utf-8"), re.MULTILINE)
    assert written == [(marker, task_id) for task_id, marker in before.items()] + [
        ("B", "CODER-20260101-010-blocked-without-dash"),
        ("W", tickets["add-login"].id),
    ]


@pytest.mark.rule("PM-03")
def test_ticket_text_names_release_branches_with_the_projects_prefix(lane: Lane):
    text = f"Merge into rc/{VERSION}, that is {RC_BRANCH}."
    fields = {
        "goal": text,
        "required_output": text,
        "notes": text,
        "constraints": [text],
    }
    tickets = lane.materialize(release_plan(work(1, "add-login", acceptance_criteria=[text], **fields)))
    for heading in (
        "Goal",
        "Required Output",
        "Notes",
        "Constraints",
        "Acceptance Criteria",
    ):
        assert f"Merge into {RC_BRANCH}, that is {RC_BRANCH}." in tickets["add-login"].section(heading), heading


@pytest.mark.rule("PM-03")
def test_the_open_rc_ticket_starts_from_the_prefixed_main_branch(lane: Lane):
    assert lane.materialize(release_plan())["open-rc-1-2-0"].section("Source Branch") == "ai_main"


@pytest.mark.rule("PM-03")
@pytest.mark.parametrize(
    "config",
    [
        pytest.param([], id="no repository address"),
        pytest.param([f"git_repo_url = {REPO_URL}", "push_to_remote = false"], id="no push"),
        pytest.param([f"git_repo_url = {REPO_URL}", "push_to_remote = on"], id="refused on"),
        pytest.param([f"git_repo_url = {REPO_URL}", "push_to_remote = yes"], id="refused yes"),
        pytest.param([f"git_repo_url = {REPO_URL}", "push_to_remote = True"], id="refused capital True"),
    ],
)
def test_a_local_repository_is_shown_as_local(lane: Lane, config: list[str]):
    lane.configure(*config)
    tickets = lane.materialize(release_plan(work(1, "add-login", git_repo="none")))
    shown = {slug: ticket.section("Git Repo") for slug, ticket in tickets.items()}
    assert all(value == "local (no remote in use)" for value in shown.values()), shown


@pytest.mark.rule("PM-03")
@pytest.mark.parametrize(
    "setting",
    [
        pytest.param([], id="absent"),
        pytest.param(["push_to_remote ="], id="blank"),
        pytest.param(["push_to_remote = true"], id="true"),
    ],
)
def test_a_repository_the_release_pushes_to_is_shown_by_its_address(lane: Lane, setting: list[str]):
    lane.configure(f"git_repo_url = {REPO_URL}", *setting)
    tickets = lane.materialize(release_plan(work(1, "add-login", git_repo="none")))
    shown = {slug: ticket.section("Git Repo") for slug, ticket in tickets.items()}
    assert all(value == REPO_URL for value in shown.values()), shown


@pytest.mark.rule("PM-03", "PM-02")
def test_a_release_planned_again_on_a_later_day_gets_an_approval_gate_of_its_own(lane: Lane, fixed_clock, monkeypatch):
    fixed_clock.freeze(pm_materialize)
    plan = release_plan(human_approval_required="required")
    ctx = OpsContext(kanban_root=lane.root)
    gate = lane.materialize(plan)["gate"].id
    approved = lane.tasks / gate / "status.md"
    close_item(ctx, "demo", gate)
    for ticket in lane.tickets().values():
        if ticket.id != gate:
            wontdo_item(ctx, "demo", ticket.id, note="Release canceled.")
    before = approved.read_bytes()

    # Ticket numbers start again each day, so the new gate's number is the old one's.
    monkeypatch.setattr(pm_materialize, "datetime", datetime.datetime)
    fixed_clock.now += datetime.timedelta(days=1)
    fixed_clock.freeze(pm_materialize)
    code, stderr = lane.run(plan, task="PM-20260116-900-again")

    assert code == 0, stderr
    (asked,) = lane.queued()["human"]
    assert GATE_ID.fullmatch(asked)
    assert asked != gate
    assert approved.read_bytes() == before
    (release,) = [task_id for task_id in lane.queued()["cm"] if task_id.endswith("-release-1-2-0")]
    ticket = Ticket(lane.tasks / release, (lane.tasks / release / "README.md").read_text(encoding="utf-8"))
    assert (asked in ticket.prerequisites, gate in ticket.prerequisites) == (True, False)


# --- the shape of a release ------------------------------------------


@pytest.mark.rule("PM-04")
def test_a_release_opens_with_open_rc_and_ends_with_verify_and_release(lane: Lane):
    tickets = lane.materialize(release_plan(human_approval_required="auto"))
    opening, verify, release = (tickets[f"{name}-1-2-0"] for name in ("open-rc", "verify", "release"))
    assert set(tickets) == {
        opening.slug,
        "add-login",
        "write-guide",
        verify.slug,
        release.slug,
    }
    assert [ticket.section("Role") for ticket in (opening, verify, release)] == [
        "CM",
        "TESTER",
        "CM",
    ]
    assert opening.prerequisites == set()
    assert opening.id in tickets["add-login"].prerequisites & tickets["write-guide"].prerequisites
    assert waits_for(verify, tickets) == {opening.slug, "add-login", "write-guide"}
    assert waits_for(release, tickets) == set(tickets) - {release.slug}


@pytest.mark.rule("PM-04")
def test_a_required_approval_puts_a_human_gate_before_the_release(lane: Lane):
    tickets = lane.materialize(release_plan(human_approval_required="required"))
    assert tickets["gate"].section("Role") == "HUMAN"
    assert waits_for(tickets["gate"], tickets) == set(tickets) - {
        "gate",
        "release-1-2-0",
    }
    assert tickets["gate"].id in tickets["release-1-2-0"].prerequisites


@pytest.mark.rule("PM-04")
def test_an_unrecognized_approval_value_reads_required_with_a_warning(lane: Lane):
    code, stderr = lane.run(release_plan(human_approval_required="maybe"))
    assert code == 0
    assert "gate" in lane.tickets()
    assert any("WARNING" in line and "maybe" in line for line in stderr.splitlines())


@pytest.mark.rule("PM-04", "PM-18")
@pytest.mark.parametrize(
    ("capabilities", "bookends"),
    [
        pytest.param(("rw", "tag"), True, id="read-write git, tag"),
        pytest.param(("rw", "publish"), True, id="read-write git, publish"),
        pytest.param(("rw", "report"), False, id="read-write git, report"),
        pytest.param(("ro", "tag"), False, id="read-only git, tag"),
    ],
)
def test_only_a_workflow_that_ships_from_git_gets_the_cm_tickets(lane: Lane, capabilities, bookends: bool):
    lane.workflow("hotfix", *capabilities)
    tickets = lane.materialize(release_plan(workflow_type="hotfix", source_branch=RC_BRANCH))
    cm = {ticket.slug for ticket in tickets.values() if ticket.section("Role") == "CM"}
    assert cm == ({"open-rc-1-2-0", "release-1-2-0"} if bookends else set())


@pytest.mark.rule("PM-01", "PM-18")
@pytest.mark.parametrize(
    ("named", "how"),
    [
        pytest.param("relese", "requirement", id="a misspelled type in the requirement"),
        pytest.param("docs", "plan", id="an unknown type in the plan, the requirement stating none"),
        pytest.param("relese", "dry run", id="a dry run of a misspelled type"),
        pytest.param("nightly", "scaffold", id="an operator's type still at scaffold"),
    ],
)
def test_a_plan_whose_workflow_is_not_installed_and_ready_is_refused_and_writes_nothing(
    lane: Lane, named: str, how: str
):
    plan = release_plan(work(1, "add-login"))
    requirement = lane.requirement(Status="running", Target_Version=VERSION)
    if how in ("requirement", "dry run"):
        requirement = lane.requirement(Status="running", Target_Version=VERSION, Workflow_Type=named)
    elif how == "plan":
        plan["workflow_type"] = named
    else:
        lane.workflow(named, "rw", "tag", status="scaffold")
        plan["workflow_type"] = named
    before = lane.snapshot()
    code, stderr = lane.run(plan, requirement=requirement, dry_run=how == "dry run")
    assert code == 1
    refusal = parse_error_contract(stderr)
    assert refusal["error"] == "materialize.workflow-type-unusable"
    assert f"'{named}'" in refusal["message"]
    if how == "scaffold":
        assert "scaffold" in refusal["message"]
    assert lane.snapshot() == before


@pytest.mark.rule("PM-18")
def test_a_requirement_that_states_no_type_is_planned_as_a_release_whatever_the_project_names(lane: Lane):
    lane.configure(f"git_repo_url = {REPO_URL}", "workflow_type = testing-only")
    plan = release_plan(work(1, "add-login"))
    del plan["workflow_type"]
    tickets = lane.materialize(plan, requirement=lane.requirement(Status="running", Target_Version=VERSION))
    assert {"open-rc-1-2-0", "release-1-2-0"} <= set(tickets)
    assert tickets["add-login"].section("Workflow Type") == "release"


@pytest.mark.rule("PM-04")
def test_a_report_only_workflow_gets_a_tester_ticket_and_no_cm(lane: Lane):
    smoke = work(1, "smoke", role="TESTER")
    plan = {
        "workflow_type": "testing-only",
        "target_version": "nightly",
        "source_branch": "ai_main",
        "tasks": [smoke],
    }
    tickets = lane.materialize(plan)
    added = [ticket for slug, ticket in tickets.items() if slug != "smoke"]
    assert [ticket.section("Role") for ticket in added] == ["TESTER"]
    assert waits_for(added[0], tickets) == {"smoke"}


@pytest.mark.rule("PM-04")
def test_a_release_that_needs_no_test_gets_no_tester_ticket(lane: Lane):
    tickets = lane.materialize(release_plan(test_required=False))
    assert set(tickets) == {
        "open-rc-1-2-0",
        "add-login",
        "write-guide",
        "release-1-2-0",
    }
    assert waits_for(tickets["release-1-2-0"], tickets) == set(tickets) - {"release-1-2-0"}


@pytest.mark.rule("PM-04")
def test_a_release_that_needs_no_test_still_gets_its_required_approval_gate(lane: Lane):
    tickets = lane.materialize(release_plan(test_required=False, human_approval_required="required"))
    assert tickets["gate"].id in tickets["release-1-2-0"].prerequisites


# --- every bundled item is ticketed, asked about or rides along ------


def bundle(lane: Lane, *names: str) -> pathlib.Path:
    """The requirement of a bundle that lists the items *names*, each an item file of its own."""
    lines = []
    for name in names:
        path = lane.project / ("bugs" if name.startswith("BUG") else "priority") / f"{name}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"# {name}\n\n**Severity:** low\n\n## Status\nrunning\n", encoding="utf-8")
        lines.append(f"- {path.name} (`{path}`)")
    return lane.requirement(Status="running", Target_Version=VERSION, Bundled_Items="\n".join(lines))


@pytest.mark.rule("PM-06")
@pytest.mark.parametrize(
    ("tasks", "questions", "left_out"),
    [
        pytest.param(
            [work(1, "fix-logout", goal="Fix BUG-0002.")],
            [],
            [LOGIN, RESET, SPEED],
            id="items no ticket names",
        ),
        pytest.param(
            [],
            [{"item": LOGOUT, "question": "Which page?"}],
            [LOGIN, RESET, SPEED],
            id="only questions, on one item",
        ),
    ],
)
def test_a_plan_that_leaves_bundled_items_out_is_refused_naming_each(
    lane: Lane, tasks: list[dict], questions: list[dict], left_out: list[str]
):
    requirement = bundle(lane, LOGIN, LOGOUT, RESET, SPEED)
    before = lane.snapshot()
    plan = release_plan() | {"tasks": tasks, "needs_operator": questions}
    code, stderr = lane.run(plan, requirement=requirement)
    assert code == 1
    refusal = parse_error_contract(stderr)
    assert refusal["error"] == "materialize.bundled_item_unassigned"
    assert [name for name in (LOGIN, LOGOUT, RESET, SPEED) if name in refusal["message"]] == left_out
    assert lane.snapshot() == before


@pytest.mark.rule("PM-06")
@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"goal": "Fix BUG-0001."}, id="hyphen"),
        pytest.param({"notes": "This is bug_0001."}, id="underscore"),
        pytest.param({"inputs": ["The report of BUG 0001"]}, id="space"),
    ],
)
def test_a_ticket_names_an_item_by_its_id_in_any_spelling_and_field(lane: Lane, fields: dict):
    tickets = lane.materialize(release_plan(work(1, "fix-login", **fields)), requirement=bundle(lane, LOGIN))
    assert "fix-login" in tickets


@pytest.mark.rule("PM-06")
def test_a_question_and_an_accepted_ride_along_cover_their_items(lane: Lane):
    lane.configure("[release]", "bundle_mixing = ride-along")
    plan = release_plan(
        work(1, "fix-login", goal="Fix BUG-0001."),
        needs_operator=[{"item": LOGOUT, "question": "Which page?"}],
        ride_along=[RESET],
    )
    assert "fix-login" in lane.materialize(plan, requirement=bundle(lane, LOGIN, LOGOUT, RESET))


@pytest.mark.rule("PM-06")
def test_a_repeated_ticket_that_names_a_further_item_is_kept(lane: Lane):
    plan = release_plan(work(1, "fix-it", goal="Fix BUG-0001."), work(2, "fix-it", goal="Fix BUG-0002."))
    tickets = lane.materialize(plan, requirement=bundle(lane, LOGIN, LOGOUT))
    assert "BUG-0001" in tickets["fix-it"].section("Goal")
    assert "BUG-0002" in tickets["fix-it-2"].section("Goal")


@pytest.mark.rule("PM-06")
def test_an_item_named_only_by_a_ticket_the_release_replaces_is_refused(lane: Lane):
    """A release has one verify ticket, its own: a plan's TESTER ticket is left out, and its item with it."""
    requirement = bundle(lane, LOGIN, LOGOUT)
    plan = release_plan(
        work(1, "fix-login", goal="Fix BUG-0001."),
        work(2, "check-logout", role="TESTER", goal="Check BUG-0002."),
    )
    before = lane.snapshot()

    code, stderr = lane.run(plan, requirement=requirement)

    assert code == 1
    refusal = parse_error_contract(stderr)
    assert refusal["error"] == "materialize.bundled_item_unassigned"
    assert (LOGOUT in refusal["message"], LOGIN in refusal["message"]) == (True, False)
    assert lane.snapshot() == before


# --- document and feature plans --------------------------------------


def document_plan(**fields) -> dict:
    return {
        "workflow_type": "document",
        "target_version": VERSION,
        "tasks": [],
    } | fields


def in_steps(tickets: dict[str, Ticket], *steps: tuple[str, set[str]]) -> None:
    """Assert the tickets are *steps* of ``(role, slugs)``, each waiting for all the steps before it."""
    assert set(tickets) == set().union(*(slugs for _, slugs in steps))
    before: set[str] = set()
    for role, slugs in steps:
        for slug in slugs:
            assert tickets[slug].section("Role") == role
            assert waits_for(tickets[slug], tickets) == before, slug
        before |= slugs


@pytest.mark.rule("PM-05")
def test_a_document_plan_drafts_each_section_between_its_outline_and_its_end(
    lane: Lane,
):
    tickets = lane.materialize(document_plan(sections=["Setup", "Usage"]))
    in_steps(
        tickets,
        ("CM", {"open-doc"}),
        ("WRITER", {"outline"}),
        ("WRITER", {"section-draft-setup", "section-draft-usage"}),
        ("WRITER", {"integrate"}),
        ("WRITER", {"polish"}),
        ("CM", {"finalize"}),
    )


@pytest.mark.rule("PM-05")
def test_a_document_without_sections_is_one_draft_and_a_named_review_agent_reviews_it(
    lane: Lane,
):
    lane.configure("review_agent = tester")
    in_steps(
        lane.materialize(document_plan()),
        ("CM", {"open-doc"}),
        ("WRITER", {"outline"}),
        ("WRITER", {"draft"}),
        ("WRITER", {"polish"}),
        ("TESTER", {"review"}),
        ("CM", {"finalize"}),
    )


@pytest.mark.rule("PM-05")
def test_sections_whose_titles_start_alike_each_get_a_draft(lane: Lane):
    titles = [
        "How to install the product on Linux",
        "How to install the product on a Mac",
    ]
    tickets = lane.materialize(document_plan(sections=titles))
    drafts = [ticket for slug, ticket in tickets.items() if slug.startswith("section-draft")]
    assert sorted(title for title in titles for ticket in drafts if title in ticket.section("Goal")) == sorted(titles)
    assert {ticket.id for ticket in drafts} == tickets["integrate"].prerequisites


@pytest.mark.rule("PM-05")
def test_a_source_document_that_does_not_exist_refuses_the_plan(lane: Lane):
    before = lane.snapshot()
    code, stderr = lane.run(document_plan(source_documents=["old-handbook"]))
    assert code == 1
    assert "old-handbook" in stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-05")
def test_a_document_requirement_plans_on_an_installed_kanban(installed_root: pathlib.Path, monkeypatch, capsys):
    project = installed_root / "projects" / "handbook"
    (project / "tasks" / "queues").mkdir(parents=True)
    lane = Lane(installed_root, project, monkeypatch, capsys)
    lane.configure()
    requirement = lane.requirement(
        Status="running",
        Target_Version=VERSION,
        Workflow_Type="document",
        Sections="- Setup\n- Usage",
    )
    tickets = lane.materialize({"tasks": []}, requirement=requirement)
    assert {
        "open-doc",
        "section-draft-setup",
        "section-draft-usage",
        "finalize",
    } <= set(tickets)


@pytest.mark.rule("PM-13")
@pytest.mark.parametrize(
    ("plan_name", "brief_name", "named"),
    [
        pytest.param("pier", "harbor", "pier", id="the plan names one"),
        pytest.param(None, "harbor", "harbor", id="the brief names one word"),
        pytest.param(None, "The slug of the document.", "notes", id="the brief holds a sentence"),
        pytest.param(None, None, "notes", id="neither names one"),
        pytest.param("guides/harbor", None, "guides-harbor", id="a slash in the plan's name"),
        pytest.param(None, "guides/harbor", "guides-harbor", id="a slash in the brief's name"),
    ],
)
def test_every_writer_ticket_of_a_document_carries_the_one_artifact_name(
    lane: Lane, plan_name: str | None, brief_name: str | None, named: str
):
    sections = {"Status": "running", "Target_Version": VERSION, "Workflow_Type": "document"}
    if brief_name is not None:
        sections["Artifact_Name"] = brief_name
    plan = document_plan() if plan_name is None else document_plan(artifact_name=plan_name)
    tickets = lane.materialize(plan, requirement=lane.requirement(**sections))
    writers = [ticket for ticket in tickets.values() if ticket.section("Role") == "WRITER"]
    assert writers
    assert {ticket.section("Artifact Name") for ticket in writers} == {named}


@pytest.mark.rule("PM-05")
@pytest.mark.parametrize("source", ["plan", "active RC"])
def test_a_feature_plan_starts_with_its_shared_branch(lane: Lane, source: str):
    plan = {
        "workflow_type": "feature",
        "tasks": [work(1, "add-login"), work(2, "add-logout")],
    }
    if source == "plan":
        plan["source_branch"] = branch = "feature/shared-login"
    else:
        branch = "ai_rc/v1.1.0"
        (lane.project / "release-state.md").write_text("# Release State\n\n## Active RC\nv1.1.0\n", encoding="utf-8")
    tickets = lane.materialize(plan)
    first = [ticket for ticket in tickets.values() if not ticket.prerequisites]
    assert len(first) == 1
    assert branch in first[0].section("Goal")
    others = {slug: ticket for slug, ticket in tickets.items() if ticket is not first[0]}
    assert {"add-login", "add-logout"} <= set(others)
    assert all(first[0].slug in waits_for(ticket, tickets) for ticket in others.values())


@pytest.mark.rule("PM-01", "PM-05")
def test_a_feature_plan_without_a_source_branch_or_active_rc_is_refused(lane: Lane):
    before = lane.snapshot()
    code, stderr = lane.run({"workflow_type": "feature", "tasks": [work(1, "add-login")]})
    assert code == 1
    assert "source_branch" in stderr
    assert lane.snapshot() == before


# --- where each ticket's source branch comes from --------------------


@pytest.mark.rule("PM-09")
def test_outside_a_release_the_plans_source_branch_fills_only_the_tickets_that_lack_one(
    lane: Lane,
):
    smoke = work(1, "smoke", role="TESTER")
    pinned = work(2, "pinned", role="TESTER", source_branch="ai_rc/v1.1.0")
    plan = {
        "workflow_type": "testing-only",
        "target_version": "nightly",
        "tasks": [smoke, pinned],
    }
    tickets = lane.materialize(plan | {"source_branch": "ai_main"})
    branches = {slug: ticket.section("Source Branch") for slug, ticket in tickets.items()}
    assert branches.pop("pinned") == "ai_rc/v1.1.0"
    assert len(branches) == 2
    assert set(branches.values()) == {"ai_main"}


@pytest.mark.rule("PM-09")
def test_a_feature_plan_naming_no_branch_fills_every_ticket_after_the_first_with_the_active_rc(lane: Lane):
    (lane.project / "release-state.md").write_text("# Release State\n\n## Active RC\nv1.1.0\n", encoding="utf-8")
    tickets = lane.materialize({"workflow_type": "feature", "tasks": [work(1, "add-login")]})
    branches = {slug: ticket.section("Source Branch") for slug, ticket in tickets.items() if ticket.prerequisites}
    assert len(branches) == 2
    assert set(branches.values()) == {"ai_rc/v1.1.0"}


@pytest.mark.rule("PM-09")
def test_in_a_release_every_work_ticket_starts_from_the_prefixed_rc_branch(lane: Lane):
    tasks = (
        work(1, "add-login"),
        work(2, "write-guide", role="WRITER"),
        work(3, "add-logout", source_branch=RC_BRANCH),
    )
    tickets = lane.materialize(release_plan(*tasks, source_branch="ai_main"))
    assert {tickets[task["slug"]].section("Source Branch") for task in tasks} == {RC_BRANCH}


@pytest.mark.rule("INBOX-02")
def test_a_plan_cannot_ask_again_what_the_operator_answered(
    two_project_root: pathlib.Path,
) -> None:
    """The next bundle's plan may park an unanswered item, never the one whose entry was answered."""
    ctx = OpsContext(kanban_root=two_project_root)
    project = two_project_root / "projects/project-a"
    (project / "bugs").mkdir()
    answered, unanswered = "BUG-0001-slow-mirror", "BUG-0002-slow-proxy"
    for name in (answered, unanswered):
        (project / "bugs" / f"{name}.md").write_text(f"# {name}\n\n## Status\nneeds-operator\n", encoding="utf-8")
    entry = inbox.write_entry(
        ctx,
        "project-a",
        source=answered,
        question="Which one?",
        meanwhile="Waited.",
        how_to_answer="Name it.",
    )
    inbox.answer_entry(ctx, "project-a", entry.entry_id, "The second mirror.")

    def plan_asking_about(name: str) -> object:
        plan = {"needs_operator": [{"item": name, "question": "Which one?"}]}
        return pm_materialize.check_plan_intake_fields(plan, str(project), str(project / "requirements" / "none.md"))

    assert plan_asking_about(unanswered).needs_operator == [(unanswered, "Which one?")]
    with pytest.raises(pm_materialize.PlanIntakeRefused) as refused:
        plan_asking_about(answered)
    assert refused.value.error == "materialize.needs_operator_answered"


# --- how a workflow's manifest is read -------------------------------


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    "added",
    [
        pytest.param("see the release page\n", id="stray line"),
        pytest.param("[capabilities]\nfinalize = report\n", id="section and key written twice"),
    ],
)
def test_a_flawed_manifest_line_leaves_the_workflows_capabilities_readable(lane: Lane, added: str):
    """Bash reads these files too: the first value of a key wins, a stray line is skipped."""
    lane.workflow("hotfix", "rw", "tag")
    manifest = lane.root / "workflows" / "hotfix" / "workflow.cfg"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("finalize = tag\n", f"finalize = tag\n{added}"), encoding="utf-8")
    assert pm_materialize.load_workflow_capabilities("hotfix", lane.root) == {
        "version_semantics": "semver",
        "git_mode": "rw",
        "finalize": "tag",
        "agents": "pm,coder,writer,tester,cm",
    }


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    "manifest",
    [pytest.param(None, id="no manifest"), pytest.param("[workflow]\nname = hotfix\n", id="no capabilities section")],
)
def test_a_workflow_without_a_capabilities_section_has_no_capabilities(lane: Lane, manifest: str | None):
    folder = lane.root / "workflows" / "hotfix"
    folder.mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        (folder / "workflow.cfg").write_text(manifest, encoding="utf-8")

    assert pm_materialize.load_workflow_capabilities("hotfix", lane.root) == {}
