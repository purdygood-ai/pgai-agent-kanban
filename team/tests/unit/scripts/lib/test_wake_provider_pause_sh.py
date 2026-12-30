"""Tests of ``scripts/lib/wake_provider_pause.sh``: what a provider's usage limit does to dispatch and to the task.

Every test stands at 2026-01-15T12:00:00Z: the pause module is given that
time, or the one the script put in ``NOW``, through its ``--now`` option.
"""

from __future__ import annotations

import datetime
import pathlib
import re

import pytest

from tests.fixtures.chain_lane import Lane
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.git_lane import GitLane
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.status_sections import section
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

TASK = "CODER-20260115-001-add-login"
SOURCE = "ai_rc/v0.2.0"
FEATURE = f"ai_feature/{TASK}"

_NEW_YORK_LIMIT = "You've hit your limit \u00b7 resets 3pm (America/New_York)"

# The pause module at the script's own time, and the two calls a wake makes.
_PAUSE = """
python3() {
  if [[ " $* " == *" pgai_agent_kanban.lib.provider_pause "* ]]; then command python3 "$@" --now "$NOW"
  else command python3 "$@"; fi
}
meet_limit() {  # <task> <status.md> <agent log>: the agent exited, its task still WORKING
  local said
  if said="$(wake_record_usage_limit_pause "$@")"; then echo "met=${said##*$'\\n'}"; else echo "met=nothing"; fi
}
gate() {  # <project> [time]: may this project dispatch?
  local NOW="${2:-$NOW}"
  if wake_provider_pause_gate "$1" >/dev/null; then echo "gate=open"; else echo "gate=held"; fi
}
"""


class LimitedTask:
    """One WORKING task, its queue and its agent's log, with the pause stage loaded as a wake loads it."""

    def __init__(self, tmp_path: pathlib.Path, clock: FixedClock) -> None:
        self.tmp_path = tmp_path
        self.clock = clock
        self.root = tmp_path / "root"
        self.tasks = self.root / "projects/demo/tasks"
        self.status = self.tasks / TASK / "status.md"
        self.status.parent.mkdir(parents=True)
        self.status.write_text(
            f"# Status\n\n## Task\n{TASK}\n\n## State\nWORKING\n\n## Summary\nHalf done.\n\n## Blockers\nnone\n\n"
            "## Needs Human\nno\n\n## Transient Retry\nretry_count: 1\nretry_limit: 3\nlast_error: overloaded\n\n"
            "## Zero Progress\nreason_code: none\ncount: 1\nlimit: 9\ndetail: none\n",
            encoding="utf-8",
        )
        self.queue = self.tasks / "queues/coder_backlog.md"
        self.queue.parent.mkdir()
        self.queue.write_text(f"# CODER Backlog\n\n- [A] {TASK}\n", encoding="utf-8")
        self.agent_log = tmp_path / "agent.log"

    def run(self, log: str, script: str, **extra_env: str) -> list[str]:
        """Run *script* after an agent that logged *log*; the ``key=value`` lines it printed itself."""
        self.agent_log.write_text(f"Reading the task.\n{log}\n", encoding="utf-8")
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "KANBAN_ROOT": str(self.root),
                "TASKS_ROOT": str(self.tasks),
                "BACKLOG": str(self.queue),
                "ACTIVE_PROVIDER": "claude",
                "AGENT": "coder",
                "TZ": "UTC",
                "NOW": self.clock.iso,
                "USAGE_LIMIT_PAUSE_SECONDS": "900",
                "STATUS": str(self.status),
                "LOG": str(self.agent_log),
            },
        )
        prelude = "set -euo pipefail\nexport WAKE_PID=$$\n" + make_log_stub_fragment(self.tmp_path / "wake.log")
        libraries = "pp_run_ops error_contract overwatch_protocol wake_task_state wake_task_transition"
        load = f'\nfor lib in {libraries} wake_provider_pause; do source "scripts/lib/$lib.sh"; done\n'
        meet = f'\nmeet() {{ meet_limit {TASK} "$STATUS" "$LOG"; }}\n'
        result: BashResult = run_bash(
            self.tmp_path, prelude + load + _PAUSE + meet + script, base_env=env, extra_env=extra_env
        )
        assert result.returncode == 0, result.stderr
        return [line for line in result.stdout.splitlines() if re.match(r"(met|gate|spent)=", line)]

    def at(self, seconds: float) -> str:
        """The time *seconds* after the fixed one."""
        return (self.clock.now + datetime.timedelta(seconds=seconds)).isoformat()

    def section(self, name: str) -> str:
        return self.status.read_text(encoding="utf-8").split(f"## {name}\n", 1)[1].split("\n## ", 1)[0].strip()

    @property
    def marker(self) -> str:
        """The bracket of the task's queue line."""
        return re.search(rf"- \[(.)\] {TASK}", self.queue.read_text(encoding="utf-8")).group(1)


@pytest.fixture
def limited(tmp_path: pathlib.Path, fixed_clock: FixedClock) -> LimitedTask:
    return LimitedTask(tmp_path, fixed_clock)


# ---------------------------------------------------------------------------
# The pause
# ---------------------------------------------------------------------------

_HOUR = 3600


@pytest.mark.rule("PROV-04")
@pytest.mark.parametrize(
    ("message", "lasts"),
    [
        pytest.param(_NEW_YORK_LIMIT, 8 * _HOUR, id="clock time in a named zone"),
        pytest.param("ERROR: You've hit your usage limit. Try again in 2h 30m.", 2.5 * _HOUR, id="delay"),
        pytest.param("Claude AI usage limit reached|1768489200", 3 * _HOUR, id="epoch"),
        pytest.param("You've hit your Sonnet limit \u00b7 resets 4pm (UTC)", 4 * _HOUR, id="limit named after a model"),
        pytest.param("You've hit your usage limit. Try again at 5:00 PM.", 5 * _HOUR, id="try again at a clock time"),
        pytest.param("5-hour limit reached", 900, id="no reset time, so the configured seconds"),
    ],
)
def test_a_usage_limit_holds_dispatch_until_its_reset_time(limited: LimitedTask, message: str, lasts: float) -> None:
    said = limited.run(message, f"meet; gate demo {limited.at(lasts - 1)}; gate demo {limited.at(lasts + 1)}")

    assert said == ["met=BACKLOG", "gate=held", "gate=open"]


@pytest.mark.rule("PROV-04")
@pytest.mark.parametrize("reset", ["12pm", "11:50am"], ids=["at the time it names", "ten minutes after it"])
def test_a_message_read_as_its_limit_resets_does_not_pause_for_a_day(limited: LimitedTask, reset: str) -> None:
    said = limited.run(f"You've hit your limit \u00b7 resets {reset} (UTC)", f"meet; gate demo {limited.at(901)}")

    assert said[-1] == "gate=open"


@pytest.mark.rule("PROV-04")
@pytest.mark.parametrize(
    "log",
    [
        pytest.param(
            "The wake pauses when the usage limit is reached; usage_limit_pause_seconds sets how long.\n"
            "The log said: Claude usage limit reached, resets 3pm (UTC).\n"
            f"I added a test for `{_NEW_YORK_LIMIT}`.",
            id="agent prose",
        ),
        pytest.param(
            "Error: insufficient_quota\nCredit balance is too low\nYou've hit your monthly spend limit",
            id="billing errors",
        ),
        pytest.param(_NEW_YORK_LIMIT + "\nstill working" * 50, id="a limit above the last 50 lines"),
    ],
)
def test_other_log_text_pauses_nothing_and_leaves_the_task_alone(limited: LimitedTask, log: str) -> None:
    before = limited.status.read_bytes()

    assert limited.run(log, "meet; gate demo") == ["met=nothing", "gate=open"]
    assert limited.status.read_bytes() == before
    assert limited.marker == "A"


@pytest.mark.rule("PROV-04")
def test_a_pause_holds_the_provider_that_met_the_limit_and_no_other(limited: LimitedTask) -> None:
    said = limited.run(_NEW_YORK_LIMIT, "meet; gate demo; ACTIVE_PROVIDER=codex; gate demo")

    assert said == ["met=BACKLOG", "gate=held", "gate=open"]


@pytest.mark.rule("PROV-04")
def test_a_limit_met_by_codex_pauses_codex_and_not_claude(limited: LimitedTask) -> None:
    said = limited.run(_NEW_YORK_LIMIT, "ACTIVE_PROVIDER=codex; meet; gate demo; ACTIVE_PROVIDER=claude; gate demo")

    assert said == ["met=BACKLOG", "gate=held", "gate=open"]


# The housekeeping between tasks, which has no part in a pause.
_NO_HOUSEKEEPING = """
for name in reconcile_stale_active reconcile_terminal_worktrees reconcile_terminal_liveness_records \\
    recheck_waiting_tasks recheck_blocked_tasks sweep_running_intake_census; do
  eval "$name() { :; }"
done
"""


class LimitedLane(Lane):
    """A chain whose first task met a usage limit in project-a."""

    def run_after_the_limit(self, clock: FixedClock, script: str) -> None:
        met = self.add_task("CM-20260115-009-met", role="cm", state="WORKING")
        log = self.work / "agent.log"
        log.write_text(_NEW_YORK_LIMIT + "\n", encoding="utf-8")
        self.run(f"""
{_PAUSE}
{_NO_HOUSEKEEPING}
NOW={clock.iso}
BACKLOG="$TEAM_ROOT/projects/project-a/tasks/queues/cm_backlog.md"
meet_limit CM-20260115-009-met '{met}' '{log}'
{script}
""")


@pytest.fixture
def limited_lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> LimitedLane:
    return LimitedLane(two_project_root, tmp_path)


@pytest.mark.rule("PROV-04")
@pytest.mark.parametrize("role", ["pm", "coder", "writer", "tester", "cm", "po"])
def test_a_limit_met_in_one_project_stops_every_role_in_the_other_project_too(
    limited_lane: LimitedLane, fixed_clock: FixedClock, role: str
) -> None:
    limited_lane.add_task(f"{role.upper()}-20260115-001-task", project="project-b", role=role)
    before = {name: text for name, text in limited_lane.task_files().items() if "project-b" in name}

    limited_lane.run_after_the_limit(
        fixed_clock, f"PGAI_KANBAN_PM_MODE=manual\nAGENT={role}\nrun_project_chain project-b"
    )

    assert limited_lane.dispatched == []
    assert {name: text for name, text in limited_lane.task_files().items() if "project-b" in name} == before


@pytest.mark.rule("PROV-04")
def test_removing_the_pause_marker_resumes_dispatch_before_the_reset_time(
    limited_lane: LimitedLane, fixed_clock: FixedClock
) -> None:
    limited_lane.add_task("WRITER-20260115-001-task", project="project-b")

    limited_lane.run_after_the_limit(
        fixed_clock, 'rm "$TEAM_ROOT/provider-pause/claude.pause"\nrun_project_chain project-b'
    )

    assert limited_lane.dispatched == [("project-b", "writer", "WRITER-20260115-001-task")]


# ---------------------------------------------------------------------------
# The task that met the limit
# ---------------------------------------------------------------------------

# Meet the limit again and again, as a task dispatched after each pause does.
_AGAIN = """
again() {
  sed -i '/^## State$/{n;s/.*/WORKING/}' "$STATUS"
  sed -i 's/^- \\[.\\]/- [A]/' "$BACKLOG"
  meet
  echo "spent=$(sed -n '/^## Zero Progress/,/^## [^Z]/s/^count: //p' "$STATUS")"
}
"""


@pytest.mark.rule("PROV-05")
def test_the_third_usage_limit_costs_the_task_no_retry_and_each_later_one_a_zero_progress_cycle(
    limited: LimitedTask,
) -> None:
    transient = limited.section("Transient Retry")
    with limited.status.open("a", encoding="utf-8") as status:
        status.write("\n## Usage Limit Requeue\ncount: 2\nlimit: 3\nsignature: none\nresumes_at: none\n")

    said = limited.run(_NEW_YORK_LIMIT, _AGAIN + "for _ in 3 4 5; do again; done", ZERO_PROGRESS_CAP="3")

    assert [line for line in said if line.startswith("spent=")] == [f"spent={count}" for count in (1, 2, 3)]
    assert limited.section("Transient Retry") == transient
    # The fifth one reached the cap of three cycles, as any other zero-progress cycle would.
    assert [line for line in said if line.startswith("met=")] == ["met=BACKLOG"] * 2 + ["met=BLOCKED"]
    assert (limited.section("State"), limited.marker) == ("BLOCKED", "B")


@pytest.mark.rule("PROV-05")
def test_the_three_free_returns_start_over_once_the_task_moved(limited: LimitedTask) -> None:
    said = limited.run(_NEW_YORK_LIMIT, _AGAIN + 'again; again; again\nwake_usage_limit_requeue_reset "$STATUS"\nagain')

    assert said == ["met=BACKLOG", "spent=1"] * 4
    assert (limited.section("State"), limited.marker) == ("BACKLOG", " ")


@pytest.mark.rule("DISP-04")
def test_a_task_that_met_a_usage_limit_resumes_on_its_feature_branch_with_its_commits(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    recording_shims: RecordingShims,
    throwaway_repo: ThrowawayRepo,
    fixed_clock: FixedClock,
) -> None:
    lane = GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source=SOURCE)
    lane.repo.git("branch", FEATURE, SOURCE)
    tip = lane.advance(FEATURE, "one.txt", "two.txt")
    lane.advance(SOURCE, "other-work.txt")
    lane.add_git_task(TASK, State="WORKING")
    status = lane.task_dir(TASK) / "status.md"
    log = tmp_path / "agent.log"
    log.write_text(_NEW_YORK_LIMIT + "\n", encoding="utf-8")

    [worktree] = lane.worktrees(
        f"{_PAUSE}\nNOW={fixed_clock.iso}\nmeet_limit {TASK} '{status}' '{log}' >&2\nsetup_worktree {TASK}"
    )

    assert (section(status, "State"), lane.marker(TASK)) == ("BACKLOG", " ")
    # The stage also keeps a branch with commits when nothing marks it, so the mark is read too.
    assert section(status, "Resume Mode") == "branch"
    assert lane.head(worktree) == (FEATURE, tip)
    assert (worktree / "one.txt").exists() and (worktree / "two.txt").exists()
