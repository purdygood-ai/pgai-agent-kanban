"""Tests of ``pgai_agent_kanban/ops/provider_status.py``: what the report says when the script that loads the
wake environment gives no answer."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops import provider_status as ps
from pgai_agent_kanban.ops.scheduler_path import SchedulerPath

TOOL_UNKNOWN = "unknown (the wake environment could not be loaded)"


@pytest.mark.rule("PROV-17")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("exec sleep 30", "wake_env_exec.sh did not finish within 0.5 seconds"),
        ("echo 'line of a sourced file' >&2; exit 7", "wake_env_exec.sh exited with status 7"),
    ],
    ids=["not-in-time", "other-exit"],
)
def test_a_wake_environment_script_that_gives_no_answer_leaves_each_tool_unknown_with_one_warning(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, body: str, reason: str
) -> None:
    root = tmp_path / "kanban"
    root.mkdir()
    (root / "kanban.cfg").write_text("[providers]\nactive = claude\navailable = claude codex\n", encoding="utf-8")
    script = tmp_path / "wake_env_exec.sh"
    script.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    monkeypatch.setattr(ps, "PROBE_TIMEOUT_SECONDS", 0.5)

    report = ps.provider_status(
        root,
        runner=ps.WakeEnvRunner(root, script=script),
        processes=[],
        scheduler=SchedulerPath(path=None, reason="no scheduler is set up"),
    )
    text = ps.render_text(report)
    summary = ps.render_summary(report)

    assert report.exit_code == ps.EXIT_NOT_READY
    assert [(p.tool_state, p.installed, p.login_state) for p in report.providers] == [("unknown", False, "unknown")] * 2
    assert report.warnings == (f"the wake environment could not be loaded ({reason}); no tool could be asked in it",)
    assert [line.split(None, 1)[1] for line in text.splitlines() if line.strip().startswith("tool:")] == [TOOL_UNKNOWN] * 2
    assert "not installed" not in text and "line of a sourced file" not in text
    assert [line for line in summary.splitlines() if line.startswith("warning:")] == [f"warning: {report.warnings[0]}"]
    assert len([line for line in summary.splitlines() if f"tool {TOOL_UNKNOWN}, login unknown" in line]) == 2
