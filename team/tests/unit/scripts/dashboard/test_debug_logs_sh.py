"""Tests of ``scripts/dashboard/debug-logs.sh``: the merged pane of the agents' debug logs."""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterator

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.log_pane import LogPane
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]


class DebugLogPane(LogPane):
    """The running debug-logs pane over a root with two projects; its waits between two looks end when told."""

    def __init__(self, tmp_path: pathlib.Path, holder: ProcessHolder, shims: RecordingShims) -> None:
        super().__init__(tmp_path, holder, shims.bin_dir)
        self.root = build_two_project_root(tmp_path, subdir="root")
        self._timer = tmp_path / "timer"
        os.mkfifo(self._timer)
        shims.add("sleep", body=f'read -r _ < "{self._timer}"')

    def start(self) -> None:
        env = build_scrubbed_env(
            home_dir=self._home,
            extra_path_dirs=[self._bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self._home / "temp"),
                "NO_COLOR": "1",
                "TERM": "dumb",
            },
        )
        self.process = self._holder.start(
            ["bash", "scripts/dashboard/debug-logs.sh"], cwd=str(_TEAM_DIR), env=env, stdout=self._terminal
        )

    def end_wait(self) -> None:
        """End the wait the pane is in, once it is in one."""

        def ended() -> bool:
            try:
                timer = os.open(self._timer, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:  # the pane does not wait yet
                return False
            os.close(timer)
            return True

        wait_until(ended, what="the pane waiting to look again")


@pytest.fixture
def pane(
    tmp_path: pathlib.Path, process_holder: ProcessHolder, recording_shims: RecordingShims
) -> Iterator[DebugLogPane]:
    pane = DebugLogPane(tmp_path, process_holder, recording_shims)
    yield pane
    pane.close()


@pytest.mark.rule("DASH-09")
def test_the_stream_starts_when_verbose_mode_is_switched_on_after_the_pane_started(pane: DebugLogPane):
    project = pane.root / "projects/project-a"
    (project / "logs/debug").mkdir()
    log = project / "logs/debug/coder.log"
    log.write_text("before the switch\n", encoding="utf-8")
    pane.start()
    wait_until(lambda: any("[debug-logs]" in line for line in pane.lines()), what="the placeholder")
    assert not any("before the switch" in line for line in pane.lines())

    with (project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[debug]\nverbose_mode = true\n")
    pane.end_wait()
    pane.wait_for("before the switch")

    with log.open("a", encoding="utf-8") as stream:
        stream.write("after the switch\n")
    pane.wait_for("after the switch")


@pytest.mark.rule("DASH-09")
@pytest.mark.parametrize("registry_text", [None, "# no project here\n"], ids=["missing", "no-project-section"])
def test_the_pane_names_the_project_registry_when_it_cannot_be_read(pane: DebugLogPane, registry_text: str | None):
    registry = pane.root / "projects.cfg"
    registry.unlink()
    if registry_text is not None:
        registry.write_text(registry_text, encoding="utf-8")

    pane.start()

    pane.wait_for(str(registry))
    assert any("[debug-logs]" in line and "unreadable" in line for line in pane.lines())
