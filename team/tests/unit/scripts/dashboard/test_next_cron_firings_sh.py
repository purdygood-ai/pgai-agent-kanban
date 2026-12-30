"""Tests of ``scripts/dashboard/next-cron-firings.sh``: what the next-wake pane says about a stop."""

from __future__ import annotations

import pathlib
import re
import shutil

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

#: The real team/scripts folder.
SCRIPTS = pathlib.Path(__file__).resolve().parents[4] / "scripts"
# A stop line of the pane: "(HALT: on — ...)", "(HALT <project>: on — ...)", "(HALT-AFTER <scope> <event> — ...)".
STOP_LINE = re.compile(r"^\((HALT.*?) \u2014 ", re.MULTILINE)


def _pane(
    root: pathlib.Path,
    shims: RecordingShims,
    *,
    crontab: str | None = None,
    script: pathlib.Path | None = None,
    **extra_env: str,
) -> str:
    """What the pane prints for *root*, whose crontab schedules one agent unless *crontab* is given."""
    if crontab is None:
        crontab = f"*/30 * * * * {root}/scripts/wake/claude.sh --agent=coder\n"
    reader = shims.add("crontab", stdout=crontab)
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=[shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "PGAI_CRONTAB_CMD": str(reader.path),
            "NO_COLOR": "1",
        }
        | extra_env,
    )
    done = run_bash(
        root.parent,
        'bash "$SCRIPT" --kanban-root "$ROOT"',
        base_env=env,
        extra_env={"ROOT": str(root), "SCRIPT": str(script or SCRIPTS / "dashboard" / "next-cron-firings.sh")},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _stops(root: pathlib.Path, shims: RecordingShims, **extra_env: str) -> list[str]:
    """What the pane of a root with one scheduled agent says about a stop, without the explanation after the dash."""
    return STOP_LINE.findall(_pane(root, shims, **extra_env))


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("flags", "shown"),
    [
        pytest.param({}, [], id="nothing-active"),
        pytest.param(
            {"HALT": "", "projects/project-b/HALT": ""},
            ["HALT: on", "HALT project-b: on"],
            id="global-and-project-halt",
        ),
        pytest.param(
            {
                "HALT-AFTER": "tester\n",
                "projects/project-a/HALT": "",
                "projects/project-a/HALT-AFTER": "rc:v1.2.3\n",
                "projects/project-b/HALT-AFTER": "coder\n",
            },
            ["HALT project-a: on", "HALT-AFTER project-a until v1.2.3", "HALT-AFTER project-b coder"],
            id="kanban-root-halt-after-ignored-one-halted-and-draining-one-draining",
        ),
    ],
)
def test_the_pane_names_every_active_halt_and_drain(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, flags: dict[str, str], shown: list[str]
):
    for name, text in flags.items():
        (two_project_root / name).write_text(text, encoding="utf-8")

    assert _stops(two_project_root, recording_shims) == shown


@pytest.mark.rule("DASH-03")
def test_a_halt_state_that_could_not_be_read_is_shown_as_unknown(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    (two_project_root / "HALT").touch()
    recording_shims.add("python3", exit_code=1)

    assert _stops(two_project_root, recording_shims) == ["HALT: unknown"]


@pytest.mark.rule("DASH-03")
def test_a_halt_state_is_shown_as_unknown_when_there_is_no_python_to_read_it(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, tmp_path: pathlib.Path
):
    (two_project_root / "HALT").touch()
    tools = tmp_path / "tools-without-python"
    tools.mkdir()
    for tool in pathlib.Path("/usr/bin").iterdir():
        if not tool.name.startswith("python"):
            (tools / tool.name).symlink_to(tool)

    assert _stops(two_project_root, recording_shims, PATH=str(tools)) == ["HALT: unknown"]
    shown = _pane(two_project_root, recording_shims, PATH=str(tools))
    assert "python3 not found" in shown
    assert "manual mode only" not in shown


@pytest.mark.rule("DASH-03")
def test_a_missing_cron_parser_is_named_and_the_halt_state_is_unknown(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, tmp_path: pathlib.Path
):
    # A copy of the pane whose own tree has no pm-agent/lib/cron_parser.py; the libraries it sources are the real ones.
    dashboard = tmp_path / "team-without-cron-parser" / "scripts" / "dashboard"
    dashboard.mkdir(parents=True)
    shutil.copy(SCRIPTS / "dashboard" / "next-cron-firings.sh", dashboard)
    (dashboard / "lib").symlink_to(SCRIPTS / "dashboard" / "lib")
    (dashboard.parent / "lib").symlink_to(SCRIPTS / "lib")

    shown = _pane(two_project_root, recording_shims, script=dashboard / "next-cron-firings.sh")

    assert "cron_parser.py not found" in shown
    assert STOP_LINE.findall(shown) == ["HALT: unknown"]
    assert "manual mode only" not in shown


@pytest.mark.rule("DASH-03")
def test_an_empty_schedule_is_manual_mode_only_with_no_halt_line(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    shown = _pane(two_project_root, recording_shims, crontab="")

    assert "manual mode only" in shown
    assert STOP_LINE.findall(shown) == []


@pytest.mark.rule("WAKE-15")
def test_a_crontab_job_that_changes_into_the_root_first_is_shown_instead_of_the_pseudocron_schedule(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    (two_project_root / "pseudocron.cfg").write_text("*/2 * * * * scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")
    # One firing an hour, so the next firing is :17 whatever minute the pane is drawn in.
    crontab = f"17 * * * * cd {two_project_root} && bash scripts/wake-batch.sh --agent=coder\n"

    shown = _pane(two_project_root, recording_shims, crontab=crontab)

    # The crontab line's agent at its own minute, not the pseudocron.cfg agent firing every two minutes.
    assert re.search(r"\bCODER\b.*:17", shown, re.IGNORECASE)
    assert not re.search(r"\bPM\b", shown, re.IGNORECASE)
    assert "manual mode only" not in shown


@pytest.mark.rule("DASH-20")
def test_a_pseudocron_schedule_no_scheduler_runs_shows_the_command_that_starts_it_and_no_wake_time(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    (two_project_root / "pseudocron.cfg").write_text("12 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")

    shown = _pane(two_project_root, recording_shims, crontab="")

    assert f"PGAI_AGENT_KANBAN_ROOT_PATH={two_project_root} python3 {two_project_root}/scripts/pseudocron.py" in shown
    assert not re.search(r"\bPM\b|:12|\(in \d", shown)
    assert "manual mode only" not in shown
