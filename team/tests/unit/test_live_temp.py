"""
test_live_temp.py
=================
pgai_agent_kanban.testing.live_temp: the listing of the live temp root the
unit runner takes around the suite, and the comparison that names each new
entry no wake, dashboard or cron makes.

Coverage:
  - the listing holds the top-level names and projects/<name> one level
    down, and an absent root lists nothing;
  - a new top-level name is accepted when the temp name list knows it, it
    is a provider session folder or it has an agent scratch folder's shape
    (sandbox-XXXXXX, tester055-bugs-XXXX), and reported otherwise; the
    files run-gated-suites.sh writes in its default --out-dir are accepted
    by their exact names only;
  - an agent scratch folder made during the run is not printed by the CLI's
    compare, while a literal-path write beside it still is;
  - a registered project's runner scratch root (pgai_<name>_tmp, as
    pgai_myapp_tmp) is accepted at the top level only while the kanban root
    registers a project, never as pgai_kanban_tmp, and the CLI's compare
    skips it while still printing a literal-path write beside it;
  - a new projects/<name> is accepted only for a project registered in the
    kanban root's projects.cfg;
  - an entry present before is never reported, whatever its name;
  - the CLI's compare prints full paths, reads the earlier listing from
    stdin, and exits 2 naming the file it cannot read.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.testing import live_temp

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


def _mkdirs(root: pathlib.Path, *names: str) -> None:
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)


def _register(kanban_root: pathlib.Path, *projects: str) -> None:
    kanban_root.mkdir(parents=True, exist_ok=True)
    body = "".join(f"[project:{name}]\npriority = 1\n" for name in projects)
    (kanban_root / "projects.cfg").write_text(body, encoding="utf-8")


def test_listing_holds_top_level_names_and_project_entries(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "live"
    _mkdirs(root, "lint", "projects/alpha", "projects/beta")
    (root / "targeted-unit.exit").write_text("0\n", encoding="utf-8")

    assert live_temp.list_entries(root) == [
        "lint",
        "projects",
        "projects/alpha",
        "projects/beta",
        "targeted-unit.exit",
    ]


def test_absent_root_lists_nothing(tmp_path: pathlib.Path) -> None:
    assert live_temp.list_entries(tmp_path / "missing") == []


@pytest.mark.parametrize(
    ("entry", "accepted"),
    [
        pytest.param("lint", True, id="listed-fixed-name"),
        pytest.param("crontab_seam.Ab12Cd", True, id="listed-glob"),
        pytest.param("claude-1234", True, id="provider-session"),
        pytest.param("codex-run", True, id="provider-session-codex"),
        pytest.param("fixture-written-here", False, id="unlisted"),
        pytest.param("some-test-wrote-this.txt", False, id="unlisted-file"),
        pytest.param("unit.exit", True, id="gated-suites-unit-exit"),
        pytest.param("unit.log", True, id="gated-suites-unit-log"),
        pytest.param("integration.exit", True, id="gated-suites-integration-exit"),
        pytest.param("integration.log", True, id="gated-suites-integration-log"),
        pytest.param("integration.level", True, id="gated-suites-level-record"),
        pytest.param("integration.slow-deselected", True, id="gated-suites-slow-deselected"),
        pytest.param("integration.count.log", True, id="gated-suites-count-log"),
        pytest.param("unit.exit.bak", False, id="gated-suites-name-with-a-suffix"),
        pytest.param("system.exit", False, id="other-suite-exit-name"),
        pytest.param("pgai-test-run.Ab12Cd", False, id="scratch-root-name-is-not-a-live-name"),
        pytest.param("tester055-bugs-wxLv", True, id="agent-draft-dir"),
        pytest.param("tester999-bugs-Ab12", True, id="agent-draft-dir-other-task"),
        pytest.param("sandbox-Ab12Cd", True, id="agent-sandbox"),
        pytest.param("coder057-scratch-Ab12", True, id="agent-scratch-coder"),
        pytest.param("pm12-plan-Ab12", True, id="agent-scratch-two-letter-role-with-number"),
        pytest.param("pm-plan-Ab12", False, id="two-letter-role-without-number"),
        pytest.param("sandbox", False, id="bare-sandbox-word"),
        pytest.param("written-by-literal-path", False, id="literal-path-write"),
        pytest.param("pgai_myapp_tmp", True, id="registered-project-runner-root"),
        pytest.param("pgai_my-app_tmp", True, id="registered-project-runner-root-dashed"),
        pytest.param("pgai_kanban_tmp", False, id="kanban-temp-root-name-is-not-a-runner-root"),
        pytest.param("pgai__tmp", False, id="runner-root-shape-without-a-name"),
        pytest.param("pgai_myapp_tmp.bak", False, id="runner-root-name-with-a-suffix"),
        pytest.param("projects/alpha", True, id="registered-project"),
        pytest.param("projects/ready-second", False, id="unregistered-project"),
    ],
)
def test_an_entry_is_accepted_only_when_a_wake_dashboard_or_cron_makes_it(entry: str, accepted: bool) -> None:
    assert live_temp.is_accepted(entry, ["alpha"]) is accepted


def test_a_runner_root_is_reported_while_no_project_is_registered() -> None:
    assert live_temp.is_accepted("pgai_myapp_tmp", []) is False
    assert live_temp.is_accepted("pgai_myapp_tmp", ["my-app"]) is True


def test_only_new_unaccepted_entries_are_reported() -> None:
    before = ["lint", "stale-from-earlier"]
    after = ["lint", "stale-from-earlier", "durations", "new-by-literal-path", "projects/zeta"]

    assert live_temp.new_entries(before, after, registered=[]) == ["new-by-literal-path", "projects/zeta"]


def _run_cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.testing.live_temp", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=_TEAM_DIR,
        timeout=60,
        check=False,
    )


def test_cli_compare_prints_the_full_path_of_each_new_entry(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "live"
    kanban_root = tmp_path / "kanban"
    _register(kanban_root, "alpha")
    _mkdirs(root, "lint", "projects/alpha")
    before = _run_cli("list", str(root))
    assert before.returncode == 0, before.stderr
    _mkdirs(root, "written-by-a-test", "projects/alpha/worktrees", "projects/gamma", "claude-77")

    result = _run_cli("compare", str(root), "--before", "-", "--kanban-root", str(kanban_root), stdin=before.stdout)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{root}/projects/gamma", f"{root}/written-by-a-test"]


def test_cli_compare_skips_an_agent_scratch_folder_and_still_prints_a_literal_path_write(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "live"
    kanban_root = tmp_path / "kanban"
    _register(kanban_root, "alpha")
    _mkdirs(root, "lint", "projects/alpha")
    before = _run_cli("list", str(root))
    assert before.returncode == 0, before.stderr
    draft_dir = subprocess.run(
        ["mktemp", "-d", "-p", str(root), "tester999-bugs-XXXX"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    sandbox = subprocess.run(
        ["mktemp", "-d", "-p", str(root), "sandbox-XXXXXX"], capture_output=True, text=True, timeout=60, check=True
    ).stdout.strip()
    assert pathlib.Path(draft_dir).is_dir() and pathlib.Path(sandbox).is_dir()
    _mkdirs(root, "written-by-literal-path", "projects/unregistered-demo")

    result = _run_cli("compare", str(root), "--before", "-", "--kanban-root", str(kanban_root), stdin=before.stdout)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{root}/projects/unregistered-demo", f"{root}/written-by-literal-path"]


def test_cli_compare_skips_a_registered_projects_runner_root_and_still_prints_a_literal_path_write(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "live"
    kanban_root = tmp_path / "kanban"
    _register(kanban_root, "my-app")
    _mkdirs(root, "lint", "projects/my-app")
    before = _run_cli("list", str(root))
    assert before.returncode == 0, before.stderr
    _mkdirs(root, "pgai_myapp_tmp", "written-by-literal-path")

    registered = _run_cli("compare", str(root), "--before", "-", "--kanban-root", str(kanban_root), stdin=before.stdout)
    unregistered = _run_cli("compare", str(root), "--before", "-", stdin=before.stdout)

    assert registered.returncode == 0, registered.stderr
    assert registered.stdout.splitlines() == [f"{root}/written-by-literal-path"]
    assert unregistered.returncode == 0, unregistered.stderr
    assert unregistered.stdout.splitlines() == [f"{root}/pgai_myapp_tmp", f"{root}/written-by-literal-path"]


def test_cli_compare_refuses_an_unreadable_listing_naming_it(tmp_path: pathlib.Path) -> None:
    missing = tmp_path / "no-such-listing"

    result = _run_cli("compare", str(tmp_path), "--before", str(missing))

    assert result.returncode == 2
    assert str(missing) in result.stderr
    assert result.stdout == ""
