"""
test_dashboard_board_snapshot.py — the shared per-tick board snapshot the
eight mixed-project board columns render from
(pgai_agent_kanban.dashboard.column_render.board_snapshot, driven by
team/scripts/lib/dashboard/column_render_board.sh from column-render.sh).

Coverage:
  1. Module: a column rendered from the snapshot is exactly the column
     gathered and rendered directly; a missing, malformed, other-format,
     other-colour or stale snapshot is a miss with its reason; each build
     increments the gather count; a snapshot built before a change to its
     input set, or before the rendering pane's previous gather, is not
     current, and the bash reader (lib/snapshot.sh) and the Python reader
     (read_snapshot and board-render --ttl) agree on every condition.
  2. column-render.sh end to end on a fixture root:
       - rendering all eight columns gathers once (gathers=1) and each
         column's stdout matches the direct (pre-snapshot) render of it;
       - a stale, deleted or corrupt snapshot falls back to building a new
         one, with unchanged stdout;
       - a build lock held by a live process that never produces a
         snapshot makes the column render directly after its bounded wait,
         with unchanged stdout and no gather counted;
       - a build lock file whose flock nobody holds, naming a live but
         unrelated pid, is free: the column takes it, builds and prints
         the snapshot without waiting;
       - a change to the board's input set, or a previous gather newer
         than the snapshot, makes the next column rebuild it;
       - a builder that dies mid-build releases its waiters at once;
       - on the split operator window's eight census columns, one change
         causes exactly one build: every other column waits with one
         blocking flock (no sleep) and prints the post-change board.
"""

from __future__ import annotations

import os
import pathlib
import shlex
import subprocess
import sys
import time

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.dashboard.column_render import board_snapshot  # noqa: E402
from pgai_agent_kanban.dashboard.column_render.cells import Palette  # noqa: E402
from pgai_agent_kanban.dashboard.column_render.multi import (  # noqa: E402
    ProjectSource,
    render_multi_project_column,
)
from tests.fixtures.dashboard_render_fixture import (  # noqa: E402
    AMBIENT_LEAK_ENV_VARS_TO_CLEAR,
    run_dashboard_script,
)
from tests.fixtures.board_build_lock import held_board_build_lock, write_board_build_lock_record  # noqa: E402
from tests.fixtures.golden_board import PROJECT_NAME, build_synthetic_board  # noqa: E402

_PKG_DIR = _TEAM_DIR / "pgai_agent_kanban"
_LOCK_PROVENANCE = _TEAM_DIR / "scripts" / "lib" / "lock_provenance.sh"
_SNAPSHOT_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "snapshot.sh"

#: (column-render.sh positional args, --label) for every board column, as create.sh sends them.
_COLUMNS = [
    (["input", "none", "none", "20", "29"], "BUGS"),
    (["input", "none", "none", "20", "29"], "PRIORITIES"),
    (["input", "none", "none", "20", "29"], "REQUIREMENTS"),
    (["queue", "none", "20", "26"], "PM"),
    (["queue", "none", "20", "26"], "CODER"),
    (["queue", "none", "20", "26"], "WRITER"),
    (["queue", "none", "20", "26"], "TESTER"),
    (["queue", "none", "20", "26"], "CM"),
]


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def board_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """The golden board widened with items in every board column."""
    root = tmp_path / "board"
    project = build_synthetic_board(root, with_queues=True)
    (root / "pgai_agent_kanban").symlink_to(_PKG_DIR, target_is_directory=True)
    for number, status in ((2, "wont-do"), (3, "done"), (4, "running"), (5, "blocked")):
        _write(
            project / "bugs" / f"BUG-000{number}-snap-{status}.md",
            f"# BUG-000{number}\n\n**Severity:** high\n\n## Status\n{status}\n",
        )
    _write(project / "priority" / "PRIORITY-0001-snap.md", "# P\n\n## Status\nopen\n")
    for version in ("v1.0.0", "v1.2.0", "v1.3.0"):
        _write(project / "requirements" / f"{version}-snap.md", f"# {version}\n\n## Target Version\n{version}\n")
    _write(
        project / "release-state.md",
        "# Release State\n\n## Active RC\nv1.2.0\n\n## RC Opened At\n2026-01-01T00:00:00Z\n\n"
        "## RC Opened By Task\nsnap-fixture\n\n## Last Released\nv1.1.0\n",
    )
    for agent in ("pm", "writer", "tester", "cm"):
        task = f"{agent.upper()}-20260102-001-snap-task"
        _write(project / "tasks" / task / "status.md", "## State\nWORKING\n")
        _write(project / "tasks" / "queues" / f"{agent}_backlog.md", f"- [A] {task} — snap\n")
    return root


def _env(root: pathlib.Path, scratch: pathlib.Path, ttl: int = 60) -> dict:
    env = dict(os.environ)
    for key in AMBIENT_LEAK_ENV_VARS_TO_CLEAR:
        env.pop(key, None)
    env.pop("NO_COLOR", None)
    env.pop("DASHBOARD_MAX_ROWS", None)
    env.update(
        {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(scratch),
            "PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS": str(ttl),
            "TERM": "xterm-256color",
        }
    )
    return env


def _render(root: pathlib.Path, env: dict, args: list, label: str):
    return run_dashboard_script(
        [
            "bash",
            str(root / "scripts" / "dashboard" / "column-render.sh"),
            *args,
            "--label",
            label,
            "--kanban-root",
            str(root),
            "--all-projects",
        ],
        env=env,
        timeout=60,
    )


def _snapshot_files(root: pathlib.Path) -> list:
    return sorted((root / "logs" / "dashboard" / "snapshots").glob("board-*.json"))


def _gathers(root: pathlib.Path) -> int:
    (snap,) = _snapshot_files(root)
    return int(board_snapshot.read_stats(snap).get("gathers", "0"))


# ---------------------------------------------------------------------------
# 1. Module
# ---------------------------------------------------------------------------


def _sources(root: pathlib.Path) -> dict:
    project = root / "projects" / PROJECT_NAME
    by_column = {}
    for subcommand, column_type in board_snapshot.BOARD_COLUMNS:
        if subcommand == "input":
            dirname = {"bugs": "bugs", "priorities": "priority", "requirements": "requirements"}[column_type]
            source = ProjectSource(
                PROJECT_NAME,
                "#378ADD",
                max_rows=20,
                input_dir=str(project / dirname),
                active_rc="v1.2.0",
                last_released="v1.1.0",
            )
        else:
            source = ProjectSource(
                PROJECT_NAME,
                "#378ADD",
                max_rows=20,
                tasks_dir=str(project / "tasks"),
                backlog_file=str(project / "tasks" / "queues" / f"{column_type}_backlog.md"),
            )
        by_column[column_type] = [source, ProjectSource("empty-proj", "#888780")]
    return by_column


@pytest.mark.parametrize("use_color", [True, False])
def test_every_column_from_the_snapshot_matches_its_direct_render(board_root: pathlib.Path, use_color: bool) -> None:
    sources = _sources(board_root)
    palette = Palette(
        use_color,
        *(("\x1b[0;31m", "\x1b[0;33m", "\x1b[0;32m", "\x1b[0;37m", "\x1b[2m", "\x1b[0m") if use_color else ("",) * 6),
    )
    snapshot = board_snapshot.build_snapshot(sources, use_color=use_color)
    for subcommand, column_type in board_snapshot.BOARD_COLUMNS:
        direct = render_multi_project_column(
            sources[column_type],
            subcommand=subcommand,
            column_type=column_type,
            width=30,
            palette=palette,
        )
        from_snapshot = board_snapshot.render_column(
            snapshot,
            subcommand=subcommand,
            column_type=column_type,
            width=30,
            palette=palette,
        )
        assert from_snapshot == direct, column_type


def test_snapshot_round_trips_and_each_miss_names_its_reason(tmp_path: pathlib.Path, board_root: pathlib.Path) -> None:
    path = tmp_path / "board.json"
    assert board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=True) == (None, board_snapshot.MISS_MISSING)

    snapshot = board_snapshot.build_snapshot(_sources(board_root), use_color=True)
    board_snapshot.write_snapshot(path, snapshot)
    read, reason = board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=True)
    assert reason is None
    assert read["columns"]["coder"]["subcommand"] == "queue"

    assert board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=False) == (None, board_snapshot.MISS_MISSING)
    old = time.time() - 10
    os.utime(path, (old, old))
    assert board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=True) == (None, board_snapshot.MISS_STALE)

    path.write_text("{not json", encoding="utf-8")
    assert board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=True) == (None, board_snapshot.MISS_MISSING)
    path.write_text('{"format": 999, "use_color": true, "columns": {}}', encoding="utf-8")
    assert board_snapshot.read_snapshot(path, ttl_seconds=5, use_color=True) == (None, board_snapshot.MISS_MISSING)


def test_each_build_increments_the_gather_count(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "board.json"
    assert board_snapshot.read_stats(path) == {}
    assert board_snapshot.record_gather(path) == 1
    assert board_snapshot.record_gather(path) == 2
    stats = board_snapshot.read_stats(path)
    assert stats["gathers"] == "2"
    assert stats["last"].endswith("Z")


_SECOND_NS = 1_000_000_000


def _built_snapshot(tmp_path: pathlib.Path, board_root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A snapshot whose manifest names one input member (and its folder),
    both older than the build's start stamp; returns (snapshot, member)."""
    member = tmp_path / "inputs" / "status.md"
    _write(member, "## State\nWORKING\n")
    stamp = tmp_path / "board.json.started"
    stamp.write_text("", encoding="utf-8")
    started = time.time_ns() - 5 * _SECOND_NS
    os.utime(member.parent, ns=(started - _SECOND_NS, started - _SECOND_NS))
    os.utime(member, ns=(started - _SECOND_NS, started - _SECOND_NS))
    os.utime(stamp, ns=(started, started))
    path = tmp_path / "board.json"
    board_snapshot.write_snapshot(
        path,
        board_snapshot.build_snapshot(_sources(board_root), use_color=True),
        members=[str(member.parent), str(member)],
        started=stamp,
    )
    return path, member


def _bash_current(path: pathlib.Path, ttl: int, gather_stamp: pathlib.Path | None) -> int:
    """lib/snapshot.sh's verdict on <path>: 0 current, 1 unusable, 2 not current."""
    env = dict(os.environ)
    env.pop(board_snapshot.GATHER_STAMP_ENV, None)
    if gather_stamp is not None:
        env[board_snapshot.GATHER_STAMP_ENV] = str(gather_stamp)
    script = f'source {shlex.quote(str(_SNAPSHOT_SH))}; dashboard_snapshot_current "$1" "$2"'
    return subprocess.run(["bash", "-c", script, "bash", str(path), str(ttl)], env=env, check=False).returncode


def _cli_render_status(path: pathlib.Path, ttl: int, gather_stamp: pathlib.Path | None) -> int:
    """The exit status of board-render --ttl on <path> (0 printed, 3 missing, 4 not current)."""
    env = dict(os.environ)
    env.pop(board_snapshot.GATHER_STAMP_ENV, None)
    if gather_stamp is not None:
        env[board_snapshot.GATHER_STAMP_ENV] = str(gather_stamp)
    env["PYTHONPATH"] = str(_TEAM_DIR)
    argv = [
        sys.executable,
        "-m",
        "pgai_agent_kanban.dashboard.column_render",
        "board-render",
        f"--snapshot={path}",
        f"--ttl={ttl}",
        "--subcommand=queue",
        "--column-type=coder",
        "--width=26",
        "--use-color=true",
    ]
    return subprocess.run(argv, env=env, capture_output=True, check=False).returncode


#: condition -> (read_snapshot reason, bash dashboard_snapshot_current status, board-render status)
_CURRENTNESS = {
    "current": (None, 0, 0),
    "an input member modified after the build started": (board_snapshot.MISS_STALE, 2, 4),
    "an input member modified at the build's start": (board_snapshot.MISS_STALE, 2, 4),
    "an input member removed": (board_snapshot.MISS_STALE, 2, 4),
    "older than the ttl": (board_snapshot.MISS_STALE, 2, 4),
    "built before the previous gather": (board_snapshot.MISS_STALE, 2, 4),
    "built at the previous gather's time": (board_snapshot.MISS_STALE, 2, 4),
    "built after the previous gather": (None, 0, 0),
    "a newer previous gather but no exported stamp": (None, 0, 0),
    "a manifest from another build": (board_snapshot.MISS_STALE, 2, 4),
    "no manifest": (board_snapshot.MISS_MISSING, 1, 3),
}


@pytest.mark.parametrize("condition", list(_CURRENTNESS))
def test_currentness_conditions_and_the_bash_and_python_readers_agree(
    tmp_path: pathlib.Path,
    board_root: pathlib.Path,
    condition: str,
) -> None:
    path, member = _built_snapshot(tmp_path, board_root)
    built_ns = path.stat().st_mtime_ns
    ttl = 60
    stamp = tmp_path / "loop.gather"
    exported: pathlib.Path | None = None
    previous = pathlib.Path(f"{stamp}.before")
    if condition == "an input member modified after the build started":
        os.utime(member, ns=(built_ns + 1, built_ns + 1))
    elif condition == "an input member modified at the build's start":
        os.utime(member, ns=(built_ns, built_ns))
    elif condition == "an input member removed":
        member.unlink()
        os.utime(member.parent, ns=(built_ns - _SECOND_NS, built_ns - _SECOND_NS))
    elif condition == "older than the ttl":
        ttl = 1
        old = built_ns - 10 * _SECOND_NS
        os.utime(path, ns=(old, old))
        os.utime(board_snapshot.inputs_path(path), ns=(old, old))
    elif condition.startswith("built ") or condition.startswith("a newer previous gather"):
        offset = {
            "built before the previous gather": 1,
            "built at the previous gather's time": 0,
            "built after the previous gather": -1,
            "a newer previous gather but no exported stamp": 1,
        }[condition]
        previous.write_text("0\n", encoding="utf-8")
        os.utime(previous, ns=(built_ns + offset, built_ns + offset))
        exported = None if "no exported stamp" in condition else stamp
    elif condition == "a manifest from another build":
        manifest = board_snapshot.inputs_path(path)
        os.utime(manifest, ns=(built_ns + 1, built_ns + 1))
    elif condition == "no manifest":
        board_snapshot.inputs_path(path).unlink()

    reason, bash_status, cli_status = _CURRENTNESS[condition]
    snapshot, got = board_snapshot.read_snapshot(path, ttl_seconds=ttl, use_color=True, gather_stamp=exported)
    assert got == reason and (snapshot is None) == (reason is not None), condition
    assert _bash_current(path, ttl, exported) == bash_status, condition
    assert _cli_render_status(path, ttl, exported) == cli_status, condition


def test_a_build_writes_its_manifest_beside_the_snapshot_and_both_take_its_start(
    tmp_path: pathlib.Path,
    board_root: pathlib.Path,
) -> None:
    path, member = _built_snapshot(tmp_path, board_root)
    manifest = board_snapshot.inputs_path(path)
    assert not (tmp_path / "board.json.started").exists(), "the start stamp is removed once used"
    assert manifest.read_text(encoding="utf-8").splitlines() == [str(member.parent), str(member)]
    assert path.stat().st_mtime_ns == manifest.stat().st_mtime_ns < time.time_ns() - 4 * _SECOND_NS

    bare = tmp_path / "bare.json"
    board_snapshot.write_snapshot(bare, {"format": board_snapshot.SNAPSHOT_FORMAT, "use_color": True, "columns": {}})
    assert board_snapshot.inputs_path(bare).read_text(encoding="utf-8") == ""
    assert bare.stat().st_mtime_ns == board_snapshot.inputs_path(bare).stat().st_mtime_ns

    with pytest.raises(OSError):
        board_snapshot.write_snapshot(tmp_path / "lost.json", {}, started=tmp_path / "never-written")
    assert not (tmp_path / "lost.json").exists()


# ---------------------------------------------------------------------------
# 2. column-render.sh end to end
# ---------------------------------------------------------------------------


def _direct_outputs(board_root: pathlib.Path, tmp_path: pathlib.Path) -> dict:
    """Each column rendered directly: the build lock looks held by a live
    process that never writes a snapshot, so every column falls back."""
    scratch = tmp_path / "direct"
    env = _env(board_root, scratch, ttl=1)
    first = _render(board_root, env, *_COLUMNS[0])  # creates the snapshot dir and file
    assert first.returncode == 0, first.stderr
    (snap,) = _snapshot_files(board_root)
    snap.unlink()
    outputs = {}
    with held_board_build_lock(snap):
        for args, label in _COLUMNS:
            result = _render(board_root, env, args, label)
            assert result.returncode == 0, result.stderr
            assert "rendering directly" in result.stderr
            outputs[label] = result.stdout
    assert not snap.exists(), "a column that rendered directly must not have built a snapshot"
    return outputs


def test_all_eight_columns_gather_once_and_match_their_direct_render(
    board_root: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    scratch = tmp_path / "shared"
    env = _env(board_root, scratch)
    outputs = {}
    for args, label in _COLUMNS:
        result = _render(board_root, env, args, label)
        assert result.returncode == 0, result.stderr
        outputs[label] = result.stdout
    assert _gathers(board_root) == 1
    assert outputs == _direct_outputs(board_root, tmp_path)
    assert all(out.strip() and out.strip() != "(empty)" for out in outputs.values()), outputs


@pytest.mark.parametrize("damage", ["stale", "deleted", "corrupt"])
def test_an_unusable_snapshot_is_rebuilt_with_unchanged_output(
    board_root: pathlib.Path,
    tmp_path: pathlib.Path,
    damage: str,
) -> None:
    scratch = tmp_path / "shared"
    env = _env(board_root, scratch)
    args, label = _COLUMNS[4]
    before = _render(board_root, env, args, label)
    assert before.returncode == 0, before.stderr
    (snap,) = _snapshot_files(board_root)
    if damage == "stale":
        old = time.time() - 120
        os.utime(snap, (old, old))
    elif damage == "deleted":
        snap.unlink()
    else:
        snap.write_text("{truncated", encoding="utf-8")

    after = _render(board_root, env, args, label)

    assert after.returncode == 0, after.stderr
    assert after.stdout == before.stdout
    assert _gathers(board_root) == 2
    assert "rendering directly" in after.stderr
    hit = _render(board_root, env, args, label)
    assert hit.stdout == before.stdout and "rendering directly" not in hit.stderr
    assert _gathers(board_root) == 2


def test_a_left_behind_build_lock_naming_a_reused_pid_is_taken_and_built_without_waiting(
    board_root: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """A column killed mid-build leaves its lock file behind; once another
    process reuses the recorded pid (a live `sleep` stands in for it), no
    flock is held on the file. The next column takes the lock, replacing the
    file, builds the snapshot and prints it, rather than waiting a TTL for a
    builder that does not exist."""
    scratch = tmp_path / "shared"
    ttl = 120
    env = _env(board_root, scratch, ttl=ttl)
    args, label = _COLUMNS[4]
    expected = _render(board_root, env, args, label)
    assert expected.returncode == 0, expected.stderr
    (snap,) = _snapshot_files(board_root)
    snap.unlink()

    with subprocess.Popen(["sleep", "600"]) as unrelated:
        try:
            lock = write_board_build_lock_record(snap, unrelated.pid)
            started = time.monotonic()
            result = _render(board_root, env, args, label)
            elapsed = time.monotonic() - started
        finally:
            unrelated.kill()

    assert result.returncode == 0, result.stderr
    assert result.stdout == expected.stdout
    assert "another column was building" not in result.stderr, result.stderr
    assert snap.exists(), "the column that took the lock must have built the snapshot"
    assert _gathers(board_root) == 2
    assert not lock.exists() or f"pid={unrelated.pid}\n" not in lock.read_text(encoding="utf-8")
    assert elapsed < ttl, f"the column waited {elapsed:.1f}s, as if for a live builder"


@pytest.mark.parametrize("change", ["a task status edited", "a bug filed", "a gather after the build"])
def test_a_snapshot_built_before_a_change_or_the_previous_gather_is_rebuilt(
    board_root: pathlib.Path,
    tmp_path: pathlib.Path,
    change: str,
) -> None:
    scratch = tmp_path / "shared"
    env = _env(board_root, scratch)
    args, label = _COLUMNS[0] if change == "a bug filed" else _COLUMNS[3]
    before = _render(board_root, env, args, label)
    assert before.returncode == 0, before.stderr
    hit = _render(board_root, env, args, label)
    assert "rendering directly" not in hit.stderr and _gathers(board_root) == 1, hit.stderr

    project = board_root / "projects" / PROJECT_NAME
    if change == "a task status edited":
        _write(project / "tasks" / "PM-20260102-001-snap-task" / "status.md", "## State\nBLOCKED\n")
    elif change == "a bug filed":
        _write(project / "bugs" / "BUG-0009-snap-new.md", "# BUG-0009\n\n**Severity:** high\n\n## Status\nopen\n")
    else:
        stamp = tmp_path / "loop.gather"
        pathlib.Path(f"{stamp}.before").write_text("0\n", encoding="utf-8")
        env = {**env, board_snapshot.GATHER_STAMP_ENV: str(stamp)}

    after = _render(board_root, env, args, label)

    assert after.returncode == 0, after.stderr
    assert _gathers(board_root) == 2, after.stderr
    assert "built before a change to its inputs -- rendering directly (routine expiry)" in after.stderr
    if change == "a gather after the build":
        assert after.stdout == before.stdout
    else:
        assert after.stdout != before.stdout, "the column printed the snapshot built before the change"
        fresh = _render(board_root, _env(board_root, tmp_path / "cold"), args, label)
        assert after.stdout == fresh.stdout


def test_a_builder_that_dies_mid_build_releases_its_waiting_column_at_once(
    board_root: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """A waiting column blocks in one flock on the build lock; the kernel
    drops the dead holder's flock, so the column goes on and builds without
    waiting out its TTL."""
    scratch = tmp_path / "shared"
    ttl = 120
    env = _env(board_root, scratch, ttl=ttl)
    args, label = _COLUMNS[4]
    expected = _render(board_root, env, args, label)
    assert expected.returncode == 0, expected.stderr
    (snap,) = _snapshot_files(board_root)
    snap.unlink()

    holder_code = (
        "import fcntl, os, sys, time\n"
        "lock = sys.argv[1]\n"
        "open(lock, 'w').write(f'holder=dashboard\\npid={os.getpid()}\\nop=board-snapshot-build\\ntask=none\\n"
        "acquired_at=2026-01-01T00:00:00Z\\n')\n"
        "fd = os.open(lock, os.O_RDONLY)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('held', flush=True)\n"
        "time.sleep(600)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", holder_code, f"{snap}.lock"], stdout=subprocess.PIPE, text=True
    ) as holder:
        try:
            assert holder.stdout.readline().strip() == "held"
            column = subprocess.Popen(
                [
                    "bash",
                    str(board_root / "scripts" / "dashboard" / "column-render.sh"),
                    *args,
                    "--label",
                    label,
                    "--kanban-root",
                    str(board_root),
                    "--all-projects",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(2)
            assert column.poll() is None, "the column did not wait for the live builder"
            started = time.monotonic()
            holder.kill()
            out, err = column.communicate(timeout=60)
            elapsed = time.monotonic() - started
        finally:
            holder.kill()

    assert column.returncode == 0, err
    assert out == expected.stdout
    assert elapsed < ttl / 2, f"the column waited {elapsed:.1f}s after its builder died"
    assert _gathers(board_root) == 2, err


# ---------------------------------------------------------------------------
# 3. The split operator window's eight columns after one change
# ---------------------------------------------------------------------------


def _write_shim(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def test_one_change_on_the_split_board_builds_once_and_every_other_column_waits_on_one_flock(
    tmp_path: pathlib.Path,
) -> None:
    """The split operator window's eight census columns, each with the gather
    stamp its loop would export, render after one change: the first column
    builds (held mid-build long enough for the other seven to start), and
    the seven others each wait with exactly one blocking flock -- no sleep --
    and print the board as it is after the change."""
    from tests.fixtures.dashboard_redraw_harness import (
        build_redraw_fixture,
        census_refresh_panes,
        fixture_env,
        pane_command,
    )

    fixture = build_redraw_fixture(tmp_path)
    panes = [
        pane
        for pane in census_refresh_panes()
        if pane.window == "operator" and pane.variant == "split" and "column-render.sh" in pane.standalone_cmd
    ]
    assert len(panes) == 8, [pane.key for pane in panes]
    commands = [pane_command(fixture, pane) for pane in panes]
    board_widths = ["--board-widths", "input=29,queue=26"]

    # flock and sleep are recorded per column; python3 is delayed in the
    # builder's board-build so the other columns find it building.
    record = tmp_path / "record"
    shims = tmp_path / "column-shims"
    shims.mkdir()
    real = {name: subprocess.run(["bash", "-c", f"command -v {name}"], capture_output=True, text=True).stdout.strip()
            for name in ("flock", "sleep", "python3")}
    for name in ("flock", "sleep"):
        _write_shim(
            shims / name,
            "#!/bin/bash\n"
            f'printf \'%s %s\\n\' "${{PGAI_TEST_COLUMN:-?}}" "$*" >> {shlex.quote(str(record))}.{name}\n'
            f'exec {shlex.quote(real[name])} "$@"\n',
        )
    _write_shim(
        shims / "python3",
        "#!/bin/bash\n"
        'if [[ -n "${PGAI_TEST_BUILD_DELAY:-}" && " $* " == *" board-build "* ]]; then\n'
        f'    {shlex.quote(real["sleep"])} "$PGAI_TEST_BUILD_DELAY"\n'
        "fi\n"
        f'exec {shlex.quote(real["python3"])} "$@"\n',
    )

    temp_root = fixture.new_temp_root()
    stamps = tmp_path / "stamps"
    stamps.mkdir()

    def column_env(index: int, **extra: str) -> dict:
        env = fixture_env(fixture, temp_root=temp_root, extra_env=dict(commands[index].env))
        env["PATH"] = f"{shims}{os.pathsep}{env['PATH']}"
        env["PGAI_TEST_COLUMN"] = panes[index].key
        env[board_snapshot.GATHER_STAMP_ENV] = str(stamps / f"{panes[index].key}.gather")
        env.update(extra)
        return env

    def gather(index: int) -> None:
        """What the loop does just before a render: the stamp moves aside, a new one is written."""
        stamp = stamps / f"{panes[index].key}.gather"
        if stamp.exists():
            os.replace(stamp, f"{stamp}.before")
        stamp.write_text(f"{int(time.time())}\n", encoding="utf-8")

    def start(index: int, **extra: str) -> subprocess.Popen:
        gather(index)
        return subprocess.Popen(
            [*commands[index].argv, *board_widths],
            env=column_env(index, **extra),
            cwd=fixture.base,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    # Every column's arrival render: one build between them.
    before = {}
    for index in range(8):
        out, err = start(index).communicate(timeout=120)
        before[panes[index].key] = out
    snapshot = next((fixture.state_dir / "snapshots").glob("board-*.json"))
    assert board_snapshot.read_stats(snapshot)["gathers"] == "1"

    # One change: a bug filed in the drill project.
    bugs = fixture.kanban_root / "projects" / "project-a" / "bugs"
    (bugs / "BUG-0099-currentness-change.md").write_text(
        "# BUG-0099\n\n**Severity:** high\n\n## Status\nopen\n", encoding="utf-8"
    )
    for name in ("flock", "sleep"):
        pathlib.Path(f"{record}.{name}").unlink(missing_ok=True)

    builder = start(0, PGAI_TEST_BUILD_DELAY="3")
    lock = pathlib.Path(f"{snapshot}.lock")
    deadline = time.monotonic() + 60
    while not lock.exists() and builder.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert lock.exists(), "the first column never took the build lock"
    others = [start(index) for index in range(1, 8)]
    after = {panes[0].key: builder.communicate(timeout=120)[0]}
    for index, column in enumerate(others, start=1):
        after[panes[index].key] = column.communicate(timeout=120)[0]

    assert board_snapshot.read_stats(snapshot)["gathers"] == "2"
    flocks = pathlib.Path(f"{record}.flock").read_text(encoding="utf-8").splitlines()
    waits = [line for line in flocks if " -s -w " in f" {line.split(' ', 1)[1]} "]
    for pane in panes[1:]:
        assert sum(line.startswith(f"{pane.key} ") for line in waits) == 1, (pane.key, waits)
    assert not any(line.startswith(f"{panes[0].key} ") for line in waits), waits
    sleeps = pathlib.Path(f"{record}.sleep")
    assert not sleeps.exists() or not sleeps.read_text(encoding="utf-8").strip(), sleeps.read_text(encoding="utf-8")

    cold = fixture.new_temp_root()
    for index, pane in enumerate(panes):
        env = fixture_env(fixture, temp_root=cold, extra_env=dict(commands[index].env))
        fresh = subprocess.run(
            [*commands[index].argv, *board_widths], env=env, cwd=fixture.base, capture_output=True, timeout=120
        )
        assert after[pane.key] == fresh.stdout, pane.key
    assert after[panes[0].key] != before[panes[0].key], "the BUGS column printed the board from before the change"
