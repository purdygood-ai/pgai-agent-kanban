"""Tests of team/scripts/container-shell.sh: which container its shell opens in, and what a temporary one is given."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.container_host import Host
from tests.fixtures.fake_container_engine import FakeEngine, container
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash

NAME = "pgai-kanban"  # the default container name
DEFAULT_IMAGE = "pgai-kanban:latest"
BASE_IMAGE = "example.invalid/base:1"


class ShellHost(Host):
    """The host, with the shell command."""

    def shell(self, *args: str) -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[self.engine.bin_dir],
            extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp)},
        )
        return run_bash(self.tmp_path, shlex.join(["bash", "scripts/container-shell.sh", *args]), base_env=env)

    def opened(self) -> list[list[str]]:
        """The engine calls that start a container or a process in one."""
        return [argv for argv in self.engine.calls() if argv[0] in ("run", "exec")]


@pytest.fixture
def host(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> ShellHost:
    host = ShellHost(tmp_path, two_project_root, FakeEngine(tmp_path / "engine"))
    host.home.mkdir()
    host.set_engine()
    return host


# --- a temporary container -----------------------------------------------------


@pytest.mark.rule("PROJ-16")
@pytest.mark.parametrize(
    ("args", "image"),
    [
        ([], "pgai-kanban:configured"),
        (["--flavor", "alpha"], "pgai-kanban:alpha"),
        (["--image-tag", "pgai-kanban:mine"], "pgai-kanban:mine"),
    ],
    ids=["config", "flavor", "image-tag"],
)
def test_a_temporary_container_runs_the_image_of_the_flavor_the_tag_or_the_config(host, args, image):
    host.configure("docker", image="pgai-kanban:configured")
    host.set_engine(images=[DEFAULT_IMAGE, "pgai-kanban:configured", "pgai-kanban:alpha", "pgai-kanban:mine"])

    result = host.shell(*args)

    assert result.returncode == 0, result.stderr
    (run,) = host.opened()
    assert (run[0], run[-1]) == ("run", image)


@pytest.mark.rule("PROJ-16")
def test_a_temporary_container_gets_home_root_temp_root_and_dev_tree_at_their_own_paths(host):
    tree = host.tmp_path / "trees" / "alpha"
    tree.mkdir(parents=True)
    cfg = host.root / "projects/project-a/project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace("dev_tree_path = /dev/null", f"dev_tree_path = {tree}"), encoding="utf-8")

    result = host.shell()

    assert result.returncode == 0, result.stderr
    (run,) = host.runs()
    mounts = [value for option, value in zip(run, run[1:], strict=False) if option == "-v"]
    assert sorted(mounts) == sorted(f"{path}:{path}" for path in (host.home, host.root, host.temp, tree))


@pytest.mark.rule("PROJ-16")
def test_a_base_image_is_refused_before_a_temporary_container_runs(host):
    host.set_engine(images=[BASE_IMAGE], image_meta={BASE_IMAGE: {"entrypoint": None}})

    result = host.shell("--image-tag", BASE_IMAGE)

    assert result.returncode == 1
    assert "--build" in printed_remedy(result.stderr, "container_shell.not_kanban_image")
    assert host.opened() == []


@pytest.mark.rule("PROJ-16")
def test_a_temp_root_that_cannot_be_made_opens_no_shell(host):
    host.temp.write_text("a file is in the way\n", encoding="utf-8")

    result = host.shell()

    assert result.returncode == 1
    assert printed_remedy(result.stderr, "container_mounts.temp_root_unavailable")
    assert host.engine.calls() == []


# --- the running container -----------------------------------------------------


@pytest.mark.rule("PROJ-16")
def test_the_running_container_of_this_install_gets_the_shell_and_no_other_is_started(host):
    host.set_engine(containers=host.own_container())

    result = host.shell()

    assert result.returncode == 0, result.stderr
    (call,) = host.opened()
    assert call[0] == "exec" and NAME in call


@pytest.mark.rule("PROJ-16")
def test_a_running_container_of_a_base_image_gets_no_shell(host):
    host.set_engine(
        images=[BASE_IMAGE],
        image_meta={BASE_IMAGE: {"entrypoint": None}},
        containers=host.own_container(image=BASE_IMAGE),
    )

    result = host.shell()

    assert result.returncode == 1
    assert "--build" in printed_remedy(result.stderr, "container_shell.not_kanban_image")
    assert host.opened() == []


@pytest.mark.rule("PROJ-16")
def test_an_image_named_while_the_container_runs_is_refused_not_dropped(host):
    host.set_engine(images=[DEFAULT_IMAGE, "pgai-kanban:alpha"], containers=host.own_container())

    result = host.shell("--flavor", "alpha")

    assert result.returncode == 2
    assert "--new" in printed_remedy(result.stderr, "container_shell.new_required")
    assert host.opened() == []


@pytest.mark.rule("PROJ-16")
def test_the_running_container_of_another_install_with_the_same_name_gets_no_shell(host):
    other = host.tmp_path / "other-root"
    other.mkdir()
    host.set_engine(containers={NAME: container(env=[f"PGAI_AGENT_KANBAN_ROOT_PATH={other}"])})

    result = host.shell()

    assert result.returncode == 1
    assert printed_remedy(result.stderr, "container_shell.container_of_another_root")
    assert host.opened() == []
