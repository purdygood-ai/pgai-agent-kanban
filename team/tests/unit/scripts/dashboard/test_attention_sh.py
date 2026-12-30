"""Tests of ``scripts/dashboard/attention.sh``: the attention pane's HALTED section."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.dashboard_render_fixture import install_package_anchor
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


def _pane(root: pathlib.Path) -> str:
    """What the attention pane of *root* prints, in plain text."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "NO_COLOR": "1",
            "TERM": "dumb",
        },
    )
    done = run_bash(root.parent, "bash scripts/dashboard/attention.sh", base_env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _halted(pane: str) -> list[str]:
    """The entries of the pane's HALTED section, in order."""
    section = re.search(r"^! HALTED\n-+\n(.*?)(?:\n\n|\Z)", pane, flags=re.MULTILINE | re.DOTALL)
    return [line.strip() for line in section[1].splitlines()] if section else []


@pytest.mark.rule("DASH-03", "HALT-09")
def test_a_projects_two_stops_are_listed_and_a_kanban_root_halt_after_gets_one_warning(two_project_root):
    install_package_anchor(two_project_root)
    (two_project_root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    (two_project_root / "projects/project-a/HALT").touch()
    (two_project_root / "projects/project-a/HALT-AFTER").write_text("coder\n", encoding="utf-8")

    pane = _pane(two_project_root)

    assert _halted(pane) == ["project-a", "project-a (draining: coder)"]
    warning = (
        f"WARNING: {two_project_root}/HALT-AFTER is ignored: HALT-AFTER is for one project. Remove the file and use "
        f"{two_project_root}/scripts/halt-after.sh --project NAME, or {two_project_root}/scripts/halt-global.sh "
        "to stop every project."
    )
    assert pane.splitlines().count(warning) == 1
    assert (two_project_root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n"


@pytest.mark.rule("DASH-03")
def test_a_kanban_root_halt_after_alone_is_no_halt(two_project_root):
    install_package_anchor(two_project_root)
    (two_project_root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")

    pane = _pane(two_project_root)

    assert _halted(pane) == []
    assert "[HALT:off]" in pane.splitlines()[0]
