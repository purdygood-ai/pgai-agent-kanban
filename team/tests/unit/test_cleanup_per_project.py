"""
test_cleanup_per_project.py
===========================
Behavioral unit tests for team/scripts/cleanup/cleanup.sh when it is invoked
without a project.

With neither --project nor PGAI_PROJECT_NAME, cleanup.sh runs once per
project registered in projects.cfg (priority order) by re-invoking itself as
``cleanup.sh --project <p>`` with the same mode flags. It prints one result
line per project, keeps going past a failing project, and exits non-zero only
when a per-project run failed. This is the shape the shipped weekly cron line
uses (a bare ``cleanup.sh >> logs/cron-cleanup.log``).

Locked contracts:

  1. A project-less --dry-run against a sandbox projects.cfg of two projects
     runs both, each against its own tasks directory, and mutates nothing.
  2. A failing project is reported, the next project still runs, and the
     overall exit status is non-zero. A project with no release-state.md
     is not a failing one: its run logs the absence at the project's own
     path, records the last released version as n/a, and performs its
     steps; a project with the file logs its last released version.
  3. --trivial-only and --temp-only keep working without --project.
  4. --project <p> still runs exactly that one project, with no iteration.
  5. An empty registry is a logged no-op (exit 0), not a failure.
  6. With both root variables unset and no root resolvable, the
     project-less path stops with env_bootstrap.sh's error and never reads
     the $HOME/pgai_agent_kanban registry.
  7. Every cleanup.sh invocation in the shipped crontab and pseudocron
     templates succeeds against a two-project sandbox -- none of them fails
     for lack of a project.
  8. --temp-only keeps a live task's worktree under
     <temp>/projects/<p>/worktrees/ (untracked files included) at any age,
     removes an aged DONE task's, keeps young agent scratch in a project's
     temp dir, and judges each project's worktrees against that project's
     own tasks dir. With [paths] worktree_base shared at <temp>/worktrees,
     a BLOCKED task's worktree of the second project is kept, and one
     whose task is in no project goes by age.
  9. One project's chain lock held by a second process (a real flock):
     the run purges the other project's aged entries and skips the held
     subtree and the install-wide entries, its summary line names both
     skips and the holder's op, and the holder still holds its lock
     afterwards; with the lock free the next run purges all three.
 10. While a subtree is being swept, a second process asking for that
     project's wake-chain lock is granted it at once. A lock a second
     process takes after the plan is made, or while the purge stops a
     process in a planned folder, keeps everything of that sweep still
     planned, the log saying the lock is held; the free project's subtree
     is swept as before.
 11. A project-less run sweeps the install-wide entries once, and
     --temp-only and the full run's Step 6 plan the same removals.
 12. On a fixture of every name on the temp name list at one day and one
     minute old, with unlisted install-wide names, provider session
     folders, a live task's worktree and the stop file, --temp-only
     --dry-run lists exactly the expected removals and removes nothing.
 13. [cleanup] scratch_max_days decides agent scratch's fate, and 0 keeps
     it at any age.
 14. Seven skipped install-wide sweeps in a row, counted across cleanup.sh
     and cleanup_logs.sh runs, write exactly one operator inbox entry to the
     project whose lock was held (a real flock from a second process); the
     eighth writes none; a completed sweep resets the count, so seven more
     write one new entry. Every run exits 0, with the entry, without it and
     when the inbox write fails, and a failed write changes no sweep.
 15. A subtree the planner cannot read is named in a WARNING saying its
     planning failed and nothing in it was removed; the planner command
     that WARNING prints, pointed at a readable directory, prints a plan
     and exits 0 when run from / with PYTHONPATH unset.
 16. Step 4 deletes archived debug logs (kanban-wide and per project)
     older than the log retention and keeps newer ones; --dry-run lists
     each file it would delete and deletes nothing.

Every invocation runs against a throwaway kanban root built under pytest's
tmp_path with all five live-install names (PGAI_AGENT_KANBAN_ROOT_PATH,
KANBAN_ROOT, PGAI_TASKS_DIR, PGAI_PROJECT_ROOT, PGAI_AGENT_KANBAN_TEMP_DIR)
set or cleared, PGAI_PROJECT_NAME cleared, and HOME pointed at an empty
directory so no user-level config file can redirect a path. Nothing here
points cleanup.sh at the live install.
"""

from __future__ import annotations

import fcntl
import os
import pathlib
import re
import shlex
import subprocess
import textwrap
import time
import uuid

import pytest

from pgai_agent_kanban.lib import temp_names
from tests.unit.shell_harness import run_bash

_CLEANUP_SCRIPT = "scripts/cleanup/cleanup.sh"
_PROJECTS = ("alpha", "beta")

# team/ -- this file lives at team/tests/unit/.
_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TEMPLATE_DIR = _TEAM_DIR / "templates" / "install"
_TEMPLATE_GLOBS = ("crontab*.example", "pseudocron-*.cfg.example")

# A scheduled cleanup.sh job line, commented-out or live: the script path
# always carries its cleanup/ directory, which prose mentions of
# "cleanup.sh" in template comments do not. The arguments run up to the
# first output redirection (or end of line); a quote closing a quoted script
# path is not part of them.
_INVOCATION_RE = re.compile(r"\S*/cleanup/cleanup\.sh\b[\"']?(?P<args>[^>\n]*)")


def _diagnostic(result) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _snapshot(root: pathlib.Path) -> set[str]:
    """Return the set of relative paths for every file under *root*."""
    if not root.exists():
        return set()
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def _sandbox_env(root: pathlib.Path, home: pathlib.Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    return {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "temp"),
        # Cleared so each per-project child derives its own paths from the
        # sandbox root instead of refusing on an inherited export.
        "PGAI_TASKS_DIR": "",
        "PGAI_PROJECT_ROOT": "",
        # Cleared so the project-less path is the one under test.
        "PGAI_PROJECT_NAME": "",
        "HOME": str(home),
        # Cleared so the stop file and scratch rule are the sandbox's defaults.
        "STOP_FILE": "",
        "PGAI_CLEANUP_SCRATCH_MAX_DAYS": "",
    }


def _seed_project(root: pathlib.Path, name: str, *, release_state: bool = True) -> pathlib.Path:
    """Create a minimal project tree a full cleanup run walks, including one
    terminal task folder old enough for Step 2 to count it. Returns the
    project's tasks directory."""
    project_dir = root / "projects" / name
    tasks_dir = project_dir / "tasks"
    task_dir = tasks_dir / f"CLAUDE-{name}-old-terminal-task"
    task_dir.mkdir(parents=True)
    (project_dir / "requirements").mkdir()
    status_file = task_dir / "status.md"
    status_file.write_text("## State\nDONE\n", encoding="utf-8")
    old_time = time.time() - (10 * 86400)
    os.utime(status_file, (old_time, old_time))
    if release_state:
        (project_dir / "release-state.md").write_text(
            "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n" "## RC Opened By Task\nnone\n",
            encoding="utf-8",
        )
    return tasks_dir


def _seed_registry(root: pathlib.Path, names=_PROJECTS) -> None:
    lines = []
    for priority, name in enumerate(names, start=1):
        lines.append(f"[project:{name}]\npriority = {priority}\n")
    (root / "projects.cfg").write_text("\n".join(lines), encoding="utf-8")


def _two_project_sandbox(tmp_path: pathlib.Path) -> tuple[pathlib.Path, dict[str, pathlib.Path]]:
    root = tmp_path / "kanban_root"
    (root / "logs" / "agents").mkdir(parents=True)
    tasks = {name: _seed_project(root, name) for name in _PROJECTS}
    _seed_registry(root)
    return root, tasks


# ---------------------------------------------------------------------------
# 1. Project-less dry-run runs every registered project
# ---------------------------------------------------------------------------


def test_projectless_dry_run_runs_every_registered_project(tmp_path: pathlib.Path) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    seeded = {name: tasks[name] / f"CLAUDE-{name}-old-terminal-task" / "status.md" for name in _PROJECTS}

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "no project specified" not in result.stdout + result.stderr, _diagnostic(result)
    assert "running once per registered project (2): alpha beta" in result.stdout, _diagnostic(result)
    for name in _PROJECTS:
        # Each project's own run walked its own tasks directory ...
        assert (
            f"Step 2: report terminal task folders in {tasks[name]} (none are deleted) ---" in result.stdout
        ), _diagnostic(result)
        # ... and logged exactly one result line.
        assert result.stdout.count(f"cleanup: project '{name}': ok") == 1, _diagnostic(result)
        # The old terminal folder is counted, never deleted.
        assert seeded[name].is_file(), _diagnostic(result)
    assert "per-project runs complete: 2 ok, 0 failed" in result.stdout, _diagnostic(result)
    # Registry order is preserved: alpha (priority 1) runs before beta.
    assert result.stdout.index("project 'alpha': ok") < result.stdout.index("project 'beta': ok")


# ---------------------------------------------------------------------------
# 2. A failing project is reported, the rest still run, exit is non-zero
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through a read-only directory")
def test_projectless_run_continues_past_a_failing_project_and_exits_nonzero(
    tmp_path: pathlib.Path,
) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    # alpha's run refuses: its briefs archive directory is not writable,
    # which only a deleting run checks.
    briefs_archive = tasks["alpha"] / "archive" / "briefs"
    briefs_archive.mkdir(parents=True)
    briefs_archive.chmod(0o500)

    try:
        result = run_bash(
            tmp_path,
            f"bash {_CLEANUP_SCRIPT}",
            extra_env=_sandbox_env(root, tmp_path / "home"),
        )
    finally:
        briefs_archive.chmod(0o700)

    assert result.returncode != 0, _diagnostic(result)
    assert "cleanup: project 'alpha': FAILED (exit 1)" in result.stdout, _diagnostic(result)
    assert "cleanup: project 'beta': ok" in result.stdout, _diagnostic(result)
    assert "per-project runs complete: 1 ok, 1 failed" in result.stdout, _diagnostic(result)
    # The failing child's own error reached the operator.
    assert f"ERROR: archive directory not writable: {briefs_archive}" in result.stdout, _diagnostic(result)
    # The run's closing result line says how many per-project runs failed.
    assert result.stdout.rstrip().splitlines()[-1].endswith("cleanup: result: 1 of 2 failed"), _diagnostic(result)


# ---------------------------------------------------------------------------
# 2a. A project without release-state.md is cleaned; one with it logs its
#     last released version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "deleting"])
def test_project_without_release_state_logs_the_absence_and_runs_its_steps(
    tmp_path: pathlib.Path, dry_run: bool
) -> None:
    root = tmp_path / "kanban_root"
    (root / "logs" / "agents").mkdir(parents=True)
    tasks = _seed_project(root, "alpha", release_state=False)
    _seed_registry(root, ("alpha",))
    project_state = root / "projects" / "alpha" / "release-state.md"
    flag = " --dry-run" if dry_run else ""

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project alpha{flag}",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    output = result.stdout + result.stderr
    # The absence line names the project's own file, never one at the root.
    assert (
        f"release-state.md not found at {project_state}; last released version not available" in result.stdout
    ), _diagnostic(result)
    assert f"{root}/release-state.md" not in output, _diagnostic(result)
    assert "ERROR" not in output, _diagnostic(result)
    assert "last_released=n/a" in result.stdout, _diagnostic(result)
    # The run went on to its steps and finished.
    assert f"Step 2: report terminal task folders in {tasks} (none are deleted) ---" in result.stdout, _diagnostic(
        result
    )
    assert result.stdout.count("cleanup: cleanup complete") == 1, _diagnostic(result)
    assert not project_state.exists(), "cleanup must not create release-state.md"


def test_project_with_release_state_logs_its_last_released_version(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "kanban_root"
    (root / "logs" / "agents").mkdir(parents=True)
    _seed_project(root, "alpha")
    _seed_registry(root, ("alpha",))
    state = root / "projects" / "alpha" / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8") + "\n## Last Released\nv1.2.3\n", encoding="utf-8")

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project alpha --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "last_released=v1.2.3" in result.stdout, _diagnostic(result)
    assert "release-state.md not found" not in result.stdout + result.stderr, _diagnostic(result)


# ---------------------------------------------------------------------------
# 3. --trivial-only and --temp-only work without --project
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode_flag", ["--trivial-only", "--temp-only"])
def test_projectless_single_purge_modes_succeed(tmp_path: pathlib.Path, mode_flag: str) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    mode = mode_flag.removeprefix("--")

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} {mode_flag} --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "no project specified" not in result.stdout + result.stderr, _diagnostic(result)
    assert result.stdout.count(f"cleanup complete ({mode})") == len(_PROJECTS), _diagnostic(result)
    for name in _PROJECTS:
        assert f"cleanup: project '{name}': ok" in result.stdout, _diagnostic(result)
    # The single-purge modes never reach the full run's steps.
    assert "Step 2:" not in result.stdout, _diagnostic(result)


# ---------------------------------------------------------------------------
# 4. --project <p> runs only that project
# ---------------------------------------------------------------------------


def test_project_flag_runs_only_the_named_project(tmp_path: pathlib.Path) -> None:
    root, tasks = _two_project_sandbox(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project beta --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "running once per registered project" not in result.stdout, _diagnostic(result)
    assert "cleanup: project '" not in result.stdout, _diagnostic(result)
    assert (
        f"Step 2: report terminal task folders in {tasks['beta']} (none are deleted) ---" in result.stdout
    ), _diagnostic(result)
    assert str(tasks["alpha"]) not in result.stdout, _diagnostic(result)
    assert result.stdout.count("cleanup: cleanup complete") == 1, _diagnostic(result)


# ---------------------------------------------------------------------------
# 5. No registered project: logged no-op
# ---------------------------------------------------------------------------


def test_projectless_run_with_no_registered_project_is_a_logged_noop(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "kanban_root"
    root.mkdir()

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "no project registered in" in result.stdout, _diagnostic(result)
    assert "nothing to clean" in result.stdout, _diagnostic(result)
    assert "Step " not in result.stdout, _diagnostic(result)
    assert "ERROR" not in result.stderr, _diagnostic(result)


# ---------------------------------------------------------------------------
# 6. Both roots unset: fail closed, never read the $HOME registry
# ---------------------------------------------------------------------------


def test_projectless_run_with_both_roots_unset_fails_closed(tmp_path: pathlib.Path, monkeypatch) -> None:
    """With neither root variable set and no shell-env beside the script,
    the run must refuse before iterating any registry. HOME points at a
    decoy holding one at $HOME/pgai_agent_kanban/projects.cfg."""
    decoy_home = tmp_path / "decoy_home"
    decoy_root = decoy_home / "pgai_agent_kanban"
    decoy_root.mkdir(parents=True)
    _seed_registry(decoy_root)
    before = _snapshot(decoy_home)
    monkeypatch.delenv("KANBAN_ROOT", raising=False)
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --dry-run",
        extra_env={
            "HOME": str(decoy_home),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_TASKS_DIR": "",
            "PGAI_PROJECT_ROOT": "",
            "PGAI_PROJECT_NAME": "",
        },
    )

    assert result.returncode != 0, _diagnostic(result)
    assert "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at" in result.stderr, _diagnostic(
        result
    )
    assert "running once per registered project" not in result.stdout, _diagnostic(result)
    assert "cleanup: project '" not in result.stdout, _diagnostic(result)
    assert _snapshot(decoy_home) == before, _diagnostic(result)


# ---------------------------------------------------------------------------
# 16. Step 4 prunes archived debug logs older than the log retention
# ---------------------------------------------------------------------------


def _debug_archives(root: pathlib.Path) -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    """One archived debug log past the 30-day default retention and one newer, kanban-wide and per project."""
    old_files, new_files = [], []
    for logs in (root / "logs", *(root / "projects" / name / "logs" for name in _PROJECTS)):
        archive = logs / "debug" / "archive"
        archive.mkdir(parents=True)
        old, new = archive / "20200101-coder.log", archive / "20260101-coder.log"
        old.write_text("old\n", encoding="utf-8")
        new.write_text("new\n", encoding="utf-8")
        _age(old, 40 * 86400)
        _age(new, 5 * 86400)
        old_files.append(old)
        new_files.append(new)
    return old_files, new_files


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real"])
def test_step_four_deletes_archived_debug_logs_older_than_the_retention(tmp_path: pathlib.Path, dry_run: bool) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    old_files, new_files = _debug_archives(root)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --project alpha{' --dry-run' if dry_run else ''}",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    prefix = "[DRY-RUN] delete archived log" if dry_run else "cleanup: delete archived log"
    for old in old_files:
        assert f"(older than 30d): {old}" in result.stdout, _diagnostic(result)
        assert old.exists() is dry_run, _diagnostic(result)
    assert result.stdout.count(prefix) == len(old_files), _diagnostic(result)
    for new in new_files:
        assert new.exists(), _diagnostic(result)
        assert str(new) not in result.stdout, _diagnostic(result)


_RESULT_LINE = re.compile(r"^\[[^]]+\] cleanup: result: (?P<text>.+)$", re.MULTILINE)


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real"])
def test_a_completed_run_ends_with_one_result_line_summing_its_project_runs(
    tmp_path: pathlib.Path, dry_run: bool
) -> None:
    """Each per-project run closes with its own result line; the project-less run's last line sums
    their counts ("cleaned N", "would clean N" under --dry-run), and a run that changed nothing
    reads "nothing to do"."""
    root, _tasks = _two_project_sandbox(tmp_path)
    old_files, _new_files = _debug_archives(root)
    flag = " --dry-run" if dry_run else ""

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT}{flag}", extra_env=_sandbox_env(root, tmp_path / "home"))

    assert result.returncode == 0, _diagnostic(result)
    texts = [match["text"] for match in _RESULT_LINE.finditer(result.stdout)]
    assert len(texts) == len(_PROJECTS) + 1, _diagnostic(result)
    verb = "would clean" if dry_run else "cleaned"
    counts = [0 if text == "nothing to do" else int(text.removeprefix(f"{verb} ")) for text in texts]
    assert texts[-1] == f"{verb} {counts[-1]}" and counts[-1] == sum(counts[:-1]), _diagnostic(result)
    # A real run deletes each old archive once; a preview leaves them, so every project's run previews
    # the framework-wide ones again.
    assert counts[-1] >= len(old_files) if dry_run else counts[-1] == len(old_files), _diagnostic(result)
    assert _RESULT_LINE.match(result.stdout.rstrip().splitlines()[-1]), _diagnostic(result)
    assert not list((root / "temp").glob("cleanup-result-tally.*")), "the run's tally is removed at exit"

    if not dry_run:
        again = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT}", extra_env=_sandbox_env(root, tmp_path / "home"))
        assert again.returncode == 0, _diagnostic(again)
        assert again.stdout.rstrip().splitlines()[-1].endswith("cleanup: result: nothing to do"), _diagnostic(again)


# ---------------------------------------------------------------------------
# 7. Shipped template invocations never fail for lack of a project
# ---------------------------------------------------------------------------


def _template_invocations() -> list[tuple[str, str]]:
    """Return (template filename, argument string) for every cleanup.sh job
    line -- live or commented-out -- in the shipped crontab and pseudocron
    templates."""
    found = []
    for pattern in _TEMPLATE_GLOBS:
        for path in sorted(_TEMPLATE_DIR.glob(pattern)):
            for line in path.read_text(encoding="utf-8").splitlines():
                match = _INVOCATION_RE.search(line)
                if match:
                    found.append((path.name, match.group("args").strip()))
    return found


_INVOCATIONS = _template_invocations()


def test_every_shipped_template_schedules_cleanup() -> None:
    """Every crontab and pseudocron template carries at least one cleanup.sh
    job line, so the parametrized check below is never vacuous, and every
    crontab template keeps the bare weekly line operators already have
    installed."""
    templates = sorted(p.name for pattern in _TEMPLATE_GLOBS for p in _TEMPLATE_DIR.glob(pattern))
    assert templates, f"no templates found under {_TEMPLATE_DIR}"
    with_invocation = {name for name, _args in _INVOCATIONS}
    missing = [name for name in templates if name not in with_invocation]
    assert not missing, f"templates with no cleanup.sh job line: {missing}"
    for name in templates:
        if name.startswith("crontab"):
            assert (name, "") in _INVOCATIONS, f"{name} no longer carries the bare weekly cleanup.sh line"


@pytest.mark.parametrize(
    ("template", "args"),
    _INVOCATIONS,
    ids=[f"{name}:{args or 'bare'}" for name, args in _INVOCATIONS],
)
def test_template_cleanup_invocation_succeeds_without_a_project(
    tmp_path: pathlib.Path, template: str, args: str
) -> None:
    """Runs the template's own arguments exactly as scheduled (no --dry-run
    added) against a two-project sandbox root."""
    root, _tasks = _two_project_sandbox(tmp_path)
    argv = " ".join(shlex.quote(a) for a in shlex.split(args))

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} {argv}",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, f"{template}: cleanup.sh {args}\n" + _diagnostic(result)
    assert "no project specified" not in result.stdout + result.stderr, _diagnostic(result)
    if "--project" not in args:
        for name in _PROJECTS:
            assert f"cleanup: project '{name}': ok" in result.stdout, _diagnostic(result)


# ---------------------------------------------------------------------------
# 8. --temp-only judges each project's worktrees against its own tasks
# ---------------------------------------------------------------------------


def _task(tasks_dir: pathlib.Path, task_id: str, state: str) -> None:
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True)
    (task_dir / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def _worktree(temp: pathlib.Path, project: str, task_id: str) -> pathlib.Path:
    worktree = temp / "projects" / project / "worktrees" / task_id
    worktree.mkdir(parents=True)
    (worktree / "untracked-work.txt").write_text("uncommitted\n", encoding="utf-8")
    return worktree


_DAY = 86400


def _age(path: pathlib.Path, seconds: float) -> None:
    """Set *path* and everything under it *seconds* old, with touch -d."""
    stamp = f"@{int(time.time() - seconds)}"
    subprocess.run(["find", str(path), "-exec", "touch", "-h", "-d", stamp, "{}", "+"], check=True, timeout=30)


def _project_cfgs(root: pathlib.Path, names=_PROJECTS) -> None:
    for name in names:
        (root / "projects" / name / "project.cfg").write_text(f"[project]\nproject_name = {name}\n", encoding="utf-8")


def test_temp_only_keeps_live_task_worktrees_per_project(tmp_path: pathlib.Path) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    temp = root / "temp"
    _project_cfgs(root)
    _task(tasks["alpha"], "CODER-20260101-001-alpha-working", "WORKING")
    _task(tasks["alpha"], "CODER-20260101-002-alpha-done", "DONE")
    _task(tasks["beta"], "CODER-20260101-003-beta-working", "WORKING")
    _task(tasks["beta"], "TESTER-20260101-004-beta-blocked", "BLOCKED")

    alpha_working = _worktree(temp, "alpha", "CODER-20260101-001-alpha-working")
    alpha_done = _worktree(temp, "alpha", "CODER-20260101-002-alpha-done")
    beta_working = _worktree(temp, "beta", "CODER-20260101-003-beta-working")
    beta_blocked = _worktree(temp, "beta", "TESTER-20260101-004-beta-blocked")
    # Named after alpha's live task, but under beta: beta has no such task.
    beta_stray = _worktree(temp, "beta", "CODER-20260101-001-alpha-working")
    foreign = temp / "projects" / "alpha" / "agent-notes"
    foreign.mkdir(parents=True)
    allowlisted = temp / "projects" / "alpha" / "pgai_tmp.abc123"
    allowlisted.write_text("scratch\n", encoding="utf-8")
    for aged in (alpha_working, alpha_done, beta_working, beta_blocked, beta_stray, allowlisted):
        _age(aged, 3 * _DAY)

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --temp-only",
        extra_env=_sandbox_env(root, tmp_path / "home"),
    )

    assert result.returncode == 0, _diagnostic(result)
    for kept in (alpha_working, beta_working, beta_blocked):
        assert (kept / "untracked-work.txt").exists(), f"live task worktree removed: {kept}\n" + _diagnostic(result)
    assert not alpha_done.exists(), "a DONE task's worktree must be removed\n" + _diagnostic(result)
    assert (
        not beta_stray.exists()
    ), "beta's worktrees are judged against beta's tasks, where this task does not exist\n" + _diagnostic(result)
    assert foreign.is_dir(), "young agent scratch in a project temp dir is kept"
    assert not allowlisted.exists(), "an aged listed transient in a project temp dir is purged"
    assert (temp / "projects" / "alpha").is_dir() and (temp / "projects" / "beta").is_dir()


def test_a_shared_worktree_base_judges_each_worktree_against_the_project_that_owns_it(
    tmp_path: pathlib.Path,
) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    temp = root / "temp"
    _project_cfgs(root)
    (root / "kanban.cfg").write_text(f"[paths]\nworktree_base = {temp / 'worktrees'}\n", encoding="utf-8")
    _task(tasks["alpha"], "CODER-20260101-011-alpha-done", "DONE")
    _task(tasks["beta"], "TESTER-20260101-012-beta-blocked", "BLOCKED")
    shared = {}
    for task_id in ("CODER-20260101-011-alpha-done", "TESTER-20260101-012-beta-blocked", "CODER-20260101-013-nobody"):
        shared[task_id] = temp / "worktrees" / task_id
        shared[task_id].mkdir(parents=True)
        (shared[task_id] / "untracked-work.txt").write_text("uncommitted\n", encoding="utf-8")
        _age(shared[task_id], 30 * _DAY)

    result = run_bash(
        tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=_sandbox_env(root, tmp_path / "home"), timeout=90
    )

    assert result.returncode == 0, _diagnostic(result)
    assert (
        shared["TESTER-20260101-012-beta-blocked"] / "untracked-work.txt"
    ).exists(), "the second project's BLOCKED task's worktree was removed\n" + _diagnostic(result)
    assert not shared["CODER-20260101-011-alpha-done"].exists(), _diagnostic(result)
    assert not shared["CODER-20260101-013-nobody"].exists(), "a worktree no project names goes by age\n" + _diagnostic(
        result
    )
    assert "install-wide entries: swept" in _temp_purge_line(result.stdout), _diagnostic(result)


# ---------------------------------------------------------------------------
# 9-13. The per-project, age-based temp purge
# ---------------------------------------------------------------------------

_LOCK_PROVENANCE = "scripts/lib/lock_provenance.sh"
_REMOVE_LINE = re.compile(r"temp purge \((?P<label>[^)]*)\): remove (?P<path>\S+) -- ")
_OLD = _DAY + 60  # one day and one minute


def _lock_file(root: pathlib.Path, project: str) -> pathlib.Path:
    return root / "locks" / f"repo-wake-{project}.lock"


class _ChainLockHolder:
    """A second process holding *project*'s chain lock through a real flock,
    with provenance, as a wake chain would, until release(); kill() in
    teardown stops it pass or fail."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path, project: str) -> None:
        self.lock_file = _lock_file(root, project)
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        tag = uuid.uuid4().hex[:8]
        self.ready = tmp_path / f"holder-ready-{tag}"
        self.done = tmp_path / f"holder-done-{tag}"
        script = textwrap.dedent(f"""\
            source {_LOCK_PROVENANCE}
            fd=""
            pgai_lock_acquire "{self.lock_file}" coder "$$" "wake-chain:{project}" none fd || exit 3
            touch "{self.ready}"
            while [[ ! -f "{self.done}" ]]; do sleep 0.05; done
            pgai_lock_release "{self.lock_file}" "$fd"
        """)
        self.proc = subprocess.Popen(
            ["bash", "-c", script],
            cwd=str(_TEAM_DIR),
            env={**os.environ, "KANBAN_ROOT": str(root), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)},
            start_new_session=True,
        )
        deadline = time.time() + 15
        while not self.ready.exists() and time.time() < deadline and self.proc.poll() is None:
            time.sleep(0.05)
        if not self.ready.exists():
            self.kill()
            raise AssertionError(f"the chain lock holder for {project} did not start")

    def holds(self) -> bool:
        """True while the holder is alive and a non-blocking flock from here is refused."""
        if self.proc.poll() is not None:
            return False
        with open(self.lock_file, "rb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False

    def release(self) -> None:
        self.done.touch()
        self.proc.wait(timeout=15)

    def kill(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, 9)
            except ProcessLookupError:
                pass  # exited between the poll and the kill
            self.proc.wait(timeout=10)


@pytest.fixture
def chain_lock():
    started: list[_ChainLockHolder] = []

    def start(tmp_path: pathlib.Path, root: pathlib.Path, project: str) -> _ChainLockHolder:
        holder = _ChainLockHolder(tmp_path, root, project)
        started.append(holder)
        return holder

    yield start
    for holder in started:
        holder.kill()


def _aged(path: pathlib.Path, seconds: float = _OLD, *, directory: bool = True) -> pathlib.Path:
    """An entry *seconds* old: a folder holding one file, or a file."""
    if directory:
        path.mkdir(parents=True)
        (path / "inside.txt").write_text("x\n", encoding="utf-8")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    _age(path, seconds)
    return path


def _temp_purge_line(stdout: str) -> str:
    """The summary line of the run that swept."""
    lines = [l for l in stdout.splitlines() if "cleanup: temp_purge:" in l and "not swept" not in l]
    assert len(lines) == 1, stdout
    return lines[0]


def test_a_held_chain_lock_skips_its_subtree_and_the_install_wide_entries(
    tmp_path: pathlib.Path, chain_lock
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    temp = root / "temp"
    alpha_old = _aged(temp / "projects" / "alpha" / "pgai_tmp.alpha")
    beta_old = _aged(temp / "projects" / "beta" / "pgai_tmp.beta")
    install_old = _aged(temp / "cm-release-hook.Ab12Cd", directory=False)
    holder = chain_lock(tmp_path, root, "beta")

    result = run_bash(
        tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=_sandbox_env(root, tmp_path / "home"), timeout=90
    )

    assert result.returncode == 0, _diagnostic(result)
    assert not alpha_old.exists(), _diagnostic(result)
    assert beta_old.exists() and install_old.exists(), _diagnostic(result)
    summary = _temp_purge_line(result.stdout)
    assert "skipped: beta (chain lock held, op=wake-chain:beta)" in summary, summary
    assert "install-wide entries: skipped" in summary and "op=wake-chain:beta" in summary.split("install-wide")[1]
    assert "project subtrees swept: alpha;" in summary, summary
    assert holder.holds(), "the purge must never release or take over a lock another process holds"
    assert f"pid={holder.proc.pid}" in _lock_file(root, "beta").read_text(encoding="utf-8")

    holder.release()
    again = run_bash(
        tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only", extra_env=_sandbox_env(root, tmp_path / "home"), timeout=90
    )

    assert again.returncode == 0, _diagnostic(again)
    assert not beta_old.exists() and not install_old.exists(), _diagnostic(again)
    summary = _temp_purge_line(again.stdout)
    assert "project subtrees swept: alpha, beta; skipped: none; install-wide entries: swept" in summary, summary


def test_a_wake_chain_lock_is_granted_at_once_while_a_subtree_is_swept(tmp_path: pathlib.Path) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    lock_file = _lock_file(root, "alpha")
    lock_file.parent.mkdir(parents=True)
    lock_file.touch()
    slow = _aged(root / "temp" / "projects" / "alpha" / "pgai_tmp.slow")
    marker = f"pgai-sweep-window-{uuid.uuid4().hex[:10]}"
    # Ignores SIGTERM, so the purge waits out KILL_GRACE_SECONDS before
    # removing its folder: the window the lock request lands in.
    rooted = subprocess.Popen(
        ["bash", "-c", f"trap '' TERM; exec -a {marker} sleep 600"],
        cwd=str(slow),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    out_file = tmp_path / "cleanup.out"
    env = {**os.environ, **_sandbox_env(root, tmp_path / "home"), "KILL_GRACE_SECONDS": "4"}
    try:
        with open(out_file, "wb") as out:
            sweep = subprocess.Popen(
                ["bash", _CLEANUP_SCRIPT, "--project", "alpha", "--temp-only"],
                cwd=str(_TEAM_DIR),
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.time() + 60
        while f"remove {slow} -- " not in out_file.read_text(errors="replace"):
            assert sweep.poll() is None and time.time() < deadline, out_file.read_text(errors="replace")
            time.sleep(0.05)
        ask = (
            f"source {_LOCK_PROVENANCE}; fd=''; "
            f'pgai_lock_acquire "{lock_file}" coder "$$" wake-chain:alpha none fd && echo granted; '
            f'pgai_lock_release "{lock_file}" "$fd"'
        )
        started = time.monotonic()
        asked = subprocess.run(
            ["bash", "-c", ask], cwd=str(_TEAM_DIR), env=env, capture_output=True, text=True, timeout=30
        )
        elapsed = time.monotonic() - started
        still_sweeping = sweep.poll() is None and slow.exists()
        sweep.wait(timeout=60)
    finally:
        if rooted.poll() is None:
            rooted.kill()
        rooted.wait(timeout=10)
        if "sweep" in locals() and sweep.poll() is None:
            os.killpg(sweep.pid, 9)
            sweep.wait(timeout=10)
    log = out_file.read_text(errors="replace")

    assert "granted" in asked.stdout, f"{asked.stdout}\n{asked.stderr}\n{log}"
    assert still_sweeping, log
    assert elapsed < 4, f"the chain lock took {elapsed:.1f}s to grant\n{log}"
    assert sweep.returncode == 0, log
    assert not slow.exists(), log


# The full run's sweep (temp_purge_sweep) with one hook: when HOOK_AT is
# "plan", the plan of HOOK_DIR is made and then a second process takes
# HOOK_LOCK; when it is "stop", the lock is taken as the purge starts
# stopping the processes in a planned folder. The holder keeps the lock
# until HOOK_DONE exists.
_HOOKED_SWEEP = f"""
DRY_RUN=false
TEAM_ROOT="$KANBAN_ROOT"
TEMP_ITEMS_PURGED=0
log() {{ echo "$*"; }}
log_action() {{ echo "$*"; }}
source scripts/lib/project_paths.sh
source scripts/lib/temp.sh
source scripts/lib/projects.sh
source scripts/lib/temp_purge.sh
take_the_lock() {{
    [[ -e "$HOOK_READY" ]] && return 0
    bash -c 'source {_LOCK_PROVENANCE}; fd=""
        pgai_lock_acquire "$HOOK_LOCK" coder "$$" "wake-chain:$HOOK_PROJECT" none fd || exit 3
        touch "$HOOK_READY"
        for _ in $(seq 600); do [[ -f "$HOOK_DONE" ]] && break; sleep 0.1; done
        pgai_lock_release "$HOOK_LOCK" "$fd"' </dev/null >/dev/null 2>&1 &
    for _ in $(seq 300); do [[ -e "$HOOK_READY" ]] && return 0; sleep 0.05; done
    echo "the hook could not take $HOOK_LOCK"
}}
eval "$(declare -f temp_purge_scan_root | sed '1s/temp_purge_scan_root/unhooked_scan_root/')"
temp_purge_scan_root() {{
    [[ "$HOOK_AT" == plan && "$1" == "$HOOK_DIR" ]] && take_the_lock >&2
    if [[ "$HOOK_AT" == stop && "$1" == "$HOOK_DIR" ]]; then echo each; else unhooked_scan_root "$1"; fi
}}
eval "$(declare -f pp_run_ops | sed '1s/pp_run_ops/unhooked_pp_run_ops/')"
pp_run_ops() {{
    if [[ "$HOOK_AT" == stop && "$1" == pgai_agent_kanban.lib.process_reap && " $* " != *" --dry-run "* \\
          && "$3" == "$HOOK_DIR"/* ]]; then
        take_the_lock >&2
    fi
    unhooked_pp_run_ops "$@"
}}
temp_purge_sweep
echo "cleanup: temp_purge: $TEMP_PURGE_SUMMARY"
"""


@pytest.mark.parametrize(
    ("hook_at", "scope"),
    [
        pytest.param("plan", "beta", id="taken-after-the-plan"),
        pytest.param("stop", "beta", id="taken-while-stopping-a-process"),
        pytest.param("plan", "install", id="install-wide-taken-after-the-plan"),
    ],
)
def test_a_lock_taken_after_the_plan_keeps_everything_still_planned(
    tmp_path: pathlib.Path, hook_at: str, scope: str
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    temp = root / "temp"
    alpha_old = _aged(temp / "projects" / "alpha" / "pgai_tmp.alpha")
    beta_old = [_aged(temp / "projects" / "beta" / f"pgai_tmp.beta{i}") for i in (1, 2)]
    install_old = [_aged(temp / f"e2e.Q1w2E{i}") for i in (1, 2)]
    lock_file = _lock_file(root, "beta")
    lock_file.parent.mkdir(parents=True)
    lock_file.touch()
    tag = uuid.uuid4().hex[:8]
    hook = {
        "HOOK_AT": hook_at,
        "HOOK_DIR": str(temp if scope == "install" else temp / "projects" / "beta"),
        "HOOK_LOCK": str(lock_file),
        "HOOK_PROJECT": "beta",
        "HOOK_READY": str(tmp_path / f"hook-ready-{tag}"),
        "HOOK_DONE": str(tmp_path / f"hook-done-{tag}"),
        "KILL_GRACE_SECONDS": "2",
    }
    try:
        result = run_bash(
            tmp_path, _HOOKED_SWEEP, extra_env={**_sandbox_env(root, tmp_path / "home"), **hook}, timeout=90
        )
    finally:
        pathlib.Path(hook["HOOK_DONE"]).touch()

    assert result.returncode == 0, _diagnostic(result)
    assert pathlib.Path(hook["HOOK_READY"]).exists(), "the hook never took the lock\n" + _diagnostic(result)
    summary = _temp_purge_line(result.stdout)
    assert not alpha_old.exists(), "a free project's subtree is swept as before\n" + _diagnostic(result)
    kept = install_old if scope == "install" else beta_old
    for path in kept:
        assert path.exists(), f"removed after the lock was taken: {path}\n" + _diagnostic(result)
        assert f"temp purge: keeping {path}: the lock {lock_file} is held (op=wake-chain:beta)" in result.stdout
    if scope == "install":
        assert all(not path.exists() for path in beta_old), _diagnostic(result)
        assert f"install-wide entries: stopped (a lock under {root}/locks was taken during the sweep: " in summary
        assert "project subtrees swept: alpha, beta;" in summary, summary
    else:
        assert "skipped: beta (chain lock taken during the sweep, op=wake-chain:beta)" in summary, summary
        assert "install-wide entries: skipped" in summary, summary
        assert all(path.exists() for path in install_old), _diagnostic(result)


def _mixed_fixture(root: pathlib.Path, tasks: dict[str, pathlib.Path]) -> set[str]:
    """Aged and young entries in both subtrees and install-wide; returns the paths the purge removes."""
    temp = root / "temp"
    _task(tasks["alpha"], "CODER-20260101-001-live", "WORKING")
    expected = {
        _aged(temp / "projects" / "alpha" / "pgai_tmp.old"),
        _aged(temp / "projects" / "alpha" / "agent-notes", 8 * _DAY),
        _aged(temp / "projects" / "beta" / "worktrees" / "CODER-20260101-009-gone"),
        _aged(temp / "e2e.Q1w2E3"),
    }
    _aged(temp / "projects" / "alpha" / "worktrees" / "CODER-20260101-001-live", 30 * _DAY)
    _aged(temp / "projects" / "beta" / "pgai_tmp.young", 3600)
    _aged(temp / "claude-1000", 30 * _DAY)
    _aged(temp / "operator-notes", 30 * _DAY)
    return {str(path) for path in expected}


def _planned_removals(stdout: str) -> set[str]:
    return {m.group("path") for m in _REMOVE_LINE.finditer(stdout)}


def test_one_sweep_per_run_and_the_same_decisions_from_temp_only_and_the_full_run(tmp_path: pathlib.Path) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    expected = _mixed_fixture(root, tasks)
    env = _sandbox_env(root, tmp_path / "home")

    bare = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --dry-run", extra_env=env, timeout=90)
    temp_only = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --project beta --temp-only --dry-run", extra_env=env)
    full = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --project beta --dry-run", extra_env=env)

    for result in (bare, temp_only, full):
        assert result.returncode == 0, _diagnostic(result)
    assert bare.stdout.count("temp purge: sweeping the install-wide entries") == 1, _diagnostic(bare)
    assert bare.stdout.count("temp purge: sweeping project subtree (project alpha)") == 1, _diagnostic(bare)
    assert "this cleanup run sweeps the temp tree once, in the run for project 'alpha'" in bare.stdout
    assert _planned_removals(bare.stdout) == expected, _diagnostic(bare)
    assert _planned_removals(temp_only.stdout) == expected, _diagnostic(temp_only)
    assert _planned_removals(full.stdout) == expected, _diagnostic(full)
    assert all(pathlib.Path(path).exists() for path in expected), "--dry-run removes nothing"
    assert list((root / "temp").glob("cleanup-temp-sweep.*")) == [], "the run's sweep record is removed at exit"


def _concrete_name(pattern: str) -> str:
    """A name *pattern* matches, with each * filled in."""
    return pattern.replace("*", "k7")


def test_dry_run_on_every_listed_name_lists_exactly_the_expected_removals(tmp_path: pathlib.Path) -> None:
    root, tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    temp = root / "temp"
    temp.mkdir()
    expected: set[str] = set()
    for entry in temp_names.TEMP_NAMES:
        name = _concrete_name(entry.pattern)
        assert temp_names.lookup(name) == entry, f"{name} does not answer {entry.pattern}"
        path = temp / name
        if entry.temp_class == temp_names.CONTAINER:
            if name == "detached":
                # detached/<task>/<job>/: the task folder holds a job, so only the job goes.
                inside = _aged(path / "CODER-20260101-005-done" / "run-1")
            elif name == "test-runs":
                # Only a unit-test scratch root goes; any other entry of test-runs/ is kept.
                inside = _aged(path / "pgai-test-run.k7")
                _aged(path / "CODER-20260101-005-done")
            else:
                inside = _aged(path / "CODER-20260101-005-done")
            _age(path, _OLD)
            expected.add(str(inside))
            continue
        _aged(path)
        if entry.temp_class in (temp_names.SELF, temp_names.PURGE) and entry.age_days * _DAY < _OLD:
            expected.add(str(path))
    # Kept whatever their age: unlisted names, provider session folders, a
    # live task's worktree and the stop file.
    for kept in ("operator-notes", "sandbox-Ab12Cd", "claude-1000", "codex-Xy12Zq", "gemini-a1b2"):
        _aged(temp / kept, 30 * _DAY)
    _task(tasks["alpha"], "CODER-20260101-001-live", "WORKING")
    _aged(temp / "projects" / "alpha" / "worktrees" / "CODER-20260101-001-live", 30 * _DAY)
    (temp / "wakeup" / "stop").write_text("", encoding="utf-8")
    _age(temp / "wakeup", _OLD)
    before = {str(p): p.lstat().st_mtime for p in temp.rglob("*")}

    result = run_bash(
        tmp_path,
        f"bash {_CLEANUP_SCRIPT} --temp-only --dry-run",
        extra_env=_sandbox_env(root, tmp_path / "home"),
        timeout=90,
    )

    assert result.returncode == 0, _diagnostic(result)
    planned = _planned_removals(result.stdout)
    assert sorted(planned - expected) == [], _diagnostic(result)
    assert sorted(expected - planned) == [], _diagnostic(result)
    assert f"keeping the operator stop file: {temp / 'wakeup' / 'stop'}" in result.stdout, _diagnostic(result)
    assert {str(p): p.lstat().st_mtime for p in temp.rglob("*")} == before, "--dry-run removes nothing"


@pytest.mark.parametrize(
    ("cfg", "env_days", "removed"),
    [
        pytest.param(None, "", True, id="default-7-removes-8-day-scratch"),
        pytest.param("[cleanup]\nscratch_max_days = 10\n", "", False, id="cfg-10-keeps-it"),
        pytest.param("[cleanup]\nscratch_max_days = 10\n", "5", True, id="environment-5-wins"),
        pytest.param("[cleanup]\nscratch_max_days = 0\n", "", False, id="cfg-0-keeps-it"),
    ],
)
def test_scratch_max_days_decides_agent_scratch(
    tmp_path: pathlib.Path, cfg: str | None, env_days: str, removed: bool
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    if cfg is not None:
        (root / "kanban.cfg").write_text(cfg, encoding="utf-8")
    scratch = _aged(root / "temp" / "projects" / "alpha" / "agent-notes", 8 * _DAY)
    young = _aged(root / "temp" / "projects" / "alpha" / "agent-draft", 3600)
    env = {**_sandbox_env(root, tmp_path / "home"), "PGAI_CLEANUP_SCRATCH_MAX_DAYS": env_days}

    result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --project alpha --temp-only", extra_env=env, timeout=60)

    assert result.returncode == 0, _diagnostic(result)
    assert scratch.exists() is not removed, _diagnostic(result)
    assert young.exists(), _diagnostic(result)


# ---------------------------------------------------------------------------
# 14. Seven skipped install-wide sweeps in a row write one inbox entry
# ---------------------------------------------------------------------------

_CLEANUP_LOGS_SCRIPT = "scripts/cleanup/cleanup_logs.sh"
_STREAK_SOURCE = "- **Source:** temp-purge"


def _inbox_text(root: pathlib.Path, project: str) -> str:
    path = root / "projects" / project / "operator-inbox.md"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _skip_runs(tmp_path: pathlib.Path, root: pathlib.Path, count: int) -> list:
    """*count* cleanup runs, cleanup.sh --temp-only and cleanup_logs.sh by turns."""
    env = _sandbox_env(root, tmp_path / "home")
    scripts = (f"bash {_CLEANUP_SCRIPT} --temp-only", f"bash {_CLEANUP_LOGS_SCRIPT}")
    return [run_bash(tmp_path, scripts[i % 2], extra_env=env, timeout=90) for i in range(count)]


def test_seven_skipped_sweeps_write_one_entry_and_a_completed_sweep_resets_the_count(
    tmp_path: pathlib.Path, chain_lock
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    install_old = _aged(root / "temp" / "cm-release-hook.Ab12Cd", directory=False)
    holder = chain_lock(tmp_path, root, "beta")

    six = _skip_runs(tmp_path, root, 6)
    assert [r.returncode for r in six] == [0] * 6, "\n".join(_diagnostic(r) for r in six)
    assert _STREAK_SOURCE not in _inbox_text(root, "beta"), "an entry was written before the seventh skip"

    seventh, eighth = _skip_runs(tmp_path, root, 2)
    assert seventh.returncode == 0 and eighth.returncode == 0, _diagnostic(seventh) + _diagnostic(eighth)
    assert "7 skipped install-wide sweeps in a row: operator inbox entry INBOX-0001 written to project beta" in (
        seventh.stdout
    ), _diagnostic(seventh)
    assert _inbox_text(root, "beta").count(_STREAK_SOURCE) == 1, "the eighth skip wrote a second entry"
    assert _STREAK_SOURCE not in _inbox_text(root, "alpha")
    assert install_old.exists(), "a skipped install-wide sweep removed an install-wide entry"
    assert holder.holds(), "the purge must never release or take over a lock another process holds"

    holder.release()
    swept = run_bash(
        tmp_path, f"bash {_CLEANUP_LOGS_SCRIPT}", extra_env=_sandbox_env(root, tmp_path / "home"), timeout=90
    )
    assert swept.returncode == 0, _diagnostic(swept)
    assert "install-wide entries: swept" in _temp_purge_line(swept.stdout), _diagnostic(swept)
    assert "the skip streak of 8" in swept.stdout, _diagnostic(swept)
    assert not install_old.exists(), _diagnostic(swept)
    assert not (root / "logs" / "temp-purge-install-skip.streak").exists()

    chain_lock(tmp_path, root, "beta")
    seven_more = _skip_runs(tmp_path, root, 7)
    assert [r.returncode for r in seven_more] == [0] * 7, "\n".join(_diagnostic(r) for r in seven_more)
    text = _inbox_text(root, "beta")
    assert text.count(_STREAK_SOURCE) == 2 and "### INBOX-0002" in text, text


def test_a_failed_inbox_write_changes_neither_the_exit_status_nor_the_sweep(
    tmp_path: pathlib.Path, chain_lock
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    (root / "projects" / "beta" / "operator-inbox.md").mkdir()  # the inbox write fails
    alpha_old = _aged(root / "temp" / "projects" / "alpha" / "pgai_tmp.alpha")
    chain_lock(tmp_path, root, "beta")

    runs = _skip_runs(tmp_path, root, 7)

    assert [r.returncode for r in runs] == [0] * 7, "\n".join(_diagnostic(r) for r in runs)
    assert "operator inbox entry for project beta was not written" in runs[-1].stdout, _diagnostic(runs[-1])
    assert not alpha_old.exists(), "the free project's subtree was not swept"
    assert "project subtrees swept: alpha;" in _temp_purge_line(runs[-1].stdout), _diagnostic(runs[-1])


# ---------------------------------------------------------------------------
# 15. A failed plan's WARNING names a planner command that runs anywhere
# ---------------------------------------------------------------------------

_PLAN_FAILED_LINE = re.compile(
    r"WARNING: temp purge: planning (?P<label>.+?) \((?P<dir>\S+)\) failed \(exit [1-9]\d*\); "
    r"nothing in it was removed\..*?a dry run of the planner alone:\s+(?P<command>.+?)\s*$",
    re.MULTILINE,
)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_a_failed_plan_names_a_planner_command_that_runs_as_printed_from_any_directory(
    tmp_path: pathlib.Path,
) -> None:
    root, _tasks = _two_project_sandbox(tmp_path)
    _project_cfgs(root)
    subtree = root / "temp" / "projects" / "alpha"
    kept = _aged(subtree / "pgai_tmp.alpha")
    _aged(root / "temp" / "projects" / "beta" / "pgai_tmp.beta")
    env = _sandbox_env(root, tmp_path / "home")
    subtree.chmod(0)  # the planner cannot list alpha's subtree, so its plan fails
    try:
        result = run_bash(tmp_path, f"bash {_CLEANUP_SCRIPT} --temp-only --dry-run", extra_env=env, timeout=90)
    finally:
        subtree.chmod(0o755)

    assert result.returncode == 0, _diagnostic(result)
    failed = [m for m in _PLAN_FAILED_LINE.finditer(result.stdout) if m.group("label") == "project alpha"]
    assert len(failed) == 1, _diagnostic(result)
    assert failed[0].group("dir") == str(subtree), _diagnostic(result)
    assert kept.exists(), _diagnostic(result)
    assert "skipped: alpha (plan failed)" in _temp_purge_line(result.stdout), _diagnostic(result)

    readable = tmp_path / "readable"
    entry = _aged(readable / "pgai_tmp.readable")
    words = shlex.split(failed[0].group("command"))
    words[words.index("--dir") + 1] = str(readable)
    no_pythonpath = {k: v for k, v in {**os.environ, **env}.items() if k != "PYTHONPATH"}
    ran = subprocess.run(
        ["bash", "-c", shlex.join(words)], cwd="/", env=no_pythonpath, capture_output=True, text=True, timeout=60
    )

    assert ran.returncode == 0, f"{shlex.join(words)}\n{_diagnostic(ran)}"
    plan = [line.split("\t") for line in ran.stdout.splitlines()]
    assert [(fields[0], fields[-1]) for fields in plan] == [("remove", str(entry))], _diagnostic(ran)
    assert entry.exists(), "the planner alone removes nothing"
