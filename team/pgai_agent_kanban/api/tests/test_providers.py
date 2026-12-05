"""
test_providers.py — Tests for GET /providers.

Coverage:
  - With stub provider tools, the body is the object provider-status.sh
    --json prints for the same root and the same tools, field for field.
  - The active provider not ready still answers 200, with ``ok`` false,
    where the CLI exits 3.
  - No account name, email address or credential a stub's status output
    carries reaches the body.
  - The route writes nothing under the kanban root.
  - An unknown query parameter is a warning after the report's own.

No test calls a real provider tool: the provider tools are looked up only in
a stub directory under tmp_path (PGAI_PROVIDER_TOOL_PATH), for the route and
for the CLI alike. Every kanban root is a sandbox under tmp_path.
"""

from __future__ import annotations

import json
import pathlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.ops import provider_status as ps
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[3]
_SCRIPT = _TEAM_DIR / "scripts" / "provider-status.sh"

_EMAIL = "carol.operator@example.com"
_TOKEN = "sk-ant-oat01-Rt5SECRETvalue11"

_CLAUDE_STUB = f"""#!/bin/bash
case "$1 $2" in
  "--version "*) echo "3.2.1 (Claude Code)" ;;
  "auth status")
    if [[ -n "${{STUB_LOGGED_OUT:-}}" ]]; then echo '{{"loggedIn": false}}'; exit 1; fi
    echo '{{"loggedIn": true, "authMethod": "oauth_token", "email": "{_EMAIL}", "token": "{_TOKEN}"}}' ;;
  *) exit 64 ;;
esac
"""

_CODEX_STUB = f"""#!/bin/bash
case "$1 $2" in
  "--version "*) echo "codex-cli 0.4.2" ;;
  "login status") echo "Logged in using ChatGPT ({_EMAIL})" >&2 ;;
  *) exit 64 ;;
esac
"""


@pytest.fixture
def root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A kanban root naming both providers, and the stub tools the route looks up."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    (kanban_root / "kanban.cfg").write_text(
        "[providers]\nactive = claude\navailable = claude codex\nllm_effort = high\n\n"
        "[models.claude]\ndefault = stub-model\ntester = stub-tester-model\n",
        encoding="utf-8",
    )
    tools = tmp_path / "provider-tools"
    tools.mkdir()
    for name, text in (("claude", _CLAUDE_STUB), ("codex", _CODEX_STUB)):
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    monkeypatch.setenv(ps.TOOL_PATH_ENV, str(tools))
    # A wake exports PGAI_<ROLE>_MODEL / _EFFORT into the suite's own
    # environment; the route would report them, the scrubbed CLI run not.
    for role in ps.ROLES:
        monkeypatch.delenv(f"PGAI_{role.upper()}_MODEL", raising=False)
        monkeypatch.delenv(f"PGAI_{role.upper()}_EFFORT", raising=False)
    return kanban_root


def _get(root: pathlib.Path, url: str = "/providers"):
    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    with TestClient(create_app(ApiConfig(host="127.0.0.1", port=0, kanban_root=root))) as client:
        return client.get(url)


def _cli_json(root: pathlib.Path, tmp_path: pathlib.Path) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = build_scrubbed_env(home_dir=home, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)})
    return subprocess.run(
        ["bash", str(_SCRIPT), "--json"], capture_output=True, text=True, env=env, timeout=120, check=False
    )


def _snapshot(directory: pathlib.Path) -> dict:
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


def test_body_is_the_object_provider_status_json_prints(root: pathlib.Path, tmp_path: pathlib.Path) -> None:
    response = _get(root)
    cli = _cli_json(root, tmp_path)

    assert response.status_code == 200, response.text
    assert cli.returncode == ps.EXIT_OK, cli.stdout + cli.stderr
    body = response.json()
    assert body == json.loads(cli.stdout)
    assert body["ok"] is True and body["active"] == "claude"
    claude, codex = body["providers"]
    assert (claude["version"], claude["login"]) == ("3.2.1", {"state": "logged-in", "method": "oauth_token"})
    assert claude["model"]["roles"] == {"tester": {"value": "stub-tester-model", "source": "[models.claude] tester"}}
    assert claude["effort"]["value"] == "high"
    assert (codex["version"], codex["login"]) == ("0.4.2", {"state": "logged-in", "method": "chatgpt"})


def test_active_provider_not_ready_answers_200_with_ok_false(
    root: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_LOGGED_OUT", "1")

    response = _get(root)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["providers"][0]["login"] == {"state": "logged-out", "method": None}


def test_no_account_or_credential_reaches_the_body(root: pathlib.Path) -> None:
    text = _get(root).text

    for secret in (_EMAIL, "example.com", _TOKEN, _TOKEN[-8:]):
        assert secret not in text


def test_the_route_writes_nothing_under_the_root(root: pathlib.Path) -> None:
    before = _snapshot(root)

    assert _get(root).status_code == 200

    assert _snapshot(root) == before


def test_an_unknown_query_parameter_is_a_warning(root: pathlib.Path) -> None:
    (root / "kanban.cfg").unlink()

    body = _get(root, "/providers?bogus=1").json()

    assert len(body["warnings"]) == 3
    assert "kanban.cfg not found" in body["warnings"][0]
    assert "the scheduler's PATH could not be read" in body["warnings"][1]
    assert "bogus" in body["warnings"][2]
