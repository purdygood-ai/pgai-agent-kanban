"""Tests of scripts/lib/provider_claude_login.sh: what a wake does with the login state the Claude CLI reports."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash

PREFLIGHT = """
set -euo pipefail
PROVIDER_CLI=claude AGENT=coder
source scripts/lib/pp_run_ops.sh
source scripts/lib/provider_claude_login.sh
claude_preflight_login "$1" 2.1.276
"""


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize(
    ("answer", "exit_code"),
    [("", 2), ("error: unknown command 'auth'\n", 1), ('{"authMethod": "none"}\n', 0), ('{"loggedIn": "no"}\n', 0)],
    ids=["no-answer", "not-json", "no-login-field", "login-field-not-a-boolean"],
)
def test_a_login_state_the_cli_cannot_report_passes_with_one_log_line(
    tmp_path: pathlib.Path, recording_shims: RecordingShims, answer: str, exit_code: int
) -> None:
    recording_shims.add("claude", stdout=answer, exit_code=exit_code)
    log = tmp_path / "batch.log"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )

    result = run_bash(tmp_path, f"set -- '{log}'\n{PREFLIGHT}", base_env=env)

    assert result.returncode == 0, result.stderr
    (line,) = log.read_text(encoding="utf-8").splitlines()
    assert "claude auth status" in line


# One wake process on project-a: the Claude check, then the wake's refusal when it fails.
WAKE = """
set -uo pipefail
SCRIPT_DIR="$PWD/scripts/wake" AGENT=coder ACTIVE_PROVIDER=claude PROVIDER_CLI=claude LOG_FILE="$BATCH_LOG"
for lib in project_paths pp_run_ops provider_claude wake_dispatch_gates; do
    source "scripts/lib/${lib}.sh"
done
wd_model_preflight_or_refuse project-a "" && echo "dispatching" || echo "refused"
"""

# Marker text standing in for a private server's address and token; never a real one.
SERVER_MARKER = "https://server-marker.invalid"
TOKEN_MARKER = "token-marker-0000"


class Wake:
    """What one wake printed, logged and left in the operator inbox."""

    def __init__(self, result: BashResult, wake_log: pathlib.Path, batch_log: pathlib.Path, root: pathlib.Path):
        self.result = result
        self.wake_log = wake_log.read_text(encoding="utf-8") if wake_log.exists() else ""
        self.batch_log = batch_log.read_text(encoding="utf-8") if batch_log.exists() else ""
        self.entries = inbox.list_open(OpsContext(kanban_root=root), "project-a")

    @property
    def refused(self) -> bool:
        return self.result.stdout.splitlines()[-1] == "refused"

    def seen(self) -> list[str]:
        """The check's FAIL line, the wake's FAILED line, the error's message and remedy, and the inbox entry."""
        (fail,) = [line for line in self.batch_log.splitlines() if "model-preflight: FAIL" in line]
        (failed,) = [line for line in self.wake_log.splitlines() if "model-preflight FAILED" in line]
        (message,) = [line for line in self.result.stderr.splitlines() if line.startswith("message:")]
        remedy = printed_remedy(self.result.stderr, "wake.model_preflight_failed")
        (entry,) = self.entries
        return [fail, failed, message, remedy, f"{entry.question} {entry.meanwhile} {entry.how_to_answer}"]

    def everything(self) -> str:
        entries = " ".join(f"{e.question} {e.meanwhile} {e.how_to_answer}" for e in self.entries)
        return self.result.stdout + self.result.stderr + self.wake_log + self.batch_log + entries


def _wake(
    tmp_path: pathlib.Path, root: pathlib.Path, shims: RecordingShims, login: str, **variables: str | None
) -> Wake:
    """Run one wake whose stand-in CLI answers *login*, with the ANTHROPIC_* *variables* (None leaves one unset)."""
    answer, exit_code = {"logged-out": ('{"loggedIn": false}\n', 1), "logged-in": ('{"loggedIn": true}\n', 0)}[login]
    shims.add("claude", stdout=answer, exit_code=exit_code)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[shims.bin_dir],
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "BATCH_LOG": str(tmp_path / "batch.log"),
            **{name: value for name, value in variables.items() if value is not None},
        },
    )
    wake_log = tmp_path / "wake.log"
    result = run_bash(tmp_path, make_log_stub_fragment(wake_log) + WAKE, base_env=env)
    assert result.returncode == 0, result.stderr
    return Wake(result, wake_log, tmp_path / "batch.log", root)


def _asks_for_a_login(text: str) -> bool:
    return any(words in text for words in ("auth login", "log in", "/login", "logging in"))


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize("token", ["", None], ids=["token-empty", "token-unset"])
def test_a_private_server_with_no_token_is_told_its_token_variable_not_a_login(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims, token: str | None
) -> None:
    wake = _wake(
        tmp_path,
        two_project_root,
        recording_shims,
        "logged-out",
        ANTHROPIC_BASE_URL=SERVER_MARKER,
        ANTHROPIC_AUTH_TOKEN=token,
    )

    assert wake.refused
    for seen in wake.seen():
        assert "ANTHROPIC_AUTH_TOKEN" in seen and not _asks_for_a_login(seen), seen
    for seen in wake.seen()[::3]:  # the check's FAIL line and the remedy name the file to set it in
        assert f"{two_project_root}/secrets" in seen, seen
    assert f"{two_project_root}/secrets" in wake.entries[0].how_to_answer
    assert SERVER_MARKER not in wake.everything()


@pytest.mark.rule("PROV-11")
def test_without_a_server_address_a_logged_out_cli_is_told_to_log_in_as_before(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    wake = _wake(tmp_path, two_project_root, recording_shims, "logged-out", ANTHROPIC_AUTH_TOKEN=None)

    assert wake.refused
    fail, failed, message, remedy, entry = wake.seen()
    assert remedy == "claude auth login && claude auth status --json"
    assert "is not logged in" in fail and "claude auth login" in failed and "not logged in" in message
    assert "Log in to the claude CLI: claude auth login" in entry
    assert "ANTHROPIC_AUTH_TOKEN" not in wake.everything()


@pytest.mark.rule("PROV-11")
def test_a_token_that_is_set_is_never_printed_while_the_cli_still_answers_logged_out(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    wake = _wake(
        tmp_path,
        two_project_root,
        recording_shims,
        "logged-out",
        ANTHROPIC_BASE_URL=SERVER_MARKER,
        ANTHROPIC_AUTH_TOKEN=TOKEN_MARKER,
    )

    assert wake.refused
    assert TOKEN_MARKER not in wake.everything() and SERVER_MARKER not in wake.everything()


@pytest.mark.rule("PROV-11")
@pytest.mark.parametrize("token", ["", TOKEN_MARKER, None], ids=["token-empty", "token-set", "token-unset"])
@pytest.mark.parametrize("server", [SERVER_MARKER, None], ids=["server-set", "server-unset"])
def test_a_logged_in_cli_dispatches_whatever_the_server_and_token_hold(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    server: str | None,
    token: str | None,
) -> None:
    wake = _wake(
        tmp_path, two_project_root, recording_shims, "logged-in", ANTHROPIC_BASE_URL=server, ANTHROPIC_AUTH_TOKEN=token
    )

    assert not wake.refused, wake.result.stderr
    assert not wake.entries
