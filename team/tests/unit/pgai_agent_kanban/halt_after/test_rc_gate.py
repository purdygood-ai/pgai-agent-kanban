"""Tests of team/pgai_agent_kanban/halt_after/rc_gate.py: when a HALT-AFTER may become a HALT."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.halt_after.rc_gate import RcGateOutcome, evaluate
from pgai_agent_kanban.halt_after.token import parse_token
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.write import halt_after


@pytest.fixture
def project(minimal_kanban_root: pathlib.Path) -> pathlib.Path:
    """One project's folder under a kanban root, with no RC open."""
    path = minimal_kanban_root / "projects" / "demo"
    path.mkdir(parents=True)
    _release_state(path, active_rc="none")
    return path


def _release_state(project: pathlib.Path, *, active_rc: str, last_released: str = "v1.0.0") -> None:
    (project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{active_rc}\n\n## Last Released\n{last_released}\n", encoding="utf-8"
    )


def _task(project: pathlib.Path, role: str, state: str) -> None:
    folder = project / "tasks" / f"{role}-20260115-001-work"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n\n## Role\n{role}\n", encoding="utf-8")


def _arm(project: pathlib.Path, token: str) -> None:
    (project / "HALT-AFTER").write_text(f"{token}\n", encoding="utf-8")


def _evaluate(project: pathlib.Path) -> RcGateOutcome:
    """One evaluation, as the wake makes it: with the token the sentinel names now."""
    token = parse_token((project / "HALT-AFTER").read_text(encoding="utf-8"))
    return evaluate(project, project, token).outcome


@pytest.mark.rule("HALT-07")
def test_a_role_sentinel_becomes_no_halt_while_that_role_has_queued_work(project):
    _task(project, "CODER", "BACKLOG")
    _arm(project, "coder")

    assert _evaluate(project) is RcGateOutcome.NOT_DRAINED

    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-07")
@pytest.mark.parametrize("token", ["coder", "rc:v1.0.0"])
def test_a_drain_satisfied_during_an_open_rc_becomes_a_halt_when_the_rc_closes(project, token):
    _release_state(project, active_rc="rc/v1.1.0")
    _arm(project, token)

    assert _evaluate(project) is RcGateOutcome.DEFERRED
    halted_while_open = (project / "HALT").exists()
    _release_state(project, active_rc="none", last_released="v1.1.0")
    assert _evaluate(project) is RcGateOutcome.PROMOTED

    assert not halted_while_open
    assert (project / "HALT").exists()


@pytest.mark.rule("HALT-07")
def test_a_role_going_busy_again_before_the_close_does_not_undo_the_drain(project):
    _release_state(project, active_rc="rc/v1.1.0")
    _task(project, "CODER", "DONE")
    _arm(project, "coder")
    _evaluate(project)

    _task(project, "CODER", "WORKING")
    _evaluate(project)
    _release_state(project, active_rc="none")
    _evaluate(project)

    assert (project / "HALT").exists()
    assert not (project / "HALT-AFTER").exists()


def _rearm_by_hand_with_another_token(project: pathlib.Path) -> None:
    _arm(project, "tester")


def _rearm_with_the_command_with_another_token_and_back(project: pathlib.Path) -> None:
    ctx = OpsContext(kanban_root=project.parents[1])
    halt_after(ctx, project.name, "tester")
    halt_after(ctx, project.name, "coder")


def _remove_and_rearm_with_the_command(project: pathlib.Path) -> None:
    (project / "HALT-AFTER").unlink()
    halt_after(OpsContext(kanban_root=project.parents[1]), project.name, "coder")


@pytest.mark.rule("HALT-07")
@pytest.mark.parametrize(
    "change",
    [
        _rearm_by_hand_with_another_token,
        _rearm_with_the_command_with_another_token_and_back,
        _remove_and_rearm_with_the_command,
    ],
)
def test_a_drain_latched_for_an_earlier_arm_never_halts_for_the_new_one(project, change):
    _release_state(project, active_rc="rc/v1.1.0")
    _arm(project, "coder")
    assert _evaluate(project) is RcGateOutcome.DEFERRED

    change(project)
    _task(project, "CODER", "WORKING")
    _task(project, "TESTER", "WORKING")
    _release_state(project, active_rc="none")
    _evaluate(project)

    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-07")
def test_a_sentinel_armed_again_after_a_promotion_waits_for_its_own_drain(project):
    _release_state(project, active_rc="rc/v1.1.0")
    _arm(project, "coder")
    _evaluate(project)
    _release_state(project, active_rc="none")
    assert _evaluate(project) is RcGateOutcome.PROMOTED
    (project / "HALT").unlink()

    _task(project, "CODER", "WORKING")
    _arm(project, "coder")
    _evaluate(project)

    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-07", "HALT-08")
def test_a_latched_drain_outlasts_a_halt_in_place_when_the_rc_closes(project):
    _release_state(project, active_rc="rc/v1.1.0")
    _arm(project, "coder")
    _evaluate(project)
    _task(project, "CODER", "WORKING")
    (project / "HALT").write_text("", encoding="utf-8")
    _release_state(project, active_rc="none")
    _evaluate(project)
    assert (project / "HALT-AFTER").exists()

    (project / "HALT").unlink()
    _evaluate(project)

    assert (project / "HALT").exists()
    assert not (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-07")
def test_an_active_rc_written_without_the_branch_prefix_is_open(project):
    _release_state(project, active_rc="v1.1.0")
    _arm(project, "coder")

    _evaluate(project)

    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-09")
@pytest.mark.parametrize("token", ["rc", "coder", "rc:v1.0.0"])
def test_a_halt_after_at_the_kanban_root_is_ignored_with_a_warning(two_project_root, token, caplog):
    for name in ("project-a", "project-b"):
        _release_state(two_project_root / "projects" / name, active_rc="none")
    _arm(two_project_root, token)

    with caplog.at_level("WARNING"):
        outcome = evaluate(two_project_root, two_project_root / "projects" / "project-a", token).outcome

    assert outcome is RcGateOutcome.NOT_DRAINED
    assert [path.relative_to(two_project_root) for path in two_project_root.rglob("HALT")] == []
    assert (two_project_root / "HALT-AFTER").read_text(encoding="utf-8") == f"{token}\n"
    assert [record.getMessage() for record in caplog.records] == [
        f"WARNING: {two_project_root}/HALT-AFTER is ignored: HALT-AFTER is for one project. Remove the file and use "
        f"{two_project_root}/scripts/halt-after.sh --project NAME, or {two_project_root}/scripts/halt-global.sh "
        "to stop every project."
    ]
