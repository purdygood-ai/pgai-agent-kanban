"""Tests of team/scripts/lib/error_contract.sh: the three-part refusal bash and Python both print."""

from __future__ import annotations

import io
import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import emit_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

KEY = "gate.example"
MESSAGE = "the example stopped because its input was missing"
REMEDY = "bash scripts/example.sh --input FILE"
EMIT = 'set -euo pipefail; source scripts/lib/error_contract.sh; pgai_emit_error_contract "$KEY" "$MESSAGE" "$REMEDY"'


def block(key: str = KEY, message: str = MESSAGE, remedy: str = REMEDY) -> str:
    """The printed refusal: key, message, remedy, in that order, one line each."""
    return f"error:   {key}\nmessage: {message}\nremedy:  {remedy}\n"


def emit(
    tmp_path: pathlib.Path,
    key: str = KEY,
    message: str = MESSAGE,
    remedy: str = REMEDY,
    env: dict[str, str] | None = None,
) -> BashResult:
    """Print one refusal from a strict-mode bash script."""
    fields = {"KEY": key, "MESSAGE": message, "REMEDY": remedy, **(env or {})}
    return run_bash(tmp_path, EMIT, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=fields))


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize(
    ("message", "remedy"),
    [
        pytest.param(MESSAGE, REMEDY, id="plain-text"),
        pytest.param("100% of 'x' was \\n lost", 'printf "%s\\n" "$HOME/a b" | sort', id="format-and-quote-characters"),
    ],
)
def test_bash_and_python_print_the_same_key_message_and_remedy_in_order(tmp_path, monkeypatch, message, remedy):
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    from_python = io.StringIO()
    emit_error_contract(KEY, message, remedy, file=from_python)

    result = emit(tmp_path, message=message, remedy=remedy)

    assert (result.returncode, result.stdout) == (0, "")
    assert result.stderr == block(message=message, remedy=remedy)
    assert from_python.getvalue() == result.stderr


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize("project", ["recorded", "ledger-not-writable", "not-registered"])
def test_a_refusal_is_printed_once_and_nothing_follows_it(two_project_root, tmp_path, project):
    name = "stranger" if project == "not-registered" else "project-a"
    if project == "ledger-not-writable":
        (two_project_root / "projects/project-a/refusal-ledger.md").mkdir()
    env = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root), "PGAI_PROJECT_NAME": name}

    result = emit(tmp_path, env=env)

    assert result.returncode == 0
    assert result.stderr.endswith(block())
    assert [line for line in result.stderr.splitlines() if line.startswith("error:")] == [f"error:   {KEY}"]


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize("field", ["key", "message", "remedy"])
def test_a_refusal_with_an_empty_part_is_never_printed(tmp_path, field):
    result = emit(tmp_path, **{field: ""})

    assert result.returncode != 0
    assert not [line for line in result.stderr.splitlines() if line.startswith(("error:", "message:", "remedy:"))]


@pytest.mark.rule("COMMON-01")
def test_a_remedy_of_only_spaces_is_refused_by_bash_as_by_python(tmp_path):
    with pytest.raises(ValueError):
        emit_error_contract(KEY, MESSAGE, "   ", file=io.StringIO())

    assert emit(tmp_path, remedy="   ").returncode != 0


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize("field", ["key", "message", "remedy"])
@pytest.mark.parametrize("blank", [" ", "\t", " \t  "], ids=["space", "tab", "spaces-and-a-tab"])
def test_a_part_of_only_blanks_is_refused_with_its_message_and_1(tmp_path, field, blank):
    result = emit(tmp_path, **{field: blank})

    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr.startswith("pgai_format_error_contract: all three arguments")
    assert not [line for line in result.stderr.splitlines() if line.startswith(("error:", "message:", "remedy:"))]


@pytest.mark.rule("COMMON-01")
def test_blanks_inside_a_part_are_printed_as_given(tmp_path):
    message = "  two  spaces\tand a tab  "

    result = emit(tmp_path, message=message)

    assert (result.returncode, result.stderr) == (0, block(message=message))
