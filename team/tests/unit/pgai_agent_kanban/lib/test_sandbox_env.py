"""Tests of ``pgai_agent_kanban.lib.sandbox_env``: the environment of a command run in a sandbox root."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.lib import sandbox_env
from pgai_agent_kanban.lib.sandbox_env import HOME_CLEARED_NAMES, LIVE_NAMES, main, sandbox_environ

ROOT = "/scratch/sandbox"
CALLER = {
    **{name: f"/live/{name}" for name in LIVE_NAMES},
    "KANBAN_ROOT": "/live",
    "PGAI_AGENT_KANBAN_ROOT_PATH": "/live",
    "PGAI_AGENT_KANBAN_TEMP_DIR": "/live-temp",
    "PGAI_CRONTAB_CMD": "/usr/bin/crontab",
    "PATH": "/caller/bin:/usr/bin",
    "HOME": "/home/caller",
    "PGAI_AGENT_ROLE": "coder",
    "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE": "/live/logs/git-boundary-guard.jsonl",
    "CLAUDE_CONFIG_DIR": "/home/caller/.claude",
    "PGAI_PROJECT_NAME": "demo",
}


def _sandboxed(home: str | None = None) -> dict[str, str]:
    return sandbox_environ(
        CALLER, root=ROOT, temp_dir=f"{ROOT}/tmp", crontab_cmd=f"{ROOT}/.sandbox/crontab", home=home
    )


@pytest.mark.rule("TEST-33")
def test_the_live_names_are_removed_and_the_root_temp_and_crontab_names_point_into_the_sandbox():
    env = _sandboxed()

    assert [name for name in LIVE_NAMES if name in env] == []
    assert {name: env[name] for name in ("KANBAN_ROOT", "PGAI_AGENT_KANBAN_ROOT_PATH")} == dict.fromkeys(
        ("KANBAN_ROOT", "PGAI_AGENT_KANBAN_ROOT_PATH"), ROOT
    )
    assert env["PGAI_AGENT_KANBAN_TEMP_DIR"] == f"{ROOT}/tmp"
    assert env["PGAI_CRONTAB_CMD"] == f"{ROOT}/.sandbox/crontab"


@pytest.mark.rule("TEST-33")
@pytest.mark.parametrize("home", [None, f"{ROOT}/home"], ids=["caller's home", "own home"])
def test_every_other_name_keeps_the_callers_value_and_the_caller_is_unchanged(home):
    before = dict(CALLER)

    env = _sandboxed(home)

    changed = set(LIVE_NAMES) | {
        "KANBAN_ROOT",
        "PGAI_AGENT_KANBAN_ROOT_PATH",
        "PGAI_AGENT_KANBAN_TEMP_DIR",
        "PGAI_CRONTAB_CMD",
    }
    if home:
        changed |= {"HOME", *HOME_CLEARED_NAMES}
        assert env["HOME"] == home
        assert [name for name in HOME_CLEARED_NAMES if name in env] == []
    assert {k: v for k, v in env.items() if k not in changed} == {k: v for k, v in CALLER.items() if k not in changed}
    assert CALLER == before


@pytest.mark.rule("TEST-33")
def test_the_live_names_command_prints_each_listed_name_on_a_line_of_its_own(capsys):
    assert main(["live-names"]) == 0
    assert capsys.readouterr().out.splitlines() == list(LIVE_NAMES)


@pytest.mark.rule("TEST-33")
@pytest.mark.parametrize(
    ("raised", "status"),
    [(FileNotFoundError(2, "No such file"), 127), (PermissionError(13, "Permission denied"), 126)],
    ids=["not found", "not runnable"],
)
def test_a_command_that_cannot_start_gives_a_shells_status_and_one_stderr_line(monkeypatch, capsys, raised, status):
    def refuse(*_args):
        raise raised

    monkeypatch.setattr(sandbox_env.os, "execvpe", refuse)

    code = main(["run", "--root", ROOT, "--temp-dir", f"{ROOT}/tmp", "--crontab-cmd", "/bin/true", "--", "probe"])

    assert code == status
    assert len(capsys.readouterr().err.splitlines()) == 1


@pytest.mark.rule("TEST-33")
def test_run_with_no_command_after_the_separator_exits_2_and_starts_nothing(monkeypatch):
    started = []
    monkeypatch.setattr(sandbox_env.os, "execvpe", lambda *args: started.append(args))

    code = main(["run", "--root", ROOT, "--temp-dir", f"{ROOT}/tmp", "--crontab-cmd", "/bin/true", "--"])

    assert (code, started) == (2, [])
