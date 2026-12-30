"""Tests of ``scripts/dashboard/cadence-loop.sh``: when a dashboard pane renders, and what stays on it when it does not.

The loop runs over a stand-in renderer. Its interval sleeps are counted as ticks by the redraw harness, which
runs a tick's hook at the start of the tick, so a test changes the fixture between two renders at a known point.
"""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
import re
import signal
import subprocess

import pytest

from tests.fixtures.dashboard_redraw_harness import (
    CADENCE_LOOP,
    LoopRun,
    PaneCommand,
    RedrawFixture,
    build_redraw_fixture,
    fixture_env,
    run_cadence_loop,
)
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder

_ESCAPE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|[@-Z\\-_])")
_NEVER = "3600"

# Prints what the operator would see of the stop file, the global HALT and one task. "broken" beside it is
# sourced first, so a hook can make the next render fail.
_RENDERER = """\
#!/bin/bash
here="$(dirname "$0")"
[[ -e "$here/broken" ]] && source "$here/broken"
root="$PGAI_AGENT_KANBAN_ROOT_PATH"
echo "board"
[[ -e "$root/STOP" ]] && echo "stopped" || echo "not stopped"
[[ -e "$root/HALT" ]] && echo "halted" || echo "not halted"
echo "task: $(tail -n 1 "$root/projects/project-a/tasks/CODER-20260115-900-watched/status.md")"
"""


def _lines(frame: bytes) -> list[str]:
    """The text lines of one painted frame."""
    return _ESCAPE.sub("", frame.decode()).splitlines()


@dataclasses.dataclass(frozen=True)
class Pane:
    """A pane over the stand-in renderer, on a kanban root of the test's own."""

    fixture: RedrawFixture
    folder: pathlib.Path

    @property
    def root(self) -> pathlib.Path:
        return self.fixture.kanban_root

    @property
    def task_status(self) -> pathlib.Path:
        return self.root / "projects/project-a/tasks/CODER-20260115-900-watched/status.md"

    def loop(self, redraw: str, *, ticks: int, on_tick: dict[int, str] | None = None, **options) -> LoopRun:
        """Run the loop for *ticks* ticks; *on_tick* holds the bash to run at the start of a tick.

        No clock-driven render is due unless *options* say so (``extra_env``, layered last).
        """
        hook = self.folder / "hook"
        cases = "".join(f"{tick}) {command} ;;\n" for tick, command in (on_tick or {}).items())
        text = f'#!/bin/bash\nroot={self.root}\nhere={self.folder}\nread -r loop < "$PGAI_REDRAW_LOOP_PIDFILE"\n'
        hook.write_text(f'{text}case "$1" in\n{cases}esac\n', encoding="utf-8")
        hook.chmod(0o755)
        clocks = {"PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": _NEVER, "PGAI_DASHBOARD_FULL_REPAINT_SECONDS": _NEVER}
        extra_env = {**clocks, **options.pop("extra_env", {})}
        run = run_cadence_loop(
            self.fixture,
            PaneCommand(argv=(str(self.folder / "show-header.sh"),), env=()),
            ticks=ticks,
            tick_hook=hook,
            loop_args=["--redraw", redraw],
            extra_env=extra_env,
            timeout=20,
            **options,
        )
        assert run.ticks == ticks, run.diagnostic()
        return run


@pytest.fixture
def pane(tmp_path: pathlib.Path) -> Pane:
    fixture = build_redraw_fixture(tmp_path)
    # The name is the header pane's: the loop looks the pane's inputs up by it.
    renderer = tmp_path / "pane" / "show-header.sh"
    renderer.parent.mkdir()
    renderer.write_text(_RENDERER, encoding="utf-8")
    renderer.chmod(0o755)
    made = Pane(fixture, renderer.parent)
    made.task_status.parent.mkdir()
    made.task_status.write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    return made


@pytest.mark.rule("DASH-16")
@pytest.mark.parametrize(
    ("stop_file_before", "change", "shows"),
    [
        (False, ': > "$root/STOP"', "stopped"),
        (True, 'rm "$root/STOP"', "not stopped"),
        (False, ': > "$root/HALT"', "halted"),
        (False, 'printf "WORKING\\n" >> "$root"/projects/project-a/tasks/*-watched/status.md', "task: WORKING"),
    ],
    ids=["stop-file-written", "stop-file-removed", "halt-written", "task-changed"],
)
def test_a_change_pane_renders_only_on_the_tick_one_of_its_inputs_changed(
    pane: Pane, stop_file_before: bool, change: str, shows: str
):
    if stop_file_before:
        (pane.root / "STOP").touch()

    run = pane.loop("change", ticks=2, on_tick={2: change})

    assert len(run.frames) == 2, "one render on arrival, none on the idle tick, one after the change"
    assert shows not in _lines(run.frames[0])
    assert shows in _lines(run.frames[1])
    assert run.frames[1] == pane.loop("periodic", ticks=0).frames[0]


@pytest.mark.rule("DASH-16")
@pytest.mark.parametrize(
    ("redraw", "due", "renders"),
    [
        ("change", "PGAI_DASHBOARD_FULL_REPAINT_SECONDS", 2),
        ("change", "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS", 1),
        ("change+slow", "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS", 2),
        ("periodic", None, 2),
    ],
    ids=["change-at-full-repaint", "change-at-slow-tick", "change-and-slow-at-slow-tick", "periodic-at-any-tick"],
)
def test_with_no_input_changed_only_what_the_class_names_makes_a_render_due(
    pane: Pane, redraw: str, due: str | None, renders: int
):
    run = pane.loop(redraw, ticks=1, tick_seconds="1", extra_env={due: "1"} if due else {})

    assert len(run.frames) == renders


@pytest.mark.rule("DASH-16")
@pytest.mark.parametrize("sent", ["USR1", "WINCH"], ids=["window-activated", "terminal-resized"])
def test_an_activation_or_a_resize_renders_an_unchanged_pane_at_once(pane: Pane, sent: str):
    # The tick lasts longer than the run may take: only a cut-short wait ends it in time.
    run = pane.loop("change", ticks=1, tick_seconds="30", on_tick={1: f'kill -s {sent} "$loop"'})

    assert len(run.frames) == 2


@pytest.mark.rule("DASH-16")
@pytest.mark.parametrize(
    ("broken", "named"), [("exit 113", "(exit 113)"), ("exit 0", "(exit 0)")], ids=["exits-non-zero", "prints-nothing"]
)
def test_a_failed_render_keeps_the_last_good_frame_with_a_footer_and_the_next_tick_retries(
    pane: Pane, broken: str, named: str
):
    # The failed render is one no changed input asked for, so no change brings the retry about.
    fail = f'echo "{broken}" > "$here/broken"; kill -s USR1 "$loop"'
    mend = 'rm "$here/broken"'

    run = pane.loop("change", ticks=3, on_tick={1: fail, 2: mend}, extra_env={"COLUMNS": "1000"})

    assert len(run.frames) == 3, "arrival, the failed render, its retry, and nothing on the last tick"
    good, failed, retried = map(_lines, run.frames)
    assert failed[:-1] == good[:-1]
    [log] = (pane.fixture.state_dir / "logs").glob("*.log")
    assert str(log) in failed[-1]
    assert named in failed[-1].replace(str(log), "")
    assert retried == good


@pytest.mark.rule("DASH-16")
def test_with_redraw_on_change_off_every_class_renders_as_a_periodic_pane(pane: Pane):
    with (pane.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[dashboard]\nredraw_on_change = false\n")

    runs = {redraw: pane.loop(redraw, ticks=2) for redraw in ("change", "change+slow", "periodic")}

    assert {redraw: len(run.frames) for redraw, run in runs.items()} == dict.fromkeys(runs, 3)
    assert {run.stdout for run in runs.values()} == {runs["periodic"].stdout}


@pytest.mark.rule("DASH-16")
def test_with_redraw_on_change_off_a_failed_render_leaves_no_footer(pane: Pane):
    fail = 'echo "exit 3" > "$here/broken"'

    run = pane.loop(
        "change",
        ticks=1,
        on_tick={1: fail},
        extra_env={"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "false", "COLUMNS": "1000"},
    )

    assert len(run.frames) == 2
    assert _lines(run.frames[1]) == []


@pytest.mark.rule("DASH-08")
def test_a_hidden_pane_renders_nothing_after_its_arrival_render(pane: Pane):
    run = pane.loop(
        "periodic",
        ticks=3,
        on_tick={2: ': > "$root/HALT"'},
        extra_env={"PGAI_DASHBOARD_CADENCE_FORCE_STATE": "hidden"},
    )

    assert len(run.frames) == 1
    assert "board" in _lines(run.frames[0])


@pytest.mark.rule("DASH-08")
def test_a_pane_that_becomes_visible_repaints_at_once(pane: Pane):
    visibility = pane.folder / "visibility"
    visibility.write_text("hidden\n", encoding="utf-8")

    # The hidden wait lasts longer than the run may take: only the activation signal ends it in time.
    run = pane.loop(
        "change",
        ticks=1,
        tick_seconds="30",
        on_tick={1: 'echo active > "$here/visibility"; kill -s USR1 "$loop"'},
        extra_env={"PGAI_DASHBOARD_CADENCE_FORCE_STATE": f"file:{visibility}"},
    )

    assert len(run.frames) == 2


def _process_state(pid: int) -> str:
    """The state letter of a process: ``T`` while it is stopped."""
    return pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2][0]


def _change_visibility(loop: subprocess.Popen, visibility: pathlib.Path, state: str, *, waits: int) -> None:
    """Set the pane's visibility and signal the loop, once it is in its wait of *waits* seconds."""

    def waiting() -> bool:
        for pid in pathlib.Path(f"/proc/{loop.pid}/task/{loop.pid}/children").read_text().split():
            with contextlib.suppress(OSError):
                if f"sleep\0{waits}\0".encode() in pathlib.Path(f"/proc/{pid}/cmdline").read_bytes():
                    return True
        return False

    wait_until(waiting, what=f"the wait of {waits}s")
    visibility.write_text(f"{state}\n", encoding="utf-8")
    loop.send_signal(signal.SIGUSR1)


@pytest.mark.rule("DASH-08")
def test_a_stream_pane_shows_nothing_while_hidden_and_catches_up_when_visible(
    pane: Pane, process_holder: ProcessHolder
):
    visibility, log, shown, pid_file = (pane.folder / name for name in ("visibility", "stream.log", "shown", "pid"))
    visibility.write_text("active\n", encoding="utf-8")
    log.write_text("before\n", encoding="utf-8")
    env = fixture_env(
        pane.fixture,
        temp_root=pane.fixture.new_temp_root(),
        extra_env={"PGAI_DASHBOARD_CADENCE_FORCE_STATE": f"file:{visibility}"},
    )
    follow = f'echo "$$" > {pid_file}; exec tail -n +1 -F {log}'
    with shown.open("wb") as out:
        # No check of its own comes within the test: each change of visibility is signaled, as the hook does it.
        loop = process_holder.start(
            [
                str(CADENCE_LOOP),
                "--interval",
                "600",
                "--hidden-multiplier",
                "2",
                "--stream",
                "--",
                "bash",
                "-c",
                follow,
            ],
            env=env,
            stdout=out,
        )
    wait_until(lambda: "before" in shown.read_text(), what="the line written before")
    stream = int(pid_file.read_text())

    _change_visibility(loop, visibility, "hidden", waits=600)
    wait_until(lambda: _process_state(stream) == "T", what="the stream stopping")
    with log.open("a", encoding="utf-8") as handle:
        handle.write("meanwhile\n")
    assert "meanwhile" not in shown.read_text()

    _change_visibility(loop, visibility, "active", waits=1200)
    wait_until(lambda: "meanwhile" in shown.read_text(), what="the line written while hidden")
