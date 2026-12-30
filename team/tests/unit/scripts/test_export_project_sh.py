"""Tests of team/scripts/export-project.sh: what the archive holds and what the export leaves alone."""

from __future__ import annotations

import pathlib
import tarfile

import pytest

from tests.fixtures.file_tree import tree
from tests.fixtures.project_scripts import run_project_script
from tests.fixtures.two_project import add_registered_project

pytestmark = pytest.mark.rule("PROJ-04")


@pytest.fixture
def demo(two_project_root: pathlib.Path) -> pathlib.Path:
    """The project demo, one byte of its requirements file not UTF-8."""
    project_dir = add_registered_project(two_project_root, "demo")
    (project_dir / "requirements").mkdir()
    (project_dir / "requirements" / "v0.1.0.md").write_bytes(b"# Caf\xe9\n")
    (two_project_root / "VERSION").write_text("v9.8.7\n", encoding="utf-8")
    return project_dir


@pytest.fixture
def archived(two_project_root: pathlib.Path) -> pathlib.Path:
    """The archive tree of demo: its ledger and one finished bug."""
    archive_dir = two_project_root / "archive" / "demo"
    (archive_dir / "bugs").mkdir(parents=True)
    (archive_dir / "bugs" / "BUG-0001-crash.md").write_text("# crash\n", encoding="utf-8")
    (archive_dir / "ARCHIVE-LEDGER.tsv").write_text("bug\tBUG-0001\n", encoding="utf-8")
    return archive_dir


def _export(tmp_path: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
    """Export demo into an empty folder; the archive, the one file the export made there."""
    out = tmp_path / "out"
    out.mkdir()
    archive = out / "demo.tar.gz"
    result = run_project_script(tmp_path, root, "export-project.sh", "--project", "demo", "--out", str(archive))
    assert result.returncode == 0, result.stderr
    assert list(out.iterdir()) == [archive]
    return archive


def _unpacked(tmp_path: pathlib.Path, archive: pathlib.Path) -> dict[str, bytes | None]:
    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path / "unpacked", filter="data")
    return tree(tmp_path / "unpacked")


def test_the_archive_holds_the_project_its_manifest_and_its_archive_tree(tmp_path, two_project_root, demo, archived):
    contents = _unpacked(tmp_path, _export(tmp_path, two_project_root))

    assert contents.pop("demo/MANIFEST")
    expected = {"demo": None, "demo/ARCHIVE": None}
    expected |= {f"demo/{name}": content for name, content in tree(demo).items()}
    expected |= {f"demo/ARCHIVE/{name}": content for name, content in tree(archived).items()}
    assert contents == expected


def test_a_project_with_nothing_archived_exports_no_archive_tree(tmp_path, two_project_root, demo):
    contents = _unpacked(tmp_path, _export(tmp_path, two_project_root))

    assert contents.keys() - {f"demo/{name}" for name in tree(demo)} == {
        "demo",
        "demo/MANIFEST",
    }


def test_the_manifest_records_the_version_the_project_its_folder_and_its_registration(tmp_path, two_project_root, demo):
    manifest = _unpacked(tmp_path, _export(tmp_path, two_project_root))["demo/MANIFEST"].decode("utf-8")

    head, _, registration = manifest.partition("## registration\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines() if ": " in line and not line.startswith("#"))
    assert fields.pop("export_timestamp")
    assert fields == {
        "kanban_version": "v9.8.7",
        "project_name": "demo",
        "project_root": str(demo),
    }
    assert registration.split() == ["[project:demo]", "priority=3", "enabled=true"]


def test_an_export_leaves_the_kanban_root_as_it_was_and_no_working_file(tmp_path, two_project_root, demo, archived):
    before = tree(two_project_root)

    _export(tmp_path, two_project_root)

    assert tree(two_project_root) == before
    assert [path for path in (tmp_path / "temp").rglob("*") if path.is_file()] == []


def test_a_hidden_file_of_the_project_is_exported_too(tmp_path, two_project_root, demo):
    (demo / ".readme-template.md").write_text("# the template README.md was made from\n", encoding="utf-8")

    contents = _unpacked(tmp_path, _export(tmp_path, two_project_root))

    assert contents.get("demo/.readme-template.md") == b"# the template README.md was made from\n"
