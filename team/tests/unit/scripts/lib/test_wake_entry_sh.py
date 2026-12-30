"""Tests of ``scripts/lib/wake_entry.sh``: what a wake script does before it has a kanban root to work in."""

from __future__ import annotations

import pathlib
import shlex
import shutil

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_SCRIPTS = pathlib.Path(__file__).resolve().parents[4] / "scripts"


def _make_root(root: pathlib.Path) -> pathlib.Path:
    """A folder that would do as a kanban root, and whose shell-env says it is one."""
    root.mkdir()
    (root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")
    (root / "shell-env").write_text(f"export PGAI_AGENT_KANBAN_ROOT_PATH={shlex.quote(str(root))}\n", encoding="utf-8")
    return root


def _files(*roots: pathlib.Path) -> dict[str, bytes | None]:
    """Every path under *roots*, with the bytes of each file."""
    return {str(path): path.read_bytes() if path.is_file() else None for root in roots for path in root.rglob("*")}


@pytest.mark.rule("CFG-07")
@pytest.mark.parametrize(
    ("provider", "shell_env"),
    [
        ("claude", None),
        ("codex", None),
        ("claude", "export UNRELATED=1\n"),
        ("claude", "if then\nexport PGAI_AGENT_KANBAN_ROOT_PATH=/never/reached\n"),
    ],
    ids=["claude", "codex", "shell-env exports no root", "shell-env has a syntax error"],
)
def test_a_wake_script_with_no_root_refuses_by_the_shell_env_it_tried_and_starts_nothing(
    tmp_path, recording_shims, provider, shell_env
):
    install = tmp_path / "install"
    (install / "scripts/wake").mkdir(parents=True)
    # A copy, as an install holds: a wake script started through a link finds the tree the link points into.
    script = install / f"scripts/wake/{provider}.sh"
    shutil.copy2(_SCRIPTS / "wake" / script.name, script)
    (install / "scripts/lib").symlink_to(_SCRIPTS / "lib")
    if shell_env is not None:
        (install / "shell-env").write_text(shell_env, encoding="utf-8")
    # Two roots to guess at: the usual place under HOME, and the working directory.
    home = tmp_path / "home"
    home.mkdir()
    guesses = [_make_root(home / "pgai_agent_kanban"), _make_root(tmp_path / "here")]
    before = _files(*guesses)
    # What a lock, a queue read, a wait or an agent would start.
    for command in ("flock", "python3", "git", "sleep", "timeout", "claude", "codex"):
        recording_shims.add(command)

    result = run_bash(
        tmp_path,
        f"bash {shlex.quote(str(script))} --agent=coder",
        base_env=build_scrubbed_env(home_dir=home, extra_path_dirs=[recording_shims.bin_dir]),
        cwd=guesses[1],
    )

    assert result.returncode == 1
    refusal = parse_error_contract(result.stderr)
    assert refusal and all(refusal.values()), result.stderr
    assert refusal["error"] == "wake_entry.kanban_root_unset"
    assert str(install / "shell-env") in refusal["message"]
    assert recording_shims.calls == []
    assert _files(*guesses) == before


@pytest.mark.rule("CFG-07")
def test_the_refusal_prints_no_value_from_a_broken_shell_env(tmp_path):
    install = tmp_path / "install"
    (install / "scripts/wake").mkdir(parents=True)
    script = install / "scripts/wake/claude.sh"
    shutil.copy2(_SCRIPTS / "wake/claude.sh", script)
    (install / "scripts/lib").symlink_to(_SCRIPTS / "lib")
    (install / "shell-env").write_text("echo API_TOKEN=token-one\nexport API_TOKEN=token-two)\n", encoding="utf-8")

    result = run_bash(
        tmp_path, f"bash {shlex.quote(str(script))} --agent=coder", base_env=build_scrubbed_env(home_dir=tmp_path)
    )

    assert result.returncode == 1
    assert parse_error_contract(result.stderr)["error"] == "wake_entry.kanban_root_unset"
    assert "token-" not in result.stdout + result.stderr
