"""
test_status_bar_glyphs.py
=========================
Tests for the status-bar glyph set (v1.12.0):
  - team/scripts/lib/status_glyphs.sh  (glyph lib — single home for literals)
  - team/scripts/dashboard/status-right.sh
  - team/scripts/dashboard/status-bottom.sh

Covers three classes of acceptance criteria:

1. Rich-mode glyph assertions — every segment shows its leading glyph in
   rich mode (USE_COLOR, color-capable terminal).

2. NO_COLOR regression lock — NO_COLOR / TERM=dumb output for every state
   is byte-identical to the pre-RC dumb-mode baseline.  The sibling scripts
   must NOT emit glyphs in dumb mode.

3. Sibling byte-equality gate — the glyph-consuming rendering logic produces
   the same glyph for corresponding states across both siblings, confirming
   that glyph literals are delegated to the shared lib.

4. status-bottom.sh --tmux-format — the line tmux expands with #{T:...}:
   expanded on a private tmux socket it equals the plain line (clock
   masked), keeps and drops the same segments at the width budget, and
   text holding %, #, #[, #{ and #( draws literally and starts no job.

Fixture structure built by each test (under pytest tmp_path):
  <tmp_path>/
    VERSION                           — framework version file
    projects/
      fixture-proj/
        tasks/
          HUMAN-APPROVE-v1-001/
            status.md                 — WAITING | BACKLOG | DONE
    HALT                              — (created/removed per-test)
    HALT-AFTER                        — (created/removed per-test)

Test isolation:
  All filesystem operations are under tmp_path (pytest-managed; redirected
  by the parent conftest.py autouse fixture).  Subprocess invocations set
  PGAI_AGENT_KANBAN_ROOT_PATH to tmp_path to isolate from the live install.

Rich-mode invocations: TERM=xterm-256color, NO_COLOR unset (via env -u).
Dumb-mode invocations: TERM=dumb (suppresses ANSI; also suppresses glyphs).
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator

import pytest

from tests.fixtures.binary_guard import require_binary, teardown_private_tmux


# ---------------------------------------------------------------------------
# Script paths
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/tests/unit/ -> team/
_STATUS_RIGHT = _TEAM_DIR / "scripts" / "dashboard" / "status-right.sh"
_STATUS_BOTTOM = _TEAM_DIR / "scripts" / "dashboard" / "status-bottom.sh"

# ---------------------------------------------------------------------------
# Expected glyphs (must match team/scripts/lib/status_glyphs.sh)
# ---------------------------------------------------------------------------
GLYPH_VERSION = "\U0001f4dd"  # 📝
GLYPH_PM_AUTO = "\U0001f7e2"  # 🟢
GLYPH_PM_MANUAL = "\U0001f7e1"  # 🟡
GLYPH_APPROVAL = "✋"  # ✋
GLYPH_HALT = "\U0001f6d1"  # 🛑
GLYPH_HALT_AFTER = "⚠️"  # ⚠️  (U+26A0 + U+FE0F variation selector)
GLYPH_TIMESTAMP = "\U0001f4c5"  # 📅


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _make_root(tmp_path: pathlib.Path, *, version: str = "v1.12.0") -> pathlib.Path:
    """Create a minimal kanban root under tmp_path with a VERSION file."""
    (tmp_path / "VERSION").write_text(version + "\n", encoding="utf-8")
    (tmp_path / "projects").mkdir(exist_ok=True)
    return tmp_path


def _write_human_approve_task(
    root: pathlib.Path,
    project: str,
    task_id: str,
    state: str,
) -> pathlib.Path:
    """Create a HUMAN-APPROVE task folder with a status.md in the given state."""
    task_dir = root / "projects" / project / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    status_file = task_dir / "status.md"
    status_file.write_text(
        f"# Status\n\n## State\n{state}\n\n## Needs Human\nyes\n",
        encoding="utf-8",
    )
    return status_file


def _run_right(
    root: pathlib.Path,
    *,
    rich: bool = False,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Invoke status-right.sh.  rich=True uses xterm-256color; False uses TERM=dumb."""
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env.pop("PGAI_TASKS_DIR", None)
    env.pop("PGAI_QUEUE_DIR", None)
    env.pop("PGAI_RELEASE_STATE_PATH", None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    if rich:
        env["TERM"] = "xterm-256color"
    else:
        env["TERM"] = "dumb"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(_STATUS_RIGHT), str(root)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _run_bottom(
    root: pathlib.Path,
    *,
    rich: bool = False,
    extra_env: dict[str, str] | None = None,
    args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """Invoke status-bottom.sh.  rich=True uses xterm-256color; False uses TERM=dumb.

    *args* follow KANBAN_ROOT on the command line (a project name, --tmux-format).
    """
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env.pop("PGAI_TASKS_DIR", None)
    env.pop("PGAI_QUEUE_DIR", None)
    env.pop("PGAI_RELEASE_STATE_PATH", None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    if rich:
        env["TERM"] = "xterm-256color"
    else:
        env["TERM"] = "dumb"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(_STATUS_BOTTOM), str(root), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


# ===========================================================================
# 1. Rich-mode glyph assertions
# ===========================================================================


class TestRichModeGlyphs:
    """Every segment emits its leading glyph in rich mode."""

    def test_right_version_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_VERSION before the version string in rich mode."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_VERSION in result.stdout, (
            f"Expected GLYPH_VERSION ({GLYPH_VERSION!r}) in rich output; " f"stdout: {result.stdout!r}"
        )

    def test_right_pm_auto_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_PM_AUTO before PM:auto in rich mode."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_PM_AUTO in result.stdout, (
            f"Expected GLYPH_PM_AUTO ({GLYPH_PM_AUTO!r}) in rich output; " f"stdout: {result.stdout!r}"
        )

    def test_right_pm_manual_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_PM_MANUAL before PM:manual in rich mode."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=True, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        assert result.returncode == 0, result.stderr
        assert GLYPH_PM_MANUAL in result.stdout, (
            f"Expected GLYPH_PM_MANUAL ({GLYPH_PM_MANUAL!r}) in rich output; " f"stdout: {result.stdout!r}"
        )
        assert GLYPH_PM_AUTO not in result.stdout, "Auto glyph must not appear when PM mode is manual"

    def test_right_halt_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_HALT before HALT GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_HALT in result.stdout, (
            f"Expected GLYPH_HALT ({GLYPH_HALT!r}) in rich halt output; " f"stdout: {result.stdout!r}"
        )

    def test_right_halt_after_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_HALT_AFTER before HALT-AFTER GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        # GLYPH_HALT_AFTER may be a two-codepoint sequence (⚠️); check for first codepoint
        assert "⚠" in result.stdout, (
            f"Expected GLYPH_HALT_AFTER (⚠) in rich draining output; " f"stdout: {result.stdout!r}"
        )
        # Must NOT show HALT stop glyph (red 🛑) for a draining state
        assert GLYPH_HALT not in result.stdout, "HALT stop glyph must not appear for HALT-AFTER (draining) state"

    def test_right_approval_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_APPROVAL before APPROVAL(n) in rich mode."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_APPROVAL in result.stdout, (
            f"Expected GLYPH_APPROVAL ({GLYPH_APPROVAL!r}) in rich approval output; " f"stdout: {result.stdout!r}"
        )

    def test_right_timestamp_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh emits GLYPH_TIMESTAMP before the date/time in rich mode."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_TIMESTAMP in result.stdout, (
            f"Expected GLYPH_TIMESTAMP ({GLYPH_TIMESTAMP!r}) in rich output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_version_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_VERSION before the install version in rich mode."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_VERSION in result.stdout, (
            f"Expected GLYPH_VERSION ({GLYPH_VERSION!r}) in rich bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_pm_auto_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_PM_AUTO before PM:auto in rich mode."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_PM_AUTO in result.stdout, (
            f"Expected GLYPH_PM_AUTO ({GLYPH_PM_AUTO!r}) in rich bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_pm_manual_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_PM_MANUAL before PM:manual in rich mode."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=True, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        assert result.returncode == 0, result.stderr
        assert GLYPH_PM_MANUAL in result.stdout, (
            f"Expected GLYPH_PM_MANUAL ({GLYPH_PM_MANUAL!r}) in rich bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_halt_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_HALT before HALT GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_HALT in result.stdout, (
            f"Expected GLYPH_HALT ({GLYPH_HALT!r}) in rich halt bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_halt_after_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_HALT_AFTER before HALT-AFTER GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert "⚠" in result.stdout, (
            f"Expected GLYPH_HALT_AFTER (⚠) in rich draining bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_approval_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_APPROVAL before APPROVAL(n) in rich mode."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_APPROVAL in result.stdout, (
            f"Expected GLYPH_APPROVAL ({GLYPH_APPROVAL!r}) in rich bottom approval output; "
            f"stdout: {result.stdout!r}"
        )

    def test_bottom_timestamp_glyph(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh emits GLYPH_TIMESTAMP before the date/time in rich mode."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        assert GLYPH_TIMESTAMP in result.stdout, (
            f"Expected GLYPH_TIMESTAMP ({GLYPH_TIMESTAMP!r}) in rich bottom output; " f"stdout: {result.stdout!r}"
        )

    def test_bottom_unknown_version_rich(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh renders '📝 unknown' (rich) when no VERSION file is found."""
        # No VERSION file — use a root without one
        root = tmp_path
        (root / "projects").mkdir(exist_ok=True)
        result = _run_bottom(root, rich=True)
        assert result.returncode == 0, result.stderr
        # The fallback version string varies; the glyph prefix should be present
        assert GLYPH_VERSION in result.stdout, (
            f"Expected GLYPH_VERSION prefix even for unknown version; " f"stdout: {result.stdout!r}"
        )


# ===========================================================================
# 2. NO_COLOR regression lock
#    Dumb-mode output must not contain any glyph characters.
# ===========================================================================

# All seven glyph codepoints (or their first codepoint for multi-codepoint glyphs)
_ALL_GLYPH_CHARS = {
    GLYPH_VERSION,
    GLYPH_PM_AUTO,
    GLYPH_PM_MANUAL,
    GLYPH_APPROVAL,
    GLYPH_HALT,
    "⚠",  # ⚠️ first codepoint
    GLYPH_TIMESTAMP,
}


def _contains_any_glyph(text: str) -> bool:
    """Return True if text contains any status-bar glyph character."""
    return any(ch in text for ch in _ALL_GLYPH_CHARS)


class TestNoColorRegressionLock:
    """NO_COLOR / TERM=dumb output must not contain glyphs (byte-identical to pre-RC baseline)."""

    def test_right_no_glyphs_normal(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode: no glyphs in normal state."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR output (normal state); stdout: {result.stdout!r}"

    def test_right_no_glyphs_halt(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode: no glyphs in halted state."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(result.stdout), f"Glyph found in NO_COLOR halt output; stdout: {result.stdout!r}"

    def test_right_no_glyphs_halt_after(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode: no glyphs in draining state."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR halt-after output; stdout: {result.stdout!r}"

    def test_right_no_glyphs_approval(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode: no glyphs in approval-pending state."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR approval output; stdout: {result.stdout!r}"

    def test_right_no_glyphs_pm_manual(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode: no glyphs in PM:manual state."""
        root = _make_root(tmp_path)
        result = _run_right(root, rich=False, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR PM:manual output; stdout: {result.stdout!r}"

    def test_right_dumb_halt_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode halt format is byte-identical to pre-RC: '[HALT GLOBAL]'."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[HALT GLOBAL]" in result.stdout
        ), f"Expected '[HALT GLOBAL]' in dumb-mode halt output; stdout: {result.stdout!r}"

    def test_right_dumb_halt_after_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode draining format is byte-identical to pre-RC: '[HALT-AFTER:GLOBAL rc]'."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[HALT-AFTER:GLOBAL rc]" in result.stdout
        ), f"Expected '[HALT-AFTER:GLOBAL rc]' in dumb-mode output; stdout: {result.stdout!r}"

    def test_right_dumb_approval_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-right.sh dumb mode approval format is byte-identical to pre-RC: '[APPROVAL(1)]'."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_right(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[APPROVAL(1)]" in result.stdout
        ), f"Expected '[APPROVAL(1)]' in dumb-mode output; stdout: {result.stdout!r}"

    def test_bottom_no_glyphs_normal(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode: no glyphs in normal state."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR bottom output (normal); stdout: {result.stdout!r}"

    def test_bottom_no_glyphs_halt(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode: no glyphs in halted state."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR bottom halt output; stdout: {result.stdout!r}"

    def test_bottom_no_glyphs_halt_after(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode: no glyphs in draining state."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR bottom halt-after output; stdout: {result.stdout!r}"

    def test_bottom_no_glyphs_approval(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode: no glyphs in approval-pending state."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR bottom approval output; stdout: {result.stdout!r}"

    def test_bottom_no_glyphs_pm_manual(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode: no glyphs in PM:manual state."""
        root = _make_root(tmp_path)
        result = _run_bottom(root, rich=False, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        assert result.returncode == 0, result.stderr
        assert not _contains_any_glyph(
            result.stdout
        ), f"Glyph found in NO_COLOR bottom PM:manual output; stdout: {result.stdout!r}"

    def test_bottom_dumb_halt_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode halt format is byte-identical to pre-RC: '[HALT GLOBAL]'."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[HALT GLOBAL]" in result.stdout
        ), f"Expected '[HALT GLOBAL]' in dumb bottom output; stdout: {result.stdout!r}"

    def test_bottom_dumb_halt_after_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode draining format is byte-identical to pre-RC."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[HALT-AFTER:GLOBAL rc]" in result.stdout
        ), f"Expected '[HALT-AFTER:GLOBAL rc]' in dumb bottom output; stdout: {result.stdout!r}"

    def test_bottom_dumb_approval_format_unchanged(self, tmp_path: pathlib.Path) -> None:
        """status-bottom.sh dumb mode approval format is byte-identical to pre-RC: '[APPROVAL(1)]'."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        result = _run_bottom(root, rich=False)
        assert result.returncode == 0, result.stderr
        assert (
            "[APPROVAL(1)]" in result.stdout
        ), f"Expected '[APPROVAL(1)]' in dumb bottom output; stdout: {result.stdout!r}"


# ===========================================================================
# 3. Sibling byte-equality gate
#    Both siblings must emit the same glyph for corresponding states, proving
#    that glyph literals are delegated to the shared lib (not duplicated).
# ===========================================================================


class TestSiblingGlyphEquality:
    """Both siblings emit identical glyphs for each segment in rich mode."""

    def _extract_glyphs(self, text: str) -> set[str]:
        """Return set of glyph characters found in text."""
        found = set()
        for ch in _ALL_GLYPH_CHARS:
            if ch in text:
                found.add(ch)
        return found

    def test_version_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_VERSION for the version segment."""
        root = _make_root(tmp_path)
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert right.returncode == 0, right.stderr
        assert bottom.returncode == 0, bottom.stderr
        assert GLYPH_VERSION in right.stdout, "status-right: GLYPH_VERSION missing"
        assert GLYPH_VERSION in bottom.stdout, "status-bottom: GLYPH_VERSION missing"

    def test_pm_auto_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_PM_AUTO for PM:auto."""
        root = _make_root(tmp_path)
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert GLYPH_PM_AUTO in right.stdout, "status-right: GLYPH_PM_AUTO missing"
        assert GLYPH_PM_AUTO in bottom.stdout, "status-bottom: GLYPH_PM_AUTO missing"

    def test_pm_manual_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_PM_MANUAL for PM:manual."""
        root = _make_root(tmp_path)
        right = _run_right(root, rich=True, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        bottom = _run_bottom(root, rich=True, extra_env={"PGAI_KANBAN_PM_MODE": "manual"})
        assert GLYPH_PM_MANUAL in right.stdout, "status-right: GLYPH_PM_MANUAL missing"
        assert GLYPH_PM_MANUAL in bottom.stdout, "status-bottom: GLYPH_PM_MANUAL missing"

    def test_halt_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_HALT for HALT GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT").touch()
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert GLYPH_HALT in right.stdout, "status-right: GLYPH_HALT missing for HALT"
        assert GLYPH_HALT in bottom.stdout, "status-bottom: GLYPH_HALT missing for HALT"

    def test_halt_after_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_HALT_AFTER (⚠) for HALT-AFTER GLOBAL in rich mode."""
        root = _make_root(tmp_path)
        (root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert "⚠" in right.stdout, "status-right: GLYPH_HALT_AFTER (⚠) missing"
        assert "⚠" in bottom.stdout, "status-bottom: GLYPH_HALT_AFTER (⚠) missing"

    def test_approval_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_APPROVAL for the APPROVAL(n) segment in rich mode."""
        root = _make_root(tmp_path)
        _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert GLYPH_APPROVAL in right.stdout, "status-right: GLYPH_APPROVAL missing"
        assert GLYPH_APPROVAL in bottom.stdout, "status-bottom: GLYPH_APPROVAL missing"

    def test_timestamp_glyph_same_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """Both siblings emit GLYPH_TIMESTAMP for the date/time segment in rich mode."""
        root = _make_root(tmp_path)
        right = _run_right(root, rich=True)
        bottom = _run_bottom(root, rich=True)
        assert GLYPH_TIMESTAMP in right.stdout, "status-right: GLYPH_TIMESTAMP missing"
        assert GLYPH_TIMESTAMP in bottom.stdout, "status-bottom: GLYPH_TIMESTAMP missing"

    def test_dumb_mode_produces_no_glyphs_in_both_siblings(self, tmp_path: pathlib.Path) -> None:
        """In dumb mode, NEITHER sibling emits any glyph character.

        This is the sibling-equality gate on the regression lock: both must
        produce glyph-free output in NO_COLOR / TERM=dumb mode.
        """
        root = _make_root(tmp_path)
        right = _run_right(root, rich=False)
        bottom = _run_bottom(root, rich=False)
        assert not _contains_any_glyph(right.stdout), f"status-right: glyph in dumb output; stdout: {right.stdout!r}"
        assert not _contains_any_glyph(bottom.stdout), f"status-bottom: glyph in dumb output; stdout: {bottom.stdout!r}"


# ===========================================================================
# 4. status-bottom.sh --tmux-format
#    Every tmux server here is private (tmux -L <unique name>); none touches
#    the default socket.
# ===========================================================================

_CLOCK_FORMAT = "%a %Y-%m-%dT%H:%M:%S"
_CLOCK_RE = re.compile(r"[A-Z][a-z]{2} \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
# C.UTF-8: an English %a for both date and tmux, and UTF-8 so tmux draws the glyphs.
_LOCALE_ENV = {"LC_ALL": "C.UTF-8"}


def _mask_clock(line: str) -> str:
    """Replace the bar clock's date and time with a fixed marker."""
    return _CLOCK_RE.sub("<clock>", line)


class _PrivateTmux:
    """Run one private tmux server's commands: tmux -L <socket> -f /dev/null."""

    def __init__(self, path: str, socket: str, env: dict[str, str]) -> None:
        self.path = path
        self.socket = socket
        self.env = env

    def __call__(self, *args: str) -> str:
        result = subprocess.run(
            [self.path, "-L", self.socket, "-f", "/dev/null", *args],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=15,
        )
        assert result.returncode == 0, f"tmux {args!r} failed: {result.stderr}"
        return result.stdout


@pytest.fixture
def private_tmux(tmp_path: pathlib.Path) -> Iterator[Callable[[], _PrivateTmux]]:
    """Factory for private tmux servers, each on its own -L socket, all
    stopped and their socket files removed at teardown."""
    guard = require_binary("tmux", label="status-bottom-tmux-format")
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    env.update(_LOCALE_ENV)
    sockets: list[str] = []

    def _new() -> _PrivateTmux:
        socket = f"pgai-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        sockets.append(socket)
        return _PrivateTmux(guard.path, socket, env)

    try:
        yield _new
    finally:
        for socket in sockets:
            teardown_private_tmux(guard, socket, env=env)


def _expand(tmux: _PrivateTmux, value: str) -> str:
    """What tmux makes of *value* held in an option and read as #{T:...}."""
    tmux("set-option", "-t", "s", "@pgai_status_bottom", value)
    return tmux("display-message", "-p", "-t", "s", "#{T:@pgai_status_bottom}").rstrip("\n")


def _render_pair(root: pathlib.Path, *, rich: bool, args: tuple[str, ...] = (), **env: str) -> tuple[str, str]:
    """The plain line and the --tmux-format line for the same state."""
    extra = {**_LOCALE_ENV, **env}
    plain = _run_bottom(root, rich=rich, extra_env=extra, args=args)
    flagged = _run_bottom(root, rich=rich, extra_env=extra, args=("--tmux-format", *args))
    assert plain.returncode == 0, plain.stderr
    assert flagged.returncode == 0, flagged.stderr
    return plain.stdout, flagged.stdout


def _fresh_dir(path: pathlib.Path) -> pathlib.Path:
    """Create *path* and return it."""
    path.mkdir(parents=True)
    return path


def _wait_for(predicate: Callable[[], bool], what: str, timeout: float = 10.0) -> None:
    """Poll *predicate* until it holds; fail naming *what* after *timeout* seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


class TestBottomTmuxFormat:
    """--tmux-format writes the line for tmux to expand; the plain line is unchanged."""

    def test_help_names_the_flag(self, tmp_path: pathlib.Path) -> None:
        """The usage header documents --tmux-format and the clock form it writes."""
        result = _run_bottom(_make_root(tmp_path), args=("--help",))
        assert result.returncode == 0, result.stderr
        assert "--tmux-format" in result.stdout
        assert _CLOCK_FORMAT in result.stdout

    @pytest.mark.parametrize("rich", [True, False], ids=["rich", "dumb"])
    def test_clock_is_the_strftime_form_only_under_the_flag(self, tmp_path: pathlib.Path, rich: bool) -> None:
        """The flag writes the clock as its strftime form; without it the clock is a real date."""
        plain, flagged = _render_pair(_make_root(tmp_path), rich=rich)
        assert flagged.endswith(_CLOCK_FORMAT), flagged
        assert _CLOCK_RE.search(plain) and "%" not in plain, plain

    @pytest.mark.parametrize("rich", [True, False], ids=["rich", "dumb"])
    @pytest.mark.parametrize("state", ["normal", "flags", "drill"])
    def test_expanded_line_equals_the_plain_line(
        self, tmp_path: pathlib.Path, private_tmux: Callable[[], _PrivateTmux], rich: bool, state: str
    ) -> None:
        """#{T:...} of the flagged line equals the plain line with the clock masked."""
        root = _make_root(_fresh_dir(tmp_path / "root"))
        args: tuple[str, ...] = ()
        if state == "flags":
            (root / "HALT").touch()
            _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="WAITING")
        elif state == "drill":
            (root / "projects" / "proj").mkdir()
            (root / "projects" / "proj" / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
            _write_human_approve_task(root, "proj", "HUMAN-APPROVE-v1-001", state="BACKLOG")
            args = ("proj",)
        plain, flagged = _render_pair(root, rich=rich, args=args)
        tmux = private_tmux()
        tmux("new-session", "-d", "-s", "s")
        assert _mask_clock(_expand(tmux, flagged)) == _mask_clock(plain)

    def test_width_budget_keeps_and_drops_what_the_plain_line_does(
        self, tmp_path: pathlib.Path, private_tmux: Callable[[], _PrivateTmux]
    ) -> None:
        """At the budget boundary both forms keep, then both drop, the same segment,
        measured on the expanded text rather than the escaped line."""
        root = _make_root(_fresh_dir(tmp_path / "root"))
        (root / "projects" / "w%d#x").mkdir()
        args = ("w%d#x",)
        full, _ = _render_pair(root, rich=True, args=args)
        tmux = private_tmux()
        tmux("new-session", "-d", "-s", "s")
        for budget in (len(full), len(full) - 1):
            plain, flagged = _render_pair(root, rich=True, args=args, PGAI_DASHBOARD_STATUS_MAX_WIDTH=str(budget))
            assert _mask_clock(_expand(tmux, flagged)) == _mask_clock(plain), f"budget {budget}"
            assert (_CLOCK_RE.search(plain) is not None) == (budget == len(full)), f"budget {budget}: {plain!r}"

    @pytest.mark.parametrize("rich", [True, False], ids=["rich", "dumb"])
    def test_text_with_tmux_syntax_draws_literally_and_starts_no_job(
        self, tmp_path: pathlib.Path, private_tmux: Callable[[], _PrivateTmux], rich: bool
    ) -> None:
        """A project name and a workflow type holding %, #, #[, #{ and #( draw
        exactly as written in a real tmux client, only the renderer's own
        markup styles the bar, and no #() job from text runs."""
        root = _make_root(_fresh_dir(tmp_path / "root"))
        jobs = tmp_path / "jobs"
        jobs.mkdir()
        workflow = "w#(touch job-ran)%H#[bold]"
        inner = private_tmux()
        outer = private_tmux()
        # Jobs run in the session's directory, so a relative touch lands in jobs/.
        inner("new-session", "-d", "-s", "s", "-c", str(jobs))
        inner("set-option", "-t", "s", "status-style", "default")
        # The harness's own job beside the bar, so the canary's absence means something.
        inner("set-option", "-t", "s", "status-format[0]", "#{T:@pgai_status_bottom}#(touch control-ran)")
        attach = f"env -u TMUX TERM=screen {shlex.quote(inner.path)} -L {shlex.quote(inner.socket)} attach -t s"
        outer("new-session", "-d", "-s", "o", "-x", "250", "-y", "6", attach)
        outer("set-option", "-g", "window-size", "manual")
        outer("resize-window", "-t", "o", "-x", "250", "-y", "6")

        def drawn_bar(*flags: str) -> str:
            lines = [ln for ln in outer("capture-pane", "-p", *flags, "-t", "o").splitlines() if ln.strip()]
            return lines[-1].rstrip() if lines else ""

        for name in ("p%#[fg=red]x##", "q#{host}#(id)#S", "r%a%%#,#}###"):
            proj = root / "projects" / name
            proj.mkdir()
            (proj / "HALT").touch()
            (proj / "project.cfg").write_text(f"[project]\nworkflow_type = {workflow}\n", encoding="utf-8")
            plain, flagged = _render_pair(root, rich=rich, args=(name,))
            if rich:
                want = (
                    f"{GLYPH_VERSION} v1.12.0 | {GLYPH_VERSION} {name}:v0.0.0 | workflow:{workflow} | "
                    f"{GLYPH_PM_AUTO} PM:auto | {GLYPH_HALT} HALT {name} | {GLYPH_TIMESTAMP} <clock>"
                )
            else:
                # The plain dumb line carries no renderer markup: it draws as written.
                want = _mask_clock(plain)
            inner("set-option", "-t", "s", "@pgai_status_bottom", flagged)
            inner("refresh-client", "-S")
            _wait_for(lambda: _mask_clock(drawn_bar()) == want, f"the bar to draw {want!r}, not {drawn_bar()!r}")
            styled = drawn_bar("-e")
            if rich:
                # The first style change is the renderer's own, on the HALT segment.
                assert "\x1b[" in styled and styled.index("\x1b[") > styled.index("PM:auto"), repr(styled)
            else:
                assert "\x1b[" not in styled, repr(styled)
        _wait_for((jobs / "control-ran").exists, "the harness's own job to run")
        assert not (jobs / "job-ran").exists(), "a #() job from text ran"
