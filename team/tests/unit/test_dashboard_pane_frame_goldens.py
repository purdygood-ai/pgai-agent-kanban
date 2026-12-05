"""
test_dashboard_pane_frame_goldens.py
====================================
Every census pane that runs under a render loop prints, on the redraw
fixture, exactly what its checked-in goldens record: once run standalone
and once as the frame cadence-loop.sh writes for it. Panes are enumerated
from the census through window_census.py (cadence "stream" and "-" panes
have no render loop and no golden); a pane without a golden fails by name.

Both sides are compared after tests.fixtures.dashboard_redraw_harness's
mask_output: the fixture's own paths and every clock time, date, countdown
and elapsed figure are masked, so a golden recorded at one wall-clock time
matches a render at any other. The same file proves the harness itself:
the masking, the counting shims, the tick-driven loop runner and the
strace helper.

Panes whose census commands are identical (the board columns that appear in
both operator variants and the visibility window) are captured once per
run and compared with each pane's own golden. Each capture starts from a
cold temp root, so no board pane reads another's snapshot.

To re-record the goldens after a deliberate change to a pane's output, run
this file directly from team/:
``python3 tests/unit/test_dashboard_pane_frame_goldens.py --record``.
"""

from __future__ import annotations

import difflib
import pathlib
import sys
import tempfile
import time

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.lib.temp_root import resolve_temp_root  # noqa: E402
from tests.fixtures.dashboard_redraw_harness import (  # noqa: E402
    GOLDEN_DIR,
    Capture,
    LoopRun,
    RedrawFixture,
    RefreshPane,
    StraceRun,
    build_redraw_fixture,
    capture_loop_frame,
    capture_standalone,
    census_refresh_panes,
    golden_paths,
    mask_output,
    pane_command,
    run_cadence_loop,
    run_command,
    run_under_strace,
)

RECORD_COMMAND = "python3 tests/unit/test_dashboard_pane_frame_goldens.py --record"
PANES = census_refresh_panes()
#: The main window's header prints the wall-clock time on every render.
CLOCK_PANE_KEY = "00-main-p0"
#: A cheap pane the loop-runner checks drive for several ticks.
LOOP_PANE_KEY = "13-human-review-p0"


def _pane(key: str) -> RefreshPane:
    matches = [pane for pane in PANES if pane.key == key]
    assert matches, f"census has no refresh pane {key}; panes: {[pane.key for pane in PANES]}"
    return matches[0]


class PaneCaptures:
    """One standalone capture and one loop frame per distinct pane command."""

    def __init__(self, fixture: RedrawFixture) -> None:
        self.fixture = fixture
        self._standalone: dict[object, Capture] = {}
        self._loop: dict[object, LoopRun] = {}

    def standalone(self, pane: RefreshPane) -> Capture:
        key = pane_command(self.fixture, pane)
        if key not in self._standalone:
            self._standalone[key] = capture_standalone(self.fixture, pane)
        return self._standalone[key]

    def loop(self, pane: RefreshPane) -> LoopRun:
        key = (pane_command(self.fixture, pane), pane.interval)
        if key not in self._loop:
            self._loop[key] = capture_loop_frame(self.fixture, pane)
        return self._loop[key]


@pytest.fixture(scope="module")
def captures(tmp_path_factory: pytest.TempPathFactory) -> PaneCaptures:
    return PaneCaptures(build_redraw_fixture(tmp_path_factory.mktemp("pane-frames")))


def _golden_diff(pane: RefreshPane, kind: str, golden: pathlib.Path, actual: str, run: Capture) -> str:
    expected = golden.read_text(encoding="utf-8", errors="surrogateescape")
    diff = "".join(
        difflib.unified_diff(
            [repr(line) + "\n" for line in expected.splitlines(keepends=True)],
            [repr(line) + "\n" for line in actual.splitlines(keepends=True)],
            fromfile=str(golden.relative_to(_TEAM_DIR)),
            tofile=f"{pane.key} {kind} (masked, this tree)",
        )
    )
    return (
        f"pane {pane.key} ({pane.standalone_cmd}): {kind} differs from its golden.\n{diff}\n"
        f"If the change is deliberate, re-record from team/: {RECORD_COMMAND}\n{run.diagnostic()}"
    )


def _read_golden(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")


# ---------------------------------------------------------------------------
# Goldens
# ---------------------------------------------------------------------------


def test_every_refresh_pane_has_a_standalone_and_a_loop_golden() -> None:
    missing = [
        f"{pane.key} ({path.name})" for pane in PANES for path in golden_paths(pane) if not path.is_file()
    ]
    assert not missing, (
        f"census refresh panes with no golden under {GOLDEN_DIR.relative_to(_TEAM_DIR)}: {missing}; "
        f"record them from team/: {RECORD_COMMAND}"
    )


@pytest.mark.parametrize("pane", PANES, ids=[pane.key for pane in PANES])
def test_pane_standalone_output_matches_its_golden(pane: RefreshPane, captures: PaneCaptures) -> None:
    golden, _ = golden_paths(pane)
    assert golden.is_file(), f"pane {pane.key} has no standalone golden {golden.name}; record it: {RECORD_COMMAND}"
    run = captures.standalone(pane)
    assert run.returncode == 0, f"pane {pane.key} standalone render failed\n{run.diagnostic()}"
    actual = mask_output(run.stdout, captures.fixture)
    assert actual == _read_golden(golden), _golden_diff(pane, "standalone output", golden, actual, run)


@pytest.mark.parametrize("pane", PANES, ids=[pane.key for pane in PANES])
def test_pane_loop_frame_matches_its_golden(pane: RefreshPane, captures: PaneCaptures) -> None:
    _, golden = golden_paths(pane)
    assert golden.is_file(), f"pane {pane.key} has no loop-frame golden {golden.name}; record it: {RECORD_COMMAND}"
    run = captures.loop(pane)
    assert run.ticks == 0 and len(run.frames) == 1, (
        f"pane {pane.key}: expected the loop's arrival render alone, got {run.ticks} ticks and "
        f"{len(run.frames)} frames\n{run.diagnostic()}"
    )
    actual = mask_output(run.stdout, captures.fixture)
    assert actual == _read_golden(golden), _golden_diff(pane, "loop frame", golden, actual, run)


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


def test_masking_makes_two_captures_at_different_wall_clock_times_equal(captures: PaneCaptures) -> None:
    fixture = captures.fixture
    pane = _pane(CLOCK_PANE_KEY)
    first = capture_standalone(fixture, pane)
    # The second render starts in a later wall-clock second than the first
    # one ended in, so the clock it prints is a different one.
    after = int(time.time()) + 1
    while time.time() < after:
        time.sleep(0.05)
    second = capture_standalone(fixture, pane)
    assert first.returncode == 0 and second.returncode == 0, f"{first.diagnostic()}\n{second.diagnostic()}"
    assert first.stdout != second.stdout, (
        f"pane {pane.key} printed the same bytes in two different seconds; the check needs a pane "
        f"that prints the time\n{first.diagnostic()}"
    )
    assert mask_output(first.stdout, fixture) == mask_output(second.stdout, fixture), (
        "two captures differ after masking:\n"
        + "".join(
            difflib.unified_diff(
                mask_output(first.stdout, fixture).splitlines(keepends=True),
                mask_output(second.stdout, fixture).splitlines(keepends=True),
            )
        )
    )


def test_counting_shims_record_every_python3_and_git_start(captures: PaneCaptures) -> None:
    fixture = captures.fixture
    run = run_command(fixture, ["bash", "-c", "python3 -c pass; git --version >/dev/null; python3 -c 'print(1)'"])
    assert run.returncode == 0, run.diagnostic()
    assert fixture.read_starts("python3") == ["-c pass", "-c print(1)"], run.diagnostic()
    assert fixture.read_starts("git") == ["--version"], run.diagnostic()


def test_loop_runner_runs_the_requested_ticks_without_tmux(captures: PaneCaptures) -> None:
    fixture = captures.fixture
    pane = _pane(LOOP_PANE_KEY)
    command = pane_command(fixture, pane)
    per_render = len(capture_standalone(fixture, pane).starts["python3"])
    idle = run_cadence_loop(fixture, command, ticks=0)
    run = run_cadence_loop(fixture, command, ticks=3)

    assert run.ticks == 3 and len(run.frames) == 4, (
        f"expected 3 ticks and 4 renders, got {run.ticks} ticks and {len(run.frames)} frames\n{run.diagnostic()}"
    )
    assert run.prefix == fixture.sequences["clear"], run.diagnostic()
    masked = {mask_output(frame, fixture) for frame in run.frames}
    assert len(masked) == 1, f"the loop's frames differ on an unchanged board: {sorted(masked)}"
    # Counted starts grow by one render's worth per tick.
    assert len(run.starts["python3"]) - len(idle.starts["python3"]) == 3 * per_render, run.starts
    # Every tmux call reached the shim, which contacts no server: nothing
    # was created under the private TMUX_TMPDIR either.
    assert run.starts["tmux"], "the loop's pane-identity query did not reach the tmux shim"
    assert not any(fixture.tmux_tmpdir.iterdir()), list(fixture.tmux_tmpdir.iterdir())


def test_strace_helper_counts_the_processes_a_command_starts(captures: PaneCaptures) -> None:
    traced = run_under_strace(captures.fixture, ["bash", "-c", "/bin/true; /bin/true; :"])
    assert traced.capture.returncode == 0, traced.capture.diagnostic()
    assert traced.executed.count("/bin/true") == 2, traced.trace
    assert traced.processes_created == 2, traced.trace


#: A trace in which strace -f split a clone and an execve, the way it does
#: when another process's call lands in between, and one failed execve.
_SPLIT_TRACE = """\
100 execve("/usr/bin/bash", ["bash"], 0x7 /* 12 vars */) = 0
100 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7) = 101
101 execve("/bin/true", ["/bin/true"], 0x5 /* 15 vars */) = 0
100 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD <unfinished ...>
102 execve("/bin/true", ["/bin/true"], 0x5 /* 15 vars */ <unfinished ...>
100 <... clone resumed>, child_tidptr=0x7) = 102
102 <... execve resumed>)           = 0
103 execve("/bin/absent", ["/bin/absent"], 0x5 <unfinished ...>
103 <... execve resumed>)           = -1 ENOENT (No such file or directory)
"""


def test_strace_helper_counts_a_call_strace_split_where_its_result_is() -> None:
    traced = StraceRun(capture=Capture(stdout=b"", stderr=b"", returncode=0, starts={}), trace=_SPLIT_TRACE)
    assert traced.executed == ["/usr/bin/bash", "/bin/true", "/bin/true"], traced.executed
    assert traced.processes_created == 2, traced.processes_created


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def record() -> None:
    """Rewrite every pane's goldens from the current scripts; remove goldens
    no census pane names."""
    scratch_root = pathlib.Path(resolve_temp_root())
    scratch_root.mkdir(parents=True, exist_ok=True)
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pane-frame-goldens-", dir=scratch_root) as scratch:
        fixture = build_redraw_fixture(pathlib.Path(scratch))
        recorded = PaneCaptures(fixture)
        written = set()
        for pane in PANES:
            standalone_path, loop_path = golden_paths(pane)
            standalone, loop = recorded.standalone(pane), recorded.loop(pane)
            if standalone.returncode != 0 or len(loop.frames) != 1:
                raise SystemExit(
                    f"pane {pane.key}: render failed; nothing recorded for it\n"
                    f"{standalone.diagnostic()}\n{loop.diagnostic()}"
                )
            for path, run in ((standalone_path, standalone), (loop_path, loop)):
                path.write_bytes(mask_output(run.stdout, fixture).encode("utf-8", errors="surrogateescape"))
                written.add(path)
        for stale in sorted(set(GOLDEN_DIR.glob("*.txt")) - written):
            stale.unlink()
        print(f"recorded {len(written)} goldens for {len(PANES)} panes under {GOLDEN_DIR}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--record"]:
        print(f"usage: {RECORD_COMMAND}", file=sys.stderr)
        sys.exit(2)
    record()
