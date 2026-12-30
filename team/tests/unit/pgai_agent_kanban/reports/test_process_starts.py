"""Tests of team/pgai_agent_kanban/reports/process_starts.py: what one batch or one pane starts, counted."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.dashboard.window_census import Pane, Window
from pgai_agent_kanban.reports.process_starts import batch_target, measure, pane_target, summarise
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

# What `strace -f -e trace=process -o FILE` writes. Four processes are made: 101, 102, 104 and 105.
# Not counted: a program looked for in the wrong folder, a thread (103), a fork that failed.
TRACE = """\
100 execve("/srv/scripts/wake/claude.sh", ["/srv/scripts/wake/claude.sh", "--agent=coder"], 0x7ffd0 /* 9 vars */) = 0
100 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7f0) = 101
101 execve("/usr/local/bin/git", ["git", "status"], 0x55d0 /* 9 vars */) = -1 ENOENT (No such file or directory)
101 execve("/usr/bin/git", ["git", "status"], 0x55d0 /* 9 vars */) = 0
101 exit_group(0)                     = ?
101 +++ exited with 0 +++
100 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD <unfinished ...>
102 execve("/usr/bin/python3", ["python3", "-m", "demo.first", "--all"], 0x55d0 /* 9 vars */ <unfinished ...>
100 <... clone resumed>, child_tidptr=0x7f0) = 102
102 <... execve resumed>)             = 0
102 clone3({flags=CLONE_VM|CLONE_FS|CLONE_FILES|CLONE_SIGHAND|CLONE_THREAD, stack=0x7f1, stack_size=0x7f}, 88) = 103
100 vfork()                           = 104
104 execve("/usr/bin/python3.12", ["python3.12", "tools/second.py", "-m", "x"], 0x55d0 /* 9 vars */) = 0
104 execve("/usr/bin/python3", ["python3", "-c", "print(1)"], 0x55d0 /* 9 vars */) = 0
100 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7f0) = 105
105 exit_group(0)                     = ?
100 clone(child_stack=NULL, flags=SIGCHLD) = -1 EAGAIN (Resource temporarily unavailable)
"""
PROGRAMS = {"claude.sh": 1, "git": 1, "python3": 2, "python3.12": 1}
PYTHON_STARTS = {"demo.first": 1, "tools/second.py": 1, "-c": 1}


@pytest.mark.rule("COMMON-10")
def test_the_counts_leave_out_threads_and_what_did_not_start():
    report = summarise(TRACE)

    assert report.process_starts == 4
    assert report.programs == PROGRAMS
    assert report.python_starts == PYTHON_STARTS


# The measured script. The counts reported for it are those of TRACE, which the stand-in for strace writes.
MEASURED = """\
#!/bin/bash
python3 -m demo.first "${PGAI_WAKE_BATCH_PROJECT:-no-batch}" "$@"
exit 4
"""

# A stand-in for strace: it writes TRACE to the file named by -o and becomes the command after --.
TRACER = f"""\
while [ "$1" != -- ]; do
  [ "$1" = -o ] && trace=$2
  shift
done
shift
printf '%s' {shlex.quote(TRACE)} > "$trace"
exec "$@"
"""


@pytest.mark.rule("COMMON-10")
@pytest.mark.parametrize("kind", ["batch", "pane"])
def test_one_batch_or_pane_is_run_once_and_its_starts_are_reported(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, recording_shims, kind: str
):
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path / "temp"))
    root = tmp_path / "kanban"
    (root / "projects/demo").mkdir(parents=True)
    scripts = tmp_path / "scripts"
    script = scripts / ("wake/claude.sh" if kind == "batch" else "dashboard/show.sh")
    script.parent.mkdir(parents=True)
    script.write_text(MEASURED, encoding="utf-8")
    script.chmod(0o755)
    python = recording_shims.add("python3")
    tracer = recording_shims.add("strace", body=TRACER)
    if kind == "batch":
        target = batch_target(scripts, root, "coder", "demo")
        arguments = ["demo", "--agent=coder"]
    else:
        pane = Pane(7, "-", 0, "Top", "show.sh", "show.sh --kanban-root $PGAI_AGENT_KANBAN_ROOT_PATH")
        target = pane_target(scripts, root, "7.0", windows=[Window(7, "demo", "-", 1, (pane,))])
        arguments = ["no-batch", "--kanban-root", str(root)]

    report = measure(
        target,
        strace=str(tracer.path),
        kanban_root=root,
        environ=build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[recording_shims.bin_dir]),
        timeout=8,
    ).as_json()

    (traced,) = tracer.calls
    assert {"-f", "trace=process"} <= set(traced)  # children are followed, and their starts recorded
    assert python.calls == [["-m", "demo.first", *arguments]]
    assert (report["exit_status"], report["timed_out"]) == (4, False)
    assert report["process_starts"] == 4
    assert (report["programs_total"], report["programs"]) == (5, PROGRAMS)
    assert (report["python_starts_total"], report["python_starts"]) == (3, PYTHON_STARTS)
