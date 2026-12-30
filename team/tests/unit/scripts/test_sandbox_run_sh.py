"""Tests of ``scripts/sandbox-run.sh``: making a sandbox root and running a command in it."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from pgai_agent_kanban.lib.sandbox_env import LIVE_NAMES
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SCRIPT = "scripts/sandbox-run.sh"
MARKER = ".pgai-sandbox-root"

# Names the caller has that a sandboxed command must see unchanged.
KEPT = {
    "PGAI_AGENT_ROLE": "coder",
    "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE": "/elsewhere/logs/git-boundary-guard.jsonl",
    "CLAUDE_CONFIG_DIR": "/elsewhere/claude",
    "PGAI_PROJECT_NAME": "demo",
}


def _caller_env(tmp_path: Path, *, extra_path_dirs: tuple[Path, ...] = ()) -> dict[str, str]:
    """A caller that names its own temp root, exports every live name outside it, and has the kept names."""
    outside = tmp_path / "live"
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=extra_path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "KANBAN_ROOT": str(outside),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(outside),
            **{name: str(outside / name) for name in LIVE_NAMES},
            **KEPT,
        },
    )


def _sandbox_run(tmp_path: Path, env: dict[str, str], *args: str) -> BashResult:
    return run_bash(tmp_path, shlex.join(["bash", SCRIPT, *args]), base_env=env)


def _new_sandbox(tmp_path: Path, env: dict[str, str]) -> Path:
    made = _sandbox_run(tmp_path, env, "--new")
    assert made.returncode == 0, made.stderr
    return Path(made.stdout.strip())


def _env_of(result: BashResult) -> dict[str, str]:
    """The environment ``env -0`` printed."""
    return dict(entry.split("=", 1) for entry in result.stdout.split("\0") if entry)


def _error_fields(stderr: str) -> dict[str, str]:
    """The error, message and remedy fields of a three-part error in *stderr*."""
    fields = {}
    for line in stderr.splitlines():
        name, _, value = line.partition(":")
        if name in ("error", "message", "remedy"):
            fields[name] = value.strip()
    return fields


@pytest.mark.rule("TEST-33")
@pytest.mark.parametrize("slug", [[], ["--slug", "probe"]], ids=["default slug", "named slug"])
def test_new_prints_only_the_path_of_a_sandbox_root_under_the_temp_root(tmp_path, slug):
    env = _caller_env(tmp_path)

    made = _sandbox_run(tmp_path, env, "--new", *slug)

    assert made.returncode == 0, made.stderr
    lines = made.stdout.splitlines()
    assert len(lines) == 1
    root = Path(lines[0])
    assert root.is_relative_to(tmp_path / "temp")
    assert (root / "tmp").is_dir()
    assert (root / MARKER).is_file()


@pytest.mark.rule("TEST-33")
def test_help_prints_the_options_and_makes_nothing(tmp_path):
    env = _caller_env(tmp_path)

    shown = _sandbox_run(tmp_path, env, "--help")

    assert shown.returncode == 0, shown.stderr
    assert all(option in shown.stdout for option in ("--new", "--slug", "--root", "--home"))
    assert not (tmp_path / "temp").exists()


@pytest.mark.rule("TEST-33")
@pytest.mark.parametrize("home", [False, True], ids=["caller's home", "own home"])
def test_a_command_in_the_sandbox_sees_no_live_name_and_every_other_name_as_the_caller_had_it(tmp_path, home):
    env = _caller_env(tmp_path)
    root = _new_sandbox(tmp_path, env)

    ran = _sandbox_run(tmp_path, env, "--root", str(root), *(["--home"] if home else []), "--", "env", "-0")

    assert ran.returncode == 0, ran.stderr
    seen = _env_of(ran)
    assert [name for name in LIVE_NAMES if name in seen] == []
    assert (seen["KANBAN_ROOT"], seen["PGAI_AGENT_KANBAN_ROOT_PATH"]) == (str(root), str(root))
    assert seen["PGAI_AGENT_KANBAN_TEMP_DIR"] == str(root / "tmp")
    assert seen["PATH"] == env["PATH"]
    for name in ("PGAI_AGENT_ROLE", "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE"):
        assert seen[name] == env[name]
    if home:
        assert seen["HOME"] == str(root / "home") and (root / "home").is_dir()
        assert "CLAUDE_CONFIG_DIR" not in seen and "PGAI_PROJECT_NAME" not in seen
    else:
        assert {name: seen.get(name) for name in ("HOME", "CLAUDE_CONFIG_DIR", "PGAI_PROJECT_NAME")} == {
            name: env[name] for name in ("HOME", "CLAUDE_CONFIG_DIR", "PGAI_PROJECT_NAME")
        }


@pytest.mark.rule("TEST-33")
def test_the_exit_status_is_the_commands(tmp_path):
    env = _caller_env(tmp_path)
    root = _new_sandbox(tmp_path, env)

    ran = _sandbox_run(tmp_path, env, "--root", str(root), "--", "sh", "-c", "exit 7")

    assert ran.returncode == 7


@pytest.mark.rule("TEST-33")
def test_a_folder_with_no_marker_file_is_refused_and_the_command_is_not_started(tmp_path):
    env = _caller_env(tmp_path)
    folder = tmp_path / "not-a-sandbox"
    folder.mkdir()
    started = tmp_path / "started"

    ran = _sandbox_run(tmp_path, env, "--root", str(folder), "--", "touch", str(started))

    assert ran.returncode != 0
    fields = _error_fields(ran.stderr)
    assert fields["error"] == "sandbox_run.not_a_sandbox"
    assert fields["message"] and fields["remedy"]
    assert not started.exists()


@pytest.mark.rule("TEST-33")
def test_an_unreadable_command_line_is_refused_and_nothing_is_made(tmp_path):
    env = _caller_env(tmp_path)

    ran = _sandbox_run(tmp_path, env, "--new", "--root", str(tmp_path))

    assert ran.returncode == 2
    assert _error_fields(ran.stderr)["error"] == "sandbox_run.usage"
    assert not (tmp_path / "temp").exists()


@pytest.mark.rule("TEST-33")
def test_a_crontab_call_in_the_sandbox_is_recorded_under_the_root_and_starts_no_crontab_program(tmp_path):
    real = RecordingShims(tmp_path / "real-bin")
    real_crontab = real.add("crontab")
    env = _caller_env(tmp_path, extra_path_dirs=(real.bin_dir,))
    root = _new_sandbox(tmp_path, env)
    probe = 'printf "1 2 3 4 5 job\\n" | "$PGAI_CRONTAB_CMD" - && "$PGAI_CRONTAB_CMD" -l'

    ran = _sandbox_run(tmp_path, env, "--root", str(root), "--", "bash", "-c", probe)

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == "1 2 3 4 5 job\n"
    calls = [line.split(" ", 1)[1] for line in (root / ".sandbox" / "crontab-calls.log").read_text().splitlines()]
    assert calls == ["-", "-l"]
    assert real_crontab.calls == []
