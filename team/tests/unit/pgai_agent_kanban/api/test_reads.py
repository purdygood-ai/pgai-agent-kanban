"""Tests of the read routes: a GET only reads."""

from __future__ import annotations

import csv
import json
import os
import pathlib

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.lib.metrics.costs import cost_report
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.read_board import build_read_board, get_requests
from tests.fixtures.served_root import serve
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.tree_snapshot import changes, snapshot
from tests.fixtures.two_project import PROJECT_A

SCRIPTS = pathlib.Path(__file__).resolve().parents[4] / "scripts"

#: The dashboard panes whose route runs a script, the slow part of the reads.
SCRIPT_PANES = {
    "/dashboard/metrics",
    "/dashboard/attention",
    "/dashboard/header",
    "/dashboard/status-window",
}


@pytest.mark.rule("API-02")
@pytest.mark.parametrize("panes", [False, True], ids=["in-process-reads", "script-panes"])
def test_no_get_changes_anything_on_disk(
    panes: bool,
    tmp_path: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throwaway_repo.commit(
        "tool.py",
        "def helper():\n    return 1\n\n\ndef caller():\n    return helper()\n",
    )
    root = build_read_board(tmp_path, throwaway_repo.tree)
    (root / "scripts").symlink_to(SCRIPTS, target_is_directory=True)
    builder.cold_build(PROJECT_A, kanban_root=root)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    client = serve(root, monkeypatch)

    changed, failed = {}, {}
    before = snapshot(tmp_path)
    requests = [(url, query) for url, query in get_requests(client) if (url in SCRIPT_PANES) == panes]
    assert len(requests) >= len(SCRIPT_PANES)
    for url, query in requests:
        status = client.get(url, params=query).status_code
        after = snapshot(tmp_path)
        if after != before:
            changed[url] = changes(before, after)
        if status >= 500:
            failed[url] = status
        before = after

    assert changed == {}
    assert failed == {}


@pytest.mark.rule("API-02")
def test_the_status_of_a_project_with_no_ship_posture_changes_nothing_on_disk(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = serve(two_project_root, monkeypatch)
    before = snapshot(two_project_root)

    answer = client.get("/status", params={"project": PROJECT_A})

    assert answer.status_code == 200
    assert changes(before, snapshot(two_project_root)) == []


@pytest.mark.rule("API-02")
def test_listing_the_locks_leaves_a_stale_lock_as_it_was(
    two_project_root: pathlib.Path, process_holder: ProcessHolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = two_project_root / "locks" / f"wake-{PROJECT_A}.lock"
    lock.write_text(f"holder=coder\npid={process_holder.dead_pid()}\nop=wake\ntask=none\n", encoding="utf-8")
    os.utime(lock, (1_700_000_000, 1_700_000_000))  # the time of a lock is its holder's heartbeat
    client = serve(two_project_root, monkeypatch)
    before = snapshot(two_project_root)

    answer = client.get("/release-locks")

    assert answer.status_code == 200
    assert lock.stem in answer.json()["stdout"]
    assert changes(before, snapshot(two_project_root)) == []
    assert lock.stat().st_mtime == 1_700_000_000


@pytest.mark.rule("TOK-09")
def test_the_costs_route_gives_as_json_the_rows_of_the_cost_report_for_the_scope(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields = ("version", "tasks", "tokens_in", "tokens_out", "est_cost")
    releases = {
        "2026-04-21": ("v1.1.0", 1, 1_000, 200, 1.5),
        "2026-05-03": ("v1.2.0", 2, 3_000, 400, 2.25),
        "2026-05-17": ("v1.3.0", 3, 5_000, 600, 4.0),
    }
    folder = two_project_root / "projects" / PROJECT_A / "usage" / "rc"
    folder.mkdir(parents=True)
    for day, (version, tasks, tokens_in, tokens_out, cost) in releases.items():
        spent = {"input": tokens_in, "output": tokens_out, "cost_usd": cost}
        idle = {"input": 0, "output": 0, "cost_usd": 0.0}
        rollup = {
            "version": version,
            "shipped_at": f"{day}T10:00:00Z",
            "totals": {
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
                "cost_usd": cost,
            },
            "tasks": [
                {"agent": "coder", "model": "some-model", "invocations": 1, **figures}
                for figures in [spent] + [idle] * (tasks - 1)
            ],
        }
        (folder / f"{version}-tokens.json").write_text(json.dumps(rollup), encoding="utf-8")
    client = serve(two_project_root, monkeypatch)
    april, early_may, late_may = releases.values()

    def rows(**scope: str) -> list[tuple]:
        query = {"project": PROJECT_A, "format": "json", **scope}
        answer = client.get("/costs", params=query)
        assert answer.status_code == 200
        return sorted(tuple(row.get(name) for name in fields) for row in answer.json())

    assert rows() == [april, early_may, late_may]
    assert rows(month="2026-05") == [early_may, late_may]
    assert rows(day="2026-05-17") == [late_may]
    for release in releases.values():
        assert rows(rc=release[0]) == [release]
        report = cost_report(
            ["--project", PROJECT_A, "--rc", release[0], "--csv"],
            default_kanban_root=str(two_project_root),
        )
        totals = next(csv.DictReader(report.stdout.splitlines()))
        columns = ("total_input_tokens", "total_output_tokens", "total_cost_usd")
        assert [float(totals[column]) for column in columns] == list(release[2:])
