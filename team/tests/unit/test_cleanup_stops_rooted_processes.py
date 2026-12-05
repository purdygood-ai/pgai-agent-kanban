"""
test_cleanup_stops_rooted_processes.py
======================================
cleanup.sh's temp purge removes a directory only after every process whose
working directory is inside it has been stopped, and logs each one
(team/scripts/lib/temp_purge.sh, temp_purge_remove):

  1. A per-project scratch directory with a live process rooted in it: the
     process is stopped (it ignores SIGTERM, so it takes the SIGKILL), the
     directory is removed, and the cleanup log names the process's pid and
     command. The install-wide sweep does the same for an entry of its own.
  2. A process rooted in a scratch directory that has a controlling
     terminal -- an operator's interactive shell -- is never signalled; its
     directory is kept with a log line saying why, and the rest of the
     purge still runs.
  3. --dry-run names the process it would stop and signals and removes
     nothing.
  4. The operator stop file survives the purge: wakeup/stop (the old
     default place) always, and the file [wake] stop_file names wherever it
     sits under an aged listed entry, through both the --temp-only sweep
     and the full run's sweep (temp_purge_sweep); everything else in
     that entry is removed and one log line names the kept file. The
     wakeup/ folder itself is a container and is never removed.
  5. Whichever source gives the stop file -- the default <kanban root>/STOP,
     the key, or STOP_FILE -- a whole cleanup.sh run, --temp-only and the
     full run's sweep leave it, <kanban root>/STOP and wakeup/stop in place.

The purge keeps an entry younger than its age rule, so every fixture entry
the purge should remove is aged two days with touch -d (_age) first. Every
run but test 5's whole run is cleanup.sh --temp-only, or the full run's
sweep, against a sandbox kanban root under
tmp_path with all five root variables set or cleared together
(docs/test-authoring-guidelines.md "Live-install safety"). Each rooted
process carries a marker unique to the test in its argv and is killed in
teardown, pass or fail.
"""

from __future__ import annotations

import fcntl
import os
import pathlib
import re
import subprocess
import termios
import time
import uuid

import pytest

from tests.unit.shell_harness import run_bash

_CLEANUP_SCRIPT = "scripts/cleanup/cleanup.sh"


def _diagnostic(result, extra: str = "") -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n{extra}"


def _sandbox(tmp_path: pathlib.Path) -> tuple[pathlib.Path, dict[str, str]]:
    root = tmp_path / "kanban_root"
    project = root / "projects" / "alpha"
    (project / "tasks").mkdir(parents=True)
    (project / "requirements").mkdir()
    (project / "project.cfg").write_text("[project]\nproject_name = alpha\n", encoding="utf-8")
    (root / "logs" / "agents").mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:alpha]\npriority = 1\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "temp"),
        "PGAI_TASKS_DIR": "",
        "PGAI_PROJECT_ROOT": "",
        "PGAI_PROJECT_NAME": "",
        "HOME": str(home),
        "KILL_GRACE_SECONDS": "2",
        "STOP_FILE": "",
    }
    return root, env


class _Rooted:
    """Processes started with their working directory inside a scratch directory."""

    def __init__(self) -> None:
        self.marker = f"pgai-cleanup-rooted-{uuid.uuid4().hex[:10]}"
        self.procs: list[subprocess.Popen] = []

    def start(self, cwd: pathlib.Path, label: str, *, ignore_term: bool = False, tty: bool = False) -> subprocess.Popen:
        trap = "trap '' TERM; " if ignore_term else ""
        argv = ["bash", "-c", f"{trap}exec -a {self.marker}-{label} sleep 600"]
        if tty:
            primary, secondary = os.openpty()

            def _take_terminal() -> None:
                os.setsid()
                fcntl.ioctl(secondary, termios.TIOCSCTTY, 0)

            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=secondary,
                stdout=secondary,
                stderr=secondary,
                preexec_fn=_take_terminal,
                close_fds=True,
                pass_fds=(secondary,),
            )
            os.close(secondary)
            proc._pgai_primary = primary  # type: ignore[attr-defined]
        else:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        self.procs.append(proc)
        return proc

    def cleanup(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            primary = getattr(proc, "_pgai_primary", None)
            if primary is not None:
                os.close(primary)
        subprocess.run(["pkill", "-KILL", "-f", f"{self.marker}-"], capture_output=True, timeout=10, check=False)


@pytest.fixture
def rooted():
    holder = _Rooted()
    yield holder
    holder.cleanup()


def _wait_started(proc: subprocess.Popen, marker_label: str) -> None:
    """Wait (bounded) until the exec into the marked sleep has happened."""
    for _ in range(50):
        try:
            if marker_label in pathlib.Path(f"/proc/{proc.pid}/cmdline").read_bytes().decode(errors="replace"):
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"process {proc.pid} never became {marker_label}")


def _age(path: pathlib.Path, seconds: float = 2 * 86400) -> None:
    """Set *path* and everything under it *seconds* old, with touch -d."""
    stamp = f"@{int(time.time() - seconds)}"
    subprocess.run(["find", str(path), "-exec", "touch", "-h", "-d", stamp, "{}", "+"], check=True, timeout=30)


def _cleanup_log(root: pathlib.Path) -> str:
    """Every cleanup summary log the run wrote under the sandbox root."""
    logs = sorted(root.rglob("cleanup-*.log"))
    return "\n".join(p.read_text(encoding="utf-8") for p in logs)


def test_a_scratch_dir_is_removed_only_after_its_process_is_stopped(tmp_path, rooted) -> None:
    root, env = _sandbox(tmp_path)
    scratch = root / "temp" / "projects" / "alpha" / "scratch"
    workdir = scratch / "ff"
    workdir.mkdir(parents=True)
    install_wide = root / "temp" / "pgai_tmp.work"
    install_wide.mkdir(parents=True)
    _age(scratch)
    _age(install_wide)
    stubborn = rooted.start(workdir, "stubborn", ignore_term=True)
    plain = rooted.start(install_wide, "plain")
    _wait_started(stubborn, f"{rooted.marker}-stubborn")
    _wait_started(plain, f"{rooted.marker}-plain")

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=env, timeout=60)
    log = _cleanup_log(root)
    detail = _diagnostic(result, f"--- cleanup log ---\n{log}")

    assert result.returncode == 0, detail
    assert stubborn.wait(timeout=10) is not None and plain.wait(timeout=10) is not None, detail
    assert not scratch.exists(), detail
    assert not install_wide.exists(), detail
    stopped = re.search(
        rf"stopped a process running in {re.escape(str(scratch))} before removing it: "
        rf"pid={stubborn.pid} outcome=killed cwd={re.escape(str(workdir))} command={rooted.marker}-stubborn 600",
        log,
    )
    assert stopped, detail
    assert re.search(
        rf"stopped a process running in {re.escape(str(install_wide))} before removing it: "
        rf"pid={plain.pid} outcome=terminated .*command={rooted.marker}-plain 600",
        log,
    ), detail


def test_a_terminal_held_scratch_dir_is_kept_and_its_process_left_alone(tmp_path, rooted) -> None:
    root, env = _sandbox(tmp_path)
    scratch = root / "temp" / "projects" / "alpha" / "scratch"
    scratch.mkdir(parents=True)
    other = root / "temp" / "projects" / "alpha" / "pgai_tmp.other"
    other.mkdir()
    _age(scratch)
    _age(other)
    shell = rooted.start(scratch, "operator-shell", tty=True)
    _wait_started(shell, f"{rooted.marker}-operator-shell")

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=env, timeout=60)
    log = _cleanup_log(root)
    detail = _diagnostic(result, f"--- cleanup log ---\n{log}")

    assert result.returncode == 0, detail
    assert shell.poll() is None, detail
    assert scratch.is_dir(), detail
    assert f"keeping {scratch}: a process running in it was left running" in log, detail
    assert f"pid={shell.pid} outcome=kept" in log, detail
    assert not other.exists(), detail


def test_dry_run_names_the_process_and_touches_nothing(tmp_path, rooted) -> None:
    root, env = _sandbox(tmp_path)
    scratch = root / "temp" / "projects" / "alpha" / "scratch"
    scratch.mkdir(parents=True)
    _age(scratch)
    proc = rooted.start(scratch, "dry")
    _wait_started(proc, f"{rooted.marker}-dry")

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only --dry-run", extra_env=env, timeout=60)
    log = _cleanup_log(root)
    detail = _diagnostic(result, f"--- cleanup log ---\n{log}")

    assert result.returncode == 0, detail
    assert proc.poll() is None, detail
    assert scratch.is_dir(), detail
    assert re.search(
        rf"\[DRY-RUN\] temp purge: would stop a process running in {re.escape(str(scratch))}: "
        rf"pid={proc.pid} outcome=would-stop .*command={rooted.marker}-dry 600",
        log,
    ), detail


def test_the_temp_purge_keeps_the_operator_stop_file_and_purges_the_rest_of_wakeup(tmp_path) -> None:
    root, env = _sandbox(tmp_path)
    wakeup = root / "temp" / "wakeup"
    wakeup.mkdir(parents=True)
    (wakeup / "stop").write_text("", encoding="utf-8")
    (wakeup / "leftover").write_text("x", encoding="utf-8")
    project_wakeup = root / "temp" / "projects" / "alpha" / "wakeup"
    project_wakeup.mkdir(parents=True)
    (project_wakeup / "stop").write_text("", encoding="utf-8")
    (project_wakeup / "leftover").mkdir()
    _age(root / "temp")

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=env, timeout=60)
    log = _cleanup_log(root)
    detail = _diagnostic(result, f"--- cleanup log ---\n{log}")

    assert result.returncode == 0, detail
    for kept in (wakeup, project_wakeup):
        assert (kept / "stop").is_file(), detail
        assert not (kept / "leftover").exists(), detail
        assert f"keeping the operator stop file: {kept / 'stop'}" in log, detail


def test_the_temp_purge_empties_a_wakeup_dir_with_no_stop_file_and_keeps_the_folder(tmp_path) -> None:
    root, env = _sandbox(tmp_path)
    wakeup = root / "temp" / "wakeup"
    wakeup.mkdir(parents=True)
    (wakeup / "leftover").write_text("x", encoding="utf-8")
    _age(wakeup)

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=env, timeout=60)
    log = _cleanup_log(root)

    assert result.returncode == 0, _diagnostic(result, log)
    assert wakeup.is_dir(), _diagnostic(result, log)
    assert not (wakeup / "leftover").exists(), _diagnostic(result, log)


def test_the_temp_purge_removes_the_temp_files_kanban_scripts_leave(tmp_path) -> None:
    root, env = _sandbox(tmp_path)
    temp = root / "temp"
    temp.mkdir(parents=True)
    made = [
        temp / "cm-release-hook.Ab12Cd",
        temp / "tmp_cleanliness_snapshot.Ef34Gh",
        temp / "sentinel_presuite_snapshot.Ij56Kl",
        temp / "listener_presuite_snapshot.Mn78Op",
    ]
    for path in made:
        path.write_text("x", encoding="utf-8")
    foreign = temp / "operator-notes.txt"
    foreign.write_text("keep", encoding="utf-8")
    _age(temp)

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=env, timeout=60)
    log = _cleanup_log(root)
    detail = _diagnostic(result, f"--- cleanup log ---\n{log}")

    assert result.returncode == 0, detail
    assert [path.name for path in made if path.exists()] == [], detail
    assert foreign.exists(), detail


_TEMP_PURGE_LIB = "scripts/lib/temp_purge.sh"

# The full run's temp purge step, the sweep cleanup.sh's Step 6 calls, with
# log and log_action writing to stdout.
_FULL_RUN_SWEEP = f"""
DRY_RUN=false
TEAM_ROOT="$KANBAN_ROOT"
TEMP_ITEMS_PURGED=0
log() {{ echo "$*"; }}
log_action() {{ echo "$*"; }}
source scripts/lib/project_paths.sh
source scripts/lib/temp.sh
source scripts/lib/projects.sh
source {_TEMP_PURGE_LIB}
temp_purge_sweep
echo "temp_purge: $TEMP_PURGE_SUMMARY"
"""


def _run_temp_purge(tmp_path: pathlib.Path, root: pathlib.Path, env: dict[str, str], sweep: str) -> tuple[object, str]:
    """Run one temp sweep -- cleanup.sh --temp-only, the full run's step, or a
    whole cleanup.sh run ("cleanup") -- and return it with its log."""
    if sweep in ("temp-only", "cleanup"):
        flags = " --temp-only" if sweep == "temp-only" else ""
        result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT}{flags}", extra_env=env, timeout=60)
        return result, _cleanup_log(root)
    result = run_bash(tmp_path, _FULL_RUN_SWEEP, extra_env=env, timeout=60)
    return result, result.stdout


@pytest.mark.parametrize("sweep", ["temp-only", "full-run"])
@pytest.mark.parametrize("stop_file", ["scratch/stop", "wakeup/hold", "scratch/nested/deeper/stop"])
def test_the_temp_purge_keeps_the_configured_stop_file(tmp_path, sweep: str, stop_file: str) -> None:
    root, env = _sandbox(tmp_path)
    temp = root / "temp"
    stop = temp / stop_file
    stop.parent.mkdir(parents=True)
    stop.write_text("", encoding="utf-8")
    junk = stop.parent / "junk"
    junk.write_text("x", encoding="utf-8")
    other = temp / "pgai_tmp.other"
    other.write_text("x", encoding="utf-8")
    foreign = temp / "operator-notes.txt"
    foreign.write_text("keep", encoding="utf-8")
    (root / "kanban.cfg").write_text(f"[wake]\nstop_file = {stop}\n", encoding="utf-8")
    _age(temp)

    result, log = _run_temp_purge(tmp_path, root, env, sweep)
    detail = _diagnostic(result, f"--- log ---\n{log}")

    assert result.returncode == 0, detail
    assert stop.is_file(), detail
    assert not junk.exists() and not other.exists(), detail
    assert foreign.exists(), detail
    assert log.count(f"keeping the operator stop file: {stop}") == 1, detail


@pytest.mark.parametrize("sweep", ["temp-only", "full-run"])
def test_the_temp_purge_without_a_stop_file_key_keeps_only_wakeup_stop(tmp_path, sweep: str) -> None:
    root, env = _sandbox(tmp_path)
    temp = root / "temp"
    (temp / "wakeup").mkdir(parents=True)
    (temp / "wakeup" / "stop").write_text("", encoding="utf-8")
    (temp / "wakeup" / "leftover").write_text("x", encoding="utf-8")
    (temp / "scratch").mkdir()
    (temp / "scratch" / "stop").write_text("", encoding="utf-8")
    _age(temp)

    result, log = _run_temp_purge(tmp_path, root, env, sweep)
    detail = _diagnostic(result, f"--- log ---\n{log}")

    assert result.returncode == 0, detail
    assert (temp / "wakeup" / "stop").is_file(), detail
    assert not (temp / "wakeup" / "leftover").exists(), detail
    assert not (temp / "scratch").exists(), detail
    assert log.count("keeping the operator stop file:") == 1, detail


@pytest.mark.parametrize("sweep", ["temp-only", "full-run", "cleanup"])
@pytest.mark.parametrize("source", ["default", "key", "environment"])
def test_every_stop_file_place_survives_cleanup_whatever_gives_the_stop_file(
    tmp_path, sweep: str, source: str
) -> None:
    root, env = _sandbox(tmp_path)
    temp = root / "temp"
    new_place = root / "STOP"
    old_place = temp / "wakeup" / "stop"
    third = temp / "scratch" / "stop"
    for stop in (new_place, old_place, third):
        stop.parent.mkdir(parents=True, exist_ok=True)
        stop.write_text("", encoding="utf-8")
    junk = temp / "scratch" / "junk"
    junk.write_text("x", encoding="utf-8")
    if source == "key":
        (root / "kanban.cfg").write_text(f"[wake]\nstop_file = {third}\n", encoding="utf-8")
    elif source == "environment":
        env["STOP_FILE"] = str(third)
    # A whole run reads the release state before its first step.
    release_state = "## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"
    for folder in (root, root / "projects" / "alpha"):
        (folder / "release-state.md").write_text(release_state, encoding="utf-8")
    _age(temp)

    result, log = _run_temp_purge(tmp_path, root, env, sweep)
    detail = _diagnostic(result, f"--- log ---\n{log}")

    assert result.returncode == 0, detail
    assert new_place.is_file(), detail
    assert old_place.is_file(), detail
    assert not junk.exists(), detail
    # The third path is a stop file only when the key or STOP_FILE names it.
    assert third.is_file() == (source != "default"), detail
