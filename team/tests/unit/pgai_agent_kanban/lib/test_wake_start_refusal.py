"""Tests of ``pgai_agent_kanban.lib.wake_start_refusal``: the refusal every wake on a root stops on."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import wake_start_refusal
from pgai_agent_kanban.lib.wake_start_refusal import STAGE_ENVIRONMENT, STAGE_SETTINGS, read_wake_start_refusal
from tests.fixtures import verdict_cases as board


@pytest.fixture
def root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A kanban root registering ``alpha``, its folder present; HOME is a folder of the test's own."""
    monkeypatch.setenv("HOME", str(tmp_path))
    kanban_root = tmp_path / "root"
    board.projects_cfg(kanban_root, [("alpha", 1, True)])
    (kanban_root / "projects/alpha").mkdir(parents=True)
    return kanban_root


@pytest.mark.rule("BLOCK-19")
def test_the_check_reads_the_setting_a_wake_reads_not_the_callers_export_and_records_no_refusal(
    root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = board.write(root / "kanban.cfg", "[dashboard]\nredraw_on_change = on\n")
    monkeypatch.setenv("PGAI_DASHBOARD_REDRAW_ON_CHANGE", "true")
    monkeypatch.setenv("PGAI_PROJECT_NAME", "alpha")

    refusal = read_wake_start_refusal(root)

    assert refusal is not None and refusal.stage == STAGE_SETTINGS
    assert refusal.error == "config_loader.dashboard.not_a_boolean"
    assert f"[dashboard] redraw_on_change in {cfg} is 'on'" in refusal.cause
    assert "redraw_on_change = true" in refusal.remedy
    assert not (root / "projects/alpha/refusal-ledger.md").exists()


@pytest.mark.rule("BLOCK-19")
def test_a_refusal_that_is_one_error_line_is_that_line_with_a_remedy_that_opens_the_file(root: pathlib.Path) -> None:
    cfg = board.write(root / "kanban.cfg", "[dashboard]\ndashboard_status_glyph = ab\n")

    refusal = read_wake_start_refusal(root)

    assert refusal is not None and refusal.error == ""
    assert refusal.message == f"ERROR: load_config: dashboard_status_glyph must be exactly one character (got 2): {cfg}"
    assert refusal.remedy == f"correct that line of {cfg}: ${{EDITOR:-vi}} {cfg}"


@pytest.mark.rule("BLOCK-19")
def test_a_root_with_no_kanban_cfg_is_not_checked(root: pathlib.Path, tmp_path: pathlib.Path) -> None:
    ran = tmp_path / "check-ran"
    script = board.write(tmp_path / "check.sh", f"touch {ran}\nexit 3\n")

    assert read_wake_start_refusal(root, script=script) is None
    assert not ran.exists()


@pytest.mark.rule("BLOCK-19")
@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "expected"),
    [
        (0, "", "", None),
        (1, "error:   x.y\nmessage: m\nremedy:  r\n", "", None),
        (
            125,
            "",
            "error:   printed.by.a.sourced.file\nerror:   wake_secrets.syntax_error\nmessage: secrets file /r/secrets "
            "has a bash syntax error at line 2 and was not sourced.\nremedy:  vi +2 /r/secrets\n",
            (STAGE_ENVIRONMENT, "wake_secrets.syntax_error", "secrets file /r/secrets has a bash syntax error at "
             "line 2 and was not sourced", "vi +2 /r/secrets"),
        ),
        (3, "warning line\n", "", (STAGE_SETTINGS, "", "wake_start_check.sh exited with status 3 and named no "
                                   "refusal", "")),
    ],
    ids=["starts", "other-status", "environment", "settings-unnamed"],
)
def test_the_refusal_is_read_from_the_last_contract_lines_of_the_stream_its_exit_status_names(
    returncode: int, stdout: str, stderr: str, expected: tuple[str, str, str, str] | None
) -> None:
    refusal = wake_start_refusal.parse_refusal(returncode, stdout, stderr, "/r/kanban.cfg")

    found = None if refusal is None else (refusal.stage, refusal.error, refusal.message, refusal.remedy)
    assert found == expected
