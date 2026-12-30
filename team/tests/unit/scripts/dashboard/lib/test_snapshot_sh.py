"""Tests of ``scripts/dashboard/lib/snapshot.sh``: the render snapshot twin panes share."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# Two panes of one region: "pane <text>" renders it, <text> being what the source says now.
# $snap is the shared snapshot's path and $dir its folder; "drawn" counts the source renders.
_PRELUDE = """\
set -euo pipefail
source scripts/dashboard/lib/snapshot.sh
from_source() { echo drawn >> "$HOME/drawn"; printf '%s\\n' "$1"; }
pane() { dashboard_snapshot_render region 30 region --inputs "show-multi.sh --mode queues" -- from_source "$1"; }
dir="$(dashboard_snapshot_dir)"
snap="$(dashboard_snapshot_path region)"
"""


def _panes(tmp_path: pathlib.Path, root: pathlib.Path, script: str) -> BashResult:
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)})
    return run_bash(tmp_path, _PRELUDE + script, base_env=env)


def _source_renders(tmp_path: pathlib.Path) -> int:
    return len((tmp_path / "drawn").read_text(encoding="utf-8").splitlines())


@pytest.mark.rule("DASH-12")
def test_a_current_snapshot_is_shown_to_the_twin_without_a_second_render(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
):
    done = _panes(tmp_path, two_project_root, "pane first\npane second\n")

    assert (done.returncode, done.stdout) == (0, "first\nfirst\n"), done.stderr
    assert _source_renders(tmp_path) == 1


@pytest.mark.rule("DASH-12")
@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param('touch -d "@$(( EPOCHSECONDS - 31 ))" "$snap" "$snap.inputs"', id="older-than-its-bound"),
        pytest.param('touch "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/project-a/HALT"', id="an-input-changed"),
        pytest.param(
            'export PGAI_DASHBOARD_GATHER_STAMP="$HOME/stamp"; : > "$HOME/stamp.before"',
            id="built-before-the-panes-previous-render",
        ),
        pytest.param('mv "$snap" "$HOME/gone"', id="missing"),
        pytest.param('mv "$snap" "$HOME/gone"; mkdir "$snap"', id="unreadable"),
        pytest.param(': > "$HOME/empty"; touch -r "$snap" "$HOME/empty"; mv "$HOME/empty" "$snap"', id="empty"),
    ],
)
def test_a_snapshot_that_is_not_current_is_not_shown_and_the_pane_renders_from_source(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, spoil: str
):
    done = _panes(tmp_path, two_project_root, f"pane old > /dev/null\n{spoil}\npane new\n")

    assert (done.returncode, done.stdout) == (0, "new\n"), done.stderr
    assert _source_renders(tmp_path) == 2


@pytest.mark.rule("DASH-12")
def test_a_reader_sees_the_whole_old_snapshot_until_the_new_one_is_whole(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
):
    script = """\
printf 'old 1\\nold 2\\n' | dashboard_snapshot_write region
{
    echo 'new 1'
    until grep -rqs 'new 1' "$dir" || (( SECONDS > 5 )); do :; done    # half of it is on disk
    dashboard_snapshot_read region 30 >&3
    echo 'new 2'
} 3> "$HOME/seen" | dashboard_snapshot_write region
dashboard_snapshot_read region 30
"""
    done = _panes(tmp_path, two_project_root, script)

    assert (done.returncode, done.stdout) == (0, "new 1\nnew 2"), done.stderr
    assert (tmp_path / "seen").read_text(encoding="utf-8") == "old 1\nold 2"


@pytest.mark.rule("DASH-12")
@pytest.mark.parametrize("during_a_render", [False, True], ids=["between-renders", "during-a-render"])
def test_deleting_the_snapshot_folder_mid_session_breaks_no_pane(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, during_a_render: bool
):
    delete = 'mv "$dir" "$HOME/deleted"'
    if during_a_render:
        script = f'pane old\nfrom_source() {{ {delete}; echo "$1"; }}\ntouch "$snap"\npane new\n'
    else:
        script = f"pane old\n{delete}\npane new\n"
    script += 'from_source() { echo "$1"; }\npane next\npane unread\n'

    done = _panes(tmp_path, two_project_root, script)

    assert done.returncode == 0, done.stderr
    # Whether the pane that met the deletion could store its render or not, no pane goes blank or shows "old" again.
    shown = done.stdout.splitlines()
    assert shown[:2] == ["old", "new"]
    assert shown[2:] in (["new", "new"], ["next", "next"])


@pytest.mark.rule("DASH-12")
def test_a_reader_that_opened_the_old_snapshot_reads_the_whole_of_it(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
):
    script = """\
printf 'old 1\\nold 2\\n' | dashboard_snapshot_write region
exec 3< "$snap"
printf 'new 1\\nnew 2\\n' | dashboard_snapshot_write region
cat <&3
"""
    done = _panes(tmp_path, two_project_root, script)

    assert (done.returncode, done.stdout) == (0, "old 1\nold 2\n"), done.stderr


@pytest.mark.rule("DASH-12")
def test_what_a_render_that_failed_half_way_printed_is_not_shown_to_the_twin(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
):
    script = """\
from_source() { echo half; return 3; }
pane broken > /dev/null || true
from_source() { echo "$1"; }
pane whole
"""
    done = _panes(tmp_path, two_project_root, script)

    assert (done.returncode, done.stdout) == (0, "whole\n"), done.stderr
