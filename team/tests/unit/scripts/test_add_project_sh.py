"""Tests of team/scripts/add-project.sh: what it registers and the only files it may write."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.file_tree import tree
from tests.fixtures.project_scripts import read_ini, run_project_script, settings
from tests.unit.shell_harness import BashResult

pytestmark = pytest.mark.rule("PROJ-02")

TEAM = pathlib.Path(__file__).resolve().parents[3]
README_TEMPLATE = TEAM / "templates" / "project" / "README-TEMPLATE.md"

# docs/OPERATIONS.md, "Defaults written by create-project.sh".
DEFAULTS = {
    "project_name": "demo",
    "workflow_type": "release",
    "git_remote_name": "origin",
    "dev_tree_path": "",
    "git_repo_url": "",
    "branch_prefix": "ai_",
    "push_to_remote": "true",
    "verify_project": "true",
    "max_patch": "21",
    "max_minor": "13",
    "max_major": "0",
    "integration_tests": "standard",
}

OWN_README = b"# Imported\n\nThis project's own rules.\n"
OWN_CFG = b"[project]\nproject_name = imported\nworkflow_type = document\n"


@pytest.fixture
def imported(two_project_root: pathlib.Path) -> pathlib.Path:
    """A complete project folder that projects.cfg does not name."""
    project_dir = two_project_root / "projects" / "imported"
    (project_dir / "requirements").mkdir(parents=True)
    (project_dir / "requirements" / "v0.1.0.md").write_text("# v0.1.0\n", encoding="utf-8")
    (project_dir / "README.md").write_bytes(OWN_README)
    (project_dir / "project.cfg").write_bytes(OWN_CFG)
    return project_dir


def _add(tmp_path: pathlib.Path, root: pathlib.Path, *arguments: str) -> BashResult:
    result = run_project_script(tmp_path, root, "add-project.sh", "--project", *arguments)
    assert result.returncode == 0, result.stderr
    return result


def _registered(root: pathlib.Path) -> dict[str, dict[str, str]]:
    """Every section of projects.cfg with its keys; a section or key written twice is an error."""
    registry = read_ini(root / "projects.cfg")
    return {section: dict(registry[section]) for section in registry.sections()}


def test_an_existing_complete_folder_is_registered_and_not_touched(tmp_path, two_project_root, imported):
    folder, registry = tree(imported), _registered(two_project_root)

    _add(tmp_path, two_project_root, "imported", "--priority", "4")

    after = _registered(two_project_root)
    assert after.pop("project:imported")["priority"] == "4"
    assert after == registry
    assert tree(imported) == folder


def test_a_missing_readme_is_written_with_its_template_snapshot_and_nothing_else(tmp_path, two_project_root, imported):
    (imported / "README.md").unlink()
    before = tree(imported)

    _add(tmp_path, two_project_root, "imported")

    template = README_TEMPLATE.read_bytes()
    assert tree(imported) == before | {
        "README.md": template,
        ".readme-template.md": template,
    }


def test_a_missing_project_cfg_is_written_with_the_defaults_and_nothing_else(tmp_path, two_project_root, imported):
    (imported / "project.cfg").unlink()
    before = tree(imported)

    _add(tmp_path, two_project_root, "imported")

    written = settings(imported)
    assert {key: written.get(key) for key in DEFAULTS} == DEFAULTS | {"project_name": "imported"}
    after = tree(imported)
    del after["project.cfg"]
    assert after == before


def test_a_folder_with_a_legacy_project_cfg_gets_no_second_one(tmp_path, two_project_root, imported):
    (imported / "project.cfg").rename(imported / "PROJECT.cfg")
    before = tree(imported)

    _add(tmp_path, two_project_root, "imported")

    assert tree(imported) == before
    assert "project:imported" in _registered(two_project_root)


@pytest.mark.parametrize(
    ("line", "arguments", "changed"),
    [
        pytest.param(
            "priority = 1",
            ["--priority", "9"],
            {"priority": "9"},
            id="priority with a space before the =",
        ),
        pytest.param(
            "priority=1",
            ["--color", "#9E5A1D"],
            {"dashboard_color": "#9E5A1D"},
            id="first color",
        ),
        pytest.param(
            "priority=1\ndashboard_color=#378ADD",
            ["--color", "#9E5A1D"],
            {"dashboard_color": "#9E5A1D"},
            id="another color",
        ),
    ],
)
def test_a_registered_project_gets_the_given_value_and_keeps_the_rest(
    tmp_path, two_project_root, line, arguments, changed
):
    registry = two_project_root / "projects.cfg"
    registry.write_text(
        registry.read_text(encoding="utf-8").replace("priority=1", line),
        encoding="utf-8",
    )
    expected = _registered(two_project_root)
    expected["project:project-a"] |= changed

    _add(tmp_path, two_project_root, "project-a", *arguments)

    assert _registered(two_project_root) == expected


def test_a_project_with_no_folder_is_refused_and_not_registered(tmp_path, two_project_root):
    before = tree(two_project_root)

    result = run_project_script(tmp_path, two_project_root, "add-project.sh", "--project", "absent")

    assert result.returncode == 2
    assert str(two_project_root / "projects" / "absent") in result.stderr
    assert tree(two_project_root) == before
