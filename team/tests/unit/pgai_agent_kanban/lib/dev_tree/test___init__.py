"""Tests of team/pgai_agent_kanban/lib/dev_tree/__init__.py: the Python readers of a project's dev tree."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.dev_tree import global_dev_tree, project_dev_tree, resolve_dev_tree
from pgai_agent_kanban.lib.dev_tree.__main__ import main as dev_tree_main


@pytest.mark.rule("GIT-02")
@pytest.mark.parametrize(
    ("project_cfg", "variable", "kanban_cfg", "own", "resolved"),
    [
        pytest.param("dev_tree_path = /srv/own", "/srv/variable", "/srv/global", "/srv/own", "/srv/own", id="own"),
        pytest.param("dev_tree_path =", "/srv/variable", "/srv/global", "", "/srv/variable", id="blank"),
        pytest.param("", "", "/srv/global", "", "/srv/global", id="absent"),
        pytest.param("workflow_type = document", "", "", "", "", id="document-project-with-none"),
    ],
)
def test_the_projects_own_dev_tree_comes_before_the_global_setting(
    tmp_path: pathlib.Path, project_cfg: str, variable: str, kanban_cfg: str, own: str, resolved: str
):
    root = tmp_path / "kanban"
    project = root / "projects/demo"
    project.mkdir(parents=True)
    (project / "project.cfg").write_text(f"[project]\n{project_cfg}\n", encoding="utf-8")
    (root / "kanban.cfg").write_text(f"[paths]\ndev_tree_path = {kanban_cfg}\n", encoding="utf-8")

    assert project_dev_tree(project) == own
    assert resolve_dev_tree(root, project, {"PGAI_DEV_TREE_PATH": variable}) == resolved


@pytest.mark.rule("GIT-02")
def test_the_global_setting_is_read_from_the_config_file_the_caller_names(tmp_path: pathlib.Path):
    (tmp_path / "kanban.cfg").write_text("[paths]\ndev_tree_path = /srv/of-the-root\n", encoding="utf-8")
    named = tmp_path / "other.cfg"
    named.write_text("[paths]\ndev_tree_path = /srv/named\n", encoding="utf-8")

    assert global_dev_tree(tmp_path, {}, kanban_cfg=named) == "/srv/named"
    named.unlink()
    assert global_dev_tree(tmp_path, {}, kanban_cfg=named) == ""


@pytest.mark.rule("GIT-02")
def test_the_command_prints_a_global_setting_holding_a_byte_that_is_not_utf8_as_that_byte(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsysbinary
):
    named = tmp_path / "kanban.cfg"
    named.write_bytes(b"[paths]\ndev_tree_path = /srv/donn\xe9es\n")
    monkeypatch.delenv("PGAI_DEV_TREE_PATH", raising=False)

    assert dev_tree_main(["global", "--kanban-cfg", str(named)]) == 0
    assert capsysbinary.readouterr().out == b"/srv/donn\xe9es"
