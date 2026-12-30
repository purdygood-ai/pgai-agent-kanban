"""Tests of ``scripts/wake-batch.sh``: which batches a firing starts, when, and how it ends.

The provider wake script a batch runs is a stand-in, so no wake is worked here.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
from typing import NamedTuple

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

A, B = "project-a", "project-b"
_IN_THE_YEAR_2100 = 4102444800
_TEAM = pathlib.Path(__file__).resolve().parents[3]

# A batch that waits until it is told to stop, notes the signal and ends as a stopped process does.
_WAITS_FOR_A_SIGNAL = """
stop() { echo "$1" > "{work}/signal-$PGAI_WAKE_BATCH_PROJECT"; exit $((128 + $(kill -l "$1"))); }
for name in TERM INT HUP; do trap "stop $name" "$name"; done
touch "{work}/waiting-$PGAI_WAKE_BATCH_PROJECT"
cat "{work}/never" &
wait $!
"""

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file whatever its mode")


class Batch(NamedTuple):
    """One provider wake a firing started."""

    project: str
    pid: int
    args: list[str]


class Install:
    """An install with project-a and project-b, and the ``wake-batch.sh`` that fires on it."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path, shims: RecordingShims) -> None:
        self.root = root
        self.work = work
        self.registry = root / "projects.cfg"
        self._shims = shims
        self._log = work / "batches"
        self._log.touch()
        os.mkfifo(work / "never")
        # The script finds its provider wake beside its own real path, so it is a copy; what it loads is linked.
        scripts = work / "team/scripts"
        scripts.mkdir(parents=True)
        self._script = pathlib.Path(shutil.copy(_TEAM / "scripts/wake-batch.sh", scripts))
        (scripts / "lib").symlink_to(_TEAM / "scripts/lib")
        (scripts.parent / "pgai_agent_kanban").symlink_to(_TEAM / "pgai_agent_kanban")
        self.batches_do("exit 0")
        self._env = build_scrubbed_env(
            home_dir=work,
            extra_path_dirs=[shims.bin_dir],
            extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(work / "temp")},
        )

    def batches_do(self, body: str) -> None:
        """Make every batch note itself, then run *body*."""
        note = f'printf "%s\\t%s\\t%s\\n" "$PGAI_WAKE_BATCH_PROJECT" "$$" "$*" >> {shlex.quote(str(self._log))}'
        self._shims.add("claude.sh", at=self._script.parent / "wake/claude.sh", body=f"{note}\n{body}")

    @property
    def batches(self) -> list[Batch]:
        """Every batch started so far, by project name."""
        rows = [line.split("\t") for line in self._log.read_text(encoding="utf-8").splitlines()]
        return sorted(Batch(project, int(pid), args.split()) for project, pid, args in rows)

    @property
    def projects_started(self) -> list[str]:
        return [batch.project for batch in self.batches]

    def fire(self, *args: str, **env: str) -> BashResult:
        """Fire once with *args*, and *env* added to the environment, and wait for the end."""
        return run_bash(self.work, f"bash {shlex.join([str(self._script), *args])}", base_env=self._env | env)

    def start(self, holder: ProcessHolder, *args: str) -> subprocess.Popen:
        """Start a firing that the test ends or signals; no signal is ignored, whatever started the tests."""
        argv = ["env", "--default-signal=TERM,INT,HUP", "bash", str(self._script), *args]
        return holder.start(argv, env=self._env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def record(self, agent: str, project: str) -> pathlib.Path:
        """The guard record of *agent*'s batch for *project*."""
        return self.root / f"locks/wake-batch-{agent}-{project}.record"

    def write_record(self, agent: str, project: str, pid: int, start_time: str = "") -> None:
        """Leave a guard record that names *pid*."""
        start = start_time and f"pid_start={start_time}\n"
        text = f"holder=wake-batch\npid={pid}\nop=wake-batch:{agent}:{project}\ntask=none\n"
        text += f"acquired_at=2026-01-15T12:00:00Z\n{start}"
        self.record(agent, project).write_text(text, encoding="utf-8")

    def recorded_pid(self, agent: str, project: str) -> int:
        found = re.search(r"^pid=(\d+)$", self.record(agent, project).read_text(encoding="utf-8"), re.MULTILINE)
        assert found
        return int(found[1])

    @property
    def inbox(self) -> list[str]:
        """The operator-inbox entries of every project."""
        texts = [path.read_text(encoding="utf-8") for path in self.root.glob("projects/*/operator-inbox.md")]
        return [entry for text in texts for entry in re.split(r"^(?=### INBOX-)", text, flags=re.MULTILINE)[1:]]


@pytest.fixture
def install(two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Install:
    work = tmp_path / "work"
    work.mkdir()
    return Install(two_project_root, work, recording_shims)


def _ended(firing: subprocess.Popen) -> int:
    """The exit status of *firing*, which must end soon."""
    wait_until(lambda: firing.poll() is not None, what="the end of the firing")
    return firing.returncode


@pytest.mark.rule("WAKE-01")
@pytest.mark.parametrize(
    "args", [["--agent=coder"], ["-s", "0", "coder"]], ids=["agent-option", "short-flag-value-first"]
)
def test_a_project_whose_earlier_batch_still_runs_is_skipped_with_one_log_line(
    install: Install, process_holder: ProcessHolder, args: list[str]
) -> None:
    # Only project-a's first batch stays: one started beside it ends at once and shows in the list.
    stays = f'[[ $PGAI_WAKE_BATCH_PROJECT == {A} ]] && mkdir "{install.work}/first" && exec cat "{install.work}/never"'
    install.batches_do(f"{stays}\nexit 0")
    install.start(process_holder, "--agent=coder")
    wait_until(lambda: install.projects_started == [A, B], what="the first firing's batches")
    running = install.batches[0].pid
    other = pathlib.Path(f"/proc/{install.batches[1].pid}")
    wait_until(lambda: not other.exists(), what="the end of project-b's batch")

    second = install.fire(*args)

    assert second.returncode == 0
    assert install.projects_started == [A, B, B]
    said = [line for line in second.stdout.splitlines() if A in line]
    assert len(said) == 1
    assert str(running) in said[0]
    assert install.recorded_pid("coder", A) == running


@pytest.mark.rule("WAKE-01")
@pytest.mark.parametrize("holder", ["dead", "reused"])
def test_a_guard_record_whose_pid_is_dead_or_reused_is_taken_over_at_once(
    install: Install, process_holder: ProcessHolder, holder: str
) -> None:
    if holder == "dead":
        install.write_record("coder", A, process_holder.dead_pid())
    else:
        # Start time 1 is no process a test can start: the pid now belongs to another one.
        install.write_record("coder", A, process_holder.start().pid, start_time="1")

    install.fire("--agent=coder")

    assert install.projects_started == [A, B]
    assert install.recorded_pid("coder", A) == install.batches[0].pid


@pytest.mark.rule("WAKE-02")
def test_one_firing_works_its_projects_side_by_side_each_batch_with_its_own(
    install: Install, process_holder: ProcessHolder
) -> None:
    # Each side of the pipe waits for the other: a second batch that waits for the first never comes.
    meet = install.work / "meet"
    os.mkfifo(meet)
    install.batches_do(f'if [[ $PGAI_WAKE_BATCH_PROJECT == {A} ]]; then read -r _ < "{meet}"; else echo > "{meet}"; fi')

    firing = install.start(process_holder, "--agent=coder")

    assert _ended(firing) == 0
    assert install.projects_started == [A, B]


@pytest.mark.rule("WAKE-02")
@pytest.mark.parametrize(("agent", "started"), [("coder", [B]), ("writer", [A, B])])
def test_a_running_batch_holds_back_only_its_own_project_and_agent(
    install: Install, process_holder: ProcessHolder, agent: str, started: list[str]
) -> None:
    install.write_record("coder", A, process_holder.start().pid)

    install.fire(f"--agent={agent}")

    assert install.projects_started == started


@pytest.mark.rule("WAKE-03")
@pytest.mark.parametrize(
    "args", [["--agent=codr"], ["coder", "writer"], ["--agent"]], ids=["mistyped", "two-words", "no-value"]
)
def test_a_firing_that_cannot_read_its_agent_starts_nothing_and_writes_no_lock_file(
    install: Install, args: list[str]
) -> None:
    result = install.fire(*args)

    assert result.returncode == 1
    assert "wake_batch.agent_undetermined" in result.stderr
    assert install.batches == []
    assert list((install.root / "locks").iterdir()) == []


@pytest.mark.rule("WAKE-02")
@pytest.mark.parametrize(("only", "started"), [(B, [B]), ("project-c", [])], ids=["registered", "not registered"])
def test_a_firing_started_for_one_project_starts_a_batch_for_that_registered_project_alone(
    install: Install, only: str, started: list[str]
) -> None:
    with install.registry.open("a", encoding="utf-8") as registry:
        registry.write("\n[project:bad.name]\npriority=0\nenabled=true\n")

    result = install.fire("--agent=pm", PGAI_WAKE_BATCH_PROJECT=only)

    assert result.returncode == 0
    assert install.projects_started == started
    assert not install.record("pm", A).exists()
    assert install.inbox == []


@needs_file_permissions
@pytest.mark.rule("WAKE-03")
def test_an_unreadable_registry_refuses_every_firing_and_asks_the_operator_once(install: Install) -> None:
    install.registry.chmod(0)

    results = [install.fire("--agent=coder") for _ in range(2)]

    assert [result.returncode for result in results] == [1, 1]
    assert all("wake_batch.registry_unreadable" in result.stderr for result in results)
    assert install.batches == []
    assert len(install.inbox) == 1
    assert str(install.registry) in install.inbox[0]


@pytest.mark.rule("WAKE-03")
@pytest.mark.parametrize("registry", ["missing", "empty"])
def test_a_firing_with_no_registered_project_is_no_fault(install: Install, registry: str) -> None:
    install.registry.write_text("", encoding="utf-8")
    if registry == "missing":
        install.registry.unlink()

    result = install.fire("--agent=coder")

    assert result.returncode == 0
    assert install.batches == []
    assert install.inbox == []


@pytest.mark.rule("WAKE-03")
@pytest.mark.parametrize("name", ["bad.name", "bad_name"], ids=["dotted", "underscore"])
def test_a_name_that_is_not_plain_gets_no_batch_and_one_inbox_entry_while_the_others_are_woken(
    install: Install, name: str
) -> None:
    with install.registry.open("a", encoding="utf-8") as registry:
        registry.write(f"\n[project:{name}]\npriority=0\nenabled=true\n")

    results = [install.fire("--agent=coder") for _ in range(2)]

    assert [result.returncode for result in results] == [0, 0]
    assert install.projects_started == [A, A, B, B]
    assert len(install.inbox) == 1
    assert name in install.inbox[0]


@pytest.mark.rule("WAKE-04")
@pytest.mark.parametrize(
    ("first", "second", "expected"), [(0, 0, 0), (0, 7, 7), (3, 7, 3)], ids=["none-fails", "one-fails", "both-fail"]
)
def test_a_firing_exits_with_the_first_non_zero_status_of_its_batches(
    install: Install, first: int, second: int, expected: int
) -> None:
    install.batches_do(f"[[ $PGAI_WAKE_BATCH_PROJECT == {A} ]] && exit {first}\nexit {second}")

    assert install.fire("--agent=coder").returncode == expected


@pytest.mark.rule("WAKE-04")
@pytest.mark.parametrize(("name", "status"), [("TERM", 143), ("INT", 130), ("HUP", 129)])
def test_a_signal_to_a_firing_reaches_every_batch_it_started(
    install: Install, process_holder: ProcessHolder, name: str, status: int
) -> None:
    install.batches_do(_WAITS_FOR_A_SIGNAL.replace("{work}", str(install.work)))
    firing = install.start(process_holder, "--agent=coder")
    wait_until(lambda: len(list(install.work.glob("waiting-*"))) == 2, what="both batches at work")

    firing.send_signal(getattr(signal, f"SIG{name}"))

    assert _ended(firing) == status
    assert {path.name: path.read_text(encoding="utf-8").strip() for path in install.work.glob("signal-*")} == {
        f"signal-{A}": name,
        f"signal-{B}": name,
    }


@pytest.mark.rule("WAKE-04")
def test_a_signal_while_the_batches_are_being_started_reaches_the_first_and_starts_no_other(
    install: Install, process_holder: ProcessHolder, recording_shims: RecordingShims
) -> None:
    # The older registry form lists the bad name between the two projects, and its inbox entry is the pause.
    install.registry.write_text(f"{A}:1\nbad_name:2\n{B}:3\n", encoding="utf-8")
    pause = install.work / "pause"
    os.mkfifo(pause)
    recording_shims.add(
        "python3",
        body=f'[[ "$*" == *overwatch.inbox* ]] || exit 0\ntouch "{install.work}/paused"\nread -r _ < "{pause}"',
    )
    install.batches_do(_WAITS_FOR_A_SIGNAL.replace("{work}", str(install.work)))
    firing = install.start(process_holder, "--agent=coder")
    wait_until(lambda: (install.work / "paused").exists(), what="the pause between the two batches")
    wait_until(lambda: (install.work / f"waiting-{A}").exists(), what="the first batch at work")

    firing.send_signal(signal.SIGTERM)
    pause.write_text("go on\n", encoding="utf-8")

    assert _ended(firing) == 143
    assert (install.work / f"signal-{A}").read_text(encoding="utf-8").strip() == "TERM"
    assert install.projects_started == [A]


@pytest.mark.rule("WAKE-04")
def test_a_guard_record_outlives_its_batch_and_the_next_firing_takes_it_over(install: Install) -> None:
    install.fire("--agent=coder")
    first = install.batches[0].pid

    assert install.recorded_pid("coder", A) == first

    install.fire("--agent=coder")

    assert install.projects_started == [A, A, B, B]
    assert install.recorded_pid("coder", A) in {batch.pid for batch in install.batches[:2]} - {first}


@pytest.mark.rule("WAKE-10")
def test_the_stagger_is_slept_once_by_the_firing_and_not_by_its_batches(
    install: Install, recording_shims: RecordingShims
) -> None:
    sleep = recording_shims.add("sleep")

    install.fire("--agent=coder", "--sleep=21")

    assert sleep.calls == [["21"]]
    assert install.projects_started == [A, B]
    # The last --sleep is the one a wake goes by.
    assert [[arg for arg in batch.args if "sleep" in arg][-1] for batch in install.batches] == ["--sleep=0"] * 2


@pytest.mark.rule("WAKE-10")
def test_a_halt_set_during_the_stagger_starts_no_batch(install: Install, recording_shims: RecordingShims) -> None:
    sleep = recording_shims.add("sleep", body=f'touch "{install.root}/HALT"')

    result = install.fire("--agent=coder", "--sleep=21")

    assert sleep.calls == [["21"]]
    assert result.returncode == 0
    assert install.batches == []
    assert list((install.root / "locks").iterdir()) == []


@pytest.mark.rule("CFG-08")
def test_a_disabled_project_gets_no_batch_while_the_others_are_woken(install: Install) -> None:
    registry = install.registry.read_text(encoding="utf-8")
    install.registry.write_text(registry.replace("enabled=true", "enabled = false", 1), encoding="utf-8")

    result = install.fire("--agent=coder")

    assert result.returncode == 0
    assert install.projects_started == [B]
    assert not install.record("coder", A).exists()


@pytest.mark.rule("WAKE-12")
@pytest.mark.parametrize(("agent", "started"), [("coder", [B]), ("writer", [A, B])])
def test_a_project_unchanged_since_an_agents_last_idle_pass_gets_no_batch_of_that_agent(
    install: Install, agent: str, started: list[str]
) -> None:
    queue = install.root / f"projects/{A}/tasks/queues/coder_backlog.md"
    assert queue.exists()
    # What a clean idle pass of the coder leaves: when the stamp expires, then the inputs of the project.
    stamp = install.root / f"locks/wake-idle-coder-{A}.stamp"
    stamp.write_text(f"{_IN_THE_YEAR_2100}\n{queue}\n", encoding="utf-8")

    result = install.fire(f"--agent={agent}")

    assert result.returncode == 0
    assert install.projects_started == started
    assert install.record(agent, A).exists() is (A in started)
