"""
test_schedule_text.py
=====================
Unit tests for team/pgai_agent_kanban/dashboard/schedule_text.py: the
schedule text the dashboard's schedule readers parse.

  - A crontab that schedules a kanban entry of this root is the answer,
    whatever pseudocron.cfg holds.
  - Another install's kanban lines (its managed block, its bare or quoted
    paths) do not count: this root's pseudocron schedule shows, or none.
  - A crontab with no kanban entry (empty, or only other jobs) gives way to
    the kanban root's pseudocron.cfg, written as crontab lines the cron
    parser reads back as the same roster.
  - With no pseudocron.cfg the crontab text is returned unchanged.
  - The CLI reads the crontab on stdin and prints the answer.

Every kanban root is a directory under tmp_path; no crontab is read.
"""

from __future__ import annotations

import pathlib
import shlex
import subprocess
import sys

from pgai_agent_kanban.dashboard.schedule_text import schedule_text
from pgai_agent_kanban.lib.cron_parser_loader import load_cron_parser

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_CRON_PARSER = _TEAM_DIR / "pm-agent" / "lib" / "cron_parser.py"
_MODULE = _TEAM_DIR / "pgai_agent_kanban" / "dashboard" / "schedule_text.py"

_PSEUDOCRON_CFG = """\
# Tier: small
0  scripts/wake-batch.sh --agent=pm    --sleep=0 >> logs/cron-pm.log 2>&1
30 scripts/wake-batch.sh --agent=pm    --sleep=0 >> logs/cron-pm.log 2>&1
2  scripts/wake-batch.sh --agent=tester --sleep=0 >> logs/cron-tester.log 2>&1
"""

_KANBAN_JOB = "*/5 * * * * $KANBAN_ROOT/scripts/wake-batch.sh --agent=coder --sleep=0\n"


def _root_with_pseudocron(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanroot"
    root.mkdir()
    (root / "pseudocron.cfg").write_text(_PSEUDOCRON_CFG, encoding="utf-8")
    return root


def test_a_crontab_with_a_kanban_entry_is_the_schedule(tmp_path: pathlib.Path) -> None:
    root = _root_with_pseudocron(tmp_path)
    crontab = f"KANBAN_ROOT={root}\n" + _KANBAN_JOB

    assert schedule_text(crontab, root, _CRON_PARSER) == crontab


def test_a_crontab_without_a_kanban_entry_gives_way_to_pseudocron_cfg(tmp_path: pathlib.Path) -> None:
    root = _root_with_pseudocron(tmp_path)

    for crontab in ("", "15 3 * * * /usr/local/bin/backup.sh\n"):
        text = schedule_text(crontab, root, _CRON_PARSER)

        assert text.splitlines() == [
            f"0,30 * * * * {root}/scripts/wake-batch.sh --agent=pm    --sleep=0 >> logs/cron-pm.log 2>&1",
            f"2 * * * * {root}/scripts/wake-batch.sh --agent=tester --sleep=0 >> logs/cron-tester.log 2>&1",
        ]
        assert list(load_cron_parser(_CRON_PARSER).next_firings(text)) == ["pm", "tester"]


def test_without_pseudocron_cfg_the_crontab_is_returned_unchanged(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "kanroot"
    root.mkdir()

    for crontab in ("", "15 3 * * * /usr/local/bin/backup.sh\n"):
        assert schedule_text(crontab, root, _CRON_PARSER) == crontab


def test_cli_reads_the_crontab_on_stdin_and_prints_the_schedule(tmp_path: pathlib.Path) -> None:
    root = _root_with_pseudocron(tmp_path)

    result = subprocess.run(
        [sys.executable, str(_MODULE), str(root), str(_CRON_PARSER)],
        input="",
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"0,30 * * * * {root}/scripts/wake-batch.sh --agent=pm"), result.stdout


# ---------------------------------------------------------------------------
# Only this root's crontab lines count
# ---------------------------------------------------------------------------


def _other_install_crontab(other: pathlib.Path) -> str:
    """Install A's crontab: a managed block for A, and an unmarked A line."""
    return (
        'MAILTO=""\n'
        f"# BEGIN pgai-agent-kanban managed block: {other}\n"
        f"PGAI_AGENT_KANBAN_ROOT_PATH={other}\n"
        f"*/5 * * * * {other}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {other}/logs/cron-pm.log 2>&1\n"
        f"0 4 * * 0 {other}/scripts/cleanup.sh >> {other}/logs/cleanup.log 2>&1\n"
        f"# END pgai-agent-kanban managed block: {other}\n"
        f"*/7 * * * * {other}/scripts/wake-batch.sh --agent=coder\n"
        "15 3 * * * /usr/local/bin/backup.sh\n"
    )


def test_another_installs_crontab_gives_way_to_this_roots_pseudocron_schedule(tmp_path: pathlib.Path) -> None:
    other = tmp_path / "install-a"
    root = _root_with_pseudocron(tmp_path)

    text = schedule_text(_other_install_crontab(other), root, _CRON_PARSER)

    assert sorted(load_cron_parser(_CRON_PARSER).next_firings(text)) == ["pm", "tester"]
    assert str(other) not in text, text


def test_another_installs_crontab_and_no_pseudocron_is_no_schedule(tmp_path: pathlib.Path) -> None:
    other = tmp_path / "install-a"
    root = tmp_path / "install-b"
    root.mkdir()

    text = schedule_text(_other_install_crontab(other), root, _CRON_PARSER)

    assert load_cron_parser(_CRON_PARSER).next_firings(text) == {}
    assert "/usr/local/bin/backup.sh" in text, text


def test_the_install_that_owns_the_crontab_reads_it_unchanged(tmp_path: pathlib.Path) -> None:
    owner = tmp_path / "install-a"
    crontab = _other_install_crontab(owner)

    assert schedule_text(crontab, owner, _CRON_PARSER) == crontab
    assert sorted(load_cron_parser(_CRON_PARSER).next_firings(crontab)) == ["cleanup", "coder", "pm"]


def test_this_roots_lines_count_quoted_or_bare_and_other_roots_lines_do_not(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "my kanban"
    other = tmp_path / "other"
    quoted = shlex.quote(str(root))
    crontab = (
        f"*/5 * * * * {quoted}/scripts/wake-batch.sh --agent=pm\n"
        f"*/5 * * * * '{root}/scripts/wake-batch.sh' --agent=cm\n"
        f"*/5 * * * * {str(root).replace(' ', chr(92) + ' ')}/scripts/wake-batch.sh --agent=writer\n"
        f"*/5 * * * * {other}/scripts/wake-batch.sh --agent=coder\n"
        f"*/5 * * * * '{other}'/scripts/wake-batch.sh --agent=tester\n"
    )

    text = schedule_text(crontab, root, _CRON_PARSER)

    assert sorted(load_cron_parser(_CRON_PARSER).next_firings(text)) == ["cm", "pm", "writer"]


def test_a_root_with_a_space_gets_its_pseudocron_schedule_quoted(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "my kanban"
    root.mkdir()
    (root / "pseudocron.cfg").write_text(_PSEUDOCRON_CFG, encoding="utf-8")

    text = schedule_text("", root, _CRON_PARSER)

    assert text.splitlines()[0].startswith(f"0,30 * * * * {shlex.quote(str(root))}/scripts/wake-batch.sh"), text
    assert sorted(load_cron_parser(_CRON_PARSER).next_firings(text)) == ["pm", "tester"]
