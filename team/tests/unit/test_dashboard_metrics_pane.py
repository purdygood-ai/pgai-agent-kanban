"""
test_dashboard_metrics_pane.py
==============================
The dashboard Metrics pane renderer,
``pgai_agent_kanban.lib.metrics.metrics_pane.metrics_pane_lines``, and the
``metrics_pane`` verb ``scripts/dashboard/metrics.sh`` reaches it through.

Covered behaviour:

  * a fixture projects JSON -- one project with a day roll-up and an RC
    roll-up, one with an active RC but no roll-up, one with neither --
    renders exact lines with colour off, and the same text wrapped in the
    given escapes with colour on;
  * an empty project list, and text that is not JSON, render "(no projects
    registered)" in every section; projects with no active RC render "(no
    RC active in any project)";
  * the Today block reads a descriptor's inline ``day`` record ahead of its
    ``day_file`` when the record counts a task, and the ``day_file`` (else
    no activity) when it counts none; it counts the RCs shipped that day
    apart from the RCs the day's tasks touched, and shows the day's summed
    task wall time, ``(unknown)`` only when no task carried a duration;
  * the Reliability section follows Current RC, ahead of the footer; a
    descriptor without a reliability file shows its placeholder (the
    streak lines themselves are covered by test_reliability_view.py);
  * the formatting helpers: compact token counts, wall time rounded up,
    elapsed time from ``opened_at`` (future, unparseable, offset-less), and
    the blocked figure's real 0;
  * the verb prints the lines the function yields, and refuses a wrong
    argument count with exit 2;
  * metrics.sh, run as bash on a throwaway kanban root, prints the module's
    lines; with a task's tokens.json on today's UTC day and no metrics/day/
    folder its Today block shows that task, labelled with the UTC day even
    when the local date differs, and the run creates no file under the root;
  * on the old, dispatch and mixed task boards of
    tests/fixtures/metrics_cases.py, metrics.sh prints one pane, whose Today
    and Current RC blocks carry the tasks' summed top-level tokens.

Every tree is built under pytest's tmp_path. Subprocesses run with an
environment built from an explicit set and a throwaway HOME.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
from datetime import datetime, UTC

import pytest

from pgai_agent_kanban.lib.metrics.metrics_pane import (
    cache_hit_pct,
    fmt_blocked,
    fmt_elapsed_since,
    fmt_tokens,
    fmt_wall_time,
    metrics_pane_lines,
)
from tests.fixtures import metrics_cases
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PP_RUN_OPS = _TEAM_DIR / "scripts" / "lib" / "pp_run_ops.sh"
_METRICS_SH = _TEAM_DIR / "scripts" / "dashboard" / "metrics.sh"
_MODULE = "pgai_agent_kanban.lib.metrics"

RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
CYAN, GREEN, YELLOW = "\033[0;36m", "\033[0;32m", "\033[0;33m"
_ESCAPES = (RESET, BOLD, DIM, CYAN, GREEN, YELLOW)

_TODAY = "2026-10-18"
_NOW = datetime(2026, 10, 18, 3, 39, 30, tzinfo=UTC)
_UPDATED = _NOW.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


@pytest.fixture
def projects_json(tmp_path: pathlib.Path) -> str:
    """Descriptors for three projects: alpha (day and RC roll-ups), beta
    (an active RC with no roll-up yet) and gamma (no RC)."""
    day_file = tmp_path / "alpha-day.json"
    day_file.write_text(
        json.dumps(
            {
                "tokens": {
                    "total": {"input": 1_200_000, "output": 340_000, "cache_read": 45_000_000, "cache_write": 900_000}
                },
                "rcs_included": ["v1.2.0", "v1.2.1"],
                "rcs_shipped": ["v1.2.0"],
                "wall": {"seconds": 187.3 * 60, "task_count": 9},
                "tasks": {"total": 12345},
            }
        ),
        encoding="utf-8",
    )
    rc_file = tmp_path / "alpha-rc.json"
    rc_file.write_text(
        json.dumps(
            {
                "rc": "v1.3.0",
                "wall_time_minutes": 42,
                "blocked_minutes": 1534,
                "tasks": {"total": 7},
                "tokens": {"total": {"input": 800, "output": 50, "cache_read": 0, "cache_write": 0}},
            }
        ),
        encoding="utf-8",
    )
    return json.dumps(
        [
            {
                "name": "alpha",
                "day_file": str(day_file),
                "rc": "v1.3.0",
                "rc_file": str(rc_file),
                "opened_at": "2026-01-01T00:00:00Z",
            },
            {"name": "beta", "day_file": "", "rc": "v0.4.0", "rc_file": "", "opened_at": "2026-10-18T00:00:00+00:00"},
            {"name": "gamma", "day_file": str(tmp_path / "absent.json"), "rc": "", "rc_file": "", "opened_at": ""},
        ]
    )


_EXPECTED_PLAIN = [
    "=== Today (2026-10-18) ===",
    "",
    "  alpha",
    "    RCs shipped:  1",
    "    RCs touched:  2",
    "    Wall time:    3h 08m",
    "    Tokens:       47.4M  (cache hit: 95%)",
    "    Tasks:        12,345",
    "",
    "  beta",
    "    (no activity yet today)",
    "",
    "  gamma",
    "    (no activity yet today)",
    "",
    "=== Current RC ===",
    "",
    "  alpha v1.3.0",
    "    Tasks:    7 done",
    "    Elapsed:  42m",
    "    Blocked:  1,534",
    "    Tokens:   850 (so far)",
    "",
    "  beta v0.4.0",
    "    Tasks:    (no data yet)",
    "    Elapsed:  3h 39m",
    "    Blocked:  0",
    "    Tokens:   (no data yet)",
    "",
    "=== Reliability ===",
    "",
    "  alpha",
    "    (no reliability data yet)",
    "",
    "  beta",
    "    (no reliability data yet)",
    "",
    "  gamma",
    "    (no reliability data yet)",
    "",
    f"Updated: {_UPDATED}",
    "History CSV: projects/*/metrics/history.csv",
]


def test_fixture_projects_render_exact_lines_with_colour_off(projects_json: str) -> None:
    assert list(metrics_pane_lines(False, _TODAY, projects_json, now=_NOW)) == _EXPECTED_PLAIN


def test_fixture_projects_render_in_the_given_escapes_with_colour_on(projects_json: str) -> None:
    lines = list(metrics_pane_lines(True, _TODAY, projects_json, *_ESCAPES, now=_NOW))
    assert len(lines) == len(_EXPECTED_PLAIN)
    assert lines[0] == f"{CYAN}{BOLD}=== Today (2026-10-18) ==={RESET}"
    assert lines[2] == f"  {BOLD}alpha{RESET}"
    assert lines[10] == f"    {DIM}(no activity yet today){RESET}"
    assert lines[15] == f"{CYAN}{BOLD}=== Current RC ==={RESET}"
    assert lines[17] == f"  {BOLD}alpha v1.3.0{RESET}"
    assert lines[-2:] == [
        f"{DIM}Updated: {_UPDATED}{RESET}",
        f"{DIM}History CSV: projects/*/metrics/history.csv{RESET}",
    ]
    # Every figure line is unstyled: the same text as with colour off.
    assert lines[3:9] == _EXPECTED_PLAIN[3:9]
    assert lines[18:23] == _EXPECTED_PLAIN[18:23]
    # Green and yellow are accepted but draw nothing.
    assert not any(GREEN in line or YELLOW in line for line in lines)


@pytest.mark.parametrize("projects_text", ["[]", "not json", ""])
def test_empty_or_unreadable_project_list_shows_no_projects_registered(projects_text: str) -> None:
    lines = list(metrics_pane_lines(True, _TODAY, projects_text, *_ESCAPES, now=_NOW))
    assert lines == [
        f"{CYAN}{BOLD}=== Today (2026-10-18) ==={RESET}",
        "",
        f"  {DIM}(no projects registered){RESET}",
        f"{CYAN}{BOLD}=== Current RC ==={RESET}",
        "",
        f"  {DIM}(no projects registered){RESET}",
        f"{CYAN}{BOLD}=== Reliability ==={RESET}",
        "",
        f"  {DIM}(no projects registered){RESET}",
        f"{DIM}Updated: {_UPDATED}{RESET}",
        f"{DIM}History CSV: projects/*/metrics/history.csv{RESET}",
    ]


def test_projects_without_an_active_rc_say_so() -> None:
    projects = json.dumps([{"name": "solo", "day_file": "", "rc": "", "rc_file": "", "opened_at": ""}])
    lines = list(metrics_pane_lines(False, _TODAY, projects, now=_NOW))
    start = lines.index("=== Current RC ===")
    assert lines[start : start + 3] == [
        "=== Current RC ===",
        "",
        "  (no RC active in any project)",
    ]
    assert lines[start + 3] == "=== Reliability ==="
    assert lines[-2:] == [
        f"Updated: {_UPDATED}",
        "History CSV: projects/*/metrics/history.csv",
    ]


def test_rc_rollup_without_wall_time_reads_elapsed_from_opened_at(tmp_path: pathlib.Path) -> None:
    rc_file = tmp_path / "rc.json"
    rc_file.write_text(json.dumps({"tasks": {"total": 2}, "tokens": {"total": {"input": 834_000}}}), encoding="utf-8")
    projects = json.dumps([{"name": "p", "rc": "v1.0.0", "rc_file": str(rc_file), "opened_at": "2026-10-18T03:00:00Z"}])
    lines = list(metrics_pane_lines(False, _TODAY, projects, now=_NOW))
    start = lines.index("  p v1.0.0")
    assert lines[start + 1 : start + 5] == [
        "    Tasks:    2 done",
        "    Elapsed:  39m",
        "    Blocked:  0",
        "    Tokens:   834K (so far)",
    ]


def _today_block(lines: list[str]) -> list[str]:
    return lines[: lines.index("=== Current RC ===")]


def test_today_block_reads_the_inline_day_record_ahead_of_the_day_file(projects_json: str) -> None:
    record = {
        "rcs_included": ["v3.0.0"],
        "rcs_shipped": [],
        "tasks": {"total": 3, "by_agent": {"coder": 3}},
        "tokens": {"total": {"input": 2_000, "output": 500, "cache_read": 0, "cache_write": 0}},
        "wall": {"seconds": 3_000, "task_count": 2},
    }
    projects = json.loads(projects_json)
    projects[0]["day"] = record  # alpha also has a day_file; the record wins
    projects[1]["day"] = record

    lines = _today_block(list(metrics_pane_lines(False, _TODAY, json.dumps(projects), now=_NOW)))

    figures = ["    RCs shipped:  0", "    RCs touched:  1", "    Wall time:    50m"]
    figures += ["    Tokens:       2K  (cache hit: 0%)", "    Tasks:        3"]
    assert lines == ["=== Today (2026-10-18) ===", "", "  alpha", *figures, "", "  beta", *figures, ""] + [
        "  gamma",
        "    (no activity yet today)",
        "",
    ]


@pytest.mark.parametrize(
    "record",
    [
        {"rcs_included": [], "tasks": {"total": 0, "by_agent": {}}, "tokens": {"total": {"input": 0}}},
        {"rcs_included": []},
    ],
    ids=["no-task", "no-task-count"],
)
def test_an_inline_day_record_that_counts_no_task_falls_back_to_the_day_file(projects_json: str, record: dict) -> None:
    projects = json.loads(projects_json)
    projects[0]["day"] = record  # alpha's day_file holds figures
    projects[1]["day"] = record  # beta has no day_file

    lines = _today_block(list(metrics_pane_lines(False, _TODAY, json.dumps(projects), now=_NOW)))

    assert lines == _EXPECTED_PLAIN[: len(lines)]
    assert lines[9:12] == ["  beta", "    (no activity yet today)", ""]


@pytest.mark.parametrize(
    "extra, shipped, wall",
    [
        ({"rcs_shipped": ["v3.0.0"], "wall": {"seconds": 90, "task_count": 1}}, "1", "2m"),
        ({"rcs_shipped": [], "wall": {"seconds": 0, "task_count": 0}}, "0", "(unknown)"),
        ({"wall": {"seconds": "90", "task_count": 1}}, "(unknown)", "(unknown)"),
        ({}, "(unknown)", "(unknown)"),
    ],
    ids=["shipped-with-durations", "none-shipped-no-duration", "non-numeric-wall", "record-without-either"],
)
def test_today_block_counts_shipped_rcs_and_sums_task_wall_time(extra: dict, shipped: str, wall: str) -> None:
    record = {"rcs_included": ["v3.0.0"], "tasks": {"total": 1}, "tokens": {"total": {"input": 10}}, **extra}
    projects = json.dumps([{"name": "p", "day": record}])

    lines = _today_block(list(metrics_pane_lines(False, _TODAY, projects, now=_NOW)))

    assert lines[3:6] == [f"    RCs shipped:  {shipped}", "    RCs touched:  1", f"    Wall time:    {wall}"]


@pytest.mark.parametrize(
    "n, text", [(0, "0"), (999, "999"), (1_000, "1K"), (834_499, "834K"), (1_000_000, "1.0M"), (47_440_000, "47.4M")]
)
def test_fmt_tokens_is_compact(n: int, text: str) -> None:
    assert fmt_tokens(n) == text


@pytest.mark.parametrize(
    "minutes, text", [(None, "(unknown)"), (0, "0m"), (59.1, "1h 00m"), (59, "59m"), (125, "2h 05m")]
)
def test_fmt_wall_time_rounds_up(minutes, text: str) -> None:
    assert fmt_wall_time(minutes) == text


@pytest.mark.parametrize(
    "opened_at, text",
    [
        (None, "(unknown)"),
        ("", "(unknown)"),
        ("yesterday", "(unknown)"),
        ("2026-10-19T00:00:00Z", "0m"),  # in the future
        ("2026-10-18T02:00:00", "1h 39m"),  # no offset: read as UTC
        ("2026-10-18T05:00:00+02:00", "39m"),  # an explicit offset
    ],
)
def test_fmt_elapsed_since(opened_at, text: str) -> None:
    assert fmt_elapsed_since(opened_at, _NOW) == text


def test_fmt_blocked_is_a_real_zero_when_absent() -> None:
    assert (fmt_blocked(None), fmt_blocked(0), fmt_blocked(15), fmt_blocked(1534)) == ("0", "0", "15", "1,534")


# ---------------------------------------------------------------------------
# The verb and the pane
# ---------------------------------------------------------------------------


def _pp_run_ops(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_path_dirs=[pathlib.Path(sys.executable).parent])
    return subprocess.run(
        ["bash", str(_PP_RUN_OPS), _MODULE, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def _without_clock(lines: list[str]) -> list[str]:
    """Drop the lines that read the wall clock (the footer and an elapsed
    time measured from opened_at), which may tick between two renders."""
    return [line for line in lines if "Updated:" not in line and "Elapsed:" not in line]


def test_verb_prints_the_lines_the_function_yields(tmp_path: pathlib.Path, projects_json: str) -> None:
    result = _pp_run_ops(tmp_path, "metrics_pane", "true", _TODAY, projects_json, *_ESCAPES)
    assert result.returncode == 0, _diagnostic(result)
    expected = list(metrics_pane_lines(True, _TODAY, projects_json, *_ESCAPES))
    assert _without_clock(result.stdout.splitlines()) == _without_clock(expected), _diagnostic(result)
    assert result.stdout.endswith("History CSV: projects/*/metrics/history.csv\033[0m\n")


def test_verb_refuses_a_wrong_argument_count(tmp_path: pathlib.Path) -> None:
    result = _pp_run_ops(tmp_path, "metrics_pane", "false", _TODAY, "[]")
    assert (result.returncode, result.stdout) == (2, ""), _diagnostic(result)
    assert "metrics_pane: expected" in result.stderr


def test_metrics_pane_script_prints_the_module_lines(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "root"
    (root / "tmp").mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:demo]\npriority = 1\n", encoding="utf-8")
    proj = root / "projects" / "demo"
    (proj / "metrics" / "rc").mkdir(parents=True)
    (proj / "release-state.md").write_text(
        "## Active RC\nv2.0.0\n## RC Opened At\n2026-01-01T00:00:00Z\n## RC Opened By Task\nnone\n", encoding="utf-8"
    )
    rc_file = proj / "metrics" / "rc" / "v2.0.0.json"
    rc_file.write_text(
        json.dumps(
            {
                "wall_time_minutes": 61,
                "blocked_minutes": 3,
                "tasks": {"total": 4},
                "tokens": {"total": {"input": 2_500}},
            }
        ),
        encoding="utf-8",
    )
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "NO_COLOR": "1",
        },
    )
    result = subprocess.run(
        ["bash", str(_METRICS_SH), "--kanban-root", str(root)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, _diagnostic(result)
    today = result.stdout.splitlines()[0].removeprefix("=== Today (").removesuffix(") ===")
    descriptors = json.dumps(
        [{"name": "demo", "day_file": "", "rc": "v2.0.0", "rc_file": str(rc_file), "opened_at": "2026-01-01T00:00:00Z"}]
    )
    expected = list(metrics_pane_lines(False, today, descriptors))
    assert _without_clock(result.stdout.splitlines()) == _without_clock(expected), _diagnostic(result)
    assert "    Elapsed:  1h 01m" in result.stdout.splitlines()


def test_metrics_pane_script_shows_todays_tasks_for_the_utc_day_without_writing(tmp_path: pathlib.Path) -> None:
    """A task whose tokens.json is on today's UTC day shows in Today with no metrics/day/ folder.

    The process time zone is UTC+14 and the render time 23:30 UTC, so the
    local date is already the next day; the block uses and names the UTC
    day. The task's RC has not shipped, so it is touched but not shipped;
    its elapsed_seconds is the day's wall time. A project with no task that
    day still shows no activity, the other blocks render as the module
    renders them, and nothing is written under the kanban root. Once the
    RC's release-state record reads shipped that day, it counts as shipped.
    """
    root = tmp_path / "root"
    (root / "tmp").mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:busy]\npriority = 1\n\n[project:idle]\npriority = 2\n", "utf-8")
    busy = root / "projects" / "busy"
    task = busy / "tasks" / "CODER-20261018-001-thing"
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text("# Task\n\n## Release Version\nv2.0.0\n\n## Role\nCODER\n", encoding="utf-8")
    tokens = {"model": "claude-sonnet-4-6", "input_tokens": 4_000, "output_tokens": 1_000, "invocations": 1}
    tokens["timestamp"] = "2026-10-18T23:10:00Z"
    tokens["elapsed_seconds"] = 600
    (task / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
    later = busy / "tasks" / "CODER-20261019-002-next-utc-day"
    (later / "artifacts").mkdir(parents=True)
    (later / "artifacts" / "tokens.json").write_text(
        json.dumps({**tokens, "input_tokens": 900_000, "timestamp": "2026-10-19T00:10:00Z"}), encoding="utf-8"
    )
    (busy / "release-state.md").write_text(
        "## Active RC\nv2.0.0\n## RC Opened At\n2026-10-18T20:00:00Z\n## RC Opened By Task\nnone\n", encoding="utf-8"
    )
    (busy / "bugs").mkdir()
    (busy / "bugs" / "BUG-0001-a-thing.md").write_text("**Severity:** low\n\n## Status\nopen\n", encoding="utf-8")
    (root / "projects" / "idle").mkdir(parents=True)
    before = sorted(str(path) for path in root.rglob("*"))
    now = "2026-10-18T23:30:00+00:00"
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "NO_COLOR": "1",
            "TZ": "LOCAL-14",
        },
    )

    result = subprocess.run(
        ["bash", str(_METRICS_SH), "--kanban-root", str(root), "--now", now],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, _diagnostic(result)
    lines = result.stdout.splitlines()
    assert _today_block(lines) == [
        "=== Today (2026-10-18) ===",
        "",
        "  busy",
        "    RCs shipped:  0",
        "    RCs touched:  1",
        "    Wall time:    10m",
        "    Tokens:       5K  (cache hit: 0%)",
        "    Tasks:        1",
        "",
        "  idle",
        "    (no activity yet today)",
        "",
    ], _diagnostic(result)
    assert sorted(str(path) for path in root.rglob("*")) == before
    descriptors = [
        {
            "name": name,
            "rc": rc,
            "rc_file": "",
            "opened_at": opened_at,
            "reliability_file": str(root / "projects" / name / "metrics" / "reliability.json"),
            "bugs_dir": str(root / "projects" / name / "bugs"),
            "kanban_root": str(root),
        }
        for name, rc, opened_at in (("busy", "v2.0.0", "2026-10-18T20:00:00Z"), ("idle", "", ""))
    ]
    expected = list(metrics_pane_lines(False, "2026-10-18", json.dumps(descriptors), now=datetime.fromisoformat(now)))
    rest = lines[len(_today_block(lines)) :]
    assert _without_clock(rest) == _without_clock(expected[len(_today_block(expected)) :]), _diagnostic(result)
    assert "    Elapsed:  3h 30m" in rest
    assert "    1 open / 0 deferred / 0 needs-operator" in rest

    (busy / "release-state").mkdir()
    (busy / "release-state" / "v2.0.0.json").write_text(
        json.dumps({"rc": "v2.0.0", "outcome": "shipped", "closed_at": "2026-10-18T23:20:00Z"}), encoding="utf-8"
    )
    shipped = subprocess.run(
        ["bash", str(_METRICS_SH), "--kanban-root", str(root), "--now", now],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
        check=False,
    )
    assert shipped.returncode == 0, _diagnostic(shipped)
    assert _today_block(shipped.stdout.splitlines())[3:5] == ["    RCs shipped:  1", "    RCs touched:  1"]


def test_metrics_pane_script_shows_one_pane_for_every_board_shape(tmp_path: pathlib.Path) -> None:
    """metrics.sh on the old, dispatch and mixed task boards (one task's latest call failed
    after costed calls), with the RC's metrics roll-up built as finalize builds it, prints the
    same pane; its Today and Current RC blocks count every task and the tasks' summed
    top-level tokens."""
    panes = {}
    for shape in metrics_cases.BOARD_SHAPES:
        root = metrics_cases.build_task_board(tmp_path / shape / "root", shape)
        (root / "tmp").mkdir()
        built = metrics_cases.run_board_aggregator(root, "metrics", "--rc", metrics_cases.BOARD_RC)
        assert built.returncode == 0, built.stderr
        tokens_json = next((root / "projects" / metrics_cases.BOARD_PROJECT / "tasks").glob("*/artifacts/tokens.json"))
        day = json.loads(tokens_json.read_text(encoding="utf-8"))["timestamp"][:10]
        env = build_scrubbed_env(
            home_dir=tmp_path / shape / "home",
            extra_path_dirs=[pathlib.Path(sys.executable).parent],
            extra_env={
                "KANBAN_ROOT": str(root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
                "NO_COLOR": "1",
            },
        )
        result = subprocess.run(
            ["bash", str(_METRICS_SH), "--kanban-root", str(root), "--now", f"{day}T13:00:00+00:00"],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(tmp_path),
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, _diagnostic(result)
        panes[shape] = _without_clock(result.stdout.splitlines())
        expected = metrics_cases.board_totals(root)

    assert panes["dispatch"] == panes["mixed"] == panes["old"]
    lines = panes["old"]
    tokens = fmt_tokens(expected["input"] + expected["output"] + expected["cache_read"] + expected["cache_write"])
    today = _today_block(lines)
    assert f"    Tokens:       {tokens}  (cache hit: {cache_hit_pct(expected):.0f}%)" in today
    assert f"    Tasks:        {expected['tasks']}" in today
    assert f"    Tokens:   {tokens} (so far)" in lines[len(today) :]
