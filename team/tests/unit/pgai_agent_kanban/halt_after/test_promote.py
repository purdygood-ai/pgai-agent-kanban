"""Tests of team/pgai_agent_kanban/halt_after/promote.py: what a promotion writes."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.halt_after.promote import promote_unless_halted

HALT_EVENT = "## HALT Event"


def _events(root: pathlib.Path) -> dict[str, int]:
    """HALT Events per release-state.md under *root*, for the files that hold any."""
    counts = {
        str(path.relative_to(root)): path.read_text(encoding="utf-8").splitlines().count(HALT_EVENT)
        for path in root.rglob("release-state.md")
    }
    return {name: count for name, count in counts.items() if count}


@pytest.mark.rule("HALT-08")
def test_a_project_promotion_swaps_the_sentinel_for_a_halt_and_logs_one_event(two_project_root):
    project = two_project_root / "projects" / "project-a"
    (project / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    state_before = (project / "release-state.md").read_text(encoding="utf-8")

    promote_unless_halted(project, "coder")

    assert not (project / "HALT-AFTER").exists()
    assert (project / "HALT").exists()
    assert _events(two_project_root) == {"projects/project-a/release-state.md": 1}
    assert (project / "release-state.md").read_text(encoding="utf-8").startswith(state_before)
    assert not (two_project_root / "HALT").exists()
    assert not (two_project_root / "projects" / "project-b" / "HALT").exists()


@pytest.mark.rule("HALT-08")
@pytest.mark.parametrize(
    "halt",
    ["# HALT created by CM at 2026-01-15T12:00:00Z\n# halt-writer: cm-release\n# halt-reason: a failed hook\n", ""],
    ids=["chain-halt", "operator-halt"],
)
def test_a_halt_in_place_keeps_the_sentinel_until_it_is_cleared(two_project_root, halt):
    project = two_project_root / "projects" / "project-a"
    (project / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    (project / "HALT").write_text(halt, encoding="utf-8")

    promote_unless_halted(project, "coder")

    assert (project / "HALT").read_text(encoding="utf-8") == halt
    assert (project / "HALT-AFTER").read_text(encoding="utf-8") == "coder\n"
    assert _events(two_project_root) == {}

    (project / "HALT").unlink()
    promote_unless_halted(project, "coder")

    assert (project / "HALT").exists()
    assert not (project / "HALT-AFTER").exists()
    assert _events(two_project_root) == {"projects/project-a/release-state.md": 1}


@pytest.mark.rule("HALT-08")
def test_two_promotions_of_one_sentinel_log_one_event(two_project_root):
    project = two_project_root / "projects" / "project-a"
    (project / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    promote_unless_halted(project, "coder")
    promote_unless_halted(project, "coder")

    assert _events(two_project_root) == {"projects/project-a/release-state.md": 1}
