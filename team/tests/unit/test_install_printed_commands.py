"""
test_install_printed_commands.py
================================
Every command install.sh prints for the operator runs as printed on the
install it just made, and every document it names exists there.

WHAT IS TESTED
--------------
1. **The next steps run in order.** After a fresh install, each command line
   of the "Next steps" block is run, in order, from a shell with
   ``PGAI_AGENT_KANBAN_ROOT_PATH`` unset: each exits 0. ``$EDITOR`` lines run
   with ``EDITOR=true``. The wake lines are checked for their ``--agent=``
   form rather than run (they need a provider CLI).

2. **No step re-adds the installed schedule.** The block tells nobody to
   paste cron lines into ``crontab -e``.

3. **Every document named exists under the install root.**

4. **The existing-install refusal names a runnable upgrade.** A second
   install over the same root is refused, naming the root's own
   ``scripts/upgrade.sh`` (which exists) with ``--dev-tree`` set to this
   checkout.

SANDBOX DESIGN
--------------
install.sh runs from this checkout into a throwaway root under pytest's
temp directory, with ``HOME``, ``KANBAN_ROOT``,
``PGAI_AGENT_KANBAN_ROOT_PATH`` and ``PGAI_AGENT_KANBAN_TEMP_DIR`` pointing
into the sandbox, an explicit minimal environment (``build_scrubbed_env``)
and ``--wake-tier none`` so no crontab is installed. ``HOME`` is the
sandbox's, so ``~/my-project.md`` lands there.
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_REPO_ROOT = _TEAM_DIR.parent
_REAL_INSTALL_SH = _REPO_ROOT / "install.sh"

_TIMEOUT = 180

pytestmark = pytest.mark.skipif(
    not _REAL_INSTALL_SH.exists(),
    reason=f"Real install.sh not found at {_REAL_INSTALL_SH}; skipping.",
)


class _Install:
    """One fresh sandbox install: its root, HOME, temp root and output."""

    def __init__(self, base: pathlib.Path) -> None:
        self.root = base / "kanban_root"
        self.home = base / "home"
        self.temp = base / "pgai_temp"
        self.home.mkdir()
        self.temp.mkdir()
        self.result = self.install()
        self.output = f"{self.result.stdout}\n{self.result.stderr}"

    def install(self, *extra: str) -> subprocess.CompletedProcess:
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
            },
        )
        return subprocess.run(
            ["bash", str(_REAL_INSTALL_SH), "--wake-tier", "none", "--stamp-version", "v0.0.0-sandbox-test", *extra],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env=env,
            cwd=str(_REPO_ROOT),
            stdin=subprocess.DEVNULL,
        )

    def run_as_operator(self, command: str) -> subprocess.CompletedProcess:
        """Run *command* from a new shell with the kanban root unset."""
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp), "EDITOR": "true"},
        )
        env.pop("PGAI_AGENT_KANBAN_ROOT_PATH", None)
        return subprocess.run(
            ["bash", "-c", command],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env=env,
            cwd=str(self.home),
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture(scope="module")
def fresh_install(tmp_path_factory: pytest.TempPathFactory) -> _Install:
    install = _Install(tmp_path_factory.mktemp("printed_commands"))
    assert install.result.returncode == 0, install.output
    return install


def _next_steps(stdout: str) -> str:
    """The "Next steps" block of install.sh's output (ANSI colour removed)."""
    plain = re.sub(r"\x1b\[[0-9;]*m", "", stdout)
    assert "Next steps:" in plain, plain
    return plain.split("Next steps:", 1)[1]


def _step_commands(block: str) -> list[str]:
    """The block's command lines: indented, not a comment, trailing comment removed."""
    commands = []
    for line in block.splitlines():
        if not line.startswith("       ") or not line.strip() or line.strip().startswith("#"):
            continue
        commands.append(line.strip().split("   #", 1)[0].strip())
    return commands


def test_each_next_step_runs_as_printed_with_the_root_unset(fresh_install: _Install) -> None:
    commands = _step_commands(_next_steps(fresh_install.result.stdout))
    wakes = [c for c in commands if "/scripts/wake" in c]
    runnable = [c for c in commands if c not in wakes and not c.startswith("export ")]
    assert any("create-project.sh" in c for c in runnable), commands
    assert any("pm-agent.sh" in c and "--project my-project" in c for c in runnable), commands
    assert any("pm_status.py" in c and "--project my-project" in c for c in runnable), commands

    for command in runnable:
        result = fresh_install.run_as_operator(command)
        assert result.returncode == 0, f"{command}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"

    assert wakes, commands
    for command in wakes:
        assert "--agent=" in command, f"wake step uses the positional agent form: {command}"


def test_no_next_step_adds_cron_lines_the_install_already_scheduled(fresh_install: _Install) -> None:
    block = _next_steps(fresh_install.result.stdout)
    assert "crontab -e" not in block, block
    assert "cron-suggested.txt" not in block, block


def test_every_document_install_names_exists_under_the_root(fresh_install: _Install) -> None:
    block = _next_steps(fresh_install.result.stdout)
    named = re.findall(rf"{re.escape(str(fresh_install.root))}/\S+\.md\b", block)
    assert named, block
    for path in named:
        assert pathlib.Path(path).is_file(), f"install.sh names {path}, which the install does not hold"


def test_install_over_an_existing_root_names_the_roots_own_upgrade(fresh_install: _Install) -> None:
    again = fresh_install.install()
    output = f"{again.stdout}\n{again.stderr}"

    assert again.returncode == 1, output
    upgrade_sh = fresh_install.root / "scripts" / "upgrade.sh"
    assert upgrade_sh.is_file()
    assert f"{upgrade_sh} --dev-tree {_REPO_ROOT}" in output, output
    assert "./upgrade.sh" not in output, output
