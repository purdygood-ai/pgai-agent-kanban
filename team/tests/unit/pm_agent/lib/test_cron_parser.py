"""pm-agent/lib/cron_parser.py: which crontab lines the dashboard's schedule reads as one root's kanban jobs."""

from __future__ import annotations

import datetime
import pathlib

import pytest

from pgai_agent_kanban.lib.cron_parser_loader import load_cron_parser

cron_parser = load_cron_parser(pathlib.Path(__file__).resolve().parents[4] / "pm-agent" / "lib" / "cron_parser.py")

# A Monday, 10:00:00: a "30 * * * *" line fires in 30 minutes, a Sunday-only line is weekly.
MONDAY_TEN = datetime.datetime(2026, 1, 5, 10, 0, 0)


@pytest.mark.rule("WAKE-15")
def test_a_job_that_changes_into_its_folder_first_is_read_with_its_own_time() -> None:
    crontab = (
        "30 * * * * cd /srv/kanban && bash scripts/wake-batch.sh --agent=coder\n"
        "0 4 * * 0 cd /srv/kanban; ./scripts/cleanup/cleanup.sh\n"
    )

    assert cron_parser.next_firings(crontab, now=MONDAY_TEN) == {"coder": 1800, "cleanup": "Sun 4am"}


@pytest.mark.rule("WAKE-15")
def test_only_the_roots_own_job_lines_are_kept_and_every_other_line_stays_as_written(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "kanban"
    other = tmp_path / "other"
    kept = [
        "# the owner's notes\n",
        "MAILTO=''\n",
        f"*/12 * * * * cd {root} && bash scripts/wake-batch.sh --agent=coder\n",
        f"0 1 * * * ls {root}/scripts > /dev/null\n",
    ]
    dropped = [
        f"*/12 * * * * cd {other} && bash scripts/wake-batch.sh --agent=pm\n",
        "*/12 * * * * scripts/wake-batch.sh --agent=tester\n",
        f'0 4 * * 0 "{other}/scripts/cleanup/cleanup.sh"\n',
    ]

    shown = cron_parser.lines_for_root("".join(kept[:2] + dropped[:1] + kept[2:] + dropped[1:]), root)

    assert shown == "".join(kept)
    assert list(cron_parser.next_firings(shown)) == ["coder"]
