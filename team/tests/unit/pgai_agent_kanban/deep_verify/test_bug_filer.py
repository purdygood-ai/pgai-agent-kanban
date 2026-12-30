"""pgai_agent_kanban/deep_verify/bug_filer.py: one bug per failed check, none while a live bug covers it."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.deep_verify.bug_filer import (
    CheckFilingResult,
    FilingResult,
    file_or_cite_bug,
    file_or_cite_check,
)
from pgai_agent_kanban.deep_verify.hook_result import FailedCheck


@pytest.fixture
def bugs_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    folder = tmp_path / "bugs"
    folder.mkdir()
    return folder


def _file_check(bugs_dir: pathlib.Path, name: str, *, reason: str = "exit 1", run: int = 1) -> CheckFilingResult:
    """Hand the filer the failed check *name* of the hook's run number *run*."""
    return file_or_cite_check(
        str(bugs_dir),
        project="demo",
        version=f"v1.0.{run}",
        commit=f"{run:07x}",
        check=FailedCheck(name=name, reason=reason, log_path=f"/logs/run-{run}/{run}.log"),
        hook="/srv/hook.sh",
        hook_source="kanban-side",
    )


def _file_lane(bugs_dir: pathlib.Path, output: str, *, run: int = 1) -> FilingResult:
    """Hand the filer the output of the image-build lane's run number *run*."""
    return file_or_cite_bug(
        str(bugs_dir), project="demo", version=f"v1.0.{run}", commit=f"{run:07x}", output_text=output
    )


def _rename(bug_path: str | None) -> pathlib.Path:
    """Give a filed bug another title in its file name, so only the key it records still says what it covers."""
    assert bug_path is not None
    path = pathlib.Path(bug_path)
    return path.rename(path.with_name("BUG-0001-retitled-by-hand.md"))


def _contents(bugs_dir: pathlib.Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in bugs_dir.glob("BUG-*")}


@pytest.mark.rule("INTAKE-06")
def test_a_check_that_fails_again_for_another_reason_adds_nothing(bugs_dir):
    first = _file_check(bugs_dir, "matrix/gcc", reason="exit 1", run=1)
    _rename(first.bug_path)
    before = _contents(bugs_dir)

    again = _file_check(bugs_dir, "matrix/gcc", reason="time limit passed", run=2)

    assert (first.outcome, again.outcome, again.bug_id) == ("filed", "duplicate", first.bug_id)
    assert _contents(bugs_dir) == before


@pytest.mark.rule("INTAKE-06", "TEST-23")
@pytest.mark.parametrize(
    ("covered", "failed"),
    [
        pytest.param("matrix/gcc", "matrix/clang", id="other-word"),
        pytest.param("matrix/python-2", "matrix/python-3", id="other-number"),
        pytest.param(
            "cold-test/test_dashboard_smoke_container.py/test_every_pane_draws[docker-debian]",
            "cold-test/test_dashboard_smoke_container.py/test_every_pane_closes[docker-debian]",
            id="long-names-with-one-beginning",
        ),
    ],
)
def test_a_live_bug_of_one_check_does_not_cover_another_check(bugs_dir, covered, failed):
    first = _file_check(bugs_dir, covered)

    second = _file_check(bugs_dir, failed)

    assert (first.outcome, second.outcome) == ("filed", "filed")
    assert first.bug_id != second.bug_id
    assert len(_contents(bugs_dir)) == 2


def _failed_build(flavor: str, step: str) -> str:
    return f"E  Failed: docker build of docker/{flavor}/Dockerfile failed (exit 1) at step: {step}; see the log\n"


def _failed_test(name: str, message: str) -> str:
    return f"FAILED tests/cold/{name} - {message}\n"


@pytest.mark.rule("INTAKE-06")
@pytest.mark.parametrize(
    ("first_run", "same_defect", "other_defect"),
    [
        pytest.param(
            _failed_build("debian", "RUN apt-get update"),
            _failed_build("debian", "COPY . /app"),
            _failed_build("alpine", "RUN apk update"),
            id="image-that-does-not-build",
        ),
        pytest.param(
            _failed_test("test_doctor.py::test_answers", "no answer"),
            _failed_test("test_doctor.py::test_answers", "wrong answer"),
            _failed_test("test_launcher.py::test_starts", "no start"),
            id="test-that-fails",
        ),
    ],
)
def test_the_build_lane_files_one_bug_per_failing_image_or_test(bugs_dir, first_run, same_defect, other_defect):
    first = _file_lane(bugs_dir, first_run, run=1)
    _rename(first.bug_path)
    before = _contents(bugs_dir)

    again = _file_lane(bugs_dir, same_defect, run=2)

    assert (first.outcome, again.outcome, again.bug_id) == ("filed", "duplicate", first.bug_id)
    assert _contents(bugs_dir) == before

    other = _file_lane(bugs_dir, other_defect, run=3)

    assert other.outcome == "filed"
    assert len(_contents(bugs_dir)) == 2
