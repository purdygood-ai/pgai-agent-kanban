"""
test_python_version_guard.py
============================
``scripts/lib/python_version_guard.sh`` and the cron entry points that run
it -- ``overwatch-sweep.sh``, ``cleanup/cleanup.sh`` and
``cleanup/cleanup_logs.sh`` -- plus ``install-crontab.sh``, which writes the
crontab PATH line those entry points get their interpreter from:

  1. Each entry point, run where the python3 on PATH is older than 3.12,
     prints the guard's FATAL line (then its dual-channel refusal) and
     exits non-zero having run that python3 for nothing but ``--version``.
  2. install-crontab.sh puts the folder of the 3.12+ python3 on its own PATH
     at the front of the crontab PATH line, ahead of a claude folder that
     holds an older python3; with no 3.12+ python3 it warns and the line
     carries no interpreter folder and no empty entry.
  3. With PGAI_AGENT_KANBAN_ROOT_PATH preset, as cron runs them, and the
     environment the installed crontab gives -- its PATH line and nothing
     else -- each entry point runs the 3.12 interpreter, never the older one.
  4. With the root preset to a fixture whose shell-env, claude-env and
     secrets would each write a marker (shell-env also puts a 3.12 python3
     first on PATH and exports another root), each entry point sources the
     root's shell-env and claude-env, never secrets, runs the python3
     shell-env put first rather than the one on the inherited PATH, and
     keeps the root it was given.
  5. The refusal is dual-channel -- error key, message, and a remedy naming
     install-crontab.sh with the crontab's tier -- and however often it
     fires the operator inbox holds one entry, written by the python3.N
     found on PATH, not the old python3.
  6. upgrade.sh without --wake-tier judges the python3 the cron jobs run --
     the crontab PATH line with the root's shell-env sourced over it. When
     shell-env puts a 3.12 python3 first it passes saying so and leaves the
     crontab byte-identical, whether the line is inside the managed block or
     not. When the jobs would run a 3.9 python3: a managed-block PATH line
     gets the folder of the upgrade's own 3.12 python3 put first, every
     other line kept, and the three entry points then pass under the
     crontab's environment; a line outside the block stops the upgrade
     non-zero before its summary, naming that python3 and printing the
     install-crontab.sh command for the detected tier; with no PATH line at
     all the upgrade only warns.
  7. pp_run_ops, sourced or executed, and create-project.sh through it,
     refuse a python3 older than 3.12 with one error key and a message
     naming that python3's path and version, having run it for nothing but
     ``--version``; with a 3.12 python3 the module runs as before, the
     version read once per shell, and not at all when that python3 is its
     folder's python3.12. With the root exported, an operator verb
     (why.sh) runs on the 3.12 python3 the root's shell-env puts first,
     never the 3.9 one first on the inherited PATH.

Every root is a throwaway under pytest's tmp_path (tests/fixtures/
upgrade_sandbox.py, whose fake crontab stands in for the operator's); the
python3 stubs log each call, the 3.12 one then runs the suite's own
interpreter so the entry points do their real work against the fixture.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys

import pytest

from tests.fixtures.upgrade_sandbox import INSTALL_CRONTAB_SCRIPT, TEAM_DIR, UpgradeSandbox, diagnostic

_SCRIPTS = TEAM_DIR / "scripts"
_FATAL_OLD = "FATAL: pgai-agent-kanban requires Python 3.12+. Found: 3.9.18."

# The cron entry points, each with the arguments that keep its run read-only
# against the fixture (the sweep: one check only).
_ENTRY_POINTS = {
    "overwatch-sweep": [_SCRIPTS / "overwatch-sweep.sh", "--only", "block-triage"],
    "cleanup": [_SCRIPTS / "cleanup" / "cleanup.sh", "--dry-run"],
    "cleanup_logs": [_SCRIPTS / "cleanup" / "cleanup_logs.sh", "--dry-run"],
}


def _python_stub(
    folder: pathlib.Path, version: str, log: pathlib.Path, *, real: bool, name: str = "python3"
) -> pathlib.Path:
    """A python3 (or *name*) in *folder* that logs every call to *log* and reports
    *version*; with *real*, any other call runs the suite's own interpreter, else fails."""
    folder.mkdir(parents=True, exist_ok=True)
    tail = f'exec "{sys.executable}" "$@"\n' if real else "exit 1\n"
    stub = folder / name
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        f'[[ "${{1:-}}" == "--version" ]] && {{ echo "Python {version}"; exit 0; }}\n' + tail,
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _claude_stub(folder: pathlib.Path) -> None:
    claude = folder / "claude"
    claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    claude.chmod(0o755)


def _calls(log: pathlib.Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _sandbox(tmp_path: pathlib.Path) -> UpgradeSandbox:
    """An UpgradeSandbox whose root also carries what the three entry points read."""
    sandbox = UpgradeSandbox(tmp_path)
    root, name = sandbox.root, sandbox.project_name
    for sub in ("logs/agents", "locks", f"projects/{name}/tasks", f"projects/{name}/bugs"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    (root / f"projects/{name}/overwatch/backups").mkdir(parents=True)
    (root / f"projects/{name}/overwatch/actions.log").write_text("", encoding="utf-8")
    (root / f"projects/{name}/release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n"
        "## RC Opened By Task\nnone\n\n## Last Released\nnone\n",
        encoding="utf-8",
    )
    return sandbox


def _cron_env(sandbox: UpgradeSandbox, path: str) -> dict[str, str]:
    """What a cron job gets: the crontab's PATH line and its exported root."""
    return {"PATH": path, "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox.root), "KANBAN_ROOT": str(sandbox.root)}


def _crontab_path_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.startswith("PATH=")]
    assert len(lines) == 1, f"expected one PATH line\n{text}"
    return lines[0].removeprefix("PATH=")


# ---------------------------------------------------------------------------
# 1. An interpreter older than 3.12 is refused by every entry point
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
def test_an_older_python_is_refused_with_the_one_fatal_line(tmp_path: pathlib.Path, entry: str) -> None:
    sandbox = _sandbox(tmp_path)
    old_log = tmp_path / "python39.log"
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", old_log, real=False).parent

    result = sandbox.run(_ENTRY_POINTS[entry], extra_env=_cron_env(sandbox, f"{old_bin}:/usr/bin:/bin"), timeout=120)

    assert result.returncode != 0, diagnostic(result)
    fatal = [line for line in result.stderr.splitlines() if line.startswith("FATAL:")]
    assert fatal == [_FATAL_OLD], diagnostic(result)
    assert set(_calls(old_log)) == {"--version"}, f"the old python3 ran more than its version check: {_calls(old_log)}"


def test_python_dir_prints_the_folder_only_for_a_new_enough_python3(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    new_bin = _python_stub(tmp_path / "new-bin", "3.12.4", tmp_path / "new.log", real=False).parent
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", tmp_path / "old.log", real=False).parent
    script = f'source "{_SCRIPTS}/lib/python_version_guard.sh"; pgai_python_dir'

    new = sandbox.run(["bash", "-c", script], extra_env={"PATH": f"{new_bin}:/usr/bin:/bin"})
    old = sandbox.run(["bash", "-c", script], extra_env={"PATH": f"{old_bin}:/usr/bin:/bin"})

    assert new.returncode == 0 and new.stdout == f"{new_bin}\n", diagnostic(new)
    assert old.returncode == 1 and old.stdout == "", diagnostic(old)
    assert old.stderr.strip() == _FATAL_OLD, diagnostic(old)


# ---------------------------------------------------------------------------
# 2. install-crontab.sh writes the interpreter's folder onto the PATH line
# ---------------------------------------------------------------------------


def test_installer_leads_the_path_line_with_the_new_python_folder(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    new_bin = _python_stub(tmp_path / "py312-bin", "3.12.4", tmp_path / "new.log", real=True).parent
    old_bin = _python_stub(tmp_path / "claude-bin", "3.9.18", tmp_path / "old.log", real=False).parent
    _claude_stub(old_bin)

    result = sandbox.run(
        ["bash", INSTALL_CRONTAB_SCRIPT, "--wake-tier=small", "--yes"],
        extra_env={"PATH": f"{sandbox.shim_dir}:{new_bin}:{old_bin}:/usr/bin:/bin"},
    )

    assert result.returncode == 0, diagnostic(result)
    text = sandbox.crontab_bytes().decode("utf-8")
    assert _crontab_path_line(text) == f"{new_bin}:{old_bin}:/usr/local/bin:/usr/bin:/bin", text
    assert "__PYTHON_PATH__" not in text, text


def test_installer_without_a_new_python_warns_and_writes_no_empty_path_entry(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    old_bin = _python_stub(tmp_path / "claude-bin", "3.9.18", tmp_path / "old.log", real=False).parent
    _claude_stub(old_bin)

    result = sandbox.run(
        ["bash", INSTALL_CRONTAB_SCRIPT, "--dry-run", "--wake-tier=small", "--yes"],
        extra_env={"PATH": f"{sandbox.shim_dir}:{old_bin}:/usr/bin:/bin"},
    )

    assert result.returncode == 0, diagnostic(result)
    assert _crontab_path_line(result.stdout) == f"{old_bin}:/usr/local/bin:/usr/bin:/bin", diagnostic(result)
    assert "No Python 3.12+ python3 on this PATH" in result.stdout + result.stderr, diagnostic(result)


# ---------------------------------------------------------------------------
# 3. The reproduction: the installed crontab's environment runs Python 3.12
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
def test_entry_point_runs_the_installed_interpreter_under_the_crontab_environment(
    tmp_path: pathlib.Path, entry: str
) -> None:
    sandbox = _sandbox(tmp_path)
    new_log, old_log = tmp_path / "python312.log", tmp_path / "python39.log"
    new_bin = _python_stub(tmp_path / "py312-bin", "3.12.4", new_log, real=True).parent
    # The claude folder, which the PATH line also carries, holds a 3.9 python3.
    old_bin = _python_stub(tmp_path / "claude-bin", "3.9.18", old_log, real=False).parent
    _claude_stub(old_bin)
    install = sandbox.run(
        ["bash", INSTALL_CRONTAB_SCRIPT, "--wake-tier=small", "--yes"],
        extra_env={"PATH": f"{sandbox.shim_dir}:{new_bin}:{old_bin}:/usr/bin:/bin"},
    )
    assert install.returncode == 0, diagnostic(install)
    cron_path = _crontab_path_line(sandbox.crontab_bytes().decode("utf-8"))
    new_log.unlink(missing_ok=True)

    result = sandbox.run(_ENTRY_POINTS[entry], extra_env=_cron_env(sandbox, cron_path), timeout=180)

    assert result.returncode == 0, diagnostic(result)
    assert "FATAL:" not in result.stderr, diagnostic(result)
    assert "--version" in _calls(new_log), f"the 3.12 interpreter was not the one checked\n{diagnostic(result)}"
    assert _calls(old_log) == [], f"the 3.9 python3 on the claude folder ran: {_calls(old_log)}"


# ---------------------------------------------------------------------------
# 4. A preset root sources its shell-env and claude-env, and keeps its root
# ---------------------------------------------------------------------------


def _seed_operator_files(sandbox: UpgradeSandbox, tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """shell-env, claude-env and secrets that each write a marker; shell-env
    also prepends a folder whose python3 logs to the returned shadow log, and
    exports a root other than the sandbox's."""
    markers = tmp_path / "markers"
    markers.mkdir()
    shadow_log = tmp_path / "shadow.log"
    shadow_bin = _python_stub(tmp_path / "shadow-bin", "3.12.4", shadow_log, real=True).parent
    for name in ("shell-env", "claude-env", "secrets"):
        body = f'touch "{markers}/{name}"\n'
        if name == "shell-env":
            body += f'export PATH="{shadow_bin}:$PATH"\n'
            body += f'export PGAI_AGENT_KANBAN_ROOT_PATH="{tmp_path}/not-the-root"\n'
        (sandbox.root / name).write_text(body, encoding="utf-8")
    return markers, shadow_log


@pytest.mark.parametrize("entry", [*sorted(_ENTRY_POINTS), "install-crontab"])
def test_preset_root_sources_its_shell_env_and_runs_the_python3_it_names(tmp_path: pathlib.Path, entry: str) -> None:
    sandbox = _sandbox(tmp_path)
    markers, shadow_log = _seed_operator_files(sandbox, tmp_path)
    # The inherited PATH leads with a 3.9 python3: only shell-env names a 3.12 one.
    stub_log = tmp_path / "stub.log"
    stub_bin = _python_stub(tmp_path / "stub-bin", "3.9.18", stub_log, real=False).parent
    if entry == "install-crontab":
        argv = ["bash", INSTALL_CRONTAB_SCRIPT, "--dry-run", "--wake-tier=small", "--yes"]
        path = f"{sandbox.shim_dir}:{stub_bin}:/usr/bin:/bin"
    else:
        argv = _ENTRY_POINTS[entry]
        path = f"{stub_bin}:/usr/bin:/bin"

    result = sandbox.run(argv, extra_env=_cron_env(sandbox, path), timeout=180)

    assert result.returncode == 0, diagnostic(result)
    assert sorted(p.name for p in markers.iterdir()) == ["claude-env", "shell-env"], diagnostic(result)
    assert "--version" in _calls(shadow_log), f"the shell-env python3 was not the one checked\n{diagnostic(result)}"
    assert _calls(stub_log) == [], f"the inherited 3.9 python3 ran: {_calls(stub_log)}"
    assert "not-the-root" not in result.stdout + result.stderr, diagnostic(result)
    if entry == "install-crontab":
        assert _crontab_path_line(result.stdout).startswith(f"{tmp_path / 'shadow-bin'}:"), diagnostic(result)


# ---------------------------------------------------------------------------
# 5. The refusal is dual-channel and reaches the operator inbox once
# ---------------------------------------------------------------------------


def _inbox_entries(sandbox: UpgradeSandbox) -> int:
    inbox = sandbox.root / "projects" / sandbox.project_name / "operator-inbox.md"
    return inbox.read_text(encoding="utf-8").count("### INBOX-") if inbox.exists() else 0


def test_refusal_names_its_key_and_remedy_and_writes_one_inbox_entry(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    sandbox.write_crontab("# Tier: large\n")
    old_log, modern_log = tmp_path / "python39.log", tmp_path / "python312.log"
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", old_log, real=False).parent
    # The python3.12 beside the old python3 is what writes the inbox entry.
    _python_stub(old_bin, "3.12.4", modern_log, real=True, name="python3.12")
    argv = _ENTRY_POINTS["cleanup_logs"]
    env = _cron_env(sandbox, f"{old_bin}:/usr/bin:/bin")

    first = sandbox.run(argv, extra_env=env, timeout=120)
    second = sandbox.run(argv, extra_env=env, timeout=120)

    for result in (first, second):
        assert result.returncode != 0, diagnostic(result)
        assert "error:   python_version_guard.too_old" in result.stderr, diagnostic(result)
        remedy = [line for line in result.stderr.splitlines() if line.startswith("remedy:")]
        assert remedy == [f"remedy:  {sandbox.root.resolve()}/scripts/install-crontab.sh --wake-tier large --yes"], diagnostic(
            result
        )
    assert _inbox_entries(sandbox) == 1, diagnostic(second)
    assert set(_calls(old_log)) == {"--version"}, f"the old python3 ran more than its version check: {_calls(old_log)}"
    assert any(call.startswith("-P -m ") for call in _calls(modern_log)), _calls(modern_log)


# ---------------------------------------------------------------------------
# 6. A plain upgrade judges the cron jobs' python3: leaves, repairs or stops
# ---------------------------------------------------------------------------

_FOREIGN_CRON = "MAILTO=ops@example.com\n15 3 * * * /usr/local/bin/nightly-backup.sh\n"


def _older_release_crontab(root: pathlib.Path, old_bin: pathlib.Path) -> str:
    """The crontab an older release installed: the managed block's PATH line
    leads with a folder whose python3 is 3.9."""
    return (
        _FOREIGN_CRON + "\n"
        f"# BEGIN pgai-agent-kanban managed block: {root}\n"
        "# Tier: small\n"
        f"PGAI_AGENT_KANBAN_ROOT_PATH={root}\n"
        f"PATH={old_bin}:/usr/local/bin:/usr/bin:/bin\n"
        f"*/5 * * * * {root}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {root}/logs/cron-pm.log 2>&1\n"
        f"7 * * * * {root}/scripts/overwatch-sweep.sh >> {root}/logs/overwatch-sweep.log 2>&1\n"
        f"0 4 * * * {root}/scripts/cleanup.sh >> {root}/logs/cleanup.log 2>&1\n"
        f"# END pgai-agent-kanban managed block: {root}\n"
    )


def _upgrade_env(sandbox: UpgradeSandbox, upgrade_bin: pathlib.Path) -> dict[str, str]:
    return {"PATH": f"{sandbox.shim_dir}:{upgrade_bin}:/usr/bin:/bin"}


def _plain_upgrade(sandbox: UpgradeSandbox, upgrade_bin: pathlib.Path):
    """upgrade.sh's phase-2 body onto the sandbox root with no --wake-tier."""
    return sandbox.run(
        [
            "bash",
            _SCRIPTS / "upgrade.sh",
            "--phase2",
            "--phase2-protocol",
            "1",
            "--kanban-root",
            sandbox.root,
            "--no-backup",
        ],
        extra_env=_upgrade_env(sandbox, upgrade_bin),
    )


def _operator_crontab(root: pathlib.Path, old_bin: pathlib.Path) -> str:
    """An unmarked crontab: the PATH line in force is the operator's own."""
    return (
        f"PATH={old_bin}:/usr/bin:/bin\n"
        + _FOREIGN_CRON
        + "# Tier: medium\n"
        f"*/5 * * * * {root}/scripts/wake-batch.sh --agent=pm --sleep=0 >> {root}/logs/cron-pm.log 2>&1\n"
        f"0 4 * * * {root}/scripts/cleanup.sh >> {root}/logs/cleanup.log 2>&1\n"
    )


# A shell-env that sets something but leaves the python3 PATH reaches first.
_NEUTRAL_SHELL_ENV = "export PGAI_SHELL_ENV_LOADED=1\n"


def test_plain_upgrade_repairs_the_block_path_line_so_cron_jobs_find_python_312(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    root = sandbox.root.resolve()
    old_log, upgrade_log = tmp_path / "python39.log", tmp_path / "upgrade.log"
    old_bin = _python_stub(tmp_path / "claude-bin", "3.9.18", old_log, real=False).parent
    upgrade_bin = _python_stub(tmp_path / "upgrade-bin", "3.12.4", upgrade_log, real=True).parent
    (sandbox.root / "shell-env").write_text(_NEUTRAL_SHELL_ENV, encoding="utf-8")
    before = _older_release_crontab(root, old_bin)
    sandbox.write_crontab(before)

    upgrade = _plain_upgrade(sandbox, upgrade_bin)

    assert upgrade.returncode == 0, diagnostic(upgrade)
    assert "Upgrade complete!" in upgrade.stdout, diagnostic(upgrade)
    assert f"reaches python3 3.9.18 ({old_bin}/python3)" in upgrade.stdout + upgrade.stderr, diagnostic(upgrade)
    after = sandbox.crontab_bytes().decode("utf-8")
    old_path = f"PATH={old_bin}:/usr/local/bin:/usr/bin:/bin"
    assert after == before.replace(old_path, f"PATH={upgrade_bin}:{old_bin}:/usr/local/bin:/usr/bin:/bin"), after
    assert after.startswith(_FOREIGN_CRON), after

    cron_path = _crontab_path_line(after)
    old_log.unlink(missing_ok=True)  # the upgrade's own check ran it for its version
    for entry in sorted(_ENTRY_POINTS):
        upgrade_log.unlink(missing_ok=True)
        result = sandbox.run(_ENTRY_POINTS[entry], extra_env=_cron_env(sandbox, cron_path), timeout=180)
        assert result.returncode == 0, f"{entry}\n{diagnostic(result)}"
        assert "FATAL:" not in result.stderr, f"{entry}\n{diagnostic(result)}"
        assert "--version" in _calls(upgrade_log), f"{entry} did not check the repaired python3\n{diagnostic(result)}"
    assert _calls(old_log) == [], f"the 3.9 python3 ran: {_calls(old_log)}"


@pytest.mark.parametrize("in_block", [True, False], ids=["managed-block", "operator-line"])
def test_plain_upgrade_leaves_the_crontab_alone_when_shell_env_supplies_python_312(
    tmp_path: pathlib.Path, in_block: bool
) -> None:
    sandbox = _sandbox(tmp_path)
    root = sandbox.root.resolve()
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", tmp_path / "python39.log", real=False).parent
    env_bin = _python_stub(tmp_path / "shell-env-bin", "3.12.4", tmp_path / "shell-env.log", real=True).parent
    upgrade_bin = _python_stub(tmp_path / "upgrade-bin", "3.12.4", tmp_path / "upgrade.log", real=True).parent
    (sandbox.root / "shell-env").write_text(f'export PATH="{env_bin}:$PATH"\n', encoding="utf-8")
    sandbox.write_crontab(_older_release_crontab(root, old_bin) if in_block else _operator_crontab(root, old_bin))
    before = sandbox.crontab_bytes()

    upgrade = _plain_upgrade(sandbox, upgrade_bin)

    assert upgrade.returncode == 0, diagnostic(upgrade)
    assert "Upgrade complete!" in upgrade.stdout, diagnostic(upgrade)
    assert "upgrade.cron-python-too-old" not in upgrade.stderr, diagnostic(upgrade)
    assert (
        f"the kanban cron jobs' python3 is 3.12.4 ({env_bin}/python3), supplied by {root}/shell-env" in upgrade.stdout
    ), diagnostic(upgrade)
    assert sandbox.crontab_bytes() == before, "the crontab must be left byte-identical\n" + diagnostic(upgrade)


def test_plain_upgrade_stops_with_the_install_crontab_command_when_it_cannot_repair(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    root = sandbox.root.resolve()
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", tmp_path / "python39.log", real=False).parent
    upgrade_bin = _python_stub(tmp_path / "upgrade-bin", "3.12.4", tmp_path / "upgrade.log", real=True).parent
    sandbox.write_crontab(_operator_crontab(root, old_bin))
    before = sandbox.crontab_bytes()

    upgrade = _plain_upgrade(sandbox, upgrade_bin)

    assert upgrade.returncode != 0, diagnostic(upgrade)
    assert "error:   upgrade.cron-python-too-old" in upgrade.stderr, diagnostic(upgrade)
    assert f"would run python3 3.9.18 ({old_bin}/python3)" in upgrade.stderr, diagnostic(upgrade)
    assert f"{root}/scripts/install-crontab.sh --wake-tier medium --yes" in upgrade.stderr, diagnostic(upgrade)
    assert "Upgrade complete!" not in upgrade.stdout, diagnostic(upgrade)
    assert sandbox.crontab_bytes() == before, "the operator's PATH line must not be rewritten\n" + diagnostic(upgrade)


def test_plain_upgrade_stops_without_rewriting_when_shell_env_puts_an_old_python3_first(
    tmp_path: pathlib.Path,
) -> None:
    sandbox = _sandbox(tmp_path)
    root = sandbox.root.resolve()
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", tmp_path / "python39.log", real=False).parent
    upgrade_bin = _python_stub(tmp_path / "upgrade-bin", "3.12.4", tmp_path / "upgrade.log", real=True).parent
    line_bin = _python_stub(tmp_path / "line-bin", "3.12.4", tmp_path / "line.log", real=True).parent
    # The upgrade itself sources shell-env, so only a shell-env that acts on
    # the cron PATH alone gets this far: off the upgrade's PATH it puts 3.9 first.
    (sandbox.root / "shell-env").write_text(
        f'case ":$PATH:" in *":{upgrade_bin}:"*) ;; *) export PATH="{old_bin}:$PATH" ;; esac\n', encoding="utf-8"
    )
    sandbox.write_crontab(_older_release_crontab(root, line_bin))
    before = sandbox.crontab_bytes()

    upgrade = _plain_upgrade(sandbox, upgrade_bin)

    assert upgrade.returncode != 0, diagnostic(upgrade)
    assert "error:   upgrade.cron-python-too-old" in upgrade.stderr, diagnostic(upgrade)
    assert f"{root}/shell-env puts python3 3.9.18 ({old_bin}/python3) first" in upgrade.stderr, diagnostic(upgrade)
    assert f"remedy:  grep -n PATH {root}/shell-env" in upgrade.stderr, diagnostic(upgrade)
    assert sandbox.crontab_bytes() == before, "no crontab change can help, so none is made\n" + diagnostic(upgrade)


def test_plain_upgrade_only_warns_over_a_crontab_with_no_path_line(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    root = sandbox.root.resolve()
    upgrade_bin = _python_stub(tmp_path / "upgrade-bin", "3.12.4", tmp_path / "upgrade.log", real=True).parent
    (sandbox.root / "shell-env").write_text(_NEUTRAL_SHELL_ENV, encoding="utf-8")
    sandbox.write_crontab(
        _FOREIGN_CRON + f"0 4 * * * {root}/scripts/cleanup.sh >> {root}/logs/cleanup.log 2>&1\n"
    )
    before = sandbox.crontab_bytes()
    # The jobs get cron's default PATH, so the host's own python3 there decides.
    default = subprocess.run(
        ["bash", "-c", "type -P python3 && python3 --version"],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    default_bin, _, default_version = default.stdout.partition("\n")
    old_default = not re.search(r"Python 3\.(1[2-9]|[2-9][0-9])\b", default_version)

    upgrade = _plain_upgrade(sandbox, upgrade_bin)

    assert upgrade.returncode == 0, diagnostic(upgrade)
    assert "Upgrade complete!" in upgrade.stdout, diagnostic(upgrade)
    assert "upgrade.cron-python-too-old" not in upgrade.stderr, diagnostic(upgrade)
    if old_default and default_bin:
        output = upgrade.stdout + upgrade.stderr
        assert "the crontab sets no PATH= line for the kanban jobs" in output, diagnostic(upgrade)
        assert f"({default_bin})" in output, diagnostic(upgrade)
    assert sandbox.crontab_bytes() == before, "a crontab with no PATH line is only warned about\n" + diagnostic(upgrade)


# ---------------------------------------------------------------------------
# 7. pp_run_ops refuses an older python3 before running any module
# ---------------------------------------------------------------------------

_PP_RUN_OPS = _SCRIPTS / "lib" / "pp_run_ops.sh"


def _assert_operator_refusal(result, stub: pathlib.Path, module: str, log: pathlib.Path) -> None:
    assert result.returncode == 1, diagnostic(result)
    errors = [line for line in result.stderr.splitlines() if line.startswith("error:")]
    assert errors == ["error:   python_version_guard.too_old"], diagnostic(result)
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert f"{stub}, is 3.9.18" in message and module in message, diagnostic(result)
    assert any(line.startswith("remedy:  ") and " -m venv " in line for line in result.stderr.splitlines())
    assert "Traceback" not in result.stderr, diagnostic(result)
    assert _calls(log) == ["--version"], f"the old python3 ran more than its version check: {_calls(log)}"


@pytest.mark.parametrize("style", ["sourced", "executed"])
def test_pp_run_ops_refuses_an_older_python3_naming_its_path_and_version(tmp_path: pathlib.Path, style: str) -> None:
    sandbox = _sandbox(tmp_path)
    log = tmp_path / "python39.log"
    stub = _python_stub(tmp_path / "old-bin", "3.9.18", log, real=False)
    if style == "sourced":
        argv = ["bash", "-c", f'source "{_PP_RUN_OPS}"; pp_run_ops pgai_agent_kanban.ops list_projects']
    else:
        argv = ["bash", str(_PP_RUN_OPS), "pgai_agent_kanban.ops", "list_projects"]

    result = sandbox.run(argv, extra_env={"PATH": f"{stub.parent}:/usr/bin:/bin"})

    _assert_operator_refusal(result, stub, "pgai_agent_kanban.ops", log)


def test_create_project_refuses_an_older_python3_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    log = tmp_path / "python39.log"
    stub = _python_stub(tmp_path / "old-bin", "3.9.18", log, real=False)

    result = sandbox.run(
        [_SCRIPTS / "create-project.sh", "--project", "demo-a"],
        extra_env=_cron_env(sandbox, f"{stub.parent}:/usr/bin:/bin"),
        timeout=120,
    )

    _assert_operator_refusal(result, stub, "pgai_agent_kanban.ops", log)
    assert not (sandbox.root / "projects" / "demo-a").exists()


def test_operator_verb_with_the_root_exported_runs_on_the_python3_shell_env_names(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    old_log, new_log = tmp_path / "python39.log", tmp_path / "python312.log"
    old_bin = _python_stub(tmp_path / "old-bin", "3.9.18", old_log, real=False).parent
    new_bin = _python_stub(tmp_path / "py312-bin", "3.12.4", new_log, real=True).parent
    (sandbox.root / "shell-env").write_text(f'export PATH="{new_bin}:$PATH"\n', encoding="utf-8")

    result = sandbox.run(
        [_SCRIPTS / "why.sh", "--project", sandbox.project_name],
        extra_env=_cron_env(sandbox, f"{old_bin}:/usr/bin:/bin"),
        timeout=120,
    )

    # Exit 2 is why.sh's IDLE verdict: the fixture project has no task.
    assert result.returncode == 2 and "IDLE" in result.stdout, diagnostic(result)
    assert "python_version_guard.too_old" not in result.stderr, diagnostic(result)
    assert _calls(old_log) == [], f"the inherited 3.9 python3 ran: {_calls(old_log)}"
    assert any(call.startswith("-P -m ") for call in _calls(new_log)), _calls(new_log)


def test_pp_run_ops_runs_the_module_on_a_new_python3_reading_its_version_once(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    log = tmp_path / "python312.log"
    stub = _python_stub(tmp_path / "new-bin", "3.12.4", log, real=True)
    script = f"""source "{_PP_RUN_OPS}"
pp_run_ops json.tool <<< '{{"a": 1}}'
pp_run_ops json.tool <<< '{{"b": 2}}'
"""

    result = sandbox.run(["bash", "-c", script], extra_env={"PATH": f"{stub.parent}:/usr/bin:/bin"})

    assert result.returncode == 0, diagnostic(result)
    assert '"a": 1' in result.stdout and '"b": 2' in result.stdout, diagnostic(result)
    assert _calls(log) == ["--version", "-P -m json.tool", "-P -m json.tool"], _calls(log)


def test_pp_run_ops_starts_no_version_probe_for_its_folders_python3_12(tmp_path: pathlib.Path) -> None:
    sandbox = _sandbox(tmp_path)
    log = tmp_path / "python312.log"
    stub = _python_stub(tmp_path / "venv-bin", "3.12.4", log, real=True)
    (stub.parent / "python3.12").symlink_to("python3")
    script = f"""source "{_PP_RUN_OPS}"
out="$(pp_run_ops json.tool <<< '{{"a": 1}}')" && printf '%s\\n' "$out"
"""

    result = sandbox.run(["bash", "-c", script], extra_env={"PATH": f"{stub.parent}:/usr/bin:/bin"})

    assert result.returncode == 0 and '"a": 1' in result.stdout, diagnostic(result)
    assert _calls(log) == ["-P -m json.tool"], _calls(log)
