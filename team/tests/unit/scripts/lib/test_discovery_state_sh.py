"""Tests of scripts/lib/discovery_state.sh: what the on-disk state of discovery says."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import shlex

import pytest

from tests.fixtures.discovery_lane import lane  # noqa: F401 -- the fixture

# Exit status of Lane.run when the call found nothing to do.
NO_WORK = 9


@pytest.mark.rule("DISC-09", "PM-14")
@pytest.mark.parametrize(
    ("line", "folder", "gone"),
    [
        ("- [ ] PM-001-decompose", False, True),
        ("  -  [B] PM-001-decompose  ", False, True),
        ("- [ ] PM-001-decompose", True, False),
        ("- [x] PM-001-decompose", False, False),
        ("", False, False),
    ],
    ids=["line without folder", "blocked line spaced out", "line with folder", "line done", "no line"],
)
def test_a_pm_task_is_gone_only_when_its_line_is_not_done_and_its_folder_does_not_exist(lane, line, folder, gone):
    task = lane.project / "tasks" / "PM-001-decompose"
    if folder:
        task.mkdir()

    result = lane.run(f"_disc_pm_task_folder_gone {shlex.quote(line)} {shlex.quote(str(task))}")

    assert result.returncode == (0 if gone else NO_WORK), result.stderr
    assert result.stdout == ""


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize(
    ("failing", "status", "pm_task"),
    [
        ("", "running", "PM-X"),
        ("render-status", "open", "PM-X"),
        ("render-value", "running", "none"),
    ],
    ids=["both writes work", "status write fails", "pm task write fails"],
)
def test_a_requirement_is_marked_running_only_when_both_of_its_writes_work(lane, failing, status, pm_task):
    path = lane.requirement("v0.1.2-wish.md")
    before = path.read_text(encoding="utf-8")
    # The real producer runs for every write but the one named *failing*.
    fail_one_write = (
        'eval "real_pp_run_ops() $(declare -f pp_run_ops | tail -n +2)"; '
        f'pp_run_ops() {{ [[ "$2" == {shlex.quote(failing or "none")} ]] && return 1; real_pp_run_ops "$@"; }}; '
    )

    result = lane.run(f"{{ {fail_one_write}_disc_update_bundle_pm_queued {shlex.quote(str(path))} PM-X; }}")

    assert result.returncode == (0 if not failing else NO_WORK), result.stderr
    expected = before.replace("## Status\nopen\n", f"## Status\n{status}\n").replace(
        "## PM Task\nnone\n", f"## PM Task\n{pm_task}\n"
    )
    assert path.read_text(encoding="utf-8") == expected
