"""
test_queue_scan.py
==================
``pgai_agent_kanban.lib.queue_scan``: the wake's queue scans outside the ops
package, and the ``snapshot`` verb that runs all of them in one start.

Covered behaviour:

  * the ops facade and ``ops.write`` give the very functions this module
    defines, and ``except pgai_agent_kanban.ops.IoError`` catches what a
    scan raises (one class, not a copy);
  * importing the module, and running ``snapshot`` under ``-X importtime``,
    loads no ``pgai_agent_kanban.ops`` module and at most 8 package
    modules; importing ``overwatch.block_storm`` loads no ops module either;
  * every snapshot section -- exit status, stdout and stderr -- is
    byte-identical to the separate ``ops scan_queue`` or
    ``lib.queue_task_id_scan`` call it reproduces, on a queue holding every
    marker, the ``[]`` alias, dashless lines, missing and non-UTF-8 status
    files and malformed ids, and on a missing queue file;
  * a queue file that is not UTF-8 gives the separate calls' exit statuses,
    every section byte-identical: the scans refuse it (status 4) and the id
    gate reads it as unreadable (status 0, nothing printed);
  * the frame is four NUL-terminated fields per section, in
    ``SNAPSHOT_SECTIONS`` order; a bad command line exits 1 with one stderr
    line and nothing on stdout.

The canonical pattern is read from task_ids.sh's kanban_task_id_pattern, the
one the wake passes. Subprocesses run with an environment built from an
explicit set and a throwaway HOME under tmp_path.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban import ops
from pgai_agent_kanban.lib import queue_scan
from pgai_agent_kanban.ops import write as ops_write
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.test_queue_task_id_scan import NON_UTF8_QUEUE

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TASK_IDS = _TEAM_DIR / "scripts" / "lib" / "task_ids.sh"

_STATUS = "## Task\n{key}\n\n## State\n{state}\n\n## Summary\nx\n"


@pytest.fixture(scope="module")
def canonical_pattern() -> str:
    result = subprocess.run(
        ["bash", "-c", f"source '{_TASK_IDS}'; kanban_task_id_pattern"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip(), result.stderr
    return result.stdout.strip()


def _python(tmp_path: pathlib.Path, *argv: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR)})
    return subprocess.run(
        [sys.executable, *argv],
        capture_output=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def _key(n: int) -> str:
    return f"CODER-20260101-{n:03d}-snap"


def _queue_tree(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A queue with every marker, the alias, dashless lines, bad ids and bad status files."""
    tasks = tmp_path / "tasks"
    rows: list[tuple[str, str | bytes | None]] = [
        ("- [ ]", "BACKLOG"),
        ("- [ ]", "WAITING"),
        ("- []", "WAITING"),
        ("- []", "BACKLOG"),
        ("[ ]", "backlog"),
        ("- [W]", "BACKLOG"),
        ("- [A]", "WORKING"),
        ("- [A]", None),
        ("- [B]", "BLOCKED"),
        ("- [B]", "DONE"),
        ("-  [ B ]", "**BLOCKED**"),
        ("- [W]", "WONT-DO"),
        ("- [x]", "DONE"),
        ("- [ ]", None),
        ("- [ ]", "BACKLOG (requeued)"),
        ("- [B]", b"## State\nBLOCKED \xff\xfe\n"),
        ("- [ ]", b"## State\n\xc3\x28\n"),
        ("- [Q]", "BACKLOG"),
    ]
    lines = ["# Coder Backlog", "", "## Queue", ""]
    for n, (marker, state) in enumerate(rows, start=1):
        lines.append(f"{marker} {_key(n)} — row {n}")
        if state is None:
            continue
        status = tasks / _key(n) / "status.md"
        status.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(state, bytes):
            status.write_bytes(state)
        else:
            status.write_text(_STATUS.format(key=_key(n), state=state), encoding="utf-8")
    lines += [
        "- [ ] ../escape",
        "- [] bad.id alias",
        "  [B] a.b blocked",
        "- [W] Upper_Slug-20261018-001",
        "- [A] ..",
        "- [x] done.bad",
        "- [ ] CLAUDE-PM-20260101-001-legacy-form",
        "",
    ]
    queue = tmp_path / "coder_backlog.md"
    queue.write_text("\n".join(lines), encoding="utf-8")
    return queue, tasks


def _separate_call(tmp_path, kind: str, extra: tuple[str, ...], queue, tasks, pattern) -> tuple[int, bytes, bytes]:
    if kind == "scan":
        result = _python(tmp_path, "-m", "pgai_agent_kanban.ops", "scan_queue", str(queue), str(tasks), pattern, *extra)
    else:
        result = _python(tmp_path, "-m", "pgai_agent_kanban.lib.queue_task_id_scan", "--", str(queue), extra[0], pattern)
    return result.returncode, result.stdout.replace(b"\0", b""), result.stderr.replace(b"\0", b"")


def _snapshot(tmp_path, queue, tasks, pattern) -> list[tuple[str, int, bytes, bytes]]:
    result = _python(tmp_path, "-m", "pgai_agent_kanban.lib.queue_scan", "snapshot", str(queue), str(tasks), pattern)
    assert (result.returncode, result.stderr) == (0, b""), result.stderr.decode(errors="replace")
    fields = result.stdout.split(b"\0")
    assert fields[-1] == b"" and len(fields) - 1 == 4 * len(queue_scan.SNAPSHOT_SECTIONS), fields
    return [
        (fields[i].decode(), int(fields[i + 1]), fields[i + 2], fields[i + 3]) for i in range(0, len(fields) - 1, 4)
    ]


# ---------------------------------------------------------------------------
# One implementation, one error class
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["scan_queue", "parse_scan_rule", "bracket_marker", "CANONICAL_MARKERS"])
def test_ops_facade_and_ops_write_give_the_queue_scan_names(name: str) -> None:
    assert getattr(ops, name) is getattr(queue_scan, name)
    assert getattr(ops_write, name) is getattr(queue_scan, name)


def test_ops_io_error_catches_what_a_scan_raises(tmp_path: pathlib.Path) -> None:
    assert queue_scan.IoError is ops.IoError and queue_scan.OpsError is ops.OpsError
    with pytest.raises(ops.IoError) as caught:
        queue_scan.scan_queue(tmp_path / "absent.md", tmp_path, [queue_scan.parse_scan_rule("W=*")])
    assert ops.errors.cli_exit_code(caught.value) == 4
    with pytest.raises(ops.OpsError):
        queue_scan.parse_scan_rule("Q=*")


# ---------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", ["pgai_agent_kanban.lib.queue_scan", "pgai_agent_kanban.overwatch.block_storm"])
def test_import_loads_no_ops_module(tmp_path: pathlib.Path, module: str) -> None:
    code = f"import sys, {module}; print(sorted(m for m in sys.modules if m.startswith('pgai_agent_kanban.ops')))"
    result = _python(tmp_path, "-c", code)
    assert (result.returncode, result.stdout) == (0, b"[]\n"), result.stderr.decode(errors="replace")


def test_snapshot_imports_at_most_eight_package_modules(tmp_path: pathlib.Path, canonical_pattern: str) -> None:
    queue, tasks = _queue_tree(tmp_path)
    snapshot = ("-m", "pgai_agent_kanban.lib.queue_scan", "snapshot", str(queue), str(tasks), canonical_pattern)
    result = _python(tmp_path, "-X", "importtime", *snapshot)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    lines = result.stderr.decode().splitlines()
    imported = [line.rsplit("|", 1)[-1].strip() for line in lines if line.startswith("import time:")]
    package_modules = [name for name in imported if name.split(".")[0] == "pgai_agent_kanban"]
    assert not [name for name in package_modules if name.startswith("pgai_agent_kanban.ops")], package_modules
    assert len(package_modules) <= 8, package_modules


# ---------------------------------------------------------------------------
# Snapshot parity, section by section
# ---------------------------------------------------------------------------


def test_every_snapshot_section_matches_its_separate_call(tmp_path: pathlib.Path, canonical_pattern: str) -> None:
    queue, tasks = _queue_tree(tmp_path)
    sections = _snapshot(tmp_path, queue, tasks, canonical_pattern)

    assert [name for name, *_ in sections] == [name for name, _, _ in queue_scan.SNAPSHOT_SECTIONS]
    for (name, status, out, err), (_, kind, extra) in zip(sections, queue_scan.SNAPSHOT_SECTIONS, strict=True):
        assert (status, out, err) == _separate_call(tmp_path, kind, extra, queue, tasks, canonical_pattern), name
    by_name = {name: (status, out, err) for name, status, out, err in sections}
    # The fixture reaches every path: served keys, narration, malformed lines.
    assert by_name["pending"][1] == f"{_key(1)}\n".encode()
    assert by_name["active"][1].split() == [_key(n).encode() for n in (7, 8, 10, 12)]
    assert b"WARNING: skipped " + _key(16).encode() in by_name["blocked"][2]
    assert b"WARNING: skipped " + _key(17).encode() in by_name["waiting"][2]
    assert by_name["malformed-pending"][1].count(b"\n") == 3
    assert by_name["malformed-active"][1] == b"27\t- [A] ..\n"


def test_missing_queue_file_sections_match_their_separate_calls(tmp_path: pathlib.Path, canonical_pattern) -> None:
    queue, tasks = tmp_path / "absent_backlog.md", tmp_path / "tasks"
    sections = _snapshot(tmp_path, queue, tasks, canonical_pattern)

    for (name, status, out, err), (_, kind, extra) in zip(sections, queue_scan.SNAPSHOT_SECTIONS, strict=True):
        assert (status, out, err) == _separate_call(tmp_path, kind, extra, queue, tasks, canonical_pattern), name
        assert status == (4 if kind == "scan" else 0), name


@pytest.mark.parametrize("whole_file", [False, True], ids=["bad-line-appended-to-the-tree", "non-utf8-fixture"])
def test_undecodable_queue_file_keeps_the_separate_exit_statuses(
    tmp_path: pathlib.Path, canonical_pattern, whole_file: bool
) -> None:
    queue, tasks = _queue_tree(tmp_path)
    if whole_file:
        queue.write_bytes(NON_UTF8_QUEUE)
    else:
        queue.write_bytes(queue.read_bytes() + b"- [ ] \xff\xfe broken\n")
    sections = _snapshot(tmp_path, queue, tasks, canonical_pattern)

    for (name, status, out, err), (_, kind, extra) in zip(sections, queue_scan.SNAPSHOT_SECTIONS, strict=True):
        separate = _separate_call(tmp_path, kind, extra, queue, tasks, canonical_pattern)
        if kind == "scan":
            assert (status, out, err) == separate, name
        else:
            # The id gate reads an undecodable file as unreadable: status 0, nothing printed, no traceback.
            assert (status, out) == separate[:2], name
            assert err.startswith(b"Traceback") == separate[2].startswith(b"Traceback"), name
            assert (status, out, err) == separate == (0, b"", b""), name


@pytest.mark.parametrize(
    "argv",
    [(), ("snapshot",), ("snapshot", "q", "t"), ("snapshot", "q", "t", "p", "extra"), ("scan", "q", "t", "p")],
    ids=["none", "verb-only", "too-few", "too-many", "unknown-verb"],
)
def test_bad_command_line_exits_one_with_one_line(tmp_path: pathlib.Path, argv: tuple[str, ...]) -> None:
    result = _python(tmp_path, "-m", "pgai_agent_kanban.lib.queue_scan", *argv)
    assert (result.returncode, result.stdout) == (1, b"")
    assert result.stderr.count(b"\n") == 1 and b"snapshot QUEUE TASKS_ROOT ID_PATTERN" in result.stderr


def test_snapshot_output_drops_nul_inside_a_field() -> None:
    framed = queue_scan.snapshot_output([("pending", 0, "a\0b\n", ""), ("waiting", 4, "", "e\n")])
    assert framed == "pending\x000\x00ab\n\x00\x00waiting\x004\x00\x00e\n\x00"
