"""
test_wake_cm_role_reminder.py
=============================
The CM reminder the wake prompt carries (wd_role_reminder in
team/scripts/lib/wake_driver_prep.sh) follows the task README's
cm_operation line: release (or no line at all) states release.sh's
exit-code contract instead of the refusals the release no longer makes;
open-rc names its own prerequisites and log; a diagnosis dispatch gets a
reminder of its own; every other operation gets the shared DONE sentence
alone.

Coverage:
  - Exit 4 tells CM to leave the release task WAITING (verification
    requeued, or still pending after the RC's one requeue) and not to re-run
    release.sh in the same session; exit 5 says the RC was cancelled and
    rebundled and the task is WONT-DO; exit 6 says one inbox entry names the
    remote tag, with no BLOCKED and no HALT; a refused push that exits 0
    with a Push Lag Event is a ship.
  - The refusal clause names no TESTER state, squash conflict, push
    failure or remote tag.
  - wd_prepare_task, run for a CM task with its collaborators stubbed,
    puts exactly that reminder in role_reminder when the README names no
    operation or names release.
  - An open-rc task's reminder opens with the shared sentence, names the
    HALT / HALT-AFTER check at both scopes, Active RC none, the Release
    Version floor, the open-rc.sh command and logs/open-rc.log, says any
    non-zero exit is BLOCKED with the exact error, names no HALT exit or
    HALT procedure, and carries no release exit text.
  - The diagnosis reminder says no operation script is run and that the
    diagnosis is done once the state CM.md gives the recorded exit is
    written with its cause, and never says a script was invoked.
  - cancel-rc, open_doc, finalize and an unrecognized operation get the
    shared sentence and nothing else.
  - wd_prepare_task reads the task README's Role, Assigned Agent, Force
    Model, Model Override and Constraints in one section-reader start, and
    resolves from it what one read per field resolved.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import textwrap

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.section_reader_starts import install_start_log, section_reader_starts

# This file lives at team/tests/unit/; team/ is three parents up.
_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent
_LIB = _TEAM_DIR / "scripts" / "lib"
# provenance-allowlist: synthetic fixture task ID (test DATA the wake reads).
_CM_TASK_ID = "CM-20260101-001-release"
_SHARED_DONE_SENTENCE = "DONE means the script you invoked exited 0 and the intended state change happened."
_RELEASE_ONLY_TEXT = ("Exit 4", "Exit 5", "Exit 6", "Push Lag Event", "ship-policy matrix", "release.sh")
_DIAGNOSIS_REMINDER = (
    "A diagnosis runs no operation script: the wake already ran it and recorded its exit. A diagnosis is done when"
    " the state CM.md gives that exit is written to status.md with its cause in ## Summary, without running an"
    " operation script."
)


def _run(tmp_path: pathlib.Path, body: str) -> subprocess.CompletedProcess:
    (tmp_path / "home").mkdir(exist_ok=True)
    script = textwrap.dedent(f"""\
        set -euo pipefail
        cd '{_TEAM_DIR}'
        log() {{ echo "[test] wake: $*" >&2; }}
        source '{_LIB}/wake_readme_meta.sh'
        source '{_LIB}/wake_driver_prep.sh'
        """) + body
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path), "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)},
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert result.returncode == 0, f"rc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
    return result


def _cm_reminder(tmp_path: pathlib.Path) -> str:
    return _run(tmp_path, "wd_role_reminder cm\n").stdout.strip()


def _exit_segments(reminder: str) -> dict:
    """Each 'Exit N...' sentence group of *reminder*, keyed by N."""
    return {m.group(1): m.group(0) for m in re.finditer(r"Exit\s+(\d)\b.*?(?=Exit\s+\d\b|\Z)", reminder, re.S)}


def test_cm_reminder_names_each_release_exit_outcome(tmp_path: pathlib.Path) -> None:
    reminder = _cm_reminder(tmp_path)
    segments = _exit_segments(reminder)
    assert set(segments) >= {"4", "5", "6", "0"}, reminder

    assert "WAITING" in segments["4"] and "never BLOCKED" in segments["4"], segments["4"]
    assert "requeued" in segments["4"] and "still pending" in segments["4"], segments["4"]
    assert "never re-run it in the same session" in reminder, reminder

    assert "cancelled" in segments["5"] and "rebundled" in segments["5"], segments["5"]
    assert "WONT-DO" in segments["5"], segments["5"]

    assert "remote" in segments["6"] and "inbox entry" in segments["6"], segments["6"]
    assert "no BLOCKED and no HALT" in segments["6"], segments["6"]

    assert "Push Lag Event" in segments["0"] and "is a ship" in segments["0"], segments["0"]


def test_cm_reminder_refuses_on_no_tester_state_or_release_mechanics(tmp_path: pathlib.Path) -> None:
    reminder = _cm_reminder(tmp_path)
    clause = reminder.split("Refuse only when", 1)[1].split("The matrix", 1)[0]
    for word in ("tester", "squash", "push", "tag"):
        assert word not in clause.lower(), f"the refusal clause names {word!r}: {clause}"
    assert "TESTER state is BLOCKED" not in reminder
    assert "squash conflict, push fail, tag exists" not in reminder


def _prepare_cm_task(tmp_path: pathlib.Path, readme_tail: str = "", path_prefix: str = "") -> list[str]:
    """Run wd_prepare_task for a CM task whose README ends with *readme_tail*;
    return the subagent line followed by the role_reminder lines. A
    *path_prefix* directory goes first on PATH for the call."""
    task_dir = tmp_path / "projects" / "demo" / "tasks" / _CM_TASK_ID
    task_dir.mkdir(parents=True)
    readme_text = f"# Task\n\n## Task ID\n{_CM_TASK_ID}\n\n## Role\nCM\n" + readme_tail
    (task_dir / "README.md").write_text(readme_text, encoding="utf-8")
    (task_dir / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    body = textwrap.dedent(f"""\
        get_state() {{ echo BACKLOG; }}
        transition_task_state() {{ :; }}
        resolve_role_effort() {{ echo '|none'; }}
        check_prerequisites() {{ return 0; }}
        mark_backlog() {{ :; }}
        task_id='{_CM_TASK_ID}' task_readme='{task_dir / "README.md"}' task_status='{task_dir / "status.md"}'
        AGENT=cm ACTIVE_PROVIDER=claude _CURRENT_PROJECT=demo KANBAN_ROOT='{tmp_path}' _debug_gate=false
        TEAM_ROOT='{tmp_path}' PGAI_PROJECT_ROOT='{tmp_path / "projects" / "demo"}'
        role='' SUBAGENT='' selected_model='' model_source='' selected_effort='' effort_source=''
        task_debug_log='' LAST_TASK_FINAL_STATE=''
        PATH='{path_prefix}'"${{PATH}}"
        wd_prepare_task
        echo "subagent=$SUBAGENT final=[$LAST_TASK_FINAL_STATE]"
        printf '%s\\n' "$role_reminder"
        """)
    return _run(tmp_path, body).stdout.strip().splitlines()


def _constraints(operation_line: str) -> str:
    return f"\n## Constraints\n- Keep it short.\n{operation_line}\n\n## Acceptance Criteria\n- [ ] cm_operation: release\n"


def test_prepare_task_carries_the_cm_reminder_for_a_cm_task(tmp_path: pathlib.Path) -> None:
    lines = _prepare_cm_task(tmp_path)
    assert lines[0] == "subagent=cm final=[]", lines
    assert "\n".join(lines[1:]) == _cm_reminder(tmp_path)


def test_release_operation_reminder_is_the_release_text(tmp_path: pathlib.Path) -> None:
    lines = _prepare_cm_task(tmp_path, _constraints("- cm_operation: release"))
    assert lines[0] == "subagent=cm final=[]", lines
    assert "\n".join(lines[1:]) == _cm_reminder(tmp_path)
    assert _run(tmp_path, "wd_role_reminder cm release\n").stdout.strip() == _cm_reminder(tmp_path)


def test_open_rc_operation_reminder_names_its_prerequisites_and_log(tmp_path: pathlib.Path) -> None:
    lines = _prepare_cm_task(tmp_path, _constraints("- cm_operation: open-rc"))
    assert lines[0] == "subagent=cm final=[]", lines
    reminder = "\n".join(lines[1:])
    assert reminder.startswith(_SHARED_DONE_SENTENCE + " "), reminder
    for phrase in (
        "HALT or HALT-AFTER",
        "project or root scope",
        "## Active RC",
        "reads none",
        "## Release Version is semver-greater than pp_last_released_version",
        "Run open-rc.sh --project <name> <version> <your-task-id>.",
        "logs/open-rc.log",
        "any non-zero exit is BLOCKED with Needs Human: yes and the exact error in ## Blockers",
    ):
        assert phrase in reminder, f"open-rc reminder lacks {phrase!r}: {reminder}"
    for text in _RELEASE_ONLY_TEXT:
        assert text not in reminder, f"open-rc reminder carries release-only {text!r}: {reminder}"
    # open-rc.sh writes no HALT, so the reminder names no HALT exit and no HALT procedure.
    assert "HALT trigger" not in reminder and "HALT procedure" not in reminder, reminder
    assert "Exit 1" not in reminder, reminder


def test_diagnosis_reminder_says_no_script_is_run_and_what_done_means(tmp_path: pathlib.Path) -> None:
    reminder = _run(tmp_path, "wd_role_reminder cm diagnosis\n").stdout.strip()
    assert reminder == _DIAGNOSIS_REMINDER, reminder
    assert _SHARED_DONE_SENTENCE not in reminder and "invoked" not in reminder, reminder
    for text in _RELEASE_ONLY_TEXT + ("Before running open-rc.sh",):
        assert text not in reminder, f"diagnosis reminder carries {text!r}: {reminder}"


@pytest.mark.parametrize(
    "operation_line",
    ["- cm_operation: cancel-rc", "- cm_operation: open_doc", "- cm_operation: finalize", "- cm_operation: rebase"],
    ids=["cancel-rc", "open-doc", "finalize", "unrecognized"],
)
def test_other_operations_get_only_the_shared_sentence(tmp_path: pathlib.Path, operation_line: str) -> None:
    lines = _prepare_cm_task(tmp_path, _constraints(operation_line))
    assert lines[0] == "subagent=cm final=[]", lines
    assert lines[1:] == [_SHARED_DONE_SENTENCE], lines


def test_prepare_task_reads_the_readme_in_one_start(tmp_path: pathlib.Path) -> None:
    bin_dir, start_log = install_start_log(tmp_path)
    readme_tail = "\n## Assigned Agent\nnone\n\n## Model Override\nopus\n" + _constraints("- cm_operation: open-rc")
    lines = _prepare_cm_task(tmp_path, readme_tail, path_prefix=f"{bin_dir}:")

    assert lines[0] == "subagent=cm final=[]", lines
    assert lines[1].startswith(_SHARED_DONE_SENTENCE + " Before running open-rc.sh"), lines
    assert section_reader_starts(start_log) == 1, start_log.read_text(encoding="utf-8")
