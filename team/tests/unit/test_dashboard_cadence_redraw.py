"""
test_dashboard_cadence_redraw.py
================================
The redraw classes of a render-loop pane (team/scripts/dashboard/lib/
cadence_redraw.sh, as dashboard_cadence_run_loop in lib/cadence.sh runs
them, behind ``cadence-loop.sh --redraw``):

- ``periodic`` renders on every visible tick; ``change`` renders a visible
  tick only when the pane's input sets (lib/pane_inputs.sh) changed since
  its last gather; ``change+slow`` also renders once
  PGAI_DASHBOARD_SLOW_REFRESH_SECONDS have passed since the last render.
  A tick with nothing to render writes nothing, and starts no python3 or
  git.
- Each kind of change -- a file touched, removed, added or moved in with an
  old time, in every set kind; a project registered; a dev tree that
  appears after the loop started, or that a project.cfg edit names instead
  and that then gets a tag (the real recent-tags pane, whose frame shows
  the tag); a tag created or
  deleted, loose and packed; a task README edited; a change in the gather
  stamp's own second; a change made while a render runs -- causes exactly
  one render.
- An idle tick creates at most 4 processes; window 0's three pane loops
  (header, progress, queues) create few enough that, with the status-bar
  loop's own bound of 5 (pinned in test_dashboard_status_bottom_loop.py),
  the main window's loops stay within 16 between them; and the terminal
  strings are resolved once per loop, not once per printed line (counted
  with ``strace -f``).
- A render paints what the line-by-line paint did: the arrival frame of a
  change pane matches the pane's periodic golden. A frame of ten thousand
  lines is painted the same way for well under two seconds of CPU.
- The safety nets: a change pane renders once more after
  PGAI_DASHBOARD_FULL_REPAINT_SECONDS, once on the activation signal and
  once on SIGWINCH. A render that exits 1 or prints nothing leaves the last
  good frame with a footer as its last line (exit status, time, debug log,
  no wider than the pane), leaves the gather stamp's modification time
  unchanged and renders again on the next tick, which removes the footer.
  A gather stamp deleted under a running loop causes one render.
- The off-switch: under redraw_on_change = false (kanban.cfg or
  PGAI_DASHBOARD_REDRAW_ON_CHANGE) every tick renders whatever --redraw
  says, each frame matches the pane's loop golden, and no gather stamp,
  set expansion or captured paint runs.

Everything runs on tests.fixtures.dashboard_redraw_harness's two-project
fixture with PGAI_DASHBOARD_CADENCE_FORCE_STATE=active and the harness's
tmux shim, so no test reaches a tmux server. Ticks are driven by the
harness's sleep shim, and each change is made by its tick hook at a known
tick, so every verdict is a count of renders, starts or processes, never a
timing. Most tests render with a stand-in renderer named after a census
renderer (its file name selects the declared sets); it records the tick
each render followed.
"""

from __future__ import annotations

import os
import pathlib
import re
import resource
import shlex
import subprocess
import sys
from collections.abc import Mapping

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from tests.fixtures.dashboard_redraw_harness import (  # noqa: E402
    CADENCE_LOOP,
    DRILL_PROJECT,
    PaneCommand,
    RedrawFixture,
    RefreshPane,
    build_redraw_fixture,
    census_refresh_panes,
    golden_paths,
    mask_output,
    pane_command,
    run_cadence_loop,
    run_under_strace,
)

PANES = {pane.key: pane for pane in census_refresh_panes()}
#: A board column: the requirement's census names it a change pane.
CHANGE_PANE_KEY = "02-visibility-p0"
#: The approvals pane: a change+slow pane, cheap to render.
CHANGE_SLOW_PANE_KEY = "13-human-review-p0"
#: The main header: change+slow, and it prints the wall-clock time.
CLOCK_PANE_KEY = "00-main-p0"
#: The recent-tags pane: a change pane whose renderer reads every
#: project's dev tree.
TAGS_PANE_KEY = "05-git-p1"

IDLE_TICKS = 10
#: The requirement's bound on the processes one idle tick may create.
IDLE_TICK_PROCESS_BUDGET = 4
#: Window 0's three pane refresh loops: create.sh's header, progress and
#: queues panes (show-multi.sh).
MAIN_WINDOW_LOOP_KEYS = ("00-main-p0", "00-main-p2", "00-main-p3")
#: The status-bar loop's bound on one idle tick. It runs session-wide, so
#: also while window 0 is viewed; test_dashboard_status_bottom_loop.py
#: measures it on a private tmux server, and this file counts it at its bound.
STATUS_BAR_IDLE_TICK_BUDGET = 5
#: The requirement's bound on what window 0's three pane loops and the
#: status-bar loop create between them on one idle tick.
MAIN_WINDOW_IDLE_TICK_BUDGET = 16
#: A file time far older than any gather stamp: "moved in with an old time".
OLD_EPOCH = 1500000000

# The stand-in renderer. It appends the number of ticks run so far to
# REDRAW_TEST_RENDER_LOG (0 for the arrival render), runs
# REDRAW_TEST_DURING_RENDER with that number when set, then prints
# REDRAW_TEST_LINES lines (default 1). The render after tick
# REDRAW_TEST_FAIL_TICK fails as REDRAW_TEST_FAIL_MODE says: "exit1" prints
# its lines and exits 1, "empty" prints nothing and exits 0.
_STAND_IN_RENDERER = """#!/bin/bash
n=0
if [[ -e "${PGAI_REDRAW_TICKS_FILE:-}" ]]; then
    mapfile -t _ticks < "$PGAI_REDRAW_TICKS_FILE"
    n=${#_ticks[@]}
fi
printf '%s\\n' "$n" >> "$REDRAW_TEST_RENDER_LOG"
if [[ -n "${REDRAW_TEST_DURING_RENDER:-}" ]]; then
    "$REDRAW_TEST_DURING_RENDER" "$n" >&2
fi
failing=0
[[ "$n" == "${REDRAW_TEST_FAIL_TICK:-none}" ]] && failing=1
[[ "$failing" == 1 && "${REDRAW_TEST_FAIL_MODE:-}" == empty ]] && exit 0
for (( i = 1; i <= ${REDRAW_TEST_LINES:-1}; i++ )); do
    printf 'line %s of the render after tick %s\\n' "$i" "$n"
done
[[ "$failing" == 1 ]] && { echo "stand-in renderer: failing on purpose" >&2; exit 1; }
exit 0
"""


@pytest.fixture(scope="module")
def pristine(tmp_path_factory: pytest.TempPathFactory) -> RedrawFixture:
    """A fixture no test changes: its panes still match their goldens."""
    return build_redraw_fixture(tmp_path_factory.mktemp("redraw-pristine"))


@pytest.fixture(scope="module")
def scratch(tmp_path_factory: pytest.TempPathFactory) -> RedrawFixture:
    """A fixture the change tests edit; each test edits paths of its own."""
    return build_redraw_fixture(tmp_path_factory.mktemp("redraw-scratch"))


def _write_executable(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _stand_in(fixture: RedrawFixture, renderer_name: str) -> PaneCommand:
    """The stand-in renderer under *renderer_name* (a census renderer's file
    name, which selects the declared sets it is watched by)."""
    script = _write_executable(fixture.base / "stand-in" / renderer_name, _STAND_IN_RENDERER)
    return PaneCommand(argv=(str(script), "--kanban-root", str(fixture.kanban_root)), env=())


def _hook(path: pathlib.Path, steps: Mapping[int, str]) -> pathlib.Path:
    """A tick hook running *steps[N]* (shell text) at tick N."""
    cases = "".join(f"    {tick})\n{body}\n        ;;\n" for tick, body in sorted(steps.items()))
    return _write_executable(path, f'#!/bin/bash\nset -euo pipefail\ncase "$1" in\n{cases}esac\n')


def _render_ticks(log: pathlib.Path) -> list[int]:
    """The tick each stand-in render followed, in order (0: the arrival)."""
    if not log.exists():
        return []
    return [int(line) for line in log.read_text(encoding="utf-8").split()]


def _run(
    fixture: RedrawFixture,
    command: PaneCommand,
    work: pathlib.Path,
    *,
    redraw: str,
    ticks: int,
    steps: Mapping[int, str] | None = None,
    tick_seconds: str = "0",
    extra_env: Mapping[str, str] | None = None,
    temp_root: pathlib.Path | None = None,
) -> tuple[list[int], object]:
    """Run the loop over *command* under *redraw*; returns the ticks each
    render followed and the LoopRun."""
    work.mkdir(parents=True, exist_ok=True)
    log = work / "renders.log"
    log.unlink(missing_ok=True)
    hook = _hook(work / "tick-hook.sh", steps) if steps else None
    run = run_cadence_loop(
        fixture,
        command,
        ticks=ticks,
        tick_seconds=tick_seconds,
        tick_hook=hook,
        loop_args=("--redraw", redraw),
        extra_env={"REDRAW_TEST_RENDER_LOG": str(log), **dict(extra_env or {})},
        temp_root=temp_root,
    )
    return _render_ticks(log), run


def _move_in(destination: pathlib.Path, outside: pathlib.Path, content: str = "moved in\n") -> str:
    """Shell text: write a file outside every set, date it OLD_EPOCH, and
    move it to *destination*."""
    staged = outside / f"staged-{destination.name}"
    return (
        f"        mkdir -p {shlex.quote(str(outside))}\n"
        f"        printf %s {shlex.quote(content)} > {shlex.quote(str(staged))}\n"
        f"        touch -d @{OLD_EPOCH} {shlex.quote(str(staged))}\n"
        f"        mv {shlex.quote(str(staged))} {shlex.quote(str(destination))}"
    )


def _q(path: pathlib.Path) -> str:
    return shlex.quote(str(path))


def _git(dev_tree: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(dev_tree), *args], capture_output=True, text=True, check=True, timeout=30
    ).stdout.strip()


def _first_task_dir(fixture: RedrawFixture) -> pathlib.Path:
    tasks = sorted(path.parent for path in (fixture.kanban_root / "projects" / DRILL_PROJECT / "tasks").glob("*/status.md"))
    assert tasks, f"the redraw fixture's {DRILL_PROJECT} has no task folder with a status.md"
    return tasks[0]


# ---------------------------------------------------------------------------
# Idle ticks: one render, no python3 or git after it
# ---------------------------------------------------------------------------


def _pane(key: str) -> RefreshPane:
    assert key in PANES, f"census has no refresh pane {key}; panes: {sorted(PANES)}"
    return PANES[key]


@pytest.mark.parametrize(
    ("pane_key", "redraw"),
    [(CHANGE_PANE_KEY, "change"), (CHANGE_SLOW_PANE_KEY, "change+slow"), (TAGS_PANE_KEY, "change")],
    ids=["change", "change+slow", "change-dev-trees"],
)
def test_idle_ticks_render_once_and_start_no_python3_or_git_after_it(
    pristine: RedrawFixture, pane_key: str, redraw: str
) -> None:
    pane = _pane(pane_key)
    command = pane_command(pristine, pane)
    arrival = run_cadence_loop(pristine, command, ticks=0, interval=pane.interval, loop_args=("--redraw", redraw))
    idle = run_cadence_loop(
        pristine, command, ticks=IDLE_TICKS, interval=pane.interval, loop_args=("--redraw", redraw)
    )
    assert idle.ticks == IDLE_TICKS and len(idle.frames) == 1, (
        f"pane {pane.key} under --redraw {redraw}: expected {IDLE_TICKS} ticks and the arrival render alone, "
        f"got {idle.ticks} ticks and {len(idle.frames)} frames\n{idle.diagnostic()}\n{idle.debug_logs}"
    )
    # Each run has its own temp root, so the two compare by count: what
    # the 10-tick run started is what the arrival alone starts.
    for program in ("python3", "git"):
        assert len(idle.starts[program]) == len(arrival.starts[program]), (
            f"pane {pane.key} under --redraw {redraw}: {program} started {len(idle.starts[program])} times over "
            f"{IDLE_TICKS} idle ticks, {len(arrival.starts[program])} for the arrival render alone; "
            f"starts: {idle.starts[program]}"
        )
    # The arrival frame is the frame the periodic loop paints.
    _, golden = golden_paths(pane)
    assert mask_output(idle.stdout, pristine) == golden.read_text(encoding="utf-8", errors="surrogateescape"), (
        f"pane {pane.key} under --redraw {redraw}: the arrival frame differs from its loop golden {golden.name}"
    )


def test_periodic_pane_renders_on_every_tick(pristine: RedrawFixture) -> None:
    pane = _pane(CHANGE_SLOW_PANE_KEY)
    run = run_cadence_loop(
        pristine, pane_command(pristine, pane), ticks=IDLE_TICKS, interval=pane.interval, loop_args=("--redraw", "periodic")
    )
    assert run.ticks == IDLE_TICKS and len(run.frames) == IDLE_TICKS + 1, (
        f"expected {IDLE_TICKS} ticks and {IDLE_TICKS + 1} renders, got {run.ticks} and {len(run.frames)}"
        f"\n{run.diagnostic()}"
    )


# ---------------------------------------------------------------------------
# Each change causes exactly one render
# ---------------------------------------------------------------------------


def _set_kind_steps(fixture: RedrawFixture, kind: str) -> tuple[str, dict[int, str]]:
    """For one declared set kind: the census renderer whose sets include it,
    and the hook steps (1: add, 3: touch, 5: remove, 7: move in with an old
    time; Work also 9: a task README edited). Prepares what the steps need."""
    k = fixture.kanban_root
    p = k / "projects" / DRILL_PROJECT
    outside = fixture.base / "outside" / kind
    if kind == "Control":
        (k / "provider-pause").mkdir(exist_ok=True)
        folder = k / "provider-pause"
        return "next-cron-firings.sh", {
            1: f"        : > {_q(folder / 'added')}",
            3: f"        touch {_q(k / 'kanban.cfg')}",
            5: f"        rm {_q(folder / 'added')}",
            7: _move_in(folder / "moved", outside),
        }
    if kind == "Work":
        task = _first_task_dir(fixture)
        readme = task / "README.md"
        if not readme.exists():
            readme.write_text("# Task\n", encoding="utf-8")
        return "column-render.sh", {
            1: f"        : > {_q(p / 'requirements' / 'added.md')}",
            3: f"        touch {_q(task / 'status.md')}",
            5: f"        rm {_q(p / 'requirements' / 'added.md')}",
            7: _move_in(p / "bugs" / "moved.md", outside),
            9: f"        printf 'edited\\n' >> {_q(readme)}",
        }
    if kind == "Attention":
        (p / "rejected").mkdir(exist_ok=True)
        (p / "auto-resolutions.md").touch()
        return "auto-resolutions.sh", {
            1: f"        : > {_q(p / 'rejected' / 'added')}",
            3: f"        touch {_q(p / 'auto-resolutions.md')}",
            5: f"        rm {_q(p / 'rejected' / 'added')}",
            7: _move_in(p / "rejected" / "moved", outside),
        }
    if kind == "Tags":
        dev = fixture.dev_trees[DRILL_PROJECT]
        head = _git(dev, "rev-parse", "HEAD")
        return "git-recent-tags.sh", {
            1: f"        git -C {_q(dev)} tag loose-added",
            3: f"        touch {_q(dev / '.git' / 'HEAD')}",
            5: f"        git -C {_q(dev)} tag -d loose-added",
            7: _move_in(dev / ".git" / "refs" / "tags" / "loose-moved", outside, f"{head}\n"),
        }
    if kind == "Graph":
        (p / "codegraph" / "roots").mkdir(parents=True, exist_ok=True)
        return "metadata.sh", {
            1: f"        : > {_q(p / 'codegraph' / 'health.json')}",
            3: f"        touch {_q(p / 'codegraph' / 'health.json')}",
            5: f"        rm {_q(p / 'codegraph' / 'health.json')}",
            7: _move_in(p / "codegraph" / "roots" / "index.tsv", outside),
        }
    if kind == "Logs":
        folder = p / "logs" / "training"
        folder.mkdir(parents=True, exist_ok=True)
        return "training-logs.sh", {
            1: f"        : > {_q(folder / 'added.log')}",
            3: f"        touch {_q(folder / 'added.log')}",
            5: f"        rm {_q(folder / 'added.log')}",
            7: _move_in(folder / "moved.log", outside),
        }
    if kind == "Metrics":
        folder = p / "metrics" / "rc"
        folder.mkdir(parents=True, exist_ok=True)
        return "agent-metrics.sh", {
            1: f"        : > {_q(folder / 'added.json')}",
            3: f"        touch {_q(folder / 'added.json')}",
            5: f"        rm {_q(folder / 'added.json')}",
            7: _move_in(folder / "moved.json", outside),
        }
    raise AssertionError(f"no steps for set kind {kind}")


@pytest.mark.parametrize("kind", ["Control", "Work", "Attention", "Tags", "Graph", "Logs", "Metrics"])
def test_each_change_to_a_set_kind_causes_exactly_one_render(
    scratch: RedrawFixture, tmp_path: pathlib.Path, kind: str
) -> None:
    renderer, steps = _set_kind_steps(scratch, kind)
    ticks = max(steps) + 1
    renders, run = _run(scratch, _stand_in(scratch, renderer), tmp_path, redraw="change", ticks=ticks, steps=steps)
    assert renders == [0, *sorted(steps)], (
        f"set kind {kind} ({renderer}): expected the arrival render and one render after each changing tick "
        f"{sorted(steps)}, got renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"
    )


def test_registering_a_project_renders_once_and_its_sets_are_watched(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    k = scratch.kanban_root
    project = k / "projects" / "project-c"
    steps = {
        1: (
            f"        mkdir -p {_q(project)}\n"
            f"        printf '[project]\\nproject_name = project-c\\n' > {_q(project / 'project.cfg')}\n"
            f"        printf '\\n[project:project-c]\\npriority=3\\nenabled=true\\n' >> {_q(k / 'projects.cfg')}"
        ),
        # A member of the new project only: seen because the sets were
        # expanded again when projects.cfg changed.
        3: f"        : > {_q(project / 'HALT')}",
    }
    renders, run = _run(scratch, _stand_in(scratch, "column-render.sh"), tmp_path, redraw="change", ticks=5, steps=steps)
    assert renders == [0, 1, 3], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


#: The fixture project whose dev tree the two tests below move or retarget.
RETARGETED_PROJECT = "project-b"


def _frames_text(run: object) -> list[str]:
    return [frame.decode(errors="replace") for frame in run.frames]


def test_a_project_cfg_naming_another_dev_tree_renders_once_and_the_new_trees_tags_are_watched(
    tmp_path: pathlib.Path,
) -> None:
    fixture = build_redraw_fixture(tmp_path / "fixture")
    old_tree = fixture.dev_trees[RETARGETED_PROJECT]
    clone = fixture.base / "dev" / f"{RETARGETED_PROJECT}-clone"
    subprocess.run(["git", "clone", "-q", str(old_tree), str(clone)], check=True, capture_output=True, timeout=60)
    cfg = fixture.kanban_root / "projects" / RETARGETED_PROJECT / "project.cfg"
    staged = fixture.base / "outside" / "project.cfg"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(
        cfg.read_text(encoding="utf-8").replace(f"dev_tree_path = {old_tree}", f"dev_tree_path = {clone}"),
        encoding="utf-8",
    )
    assert str(clone) in staged.read_text(encoding="utf-8"), f"no dev_tree_path line to retarget in {cfg}"
    tag = "tag-in-the-new-tree"
    hook = _hook(
        tmp_path / "tick-hook.sh",
        {1: f"        cp {_q(staged)} {_q(cfg)}", 3: f"        git -C {_q(clone)} tag {tag}"},
    )
    pane = _pane(TAGS_PANE_KEY)
    run = run_cadence_loop(
        fixture, pane_command(fixture, pane), ticks=5, interval=pane.interval, tick_hook=hook,
        loop_args=("--redraw", "change"),
    )
    frames = _frames_text(run)
    # The arrival, the project.cfg edit (a Control member), and the tag.
    assert run.ticks == 5 and len(frames) == 3, (
        f"expected 5 ticks and 3 renders (arrival, tick 1, tick 3), got {run.ticks} ticks and {len(frames)} "
        f"renders\n{run.diagnostic()}\n{run.debug_logs}"
    )
    assert tag not in frames[1] and tag in frames[2], (
        f"the render after tick 3 should show the tag {tag} created in the new dev tree {clone}; frames: {frames}"
    )


@pytest.mark.parametrize("arrival", ["moved back with its old times", "copied in new"])
def test_a_dev_tree_that_appears_after_the_loop_started_renders_once(tmp_path: pathlib.Path, arrival: str) -> None:
    fixture = build_redraw_fixture(tmp_path / "fixture")
    tree = fixture.dev_trees[RETARGETED_PROJECT]
    away = fixture.base / "outside" / RETARGETED_PROJECT
    away.parent.mkdir(parents=True, exist_ok=True)
    tree.rename(away)
    bring_back = f"        mv {_q(away)} {_q(tree)}" if arrival.startswith("moved") else f"        cp -R {_q(away)} {_q(tree)}"
    hook = _hook(tmp_path / "tick-hook.sh", {2: bring_back})
    pane = _pane(TAGS_PANE_KEY)
    run = run_cadence_loop(
        fixture, pane_command(fixture, pane), ticks=5, interval=pane.interval, tick_hook=hook,
        loop_args=("--redraw", "change"),
    )
    frames = _frames_text(run)
    missing = f"git tree not available: {tree}"
    assert run.ticks == 5 and len(frames) == 2, (
        f"dev tree {arrival}: expected 5 ticks and 2 renders (arrival, tick 2), got {run.ticks} ticks and "
        f"{len(frames)} renders\n{run.diagnostic()}\n{run.debug_logs}"
    )
    assert missing in frames[0] and missing not in frames[1], (
        f"dev tree {arrival}: the arrival should read '{missing}' and the render after tick 2 should not; "
        f"frames: {frames}"
    )


def test_a_packed_tag_deleted_or_created_renders_once(scratch: RedrawFixture, tmp_path: pathlib.Path) -> None:
    dev = scratch.dev_trees[DRILL_PROJECT]
    _git(dev, "tag", "packed-old")
    _git(dev, "pack-refs", "--all")
    assert not (dev / ".git" / "refs" / "tags" / "packed-old").exists(), "pack-refs left the tag loose"
    steps = {
        1: f"        git -C {_q(dev)} tag -d packed-old",
        3: f"        git -C {_q(dev)} tag packed-new\n        git -C {_q(dev)} pack-refs --all",
    }
    renders, run = _run(
        scratch, _stand_in(scratch, "git-recent-tags.sh"), tmp_path, redraw="change", ticks=5, steps=steps
    )
    assert renders == [0, 1, 3], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


def test_a_change_in_the_gather_stamps_own_time_renders_once(scratch: RedrawFixture, tmp_path: pathlib.Path) -> None:
    # The member gets the stamp's exact modification time: equal counts
    # as changed.
    status = _first_task_dir(scratch) / "status.md"
    steps = {1: f'        touch -r "$PGAI_DASHBOARD_GATHER_STAMP" {_q(status)}'}
    renders, run = _run(scratch, _stand_in(scratch, "column-render.sh"), tmp_path, redraw="change", ticks=4, steps=steps)
    assert renders == [0, 1], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


def test_a_change_made_while_a_render_runs_renders_once_more(scratch: RedrawFixture, tmp_path: pathlib.Path) -> None:
    # The arrival render edits a watched file while it runs: the gather
    # stamp was set before it started, so the edit is newer and the next
    # tick renders; nothing changes during that render, so no third one.
    status = _first_task_dir(scratch) / "status.md"
    during = _write_executable(
        tmp_path / "during-render.sh",
        f'#!/bin/bash\n[[ "$1" == "0" ]] || exit 0\nprintf "edited mid-render\\n" >> {_q(status)}\n',
    )
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=4,
        extra_env={"REDRAW_TEST_DURING_RENDER": str(during)},
    )
    assert renders == [0, 1], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


# ---------------------------------------------------------------------------
# The slow tick
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("redraw", "slow_seconds", "expected"),
    [
        # Each tick lasts a second, so the one-second slow tick is due on
        # every one of them: a change+slow pane renders each time.
        ("change+slow", "1", [0, 1, 2, 3]),
        # A change pane never renders on a slow tick.
        ("change", "1", [0]),
        # A slow tick that is not due yet renders nothing.
        ("change+slow", "3600", [0]),
    ],
    ids=["change+slow-due", "change-ignores-slow", "change+slow-not-due"],
)
def test_slow_tick_renders_only_a_change_slow_pane_and_only_when_due(
    scratch: RedrawFixture, tmp_path: pathlib.Path, redraw: str, slow_seconds: str, expected: list[int]
) -> None:
    renders, run = _run(
        scratch,
        _stand_in(scratch, "human-review.sh"),
        tmp_path,
        redraw=redraw,
        ticks=3,
        tick_seconds="1",
        extra_env={"PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": slow_seconds},
    )
    assert renders == expected, f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


def test_a_slow_tick_render_prints_the_time_of_that_render(pristine: RedrawFixture) -> None:
    pane = _pane(CLOCK_PANE_KEY)
    run = run_cadence_loop(
        pristine,
        pane_command(pristine, pane),
        ticks=2,
        tick_seconds="1",
        interval=pane.interval,
        loop_args=("--redraw", "change+slow"),
        extra_env={"PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": "1"},
    )
    assert len(run.frames) == 3, f"expected 3 renders, got {len(run.frames)}\n{run.diagnostic()}"
    assert len(set(run.frames)) == 3, "two slow-tick renders printed the same time text"
    masked = {mask_output(frame, pristine) for frame in run.frames}
    assert len(masked) == 1, f"slow-tick renders differ in more than their time text: {sorted(masked)}"


# ---------------------------------------------------------------------------
# Process counts (strace -f)
# ---------------------------------------------------------------------------


def _traced_loop(
    fixture: RedrawFixture,
    command: PaneCommand,
    work: pathlib.Path,
    *,
    redraw: str,
    ticks: int,
    lines: int,
    extra_env: Mapping[str, str] | None = None,
) -> object:
    work.mkdir(parents=True, exist_ok=True)
    pidfile, ticks_file = work / "loop.pid", work / "loop.ticks"
    for path in (pidfile, ticks_file, pathlib.Path(f"{ticks_file}.stopped")):
        path.unlink(missing_ok=True)
    argv = [
        "bash",
        "-c",
        'printf "%s\\n" "$$" > "$0"; exec "$@"',
        str(pidfile),
        str(CADENCE_LOOP),
        "--interval",
        "5",
        "--jitter-bound",
        "0",
        "--redraw",
        redraw,
        "--",
        *command.argv,
    ]
    traced = run_under_strace(
        fixture,
        argv,
        extra_env={
            "PGAI_DASHBOARD_CADENCE_FORCE_STATE": "active",
            "PGAI_REDRAW_LOOP_PIDFILE": str(pidfile),
            "PGAI_REDRAW_TICKS_FILE": str(ticks_file),
            "PGAI_REDRAW_TICK_LIMIT": str(ticks),
            "PGAI_REDRAW_TICK_SECONDS": "0",
            "REDRAW_TEST_RENDER_LOG": str(work / "renders.log"),
            "REDRAW_TEST_LINES": str(lines),
            **dict(extra_env or {}),
        },
    )
    ran = len(ticks_file.read_text(encoding="utf-8").splitlines()) if ticks_file.exists() else 0
    assert ran == ticks, f"the traced loop ran {ran} ticks, not {ticks}\n{traced.capture.diagnostic()}"
    return traced


def _tput_starts(traced: object) -> int:
    return sum(1 for program in traced.executed if os.path.basename(program) == "tput")


@pytest.mark.parametrize(("renderer", "redraw"), [("column-render.sh", "change"), ("human-review.sh", "change+slow")])
def test_an_idle_tick_creates_at_most_four_processes(
    scratch: RedrawFixture, tmp_path: pathlib.Path, renderer: str, redraw: str
) -> None:
    command = _stand_in(scratch, renderer)
    arrival = _traced_loop(scratch, command, tmp_path / "arrival", redraw=redraw, ticks=0, lines=20)
    idle = _traced_loop(scratch, command, tmp_path / "idle", redraw=redraw, ticks=IDLE_TICKS, lines=20)
    assert _render_ticks(tmp_path / "idle" / "renders.log") == [0], "an idle tick rendered"
    per_tick = (idle.processes_created - arrival.processes_created) / IDLE_TICKS
    assert per_tick <= IDLE_TICK_PROCESS_BUDGET, (
        f"--redraw {redraw}: {idle.processes_created} processes over {IDLE_TICKS} idle ticks against "
        f"{arrival.processes_created} for the arrival alone: {per_tick:.1f} per idle tick, over the budget of "
        f"{IDLE_TICK_PROCESS_BUDGET}"
    )


def test_the_main_windows_loops_create_at_most_sixteen_processes_on_an_idle_tick(
    pristine: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    per_tick = {}
    for key in MAIN_WINDOW_LOOP_KEYS:
        command = pane_command(pristine, _pane(key))
        # Each traced run has a cold temp root, so both arrivals build alike.
        arrival = _traced_loop(pristine, command, tmp_path / key / "arrival", redraw="change+slow", ticks=0, lines=1)
        idle = _traced_loop(
            pristine, command, tmp_path / key / "idle", redraw="change+slow", ticks=IDLE_TICKS, lines=1
        )
        per_tick[key] = (idle.processes_created - arrival.processes_created) / IDLE_TICKS
    total = sum(per_tick.values()) + STATUS_BAR_IDLE_TICK_BUDGET
    assert total <= MAIN_WINDOW_IDLE_TICK_BUDGET, (
        f"window 0's pane loops and the status-bar loop (counted at its bound of {STATUS_BAR_IDLE_TICK_BUDGET}) "
        f"create {total:.1f} processes per idle tick between them, over the budget of "
        f"{MAIN_WINDOW_IDLE_TICK_BUDGET}: {per_tick}"
    )


def test_terminal_strings_are_resolved_once_per_loop_not_per_printed_line(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    command = _stand_in(scratch, "git-status.sh")
    traced = _traced_loop(scratch, command, tmp_path, redraw="periodic", ticks=3, lines=30)
    assert _render_ticks(tmp_path / "renders.log") == [0, 1, 2, 3], traced.capture.diagnostic()
    # cursor-home, clear-line and clear-below: three tput starts for four
    # renders of thirty lines each.
    assert _tput_starts(traced) == 3, [program for program in traced.executed if program.endswith("tput")]


# ---------------------------------------------------------------------------
# Painting, the gather stamp, and flags
# ---------------------------------------------------------------------------


def test_a_render_paints_each_line_with_clear_line_and_drops_an_unterminated_last_line(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    renderer = _write_executable(tmp_path / "renderer" / "git-status.sh", "#!/bin/bash\nprintf 'a\\\\b\\n  c \\n\\n\\nlast'\n")
    run = run_cadence_loop(scratch, PaneCommand(argv=(str(renderer),), env=()), ticks=0)
    seq = scratch.sequences
    expected = seq["home"] + b"".join(line + seq["el"] + b"\n" for line in (b"a\\b", b"  c ", b"", b"")) + seq["ed"]
    assert run.frames == (expected,), f"{run.frames!r} != {(expected,)!r}"


# A frame of this many lines, each _LARGE_FRAME_WIDTH wide, is the size of
# the event band's on a host whose cron logs hold a busy day (about 850 KB).
_LARGE_FRAME_LINES = 10_000
_LARGE_FRAME_WIDTH = 84

# The CPU a loop may spend starting, rendering and painting that frame once:
# painting it by one substitution over the whole frame took about eight
# seconds; split into lines it takes a small part of one.
_LARGE_FRAME_CPU_BUDGET_SECONDS = 2.0


def test_painting_a_frame_of_ten_thousand_lines_costs_well_under_its_interval(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    """A renderer that prints thousands of lines is painted byte for byte as
    the line-by-line paint did, and the loop's whole run -- start, render
    and paint, read from getrusage -- stays under
    _LARGE_FRAME_CPU_BUDGET_SECONDS: the paint's cost follows the frame's
    size, not its square."""
    renderer = _write_executable(
        tmp_path / "renderer" / "event-band.sh",
        "#!/bin/bash\n"
        f"for ((i = 0; i < {_LARGE_FRAME_LINES}; i++)); do "
        f"printf '%0{_LARGE_FRAME_WIDTH}d\\n' \"$i\"; done\n",
    )
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    run = run_cadence_loop(scratch, PaneCommand(argv=(str(renderer),), env=()), ticks=0)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)

    seq = scratch.sequences
    lines = (b"%0*d" % (_LARGE_FRAME_WIDTH, i) for i in range(_LARGE_FRAME_LINES))
    expected = seq["home"] + b"".join(line + seq["el"] + b"\n" for line in lines) + seq["ed"]
    assert run.frames == (expected,), "the large frame was not painted line by line with clear-line"
    assert cpu < _LARGE_FRAME_CPU_BUDGET_SECONDS, (
        f"one render of a {_LARGE_FRAME_LINES}-line frame cost the loop {cpu:.2f}s of CPU "
        f"(budget {_LARGE_FRAME_CPU_BUDGET_SECONDS:g}s)"
    )


@pytest.mark.parametrize("redraw", ["periodic", "change"])
def test_renderer_sees_its_gather_stamp_and_the_loop_removes_it_on_exit(
    scratch: RedrawFixture, tmp_path: pathlib.Path, redraw: str
) -> None:
    seen = tmp_path / "seen"
    renderer = _write_executable(
        tmp_path / "renderer" / "column-render.sh",
        f'#!/bin/bash\n{{ printf "%s\\n" "${{PGAI_DASHBOARD_GATHER_STAMP:-}}"; cat "$PGAI_DASHBOARD_GATHER_STAMP"; }}'
        f" >> {_q(seen)}\necho frame\n",
    )
    temp_root = scratch.new_temp_root()
    run = run_cadence_loop(
        scratch,
        PaneCommand(argv=(str(renderer),), env=()),
        ticks=1,
        loop_args=("--redraw", redraw),
        temp_root=temp_root,
    )
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert lines, f"the renderer did not run\n{run.diagnostic()}"
    stamp = pathlib.Path(lines[0])
    assert stamp.parent == scratch.state_dir / "loops" and stamp.name.endswith(".gather"), lines
    assert lines[1].isdigit(), f"the gather stamp holds {lines[1]!r}, not the epoch second of its gather"
    assert not stamp.exists() and not pathlib.Path(f"{stamp}.expanded").exists(), (
        f"the loop left its gather stamp behind: {sorted(stamp.parent.iterdir())}"
    )


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--redraw", "sometimes"], "not a redraw class"),
        (["--stream", "--redraw", "change"], "needs a render loop"),
    ],
    ids=["unknown-class", "stream-with-change"],
)
def test_cadence_loop_refuses_a_redraw_class_it_cannot_run(
    tmp_path: pathlib.Path, args: list[str], message: str
) -> None:
    env = {
        **os.environ,
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        "PGAI_DASHBOARD_CADENCE_FORCE_STATE": "active",
    }
    result = subprocess.run(
        ["bash", str(CADENCE_LOOP), "--interval", "5", *args, "--", "true"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 1 and message in result.stderr, (result.returncode, result.stderr)


# ---------------------------------------------------------------------------
# Safety nets: full repaint, activation, resize, failed renders
# ---------------------------------------------------------------------------

#: The pane label the loop resolves outside tmux (the harness's tmux shim
#: answers nothing), and so its debug log's name.
UNKNOWN_PANE_LOG = "unknown-pane.log"
#: A clock time as the footer prints it.
FOOTER_TIME = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")


def test_a_change_pane_renders_once_more_after_the_full_repaint(scratch: RedrawFixture, tmp_path: pathlib.Path) -> None:
    # Nothing changes. Ticks 1 and 3-4 take no time; tick 2 waits out the
    # whole full repaint first, so only the render after it is due.
    full_repaint = 3
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=4,
        steps={2: f"        sleep {full_repaint}"},
        extra_env={"PGAI_DASHBOARD_FULL_REPAINT_SECONDS": str(full_repaint)},
    )
    assert renders == [0, 2], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


@pytest.mark.parametrize("signal_name", ["USR2", "WINCH"], ids=["activation", "resize"])
def test_the_activation_signal_and_a_resize_each_cause_exactly_one_render(
    scratch: RedrawFixture, tmp_path: pathlib.Path, signal_name: str
) -> None:
    # USR2 is PGAI_DASHBOARD_LOOP_SIGNAL, what the activation hook sends a
    # registered loop. The hook signals the loop at tick 2; nothing changes.
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=5,
        steps={2: f'        kill -{signal_name} "$(cat "$PGAI_REDRAW_LOOP_PIDFILE")"'},
    )
    assert renders == [0, 2], f"SIG{signal_name}: renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


def _frame_lines(frame: bytes, fixture: RedrawFixture) -> list[bytes]:
    """The painted lines of one frame, without their clear-line sequence."""
    seq = fixture.sequences
    assert frame.startswith(seq["home"]) and frame.endswith(seq["ed"]), frame
    body = frame[len(seq["home"]) : -len(seq["ed"])]
    assert body.endswith(seq["el"] + b"\n"), frame
    return [line.removesuffix(seq["el"]) for line in body.split(b"\n")[:-1]]


@pytest.mark.parametrize(
    ("mode", "what"),
    [("exit1", "render failed (exit 1)"), ("empty", "render printed nothing (exit 0)")],
    ids=["exit-1", "prints-nothing"],
)
def test_a_failed_render_shows_the_last_good_frame_with_a_footer_and_keeps_the_gather_stamp(
    scratch: RedrawFixture, tmp_path: pathlib.Path, mode: str, what: str
) -> None:
    # Nothing changes. Tick 2 sends the activation signal, so the render
    # after it runs -- and fails; only the retry can make tick 3 render.
    # Each hook step records the gather stamp's time first.
    times = tmp_path / "stamp-times"
    record = f'        stat -c %y "$PGAI_DASHBOARD_GATHER_STAMP" >> {_q(times)}'
    temp_root = scratch.new_temp_root()
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=5,
        steps={2: f'{record}\n        kill -USR2 "$(cat "$PGAI_REDRAW_LOOP_PIDFILE")"', 3: record},
        extra_env={
            "REDRAW_TEST_LINES": "3",
            "REDRAW_TEST_FAIL_TICK": "2",
            "REDRAW_TEST_FAIL_MODE": mode,
            "COLUMNS": "400",
        },
        temp_root=temp_root,
    )
    context = f"\n{run.diagnostic()}\n{run.debug_logs}"
    # The failed render is retried on the very next tick, and only then.
    assert renders == [0, 2, 3], f"renders after ticks {renders}{context}"
    before, after = times.read_text(encoding="utf-8").splitlines()
    assert before == after, f"the failed render moved the gather stamp from {before} to {after}{context}"

    good, failed, retried = (_frame_lines(frame, scratch) for frame in run.frames)
    assert failed[:-1] == good[:-1] and len(failed) == len(good), (
        f"the failed render did not keep the last good frame with only its last line replaced:\n"
        f"good   {good}\nfailed {failed}{context}"
    )
    footer = failed[-1].decode()
    debug_log = scratch.state_dir / "logs" / UNKNOWN_PANE_LOG
    assert footer.startswith(what) and FOOTER_TIME.search(footer) and str(debug_log) in footer, (
        f"footer {footer!r} does not name {what!r}, a time and the debug log {debug_log}{context}"
    )
    assert retried == [f"line {i} of the render after tick 3".encode() for i in (1, 2, 3)], (
        f"the next good render did not paint over the footer: {retried}{context}"
    )
    assert what in run.debug_logs.get(UNKNOWN_PANE_LOG, ""), f"the failure was not narrated to the debug log{context}"


def test_the_failure_footer_is_no_wider_than_the_pane(scratch: RedrawFixture, tmp_path: pathlib.Path) -> None:
    columns = 24
    renders, run = _run(
        scratch,
        _stand_in(scratch, "git-status.sh"),
        tmp_path,
        redraw="periodic",
        ticks=1,
        extra_env={
            "REDRAW_TEST_LINES": "2",
            "REDRAW_TEST_FAIL_TICK": "1",
            "REDRAW_TEST_FAIL_MODE": "exit1",
            "COLUMNS": str(columns),
        },
    )
    assert renders == [0, 1] and len(run.frames) == 2, f"renders after ticks {renders}\n{run.diagnostic()}"
    footer = _frame_lines(run.frames[1], scratch)[-1].decode()
    assert footer.startswith("render failed (exit 1)") and len(footer) == columns, (
        f"footer {footer!r} is {len(footer)} columns wide in a {columns}-column pane"
    )


def test_deleting_the_gather_stamp_under_a_running_loop_causes_exactly_one_render(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=5,
        steps={2: '        rm -f "$PGAI_DASHBOARD_GATHER_STAMP"'},
    )
    assert renders == [0, 2], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


# ---------------------------------------------------------------------------
# The off-switch: redraw_on_change = false
# ---------------------------------------------------------------------------

OFF_SWITCH_TICKS = 2


def _assert_every_tick_matches_the_golden(fixture: RedrawFixture, pane: RefreshPane, run: object) -> None:
    _, golden = golden_paths(pane)
    expected = golden.read_text(encoding="utf-8", errors="surrogateescape")
    assert run.ticks == OFF_SWITCH_TICKS and len(run.frames) == OFF_SWITCH_TICKS + 1, (
        f"pane {pane.key}: expected a render on each of {OFF_SWITCH_TICKS} ticks and the arrival, got "
        f"{run.ticks} ticks and {len(run.frames)} frames\n{run.diagnostic()}\n{run.debug_logs}"
    )
    for index, frame in enumerate(run.frames):
        assert mask_output(run.prefix + frame, fixture) == expected, (
            f"pane {pane.key}: frame {index} under redraw_on_change = false differs from its loop golden {golden.name}"
        )


@pytest.mark.parametrize(
    ("pane_key", "redraw"),
    [(CHANGE_PANE_KEY, "change"), (CHANGE_SLOW_PANE_KEY, "change+slow"), (CLOCK_PANE_KEY, "change+slow")],
)
def test_the_environment_off_switch_renders_every_tick_and_matches_the_goldens(
    pristine: RedrawFixture, pane_key: str, redraw: str
) -> None:
    pane = _pane(pane_key)
    run = run_cadence_loop(
        pristine,
        pane_command(pristine, pane),
        ticks=OFF_SWITCH_TICKS,
        interval=pane.interval,
        loop_args=("--redraw", redraw),
        extra_env={"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "false"},
    )
    _assert_every_tick_matches_the_golden(pristine, pane, run)


@pytest.fixture(scope="module")
def switched_off(tmp_path_factory: pytest.TempPathFactory) -> RedrawFixture:
    """A fixture whose kanban.cfg sets [dashboard] redraw_on_change = false."""
    fixture = build_redraw_fixture(tmp_path_factory.mktemp("redraw-switched-off"))
    with (fixture.kanban_root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[dashboard]\nredraw_on_change = false\n")
    return fixture


def test_the_kanban_cfg_off_switch_renders_every_tick_and_matches_the_goldens(switched_off: RedrawFixture) -> None:
    pane = _pane(CHANGE_PANE_KEY)
    run = run_cadence_loop(
        switched_off,
        pane_command(switched_off, pane),
        ticks=OFF_SWITCH_TICKS,
        interval=pane.interval,
        loop_args=("--redraw", "change"),
    )
    _assert_every_tick_matches_the_golden(switched_off, pane, run)


def test_the_environment_override_wins_over_the_kanban_cfg_off_switch(
    switched_off: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    renders, run = _run(
        switched_off,
        _stand_in(switched_off, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=3,
        extra_env={"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "true"},
    )
    assert renders == [0], f"renders after ticks {renders}\n{run.diagnostic()}\n{run.debug_logs}"


def test_an_off_switch_value_other_than_true_or_false_reads_as_true(
    scratch: RedrawFixture, tmp_path: pathlib.Path
) -> None:
    renders, run = _run(
        scratch,
        _stand_in(scratch, "column-render.sh"),
        tmp_path,
        redraw="change",
        ticks=3,
        extra_env={"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "off"},
    )
    assert renders == [0], f"renders after ticks {renders}\n{run.diagnostic()}"
    assert "redraw_on_change off is not true or false" in run.debug_logs.get(UNKNOWN_PANE_LOG, ""), run.debug_logs


_STAMP_PROBE_RENDERER = """#!/bin/bash
# Records the gather stamp the loop exported (or "unset") and the files in
# the loop registry folder, then prints REDRAW_TEST_LINES lines.
printf '%s\\n' "${PGAI_DASHBOARD_GATHER_STAMP-unset}" >> "$REDRAW_TEST_RENDER_LOG"
ls -A "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/dashboard/loops" >> "$REDRAW_TEST_RENDER_LOG" 2>/dev/null
for (( i = 1; i <= ${REDRAW_TEST_LINES:-1}; i++ )); do
    printf 'line %s\\n' "$i"
done
"""


@pytest.mark.parametrize("switch", ["false", "true"], ids=["off", "on"])
def test_the_off_switch_keeps_no_stamp_expands_no_set_and_paints_line_by_line(
    scratch: RedrawFixture, tmp_path: pathlib.Path, switch: str
) -> None:
    # metadata.sh watches the Graph set, whose expansion runs python3
    # (the code-graph locate verb): a python3 start shows an expansion.
    renderer = _write_executable(tmp_path / "renderer" / "metadata.sh", _STAMP_PROBE_RENDERER)
    command = PaneCommand(argv=(str(renderer), "--kanban-root", str(scratch.kanban_root)), env=())
    ticks, lines = 2, 4
    traced = _traced_loop(
        scratch,
        command,
        tmp_path / "loop",
        redraw="change",
        ticks=ticks,
        lines=lines,
        extra_env={"PGAI_DASHBOARD_REDRAW_ON_CHANGE": switch},
    )
    seen = (tmp_path / "loop" / "renders.log").read_text(encoding="utf-8").splitlines()
    python3_starts = len(traced.capture.starts["python3"])
    if switch == "false":
        # Every tick renders; no stamp is exported or written; nothing is
        # expanded; each render paints with one tput per line plus home
        # and clear-below.
        assert seen == ["unset"] * (ticks + 1), f"renderer saw: {seen}\n{traced.capture.diagnostic()}"
        assert python3_starts == 0, traced.capture.starts["python3"]
        assert _tput_starts(traced) == (ticks + 1) * (lines + 2), _tput_starts(traced)
    else:
        # The probe sees its stamp, the expansion runs, and the terminal
        # strings are resolved once.
        assert seen and seen[0].endswith(".gather"), f"renderer saw: {seen}\n{traced.capture.diagnostic()}"
        assert python3_starts > 0, "the Graph set's expansion started no python3: the off-switch check proves nothing"
        assert _tput_starts(traced) == 3, _tput_starts(traced)
