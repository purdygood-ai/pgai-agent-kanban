"""Tests of scripts/lib/discovery.sh: one discovery pass, its guards, its order and its repo lock."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import fcntl
import pathlib

import pytest

from tests.fixtures.discovery_lane import (
    Lane,
    bundled,
    lane,  # noqa: F401 -- the fixture
    refusals,
    section,
    write_bundle,
)
from tests.fixtures.git_network_stub import install_git_network_stub
from tests.unit.shell_harness import BashResult

_LIB = pathlib.Path(__file__).resolve().parents[4] / "scripts" / "lib"

# With no hook a pass takes the repo lock itself, as pm-agent.sh --auto does.
_OWN_LOCK = {"DISCOVERY_WRITE_LOCK_HOOK": ""}


def _pass(lane: Lane, *, before: str = "", extra_env: dict[str, str] | None = None) -> BashResult:
    """One discovery pass after the bash commands in *before*; stdout is the status it left."""
    result = lane.run(
        f'{{ {before}\ndiscovery_run_pipeline demo; printf "%s" "$DISCOVERY_LAST_STATUS"; }}', extra_env=extra_env
    )
    assert result.returncode == 0, result.stderr
    return result


def _work(project: pathlib.Path) -> dict[str, bytes]:
    """Every item, bundle, task and queue file of the project, by its path in the project."""
    return {
        str(path.relative_to(project)): path.read_bytes()
        for folder in ("bugs", "priority", "requirements", "tasks")
        for path in sorted((project / folder).rglob("*"))
        if path.is_file()
    }


def _lock_path(lane: Lane) -> pathlib.Path:
    return lane.root / "locks/repo-wake-demo.lock"


def _hold_lock(lane: Lane) -> str:
    """Bash that takes the repo lock on a descriptor of its own, 9, with the record of another live holder."""
    record = r"holder=coder\npid=%s\nop=wake-chain:demo\ntask=CODER-001-work\nacquired_at=%s\n"
    return (
        f"exec 9>'{_lock_path(lane)}'; flock -n 9 || exit 3\n"
        f'printf \'{record}\' "$PPID" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >&9'
    )


def _lock_is_free(lane: Lane) -> bool:
    with _lock_path(lane).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


# --- the guards -------------------------------------------------------------


@pytest.mark.rule("DISC-02")
@pytest.mark.parametrize(
    "guard", ["project HALT", "global HALT", "no config", "config without read access", "pending decompose ticket"]
)
def test_a_guarded_pass_changes_nothing(lane, recording_shims, guard):
    lane.stub_pm(recording_shims)
    lane.bug(1)
    lane.priority(1)
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    config = lane.project / "project.cfg"
    match guard:
        case "project HALT":
            (lane.project / "HALT").touch()
        case "global HALT":
            (lane.root / "HALT").touch()
        case "no config":
            config.unlink()
        case "config without read access":
            config.chmod(0)
        case "pending decompose ticket":
            lane.pm_task("PM-20260115-001-decompose-v0-1-2-bundle", state="BACKLOG", marker=" ")
    before = _work(lane.project)

    result = _pass(lane)

    assert result.stdout == "blocked"
    assert _work(lane.project) == before
    assert recording_shims.calls == []


@pytest.mark.rule("DISC-01")
def test_a_pass_on_a_busy_chain_ends_before_it_looks_at_any_item(lane):
    (lane.root / "kanban.cfg").write_text("[discovery]\nreject_threshold = 1\n", encoding="utf-8")
    lane.pm_task("PM-001-other", state="WORKING", marker="W")
    # The scan of an idle chain moves this one away at the first look.
    malformed = lane.project / "bugs/BUG-7-short-number.md"
    malformed.write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")

    result = _pass(lane)

    assert result.stdout == "idle"
    assert malformed.exists()


# --- the order of the categories --------------------------------------------


@pytest.mark.rule("DISC-03")
@pytest.mark.parametrize("first", ["bug", "priority", "requirement"])
def test_the_first_category_with_work_ends_the_pass(lane, recording_shims, first):
    lane.stub_pm(recording_shims)
    # Its version is below the one a bundle gets, so only the category decides.
    requirement = lane.requirement("v0.1.2-feature.md", target="v0.1.2")
    if first != "requirement":
        lane.priority(1)
    if first == "bug":
        lane.bug(1)

    result = _pass(lane)

    assert result.stdout == "produced_work"
    assert len(lane.bundles("bugfix")) == (first == "bug")
    assert len(lane.bundles("priority")) == (first == "priority")
    planned = [arguments for _, arguments in recording_shims.calls]
    assert planned == ([[str(requirement)]] if first == "requirement" else [])


@pytest.mark.rule("DISC-03")
def test_a_deferred_bug_bundle_still_comes_first_on_the_next_pass(lane, recording_shims):
    lane.stub_pm(recording_shims)
    bug, priority = lane.bug(1), lane.priority(1)
    lane.requirement("v0.1.2-feature.md", target="v0.1.2")
    before = _work(lane.project)

    refused = _pass(lane, extra_env={"DISCOVERY_WRITE_LOCK_HOOK": "false"})

    assert refused.stdout == "idle"
    assert _work(lane.project) == before

    _pass(lane)

    (bundle,) = lane.bundles("bugfix")
    assert bundled(bundle) == [str(bug)]
    assert section(priority, "Status") == "open"
    assert recording_shims.calls == []


# --- the repo lock ----------------------------------------------------------


def _duplicate_bug(lane: Lane) -> pathlib.Path:
    first = lane.bug(1)
    again = first.with_name(first.name.replace("BUG-0001", "BUG-0002").replace(".md", "-again.md"))
    again.write_bytes(first.read_bytes())
    return again


def _carried_bug(lane: Lane) -> pathlib.Path:
    bug = lane.bug(1, status="running")
    write_bundle(lane, "v0.1.1-bugfix-bundle-20260101.md", bug, status="done")
    return bug


def _stale_bundle(lane: Lane) -> pathlib.Path:
    bug = lane.bug(1, status="running")
    write_bundle(lane, "v0.1.1-bugfix-bundle-20260101.md", bug, status="open")
    return lane.project / "requirements/v0.1.1-bugfix-bundle-20260101.md"


@pytest.mark.rule("DISC-04")
@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda own: own.bug(1), id="bug to bundle"),
        pytest.param(lambda own: own.priority(1), id="priority to bundle"),
        pytest.param(lambda own: own.requirement("v0.2.0-feature.md", target="v0.2.0"), id="requirement to queue"),
        pytest.param(_carried_bug, id="carried bug to park"),
        pytest.param(_duplicate_bug, id="duplicate bug to close"),
        pytest.param(_stale_bundle, id="stale bundle to retire"),
    ],
)
def test_a_pass_that_is_refused_the_repo_lock_changes_nothing(lane, recording_shims, make):
    lane.stub_pm(recording_shims)
    make(lane)
    before = _work(lane.project)
    asked = lane.tmp_path / "asked"

    result = _pass(
        lane,
        before=f"refuse() {{ echo \"$1\" >> '{asked}'; return 1; }}",
        extra_env={"DISCOVERY_WRITE_LOCK_HOOK": "refuse"},
    )

    assert asked.read_text(encoding="utf-8") == "demo\n", "the pass had something to write and asked for the lock"
    assert result.stdout == "idle"
    assert _work(lane.project) == before
    assert recording_shims.calls == []


@pytest.mark.rule("DISC-04")
@pytest.mark.parametrize(
    ("make", "becomes"),
    [
        pytest.param(lambda own: own.bug(1), "running", id="bug to bundle"),
        pytest.param(_carried_bug, "needs-operator", id="carried bug to park"),
    ],
)
def test_while_another_chain_holds_the_repo_lock_nothing_changes_and_the_next_pass_does_the_work(
    lane,
    make,
    becomes,
):
    item = make(lane)
    before = _work(lane.project)

    # One shell for both passes: the first finds the lock held, the second finds it free.
    after_first = lane.tmp_path / "after-first"
    first = f"""\
{_hold_lock(lane)}
LOCK_WAIT_SECONDS=0 discovery_run_pipeline demo
echo "first: $DISCOVERY_LAST_STATUS"
cp -r '{lane.project}' '{after_first}'
flock -u 9"""
    result = _pass(lane, before=first, extra_env=_OWN_LOCK)

    assert result.stdout.startswith("first: idle\n")
    assert _work(after_first) == before
    assert section(item, "Status") == becomes


@pytest.mark.rule("DISC-04")
def test_the_pm_ticket_is_queued_while_the_repo_lock_is_held(lane, recording_shims):
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    seen = lane.tmp_path / "lock-during-launch"
    recording_shims.add(
        "pm-agent.sh",
        at=lane.root / "scripts/pm-agent.sh",
        body=f"if flock -n '{_lock_path(lane)}' true; then echo free; else echo held; fi > '{seen}'",
    )

    _pass(lane, extra_env=_OWN_LOCK)

    assert seen.read_text(encoding="utf-8") == "held\n"
    assert _lock_is_free(lane)


@pytest.mark.rule("DISC-04")
@pytest.mark.parametrize(
    ("let_go_at", "status", "waited"),
    [(3, "produced_work", 3), (99, "idle", 5)],
    ids=["holder lets go in time", "holder keeps it"],
)
def test_a_pass_waits_for_the_repo_lock_up_to_lock_wait_seconds(lane, let_go_at, status, waited):
    lane.bug(1)
    (lane.root / "kanban.cfg").write_text("[wake]\nlock_wait_seconds = 5\n", encoding="utf-8")
    clock = lane.tmp_path / "waited"
    # The lock library's clock and pause are its two seams: time passes only when the pass pauses.
    seams = f"""\
source {_LIB}/lock_provenance.sh
now=0
pgai_lock_wait_now() {{ echo "$now"; }}
pgai_lock_wait_pause() {{
    now=$((now + $1)); echo "$now" > '{clock}'
    if ((now >= {let_go_at})); then flock -u 9; fi
}}
{_hold_lock(lane)}"""

    result = _pass(lane, before=seams, extra_env=_OWN_LOCK)

    assert result.stdout == status, result.stderr
    assert int(clock.read_text(encoding="utf-8")) == waited
    assert len(lane.bundles()) == (status == "produced_work")


# --- contacts with the remote -----------------------------------------------


@pytest.fixture
def released(lane, throwaway_repo):
    """The lane's own repository: ai_v0.1.1 released everywhere, ai_v0.1.2 so far only on the remote."""
    lane.configure(project=f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_")
    throwaway_repo.git("tag", "ai_v0.1.1")
    throwaway_repo.git("push", "-q", "origin", "ai_v0.1.1")
    throwaway_repo.remote_git("tag", "ai_v0.1.2", "ai_main")
    return lane


def _wake_pass(lane: Lane, bin_dir: pathlib.Path, *, before: str = "", **settings: str) -> BashResult:
    """A pass as the PM wake makes it: its marker is a plain variable, its log a file."""
    return _pass(
        lane,
        before=f"PATH='{bin_dir}':\"$PATH\"; PGAI_WAKE_OWN_PASS=1\n"
        f"log() {{ printf '%s\\n' \"$*\" | tee -a '{lane.tmp_path / 'wake.log'}' >&2; }}\n{before}",
        extra_env=_OWN_LOCK | settings,
    )


def _contacts(git) -> list[list[str]]:
    return [call for call in git.calls if {"fetch", "ls-remote", "pull", "push"} & set(call)]


@pytest.mark.rule("DISC-13")
@pytest.mark.parametrize("work", ["none", "a requirement with its own version"])
def test_a_pass_that_mints_no_version_contacts_no_remote(released, recording_shims, work):
    released.stub_pm(recording_shims)
    git = recording_shims.add("git", passthrough=True)
    if work != "none":
        released.requirement("v0.2.0-feature.md", target="v0.2.0")

    result = _wake_pass(released, recording_shims.bin_dir)

    assert result.stdout == ("idle" if work == "none" else "produced_work")
    assert git.calls  # the repository was read
    assert _contacts(git) == []


@pytest.mark.rule("DISC-13")
def test_fetch_every_pass_fetches_on_a_pass_that_mints_nothing(released, recording_shims):
    git = recording_shims.add("git", passthrough=True)

    result = _wake_pass(released, recording_shims.bin_dir, FETCH_EVERY_PASS="true")

    assert result.stdout == "idle"
    assert [call for call in _contacts(git) if "fetch" in call]


@pytest.mark.rule("DISC-13")
def test_a_release_only_the_remote_has_is_found_when_a_version_is_minted(released, recording_shims):
    git = recording_shims.add("git", passthrough=True)
    released.bug(1)

    _wake_pass(released, recording_shims.bin_dir)

    assert _contacts(git)
    (bundle,) = released.bundles()
    assert bundle.name.startswith("v0.1.3-")


@pytest.mark.rule("DISC-13")
def test_a_remote_that_never_answers_is_given_up_on_and_the_pass_goes_on(released, tmp_path):
    contacts = tmp_path / "contacts"
    install_git_network_stub(tmp_path / "stub-bin", contacts, hang_verbs=("fetch", "ls-remote"))
    released.bug(1)

    result = _wake_pass(released, tmp_path / "stub-bin", REMOTE_TIMEOUT_SECONDS="1")

    # The local tags end at ai_v0.1.1, so they give v0.1.2.
    assert result.stdout == "produced_work"
    (bundle,) = released.bundles()
    assert bundle.name.startswith("v0.1.2-")
    tried = contacts.read_text(encoding="utf-8").splitlines()
    log = (tmp_path / "wake.log").read_text(encoding="utf-8").splitlines()
    assert tried and not [line for line in tried if line.startswith("answered")]
    assert {contact: len([line for line in log if contact in line]) for contact in tried} == dict.fromkeys(tried, 1)
    assert _lock_is_free(released)


# --- the version ceilings ---------------------------------------------------


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("work", "version", "ceiling"),
    [
        ("bug", "v0.1.22", "max_patch=21"),
        ("requirement", "v1.0.0", "max_major=0"),
        ("requirement for the next patch", "v0.1.22", "max_patch=21"),
    ],
)
def test_no_version_over_a_ceiling_is_minted_or_queued(lane, recording_shims, work, version, ceiling):
    lane.stub_pm(recording_shims)
    (lane.project / "project.cfg").write_text("[project]\nproject_name = demo\n", encoding="utf-8")
    (lane.project / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv0.1.21\n", encoding="utf-8"
    )
    match work:
        case "bug":
            lane.bug(1)
        case "requirement":
            lane.requirement("v1.0.0-feature.md", target="v1.0.0")
        case _:
            lane.requirement("v0.1.0-feature.md", target="auto")
    before = _work(lane.project)

    result = _pass(lane)

    assert _work(lane.project) == before
    assert recording_shims.calls == []
    assert len(refusals(result.stderr.splitlines(), version, ceiling)) == 1


@pytest.mark.rule("VER-02")
def test_a_malformed_ceiling_blocks_the_whole_project(lane, recording_shims):
    lane.stub_pm(recording_shims)
    (lane.project / "project.cfg").write_text(
        "[project]\nproject_name = demo\n\n[versioning]\nmax_major = O\n", encoding="utf-8"
    )
    lane.bug(1)
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    before = _work(lane.project)

    result = _pass(lane)

    assert result.stdout == "blocked"
    assert _work(lane.project) == before
    assert recording_shims.calls == []


# --- a repo lock another chain holds at the first write ---------------------


def _held_until(lane: Lane, seconds: int, *, then: str = ":") -> str:
    """Bash: another chain holds the repo lock and lets go after *seconds* of waiting, having run *then*.

    Time passes only when the pass pauses, and each pause is one line of ``pauses``.
    """
    return f"""\
source {_LIB}/lock_provenance.sh
now=0
pgai_lock_wait_now() {{ echo "$now"; }}
pgai_lock_wait_pause() {{
    echo "$1" >> '{lane.tmp_path / "pauses"}'
    now=$((now + $1))
    if ((now >= {seconds})); then {then}; flock -u 9; fi
}}
{_hold_lock(lane)}"""


@pytest.mark.rule("DISC-01", "LOCK-05")
@pytest.mark.parametrize("busy_with", ["a task", "a release candidate"])
def test_a_chain_that_turned_busy_while_the_pass_waited_for_the_lock_is_not_written_into(
    lane,
    busy_with,
):
    lane.bug(1)
    lane.pm_task("PM-001-other", state="DONE", marker="x")
    status = lane.project / "tasks/PM-001-other/status.md"
    turn_busy = {
        "a task": f"sed -i s/DONE/WORKING/ '{status}'",
        "a release candidate": f"sed -i '/^## Active RC/{{n;s/none/v0.2.0/}}' '{lane.project / 'release-state.md'}'",
    }[busy_with]
    before = _work(lane.project)

    result = _pass(lane, before=_held_until(lane, 1, then=turn_busy), extra_env=_OWN_LOCK)

    assert (lane.tmp_path / "pauses").exists(), "the pass never waited for the lock"
    busy = (
        section(status, "State") if busy_with == "a task" else section(lane.project / "release-state.md", "Active RC")
    )
    assert busy == ("WORKING" if busy_with == "a task" else "v0.2.0")
    assert result.stdout == "idle"
    assert _work(lane.project) == before | {"tasks/PM-001-other/status.md": status.read_bytes()}
    assert _lock_is_free(lane)


@pytest.mark.rule("LOCK-06")
def test_the_discovery_write_waits_with_backoff_for_another_chain_and_then_takes_the_lock_as_its_own(
    lane,
    recording_shims,
):
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    seen = lane.tmp_path / "record-during-the-write"
    recording_shims.add("pm-agent.sh", at=lane.root / "scripts/pm-agent.sh", body=f"cp '{_lock_path(lane)}' '{seen}'")

    _pass(lane, before=_held_until(lane, 7), extra_env=_OWN_LOCK)

    assert (lane.tmp_path / "pauses").read_text(encoding="utf-8").split() == ["1", "2", "4"]
    assert "op=discovery-write:demo" in seen.read_text(encoding="utf-8").splitlines()
