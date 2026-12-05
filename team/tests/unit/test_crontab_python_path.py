"""
test_crontab_python_path.py
===========================
``scripts/lib/crontab_python_path.sh``: reading the crontab PATH line the
kanban's cron jobs run under, rewriting that one line, the tier header and
the install-crontab.sh remedy, and judging the python3 a job runs once the
root's shell-env is sourced over that PATH. Every crontab is text passed on stdin; no
crontab is read or written.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.upgrade_sandbox import TEAM_DIR

_LIB = TEAM_DIR / "scripts" / "lib" / "crontab_python_path.sh"
_ROOT = "/srv/kanban"
_BEGIN = f"# BEGIN pgai-agent-kanban managed block: {_ROOT}\n"
_END = f"# END pgai-agent-kanban managed block: {_ROOT}\n"
_JOB = f"7 * * * * {_ROOT}/scripts/overwatch-sweep.sh >> {_ROOT}/logs/sweep.log 2>&1\n"


def _run(call: str, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "{_LIB}"; {call}'], input=stdin, capture_output=True, text=True, timeout=30
    )


@pytest.mark.parametrize(
    ("crontab", "expected"),
    [
        (_BEGIN + "PATH=/old/bin:/usr/bin\n" + _JOB + _END, "2\t1\t/old/bin:/usr/bin\n"),
        (_BEGIN + 'PATH = "/old/bin:/usr/bin"  \n' + _JOB + _END, "2\t1\t/old/bin:/usr/bin\n"),
        ("PATH=/mine:/usr/bin\n" + _JOB, "1\t0\t/mine:/usr/bin\n"),
        ("MAILTO=ops@example.com\n" + _JOB, "0\t0\t/usr/bin:/bin\n"),
        # The assignment in force is the last one above the job.
        ("PATH=/a\n" + _BEGIN + "PATH=/b\n" + _JOB + _END, "3\t1\t/b\n"),
    ],
)
def test_kanban_job_path_reports_the_assignment_in_force(crontab: str, expected: str) -> None:
    result = _run(f"crontab_kanban_job_path {_ROOT}", crontab)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_kanban_job_path_reads_a_quoted_job_under_a_root_holding_a_space() -> None:
    root = "/srv/my kanban"
    crontab = (
        f"# BEGIN pgai-agent-kanban managed block: {root}\n"
        "PATH=/py/bin:/usr/bin\n"
        f'7 * * * * "{root}/scripts/overwatch-sweep.sh" >> "{root}/logs/sweep.log" 2>&1\n'
        f"# END pgai-agent-kanban managed block: {root}\n"
    )
    result = _run(f'crontab_kanban_job_path "{root}"', crontab)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\t1\t/py/bin:/usr/bin\n"


def test_kanban_job_path_returns_1_without_a_kanban_job() -> None:
    result = _run(f"crontab_kanban_job_path {_ROOT}", "PATH=/x\n15 3 * * * /usr/local/bin/backup.sh\n")
    assert result.returncode == 1
    assert result.stdout == ""


def test_path_line_prepend_changes_that_line_alone() -> None:
    crontab = "MAILTO=ops@example.com\n" + _BEGIN + 'PATH="/old:/new/py:/usr/bin"\n' + _JOB + _END
    result = _run("crontab_path_line_prepend 3 /new/py", crontab)
    assert result.returncode == 0, result.stderr
    assert result.stdout == crontab.replace('PATH="/old:/new/py:/usr/bin"', "PATH=/new/py:/old:/usr/bin")


@pytest.mark.parametrize(
    ("crontab", "expected"),
    [("# Tier: Medium\n", "medium\n"), ("#Tier:large  \n", "large\n"), ("# tiers\n", "")],
)
def test_tier_header(crontab: str, expected: str) -> None:
    assert _run("crontab_tier_header", crontab).stdout == expected


@pytest.mark.parametrize(("tier", "expected_tier"), [("medium", "medium"), ("custom", "small")])
def test_remedy_sources_shell_env_when_present(tmp_path: pathlib.Path, tier: str, expected_tier: str) -> None:
    bare = _run(f'crontab_python_remedy "{tmp_path}" {tier}').stdout
    assert bare == f"{tmp_path}/scripts/install-crontab.sh --wake-tier {expected_tier} --yes\n"
    (tmp_path / "shell-env").write_text("", encoding="utf-8")
    sourced = _run(f'crontab_python_remedy "{tmp_path}" {tier}').stdout
    assert sourced == f"source {tmp_path}/shell-env && " + bare


def _fake_python(folder: pathlib.Path, version: str) -> pathlib.Path:
    folder.mkdir(parents=True, exist_ok=True)
    stub = folder / "python3"
    stub.write_text(f'#!/bin/sh\necho "Python {version}"\n', encoding="utf-8")
    stub.chmod(0o755)
    return stub


_GUARD = TEAM_DIR / "scripts" / "lib" / "python_version_guard.sh"


def _job_python(root: pathlib.Path, cron_path: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "{_GUARD}"; source "{_LIB}"; crontab_job_python "{root}" "{cron_path}"; echo "rc=$?"'],
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("shell_env", "expected_version", "expected_decider", "expected_folder", "expected_rc"),
    [
        (None, "3.9.18", "PATH line", "old", 1),
        ("export PGAI_SHELL_ENV_LOADED=1\n", "3.9.18", "PATH line", "old", 1),
        ('export PATH="{new}:$PATH"\n', "3.12.4", "shell-env", "new", 0),
        ('export PATH="$PATH:{new}"\n', "3.9.18", "PATH line", "old", 1),
    ],
    ids=["no-shell-env", "neutral-shell-env", "shell-env-prepends-312", "shell-env-appends-312"],
)
def test_job_python_judges_the_path_line_with_shell_env_sourced_over_it(
    tmp_path: pathlib.Path,
    shell_env: str | None,
    expected_version: str,
    expected_decider: str,
    expected_folder: str,
    expected_rc: int,
) -> None:
    folders = {"old": tmp_path / "old", "new": tmp_path / "new"}
    stubs = {"old": _fake_python(folders["old"], "3.9.18"), "new": _fake_python(folders["new"], "3.12.4")}
    root = tmp_path / "root"
    root.mkdir()
    if shell_env is not None:
        (root / "shell-env").write_text(shell_env.format(new=folders["new"]), encoding="utf-8")
    result = _job_python(root, f"{folders['old']}:/usr/bin:/bin")
    assert result.stdout == (
        f"{expected_version}\t{expected_decider}\t{stubs[expected_folder]}\nrc={expected_rc}\n"
    ), result.stderr


def test_job_python_keeps_what_shell_env_sets_out_of_the_caller(tmp_path: pathlib.Path) -> None:
    _fake_python(tmp_path / "new", "3.12.4")
    root = tmp_path / "root"
    root.mkdir()
    (root / "shell-env").write_text(f'export PATH="{tmp_path}/new:$PATH"\nexport LEAKED=1\n', encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{_GUARD}"; source "{_LIB}"; before="$PATH"; crontab_job_python "{root}" /usr/bin:/bin >/dev/null;'
            ' [[ "$PATH" == "$before" && -z "${LEAKED:-}" ]] && echo clean',
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.stdout == "clean\n", result.stderr


@pytest.mark.parametrize(
    ("shell_env", "expected"),
    [
        (None, "/cron/bin:/usr/bin"),
        ('export PATH="/opt/tool:$PATH"\nexport LEAKED=1\n', "/opt/tool:/cron/bin:/usr/bin"),
    ],
    ids=["no-shell-env", "shell-env-prepends"],
)
def test_job_env_path_prints_the_path_line_with_shell_env_sourced_over_it(
    tmp_path: pathlib.Path, shell_env: str | None, expected: str
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    if shell_env is not None:
        (root / "shell-env").write_text(shell_env, encoding="utf-8")
    result = _run(
        f'before="$PATH"; crontab_job_env_path "{root}" /cron/bin:/usr/bin;'
        ' [[ "$PATH" == "$before" && -z "${LEAKED:-}" ]] && echo clean'
    )
    assert result.stdout == f"{expected}\nclean\n", result.stderr
