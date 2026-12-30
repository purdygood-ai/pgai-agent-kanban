"""Tests of pgai_agent_kanban/env.py: the order Python takes a kanban root in, and its refusal without one."""

from __future__ import annotations

import pytest

from pgai_agent_kanban import env

# The command-line form and the form the planner's helpers use.
RESOLVERS = (env.resolve_kanban_root, env.resolve_kanban_root_or_default)
VARIABLES = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")


def set_variables(monkeypatch, values: dict[str, str]) -> None:
    """Make *values* the only root variables in the environment."""
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.mark.rule("CFG-10")
@pytest.mark.parametrize(
    ("named", "expected"),
    [
        pytest.param(("option", *VARIABLES), "option", id="option"),
        pytest.param(VARIABLES, "PGAI_AGENT_KANBAN_ROOT_PATH", id="first-variable"),
        pytest.param(("KANBAN_ROOT",), "KANBAN_ROOT", id="second-variable"),
    ],
)
def test_the_root_is_the_first_one_named_in_the_stated_order(tmp_path, monkeypatch, named, expected):
    # Every root's path holds a space.
    roots = {name: tmp_path / f"root by {name}" for name in named}
    set_variables(monkeypatch, {name: str(root) for name, root in roots.items() if name != "option"})

    assert [resolve(roots.get("option")) for resolve in RESOLVERS] == [roots[expected]] * 2


@pytest.mark.rule("CFG-10")
def test_an_empty_first_variable_leaves_the_choice_to_the_second(tmp_path, monkeypatch):
    set_variables(monkeypatch, {"PGAI_AGENT_KANBAN_ROOT_PATH": "", "KANBAN_ROOT": str(tmp_path)})

    assert [resolve() for resolve in RESOLVERS] == [tmp_path] * 2


@pytest.mark.rule("CFG-07", "CFG-10")
def test_a_variable_of_blanks_names_no_root(tmp_path, monkeypatch):
    set_variables(monkeypatch, {"PGAI_AGENT_KANBAN_ROOT_PATH": "  ", "KANBAN_ROOT": str(tmp_path)})
    assert [resolve() for resolve in RESOLVERS] == [tmp_path] * 2

    set_variables(monkeypatch, dict.fromkeys(VARIABLES, "  "))
    for resolve in RESOLVERS:
        with pytest.raises(RuntimeError):
            resolve()


@pytest.mark.rule("CFG-10")
def test_two_root_variables_that_differ_give_the_first_and_python_prints_nothing(tmp_path, monkeypatch, capsys):
    first, second = tmp_path / "first", tmp_path / "second"
    set_variables(monkeypatch, {"PGAI_AGENT_KANBAN_ROOT_PATH": str(first), "KANBAN_ROOT": str(second)})

    assert env.resolve_kanban_root() == first
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == ("", "")


@pytest.mark.rule("CFG-07", "CFG-10")
@pytest.mark.parametrize("values", [{}, dict.fromkeys(VARIABLES, "")], ids=["unset", "empty"])
def test_with_no_root_named_python_refuses_and_guesses_none(tmp_path, monkeypatch, values):
    # An install at the default location under HOME, and the working directory, are still not taken.
    install = tmp_path / "pgai_agent_kanban"
    install.mkdir()
    (install / "shell-env").write_text(f"export PGAI_AGENT_KANBAN_ROOT_PATH={install}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(install)
    set_variables(monkeypatch, values)

    for resolve in RESOLVERS:
        with pytest.raises(RuntimeError) as refused:
            resolve()
        assert "PGAI_AGENT_KANBAN_ROOT_PATH" in str(refused.value)
