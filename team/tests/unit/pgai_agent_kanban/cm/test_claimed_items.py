"""Tests of pgai_agent_kanban/cm/claimed_items.py: which finished tickets of a release claim its bundled items."""

from __future__ import annotations

import shutil

import pytest

from pgai_agent_kanban.cm.claimed_items import derive_shipped_item_ids_from_tasks
from tests.fixtures.archive_sandbox import ArchiveSandbox

VERSION = "v1.4.0"


def _open_task(sequence: int) -> str:
    """The task that opens an attempt at VERSION, named as the task materializer names it."""
    return ArchiveSandbox.task_id("CM", sequence, slug="open-rc-1-4-0")


class _Release:
    """Tickets of VERSION across its attempts, each claiming one bug in its Inputs."""

    def __init__(self, tmp_path):
        self.sandbox = ArchiveSandbox(tmp_path, active_rc="none", last_released="v1.3.0")
        self.tasks_dir = self.sandbox.project_root / "tasks"

    def attempt(self, sequence: int) -> str:
        """The open task of an attempt, as a folder of its own; its ID."""
        task_id = _open_task(sequence)
        self.sandbox.add_task(task_id, "DONE", release_version=VERSION)
        return task_id

    def ticket(self, sequence: int, bug: int, state: str, *prerequisites: str) -> str:
        """A ticket of VERSION in *state* that claims BUG-*bug* and names *prerequisites*; its ID."""
        task_id = ArchiveSandbox.task_id("CODER", sequence)
        task = self.sandbox.add_task(task_id, state, release_version=VERSION, prerequisites=prerequisites)
        readme = task / "README.md"
        readme.write_text(
            readme.read_text(encoding="utf-8").replace("Example.", f"Fixes BUG-{bug:04d}."), encoding="utf-8"
        )
        return task_id

    def archive(self, task_id: str) -> None:
        """Move *task_id* to the project's archive, as ``delete.sh`` and the archive run do."""
        archived = self.sandbox.root / "archive" / self.sandbox.project / "tasks"
        archived.mkdir(parents=True, exist_ok=True)
        shutil.move(str(self.tasks_dir / task_id), str(archived / task_id))

    def claimed(self) -> set[str]:
        return derive_shipped_item_ids_from_tasks(self.tasks_dir, VERSION)


@pytest.fixture
def release(tmp_path) -> _Release:
    return _Release(tmp_path)


@pytest.mark.rule("REL-13")
def test_a_version_built_once_counts_every_finished_ticket_of_it(release):
    first = release.attempt(1)
    release.ticket(2, 1, "DONE", first)
    release.ticket(3, 2, "DONE", first, ArchiveSandbox.task_id("CODER", 2))
    release.ticket(4, 3, "WONT-DO", first)

    assert release.claimed() == {"BUG-0001", "BUG-0002"}


@pytest.mark.rule("REL-13")
def test_a_finished_ticket_of_a_canceled_attempt_claims_nothing_once_the_version_is_planned_again(release):
    first = release.attempt(1)
    release.ticket(2, 1, "DONE", first)
    release.ticket(3, 2, "DONE", first)
    second = release.attempt(5)
    release.ticket(6, 1, "WONT-DO", second)
    release.ticket(7, 2, "DONE", second)

    assert release.claimed() == {"BUG-0002"}


@pytest.mark.rule("REL-13")
def test_only_the_newest_of_three_attempts_planned_on_one_day_counts_its_numbers_read_as_numbers(release):
    release.ticket(1, 1, "DONE", release.attempt(999))
    release.ticket(2, 2, "DONE", _open_task(1000))
    release.ticket(1004, 3, "DONE", release.attempt(1003))

    assert release.claimed() == {"BUG-0003"}


@pytest.mark.rule("REL-13")
def test_a_retired_second_attempt_claims_nothing_whatever_the_first_one_finished(release):
    first = release.attempt(1)
    release.ticket(2, 1, "DONE", first)
    second = release.attempt(5)
    release.ticket(6, 1, "WONT-DO", second)

    assert release.claimed() == set()


@pytest.mark.rule("REL-13")
@pytest.mark.parametrize(
    "prerequisites",
    [
        pytest.param((), id="no-prerequisites"),
        pytest.param((ArchiveSandbox.task_id("TESTER", 8, slug="verify-1-4-0"),), id="only-a-tester-task"),
    ],
)
def test_a_finished_ticket_that_names_no_open_task_still_claims_its_bug(release, prerequisites):
    release.ticket(2, 1, "DONE", release.attempt(1))
    release.attempt(5)
    release.ticket(9, 2, "DONE", *prerequisites)

    assert release.claimed() == {"BUG-0002"}


@pytest.mark.rule("REL-13")
def test_a_finished_ticket_of_the_newest_attempt_still_claims_its_bug_once_archived(release):
    release.ticket(2, 1, "DONE", release.attempt(1))
    newest = release.ticket(6, 2, "DONE", release.attempt(5))
    release.archive(newest)

    assert release.claimed() == {"BUG-0002"}
