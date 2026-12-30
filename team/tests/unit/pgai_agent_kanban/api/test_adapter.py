"""Tests of the bridge from the operator API to the verbs: same result as the CLI, envelope, dry runs, time-outs."""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import os
import pathlib
import re
import signal
import sys
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.api import adapter
from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import load_api_config
from pgai_agent_kanban.lib import operator_verb_manifest
from pgai_agent_kanban.ops import errors
from tests.fixtures import verdict_cases
from tests.fixtures.action_parity_cases import (
    ACTION_PARITY_CASES,
    GHOST_PROJECT,
    MALFORMED_VERSION,
    PARITY_UNTIL_VERSION,
    EffectParityCase,
    seed_project_cfg,
)
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.golden_board import (
    PROJECT_NAME,
    build_synthetic_board,
    task_ids_by_state,
)
from tests.fixtures.read_board import STRAY_BYTE_BUG, build_read_board, get_requests
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.route_cli_parity import (
    SubprocessForbidden,
    forbid_subprocess,
    parity_target,
    run_cli_with_spy,
    spy_on,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.served_root import answer_for, serve, shared_app
from tests.fixtures.tree_snapshot import changes, snapshot
from tests.fixtures.two_project import PROJECT_A

TASKS = task_ids_by_state()
#: A complete request for each action the shared parity cases only have a refused one for.
COMPLETE_BODIES: dict[str, dict] = {
    "/operations/deep-verify": {"project": PROJECT_NAME},
    "/operations/cold-build-now": {"project": PROJECT_NAME},
    "/operations/wake-now": {"agent": "coder", "bg": True},
    "/operations/unwind-rc": {
        "project": PROJECT_NAME,
        "key": PARITY_UNTIL_VERSION,
        "confirm": True,
    },
    "/operations/cancel-rc": {
        "project": PROJECT_NAME,
        "key": PARITY_UNTIL_VERSION,
        "yes": True,
    },
    "/operations/ship-rc": {
        "project": PROJECT_NAME,
        "key": PARITY_UNTIL_VERSION,
        "confirm": f"ship-rc {PROJECT_NAME} {PARITY_UNTIL_VERSION}",
    },
}


# -- boards, clients and requests ---------------------------------------------


@pytest.fixture(autouse=True)
def _no_project_from_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """No project comes from the shell that started the run."""
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)


@pytest.fixture
def open_client() -> Iterator[Callable[[TestClient], TestClient]]:
    """Keeps a client's event loop for the whole test; a client not opened starts one for each request."""
    with contextlib.ExitStack() as opened:
        yield opened.enter_context


# -- one result on both surfaces ----------------------------------------------


def first_request_per_action() -> dict[str, dict]:
    """The body of the first shared parity case of each action verb, by verb, with that case's board seed."""
    first: dict[str, dict] = {}
    for case in ACTION_PARITY_CASES:
        first.setdefault(case.verb, {"json": case.rest_body, "seed": case.seed})
    return first


@pytest.mark.rule("API-03")
@pytest.mark.parametrize("method", ["GET", "POST"], ids=["reads", "actions"])
def test_every_ported_verb_runs_its_shared_function_from_the_route_and_not_its_script(
    method: str,
    tmp_path: pathlib.Path,
    open_client: Callable[[TestClient], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions = first_request_per_action()
    verbs = operator_verb_manifest.load_manifest().values()
    operator_scripts = [f"/{verb.script}" for verb in verbs]
    ported = [
        verb
        for verb in verbs
        if verb.status == "active" and verb.impl.startswith("module:") and verb.rest_method == method
    ]
    client = open_client(serve(tmp_path, monkeypatch))
    astray = {}
    for verb in ported:
        target = parity_target(verb)
        root = tmp_path / verb.name
        project = build_synthetic_board(root)
        answer_for(root, monkeypatch)
        action = actions.get(verb.name, {})
        if action.get("seed"):
            action["seed"](root, project)
        values = {
            "project": PROJECT_NAME,
            "name": PROJECT_NAME,
            "key": TASKS["WORKING"],
        }
        query = values if method == "GET" else None

        with spy_on(target.dotted) as calls, forbid_subprocess() as started:
            with contextlib.suppress(SubprocessForbidden):  # git, or the scheduler lookup of a provider report
                client.request(
                    method,
                    target.route.format(**values),
                    json=action.get("json"),
                    params=query,
                )

        scripts = [command for command in started if any(script in command for script in operator_scripts)]
        if not calls or scripts:
            astray[verb.name] = {"calls": len(calls), "scripts": scripts}
    assert astray == {}


@dataclasses.dataclass(frozen=True)
class Twin:
    """One request put to a verb's script and to its route.

    ``reached`` is false where the request is refused before the verb's own function is called.
    ``status`` and ``reached`` are None where the rule asks only that the two surfaces agree.
    """

    verb: str
    arguments: list[str]
    request: dict
    status: int | None
    reached: bool | None = True


@pytest.mark.rule("API-03")
@pytest.mark.parametrize(
    "twin",
    [
        Twin(
            "halt",
            ["--project", PROJECT_NAME],
            {"json": {"project": PROJECT_NAME}},
            200,
        ),
        Twin(
            "halt-after",
            ["--project", PROJECT_NAME, "--until", MALFORMED_VERSION],
            {"json": {"project": PROJECT_NAME, "until": MALFORMED_VERSION}},
            422,
            reached=False,
        ),
        Twin(
            "halt-after",
            ["--project", PROJECT_NAME, "--until", f"{PARITY_UNTIL_VERSION}\n"],
            {"json": {"project": PROJECT_NAME, "until": f"{PARITY_UNTIL_VERSION}\n"}},
            status=None,
            reached=None,
        ),
        Twin(
            "halt-after",
            ["--project", PROJECT_NAME, "--until", "\n"],
            {"json": {"project": PROJECT_NAME, "until": "\n"}},
            422,
            reached=False,
        ),
        Twin(
            "close",
            ["--project", GHOST_PROJECT, "--key", "X"],
            {"json": {"project": GHOST_PROJECT, "key": "X"}},
            404,
            reached=False,
        ),
        Twin(
            "delete",
            ["--project", PROJECT_NAME, "--key", TASKS["WORKING"]],
            {"json": {"project": PROJECT_NAME, "key": TASKS["WORKING"]}},
            409,
        ),
        Twin(
            "show",
            ["--project", PROJECT_NAME, "--key", TASKS["BLOCKED"]],
            {"params": {"project": PROJECT_NAME, "key": TASKS["BLOCKED"]}},
            200,
        ),
    ],
    ids=[
        "an-effect",
        "an-invalid-value",
        "a-trailing-newline",
        "only-a-newline",
        "an-unknown-project",
        "a-guarded-item",
        "a-read",
    ],
)
def test_a_route_and_its_script_give_the_same_result_for_the_same_input(
    twin: Twin, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boards = {surface: tmp_path / surface for surface in ("cli", "api")}
    before = {}
    for surface, root in boards.items():
        seed_project_cfg(root, build_synthetic_board(root))
        before[surface] = snapshot(root / "projects")
    scratch = tmp_path / "scratch"
    names = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")
    env = build_scrubbed_env(
        home_dir=scratch,
        extra_env={
            **dict.fromkeys(names, str(boards["cli"])),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(scratch),
        },
    )

    run = run_cli_with_spy(twin.verb, twin.arguments, env=env, scratch_dir=scratch)
    target = parity_target(twin.verb)
    answer = serve(boards["api"], monkeypatch).request(target.method, target.route, **twin.request)

    body = answer.json()
    results = {
        "cli": (run.completed.returncode, run.completed.stdout, run.completed.stderr),
        "api": (body["exit_code"], body["stdout"], body["stderr"]),
    }
    told = {
        surface: [str(part).replace(str(boards[surface]), "<root>") for part in result]
        for surface, result in results.items()
    }
    assert told["api"] == told["cli"]
    assert twin.status in (None, answer.status_code)
    assert twin.reached in (None, bool(run.calls))
    after = {surface: snapshot(root / "projects") for surface, root in boards.items()}
    # The script's refusal under --project is recorded in that project's
    # refusal ledger, a diagnostic record and not an effect of the operation.
    changed = {
        surface: [path for path in changes(before[surface], after[surface]) if not path.endswith("/refusal-ledger.md")]
        for surface in boards
    }
    assert changed["api"] == changed["cli"]


@pytest.mark.rule("API-03")
def test_what_a_shared_function_prints_is_answered_on_the_stream_it_printed_it_to() -> None:
    with adapter.ops_call() as outcome:
        print("halted")
        print("WARNING: stale", file=sys.stderr)

    result = outcome.as_shell_result()
    assert (result.exit_code, result.stdout, result.stderr) == (0, "halted\n", "WARNING: stale\n")


@pytest.mark.rule("API-03")
def test_why_verdict_report_and_the_verdicts_route_agree(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "root"
    verdict_cases.projects_cfg(
        root,
        [
            ("halted", 1, True),
            ("running", 2, True),
            ("blocked", 3, True),
            ("idle", 4, True),
        ],
    )
    projects = {name: verdict_cases.project(root, name) for name in ("halted", "running", "blocked", "idle")}
    verdict_cases.write(projects["halted"] / "HALT", "")
    verdict_cases.task(projects["running"], "CODER-20260101-001-a", "WORKING", verdict_cases.NOW - 180)
    verdict_cases.task(projects["blocked"], "CODER-20260101-002-b", "BLOCKED", verdict_cases.NOW - 180)

    why = verdict_cases.run_cli(tmp_path, root, verdict_cases.WHY_SCRIPT, [])
    report = verdict_cases.run_cli(tmp_path, root, verdict_cases.REPORT_SCRIPT, [])
    with verdict_cases.rest_environment(root):
        answered = verdict_cases.api_client(root).get("/verdicts").json()["verdicts"]

    assert [(entry["project"], entry["verdict"]) for entry in answered] == [
        ("halted", "HALTED"),
        ("running", "RUNNING"),
        ("blocked", "BLOCKED"),
        ("idle", "IDLE"),
    ]
    assert why.stdout.splitlines() == [entry["line"] for entry in answered]
    assert why.returncode == max(entry["exit_code"] for entry in answered)
    blocks = [dict(line.split("=", 1) for line in block.splitlines()) for block in report.stdout.strip().split("\n\n")]
    shared = ("project", "verdict", "exit_code", "cause", "remedy", "line")
    assert [[block[name] for name in shared] for block in blocks] == [
        [str(entry[name]) for name in shared] for entry in answered
    ]


@pytest.mark.rule("API-03")
@pytest.mark.parametrize(
    ("verb", "body", "arguments"),
    [
        ("wake-now", {"agent": "coder", "bg": True}, ["--agent", "coder", "--bg"]),
        (
            "deep-verify",
            {"project": PROJECT_A, "args": ["--image", "all"]},
            ["--project", PROJECT_A, "--", "--image", "all"],
        ),
        ("cold-build-now", {"project": PROJECT_A}, ["--project", PROJECT_A]),
    ],
)
def test_a_launcher_starts_its_script_with_the_arguments_of_the_request(
    verb: str,
    body: dict,
    arguments: list[str],
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = recording_shims.add(f"{verb}.sh", at=two_project_root / "scripts" / f"{verb}.sh")

    answer = serve(two_project_root, monkeypatch).post(f"/operations/{verb}", json=body)

    assert answer.status_code == 200
    wait_until(lambda: script.calls, what=f"the start of {verb}.sh")
    assert script.calls == [arguments]


@pytest.mark.rule("API-03")
def test_only_the_four_dashboard_panes_the_guide_names_start_a_script(
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panes = {
        "metrics": "show-metrics.sh",
        "attention": "show-attention.sh",
        "header": "show-header.sh",
        "status-window": "show-status-window.sh",
    }
    for name in (*panes.values(), "column-render.sh"):
        recording_shims.add(
            name,
            at=two_project_root / "scripts/dashboard" / name,
            stdout=f"{name} drew this\n",
        )
    client = serve(two_project_root, monkeypatch)

    for pane in ("input", "queue"):
        column = {"input": "bugs", "queue": "coder"}[pane]
        assert client.get(f"/dashboard/{pane}", params={"column_type": column}).status_code == 200
    drawn = {pane: client.get(f"/dashboard/{pane}", params={"project": PROJECT_A}).json()["stdout"] for pane in panes}

    assert drawn == {pane: f"{name} drew this\n" for pane, name in panes.items()}
    assert recording_shims.calls == [(name, ["--project", PROJECT_A]) for name in panes.values()]


# -- the envelope -------------------------------------------------------------


@pytest.mark.rule("API-05")
@pytest.mark.parametrize(
    ("status", "refusals"),
    [
        (
            422,
            [
                {
                    "error_key": "defer.until_malformed",
                    "error": errors.Refused("bad value"),
                },
                {"error_key": "archive.invalid_count"},
                {"error_key": "wontdo.not_a_task"},
                {"error_key": "cost_report.project_required"},
            ],
        ),
        (
            404,
            [
                {"error_key": "project_resolve.not_found"},
                {"error_key": "show_queues.project_directory_missing"},
                {"error_key": "show.refused", "error": errors.NotFound("no such task")},
            ],
        ),
        (
            409,
            [
                {"error_key": "project_resolve.ambiguous"},
                {"error_key": "show.refused", "error": errors.Ambiguous("two match")},
                {
                    "error_key": "delete.refused",
                    "error": errors.Refused("not terminal"),
                },
                {"error_key": "archive.restore_not_archived"},
                {
                    "error_key": "unwind_rc.refused",
                    "error": errors.CliRefusal("unwind_rc.refused", "no HALT\n"),
                },
                {"error_key": "ship_rc.active_rc_mismatch"},
            ],
        ),
        (
            500,
            [
                {"error_key": "close.refused"},
                {"error_key": "close.refused", "error": errors.IoError("disk")},
                {"error_key": "unwind_rc.state_unreadable"},
                {"error_key": "archive.run_failed"},
            ],
        ),
    ],
    ids=["invalid", "not-found", "conflict-or-refused", "other"],
)
def test_the_http_status_follows_the_kind_of_the_refusal(status: int, refusals: list[dict]) -> None:
    given = [adapter.http_status_for(1, **refusal) for refusal in refusals]

    assert given == [status] * len(refusals)


@pytest.mark.rule("API-05")
def test_a_script_that_warns_and_succeeds_is_answered_as_it_printed(
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording_shims.add(
        "show-header.sh",
        at=two_project_root / "scripts/dashboard/show-header.sh",
        stdout="error: x.not_found\n",
        stderr="WARNING: stale\n",
    )

    answer = serve(two_project_root, monkeypatch).get("/dashboard/header", params={"project": PROJECT_A})

    assert answer.status_code == 200
    assert answer.json() == {
        "exit_code": 0,
        "stdout": "error: x.not_found\n",
        "stderr": "WARNING: stale\n",
        "warnings": [],
    }


@pytest.mark.rule("API-05")
def test_every_get_answers_an_unknown_parameter_with_a_warning_unless_its_body_is_an_array(
    tmp_path: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = build_read_board(tmp_path, tmp_path / "repo")
    for name in (
        "show-metrics.sh",
        "show-attention.sh",
        "show-header.sh",
        "show-status-window.sh",
    ):
        recording_shims.add(name, at=root / "scripts/dashboard" / name)
    client = serve(root, monkeypatch)

    arrays, wrong = set(), {}
    for url, query in get_requests(client):
        plain, extended = (
            client.get(url, params=query),
            client.get(url, params={**query, "bob": "1"}),
        )
        body = extended.json()
        if isinstance(body, list):
            arrays.add(url)
        elif "unknown parameter: bob" not in body.get("warnings", []):
            wrong[url] = body
        if plain.status_code != extended.status_code:
            wrong[url] = {plain.status_code: extended.status_code}

    assert wrong == {}
    assert arrays == {
        "/approvals",
        "/auto-resolutions",
        "/traces",
        "/costs",
        "/metrics",
    }


@pytest.mark.rule("API-05")
def test_a_refused_get_carries_warnings_as_a_successful_one_does(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = serve(two_project_root, monkeypatch)
    refused = {
        "/logs/no-such-kind": 404,
        "/projects/no-such-project": 404,
        f"/show?project={PROJECT_A}&key=CODER-1": 404,
        "/dashboard/queue": 422,
    }

    answers = {url: client.get(url) for url in refused}

    assert {url: answer.status_code for url, answer in answers.items()} == refused
    assert [url for url, answer in answers.items() if answer.json().get("warnings") != []] == []


@pytest.mark.rule("API-05")
@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(
            {
                f"/projects/{PROJECT_A}/tasks/CODER-1/readme": 404,
                f"/projects/{PROJECT_A}/tasks/a..b/readme": 422,
            },
            id="task-readme",
        ),
        pytest.param({"/traces/no-such-trace": 404}, id="trace"),
        pytest.param({f"/verdicts?project={PROJECT_A}&details=true": 500}, id="verdict-details"),
    ],
)
def test_a_refusal_with_a_body_of_its_own_shape_carries_warnings(
    refused: dict[str, int],
    two_project_root: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (two_project_root / "projects" / PROJECT_A / "DEFER-LOW-BUGS").write_text("until=soon\n", encoding="utf-8")
    client = serve(two_project_root, monkeypatch)

    answers = {url: client.get(url) for url in refused}
    named = {url: client.get(url + ("&" if "?" in url else "?") + "bob=1") for url in refused}

    assert {url: answer.status_code for url, answer in answers.items()} == refused
    assert [answer.json()["warnings"] for answer in answers.values()] == [[]] * len(refused)
    assert {url: answer.status_code for url, answer in named.items()} == refused
    assert [answer.json().pop("warnings") for answer in named.values()] == [["unknown parameter: bob"]] * len(refused)
    assert [{**answer.json(), "warnings": []} for answer in named.values()] == [a.json() for a in answers.values()]


@pytest.mark.rule("API-05")
def test_a_missing_query_parameter_is_answered_with_a_detail_body_alone(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = serve(two_project_root, monkeypatch).get("/show", params={"project": PROJECT_A})

    assert answer.status_code == 422
    assert list(answer.json()) == ["detail"]


@pytest.mark.rule("API-05")
def test_an_unknown_body_field_is_listed_and_the_operation_runs(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = serve(two_project_root, monkeypatch).post("/operations/halt", json={"project": PROJECT_A, "colour": 1})

    assert answer.status_code == 200
    assert answer.json()["warnings"] == ["unknown field: colour"]
    assert (two_project_root / "projects" / PROJECT_A / "HALT").exists()


@pytest.mark.rule("API-05")
def test_a_bug_file_with_a_stray_byte_is_shown(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = serve(build_read_board(tmp_path, tmp_path / "repo"), monkeypatch)

    answer = client.get("/show", params={"project": PROJECT_A, "key": STRAY_BYTE_BUG})

    assert (answer.status_code, answer.json()["exit_code"]) == (200, 0)
    assert re.search(r"^before .* after$", answer.json()["stdout"], re.MULTILINE)


@pytest.mark.rule("API-05")
def test_the_logs_of_a_kanban_whose_wakes_ran_for_days_are_the_newest_lines(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = two_project_root / "logs"
    (logs / "cron-coder.log").write_text("".join(f"wake {n}\n" for n in range(5000)), encoding="utf-8")
    newest_first = ["20260103-000001", "20260102-235959", "20260101-120000"]
    for stamp in newest_first:  # written newest first: the stamp in the name decides, not the file's age
        (logs / "agents" / f"coder-batch-{stamp}-{PROJECT_A}.log").write_text(f"batch {stamp}\n", encoding="utf-8")
    (logs / "agents" / f"coder-batch-20260104-000000-my-{PROJECT_A}.log").write_text(
        "another project\n", encoding="utf-8"
    )
    client = serve(two_project_root, monkeypatch)

    wake = client.get("/logs/wake", params={"agent": "coder", "tail": 2}).json()
    batch = client.get("/logs/agent", params={"agent": "coder", "project": PROJECT_A}).json()

    assert (wake["exit_code"], wake["stdout"]) == (0, "wake 4998\nwake 4999\n")
    assert (batch["exit_code"], batch["stdout"]) == (0, "batch 20260103-000001\n")


# -- dry runs -----------------------------------------------------------------


@pytest.mark.rule("API-05", "API-06")
def test_a_dry_run_of_every_operation_starts_nothing_and_changes_nothing(
    tmp_path: pathlib.Path,
    open_client: Callable[[TestClient], TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects = {case.rest_route: case for case in reversed(ACTION_PARITY_CASES) if isinstance(case, EffectParityCase)}
    client = open_client(serve(tmp_path, monkeypatch))
    operations = [route.path for route in shared_app().routes if "POST" in (getattr(route, "methods", None) or ())]
    assert set(COMPLETE_BODIES) < set(operations)

    wrong = {}
    for route in operations:
        root = tmp_path / route.rpartition("/")[2]
        project = build_synthetic_board(root)
        seed_project_cfg(root, project)
        verdict_cases.release_state(project, PARITY_UNTIL_VERSION)
        body = COMPLETE_BODIES.get(route)
        if body is None:
            body = effects[route].rest_body
            if effects[route].seed:
                effects[route].seed(root, project)
        answer_for(root, monkeypatch)
        before = snapshot(root)

        with forbid_subprocess() as started:
            answer = client.post(route, json={**body, "dry_run": True})

        seen = {
            "status": answer.status_code,
            "envelope": sorted(answer.json()),
            "exit_code": answer.json().get("exit_code"),
            "started": started,
            "changed": changes(before, snapshot(root)),
        }
        envelope = ["exit_code", "stderr", "stdout", "warnings"]
        if seen != {
            "status": 200,
            "envelope": envelope,
            "exit_code": 0,
            "started": [],
            "changed": [],
        }:
            wrong[route] = {**seen, "stderr": answer.json().get("stderr")}
    assert wrong == {}


@pytest.mark.rule("API-06")
def test_a_dry_run_says_which_call_it_resolved_to(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = serve(two_project_root, monkeypatch)

    answer = client.post("/operations/halt", json={"project": PROJECT_A, "dry_run": True})

    assert answer.json()["stdout"] == f"dry-run: would execute halt.sh --project {PROJECT_A}"


@pytest.mark.rule("API-06")
def test_a_dry_run_still_refuses_an_invalid_request(
    two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = serve(two_project_root, monkeypatch)
    invalid = {
        "halt": {},
        "deep-verify": {"project": PROJECT_A, "args": ["--operator-approved"]},
        "create-project": {"project": "new", "git_remote": "two words"},
        "intake": {"project": PROJECT_A, "filename": "../BUG-1.md", "content": "x"},
    }

    answers = {
        verb: client.post(f"/operations/{verb}", json={**body, "dry_run": True}) for verb, body in invalid.items()
    }

    assert {verb: answer.status_code for verb, answer in answers.items()} == dict.fromkeys(invalid, 422)


# -- the time-out -------------------------------------------------------------


class HeldScript:
    """A script that never ends by itself, nor does the process it starts; both are ended with the test."""

    def __init__(self, folder: pathlib.Path) -> None:
        folder.mkdir()
        self._pids = folder / "pids"
        gate = folder / "gate"
        os.mkfifo(gate)
        #: Bash for a shim: name both processes, then wait on a pipe no one writes to.
        self.body = f"(read -r _ < '{gate}') &\nprintf '%s\\n' $$ $! > '{self._pids}'\necho begun\nwait"

    def pids(self) -> list[int]:
        """The script's pid and its child's, once it runs."""
        lines = self._pids.read_text(encoding="utf-8").split() if self._pids.exists() else []
        return [int(line) for line in lines] if len(lines) == 2 else []

    def running(self) -> list[int]:
        """Those of its processes that still run."""
        stats = {pid: pathlib.Path(f"/proc/{pid}/stat") for pid in self.pids()}
        alive = []
        for pid, stat in stats.items():
            with contextlib.suppress(OSError):
                if stat.read_text(encoding="utf-8").rpartition(")")[2].split()[0] != "Z":
                    alive.append(pid)
        return alive

    def end(self) -> None:
        for pid in self.running():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


@pytest.fixture
def held_script(tmp_path: pathlib.Path) -> Iterator[HeldScript]:
    script = HeldScript(tmp_path / "held")
    yield script
    script.end()


@pytest.mark.rule("API-09")
@pytest.mark.parametrize(
    ("method", "route", "script", "request_values"),
    [
        (
            "GET",
            "/dashboard/header",
            "dashboard/show-header.sh",
            {"params": {"project": PROJECT_A}},
        ),
    ],
    ids=["a-dashboard-pane"],
)
def test_a_script_that_outlives_the_configured_time_is_stopped_and_answered_504(
    method: str,
    route: str,
    script: str,
    request_values: dict,
    held_script: HeldScript,
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording_shims.add(
        pathlib.Path(script).name,
        at=two_project_root / "scripts" / script,
        body=held_script.body,
    )
    (two_project_root / "kanban.cfg").write_text("[api]\nshell_out_timeout_seconds = 1\n", encoding="utf-8")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    client = TestClient(create_app(load_api_config()))

    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        request = pool.submit(client.request, method, route, **request_values)
        try:
            answer = request.result(timeout=4)
        finally:
            left_running = held_script.running()
            held_script.end()

    assert answer.status_code == 504
    assert left_running == []
    body = answer.json()
    assert body["exit_code"] != 0
    assert body["stdout"] == "begun\n"
    assert "shell_out.timeout" in body["stderr"]


@pytest.mark.rule("API-09")
def test_a_foreground_wake_outlives_the_configured_time_and_is_answered_when_its_script_ends(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, begun = tmp_path / "gate", tmp_path / "begun"
    os.mkfifo(gate)
    recording_shims.add(
        "wake-now.sh",
        at=two_project_root / "scripts" / "wake-now.sh",
        body=f"echo begun\ntouch '{begun}'\nread -r _ < '{gate}'\necho ended\nexit 3",
    )
    (two_project_root / "kanban.cfg").write_text("[api]\nshell_out_timeout_seconds = 1\n", encoding="utf-8")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    client = TestClient(create_app(load_api_config()))

    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        request = pool.submit(client.post, "/operations/wake-now", json={"agent": "coder"})
        try:
            wait_until(begun.exists, what="the wake's script to begin")
            # Past the configured second the request is still open: the script was not stopped.
            with pytest.raises(concurrent.futures.TimeoutError):
                request.result(timeout=2)
        finally:
            with contextlib.suppress(OSError):
                writer = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
                os.write(writer, b"go\n")
                os.close(writer)
        answer = request.result(timeout=4)

    assert answer.status_code != 504
    body = answer.json()
    assert (body["exit_code"], body["stdout"]) == (3, "begun\nended\n")


@pytest.mark.rule("API-09")
def test_a_script_that_ignores_the_stop_signal_is_stopped_all_the_same(
    held_script: HeldScript,
    recording_shims: RecordingShims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter, "_SHELL_OUT_KILL_GRACE_S", 0.2)
    shim = recording_shims.add("stubborn.sh", body=f"trap '' TERM\n{held_script.body}")

    result = adapter.shell_out(str(shim.path), {}, timeout_seconds=0.5)

    assert len(held_script.pids()) == 2
    wait_until(
        lambda: not held_script.running(),
        limit=2,
        what="the end of the script and its child",
    )
    assert adapter.result_http_status(result) == 504
