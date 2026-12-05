"""
test_overwatch_project_readme_bash.py
=====================================
``scripts/lib/overwatch-checks/check-project-readme.sh`` -- the OVERWATCH
check that verifies each project's README once, while its ``[project]
verify_project`` flag is true, through the ``check_project_readme`` module.

Covered, each against a throwaway kanban root under pytest's tmp_path:

  1. ``verify_project = false``: the check prints the ``verified`` line,
     starts no Python and never opens the README (it is made unreadable and
     a ``python3`` shim on ``PATH`` records every start); a whole sweep
     starts nothing but the sweep runner's own ``python3 --version`` probe.
  2. The flag true and a placeholder left: one sweep line, the flag stays
     true, one ``project-readme`` entry opens and one
     ``project-readme-unverified`` row is appended; a second sweep opens no
     second entry. A placeholder-free README then closes the entry, writes
     ``verify_project = false`` (every other byte of project.cfg kept) and
     the line ends ``; verify_project set false``; it logs no row.
     A project whose only config file is a legacy PROJECT.cfg: a pass
     writes ``verify_project=false`` there, the next sweep prints
     ``verified`` and no sweep logs a ``project-readme-error`` row;
     pp_verify_project reads false and pp_branch_prefix reads the legacy
     file's prefix unchanged.
     A project with no config file at all: a failing README opens one entry
     and keeps it; a passing one closes it, and neither that sweep nor the
     next logs a ``project-readme-error`` row or prints ``README check
     failed``; no config file is created.
  3. Re-arm: after a pass, a placeholder put back and ``verify_project =
     true`` set by hand make the next sweep open an entry again.
  4. An unrecognized flag value reads as true and appends
     pp_verify_project's warning clause to the line.
  5. Under a project HALT, the fleet-wide HALT, the HALT_OVERWATCH flag file
     or the HALT_OVERWATCH variable the check prints its line naming the
     HALT and writes neither an inbox entry nor the flag.
  6. A module exiting 1 (the README is a directory), exiting 1 with a line,
     or printing nothing: one stderr line and one ``project-readme-error``
     row, the flag unchanged, status 0 under ``set -euo pipefail``, and the
     sweep goes on.
  7. The module declares no kanban-only scope and is executable.

The README a failing case uses is a copy of the installed template, so the
placeholders are the ones the module reads from it. No test touches the live
install.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import sys

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SWEEP = "scripts/overwatch-sweep.sh"
_CHECK = _TEAM_DIR / "scripts" / "lib" / "overwatch-checks" / "check-project-readme.sh"
_LIB = _TEAM_DIR / "scripts" / "lib"
_TEMPLATE = _TEAM_DIR / "templates" / "project" / "README-TEMPLATE.md"
_NAME = "check-project-readme"
_FILLED = "# Project: demo\n\nEvery field of the template is filled in for this project.\n"


def _cfg(flag: str | None) -> str:
    """A project.cfg with comments and blank lines around the flag; no flag line when *flag* is None."""
    line = "" if flag is None else f"# OVERWATCH checks the README while this is true.\nverify_project = {flag}\n"
    return f"# project.cfg for demo\n[project]\nproject_name = demo\n\n{line}branch_prefix =\n\n[testing]\nworkers = 2\n"


class _Root:
    """A throwaway kanban root with registered projects, each with a project.cfg and a README."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.projects: list[str] = []
        for sub in ("locks", "logs", "tmp"):
            (self.root / sub).mkdir(parents=True)
        (self.root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")

    def add(self, name: str, *, flag: str | None = "true", readme: str | None = None) -> pathlib.Path:
        """Register *name*; its README is the installed template unless *readme* is given. Its project dir."""
        proj = self.root / "projects" / name
        (proj / "overwatch" / "backups").mkdir(parents=True)
        (proj / "overwatch" / "actions.log").write_text("", encoding="utf-8")
        (proj / "project.cfg").write_text(_cfg(flag), encoding="utf-8")
        if readme is None:
            shutil.copyfile(_TEMPLATE, proj / "README.md")
        else:
            (proj / "README.md").write_text(readme, encoding="utf-8")
        self.projects.append(name)
        (self.root / "projects.cfg").write_text(
            "".join(f"[project:{p}]\npriority = {i + 1}\n\n" for i, p in enumerate(self.projects)), encoding="utf-8"
        )
        return proj

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root / "tmp"),
            "HALT_OVERWATCH": "",
            **extra,
        }

    def cfg(self, name: str) -> pathlib.Path:
        return self.root / "projects" / name / "project.cfg"

    def readme(self, name: str) -> pathlib.Path:
        return self.root / "projects" / name / "README.md"

    def rows(self, name: str) -> list[tuple[str, ...]]:
        """The project's action-log rows written by this check, as (name, target, action, backup, reason)."""
        text = (self.root / "projects" / name / "overwatch" / "actions.log").read_text(encoding="utf-8")
        rows = [tuple(line.split("\t")[1:6]) for line in text.splitlines() if line.strip()]
        return [row for row in rows if row[0] == _NAME]

    def inbox_file(self, name: str) -> pathlib.Path:
        return self.root / "projects" / name / inbox.INBOX_FILENAME

    def inbox(self, name: str) -> inbox.Inbox:
        return inbox.read_inbox(OpsContext(kanban_root=self.root), name)

    def sweep(self, **extra: str):
        return run_bash(self.tmp_path, f"bash {_SWEEP} --only project-readme", extra_env=self.env(**extra), timeout=120)

    def call_check(self, project: str, prelude: str = "", **extra: str):
        """Source the libraries the sweep loads and the check, under strict mode, call it, then print a marker."""
        libs = " ".join(
            f"source {_LIB / lib}" + " &&"
            for lib in ("temp.sh", "project_paths.sh", "projects.sh", "overwatch_lib.sh", "overwatch_protocol.sh")
        )
        script = (
            "set -euo pipefail\n"
            f"{libs} true\n"
            f"export OVERWATCH_PROJECT={project}\n"
            f"source {_CHECK}\n"
            f"{prelude}\n"
            "overwatch_check_project_readme\n"
            'echo "check returned $?; next check runs"\n'
        )
        return run_bash(self.tmp_path, script, extra_env=self.env(**extra), timeout=120)


def _lines(stderr: str, project: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith(f"{_NAME}: [{project}]")]


def _python_shim(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A ``python3`` that records its arguments, then runs the real one: (its directory, its record)."""
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    record = tmp_path / "python-starts.log"
    shim = shim_dir / "python3"
    shim.write_text(f'#!/bin/sh\necho "$*" >> "{record}"\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    return shim_dir, record


# -- 1. the flag false: no Python, no README read ------------------------------


def test_with_the_flag_false_the_check_starts_no_python_and_opens_no_readme(tmp_path):
    fleet = _Root(tmp_path)
    fleet.add("demo", flag="false")
    fleet.readme("demo").chmod(0)
    shim_dir, record = _python_shim(tmp_path)
    before = fleet.cfg("demo").read_bytes()
    try:
        # The shim goes on PATH after the libraries load, so every start it records is the check's own.
        checked = fleet.call_check("demo", prelude=f'export PATH="{shim_dir}:$PATH"')
        assert not record.exists(), f"the check started Python: {record.read_text()}"

        swept = fleet.sweep(PATH=f"{shim_dir}:{os.environ['PATH']}")
    finally:
        fleet.readme("demo").chmod(0o644)

    assert checked.returncode == 0 and "check returned 0" in checked.stdout, checked.stderr
    assert _lines(checked.stderr, "demo") == [f"{_NAME}: [demo] verified (verify_project = false)"]
    assert swept.returncode == 0, swept.stderr
    assert _lines(swept.stderr, "demo") == [f"{_NAME}: [demo] verified (verify_project = false)"]
    starts = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
    assert all(start == "--version" for start in starts), f"the sweep started Python for the check: {starts}"
    assert fleet.rows("demo") == [] and not fleet.inbox_file("demo").exists()
    assert fleet.cfg("demo").read_bytes() == before


# -- 2. fail, fail again, pass ---------------------------------------------------


@pytest.mark.parametrize("flag", ["true", None], ids=["flag-true", "flag-absent"])
def test_a_failing_readme_opens_one_entry_and_a_passing_one_closes_it_and_clears_the_flag(tmp_path, flag):
    fleet = _Root(tmp_path)
    fleet.add("demo", flag=flag)
    fleet.add("other", flag="false")
    before = fleet.cfg("demo").read_bytes()

    first = fleet.sweep()

    assert first.returncode == 0, first.stderr
    (line,) = _lines(first.stderr, "demo")
    assert re.fullmatch(rf"{_NAME}: \[demo\] \d+ placeholder\(s\) at line 1, .*; inbox: opened INBOX-0001", line), line
    assert fleet.cfg("demo").read_bytes() == before, "a failing README changed project.cfg"
    (entry,) = fleet.inbox("demo").open
    assert entry.source == "project-readme" and "project demo" in entry.question
    assert [row[2] for row in fleet.rows("demo")] == ["project-readme-unverified"]
    assert fleet.rows("demo")[0][4] == line.removeprefix(f"{_NAME}: ")
    assert _lines(first.stderr, "other") == [f"{_NAME}: [other] verified (verify_project = false)"]

    again = fleet.sweep()

    assert again.returncode == 0, again.stderr
    (line,) = _lines(again.stderr, "demo")
    assert line.endswith(f"; inbox: {entry.entry_id} still open"), line
    assert [e.entry_id for e in fleet.inbox("demo").open] == [entry.entry_id]
    assert [row[2] for row in fleet.rows("demo")] == ["project-readme-unverified"] * 2

    fleet.readme("demo").write_text(_FILLED, encoding="utf-8")
    passed = fleet.sweep()

    assert passed.returncode == 0, passed.stderr
    assert _lines(passed.stderr, "demo") == [
        f"{_NAME}: [demo] ok; inbox: closed {entry.entry_id}; verify_project set false"
    ]
    state = fleet.inbox("demo")
    assert state.open == () and [e.entry_id for e in state.done] == [entry.entry_id]
    assert state.done[0].answer.startswith("verified at ")
    after = fleet.cfg("demo").read_text(encoding="utf-8")
    # Every other byte kept: the file without its one changed line is the file before without its flag line.
    assert after.count("verify_project = false\n") == 1, after
    assert after.replace("verify_project = false\n", "") == before.decode().replace("verify_project = true\n", "")
    assert len(fleet.rows("demo")) == 2, "a passing README logged a row"

    done = fleet.sweep()

    assert _lines(done.stderr, "demo") == [f"{_NAME}: [demo] verified (verify_project = false)"]


def test_a_legacy_project_cfg_with_a_passing_readme_is_verified_once_and_logs_no_error(tmp_path):
    fleet = _Root(tmp_path)
    proj = fleet.add("leg", readme=_FILLED)
    fleet.cfg("leg").unlink()
    legacy = proj / "PROJECT.cfg"
    legacy.write_text("# PROJECT.cfg for leg\nproject_name=leg\nbranch_prefix=ai_\n", encoding="utf-8")

    first = fleet.sweep()
    second = fleet.sweep()

    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    assert _lines(first.stderr, "leg") == [f"{_NAME}: [leg] ok; verify_project set false"], first.stderr
    assert _lines(second.stderr, "leg") == [f"{_NAME}: [leg] verified (verify_project = false)"], second.stderr
    assert fleet.rows("leg") == [], "a passing README on a legacy PROJECT.cfg logged a row"
    assert not fleet.cfg("leg").exists(), "the pass created a project.cfg beside the legacy PROJECT.cfg"
    assert legacy.read_text(encoding="utf-8") == (
        "# PROJECT.cfg for leg\nproject_name=leg\nbranch_prefix=ai_\nverify_project=false\n"
    )
    read = run_bash(
        tmp_path,
        f"source {_LIB / 'temp.sh'} && source {_LIB / 'project_paths.sh'} && pp_verify_project leg && pp_branch_prefix leg",
        extra_env=fleet.env(),
        timeout=60,
    )
    assert (read.returncode, read.stdout.split()) == (0, ["false", "ai_"]), read.stderr


_NO_CFG_LINE = f"{_NAME}: [nocfg] ok; verify_project not written: no project.cfg or PROJECT.cfg"


def test_a_project_with_no_config_file_and_a_passing_readme_logs_no_error_on_any_sweep(tmp_path):
    fleet = _Root(tmp_path)
    proj = fleet.add("nocfg", readme=_FILLED)
    fleet.cfg("nocfg").unlink()

    first = fleet.sweep()
    second = fleet.sweep()

    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    for swept in (first, second):
        assert "README check failed" not in swept.stderr, swept.stderr
        assert _lines(swept.stderr, "nocfg") == [_NO_CFG_LINE], swept.stderr
    assert fleet.rows("nocfg") == [], "a passing README on a project with no config file logged a row"
    assert not fleet.cfg("nocfg").exists() and not (proj / "PROJECT.cfg").exists()
    assert not fleet.inbox_file("nocfg").exists(), "a pass with nothing open created the inbox"


def test_a_project_with_no_config_file_opens_one_entry_on_a_failure_and_closes_it_on_a_pass(tmp_path):
    fleet = _Root(tmp_path)
    fleet.add("nocfg")
    fleet.cfg("nocfg").unlink()

    fleet.sweep()
    again = fleet.sweep()

    (line,) = _lines(again.stderr, "nocfg")
    (entry,) = fleet.inbox("nocfg").open
    assert line.endswith(f"; inbox: {entry.entry_id} still open"), line
    assert [row[2] for row in fleet.rows("nocfg")] == ["project-readme-unverified"] * 2

    fleet.readme("nocfg").write_text(_FILLED, encoding="utf-8")
    passed = fleet.sweep()

    assert passed.returncode == 0, passed.stderr
    assert _lines(passed.stderr, "nocfg") == [_NO_CFG_LINE.replace("ok;", f"ok; inbox: closed {entry.entry_id};")]
    assert fleet.inbox("nocfg").open == ()
    assert len(fleet.rows("nocfg")) == 2 and not fleet.cfg("nocfg").exists()


# -- 3. re-arm -------------------------------------------------------------------


def test_setting_the_flag_true_again_after_a_pass_re_arms_the_check(tmp_path):
    fleet = _Root(tmp_path)
    fleet.add("demo", readme=_FILLED)
    assert _lines(fleet.sweep().stderr, "demo") == [f"{_NAME}: [demo] ok; verify_project set false"]
    assert not fleet.inbox_file("demo").exists(), "a pass with nothing open created the inbox"

    shutil.copyfile(_TEMPLATE, fleet.readme("demo"))
    assert _lines(fleet.sweep().stderr, "demo") == [f"{_NAME}: [demo] verified (verify_project = false)"]
    cfg = fleet.cfg("demo")
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("verify_project = false", "verify_project = true"))

    rearmed = fleet.sweep()

    assert rearmed.returncode == 0, rearmed.stderr
    (line,) = _lines(rearmed.stderr, "demo")
    assert line.endswith("; inbox: opened INBOX-0001"), line
    (entry,) = fleet.inbox("demo").open
    assert entry.source == "project-readme"
    assert "verify_project = true" in cfg.read_text(encoding="utf-8")


# -- 4. an unrecognized flag value -----------------------------------------------


def test_an_unrecognized_flag_value_reads_as_true_and_appends_the_warning_clause(tmp_path):
    fleet = _Root(tmp_path)
    fleet.add("demo", flag="maybe", readme=_FILLED)

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert line == (
        f"{_NAME}: [demo] ok; verify_project set false; "
        f"verify_project = 'maybe' in {fleet.cfg('demo')} is not true|false; read as true"
    ), line


# -- 5. HALT and HALT_OVERWATCH --------------------------------------------------


@pytest.mark.parametrize("readme", [None, _FILLED], ids=["failing", "passing"])
def test_under_a_project_halt_the_sweep_prints_its_line_and_writes_nothing(tmp_path, readme):
    fleet = _Root(tmp_path)
    proj = fleet.add("demo", readme=readme)
    halt = proj / "HALT"
    halt.write_text("operator halt: hand patch in progress\n", encoding="utf-8")
    before = fleet.cfg("demo").read_bytes()

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert f"; HALT present at {halt}: checked read-only, no inbox entry or flag written" in line, line
    assert line.startswith(f"{_NAME}: [demo] {'ok' if readme else ''}"), line
    assert "verify_project set false" not in line and "inbox:" not in line, line
    assert fleet.cfg("demo").read_bytes() == before, "a halted check wrote the flag"
    assert not fleet.inbox_file("demo").exists(), "a halted check wrote to the operator inbox"
    assert halt.read_text(encoding="utf-8") == "operator halt: hand patch in progress\n"


@pytest.mark.parametrize("readme", [None, _FILLED], ids=["failing", "passing"])
@pytest.mark.parametrize(
    ("flag", "env", "held"),
    [
        pytest.param("HALT", {}, "HALT present at", id="fleet-halt"),
        pytest.param("HALT_OVERWATCH", {}, "HALT_OVERWATCH", id="flag-file"),
        pytest.param(None, {"HALT_OVERWATCH": "1"}, "HALT_OVERWATCH", id="env-var"),
    ],
)
def test_under_the_fleet_halt_or_halt_overwatch_the_check_writes_nothing(tmp_path, readme, flag, env, held):
    fleet = _Root(tmp_path)
    fleet.add("demo", readme=readme)
    if flag:
        (fleet.root / flag).write_text("operator stop\n", encoding="utf-8")
    before = fleet.cfg("demo").read_bytes()

    result = fleet.call_check("demo", **env)

    assert result.returncode == 0 and "check returned 0" in result.stdout, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert f"; {held}" in line and "checked read-only, no inbox entry or flag written" in line, line
    assert fleet.cfg("demo").read_bytes() == before, "a halted check wrote the flag"
    assert not fleet.inbox_file("demo").exists(), "a halted check wrote to the operator inbox"
    if flag:
        assert (fleet.root / flag).read_text(encoding="utf-8") == "operator stop\n"


# -- 6. a failing module call ----------------------------------------------------


def test_a_module_that_exits_1_is_one_logged_line_and_the_sweep_goes_on_to_the_next_project(tmp_path):
    fleet = _Root(tmp_path)
    fleet.add("broken")
    fleet.add("next", readme=_FILLED)
    fleet.readme("broken").unlink()
    fleet.readme("broken").mkdir()
    before = fleet.cfg("broken").read_bytes()

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "broken")
    assert "README check failed: pgai_agent_kanban.ops check_project_readme exited 1: not checked:" in line, line
    assert line.endswith("verify_project left as it was, the sweep goes on"), line
    assert [row[2] for row in fleet.rows("broken")] == ["project-readme-error"]
    assert fleet.cfg("broken").read_bytes() == before
    assert not fleet.inbox_file("broken").exists()
    sweep_log = (fleet.root / "projects" / "broken" / "logs" / "overwatch" / "sweep.log").read_text()
    assert "\tcheck-ok\tnone\tproject-readme" in sweep_log and "\tcheck-error\t" not in sweep_log
    assert _lines(result.stderr, "next") == [f"{_NAME}: [next] ok; verify_project set false"]


@pytest.mark.parametrize(
    ("prelude", "why"),
    [
        pytest.param("pp_run_ops() { return 0; }", "exited 0 and printed no result line", id="prints-nothing"),
        pytest.param(
            "pp_run_ops() { echo 'not checked: cannot read the project README'; return 1; }",
            "exited 1: not checked: cannot read the project README",
            id="exits-1",
        ),
        pytest.param("pp_run_ops() { echo 'Traceback (most recent call last):'; return 0; }", "exited 0: Traceback",
                     id="no-result-line"),
    ],
)
def test_a_failing_module_call_returns_a_status_that_halts_nothing_under_strict_mode(tmp_path, prelude, why):
    fleet = _Root(tmp_path)
    fleet.add("demo")
    before = fleet.cfg("demo").read_bytes()

    result = fleet.call_check("demo", prelude)

    assert result.returncode == 0, result.stderr
    assert "check returned 0; next check runs" in result.stdout, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert f"README check failed: pgai_agent_kanban.ops check_project_readme {why}" in line, line
    assert [row[2] for row in fleet.rows("demo")] == ["project-readme-error"]
    assert fleet.cfg("demo").read_bytes() == before
    assert not fleet.inbox_file("demo").exists()


# -- 7. the module itself ------------------------------------------------------


def test_the_check_runs_for_every_project_and_is_executable():
    # The sweep's own scope reader (_sweep_check_scope): a declaration is a comment line naming the key.
    declared = re.findall(r"^#\s*OVERWATCH-CHECK-SCOPE\s*:.*$", _CHECK.read_text(encoding="utf-8"), flags=re.M)
    assert declared == [], declared
    assert os.access(_CHECK, os.X_OK), f"{_CHECK} is not executable"
