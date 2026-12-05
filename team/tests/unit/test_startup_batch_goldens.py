"""
test_startup_batch_goldens.py
=============================
A start-up change keeps what a batch does: this tree's batches against the
goldens checked in under tests/fixtures/startup_batch_goldens/, captured on
the release the start-up work started from
(tests/fixtures/startup_batch_sandbox.py builds the installs).

What is locked in:
  - A halted batch (one project, global HALT, started directly through
    scripts/wake/claude.sh) and a full idle batch (one project, no HALT,
    idle_full_pass_minutes = 0, a CODER queue of one [W] entry with an
    unmet prerequisite, one [B] entry with Needs Human yes and one done
    entry) each match their golden -- exit status, output lines, batch log
    file name and lines, exported variables at exit and the CODER queue as
    the batch left it -- with timestamps masked, run with absolute paths,
    from a symlinked root, from a relative path and with CDPATH set, each
    under TZ=UTC and TZ=Asia/Kolkata.
  - The comparison fails on a changed log line and on a changed export,
    naming what changed.
  - The source edges lint_engine_size_dupe.py's source graph resolves over
    team/scripts are the recorded set: a lost edge, or an added edge whose
    target is not lib/path_builtins.sh, fails naming the edge and the
    command that rewrites the recorded set. Run that command when a change
    adds or removes a ``source`` line on purpose, and commit the rewritten
    tests/fixtures/startup_batch_goldens/source-edges.txt with the change:

        cd team && python3 -m tests.fixtures.startup_batch_sandbox --write-source-edges

    On an unchanged tree it leaves the recorded file byte-identical.
  - The recorded measure-starts.sh --json counts hold three runs of each
    batch within 5% of each other, and three measured batches of each
    install on this tree count within 5% of each other (skipped, narrated,
    without strace).
  - A halted batch on this tree, counted by measure-starts.sh --json,
    starts no date and no tr, no dirname but the entry script's own
    self-locating line, at most 2 Python starts, at most half the recorded
    baseline's process starts and at most 40% of its programs, and its
    trace shows at most one awk per configuration file (skipped, narrated,
    without strace). The check names each breach.
  - A full idle batch on this tree starts at most one awk per configuration
    file, projects.cfg included (skipped, narrated, without strace).

Every batch runs in a throwaway kanban root under tmp_path, its
environment built from an explicit set of names.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.startup_batch_sandbox import (
    ALLOWED_NEW_EDGE_TARGET,
    BATCH_KINDS,
    COUNTS_GOLDEN,
    EDGES_GOLDEN,
    IDLE_QUEUE,
    REWRITE_EDGES_COMMAND,
    RUN_SHAPES,
    TIME_ZONES,
    awk_reads_per_config_file,
    build_startup_sandbox,
    capture_case,
    case_key,
    describe_mismatch,
    edge_drift,
    halted_threshold_breaches,
    load_golden,
    measure_batch_starts,
    normalise,
    read_edges,
    recorded_halted_baseline,
    rerecorded_edges,
    run_batch,
    source_edges,
    trace_batch_execs,
)

_CASES = [
    pytest.param(kind, shape, tz, id=f"{kind}-{shape}-{tz.replace('/', '-')}")
    for kind in BATCH_KINDS
    for shape in RUN_SHAPES
    for tz in TIME_ZONES
]


# ---------------------------------------------------------------------------
# Batch goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "shape", "tz"), _CASES)
def test_the_batch_matches_its_golden(tmp_path: pathlib.Path, kind: str, shape: str, tz: str) -> None:
    golden = load_golden(kind)[case_key(shape, tz)]
    actual = capture_case(tmp_path, kind, shape, tz)
    mismatch = describe_mismatch(golden, actual)
    assert not mismatch, f"the {kind} batch ({case_key(shape, tz)}) no longer matches its golden:\n{mismatch}"


def test_the_full_idle_golden_records_the_decision_for_each_queue_entry() -> None:
    markers = {"WAITING": "W", "BLOCKED": "B", "DONE": "x"}
    for key, case in load_golden("full-idle").items():
        for task_id, state, _, _ in IDLE_QUEUE:
            assert any(line.startswith(f"- [{markers[state]}] {task_id} ") for line in case["queue_lines_after"]), (
                f"{key}: the queue after the batch does not keep {task_id} at [{markers[state]}]"
            )
        log = "\n".join(case["log_lines"])
        blocked = next(task_id for task_id, state, _, _ in IDLE_QUEUE if state == "BLOCKED")
        assert f"BLOCKED task {blocked}: Needs Human=yes, skipping auto-resolve" in log, key
        assert "promoted 0 task(s) from WAITING to BACKLOG" in log, key
        assert "no pending task found in coder queue" in log, key
        assert case["exit_status"] == 0, key


def test_the_halted_golden_ends_at_the_halt_test() -> None:
    for key, case in load_golden("halted").items():
        assert case["exit_status"] == 0, key
        assert case["output_lines"][-1].endswith("wake-claude(coder): HALT flag detected — exiting cleanly"), key


def test_a_changed_log_line_or_export_fails_the_comparison_naming_it(tmp_path: pathlib.Path) -> None:
    golden = load_golden("halted")[case_key("absolute", "UTC")]
    box = build_startup_sandbox(tmp_path, "halted")
    bootstrap = box.root / "scripts" / "lib" / "wake_bootstrap.sh"
    text = bootstrap.read_text(encoding="utf-8")
    assert text.count("background-wait ceiling: derived") == 1
    bootstrap.write_text(text.replace("background-wait ceiling: derived", "background-wait ceiling: computed"),
                         encoding="utf-8")
    cfg = box.root / "kanban.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("max_tasks_per_wake = 5", "max_tasks_per_wake = 4"),
                   encoding="utf-8")

    mismatch = describe_mismatch(golden, normalise(run_batch(box), box))

    assert "+    \"[<TIME>] wake(coder): background-wait ceiling: computed" in mismatch, mismatch
    assert "-    \"MAX_TASKS_PER_WAKE\": \"5\"" in mismatch and "+    \"MAX_TASKS_PER_WAKE\": \"4\"" in mismatch, mismatch


# ---------------------------------------------------------------------------
# Source edges
# ---------------------------------------------------------------------------


def _edge_drift_message(heading: str, edges: list[tuple[str, str]]) -> str:
    """*heading*, the drifted *edges* and the command that rewrites the recorded set."""
    listed = "\n".join(f"  {s} -> {d}" for s, d in edges)
    return (
        f"{heading}:\n{listed}\n"
        f"If the change meant this, rewrite {EDGES_GOLDEN.relative_to(EDGES_GOLDEN.parents[4])} and commit it:\n"
        f"  {REWRITE_EDGES_COMMAND}"
    )


def test_the_source_graph_keeps_every_recorded_edge_and_adds_none_but_into_the_path_helpers() -> None:
    lost, refused = edge_drift(read_edges(), source_edges())
    assert not lost, _edge_drift_message("source edges lost from team/scripts", lost)
    assert not refused, _edge_drift_message(
        f"source edges added into a file other than {ALLOWED_NEW_EDGE_TARGET}", refused
    )


def test_an_edge_drift_failure_names_the_edge_and_the_command_that_rewrites_the_recorded_set() -> None:
    message = _edge_drift_message("source edges lost from team/scripts", [("a.sh", "lib/x.sh")])
    assert "  a.sh -> lib/x.sh" in message
    assert "cd team && python3 -m tests.fixtures.startup_batch_sandbox --write-source-edges" in message
    assert "team/tests/fixtures/startup_batch_goldens/source-edges.txt" in message


def test_rerecording_the_edges_drops_lost_ones_adds_refused_ones_and_keeps_an_unchanged_set() -> None:
    recorded = {("a.sh", "lib/x.sh"), ("b.sh", "lib/y.sh")}
    current = {("a.sh", "lib/x.sh"), ("b.sh", ALLOWED_NEW_EDGE_TARGET), ("c.sh", "lib/z.sh")}
    assert rerecorded_edges(recorded, current) == {("a.sh", "lib/x.sh"), ("c.sh", "lib/z.sh")}
    assert edge_drift(rerecorded_edges(recorded, current), current) == ([], [])
    assert rerecorded_edges(recorded, recorded | {("a.sh", ALLOWED_NEW_EDGE_TARGET)}) == recorded


def test_edge_drift_names_a_lost_edge_and_a_new_edge_outside_the_path_helpers() -> None:
    recorded = {("a.sh", "lib/x.sh"), ("b.sh", "lib/y.sh")}
    current = {("a.sh", "lib/x.sh"), ("b.sh", ALLOWED_NEW_EDGE_TARGET), ("c.sh", "lib/z.sh")}
    assert edge_drift(recorded, current) == ([("b.sh", "lib/y.sh")], [("c.sh", "lib/z.sh")])
    assert edge_drift(recorded, recorded | {("a.sh", ALLOWED_NEW_EDGE_TARGET)}) == ([], [])


def test_the_recorded_edges_file_is_sorted_and_names_files_under_team_scripts() -> None:
    lines = [line for line in EDGES_GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines == sorted(lines)
    assert all(" -> " in line and not line.startswith("/") for line in lines)


# ---------------------------------------------------------------------------
# Process-start counts
# ---------------------------------------------------------------------------


def _within_five_percent(counts: list[int]) -> bool:
    return min(counts) > 0 and max(counts) - min(counts) <= 0.05 * max(counts)


def test_the_recorded_counts_hold_three_runs_of_each_batch_within_five_percent() -> None:
    recorded = json.loads(COUNTS_GOLDEN.read_text(encoding="utf-8"))
    assert sorted(recorded) == sorted(f"{kind} batch" for kind in BATCH_KINDS)
    for label, runs in recorded.items():
        assert len(runs) == 3, label
        assert all(run["exit_status"] == 0 and not run["timed_out"] for run in runs), label
        for key in ("process_starts", "programs_total"):
            assert _within_five_percent([run[key] for run in runs]), f"{label} {key}: {[run[key] for run in runs]}"


@pytest.mark.parametrize("kind", BATCH_KINDS)
def test_three_measured_batches_of_the_install_count_within_five_percent(tmp_path: pathlib.Path, kind: str) -> None:
    require_binary("strace", label="startup-batch-counts")
    runs = measure_batch_starts(build_startup_sandbox(tmp_path, kind))
    assert all(run["exit_status"] == 0 for run in runs), runs
    for key in ("process_starts", "programs_total"):
        counts = [run[key] for run in runs]
        assert _within_five_percent(counts), f"{kind} batch {key}: {counts}"
    assert runs[0]["programs"].get("claude.sh") == 1, runs[0]["programs"]


# ---------------------------------------------------------------------------
# Start-up thresholds
# ---------------------------------------------------------------------------


def test_the_halted_batch_holds_the_start_up_thresholds_against_the_recorded_baseline(
    tmp_path: pathlib.Path,
) -> None:
    strace = require_binary("strace", label="startup-batch-thresholds")
    box = build_startup_sandbox(tmp_path, "halted")
    report = measure_batch_starts(box, runs=1)[0]
    awk_reads = awk_reads_per_config_file(trace_batch_execs(box, str(strace.path)), box.root)
    assert awk_reads, "the traced halted batch started no awk on a configuration file; the trace read nothing"
    breaches = halted_threshold_breaches(report, recorded_halted_baseline(), awk_reads)
    assert not breaches, "the halted batch exceeds the start-up thresholds:\n  " + "\n  ".join(breaches)


def test_the_full_idle_batch_starts_at_most_one_awk_per_configuration_file(tmp_path: pathlib.Path) -> None:
    strace = require_binary("strace", label="startup-batch-thresholds")
    box = build_startup_sandbox(tmp_path, "full-idle")
    awk_reads = awk_reads_per_config_file(trace_batch_execs(box, str(strace.path)), box.root)
    assert "projects.cfg" in awk_reads, f"the traced full idle batch read no projects.cfg with awk: {awk_reads}"
    over = {name: count for name, count in sorted(awk_reads.items()) if count > 1}
    assert not over, f"awk started more than once on a configuration file in the full idle batch: {over}"


def test_the_threshold_check_names_every_breach_and_passes_at_the_limits() -> None:
    baseline = recorded_halted_baseline()
    breaches = halted_threshold_breaches(baseline, baseline, {"kanban.cfg": 4, "projects.cfg": 1})
    text = "\n".join(breaches)
    for expected in ("process starts", "programs", "date started", "tr started", "dirname started", "on kanban.cfg"):
        assert expected in text, f"{expected!r} not named:\n{text}"
    # The baseline itself is within the Python ceiling, and projects.cfg's one awk is allowed.
    assert "projects.cfg" not in text and "Python starts" not in text, text

    at_limits = {
        "process_starts": baseline["process_starts"] // 2,
        "programs_total": baseline["programs_total"] * 2 // 5,
        "programs": {"dirname": 1, "awk": 2, "python3": 2},
        "python_starts_total": 2,
        "python_starts": {"--version": 1, "pgai_agent_kanban.lib.dev_tree": 1},
    }
    assert halted_threshold_breaches(at_limits, baseline, {"kanban.cfg": 1, "projects.cfg": 1}) == []
    over = {**at_limits, "process_starts": at_limits["process_starts"] + 1, "python_starts_total": 3}
    assert [line.split()[0] for line in halted_threshold_breaches(over, baseline, {})] == ["process", "Python"]
