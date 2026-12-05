"""
test_migrate_projects_cfg.py
============================
team/scripts/migrate/projects-cfg.sh resolves its kanban root through the
shared bootstrap prelude (team/scripts/lib/env_bootstrap.sh): with both
root variables unset it acts on the installed root it was run from, read
from that root's shell-env, and with no shell-env a real run stops with the
shared bootstrap error while --help still prints its usage and exits 0.

Every root is a throwaway under pytest's tmp_path, with the repo's scripts/
linked in and HOME pointed at a scratch directory; no live kanban root is
read or written.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_BOOTSTRAP_REFUSAL = "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at"


def _installed_root(tmp_path: pathlib.Path, *, with_shell_env: bool = True) -> pathlib.Path:
    """An install-shaped root outside HOME: scripts/ and config/ linked in, an
    INI projects.cfg and, optionally, a shell-env exporting the root."""
    root = tmp_path / "installed_elsewhere"
    root.mkdir()
    (root / "scripts").symlink_to(_TEAM_DIR / "scripts", target_is_directory=True)
    (root / "config").symlink_to(_TEAM_DIR / "config", target_is_directory=True)
    (root / "projects.cfg").write_text("[project:demo]\npriority = 1\n", encoding="utf-8")
    if with_shell_env:
        (root / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{root}"\n', encoding="utf-8")
    return root


def _run_unrooted(tmp_path: pathlib.Path, root: pathlib.Path, *args: str):
    """Run the installed copy with both root variables unset and HOME a scratch directory."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    result = run_bash(
        tmp_path,
        "unset KANBAN_ROOT PGAI_AGENT_KANBAN_ROOT_PATH PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME\n"
        f"bash '{root}/scripts/migrate/projects-cfg.sh' {' '.join(args)}\n",
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp")},
    )
    return result, home


def test_both_roots_unset_acts_on_the_installed_root_it_was_run_from(tmp_path: pathlib.Path) -> None:
    root = _installed_root(tmp_path)
    result, home = _run_unrooted(tmp_path, root, "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Kanban root: {root}\n" in result.stdout, result.stdout
    assert f"projects.cfg: {root}/projects.cfg\n" in result.stdout, result.stdout
    assert "already in INI format" in result.stdout
    assert list(home.iterdir()) == [], "the run wrote under HOME"


def test_no_shell_env_stops_with_the_bootstrap_error(tmp_path: pathlib.Path) -> None:
    root = _installed_root(tmp_path, with_shell_env=False)
    result, _home = _run_unrooted(tmp_path, root, "--dry-run")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{_BOOTSTRAP_REFUSAL} {root}/shell-env" in result.stderr, result.stderr
    assert "Kanban root:" not in result.stdout


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_answers_without_a_root(tmp_path: pathlib.Path, flag: str) -> None:
    root = _installed_root(tmp_path, with_shell_env=False)
    result, _home = _run_unrooted(tmp_path, root, flag)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Usage:" in result.stdout
    assert result.stderr == ""
