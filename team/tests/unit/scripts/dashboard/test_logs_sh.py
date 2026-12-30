"""Tests of ``scripts/dashboard/logs.sh``: the merged log pane."""

from __future__ import annotations

import datetime
import os
import pathlib
import re
import shutil
import signal
from collections.abc import Iterator

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.log_pane import LogPane
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]
CRON_TEMPLATE = _TEAM_DIR / "scripts" / "cron-suggested.template.txt"


@pytest.fixture
def log_pane(
    tmp_path: pathlib.Path, process_holder: ProcessHolder, recording_shims: RecordingShims
) -> Iterator[LogPane]:
    pane = LogPane(tmp_path, process_holder, recording_shims.bin_dir)
    yield pane
    pane.close()


@pytest.mark.rule("DASH-09")
def test_a_line_written_to_any_cron_log_of_the_install_is_shown(log_pane: LogPane):
    # The jobs the install schedules, and the log each one's output goes to.
    jobs = [line for line in CRON_TEMPLATE.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    names = sorted({name for line in jobs for name in re.findall(r"/logs/([\w-]+\.log)", line)})
    assert {"cron-overwatch-sweep.log", "cron-cleanup.log"} <= set(names)
    log_pane.start()

    for name in names:
        log_pane.write(name, f"written to {name}")

    for name in names:
        log_pane.wait_for(f"written to {name}")


@pytest.mark.rule("DASH-09")
def test_a_cron_log_is_still_followed_after_it_was_rotated_away(log_pane: LogPane):
    log_pane.write("cron-coder.log", "before the rotation")
    log_pane.start()
    log_pane.wait_for("before the rotation")

    (log_pane.logs / "cron-coder.log").rename(log_pane.logs / "cron-coder.log.1")
    log_pane.write("cron-coder.log", "after the rotation")

    log_pane.wait_for("after the rotation")


class PaneClock:
    """The time of day the pane's awk program reads, set by the test."""

    def __init__(self, path: pathlib.Path, shims: RecordingShims) -> None:
        self._path = path
        # The real awk, its clock calls answered from the file.
        clock = f'function test_now(  t) {{ getline t < "{path}"; close("{path}"); return t + 0 }}'
        shims.add(
            "awk",
            body=f"""\
arguments=()
for argument in "$@"; do
    argument="${{argument//systime()/test_now()}}"
    argument="${{argument//strftime(\\"%H:%M:%S\\")/strftime(\\"%H:%M:%S\\", test_now())}}"
    [[ "$argument" == *"test_now()"* ]] && argument='{clock}'$'\\n'"$argument"
    arguments+=("$argument")
done
exec {shutil.which("awk")} "${{arguments[@]}}"
""",
        )

    def set(self, time_of_day: str) -> None:
        now = datetime.datetime.fromisoformat(f"2026-01-15T{time_of_day}+00:00")
        new = self._path.with_suffix(".new")
        new.write_text(f"{int(now.timestamp())}\n", encoding="utf-8")
        new.replace(self._path)


def _all_stopped(group: int) -> bool:
    """Whether every process of the process group *group* is stopped."""
    states = []
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        try:
            state, _parent, process_group = stat.read_text().rpartition(") ")[2].split()[:3]
        except OSError:
            continue
        if int(process_group) == group:
            states.append(state)
    return bool(states) and set(states) <= {"T", "Z"}


@pytest.mark.rule("DASH-08")
def test_a_log_pane_shown_again_names_the_hidden_span_before_the_lines_it_replays(
    log_pane: LogPane, tmp_path: pathlib.Path, recording_shims: RecordingShims
):
    clock = PaneClock(tmp_path / "now", recording_shims)
    clock.set("03:12:04")
    log_pane.start()
    log_pane.write("cron-coder.log", "seen at once")
    log_pane.wait_for("seen at once")

    # A hidden pane's process group is stopped, and continued when the pane is visible again.
    os.killpg(log_pane.process.pid, signal.SIGSTOP)
    wait_until(lambda: _all_stopped(log_pane.process.pid), what="the pane stopping")
    log_pane.write("cron-coder.log", "first while hidden", "second while hidden")
    clock.set("09:00:01")
    os.killpg(log_pane.process.pid, signal.SIGCONT)
    log_pane.wait_for("second while hidden")

    before, mark, *replayed = log_pane.lines()
    assert "03:12:04" in before
    assert "03:12:04" in mark
    assert "09:00:01" in mark
    assert [line.partition("] ")[2] for line in replayed] == ["first while hidden", "second while hidden"]
    assert all("09:00:01" in line for line in replayed)
