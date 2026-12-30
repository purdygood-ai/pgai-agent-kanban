"""Tests of team/pgai_agent_kanban/overwatch/halt_provenance.py: whose HALT it is, and that the operator's stays."""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.lib.sentinel_provenance import record_sentinel_write
from pgai_agent_kanban.overwatch.decision_wake import run_project
from pgai_agent_kanban.overwatch.halt_provenance import (
    HaltError,
    append_operator_mark,
    classify_halt,
    halt_error,
    operator_mark_line,
)
from tests.fixtures.two_project import add_registered_project

#: A HALT OVERWATCH clears by itself once ``halt_after_auto_resume`` is true, but for what a case changes in it.
_DRAINED = "# halt-reason: HALT-AFTER rc:v0.1.0 auto-promotion: drained\n"
_PROMOTION = f"# HALT created by HALT-AFTER promotion\n# halt-writer: halt-after-promotion\n{_DRAINED}"


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project ``demo`` resumes by itself after a completed HALT-AFTER."""
    project = add_registered_project(two_project_root, "demo")
    with (project / "project.cfg").open("a", encoding="utf-8") as config:
        config.write("\n[overwatch]\nhalt_after_auto_resume = true\n")
    return two_project_root


def _halt(root: pathlib.Path, text: str = "") -> pathlib.Path:
    halt = root / "projects" / "demo" / "HALT"
    halt.write_text(text, encoding="utf-8")
    return halt


def _recorded_halt(root: pathlib.Path, *ops: str) -> pathlib.Path:
    """An empty HALT with one sentinel-writes record per op, oldest first."""
    halt = _halt(root)
    for op in ops:
        record_sentinel_write(root, halt, op)
    return halt


def _promoted_then_changed(root: pathlib.Path) -> pathlib.Path:
    _recorded_halt(root, "promote")
    return _halt(root, "\n")


def _unreadable(root: pathlib.Path) -> pathlib.Path:
    """A HALT that exists and that no user, root included, can read."""
    halt = root / "projects" / "demo" / "HALT"
    halt.symlink_to("/proc/self/mem")
    return halt


def _fleet_halt(root: pathlib.Path) -> pathlib.Path:
    (root / "HALT").write_text(_PROMOTION, encoding="utf-8")
    return root / "HALT"


@pytest.mark.rule("OVW-02")
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(_halt, id="empty-with-no-record"),
        pytest.param(lambda root: _recorded_halt(root, "halt"), id="empty-written-by-halt.sh"),
        pytest.param(lambda root: _recorded_halt(root, "promote", "halt"), id="empty-halted-again-by-the-operator"),
        pytest.param(_promoted_then_changed, id="blank-that-is-not-the-file-recorded"),
        pytest.param(lambda root: _halt(root, "stopped by hand\n"), id="free-text"),
        pytest.param(lambda root: _halt(root, f"# halt-writer: someone-else\n{_DRAINED}"), id="other-writer"),
        pytest.param(
            lambda root: _halt(root, f"{_PROMOTION}{operator_mark_line()}\n"), id="chain-halt-held-by-operator"
        ),
        pytest.param(_unreadable, id="unreadable"),
        pytest.param(_fleet_halt, id="fleet-halt"),
    ],
)
def test_a_halt_not_proven_to_be_the_chains_is_the_operators_and_is_left_as_it_is(root, write):
    halt = write(root)
    before = os.lstat(halt)

    run_project(root, "demo", env={})

    assert classify_halt(halt, kanban_root=root).origin == "operator"
    after = os.lstat(halt)
    assert (after.st_ino, after.st_mtime_ns, after.st_size) == (before.st_ino, before.st_mtime_ns, before.st_size)


@pytest.mark.rule("OVW-02")
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(
            lambda root: _halt(root, "# HALT created by CM at 2026-01-15T12:00:00Z\n# error: cm-release.trigger-5\n"),
            id="cm-header",
        ),
        pytest.param(
            lambda root: _halt(root, "# overwatch-repair-halt: pid=1 start=1 fn=fix at=2026-01-15T12:00:00Z\n"),
            id="repair-marker",
        ),
        pytest.param(lambda root: _recorded_halt(root, "halt", "promote"), id="empty-halt-after-promotion"),
    ],
)
def test_a_halt_with_no_writer_line_is_the_chains_when_its_origin_is_proven(root, write):
    assert classify_halt(write(root), kanban_root=root).origin == "chain"


@pytest.mark.rule("OVW-02")
def test_a_halt_whose_writer_line_names_a_chain_writer_is_the_chains(root):
    documented = ("cm-release", "halt-after-promotion", "overwatch-repair", "overwatch-runaway", "zero-progress-cap")

    origins = {
        writer: classify_halt(_halt(root, f"# stopped\n# halt-writer: {writer}\n"), kanban_root=root).origin
        for writer in documented
    }

    assert origins == dict.fromkeys(documented, "chain")


@pytest.mark.rule("OVW-02")
def test_an_operator_halt_over_a_chain_halt_with_no_last_line_end_is_the_operators(root):
    halt = _halt(root, _PROMOTION.rstrip("\n"))
    append_operator_mark(halt)

    run_project(root, "demo", env={})

    assert classify_halt(halt, kanban_root=root).origin == "operator"


@pytest.mark.rule("BLOCK-18")
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "# HALT created by CM at 2026-01-15T12:00:00Z\n# halt-reason: k\n"
            "# error:   cm-release.trigger-4\n# message: The hook\n#   exited 1.\n"
            "# remedy:  Fix it, see https://example.com/a\n# Resolution: Operator review required.\n",
            HaltError("cm-release.trigger-4", "The hook exited 1.", "Fix it, see https://example.com/a"),
            id="fields-of-several-lines-joined-and-ended-by-the-next-key",
        ),
        pytest.param(
            "#Error: k.one\r\n#  MESSAGE :  first\r\n# error: k.two\r\n",
            HaltError("k.one", "first", None),
            id="any-spacing-case-and-line-end-the-first-of-each-wins",
        ),
        pytest.param(
            "# message: a\nfree text\n# b\n# remedy: r\n# halt-operator: held by the operator\n# more\n",
            HaltError(None, "a", "r"),
            id="a-line-that-is-no-comment-or-another-key-ends-a-field",
        ),
        pytest.param("stopped by hand\n# halt-writer: cm-release\n", HaltError(), id="no-error-lines"),
        pytest.param("", HaltError(), id="empty"),
    ],
)
def test_the_error_lines_of_a_halt_body_are_read_back_one_line_each(text, expected):
    assert halt_error(text) == expected
