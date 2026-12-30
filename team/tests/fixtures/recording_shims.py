"""
recording_shims.py
==================
Stand-ins for commands a script under test calls: each records its
arguments and answers as the test says.

    def test_the_runner_asks_git_once(recording_shims, tmp_path):
        git = recording_shims.add("git", stdout="abc123\\n")
        env = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[recording_shims.bin_dir])
        run_bash(tmp_path, "bash scripts/x.sh", base_env=env)
        assert git.calls == [["rev-parse", "HEAD"]]

``add`` puts a shim on PATH, or with ``at=`` at a path of the test's own
tree, in place of a bash callee. ``recording_shims.calls`` holds the calls
of every shim in the order they came. A shim body that hands over to the
real command takes it from ``real_command.real_command``, never from a bare
PATH lookup. Commands with a richer stand-in of
their own keep it: git_network_stub.py, claude_provider_stub.py,
codex_provider_stub.py, fake_container_engine.py; crontab is stubbed for
every test by tests/conftest.py.
"""

from __future__ import annotations

import dataclasses
import pathlib
import shlex

import pytest

from tests.fixtures.real_command import real_command

# One record per call: name, argument count, arguments, each ended by a NUL,
# written by one bash builtin so the shim needs nothing on PATH.
_SHIM = """\
#!/bin/bash
printf '%s\\0' {name} "$#" "$@" >> {log}
{body}
"""


@dataclasses.dataclass(frozen=True)
class Shim:
    """One installed shim."""

    name: str
    path: pathlib.Path
    _owner: RecordingShims

    @property
    def calls(self) -> list[list[str]]:
        """The arguments of each call so far, without the command itself."""
        return [args for name, args in self._owner.calls if name == self.name]


class RecordingShims:
    """The shims of one test: their PATH directory and their shared call log."""

    def __init__(self, bin_dir: pathlib.Path) -> None:
        self.bin_dir = bin_dir
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self._log = bin_dir / ".calls"
        self._log.touch()

    @property
    def calls(self) -> list[tuple[str, list[str]]]:
        """Every call so far, oldest first, as (shim name, arguments)."""
        fields = self._log.read_text(encoding="utf-8").split("\0")[:-1]
        found = []
        while fields:
            name, count = fields[0], int(fields[1])
            found.append((name, fields[2 : 2 + count]))
            fields = fields[2 + count :]
        return found

    def add(
        self,
        name: str,
        *,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
        body: str | None = None,
        passthrough: bool = False,
        at: pathlib.Path | None = None,
    ) -> Shim:
        """Install a shim called *name*; adding the name again replaces its answer.

        By default it prints *stdout* and *stderr* as given and exits
        *exit_code*. *body* is bash run instead, with the call's arguments in
        ``"$@"``. *passthrough* runs the real command of that name after
        recording, as ``real_command`` finds it: for ``git`` that is git's
        own binary, so a git guard first on PATH is never handed the call
        back. *at* is the file to write it to in place of
        ``bin_dir/<name>``.
        """
        if passthrough:
            body = f'exec {shlex.quote(real_command(name))} "$@"'
        elif body is None:
            body = f"printf '%s' {shlex.quote(stdout)}\nprintf '%s' {shlex.quote(stderr)} >&2\nexit {int(exit_code)}"
        path = at or self.bin_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)  # never write through a link into the real tree
        text = _SHIM.format(name=shlex.quote(name), log=shlex.quote(str(self._log)), body=body)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return Shim(name, path, self)


@pytest.fixture
def recording_shims(tmp_path: pathlib.Path) -> RecordingShims:
    """Pytest fixture: an empty set of recording shims, its PATH directory under ``tmp_path``."""
    return RecordingShims(tmp_path / "shim-bin")
