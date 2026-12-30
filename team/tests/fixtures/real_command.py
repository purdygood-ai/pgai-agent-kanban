"""
real_command.py
===============
The real command a stand-in hands over to.

A stand-in for a command -- a recording shim that passes through, a wrapped
step, the network stub -- ends by running the real command. A bare PATH
lookup is the wrong way to find it for git: an agent wake puts its
git-boundary guard first on PATH, the lookup returns the guard, and the
guard, which looks git up on PATH again, finds the stand-in. The two then
hand over to each other forever.

``real_command("git")`` is git's own binary, ``<git --exec-path>/git``:
whatever wrapper answers ``git`` first on PATH (the guard, or a stand-in
that hands over), git itself prints the folder its own programs live in.
It is looked up once per test process. Every other name is the plain PATH
lookup, as ``shutil.which`` gives it; no link is followed, so ``python3``
stays the virtual environment's own path, whose target has no pytest.

    from tests.fixtures.real_command import real_command

    real = shlex.quote(real_command("git"))
    recording_shims.add("git", body=f'[[ " $* " == *" tag "* ]] && exit 1\\nexec {real} "$@"')

A command that is not there skips the calling test with a narrated reason,
as ``binary_guard.require_binary`` does.

The ``wake_git_guard`` fixture gives a test the PATH an agent wake gives it:
the tree's git guard first and ``GIT_GUARD_REAL_GIT`` unset, with git looked
up again under it. Import it by name:
``from tests.fixtures.real_command import wake_git_guard as wake_git_guard``.
"""

from __future__ import annotations

import functools
import os
import pathlib
import shutil
import subprocess
from collections.abc import Iterator

import pytest

from tests.fixtures.binary_guard import narrate_binary_skip

# The folder of the git guard an agent wake puts first on PATH, in this tree.
GIT_GUARD_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "wake" / "git-guard"

# Seconds the one `git --exec-path` call may take; it starts no other process.
_EXEC_PATH_TIMEOUT = 30


@functools.cache
def own_git() -> str | None:
    """git's own binary, from ``git --exec-path`` run once per process; None when no git answers.

    ``own_git.cache_clear()`` makes the next call ask again.
    """
    try:
        answer = subprocess.run(
            ["git", "--exec-path"],
            capture_output=True,
            text=True,
            timeout=_EXEC_PATH_TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    folder = answer.stdout.strip()
    candidate = os.path.join(folder, "git")
    if answer.returncode != 0 or not folder or not os.access(candidate, os.X_OK):
        return None
    return candidate


def real_command(name: str) -> str:
    """The real command *name* for a stand-in to hand over to; skips the test, narrated, when it is absent.

    ``git`` is git's own binary (``own_git``), past every wrapper on PATH; any other name is the PATH lookup.
    """
    found = own_git() if name == "git" else shutil.which(name)
    if not found:
        narrate_binary_skip(name, "real-command")
    return found


@pytest.fixture
def wake_git_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    """Pytest fixture: the test's PATH starts with the tree's git guard and ``GIT_GUARD_REAL_GIT`` is unset.

    git is looked up again under that PATH, and once more after the test. Yields the guard's folder.
    """
    monkeypatch.setenv("PATH", str(GIT_GUARD_DIR), prepend=os.pathsep)
    monkeypatch.delenv("GIT_GUARD_REAL_GIT", raising=False)
    own_git.cache_clear()
    try:
        yield GIT_GUARD_DIR
    finally:
        own_git.cache_clear()
