"""
test_install_crontab_keeps_foreign_lines.py
===========================================
Behavioural tests: install-crontab.sh with an explicit --wake-tier rewrites
only the kanban-managed crontab lines -- the marked pgai-agent-kanban block
for this install root and unmarked lines naming the root -- and keeps every
other line: the operator's own jobs, MAILTO/PATH settings, another
install's block. The block keeps its place in the file, and answering yes to
the interactive prompt applies the same merge -- whether or not the crontab
already holds kanban lines.

Every test drives the real script as a subprocess against a throwaway
kanban root (tests/fixtures/upgrade_sandbox.py) with a fake crontab on PATH,
so the operator's crontab is never read or written.
"""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess

from tests.fixtures.upgrade_sandbox import INSTALL_CRONTAB_SCRIPT, TEAM_DIR, UpgradeSandbox, diagnostic

_SAFE_OVERWRITE = TEAM_DIR / "scripts" / "lib" / "safe_overwrite.sh"

_FOREIGN = "MAILTO=ops@example.com\n" "15 3 * * * /usr/local/bin/nightly-backup.sh\n"
_BEGIN = "# BEGIN pgai-agent-kanban managed block"
_END = "# END pgai-agent-kanban managed block"


def _install(sandbox: UpgradeSandbox, tier: str):
    return sandbox.run(["bash", INSTALL_CRONTAB_SCRIPT, f"--wake-tier={tier}", "--yes"])


def _crontab_text(sandbox: UpgradeSandbox) -> str:
    data = sandbox.crontab_bytes()
    assert data is not None, "no crontab was installed"
    return data.decode("utf-8")


def _wake_lines(text: str, root: pathlib.Path) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if not line.lstrip().startswith("#") and f"{root}/scripts/wake-batch.sh" in line
    ]


def test_a_run_with_no_terminal_prints_no_shell_error(tmp_path: pathlib.Path) -> None:
    """The sandbox runs the script with no controlling terminal: its terminal
    tests (the --yes pre-flight and safe_overwrite_crontab's gate) stay silent."""
    sandbox = UpgradeSandbox(tmp_path)
    sandbox.write_crontab(_FOREIGN)

    result = _install(sandbox, "small")

    assert result.returncode == 0, diagnostic(result)
    output = f"{result.stdout}\n{result.stderr}"
    assert not [line for line in output.splitlines() if "/dev/tty" in line], diagnostic(result)


class TestExplicitTierKeepsForeignLines:
    def test_non_kanban_job_is_kept_and_kanban_lines_are_written(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_FOREIGN)

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.startswith(_FOREIGN), (
            f"the operator's own lines must be kept, in order, ahead of the kanban block\n"
            f"crontab:\n{text}\n" + diagnostic(result)
        )
        assert f"{_BEGIN}: {sandbox.root}" in text and f"{_END}: {sandbox.root}" in text, text
        assert _wake_lines(text, sandbox.root), f"no kanban wake lines written\n{text}"

    def test_rerun_with_the_same_tier_is_byte_identical(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_FOREIGN)
        first = _install(sandbox, "small")
        assert first.returncode == 0, diagnostic(first)
        after_first = sandbox.crontab_bytes()

        second = _install(sandbox, "small")

        assert second.returncode == 0, diagnostic(second)
        assert sandbox.crontab_bytes() == after_first, diagnostic(second)

    def test_tier_change_replaces_only_the_kanban_block(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_FOREIGN)
        small = _install(sandbox, "small")
        assert small.returncode == 0, diagnostic(small)

        result = _install(sandbox, "large")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.startswith(_FOREIGN), text
        assert text.count(_BEGIN) == 1, f"expected exactly one kanban block\n{text}"
        assert "# Tier: large" in text and "# Tier: small" not in text, text

    def test_unmarked_lines_of_an_earlier_install_are_replaced_not_duplicated(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        sandbox.write_crontab(
            _FOREIGN
            + "# Tier: small\n"
            + f"*/5 * * * * {root}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {root}/logs/cron-pm.log 2>&1\n"
            + f"0 4 * * * {root}/scripts/cleanup.sh >> {root}/logs/cleanup.log 2>&1\n"
        )

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        outside_block = text.split(_BEGIN, 1)[0]
        assert (
            outside_block == _FOREIGN + "\n"
        ), f"only the operator's lines may remain outside the kanban block\n{text}"

    def test_another_install_roots_block_is_kept(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        other_root = tmp_path / "other_kanban_root"
        other_block = (
            f"{_BEGIN}: {other_root}\n"
            f"*/5 * * * * {other_root}/scripts/wake-batch.sh --agent=pm\n"
            f"{_END}: {other_root}\n"
        )
        sandbox.write_crontab(_FOREIGN + other_block)

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.startswith(_FOREIGN + other_block), text
        assert f"{_BEGIN}: {sandbox.root}" in text, text

    def test_unterminated_kanban_block_is_refused_and_crontab_unchanged(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(
            _FOREIGN
            + f"{_BEGIN}: {sandbox.root}\n"
            + f"*/5 * * * * {sandbox.root}/scripts/wake-batch.sh --agent=pm\n"
            + "30 2 * * * /usr/local/bin/rotate-logs.sh\n"
        )
        before = sandbox.crontab_bytes()

        result = _install(sandbox, "small")

        assert (
            result.returncode != 0
        ), "a BEGIN marker with no END cannot be merged safely; the run must refuse\n" + diagnostic(result)
        assert sandbox.crontab_bytes() == before, diagnostic(result)
        assert f"{_END}: {sandbox.root}" in result.stderr, diagnostic(result)


def _managed_jobs(text: str, root: pathlib.Path) -> list[str]:
    block = text.split(f"{_BEGIN}: {root}", 1)[1].split(f"{_END}: {root}", 1)[0]
    return [line for line in block.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _trivial_purge(root: pathlib.Path) -> str:
    return (
        f'15 4 * * * "{root}/scripts/cleanup/cleanup.sh" --trivial-only'
        f' >> "{root}/logs/cron-cleanup-trivial.log" 2>&1'
    )


def _coverage_job(root: pathlib.Path) -> str:
    return (
        "0 5 * * 0 PGAI_TESTING_COVERAGE=1 /srv/dev-tree/team/scripts/run-unit-tests.sh --coverage"
        f" >> {root}/logs/cron-coverage.log 2>&1"
    )


def _enable_trivial_purge(text: str) -> str:
    """The installed crontab with the trivial-purge opt-in uncommented."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("# 15 4 * * *") and "--trivial-only" in line:
            lines[index] = line[2:]
            return "\n".join(lines) + "\n"
    raise AssertionError(f"the installed block has no trivial-purge opt-in line\n{text}")


class TestTierChangeKeepsOperatorLines:
    def test_enabled_opt_in_and_outside_job_naming_the_root_survive_a_tier_change(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        sandbox.write_crontab(_FOREIGN)
        small = _install(sandbox, "small")
        assert small.returncode == 0, diagnostic(small)
        edited = _FOREIGN + _coverage_job(root) + "\n" + _enable_trivial_purge(_crontab_text(sandbox))[len(_FOREIGN) :]
        sandbox.write_crontab(edited)

        result = _install(sandbox, "large")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        jobs = _managed_jobs(text, root)
        assert _trivial_purge(root) in jobs, f"the enabled opt-in came back commented\n{text}"
        assert f"# {_trivial_purge(root)}" not in text, text
        outside = text.split(_BEGIN, 1)[0]
        assert _coverage_job(root) in outside.splitlines(), f"the operator's job naming the root was dropped\n{text}"
        assert "# Tier: large" in text and "# Tier: small" not in text, text
        assert any("--agent=pm" in line and "--sleep=0" in line and line.startswith("* * * * *") for line in jobs), (
            f"the block does not carry the large tier's wake lines\n{text}"
        )

    def test_rerun_after_enabling_an_opt_in_is_byte_identical(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_FOREIGN)
        first = _install(sandbox, "medium")
        assert first.returncode == 0, diagnostic(first)
        sandbox.write_crontab(_enable_trivial_purge(_crontab_text(sandbox)))
        second = _install(sandbox, "medium")
        assert second.returncode == 0, diagnostic(second)
        after_second = sandbox.crontab_bytes()

        third = _install(sandbox, "medium")

        assert third.returncode == 0, diagnostic(third)
        assert sandbox.crontab_bytes() == after_second, diagnostic(third)
        assert "Removed" not in third.stdout, diagnostic(third)

    def test_dropped_managed_line_is_listed_with_the_backup_path(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        retired_job = f"45 2 * * * {root}/scripts/wake-batch.sh --agent=po --sleep=0 >> {root}/logs/cron-po.log 2>&1"
        sandbox.write_crontab(_FOREIGN + f"{_BEGIN}: {root}\n{retired_job}\n{_END}: {root}\n")

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert retired_job not in text, text
        backups = sorted(sandbox.home.glob(".crontab.before-install-*.bak"))
        assert backups, diagnostic(result)
        assert f"each is in the backup {backups[-1]}" in result.stdout, diagnostic(result)
        assert f"  - {retired_job}" in result.stdout, diagnostic(result)
        assert retired_job in backups[-1].read_text(encoding="utf-8")


_OPERATOR_JOB = "30 2 * * * nightly-report.sh >> /var/log/nightly-report.log 2>&1"


def _block_then_operator_job(sandbox: UpgradeSandbox) -> str:
    """Install the small tier over the operator's lines, then append one
    operator job below the block."""
    sandbox.write_crontab(_FOREIGN)
    small = _install(sandbox, "small")
    assert small.returncode == 0, diagnostic(small)
    text = _crontab_text(sandbox)
    sandbox.write_crontab(text + _OPERATOR_JOB + "\n")
    return text


def _below_block(text: str, root: pathlib.Path) -> str:
    return text.split(f"{_END}: {root}", 1)[1]


class TestManagedBlockKeepsItsPlace:
    def test_operator_job_below_the_block_stays_below_it_after_a_tier_change(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        _block_then_operator_job(sandbox)

        result = _install(sandbox, "large")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert "# Tier: large" in text, text
        assert _OPERATOR_JOB in _below_block(text, sandbox.root).splitlines(), (
            f"the operator job moved above the kanban block (and its PATH= line)\n{text}"
        )
        assert text.startswith(_FOREIGN), text

    def test_rerun_with_the_block_in_the_middle_is_byte_identical(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        _block_then_operator_job(sandbox)
        first = _install(sandbox, "medium")
        assert first.returncode == 0, diagnostic(first)
        after_first = sandbox.crontab_bytes()

        second = _install(sandbox, "medium")

        assert second.returncode == 0, diagnostic(second)
        assert sandbox.crontab_bytes() == after_first, diagnostic(second)


def _medium_template(sandbox: UpgradeSandbox) -> pathlib.Path:
    """A rendered template for the sandbox root with a different wake cadence."""
    root = sandbox.root
    template = sandbox.parent / "rendered-medium.txt"
    template.write_text(
        "# Tier: medium\n"
        "PATH=/usr/local/bin:/usr/bin:/bin\n"
        f"*/2 * * * * {root}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {root}/logs/cron-pm.log 2>&1\n",
        encoding="utf-8",
    )
    return template


def _interactive_update(sandbox: UpgradeSandbox, answer: str) -> subprocess.CompletedProcess:
    """Drive safe_overwrite_crontab's prompt path (no force) with *answer* on stdin.

    The child has no controlling terminal, so the prompt reads stdin; the
    answer comes from a file, which is always ready to read.
    """
    answer_file = sandbox.parent / "answer.txt"
    answer_file.write_text(answer + "\n", encoding="utf-8")
    script = f'source "{_SAFE_OVERWRITE}"; safe_overwrite_crontab "$1" false "$2"'
    with answer_file.open(encoding="utf-8") as stdin:
        return subprocess.run(
            ["bash", "-c", script, "update", str(_medium_template(sandbox)), str(sandbox.root)],
            stdin=stdin,
            capture_output=True,
            text=True,
            env=sandbox.env({"PGAI_CRONTAB_CONFIRM": "1"}),
            cwd=str(sandbox.cwd),
            start_new_session=True,
            timeout=60,
        )


class TestInteractiveUpdateMerges:
    def test_yes_keeps_the_operator_job_and_the_prompt_says_what_changes(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        _block_then_operator_job(sandbox)
        root = sandbox.root

        result = _interactive_update(sandbox, "y")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert _OPERATOR_JOB in _below_block(text, root).splitlines(), f"the operator job did not survive a yes\n{text}"
        assert text.startswith(_FOREIGN), text
        assert "# Tier: medium" in text and "# Tier: small" not in text, text
        assert f"Updating rewrites only the kanban-managed lines for {root}; the other 3 line(s) are kept" in (
            result.stdout
        ), diagnostic(result)
        assert "Update the kanban-managed lines? [y/N]" in result.stderr, diagnostic(result)
        backups = sorted(sandbox.home.glob(".crontab.before-install-*.bak"))
        assert backups and _OPERATOR_JOB in backups[-1].read_text(encoding="utf-8"), diagnostic(result)
        dropped = [line for line in result.stdout.splitlines() if line.startswith("  - ")]
        assert dropped and f"  - {_OPERATOR_JOB}" not in dropped, diagnostic(result)
        assert f"each is in the backup {backups[-1]}" in result.stdout, diagnostic(result)

    def test_declining_leaves_the_crontab_unchanged(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        _block_then_operator_job(sandbox)
        before = sandbox.crontab_bytes()

        result = _interactive_update(sandbox, "n")

        assert result.returncode == 2, diagnostic(result)
        assert sandbox.crontab_bytes() == before, diagnostic(result)
        assert "Crontab unchanged." in result.stdout, diagnostic(result)

    def test_declined_install_names_the_merging_command(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        _block_then_operator_job(sandbox)
        before = sandbox.crontab_bytes()

        result = sandbox.run(["bash", INSTALL_CRONTAB_SCRIPT, "--yes"])

        assert result.returncode == 0, diagnostic(result)
        assert sandbox.crontab_bytes() == before, diagnostic(result)
        combined = result.stdout + result.stderr
        assert "install-crontab.sh --wake-tier=small --yes" in combined, diagnostic(result)
        assert "| crontab -" not in combined, f"the decline hint must not replace the whole crontab\n{combined}"


_OPERATOR_ONLY = "0 3 * * * /home/op/backup.sh\n"


def _legacy_wake_job(root: pathlib.Path) -> str:
    """An unmarked job from an earlier install's dispatcher: kanban-managed,
    but not the wake-batch.sh line that marks a crontab as holding kanban
    entries."""
    return f"*/10 * * * * {root}/scripts/wake-claude.sh --agent=coder >> {root}/logs/cron-coder.log 2>&1"


class TestInteractiveInstallOnForeignCrontabMerges:
    """A crontab with no kanban entries: a yes adds the block and keeps the operator's lines."""

    def test_yes_keeps_the_operator_job_appends_the_block_and_backs_up_the_original(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        sandbox.write_crontab(_OPERATOR_ONLY)

        result = _interactive_update(sandbox, "y")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.startswith(_OPERATOR_ONLY), f"the operator job did not survive a yes\n{text}"
        block = text.split(f"{_BEGIN}: {root}", 1)
        assert len(block) == 2 and f"{_END}: {root}" in block[1], f"no managed block appended\n{text}"
        assert "# Tier: medium" in block[1], text
        assert (
            f"Installing changes only the kanban-managed lines for {root}, written as a marked block; "
            "the other 1 line(s) are kept, in place." in result.stdout
        ), diagnostic(result)
        assert "Add the kanban-managed lines (your other lines are kept)? [y/N]" in result.stderr, diagnostic(result)
        assert "REPLACE" not in result.stdout + result.stderr, diagnostic(result)
        backups = sorted(sandbox.home.glob(".crontab.before-install-*.bak"))
        assert backups and backups[-1].read_text(encoding="utf-8") == _OPERATOR_ONLY, diagnostic(result)

    def test_line_the_merge_drops_is_listed_before_the_prompt_and_with_the_backup_path(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        legacy = _legacy_wake_job(sandbox.root)
        sandbox.write_crontab(_OPERATOR_ONLY + legacy + "\n")

        result = _interactive_update(sandbox, "y")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert legacy not in text and text.startswith(_OPERATOR_ONLY), text
        before_prompt = result.stdout.split("Installing will back up current crontab to:", 1)[0]
        assert "It removes 1 kanban-managed line(s) the new template does not carry:" in before_prompt, diagnostic(
            result
        )
        assert f"  - {legacy}" in before_prompt, diagnostic(result)
        backups = sorted(sandbox.home.glob(".crontab.before-install-*.bak"))
        assert backups, diagnostic(result)
        assert f"each is in the backup {backups[-1]}" in result.stdout, diagnostic(result)
        assert legacy in backups[-1].read_text(encoding="utf-8")

    def test_no_leaves_the_crontab_unchanged_and_writes_no_backup(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_OPERATOR_ONLY)

        result = _interactive_update(sandbox, "n")

        assert result.returncode == 2, diagnostic(result)
        assert sandbox.crontab_bytes() == _OPERATOR_ONLY.encode("utf-8"), diagnostic(result)
        assert "Crontab unchanged." in result.stdout, diagnostic(result)
        assert not list(sandbox.home.glob(".crontab.before-install-*.bak")), diagnostic(result)

    def test_backup_failure_aborts_before_the_crontab_is_written(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        sandbox.write_crontab(_OPERATOR_ONLY)
        sandbox.home.chmod(0o555)
        try:
            result = _interactive_update(sandbox, "y")
        finally:
            sandbox.home.chmod(0o755)

        assert result.returncode == 1, diagnostic(result)
        assert sandbox.crontab_bytes() == _OPERATOR_ONLY.encode("utf-8"), diagnostic(result)
        assert "backup failed before crontab modification" in result.stderr, diagnostic(result)


def _job_commands(text: str) -> list[str]:
    """The command part (after the five schedule fields) of every active job line."""
    commands = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or re.match(r"^\s*[A-Za-z_]\w*\s*=", line):
            continue
        commands.append(line.split(None, 5)[5])
    return commands


class TestRootWithASpace:
    """Every job line quotes the root, so a root path holding a space runs."""

    def test_installed_job_lines_parse_and_run_the_full_script_path(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path / "my kanban")
        root = sandbox.root

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        commands = _job_commands(_crontab_text(sandbox))
        assert commands, _crontab_text(sandbox)
        for command in commands:
            check = subprocess.run(["/bin/sh", "-n", "-c", command], capture_output=True, text=True)
            assert check.returncode == 0, f"{command!r}: {check.stderr}"
            assert shlex.split(command)[0].startswith(f"{root}/scripts/"), command

    def test_rerun_over_a_spaced_root_is_byte_identical(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path / "my kanban")
        sandbox.write_crontab(_FOREIGN)
        first = _install(sandbox, "medium")
        assert first.returncode == 0, diagnostic(first)
        after_first = sandbox.crontab_bytes()

        second = _install(sandbox, "medium")

        assert second.returncode == 0, diagnostic(second)
        assert sandbox.crontab_bytes() == after_first, diagnostic(second)


def _unquoted(text: str) -> str:
    """*text* as an install whose templates did not quote the root wrote it."""
    return text.replace('"', "")


class TestUnquotedEarlierInstallIsRecognised:
    def test_block_of_unquoted_lines_is_rewritten_quoted_with_nothing_listed_as_removed(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        sandbox.write_crontab(_FOREIGN)
        first = _install(sandbox, "small")
        assert first.returncode == 0, diagnostic(first)
        quoted = _crontab_text(sandbox)
        sandbox.write_crontab(_unquoted(_enable_trivial_purge(quoted)))

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.count(_BEGIN) == 1 and text.startswith(_FOREIGN), text
        assert _trivial_purge(root) in _managed_jobs(text, root), f"the enabled opt-in came back commented\n{text}"
        assert text == _enable_trivial_purge(quoted), text
        assert "kanban-managed line(s) the new template does not carry" not in result.stdout, diagnostic(result)

    def test_unmarked_unquoted_lines_are_replaced_by_the_quoted_block(self, tmp_path: pathlib.Path) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        root = sandbox.root
        sandbox.write_crontab(
            _FOREIGN
            + f"*/5 * * * * {root}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {root}/logs/cron-pm.log 2>&1\n"
        )

        result = _install(sandbox, "small")

        assert result.returncode == 0, diagnostic(result)
        text = _crontab_text(sandbox)
        assert text.split(_BEGIN, 1)[0] == _FOREIGN + "\n", text
        assert f'"{root}/scripts/wake-batch.sh" --agent=pm' in text, text
