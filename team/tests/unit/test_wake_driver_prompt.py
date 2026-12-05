"""
test_wake_driver_prompt.py
==========================
Unit tests for _wd_build_task_prompt (team/scripts/lib/wake_driver_prompt.sh),
the stage that composes the dispatch prompt body. Each test sources the real
config_loader.sh and wake_driver_invoke.sh (which sources the prompt stage
itself) under a log() stub, loads a throwaway kanban.cfg, sets the variables
wd_invoke_task's frame holds, calls the builder, and compares the body with a
golden captured from the builder as it composed the body before the first
sentence became key-gated.

  - The builder is defined in the prompt stage alone, and the invoke stage
    sources it from its self-source block.
  - [providers] prompt_files false: the body is byte-identical to the golden,
    with and without the verbose and documentation-feedback blocks.
  - prompt_files absent or true: the body differs from the golden only in its
    first line, which reads "You are the <role> agent for the kanban task at
    <task dir>."
  - _wd_prompt_sans_telemetry is the body without the documentation-feedback
    block, whatever the key says.
  - [providers] stack_in_system_prompt true under the real Claude provider
    lib: <task dir>/logs/governance-stack.md holds the stack files in order,
    project README last, PROVIDER_STACK_FILE names it, and the body differs
    from the key-off body only in the governance sentence;
    _wd_prompt_sans_stack is the key-off body. False, absent or invalid,
    the Codex provider lib, or a stack file that cannot be written: no
    stack file, a blank PROVIDER_STACK_FILE and the key-off body.
  - Key true after the CLI refused the stack flag earlier in the wake batch
    (the batch memo): no stack file and the key-off body, with one log line
    naming the memo; _wd_prompt_sans_stack_telemetry is the key-off body
    without the documentation-feedback block.

The code-graph paragraph and the temp-subtree resolver are stubbed with fixed
text: their own tests cover them, and the golden pins only the builder.
Paths under tmp_path read as <TMP> in the goldens.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.log_stub import make_log_stub_fragment
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PROMPT_LIB = _TEAM_DIR / "scripts" / "lib" / "wake_driver_prompt.sh"
_INVOKE_LIB = _TEAM_DIR / "scripts" / "lib" / "wake_driver_invoke.sh"
_GOLDEN_DIR = _TEAM_DIR / "tests" / "fixtures" / "golden"
_TASK = "CODER-20260101-001-prompt-body"
_PROJECT = "sample"

# case name -> (verbose block on, documentation-feedback block on)
_CASES = {
    "plain": (False, False),
    "verbose": (True, False),
    "feedback": (False, True),
    "verbose_feedback": (True, True),
}


def _golden(case: str) -> str:
    return (_GOLDEN_DIR / f"wake_prompt_body_{case}.txt").read_text(encoding="utf-8")


def _build(
    tmp_path: pathlib.Path,
    *,
    verbose: bool,
    feedback: bool,
    prompt_files: str | None,
    stack: str | None = None,
    provider: str | None = None,
    before: str = "",
) -> tuple[str, str]:
    """Run the real builder; return (body, _wd_prompt_sans_telemetry) with tmp_path read as <TMP>.

    *stack* is the [providers] stack_in_system_prompt line's value (None: no
    line); *provider* names a real provider lib to source first (None: none).
    The builder's PROVIDER_STACK_FILE, _wd_prompt_sans_stack and
    _wd_prompt_sans_stack_telemetry go to stack-file.out, sans-stack.out and
    sans-stack-telemetry.out beside the body. *before* is bash run just
    before the builder.
    """
    kanban = tmp_path / "kanban"
    task_dir = kanban / "projects" / _PROJECT / "tasks" / _TASK
    (task_dir / "logs").mkdir(parents=True, exist_ok=True)
    cfg = kanban / "kanban.cfg"
    key_line = "" if prompt_files is None else f"prompt_files = {prompt_files}\n"
    key_line += "" if stack is None else f"stack_in_system_prompt = {stack}\n"
    cfg.write_text(f"[providers]\nactive = claude\n{key_line}", encoding="utf-8")
    log_file = tmp_path / "wake.log"
    body_file = tmp_path / "body.out"
    sans_file = tmp_path / "sans.out"
    provider_lib = "" if provider is None else f"SCRIPT_DIR=scripts/wake\nsource scripts/lib/provider_{provider}.sh\n"
    script = (
        make_log_stub_fragment(log_file)
        + "\nsource scripts/lib/temp.sh\nsource scripts/lib/read_order.sh\n"
        + f"source scripts/lib/config_loader.sh\nload_config '{cfg}'\n{provider_lib}source '{_INVOKE_LIB}'\n"
        # Stubs for the stages the builder calls, defined after the sources so they win.
        + "wd_codegraph_paragraph() { _prompt_working_dir_override+=$'\\nCode graph: (fixed test paragraph)'; }\n"
        + 'wake_bracket_compute_temp_subtree() { printf \'%s/scratch/%s\' "$TEAM_ROOT" "$1"; }\n'
        + f"_resolve_training_gate() {{ echo {'true' if feedback else 'false'}; }}\n"
        + f"SUBAGENT=coder\nrole=CODER\ntask_id={_TASK}\n_CURRENT_PROJECT={_PROJECT}\n"
        + f"TEAM_ROOT='{kanban}'\nKANBAN_ROOT='{kanban}'\nLOG_FILE='{log_file}'\n"
        + f"task_dir='{task_dir}'\ntask_readme='{task_dir}/README.md'\ntask_status='{task_dir}/status.md'\n"
        + f"task_log_dir='{task_dir}/logs'\ntask_artifact_dir='{task_dir}/artifacts'\n"
        + f"_task_worktree_path='{tmp_path}/worktree'\n_task_feature_branch=ai_feature/{_TASK}\n"
        + f"project_readme_line=' and your project README at {kanban}/projects/{_PROJECT}/README.md'\n"
        + "role_reminder='Role reminder: you are CODER.'\n"
        + f"_debug_gate={'true' if verbose else 'false'}\n"
        + "prompt=''\n_wd_prompt_sans_telemetry=''\n_wd_telemetry_gate_active=false\n"
        + "unset PGAI_REASONING_TRACE\n"
        + before
        + f"_wd_build_task_prompt\nprintf '%s' \"$prompt\" > '{body_file}'\n"
        + f"printf '%s' \"$_wd_prompt_sans_telemetry\" > '{sans_file}'\n"
        + f"printf '%s' \"${{PROVIDER_STACK_FILE:-}}\" > '{tmp_path}/stack-file.out'\n"
        + f"printf '%s' \"$_wd_prompt_sans_stack\" > '{tmp_path}/sans-stack.out'\n"
        + f"printf '%s' \"${{_wd_prompt_sans_stack_telemetry:-}}\" > '{tmp_path}/sans-stack-telemetry.out'\n"
    )
    result = run_bash(tmp_path, script, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")})
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

    def _relative(text: str) -> str:
        return text.replace(str(tmp_path), "<TMP>")

    return _relative(body_file.read_text(encoding="utf-8")), _relative(sans_file.read_text(encoding="utf-8"))


def _defined_in(path: pathlib.Path) -> bool:
    return re.search(r"^_wd_build_task_prompt\(\)\s*\{", path.read_text(encoding="utf-8"), re.MULTILINE) is not None


def test_builder_lives_in_the_prompt_stage_alone_and_invoke_sources_it() -> None:
    assert _defined_in(_PROMPT_LIB)
    assert not _defined_in(_INVOKE_LIB)
    source_line = r'^source\s+"\$\{_WAKE_DRIVER_INVOKE_LIB_DIR\}/wake_driver_prompt\.sh"'
    assert re.search(source_line, _INVOKE_LIB.read_text(encoding="utf-8"), re.MULTILINE)


@pytest.mark.parametrize("case", list(_CASES))
def test_key_false_body_is_byte_identical_to_the_golden(tmp_path: pathlib.Path, case: str) -> None:
    verbose, feedback = _CASES[case]

    body, _ = _build(tmp_path, verbose=verbose, feedback=feedback, prompt_files="false")

    assert body == _golden(case)


@pytest.mark.parametrize("prompt_files", [None, "true"], ids=["absent", "true"])
@pytest.mark.parametrize("case", list(_CASES))
def test_key_on_body_differs_from_the_golden_only_in_its_first_sentence(
    tmp_path: pathlib.Path, case: str, prompt_files: str | None
) -> None:
    verbose, feedback = _CASES[case]
    golden_first, golden_rest = _golden(case).split("\n", 1)

    body, _ = _build(tmp_path, verbose=verbose, feedback=feedback, prompt_files=prompt_files)

    first, rest = body.split("\n", 1)
    task_dir = f"<TMP>/kanban/projects/{_PROJECT}/tasks/{_TASK}"
    assert golden_first == f"Use the coder subagent to process the kanban task at {task_dir}."
    assert first == f"You are the coder agent for the kanban task at {task_dir}."
    assert rest == golden_rest


@pytest.mark.parametrize("prompt_files", [None, "false"], ids=["absent", "false"])
@pytest.mark.parametrize("verbose", [False, True], ids=["quiet", "verbose"])
def test_sans_telemetry_copy_is_the_body_without_the_feedback_block(
    tmp_path: pathlib.Path, verbose: bool, prompt_files: str | None
) -> None:
    without_block, _ = _build(tmp_path / "off", verbose=verbose, feedback=False, prompt_files=prompt_files)
    with_block, sans = _build(tmp_path / "on", verbose=verbose, feedback=True, prompt_files=prompt_files)

    assert sans.replace("<TMP>/on", "<TMP>") == without_block.replace("<TMP>/off", "<TMP>")
    assert with_block.startswith(sans) and "## Documentation Feedback" in with_block[len(sans) :]


# The fallback stack (no read-order manifest under the test root), then the project README.
_STACK_FILES = ("DIRECTIVES.md", "OVERVIEW.md", "SOP-core.md", "README.md", "roles/CODER.md")
_READ_OPEN = "Before starting, read the governance stack: "
_READ_CLOSE = ". The role file is your procedure."


def _write_stack_files(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    """Write the files the composer names under tmp_path's kanban root; return them in reading order."""
    kanban = tmp_path / "kanban"
    paths = [kanban / rel for rel in _STACK_FILES] + [kanban / "projects" / _PROJECT / "README.md"]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"contents of {path.name}\n", encoding="utf-8")
    return paths


def _stack_file(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "kanban" / "projects" / _PROJECT / "tasks" / _TASK / "logs" / "governance-stack.md"


def _out(tmp_path: pathlib.Path, name: str) -> str:
    return (tmp_path / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("prompt_files", [None, "false"], ids=["files", "argv"])
@pytest.mark.parametrize("case", list(_CASES))
def test_key_true_claude_writes_the_stack_file_and_swaps_only_the_governance_sentence(
    tmp_path: pathlib.Path, case: str, prompt_files: str | None
) -> None:
    verbose, feedback = _CASES[case]
    _write_stack_files(tmp_path / "off")
    files = _write_stack_files(tmp_path / "on")

    key_off, _ = _build(
        tmp_path / "off", verbose=verbose, feedback=feedback, prompt_files=prompt_files, provider="claude"
    )
    body, _ = _build(
        tmp_path / "on", verbose=verbose, feedback=feedback, prompt_files=prompt_files, stack="true", provider="claude"
    )

    stack_file = _stack_file(tmp_path / "on")
    assert _out(tmp_path / "on", "stack-file.out") == str(stack_file)
    assert stack_file.read_text(encoding="utf-8") == "".join(f"# File: {p}\n{p.read_text()}" for p in files)
    read_line = next(line for line in key_off.splitlines() if line.startswith(_READ_OPEN))
    listed = read_line[len(_READ_OPEN) : -len(_READ_CLOSE)]
    assert listed.endswith(f"then your project README at <TMP>/kanban/projects/{_PROJECT}/README.md")
    stack_line = (
        f"Your governance stack — {listed} — is already in your system prompt; do not read those files."
        " The role file is your procedure."
    )
    assert body == key_off.replace(read_line, stack_line)
    assert "read the governance stack" not in body
    assert _out(tmp_path / "on", "sans-stack.out").replace(str(tmp_path / "on"), "<TMP>") == key_off
    assert "contents of" not in _out(tmp_path / "on", "wake.log")


@pytest.mark.parametrize("stack", [None, "false", "bogus"], ids=["absent", "false", "invalid"])
@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_key_off_or_codex_writes_no_stack_file_and_keeps_the_golden_body(
    tmp_path: pathlib.Path, stack: str | None, provider: str
) -> None:
    _write_stack_files(tmp_path)

    body, _ = _build(tmp_path, verbose=False, feedback=False, prompt_files="false", stack=stack, provider=provider)

    assert body == _golden("plain")
    assert not _stack_file(tmp_path).exists()
    assert _out(tmp_path, "stack-file.out") == ""
    assert _out(tmp_path, "sans-stack.out").replace(str(tmp_path), "<TMP>") == body


def test_key_true_under_codex_writes_no_stack_file_and_keeps_the_read_sentence(tmp_path: pathlib.Path) -> None:
    _write_stack_files(tmp_path)

    body, _ = _build(tmp_path, verbose=False, feedback=False, prompt_files="false", stack="true", provider="codex")

    assert body == _golden("plain")
    assert not _stack_file(tmp_path).exists()
    assert _out(tmp_path, "stack-file.out") == ""


@pytest.mark.parametrize("failure", ["unreadable_file", "unwritable_folder"])
def test_key_true_with_an_unwritable_stack_file_delivers_as_the_key_false(tmp_path: pathlib.Path, failure: str) -> None:
    files = _write_stack_files(tmp_path)
    logs = _stack_file(tmp_path).parent
    logs.mkdir(parents=True, exist_ok=True)
    if failure == "unreadable_file":
        files[-1].unlink()
    else:
        logs.chmod(0o555)
    try:
        body, _ = _build(tmp_path, verbose=False, feedback=False, prompt_files="false", stack="true", provider="claude")
    finally:
        logs.chmod(0o755)

    assert body == _golden("plain")
    assert not _stack_file(tmp_path).exists()
    assert _out(tmp_path, "stack-file.out") == ""
    warnings = [line for line in _out(tmp_path, "wake.log").splitlines() if "governance stack file" in line]
    assert len(warnings) == 1 and str(_stack_file(tmp_path)) in warnings[0] and "WARNING" in warnings[0]


_MEMO_LINE = "[providers] stack_in_system_prompt reads false for this dispatch"


@pytest.mark.parametrize("memo", [True, False], ids=["batch-memo", "no-memo"])
def test_key_true_after_the_cli_refused_the_flag_this_batch_delivers_as_the_key_false(
    tmp_path: pathlib.Path, memo: bool
) -> None:
    _write_stack_files(tmp_path / "off")
    _write_stack_files(tmp_path / "on")
    before = 'mkdir -p "$(wd_batch_temp_dir)"\n: > "$(wd_stack_flag_refused_memo)"\n' if memo else ""

    common = {"verbose": False, "feedback": True, "prompt_files": "false", "provider": "claude"}
    key_off, key_off_sans = _build(tmp_path / "off", **common)
    body, sans = _build(tmp_path / "on", stack="true", before=before, **common)

    log_lines = [line for line in _out(tmp_path / "on", "wake.log").splitlines() if _MEMO_LINE in line]
    sans_both = _out(tmp_path / "on", "sans-stack-telemetry.out").replace(str(tmp_path / "on"), "<TMP>")
    assert sans_both == key_off_sans
    if not memo:
        assert _stack_file(tmp_path / "on").exists() and not log_lines
        assert "read the governance stack" not in sans
        return
    assert body == key_off
    assert not _stack_file(tmp_path / "on").exists()
    assert _out(tmp_path / "on", "stack-file.out") == ""
    assert len(log_lines) == 1 and "stack-flag-refused" in log_lines[0]
