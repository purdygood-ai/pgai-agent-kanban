"""
test_why_verdict_engine.py
============================
Behavioral tests for the shared verdict engine (team/pgai_agent_kanban/ops/verdict.py)
and its CLI surface, team/scripts/why.sh, over its two new invocation
shapes: no --project (the project PGAI_PROJECT_NAME names, or every
registered project when that is unset too) and --project NAME (that
project's verdict only).

Acceptance criteria exercised:

  (1) why.sh with no arguments, against a fixture with two registered
      projects, prints exactly one verdict line per project in
      projects.cfg priority order, and each line's verdict is one of
      RUNNING, BLOCKED, HALTED, IDLE.
  (2) Each printed line names a cause and a runnable remedy in the same
      sentence, for one fixture of each of the four verdicts.
  (3) A WORKING task renders RUNNING and names the task id, its state, and
      its whole minutes in state; a WORKING task past the stall threshold
      does not render as a bare healthy RUNNING and names the stall and
      its remedy.
  (4) A project-scoped HALT file renders HALTED; a project whose only
      non-terminal task is BLOCKED renders BLOCKED; a project with no
      non-terminal tasks renders IDLE.
  (5) why.sh --project NAME prints that project's line only and exits with
      that project's verdict code; the no-arg invocation exits with the
      worst verdict code across all projects.
  (6) Running why.sh twice against a fixture leaves every file under the
      fixture kanban root byte-identical.
  (7) With --project omitted, PGAI_PROJECT_NAME names the one project
      reported; only with both absent is every registered project walked,
      and --project wins over the variable when both are given.
  (8) A queued release held by a rejected approval gate names the gate and
      the cancel command only when the gate counts under release.sh's
      per-cut rule: a gate of an earlier cut of the open version reads as
      plain queued work. A release waiting on a gate a cancel retired --
      no cut open, or the same version opened again -- names the retired
      gate and the wontdo.sh command that retires the release task.

Tests invoke why.sh via subprocess, exercising the real production shell
code rather than a reimplementation of it, matching the pattern in
test_defer_operator_verbs.py. VERDICT_NOW_EPOCH (team/pgai_agent_kanban/ops/verdict.py's
testability seam) pins "now" for stall-threshold tests instead of sleeping
in real wall-clock time.

Naming: function names describe behavior under test, never bug IDs or task
IDs (see roles/TESTER.md "Test Authoring Guidelines").
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess

import pytest

from tests.fixtures import scripted_task_status

# ---------------------------------------------------------------------------
# Paths (relative to this file: team/tests/unit/ -> team/ -> repo root)
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_WHY_SH = _TEAM_DIR / "scripts" / "why.sh"

# Mirrors STALL_THRESHOLD_MINUTES in team/pgai_agent_kanban/ops/verdict.py.
# Duplicated here (not sourced) because these are black-box subprocess
# tests of the shipped CLI, matching this file's sibling test files; a
# change to the production constant should make the stall-boundary tests
# below fail loud rather than silently track a moving target.
_STALL_THRESHOLD_MINUTES = 60


def _env(
    kanban_root: pathlib.Path,
    now_epoch: int | None = None,
    *,
    project_name: str | None = None,
    temp_dir: pathlib.Path | None = None,
) -> dict[str, str]:
    """The script's environment, pointed at *kanban_root*.

    PGAI_PROJECT_NAME is cleared unless *project_name* sets it, so an
    ambient project never narrows a walk. The two pre-resolved path exports
    are cleared and both root names repointed; *temp_dir*, when given,
    repoints the temp root too (project README "Live-install safety")."""
    env = dict(os.environ)
    env.pop("PGAI_PROJECT_NAME", None)
    env.pop("PGAI_TASKS_DIR", None)
    env.pop("PGAI_PROJECT_ROOT", None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    env["KANBAN_ROOT"] = str(kanban_root)
    if temp_dir is not None:
        env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_dir)
    if project_name is not None:
        env["PGAI_PROJECT_NAME"] = project_name
    if now_epoch is not None:
        env["VERDICT_NOW_EPOCH"] = str(now_epoch)
    else:
        env.pop("VERDICT_NOW_EPOCH", None)
    return env


def _run(
    args: list[str],
    kanban_root: pathlib.Path,
    now_epoch: int | None = None,
    timeout: int = 15,
    *,
    project_name: str | None = None,
    temp_dir: pathlib.Path | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(_WHY_SH), *args],
        capture_output=True,
        text=True,
        env=_env(kanban_root, now_epoch, project_name=project_name, temp_dir=temp_dir),
        timeout=timeout,
    )


def _write_projects_cfg(kanban_root: pathlib.Path, projects: list[tuple[str, int, bool]]) -> None:
    """projects: list of (name, priority, enabled)."""
    lines = ["# Format: INI-style"]
    for name, priority, enabled in projects:
        lines.append(f"[project:{name}]")
        lines.append(f"priority={priority}")
        lines.append(f"enabled={'true' if enabled else 'false'}")
        lines.append("")
    (kanban_root / "projects.cfg").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _make_project_dir(kanban_root: pathlib.Path, name: str) -> pathlib.Path:
    project_dir = kanban_root / "projects" / name
    (project_dir / "tasks").mkdir(parents=True, exist_ok=True)
    return project_dir


def _write_task(
    project_dir: pathlib.Path,
    task_id: str,
    state: str,
    mtime_epoch: int | None = None,
) -> pathlib.Path:
    task_dir = project_dir / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    status_file = task_dir / "status.md"
    status_file.write_text(f"## State\n{state}\n\n## Summary\nfixture task\n", encoding="utf-8")
    if mtime_epoch is not None:
        os.utime(status_file, (mtime_epoch, mtime_epoch))
    return status_file


def _hash_tree(root: pathlib.Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not root.exists():
        return hashes
    for path in sorted(root.rglob("*")):
        if path.is_file():
            hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


# ---------------------------------------------------------------------------
# (1) No-argument walk: priority order, one line per project, valid vocabulary
# ---------------------------------------------------------------------------


def test_no_arguments_walks_every_project_in_priority_order_with_one_of_four_verdicts(
    tmp_path: pathlib.Path,
) -> None:
    # Registered in reverse-priority order in the cfg file to prove the
    # output follows the declared `priority=` field, not registration or
    # alphabetical order.
    _write_projects_cfg(tmp_path, [("zeta", 2, True), ("alpha", 1, True)])
    _make_project_dir(tmp_path, "zeta")
    _make_project_dir(tmp_path, "alpha")

    result = _run([], tmp_path)

    # Both fixture projects have no tasks at all, so both resolve to IDLE
    # (exit 2) -- a valid, expected verdict, not a failure. The walk itself
    # only fails (a pre-flight refusal) at exit 1, which this asserts
    # against rather than requiring the healthy exit 0.
    assert result.returncode != 1, f"why.sh refused: {result.stderr!r}"
    lines = result.stdout.strip("\n").splitlines()
    assert len(lines) == 2, f"expected exactly one line per project, got: {lines!r}"

    assert lines[0].startswith("alpha:"), "priority=1 (alpha) must print before priority=2 (zeta)"
    assert lines[1].startswith("zeta:")

    for line in lines:
        verdict_word = line.split(": ", 1)[1].split(" ", 1)[0].rstrip("—-")
        assert verdict_word in {
            "RUNNING",
            "BLOCKED",
            "HALTED",
            "IDLE",
        }, f"line does not open with a canonical verdict word: {line!r}"


def test_no_arguments_with_no_registered_projects_fails_rather_than_printing_nothing(
    tmp_path: pathlib.Path,
) -> None:
    result = _run([], tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""


# ---------------------------------------------------------------------------
# (2)/(4) Each of the four verdicts: cause + remedy in the same sentence
# ---------------------------------------------------------------------------


def test_idle_project_with_no_tasks_renders_idle_with_cause_and_remedy(tmp_path: pathlib.Path) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    _make_project_dir(tmp_path, "demo")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2, f"expected the IDLE exit code, got {result.returncode}: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: IDLE")
    assert "remedy:" in line
    assert "no non-terminal tasks" in line


def test_disabled_project_renders_idle_naming_the_disabled_cause(tmp_path: pathlib.Path) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, False)])
    _make_project_dir(tmp_path, "demo")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    line = result.stdout.strip()
    assert line.startswith("demo: IDLE")
    assert "disabled" in line
    assert "enabled=true" in line, "remedy must name the concrete fix (set enabled=true)"


def test_blocked_task_renders_blocked_with_cause_and_remedy(tmp_path: pathlib.Path) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    _write_task(project_dir, "CODER-20260910-001-demo", "BLOCKED")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 4, f"expected the BLOCKED exit code, got {result.returncode}: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: BLOCKED")
    assert "CODER-20260910-001-demo" in line
    assert "remedy:" in line


def test_halted_project_renders_halted_naming_the_halt_file_and_operator_only_remedy(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    halt_file = project_dir / "HALT"
    halt_file.write_text("# CM HALT: repeated release failure\n", encoding="utf-8")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 5, f"expected the HALTED exit code, got {result.returncode}: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: HALTED")
    assert str(halt_file) in line
    assert "repeated release failure" in line
    assert "remedy:" in line
    assert "operator" in line


def test_halt_precedes_task_state_in_precedence(tmp_path: pathlib.Path) -> None:
    # A project that is both HALTED and has a WORKING task must render
    # HALTED -- HALT outranks task state (team/pgai_agent_kanban/ops/verdict.py
    # precedence order).
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING")
    (project_dir / "HALT").touch()

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 5
    assert result.stdout.strip().startswith("demo: HALTED")


# ---------------------------------------------------------------------------
# (3) RUNNING: progress evidence and stall detection
# ---------------------------------------------------------------------------


def test_working_task_renders_running_naming_task_id_state_and_whole_minutes(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    now = 1_800_000_000
    entered_state = now - (12 * 60)  # 12 whole minutes ago
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING", mtime_epoch=entered_state)

    result = _run(["--project", "demo"], tmp_path, now_epoch=now)

    assert result.returncode == 0, f"expected the healthy RUNNING exit code, got {result.returncode}"
    line = result.stdout.strip()
    assert line.startswith("demo: RUNNING")
    assert "CODER-20260910-001-demo" in line
    assert "WORKING" in line
    assert "12m" in line, f"expected whole-minutes-in-state '12m' in: {line!r}"


def test_working_task_within_stall_threshold_is_not_flagged_as_stalled(tmp_path: pathlib.Path) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    now = 1_800_000_000
    entered_state = now - ((_STALL_THRESHOLD_MINUTES - 1) * 60)
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING", mtime_epoch=entered_state)

    result = _run(["--project", "demo"], tmp_path, now_epoch=now)

    assert result.returncode == 0
    # A healthy RUNNING line legitimately names the stall *threshold* as
    # context ("... stays within the 60m stall threshold"); what it must
    # NOT do is describe an actual stall having occurred.
    assert "past the" not in result.stdout
    assert "churn or a hang" not in result.stdout


def test_working_task_past_stall_threshold_does_not_render_as_bare_healthy_running(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    now = 1_800_000_000
    entered_state = now - ((_STALL_THRESHOLD_MINUTES + 1) * 60)
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING", mtime_epoch=entered_state)

    result = _run(["--project", "demo"], tmp_path, now_epoch=now)

    # The verdict WORD stays RUNNING (a WORKING task is, definitionally,
    # still running -- the vocabulary forbids a fifth word), but the exit
    # code must differ from the healthy case and the line must name the
    # stall and its remedy: this is the whole point of stall detection
    # being watchable from cron without parsing the line's text.
    assert result.returncode != 0, "a stalled lane must not exit with the healthy code"
    line = result.stdout.strip()
    assert line.startswith("demo: RUNNING")
    assert "stall" in line.lower()
    assert "remedy:" in line
    assert f"{_STALL_THRESHOLD_MINUTES + 1}m" in line


def test_stalled_running_and_healthy_running_use_different_exit_codes(tmp_path: pathlib.Path) -> None:
    _write_projects_cfg(tmp_path, [("demo", 1, True)])
    project_dir = _make_project_dir(tmp_path, "demo")
    now = 1_800_000_000

    healthy_mtime = now - (5 * 60)
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING", mtime_epoch=healthy_mtime)
    healthy_result = _run(["--project", "demo"], tmp_path, now_epoch=now)

    stalled_mtime = now - ((_STALL_THRESHOLD_MINUTES + 5) * 60)
    _write_task(project_dir, "CODER-20260910-001-demo", "WORKING", mtime_epoch=stalled_mtime)
    stalled_result = _run(["--project", "demo"], tmp_path, now_epoch=now)

    assert healthy_result.returncode == 0
    assert stalled_result.returncode != 0
    assert healthy_result.returncode != stalled_result.returncode


# ---------------------------------------------------------------------------
# (5) --project scoping and exit-code aggregation
# ---------------------------------------------------------------------------


def test_project_flag_prints_only_that_project_and_exits_with_its_own_code(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("alpha", 1, True), ("beta", 2, True)])
    _make_project_dir(tmp_path, "alpha")
    beta_dir = _make_project_dir(tmp_path, "beta")
    _write_task(beta_dir, "CODER-20260910-002-demo", "BLOCKED")

    result = _run(["--project", "beta"], tmp_path)

    assert result.returncode == 4
    lines = result.stdout.strip("\n").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("beta:")


def test_no_argument_walk_exits_with_the_worst_verdict_code_across_all_projects(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("alpha", 1, True), ("beta", 2, True)])
    _make_project_dir(tmp_path, "alpha")  # alpha: IDLE (exit 2)
    beta_dir = _make_project_dir(tmp_path, "beta")
    _write_task(beta_dir, "CODER-20260910-002-demo", "BLOCKED")  # beta: BLOCKED (exit 4)

    result = _run([], tmp_path)

    assert result.returncode == 4, "the worst (BLOCKED, exit 4) verdict must win over IDLE (exit 2)"
    lines = result.stdout.strip("\n").splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("alpha: IDLE")
    assert lines[1].startswith("beta: BLOCKED")


def test_details_still_requires_a_project(tmp_path: pathlib.Path) -> None:
    result = _run(["--details"], tmp_path)

    assert result.returncode != 0
    assert "error:" in result.stderr
    assert "remedy:" in result.stderr
    assert "--project" in result.stderr


# ---------------------------------------------------------------------------
# (6) Read-only / idempotency
# ---------------------------------------------------------------------------


def test_why_run_twice_leaves_every_file_under_the_fixture_root_byte_identical(
    tmp_path: pathlib.Path,
) -> None:
    _write_projects_cfg(tmp_path, [("alpha", 1, True), ("beta", 2, True)])
    alpha_dir = _make_project_dir(tmp_path, "alpha")
    _write_task(alpha_dir, "CODER-20260910-001-demo", "WORKING")
    beta_dir = _make_project_dir(tmp_path, "beta")
    _write_task(beta_dir, "CODER-20260910-002-demo", "BLOCKED")

    before = _hash_tree(tmp_path)

    first = _run([], tmp_path)
    second = _run([], tmp_path)

    assert first.returncode == second.returncode
    assert first.stdout == second.stdout

    after = _hash_tree(tmp_path)
    assert before == after, "why.sh must never write, edit, or remove any file under the fixture root"


# ---------------------------------------------------------------------------
# (7) An omitted --project falls back to PGAI_PROJECT_NAME; the walk runs only
#     when neither names a project
# ---------------------------------------------------------------------------


def _two_project_root(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A throwaway root registering aa (priority 1) and bb (priority 2), both
    with no tasks (IDLE, exit 2), plus a temp directory outside it; returns
    (root, temp_dir)."""
    root = tmp_path / "root"
    temp_dir = tmp_path / "scratch"
    root.mkdir()
    temp_dir.mkdir()
    _write_projects_cfg(root, [("aa", 1, True), ("bb", 2, True)])
    _make_project_dir(root, "aa")
    _make_project_dir(root, "bb")
    return root, temp_dir


def _line_projects(stdout: str) -> list[str]:
    return [line.split(":", 1)[0] for line in stdout.strip("\n").splitlines()]


def test_omitted_project_with_env_unset_walks_every_registered_project(tmp_path: pathlib.Path) -> None:
    root, temp_dir = _two_project_root(tmp_path)

    result = _run([], root, temp_dir=temp_dir)

    assert result.returncode == 2, f"expected IDLE (exit 2) for both projects: {result.stderr!r}"
    assert _line_projects(result.stdout) == ["aa", "bb"]


def test_omitted_project_with_env_set_reports_only_the_env_named_project(tmp_path: pathlib.Path) -> None:
    root, temp_dir = _two_project_root(tmp_path)

    # bb is second in the walk, so a line for it alone cannot be the walk cut short.
    result = _run([], root, project_name="bb", temp_dir=temp_dir)

    assert result.returncode == 2, f"expected bb's IDLE (exit 2): {result.stderr!r}"
    assert _line_projects(result.stdout) == ["bb"]


def test_project_flag_wins_over_env_named_project(tmp_path: pathlib.Path) -> None:
    root, temp_dir = _two_project_root(tmp_path)

    result = _run(["--project", "aa"], root, project_name="bb", temp_dir=temp_dir)

    assert result.returncode == 2, f"expected aa's IDLE (exit 2): {result.stderr!r}"
    assert _line_projects(result.stdout) == ["aa"]


# ---------------------------------------------------------------------------
# A CM task the wake scripted reads as the agent-run task does
# ---------------------------------------------------------------------------

_SHOW_SH = _TEAM_DIR / "scripts" / "show.sh"
_CM_TASK = "CM-20260910-009-release-1-0-0"


def _cm_project(kanban_root: pathlib.Path, writer, exit_code: int) -> pathlib.Path:
    """One registered project, demo, whose only task is the release task *writer* wrote for *exit_code*."""
    kanban_root.mkdir(parents=True, exist_ok=True)
    _write_projects_cfg(kanban_root, [("demo", 1, True)])
    project_dir = _make_project_dir(kanban_root, "demo")
    (project_dir / "project.cfg").write_text("[project]\nbranch_prefix = ai_\npush_to_remote = false\n", "utf-8")
    return writer(kanban_root, "demo", _CM_TASK, exit_code)


@pytest.mark.parametrize("exit_code", [0, 4, 5, 7])
def test_why_reports_a_scripted_cm_task_as_the_agent_run_one(
    tmp_path: pathlib.Path, monkeypatch, exit_code: int
) -> None:
    """why.sh gives a release task whose outcome the wake's scripted run recorded the line and exit
    code it gives the agent-run task in the same state: BLOCKED naming the task for a release
    HALT, the same verdict for DONE, WAITING and WONT-DO (the kanban root in a remedy aside)."""
    results = {}
    for name, writer in (("agent", scripted_task_status.write_agent_run_task),
                         ("scripted", scripted_task_status.write_scripted_task)):
        root = tmp_path / name
        monkeypatch.setenv("KANBAN_ROOT", str(root))
        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        status = _cm_project(root, writer, exit_code)
        assert f"## State\n{scripted_task_status.EXIT_STATES[exit_code]}\n" in status.read_text(encoding="utf-8")
        run = _run(["--project", "demo"], root)
        results[name] = (run.stdout.replace(str(root), "<ROOT>"), run.returncode)

    assert results["scripted"] == results["agent"]
    if exit_code == 7:
        line, code = results["scripted"]
        assert code == 4 and line.startswith("demo: BLOCKED") and _CM_TASK in line


def test_show_prints_a_scripted_cm_tasks_state_and_blockers(tmp_path: pathlib.Path, monkeypatch) -> None:
    """show.sh prints a scripted release task's status as recorded: State BLOCKED and the
    Blockers carrying the HALT's error key, message and remedy, as for an agent-run task."""
    monkeypatch.setenv("KANBAN_ROOT", str(tmp_path))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path))
    status = _cm_project(tmp_path, scripted_task_status.write_scripted_task, 7)

    result = subprocess.run(
        ["bash", str(_SHOW_SH), "--project", "demo", "--key", _CM_TASK],
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == status.read_text(encoding="utf-8")
    blockers = result.stdout.split("## Blockers\n", 1)[1].split("\n## ", 1)[0]
    assert "## State\nBLOCKED\n" in result.stdout
    for line in ("error:   cm-release.trigger-4.pre-squash-hook", "message: The pre-squash hook failed.",
                 "remedy:  cat /srv/hooks/pre-squash.log"):
        assert line in blockers


# ---------------------------------------------------------------------------
# Queued work held by an approval gate
# ---------------------------------------------------------------------------

_VERDICT_REPORT_SH = _TEAM_DIR / "scripts" / "verdict-report.sh"
_GATE = "HUMAN-APPROVE-v1.0.0-011"
_RELEASE_TASK = "CM-20260910-012-release-1-0-0"


def _gated_release_project(kanban_root: pathlib.Path, gate_state: str) -> None:
    """Project demo: a WAITING release task whose prerequisites name an approval gate in *gate_state*."""
    _write_projects_cfg(kanban_root, [("demo", 1, True)])
    project_dir = _make_project_dir(kanban_root, "demo")
    _write_task(project_dir, _GATE, gate_state)
    _write_task(project_dir, _RELEASE_TASK, "WAITING")
    (project_dir / "tasks" / _RELEASE_TASK / "README.md").write_text(
        "# Task\n\n## Prerequisites\n<!-- the gate approves the release -->\n"
        f"- TESTER-20260910-010-verify-1-0-0\n- {_GATE}\n\n## Goal\nrelease\n",
        encoding="utf-8",
    )


def test_a_release_waiting_on_a_rejected_approval_gate_names_the_gate_and_the_cancel_command(
    tmp_path: pathlib.Path,
) -> None:
    _gated_release_project(tmp_path, "WONT-DO")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2, f"the lane keeps its IDLE exit code: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: IDLE — no task is WORKING or BLOCKED; cause: ")
    cause, remedy = line.split("; remedy: ", 1)
    assert f"{_RELEASE_TASK} waits on approval gate {_GATE}, which was rejected (WONT-DO)" in cause
    cancel = f"{tmp_path}/scripts/cm/cancel-rc.sh --project demo --key v1.0.0"
    assert remedy.endswith(f"cancel the RC: {cancel}")
    assert (_TEAM_DIR / "scripts" / "cm" / "cancel-rc.sh").is_file(), "the remedy names a script install.sh ships"


_QUEUED_LINE = (
    "demo: IDLE — no task is WORKING or BLOCKED; cause: 1 task(s) are queued (BACKLOG/WAITING) but not "
    "yet picked up; remedy: none needed — the next scheduled wake firing for this project's agents will "
    "pick up queued work."
)


def _gate_cut(kanban_root: pathlib.Path, open_task: str, active: str | None) -> None:
    """Give the gate a README naming *open_task* and, unless *active* is None, a release-state.md."""
    project_dir = kanban_root / "projects" / "demo"
    (project_dir / "tasks" / _GATE / "README.md").write_text(
        f"# Task\n\n## Release Version\nv1.0.0\n\n## RC Open Task\n{open_task}\n", encoding="utf-8"
    )
    if active is not None:
        (project_dir / "release-state.md").write_text(
            f"# Release State\n\n## Active RC\n{active}\n\n## RC Opened At\n2026-09-12T00:00:00+00:00\n\n"
            "## RC Opened By Task\nCM-20260912-001-open-rc-1-0-0\n",
            encoding="utf-8",
        )


@pytest.mark.parametrize("gate_state", ["WONT-DO", "BACKLOG"])
@pytest.mark.parametrize("active", ["none", None, "v1.0.0"], ids=["no-rc", "no-state", "reopened"])
def test_a_release_waiting_on_a_gate_a_cancel_retired_names_the_gate_and_the_wontdo_command(
    tmp_path: pathlib.Path, active: str | None, gate_state: str
) -> None:
    from pgai_agent_kanban.cm.approval_gate import retire_gates

    _gated_release_project(tmp_path, gate_state)
    _gate_cut(tmp_path, "CM-20260910-010-open-rc-1-0-0", active)
    retire_gates(str(tmp_path / "projects" / "demo" / "tasks"), "v1.0.0", "rc/v1.0.0")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2, f"the lane keeps its IDLE exit code: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: IDLE — no task is WORKING or BLOCKED; cause: "), line
    cause, remedy = line.split("; remedy: ", 1)
    assert f"{_RELEASE_TASK} waits on approval gate {_GATE}, which was retired when a cut of v1.0.0" in cause
    assert "rejected" not in cause and "none needed" not in remedy, line
    wontdo = f"{tmp_path}/scripts/wontdo.sh --project demo --key {_RELEASE_TASK}"
    assert remedy == f"retire the cancelled cut's task: {wontdo}"
    assert (_TEAM_DIR / "scripts" / "wontdo.sh").is_file(), "the remedy names a script install.sh ships"


def test_a_rejected_gate_of_an_earlier_cut_does_not_hold_the_open_one(tmp_path: pathlib.Path) -> None:
    _gated_release_project(tmp_path, "WONT-DO")
    _gate_cut(tmp_path, "CM-20260910-010-open-rc-1-0-0", "v1.0.0")
    assert _run(["--project", "demo"], tmp_path).stdout.strip() == _QUEUED_LINE

    # The open cut's own rejected gate still names the cancel remedy.
    _gate_cut(tmp_path, "CM-20260912-001-open-rc-1-0-0", "v1.0.0")
    line = _run(["--project", "demo"], tmp_path).stdout.strip()
    assert f"waits on approval gate {_GATE}, which was rejected (WONT-DO)" in line
    assert line.endswith(f"cancel the RC: {tmp_path}/scripts/cm/cancel-rc.sh --project demo --key v1.0.0")


_TESTER_TASK = "TESTER-20260910-010-verify-1-0-0"


def _pending_gate_project(kanban_root: pathlib.Path, gate_state: str, tester_state: str) -> None:
    """The gated release with the gate in *gate_state* and its one prerequisite, TESTER, in *tester_state*."""
    _gated_release_project(kanban_root, gate_state)
    project_dir = kanban_root / "projects" / "demo"
    _write_task(project_dir, _TESTER_TASK, tester_state)
    (project_dir / "tasks" / _GATE / "README.md").write_text(
        f"# Task\n\n## Release Version\nv1.0.0\n\n## Prerequisites\n- {_TESTER_TASK}\n", encoding="utf-8"
    )


@pytest.mark.parametrize("gate_state", ["BACKLOG", "WAITING"])
def test_a_release_waiting_on_a_gate_whose_prerequisites_are_met_names_the_gate_and_both_commands(
    tmp_path: pathlib.Path, gate_state: str
) -> None:
    import shlex

    from pgai_agent_kanban.dashboard.scan_human_approvals import approve_command, reject_command

    _pending_gate_project(tmp_path, gate_state, "DONE")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2, f"the lane keeps its IDLE exit code: {result.stdout!r}"
    line = result.stdout.strip()
    assert line.startswith("demo: IDLE — no task is WORKING or BLOCKED; cause: ")
    cause, remedy = line.split("; remedy: ", 1)
    assert f"the v1.0.0 release waits on a person: approval gate {_GATE} has its prerequisites met" in cause
    approve = f"{tmp_path}/scripts/close.sh --project demo --key {_GATE}"
    reject = f"{tmp_path}/scripts/wontdo.sh --project demo --key {_GATE} --note '<reason>'"
    assert remedy == f"approve the release: {approve} — or reject it: {reject}"
    # The window's own commands, named by the installed path so they run from any directory.
    assert approve == approve_command("demo", _GATE).replace("scripts/", f"{tmp_path}/scripts/", 1)
    assert reject == reject_command("demo", _GATE).replace("scripts/", f"{tmp_path}/scripts/", 1)
    for command, script in ((approve, "close.sh"), (reject, "wontdo.sh")):
        argv = shlex.split(command)
        assert argv[0] == f"{tmp_path}/scripts/{script}"
        assert argv[1:5] == ["--project", "demo", "--key", _GATE]
        assert (_TEAM_DIR / "scripts" / script).is_file(), "the remedy names a script install.sh ships"


def test_a_gate_whose_prerequisites_are_still_queued_reads_as_queued_work(tmp_path: pathlib.Path) -> None:
    _pending_gate_project(tmp_path, "WAITING", "BACKLOG")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    assert result.stdout.strip() == (
        "demo: IDLE — no task is WORKING or BLOCKED; cause: 3 task(s) are queued (BACKLOG/WAITING) but not "
        "yet picked up; remedy: none needed — the next scheduled wake firing for this project's agents will "
        "pick up queued work."
    )


def test_a_gate_whose_prerequisite_is_running_reads_as_the_running_task(tmp_path: pathlib.Path) -> None:
    _pending_gate_project(tmp_path, "WAITING", "WORKING")

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 0, result.stdout
    assert result.stdout.startswith(f"demo: RUNNING — task {_TESTER_TASK} is WORKING")
    assert _GATE not in result.stdout


@pytest.mark.parametrize(
    ("tester_state", "gate_state", "remedy_names"),
    [(None, "WONT-DO", "cancel-rc.sh"), ("DONE", "WAITING", "close.sh")],
    ids=["rejected-gate", "pending-gate"],
)
def test_the_report_and_the_json_carry_the_gate_cause_and_remedy_why_prints(
    tmp_path: pathlib.Path, tester_state: str | None, gate_state: str, remedy_names: str
) -> None:
    from pgai_agent_kanban.ops.verdict import resolve_verdicts, verdicts_json

    if tester_state is None:
        _gated_release_project(tmp_path, gate_state)
    else:
        _pending_gate_project(tmp_path, gate_state, tester_state)

    why_line = _run(["--project", "demo"], tmp_path).stdout.strip()
    report = subprocess.run(
        ["bash", str(_VERDICT_REPORT_SH), "--project", "demo"],
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        timeout=15,
    )
    body = verdicts_json(resolve_verdicts(tmp_path, ["demo"]))

    assert report.returncode == 0, report.stderr
    fields = dict(line.split("=", 1) for line in report.stdout.splitlines() if "=" in line)
    entry = body["verdicts"][0]
    assert fields["line"] == entry["line"] == why_line
    assert fields["cause"] == entry["cause"] and fields["remedy"] == entry["remedy"]
    assert _GATE in entry["cause"] and remedy_names in entry["remedy"]


# ---------------------------------------------------------------------------
# An idle project with files waiting in intake
# ---------------------------------------------------------------------------

_IDLE_PREFIX = "demo: IDLE — no non-terminal tasks remain for this project; cause: "


def _intake_project(kanban_root: pathlib.Path, files: dict[str, str], project_cfg: str = "") -> pathlib.Path:
    """Project demo with no task and *files* (project-relative path -> text) in its intake folders."""
    _write_projects_cfg(kanban_root, [("demo", 1, True)])
    project_dir = _make_project_dir(kanban_root, "demo")
    if project_cfg:
        (project_dir / "project.cfg").write_text(project_cfg, encoding="utf-8")
    for relative, text in files.items():
        path = project_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return project_dir


def _bug(severity: str, status: str = "open") -> str:
    return f"# BUG\n\n**Severity:** {severity}\n\n## Status\n{status}\n"


def test_a_requirement_filed_through_intake_is_named_with_the_next_pm_wake(tmp_path: pathlib.Path) -> None:
    project_dir = _intake_project(tmp_path, {})
    (project_dir / "requirements").mkdir()
    staged = tmp_path / "staged" / "v0.1.0-add-a-thing.md"
    staged.parent.mkdir()
    staged.write_text("# Requirement\n\n## Goal\nadd a thing\n", encoding="utf-8")
    filed = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "intake.sh"), "--project", "demo", "--file", str(staged)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, temp_dir=tmp_path / "tmp"),
        timeout=30,
    )
    assert filed.returncode == 0, filed.stdout + filed.stderr

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    assert result.stdout.strip() == (
        f"{_IDLE_PREFIX}no task exists yet, but requirements/v0.1.0-add-a-thing.md is waiting in intake; "
        "remedy: none needed — the next PM wake picks it up."
    )


def test_several_pending_intake_files_are_counted_by_folder(tmp_path: pathlib.Path) -> None:
    _intake_project(
        tmp_path,
        {
            "requirements/v0.1.0-one.md": "# Req\n",
            "requirements/v0.2.0-two.md": "# Req\n\n## Status\nopen\n",
            "requirements/v0.9.0-shipped.md": "# Req\n\n## Status\ndone\n",
            "bugs/BUG-0001-thing-broke.md": _bug("high"),
            "bugs/BUG-0002-fixed-already.md": _bug("high", "done"),
        },
    )

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    assert result.stdout.strip() == (
        f"{_IDLE_PREFIX}no task exists yet, but 3 files are waiting in intake (1 in bugs/, 2 in requirements/); "
        "remedy: none needed — the next PM wake picks them up."
    )


def test_a_deferred_bug_is_described_as_deferred_not_as_about_to_start(tmp_path: pathlib.Path) -> None:
    _intake_project(
        tmp_path,
        {"bugs/BUG-0001-cosmetic-glitch.md": _bug("low")},
        project_cfg="[release]\ndeferred_bugs = true\ndeferred_bug_level = low\n",
    )

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    line = result.stdout.strip()
    assert line.startswith(
        f"{_IDLE_PREFIX}no task exists yet; bugs/BUG-0001-cosmetic-glitch.md is a deferred bug "
        "(severity at or below deferred_bug_level=low); remedy: none needed — a deferred bug never opens a release"
    )
    assert "next PM wake" not in line


def test_a_deferred_bug_beside_a_pending_requirement_is_named_apart_from_it(tmp_path: pathlib.Path) -> None:
    _intake_project(
        tmp_path,
        {"requirements/v0.1.0-one.md": "# Req\n", "bugs/BUG-0001-cosmetic-glitch.md": _bug("low")},
        project_cfg="[release]\ndeferred_bugs = true\ndeferred_bug_level = low\n",
    )

    line = _run(["--project", "demo"], tmp_path).stdout.strip()

    cause, remedy = line.split("; remedy: ", 1)
    assert cause == (
        f"{_IDLE_PREFIX}no task exists yet, but requirements/v0.1.0-one.md is waiting in intake; "
        "bugs/BUG-0001-cosmetic-glitch.md is a deferred bug (severity at or below deferred_bug_level=low)"
    )
    assert remedy.startswith("none needed — the next PM wake picks it up. Meanwhile a deferred bug never opens")


def test_with_nothing_pending_in_intake_the_idle_line_is_unchanged(tmp_path: pathlib.Path) -> None:
    _intake_project(
        tmp_path,
        {
            "requirements/v0.9.0-shipped.md": "# Req\n\n## Status\ndone\n",
            "requirements/v1.0.0-in-flight.md": "# Req\n\n## Status\nrunning\n",
            "bugs/BUG-0001-fixed.md": _bug("high", "done"),
            "bugs/README.md": "# bugs\n",
        },
    )

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    assert result.stdout.strip() == (
        f"{_IDLE_PREFIX}every task is DONE or WONT-DO, or none exist yet; remedy: none needed — queue new work "
        "(a requirements document, a priority file, or a bug report) when there is something for this lane to do."
    )


_RELEASED_V0_1_3 = (
    "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv0.1.3\n\n"
    "## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"
)


def test_a_bug_held_by_a_reached_patch_ceiling_names_the_ceiling_not_the_next_pm_wake(tmp_path: pathlib.Path) -> None:
    project_dir = _intake_project(
        tmp_path,
        {"bugs/BUG-0001-thing-broke.md": _bug("high"), "release-state.md": _RELEASED_V0_1_3},
        project_cfg="[versioning]\nmax_patch = 3\n",
    )

    result = _run(["--project", "demo"], tmp_path)

    assert result.returncode == 2
    line = result.stdout.strip()
    assert line.startswith(
        f"{_IDLE_PREFIX}no task exists yet, but bugs/BUG-0001-thing-broke.md is waiting in intake but held by "
        f"the version ceiling max_patch=3 in {project_dir}/project.cfg: discovery refuses v0.1.4, "
    )
    assert line.endswith(
        "; remedy: raise max_patch to admit v0.1.4: "
        f"{tmp_path}/scripts/set-version-ceiling.sh --project demo --patch 4."
    )
    assert "next PM wake" not in line


@pytest.mark.parametrize(
    ("files", "project_cfg"),
    [
        ({"requirements/v0.1.0-one.md": "# Req\n"}, ""),
        ({"bugs/BUG-0001-cosmetic-glitch.md": _bug("low")}, "[release]\ndeferred_bugs = true\n"),
        ({}, ""),
        ({"bugs/BUG-0001-a.md": _bug("high"), "release-state.md": _RELEASED_V0_1_3}, "[versioning]\nmax_patch = 3\n"),
    ],
    ids=["pending-requirement", "deferred-bug", "nothing-pending", "ceiling-held"],
)
def test_the_report_and_the_json_carry_the_intake_line_why_prints(
    tmp_path: pathlib.Path, files: dict[str, str], project_cfg: str
) -> None:
    from pgai_agent_kanban.ops.verdict import resolve_verdicts, verdicts_json

    _intake_project(tmp_path, files, project_cfg)

    why_line = _run(["--project", "demo"], tmp_path).stdout.strip()
    report = subprocess.run(
        ["bash", str(_VERDICT_REPORT_SH), "--project", "demo"],
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        timeout=15,
    )
    entry = verdicts_json(resolve_verdicts(tmp_path, ["demo"]))["verdicts"][0]

    assert report.returncode == 0, report.stderr
    fields = dict(line.split("=", 1) for line in report.stdout.splitlines() if "=" in line)
    assert fields["line"] == entry["line"] == why_line
    assert entry["verdict"] == "IDLE" and entry["exit_code"] == 2
