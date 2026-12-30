"""Tests of ``pgai_agent_kanban/dashboard/halt_state.py``: the halt state the dashboard shows."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.dashboard import halt_state
from pgai_agent_kanban.dashboard.halt_state import compute_halt_state, effective_halt_flag_and_text, halt_stops

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file whatever its mode")


@pytest.mark.rule("DASH-02")
def test_a_halt_whose_text_is_not_readable_as_text_still_reads_as_halted(tmp_path: pathlib.Path):
    (tmp_path / "HALT").write_bytes(b"\xff\xfe\x00\xd8")

    assert compute_halt_state(tmp_path)[0] == "halted"


@needs_file_permissions
@pytest.mark.rule("DASH-02")
def test_a_halt_that_cannot_be_opened_still_reads_as_halted_with_no_event(tmp_path: pathlib.Path):
    (tmp_path / "HALT").write_text("coder\n", encoding="utf-8")
    (tmp_path / "HALT").chmod(0)

    assert compute_halt_state(tmp_path) == ("halted", None)


@needs_file_permissions
@pytest.mark.rule("DASH-02")
def test_a_halt_after_that_cannot_be_opened_is_not_given_an_event(tmp_path: pathlib.Path):
    (tmp_path / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    (tmp_path / "HALT-AFTER").chmod(0)

    assert compute_halt_state(tmp_path) == ("draining", None)


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("", ("draining", "rc"), id="empty-is-the-rc"),
        pytest.param("tester\n", ("draining", "tester"), id="a-token"),
        pytest.param("sometime\n", ("normal", None), id="no-token-is-no-stop"),
    ],
)
def test_a_readable_halt_after_drains_to_its_token(tmp_path: pathlib.Path, body: str, expected: tuple):
    (tmp_path / "HALT-AFTER").write_text(body, encoding="utf-8")

    assert compute_halt_state(tmp_path) == expected


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("project_sentinel", "global_sentinel", "expected"),
    [
        pytest.param(None, None, ("no", ""), id="nothing"),
        pytest.param("HALT", None, ("yes", "HALT"), id="project-halt"),
        pytest.param(None, "HALT", ("yes", "HALT"), id="global-halt"),
        pytest.param("HALT-AFTER", None, ("no", "HALT-AFTER coder"), id="project-drain"),
        pytest.param(None, "HALT-AFTER", ("no", ""), id="kanban-root-halt-after-is-ignored"),
        pytest.param("HALT-AFTER", "HALT", ("yes", "HALT, HALT-AFTER coder"), id="project-drain-under-global-halt"),
    ],
)
def test_a_project_shows_the_halts_of_its_own_and_the_kanban_wide_ones(
    tmp_path: pathlib.Path, project_sentinel: str | None, global_sentinel: str | None, expected: tuple[str, str]
):
    project = tmp_path / "projects" / "demo"
    project.mkdir(parents=True)
    for folder, sentinel in ((project, project_sentinel), (tmp_path, global_sentinel)):
        if sentinel:
            (folder / sentinel).write_text("coder\n" if sentinel == "HALT-AFTER" else "", encoding="utf-8")

    assert effective_halt_flag_and_text(project, tmp_path) == expected


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("project_stops", "global_stops", "expected"),
    [
        pytest.param({"HALT": ""}, {"HALT-AFTER": "tester"}, ("yes", "HALT"), id="project-halt-and-root-halt-after"),
        pytest.param(
            {"HALT-AFTER": "coder"}, {"HALT-AFTER": "tester"}, ("no", "HALT-AFTER coder"), id="project-drain-only"
        ),
        pytest.param({"HALT": "", "HALT-AFTER": "coder"}, {}, ("yes", "HALT, HALT-AFTER coder"), id="project-both"),
        pytest.param({}, {"HALT": "", "HALT-AFTER": "tester"}, ("yes", "HALT"), id="global-halt-only"),
        pytest.param({"HALT": "", "HALT-AFTER": "sometime"}, {}, ("yes", "HALT"), id="project-halt-no-token"),
    ],
)
def test_every_stop_a_project_is_under_is_named_when_two_are_in_force(
    tmp_path: pathlib.Path, project_stops: dict[str, str], global_stops: dict[str, str], expected: tuple[str, str]
):
    project = tmp_path / "projects" / "demo"
    project.mkdir(parents=True)
    for folder, stops in ((project, project_stops), (tmp_path, global_stops)):
        for sentinel, event in stops.items():
            (folder / sentinel).write_text(f"{event}\n", encoding="utf-8")

    assert effective_halt_flag_and_text(project, tmp_path) == expected


@pytest.mark.rule("DASH-03")
def test_a_halt_does_not_hide_the_halt_after_beside_it(tmp_path: pathlib.Path):
    (tmp_path / "HALT").touch()
    (tmp_path / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    assert halt_stops(tmp_path) == [("halted", None), ("draining", "coder")]
    cli = subprocess.run(
        [sys.executable, halt_state.__file__, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert cli.stdout.splitlines() == ["halted\tNone", "draining\tcoder"]


@pytest.mark.rule("DASH-03")
def test_a_drain_that_is_not_text_does_not_hide_the_kanban_wide_halt(tmp_path: pathlib.Path):
    project = tmp_path / "projects" / "demo"
    project.mkdir(parents=True)
    (project / "HALT-AFTER").write_bytes(b"\xff\xfe\x00\xd8")
    (tmp_path / "HALT").touch()

    flag, text = effective_halt_flag_and_text(project, tmp_path)

    assert flag == "yes"
    assert "HALT" in text.split(", ")


@pytest.mark.rule("DASH-02")
def test_a_halt_after_that_is_not_text_is_not_shown_as_no_halt(tmp_path: pathlib.Path):
    (tmp_path / "HALT-AFTER").write_bytes(b"\xff\xfe\x00\xd8")

    assert compute_halt_state(tmp_path) == ("draining", None)
