"""
open_lane.py
============
A project "demo" with no RC open, for a test of open-rc.sh: its dev tree pushes
to a bare remote, and every step of an open can be made to fail or be met by a
signal.

    from tests.fixtures.open_lane import STEPS, OpenLane
    from tests.fixtures.open_lane import lane as lane  # the fixture

    def test_a_failed_push_undoes_the_open(lane: OpenLane):
        before = lane.everything()
        command, match = STEPS["the push"]
        lane.wrap(command, match, "exit 128")
        assert lane.run("v1.4.0").returncode == 1
        assert lane.everything() == before

``lane`` is a pytest fixture: import it by name into the test file that uses
it. ``lane.record`` and STEPS are those of v1.4.0, the version these tests open.
"""

from __future__ import annotations

import dataclasses
import pathlib
import shlex
import sys

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"

#: Where a signal reaches the open: (the command that creates something, the arguments that name the call).
STEPS = {
    "the release-state write": ("python3", " release-state "),
    "the branch cut": ("git", f" checkout -b {RC_BRANCH} "),
    "the per-RC record write": ("python3", " open-with-attempt "),
    "the push": ("git", f" push -u origin {RC_BRANCH} "),
}


@dataclasses.dataclass(frozen=True)
class OpenLane:
    """A registered project "demo" with no RC open, whose dev tree pushes to a bare remote."""

    base: pathlib.Path
    root: pathlib.Path
    repo: ThrowawayRepo
    shims: RecordingShims

    @property
    def project(self) -> pathlib.Path:
        return self.root / "projects" / "demo"

    @property
    def state(self) -> pathlib.Path:
        return self.project / "release-state.md"

    @property
    def record(self) -> pathlib.Path:
        return self.project / "release-state" / f"{VERSION}.json"

    @property
    def lock(self) -> pathlib.Path:
        return self.root / "locks" / "repo-wake-demo.lock"

    @property
    def pid_file(self) -> pathlib.Path:
        """Holds the pid of the last open-rc.sh that run() started."""
        return self.base / "open-rc.pid"

    def field(self, name: str) -> str:
        return read_state_field(str(self.state), name)

    def set_lock_wait(self, seconds: int) -> None:
        cfg = self.root / "kanban.cfg"
        text = cfg.read_text(encoding="utf-8")
        cfg.write_text(
            text.replace("[wake]\n", f"[wake]\nlock_wait_seconds = {seconds}\n"),
            encoding="utf-8",
        )

    def run(self, *args: str, before: str = "", **variables: str) -> BashResult:
        """Run open-rc.sh for the project; *before* is bash the starting shell runs first."""
        env = build_scrubbed_env(
            home_dir=self.base,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.base / "temp"),
                **variables,
            },
        )
        command = shlex.join(["bash", "scripts/cm/open-rc.sh", "--project", "demo", *args])
        started = f'bash -c \'echo $$ > "$1"; shift; exec "$@"\' open-rc {shlex.quote(str(self.pid_file))} {command}'
        return run_bash(self.base, f"{before}\n{started}", base_env=env)

    def everything(self) -> dict[str, object]:
        """What an open changes: the project's files, the branches and tags here and on the remote, and HEAD.

        The refusal ledger is left out: it records the refusal itself.
        """
        found: dict[str, object] = {
            str(path.relative_to(self.project)): path.read_bytes()
            for path in self.project.rglob("*")
            if path.is_file() and path.name != "refusal-ledger.md"
        }
        found["branches and tags"] = self.repo.git("for-each-ref", "refs/heads", "refs/tags")
        found["on the remote"] = self.repo.remote_git("for-each-ref")
        found["checked out"] = self.repo.git("rev-parse", "--abbrev-ref", "HEAD")
        found["uncommitted"] = self.repo.git("status", "--porcelain")
        return found

    def wrap(self, command: str, match: str, body: str) -> Shim:
        """Run *body* for each call of *command* whose arguments hold *match*; it finds the real command in $real.

        The real git is git's own binary, past any git-boundary guard on PATH: a guard would hand each call back here.
        """
        real = sys.executable if command == "python3" else real_command(command)
        chosen = f'[[ " $* " == *{shlex.quote(match)}* ]] && {{ {body}\n}}'
        return self.shims.add(command, body=f'real={shlex.quote(str(real))}\n{chosen}\nexec "$real" "$@"')

    def signal(self, name: str) -> str:
        """Bash that sends signal *name* to the running open-rc.sh."""
        return f'kill -{name} "$(cat {shlex.quote(str(self.pid_file))})"'


@pytest.fixture
def lane(tmp_path, two_project_root, throwaway_repo, recording_shims) -> OpenLane:
    add_registered_project(two_project_root, "demo")
    use_dev_tree(two_project_root, "demo", throwaway_repo.tree, "ai_")
    return OpenLane(tmp_path, two_project_root, throwaway_repo, recording_shims)
