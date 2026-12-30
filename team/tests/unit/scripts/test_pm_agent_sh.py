"""scripts/pm-agent.sh: the requirement it refuses to queue, and the projects its discovery run works on or skips."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pathlib
import re
import shutil

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.discovery_lane import (
    Lane,
    lane,  # noqa: F401 -- the fixture
    section,
)
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

SCRIPTS = pathlib.Path(__file__).resolve().parents[3] / "scripts"


def _run(lane: Lane, *args: str, launcher: pathlib.Path = SCRIPTS / "pm-agent.sh", **env: str) -> BashResult:
    base_env = build_scrubbed_env(
        home_dir=lane.tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(lane.tmp_path / "temp"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "LAUNCHER": str(launcher),
        }
        | env,
    )
    return run_bash(lane.tmp_path, f'bash "$LAUNCHER" {" ".join(args)}', base_env=base_env)


def _queue(lane: Lane, requirement: pathlib.Path) -> BashResult:
    """Ask for the PM ticket of *requirement*."""
    return _run(lane, f"'{requirement}'", "--project", "demo")


def _work(project: pathlib.Path) -> dict[str, bytes]:
    """Every item, bundle, task and queue file of the project, by its path there."""
    return {
        str(path.relative_to(project)): path.read_bytes()
        for folder in ("bugs", "requirements", "tasks")
        for path in (project / folder).rglob("*")
        if path.is_file()
    }


def _refused_untouched(lane: Lane, name: str, *, target: str = "") -> list[str]:
    """Queue a requirement that must be refused with nothing written; the lines of its refusal."""
    requirement = lane.requirement(name, target=target)
    before = _work(lane.project)

    result = _queue(lane, requirement)

    assert result.returncode != 0
    assert _work(lane.project) == before
    return result.stderr.splitlines()


# --- the version ceilings ---------------------------------------------------


def _set_ceilings(lane: Lane, *lines: str) -> pathlib.Path:
    """Write a project.cfg whose [versioning] section holds *lines* alone; its path."""
    cfg = lane.project / "project.cfg"
    text = "[project]\nproject_name = demo\nworkflow_type = release\n\n[versioning]\n" + "\n".join(lines) + "\n"
    cfg.write_text(text, encoding="utf-8")
    return cfg


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("ceilings", "version", "ceiling"),
    [
        pytest.param([], "v0.0.22", "max_patch=21", id="patch over the default"),
        pytest.param(["max_minor ="], "v0.14.0", "max_minor=13", id="minor over an empty value's default"),
        pytest.param(["max_patch = none", "max_minor = none"], "v1.0.0", "max_major=0", id="only the others lifted"),
        pytest.param(["max_patch = 3"], "v0.1.4", "max_patch=3", id="patch over a set number"),
    ],
)
def test_a_requirement_over_a_ceiling_is_refused_in_one_line_naming_it_and_not_queued(lane, ceilings, version, ceiling):
    _set_ceilings(lane, *ceilings)

    lines = _refused_untouched(lane, f"{version}-feature.md")

    assert len([line for line in lines if version in line and ceiling in line]) == 1


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("ceilings", "version"),
    [
        pytest.param([], "v0.13.21", id="at the defaults"),
        pytest.param(["max_patch = none", "max_minor = none", "max_major = none"], "v7.99.300", id="every cap lifted"),
    ],
)
def test_a_requirement_within_every_ceiling_is_queued(lane, ceilings, version):
    _set_ceilings(lane, *ceilings)

    result = _queue(lane, lane.requirement(f"{version}-feature.md"))

    assert result.returncode == 0, result.stderr
    (ticket,) = (lane.project / "tasks").glob("PM-*")
    assert section(ticket / "README.md", "Release Version") == version
    assert f"- [ ] {ticket.name}" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(("key", "value"), [("max_major", "O"), ("max_minor", "-1"), ("max_patch", "unlimited")])
def test_a_malformed_ceiling_refuses_every_requirement_and_names_its_file_key_and_value(lane, key, value):
    cfg = _set_ceilings(lane, f"{key} = {value}")

    lines = _refused_untouched(lane, "v0.0.1-feature.md")

    assert len([line for line in lines if str(cfg) in line and key in line and f"'{value}'" in line]) == 1


# --- a requirement that asks for two versions -------------------------------


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("target", ["v0.4.0", "0.2.9"], ids=["a higher version", "a lower one without its v"])
def test_a_section_naming_another_version_than_the_name_is_refused_and_nothing_is_queued(lane, target):
    lines = _refused_untouched(lane, "v0.3.0-feature.md", target=target)

    refusal = parse_error_contract("\n".join(lines))
    assert refusal is not None
    assert refusal["error"] == "requirements.target_version_mismatch"


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("as_written", [False, True], ids=["plain run", "taken as written"])
def test_a_section_without_three_numbers_is_refused_whether_or_not_it_is_taken_as_written(lane, as_written):
    requirement = lane.requirement("v0.3.0-feature.md", target="v0.4")
    before = _work(lane.project)

    result = _run(lane, f"'{requirement}'", "--project", "demo", *(["--target-as-written"] if as_written else []))

    refusal = parse_error_contract(result.stderr)
    assert result.returncode != 0
    assert _work(lane.project) == before
    assert refusal is not None and refusal["error"] == "requirements.target_version_mismatch"
    assert "v0.4" in refusal["message"] and "v0.4-feature.md" not in refusal["remedy"]
    assert "v0.3.0" in refusal["remedy"]


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("target", ["auto", "next-patch"])
def test_a_section_asking_for_the_next_free_patch_is_left_to_discovery_and_nothing_is_queued(lane, target):
    # Queued as it is, it would be planned as the name's version and not as the next free patch.
    lines = _refused_untouched(lane, "v0.3.0-feature.md", target=target)

    refusal = parse_error_contract("\n".join(lines))
    assert refusal is not None
    assert refusal["error"] == "pm-agent.target-version-not-explicit"


# --- a version already in work ----------------------------------------------

IN_WORK = "v0.2.0"


def _ticket(lane: Lane, task_id: str, state: str, *, marker: str | None = None, retired: bool = False) -> None:
    """A task of ``IN_WORK`` in *state*; a queue line with *marker* when one is given."""
    folder = lane.project / "tasks" / task_id
    folder.mkdir(parents=True)
    readme = f"# {task_id}\n\n## Release Version\n{IN_WORK}\n"
    retired_text = "\n## Retired\nwhen the RC was canceled\n" if retired else ""
    (folder / "README.md").write_text(readme + retired_text, encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    if marker is not None:
        agent = "human" if task_id.startswith("HUMAN-") else task_id.split("-")[0].lower()
        with (lane.project / "tasks/queues" / f"{agent}_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {task_id}\n")


def _planned(lane: Lane, where: str, **states: tuple[str, str | None]) -> pathlib.Path:
    """A requirement of ``IN_WORK`` already planned by a finished PM task, with the tickets *states* names."""
    _ticket(lane, "PM-20260101-001-decompose-first", "DONE", marker="x")
    for task_id, (state, marker) in states.items():
        _ticket(lane, task_id.replace("_", "-"), state, marker=marker)
    requirement = lane.requirement(
        f"{IN_WORK}-first.md", status="running", target=IN_WORK, pm_task="PM-20260101-001-decompose-first"
    )
    if where == "outside":
        requirement = requirement.rename(lane.tmp_path / requirement.name)
    return requirement


def _pm_tickets(lane: Lane) -> list[str]:
    return sorted(path.name for path in (lane.project / "tasks").glob("PM-*"))


@pytest.mark.rule("PM-14")
@pytest.mark.parametrize("where", ["requirements", "outside"])
@pytest.mark.parametrize(
    "tickets",
    [
        pytest.param({"CODER_20260101_002_page": ("BACKLOG", " ")}, id="a ticket queued"),
        pytest.param(
            {"CODER_20260101_002_page": ("BLOCKED", "B"), "CM_20260101_003_open_rc_0_2_0": ("DONE", "x")},
            id="a ticket blocked and the rest done",
        ),
    ],
)
def test_a_version_with_tickets_in_work_is_named_and_nothing_is_queued(lane, where, tickets):
    requirement = _planned(lane, where, **tickets)
    before = _work(lane.project)

    result = _queue(lane, requirement)

    assert result.returncode == 0, result.stderr
    assert IN_WORK in result.stdout and "nothing queued" in result.stdout
    assert _work(lane.project) == before


@pytest.mark.rule("PM-14")
@pytest.mark.parametrize(
    ("where", "tickets"),
    [
        pytest.param(
            "requirements",
            {"CODER_20260101_002_page": ("WONT-DO", "x"), "HUMAN_APPROVE_v0.2.0_004": ("WAITING", None)},
            id="every ticket canceled and the gate without a queue line",
        ),
        pytest.param(
            "requirements",
            {"CODER_20260101_002_page": ("WONT-DO", "x"), "HUMAN_APPROVE_v0.2.0_004": ("WAITING", "retired")},
            id="every ticket canceled and the gate retired",
        ),
        pytest.param("outside", {"CODER_20260101_002_page": ("DONE", "x")}, id="every ticket done"),
        pytest.param("outside", {"CODER_20260101_002_page": ("BACKLOG", None)}, id="a ticket folder without a line"),
    ],
)
def test_a_version_whose_tickets_are_finished_or_unqueued_gets_a_new_ticket(lane, where, tickets):
    gate = tickets.pop("HUMAN_APPROVE_v0.2.0_004", None)
    requirement = _planned(lane, where, **tickets)
    if gate is not None:
        retired = gate[1] == "retired"
        _ticket(lane, "HUMAN-APPROVE-v0.2.0-004", gate[0], marker=" " if retired else None, retired=retired)

    result = _queue(lane, requirement)

    assert result.returncode == 0, result.stderr
    assert len(_pm_tickets(lane)) == 2
    new = _pm_tickets(lane)[-1]
    assert f"- [ ] {new}" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")
    if where == "requirements":
        assert section(requirement, "PM Task") == new


@pytest.mark.rule("PM-14")
def test_a_requirement_that_reads_open_is_queued_while_its_version_has_tickets(lane):
    requirement = _planned(lane, "requirements", CODER_20260101_002_page=("BACKLOG", " "))
    requirement.write_text(requirement.read_text(encoding="utf-8").replace("running", "open"), encoding="utf-8")

    result = _queue(lane, requirement)

    assert result.returncode == 0, result.stderr
    assert len(_pm_tickets(lane)) == 2


@pytest.mark.rule("PM-14")
@pytest.mark.parametrize("state", ["BACKLOG", "DONE"])
def test_a_running_requirement_whose_pm_task_line_is_not_done_and_names_its_folder_is_not_queued_again(lane, state):
    _ticket(lane, "PM-20260101-001-decompose-first", state, marker=" ")
    requirement = lane.requirement(
        f"{IN_WORK}-first.md", status="running", target=IN_WORK, pm_task="PM-20260101-001-decompose-first"
    )
    before = _work(lane.project)

    result = _queue(lane, requirement)

    assert result.returncode == 0, result.stderr
    assert "PM ticket already queued" in result.stdout and "nothing queued" in result.stdout
    assert _work(lane.project) == before


@pytest.mark.rule("PM-14")
@pytest.mark.parametrize("marker", [" ", "W", "A", "B"])
def test_a_running_requirement_whose_pm_task_line_names_no_folder_gets_a_new_ticket(lane, marker):
    gone = "PM-20260101-001-decompose-first"
    with (lane.project / "tasks/queues/pm_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [{marker}] {gone}\n")
    requirement = lane.requirement(f"{IN_WORK}-first.md", status="running", target=IN_WORK, pm_task=gone)

    result = _queue(lane, requirement)

    assert result.returncode == 0, result.stderr
    assert "already queued" not in result.stdout
    (new,) = _pm_tickets(lane)
    assert f"- [ ] {new}" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")
    assert section(requirement, "PM Task") == new


@pytest.mark.rule("PM-14")
def test_a_dry_run_while_the_version_is_in_work_writes_nothing(lane):
    requirement = _planned(lane, "outside", CODER_20260101_002_page=("WAITING", "W"))
    before = _work(lane.project)

    result = _run(lane, f"'{requirement}'", "--project", "demo", "--dry-run")

    assert result.returncode == 0, result.stderr
    assert _work(lane.project) == before


# --- a disabled project -----------------------------------------------------


@pytest.fixture
def launcher(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> pathlib.Path:
    """pm-agent.sh in a tree of its own, whose wake script is a stand-in."""
    scripts = tmp_path / "tree/scripts"
    scripts.mkdir(parents=True)
    for name in ("scripts/lib", "pgai_agent_kanban", "pm-agent"):
        (tmp_path / "tree" / name).symlink_to(SCRIPTS.parent / name)
    recording_shims.add("wake-batch.sh", at=scripts / "wake-batch.sh")
    return pathlib.Path(shutil.copy(SCRIPTS / "pm-agent.sh", scripts))


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
def test_a_discovery_run_passes_over_a_disabled_project_and_goes_on_to_the_next(lane, launcher, enabled):
    # "demo" comes after "project-a" in the registry; each has one bug waiting for a bundle.
    bug = lane.bug(1)
    subject = lane.root / "projects/project-a"
    for folder in ("bugs", "priority", "requirements"):
        (subject / folder).mkdir()
    shutil.copy(bug, subject / "bugs")
    registry = lane.root / "projects.cfg"
    text = registry.read_text(encoding="utf-8")
    registry.write_text(text.replace("enabled=true", f"enabled = {str(enabled).lower()}", 1), encoding="utf-8")
    before = _work(subject)

    result = _run(lane, "--auto", launcher=launcher, MAX_AUTO_ITERS="1")

    assert result.returncode == 0, result.stderr
    assert len(lane.bundles()) == 1
    assert len(list((subject / "requirements").glob("*-bugfix-bundle-*.md"))) == int(enabled)
    assert (_work(subject) == before) is not enabled



# --- the project an --auto run works on -------------------------------------


@pytest.fixture
def wakes(launcher: pathlib.Path, recording_shims: RecordingShims) -> pathlib.Path:
    """Where each PM wake the launcher starts notes the one project it was given, ``all`` when none."""
    noted = launcher.parent.parent / "wakes"
    noted.touch()
    recording_shims.add(
        "wake-batch.sh",
        at=launcher.parent / "wake-batch.sh",
        body=f'printf "%s\\n" "${{PGAI_WAKE_BATCH_PROJECT:-all}}" >> "{noted}"',
    )
    return noted


def _waiting(lane: Lane, name: str) -> pathlib.Path:
    """Project *name*, registered when it is not, with the bug ``demo`` has waiting for a bundle; its folder."""
    bug = lane.bug(1)
    subject = lane.root / "projects" / name
    if not subject.is_dir():
        subject = add_registered_project(lane.root, name)
    for folder in ("bugs", "priority", "requirements"):
        (subject / folder).mkdir(exist_ok=True)
    if subject != lane.project:
        shutil.copy(bug, subject / "bugs")
    return subject


def _bundled(project: pathlib.Path) -> int:
    return len(list((project / "requirements").glob("*-bugfix-bundle-*.md")))


def _noted(wakes: pathlib.Path) -> list[str]:
    return wakes.read_text(encoding="utf-8").splitlines()


@pytest.mark.rule("PM-19")
@pytest.mark.parametrize(
    ("given", "subject", "other"),
    [
        pytest.param("demo", "demo", "project-a", id="exact name"),
        pytest.param("alph", "alph-one", "demo", id="unambiguous prefix"),
    ],
)
def test_an_auto_run_given_a_project_works_on_that_project_alone_and_wakes_only_it(
    lane, launcher, wakes, given, subject, other
):
    subject_dir, other_dir = _waiting(lane, subject), _waiting(lane, other)
    before = _work(other_dir)

    result = _run(lane, "--auto", "--project", given, launcher=launcher, MAX_AUTO_ITERS="1")

    assert result.returncode == 0, result.stderr
    assert _bundled(subject_dir) == 1
    assert _work(other_dir) == before
    assert _noted(wakes) == [subject]


@pytest.mark.rule("PM-19")
def test_an_auto_run_given_an_unregistered_project_is_refused_before_anything_is_written(lane, launcher, wakes):
    projects = [_waiting(lane, "demo"), _waiting(lane, "project-a")]
    before = [_work(project) for project in projects]

    result = _run(lane, "--auto", "--project", "typo5", launcher=launcher)

    refusal = parse_error_contract(result.stderr)
    assert result.returncode == 1
    assert refusal is not None and refusal["error"] == "project_resolve.not_found"
    assert [_work(project) for project in projects] == before
    assert _noted(wakes) == []


@pytest.mark.rule("PM-19")
@pytest.mark.parametrize("inherited", ["", "demo"], ids=["no project in the environment", "PGAI_PROJECT_NAME set"])
def test_an_auto_run_given_no_project_works_on_every_registered_project(lane, launcher, wakes, inherited):
    projects = [_waiting(lane, "demo"), _waiting(lane, "project-a")]

    result = _run(lane, "--auto", launcher=launcher, MAX_AUTO_ITERS="1", PGAI_PROJECT_NAME=inherited)

    assert result.returncode == 0, result.stderr
    assert [_bundled(project) for project in projects] == [1, 1]
    assert set(_noted(wakes)) == {"all"}


@pytest.mark.rule("PM-19", "CFG-08")
@pytest.mark.parametrize("stopped", ["HALT", "disabled"])
def test_an_auto_run_given_a_halted_or_disabled_project_skips_it_and_works_on_no_other(
    lane, launcher, wakes, stopped
):
    projects = [_waiting(lane, "demo"), _waiting(lane, "project-a")]
    before = [_work(project) for project in projects]
    if stopped == "HALT":
        (lane.project / "HALT").touch()
    else:
        registry = lane.root / "projects.cfg"
        text = registry.read_text(encoding="utf-8")
        registry.write_text(re.sub(r"(\[project:demo\][^[]*?)enabled=true", r"\1enabled = false", text), "utf-8")

    result = _run(lane, "--auto", "--project", "demo", launcher=launcher, MAX_AUTO_ITERS="1")

    assert result.returncode == 0, result.stderr
    assert [_work(project) for project in projects] == before
    assert _noted(wakes) == []
