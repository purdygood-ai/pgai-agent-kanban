"""Tests of team/scripts/lib/overwatch-checks/check-bare-tmp-litter.sh: what it reports and that it only reports."""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"
_SESSION_START = 1767225600
_AFTER_THE_START = _SESSION_START + 60

# The check reads /tmp itself. Its own functions run here, with the test's folder in the place of /tmp:
# nothing is put in, or read from, the /tmp of the host.
_CHECK = """\
set -euo pipefail
source scripts/lib/overwatch-checks/check-bare-tmp-litter.sh
functions="$(declare -f)"
eval "${functions//\\/tmp\\//$BARE_TMP/}"
overwatch_check_bare_tmp_litter
"""


@pytest.fixture
def project(tmp_path, two_project_root) -> pathlib.Path:
    """A project with a blocked task, its queue line and an open bug; ``tmp_path/bare`` is the check's /tmp."""
    (tmp_path / "bare").mkdir()
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "bugs").mkdir()
    (folder / "bugs/BUG-0001-example.md").write_text("# BUG-0001: example\n\n## Status\nopen\n", encoding="utf-8")
    (folder / "tasks" / _TASK).mkdir()
    (folder / "tasks" / _TASK / "status.md").write_text("# Status\n\n## State\nBLOCKED\n", encoding="utf-8")
    with (folder / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [B] {_TASK}\n")
    return folder


def _start_session(tmp_path: pathlib.Path, records: str = "") -> None:
    """Write the snapshot a wake takes before a dispatch: the start time, then *records*, one per entry."""
    snapshot = tmp_path / "temp/projects" / _PROJECT / "tasks" / _TASK / "litter/pre_dispatch_tmp_snapshot"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(f"epoch={_SESSION_START}\n{records}", encoding="utf-8")


def _add_entry(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    entry = tmp_path / "bare" / name
    entry.write_text("left behind\n", encoding="utf-8")
    os.utime(entry, (_AFTER_THE_START, _AFTER_THE_START))
    return entry


def _run_check(tmp_path: pathlib.Path, project: pathlib.Path) -> list[str]:
    """Run the check once; the entry name of every litter report in the project's action log so far."""
    root = project.parents[1]
    bare = tmp_path / "bare"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "BARE_TMP": str(bare),
        },
    )
    result = run_bash(tmp_path, _CHECK, base_env=env)
    assert result.returncode == 0, result.stderr
    rows = [row.split("\t") for row in (project / "overwatch/actions.log").read_text(encoding="utf-8").splitlines()]
    return [target.removeprefix(f"{bare}/") for _, _, target, action, _, _ in rows if action == "report:litter-found"]


def _files(project: pathlib.Path) -> dict[str, bytes]:
    """Every file of the project but OVERWATCH's own records, by relative path."""
    found = {path.relative_to(project): path for path in project.rglob("*") if path.is_file()}
    return {str(name): path.read_bytes() for name, path in found.items() if name.parts[0] != "overwatch"}


@pytest.mark.rule("OVW-16")
def test_litter_is_reported_and_neither_it_nor_any_project_file_is_changed(tmp_path, project):
    _start_session(tmp_path)
    entry = _add_entry(tmp_path, "notes.txt")
    before = _files(project)

    assert _run_check(tmp_path, project) == ["notes.txt"]

    assert entry.read_text(encoding="utf-8") == "left behind\n"
    assert _files(project) == before


@pytest.mark.rule("OVW-16")
def test_an_entry_the_session_started_with_is_not_litter_whatever_its_name_holds(tmp_path, project):
    records = {
        ".hidden": f"{_AFTER_THE_START}\t.hidden\n",
        " padded\t": f"{_AFTER_THE_START}\t padded\t\n",
        "two\nlines": f"esc={_AFTER_THE_START}\ttwo\\nlines\n",
        "back\\slash\nend\n": f"esc={_AFTER_THE_START}\tback\\\\slash\\nend\\n\n",
    }
    _start_session(tmp_path, "".join(records.values()))
    for name in records:
        _add_entry(tmp_path, name)
    _add_entry(tmp_path, "two\\nlines")  # a backslash and an n: another name than the one with a line break

    assert _run_check(tmp_path, project) == ["two\\nlines"]


@pytest.mark.rule("OVW-16")
def test_a_new_entry_is_reported_once_over_two_sweeps_whatever_its_name_holds(tmp_path, project):
    reported_as = {
        ".hidden": ".hidden",
        "two  spaces": "two  spaces",
        "tab\there": "tab here",
        "two\nlines\n": "two lines",
        "esc=plain": "esc=plain",
    }
    _start_session(tmp_path)
    for name in reported_as:
        _add_entry(tmp_path, name)

    first = _run_check(tmp_path, project)
    second = _run_check(tmp_path, project)

    assert sorted(first) == sorted(reported_as.values())
    assert second == first
