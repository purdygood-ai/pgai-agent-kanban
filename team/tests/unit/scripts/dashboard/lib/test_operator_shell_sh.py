"""Tests of ``scripts/dashboard/lib/operator_shell.sh``: the lines that start an operator shell pane."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TAG = "# pgai-agent-kanban-dashboard"
TRAP = "trap '' USR1; "
#: A stand-in for create.sh's dashboard_send_armed_keys, which the function calls for the first command.
SEND_ARMED_KEYS = (
    'dashboard_send_armed_keys() { tmux send-keys -t "${SESSION_NAME}:$1" '
    '"$(dashboard_pane_wrap_cmd_no_marker "$2")" Enter; }'
)


@pytest.mark.rule("DASH-19")
def test_the_resident_shell_keeps_the_users_history_and_records_no_line_of_the_dashboard(
    tmp_path: pathlib.Path, recording_shims: RecordingShims
):
    tmux = recording_shims.add("tmux")
    root = tmp_path / "root"
    root.mkdir()
    (root / "shell-env").write_text("", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={"SESSION_NAME": "board", "KANBAN_ROOT": str(root), "PANE_ARMED_DIR": str(tmp_path / "armed")},
    )
    script = (
        "source scripts/dashboard/lib/pane_readiness.sh && source scripts/dashboard/lib/operator_shell.sh && "
        f"{SEND_ARMED_KEYS} && dashboard_init_operator_shell operator.4 operator"
    )

    done = run_bash(tmp_path, script, base_env=env)

    assert done.returncode == 0, done.stderr
    lines = [args[-2] for args in tmux.calls if args[0] == "send-keys"]
    assert len(lines) == 5, lines
    first, rearm, *_, last = lines
    assert first.startswith(TRAP) and "exec env -u HISTFILE bash -l'" in first
    assert rearm.startswith(f"{TRAP}set +o history; history -c; ")
    assert [line for line in lines if "set -o history" in line] == [last]
    assert last.endswith(f"; set -o history {TAG}")
    assert all(line.endswith(f" {TAG}") for line in lines)
