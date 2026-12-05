"""
Tests for pgai_agent_kanban.reports.process_starts and scripts/measure-starts.sh.

What is locked in:
  - Trace parsing: a clone or execve strace -f split across an
    "<unfinished ...>" and a "resumed" line counts once, where its result
    is; threads (CLONE_THREAD) and failed calls never count; both pid
    prefixes ("123 " and "[pid 123] ") are read; argv words keep strace's
    escapes undone.
  - Python starts are grouped by the module, script or option they ran.
  - Pane targets: WINDOW is an index or a name; a window the census lists
    under two variants resolves to the first in census order on every run
    unless --variant names another; an unknown target, an N/A pane and a
    drill pane with no --project are refused naming the target.
  - The measured environment keeps no PGAI_ variable but the temp root.
  - measure-starts.sh: --help exits 0 and lists every flag; with no strace
    on PATH it exits 3 with one line and starts no Python; a refused target
    exits non-zero naming it; --json carries the counts of a stub pane and
    a stub batch exactly; three halted batches of one sandbox count within
    5% of each other.

Every run uses a throwaway kanban root under tmp_path and an environment
built from an explicit set of names.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.dashboard.window_census import load_census
from pgai_agent_kanban.reports.process_starts import (
    Target,
    TargetRefused,
    count_process_starts,
    executed_programs,
    measured_env,
    pane_target,
    parse_trace,
    python_entry,
    resolve_pane,
    summarise,
)
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.claude_provider_stub import install_claude_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "measure-starts.sh"
_TIMEOUT_S = 240

# ---------------------------------------------------------------------------
# Trace parsing
# ---------------------------------------------------------------------------

_CLONE = "clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7)"
_THREAD_FLAGS = "flags=CLONE_VM|CLONE_FS|CLONE_FILES|CLONE_SIGHAND|CLONE_THREAD|CLONE_SYSVSEM"


@pytest.mark.parametrize(
    ("trace", "starts", "programs"),
    [
        pytest.param(f"100 {_CLONE} = 101\n101 execve(\"/bin/true\", [\"true\"], 0x5 /* 3 vars */) = 0\n", 1,
                     ["/bin/true"], id="whole-calls"),
        pytest.param(
            "100 clone(child_stack=NULL, flags=SIGCHLD <unfinished ...>\n"
            "102 execve(\"/bin/true\", [\"true\"], 0x5 /* 3 vars */ <unfinished ...>\n"
            "100 <... clone resumed>, child_tidptr=0x7) = 102\n"
            "102 <... execve resumed>)           = 0\n",
            1,
            ["/bin/true"],
            id="split-calls-count-once",
        ),
        pytest.param(f"100 clone({_THREAD_FLAGS}, tls=0x1) = 105\n", 0, [], id="thread-not-counted"),
        pytest.param(
            f"100 clone3({{{_THREAD_FLAGS}, exit_signal=0}}, 88 <unfinished ...>\n"
            "100 <... clone3 resumed>) = 106\n",
            0,
            [],
            id="split-thread-not-counted",
        ),
        pytest.param(
            "100 execve(\"/usr/local/bin/git\", [\"git\"], 0x5 /* 3 vars */) = -1 ENOENT (No such file or directory)\n"
            "103 execve(\"/bin/absent\", [\"absent\"], 0x5 <unfinished ...>\n"
            "103 <... execve resumed>)           = -1 ENOENT (No such file or directory)\n",
            0,
            [],
            id="failed-execves-not-counted",
        ),
        pytest.param(
            "[pid   100] clone3({flags=CLONE_VM|CLONE_VFORK, exit_signal=SIGCHLD, stack=0x7, stack_size=0x9000}, 88)"
            " = 107\n[pid   107] execve(\"/usr/bin/ls\", [\"ls\"], 0x5 /* 3 vars */) = 0\n100 vfork() = 108\n"
            "100 fork() = 109\n",
            3,
            ["/usr/bin/ls"],
            id="clone3-vfork-fork-and-bracketed-pids",
        ),
        pytest.param("100 clone(child_stack=NULL, flags=SIGCHLD) = -1 EAGAIN (Resource temporarily unavailable)\n",
                     0, [], id="failed-clone-not-counted"),
        pytest.param(
            "100 wait4(-1,  <unfinished ...>\n101 exit_group(0) = ?\n100 <... wait4 resumed>[{WIFEXITED(s)}], 0, NULL)"
            " = 101\n100 --- SIGCHLD {si_signo=SIGCHLD} ---\n",
            0,
            [],
            id="other-calls-ignored",
        ),
    ],
)
def test_trace_counts_each_successful_process_and_program_once(trace: str, starts: int, programs: list[str]) -> None:
    assert count_process_starts(trace) == starts
    assert executed_programs(trace) == programs


def test_execve_argv_words_are_unescaped_and_a_cut_array_keeps_what_it_shows() -> None:
    trace = (
        '100 execve("/usr/bin/python3", ["python3", "-c", "print(\\"a]b\\")\\n"], 0x5 /* 3 vars */) = 0\n'
        '101 execve("/bin/echo", ["echo", "1", "2"...,  ...], 0x5 /* 3 vars */) = 0\n'
    )
    execs = parse_trace(trace).execs
    assert execs[0].argv == ("python3", "-c", 'print("a]b")\n')
    assert execs[1].argv == ("echo", "1", "2")
    assert [e.program for e in execs] == ["python3", "echo"]


@pytest.mark.parametrize(
    ("argv", "entry"),
    [
        (["python3", "-m", "pgai_agent_kanban.lib.dev_tree", "global"], "pgai_agent_kanban.lib.dev_tree"),
        (["python3", "-I", "-X", "dev", "-mjson.tool"], "json.tool"),
        (["python3", "-Im", "json.tool"], "json.tool"),
        (["python3", "-W", "error", "/opt/k/scripts/lint.py", "--check"], "/opt/k/scripts/lint.py"),
        (["python3", "-c", "import sys"], "-c"),
        (["python3", "--version"], "--version"),
        (["python3", "-V"], "--version"),
        (["python3", "-h"], "--help"),
        (["python3", "-"], "-"),
        (["python3", "-u"], "(interactive)"),
        (["python3"], "(interactive)"),
    ],
)
def test_python_entry_names_the_module_script_or_option(argv: list[str], entry: str) -> None:
    assert python_entry(argv) == entry


def test_summary_ranks_programs_and_groups_python_starts() -> None:
    trace = "".join(
        f'{pid} execve("{path}", [{", ".join(json.dumps(a) for a in argv)}], 0x5 /* 3 vars */) = 0\n'
        for pid, path, argv in [
            (1, "/usr/bin/dirname", ["dirname", "a/b"]),
            (2, "/usr/bin/awk", ["awk", "1"]),
            (3, "/usr/bin/dirname", ["dirname", "c/d"]),
            (4, "/usr/bin/python3.12", ["python3", "--version"]),
            (5, "/home/u/venv/bin/python3", ["python3", "-m", "pkg.mod", "x"]),
            (6, "/usr/bin/python3", ["python3", "-m", "pkg.mod", "y"]),
        ]
    ) + f"0 {_CLONE} = 7\n"
    report = summarise(trace)
    assert report.process_starts == 1
    assert list(report.programs.items()) == [("dirname", 2), ("python3", 2), ("awk", 1), ("python3.12", 1)]
    assert report.programs_total == 6
    assert dict(report.python_starts) == {"pkg.mod": 2, "--version": 1}
    assert report.python_starts_total == 3


# ---------------------------------------------------------------------------
# Pane targets
# ---------------------------------------------------------------------------


def test_window_index_and_name_name_the_same_pane() -> None:
    windows = load_census()
    assert resolve_pane(windows, "3.0") == resolve_pane(windows, "attention.0")


def test_a_window_with_two_variants_takes_the_first_in_census_order_unless_one_is_named() -> None:
    windows = load_census()
    first = [w.variant for w in windows if w.tmux_index == 1][0]
    resolved = {resolve_pane(windows, "1.3")[0].variant for _ in range(3)}
    assert resolved == {first}
    split = resolve_pane(windows, "operator.3", variant="split")
    assert split[0].variant == "split" and split[1].variant == "split"


@pytest.mark.parametrize(
    ("target", "variant", "error"),
    [
        ("99.0", None, "measure_starts.unknown_pane_target"),
        ("nosuchwindow.0", None, "measure_starts.unknown_pane_target"),
        ("3.9", None, "measure_starts.unknown_pane_target"),
        ("3", None, "measure_starts.malformed_pane_target"),
        ("1.0", "nosuchvariant", "measure_starts.unknown_pane_variant"),
    ],
)
def test_a_target_the_census_does_not_name_is_refused_naming_it(target: str, variant: str | None, error: str) -> None:
    with pytest.raises(TargetRefused) as raised:
        resolve_pane(load_census(), target, variant)
    assert raised.value.error == error
    assert target in raised.value.message


def test_a_pane_with_no_standalone_command_is_refused(tmp_path: pathlib.Path) -> None:
    windows = load_census()
    shell = next(p for w in windows for p in w.panes if p.standalone_cmd.startswith("N/A"))
    with pytest.raises(TargetRefused) as raised:
        pane_target(_TEAM_DIR / "scripts", tmp_path, f"{shell.tmux_index}.{shell.pane_seq}", variant=shell.variant
                    if shell.variant != "-" else None, environ={})
    assert raised.value.error == "measure_starts.pane_has_no_command"
    assert f"{shell.tmux_index}.{shell.pane_seq}" in raised.value.message


def test_a_drill_pane_needs_a_project_and_renders_the_one_named(tmp_path: pathlib.Path) -> None:
    windows = load_census()
    drill = next(w for w in windows if any("<name>" in p.standalone_cmd for p in w.panes))
    pane = next(p for p in drill.panes if "<name>" in p.standalone_cmd)
    target = f"{drill.tmux_index}.{pane.pane_seq}"
    with pytest.raises(TargetRefused) as raised:
        pane_target(_TEAM_DIR / "scripts", tmp_path, target, environ={})
    assert raised.value.error == "measure_starts.pane_needs_project"
    resolved = pane_target(_TEAM_DIR / "scripts", tmp_path, target, project="demo", environ={})
    assert "demo" in resolved.argv and str(tmp_path) in resolved.argv
    assert resolved.argv[0] == str(_TEAM_DIR / "scripts" / "dashboard" / pane.script)


def test_the_measured_environment_keeps_no_pgai_variable_but_the_temp_root(tmp_path: pathlib.Path) -> None:
    environ = {
        "PATH": "/usr/bin",
        "PGAI_PROJECT_NAME": "live",
        "PGAI_TASKS_DIR": "/live/tasks",
        "_PGAI_KANBAN_PM_MODE_FROM_CFG": "automatic",
        "KANBAN_ROOT": "/live",
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
    }
    env = measured_env(environ, tmp_path, Target(label="x", argv=("x",), env=(("PGAI_WAKE_BATCH_PROJECT", "demo"),)))
    assert env == {
        "PATH": "/usr/bin",
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path),
        "KANBAN_ROOT": str(tmp_path),
        "PGAI_WAKE_BATCH_PROJECT": "demo",
    }


# ---------------------------------------------------------------------------
# measure-starts.sh
# ---------------------------------------------------------------------------


def _sandbox(tmp_path: pathlib.Path, *, extra_path_dirs: tuple[pathlib.Path, ...] = ()) -> tuple[pathlib.Path, dict]:
    root = tmp_path / "kanban"
    (root / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "scratch").mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=extra_path_dirs,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
        },
    )
    return root, env


def _run(args: list[str], env: dict, cwd: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(_SCRIPT), *args], env=env, cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT_S, check=False
    )


def test_help_exits_zero_and_lists_every_flag(tmp_path: pathlib.Path) -> None:
    _, env = _sandbox(tmp_path)
    result = _run(["--help"], env, tmp_path)
    assert result.returncode == 0, result.stderr
    # The flags the argument loop accepts, read from its case labels.
    accepted = set(re.findall(r"(--[a-z][a-z-]+)(?=[|)])", _SCRIPT.read_text(encoding="utf-8")))
    assert {"--kanban-root", "--batch", "--pane", "--variant", "--project", "--json", "--timeout"} <= accepted
    missing = sorted(flag for flag in accepted if flag not in result.stdout)
    assert missing == [], f"--help does not list {missing}"
    for key in ("process_starts", "programs_total", "programs", "python_starts_total", "python_starts"):
        assert key in result.stdout


def _bin_without_strace(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A bin directory holding only what the script needs before its strace
    check, and a python3 that records each start."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "dirname", "readlink", "realpath", "basename", "cat", "env"):
        real = shutil.which(name, path="/usr/bin:/bin")
        assert real, name
        (bin_dir / name).symlink_to(real)
    record = tmp_path / "python3.starts"
    shim = bin_dir / "python3"
    shim.write_text(f'#!/bin/bash\necho "$*" >> \'{record}\'\nexec \'{sys.executable}\' "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    return bin_dir, record


def test_without_strace_it_exits_3_with_one_line_and_starts_nothing(tmp_path: pathlib.Path) -> None:
    root, env = _sandbox(tmp_path)
    bin_dir, record = _bin_without_strace(tmp_path)
    env["PATH"] = str(bin_dir)
    result = _run(["--kanban-root", str(root), "--batch", "coder", "demo"], env, tmp_path)
    assert result.returncode == 3, result.stderr
    lines = (result.stdout + result.stderr).splitlines()
    assert len(lines) == 1, lines
    assert "strace" in lines[0] and "dnf install -y strace" in lines[0]
    assert not record.exists(), record.read_text(encoding="utf-8")


def test_a_refused_target_exits_non_zero_naming_it(tmp_path: pathlib.Path) -> None:
    require_binary("strace", label="measure-starts")
    root, env = _sandbox(tmp_path)
    result = _run(["--kanban-root", str(root), "--pane", "99.0"], env, tmp_path)
    assert result.returncode == 2, result.stderr
    assert "--pane 99.0" in result.stderr
    assert "error:   measure_starts.unknown_pane_target" in result.stderr


def _stub_scripts(tmp_path: pathlib.Path) -> pathlib.Path:
    """A scripts directory whose pane and wake scripts start known programs."""
    scripts = tmp_path / "scripts"
    (scripts / "dashboard").mkdir(parents=True)
    (scripts / "wake").mkdir()
    pane = scripts / "dashboard" / "attention.sh"
    pane.write_text('#!/bin/bash\n/bin/true\n/bin/true\necho "$@"\n', encoding="utf-8")
    wake = scripts / "wake" / "claude.sh"
    wake.write_text(
        "#!/bin/bash\n"
        'echo "$PGAI_AGENT_KANBAN_ROOT_PATH $PGAI_WAKE_BATCH_PROJECT ${PGAI_PROJECT_NAME:-unset} $*" '
        '> "$KANBAN_ROOT/wake.args"\n'
        "python3 --version >/dev/null\n"
        "python3 -m json.tool --help >/dev/null\n",
        encoding="utf-8",
    )
    pane.chmod(0o755)
    wake.chmod(0o755)
    return scripts


def test_json_carries_the_counts_of_one_pane_run(tmp_path: pathlib.Path) -> None:
    require_binary("strace", label="measure-starts")
    root, env = _sandbox(tmp_path)
    scripts = _stub_scripts(tmp_path)
    result = _run(["--kanban-root", str(root), "--scripts-dir", str(scripts), "--pane", "attention.0", "--json"],
                  env, tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["target"] == "pane 3.0 (attention)"
    assert report["command"] == [str(scripts / "dashboard" / "attention.sh"), "--kanban-root", str(root)]
    assert report["exit_status"] == 0 and report["timed_out"] is False
    assert report["process_starts"] == 2
    assert report["programs"] == {"true": 2, "attention.sh": 1}
    assert report["programs_total"] == 3
    assert report["python_starts_total"] == 0 and report["python_starts"] == {}


def test_json_carries_the_counts_of_one_batch_run_scoped_to_its_project(tmp_path: pathlib.Path) -> None:
    require_binary("strace", label="measure-starts")
    root, env = _sandbox(tmp_path)
    env["PGAI_PROJECT_NAME"] = "live-project"
    scripts = _stub_scripts(tmp_path)
    result = _run(["--kanban-root", str(root), "--scripts-dir", str(scripts), "--batch", "coder", "demo", "--json"],
                  env, tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["target"] == "batch coder demo"
    assert (root / "wake.args").read_text(encoding="utf-8").split() == [str(root), "demo", "unset", "--agent=coder"]
    assert report["python_starts"] == {"--version": 1, "json.tool": 1}
    assert report["programs"]["claude.sh"] == 1
    assert report["process_starts"] == 2


def _halted_root(tmp_path: pathlib.Path) -> tuple[pathlib.Path, dict]:
    bin_dir = tmp_path / "stub-bin"
    install_claude_provider_stub(bin_dir, tmp_path / "stub-control")
    root, env = _sandbox(tmp_path, extra_path_dirs=(bin_dir,))
    for name in ("logs", "locks"):
        (root / name).mkdir()
    shutil.copyfile(_TEAM_DIR.parent / "kanban.cfg_example", root / "kanban.cfg")
    (root / "projects.cfg").write_text("[project:demo]\npriority=1\n", encoding="utf-8")
    (root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    return root, env


def test_three_halted_batches_of_one_sandbox_count_within_five_percent(tmp_path: pathlib.Path) -> None:
    require_binary("strace", label="measure-starts")
    root, env = _halted_root(tmp_path)
    args = ["--kanban-root", str(root), "--batch", "coder", "demo", "--json"]
    # The first batch under a new HALT also records it in the blocked
    # ledger; the three measured runs are the steady state after it.
    first = _run(args, env, tmp_path)
    assert first.returncode == 0, first.stderr
    runs = []
    for _ in range(3):
        result = _run(args, env, tmp_path)
        assert result.returncode == 0, result.stderr
        runs.append(json.loads(result.stdout))
    assert all(run["exit_status"] == 0 for run in runs), runs
    for key in ("process_starts", "programs_total"):
        counts = [run[key] for run in runs]
        assert min(counts) > 0, counts
        assert max(counts) - min(counts) <= 0.05 * max(counts), f"{key}: {counts}"
    assert runs[0]["programs"].get("claude.sh") == 1
    assert runs[0]["python_starts"].get("--version") == 1
