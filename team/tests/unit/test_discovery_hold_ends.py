"""
test_discovery_hold_ends.py
===========================
Unit tests for team/scripts/lib/discovery_hold_ends.sh, discovery's report
of when each time-bound hold-back it met ends:

  - _disc_note_hold_end appends "<end>\\t<what>" to DISCOVERY_HOLD_ENDS_FILE,
    one line per call, folding tabs and newlines in <what> to spaces, and
    writes nothing anywhere -- not stdout, not stderr -- when the variable is
    unset or empty, or the file cannot be written.
  - _disc_age_bound_end echoes 00:00 UTC on the day max_age_days + 1 days
    after a bug's date: the first moment its age in whole days (the rule
    pgai_agent_kanban.discovery.items bug_ages applies) is more than the
    bound; it returns 1 for a date or a bound it cannot read.

The bash functions run as production code via subprocess.
"""

from __future__ import annotations

import datetime
import pathlib
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.discovery import items  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402

_HOLD_ENDS = _TEAM_DIR / "scripts" / "lib" / "discovery_hold_ends.sh"


def _run(tmp_path: pathlib.Path, body: str, report: str | None = None) -> subprocess.CompletedProcess:
    extra = {} if report is None else {"DISCOVERY_HOLD_ENDS_FILE": report}
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nsource "{_HOLD_ENDS}"\n{body}', "hold-ends", str(tmp_path)],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=extra),
        cwd=str(tmp_path),
        timeout=60,
    )


def _utc_midnight(day: datetime.date) -> int:
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.UTC).timestamp())


class TestNoteHoldEnd:
    def test_each_call_appends_one_line_and_prints_nothing(self, tmp_path: pathlib.Path) -> None:
        report = tmp_path / "holds"
        report.write_text("", encoding="utf-8")
        result = _run(
            tmp_path,
            '_disc_note_hold_end 1700000180 "the settle window of BUG-0001-a.md"\n'
            "_disc_note_hold_end unknown $'two\\tparts\\nand a line'\n",
            str(report),
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "" and result.stderr == ""
        assert report.read_text(encoding="utf-8") == (
            "1700000180\tthe settle window of BUG-0001-a.md\nunknown\ttwo parts and a line\n"
        )

    @pytest.mark.parametrize("report", [None, ""], ids=["unset", "empty"])
    def test_without_a_report_file_nothing_is_written(self, tmp_path: pathlib.Path, report: str | None) -> None:
        work = tmp_path / "work"
        work.mkdir()
        result = _run(work, 'cd "$1"\n_disc_note_hold_end 1700000180 "x"\necho rc=$?\n', report)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "rc=0\n" and result.stderr == ""
        assert [p.name for p in work.iterdir() if p.name != "home"] == [], "a report was written with no file named"

    def test_an_unwritable_report_is_ignored_silently(self, tmp_path: pathlib.Path) -> None:
        result = _run(tmp_path, '_disc_note_hold_end 1 "x"\necho rc=$?\n', str(tmp_path / "missing-dir" / "holds"))
        assert result.returncode == 0, result.stderr
        assert result.stdout == "rc=0\n" and result.stderr == ""


class TestAgeBoundEnd:
    @pytest.mark.parametrize(
        "raw, max_age, day, after",
        [
            pytest.param("2026-03-04", "5", datetime.date(2026, 3, 4), 6, id="date"),
            pytest.param("  2026-03-04T23:59:00+05:00 ", "0", datetime.date(2026, 3, 4), 1, id="iso-timestamp"),
            pytest.param("2024-02-28", "1", datetime.date(2024, 2, 28), 2, id="leap-day"),
            pytest.param("2026-12-31", "007", datetime.date(2026, 12, 31), 8, id="leading-zero-bound"),
        ],
    )
    def test_the_end_is_midnight_utc_after_the_bound(
        self, tmp_path: pathlib.Path, raw: str, max_age: str, day: datetime.date, after: int
    ) -> None:
        result = _run(tmp_path, f'_disc_age_bound_end "{raw}" "{max_age}"\n')
        assert result.returncode == 0, result.stderr
        end = int(result.stdout)
        assert end == _utc_midnight(day + datetime.timedelta(days=after))
        # The same instant through bug_ages' own rule: one second earlier the
        # bug is exactly at the bound, at the end it is over it.
        before = datetime.datetime.fromtimestamp(end - 1, datetime.UTC).date()
        at = datetime.datetime.fromtimestamp(end, datetime.UTC).date()
        bug = tmp_path / "BUG-9001-b.md"
        bug.write_text(f"**Date:** {raw}\n", encoding="utf-8")
        assert items.bug_ages([str(bug)], today=before)[0][1] == int(max_age, 10)
        assert items.bug_ages([str(bug)], today=at)[0][1] == int(max_age, 10) + 1

    @pytest.mark.parametrize(
        "raw, max_age",
        [
            pytest.param("", "5", id="empty-date"),
            pytest.param("YYYY-MM-DD", "5", id="placeholder"),
            pytest.param("2026-02-30", "5", id="not-a-calendar-date"),
            pytest.param("2026-03-04", "", id="empty-bound"),
            pytest.param("2026-03-04", "five", id="word-bound"),
        ],
    )
    def test_an_unreadable_date_or_bound_returns_1(self, tmp_path: pathlib.Path, raw: str, max_age: str) -> None:
        result = _run(tmp_path, f'if _disc_age_bound_end "{raw}" "{max_age}"; then echo ok; else echo rc=$?; fi\n')
        assert result.returncode == 0, result.stderr
        assert result.stdout == "rc=1\n"
