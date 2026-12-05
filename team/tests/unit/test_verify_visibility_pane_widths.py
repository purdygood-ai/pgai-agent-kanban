"""
test_verify_visibility_pane_widths.py
=====================================
Where team/scripts/verify-visibility-pane-widths.sh writes its reports.

Without --report-dir the script writes to one fixed folder,
<temp root>/verify-pane-widths/, emptied at the start of each run and kept
until the next, so repeated runs leave exactly one folder holding only the
last run's reports. Nothing is created under the temp root before the
arguments parse: --help, an unknown argument and a run with an explicit
--report-dir leave the temp root untouched.

Isolation
---------
Every case drives the shipped script as a real subprocess from a working
directory outside the repository, under an environment rebuilt from an
explicit set (build_scrubbed_env) whose kanban root and temp root both sit
under pytest's tmp_path. tmux is a stub on PATH, not the real binary: it
answers ``-V`` with a supported version, ``has-session`` with "no such
session", and the two queries the script parses with fixed values, and
does nothing for every other subcommand. These cases assert only where the
reports land, so no tmux server is started and no socket is made; the
stub's fixed pane widths decide nothing here. Each run goes through
run_dashboard_script, which owns the run's process group.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.dashboard_render_fixture import run_dashboard_script
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # team/tests/unit/ -> team/
_SCRIPT = _TEAM_DIR / "scripts" / "verify-visibility-pane-widths.sh"

# One run does a few dozen stub calls; the margin absorbs a loaded host.
_RUN_TIMEOUT_S = 60

# The files one complete run writes into its report folder.
_REPORT_FILES = {
    "report-WIDTH-80.log",
    "report-WIDTH-107.log",
    "report-WIDTH-220.log",
    "summary.log",
}

_TMUX_STUB = """#!/usr/bin/env bash
# tmux stand-in: no server, no socket.
if [[ "${1:-}" == "-V" ]]; then echo "tmux 3.2a"; exit 0; fi
[[ "${1:-}" == "-L" ]] && shift 2
case "${1:-}" in
  has-session) exit 1 ;;
  display-message) echo 120 ;;
  list-panes) for i in 0 1 2 3 4 5 6 7; do echo "$i 30"; done ;;
esac
exit 0
"""


def _diagnostic(result) -> str:
    return f"--- exit {result.returncode} ---\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """A throwaway kanban root, its temp root, a stub-tmux bin directory and
    a working directory outside the repository."""
    root = tmp_path / "kanban_root"
    temp_root = root / "tmp"
    stub_bin = tmp_path / "stub_bin"
    cwd = tmp_path / "cwd"
    for path in (temp_root, stub_bin, cwd, tmp_path / "home"):
        path.mkdir(parents=True)
    tmux = stub_bin / "tmux"
    tmux.write_text(_TMUX_STUB, encoding="utf-8")
    tmux.chmod(0o755)
    return {"tmp_path": tmp_path, "root": root, "temp_root": temp_root, "stub_bin": stub_bin, "cwd": cwd}


def _run(sandbox: dict[str, pathlib.Path], *args: str):
    env = build_scrubbed_env(
        home_dir=sandbox["tmp_path"] / "home",
        extra_path_dirs=[sandbox["stub_bin"]],
        extra_env={
            "KANBAN_ROOT": str(sandbox["root"]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox["root"]),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(sandbox["temp_root"]),
            "TMUX_TMPDIR": str(sandbox["tmp_path"] / "tmux"),
        },
    )
    # build_scrubbed_env never carries PGAI_TASKS_DIR / PGAI_PROJECT_ROOT, so
    # all five inherited root names resolve to the sandbox or are absent.
    # run_dashboard_script takes no cwd, so the run changes into the foreign
    # working directory itself and execs the script in place.
    argv = ["bash", "-c", 'cd -- "$1" && shift && exec bash "$@"', "run", str(sandbox["cwd"]), str(_SCRIPT), *args]
    return run_dashboard_script(argv, env=env, timeout=_RUN_TIMEOUT_S, input_text="")


def _listing(path: pathlib.Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def test_three_default_runs_leave_one_fixed_folder_holding_only_the_last_runs_reports(sandbox) -> None:
    temp_root = sandbox["temp_root"]
    report_dir = temp_root / "verify-pane-widths"
    for run in range(3):
        if report_dir.is_dir():
            (report_dir / f"left-by-run-{run}.log").write_text("earlier run\n", encoding="utf-8")
        result = _run(sandbox)
        assert result.returncode in (0, 1), _diagnostic(result)
        assert f"Report directory: {report_dir}" in result.stdout, _diagnostic(result)

    assert [p.name for p in temp_root.iterdir()] == ["verify-pane-widths"], _listing(temp_root)
    assert {p.name for p in report_dir.iterdir()} == _REPORT_FILES, _listing(report_dir)


@pytest.mark.parametrize(
    ("args", "expected_exit"),
    [
        (["--help"], 0),
        (["-h"], 0),
        (["--no-such-flag"], 1),
    ],
    ids=["help", "short-help", "unknown-argument"],
)
def test_runs_that_stop_at_argument_parsing_create_nothing_under_the_temp_root(
    sandbox, args: list[str], expected_exit: int
) -> None:
    result = _run(sandbox, *args)
    assert result.returncode == expected_exit, _diagnostic(result)
    assert _listing(sandbox["temp_root"]) == [], _diagnostic(result)


def test_explicit_report_dir_gets_the_reports_is_not_emptied_and_the_temp_root_stays_untouched(sandbox) -> None:
    report_dir = sandbox["tmp_path"] / "operator_reports"
    report_dir.mkdir()
    kept = report_dir / "operator-notes.txt"
    kept.write_text("mine\n", encoding="utf-8")

    result = _run(sandbox, "--report-dir", str(report_dir))

    assert result.returncode in (0, 1), _diagnostic(result)
    assert _listing(sandbox["temp_root"]) == [], _diagnostic(result)
    assert {p.name for p in report_dir.iterdir()} == _REPORT_FILES | {kept.name}, _diagnostic(result)
    assert kept.read_text(encoding="utf-8") == "mine\n"
