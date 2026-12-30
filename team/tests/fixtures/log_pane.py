"""
log_pane.py
===========
The dashboard's merged log pane (scripts/dashboard/logs.sh) running over an
empty kanban root, on a terminal of the test's own, and what it has shown.

    pane = LogPane(tmp_path, process_holder, recording_shims.bin_dir)
    pane.start()
    pane.write("cron-coder.log", "a line")
    pane.wait_for("a line")
    pane.close()

The process holder ends the pane at teardown; ``close`` closes the terminal.
A subclass that starts another log pane overrides ``start``.
"""

from __future__ import annotations

import os
import pathlib

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


class LogPane:
    """The running pane over an empty kanban root, and what it has shown so far."""

    def __init__(self, tmp_path: pathlib.Path, holder: ProcessHolder, bin_dir: pathlib.Path) -> None:
        self.logs = tmp_path / "root" / "logs"
        self.logs.mkdir(parents=True)
        # As in tmux, the pane writes to a terminal: its programs then pass each line on as it comes.
        self._screen, self._terminal = os.openpty()
        os.set_blocking(self._screen, False)
        self._shown = b""
        self._bin_dir = bin_dir
        self._home = tmp_path
        self._holder = holder

    def start(self) -> None:
        env = build_scrubbed_env(
            home_dir=self._home,
            extra_path_dirs=[self._bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.logs.parent),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self._home / "temp"),
                "NO_COLOR": "1",
                "TZ": "UTC",
            },
        )
        self.process = self._holder.start(
            ["bash", "scripts/dashboard/logs.sh"], cwd=str(_TEAM_DIR), env=env, stdout=self._terminal
        )

    def close(self) -> None:
        os.close(self._terminal)
        os.close(self._screen)

    def write(self, name: str, *lines: str) -> None:
        """Append *lines* to a cron log, as a cron job's output does."""
        with (self.logs / name).open("a", encoding="utf-8") as log:
            log.writelines(f"{line}\n" for line in lines)

    def lines(self) -> list[str]:
        try:
            while chunk := os.read(self._screen, 65536):
                self._shown += chunk
        except BlockingIOError:
            pass
        return self._shown.decode().splitlines()

    def wait_for(self, text: str) -> None:
        wait_until(lambda: any(line.endswith(text) for line in self.lines()), what=f"a line ending in {text!r}")
