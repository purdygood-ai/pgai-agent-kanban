"""
container_host.py
=================
One host for the tests of the container commands: a home, a kanban root, a
temp root and a fake container engine (fake_container_engine.py), with
``container-up.sh`` run on it.

    host = Host(tmp_path, two_project_root, FakeEngine(tmp_path / "engine"))
    host.home.mkdir()
    host.set_engine(containers=host.own_container(status="exited"))
    assert host.up().returncode == 0
    assert len(host.schedulers()) == 1

A test of another container command subclasses :class:`Host` with a method
that runs it.
"""

from __future__ import annotations

import dataclasses
import pathlib
import shlex

from tests.fixtures.fake_container_engine import FakeEngine, container, install_fake_crontab
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_NAME = "pgai-kanban"  # the default container name
_DEFAULT_IMAGE = "pgai-kanban:latest"


@dataclasses.dataclass
class Host:
    """One host: a home, a kanban root, a temp root and a fake engine."""

    tmp_path: pathlib.Path
    root: pathlib.Path
    engine: FakeEngine
    crontab: str | None = None
    env: dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def home(self) -> pathlib.Path:
        return self.tmp_path / "home"

    @property
    def temp(self) -> pathlib.Path:
        return self.tmp_path / "temp"

    def set_engine(self, **scenario) -> None:
        """Set the engine's state; a scheduler started in it beats at once unless told otherwise."""
        log = str(self.root / "logs" / "pseudocron.log")
        self.engine.set_scenario({"images": [_DEFAULT_IMAGE], "scheduler": {"log": log, "fires": True}, **scenario})

    def configure(self, section: str, **settings: str) -> None:
        with (self.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"\n[{section}]\n" + "".join(f"{key} = {value}\n" for key, value in settings.items()))

    def up(self, *args: str) -> BashResult:
        install_fake_crontab(self.engine.bin_dir, self.crontab)
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[self.engine.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
                **self.env,
            },
        )
        command = ["bash", "scripts/container-up.sh", "--heartbeat-timeout", "0", *args]
        return run_bash(self.tmp_path, shlex.join(command), base_env=env)

    def own_container(self, **entry) -> dict:
        """A container of this root under the default name."""
        return {_NAME: container(env=[f"PGAI_AGENT_KANBAN_ROOT_PATH={self.root}"], **entry)}

    def schedulers(self) -> list[dict]:
        """The scheduler processes in the container."""
        entry = self.engine.scenario()["containers"].get(_NAME, {"processes": []})
        return [process for process in entry["processes"] if "pseudocron.py" in process["args"]]

    def runs(self) -> list[list[str]]:
        return [argv for argv in self.engine.calls() if argv[0] == "run"]
