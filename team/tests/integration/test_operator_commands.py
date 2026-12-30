"""
test_operator_commands.py
=========================
Integration tests for operator commands end-to-end against a live temporary tree.

Commands covered:
  show        — emit task status.md or README.md; emit intake item content
  reset       — reset a task to BACKLOG; reset an intake item to open; refuse WORKING state
  close       — set task to DONE; close intake items; flip backlog marker to [x]
  wontdo      — mark a task WONT-DO; flip backlog marker to [x]
  delete      — delete a DONE task directory; guard refuses non-terminal items
  halt        — create per-project HALT file; idempotent; blocks discovery
  halt-global — create kanban-root HALT file; blocks all projects
  unhalt-global — remove kanban-root HALT file; resumes all projects
  halt-global / unhalt-global on a python3 older than 3.12 — the guard's refusal is
                the only error; a real sentinel failure keeps its own error key
  intake      — deposit a staged file into the correct intake directory; routes by prefix

Each test asserts both:
  - On-disk state after the command runs (task folder, status.md, HALT marker, etc.)
  - Queue-marker sync (task state matches the marker in its agent backlog file)

Design notes:
  - All tests use the two_project_root fixture (via the integration conftest) so
    they operate against a real temporary kanban tree with two projects.
  - bash script entrypoints are invoked via subprocess with PGAI_AGENT_KANBAN_ROOT_PATH
    pointed at the temp tree.  PYTHONPATH is set to the team/ directory so that
    the scripts can resolve python3 -m pgai_agent_kanban.ops.
  - All scratch is contained under pytest's tmp_path (inherited via two_project_root
    or tmp_path fixture).  No bare /tmp paths appear in this file.
  - Test names describe the behavior under test; no bug IDs, version numbers, or
    scaffolding labels appear in function names (roles/TESTER.md Anti-pattern 6).
  - No order dependence: each test is fully self-contained and isolated.
  - Scrubbed-env + foreign-cwd tests (see TestCloseShForeignCwd and
    TestHaltUnhaltGlobalScrubbedEnv) simulate the wake's cron-shaped environment:
    env -i with only HOME, PATH, and PGAI_AGENT_KANBAN_ROOT_PATH, invoked from a
    working directory other than the kanban root.  These tests verify that
    pp_run_ops resolves the package correctly without PYTHONPATH pre-set by the
    caller, and that all scripts function from an arbitrary cwd.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import time

import pytest

# ---------------------------------------------------------------------------
# Path helpers — resolved from this file's own location.
#
# File structure:
#   team/tests/integration/test_operator_commands.py
#                    └── team/tests/integration/    (this file)
#                        └── team/tests/
#                            └── team/
#                                └── <dev-tree-root>
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_SCRIPTS_DIR = _TEAM_DIR / "scripts"

_SHOW_SCRIPT = _SCRIPTS_DIR / "show.sh"
_SHOW_README_SCRIPT = _SCRIPTS_DIR / "show-readme.sh"
_RESET_SCRIPT = _SCRIPTS_DIR / "reset.sh"
_CLOSE_SCRIPT = _SCRIPTS_DIR / "close.sh"
_WONTDO_SCRIPT = _SCRIPTS_DIR / "wontdo.sh"
_DELETE_SCRIPT = _SCRIPTS_DIR / "delete.sh"
_HALT_SCRIPT = _SCRIPTS_DIR / "halt.sh"
_HALT_GLOBAL_SCRIPT = _SCRIPTS_DIR / "halt-global.sh"
_UNHALT_GLOBAL_SCRIPT = _SCRIPTS_DIR / "unhalt-global.sh"
_INTAKE_SCRIPT = _SCRIPTS_DIR / "intake.sh"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _operator_env(
    kanban_root: pathlib.Path,
    extra_env: dict | None = None,
) -> dict:
    """Build the environment an operator bash script runs under in these tests.

    Sets PGAI_AGENT_KANBAN_ROOT_PATH, KANBAN_ROOT and PYTHONPATH so the script
    operates against the caller's temp tree and can resolve
    python3 -m pgai_agent_kanban.ops.  Both root names point at the temp tree:
    an inherited KANBAN_ROOT that differs makes the bootstrap print its
    mismatch line on stderr ahead of the script's own output.

    Args:
        kanban_root: Path to the temporary kanban root (from two_project_root
                     or equivalent fixture).  Must exist.
        extra_env:   Optional additional environment variables.  Caller wins
                     on collision.

    Returns:
        A fresh environment dict suitable for subprocess.run / subprocess.Popen.
    """
    base_env = dict(os.environ)
    base_env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    base_env["KANBAN_ROOT"] = str(kanban_root)
    # PYTHONPATH must point at the team/ directory so that the scripts can
    # resolve `python3 -m pgai_agent_kanban.ops` (the package lives at
    # team/pgai_agent_kanban/).
    existing_pythonpath = base_env.get("PYTHONPATH", "")
    team_dir_str = str(_TEAM_DIR)
    if team_dir_str not in existing_pythonpath.split(os.pathsep):
        base_env["PYTHONPATH"] = team_dir_str + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    # Prevent live install from leaking through env-var lookup.
    base_env.pop("PGAI_DEV_TREE_PATH", None)
    if extra_env:
        base_env.update(extra_env)
    return base_env


def _run_operator(
    script: pathlib.Path,
    args: list[str],
    kanban_root: pathlib.Path,
    *,
    extra_env: dict | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess:
    """Run an operator bash script against a temporary kanban tree.

    Environment construction is _operator_env's; see it for what is set.

    Args:
        script:      Absolute path to the bash script.
        args:        Additional CLI arguments to pass to the script.
        kanban_root: Path to the temporary kanban root (from two_project_root
                     or equivalent fixture).  Must exist.
        extra_env:   Optional additional environment variables.  Caller wins
                     on collision.
        timeout:     Subprocess timeout in seconds.

    Returns:
        subprocess.CompletedProcess with returncode, stdout, stderr.
    """
    return subprocess.run(
        ["bash", str(script)] + args,
        capture_output=True,
        text=True,
        env=_operator_env(kanban_root, extra_env),
        cwd=str(kanban_root),
        timeout=timeout,
    )


def _run_operator_scrubbed_foreign_cwd(
    script: pathlib.Path,
    args: list[str],
    kanban_root: pathlib.Path,
    foreign_cwd: pathlib.Path,
    *,
    timeout: int = 30,
) -> subprocess.CompletedProcess:
    """Run an operator bash script with a scrubbed env from a foreign working directory.

    Simulates the wake's cron-shaped environment: env -i with only HOME, PATH,
    and PGAI_AGENT_KANBAN_ROOT_PATH.  The subprocess is invoked from *foreign_cwd*,
    which must NOT be the kanban root.  No PYTHONPATH is set in the environment —
    pp_run_ops must derive PYTHONPATH from its own file location.

    This shape exercises a production failure mode: bare
    ``python3 -m pgai_agent_kanban.*`` invocations failed because PYTHONPATH
    was not set and the working directory was not the kanban root.  Scripts that
    route through pp_run_ops must pass this test; scripts that do not will fail.

    Args:
        script:      Absolute path to the bash script.
        args:        Additional CLI arguments to pass to the script.
        kanban_root: Path to the temporary kanban root.
        foreign_cwd: Working directory for the subprocess.  Must exist and must
                     not be kanban_root (to test cwd-independence).
        timeout:     Subprocess timeout in seconds.

    Returns:
        subprocess.CompletedProcess with returncode, stdout, stderr.
    """
    scrubbed_env = {
        "HOME": str(pathlib.Path.home()),
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
    }

    return subprocess.run(
        ["bash", str(script)] + args,
        capture_output=True,
        text=True,
        env=scrubbed_env,
        cwd=str(foreign_cwd),
        timeout=timeout,
    )


def _build_task_folder(
    kanban_root: pathlib.Path,
    project_name: str,
    task_id: str,
    state: str = "BACKLOG",
) -> pathlib.Path:
    """Create a minimal task folder with status.md, README.md, artifacts/, and logs/.

    Also adds a queue entry (- [ ] <task_id>) to the appropriate agent backlog
    file so that marker-sync assertions can verify the backlog is updated.

    Args:
        kanban_root:  Kanban root path.
        project_name: Project the task belongs to.
        task_id:      Full task identifier (e.g. CODER-20260628-TEST-001-some-slug).
                      The agent prefix (first component) determines which backlog file
                      receives the queue marker.
        state:        Initial task state (default: BACKLOG).

    Returns:
        pathlib.Path — the created task directory.
    """
    task_dir = kanban_root / "projects" / project_name / "tasks" / task_id
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    (task_dir / "logs").mkdir(parents=True, exist_ok=True)

    (task_dir / "README.md").write_text(
        f"# {task_id}\n\n" f"## Role\nCODER\n\n" f"## Task ID\n{task_id}\n\n" f"## Goal\nIntegration test task.\n",
        encoding="utf-8",
    )

    (task_dir / "status.md").write_text(
        f"# Status\n\n"
        f"## Task\n{task_id}\n\n"
        f"## State\n{state}\n\n"
        f"## Summary\nIntegration test synthetic task.\n\n"
        f"## Artifacts\nnone\n\n"
        f"## Blockers\nnone\n\n"
        f"## Needs Human\nno\n",
        encoding="utf-8",
    )

    # Add a queue marker to the appropriate agent backlog.
    agent_prefix = task_id.split("-")[0].lower()
    backlog_file = kanban_root / "projects" / project_name / "tasks" / "queues" / f"{agent_prefix}_backlog.md"
    if backlog_file.exists():
        existing = backlog_file.read_text(encoding="utf-8")
        backlog_file.write_text(
            existing.rstrip() + f"\n- [ ] {task_id}\n",
            encoding="utf-8",
        )

    return task_dir


def _build_bug_file(
    kanban_root: pathlib.Path,
    project_name: str,
    bug_id: str = "BUG-0001",
    slug: str = "test-fix",
    status: str = "open",
) -> pathlib.Path:
    """Create a well-formed bug file in the project's bugs/ directory.

    Also adds a backlog marker to bug_backlog.md for marker-sync assertions.

    Args:
        kanban_root:  Kanban root path.
        project_name: Project whose bugs/ directory receives the file.
        bug_id:       BUG-NNNN identifier (4+ digits).
        slug:         Hyphenated slug suffix.
        status:       Value for the ## Status field (default: open).

    Returns:
        pathlib.Path to the created file.
    """
    bugs_dir = kanban_root / "projects" / project_name / "bugs"
    bugs_dir.mkdir(parents=True, exist_ok=True)
    bug_file = bugs_dir / f"{bug_id}-{slug}.md"
    bug_file.write_text(
        f"# {bug_id}: {slug}\n\n" f"## Status\n{status}\n\n" "## Summary\nTest bug file.\n",
        encoding="utf-8",
    )
    # Add a marker to bug_backlog.md.
    bug_backlog = kanban_root / "projects" / project_name / "tasks" / "queues" / "bug_backlog.md"
    if bug_backlog.exists():
        key = f"{bug_id}-{slug}"
        existing = bug_backlog.read_text(encoding="utf-8")
        bug_backlog.write_text(
            existing.rstrip() + f"\n- [ ] {key}\n",
            encoding="utf-8",
        )
    return bug_file


def _read_status_state(task_dir: pathlib.Path) -> str:
    """Extract the ## State value from a task's status.md."""
    text = (task_dir / "status.md").read_text(encoding="utf-8")
    match = re.search(r"##\s*State\s*\n\s*(\S+)", text)
    return match.group(1).strip() if match else ""


def _read_backlog_marker(
    kanban_root: pathlib.Path,
    project_name: str,
    task_id: str,
) -> str:
    """Return the marker character for task_id in the appropriate agent backlog.

    Looks for a line of the form: - [<char>] <task_id>
    Returns the marker character, or "" if the line is not found.
    """
    agent_prefix = task_id.split("-")[0].lower()
    backlog_file = kanban_root / "projects" / project_name / "tasks" / "queues" / f"{agent_prefix}_backlog.md"
    if not backlog_file.exists():
        return ""
    text = backlog_file.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"^\s*-\s+\[([^\]]*)\]\s+{re.escape(task_id)}\b",
        re.MULTILINE,
    )
    match = pattern.search(text)
    return match.group(1).strip() if match else ""


def _read_bug_backlog_marker(
    kanban_root: pathlib.Path,
    project_name: str,
    bug_key: str,
) -> str:
    """Return the marker character for bug_key in bug_backlog.md."""
    backlog_file = kanban_root / "projects" / project_name / "tasks" / "queues" / "bug_backlog.md"
    if not backlog_file.exists():
        return ""
    text = backlog_file.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"^\s*-\s+\[([^\]]*)\]\s+{re.escape(bug_key)}\b",
        re.MULTILINE,
    )
    match = pattern.search(text)
    return match.group(1).strip() if match else ""


# ---------------------------------------------------------------------------
# Tests: show command
# ---------------------------------------------------------------------------


class TestShowCommand:
    """show.sh emits task or intake item content to stdout without mutating state."""

    def test_show_emits_task_status_file(self, two_project_root: pathlib.Path) -> None:
        """show.sh --file status emits the task's status.md content to stdout.

        The status.md content must appear verbatim on stdout.  show.sh must
        exit 0 and must not modify any file on disk.
        """
        root = two_project_root
        task_id = "CODER-20260628-T001-show-status-test"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")
        original_content = (task_dir / "status.md").read_text(encoding="utf-8")

        result = _run_operator(
            _SHOW_SCRIPT,
            ["--project", "project-a", "--key", task_id, "--file", "status"],
            root,
        )

        assert result.returncode == 0, f"show.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert "BACKLOG" in result.stdout, f"Expected task state 'BACKLOG' in show output.\nstdout: {result.stdout}"
        # File must not have been mutated by show.
        assert (task_dir / "status.md").read_text(
            encoding="utf-8"
        ) == original_content, "show.sh must not modify status.md (read-only command)."

    def test_show_emits_task_readme_file(self, two_project_root: pathlib.Path) -> None:
        """show.sh --file readme emits the task's README.md content to stdout.

        Passing --file readme must switch to the README.md rather than the
        default status.md.  The README content is identifiable by the task_id
        in its heading.
        """
        root = two_project_root
        task_id = "CODER-20260628-T002-show-readme-test"
        _build_task_folder(root, "project-a", task_id)

        result = _run_operator(
            _SHOW_SCRIPT,
            ["--project", "project-a", "--key", task_id, "--file", "readme"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"show.sh --file readme exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            task_id in result.stdout
        ), f"Expected task_id {task_id!r} to appear in README output.\nstdout: {result.stdout}"

    def test_show_emits_bug_intake_content(self, two_project_root: pathlib.Path) -> None:
        """show.sh emits bug intake file content when the key identifies a bug.

        When the key resolves to a bug intake item rather than a task, show.sh
        must emit the bug file's content directly (no --file selection needed).
        """
        root = two_project_root
        bug_file = _build_bug_file(root, "project-a", bug_id="BUG-0100", slug="show-intake-test")

        result = _run_operator(
            _SHOW_SCRIPT,
            ["--project", "project-a", "--key", "BUG-0100-show-intake-test"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"show.sh for intake key exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            "BUG-0100" in result.stdout
        ), f"Expected the intake item's bug identifier to appear in show output.\nstdout: {result.stdout}"
        # Bug file must not have been mutated.
        assert bug_file.exists(), "show.sh must not delete the bug file."

    def test_show_returns_not_found_for_unknown_key(self, two_project_root: pathlib.Path) -> None:
        """show.sh exits with code 3 when the key is not found in the project.

        A key that does not match any task, bug, priority, or requirement must
        result in exit code 3 (not-found), not an unhandled error.
        """
        root = two_project_root

        result = _run_operator(
            _SHOW_SCRIPT,
            ["--project", "project-a", "--key", "CODER-99999999-MISSING-TASK"],
            root,
        )

        assert result.returncode == 3, (
            f"Expected exit code 3 (not found) for unknown key; got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


# ---------------------------------------------------------------------------
# Tests: show-readme command
# ---------------------------------------------------------------------------


class TestShowReadmeCommand:
    """show-readme.sh emits a task's README.md to stdout without mutating state.

    Task-key-only sibling of show.sh: same resolution ergonomics and
    not-found shape, but refuses ledger keys (bug/priority/requirement)
    instead of emitting their document.
    """

    def test_show_readme_emits_task_readme_file(self, two_project_root: pathlib.Path) -> None:
        """show-readme.sh prints the task's README.md verbatim to stdout.

        Output must match the on-disk README.md byte-for-byte, and the file
        must not be mutated by the read.
        """
        root = two_project_root
        task_id = "CODER-20260628-T003-show-readme-script-test"
        task_dir = _build_task_folder(root, "project-a", task_id)
        original_readme = (task_dir / "README.md").read_text(encoding="utf-8")

        result = _run_operator(
            _SHOW_README_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert (
            result.returncode == 0
        ), f"show-readme.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.stdout == original_readme, (
            "show-readme.sh output did not match tasks/<key>/README.md byte-for-byte.\n"
            f"stdout: {result.stdout!r}\nexpected: {original_readme!r}"
        )
        assert (task_dir / "README.md").read_text(
            encoding="utf-8"
        ) == original_readme, "show-readme.sh must not modify README.md (read-only command)."

    def test_show_readme_resolves_prefix_key(self, two_project_root: pathlib.Path) -> None:
        """show-readme.sh resolves a prefix key the same way show.sh does.

        A shortened key (agent+date+seq) that unambiguously matches one task
        directory must resolve to that task, mirroring show.sh's prefix-glob
        resolution behavior.
        """
        root = two_project_root
        task_id = "CODER-20260628-T004-show-readme-prefix-test"
        task_dir = _build_task_folder(root, "project-a", task_id)
        original_readme = (task_dir / "README.md").read_text(encoding="utf-8")
        prefix_key = "CODER-20260628-T004"

        result = _run_operator(
            _SHOW_README_SCRIPT,
            ["--project", "project-a", "--key", prefix_key],
            root,
        )

        assert result.returncode == 0, (
            f"show-readme.sh exited non-zero for prefix key.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert result.stdout == original_readme, (
            "show-readme.sh prefix resolution did not emit the matching task's README.md.\n"
            f"stdout: {result.stdout!r}\nexpected: {original_readme!r}"
        )

    def test_show_readme_refuses_ledger_key(self, two_project_root: pathlib.Path) -> None:
        """show-readme.sh refuses a bug (ledger) key with a prescriptive message.

        Task keys only: a bug/priority/requirement key must not be emitted.
        Instead show-readme.sh prints a prescriptive refusal line naming the
        key and directing the operator to show.sh, and exits non-zero.
        """
        root = two_project_root
        _build_bug_file(root, "project-a", bug_id="BUG-0101", slug="show-readme-refusal-test")
        bug_key = "BUG-0101-show-readme-refusal-test"

        result = _run_operator(
            _SHOW_README_SCRIPT,
            ["--project", "project-a", "--key", bug_key],
            root,
        )

        assert result.returncode != 0, (
            f"show-readme.sh must exit non-zero for a ledger key.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert bug_key in result.stderr, (
            f"Expected the refusal message to name the key {bug_key!r}.\n" f"stderr: {result.stderr}"
        )
        assert "show.sh" in result.stderr, (
            "Expected the refusal message to direct the operator to show.sh.\n" f"stderr: {result.stderr}"
        )
        assert result.stdout == "", f"show-readme.sh must not emit bug content on refusal.\nstdout: {result.stdout}"

    def test_show_readme_returns_not_found_for_unknown_key(self, two_project_root: pathlib.Path) -> None:
        """show-readme.sh exits with the same not-found shape as show.sh.

        A key that does not match any task, bug, priority, or requirement
        must result in exit code 3 and the standard not-found message.
        """
        root = two_project_root

        result = _run_operator(
            _SHOW_README_SCRIPT,
            ["--project", "project-a", "--key", "CODER-99999999-MISSING-TASK"],
            root,
        )

        assert result.returncode == 3, (
            f"Expected exit code 3 (not found) for unknown key; got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_show_readme_help_exits_zero(self, two_project_root: pathlib.Path) -> None:
        """show-readme.sh --help prints usage and exits 0 without requiring flags."""
        root = two_project_root

        result = _run_operator(_SHOW_README_SCRIPT, ["--help"], root)

        assert (
            result.returncode == 0
        ), f"show-readme.sh --help must exit 0.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert "Usage:" in result.stdout, f"Expected a Usage: line in --help output.\nstdout: {result.stdout}"


# ---------------------------------------------------------------------------
# Tests: reset command
# ---------------------------------------------------------------------------


class TestResetCommand:
    """reset.sh restores tasks and intake items to a re-pickable state."""

    def test_reset_sets_task_state_to_backlog(self, two_project_root: pathlib.Path) -> None:
        """reset.sh on a DONE task writes State=BACKLOG to status.md.

        The fundamental reset guarantee: after reset, the task is in BACKLOG
        state regardless of its previous terminal state.
        """
        root = two_project_root
        task_id = "CODER-20260628-T010-reset-to-backlog"
        task_dir = _build_task_folder(root, "project-a", task_id, state="DONE")

        result = _run_operator(
            _RESET_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"reset.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert _read_status_state(task_dir) == "BACKLOG", (
            f"Expected status.md ## State to be BACKLOG after reset.\n"
            f"Actual content:\n{(task_dir / 'status.md').read_text(encoding='utf-8')}"
        )

    def test_reset_flips_queue_marker_to_open(self, two_project_root: pathlib.Path) -> None:
        """reset.sh flips the agent queue marker from [x] to [ ] in the backlog file.

        Queue-marker sync: after a reset, the backlog marker for the task must
        reflect the open state (empty or space marker), not the terminal [x].
        """
        root = two_project_root
        task_id = "CODER-20260628-T011-reset-marker-sync"
        _build_task_folder(root, "project-a", task_id, state="DONE")

        # Pre-condition: mark the backlog marker as [x] to simulate a prior close.
        backlog_file = root / "projects" / "project-a" / "tasks" / "queues" / "coder_backlog.md"
        if backlog_file.exists():
            text = backlog_file.read_text(encoding="utf-8")
            text = text.replace(f"- [ ] {task_id}", f"- [x] {task_id}")
            backlog_file.write_text(text, encoding="utf-8")

        result = _run_operator(
            _RESET_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"reset.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        marker = _read_backlog_marker(root, "project-a", task_id)
        assert marker == "" or marker == " ", (
            f"Expected backlog marker to be open (space or empty) after reset, got: {marker!r}.\n"
            f"backlog content:\n{backlog_file.read_text(encoding='utf-8')}"
        )

    def test_reset_refuses_task_in_working_state(self, two_project_root: pathlib.Path) -> None:
        """reset.sh refuses to reset a task whose state is WORKING (exit code 2).

        A task in WORKING state may be actively held by an agent.  reset.sh
        must exit with code 2 and leave the task's state and artifacts unchanged.
        """
        root = two_project_root
        task_id = "CODER-20260628-T012-reset-refuses-working"
        task_dir = _build_task_folder(root, "project-a", task_id, state="WORKING")

        result = _run_operator(
            _RESET_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 2, (
            f"Expected exit code 2 (WORKING state refusal) but got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        # State must be unchanged.
        assert _read_status_state(task_dir) == "WORKING", "reset.sh must not modify a task in WORKING state."

    def test_reset_bug_intake_item_to_open(self, two_project_root: pathlib.Path) -> None:
        """reset.sh resets a bug intake item's ## Status to 'open'.

        Bug intake items can also be reset (e.g., after being mistakenly marked
        as running).  The resulting file must have ## Status: open.
        """
        root = two_project_root
        bug_file = _build_bug_file(
            root,
            "project-a",
            bug_id="BUG-0110",
            slug="reset-intake-test",
            status="running",
        )

        result = _run_operator(
            _RESET_SCRIPT,
            ["--project", "project-a", "--key", "BUG-0110-reset-intake-test"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"reset.sh on intake item exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        bug_text = bug_file.read_text(encoding="utf-8")
        assert "open" in bug_text.lower(), (
            f"Expected bug file ## Status to be 'open' after reset.\n" f"Actual content:\n{bug_text}"
        )

    def test_reset_bug_intake_marker_flips_to_open(self, two_project_root: pathlib.Path) -> None:
        """reset.sh flips a bug backlog marker from [x] to [ ] after resetting the intake item.

        Queue-marker sync for intake: resetting a bug item must update
        bug_backlog.md so the marker reflects the open state.
        """
        root = two_project_root
        bug_id = "BUG-0111"
        slug = "reset-marker-intake"
        _build_bug_file(root, "project-a", bug_id=bug_id, slug=slug, status="running")
        bug_key = f"{bug_id}-{slug}"

        # Pre-condition: mark the bug backlog entry as [x].
        bug_backlog = root / "projects" / "project-a" / "tasks" / "queues" / "bug_backlog.md"
        if bug_backlog.exists():
            text = bug_backlog.read_text(encoding="utf-8")
            text = text.replace(f"- [ ] {bug_key}", f"- [x] {bug_key}")
            bug_backlog.write_text(text, encoding="utf-8")

        result = _run_operator(
            _RESET_SCRIPT,
            ["--project", "project-a", "--key", bug_key],
            root,
        )

        assert (
            result.returncode == 0
        ), f"reset.sh on intake item exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        marker = _read_bug_backlog_marker(root, "project-a", bug_key)
        assert marker == "" or marker == " ", (
            f"Expected bug backlog marker to be open after reset, got: {marker!r}.\n"
            f"backlog content:\n{bug_backlog.read_text(encoding='utf-8')}"
        )


# ---------------------------------------------------------------------------
# Tests: close command
# ---------------------------------------------------------------------------


class TestCloseCommand:
    """close.sh marks tasks and intake items with a terminal state and syncs the queue marker."""

    def test_close_sets_task_state_to_done(self, two_project_root: pathlib.Path) -> None:
        """close.sh sets a task's ## State to DONE in status.md.

        For agent tasks, close.sh always writes DONE to ## State (the --state
        flag is only relevant for intake items).
        """
        root = two_project_root
        task_id = "CODER-20260628-T020-close-to-done"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"close.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert _read_status_state(task_dir) == "DONE", (
            f"Expected status.md ## State to be DONE after close.\n"
            f"Actual content:\n{(task_dir / 'status.md').read_text(encoding='utf-8')}"
        )

    def test_close_flips_task_queue_marker_to_done(self, two_project_root: pathlib.Path) -> None:
        """close.sh flips the task's queue marker to [x] in the agent backlog file.

        Queue-marker sync is the critical cross-file consistency property.
        After close, the coder_backlog.md entry for the task must be marked [x].
        """
        root = two_project_root
        task_id = "CODER-20260628-T021-close-marker-sync"
        _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"close.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        marker = _read_backlog_marker(root, "project-a", task_id)
        assert marker == "x", (
            f"Expected backlog marker to be [x] after close, got: {marker!r}.\n"
            f"coder_backlog.md:\n{(root / 'projects' / 'project-a' / 'tasks' / 'queues' / 'coder_backlog.md').read_text(encoding='utf-8')}"
        )

    def test_close_bug_intake_item_with_state_done(self, two_project_root: pathlib.Path) -> None:
        """close.sh --state done sets a bug file's ## Status to 'done'.

        Closing an intake bug item with the default state (done) must update
        the file's ## Status field and flip the bug backlog marker.
        """
        root = two_project_root
        bug_file = _build_bug_file(root, "project-a", bug_id="BUG-0120", slug="close-done-test")
        bug_key = "BUG-0120-close-done-test"

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", bug_key, "--state", "done"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"close.sh on intake bug exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        bug_text = bug_file.read_text(encoding="utf-8")
        assert "done" in bug_text.lower(), (
            f"Expected bug file ## Status to contain 'done' after close.\n" f"Actual:\n{bug_text}"
        )

    def test_close_bug_intake_flips_backlog_marker_to_x(self, two_project_root: pathlib.Path) -> None:
        """close.sh flips a bug backlog marker to [x] when closing the bug intake item.

        Queue-marker sync for intake: both the file's ## Status and the
        bug_backlog.md marker must reflect the closed state.
        """
        root = two_project_root
        bug_id = "BUG-0121"
        slug = "close-marker-intake"
        _build_bug_file(root, "project-a", bug_id=bug_id, slug=slug)
        bug_key = f"{bug_id}-{slug}"

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", bug_key],
            root,
        )

        assert (
            result.returncode == 0
        ), f"close.sh on intake exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        marker = _read_bug_backlog_marker(root, "project-a", bug_key)
        assert marker == "x", (
            f"Expected bug backlog marker to be [x] after close, got: {marker!r}.\n"
            f"bug_backlog.md:\n{(root / 'projects' / 'project-a' / 'tasks' / 'queues' / 'bug_backlog.md').read_text(encoding='utf-8')}"
        )

    def test_close_reports_key_not_found_for_missing_task(self, two_project_root: pathlib.Path) -> None:
        """close.sh exits with code 3 when the key is not found in the project.

        Attempting to close a non-existent task must result in exit code 3 and
        leave no files modified.
        """
        root = two_project_root

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", "CODER-99999999-NO-TASK"],
            root,
        )

        assert result.returncode == 3, (
            f"Expected exit code 3 (not found); got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_close_refuses_retired_superseded_state_and_writes_nothing(self, two_project_root: pathlib.Path) -> None:
        """close.sh --state superseded exits 1 with a dual-channel refusal whose
        remedy closes the item as wont-do; the bug file and its marker are
        untouched."""
        root = two_project_root
        bug_file = _build_bug_file(root, "project-a", bug_id="BUG-0130", slug="close-superseded")
        bug_key = "BUG-0130-close-superseded"
        before = bug_file.read_text(encoding="utf-8")
        marker_before = _read_bug_backlog_marker(root, "project-a", bug_key)

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", bug_key, "--state", "superseded"],
            root,
        )

        assert result.returncode == 1, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "closed" not in result.stdout
        lines = result.stderr.splitlines()
        assert "error:   close.invalid_state" in lines, result.stderr
        assert any(line.startswith("message: ") for line in lines), result.stderr
        remedy = next(line for line in lines if line.startswith("remedy: "))
        assert f"--project project-a --key {bug_key} --state wont-do --note" in remedy, remedy
        assert bug_file.read_text(encoding="utf-8") == before
        assert _read_bug_backlog_marker(root, "project-a", bug_key) == marker_before

    def test_close_with_state_wont_do_still_closes_an_intake_item(self, two_project_root: pathlib.Path) -> None:
        """wont-do, one of the two closed states, still closes a bug."""
        root = two_project_root
        bug_file = _build_bug_file(root, "project-a", bug_id="BUG-0131", slug="close-wont-do")
        bug_key = "BUG-0131-close-wont-do"

        result = _run_operator(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", bug_key, "--state", "wont-do", "--note", "duplicate"],
            root,
        )

        assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "## Status\nwont-do\n" in bug_file.read_text(encoding="utf-8")
        assert _read_bug_backlog_marker(root, "project-a", bug_key) == "x"

    def test_close_help_offers_only_the_closed_states(self, two_project_root: pathlib.Path) -> None:
        """close.sh --help lists done and wont-do and never offers superseded."""
        result = _run_operator(_CLOSE_SCRIPT, ["--help"], two_project_root)

        assert result.returncode == 0, result.stderr
        assert "superseded" not in result.stdout.lower()
        assert "done" in result.stdout and "wont-do" in result.stdout

    def test_close_help_describes_state_as_closed_states_and_names_both_refusals(
        self, two_project_root: pathlib.Path
    ) -> None:
        """--state reads done|wont-do (never the task-state list), and the help
        names both refusals: an invalid --state and an unresolvable key."""
        result = _run_operator(_CLOSE_SCRIPT, ["--help"], two_project_root)

        assert result.returncode == 0, result.stderr
        state_lines = [line for line in result.stdout.splitlines() if line.lstrip().startswith("--state")]
        assert len(state_lines) == 1, result.stdout
        assert "done|wont-do" in state_lines[0], state_lines[0]
        assert "BACKLOG" not in result.stdout and "WAITING" not in result.stdout, result.stdout
        assert "refuses only when the key" not in result.stdout, result.stdout
        assert "close.invalid_state" in result.stdout, result.stdout
        assert "ambiguous (exit 2)" in result.stdout and "not found (exit 3)" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# Tests: wontdo command
# ---------------------------------------------------------------------------


class TestWontdoCommand:
    """wontdo.sh marks tasks as WONT-DO and syncs the queue marker."""

    def test_wontdo_sets_task_state_to_wont_do(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh writes WONT-DO to the task's ## State in status.md.

        WONT-DO is the retire-without-working terminal state.  After wontdo,
        status.md must reflect this state.
        """
        root = two_project_root
        task_id = "CODER-20260628-T030-mark-wontdo"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _WONTDO_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"wontdo.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        actual_state = _read_status_state(task_dir)
        assert actual_state == "WONT-DO", (
            f"Expected ## State to be WONT-DO after wontdo.sh; got {actual_state!r}.\n"
            f"status.md:\n{(task_dir / 'status.md').read_text(encoding='utf-8')}"
        )

    def test_wontdo_flips_queue_marker_to_x(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh flips the task's queue marker to [x] in the agent backlog file.

        Queue-marker sync: a WONT-DO task must be marked [x] in coder_backlog.md,
        just like a DONE task, so it does not appear as pending in the queue.
        """
        root = two_project_root
        task_id = "CODER-20260628-T031-wontdo-marker-sync"
        _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _WONTDO_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"wontdo.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        marker = _read_backlog_marker(root, "project-a", task_id)
        assert marker == "x", (
            f"Expected backlog marker [x] after wontdo; got: {marker!r}.\n"
            f"coder_backlog.md:\n{(root / 'projects' / 'project-a' / 'tasks' / 'queues' / 'coder_backlog.md').read_text(encoding='utf-8')}"
        )

    def test_wontdo_stdout_confirms_operation(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh prints a confirmation message to stdout on success.

        The confirmation message must reference the task ID so operators
        can confirm which task was affected.
        """
        root = two_project_root
        task_id = "CODER-20260628-T032-wontdo-stdout-confirm"
        _build_task_folder(root, "project-a", task_id)

        result = _run_operator(
            _WONTDO_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0
        assert (
            task_id in result.stdout or "WONT-DO" in result.stdout.upper()
        ), f"Expected task ID or 'WONT-DO' in stdout.\nstdout: {result.stdout}"

    def test_wontdo_note_is_recorded_in_close_note(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh --note writes the reason under ## Close Note, right after ## State."""
        root = two_project_root
        task_id = "CODER-20260628-T033-wontdo-with-reason"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _WONTDO_SCRIPT,
            ["--project", "project-a", "--key", task_id, "--note", "superseded by the next ticket"],
            root,
        )

        assert result.returncode == 0, f"wontdo.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        text = (task_dir / "status.md").read_text(encoding="utf-8")
        assert "## State\nWONT-DO\n\n## Close Note\nsuperseded by the next ticket\n" in text, text

    def test_wontdo_without_note_changes_only_the_state(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh with no --note writes no ## Close Note; only ## State changes."""
        root = two_project_root
        task_id = "CODER-20260628-T034-wontdo-no-reason"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")
        before = (task_dir / "status.md").read_text(encoding="utf-8")

        result = _run_operator(_WONTDO_SCRIPT, ["--project", "project-a", "--key", task_id], root)

        assert result.returncode == 0, f"wontdo.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        after = (task_dir / "status.md").read_text(encoding="utf-8")
        assert "## Close Note" not in after, after
        assert after == before.replace("## State\nBACKLOG\n", "## State\nWONT-DO\n"), after

    def test_wontdo_note_without_value_is_refused(self, two_project_root: pathlib.Path) -> None:
        """wontdo.sh --note with no text exits 1 and leaves the task untouched."""
        root = two_project_root
        task_id = "CODER-20260628-T035-wontdo-empty-note"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")
        before = (task_dir / "status.md").read_text(encoding="utf-8")

        result = _run_operator(_WONTDO_SCRIPT, ["--project", "project-a", "--key", task_id, "--note"], root)

        assert result.returncode == 1, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "wontdo.note_required" in result.stderr
        assert (task_dir / "status.md").read_text(encoding="utf-8") == before
        remedy = re.search(r"^remedy:\s+(.*)$", result.stderr, re.MULTILINE)
        assert remedy, result.stderr
        assert remedy.group(1).startswith(
            f"{root}/scripts/wontdo.sh --project project-a --key {task_id} --note "
        ), remedy.group(1)

    @pytest.mark.parametrize(
        ("note_args", "remedy_note"),
        [(["--note", "x"], "--note x"), ([], "--note 'not planned'")],
        ids=["with-note", "without-note"],
    )
    def test_wontdo_on_a_bug_names_the_close_command_and_changes_nothing(
        self, two_project_root: pathlib.Path, note_args: list[str], remedy_note: str
    ) -> None:
        """wontdo.sh --key <a bug> is refused dual-channel; the remedy is the
        close.sh --state wont-do command for that bug, the operator's note kept."""
        root = two_project_root
        bug = _build_bug_file(root, "project-a", bug_id="BUG-0042", slug="retire-me")
        before = bug.read_text(encoding="utf-8")

        result = _run_operator(_WONTDO_SCRIPT, ["--project", "project-a", "--key", "BUG-0042", *note_args], root)

        assert result.returncode == 1, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "error:   wontdo.not_a_task" in result.stderr, result.stderr
        assert result.stderr.endswith(
            f"remedy:  {root}/scripts/close.sh --project project-a --key BUG-0042-retire-me "
            f"--state wont-do {remedy_note}\n"
        ), result.stderr
        assert "failed to mark task" not in result.stderr
        assert bug.read_text(encoding="utf-8") == before

    def test_wontdo_failure_with_no_refusal_block_still_says_what_failed(self, two_project_root: pathlib.Path) -> None:
        """A failure that prints no error/message/remedy block of its own ends
        with the one line naming the task wontdo.sh failed to mark."""
        root = two_project_root
        task_id = "CODER-20260628-T041-no-status-file"
        task_dir = _build_task_folder(root, "project-a", task_id)
        (task_dir / "status.md").unlink()

        result = _run_operator(_WONTDO_SCRIPT, ["--project", "project-a", "--key", task_id], root)

        assert result.returncode == 1, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "status.md is missing" in result.stderr, result.stderr
        assert result.stderr.endswith(f"wontdo: failed to mark task {task_id} as WONT-DO (rc=1)\n"), result.stderr
        assert not (task_dir / "status.md").exists()


# ---------------------------------------------------------------------------
# Tests: delete command
# ---------------------------------------------------------------------------


class TestDeleteCommand:
    """delete.sh removes task directories and intake items after terminal-state guard check."""

    def test_delete_removes_done_task_directory(self, two_project_root: pathlib.Path) -> None:
        """delete.sh removes a DONE task's directory from the tasks/ tree.

        After deletion, the task directory must no longer exist.  This is the
        primary side-effect: delete is destructive and irreversible.
        """
        root = two_project_root
        task_id = "CODER-20260628-T040-delete-done-task"
        task_dir = _build_task_folder(root, "project-a", task_id, state="DONE")
        assert task_dir.exists(), "Pre-condition: task directory must exist before delete."

        result = _run_operator(
            _DELETE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 0, f"delete.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert not task_dir.exists(), (
            f"Expected task directory to be removed after delete, but it still exists at {task_dir}.\n"
            f"stdout: {result.stdout}"
        )

    def test_delete_guard_refuses_backlog_task(self, two_project_root: pathlib.Path) -> None:
        """delete.sh refuses to delete a BACKLOG task without --force (exit code 2).

        The terminal-state guard protects tasks that are not yet finished.
        Attempting to delete a BACKLOG task must exit with code 2 and leave
        the task directory intact.
        """
        root = two_project_root
        task_id = "CODER-20260628-T041-delete-guard-backlog"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _DELETE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
        )

        assert result.returncode == 2, (
            f"Expected exit code 2 (guard refused) for BACKLOG task; got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert task_dir.exists(), "Task directory must not be deleted when the guard refuses."

    def test_delete_with_force_removes_non_terminal_task(self, two_project_root: pathlib.Path) -> None:
        """delete.sh --force removes a BACKLOG task, bypassing the terminal-state guard.

        --force is the operator escape hatch for deleting work regardless of
        state.  With --force, even a BACKLOG task is deleted.  This test
        verifies that --force actually bypasses the guard.
        """
        root = two_project_root
        task_id = "CODER-20260628-T042-delete-force-backlog"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        result = _run_operator(
            _DELETE_SCRIPT,
            ["--project", "project-a", "--key", task_id, "--force"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"delete.sh --force exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert not task_dir.exists(), "Task directory must be removed when --force is used, even for BACKLOG state."

    def test_forced_delete_of_a_blocked_task_closes_its_open_ledger_block(self, two_project_root: pathlib.Path) -> None:
        """delete.sh --force of a task with an open block writes that block's block-end, naming the delete.

        Deleting a task with no open block leaves the ledger as it was.
        """
        from pgai_agent_kanban.metrics.blocked_ledger import append_block_start, block_intervals

        root = two_project_root
        blocked = "CODER-20260628-T046-delete-blocked"
        idle = "CODER-20260628-T047-delete-unblocked"
        _build_task_folder(root, "project-a", blocked, state="BLOCKED")
        _build_task_folder(root, "project-a", idle, state="DONE")
        ledger = root / "projects" / "project-a" / "metrics" / "blocked-intervals.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        append_block_start(str(ledger), "v9.9.9", f"task:{blocked}", "2026-06-28T10:00:00+00:00")

        result = _run_operator(_DELETE_SCRIPT, ["--project", "project-a", "--key", blocked, "--force"], root)

        assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        [block] = block_intervals(str(ledger))
        assert block["source"] == f"task:{blocked}" and block["end"] is not None, block
        assert (block["resolution_class"], block["resolution_reason_code"]) == ("human", "delete"), block
        before = ledger.read_text(encoding="utf-8")

        result = _run_operator(_DELETE_SCRIPT, ["--project", "project-a", "--key", idle], root)

        assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert ledger.read_text(encoding="utf-8") == before, "a delete with no open block wrote to the ledger"

    def test_delete_dry_run_reports_without_removing(self, two_project_root: pathlib.Path) -> None:
        """delete.sh --dry-run reports the target path without removing it.

        --dry-run must print what would be deleted and exit 0 without modifying
        any file.  The task directory must remain intact after a dry-run.
        """
        root = two_project_root
        task_id = "CODER-20260628-T043-delete-dry-run"
        task_dir = _build_task_folder(root, "project-a", task_id, state="DONE")

        result = _run_operator(
            _DELETE_SCRIPT,
            ["--project", "project-a", "--key", task_id, "--dry-run"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"delete.sh --dry-run exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            task_id in result.stdout or str(task_dir) in result.stdout
        ), f"Expected task ID or path in dry-run output.\nstdout: {result.stdout}"
        assert task_dir.exists(), "Task directory must NOT be removed after --dry-run."

    def test_delete_dry_run_refuses_a_working_task_as_the_real_run_does(self, two_project_root: pathlib.Path) -> None:
        """delete.sh --dry-run on a WORKING task prints the real run's refusal and exit code.

        The preview applies the terminal-state guard: without --force it says
        what the real run says (exit 2, same stderr) and removes nothing; with
        --force it previews 'would delete'.
        """
        root = two_project_root
        task_id = "CODER-20260628-T044-delete-dry-run-guard"
        task_dir = _build_task_folder(root, "project-a", task_id, state="WORKING")
        args = ["--project", "project-a", "--key", task_id]

        dry = _run_operator(_DELETE_SCRIPT, [*args, "--dry-run"], root)
        real = _run_operator(_DELETE_SCRIPT, args, root)

        assert (dry.returncode, real.returncode) == (2, 2), f"dry: {dry.stderr}\nreal: {real.stderr}"
        assert dry.stderr == real.stderr
        assert "would delete" not in dry.stdout
        assert task_dir.exists(), "Neither a refused dry run nor a refused real run may remove the task."

        forced = _run_operator(_DELETE_SCRIPT, [*args, "--dry-run", "--force"], root)
        assert forced.returncode == 0, forced.stderr
        assert "would delete task" in forced.stdout
        assert task_dir.exists()

    def test_delete_dry_run_refuses_an_ambiguous_key_with_exit_2(self, two_project_root: pathlib.Path) -> None:
        """An ambiguous key exits 2 in both modes with one refusal naming every candidate.

        Both modes say nothing was deleted because the key is ambiguous, list
        each matching task folder, and never claim the key resolved; the dry
        run previews no first match and neither run removes anything.
        """
        root = two_project_root
        task_dirs = [
            _build_task_folder(root, "project-a", f"CODER-20260628-T045-{slug}", state="DONE")
            for slug in ("alpha", "beta")
        ]
        args = ["--project", "project-a", "--key", "CODER-20260628-T045"]

        dry = _run_operator(_DELETE_SCRIPT, [*args, "--dry-run"], root)
        real = _run_operator(_DELETE_SCRIPT, args, root)

        assert (dry.returncode, real.returncode) == (2, 2), f"dry: {dry.stderr}\nreal: {real.stderr}"
        assert "would delete" not in dry.stdout
        assert dry.stderr == real.stderr
        lines = real.stderr.splitlines()
        assert lines[0].startswith(
            "delete_item: refused to delete 'CODER-20260628-T045' — the key is ambiguous, so nothing was deleted"
        ), real.stderr
        for task_dir in task_dirs:
            assert f"delete_item:   {task_dir}" in lines, real.stderr
            assert task_dir.is_dir(), "A refused ambiguous delete must remove nothing."
        assert "resolving to first match" not in real.stderr
        assert "resolved" not in real.stderr + real.stdout

    def test_wontdo_on_an_ambiguous_key_prints_the_close_and_reset_refusal(
        self, two_project_root: pathlib.Path
    ) -> None:
        """wontdo.sh, close.sh and reset.sh refuse a key two tasks share with one wording.

        Each exits 2 and prints the same lines apart from its own operation
        name and verb: the key is ambiguous, nothing was changed, every
        candidate, and the whole-name example. No status.md changes.
        """
        root = two_project_root
        task_dirs = [
            _build_task_folder(root, "project-a", f"CODER-20260628-T046-{slug}", state="BACKLOG")
            for slug in ("alpha", "beta")
        ]
        before = [(task_dir / "status.md").read_bytes() for task_dir in task_dirs]
        args = ["--project", "project-a", "--key", "CODER-20260628-T046"]

        printed = {}
        for script, op, verb in (
            (_WONTDO_SCRIPT, "wontdo_item", "retire"),
            (_CLOSE_SCRIPT, "close_item", "close"),
            (_RESET_SCRIPT, "reset_item", "reset"),
        ):
            result = _run_operator(script, args, root)
            assert result.returncode == 2, f"{script.name}: {result.stderr}"
            assert result.stdout == "", f"{script.name}: {result.stdout}"
            printed[script.name] = result.stderr.replace(f"{op}:", "OP:").replace(f"to {verb} ", "to VERB ")

        assert printed["wontdo.sh"] == printed["close.sh"] == printed["reset.sh"], printed
        lines = printed["wontdo.sh"].splitlines()
        assert lines[0] == (
            "OP: refused to VERB 'CODER-20260628-T046' — the key is ambiguous, so nothing was changed; 2 items match:"
        ), lines
        assert lines[1:3] == [f"OP:   {task_dir}" for task_dir in task_dirs], lines
        assert [(task_dir / "status.md").read_bytes() for task_dir in task_dirs] == before


# ---------------------------------------------------------------------------
# Tests: halt command (per-project)
# ---------------------------------------------------------------------------


class TestHaltCommand:
    """halt.sh creates the per-project HALT sentinel file."""

    def test_halt_creates_project_halt_file(self, two_project_root: pathlib.Path) -> None:
        """halt.sh creates a HALT file in the project directory.

        The HALT file at projects/<name>/HALT is the per-project halt signal
        that the discovery pipeline checks before running any step.
        """
        root = two_project_root
        halt_file = root / "projects" / "project-a" / "HALT"
        assert not halt_file.exists(), "Pre-condition: HALT file must not exist."

        result = _run_operator(
            _HALT_SCRIPT,
            ["--project", "project-a"],
            root,
        )

        assert result.returncode == 0, f"halt.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert halt_file.exists(), (
            f"Expected HALT file to be created at {halt_file}.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_halt_is_idempotent(self, two_project_root: pathlib.Path) -> None:
        """A second halt.sh invocation on an already-halted project exits 0 cleanly.

        Idempotency prevents spurious errors in automated pipelines that may
        call halt multiple times.  The HALT file must still exist after the
        second call.
        """
        root = two_project_root

        # First halt.
        _run_operator(_HALT_SCRIPT, ["--project", "project-a"], root)

        # Second halt — must succeed without error.
        result = _run_operator(
            _HALT_SCRIPT,
            ["--project", "project-a"],
            root,
        )

        assert (
            result.returncode == 0
        ), f"Second halt.sh invocation exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            root / "projects" / "project-a" / "HALT"
        ).exists(), "HALT file must still exist after a second halt invocation."

    def test_halt_only_affects_targeted_project(self, two_project_root: pathlib.Path) -> None:
        """halt.sh creates HALT only in the specified project's directory.

        Per-project HALT must be scoped: halting project-a must not create a
        HALT file in project-b's directory or at the kanban root.
        """
        root = two_project_root

        result = _run_operator(
            _HALT_SCRIPT,
            ["--project", "project-a"],
            root,
        )

        assert result.returncode == 0
        assert (root / "projects" / "project-a" / "HALT").exists(), "HALT file must be created in project-a."
        assert not (
            root / "projects" / "project-b" / "HALT"
        ).exists(), "HALT must not be created in project-b when only project-a is halted."
        assert not (root / "HALT").exists(), "Per-project halt must not create a global HALT at the kanban root."


# ---------------------------------------------------------------------------
# Tests: halt-global command
# ---------------------------------------------------------------------------


class TestHaltGlobalCommand:
    """halt-global.sh creates the global HALT sentinel at the kanban root."""

    def test_halt_global_creates_root_halt_file(self, two_project_root: pathlib.Path) -> None:
        """halt-global.sh creates HALT at the kanban root, blocking all projects.

        The global HALT file at <kanban_root>/HALT stops all projects' pipelines
        at the next wake iteration.
        """
        root = two_project_root
        global_halt = root / "HALT"
        assert not global_halt.exists(), "Pre-condition: global HALT must not exist."

        result = _run_operator(
            _HALT_GLOBAL_SCRIPT,
            [],
            root,
        )

        assert (
            result.returncode == 0
        ), f"halt-global.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert global_halt.exists(), (
            f"Expected global HALT file at {global_halt}.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_halt_global_is_idempotent(self, two_project_root: pathlib.Path) -> None:
        """A second halt-global.sh invocation exits 0 when global HALT already exists.

        The global HALT is a toggle — calling it twice must not error.
        """
        root = two_project_root

        # First call.
        _run_operator(_HALT_GLOBAL_SCRIPT, [], root)

        # Second call — must succeed.
        result = _run_operator(
            _HALT_GLOBAL_SCRIPT,
            [],
            root,
        )

        assert result.returncode == 0, (
            f"Second halt-global.sh invocation exited non-zero.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert (root / "HALT").exists(), "Global HALT file must still exist after a second invocation."

    def test_halt_global_does_not_create_per_project_halt(self, two_project_root: pathlib.Path) -> None:
        """halt-global.sh creates only the root-level HALT, not per-project HALT files.

        Global HALT and per-project HALT are separate mechanisms.  halt-global
        must not create files inside any project directory.
        """
        root = two_project_root

        result = _run_operator(
            _HALT_GLOBAL_SCRIPT,
            [],
            root,
        )

        assert result.returncode == 0
        assert (root / "HALT").exists(), "Global HALT must be created at root."
        assert not (
            root / "projects" / "project-a" / "HALT"
        ).exists(), "halt-global must not create a per-project HALT in project-a."
        assert not (
            root / "projects" / "project-b" / "HALT"
        ).exists(), "halt-global must not create a per-project HALT in project-b."


# ---------------------------------------------------------------------------
# Tests: halt-global.sh and unhalt-global.sh print one error contract
# ---------------------------------------------------------------------------


def _old_python3_bin(folder: pathlib.Path, log: pathlib.Path) -> pathlib.Path:
    """A folder whose python3 answers --version with 3.9.18, logs every call to *log*, and runs nothing else."""
    folder.mkdir(parents=True, exist_ok=True)
    stub = folder / "python3"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'if [[ "${1:-}" == "--version" ]]; then echo "Python 3.9.18"; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return folder


def _error_lines(result: subprocess.CompletedProcess) -> list[str]:
    """The error-contract ``error:`` lines in a run's combined output."""
    return [line for line in (result.stdout + result.stderr).splitlines() if line.startswith("error:")]


_GLOBAL_HALT_VERBS = [
    pytest.param(_HALT_GLOBAL_SCRIPT, False, "halt_global.sentinel_create_failed", id="halt-global"),
    pytest.param(_UNHALT_GLOBAL_SCRIPT, True, "unhalt_global.sentinel_remove_failed", id="unhalt-global"),
]


class TestHaltUnhaltGlobalErrorContract:
    """On a python3 older than 3.12 the guard's refusal is the only error either
    verb prints; a real sentinel write or removal failure keeps its own key."""

    @pytest.mark.parametrize("script, halt_present, sentinel_key", _GLOBAL_HALT_VERBS)
    def test_older_python3_prints_the_guard_refusal_as_the_only_error(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
        script: pathlib.Path,
        halt_present: bool,
        sentinel_key: str,
    ) -> None:
        root = two_project_root
        if halt_present:
            (root / "HALT").write_text("", encoding="utf-8")
        log = tmp_path / "python39.log"
        old_bin = _old_python3_bin(tmp_path / "old-bin", log)

        result = _run_operator(
            script, [], root, extra_env={"PATH": f"{old_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
        )

        output = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode != 0, output
        assert _error_lines(result) == ["error:   python_version_guard.too_old"], output
        assert sentinel_key not in result.stdout + result.stderr, output
        assert (root / "HALT").exists() is halt_present, f"the global HALT changed under an old python3\n{output}"
        assert set(log.read_text(encoding="utf-8").splitlines()) == {"--version"}, output

    @pytest.mark.parametrize("script, halt_present, sentinel_key", _GLOBAL_HALT_VERBS)
    def test_sentinel_failure_on_a_supported_python3_keeps_its_own_error(
        self,
        two_project_root: pathlib.Path,
        script: pathlib.Path,
        halt_present: bool,
        sentinel_key: str,
    ) -> None:
        root = two_project_root
        if halt_present:
            (root / "HALT").write_text("", encoding="utf-8")
        # A read-only root: HALT can be neither created nor removed in it.
        root.chmod(0o555)
        try:
            result = _run_operator(script, [], root)
        finally:
            root.chmod(0o755)

        output = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode == 1, output
        assert _error_lines(result) == [f"error:   {sentinel_key}"], output
        assert (root / "HALT").exists() is halt_present, output


_RC_VERBS = [
    pytest.param(_SCRIPTS_DIR / "unwind-rc.sh", ["--project", "project-a", "--key", "v1.2.3"], id="unwind-rc"),
    pytest.param(_SCRIPTS_DIR / "ship-rc.sh", ["--project", "project-a", "--key", "v1.2.3"], id="ship-rc"),
    pytest.param(
        _SCRIPTS_DIR / "cm" / "cancel-rc.sh", ["--project", "project-a", "--key", "v1.2.3", "--yes"], id="cancel-rc"
    ),
]


class TestRcVerbsOlderPython3ErrorContract:
    """On a python3 older than 3.12 the RC verbs print the guard's refusal once,
    before the global dev-tree lookup or their own Python step can repeat it."""

    @pytest.mark.parametrize("script, args", _RC_VERBS)
    def test_older_python3_prints_the_guard_refusal_once_as_the_only_error(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
        script: pathlib.Path,
        args: list[str],
    ) -> None:
        root = two_project_root
        release_state = root / "projects" / "project-a" / "release-state.md"
        before = release_state.read_text(encoding="utf-8") if release_state.exists() else None
        log = tmp_path / "python39.log"
        old_bin = _old_python3_bin(tmp_path / "old-bin", log)

        result = _run_operator(
            script, args, root, extra_env={"PATH": f"{old_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
        )

        output = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode != 0, output
        assert _error_lines(result) == ["error:   python_version_guard.too_old"], output
        after = release_state.read_text(encoding="utf-8") if release_state.exists() else None
        assert after == before, f"release-state.md changed under an old python3\n{output}"
        assert set(log.read_text(encoding="utf-8").splitlines()) == {"--version"}, output


# ---------------------------------------------------------------------------
# Tests: intake command
# ---------------------------------------------------------------------------


class TestIntakeCommand:
    """intake.sh deposits staged intake files into the correct project directories."""

    def test_intake_deposits_bug_file_to_bugs_directory(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """intake.sh copies a BUG-* file to projects/<name>/bugs/.

        The routing decision is based on the filename prefix.  A file named
        BUG-NNNN-<slug>.md must land in the bugs/ directory.
        """
        root = two_project_root
        # Create the staged file outside the kanban root (as an operator would).
        staged_file = tmp_path / "BUG-0200-intake-routing-test.md"
        staged_file.write_text(
            "# BUG-0200: intake-routing-test\n\n" "## Status\nopen\n\n" "## Summary\nRouting test via intake.sh.\n",
            encoding="utf-8",
        )

        (root / "projects" / "project-a" / "bugs").mkdir(parents=True, exist_ok=True)

        result = _run_operator(
            _INTAKE_SCRIPT,
            ["--project", "project-a", str(staged_file)],
            root,
        )

        assert result.returncode == 0, f"intake.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        deposited = root / "projects" / "project-a" / "bugs" / "BUG-0200-intake-routing-test.md"
        assert deposited.exists(), (
            f"Expected deposited file at {deposited}.\n"
            f"bugs/ contents: {list((root / 'projects' / 'project-a' / 'bugs').iterdir())}\n"
            f"stdout: {result.stdout}"
        )

    def test_intake_deposits_priority_file_to_priority_directory(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """intake.sh copies a PRIORITY-* file to projects/<name>/priority/.

        Files with a PRIORITY- prefix must be routed to the priority/ directory,
        not bugs/ or requirements/.
        """
        root = two_project_root
        staged_file = tmp_path / "PRIORITY-0010-intake-priority-test.md"
        staged_file.write_text(
            "# PRIORITY-0010: intake-priority-test\n\n" "## Status\nopen\n\n" "## Summary\nPriority routing test.\n",
            encoding="utf-8",
        )

        (root / "projects" / "project-a" / "priority").mkdir(parents=True, exist_ok=True)

        result = _run_operator(
            _INTAKE_SCRIPT,
            ["--project", "project-a", str(staged_file)],
            root,
        )

        assert (
            result.returncode == 0
        ), f"intake.sh for priority file exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        deposited = root / "projects" / "project-a" / "priority" / "PRIORITY-0010-intake-priority-test.md"
        assert deposited.exists(), f"Expected deposited file at {deposited}.\n" f"stdout: {result.stdout}"

    def test_intake_refuses_unrecognized_filename_prefix(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """intake.sh refuses files whose prefix does not match a known intake type (exit 2).

        A file without a BUG-, PRIORITY-, or v[0-9]* prefix must be refused
        with exit code 2.  The deposit must not happen (no file created in any
        intake directory).
        """
        root = two_project_root
        staged_file = tmp_path / "UNKNOWN-prefix-file.md"
        staged_file.write_text(
            "# Unknown\n\n## Status\nopen\n",
            encoding="utf-8",
        )

        result = _run_operator(
            _INTAKE_SCRIPT,
            ["--project", "project-a", str(staged_file)],
            root,
        )

        assert result.returncode == 2, (
            f"Expected exit code 2 (routing refused) for unknown prefix; got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_intake_refuses_to_clobber_existing_file(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """intake.sh exits with code 3 when a PRIORITY-* target already exists (no clobber).

        Depositing a file whose name already exists in the intake directory must
        be refused (exit 3).  The existing file must remain unchanged.
        """
        root = two_project_root
        priority_dir = root / "projects" / "project-a" / "priority"
        priority_dir.mkdir(parents=True, exist_ok=True)

        # Pre-create the target file.
        existing_content = "# PRIORITY-0201: already-exists\n\n## Status\nopen\n"
        (priority_dir / "PRIORITY-0201-already-exists.md").write_text(existing_content, encoding="utf-8")

        # Attempt to deposit another file with the same name.
        staged_file = tmp_path / "PRIORITY-0201-already-exists.md"
        staged_file.write_text(
            "# PRIORITY-0201: already-exists (new version)\n\n## Status\nopen\n",
            encoding="utf-8",
        )

        result = _run_operator(
            _INTAKE_SCRIPT,
            ["--project", "project-a", str(staged_file)],
            root,
        )

        assert result.returncode == 3, (
            f"Expected exit code 3 (no clobber) when target already exists; got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        # Existing file must be unchanged.
        actual_content = (priority_dir / "PRIORITY-0201-already-exists.md").read_text(encoding="utf-8")
        assert actual_content == existing_content, "intake.sh must not overwrite an existing file."

    def test_intake_concurrent_depositors_of_one_basename_keep_first_landed_file(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """Two intake.sh runs of one PRIORITY-* basename yield one exit 0 and one exit 3.

        The interleaving is forced, not left to the scheduler: depositor A's
        Python child is held at the point between deposit_intake's pre-check
        and its placement (a test-only ``sitecustomize`` on A's PYTHONPATH
        wraps the copy step with a file-based barrier), depositor B runs to
        completion inside that window, and only then is A released.  A's
        placement must be refused with the no-clobber exit code, B's content
        must be what survives, and no deposit temp file may remain.
        """
        root = two_project_root
        priority_dir = root / "projects" / "project-a" / "priority"
        priority_dir.mkdir(parents=True, exist_ok=True)
        basename = "PRIORITY-0203-same-basename.md"

        staged_a = tmp_path / "depositor_a" / basename
        staged_b = tmp_path / "depositor_b" / basename
        staged_a.parent.mkdir()
        staged_b.parent.mkdir()
        content_a = "# PRIORITY-0203: depositor A\n\n## Status\nopen\n"
        content_b = "# PRIORITY-0203: depositor B\n\n## Status\nopen\n"
        staged_a.write_text(content_a, encoding="utf-8")
        staged_b.write_text(content_b, encoding="utf-8")

        # Barrier files: the held child touches ``reached`` once it is past
        # the pre-check, then spins until ``release`` appears.
        barrier_dir = tmp_path / "barrier"
        barrier_dir.mkdir()
        reached = barrier_dir / "reached"
        release = barrier_dir / "release"

        shim_dir = tmp_path / "shim"
        shim_dir.mkdir()
        (shim_dir / "sitecustomize.py").write_text(
            "import os\n"
            "import shutil\n"
            "import time\n"
            "_barrier = os.environ.get('INTAKE_TEST_BARRIER_DIR')\n"
            "if _barrier:\n"
            "    _real_copy2 = shutil.copy2\n"
            "    def _held_copy2(src, dst, *args, **kwargs):\n"
            "        result = _real_copy2(src, dst, *args, **kwargs)\n"
            "        open(os.path.join(_barrier, 'reached'), 'w').close()\n"
            "        deadline = time.monotonic() + 30\n"
            "        while not os.path.exists(os.path.join(_barrier, 'release')):\n"
            "            if time.monotonic() > deadline:\n"
            "                raise RuntimeError('barrier release never arrived')\n"
            "            time.sleep(0.01)\n"
            "        return result\n"
            "    shutil.copy2 = _held_copy2\n",
            encoding="utf-8",
        )

        env_a = _operator_env(
            root,
            {"INTAKE_TEST_BARRIER_DIR": str(barrier_dir)},
        )
        # The shim must precede team/ so the interpreter imports this
        # sitecustomize; pp_run_ops keeps caller-set PYTHONPATH entries first.
        env_a["PYTHONPATH"] = str(shim_dir) + os.pathsep + env_a["PYTHONPATH"]

        proc_a = subprocess.Popen(
            ["bash", str(_INTAKE_SCRIPT), "--project", "project-a", str(staged_a)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env_a,
            cwd=str(root),
        )
        try:
            deadline = time.monotonic() + 30
            while not reached.exists():
                if proc_a.poll() is not None:
                    out, err = proc_a.communicate()
                    pytest.fail(
                        "depositor A exited before reaching the barrier "
                        f"(rc={proc_a.returncode}).\nstdout: {out}\nstderr: {err}"
                    )
                assert time.monotonic() < deadline, "depositor A never reached the barrier"
                time.sleep(0.01)

            # A is past its pre-check and holding; B lands in that window.
            result_b = _run_operator(
                _INTAKE_SCRIPT,
                ["--project", "project-a", str(staged_b)],
                root,
            )
        finally:
            release.touch()
            out_a, err_a = proc_a.communicate(timeout=30)

        assert result_b.returncode == 0, (
            f"depositor B should succeed while A is held; got {result_b.returncode}.\n"
            f"stdout: {result_b.stdout}\nstderr: {result_b.stderr}"
        )
        assert proc_a.returncode == 3, (
            f"depositor A should be refused with exit 3 (no clobber); got {proc_a.returncode}.\n"
            f"stdout: {out_a}\nstderr: {err_a}"
        )
        assert "no clobber" in err_a, f"depositor A's refusal must name the no-clobber contract.\nstderr: {err_a}"
        assert (priority_dir / basename).read_text(
            encoding="utf-8"
        ) == content_b, "the first file to land (depositor B's) must survive intact"
        leftovers = sorted(n for n in os.listdir(priority_dir) if n.startswith(".deposit_intake_tmp_"))
        assert leftovers == [], f"deposit temp files left behind: {leftovers}"

    def test_intake_prints_deposited_path_on_success(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        """intake.sh prints the deposited file path to stdout on success.

        The output line allows operators and automation to know exactly where
        the file landed without having to infer the routing rule.
        """
        root = two_project_root
        staged_file = tmp_path / "BUG-0202-intake-path-output.md"
        staged_file.write_text(
            "# BUG-0202: intake-path-output\n\n## Status\nopen\n",
            encoding="utf-8",
        )
        (root / "projects" / "project-a" / "bugs").mkdir(parents=True, exist_ok=True)

        result = _run_operator(
            _INTAKE_SCRIPT,
            ["--project", "project-a", str(staged_file)],
            root,
        )

        assert result.returncode == 0, f"intake.sh exited non-zero.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        # The output must reference the deposited filename so operators can verify routing.
        assert (
            "BUG-0202-intake-path-output.md" in result.stdout
        ), f"Expected deposited filename in stdout.\nstdout: {result.stdout}"


# ---------------------------------------------------------------------------
# Tests: close.sh from a foreign working directory (cwd-independence)
# ---------------------------------------------------------------------------


class TestCloseShForeignCwd:
    """close.sh succeeds when invoked from a directory other than the kanban root.

    The production failure mode: bare ``python3 -m pgai_agent_kanban.ops``
    invocations fail when the working directory is not the kanban root because
    the package cannot be imported without PYTHONPATH set.  close.sh routes
    through pp_run_ops, which sets PYTHONPATH from its own file location.
    These tests verify that close.sh is cwd-independent.
    """

    def test_close_task_from_foreign_cwd(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """close.sh sets a task to DONE when invoked from a foreign working directory.

        The script must not depend on the caller's working directory to resolve
        the pgai_agent_kanban package.  A foreign cwd is a directory that is
        neither the kanban root nor the team/ directory.
        """
        root = two_project_root
        task_id = "CODER-20260628-T060-close-foreign-cwd"
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        foreign_cwd = tmp_path / "foreign_cwd"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
            foreign_cwd,
        )

        assert result.returncode == 0, (
            f"close.sh from a foreign cwd exited non-zero.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}\n"
            "Likely cause: pp_run_ops failed to resolve PYTHONPATH from its "
            "own file location when invoked from an arbitrary working directory."
        )
        assert _read_status_state(task_dir) == "DONE", (
            f"Expected status.md ## State to be DONE after close from foreign cwd.\n"
            f"Actual content:\n{(task_dir / 'status.md').read_text(encoding='utf-8')}"
        )

    def test_close_bug_intake_item_from_foreign_cwd(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """close.sh closes a bug intake item when invoked from a foreign working directory.

        Intake items are closed via the same pp_run_ops pathway.  Verifies that
        both task-close and intake-close succeed when cwd is not the kanban root.
        """
        root = two_project_root
        bug_file = _build_bug_file(root, "project-a", bug_id="BUG-0130", slug="close-foreign-cwd-intake")
        bug_key = "BUG-0130-close-foreign-cwd-intake"

        foreign_cwd = tmp_path / "foreign_cwd_intake"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", bug_key, "--state", "done"],
            root,
            foreign_cwd,
        )

        assert result.returncode == 0, (
            f"close.sh for intake item from a foreign cwd exited non-zero.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        bug_text = bug_file.read_text(encoding="utf-8")
        assert "done" in bug_text.lower(), (
            f"Expected bug file ## Status to contain 'done' after close.\n" f"Actual:\n{bug_text}"
        )


# ---------------------------------------------------------------------------
# Tests: halt-global.sh and unhalt-global.sh under scrubbed env + foreign cwd
# ---------------------------------------------------------------------------


class TestHaltUnhaltGlobalScrubbedEnv:
    """halt-global.sh and unhalt-global.sh succeed under a scrubbed cron-shaped environment.

    The scripts must work when:
      - The environment contains only HOME, PATH, and PGAI_AGENT_KANBAN_ROOT_PATH.
      - The working directory is a foreign temp directory (not the kanban root).
      - PYTHONPATH is not set in the caller's environment.

    These conditions mirror the production cron invocation shape.  pp_run_ops
    derives PYTHONPATH from its own file location so both scripts are
    cwd-independent and env-independent beyond the three variables above.
    """

    def test_halt_global_from_scrubbed_env_foreign_cwd(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """halt-global.sh creates the global HALT file under scrubbed env + foreign cwd.

        Verifies that halt-global.sh is not fragile to the working directory or
        to the absence of PYTHONPATH — the same shape as a cron wake invocation.
        """
        root = two_project_root
        global_halt = root / "HALT"
        assert not global_halt.exists(), "Pre-condition: global HALT must not exist."

        foreign_cwd = tmp_path / "halt_foreign_cwd"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(
            _HALT_GLOBAL_SCRIPT,
            [],
            root,
            foreign_cwd,
        )

        assert result.returncode == 0, (
            f"halt-global.sh exited non-zero under scrubbed env + foreign cwd.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}\n"
            "Likely cause: pp_run_ops failed to resolve PYTHONPATH when PYTHONPATH "
            "was not set and working directory was not the kanban root."
        )
        assert global_halt.exists(), (
            f"Expected global HALT file to be created at {global_halt}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_unhalt_global_from_scrubbed_env_foreign_cwd(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """unhalt-global.sh removes the global HALT file under scrubbed env + foreign cwd.

        First halt-global.sh creates the HALT file (normal env), then
        unhalt-global.sh removes it under the scrubbed-env + foreign-cwd shape.
        Verifies that the remove path is also cwd-independent and env-independent.
        """
        root = two_project_root

        # Create the HALT file using the normal env first.
        _run_operator(_HALT_GLOBAL_SCRIPT, [], root)
        assert (root / "HALT").exists(), "Pre-condition: HALT must exist before unhalt."

        foreign_cwd = tmp_path / "unhalt_foreign_cwd"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(
            _UNHALT_GLOBAL_SCRIPT,
            [],
            root,
            foreign_cwd,
        )

        assert result.returncode == 0, (
            f"unhalt-global.sh exited non-zero under scrubbed env + foreign cwd.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}\n"
            "Likely cause: pp_run_ops failed to resolve PYTHONPATH when PYTHONPATH "
            "was not set and working directory was not the kanban root."
        )
        assert not (root / "HALT").exists(), (
            f"Expected global HALT file to be removed after unhalt.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_halt_global_idempotent_under_scrubbed_env(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """halt-global.sh is idempotent under scrubbed env: second call exits 0 cleanly.

        A second halt invocation when HALT already exists must return 0 — both
        in the normal env (tested in TestHaltGlobalCommand) and the scrubbed env.
        """
        root = two_project_root
        foreign_cwd = tmp_path / "halt_idempotent_cwd"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        # First call — creates HALT.
        first = _run_operator_scrubbed_foreign_cwd(_HALT_GLOBAL_SCRIPT, [], root, foreign_cwd)
        assert (
            first.returncode == 0
        ), f"First halt-global.sh call failed.\nstdout: {first.stdout}\nstderr: {first.stderr}"
        assert (root / "HALT").exists(), "HALT must exist after first call."

        # Second call — must exit 0 (idempotent).
        second = _run_operator_scrubbed_foreign_cwd(_HALT_GLOBAL_SCRIPT, [], root, foreign_cwd)
        assert second.returncode == 0, (
            f"Second halt-global.sh call under scrubbed env exited non-zero.\n"
            f"stdout: {second.stdout}\nstderr: {second.stderr}"
        )
        assert (root / "HALT").exists(), "HALT file must still exist after second call."

    def test_unhalt_global_idempotent_under_scrubbed_env(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
    ) -> None:
        """unhalt-global.sh is idempotent under scrubbed env: exits 0 when no HALT exists.

        Calling unhalt when no HALT file is present must exit 0 gracefully.
        """
        root = two_project_root
        assert not (root / "HALT").exists(), "Pre-condition: HALT must not exist."

        foreign_cwd = tmp_path / "unhalt_idempotent_cwd"
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(_UNHALT_GLOBAL_SCRIPT, [], root, foreign_cwd)

        assert result.returncode == 0, (
            f"unhalt-global.sh exited non-zero when no HALT existed (expected idempotent 0).\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


# ---------------------------------------------------------------------------
# Tests: scrubbed-env fixture for the census closer (pp_run_ops via close_item)
# ---------------------------------------------------------------------------


class TestScrubbedEnvCensusCloser:
    """The pp_run_ops-based close_item pathway succeeds under scrubbed env + foreign cwd.

    This is a production failure shape: the census closer
    in wake_common.sh calls pp_run_ops to invoke close_item.  When run from
    a cron environment (scrubbed env, foreign cwd, no PYTHONPATH), bare
    python3 -m invocations fail.  pp_run_ops resolves PYTHONPATH from its
    own location, making the invocation cwd-independent.

    These tests exercise the same pathway end-to-end by invoking close.sh
    (which sources pp_run_ops and calls close_item) under the same
    scrubbed-env shape the census closer runs in.  A passing test here
    confirms that this failure mode is fixed and remains fixed.
    """

    @pytest.mark.parametrize(
        "task_id, foreign_cwd_name, failure_context",
        [
            pytest.param(
                "CODER-20260628-T070-close-item-scrubbed-env",
                "census_closer_scrubbed_cwd",
                "This is the BUG-0082 production failure shape: python3 -m pgai_agent_kanban.ops "
                "must be cwd-independent.  Ensure all call sites use pp_run_ops.",
                id="close_item_via_pp_run_ops_from_scrubbed_env",
            ),
            pytest.param(
                "CODER-20260628-T071-no-pythonpath-needed",
                "no_pythonpath_cwd",
                "pp_run_ops must not require PYTHONPATH to be set by the caller.",
                id="close_item_does_not_require_pythonpath_in_environment",
            ),
        ],
    )
    def test_close_item_via_pp_run_ops_from_scrubbed_env(
        self,
        two_project_root: pathlib.Path,
        tmp_path: pathlib.Path,
        task_id: str,
        foreign_cwd_name: str,
        failure_context: str,
    ) -> None:
        """close_item succeeds when PYTHONPATH is absent and cwd is foreign.

        This is the canonical scrubbed-env + foreign-cwd regression: the exact
        environment shape that caused a production failure.  close.sh
        routes through pp_run_ops, which sets PYTHONPATH correctly from its own
        file location regardless of the caller's environment.  Two independent
        invocations exercise this: one framed as the original production
        reproduction, one framed as the "no PYTHONPATH required" corollary
        (pp_run_ops derives the own-tree root from BASH_SOURCE and constructs
        PYTHONPATH internally — the calling environment must not need to
        provide PYTHONPATH at all).
        """
        root = two_project_root
        task_dir = _build_task_folder(root, "project-a", task_id, state="BACKLOG")

        foreign_cwd = tmp_path / foreign_cwd_name
        foreign_cwd.mkdir(parents=True, exist_ok=True)

        result = _run_operator_scrubbed_foreign_cwd(
            _CLOSE_SCRIPT,
            ["--project", "project-a", "--key", task_id],
            root,
            foreign_cwd,
        )

        assert result.returncode == 0, (
            f"close_item via pp_run_ops failed under scrubbed env + foreign cwd.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}\n"
            f"{failure_context}"
        )
        assert _read_status_state(task_dir) == "DONE", (
            f"Task must be DONE after close_item via pp_run_ops under scrubbed env.\n"
            f"status.md:\n{(task_dir / 'status.md').read_text(encoding='utf-8')}"
        )


# ---------------------------------------------------------------------------
# --kanban-root on every manifest verb
# ---------------------------------------------------------------------------

# Arguments each manifest verb runs with beside --kanban-root: real flags of
# that verb, chosen so the run either reads the scratch root or stops at its
# own validation before changing anything outside it. A verb added to the
# manifest gets an entry here; the coverage test below names a missing one.
_ROOT_FLAG_VERB_ARGS: dict[str, list[str]] = {
    "halt": ["--project", "project-a"],
    "unhalt": ["--project", "project-a"],
    "halt-global": [],
    "unhalt-global": [],
    "halt-after": ["--project", "project-a", "--until", "not-a-version"],
    "defer": ["--project", "project-a", "--until", "not-a-version"],
    "undefer": ["--project", "project-a"],
    "deep-verify": ["--project", "project-a"],
    "cold-build-now": ["--project", "project-a"],
    "wake-now": ["--agent", "not-a-role"],
    "show": ["--project", "project-a", "--key", "NOPE-1"],
    "show-queues": ["--project", "project-a"],
    "why": ["--project", "project-a"],
    "release-locks": ["--release", "nothing-held"],
    "unwind-rc": ["--project", "project-a", "--key", "v9.9.9", "--dry-run"],
    "verify-rc-state": ["project-a"],
    "reset": ["--project", "project-a", "--key", "NOPE-1"],
    "close": ["--project", "project-a", "--key", "NOPE-1"],
    "wontdo": ["--project", "project-a", "--key", "NOPE-1"],
    "delete": ["--project", "project-a", "--key", "NOPE-1", "--dry-run"],
    "intake": ["--project", "project-a", "--file", "no-such-file.md"],
    "set-version-ceiling": ["--project", "project-a", "--show"],
    "set-integration-tests": ["--project", "project-a", "--show"],
    "switch-provider": ["--provider", "not-a-provider"],
    "create-project": ["--project", "Not_A_Valid_Name"],
    "add-project": ["--project", "Not_A_Valid_Name"],
    "remove-project": ["--project", "no-such-project", "--dry-run"],
    "ship-rc": ["--project", "project-a", "--key", "v9.9.9", "--dry-run"],
    "rc-metrics": ["--project", "project-a"],
    "agent-metrics": ["--project", "project-a"],
    "cancel-rc": ["--project", "project-a", "--key", "not-a-version"],
    "release-state": ["--project", "project-a"],
    "deep-verify-status": ["--project", "project-a"],
    "archive": ["--project", "project-a", "--dry-run"],
    "inbox": ["list", "--project", "project-a"],
    "install-skills": ["--list"],
    "install-agents": ["--list"],
    "provider-status": [],
    "code-graph": ["--project", "project-a", "status"],
}

# What a parser says when it meets an option or a value it does not take.
_ROOT_FLAG_REFUSED_RE = re.compile(
    r"unknown (argument|flag|option)|unexpected (positional|argument)|unrecognized arguments|"
    r"positional argument|kanban_root_unset",
    re.IGNORECASE,
)


def _active_manifest_verbs() -> list[tuple[str, str]]:
    """``(verb, script)`` for every active verb in the operator verb manifest."""
    from pgai_agent_kanban.lib.operator_verb_manifest import load_manifest

    return [(v.name, v.script) for v in load_manifest().values() if v.status == "active" and v.script]


def _run_unrooted(
    script: str, argv: list[str], tmp_path: pathlib.Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run a dev-tree verb with no root variable exported and no shell-env beside it."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    temp_root = tmp_path / "temp"
    temp_root.mkdir(exist_ok=True)
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
        **(extra_env or {}),
    }
    return subprocess.run(
        ["bash", str(_TEAM_DIR / script), *argv],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


class TestKanbanRootOptionOnEveryVerb:
    """Every manifest verb takes --kanban-root DIR / --kanban-root=DIR anywhere on its line."""

    def test_every_manifest_verb_has_arguments_for_the_root_option_run(self) -> None:
        missing = sorted({verb for verb, _ in _active_manifest_verbs()} - set(_ROOT_FLAG_VERB_ARGS))
        assert not missing, f"add an entry to _ROOT_FLAG_VERB_ARGS for: {', '.join(missing)}"

    @pytest.mark.parametrize("form", ["separate-first", "joined-last"])
    @pytest.mark.parametrize("verb, script", _active_manifest_verbs())
    def test_verb_accepts_the_root_option_with_no_root_in_the_environment(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path, verb: str, script: str, form: str
    ) -> None:
        assert not (_TEAM_DIR / "shell-env").exists(), "a shell-env beside the dev-tree scripts would supply a root"
        args = _ROOT_FLAG_VERB_ARGS.get(verb, [])
        if form == "separate-first":
            argv = ["--kanban-root", str(two_project_root), *args]
        else:
            argv = [*args, f"--kanban-root={two_project_root}"]
        result = _run_unrooted(script, argv, tmp_path)
        output = result.stdout + result.stderr
        refused = _ROOT_FLAG_REFUSED_RE.search(output)
        assert refused is None, f"{script} {' '.join(argv)} refused the root option:\n{output}"

    def test_root_option_acts_on_the_root_it_names(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path
    ) -> None:
        result = _run_unrooted(
            "scripts/halt.sh", ["--project", "project-a", f"--kanban-root={two_project_root}"], tmp_path
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (two_project_root / "projects" / "project-a" / "HALT").is_file()

    @pytest.mark.parametrize("verb, script", _active_manifest_verbs())
    def test_verb_help_lists_the_root_option(self, tmp_path: pathlib.Path, verb: str, script: str) -> None:
        result = _run_unrooted(script, ["--help"], tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "--kanban-root" in result.stdout + result.stderr, f"{script} --help does not list --kanban-root"


def _free_port() -> int:
    """A TCP port nothing listens on, so api-server.sh status probes an idle port."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# Scripts outside the verb manifest that take --kanban-root through the shared
# start-up, with arguments that stop at the script's own checks against the
# scratch root before anything outside it changes.
_ROOT_FLAG_OTHER_SCRIPTS: dict[str, list[str]] = {
    "scripts/cm/release.sh": ["--project", "project-a", "--decide-only"],
    "scripts/cm/open-rc.sh": ["--project", "project-a", "not-a-version"],
    "scripts/api-server.sh": ["status"],
}


class TestKanbanRootOptionOnReleaseAndServerScripts:
    """release.sh, open-rc.sh and api-server.sh take --kanban-root first or last, and list it in --help."""

    @pytest.mark.parametrize("form", ["separate-first", "separate-last", "joined-first", "joined-last"])
    @pytest.mark.parametrize("script", sorted(_ROOT_FLAG_OTHER_SCRIPTS))
    def test_script_accepts_the_root_option_first_or_last(
        self, two_project_root: pathlib.Path, tmp_path: pathlib.Path, script: str, form: str
    ) -> None:
        args = _ROOT_FLAG_OTHER_SCRIPTS[script]
        option = ["--kanban-root", str(two_project_root)] if form.startswith("separate") else [
            f"--kanban-root={two_project_root}"
        ]
        argv = [*option, *args] if form.endswith("first") else [*args, *option]
        result = _run_unrooted(script, argv, tmp_path, {"PGAI_API_PORT": str(_free_port())})
        output = result.stdout + result.stderr
        assert _ROOT_FLAG_REFUSED_RE.search(output) is None, f"{script} {' '.join(argv)} refused the root option:\n{output}"
        assert "kanban_root.needs_directory" not in output, output
        if script == "scripts/api-server.sh":
            assert result.returncode == 1 and result.stdout.strip() == "not running", output

    @pytest.mark.parametrize("script", sorted(_ROOT_FLAG_OTHER_SCRIPTS))
    def test_script_help_lists_the_root_option(self, tmp_path: pathlib.Path, script: str) -> None:
        result = _run_unrooted(script, ["--help"], tmp_path)
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "--kanban-root DIR" in output, f"{script} --help does not list --kanban-root DIR"
