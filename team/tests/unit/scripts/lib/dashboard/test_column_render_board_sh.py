"""Tests of ``scripts/lib/dashboard/column_render_board.sh``: the build lock of the shared board snapshot."""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

#: How long a column may wait for another column's build; a stalled column uses it up.
BUILD_WAIT_SECONDS = 20
#: A column that does not stall is done well before that.
NO_STALL_SECONDS = 10

# One board column. In place of the Python program that gathers and draws, a stand-in: a build
# counts itself, waits when "hold" exists, and stores "board by <column>"; a read prints the
# snapshot, or answers 3 (missing). "direct" is the column's own render, without the snapshot.
_COLUMN = """\
set -euo pipefail
source scripts/dashboard/lib/snapshot.sh
source scripts/lib/dashboard/column_render_board.sh
KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" USE_COLOR=false SUBCOMMAND=queue COLUMN_TYPE=pm PANE_LABEL=PM WIDTH=30
DASHBOARD_MIN_ROWS_PER_COLUMN=13 DASHBOARD_MAX_ROWS_PER_COLUMN=34
DASHBOARD_MIN_ROWS_PER_PROJECT=3 DASHBOARD_MAX_ROWS_PER_PROJECT=8
column_render_palette_args() { _COLUMN_RENDER_PALETTE_ARGS=(); }
column_render_gather_board_multi() { :; }
column_render_gather_data() { :; }
column_render_render_multi_project() { echo direct; }
pp_run_ops() {
    local snapshot="${3#--snapshot=}"
    if [[ "$2" == board-build ]]; then
        echo "$NAME" >> "$HOME/builds"
        if [[ -e "$HOME/hold" ]]; then read -r _ < "$HOME/hold"; fi
        echo "board by $NAME" > "$snapshot"
    elif [[ ! -e "$snapshot" ]]; then
        return 3
    fi
    cat "$snapshot"
}
column_render_board_render
"""


class Board:
    """One board whose columns run as processes of their own."""

    def __init__(self, home: pathlib.Path, root: pathlib.Path, holder: ProcessHolder) -> None:
        self.home = home
        self.holder = holder
        self.env = build_scrubbed_env(
            home_dir=home,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
                "PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS": str(BUILD_WAIT_SECONDS),
            },
        )
        self.snapshots = root / "logs" / "dashboard" / "snapshots"

    def column(self, name: str, *, no_lock_table: bool = False) -> BashResult:
        """Draw one column to its end; *no_lock_table* makes the host one whose /proc/locks cannot be read."""
        script = f"NAME={name}\n{_COLUMN}"
        if no_lock_table:
            unknown = "_column_render_board_flock_state() { echo unknown; }\n"
            script = script.replace("column_render_board_render\n", f"{unknown}column_render_board_render\n")
        return run_bash(self.home, script, base_env=self.env, timeout=NO_STALL_SECONDS)

    def start_column(self, name: str) -> subprocess.Popen:
        """Start one column and return at once."""
        return self.holder.start(
            ["bash", "-c", f"NAME={name}\n{_COLUMN}"],
            env=self.env,
            cwd=pathlib.Path(__file__).resolve().parents[5],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def builds(self) -> list[str]:
        """The columns that started a build so far."""
        log = self.home / "builds"
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    def start_a_build_that_waits(self) -> subprocess.Popen:
        """Start column "first" and return once it is in the middle of its build."""
        os.mkfifo(self.home / "hold")
        column = self.start_column("first")
        wait_until(self.builds, what="the first column's build")
        return column

    def lock_file(self) -> pathlib.Path:
        (lock_file,) = self.snapshots.glob("*.lock")
        return lock_file


@pytest.fixture
def board(tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path, process_holder: ProcessHolder) -> Board:
    return Board(tmp_path, minimal_kanban_root, process_holder)


@pytest.mark.rule("DASH-13")
def test_a_column_killed_mid_build_does_not_stall_the_next_column(board: Board):
    killed = board.start_a_build_that_waits()
    os.killpg(os.getpgid(killed.pid), signal.SIGKILL)
    killed.wait()
    (board.home / "hold").unlink()

    done = board.column("second")

    assert (done.returncode, done.stdout) == (0, "board by second\n"), done.stderr
    assert list(board.snapshots.glob("*.lock")) == []


@pytest.mark.rule("DASH-13")
@pytest.mark.parametrize(
    ("pid_reused", "no_lock_table"),
    [(False, False), (True, False), (True, True)],
    ids=["dead-pid", "recycled-pid", "recycled-pid-and-no-lock-table"],
)
def test_the_lock_file_of_a_dead_builder_is_taken_over_and_the_board_built(
    board: Board, process_holder: ProcessHolder, pid_reused: bool, no_lock_table: bool
):
    board.start_a_build_that_waits()
    lock_file = board.lock_file()
    record = dict(line.split("=", 1) for line in lock_file.read_text(encoding="utf-8").splitlines())
    process_holder.end_all()
    (board.home / "hold").unlink()
    # The record names the dead builder's start time, and a pid that is free or another process has now.
    record["pid"] = str(process_holder.start().pid if pid_reused else process_holder.dead_pid())
    lock_file.write_text("".join(f"{key}={value}\n" for key, value in record.items()), encoding="utf-8")

    done = board.column("second", no_lock_table=no_lock_table)

    assert (done.returncode, done.stdout) == (0, "board by second\n"), done.stderr


@pytest.mark.rule("DASH-13")
def test_a_column_waits_for_a_live_builder_and_shows_its_board(board: Board):
    first = board.start_a_build_that_waits()
    second = board.start_column("second")
    lock_inode = board.lock_file().stat().st_ino
    waiting = f"/proc/{second.pid}/fd"
    wait_until(
        lambda: any(_inode(fd) == lock_inode for fd in pathlib.Path(waiting).iterdir()),
        what="the second column's wait on the build lock",
    )
    (board.home / "hold").write_text("go\n", encoding="utf-8")

    shown = [column.communicate(timeout=NO_STALL_SECONDS)[0] for column in (first, second)]

    assert shown == [b"board by first\n", b"board by first\n"]
    assert board.builds() == ["first"]


def _inode(fd: pathlib.Path) -> int | None:
    try:
        return fd.stat().st_ino
    except OSError:
        return None
