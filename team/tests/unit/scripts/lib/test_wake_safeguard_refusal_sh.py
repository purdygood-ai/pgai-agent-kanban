"""Tests of ``scripts/lib/wake_safeguard_refusal.sh``: when a stopped provider call is made once more.

The call under test is the wake's own, with the stub provider in place of the
CLI: what counts is how often the stub was started and what prompt it got.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.claude_provider_stub import (
    call_count,
    call_prompt,
    install_claude_provider_stub,
    set_stub_failure_text,
    set_stub_mode,
    set_stub_stop,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TASK = "TESTER-20260115-001-check-login"
FEEDBACK_BLOCK = "Write feedback on the task's documents to task-notes.md."
# The stop as docs/OPERATIONS.md describes it ("The documentation-feedback safeguard retry").
STOP = "API Error: The provider's safeguards flagged this message. [reasoning_extraction]"

_CALL = """\
AGENT=tester SLEEP=0 TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
one_dispatch() {
  local task_id="$TASK" SUBAGENT=tester
  local task_status="$TASK_DIR/status.md" task_artifact_dir="$TASK_DIR/artifacts" task_log_dir="$TASK_DIR/logs"
  local _wd_telemetry_gate_active="$BLOCK_IN_PROMPT" _wd_safeguard_retry_ran=false
  local prompt="$PROMPT" _wd_prompt_sans_telemetry="$PROMPT_WITHOUT_BLOCK"
  _wd_run_provider_with_telemetry_safeguard_retry
}
one_dispatch
"""


class Dispatch:
    """One task WORKING in ``project-a``, and the provider the wake calls for it."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path) -> None:
        self.root = root
        self.work = work
        self.control = work / "control"
        install_claude_provider_stub(work / "bin", self.control)
        self.task = root / "projects/project-a/tasks" / TASK
        for folder in ("artifacts", "logs"):
            (self.task / folder).mkdir(parents=True)
        (self.task / "status.md").write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
        self.prompt = f"Read the status at {self.task}/status.md to determine where the task is."

    def run(self, *, block_in_prompt: bool = True, prompt_text: str = "") -> list[str]:
        """Make the call; the prompt of every time the provider was started."""
        prompt = f"{self.prompt}\n{prompt_text}"
        env = build_scrubbed_env(
            home_dir=self.work,
            extra_path_dirs=[self.work / "bin"],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
                "TASK": TASK,
                "TASK_DIR": str(self.task),
                "BLOCK_IN_PROMPT": str(block_in_prompt).lower(),
                "PROMPT": f"{prompt}\n{FEEDBACK_BLOCK}" if block_in_prompt else prompt,
                "PROMPT_WITHOUT_BLOCK": prompt,
            },
        )
        result = run_bash(self.work, _CALL, base_env=env)
        assert result.returncode == 0, result.stderr
        return [call_prompt(self.control, number + 1) for number in range(call_count(self.control))]


@pytest.fixture
def dispatch(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Dispatch:
    return Dispatch(two_project_root, tmp_path)


@pytest.mark.rule("BLOCK-08")
@pytest.mark.parametrize(
    ("exit_code", "quoted"), [(1, False), (0, True)], ids=["failed call", "clean exit quoting the stop"]
)
def test_a_stopped_call_is_made_once_more_without_the_feedback_block(dispatch, exit_code, quoted):
    set_stub_mode(dispatch.control, "safeguard-then-success")
    set_stub_stop(dispatch.control, exit_code=exit_code, quoted=quoted)

    prompts = dispatch.run()

    assert [FEEDBACK_BLOCK in prompt for prompt in prompts] == [True, False]


@pytest.mark.rule("BLOCK-08")
def test_a_second_stop_gets_no_third_call(dispatch):
    set_stub_mode(dispatch.control, "safeguard-always")

    assert len(dispatch.run()) == 2


@pytest.mark.rule("BLOCK-08")
def test_a_stop_without_the_feedback_block_in_the_prompt_gets_no_second_call(dispatch):
    set_stub_mode(dispatch.control, "safeguard-always")

    assert len(dispatch.run(block_in_prompt=False)) == 1


@pytest.mark.rule("BLOCK-08")
def test_an_agent_that_finished_and_quoted_the_stop_is_not_called_again(dispatch):
    set_stub_mode(dispatch.control, "safeguard-always")
    set_stub_stop(dispatch.control, exit_code=0, state="DONE", quoted=True)

    assert len(dispatch.run()) == 1


@pytest.mark.rule("BLOCK-08")
def test_stop_text_in_the_prompt_is_not_taken_for_the_providers(dispatch):
    set_stub_mode(dispatch.control, "fail")

    assert len(dispatch.run(prompt_text=STOP)) == 1


@pytest.mark.rule("BLOCK-08")
@pytest.mark.parametrize(
    "failure",
    [
        "API Error: Request timed out.",
        "API Error: Connection error.",
        "API Error: Unable to connect to API (ConnectionRefused)",
        "API Error: 401 Invalid authentication credentials",
        '{"type":"error","error":{"type":"authentication_error"}}',
        "API Error: 429 Too many requests",
        '{"type":"error","error":{"type":"rate_limit_error"}}',
    ],
    ids=["timeout", "network", "unable to connect", "auth", "auth type", "rate limit", "rate limit type"],
)
def test_a_call_that_failed_for_a_reason_of_its_own_is_not_made_again(dispatch, failure):
    set_stub_mode(dispatch.control, "fail")
    set_stub_failure_text(dispatch.control, f"{STOP}\n{failure}")

    assert len(dispatch.run()) == 1


@pytest.mark.rule("BLOCK-08")
def test_a_call_that_failed_with_an_unknown_text_is_not_made_again(dispatch):
    set_stub_mode(dispatch.control, "fail")
    set_stub_failure_text(dispatch.control, "Something nobody has seen before went wrong.")

    assert len(dispatch.run()) == 1
