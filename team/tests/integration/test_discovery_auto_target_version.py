"""
test_discovery_auto_target_version.py
=====================================
A requirements file's version is chosen once, by discovery Step 3, under
the repo lock, and written into its ``## Target Version`` before
pm-agent.sh is launched. The version in a ``vX.Y.Z-<slug>.md`` name is the
target: a copy of the release template deposited by intake (placeholder,
empty or absent section) is planned as that version, and the release-close
lookup finds the file by it; a section naming another version is refused
dual-channel and nothing is queued. ``auto`` and ``next-patch`` ask for the
next free patch slot:

  - on a prefixed lane (branch_prefix = ai_) whose dev tree carries a bare
    v1.0.0 reachable from origin/main and ai_v2.5.0 on ai_main, the file
    reads v2.5.1 at the moment PM is launched and the queued PM ticket's
    ## Release Version is v2.5.1 -- even with PGAI_DEV_TREE_PATH pointing
    at another repository;
  - the next free slot is judged by the lane's prefixed tags: an
    unmerged ai_v2.5.1 takes its slot, a bare v2.5.2 from another lane
    does not;
  - a file not already named for the resolved version is renamed to it
    before PM is launched (``<version>-<slug>.md``, or
    ``<version>-<whole stem in lower case>.md`` for a name carrying none),
    the PM ticket names the new path, and the release close finds it; the
    rename never replaces another file;
  - a resolved version above a max_* ceiling is skipped with the ceiling
    rejection log line, the file keeps its sentinel and PM is not launched;
  - a failed PM launch gives the file its first name and its sentinel back
    for the retry;
  - pm-agent.sh run by hand reads the file the same way: an empty, absent
    or placeholder section is planned as the version in the name and that
    version is written into the section; ``auto`` is refused naming
    ``--auto``; another dotted version is refused as a mismatch and nothing
    is written; an explicit version written inline
    (``## Target Version: v2.5.1``) is carried into the ticket.

A dotted section written without the ``v`` (``0.2.0``) is written back as
``v0.2.0`` by discovery before PM is queued. The materializer command
pm-agent.sh prints into the PM ticket runs as printed, with ``--dry-run``,
under a kanban root whose path holds a space.

Discovery launches ``$TEAM_ROOT/scripts/pm-agent.sh``; the fixture root's
copy is a two-line wrapper that snapshots the requirements file and then
execs this tree's real pm-agent.sh, so the ticket is written by the real
script into the throwaway root.
"""

from __future__ import annotations

import json
import pathlib
import shlex
import subprocess

import pytest

from pgai_agent_kanban.cm import ship
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.md_fields import field_value
from pgai_agent_kanban.ops import write as ops_write
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_LIB = _TEAM_DIR / "scripts" / "lib"
_PM_AGENT = _TEAM_DIR / "scripts" / "pm-agent.sh"
_PROJECT = "project-a"
_REQ_NAME = "v2.5.1-auto-feature.md"
_RELEASE_TEMPLATE = _TEAM_DIR / "templates" / "project" / "release" / "REQUIREMENTS-TEMPLATE.md"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _git(repo: pathlib.Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=build_scrubbed_env(
            home_dir=repo.parent / "githome",
            extra_env={
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.com",
            },
        ),
    )
    return result.stdout.strip()


def _commit(repo: pathlib.Path, content: str) -> None:
    (repo / "file").write_text(content, encoding="utf-8")
    _git(repo, "add", "file")
    _git(repo, "commit", "-qm", content)


def _lane_repo(base: pathlib.Path) -> pathlib.Path:
    """A dev tree whose bare v1.0.0 is reachable from origin/main and whose
    prefixed lane released ai_v2.5.0 on ai_main."""
    repo = base / "lane-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "one")
    _git(repo, "tag", "v1.0.0")
    _git(repo, "update-ref", "refs/remotes/origin/main", _git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-qb", "ai_main")
    _commit(repo, "two")
    _git(repo, "tag", "ai_v2.5.0")
    return repo


def _decoy_repo(base: pathlib.Path) -> pathlib.Path:
    """Another repository, the kind the global PGAI_DEV_TREE_PATH names."""
    repo = base / "decoy-repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "decoy")
    _git(repo, "tag", "v9.0.0")
    return repo


def _project(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT


def _configure(root: pathlib.Path, repo: pathlib.Path, max_major: int = 9) -> None:
    cfg = _project(root) / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    text = text.replace("dev_tree_path = /dev/null", f"dev_tree_path = {repo}\nbranch_prefix = ai_")
    text = text.replace("max_major = 0", f"max_major = {max_major}")
    cfg.write_text(text, encoding="utf-8")


def _requirements(root: pathlib.Path, target_block: str, name: str = _REQ_NAME) -> pathlib.Path:
    req_dir = _project(root) / "requirements"
    req_dir.mkdir(parents=True, exist_ok=True)
    path = req_dir / name
    path.write_text(
        "# Requirements: auto feature\n\n## Status\nopen\n\n"
        f"{target_block}"
        "## Workflow Type\n\nrelease\n\n## Summary\nAdd the feature.\n",
        encoding="utf-8",
    )
    return path


def _install_pm_wrapper(root: pathlib.Path, snapshot: pathlib.Path) -> None:
    scripts = root / "scripts"
    scripts.mkdir(exist_ok=True)
    wrapper = scripts / "pm-agent.sh"
    wrapper.write_text(f'#!/usr/bin/env bash\ncp "$1" "{snapshot}"\nexec "{_PM_AGENT}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)


def _env(root: pathlib.Path, tmp_path: pathlib.Path, decoy: pathlib.Path) -> dict:
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            "PGAI_PROJECT_NAME": _PROJECT,
            "PGAI_GIT_LOCAL_ONLY": "1",
            "PGAI_DEV_TREE_PATH": str(decoy),
        },
    )


def _run_discovery(root: pathlib.Path, tmp_path: pathlib.Path, decoy: pathlib.Path):
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB}/ini_parser.sh"\n'
        f'source "{_LIB}/temp.sh"\n'
        f'source "{_LIB}/semver.sh"\n'
        f'source "{_LIB}/project_paths.sh"\n'
        f'source "{_LIB}/discovery.sh"\n'
        f'discovery_run_pipeline "{_PROJECT}"\n'
        'echo "DISCOVERY_STATUS=${DISCOVERY_LAST_STATUS}"\n'
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        cwd=str(root),
        env=_env(root, tmp_path, decoy),
        timeout=180,
    )


def _pm_tickets(root: pathlib.Path) -> list:
    tasks = _project(root) / "tasks"
    return sorted(d for d in tasks.iterdir() if d.is_dir() and d.name.startswith("PM-"))


def _pm_backlog_entries(root: pathlib.Path) -> list:
    backlog = _project(root) / "tasks" / "queues" / "pm_backlog.md"
    return [l for l in backlog.read_text(encoding="utf-8").splitlines() if l.lstrip().startswith("- [")]


@pytest.fixture
def lane(two_project_root, tmp_path):
    """(root, decoy, snapshot) for a prefixed lane wired to the real pm-agent.sh."""
    repos = tmp_path / "repos"
    repos.mkdir()
    repo = _lane_repo(repos)
    decoy = _decoy_repo(repos)
    _configure(two_project_root, repo)
    snapshot = tmp_path / "launch-snapshot.md"
    _install_pm_wrapper(two_project_root, snapshot)
    return two_project_root, repo, decoy, snapshot


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target_block",
    [
        "## Target Version\n\nauto\n\n",
        "## Target Version\nnext-patch\n\n",
    ],
    ids=["auto", "next-patch"],
)
def test_auto_version_is_written_before_pm_and_carried_into_the_ticket(lane, tmp_path, target_block):
    root, _repo, decoy, snapshot = lane
    req = _requirements(root, target_block)

    result = _run_discovery(root, tmp_path, decoy)

    assert result.returncode == 0, result.stderr
    assert "DISCOVERY_STATUS=produced_work" in result.stdout, result.stderr
    assert snapshot.is_file(), f"PM was never launched:\n{result.stderr}"
    assert (
        field_value(snapshot.read_text(encoding="utf-8"), "Target Version") == "v2.5.1"
    ), "the requirements file must carry the resolved version at the moment PM is launched"
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "v2.5.1"
    tickets = _pm_tickets(root)
    assert len(tickets) == 1, tickets
    readme = (tickets[0] / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v2.5.1", readme


def test_next_slot_is_judged_by_the_lanes_prefixed_tags(lane, tmp_path):
    root, repo, decoy, snapshot = lane
    _git(repo, "checkout", "-qb", "side", "main")
    _commit(repo, "side")
    _git(repo, "tag", "ai_v2.5.1")  # this lane's tag, not merged into ai_main: slot taken
    _git(repo, "tag", "v2.5.2")  # another lane's bare tag: not this lane's slot
    _git(repo, "checkout", "-q", "ai_main")
    req = _requirements(root, "## Target Version\n\nauto\n\n")

    result = _run_discovery(root, tmp_path, decoy)

    assert result.returncode == 0, result.stderr
    renamed = req.parent / "v2.5.2-auto-feature.md"
    assert not req.exists(), result.stderr
    assert field_value(renamed.read_text(encoding="utf-8"), "Target Version") == "v2.5.2", result.stderr


@pytest.mark.parametrize(
    "first_name, renamed_name",
    [
        ("v2.9.0-asks-next.md", "v2.5.1-asks-next.md"),
        ("BUG-0042-Asks-Next.md", "v2.5.1-bug-0042-asks-next.md"),
    ],
    ids=["another-version", "no-version"],
)
def test_an_auto_file_is_renamed_to_the_version_it_resolved_before_pm(lane, tmp_path, first_name, renamed_name):
    root, _repo, decoy, snapshot = lane
    req = _requirements(root, "## Target Version\nauto\n\n", name=first_name)
    renamed = req.parent / renamed_name

    result = _run_discovery(root, tmp_path, decoy)

    assert "DISCOVERY_STATUS=produced_work" in result.stdout, result.stderr
    assert not req.exists(), sorted(p.name for p in req.parent.iterdir())
    text = renamed.read_text(encoding="utf-8")
    assert field_value(text, "Target Version") == "v2.5.1", text
    assert field_value(text, "Status") == "running", text
    assert field_value(snapshot.read_text(encoding="utf-8"), "Target Version") == "v2.5.1"
    [ticket] = _pm_tickets(root)
    readme = (ticket / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v2.5.1", readme
    assert str(renamed) in readme and str(req) not in readme, readme
    assert ship._release_bundle_file(req.parent, "v2.5.1") == renamed


def test_the_rename_never_replaces_another_file(lane, tmp_path):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, "## Target Version\nauto\n\n", name="v2.9.0-asks-next.md")
    taken = req.parent / "v2.5.1-asks-next.md"
    taken.write_text("another requirement\n", encoding="utf-8")
    script = (
        f'source "{_LIB}/ini_parser.sh"; source "{_LIB}/temp.sh"; source "{_LIB}/semver.sh"\n'
        f'source "{_LIB}/project_paths.sh"; source "{_LIB}/discovery.sh"\n'
        f'_disc_rename_requirements_file "{_PROJECT}" "{req}" "{taken}"\n'
    )

    env = _env(root, tmp_path, decoy)
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=str(root), env=env, timeout=60)

    assert result.returncode == 1, result.stderr
    refusal = parse_error_contract(result.stderr[result.stderr.find("error:") :])
    assert refusal is not None, result.stderr
    assert refusal["error"] == "discovery.requirements-rename-failed"
    assert "already exists" in refusal["message"], refusal["message"]
    assert taken.read_text(encoding="utf-8") == "another requirement\n"
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "auto"


def test_auto_version_above_the_ceiling_is_skipped_with_the_rejection_line(lane, tmp_path):
    root, _repo, decoy, snapshot = lane
    cfg = _project(root) / "project.cfg"  # lower the major ceiling below the resolved 2
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("max_major = 9", "max_major = 1"), encoding="utf-8")
    req = _requirements(root, "## Target Version\n\nauto\n\n")

    result = _run_discovery(root, tmp_path, decoy)

    assert result.returncode == 0, result.stderr
    assert "PM not queued for v2.5.1: major version 2 exceeds max_major=1" in result.stderr, result.stderr
    assert "DISCOVERY_STATUS=idle" in result.stdout
    assert not snapshot.exists(), "PM must not be launched for a ceiling-blocked version"
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "auto"
    assert _pm_tickets(root) == []


def test_a_failed_pm_launch_gives_an_auto_file_its_sentinel_back(lane, tmp_path):
    root, _repo, decoy, _snapshot = lane
    wrapper = root / "scripts" / "pm-agent.sh"
    wrapper.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    req = _requirements(root, "## Target Version\n\nauto\n\n", name="v2.9.0-asks-next.md")

    result = _run_discovery(root, tmp_path, decoy)

    assert "resolved to v2.5.1" in result.stderr, result.stderr
    assert "ERROR pm-agent failed" in result.stderr, result.stderr
    text = req.read_text(encoding="utf-8")
    assert field_value(text, "Target Version") == "auto", text
    assert field_value(text, "Status") == "open", text


# ---------------------------------------------------------------------------
# The version in the file name is the target version
# ---------------------------------------------------------------------------


def _deposit_template(root: pathlib.Path, tmp_path: pathlib.Path, name: str, target: str | None) -> pathlib.Path:
    """Copy the release template to *name* (Target Version set to *target*; None: as shipped) and intake it."""
    staged = tmp_path / "staging" / name
    staged.parent.mkdir(parents=True, exist_ok=True)
    text = _RELEASE_TEMPLATE.read_text(encoding="utf-8")
    if target is not None:
        text = text.replace("## Target Version\nvX.Y.Z\n", f"## Target Version\n{target}\n", 1)
    staged.write_text(text, encoding="utf-8")
    (_project(root) / "requirements").mkdir(parents=True, exist_ok=True)
    return ops_write.deposit_intake(OpsContext(kanban_root=root), _PROJECT, staged)


@pytest.mark.parametrize("target", [None, ""], ids=["template-placeholder", "empty"])
def test_a_template_copy_is_planned_as_the_version_in_its_name(lane, tmp_path, target):
    root, _repo, decoy, snapshot = lane
    req = _deposit_template(root, tmp_path, "v2.7.0-big-feature.md", target)

    result = _run_discovery(root, tmp_path, decoy)

    assert result.returncode == 0, result.stderr
    assert "DISCOVERY_STATUS=produced_work" in result.stdout, result.stderr
    assert "auto-sentinel" not in result.stderr, result.stderr
    assert field_value(snapshot.read_text(encoding="utf-8"), "Target Version") == "v2.7.0"
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "v2.7.0"
    tickets = _pm_tickets(root)
    assert len(tickets) == 1, tickets
    readme = (tickets[0] / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v2.7.0", readme
    # The release close finds the file by the version it ships, so its ## Status reaches done.
    assert ship._release_bundle_file(req.parent, "v2.7.0") == req


def test_an_absent_section_is_planned_as_the_version_in_the_name(lane, tmp_path):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, "", name="v2.7.0-no-section.md")

    result = _run_discovery(root, tmp_path, decoy)

    assert "DISCOVERY_STATUS=produced_work" in result.stdout, result.stderr
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "v2.7.0"


def test_a_section_naming_another_version_is_refused_and_nothing_is_queued(lane, tmp_path):
    root, _repo, decoy, snapshot = lane
    req = _requirements(root, "## Target Version\nv2.8.0\n\n", name="v2.7.0-big-feature.md")
    before = req.read_bytes()

    result = _run_discovery(root, tmp_path, decoy)

    assert result.returncode == 0, result.stderr
    assert "DISCOVERY_STATUS=idle" in result.stdout, result.stderr
    refusal = parse_error_contract(result.stderr[result.stderr.find("error:") :])
    assert refusal is not None, result.stderr
    assert refusal["error"] == "requirements.target_version_mismatch"
    assert "v2.8.0" in refusal["message"] and "v2.7.0" in refusal["message"], refusal["message"]
    assert shlex.join(["mv", str(req), str(req.parent / "v2.8.0-big-feature.md")]) in refusal["remedy"]
    assert not snapshot.exists(), "PM must not be launched for a version mismatch"
    assert req.read_bytes() == before
    assert _pm_tickets(root) == []


# ---------------------------------------------------------------------------
# pm-agent.sh by hand
# ---------------------------------------------------------------------------


def _run_pm_agent(root: pathlib.Path, tmp_path: pathlib.Path, decoy: pathlib.Path, req: pathlib.Path):
    return subprocess.run(
        [str(_PM_AGENT), str(req), "--project", _PROJECT],
        capture_output=True,
        text=True,
        cwd=str(root),
        env=_env(root, tmp_path, decoy),
        timeout=180,
    )


@pytest.mark.parametrize(
    "target_block",
    [
        "## Target Version\n\nauto\n\n",
    ],
    ids=["auto"],
)
def test_manual_pm_agent_refuses_a_sentinel_and_queues_nothing(lane, tmp_path, target_block):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, target_block)

    result = _run_pm_agent(root, tmp_path, decoy, req)

    assert result.returncode != 0, result.stdout + result.stderr
    refusal = parse_error_contract(result.stderr[result.stderr.find("error:") :])
    assert refusal is not None, result.stderr
    assert refusal["error"] == "pm-agent.target-version-not-explicit"
    assert "--auto --project project-a" in refusal["remedy"]
    assert "<" not in refusal["remedy"]
    assert _pm_tickets(root) == []
    assert _pm_backlog_entries(root) == []


def test_manual_pm_agent_carries_an_inline_explicit_version(lane, tmp_path):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, "## Target Version: v2.5.1\n\n")

    result = _run_pm_agent(root, tmp_path, decoy, req)

    assert result.returncode == 0, result.stdout + result.stderr
    tickets = _pm_tickets(root)
    assert len(tickets) == 1, tickets
    readme = (tickets[0] / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v2.5.1", readme


@pytest.mark.parametrize(
    "target_block",
    ["## Target Version\n\n", "", "## Target Version\nvX.Y.Z\n\n"],
    ids=["empty", "absent", "template-placeholder"],
)
def test_manual_pm_agent_takes_the_version_in_the_file_name(lane, tmp_path, target_block):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, target_block, name="v0.3.0-x.md")

    result = _run_pm_agent(root, tmp_path, decoy, req)

    assert result.returncode == 0, result.stdout + result.stderr
    tickets = _pm_tickets(root)
    assert len(tickets) == 1, tickets
    readme = (tickets[0] / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v0.3.0", readme
    assert field_value(req.read_text(encoding="utf-8"), "Target Version") == "v0.3.0"


def test_manual_pm_agent_refuses_a_section_naming_another_version(lane, tmp_path):
    root, _repo, decoy, _snapshot = lane
    req = _requirements(root, "## Target Version\nv0.4.0\n\n", name="v0.3.0-x.md")
    before = req.read_bytes()

    result = _run_pm_agent(root, tmp_path, decoy, req)

    assert result.returncode != 0, result.stdout + result.stderr
    refusal = parse_error_contract(result.stderr[result.stderr.find("error:") :])
    assert refusal is not None, result.stderr
    assert refusal["error"] == "requirements.target_version_mismatch"
    assert "v0.4.0" in refusal["message"] and "v0.3.0" in refusal["message"], refusal["message"]
    assert shlex.join(["mv", str(req), str(req.parent / "v0.4.0-x.md")]) in refusal["remedy"]
    assert req.read_bytes() == before
    assert _pm_tickets(root) == []
    assert _pm_backlog_entries(root) == []


# ---------------------------------------------------------------------------
# The PM ticket's materializer command
# ---------------------------------------------------------------------------


def _materializer_line(readme: str) -> str:
    [line] = [l.strip() for l in readme.splitlines() if l.strip().startswith("python3 ") and "pm_materialize.py" in l]
    return line


def _dry_run_printed_materializer(root: pathlib.Path, tmp_path: pathlib.Path, ticket: pathlib.Path, target: str):
    """Run the ticket README's materializer line, as printed, with --dry-run on a one-ticket plan for *target*."""
    (root / "pm-agent").symlink_to(_TEAM_DIR / "pm-agent", target_is_directory=True)
    plan = {
        "project_name": _PROJECT,
        "workflow_type": "release",
        "target_version": target,
        "test_required": "false",
        "human_approval_required": "auto",
        "tasks": [
            {
                "sequence": 1,
                "slug": "the-change",
                "title": "Make the change",
                "role": "CODER",
                "working_directory": "/dev/null",
                "git_repo": "none",
                "source_branch": "none",
                "goal": "Make the change.",
                "inputs": [],
                "context_paths": [],
                "required_output": "The change.",
                "constraints": [],
                "acceptance_criteria": ["It works."],
                "depends_on": [],
                "notes": "",
            }
        ],
    }
    (ticket / "artifacts").mkdir(exist_ok=True)
    (ticket / "artifacts" / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    line = _materializer_line((ticket / "README.md").read_text(encoding="utf-8"))
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            "PGAI_DEFERRED_BUGS": "false",
            "TASK_DIR": str(ticket),
        },
    )
    return line, subprocess.run(
        ["bash", "-c", f"{line} --dry-run"],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        env=env,
        timeout=180,
    )


def test_discovery_writes_a_target_version_without_the_v_back_in_the_v_form(two_project_root, tmp_path):
    root = two_project_root
    snapshot = tmp_path / "launch-snapshot.md"
    _install_pm_wrapper(root, snapshot)
    novee = _requirements(root, "## Target Version\n0.2.0\n\n", name="v0.2.0-novee.md")
    canonical = _requirements(root, "## Target Version\nv0.3.0\n\n", name="v0.3.0-canonical.md")
    canonical_before = canonical.read_bytes()

    result = _run_discovery(root, tmp_path, tmp_path / "no-dev-tree")

    assert "DISCOVERY_STATUS=produced_work" in result.stdout, result.stderr
    assert field_value(snapshot.read_text(encoding="utf-8"), "Target Version") == "v0.2.0"
    assert field_value(novee.read_text(encoding="utf-8"), "Target Version") == "v0.2.0"
    assert canonical.read_bytes() == canonical_before, "a file already in the v form is not rewritten"
    [ticket] = _pm_tickets(root)
    readme = (ticket / "README.md").read_text(encoding="utf-8")
    assert field_value(readme, "Release Version") == "v0.2.0", readme

    _line, dry_run = _dry_run_printed_materializer(
        root, tmp_path, ticket, field_value(novee.read_text(encoding="utf-8"), "Target Version")
    )

    assert dry_run.returncode == 0, dry_run.stdout + dry_run.stderr
    assert "open-rc-0-2-0" in dry_run.stdout, dry_run.stdout


@pytest.mark.parametrize("root_dir", [("sp ace", "my root"), ("plain", "root")], ids=["space", "no-space"])
def test_the_printed_materializer_command_runs_as_printed(tmp_path, root_dir):
    root = build_two_project_root(tmp_path / root_dir[0], root_dir[1])
    req = _requirements(root, "## Target Version\nv0.3.0\n\n", name="v0.3.0-x.md")

    queued = _run_pm_agent(root, tmp_path, tmp_path / "no-dev-tree", req)
    assert queued.returncode == 0, queued.stdout + queued.stderr
    [ticket] = _pm_tickets(root)

    line, dry_run = _dry_run_printed_materializer(root, tmp_path, ticket, "v0.3.0")

    assert dry_run.returncode == 0, f"{line}\n{dry_run.stdout}{dry_run.stderr}"
    assert "open-rc-0-3-0" in dry_run.stdout, dry_run.stdout
    if " " not in str(root):
        assert line == (
            "python3 $PGAI_AGENT_KANBAN_ROOT_PATH/pm-agent/pm_materialize.py "
            f"--team-root {_project(root)} --requirements-path {req} ${{TASK_DIR}}/artifacts/plan.json"
        )
