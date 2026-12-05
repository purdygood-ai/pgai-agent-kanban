"""
test_dashboard_git_status_index_lock.py
=======================================
The dashboard's git pane (``scripts/dashboard/git-status.sh``) reads the dev
tree without writing to it: its ``git status`` runs with optional locks off,
so it never takes ``.git/index.lock`` or rewrites ``.git/index`` -- an agent's
git command in the same tree at that moment never meets a held index lock.

Covered:

  * with a tracked file whose stat data no longer matches the index (the
    state in which a plain ``git status`` refreshes and rewrites the index),
    a render leaves ``.git/index`` byte-identical with the same inode and
    modification time, and leaves no ``.git/index.lock`` behind;
  * the render still reports the tree's changes (an untracked file shows up
    under Uncommitted Changes);
  * the Branch section reads "in sync" only from counts git produced: with
    ``git rev-list`` shimmed to exit 128 it shows an unknown sync state,
    never "in sync".

The fixture is the throwaway kanban root and local dev tree of
tests/fixtures/nondefault_git_config.py; no network remote or live install is
touched.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

from tests.fixtures import nondefault_git_config as nd
from tests.fixtures.binary_guard import require_binary

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_GIT_STATUS_SH = _TEAM_DIR / "scripts" / "dashboard" / "git-status.sh"


@pytest.fixture
def fx(tmp_path: pathlib.Path) -> nd.NonDefaultGitConfigRoot:
    require_binary("git", label="dashboard-git-status-index-lock")
    return nd.build_nondefault_git_config_root(tmp_path)


def _index_snapshot(index: pathlib.Path) -> tuple[bytes, int, int]:
    info = index.stat()
    return index.read_bytes(), info.st_ino, info.st_mtime_ns


def test_git_pane_render_leaves_the_index_untouched(fx: nd.NonDefaultGitConfigRoot) -> None:
    tracked = fx.dev_tree / fx.git("ls-files").splitlines()[0]
    # Same content, older mtime: the index's stat data for this entry is stale.
    os.utime(tracked, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    (fx.dev_tree / "untracked-note.txt").write_text("note\n", encoding="utf-8")
    index = fx.dev_tree / ".git" / "index"
    before = _index_snapshot(index)

    result = subprocess.run(
        [str(_GIT_STATUS_SH), "--project", fx.project],
        capture_output=True,
        text=True,
        env=fx.env({"NO_COLOR": "1"}),
        cwd=str(fx.root),
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "untracked" in result.stdout, result.stdout
    assert _index_snapshot(index) == before
    assert not (fx.dev_tree / ".git" / "index.lock").exists()


def _render(fx: nd.NonDefaultGitConfigRoot, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(_GIT_STATUS_SH), "--project", fx.project],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(fx.root),
        timeout=60,
        check=False,
    )


def _branch_line(stdout: str) -> str:
    return next(line for line in stdout.splitlines() if line.lstrip().startswith("Current:"))


def test_git_pane_reports_in_sync_from_counted_commits(fx: nd.NonDefaultGitConfigRoot) -> None:
    result = _render(fx, fx.env({"NO_COLOR": "1"}))

    assert result.returncode == 0, (result.stdout, result.stderr)
    line = _branch_line(result.stdout)
    assert f"in sync with {nd.REMOTE_NAME}/" in line, line
    assert "unknown" not in line, line


def test_git_pane_shows_unknown_sync_when_rev_list_fails(fx: nd.NonDefaultGitConfigRoot) -> None:
    real_git = shutil.which("git", path=fx.env()["PATH"])
    assert real_git, "git must be on the fixture PATH"
    shim_dir = fx.root / "tmp" / "git-shim"
    shim_dir.mkdir(parents=True)
    shim = shim_dir / "git"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'for arg in "$@"; do [[ "$arg" == rev-list ]] && exit 128; done\n'
        f'exec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env = fx.env({"NO_COLOR": "1"})
    env["PATH"] = f"{shim_dir}{os.pathsep}{env['PATH']}"

    result = _render(fx, env)

    assert result.returncode == 0, (result.stdout, result.stderr)
    line = _branch_line(result.stdout)
    assert "sync unknown" in line, line
    assert "in sync" not in line, line
