"""Tests of ``scripts/install-crontab.sh``: the kanban's schedule goes in, the operator's crontab stays.

The crontab is the stub every test gets (``tests/conftest.py``), kept in a file
of the test's own home. No terminal is attached, so an answer to a prompt is
read from standard input.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_DECLINED = 2


class Host:
    """An install root and the home folder whose crontab the script changes."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self._tmp_path = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.root = tmp_path / "install"
        self.root.mkdir()
        self.table = self.home / ".fake_crontab"
        self.crontab_command = os.environ["PGAI_CRONTAB_CMD"]

    def install(self, *args: str, answers: str = "") -> BashResult:
        """Run the script with *args* and no terminal, *answers* waiting on standard input."""
        typed = self._tmp_path / "answers"
        typed.write_text(answers, encoding="utf-8")
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self._tmp_path / "temp"),
                "PGAI_CRONTAB_CMD": self.crontab_command,
                "ANSWERS": str(typed),
            },
        )
        return run_bash(
            self._tmp_path, f'setsid -w bash scripts/install-crontab.sh {" ".join(args)} < "$ANSWERS"', base_env=env
        )

    @property
    def crontab(self) -> str:
        return self.table.read_text(encoding="utf-8")

    def wake(self, agent: str, schedule: str) -> str:
        """The shipped wake line of *agent* for this root."""
        return (
            f'{schedule} "{self.root}/scripts/wake-batch.sh" --agent={agent} --sleep=0'
            f' >> "{self.root}/logs/cron-{agent}.log" 2>&1'
        )

    def schedules(self) -> dict[str, str]:
        """When each agent's wake runs for this root: agent to the five schedule fields."""
        found = {}
        for line in self.crontab.splitlines():
            if not line.startswith("#") and f"{self.root}/scripts/wake-batch.sh" in line:
                agent = line.split("--agent=")[1].split()[0]
                assert agent not in found, f"{agent} is scheduled twice"
                found[agent] = " ".join(line.split()[:5])
        return found

    @property
    def backups(self) -> dict[str, str]:
        """The crontab backups in the home folder: file name to content."""
        return {path.name: path.read_text(encoding="utf-8") for path in self.home.glob(".crontab.before-install-*")}


_AGENTS = ("pm", "cm", "tester", "coder", "writer")
_LARGE = dict.fromkeys(_AGENTS, "* * * * *")
_SMALL = dict(zip(_AGENTS, ("*/5 * * * *", *(f"{minute}-59/5 * * * *" for minute in range(1, 5))), strict=True))


@pytest.fixture
def host(tmp_path: pathlib.Path) -> Host:
    """A host whose crontab holds a job of the operator's and an earlier large-tier schedule of this root."""
    made = Host(tmp_path)
    lines = ["15 3 * * * /usr/local/bin/nightly-backup", *(made.wake(agent, "* * * * *") for agent in _AGENTS)]
    made.table.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return made


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize("args", [(), ("--wake-tier=small",)], ids=["no tier", "a named tier"])
def test_a_run_with_no_terminal_and_no_yes_is_declined_and_changes_nothing(host, args):
    before = host.crontab

    result = host.install(*args, answers="y\ny\ny\n")

    assert result.returncode == _DECLINED
    assert host.crontab == before
    assert host.backups == {}


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize(
    ("answer", "expected"), [("y", _SMALL), ("n", _LARGE), ("", _LARGE)], ids=["yes", "no", "none"]
)
def test_an_existing_schedule_is_replaced_only_on_a_yes_with_the_small_tier_when_none_is_named(host, answer, expected):
    before = host.crontab

    host.install("--yes", answers=f"\n{answer}\n")

    assert host.schedules() == expected
    assert "15 3 * * * /usr/local/bin/nightly-backup" in host.crontab.splitlines()
    assert (host.crontab == before) == (answer != "y")


@pytest.mark.rule("WAKE-08")
def test_a_fresh_install_that_names_no_tier_gets_the_small_schedule(tmp_path):
    host = Host(tmp_path)

    result = host.install("--yes")

    assert result.returncode == 0, result.stderr
    assert host.schedules() == _SMALL


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize("marked", [True, False], ids=["managed block", "template lines outside a block"])
def test_a_named_tier_rewrites_the_kanbans_own_lines_and_keeps_every_other_one(host, marked):
    managed = [f"PGAI_AGENT_KANBAN_ROOT_PATH={host.root}", *(host.wake(agent, at) for agent, at in _SMALL.items())]
    if marked:
        marker = f"pgai-agent-kanban managed block: {host.root}"
        managed = [f"# BEGIN {marker}", *managed, f"# END {marker}"]
    other = "/srv/other-install"
    above = [
        "# my own jobs",
        "MAILTO=ops@example.com",
        "15 3 * * * /usr/local/bin/nightly-backup",
        f'0 6 * * 1 "{host.root}/scripts/cost-report.sh" > /srv/reports/cost.txt',
    ]
    below = [
        f"0 7 * * * /usr/local/bin/rotate {host.root}/logs/cron-pm.log",
        f"# BEGIN pgai-agent-kanban managed block: {other}",
        f"PGAI_AGENT_KANBAN_ROOT_PATH={other}",
        f'*/5 * * * * "{other}/scripts/wake-batch.sh" --agent=pm --sleep=0 >> "{other}/logs/cron-pm.log" 2>&1',
        f"# END pgai-agent-kanban managed block: {other}",
    ]
    host.table.write_text("\n".join([*above, *managed, *below]) + "\n", encoding="utf-8")

    result = host.install("--wake-tier=large", "--yes")

    assert result.returncode == 0, result.stderr
    assert host.schedules() == _LARGE
    after = host.crontab.splitlines()
    assert [line for line in after if line in above + below] == above + below
    assert after.count(f"PGAI_AGENT_KANBAN_ROOT_PATH={host.root}") == 1


@pytest.mark.rule("WAKE-08")
def test_a_named_tier_drops_lists_and_backs_up_any_run_of_a_script_the_template_schedules(host):
    own = f'45 1 * * 3 "{host.root}/scripts/cleanup/cleanup.sh" --project demo >> /srv/logs/my-cleanup.log 2>&1'
    names_the_root = f"0 3 * * * /usr/bin/backup >> {host.root}/logs/backup.log"
    before = f"{own}\n{names_the_root}\n{host.crontab}"
    host.table.write_text(before, encoding="utf-8")

    result = host.install("--wake-tier=small", "--yes")

    assert result.returncode == 0, result.stderr
    assert host.schedules() == _SMALL
    after = host.crontab.splitlines()
    assert own not in after
    assert names_the_root in after
    assert own in result.stdout + result.stderr
    assert list(host.backups.values()) == [before]


def _variable_schedule(root: pathlib.Path) -> tuple[str, list[str]]:
    """A crontab that runs every wake and the sweep of *root* through the variable it assigns, and its job lines."""
    run, logs = "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts", "$PGAI_AGENT_KANBAN_ROOT_PATH/logs"
    wakes = [f"*/2 * * * * {run}/wake-batch.sh --agent={agent} >> {logs}/cron-{agent}.log 2>&1" for agent in _AGENTS]
    jobs = [*wakes, f"30 * * * * {run}/overwatch-sweep.sh >> {logs}/cron-overwatch-sweep.log 2>&1"]
    lines = [f"PGAI_AGENT_KANBAN_ROOT_PATH={root}", "PATH=/opt/python3.12/bin:/usr/bin:/bin", "", *jobs]
    return "\n".join(lines) + "\n", jobs


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize(
    ("args", "answers"),
    [(("--wake-tier=small", "--yes"), ""), (("--wake-tier=medium", "--yes"), ""), (("--yes",), "\ny\n")],
    ids=["small tier", "medium tier", "no tier answered yes"],
)
def test_a_tier_replaces_the_jobs_a_crontab_runs_through_the_roots_variable(tmp_path, args, answers):
    host = Host(tmp_path)
    before, jobs = _variable_schedule(host.root)
    host.table.write_text(before, encoding="utf-8")

    result = host.install(*args, answers=answers)

    assert result.returncode == 0, result.stderr
    active = [line for line in host.crontab.splitlines() if line and not line.startswith("#")]
    assert sum("wake-batch.sh" in line for line in active) == len(_AGENTS)
    assert sum("overwatch-sweep.sh" in line for line in active) == 1
    assert [job for job in jobs if job in active or job not in result.stdout + result.stderr] == []
    assert list(host.backups.values()) == [before]

    installed = host.crontab
    again = host.install(*args, answers=answers)

    assert again.returncode == 0, again.stderr
    assert "unchanged" in again.stdout
    assert host.crontab == installed


@pytest.mark.rule("WAKE-08")
def test_a_change_backs_the_crontab_up_and_keeps_the_newest_configured_number(host):
    before = host.crontab
    (host.root / "kanban.cfg").write_text("[install]\ncrontab_backups_keep = 2\n", encoding="utf-8")
    dated = [f".crontab.before-install-2020010{day}-120000.bak" for day in (1, 2, 3)]
    renamed = ".crontab.before-install-keep-this-one.bak"
    for name in [*dated, renamed]:
        (host.home / name).write_text(f"{name}\n", encoding="utf-8")

    result = host.install("--wake-tier=small", "--yes")

    assert result.returncode == 0, result.stderr
    kept = host.backups
    assert kept.pop(renamed) == f"{renamed}\n"
    assert kept.pop(dated[-1]) == f"{dated[-1]}\n"
    assert list(kept.values()) == [before]


@pytest.mark.rule("WAKE-08")
def test_a_crontab_the_newest_backup_already_holds_gets_no_new_backup(host):
    held = {".crontab.before-install-20200101-120000.bak": host.crontab}
    for name, text in held.items():
        (host.home / name).write_text(text, encoding="utf-8")

    result = host.install("--wake-tier=small", "--yes")

    assert result.returncode == 0, result.stderr
    assert host.schedules() == _SMALL
    assert host.backups == held


@pytest.mark.rule("WAKE-08")
def test_an_empty_crontab_after_an_install_is_warned_about_with_the_command_that_repairs_it(host, recording_shims):
    repair = f"{host.root}/scripts/install-crontab.sh --wake-tier=small --yes"
    healthy = host.install("--wake-tier=small", "--yes")
    host.crontab_command = str(recording_shims.add("crontab", body='[[ "$1" == -l ]] || cat > /dev/null').path)

    emptied = host.install("--wake-tier=small", "--yes")

    assert "WARNING" in emptied.stdout + emptied.stderr
    assert repair in emptied.stdout + emptied.stderr
    assert repair not in healthy.stdout + healthy.stderr
