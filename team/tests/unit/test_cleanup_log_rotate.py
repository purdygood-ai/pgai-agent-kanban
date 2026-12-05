"""
test_cleanup_log_rotate.py
==========================
Behavioral unit tests for pgai_agent_kanban.cleanup.log_rotate, the cron-log
rotation and batch-log cap ``cleanup_logs.sh`` runs every day.

Locked contracts:

  1. After ``cron_log_keep`` + 2 rotations of an over-size cron log exactly
     the newest ``cron_log_keep`` rotated copies remain, ``.1`` the newest;
     a log at or under the limit is not rotated; copies numbered above the
     keep are deleted on every run.
  2. Rotation is a rename: a writer holding the old log open keeps writing
     to the renamed file, the next ``>>`` append makes a new ``cron-*.log``,
     and ``tail -F`` on the original name follows to the new file.
  3. With 20,010 batch logs in ``logs/agents/`` and ``batch_log_keep`` at its
     default the oldest 10 are removed and the newest 20,000 kept.
  4. The module runs as the invoking (unprivileged) user with no
     ``logrotate`` on PATH, and ``--dry-run`` changes nothing.
  5. A value that is not a whole number at or above its minimum is warned
     about and replaced by its default; a failed rename or deletion is
     narrated and the exit status is 1.
  6. ``logs/pseudocron.log`` is bounded by the same size and keep values:
     over the limit it is copied to ``pseudocron.log.1`` and emptied in
     place, so the scheduler's open ``>>`` writer goes on writing to the
     live name; the cron logs beside it still rotate by rename.
  7. ``--tally FILE`` appends the number of logs rotated and files deleted
     (or that would be, under ``--dry-run``) to FILE as one line.

Every test builds its kanban root under tmp_path; batch logs are empty files
whose modification times are set, never generated load.
"""

import os
import pathlib
import select
import shutil
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.cleanup import log_rotate
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE = "pgai_agent_kanban.cleanup.log_rotate"


def _root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban_root"
    (root / "logs" / "agents").mkdir(parents=True)
    return root


def _cron_log(root: pathlib.Path, name: str = "cron-pm.log") -> pathlib.Path:
    return root / "logs" / name


def _tree(root: pathlib.Path) -> dict[str, tuple[int, int]]:
    """Every file under *root*, by relative path: (size, mtime_ns)."""
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# Cron-log rotation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("keep", [1, 4])
def test_keep_plus_two_rotations_leave_exactly_the_newest_keep_copies(tmp_path: pathlib.Path, keep: int) -> None:
    root = _root(tmp_path)
    log = _cron_log(root)
    for rotation in range(1, keep + 3):
        log.write_text(f"rotation {rotation}\n" + "x" * 200, encoding="utf-8")
        result = log_rotate.rotate_cron_logs(root / "logs", 100, keep)
        assert result.failed == 0, result.lines
        assert result.rotated == 1, result.lines
        assert not log.exists(), "the live log was not renamed away"
    copies = sorted(p.name for p in (root / "logs").glob("cron-pm.log.*"))
    assert copies == sorted(f"cron-pm.log.{n}" for n in range(1, keep + 1)), copies
    newest = keep + 2
    for number in range(1, keep + 1):
        text = (root / "logs" / f"cron-pm.log.{number}").read_text(encoding="utf-8")
        assert text.startswith(f"rotation {newest - number + 1}\n"), (number, text[:20])


def test_a_log_at_or_under_the_limit_is_not_rotated(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    log = _cron_log(root)
    log.write_text("x" * 100, encoding="utf-8")
    result = log_rotate.rotate_cron_logs(root / "logs", 100, 4)
    assert result.rotated == 0 and log.exists(), result.lines
    assert not list((root / "logs").glob("cron-pm.log.*"))


def test_zero_max_bytes_turns_rotation_off_but_trims_copies_beyond_keep(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    log = _cron_log(root)
    log.write_text("x" * 5000, encoding="utf-8")
    for number in (1, 2, 3, 6):
        (root / "logs" / f"cron-pm.log.{number}").write_text(f"{number}\n", encoding="utf-8")
    result = log_rotate.rotate_cron_logs(root / "logs", 0, 2)
    assert result.rotated == 0 and log.exists(), result.lines
    assert sorted(p.name for p in (root / "logs").glob("cron-pm.log.*")) == ["cron-pm.log.1", "cron-pm.log.2"]
    assert "rotation off (cron_log_max_bytes=0)" in result.lines[-1], result.lines


def test_only_regular_cron_logs_are_rotated(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    target = tmp_path / "elsewhere.log"
    target.write_text("x" * 500, encoding="utf-8")
    (root / "logs" / "cron-linked.log").symlink_to(target)
    (root / "logs" / "other.log").write_text("x" * 500, encoding="utf-8")
    result = log_rotate.rotate_cron_logs(root / "logs", 100, 4)
    assert result.rotated == 0, result.lines
    assert (root / "logs" / "cron-linked.log").is_symlink()
    assert (root / "logs" / "other.log").exists()


def _read_until(stream, needle: str, seconds: float) -> str:
    """Read *stream* (a pipe) until *needle* appears or *seconds* pass; return what was read."""
    seen = ""
    deadline = time.monotonic() + seconds
    while needle not in seen and time.monotonic() < deadline:
        ready, _, _ = select.select([stream], [], [], 0.2)
        if ready:
            chunk = os.read(stream.fileno(), 4096).decode("utf-8", errors="replace")
            if not chunk:
                break
            seen += chunk
    return seen


def test_rename_keeps_an_open_writer_and_the_next_append_and_tail_follow_the_name(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    log = _cron_log(root)
    log.write_text("before rotation\n" + "x" * 200 + "\n", encoding="utf-8")
    tail = subprocess.Popen(
        ["tail", "-F", "-n", "+1", "-s", "0.1", str(log)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert "before rotation" in _read_until(tail.stdout, "before rotation", 10)
        with open(log, "a", encoding="utf-8") as writer:
            result = log_rotate.rotate_cron_logs(root / "logs", 100, 4)
            assert result.rotated == 1, result.lines
            writer.write("written after rotation\n")
        rotated = root / "logs" / "cron-pm.log.1"
        assert rotated.read_text(encoding="utf-8").endswith("written after rotation\n")
        assert not log.exists()

        appended = subprocess.run(
            ["bash", "-c", f"echo next firing >> {str(log)!r}"], capture_output=True, text=True, check=False
        )
        assert appended.returncode == 0, appended.stderr
        assert log.read_text(encoding="utf-8") == "next firing\n"
        assert "next firing" in _read_until(tail.stdout, "next firing", 10), "tail -F did not follow the new file"
    finally:
        tail.terminate()
        tail.wait(timeout=10)


def test_an_oversize_pseudocron_log_is_copied_to_dot_one_and_its_open_writer_keeps_the_name(
    tmp_path: pathlib.Path,
) -> None:
    root = _root(tmp_path)
    scheduler_log = root / "logs" / "pseudocron.log"
    cron_log = _cron_log(root)
    cron_log.write_text("cron before\n" + "x" * 200, encoding="utf-8")
    (root / "logs" / "pseudocron.log.1").write_text("older rotation\n", encoding="utf-8")
    with open(scheduler_log, "a", encoding="utf-8") as writer:
        writer.write("fired before\n" + "x" * 200 + "\n")
        writer.flush()
        result = log_rotate.rotate_cron_logs(root / "logs", 100, 4)
        writer.write("fired after\n")
    assert result.failed == 0 and result.rotated == 2, result.lines
    assert (root / "logs" / "pseudocron.log.1").read_text(encoding="utf-8").startswith("fired before\n")
    assert (root / "logs" / "pseudocron.log.2").read_text(encoding="utf-8") == "older rotation\n"
    assert scheduler_log.read_text(encoding="utf-8") == "fired after\n", "the open writer did not keep the live name"
    # The cron log beside it rotates by rename, as before.
    assert not cron_log.exists()
    assert (root / "logs" / "cron-pm.log.1").read_text(encoding="utf-8").startswith("cron before\n")


def test_a_pseudocron_log_under_the_limit_or_with_rotation_off_is_left_whole(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    scheduler_log = root / "logs" / "pseudocron.log"
    scheduler_log.write_text("x" * 100, encoding="utf-8")
    for max_bytes in (100, 0):
        result = log_rotate.rotate_cron_logs(root / "logs", max_bytes, 4)
        assert result.rotated == 0, result.lines
        assert scheduler_log.read_text(encoding="utf-8") == "x" * 100
    assert not list((root / "logs").glob("pseudocron.log.*"))


def test_a_failed_pseudocron_copy_leaves_the_log_whole_and_is_narrated(tmp_path: pathlib.Path, monkeypatch) -> None:
    root = _root(tmp_path)
    scheduler_log = root / "logs" / "pseudocron.log"
    scheduler_log.write_text("x" * 500, encoding="utf-8")

    def _refuse_copy(source, target):
        pathlib.Path(target).write_text("partial", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(log_rotate.shutil, "copy2", _refuse_copy)
    result = log_rotate.rotate_cron_logs(root / "logs", 100, 4)
    assert result.failed == 1 and result.rotated == 0, result.lines
    assert any("WARNING: could not copy" in line for line in result.lines), result.lines
    assert scheduler_log.read_text(encoding="utf-8") == "x" * 500
    assert not (root / "logs" / "pseudocron.log.1").exists(), "the partial copy was left behind"


# ---------------------------------------------------------------------------
# Batch-log cap
# ---------------------------------------------------------------------------


def _batch_logs(agents: pathlib.Path, count: int) -> list[pathlib.Path]:
    """*count* empty batch logs, the first the oldest, one second apart."""
    base = time.time() - count - 60
    paths = []
    for index in range(count):
        path = agents / f"coder-batch-{index:05d}.log"
        path.touch()
        os.utime(path, (base + index, base + index))
        paths.append(path)
    return paths


def test_the_default_cap_removes_the_oldest_ten_of_20010_batch_logs(tmp_path: pathlib.Path, capsys) -> None:
    root = _root(tmp_path)
    agents = root / "logs" / "agents"
    paths = _batch_logs(agents, 20010)
    assert log_rotate.main(["--kanban-root", str(root)]) == 0
    remaining = sorted(p.name for p in agents.iterdir())
    assert len(remaining) == log_rotate.DEFAULT_BATCH_LOG_KEEP == 20000
    assert remaining == sorted(p.name for p in paths[10:])
    out = capsys.readouterr().out
    assert "batch logs: 20010 found, deleted 10 (batch_log_keep=20000)" in out, out[-500:]


def test_cap_counts_only_regular_log_files_and_zero_turns_it_off(tmp_path: pathlib.Path) -> None:
    agents = _root(tmp_path) / "logs" / "agents"
    paths = _batch_logs(agents, 5)
    (agents / "notes.txt").write_text("kept\n", encoding="utf-8")
    (agents / "subdir.log").mkdir()
    assert log_rotate.cap_batch_logs(agents, 0).deleted == 0
    assert all(p.exists() for p in paths)
    result = log_rotate.cap_batch_logs(agents, 2)
    assert result.deleted == 3, result.lines
    assert [p.exists() for p in paths] == [False, False, False, True, True]
    assert (agents / "notes.txt").exists() and (agents / "subdir.log").is_dir()


# ---------------------------------------------------------------------------
# Dry run, privilege, settings and failures (through the module CLI)
# ---------------------------------------------------------------------------


def _python_only_path(tmp_path: pathlib.Path) -> str:
    """A PATH holding only python3, so no logrotate (or anything else) is reachable."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    return str(bin_dir)


def _run_module(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    path = _python_only_path(tmp_path)
    assert shutil.which("logrotate", path=path) is None
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PYTHONPATH": str(_TEAM_DIR), "PATH": path, "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp")},
    )
    return subprocess.run(
        ["python3", "-m", _MODULE, *args], env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _oversize_tree(root: pathlib.Path) -> None:
    _cron_log(root).write_text("x" * 300, encoding="utf-8")
    (root / "logs" / "pseudocron.log").write_text("x" * 300, encoding="utf-8")
    for number in (1, 4, 5):
        (root / "logs" / f"cron-pm.log.{number}").write_text(f"{number}\n", encoding="utf-8")
    _batch_logs(root / "logs" / "agents", 6)


def test_runs_as_the_invoking_user_with_no_logrotate_on_path(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _oversize_tree(root)
    result = _run_module(tmp_path, "--kanban-root", str(root), "--cron-log-max-bytes", "100", "--batch-log-keep", "4")
    assert result.returncode == 0, (result.stdout, result.stderr)
    names = sorted(p.name for p in (root / "logs").glob("cron-pm.log*"))
    assert names == ["cron-pm.log.1", "cron-pm.log.2"], names
    assert (root / "logs" / "pseudocron.log").stat().st_size == 0
    assert (root / "logs" / "pseudocron.log.1").stat().st_size == 300
    assert len(list((root / "logs" / "agents").iterdir())) == 4


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_tally_appends_the_logs_rotated_and_files_deleted(tmp_path: pathlib.Path, dry_run: bool) -> None:
    root = _root(tmp_path)
    _oversize_tree(root)
    tally = tmp_path / "tally"
    tally.write_text("2\n", encoding="utf-8")
    args = ["--kanban-root", str(root), "--cron-log-max-bytes", "100", "--batch-log-keep", "4", "--tally", str(tally)]
    result = _run_module(tmp_path, *args, *(["--dry-run"] if dry_run else []))
    assert result.returncode == 0, (result.stdout, result.stderr)
    # Two logs rotated (cron-pm.log, pseudocron.log); .5 and .4 and two batch logs deleted.
    assert tally.read_text(encoding="utf-8") == "2\n6\n", result.stdout


def test_dry_run_lists_every_rename_and_deletion_and_changes_nothing(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _oversize_tree(root)
    before = _tree(root)
    result = _run_module(
        tmp_path, "--kanban-root", str(root), "--cron-log-max-bytes", "100", "--batch-log-keep", "4", "--dry-run"
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _tree(root) == before, "--dry-run changed the tree"
    out = result.stdout
    logs = root / "logs"
    assert f"[DRY-RUN] would delete {logs / 'cron-pm.log.5'}" in out, out
    assert f"[DRY-RUN] would delete {logs / 'cron-pm.log.4'}" in out, out
    assert f"[DRY-RUN] would rename {logs / 'cron-pm.log.1'} -> {logs / 'cron-pm.log.2'}" in out, out
    assert f"[DRY-RUN] would rename {logs / 'cron-pm.log'} -> {logs / 'cron-pm.log.1'}" in out, out
    scheduler_log = logs / "pseudocron.log"
    assert f"[DRY-RUN] would copy {scheduler_log} -> {logs / 'pseudocron.log.1'} and empty {scheduler_log}" in out, out
    assert out.count("beyond the newest batch_log_keep=4") == 2, out


@pytest.mark.parametrize(
    "raw, minimum, expected, warns",
    [
        ("", 1, 4, False),
        (None, 1, 4, False),
        (" 12 ", 1, 12, False),
        ("0", 0, 0, False),
        ("0", 1, 4, True),
        ("-3", 0, 4, True),
        ("lots", 0, 4, True),
        ("1.5", 0, 4, True),
    ],
)
def test_resolve_setting_uses_the_default_with_a_warning_for_a_bad_value(
    raw: str | None, minimum: int, expected: int, warns: bool
) -> None:
    value, warning = log_rotate.resolve_setting("cron_log_keep", raw, 4, minimum)
    assert value == expected
    assert bool(warning) is warns, warning
    if warns:
        assert "WARNING: [cleanup] cron_log_keep" in warning and "using the default 4" in warning


def test_a_bad_keep_value_is_warned_about_and_the_default_kept(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    _cron_log(root).write_text("x" * 300, encoding="utf-8")
    result = _run_module(tmp_path, "--kanban-root", str(root), "--cron-log-max-bytes", "100", "--cron-log-keep", "0")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "[cleanup] cron_log_keep = '0' is not a whole number of at least 1; using the default 4" in result.stdout
    assert (root / "logs" / "cron-pm.log.1").exists()


def test_a_failed_deletion_is_narrated_and_exits_one(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    log = _cron_log(root)
    log.write_text("x" * 300, encoding="utf-8")
    # A directory in the oldest copy's place cannot be unlinked, as any user.
    (root / "logs" / "cron-pm.log.1" / "inside").mkdir(parents=True)
    result = _run_module(tmp_path, "--kanban-root", str(root), "--cron-log-max-bytes", "100", "--cron-log-keep", "1")
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert f"WARNING: could not delete {root / 'logs' / 'cron-pm.log.1'}" in result.stdout, result.stdout
    assert log.exists(), "the live log was renamed over a copy that could not be removed"


def test_a_root_without_logs_does_nothing_and_exits_zero(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "empty_root"
    root.mkdir()
    result = _run_module(tmp_path, "--kanban-root", str(root))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "nothing to rotate" in result.stdout and "nothing to cap" in result.stdout
    assert list(root.iterdir()) == []
