"""Tests of team/scripts/recover-rejected.sh."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tree_snapshot import changes, snapshot
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "project-a"
DRAFT = "# A draft\n\nbody\n"


def _quarantine(root: pathlib.Path, location: str, name: str, *, origin: str | None = None) -> pathlib.Path:
    """Put *name* in *location* of the project, with a sidecar naming *origin*, and count it and a neighbor."""
    project = root / "projects" / PROJECT
    for folder in ("priority", "bugs", "requirements", ".discovery-state", location):
        (project / folder).mkdir(parents=True, exist_ok=True)
    held = project / location / name
    held.write_text(DRAFT, encoding="utf-8")
    if origin:
        held.with_name(f"{name}.reason").write_text(
            f"original_type={origin}\noriginal_dir={project / origin}\nreason=malformed filename\nretry_count=0\n",
            encoding="utf-8",
        )
    _counter_file(root).write_text(
        f"{name}\t3\t2026-01-15T12:00:00Z\tmalformed\nother-{name}\t2\t2026-01-15T12:00:00Z\tmalformed\n",
        encoding="utf-8",
    )
    return held


def _counter_file(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / ".discovery-state/rejected-counts.tsv"


def _counted_names(root: pathlib.Path) -> list[str]:
    return [line.split("\t")[0] for line in _counter_file(root).read_text(encoding="utf-8").splitlines()]


def _recover(tmp_path: pathlib.Path, root: pathlib.Path, *arguments: str) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    command = shlex.join(["bash", "scripts/recover-rejected.sh", "--project", PROJECT, *arguments])
    return run_bash(tmp_path, command, base_env=env)


@pytest.mark.rule("INTAKE-07")
@pytest.mark.parametrize(
    ("location", "name", "recorded_origin", "came_from"),
    [
        pytest.param("rejected", "BUG-7 wrong folder.md", "priority", "priority", id="project-folder-with-sidecar"),
        pytest.param("rejected", "BUG-7-short-number.md", None, "bugs", id="project-folder-without-sidecar"),
        pytest.param("requirements/.rejected", "v1.2-bad.md", None, "requirements", id="legacy-intake-folder"),
    ],
)
def test_a_quarantined_file_returns_to_the_folder_it_came_from_and_its_counter_is_cleared(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    location: str,
    name: str,
    recorded_origin: str | None,
    came_from: str,
) -> None:
    held = _quarantine(two_project_root, location, name, origin=recorded_origin)

    result = _recover(tmp_path, two_project_root, "--file", name)

    assert result.returncode == 0, result.stderr
    assert (two_project_root / "projects" / PROJECT / came_from / name).read_text(encoding="utf-8") == DRAFT
    assert not held.exists()
    assert _counted_names(two_project_root) == [f"other-{name}"]


@pytest.mark.rule("INTAKE-07")
def test_a_file_recovered_under_a_new_name_clears_the_counter_of_its_old_name(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    held = _quarantine(two_project_root, "rejected", "PRIORITY-7-faster-boot.md", origin="priority")
    corrected = "PRIORITY-0007-faster-boot.md"

    result = _recover(tmp_path, two_project_root, "--file", held.name, "--rename", corrected)

    assert result.returncode == 0, result.stderr
    intake = two_project_root / "projects" / PROJECT / "priority"
    assert [path.name for path in intake.glob("*.md")] == [corrected]
    assert (intake / corrected).read_text(encoding="utf-8") == DRAFT
    assert not held.exists()
    assert _counted_names(two_project_root) == [f"other-{held.name}"]


@pytest.mark.rule("INTAKE-07")
def test_a_file_whose_intake_folder_cannot_be_told_is_refused_and_stays_quarantined(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    held = _quarantine(two_project_root, "rejected", "notes.md")

    result = _recover(tmp_path, two_project_root, "--file", held.name)

    assert result.returncode != 0
    assert "recover_rejected.origin_unknown" in result.stderr
    assert held.read_text(encoding="utf-8") == DRAFT
    assert _counted_names(two_project_root) == [held.name, f"other-{held.name}"]


@pytest.mark.rule("INTAKE-02")
@pytest.mark.parametrize(
    "new_name",
    [
        pytest.param("../bugs/BUG-0007-faster-boot.md", id="a-sibling-folder"),
        pytest.param("PRIORITY-0007-a/../../../../escape.md", id="climbing-out-of-the-project"),
        pytest.param("{root}/escape.md", id="absolute-path"),
        pytest.param("..", id="the-folder-above"),
    ],
)
def test_a_new_name_that_is_a_path_is_refused_and_nothing_leaves_quarantine(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, new_name: str
) -> None:
    held = _quarantine(two_project_root, "rejected", "PRIORITY-7-faster-boot.md", origin="priority")
    # The folder the climbing name passes through exists, so only the refusal keeps the file in.
    (two_project_root / "projects" / PROJECT / "priority" / "PRIORITY-0007-a").mkdir()
    before = snapshot(two_project_root)

    result = _recover(
        tmp_path, two_project_root, "--file", held.name, "--rename", new_name.format(root=two_project_root)
    )

    assert result.returncode != 0
    assert "recover_rejected.rename_not_basename" in result.stderr
    # The refusal is noted in the project's refusal ledger; no other file changes.
    assert changes(before, snapshot(two_project_root)) == [f"projects/{PROJECT}/refusal-ledger.md"]


def _folder(path: pathlib.Path) -> None:
    path.mkdir()


def _dangling_link(path: pathlib.Path) -> None:
    path.symlink_to(path.with_name("nowhere"))


def _file(path: pathlib.Path) -> None:
    path.write_text("# Another draft\n", encoding="utf-8")


@pytest.mark.rule("INTAKE-07")
@pytest.mark.parametrize(
    ("new_name", "occupy", "kind"),
    [
        pytest.param(".rejected", _folder, "folder", id="the-quarantine-folders-name"),
        pytest.param("notes", _folder, "folder", id="another-folder"),
        pytest.param("PRIORITY-0007-gone.md", _dangling_link, "link", id="a-link-to-nothing"),
        pytest.param("PRIORITY-0007-taken.md", _file, "file", id="a-file"),
    ],
)
def test_a_new_name_that_is_the_quarantine_folders_restores_the_file_or_fails(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, new_name: str, occupy, kind: str
) -> None:
    held = _quarantine(two_project_root, "rejected", "PRIORITY-7-faster-boot.md", origin="priority")
    intake = two_project_root / "projects" / PROJECT / "priority"
    occupy(intake / new_name)

    result = _recover(tmp_path, two_project_root, "--file", held.name, "--rename", new_name)

    assert result.returncode == 1, result.stdout
    assert f"is a {kind}: {intake / new_name}" in result.stderr
    assert held.read_text(encoding="utf-8") == DRAFT
    assert [path for path in intake.rglob("*") if path.is_file() and path.read_text(encoding="utf-8") == DRAFT] == []
    assert _counted_names(two_project_root) == [held.name, f"other-{held.name}"]
