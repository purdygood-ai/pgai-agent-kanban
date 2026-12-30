"""
wake_batch_firing.py
====================
An idle install with one project, and firings of the real ``wake-batch.sh``
on it. The provider is the stub, and a firing that reaches it fails the test.

    def test_the_second_firing_is_skipped(two_project_root, tmp_path):
        firing = Firing(two_project_root, tmp_path)
        assert [firing.fires_a_batch(), firing.fires_a_batch()] == [True, False]

*root* is a kanban root that holds a project called ``project-a``, as the
``two_project_root`` fixture builds it; every other project is taken out of
the registry. ``project-a`` has no dev tree, and every path of the install is
an hour old, so what a test then changes is the only new input.
"""

from __future__ import annotations

import datetime
import os
import pathlib
import re

from tests.fixtures.claude_provider_stub import call_count, install_claude_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_PROJECT = "project-a"
_HOUR = 3600


def firing_line(result: BashResult, agent: str) -> str:
    """The one line of its own a firing prints, checked for its time and agent."""
    found = re.findall(rf"^\[(\S+)\] wake-batch\({agent}\): (.*)$", result.stdout, re.M)
    assert len(found) == 1, result.stdout
    [(time, text)] = found
    assert datetime.datetime.fromisoformat(time).tzinfo is not None
    return text


class Firing:
    """An idle install with one project, which has no dev tree, and firings of ``wake-batch.sh`` on it."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path) -> None:
        self.root = root
        self.work = work
        self.project = root / "projects" / _PROJECT
        self.stamp = root / f"locks/wake-idle-coder-{_PROJECT}.stamp"
        install_claude_provider_stub(work / "bin", work / "control")
        (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
        (self.project / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\nworkflow_type = document\n", encoding="utf-8"
        )
        self.set_idle_minutes(10)
        self.age()

    def age(self) -> None:
        """Make every file and folder of the install an hour old, so no firing finds one newer than its stamp."""
        for path in [self.root, *self.root.rglob("*")]:
            at = path.stat().st_mtime - _HOUR
            os.utime(path, (at, at))

    @property
    def ledger(self) -> list[str]:
        """The lines of the project's blocked-interval ledger."""
        return (self.project / "metrics/blocked-intervals.jsonl").read_text(encoding="utf-8").splitlines()

    def queue_line(self, line: str) -> None:
        """Add *line* to the coder's queue."""
        with (self.project / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"{line}\n")

    def set_idle_minutes(self, minutes: int) -> None:
        text = f"[wake]\nidle_full_pass_minutes = {minutes}\nlock_wait_seconds = 0\n"
        (self.root / "kanban.cfg").write_text(text, encoding="utf-8")

    def fire(self) -> str:
        """Fire the coder once; the firing's own line, without its time and agent."""
        env = build_scrubbed_env(
            home_dir=self.work,
            extra_path_dirs=[self.work / "bin"],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
            },
        )
        result = run_bash(self.work, "bash scripts/wake-batch.sh --agent=coder", base_env=env)
        assert result.returncode == 0, result.stderr
        assert call_count(self.work / "control") == 0, "an idle or halted project reached the provider"
        return firing_line(result, "coder")

    def fires_a_batch(self) -> bool:
        """Fire once; whether the project got a batch."""
        line = self.fire()
        started = "starting batches" in line
        assert started != line.startswith("done: completed=0"), line
        return started
