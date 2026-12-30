"""
dashboard_host.py
=================
One host of a test's own for the dashboard's session scripts (create.sh,
attach.sh, detach.sh, kill.sh): a private tmux server, recording shims before
it on PATH, and one install with the project ``demo``.

    from tests.fixtures.dashboard_host import Host, host_fixture  # noqa: F401

    def test_a_kill_ends_the_session(host: Host):
        host.session_of(str(host.root))
        assert host.dashboard("kill.sh").returncode == 0
        assert host.sessions() == []

A test that needs another scope or server calls ``build_host`` itself. No
script attaches a terminal: an ``attach-session`` is recorded and answered,
every other tmux verb reaches the private server.
"""

from __future__ import annotations

import dataclasses
import pathlib

import pytest

from tests.fixtures.dashboard_render_fixture import build_dashboard_project_root
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

DEFAULT_SESSION = "pgai-kanban-dashboard"
ROOT_STAMP = "@pgai_kanban_root"
BUILD_COMPLETE = "@pgai_build_complete"


@dataclasses.dataclass(frozen=True)
class Host:
    """One host of the test's own: its tmux server, the shims before it on PATH, and one install."""

    tmp_path: pathlib.Path
    server: PrivateTmux
    shims: RecordingShims
    root: pathlib.Path

    def dashboard(self, command: str) -> BashResult:
        """Run ``scripts/dashboard/<command>`` as this install, against the test's own tmux server."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                **self.server.env,
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            },
        )
        return run_bash(self.tmp_path, f"bash scripts/dashboard/{command}", base_env=env, timeout=60)

    def tmux(self, *args: str) -> str:
        """The output of one tmux command on the server the scripts reach."""
        return self.server.run(*args, default_socket=True).stdout

    def sessions(self) -> list[str]:
        return self.tmux("list-sessions", "-F", "#{session_name}").split()

    def tmux_verbs(self) -> set[str]:
        """The tmux subcommands the scripts ran."""
        return {args[0] for name, args in self.shims.calls if name == "tmux" and args}

    def session_of(self, stamped_root: str | None, name: str = DEFAULT_SESSION) -> None:
        """Start a finished dashboard session, stamped with *stamped_root* (None: no stamp)."""
        self.server.run("new-session", "-d", "-s", name, "exec cat", default_socket=True)
        self.tmux("set-option", "-t", f"={name}:", BUILD_COMPLETE, "1")
        if stamped_root is not None:
            self.tmux("set-option", "-t", f"={name}:", ROOT_STAMP, stamped_root)


def build_host(tmp_path: pathlib.Path, server: PrivateTmux) -> Host:
    """A host with one install of one project, ``demo``, its scripts reaching *server* and no crontab."""
    shims = RecordingShims(tmp_path / "shim-bin")
    # No terminal to attach: the attach is recorded and answered, every other verb reaches tmux.
    shims.add("tmux", body=f'[[ "$1" == attach-session ]] && exit 0\nexec {server.tmux} "$@"')
    shims.add("crontab", exit_code=1)
    root = build_dashboard_project_root(tmp_path, project_name="demo", dev_tree_mode="unconfigured").kanban_root
    return Host(tmp_path, server, shims, root)


@pytest.fixture(name="host")
def host_fixture(tmp_path: pathlib.Path, private_tmux: PrivateTmux) -> Host:
    """Pytest fixture ``host``: a host of the test's own."""
    return build_host(tmp_path, private_tmux)
