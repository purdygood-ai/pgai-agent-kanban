"""
test_wake_claude_llm_thinking_bash.py
======================================
Behavioral unit tests for the [providers] llm_thinking_enabled wiring: the
value is checked once by config_loader.sh's load_config and the Claude
provider (team/scripts/lib/provider_claude.sh, provider_dispatch) reads the
checked value through config_llm_thinking_enabled.

Each test writes a sandbox kanban root (kanban.cfg plus one project
directory and a fixture task status.md), puts a fake ``claude`` first on
PATH that records its argv and prints a minimal ``--output-format json``
response, sources the REAL config_loader.sh, provider_claude.sh and
wake_driver_invoke.sh, runs load_config, and dispatches through the real
_wd_run_provider_and_capture_tokens -> provider_dispatch path:

  * false        -> the CLI receives ``--thinking disabled`` (adjacent tokens)
  * true, absent -> the CLI receives no ``--thinking`` at all
  * invalid      -> load_config warns once and parks one operator inbox
                    entry; the dispatch still reaches the CLI, without
                    ``--thinking disabled``, exits 0, and leaves the task's
                    ``## Zero Progress`` record as it was
  * an invalid llm_effort is still refused by resolve_role_effort.

No live kanban.cfg is read: every path is under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import re
import stat
import subprocess

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_SCRIPT_DIR = _TEAM_DIR / "scripts" / "wake"
_INI_PARSER = _TEAM_DIR / "scripts" / "lib" / "ini_parser.sh"
_CONFIG_LOADER = _TEAM_DIR / "scripts" / "lib" / "config_loader.sh"
_PROVIDER = _TEAM_DIR / "scripts" / "lib" / "provider_claude.sh"
_DRIVER_INVOKE = _TEAM_DIR / "scripts" / "lib" / "wake_driver_invoke.sh"

_FAKE_CLAUDE = """\
#!/usr/bin/env bash
printf '%s\\n' "$@" > "$ARGV_CAPTURE_FILE"
cat <<'JSON'
{"type":"result","result":"ok","usage":{"input_tokens":1,"output_tokens":1},"total_cost_usd":0.001}
JSON
exit 0
"""

_STATUS = """\
# Status

## State
WORKING

## Zero Progress
- count: 1
- last_cycle: 2026-01-01T00:00:00+00:00
"""


def _sandbox(tmp_path: pathlib.Path, *, thinking: str | None, effort: str | None = None) -> pathlib.Path:
    """A sandbox kanban root: kanban.cfg, project alpha, one WORKING fixture task."""
    root = tmp_path / "root"
    task = root / "projects" / "alpha" / "tasks" / "CODER-20260101-001-fixture"
    task.mkdir(parents=True)
    (task / "status.md").write_text(_STATUS, encoding="utf-8")
    lines = ["[providers]", "active = claude"]
    if thinking is not None:
        lines.append(f"llm_thinking_enabled = {thinking}")
    if effort is not None:
        lines.append(f"llm_effort = {effort}")
    (root / "kanban.cfg").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"
    fake.write_text(_FAKE_CLAUDE, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return root


def _status_file(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / "alpha" / "tasks" / "CODER-20260101-001-fixture" / "status.md"


def _dispatch(tmp_path: pathlib.Path, root: pathlib.Path) -> subprocess.CompletedProcess:
    """load_config on the sandbox cfg, then one real provider dispatch."""
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    harness = f"""
set -uo pipefail
export SCRIPT_DIR={str(_SCRIPT_DIR)!r}
export AGENT=coder
source {str(_INI_PARSER)!r}
source {str(_CONFIG_LOADER)!r}
load_config {str(root / "kanban.cfg")!r}
echo "LOAD_EXIT=$?"
unset PGAI_CODER_EFFORT
source {str(_PROVIDER)!r}
source {str(_DRIVER_INVOKE)!r}
log() {{ echo "[$(date -Iseconds)] wake(${{AGENT}}): $*" | tee -a "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}
prompt="test prompt"
selected_model=""
model_source="test model source"
selected_effort=""
effort_source=""
task_id="CODER-20260101-001-fixture"
task_artifact_dir={str(artifacts)!r}
task_log_dir={str(_status_file(root).parent / "logs")!r}
SUBAGENT="coder"
LOG_FILE={str(tmp_path / "wake.log")!r}
_wd_run_provider_and_capture_tokens
echo "PROVIDER_AGENT_EXIT_CODE=${{PROVIDER_AGENT_EXIT_CODE}}"
"""
    env = dict(os.environ)
    for name in ("PGAI_CODER_EFFORT", "PGAI_PROJECT_NAME", "PGAI_WAKE_BATCH_PROJECT", "STOP_FILE"):
        env.pop(name, None)
    env["PATH"] = f"{tmp_path / 'bin'}:{env.get('PATH', '')}"
    env["ARGV_CAPTURE_FILE"] = str(tmp_path / "argv.txt")
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "temp")
    return subprocess.run(["bash", "-c", harness], capture_output=True, text=True, env=env, timeout=60)


def _argv(tmp_path: pathlib.Path) -> list[str] | None:
    """The fake CLI's argv, or None when it was never started."""
    capture = tmp_path / "argv.txt"
    return capture.read_text(encoding="utf-8").splitlines() if capture.exists() else None


def _detail(result: subprocess.CompletedProcess) -> str:
    return f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"


def test_thinking_disabled_when_cfg_false(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path, thinking="false")

    result = _dispatch(tmp_path, root)

    assert "PROVIDER_AGENT_EXIT_CODE=0" in result.stdout, _detail(result)
    argv = _argv(tmp_path)
    assert argv is not None and "--thinking" in argv, _detail(result)
    assert argv[argv.index("--thinking") + 1] == "disabled", argv


@pytest.mark.parametrize("thinking", ["true", None], ids=["true", "absent"])
def test_thinking_flag_not_appended_when_cfg_true_or_absent(tmp_path: pathlib.Path, thinking: str | None) -> None:
    root = _sandbox(tmp_path, thinking=thinking)

    result = _dispatch(tmp_path, root)

    assert "PROVIDER_AGENT_EXIT_CODE=0" in result.stdout, _detail(result)
    argv = _argv(tmp_path)
    assert argv is not None and "--thinking" not in argv, _detail(result)
    assert "llm_thinking_enabled" not in result.stderr, _detail(result)


@pytest.mark.parametrize("bad_value", ["flase", "yes", "off", "1", "enabled"])
def test_invalid_thinking_value_warns_at_load_and_dispatch_reaches_the_cli(
    tmp_path: pathlib.Path, bad_value: str
) -> None:
    root = _sandbox(tmp_path, thinking=bad_value)
    status_before = _status_file(root).read_text(encoding="utf-8")

    result = _dispatch(tmp_path, root)

    assert "LOAD_EXIT=0" in result.stdout, _detail(result)
    assert "PROVIDER_AGENT_EXIT_CODE=0" in result.stdout, _detail(result)
    argv = _argv(tmp_path)
    assert argv is not None and "--thinking" not in argv, _detail(result)
    warnings = [line for line in result.stderr.splitlines() if "WARNING" in line and "llm_thinking_enabled" in line]
    assert len(warnings) == 1 and f"'{bad_value}'" in warnings[0] and "true|false" in warnings[0], _detail(result)
    inbox = (root / "projects" / "alpha" / "operator-inbox.md").read_text(encoding="utf-8")
    assert re.findall(r"^### (INBOX-\d+)", inbox, re.M) == ["INBOX-0001"], inbox
    assert _status_file(root).read_text(encoding="utf-8") == status_before


def test_invalid_effort_is_still_refused_with_a_valid_thinking_flag(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path, thinking="false", effort="ludicrous")
    script = (
        f"source {str(_INI_PARSER)!r}\nsource {str(_CONFIG_LOADER)!r}\n"
        f"load_config {str(root / 'kanban.cfg')!r}\nunset PGAI_CODER_EFFORT\n"
        'resolve_role_effort coder claude\necho "RESOLVE_EXIT=$?"\n'
    )
    env = dict(os.environ)
    env.pop("PGAI_CODER_EFFORT", None)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "temp")

    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)

    assert "RESOLVE_EXIT=1" in result.stdout, _detail(result)
    assert "config_loader.providers.invalid_effort" in result.stderr, _detail(result)


def test_provider_reads_the_thinking_flag_through_the_checked_accessor() -> None:
    """provider_claude.sh asks config_llm_thinking_enabled and keeps no refusal of its own."""
    content = _PROVIDER.read_text(encoding="utf-8")

    assert "--thinking disabled" in content
    assert "config_llm_thinking_enabled" in content
    assert "config_get providers llm_thinking_enabled" not in content


def test_wake_codex_provider_wires_reasoning_effort_override() -> None:
    """Structural: provider_codex.sh wires a ``-c model_reasoning_effort=<value>`` override."""
    content = (_TEAM_DIR / "scripts" / "lib" / "provider_codex.sh").read_text(encoding="utf-8")

    assert "model_reasoning_effort" in content
