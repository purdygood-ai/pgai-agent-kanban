"""Tests of ``scripts/dashboard/lib/debug_log_cap.sh``: a pane's debug log stays under its size cap."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

CAP = 100


def _run_loop(tmp_path: pathlib.Path, root: pathlib.Path, steps: str) -> pathlib.Path:
    """Run *steps* of a pane's loop with the cap in kanban.cfg; the loop's debug log, ``$log``, is returned."""
    (root / "kanban.cfg").write_text(f"[dashboard]\npane_debug_log_max_bytes = {CAP}\n", encoding="utf-8")
    log = tmp_path / "main.0.log"
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "log": str(log)})
    done = run_bash(tmp_path, f"source scripts/dashboard/lib/debug_log_cap.sh; {steps}", base_env=env)
    assert done.returncode == 0, done.stderr
    return log


@pytest.mark.rule("CLEAN-11")
@pytest.mark.parametrize(
    "steps",
    [
        'printf %s "$old" >&5; dashboard_debug_log_cap_init "$log"',
        'dashboard_debug_log_cap_init "$log"; printf %s "$old" >&5; dashboard_debug_log_cap_tick $((EPOCHSECONDS + 61))',
    ],
    ids=["over-the-cap-at-the-start", "grown-over-the-cap-while-running"],
)
def test_a_capped_log_keeps_one_copy_and_its_open_writer_goes_on_in_it(
    tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path, steps: str
):
    old = "o" * (CAP + 1)
    (tmp_path / "main.0.log.1").write_text("an older copy\n", encoding="utf-8")

    log = _run_loop(tmp_path, minimal_kanban_root, f'old={old}; exec 5>>"$log"; {steps}; echo written after >&5')

    text = log.read_text(encoding="utf-8")
    assert text.splitlines()[-1] == "written after"
    assert old not in text
    assert "\0" not in text
    assert {path.name: path.read_text(encoding="utf-8") for path in tmp_path.glob("main.0.log.*")} == {
        "main.0.log.1": old
    }


@pytest.mark.rule("CLEAN-11")
def test_a_log_at_its_cap_is_left_whole(tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path):
    full = "o" * CAP

    log = _run_loop(tmp_path, minimal_kanban_root, f'printf %s {full} > "$log"; dashboard_debug_log_cap_init "$log"')

    assert log.read_text(encoding="utf-8") == full
    assert list(tmp_path.glob("main.0.log.*")) == []
