"""
test_wake_driver_stack_fallback.py
==================================
Unit tests for the stack-flag fallback stage
(team/scripts/lib/wake_driver_stack_fallback.sh) and the provider signature
it acts on (claude_cli_rejected_stack_flag, team/scripts/lib/provider_claude.sh).

  - The unknown-flag signature matches an option parser's refusal of
    --append-subagent-system-prompt-file and nothing else; it and the
    CLI-too-old signature never match each other's text, and the
    subagent-prompt canary's refuses_flag gives the same answer for every
    text.
  - With the stack flag on, a CLI that refuses it gets exactly one more
    call, without the flag and with the "read the governance stack" body
    (with prompt files on and off); the batch memo is written and the log
    carries one error contract naming [providers] stack_in_system_prompt.
  - A second failure is returned as the call's own result: never a third
    call.
  - With no kanban.cfg loaded and no kanban root set, the remedy names the
    kanban.cfg of the install the stage sits in, never a home path.
  - The CLI-too-old refusal and any other non-zero exit take their existing
    path: one call, no memo.
  - With the documentation-feedback block in the prompt, the retry keeps
    the block and _wd_prompt_sans_telemetry becomes the copy without both.
  - The batch memo written in a subshell is seen by its parent shell, and a
    new wake process names a different batch folder.

Each dispatch test runs the real safeguard-retry wrapper, the fallback, the
capture function and provider_dispatch against the PATH-shadowing claude
stub (tests/fixtures/claude_provider_stub.py); no real CLI runs.
"""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.lib import subagent_prompt_canary as canary
from tests.fixtures.claude_provider_stub import (
    STACK_FLAG_REJECTION_LINE,
    call_argv,
    call_count,
    call_prompt,
    install_claude_provider_stub,
    set_stub_failure_text,
    set_stub_mode,
)
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TASK = "CODER-20260101-001-stack-fallback"
_FLAG = "--append-subagent-system-prompt-file"
_ERROR_KEY = "wake-driver-stack-flag-refused"
_LIST = "the kanban files, then your project README at /kanban/projects/sample/README.md"
_STACK_SENTENCE = (
    f"Your governance stack — {_LIST} — is already in your system prompt; do not read those files."
    " The role file is your procedure."
)
_READ_SENTENCE = f"Before starting, read the governance stack: {_LIST}. The role file is your procedure."
_BLOCK = "## Documentation Feedback (documentation-feedback mode)\n"
_CLI_TOO_OLD = "API Error: 400 Claude Code 2.1.276 does not support this model; version 2.1.280 or newer is required."


def _provider(tmp_path: pathlib.Path, call: str) -> str:
    """Run *call* after sourcing the real provider lib; return its stdout."""
    script = f"export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake'\nsource scripts/lib/provider_claude.sh\n{call}\n"
    result = run_bash(tmp_path, script, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")})
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result.stdout


_REFUSALS = [
    STACK_FLAG_REJECTION_LINE,
    "error: unknown flag '--append-subagent-system-prompt-file'",
    "error: unrecognised option '--append-subagent-system-prompt-file'",
    "error: Unknown argument: --append-subagent-system-prompt-file",
    "Error: Unknown option: --append-subagent-system-prompt-file",
    "error: unrecognized argument '--append-subagent-system-prompt-file' (did you mean --append-system-prompt?)",
    "  unknown flag: --append-subagent-system-prompt-file",
]
_NOT_REFUSALS = [
    "error: unknown option '--some-other-flag'",
    "--append-subagent-system-prompt-file was read",
    '{"result":"error: unknown option \'--append-subagent-system-prompt-file\'"}',
    '{"type":"result","result":"error: unknown option \'--append-subagent-system-prompt-file\'"}',
    '  ["error: unknown flag \'--append-subagent-system-prompt-file\'"]',
    "unknown option --some-other-flag\n--append-subagent-system-prompt-file was read",
    _CLI_TOO_OLD,
    "[claude-code:unrecognized_model] {\"model\":\"x\",\"query_source\":\"sdk\"}",
]


@pytest.mark.parametrize("text", _REFUSALS + _NOT_REFUSALS)
def test_the_flag_signature_and_the_cli_too_old_signature_never_match_each_other(
    tmp_path: pathlib.Path, text: str
) -> None:
    out = _provider(
        tmp_path,
        f"t={shlex.quote(text)}\n"
        'claude_cli_rejected_stack_flag "stderr line"$\'\\n\'"$t" && echo FLAG=yes || echo FLAG=no\n'
        'claude_cli_too_old_for_model "$t" >/dev/null && echo OLD=yes || echo OLD=no',
    )
    assert ("FLAG=yes" in out) == (text in _REFUSALS)
    assert ("OLD=yes" in out) == (text in (_CLI_TOO_OLD, _NOT_REFUSALS[-1]))
    assert not ("FLAG=yes" in out and "OLD=yes" in out)


def test_the_wake_and_the_canary_read_the_same_flag_refusal(tmp_path: pathlib.Path) -> None:
    """Every signature text is a refusal to both the wake's check and the canary's refuses_flag, or to neither."""
    texts = _REFUSALS + _NOT_REFUSALS
    calls = "".join(
        f"t={shlex.quote(text)}\n"
        f'claude_cli_rejected_stack_flag "$t" && echo "{index}=yes" || echo "{index}=no"\n'
        for index, text in enumerate(texts)
    )
    out = _provider(tmp_path, calls).splitlines()
    wake = [f"{index}=yes" in out for index in range(len(texts))]
    assert wake == [canary.refuses_flag(text) for text in texts]
    assert wake == [text in _REFUSALS for text in texts]


def _dispatch(
    tmp_path: pathlib.Path,
    *,
    mode: str = "reject-stack-flag",
    fail_text: str | None = None,
    prompt_files: str = "false",
    gate: bool = False,
    unrooted: bool = False,
) -> tuple[pathlib.Path, str, dict[str, str], pathlib.Path]:
    """Run one dispatch with the stack flag on against the stub in *mode*.
    With *unrooted*, the loaded kanban.cfg path, KANBAN_ROOT and
    PGAI_AGENT_KANBAN_ROOT_PATH are all cleared after the config loads, and
    HOME is a scratch folder holding a decoy HOME/pgai_agent_kanban.
    Returns the stub's control dir, the batch log, the harness's KEY=value
    lines and the task folder."""
    task_dir = tmp_path / "kanban" / "projects" / "sample" / "tasks" / _TASK
    (task_dir / "logs").mkdir(parents=True)
    (task_dir / "artifacts").mkdir()
    status = task_dir / "status.md"
    status.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    stack_file = task_dir / "logs" / "governance-stack.md"
    stack_file.write_text("# File: /kanban/DIRECTIVES.md\nthe directives\n", encoding="utf-8")
    cfg = tmp_path / "kanban" / "kanban.cfg"
    cfg.write_text(
        f"[providers]\nactive = claude\nprompt_files = {prompt_files}\nstack_in_system_prompt = true\n",
        encoding="utf-8",
    )
    control = tmp_path / "stub-control"
    env = install_claude_provider_stub(tmp_path / "stub-bin", control)
    set_stub_mode(control, mode)
    if fail_text is not None:
        set_stub_failure_text(control, fail_text)
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    tail = f"Read the status at {status} to determine it.\n"
    sans_both = f"You are the coder agent.\n{_READ_SENTENCE}\n{tail}"
    sans_telemetry = f"You are the coder agent.\n{_STACK_SENTENCE}\n{tail}"
    block = _BLOCK if gate else ""
    unroot = ""
    if unrooted:
        (tmp_path / "home" / "pgai_agent_kanban").mkdir(parents=True)
        unroot = f"_CONFIG_LOADER_CFG_PATH=''; unset KANBAN_ROOT PGAI_AGENT_KANBAN_ROOT_PATH; export HOME='{tmp_path / 'home'}'"
    script = f"""
set -uo pipefail
export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=coder
source scripts/lib/ini_parser.sh
source scripts/lib/config_loader.sh
load_config '{cfg}'
{unroot}
source scripts/lib/temp.sh
source scripts/lib/provider_claude.sh
source scripts/lib/wake_driver_invoke.sh
log() {{ printf '[%s] wake(%s): %s\\n' "$(date -Iseconds)" "$AGENT" "$*" >> "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}
SUBAGENT=coder; task_id={_TASK}; LOG_FILE='{log_file}'; WAKE_START_EPOCH=1700000000
task_status='{status}'; task_log_dir='{task_dir}/logs'; task_artifact_dir='{task_dir}/artifacts'
selected_model=''; model_source='provider CLI default'; selected_effort=''; effort_source=''
PROVIDER_STACK_FILE='{stack_file}'
_wd_prompt_sans_telemetry={shlex.quote(sans_telemetry)}
_wd_prompt_sans_stack={shlex.quote(sans_both + block)}
_wd_prompt_sans_stack_telemetry={shlex.quote(sans_both)}
prompt={shlex.quote(sans_telemetry + block)}
_wd_telemetry_gate_active={'true' if gate else 'false'}; _wd_safeguard_retry_ran=false
_wd_run_provider_with_telemetry_safeguard_retry
echo "EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
echo "MEMO=$(wd_stack_flag_refused_memo)"
echo "STACK_FILE=${{PROVIDER_STACK_FILE}}"
provider_dispatch_refused {_TASK} && echo "REFUSED=yes" || echo "REFUSED=no"
printf 'SANS_TELEMETRY_IS_SANS_BOTH=%s\\n' "$([[ "$_wd_prompt_sans_telemetry" == "$_wd_prompt_sans_stack_telemetry" ]] && echo yes || echo no)"
"""
    result = run_bash(
        tmp_path,
        script,
        extra_env={
            **env,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home"),
        },
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return control, log_file.read_text(encoding="utf-8"), values, task_dir


@pytest.mark.parametrize("prompt_files", ["false", "true"], ids=["argv", "prompt-files"])
def test_a_refused_flag_gets_one_more_call_without_it_and_the_read_sentence(
    tmp_path: pathlib.Path, prompt_files: str
) -> None:
    control, log_text, values, task_dir = _dispatch(tmp_path, prompt_files=prompt_files)

    assert call_count(control) == 2
    assert _FLAG in call_argv(control, 1)
    assert _FLAG not in call_argv(control, 2)
    assert _STACK_SENTENCE in call_prompt(control, 1)
    second = call_prompt(control, 2)
    assert _READ_SENTENCE in second and "already in your system prompt" not in second
    assert values["EXIT"] == "0" and values["STACK_FILE"] == ""
    assert "## State\nDONE" in (task_dir / "status.md").read_text(encoding="utf-8")
    memo = pathlib.Path(values["MEMO"])
    assert memo.is_file() and memo.parent.name == f"wake-batch-coder-1700000000.{memo.parent.name.rsplit('.', 1)[1]}"
    assert memo.parent.parent == tmp_path / "temp"
    lines = log_text.splitlines()
    assert [line for line in lines if line.startswith("error:   ")] == [f"error:   {_ERROR_KEY}"], log_text
    at = lines.index(f"error:   {_ERROR_KEY}")
    assert lines[at + 1].startswith("message: ") and "[providers] stack_in_system_prompt" in lines[at + 1]
    remedy = lines[at + 2]
    assert remedy.startswith("remedy:  sed -i 's/^[[:space:]]*stack_in_system_prompt") and "<" not in remedy
    assert remedy.endswith(str(tmp_path / "kanban" / "kanban.cfg"))


def test_with_no_kanban_root_the_remedy_names_the_install_kanban_cfg_not_a_home_path(tmp_path: pathlib.Path) -> None:
    control, log_text, values, _ = _dispatch(tmp_path, unrooted=True)

    assert call_count(control) == 2
    lines = log_text.splitlines()
    at = lines.index(f"error:   {_ERROR_KEY}")
    assert "KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH are both unset" in lines[at + 1], log_text
    remedy = lines[at + 2]
    assert remedy.endswith(" " + str(_TEAM_DIR / "kanban.cfg")), remedy
    assert str(tmp_path / "home") not in log_text, log_text
    assert list((tmp_path / "home" / "pgai_agent_kanban").iterdir()) == []


def test_a_second_failure_after_the_retry_is_the_calls_own_result(tmp_path: pathlib.Path) -> None:
    control, log_text, values, _ = _dispatch(tmp_path, mode="fail", fail_text=STACK_FLAG_REJECTION_LINE)

    assert call_count(control) == 2
    assert _FLAG not in call_argv(control, 2)
    assert values["EXIT"] == "1"
    assert log_text.count(_ERROR_KEY) == 1


@pytest.mark.parametrize("fail_text", [_CLI_TOO_OLD, "stub provider failure"], ids=["cli-too-old", "other"])
def test_cli_too_old_and_other_failures_take_their_existing_path(tmp_path: pathlib.Path, fail_text: str) -> None:
    control, log_text, values, _ = _dispatch(tmp_path, mode="fail", fail_text=fail_text)

    assert call_count(control) == 1
    assert _FLAG in call_argv(control, 1)
    assert values["EXIT"] == "1"
    assert not pathlib.Path(values["MEMO"]).exists()
    assert _ERROR_KEY not in log_text
    assert values["REFUSED"] == ("yes" if fail_text == _CLI_TOO_OLD else "no")
    assert ("provider-claude-cli-too-old-for-model" in log_text) == (fail_text == _CLI_TOO_OLD)


def test_with_the_feedback_block_the_retry_keeps_it_and_the_safeguard_copy_loses_the_stack(
    tmp_path: pathlib.Path,
) -> None:
    control, _, values, _ = _dispatch(tmp_path, gate=True)

    assert call_count(control) == 2
    second = call_prompt(control, 2)
    assert second.endswith(_BLOCK) and _READ_SENTENCE in second
    assert values["SANS_TELEMETRY_IS_SANS_BOTH"] == "yes"


def test_the_batch_memo_crosses_the_watchdog_subshell_and_a_new_batch_names_a_new_folder(
    tmp_path: pathlib.Path,
) -> None:
    script = f"""
export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=coder WAKE_START_EPOCH=1700000000
source scripts/lib/temp.sh
source scripts/lib/wake_driver_stack_fallback.sh
if [[ "${{WRITE_MEMO:-}}" == yes ]]; then
  ( mkdir -p "$(wd_batch_temp_dir)" && : > "$(wd_stack_flag_refused_memo)" ) &
  wait $!
fi
wd_stack_flag_refused_this_batch && echo SEEN=yes || echo SEEN=no
echo "DIR=$(wd_batch_temp_dir)"
"""
    env = {"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")}
    first = run_bash(tmp_path, script, extra_env={**env, "WRITE_MEMO": "yes"})
    second = run_bash(tmp_path, script, extra_env=env)

    assert "SEEN=yes" in first.stdout, first.stderr
    assert "SEEN=no" in second.stdout, second.stderr
    first_dir = next(line for line in first.stdout.splitlines() if line.startswith("DIR="))
    second_dir = next(line for line in second.stdout.splitlines() if line.startswith("DIR="))
    assert first_dir != second_dir and first_dir.startswith(f"DIR={tmp_path / 'temp'}/wake-batch-coder-1700000000.")
