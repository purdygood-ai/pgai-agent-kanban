"""Tests of team/pgai_agent_kanban/lib/error_contract.py: a refusal has all three parts or is not made."""

from __future__ import annotations

import io
import shlex

import pytest

from pgai_agent_kanban.lib.error_contract import (
    emit_error_contract,
    format_error_contract,
    module_file_command,
)


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize("value", ["", " \n"], ids=["empty", "blank"])
@pytest.mark.parametrize("field", ["error", "message", "remedy"])
def test_a_refusal_with_an_empty_part_is_neither_built_nor_printed(field: str, value: str):
    parts = {
        "error": "gate.example",
        "message": "the example stopped because its input was missing",
        "remedy": "bash scripts/example.sh --input FILE",
        field: value,
    }
    printed = io.StringIO()

    with pytest.raises(ValueError):
        format_error_contract(**parts)
    with pytest.raises(ValueError):
        emit_error_contract(**parts, file=printed)

    assert printed.getvalue() == ""


@pytest.mark.rule("COMMON-01")
def test_nothing_follows_a_refusal_for_a_project_the_root_does_not_list(two_project_root, monkeypatch, capsys):
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.setenv("KANBAN_ROOT", str(two_project_root))
    parts = ("gate.example", "the example stopped because its input was missing", "bash scripts/example.sh")

    emit_error_contract(*parts, project="stranger")

    out, err = capsys.readouterr()
    assert out == ""
    assert "stranger" in err  # the note that nothing was recorded comes first
    assert err.endswith(format_error_contract(*parts) + "\n")
    assert err.count("error:") == 1


@pytest.mark.rule("COMMON-01")
def test_a_remedy_command_runs_as_printed_when_its_path_and_arguments_hold_shell_characters():
    command = ["/srv/my kanban/pgai_agent_kanban/overwatch/inbox.py", "answer", "it's $HOME; done"]

    assert shlex.split(module_file_command(*command)) == ["python3", *command]
