"""Tests of the operation routes: what a route adds before it runs the shared function."""

from __future__ import annotations

import pathlib
import re
import shlex

import pytest

from pgai_agent_kanban.lib.filename_contract import filename_semantics_eligible
from tests.fixtures.golden_board import PROJECT_NAME, build_synthetic_board, task_ids_by_state
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.served_root import serve
from tests.fixtures.tree_snapshot import changes, snapshot
from tests.fixtures.two_project import PROJECT_A, build_two_project_root
from tests.unit.shell_harness import run_bash

TASKS = task_ids_by_state()


@pytest.mark.rule("API-03")
@pytest.mark.parametrize(
    "until",
    ["v1.2.3", "v1.2.3\n"],
    ids=["a-version", "a-trailing-newline"],
)
def test_defer_gives_the_same_result_from_the_route_and_from_its_script(
    until: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, api, _stderr = _defer_twice(until, tmp_path, monkeypatch)
    assert snapshot(api / "projects") == snapshot(cli / "projects")


@pytest.mark.rule("API-03")
@pytest.mark.parametrize(
    ("until", "error"),
    [
        ("v1.2", "defer.until_malformed"),
        ("v1.2.3 ", "defer.until_malformed"),
        ("v1.2.3\nv1.2.4", "defer.until_malformed"),
        ("\n", "defer.until_required"),
    ],
    ids=["a-partial-version", "a-trailing-blank", "two-lines", "only-a-newline"],
)
def test_defer_refuses_an_until_from_the_route_as_its_script_does(
    until: str, error: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli, api, stderr = _defer_twice(until, tmp_path, monkeypatch)
    assert error in stderr
    assert not (api / "projects" / PROJECT_A / "DEFER-LOW-BUGS").exists()


def _defer_twice(
    until: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[pathlib.Path, pathlib.Path, str]:
    """Arm *until* through defer.sh and through the route; assert both answer alike.

    Returns the script's root, the route's root and the route's stderr.
    """
    cli, api = (build_two_project_root(tmp_path, surface) for surface in ("cli", "api"))
    names = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            **dict.fromkeys(names, str(cli)),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "UNTIL": until,
        },
    )

    run = run_bash(tmp_path, f'bash scripts/defer.sh --project {PROJECT_A} --until "$UNTIL"', base_env=env)
    answer = serve(api, monkeypatch).post("/operations/defer", json={"project": PROJECT_A, "until": until}).json()

    from_cli = [run.returncode, run.stdout.replace(str(cli), "<root>"), run.stderr.replace(str(cli), "<root>")]
    from_api = [answer["exit_code"], *(answer[text].replace(str(api), "<root>") for text in ("stdout", "stderr"))]
    assert from_api == from_cli
    return cli, api, answer["stderr"]


@pytest.mark.rule("API-03")
@pytest.mark.parametrize(
    ("verb", "key", "options", "fields"),
    [
        ("wontdo", TASKS["BLOCKED"], ["--note", "the client left"], {"note": "the client left"}),
        (
            "close",
            "BUG-0001",
            ["--state", "wont-do", "--note", "covered by v0.1.0"],
            {"state": "wont-do", "note": "covered by v0.1.0"},
        ),
        ("reset", TASKS["BLOCKED"], ["--keep-artifacts"], {"keep_artifacts": True}),
    ],
    ids=["wontdo-with-a-note", "close-with-a-state-and-a-note", "reset-keeping-the-artifacts"],
)
def test_an_option_changes_the_same_files_from_the_route_and_from_the_script(
    verb: str, key: str, options: list[str], fields: dict, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boards = {surface: tmp_path / surface for surface in ("cli", "api")}
    for board in boards.values():
        artifacts = build_synthetic_board(board) / "tasks" / TASKS["BLOCKED"] / "artifacts"
        artifacts.mkdir()
        (artifacts / "report.md").write_text("half done\n", encoding="utf-8")
    before = {surface: snapshot(board / "projects") for surface, board in boards.items()}
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            **dict.fromkeys(("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"), str(boards["cli"])),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    command = ["bash", f"scripts/{verb}.sh", "--project", PROJECT_NAME, "--key", key, *options]

    run = run_bash(tmp_path, shlex.join(command), base_env=env)
    answer = serve(boards["api"], monkeypatch).post(
        f"/operations/{verb}", json={"project": PROJECT_NAME, "key": key, **fields}
    )

    assert (run.returncode, answer.status_code) == (0, 200), run.stderr + answer.text
    left = {}
    for surface, board in boards.items():
        after = snapshot(board / "projects")
        changed = {path: str(after.get(path)).replace(str(board), "<root>") for path in changes(before[surface], after)}
        # The two runs are not at the same second.
        left[surface] = {path: re.sub(r"\d{4}-\d\d-\d\dT[\d:]{8}", "<time>", text) for path, text in changed.items()}
    assert left["cli"] != {}
    assert left["api"] == left["cli"]


@pytest.mark.rule("INTAKE-02")
def test_the_intake_route_refuses_a_file_name_that_is_a_path_and_writes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = serve(build_two_project_root(tmp_path), monkeypatch)
    names = [
        "../BUG-0001-escape.md",
        "BUG-0001-a/../../../../escape.md",
        str(tmp_path / "BUG-0001-escape.md"),
        "PRIORITY-0050-..\\..\\escape.md",
        "v1.2.3-..%2F..%2fescape.md",
        "v1.2.3-..%5C..%5cescape.md",
        "BUG-0001-a\0b.md",
        "BUG-0001-a%00b.md",
    ]
    before = snapshot(tmp_path)

    refusals = {}
    for name in names:
        answer = client.post("/operations/intake", json={"project": PROJECT_A, "filename": name, "content": "text\n"})
        refusals[name] = (answer.status_code, answer.json().get("error"))

    assert refusals == dict.fromkeys(names, (422, "intake.filename_not_bare"))
    assert changes(before, snapshot(tmp_path)) == []


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"filename": "a.md", "content": "x"}, "intake.project_required"),
        ({"project": "../my-app", "filename": "a.md", "content": "x"}, "intake.project_invalid"),
    ],
    ids=["no-project", "a-project-that-is-not-a-plain-name"],
)
def test_the_intake_route_refusals_re_send_a_requirements_name_a_semver_project_takes(
    body: dict, error: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = serve(build_two_project_root(tmp_path), monkeypatch).post("/operations/intake", json=body)

    refusal = answer.json()
    assert (answer.status_code, refusal["error"]) == (422, error)
    names = re.findall(r'"filename": "([^"]+)"', refusal["remedy"])
    assert names, refusal["remedy"]
    assert [filename_semantics_eligible(name, "semver") for name in names] == [(True, None)] * len(names)
