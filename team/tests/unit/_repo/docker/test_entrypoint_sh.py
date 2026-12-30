"""Tests of docker/entrypoint.sh: a kanban root the container's user cannot use starts no shell."""

from __future__ import annotations

import os
import pathlib
import shlex
from collections.abc import Callable, Iterator

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_ENTRYPOINT = pathlib.Path(__file__).resolve().parents[5] / "docker" / "entrypoint.sh"

ACCESS_DENIED = "entrypoint.kanban_root_access_denied"
READ_ONLY = "entrypoint.kanban_root_read_only"
SHELL_STARTED = "the container shell ran"

needs_an_ordinary_user = pytest.mark.skipif(os.geteuid() == 0, reason="no folder mode closes a folder to root")


@pytest.fixture
def install(tmp_path: pathlib.Path) -> Iterator[pathlib.Path]:
    """An installed kanban root, open to this user; a test may close it."""
    root = tmp_path / "kanban"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "pseudocron.py").touch()
    yield root
    root.chmod(0o755)


@pytest.fixture
def start(tmp_path: pathlib.Path, install: pathlib.Path, recording_shims: RecordingShims) -> Callable[..., BashResult]:
    """Start the entrypoint on the install; a shell it starts prints SHELL_STARTED."""
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(install)},
    )

    def run() -> BashResult:
        return run_bash(
            tmp_path, f"bash {shlex.quote(str(_ENTRYPOINT))}", base_env=env, stdin=f"echo '{SHELL_STARTED}'\n"
        )

    return run


@pytest.fixture
def owned_by(install: pathlib.Path, recording_shims: RecordingShims) -> Callable[..., None]:
    """Make the install another account's: closed to this user, and `stat` names that owner and group."""

    def give_to(account: int, group: int | None = None) -> None:
        install.chmod(0o000)
        _stat_says(recording_shims, account, group)

    return give_to


def _stat_says(shims: RecordingShims, owner: int, group: int | None = None) -> None:
    """Put a `stat` on PATH for which the root is *owner*'s, of *group* (the owner's id when not given),
    and open to its owner alone for writing."""
    group = owner if group is None else group
    shims.add("stat", body=f'f="$2"; f="${{f//%u/{owner}}}"; f="${{f//%g/{group}}}"; echo "${{f//%A/drwxr-x---}}"')


def _refusal(result: BashResult) -> dict[str, str]:
    """The three parts of the refusal, once it is one: a failing exit and no shell."""
    assert result.returncode == 1, result.stderr
    assert SHELL_STARTED not in result.stdout
    block = parse_error_contract(result.stderr)
    assert block is not None, result.stderr
    assert block["message"] and block["remedy"]
    return block


@pytest.mark.rule("PROJ-17")
def test_a_root_the_user_can_read_and_write_starts_the_shell(start: Callable[..., BashResult]) -> None:
    result = start()
    assert result.returncode == 0, result.stderr
    assert SHELL_STARTED in result.stdout


@needs_an_ordinary_user
@pytest.mark.rule("PROJ-17")
@pytest.mark.parametrize("mode", [pytest.param(0o300, id="unreadable"), pytest.param(0o500, id="unwritable")])
def test_a_root_whose_mode_closes_it_is_refused_as_access_denied(
    start: Callable[..., BashResult], install: pathlib.Path, mode: int
) -> None:
    install.chmod(mode)
    refusal = _refusal(start())
    assert refusal["error"] == ACCESS_DENIED
    assert str(install) in refusal["message"]


@needs_an_ordinary_user
@pytest.mark.rule("PROJ-17")
def test_a_read_only_mount_is_named_as_that_and_not_blamed_on_the_mode(
    start: Callable[..., BashResult], install: pathlib.Path, recording_shims: RecordingShims
) -> None:
    """What a read-only mount looks like from inside: the owner's mode bits allow a write that is refused."""
    install.chmod(0o500)
    _stat_says(recording_shims, os.getuid())
    refusal = _refusal(start())
    assert refusal["error"] == READ_ONLY
    assert str(install) in refusal["message"]
    assert "read-only" in refusal["message"]
    assert "chmod" not in refusal["message"] + refusal["remedy"]


@needs_an_ordinary_user
@pytest.mark.rule("PROJ-17")
def test_a_root_of_host_user_1001_is_refused_with_a_build_for_that_user_id(
    start: Callable[..., BashResult], owned_by: Callable[[int], None]
) -> None:
    owned_by(1001)
    refusal = _refusal(start())
    assert refusal["error"] == ACCESS_DENIED
    assert f"uid {os.getuid()}" in refusal["message"]
    assert "uid 1001" in refusal["message"]
    assert "docker/build.sh" in refusal["remedy"]
    assert "--uid 1001" in refusal["remedy"]


@needs_an_ordinary_user
@pytest.mark.rule("PROJ-17")
@pytest.mark.parametrize(
    ("owner", "group", "build"),
    [
        pytest.param(1001, None, "--uid 1001 --gid 1001", id="owners-own-group"),
        pytest.param(1002, 2000, "--uid 1002 --gid 2000", id="another-group"),
        pytest.param(1002, 0, "--uid 1002", id="group-0-left-out"),
    ],
)
def test_a_root_of_another_host_user_is_refused_with_the_builds_group_id_option(
    start: Callable[..., BashResult],
    install: pathlib.Path,
    owned_by: Callable[..., None],
    owner: int,
    group: int | None,
    build: str,
) -> None:
    owned_by(owner, group)
    refusal = _refusal(start())
    assert refusal["error"] == ACCESS_DENIED
    assert refusal["remedy"].startswith(f"docker/build.sh debian {build} && "), refusal["remedy"]
    assert refusal["remedy"].endswith(f"--kanban-root {shlex.quote(str(install))} --image-tag pgai-kanban:latest")
    built_for = f"for uid {owner} with" if group == 0 else f"for uid {owner} and gid {owner if group is None else group}"
    assert built_for in refusal["message"], refusal["message"]
    assert "podman" in refusal["message"]


@needs_an_ordinary_user
@pytest.mark.rule("PROJ-17")
def test_a_root_of_the_host_account_root_is_refused_without_a_build_for_user_id_0(
    start: Callable[..., BashResult], owned_by: Callable[[int], None]
) -> None:
    owned_by(0)
    refusal = _refusal(start())
    assert refusal["error"] == ACCESS_DENIED
    assert "uid 0" in refusal["message"]
    assert "--uid" not in refusal["remedy"]
    assert "install.sh" in refusal["remedy"]
