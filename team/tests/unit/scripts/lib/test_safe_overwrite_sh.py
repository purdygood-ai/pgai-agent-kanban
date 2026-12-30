"""Tests of team/scripts/lib/safe_overwrite.sh: the operator's crontab and files are never lost."""

from __future__ import annotations

import os
import pathlib
import re

import pytest

from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, printed_remedy, run_bash, run_printed_remedy

OPERATOR_JOB = "15 3 * * * /usr/local/bin/nightly-backup"
OPERATOR_CRONTAB = f"MAILTO=ops@example.com\n{OPERATOR_JOB}\n"
INVALID_KEEP = "safe_overwrite.invalid_crontab_backups_keep"
INSTALL_PROMPT = "Install PGAI Kanban crontab now?"


class CrontabHost:
    """A home folder, an install root and a crontab of the test's own, held in a file."""

    def __init__(self, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self._tmp_path = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.root = tmp_path / "install"
        self.root.mkdir()
        self.table = tmp_path / "crontab.txt"
        self.template = tmp_path / "template"
        self.template.write_text(f"{self.job('coder')}\n", encoding="utf-8")
        self.backups_at_install = tmp_path / "backups-at-install"
        self.crontab: Shim = shims.add(
            "crontab",
            body=f"""if [[ "$1" == -l && ! -f '{self.table}' ]]; then echo "no crontab for tester" >&2; exit 1; fi
            if [[ "$1" == -l ]]; then cat '{self.table}'; exit; fi
            cat "$HOME"/.crontab.before-install-*.bak > '{self.backups_at_install}' 2>/dev/null
            cat -- "$1" > '{self.table}'""",
        )

    def job(self, agent: str) -> str:
        """A kanban line of the crontab."""
        return f"*/5 * * * * {self.root}/scripts/wake-batch.sh --agent={agent} >> {self.root}/logs/cron.log 2>&1"

    @property
    def writes(self) -> list[list[str]]:
        """The crontab calls that change the crontab."""
        return [call for call in self.crontab.calls if call != ["-l"]]

    @property
    def backups(self) -> list[str]:
        """The content of each crontab backup in the home folder."""
        return [path.read_text(encoding="utf-8") for path in sorted(self.home.glob(".crontab.before-install-*.bak"))]

    def update(
        self,
        *,
        forced: bool = False,
        answer: str = "",
        confirm: str = "1",
        home: str = "",
        path_first: pathlib.Path | None = None,
    ) -> BashResult:
        """Put the template in the crontab, with no terminal attached and *answer* waiting on standard input.

        *path_first* is a folder put ahead of everything else on ``PATH``.
        """
        answers = self._tmp_path / "answers"
        answers.write_text(answer, encoding="utf-8")
        env = {
            "PGAI_CRONTAB_CMD": str(self.crontab.path),
            "PGAI_CRONTAB_CONFIRM": confirm,
            "TEMPLATE": str(self.template),
            "FORCED": str(forced).lower(),
            "ROOT": str(self.root),
        }
        return run_bash(
            self._tmp_path,
            "setsid -w bash -c 'source scripts/lib/safe_overwrite.sh; "
            f'safe_overwrite_crontab "$TEMPLATE" "$FORCED" "$ROOT"\' < \'{answers}\'',
            base_env=build_scrubbed_env(
                home_dir=home or self.home, extra_env=env, extra_path_dirs=[path_first] if path_first else []
            ),
        )


@pytest.fixture
def host(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> CrontabHost:
    """A host whose crontab holds the operator's own lines."""
    made = CrontabHost(tmp_path, recording_shims)
    made.table.write_text(OPERATOR_CRONTAB, encoding="utf-8")
    return made


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize(
    ("kanban_lines", "forced"),
    [
        pytest.param(False, False, id="first-install-confirmed"),
        pytest.param(True, False, id="update-confirmed"),
        pytest.param(True, True, id="update-without-a-prompt"),
    ],
)
def test_the_crontab_is_backed_up_before_it_changes_and_keeps_the_operators_lines(host, kanban_lines, forced):
    before = OPERATOR_CRONTAB + (f"{host.job('pm')}\n" if kanban_lines else "")
    host.table.write_text(before, encoding="utf-8")

    result = host.update(forced=forced, answer="y\n")

    assert result.returncode == 0, result.stderr
    assert host.backups_at_install.read_text(encoding="utf-8") == before
    assert host.backups == [before]
    after = host.table.read_text(encoding="utf-8").splitlines()
    assert after[:2] == OPERATOR_CRONTAB.splitlines()
    assert host.job("coder") in after


@pytest.mark.rule("COMMON-04")
def test_lines_that_only_name_the_install_or_belong_to_another_one_are_kept(host):
    path_line = "PATH={}/bin:/usr/bin"
    host.template.write_text(f"{path_line.format(host.root)}\n{host.job('coder')}\n", encoding="utf-8")
    others = [
        f"0 4 * * * tar -czf /backup/kanban.tgz {host.root}/projects",
        f"# {host.root} is backed up at four",
        path_line.format(f"{host.root}-two"),
        host.job("coder").replace(str(host.root), f"{host.root}-two"),
    ]
    host.table.write_text("".join(f"{line}\n" for line in [*others, host.job("pm")]), encoding="utf-8")

    result = host.update(forced=True)

    assert result.returncode == 0, result.stderr
    after = host.table.read_text(encoding="utf-8").splitlines()
    assert [line for line in after if line in others] == others
    assert host.job("coder") in after


@pytest.mark.rule("WAKE-08", "WAKE-15")
def test_a_job_of_the_root_is_replaced_however_it_spells_the_root_and_every_other_line_is_kept(host, tmp_path):
    other = tmp_path / "other-install"
    taken = [
        '*/2 * * * * "${K}/scripts/wake-batch.sh" --agent=pm >> "$K/logs/cron-pm.log" 2>&1',
        "*/3 * * * * ~/install/scripts/wake-now.sh --agent=tester",
        f"*/4 * * * * cd {host.root} && bash scripts/wake-batch.sh --agent=cm",
    ]
    kept = [
        f"HOME={tmp_path}",
        f"K={host.root}",
        "10 * * * * /usr/bin/report >> $K/logs/report.log",
        "# 11 * * * * $K/scripts/wake-batch.sh --agent=coder",
        "*/8 * * * * $NOWHERE/scripts/wake-batch.sh --agent=writer",
        f"K={other}",
        "*/6 * * * * $K/scripts/wake-batch.sh --agent=pm",
        f"*/7 * * * * {other}/scripts/wake-batch.sh --agent=tester",
    ]
    before = "".join(f"{line}\n" for line in [*kept[:3], *taken, *kept[3:]])
    host.table.write_text(before, encoding="utf-8")

    result = host.update(forced=True)

    assert result.returncode == 0, result.stderr
    after = host.table.read_text(encoding="utf-8").splitlines()
    assert [line for line in after if line in kept + taken] == kept
    assert [line for line in taken if line not in result.stdout] == []
    assert host.job("coder") in after
    assert host.backups == [before]


@pytest.mark.rule("WAKE-08")
def test_an_opt_in_enabled_through_a_variable_stays_enabled_and_a_second_run_changes_nothing(host):
    optin = (
        f'15 4 * * * "{host.root}/scripts/cleanup/cleanup.sh" --trivial-only'
        f' >> "{host.root}/logs/cron-cleanup-trivial.log" 2>&1'
    )
    host.template.write_text(f"{host.job('coder')}\n# {optin}\n", encoding="utf-8")
    enabled = "15 4 * * * $K/scripts/cleanup/cleanup.sh --trivial-only >> $K/logs/cron-cleanup-trivial.log 2>&1"
    host.table.write_text(f"K={host.root}\n{enabled}\n{OPERATOR_CRONTAB}", encoding="utf-8")

    first = host.update(forced=True)

    assert first.returncode == 0, first.stderr
    installed = host.table.read_text(encoding="utf-8")
    assert enabled in installed.splitlines()
    assert f"# {optin}" not in installed.splitlines()

    again = host.update(forced=True)

    assert again.returncode == 0, again.stderr
    assert host.table.read_text(encoding="utf-8") == installed


@pytest.mark.rule("WAKE-08", "WAKE-15")
def test_with_no_python3_able_to_run_the_rule_a_job_with_the_root_written_out_is_still_replaced(host, recording_shims):
    python = recording_shims.add("python3", exit_code=1)
    host.table.write_text(f"{OPERATOR_CRONTAB}{host.job('pm')}\n", encoding="utf-8")

    result = host.update(forced=True, path_first=recording_shims.bin_dir)

    assert result.returncode == 0, result.stderr
    assert python.calls
    after = host.table.read_text(encoding="utf-8").splitlines()
    assert after[:2] == OPERATOR_CRONTAB.splitlines()
    assert host.job("coder") in after
    assert host.job("pm") not in after


@pytest.mark.rule("COMMON-04")
def test_a_backup_of_the_current_crontab_is_among_the_newest_that_are_kept(host):
    (host.root / "kanban.cfg").write_text("[install]\ncrontab_backups_keep = 2\n", encoding="utf-8")
    for day, text in (("20260101", "oldest\n"), ("20260102", "older\n")):
        (host.home / f".crontab.before-install-{day}-000000.bak").write_text(text, encoding="utf-8")

    result = host.update(forced=True)

    assert result.returncode == 0, result.stderr
    assert host.backups == ["older\n", OPERATOR_CRONTAB]


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize(
    ("forced", "status", "said"),
    [
        pytest.param(True, 1, "crontab: cannot open the crontab: Input/output error", id="tier-io-error"),
        pytest.param(False, 1, "crontab: cannot open the crontab: Input/output error", id="no-tier-io-error"),
        pytest.param(True, 2, "crontab: permission denied", id="tier-permission-denied"),
        pytest.param(False, 2, "crontab: permission denied", id="no-tier-permission-denied"),
    ],
)
def test_a_crontab_that_cannot_be_read_is_not_replaced(host, recording_shims, forced, status, said):
    recording_shims.add(
        "crontab",
        body=f"""if [[ "$1" == -l ]]; then echo "{said}" >&2; exit {status}; fi
        cat -- "$1" > '{host.table}'""",
    )

    result = host.update(forced=forced, answer="y\n")

    assert result.returncode != 0
    assert said in result.stderr
    assert INSTALL_PROMPT not in result.stdout + result.stderr
    assert host.writes == []
    assert host.backups == []
    assert host.table.read_text(encoding="utf-8") == OPERATOR_CRONTAB


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize("forced", [True, False], ids=["tier", "no-tier"])
def test_a_user_with_no_crontab_gets_a_first_install(host, forced):
    host.table.unlink()

    result = host.update(forced=forced)

    assert result.returncode == 0, result.stderr
    assert host.job("coder") in host.table.read_text(encoding="utf-8").splitlines()
    assert host.backups == []


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize("case", ["no-terminal-and-no-consent", "answered-no", "no-answer", "block-with-no-end"])
def test_a_crontab_nobody_agreed_to_change_is_left_as_it_was(host, case):
    before = f"{OPERATOR_CRONTAB}{host.job('pm')}\n"
    if case == "block-with-no-end":
        before = f"# BEGIN pgai-agent-kanban managed block: {host.root}\n{before}"
    host.table.write_text(before, encoding="utf-8")

    result = host.update(
        forced=case == "block-with-no-end",
        answer="n\n" if case == "answered-no" else "",
        confirm="" if case == "no-terminal-and-no-consent" else "1",
    )

    assert result.returncode != 0
    assert host.writes == []
    assert host.table.read_text(encoding="utf-8") == before


@pytest.mark.rule("COMMON-04")
def test_a_backup_that_cannot_be_written_stops_the_crontab_change(host, tmp_path):
    result = host.update(forced=True, home=str(tmp_path / "no-such-home"))

    assert result.returncode != 0
    assert "aborting — backup failed before crontab modification" in result.stderr
    assert host.writes == []
    assert host.table.read_text(encoding="utf-8") == OPERATOR_CRONTAB


@pytest.mark.rule("COMMON-04")
def test_an_update_that_changes_nothing_writes_no_crontab(host):
    assert host.update(forced=True).returncode == 0
    installed = host.table.read_text(encoding="utf-8")
    assert len(host.writes) == 1
    backups = host.backups

    again = host.update(forced=True)

    assert again.returncode == 0, again.stderr
    assert "unchanged" in again.stdout
    assert host.table.read_text(encoding="utf-8") == installed
    assert len(host.writes) == 1
    assert host.backups == backups


@pytest.mark.rule("CFG-04")
def test_a_bad_backup_count_is_refused_when_nothing_would_change(host):
    assert host.update(forced=True).returncode == 0
    (host.root / "kanban.cfg").write_text("[install]\ncrontab_backups_keep = many\n", encoding="utf-8")

    result = host.update(forced=True)

    assert result.returncode != 0
    assert printed_remedy(result.stderr, INVALID_KEEP)
    assert len(host.writes) == 1


@pytest.mark.rule("COMMON-01", "COMMON-04")
def test_a_refused_backup_count_changes_nothing_and_its_remedy_repairs_the_install(host, tmp_path):
    config = host.root / "kanban.cfg"
    config.write_text("[install]\ncrontab_backups_keep = 0\n", encoding="utf-8")

    refused = host.update(forced=True)

    assert refused.returncode != 0
    assert (host.writes, host.backups) == ([], [])
    remedy = run_printed_remedy(
        tmp_path, refused.stderr, INVALID_KEEP, extra_env=build_scrubbed_env(home_dir=host.home)
    )
    assert remedy.returncode == 0, remedy.stderr
    assert config.read_text(encoding="utf-8") != "[install]\ncrontab_backups_keep = 0\n"
    assert host.update(forced=True).returncode == 0
    assert host.backups == [OPERATOR_CRONTAB]


@pytest.mark.rule("COMMON-01")
def test_no_second_error_follows_a_refused_backup_count(host):
    (host.root / "kanban.cfg").write_text("[install]\ncrontab_backups_keep = 0\n", encoding="utf-8")

    result = host.update(forced=True)

    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]


@pytest.mark.rule("COMMON-01")
@pytest.mark.parametrize("case", ["no-terminal-and-no-consent", "block-with-no-end"])
def test_a_crontab_refusal_has_a_key_a_message_and_a_remedy(host, case):
    if case == "block-with-no-end":
        host.table.write_text(f"# BEGIN pgai-agent-kanban managed block: {host.root}\n", encoding="utf-8")
    before = host.table.read_text(encoding="utf-8")

    result = host.update(forced=True, confirm="" if case == "no-terminal-and-no-consent" else "1")

    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["error", "message", "remedy"]
    key, remedy = {
        "no-terminal-and-no-consent": ("safe_overwrite.crontab_no_terminal", "export PGAI_CRONTAB_CONFIRM=1"),
        "block-with-no-end": (
            "safe_overwrite.crontab_block_without_end",
            f"# END pgai-agent-kanban managed block: {host.root}",
        ),
    }[case]
    assert remedy in printed_remedy(result.stderr, key)
    assert result.returncode == {"no-terminal-and-no-consent": 2, "block-with-no-end": 1}[case]
    assert (host.writes, host.backups) == ([], [])
    assert host.table.read_text(encoding="utf-8") == before


@pytest.mark.rule("COMMON-01", "COMMON-04")
def test_a_block_closed_as_the_remedy_says_is_updated(host):
    other = f"{host.root}-two"
    host.table.write_text(
        f"# BEGIN pgai-agent-kanban managed block: {other}\n# END pgai-agent-kanban managed block: {other}\n"
        f"# BEGIN pgai-agent-kanban managed block: {host.root}\n{host.job('pm')}\n",
        encoding="utf-8",
    )

    refused = host.update(forced=True)

    assert refused.returncode == 1
    end_line = f"# END pgai-agent-kanban managed block: {host.root}"
    assert printed_remedy(refused.stderr, "safe_overwrite.crontab_block_without_end").endswith(end_line)
    with host.table.open("a", encoding="utf-8") as table:
        table.write(f"{end_line}\n")

    updated = host.update(forced=True)

    assert updated.returncode == 0, updated.stderr
    assert host.job("coder") in host.table.read_text(encoding="utf-8").splitlines()


# --- one file of the operator's -------------------------------------------------------------------


class OwnedFile:
    """A file of the operator's outside the kanban, and the shipped copy that would replace it."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self._tmp_path = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.target = tmp_path / "settings.conf"
        self.target.write_text("mine\n", encoding="utf-8")
        self.shipped = tmp_path / "shipped.conf"
        self.shipped.write_text("shipped\n", encoding="utf-8")

    @property
    def backups(self) -> list[str]:
        """The content of each backup in the home folder."""
        return [path.read_text(encoding="utf-8") for path in self.home.iterdir()]

    def install(self, answer: str = "", home: str = "") -> BashResult:
        """Install the shipped copy over the file, with no terminal attached and *answer* on standard input."""
        answers = self._tmp_path / "answers"
        answers.write_text(answer, encoding="utf-8")
        env = {"SHIPPED": str(self.shipped), "TARGET": str(self.target)}
        return run_bash(
            self._tmp_path,
            "setsid -w bash -c 'source scripts/lib/safe_overwrite.sh; "
            f'safe_overwrite_file "$SHIPPED" "$TARGET"\' < \'{answers}\'',
            base_env=build_scrubbed_env(home_dir=home or self.home, extra_env=env),
        )


@pytest.fixture
def owned_file(tmp_path: pathlib.Path) -> OwnedFile:
    """A file that differs from its shipped copy."""
    return OwnedFile(tmp_path)


@pytest.mark.rule("COMMON-04")
def test_a_confirmed_overwrite_keeps_the_old_file_as_a_backup(owned_file):
    result = owned_file.install(answer="y\n")

    assert result.returncode == 0, result.stderr
    assert owned_file.target.read_text(encoding="utf-8") == "shipped\n"
    assert owned_file.backups == ["mine\n"]


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize("case", ["answered-no", "no-answer", "backup-not-writable"])
def test_a_file_is_not_overwritten_without_consent_and_a_backup(owned_file, tmp_path, case):
    answer = {"answered-no": "n\n", "no-answer": "", "backup-not-writable": "y\n"}[case]
    home = str(tmp_path / "no-such-home") if case == "backup-not-writable" else ""

    result = owned_file.install(answer=answer, home=home)

    assert result.returncode != 0
    assert owned_file.target.read_text(encoding="utf-8") == "mine\n"


@pytest.mark.rule("COMMON-04")
def test_installing_an_identical_file_asks_nothing_and_writes_nothing(owned_file):
    owned_file.target.write_text("shipped\n", encoding="utf-8")
    os.utime(owned_file.target, (1_000_000_000, 1_000_000_000))

    result = owned_file.install(answer="y\n")

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert owned_file.target.stat().st_mtime == 1_000_000_000
    assert owned_file.backups == []


# --- the crontab again: a bad backup count, and two updates within one second --------------------------------


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("value", ["many", "-5"])
def test_a_backup_count_that_is_not_a_number_of_one_or_more_is_refused_before_anything_is_written(host, value):
    (host.root / "kanban.cfg").write_text(f"[install]\ncrontab_backups_keep = {value}\n", encoding="utf-8")
    older = host.home / ".crontab.before-install-20260101-000000.bak"
    older.write_text("older\n", encoding="utf-8")

    result = host.update(forced=True)

    assert result.returncode != 0
    assert printed_remedy(result.stderr, INVALID_KEEP)
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert "crontab_backups_keep" in message and f"'{value}'" in message
    assert (host.writes, host.backups) == ([], ["older\n"])
    assert host.table.read_text(encoding="utf-8") == OPERATOR_CRONTAB


@pytest.mark.rule("CFG-04")
def test_a_bad_backup_count_is_refused_on_a_first_install_too(host):
    (host.root / "kanban.cfg").write_text("[install]\ncrontab_backups_keep = many\n", encoding="utf-8")
    host.table.unlink()

    result = host.update(forced=True)

    assert result.returncode != 0
    assert printed_remedy(result.stderr, INVALID_KEEP)
    assert host.writes == []


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("config", ["[install]\ncrontab_backups_keep = 3\n", None], ids=["three", "no-key"])
def test_a_first_install_with_a_good_backup_count_or_none_writes_no_backup(host, config):
    if config is not None:
        (host.root / "kanban.cfg").write_text(config, encoding="utf-8")
    host.table.unlink()

    result = host.update(forced=True)

    assert result.returncode == 0, result.stderr
    assert host.job("coder") in host.table.read_text(encoding="utf-8").splitlines()
    assert host.backups == []


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("header", ["[ install ]", "[install]"])
def test_the_remedy_of_a_refused_backup_count_works_under_a_section_header_with_blanks(host, tmp_path, header):
    (host.root / "kanban.cfg").write_text(f"{header}\ncrontab_backups_keep = many\n", encoding="utf-8")
    refused = host.update(forced=True)

    remedy = run_printed_remedy(
        tmp_path, refused.stderr, INVALID_KEEP, extra_env=build_scrubbed_env(home_dir=host.home)
    )

    assert remedy.returncode == 0, remedy.stderr
    assert host.update(forced=True).returncode == 0


@pytest.mark.rule("COMMON-04")
@pytest.mark.parametrize("keep", [None, 1], ids=["default-count", "keep-one"])
def test_two_updates_within_one_second_keep_the_backup_of_the_crontab_before_the_first(
    host, tmp_path, fixed_clock, keep
):
    if keep is not None:
        (host.root / "kanban.cfg").write_text(f"[install]\ncrontab_backups_keep = {keep}\n", encoding="utf-8")
    before = f"{OPERATOR_CRONTAB}{host.job('pm')}\n"
    host.table.write_text(before, encoding="utf-8")
    second = tmp_path / "second-template"
    second.write_text(f"{host.job('writer')}\n", encoding="utf-8")
    env = {
        "PGAI_CRONTAB_CMD": str(host.crontab.path),
        "PGAI_CRONTAB_CONFIRM": "1",
        "FIRST": str(host.template),
        "SECOND": str(second),
        "ROOT": str(host.root),
        **fixed_clock.env,
    }

    result = run_bash(
        tmp_path,
        "source scripts/lib/safe_overwrite.sh; "
        'safe_overwrite_crontab "$FIRST" true "$ROOT" && safe_overwrite_crontab "$SECOND" true "$ROOT"',
        base_env=build_scrubbed_env(home_dir=host.home, extra_env=env),
    )

    assert result.returncode == 0, result.stderr
    assert len(host.writes) == 2
    names = sorted(path.name for path in host.home.glob(".crontab.before-install-*.bak"))
    assert all(re.fullmatch(r"\.crontab\.before-install-\d{8}-\d{6}\.bak", name) for name in names)
    after_first = host.backups[-1]
    assert after_first != before
    assert host.backups == ([after_first] if keep == 1 else [before, after_first])
