"""Tests of team/scripts/create-project.sh: the project it lays down, its registration and its refusals."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.cm.read_state_field import validate_release_state_fields
from pgai_agent_kanban.ops.projects import PROJECT_CFG_KEYS
from tests.fixtures.file_tree import tree
from tests.fixtures.project_scripts import read_ini, run_project_script, settings
from tests.fixtures.two_project import build_two_project_root

pytestmark = pytest.mark.rule("PROJ-01")

TEAM = pathlib.Path(__file__).resolve().parents[3]
README_TEMPLATE = TEAM / "templates" / "project" / "README-TEMPLATE.md"

# docs/OPERATIONS.md, "Document project vs release project (out of the box)".
SKELETON = {
    "tasks",
    "bugs",
    "priority",
    "requirements",
    "artifacts",
    "release-notes",
    "logs",
}
DOCUMENT_QUEUES = {f"{name}_backlog.md" for name in ("pm", "writer", "tester", "cm", "bug", "priority")}
RELEASE_QUEUES = DOCUMENT_QUEUES | {"coder_backlog.md"}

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


def _keys_named(cfg: pathlib.Path) -> set[tuple[str, str]]:
    """The (section, key) pairs of the file, active or commented out."""
    named, section = set(), ""
    for line in cfg.read_text(encoding="utf-8").splitlines():
        if header := re.match(r"\[([^\]]+)\]\s*$", line):
            section = header.group(1)
        elif key := re.match(r"(?:#\s*)?(\w+)\s*=", line):
            named.add((section, key.group(1)))
    return named


@pytest.fixture(scope="module")
def created_root(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """A root of two projects after `create-project.sh --project demo`; the tests only read it."""
    tmp_path = tmp_path_factory.mktemp("created")
    root = build_two_project_root(tmp_path)
    result = run_project_script(tmp_path, root, "create-project.sh", "--project", "demo")
    assert result.returncode == 0, result.stderr
    return root


@pytest.fixture
def demo(created_root: pathlib.Path) -> pathlib.Path:
    return created_root / "projects" / "demo"


def test_a_new_project_has_every_folder_and_queue_of_a_release_project(demo):
    folders = {path.name for path in demo.iterdir() if path.is_dir()}

    assert SKELETON - folders == set()
    assert {path.name for path in (demo / "tasks/queues").glob("*.md")} == RELEASE_QUEUES


def test_a_new_projects_intake_folders_hold_their_readme_and_template_and_no_item(demo):
    templates = {"bugs": "BUG", "priority": "PRIORITY", "requirements": "REQUIREMENTS"}
    source = TEAM / "templates" / "project" / "release"

    for folder, kind in templates.items():
        assert tree(demo / folder) == {
            "README.md": (source / f"README-{folder}.md").read_bytes(),
            "templates": None,
            f"templates/{kind}-TEMPLATE.md": (source / f"{kind}-TEMPLATE.md").read_bytes(),
        }


def test_a_new_project_cfg_names_every_key_the_kanban_reads(demo):
    assert [pair for pair in PROJECT_CFG_KEYS if pair not in _keys_named(demo / "project.cfg")] == []


def test_a_new_project_cfg_carries_the_documented_defaults(demo):
    written = settings(demo)

    assert {key: written.get(key) for key in DEFAULTS} == DEFAULTS


def test_a_new_project_has_a_valid_release_state_with_no_release_recorded(demo):
    fields = validate_release_state_fields(str(demo / "release-state.md"))

    assert {field.heading: field.value for field in fields if field.value != "none"} == {}


def test_a_new_projects_readme_is_the_shipped_template(demo):
    assert (demo / "README.md").read_bytes() == README_TEMPLATE.read_bytes()


def test_a_new_project_is_registered_once_beside_the_projects_already_there(
    created_root,
):
    registry = read_ini(created_root / "projects.cfg")

    assert registry.sections() == [
        "project:project-a",
        "project:project-b",
        "project:demo",
    ]


def test_the_values_given_on_the_command_line_are_the_ones_written(tmp_path, two_project_root):
    values = {
        "workflow_type": "document",
        "max_patch": "5",
        "max_minor": "4",
        "max_major": "3",
        "git_remote_name": "upstream",
        "dev_tree_path": str(tmp_path / "clone"),
        "git_repo_url": "git@example.com:org/demo.git",
    }
    flags = [
        "workflow-type",
        "max-patch",
        "max-minor",
        "max-major",
        "git-remote",
        "dev-tree",
        "git-repo",
    ]
    arguments = [word for flag, value in zip(flags, values.values()) for word in (f"--{flag}", value)]
    arguments += ["--priority", "7", "--color", "#9E5A1D"]

    result = run_project_script(tmp_path, two_project_root, "create-project.sh", "--project", "demo", *arguments)

    assert result.returncode == 0, result.stderr
    project_dir = two_project_root / "projects" / "demo"
    written = settings(project_dir)
    assert {key: written.get(key) for key in values} == values
    assert {path.name for path in (project_dir / "tasks/queues").glob("*.md")} == DOCUMENT_QUEUES
    registered = read_ini(two_project_root / "projects.cfg")["project:demo"]
    assert (registered["priority"], registered["dashboard_color"]) == ("7", "#9E5A1D")


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(["--project", "My_App"], id="project name outside the rule"),
        pytest.param(["--project", "../escape"], id="project name that is a path"),
        pytest.param(
            ["--project", "demo", "--workflow-type", "bogus"],
            id="unknown workflow type",
        ),
        pytest.param(
            ["--project", "demo", "--git-remote", "up stream"],
            id="remote name with a space",
        ),
        pytest.param(
            ["--project", "demo", "--git-remote", "up..stream"],
            id="remote name with two dots",
        ),
    ],
)
def test_a_value_the_kanban_cannot_use_is_refused_with_nothing_written(tmp_path, two_project_root, arguments):
    before = tree(two_project_root)

    result = run_project_script(tmp_path, two_project_root, "create-project.sh", *arguments)

    assert result.returncode == 1
    assert arguments[-1] in result.stderr
    assert tree(two_project_root) == before
    assert not (two_project_root / "escape").exists()


def test_a_project_named_like_a_kanban_folder_is_created_like_any_other(tmp_path, two_project_root):
    result = run_project_script(tmp_path, two_project_root, "create-project.sh", "--project", "templates")

    assert result.returncode == 0, result.stderr
    assert settings(two_project_root / "projects" / "templates")["project_name"] == "templates"
    assert "project:templates" in read_ini(two_project_root / "projects.cfg").sections()


def test_creating_a_project_whose_folder_exists_is_refused_and_changes_nothing(tmp_path, two_project_root):
    before = tree(two_project_root)

    result = run_project_script(tmp_path, two_project_root, "create-project.sh", "--project", "project-a")

    assert result.returncode == 2
    assert str(two_project_root / "projects" / "project-a") in result.stderr
    assert tree(two_project_root) == before
