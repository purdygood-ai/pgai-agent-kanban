"""
test_cm_ship_rc.py
==================
Integration tests for the ``ship-rc`` verb on a sandbox kanban root with
sandbox git repositories: ``team/scripts/ship-rc.sh`` (a thin wrapper that
reaches ``pgai_agent_kanban.cm.ship.ship_rc`` through ``pp_run_ops``) and
``POST /operations/ship-rc`` (which calls the same function in process).

Coverage:

  1. Route/CLI parity (tests/fixtures/route_cli_parity.py): the route calls
     ``cm.ship.ship_rc`` and starts no process, and the script reaches the
     same function through ``pp_run_ops``.
  2. CLI behaviour against the committed golden
     (tests/fixtures/golden/ship_rc_cli.json, captured from the script before
     its logic moved to Python). For every recorded scenario -- the dry-run
     plan, a real ship, a branch prefix, the RC branch checked out, the
     modify/delete auto-resolve, release-state.md already reset or absent,
     each release hook phase passing, failing, missing or not executable,
     every refusal, ``--help`` and the usage errors -- stdout, stderr, the
     exit code, every file under the project directory, the branch and tag
     list of the repository and of its origin, and the checked-out branch
     are unchanged. The scenarios whose behaviour changed on purpose are
     listed in ``_CHANGED`` with what the port does instead.
     The scenarios for a project the shared push-decision resolver cannot
     resolve (``ship-without-project-cfg``, ``dev-tree-from-environment``,
     ``repo-root-override``, ``not-a-repository``) are recorded with the
     push gate applied: one skipped-unresolved-project line and no origin
     step, so origin's refs are left as built.
     A stop between the squash and the tag (a content conflict, a fidelity
     divergence, a failing pre-tag hook, and a SIGTERM to ship-rc.sh while
     the pre-tag hook runs) leaves main at its pre-ship commit with a clean
     index and says so on stderr.
  3. The REST twin on its own sandbox: for the scenarios an HTTP caller can
     reach (the typed confirmation, ``dry_run`` as given), the response's
     exit code, stdout and stderr and every on-disk effect equal the CLI's
     recorded ones.
  4. The push gate under the git network stub (TestShipPushGate): no
     project.cfg, no projects.cfg registration, and a project.cfg without
     dev_tree_path -- each with the repository reachable only through
     PGAI_DEV_TREE_PATH or kanban.cfg [paths] dev_tree_path -- ship locally
     with zero git network calls and one skipped-unresolved-project line; a
     project registered in projects.cfg but not under the typed name is
     refused before any git; a registered project with no push_to_remote
     key still pushes main, the tag and the RC branch delete; and
     ``push_to_remote = false`` makes no network call.
  5. The approval gate (TestShipApprovalGate), on the CLI and the REST twin:
     a pending or WONT-DO gate of the RC's current open is refused with
     ``cm-release.approval-gate-not-done`` -- the key and message
     ``cm/release.sh`` prints -- and leaves every branch, tag and the
     checked-out branch as built; once the gate is DONE the same command
     ships. No recorded scenario has a gate, so section 2 applies the
     no-gate narration, the dry run's gate line and the --help paragraph
     over the recording.
  6. The Active RC guard (TestShipActiveRcGuard), on the CLI and the REST
     twin: with another version the Active RC and this version's RC branch
     left over, the ship and its dry run are refused
     ``ship_rc.active_rc_mismatch`` naming both versions, release-state.md
     stays byte-identical and no branch or tag moves; shipping the Active RC
     goes ahead. No recorded scenario has another version open, so section 2
     applies only the --help paragraph over the recording.

Every root and repository is a throwaway directory under ``tmp_path``.
``origin`` is a bare repository beside the working one, so every push lands
in the sandbox; the push-gate tests put the git network stub ahead of git
on PATH, so their network verbs are logged and reach nothing. Nothing
reaches a network.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from tests.fixtures.binary_guard import require_binary  # noqa: E402
from tests.fixtures.git_network_stub import install_git_network_stub  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402

_SCRIPT = _TEAM_DIR / "scripts" / "ship-rc.sh"
_GOLDEN_FILE = _TEAM_DIR / "tests" / "fixtures" / "golden" / "ship_rc_cli.json"

_PROJECT = "ship-fixture"
_VERSION = "v0.4.0"
_TIMEOUT_SECONDS = 120

# Fixed commit identity and dates, and no user or system git configuration,
# so every commit -- the fixture's and the squash commit the ship makes --
# has the same id on every run.
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "PGAI Test",
    "GIT_AUTHOR_EMAIL": "test@pgai.local",
    "GIT_COMMITTER_NAME": "PGAI Test",
    "GIT_COMMITTER_EMAIL": "test@pgai.local",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}

# Environment names that would route a fixture's git through the agent-lane
# remote guard or point a run at a live install; removed for every run.
_AMBIENT_NAMES = (
    "PGAI_AGENT_ROLE",
    "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE",
    "PGAI_DEV_TREE_PATH",
    "PGAI_PROJECT_NAME",
    "PGAI_PROJECT_ROOT",
    "PGAI_TASKS_DIR",
    "REPO_ROOT",
)

_RELEASE_STATE = (
    "# Release State\n\n"
    "## Active RC\n{active}\n\n"
    "## RC Opened At\n{opened_at}\n\n"
    "## RC Opened By Task\n{opened_by}\n\n"
    "## Last Released\nv0.3.2\n\n"
    "## HALT Event\n"
    "- at: 2026-01-02T03:04:05+00:00\n"
    "- reason: an appended block every rewrite keeps\n"
)

# A hook that shows what it was run with: its environment, its working
# directory, a stderr line (merged into the prefixed output) and a last line
# without a newline.
_HOOK = (
    "#!/usr/bin/env bash\n"
    'echo "phase={phase} version=$PGAI_TARGET_VERSION project=$PGAI_PROJECT_NAME"\n'
    'echo "project_root=$PGAI_PROJECT_ROOT"\n'
    'echo "dev_tree=$PGAI_DEV_TREE_PATH rc=$PGAI_RC_BRANCH kanban=$PGAI_KANBAN_ROOT"\n'
    'echo "cwd=$(pwd)"\n'
    'echo "a line on stderr" >&2\n'
    "printf 'last line without a newline'\n"
    "exit {code}\n"
)

# Scenario options (every key optional):
#   args          CLI arguments (default: --project P --key V)
#   env           extra environment for the CLI run ("{REPO}" and "{BASE}"
#                 are replaced with the scenario's paths)
#   prefix        project.cfg branch_prefix
#   head          branch checked out: "main" (default) or "rc"
#   rc_local      whether <prefix>rc/<V> exists locally (default True)
#   rc_origin     whether <prefix>rc/<V> exists on origin (default True)
#   origin        whether the repository has an origin remote (default True)
#   tag           create the release tag <prefix><V> before the run
#   dirty         modify a tracked file before the run
#   diverged      a commit on <prefix>main (and origin) the RC lacks
#   conflict      "content": both sides edit a.txt; "modify-delete": main
#                 edits f.txt, the RC deletes it; "delete-modify": main
#                 deletes f.txt, the RC edits it
#   active        release-state.md Active RC (default V); "none" writes all
#                 three RC fields as none; None: no file
#   cfg           write project.cfg (default True)
#   dev_tree      write dev_tree_path into project.cfg (default True)
#   push          project.cfg push_to_remote value (default: key absent)
#   cfg_extra     extra project.cfg lines (a [hooks] section)
#   hooks         {phase: exit code} kanban-side hooks under projects/P/hooks/
#   in_repo_hooks {phase: "exec"|"noexec"} hooks under the repository's
#                 .pgai/hooks/ (with cfg_extra allowing them): untracked in
#                 the working tree, except a pre-squash hook, which is read
#                 from the RC branch and so is committed there
#   abs_hook      {phase: exit code} hooks outside both trees, named by an
#                 absolute path in project.cfg [hooks]
#   rerun         run the CLI twice; the second run is the one recorded
#   rest          the REST twin can reach this scenario: its CLI arguments
#                 are --project, --key and optionally --dry-run
# The project.cfg lines an in-repo hook scenario needs: tier (c) is consulted
# only when the project allows it.
_ALLOW_IN_REPO_HOOKS = "[hooks]\nallow_in_repo_hooks = true\n"

_SCENARIOS: dict[str, dict] = {
    "help": {"args": ["--help"]},
    "help-short": {"args": ["-h"]},
    "usage-missing-key": {"args": ["--project", _PROJECT]},
    "usage-missing-project": {"args": ["--key", _VERSION]},
    "usage-key-without-value": {"args": ["--project", _PROJECT, "--key"]},
    "usage-project-without-value": {"args": ["--project"]},
    "usage-unknown-flag": {"args": ["--project", _PROJECT, "--key", _VERSION, "--bogus"]},
    "usage-positional": {"args": ["--project", _PROJECT, "--key", _VERSION, "extra"]},
    "project-from-environment": {
        "args": ["--key", _VERSION, "--dry-run"],
        "env": {"PGAI_PROJECT_NAME": _PROJECT},
    },
    "project-prefix-resolves": {"args": ["--project", "ship", "--key", _VERSION, "--dry-run"], "rest": True},
    "project-not-registered": {
        "args": ["--project", "no-such-project", "--key", _VERSION],
        "rest": True,
    },
    "invalid-version": {"args": ["--project", _PROJECT, "--key", "0.4"], "rest": True},
    "invalid-branch-prefix": {"prefix": "bad/prefix", "rest": True},
    "dry-run": {"args": ["--project", _PROJECT, "--key", _VERSION, "--dry-run"], "rest": True},
    "dry-run-branch-prefix": {
        "prefix": "ai_",
        "args": ["--project", _PROJECT, "--key", _VERSION, "--dry-run"],
        "rest": True,
    },
    "not-a-repository": {"dev_tree": False, "env": {"REPO_ROOT": "{BASE}/not_a_repo"}},
    "dev-tree-from-environment": {"dev_tree": False, "env": {"PGAI_DEV_TREE_PATH": "{REPO}"}},
    "repo-root-override": {"dev_tree": False, "env": {"REPO_ROOT": "{REPO}"}},
    "dirty-worktree": {"dirty": True, "rest": True},
    "tag-exists": {"tag": True, "rest": True},
    "rc-missing-locally": {"rc_local": False, "rest": True},
    "rc-missing-on-origin": {"rc_origin": False, "rest": True},
    "ship": {"rest": True},
    "ship-twice": {"rerun": True},
    "ship-branch-prefix": {"prefix": "ai_", "rest": True},
    "ship-from-rc-branch": {"head": "rc", "rest": True},
    "ship-release-state-already-reset": {"active": "none", "rest": True},
    "ship-release-state-missing": {"active": None, "rest": True},
    "ship-without-project-cfg": {"cfg": False, "env": {"REPO_ROOT": "{REPO}"}},
    "ship-local-only": {"push": "false", "origin": False, "rc_origin": False, "rest": True},
    "fidelity-divergence": {"diverged": True, "rest": True},
    "content-conflict": {"conflict": "content", "rest": True},
    "modify-delete-auto-resolved": {"conflict": "modify-delete", "rest": True},
    "delete-modify-auto-resolved": {"conflict": "delete-modify", "rest": True},
    "hooks-all-pass": {"hooks": {"pre-squash": 0, "pre-tag": 0, "post-tag": 0}, "rest": True},
    "hook-pre-squash-fails": {"hooks": {"pre-squash": 3}, "rest": True},
    "hook-pre-tag-fails": {"hooks": {"pre-tag": 4}, "rest": True},
    "hook-post-tag-fails": {"hooks": {"post-tag": 5}, "rest": True},
    "hook-pre-squash-required-missing": {
        "cfg_extra": "[hooks]\ncm_release_pre_squash_hook_required = true\n",
        "rest": True,
    },
    "hook-pre-tag-required-missing": {
        "cfg_extra": "[hooks]\ncm_release_pre_tag_hook_required = true\n",
        "rest": True,
    },
    "hook-in-repo-pre-squash-not-executable": {
        "in_repo_hooks": {"pre-squash": "noexec"},
        "cfg_extra": _ALLOW_IN_REPO_HOOKS,
        "rest": True,
    },
    "hook-in-repo-pre-tag-not-executable": {
        "in_repo_hooks": {"pre-tag": "noexec"},
        "cfg_extra": _ALLOW_IN_REPO_HOOKS,
        "rest": True,
    },
    "hook-in-repo-post-tag-not-executable": {
        "in_repo_hooks": {"post-tag": "noexec"},
        "cfg_extra": _ALLOW_IN_REPO_HOOKS,
        "rest": True,
    },
    "hook-in-repo-pre-tag-runs": {
        "in_repo_hooks": {"pre-tag": "exec"},
        "cfg_extra": _ALLOW_IN_REPO_HOOKS,
        "rest": True,
    },
    "hook-cfg-absolute-path": {"abs_hook": {"pre-tag": 0}, "rest": True},
    "hook-cfg-absolute-path-missing-file": {
        "cfg_extra": "[hooks]\ncm_release_post_tag_hook = /nonexistent/ship-fixture-post-tag.sh\n",
        "rest": True,
    },
}


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip the module when git is absent; every scenario builds a repository."""
    require_binary("git", label="cm-ship-rc")


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _fixture_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _AMBIENT_NAMES}
    env.update(_GIT_ENV)
    return env


def _git(repo: pathlib.Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=_fixture_env(),
    )
    return done.stdout


def _commit_all(repo: pathlib.Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _build_repo(base: pathlib.Path, spec: dict) -> pathlib.Path:
    """A working repository cloned from a bare ``origin``, holding <prefix>main and <prefix>rc/<V>.

    The history is built in a seed repository, cloned bare as ``origin``,
    and cloned again as the working repository, so no fixture step pushes
    or fetches.
    """
    prefix = spec.get("prefix", "")
    if prefix == "bad/prefix":
        prefix = ""
    main = f"{prefix}main"
    rc = f"{prefix}rc/{_VERSION}"
    seed = base / "seed"
    seed.mkdir(parents=True)
    _git(seed, "init", "-q", f"--initial-branch={main}")
    (seed / "README.md").write_text("# fixture\n", encoding="utf-8")
    (seed / "a.txt").write_text("alpha\n", encoding="utf-8")
    (seed / "f.txt").write_text("foxtrot\n", encoding="utf-8")
    _commit_all(seed, "Initial commit")

    conflict = spec.get("conflict")
    _git(seed, "checkout", "-q", "-b", rc)
    (seed / "feature.txt").write_text("the release's feature\n", encoding="utf-8")
    pre_squash_mode = spec.get("in_repo_hooks", {}).get("pre-squash")
    if pre_squash_mode:
        hook = seed / ".pgai" / "hooks" / "cm-release-pre-squash.sh"
        hook.parent.mkdir(parents=True)
        hook.write_text(_HOOK.format(phase="pre-squash", code=0), encoding="utf-8")
        hook.chmod(0o755 if pre_squash_mode == "exec" else 0o644)
    if conflict == "content":
        (seed / "a.txt").write_text("alpha, as the RC has it\n", encoding="utf-8")
    elif conflict == "modify-delete":
        (seed / "f.txt").unlink()
    elif conflict == "delete-modify":
        (seed / "f.txt").write_text("foxtrot, as the RC has it\n", encoding="utf-8")
    _commit_all(seed, "Add the release's feature")

    _git(seed, "checkout", "-q", main)
    if conflict == "content":
        (seed / "a.txt").write_text("alpha, as main has it\n", encoding="utf-8")
        _commit_all(seed, "Edit a.txt on main")
    elif conflict == "modify-delete":
        (seed / "f.txt").write_text("foxtrot, as main has it\n", encoding="utf-8")
        _commit_all(seed, "Edit f.txt on main")
    elif conflict == "delete-modify":
        (seed / "f.txt").unlink()
        _commit_all(seed, "Delete f.txt on main")
    if spec.get("diverged"):
        (seed / "hotfix.txt").write_text("a fix that landed on main mid-RC\n", encoding="utf-8")
        _commit_all(seed, "Hotfix on main")

    origin = base / "origin.git"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(seed), str(origin)],
        capture_output=True,
        text=True,
        check=True,
        env=_fixture_env(),
    )
    repo = base / "dev_repo"
    subprocess.run(
        ["git", "clone", "-q", "--branch", main, str(origin), str(repo)],
        capture_output=True,
        text=True,
        check=True,
        env=_fixture_env(),
    )
    if spec.get("rc_local", True):
        _git(repo, "branch", "-q", "--no-track", rc, f"origin/{rc}")
    if not spec.get("rc_origin", True):
        _git(origin, "branch", "-q", "-D", rc)
        _git(repo, "update-ref", "-d", f"refs/remotes/origin/{rc}")
    if not spec.get("origin", True):
        _git(repo, "remote", "remove", "origin")
    if spec.get("tag"):
        _git(repo, "tag", f"{prefix}{_VERSION}")
    if spec.get("head") == "rc":
        _git(repo, "checkout", "-q", rc)
    if spec.get("dirty"):
        (repo / "README.md").write_text("# fixture, edited and not committed\n", encoding="utf-8")
    for phase, mode in spec.get("in_repo_hooks", {}).items():
        if phase == "pre-squash":
            continue
        hook = repo / ".pgai" / "hooks" / f"cm-release-{phase}.sh"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(_HOOK.format(phase=phase, code=0), encoding="utf-8")
        hook.chmod(0o755 if mode == "exec" else 0o644)
    (base / "not_a_repo").mkdir()
    return repo


def _seed_root(base: pathlib.Path, repo: pathlib.Path, spec: dict) -> pathlib.Path:
    """A throwaway kanban root with one project whose RC is _VERSION."""
    root = base / "kanban_root"
    proj = root / "projects" / _PROJECT
    root.mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "tmp").mkdir()
    (root / "kanban.cfg").write_text("[paths]\n\n[chain]\npm_mode = automatic\n", encoding="utf-8")
    (root / "projects.cfg").write_text(
        f"[project:{_PROJECT}]\npriority=1\nenabled=true\n\n[project:other-project]\npriority=2\n",
        encoding="utf-8",
    )
    (proj / "tasks").mkdir(parents=True)
    if spec.get("cfg", True):
        lines = ["[project]", f"project_name = {_PROJECT}"]
        if spec.get("dev_tree", True):
            lines.append(f"dev_tree_path = {repo}")
        lines += ["workflow_type = release", f"branch_prefix = {spec.get('prefix', '')}"]
        if "push" in spec:
            lines.append(f"push_to_remote = {spec['push']}")
        text = "\n".join(lines) + "\n"
        extra = spec.get("cfg_extra", "")
        abs_hooks = spec.get("abs_hook", {})
        if abs_hooks:
            extra += "[hooks]\n"
            for phase, code in abs_hooks.items():
                hook = base / "ops-hooks" / f"{phase}.sh"
                hook.parent.mkdir(parents=True, exist_ok=True)
                hook.write_text(_HOOK.format(phase=phase, code=code), encoding="utf-8")
                hook.chmod(0o755)
                extra += f"cm_release_{phase.replace('-', '_')}_hook = {hook}\n"
        if extra:
            text += "\n" + extra
        (proj / "project.cfg").write_text(text, encoding="utf-8")
    for phase, code in spec.get("hooks", {}).items():
        hook = proj / "hooks" / f"cm-release-{phase}.sh"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(_HOOK.format(phase=phase, code=code), encoding="utf-8")
        hook.chmod(0o755)
    active = spec.get("active", _VERSION)
    if active is not None:
        opened = ("none", "none") if active == "none" else ("2026-01-01T00:00:00+00:00", "CM-20260101-000-open")
        (proj / "release-state.md").write_text(
            _RELEASE_STATE.format(active=active, opened_at=opened[0], opened_by=opened[1]),
            encoding="utf-8",
        )
    return root


def build_sandbox(base: pathlib.Path, name: str) -> tuple[pathlib.Path, pathlib.Path]:
    """Build scenario *name*'s repositories and kanban root under *base*."""
    spec = _SCENARIOS[name]
    base.mkdir(parents=True, exist_ok=True)
    repo = _build_repo(base, spec)
    return _seed_root(base, repo, spec), repo


# ---------------------------------------------------------------------------
# Normalising and snapshotting
# ---------------------------------------------------------------------------

_LEDGER_TS_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?")
# The refusal ledger names the code that raised the refusal (a script and
# function, or a module and function) and whether a test suite was running;
# both describe the caller rather than the refusal.
_LEDGER_SURFACE_RE = re.compile(r"^(## Refusal:.*\s—\s)\S+\s*$", re.M)
_LEDGER_CONTEXT_RE = re.compile(r"^(- Context:).*$", re.M)
# The fixture's own fixed timestamps, which are data rather than clock readings.
_FIXED_TIMES = ("2026-01-01T00:00:00+00:00", "2026-01-02T03:04:05+00:00")


def normalise(text: str, base: pathlib.Path) -> str:
    """Replace the run's sandbox path with a token."""
    return text.replace(str(base), "<BASE>")


def _normalise_ledger(text: str) -> str:
    for index, fixed in enumerate(_FIXED_TIMES):
        text = text.replace(fixed, f"<FIXED{index}>")
    text = _LEDGER_TS_RE.sub("<TS>", text)
    text = _LEDGER_SURFACE_RE.sub(r"\1<SURFACE>", text)
    text = _LEDGER_CONTEXT_RE.sub(r"\1 <CONTEXT>", text)
    for index, fixed in enumerate(_FIXED_TIMES):
        text = text.replace(f"<FIXED{index}>", fixed)
    return text


# The time a ship closes the release record is a clock reading.
_CLOSED_AT_RE = re.compile(r'("closed_at": )"[^"]*"')


def _files_under(top: pathlib.Path, base: pathlib.Path) -> dict:
    files: dict = {}
    if not top.is_dir():
        return files
    for path in sorted(top.rglob("*")):
        if path.is_file():
            rel = normalise(str(path.relative_to(base)), base)
            text = normalise(path.read_text(encoding="utf-8", errors="replace"), base)
            if path.name == "refusal-ledger.md":
                text = _normalise_ledger(text)
            if path.parent.name == "release-state" and path.suffix == ".json":
                text = _CLOSED_AT_RE.sub(r'\1"<CLOSED_AT>"', text)
            files[rel] = text
    return files


def _refs(repo: pathlib.Path) -> list[str]:
    return _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags").splitlines()


def snapshot(base: pathlib.Path, root: pathlib.Path, repo: pathlib.Path) -> dict:
    """Every file ship-rc may touch, the branches and tags here and on origin, and HEAD."""
    head = subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        env=_fixture_env(),
    ).stdout.strip()
    return {
        "files": _files_under(root / "projects" / _PROJECT, base),
        "refs": _refs(repo),
        "origin_refs": _refs(base / "origin.git"),
        "head": head,
        "status": _git(repo, "status", "--porcelain"),
    }


# ---------------------------------------------------------------------------
# Running the CLI
# ---------------------------------------------------------------------------


def _expand(value: str, base: pathlib.Path, repo: pathlib.Path) -> str:
    return value.replace("{REPO}", str(repo)).replace("{BASE}", str(base))


def _cli_env(base: pathlib.Path, root: pathlib.Path, repo: pathlib.Path, spec: dict) -> dict:
    extra = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        **_GIT_ENV,
    }
    for key, value in spec.get("env", {}).items():
        extra[key] = _expand(value, base, repo)
    home = base / "home"
    home.mkdir(exist_ok=True)
    return build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env=extra,
    )


def _default_args() -> list[str]:
    return ["--project", _PROJECT, "--key", _VERSION]


def _run_cli(script: pathlib.Path, base, root, repo, spec) -> subprocess.CompletedProcess:
    cwd = base / "elsewhere"
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(script), *spec.get("args", _default_args())],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=_cli_env(base, root, repo, spec),
        cwd=str(cwd),
        timeout=_TIMEOUT_SECONDS,
    )


def run_scenario(base: pathlib.Path, name: str, script: pathlib.Path = _SCRIPT) -> dict:
    """Build scenario *name* under *base*, run the CLI, return the normalised outcome."""
    spec = _SCENARIOS[name]
    root, repo = build_sandbox(base, name)
    run = _run_cli(script, base, root, repo, spec)
    if spec.get("rerun"):
        run = _run_cli(script, base, root, repo, spec)
    return {
        "rc": run.returncode,
        "stdout": normalise(run.stdout, base),
        "stderr": normalise(run.stderr, base),
        "after": snapshot(base, root, repo),
    }


def _golden() -> dict:
    return json.loads(_GOLDEN_FILE.read_text(encoding="utf-8"))


_AUTO_RESOLVE_NAMES_THE_RC = (
    "the auto-resolve lines used to say \"main's\" while the squash kept the RC's side; "
    "they now name the RC branch, the side kept, and the kept side is unchanged"
)

_ROLLED_BACK = (
    "a stop between the squash and the tag used to leave an untagged release commit (or a "
    "conflicted index) on main; the ship now resets main to its pre-ship commit and says so"
)

_HOOK_FAILURE_NAMES_ITS_FILE = (
    "a failed blocking hook's remedy names the file to fix, here the kanban-side hook's own path; the "
    "pre-squash remedy used to say only 'fix the hook', and the pre-tag stop printed no remedy"
)

_IN_REPO_HOOKS_OPT_IN = (
    "an in-repo hook used to be consulted with no project.cfg setting; it is now consulted only "
    "with [hooks] allow_in_repo_hooks = true, which the scenario's project.cfg carries, and an "
    "allowed hook's resolution line names its path and blob id"
)

_PRE_SQUASH_ON_THE_RC = (
    "the pre-squash hook used to be resolved from, and run on, main; it is now resolved with the RC "
    "branch and runs with that branch checked out, as cm/release.sh runs it, so the ship checks the RC "
    "branch out for the hook and main again after it"
)

_PRE_SQUASH_RESOLVED_ON_THE_RC = (
    "the pre-squash hook used to be resolved from main's working copy; it is now resolved with the RC "
    "branch, so the halt names the in-repo location as of the RC branch"
)

# Scenarios whose behaviour changed on purpose. Their recorded pre-port
# outcome stays in the golden file's "scenarios" next to the expected one
# under "changed".
_CHANGED = {
    "ship-local-only": (
        "push_to_remote = false used to be ignored, so a repository with no "
        "origin was refused at the origin branch check (exit 1); the port "
        "skips every origin step for such a project and ships locally"
    ),
    "delete-modify-auto-resolved": _AUTO_RESOLVE_NAMES_THE_RC,
    "modify-delete-auto-resolved": _AUTO_RESOLVE_NAMES_THE_RC,
    "fidelity-divergence": _ROLLED_BACK,
    "content-conflict": _ROLLED_BACK,
    "hook-pre-tag-fails": f"{_ROLLED_BACK}; {_HOOK_FAILURE_NAMES_ITS_FILE}",
    "hook-in-repo-pre-tag-not-executable": _ROLLED_BACK,
    "hook-pre-tag-required-missing": _ROLLED_BACK,
    "hook-in-repo-pre-squash-not-executable": (
        _IN_REPO_HOOKS_OPT_IN + "; the pre-squash hook is now read from the RC branch, where the scenario "
        "commits it, so the refusal names its path on that branch and the git command that makes it executable"
    ),
    "hooks-all-pass": _PRE_SQUASH_ON_THE_RC,
    "hook-pre-squash-fails": f"{_PRE_SQUASH_ON_THE_RC}; {_HOOK_FAILURE_NAMES_ITS_FILE}",
    "hook-pre-squash-required-missing": _PRE_SQUASH_RESOLVED_ON_THE_RC,
    "hook-in-repo-post-tag-not-executable": _IN_REPO_HOOKS_OPT_IN,
    "hook-in-repo-pre-tag-runs": _IN_REPO_HOOKS_OPT_IN,
    "dev-tree-from-environment": (
        "a project that sets no dev_tree_path used to fall back to the global dev tree silently; "
        "the fallback now prints one dev_tree notice on stderr naming the tree it uses"
    ),
}


# The --kanban-root option line every operator verb's --help prints; the
# recorded --help scenarios carry it between --dry-run and --help.
_KANBAN_ROOT_HELP_LINE = (
    "  --kanban-root DIR  Kanban root to act on, anywhere on the command line "
    "(default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)\n"
)

# The approval gate is applied over the recording: no recorded scenario has
# a gate, so a ship narrates that none holds the RC just before Step 1, a dry
# run's plan names the gate's state, and --help says the gate is applied.
_APPROVAL_GATE_CHANGES = (
    (
        "[Step 1] Verifying ",
        f"[Pre-flight] Checking {_VERSION}'s approval gate...\n"
        f"  No approval gate holds {_VERSION}: its current open has none.\n[Step 1] Verifying ",
    ),
    (
        "  (dry-run: exiting before any git step)\n",
        f"  Approval gate: none holds {_VERSION} (its current open has none)\n"
        "  (dry-run: exiting before any git step)\n",
    ),
    (
        "  --dry-run         Print the plan (project, version, branch names) and exit 0.\n"
        "                    No git operations are performed. Safe to use from the API.\n"
        f"{_KANBAN_ROOT_HELP_LINE}"
        "  --help            Print this help and exit 0.\n",
        "  --dry-run         Print the plan (project, version, branch names, the approval\n"
        "                    gate's state) and exit 0, or report the Active RC refusal\n"
        "                    below and exit 1. No git operations are performed.\n"
        "                    Safe to use from the API.\n"
        f"{_KANBAN_ROOT_HELP_LINE}"
        "  --help            Print this help and exit 0.\n"
        "\n"
        "Active RC guard\n"
        "---------------\n"
        "A version that is not the open release candidate is refused with\n"
        "ship_rc.active_rc_mismatch while release-state.md names another version as\n"
        "its Active RC: the message names both versions, and nothing changes (no\n"
        "branch, tag or state file). --dry-run reports the same refusal. Shipping the\n"
        "Active RC, or shipping while Active RC is none, goes ahead.\n"
        "\n"
        "Approval gate\n"
        "-------------\n"
        "The approval gate is applied as cm/release.sh applies it: an RC whose\n"
        "HUMAN-APPROVE task is not DONE (pending, or WONT-DO: rejected) is refused\n"
        "with cm-release.approval-gate-not-done before any branch or tag changes.\n"
        "The remedy approves the gate with close.sh, then re-runs this command, or\n"
        "cancels the RC with cm/cancel-rc.sh. An RC with no gate is not held.\n",
    ),
)


# Step 3 takes the remote's main in through pgai_agent_kanban.cm.remote_main
# rather than allowing a fast-forward only; --help names the step so.
_REMOTE_MAIN_HELP_CHANGES = (
    (
        "Every remote step (the RC branch check, the fetch, the fast-forward of main,\n",
        "Every remote step (the RC branch check, the fetch, taking the remote's main in,\n",
    ),
)


# A ship closes the release's own record before it resets release-state.md:
# one stdout line, and release-state/<version>.json reading shipped. The rerun
# scenario's recorded stdout is its second run's, while its first run shipped.
_RECORD_FILE = f"kanban_root/projects/{_PROJECT}/release-state/{_VERSION}.json"
_POST_SHIP_LINE = "[Post-ship] Reconciling release-state.md...\n"


def _with_release_record(name: str, recorded: dict) -> dict:
    shipped_now = _POST_SHIP_LINE in recorded["stdout"]
    if not (shipped_now or _SCENARIOS[name].get("rerun")):
        return recorded
    if shipped_now:
        recorded["stdout"] = recorded["stdout"].replace(
            _POST_SHIP_LINE,
            f"{_POST_SHIP_LINE}  Per-RC release-state JSON updated (shipped): <BASE>/{_RECORD_FILE}\n",
        )
    files = dict(recorded["after"]["files"])
    record = json.loads(files[_RECORD_FILE]) if _RECORD_FILE in files else {"rc": _VERSION}
    record.update(outcome="shipped", closed_at="<CLOSED_AT>")
    files[_RECORD_FILE] = json.dumps(record, indent=2, sort_keys=True) + "\n"
    recorded["after"] = {**recorded["after"], "files": files}
    return recorded


def expected(name: str) -> dict:
    """The recorded outcome *name* must produce: pre-port, or the listed change,
    with the approval-gate and Step 3 help lines applied to its stdout and the
    release record a ship closes."""
    golden = _golden()
    recorded = dict(golden["changed"][name]["outcome"] if name in _CHANGED else golden["scenarios"][name])
    for old, new in _APPROVAL_GATE_CHANGES + _REMOTE_MAIN_HELP_CHANGES:
        recorded["stdout"] = recorded["stdout"].replace(old, new)
    return _with_release_record(name, recorded)


# ---------------------------------------------------------------------------
# 1. Route/CLI parity
# ---------------------------------------------------------------------------


def test_route_and_cli_reach_cm_ship_ship_rc(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route calls ship_rc with no process; the script reaches it via pp_run_ops.

    The scenario is the malformed-version refusal: ship_rc decides it before
    its first git command, so the route's run starts no process at all, and
    the CLI's run reaches the function and refuses the same way.
    """
    from tests.fixtures.route_cli_parity import assert_route_cli_parity, build_api_client

    for var in _AMBIENT_NAMES:
        monkeypatch.delenv(var, raising=False)
    spec = _SCENARIOS["invalid-version"]
    rest_base, cli_base = tmp_path / "rest", tmp_path / "cli"
    rest_root, _ = build_sandbox(rest_base, "invalid-version")
    cli_root, cli_repo = build_sandbox(cli_base, "invalid-version")
    result = assert_route_cli_parity(
        "ship-rc",
        build_api_client(rest_root),
        json={"project": _PROJECT, "key": "0.4", "confirm": f"ship-rc {_PROJECT} 0.4"},
        cli_args=spec["args"],
        env=_cli_env(cli_base, cli_root, cli_repo, spec),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.target.dotted == "pgai_agent_kanban.cm.ship.ship_rc"
    assert result.cli is not None
    body = result.response.json()
    assert result.response.status_code == 409, body
    assert body["exit_code"] == result.cli.completed.returncode == 1
    assert normalise(body["stdout"], rest_base) == normalise(result.cli.completed.stdout, cli_base)
    assert normalise(body["stderr"], rest_base) == normalise(result.cli.completed.stderr, cli_base)
    assert body["error"] == "ship_rc.refused"


# ---------------------------------------------------------------------------
# 2. CLI behaviour equals the recorded pre-port behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(_SCENARIOS))
def test_cli_matches_the_recorded_behaviour(tmp_path: pathlib.Path, name: str) -> None:
    assert run_scenario(tmp_path, name) == expected(name)


def test_every_scenario_is_recorded() -> None:
    golden = _golden()
    assert set(golden["scenarios"]) == set(_SCENARIOS)
    assert set(golden["changed"]) == set(_CHANGED)
    for name, change in golden["changed"].items():
        assert change["reason"] == _CHANGED[name]


def test_local_only_ship_touches_no_origin() -> None:
    """push_to_remote=false: tagged and squashed locally, every origin step narrated as skipped."""
    golden = _golden()
    before = golden["scenarios"]["ship-local-only"]
    after = expected("ship-local-only")
    assert before["rc"] == 1 and "does not exist on origin" in before["stderr"]
    assert after["rc"] == 0, after
    assert f"refs/tags/{_VERSION}" in " ".join(after["after"]["refs"])
    assert after["after"]["origin_refs"] == before["after"]["origin_refs"]
    for kind, skipped in (
        ("check", f"git ls-remote --exit-code --heads origin rc/{_VERSION}"),
        ("fetch", "git fetch origin --tags"),
        ("pull", "git merge --ff-only origin/main"),
        ("push", f"git push origin main refs/tags/{_VERSION}"),
        ("push", f"git push origin --delete rc/{_VERSION}"),
    ):
        assert f"[push_to_remote=false] skipping origin {kind} for {_PROJECT}: {skipped}" in after["stdout"]


def test_dry_run_changes_nothing(tmp_path: pathlib.Path) -> None:
    """The plan names the branches and tag, and the run leaves every file and ref as built."""
    base = tmp_path / "built"
    root, repo = build_sandbox(base, "dry-run")
    untouched = snapshot(base, root, repo)
    outcome = run_scenario(tmp_path / "run", "dry-run")
    assert outcome["rc"] == 0
    assert outcome["stdout"].endswith("  (dry-run: exiting before any git step)\n")
    assert outcome["after"] == {**untouched, "files": outcome["after"]["files"]}
    assert outcome["after"]["files"] == untouched["files"]


@pytest.mark.parametrize("name", sorted(n for n, reason in _CHANGED.items() if reason.startswith(_ROLLED_BACK)))
def test_a_stop_before_the_tag_leaves_main_as_it_was(tmp_path: pathlib.Path, name: str) -> None:
    """A squash conflict, a fidelity divergence and each pre-tag hook stop roll main back."""
    built = tmp_path / "built"
    root, repo = build_sandbox(built, name)
    untouched = snapshot(built, root, repo)
    outcome = run_scenario(tmp_path / "run", name)
    assert outcome["rc"] == 1, outcome
    assert outcome["after"]["refs"] == untouched["refs"], "main is at its pre-ship commit and no tag exists"
    # A clean index: no merge in progress and no squash left staged (an
    # untracked fixture hook is the only status line a scenario starts with).
    assert outcome["after"]["status"] == untouched["status"]
    assert "[ship-rc] Rollback complete: main restored to its pre-ship commit" in outcome["stderr"]


def test_sigterm_during_the_pre_tag_hook_rolls_main_back(tmp_path: pathlib.Path) -> None:
    """ship-rc.sh hands a SIGTERM to ship_rc, which restores main before it exits 143.

    The pre-tag hook writes a marker and then blocks; the signal is sent once
    the marker exists, so the test never sleeps for a fixed time.
    """
    spec = {"hooks": {"pre-tag": 0}}
    repo = _build_repo(tmp_path, spec)
    root = _seed_root(tmp_path, repo, spec)
    marker = tmp_path / "pre-tag-hook-started"
    hook = root / "projects" / _PROJECT / "hooks" / "cm-release-pre-tag.sh"
    hook.write_text(f"#!/usr/bin/env bash\n: > {str(marker)!r}\nexec sleep 60\n", encoding="utf-8")
    main_before = _git(repo, "rev-parse", "main").strip()
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    proc = subprocess.Popen(
        ["bash", str(_SCRIPT), *_default_args()],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_cli_env(tmp_path, root, repo, spec),
        cwd=str(cwd),
    )
    try:
        deadline = time.monotonic() + _TIMEOUT_SECONDS
        while not marker.exists():
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, "the pre-tag hook never started"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        stdout, stderr = proc.communicate(timeout=_TIMEOUT_SECONDS)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 143, stdout + stderr
    assert "[Step 5b] Running pre-tag hook" in stdout and "[Step 6]" not in stdout
    assert "[ship-rc] Rollback complete: main restored to its pre-ship commit" in stderr, stderr
    assert _git(repo, "rev-parse", "main").strip() == main_before
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "tag", "--list") == ""


# ---------------------------------------------------------------------------
# 3. The REST twin leaves what the CLI leaves
# ---------------------------------------------------------------------------


def _rest_body(spec: dict) -> dict:
    args = spec.get("args", _default_args())
    project = args[args.index("--project") + 1]
    key = args[args.index("--key") + 1]
    body: dict = {"project": project, "key": key, "confirm": f"ship-rc {project} {key}"}
    if "--dry-run" in args:
        body["dry_run"] = True
    return body


#: The HTTP status a REST scenario's refusal answers with when it is not 409
#: (a refusal by design; adapter.http_status_for): an unknown project is a
#: not-found refusal, and a failing hook is a fault.
_REST_REFUSAL_STATUS = {
    "project-not-registered": 404,
    "hook-pre-squash-fails": 500,
}


@pytest.mark.parametrize("name", sorted(n for n, s in _SCENARIOS.items() if s.get("rest")))
def test_rest_twin_matches_the_recorded_cli_behaviour(
    tmp_path: pathlib.Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures.route_cli_parity import build_api_client

    spec = _SCENARIOS[name]
    assert not spec.get("env"), "a REST scenario needs no environment of its own"
    for var in _AMBIENT_NAMES:
        monkeypatch.delenv(var, raising=False)
    for var, value in _GIT_ENV.items():
        monkeypatch.setenv(var, value)
    root, repo = build_sandbox(tmp_path, name)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "tmp"))
    response = build_api_client(root).post("/operations/ship-rc", json=_rest_body(spec))
    body = response.json()
    recorded = expected(name)

    assert body["exit_code"] == recorded["rc"], body
    refused_status = _REST_REFUSAL_STATUS.get(name, 409)
    assert response.status_code == (200 if recorded["rc"] == 0 else refused_status), body
    assert normalise(body["stdout"], tmp_path) == recorded["stdout"]
    assert normalise(body["stderr"], tmp_path) == recorded["stderr"]
    assert snapshot(tmp_path, root, repo) == recorded["after"]


# ---------------------------------------------------------------------------
# 4. The push gate under the git network stub
# ---------------------------------------------------------------------------

_PUSH_GATE_SKIP = "skipped-unresolved-project"


def _gate_skip_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if _PUSH_GATE_SKIP in line]


class _ShipGateCase:
    """One push-gate shape: sandbox root and repositories, the git network stub on PATH."""

    def __init__(self, tmp_path: pathlib.Path, shape: str, via: str = "environment") -> None:
        spec: dict = {}
        if shape == "no-project-cfg":
            spec = {"cfg": False}
        elif shape == "no-dev-tree-path":
            spec = {"dev_tree": False, "push": "true"}
        elif shape in ("no-registry", "not-registered"):
            spec = {"push": "true"}
        elif shape == "local-only":
            spec = {"push": "false"}
        elif shape != "push-default":
            raise ValueError(f"unknown push-gate shape {shape!r}")
        self.base = tmp_path / "sandbox"
        self.base.mkdir(parents=True)
        self.repo = _build_repo(self.base, spec)
        self.root = _seed_root(self.base, self.repo, spec)
        if shape == "no-registry":
            (self.root / "projects.cfg").unlink()
        elif shape == "not-registered":
            (self.root / "projects.cfg").write_text("[project:another-project]\npriority=1\n", encoding="utf-8")
        env: dict = {}
        if shape in ("no-project-cfg", "no-dev-tree-path", "no-registry", "not-registered"):
            # The only ways an unresolved project's run could reach a real
            # checkout; neither may make it pushable.
            if via == "environment":
                env["PGAI_DEV_TREE_PATH"] = "{REPO}"
            else:
                (self.root / "kanban.cfg").write_text(
                    f"[paths]\ndev_tree_path = {self.repo}\n\n[chain]\npm_mode = automatic\n",
                    encoding="utf-8",
                )
        self.spec = {"env": env}
        self.stub_log = tmp_path / "git-network-calls.log"
        self.stub_bin = tmp_path / "stub-bin"
        # A pushing run must get past its origin check and fetch to reach the
        # pushes it is judged on; the stub logs every one and contacts nothing.
        install_git_network_stub(self.stub_bin, self.stub_log, succeed_verbs=("ls-remote", "fetch", "push"))
        self.origin_before = _refs(self.base / "origin.git")

    def run(self) -> subprocess.CompletedProcess:
        env = _cli_env(self.base, self.root, self.repo, self.spec)
        env["PATH"] = f"{self.stub_bin}{os.pathsep}{env['PATH']}"
        cwd = self.base / "elsewhere"
        cwd.mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", str(_SCRIPT), *_default_args()],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(cwd),
            timeout=_TIMEOUT_SECONDS,
        )

    def network_calls(self) -> list[str]:
        if not self.stub_log.is_file():
            return []
        return [line for line in self.stub_log.read_text(encoding="utf-8").splitlines() if line]


def _ship_out(run: subprocess.CompletedProcess) -> str:
    return run.stdout + run.stderr


class TestShipPushGate:
    """ship-rc pushes only for a project the shared push resolver resolves."""

    @pytest.mark.parametrize("via", ["environment", "kanban-cfg"])
    @pytest.mark.parametrize(
        ("shape", "token"),
        [
            ("no-project-cfg", "missing project-cfg"),
            ("no-registry", "missing registration"),
            ("no-dev-tree-path", "missing dev-tree-path"),
        ],
    )
    def test_unresolved_project_ships_locally_without_contacting_a_remote(
        self, tmp_path: pathlib.Path, shape: str, token: str, via: str
    ) -> None:
        case = _ShipGateCase(tmp_path, shape, via)
        run = case.run()

        assert run.returncode == 0, f"{shape}: ship-rc failed\n{_ship_out(run)}"
        assert case.network_calls() == [], f"{shape}: ship-rc made a git network call\n{_ship_out(run)}"
        skips = _gate_skip_lines(_ship_out(run))
        assert (
            len(skips) == 1 and token in skips[0]
        ), f"{shape}: expected one {_PUSH_GATE_SKIP} line naming {token!r}\n{_ship_out(run)}"
        assert skips[0].startswith("[ship-rc] "), skips[0]
        assert f"refs/tags/{_VERSION}" in " ".join(_refs(case.repo)), _ship_out(run)
        assert _refs(case.base / "origin.git") == case.origin_before

    def test_project_registered_under_another_name_is_refused_before_any_git(self, tmp_path: pathlib.Path) -> None:
        case = _ShipGateCase(tmp_path, "not-registered")
        run = case.run()

        assert run.returncode == 1, _ship_out(run)
        assert "project_resolve.not_found" in run.stderr, _ship_out(run)
        assert case.network_calls() == []
        assert f"refs/tags/{_VERSION}" not in " ".join(_refs(case.repo))

    def test_registered_project_without_push_key_still_pushes(self, tmp_path: pathlib.Path) -> None:
        case = _ShipGateCase(tmp_path, "push-default")
        run = case.run()

        assert run.returncode == 0, _ship_out(run)
        calls = [line.split() for line in case.network_calls()]
        assert ["git", "-C", str(case.repo), "push", "origin", "main", f"refs/tags/{_VERSION}"] in calls, calls
        # Step 8 reads the remote RC branch's tip before deleting it (the stub remote reports none).
        assert ["git", "-C", str(case.repo), "ls-remote", "--heads", "origin", f"refs/heads/rc/{_VERSION}"] in calls
        assert _gate_skip_lines(_ship_out(run)) == []
        assert "Push policy" not in run.stdout

    def test_push_to_remote_false_stays_local(self, tmp_path: pathlib.Path) -> None:
        case = _ShipGateCase(tmp_path, "local-only")
        run = case.run()

        assert run.returncode == 0, _ship_out(run)
        assert case.network_calls() == [], _ship_out(run)
        assert _gate_skip_lines(_ship_out(run)) == []
        assert "[ship-rc] Push policy: push_to_remote=false" in run.stdout
        assert f"refs/tags/{_VERSION}" in " ".join(_refs(case.repo))


# ---------------------------------------------------------------------------
# 5. The approval gate
# ---------------------------------------------------------------------------

# The gate of the fixture RC's current open (release-state.md's RC Opened By Task).
_GATE_ID = f"HUMAN-APPROVE-{_VERSION}-002"


def _gate(root: pathlib.Path, state: str) -> pathlib.Path:
    folder = root / "projects" / _PROJECT / "tasks" / _GATE_ID
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text(
        f"# Task\n\n## Task ID\n{_GATE_ID}\n\n## Role\nHUMAN\n\n## RC Open Task\nCM-20260101-000-open\n",
        encoding="utf-8",
    )
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return folder


def _gate_refusal(root: pathlib.Path, state: str) -> tuple[str, str, str]:
    """The refusal cm/release.sh prints for this gate, with ship-rc.sh as the step after approval."""
    from pgai_agent_kanban.cm import approval_gate

    rerun = f"{root}/scripts/ship-rc.sh --project {_PROJECT} --key {_VERSION}"
    return approval_gate.gate_refusal(
        approval_gate.ApprovalGateCheck(gates=[(_GATE_ID, state)]),
        _VERSION,
        f"rc/{_VERSION}",
        "main",
        kanban_root=root,
        project=_PROJECT,
        after_approval=approval_gate.rerun_step(rerun),
    )


class TestShipApprovalGate:
    """ship-rc refuses an RC whose approval gate is not DONE, as cm/release.sh does."""

    @pytest.mark.parametrize("state", ["BACKLOG", "WONT-DO"])
    def test_cli_refuses_until_the_gate_is_done_then_ships(self, tmp_path: pathlib.Path, state: str) -> None:
        from pgai_agent_kanban.lib.error_contract import parse_error_contract

        spec = _SCENARIOS["ship"]
        root, repo = build_sandbox(tmp_path, "ship")
        gate = _gate(root, state)
        before = snapshot(tmp_path, root, repo)

        refused = _run_cli(_SCRIPT, tmp_path, root, repo, spec)
        assert refused.returncode == 1, _ship_out(refused)
        block = parse_error_contract(refused.stderr)
        assert block is not None, _ship_out(refused)
        assert (block["error"], block["message"], block["remedy"]) == _gate_refusal(root, state)
        after = snapshot(tmp_path, root, repo)
        assert (after["refs"], after["origin_refs"], after["head"]) == (
            before["refs"],
            before["origin_refs"],
            before["head"],
        )

        dry = _run_cli(_SCRIPT, tmp_path, root, repo, {"args": [*_default_args(), "--dry-run"]})
        assert dry.returncode == 0, _ship_out(dry)
        assert f"  Approval gate: not DONE ({_GATE_ID}:{state}); a ship would be refused\n" in dry.stdout

        (gate / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
        shipped = _run_cli(_SCRIPT, tmp_path, root, repo, spec)
        assert shipped.returncode == 0, _ship_out(shipped)
        assert f"  Approval gate DONE: {_GATE_ID}\n" in shipped.stdout
        assert f"refs/tags/{_VERSION}" in " ".join(_refs(repo))

    def test_rest_twin_returns_the_same_refusal(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from tests.fixtures.route_cli_parity import build_api_client

        for var in _AMBIENT_NAMES:
            monkeypatch.delenv(var, raising=False)
        for var, value in _GIT_ENV.items():
            monkeypatch.setenv(var, value)
        root, repo = build_sandbox(tmp_path, "ship")
        monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "tmp"))
        _gate(root, "BACKLOG")
        before = snapshot(tmp_path, root, repo)
        client = build_api_client(root)

        response = client.post("/operations/ship-rc", json=_rest_body(_SCENARIOS["ship"]))
        body = response.json()
        assert body["exit_code"] == 1, body
        assert (body["error"], body["message"], body["remedy"]) == _gate_refusal(root, "BACKLOG")
        assert snapshot(tmp_path, root, repo)["refs"] == before["refs"]


_OPEN_VERSION = "v0.5.0"


def _open_another_version(root: pathlib.Path) -> pathlib.Path:
    """Make _OPEN_VERSION the Active RC, leaving <prefix>rc/_VERSION as a leftover branch."""
    state = root / "projects" / _PROJECT / "release-state.md"
    state.write_text(
        _RELEASE_STATE.format(
            active=_OPEN_VERSION, opened_at="2026-01-01T00:00:00+00:00", opened_by="CM-20260101-000-open"
        ),
        encoding="utf-8",
    )
    return state


class TestShipActiveRcGuard:
    """ship-rc refuses a version that is not the Active RC while another one is open."""

    def test_cli_refuses_a_version_that_is_not_the_open_rc_and_changes_nothing(self, tmp_path: pathlib.Path) -> None:
        from pgai_agent_kanban.lib.error_contract import parse_error_contract

        spec = _SCENARIOS["ship"]
        root, repo = build_sandbox(tmp_path, "ship")
        state = _open_another_version(root)
        state_bytes = state.read_bytes()
        before = snapshot(tmp_path, root, repo)

        for args in (_default_args(), [*_default_args(), "--dry-run"]):
            refused = _run_cli(_SCRIPT, tmp_path, root, repo, {"args": args})
            assert refused.returncode == 1, _ship_out(refused)
            block = parse_error_contract(refused.stderr)
            assert block is not None, _ship_out(refused)
            assert block["error"] == "ship_rc.active_rc_mismatch", block
            assert _OPEN_VERSION in block["message"] and _VERSION in block["message"], block
            assert f"--key {_OPEN_VERSION} --dry-run" in block["remedy"], block
            assert state.read_bytes() == state_bytes
            after = snapshot(tmp_path, root, repo)
            assert (after["refs"], after["origin_refs"], after["head"]) == (
                before["refs"],
                before["origin_refs"],
                before["head"],
            )
            assert f"refs/tags/{_VERSION}" not in " ".join(after["refs"])

        state.write_text(state.read_text(encoding="utf-8").replace(_OPEN_VERSION, _VERSION), encoding="utf-8")
        shipped = _run_cli(_SCRIPT, tmp_path, root, repo, spec)
        assert shipped.returncode == 0, _ship_out(shipped)

    def test_help_names_the_refusal_key(self, tmp_path: pathlib.Path) -> None:
        root, repo = build_sandbox(tmp_path, "help")
        shown = _run_cli(_SCRIPT, tmp_path, root, repo, _SCENARIOS["help"])
        assert shown.returncode == 0 and "ship_rc.active_rc_mismatch" in shown.stdout, _ship_out(shown)

    def test_rest_twin_answers_409_with_the_same_refusal(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tests.fixtures.route_cli_parity import build_api_client

        for var in _AMBIENT_NAMES:
            monkeypatch.delenv(var, raising=False)
        for var, value in _GIT_ENV.items():
            monkeypatch.setenv(var, value)
        root, repo = build_sandbox(tmp_path, "ship")
        monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "tmp"))
        state = _open_another_version(root)
        state_bytes = state.read_bytes()
        before = snapshot(tmp_path, root, repo)

        response = build_api_client(root).post("/operations/ship-rc", json=_rest_body(_SCENARIOS["ship"]))
        body = response.json()
        assert response.status_code == 409, body
        assert body["exit_code"] == 1 and body["error"] == "ship_rc.active_rc_mismatch", body
        assert body["message"] and body["remedy"], body
        assert state.read_bytes() == state_bytes
        assert snapshot(tmp_path, root, repo)["refs"] == before["refs"]


def record_golden(work_dir: pathlib.Path, out_file: pathlib.Path | None = None) -> dict:
    """Run every scenario against the script on disk and return (or write) the record.

    Used to capture the golden file; not a test.
    """
    scenarios = {name: run_scenario(work_dir / name, name) for name in sorted(_SCENARIOS)}
    record = {"scenarios": scenarios, "changed": {}}
    if out_file is not None:
        out_file.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return record
