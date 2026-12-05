"""
test_dashboard_last_shipped_source.py
=====================================
data.sh's "last 5 shipped" block (LAST_SHIPPED_*) lists the project's own
release tags: those in the project's dev tree (pp_dev_tree_path) that carry
its tag prefix, never the tags of the checkout the script runs from. When
that dev tree is unconfigured, missing or not a git repository, the slots
stay empty and LAST_SHIPPED_NOTE says why; show-progress.sh prints that note
in place of "(no tags yet)".

Every kanban root and repository is built under tmp_path; a PATH-shadowing
git stub records any network git call.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.dashboard_render_fixture import (
    build_dashboard_project_root,
    clean_subprocess_env,
    run_dashboard_script,
)
from tests.fixtures.git_network_stub import install_git_network_stub

_DASHBOARD_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "dashboard"
_TIMEOUT_SECONDS = 30


def _run(script: str, args: list[str], kanban_root: pathlib.Path, tmp_path: pathlib.Path):
    env = clean_subprocess_env(kanban_root=kanban_root)
    log_file = tmp_path / "network-calls.log"
    env.update(install_git_network_stub(tmp_path / "stub-bin", log_file))
    # Each test's own temp root, so no other test's data.sh snapshot is read.
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "scratch")
    result = run_dashboard_script(["bash", str(_DASHBOARD_DIR / script), *args], env=env, timeout=_TIMEOUT_SECONDS)
    assert result.returncode == 0, result.stderr
    assert not log_file.exists(), log_file.read_text(encoding="utf-8")
    return result


def _fields(stdout: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


def _data(fixture, tmp_path: pathlib.Path) -> dict[str, str]:
    args = ["--project", fixture.project_name, "--kanban-root", str(fixture.kanban_root)]
    return _fields(_run("data.sh", args, fixture.kanban_root, tmp_path).stdout)


def _git(repo: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_last_shipped_lists_the_projects_own_dev_tree_tags(tmp_path):
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="valid")
    fields = _data(fixture, tmp_path)
    assert fields["LAST_SHIPPED_1"] == "v0.1.0", fields
    assert fields["LAST_SHIPPED_AGO_1"].endswith(" ago"), fields
    assert fields["LAST_SHIPPED_2"] == "", fields
    assert fields["LAST_SHIPPED_NOTE"] == "", fields


def test_last_shipped_keeps_to_the_projects_tag_prefix(tmp_path):
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="valid")
    for tag in ("ai_v0.2.0", "ai_v0.10.0", "other_v9.0.0"):
        _git(fixture.dev_tree_path, "tag", tag)
    cfg = fixture.kanban_root / "projects" / fixture.project_name / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[project]\n", "[project]\nbranch_prefix = ai_\n", 1))
    fields = _data(fixture, tmp_path)
    shipped = [fields[f"LAST_SHIPPED_{i}"] for i in range(1, 6)]
    assert shipped == ["ai_v0.10.0", "ai_v0.2.0", "", "", ""], fields


@pytest.mark.parametrize("dev_tree_mode", ["unconfigured", "missing", "not_a_repo"])
def test_an_unreadable_dev_tree_is_named_not_shown_as_no_tags(tmp_path, dev_tree_mode):
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode=dev_tree_mode)
    fields = _data(fixture, tmp_path)
    assert all(fields[f"LAST_SHIPPED_{i}"] == "" for i in range(1, 6)), fields
    note = fields["LAST_SHIPPED_NOTE"]
    assert note.startswith("git tree not available: "), fields
    if fixture.dev_tree_path is not None:
        assert str(fixture.dev_tree_path) in note

    args = ["--kanban-root", str(fixture.kanban_root), "--project", fixture.project_name]
    progress = _run("show-progress.sh", args, fixture.kanban_root, tmp_path).stdout
    assert f"({note})" in progress, progress
    assert "(no tags yet)" not in progress, progress
