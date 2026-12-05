"""
test_wake_entry_numeric_options.py
==================================
The provider wake entry (team/scripts/lib/wake_entry.sh) reads --sleep and
--max-tasks as base-10 digits and refuses anything else before any lock is
taken. Real ``bash scripts/wake/claude.sh`` firings against the throwaway
kanban root test_dispatch_hold_systemic_blocks.py builds:

  - --sleep=08 and --max-tasks=08 are read as 8 (a leading zero is not
    octal): the stagger runs and the project's batch is capped at 8;
  - a --max-tasks value that is not digits exits 1 with an error naming
    it, before the wake writes a log or takes a lock;
  - with PGAI_AGENT_KANBAN_ROOT_PATH unset (and KANBAN_ROOT too) the shim
    reads the root from the shell-env of the install it sits in and wakes
    there; a root the caller exported wins over a shell-env naming another;
  - with no shell-env naming a root the shim refuses dual-channel naming the
    variable, its remedy run as printed reaching the install the shim sits
    in, starts no agent, and never reads or writes a kanban under HOME.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.claude_provider_stub import call_count
from tests.unit.test_dispatch_hold_systemic_blocks import _PROJECT, _UNRELATED, _WAKE_TIMEOUT_S, _output, _Sandbox

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


def _wake(box: _Sandbox, *args: str, root: pathlib.Path | None = None) -> subprocess.CompletedProcess:
    """One real coder firing of the sandbox's own shim with *root* (default:
    the sandbox's own) exported as the kanban root."""
    extra_env = {
        "KANBAN_ROOT": str(root or box.root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root or box.root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(box.tmp_path / "scratch"),
        "PAUSE_BETWEEN_TASKS": "0",
    }
    return _run_shim(box, extra_env, *args)


def _wake_unrooted(box: _Sandbox, *args: str) -> subprocess.CompletedProcess:
    """The same firing with no kanban root variable in the environment."""
    extra_env = {"PGAI_AGENT_KANBAN_TEMP_DIR": str(box.tmp_path / "scratch"), "PAUSE_BETWEEN_TASKS": "0"}
    return _run_shim(box, extra_env, *args)


def _decoy_home_kanban(box: _Sandbox) -> pathlib.Path:
    """A kanban-shaped directory at $HOME/pgai_agent_kanban the shim must never touch."""
    decoy = box.tmp_path / "home" / "pgai_agent_kanban"
    (decoy / "locks").mkdir(parents=True)
    return decoy


def _decoy_entries(decoy: pathlib.Path) -> list[str]:
    return sorted(p.relative_to(decoy).as_posix() for p in decoy.rglob("*"))


def _run_shim(box: _Sandbox, extra_env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=box.tmp_path / "home",
        extra_path_dirs=[box.bin_dir, pathlib.Path(sys.executable).parent],
        extra_env=extra_env,
    )
    (box.tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(box.root / "scripts" / "wake" / "claude.sh"), "--agent=coder", *args],
        cwd=box.tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=_WAKE_TIMEOUT_S,
    )


def test_leading_zero_sleep_and_max_tasks_are_read_as_base_ten(tmp_path):
    box = _Sandbox(tmp_path)

    result = _wake(box, "--sleep=08", "--max-tasks=08")

    out = _output(result)
    assert result.returncode == 0, out
    assert "sleeping 8s before work (--sleep stagger)" in out, out
    assert f"project {_PROJECT}: starting (agent=coder max_tasks=8 " in out, out


@pytest.mark.parametrize("value", ["abc", "-1", "3x"])
def test_a_max_tasks_value_that_is_not_digits_is_refused_before_any_lock(tmp_path, value):
    box = _Sandbox(tmp_path)

    result = _wake(box, f"--max-tasks={value}")

    out = _output(result)
    assert result.returncode == 1, out
    assert f"ERROR: --max-tasks value must be a non-negative integer; got '{value}'" in result.stderr, out
    assert not list((box.root / "locks").iterdir()), out
    assert not (box.root / "logs" / "agents").exists() or not list((box.root / "logs" / "agents").iterdir()), out


def test_with_no_kanban_root_the_shim_refuses_naming_the_variable_and_touches_no_home_kanban(tmp_path):
    home = tmp_path / "home"
    decoy = home / "pgai_agent_kanban"
    (decoy / "locks").mkdir(parents=True)
    shim = _TEAM_DIR / "scripts" / "wake" / "claude.sh"

    result = subprocess.run(
        ["bash", str(shim), "--agent=coder"],
        cwd=tmp_path,
        env=build_scrubbed_env(home_dir=home, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch")}),
        capture_output=True,
        text=True,
        timeout=60,
    )

    out = _output(result)
    assert result.returncode == 1, out
    contract = parse_error_contract(result.stderr[result.stderr.index("error:   ") :])
    assert contract and contract["error"] == "wake_entry.kanban_root_unset", out
    assert "PGAI_AGENT_KANBAN_ROOT_PATH is unset" in contract["message"], out
    assert contract["remedy"] == f"PGAI_AGENT_KANBAN_ROOT_PATH={_TEAM_DIR} {shim} --agent=coder", out
    assert sorted(p.relative_to(decoy).as_posix() for p in decoy.rglob("*")) == ["locks"], out


def test_with_the_root_unset_the_shim_wakes_in_the_root_its_install_shell_env_names(tmp_path):
    box = _Sandbox(tmp_path)
    box.add_task(_UNRELATED, state="BACKLOG")
    decoy = _decoy_home_kanban(box)
    (box.root / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{box.root}"\n', encoding="utf-8")

    result = _wake_unrooted(box)

    out = _output(result)
    assert result.returncode == 0, out
    assert "wake_entry.kanban_root_unset" not in out, out
    assert f"project {_PROJECT}: starting (agent=coder " in out, out
    assert call_count(box.control_dir) == 1, out
    assert box.state(_UNRELATED) == "DONE", out
    assert _decoy_entries(decoy) == ["locks"], out


@pytest.mark.parametrize(
    "shell_env",
    [None, "export PATH=\"$PATH\"\n"],
    ids=["no-shell-env", "shell-env-without-the-root"],
)
def test_with_no_root_in_the_env_or_the_install_shell_env_the_shim_refuses_and_starts_nothing(tmp_path, shell_env):
    box = _Sandbox(tmp_path)
    box.add_task(_UNRELATED, state="BACKLOG")
    decoy = _decoy_home_kanban(box)
    if shell_env is not None:
        (box.root / "shell-env").write_text(shell_env, encoding="utf-8")

    result = _wake_unrooted(box)

    out = _output(result)
    assert result.returncode == 1, out
    contract = parse_error_contract(result.stderr[result.stderr.index("error:   ") :])
    assert contract and contract["error"] == "wake_entry.kanban_root_unset", out
    assert "PGAI_AGENT_KANBAN_ROOT_PATH is unset" in contract["message"], out
    assert f"{box.root}/shell-env does not export it" in contract["message"], out
    shim = box.root / "scripts" / "wake" / "claude.sh"
    assert contract["remedy"] == f"PGAI_AGENT_KANBAN_ROOT_PATH={box.root} {shim} --agent=coder", out
    assert call_count(box.control_dir) == 0, out
    assert box.state(_UNRELATED) == "BACKLOG", out
    assert not list((box.root / "locks").iterdir()), out
    assert _decoy_entries(decoy) == ["locks"], out


def test_a_root_the_caller_exported_wins_over_a_shell_env_naming_another(tmp_path):
    box = _Sandbox(tmp_path)
    box.add_task(_UNRELATED, state="BACKLOG")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "locks").mkdir(parents=True)
    (box.root / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{elsewhere}"\n', encoding="utf-8")

    result = _wake(box)

    out = _output(result)
    assert result.returncode == 0, out
    assert call_count(box.control_dir) == 1, out
    assert box.state(_UNRELATED) == "DONE", out
    assert sorted(p.relative_to(elsewhere).as_posix() for p in elsewhere.rglob("*")) == ["locks"], out
