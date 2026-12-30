"""Tests of team/scripts/lib/overwatch-checks/check-project-readme.sh: what a sweep does about a project's README."""

from __future__ import annotations

import os
import pathlib
import re

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_PROJECT = "project-a"
_TEMPLATE = pathlib.Path(__file__).parents[5] / "templates" / "project" / "README-TEMPLATE.md"
_HEADING = "# Project: <project-name>"
_CFG = "# kept comment\n[project]\nworkflow_type = release\nverify_project = true\n\n[versioning]\nmax_patch = 99\n"
_CFG_VERIFIED = _CFG.replace("verify_project = true", "verify_project = false")

# Angle brackets that are not placeholders: text the template does not hold, a
# longer code span, and a fenced code block.
_FILLED = """\
# Project: project-a

- Release tag: `<commit hash>`
- This file: `projects/<project-name>/README.md`

```
cd <path>
```
"""


@pytest.fixture
def project(two_project_root) -> pathlib.Path:
    """A project whose verify_project reads true and whose README is filled in, beside a second project."""
    folder = two_project_root / "projects" / _PROJECT
    (folder / "project.cfg").write_text(_CFG, encoding="utf-8")
    (folder / "README.md").write_text(_FILLED, encoding="utf-8")
    return folder


def _sweep_check(tmp_path: pathlib.Path, project: pathlib.Path, *path_dirs: pathlib.Path) -> BashResult:
    """Run the check once in strict mode; every outcome must exit 0, so the sweep goes on."""
    root = str(project.parents[1])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": root,
            "PGAI_AGENT_KANBAN_ROOT_PATH": root,
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    # timeout ends the whole process group, so a reader stuck on a pipe is not left behind.
    script = "timeout 8 bash -euo pipefail scripts/lib/overwatch-checks/check-project-readme.sh"
    result = run_bash(tmp_path, script, base_env=env)
    assert result.returncode == 0, result.stderr
    return result


def _inbox(project: pathlib.Path) -> inbox.Inbox:
    return inbox.read_inbox(OpsContext(kanban_root=project.parents[1]), _PROJECT)


def _open_entry(project: pathlib.Path) -> str:
    """Put one open entry of this check in the project's inbox and return its ID."""
    entry = inbox.write_entry(
        OpsContext(kanban_root=project.parents[1]),
        _PROJECT,
        source="project-readme",
        question="Fill in the README?",
        meanwhile="Nothing waits.",
        how_to_answer="Edit the README.",
    )
    return entry.entry_id


def _cfg(project: pathlib.Path) -> str:
    return (project / "project.cfg").read_text(encoding="utf-8")


def _files(root: pathlib.Path) -> dict[str, bytes]:
    """Every file under *root* but the check's own action log, by relative path."""
    log = f"projects/{_PROJECT}/overwatch/actions.log"
    found = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    return {name: content for name, content in found.items() if name != log}


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize(
    ("readme", "named"),
    [
        (_TEMPLATE.read_text(encoding="utf-8"), _HEADING),
        (_FILLED.replace("# Project: project-a", _HEADING), _HEADING),
        (None, "README.md"),
    ],
    ids=["template-as-seeded", "only-the-heading-left", "no-readme"],
)
def test_a_failing_readme_keeps_one_open_inbox_entry_and_the_flag(tmp_path, project, readme, named):
    (project / "README.md").unlink()
    if readme is not None:
        (project / "README.md").write_text(readme, encoding="utf-8")

    _sweep_check(tmp_path, project)
    first = _inbox(project).open
    _sweep_check(tmp_path, project)

    assert [entry.source for entry in first] == ["project-readme"]
    assert _PROJECT in first[0].question
    assert named in inbox.render_entry(first[0])
    assert _inbox(project).open == first
    assert _cfg(project) == _CFG


@pytest.mark.rule("OVW-19")
def test_a_passing_readme_closes_the_entry_and_turns_the_flag_off(tmp_path, project):
    entry_id = _open_entry(project)

    _sweep_check(tmp_path, project)

    assert _inbox(project).open == ()
    assert [entry.entry_id for entry in _inbox(project).done] == [entry_id]
    assert _cfg(project) == _CFG_VERIFIED


@pytest.mark.rule("OVW-19")
def test_a_pass_turns_the_flag_off_in_a_legacy_config_that_is_the_only_one(tmp_path, project):
    (project / "project.cfg").unlink()
    legacy = project / "PROJECT.cfg"
    legacy.write_text("workflow_type=release\nverify_project=true\nmax_patch=99\n", encoding="utf-8")

    _sweep_check(tmp_path, project)

    assert legacy.read_text(encoding="utf-8") == "workflow_type=release\nverify_project=false\nmax_patch=99\n"
    assert not (project / "project.cfg").exists()


@pytest.mark.rule("OVW-19")
def test_a_failing_readme_changes_nothing_but_the_inbox(tmp_path, project):
    root = project.parents[1]
    (project / "README.md").write_text(_HEADING + "\n", encoding="utf-8")
    before = _files(root)

    _sweep_check(tmp_path, project)

    after = _files(root)
    own = {f"projects/{_PROJECT}/operator-inbox.md", f"projects/{_PROJECT}/locks/operator-inbox-{_PROJECT}.lock"}
    assert f"projects/{_PROJECT}/operator-inbox.md" in after
    assert {name: content for name, content in after.items() if name not in own} == before


@pytest.mark.rule("OVW-19")
def test_a_false_flag_starts_no_python_and_leaves_the_readme_unopened(tmp_path, project, recording_shims):
    (project / "project.cfg").write_text(_CFG_VERIFIED, encoding="utf-8")
    python = recording_shims.add("python3")
    # Opening a named pipe that has no writer never returns, so a reader runs into the timeout.
    (project / "README.md").unlink()
    os.mkfifo(project / "README.md")

    _sweep_check(tmp_path, project, recording_shims.bin_dir)

    assert python.calls == []


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize(
    "halt",
    ["HALT", f"projects/{_PROJECT}/HALT", "HALT_OVERWATCH"],
    ids=["fleet-halt", "project-halt", "overwatch-halt"],
)
def test_under_a_halt_the_readme_is_checked_and_nothing_is_written(tmp_path, project, halt):
    root = project.parents[1]
    (root / halt).write_text("stopped\n", encoding="utf-8")
    entry_id = _open_entry(project)
    passing = _files(root)

    _sweep_check(tmp_path, project)

    assert _files(root) == passing
    assert [entry.entry_id for entry in _inbox(project).open] == [entry_id]

    (project / "operator-inbox.md").unlink()
    (project / "README.md").write_text("# Project: project-a\n" * 40 + _HEADING + "\n", encoding="utf-8")
    failing = _files(root)

    checked = _sweep_check(tmp_path, project)

    # The number of the one line that still holds a placeholder: the README was read.
    assert re.search(r"\b41\b", checked.stderr.replace(str(tmp_path), "")), checked.stderr
    assert _files(root) == failing


@pytest.mark.rule("OVW-19")
def test_a_pass_creates_no_config_file_for_a_project_without_one(tmp_path, project):
    (project / "project.cfg").unlink()
    _open_entry(project)

    _sweep_check(tmp_path, project)

    assert _inbox(project).open == ()
    assert list(project.glob("*.cfg")) == []
    assert "project-readme-error" not in (project / "overwatch" / "actions.log").read_text(encoding="utf-8")


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize("broken", ["README.md", "operator-inbox.md"])
def test_a_module_failure_leaves_the_flag_and_the_sweep_goes_on(tmp_path, project, broken):
    (project / broken).unlink(missing_ok=True)
    (project / broken).mkdir()  # a directory in the file's place cannot be read or written, even by root

    _sweep_check(tmp_path, project)

    assert "project-readme-error" in (project / "overwatch" / "actions.log").read_text(encoding="utf-8")
    assert _cfg(project) == _CFG


@pytest.mark.rule("OVW-19")
@pytest.mark.parametrize("value", ["on", "yes", "True"])
def test_a_refused_flag_reads_true_so_the_readme_is_still_checked(tmp_path, project, value):
    (project / "project.cfg").write_text(_CFG.replace("= true", f"= {value}"), encoding="utf-8")
    (project / "README.md").write_text(_HEADING + "\n", encoding="utf-8")

    result = _sweep_check(tmp_path, project)

    assert "error:   project_paths.verify_project.not_a_boolean" in result.stderr.splitlines()
    assert f"'{value}'" in result.stderr and str(project / "project.cfg") in result.stderr
    assert "README check failed" not in result.stderr
    assert [entry.source for entry in _inbox(project).open] == ["project-readme"]
