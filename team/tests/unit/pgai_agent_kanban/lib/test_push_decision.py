"""Tests of pgai_agent_kanban/lib/push_decision.py: the push_to_remote answer and the fix a refused value prints.

The bash surface over the same resolver is proved in tests/unit/scripts/lib/test_push_decision_sh.py.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.push_decision import NO_PUSH, NOT_A_BOOLEAN, PUSH, push_to_remote_decision


def write_cfg(tmp_path: pathlib.Path, *lines: str) -> pathlib.Path:
    """A project.cfg holding a [project] section of *lines*."""
    cfg = tmp_path / "project.cfg"
    cfg.write_text("[project]\nproject_name = my-app\n" + "".join(f"{line}\n" for line in lines), encoding="utf-8")
    return cfg


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize("value", ["no", "False", "yes", "on", "True"])
def test_a_refused_value_prints_a_fix_that_keeps_the_project_from_pushing_and_names_the_value_that_pushes(
    tmp_path, capsys, value
):
    cfg = write_cfg(tmp_path, f"push_to_remote = {value}")

    answer = push_to_remote_decision(cfg, "my-app")

    contract = parse_error_contract(capsys.readouterr().err) or {}
    assert (answer.decision, answer.may_push, answer.error, answer.value) == (NO_PUSH, False, NOT_A_BOOLEAN, value)
    assert contract.get("error") == NOT_A_BOOLEAN
    assert all(part in answer.message for part in ("push_to_remote", f"'{value}'", str(cfg)))
    assert "To push, write push_to_remote = true instead." in answer.message
    assert "push_to_remote = false/" in answer.remedy
    assert contract.get("remedy") == answer.remedy
    ran = subprocess.run(["bash", "-c", answer.remedy], capture_output=True, text=True, check=False, timeout=30)
    assert ran.returncode == 0, ran.stderr

    after = push_to_remote_decision(cfg, "my-app")

    assert (after.decision, after.error) == (NO_PUSH, "")
    assert capsys.readouterr().err == ""


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("setting", "decision"),
    [
        pytest.param((), PUSH, id="absent"),
        pytest.param(("push_to_remote =",), PUSH, id="blank"),
        pytest.param(("push_to_remote = true",), PUSH, id="true"),
        pytest.param(("push_to_remote = false",), NO_PUSH, id="false"),
    ],
)
def test_an_absent_blank_or_accepted_value_is_answered_without_a_refusal(tmp_path, capsys, setting, decision):
    answer = push_to_remote_decision(write_cfg(tmp_path, *setting), "my-app")

    assert (answer.decision, answer.error, answer.remedy) == (decision, "", "")
    assert capsys.readouterr().err == ""
