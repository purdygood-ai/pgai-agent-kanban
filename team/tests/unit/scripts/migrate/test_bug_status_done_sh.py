"""Tests of team/scripts/migrate/bug-status-done.sh: which release tags count as shipped."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.release_items import add_fix_task, status_of
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.4.0"


def _project(tmp_path: pathlib.Path, name: str, dev_tree: pathlib.Path, branch_prefix: str) -> ArchiveSandbox:
    """A project of the shared kanban root whose project.cfg names *dev_tree* and *branch_prefix*."""
    sandbox = ArchiveSandbox(tmp_path, name)
    with (sandbox.project_root / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"dev_tree_path = {dev_tree}\nbranch_prefix = {branch_prefix}\n")
    return sandbox


def _fixed_item(sandbox: ArchiveSandbox, number: int, version: str) -> pathlib.Path:
    """A running bug that a bundle of *version* lists and a DONE task of it names."""
    item = sandbox.add_bug(number, "running")
    add_fix_task(sandbox, number, item, "DONE", version)
    sandbox.add_requirement(version, "done", slug="bug-bundle", bundled=[item])
    return item


def _recover(tmp_path: pathlib.Path, root: pathlib.Path) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    return run_bash(tmp_path, "bash scripts/migrate/bug-status-done.sh", base_env=env)


@pytest.mark.rule("REL-13")
def test_only_a_tag_with_the_projects_own_branch_prefix_makes_its_version_shipped(tmp_path, throwaway_repo):
    sandbox = _project(tmp_path, "demo", throwaway_repo.tree, "ai_")
    tags = {VERSION: f"ai_{VERSION}", "v1.5.0": "v1.5.0", "v1.6.0": "rel_v1.6.0", "v1.7.0": "ai_v1.7.0-draft"}
    for tag in tags.values():
        throwaway_repo.git("tag", tag)
    items = {version: _fixed_item(sandbox, number, version) for number, version in enumerate(tags, start=1)}

    result = _recover(tmp_path, sandbox.root)

    assert result.returncode == 0, result.stderr
    assert {version: status_of(item) for version, item in items.items()} == {
        VERSION: "done",
        "v1.5.0": "running",
        "v1.6.0": "running",
        "v1.7.0": "running",
    }


@pytest.mark.rule("REL-13")
def test_a_project_whose_release_tags_cannot_be_told_closes_nothing_and_the_next_project_is_done(
    tmp_path, throwaway_repo
):
    for tag in (VERSION, f"ai_{VERSION}", f"ai/{VERSION}"):
        throwaway_repo.git("tag", tag)
    plain_folder = tmp_path / "plain-folder"
    plain_folder.mkdir()
    projects = {
        "a-bad-prefix": _project(tmp_path, "a-bad-prefix", throwaway_repo.tree, "ai/"),
        "b-no-repository": _project(tmp_path, "b-no-repository", plain_folder, "ai_"),
        "c-healthy": _project(tmp_path, "c-healthy", throwaway_repo.tree, "ai_"),
    }
    items = {name: _fixed_item(sandbox, 1, VERSION) for name, sandbox in projects.items()}

    result = _recover(tmp_path, projects["c-healthy"].root)

    assert result.returncode == 0, result.stderr
    assert {name: status_of(item) for name, item in items.items()} == {
        "a-bad-prefix": "running",
        "b-no-repository": "running",
        "c-healthy": "done",
    }
    assert str(projects["a-bad-prefix"].project_root / "project.cfg") in result.stderr
    assert str(plain_folder) in result.stderr


@pytest.mark.rule("REL-13")
def test_a_version_shipped_by_one_project_closes_nothing_in_the_next_project(tmp_path, throwaway_repo):
    throwaway_repo.git("tag", f"ai_{VERSION}")
    shipped = _project(tmp_path, "a-shipped", throwaway_repo.tree, "ai_")
    unshipped = _project(tmp_path, "b-unshipped", throwaway_repo.tree, "rel_")
    items = [_fixed_item(sandbox, 1, VERSION) for sandbox in (shipped, unshipped)]

    result = _recover(tmp_path, shipped.root)

    assert result.returncode == 0, result.stderr
    assert [status_of(item) for item in items] == ["done", "running"]
