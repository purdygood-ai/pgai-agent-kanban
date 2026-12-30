"""Tests of the lane verdict: its fixed order, its cause and remedy, its exit code."""

from __future__ import annotations

import datetime
import io
import os
import pathlib
from collections.abc import Callable

import pytest

from pgai_agent_kanban.lib import provider_pause
from pgai_agent_kanban.ops import verdict as verdict_module
from pgai_agent_kanban.ops.verdict import (
    ProjectVerdict,
    render_report_blocks,
    render_why_details,
    resolve_project_verdict,
    resolve_verdicts,
    verdicts_json,
)
from tests.fixtures import verdict_cases as board
from tests.fixtures.scheduled_root import scheduled_crontab
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

NOW = board.NOW
RUNNING_TASK = "CODER-20260115-001-running"
BLOCKED_TASK = "CODER-20260115-002-blocked"
QUEUED_TASK = "CODER-20260115-003-queued"
WORDS = ("RUNNING", "BLOCKED", "HALTED", "STUCK-LOCK", "IDLE")

Stop = Callable[[pathlib.Path, pathlib.Path, pytest.MonkeyPatch], list[str]]


@pytest.fixture
def root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A kanban root with one enabled project, ``alpha``, whose dev tree exists and which has no task."""
    for name in ("STOP_FILE", "STOP_FILE_SOURCE", "VERDICT_NOW_EPOCH"):
        monkeypatch.delenv(name, raising=False)
    kanban_root = tmp_path / "root"
    board.projects_cfg(kanban_root, [("alpha", 1, True)])
    board.project(kanban_root, "alpha")
    return kanban_root


def _alpha(root: pathlib.Path) -> pathlib.Path:
    return root / "projects/alpha"


def _verdict(root: pathlib.Path) -> ProjectVerdict:
    """alpha's verdict at NOW, checked to be one of the five words with its cause and remedy in its line."""
    verdict = resolve_project_verdict(root, "alpha", now=NOW)
    assert verdict.verdict in WORDS
    assert verdict.line.startswith(f"alpha: {verdict.verdict} ")
    assert verdict.cause and verdict.cause in verdict.line
    assert verdict.remedy and verdict.remedy in verdict.line
    return verdict


def _stale_lock(root: pathlib.Path) -> None:
    """alpha's own lock, its holder dead and its last refresh more than eight hours ago."""
    record = board.record("wake-coder", board.DEAD_PID, "wake-chain:alpha", "none", board.stamp(NOW - 30_000))
    board.lock(root, "repo-wake-alpha", record, NOW - 30_000)


@pytest.mark.rule("BLOCK-10")
def test_a_disabled_project_is_idle_even_under_a_halt(root: pathlib.Path) -> None:
    board.projects_cfg(root, [("alpha", 1, False)])
    board.write(_alpha(root) / "HALT", "")
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 60)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert "enabled=false" in verdict.cause
    assert "enabled=true" in verdict.remedy


def _project_halt(root: pathlib.Path, project: pathlib.Path, _patch: pytest.MonkeyPatch) -> list[str]:
    board.write(project / "HALT", "")
    return ["unhalt.sh --project alpha"]


def _fleet_halt(root: pathlib.Path, project: pathlib.Path, _patch: pytest.MonkeyPatch) -> list[str]:
    board.write(root / "HALT", "")
    return [str(root / "HALT"), "unhalt-global.sh"]


def _stop_file(root: pathlib.Path, project: pathlib.Path, _patch: pytest.MonkeyPatch) -> list[str]:
    board.write(root / "STOP", "")
    return [f"rm -f {root / 'STOP'}"]


def _provider_pause(root: pathlib.Path, project: pathlib.Path, _patch: pytest.MonkeyPatch) -> list[str]:
    now = datetime.datetime.fromtimestamp(NOW, datetime.UTC)
    ends = now + datetime.timedelta(hours=1)
    provider_pause.record(root, "claude", provider_pause.UsageLimit("usage limit reached", ends, "stated"), now)
    return ["claude", ends.strftime("%Y-%m-%dT%H:%M:%S")]


def _missing_dev_tree(root: pathlib.Path, project: pathlib.Path, _patch: pytest.MonkeyPatch) -> list[str]:
    board.write(project / "project.cfg", f"[project]\ndev_tree_path = {root / 'gone'}\n")
    return [str(root / "gone"), str(project / "project.cfg")]


def _unusable_temp_root(root: pathlib.Path, project: pathlib.Path, patch: pytest.MonkeyPatch) -> list[str]:
    patch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(board.write(root / "not-a-folder", "")))
    return [str(root / "not-a-folder")]


def _refused_setting(root: pathlib.Path, project: pathlib.Path, patch: pytest.MonkeyPatch) -> list[str]:
    patch.setenv("HOME", str(board.write(root.parent / "home/.keep", "").parent))
    cfg = board.write(root / "kanban.cfg", "[dashboard]\nredraw_on_change = on\n")
    return ["[dashboard] redraw_on_change", "'on'", str(cfg)]


def _broken_secrets(root: pathlib.Path, project: pathlib.Path, patch: pytest.MonkeyPatch) -> list[str]:
    patch.setenv("HOME", str(board.write(root.parent / "home/.keep", "").parent))
    board.write(root / "kanban.cfg", "[providers]\nactive = claude\n")
    secrets = board.write(root / "secrets", 'export SECRET_TOKEN="never-shown\n')
    secrets.chmod(0o600)
    return ["wake_secrets.syntax_error", str(secrets)]


@pytest.mark.rule("BLOCK-10")
@pytest.mark.parametrize(
    "stop",
    [
        _project_halt,
        _fleet_halt,
        _stop_file,
        _provider_pause,
        _missing_dev_tree,
        _unusable_temp_root,
        _refused_setting,
        _broken_secrets,
    ],
    ids=lambda stop: stop.__name__.strip("_"),
)
def test_every_stop_reads_halted_while_a_task_is_working(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, stop: Stop
) -> None:
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 60)
    named = stop(root, _alpha(root), monkeypatch)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("HALTED", 5)
    assert [text for text in named if text not in verdict.line] == []
    assert "never-shown" not in verdict.line


@pytest.mark.rule("BLOCK-19")
@pytest.mark.parametrize(
    ("setting", "named", "fix"),
    [
        ("[dashboard]\nredraw_on_change = on\n", ("[dashboard] redraw_on_change", "'on'"), "redraw_on_change = true"),
        ("[wake]\nmax_tasks_per_wake = five\n", ("[wake] max_tasks_per_wake", "'five'"), "max_tasks_per_wake = 5"),
        ("[providers]\nprompt_files = yes\n", ("[providers] prompt_files", "'yes'"), "prompt_files = true"),
        (
            "[dashboard]\ndashboard_status_glyph = ab\n",
            ("ERROR: load_config: dashboard_status_glyph must be exactly one character (got 2)",),
            "${EDITOR:-vi}",
        ),
    ],
    ids=["dashboard-boolean", "wake-integer", "providers-boolean", "status-glyph"],
)
def test_a_setting_every_wake_refuses_is_named_with_its_value_its_file_and_the_refusals_remedy(
    root: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    named: tuple[str, ...],
    fix: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    # A value the caller's shell exports is not one a scheduled wake has.
    for name, value in (("PGAI_DASHBOARD_REDRAW_ON_CHANGE", "true"), ("MAX_TASKS_PER_WAKE", "5")):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DASHBOARD_STATUS_GLYPH", "x")
    cfg = board.write(root / "kanban.cfg", setting)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("HALTED", 5)
    assert [text for text in (*named, str(cfg)) if text not in verdict.cause] == []
    assert fix in verdict.remedy and str(cfg) in verdict.remedy


@pytest.mark.rule("BLOCK-19")
def test_an_unknown_key_in_kanban_cfg_changes_no_verdict(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    board.task(_alpha(root), BLOCKED_TASK, "BLOCKED", NOW - 60)
    before = _verdict(root)
    board.write(root / "kanban.cfg", "[dashboard]\nredraw_on_changes = true\n[no_such_section]\nkey = 1\n")

    assert _verdict(root) == before


@pytest.mark.rule("BLOCK-19")
def test_one_report_over_ten_projects_checks_the_wake_start_once(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    names = [f"p{index}" for index in range(10)]
    board.projects_cfg(root, [(name, index, True) for index, name in enumerate(names)])
    for name in names:
        board.project(root, name)
    board.write(root / "kanban.cfg", "[dashboard]\nredraw_on_change = on\n")
    checks: list[str] = []
    real_check = verdict_module.read_wake_start_refusal

    def counted(kanban_root: str):
        checks.append(kanban_root)
        return real_check(kanban_root)

    monkeypatch.setattr(verdict_module, "read_wake_start_refusal", counted)

    report = resolve_verdicts(root, now=NOW)

    assert [entry.verdict for entry in report.entries] == ["HALTED"] * 10
    assert checks == [str(root)]


@pytest.mark.rule("BLOCK-19")
def test_why_names_a_refused_setting_and_writes_nothing_records_nothing_and_shows_no_secret(
    root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    board.projects_cfg(root, [("alpha", 1, True), ("gamma", 2, False)])
    board.project(root, "gamma")
    absent_temp = tmp_path / "absent-temp-root"
    cfg = board.write(root / "kanban.cfg", f"[paths]\ntmp_root = {absent_temp}\n[dashboard]\nredraw_on_change = on\n")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[board.scheduler_stubs(root)],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_PROJECT_NAME": "alpha",
            "VERDICT_NOW_EPOCH": str(NOW),
        },
    )
    before = _files(root)

    setting = run_bash(tmp_path, "bash scripts/why.sh", base_env=env)
    disabled = run_bash(tmp_path, "bash scripts/why.sh --project gamma", base_env=env)
    board.write(cfg, f"[paths]\ntmp_root = {absent_temp}\n")
    board.write(root / "secrets", 'export SECRET_TOKEN="never-shown\n').chmod(0o600)
    secrets = run_bash(tmp_path, "bash scripts/why.sh --project alpha", base_env=env)

    line = setting.stdout
    assert setting.returncode == 5 and len(line.splitlines()) == 1
    assert line.startswith("alpha: HALTED — every wake refuses to start (config_loader.dashboard.not_a_boolean: ")
    assert "[dashboard] redraw_on_change" in line and f"{cfg} is 'on'" in line
    assert "remedy: sed -i " in line and "redraw_on_change = true" in line
    assert disabled.returncode == 2
    assert disabled.stdout.startswith("gamma: IDLE — cause: project is disabled in projects.cfg (enabled=false)")
    assert secrets.returncode == 5 and secrets.stdout.startswith("alpha: HALTED — every wake refuses to start (")
    assert f"secrets file {root / 'secrets'} has a bash syntax error at line 1" in secrets.stdout
    assert "never-shown" not in secrets.stdout + secrets.stderr
    del before["kanban.cfg"]
    after = _files(root)
    del after["kanban.cfg"], after["secrets"]
    assert after == before
    assert not absent_temp.exists()


@pytest.mark.rule("BLOCK-10")
def test_a_working_task_outranks_a_blocked_one(root: pathlib.Path) -> None:
    board.task(_alpha(root), BLOCKED_TASK, "BLOCKED", NOW - 30)
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 59 * 60)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("RUNNING", 0)
    assert (verdict.task_id, verdict.task_state, verdict.minutes_in_state) == (RUNNING_TASK, "WORKING", 59)


@pytest.mark.rule("BLOCK-10")
def test_a_finished_task_whose_session_still_runs_reads_running(root: pathlib.Path) -> None:
    board.task(_alpha(root), BLOCKED_TASK, "BLOCKED", NOW - 30)
    board.task(_alpha(root), RUNNING_TASK, "DONE", NOW - 120)
    linger = f"reached_at={NOW - 120}\nstop_at={NOW + 480}\n"
    board.write(_alpha(root) / "tasks" / RUNNING_TASK / "logs/done-linger.txt", linger)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("RUNNING", 0)
    assert (verdict.task_id, verdict.task_state) == (RUNNING_TASK, "DONE")


@pytest.mark.rule("BLOCK-10")
def test_a_finished_task_whose_session_was_due_to_end_long_ago_does_not_read_running(root: pathlib.Path) -> None:
    board.task(_alpha(root), RUNNING_TASK, "DONE", NOW - 7200)
    linger = f"reached_at={NOW - 7200}\nstop_at={NOW - 7080}\n"
    board.write(_alpha(root) / "tasks" / RUNNING_TASK / "logs/done-linger.txt", linger)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)


@pytest.mark.rule("BLOCK-10")
def test_running_past_sixty_minutes_keeps_the_word_and_changes_the_exit_code(root: pathlib.Path) -> None:
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 61 * 60)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code, verdict.minutes_in_state) == ("RUNNING", 3, 61)


@pytest.mark.rule("BLOCK-10")
def test_a_blocked_task_outranks_queued_work_behind_a_stuck_lock(root: pathlib.Path) -> None:
    board.task(_alpha(root), BLOCKED_TASK, "BLOCKED", NOW - 30)
    board.task(_alpha(root), QUEUED_TASK, "BACKLOG", NOW - 30)
    _stale_lock(root)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code, verdict.task_id) == ("BLOCKED", 4, BLOCKED_TASK)
    assert f"--key {BLOCKED_TASK} --state BACKLOG --needs-human no" in verdict.remedy


@pytest.mark.rule("BLOCK-10")
@pytest.mark.parametrize("lock", ["stale", "unrecorded"])
def test_queued_work_behind_an_unusable_lock_reads_stuck_lock(root: pathlib.Path, lock: str) -> None:
    board.task(_alpha(root), QUEUED_TASK, "BACKLOG", NOW - 30)
    if lock == "stale":
        _stale_lock(root)
    else:
        board.lock(root, "repo-wake-alpha", "no provenance here\n", NOW - 10)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("STUCK-LOCK", 6)
    assert "release-locks.sh --release repo-wake-alpha" in verdict.remedy


@pytest.mark.rule("BLOCK-10")
@pytest.mark.parametrize("lock", ["held-and-fresh", "released"])
def test_queued_work_behind_a_usable_lock_reads_idle(
    root: pathlib.Path, request: pytest.FixtureRequest, lock: str
) -> None:
    board.task(_alpha(root), QUEUED_TASK, "BACKLOG", NOW - 30)
    record = board.record("wake-coder", str(os.getpid()), "wake-chain:alpha", "none", board.stamp(NOW - 60))
    request.addfinalizer(board.release_held_locks)
    # A released lock is an empty file that no process holds.
    board.lock(root, "repo-wake-alpha", record if lock == "held-and-fresh" else "", NOW - 60)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)


@pytest.mark.rule("BLOCK-10")
def test_a_requirements_file_with_a_decorated_status_word_still_counts_as_pending(root: pathlib.Path) -> None:
    requirements = _alpha(root) / "requirements/v0.1.0-widget.md"
    not_named = []
    for status in ("open", "open,", "**open**", "open (see the notes)"):
        board.write(requirements, f"# Widget\n\n## Status\n{status}\n\n## Goal\nA widget.\n")

        verdict = _verdict(root)

        assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
        if requirements.name not in verdict.cause:
            not_named.append(status)
    assert not_named == []


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("section", "named", "fix"),
    [("v0.2.0", ("v0.2.0", "v0.1.0"), "mv "), ("v0.4", ("v0.4",), "sed -i -E ")],
    ids=["another version", "two numbers"],
)
def test_a_waiting_requirement_discovery_refuses_for_its_target_version_is_named_with_its_fix(
    root: pathlib.Path, section: str, named: tuple[str, ...], fix: str
) -> None:
    requirements = _alpha(root) / "requirements/v0.1.0-widget.md"
    board.write(requirements, f"# Widget\n\n## Status\nopen\n\n## Target Version\n{section}\n")

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert requirements.name in verdict.cause and "requirements.target_version_mismatch" in verdict.cause
    assert [value for value in named if value not in verdict.cause] == []
    assert fix in verdict.remedy and "v0.4-widget.md" not in verdict.remedy


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.rule("BLOCK-10")
def test_why_prints_a_verdict_per_project_exits_with_the_worst_and_changes_no_file(
    root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    board.projects_cfg(root, [("alpha", 1, True), ("beta", 2, True), ("gamma", 3, False)])
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 60)
    board.write(board.project(root, "beta") / "HALT", "")
    board.project(root, "gamma")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[board.scheduler_stubs(root)],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "VERDICT_NOW_EPOCH": str(NOW),
        },
    )
    before = _files(root)

    result = run_bash(tmp_path, "bash scripts/why.sh >/dev/null; bash scripts/why.sh", base_env=env)

    words = [line.split(" ")[:2] for line in result.stdout.splitlines()]
    assert words == [["alpha:", "RUNNING"], ["beta:", "HALTED"], ["gamma:", "IDLE"]]
    assert result.returncode == 5
    assert _files(root) == before


@pytest.mark.rule("DASH-03")
def test_the_posture_names_a_halt_after_pending_beside_the_projects_halt(root: pathlib.Path) -> None:
    board.write(_alpha(root) / "HALT", "")
    board.write(_alpha(root) / "HALT-AFTER", "coder\n")

    report = resolve_verdicts(root, ["alpha"], details=True, now=NOW, details_now=NOW)

    posture = verdicts_json(report)["posture"]
    assert (posture["halt_state"], posture["halt_after_event"]) == ("halted", "coder")
    assert "halt_after_event=coder" in render_report_blocks(report).splitlines()
    text = render_why_details(report, "").splitlines()
    halt_line = text.index("HALT: present (no event recorded)")
    assert text[halt_line + 1].startswith("HALT-AFTER: draining (token=coder")
    (_alpha(root) / "HALT-AFTER").unlink()
    alone = resolve_verdicts(root, ["alpha"], details=True, now=NOW, details_now=NOW)
    assert "halt_after_event" not in verdicts_json(alone)["posture"]


@pytest.mark.rule("BLOCK-20")
def test_a_bundle_at_done_or_wont_do_is_not_pending_and_every_other_bundle_is(root: pathlib.Path) -> None:
    requirements = _alpha(root) / "requirements"
    statuses = {"v1.0.1": "done", "v1.0.2": "wont-do", "v1.0.3": "open", "v1.0.4": "running", "v1.0.5": None}
    for version, status in statuses.items():
        body = "# Bundle\n" if status is None else f"# Bundle\n\n## Status\n{status}\n"
        board.write(requirements / f"{version}-bugfix-bundle-20261220.md", body)

    report = resolve_verdicts(root, ["alpha"], details=True, now=NOW, details_now=NOW)

    expected = [
        ("v1.0.3-bugfix-bundle-20261220.md", "open"),
        ("v1.0.4-bugfix-bundle-20261220.md", "running"),
        ("v1.0.5-bugfix-bundle-20261220.md", "(no Status field)"),
    ]
    listed = [(b["name"], b["status"]) for b in verdicts_json(report)["posture"]["pending_bundles"]]
    assert listed == expected
    text = render_why_details(report, "").splitlines()
    assert [line for line in text if line.startswith("pending bundle: ")] == [
        f"pending bundle: {name}: {status}" for name, status in expected
    ]


@pytest.mark.rule("DISP-17")
@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_why_names_the_finished_task_whose_session_runs_on_and_when_it_is_stopped(
    root: pathlib.Path, tmp_path: pathlib.Path, state: str
) -> None:
    board.task(_alpha(root), RUNNING_TASK, state, NOW - 75)
    linger = f"state={state}\nreached_at={NOW - 75}\nstop_at={NOW + 45}\n"
    board.write(_alpha(root) / "tasks" / RUNNING_TASK / "logs/done-linger.txt", linger)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[board.scheduler_stubs(root)],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "VERDICT_NOW_EPOCH": str(NOW),
        },
    )

    result = run_bash(tmp_path, "bash scripts/why.sh --project alpha", base_env=env)

    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    assert result.stdout.startswith("alpha: RUNNING ")
    parts = (f"{RUNNING_TASK} is {state}", "cause:", "1m ago", "remedy:", board.stamp(NOW + 45), "in 45s")
    assert [part for part in parts if part not in result.stdout] == []


OPEN_VERSION = "v1.1.0"
RELEASE_TASK = "CM-20260101-009-release-1-1-0"
_HAND_OPENED = "cm/open-rc.sh (manual)"


def _open_rc(root: pathlib.Path, opened_by: str = "CM-20260101-001-open-rc-1-1-0") -> None:
    """alpha's release-state.md with OPEN_VERSION open, opened by *opened_by*."""
    board.write(
        _alpha(root) / "release-state.md",
        "# Release State\n\n"
        f"## Active RC\n{OPEN_VERSION}\n\n"
        "## Last Released\nv1.0.0\n\n"
        "## RC Opened At\n2026-01-01T00:00:00Z\n\n"
        f"## RC Opened By Task\n{opened_by}\n",
    )


def _waiting_requirement(root: pathlib.Path) -> pathlib.Path:
    return board.write(_alpha(root) / "requirements/v1.2.0-search.md", "# Search\n\n## Status\nopen\n\n## Goal\nx\n")


def _command(root: pathlib.Path, script: str, *args: str) -> str:
    return " ".join([str(root / "scripts" / script), *args])


@pytest.mark.rule("BLOCK-15")
@pytest.mark.parametrize("waiting", [True, False], ids=["requirement-waiting", "nothing-waiting"])
@pytest.mark.parametrize("release_task", ["WONT-DO", "DONE", "deleted"])
def test_an_rc_the_chain_opened_whose_release_task_is_finished_is_named_with_its_remedies(
    root: pathlib.Path, release_task: str, waiting: bool
) -> None:
    _open_rc(root)
    board.task(_alpha(root), "CM-20260101-001-open-rc-1-1-0", "DONE")
    if release_task != "deleted":
        board.task(_alpha(root), RELEASE_TASK, release_task)
    requirement = _waiting_requirement(root) if waiting else None

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert f"RC {OPEN_VERSION} is open with no unfinished task" in verdict.cause
    assert (RELEASE_TASK in verdict.cause) == (release_task != "deleted")
    reset = _command(root, "reset.sh", "--project", "alpha", "--key", RELEASE_TASK)
    cancel = _command(root, "cm/cancel-rc.sh", "--project", "alpha", "--key", OPEN_VERSION, "--yes")
    assert (reset in verdict.remedy) == (release_task != "deleted")
    assert cancel in verdict.remedy
    assert "none needed" not in verdict.remedy
    if requirement is not None:
        assert requirement.name in verdict.cause


@pytest.mark.rule("BLOCK-15")
@pytest.mark.parametrize("waiting", [True, False], ids=["requirement-waiting", "nothing-waiting"])
def test_an_rc_opened_by_hand_reads_as_before(root: pathlib.Path, waiting: bool) -> None:
    _open_rc(root, _HAND_OPENED)
    if waiting:
        _waiting_requirement(root)

    verdict = _verdict(root)

    cancel = _command(root, "cm/cancel-rc.sh", "--project", "alpha", "--key", OPEN_VERSION, "--yes")
    if waiting:
        assert f"RC {OPEN_VERSION} was opened by hand" in verdict.cause
        assert verdict.remedy.startswith(f"cancel the hand-opened RC: {cancel} ")
    else:
        assert verdict.cause == "every task is DONE or WONT-DO, or none exist yet"
        assert verdict.remedy.startswith("none needed — queue new work")


def _open_bug(root: pathlib.Path, severity: str) -> pathlib.Path:
    return board.write(
        _alpha(root) / "bugs/BUG-0001-first.md", f"# BUG-0001-first\n\n**Severity:** {severity}\n\n## Status\nopen\n"
    )


@pytest.mark.rule("BLOCK-10", "BLOCK-15")
@pytest.mark.parametrize(
    "finished, intake, named",
    [
        pytest.param((), "bug", ["bugs/BUG-0001-first.md is waiting in intake"], id="no-task-a-bug-waiting"),
        pytest.param(("DONE",), "bug", ["bugs/BUG-0001-first.md is waiting in intake"], id="a-done-task-a-bug-waiting"),
        pytest.param(
            ("WONT-DO", "WONT-DO"),
            "two-requirements",
            ["2 files are waiting in intake (2 in requirements/)"],
            id="wont-do-tasks-two-requirements-waiting",
        ),
        pytest.param(
            ("DONE",), "hand-opened-rc", [f"RC {OPEN_VERSION} was opened by hand"], id="a-done-task-a-hand-opened-rc"
        ),
        pytest.param(
            ("DONE",),
            "deferred-bug",
            ["bugs/BUG-0001-first.md is a deferred bug", "deferred_bug_level=low"],
            id="a-done-task-only-a-deferred-bug",
        ),
        pytest.param(
            ("DONE",),
            "ceiling",
            ["requirements/v1.2.0-search.md", "held by the version ceiling max_major=0"],
            id="a-done-task-a-requirement-held-by-a-ceiling",
        ),
    ],
)
def test_an_idle_project_with_no_unfinished_task_says_so_whether_or_not_finished_tasks_exist(
    root: pathlib.Path, finished: tuple[str, ...], intake: str, named: list[str]
) -> None:
    for number, state in enumerate(finished, start=1):
        board.task(_alpha(root), f"CODER-20260101-{number:03d}-finished", state)
    if intake == "bug":
        _open_bug(root, "high")
    elif intake == "two-requirements":
        _requirement(root, "v0.2.0-login.md")
        _requirement(root, "v0.3.0-search.md")
    elif intake == "hand-opened-rc":
        _open_rc(root, _HAND_OPENED)
        _waiting_requirement(root)
    elif intake == "deferred-bug":
        board.project_cfg(_alpha(root), "[release]\ndeferred_bugs = true\ndeferred_bug_level = low\n")
        _open_bug(root, "low")
    else:
        board.project_cfg(_alpha(root), "[versioning]\nmax_major = 0\n")
        _waiting_requirement(root)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert verdict.cause.startswith("no unfinished task exists")
    assert "no task exists yet" not in verdict.line
    assert [part for part in named if part not in verdict.cause] == []


@pytest.mark.rule("BLOCK-15")
@pytest.mark.parametrize("state", ["BACKLOG", "BLOCKED"])
def test_an_open_rc_whose_release_task_is_unfinished_reads_as_before(root: pathlib.Path, state: str) -> None:
    _open_rc(root)
    board.task(_alpha(root), RELEASE_TASK, state)

    verdict = _verdict(root)

    assert verdict.verdict == ("IDLE" if state == "BACKLOG" else "BLOCKED")
    assert "is open with no unfinished task" not in verdict.cause
    assert "cancel-rc.sh" not in verdict.remedy


@pytest.mark.rule("BLOCK-15")
def test_the_verdict_on_an_unreleased_rc_reads_release_state_once_and_no_task_file_again(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open_rc(root)
    finished = [f"CODER-20260101-{number:03d}-done" for number in range(1, 201)]
    for task_id in [*finished, RELEASE_TASK]:
        board.task(_alpha(root), task_id, "DONE")
    opened: list[str] = []
    real_open = io.open

    def counting_open(file, *args, **kwargs):
        opened.append(os.fspath(file) if isinstance(file, (str, os.PathLike)) else "")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", counting_open)
    monkeypatch.setattr("builtins.open", counting_open)

    verdict = _verdict(root)

    assert RELEASE_TASK in verdict.cause
    assert sum(path.endswith("/release-state.md") for path in opened) == 1
    status_reads = [path for path in opened if path.endswith("/status.md")]
    assert len(status_reads) == len(set(status_reads)) == len(finished) + 1


def _scheduler(root: pathlib.Path, state: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Set up *state* for the root's scheduler: none, a bundled one stopped or running, or a crontab job
    (``crontab-cd``: one written ``cd <root> && bash scripts/...``, beside a stopped bundled scheduler)."""
    if state.startswith("crontab"):
        monkeypatch.setenv("PGAI_CRONTAB_CMD", str(scheduled_crontab(root, changes_folder=state == "crontab-cd")))
        if state == "crontab-cd":
            board.write(root / "pseudocron.cfg", "*/2 * * * * scripts/wake.sh\n")
        return
    if state == "none":
        return
    board.write(root / "pseudocron.cfg", "*/2 * * * * scripts/wake.sh\n")
    if state == "running":
        stubs = scheduled_crontab(root).parent
        board.write(root / "pseudocron.env", f"PATH={stubs}\n")
        request.addfinalizer(board.release_held_locks)
        board.lock(
            root, "scheduler/pseudocron", board.record("pseudocron", str(os.getpid()), "scheduler", "none", None)
        )


def _waiting(root: pathlib.Path, kind: str) -> None:
    if kind == "queued task":
        board.task(_alpha(root), QUEUED_TASK, "BACKLOG", NOW - 30)
    else:
        board.write(_alpha(root) / "requirements/v0.1.0-first-page.md", "# x\n\n## Status\nopen\n\n## Goal\nx\n")


@pytest.mark.rule("BLOCK-16")
@pytest.mark.parametrize("kind", ["queued task", "intake file"])
@pytest.mark.parametrize("state", ["none", "stopped", "running", "crontab", "crontab-cd"])
def test_waiting_work_is_promised_to_the_next_wake_only_when_a_scheduler_fires_one(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, state: str, kind: str
) -> None:
    _scheduler(root, state, monkeypatch, request)
    _waiting(root, kind)
    before = _files(root)
    crontab = pathlib.Path(os.environ.get("PGAI_CRONTAB_CMD", root / "no-crontab"))
    crontab_before = crontab.read_bytes() if crontab.is_file() else None

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert _files(root) == before
    assert (crontab.read_bytes() if crontab.is_file() else None) == crontab_before
    wake_now = _command(root, "wake-now.sh", "--all")
    if state == "none":
        named = [_command(root, "install-crontab.sh"), _command(root, "install-pseudocron.sh"), wake_now]
    elif state == "stopped":
        start = f"PGAI_AGENT_KANBAN_ROOT_PATH={root} python3 {_command(root, 'pseudocron.py')}"
        named = ["not running", start, "docs/pseudocron.md", _command(root, "install-crontab.sh"), wake_now]
    else:
        named = ["none needed"]
    assert [text for text in named if text not in verdict.remedy] == []
    assert ("none needed" in verdict.remedy) == (state in ("running", "crontab", "crontab-cd"))
    assert ("scheduler" in verdict.remedy) == (state in ("none", "stopped"))


@pytest.mark.rule("BLOCK-16")
@pytest.mark.parametrize("state", ["stopped", "running"])
def test_a_working_task_whose_agent_exited_is_promised_the_sweep_only_when_a_wake_will_fire(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, state: str
) -> None:
    _scheduler(root, state, monkeypatch, request)
    board.task(_alpha(root), RUNNING_TASK, "WORKING", NOW - 120)
    record = board.record("wake-coder", board.DEAD_PID, "dispatch", RUNNING_TASK, None)
    board.write(root / "locks/task-liveness" / f"{RUNNING_TASK}.record", record)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("RUNNING", 3)
    assert "stale-active sweep" in verdict.remedy
    assert ("none needed" in verdict.remedy) == (state == "running")
    assert (_command(root, "pseudocron.py") in verdict.remedy) == (state == "stopped")


@pytest.mark.rule("BLOCK-16")
def test_a_project_with_nothing_waiting_is_told_to_queue_work_with_no_word_about_a_scheduler(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _scheduler(root, "stopped", monkeypatch, request)
    board.task(_alpha(root), QUEUED_TASK, "DONE", NOW - 30)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert verdict.remedy.startswith("none needed — queue new work")
    assert "scheduler" not in verdict.remedy


@pytest.mark.rule("BLOCK-16")
def test_one_report_over_many_projects_with_waiting_work_reads_the_scheduler_once(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"p{number}" for number in range(10)]
    board.projects_cfg(root, [(name, number, True) for number, name in enumerate(names, 1)])
    for number, name in enumerate(names):
        if number % 2:
            board.task(board.project(root, name), QUEUED_TASK, "BACKLOG", NOW - 30)
        else:
            board.write(board.project(root, name) / "requirements/v0.1.0-a.md", "# x\n\n## Status\nopen\n")
    reads: list[str] = []
    real = verdict_module.read_scheduler_path

    def counting_read(kanban_root: str):
        reads.append(kanban_root)
        return real(kanban_root)

    monkeypatch.setattr(verdict_module, "read_scheduler_path", counting_read)

    report = resolve_verdicts(root, names, now=NOW)

    assert [entry.verdict for entry in report.entries] == ["IDLE"] * 10
    assert all("no scheduler is set up" in entry.remedy for entry in report.entries)
    assert reads == [str(root)]


def _requirement(root: pathlib.Path, name: str, target: str | None = None) -> pathlib.Path:
    section = "" if target is None else f"\n## Target Version\n{target}\n"
    return board.write(_alpha(root) / "requirements" / name, f"# x\n\n## Status\nopen\n{section}")


def _label_project(root: pathlib.Path) -> None:
    board.write(root / "workflows/testing-only/workflow.cfg", "[capabilities]\nversion_semantics = label\n")
    board.project_cfg(_alpha(root), "workflow_type = testing-only\n")


@pytest.mark.rule("BLOCK-17")
def test_a_waiting_name_discovery_skips_is_named_with_the_rename_intake_proposes(root: pathlib.Path) -> None:
    requirement = _requirement(root, "v0.1.0.md", "v0.1.0")
    before = _files(root)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert _files(root) == before
    assert "requirements/v0.1.0.md" in verdict.cause and "semver-shape-required" in verdict.cause
    assert f"mv {requirement} {requirement.with_name('v0.1.0-request.md')}" in verdict.remedy
    assert "none needed" not in verdict.remedy and "picks it up" not in verdict.remedy
    requirement.rename(requirement.with_name("v0.1.0-request.md"))

    renamed = _verdict(root)

    assert renamed.cause == "no unfinished task exists, but requirements/v0.1.0-request.md is waiting in intake"
    assert "picks it up" in renamed.remedy


@pytest.mark.rule("BLOCK-17")
def test_a_skipped_name_is_named_once_beside_a_file_the_next_pm_wake_takes(root: pathlib.Path) -> None:
    bad = _requirement(root, "v1.2-bad.md")
    _requirement(root, "v0.2.0-login.md")

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert "requirements/v0.2.0-login.md is waiting in intake" in verdict.cause
    assert f"mv {bad} {bad.with_name('v1.2.0-bad.md')}" in verdict.remedy
    assert verdict.remedy.rstrip(".").endswith("the next PM wake then picks it up")


@pytest.mark.rule("BLOCK-17")
def test_a_skipped_name_at_a_released_version_is_named_for_its_name_alone(root: pathlib.Path) -> None:
    board.write(_alpha(root) / "release-state.md", "## Active RC\nnone\n\n## Last Released\nv0.1.0\n")
    requirement = _requirement(root, "v0.1.0.md", "v0.1.0")

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert verdict.cause.count("v0.1.0.md") == 1 and "last release" not in verdict.cause
    assert f"mv {requirement} {requirement.with_name('v0.1.0-request.md')}" in verdict.remedy
    assert "v0.1.1" not in verdict.line


@pytest.mark.rule("BLOCK-17")
@pytest.mark.parametrize("target", ["auto", "next-patch", None], ids=["auto", "next-patch", "absent"])
def test_a_waiting_file_with_no_label_on_a_label_project_is_named_with_no_command(
    root: pathlib.Path, target: str | None
) -> None:
    _label_project(root)
    _requirement(root, "v20260712-field-test.md", target)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert "requirements/v20260712-field-test.md" in verdict.cause and "holds no label" in verdict.cause
    assert "## Target Version" in verdict.remedy
    assert "mv " not in verdict.remedy and "picks it up" not in verdict.remedy


@pytest.mark.rule("BLOCK-17")
def test_a_labeled_file_on_a_label_project_reads_as_any_file_the_next_pm_wake_takes(root: pathlib.Path) -> None:
    _label_project(root)
    _requirement(root, "v20260712-field-test.md", "v20260712")

    verdict = _verdict(root)

    assert verdict.cause == "no unfinished task exists, but requirements/v20260712-field-test.md is waiting in intake"
    assert "picks it up" in verdict.remedy


@pytest.mark.rule("BLOCK-17")
@pytest.mark.parametrize("waiting", [20, 0])
def test_a_label_project_lists_its_requirements_once_and_not_at_all_with_none_waiting(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, waiting: int
) -> None:
    _label_project(root)
    for number in range(waiting):
        _requirement(root, f"v202607{number:02d}-field-test.md", "auto" if number % 2 else f"v202607{number:02d}")
    board.write(_alpha(root) / "bugs/BUG-0001-a-bug.md", "# BUG-0001-a-bug\n\n**Severity:** high\n\n## Status\nopen\n")
    calls: list[pathlib.Path] = []
    real = verdict_module.list_eligible_requirements

    def counting_listing(req_dir, *args, **kwargs):
        calls.append(req_dir)
        return real(req_dir, *args, **kwargs)

    monkeypatch.setattr(verdict_module, "list_eligible_requirements", counting_listing)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("IDLE", 2)
    assert len(calls) == (1 if waiting else 0)
    assert verdict.cause.count("holds no label") == waiting // 2


#: A project HALT as the release writes it: the time line, the provenance block, then the error contract.
_RELEASE_HALT = (
    "# HALT created by CM at 2026-01-15T12:00:00Z\n"
    "# halt-writer: cm-release\n"
    "# halt-reason: cm-release.trigger-4.pre-squash-hook-failed\n"
    "# halt-trigger: 4\n"
    "# error:   cm-release.trigger-4.pre-squash-hook-failed\n"
    "# message: The pre-squash hook exited 1.\n"
    "# remedy:  Fix the hook, then run the release again.\n"
    "# Resolution: Operator review required. See CM task status.md for full reason.\n"
)
#: A project HALT as the OVERWATCH runaway stop writes it, the operator's mark appended by halt.sh.
_RUNAWAY_HALT = (
    "# HALT created by the OVERWATCH runaway detector at 2026-01-15T12:00:00Z: rc-cycles passed its threshold\n"
    "# halt-writer: overwatch-runaway\n"
    "# halt-reason: 4 RCs opened in 1h\n"
    "# error:   overwatch.runaway.rc-cycles\n"
    "# message: OVERWATCH stopped project 'alpha' because it is running away: 4 RCs opened in 1h.\n"
    "# remedy:  /root/scripts/status.sh --project alpha\n"
    "# runaway-counter: rc-cycles\n"
    "# Resume: /root/scripts/unhalt.sh --project alpha\n"
    "# halt-operator: held by the operator since 2026-01-15T13:00:00Z; only the operator removes this HALT\n"
)


@pytest.mark.rule("BLOCK-18")
@pytest.mark.parametrize(
    ("body", "named", "halt_remedy"),
    [
        pytest.param(
            _RELEASE_HALT,
            ["cm-release.trigger-4.pre-squash-hook-failed", "The pre-squash hook exited 1."],
            "Fix the hook, then run the release again.",
            id="release",
        ),
        pytest.param(
            "# HALT created by CM at 2026-01-15T12:00:00Z\n# error: cm-release.trigger-9.tag-exists\n",
            ["cm-release.trigger-9.tag-exists"],
            None,
            id="key-without-message",
        ),
        pytest.param(
            _RELEASE_HALT.replace("exited 1.\n", "exited 1\n#   while squashing the RC.\n"),
            ["The pre-squash hook exited 1 while squashing the RC."],
            "Fix the hook, then run the release again.",
            id="message-of-two-lines",
        ),
        pytest.param(
            _RUNAWAY_HALT,
            ["overwatch.runaway.rc-cycles", "running away: 4 RCs opened in 1h."],
            "/root/scripts/status.sh --project alpha",
            id="runaway-held-by-the-operator",
        ),
    ],
)
def test_a_halt_carrying_its_error_lines_is_named_by_them_on_every_surface(
    root: pathlib.Path, body: str, named: list[str], halt_remedy: str | None
) -> None:
    halt = board.write(_alpha(root) / "HALT", body)

    verdict = _verdict(root)
    report = resolve_verdicts(root, ["alpha"], now=NOW)

    assert (verdict.verdict, verdict.exit_code) == ("HALTED", 5)
    assert [text for text in named if text not in verdict.cause] == []
    assert "HALT created by" not in verdict.cause and "\n" not in verdict.line
    unhalt = _command(root, "unhalt.sh", "--project", "alpha")
    assert verdict.remedy.endswith(unhalt)
    if halt_remedy is not None:
        assert verdict.remedy.startswith(halt_remedy)
    assert verdicts_json(report)["verdicts"][0]["line"] == verdict.line
    assert f"line={verdict.line}" in render_report_blocks(report).splitlines()
    assert halt.read_text(encoding="utf-8") == body


@pytest.mark.rule("BLOCK-18")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        pytest.param("", "no reason recorded in the HALT file", id="empty"),
        pytest.param("stopped for the weekend\n", "stopped for the weekend", id="one-free-line"),
        pytest.param(
            "# HALT created by HALT-AFTER promotion\n# halt-writer: halt-after-promotion\n# halt-reason: drained\n",
            "HALT created by HALT-AFTER promotion",
            id="halt-after-promotion",
        ),
    ],
)
def test_a_halt_without_error_lines_is_named_by_its_first_line(root: pathlib.Path, body: str, reason: str) -> None:
    board.write(_alpha(root) / "HALT", body)

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("HALTED", 5)
    assert f"{_alpha(root) / 'HALT'} is present ({reason}" in verdict.cause
    assert verdict.remedy.startswith("only the operator may remove a HALT file")


@pytest.mark.rule("BLOCK-18")
def test_a_repair_in_progress_still_names_the_cause_of_a_halt_with_error_lines(root: pathlib.Path) -> None:
    board.write(_alpha(root) / "HALT", _RELEASE_HALT)
    board.write(_alpha(root) / "overwatch/resolving.md", "lane: A\nattempt: 1\nversion: v1.2.3\n")

    verdict = _verdict(root)

    assert (verdict.verdict, verdict.exit_code) == ("HALTED", 5)
    assert verdict.cause.startswith("OVERWATCH resolving (lane A, attempt 1) for v1.2.3")
    assert "pre-squash" not in verdict.line
