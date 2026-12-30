"""Tests of ``pgai_agent_kanban/lib/process_reap.py``: what a scan says it could not read, and whom it never signals."""

from __future__ import annotations

import dataclasses
import errno
import os
import pathlib

import pytest

from pgai_agent_kanban.lib import process_reap

RUN = "PGAI_AGENT_RUN_ID=CODER-20260115-001-task.1.1.1"


@pytest.fixture
def proc(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A folder in ``/proc``'s place, not made yet."""
    folder = tmp_path / "proc"
    monkeypatch.setattr(process_reap, "_PROC", folder)
    return folder


@pytest.mark.rule("DISP-07")
@pytest.mark.parametrize(
    ("code", "reported"),
    [
        pytest.param(errno.EACCES, True, id="not-permitted"),
        pytest.param(errno.ENOENT, False, id="exited-before-the-read"),
        pytest.param(errno.ESRCH, False, id="exited-during-the-read"),
    ],
)
def test_a_proc_read_that_fails_is_reported_unless_the_process_has_exited(
    proc, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code, reported
):
    entry = proc / "4242"
    entry.mkdir(parents=True)
    (entry / "environ").write_text(f"{RUN}\0", encoding="utf-8")
    read_text = pathlib.Path.read_text

    def failing(path: pathlib.Path, *args: object, **kwargs: object) -> str:
        if path == entry / "stat":
            raise OSError(code, os.strerror(code), str(path))
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", failing)
    process_reap.main(["--env", RUN, "--grace", "0"])

    out, err = capsys.readouterr()
    assert out == ""
    if reported:
        assert "EACCES" in err
        assert str(entry / "stat") in err
    else:
        assert err == ""


@pytest.mark.rule("DISP-07")
def test_a_proc_that_cannot_be_listed_is_not_a_clean_reap(proc, capsys: pytest.CaptureFixture[str]):
    assert process_reap.main(["--env", RUN, "--grace", "0"]) == 4

    assert str(proc) in capsys.readouterr().err


@pytest.mark.rule("DISP-07")
def test_a_process_that_got_the_pid_of_one_that_exited_is_not_signaled(monkeypatch: pytest.MonkeyPatch, process_holder):
    holder = process_holder.start()
    start_time = pathlib.Path(f"/proc/{holder.pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[19]
    holding = process_reap.ProcessRecord(holder.pid, start_time, "cat", "/", False)
    exited = dataclasses.replace(holding, start_time=str(int(start_time) - 1))
    signaled = []

    with monkeypatch.context() as patched:
        patched.setattr(os, "kill", lambda pid, _signum: signaled.append(pid))
        process_reap.stop([exited], 0)
        assert signaled == []
        process_reap.stop([holding], 0)

    assert set(signaled) == {holder.pid}


def _fake_process(proc: pathlib.Path, pid: int, *argv: str) -> None:
    """A ``/proc/<pid>`` entry of a running process started as *argv*."""
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(b"".join(arg.encode() + b"\0" for arg in argv))
    (entry / "stat").write_text(f"{pid} (x) S 1 " + " ".join(["0"] * 17) + " 77 0\n", encoding="utf-8")


@pytest.mark.rule("TEST-10")
def test_a_command_line_scan_takes_only_a_process_that_names_a_path_in_the_folder(proc, tmp_path: pathlib.Path):
    folder = tmp_path / "test-runs" / "run.abc"
    folder.mkdir(parents=True)
    _fake_process(proc, 101, "bash", f"{folder}/loop.sh")
    _fake_process(proc, 102, "python3", f"--basetemp={folder}/pytest")
    _fake_process(proc, 103, "sleep", "300")
    _fake_process(proc, 104, "bash", f"{folder}-2/loop.sh")
    _fake_process(proc, 105, "loop.sh", "--name", folder.name)

    assert [record.pid for record in process_reap.find_by_cmdline(folder)] == [101, 102]


@pytest.mark.rule("DISP-07")
@pytest.mark.parametrize(
    ("restarts", "scans", "outcomes", "exit_code"),
    [
        pytest.param(False, 1, [], 0, id="nothing-left"),
        pytest.param(True, 4, ["terminated"] * 3 + ["left-running"], 3, id="restarts-each-time-it-is-stopped"),
    ],
)
def test_a_run_reap_scans_again_after_a_stop_for_at_most_three_rounds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], restarts, scans, outcomes, exit_code
):
    made = []

    def scan(_entry: str) -> list[process_reap.ProcessRecord]:
        made.append(process_reap.ProcessRecord(100 + len(made), "1", "worker", "/", False))
        return made[-1:] if restarts else []

    monkeypatch.setattr(process_reap, "find_by_env", scan)
    monkeypatch.setattr(process_reap, "stop", lambda records, _grace: [(r, "terminated") for r in records])

    assert process_reap.main(["--env", RUN, "--grace", "0"]) == exit_code

    assert len(made) == scans
    printed = capsys.readouterr().out.splitlines()
    assert [line.split()[1].removeprefix("outcome=") for line in printed] == outcomes
