"""Tests of team/scripts/cleanup/purge-old-files.sh."""

from __future__ import annotations

import os
import pathlib
import tarfile
import time
from collections.abc import Callable, Iterable

import pytest

from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "projects/project-a"
OLD = 40 * 24 * 3600
RECENT = 24 * 3600


def _run(
    tmp_path: pathlib.Path, root: pathlib.Path, arguments: str = "", *, path_dirs: Iterable[pathlib.Path] = ()
) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, f"bash scripts/cleanup/purge-old-files.sh {arguments}", base_env=env)


def _set_age(path: pathlib.Path, age: float) -> pathlib.Path:
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def _file(path: pathlib.Path, text: str = "text\n") -> pathlib.Path:
    """Write *text* to *path*, last changed longer ago than every retention default."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return _set_age(path, OLD)


def _task(root: pathlib.Path, number: int, state: str = "DONE") -> pathlib.Path:
    folder = root / PROJECT / f"tasks/CODER-20260101-{number:03d}-work"
    _file(folder / "status.md", f"## State\n{state}\n")
    _file(folder / "artifacts/result.md")
    _set_age(folder / "artifacts", OLD)
    return _set_age(folder, OLD)


def _shipped_bundle(root: pathlib.Path, version: str) -> pathlib.Path:
    _file(root / PROJECT / f"release-notes/{version}.md")
    return _file(root / PROJECT / f"requirements/{version}-bugfix-bundle-1.md", "## Status\ndone\n")


def _eligible_items(root: pathlib.Path) -> list[pathlib.Path]:
    """One old, finished item of every category, a legacy `superseded` one of both intake kinds included."""
    project = root / PROJECT
    return [
        _task(root, 901),
        _task(root, 902, "WONT-DO"),
        _file(project / "logs/debug/archive/20260101-coder.log"),
        _shipped_bundle(root, "v1.0.0"),
        _file(project / "bugs/BUG-0901-fixed.md", "## Status\ndone\n"),
        _file(project / "bugs/BUG-0902-legacy.md", "## Status\nsuperseded\n"),
        _file(project / "priority/PRIORITY-0901-built.md", "## Status\nwont-do\n"),
        _file(project / "priority/PRIORITY-0902-legacy.md", "## Status\nsuperseded\n"),
    ]


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _missing(before: dict[str, bytes], root: pathlib.Path) -> dict[str, bytes]:
    """The files of *before* that are gone from *root* or changed there."""
    after = _files(root)
    return {name: content for name, content in before.items() if after.get(name) != content}


@pytest.mark.rule("CLEAN-03")
@pytest.mark.parametrize("arguments", ["", "--archive"])
def test_nothing_is_deleted_without_apply(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, arguments: str
) -> None:
    _eligible_items(two_project_root)
    before = _files(two_project_root)

    result = _run(tmp_path, two_project_root, arguments)

    assert result.returncode == 0, result.stderr
    assert "BUG-0901-fixed.md" in result.stdout
    assert _missing(before, two_project_root) == {}


@pytest.mark.rule("CLEAN-03")
def test_apply_deletes_old_finished_items_and_a_blocked_task_only_on_request(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    items = [*_eligible_items(two_project_root), _task(two_project_root, 903, "BLOCKED")]

    result = _run(tmp_path, two_project_root, "--apply --include-blocked")

    assert result.returncode == 0, result.stderr
    assert [item.name for item in items if item.exists()] == []


def _naming(root: pathlib.Path, number: int, state: str, prerequisites: str) -> pathlib.Path:
    """An old task in *state* whose README carries *prerequisites* under ``## Prerequisites``."""
    task = _task(root, number, state)
    _file(task / "README.md", f"# Task\n\n## Prerequisites\n{prerequisites}\n\n## Goal\nx\n")
    return _set_age(task, OLD)


def _finish(task: pathlib.Path) -> None:
    _file(task / "status.md", "## State\nDONE\n")
    _set_age(task, OLD)


def _purge_line(output: str, task: pathlib.Path) -> str:
    """The one line of *output* that reports *task*, or '' when none does."""
    lines = [line for line in output.splitlines() if line.split(" (", 1)[0].endswith(f" {task}")]
    assert len(lines) <= 1, lines
    return lines[0] if lines else ""


def _archived_names(root: pathlib.Path) -> list[str]:
    """Every member name of every purge archive under *root*."""
    names: list[str] = []
    for tarball in sorted(root.glob("archive/purge-*.tar.gz")):
        with tarfile.open(tarball) as archive:
            names.extend(archive.getnames())
    return names


def _blocked_task(root: pathlib.Path) -> pathlib.Path:
    return _task(root, 1, "BLOCKED")


def _task_of_the_open_rc(root: pathlib.Path) -> pathlib.Path:
    task = _task(root, 1)
    state = root / PROJECT / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("## Active RC\nnone", "## Active RC\nv1.4.0"))
    _file(root / PROJECT / "requirements/v1.4.0-bugfix-bundle-1.md", f"## Status\nrunning\n\n- {task.name}\n")
    return task


def _recent_task(root: pathlib.Path) -> pathlib.Path:
    return _set_age(_task(root, 1), RECENT)


def _old_task_folder_with_a_recent_status(root: pathlib.Path) -> pathlib.Path:
    task = _task(root, 1)
    _set_age(task / "status.md", RECENT)
    return task


def _bundle_without_release_notes(root: pathlib.Path) -> pathlib.Path:
    return _file(root / PROJECT / "requirements/v1.3.0-bugfix-bundle-1.md", "## Status\ndone\n")


@pytest.mark.rule("CLEAN-03")
@pytest.mark.parametrize(
    "protected",
    [
        _blocked_task,
        _task_of_the_open_rc,
        _recent_task,
        _old_task_folder_with_a_recent_status,
        _bundle_without_release_notes,
    ],
)
def test_apply_never_touches_a_protected_item(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, protected: Callable[[pathlib.Path], pathlib.Path]
) -> None:
    item = protected(two_project_root)
    eligible = _task(two_project_root, 901)

    result = _run(tmp_path, two_project_root, "--apply")

    assert result.returncode == 0, result.stderr
    assert (item.exists(), eligible.exists()) == (True, False)


@pytest.mark.rule("CLEAN-03")
@pytest.mark.parametrize(
    ("needed_state", "naming_state", "written", "arguments"),
    [
        pytest.param("DONE", "WAITING", "- {needed}\n- {other}", "--apply", id="waiting-list-lines"),
        pytest.param("DONE", "BACKLOG", "{needed}, {other}", "--apply", id="backlog-comma-separated"),
        pytest.param("DONE", "BLOCKED", "- {needed}", "--apply", id="blocked-naming-task"),
        pytest.param("DONE", "WAITING", "- {needed}\n- {other}", "--archive --apply", id="archive"),
        pytest.param("BLOCKED", "WAITING", "- {needed}", "--apply --include-blocked", id="include-blocked"),
    ],
)
def test_a_task_an_unfinished_task_names_as_a_prerequisite_is_kept_until_nothing_unfinished_names_it(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    needed_state: str,
    naming_state: str,
    written: str,
    arguments: str,
) -> None:
    root = two_project_root
    needed = _task(root, 1, needed_state)
    other = _task(root, 2, "BLOCKED")
    naming = _naming(root, 3, naming_state, written.format(needed=needed.name, other=other.name))
    named_by_a_finished_task = _task(root, 4)
    finished_namer = _naming(root, 5, "DONE", f"- {named_by_a_finished_task.name}")
    eligible = _task(root, 901)

    kept = _run(tmp_path, root, f"{arguments} --verbose")

    assert kept.returncode == 0, kept.stderr
    line = _purge_line(kept.stdout, needed)
    assert line.startswith(f"[SKIP] {needed} ") and naming.name in line, kept.stdout
    assert [task.exists() for task in (needed, named_by_a_finished_task, finished_namer, eligible)] == [
        True,
        False,
        False,
        False,
    ]
    archived = _archived_names(root)
    assert (bool(archived), [name for name in archived if needed.name in name]) == ("--archive" in arguments, [])

    _finish(naming)
    taken = _run(tmp_path, root, arguments)

    assert taken.returncode == 0, taken.stderr
    assert not needed.exists()


@pytest.mark.rule("CLEAN-03")
def test_the_preview_shows_a_task_an_unfinished_task_names_as_kept(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    needed = _task(two_project_root, 1)
    blocked = _task(two_project_root, 2, "BLOCKED")
    naming = _naming(two_project_root, 3, "WAITING", f"- {needed.name}\n- {blocked.name}")

    result = _run(tmp_path, two_project_root, "--verbose")

    assert result.returncode == 0, result.stderr
    line = _purge_line(result.stdout, needed)
    assert line.startswith(f"[SKIP] {needed} ") and naming.name in line, result.stdout
    assert _purge_line(result.stdout, blocked).startswith(f"[SKIP blocked] {blocked} "), result.stdout


@pytest.mark.rule("CLEAN-03")
def test_a_failed_read_of_the_needed_tasks_purges_no_task_folder_and_leaves_the_other_categories_running(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    task = _task(two_project_root, 901)
    bug = _file(two_project_root / PROJECT / "bugs/BUG-0901-fixed.md", "## Status\ndone\n")
    recording_shims.add(
        "python3",
        body=f'[[ " $* " == *" needed_tasks "* ]] && exit 3\nexec {real_command("python3")} "$@"',
    )

    result = _run(tmp_path, two_project_root, "--apply", path_dirs=[recording_shims.bin_dir])

    assert result.returncode == 0, result.stderr
    assert (task.exists(), bug.exists()) == (True, False)
    output = result.stdout + result.stderr
    said = [line for line in output.splitlines() if "needed_tasks" in line and f"{two_project_root / PROJECT} " in line]
    assert len(said) == 1, output


@pytest.mark.rule("CLEAN-03")
def test_a_task_of_the_open_rc_is_kept_under_a_root_whose_path_holds_a_space(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    root = two_project_root.rename(tmp_path / "my kanban")
    item = _task_of_the_open_rc(root)
    second = _task(root, 2)
    _file(root / PROJECT / "requirements/v1.4.0-priority-bundle-2.md", f"## Status\nrunning\n\n- {second.name}\n")
    eligible = _task(root, 901)

    result = _run(tmp_path, root, "--apply --verbose")

    assert result.returncode == 0, result.stderr
    assert (item.exists(), second.exists(), eligible.exists()) == (True, True, False)
    assert f"[SKIP active-RC] {item}" in result.stdout


@pytest.mark.rule("CLEAN-03")
def test_an_open_rc_with_no_bundle_protects_no_task_and_reports_no_error(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    state = two_project_root / PROJECT / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("## Active RC\nnone", "## Active RC\nv1.4.0"))
    eligible = _task(two_project_root, 901)

    result = _run(tmp_path, two_project_root, "--apply")

    assert result.returncode == 0, result.stderr
    assert not eligible.exists()
    assert "ERROR" not in result.stdout + result.stderr


@pytest.mark.rule("CLEAN-03")
def test_a_task_with_a_file_changed_within_the_retention_is_kept_by_the_preview_and_the_run_alike(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    kept = _task(two_project_root, 1)
    patch = _file(kept / "artifacts/block-evidence/dirty.patch")
    _set_age(patch, 3 * 24 * 3600)
    _set_age(kept / "artifacts/block-evidence", OLD)
    _set_age(kept / "artifacts", OLD)
    _set_age(kept, OLD)
    eligible = _task(two_project_root, 901)

    preview = _run(tmp_path, two_project_root, "--tasks-days 7")
    result = _run(tmp_path, two_project_root, "--tasks-days 7 --apply --verbose")

    assert (preview.returncode, result.returncode) == (0, 0), preview.stderr + result.stderr
    assert f"[WOULD PURGE] {kept}" not in preview.stdout
    assert f"[WOULD PURGE] {eligible}" in preview.stdout
    assert f"[SKIP] {kept} (holds a file changed within 7 days)" in result.stdout
    assert (kept.exists(), eligible.exists()) == (True, False)


@pytest.mark.rule("CLEAN-03")
def test_apply_never_touches_framework_files(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> None:
    project = two_project_root / PROJECT
    finished = "## Status\ndone\n\n## State\nDONE\n"
    for name in ("bugs/README.md", "priority/README.md", "requirements/README.md", "tasks/README.md"):
        _file(project / name, finished)
    for name in (".git/config", "hooks/post-release.sh", "workflows/release/workflow.cfg"):
        _file(project / name, finished)
    for name in ("project.cfg", "release-state.md"):
        _set_age(project / name, OLD)
    before = _files(two_project_root)
    eligible = _task(two_project_root, 901)

    result = _run(tmp_path, two_project_root, "--apply --include-blocked")

    assert result.returncode == 0, result.stderr
    assert not eligible.exists()
    assert _missing(before, two_project_root) == {}


@pytest.mark.rule("CLEAN-03")
def test_a_failed_tarball_aborts_before_any_delete(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    _eligible_items(two_project_root)
    before = _files(two_project_root)
    tar = recording_shims.add("tar", stderr="tar: no space left\n", exit_code=2)

    result = _run(tmp_path, two_project_root, "--archive --apply", path_dirs=[recording_shims.bin_dir])

    assert result.returncode == 1, result.stdout
    assert len(tar.calls) == 1
    assert _missing(before, two_project_root) == {}


@pytest.mark.rule("CLEAN-03")
@pytest.mark.parametrize(
    "name",
    [
        "bugs/BUG-0001-a fix with spaces.md",
        "bugs/BUG-0001-fix (copy).md",
        "logs/debug/archive/20260101-coder.log (1)",
        "logs/debug/archive/notes (old) (2)",
    ],
)
def test_archive_and_apply_deletes_only_files_the_archive_holds(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, name: str
) -> None:
    item = _file(two_project_root / PROJECT / name, "## Status\ndone\n")
    _task(two_project_root, 901)
    before = _files(two_project_root)

    result = _run(tmp_path, two_project_root, "--archive --apply")

    assert result.returncode == 0, result.stderr
    assert "[WARN]" not in result.stdout + result.stderr
    assert not item.exists()
    (tarball,) = (two_project_root / "archive").glob("purge-*.tar.gz")
    held = tmp_path / "held"
    with tarfile.open(tarball) as archive:
        archive.extractall(held, filter="data")
    deleted = _missing(before, two_project_root)
    assert f"{PROJECT}/tasks/CODER-20260101-901-work/status.md" in deleted
    assert {path for path, content in deleted.items() if _files(held).get(path) != content} == set()


@pytest.mark.rule("CLEAN-03")
def test_no_archive_is_written_when_no_item_is_old_enough(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    item = _recent_task(two_project_root)

    result = _run(tmp_path, two_project_root, "--archive --apply")

    assert result.returncode == 0, result.stderr
    assert item.exists()
    assert list(two_project_root.rglob("purge-*.tar.gz")) == []


@pytest.mark.rule("CLEAN-03")
def test_every_item_archive_and_apply_deletes_is_in_the_archive_whatever_its_category(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    items = [*_eligible_items(two_project_root), _task(two_project_root, 903, "BLOCKED")]
    before = _files(two_project_root)

    result = _run(tmp_path, two_project_root, "--archive --apply --include-blocked")

    assert result.returncode == 0, result.stderr
    assert [item.name for item in items if item.exists()] == []
    (tarball,) = (two_project_root / "archive").glob("purge-*.tar.gz")
    held = tmp_path / "held"
    with tarfile.open(tarball) as archive:
        archive.extractall(held, filter="data")
    kept = _files(held)
    assert {path for path, content in _missing(before, two_project_root).items() if kept.get(path) != content} == set()


@pytest.mark.rule("CLEAN-03")
def test_an_item_that_cannot_be_copied_for_the_archive_aborts_before_any_delete(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, recording_shims: RecordingShims
) -> None:
    _eligible_items(two_project_root)
    before = _files(two_project_root)
    copy = recording_shims.add(
        "cp", body='[[ "$*" == *BUG-0901* ]] && { echo "cp: no space left" >&2; exit 1; }\nexec /usr/bin/cp "$@"'
    )

    result = _run(tmp_path, two_project_root, "--archive --apply", path_dirs=[recording_shims.bin_dir])

    assert any("BUG-0901" in " ".join(call) for call in copy.calls), "the item was never copied"
    assert result.returncode == 1, result.stdout
    assert _missing(before, two_project_root) == {}
