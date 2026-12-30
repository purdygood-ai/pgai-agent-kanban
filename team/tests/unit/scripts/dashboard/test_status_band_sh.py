"""Tests of ``scripts/dashboard/status-band.sh``: what the schedule band says about each lane's last firing."""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

AGENTS = ("pm", "coder", "writer", "tester", "cm")
AT = "[2026-01-15T12:00:00+00:00]"
# A batch before the firing under test: its result must never be read as that firing's.
EARLIER_BATCH = (
    f'{AT} project demo: done: completed=2 project_elapsed=9s batch_elapsed=9s reason="reached MAX_TASKS_PER_WAKE"\n'
    f"{AT} done: iterated 1 project(s), total elapsed=9s\n"
)
_ROW = re.compile(r"^([A-Z]+) +(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d|no \w+ yet) +(.+?) +:\d\d \(in ")
#: The words the dashboard has for a value it could not read.
UNKNOWN = re.compile(r"\b(unknown|unreadable)\b", re.IGNORECASE)
#: A regular file whose first read fails with an input/output error, for root too.
UNREADABLE_FILE = "/proc/self/mem"


def _batch(reason: str) -> str:
    """The closing lines of a batch that completed nothing for *reason*."""
    return (
        f'{AT} project demo: done: completed=0 project_elapsed=1s batch_elapsed=1s reason="{reason}"\n'
        f"{AT} done: iterated 1 project(s), total elapsed=1s\n"
    )


def _firing(reason: str) -> str:
    """The one line of a firing that started no batch for *reason*."""
    return f'{AT} wake-batch(coder): done: completed=0 reason="{reason}"\n'


class Band:
    """A kanban root whose crontab fires the five chain agents, and its schedule band."""

    def __init__(self, root: pathlib.Path, shims) -> None:
        self.root = root
        self.shims = shims
        (root / "logs").mkdir()
        lines = (f"*/5 * * * * {root}/scripts/wake-batch.sh --agent={agent} --sleep=0\n" for agent in AGENTS)
        shims.add("crontab", stdout="".join(lines))

    def log(self, agent: str, text: str) -> pathlib.Path:
        """Write *agent*'s cron log: an earlier batch, then *text*."""
        path = self.root / "logs" / f"cron-{agent}.log"
        path.write_text(EARLIER_BATCH + text, encoding="utf-8")
        return path

    def text(self) -> str:
        env = build_scrubbed_env(
            home_dir=self.root,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root)},
        )
        done = run_bash(self.root, "bash scripts/dashboard/status-band.sh --no-color", base_env=env)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def results(self, *logs: str) -> list[str]:
        """The LAST RESULT of one lane per given log text, all from one render."""
        for agent, text in zip(AGENTS, logs, strict=False):
            self.log(agent, text)
        rows = {match[1].lower(): match[3] for match in map(_ROW.match, self.text().splitlines()) if match}
        return [rows[agent] for agent in AGENTS[: len(logs)]]


@pytest.fixture
def band(tmp_path: pathlib.Path, recording_shims) -> Band:
    root = tmp_path / "root"
    root.mkdir()
    return Band(root, recording_shims)


@pytest.mark.rule("DASH-04")
def test_a_batch_that_did_nothing_is_labeled_by_what_stopped_it(band: Band):
    assert band.results(
        _batch("no more BACKLOG tasks in pm queue"),
        _batch("HALT flag detected at /srv/kanban/HALT"),
        _batch("provider claude paused at its usage limit until 2026-01-15T15:00:00Z -- not dispatching"),
        _batch("stop file present at /srv/kanban/stop (left in place; remove it to resume dispatch)"),
        _batch("repo lock held by another chain after the idle re-checks; the dispatchable cm task waits"),
    ) == ["idle (no BACKLOG)", "HALT skip", "provider paused", "stop file", "contended"]


@pytest.mark.rule("DASH-04")
def test_a_firing_that_started_no_batch_shows_its_own_reason(band: Band):
    assert band.results(
        _firing("HALT present at /srv/kanban/HALT"),
        _firing("nothing changed since the last idle pass: project demo (idle stamp /srv/kanban/locks/x.stamp)"),
    ) == ["HALT skip", "idle (unchanged)"]


@pytest.mark.rule("DASH-04")
def test_a_batch_stopped_before_any_project_never_shows_the_batch_before_it(band: Band):
    ended = f"{AT} done: iterated 0 project(s), total elapsed=0s\n"
    assert band.results(
        f"{AT} stop file present at /srv/kanban/stop -- stopping the batch before project demo\n{ended}",
        f"{AT} project demo: per-project HALT present, skipping\n{ended}",
        f"{AT} project demo: disabled in projects.cfg, skipping\n{ended}",
        ended,
    ) == ["stop file", "HALT skip", "project disabled", "no project run"]


@pytest.mark.rule("DASH-04")
def test_a_lane_waiting_for_a_held_lock_is_contended(band: Band):
    waiting = (
        f"{AT} project demo: repo lock held by wake chain cm -- probe held, deferring for an end-of-iteration retry\n"
    )

    assert band.results(waiting) == ["contended"]


@pytest.mark.rule("DASH-04")
def test_the_word_halt_inside_a_path_is_not_a_halt_skip(band: Band):
    results = band.results(
        _batch("stop file present at /srv/HALT/stop (left in place; remove it to resume dispatch)"),
        _firing("nothing changed since the last idle pass: project demo (idle stamp /srv/HALT/locks/x.stamp)"),
        _batch("provider claude paused at its usage limit until /srv/HALT -- not dispatching"),
        _batch("task tool missing under /srv/HALT/tools"),
    )

    assert results[:3] == ["stop file", "idle (unchanged)", "provider paused"]
    assert results[3] != "HALT skip"


@pytest.mark.rule("DASH-02")
def test_a_cron_log_that_cannot_be_read_is_shown_as_unknown(band: Band):
    (band.root / "logs" / "cron-coder.log").symlink_to(UNREADABLE_FILE)

    shown = band.text()
    row = next(line for line in shown.splitlines() if line.startswith("CODER"))

    assert UNKNOWN.search(row)
    assert "no result yet" not in row
    assert _columns(shown, "CODER")[1:3] == ["unknown", "unknown"]
    assert re.match(r":\d\d \(in ", _columns(shown, "CODER")[3])


def _columns(shown: str, agent: str) -> list[str]:
    """The AGENT, LAST FIRED, LAST RESULT and NEXT columns of *agent*'s row in *shown*."""
    row = next(line for line in shown.splitlines() if line.startswith(agent))
    # Fixed columns of 10, 19 and 18 characters, one space apart; NEXT runs to the end.
    return [row[0:10].strip(), row[11:30].strip(), row[31:49].strip(), row[50:].strip()]


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("second_log", "fired", "result"),
    [
        (f"{AT} cleanup_logs: result: cleaned 3\n", "2026-01-15 12:00:00", "cleaned 3"),
        (None, "unknown", "unknown"),
    ],
    ids=["a-finished-run-in-the-other-log", "no-other-log"],
)
def test_the_cleanup_row_ranks_an_unreadable_log_below_a_finished_run(
    band: Band, second_log: str | None, fired: str, result: str
):
    lines = (f"*/5 * * * * {band.root}/scripts/wake-batch.sh --agent={agent} --sleep=0\n" for agent in AGENTS)
    band.shims.add("crontab", stdout="".join(lines) + f"*/5 * * * * {band.root}/scripts/cleanup.sh\n")
    (band.root / "logs" / "cron-cleanup.log").symlink_to(UNREADABLE_FILE)
    if second_log is not None:
        (band.root / "logs" / "cron-cleanup-logs.log").write_text(second_log, encoding="utf-8")

    columns = _columns(band.text(), "CLEANUP")

    assert columns[1:3] == [fired, result]
    assert re.match(r":\d\d \(in ", columns[3])


@pytest.mark.rule("DASH-02")
def test_a_missing_log_and_an_empty_log_keep_their_own_words(band: Band):
    (band.root / "logs" / "cron-coder.log").write_text("", encoding="utf-8")

    shown = band.text()

    assert _columns(shown, "PM")[1:3] == ["no log yet", "no log yet"]
    assert _columns(shown, "CODER")[1:3] == ["no data yet", "no result yet"]


@pytest.mark.rule("DASH-02")
def test_an_empty_schedule_is_still_manual_mode_only(band: Band):
    band.shims.add("crontab", stdout="")

    shown = band.text()

    assert "manual mode only" in shown
    assert not UNKNOWN.search(shown)


@pytest.mark.rule("DASH-02")
def test_a_schedule_that_could_not_be_read_is_shown_as_unknown(band: Band):
    real = shlex.quote(shutil.which("python3"))
    band.shims.add("python3", body=f'[[ "$*" == *roster_entries.py* ]] && exit 1\nexec {real} "$@"')

    shown = band.text()

    assert UNKNOWN.search(shown)
    assert "manual mode only" not in shown


@pytest.mark.rule("DASH-04")
def test_the_word_halt_in_a_path_is_not_a_halt_skip_when_the_batch_ran_no_project(band: Band):
    stopped = (
        f"{AT} stop file present at /srv/HALT/stop -- stopping the batch before project demo\n"
        f"{AT} done: iterated 0 project(s), total elapsed=0s\n"
    )

    assert band.results(stopped) == ["stop file"]


@pytest.mark.rule("DASH-20")
def test_a_pseudocron_schedule_no_scheduler_runs_keeps_every_row_and_reads_not_running(band: Band):
    band.shims.add("crontab", stdout="")
    jobs = (f"{minute} scripts/wake-batch.sh --agent={agent} --sleep=0\n" for minute, agent in enumerate(AGENTS))
    (band.root / "pseudocron.cfg").write_text("".join(jobs), encoding="utf-8")
    band.log("coder", _batch("no more BACKLOG tasks in coder queue"))

    shown = band.text()

    rows = [_columns(shown, agent.upper()) for agent in AGENTS]
    assert [row[0] for row in rows] == [agent.upper() for agent in AGENTS]
    assert [row[3] for row in rows] == ["not running"] * len(AGENTS)
    assert rows[1][1:3] == ["2026-01-15 12:00:00", "idle (no BACKLOG)"]
    assert rows[0][1:3] == ["no log yet", "no log yet"]
