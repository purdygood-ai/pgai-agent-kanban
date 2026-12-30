"""Tests of pgai_agent_kanban/lib/subagent_prompt_canary.py: the reason a canary that could not run gives."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import subagent_prompt_canary

# Marker text standing in for a private server's address and token; never a real one.
SERVER_MARKER = "https://server-marker.invalid"
TOKEN_MARKER = "token-marker-0000"

# A stand-in CLI that knows its version and answers every model call as a CLI with no login does.
NOT_LOGGED_IN_CLI = """#!/bin/bash
if [[ "$1" == "--version" ]]; then echo "2.1.300 (Claude Code)"; exit 0; fi
echo "Not logged in - Please run /login"
exit 1
"""


def _could_not_run_reason(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, **variables: str | None
) -> str:
    """The reason of one canary run against the stand-in CLI, with the ANTHROPIC_* *variables* (None unsets one)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(NOT_LOGGED_IN_CLI, encoding="utf-8")
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path / "temp"))
    for name, value in variables.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    result = subagent_prompt_canary.run_canary(timeout=20, login_file=tmp_path / "root" / "secrets")

    assert result.verdict is None
    return result.not_run


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize("token", ["", None], ids=["token-empty", "token-unset"])
def test_a_private_server_with_no_token_is_told_its_token_variable_not_a_login(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    reason = _could_not_run_reason(
        tmp_path, monkeypatch, ANTHROPIC_BASE_URL=SERVER_MARKER, ANTHROPIC_AUTH_TOKEN=token
    )

    remedy = reason.split("the CLI is not logged in:", 1)[1]
    assert "ANTHROPIC_AUTH_TOKEN" in remedy and f"{tmp_path}/root/secrets" in remedy
    assert "log in" not in remedy and "/login" not in remedy
    assert SERVER_MARKER not in reason


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize(
    ("server", "token"),
    [(None, None), (SERVER_MARKER, TOKEN_MARKER)],
    ids=["no-server", "server-and-token-set"],
)
def test_any_other_cli_with_no_login_is_told_to_log_in_and_no_value_is_shown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, server: str | None, token: str | None
) -> None:
    reason = _could_not_run_reason(tmp_path, monkeypatch, ANTHROPIC_BASE_URL=server, ANTHROPIC_AUTH_TOKEN=token)

    assert reason.endswith(f"log in (claude, then /login), or put the login in {tmp_path}/root/secrets")
    assert TOKEN_MARKER not in reason and SERVER_MARKER not in reason
