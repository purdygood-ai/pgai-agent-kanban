"""
test_cm_scripted_run.py -- unit tests for pgai_agent_kanban.cm.scripted_run, the wake's own run of
a CM open-rc or release task.

Coverage:

  1. Commands: open-rc and release are built exactly as documented, with absolute paths, the same
     from any working directory; the DEEP-VERIFY freshness check goes ahead of release only when the
     project pushes -- a registered project whose push_to_remote is absent, blank or anything but
     false, never an unregistered one -- and pushes_to_remote() agrees with pp_push_policy for every
     value of the key.
  2. Log rotation: an existing logs/<op>.log moves to <name>.previous-RUN-<n>, n the first free
     number from 1, before a run writes the log; nothing is overwritten.
  3. Running: stub scripts receive the documented argv; the run's status is the operation
     script's (127 for a missing one); a failing freshness check neither stops the release nor
     becomes its status; progress.log gets start, command, exit and outcome lines in that order;
     release.sh alone gets PGAI_CM_SCRIPTED_RELEASE_TASK naming the task.
  4. The outcome table: 0 and 6 DONE, 4 and 5 confirm WAITING / WONT-DO, 7 BLOCKED for the operator
     with the HALT file's triple and an agent_unclassified Block Record owned by CM; 9 BLOCKED with
     the approval-gate refusal, its Next Recommended Step that refusal's remedy word for word (read
     from the log, else built by approval_gate.gate_refusal with the reset.sh step); 124 timeout and
     every other exit diagnose, with status.md byte-identical.
  5. Summary, Model, Artifacts and Next Recommended Step as recorded, including push-result lines,
     a Push Lag Event and a failed freshness check under a push lane.
  6. The CLI: by-path ``record`` prints its key=value lines; a refused input exits 2 with the
     dual-channel block and writes nothing.
  7. tokens.json: by-path ``tokens`` writes exactly the scripted record (total_cost_usd a float) in
     the fixture's scripted shape; a diagnosis call merged by token_capture.sh, the wake's provider
     path, adds a second dispatches entry with the real provider and invocations 2, the script
     entry first and unchanged, for a captured, a failed and a codex call; a record it cannot write
     is one warning and exit 1.

Every kanban root is a throwaway directory under tmp_path, and the stub scripts live in it.
"""

from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban import task_status as ts  # noqa: E402
from pgai_agent_kanban.cm import approval_gate  # noqa: E402
from pgai_agent_kanban.cm import scripted_run as sr  # noqa: E402
from pgai_agent_kanban.lib.error_contract import parse_error_contract  # noqa: E402
from pgai_agent_kanban.overwatch.block_record import load_block_record  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402
from tests.fixtures.tokens_json_shapes import (  # noqa: E402
    FAILED_CALL,
    flat_call,
    per_model_call,
    write_scripted_shape,
    write_scripted_then_diagnosed_shape,
)

_MODULE_FILE = _TEAM_DIR / "pgai_agent_kanban" / "cm" / "scripted_run.py"
_TOKEN_CAPTURE_SH = _TEAM_DIR / "scripts" / "lib" / "token_capture.sh"
_PROJECT = "scripted-unit"
_VERSION = "v4.5.0"
_TASK = {"open-rc": "CM-20260101-001-open-rc-4-5-0", "release": "CM-20260101-009-release-4-5-0"}

_README = """# Task: CM {op}

## Task ID
{task}

## Role
CM

## Workflow Type
release

## Constraints
- cm_operation: {op}

## Release Version
{version}
"""

_STATUS = """# Status

## Task
{task}

## Participant
Claude

## Role
CM

## Model
claude-test-model

## State
{state}

## Summary
Promoted from WAITING to BACKLOG by wake script: prerequisites satisfied.

## Artifacts
none

## Blockers
none

## Needs Human
no

## Next Recommended Step
Claude should read task README.md and begin work.

## Instruction Conflicts
none
"""

_HALT = """# HALT created by CM at 2026-01-01T00:00:00Z
# halt-writer: cm-release
# halt-reason: cm-release.trigger-11.fidelity-divergence
# halt-trigger: 11
# error:   cm-release.trigger-11.fidelity-divergence
# message: Trigger 11: ai_main diverged from ai_rc/v4.5.0 after the squash;
# the release was not tagged.
# remedy:  git -C /srv/dev diff ai_rc/v4.5.0 ai_main
# Resolution: Operator review required. See CM task status.md for full reason.
"""


def _executable(path: pathlib.Path, body: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _stub(root: pathlib.Path, rel: str, exit_code: int, output: str = "") -> pathlib.Path:
    """A stub script under *root* that records its argv and cwd, prints *output* and exits *exit_code*."""
    record = root / "calls.log"
    body = f'printf "%s|%s\\n" "$PWD" "$0 $*" >> "{record}"\n'
    if output:
        body += f"cat <<'OUT'\n{output}\nOUT\n"
    body += f"exit {exit_code}\n"
    return _executable(root / "scripts" / rel, body)


def _calls(root: pathlib.Path) -> list[tuple[str, str]]:
    path = root / "calls.log"
    if not path.is_file():
        return []
    return [tuple(line.split("|", 1)) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def kanban(tmp_path, monkeypatch):
    """A throwaway kanban root with one project; the environment points at it."""
    root = tmp_path / "kanban root"
    project_root = root / "projects" / _PROJECT
    (project_root / "tasks").mkdir(parents=True)
    (project_root / "project.cfg").write_text("[project]\nbranch_prefix = ai_\npush_to_remote = false\n")
    (project_root / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{_VERSION}\n\n## RC Opened At\n2026-01-01T00:00:00+00:00\n\n"
        "## RC Opened By Task\nCM-20260101-001-open-rc-4-5-0\n"
    )
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    return root


def _task(root: pathlib.Path, op: str, *, state: str = "WORKING", version: str = _VERSION) -> sr.ScriptedTask:
    task_dir = root / "projects" / _PROJECT / "tasks" / _TASK[op]
    (task_dir / "logs").mkdir(parents=True, exist_ok=True)
    (task_dir / "README.md").write_text(_README.format(op=op, task=_TASK[op], version=version))
    (task_dir / "status.md").write_text(_STATUS.format(task=_TASK[op], state=state))
    return sr.load_task(root, _PROJECT, _TASK[op], op)


def _register(root: pathlib.Path, push_line: str | None) -> None:
    """Register the project in projects.cfg with a dev_tree_path, so the push-decision resolver
    reads its push_to_remote; *push_line* is the whole key line, or None to omit the key."""
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority = 1\n")
    dev = root / "dev-tree"
    dev.mkdir(exist_ok=True)
    key = f"{push_line}\n" if push_line is not None else ""
    (root / "projects" / _PROJECT / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\ndev_tree_path = {dev}\n{key}"
    )


def _push_lane(root: pathlib.Path) -> None:
    _register(root, "push_to_remote = true")


def _section(task: sr.ScriptedTask, heading: str) -> str:
    return ts.section_value(task.status_file.read_text(encoding="utf-8"), heading)


def _body(task: sr.ScriptedTask, heading: str) -> str:
    return ts.read_section(task.status_file.read_text(encoding="utf-8"), heading) or ""


def _progress_lines(task: sr.ScriptedTask) -> list[str]:
    return [line.split(" ", 1)[1] for line in task.progress_log.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------------------
# 1. Commands
# ---------------------------------------------------------------------------


def test_open_rc_command_is_the_absolute_script_with_the_documented_argument_order(kanban):
    task = _task(kanban, "open-rc")
    (command,) = sr.build_commands(task)
    assert command.argv == (
        str(kanban.resolve() / "scripts" / "cm" / "open-rc.sh"),
        "--project",
        _PROJECT,
        "--detailed-exit",
        _VERSION,
        _TASK["open-rc"],
    )
    assert pathlib.Path(command.argv[0]).is_absolute()


@pytest.mark.parametrize("cfg", ["push_to_remote = false\n", "", "push_to_remote = yes\n"])
def test_release_without_push_to_remote_true_runs_release_alone(kanban, cfg):
    (kanban / "projects" / _PROJECT / "project.cfg").write_text("[project]\nbranch_prefix = ai_\n" + cfg)
    task = _task(kanban, "release")
    assert [c.argv for c in sr.build_commands(task)] == [
        (str(kanban.resolve() / "scripts" / "cm" / "release.sh"), "--project", _PROJECT, "--detailed-exit")
    ]


def test_release_under_push_to_remote_true_runs_the_freshness_check_first(kanban):
    _push_lane(kanban)
    task = _task(kanban, "release")
    freshness, release = sr.build_commands(task)
    scripts = kanban.resolve() / "scripts"
    assert freshness.argv == (
        str(scripts / "deep-verify-freshness-check.sh"),
        "--project",
        _PROJECT,
        "--version",
        _VERSION,
    )
    assert release.argv == (str(scripts / "cm" / "release.sh"), "--project", _PROJECT, "--detailed-exit")


def test_release_for_a_project_that_omits_push_to_remote_runs_the_freshness_check_first(kanban):
    _register(kanban, None)
    task = _task(kanban, "release")
    _stub(kanban, "cm/release.sh", 0)
    assert [c.name for c in sr.build_commands(task)] == [sr.FRESHNESS_NAME, "release"]
    summary = sr.record_outcome(task, 0).summary
    assert "DEEP-VERIFY freshness check: no result in the log." in summary


_PUSH_KEY_CASES = {
    "absent": None,
    "blank": "push_to_remote =",
    "true": "push_to_remote = true",
    "false": "push_to_remote = false",
    "unrecognised": "push_to_remote = sometimes",
}


@pytest.mark.parametrize("registered", [True, False], ids=["registered", "unregistered"])
@pytest.mark.parametrize("push_line", list(_PUSH_KEY_CASES.values()), ids=list(_PUSH_KEY_CASES))
def test_pushes_to_remote_agrees_with_pp_push_policy(kanban, tmp_path, push_line, registered):
    _register(kanban, push_line)
    if not registered:
        (kanban / "projects.cfg").write_text("[project:other-project]\npriority = 1\n")
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(kanban),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
        },
    )
    done = subprocess.run(
        ["bash", "-c", f'source scripts/lib/project_paths.sh && pp_push_policy {_PROJECT} "[site]" >/dev/null; '
         'echo "$PP_PUSH_TO_REMOTE"'],
        cwd=_TEAM_DIR, env=env, capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    expected = registered and push_line != "push_to_remote = false"
    assert done.stdout.strip() == ("true" if expected else "false")
    assert sr.pushes_to_remote(kanban, _PROJECT) is expected


def test_commands_cli_prints_the_same_absolute_commands_from_any_working_directory(kanban, tmp_path):
    _push_lane(kanban)
    task = _task(kanban, "release")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(_MODULE_FILE), "commands", "--kanban-root", str(kanban), "--project", _PROJECT,
         "--task-id", task.task_id, "--operation", "release"],
        cwd=elsewhere, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [c.line for c in sr.build_commands(task)]


# ---------------------------------------------------------------------------
# 2. Log rotation
# ---------------------------------------------------------------------------


def test_rotate_log_moves_an_existing_log_to_the_first_free_previous_run_number(tmp_path):
    log = tmp_path / "release.log"
    assert sr.rotate_log(log) is None
    log.write_text("first run\n")
    (tmp_path / "release.log.previous-RUN-1").write_text("older\n")
    (tmp_path / "release.log.previous-RUN-3").write_text("oldest kept\n")
    dest = sr.rotate_log(log)
    assert dest == tmp_path / "release.log.previous-RUN-2"
    assert dest.read_text() == "first run\n"
    assert not log.exists()
    assert (tmp_path / "release.log.previous-RUN-1").read_text() == "older\n"
    assert (tmp_path / "release.log.previous-RUN-3").read_text() == "oldest kept\n"


def test_a_run_rotates_the_earlier_log_before_writing_its_own(kanban):
    task = _task(kanban, "open-rc")
    _stub(kanban, "cm/open-rc.sh", 0, "second run output")
    task.log_path.write_text("first run output\n")
    assert sr.run_commands(task) == 0
    assert (task.log_path.parent / "open-rc.log.previous-RUN-1").read_text() == "first run output\n"
    assert "second run output" in task.log_path.read_text()
    assert "first run output" not in task.log_path.read_text()


# ---------------------------------------------------------------------------
# 3. Running
# ---------------------------------------------------------------------------


def test_run_passes_the_documented_argv_and_returns_the_script_status(kanban, tmp_path, monkeypatch):
    task = _task(kanban, "open-rc")
    script = _stub(kanban, "cm/open-rc.sh", 8, "[cm-open-rc] another RC is open")
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert sr.run_commands(task) == 8
    assert _calls(kanban) == [
        (str(elsewhere), f"{script.resolve()} --project {_PROJECT} --detailed-exit {_VERSION} {_TASK['open-rc']}")
    ]
    log = task.log_path.read_text()
    assert "[cm-open-rc] another RC is open" in log
    assert log.rstrip().endswith("[scripted-run] open-rc exit=8")


def test_a_missing_script_runs_as_exit_127(kanban):
    task = _task(kanban, "release")
    assert sr.run_commands(task) == 127
    assert "not found" in task.log_path.read_text()


def test_a_failing_freshness_check_neither_stops_the_release_nor_becomes_its_status(kanban):
    _push_lane(kanban)
    task = _task(kanban, "release")
    _stub(kanban, "deep-verify-freshness-check.sh", 1, "deep-verify: no record for scripted-unit")
    _stub(kanban, "cm/release.sh", 0, "[cm-release] shipped")
    assert sr.run_commands(task) == 0
    scripts = kanban.resolve() / "scripts"
    assert [call[1] for call in _calls(kanban)] == [
        f"{scripts}/deep-verify-freshness-check.sh --project {_PROJECT} --version {_VERSION}",
        f"{scripts}/cm/release.sh --project {_PROJECT} --detailed-exit",
    ]
    result = sr.record_outcome(task, 0)
    assert result.state == "DONE"
    assert "DEEP-VERIFY freshness check failed (exit 1): deep-verify: no record for scripted-unit" in result.summary


def test_release_alone_is_told_its_task_through_the_environment(kanban):
    _push_lane(kanban)
    task = _task(kanban, "release")
    seen = 'echo "$(basename "$0") task=${PGAI_CM_SCRIPTED_RELEASE_TASK:-unset}"\nexit 0\n'
    _executable(kanban / "scripts" / "deep-verify-freshness-check.sh", seen)
    _executable(kanban / "scripts" / "cm" / "release.sh", seen)
    assert sr.run_commands(task) == 0
    log = task.log_path.read_text()
    assert "deep-verify-freshness-check.sh task=unset" in log
    assert f"release.sh task={task.task_id}" in log


def test_progress_log_gets_start_command_exit_and_outcome_lines_in_order(kanban):
    task = _task(kanban, "release")
    _stub(kanban, "cm/release.sh", 0)
    sr.record_outcome(task, sr.run_commands(task))
    lines = _progress_lines(task)
    assert [line.split(":", 1)[0].split(" ", 1)[0] for line in lines] == ["scripted", "command", "exit", "outcome"]
    assert lines[0].startswith(f"scripted run started: release {_VERSION} for task {task.task_id}")
    assert lines[1] == f"command: {sr.build_commands(task)[-1].line}"
    assert lines[2] == "exit: release exited 0"
    assert lines[3].startswith("outcome: DONE recorded")


# ---------------------------------------------------------------------------
# 4. The outcome table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exit_code", "state", "expected"),
    [
        (0, "WORKING", ("recorded", "DONE")),
        (6, "WORKING", ("recorded", "DONE")),
        (7, "WORKING", ("recorded", "BLOCKED")),
        (9, "WORKING", ("recorded", "BLOCKED")),
        (4, "WAITING", ("recorded", "WAITING")),
        (5, "WONT-DO", ("recorded", "WONT-DO")),
        (4, "WORKING", ("diagnose", None)),
        (5, "WORKING", ("diagnose", None)),
        (124, "WORKING", ("timeout", None)),
        (1, "WORKING", ("diagnose", None)),
        (2, "WORKING", ("diagnose", None)),
        (3, "WORKING", ("diagnose", None)),
        (8, "WORKING", ("diagnose", None)),
        (127, "WORKING", ("diagnose", None)),
    ],
)
def test_classify_exit_follows_the_outcome_table(exit_code, state, expected):
    outcome, recorded, _reason = sr.classify_exit(exit_code, state)
    assert (outcome, recorded) == expected


def test_exit_0_open_rc_records_done_with_the_scripted_summary_and_model(kanban):
    task = _task(kanban, "open-rc")
    result = sr.record_outcome(task, 0)
    assert (result.outcome, result.state) == ("recorded", "DONE")
    assert _section(task, "State") == "DONE"
    assert _section(task, "Needs Human") == "no"
    assert _section(task, "Blockers") == "none"
    assert _section(task, "Model") == "none (scripted)"
    summary = _body(task, "Summary")
    assert summary.startswith("Agent: CM (scripted by the wake), Model: none.")
    assert f"`{sr.build_commands(task)[0].line}`: exit 0" in summary
    assert f"RC branch ai_rc/{_VERSION}" in summary
    assert "Log: logs/open-rc.log." in summary
    assert "logs/open-rc.log (cm/open-rc.sh output, exit 0)" in _body(task, "Artifacts")
    assert "may proceed" in _body(task, "Next Recommended Step")
    assert "## Block Record" not in task.status_file.read_text()


def test_exit_0_release_names_the_tag(kanban):
    task = _task(kanban, "release")
    result = sr.record_outcome(task, 0)
    assert f"Released {_VERSION} as tag ai_{_VERSION}." in result.summary


def test_exit_6_records_done_naming_the_inbox_entry(kanban):
    task = _task(kanban, "release")
    task.log_path.write_text(
        "error:   cm-release.trigger-7.tag-exists-on-remote\n"
        "message: Trigger 7: tag ai_v4.5.0 already exists on origin. Operator inbox entry: INBOX-0042.\n"
    )
    result = sr.record_outcome(task, 6)
    assert (result.state, result.inbox_entry) == ("DONE", "INBOX-0042")
    assert "Operator inbox entry: INBOX-0042." in _body(task, "Summary")
    assert _section(task, "State") == "DONE"


@pytest.mark.parametrize(("exit_code", "state"), [(4, "WAITING"), (5, "WONT-DO")])
def test_exits_4_and_5_confirm_the_state_the_script_set(kanban, exit_code, state):
    task = _task(kanban, "release", state=state)
    result = sr.record_outcome(task, exit_code)
    assert (result.outcome, result.state) == ("recorded", state)
    assert _section(task, "State") == state
    assert _body(task, "Summary").startswith(sr.AGENT_LINE)
    assert _section(task, "Model") == "none (scripted)"


def test_exit_7_blocks_for_the_operator_with_the_halt_file_triple(kanban):
    task = _task(kanban, "release")
    task.halt_file.write_text(_HALT)
    task.log_path.write_text("[cm-release] HALT\n[cm-release] Operator inbox: INBOX-0007 records this stop.\n")
    result = sr.record_outcome(task, 7)
    assert (result.outcome, result.state) == ("recorded", "BLOCKED")
    assert _section(task, "State") == "BLOCKED"
    assert _section(task, "Needs Human") == "yes"
    assert _section(task, "Blocked By Agent") == "HUMAN"
    blockers = parse_error_contract(_body(task, "Blockers"))
    assert blockers == {
        "error": "cm-release.trigger-11.fidelity-divergence",
        "message": "Trigger 11: ai_main diverged from ai_rc/v4.5.0 after the squash; the release was not tagged.",
        "remedy": "git -C /srv/dev diff ai_rc/v4.5.0 ai_main",
    }
    record = load_block_record(task.status_file)
    assert (record.reason_code, record.owner_role) == ("agent_unclassified", "CM")
    assert "INBOX-0007" in _body(task, "Summary")
    assert "git -C /srv/dev diff ai_rc/v4.5.0 ai_main" in _body(task, "Next Recommended Step")
    assert "unhalt.sh" in _body(task, "Next Recommended Step")
    # No inbox entry is written: the one the HALT wrote is the operator's notice.
    assert not (kanban / "projects" / _PROJECT / "operator-inbox.md").exists()


def test_exit_7_without_a_halt_file_reads_the_triple_from_the_log(kanban):
    task = _task(kanban, "release")
    task.log_path.write_text(
        "[cm-release] HALT\nerror:   cm-release.trigger-4.pre-squash-hook\nmessage: The pre-squash hook failed.\n"
        "remedy:  cat /srv/hooks/pre-squash.log\n[cm-release] HALT file created: /x/HALT\n"
    )
    sr.record_outcome(task, 7)
    blockers = _body(task, "Blockers")
    assert parse_error_contract(blockers)["error"] == "cm-release.trigger-4.pre-squash-hook"
    assert "logs/release.log" in blockers


def test_exit_9_blocks_for_the_operator_with_the_approval_gate_refusal_from_the_log(kanban):
    task = _task(kanban, "release")
    task.log_path.write_text(
        "[Step 4a2] Checking v4.5.0's approval gate...\n"
        "error:   cm-release.approval-gate-not-done\n"
        "message: v4.5.0 is not released: its approval gate is not DONE (HUMAN-APPROVE-v4.5.0-012:WONT-DO).\n"
        "remedy:  /srv/kanban/scripts/cm/cancel-rc.sh --project demo --key v4.5.0\n"
        "[scripted-run] release exit=9\n"
    )
    result = sr.record_outcome(task, sr.EXIT_APPROVAL_GATE)
    assert (result.outcome, result.state) == ("recorded", "BLOCKED")
    assert _section(task, "State") == "BLOCKED"
    assert _section(task, "Needs Human") == "yes"
    assert _section(task, "Blocked By Agent") == "HUMAN"
    assert parse_error_contract(_body(task, "Blockers")) == {
        "error": "cm-release.approval-gate-not-done",
        "message": "v4.5.0 is not released: its approval gate is not DONE (HUMAN-APPROVE-v4.5.0-012:WONT-DO).",
        "remedy": "/srv/kanban/scripts/cm/cancel-rc.sh --project demo --key v4.5.0",
    }
    assert "cm-release.approval-gate-not-done" in _body(task, "Blocked Reason")
    record = load_block_record(task.status_file)
    assert (record.reason_code, record.owner_role) == ("agent_unclassified", "CM")
    assert "approval gate is not DONE" in _body(task, "Summary")
    assert "cancel-rc.sh --project demo --key v4.5.0" in _body(task, "Next Recommended Step")
    assert "HALT file" not in _body(task, "Artifacts")
    assert not task.halt_file.exists()


def test_exit_9_next_step_is_the_logged_remedy_word_for_word(kanban):
    task = _task(kanban, "release")
    remedy = (
        "To approve: /srv/kanban/scripts/close.sh --project demo --key HUMAN-APPROVE-v4.5.0-012, then return the "
        f"release task to the queue with /srv/kanban/scripts/reset.sh --project demo --key {task.task_id}, and the "
        "wake runs the release. To abandon the release instead: /srv/kanban/scripts/cm/cancel-rc.sh --project demo "
        "--key v4.5.0"
    )
    task.log_path.write_text(
        "error:   cm-release.approval-gate-not-done\n"
        "message: v4.5.0 is not released: its approval gate is not DONE (HUMAN-APPROVE-v4.5.0-012:BACKLOG).\n"
        f"remedy:  {remedy}\n"
        "[scripted-run] release exit=9\n"
    )
    sr.record_outcome(task, sr.EXIT_APPROVAL_GATE)
    assert parse_error_contract(_body(task, "Blockers"))["remedy"] == remedy
    assert _body(task, "Next Recommended Step").strip() == f"Operator: {remedy}"


def test_exit_9_without_a_refusal_in_the_log_builds_the_same_remedy_from_the_gate(kanban):
    task = _task(kanban, "release")
    gate = kanban / "projects" / _PROJECT / "tasks" / "HUMAN-APPROVE-v4.5.0-003"
    gate.mkdir(parents=True)
    (gate / "README.md").write_text("# Task\n\n## RC Open Task\nCM-20260101-001-open-rc-4-5-0\n")
    (gate / "status.md").write_text("# Status\n\n## State\nBACKLOG\n")
    task.log_path.write_text("[scripted-run] release exit=9\n")
    sr.record_outcome(task, sr.EXIT_APPROVAL_GATE)
    root = kanban.resolve()
    _error, _message, remedy = approval_gate.gate_refusal(
        approval_gate.ApprovalGateCheck(gates=[("HUMAN-APPROVE-v4.5.0-003", "BACKLOG")]),
        _VERSION,
        f"ai_rc/{_VERSION}",
        "ai_main",
        kanban_root=root,
        project=_PROJECT,
        after_approval=approval_gate.requeue_step(root, _PROJECT, task.task_id),
    )
    assert _body(task, "Next Recommended Step").strip() == f"Operator: {remedy}"
    assert f"scripts/reset.sh --project {_PROJECT} --key {task.task_id}" in remedy
    assert "release.sh --project" not in remedy


def test_exit_9_without_a_refusal_in_the_log_still_blocks_naming_the_log(kanban):
    task = _task(kanban, "release")
    task.log_path.write_text("[scripted-run] release exit=9\n")
    sr.record_outcome(task, sr.EXIT_APPROVAL_GATE)
    assert _section(task, "State") == "BLOCKED"
    assert "logs/release.log" in _body(task, "Blockers")
    assert "unreadable" in _body(task, "Blocked Reason")


@pytest.mark.parametrize("exit_code", [124, 1, 2, 8, 127, 99])
def test_timeout_and_diagnose_exits_write_no_state(kanban, exit_code):
    task = _task(kanban, "release")
    before = task.status_file.read_bytes()
    result = sr.record_outcome(task, exit_code)
    assert result.state is None
    assert result.outcome == ("timeout" if exit_code == 124 else "diagnose")
    assert task.status_file.read_bytes() == before
    assert _progress_lines(task)[-1].startswith(f"outcome: {result.outcome}")


@pytest.mark.parametrize("exit_code", [4, 5])
def test_exits_4_and_5_without_the_script_state_are_diagnosed(kanban, exit_code):
    task = _task(kanban, "release", state="WORKING")
    before = task.status_file.read_bytes()
    result = sr.record_outcome(task, exit_code)
    assert (result.outcome, result.state) == ("diagnose", None)
    assert "WORKING" in result.reason
    assert task.status_file.read_bytes() == before


# ---------------------------------------------------------------------------
# 5. Push lanes
# ---------------------------------------------------------------------------


def test_push_lane_summary_names_push_results_and_the_push_lag_event(kanban):
    _push_lane(kanban)
    task = _task(kanban, "release")
    state = task.release_state
    state.write_text(
        state.read_text()
        + "\n## Push Lag Event\nTimestamp: 2026-01-01T00:00:00Z\nVersion: v4.5.0\nRemote: origin\n"
        + "\n## Push Lag Event\nTimestamp: 2025-01-01T00:00:00Z\nVersion: v4.4.0\nRemote: origin\n"
    )
    _stub(kanban, "deep-verify-freshness-check.sh", 0)
    _stub(
        kanban,
        "cm/release.sh",
        0,
        "[cm-release push-result] target=ai_main rc=v4.5.0 outcome=PUSHED outcome_code=0\n"
        "[cm-release push-result] target=tags rc=v4.5.0 outcome=REFUSED outcome_code=1",
    )
    summary = sr.record_outcome(task, sr.run_commands(task)).summary
    assert "DEEP-VERIFY freshness check passed (exit 0)." in summary
    assert "`[cm-release push-result] target=ai_main rc=v4.5.0 outcome=PUSHED outcome_code=0`" in summary
    assert "`[cm-release push-result] target=tags rc=v4.5.0 outcome=REFUSED outcome_code=1`" in summary
    assert "Push Lag Event: Timestamp: 2026-01-01T00:00:00Z; Version: v4.5.0; Remote: origin." in summary
    assert "v4.4.0" not in summary


# ---------------------------------------------------------------------------
# 6. The CLI
# ---------------------------------------------------------------------------


def _cli(kanban: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [sys.executable, str(_MODULE_FILE), *args], cwd=kanban.parent, env=env, capture_output=True, text=True
    )


def test_record_cli_prints_its_outcome_lines(kanban):
    task = _task(kanban, "open-rc")
    done = _cli(kanban, "record", "--project", _PROJECT, "--task-id", task.task_id, "--operation", "open-rc",
                "--exit-code", "8")  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[:3] == ["outcome=diagnose", "state=none", "inbox_entry=none"]
    assert done.stdout.splitlines()[3].startswith("reason=exit 8")


def test_a_missing_release_version_is_refused_dual_channel_and_nothing_is_run(kanban):
    task = _task(kanban, "open-rc")
    (task.task_dir / "README.md").write_text(_README.format(op="open-rc", task=task.task_id, version="none"))
    _stub(kanban, "cm/open-rc.sh", 0)
    done = _cli(kanban, "run", "--project", _PROJECT, "--task-id", task.task_id, "--operation", "open-rc")
    assert done.returncode == 2
    contract = parse_error_contract(done.stderr)
    assert contract["error"] == "scripted_run.version_missing"
    assert "<" not in contract["remedy"]
    assert _calls(kanban) == []
    assert not task.log_path.exists()


def test_a_missing_task_folder_is_refused_dual_channel(kanban):
    done = _cli(kanban, "record", "--project", _PROJECT, "--task-id", "CM-20260101-404-missing",
                "--operation", "release", "--exit-code", "0")  # fmt: skip
    assert done.returncode == 2
    assert parse_error_contract(done.stderr)["error"] == "scripted_run.task_missing"


# ---------------------------------------------------------------------------
# 7. tokens.json
# ---------------------------------------------------------------------------

_NULL_PART = dict.fromkeys(("turns", "input", "output", "cache_read", "cache_write_5m", "cache_write_1h", "cost_usd"))


def _tokens_cli(kanban: pathlib.Path, task: sr.ScriptedTask, *extra: str) -> subprocess.CompletedProcess:
    return _cli(kanban, "tokens", "--project", _PROJECT, "--task-id", task.task_id, "--operation", task.operation,
                *extra)  # fmt: skip


@pytest.mark.parametrize(("exit_code", "killed"), [(8, False), (124, True)])
def test_tokens_cli_writes_exactly_the_scripted_record_in_the_fixtures_shape(kanban, tmp_path, exit_code, killed):
    task = _task(kanban, "release")
    extra = ["--killed"] if killed else []
    done = _tokens_cli(kanban, task, "--elapsed-seconds", "42", "--exit-code", str(exit_code), *extra)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

    text = task.tokens_json.read_text(encoding="utf-8")
    written = json.loads(text)
    assert written == {
        "provider": "script",
        "agent": "cm",
        "rc_version": _VERSION,
        "invocations": 1,
        "elapsed_seconds": 42,
        "timestamp": written["timestamp"],
        "total_cost_usd": 0.0,
        "model_usage": {},
        "dispatches": [
            {
                "session_id": None,
                "provider": "script",
                "exit_code": exit_code,
                "killed": killed,
                "elapsed_seconds": 42,
                "cost_source": "none",
                "wrapper": _NULL_PART,
                "role_agent": _NULL_PART,
                "other_agents": _NULL_PART,
            }
        ],
    }
    assert isinstance(written["total_cost_usd"], float) and '"total_cost_usd": 0.0,' in text
    shape = write_scripted_shape(
        tmp_path / "shape" / "tokens.json",
        rc_version=_VERSION,
        elapsed_seconds=42,
        exit_code=exit_code,
        now=written["timestamp"],
    )
    assert {**shape, "dispatches": [{**shape["dispatches"][0], "killed": killed}]} == written


def test_a_diagnosis_call_merged_by_the_wakes_provider_path_follows_the_script_entry(kanban, tmp_path):
    task = _task(kanban, "open-rc")
    assert _tokens_cli(kanban, task, "--elapsed-seconds", "30", "--exit-code", "8").returncode == 0
    script_entry = json.loads(task.tokens_json.read_text(encoding="utf-8"))["dispatches"][0]

    usage = json.dumps(per_model_call())
    merge = (
        f"token_capture_merge_into_task_artifacts '{usage}' '{task.tokens_json.parent}' claude-sonnet-4-6 "
        f"claude cm 30 {_VERSION} '' diagnosis-session 0\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "temp")
    done = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nsource "{_TOKEN_CAPTURE_SH}"\n{merge}'],
        cwd=kanban.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, ""), done.stderr

    merged = json.loads(task.tokens_json.read_text(encoding="utf-8"))
    assert (merged["provider"], merged["agent"], merged["invocations"]) == ("claude", "cm", 2)
    assert merged["dispatches"][0] == script_entry
    assert [entry["provider"] for entry in merged["dispatches"]] == ["script", "claude"]
    assert merged["dispatches"][1]["session_id"] == "diagnosis-session"
    assert merged == write_scripted_then_diagnosed_shape(
        tmp_path / "shape" / "tokens.json", rc_version=_VERSION, script_exit_code=8, now=merged["timestamp"]
    )


@pytest.mark.parametrize(
    ("diagnosis", "provider", "cost"),
    [(per_model_call(cost_usd=0.25), "claude", 0.25), (FAILED_CALL, "claude", 0.0), (flat_call(), "codex", None)],
    ids=["captured", "failed", "codex"],
)
def test_the_diagnosed_shape_keeps_the_script_entry_first_and_counts_two_invocations(
    tmp_path, diagnosis, provider, cost
):
    scripted = write_scripted_shape(tmp_path / "scripted" / "tokens.json", exit_code=1)
    diagnosed = write_scripted_then_diagnosed_shape(
        tmp_path / "diagnosed" / "tokens.json", diagnosis, provider=provider
    )

    assert diagnosed["dispatches"][0] == scripted["dispatches"][0]
    assert [entry["provider"] for entry in diagnosed["dispatches"]] == ["script", provider]
    assert (diagnosed["provider"], diagnosed["agent"], diagnosed["invocations"]) == (provider, "cm", 2)
    assert diagnosed["elapsed_seconds"] == 60
    assert diagnosed.get("total_cost_usd") == cost


def test_tokens_cli_that_cannot_write_the_record_warns_once_and_exits_1(kanban):
    task = _task(kanban, "release")
    task.tokens_json.parent.write_text("a file where the artifacts folder goes\n", encoding="utf-8")
    done = _tokens_cli(kanban, task, "--elapsed-seconds", "5", "--exit-code", "0")
    assert done.returncode == 1
    assert done.stdout == ""
    (line,) = done.stderr.splitlines()
    assert line.startswith(f"scripted_run: WARNING: cannot write {task.tokens_json}")
