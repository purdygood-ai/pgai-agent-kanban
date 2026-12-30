"""Tests of team/scripts/cost-report.sh: what the command itself adds to the report it calls."""

from __future__ import annotations

import json
import pathlib
import shutil

import pytest

from tests.fixtures.report_command import add_task, run_report, snapshot

pytestmark = pytest.mark.rule("TOK-10")

TEAM = pathlib.Path(__file__).resolve().parents[3]
PRICE_TABLE = pathlib.Path("scripts") / "lib" / "token_pricing.json"
MODEL = "claude-opus-5-5"


def install_the_report(root: pathlib.Path) -> None:
    """Copy the report's code into *root* as an install lays it out, with a price table of its own."""
    ignore = shutil.ignore_patterns("__pycache__", "tests")
    for folder in ("scripts/lib", "pgai_agent_kanban", "pm-agent"):
        shutil.copytree(TEAM / folder, root / folder, ignore=ignore)
    shutil.copy2(TEAM / "scripts" / "cost-report.sh", root / "scripts")
    prices = {"providers": {"claude": {"models": {MODEL: {"input_per_1m": 7.0}}}}}
    (root / PRICE_TABLE).write_text(json.dumps(prices), encoding="utf-8")


@pytest.mark.parametrize("layout", ["source", "installed"])
def test_the_report_builds_the_missing_rollup_with_its_own_trees_price_table(tmp_path: pathlib.Path, layout: str):
    root = tmp_path / "root"
    add_task(root, model=MODEL)
    if layout == "installed":
        install_the_report(root)
        assert not (root / "team").exists()
    tree = root if layout == "installed" else TEAM
    prices = json.loads((tree / PRICE_TABLE).read_text(encoding="utf-8"))
    expected_cost = prices["providers"]["claude"]["models"][MODEL]["input_per_1m"]
    before = snapshot(root)

    result = run_report(tmp_path, root, tree / "scripts" / "cost-report.sh", "--project demo --rc v1.2.3")

    assert result.returncode == 0, result.stderr
    assert str(tree / PRICE_TABLE) in result.stdout
    total = next(line for line in result.stdout.splitlines() if line.startswith("Total cost:"))
    assert total.split() == ["Total", "cost:", f"${expected_cost:.2f}"]
    after = snapshot(root)
    rollup = pathlib.Path("projects/demo/usage/rc/v1.2.3-tokens.json")
    assert after.keys() - before.keys() == {rollup}
    assert before == {path: content for path, content in after.items() if path != rollup}


def test_a_refused_report_exits_1_and_writes_nothing(tmp_path: pathlib.Path):
    root = tmp_path / "root"
    add_task(root)
    before = snapshot(root)
    arguments = "--project demo --rc v1.2.3 --day 2026-05-17"
    result = run_report(tmp_path, root, TEAM / "scripts" / "cost-report.sh", arguments)
    assert (result.returncode, result.stdout) == (1, "")
    fields = [line.split(":", 1)[0] for line in result.stderr.splitlines() if line.strip()]
    assert fields == ["error", "message", "remedy"]
    assert "--rc" in result.stderr and "--day" in result.stderr
    assert snapshot(root) == before
