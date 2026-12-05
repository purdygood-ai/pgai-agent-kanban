"""
test_claude_effort_three_state_contract.py
============================================
Acceptance-gate suite for the reasoning-effort controls on the Claude wake
lane (v2.1.0-reasoning-effort-controls, Acceptance items 1-4).

Where team/tests/unit/test_wake_claude_effort_wiring.py
exercises provider_dispatch's command assembly and
_wd_run_provider_and_capture_tokens's token-capture threading with a
hand-picked selected_effort/effort_source pair, this suite ties the REAL
resolution function -- config_loader.sh's resolve_role_effort() -- to the
REAL command assembly and token capture in one process, so the three-state
contract (absent / valid / invalid) and the env-beats-cfg precedence are
proven end to end from cfg/env input through to the assembled claude
command, the wake-log narration, and the cost artifact -- not just at the
command-assembly layer in isolation.

v2.9.20-engine-decomposition split the former
wake_claude_provider.sh's single provider_invoke_agent function into the
four-function provider interface (lib/provider_claude.sh) plus a
provider-neutral token-capture orchestrator
(lib/wake_driver_invoke.sh: _wd_run_provider_and_capture_tokens). This suite
now feeds resolve_role_effort()'s output into the real
_wd_run_provider_and_capture_tokens, which in turn calls the real
provider_dispatch -- proving the resolution-to-dispatch-to-capture pipeline
end to end, not a reimplementation of any of it.

Tests source the REAL production config_loader.sh, provider_claude.sh, and
wake_driver_invoke.sh and invoke the real resolve_role_effort(),
provider_dispatch(), and _wd_run_provider_and_capture_tokens() functions
directly, with a fake ``claude`` executable placed first on PATH that
records its argv and emits a minimal ``--output-format json`` response.

Naming: function names describe behavior under test, never bug IDs or task
IDs (see roles/TESTER.md "Test Authoring Guidelines").
"""

from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import uuid

import pytest

from pgai_agent_kanban.lib.dispatch_prompt import handover_text

# ---------------------------------------------------------------------------
# Paths (relative to this file: team/tests/unit/ -> team/ -> repo root)
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_SCRIPT_DIR = _TEAM_DIR / "scripts" / "wake"
_INI_PARSER = _TEAM_DIR / "scripts" / "lib" / "ini_parser.sh"
_CONFIG_LOADER = _TEAM_DIR / "scripts" / "lib" / "config_loader.sh"
_PROVIDER = _TEAM_DIR / "scripts" / "lib" / "provider_claude.sh"
_DRIVER_INVOKE = _TEAM_DIR / "scripts" / "lib" / "wake_driver_invoke.sh"

# The assembled command shape with no model and no effort resolved --
# captured from the pre-effort behavior (identical to the baseline asserted
# in test_wake_claude_effort_wiring.py::test_no_effort_flag_when_absent).
# Compared verbatim below so an absent-effort regression that changes flag
# shape, order, or count is caught, not just "no --effort present".
_BASELINE_ABSENT_EFFORT_ARGV = [
    "--dangerously-skip-permissions",
    "-p",
    "test prompt",
    "--output-format",
    "json",
]

_FAKE_CLAUDE_SCRIPT = """\
#!/usr/bin/env bash
# Fake claude CLI for effort-contract tests: records argv, emits a minimal
# --output-format json response, exits 0.
printf '%s\\n' "$@" > "$ARGV_CAPTURE_FILE"
cat <<'JSON'
{"type":"result","result":"ok","usage":{"input_tokens":1,"output_tokens":1},"total_cost_usd":0.001,"modelUsage":{"claude-sonnet-4-6":{"inputTokens":1,"outputTokens":1,"costUSD":0.001}}}
JSON
exit 0
"""


def _write_fake_claude(bin_dir: pathlib.Path) -> pathlib.Path:
    """Install a fake `claude` executable at the front of a PATH bin dir."""
    fake = bin_dir / "claude"
    fake.write_text(_FAKE_CLAUDE_SCRIPT, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return fake


def _write_cfg(tmp_path: pathlib.Path, *, llm_effort: str | None, prompt_files: str | None = None) -> pathlib.Path:
    """A minimal kanban.cfg, with optional [providers] llm_effort and prompt_files keys."""
    lines = ["[providers]", "active = claude"]
    if llm_effort is not None:
        lines.append(f"llm_effort = {llm_effort}")
    if prompt_files is not None:
        lines.append(f"prompt_files = {prompt_files}")
    cfg = tmp_path / "kanban.cfg"
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cfg


def _base_env(tmp_path: pathlib.Path, bin_dir: pathlib.Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PGAI_CODER_EFFORT", None)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    return env


def _resolve_and_invoke(
    tmp_path: pathlib.Path,
    *,
    llm_effort: str | None,
    env_effort: str | None,
    prompt_files: str | None = None,
) -> subprocess.CompletedProcess:
    """Resolve reasoning-effort via the REAL resolve_role_effort() (fed by a
    real kanban.cfg and an optional real env var), then feed the resolved
    value/source straight into the REAL _wd_run_provider_and_capture_tokens()
    -- proving the resolution-to-dispatch-to-capture pipeline end to end in
    one subprocess.

    Returns the CompletedProcess. Callers inspect stdout markers
    (RESOLVE_EXIT=, ARGV file, log file, artifact dir) to make assertions.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _write_fake_claude(bin_dir)

    cfg = _write_cfg(tmp_path, llm_effort=llm_effort, prompt_files=prompt_files)
    log_file = tmp_path / "wake.log"
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir(exist_ok=True)
    argv_capture_file = tmp_path / "argv.txt"
    temp_root = tmp_path / "kanban_tmp"

    env = _base_env(tmp_path, bin_dir)
    if env_effort is not None:
        env["PGAI_CODER_EFFORT"] = env_effort
    env["ARGV_CAPTURE_FILE"] = str(argv_capture_file)

    # load_config's own per-role export loop populates PGAI_CODER_EFFORT from
    # cfg as a side effect (mirroring PGAI_<ROLE>_MODEL). When this test is
    # NOT exercising a genuine operator-set env override, that cfg-derived
    # export must be cleared before the harness's own resolve_role_effort
    # call below -- otherwise resolve_role_effort would see the now-set var
    # and misreport the source as "env" even though it originated from cfg
    # (the documented tier-blurring behavior the model mechanism already
    # has; the model-override test suite applies the same discipline).
    _unset_cfg_derived_export = "" if env_effort is not None else "unset PGAI_CODER_EFFORT\n"

    harness = f"""
set -uo pipefail
export SCRIPT_DIR={str(_SCRIPT_DIR)!r}
export AGENT=coder
export PGAI_AGENT_KANBAN_TEMP_DIR={str(temp_root)!r}
source {str(_INI_PARSER)!r}
source {str(_CONFIG_LOADER)!r}
load_config {str(cfg)!r}
{_unset_cfg_derived_export}
_resolved="$(resolve_role_effort coder)"
_resolve_exit=$?
echo "RESOLVE_EXIT=${{_resolve_exit}}"
if [[ ${{_resolve_exit}} -ne 0 ]]; then
  exit ${{_resolve_exit}}
fi
selected_effort="${{_resolved%%|*}}"
effort_source="${{_resolved#*|}}"
echo "RESOLVED_EFFORT=[${{selected_effort}}]"
echo "RESOLVED_SOURCE=[${{effort_source}}]"

source {str(_PROVIDER)!r}
source {str(_DRIVER_INVOKE)!r}

log() {{ echo "[$(date -Iseconds)] wake(${{AGENT}}): $*" | tee -a "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}

prompt="test prompt"
selected_model=""
model_source="test model source"
task_id="TASK-EFFORT-CONTRACT-TEST"
task_artifact_dir={str(artifact_dir)!r}
task_log_dir={str(tmp_path / "task" / "logs")!r}
SUBAGENT="coder"
LOG_FILE={str(log_file)!r}

_wd_run_provider_and_capture_tokens
echo "PROVIDER_AGENT_EXIT_CODE=${{PROVIDER_AGENT_EXIT_CODE}}"
"""

    result = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    return result


def _read_argv(tmp_path: pathlib.Path) -> list[str]:
    argv_capture_file = tmp_path / "argv.txt"
    if not argv_capture_file.exists():
        return []
    return argv_capture_file.read_text(encoding="utf-8").splitlines()


# ---------------------------------------------------------------------------
# State 1 of 3: absent -> no --effort flag; byte-identical to baseline.
# ---------------------------------------------------------------------------


def _key_on_baseline(tmp_path: pathlib.Path, argv: list[str]) -> list[str]:
    """The absent-effort command with prompt files on: the prompt arrives as
    the hand-over under a fresh session id (taken from *argv*)."""
    logs = tmp_path / "task" / "logs"
    status = str(tmp_path / "task" / "status.md")
    session_id = argv[argv.index("--session-id") + 1] if "--session-id" in argv else "<missing>"
    handover = handover_text("coder", "TASK-EFFORT-CONTRACT-TEST", status, [str(logs / "dispatch-prompt.md")])
    return [
        "--dangerously-skip-permissions",
        "--session-id",
        session_id,
        "-p",
        handover,
        "--output-format",
        "json",
    ]


@pytest.mark.parametrize("prompt_files", ["false", None], ids=["argv_delivery", "prompt_files"])
def test_absent_effort_state_matches_pre_change_baseline_command(
    tmp_path: pathlib.Path,
    prompt_files: str | None,
) -> None:
    """With neither [providers] llm_effort nor PGAI_CODER_EFFORT set,
    resolve_role_effort resolves nothing, no --effort flag is appended, and
    the assembled command is byte-identical to the pre-effort baseline --
    with [providers] prompt_files false; with it on (the default), the same
    command carries the hand-over and a fresh --session-id in place of the
    prompt text."""
    result = _resolve_and_invoke(tmp_path, llm_effort=None, env_effort=None, prompt_files=prompt_files)

    assert result.returncode == 0, f"harness failed:\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "RESOLVE_EXIT=0" in result.stdout
    assert "RESOLVED_EFFORT=[]" in result.stdout

    argv = _read_argv(tmp_path)
    expected = _BASELINE_ABSENT_EFFORT_ARGV if prompt_files == "false" else _key_on_baseline(tmp_path, argv)
    assert argv == expected, (
        f"Absent-effort command diverged from the pre-change baseline.\n" f"Expected: {expected}\nGot: {argv}"
    )
    if prompt_files is None:
        assert uuid.UUID(expected[2]).version == 4
        assert (tmp_path / "task" / "logs" / "dispatch-prompt.md").read_text(encoding="utf-8") == "test prompt"

    tokens_json = tmp_path / "artifacts" / "tokens.json"
    assert tokens_json.exists()
    data = json.loads(tokens_json.read_text(encoding="utf-8"))
    assert "effort" not in data, f"Unexpected 'effort' key when absent: {data}"


# ---------------------------------------------------------------------------
# State 2 of 3: valid -> flag present with the value, cost artifact carries it.
# ---------------------------------------------------------------------------


def test_valid_cfg_effort_state_appends_flag_and_records_cost_artifact(
    tmp_path: pathlib.Path,
) -> None:
    """A valid [providers] llm_effort value resolves via the cfg tier,
    appends '--effort <value>' to the assembled command, narrates the value
    and cfg source on the wake log, and lands on the tokens.json cost
    artifact."""
    result = _resolve_and_invoke(tmp_path, llm_effort="high", env_effort=None)

    assert result.returncode == 0, f"harness failed:\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "RESOLVED_EFFORT=[high]" in result.stdout
    assert "RESOLVED_SOURCE=[[providers] llm_effort cfg]" in result.stdout

    argv = _read_argv(tmp_path)
    assert "--effort" in argv, f"Expected '--effort' in assembled argv: {argv}"
    assert argv[argv.index("--effort") + 1] == "high"

    log_text = (tmp_path / "wake.log").read_text(encoding="utf-8")
    assert (
        "effort: high (from [providers] llm_effort cfg)" in log_text
    ), f"Expected effort narration naming value and cfg source; got:\n{log_text}"

    tokens_json = tmp_path / "artifacts" / "tokens.json"
    data = json.loads(tokens_json.read_text(encoding="utf-8"))
    assert data.get("effort") == "high", f"Expected effort='high'; got: {data}"


# ---------------------------------------------------------------------------
# State 3 of 3: invalid -> fail loud, naming the exact supplying key.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "llm_effort, env_effort, expected_stderr_substrings",
    [
        pytest.param(
            "ludicrous",
            None,
            ["[providers] llm_effort", "ludicrous"],
            id="invalid_cfg_value_names_cfg_key",
        ),
        pytest.param(
            None,
            "bogus",
            ["PGAI_CODER_EFFORT", "bogus"],
            id="invalid_env_value_names_env_var",
        ),
        pytest.param(
            "minimal",
            None,
            [
                "config_loader.providers.invalid_effort",
                "[providers] llm_effort",
                "minimal",
                "valid for claude: low medium high xhigh max",
            ],
            id="codex_only_cfg_value_names_claude_list",
        ),
        pytest.param(
            None,
            "minimal",
            [
                "config_loader.providers.invalid_effort",
                "PGAI_CODER_EFFORT",
                "minimal",
                "valid for claude: low medium high xhigh max",
            ],
            id="codex_only_env_value_names_claude_list",
        ),
    ],
)
def test_invalid_effort_state_fails_loud_naming_the_key(
    tmp_path: pathlib.Path,
    llm_effort: str | None,
    env_effort: str | None,
    expected_stderr_substrings: list[str],
) -> None:
    """An unrecognized effort value -- from either the cfg key or the env var
    -- makes resolve_role_effort fail before any provider dispatch happens,
    naming the exact supplying key and the offending value in the error."""
    result = _resolve_and_invoke(tmp_path, llm_effort=llm_effort, env_effort=env_effort)

    assert result.returncode != 0, (
        f"Expected non-zero exit for invalid effort value; " f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    for substring in expected_stderr_substrings:
        assert substring in result.stderr, f"Expected {substring!r} named in the error; stderr: {result.stderr!r}"
    # No provider dispatch happened -- no argv was ever captured.
    assert not (tmp_path / "argv.txt").exists(), "provider_dispatch must not run when effort resolution fails."


# ---------------------------------------------------------------------------
# Env-beats-cfg precedence, proven through the full resolution-to-dispatch
# pipeline, with narration naming the winning source.
# ---------------------------------------------------------------------------


def test_env_override_beats_cfg_and_narrates_the_winning_source(
    tmp_path: pathlib.Path,
) -> None:
    """When both [providers] llm_effort and PGAI_CODER_EFFORT are set to
    different valid values, the env value wins end to end: it is the value
    resolve_role_effort returns, the value appended to the assembled
    command, and the value narrated on the wake log -- with the source
    explicitly naming the env var, not the cfg key."""
    result = _resolve_and_invoke(tmp_path, llm_effort="medium", env_effort="high")

    assert result.returncode == 0, f"harness failed:\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert (
        "RESOLVED_EFFORT=[high]" in result.stdout
    ), "Expected the env value ('high') to win over the cfg value ('medium')."
    assert (
        "RESOLVED_SOURCE=[PGAI_CODER_EFFORT env]" in result.stdout
    ), "Expected the winning source to name the env var, not the cfg key."

    argv = _read_argv(tmp_path)
    assert "--effort" in argv
    assert argv[argv.index("--effort") + 1] == "high", (
        f"Expected the assembled command to carry the env value 'high', not " f"the cfg value 'medium': {argv}"
    )

    log_text = (tmp_path / "wake.log").read_text(encoding="utf-8")
    assert (
        "effort: high (from PGAI_CODER_EFFORT env)" in log_text
    ), f"Expected the wake log to narrate the env source as the winner; got:\n{log_text}"
    assert (
        "from [providers] llm_effort cfg" not in log_text
    ), f"Wake log incorrectly narrated the losing cfg source; got:\n{log_text}"
