"""Tests of team/scripts/cm/finalize.sh: the name a finished document is published under."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "project-a"
VERSION = "v0.1.0"


def finalize(
    root: pathlib.Path,
    tmp_path: pathlib.Path,
    *,
    ticket_name: str | None,
    brief_name: str | None,
    formats: tuple[str, ...] = ("markdown",),
    polish_readme: bool = True,
    extra_env: dict | None = None,
    path_dirs: tuple[pathlib.Path, ...] = (),
) -> tuple[BashResult, list[str]]:
    """Finalize a document of *root*'s project-a; return the run and the published file names.

    *ticket_name* is the polish ticket's ``## Artifact Name`` (``None``: its
    README has no such section; *polish_readme* false: there is no README),
    *brief_name* the requirement's (``None``: no such section).
    """
    project = root / "projects" / PROJECT
    brief = [f"# Guide\n\n## Status\nrunning\n\n## Target Version\n{VERSION}\n\n## Workflow Type\ndocument\n"]
    brief.append("\n## Output Formats\n" + "".join(f"- {fmt}\n" for fmt in formats))
    if brief_name is not None:
        brief.append(f"\n## Artifact Name\n{brief_name}\n")
    (project / "requirements").mkdir(exist_ok=True)
    (project / "requirements" / f"{VERSION}-harbor-guide.md").write_text("".join(brief), encoding="utf-8")
    (project / "artifacts").mkdir(exist_ok=True)

    polish = project / "tasks" / "WRITER-20260115-005-polish"
    (polish / "artifacts").mkdir(parents=True)
    (polish / "artifacts" / "polished.md").write_text("# Guide\n", encoding="utf-8")
    if polish_readme:
        section = "" if ticket_name is None else f"\n## Artifact Name\n{ticket_name}\n"
        (polish / "README.md").write_text(f"# Task: polish\n\n## Role\nWRITER\n{section}", encoding="utf-8")

    scratch = tmp_path / "doc-scratch"
    (scratch / "working").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_PROJECT_NAME": PROJECT,
            "PGAI_DOC_WORKING_DIR": str(scratch),
            "PGAI_WRITER_POLISH_TASK_ARTIFACTS": str(polish / "artifacts"),
            **(extra_env or {}),
        },
    )
    result = run_bash(tmp_path, f"bash scripts/cm/finalize.sh {PROJECT} {VERSION}", base_env=env)
    return result, sorted(path.name for path in (project / "artifacts").iterdir())


@pytest.mark.rule("REL-27")
@pytest.mark.parametrize(
    ("ticket_name", "brief_name", "published"),
    [
        pytest.param("harbor-guide", None, "v0.1.0-harbor-guide.md", id="the brief names none"),
        pytest.param("harbor-guide", "The slug of the document.", "v0.1.0-harbor-guide.md", id="the brief a sentence"),
        pytest.param("pier", "harbor", "v0.1.0-pier.md", id="the plan named another"),
        pytest.param("harbor", "harbor", "v0.1.0-harbor.md", id="the brief names one word"),
        pytest.param("guides/harbor", None, "v0.1.0-guides-harbor.md", id="a slash in the ticket's name"),
        pytest.param(None, "harbor", "v0.1.0-harbor.md", id="a ticket without the section"),
        pytest.param(None, "guides/harbor", "v0.1.0-guides-harbor.md", id="a slash in the brief's name"),
    ],
)
def test_a_document_is_published_under_the_name_its_writer_ticket_carries(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, ticket_name, brief_name, published: str
):
    result, files = finalize(two_project_root, tmp_path, ticket_name=ticket_name, brief_name=brief_name)
    assert result.returncode == 0, result.stdout + result.stderr
    assert files == [published]


@pytest.mark.rule("REL-27")
@pytest.mark.parametrize("polish_readme", [True, False], ids=["ticket without the section", "no ticket README"])
def test_with_no_name_on_the_ticket_or_the_brief_the_project_name_is_used_with_a_warning(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, polish_readme: bool
):
    result, files = finalize(
        two_project_root, tmp_path, ticket_name=None, brief_name=None, polish_readme=polish_readme
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert files == [f"{VERSION}-{PROJECT}.md"]
    assert "WARNING" in result.stdout and "Artifact Name" in result.stdout


@pytest.mark.rule("REL-27")
def test_a_set_artifact_name_variable_still_names_the_published_file(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
):
    result, files = finalize(
        two_project_root, tmp_path, ticket_name="pier", brief_name="harbor", extra_env={"PGAI_ARTIFACT_NAME": "quay"}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert files == ["v0.1.0-quay.md"]


@pytest.mark.rule("REL-27")
def test_every_requested_format_is_published_under_the_one_name(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims
):
    recording_shims.add("pandoc", body='echo stub-pdf > "$3"')
    result, files = finalize(
        two_project_root,
        tmp_path,
        ticket_name="harbor-guide",
        brief_name=None,
        formats=("markdown", "pdf"),
        path_dirs=(recording_shims.bin_dir,),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert files == ["v0.1.0-harbor-guide.md", "v0.1.0-harbor-guide.pdf"]
