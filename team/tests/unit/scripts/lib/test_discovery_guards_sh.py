"""Tests of scripts/lib/discovery_guards.sh: when the chain is idle, and the version ceilings."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.discovery_lane import (
    Lane,
    lane,  # noqa: F401 -- the fixture
    refusals,
)

# Exit status of Lane.run when the call found nothing to do.
NO_WORK = 9

# --- the idle chain ---------------------------------------------------------


def _queue(lane: Lane, role: str, *tasks: tuple[str, str | None, str]) -> pathlib.Path:
    """Fill a role's queue with (task, state, marker) entries; a state of None makes no task folder."""
    queue = lane.project / f"tasks/queues/{role}_backlog.md"
    lines = ["# Queue\n"]
    for name, state, marker in tasks:
        lines.append(f"- [{marker}] {name}")
        if state is not None:
            folder = lane.project / "tasks" / name
            folder.mkdir()
            (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    queue.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return queue


def _assert_busy(lane: Lane) -> None:
    result = lane.run("_disc_chain_idle demo")
    assert result.returncode == NO_WORK, result.stderr


@pytest.mark.rule("DISC-01")
def test_the_chain_is_idle_when_every_queued_task_is_finished_or_has_no_folder(lane):
    _queue(lane, "coder", ("CODER-001-done", "DONE", "x"), ("CODER-002-dropped", "WONT-DO", " "))
    _queue(lane, "tester", ("TESTER-001-gone", None, " "))

    result = lane.run("_disc_chain_idle demo")

    assert result.returncode == 0, result.stderr


@pytest.mark.rule("DISC-01")
def test_an_active_rc_makes_the_chain_busy(lane):
    (lane.project / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nv0.1.2\n\n## Last Released\nv0.1.1\n", encoding="utf-8"
    )

    _assert_busy(lane)


@pytest.mark.rule("DISC-01")
@pytest.mark.parametrize(
    ("role", "state", "marker"),
    [
        ("pm", "BACKLOG", " "),
        ("cm", "WAITING", " "),
        ("coder", "WORKING", "x"),
        ("tester", "BLOCKED", "x"),
        ("writer", "WORKING", "W"),
    ],
)
def test_an_unfinished_task_in_any_role_queue_makes_the_chain_busy_whatever_its_marker(
    lane,
    role,
    state,
    marker,
):
    # The finished task queued after it must not hide it.
    _queue(lane, role, ("TASK-001-first", state, marker), ("TASK-002-second", "DONE", "x"))

    _assert_busy(lane)


def _no_access(path: pathlib.Path) -> None:
    path.chmod(0)


def _bad_utf8(path: pathlib.Path) -> None:
    path.write_bytes(b"# Status\n\n## State\nDONE\n\n## Summary\n\xff\xfe\n")


def _no_state(path: pathlib.Path) -> None:
    path.write_text("# Status\n\n## Summary\nText.\n", encoding="utf-8")


@pytest.mark.rule("DISC-01")
@pytest.mark.parametrize(
    ("file", "spoil"),
    [
        pytest.param("tasks/TASK-001-only/status.md", _no_access, id="status.md without read access"),
        pytest.param("tasks/TASK-001-only/status.md", _bad_utf8, id="status.md not valid UTF-8"),
        pytest.param("tasks/TASK-001-only/status.md", _no_state, id="status.md without a state"),
        pytest.param("release-state.md", _no_access, id="release-state.md without read access"),
        pytest.param("tasks/queues/coder_backlog.md", _no_access, id="queue without read access"),
    ],
)
def test_an_input_that_cannot_be_read_makes_the_chain_busy(lane, file, spoil):
    _queue(lane, "coder", ("TASK-001-only", "DONE", "x"))
    spoil(lane.project / file)

    _assert_busy(lane)


@pytest.mark.rule("DISC-01")
def test_the_chain_is_busy_when_its_tasks_states_cannot_be_read_at_all(lane):
    _queue(lane, "coder", ("TASK-001-only", "DONE", "x"))
    failing_reader = """\
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() { [[ "${2:-}" != task-states ]] || return 1; real_pp_run_ops "$@"; }"""

    result = lane.run(f"{{ {failing_reader}\n_disc_chain_idle demo; }}")

    assert result.returncode == NO_WORK, result.stderr


@pytest.mark.rule("DISC-01")
def test_a_nul_byte_in_a_queue_does_not_hide_its_unfinished_task(lane):
    queue = _queue(lane, "coder", ("TASK-001-only", "WORKING", "W"))
    queue.write_bytes(queue.read_bytes() + b"\0\n")

    _assert_busy(lane)


@pytest.mark.rule("DISC-01")
@pytest.mark.parametrize("queue", ["empty", "missing", "only a finished task"])
def test_an_empty_or_missing_queue_or_one_of_finished_tasks_leaves_the_chain_idle(lane, queue):
    path = lane.project / "tasks/queues/coder_backlog.md"
    path.unlink(missing_ok=True)
    if queue == "empty":
        path.write_text("", encoding="utf-8")
    elif queue == "only a finished task":
        _queue(lane, "coder", ("TASK-001-only", "DONE", " "))

    result = lane.run("_disc_chain_idle demo")

    assert result.returncode == 0, result.stderr


# --- the version ceilings ---------------------------------------------------


def _check_ceiling(lane: Lane, versioning: str, version: str) -> tuple[bool, list[str]]:
    """Whether *version* may be queued under these [versioning] lines, and the lines printed about it."""
    (lane.project / "project.cfg").write_text(
        f"[project]\nproject_name = demo\nworkflow_type = release\n\n[versioning]\n{versioning}\n",
        encoding="utf-8",
    )
    result = lane.run(f"_disc_check_ceiling_and_log demo {version} test")
    assert result.returncode in (0, NO_WORK), result.stderr
    return result.returncode == 0, result.stderr.splitlines()


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("versioning", "version", "ceiling"),
    [
        pytest.param("", "v0.0.22", "max_patch=21", id="patch over the default"),
        pytest.param("", "v0.14.0", "max_minor=13", id="minor over the default"),
        pytest.param("", "v1.0.0", "max_major=0", id="major over the default"),
        pytest.param("max_patch =\nmax_minor =\nmax_major =", "v1.0.0", "max_major=0", id="empty values"),
        pytest.param("max_patch = 3", "v0.1.4", "max_patch=3", id="patch over a set number"),
        pytest.param("max_patch = none\nmax_major = none", "v2.14.0", "max_minor=13", id="only the others lifted"),
    ],
)
def test_a_version_over_a_ceiling_is_refused_in_one_line_naming_it(
    lane,
    versioning,
    version,
    ceiling,
):
    allowed, lines = _check_ceiling(lane, versioning, version)

    assert not allowed
    assert len(refusals(lines, version, ceiling)) == 1


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("versioning", "version"),
    [
        pytest.param("", "v0.13.21", id="at the defaults"),
        pytest.param("max_patch = none\nmax_minor = none\nmax_major = none", "v7.99.300", id="every cap lifted"),
    ],
)
def test_a_version_within_every_ceiling_is_allowed(lane, versioning, version):
    allowed, lines = _check_ceiling(lane, versioning, version)

    assert allowed, lines


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(("key", "value"), [("max_major", "O"), ("max_minor", "-1"), ("max_patch", "unlimited")])
def test_a_malformed_ceiling_refuses_every_version_and_names_its_file_key_and_value(
    lane,
    key,
    value,
):
    allowed, lines = _check_ceiling(lane, f"{key} = {value}", "v0.0.1")

    assert not allowed
    cfg = str(lane.project / "project.cfg")
    assert len([line for line in lines if cfg in line and key in line and f"'{value}'" in line]) == 1


# --- the remote tag check ---------------------------------------------------


@pytest.mark.rule("DISC-13")
def test_a_release_tag_only_the_remote_has_counts_as_taken(lane, throwaway_repo):
    throwaway_repo.remote_git("tag", "ai_v0.1.2", "ai_main")

    result = lane.run(f"_disc_git_tag_exists ai_v0.1.2 '{throwaway_repo.tree}' demo")

    assert result.returncode == 0, result.stderr


@pytest.mark.rule("VER-05")
@pytest.mark.parametrize(
    ("dev_tree", "found"),
    [("", True), ("plain-folder", False)],
    ids=["none named reads the current folder's repository", "a folder that is no repository has no tag"],
)
def test_a_tag_is_read_from_the_named_dev_tree_alone_and_from_the_current_folder_only_when_none_is_named(
    lane, throwaway_repo, tmp_path, dev_tree, found
):
    throwaway_repo.git("tag", "ai_v0.1.1", "ai_main")
    folder = tmp_path / dev_tree if dev_tree else ""
    if folder:
        folder.mkdir()

    result = lane.run(
        f"PGAI_GIT_LOCAL_ONLY=1 _disc_git_tag_exists ai_v0.1.1 '{folder}' demo",
        extra_env={"GIT_CEILING_DIRECTORIES": str(tmp_path)},
        cwd=throwaway_repo.tree,
    )

    assert (result.returncode == 0) == found, result.stderr
