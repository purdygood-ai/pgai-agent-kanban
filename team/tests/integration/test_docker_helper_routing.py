"""
test_docker_helper_routing.py
=============================
End-to-end proof that the scripts whose container-engine calls go through
the shared helper (pgai_docker, team/scripts/lib/docker_use.sh) really do:
each run lands in the install's logs/docker-use.log with the right events,
and the engine sees exactly the commands the script meant to send.

The "engine" is a stub on PATH that records every call and answers with a
fixed status -- the scripts, the helper, the log and the sandboxed kanban
root are all real. No real container engine is ever invoked.

  * container-shell.sh launches the workspace container through the
    helper: one START/FINISH pair naming the run command (the image
    presence probe before it is not recorded), and the shell's own exit
    status is the engine's.
  * container-shell.sh first asks for the managed container (--name, else
    kanban.cfg [docker] container_name, else pgai-kanban). Running, it
    attaches: one exec into it with the kanban root as working directory,
    no run, and a first line naming it and saying it attached. Absent or
    stopped, it issues the same run as without the lookup and says it
    started a temporary container. --new always runs, without the lookup;
    --image-tag, --flavor, --build, --rebuild or --mount without --new
    while the managed container runs is refused dual-channel with a
    runnable remedy naming --new; a failed state query is refused without a
    run. These cases answer from the scenario-driven fake engine
    (tests/fixtures/fake_container_engine.py).
  * container-shell.sh's temporary container takes --flavor, --build and
    --rebuild as container-up.sh does (lib/container_image_ensure.sh):
    --build builds a missing kanban image through scripts/container-build.sh
    and then runs it, a present one not at all; --rebuild builds it even
    when present; without either a missing image is refused before any run
    with the same command plus --build as the remedy, which runs as
    printed; a non-kanban image is never built or pulled; a failed build
    stops before the run, naming the flavor; --flavor with --image-tag is a
    usage error; --help names scripts/container-build.sh, never
    docker/build.sh. Inside an agent wake --build builds nothing, says
    nothing was built and issues no run. The checkout container-build.sh
    builds from is this tree (PGAI_DEV_TREE_PATH), whose docker/build.sh
    runs against the fake engine.
  * an image whose configured entrypoint is not /entrypoint.sh is not a
    kanban image: --new refuses it before the run, and an attach to a
    running container of one refuses before the exec, dual-channel with
    scripts/container-up.sh --flavor FLAVOR --build in the remedy.
  * run-three-host-matrix.sh, authorized by the operator, records one
    START/FINISH session for the whole run with the selected image, and
    every engine command it issues (daemon probe, image listing, base
    build, teardown) reaches the stub; with every build succeeding, both
    suite containers it starts pass --init.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import subprocess

import pytest

from tests.fixtures.fake_container_engine import FakeEngine, container
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_SCRIPTS = _TEAM_DIR / "scripts"

_ENGINE_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log}"
case "$1" in
  info|version|images|ps) exit 0 ;;
  image) [[ "$2" == inspect ]] && exit 0 ;;
  container) [[ "$2" == inspect ]] && {{ echo "Error: No such container: $3" >&2; exit 1; }} ;;
esac
exit {status}
"""


def _sandbox(tmp_path: pathlib.Path, status: int) -> tuple[dict[str, str], pathlib.Path, pathlib.Path]:
    root = tmp_path / "kanban_root"
    (root / "projects").mkdir(parents=True)
    temp = tmp_path / "tmp"
    temp.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    engine_log = tmp_path / "engine.log"
    stub = bin_dir / "docker"
    stub.write_text(_ENGINE_STUB.format(log=engine_log, status=status), encoding="utf-8")
    stub.chmod(0o755)
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "PGAI_TASKS_DIR",
            "PGAI_PROJECT_ROOT",
            "PGAI_PROJECT_NAME",
            "PGAI_AGENT_WAKE_ACTIVE",
            "PGAI_AGENT_ROLE",
            "PGAI_TASK_ID",
            "PGAI_CONTAINER_TIER",
            "PGAI_DOCKER_USE_SESSION",
        )
    }
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
        HOME=str(home),
        KANBAN_ROOT=str(root),
        PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
        PGAI_AGENT_KANBAN_TEMP_DIR=str(temp),
        PGAI_DEV_TREE_PATH=str(_REPO_ROOT),
    )
    return env, root / "logs" / "docker-use.log", engine_log


def test_container_shell_launch_is_recorded_and_returns_the_engine_status(tmp_path: pathlib.Path) -> None:
    env, use_log, engine_log = _sandbox(tmp_path, status=7)
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "container-shell.sh"), "--image-tag", "pgai-agent-kanban-debian:latest"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    assert result.returncode == 7, result.stderr
    calls = engine_log.read_text(encoding="utf-8").splitlines()
    # No managed container, so a temporary one, once its image is found; --init
    # gives it a reaping PID 1.
    assert len(calls) == 3 and calls[0] == "container inspect pgai-kanban", calls
    assert calls[1] == "image inspect pgai-agent-kanban-debian:latest", calls
    assert calls[2].startswith("run --rm -it --init "), calls
    assert calls[2].endswith(" pgai-agent-kanban-debian:latest"), calls
    lines = use_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert re.match(
        r"^\S+Z START actor=operator task=- script=container-shell\.sh images=- command=docker_run$", lines[0]
    ), lines
    assert re.match(
        r"^\S+Z FINISH actor=operator task=- script=container-shell\.sh images=- command=docker_run "
        r"duration=\d+s exit=7$",
        lines[1],
    ), lines



# ---------------------------------------------------------------------------
# container-shell.sh: attach to the managed container, or a temporary one
# ---------------------------------------------------------------------------

_SHELL_IMAGE = "pgai-kanban:latest"
_SHELL_SH = _SCRIPTS / "container-shell.sh"
_BUILD_CMD_SH = _SCRIPTS / "container-build.sh"
_MANAGED = "pgai-kanban"


class _ShellBox:
    """A throwaway kanban root, HOME and temp dir with the scenario-driven
    fake engine first on PATH; *managed* is the managed container's state
    (``None`` for no such container)."""

    def __init__(
        self,
        tmp_path: pathlib.Path,
        managed: str | None,
        *,
        name: str = _MANAGED,
        images: list[str] | None = None,
    ) -> None:
        self.root = (tmp_path / "kanban_root").resolve()
        self.root.mkdir()
        self.home = (tmp_path / "home").resolve()
        self.home.mkdir()
        temp = tmp_path / "tmp"
        temp.mkdir()
        containers = {} if managed is None else {name: container(status=managed, image=_SHELL_IMAGE)}
        if images is None:
            images = [_SHELL_IMAGE, "pgai-kanban:debian", "custom:v9"]
        self.engine = FakeEngine(tmp_path / "engine", scenario={"images": images, "containers": containers})
        self.env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[self.engine.bin_dir],
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp),
                "PGAI_DEV_TREE_PATH": str(_REPO_ROOT),
            },
        )

    def shell(self, *args: str) -> subprocess.CompletedProcess:
        return self.run_command(["bash", str(_SHELL_SH), *args])

    def run_command(self, argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv, capture_output=True, text=True, env=self.env, stdin=subprocess.DEVNULL, timeout=60
        )

    def verbs(self) -> list[str]:
        return [call[0] for call in self.engine.calls()]

    def built_flavors(self) -> list[str]:
        """The flavor of each build the fake engine ran: the folder holding its -f Dockerfile."""
        builds = [call for call in self.engine.calls() if call[0] == "build"]
        return [pathlib.Path(argv[argv.index("-f") + 1]).parent.name for argv in builds]

    def use_log(self) -> list[str]:
        log = self.root / "logs" / "docker-use.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _contract(stderr: str, error_prefix: str = "") -> dict[str, str]:
    """The error/message/remedy fields of the dual-channel block in *stderr*:
    the first one, or with *error_prefix* the last whose error key starts with it
    (a nested container-build.sh prints its own block first)."""
    lines = stderr.splitlines()
    if error_prefix:
        starts = [i for i, line in enumerate(lines) if line.startswith("error:") and line[6:].strip().startswith(error_prefix)]
        lines = lines[starts[-1] :] if starts else []
    fields: dict[str, str] = {}
    for line in lines:
        for key in ("error", "message", "remedy"):
            if line.startswith(f"{key}:") and key not in fields:
                fields[key] = line[len(key) + 1 :].strip()
    return fields


def test_container_shell_attaches_to_the_running_managed_container_in_the_kanban_root(
    tmp_path: pathlib.Path,
) -> None:
    box = _ShellBox(tmp_path, "running")
    result = box.shell()

    assert result.returncode == 0, result.stderr
    assert box.engine.calls() == [
        ["container", "inspect", _MANAGED],
        ["exec", "-it", "-w", str(box.root), _MANAGED, "/entrypoint.sh"],
    ]
    first = result.stderr.splitlines()[0]
    assert first.startswith(f"container-shell.sh: attached to running container '{_MANAGED}'"), result.stderr
    lines = box.use_log()
    assert len(lines) == 2 and all("command=docker_exec" in line for line in lines), lines


@pytest.mark.parametrize("managed", [None, "exited"], ids=["absent", "stopped"])
def test_container_shell_starts_a_temporary_container_when_the_managed_one_is_not_running(
    tmp_path: pathlib.Path, managed: str | None
) -> None:
    box = _ShellBox(tmp_path, managed)
    result = box.shell()

    assert result.returncode == 0, result.stderr
    assert box.verbs() == ["container", "image", "run"], box.engine.calls()
    run = box.engine.calls()[2]
    assert run[:4] == ["run", "--rm", "-it", "--init"] and run[-1] == _SHELL_IMAGE, run
    assert f"-e PGAI_AGENT_KANBAN_ROOT_PATH={box.root}" in " ".join(run), run
    state = "absent" if managed is None else "stopped"
    assert result.stderr.splitlines()[0].startswith(
        f"container-shell.sh: started a temporary container (container '{_MANAGED}' is {state}): "
    ), result.stderr


@pytest.mark.parametrize("managed", ["running", None], ids=["managed-running", "managed-absent"])
def test_container_shell_new_always_starts_a_temporary_container(tmp_path: pathlib.Path, managed: str | None) -> None:
    box = _ShellBox(tmp_path, managed)
    result = box.shell("--new", "--image-tag", "custom:v9", "--mount", "/srv/a:/a")

    assert result.returncode == 0, result.stderr
    assert box.verbs() == ["image", "run"], box.engine.calls()
    assert box.engine.calls()[1][-3:] == ["-v", "/srv/a:/a", "custom:v9"], box.engine.calls()
    assert result.stderr.startswith("container-shell.sh: started a temporary container (--new): "), result.stderr


@pytest.mark.parametrize(
    "args,named",
    [
        (["--image-tag", "custom:v9"], ["--image-tag"]),
        (["--mount=/srv/a:/a"], ["--mount"]),
        (["-t", "custom:v9", "--mount", "/srv/a:/a"], ["--image-tag", "--mount"]),
        (["--flavor", "debian"], ["--flavor"]),
        (["--build"], ["--build"]),
        (["--rebuild"], ["--rebuild"]),
        (["--flavor=debian", "--build", "--mount", "/srv/a:/a"], ["--flavor", "--build", "--mount"]),
    ],
    ids=["image-tag", "mount", "both", "flavor", "build", "rebuild", "flavor-build-mount"],
)
def test_container_shell_refuses_new_container_options_while_the_managed_one_runs(
    tmp_path: pathlib.Path, args: list[str], named: list[str]
) -> None:
    box = _ShellBox(tmp_path, "running")
    result = box.shell(*args)

    assert result.returncode == 2, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.new_required", result.stderr
    assert f"container '{_MANAGED}' is running" in fields["message"], fields
    assert all(option in fields["message"] for option in named), fields
    assert "--new" in fields["message"] and " --new " in fields["remedy"], fields
    assert box.verbs() == ["container"], box.engine.calls()

    # The remedy runs as printed: the same options, with --new, start a temporary container.
    rerun = box.run_command(["bash", "-c", fields["remedy"]])
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    verbs = box.verbs()
    assert verbs[0] == "container" and verbs[-1] == "run" and "exec" not in verbs, box.engine.calls()


@pytest.mark.parametrize("managed", ["running", "exited"])
def test_container_shell_refuses_the_container_of_another_install(tmp_path: pathlib.Path, managed: str) -> None:
    box = _ShellBox(tmp_path, managed)
    other = tmp_path / "other install"
    other.mkdir()
    scenario = box.engine.scenario()
    scenario["containers"][_MANAGED]["env"] = [f"PGAI_AGENT_KANBAN_ROOT_PATH={other}"]
    box.engine.set_scenario(scenario)

    result = box.shell()

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.container_of_another_root", result.stderr
    assert str(other) in fields["message"] and "container_name" in fields["message"], fields
    assert box.verbs() == ["container"], box.engine.calls()

    # --new does not look at the named container.
    new = box.shell("--new")
    assert new.returncode == 0, new.stdout + new.stderr
    assert box.verbs()[-2:] == ["image", "run"], box.engine.calls()


def test_container_shell_attaches_to_its_own_container_named_through_a_symlink(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, "running")
    link = tmp_path / "root-link"
    link.symlink_to(box.root)
    scenario = box.engine.scenario()
    scenario["containers"][_MANAGED]["env"] = [f"PGAI_AGENT_KANBAN_ROOT_PATH={link}"]
    box.engine.set_scenario(scenario)

    result = box.shell()

    assert result.returncode == 0, result.stderr
    assert box.engine.calls()[-1] == ["exec", "-it", "-w", str(box.root), _MANAGED, "/entrypoint.sh"]


def test_container_shell_refuses_when_the_state_query_fails(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, "running")
    scenario = box.engine.scenario()
    scenario["failures"] = {"inspect": {"exit": 1, "stderr": "Cannot connect to the Docker daemon"}}
    box.engine.set_scenario(scenario)
    result = box.shell()

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.engine_failed", result.stderr
    assert "Cannot connect to the Docker daemon" in fields["message"], fields
    assert fields["remedy"] == "docker info", fields
    assert box.verbs() == ["container"], box.engine.calls()


@pytest.mark.parametrize("source", ["flag", "kanban.cfg"])
def test_container_shell_attaches_to_the_container_name_container_up_resolves(
    tmp_path: pathlib.Path, source: str
) -> None:
    box = _ShellBox(tmp_path, "running", name="board-two")
    args: list[str] = []
    if source == "flag":
        args = ["--name", "board-two"]
    else:
        (box.root / "kanban.cfg").write_text("[docker]\ncontainer_name = board-two\n", encoding="utf-8")
    result = box.shell(*args)

    assert result.returncode == 0, result.stderr
    assert box.engine.calls() == [
        ["container", "inspect", "board-two"],
        ["exec", "-it", "-w", str(box.root), "board-two", "/entrypoint.sh"],
    ]
    assert "attached to running container 'board-two'" in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# container-shell.sh: --flavor, --build and --rebuild for a temporary container
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "present,flag,built",
    [(False, "--build", ["debian"]), (True, "--build", []), (True, "--rebuild", ["debian"])],
    ids=["build-absent", "build-present", "rebuild-present"],
)
def test_container_shell_new_flavor_builds_as_asked_then_runs_the_flavor_image(
    tmp_path: pathlib.Path, present: bool, flag: str, built: list[str]
) -> None:
    box = _ShellBox(tmp_path, None, images=["pgai-kanban:debian"] if present else [])
    result = box.shell("--new", "--flavor", "debian", flag)

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.built_flavors() == built, box.engine.calls()
    verbs = box.verbs()
    assert verbs.count("run") == 1 and "pull" not in verbs, box.engine.calls()
    if built:
        assert verbs.index("build") < verbs.index("run"), box.engine.calls()
    assert box.engine.calls()[-1][-1] == "pgai-kanban:debian", box.engine.calls()


def test_container_shell_missing_image_without_build_refuses_with_the_build_remedy(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, None, images=[])
    result = box.shell("--new", "--flavor", "debian")

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.image_missing", result.stderr
    assert shlex.split(fields["remedy"]) == [str(_SHELL_SH), "--new", "--flavor", "debian", "--build"], fields
    assert "docker/build.sh" not in fields["remedy"], fields
    assert box.verbs() == ["image"], box.engine.calls()

    # The remedy runs as printed: it builds debian, then starts the temporary container.
    rerun = box.run_command(["bash", "-c", fields["remedy"]])
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert box.built_flavors() == ["debian"], box.engine.calls()
    assert box.engine.calls()[-1][0] == "run" and box.engine.calls()[-1][-1] == "pgai-kanban:debian"


@pytest.mark.parametrize("flag", ["--build", "--rebuild"])
def test_container_shell_build_of_an_image_that_is_not_a_kanban_image_refuses_and_builds_nothing(
    tmp_path: pathlib.Path, flag: str
) -> None:
    box = _ShellBox(tmp_path, None, images=["some/other:image"] if flag == "--rebuild" else [])
    result = box.shell("--image-tag", "some/other:image", flag)

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.image_not_buildable", result.stderr
    assert shlex.split(fields["remedy"]) == [str(_BUILD_CMD_SH), "debian"], fields
    assert not {"run", "build", "pull", "tag"} & set(box.verbs()), box.engine.calls()


def test_container_shell_build_inside_an_agent_wake_builds_and_runs_nothing(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, None, images=[])
    box.env["PGAI_AGENT_WAKE_ACTIVE"] = "1"
    result = box.shell("--new", "--flavor", "debian", "--build")

    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert not [line for line in output.splitlines() if " built " in line], output
    assert "SKIPPED key=container_tier.operator_only" in result.stdout, output
    assert not {"run", "build"} & set(box.verbs()), box.engine.calls()


_BASE_IMAGE = "python:3.12-bookworm"


def _not_kanban(box: _ShellBox, image: str = _BASE_IMAGE) -> None:
    """Put *image* in the fake engine's store with an entrypoint that is not the kanban one."""
    scenario = box.engine.scenario()
    scenario["images"].append(image)
    scenario.setdefault("image_meta", {})[image] = {"entrypoint": ["docker-entrypoint.sh"]}
    box.engine.set_scenario(scenario)


def test_container_shell_new_refuses_an_image_that_is_not_a_kanban_image(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, None)
    _not_kanban(box)
    result = box.shell("--new", "--image-tag", _BASE_IMAGE)

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.not_kanban_image", result.stderr
    assert "is not a kanban image" in fields["message"], fields
    assert shlex.split(fields["remedy"]) == [str(_SCRIPTS / "container-up.sh"), "--flavor", "debian", "--build"]
    assert "run" not in box.verbs(), box.engine.calls()


def test_container_shell_attach_refuses_a_container_of_an_image_that_is_not_a_kanban_image(
    tmp_path: pathlib.Path,
) -> None:
    box = _ShellBox(tmp_path, None)
    _not_kanban(box)
    scenario = box.engine.scenario()
    scenario["containers"] = {_MANAGED: container(image=_BASE_IMAGE)}
    box.engine.set_scenario(scenario)
    result = box.shell()

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == "container_shell.not_kanban_image", result.stderr
    assert f"Container '{_MANAGED}' runs it" in fields["message"], fields
    down, up = (shlex.split(part) for part in fields["remedy"].split(" && "))
    assert down == [str(_SCRIPTS / "container-down.sh"), "--name", _MANAGED], fields
    assert up == [str(_SCRIPTS / "container-up.sh"), "--name", _MANAGED, "--flavor", "debian", "--build"], fields
    assert box.verbs() == ["container"], box.engine.calls()


def test_container_shell_failed_build_stops_before_the_run_naming_the_flavor(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, None, images=[])
    scenario = box.engine.scenario()
    scenario["build_failures"] = ["debian"]
    box.engine.set_scenario(scenario)
    result = box.shell("--new", "--flavor", "debian", "--build")

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract(result.stderr, "container_shell.")
    assert fields.get("error") == "container_shell.build_failed", result.stderr
    assert "flavor debian" in fields["message"], fields
    assert shlex.split(fields["remedy"]) == [str(_BUILD_CMD_SH), "debian"], fields
    assert "run" not in box.verbs(), box.engine.calls()


@pytest.mark.parametrize(
    "args", [["--flavor", "debian", "--image-tag", "custom:v9"], ["--image-tag=x:y", "--flavor=debian"]], ids=["spaced", "equals"]
)
def test_container_shell_flavor_with_image_tag_is_a_usage_error(tmp_path: pathlib.Path, args: list[str]) -> None:
    box = _ShellBox(tmp_path, "running")
    result = box.shell("--new", *args)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "give one or the other, not both" in result.stderr, result.stderr
    assert box.engine.calls() == []


def test_container_shell_help_lists_flavor_build_and_rebuild(tmp_path: pathlib.Path) -> None:
    box = _ShellBox(tmp_path, None)
    result = box.shell("--help")

    assert result.returncode == 0, result.stdout + result.stderr
    for option in ("--flavor FLAVOR", "--build", "--rebuild", "scripts/container-build.sh"):
        assert option in result.stderr, f"{option} missing from --help\n{result.stderr}"
    assert "docker/build.sh" not in result.stderr, result.stderr
    assert box.engine.calls() == []


def test_three_host_matrix_run_is_one_recorded_session_with_every_engine_call_routed(tmp_path: pathlib.Path) -> None:
    env, use_log, engine_log = _sandbox(tmp_path, status=1)
    env["PGAI_CONTAINER_TIER"] = "1"
    result = subprocess.run(
        [
            "bash",
            str(_SCRIPTS / "run-three-host-matrix.sh"),
            "--host",
            "gitless",
            "--image",
            "debian",
            "--engine",
            "docker",
        ],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    # The stub engine fails every build, so the host is not-attempted.
    assert result.returncode == 1, result.stdout + result.stderr
    assert "--- host: gitless@debian ---" in result.stdout
    assert "docker/debian/Dockerfile build failed" in result.stdout
    calls = engine_log.read_text(encoding="utf-8").splitlines()
    verbs = [call.split()[0] for call in calls]
    assert verbs[0] == "info", calls
    assert "build" in verbs and "images" in verbs and "ps" in verbs, calls
    assert any(call.startswith("build -f ") and "/docker/debian/Dockerfile" in call for call in calls), calls
    lines = use_log.read_text(encoding="utf-8").splitlines()
    assert [line.split()[1] for line in lines] == ["START", "FINISH"], lines
    assert "script=run-three-host-matrix.sh images=debian" in lines[0], lines
    assert lines[1].endswith(" exit=1"), lines


def test_three_host_matrix_suite_containers_get_a_reaping_init(tmp_path: pathlib.Path) -> None:
    """With every build succeeding, the container host's unit and
    integration runs both reach the engine, and each passes --init so the
    engine's init is the container's reaping PID 1."""
    env, _use_log, engine_log = _sandbox(tmp_path, status=0)
    env["PGAI_CONTAINER_TIER"] = "1"
    result = subprocess.run(
        [
            "bash",
            str(_SCRIPTS / "run-three-host-matrix.sh"),
            "--host",
            "gitless",
            "--image",
            "debian",
            "--engine",
            "docker",
        ],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    assert "--- host: gitless@debian ---" in result.stdout, result.stdout + result.stderr
    calls = engine_log.read_text(encoding="utf-8").splitlines()
    runs = [call for call in calls if call.split()[0] == "run"]
    assert len(runs) == 2, calls
    assert all(run.startswith("run --rm --init ") for run in runs), runs
    assert "run-unit-tests.sh" in runs[0] and "run-integration-tests.sh" in runs[1], runs


_DOWN_ENGINE_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log}"
exit 1
"""

_DOC_WITH_DOCKER_BLOCKS = """# Demo

<!-- doc-lint: docker -->
```bash
touch {marker}
```

```bash
docker compose exec web true
```
"""


def test_doc_lint_engine_probes_go_through_the_helper_and_are_not_logged_as_use(tmp_path: pathlib.Path) -> None:
    """doc-lint.sh's two engine probes (the docker-gated block's daemon
    check, and the compose-exec service check) reach the engine through
    the helper; they are read-only probes, so the docker-use log records
    nothing, and with the engine down both blocks are skipped, not run."""
    env, use_log, engine_log = _sandbox(tmp_path, status=1)
    (pathlib.Path(env["PATH"].split(os.pathsep)[0]) / "docker").write_text(
        _DOWN_ENGINE_STUB.format(log=engine_log), encoding="utf-8"
    )
    doc_root = tmp_path / "doc_root"
    doc_root.mkdir()
    marker = tmp_path / "docker-gated-block-ran"
    (doc_root / "README.md").write_text(_DOC_WITH_DOCKER_BLOCKS.format(marker=marker), encoding="utf-8")
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "harness" / "doc-lint.sh"), "--suite", "cmd", "--doc-root", str(doc_root), "--verbose"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    output = result.stdout + result.stderr
    assert not marker.exists(), "the docker-gated block ran with the engine down"
    assert "SKIP-DOCKER" in output and "SKIP-SERVICE" in output, output
    assert "pass=0 skip=2 fail=0" in output, output
    calls = engine_log.read_text(encoding="utf-8").splitlines()
    assert "info" in calls, calls
    assert "compose ps --status running web" in calls, calls
    assert not use_log.exists(), "read-only engine probes are not recorded as docker use"
