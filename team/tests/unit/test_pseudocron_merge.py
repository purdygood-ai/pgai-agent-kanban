"""
test_pseudocron_merge.py
========================
Unit tests for pgai_agent_kanban.lib.pseudocron_merge, the merge a pseudocron
tier change applies.

Proven here, on small synthetic templates and on the shipped tier templates:

  - The new template's lines are written; a job of the old tier that the new
    one does not carry is dropped and named by dropped_lines.
  - An opt-in the operator enabled -- the template's text, or an edited copy
    writing to the same log -- is printed enabled in the opt-in's place.
  - The operator's own jobs and comments are kept after the template, under
    KEPT_HEADER; a comment of another shipped tier and a "# Tier:" header
    are template text and are not kept.
  - A merge over its own result, and a template merged over itself, change
    nothing.
  - The command line prints the merged file and the dropped lines.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.pseudocron_merge import KEPT_HEADER, dropped_lines, merge_schedule

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TEMPLATES = _TEAM_DIR / "templates" / "install"

_OLD = (
    "# Tier: small\n"
    "# old tier commentary\n"
    "0 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1\n"
    "30 scripts/overwatch-sweep.sh >> logs/cron-overwatch-sweep.log 2>&1\n"
    "# 0 scripts/cleanup/cleanup.sh >> logs/cron-cleanup.log 2>&1\n"
)
_NEW = (
    "# Tier: medium\n"
    "# new tier commentary\n"
    "0 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1\n"
    "2 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1\n"
    "30 scripts/overwatch-sweep.sh >> logs/cron-overwatch-sweep.log 2>&1\n"
    "# 0 scripts/cleanup/cleanup.sh >> logs/cron-cleanup.log 2>&1\n"
)


def _current(*extra: str) -> str:
    """The old tier's file with the cleanup opt-in enabled, plus *extra* lines."""
    text = _OLD.replace("# 0 scripts/cleanup", "0 scripts/cleanup")
    text = text.replace("0 scripts/wake-batch.sh --agent=pm", "5 scripts/wake-batch.sh --agent=pm")
    return text + "".join(f"{line}\n" for line in extra)


def test_the_new_tiers_lines_replace_the_old_tiers_and_the_old_jobs_are_dropped() -> None:
    current = _current()

    merged = merge_schedule(current, _NEW, [_OLD])

    assert "5 scripts/wake-batch.sh" not in merged
    assert merged.startswith(_NEW.split("# 0 scripts/cleanup")[0])
    assert dropped_lines(current, merged) == ["5 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1"]


@pytest.mark.parametrize(
    "enabled",
    [
        "0 scripts/cleanup/cleanup.sh >> logs/cron-cleanup.log 2>&1",
        "15 scripts/cleanup/cleanup.sh --project alpha >> logs/cron-cleanup.log 2>&1",
    ],
    ids=["as-shipped", "edited-same-log"],
)
def test_an_enabled_opt_in_stays_enabled_in_its_place(enabled: str) -> None:
    current = _OLD.replace("# 0 scripts/cleanup/cleanup.sh >> logs/cron-cleanup.log 2>&1", enabled)

    merged = merge_schedule(current, _NEW, [_OLD])

    assert merged.splitlines()[-1] == enabled
    assert "# 0 scripts/cleanup" not in merged
    assert KEPT_HEADER not in merged


def test_the_operators_own_lines_are_kept_after_the_template() -> None:
    current = _current("7 scripts/my-own-job.sh", "# my note", "12 /usr/local/bin/backup.sh")

    merged = merge_schedule(current, _NEW, [_OLD])

    lines = merged.splitlines()
    tail = lines[lines.index(KEPT_HEADER) + 1 :]
    assert tail == ["7 scripts/my-own-job.sh", "# my note", "12 /usr/local/bin/backup.sh"]
    assert "# old tier commentary" not in merged and "# Tier: small" not in merged
    assert all(line not in dropped_lines(current, merged) for line in tail)


def test_a_merge_over_its_own_result_changes_nothing() -> None:
    once = merge_schedule(_current("7 scripts/my-own-job.sh"), _NEW, [_OLD])

    assert merge_schedule(once, _NEW, [_OLD]) == once


@pytest.mark.parametrize("tier", ["small", "medium", "large"])
def test_a_shipped_template_merged_over_itself_is_unchanged(tier: str) -> None:
    template = (_TEMPLATES / f"pseudocron-{tier}.cfg.example").read_text(encoding="utf-8")

    assert merge_schedule(template, template) == template


def test_dropped_lines_never_lists_comments_or_blank_lines() -> None:
    assert dropped_lines("# a\n\n1 scripts/x.sh\n", "") == ["1 scripts/x.sh"]


def test_the_command_line_prints_the_merge_and_the_dropped_lines(tmp_path: pathlib.Path) -> None:
    current = tmp_path / "pseudocron.cfg"
    current.write_text(_current("7 scripts/my-own-job.sh"), encoding="utf-8")
    new, old = tmp_path / "new.cfg", tmp_path / "old.cfg"
    new.write_text(_NEW, encoding="utf-8")
    old.write_text(_OLD, encoding="utf-8")
    module = [sys.executable, "-m", "pgai_agent_kanban.lib.pseudocron_merge"]
    run = {"capture_output": True, "text": True, "cwd": str(_TEAM_DIR), "timeout": 30, "check": False}

    merged = subprocess.run(
        [*module, "merge", "--current", str(current), "--template", str(new), "--other-template", str(old)], **run
    )
    assert merged.returncode == 0, merged.stderr
    assert merged.stdout == merge_schedule(current.read_text(encoding="utf-8"), _NEW, [_OLD])
    after = tmp_path / "after.cfg"
    after.write_text(merged.stdout, encoding="utf-8")

    dropped = subprocess.run([*module, "dropped", str(current), str(after)], **run)
    assert dropped.returncode == 0, dropped.stderr
    assert dropped.stdout == "5 scripts/wake-batch.sh --agent=pm >> logs/cron-pm.log 2>&1\n"

    missing = subprocess.run([*module, "dropped", str(tmp_path / "absent.cfg"), str(after)], **run)
    assert missing.returncode == 1 and "absent.cfg" in missing.stderr
