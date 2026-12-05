"""
test_verify_quarantine_visibility.py
====================================
Keeps verification/verify_quarantine_visibility.sh honest when a command it
captures fails.

The verifier runs under ``set -euo pipefail`` and captures the output of a
synthetic quarantine helper (Step C) and of scan_attention.py (Steps D and
F). A capture that exits non-zero must be recorded as a FAIL line carrying
its output; the run must still reach CLEANUP (which removes its sandbox and
helper script) and SUMMARY (which emits the checks_failed error contract and
exits 1). This module asserts:

  1. Pointed at a dev tree with no team/ tree -- so
     team/scripts/lib/ini_parser.sh is missing and the Step C helper fails --
     the verifier exits 1, prints a FAIL line naming Step C with the
     helper's output, prints CLEANUP and SUMMARY after it, emits the
     ``verify_quarantine_visibility.checks_failed`` contract on stderr, and
     leaves no ``verify_quarantine_*`` entry under the temp root.
  2. Pointed at the shipped tree, the verifier still passes every check,
     exits 0 and leaves the temp root empty.
  3. The verifier script parses (bash -n).
  4. With no kanban root named (no --kanban-root, PGAI_AGENT_KANBAN_ROOT_PATH
     unset, no install shell-env exporting one) the run is refused with the
     ``verify_quarantine_visibility.kanban_root_unset`` contract before any
     root is read or any check runs, ignoring a decoy root under HOME; an
     installed copy reads the root its install's shell-env exports.

Every run uses a sandbox root under pytest's tmp_path with all five
live-install names set or cleared together (docs/test-authoring-guidelines.md
"Live-install safety"): KANBAN_ROOT, PGAI_AGENT_KANBAN_ROOT_PATH and
PGAI_AGENT_KANBAN_TEMP_DIR point into the sandbox, PGAI_TASKS_DIR and
PGAI_PROJECT_ROOT are unset. The verifier runs from tmp_path. No live task
folder or temp root entry is read or written.
"""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil

import pytest

from tests.unit.shell_harness import run_bash

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_ROOT.parent
_VERIFIER = _TEAM_ROOT / "verification" / "verify_quarantine_visibility.sh"

_ERROR_KEY = "verify_quarantine_visibility.checks_failed"
_SUMMARY_FAILED_RE = re.compile(r"^\s*Failed:\s+(\d+)\s*$", re.MULTILINE)


def _diagnostic(result) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _run_verifier_in_sandbox(tmp_path: pathlib.Path, dev_tree: pathlib.Path):
    """Run the verifier against *dev_tree* with every live-install name
    pointed into a sandbox; return the result and the sandbox temp root."""
    sandbox = tmp_path / "sandbox"
    temp_root = sandbox / "tmp"
    temp_root.mkdir(parents=True)
    script = (
        "env -u PGAI_TASKS_DIR -u PGAI_PROJECT_ROOT "
        f'KANBAN_ROOT="{sandbox}" '
        f'PGAI_AGENT_KANBAN_ROOT_PATH="{sandbox}" '
        f'PGAI_AGENT_KANBAN_TEMP_DIR="{temp_root}" '
        f'bash "{_VERIFIER}" --dev-tree "{dev_tree}"'
    )
    return run_bash(tmp_path, script, timeout=180, cwd=tmp_path), temp_root


def _leftovers(temp_root: pathlib.Path) -> list[str]:
    return sorted(p.name for p in temp_root.glob("verify_quarantine_*"))


def test_failing_quarantine_helper_is_recorded_and_run_reaches_summary(tmp_path):
    # An empty dev tree: team/scripts/lib/ini_parser.sh (and every other
    # file the verifier reads) is missing, so the Step C helper exits
    # non-zero and both scan_attention.py captures fail too.
    dev_tree = tmp_path / "emptydev"
    dev_tree.mkdir()
    assert not (dev_tree / "team" / "scripts" / "lib" / "ini_parser.sh").exists()

    result, temp_root = _run_verifier_in_sandbox(tmp_path, dev_tree)

    assert result.returncode == 1, _diagnostic(result)

    lines = result.stdout.splitlines()
    step_c_fail = [i for i, line in enumerate(lines) if line.lstrip().startswith("FAIL: STEP C")]
    assert step_c_fail, f"no FAIL line naming Step C\n{_diagnostic(result)}"
    fail_line = lines[step_c_fail[0]]
    # The helper's own error output is shown on the FAIL line.
    assert (
        "ini_parser.sh" in fail_line and "No such file or directory" in fail_line
    ), f"Step C FAIL line does not show the helper's output: {fail_line!r}\n{_diagnostic(result)}"

    cleanup = [i for i, line in enumerate(lines) if line.strip() == "=== CLEANUP ==="]
    summary = [i for i, line in enumerate(lines) if line.strip() == "=== SUMMARY ==="]
    assert cleanup and summary, f"CLEANUP or SUMMARY section missing\n{_diagnostic(result)}"
    assert step_c_fail[0] < cleanup[0] < summary[0], _diagnostic(result)

    failed = _SUMMARY_FAILED_RE.search(result.stdout)
    assert failed and int(failed.group(1)) > 0, _diagnostic(result)

    # The checks_failed contract on stderr: the key plus non-blank message
    # and remedy lines.
    stderr_lines = result.stderr.splitlines()
    assert any(
        line.startswith("error:") and line.split(":", 1)[1].strip() == _ERROR_KEY for line in stderr_lines
    ), _diagnostic(result)
    for field in ("message:", "remedy:"):
        values = [line.split(":", 1)[1].strip() for line in stderr_lines if line.startswith(field)]
        assert values and all(values), f"blank or missing {field} line\n{_diagnostic(result)}"

    # CLEANUP ran: neither the sandbox directory nor the helper script remains.
    assert _leftovers(temp_root) == [], _diagnostic(result)


def test_verifier_passes_on_shipped_tree(tmp_path):
    result, temp_root = _run_verifier_in_sandbox(tmp_path, _REPO_ROOT)

    assert result.returncode == 0, _diagnostic(result)
    assert "ALL CHECKS PASSED" in result.stdout, _diagnostic(result)
    assert "FAIL:" not in result.stdout, _diagnostic(result)
    assert _ERROR_KEY not in result.stderr, _diagnostic(result)
    assert _leftovers(temp_root) == [], _diagnostic(result)


def test_verifier_script_parses(tmp_path):
    result = run_bash(tmp_path, f'bash -n "{_VERIFIER}"', cwd=tmp_path)
    assert result.returncode == 0, _diagnostic(result)


def _run_without_dev_tree_flag(tmp_path: pathlib.Path, env: str = "", verifier: pathlib.Path = _VERIFIER):
    sandbox = tmp_path / "sandbox"
    temp_root = sandbox / "tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    script = (
        "env -u PGAI_TASKS_DIR -u PGAI_PROJECT_ROOT -u PGAI_PROJECT_NAME -u PGAI_DEV_TREE_PATH "
        f'KANBAN_ROOT="{sandbox}" '
        f'PGAI_AGENT_KANBAN_ROOT_PATH="{sandbox}" '
        f'PGAI_AGENT_KANBAN_TEMP_DIR="{temp_root}" {env} '
        f'bash "{verifier}"'
    )
    return run_bash(tmp_path, script, timeout=180, cwd=tmp_path)


def _verifier_under_a_dev_tree_path(tmp_path: pathlib.Path) -> pathlib.Path:
    """Copy the verifier and the lib trees it sources into a checkout whose
    path contains develop/pgai-agent-kanban, the operator's dev-tree shape."""
    checkout_team = tmp_path / "home" / "develop" / "pgai-agent-kanban" / "team"
    shutil.copytree(_TEAM_ROOT / "verification", checkout_team / "verification")
    shutil.copytree(_TEAM_ROOT / "scripts" / "lib", checkout_team / "scripts" / "lib")
    return checkout_team / "verification" / _VERIFIER.name


def _remedy_dev_tree(remedy: str) -> str:
    """The value the remedy command passes to --dev-tree."""
    words = shlex.split(remedy.split(":", 1)[1])
    return words[words.index("--dev-tree") + 1]


@pytest.mark.parametrize("location", ["shipped", "under-develop-pgai-agent-kanban"])
def test_no_dev_tree_known_is_refused_with_a_runnable_remedy(tmp_path, location):
    verifier = _VERIFIER if location == "shipped" else _verifier_under_a_dev_tree_path(tmp_path)
    result = _run_without_dev_tree_flag(tmp_path, verifier=verifier)

    assert result.returncode == 1, _diagnostic(result)
    assert "error:   verify_quarantine_visibility.dev_tree_unresolved" in result.stderr
    remedy = next(l for l in result.stderr.splitlines() if l.startswith("remedy:"))
    assert "<" not in remedy and ">" not in remedy, remedy
    assert "--dev-tree /srv/develop/my-app" in remedy
    # What the script guessed is the --dev-tree value; the remedy also names
    # the script's own path, which may sit in any checkout.
    dev_tree = _remedy_dev_tree(remedy)
    assert dev_tree == "/srv/develop/my-app" and "develop/pgai-agent-kanban" not in dev_tree, remedy
    assert "=== STEP A" not in result.stdout, "no check may run without a dev tree"


def test_dev_tree_defaults_to_the_projects_dev_tree_path(tmp_path):
    dev_tree = tmp_path / "configured-dev"
    dev_tree.mkdir()
    project_dir = tmp_path / "sandbox" / "projects" / "pgai-agent-kanban"
    project_dir.mkdir(parents=True)
    (project_dir / "project.cfg").write_text(
        f"[project]\nproject_name = pgai-agent-kanban\ndev_tree_path = {dev_tree}\n", encoding="utf-8"
    )
    result = _run_without_dev_tree_flag(tmp_path)

    # The run checked the configured tree: its missing lib is what Step C reports.
    assert "verify_quarantine_visibility.dev_tree_unresolved" not in result.stderr, _diagnostic(result)
    assert f"{dev_tree}/team/scripts/lib/ini_parser.sh" in result.stdout, _diagnostic(result)


_ROOT_UNSET_KEY = "verify_quarantine_visibility.kanban_root_unset"


def _run_with_no_root_named(tmp_path: pathlib.Path, args: str = "", verifier: pathlib.Path = _VERIFIER):
    """Run the verifier with no kanban root named: PGAI_AGENT_KANBAN_ROOT_PATH
    and KANBAN_ROOT unset, no --kanban-root, and a scratch HOME holding a
    decoy pgai_agent_kanban/ whose project.cfg names a dev tree, so a run that
    fell back to HOME would find a root and a dev tree there. Return the
    result and the decoy root."""
    home = tmp_path / "home"
    decoy = home / "pgai_agent_kanban"
    decoy_project = decoy / "projects" / "pgai-agent-kanban"
    decoy_project.mkdir(parents=True)
    decoy_dev = tmp_path / "decoy-dev"
    decoy_dev.mkdir()
    (decoy_project / "project.cfg").write_text(
        f"[project]\nproject_name = pgai-agent-kanban\ndev_tree_path = {decoy_dev}\n", encoding="utf-8"
    )
    (decoy / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{decoy}"\n', encoding="utf-8")
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    script = (
        "env -u PGAI_TASKS_DIR -u PGAI_PROJECT_ROOT -u PGAI_PROJECT_NAME -u PGAI_DEV_TREE_PATH "
        "-u PGAI_AGENT_KANBAN_ROOT_PATH -u KANBAN_ROOT "
        f'HOME="{home}" PGAI_AGENT_KANBAN_TEMP_DIR="{temp_root}" '
        f'bash "{verifier}" {args}'
    )
    return run_bash(tmp_path, script, timeout=180, cwd=tmp_path), decoy


@pytest.mark.parametrize("args", ["", "--dev-tree /srv/develop/my-app"])
def test_no_kanban_root_named_is_refused_before_any_root_is_read(tmp_path, args):
    result, decoy = _run_with_no_root_named(tmp_path, args)

    assert result.returncode != 0, _diagnostic(result)
    stderr_lines = result.stderr.splitlines()
    assert any(
        line.startswith("error:") and line.split(":", 1)[1].strip() == _ROOT_UNSET_KEY for line in stderr_lines
    ), _diagnostic(result)
    for field in ("message:", "remedy:"):
        values = [line.split(":", 1)[1].strip() for line in stderr_lines if line.startswith(field)]
        assert values and all(values), f"blank or missing {field} line\n{_diagnostic(result)}"
    remedy = next(line for line in stderr_lines if line.startswith("remedy:"))
    assert "<" not in remedy and ">" not in remedy, remedy
    assert "--kanban-root /srv/pgai_agent_kanban" in remedy, remedy
    # The decoy under HOME is neither used nor named, and no check ran.
    assert str(decoy) not in result.stdout + result.stderr, _diagnostic(result)
    assert "verify_quarantine_visibility.dev_tree_unresolved" not in result.stderr, _diagnostic(result)
    assert "=== STEP" not in result.stdout, _diagnostic(result)


def test_no_kanban_root_refusal_runs_the_remedy_as_printed(tmp_path):
    # The remedy's --kanban-root example clears the refusal: the run moves on
    # to resolving its dev tree (and, with none configured there, refuses
    # for that reason instead).
    result, _decoy = _run_with_no_root_named(tmp_path, "--kanban-root /srv/pgai_agent_kanban")

    assert _ROOT_UNSET_KEY not in result.stderr, _diagnostic(result)
    assert "verify_quarantine_visibility.dev_tree_unresolved" in result.stderr, _diagnostic(result)
    assert "=== STEP" not in result.stdout, _diagnostic(result)


def test_kanban_root_is_read_from_the_install_shell_env(tmp_path):
    # Installed as <root>/verification/, the verifier reads the root the
    # install's <root>/shell-env exports when nothing else names one.
    install = tmp_path / "install"
    shutil.copytree(_TEAM_ROOT / "verification", install / "verification")
    shutil.copytree(_TEAM_ROOT / "scripts" / "lib", install / "scripts" / "lib")
    configured_dev = tmp_path / "configured-dev"
    configured_dev.mkdir()
    project_dir = install / "projects" / "pgai-agent-kanban"
    project_dir.mkdir(parents=True)
    (project_dir / "project.cfg").write_text(
        f"[project]\nproject_name = pgai-agent-kanban\ndev_tree_path = {configured_dev}\n", encoding="utf-8"
    )
    (install / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{install}"\n', encoding="utf-8")

    result, decoy = _run_with_no_root_named(tmp_path, verifier=install / "verification" / _VERIFIER.name)

    assert _ROOT_UNSET_KEY not in result.stderr, _diagnostic(result)
    # The run checked the dev tree the install's project.cfg names.
    assert f"{configured_dev}/team/scripts/lib/ini_parser.sh" in result.stdout, _diagnostic(result)
    assert str(decoy) not in result.stdout + result.stderr, _diagnostic(result)
