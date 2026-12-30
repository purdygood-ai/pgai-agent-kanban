"""Tests of tests/fixtures/project_scripts.py."""

from __future__ import annotations

import configparser
import pathlib

import pytest

from tests.fixtures.project_scripts import read_ini, run_project_script, settings

pytestmark = pytest.mark.rule("TEST-29")


def test_a_script_runs_on_the_given_root_and_its_settings_are_read_back(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
):
    result = run_project_script(
        tmp_path,
        two_project_root,
        "create-project.sh",
        "--project",
        "demo",
        "--git-repo",
        "/srv/my repo",
    )
    assert result.returncode == 0, result.stderr
    written = settings(two_project_root / "projects" / "demo")
    assert (written["project_name"], written["git_repo_url"]) == (
        "demo",
        "/srv/my repo",
    )


def test_a_key_written_twice_is_an_error(tmp_path: pathlib.Path):
    cfg = tmp_path / "projects.cfg"
    cfg.write_text("[project:demo]\npriority=1\npriority=2\n", encoding="utf-8")
    with pytest.raises(configparser.DuplicateOptionError):
        read_ini(cfg)
