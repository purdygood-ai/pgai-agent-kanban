"""Tests of pgai_agent_kanban/deep_verify/ledger.py: reading a project's deep-verify record back."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.deep_verify import ledger


@pytest.mark.rule("TEST-12")
@pytest.mark.parametrize("command", ["latest", "latest-fields"])
def test_a_latest_record_with_a_misspelled_verdict_is_an_error_and_not_never_run(tmp_path, capsys, command):
    path = tmp_path / "deep-verify-ledger.md"
    # The record before it reads well: it must not be given as the answer either.
    path.write_text(
        "# Deep-Verify Ledger\n\n"
        "## Deep-Verify Run: 2026-01-08T03:15:00+00:00 — demo — v1.0.0\n- Commit: 0123abc\n- Verdict: passed\n\n"
        "## Deep-Verify Run: 2026-01-15T03:15:00+00:00 — demo — v1.0.0\n- Commit: 0123abc\n- Verdict: pased\n",
        encoding="utf-8",
    )
    assert ledger.main([command, str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert str(path) in err and "pased" in err
