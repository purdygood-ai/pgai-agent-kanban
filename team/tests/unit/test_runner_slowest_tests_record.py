"""
test_runner_slowest_tests_record.py
===================================
A certification run of either gated runner records its slowest tests
(team/scripts/lib/gated_runner_durations.py, wired through the lane planner
gated_runner_lanes.py and gated_runner_lanes.sh).

WHAT IS PROMISED
----------------
- Every lane of a certification run (no --files, no --quarantined) carries
  ``--durations=25 --durations-min=1.0`` and a JUnit report; a targeted or
  quarantined run carries neither.
- After the last lane, ``lint/durations-<suite>.json`` beside the findings
  file names the slowest tests (at most 25, each at least 1.0s, slowest
  first) with their seconds, plus ``total_seconds`` and ``test_count``.
- After each lane, ``lint/durations-files-<suite>.json`` beside it lists
  every test file once with its test count and seconds, slowest first, the
  planned lanes (one with no report yet marked missing) and
  ``seconds_total``, which equals the files' sum and the lane reports'
  testcase times. It is bounded: at most 2,000 entries, then ``"cut": N``,
  and under 256 KB. A runner killed during its second lane still leaves
  the first lane's files; a lane that fails tests is summarised like a
  passing one.
- A ``--files`` or ``--quarantined`` run writes neither file.
- Recording is informational: it never changes the run's exit code.

The end-to-end cases run the REAL runner in the throwaway tree
test_runner_targeted_files.py builds (its docstring says why a fixture
tree), with ``[testing] workers = 1`` so the run is one single-process lane.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest

from tests.unit.test_runner_parallel_lanes import _LaneSandbox, _lane_fixture
from tests.unit.test_runner_targeted_files import _RUNNER_CONFIG, _RUNNER_NAMES, _describe

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", _LIB_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


durations = _load("gated_runner_durations")
lanes = _load("gated_runner_lanes")

_DURATION_OPTS = ("--durations=25", "--durations-min=1.0")


# ---------------------------------------------------------------------------
# Planner: which lanes carry the options
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workers", [1, 3])
def test_every_certification_lane_records_durations(workers: int) -> None:
    plan = lanes.plan_lanes(
        ["-m", "not quarantine", "tests"],
        suite="unit",
        workers=workers,
        xdist_available=True,
        durations_dir="/scratch/durations",
    )
    assert plan.durations_dir == "/scratch/durations"
    for lane in plan.lanes:
        for opt in _DURATION_OPTS:
            assert opt in lane.argv, (lane.name, lane.argv)
        assert f"--junitxml=/scratch/durations/unit-{lane.name}.xml" in lane.argv, lane.argv


@pytest.mark.parametrize("shape", ["targeted", "quarantined"])
def test_targeted_and_quarantined_runs_record_nothing(shape: str) -> None:
    plan = lanes.plan_lanes(
        ["tests/unit/test_a.py"],
        suite="unit",
        workers=3,
        xdist_available=True,
        targeted=shape == "targeted",
        quarantined=shape == "quarantined",
        durations_dir="/scratch/durations",
    )
    assert plan.durations_dir is None
    assert "durations-dir" not in lanes.encode_plan(plan)
    for lane in plan.lanes:
        assert not any(arg.startswith(("--durations", "--junitxml")) for arg in lane.argv), lane.argv


def test_no_durations_dir_leaves_the_argv_unchanged() -> None:
    plan = lanes.plan_lanes(["-m", "not quarantine", "tests"], suite="unit", workers=1)
    assert plan.lanes[0].argv == ["-m", "not quarantine", "tests"]


# ---------------------------------------------------------------------------
# Merging lane reports
# ---------------------------------------------------------------------------


def _junit(path: pathlib.Path, suite_time: float, cases: list[tuple[str, str, float]], *, failing: str = "") -> None:
    """A JUnit report of *cases*; the case named *failing* carries a failure."""
    body = "".join(
        f'<testcase classname="{cls}" name="{name}" time="{secs}">'
        + ("<failure message='boom' />" if name == failing else "")
        + "</testcase>"
        for cls, name, secs in cases
    )
    path.write_text(
        f'<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="{len(cases)}" '
        f'time="{suite_time}">{body}</testsuite></testsuites>',
        encoding="utf-8",
    )


def test_lane_reports_merge_slowest_first_above_the_threshold(tmp_path: pathlib.Path) -> None:
    parallel = tmp_path / "unit-parallel.xml"
    serial = tmp_path / "unit-serial.xml"
    _junit(parallel, 10.5, [("tests.unit.test_a", "test_fast", 0.2), ("tests.unit.test_a", "test_slow", 2.5)])
    _junit(serial, 4.25, [("tests.unit.test_b.TestX", "test_mid[1]", 1.25), ("tests.unit.test_b", "test_edge", 1.0)])
    broken = tmp_path / "unit-broken.xml"
    broken.write_text("<not-xml", encoding="utf-8")

    summary = durations.summarize([parallel, serial, broken, tmp_path / "absent.xml"], "unit")

    assert summary == {
        "suite": "unit",
        "limit": 25,
        "min_seconds": 1.0,
        "tests": [
            {"test": "tests.unit.test_a::test_slow", "seconds": 2.5},
            {"test": "tests.unit.test_b.TestX::test_mid[1]", "seconds": 1.25},
            {"test": "tests.unit.test_b::test_edge", "seconds": 1.0},
        ],
        "total_seconds": 14.75,
        "test_count": 4,
    }


def test_the_list_is_capped_at_the_limit(tmp_path: pathlib.Path) -> None:
    report = tmp_path / "unit-single.xml"
    _junit(report, 100.0, [("tests.unit.test_many", f"test_{n:02d}", 1.0 + n / 100) for n in range(40)])
    summary = durations.summarize([report], "unit")
    assert len(summary["tests"]) == 25
    assert summary["tests"][0] == {"test": "tests.unit.test_many::test_39", "seconds": 1.39}
    assert summary["test_count"] == 40


def test_no_readable_report_writes_nothing(tmp_path: pathlib.Path) -> None:
    out = tmp_path / "lint" / "durations-unit.json"
    line = durations.record("unit", out, [tmp_path / "absent.xml"])
    assert not out.exists()
    assert "no durations file" in line


# ---------------------------------------------------------------------------
# The per-test-file summary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("classname", "name", "expected"),
    [
        ("tests.unit.test_a", "test_x", "tests/unit/test_a.py"),
        ("tests.unit.test_b.TestK", "test_y[a.b]", "tests/unit/test_b.py"),
        ("tests.integration.test_c.TestOuter.TestInner", "test_z", "tests/integration/test_c.py"),
        ("pgai_agent_kanban.api.tests.test_d", "test_w", "pgai_agent_kanban/api/tests/test_d.py"),
        ("", "tests.unit.test_collection_error", "tests/unit/test_collection_error.py"),
    ],
)
def test_a_test_file_is_read_from_its_classname(classname: str, name: str, expected: str) -> None:
    case = durations.ET.fromstring(f'<testcase classname="{classname}" name="{name}" time="0.1" />')
    assert durations._test_file(case) == expected


def test_lane_reports_merge_into_one_entry_per_file_slowest_first(tmp_path: pathlib.Path) -> None:
    parallel_cases = [
        ("tests.unit.test_a", "test_one", 0.25),
        ("tests.unit.test_b.TestK", "test_two[1]", 2.5),
        ("tests.unit.test_a", "test_three", 0.5),
    ]
    serial_cases = [("tests.unit.test_b", "test_four", 1.0), ("tests.unit.test_c", "test_five", 0.125)]
    _junit(tmp_path / "unit-parallel.xml", 9.5, parallel_cases, failing="test_three")
    _junit(tmp_path / "unit-serial.xml", 4.25, serial_cases)
    (tmp_path / "unit-broken.xml").write_text("<not-xml", encoding="utf-8")
    lanes_in_order = [
        ("parallel", tmp_path / "unit-parallel.xml"),
        ("serial", tmp_path / "unit-serial.xml"),
        ("broken", tmp_path / "unit-broken.xml"),
        ("absent", tmp_path / "unit-absent.xml"),
    ]

    summary = durations.summarize_files(lanes_in_order, "unit")

    assert summary == {
        "suite": "unit",
        "lanes": [
            {"name": "parallel", "seconds": 9.5, "missing": False},
            {"name": "serial", "seconds": 4.25, "missing": False},
            {"name": "broken", "seconds": None, "missing": True},
            {"name": "absent", "seconds": None, "missing": True},
        ],
        "files": [
            {"file": "tests/unit/test_b.py", "tests": 2, "seconds": 3.5},
            {"file": "tests/unit/test_a.py", "tests": 2, "seconds": 0.75},
            {"file": "tests/unit/test_c.py", "tests": 1, "seconds": 0.125},
        ],
        "seconds_total": 4.375,
    }
    all_cases = parallel_cases + serial_cases
    assert summary["seconds_total"] == pytest.approx(sum(entry["seconds"] for entry in summary["files"]))
    assert summary["seconds_total"] == pytest.approx(sum(secs for _, _, secs in all_cases))
    assert sum(entry["tests"] for entry in summary["files"]) == len(all_cases)


def _many_files(path: pathlib.Path, count: int, prefix: str = "tests.unit.test_") -> list[tuple[str, str, float]]:
    cases = [(f"{prefix}{n:05d}", "test_it", round(0.001 * (n + 1), 3)) for n in range(count)]
    _junit(path, 99.0, cases)
    return cases


def test_the_per_file_list_is_capped_with_a_final_cut(tmp_path: pathlib.Path) -> None:
    cases = _many_files(tmp_path / "unit-single.xml", durations.FILES_LIMIT + 50)
    out = tmp_path / "lint" / "durations-files-unit.json"

    line = durations.record_files("unit", out, tmp_path, ["single"])

    text = out.read_text(encoding="utf-8")
    summary = json.loads(text)
    assert len(summary["files"]) == durations.FILES_LIMIT
    assert list(summary)[-1] == "cut" and summary["cut"] == 50
    assert summary["files"][0] == {"file": f"tests/unit/test_{len(cases) - 1:05d}.py", "tests": 1, "seconds": 2.05}
    assert summary["seconds_total"] == pytest.approx(sum(secs for _, _, secs in cases))
    assert len(text.encode("utf-8")) < durations.FILES_MAX_BYTES
    assert "50 more left out" in line


def test_long_file_names_are_cut_at_the_size_bound(tmp_path: pathlib.Path) -> None:
    long_prefix = "tests.unit." + "deeply_nested_package." * 12 + "test_"
    _many_files(tmp_path / "unit-single.xml", durations.FILES_LIMIT, long_prefix)
    out = tmp_path / "lint" / "durations-files-unit.json"

    durations.record_files("unit", out, tmp_path, ["single"])

    text = out.read_text(encoding="utf-8")
    summary = json.loads(text)
    assert len(text.encode("utf-8")) < durations.FILES_MAX_BYTES
    assert summary["cut"] > 0
    assert len(summary["files"]) + summary["cut"] == durations.FILES_LIMIT


def test_no_report_yet_still_writes_a_summary_naming_every_lane_missing(tmp_path: pathlib.Path) -> None:
    out = tmp_path / "lint" / "durations-files-unit.json"

    exit_code = durations.main(
        ["files", "--suite", "unit", "--out", str(out), "--reports-dir", str(tmp_path), "parallel", "serial"]
    )

    assert exit_code == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "suite": "unit",
        "lanes": [
            {"name": "parallel", "seconds": None, "missing": True},
            {"name": "serial", "seconds": None, "missing": True},
        ],
        "files": [],
        "seconds_total": 0.0,
    }


def test_the_planner_and_the_summary_name_lane_reports_alike() -> None:
    plan = lanes.plan_lanes(
        ["-m", "not quarantine", "tests"], suite="unit", workers=3, xdist_available=True, durations_dir="/d"
    )
    for lane in plan.lanes:
        assert f"--junitxml={durations.lane_report_path('/d', 'unit', lane.name)}" in lane.argv, lane.argv


# ---------------------------------------------------------------------------
# End to end through the real runners
# ---------------------------------------------------------------------------

_SLOW_TEST = (
    "import time\n\n"
    "def test_sleeps_past_the_threshold():\n    time.sleep(1.2)\n\n"
    "def test_quick():\n    assert True\n"
)


def _per_file_summary(sandbox: _LaneSandbox, suite: str, result: object = None) -> dict:
    path = sandbox.temp_dir / "lint" / f"durations-files-{suite}.json"
    assert path.is_file(), _describe(result) if result is not None else path
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_certification_run_writes_the_slowest_tests_beside_the_findings_file(
    runner_name: str, tmp_path: pathlib.Path
) -> None:
    team = _lane_fixture(tmp_path, runner_name, _SLOW_TEST)
    sandbox = _LaneSandbox(tmp_path, "workers = 1\n")
    suite = _RUNNER_CONFIG[runner_name]["suite"]

    result = sandbox.run(team, runner_name)

    assert result.returncode == 0, _describe(result)
    record_path = sandbox.temp_dir / "lint" / f"durations-{suite}.json"
    assert record_path.parent == (sandbox.temp_dir / "lint" / f"findings-{suite}.json").parent
    assert record_path.is_file(), _describe(result)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    names = [entry["test"] for entry in record["tests"]]
    assert len(names) == 1 and names[0].endswith("::test_sleeps_past_the_threshold"), record
    assert record["tests"][0]["seconds"] >= 1.2, record
    assert record["total_seconds"] >= 1.2, record
    assert record["test_count"] == 3, record  # the slow file's two tests plus the builder's test_named.py
    assert "--durations=25 --durations-min=1.0" in result.stdout, _describe(result)
    assert not list((sandbox.temp_dir / "durations").glob("*")), "the lane reports were left behind"

    per_file = _per_file_summary(sandbox, suite, result)
    test_dir = _RUNNER_CONFIG[runner_name]["test_dir"]
    assert [lane["name"] for lane in per_file["lanes"]] == ["single"], per_file
    assert per_file["lanes"][0]["missing"] is False and per_file["lanes"][0]["seconds"] >= 1.2, per_file
    files = [entry["file"] for entry in per_file["files"]]
    assert sorted(files) == [f"{test_dir}/test_lane_mix.py", f"{test_dir}/test_named.py"], per_file
    assert files[0] == f"{test_dir}/test_lane_mix.py", per_file  # the slow file first
    seconds = [entry["seconds"] for entry in per_file["files"]]
    assert seconds == sorted(seconds, reverse=True), per_file
    assert per_file["files"][0]["tests"] == 2, per_file
    assert sum(entry["tests"] for entry in per_file["files"]) == record["test_count"], per_file
    assert per_file["seconds_total"] == pytest.approx(sum(seconds), abs=0.01), per_file
    assert "cut" not in per_file, per_file


@pytest.mark.parametrize("shape", ["targeted", "quarantined"])
@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_targeted_and_quarantined_runs_write_no_durations_file(
    runner_name: str, shape: str, tmp_path: pathlib.Path
) -> None:
    team = _lane_fixture(tmp_path, runner_name, _SLOW_TEST)
    sandbox = _LaneSandbox(tmp_path, "workers = 1\n")
    suite = _RUNNER_CONFIG[runner_name]["suite"]
    target = f"{_RUNNER_CONFIG[runner_name]['test_dir']}/test_named.py"
    args = ("--files", target) if shape == "targeted" else ("--quarantined",)

    result = sandbox.run(team, runner_name, *args)

    assert result.returncode == 0, _describe(result)
    assert not (sandbox.temp_dir / "lint" / f"durations-{suite}.json").exists(), _describe(result)
    assert not (sandbox.temp_dir / "lint" / f"durations-files-{suite}.json").exists(), _describe(result)
    assert "--durations" not in result.stdout, _describe(result)


def test_a_failing_run_keeps_its_exit_code_and_still_records(tmp_path: pathlib.Path) -> None:
    team = _lane_fixture(
        tmp_path,
        "run-unit-tests.sh",
        _SLOW_TEST + "\ndef test_fails():\n    assert False, 'fixture failure'\n",
    )
    sandbox = _LaneSandbox(tmp_path, "workers = 1\n")

    result = sandbox.run(team, "run-unit-tests.sh")

    assert result.returncode == 1, _describe(result)
    assert (sandbox.temp_dir / "lint" / "durations-unit.json").is_file(), _describe(result)


_TWO_LANE_FAILING_MIX = (
    "import pytest\n\n"
    "def test_parallel_one_passes():\n    assert True\n\n"
    "def test_parallel_two_fails():\n    assert False, 'parallel fixture failure'\n\n"
    "@pytest.mark.serial\n"
    "def test_serial_fails():\n    assert False, 'serial fixture failure'\n"
)


@pytest.mark.serial
def test_a_two_lane_run_that_fails_tests_is_summarised_like_a_passing_one(tmp_path: pathlib.Path) -> None:
    """Starts two pytest-xdist workers of its own, hence the serial mark."""
    team = _lane_fixture(tmp_path, "run-unit-tests.sh", _TWO_LANE_FAILING_MIX)
    sandbox = _LaneSandbox(tmp_path, "workers = 2\n")

    result = sandbox.run(team, "run-unit-tests.sh")

    assert result.returncode == 1, _describe(result)
    assert "Lane exit codes: 1 1 (in lane order) -> combined exit code 1" in result.stdout, _describe(result)
    per_file = _per_file_summary(sandbox, "unit", result)
    assert [(lane["name"], lane["missing"]) for lane in per_file["lanes"]] == [
        ("parallel", False),
        ("serial", False),
    ], per_file
    tests = {entry["file"]: entry["tests"] for entry in per_file["files"]}
    assert tests == {"tests/unit/test_lane_mix.py": 3, "tests/unit/test_named.py": 1}, per_file
    record = json.loads((sandbox.temp_dir / "lint" / "durations-unit.json").read_text(encoding="utf-8"))
    assert record["test_count"] == 4, record
    assert result.stdout.count("per-file summary written to") == 2, _describe(result)


_KILLED_IN_SECOND_LANE_MIX = (
    "import os, pathlib, time\n"
    "import pytest\n\n"
    "def test_parallel_lane_passes():\n    assert True\n\n"
    "@pytest.mark.serial\n"
    "def test_serial_lane_waits_to_be_killed():\n"
    "    go = pathlib.Path(os.environ['DURATIONS_KILL_GO_FILE'])\n"
    "    staging = go.with_suffix('.tmp')\n"
    "    staging.write_text(str(os.getpid()))\n"
    "    staging.rename(go)\n"
    "    deadline = time.monotonic() + 60\n"
    "    while time.monotonic() < deadline:\n"
    "        time.sleep(0.2)\n"
)


def _process_gone(pid: int) -> bool:
    """True once *pid* has exited (absent, or a zombie awaiting its reaper)."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    return stat.rpartition(")")[2].split()[0] == "Z"


@pytest.mark.serial
def test_a_runner_killed_in_its_second_lane_leaves_the_first_lanes_files(tmp_path: pathlib.Path) -> None:
    """SIGKILL the runner and its pytest (one process group) while the
    serial lane's only test waits: the summary written after the parallel
    lane survives and names the serial lane as missing. Starts two
    pytest-xdist workers of its own, hence the serial mark."""
    runner_name = "run-unit-tests.sh"
    team = _lane_fixture(tmp_path, runner_name, _KILLED_IN_SECOND_LANE_MIX)
    sandbox = _LaneSandbox(tmp_path, "workers = 2\n")
    go = tmp_path / "serial-lane-started"
    log_path = tmp_path / "runner.log"

    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            ["bash", str(team / "scripts" / runner_name)],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=sandbox.env(DURATIONS_KILL_GO_FILE=str(go)),
            cwd=str(team.parent),
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 150
            while not go.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.2)
            assert go.exists(), f"the serial lane never started\n{log_path.read_text(encoding='utf-8')}"
            pytest_pid = int(go.read_text(encoding="utf-8"))
            os.killpg(proc.pid, signal.SIGKILL)
            assert proc.wait(timeout=30) == -signal.SIGKILL
            deadline = time.monotonic() + 30
            while not _process_gone(pytest_pid) and time.monotonic() < deadline:
                time.sleep(0.2)
            assert _process_gone(pytest_pid), "the serial lane's pytest outlived the SIGKILL"
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)

    output = log_path.read_text(encoding="utf-8")
    assert "Lane 2 of 2: serial" in output, output
    per_file = _per_file_summary(sandbox, "unit")
    assert [(lane["name"], lane["missing"]) for lane in per_file["lanes"]] == [
        ("parallel", False),
        ("serial", True),
    ], per_file
    tests = {entry["file"]: entry["tests"] for entry in per_file["files"]}
    assert tests == {"tests/unit/test_lane_mix.py": 1, "tests/unit/test_named.py": 1}, per_file
    assert not (sandbox.temp_dir / "lint" / "durations-unit.json").exists(), "the end-of-run record ran"
