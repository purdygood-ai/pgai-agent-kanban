"""Tests of scripts/lib/wake_task_id_gate.sh: the approval gate as a prerequisite of the release task."""

from __future__ import annotations

import pathlib
import shlex
import sys

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

GATE = "HUMAN-APPROVE-v1.4.0-003"


@pytest.mark.rule("SHIP-12")
@pytest.mark.parametrize(("state", "waits"), [("BACKLOG", True), ("WAITING", True), ("DONE", False), ("WONT-DO", True)])
def test_the_release_task_waits_until_its_gate_is_approved(tmp_path: pathlib.Path, state: str, waits: bool):
    tasks = tmp_path / "root" / "projects" / "demo" / "tasks"
    gate, release = tasks / GATE, tasks / "CM-20260110-009-release"
    gate.mkdir(parents=True)
    release.mkdir()
    (gate / "README.md").write_text("# Gate\n\n## Release Version\nv1.4.0\n", encoding="utf-8")
    (gate / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    (release / "README.md").write_text(f"# Release\n\n## Prerequisites\n- {GATE}\n", encoding="utf-8")
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"TASKS_ROOT": str(tasks)})

    result = run_bash(
        tmp_path,
        f"source scripts/lib/wake_task_id_gate.sh && check_prerequisites '{release / 'README.md'}'",
        base_env=env,
    )

    assert (result.returncode, result.stdout.strip()) == ((1, f"{GATE}:{state}") if waits else (0, ""))


TASK = "CODER-20260110-001-add-login"
PREREQUISITE = "CODER-20260110-002-add-users"
def _add_task(tasks: pathlib.Path, task_id: str, state_body: str, prerequisites: str = "none") -> pathlib.Path:
    """Create *task_id* under *tasks* with this ``## State`` body and these prerequisites; return its README."""
    folder = tasks / task_id
    folder.mkdir(parents=True)
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state_body}\n\n## Summary\nnone\n", encoding="utf-8")
    readme = folder / "README.md"
    readme.write_text(f"# Task\n\n## Prerequisites\n{prerequisites}\n\n## Goal\nWork.\n", encoding="utf-8")
    return readme


def _gate(tmp_path: pathlib.Path, tasks: pathlib.Path, script: str) -> BashResult:
    """Run *script* with the task-state libraries of the wake loaded over *tasks*."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "TASKS_ROOT": str(tasks),
            "BACKLOG": str(tasks / "queues" / "coder_backlog.md"),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(tasks.parents[2]),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    prelude = make_log_stub_fragment(tmp_path / "wake.log") + "\nsource scripts/lib/wake_task_state.sh\n"
    return run_bash(tmp_path, prelude + script, base_env=env)


def _unmet(tmp_path: pathlib.Path, tasks: pathlib.Path, readmes: dict[str, pathlib.Path]) -> set[str]:
    """The names in *readmes* whose task has a prerequisite that is not met."""
    script = "\n".join(f"check_prerequisites '{path}' >/dev/null || echo '{name}'" for name, path in readmes.items())
    result = _gate(tmp_path, tasks, script)
    assert result.returncode == 0, result.stderr
    return set(result.stdout.splitlines())


@pytest.fixture
def tasks(tmp_path: pathlib.Path) -> pathlib.Path:
    """The empty tasks folder of one project."""
    folder = tmp_path / "root" / "projects" / "demo" / "tasks"
    (folder / "queues").mkdir(parents=True)
    return folder


@pytest.mark.rule("TASK-07")
def test_only_a_done_or_wont_do_prerequisite_is_met(tmp_path: pathlib.Path, tasks: pathlib.Path):
    states = ["BACKLOG", "WAITING", "WORKING", "BLOCKED", "DONE", "WONT-DO"]
    readmes = {}
    for number, state in enumerate(states, start=11):
        needed = f"CODER-20260110-0{number}-needed"
        _add_task(tasks, needed, state)
        readmes[state] = _add_task(tasks, f"CODER-20260111-0{number}-step", "BACKLOG", f"- {needed}")
    readmes["no prerequisite"] = _add_task(tasks, TASK, "BACKLOG")
    readmes["one of two"] = _add_task(
        tasks, PREREQUISITE, "BACKLOG", "- CODER-20260110-015-needed\n- CODER-20260110-013-needed"
    )

    assert _unmet(tmp_path, tasks, readmes) == {"BACKLOG", "WAITING", "WORKING", "BLOCKED", "one of two"}


@pytest.mark.rule("TASK-07")
def test_an_archived_prerequisite_is_met_and_an_unknown_one_is_not(tmp_path: pathlib.Path, tasks: pathlib.Path):
    archived = tasks.parents[2] / "archive" / "demo" / "tasks"
    _add_task(archived, PREREQUISITE, "DONE")
    readmes = {
        "archived": _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}"),
        "unknown": _add_task(tasks, "CODER-20260110-003-add-reset", "BACKLOG", "- CODER-20260110-009-gone"),
    }
    assert _unmet(tmp_path, tasks, readmes) == {"unknown"}


@pytest.mark.rule("TASK-07")
def test_a_task_that_names_itself_as_prerequisite_is_not_ready(tmp_path: pathlib.Path, tasks: pathlib.Path):
    readmes = {"itself": _add_task(tasks, TASK, "BACKLOG", f"- {TASK}")}
    assert _unmet(tmp_path, tasks, readmes) == {"itself"}


@pytest.mark.rule("TASK-07")
def test_a_prerequisite_whose_state_cannot_be_read_is_not_met(tmp_path: pathlib.Path, tasks: pathlib.Path):
    _add_task(tasks, PREREQUISITE, "DONE")
    (tasks / PREREQUISITE / "status.md").write_text("# Status\n\n## Summary\nDONE\n", encoding="utf-8")
    readmes = {"no state heading": _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}")}
    assert _unmet(tmp_path, tasks, readmes) == {"no state heading"}


@pytest.mark.rule("TASK-07")
def test_every_prerequisite_on_a_line_that_names_several_must_be_met(tmp_path: pathlib.Path, tasks: pathlib.Path):
    finished, unfinished = PREREQUISITE, "CODER-20260110-003-add-reset"
    _add_task(tasks, finished, "DONE")
    _add_task(tasks, unfinished, "WORKING")
    readmes = {
        "the last one is not": _add_task(tasks, TASK, "BACKLOG", f"- {finished}, {unfinished}"),
        "all are": _add_task(tasks, "CODER-20260110-004-add-help", "BACKLOG", f"- {finished}, {finished}"),
    }
    assert _unmet(tmp_path, tasks, readmes) == {"the last one is not"}


@pytest.mark.rule("TASK-07")
def test_a_missing_prerequisite_is_not_met_when_the_archive_cannot_be_read(tmp_path: pathlib.Path, tasks: pathlib.Path):
    readme = _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}")
    # The library asks the archive through the caller's own runner when it has one.
    result = _gate(tmp_path, tasks, f"pp_run_ops() {{ return 3; }}\ncheck_prerequisites '{readme}'")
    assert (result.returncode, result.stdout) == (1, f"{PREREQUISITE}:MISSING\n"), result.stderr


@pytest.mark.rule("TASK-07")
def test_no_prerequisite_is_met_when_the_read_of_their_states_fails(
    tmp_path: pathlib.Path, tasks: pathlib.Path, recording_shims: RecordingShims
):
    _add_task(tasks, PREREQUISITE, "WORKING")
    readme = _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}")
    python = recording_shims.add(
        "python3",
        body=f'case " $* " in *" --records "*) exit 1 ;; esac\nexec {shlex.quote(sys.executable)} "$@"',
    )

    result = _gate(tmp_path, tasks, f"PATH='{recording_shims.bin_dir}':\"$PATH\"\ncheck_prerequisites '{readme}'")

    assert any("--records" in call for call in python.calls)
    assert result.returncode == 1 and result.stdout.startswith(f"{PREREQUISITE}:"), result.stderr


@pytest.mark.rule("TASK-07")
@pytest.mark.parametrize(
    "body",
    [
        "done",
        "DONE <!-- merged -->",
        "<!-- One of the six -->\nDONE",
        "<!-- Finished by hand:\nthe work was merged\nbefore the wake saw it -->\nWONT-DO",
    ],
    ids=["lower-case", "comment-after", "comment-above", "long-comment-above"],
)
def test_a_done_prerequisite_is_met_however_its_state_body_is_written(
    tmp_path: pathlib.Path, tasks: pathlib.Path, body: str
):
    _add_task(tasks, PREREQUISITE, body)
    readmes = {"done": _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}")}
    assert _unmet(tmp_path, tasks, readmes) == set()


@pytest.mark.rule("TASK-07")
@pytest.mark.parametrize(
    "body", ["WORKING <!-- DONE soon -->", "", "<!-- DONE -->"], ids=["done-in-a-comment", "empty", "only-a-comment"]
)
def test_a_prerequisite_whose_state_is_not_finished_outside_its_comments_is_not_met(
    tmp_path: pathlib.Path, tasks: pathlib.Path, body: str
):
    _add_task(tasks, PREREQUISITE, body)
    readmes = {"waiting": _add_task(tasks, TASK, "BACKLOG", f"- {PREREQUISITE}")}
    assert _unmet(tmp_path, tasks, readmes) == {"waiting"}


@pytest.mark.rule("TASK-08")
@pytest.mark.parametrize("bad_id", ["..", "../x", "a.b"])
def test_a_malformed_prerequisite_id_is_refused_by_name_and_never_used_as_a_path(
    tmp_path: pathlib.Path, tasks: pathlib.Path, bad_id: str
):
    # The id used as a path would find a finished task, and the prerequisite would read as met.
    trap = tasks / bad_id
    trap.mkdir(exist_ok=True)
    (trap / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    _add_task(tasks, PREREQUISITE, "WORKING")
    readme = _add_task(tasks, TASK, "BACKLOG", f"- {bad_id}\n- {PREREQUISITE}")

    result = _gate(tmp_path, tasks, f"check_prerequisites '{readme}'")

    refusal = parse_error_contract(result.stderr)
    assert result.returncode == 1 and refusal, result.stderr
    assert str(readme) in refusal["message"] and f"'{bad_id}'" in refusal["message"]
    # The well-formed entry beside it is still read.
    assert f"{PREREQUISITE}:WORKING" in result.stdout.splitlines()


@pytest.mark.rule("TASK-08")
def test_malformed_queue_ids_are_refused_by_line_while_the_next_good_entry_is_served(
    tmp_path: pathlib.Path, tasks: pathlib.Path
):
    bad_ids = ["..", "../x", "a.b"]
    for bad_id in bad_ids:
        (tasks / bad_id).mkdir(exist_ok=True)
        (tasks / bad_id / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    _add_task(tasks, TASK, "BACKLOG")
    queue = tasks / "queues" / "coder_backlog.md"
    lines = ["# CODER Backlog", "", *(f"- [ ] {bad_id} a step" for bad_id in bad_ids), f"- [ ] {TASK} a step"]
    queue.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = _gate(tmp_path, tasks, "get_first_pending_task")

    assert (result.returncode, result.stdout) == (0, f"{TASK}\n"), result.stderr
    messages = [line for line in result.stderr.splitlines() if line.startswith("message:")]
    named = [(bad_id, f"{queue} line {number} ") for number, bad_id in enumerate(bad_ids, start=3)]
    assert len(messages) == 3
    assert all(bad_id in text and place in text for (bad_id, place), text in zip(named, messages, strict=True))
