"""
test_runner_quarantine_marker.py
================================
Behavioural tests for the ``quarantine`` and ``slow`` pytest markers and
the gated runners' marker selection (run-unit-tests.sh and
run-integration-tests.sh).

WHAT THE MARKERS PROMISE
------------------------
- ``quarantine`` and ``slow`` are registered markers in team/pyproject.toml,
  so ``--strict-markers`` accepts them;
- the shared helper prints ``not quarantine and not slow`` by default,
  ``not quarantine`` for ``--full`` and ``quarantine`` for ``--quarantined``;
- every default run of either runner deselects quarantined and slow-tier
  tests (``-m "not quarantine and not slow"``), and a ``--files`` targeted
  run honours the same exclusion;
- run-integration-tests.sh ``--full`` runs the slow tier too (alone or with
  ``--files``), refuses ``--quarantined`` beside it dual-channel, and
  ``--count`` prints one whole number with no gate, lint or test run and
  nothing written;
- ``--quarantined`` runs exactly the quarantined tests and nothing else,
  alone or combined with ``--files``;
- a targeted run whose named files hold only quarantined tests exits 0 with
  a narration rather than failing on pytest's "no tests ran" exit 5;
- the printed "Replay this exact run:" line keeps the multi-word ``-m``
  expression as one argument, so pasting it reproduces the same selection;
- ``--help`` documents ``--quarantined``;
- every ``quarantine`` mark in team/tests/ carries a non-empty ``reason``.

WHY A FIXTURE TREE
------------------
Same reasoning as test_runner_targeted_files.py, whose fixture builder and
sandbox this module reuses: running a real runner against the real
team/tests/ tree from inside this pytest process would recursively re-run
the suite. Each case gets a throwaway REPO_ROOT-shaped tree holding the
REAL runner, the REAL scripts/lib/ and the REAL team/pyproject.toml, plus
stub gates, and a small set of fixture test files whose names say which
selection they belong to.
"""

from __future__ import annotations

import ast
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.test_runner_targeted_files import (
    _RUNNER_CONFIG,
    _RUNNER_NAMES,
    _Sandbox,
    _build_fixture,
    _describe,
    _exit_file,
)

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_PYPROJECT = _TEAM_DIR / "pyproject.toml"

# Fixture test files written into each runner's test root. Names carry the
# selection each test belongs to, so an output line naming one is
# unambiguous evidence of what was collected.
_MIXED_FILE = "test_mixed_selection.py"
_MIXED_SOURCE = (
    "import pytest\n"
    "\n"
    "def test_plain_case_runs_by_default():\n"
    "    assert True\n"
    "\n"
    "@pytest.mark.quarantine(reason='timing-dependent fixture case')\n"
    "def test_quarantined_case_in_mixed_file():\n"
    "    assert True\n"
)
_ALL_QUARANTINED_FILE = "test_all_quarantined.py"
_ALL_QUARANTINED_SOURCE = (
    "import pytest\n"
    "\n"
    "pytestmark = pytest.mark.quarantine(reason='order-dependent fixture module')\n"
    "\n"
    "def test_quarantined_case_in_quarantined_module():\n"
    "    assert True\n"
)

_SLOW_FILE = "test_slow_tier.py"
_SLOW_SOURCE = (
    "import pytest\n"
    "\n"
    "def test_plain_case_beside_the_slow_tier():\n"
    "    assert True\n"
    "\n"
    "@pytest.mark.slow\n"
    "def test_slow_case_runs_only_with_full():\n"
    "    assert True\n"
)

_PLAIN = "test_plain_case_runs_by_default"
_QUARANTINED = ["test_quarantined_case_in_mixed_file", "test_quarantined_case_in_quarantined_module"]
_BESIDE_SLOW = "test_plain_case_beside_the_slow_tier"
_SLOW = "test_slow_case_runs_only_with_full"
_INTEGRATION = "run-integration-tests.sh"


def _build_marker_fixture(tmp_path: pathlib.Path, runner_name: str) -> pathlib.Path:
    """Ticket fixture tree plus the real pyproject.toml and the marker files.

    The deliberately failing test_other.py from the shared builder is
    removed so a full (non --files) run can pass; test_named.py stays as a
    second unmarked test.
    """
    team = _build_fixture(tmp_path, runner_name)
    shutil.copy2(_PYPROJECT, team / "pyproject.toml")
    test_dir = team / _RUNNER_CONFIG[runner_name]["test_dir"]
    (test_dir / "test_other.py").unlink()
    (test_dir / _MIXED_FILE).write_text(_MIXED_SOURCE, encoding="utf-8")
    (test_dir / _ALL_QUARANTINED_FILE).write_text(_ALL_QUARANTINED_SOURCE, encoding="utf-8")
    return team


def _build_tier_fixture(tmp_path: pathlib.Path, runner_name: str) -> pathlib.Path:
    """The marker fixture plus a file holding one plain and one slow test."""
    team = _build_marker_fixture(tmp_path, runner_name)
    test_dir = team / _RUNNER_CONFIG[runner_name]["test_dir"]
    (test_dir / _SLOW_FILE).write_text(_SLOW_SOURCE, encoding="utf-8")
    return team


def _snapshot(root: pathlib.Path) -> dict[pathlib.Path, bytes]:
    return {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _rel(runner_name: str, filename: str) -> str:
    return f"{_RUNNER_CONFIG[runner_name]['test_dir']}/{filename}"


def _passed_names(stdout: str) -> set[str]:
    """Test function names pytest --verbose reported as PASSED."""
    names = set()
    for line in stdout.splitlines():
        if " PASSED" in line and "::" in line:
            names.add(line.split("::", 1)[1].split(" ", 1)[0])
    return names


def _replay_line(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.startswith("Replay this exact run: "):
            return line.removeprefix("Replay this exact run: ")
    raise AssertionError("runner printed no 'Replay this exact run:' line\n" + stdout)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("marker", "source", "selected"),
    [
        pytest.param("quarantine", _MIXED_SOURCE, "test_quarantined_case_in_mixed_file", id="quarantine"),
        pytest.param("slow", _SLOW_SOURCE, _SLOW, id="slow"),
    ],
)
def test_marker_is_registered_so_strict_markers_accepts_it(
    marker: str, source: str, selected: str, tmp_path: pathlib.Path
) -> None:
    shutil.copy2(_PYPROJECT, tmp_path / "pyproject.toml")
    (tmp_path / _MIXED_FILE).write_text(source, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    # Built from an explicit base: a PYTEST_ADDOPTS inherited from the
    # runner that launched this suite would point this inner pytest at the
    # outer session's basetemp.
    env = build_scrubbed_env(home_dir=home, extra_path_dirs=[pathlib.Path(sys.executable).parent])

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:randomly",
            "--strict-markers",
            "--collect-only",
            "-q",
            "-m",
            marker,
            _MIXED_FILE,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env=env,
    )

    assert result.returncode == 0, (
        f"pytest --strict-markers refused the {marker} marker: it must be "
        "registered under [tool.pytest.ini_options] markers in team/pyproject.toml\n" + _describe(result)
    )
    assert f"{_MIXED_FILE}::{selected}" in result.stdout, _describe(result)
    assert result.stdout.count(f"{_MIXED_FILE}::") == 1, _describe(result)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param([], "not quarantine and not slow", id="default"),
        pytest.param(["false", "false"], "not quarantine and not slow", id="neither"),
        pytest.param(["false", "true"], "not quarantine", id="full"),
        pytest.param(["true"], "quarantine", id="quarantined"),
        pytest.param(["true", "false"], "quarantine", id="quarantined-not-full"),
    ],
)
def test_helper_prints_the_marker_expression_for_each_selection(args: list[str], expected: str) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; shift; gated_runner_quarantine_marker_expression "$@"',
            "_",
            str(_TEAM_DIR / "scripts" / "lib" / "gated_runner_lint.sh"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(_TEAM_DIR)},
    )
    assert result.returncode == 0, _describe(result)
    assert result.stdout == expected, _describe(result)


def _quarantine_marks_missing_a_reason(path: pathlib.Path) -> list[str]:
    """Each pytest.mark.quarantine use in *path* without a non-empty
    string-literal reason= keyword, as 'path:line'."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    # ast.walk visits a call's .func attribute node on its own as well; the
    # call already accounts for it, so it must not also count as a bare mark.
    call_funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    problems = []
    for node in ast.walk(tree):
        if id(node) in call_funcs:
            continue
        target = node.func if isinstance(node, ast.Call) else node
        if not (isinstance(target, ast.Attribute) and target.attr == "quarantine"):
            continue
        if not (isinstance(target.value, ast.Attribute) and target.value.attr == "mark"):
            continue
        if not isinstance(node, ast.Call):
            problems.append(f"{path}:{node.lineno} (bare mark, no reason)")
            continue
        reason = next((kw.value for kw in node.keywords if kw.arg == "reason"), None)
        text = None
        if isinstance(reason, ast.Constant) and isinstance(reason.value, str):
            text = reason.value
        elif isinstance(reason, ast.JoinedStr):
            text = "f-string"
        if not text or not text.strip():
            problems.append(f"{path}:{node.lineno}")
    return problems


def test_every_quarantine_mark_in_the_test_tree_names_its_reason() -> None:
    """A quarantined test is excluded from certification, so the mark must
    say why -- which order or timing dependence -- for whoever fixes it."""
    problems = []
    scanned = 0
    for path in sorted((_TEAM_DIR / "tests").rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "mark.quarantine" not in text:
            continue
        scanned += 1
        problems.extend(_quarantine_marks_missing_a_reason(path))

    assert scanned > 0, "no test module carries a quarantine mark; the scan found nothing to check"
    assert not problems, (
        "every @pytest.mark.quarantine needs reason='<the order or timing "
        "dependence>'; missing or empty at:\n  " + "\n  ".join(problems)
    )


# ---------------------------------------------------------------------------
# Runner selection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_default_run_deselects_every_quarantined_test(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--verbose")

    assert result.returncode == 0, _describe(result)
    passed = _passed_names(result.stdout)
    assert passed == {
        _PLAIN,
        "test_named_passes",
    }, f"a default run must run every unmarked test and no quarantined one; ran {sorted(passed)}\n" + _describe(result)
    assert "2 deselected" in result.stdout, _describe(result)
    assert 'Marker selection: -m "not quarantine and not slow"' in result.stdout, _describe(result)


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_quarantined_flag_runs_exactly_the_quarantined_tests(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--quarantined", "--verbose")

    assert result.returncode == 0, _describe(result)
    passed = _passed_names(result.stdout)
    assert passed == set(
        _QUARANTINED
    ), f"--quarantined must run exactly the quarantined tests; ran {sorted(passed)}\n" + _describe(result)
    assert 'Marker selection: -m "quarantine"' in result.stdout, _describe(result)


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_targeted_run_honours_the_default_exclusion(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--files", _rel(runner_name, _MIXED_FILE), "--verbose")

    assert result.returncode == 0, _describe(result)
    assert _passed_names(result.stdout) == {_PLAIN}, _describe(result)
    assert "1 deselected" in result.stdout, _describe(result)


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_targeted_run_with_quarantined_runs_only_the_quarantined_tests_in_the_named_files(
    runner_name: str, tmp_path: pathlib.Path
) -> None:
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--files", _rel(runner_name, _MIXED_FILE), "--quarantined", "--verbose")

    assert result.returncode == 0, _describe(result)
    assert _passed_names(result.stdout) == {"test_quarantined_case_in_mixed_file"}, _describe(result)


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_targeted_run_of_a_fully_quarantined_file_exits_zero(runner_name: str, tmp_path: pathlib.Path) -> None:
    """Every test in the named file is quarantined, so the default exclusion
    leaves nothing to run. pytest reports exit 5; the runner narrates it and
    exits 0, and the targeted exit file records 0."""
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--files", _rel(runner_name, _ALL_QUARANTINED_FILE))

    assert result.returncode == 0, _describe(result)
    assert "1 deselected" in result.stdout, _describe(result)
    assert "passed" not in result.stdout.split("Replay this exact run:")[-1], _describe(result)
    assert _exit_file(sandbox, runner_name).read_text(encoding="utf-8") == "0\n"


def test_unit_certification_run_that_collects_nothing_still_fails(tmp_path: pathlib.Path) -> None:
    """Control for the exit-5 allowance above: it applies to marker-filtered
    runs only. A full default unit run whose test roots hold no test at all
    is still a failure."""
    team = _build_fixture(tmp_path, "run-unit-tests.sh")
    shutil.copy2(_PYPROJECT, team / "pyproject.toml")
    for path in (team / "tests" / "unit").glob("test_*.py"):
        path.unlink()
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, "run-unit-tests.sh")

    assert result.returncode != 0, _describe(result)
    assert "no test matched the marker selection" not in result.stdout, _describe(result)


# ---------------------------------------------------------------------------
# Replay line and --help
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
@pytest.mark.parametrize(
    ("extra", "expected_passed"),
    [
        pytest.param([], {_PLAIN, "test_named_passes"}, id="default"),
        pytest.param(["--quarantined"], set(_QUARANTINED), id="quarantined"),
    ],
)
def test_pasted_replay_line_reproduces_the_marker_selection(
    runner_name: str, extra: list[str], expected_passed: set[str], tmp_path: pathlib.Path
) -> None:
    team = _build_marker_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--verbose", *extra)
    assert result.returncode == 0, _describe(result)
    replay = _replay_line(result.stdout)

    replayed = subprocess.run(
        ["bash", "-c", replay],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": f"{pathlib.Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": str(sandbox.home),
        },
    )

    assert replayed.returncode == 0, f"replay command: {replay}\n" + _describe(replayed)
    assert (
        _passed_names(replayed.stdout) == expected_passed
    ), f"the pasted replay line must select the same tests the runner ran; " f"replay command: {replay}\n" + _describe(
        replayed
    )


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_help_documents_quarantined_flag(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _build_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--help")

    assert result.returncode == 0, _describe(result)
    assert "--quarantined" in result.stdout, _describe(result)
    assert '-m "not quarantine and not slow"' in result.stdout, _describe(result)


def test_integration_help_documents_full_and_count(tmp_path: pathlib.Path) -> None:
    team = _build_fixture(tmp_path, _INTEGRATION)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, _INTEGRATION, "--help")

    assert result.returncode == 0, _describe(result)
    for text in ("--full", "--count", '-m "not quarantine"'):
        assert text in result.stdout, _describe(result)


# ---------------------------------------------------------------------------
# The slow tier: default deselection, --full, --count
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_default_run_deselects_the_slow_tier(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _build_tier_fixture(tmp_path, runner_name)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, runner_name, "--verbose")

    assert result.returncode == 0, _describe(result)
    assert _passed_names(result.stdout) == {_PLAIN, "test_named_passes", _BESIDE_SLOW}, _describe(result)
    assert "3 deselected" in result.stdout, _describe(result)


def test_full_run_includes_the_slow_tier_and_still_excludes_quarantined_tests(tmp_path: pathlib.Path) -> None:
    team = _build_tier_fixture(tmp_path, _INTEGRATION)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, _INTEGRATION, "--full", "--verbose")

    assert result.returncode == 0, _describe(result)
    assert _passed_names(result.stdout) == {_PLAIN, "test_named_passes", _BESIDE_SLOW, _SLOW}, _describe(result)
    assert 'Marker selection: -m "not quarantine" (slow tier included' in result.stdout, _describe(result)


def test_targeted_full_run_runs_the_named_files_slow_tests(tmp_path: pathlib.Path) -> None:
    team = _build_tier_fixture(tmp_path, _INTEGRATION)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, _INTEGRATION, "--files", _rel(_INTEGRATION, _SLOW_FILE), "--full", "--verbose")

    assert result.returncode == 0, _describe(result)
    assert _passed_names(result.stdout) == {_BESIDE_SLOW, _SLOW}, _describe(result)


def test_full_with_quarantined_is_a_dual_channel_usage_error(tmp_path: pathlib.Path) -> None:
    team = _build_tier_fixture(tmp_path, _INTEGRATION)
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, _INTEGRATION, "--full", "--quarantined")

    assert result.returncode == 1, _describe(result)
    assert "error:   run-integration-tests.full-with-quarantined" in result.stderr, _describe(result)
    assert "message: --full cannot be combined with --quarantined" in result.stderr, _describe(result)
    assert "--full" in result.stderr.split("remedy:", 1)[1], _describe(result)
    assert "Replay this exact run:" not in result.stdout, _describe(result)
    assert sandbox.gates_run() == [], _describe(result)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param([], 3, id="default"),
        pytest.param(["--full"], 4, id="full"),
        pytest.param(["--quarantined"], 2, id="quarantined"),
        pytest.param(["--files", _rel(_INTEGRATION, _SLOW_FILE)], 1, id="files"),
        pytest.param(["--files", _rel(_INTEGRATION, _SLOW_FILE), "--full"], 2, id="files-full"),
    ],
)
def test_count_prints_one_number_and_runs_and_writes_nothing(
    args: list[str], expected: int, tmp_path: pathlib.Path
) -> None:
    team = _build_tier_fixture(tmp_path, _INTEGRATION)
    sandbox = _Sandbox(tmp_path)
    seeded = sandbox.temp_dir / "lint" / "findings-integration.json"
    seeded.parent.mkdir(parents=True)
    seeded.write_text('{"seed": 1}\n', encoding="utf-8")
    before = _snapshot(sandbox.temp_dir)

    result = sandbox.run(team, _INTEGRATION, "--count", *args)

    assert result.returncode == 0, _describe(result)
    assert result.stdout == f"{expected}\n", _describe(result)
    assert sandbox.gates_run() == [], "--count must run no gate and no lint\n" + _describe(result)
    assert _snapshot(sandbox.temp_dir) == before, "--count must write and remove nothing\n" + _describe(result)


def test_count_that_cannot_collect_prints_nothing_on_stdout_and_exits_non_zero(tmp_path: pathlib.Path) -> None:
    team = _build_tier_fixture(tmp_path, _INTEGRATION)
    (team / "tests" / "integration" / "test_broken.py").write_text("import not_a_module_anywhere\n", encoding="utf-8")
    sandbox = _Sandbox(tmp_path)

    result = sandbox.run(team, _INTEGRATION, "--count")

    assert result.returncode != 0, _describe(result)
    assert result.stdout == "", _describe(result)
    assert "--count printed no count" in result.stderr, _describe(result)
