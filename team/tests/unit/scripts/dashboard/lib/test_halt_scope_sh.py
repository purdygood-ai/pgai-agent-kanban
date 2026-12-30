"""Tests of ``scripts/dashboard/lib/halt_scope.sh``: the halt rows every dashboard pane reads."""

from __future__ import annotations

import os
import pathlib
import re
import shutil

import pytest

from tests.fixtures.dashboard_render_fixture import install_package_anchor
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# The three readers of the halt state: dashboard_halt_scope (window 0 of one project, the drill headers),
# dashboard_halt_rows (window 0 of several projects, metadata, next-wake pane), and the status bar, which lists
# its projects with this library and builds its HALT segments itself.
READERS = {
    "headers": 'dashboard_halt_scope "$ROOT" "" "$PROJECT"',
    "metadata-and-next-wake": 'dashboard_halt_rows "$ROOT" "$PROJECT"',
    "status-bar": 'bash scripts/dashboard/status-bottom.sh "$ROOT" $PROJECT',
}

# A HALT segment of the plain-text status bar: [HALT <scope>], [HALT-AFTER:<scope> <event>], [HALT <scope>: unknown]
# or [HALT: unknown].
SEGMENT = re.compile(r"\[HALT(?:(?P<draining>-AFTER:)| ?)(?P<scope>[\w-]*)(?P<unknown>: unknown)? ?(?P<event>[^]]*)\]")


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A root with project-a and project-b that holds the dashboard's helpers, as an install does."""
    install_package_anchor(two_project_root)
    return two_project_root


def _run(root: pathlib.Path, script: str, *, project: str = "", path_dirs: tuple[pathlib.Path, ...] = ()) -> str:
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "ROOT": str(root),
            "PROJECT": project,
            "NO_COLOR": "1",
        },
    )
    done = run_bash(
        root.parent, f"set -euo pipefail; source scripts/dashboard/lib/halt_scope.sh; {script}", base_env=env
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _rows(output: str) -> list[tuple[str, str, str]]:
    """(state, scope, event) of each halt a reader printed; the row that says nothing is active is left out."""
    if " | " in output:
        segments = [segment for segment in output.split(" | ") if "HALT" in segment]
        found = [SEGMENT.fullmatch(segment) for segment in segments]
        assert None not in found, segments
        return [
            ("unknown" if row["unknown"] else "draining" if row["draining"] else "halted", row["scope"], row["event"])
            for row in found
        ]
    rows = [tuple(line.split("\t")) for line in output.splitlines()]
    return [row for row in rows if row != ("normal", "", "")]


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize("reader", READERS)
def test_every_active_halt_and_drain_gets_its_own_row(root: pathlib.Path, reader: str):
    # A HALT-AFTER at the kanban root is for no project: it gets no row.
    (root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")
    (root / "projects/project-a/HALT").touch()
    (root / "projects/project-a/HALT-AFTER").write_text("rc:v1.2.3\n", encoding="utf-8")
    (root / "projects/project-b/HALT-AFTER").write_text("coder\n", encoding="utf-8")

    rows = _rows(_run(root, READERS[reader]))

    assert [(state, scope) for state, scope, _event in rows] == [
        ("halted", "project-a"),
        ("draining", "project-a"),
        ("draining", "project-b"),
    ]
    assert "v1.2.3" in rows[1][2]
    assert rows[2][2] == "coder"


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize("reader", READERS)
def test_a_global_halt_shows_on_a_pane_of_one_project(root: pathlib.Path, reader: str):
    (root / "HALT").touch()

    assert _rows(_run(root, READERS[reader], project="project-b")) == [("halted", "GLOBAL", "")]


@pytest.mark.rule("DASH-03")
def test_a_folder_the_registry_does_not_list_is_in_no_pane(root: pathlib.Path):
    shutil.copytree(root / "projects/project-a", root / "projects/unlisted")
    (root / "projects/unlisted/HALT").touch()

    listed, *shown = _run(root, "; echo =; ".join(['dashboard_halt_scope_projects "$ROOT"', *READERS.values()])).split(
        "=\n"
    )

    assert listed.split() == ["project-a", "project-b"]
    assert len(shown) == len(READERS)
    assert [_rows(output) for output in shown] == [[]] * len(READERS)


@pytest.mark.rule("DASH-02", "DASH-03")
@pytest.mark.parametrize("reader", READERS)
def test_a_halt_state_that_could_not_be_probed_is_shown_as_unknown(root: pathlib.Path, recording_shims, reader: str):
    recording_shims.add("python3", exit_code=1)

    rows = _rows(_run(root, READERS[reader], path_dirs=(recording_shims.bin_dir,)))

    assert rows
    assert {state for state, _scope, _event in rows} == {"unknown"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a folder whatever its mode")
@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize("reader", READERS)
def test_a_project_folder_that_cannot_be_searched_is_shown_as_unknown(root: pathlib.Path, reader: str):
    project = root / "projects/project-a"
    (project / "HALT").touch()
    (root / "projects/project-b/HALT").touch()
    project.chmod(0)
    try:
        rows = _rows(_run(root, READERS[reader]))
    finally:
        project.chmod(0o755)

    assert rows == [("unknown", "project-a", ""), ("halted", "project-b", "")]


@pytest.mark.rule("DASH-02", "DASH-03")
def test_the_one_word_halt_label_reads_off_only_when_nothing_is_active(root: pathlib.Path):
    active = ["halted\tGLOBAL\t", "halted\tdemo\t", "draining\tdemo\tcoder", "unknown\tdemo\t"]
    script = "".join(f"printf '%s\\n' '{row}' | dashboard_halt_label; echo; " for row in ["normal\t\t", *active])

    nothing, *labels = _run(root, script).splitlines()

    assert nothing == "off"
    assert len(labels) == len(active)
    assert "off" not in labels
    assert labels[-1] == "unknown"


@pytest.mark.rule("DASH-03")
def test_every_active_halt_and_drain_is_shown_when_the_install_holds_no_halt_helper(two_project_root: pathlib.Path):
    (two_project_root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    (two_project_root / "projects/project-a/HALT").touch()
    (two_project_root / "projects/project-a/HALT-AFTER").write_text("writer\n", encoding="utf-8")
    (two_project_root / "projects/project-b/HALT-AFTER").write_text("cm\n", encoding="utf-8")

    assert _rows(_run(two_project_root, READERS["headers"])) == [
        ("halted", "project-a", ""),
        ("draining", "project-a", "writer"),
        ("draining", "project-b", "cm"),
    ]
