"""Tests of ``scripts/dashboard/lib/defer_scope.sh``: the deferral scopes behind the status bar's segments."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

FIELD_SEP = "\x1f"
CAMPAIGN = "DEFER-LOW-BUGS"


def _segments(root: pathlib.Path) -> list[tuple[str, str]]:
    """(mode, text) of each deferral segment of the global bar, as one render reads them."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "ROOT": str(root),
        },
    )
    script = (
        "source scripts/lib/project_paths.sh; source scripts/dashboard/lib/defer_scope.sh; "
        'dashboard_defer_segments "$ROOT"'
    )
    done = run_bash(root.parent, script, base_env=env)
    assert done.returncode == 0, done.stderr
    return [tuple(line.split(FIELD_SEP)) for line in done.stdout.splitlines()]


def _configure(cfg: pathlib.Path, **release: str) -> None:
    """Set the ``[release]`` values of a kanban.cfg or project.cfg, in place of any set before."""
    kept = cfg.read_text(encoding="utf-8").partition("\n[release]\n")[0]
    values = "".join(f"{key} = {value}\n" for key, value in release.items())
    cfg.write_text(f"{kept}\n[release]\n{values}", encoding="utf-8")


def _add_low_bugs(project: pathlib.Path, count: int) -> None:
    (project / "bugs").mkdir()
    for number in range(1, count + 1):
        text = "# Bug\n\n**Severity:** low\n\n## Status\nopen\n"
        (project / f"bugs/BUG-{number:04d}-example.md").write_text(text, encoding="utf-8")


@pytest.mark.rule("DASH-10")
def test_every_deferral_in_force_has_a_segment_the_kanban_wide_one_first_even_with_nothing_waiting(
    two_project_root: pathlib.Path,
):
    projects = two_project_root / "projects"
    add_registered_project(two_project_root, "another")
    _configure(two_project_root / "kanban.cfg", deferred_bugs="true", deferred_bug_level="low")
    _configure(projects / "project-b/project.cfg", deferred_bugs="true", deferred_bug_level="medium")
    (projects / "another" / CAMPAIGN).write_text("until=v1.2.0\n", encoding="utf-8")
    # project-a has no deferral of its own, so its bugs wait under the kanban-wide one.
    _add_low_bugs(projects / "project-a", 2)
    _add_low_bugs(projects / "another", 1)

    assert _segments(two_project_root) == [
        ("on", "DEFER GLOBAL <=low (2 waiting)"),
        ("on", "DEFER another <=low until v1.2.0 (1 waiting)"),
        ("on", "DEFER project-b <=medium (0 waiting)"),
    ]


@pytest.mark.rule("DASH-10")
def test_a_changed_deferral_setting_is_in_the_next_render(two_project_root: pathlib.Path):
    cfg = two_project_root / "kanban.cfg"

    assert _segments(two_project_root) == []
    _configure(cfg, deferred_bugs="true", deferred_bug_level="medium")
    assert _segments(two_project_root) == [("on", "DEFER GLOBAL <=medium (0 waiting)")]
    _configure(cfg, deferred_bugs="true", deferred_bug_level="low")
    assert _segments(two_project_root) == [("on", "DEFER GLOBAL <=low (0 waiting)")]
    _configure(cfg, deferred_bugs="false")
    assert _segments(two_project_root) == []


@pytest.mark.rule("DASH-10")
@pytest.mark.parametrize(
    "unreadable", ["projects/project-a/DEFER-LOW-BUGS", "DEFER-LOW-BUGS", "projects/project-a/project.cfg"]
)
def test_a_posture_that_cannot_be_read_names_its_file_once_and_hides_no_other_deferral(
    two_project_root: pathlib.Path, unreadable: str
):
    own = two_project_root / "projects/project-b" / CAMPAIGN
    own.write_text("until=v1.2.0\n", encoding="utf-8")
    broken = two_project_root / unreadable
    if broken.name == CAMPAIGN:
        broken.write_text("low bugs can wait\n", encoding="utf-8")
    else:
        _configure(broken, deferred_bugs="perhaps")

    assert _segments(two_project_root) == [
        ("malformed", f"DEFER CONFIG UNREADABLE: {broken}"),
        ("on", "DEFER project-b <=low until v1.2.0 (0 waiting)"),
    ]
