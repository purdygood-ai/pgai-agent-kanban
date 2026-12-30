"""Tests of team/scripts/lib/wake_project.sh: the wake's HALT-AFTER check and its stop before each dispatch."""

from __future__ import annotations

import pathlib
import shlex
import sys

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

ROLES = ("pm", "coder", "writer", "tester", "cm", "overwatch")

# A wake script's own start: its libraries, which read the root's kanban.cfg as they load.
WAKE_START = """
set -euo pipefail
SCRIPT_DIR="$PWD/scripts/wake" TEAM_ROOT="$KANBAN_ROOT" AGENT="${AGENT:-coder}"
source scripts/lib/wake_common.sh
source scripts/lib/lock_provenance.sh
"""
CHECK_HALT_AFTER = WAKE_START + "if _check_halt_after_for_project project-a; then echo promoted; fi\n"


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of project-a, whose last release is v1.0.0 and whose RC is closed."""
    path = two_project_root / "projects" / "project-a"
    (path / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.0.0\n", encoding="utf-8"
    )
    return path


def _wake(tmp_path: pathlib.Path, root: pathlib.Path, script: str, *path_dirs: pathlib.Path) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, script, base_env=env, timeout=9)
    assert result.returncode == 0, result.stderr
    return result


def _halt_events(project: pathlib.Path) -> int:
    return (project / "release-state.md").read_text(encoding="utf-8").count("## HALT Event")


@pytest.mark.rule("HALT-10")
def test_a_repo_lock_held_elsewhere_leaves_the_promotion_to_the_next_firing(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path, process_holder: ProcessHolder
) -> None:
    (project / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")
    lock = two_project_root / "locks" / "repo-wake-project-a.lock"
    taken = tmp_path / "taken"
    holder = process_holder.start(["flock", str(lock), "bash", "-c", f"touch {shlex.quote(str(taken))}; read -r _"])
    wait_until(taken.exists, what="the repo lock to be held")

    _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)
    halted_under_the_lock = (project / "HALT").exists()
    kept_under_the_lock = (project / "HALT-AFTER").exists()
    process_holder.end(holder)
    _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)

    assert (halted_under_the_lock, kept_under_the_lock) == (False, True)
    assert (project / "HALT").exists()
    assert not (project / "HALT-AFTER").exists()


@pytest.mark.rule("HALT-10")
def test_two_roles_checking_at_once_promote_once(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path, recording_shims: RecordingShims
) -> None:
    (project / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")
    # The first evaluation says it has begun, then waits until the second role's check is over.
    evaluator = recording_shims.add(
        "python3",
        body=f"""if [[ "$1 $2" == "-m halt_after" ]]; then echo > "$FIFOS/begun"; read -r _ < "$FIFOS/go"; fi
exec {shlex.quote(sys.executable)} "$@" """,
    )
    check = tmp_path / "check.sh"
    check.write_text(CHECK_HALT_AFTER, encoding="utf-8")

    result = _wake(
        tmp_path,
        two_project_root,
        f"""
        export FIFOS={shlex.quote(str(tmp_path))}
        mkfifo "$FIFOS/begun" "$FIFOS/go"
        AGENT=coder bash "$FIFOS/check.sh" & read -r _ < "$FIFOS/begun"
        AGENT=writer bash "$FIFOS/check.sh"
        echo > "$FIFOS/go"
        wait
        """,
        recording_shims.bin_dir,
    )

    assert [call[:2] for call in evaluator.calls].count(["-m", "halt_after"]) == 1
    assert result.stdout.splitlines().count("promoted") == 1
    assert (project / "HALT").exists()
    assert _halt_events(project) == 1


@pytest.mark.rule("HALT-10")
@pytest.mark.parametrize("latch", [pytest.param("coder\n", id="names-another-token")])
def test_a_latch_that_does_not_name_the_armed_token_promotes_nothing(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path, latch: str
) -> None:
    (project / "HALT-AFTER").write_text("rc:v2.0.0\n", encoding="utf-8")
    (project / "HALT-AFTER.rc-gate").write_text(latch, encoding="utf-8")

    _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)

    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").read_text(encoding="utf-8") == "rc:v2.0.0\n"
    assert _halt_events(project) == 0


@pytest.mark.rule("HALT-10")
@pytest.mark.parametrize("token", ["rc:v2.0.0", "coder"])
def test_an_empty_latch_counts_for_the_armed_token_and_halts(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path, token: str
) -> None:
    (project / "HALT-AFTER").write_text(f"{token}\n", encoding="utf-8")
    (project / "HALT-AFTER.rc-gate").write_text("", encoding="utf-8")

    _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)

    assert (project / "HALT").exists()
    assert _halt_events(project) == 1


@pytest.mark.rule("HALT-09")
@pytest.mark.parametrize("project_sentinel", [None, "rc:v1.0.0\n"], ids=["root-only", "root-and-project"])
def test_a_halt_after_at_the_kanban_root_is_ignored_and_the_projects_own_still_promotes(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path, project_sentinel: str | None
) -> None:
    (two_project_root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    if project_sentinel:
        (project / "HALT-AFTER").write_text(project_sentinel, encoding="utf-8")

    result = _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)

    assert ("promoted" in result.stdout.splitlines()) is bool(project_sentinel)
    assert (project / "HALT").exists() is bool(project_sentinel)
    assert not (two_project_root / "HALT").exists()
    assert (two_project_root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n"


@pytest.mark.rule("HALT-09")
def test_a_latch_at_the_kanban_root_with_no_halt_after_beside_it_is_removed(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, project: pathlib.Path
) -> None:
    (two_project_root / "HALT-AFTER.rc-gate").write_text("", encoding="utf-8")

    _wake(tmp_path, two_project_root, CHECK_HALT_AFTER)

    assert not (two_project_root / "HALT-AFTER.rc-gate").exists()
    assert not (two_project_root / "HALT").exists()


@pytest.mark.rule("HALT-13")
def test_a_stop_file_stops_every_role_before_its_next_task(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    stop_file = two_project_root / "STOP"
    ask_every_role = f"""
        for AGENT in {" ".join(ROLES)}; do for project in project-a project-b; do
            STOP_REASON=""
            if wake_dispatch_stopped "$project"; then echo "stopped $AGENT $project $STOP_REASON"
            else echo "dispatches $AGENT $project"; fi
        done; done
    """

    result = _wake(
        tmp_path,
        two_project_root,
        WAKE_START + ask_every_role + f"touch {shlex.quote(str(stop_file))}\n" + ask_every_role,
    )

    asked = [f"{role} {name}" for role in ROLES for name in ("project-a", "project-b")]
    answers = [line for line in result.stdout.splitlines() if line.startswith(("stopped ", "dispatches "))]
    assert answers[: len(asked)] == [f"dispatches {who}" for who in asked]
    stopped = answers[len(asked) :]
    assert [line.split()[1:3] for line in stopped] == [who.split() for who in asked]
    assert all(line.startswith("stopped ") and str(stop_file) in line for line in stopped)
    assert stop_file.exists()


# A wake whose sweep is a stand-in. Whatever the wake starts holds its output open, so the run ends after all of it.
NUDGE = WAKE_START + 'SCRIPT_DIR="$TREE/wake"\nexec 9>&1\nfire_block_triage_nudge project-a\n'


@pytest.mark.rule("OVW-18")
def test_a_blocked_chain_starts_block_triage_once_and_goes_on_without_waiting_for_it_or_its_status(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    tree, order, go = tmp_path / "scripts", tmp_path / "order", tmp_path / "go"
    (tree / "wake").mkdir(parents=True)
    # The sweep ends, with an error, only after the chain has gone on; a chain that waits for it comes second.
    sweep = recording_shims.add(
        "overwatch-sweep.sh",
        at=tree / "overwatch-sweep.sh",
        body=f'read -r -t 5 _ <> "{go}"\necho "the sweep ended" >> "{order}"\nexit 7',
    )

    _wake(
        tmp_path,
        two_project_root,
        f'TREE="{tree}"\nmkfifo "{go}"\n{NUDGE}echo "the chain went on" >> "{order}"\necho > "{go}"\n',
    )

    assert sweep.calls == [["--only", "block-triage", "--lock-wait", "60"]]
    assert order.read_text(encoding="utf-8").splitlines() == ["the chain went on", "the sweep ended"]


@pytest.mark.rule("OVW-18")
def test_an_overwatch_chain_never_nudges_block_triage(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    tree = tmp_path / "scripts"
    (tree / "wake").mkdir(parents=True)
    sweep = recording_shims.add("overwatch-sweep.sh", at=tree / "overwatch-sweep.sh")

    _wake(tmp_path, two_project_root, f'TREE="{tree}" AGENT=overwatch\n{NUDGE}')

    assert sweep.calls == []
