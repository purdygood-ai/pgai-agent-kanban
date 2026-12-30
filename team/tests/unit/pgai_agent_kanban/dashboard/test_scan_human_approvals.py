"""Tests of pgai_agent_kanban/dashboard/scan_human_approvals.py: the gates every surface shows as pending."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.approval_gate import retire_gates
from pgai_agent_kanban.dashboard.scan_human_approvals import collect_pending_approvals

pytestmark = pytest.mark.rule("SHIP-12")

GATE = "HUMAN-APPROVE-v1.4.0-003"


def _pending(root: pathlib.Path) -> list[str]:
    return [record["task_id"] for record in collect_pending_approvals(root)]


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """project-a with v1.4.0's approval gate waiting for the operator."""
    project = two_project_root / "projects" / "project-a"
    gate = project / "tasks" / GATE
    gate.mkdir(parents=True)
    (gate / "README.md").write_text("# Gate\n\n## Release Version\nv1.4.0\n", encoding="utf-8")
    (gate / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    return project


@pytest.mark.parametrize(("state", "asks"), [("WAITING", True), ("BACKLOG", True), ("DONE", False), ("WONT-DO", False)])
def test_approval_is_asked_for_until_the_operator_decides(
    two_project_root: pathlib.Path, project: pathlib.Path, state: str, asks: bool
):
    (project / "tasks" / GATE / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    assert _pending(two_project_root) == ([GATE] if asks else [])


@pytest.mark.parametrize("active_rc", ["none", "v1.4.0"], ids=["no RC open", "the version is cut again"])
def test_a_canceled_release_no_longer_asks_for_approval(
    two_project_root: pathlib.Path, project: pathlib.Path, active_rc: str
):
    assert _pending(two_project_root) == [GATE]
    retire_gates(str(project / "tasks"), "v1.4.0", "rc/v1.4.0")
    (project / "release-state.md").write_text(f"# Release State\n\n## Active RC\n{active_rc}\n", encoding="utf-8")
    assert _pending(two_project_root) == []
