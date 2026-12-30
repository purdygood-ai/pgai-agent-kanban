"""Tests of pgai_agent_kanban.workflows.create_new_workflow: the generator never scaffolds over a shipped workflow."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.workflows import create_new_workflow as generator

SHIPPED_WORKFLOWS_ROOT = pathlib.Path(__file__).resolve().parents[4] / "workflows"

CAPABILITIES = {
    "description": "d",
    "version_semantics": "semver",
    "git_mode": "rw",
    "agents": "pm,coder,tester",
    "finalize": "report",
}


@pytest.fixture
def workflows_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """An empty workflows root the generator writes into."""
    root = tmp_path / "workflows"
    root.mkdir()
    return root


@pytest.mark.rule("PM-17")
def test_every_workflow_the_product_ships_is_a_name_the_generator_refuses_and_writes_nothing_for(workflows_dir):
    shipped = sorted(entry.name for entry in SHIPPED_WORKFLOWS_ROOT.iterdir() if (entry / "workflow.cfg").is_file())
    assert "feature" in shipped

    accepted = []
    for name in shipped:
        try:
            generator.create_new_workflow(name, workflows_dir=workflows_dir, **CAPABILITIES)
        except generator.WorkflowGeneratorError:
            continue
        accepted.append(name)

    assert accepted == []
    assert list(workflows_dir.iterdir()) == []


@pytest.mark.rule("PM-17")
def test_the_command_line_refuses_the_feature_name_with_exit_1_on_stderr_and_writes_nothing(workflows_dir, capsys):
    rc = generator._cli_main(["--name", "feature", "--workflows-dir", str(workflows_dir)])

    captured = capsys.readouterr()
    assert rc == 1
    assert "'feature'" in captured.err and captured.out == ""
    assert list(workflows_dir.iterdir()) == []


@pytest.mark.rule("PM-17")
def test_a_name_no_shipped_workflow_uses_is_scaffolded_with_status_scaffold(workflows_dir):
    target = generator.create_new_workflow("acme-deploy", workflows_dir=workflows_dir, **CAPABILITIES)

    assert target == workflows_dir / "acme-deploy"
    assert sorted(entry.name for entry in target.iterdir()) == ["contract_check.sh", "workflow.cfg", "workflow.sh"]
    assert "status = scaffold" in (target / "workflow.cfg").read_text(encoding="utf-8").splitlines()
