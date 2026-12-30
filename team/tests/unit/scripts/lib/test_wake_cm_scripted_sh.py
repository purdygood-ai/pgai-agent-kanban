"""Tests of ``scripts/lib/wake_cm_scripted.sh``: the open-RC and release steps the wake runs by script.

``open-rc.sh`` and ``release.sh`` are stand-ins that exit as a test says; the
CM agent is the stub CLI, so a call of it is a dispatch.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.claude_provider_stub import call_count, call_env, call_prompt
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.wake_task import WakeTask
from tests.unit.shell_harness import run_bash

_SCRIPTED = "[release]\nscripted_cm = true\n"


def _cm_task(root: pathlib.Path, work: pathlib.Path, operation: str = "release", version: str = "v1.2.0") -> WakeTask:
    named = f"\n## Release Version\n{version}\n" if version else ""
    task = WakeTask(
        root,
        work,
        role="cm",
        readme=f"\n## Workflow Type\nrelease\n{named}\n## Constraints\n- cm_operation: {operation}\n",
    )
    task.set_kanban_cfg(_SCRIPTED)
    return task


@pytest.fixture
def release_task(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> WakeTask:
    return _cm_task(two_project_root, tmp_path)


def _script(
    task: WakeTask,
    shims: RecordingShims,
    operation: str,
    exit_code: int,
    *,
    state: str = "",
    also: str = "",
) -> Shim:
    """Stand *operation*'s script in: it sets the task's state when *state* names one, runs *also*, and exits."""
    body = f"sed -i '/^## State$/{{n;s/.*/{state}/}}' {task.status}\n" if state else ""
    return shims.add(
        f"{operation}.sh",
        at=task.root / f"scripts/cm/{operation}.sh",
        body=f"{body}{also}\nexit {exit_code}",
    )


# The dispatch body of a task the prep stage marked, as wd_invoke_task runs it.
_RUN_MARKED = """
marked() {
  set_state "$task_status" WORKING
  WD_CM_SCRIPTED_OPERATION="$OPERATION"
  wd_cm_scripted_run
  printf '%s' "$PROVIDER_AGENT_EXIT_CODE" > "$WORK/exit"
}
in_task marked
"""


@pytest.mark.rule("DISP-15")
@pytest.mark.parametrize(
    ("operation", "exit_code", "set_by_script", "state", "needs_human"),
    [
        ("open-rc", 0, "", "DONE", "no"),
        ("release", 0, "", "DONE", "no"),
        ("release", 6, "", "DONE", "no"),
        ("release", 7, "", "BLOCKED", "yes"),
        ("release", 9, "", "BLOCKED", "yes"),
        ("release", 4, "WAITING", "WAITING", "no"),
        ("release", 5, "WONT-DO", "WONT-DO", "no"),
    ],
)
def test_an_exit_the_wake_knows_becomes_the_task_s_state_with_no_agent_and_no_cost(
    two_project_root,
    tmp_path,
    recording_shims,
    operation,
    exit_code,
    set_by_script,
    state,
    needs_human,
):
    task = _cm_task(two_project_root, tmp_path, operation)
    script = _script(task, recording_shims, operation, exit_code, state=set_by_script)

    task.run(_RUN_MARKED, OPERATION=operation)

    assert len(script.calls) == 1
    assert (task.section("State"), task.section("Needs Human")) == (state, needs_human)
    assert call_count(task.control) == 0
    assert task.tokens["total_cost_usd"] == 0


@pytest.mark.rule("DISP-15")
@pytest.mark.parametrize(
    "exit_code",
    [1, 4, 5],
    ids=["another exit", "4 with no WAITING set", "5 with no WONT-DO set"],
)
def test_the_agent_is_dispatched_once_to_diagnose_an_exit_the_wake_does_not_record(
    release_task, recording_shims, exit_code
):
    script = _script(release_task, recording_shims, "release", exit_code)

    release_task.run(_RUN_MARKED, OPERATION="release")

    assert len(script.calls) == 1
    assert call_count(release_task.control) == 1
    assert call_env(release_task.control, 1)["PGAI_CM_DIAGNOSIS"] == "1"
    prompt = call_prompt(release_task.control, 1)
    assert f"Exit code: {exit_code}." in prompt and str(release_task.dir / "logs/release.log") in prompt


@pytest.mark.rule("REL-30", "DISP-15")
def test_a_scripted_release_of_a_leftover_task_records_done_with_the_leftover_sentence(release_task, recording_shims):
    sentence = "the task is for v1.2.0, already released as tag ai_v1.2.0; no release is open."
    _script(release_task, recording_shims, "release", 6, also=f"echo '[cm-release] Leftover release task: {sentence}'")

    release_task.run(_RUN_MARKED, OPERATION="release")

    assert (release_task.section("State"), release_task.section("Needs Human")) == ("DONE", "no")
    assert sentence in release_task.section("Summary")
    assert call_count(release_task.control) == 0


@pytest.mark.rule("DISP-15")
def test_only_the_key_set_to_true_marks_a_task_for_the_wake_to_run(two_project_root, tmp_path):
    task = _cm_task(two_project_root, tmp_path)
    settings = {
        "on": "scripted_cm = true",
        "absent": "",
        "false": "scripted_cm = false",
        "invalid": "scripted_cm = yes",
    }
    for name, setting in settings.items():
        (tmp_path / f"{name}.cfg").write_text(f"[release]\n{setting}\n", encoding="utf-8")

    result = task.run(f"""
prepare() {{ wd_prepare_task >/dev/null; printf '%s=%s\\n' "$1" "$WD_CM_SCRIPTED_OPERATION" >&3; }}
for name in {" ".join(settings)}; do
  load_config "$WORK/$name.cfg"
  in_task prepare "$name" 3>&1
done
""")

    assert result.stdout.splitlines() == ["on=release", "absent=", "false=", "invalid="]


@pytest.mark.rule("DISP-15")
@pytest.mark.parametrize("held_by", ["the key", "a pending HALT-AFTER"])
def test_the_agent_does_the_release_when_the_key_is_off_or_a_halt_after_is_pending(
    release_task, recording_shims, held_by
):
    if held_by == "the key":
        release_task.set_kanban_cfg()
    else:
        (release_task.project / "HALT-AFTER").write_text("v1.2.0\n", encoding="utf-8")
    script = _script(release_task, recording_shims, "release", 0)

    release_task.run("dispatch() { wd_prepare_task; wd_invoke_task; }\nin_task dispatch")

    assert script.calls == []
    assert call_count(release_task.control) == 1
    assert "PGAI_CM_DIAGNOSIS" not in call_env(release_task.control, 1)
    assert "Diagnosis dispatch" not in call_prompt(release_task.control, 1)


@pytest.mark.rule("DISP-15")
def test_a_scripted_release_is_stopped_at_the_task_s_budget_with_the_repo_lock_held_until_then(
    release_task, recording_shims
):
    release_task.set_kanban_cfg(f"max_task_seconds = 3000\n{_SCRIPTED}")
    lock = release_task.root / "locks/repo-wake-project-a.lock"
    seen = release_task.work / "lock-seen"
    # Look at the lock, then wait on a pipe nobody writes to; the watchdog's clock passes the limit meanwhile.
    probe_and_hang = (
        f'mkfifo "$WORK/never"\nif flock -n {lock} true; then echo free; else echo held; fi > {seen}.new\n'
        f"mv {seen}.new {seen}\n"
        'read -r _ < "$WORK/never"'
    )
    script = _script(release_task, recording_shims, "release", 0, also=probe_and_hang)

    release_task.run("whole_task", JUMP_AT=str(seen))

    assert len(script.calls) == 1
    assert seen.read_text(encoding="utf-8") == "held\n"
    # The timeout's usual end: BLOCKED at the per-task limit, and no agent to diagnose it.
    assert release_task.section("State") == "BLOCKED"
    assert "reason_code: per_task_timeout" in release_task.section("Block Record")
    assert call_count(release_task.control) == 0


@pytest.mark.rule("DISP-15")
def test_a_release_halt_is_never_relabeled_as_a_transient_provider_error(release_task, recording_shims):
    transient = 'echo "API Error: 503 overloaded_error" >> "$WORK/batch.log"'
    _script(release_task, recording_shims, "release", 7, also=transient)

    release_task.run("whole_task")

    assert (release_task.section("State"), release_task.section("Needs Human")) == (
        "BLOCKED",
        "yes",
    )
    assert "reason_code: agent_unclassified" in release_task.section("Block Record")
    assert "retry" not in release_task.section("Blocked Reason").lower()


_REFUSAL = "wake_cm_scripted.scripted_cm.not_a_boolean"


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("value", ["on", "yes", "True"])
def test_a_value_other_than_true_or_false_is_refused_once_a_batch_and_leaves_the_release_to_the_agent(
    release_task, recording_shims, tmp_path, value
):
    release_task.set_kanban_cfg(f"[release]\nscripted_cm = {value}\n")
    script = _script(release_task, recording_shims, "release", 0)

    result = release_task.run(
        "dispatch() { wd_prepare_task; wd_invoke_task; }\nin_task wd_prepare_task\nin_task dispatch"
    )

    log = release_task.log
    errors = [index for index, line in enumerate(log) if _REFUSAL in line]
    assert len(errors) == 1
    assert log[errors[0]].split() == ["error:", _REFUSAL]
    message, remedy = log[errors[0] + 1], log[errors[0] + 2]
    assert message.startswith("message:") and "scripted_cm" in message
    assert f"'{value}'" in message and str(release_task.root / "kanban.cfg") in message
    assert _REFUSAL in result.stderr
    assert script.calls == []
    assert call_count(release_task.control) == 1

    assert run_bash(tmp_path, remedy.removeprefix("remedy:").strip()).returncode == 0
    assert "scripted_cm = false" in (release_task.root / "kanban.cfg").read_text(encoding="utf-8")
    again = release_task.run("in_task wd_prepare_task")
    assert _REFUSAL not in again.stderr


@pytest.mark.rule("DISP-15")
def test_a_halt_after_at_the_kanban_root_leaves_the_release_to_the_wake(release_task):
    halt_after = release_task.root / "HALT-AFTER"
    prepare = 'prepare() { wd_prepare_task >/dev/null; printf "%s=%s\\n" "$1" "$WD_CM_SCRIPTED_OPERATION" >&3; }'

    result = release_task.run(
        f'{prepare}\nin_task prepare none 3>&1\necho v1.2.0 > "{halt_after}"\nin_task prepare root 3>&1'
    )

    assert result.stdout.splitlines() == ["none=release", "root=release"]


@pytest.mark.rule("DISP-15")
@pytest.mark.parametrize(
    ("operation", "workflow"),
    [("cancel-rc", "release"), ("finalize", "release"), ("open-doc", "document"), ("release", "document")],
)
def test_no_other_cm_operation_is_run_by_the_wake(two_project_root, tmp_path, operation, workflow):
    task = _cm_task(two_project_root, tmp_path, operation)
    readme = task.dir / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").replace("Type\nrelease", f"Type\n{workflow}"), encoding="utf-8"
    )

    result = task.run(
        'prepare() { wd_prepare_task >/dev/null; echo "[$WD_CM_SCRIPTED_OPERATION]" >&3; }\nin_task prepare 3>&1'
    )

    assert result.stdout == "[]\n"


@pytest.mark.rule("DISP-15")
def test_a_diagnosis_leaves_the_next_scripted_run_of_the_batch_free_to_run_its_script(release_task, recording_shims):
    # Under PGAI_CM_DIAGNOSIS the real scripts refuse to run.
    seen = release_task.work / "seen"
    # The first run fails and is diagnosed; the second succeeds.
    also = f'echo "diagnosis=${{PGAI_CM_DIAGNOSIS:-}}" >> {seen}\n[[ $(wc -l < {seen}) == 1 ]] || exit 0'
    script = _script(release_task, recording_shims, "release", 1, also=also)

    release_task.run(f"{_RUN_MARKED}in_task marked", OPERATION="release")

    assert (len(script.calls), call_count(release_task.control)) == (2, 1)
    assert seen.read_text(encoding="utf-8").splitlines() == ["diagnosis=", "diagnosis="]


@pytest.mark.rule("DISP-15")
def test_a_scripted_run_the_watchdog_ended_is_not_handed_to_the_agent(release_task, recording_shims):
    script = _script(release_task, recording_shims, "release", 143)

    # What the wake's TERM handler sets when the watchdog stops the call.
    release_task.run(f"_wd_call_terminated=true\n{_RUN_MARKED}", OPERATION="release")

    assert len(script.calls) == 1
    assert call_count(release_task.control) == 0


@pytest.mark.rule("REL-38", "DISP-15")
def test_a_shipped_release_task_without_a_version_is_closed_with_no_agent(two_project_root, tmp_path, recording_shims):
    task = _cm_task(two_project_root, tmp_path, version="")
    state = task.project / "release-state.md"
    state.write_text(
        "# Release State\n\n## Active RC\nv1.2.0\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
        encoding="utf-8",
    )
    # The release ships and, as release.sh does, leaves Active RC at none.
    script = _script(task, recording_shims, "release", 0, also=f"sed -i 's/^v1.2.0$/none/' {state}")

    task.run(_RUN_MARKED, OPERATION="release")

    assert len(script.calls) == 1
    assert (task.section("State"), task.section("Needs Human")) == ("DONE", "no")
    assert call_count(task.control) == 0
    assert task.tokens["rc_version"] == "v1.2.0"
