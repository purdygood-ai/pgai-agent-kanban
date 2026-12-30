"""Tests of ``scripts/dashboard/kill.sh``: which dashboard state a kill removes."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.dashboard_host import Host, host_fixture  # noqa: F401
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


def _dashboard(host: Host, name: str, root: pathlib.Path | None = None) -> None:
    """A finished dashboard session of the install at *root* (default: the host's own)."""
    host.session_of(str(root or host.root), name)
    host.tmux("set-option", "-t", f"={name}:", "@pgai_dashboard", "1")


def _state(host: Host, session: str) -> list[pathlib.Path]:
    """Write the state one pane of *session* keeps: its armed report and its loop's entry."""
    pane = host.tmux("list-panes", "-t", f"={session}:", "-F", "#{pane_id}").strip()
    script = (
        "set -e; source scripts/dashboard/lib/pane_readiness.sh; source scripts/dashboard/lib/cadence.sh; "
        f'for path in "$(dashboard_pane_armed_dir "$PGAI_AGENT_KANBAN_ROOT_PATH" {session})/main.0" '
        f'"$(dashboard_cadence_loop_registry_path {pane})"; do echo state > "$path"; echo "$path"; done'
    )
    env = build_scrubbed_env(home_dir=host.tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(host.root)})
    done = run_bash(host.tmp_path, script, base_env=env)
    assert done.returncode == 0, done.stderr
    return [pathlib.Path(line) for line in done.stdout.splitlines()]


def _shared_state(host: Host) -> pathlib.Path:
    """Write a file every session of the install reads: a render snapshot."""
    snapshot = host.root / "logs" / "dashboard" / "snapshots" / "board"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text("state\n", encoding="utf-8")
    return snapshot


def _present(paths: list[pathlib.Path]) -> list[pathlib.Path]:
    return [path for path in paths if path.exists()]


@pytest.mark.rule("CLEAN-11")
def test_a_kill_removes_its_own_sessions_state_and_none_of_a_live_session(host: Host):
    shared = _shared_state(host)
    for name in ("board", "other"):
        _dashboard(host, name)
    own, others = _state(host, "board"), _state(host, "other")

    done = host.dashboard("kill.sh --session board")

    assert done.returncode == 0, done.stderr
    assert host.sessions() == ["other"]
    assert _present(own) == []
    assert _present([*others, shared]) == [*others, shared]


@pytest.mark.rule("CLEAN-11")
def test_a_kill_of_a_session_that_does_not_exist_removes_no_state(host: Host):
    shared = _shared_state(host)
    _dashboard(host, "board")
    state = [*_state(host, "board"), shared]

    done = host.dashboard("kill.sh --session gone")

    assert done.returncode == 0, done.stderr
    assert host.sessions() == ["board"]
    assert _present(state) == state


@pytest.mark.rule("CLEAN-11")
@pytest.mark.parametrize("neighbor", [False, True], ids=["alone", "beside-another-installs-dashboard"])
def test_killing_the_last_session_of_the_install_removes_the_whole_state_folder(host: Host, neighbor: bool):
    shared = _shared_state(host)
    _dashboard(host, "board")
    _state(host, "board")
    if neighbor:
        _dashboard(host, "theirs", host.tmp_path / "other-install")

    done = host.dashboard("kill.sh --session board")

    assert done.returncode == 0, done.stderr
    assert host.sessions() == (["theirs"] if neighbor else [])
    assert not shared.parents[1].exists()
    assert shared.parents[2].is_dir()
