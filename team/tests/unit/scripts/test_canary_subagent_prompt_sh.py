"""scripts/canary-subagent-prompt.sh: the environment its Claude CLI calls run in."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.claude_provider_stub import call_count, call_env
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# The canary's exit status when it could not run (its header, EXIT CODES).
_COULD_NOT_RUN = 2


def _canary(tmp_path: pathlib.Path, root: pathlib.Path, bin_dir: pathlib.Path) -> BashResult:
    """Run canary-subagent-prompt.sh on *root*, *bin_dir* (the stand-in ``claude``) first on PATH."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[bin_dir],
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )
    return run_bash(tmp_path, "bash scripts/canary-subagent-prompt.sh --timeout 20", base_env=env)


@pytest.mark.rule("PROV-14")
def test_the_cli_gets_what_secrets_and_claude_env_set_and_the_auth_mode_and_no_output_shows_them(
    tmp_path, two_project_root, stand_in_claude, wake_env_files
):
    with (two_project_root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[providers]\nactive = codex\nai_auth_mode = apikey\n")
    wake_env_files.write(two_project_root)

    result = _canary(tmp_path, two_project_root, stand_in_claude.bin_dir)

    assert call_count(stand_in_claude.control_dir) == 1, result.stderr
    env = call_env(stand_in_claude.control_dir, 1)
    assert wake_env_files.received(env) == wake_env_files.expected
    assert env.get("AI_AUTH_MODE") == "apikey"
    outputs = (two_project_root / "logs", tmp_path / "temp")
    assert wake_env_files.leaked(result.stdout, result.stderr, folders=outputs) == []


@pytest.mark.rule("PROV-14")
@pytest.mark.parametrize(
    ("broken", "error"),
    [
        pytest.param("secrets", "wake_secrets.syntax_error", id="secrets"),
        pytest.param("claude-env", "env_bootstrap.claude_env_syntax_error", id="claude-env"),
    ],
)
def test_a_file_with_a_syntax_error_means_the_canary_could_not_run_and_no_cli_starts(
    tmp_path, two_project_root, stand_in_claude, wake_env_files, broken, error
):
    wake_env_files.write(two_project_root, broken=broken)

    result = _canary(tmp_path, two_project_root, stand_in_claude.bin_dir)

    assert result.returncode == _COULD_NOT_RUN
    assert error in result.stderr
    assert call_count(stand_in_claude.control_dir) == 0
    assert not (two_project_root / "logs" / "canary-subagent-prompt.json").exists()
