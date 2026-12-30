"""Tests of scripts/install-pseudocron.sh: when it writes the schedule and its environment, and what it backs up."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_SCRIPTS = pathlib.Path(__file__).resolve().parents[3] / "scripts"
_TEMPLATES = _SCRIPTS.parent / "templates/install"
_OWN_JOB = "*/7 * * * * bash jobs/report.sh >> logs/report.log 2>&1"
_DECLINED = 2


class Host:
    """An install root and the home folder that takes the backups."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self._tmp_path = tmp_path
        self.home = tmp_path / "home"
        self.root = tmp_path / "install"
        self.home.mkdir()
        self.root.mkdir()
        self.schedule = self.root / "pseudocron.cfg"
        self.environment = self.root / "pseudocron.env"

    def install(self, tier: str) -> BashResult:
        """Run the script for *tier* with no terminal."""
        return self.run(f"--wake-tier={tier}", "--yes")

    def run(self, *args: str, answers: str = "") -> BashResult:
        """Run the script with *args* and no terminal, *answers* waiting on standard input."""
        typed = self._tmp_path / "answers"
        typed.write_text(answers, encoding="utf-8")
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self._tmp_path / "temp"),
            },
        )
        command = shlex.join(["setsid", "-w", "bash", "scripts/install-pseudocron.sh", *args])
        return run_bash(self._tmp_path, f"{command} < {shlex.quote(str(typed))}", base_env=env)

    @property
    def backups(self) -> dict[str, str]:
        """The schedule backups in the home folder: file name to content."""
        found = self.home.glob(".pseudocron.cfg.before-install-*")
        return {path.name: path.read_text(encoding="utf-8") for path in found}


def _identity(path: pathlib.Path) -> tuple[int, int, bytes]:
    """What any write to *path* changes: its inode, its write time, its bytes."""
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, path.read_bytes()


@pytest.fixture
def host(tmp_path: pathlib.Path) -> Host:
    return Host(tmp_path)


@pytest.mark.rule("WAKE-08")
def test_a_root_without_the_two_files_gets_the_tiers_schedule_and_the_example_environment(host):
    result = host.install("medium")

    assert result.returncode == 0, result.stderr
    assert host.schedule.read_bytes() == (_TEMPLATES / "pseudocron-medium.cfg.example").read_bytes()
    assert host.environment.read_bytes() == (_SCRIPTS / "pseudocron.env.example").read_bytes()
    assert host.backups == {}


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize("own_job", ["", f"{_OWN_JOB}\n"], ids=["as-shipped", "with-an-operators-job"])
def test_a_schedule_that_would_not_change_is_neither_written_nor_backed_up(host, own_job):
    shipped = (_TEMPLATES / "pseudocron-small.cfg.example").read_text(encoding="utf-8")
    host.schedule.write_text(shipped + own_job, encoding="utf-8")
    first = host.install("small")
    before = _identity(host.schedule), host.backups

    again = host.install("small")

    assert (first.returncode, again.returncode) == (0, 0), first.stderr + again.stderr
    assert own_job in host.schedule.read_text(encoding="utf-8")
    assert (_identity(host.schedule), host.backups) == before


@pytest.mark.rule("WAKE-08")
def test_a_changed_tier_rewrites_the_schedule_and_leaves_the_environment_file_alone(host):
    old = (_TEMPLATES / "pseudocron-small.cfg.example").read_text(encoding="utf-8") + f"{_OWN_JOB}\n"
    host.schedule.write_text(old, encoding="utf-8")
    host.environment.write_text("export PATH=/opt/mine/bin\n", encoding="utf-8")
    before = _identity(host.environment)

    result = host.install("large")

    assert result.returncode == 0, result.stderr
    lines = host.schedule.read_text(encoding="utf-8").splitlines()
    assert "# Tier: large" in lines
    assert _OWN_JOB in lines
    assert list(host.backups.values()) == [old]
    assert _identity(host.environment) == before


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize(("setting", "keep"), [("", 10), ("pseudocron_backups_keep = 2\n", 2)], ids=["default", "set"])
def test_a_change_prunes_the_schedule_backups_to_the_configured_number(host, setting, keep):
    (host.root / "kanban.cfg").write_text(f"[install]\ncrontab_backups_keep = 1\n{setting}", encoding="utf-8")
    host.schedule.write_text("# the old schedule\n", encoding="utf-8")
    dated = [f".pseudocron.cfg.before-install-202001{day:02}-120000.bak" for day in range(1, 13)]
    renamed = ".pseudocron.cfg.before-install-keep-this-one.bak"
    for name in [*dated, renamed]:
        (host.home / name).write_text(f"{name}\n", encoding="utf-8")

    result = host.install("small")

    assert result.returncode == 0, result.stderr
    kept = host.backups
    assert kept.pop(renamed) == f"{renamed}\n"
    newest = kept.pop(max(kept))
    assert newest == "# the old schedule\n"
    assert sorted(kept) == dated[-(keep - 1) :]


@pytest.mark.rule("WAKE-08")
def test_a_run_with_no_terminal_and_no_yes_is_declined_and_changes_nothing(host):
    host.schedule.write_text(f"{_OWN_JOB}\n", encoding="utf-8")
    before = _identity(host.schedule)

    result = host.run("--wake-tier=large", answers="y\ny\n")

    assert result.returncode == _DECLINED
    assert (_identity(host.schedule), host.environment.exists(), host.backups) == (before, False, {})


@pytest.mark.rule("WAKE-08")
def test_a_fresh_install_that_names_no_tier_gets_the_small_schedule(host):
    result = host.run("--yes")

    assert result.returncode == 0, result.stderr
    assert host.schedule.read_bytes() == (_TEMPLATES / "pseudocron-small.cfg.example").read_bytes()


@pytest.mark.rule("WAKE-08")
@pytest.mark.parametrize("answers", ["n\n", ""], ids=["no", "none"])
def test_an_existing_schedule_is_kept_without_a_yes_when_no_tier_is_named(host, answers):
    host.schedule.write_text(f"{_OWN_JOB}\n", encoding="utf-8")
    before = _identity(host.schedule)

    host.run("--yes", answers=answers)

    assert _identity(host.schedule) == before


@pytest.mark.rule("WAKE-08")
def test_a_schedule_replaced_on_a_yes_is_backed_up_and_the_backups_are_pruned(host):
    (host.root / "kanban.cfg").write_text("[install]\npseudocron_backups_keep = 2\n", encoding="utf-8")
    host.schedule.write_text(f"{_OWN_JOB}\n", encoding="utf-8")
    dated = [f".pseudocron.cfg.before-install-2020010{day}-120000.bak" for day in (1, 2, 3)]
    for name in dated:
        (host.home / name).write_text(f"{name}\n", encoding="utf-8")

    result = host.run("--yes", answers="y\n")

    assert result.returncode == 0, result.stderr
    assert host.schedule.read_bytes() == (_TEMPLATES / "pseudocron-small.cfg.example").read_bytes()
    assert [text for _name, text in sorted(host.backups.items())] == [f"{dated[-1]}\n", f"{_OWN_JOB}\n"]
