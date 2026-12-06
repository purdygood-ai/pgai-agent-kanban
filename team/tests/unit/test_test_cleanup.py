"""
test_test_cleanup.py
====================
Behavioral tests for ``team/scripts/cleanup/test-cleanup.sh``: which leaked
test folders it lists (dry run) and removes (``--delete``).

Every run points the system temp folder (``TMPDIR``), the kanban temp
root (``PGAI_AGENT_KANBAN_TEMP_DIR``) and the kanban root
(``PGAI_AGENT_KANBAN_ROOT_PATH``) at folders inside ``tmp_path``; the real
``/tmp`` is never scanned and nothing under it is removed. A held wake lock
is one the test process itself takes in that scratch root. A folder inside a
project temp subtree whose owner marker (``.kanban-root``) names another
kanban root is never removed. A stale unit-test scratch root is listed both
where the unit runner makes it (``<kanban temp root>/test-runs/``) and
directly in the system temp folder, where earlier versions made it; one whose
runner record (``.runner-record``) names a process still running -- this
test process -- is kept with one line naming it, however old it looks.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import time

import pytest

from pgai_agent_kanban.ops.locks import acquire_lock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "cleanup" / "test-cleanup.sh"

# Two hours: well past the script's 60-minute age threshold.
_STALE_AGE_S = 2 * 60 * 60


def _make_dir(parent: pathlib.Path, name: str, *, stale: bool) -> pathlib.Path:
    """Create *parent*/*name* holding one file; age the folder itself when *stale*."""
    path = parent / name
    path.mkdir(parents=True)
    (path / "inside.txt").write_text("in use\n", encoding="utf-8")
    if stale:
        old = time.time() - _STALE_AGE_S
        os.utime(path, (old, old))
    return path


def _run(tmp_path: pathlib.Path, system_tmp: pathlib.Path, kanban_tmp: pathlib.Path, *args: str):
    root = tmp_path / "kanban_root"
    root.mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "TMPDIR": str(system_tmp),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(kanban_tmp),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        },
    )
    return subprocess.run(
        ["bash", str(_SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL
    )


@pytest.fixture
def temp_folders(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """A scratch system temp folder and kanban temp root, seeded with one
    folder of each kind the script must tell apart."""
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    return {
        "system_tmp": system_tmp,
        "kanban_tmp": kanban_tmp,
        "foreign_tmp": _make_dir(system_tmp, "tmp.foreign", stale=True),
        "stale_run_root": _make_dir(system_tmp, "pgai-test-run.Ab12Cd", stale=True),
        "fresh_run_root": _make_dir(system_tmp, "pgai-test-run.Fresh1", stale=False),
        "kanban_stale_tmp": _make_dir(kanban_tmp, "tmp.kanban", stale=True),
        "kanban_fresh_tmp": _make_dir(kanban_tmp, "tmp.recent", stale=False),
        "kanban_live_named": _make_dir(kanban_tmp, "crontab_seam.Xy12Zw", stale=True),
        "runs_stale_root": _make_dir(kanban_tmp / "test-runs", "pgai-test-run.Old123", stale=True),
        "runs_fresh_root": _make_dir(kanban_tmp / "test-runs", "pgai-test-run.New123", stale=False),
        "runs_other": _make_dir(kanban_tmp / "test-runs", "tmp.notarun", stale=True),
    }


def test_dry_run_lists_only_the_kanbans_own_stale_test_folders(
    tmp_path: pathlib.Path, temp_folders: dict[str, pathlib.Path]
) -> None:
    result = _run(tmp_path, temp_folders["system_tmp"], temp_folders["kanban_tmp"])

    assert result.returncode == 0, result.stderr
    listed = {line for line in result.stdout.splitlines() if line.startswith("/")}
    assert listed == {
        str(temp_folders["stale_run_root"]),
        str(temp_folders["kanban_stale_tmp"]),
        str(temp_folders["runs_stale_root"]),
    }, result.stdout
    assert "Dry run: 3 stale kanban test directories" in result.stdout
    for path in temp_folders.values():
        assert path.exists(), f"the dry run removed {path}"


def test_delete_removes_the_listed_folders_and_leaves_a_foreign_tmp_folder(
    tmp_path: pathlib.Path, temp_folders: dict[str, pathlib.Path]
) -> None:
    result = _run(tmp_path, temp_folders["system_tmp"], temp_folders["kanban_tmp"], "--delete")

    assert result.returncode == 0, result.stderr
    assert "Removing 3 stale kanban test directories" in result.stdout
    assert not temp_folders["stale_run_root"].exists()
    assert not temp_folders["kanban_stale_tmp"].exists()
    assert not temp_folders["runs_stale_root"].exists()
    kept_names = ("foreign_tmp", "fresh_run_root", "kanban_fresh_tmp", "kanban_live_named", "runs_fresh_root", "runs_other")
    for kept in kept_names:
        assert temp_folders[kept].exists(), f"--delete removed {kept}: {temp_folders[kept]}"
    assert (temp_folders["foreign_tmp"] / "inside.txt").read_text(encoding="utf-8") == "in use\n"


def test_a_kanban_temp_root_that_is_the_system_temp_folder_lists_no_tmp_folder(
    tmp_path: pathlib.Path, temp_folders: dict[str, pathlib.Path]
) -> None:
    """With PGAI_AGENT_KANBAN_TEMP_DIR naming the system temp folder itself, a
    tmp.* folder there cannot be told apart from another program's, so only
    the pgai-test-run.* scratch root is listed."""
    system_tmp = temp_folders["system_tmp"]
    result = _run(tmp_path, system_tmp, system_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert "Removing 1 stale kanban test directory" in result.stdout
    assert temp_folders["foreign_tmp"].exists()
    assert not temp_folders["stale_run_root"].exists()


def test_nothing_stale_reports_so_and_removes_nothing(tmp_path: pathlib.Path) -> None:
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    foreign = _make_dir(system_tmp, "tmp.foreign", stale=True)

    result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert "No stale kanban test directories found" in result.stdout
    assert foreign.exists()


@pytest.mark.parametrize("lock_name", ["repo-wake-demo.lock", "wake-batch-coder-demo.lock"])
def test_delete_leaves_every_folder_while_a_wake_lock_is_held(tmp_path: pathlib.Path, lock_name: str) -> None:
    """A running wake's agent may own a tmp.* folder in the kanban temp root:
    while a wake lock is held, --delete removes nothing and says why."""
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    in_use = _make_dir(kanban_tmp, "tmp.abcdefghij", stale=True)
    run_root = _make_dir(system_tmp, "pgai-test-run.Ab12Cd", stale=True)
    lock_file = tmp_path / "kanban_root" / "locks" / lock_name

    with acquire_lock(lock_file, holder="wake-chain", pid=os.getpid(), op="wake-chain:demo", task="none"):
        result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")
        record_while_held = lock_file.read_text(encoding="utf-8")

    assert result.returncode == 0, result.stderr
    assert in_use.exists() and run_root.exists(), result.stdout
    assert "Left 2 stale kanban test directories in place because a wake is running" in result.stdout
    assert f"{lock_name} (holder=wake-chain pid={os.getpid()}" in result.stdout
    assert "A later run removes them once no wake lock is held." in result.stdout
    assert f"pid={os.getpid()}" in record_while_held, "the lock record changed while held"

    later = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert later.returncode == 0, later.stderr
    assert "Removing 2 stale kanban test directories" in later.stdout
    assert not in_use.exists() and not run_root.exists()


def test_a_wake_lock_whose_holder_has_ended_does_not_keep_the_folders(tmp_path: pathlib.Path) -> None:
    """A lock file a killed wake left behind names a process that no longer
    runs: it is not held, so --delete removes the folder and leaves the file."""
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    in_use = _make_dir(kanban_tmp, "tmp.abcdefghij", stale=True)
    ended = subprocess.Popen(["true"])
    ended.wait()
    lock_file = tmp_path / "kanban_root" / "locks" / "repo-wake-demo.lock"
    lock_file.parent.mkdir(parents=True)
    record = f"holder=wake-chain\npid={ended.pid}\nop=wake-chain:demo\ntask=none\n"
    lock_file.write_text(record, encoding="utf-8")

    result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert "Removing 1 stale kanban test directory" in result.stdout
    assert not in_use.exists()
    assert lock_file.read_text(encoding="utf-8") == record


def test_dry_run_says_delete_would_leave_the_folders_while_a_wake_runs(tmp_path: pathlib.Path) -> None:
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    in_use = _make_dir(kanban_tmp, "tmp.abcdefghij", stale=True)
    lock_file = tmp_path / "kanban_root" / "locks" / "repo-wake-demo.lock"

    with acquire_lock(lock_file, holder="wake-chain", pid=os.getpid(), op="wake-chain:demo", task="none"):
        result = _run(tmp_path, system_tmp, kanban_tmp)

    assert result.returncode == 0, result.stderr
    assert "Dry run: 1 stale kanban test directory" in result.stdout
    assert "--delete would leave them in place now: a wake is running" in result.stdout
    assert str(in_use) in result.stdout.splitlines()
    assert in_use.exists()


@pytest.mark.parametrize("owner", ["other", "none"])
def test_delete_removes_nothing_under_a_subtree_another_roots_marker_names(tmp_path: pathlib.Path, owner: str) -> None:
    """Two installs share one temp root: a stale folder in a project subtree
    another kanban root's marker owns (or a marker naming no root) is that
    install's, and --delete leaves it with one line naming the marker's root."""
    system_tmp = tmp_path / "system_tmp"
    subtree = system_tmp / "pgai_kanban_tmp" / "projects" / "beta"
    kanban_tmp = subtree / "scratch"
    kanban_tmp.mkdir(parents=True)
    named = str(tmp_path / "other_root") if owner == "other" else ""
    (subtree / ".kanban-root").write_text(f"{named}\n", encoding="utf-8")
    theirs = _make_dir(kanban_tmp, "tmp.theirs1", stale=True)

    result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert (theirs / "inside.txt").is_file(), result.stdout
    kept = [line for line in result.stdout.splitlines() if line.startswith(f"Kept {theirs}: ")]
    assert len(kept) == 1 and f"inside {subtree}, whose owner marker names kanban root" in kept[0], result.stdout
    assert (named or "(no kanban root named)") in kept[0], result.stdout
    assert "No stale kanban test directories found" in result.stdout


def test_delete_removes_a_stale_folder_under_a_subtree_this_roots_marker_names(tmp_path: pathlib.Path) -> None:
    system_tmp = tmp_path / "system_tmp"
    subtree = system_tmp / "pgai_kanban_tmp" / "projects" / "alpha"
    kanban_tmp = subtree / "scratch"
    kanban_tmp.mkdir(parents=True)
    (tmp_path / "kanban_root").mkdir()
    (subtree / ".kanban-root").write_text(f"{(tmp_path / 'kanban_root').resolve()}\n", encoding="utf-8")
    ours = _make_dir(kanban_tmp, "tmp.ours1", stale=True)

    result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert "Removing 1 stale kanban test directory" in result.stdout
    assert not ours.exists()


@pytest.mark.parametrize("place", ["test-runs", "system-tmp"])
def test_delete_keeps_an_old_scratch_root_whose_runner_is_still_running(tmp_path: pathlib.Path, place: str) -> None:
    system_tmp = tmp_path / "system_tmp"
    kanban_tmp = system_tmp / "pgai_kanban_tmp"
    kanban_tmp.mkdir(parents=True)
    parent = kanban_tmp / "test-runs" if place == "test-runs" else system_tmp
    live = _make_dir(parent, "pgai-test-run.Live12", stale=False)
    ended = _make_dir(parent, "pgai-test-run.Done12", stale=False)
    (live / ".runner-record").write_text(
        f"holder=run-unit-tests.sh\npid={os.getpid()}\nop=unit-test-scratch-root\ntask=none\n", encoding="utf-8"
    )
    (ended / ".runner-record").write_text(
        "holder=run-unit-tests.sh\npid=999999999\nop=unit-test-scratch-root\ntask=none\n", encoding="utf-8"
    )
    old = time.time() - _STALE_AGE_S
    for path in (live, ended):
        os.utime(path, (old, old))

    result = _run(tmp_path, system_tmp, kanban_tmp, "--delete")

    assert result.returncode == 0, result.stderr
    assert live.is_dir() and (live / "inside.txt").exists(), result.stdout
    assert f"Kept {live}: the test run using it is still running (holder=run-unit-tests.sh pid={os.getpid()} " in (
        result.stdout
    )
    assert not ended.exists(), result.stdout
    assert "Removing 1 stale kanban test directory" in result.stdout
