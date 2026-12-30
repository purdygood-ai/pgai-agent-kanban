"""Tests of tests/fixtures/real_command.py."""

from __future__ import annotations

import os
import pathlib
import shlex
import shutil
import sys

import pytest

from tests.fixtures.real_command import GIT_GUARD_DIR, own_git, real_command
from tests.fixtures.real_command import wake_git_guard as wake_git_guard  # the fixture

pytestmark = pytest.mark.rule("TEST-30")


def _path_without_git_wrappers() -> str:
    """The test process's PATH without the git guard's folders, where `git` is git itself."""
    return os.pathsep.join(
        entry for entry in os.environ["PATH"].split(os.pathsep) if not entry.rstrip("/").endswith("git-guard")
    )


def _stand_in(folder: pathlib.Path, calls: pathlib.Path) -> pathlib.Path:
    """A script named `git` in *folder* that records each call in *calls* and hands over to the real git."""
    real = shutil.which("git", path=_path_without_git_wrappers())
    assert real, "no git on PATH"
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "git"
    script.write_text(f'#!/bin/bash\necho "$*" >> {shlex.quote(str(calls))}\nexec {shlex.quote(real)} "$@"\n')
    script.chmod(0o755)
    return script


@pytest.mark.parametrize(
    "order",
    [("stand-in",), ("guard",), ("guard", "stand-in")],
    ids=["a-stand-in-first", "the-git-guard-first", "the-git-guard-before-a-stand-in"],
)
def test_git_is_gits_own_binary_whatever_answers_first_on_path(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, wake_git_guard: pathlib.Path, order: tuple[str, ...]
):
    real = shutil.which("git", path=_path_without_git_wrappers())
    stand_in = _stand_in(tmp_path / "shim-bin", tmp_path / "calls")
    folders = {"stand-in": str(stand_in.parent), "guard": str(wake_git_guard)}
    monkeypatch.setenv("PATH", os.pathsep.join([*(folders[name] for name in order), _path_without_git_wrappers()]))
    own_git.cache_clear()

    found = real_command("git")

    assert os.path.realpath(found) == os.path.realpath(real)
    assert os.path.realpath(found) not in {os.path.realpath(stand_in), os.path.realpath(GIT_GUARD_DIR / "git")}


def test_git_is_looked_up_once_per_process(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, wake_git_guard):
    calls = tmp_path / "calls"
    stand_in = _stand_in(tmp_path / "shim-bin", calls)
    monkeypatch.setenv("PATH", str(stand_in.parent), prepend=os.pathsep)
    own_git.cache_clear()

    first, second = real_command("git"), real_command("git")

    assert first == second
    assert calls.read_text().splitlines() == ["--exec-path"]


def test_any_other_name_is_the_path_lookup_with_no_link_followed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    linked = tmp_path / "venv-bin"
    linked.mkdir()
    (linked / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(linked), prepend=os.pathsep)

    assert real_command("python3") == str(linked / "python3")
    for name in ("sleep", "awk", "bash"):
        assert real_command(name) == shutil.which(name), name


@pytest.mark.parametrize("name", ["git", "no-such-command"])
def test_a_command_that_is_not_there_skips_the_test(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, wake_git_guard, name: str
):
    monkeypatch.setenv("PATH", str(tmp_path))
    own_git.cache_clear()

    with pytest.raises(pytest.skip.Exception, match=name):
        real_command(name)
