"""Tests of team/scripts/lib/overwatch_protocol.sh: the HALT a bash repair writes and removes."""

from __future__ import annotations

import json
import pathlib
import subprocess

import pytest

from pgai_agent_kanban.ops.locks import acquire_lock, repo_lock_path
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]


def _env(tmp_path: pathlib.Path, root: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "OVERWATCH_PROJECT": "project-a",
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )


def _repair(body: str) -> str:
    """A script that runs *body* as one repair of project-a."""
    return (
        "set -uo pipefail; source scripts/lib/overwatch_protocol.sh; "
        'HALT_FILE="$KANBAN_ROOT/projects/project-a/HALT"; '
        f"repair_step() {{ {body}; }}; overwatch_halt_first_fix repair_step"
    )


def _halts(root: pathlib.Path) -> list[str]:
    return [path.relative_to(root).as_posix() for path in root.rglob("HALT")]


@pytest.mark.rule("HALT-05")
def test_a_bash_repair_halts_its_own_project_only_and_names_itself(tmp_path, two_project_root):
    body = 'cat "$HALT_FILE"; [[ ! -e "$KANBAN_ROOT/HALT" && ! -e "$KANBAN_ROOT/projects/project-b/HALT" ]]'

    result = run_bash(tmp_path, _repair(body), base_env=_env(tmp_path, two_project_root))

    assert result.returncode == 0, result.stderr
    header = result.stdout.splitlines()
    assert "# halt-writer: overwatch-repair" in header
    assert any(line.startswith("# halt-reason: ") and "repair_step" in line for line in header)
    assert _halts(two_project_root) == []


@pytest.mark.rule("HALT-04")
@pytest.mark.parametrize("act", ['touch "$HALT_FILE"', 'echo "# keep" >> "$HALT_FILE"'], ids=["touched", "edited"])
def test_a_halt_the_operator_touched_or_edited_during_a_bash_repair_is_kept(tmp_path, two_project_root, act):
    result = run_bash(tmp_path, _repair(act), base_env=_env(tmp_path, two_project_root))

    assert result.returncode == 0, result.stderr
    assert _halts(two_project_root) == ["projects/project-a/HALT"]


@pytest.mark.rule("HALT-04")
def test_a_halt_cm_writes_during_a_bash_repair_is_kept_as_cm_wrote_it(tmp_path, two_project_root):
    written = tmp_path / "cm-halt"
    written.write_text(
        "# HALT created by CM at 2026-01-15T12:00:00Z\n# halt-writer: cm-release\n# halt-reason: tester blocked\n",
        encoding="utf-8",
    )

    result = run_bash(tmp_path, _repair(f'cp {written} "$HALT_FILE"'), base_env=_env(tmp_path, two_project_root))

    assert result.returncode == 0, result.stderr
    assert (two_project_root / "projects/project-a/HALT").read_bytes() == written.read_bytes()


@pytest.mark.rule("HALT-04")
def test_a_repair_never_writes_its_halt_over_one_that_is_there(tmp_path, two_project_root):
    # The operator halts the project after the repair looked for a HALT and before it writes its own.
    halt = two_project_root / "projects/project-a/HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")
    script = (
        "set -uo pipefail; source scripts/lib/overwatch_protocol.sh; "
        f"overwatch_write_repair_halt '{halt}' repair_step || echo refused"
    )

    result = run_bash(tmp_path, script, base_env=_env(tmp_path, two_project_root))

    assert (result.returncode, result.stdout) == (0, "refused\n"), result.stderr
    assert halt.read_text(encoding="utf-8") == "stopped by hand\n"


@pytest.mark.rule("HALT-04")
def test_a_bash_repair_that_fails_leaves_no_halt_behind(tmp_path, two_project_root):
    result = run_bash(tmp_path, _repair('[[ -e "$HALT_FILE" ]] && return 9'), base_env=_env(tmp_path, two_project_root))

    assert result.returncode == 9, result.stderr
    assert _halts(two_project_root) == []


@pytest.mark.rule("HALT-04")
def test_a_sweep_stopped_by_sigterm_during_a_repair_leaves_no_halt(tmp_path, two_project_root, process_holder):
    started = tmp_path / "repair-started"
    sweep = process_holder.start(
        ["bash", "-c", _repair(f'cp "$HALT_FILE" {started}; read -r _')],
        cwd=TEAM,
        env=_env(tmp_path, two_project_root),
        stderr=subprocess.DEVNULL,
    )
    wait_until(started.exists, limit=8, what="the repair to start under its HALT")

    sweep.terminate()
    sweep.wait(timeout=8)

    assert sweep.returncode != 0
    assert _halts(two_project_root) == []
    with acquire_lock(repo_lock_path(two_project_root, "project-a"), holder="t", pid=1, op="check", task="none"):
        pass


@pytest.mark.rule("HALT-04")
def test_a_halt_the_operator_edited_before_a_sigterm_stopped_the_repair_is_kept_with_the_operator_mark(
    tmp_path, two_project_root, process_holder
):
    started = tmp_path / "repair-started"
    sweep = process_holder.start(
        ["bash", "-c", _repair(f'echo "# keep" >> "$HALT_FILE"; touch {started}; read -r _')],
        cwd=TEAM,
        env=_env(tmp_path, two_project_root),
        stderr=subprocess.DEVNULL,
    )
    wait_until(started.exists, limit=8, what="the repair to start under its HALT")

    sweep.terminate()
    sweep.wait(timeout=8)

    assert sweep.returncode != 0
    halt = (two_project_root / "projects/project-a/HALT").read_text(encoding="utf-8")
    assert "# keep" in halt and "# halt-operator:" in halt


@pytest.mark.rule("HALT-04")
def test_a_check_deferred_again_under_the_same_halt_is_logged_once_and_said_each_time(tmp_path, two_project_root):
    halt = two_project_root / "projects/project-a/HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")
    (two_project_root / "projects/project-a/overwatch").mkdir(exist_ok=True)
    said = 0

    for _ in range(3):
        result = run_bash(tmp_path, _repair("echo ran"), base_env=_env(tmp_path, two_project_root))
        assert (result.returncode, result.stdout) == (5, ""), result.stderr
        said += "fix deferred: HALT present" in result.stderr

    rows = (two_project_root / "projects/project-a/overwatch/actions.log").read_text(encoding="utf-8").splitlines()
    assert [row.split("\t")[3] for row in rows].count("fix-deferred") == 1
    assert said == 3
    assert halt.read_text(encoding="utf-8") == "stopped by hand\n"


def _marker(pid: int, start: str) -> str:
    """The creator marker docs/overwatch.md gives for the HALT of a repair."""
    return f"# overwatch-repair-halt: pid={pid} start={start} fn=repair_step at=2026-01-15T12:00:00Z\n"


def _start_time(pid: int) -> str:
    """When the live process *pid* started, in clock ticks since boot."""
    return pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(") ", 1)[1].split()[19]


def _next_sweep(tmp_path: pathlib.Path, root: pathlib.Path) -> None:
    """The step of a sweep that looks at the HALT it finds in project-a."""
    script = (
        "set -euo pipefail; source scripts/lib/overwatch_protocol.sh; "
        'overwatch_clear_dead_repair_halt "$KANBAN_ROOT/projects/project-a/HALT" || true'
    )
    result = run_bash(tmp_path, script, base_env=_env(tmp_path, root))
    assert result.returncode == 0, result.stderr


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize("pid_reused", [False, True], ids=["process gone", "pid now another process"])
def test_the_halt_of_a_repair_whose_sweep_is_gone_is_removed_and_logged(
    tmp_path, two_project_root, process_holder, pid_reused
):
    project = two_project_root / "projects" / "project-a"
    pid = process_holder.start().pid if pid_reused else process_holder.dead_pid()
    (project / "HALT").write_text(f"# HALT created by OVERWATCH\n{_marker(pid, '1')}", encoding="utf-8")

    _next_sweep(tmp_path, two_project_root)

    assert _halts(two_project_root) == []
    (row,) = (project / "overwatch" / "actions.log").read_text(encoding="utf-8").splitlines()
    assert "stale-repair-halt-removed" in row.split("\t")


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    "body",
    [
        pytest.param("", id="an operator's empty HALT"),
        pytest.param("# HALT created by CM at 2026-01-15T12:00:00Z: stopped\n# halt-writer: cm-release\n", id="CM's"),
        pytest.param("{live}", id="a repair still running"),
        pytest.param("{dead}# halt-operator: halted by the operator\n", id="a dead repair's, taken over"),
        pytest.param("# overwatch-repair-halt: pid={pid}\n", id="an inexact marker"),
    ],
)
def test_no_other_halt_is_removed_as_a_dead_repairs(tmp_path, two_project_root, process_holder, body):
    live, gone = process_holder.start().pid, process_holder.dead_pid()
    halt = two_project_root / "projects" / "project-a" / "HALT"
    halt.write_text(
        body.format(live=_marker(live, _start_time(live)), dead=_marker(gone, "1"), pid=gone), encoding="utf-8"
    )
    before = halt.read_bytes()

    _next_sweep(tmp_path, two_project_root)

    assert halt.read_bytes() == before


def _ledger_after(tmp_path: pathlib.Path, calls: str) -> list[dict]:
    """The dispatch ledger of a task after the bash *calls*, which name its folder ``$TASK``."""
    task = tmp_path / "task"
    script = f"set -euo pipefail; source scripts/lib/overwatch_protocol.sh; TASK='{task}'; {calls}"
    result = run_bash(tmp_path, script, base_env=_env(tmp_path, tmp_path / "root"))
    assert result.returncode == 0, result.stderr
    ledger = (task / "logs" / "dispatch.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in ledger.splitlines()]


@pytest.mark.rule("TOK-05")
def test_every_session_id_of_a_dispatch_reaches_its_ledger_in_order(tmp_path):
    dispatched, returned = _ledger_after(
        tmp_path,
        'dispatch_record_append "$TASK" dispatched /logs/batch.log 0 "" "" first; '
        'dispatch_record_append "$TASK" returned /logs/batch.log 0 90 0 first "" third',
    )

    assert dispatched["session_id"] == "first"
    assert returned["session_ids"] == ["first", None, "third"]


@pytest.mark.rule("TOK-05")
def test_the_id_the_first_call_ran_under_replaces_the_reserved_one(tmp_path):
    (dispatched,) = _ledger_after(
        tmp_path,
        'dispatch_record_append "$TASK" dispatched /logs/batch.log 0 "" "" reserved; '
        'dispatch_record_amend_session "$TASK" reserved actual',
    )

    assert dispatched["session_id"] == "actual"
