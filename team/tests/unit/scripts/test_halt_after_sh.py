"""Tests of team/scripts/halt-after.sh: the tokens it arms, what each one drains on, and what it refuses."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.halt_after.rc_gate import evaluate
from pgai_agent_kanban.halt_after.token import parse_token
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of project-a, whose last release is v1.1.0 and whose RC is closed."""
    path = two_project_root / "projects" / "project-a"
    _release_state(path, active_rc="none", last_released="v1.1.0")
    return path


def _release_state(project: pathlib.Path, *, active_rc: str, last_released: str) -> None:
    (project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{active_rc}\n\n## Last Released\n{last_released}\n", encoding="utf-8"
    )


def _task(project: pathlib.Path, role: str, state: str) -> None:
    folder = project / "tasks" / f"{role}-20260115-001-work"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n\n## Role\n{role}\n", encoding="utf-8")


def _halt_after(
    tmp_path: pathlib.Path, project: pathlib.Path, *args: str, before: str = "", named: bool = True
) -> BashResult:
    """Run halt-after.sh for *project* (no --project when not *named*) with *args*, *before* run first."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(
        tmp_path,
        f"{before}\nexec bash scripts/halt-after.sh {'--project project-a ' if named else ''}{shlex.join(args)}",
        base_env=env,
    )


def _evaluate(scope: pathlib.Path, project: pathlib.Path) -> bool:
    """One evaluation of the sentinel at *scope*, as the wake makes it; whether a HALT is there after it."""
    token = parse_token((scope / "HALT-AFTER").read_text(encoding="utf-8"))
    assert token is not None
    evaluate(scope, project, token)
    return (scope / "HALT").exists()


def _sentinel(scope: pathlib.Path) -> str | None:
    path = scope / "HALT-AFTER"
    return path.read_text(encoding="utf-8") if path.exists() else None


@pytest.mark.rule("HALT-11")
@pytest.mark.parametrize("armed_by", ["halt-after", "an-empty-file"])
def test_an_rc_token_binds_to_the_rc_in_flight(tmp_path, project, armed_by):
    _release_state(project, active_rc="rc/v1.2.0", last_released="v1.1.0")
    if armed_by == "halt-after":
        result = _halt_after(tmp_path, project, "--key", "rc")
        assert result.returncode == 0, result.stderr
    else:
        (project / "HALT-AFTER").touch()

    halted = _evaluate(project, project)

    assert not halted
    assert _sentinel(project).strip() == "rc:v1.2.0"


@pytest.mark.rule("HALT-11")
def test_a_role_token_drains_only_when_that_role_has_no_open_work(tmp_path, project):
    result = _halt_after(tmp_path, project, "--key", "coder")
    assert result.returncode == 0, result.stderr
    _task(project, "TESTER", "BACKLOG")

    halted = {}
    for state in ("WORKING", "BACKLOG", "WAITING", "DONE"):
        _task(project, "CODER", state)
        halted[state] = _evaluate(project, project)

    assert halted == {"WORKING": False, "BACKLOG": False, "WAITING": False, "DONE": True}


@pytest.mark.rule("HALT-11")
@pytest.mark.parametrize("version", ["v1.3.0", "1.3.0"])
def test_until_arms_a_version_not_yet_reached(tmp_path, project, version):
    result = _halt_after(tmp_path, project, "--until", version)
    assert result.returncode == 0, result.stderr
    armed = _sentinel(project)

    halted = []
    for last_released in ("v1.1.0", "v1.2.0", "v1.3.0"):
        _release_state(project, active_rc="none", last_released=last_released)
        halted.append(_evaluate(project, project))

    assert armed.strip() == "rc:v1.3.0"
    assert halted == [False, False, True]


@pytest.mark.rule("HALT-11")
def test_until_a_version_already_shipped_promotes_at_the_next_evaluation_with_no_rc_open(tmp_path, project):
    result = _halt_after(tmp_path, project, "--until", "v1.0.0")
    assert result.returncode == 0, result.stderr
    armed = _sentinel(project)

    _release_state(project, active_rc="rc/v1.2.0", last_released="v1.1.0")
    halted_with_an_rc_open = _evaluate(project, project)
    _release_state(project, active_rc="none", last_released="v1.1.0")
    halted_with_none_open = _evaluate(project, project)

    assert armed.strip() == "rc:v1.0.0"
    assert (halted_with_an_rc_open, halted_with_none_open) == (False, True)


REFUSALS = [
    pytest.param(["--until", "2.9"], 1, "halt-after.until_malformed", id="until-without-a-patch-number"),
    pytest.param(["--until", ""], 1, "halt-after.until_malformed", id="until-empty"),
    pytest.param(["--until="], 1, "halt-after.until_malformed", id="until-equals-empty"),
    pytest.param(["--until", "", "--key", "coder"], 1, "halt-after.until_scope_mismatch", id="until-empty-with-a-role"),
    pytest.param(["--until", "v1.2.0", "--key", "coder"], 1, "halt-after.until_scope_mismatch", id="until-with-a-role"),
    pytest.param(["--key", "rcc"], 2, "halt-after.token_invalid", id="unknown-token"),
    pytest.param(["--key", "rc:v1.2"], 2, "halt-after.token_invalid", id="rc-with-a-partial-version"),
    pytest.param(["--key", "rc:next"], 2, "halt-after.token_invalid", id="rc-with-no-version"),
]


@pytest.mark.rule("HALT-11")
@pytest.mark.parametrize(("args", "exit_code", "error_key"), REFUSALS)
def test_a_refused_arm_leaves_the_sentinel_as_it_was(tmp_path, project, args, exit_code, error_key):
    (project / "HALT-AFTER").write_text("writer\n", encoding="utf-8")

    result = _halt_after(tmp_path, project, *args)

    assert result.returncode == exit_code, result.stdout
    assert error_key in result.stderr
    assert _sentinel(project) == "writer\n"


@pytest.mark.rule("HALT-11", "COMMON-11")
@pytest.mark.parametrize(
    "args",
    [pytest.param([], id="no-project"), pytest.param(["--until", "v1.2.0", "--key", "coder"], id="until-with-a-role")],
)
def test_with_several_projects_and_none_named_the_remedy_is_help(tmp_path, project, args):
    result = _halt_after(tmp_path, project, *args, named=False)

    assert result.returncode == 1
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert ("project-a" in message, "project-b" in message) == (True, True)
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert shlex.split(remedy.removeprefix("remedy:")) == [
        str(project.parents[1] / "scripts" / "halt-after.sh"),
        "--help",
    ]
    assert _sentinel(project) is None


@pytest.mark.rule("HALT-11")
def test_an_unknown_token_creates_no_sentinel(tmp_path, project):
    result = _halt_after(tmp_path, project, "--key", "deploy")

    assert result.returncode != 0
    assert _sentinel(project) is None


@pytest.mark.rule("HALT-10")
def test_an_arm_that_dies_while_it_writes_leaves_the_old_token(tmp_path, project):
    (project / "HALT-AFTER").write_text("writer\n", encoding="utf-8")

    # No process of the arm may put a byte in a file, so its write ends where the first byte would go.
    result = _halt_after(tmp_path, project, "--key", "coder", before="ulimit -c 0; ulimit -f 0")

    assert result.returncode != 0
    assert _sentinel(project) == "writer\n"
