"""Tests of team/scripts/cm/cancel-rc.sh: what an operator's cancel of an RC needs, and what it clears."""

from __future__ import annotations

import pytest

from tests.fixtures.open_rc import OpenRc
from tests.fixtures.open_rc import open_rc as open_rc  # the fixture

pytestmark = pytest.mark.rule("REL-17")

VERSION = "v1.1.0"
RC_BRANCH = f"ai_rc/{VERSION}"
CLEARED = dict.fromkeys(("Active RC", "RC Opened At", "RC Opened By Task"), "none")


def _assert_canceled(rc: OpenRc) -> None:
    assert rc.fields() == CLEARED
    assert rc.branches() == ("", "")
    assert not rc.record.exists()
    assert [(record["rc"], record["outcome"]) for record in rc.archived()] == [(VERSION, "cancelled")]


@pytest.mark.parametrize("given", [f"--key {VERSION}", "--project demo"], ids=["no-project", "no-version"])
def test_a_cancel_without_a_project_or_a_version_is_refused_and_changes_nothing(open_rc, given):
    before = open_rc.snapshot()

    result = open_rc.cancel(given, "--yes")

    assert result.returncode == 1
    assert ("--project" if "--key" in given else "--key") in result.stderr
    assert open_rc.snapshot() == before


@pytest.mark.parametrize(
    ("flags", "answer"),
    [
        pytest.param((), "n\n", id="answered-no"),
        pytest.param((), "", id="no-answer"),
        pytest.param(("--force",), "", id="force-is-not-a-confirmation"),
    ],
)
def test_a_cancel_that_is_not_confirmed_changes_nothing(open_rc, flags, answer):
    before = open_rc.snapshot()

    result = open_rc.cancel("--project demo", f"--key {VERSION}", *flags, stdin=answer)

    assert result.returncode == 1, result.stderr
    assert open_rc.snapshot() == before


@pytest.mark.parametrize("confirmed_by", ["the-answer", "the-yes-flag"])
def test_a_confirmed_cancel_clears_the_fields_the_branch_and_the_record(open_rc, confirmed_by):
    yes = confirmed_by == "the-yes-flag"

    result = open_rc.cancel(
        "--project demo",
        f"--key {VERSION}",
        "--yes" if yes else "",
        stdin="" if yes else "y\n",
    )

    assert result.returncode == 0, result.stderr
    _assert_canceled(open_rc)


def test_a_cancel_removes_a_linked_worktree_that_holds_the_rc_branch(open_rc):
    worktree = open_rc.base / "linked"
    open_rc.repo.git("worktree", "add", "-q", str(worktree), RC_BRANCH)

    result = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes")

    assert result.returncode == 0, result.stderr
    assert not worktree.exists()
    _assert_canceled(open_rc)


def test_only_force_cancels_a_version_that_is_not_the_active_rc_and_leaves_the_active_one(
    open_rc,
):
    active = open_rc.fields() | {"Active RC": "v1.2.0"}
    open_rc.write_fields(active)
    before = open_rc.snapshot()

    refused = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes")

    assert refused.returncode == 1
    assert open_rc.snapshot() == before

    forced = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes", "--force")

    assert forced.returncode == 0, forced.stderr
    assert open_rc.fields() == active
    assert open_rc.branches() == ("", "")
    assert not open_rc.record.exists()


def test_force_does_not_skip_the_check_of_the_checked_out_branch(open_rc):
    open_rc.repo.git("checkout", "-q", "-b", "other-work")
    before = open_rc.snapshot()

    result = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes", "--force")

    assert result.returncode == 1
    assert open_rc.snapshot() == before


@pytest.mark.parametrize("stopped_after", ["the-branch-deletes", "the-field-reset"])
def test_a_rerun_finishes_a_cancel_that_stopped_part_way(open_rc, stopped_after):
    open_rc.repo.git("push", "-q", "origin", "--delete", RC_BRANCH)
    open_rc.repo.git("branch", "-q", "-D", RC_BRANCH)
    if stopped_after == "the-field-reset":
        open_rc.write_fields(CLEARED)

    result = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes")

    assert result.returncode == 0, result.stderr
    _assert_canceled(open_rc)


def test_a_record_that_cannot_be_archived_is_reported_not_passed_over(open_rc):
    (open_rc.record.parent / "history").write_text("a file where the folder goes\n", encoding="utf-8")

    result = open_rc.cancel("--project demo", f"--key {VERSION}", "--yes")

    assert str(open_rc.record) in result.stderr
    assert open_rc.fields() == CLEARED
