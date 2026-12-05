"""
test_halt_after_invoke.py
=========================
Behavioral unit tests for pgai_halt_after_run in
team/scripts/lib/halt_after_invoke.sh -- the shared wrapper the wake loop
and cm/release.sh's ship-time HALT-AFTER spend both call to run the
halt_after evaluator.

The contract under test is the wrapper's errexit behaviour: it returns the
evaluator's exit code and sets PGAI_HALT_AFTER_EXIT / PGAI_HALT_AFTER_OUTPUT,
and it leaves the caller's errexit (set -e) state exactly as it found it.
A caller running under ``set -euo pipefail`` can therefore capture a
not-yet-drained answer and keep running, and a caller that switched errexit
off around the call does not find it switched back on behind its back.

Each test sources the real library under bash and points KANBAN_ROOT at a
throwaway root holding a stub ``halt_after`` package whose ``__main__``
prints one line and exits with a chosen code, so the wrapper's own shell
behaviour is exercised without the real evaluator's drain logic.

The subprocess runs with its working directory set to that throwaway root:
``python3 -m`` puts the working directory first on sys.path, and team/
carries its own ``halt_after`` package that would otherwise shadow the stub.

The wake's own call site is covered here too, with the real evaluator: a
root sentinel run through the wrapper for one project is judged on every
enabled project; _check_halt_after_for_project (wake_project.sh) evaluates
only while it holds the project's repo lock, and not at all on a firing
where another process holds it; and wake_common_run's first pass and retry
pass make no check for a chain that declined on repo-lock contention.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.unit.shell_harness import BashResult, run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"
_LIB = _LIB_DIR / "halt_after_invoke.sh"

_STUB_LINE = "stub evaluator ran"

# Exit codes the evaluator uses for every non-promote answer: not yet
# drained, invalid token, sentinel absent, drained but deferred, a HALT
# already in place.
_NON_PROMOTE_EXIT_CODES = [1, 2, 3, 5, 6]


def _diagnostic(result: BashResult) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _stub_root(tmp_path: pathlib.Path, exit_code: int) -> pathlib.Path:
    """Build a kanban root whose ``python3 -m halt_after`` exits *exit_code*."""
    root = tmp_path / "stub_root"
    package = root / "halt_after"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text(
        f"import sys\nprint({_STUB_LINE!r})\nsys.exit({exit_code})\n",
        encoding="utf-8",
    )
    (root / "projects" / "probe").mkdir(parents=True)
    (root / "projects" / "probe" / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    return root


def _run(tmp_path: pathlib.Path, exit_code: int, body: str) -> tuple[BashResult, pathlib.Path]:
    """Source the library under ``set -euo pipefail`` and run *body*.

    *body* sees the stub root as ``$ROOT`` and its project as ``$PROJ``, and
    reports its observations with ``report`` -- which prints the call's
    captured code, both globals, and the errexit state at that point.
    """
    root = _stub_root(tmp_path, exit_code)
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB}"\n'
        'PROJ="$ROOT/projects/probe"\n'
        "report() {\n"
        '  echo "rc=$1"\n'
        '  echo "exit=$PGAI_HALT_AFTER_EXIT"\n'
        '  echo "output=$PGAI_HALT_AFTER_OUTPUT"\n'
        '  case "$2" in *e*) echo "errexit=on" ;; *) echo "errexit=off" ;; esac\n'
        "}\n"
        f"{body}\n"
        'echo "reached-next-statement"\n'
    )
    result = run_bash(
        tmp_path,
        script,
        extra_env={"KANBAN_ROOT": str(root), "ROOT": str(root)},
        cwd=root,
    )
    return result, root


def _lines(result: BashResult) -> list[str]:
    return result.stdout.splitlines()


@pytest.mark.parametrize("exit_code", _NON_PROMOTE_EXIT_CODES)
def test_run_under_errexit_returns_evaluator_code_and_keeps_errexit_on(tmp_path: pathlib.Path, exit_code: int) -> None:
    """Under set -euo pipefail the call returns the code and the shell runs on.

    The call is a statement of its own (not an ``if`` condition) that
    captures its status with ``|| rc=$?`` -- the shape cm/release.sh's spend
    step uses. The shell must reach the following statements, see the
    evaluator's code both as the return status and in PGAI_HALT_AFTER_EXIT,
    and still have errexit on afterwards.
    """
    result, _ = _run(
        tmp_path,
        exit_code,
        'rc=0\npgai_halt_after_run "$ROOT" "$PROJ" || rc=$?\nflags="$-"\nreport "$rc" "$flags"',
    )
    assert result.returncode == 0, _diagnostic(result)
    lines = _lines(result)
    assert f"rc={exit_code}" in lines, _diagnostic(result)
    assert f"exit={exit_code}" in lines, _diagnostic(result)
    assert f"output={_STUB_LINE}" in lines, _diagnostic(result)
    assert "errexit=on" in lines, _diagnostic(result)
    assert "reached-next-statement" in lines, _diagnostic(result)


@pytest.mark.parametrize("exit_code", _NON_PROMOTE_EXIT_CODES)
def test_run_with_errexit_off_returns_evaluator_code_and_keeps_errexit_off(
    tmp_path: pathlib.Path, exit_code: int
) -> None:
    """A caller that switched errexit off still has it off after the call.

    Starting from set -euo pipefail, the caller turns errexit off and makes
    a plain call with nothing capturing its status. The wrapper must not
    switch errexit back on: if it did, its own non-zero return would end
    the shell at the call and the following statements would never run.
    """
    result, _ = _run(
        tmp_path,
        exit_code,
        'set +e\npgai_halt_after_run "$ROOT" "$PROJ"\nrc=$?\nflags="$-"\nreport "$rc" "$flags"\nset -e',
    )
    assert result.returncode == 0, _diagnostic(result)
    lines = _lines(result)
    assert f"rc={exit_code}" in lines, _diagnostic(result)
    assert f"exit={exit_code}" in lines, _diagnostic(result)
    assert "errexit=off" in lines, _diagnostic(result)
    assert "reached-next-statement" in lines, _diagnostic(result)


def test_run_called_bare_inside_a_condition_checked_function_keeps_running(
    tmp_path: pathlib.Path,
) -> None:
    """The wake loop's shape: a plain call inside a function run from ``if``.

    The checker function calls the wrapper as a statement of its own and
    then returns the captured code; the shell runs it as an ``if``
    condition. A not-yet-drained answer must reach the checker's next
    statement with errexit still on, and the ``if`` must take its else
    branch.
    """
    result, _ = _run(
        tmp_path,
        1,
        "check() {\n"
        '  pgai_halt_after_run "$ROOT" "$PROJ"\n'
        '  local flags="$-"\n'
        '  report "$PGAI_HALT_AFTER_EXIT" "$flags"\n'
        '  return "$PGAI_HALT_AFTER_EXIT"\n'
        "}\n"
        'if check; then echo "branch=promoted"; else echo "branch=not-promoted"; fi',
    )
    assert result.returncode == 0, _diagnostic(result)
    lines = _lines(result)
    assert "rc=1" in lines, _diagnostic(result)
    assert "errexit=on" in lines, _diagnostic(result)
    assert "branch=not-promoted" in lines, _diagnostic(result)
    assert "reached-next-statement" in lines, _diagnostic(result)


def test_run_bare_call_on_promote_returns_zero_and_keeps_errexit_on(
    tmp_path: pathlib.Path,
) -> None:
    """A bare call that promotes (exit 0) under set -euo pipefail runs on.

    The promote answer is the only one a set -e caller may leave uncaptured;
    the wrapper must report 0 in PGAI_HALT_AFTER_EXIT, carry the evaluator's
    output in PGAI_HALT_AFTER_OUTPUT, and leave errexit on.
    """
    result, _ = _run(
        tmp_path,
        0,
        'pgai_halt_after_run "$ROOT" "$PROJ"\nrc=$?\nflags="$-"\nreport "$rc" "$flags"',
    )
    assert result.returncode == 0, _diagnostic(result)
    lines = _lines(result)
    assert "rc=0" in lines, _diagnostic(result)
    assert "exit=0" in lines, _diagnostic(result)
    assert f"output={_STUB_LINE}" in lines, _diagnostic(result)
    assert "errexit=on" in lines, _diagnostic(result)
    assert "reached-next-statement" in lines, _diagnostic(result)


def test_uncaptured_bare_call_under_errexit_ends_the_shell_on_non_promote(
    tmp_path: pathlib.Path,
) -> None:
    """An uncaptured non-zero call under set -euo pipefail ends the script.

    This pins the documented limit of the errexit contract: the wrapper
    leaves errexit alone, so the caller's own set -e acts on its return
    status like any other command. A bare call that gets a not-yet-drained
    answer (exit 1) and captures nothing terminates the shell with status 1
    at that line, and the following statements never run. A set -e caller
    must capture the status (``|| rc=$?``, an ``if`` condition, or its own
    ``set +e`` bracket).
    """
    result, _ = _run(
        tmp_path,
        1,
        'pgai_halt_after_run "$ROOT" "$PROJ"\necho "after-uncaptured-call"',
    )
    assert result.returncode == 1, _diagnostic(result)
    lines = _lines(result)
    assert "after-uncaptured-call" not in lines, _diagnostic(result)
    assert "reached-next-statement" not in lines, _diagnostic(result)


# ---------------------------------------------------------------------------
# The wake's call site, with the real evaluator
# ---------------------------------------------------------------------------

# A process other than the wake that takes the repo lock and keeps it until
# killed; exec keeps the pid its provenance records.
_HOLDER_SCRIPT = r"""#!/usr/bin/env bash
source "$1/lock_provenance.sh"
pgai_lock_acquire "$2" operator "$$" "operator-hold" none _holder_fd || exit 1
printf '%s\n' "$$" > "$3.tmp" && mv "$3.tmp" "$3"
exec sleep 120
"""


def _fleet_root(tmp_path: pathlib.Path, beta_rc: str) -> pathlib.Path:
    """A kanban root with alpha (no RC, v3.0.0 shipped) and beta (RC *beta_rc*)."""
    root = tmp_path / "kanban"
    for name, active_rc, last in (("alpha", "none", "v3.0.0"), ("beta", beta_rc, "none")):
        project = root / "projects" / name
        (project / "tasks").mkdir(parents=True)
        (project / "release-state.md").write_text(
            f"# Release State\n\n## Active RC\n{active_rc}\n\n## Last Released\n{last}\n", encoding="utf-8"
        )
    (root / "projects.cfg").write_text("[project:alpha]\npriority=1\n\n[project:beta]\npriority=2\n", encoding="utf-8")
    (root / "locks").mkdir()
    return root


def _set_active_rc(project: pathlib.Path, active_rc: str) -> None:
    text = project.joinpath("release-state.md").read_text(encoding="utf-8")
    head, _, tail = text.partition("## Active RC\n")
    project.joinpath("release-state.md").write_text(
        head + f"## Active RC\n{active_rc}\n" + tail.split("\n", 1)[1], encoding="utf-8"
    )


def _run_real(tmp_path: pathlib.Path, root: pathlib.Path, body: str) -> BashResult:
    """Run *body* with the wake's HALT-AFTER libraries sourced over *root*."""
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB_DIR / "lock_provenance.sh"}"\n'
        f'source "{_LIB}"\n'
        f'source "{_LIB_DIR / "wake_project.sh"}"\n'
        'log() { echo "LOG: $*"; }\n'
        'pp_project_root() { echo "$KANBAN_ROOT/projects/$1"; }\n'
        'pp_repo_lock_path() { echo "$KANBAN_ROOT/locks/repo-wake-$1.lock"; }\n'
        "AGENT=coder\n"
        f"{body}\n"
    )
    return run_bash(
        tmp_path,
        script,
        extra_env={"KANBAN_ROOT": str(root), "PYTHONPATH": str(_TEAM_DIR)},
        cwd=tmp_path,
        timeout=60,
    )


def test_root_sentinel_run_for_one_project_waits_for_every_project(tmp_path: pathlib.Path) -> None:
    root = _fleet_root(tmp_path, beta_rc="v0.9.0")
    (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    call = 'rc=0\npgai_halt_after_run "$KANBAN_ROOT" "$KANBAN_ROOT/projects/alpha" || rc=$?\necho "rc=$rc"'

    result = _run_real(tmp_path, root, call)

    assert "rc=1" in _lines(result), _diagnostic(result)
    assert not (root / "HALT").exists(), _diagnostic(result)
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n", _diagnostic(result)

    _set_active_rc(root / "projects" / "beta", "none")
    result = _run_real(tmp_path, root, call)

    assert "rc=0" in _lines(result), _diagnostic(result)
    assert (root / "HALT").is_file(), _diagnostic(result)
    assert not (root / "HALT-AFTER").exists()


def test_root_versioned_sentinel_is_not_promoted_before_the_project_releases_the_version(
    tmp_path: pathlib.Path,
) -> None:
    """One project with nothing released and no RC open: a root rc:v9.9.9,
    resolved and run as the wake does, promotes nothing and names the project
    and the version it waits for."""
    root = tmp_path / "kanban"
    project = root / "projects" / "alpha"
    (project / "tasks").mkdir(parents=True)
    (project / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n", encoding="utf-8"
    )
    (root / "projects.cfg").write_text("[project:alpha]\npriority=1\n", encoding="utf-8")
    (root / "HALT-AFTER").write_text("rc:v9.9.9\n", encoding="utf-8")
    call = (
        'proj="$KANBAN_ROOT/projects/alpha"\n'
        'scope="$(pgai_halt_after_resolve_scope_root "$proj" "$KANBAN_ROOT")"\n'
        'rc=0\npgai_halt_after_run "$scope" "$proj" || rc=$?\n'
        'echo "rc=$rc"\nprintf \'%s\\n\' "$PGAI_HALT_AFTER_OUTPUT"'
    )

    result = _run_real(tmp_path, root, call)

    assert "rc=1" in _lines(result), _diagnostic(result)
    assert not (root / "HALT").exists(), _diagnostic(result)
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc:v9.9.9\n", _diagnostic(result)
    assert any("alpha" in line and "waits for v9.9.9" in line for line in _lines(result)), _diagnostic(result)


def _queue_task(project: pathlib.Path, task_id: str, state: str, role: str) -> None:
    task = project / "tasks" / task_id
    task.mkdir(parents=True)
    (task / "status.md").write_text(f"## State\n{state}\n\n## Role\n{role}\n", encoding="utf-8")


_WAKE_CHECK = 'rc=0\n_check_halt_after_for_project alpha || rc=$?\necho "rc=$rc"'


def test_a_latch_whose_sentinel_was_removed_never_promotes_a_later_arm_of_the_same_token(
    tmp_path: pathlib.Path,
) -> None:
    """'coder' drains while an RC is open (latched); the operator removes the
    sentinel by hand; the next firing removes the latch. Once the RC closes,
    re-arming 'coder' by hand with a CODER task queued halts nothing."""
    root = _fleet_root(tmp_path, beta_rc="none")
    alpha = root / "projects" / "alpha"
    _set_active_rc(alpha, "v3.1.0")
    (alpha / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    result = _run_real(tmp_path, root, _WAKE_CHECK)
    assert "rc=5" in _lines(result), _diagnostic(result)
    assert (alpha / "HALT-AFTER.rc-gate").is_file(), _diagnostic(result)

    (alpha / "HALT-AFTER").unlink()
    result = _run_real(tmp_path, root, _WAKE_CHECK)
    assert "rc=3" in _lines(result), _diagnostic(result)
    assert not (alpha / "HALT-AFTER.rc-gate").exists(), _diagnostic(result)
    assert "removed the rc-gate latch" in result.stderr, _diagnostic(result)

    _set_active_rc(alpha, "none")
    _queue_task(alpha, "CODER-20261201-001-queued", "BACKLOG", "CODER")
    (alpha / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    result = _run_real(tmp_path, root, _WAKE_CHECK)

    assert "rc=1" in _lines(result), _diagnostic(result)
    assert not (alpha / "HALT").exists(), _diagnostic(result)
    assert (alpha / "HALT-AFTER").read_text(encoding="utf-8") == "coder\n"


def test_a_latch_whose_sentinel_is_still_armed_is_kept_and_promotes_at_rc_close(tmp_path: pathlib.Path) -> None:
    root = _fleet_root(tmp_path, beta_rc="none")
    alpha = root / "projects" / "alpha"
    _set_active_rc(alpha, "v3.1.0")
    (alpha / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    assert "rc=5" in _lines(_run_real(tmp_path, root, _WAKE_CHECK))

    _queue_task(alpha, "CODER-20261201-001-queued", "BACKLOG", "CODER")
    _set_active_rc(alpha, "none")
    result = _run_real(tmp_path, root, _WAKE_CHECK)

    assert "rc=0" in _lines(result), _diagnostic(result)
    assert (alpha / "HALT").is_file(), _diagnostic(result)
    assert "removed the rc-gate latch" not in result.stderr, _diagnostic(result)


def test_the_resolver_removes_a_root_latch_with_no_root_sentinel(tmp_path: pathlib.Path) -> None:
    root = _fleet_root(tmp_path, beta_rc="none")
    alpha = root / "projects" / "alpha"
    (alpha / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    (root / "HALT-AFTER.rc-gate").write_text("coder\n", encoding="utf-8")
    call = (
        'scope="$(pgai_halt_after_resolve_scope_root "$KANBAN_ROOT/projects/alpha" "$KANBAN_ROOT")"\n'
        'echo "scope=$scope"'
    )

    result = _run_real(tmp_path, root, call)

    assert f"scope={alpha}" in _lines(result), _diagnostic(result)
    assert not (root / "HALT-AFTER.rc-gate").exists(), _diagnostic(result)


def test_wake_check_is_not_made_while_another_process_holds_the_repo_lock(tmp_path: pathlib.Path) -> None:
    """Contended: no evaluation this firing. The next call that takes the lock
    evaluates and promotes, and releases the lock again."""
    import os
    import signal
    import subprocess
    import time

    root = _fleet_root(tmp_path, beta_rc="none")
    project = root / "projects" / "alpha"
    (project / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    holder = tmp_path / "holder.sh"
    holder.write_text(_HOLDER_SCRIPT, encoding="utf-8")
    ready = tmp_path / "holder.pid"
    lock = root / "locks" / "repo-wake-alpha.lock"
    proc = subprocess.Popen(["bash", str(holder), str(_LIB_DIR), str(lock), str(ready)])
    call = 'rc=0\n_check_halt_after_for_project alpha || rc=$?\necho "rc=$rc"'
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        assert ready.exists(), "the contending holder never took the lock"

        result = _run_real(tmp_path, root, call)

        assert "rc=75" in _lines(result), _diagnostic(result)
        assert "HALT-AFTER not evaluated this firing -- repo lock held by" in result.stdout, _diagnostic(result)
        assert not (project / "HALT").exists(), _diagnostic(result)
        assert (project / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n"
    finally:
        os.kill(proc.pid, signal.SIGTERM)
        proc.wait(timeout=30)

    result = _run_real(tmp_path, root, call + '\n_check_halt_after_for_project beta || echo "beta-rc=$?"')

    assert "rc=0" in _lines(result), _diagnostic(result)
    assert (project / "HALT").is_file(), _diagnostic(result)
    assert not (project / "HALT-AFTER").exists()
    assert "beta-rc=3" in _lines(result), "a project with no sentinel is not evaluated"
    assert not lock.exists(), "the check released the lock it took"


def _common_block(begin: str, end: str) -> str:
    text = (_LIB_DIR / "wake_common.sh").read_text(encoding="utf-8")
    start = text.index(begin)
    return text[start : text.index(end, start)]


@pytest.mark.parametrize("chain_rc, checked", [(3, False), (0, True)])
def test_first_pass_checks_halt_after_only_for_a_chain_that_held_the_lock(
    tmp_path: pathlib.Path, chain_rc: int, checked: bool
) -> None:
    block = _common_block('    set +e\n    run_project_chain "$_iter_project"', "  done < <(printf")
    script = (
        "set -uo pipefail\n"
        'log() { echo "LOG: $*"; }\n'
        f"run_project_chain() {{ return {chain_rc}; }}\n"
        '_check_halt_after_for_project() { echo "CHECKED=$1"; return 1; }\n'
        "_CONTENDED_PROJECTS=()\n_iter_project=alpha\n"
        f"{block}\n"
        'echo "CONTENDED=${_CONTENDED_PROJECTS[*]:-}"\n'
    )
    result = run_bash(tmp_path, script)
    lines = _lines(result)
    assert ("CHECKED=alpha" in lines) is checked, _diagnostic(result)
    assert ("CONTENDED=alpha" in lines) is (chain_rc == 3), _diagnostic(result)


@pytest.mark.parametrize("chain_rc, checked", [(3, False), (0, True)])
def test_retry_pass_checks_halt_after_only_for_a_chain_that_held_the_lock(
    tmp_path: pathlib.Path, chain_rc: int, checked: bool
) -> None:
    block = _common_block("  if (( ${#_CONTENDED_PROJECTS[@]} > 0 )); then", "  # --- Lock-starvation guard")
    script = (
        "set -uo pipefail\n"
        f'source "{_LIB_DIR / "wake_task_budget.sh"}"\n'
        "MAX_RUNTIME_SECONDS=0; WAKE_START_EPOCH=$(date +%s)\n"
        'log() { echo "LOG: $*"; }\n'
        "wake_stop_file_present() { return 1; }\n"
        "pp_project_halted() { return 1; }\n"
        'pp_project_root() { echo "/nonexistent/$1"; }\n'
        'pp_tasks_dir() { echo "/nonexistent/$1/tasks"; }\n'
        'pp_repo_lock_path() { echo "/nonexistent/$1.lock"; }\n'
        "pgai_lock_contention_probe_count() { echo 1; }\n"
        f"run_project_chain() {{ return {chain_rc}; }}\n"
        '_check_halt_after_for_project() { echo "CHECKED=$1"; return 1; }\n'
        "AGENT=coder\n_CONTENDED_PROJECTS=(alpha)\n_LOCK_DEFERRED_PROJECTS=()\n"
        f"{block}\n"
        'echo "DEFERRED=${_LOCK_DEFERRED_PROJECTS[*]:-}"\n'
    )
    result = run_bash(tmp_path, script)
    lines = _lines(result)
    assert ("CHECKED=alpha" in lines) is checked, _diagnostic(result)
    assert ("DEFERRED=alpha" in lines) is (chain_rc == 3), _diagnostic(result)
