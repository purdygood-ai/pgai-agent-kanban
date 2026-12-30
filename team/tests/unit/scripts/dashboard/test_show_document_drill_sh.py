"""Tests of ``scripts/dashboard/show-document-drill.sh``: the document project's drill pane."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _run(root: pathlib.Path, words: str) -> BashResult:
    """Run show-document-drill.sh with the argument *words* (shell syntax), project-a named in the environment."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
            "NO_COLOR": "1",
        },
    )
    return run_bash(root.parent, f"bash scripts/dashboard/show-document-drill.sh {words}", base_env=env)


def _error_key(stderr: str) -> str:
    """The machine key of the dual-channel block on *stderr*, checked to carry its message and remedy."""
    pairs = (line.split(":", 1) for line in stderr.splitlines() if ":" in line)
    fields = {name: value for name, value in pairs if name in {"error", "message", "remedy"}}
    assert sorted(fields) == ["error", "message", "remedy"], stderr
    assert all(value.strip() for value in fields.values()), stderr
    return fields["error"].strip()


@pytest.mark.rule("COMMON-05", "COMMON-01")
@pytest.mark.parametrize(
    "words",
    [
        pytest.param('--project ""', id="empty"),
        pytest.param("--project", id="last-word"),
        pytest.param("--project=", id="equals-sign-and-nothing-after-it"),
    ],
)
def test_a_project_flag_without_a_value_is_refused_as_an_empty_value(two_project_root: pathlib.Path, words: str):
    done = _run(two_project_root, words)

    assert done.returncode == 1
    assert done.stdout == ""
    assert _error_key(done.stderr) == "dashboard_show_document_drill.project_needs_value"
    assert "is required" not in done.stderr


@pytest.mark.rule("COMMON-01")
def test_no_project_flag_is_refused_with_nothing_on_stdout(two_project_root: pathlib.Path):
    done = _run(two_project_root, "")

    assert done.returncode == 1
    assert done.stdout == ""
    assert _error_key(done.stderr) == "dashboard_show_document_drill.project_required"


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words", [pytest.param("--project project-b", id="two-words"), pytest.param("--project=project-b", id="one-word")]
)
def test_the_project_named_on_the_command_line_is_rendered_in_either_spelling(
    two_project_root: pathlib.Path, words: str
):
    artifact = two_project_root / "projects" / "project-b" / "artifacts" / "v0.0.1-polished.md"
    artifact.parent.mkdir(exist_ok=True)
    artifact.write_text("x\n", encoding="utf-8")

    done = _run(two_project_root, words)

    assert done.returncode == 0, done.stderr
    assert "=== project-b — Artifact Library ===" in done.stdout
    assert "v0.0.1-polished.md" in done.stdout
    assert "project-a" not in done.stdout


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize("spelling", ["two-words", "one-word"])
def test_the_kanban_root_named_on_the_command_line_is_read_in_either_spelling(
    two_project_root: pathlib.Path, spelling: str
):
    # A second root that registers only project-c; the environment names the fixture root.
    other = two_project_root.parent / "other-root"
    (other / "projects" / "project-c" / "artifacts").mkdir(parents=True)
    (other / "projects" / "project-c" / "artifacts" / "v0.0.2-polished.md").write_text("x\n", encoding="utf-8")
    (other / "projects.cfg").write_text("[project:project-c]\npriority=1\nenabled=true\n", encoding="utf-8")
    root_words = f"--kanban-root {other}" if spelling == "two-words" else f"--kanban-root={other}"

    done = _run(two_project_root, f"--project=project-c {root_words}")

    assert done.returncode == 0, done.stderr
    assert "=== project-c — Artifact Library ===" in done.stdout
    assert "v0.0.2-polished.md" in done.stdout
