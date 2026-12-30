"""Tests of team/scripts/container-up.sh: when it starts a container, of which image, and with which scheduler."""

from __future__ import annotations

import datetime
import pathlib
import shlex

import pytest

from tests.fixtures.container_host import Host
from tests.fixtures.fake_container_engine import FakeEngine, container, scheduler_process
from tests.unit.shell_harness import BashResult

NAME = "pgai-kanban"  # the default container name
DEFAULT_IMAGE = "pgai-kanban:latest"
BASE_IMAGE = "example.invalid/base:1"


@pytest.fixture
def host(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> Host:
    host = Host(tmp_path, two_project_root, FakeEngine(tmp_path / "engine"))
    host.home.mkdir()
    host.set_engine()
    return host


def _error_key(result: BashResult) -> str:
    """The key of the refusal on stderr."""
    keys = [line.split(":", 1)[1].strip() for line in result.stderr.splitlines() if line.startswith("error:")]
    assert len(keys) == 1, result.stderr
    return keys[0]


def _remedy(result: BashResult) -> str:
    return result.stderr.partition("remedy:")[2]


# --- cron or the container, never both ----------------------------------------


@pytest.mark.rule("PROJ-11")
@pytest.mark.parametrize(
    "crontab",
    [
        "* * * * * {root}/scripts/wake-batch.sh --agent=pm\n",
        "BOARD={root}\n*/5 * * * * $BOARD/scripts/wake.sh coder\n",
        '* * * * * bash "{root}"/scripts/wake-batch.sh --agent=pm\n',
        "* * * * * bash '{root}'/scripts/wake-batch.sh --agent=pm\n",
        "* * * * * cd {root} && bash scripts/wake-batch.sh --agent=pm\n",
        '* * * * * cd "{root}"; ./scripts/wake.sh coder\n',
    ],
    ids=[
        "written-out",
        "through-a-variable",
        "root-in-quotes",
        "root-in-single-quotes",
        "cd-into-the-root",
        "cd-then-dot-slash",
    ],
)
def test_a_wake_line_of_this_root_in_the_crontab_refuses_the_start(host, crontab):
    host.crontab = crontab.format(root=host.root)

    result = host.up()

    assert (result.returncode, _error_key(result)) == (1, "container_up.host_cron_wake_lines")
    assert host.engine.calls() == []


@pytest.mark.rule("PROJ-11")
def test_wake_lines_of_another_root_do_not_count(host):
    host.crontab = (
        f"* * * * * {host.root}-2/scripts/wake-batch.sh --agent=pm\n"
        f"#* * * * * {host.root}/scripts/wake-batch.sh --agent=pm\n"
        f'* * * * * bash "{host.root}-2"/scripts/wake-batch.sh --agent=pm\n'
        f"* * * * * cd {host.root}-2 && bash scripts/wake-batch.sh --agent=pm\n"
        "* * * * * bash scripts/wake-batch.sh --agent=pm\n"
        f'#* * * * * bash "{host.root}"/scripts/wake-batch.sh --agent=pm\n'
        f"#* * * * * cd {host.root} && bash scripts/wake-batch.sh --agent=pm\n"
        f"* * * * * cd {host.root} && cd /tmp && bash scripts/wake-batch.sh --agent=pm\n"
    )

    result = host.up()

    assert result.returncode == 0, result.stderr
    assert len(host.schedulers()) == 1


# --- the image: built only when asked, never pulled ----------------------------


@pytest.mark.rule("PROJ-11")
@pytest.mark.parametrize(
    ("image", "present", "option", "builds", "starts"),
    [
        ("pgai-kanban:alpha", False, [], 0, False),
        ("pgai-kanban:alpha", False, ["--build"], 1, True),
        ("pgai-kanban:alpha", True, ["--build"], 0, True),
        ("pgai-kanban:alpha", True, ["--rebuild"], 1, True),
        (BASE_IMAGE, False, ["--build"], 0, False),
    ],
    ids=["missing", "missing-build", "present-build", "present-rebuild", "missing-base-image-build"],
)
def test_an_image_is_built_only_on_request_and_never_pulled(
    host, recording_shims, image, present, option, builds, starts
):
    checkout = host.tmp_path / "checkout"
    (checkout / "docker" / "alpha").mkdir(parents=True)
    (checkout / "docker" / "alpha" / "Dockerfile").write_text(f"FROM {BASE_IMAGE}\n", encoding="utf-8")
    recording_shims.add(
        "build.sh",
        at=checkout / "docker" / "build.sh",
        body=f'docker build -f {shlex.quote(str(checkout))}/docker/"$1"/Dockerfile -t "pgai-kanban:$1" .',
    )
    host.env["PGAI_DEV_TREE_PATH"] = str(checkout)
    host.set_engine(images=[DEFAULT_IMAGE, *([image] if present else [])])

    result = host.up("--image-tag", image, *option)

    commands = host.engine.commands()
    assert result.returncode == (0 if starts else 1), result.stderr
    assert (commands.count("build"), commands.count("run")) == (builds, int(starts))
    assert not [argv for argv in host.engine.calls() if "pull" in argv[0] or "--pull" in argv]


# --- exactly one scheduler -----------------------------------------------------


@pytest.mark.rule("PROJ-11")
@pytest.mark.parametrize("found", ["absent", "stopped", "running-without-a-scheduler"])
def test_a_start_leaves_exactly_one_scheduler_in_the_container(host, found):
    states = {
        "absent": {},
        "stopped": host.own_container(status="exited"),
        "running-without-a-scheduler": host.own_container(),
    }
    host.set_engine(containers=states[found])

    result = host.up()

    assert result.returncode == 0, result.stderr
    assert len(host.schedulers()) == 1
    assert list(host.engine.scenario()["containers"]) == [NAME]


@pytest.mark.rule("PROJ-11")
def test_a_container_with_a_live_scheduler_is_left_alone(host):
    host.set_engine(containers=host.own_container(processes=[scheduler_process(40, host.root)]))
    before = host.engine.scenario()

    result = host.up()

    assert result.returncode == 0, result.stderr
    assert host.engine.scenario() == before


@pytest.mark.rule("PROJ-16")
@pytest.mark.parametrize(
    ("running", "noted"),
    [("localhost/pgai-kanban:latest", False), ("localhost/pgai-kanban:rocky9", True)],
    ids=["the-image-asked-for-under-its-podman-name", "another-image"],
)
def test_a_running_container_is_noted_only_when_it_runs_another_image_than_the_one_asked_for(
    tmp_path, two_project_root, running, noted
):
    host = Host(tmp_path, two_project_root, FakeEngine(tmp_path / "engine", name="podman"))
    host.home.mkdir()
    host.configure("docker", docker_exe="podman")
    scheduler = scheduler_process(40, host.root)
    host.set_engine(images=[running], containers=host.own_container(image=running, processes=[scheduler]))

    result = host.up()

    notes = [line for line in result.stdout.splitlines() if "note:" in line]
    assert result.returncode == 0, result.stderr
    assert [running in line and DEFAULT_IMAGE in line for line in notes] == ([True] if noted else []), result.stdout


@pytest.mark.rule("PROJ-11")
def test_a_scheduler_outside_the_container_is_not_reported_as_the_containers_own(host):
    log = host.root / "logs" / "pseudocron.log"
    host.set_engine(scheduler={"log": str(log), "refused": True})  # the other one holds the root's lock
    beat = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=1)  # it goes on beating after the start
    log.write_text(f"{beat:%Y-%m-%dT%H:%M:%SZ} fired (minute={beat:%M}): scripts/wake-batch.sh\n", encoding="utf-8")

    result = host.up()

    assert (result.returncode, _error_key(result)) == (1, "container_up.heartbeat_unconfirmed")
    assert host.schedulers() == []


# --- which image, which mounts -------------------------------------------------


@pytest.mark.rule("PROJ-16")
@pytest.mark.parametrize(
    ("image", "entrypoint"),
    [(BASE_IMAGE, None), ("pgai-kanban:mine", ["/bin/sh"])],
    ids=["base-image-of-a-flavor", "kanban-name-on-another-image"],
)
def test_an_image_that_is_no_kanban_image_is_refused_before_the_run(host, image, entrypoint):
    host.set_engine(images=[image], image_meta={image: {"entrypoint": entrypoint}})

    result = host.up("--image-tag", image)

    assert (result.returncode, _error_key(result)) == (1, "container_up.not_kanban_image")
    assert "--build" in _remedy(result)
    assert host.runs() == []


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
def test_the_image_comes_from_the_flavor_the_tag_or_the_config(host, args, image):
    host.configure("docker", image="pgai-kanban:configured")
    host.set_engine(images=[DEFAULT_IMAGE, "pgai-kanban:configured", "pgai-kanban:alpha", "pgai-kanban:mine"])

    result = host.up(*args)

    assert result.returncode == 0, result.stderr
    assert host.engine.scenario()["containers"][NAME]["image"] == image


def _mounts(host: Host) -> list[str]:
    (argv,) = host.runs()
    return [argv[i + 1] for i, word in enumerate(argv) if word == "-v"]


@pytest.mark.rule("PROJ-16")
def test_home_root_temp_root_and_outside_dev_trees_are_mounted_at_their_own_paths(host):
    trees = {"project-a": host.tmp_path / "trees" / "alpha", "project-b": host.tmp_path / "trees" / "beta tree"}
    for project, tree in trees.items():
        tree.mkdir(parents=True)
        cfg = host.root / "projects" / project / "project.cfg"
        text = cfg.read_text(encoding="utf-8")
        cfg.write_text(text.replace("dev_tree_path = /dev/null", f"dev_tree_path = {tree}"), encoding="utf-8")

    result = host.up()

    assert result.returncode == 0, result.stderr
    assert sorted(_mounts(host)) == sorted(f"{p}:{p}" for p in (host.home, host.root, host.temp, *trees.values()))


@pytest.mark.rule("PROJ-16")
def test_a_configured_temp_root_under_the_home_shorthand_is_mounted_at_its_real_path(host):
    host.configure("paths", tmp_root="~/scratch")
    host.env |= {"PGAI_AGENT_KANBAN_TEMP_DIR": "", "PGAI_TEST_TEMP_PARENT": ""}
    temp_root = host.home / "scratch" / "pgai_kanban_tmp"

    result = host.up()

    assert result.returncode == 0, result.stderr
    assert temp_root.is_dir()
    assert f"{temp_root}:{temp_root}" in _mounts(host)


@pytest.mark.rule("PROJ-16")
def test_a_temp_root_that_cannot_be_made_is_refused(host):
    host.temp.write_text("a file is in the way\n", encoding="utf-8")

    result = host.up()

    assert (result.returncode, _error_key(result)) == (1, "container_mounts.temp_root_unavailable")
    assert host.engine.calls() == []


@pytest.mark.rule("PROJ-16")
def test_the_container_of_another_install_with_the_same_name_is_left_alone(host):
    other = host.tmp_path / "other-root"
    other.mkdir()
    host.set_engine(containers={NAME: container(env=[f"PGAI_AGENT_KANBAN_ROOT_PATH={other}"])})
    before = host.engine.scenario()

    result = host.up()

    assert (result.returncode, _error_key(result)) == (1, "container_up.container_of_another_root")
    assert host.engine.scenario() == before
