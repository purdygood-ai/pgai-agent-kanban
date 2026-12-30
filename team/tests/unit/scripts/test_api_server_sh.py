"""Tests of scripts/api-server.sh: whose server it signals, and which port and host it takes."""

from __future__ import annotations

import os
import pathlib
import socket
import subprocess
import sys
from collections.abc import Callable

import pytest

from tests.fixtures.api_server import _find_free_port as free_port
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "api-server.sh"
#: What start puts on the command line of every server, whichever install it is of.
API_MODULE = "pgai_agent_kanban.api.main"
#: A listener that prints its port and ends by itself, with status 0, when its input is closed.
_LISTENER = (
    "import socket, sys; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
    "print(s.getsockname()[1], flush=True); sys.stdin.read()"
)


class Install:
    """One kanban root, and api-server.sh run for it."""

    def __init__(self, parent: pathlib.Path, name: str, holder: ProcessHolder) -> None:
        self.root = parent / name
        self.root.mkdir()
        self.pidfile = self.root / "run" / "api" / "api-server.pid"
        self.log = parent / f"{name}-temp" / "api" / "api-server.log"
        self._home = parent
        self._holder = holder

    def configure(self, text: str) -> None:
        (self.root / "kanban.cfg").write_text(text, encoding="utf-8")

    def track(self, pid: int) -> None:
        """Name *pid* in this install's pidfile."""
        self.pidfile.parent.mkdir(parents=True)
        self.pidfile.write_text(f"{pid}\n", encoding="utf-8")

    def _env(self, shims: RecordingShims | None, variables: dict[str, str]) -> dict[str, str]:
        return build_scrubbed_env(
            home_dir=self._home,
            extra_path_dirs=[shims.bin_dir] if shims else [],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.log.parents[1]),
                **variables,
            },
        )

    def run(self, subcommand: str, *, shims: RecordingShims | None = None, **variables: str) -> BashResult:
        return run_bash(
            self._home,
            f"bash scripts/api-server.sh {subcommand}",
            base_env=self._env(shims, variables),
        )

    def start(self, *, shims: RecordingShims | None = None) -> int:
        """Run ``start`` and return its exit status; the server it leaves running is gone after the test."""
        script = self._holder.start(
            ["bash", str(SCRIPT), "start"],
            env=self._env(shims, {}),
            cwd=self._home,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return script.wait(timeout=20)


@pytest.fixture
def install(tmp_path: pathlib.Path, process_holder: ProcessHolder) -> Callable[[str], Install]:
    """A function that makes the install of a name."""
    return lambda name: Install(tmp_path, name, process_holder)


def listener(process_holder: ProcessHolder, *command_line: str) -> tuple[subprocess.Popen, str]:
    """A process that listens on a port of its own, with *command_line* on its command line; and that port."""
    held = process_holder.start(
        [sys.executable, "-c", _LISTENER, *command_line],
        stdout=subprocess.PIPE,
        text=True,
    )
    return held, held.stdout.readline().strip()


def ended_by_itself(held: subprocess.Popen) -> bool:
    """Whether *held* was never signaled: it still reads its input to the end and exits 0."""
    held.stdin.close()
    return held.wait(timeout=5) == 0


def is_listening(port: int) -> bool:
    with socket.socket() as client:
        return client.connect_ex(("127.0.0.1", port)) == 0


def error_key(result: BashResult) -> str:
    """The key of the refusal on standard error, which also has its message and its remedy."""
    fields = dict(line.split(":", 1) for line in result.stderr.splitlines() if ":" in line)
    assert fields.get("message", "").strip() and fields.get("remedy", "").strip(), result.stderr
    return fields["error"].strip()


# -- whose server stop signals ------------------------------------------------


@pytest.mark.rule("API-11")
@pytest.mark.parametrize(
    ("command_line", "tracked", "key"),
    [
        (
            [API_MODULE, "--kanban-root", "/srv/other-install"],
            False,
            "api-server.stop.other_install_server",
        ),
        (
            [API_MODULE, "--kanban-root", "/srv/other-install"],
            True,
            "api-server.stop.other_install_server",
        ),
        ([API_MODULE], False, "api-server.stop.other_install_server"),
        (["some-other-service"], False, "api-server.stop.target_not_api_server"),
    ],
    ids=[
        "another-install",
        "another-install-under-a-reused-pid",
        "no-root-named",
        "not-the-api-server",
    ],
)
def test_stop_leaves_a_process_that_is_not_its_own_server_running(
    command_line: list[str],
    tracked: bool,
    key: str,
    install: Callable[[str], Install],
    process_holder: ProcessHolder,
) -> None:
    ours = install("ours")
    held, port = listener(process_holder, *command_line)
    if tracked:
        ours.track(held.pid)

    result = ours.run("stop", PGAI_API_PORT=port)

    assert result.returncode == 1
    assert error_key(result) == key
    assert ended_by_itself(held)


@pytest.mark.rule("API-11")
def test_of_two_installs_on_one_port_only_the_one_that_started_the_server_stops_it(
    install: Callable[[str], Install],
) -> None:
    port = free_port()
    ours, theirs = install("ours"), install("theirs")
    for one in (ours, theirs):
        one.configure(f"[api]\nport = {port}\n")
    assert ours.start() == 0
    wait_until(lambda: is_listening(port), limit=8, what="the started server listening")

    refused = theirs.run("stop")

    assert (refused.returncode, error_key(refused)) == (
        1,
        "api-server.stop.other_install_server",
    )
    assert is_listening(port)
    ours.pidfile.unlink()  # the server's own command line still says whose it is
    assert ours.run("stop").returncode == 0
    assert not is_listening(port)


# -- the port and the host ----------------------------------------------------


@pytest.mark.rule("API-11")
@pytest.mark.parametrize(
    ("cfg", "variables"),
    [("[api]\nport = eighty\n", {}), ("", {"PGAI_API_PORT": "eighty"})],
    ids=["in-kanban-cfg", "in-the-environment"],
)
def test_a_port_that_is_not_an_integer_is_named_once_and_the_default_is_used(
    cfg: str,
    variables: dict[str, str],
    install: Callable[[str], Install],
    recording_shims: RecordingShims,
) -> None:
    ours = install("ours")
    ours.configure(cfg)
    probes = [recording_shims.add("ss"), recording_shims.add("lsof")]

    result = ours.run("status", shims=recording_shims, **variables)

    assert (result.returncode, result.stdout.strip()) == (1, "not running")
    assert len([line for line in result.stderr.splitlines() if "eighty" in line]) == 1
    asked = [" ".join(call) for probe in probes for call in probe.calls]
    assert asked
    assert [call for call in asked if ":8300" not in call] == []


@pytest.mark.rule("API-11")
def test_a_server_whose_host_is_not_loopback_never_listens(
    install: Callable[[str], Install],
) -> None:
    port = free_port()
    ours = install("ours")
    ours.configure(f"[api]\nhost = 0.0.0.0\nport = {port}\n")

    ours.start()

    wait_until(
        lambda: "0.0.0.0" in ours.log.read_text(encoding="utf-8"),
        limit=8,
        what="the refusal in the log",
    )
    assert not is_listening(port)
    wait_until(
        lambda: ours.run("status").stdout.strip() == "not running",
        what="the refused server gone",
    )


@pytest.mark.rule("API-11")
def test_start_reports_a_refused_host_however_long_the_server_takes_to_refuse_it(
    install: Callable[[str], Install],
    recording_shims: RecordingShims,
    tmp_path: pathlib.Path,
) -> None:
    ours = install("ours")
    ours.configure(f"[api]\nhost = 0.0.0.0\nport = {free_port()}\n")
    # The server begins to run only once the script has waited for it a first time (5 s at most):
    # the end of the script's own pause puts a line in a pipe, and the server starts by reading it.
    waited = tmp_path / "waited"
    os.mkfifo(waited)
    recording_shims.add("sleep", body=f'/usr/bin/sleep "$@"; echo > "{waited}"')
    recording_shims.add(
        "python3",
        body=f"""if [[ " $* " == *" {API_MODULE} "* ]]; then read -r -t 5 _ < "{waited}"; fi
exec "{sys.executable}" "$@\"""",
    )

    # Held open here, so neither side waits for the other to open it.
    pipe = os.open(waited, os.O_RDWR)
    try:
        status = ours.start(shims=recording_shims)
    finally:
        os.close(pipe)

    assert status == 1
    assert not ours.pidfile.exists()


@pytest.mark.rule("API-11")
def test_start_reports_a_server_that_ends_after_its_first_wait_as_failed_and_names_the_log(
    install: Callable[[str], Install],
    recording_shims: RecordingShims,
    tmp_path: pathlib.Path,
) -> None:
    ours = install("ours")
    ours.configure(f"[api]\nport = {free_port()}\n")
    # As above, the server begins only once the script has waited a first time; it then ends on an import.
    waited = tmp_path / "waited"
    os.mkfifo(waited)
    recording_shims.add("sleep", body=f'/usr/bin/sleep "$@"; echo > "{waited}"')
    recording_shims.add(
        "python3",
        body=f"""if [[ " $* " == *" {API_MODULE} "* ]]; then
    read -r -t 5 _ < "{waited}"
    exec "{sys.executable}" -c "import a_module_that_is_not_installed"
fi
exec "{sys.executable}" "$@\"""",
    )

    pipe = os.open(waited, os.O_RDWR)
    try:
        result = ours.run("start", shims=recording_shims)
    finally:
        os.close(pipe)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "failed to start" in result.stderr
    assert str(ours.log) in result.stderr
    assert "started (pid" not in result.stdout
    assert not ours.pidfile.exists()


# -- a port that cannot be resolved ------------------------------------------


@pytest.mark.rule("API-11")
@pytest.mark.parametrize("subcommand", ["start", "stop", "status"])
def test_with_a_port_that_cannot_be_resolved_nothing_is_probed_or_signaled(
    subcommand: str,
    install: Callable[[str], Install],
    process_holder: ProcessHolder,
    recording_shims: RecordingShims,
) -> None:
    ours = install("ours")
    held, _ = listener(process_holder, API_MODULE, "--kanban-root", str(ours.root))
    ours.track(held.pid)
    for probe in ("ss", "lsof", "ps"):
        recording_shims.add(probe)
    # A python3 whose configuration loader fails, as an unusable package would; a stand-in, not one of the probes.
    stand_in = recording_shims.bin_dir / "python3"
    stand_in.write_text(
        f"""#!/bin/bash
if [[ " $* " == *" pgai_agent_kanban.api.config "* ]]; then echo "the configuration could not be loaded" >&2; exit 1; fi
exec {sys.executable} "$@"
""",
        encoding="utf-8",
    )
    stand_in.chmod(0o755)

    result = ours.run(subcommand, shims=recording_shims)

    assert (result.returncode, error_key(result)) == (1, "api-server.port.unresolved")
    assert recording_shims.calls == []
    assert ended_by_itself(held)


@pytest.mark.rule("API-11")
@pytest.mark.parametrize(
    "cfg",
    [
        "[api]\nport = {port}\n[api]\nport = {port}\n",
        "[api]\nport = {port}\nport = {port}\n",
    ],
    ids=["section-twice", "key-twice"],
)
def test_a_section_or_key_written_twice_fails_no_subcommand(cfg: str, install: Callable[[str], Install]) -> None:
    port = free_port()
    ours = install("ours")
    ours.configure(cfg.format(port=port))

    assert ours.start() == 0
    wait_until(lambda: is_listening(port), limit=8, what="the started server listening")
    assert ours.run("status").returncode == 0
    assert ours.run("stop").returncode == 0
    assert not is_listening(port)
