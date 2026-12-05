"""
test_overwatch_repair_halt_marker.py
====================================
The project HALT overwatch_halt_first_fix creates names its creator, so a
HALT left by a sweep that was killed mid-repair can be told apart from an
operator's:

  1. While a repair runs, the HALT carries the creator marker naming this
     shell's pid and start time; it is removed when the repair ends.
  2. The next sweep removes a repair HALT whose creator is gone and logs
     the removal; the project's fixes then run instead of being deferred.
  3. A repair HALT whose creator still runs is left in place.
  4. An operator HALT -- empty, free text, or one that merely mentions the
     marker word -- is never removed, by the sweep or by the protocol.
  5. The repair's own cleanup removes the HALT only while it is still this
     repair's HALT exactly as written: one that replaced it, or one the
     operator touched or edited during the repair, stays, and the bash and
     Python cleanups agree on which.
  6. The repair HALT is created exclusively: a HALT that appears between
     the repair's test and its write defers the repair and is left as it is,
     on both sides.
  7. The deferral's remedy runs as printed under a kanban root whose path
     holds a space, and reads as before under one without.

Every kanban root is a throwaway directory under tmp_path; the sweep runs
with --only leaked-listeners, which touches nothing in these fixtures.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import textwrap

import pytest

from tests.unit.shell_harness import printed_remedy, run_bash, run_printed_remedy

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PROTOCOL = "scripts/lib/overwatch_protocol.sh"
_SWEEP = _TEAM_DIR / "scripts" / "overwatch-sweep.sh"
_PROJECT = "halt-fixture"


def _root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    proj = root / "projects" / _PROJECT
    (proj / "overwatch" / "backups").mkdir(parents=True)
    (root / "tmp").mkdir()
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority = 1\n", encoding="utf-8")
    (root / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    (proj / "project.cfg").write_text(f"[project]\nproject_name = {_PROJECT}\n", encoding="utf-8")
    return root


def _env(root: pathlib.Path) -> dict:
    return {
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        "OVERWATCH_PROJECT": _PROJECT,
    }


def _halt(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "HALT"


def _actions(root: pathlib.Path) -> str:
    log = root / "projects" / _PROJECT / "overwatch" / "actions.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _start_time(pid: int) -> str:
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return stat.rsplit(") ", 1)[1].split()[19]


def _marker(pid: int, start: str) -> str:
    return (
        "# HALT created by OVERWATCH while it repairs this project (fix_fn); removed when the repair ends.\n"
        f"# overwatch-repair-halt: pid={pid} start={start} fn=fix_fn at=2026-01-01T00:00:00Z\n"
    )


def _sweep(tmp_path: pathlib.Path, root: pathlib.Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME", "OVERWATCH_LEAKED_LISTENER_SCAN"):
        env.pop(name, None)
    env.update(_env(root))
    return subprocess.run(
        ["bash", str(_SWEEP), "--only", "leaked-listeners"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
    )


@pytest.fixture
def sleeper():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait(timeout=10)


def test_repair_halt_names_its_creator_and_is_removed_after_the_repair(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    seen = tmp_path / "halt-during-repair.txt"
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        fix_fn() {{ cat "{_halt(root)}" > "{seen}"; echo "PID=$$"; }}
        overwatch_halt_first_fix fix_fn
    """)
    result = run_bash(tmp_path, script, extra_env=_env(root), timeout=60)

    assert result.returncode == 0, result.stderr
    pid = result.stdout.split("PID=")[1].split()[0]
    text = seen.read_text(encoding="utf-8")
    assert f"# overwatch-repair-halt: pid={pid} start=" in text, text
    assert " fn=fix_fn at=" in text
    assert not _halt(root).exists(), "the repair's own HALT outlived it"


def test_next_sweep_removes_a_repair_halt_whose_creator_is_gone(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    start = _start_time(dead.pid) if pathlib.Path(f"/proc/{dead.pid}").exists() else "1"
    dead.wait(timeout=10)
    _halt(root).write_text(_marker(dead.pid, start), encoding="utf-8")

    result = _sweep(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert not _halt(root).exists(), result.stderr
    assert "stale-repair-halt-removed" in _actions(root)
    assert "fixes deferred" not in result.stderr, "the removed HALT still deferred the sweep's fixes"


def test_a_live_repairs_halt_is_left_in_place(tmp_path: pathlib.Path, sleeper) -> None:
    root = _root(tmp_path)
    _halt(root).write_text(_marker(sleeper.pid, _start_time(sleeper.pid)), encoding="utf-8")
    before = _halt(root).read_bytes()

    result = _sweep(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert _halt(root).read_bytes() == before
    assert "stale-repair-halt-removed" not in _actions(root)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "# operator: stopped for maintenance\n",
        "# overwatch-repair-halt: copied by hand, no fields\n",
        "keep stopped; see # overwatch-repair-halt: pid=1 start=1 fn=x at=2026-01-01T00:00:00Z\n",
    ],
    ids=["empty", "operator-text", "marker-word-only", "marker-not-at-line-start"],
)
def test_an_operator_halt_is_never_removed(tmp_path: pathlib.Path, text: str) -> None:
    root = _root(tmp_path)
    _halt(root).write_text(text, encoding="utf-8")

    result = _sweep(tmp_path, root)

    assert result.returncode == 0, result.stderr
    assert _halt(root).read_text(encoding="utf-8") == text
    assert "stale-repair-halt-removed" not in _actions(root)

    script = textwrap.dedent(f"""\
        set -uo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        fix_fn() {{ echo FIX-RAN; }}
        overwatch_halt_first_fix fix_fn
        echo "RC=$?"
    """)
    fix = run_bash(tmp_path, script, extra_env=_env(root), timeout=60)
    assert "RC=5" in fix.stdout and "FIX-RAN" not in fix.stdout, fix.stderr
    assert _halt(root).read_text(encoding="utf-8") == text


def test_an_empty_operator_halt_that_replaced_the_repair_halt_survives_the_cleanup(tmp_path: pathlib.Path) -> None:
    """unhalt.sh then halt.sh during a repair leaves an empty HALT with no
    operator mark; it is not the repair's own HALT, so the cleanup keeps it."""
    root = _root(tmp_path)
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        fix_fn() {{ : > "{_halt(root)}"; }}
        overwatch_halt_first_fix fix_fn
    """)
    result = run_bash(tmp_path, script, extra_env=_env(root), timeout=60)

    assert result.returncode == 0, result.stderr
    assert _halt(root).is_file() and _halt(root).read_text(encoding="utf-8") == ""
    assert "no longer carries this repair's marker" in result.stderr


#: What the fix does to the repair HALT while it runs: None leaves it alone,
#: "touch" touches it, and text replaces it; @PID@ is the repairing process's
#: own pid on each side (the bash shell's $$, the Python process's).
_REPLACEMENT_HALTS = {
    "untouched": None,
    "touched": "touch",
    "own-marker": (
        "# HALT created by OVERWATCH while it repairs this project (fix_fn); removed when the repair ends.\n"
        "# overwatch-repair-halt: pid=@PID@ start=1 fn=fix_fn at=2026-01-01T00:00:00Z\n"
    ),
    "another-invocations-marker": (
        "# HALT created by OVERWATCH while it repairs this project (fix_fn); removed when the repair ends.\n"
        "# overwatch-repair-halt: pid=1 start=1 fn=fix_fn at=2026-01-01T00:00:00Z\n"
    ),
    "no-marker": "",
}


def test_the_bash_and_python_repair_cleanups_keep_and_remove_the_same_halts(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both cleanups remove the HALT only while it is the repairing process's
    own HALT as written: untouched removed; touched, rewritten with its own
    marker, another invocation's marker and no marker kept."""
    from pgai_agent_kanban.overwatch import halt_first

    for name in ("HALT_OVERWATCH", "OVERWATCH_LOCK_WAIT_SECONDS", "PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT"):
        monkeypatch.delenv(name, raising=False)
    outcomes: dict[str, dict[str, bool]] = {"bash": {}, "python": {}}
    for case, body in _REPLACEMENT_HALTS.items():
        bash_box = tmp_path / f"bash-{case}"
        bash_box.mkdir()
        root = _root(bash_box)
        template = bash_box / "replacement"
        if body is None:
            bash_fix = ":"
        elif body == "touch":
            bash_fix = f'touch "{_halt(root)}"'
        else:
            template.write_text(body, encoding="utf-8")
            bash_fix = f'sed "s/@PID@/$$/" "{template}" > "{_halt(root)}"'
        script = textwrap.dedent(f"""\
            set -euo pipefail
            source {_PROTOCOL}
            overwatch_log_action() {{ :; }}
            fix_fn() {{ {bash_fix}; }}
            overwatch_halt_first_fix fix_fn
        """)
        result = run_bash(bash_box, script, extra_env=_env(root), timeout=60)
        assert result.returncode == 0, result.stderr
        outcomes["bash"][case] = _halt(root).exists()
        if case == "touched":
            assert "so it is now the operator's" in result.stderr, result.stderr

        py_box = tmp_path / f"python-{case}"
        py_box.mkdir()
        root = _root(py_box)
        halt = _halt(root)

        def py_fix(halt: pathlib.Path = halt, body: str | None = body) -> None:
            if body == "touch":
                os.utime(halt)
            elif body is not None:
                halt.write_text(body.replace("@PID@", str(os.getpid())), encoding="utf-8")

        envelope = halt_first.run_halt_first(root, _PROJECT, py_fix, op="fix_fn", env={})
        assert envelope.ran, envelope
        outcomes["python"][case] = halt.exists()

    expected = {
        "untouched": False,
        "touched": True,
        "own-marker": True,
        "another-invocations-marker": True,
        "no-marker": True,
    }
    assert outcomes["bash"] == expected
    assert outcomes["python"] == outcomes["bash"]


def test_a_halt_touched_during_a_one_second_repair_is_kept_as_the_operators(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        fix_fn() {{ touch "{_halt(root)}"; sleep 1; }}
        overwatch_halt_first_fix fix_fn
    """)
    result = run_bash(tmp_path, script, extra_env=_env(root), timeout=60)

    assert result.returncode == 0, result.stderr
    assert _halt(root).is_file(), result.stderr
    assert (
        f"HALT at {_halt(root)} kept: its modification time or content changed during the repair, "
        "so it is now the operator's"
    ) in result.stderr


_OPERATOR_HALT = "# operator: stopped while OVERWATCH was about to repair\n"


def test_a_halt_created_between_the_test_and_the_write_defers_the_repair(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture's hook creates the operator's HALT inside the repair's
    write, after its test found none: both sides defer, run nothing and
    leave the operator's HALT byte for byte."""
    from pgai_agent_kanban.overwatch import halt_first

    for name in ("HALT_OVERWATCH", "OVERWATCH_LOCK_WAIT_SECONDS", "PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT"):
        monkeypatch.delenv(name, raising=False)
    bash_box = tmp_path / "bash"
    bash_box.mkdir()
    root = _root(bash_box)
    operator_halt = bash_box / "operator-halt"
    operator_halt.write_text(_OPERATOR_HALT, encoding="utf-8")
    script = textwrap.dedent(f"""\
        set -uo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        _overwatch_proc_start_time() {{ [[ -e "{_halt(root)}" ]] || cp "{operator_halt}" "{_halt(root)}"; echo 1; }}
        fix_fn() {{ echo FIX-RAN; }}
        overwatch_halt_first_fix fix_fn
        echo "RC=$?"
    """)
    result = run_bash(bash_box, script, extra_env=_env(root), timeout=60)

    assert "RC=5" in result.stdout and "FIX-RAN" not in result.stdout, result.stdout + result.stderr
    assert _halt(root).read_text(encoding="utf-8") == _OPERATOR_HALT

    py_box = tmp_path / "python"
    py_box.mkdir()
    root = _root(py_box)
    halt = _halt(root)

    def hook(_pid: str) -> str:
        if not halt.exists():
            halt.write_text(_OPERATOR_HALT, encoding="utf-8")
        return "1"

    monkeypatch.setattr(halt_first, "_proc_start_time", hook)
    ran: list[bool] = []
    envelope = halt_first.run_halt_first(root, _PROJECT, lambda: ran.append(True), op="fix_fn", env={})

    assert envelope.status == halt_first.STATUS_DEFERRED_HALT and not ran, envelope
    assert halt.read_text(encoding="utf-8") == _OPERATOR_HALT


@pytest.mark.parametrize("root_dir", ["plain", "sp ace/k 3"])
def test_the_deferral_remedy_runs_as_printed_whatever_the_root_path_holds(
    tmp_path: pathlib.Path, root_dir: str
) -> None:
    base = tmp_path / root_dir
    base.mkdir(parents=True)
    root = _root(base)
    _halt(root).write_text(_OPERATOR_HALT, encoding="utf-8")
    script = textwrap.dedent(f"""\
        source {_PROTOCOL}
        overwatch_log_action() {{ :; }}
        fix_fn() {{ :; }}
        overwatch_halt_first_fix fix_fn
    """)
    result = run_bash(tmp_path, script, extra_env=_env(root), timeout=60)
    assert result.returncode == 5, result.stderr

    if " " not in root_dir:
        assert printed_remedy(result.stderr, "overwatch.fix_deferred_halt_present") == f"cat {_halt(root)}"
    ran = run_printed_remedy(tmp_path, result.stderr, "overwatch.fix_deferred_halt_present")
    assert ran.returncode == 0 and "No such file or directory" not in ran.stderr, ran.stderr
    assert ran.stdout == _OPERATOR_HALT
