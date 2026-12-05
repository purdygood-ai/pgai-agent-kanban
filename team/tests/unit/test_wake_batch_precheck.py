"""
test_wake_batch_precheck.py
===========================
The tests wake-batch.sh makes before it starts a batch
(scripts/lib/wake_batch_precheck.sh) and the one firing line it writes:

  1. Global HALT first: for each chain role, a firing run under /bin/bash
     with a PATH of recording shims exits 0 and writes one firing line
     ending done: completed=0 reason="HALT present at <path>". The shims
     record only the bootstrap's readlink, dirname and realpath -- also
     with projects.cfg unreadable -- no batch starts, logs/agents and
     locks/ gain nothing, and the firing does not sleep.
  2. bug and overwatch firings are not pre-checked: under the same HALT
     their batch still starts, with their arguments unchanged.
  3. The stagger is slept once, by the firing: a global HALT created during
     that sleep ends the firing after it with the HALT firing line and no
     batch; otherwise every batch is started with --sleep=0 after the
     caller's arguments, and one firing line is written before the first
     batch starts, holding no done:.
  4. A --sleep value that is not digits is not slept and is passed to the
     batch unchanged, so the batch refuses it as before.
  5. The builtin argument reader names the agent wake_batch_guard_agent
     names, for every accepted form, and reads --sleep as the wake entry
     does (last one wins, base 10).
  6. Project HALT: a project whose HALT exists and whose halt marker is
     current gets no batch, no guard record and no program naming it, also
     with its project.cfg, queues and requirements unreadable; the firing
     line names it, and a firing that skips every project ends done:
     completed=0 reason="HALT present at <path>, <path>". A missing marker,
     or one older than the HALT, release-state.md, kanban.cfg or
     projects.cfg, or IDLE_FULL_PASS_MINUTES=0, starts the batch as before;
     so does a bug firing. The single-instance guard still refuses a
     project whose batch runs. (The batch's own marker writes are covered
     by real firings in test_wake_blocked_ledger.py.)
  7. The halt marker and the idle stamp are named under <kanban_root>/locks/
     for the (agent, project) pair.
  8. Nothing changed: a project whose idle stamp stands gets no batch, no
     guard record and no program naming it, also with its project.cfg,
     queue and requirements unreadable; the firing line names it, and a
     firing that skips every project ends done: completed=0
     reason="nothing changed since the last idle pass: project <name>
     (idle stamp <path>), ..." with nothing run after the registry read and
     no file changed, a HALT skip named after it. A stamp that is missing,
     unreadable, empty, cut short, expired, holds a bad expiry or a relative,
     missing or newer path (one in the start's own second included), or an
     IDLE_FULL_PASS_MINUTES of 0 or not digits, starts the batch. The role's
     queue is not read; bug firings are not skipped; with the guard held and
     the stamp standing the skip line is written, not the guard's. (The
     batch's own stamp, read back by real firings, is covered in
     test_wake_idle_stamp.py.)

The firing tests copy wake-batch.sh, scripts/lib/ and
config/default_palette.txt into a throwaway install whose wake/claude.sh is
a stub, under a sandbox kanban root built from the live-install names
(docs/test-authoring-guidelines.md "Live-install safety"). The stagger is
observed through a recording `sleep` shim that returns at once, never a
real wait.
"""

from __future__ import annotations

import datetime
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _TEAM_DIR / "scripts"
_PRECHECK_LIB = _SCRIPTS / "lib" / "wake_batch_precheck.sh"
_GUARD_LIB = _SCRIPTS / "lib" / "wake_batch_guard.sh"

_CHAIN_ROLES = ("pm", "coder", "writer", "tester", "cm", "po")

# The programs the bootstrap starts: lib/env_bootstrap.sh's realpath (the
# kanban root is preset, as under cron) and wake-batch.sh's own readlink and
# dirname calls.
_BOOTSTRAP_PROGRAMS = {"readlink", "dirname", "realpath"}

# Every program a firing could plausibly start gets a recording shim; a
# program outside this list is not on PATH at all, so a firing that started
# one would fail with "command not found", which the tests also check for.
_SHIMMED_PROGRAMS = (
    "readlink dirname realpath basename sleep date python3 python mkdir rm mv cp ln touch cat "
    "grep sed awk head tail tr cut sort uniq wc stat id ps flock mktemp env bash sh tac find kill"
).split()

# ISO-8601 to the second with a +HH:MM offset, the shape `date -Iseconds` gives.
_STAMP = r"\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}\]"

# The stub provider wake: records its arguments, then exits 0.
_STUB_WAKE = """#!/usr/bin/env bash
echo "${PGAI_WAKE_BATCH_PROJECT:-} $*" >> "$PGAI_AGENT_KANBAN_ROOT_PATH/stub-ran"
exit 0
"""


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"exit={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _write_shims(shim_dir: pathlib.Path, record: pathlib.Path, *, sleep_body: str = "") -> None:
    """One recording shim per name in _SHIMMED_PROGRAMS: appends its own name
    and arguments to *record*, then runs the real program. *sleep_body*, when
    given, replaces the real `sleep` (after the record line)."""
    shim_dir.mkdir(parents=True, exist_ok=True)
    for name in _SHIMMED_PROGRAMS:
        # python3 / python resolve to the suite's own interpreter, as
        # build_scrubbed_env puts it on PATH.
        real = sys.executable if name.startswith("python") else shutil.which(name, path="/usr/bin:/bin")
        if real is None:
            continue
        body = sleep_body if (name == "sleep" and sleep_body) else f'exec {real} "$@"\n'
        shim = shim_dir / name
        shim.write_text(
            "#!/bin/bash\n" f'printf \'%s\\n\' "${{0##*/}} $*" >> {record}\n' f"{body}",
            encoding="utf-8",
        )
        shim.chmod(0o755)


def _recorded(record: pathlib.Path) -> list[str]:
    return record.read_text(encoding="utf-8").splitlines() if record.exists() else []


@pytest.fixture
def install(tmp_path: pathlib.Path) -> dict:
    scripts = tmp_path / "install" / "scripts"
    (scripts / "wake").mkdir(parents=True)
    shutil.copy(_SCRIPTS / "wake-batch.sh", scripts / "wake-batch.sh")
    shutil.copytree(_SCRIPTS / "lib", scripts / "lib", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (tmp_path / "install" / "config").mkdir()
    shutil.copy(_TEAM_DIR / "config" / "default_palette.txt", tmp_path / "install" / "config" / "default_palette.txt")
    stub = scripts / "wake" / "claude.sh"
    stub.write_text(_STUB_WAKE, encoding="utf-8")
    stub.chmod(0o755)
    root = tmp_path / "sandbox"
    (root / "tmp").mkdir(parents=True)
    for name in ("alpha", "beta"):
        (root / "projects" / name).mkdir(parents=True)
    (root / "projects.cfg").write_text(
        "[project:alpha]\npriority=1\nenabled=true\n\n[project:beta]\npriority=2\nenabled=true\n", encoding="utf-8"
    )
    return {"script": scripts / "wake-batch.sh", "root": root, "tmp": tmp_path}


def _fire(
    install: dict, *args: str, shim_only_path: pathlib.Path | None = None, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run one firing under /bin/bash. With *shim_only_path* that directory
    is the whole PATH; otherwise the scrubbed standard PATH is used.
    *extra_env* is added to the firing's environment."""
    root = install["root"]
    env = build_scrubbed_env(
        home_dir=install["tmp"] / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            **(extra_env or {}),
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
        env.pop(name, None)
    if shim_only_path is not None:
        env["PATH"] = str(shim_only_path)
    return subprocess.run(
        ["/bin/bash", str(install["script"]), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(install["tmp"]),
        timeout=60,
        check=False,
    )


def _stub_runs(install: dict) -> list[str]:
    path = install["root"] / "stub-ran"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _firing_lines(result: subprocess.CompletedProcess, agent: str) -> list[str]:
    return [line for line in result.stdout.splitlines() if re.match(rf"{_STAMP} wake-batch\({agent}\): ", line)]


# ---------------------------------------------------------------------------
# 1. Global HALT first
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("registry_readable", [True, False], ids=["registry-readable", "registry-unreadable"])
@pytest.mark.parametrize("role", _CHAIN_ROLES)
def test_a_global_halt_ends_a_chain_firing_on_the_bootstrap_alone(install, role, registry_readable) -> None:
    if not registry_readable and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    root = install["root"]
    (root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record)
    registry = root / "projects.cfg"
    if not registry_readable:
        registry.chmod(0o000)
    try:
        started = time.monotonic()
        result = _fire(install, f"--agent={role}", "--sleep=5", shim_only_path=shims)
        elapsed = time.monotonic() - started
    finally:
        registry.chmod(0o644)

    assert result.returncode == 0, _diagnostic(result)
    assert "command not found" not in result.stderr, _diagnostic(result)
    assert re.fullmatch(
        rf'{_STAMP} wake-batch\({role}\): done: completed=0 reason="HALT present at {re.escape(str(root / "HALT"))}"\n',
        result.stdout,
    ), _diagnostic(result)
    programs = {line.split()[0] for line in _recorded(record)}
    assert programs <= _BOOTSTRAP_PROGRAMS, f"programs beyond the bootstrap's: {_recorded(record)}"
    assert _stub_runs(install) == [], _diagnostic(result)
    assert not (root / "logs").exists(), sorted(str(p) for p in (root / "logs").rglob("*"))
    assert not (root / "locks").exists(), sorted(p.name for p in (root / "locks").iterdir())
    assert elapsed < 5, f"the halted firing took {elapsed:.1f}s; it must not sleep its stagger"


@pytest.mark.parametrize("role", ("bug", "overwatch"))
def test_bug_and_overwatch_firings_are_not_pre_checked(install, role) -> None:
    (install["root"] / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")

    result = _fire(install, f"--agent={role}", "--sleep=0")

    assert result.returncode == 0, _diagnostic(result)
    assert sorted(_stub_runs(install)) == [
        f"alpha --agent={role} --sleep=0",
        f"beta --agent={role} --sleep=0",
    ], _diagnostic(result)
    assert _firing_lines(result, role) == [], _diagnostic(result)


# ---------------------------------------------------------------------------
# 3. The stagger, slept once by the firing
# ---------------------------------------------------------------------------


def test_a_global_halt_created_during_the_stagger_ends_the_firing_after_the_sleep(install) -> None:
    root = install["root"]
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    halt = root / "HALT"
    _write_shims(shims, record, sleep_body=f": > {halt}\nexit 0\n")

    result = _fire(install, "--agent=coder", "--sleep=5", shim_only_path=shims)

    assert result.returncode == 0, _diagnostic(result)
    assert [line for line in _recorded(record) if line.startswith("sleep ")] == ["sleep 5"], _recorded(record)
    lines = _firing_lines(result, "coder")
    assert len(lines) == 1, _diagnostic(result)
    assert lines[0].endswith(f'done: completed=0 reason="HALT present at {halt}"'), _diagnostic(result)
    assert _stub_runs(install) == [], _diagnostic(result)
    assert not (root / "locks").exists() or not list((root / "locks").iterdir()), _diagnostic(result)


@pytest.mark.parametrize(
    "args",
    [("--agent=coder", "--sleep=5"), ("--agent", "coder", "-s", "5"), ("coder", "--sleep", "05")],
    ids=" ".join,
)
def test_the_firing_sleeps_once_and_starts_every_batch_with_no_sleep(install, args) -> None:
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record, sleep_body="exit 0\n")

    result = _fire(install, *args, shim_only_path=shims)

    assert result.returncode == 0, _diagnostic(result)
    assert [line for line in _recorded(record) if line.startswith("sleep ")] == ["sleep 5"], _recorded(record)
    runs = sorted(_stub_runs(install))
    assert [run.split()[0] for run in runs] == ["alpha", "beta"], _diagnostic(result)
    for run in runs:
        assert run.split()[1:] == [*args, "--sleep=0"], f"batch arguments {run!r} must end in --sleep=0"
    lines = _firing_lines(result, "coder")
    assert lines and re.fullmatch(
        rf"{_STAMP} wake-batch\(coder\): slept 5s \(--sleep stagger\); starting batches",
        lines[0],
    ), _diagnostic(result)
    assert len(lines) == 1 and "done:" not in lines[0], _diagnostic(result)


def test_the_firing_line_is_written_before_any_batch_starts(install) -> None:
    # The stub batch records the cron log as it stood when it started.
    stub = install["script"].parent / "wake" / "claude.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'cp "$PGAI_AGENT_KANBAN_ROOT_PATH/cron.log" "$PGAI_AGENT_KANBAN_ROOT_PATH/seen-$PGAI_WAKE_BATCH_PROJECT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    log = install["root"] / "cron.log"
    script = install["script"]
    env = build_scrubbed_env(
        home_dir=install["tmp"] / "home",
        extra_env={
            "KANBAN_ROOT": str(install["root"]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(install["root"]),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(install["root"] / "tmp"),
        },
    )
    with log.open("w", encoding="utf-8") as handle:
        result = subprocess.run(
            ["/bin/bash", str(script), "--agent=writer"],
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(install["tmp"]),
            timeout=60,
            check=False,
        )

    assert result.returncode == 0, log.read_text(encoding="utf-8")
    for project in ("alpha", "beta"):
        seen = (install["root"] / f"seen-{project}").read_text(encoding="utf-8").splitlines()
        firing = [line for line in seen if re.match(rf"{_STAMP} wake-batch\(writer\): ", line)]
        assert len(firing) == 1 and firing[0].endswith("wake-batch(writer): starting batches"), f"{project}: {seen}"
        assert "done:" not in firing[0], seen


@pytest.mark.parametrize("value", ["abc", "3x"])
def test_a_sleep_value_that_is_not_digits_is_left_to_the_batch(install, value) -> None:
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record, sleep_body="exit 0\n")

    result = _fire(install, "--agent=coder", f"--sleep={value}", shim_only_path=shims)

    assert result.returncode == 0, _diagnostic(result)
    assert not [line for line in _recorded(record) if line.startswith("sleep ")], _recorded(record)
    assert sorted(_stub_runs(install)) == [
        f"alpha --agent=coder --sleep={value}",
        f"beta --agent=coder --sleep={value}",
    ], _diagnostic(result)


def test_a_firing_with_no_enabled_project_ends_on_a_done_firing_line(install) -> None:
    (install["root"] / "projects.cfg").write_text("[project:alpha]\npriority=1\nenabled=false\n", encoding="utf-8")

    result = _fire(install, "--agent=tester")

    assert result.returncode == 0, _diagnostic(result)
    assert re.search(
        rf'^{_STAMP} wake-batch\(tester\): done: completed=0 reason="no registered, enabled project in '
        rf'{re.escape(str(install["root"] / "projects.cfg"))}; nothing to wake"$',
        result.stdout,
        re.MULTILINE,
    ), _diagnostic(result)
    assert len(_firing_lines(result, "tester")) == 1, _diagnostic(result)


# ---------------------------------------------------------------------------
# 5. The builtin argument reader
# ---------------------------------------------------------------------------


def _parse(*args: str) -> dict[str, str]:
    script = (
        'source "$1"; shift; wake_batch_precheck_parse "$@"; '
        'printf "agent=%s\\nsleep=%s\\nhelp=%s\\n" "$WAKE_BATCH_PRECHECK_AGENT" '
        '"$WAKE_BATCH_PRECHECK_SLEEP" "$WAKE_BATCH_PRECHECK_HELP"'
    )
    result = subprocess.run(
        ["bash", "-c", f"set -euo pipefail; {script}", "parse", str(_PRECHECK_LIB), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def _guard_agent(*args: str) -> str:
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; shift; wake_batch_guard_agent "$@"', "guard", str(_GUARD_LIB), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout.strip()


@pytest.mark.parametrize(
    "args",
    [
        ("--agent=coder",),
        ("--agent", "coder"),
        ("-a", "coder"),
        ("coder",),
        ("-s", "21", "--agent=pm"),
        ("--sleep", "21", "coder"),
        ("--max-tasks", "3", "-a", "writer"),
        ("coder", "--agent=cm"),
        ("--sleep=4", "--max-tasks=2", "po"),
    ],
    ids=" ".join,
)
def test_the_builtin_reader_names_the_agent_the_guard_names(args) -> None:
    assert _parse(*args)["agent"] == _guard_agent(*args)


@pytest.mark.parametrize(
    ("args", "sleep"),
    [
        ((), "0"),
        (("--sleep=21",), "21"),
        (("-s", "08"), "8"),
        (("--sleep=3", "--sleep", "7"), "7"),
        (("--sleep",), "0"),
        (("--sleep=x1",), ""),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, tuple) else repr(v),
)
def test_the_builtin_reader_reads_sleep_as_the_wake_entry_does(args, sleep) -> None:
    assert _parse("--agent=coder", *args)["sleep"] == sleep


def test_the_builtin_reader_notes_help() -> None:
    assert _parse("--agent=coder", "-h")["help"] == "true"
    assert _parse("--agent=coder")["help"] == "false"


def test_the_firing_line_time_has_the_date_iseconds_shape() -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; wake_batch_precheck_firing_line pm "text"', "line", str(_PRECHECK_LIB)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env={**build_scrubbed_env(home_dir=pathlib.Path("/nonexistent")), "TZ": "Asia/Kolkata"},
    )
    assert re.fullmatch(rf"{_STAMP} wake-batch\(pm\): text\n", result.stdout), result.stdout
    assert "+05:30]" in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("helper", "variable", "name"),
    [
        ("wake_batch_precheck_halt_marker_path", "WAKE_BATCH_PRECHECK_MARKER_PATH", "wake-halt-coder-alpha.stamp"),
        ("wake_batch_precheck_idle_stamp_path", "WAKE_BATCH_PRECHECK_IDLE_STAMP_PATH", "wake-idle-coder-alpha.stamp"),
    ],
)
def test_the_marker_and_stamp_paths_sit_under_the_kanban_roots_locks(helper, variable, name) -> None:
    result = subprocess.run(
        ["bash", "-c", f'source "$1"; {helper} /k coder alpha; printf "%s" "${variable}"', "path", str(_PRECHECK_LIB)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout == f"/k/locks/{name}"


# ---------------------------------------------------------------------------
# 6. Project HALT
# ---------------------------------------------------------------------------


def _halt_project(root: pathlib.Path, project: str, *, agent: str = "coder", marker: bool = True) -> pathlib.Path:
    """Write *project*'s HALT and release-state.md, then (when *marker*) a halt
    marker one second newer than every file the pre-check compares it with."""
    project_root = root / "projects" / project
    (project_root / "release-state.md").write_text("## Active RC\nnone\n", encoding="utf-8")
    halt = project_root / "HALT"
    halt.write_text("# operator stopping this project\n", encoding="utf-8")
    (root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")
    if marker:
        stamp = _marker(root, project, agent)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        later = time.time() + 1
        os.utime(stamp, (later, later))
    return halt


def _marker(root: pathlib.Path, project: str, agent: str = "coder") -> pathlib.Path:
    return root / "locks" / f"wake-halt-{agent}-{project}.stamp"


def _make_newer(path: pathlib.Path, than: pathlib.Path) -> None:
    later = than.stat().st_mtime + 1
    os.utime(path, (later, later))


def test_a_halted_project_with_a_current_marker_gets_no_batch_and_nothing_names_it(install) -> None:
    root = install["root"]
    halt = _halt_project(root, "beta")
    # Files a batch for beta would read: unreadable, so a firing that opened
    # any of them would show it.
    unreadable = [root / "projects" / "beta" / "project.cfg"]
    (root / "projects" / "beta" / "tasks" / "queues").mkdir(parents=True)
    (root / "projects" / "beta" / "requirements").mkdir()
    unreadable[0].write_text("[project]\nproject_name = beta\n", encoding="utf-8")
    unreadable += [root / "projects" / "beta" / "tasks" / "queues", root / "projects" / "beta" / "requirements"]
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record)
    for path in unreadable:
        path.chmod(0o000)
    try:
        result = _fire(install, "--agent=coder", shim_only_path=shims)
    finally:
        for path in unreadable:
            path.chmod(0o755)

    assert result.returncode == 0, _diagnostic(result)
    assert "command not found" not in result.stderr, _diagnostic(result)
    assert _stub_runs(install) == ["alpha --agent=coder --sleep=0"], _diagnostic(result)
    assert _firing_lines(result, "coder") == [
        line for line in result.stdout.splitlines() if "wake-batch(coder): starting batches" in line
    ], _diagnostic(result)
    (line,) = _firing_lines(result, "coder")
    assert line.endswith(f"wake-batch(coder): starting batches; project beta skipped: HALT present at {halt}"), line
    assert [entry for entry in _recorded(record) if "beta" in entry] == [], _recorded(record)
    assert (root / "locks" / "wake-batch-coder-alpha.record").exists(), _diagnostic(result)
    assert not (root / "locks" / "wake-batch-coder-beta.record").exists(), _diagnostic(result)
    assert not (root / "locks" / "wake-batch-coder-beta.lock").exists(), _diagnostic(result)


def test_a_firing_that_skips_every_project_for_its_halt_ends_on_a_halt_firing_line(install) -> None:
    root = install["root"]
    halts = [_halt_project(root, name, agent="pm") for name in ("alpha", "beta")]
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record)

    result = _fire(install, "--agent=pm", shim_only_path=shims)

    assert result.returncode == 0, _diagnostic(result)
    assert _stub_runs(install) == [], _diagnostic(result)
    assert _firing_lines(result, "pm") == [
        line for line in result.stdout.splitlines() if "wake-batch(pm): " in line
    ], _diagnostic(result)
    (line,) = _firing_lines(result, "pm")
    assert line.endswith(f'wake-batch(pm): done: completed=0 reason="HALT present at {halts[0]}, {halts[1]}"'), line
    assert [entry for entry in _recorded(record) if "alpha" in entry or "beta" in entry] == [], _recorded(record)
    assert sorted(p.name for p in (root / "locks").iterdir()) == ["wake-halt-pm-alpha.stamp", "wake-halt-pm-beta.stamp"]


@pytest.mark.parametrize(
    "staleness",
    ["no-marker", "halt-newer", "release-state-newer", "kanban-cfg-newer", "projects-cfg-newer", "env-zero", "env-bad"],
)
def test_a_halted_project_whose_marker_is_not_current_gets_its_batch(install, staleness) -> None:
    root = install["root"]
    halt = _halt_project(root, "beta", marker=staleness != "no-marker")
    marker = _marker(root, "beta")
    newer = {
        "halt-newer": halt,
        "release-state-newer": root / "projects" / "beta" / "release-state.md",
        "kanban-cfg-newer": root / "kanban.cfg",
        "projects-cfg-newer": root / "projects.cfg",
    }.get(staleness)
    if newer is not None:
        _make_newer(newer, marker)
    minutes = {"env-zero": "0", "env-bad": "ten"}.get(staleness)

    result = _fire(install, "--agent=coder", extra_env={"IDLE_FULL_PASS_MINUTES": minutes} if minutes else None)

    assert sorted(_stub_runs(install)) == ["alpha --agent=coder --sleep=0", "beta --agent=coder --sleep=0"], _diagnostic(result)
    (line,) = _firing_lines(result, "coder")
    assert line.endswith("wake-batch(coder): starting batches"), line


def test_a_bug_firing_is_not_skipped_for_a_project_halt(install) -> None:
    _halt_project(install["root"], "beta", agent="bug")

    result = _fire(install, "--agent=bug")

    assert result.returncode == 0, _diagnostic(result)
    assert sorted(_stub_runs(install)) == ["alpha --agent=bug", "beta --agent=bug"], _diagnostic(result)


def test_the_guard_still_refuses_a_running_batch_beside_a_halt_skip(install) -> None:
    root = install["root"]
    _halt_project(root, "beta")
    # A guard record for alpha naming a live process: this test's own.
    pid = os.getpid()
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    acquired = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=30)
    held = root / "locks" / "wake-batch-coder-alpha.record"
    held.write_text(
        f"holder=wake-batch\npid={pid}\nop=wake-batch:coder:alpha\ntask=none\n"
        f"acquired_at={acquired.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"pid_start={stat.rsplit(') ', 1)[1].split()[19]}\n"
        f"boot_id={pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()}\n",
        encoding="utf-8",
    )
    before = held.read_text(encoding="utf-8")

    result = _fire(install, "--agent=coder")

    assert result.returncode == 0, _diagnostic(result)
    assert _stub_runs(install) == [], _diagnostic(result)
    assert re.search(
        rf"^wake-batch\(coder\): previous firing still running for project alpha \(pid {pid}, age \d+s\); skipping$",
        result.stdout,
        re.MULTILINE,
    ), _diagnostic(result)
    assert held.read_text(encoding="utf-8") == before
    assert not (root / "locks" / "wake-batch-coder-beta.record").exists(), _diagnostic(result)


# ---------------------------------------------------------------------------
# 8. Nothing changed since the last idle pass
# ---------------------------------------------------------------------------


def _idle_stamp_path(root: pathlib.Path, project: str, agent: str = "coder") -> pathlib.Path:
    return root / "locks" / f"wake-idle-{agent}-{project}.stamp"


def _plant_idle_stamp(
    root: pathlib.Path,
    project: str,
    *,
    agent: str = "coder",
    paths: list[pathlib.Path] | None = None,
    expiry: int | None = None,
    body: str | None = None,
) -> pathlib.Path:
    """Write *project*'s idle stamp the way the batch does: line 1 the expiry
    (default ten minutes from now), then one path per line (default the
    project folder and projects.cfg). Every listed path is dated ten seconds
    back and the stamp five, so nothing listed is newer than it. *body*
    replaces the whole content."""
    listed = paths if paths is not None else [root / "projects" / project, root / "projects.cfg"]
    stamp = _idle_stamp_path(root, project, agent)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    if body is None:
        body = "".join(f"{line}\n" for line in [expiry if expiry is not None else int(time.time()) + 600, *listed])
    stamp.write_text(body, encoding="utf-8")
    now = time.time()
    for path in listed:
        if path.exists():
            os.utime(path, (now - 10, now - 10))
    os.utime(stamp, (now - 5, now - 5))
    return stamp


def _tree(root: pathlib.Path) -> dict[str, tuple[int, int]]:
    """Every path under *root* with its modification time and size."""
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in [root, *root.rglob("*")]}


def test_a_project_whose_idle_stamp_stands_gets_no_batch_and_nothing_names_it(install) -> None:
    root = install["root"]
    beta = root / "projects" / "beta"
    queues = beta / "tasks" / "queues"
    queues.mkdir(parents=True)
    (beta / "requirements").mkdir()
    # Files a batch for beta would read: unreadable, so a firing that opened
    # any of them would show it. A file test still sees them.
    unreadable = [beta / "project.cfg", queues / "coder_backlog.md", beta / "requirements" / "v1.0.0-done.md"]
    for path in unreadable:
        path.write_text("# fixture\n", encoding="utf-8")
    stamp = _plant_idle_stamp(
        root, "beta", paths=[beta, beta / "tasks", queues, beta / "requirements", *unreadable, root / "projects.cfg"]
    )
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record)
    for path in unreadable:
        path.chmod(0o000)
    try:
        result = _fire(install, "--agent=coder", shim_only_path=shims)
    finally:
        for path in unreadable:
            path.chmod(0o644)

    assert result.returncode == 0, _diagnostic(result)
    assert "command not found" not in result.stderr, _diagnostic(result)
    assert _stub_runs(install) == ["alpha --agent=coder --sleep=0"], _diagnostic(result)
    (line,) = _firing_lines(result, "coder")
    assert line.endswith(
        f"wake-batch(coder): starting batches; project beta skipped: nothing changed since the last idle pass "
        f"(idle stamp {stamp})"
    ), line
    assert [entry for entry in _recorded(record) if "beta" in entry] == [], _recorded(record)
    assert (root / "locks" / "wake-batch-coder-alpha.record").exists(), _diagnostic(result)
    assert not (root / "locks" / "wake-batch-coder-beta.record").exists(), _diagnostic(result)
    assert stamp.exists(), "the pre-check removed the stamp"


def test_a_firing_that_skips_every_project_as_unchanged_starts_and_writes_nothing_after_the_registry(install) -> None:
    root = install["root"]
    stamps = [_plant_idle_stamp(root, name, agent="tester") for name in ("alpha", "beta")]
    shims = install["tmp"] / "shims"
    record = install["tmp"] / "programs.log"
    _write_shims(shims, record)
    before = _tree(root)

    result = _fire(install, "--agent=tester", shim_only_path=shims)

    assert result.returncode == 0, _diagnostic(result)
    assert "command not found" not in result.stderr, _diagnostic(result)
    assert _stub_runs(install) == [], _diagnostic(result)
    assert _firing_lines(result, "tester") == [
        line for line in result.stdout.splitlines() if "wake-batch(tester): " in line
    ], _diagnostic(result)
    (line,) = _firing_lines(result, "tester")
    assert line.endswith(
        'wake-batch(tester): done: completed=0 reason="nothing changed since the last idle pass: '
        f'project alpha (idle stamp {stamps[0]}), project beta (idle stamp {stamps[1]})"'
    ), line
    # The registry read ends on an awk over projects.cfg; nothing runs after it.
    recorded = _recorded(record)
    last_registry = max(i for i, entry in enumerate(recorded) if str(root / "projects.cfg") in entry)
    assert recorded[last_registry + 1 :] == [], recorded
    assert _tree(root) == before, "the firing created or changed a file under the kanban root"


def test_a_firing_that_skips_one_project_as_unchanged_and_one_for_its_halt_leads_with_the_idle_reason(
    install,
) -> None:
    root = install["root"]
    halt = _halt_project(root, "alpha")
    stamp = _plant_idle_stamp(root, "beta")

    result = _fire(install, "--agent=coder")

    assert result.returncode == 0, _diagnostic(result)
    assert _stub_runs(install) == [], _diagnostic(result)
    (line,) = _firing_lines(result, "coder")
    assert line.endswith(
        f'done: completed=0 reason="nothing changed since the last idle pass: project beta (idle stamp {stamp}); '
        f'project alpha skipped: HALT present at {halt}"'
    ), line


def _stamp_missing(root: pathlib.Path) -> dict[str, str]:
    _idle_stamp_path(root, "beta").unlink()
    return {}


def _stamp_empty(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", body="")
    return {}


def _stamp_expiry_only(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", body=f"{int(time.time()) + 600}\n")
    return {}


def _stamp_cut_short(root: pathlib.Path) -> dict[str, str]:
    project = root / "projects" / "beta"
    _plant_idle_stamp(root, "beta", body=f"{int(time.time()) + 600}\n{project}\n{root / 'projects.cfg'}")
    return {}


def _stamp_expired(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", expiry=int(time.time()) - 1)
    return {}


def _stamp_expiry_not_digits(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", body=f"soon\n{root / 'projects' / 'beta'}\n")
    return {}


def _stamp_relative_path(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", paths=[root / "projects" / "beta", pathlib.Path("projects.cfg")])
    return {}


def _stamp_missing_path(root: pathlib.Path) -> dict[str, str]:
    _plant_idle_stamp(root, "beta", paths=[root / "projects" / "beta", root / "projects" / "beta" / "gone.md"])
    return {}


def _stamp_path_newer(root: pathlib.Path) -> dict[str, str]:
    stamp = _idle_stamp_path(root, "beta")
    _make_newer(root / "projects.cfg", stamp)
    return {}


def _stamp_path_same_second_as_start(root: pathlib.Path) -> dict[str, str]:
    # The batch dates the stamp one second before its start: a change made in
    # the start's own second, at its very first nanosecond, is newer.
    stamp = _idle_stamp_path(root, "beta")
    start_ns = (int(stamp.stat().st_mtime) + 1) * 1_000_000_000
    os.utime(stamp, ns=(start_ns - 1_000_000_000, start_ns - 1_000_000_000))
    os.utime(root / "projects" / "beta", ns=(start_ns, start_ns))
    return {}


def _stamp_unreadable(root: pathlib.Path) -> dict[str, str]:
    _idle_stamp_path(root, "beta").chmod(0o000)
    return {}


@pytest.mark.parametrize(
    "fault",
    [
        _stamp_missing,
        _stamp_empty,
        _stamp_expiry_only,
        _stamp_cut_short,
        _stamp_expired,
        _stamp_expiry_not_digits,
        _stamp_relative_path,
        _stamp_missing_path,
        _stamp_path_newer,
        _stamp_path_same_second_as_start,
        _stamp_unreadable,
        lambda root: {"IDLE_FULL_PASS_MINUTES": "0"},
        lambda root: {"IDLE_FULL_PASS_MINUTES": "ten"},
    ],
    ids=[
        "missing",
        "empty",
        "expiry-only",
        "cut-short",
        "expired",
        "expiry-not-digits",
        "relative-path",
        "missing-path",
        "path-newer",
        "path-in-the-start-second",
        "unreadable",
        "env-zero",
        "env-bad",
    ],
)
def test_a_stamp_that_does_not_stand_starts_the_batch(install, fault) -> None:
    root = install["root"]
    _plant_idle_stamp(root, "beta")
    extra_env = fault(root)
    if fault is _stamp_unreadable and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    try:
        result = _fire(install, "--agent=coder", extra_env=extra_env or None)
    finally:
        stamp = _idle_stamp_path(root, "beta")
        if stamp.exists():
            stamp.chmod(0o644)

    assert result.returncode == 0, _diagnostic(result)
    assert sorted(_stub_runs(install)) == ["alpha --agent=coder --sleep=0", "beta --agent=coder --sleep=0"], _diagnostic(
        result
    )
    (line,) = _firing_lines(result, "coder")
    assert line.endswith("wake-batch(coder): starting batches"), line


def test_the_pre_check_does_not_read_the_role_queue(install) -> None:
    """A standing stamp is skipped on its own content alone: the pre-check
    never asks for the role's queue, whose state a stamp already implies."""
    root = install["root"]
    queue = root / "projects" / "beta" / "tasks" / "queues" / "coder_backlog.md"
    queue.parent.mkdir(parents=True)
    queue.write_text("# coder backlog\n\n- [x] CODER-20260101-001-done — finished\n", encoding="utf-8")
    _plant_idle_stamp(root, "beta", paths=[root / "projects" / "beta", queue])
    queue.chmod(0o000)
    try:
        result = _fire(install, "--agent=coder")
    finally:
        queue.chmod(0o644)

    assert result.returncode == 0, _diagnostic(result)
    assert _stub_runs(install) == ["alpha --agent=coder --sleep=0"], _diagnostic(result)


def test_a_bug_firing_is_not_skipped_for_a_standing_stamp(install) -> None:
    _plant_idle_stamp(install["root"], "beta", agent="bug")

    result = _fire(install, "--agent=bug")

    assert result.returncode == 0, _diagnostic(result)
    assert sorted(_stub_runs(install)) == ["alpha --agent=bug", "beta --agent=bug"], _diagnostic(result)


def test_a_standing_stamp_skips_its_project_before_the_guard_is_tested(install) -> None:
    """The usage comment's choice: with the guard held and the stamp standing,
    the firing line names the project as unchanged and the guard record is
    left as it was."""
    root = install["root"]
    stamp = _plant_idle_stamp(root, "alpha")
    pid = os.getpid()
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    acquired = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=30)
    held = root / "locks" / "wake-batch-coder-alpha.record"
    held.write_text(
        f"holder=wake-batch\npid={pid}\nop=wake-batch:coder:alpha\ntask=none\n"
        f"acquired_at={acquired.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"pid_start={stat.rsplit(') ', 1)[1].split()[19]}\n"
        f"boot_id={pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()}\n",
        encoding="utf-8",
    )
    before = held.read_text(encoding="utf-8")

    result = _fire(install, "--agent=coder")

    assert result.returncode == 0, _diagnostic(result)
    assert _stub_runs(install) == ["beta --agent=coder --sleep=0"], _diagnostic(result)
    assert "previous firing still running" not in result.stdout, _diagnostic(result)
    (line,) = _firing_lines(result, "coder")
    assert line.endswith(f"project alpha skipped: nothing changed since the last idle pass (idle stamp {stamp})"), line
    assert held.read_text(encoding="utf-8") == before
