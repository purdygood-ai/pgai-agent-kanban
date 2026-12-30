"""Tests of ``scripts/lib/python_version_guard.sh``: what stops when the first ``python3`` on PATH is too old."""

from __future__ import annotations

import pathlib
import shlex
import sys

import pytest

from tests.fixtures.claude_provider_stub import call_count, install_claude_provider_stub
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash

ERROR_KEY = "python_version_guard.too_old"
OLD_VERSION = "3.11.9"
ONE_PROJECT = "[project:project-a]\npriority = 1\nenabled = true\n"
SCHEDULED_ENTRIES = {
    "wake": "wake-batch.sh --agent=coder",
    "sweep": "overwatch-sweep.sh --only blocked-tasks",
    "cleanup": "cleanup/cleanup.sh",
    "log-cleanup": "cleanup/cleanup_logs.sh",
    "old-file-purge": "cleanup/purge-old-files.sh --kanban-root {root}",
}
PROJECT = "--project project-a"


class Host:
    """A kanban root on a host whose first ``python3`` is older than 3.12, with a newer one beside it."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path, shims: RecordingShims) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.inbox = root / "projects/project-a/operator-inbox.md"
        self._bin = shims.bin_dir
        # The old one answers its version and nothing else, as a script it cannot parse would make it fail.
        self.old_python = shims.add(
            "python3", body=f'[[ "$*" == --version ]] && {{ echo "Python {OLD_VERSION}"; exit 0; }}\nexit 1'
        )
        shims.add("python3.12", body=f'exec {shlex.quote(sys.executable)} "$@"')
        shims.add("crontab", exit_code=1)
        shims.add("docker", exit_code=1)
        install_claude_provider_stub(self._bin, tmp_path / "provider")
        (root / "projects.cfg").write_text(ONE_PROJECT, encoding="utf-8")

    def run(self, script: str) -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_path_dirs=[self._bin],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            },
        )
        return run_bash(self.tmp_path, script, base_env=env)

    def run_entry(self, command: str) -> BashResult:
        """Run *command*, a script under scripts/ with its arguments: {root} is the root, {doc} a requirement file."""
        doc = self.tmp_path / "v1.0.0-new-work.md"
        doc.write_text("# New work\n\n## Target Version\nv1.0.0\n\n## Goal\nWork.\n", encoding="utf-8")
        for name, path in (("{root}", self.root), ("{doc}", doc)):
            command = command.replace(name, shlex.quote(str(path)))
        return self.run(f"bash scripts/{command}")

    @property
    def old_python_ran_code(self) -> bool:
        return any(call != ["--version"] for call in self.old_python.calls)

    @property
    def inbox_entries(self) -> int:
        return self.inbox.read_text(encoding="utf-8").count("### INBOX-") if self.inbox.exists() else 0

    def state(self) -> dict[str, bytes]:
        """Every file under the projects but the inbox and the ledger that record the refusal."""
        records = ("operator-inbox.md", "refusal-ledger.md")
        files = (path for path in (self.root / "projects").rglob("*") if path.is_file() and path.name not in records)
        return {str(path): path.read_bytes() for path in files}


@pytest.fixture
def host(tmp_path, two_project_root, recording_shims) -> Host:
    return Host(tmp_path, two_project_root, recording_shims)


def refused_and_nothing_else(result: BashResult) -> bool:
    """The command failed, and the one refusal is all it printed: its key, its message and its remedy."""
    heads = [line.split(":", 1)[0] for line in result.stderr.splitlines()]
    return (
        result.returncode != 0
        and result.stdout == ""
        and heads == ["error", "message", "remedy"]
        and result.stderr.splitlines()[0].split()[-1] == ERROR_KEY
    )


@pytest.mark.rule("COMMON-09")
@pytest.mark.parametrize("entry", SCHEDULED_ENTRIES.values(), ids=SCHEDULED_ENTRIES.keys())
def test_a_scheduled_entry_refuses_an_old_python_before_any_work(host, entry):
    before = host.state()

    result = host.run_entry(entry)

    assert result.returncode != 0
    [fatal] = [line for line in result.stderr.splitlines() if "FATAL" in line]
    assert OLD_VERSION in fatal
    assert [line.split()[-1] for line in result.stderr.splitlines() if line.startswith("error:")] == [ERROR_KEY]
    assert host.inbox_entries == 1
    assert not host.old_python_ran_code
    assert host.state() == before
    assert call_count(host.tmp_path / "provider") == 0


@pytest.mark.rule("COMMON-09")
def test_the_check_leaves_one_inbox_entry_however_often_it_fails(host):
    check = "bash -c 'source scripts/lib/python_version_guard.sh; pgai_python_version_check' || echo refused"

    result = host.run("\n".join([check] * 3))

    assert result.stdout.splitlines() == ["refused"] * 3
    assert host.inbox_entries == 1


@pytest.mark.rule("COMMON-09")
def test_a_host_with_no_newer_python_at_all_still_gets_the_whole_refusal(host):
    (host.old_python.path.parent / "python3.12").unlink()
    tools = host.tmp_path / "tools"
    tools.mkdir()
    for tool in pathlib.Path("/usr/bin").iterdir():
        if not tool.name.startswith("python"):
            (tools / tool.name).symlink_to(tool)

    result = host.run(
        f"export PATH={shlex.quote(f'{host.old_python.path.parent}:{tools}')}\n"
        "source scripts/lib/python_version_guard.sh; pgai_python_version_check"
    )

    assert result.returncode != 0
    lines = result.stderr.splitlines()
    assert len([line for line in lines if "FATAL" in line and OLD_VERSION in line]) == 1
    assert [line.split()[-1] for line in lines if line.startswith("error:")] == [ERROR_KEY]
    assert printed_remedy(result.stderr, ERROR_KEY)
    assert not host.old_python_ran_code


@pytest.mark.rule("COMMON-09")
@pytest.mark.parametrize("entry", ["wake", "sweep"])
def test_an_entry_started_by_cron_runs_on_the_python_and_settings_of_shell_env(host, entry):
    # Cron's own PATH reaches the old python3 first; the operator's shell-env puts another before it.
    seen = host.tmp_path / "seen"
    chosen = host.tmp_path / "chosen/python3"
    chosen.parent.mkdir()
    chosen.write_text(
        f'#!/bin/bash\necho "$OPERATOR_SETTING" >> {shlex.quote(str(seen))}\nexec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    chosen.chmod(0o755)
    (host.root / "shell-env").write_text(
        f'export OPERATOR_SETTING=from-shell-env\nexport PATH={shlex.quote(str(chosen.parent))}:"$PATH"\n',
        encoding="utf-8",
    )

    result = host.run_entry(SCHEDULED_ENTRIES[entry])

    assert result.returncode == 0, result.stderr
    assert set(seen.read_text(encoding="utf-8").splitlines()) == {"from-shell-env"}
    assert host.old_python.calls == []
    assert ERROR_KEY not in result.stderr


@pytest.mark.rule("COMMON-09")
def test_a_scheduled_deep_verify_run_fails_after_the_refusal_and_runs_no_hook(host):
    ran = host.tmp_path / "hook-ran"
    hook = host.root / "projects/project-a/hooks/deep-verify.sh"
    hook.parent.mkdir()
    hook.write_text(f"#!/bin/bash\ntouch {shlex.quote(str(ran))}\n", encoding="utf-8")
    hook.chmod(0o755)

    result = host.run_entry(f"deep-verify.sh {PROJECT} --scheduled")

    assert result.returncode != 0
    assert result.stderr.count(ERROR_KEY) == 1
    assert not host.old_python_ran_code
    assert not ran.exists()


@pytest.mark.rule("COMMON-09")
@pytest.mark.parametrize(
    "commands",
    [
        pytest.param(
            [
                f"task-status.sh {PROJECT} CODER-20260101-001-x --state DONE",
                f"close.sh {PROJECT} --key BUG-0001 --state done",
                f"reset.sh {PROJECT} --key BUG-0001",
                f"inbox.sh {PROJECT} list",
                f"ship-rc.sh {PROJECT} --key v1.0.0",
                f"cm/cancel-rc.sh {PROJECT} --key v1.0.0 --yes",
                "halt-global.sh",
                "kanban-status.sh",
            ],
            id="most-commands",
        ),
        pytest.param(
            [f"halt.sh {PROJECT}", f"halt-after.sh {PROJECT} v9.9.9"],
            id="project-halts",
        ),
        pytest.param(
            ["api-server.sh status"],
            id="api-server",
        ),
        pytest.param(
            [f"recover-rejected.sh {PROJECT} --file BUG-0001.md"],
            id="recover-rejected",
        ),
        pytest.param(
            ["container-status.sh", "container-down.sh"],
            id="container",
        ),
        pytest.param(
            [f"pm-agent.sh {PROJECT} {{doc}}"],
            id="pm-agent",
        ),
        pytest.param(
            [f"po-agent.sh {PROJECT} {{doc}}"],
            id="po-agent",
        ),
        pytest.param(
            [f"metrics-report.sh {PROJECT} --rc v1.0.0"],
            id="metrics-report",
        ),
    ],
)
def test_an_operator_command_prints_the_refusal_alone_and_changes_nothing(host, commands):
    before = host.state()

    results = {command: host.run_entry(command) for command in commands}

    assert {name: result for name, result in results.items() if not refused_and_nothing_else(result)} == {}
    assert not host.old_python_ran_code
    assert host.state() == before


@pytest.mark.rule("COMMON-09")
def test_lifting_a_halt_prints_the_refusal_alone_and_leaves_the_halt(host):
    halt = host.root / "projects/project-a/HALT"
    halt.write_text("stop\n", encoding="utf-8")
    before = host.state()

    result = host.run_entry(f"unhalt.sh {PROJECT}")

    assert refused_and_nothing_else(result)
    assert not host.old_python_ran_code
    assert host.state() == before


@pytest.mark.rule("COMMON-09")
@pytest.mark.parametrize(
    "script",
    [
        "halt.sh",
        "unhalt.sh",
        "halt-after.sh",
        "api-server.sh",
        "recover-rejected.sh",
        "container-status.sh",
        "container-down.sh",
        "pm-agent.sh",
        "po-agent.sh",
        "metrics-report.sh",
    ],
)
def test_the_help_of_a_command_that_checks_python_first_is_printed_with_an_old_python(host, script):
    result = host.run_entry(f"{script} --help")

    assert result.returncode == 0, result.stderr
    assert script in result.stdout + result.stderr
    assert not host.old_python_ran_code
