"""scripts/project-summary.sh: the environment its model calls run in, with --llm and without it,
and the calls themselves -- one of the active provider's CLI per item, with the summary model."""

from __future__ import annotations

import os
import pathlib
import time

import pytest

from pgai_agent_kanban.reports import project_summary
from tests.fixtures.claude_provider_stub import (
    call_argv,
    call_count,
    call_env,
    call_prompt,
    set_stub_hang_seconds,
    set_stub_mode,
)
from tests.fixtures.codex_provider_stub import install_codex_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.session_guard import guarded_processes
from tests.unit.shell_harness import BashResult, run_bash

_PACKAGE = pathlib.Path(__file__).resolve().parents[3] / "pgai_agent_kanban"

BUG = "# BUG-0001: the boot is slow\n\n**Severity:** low\n\n## Status\nopen\n\n## Symptom\nThe boot takes a minute.\n"


@pytest.fixture
def summary_root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project-a holds one bug, with the package the script runs installed in it."""
    (two_project_root / "pgai_agent_kanban").symlink_to(_PACKAGE, target_is_directory=True)
    bugs = two_project_root / "projects" / "project-a" / "bugs"
    bugs.mkdir(parents=True, exist_ok=True)
    (bugs / "BUG-0001-the-boot-is-slow.md").write_text(BUG, encoding="utf-8")
    return two_project_root


BUG_2 = "# BUG-0002: the fan is loud\n\n**Severity:** low\n\n## Status\nopen\n\n## Symptom\nThe fan never stops.\n"

_SUMMARY_CALL = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "lib" / "summary_model_call.sh"


def _summary(tmp_path: pathlib.Path, root: pathlib.Path, bin_dir: pathlib.Path, *args: str, path_dirs=()) -> BashResult:
    """Run project-summary.sh for project-a with *args*, *bin_dir* (the active provider's stand-in) first on PATH."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[bin_dir, *path_dirs],
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )
    return run_bash(tmp_path, f"bash scripts/project-summary.sh --project project-a {' '.join(args)}", base_env=env)


@pytest.mark.rule("PROJ-18")
def test_with_llm_the_cli_gets_what_secrets_and_claude_env_set_and_no_output_shows_it(
    tmp_path, summary_root, stand_in_claude, wake_env_files
):
    wake_env_files.write(summary_root)

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir, "--llm")

    assert result.returncode == 0, result.stderr
    assert call_count(stand_in_claude.control_dir) >= 1
    assert wake_env_files.received(call_env(stand_in_claude.control_dir, 1)) == wake_env_files.expected
    outputs = (summary_root / "logs", summary_root / "projects", tmp_path / "temp")
    assert wake_env_files.leaked(result.stdout, result.stderr, folders=outputs) == []


@pytest.mark.rule("PROJ-18")
@pytest.mark.parametrize(
    ("broken", "error"),
    [
        pytest.param("secrets", "wake_secrets.syntax_error", id="secrets"),
        pytest.param("claude-env", "env_bootstrap.claude_env_syntax_error", id="claude-env"),
    ],
)
def test_with_llm_a_file_with_a_syntax_error_is_refused_before_any_cli_starts(
    tmp_path, summary_root, stand_in_claude, wake_env_files, broken, error
):
    wake_env_files.write(summary_root, broken=broken)

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir, "--llm")

    assert result.returncode == 1
    assert error in result.stderr
    assert call_count(stand_in_claude.control_dir) == 0
    assert "BUG-0001" not in result.stdout


@pytest.mark.rule("PROJ-18")
def test_without_llm_a_broken_secrets_file_stops_nothing_and_no_cli_starts(
    tmp_path, summary_root, stand_in_claude, wake_env_files
):
    wake_env_files.write(summary_root, broken="secrets")

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir)

    assert result.returncode == 0, result.stderr
    assert "BUG-0001" in result.stdout
    assert "wake_secrets.syntax_error" not in result.stderr
    assert call_count(stand_in_claude.control_dir) == 0


def _use_provider(root: pathlib.Path, provider: str, *, summary: str = "", default: str = "") -> None:
    """Make *provider* the active one in *root*'s kanban.cfg, its models section holding *summary* and *default*."""
    with (root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[providers]\nactive = {provider}\n\n[models.{provider}]\ndefault = {default}\nsummary = {summary}\n")


@pytest.fixture
def stand_in_codex(tmp_path: pathlib.Path):
    """A stand-in ``codex`` (tests/fixtures/codex_provider_stub.py) in a PATH folder of its own: (bin, control)."""
    bin_dir, control_dir = tmp_path / "stand-in-codex-bin", tmp_path / "stand-in-codex-control"
    install_codex_provider_stub(bin_dir, control_dir)
    return bin_dir, control_dir


@pytest.mark.rule("PROJ-19")
@pytest.mark.parametrize(
    ("summary", "default", "model_args"),
    [
        pytest.param("m-sum", "m-def", ["--model", "m-sum"], id="summary"),
        pytest.param("", "m-def", ["--model", "m-def"], id="section-default"),
        pytest.param("", "", [], id="no-model-option"),
    ],
)
def test_with_llm_each_item_is_one_claude_call_with_the_summary_model(
    tmp_path, summary_root, stand_in_claude, stand_in_codex, summary, default, model_args
):
    _use_provider(summary_root, "claude", summary=summary, default=default)

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir, "--llm", path_dirs=[stand_in_codex[0]])

    assert result.returncode == 0, result.stderr
    assert call_count(stand_in_claude.control_dir) == 1
    assert call_count(stand_in_codex[1]) == 0
    argv = call_argv(stand_in_claude.control_dir, 1)
    assert [a for a in argv if a in ("--model", "m-sum", "m-def")] == model_args
    assert "The boot takes a minute." in call_prompt(stand_in_claude.control_dir, 1)
    assert "stub agent completed the task" in result.stdout


@pytest.mark.rule("PROJ-19")
def test_with_llm_and_codex_active_the_codex_cli_gets_the_summary_model_and_claude_never_starts(
    tmp_path, summary_root, stand_in_claude, stand_in_codex
):
    codex_bin, codex_control = stand_in_codex
    _use_provider(summary_root, "codex", summary="m-sum")

    result = _summary(tmp_path, summary_root, codex_bin, "--llm", path_dirs=[stand_in_claude.bin_dir])

    assert result.returncode == 0, result.stderr
    assert call_count(codex_control) == 1
    assert call_count(stand_in_claude.control_dir) == 0
    argv = call_argv(codex_control, 1)
    assert argv[argv.index("-m") + 1] == "m-sum"
    assert "stub agent finished its turn" in result.stdout


@pytest.mark.rule("PROJ-19")
def test_with_llm_a_failed_call_warns_once_and_its_item_keeps_the_offline_one_liner(
    tmp_path, summary_root, stand_in_claude
):
    (summary_root / "projects" / "project-a" / "bugs" / "BUG-0002-the-fan-is-loud.md").write_text(BUG_2, encoding="utf-8")
    _use_provider(summary_root, "claude", summary="m-sum")
    set_stub_mode(stand_in_claude.control_dir, "safeguard-then-success")  # the first call, for the first bug file, exits 1
    offline = _summary(tmp_path, summary_root, stand_in_claude.bin_dir)

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir, "--llm")

    assert result.returncode == offline.returncode == 0, result.stderr
    assert call_count(stand_in_claude.control_dir) == 2
    warnings = [line for line in result.stderr.splitlines() if line.startswith("WARNING:")]
    assert len(warnings) == 1 and "BUG-0001" in warnings[0], result.stderr
    assert "[LLM error] The boot takes a minute." in result.stdout
    assert "stub agent completed the task" in result.stdout


@pytest.mark.rule("PROJ-19")
def test_a_call_that_does_not_answer_in_time_is_stopped_with_its_cli_and_the_item_keeps_its_one_liner(
    tmp_path, summary_root, stand_in_claude, monkeypatch, capsys
):
    _use_provider(summary_root, "claude", summary="m-sum")
    set_stub_mode(stand_in_claude.control_dir, "hang")
    set_stub_hang_seconds(stand_in_claude.control_dir, 120)
    marker = f"PGAI_SUMMARY_TIMEOUT_PROBE_{os.getpid()}"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[stand_in_claude.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(summary_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_SUMMARY_PROVIDER": "claude",
            "PGAI_SUMMARY_MODEL": "m-sum",
            marker: "1",
        },
    )
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert project_summary.LLM_CALL_TIMEOUT_SECONDS == 60  # the shipped bound, shortened for this test
    monkeypatch.setattr(project_summary, "LLM_CALL_TIMEOUT_SECONDS", 1)
    bug = project_summary.BugItem(summary_root / "projects" / "project-a" / "bugs" / "BUG-0001-the-boot-is-slow.md")

    started = time.monotonic()
    project_summary.apply_llm_summaries([bug], [], [], [], str(_SUMMARY_CALL))

    assert time.monotonic() - started < 15
    assert call_count(stand_in_claude.control_dir) == 1
    assert bug.oneliner == "[LLM error] The boot takes a minute."
    assert "WARNING: LLM summary for BUG-0001-the-boot-is-slow: model call did not answer within 1 seconds" in (
        capsys.readouterr().err
    )
    assert guarded_processes(f"{marker}=1") == []


@pytest.mark.rule("PROJ-20")
def test_with_llm_and_no_cli_of_the_active_provider_the_run_refuses_before_reading_any_item(
    tmp_path, summary_root, stand_in_claude
):
    _use_provider(summary_root, "codex", summary="m-sum")

    result = _summary(tmp_path, summary_root, stand_in_claude.bin_dir, "--llm")

    assert result.returncode == 1
    assert "project_summary.provider_cli_missing" in result.stderr
    assert "codex" in result.stderr and "'codex'" in result.stderr
    assert result.stdout == ""
    assert call_count(stand_in_claude.control_dir) == 0
