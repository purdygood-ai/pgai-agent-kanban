"""Tests of ``pgai_agent_kanban/dashboard/schedule_text.py``: the schedule text the dashboard's panes read."""

from __future__ import annotations

import fcntl
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.dashboard.schedule_text import SCHEDULER_STOPPED_MARK, schedule_text
from pgai_agent_kanban.ops.locks import scheduler_lock_path
from pgai_agent_kanban.ops.scheduler_path import read_scheduler_path
from tests.fixtures.process_holder import ProcessHolder

#: The real cron parser the panes parse the schedule with.
CRON_PARSER = pathlib.Path(__file__).resolve().parents[4] / "pm-agent" / "lib" / "cron_parser.py"
#: Two agents at their own minutes, in pseudocron.cfg's form.
PSEUDOCRON_CFG = (
    "5  scripts/wake-batch.sh --agent=pm --sleep=0 >> logs/cron-pm.log 2>&1\n"
    "35 scripts/wake-batch.sh --agent=coder --sleep=0 >> logs/cron-coder.log 2>&1\n"
)
#: Holds a flock on the file named by argv[1], as the scheduler holds its lock, until its input closes.
HOLD_LOCK = (
    "import fcntl, sys\n"
    "handle = open(sys.argv[1], 'a')\n"
    "fcntl.flock(handle, fcntl.LOCK_EX)\n"
    "print('held', flush=True)\n"
    "sys.stdin.read()\n"
)


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root whose schedule is pseudocron.cfg."""
    kanban = tmp_path / "kanban root"
    kanban.mkdir()
    (kanban / "pseudocron.cfg").write_text(PSEUDOCRON_CFG, encoding="utf-8")
    return kanban


def _hold_scheduler_lock(root: pathlib.Path, holder: ProcessHolder) -> subprocess.Popen:
    """Start a process holding *root*'s scheduler lock; return it once it holds the lock."""
    lock = scheduler_lock_path(root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    proc = holder.start([sys.executable, "-c", HOLD_LOCK, str(lock)], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    return proc


def _rows(text: str) -> list[str]:
    """The schedule lines a cron parser reads: every line that is not blank or a comment."""
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _notice(text: str) -> str | None:
    """The notice the stopped-scheduler line carries, or None when the text has none."""
    last = text.rstrip("\n").rpartition("\n")[2]
    return last.removeprefix(SCHEDULER_STOPPED_MARK) if last.startswith(SCHEDULER_STOPPED_MARK) else None


def _tree(root: pathlib.Path) -> dict[str, tuple[int, int]]:
    """Every path under *root* with its modification time and size."""
    return {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for path in [root, *root.rglob("*")]}


@pytest.mark.rule("DASH-20")
def test_a_pseudocron_schedule_no_scheduler_runs_keeps_its_rows_and_ends_with_the_start_command(root: pathlib.Path):
    text = schedule_text("", root, CRON_PARSER)

    notice = _notice(text)
    assert notice is not None
    assert f"PGAI_AGENT_KANBAN_ROOT_PATH='{root}' python3 '{root}/scripts/pseudocron.py'" in notice
    assert "container" in notice
    assert len(_rows(text)) == 2
    assert all("--agent=" in row for row in _rows(text))


@pytest.mark.rule("DASH-20")
def test_the_schedule_follows_the_scheduler_lock_and_agrees_with_the_scheduler_state(
    root: pathlib.Path, process_holder: ProcessHolder
):
    stopped = schedule_text("", root, CRON_PARSER)
    scheduler = _hold_scheduler_lock(root, process_holder)

    running = schedule_text("", root, CRON_PARSER)
    running_state = read_scheduler_path(root).running
    process_holder.end(scheduler)
    after = schedule_text("", root, CRON_PARSER)

    assert _notice(running) is None
    assert _rows(running) == _rows(stopped)
    assert running_state is True
    assert _notice(after) is not None
    assert read_scheduler_path(root).running is False


@pytest.mark.rule("DASH-20")
@pytest.mark.parametrize("held", [False, True], ids=["lock-free", "lock-held"])
def test_a_crontab_job_of_the_root_is_shown_as_it_always_was(
    root: pathlib.Path, process_holder: ProcessHolder, held: bool
):
    crontab = f"*/30 * * * * '{root}/scripts/wake-batch.sh' --agent=coder\n"
    if held:
        _hold_scheduler_lock(root, process_holder)

    assert schedule_text(crontab, root, CRON_PARSER) == crontab


@pytest.mark.rule("DASH-20")
def test_a_root_with_no_schedule_reads_as_no_schedule(root: pathlib.Path):
    (root / "pseudocron.cfg").unlink()

    assert schedule_text("", root, CRON_PARSER) == ""


@pytest.mark.rule("DASH-20", "DASH-01")
def test_the_read_writes_nothing_and_leaves_the_scheduler_lock_free(root: pathlib.Path):
    lock = scheduler_lock_path(root)
    lock.parent.mkdir(parents=True)
    lock.write_text("holder=pseudocron\npid=1\n", encoding="utf-8")
    before = _tree(root)

    schedule_text("", root, CRON_PARSER)

    assert _tree(root) == before
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
