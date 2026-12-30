"""
upgrade_sandbox.py
==================
Test helper: a throwaway kanban root, a fake crontab on PATH, and a
process-group-owned runner for the scripts that write scheduler state --
team/scripts/upgrade.sh (its phase-2 body), install-crontab.sh and
install-pseudocron.sh.

Every path this helper writes is under the *parent* directory the caller
passes (pytest's ``tmp_path``). The environment it builds is constructed from
an explicit set (``build_scrubbed_env``): HOME is a directory inside the
sandbox, the kanban root and temp dir point into the sandbox, and
CLAUDE_CONFIG_DIR, PGAI_PROJECT_NAME, PGAI_PROJECT_ROOT and PGAI_TASKS_DIR are
never set. The per-user crontab is a file inside the sandbox, read and
written through a shim that is first on PATH and is also named by
PGAI_CRONTAB_CMD, so neither the real crontab binary nor the operator's
crontab is ever reached.

The child runs in its own session (``start_new_session=True``), so it has no
controlling terminal: opening /dev/tty fails exactly as it does under cron or
an agent wake, which is the "no TTY" case upgrade.sh's deposit prompt
handles. On timeout the whole process group is killed and the timeout is
re-raised.

HOW TO USE
----------
::

    from tests.fixtures.upgrade_sandbox import UpgradeSandbox, diagnostic

    sandbox = UpgradeSandbox(tmp_path)
    sandbox.write_crontab("15 3 * * * /usr/local/bin/nightly-backup.sh\\n")
    result = sandbox.run_upgrade_phase2()
    assert result.returncode == 0, diagnostic(result)

A test that builds its own minimal dev tree and copies
``scripts/lib/subagent_deploy.sh`` into it calls
``seed_provider_home_rule(<dev_tree>/team)`` as well, so the tree's
``provider_home_dir`` and ``deploy_tree_current`` can run the provider-home
rule and the deployed-copy comparator they ask of the package.

A test that lays down its own minimal kanban root or dev tree fills its
``scripts/lib/`` with ``copy_scripts_lib(<dir>)``, which copies the whole
library directory the way a real install deposits it, rather than naming
the libraries the scripts under test happen to source today.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import signal
import subprocess
from collections.abc import Iterable

from tests.fixtures.binary_guard import scratch_tmux_env
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent  # team/
REPO_ROOT = TEAM_DIR.parent

# What scripts/lib/subagent_deploy.sh runs from its own tree: the
# pp_run_ops.sh beside it, the module holding the provider-home rule
# (provider_home_dir) and the deployed-copy comparator (deploy_tree_current,
# which upgrade.sh's deposit and deploy_drift call); paths relative to team/.
PROVIDER_HOME_RULE_FILES = (
    "scripts/lib/pp_run_ops.sh",
    "pgai_agent_kanban/__init__.py",
    "pgai_agent_kanban/lib/__init__.py",
    "pgai_agent_kanban/lib/provider_home.py",
    "pgai_agent_kanban/lib/tree_compare.py",
)


def seed_provider_home_rule(team_dir: pathlib.Path) -> None:
    """Copy ``PROVIDER_HOME_RULE_FILES`` from this tree into the synthetic
    ``team/`` directory *team_dir*, so a copied subagent_deploy.sh there
    resolves provider agent and skill directories, and compares deployed
    trees, as the real tree does."""
    for rel in PROVIDER_HOME_RULE_FILES:
        dest = team_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(TEAM_DIR / rel, dest)


SCRIPTS_LIB_DIR = TEAM_DIR / "scripts" / "lib"
_SCRIPTS_LIB_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def copy_scripts_lib(dest: pathlib.Path) -> None:
    """Copy this tree's whole ``scripts/lib/`` into *dest*, as install.sh and
    upgrade.sh deposit it.

    A synthetic kanban root (``<root>/scripts/lib``) or dev tree
    (``<tree>/team/scripts/lib``) built this way carries every library the
    copied scripts source, so a library newly sourced by one of them needs
    no fixture edit. *dest* may already exist; files a caller placed there
    first are overwritten only where this tree ships the same name.
    """
    if not SCRIPTS_LIB_DIR.is_dir():
        raise FileNotFoundError(
            f"fixture setup: the library directory to copy is missing: {SCRIPTS_LIB_DIR} "
            f"(run the tests from a full checkout whose team/scripts/lib/ is present)"
        )
    shutil.copytree(SCRIPTS_LIB_DIR, dest, ignore=_SCRIPTS_LIB_COPY_IGNORE, dirs_exist_ok=True)


UPGRADE_SCRIPT = TEAM_DIR / "scripts" / "upgrade.sh"
INSTALL_CRONTAB_SCRIPT = TEAM_DIR / "scripts" / "install-crontab.sh"
INSTALL_PSEUDOCRON_SCRIPT = TEAM_DIR / "scripts" / "install-pseudocron.sh"
PSEUDOCRON_TEMPLATES_DIR = TEAM_DIR / "templates" / "install"

# The shim keeps the whole per-user crontab in one file under the sandbox.
# It implements only the forms the scripts under test use: -l, -r, "-"
# (stdin) and a file argument.
_CRONTAB_SHIM = """\
#!/usr/bin/env bash
# Fake crontab for tests: the crontab is the file named by FAKE_CRONTAB_FILE.
CRONFILE="${FAKE_CRONTAB_FILE:?FAKE_CRONTAB_FILE must be set}"
case "${1:-}" in
  -l)
    if [[ ! -f "$CRONFILE" ]]; then
      printf 'no crontab for sandbox\\n' >&2
      exit 1
    fi
    cat "$CRONFILE"
    ;;
  -r) rm -f "$CRONFILE" ;;
  -) cat > "$CRONFILE" ;;
  "")
    printf 'fake crontab: no arguments given\\n' >&2
    exit 1
    ;;
  -*)
    printf 'fake crontab: unsupported flag: %s\\n' "$1" >&2
    exit 1
    ;;
  *) cp "$1" "$CRONFILE" ;;
esac
"""


def diagnostic(result: subprocess.CompletedProcess) -> str:
    """Render a subprocess result's own words for an assertion message."""
    return f"exit code: {result.returncode}\n" f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


class UpgradeSandbox:
    """A throwaway kanban root plus HOME, temp dir, fake crontab and empty
    tmux folders (TMUX_TMPDIR, PGAI_TEST_TMUX_ROOT).

    ``root`` starts with kanban.cfg, projects.cfg and one registered project
    (``project_name``) whose project.cfg lacks the key the first shipped
    migration seeds, so a test can tell from the file whether migrations ran.
    Nothing else is pre-populated: upgrade.sh's own deposit fills the root.
    """

    PROJECT_CFG = (
        "[project]\n"
        "project_name = {name}\n"
        "workflow_type = release\n"
        "\n"
        "[release]\n"
        "some_other_key = value\n"
    )

    def __init__(self, parent: pathlib.Path, project_name: str = "sandbox-proj") -> None:
        self.parent = pathlib.Path(parent)
        self.project_name = project_name
        self.root = self.parent / "kanban_root"
        self.home = self.parent / "home"
        self.temp_dir = self.parent / "kanban_tmp"
        self.shim_dir = self.parent / "shim_bin"
        self.crontab_file = self.home / ".fake_crontab"
        self.cwd = self.parent / "elsewhere"
        for directory in (self.root, self.home, self.temp_dir, self.shim_dir, self.cwd):
            directory.mkdir(parents=True, exist_ok=True)

        shim = self.shim_dir / "crontab"
        shim.write_text(_CRONTAB_SHIM, encoding="utf-8")
        shim.chmod(0o755)
        self.crontab_shim = shim

        (self.root / "kanban.cfg").write_text("[paths]\n\n[release]\n", encoding="utf-8")
        (self.root / "projects.cfg").write_text(f"[project:{project_name}]\npriority=1\n", encoding="utf-8")
        self.project_cfg.parent.mkdir(parents=True, exist_ok=True)
        self.project_cfg.write_text(self.PROJECT_CFG.format(name=project_name), encoding="utf-8")

    # -- paths ---------------------------------------------------------------

    @property
    def project_cfg(self) -> pathlib.Path:
        return self.root / "projects" / self.project_name / "project.cfg"

    @property
    def version_file(self) -> pathlib.Path:
        return self.root / "VERSION"

    @property
    def pseudocron_cfg(self) -> pathlib.Path:
        return self.root / "pseudocron.cfg"

    # -- crontab -------------------------------------------------------------

    def write_crontab(self, text: str) -> None:
        self.crontab_file.write_text(text, encoding="utf-8")

    def crontab_bytes(self) -> bytes | None:
        """The fake crontab's bytes, or None when no crontab is installed."""
        if not self.crontab_file.exists():
            return None
        return self.crontab_file.read_bytes()

    # -- running -------------------------------------------------------------

    def env(self, extra_env: dict | None = None) -> dict:
        values = {
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp_dir),
            "PGAI_CRONTAB_CMD": str(self.crontab_shim),
            "FAKE_CRONTAB_FILE": str(self.crontab_file),
            # The temp purge's leftover tmux server step reads these.
            **scratch_tmux_env(self.parent),
        }
        if extra_env:
            values.update(extra_env)
        return build_scrubbed_env(home_dir=self.home, extra_path_dirs=[self.shim_dir], extra_env=values)

    def run(
        self, argv: Iterable[str], *, timeout: int = 300, extra_env: dict | None = None
    ) -> subprocess.CompletedProcess:
        """Run *argv* in its own session from a cwd outside the repository;
        *extra_env* is layered over ``env()`` (a ``PATH`` there replaces it)."""
        argv = [str(a) for a in argv]
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.env(extra_env),
            cwd=str(self.cwd),
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.communicate()
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)

    def run_upgrade_phase2(self, *extra_args: str, timeout: int = 300) -> subprocess.CompletedProcess:
        """Run upgrade.sh's phase-2 body (deposit, hooks, stamp, migrations)
        from this tree onto the sandbox root -- the invocation phase 1 execs
        into on an operator run, minus phase 1's backup and bootstrap probes."""
        return self.run(
            [
                "bash",
                UPGRADE_SCRIPT,
                "--phase2",
                "--phase2-protocol",
                "1",
                "--kanban-root",
                self.root,
                "--no-backup",
                *extra_args,
            ],
            timeout=timeout,
        )
