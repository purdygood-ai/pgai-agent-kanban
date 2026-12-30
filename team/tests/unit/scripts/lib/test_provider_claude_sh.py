"""Tests of scripts/lib/provider_claude.sh: what a dispatch hands the Claude CLI, and when a wake refuses to dispatch."""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.fixtures.claude_provider_stub import (
    call_argv,
    call_count,
    call_subagent_system_prompt,
    install_claude_provider_stub,
    set_stub_failure_text,
    set_stub_login,
    set_stub_mode,
)
from tests.fixtures.liveness_record_cli import cli_that_keeps_its_record
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.wake_task import WakeTask
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash

PROJECT = "project-a"
FIRST = "CODER-20260110-001-add-login"
SECOND = "CODER-20260110-002-add-logout"
STACK_FLAG = "--append-subagent-system-prompt-file"
STACK = {"DIRECTIVES.md": "The law.\n", "OVERVIEW.md": "The map.\n", "roles/CODER.md": "The procedure.\n"}

OLD_CLI = "2.1.276"
NEEDED_CLI = "2.1.280"
TOO_OLD_LINE = (
    f"API Error: 400 Claude Code {OLD_CLI} does not support this model; version {NEEDED_CLI} or newer is required."
)
UNRECOGNIZED_LINE = '[claude-code:unrecognized_model] {"model":"new-model","query_source":"sdk"}'

# One wake process: its libraries in the wake's load order and its config loaded.
# ``wake`` is a dispatch site: the preflight, then the provider call when it passes.
WAKE = """
set -euo pipefail
SCRIPT_DIR="$PWD/scripts/wake" AGENT=coder SUBAGENT=coder role=CODER WAKE_START_EPOCH=1
_CURRENT_PROJECT=project-a LOG_FILE="$BATCH_LOG"
for lib in project_paths config_loader pp_run_ops provider_claude wake_dispatch_gates; do
    source "scripts/lib/${lib}.sh"
done
load_config "$KANBAN_ROOT/kanban.cfg"
wake() {
    ! wd_model_preflight_or_refuse project-a "${2-}" \
        || provider_dispatch "Do the task." "${2-}" test "" "" "$1" "$LOG_FILE" coder ""
}
"""

# ``dispatch`` adds the driver's two stages around the provider call: the prompt stage, which asks the provider for the
# stack file, and the call with its one retry. Token capture, which wraps each call, is left out.
DRIVER = """
for lib in md_field overwatch_protocol read_order wake_task_state wake_bracket wake_driver_invoke; do
    source "scripts/lib/${lib}.sh"
done
_resolve_training_gate() { echo false; }
_note_switch_read() { :; }
_wd_run_provider_and_capture_tokens() {
    provider_dispatch "$prompt" "" test "" "" "$task_id" "$LOG_FILE" coder ""
}
dispatch() {
    local task_id="$1" prompt=""
    local task_dir="$KANBAN_ROOT/projects/project-a/tasks/$1" _debug_gate=false role_reminder="" project_readme_line=""
    local task_readme="$task_dir/README.md" task_status="$task_dir/status.md" task_log_dir="$task_dir/logs"
    local task_artifact_dir="$task_dir/artifacts" _task_worktree_path="" _task_feature_branch=""
    local _wd_prompt_sans_telemetry="" _wd_prompt_sans_stack="" _wd_prompt_sans_stack_telemetry=""
    local _wd_telemetry_gate_active=false
    _wd_build_task_prompt
    _wd_run_provider_with_stack_flag_fallback
}
"""


class Install:
    """A kanban root with two tasks and a governance stack, and the stand-in Claude CLI its wakes start."""

    def __init__(self, root: pathlib.Path, tmp_path: pathlib.Path) -> None:
        self.root = root
        self.tmp_path = tmp_path
        self.control = tmp_path / "control"
        self.canary_memo = root / "logs" / "canary-subagent-prompt.json"
        self.cli_version(OLD_CLI)
        for name, text in {**STACK, "read-order/coder.txt": "\n".join(STACK) + "\n"}.items():
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        for task in (FIRST, SECOND):
            self.task_dir(task).mkdir()
            self.working(task)

    def task_dir(self, task: str) -> pathlib.Path:
        return self.root / "projects" / PROJECT / "tasks" / task

    def working(self, task: str) -> None:
        """Set *task* WORKING, as the wake does before it dispatches; the stand-in CLI sets it DONE."""
        text = "# Status\n\n## State\nWORKING\n\n## Summary\nnone\n"
        (self.task_dir(task) / "status.md").write_text(text, encoding="utf-8")

    def cli_version(self, version: str) -> None:
        install_claude_provider_stub(self.tmp_path / "bin", self.control, version=f"{version} (Claude Code)")

    def cli_fails_with(self, text: str) -> None:
        set_stub_mode(self.control, "fail")
        set_stub_failure_text(self.control, text)

    def stack_key(self, value: str | None) -> None:
        """Set ``[providers] stack_in_system_prompt``; None leaves the key out. Prompts travel in argv."""
        key = "" if value is None else f"stack_in_system_prompt = {value}\n"
        (self.root / "kanban.cfg").write_text(f"[providers]\nprompt_files = false\n{key}", encoding="utf-8")

    def run(self, script: str) -> BashResult:
        """Run *script* in one new wake process."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.tmp_path / "bin"],
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "TEAM_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "BATCH_LOG": str(self.tmp_path / "batch.log"),
            },
        )
        libraries = WAKE + (DRIVER if "dispatch " in script else "")
        text = libraries + make_log_stub_fragment(self.tmp_path / "wake.log") + script
        result = run_bash(self.tmp_path, text, base_env=env)
        assert result.returncode == 0, result.stderr
        return result

    @property
    def calls(self) -> int:
        """How many times the CLI was started on a task."""
        return call_count(self.control)

    def argv(self, call: int) -> list[str]:
        return call_argv(self.control, call)

    def warnings(self, naming: str) -> list[str]:
        """The batch log's warning lines that name *naming*."""
        text = (self.tmp_path / "batch.log").read_text(encoding="utf-8")
        return [line for line in text.splitlines() if "WARNING" in line and naming in line]


@pytest.fixture
def install(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Install:
    made = Install(two_project_root, tmp_path)
    made.stack_key(None)
    return made


@pytest.mark.rule("PROV-09")
@pytest.mark.parametrize("value", ["false", ""], ids=["false", "empty"])
def test_a_dispatch_is_the_default_one_unless_the_stack_key_is_true(install: Install, value: str) -> None:
    install.run(f"dispatch {FIRST}")
    install.stack_key(value)
    result = install.run(f'load_config "$KANBAN_ROOT/kanban.cfg"; dispatch {FIRST}')  # a wake loads it more than once

    assert install.calls == 2
    assert STACK_FLAG not in install.argv(1)
    assert install.argv(2) == install.argv(1)
    assert not list(install.task_dir(FIRST).rglob("governance-stack.md"))
    assert "stack_in_system_prompt" not in result.stderr


@pytest.mark.rule("PROV-09")
def test_the_whole_stack_goes_into_the_system_prompt_when_the_key_is_true(install: Install) -> None:
    install.stack_key("true")

    install.run(f"dispatch {FIRST}")

    system_prompt = call_subagent_system_prompt(install.control, 1)
    assert system_prompt is not None
    places = [system_prompt.find(text) for text in STACK.values()]
    assert -1 not in places and places == sorted(places)


@pytest.mark.rule("PROV-09")
def test_a_cli_that_does_not_know_the_flag_gets_the_same_call_as_with_the_key_off(install: Install) -> None:
    install.run(f"dispatch {FIRST}")
    install.working(FIRST)
    install.stack_key("true")
    set_stub_mode(install.control, "reject-stack-flag")

    install.run(f"dispatch {FIRST}")

    assert install.calls == 3
    assert STACK_FLAG in install.argv(2)
    assert install.argv(3) == install.argv(1)


@pytest.mark.rule("PROV-09")
def test_the_flag_stays_off_for_the_rest_of_the_batch_that_met_the_refusal(install: Install) -> None:
    install.stack_key("true")
    set_stub_mode(install.control, "reject-stack-flag")

    install.run(f"dispatch {FIRST}; dispatch {SECOND}")
    install.run(f"dispatch {SECOND}")

    assert [STACK_FLAG in install.argv(call) for call in range(1, 5)] == [True, False, False, True]


@pytest.mark.rule("PROV-09")
@pytest.mark.parametrize("answer", [TOO_OLD_LINE, "the run failed"], ids=["cli-too-old", "other-failure"])
def test_a_call_that_failed_for_another_reason_than_the_flag_is_not_made_again(install: Install, answer: str) -> None:
    install.stack_key("true")
    install.cli_fails_with(answer)

    install.run(f"dispatch {FIRST}")

    assert install.calls == 1
    assert STACK_FLAG in install.argv(1)


@pytest.mark.rule("PROV-09")
@pytest.mark.parametrize(
    ("memo", "warnings"),
    [
        (None, 1),
        ({"verdict": "FAIL", "cli_version": OLD_CLI}, 1),
        ({"verdict": "PASS", "cli_version": OLD_CLI}, 0),
    ],
    ids=["missing", "failed", "passed"],
)
def test_a_missing_or_failed_canary_warns_once_and_the_stack_still_goes_out(
    install: Install, memo: dict[str, str] | None, warnings: int
) -> None:
    install.stack_key("true")
    if memo is not None:
        install.canary_memo.write_text(json.dumps(memo), encoding="utf-8")

    install.run(f'for task in {FIRST} {SECOND}; do wd_model_preflight_or_refuse project-a ""; dispatch $task; done')

    assert [STACK_FLAG in install.argv(call) for call in range(1, install.calls + 1)] == [True, True]
    assert len(install.warnings(str(install.canary_memo))) == warnings


@pytest.mark.rule("PROV-11")
def test_a_logged_out_cli_is_given_no_task_until_it_is_logged_in(install: Install) -> None:
    set_stub_login(install.control, "logged-out")

    refusals = [install.run(f"wake {FIRST}") for _ in range(2)]

    assert install.calls == 0
    for refusal in refusals:
        assert "claude auth login" in printed_remedy(refusal.stderr, "wake.model_preflight_failed")

    set_stub_login(install.control, "logged-in")
    install.run(f"wake {FIRST}")

    assert install.calls == 1


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize(
    ("answer", "model"),
    [(TOO_OLD_LINE, "new-model"), (UNRECOGNIZED_LINE, "new-model"), (TOO_OLD_LINE, ""), (UNRECOGNIZED_LINE, "")],
    ids=["version-named", "no-version-named", "version-named-no-model-set", "no-version-named-no-model-set"],
)
def test_a_cli_refused_as_too_old_is_given_no_task_on_that_model_until_it_is_updated(
    install: Install, answer: str, model: str
) -> None:
    install.cli_fails_with(answer)
    install.run(f"wake {FIRST} '{model}'")
    assert install.calls == 1

    refusal = install.run(f"wake {FIRST} '{model}'")

    assert install.calls == 1
    assert "claude update" in printed_remedy(refusal.stderr, "wake.model_preflight_failed")

    install.cli_version(NEEDED_CLI)
    install.run(f"wake {FIRST} '{model}'")

    assert install.calls == 2


@pytest.mark.rule("PROV-11")
def test_a_cli_too_old_for_one_model_still_runs_another(install: Install) -> None:
    install.cli_fails_with(TOO_OLD_LINE)
    install.run(f"wake {FIRST} new-model")
    set_stub_mode(install.control, "success")

    install.run(f"wake {SECOND} old-model; wake {FIRST} new-model")

    assert install.calls == 2
    assert "old-model" in install.argv(2)


@pytest.mark.rule("PROV-11")
def test_the_bare_words_of_a_session_do_not_make_the_cli_too_old(install: Install) -> None:
    install.cli_fails_with("The library does not support this model of printer.")

    install.run(f"wake {FIRST} new-model")
    install.run(f"wake {FIRST} new-model")

    assert install.calls == 2


# --- the effort flag, and the record of the agent a dispatch starts ---


@pytest.mark.rule("PROV-06")
def test_the_cli_gets_an_effort_flag_only_when_an_effort_is_configured(install: Install) -> None:
    script = f"""
effort="$(resolve_role_effort coder)"
provider_dispatch "Do the task." "" test "${{effort%%|*}}" "${{effort#*|}}" {FIRST} "$LOG_FILE" coder ""
"""
    install.run(script)
    (install.root / "kanban.cfg").write_text("[providers]\nllm_effort = high\n", encoding="utf-8")
    install.run(script)

    without, configured = install.argv(1), install.argv(2)
    assert [argument for argument in without if "effort" in argument] == []
    assert configured[configured.index("--effort") + 1] == "high"


@pytest.mark.rule("LOCK-09")
def test_a_dispatch_records_the_pid_of_the_cli_it_started_while_that_cli_runs(
    install: Install, tmp_path: pathlib.Path, recording_shims: RecordingShims
) -> None:
    seen = tmp_path / "seen"
    record = install.root / "locks/task-liveness" / f"{FIRST}.record"
    recording_shims.add("claude", at=tmp_path / "bin/claude", body=cli_that_keeps_its_record(record, seen))

    install.run(f"dispatch {FIRST}")

    fields = dict(line.split("=", 1) for line in seen.read_text(encoding="utf-8").splitlines())
    assert (fields.get("task"), fields.get("pid")) == (FIRST, fields["cli"])


@pytest.mark.rule("LOCK-09")
def test_a_dispatch_whose_answer_is_captured_apart_from_the_log_records_the_pid_of_its_cli(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims
) -> None:
    task = WakeTask(two_project_root, tmp_path)
    seen = tmp_path / "seen"
    record = two_project_root / "locks/task-liveness" / f"{task.task_id}.record"
    recording_shims.add("claude", at=tmp_path / "bin/claude", body=cli_that_keeps_its_record(record, seen))

    task.call_provider("Do the task.\n")

    fields = dict(line.split("=", 1) for line in seen.read_text(encoding="utf-8").splitlines())
    assert (fields.get("task"), fields.get("pid")) == (task.task_id, fields["cli"])
