"""
test_upgrade_partial_deposit.py
===============================
Integration tests for how team/scripts/upgrade.sh's phase-2 body ends when
the deposit did not put every changed item in place.

An upgrade run with no TTY and no --force skips every managed item that
differs from the source tree. Stamping VERSION over such a root would
record a version whose files are not all there, and the migrations up to
that version would fall out of every later run's (installed, target]
range. These tests pin the behaviour that prevents it:

  - a skipped item stops the run before the VERSION stamp and the
    migrations, and exits non-zero naming the --force re-run and what that
    re-run overwrites and moves aside;
  - a --force run lists every installed file it replaced while it differed
    in logs/upgrade-<UTC timestamp>-overwritten.txt and names that list and
    the pre-upgrade tarball on an "Overwritten:" summary line, which reads
    "none", with no list written, when nothing differed;
  - once VERSION is stamped, only the newest [install] upgrade_backups_keep
    (default 3) pre-upgrade tarballs of this root stay in HOME, each mode
    600; another root's tarball and a hand-named file survive; an invalid
    count is refused dual-channel, deletes nothing and the upgrade still
    exits 0; a run stopped before the stamp deletes nothing;
  - the --force re-run then stamps the new VERSION and applies every
    migration in the range from the old version;
  - a run where every managed item is already identical in place is a
    full deposit: it stamps VERSION and runs migrations as before;
  - the migrations come from the source tree's own runner, never from the
    copy already installed under the root;
  - the success summary names the installed root's
    scripts/container-build.sh --all as the way to rebuild container images;
  - a staged shipped skill edited in the skill staging directory is such an
    item: without --force it is left as edited and the refusal names it and
    the --force re-run, with --force it is overwritten -- while an
    operator-added skill beside it is byte-identical after both runs, never
    moved to retired/, and named as operator-owned.

Every test drives the real upgrade.sh as a subprocess against a throwaway
kanban root (tests/fixtures/upgrade_sandbox.py): HOME inside the sandbox, a
fake crontab on PATH, no controlling terminal.
"""

from __future__ import annotations

import os
import pathlib
import re
import stat
import subprocess
import tarfile

from pgai_agent_kanban.lib import semver
from tests.fixtures.upgrade_sandbox import REPO_ROOT, UpgradeSandbox, diagnostic

_OLD_VERSION = "v2.22.5"
_MIGRATIONS_DIR = REPO_ROOT / "team" / "scripts" / "migrations"
_DESTINATION = re.compile(r"_to_(v\d+\.\d+\.\d+)\.sh$")
_SEEDED_KEY = re.compile(r"^\s*#?\s*overwatch_resolve\s*=", re.MULTILINE)


def _tree_version() -> str:
    return (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()


def _migrations_in_range() -> list[str]:
    """Every migration shipped next to this tree's runner whose destination
    falls in (_OLD_VERSION, this tree's VERSION] -- the set an upgrade from
    _OLD_VERSION must apply (team/scripts/migrations/README.md, "Selection
    rule"). A migration whose destination is above the tree's VERSION is
    not selected until VERSION reaches it."""
    target = _tree_version()
    names = []
    for path in _MIGRATIONS_DIR.glob("migrate_v*_to_v*.sh"):
        match = _DESTINATION.search(path.name)
        if match and semver.gt(match.group(1), _OLD_VERSION) and semver.le(match.group(1), target):
            names.append(path.name)
    return sorted(names)


def _migrations_reported(stdout: str) -> list[str]:
    return sorted(re.findall(r"\[run\]\s+(migrate_\S+\.sh)", stdout))


def _deposited_sandbox(tmp_path: pathlib.Path) -> UpgradeSandbox:
    """A root fully deposited from this tree, then wound back to look like
    an install at _OLD_VERSION that no migration has touched yet."""
    sandbox = UpgradeSandbox(tmp_path)
    original_cfg = sandbox.project_cfg.read_bytes()
    sandbox.version_file.write_text(f"{_OLD_VERSION}\n", encoding="utf-8")
    first = sandbox.run_upgrade_phase2()
    assert first.returncode == 0, "fixture deposit failed\n" + diagnostic(first)

    sandbox.version_file.write_text(f"{_OLD_VERSION}\n", encoding="utf-8")
    sandbox.project_cfg.write_bytes(original_cfg)
    return sandbox


def _overwatch_backlog(sandbox: UpgradeSandbox) -> pathlib.Path:
    return sandbox.root / "projects" / sandbox.project_name / "tasks" / "queues" / "overwatch_backlog.md"


def _assert_no_migration_ran(sandbox: UpgradeSandbox, cfg_before: bytes, result) -> None:
    assert (
        sandbox.project_cfg.read_bytes() == cfg_before
    ), "project.cfg changed although the run stopped before the migrations\n" + diagnostic(result)
    assert _migrations_reported(result.stdout) == [], diagnostic(result)


def _assert_every_migration_ran(sandbox: UpgradeSandbox, result) -> None:
    expected = _migrations_in_range()
    assert (
        _migrations_reported(result.stdout) == expected
    ), f"expected every migration in ({_OLD_VERSION}, {_tree_version()}] to run: {expected}\n" + diagnostic(result)
    assert _SEEDED_KEY.search(sandbox.project_cfg.read_text(encoding="utf-8")), diagnostic(result)
    # OVERWATCH keeps no queue file: its migration step is a narrated no-op.
    assert not _overwatch_backlog(sandbox).exists(), diagnostic(result)


class TestSkippedItemStopsBeforeStampAndMigrations:
    def test_differing_managed_directory_without_force_keeps_old_version(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        role_file = sandbox.root / "roles" / "CODER.md"
        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nlocal edit\n", encoding="utf-8")
        cfg_before = sandbox.project_cfg.read_bytes()

        result = sandbox.run_upgrade_phase2()
        output = result.stdout + result.stderr

        assert (
            result.returncode != 0
        ), "an upgrade that left a changed item undeposited must exit non-zero\n" + diagnostic(result)
        assert (
            sandbox.version_file.read_text(encoding="utf-8").strip() == _OLD_VERSION
        ), "VERSION must keep the old version when an item was skipped\n" + diagnostic(result)
        _assert_no_migration_ran(sandbox, cfg_before, result)
        assert "upgrade.partial-deposit" in output, diagnostic(result)
        assert "team/roles" in output, "the refusal must name the skipped item\n" + diagnostic(result)
        assert "--force" in output, "the refusal must name the --force re-run\n" + diagnostic(result)

    def test_force_rerun_stamps_new_version_and_applies_every_migration(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        role_file = sandbox.root / "roles" / "CODER.md"
        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nlocal edit\n", encoding="utf-8")

        refused = sandbox.run_upgrade_phase2()
        assert refused.returncode != 0, diagnostic(refused)

        result = sandbox.run_upgrade_phase2("--force")
        assert result.returncode == 0, diagnostic(result)
        assert sandbox.version_file.read_text(encoding="utf-8").strip() == _tree_version(), diagnostic(result)
        _assert_every_migration_ran(sandbox, result)
        assert (
            role_file.read_bytes() == (REPO_ROOT / "team" / "roles" / "CODER.md").read_bytes()
        ), "--force must deposit the skipped item\n" + diagnostic(result)


_FORCE_COST = (
    "That --force re-run overwrites every changed shipped file, local edits included (the pre-upgrade backup "
    "tarball keeps the old copies), and moves files the release does not ship out of the deposited directories "
    "to retired/<UTC timestamp>/."
)


def _overwritten_lists(sandbox: UpgradeSandbox) -> list[pathlib.Path]:
    return sorted((sandbox.root / "logs").glob("upgrade-*-overwritten.txt"))


def _summary(stdout: str, label: str) -> str:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith(f"{label}:")]
    assert len(lines) == 1, f"expected one {label}: summary line, found {lines}\n{stdout}"
    return lines[0]


def _tarball(home: pathlib.Path, stamp: str, top: str) -> pathlib.Path:
    """A gzipped tar in *home* named as phase 1 names its backup, whose first
    entry is the directory *top*, created mode 600 as phase 1 creates it."""
    path = home / f"pgai-kanban-backup-{stamp}.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(f"{top}")
        info.type = tarfile.DIRTYPE
        archive.addfile(info)
        info = tarfile.TarInfo(f"{top}/secrets")
        archive.addfile(info)
    path.chmod(0o600)
    return path


class TestOverwrittenFilesAreNamed:
    def test_refusal_says_what_the_force_rerun_costs_and_its_remedy_is_unchanged(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        role_file = sandbox.root / "roles" / "CODER.md"
        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nLOCAL EDIT\n", encoding="utf-8")

        result = sandbox.run_upgrade_phase2()

        assert result.returncode != 0, diagnostic(result)
        message = re.search(r"^message:\s+(.+)$", result.stderr, re.MULTILINE)
        assert message and message.group(1).endswith(
            f"Re-run with --force to deposit everything and finish. {_FORCE_COST}"
        )
        remedy = re.search(r"^remedy:\s+(.+)$", result.stderr, re.MULTILINE)
        assert remedy and remedy.group(1) == (
            f"PGAI_AGENT_KANBAN_ROOT_PATH='{sandbox.root}' '{sandbox.root}/scripts/upgrade.sh' "
            f"--dev-tree '{REPO_ROOT}' --force"
        ), diagnostic(result)
        assert _overwritten_lists(sandbox) == [], "a run that replaced nothing wrote an overwritten list"

    def test_force_lists_each_overwritten_file_and_names_the_tarball(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        role_file = sandbox.root / "roles" / "CODER.md"
        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nLOCAL EDIT\n", encoding="utf-8")
        tarball = _tarball(sandbox.home, "20261201-000000", sandbox.root.name)

        result = sandbox.run_upgrade_phase2("--force", "--backup", str(tarball))

        assert result.returncode == 0, diagnostic(result)
        lists = _overwritten_lists(sandbox)
        assert len(lists) == 1, diagnostic(result)
        assert lists[0].read_text(encoding="utf-8") == "roles/CODER.md\n"
        assert _summary(result.stdout, "Overwritten") == (
            f"Overwritten:       1 file(s) whose installed copy differed (list: {lists[0]}; old copies: {tarball})"
        ), diagnostic(result)

        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nANOTHER EDIT\n", encoding="utf-8")
        result = sandbox.run_upgrade_phase2("--force")

        assert result.returncode == 0, diagnostic(result)
        newest = _overwritten_lists(sandbox)[-1]
        assert newest != lists[0] and newest.read_text(encoding="utf-8") == "roles/CODER.md\n"
        assert _summary(result.stdout, "Overwritten").endswith(
            f"(list: {newest}; no pre-upgrade backup was made)"
        ), diagnostic(result)

    def test_force_over_an_identical_install_overwrites_none_and_writes_no_list(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)

        result = sandbox.run_upgrade_phase2("--force")

        assert result.returncode == 0, diagnostic(result)
        assert _summary(result.stdout, "Overwritten") == "Overwritten:       none", diagnostic(result)
        assert _overwritten_lists(sandbox) == [], diagnostic(result)


class TestPreUpgradeTarballPruning:
    _REMOVED = "Removed {removed} old pre-upgrade backup(s); kept the newest {kept} ([install] upgrade_backups_keep)."

    @staticmethod
    def _seed(sandbox: UpgradeSandbox) -> tuple[list[pathlib.Path], list[pathlib.Path]]:
        """Four tarballs of this root (December 2026) and, never pruned, an
        older-named tarball of another root and a hand-named file."""
        own = [_tarball(sandbox.home, f"2026120{day}-000000", sandbox.root.name) for day in range(1, 5)]
        foreign = _tarball(sandbox.home, "20200101-000000", "other_root")
        keep_me = sandbox.home / "pgai-kanban-backup-keep-me.tar.gz"
        keep_me.write_bytes(b"mine\n")
        return own, [foreign, keep_me]

    @staticmethod
    def _own(sandbox: UpgradeSandbox, own: list[pathlib.Path]) -> list[pathlib.Path]:
        return [p for p in own if p.exists()]

    @staticmethod
    def _set_keep(sandbox: UpgradeSandbox, value: str) -> pathlib.Path:
        cfg = sandbox.root / "kanban.cfg"
        cfg.write_text(
            cfg.read_text(encoding="utf-8") + f"\n[install]\nupgrade_backups_keep = {value}\n", encoding="utf-8"
        )
        return cfg

    def test_keeps_the_newest_three_then_the_configured_count_of_this_roots_tarballs(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        own, survivors = self._seed(sandbox)

        result = sandbox.run_upgrade_phase2()

        assert result.returncode == 0, diagnostic(result)
        assert self._own(sandbox, own) == own[1:], diagnostic(result)
        assert all(stat.S_IMODE(os.stat(p).st_mode) == 0o600 for p in own[1:])
        assert all(p.exists() for p in survivors), diagnostic(result)
        removed = [ln for ln in result.stdout.splitlines() if "old pre-upgrade backup" in ln]
        assert removed == [f"[upgrade] {self._REMOVED.format(removed=1, kept=3)}"], diagnostic(result)

        self._set_keep(sandbox, "1")
        result = sandbox.run_upgrade_phase2()

        assert result.returncode == 0, diagnostic(result)
        assert self._own(sandbox, own) == own[-1:], diagnostic(result)
        assert all(p.exists() for p in survivors), diagnostic(result)
        assert self._REMOVED.format(removed=2, kept=1) in result.stdout, diagnostic(result)

    def test_invalid_count_is_refused_deletes_nothing_and_the_upgrade_finishes(self, tmp_path: pathlib.Path) -> None:
        for value in ("0", "abc"):
            sandbox = _deposited_sandbox(tmp_path / f"keep-{value}")
            own, survivors = self._seed(sandbox)
            cfg = self._set_keep(sandbox, value)

            result = sandbox.run_upgrade_phase2()

            assert result.returncode == 0, diagnostic(result)
            assert sandbox.version_file.read_text(encoding="utf-8").strip() == _tree_version(), diagnostic(result)
            assert re.search(
                r"^error:\s+upgrade\.invalid_upgrade_backups_keep\s*$", result.stderr, re.MULTILINE
            ), diagnostic(result)
            assert f"upgrade_backups_keep='{value}'" in result.stderr, diagnostic(result)
            assert self._own(sandbox, own) == own and all(p.exists() for p in survivors), diagnostic(result)

            remedy = re.search(r"^remedy:\s+(.+)$", result.stderr, re.MULTILINE)
            assert remedy, diagnostic(result)
            fix = subprocess.run(["bash", "-c", remedy.group(1)], capture_output=True, text=True, timeout=30)
            assert fix.returncode == 0, fix.stderr
            assert "upgrade_backups_keep = 3" in cfg.read_text(encoding="utf-8")

    def test_an_upgrade_stopped_before_the_stamp_removes_no_tarball(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        own, survivors = self._seed(sandbox)
        role_file = sandbox.root / "roles" / "CODER.md"
        role_file.write_text(role_file.read_text(encoding="utf-8") + "\nlocal edit\n", encoding="utf-8")

        result = sandbox.run_upgrade_phase2()

        assert result.returncode != 0 and "upgrade.partial-deposit" in result.stderr, diagnostic(result)
        assert self._own(sandbox, own) == own and all(p.exists() for p in survivors), diagnostic(result)


class TestFullDepositStampsAndMigrates:
    def test_identical_tree_without_force_stamps_version_and_runs_migrations(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)

        result = sandbox.run_upgrade_phase2()

        assert result.returncode == 0, (
            "a root whose managed items are all identical in place is fully "
            "deposited and must not be refused\n" + diagnostic(result)
        )
        assert "upgrade.partial-deposit" not in result.stdout + result.stderr, diagnostic(result)
        assert sandbox.version_file.read_text(encoding="utf-8").strip() == _tree_version(), diagnostic(result)
        _assert_every_migration_ran(sandbox, result)

    def test_success_summary_names_container_build_all(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)

        result = sandbox.run_upgrade_phase2()

        assert result.returncode == 0, diagnostic(result)
        lines = result.stdout.splitlines()
        rebuild = [i for i, ln in enumerate(lines) if "container-build.sh" in ln]
        assert [lines[i].strip() for i in rebuild] == [
            f"Container images:  rebuild with '{sandbox.root}/scripts/container-build.sh' "
            f"--all --latest FLAVOR --dev-tree '{REPO_ROOT}'"
        ], diagnostic(result)
        # The checkout the line names outlives the upgrade, and the line after it says what FLAVOR is.
        assert REPO_ROOT.is_dir(), diagnostic(result)
        hint = lines[rebuild[0] + 1].strip()
        assert hint.startswith("(FLAVOR:") and "--list" in hint, diagnostic(result)

    def test_migrations_come_from_the_source_tree_runner(self, tmp_path: pathlib.Path) -> None:
        sandbox = _deposited_sandbox(tmp_path)
        marker = sandbox.root / "installed-runner-migration-ran"
        # A migration only the installed copy of scripts/migrations/ carries.
        # The installed runner would select it; the source tree's must not.
        installed_only = sandbox.root / "scripts" / "migrations" / "migrate_v2.22.5_to_v2.22.6.sh"
        installed_only.write_text(
            "#!/usr/bin/env bash\n" f"touch '{marker}'\n",
            encoding="utf-8",
        )
        installed_only.chmod(0o755)

        result = sandbox.run_upgrade_phase2()

        assert result.returncode == 0, diagnostic(result)
        assert not marker.exists(), (
            "a migration present only under the installed root ran: the "
            "upgrade used the installed runner, not the source tree's\n" + diagnostic(result)
        )
        _assert_every_migration_ran(sandbox, result)


class TestStagedSkillDeposit:
    """The skill staging directory of a root installed by this tree's install.sh."""

    _SHIPPED = "skills/claude/pgai-agent-kanban/SKILL.md"
    _OPERATOR_SKILL = "skills/claude/my-skill"

    @staticmethod
    def _tree(directory: pathlib.Path) -> dict[str, bytes]:
        return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}

    def test_edited_shipped_skill_left_and_named_without_force_overwritten_with_force(
        self, tmp_path: pathlib.Path
    ) -> None:
        sandbox = UpgradeSandbox(tmp_path)
        installed = sandbox.run(
            [
                "bash",
                REPO_ROOT / "install.sh",
                "--force",
                "--no-system-cron",
                "--wake-tier",
                "none",
                "--stamp-version",
                "v0.0.0-sandbox-test",
            ]
        )
        assert installed.returncode == 0, "fixture install failed\n" + diagnostic(installed)
        staged = sandbox.root / self._SHIPPED
        assert staged.read_bytes() == (REPO_ROOT / self._SHIPPED).read_bytes(), diagnostic(installed)

        staged.write_text(staged.read_text(encoding="utf-8") + "\nlocal edit\n", encoding="utf-8")
        edited = staged.read_bytes()
        operator_skill = sandbox.root / self._OPERATOR_SKILL
        (operator_skill / "scripts").mkdir(parents=True)
        (operator_skill / "SKILL.md").write_text(
            "---\nname: my-skill\ndescription: An operator's own skill.\n---\nBody.\n", encoding="utf-8"
        )
        (operator_skill / "scripts" / "run.sh").write_text("echo mine\n", encoding="utf-8")
        operator_before = self._tree(operator_skill)

        refused = sandbox.run_upgrade_phase2("--stamp-version", "v0.0.1-sandbox-test")
        output = refused.stdout + refused.stderr

        assert refused.returncode != 0, diagnostic(refused)
        assert staged.read_bytes() == edited, "the edited staged skill was overwritten without --force"
        assert "upgrade.partial-deposit" in output, diagnostic(refused)
        assert "skills/claude/pgai-agent-kanban" in output, "the refusal must name the edited skill\n" + diagnostic(
            refused
        )
        assert "--force" in output, "the refusal must name the --force re-run\n" + diagnostic(refused)
        assert "Operator-owned skill (left alone): skills/claude/my-skill" in output, diagnostic(refused)
        assert self._tree(operator_skill) == operator_before, diagnostic(refused)

        result = sandbox.run_upgrade_phase2("--stamp-version", "v0.0.1-sandbox-test", "--force")
        output = result.stdout + result.stderr

        assert result.returncode == 0, diagnostic(result)
        assert (
            staged.read_bytes() == (REPO_ROOT / self._SHIPPED).read_bytes()
        ), "--force must overwrite the edited staged skill\n" + diagnostic(result)
        assert self._tree(operator_skill) == operator_before, diagnostic(result)
        summary = [ln for ln in output.splitlines() if ln.strip().startswith("Operator skills:")]
        assert len(summary) == 1 and "claude/my-skill" in summary[0], diagnostic(result)
        retired = sandbox.root / "retired"
        assert not retired.exists() or not list(retired.rglob("my-skill")), diagnostic(result)
