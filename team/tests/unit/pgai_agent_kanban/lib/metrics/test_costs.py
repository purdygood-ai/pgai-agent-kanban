"""Tests of team/pgai_agent_kanban/lib/metrics/costs.py."""

from __future__ import annotations

import csv
import datetime
import importlib.util
import itertools
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.metrics.common import TextResult
from pgai_agent_kanban.lib.metrics.costs import cost_report
from pgai_agent_kanban.lib.metrics.costs_pane import cost_block
from pgai_agent_kanban.lib.metrics.rows import costs_rows_for_scope, metrics_rows_for_project
from pgai_agent_kanban.lib.token_capture import write_tokens_record
from scripts.lib import metrics_aggregator
from scripts.lib.metrics_csv_writer import append_rc_row
from tests.fixtures import metrics_cases
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import FAILED_CALL, flat_call, old_shape, per_model_call
from tests.fixtures.tokens_json_shapes import write_dispatch_shape, write_record

PRICED = "gpt-1-alpha"
NO_PRICE = "gpt-1-unlisted"
PRICING = {"providers": {"codex": {"models": {PRICED: {"input_per_1m": 2.0, "output_per_1m": 10.0}}}}}


@pytest.mark.rule("TOK-02")
@pytest.mark.parametrize("models", [[NO_PRICE], [PRICED, NO_PRICE]], ids=["alone", "beside-a-priced-model"])
def test_the_report_warns_about_a_model_with_no_price(tmp_path: pathlib.Path, models: list[str]):
    root = tmp_path / "root"
    table = root / "scripts" / "lib" / "token_pricing.json"
    task_dir = root / "projects" / "demo" / "tasks" / "CODER-20260517-001-a"
    for folder in (table.parent, task_dir / "artifacts"):
        folder.mkdir(parents=True)
    table.write_text(json.dumps(PRICING), encoding="utf-8")
    (task_dir / "README.md").write_text("# Task\n\n## Release Version\nv1.2.3\n", encoding="utf-8")
    for model in models:
        usage = {"input_tokens": 1_000_000, "output_tokens": 0}
        write_tokens_record(
            usage, task_dir / "artifacts" / "tokens.json", model, "codex", "coder", 30, "v1.2.3", pricing=PRICING
        )

    def aggregate(aggregator: str, arguments: list[str]) -> None:
        env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)})
        command = [sys.executable, aggregator, *arguments]
        subprocess.run(command, env=env, cwd=tmp_path, check=True, capture_output=True, timeout=30)

    report = cost_report(["--project", "demo", "--rc", "v1.2.3"], default_kanban_root=str(root), aggregate=aggregate)
    assert report.exit_code == 0, report.stderr
    header = report.stdout.index("===")
    warning = report.stdout[:header]
    assert NO_PRICE in warning
    assert PRICED not in warning


TEAM = pathlib.Path(__file__).resolve().parents[5]
RC = "v1.2.3"
DAY = "2026-05-17"
TODAY = datetime.date(2026, 6, 30)
#: One call that used a million input tokens and has no cost of its own: $2.00 under PRICED.
TWO_DOLLARS = flat_call(1_000_000, 0, 0, 0)
FIRST, SECOND = "CODER-20260517-001-a", "TESTER-20260517-002-b"


class Board:
    """A kanban root with one project whose reports rebuild roll-ups with the real aggregator, in this process."""

    def __init__(self, root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.project_dir = root / "projects" / "demo"
        self.table = root / "scripts" / "lib" / "token_pricing.json"
        self._clock = itertools.count(1_900_000_000, 10)
        self._monkeypatch = monkeypatch
        for folder in (self.table.parent, self.project_dir / "tasks"):
            folder.mkdir(parents=True)
        self.table.write_text(json.dumps(PRICING), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("aggregate_tokens", TEAM / "pm-agent" / "aggregate_tokens.py")
        self._aggregator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self._aggregator)
        monkeypatch.setattr(self._aggregator, "_OWN_TREE_ROOT", root)

    def tokens_json(self, task_id: str) -> pathlib.Path:
        """The usage file of *task_id*."""
        return self.project_dir / "tasks" / task_id / "artifacts" / "tokens.json"

    def record(self, task_id: str, *calls: dict, model: str = PRICED, day: str = DAY) -> dict:
        """Merge *calls* into the usage file of *task_id*, a task of RC, on *day*; return the file, parsed.

        The file is newer than every file written before it, whatever the clock's resolution.
        """
        role = task_id.split("-")[0]
        path = self.tokens_json(task_id)
        now = f"{day}T12:00:00Z"
        merged = write_dispatch_shape(path, list(calls), model=model, agent=role.lower(), rc_version=RC, now=now)
        readme = f"# Task\n\n## Role\n{role}\n\n## Release Version\n{RC}\n"
        (path.parents[1] / "README.md").write_text(readme, encoding="utf-8")
        self.make_newest(path)
        return merged

    def make_newest(self, path: pathlib.Path) -> None:
        """Give *path* a later modification time than any file stamped before it."""
        stamp = next(self._clock)
        os.utime(path, (stamp, stamp))

    def purge(self, task_id: str) -> None:
        """Remove the folder of *task_id*."""
        shutil.rmtree(self.project_dir / "tasks" / task_id)

    def rollup(self, scope: str) -> pathlib.Path:
        """The roll-up file behind the scope flag *scope* (``--day`` or ``--rc``)."""
        names = {"--day": f"daily/{DAY}.json", "--rc": f"rc/{RC}-tokens.json"}
        return self.project_dir / "usage" / names[scope]

    def aggregate(self, _aggregator: str, arguments: list[str]) -> None:
        """Rebuild roll-ups as the report asks for, and stamp each one newer than its inputs."""
        self._monkeypatch.setattr(sys, "argv", ["aggregate_tokens.py", *arguments, "--kanban-root", str(self.root)])
        before = {path: path.stat().st_mtime_ns for path in self.project_dir.glob("usage/*/*.json")}
        with pytest.raises(SystemExit) as ended:
            self._aggregator.main()
        assert ended.value.code == 0
        for path in self.project_dir.glob("usage/*/*.json"):
            if path.stat().st_mtime_ns != before.get(path):
                self.make_newest(path)

    def report(self, *arguments: str, project: str = "demo", today: datetime.date = TODAY) -> TextResult:
        """Run the cost report for *project* ("" names none)."""
        return cost_report(
            arguments,
            default_kanban_root=str(self.root),
            default_project=project,
            aggregate=self.aggregate,
            today=today,
        )

    def totals(self, *arguments: str, today: datetime.date = TODAY) -> dict[str, str]:
        """The totals row of the report's CSV form."""
        report = self.report(*arguments, "--csv", today=today)
        assert report.exit_code == 0, report.stderr
        return next(csv.DictReader(report.stdout.splitlines()))

    def cost(self, *arguments: str) -> float:
        """The total cost the report gives."""
        return float(self.totals(*arguments)["total_cost_usd"])


@pytest.fixture
def board(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Board:
    """A project with no task and no roll-up."""
    return Board(tmp_path / "root", monkeypatch)


SCOPES = {"--day": DAY, "--rc": RC}


@pytest.mark.rule("TOK-09")
@pytest.mark.parametrize("shape", ["old", "dispatches"])
def test_every_cost_reader_gives_the_same_totals_on_both_file_shapes(board: Board, shape: str):
    sonnet = "claude-sonnet-5-5"
    records = {
        # The latest call of the first two failed; the calls before it count.
        FIRST: board.record(
            FIRST,
            per_model_call(sonnet, 1.25, 100, 20, 30, 400),
            per_model_call(sonnet, 0.75, 10, 2, 3, 40),
            FAILED_CALL,
            model=sonnet,
        ),
        "CM-20260517-003-c": board.record("CM-20260517-003-c", TWO_DOLLARS, FAILED_CALL),
        SECOND: board.record(SECOND, per_model_call(PRICED, 0.5, 5, 6, 7, 8)),
    }
    for task_id, record in records.items():
        if shape == "old":
            write_record(board.tokens_json(task_id), old_shape(record))
        assert ("dispatches" in json.loads(board.tokens_json(task_id).read_text())) == (shape == "dispatches")

    counts = {"input": 1_000_115, "output": 28, "cache_write": 40, "cache_read": 448, "invocations": 6}
    columns = ("total_input_tokens", "total_output_tokens", "total_cache_create_tokens", "total_cache_read_tokens")
    for scope, value in SCOPES.items():
        row = board.totals(scope, value)
        assert [int(row[column]) for column in (*columns, "total_invocations")] == list(counts.values()), scope
        assert float(row["total_cost_usd"]) == 4.5, scope
        assert cost_block(str(board.rollup(scope)), str(board.table), "").splitlines()[0] == "4.50", scope
    rc_rollup = metrics_aggregator.aggregate_rc("demo", RC, kanban_root=board.root)
    day_rollup = metrics_aggregator.aggregate_day("demo", DAY, kanban_root=board.root)
    for path in (rc_rollup, day_rollup):
        assert json.loads(path.read_text(encoding="utf-8"))["tokens"]["total"] == counts, path
    append_rc_row(board.project_dir / "metrics" / "history.csv", json.loads(rc_rollup.read_text(encoding="utf-8")))
    expected = {"version": RC, "tasks": 3, "tokens_in": 1_000_115, "tokens_out": 28, "est_cost": 4.5}
    for rows in (costs_rows_for_scope(board.project_dir, "rc", RC), metrics_rows_for_project(board.project_dir)):
        assert [{key: row.get(key) for key in expected} for row in rows] == [expected]


@pytest.mark.rule("TOK-09")
def test_the_recorded_cost_figures_of_the_fixture_tree_are_unchanged(tmp_path: pathlib.Path):
    golden = json.loads(metrics_cases.GOLDEN_FILE.read_text(encoding="utf-8"))["cli"]
    root = metrics_cases.build_usage_tree(tmp_path / "root", TODAY)

    def figures(text: str) -> list[dict[str, str]]:
        # The tree has no release-state record, where the shipped releases are counted from.
        return [{k: v for k, v in row.items() if k != "rcs_shipped"} for row in csv.DictReader(text.splitlines())]

    cases = [case for case in metrics_cases.CLI_CASES if case[1] == "cost-report" and "--csv" in case[2]]
    assert cases
    reports = {label: cost_report(argv, default_kanban_root=str(root), today=TODAY) for label, _, argv, _ in cases}
    differ = [label for label in reports if figures(reports[label].stdout) != figures(golden[label]["stdout"])]
    assert differ == []


@pytest.mark.rule("TOK-10")
def test_only_since_and_until_combine_into_one_scope(board: Board):
    board.record(FIRST, TWO_DOLLARS)
    scopes = {
        "--month": "2026-05",
        "--day": DAY,
        "--rc": RC,
        "--week": "2026-W20",
        "--year": "2026",
        "--since": "2026-05-01",
        "--until": "2026-05-31",
        "--last": "60",
        "--last-N-days": "60",
    }
    refused = set()
    for first, second in itertools.permutations(scopes, 2):
        report = board.report(first, scopes[first], second, scopes[second])
        if report.exit_code == 1 and "cost_report.argument_invalid" in report.stderr and not report.stdout:
            refused.add(frozenset((first, second)))
    pairs = {frozenset(pair) for pair in itertools.combinations(scopes, 2)}
    assert pairs - refused == {frozenset(("--since", "--until"))}
    assert board.cost("--since", "2026-05-01", "--until", "2026-05-31") == 2.0


@pytest.mark.rule("TOK-10")
def test_a_report_with_no_project_named_is_refused(board: Board):
    report = board.report("--rc", RC, project="")
    assert (report.exit_code, report.stdout) == (1, "")
    assert "cost_report.project_required" in report.stderr


@pytest.mark.rule("TOK-10")
@pytest.mark.parametrize(
    ("week", "monday", "sunday"),
    [
        ("2026-W19", "2026-05-04", "2026-05-10"),
        ("2021-W01", "2021-01-04", "2021-01-10"),
        ("2022-W01", "2022-01-03", "2022-01-09"),
        ("2023-W01", "2023-01-02", "2023-01-08"),
    ],
    ids=["january-1-is-a-thursday", "january-1-is-a-friday", "january-1-is-a-saturday", "january-1-is-a-sunday"],
)
def test_a_week_is_the_iso_week_from_monday_through_sunday(board: Board, week: str, monday: str, sunday: str):
    one_day = datetime.timedelta(days=1)
    first, last = datetime.date.fromisoformat(monday), datetime.date.fromisoformat(sunday)
    daily = board.project_dir / "usage" / "daily"
    daily.mkdir(parents=True)
    for day, invocations in {first - one_day: 1, first: 2, last: 4, last + one_day: 8}.items():
        rollup = {"date": day.isoformat(), "totals": {"cost_usd": 1.0, "invocations": invocations}}
        (daily / f"{day.isoformat()}.json").write_text(json.dumps(rollup), encoding="utf-8")
    assert board.totals("--week", week)["total_invocations"] == "6"


@pytest.mark.rule("TOK-10")
def test_a_month_with_no_work_reads_no_data_and_saves_nothing(board: Board):
    board.record(FIRST, TWO_DOLLARS)
    report = board.report("--month", "2026-04")
    assert report.exit_code == 0
    assert report.stdout.startswith("no data for ")
    assert not list(board.project_dir.glob("usage/**/*.json"))


@pytest.mark.rule("TOK-10", "TOK-11")
@pytest.mark.parametrize(
    ("change", "expected"),
    [("the roll-up is missing", 4.0), ("a task landed", 6.0), ("a task ran again", 6.0), ("a task moved", 2.0)],
)
def test_a_missing_or_outdated_rollup_is_rebuilt_before_the_report_reads_it(board: Board, change: str, expected: float):
    board.record(FIRST, TWO_DOLLARS)
    board.record(SECOND, TWO_DOLLARS)
    assert board.cost("--day", DAY) == 4.0
    if change == "the roll-up is missing":
        board.rollup("--day").unlink()
    elif change == "a task landed":
        board.record("CM-20260517-003-c", TWO_DOLLARS)
    elif change == "a task ran again":
        board.record(SECOND, TWO_DOLLARS)
    else:
        board.record(SECOND, FAILED_CALL, day="2026-05-18")
    assert board.cost("--day", DAY) == expected


@pytest.mark.rule("TOK-11")
@pytest.mark.parametrize("scope", [("--month", "2026-05"), ("--since", "2026-05-01")], ids=["month", "range"])
def test_a_report_over_several_days_rebuilds_the_day_whose_task_ran_again(board: Board, scope: tuple[str, str]):
    board.record(FIRST, TWO_DOLLARS)
    assert board.cost(*scope) == 2.0
    board.record(FIRST, TWO_DOLLARS)
    assert board.cost(*scope) == 4.0


@pytest.mark.rule("TOK-11")
@pytest.mark.parametrize("scope", SCOPES)
def test_a_rebuild_keeps_a_purged_task_and_recomputes_the_others(board: Board, scope: str):
    board.record(FIRST, TWO_DOLLARS)
    board.record(SECOND, TWO_DOLLARS)
    assert board.cost(scope, SCOPES[scope]) == 4.0
    board.purge(FIRST)
    board.record(SECOND, TWO_DOLLARS, TWO_DOLLARS)
    # The purged task's saved 2.00, and 6.00 for the three calls the other one has now.
    assert board.cost(scope, SCOPES[scope]) == 8.0
    assert board.totals(scope, SCOPES[scope])["total_invocations"] == "4"


@pytest.mark.rule("TOK-11")
@pytest.mark.parametrize(
    "absent",
    [
        pytest.param({"task_figures"}, id="task-ids-only"),
        pytest.param({"task_figures", "task_ids"}, id="no-task-named"),
    ],
)
def test_a_day_rollup_without_per_task_figures_is_kept_as_saved_once_a_task_is_purged(board: Board, absent: set[str]):
    board.record(FIRST, TWO_DOLLARS)
    board.record(SECOND, TWO_DOLLARS)
    assert board.cost("--day", DAY) == 4.0
    rollup = board.rollup("--day")
    saved = {k: v for k, v in json.loads(rollup.read_text(encoding="utf-8")).items() if k not in absent}
    rollup.write_text(json.dumps(saved), encoding="utf-8")
    board.make_newest(rollup)
    board.purge(FIRST)
    board.record(SECOND, FAILED_CALL)
    assert board.cost("--day", DAY) == 4.0
    assert rollup.read_text(encoding="utf-8") == json.dumps(saved)


@pytest.mark.rule("TOK-11")
def test_a_day_rollup_that_names_no_tasks_is_rebuilt_when_its_tasks_hold_more(board: Board):
    board.record(FIRST, TWO_DOLLARS)
    board.record(SECOND, TWO_DOLLARS)
    assert board.cost("--day", DAY) == 4.0
    rollup = board.rollup("--day")
    unnamed = json.loads(rollup.read_text(encoding="utf-8"))
    rollup.write_text(json.dumps({k: v for k, v in unnamed.items() if k not in {"task_figures", "task_ids"}}))
    board.make_newest(rollup)
    board.record("WRITER-20260517-003-c", TWO_DOLLARS)
    assert board.cost("--day", DAY) == 6.0
    assert len(json.loads(rollup.read_text(encoding="utf-8"))["task_ids"]) == 3


@pytest.mark.rule("TOK-11")
@pytest.mark.parametrize("scope", SCOPES)
def test_the_unpriced_model_of_a_purged_task_stays_named_through_every_rebuild(board: Board, scope: str):
    board.record(FIRST, TWO_DOLLARS, model=NO_PRICE)
    board.record(SECOND, TWO_DOLLARS)
    assert board.cost(scope, SCOPES[scope]) == 2.0
    board.purge(FIRST)
    for expected in (4.0, 6.0):
        board.record(SECOND, TWO_DOLLARS)
        assert board.cost(scope, SCOPES[scope]) == expected
        report = board.report(scope, SCOPES[scope]).stdout
        assert NO_PRICE in report[: report.index("===")]
