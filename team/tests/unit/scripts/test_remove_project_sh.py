"""Tests of team/scripts/remove-project.sh: when it refuses, and what --force deletes and leaves."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.temp_root import PROJECT_OWNER_MARKER, project_temp_dir
from tests.fixtures.file_tree import tree
from tests.fixtures.project_scripts import read_ini, run_project_script
from tests.fixtures.two_project import add_registered_project

pytestmark = pytest.mark.rule("PROJ-03")


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _temp_subtree(path: pathlib.Path, owner: pathlib.Path) -> pathlib.Path:
    """Make the project temp subtree *path*, marked as the kanban root *owner*'s."""
    _write(path / PROJECT_OWNER_MARKER, f"{owner}\n")
    _write(path / "work" / "notes.txt", "notes\n")
    return path


def _used_project(root: pathlib.Path, name: str) -> list[pathlib.Path]:
    """Register *name* with everything a project that has run leaves; the paths that are its own."""
    locks, task = root / "locks", f"CODER-20260115-001-{name}"
    guard = f"holder=wake-batch\npid=1\nop=wake-batch:coder:{name}\ntask=none\n"
    project_dir = add_registered_project(root, name)
    _write(project_dir / "tasks" / task / "status.md", "## State\nDONE\n")
    _write(locks / "lock-starvation" / name / "coder.state", "deferrals=2\n")
    return [
        project_dir,
        _temp_subtree(root.parent / "temp" / "projects" / name, root),
        _write(locks / f"wake-batch-coder-{name}.record", guard),
        _write(locks / f"wake-batch-coder-{name}.lock", guard),
        locks / "lock-starvation" / name,
        _write(locks / "task-liveness" / f"{task}.record", f"task={task}\n"),
    ]


def _files_outside(parent: pathlib.Path, own: list[pathlib.Path]) -> dict[str, bytes | None]:
    """Every file and folder under *parent* that is none of *own* nor inside one, projects.cfg left out."""
    return {
        name: content
        for name, content in tree(parent).items()
        if not name.endswith("/projects.cfg") and not any((parent / name).is_relative_to(path) for path in own)
    }


@pytest.mark.parametrize(
    ("active_rc", "error", "force"),
    [
        pytest.param(b"v1.2.3", "remove_project.active_rc", [], id="release in flight"),
        pytest.param(
            b"v1.2.3",
            "remove_project.active_rc",
            ["--force"],
            id="release in flight, force",
        ),
        pytest.param(b"next week", "remove_project.release_state_invalid", [], id="invalid field"),
        pytest.param(
            b"next week",
            "remove_project.release_state_invalid",
            ["--force"],
            id="invalid field, force",
        ),
        pytest.param(
            b"v1.2.\xff",
            "remove_project.release_state_invalid",
            ["--force"],
            id="field that is not UTF-8, force",
        ),
        pytest.param(b"v1.2.\xff", "remove_project.release_state_invalid", [], id="field that is not UTF-8"),
        pytest.param(
            b"none\n\n## Notes\nd\xffamaged",
            "remove_project.release_state_invalid",
            ["--force"],
            id="another field that is not UTF-8, force",
        ),
    ],
)
def test_a_project_whose_active_rc_is_set_or_unreadable_is_not_removed(
    tmp_path, two_project_root, active_rc, error, force
):
    _used_project(two_project_root, "demo")
    state = two_project_root / "projects" / "demo" / "release-state.md"
    state.write_bytes(state.read_bytes().replace(b"none", active_rc, 1))
    before = tree(tmp_path)

    result = run_project_script(tmp_path, two_project_root, "remove-project.sh", "--project", "demo", *force)

    assert result.returncode == 2
    assert (parse_error_contract(result.stderr) or {}).get("error") == error
    assert "Traceback" not in result.stderr
    after = tree(tmp_path)
    ledger = str((state.parent / "refusal-ledger.md").relative_to(tmp_path))
    assert error.encode() in (after.pop(ledger, None) or b""), "the refusal is recorded for the project named"
    assert after == before


def test_force_deletes_all_the_kanban_keeps_of_the_project_and_nothing_of_any_other(tmp_path, two_project_root):
    own = _used_project(two_project_root, "app")
    _used_project(two_project_root, "app-two")
    _used_project(two_project_root, "my-app")
    others = _files_outside(tmp_path, own)

    result = run_project_script(tmp_path, two_project_root, "remove-project.sh", "--project", "app", "--force")

    assert result.returncode == 0, result.stderr
    assert [path for path in own if path.exists()] == []
    assert _files_outside(tmp_path, own) == others
    registered = [f"project:{name}" for name in ("project-a", "project-b", "app-two", "my-app")]
    assert read_ini(two_project_root / "projects.cfg").sections() == registered


def test_force_leaves_the_temp_subtree_of_another_installs_project_of_the_same_name(tmp_path, two_project_root):
    other_install = tmp_path / "other-install"
    other_install.mkdir()
    add_registered_project(two_project_root, "demo")
    theirs = _temp_subtree(tmp_path / "temp" / "projects" / "demo", other_install)
    before = tree(theirs)
    ours = _temp_subtree(
        pathlib.Path(project_temp_dir(tmp_path / "temp", "demo", two_project_root)),
        two_project_root,
    )
    assert ours != theirs

    result = run_project_script(tmp_path, two_project_root, "remove-project.sh", "--project", "demo", "--force")

    assert result.returncode == 0, result.stderr
    assert not ours.exists()
    assert tree(theirs) == before


def test_without_force_the_project_is_unregistered_and_all_its_files_stay(tmp_path, two_project_root):
    _used_project(two_project_root, "demo")
    before = _files_outside(tmp_path, [])

    result = run_project_script(tmp_path, two_project_root, "remove-project.sh", "--project", "demo")

    assert result.returncode == 0, result.stderr
    assert read_ini(two_project_root / "projects.cfg").sections() == [
        "project:project-a",
        "project:project-b",
    ]
    assert _files_outside(tmp_path, []) == before


def test_a_dry_run_of_force_lists_what_would_go_and_removes_nothing(tmp_path, two_project_root):
    own = _used_project(two_project_root, "demo")
    before = tree(tmp_path)

    result = run_project_script(
        tmp_path,
        two_project_root,
        "remove-project.sh",
        "--project",
        "demo",
        "--dry-run",
        "--force",
    )

    assert result.returncode == 0, result.stderr
    listed = {word for line in result.stdout.splitlines() for word in line.split()}
    assert [path for path in own if str(path) not in listed] == []
    assert tree(tmp_path) == before


@pytest.mark.parametrize("force", [[], ["--force"]], ids=["unregister", "force"])
def test_a_misspelled_project_name_is_named_in_the_report_and_changes_nothing(tmp_path, two_project_root, force):
    before = tree(two_project_root)

    result = run_project_script(tmp_path, two_project_root, "remove-project.sh", "--project", "projet-a", *force)

    # A project that is not there counts as removed: exit 0.
    assert result.returncode == 0, result.stderr
    assert "projet-a" in result.stdout + result.stderr
    assert tree(two_project_root) == before
