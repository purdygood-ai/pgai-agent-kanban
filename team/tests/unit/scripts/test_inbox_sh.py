"""Tests of inbox.sh: what the command itself adds to the inbox module it calls."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_INBOX = """# Operator inbox

## Open

### INBOX-0001
- **Date:** 2026-01-01T10:00:00+00:00
- **Source:** rc:v1.2.3
- **Question:** Keep it?
- **Meanwhile:** Left it.
- **How to answer:** Answer keep or cancel.

## Done

_No closed questions._
"""


@pytest.fixture
def inbox_file(two_project_root: pathlib.Path) -> pathlib.Path:
    """project-a's inbox, holding one open entry."""
    path = two_project_root / "projects/project-a/operator-inbox.md"
    path.write_text(_INBOX, encoding="utf-8")
    return path


def _run_inbox(tmp_path: pathlib.Path, root: pathlib.Path, *arguments: str) -> BashResult:
    """Run inbox.sh from a shell that works project-a, as an agent's does."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
        },
    )
    return run_bash(tmp_path, shlex.join(["bash", "scripts/inbox.sh", *arguments]), base_env=env)


def _refusal(result: BashResult) -> dict[str, str]:
    """The error, message and remedy printed on stderr; each must be there."""
    lines = (line.partition(":") for line in result.stderr.splitlines())
    parts = {name: value.strip() for name, _colon, value in lines if name in ("error", "message", "remedy")}
    assert [name for name in ("error", "message", "remedy") if not parts.get(name)] == []
    return parts


@pytest.mark.rule("INBOX-03")
def test_an_answer_given_on_the_command_line_is_recorded(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, inbox_file: pathlib.Path
) -> None:
    result = _run_inbox(
        tmp_path, two_project_root, "--project", "project-a", "answer", "--id", "inbox_1", "--answer", "keep it"
    )

    assert result.returncode == 0, result.stderr
    assert "- **Answer:** keep it" in inbox_file.read_text(encoding="utf-8").splitlines()


@pytest.mark.rule("INBOX-03")
@pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [
        pytest.param(["close", "--id", "INBOX-0001"], 2, id="no-project-named"),
        pytest.param(["--project", "no-such-project", "close", "--id", "INBOX-0001"], 1, id="unknown-project"),
        pytest.param(["--project", "project-a", "close", "--id", "INBOX-0009"], 3, id="no-such-entry"),
    ],
)
def test_a_refused_command_prints_its_three_parts_and_writes_nothing(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    inbox_file: pathlib.Path,
    arguments: list[str],
    exit_code: int,
) -> None:
    result = _run_inbox(tmp_path, two_project_root, *arguments)

    assert result.returncode == exit_code
    _refusal(result)
    assert inbox_file.read_text(encoding="utf-8") == _INBOX


@pytest.mark.rule("INBOX-03")
@pytest.mark.parametrize(
    ("given", "meant"),
    [
        pytest.param(["close", "INBOX-0001"], ["close", "--id", "INBOX-0001"], id="close"),
        pytest.param(
            ["answer", "INBOX-0001", "--answer", "keep it"],
            ["answer", "--id", "INBOX-0001", "--answer", "keep it"],
            id="answer",
        ),
    ],
)
def test_the_remedy_for_an_extra_argument_is_the_command_the_caller_meant(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, inbox_file: pathlib.Path, given: list[str], meant: list[str]
) -> None:
    result = _run_inbox(tmp_path, two_project_root, "--project", "project-a", *given)

    assert result.returncode == 2
    script, *arguments = shlex.split(_refusal(result)["remedy"])
    assert pathlib.Path(script).name == "inbox.sh"
    assert arguments == ["--project", "project-a", *meant]
    assert inbox_file.read_text(encoding="utf-8") == _INBOX


@pytest.mark.rule("INBOX-03", "COMMON-11")
def test_the_remedy_for_a_missing_project_lists_the_first_registered_inbox_and_runs(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, inbox_file: pathlib.Path
) -> None:
    result = _run_inbox(tmp_path, two_project_root, "list")

    assert result.returncode == 2
    refusal = _refusal(result)
    assert ("project-a" in refusal["message"], "project-b" in refusal["message"]) == (True, True)
    script, *arguments = shlex.split(refusal["remedy"])
    assert (pathlib.Path(script).name, arguments) == ("inbox.sh", ["--project", "project-a", "list"])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    pasted = run_bash(tmp_path, refusal["remedy"], base_env=env)
    assert pasted.returncode == 0, pasted.stderr
    assert "INBOX-0001" in pasted.stdout
    assert inbox_file.read_text(encoding="utf-8") == _INBOX
