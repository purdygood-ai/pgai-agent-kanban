"""Tests of team/pgai_agent_kanban/overwatch/resolution_stage.py: which HALT OVERWATCH clears."""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import signal
import subprocess

import pytest
from pgai_agent_kanban import task_status
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import OpsError
from pgai_agent_kanban.overwatch import inbox, resolution_stage
from pgai_agent_kanban.overwatch.block_record import write_block_record
from pgai_agent_kanban.overwatch.fix_rewrite import rewrite_bug_fix_section
from pgai_agent_kanban.overwatch.halt_clearing import halt_after_resume_text
from pgai_agent_kanban.overwatch.halt_provenance import provenance_lines
from pgai_agent_kanban.overwatch.ledger import parse_entries
from pgai_agent_kanban.overwatch.resolution_stage import (
    ResolutionStageOutcome,
    find_latest_tester_task,
    find_rc_task_ids,
    find_tester_report,
    run_resolution_stage,
)
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.ship_policy_sandbox import (
    PROJECT,
    RC_BRANCH,
    VERSION,
    ShipPolicyLane,
    build_lane,
)
from tests.fixtures.two_project import add_registered_project

WRITTEN_AT = "2026-01-15T12:00:00Z"


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of one registered project with no RC open."""
    return add_registered_project(two_project_root, "demo")


def _halt(project: pathlib.Path, writer: str, reason: str, *extra: str) -> pathlib.Path:
    """A HALT the chain wrote: its first line, then the block that names the writer."""
    lines = [
        f"# HALT created by the chain at {WRITTEN_AT}",
        f"# halt-writer: {writer}",
        f"# halt-reason: {reason}",
    ]
    halt = project / "HALT"
    halt.write_text("\n".join([*lines, *extra]) + "\n", encoding="utf-8")
    return halt


def _resolve(project: pathlib.Path) -> None:
    run_resolution_stage(project.name, str(project.parents[1]))


@pytest.mark.rule("HALT-04")
def test_an_operator_halt_is_left_alone(project):
    (project / "HALT").touch()

    _resolve(project)

    assert (project / "HALT").read_bytes() == b""


@pytest.mark.rule("HALT-04", "OVW-12")
@pytest.mark.parametrize("cancelled", [False, True], ids=["rc-still-open", "rc-cancelled"])
def test_a_cm_halt_is_cleared_only_once_its_cause_check_passes(project, cancelled):
    halt = _halt(
        project,
        "cm-release",
        "cm-release.trigger-5.squash-conflict",
        "# halt-trigger: 5",
    )
    if cancelled:
        history = project / "release-state" / "history"
        history.mkdir(parents=True)
        record = {
            "rc": "v1.1.0",
            "outcome": "cancelled",
            "closed_at": "2026-01-15T13:00:00Z",
            "cargo": [],
        }
        (history / "v1.1.0.json").write_text(json.dumps(record), encoding="utf-8")
    else:
        state = project / "release-state.md"
        state.write_text(
            state.read_text(encoding="utf-8").replace("none", "rc/v1.1.0", 1),
            encoding="utf-8",
        )

    _resolve(project)

    assert halt.exists() is not cancelled


@pytest.mark.rule("HALT-04", "OVW-12")
@pytest.mark.parametrize("setting", ["", "halt_after_auto_resume = false", "halt_after_auto_resume = true"])
def test_a_promotion_halt_is_cleared_only_under_auto_resume(project, setting):
    halt = _halt(
        project,
        "halt-after-promotion",
        "HALT-AFTER rc:v1.0.0 auto-promotion: rc (until v1.0.0 shipped)",
    )
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[overwatch]\n{setting}\n")

    _resolve(project)

    assert halt.exists() is not setting.endswith("true")


@pytest.mark.rule("HALT-04", "OVW-12")
def test_a_runaway_halt_is_never_cleared(project):
    halt = _halt(project, "overwatch-runaway", "runaway.releases: 6 releases shipped within 1h")
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[overwatch]\nhalt_after_auto_resume = true\n")
    before = halt.read_bytes()

    _resolve(project)

    assert halt.read_bytes() == before


_TASK = "CODER-20260601-002-open-work"


_CANCEL = "scripts/cm/cancel-rc.sh"


_UNWIND = "scripts/unwind-rc.sh"


_RELEASE = "scripts/cm/release.sh"


def _halted_lane(tmp_path: pathlib.Path, report: str = "trigger-3", *, gated: bool = False) -> ShipPolicyLane:
    """A project whose release stopped on *report* with a HALT on trigger 2.

    The RC has a generated bundle of two bugs and one blocked task. Without a gate the
    stage's answer is cancel-and-rebundle; *gated*, a human approval task keeps the
    matrix out, and the stage decides by lane.
    """
    lane = build_lane(tmp_path, report, None)
    project = lane.project_root
    (project / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {lane.repo}\npush_to_remote = false\n\n"
        "[release]\nmax_rc_retries = 3\noverwatch_resolve = true\n",
        encoding="utf-8",
    )
    (project / "release-state").mkdir()
    (project / "release-state" / f"{VERSION}.json").write_text(
        json.dumps({"rc": VERSION, "attempt": 1, "outcome": "open"}), encoding="utf-8"
    )
    for name in ("BUG-0058-fixture", "BUG-0060-fixture"):
        (project / "bugs" / f"{name}.md").write_text(
            f"# {name}\n\n## Status\nrunning\n\n## Severity\nhigh\n", encoding="utf-8"
        )
    _write_requirements(
        lane,
        "bug-bundle",
        "## Bundled Items\n- BUG-0058 (`bugs/BUG-0058-fixture.md`)\n- BUG-0060 (`bugs/BUG-0060-fixture.md`)\n",
    )
    task = project / "tasks" / _TASK
    task.mkdir()
    (task / "README.md").write_text(
        f"# Task: {_TASK}\n\n## Role\nCODER\n\n## Release Version\n{VERSION}\n",
        encoding="utf-8",
    )
    (task / "status.md").write_text("# Status\n\n## State\nBLOCKED\n\n## Needs Human\nyes\n", encoding="utf-8")
    write_block_record(task / "status.md", "missing_readme", "CODER")
    if gated:
        (project / "tasks" / f"HUMAN-APPROVE-{VERSION}-001").mkdir()
    header = "# HALT created by CM at 2026-06-01T12:00:00Z: ship policy"
    lines = [header, *provenance_lines("cm-release", "ship policy", "2")]
    lane.halt_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lane


def _write_requirements(lane: ShipPolicyLane, name: str, body: str) -> pathlib.Path:
    path = lane.project_root / "requirements" / f"{VERSION}-{name}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"# {VERSION} {name}\n\n## Status\nrunning\n\n{body}", encoding="utf-8")
    return path


def _script(shims: RecordingShims, lane: ShipPolicyLane, script: str, **answer: object) -> Shim:
    """The operator script *script* of the kanban root, answering as given."""
    return shims.add(script, at=lane.root / script, **answer)


def _resolve_g40(lane: ShipPolicyLane) -> ResolutionStageOutcome:
    return run_resolution_stage(PROJECT, str(lane.root))


def _entries(lane: ShipPolicyLane) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=lane.root), PROJECT)


def _section(path: pathlib.Path, heading: str) -> str:
    return task_status.section_value(path.read_bytes().decode("utf-8", "replace"), heading).strip()


def _statuses(lane: ShipPolicyLane) -> dict[str, str]:
    """The state or status of everything the release carries."""
    project = lane.project_root
    found = {path.stem: _section(path, "Status") for path in sorted(project.glob("bugs/BUG-00[56][08]-*.md"))}
    found |= {path.stem: _section(path, "Status") for path in project.glob("requirements/*.md")}
    return found | {_TASK: _section(project / "tasks" / _TASK / "status.md", "State")}


def _decision_events(lane: ShipPolicyLane) -> int:
    text = (lane.project_root / "release-state.md").read_text(encoding="utf-8")
    return text.splitlines().count("## OVERWATCH Decision")


@pytest.mark.rule("OVW-08")
def test_cancel_and_rebundle_runs_the_cancel_script_once_and_returns_the_bundles_items_to_open(
    tmp_path, recording_shims
):
    lane = _halted_lane(tmp_path)
    cancel = _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    assert cancel.calls == [["--project", PROJECT, "--key", VERSION, "--yes"]]
    assert _statuses(lane) == {
        "BUG-0058-fixture": "open",
        "BUG-0060-fixture": "open",
        f"{VERSION}-bug-bundle": "wont-do",
        _TASK: "WONT-DO",
    }
    assert not lane.halt_file.exists()


@pytest.mark.rule("OVW-08")
def test_a_task_the_drill_closes_is_closed_as_the_status_writer_closes_one(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path)
    _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    # A plain rewrite of ## State would leave the request for a human and the open block behind.
    status = lane.project_root / "tasks" / _TASK / "status.md"
    assert _section(status, "State") == "WONT-DO"
    assert _section(status, "Needs Human") == "no"
    ledger = (lane.project_root / "metrics" / "blocked-intervals.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in ledger]
    assert [event["kind"] for event in events if event["source"] == f"task:{_TASK}"] == ["block-start", "block-end"]


@pytest.mark.rule("OVW-08")
def test_cancel_and_rebundle_returns_an_operators_own_requirements_file_to_open(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path)
    (lane.project_root / "requirements" / f"{VERSION}-bug-bundle.md").unlink()
    own = _write_requirements(lane, "add-widget", "## Goal\nAdd the widget.\n")
    _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    assert _section(own, "Status") == "open"


# Bytes that are not UTF-8: a curly quote pasted from a Windows program (0x92) and a stray 0xFF.
_NOT_UTF8 = b"It\x92s slow \xff here.\n"


def _queues(lane: ShipPolicyLane) -> pathlib.Path:
    """The lane's queue folder, with the blocked task's line and both bugs' lines in it."""
    queues = lane.project_root / "tasks" / "queues"
    queues.mkdir()
    (queues / "coder_backlog.md").write_text(f"# coder backlog\n\n- [B] {_TASK}\n", encoding="utf-8")
    (queues / "bug_backlog.md").write_text(
        "# bug backlog\n\n- [x] BUG-0058-fixture\n- [x] BUG-0060-fixture\n", encoding="utf-8"
    )
    return queues


@pytest.mark.rule("OVW-25")
@pytest.mark.parametrize(
    "place",
    [
        pytest.param("bugs/BUG-0058-fixture.md", id="bundled-bug"),
        pytest.param(f"tasks/{_TASK}/README.md", id="task-readme"),
        pytest.param(f"tasks/{_TASK}/status.md", id="task-status"),
        pytest.param("tasks/queues/bug_backlog.md", id="bug-backlog"),
        pytest.param("tasks/queues/coder_backlog.md", id="task-queue"),
    ],
)
def test_a_byte_that_is_not_utf8_in_a_file_of_the_release_does_not_stop_its_recovery(
    tmp_path, recording_shims, place
):
    lane = _halted_lane(tmp_path)
    queues = _queues(lane)
    target = lane.project_root / place
    if target.name == "status.md":
        # Closing the task removes its Block Record, the fixture's last section: the line goes in
        # a section the close keeps, ahead of it, so it is still the file's end once the record is gone.
        head, block_record, tail = target.read_bytes().partition(b"\n## Block Record")
        target.write_bytes(head + b"\n## Summary\n" + _NOT_UTF8 + block_record + tail)
    else:
        target.write_bytes(target.read_bytes() + b"\n" + _NOT_UTF8)
    _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    assert _statuses(lane) == {
        "BUG-0058-fixture": "open",
        "BUG-0060-fixture": "open",
        f"{VERSION}-bug-bundle": "wont-do",
        _TASK: "WONT-DO",
    }
    assert not lane.halt_file.exists()
    assert f"- [x] {_TASK}\n" in (queues / "coder_backlog.md").read_bytes().decode("utf-8", "replace")
    assert target.read_bytes().endswith(b"\n" + _NOT_UTF8)


@pytest.mark.rule("OVW-25")
def test_an_operators_requirements_file_holding_a_byte_that_is_not_utf8_is_returned_to_open_with_it(
    tmp_path, recording_shims
):
    lane = _halted_lane(tmp_path)
    (lane.project_root / "requirements" / f"{VERSION}-bug-bundle.md").unlink()
    own = _write_requirements(lane, "add-widget", "## Goal\nAdd the widget.\n")
    own.write_bytes(own.read_bytes() + _NOT_UTF8)
    _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    assert _section(own, "Status") == "open"
    assert own.read_bytes().endswith(b"## Goal\nAdd the widget.\n" + _NOT_UTF8)
    assert not lane.halt_file.exists()


@pytest.mark.rule("OVW-06")
def test_a_halt_waiting_on_the_operators_answer_gets_one_decision_event_not_one_per_sweep(
    tmp_path,
):
    lane = _halted_lane(tmp_path, gated=True)

    for _ in range(3):
        _resolve_g40(lane)

    assert lane.halt_file.exists()
    assert len(_entries(lane)) == 1
    assert _decision_events(lane) == 1


@pytest.mark.rule("OVW-07")
def test_a_cancel_the_script_refuses_is_asked_once_and_leaves_the_release_as_it_was(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path)
    before = _statuses(lane)
    _script(
        recording_shims,
        lane,
        _CANCEL,
        stderr="LOCKED: the project lock is held\n",
        exit_code=1,
    )

    for _ in range(2):
        _resolve_g40(lane)

    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert "cancel and rebundle" in entry.question
    assert f"{lane.root}/{_CANCEL} --project {PROJECT} --key {VERSION} --yes" in entry.question
    assert f"{lane.root}/scripts/unhalt.sh --project {PROJECT}" in entry.how_to_answer
    assert _statuses(lane) == before
    assert lane.halt_file.exists()


def _forced_ship_lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A release whose finding the operator has declared as intended."""
    lane = _halted_lane(tmp_path, gated=True)
    (lane.project_root / "INTENT.md").write_text(
        f"# Intent\n\n## Entries\n\n- 2026-06-01: {VERSION} (rc/{VERSION}) ships with BUG-0071 open.\n",
        encoding="utf-8",
    )
    return lane


@pytest.mark.rule("OVW-06")
def test_a_forced_ship_the_script_refuses_gets_one_decision_event_not_one_per_sweep(tmp_path, recording_shims):
    lane = _forced_ship_lane(tmp_path)
    _script(recording_shims, lane, _RELEASE, stderr="refused\n", exit_code=1)

    for _ in range(3):
        _resolve_g40(lane)

    assert _decision_events(lane) == 1


@pytest.mark.rule("OVW-07")
def test_a_forced_ship_the_script_refuses_is_asked_in_one_inbox_entry(tmp_path, recording_shims):
    lane = _forced_ship_lane(tmp_path)
    _script(recording_shims, lane, _RELEASE, stderr="refused\n", exit_code=1)

    for _ in range(2):
        _resolve_g40(lane)

    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert "refused" in entry.question
    assert f"{lane.root}/scripts/unhalt.sh --project {PROJECT}" in entry.question + entry.how_to_answer


@pytest.mark.rule("OVW-06")
def test_a_forced_ship_is_tried_again_and_ships_once_its_refusal_is_fixed(tmp_path, recording_shims):
    lane = _forced_ship_lane(tmp_path)
    _script(recording_shims, lane, _RELEASE, stderr="refused\n", exit_code=1)
    _resolve_g40(lane)

    _script(recording_shims, lane, _RELEASE)
    _resolve_g40(lane)

    assert (_decision_events(lane), lane.halt_file.exists()) == (2, False)


@pytest.mark.rule("OVW-06")
def test_a_forced_ship_that_succeeds_records_one_event_clears_the_halt_and_asks_nothing(tmp_path, recording_shims):
    lane = _forced_ship_lane(tmp_path)
    _script(recording_shims, lane, _RELEASE)

    _resolve_g40(lane)

    assert (_decision_events(lane), lane.halt_file.exists(), _entries(lane)) == (1, False, ())


@pytest.mark.rule("OVW-06")
def test_a_forced_ship_refused_under_a_new_halt_of_the_same_release_gets_its_own_event(tmp_path, recording_shims):
    lane = _forced_ship_lane(tmp_path)
    _script(recording_shims, lane, _RELEASE, stderr="refused\n", exit_code=1)
    _resolve_g40(lane)
    later = lane.halt_file.stat().st_mtime + 5
    os.utime(lane.halt_file, (later, later))  # the operator cleared the HALT and a new one was written

    _resolve_g40(lane)

    assert (_decision_events(lane), len(_entries(lane))) == (2, 1)


# --- a HALT OVERWATCH decided to clear and could not remove -----------------------

_PROMOTION_REASON = "HALT-AFTER rc:v1.0.0 auto-promotion: rc (until v1.0.0 shipped)"

#: How the removal is stopped: a backups folder OVERWATCH cannot write, or an unhalt that refuses.
_REMOVAL_STOPS = [
    pytest.param(
        "backup",
        id="backup-not-written",
        marks=pytest.mark.skipif(os.geteuid() == 0, reason="root writes a folder whatever its mode"),
    ),
    pytest.param("delete", id="halt-not-deleted"),
]


@pytest.fixture
def stop_removal(monkeypatch):
    """Stop every HALT removal in *project_root*, *how* the parameter says; returns what lets it through again."""
    undo: list = []

    def stop(project_root: pathlib.Path, how: str):
        if how == "backup":
            # Every folder already under backups is closed too: a per-second folder an earlier backup made
            # in this same second is where the HALT's backup would otherwise land.
            backups = project_root / "overwatch" / "backups"
            backups.mkdir(parents=True, exist_ok=True)
            folders = [backups, *(path for path in backups.rglob("*") if path.is_dir())]
            for folder in folders:
                folder.chmod(0o555)

            def reopen() -> None:
                for folder in folders:
                    folder.chmod(0o755)

            undo.append(reopen)
        else:
            original = resolution_stage.unhalt

            def refuse(ctx, project_name):
                raise OpsError(f"unhalt: could not remove {project_root / 'HALT'}: [Errno 13] Permission denied")

            monkeypatch.setattr(resolution_stage, "unhalt", refuse)
            undo.append(lambda: monkeypatch.setattr(resolution_stage, "unhalt", original))
        return lambda: undo.pop()()

    yield stop
    while undo:
        undo.pop()()


def _promotion_halt(project: pathlib.Path) -> pathlib.Path:
    """A completed HALT-AFTER drain under halt_after_auto_resume = true."""
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[overwatch]\nhalt_after_auto_resume = true\n")
    _halt(project, "halt-after-promotion", _PROMOTION_REASON)
    return project


def _resolved_cm_halt(project: pathlib.Path) -> pathlib.Path:
    """A HALT the release step wrote whose RC has since been cancelled: its cause check passes."""
    _halt(project, "cm-release", "cm-release.trigger-5.squash-conflict", "# halt-trigger: 5")
    history = project / "release-state" / "history"
    history.mkdir(parents=True)
    record = {"rc": "v1.1.0", "outcome": "cancelled", "closed_at": "2026-01-15T13:00:00Z", "cargo": []}
    (history / "v1.1.0.json").write_text(json.dumps(record), encoding="utf-8")
    return project


def _landed_forced_ship(tmp_path: pathlib.Path) -> pathlib.Path:
    """A forced ship of the lane's release that landed before its sweep cleared the HALT."""
    lane = _forced_ship_lane(tmp_path)
    project = lane.project_root
    (project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n\n"
        f"## Last Released\n{VERSION}\n",
        encoding="utf-8",
    )
    started = resolution_stage._utc_stamp()
    (project / "overwatch").mkdir(exist_ok=True)
    (project / "overwatch" / "resolving.md").write_text(
        f"lane: B\nattempt: 1\nversion: {VERSION}\nstarted_at: {started}\n", encoding="utf-8"
    )
    return project


_UNREMOVABLE_HALTS = [
    pytest.param(lambda project, tmp_path: _promotion_halt(project), "rc:v1.0.0", id="halt-after-promotion"),
    pytest.param(lambda project, tmp_path: _resolved_cm_halt(project), None, id="release-step-cause-resolved"),
    pytest.param(lambda project, tmp_path: _landed_forced_ship(tmp_path), f"rc:{VERSION}", id="landed-forced-ship"),
]


def _sweep(project: pathlib.Path) -> ResolutionStageOutcome:
    return run_resolution_stage(project.name, str(project.parents[1]))


def _open_entries(project: pathlib.Path) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=project.parents[1]), project.name)


def _events_in(project: pathlib.Path) -> int:
    return (project / "release-state.md").read_text(encoding="utf-8").splitlines().count("## OVERWATCH Decision")


@pytest.mark.rule("OVW-07", "OVW-06")
@pytest.mark.parametrize("how", _REMOVAL_STOPS)
@pytest.mark.parametrize(("build", "source"), _UNREMOVABLE_HALTS)
def test_a_halt_that_cannot_be_removed_is_asked_about_once_and_recorded_once(
    project, tmp_path, stop_removal, build, source, how
):
    halted = build(project, tmp_path)
    stop_removal(halted, how)

    outcomes = [_sweep(halted) for _ in range(3)]

    assert (halted / "HALT").exists()
    assert _events_in(halted) == 1
    (entry,) = _open_entries(halted)
    assert source is None or entry.source == source
    assert "Permission denied" in entry.question
    assert str(halted / "HALT") in entry.question
    assert {outcome.inbox_entry_id for outcome in outcomes} == {entry.entry_id}


@pytest.mark.rule("OVW-07")
@pytest.mark.parametrize("how", _REMOVAL_STOPS)
@pytest.mark.parametrize(("build", "source"), _UNREMOVABLE_HALTS)
def test_a_halt_that_could_not_be_removed_is_cleared_by_the_next_sweep_once_it_can_be(
    project, tmp_path, stop_removal, build, source, how
):
    halted = build(project, tmp_path)
    let_through = stop_removal(halted, how)
    _sweep(halted)
    (asked,) = _open_entries(halted)

    let_through()
    _sweep(halted)

    assert not (halted / "HALT").exists()
    assert asked.entry_id in {entry.entry_id for entry in _open_entries(halted)}


@pytest.mark.rule("OVW-06")
def test_a_new_halt_of_the_same_release_that_cannot_be_removed_gets_its_own_event(project, stop_removal):
    halted = _promotion_halt(project)
    stop_removal(halted, "delete")
    _sweep(halted)
    later = (halted / "HALT").stat().st_mtime + 5
    os.utime(halted / "HALT", (later, later))  # the operator cleared the HALT and the promotion wrote a new one

    _sweep(halted)

    assert (_events_in(halted), len(_open_entries(halted))) == (2, 1)


@pytest.mark.rule("OVW-06")
def test_a_halt_cleared_at_the_first_try_gets_one_event_and_only_the_resume_entry(project):
    halted = _promotion_halt(project)

    _sweep(halted)

    assert not (halted / "HALT").exists()
    assert _events_in(halted) == 1
    assert [entry.question for entry in _open_entries(halted)] == [halt_after_resume_text("v1.0.0")]


@pytest.mark.rule("OVW-02")
def test_a_halt_the_operator_replaced_after_the_decision_stays_and_asks_nothing(project, monkeypatch, stop_removal):
    halted = _promotion_halt(project)
    stop_removal(halted, "delete")

    def operator_replaces_the_halt(kanban_root, project_name):
        (halted / "HALT").write_text("", encoding="utf-8")
        return True

    monkeypatch.setattr(resolution_stage, "resolve_halt_after_auto_resume", operator_replaces_the_halt)

    _sweep(halted)

    assert (halted / "HALT").read_bytes() == b""
    assert _open_entries(halted) == ()


@pytest.mark.rule("OVW-07")
def test_a_halt_that_cannot_be_removed_in_a_project_without_a_release_state_file_creates_none(project, stop_removal):
    halted = _promotion_halt(project)
    (halted / "release-state.md").unlink()
    stop_removal(halted, "delete")

    for _ in range(3):
        _sweep(halted)

    assert not (halted / "release-state.md").exists()
    assert len(_open_entries(halted)) == 1


def _cancel_clears_active_rc(lane: ShipPolicyLane) -> str:
    """A cancel-rc.sh body that sets Active RC to none, as the real cancel does."""
    return f"sed -i 's/^{VERSION}$/none/' {shlex.quote(str(lane.project_root / 'release-state.md'))}"


@pytest.mark.rule("OVW-07", "OVW-06")
@pytest.mark.parametrize("how", _REMOVAL_STOPS)
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda tmp_path: _cancel_lane(tmp_path), id="cancel-and-rebundle"),
        pytest.param(lambda tmp_path: _unwind_lane(tmp_path), id="regression-recovery"),
    ],
)
def test_a_drill_whose_halt_cannot_be_removed_is_asked_about_once_and_recorded_once(
    tmp_path, recording_shims, stop_removal, build, how
):
    lane = build(tmp_path)
    _opened_at(lane)
    _script(recording_shims, lane, _UNWIND)
    cancel = _script(recording_shims, lane, _CANCEL, body=_cancel_clears_active_rc(lane))
    stop_removal(lane.project_root, how)

    for _ in range(3):
        _resolve_g40(lane)

    assert len(cancel.calls) == 3  # every sweep tries again
    assert lane.halt_file.exists()
    assert _decision_events(lane) == 1
    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert "Permission denied" in entry.question


def _release_lands(lane: ShipPolicyLane) -> str:
    """A cm/release.sh body that closes the RC as the real release does: Active RC none, Last Released set."""
    state = shlex.quote(str(lane.project_root / "release-state.md"))
    return f"sed -i 's/^{VERSION}$/none/' {state}\nprintf '\\n## Last Released\\n%s\\n' {VERSION} >> {state}"


@pytest.mark.rule("OVW-07", "OVW-06")
@pytest.mark.parametrize("how", _REMOVAL_STOPS)
def test_a_forced_ship_that_lands_while_its_halt_cannot_be_removed_is_asked_once_and_tried_again(
    tmp_path, recording_shims, stop_removal, how
):
    lane = _forced_ship_lane(tmp_path)
    release = _script(recording_shims, lane, _RELEASE, body=_release_lands(lane))
    let_through = stop_removal(lane.project_root, how)

    outcomes = [_resolve_g40(lane) for _ in range(3)]

    assert len(release.calls) == 1  # the ship landed once; later sweeps do not ship it again
    assert all("Permission denied" in " ".join(outcome.action_errors) for outcome in outcomes)  # each tried
    assert lane.halt_file.exists()
    assert _decision_events(lane) == 1
    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert "Permission denied" in entry.question

    let_through()
    _resolve_g40(lane)

    assert (lane.halt_file.exists(), len(release.calls)) == (False, 1)


def _hand_made_commit(lane: ShipPolicyLane, how: str) -> str:
    """Put an operator's hotfix on the RC branch of *lane*'s dev tree, *how* it reaches it; the hotfix commit."""
    git = ("git", "-C", str(lane.repo))

    def run(*args: str) -> str:
        return subprocess.run([*git, *args], capture_output=True, text=True, check=True).stdout.strip()

    run("checkout", "-q", "-b", "hotfix-login", RC_BRANCH)
    (lane.repo / "hotfix.txt").write_text("fix\n", encoding="utf-8")
    run("add", "hotfix.txt")
    run("commit", "-q", "-m", "Fix the login crash")
    hotfix = run("rev-parse", "HEAD")
    run("checkout", "-q", RC_BRANCH)
    if how == "merged":
        run("merge", "-q", "--no-ff", "-m", "Merge pull request #12 from acme/hotfix-login", "hotfix-login")
    else:
        run("merge", "-q", "--ff-only", "hotfix-login")
    run("branch", "-q", "-D", "hotfix-login")
    return hotfix


@pytest.mark.rule("OVW-20")
@pytest.mark.parametrize("how", ["direct", "merged"])
def test_a_hotfix_on_the_rc_branch_stops_the_cancel_and_the_halt_stays(tmp_path, recording_shims, how):
    lane = _halted_lane(tmp_path)
    _hand_made_commit(lane, how)
    cancel = _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    assert cancel.calls == []
    assert lane.halt_file.exists()


@pytest.mark.rule("OVW-20")
@pytest.mark.parametrize("how", ["direct", "merged"])
def test_the_regression_recovery_keeps_a_hotfix_on_one_abandoned_branch(tmp_path, recording_shims, how):
    lane = _unwind_lane(tmp_path)
    hotfix = _hand_made_commit(lane, how)
    for script in (_UNWIND, _CANCEL):
        _script(recording_shims, lane, script)

    _resolve_g40(lane)

    git = ("git", "-C", str(lane.repo))
    kept = subprocess.run([*git, "branch", "--list", "abandoned/*"], capture_output=True, text=True, check=True)
    (branch,) = kept.stdout.split()
    holds = subprocess.run([*git, "merge-base", "--is-ancestor", hotfix, branch], capture_output=True)
    assert holds.returncode == 0


def _alive(pid: int) -> bool:
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(") ", 1)[-1][0] != "Z"


def _cancel_lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    return _halted_lane(tmp_path)


def _unwind_lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A release whose regression came from a bug it fixed, with the new fix direction already written."""
    lane = _halted_lane(tmp_path, "trigger-2", gated=True)
    rewrite_bug_fix_section(
        str(lane.project_root / "bugs" / "BUG-0058-fixture.md"),
        forbidden_approach="Collect in every worker.",
        correct_direction="Collect once.",
        ground_truth_refs=["scripts/run.sh"],
        kanban_root=str(lane.root),
        project_name=PROJECT,
    )
    return lane


@pytest.mark.rule("CFG-02")
def test_a_stray_line_in_the_config_leaves_the_dev_tree_known_to_the_recovery(tmp_path, recording_shims):
    lane = _unwind_lane(tmp_path)
    with (lane.project_root / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("this line is not a setting\n")
    git = ("git", "-C", str(lane.repo))
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "made by hand"], check=True)
    for script in (_UNWIND, _CANCEL):
        _script(recording_shims, lane, script)

    _resolve_g40(lane)

    # The recovery keeps a commit made by hand on a branch of the dev tree the config names.
    kept = subprocess.run([*git, "branch", "--list", "abandoned/*"], capture_output=True, text=True, check=True)
    assert len(kept.stdout.split()) == 1


@pytest.mark.rule("OVW-09")
@pytest.mark.parametrize(
    ("script", "build"),
    [
        pytest.param(_CANCEL, _cancel_lane, id="cancel"),
        pytest.param(_UNWIND, _unwind_lane, id="unwind"),
        pytest.param(_RELEASE, _forced_ship_lane, id="forced-ship"),
    ],
)
def test_a_script_past_the_time_limit_is_stopped_with_its_children_and_recorded_as_failed(
    tmp_path, recording_shims, script, build
):
    lane = build(tmp_path)
    (lane.root / "kanban.cfg").write_text("[overwatch]\nverb_timeout_seconds = 1\n", encoding="utf-8")
    pids_file = tmp_path / "pids"
    hang = f"tail -f /dev/null &\necho $$ $! > '{pids_file}'\nwait"
    _script(recording_shims, lane, script, body=hang)

    outcome = _resolve_g40(lane)

    pids = [int(pid) for pid in pids_file.read_text(encoding="utf-8").split()]
    try:
        wait_until(
            lambda: not any(map(_alive, pids)),
            limit=3,
            what="the end of the script and its child",
        )
    finally:
        for pid in filter(_alive, pids):
            os.kill(pid, signal.SIGKILL)
    assert "overwatch.verb-timeout" in " ".join(outcome.action_errors)
    assert "overwatch.verb-timeout" in (lane.project_root / "release-state.md").read_text(encoding="utf-8")
    assert lane.halt_file.exists()


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize("state", ["BLOCKED", "BACKLOG"])
def test_a_zero_progress_halt_is_cleared_only_once_its_task_is_reset(project, state):
    halt = _halt(project, "zero-progress-cap", f"{_TASK} made no progress")
    status = project / "tasks" / _TASK / "status.md"
    status.parent.mkdir(parents=True)
    status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")

    _resolve(project)

    assert halt.exists() is (state == "BLOCKED")


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    ("trigger", "resolved"),
    [
        pytest.param("2", True, id="a-row-that-resolves"),
        pytest.param("5", False, id="a-row-that-waits"),
        pytest.param(None, False, id="no-trigger-named"),
    ],
)
def test_a_cm_halt_whose_cause_stands_is_resolved_or_left_for_the_operator_by_its_row(
    tmp_path, recording_shims, trigger, resolved
):
    lane = _halted_lane(tmp_path)
    header = "# HALT created by CM at 2026-06-01T12:00:00Z: stopped"
    lines = [header, *provenance_lines("cm-release", "stopped", trigger)]
    lane.halt_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = lane.halt_file.read_bytes()
    cancel = _script(recording_shims, lane, _CANCEL)

    _resolve_g40(lane)

    if resolved:
        assert len(cancel.calls) == 1
        assert not lane.halt_file.exists()
    else:
        assert cancel.calls == []
        assert lane.halt_file.read_bytes() == before


@pytest.mark.rule("HALT-04")
def test_a_chain_halt_beside_an_operators_root_halt_is_left_alone(project):
    halt = _halt(project, "zero-progress-cap", f"{_TASK} made no progress")
    status = project / "tasks" / _TASK / "status.md"
    status.parent.mkdir(parents=True)
    status.write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")  # its cause check passes
    root_halt = project.parents[1] / "HALT"
    root_halt.touch()
    before = halt.read_bytes()

    _resolve(project)

    assert (halt.read_bytes(), root_halt.read_bytes()) == (before, b"")


@pytest.mark.rule("HALT-04")
def test_a_promotion_halt_whose_drain_is_not_complete_is_kept_under_auto_resume(project):
    halt = _halt(
        project,
        "halt-after-promotion",
        "HALT-AFTER rc:v1.0.0 auto-promotion: rc (until v1.0.0 shipped)",
    )
    (project / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")
    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[overwatch]\nhalt_after_auto_resume = true\n")

    _resolve(project)

    assert halt.exists()


@pytest.mark.rule("HALT-04")
def test_a_halt_edited_while_the_cancel_runs_is_kept(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path)
    cancel = _script(recording_shims, lane, _CANCEL, body=f"echo 'keep this stopped' >> '{lane.halt_file}'")

    _resolve_g40(lane)

    assert len(cancel.calls) == 1
    assert lane.halt_file.read_text(encoding="utf-8").endswith("\nkeep this stopped\n")


@pytest.mark.rule("OVW-07")
def test_a_recovery_without_its_fix_rewrite_runs_nothing_and_is_asked_once(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path, "trigger-2", gated=True)
    before = _statuses(lane)
    scripts = [_script(recording_shims, lane, script) for script in (_UNWIND, _CANCEL)]

    for _ in range(2):
        _resolve_g40(lane)

    assert [script.calls for script in scripts] == [[], []]
    assert (_statuses(lane), lane.halt_file.exists()) == (before, True)
    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert f"{lane.root}/scripts/overwatch-attach-fix-rewrite.sh" in entry.question
    assert "BUG-0058" in entry.question


@pytest.mark.rule("OVW-07")
def test_a_recovery_stopped_by_a_refused_unwind_goes_no_further_and_is_asked_once(tmp_path, recording_shims):
    lane = _unwind_lane(tmp_path)
    state = lane.project_root / "release-state.md"
    opened = "## RC Opened At\n"
    text = state.read_text(encoding="utf-8")
    state.write_text(text.replace(f"{opened}none", f"{opened}2026-06-01T10:00:00Z"), encoding="utf-8")
    before = _statuses(lane)
    _script(recording_shims, lane, _UNWIND, stderr="LOCKED: the project lock is held\n", exit_code=1)
    cancel = _script(recording_shims, lane, _CANCEL)

    for _ in range(2):
        _resolve_g40(lane)

    assert cancel.calls == []
    assert (_statuses(lane), lane.halt_file.exists()) == (before, True)
    (entry,) = _entries(lane)
    assert entry.source == f"rc:{VERSION}"
    assert "unwind-rc.sh" in entry.question
    assert f"{lane.root}/scripts/unhalt.sh --project {PROJECT}" in entry.how_to_answer


@pytest.mark.rule("OVW-08")
def test_a_second_halt_on_the_same_regression_is_asked_about_and_not_recovered_again(tmp_path, recording_shims):
    lane = _unwind_lane(tmp_path)
    unwind, cancel = (_script(recording_shims, lane, script) for script in (_UNWIND, _CANCEL))
    bundle = lane.project_root / "requirements" / f"{VERSION}-bug-bundle.md"
    stopped = {path: path.read_bytes() for path in (lane.halt_file, bundle)}
    _resolve_g40(lane)
    assert (len(unwind.calls), len(cancel.calls), lane.halt_file.exists()) == (1, 1, False)
    for path, content in stopped.items():
        path.write_bytes(content)

    _resolve_g40(lane)

    assert (len(unwind.calls), len(cancel.calls), lane.halt_file.exists()) == (1, 1, True)
    (entry,) = _entries(lane)
    assert "BUG-0058" in entry.question


# --- a recovery stopped after it deleted the RC branch ---------------------------


def _rc_branch_git(lane: ShipPolicyLane) -> str:
    """The real git, run in *lane*'s dev tree, as a shim body writes it."""
    return f"{shlex.quote(real_command('git'))} -C {shlex.quote(str(lane.repo))}"


def _delete_rc_branch(lane: ShipPolicyLane) -> None:
    """Delete the RC branch of *lane*'s dev tree, with the dev tree on main, as the cancel and the unwind do."""
    for args in (("checkout", "-q", "main"), ("branch", "-q", "-D", RC_BRANCH)):
        subprocess.run(["git", "-C", str(lane.repo), *args], check=True, capture_output=True)


def _fails_once(lane: ShipPolicyLane, tmp_path: pathlib.Path, *, deletes_the_branch: bool) -> str:
    """A script body whose first call fails, first deleting the RC branch when told; later calls succeed."""
    once = shlex.quote(str(tmp_path / "failed-once"))
    git = _rc_branch_git(lane)
    delete = f"{git} checkout -q main\n{git} branch -q -D {RC_BRANCH}\n" if deletes_the_branch else ""
    return f"[ -e {once} ] && exit 0\ntouch {once}\n{delete}echo 'No space left on device' >&2\nexit 1"


def _ledger_ids(lane: ShipPolicyLane) -> list[str]:
    return [entry["entry_id"] for entry in parse_entries(str(lane.project_root / "auto-resolutions.md"))]


def _opened_at(lane: ShipPolicyLane) -> None:
    """Give the lane's RC the open time open-rc.sh records."""
    state = lane.project_root / "release-state.md"
    opened = "## RC Opened At\n"
    text = state.read_text(encoding="utf-8")
    state.write_text(text.replace(f"{opened}none", f"{opened}2026-06-01T10:00:00Z"), encoding="utf-8")


@pytest.mark.rule("OVW-26", "OVW-07")
@pytest.mark.parametrize(
    ("deleted_by", "inbox_says"),
    [
        pytest.param(
            "the-cancel", f"the RC branch {RC_BRANCH} is deleted; Active RC still reads {VERSION}", id="cancel"
        ),
        pytest.param("hand", "the RC cancel did not run, so nothing was changed", id="by-hand-after"),
        pytest.param(None, "the RC cancel did not run, so nothing was changed", id="branch-kept"),
    ],
)
def test_a_cancel_stopped_after_the_branch_delete_is_finished_by_the_next_sweep_under_its_entry(
    tmp_path, recording_shims, deleted_by, inbox_says
):
    lane = _halted_lane(tmp_path)
    body = _fails_once(lane, tmp_path, deletes_the_branch=deleted_by == "the-cancel")
    cancel = _script(recording_shims, lane, _CANCEL, body=body)

    first = _resolve_g40(lane)
    (entry,) = _entries(lane)
    if deleted_by == "hand":
        _delete_rc_branch(lane)
    second = _resolve_g40(lane)

    assert first.status == "declined"
    assert inbox_says in entry.question
    assert (deleted_by != "the-cancel") == ("nothing was changed" in entry.question)
    assert (second.status, second.ledger_entry_id) == ("executed", first.ledger_entry_id)
    assert _ledger_ids(lane) == [first.ledger_entry_id]
    assert len(cancel.calls) == 2
    assert _statuses(lane) == {
        "BUG-0058-fixture": "open",
        "BUG-0060-fixture": "open",
        f"{VERSION}-bug-bundle": "wont-do",
        _TASK: "WONT-DO",
    }
    assert not lane.halt_file.exists()


@pytest.mark.rule("OVW-26")
def test_a_lane_a_recovery_stopped_after_the_branch_delete_is_continued_by_the_next_sweep(tmp_path, recording_shims):
    lane = _unwind_lane(tmp_path)
    _opened_at(lane)
    unwind = _script(recording_shims, lane, _UNWIND, body=_fails_once(lane, tmp_path, deletes_the_branch=True))
    cancel = _script(recording_shims, lane, _CANCEL)

    first = _resolve_g40(lane)
    second = _resolve_g40(lane)

    assert (len(unwind.calls), len(cancel.calls)) == (2, 1)
    assert second.status == "executed"
    assert "Lane A recovery drill executed" in second.reason
    assert _ledger_ids(lane) == [first.ledger_entry_id] == [second.ledger_entry_id]
    assert not (lane.project_root / "requirements" / f"{VERSION}-bug-bundle.md").exists()
    assert not lane.halt_file.exists()


@pytest.mark.rule("OVW-26")
def test_a_lane_a_recovery_of_an_operators_file_stopped_after_the_branch_delete_returns_the_file_to_open(
    tmp_path, recording_shims
):
    lane = _unwind_lane(tmp_path)
    _opened_at(lane)
    (lane.project_root / "requirements" / f"{VERSION}-bug-bundle.md").unlink()
    own = _write_requirements(
        lane,
        "add-widget",
        "## Goal\nAdd the widget.\n\n## Bundled Items\n- BUG-0058 (`bugs/BUG-0058-fixture.md`) — ride-along\n",
    )
    _script(recording_shims, lane, _CANCEL, body=_fails_once(lane, tmp_path, deletes_the_branch=True))

    first = _resolve_g40(lane)
    _resolve_g40(lane)

    assert own.exists()
    assert _section(own, "Status") == "open"
    assert _section(lane.project_root / "bugs" / "BUG-0058-fixture.md", "Status") == "open"
    assert _ledger_ids(lane) == [first.ledger_entry_id]
    assert not lane.halt_file.exists()


@pytest.mark.rule("OVW-26")
def test_an_rc_branch_gone_with_no_entry_of_the_halt_is_declined_and_nothing_is_changed(tmp_path, recording_shims):
    lane = _halted_lane(tmp_path)
    _delete_rc_branch(lane)
    before = (_statuses(lane), lane.halt_file.read_bytes(), (lane.project_root / "release-state.md").read_bytes())
    cancel = _script(recording_shims, lane, _CANCEL)

    outcome = _resolve_g40(lane)

    assert outcome.status == "declined"
    assert outcome.reason.startswith("resolution matrix error")
    assert cancel.calls == []
    assert (
        _statuses(lane),
        lane.halt_file.read_bytes(),
        (lane.project_root / "release-state.md").read_bytes(),
    ) == before
    assert not (lane.project_root / "auto-resolutions.md").exists()


@pytest.mark.rule("OVW-26")
@pytest.mark.parametrize(
    ("halted", "more_tasks", "listings"),
    [
        pytest.param(True, 0, 1, id="halted"),
        pytest.param(True, 50, 1, id="halted-with-50-more-tasks"),
        pytest.param(False, 0, 0, id="no-halt"),
    ],
)
def test_the_branch_check_costs_one_git_branch_listing_per_sweep_of_a_halted_project(
    tmp_path, recording_shims, monkeypatch, halted, more_tasks, listings
):
    lane = _halted_lane(tmp_path)
    for number in range(more_tasks):
        folder = lane.project_root / "tasks" / f"CODER-20260601-{100 + number:03d}-more-work"
        folder.mkdir()
        (folder / "README.md").write_text(f"## Release Version\n{VERSION}\n", encoding="utf-8")
        (folder / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    if not halted:
        lane.halt_file.unlink()
    _script(recording_shims, lane, _CANCEL)
    git = recording_shims.add("git", passthrough=True)
    monkeypatch.setenv("PATH", f"{recording_shims.bin_dir}{os.pathsep}{os.environ['PATH']}")

    _resolve_g40(lane)

    listed = [call[call.index("branch") :] for call in git.calls if "branch" in call and "--list" in call]
    assert listed == [["branch", "--list", RC_BRANCH]] * listings


# --- which tasks belong to the halted release --------------------------------


def _release_task(tasks: pathlib.Path, task_id: str, release: str | None, body: str, state: str = "DONE") -> None:
    """A task folder whose README names *release* (no field when None) above *body*, with a report."""
    folder = tasks / task_id
    (folder / "artifacts").mkdir(parents=True)
    field = "" if release is None else f"## Release Version\n{release}\n\n"
    (folder / "README.md").write_text(f"# Task\n\n{field}{body}\n", encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    (folder / "artifacts" / "report.md").write_text("# TESTER Report\n", encoding="utf-8")


def _tester_task_found(finder, tasks: pathlib.Path, version: str) -> str | None:
    found = finder(str(tasks), version)
    return pathlib.Path(found).parents[1].name if finder is find_tester_report and found else found


@pytest.mark.rule("OVW-24")
@pytest.mark.parametrize("finder", [find_tester_report, find_latest_tester_task])
def test_a_tester_task_of_another_release_is_never_read_for_the_halted_one(tmp_path, finder):
    _release_task(tmp_path, "TESTER-20261220-001-verify", "v1.0.1", "## Goal\nVerify the release.")
    _release_task(tmp_path, "TESTER-20261226-990-verify", "v1.0.2", "## Goal\nCompare with v1.0.1.")
    _release_task(tmp_path, "TESTER-20261227-001-verify", "v1.0.10", "## Goal\nVerify ai_rc/v1.0.10.")

    assert _tester_task_found(finder, tmp_path, "v1.0.1") == "TESTER-20261220-001-verify"


@pytest.mark.rule("OVW-24")
@pytest.mark.parametrize("finder", [find_tester_report, find_latest_tester_task])
@pytest.mark.parametrize("release", [None, "none"], ids=["no-field", "none"])
def test_a_tester_task_that_names_no_release_counts_when_it_mentions_the_version(tmp_path, finder, release):
    _release_task(tmp_path, "TESTER-20261220-001-verify", release, "## Inputs\n- ai_rc/v1.0.1")

    assert _tester_task_found(finder, tmp_path, "v1.0.1") == "TESTER-20261220-001-verify"


@pytest.mark.rule("OVW-25")
@pytest.mark.parametrize("finder", [find_tester_report, find_latest_tester_task])
def test_a_tester_task_whose_readme_holds_a_byte_that_is_not_utf8_is_still_found(tmp_path, finder):
    _release_task(tmp_path, "TESTER-20261220-001-verify", "v1.0.1", "## Goal\nVerify the release.")
    readme = tmp_path / "TESTER-20261220-001-verify" / "README.md"
    readme.write_bytes(readme.read_bytes() + _NOT_UTF8)

    assert _tester_task_found(finder, tmp_path, "v1.0.1") == "TESTER-20261220-001-verify"


@pytest.mark.rule("OVW-25")
def test_an_open_task_whose_readme_holds_a_byte_that_is_not_utf8_is_in_its_releases_task_set(tmp_path):
    _release_task(tmp_path, "CODER-20261220-001-build", "v1.0.1", "## Goal\nBuild.", state="BACKLOG")
    _release_task(tmp_path, "CODER-20261220-002-other", "v1.2.0", "## Goal\nBuild.", state="BACKLOG")
    for task_id in ("CODER-20261220-001-build", "CODER-20261220-002-other"):
        readme = tmp_path / task_id / "README.md"
        readme.write_bytes(readme.read_bytes() + _NOT_UTF8)

    assert find_rc_task_ids(str(tmp_path), "v1.0.1") == ["CODER-20261220-001-build"]


@pytest.mark.rule("OVW-24")
def test_an_open_task_of_another_release_that_mentions_the_version_is_not_in_its_task_set(tmp_path):
    _release_task(tmp_path, "CODER-20261220-001-build", "v1.0.1", "## Goal\nBuild.", state="BACKLOG")
    _release_task(tmp_path, "CODER-20261220-002-later", "v1.2.0", "## Goal\nRevisit v1.0.1.", state="BACKLOG")
    _release_task(tmp_path, "CODER-20261220-003-old", None, "## Goal\nFix v1.0.1.", state="WORKING")

    assert find_rc_task_ids(str(tmp_path), "v1.0.1") == ["CODER-20261220-001-build", "CODER-20261220-003-old"]
