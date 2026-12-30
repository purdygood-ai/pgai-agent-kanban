"""Tests of ``scripts/dashboard/column-render.sh``: which git the board's requirements column starts."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.dashboard_render_fixture import build_dashboard_project_root
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

NETWORK_VERBS = {"fetch", "pull", "push", "ls-remote", "clone"}
#: A regular file whose first read fails with an input/output error, for root too.
UNREADABLE_FILE = "/proc/self/mem"

#: The two ways to draw a requirements column: of every project, and of one.
FORMS = {
    "all-projects": "input none none --all-projects --column-type requirements",
    "one-project": 'input "$REQUIREMENTS_DIR" none',
}


def _git_calls_of_a_requirements_column(
    tmp_path: pathlib.Path, recording_shims: RecordingShims, form: str
) -> list[list[str]]:
    """Draw the column of a project with a tagged dev tree and an open requirement; the git commands it started."""
    built = build_dashboard_project_root(tmp_path, project_name="demo", dev_tree_mode="valid")
    requirements = built.kanban_root / "projects" / "demo" / "requirements"
    (requirements / "v0.2.0-work.md").write_text("# Work\n\n## Target Version\nv0.2.0\n", encoding="utf-8")
    git = recording_shims.add("git", passthrough=True)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(built.kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "REQUIREMENTS_DIR": str(requirements),
            "NO_COLOR": "1",
        },
    )

    done = run_bash(tmp_path, f"bash scripts/dashboard/column-render.sh {FORMS[form]}", base_env=env)

    assert done.returncode == 0, done.stderr
    assert "v0.2.0" in done.stdout
    return git.calls


@pytest.mark.rule("DASH-06")
@pytest.mark.parametrize("form", FORMS)
def test_the_requirements_column_runs_no_network_git(
    tmp_path: pathlib.Path, recording_shims: RecordingShims, form: str
):
    calls = _git_calls_of_a_requirements_column(tmp_path, recording_shims, form)

    assert [call for call in calls if NETWORK_VERBS & set(call)] == []


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("readable", [True, False], ids=["readable", "unreadable"])
def test_a_release_state_that_cannot_be_read_marks_no_requirement_active_and_prints_no_error(
    tmp_path: pathlib.Path, form: str, readable: bool
):
    built = build_dashboard_project_root(tmp_path, project_name="demo", dev_tree_mode="valid")
    project = built.kanban_root / "projects" / "demo"
    (project / "requirements" / "v0.2.0-work.md").write_text("# Work\n\n## Target Version\nv0.2.0\n", "utf-8")
    release_state = project / "release-state.md"
    release_state.unlink(missing_ok=True)
    if readable:
        release_state.write_text("## Active RC\nv0.2.0\n\n## RC Opened At\nnone\n", encoding="utf-8")
    else:
        release_state.symlink_to(UNREADABLE_FILE)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(built.kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "REQUIREMENTS_DIR": str(project / "requirements"),
            "NO_COLOR": "1",
        },
    )

    done = run_bash(tmp_path, f"bash scripts/dashboard/column-render.sh {FORMS[form]}", base_env=env)

    assert done.returncode == 0, done.stderr
    assert ("v0.2.0 [active]" in done.stdout) is readable
    # The all-projects form notes on stderr that it renders without a snapshot; nothing else is said there.
    assert [line for line in done.stderr.splitlines() if not line.startswith("[dashboard-snapshot]")] == []
