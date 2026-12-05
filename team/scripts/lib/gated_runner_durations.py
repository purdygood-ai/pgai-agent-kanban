#!/usr/bin/env python3
"""
gated_runner_durations.py -- record a certification run's test timings.

Every certification run of a gated runner (run-unit-tests.sh,
run-integration-tests.sh -- any run without --files or --quarantined)
passes each pytest lane ``--durations=25 --durations-min=1.0``, so the log
shows the slowest tests, and ``--junitxml=<lane xml>``, so the per-test
times survive the run. After the last lane, ``record`` merges the lanes'
XML reports into one JSON file beside the run's findings file
(``lint/durations-<suite>.json`` under the temp root):

    {
      "suite": "unit",
      "limit": 25,
      "min_seconds": 1.0,
      "tests": [{"test": "tests.unit.test_x::test_slow", "seconds": 1.204}, ...],
      "total_seconds": 1731.75,
      "test_count": 7908
    }

``tests`` holds at most ``limit`` entries, slowest first, each at least
``min_seconds`` (a test's seconds are its setup, call and teardown
together, as pytest's JUnit report times it); ``total_seconds`` sums the
lanes' own run times and ``test_count`` the tests they reported.

After EACH lane, ``files`` rewrites a per-test-file summary from every
lane report written so far (``lint/durations-files-<suite>.json``), so a
runner killed during a later lane still leaves the finished lanes' files:

    {
      "suite": "unit",
      "lanes": [
        {"name": "parallel", "seconds": 1690.5, "missing": false},
        {"name": "serial", "seconds": null, "missing": true}
      ],
      "files": [
        {"file": "tests/unit/test_x.py", "tests": 41, "seconds": 73.218},
        ...
      ],
      "seconds_total": 1731.75
    }

``lanes`` lists every planned lane in run order with its report's own
``testsuite`` time; a lane with no readable report yet (not run,
interrupted or crashed -- pytest writes the report only at session end) is
``missing``. ``files`` holds one entry per test file, slowest first: its
test count and the sum of its tests' times (setup, call and teardown, so a
module fixture counts in its file). A test's file is read from its JUnit
``classname`` (``tests.unit.test_x.TestY`` -> ``tests/unit/test_x.py``):
trailing segments that start with an upper-case letter are classes, as
pytest's default ``python_classes = Test*`` makes them. ``files`` is
bounded -- at most :data:`FILES_LIMIT` entries and a file under
:data:`FILES_MAX_BYTES` -- and when entries were left out a final
``"cut": N`` says how many. ``seconds_total`` sums every file, cut ones
included, so it equals the testcase times of the lanes' reports. A lane's
``seconds`` is its wall time including collection, so it is not compared
with ``seconds_total`` (an xdist lane's testcase times add up worker time).

This is informational only: recording never changes a runner's exit code,
never gates anything and never files a bug. A lane that wrote no report
(it crashed, or collected nothing) is skipped; with no readable report at
all, ``record`` writes nothing and says so, while ``files`` still writes
its summary naming every lane as missing.

The planner (gated_runner_lanes.py) imports :func:`lane_args` and
:func:`lane_report_path` so the options, the thresholds and the report
names are stated once, here.

CLI
---
    python3 gated_runner_durations.py record --suite unit|integration \\
        --out FILE [LANE_XML ...]
    python3 gated_runner_durations.py files --suite unit|integration \\
        --out FILE --reports-dir DIR [LANE_NAME ...]

``files`` reads lane LANE_NAME's report at ``DIR/<suite>-<LANE_NAME>.xml``.
Each prints one narration line. Exits 0 whether or not a file was written;
2 on a usage error (argparse).
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence

#: How many of the slowest tests are listed (pytest --durations).
DURATIONS_LIMIT = 25
#: The shortest duration, in seconds, worth listing (pytest --durations-min).
DURATIONS_MIN_SECONDS = 1.0
#: The most test files the per-file summary lists.
FILES_LIMIT = 2000
#: The per-file summary stays under this many bytes.
FILES_MAX_BYTES = 256 * 1024


def lane_report_path(durations_dir: str | pathlib.Path, suite: str, lane_name: str) -> str:
    """Where lane *lane_name* of *suite* writes its JUnit report."""
    return f"{durations_dir}/{suite}-{lane_name}.xml"


def lane_args(xml_path: str) -> list[str]:
    """The pytest options a certification lane carries to be recorded."""
    return [
        f"--durations={DURATIONS_LIMIT}",
        f"--durations-min={DURATIONS_MIN_SECONDS}",
        f"--junitxml={xml_path}",
    ]


def _float(text: str | None) -> float:
    try:
        return float(text or 0)
    except ValueError:
        return 0.0


def _int(text: str | None) -> int:
    try:
        return int(text or 0)
    except ValueError:
        return 0


def _suites(root: ET.Element) -> list[ET.Element]:
    """The <testsuite> elements of a JUnit report, whatever its root."""
    if root.tag == "testsuite":
        return [root]
    return list(root.iter("testsuite"))


def summarize(xml_paths: Iterable[str | pathlib.Path], suite: str) -> dict | None:
    """Merge the lanes' JUnit reports into the durations record.

    Returns None when no report could be read.
    """
    entries: list[tuple[float, str]] = []
    total_seconds = 0.0
    test_count = 0
    read_any = False
    for path in xml_paths:
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            continue
        read_any = True
        for testsuite in _suites(root):
            total_seconds += _float(testsuite.get("time"))
            test_count += _int(testsuite.get("tests"))
            for case in testsuite.iter("testcase"):
                seconds = _float(case.get("time"))
                if seconds < DURATIONS_MIN_SECONDS:
                    continue
                classname = case.get("classname", "")
                name = case.get("name", "")
                entries.append((seconds, f"{classname}::{name}" if classname else name))
    if not read_any:
        return None
    entries.sort(key=lambda entry: (-entry[0], entry[1]))
    return {
        "suite": suite,
        "limit": DURATIONS_LIMIT,
        "min_seconds": DURATIONS_MIN_SECONDS,
        "tests": [{"test": test, "seconds": round(seconds, 3)} for seconds, test in entries[:DURATIONS_LIMIT]],
        "total_seconds": round(total_seconds, 3),
        "test_count": test_count,
    }


def _test_file(case: ET.Element) -> str:
    """The test file a JUnit <testcase> belongs to, as ``tests/<...>.py``.

    pytest builds ``classname`` from the node ID: the file path with ``/``
    as ``.`` and no ``.py``, then any class names. A collection error has
    no classname and carries the dotted file path as its ``name``.
    """
    dotted = case.get("classname") or case.get("name") or ""
    parts = dotted.split(".")
    while len(parts) > 1 and parts[-1][:1].isupper():
        parts.pop()
    return "/".join(parts) + ".py"


def summarize_files(lanes: Iterable[tuple[str, str | pathlib.Path]], suite: str) -> dict:
    """Merge the lanes' JUnit reports into the per-test-file summary.

    *lanes* is every planned lane as ``(name, report path)``, in run order;
    a lane whose report is absent or unreadable is listed as missing.
    """
    lane_entries: list[dict] = []
    per_file: dict[str, list] = {}
    for name, path in lanes:
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            lane_entries.append({"name": name, "seconds": None, "missing": True})
            continue
        lane_seconds = 0.0
        for testsuite in _suites(root):
            lane_seconds += _float(testsuite.get("time"))
            for case in testsuite.iter("testcase"):
                totals = per_file.setdefault(_test_file(case), [0, 0.0])
                totals[0] += 1
                totals[1] += _float(case.get("time"))
        lane_entries.append({"name": name, "seconds": round(lane_seconds, 3), "missing": False})
    ranked = sorted(per_file.items(), key=lambda item: (-item[1][1], item[0]))
    files = [{"file": file, "tests": tests, "seconds": round(seconds, 3)} for file, (tests, seconds) in ranked]
    summary: dict = {
        "suite": suite,
        "lanes": lane_entries,
        "files": [],
        "seconds_total": round(sum((seconds for _, seconds in per_file.values()), 0.0), 3),
    }
    # The bound: what the summary costs without any file entry, plus one
    # line per entry kept, stays under FILES_MAX_BYTES (64 bytes cover the
    # list brackets and a "cut" key).
    budget = FILES_MAX_BYTES - len(_render(summary).encode("utf-8")) - 64
    kept = 0
    for entry in files[:FILES_LIMIT]:
        cost = len(json.dumps(entry).encode("utf-8")) + 6
        if cost > budget:
            break
        budget -= cost
        kept += 1
    summary["files"] = files[:kept]
    if kept < len(files):
        summary["cut"] = len(files) - kept
    return summary


def _render(summary: dict) -> str:
    """JSON text for a summary: one line per key, and per list item."""
    parts = []
    for key, value in summary.items():
        if isinstance(value, list) and value:
            items = ",\n".join(f"    {json.dumps(item)}" for item in value)
            rendered = f"[\n{items}\n  ]"
        else:
            rendered = json.dumps(value)
        parts.append(f"  {json.dumps(key)}: {rendered}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def _write_atomically(out: str | pathlib.Path, text: str) -> pathlib.Path:
    """Write *text* to *out* through a staging file, so a reader never sees half of it."""
    out_path = pathlib.Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    staging = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    staging.write_text(text, encoding="utf-8")
    os.replace(staging, out_path)
    return out_path


def record_files(
    suite: str, out: str | pathlib.Path, reports_dir: str | pathlib.Path, lane_names: Sequence[str]
) -> str:
    """Write the per-test-file summary for *suite* to *out*; return a narration line."""
    lanes = [(name, lane_report_path(reports_dir, suite, name)) for name in lane_names]
    summary = summarize_files(lanes, suite)
    out_path = _write_atomically(out, _render(summary))
    reported = sum(1 for lane in summary["lanes"] if not lane["missing"])
    cut = f", {summary['cut']} more left out" if "cut" in summary else ""
    return (
        f"[durations] {suite}: {len(summary['files'])} test file(s){cut} in {summary['seconds_total']}s "
        f"from {reported} of {len(summary['lanes'])} lane(s); per-file summary written to {out_path} "
        "(informational only)."
    )


def record(suite: str, out: str | pathlib.Path, xml_paths: Sequence[str | pathlib.Path]) -> str:
    """Write the durations record for *suite* to *out*; return a narration line."""
    summary = summarize(xml_paths, suite)
    if summary is None:
        return (
            f"[durations] {suite}: no lane wrote a readable timing report; "
            "no durations file this run (informational only)."
        )
    out_path = _write_atomically(out, json.dumps(summary, indent=2) + "\n")
    return (
        f"[durations] {suite}: {len(summary['tests'])} test(s) took at least "
        f"{DURATIONS_MIN_SECONDS}s of {summary['test_count']} in {summary['total_seconds']}s; "
        f"slowest list written to {out_path} (informational only)."
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gated_runner_durations.py",
        description="Record a certification run's slowest tests from its lanes' JUnit reports.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    rec = sub.add_parser(
        "record",
        help="merge lane reports into durations-<suite>.json",
        description=(
            "Merge the lanes' JUnit XML reports into one JSON record of the "
            f"slowest tests (at most {DURATIONS_LIMIT}, each at least "
            f"{DURATIONS_MIN_SECONDS}s), the total run time and the test count."
        ),
    )
    rec.add_argument("--suite", required=True, choices=("unit", "integration"), help="the suite the run certified")
    rec.add_argument(
        "--out", required=True, metavar="FILE", help="the JSON file to write (lint/durations-<suite>.json)"
    )
    rec.add_argument(
        "lane_xml", nargs="*", metavar="LANE_XML", help="a lane's --junitxml report; unreadable ones are skipped"
    )
    per_file = sub.add_parser(
        "files",
        help="merge lane reports into durations-files-<suite>.json",
        description=(
            "Merge the lanes' JUnit XML reports into one JSON summary of every test file "
            f"(test count and seconds, slowest first, at most {FILES_LIMIT} entries), "
            "the lanes' times and the seconds total. A lane without a readable report is named as missing."
        ),
    )
    per_file.add_argument("--suite", required=True, choices=("unit", "integration"), help="the suite the run certified")
    per_file.add_argument(
        "--out", required=True, metavar="FILE", help="the JSON file to write (lint/durations-files-<suite>.json)"
    )
    per_file.add_argument(
        "--reports-dir", required=True, metavar="DIR", help="the directory the lanes write <suite>-<lane>.xml into"
    )
    per_file.add_argument("lane_names", nargs="*", metavar="LANE_NAME", help="every planned lane, in run order")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the durations CLI: ``record ...`` or ``files ...`` (module docstring).

    Prints one narration line. Exits 0 whether or not a file was written;
    2 on a usage error (argparse).
    """
    args = _build_parser().parse_args(argv)
    if args.command == "files":
        print(record_files(args.suite, args.out, args.reports_dir, args.lane_names))
    else:
        print(record(args.suite, args.out, args.lane_xml))
    return 0


if __name__ == "__main__":
    sys.exit(main())
