"""Tests of scripts/lib/sentinel_leak_check.sh: which changes to the live HALT files a test run answers for."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

OTHER_FILE = "sha-of-other-bytes"
CHAIN_HALT = "# HALT\n# halt-writer: cm-release\n# halt-reason: squash conflict\n"
# Sources the library as a runner does; the check's differences go to a file of their own.
_CHECK = """set -euo pipefail
source scripts/lib/sentinel_leak_check.sh
rc=0
pgai_sentinel_leak_check "$LIVE" "$SNAPSHOT" || rc=$?
printf '%s\\n' "${PGAI_SENTINEL_LEAKS_FOUND[@]}" > "$SNAPSHOT.differences"
exit "$rc"
"""


class LiveRoot:
    """A kanban root with one project, compared with a snapshot taken at the fixed clock's time."""

    def __init__(self, tmp_path: Path, epoch: int) -> None:
        self._tmp_path = tmp_path
        self._epoch = epoch
        self._snapshot = tmp_path / "before"
        self.root = tmp_path / "kanban"
        (self.root / "projects/demo").mkdir(parents=True)
        (self.root / "logs").mkdir()

    def write(self, name: str, text: str | None) -> None:
        """Give the file *name* this *text*; None removes it."""
        if text is None:
            (self.root / name).unlink()
        else:
            (self.root / name).write_text(text, encoding="utf-8")

    def record(self, name: str, *, seconds: int = 5, test: str = "-", sha256: str = OTHER_FILE) -> None:
        """Log a write of *name*, *seconds* after the snapshot, in the form the library's header gives."""
        fields = {
            "epoch": self._epoch + seconds,
            "op": "halt",
            "path": self.root / name,
            "sha256": sha256,
            "pid": 4242,
            "test": test,
        }
        with (self.root / "logs/sentinel-writes.log").open("a", encoding="utf-8") as log:
            log.write("\t".join(f"{key}={value}" for key, value in fields.items()) + "\n")

    def _bash(self, script: str):
        names = {"LIVE": str(self.root), "SNAPSHOT": str(self._snapshot)}
        return run_bash(self._tmp_path, script, base_env=build_scrubbed_env(home_dir=self._tmp_path, extra_env=names))

    def snapshot(self) -> None:
        script = 'source scripts/lib/sentinel_leak_check.sh && pgai_sentinel_snapshot "$LIVE" > "$SNAPSHOT"'
        assert self._bash(script).returncode == 0
        os.utime(self._snapshot, (self._epoch, self._epoch))

    def check(self) -> tuple[int, dict[str, tuple[str, str]]]:
        """The check's exit status, and each difference it holds the suite to: file -> (kind, note)."""
        done = self._bash(_CHECK)
        lines = Path(f"{self._snapshot}.differences").read_text(encoding="utf-8").splitlines()
        found = {}
        for kind, path, note in (line.split("\t") for line in lines if line):
            found[str(Path(path).relative_to(self.root))] = (kind, note)
        return done.returncode, found


@pytest.fixture
def live(tmp_path: Path, fixed_clock) -> LiveRoot:
    return LiveRoot(tmp_path, fixed_clock.epoch)


@pytest.mark.rule("TEST-10")
def test_a_halt_file_with_other_content_is_a_difference_and_one_as_it_was_is_not(live):
    names = ("HALT", "HALT-AFTER", "DEFER-LOW-BUGS")
    for name in names:
        live.write(name, "as the operator left it\n")
        live.write(f"projects/demo/{name}", "as the operator left it\n")
    live.snapshot()
    for name in names:
        live.write(name, "as the operator left it\n")
        live.write(f"projects/demo/{name}", "other\n")
    status, found = live.check()
    assert status == 1
    assert found == {f"projects/demo/{name}": ("changed", "") for name in names}


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    ("before", "after", "sha256"),
    [
        pytest.param(None, "", OTHER_FILE, id="added"),
        pytest.param("rc\n", "rc:v1.2.3\n", OTHER_FILE, id="changed"),
        pytest.param("rc\n", None, "absent", id="removed"),
    ],
)
def test_a_change_an_operator_or_agent_recorded_during_the_run_is_not_the_suites(live, before, after, sha256):
    name = "projects/demo/HALT-AFTER"
    if before is not None:
        live.write(name, before)
    live.snapshot()
    live.write(name, after)
    live.record(name, sha256=sha256)
    assert live.check() == (0, {})


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"seconds": -5}, id="written-before-the-snapshot"),
        pytest.param({"sha256": "absent"}, id="of-a-removal"),
    ],
)
def test_a_record_that_does_not_explain_the_change_leaves_it_the_suites(live, record):
    live.snapshot()
    live.write("HALT", "")
    live.record("HALT", **record)
    assert live.check() == (1, {"HALT": ("added", "")})


@pytest.mark.rule("TEST-10")
def test_a_change_a_test_recorded_is_the_suites_and_names_the_test(live):
    live.snapshot()
    live.write("HALT", CHAIN_HALT)
    live.record("HALT", test="tests/unit/test_a.py::test_halts")
    status, found = live.check()
    assert status == 1
    kind, note = found["HALT"]
    assert kind == "added"
    assert "tests/unit/test_a.py::test_halts" in note


@pytest.mark.rule("TEST-10")
def test_only_a_projects_halt_that_names_a_chain_writer_needs_no_record(live):
    (live.root / "projects/other").mkdir()
    live.snapshot()
    live.write("projects/demo/HALT", CHAIN_HALT)
    live.write("projects/other/HALT", "stop\n")
    live.write("HALT", CHAIN_HALT)
    assert live.check() == (1, {"projects/other/HALT": ("added", ""), "HALT": ("added", "")})
