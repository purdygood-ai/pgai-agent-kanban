"""Tests of tests/fixtures/project_dev_tree.py."""

from __future__ import annotations

import configparser
import pathlib

import pytest
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.project_scripts import settings
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("TEST-29")


def _settings(root: pathlib.Path, project: str) -> dict[str, str]:
    parser = configparser.ConfigParser()
    parser.read(root / "projects" / project / "project.cfg", encoding="utf-8")
    return dict(parser["project"])


def test_the_project_names_the_tree_and_the_prefix_and_keeps_its_other_settings(two_project_root, tmp_path):
    before = _settings(two_project_root, "project-a")
    use_dev_tree(two_project_root, "project-a", tmp_path / "tree", "rel_")
    own = {"dev_tree_path": str(tmp_path / "tree"), "branch_prefix": "rel_"}
    assert _settings(two_project_root, "project-a") == {**before, **own}


def test_the_other_project_is_left_as_it_was(two_project_root, tmp_path):
    before = _settings(two_project_root, "project-b")
    use_dev_tree(two_project_root, "project-a", tmp_path / "tree", "ai_")
    assert _settings(two_project_root, "project-b") == before


def test_the_tree_and_the_prefix_are_set_for_the_named_project_only(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
):
    projects = two_project_root / "projects"
    others = settings(projects / "project-b")
    before = settings(projects / "project-a")

    use_dev_tree(two_project_root, "project-a", tmp_path / "tree", "rel_")

    own = {"dev_tree_path": str(tmp_path / "tree"), "branch_prefix": "rel_"}
    assert settings(projects / "project-a") == before | own
    assert settings(projects / "project-b") == others


def test_the_kanbans_own_lookup_finds_the_tree(two_project_root: pathlib.Path, tmp_path: pathlib.Path):
    tree = tmp_path / "tree"
    tree.mkdir()
    use_dev_tree(two_project_root, "project-a", tree, "ai_")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root)},
    )

    found = run_bash(
        tmp_path,
        'source scripts/lib/project_paths.sh && pp_load_project_repo_root project-a && printf %s "$PP_REPO_ROOT"',
        base_env=env,
    )

    assert (found.returncode, found.stdout) == (0, str(tree)), found.stderr
