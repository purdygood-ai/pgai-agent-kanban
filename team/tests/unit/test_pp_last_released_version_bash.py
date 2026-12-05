"""
test_pp_last_released_version_bash.py
======================================
Behavioral unit tests for the pp_last_released_version function in
team/scripts/lib/project_paths.sh.

Fixtures exercised:
  (a)  Prefixed project with real tags, no release-state record — resolver
       returns the highest tag stripped of its prefix (not the sentinel).
       A stale v0.9.0 requirement would be REJECTED by the acceptance check.
  (a') Unprefixed project with real tags — resolver returns the bare semver.
  (b)  Tagless repo — resolver returns v0.0.0 sentinel; principle-9 first-doc
       behavior is preserved for genuinely fresh repos.
  (c)  release-state.md has a shipped record — state wins unchanged (no
       regression from changing the tag-scan fallback path).
  (d)  Git repo with no tag matching the branch prefix — release-state.md
       ``## Last Released`` is the answer when it is a valid vX.Y.Z; with the
       file absent, the heading absent, or the value ``none``, the v0.0.0
       sentinel. A matching tag still wins over a state value.
  (e)  The fetch in the wake's own pass (PGAI_WAKE_OWN_PASS, an unexported
       shell variable the wake sets around PM discovery): only a --minting
       lookup fetches, unless FETCH_EVERY_PASS=true; outside that pass every
       lookup fetches as it always has. A wake-pass fetch whose remote never
       answers is given up after REMOTE_TIMEOUT_SECONDS with one log line and
       the version still resolves from local tags; outside the pass the same
       slow fetch is not given up.
  (f)  A release tag on local main that never reached the remote (the remote,
       a bare repository under tmp_path, holds ai_v1.2.0; local ai_main carries
       ai_v1.3.0) is the answer, with push_to_remote true and false: the higher
       of the remote-tracking and local main floors wins. With the remote
       level with or ahead of local main the remote floor is the answer.

These tests use the bash harness with synthetic git repos in tmp_path so they
never touch the live kanban root or any real dev tree.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.unit.shell_harness import run_bash
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.git_network_stub import install_git_network_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.unpushed_release_tree import UNPUSHED_RELEASE, build_unpushed_release_tree, git as _tree_git


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="pp-last-released-version-bash")


_LIB = "scripts/lib/project_paths.sh"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_project_cfg(
    proj_dir: pathlib.Path,
    dev_tree: pathlib.Path,
    branch_prefix: str = "",
) -> None:
    """Write a minimal project.cfg pointing at the given dev_tree."""
    lines = ["[project]\n", f"project_name={proj_dir.name}\n", f"dev_tree_path={dev_tree}\n"]
    if branch_prefix:
        lines.append(f"branch_prefix={branch_prefix}\n")
    (proj_dir / "project.cfg").write_text("".join(lines), encoding="utf-8")


def _git(repo: pathlib.Path, *args: str) -> str:
    """Run a git command inside repo and return stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_git_repo(repo: pathlib.Path) -> None:
    """Initialise a bare git repo with an initial commit (no remote)."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("test\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")


def _make_tag(repo: pathlib.Path, tag: str) -> None:
    """Create an annotated tag on HEAD of repo."""
    _git(repo, "tag", "-a", tag, "-m", f"release {tag}")


def _ensure_branch(repo: pathlib.Path, branch: str) -> None:
    """Create or reset a local branch pointing at HEAD.

    When the target branch already exists and is currently checked out (or HEAD
    is detached), this is a no-op: the branch already points at HEAD, and
    ``git branch -f`` would fail with "cannot force update the branch used by
    worktree".  Using ``git rev-parse --verify`` (plumbing) to detect existence
    and ``git symbolic-ref`` to detect the current branch avoids parsing
    porcelain output and handles both cases cleanly.
    """
    ref = f"refs/heads/{branch}"
    branch_exists = (
        subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", ref],
            capture_output=True,
        ).returncode
        == 0
    )

    if branch_exists:
        # Determine which branch HEAD currently points at (empty when detached).
        head_ref = subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "--quiet", "HEAD"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        # When HEAD is on this branch (checked out) or detached, the branch
        # already points at HEAD — no action needed.
        if head_ref == ref or not head_ref:
            return
        # Branch exists but is not checked out; force-reset it to HEAD.
        _git(repo, "branch", "-f", branch)
    else:
        _git(repo, "branch", branch)


def _run(
    tmp_path: pathlib.Path,
    kanban_root: pathlib.Path,
    func_call: str,
    **extra_kv: str,
) -> object:
    """Source project_paths.sh and run func_call with KANBAN_ROOT pointing at kanban_root."""
    env = {"KANBAN_ROOT": str(kanban_root)}
    env.update(extra_kv)
    return run_bash(tmp_path, f"source {_LIB} && {func_call}", extra_env=env)


# ---------------------------------------------------------------------------
# Fixture (a) — prefixed project with tags, no shipped release-state record
# ---------------------------------------------------------------------------


def test_prefixed_project_returns_highest_tag_not_sentinel(
    tmp_path: pathlib.Path,
) -> None:
    """(a) Prefixed project with ai_v1.2.0 as newest tag returns v1.2.0, not v0.0.0."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    # Build a synthetic git repo with prefixed release tags.
    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "ai_v1.0.0")

    # Add another commit and the newer tag.
    (dev_tree / "file.txt").write_text("change\n", encoding="utf-8")
    _git(dev_tree, "add", ".")
    _git(dev_tree, "commit", "-m", "bump")
    _make_tag(dev_tree, "ai_v1.2.0")

    # Ensure ai_main branch exists pointing at HEAD (Tier 2 lookup).
    _ensure_branch(dev_tree, "ai_main")

    # Set up kanban with a project pointing at this dev tree.
    proj_dir = kanban_root / "projects" / "myproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")

    result = _run(tmp_path, kanban_root, "pp_last_released_version myproject")
    assert result.returncode == 0
    assert result.stdout.strip() == "v1.2.0"


def test_prefixed_project_rejects_stale_version_requirement(
    tmp_path: pathlib.Path,
) -> None:
    """(a) With floor v1.2.0, a v0.9.0 requirement does NOT satisfy semver_gt floor."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "ai_v1.2.0")
    _ensure_branch(dev_tree, "ai_main")

    proj_dir = kanban_root / "projects" / "myproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")

    # Check that v0.9.0 is NOT greater than v1.2.0 (semver_gt v0.9.0 v1.2.0 -> false).
    result = run_bash(
        tmp_path,
        f"source scripts/lib/semver.sh && "
        f"source {_LIB} && "
        f"KANBAN_ROOT={kanban_root} "
        f"floor=$(pp_last_released_version myproject) && "
        f'if semver_gt v0.9.0 "$floor"; then echo ACCEPTED; else echo REJECTED; fi',
        extra_env={"KANBAN_ROOT": str(kanban_root)},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "REJECTED", f"v0.9.0 should be REJECTED when floor is {result.stdout.strip()!r}"


# ---------------------------------------------------------------------------
# Fixture (a') — unprefixed project with real tags
# ---------------------------------------------------------------------------


def test_unprefixed_project_returns_highest_tag(
    tmp_path: pathlib.Path,
) -> None:
    """(a') Unprefixed project with v1.0.0 returns v1.0.0."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "v0.9.0")

    (dev_tree / "file.txt").write_text("change\n", encoding="utf-8")
    _git(dev_tree, "add", ".")
    _git(dev_tree, "commit", "-m", "bump")
    _make_tag(dev_tree, "v1.0.0")

    # Ensure a local main branch for the Tier 2 lookup.
    _ensure_branch(dev_tree, "main")

    proj_dir = kanban_root / "projects" / "plainproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="")

    result = _run(tmp_path, kanban_root, "pp_last_released_version plainproject")
    assert result.returncode == 0
    assert result.stdout.strip() == "v1.0.0"


def test_unprefixed_project_ignores_prefixed_tags(
    tmp_path: pathlib.Path,
) -> None:
    """(a') Unprefixed project ignores tags that carry a prefix like ai_v2.0.0."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "v1.0.0")

    (dev_tree / "file.txt").write_text("change\n", encoding="utf-8")
    _git(dev_tree, "add", ".")
    _git(dev_tree, "commit", "-m", "bump")
    # Tag from a different lane (should be excluded when prefix is empty).
    _make_tag(dev_tree, "ai_v2.0.0")

    _ensure_branch(dev_tree, "main")

    proj_dir = kanban_root / "projects" / "plainproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="")

    result = _run(tmp_path, kanban_root, "pp_last_released_version plainproject")
    assert result.returncode == 0
    assert result.stdout.strip() == "v1.0.0"


# ---------------------------------------------------------------------------
# Fixture (b) — tagless repo returns v0.0.0 sentinel
# ---------------------------------------------------------------------------


def test_tagless_repo_returns_sentinel(
    tmp_path: pathlib.Path,
) -> None:
    """(b) Repo with no release tags returns v0.0.0 sentinel (principle-9 guard)."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    # No tags — genuinely fresh.
    _ensure_branch(dev_tree, "ai_main")

    proj_dir = kanban_root / "projects" / "freshproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")

    result = _run(tmp_path, kanban_root, "pp_last_released_version freshproject")
    assert result.returncode == 0
    assert (
        result.stdout.strip() == "v0.0.0"
    ), "tagless repo must return sentinel so first-doc-declares principle is preserved"


def test_tagless_unprefixed_repo_returns_sentinel(
    tmp_path: pathlib.Path,
) -> None:
    """(b) Tagless unprefixed repo also returns v0.0.0 sentinel."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _ensure_branch(dev_tree, "main")

    proj_dir = kanban_root / "projects" / "plainfresh"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="")

    result = _run(tmp_path, kanban_root, "pp_last_released_version plainfresh")
    assert result.returncode == 0
    assert result.stdout.strip() == "v0.0.0"


# ---------------------------------------------------------------------------
# Fixture (c) — release-state.md shipped record present, state wins
# ---------------------------------------------------------------------------


def test_release_state_shipped_record_returned_for_no_git_project(
    tmp_path: pathlib.Path,
) -> None:
    """(c) No dev_tree in config — release-state.md Last Released is the source."""
    kanban_root = tmp_path / "kanban"

    proj_dir = kanban_root / "projects" / "docproject"
    proj_dir.mkdir(parents=True)
    # project.cfg without dev_tree_path — document-workflow project.
    (proj_dir / "project.cfg").write_text(
        "[project]\nproject_name=docproject\n",
        encoding="utf-8",
    )
    (proj_dir / "release-state.md").write_text(
        "## Active RC\nnone\n\n## Last Released\nv2.3.4\n",
        encoding="utf-8",
    )

    result = _run(tmp_path, kanban_root, "pp_last_released_version docproject")
    assert result.returncode == 0
    assert result.stdout.strip() == "v2.3.4"


def test_git_project_with_tags_ignores_release_state(
    tmp_path: pathlib.Path,
) -> None:
    """(c) For a git project, the tag scan is authoritative even when release-state exists."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "ai_v1.5.0")
    _ensure_branch(dev_tree, "ai_main")

    proj_dir = kanban_root / "projects" / "gitproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")
    # release-state.md exists but has no Last Released field (simulates re-registered project).
    (proj_dir / "release-state.md").write_text(
        "## Active RC\nnone\n\n## RC Opened At\nnone\n",
        encoding="utf-8",
    )

    result = _run(tmp_path, kanban_root, "pp_last_released_version gitproject")
    assert result.returncode == 0
    assert (
        result.stdout.strip() == "v1.5.0"
    ), "git project must use tag scan even when release-state has no Last Released"


def test_tags_sorted_by_semver_not_lexicographically(
    tmp_path: pathlib.Path,
) -> None:
    """Tags are sorted by semantic version, so ai_v1.10.0 beats ai_v1.9.0."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "ai_v1.2.0")

    (dev_tree / "f1.txt").write_text("x\n", encoding="utf-8")
    _git(dev_tree, "add", ".")
    _git(dev_tree, "commit", "-m", "bump")
    _make_tag(dev_tree, "ai_v1.9.0")

    (dev_tree / "f2.txt").write_text("y\n", encoding="utf-8")
    _git(dev_tree, "add", ".")
    _git(dev_tree, "commit", "-m", "bump2")
    _make_tag(dev_tree, "ai_v1.10.0")

    _ensure_branch(dev_tree, "ai_main")

    proj_dir = kanban_root / "projects" / "semverproject"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")

    result = _run(tmp_path, kanban_root, "pp_last_released_version semverproject")
    assert result.returncode == 0
    assert result.stdout.strip() == "v1.10.0", "v1.10.0 must win over v1.9.0 in semver sort (not lexicographic)"


# ---------------------------------------------------------------------------
# Fixture (d) — git repo with no matching tag: release-state.md is the fallback
# ---------------------------------------------------------------------------

_STATE_LAST_RELEASED = "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## Last Released\n{}\n"
_STATE_NO_LAST_RELEASED = "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n"


def _untagged_git_project(tmp_path: pathlib.Path, state_text: str | None) -> pathlib.Path:
    """A prefixed git project whose repo holds no ai_v* tag; returns the kanban root.

    The repo carries a bare v9.9.9 tag so the fixture proves tags of another
    prefix are not a match. *state_text*, when given, is written as the
    project's release-state.md.
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "v9.9.9")
    _ensure_branch(dev_tree, "ai_main")
    proj_dir = kanban_root / "projects" / "untagged"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree, branch_prefix="ai_")
    if state_text is not None:
        (proj_dir / "release-state.md").write_text(state_text, encoding="utf-8")
    return kanban_root


def test_git_project_without_matching_tag_reads_release_state(tmp_path: pathlib.Path) -> None:
    """(d) No ai_v* tag anywhere, ## Last Released v3.5.0 — the resolver echoes v3.5.0."""
    kanban_root = _untagged_git_project(tmp_path, _STATE_LAST_RELEASED.format("v3.5.0"))

    result = _run(tmp_path, kanban_root, "pp_last_released_version untagged", PGAI_GIT_LOCAL_ONLY="1")
    assert result.returncode == 0
    assert result.stdout.strip() == "v3.5.0", result.stderr


@pytest.mark.parametrize(
    "state_text",
    [
        pytest.param(None, id="file-absent"),
        pytest.param(_STATE_NO_LAST_RELEASED, id="heading-absent"),
        pytest.param(_STATE_LAST_RELEASED.format("none"), id="value-none"),
        pytest.param(_STATE_LAST_RELEASED.format("3.5.0"), id="value-not-vXYZ"),
    ],
)
def test_git_project_without_matching_tag_or_state_value_returns_sentinel(
    tmp_path: pathlib.Path, state_text: str | None
) -> None:
    """(d) No ai_v* tag and no valid ## Last Released value — the v0.0.0 sentinel."""
    kanban_root = _untagged_git_project(tmp_path, state_text)

    result = _run(tmp_path, kanban_root, "pp_last_released_version untagged", PGAI_GIT_LOCAL_ONLY="1")
    assert result.returncode == 0
    assert result.stdout.strip() == "v0.0.0", result.stderr


def test_matching_tag_wins_over_release_state_value(tmp_path: pathlib.Path) -> None:
    """(d) A matching tag is the answer even when ## Last Released names another version."""
    kanban_root = _untagged_git_project(tmp_path, _STATE_LAST_RELEASED.format("v3.5.0"))
    _make_tag(tmp_path / "dev", "ai_v1.5.0")

    result = _run(tmp_path, kanban_root, "pp_last_released_version untagged", PGAI_GIT_LOCAL_ONLY="1")
    assert result.returncode == 0
    assert result.stdout.strip() == "v1.5.0", result.stderr


# ---------------------------------------------------------------------------
# Fixture (e) — the fetch inside and outside the wake's own pass
# ---------------------------------------------------------------------------

_GAVE_UP = "remote contact gave up after"


def _fetching_project(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A project whose dev tree has tag v2.0.0 and an origin remote; returns (kanban root, stub bin dir)."""
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "v2.0.0")
    _git(dev_tree, "remote", "add", "origin", "git@example.invalid:org/repo.git")
    proj_dir = kanban_root / "projects" / "fetcher"
    proj_dir.mkdir(parents=True)
    _make_project_cfg(proj_dir, dev_tree)
    return kanban_root, tmp_path / "stub-bin"


def _lookup(
    tmp_path: pathlib.Path, kanban_root: pathlib.Path, stub_bin: pathlib.Path, call: str, wake_pass: bool, **env: str
):
    """Run *call* after sourcing project_paths.sh, with an explicit environment.

    No role, no local-only flag and no wake variable is inherited from the
    invoking shell; *wake_pass* sets PGAI_WAKE_OWN_PASS as the wake does --
    an unexported shell variable -- and *env* adds the rest.
    """
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    base = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[stub_bin],
        extra_env={"KANBAN_ROOT": str(kanban_root), "GIT_CONFIG_NOSYSTEM": "1", **env},
    )
    marker = "PGAI_WAKE_OWN_PASS=1; " if wake_pass else ""
    return run_bash(tmp_path, f"source {_LIB} && {marker}{call}", base_env=base, timeout=60)


@pytest.mark.parametrize(
    ("wake_pass", "minting", "fetch_every_pass", "fetches"),
    [
        pytest.param(False, False, None, True, id="outside-wake-pass"),
        pytest.param(False, True, None, True, id="outside-wake-pass-minting"),
        pytest.param(False, False, "false", True, id="outside-wake-pass-key-false"),
        pytest.param(True, False, None, False, id="wake-pass"),
        pytest.param(True, False, "false", False, id="wake-pass-key-false"),
        pytest.param(True, False, "true", True, id="wake-pass-fetch-every-pass"),
        pytest.param(True, True, None, True, id="wake-pass-minting"),
    ],
)
def test_wake_pass_fetches_only_for_a_minting_lookup(
    tmp_path: pathlib.Path, wake_pass: bool, minting: bool, fetch_every_pass: str | None, fetches: bool
) -> None:
    """(e) Only a --minting lookup fetches inside the wake's own pass (or every one under
    FETCH_EVERY_PASS=true); every lookup outside it fetches, and the answer never changes."""
    kanban_root, stub_bin = _fetching_project(tmp_path)
    net_log = tmp_path / "network-calls.log"
    install_git_network_stub(stub_bin, net_log)
    env = {} if fetch_every_pass is None else {"FETCH_EVERY_PASS": fetch_every_pass}
    call = "pp_last_released_version --minting fetcher" if minting else "pp_last_released_version fetcher"

    result = _lookup(tmp_path, kanban_root, stub_bin, call, wake_pass, **env)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "v2.0.0", result.stderr
    calls = net_log.read_text(encoding="utf-8") if net_log.exists() else ""
    if fetches:
        assert calls.count("fetch origin --tags --quiet") == 1, calls
    else:
        assert calls == "", f"no remote contact expected; the stub logged:\n{calls}"


def test_wake_pass_fetch_that_never_answers_is_given_up_after_the_timeout(tmp_path: pathlib.Path) -> None:
    """(e) A minting lookup in the wake's own pass whose remote never answers: the fetch is
    stopped at REMOTE_TIMEOUT_SECONDS, logged once, and local tags still answer."""
    kanban_root, stub_bin = _fetching_project(tmp_path)
    net_log = tmp_path / "network-calls.log"
    install_git_network_stub(stub_bin, net_log, hang_verbs=("fetch",), hang_seconds=90)

    result = _lookup(
        tmp_path, kanban_root, stub_bin, "pp_last_released_version --minting fetcher", True, REMOTE_TIMEOUT_SECONDS="1"
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "v2.0.0", result.stderr
    calls = net_log.read_text(encoding="utf-8")
    assert calls.count("fetch origin --tags --quiet") == 1, calls
    assert "answered after" not in calls, f"the fetch must be stopped, not waited out:\n{calls}"
    gave_up = [line for line in result.stderr.splitlines() if _GAVE_UP in line]
    assert len(gave_up) == 1, result.stderr
    assert "after 1s" in gave_up[0] and "fetch origin --tags --quiet" in gave_up[0], gave_up[0]


def test_fetch_outside_the_wake_pass_is_not_bounded(tmp_path: pathlib.Path) -> None:
    """(e) Outside the wake's own pass (a CM script, an operator's shell) REMOTE_TIMEOUT_SECONDS
    bounds nothing: a fetch that answers after 3 seconds is waited for."""
    kanban_root, stub_bin = _fetching_project(tmp_path)
    net_log = tmp_path / "network-calls.log"
    install_git_network_stub(stub_bin, net_log, hang_verbs=("fetch",), hang_seconds=3)

    result = _lookup(
        tmp_path, kanban_root, stub_bin, "pp_last_released_version fetcher", False, REMOTE_TIMEOUT_SECONDS="1"
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "v2.0.0", result.stderr
    assert "answered after 3s: git" in net_log.read_text(encoding="utf-8")
    assert _GAVE_UP not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# Fixture (f) — a release tag on local main that never reached the remote
# ---------------------------------------------------------------------------


def _unpushed_release_project(tmp_path: pathlib.Path, push_to_remote: str) -> tuple[pathlib.Path, pathlib.Path]:
    """A project on an ai_-prefixed tree whose ai_v1.3.0 is on local ai_main only; returns (kanban root, tree)."""
    kanban_root = tmp_path / "kanban"
    tree, _origin = build_unpushed_release_tree(tmp_path)
    proj_dir = kanban_root / "projects" / "unpushed"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.cfg").write_text(
        f"[project]\nproject_name = unpushed\ndev_tree_path = {tree}\nbranch_prefix = ai_\n"
        f"git_remote_name = origin\npush_to_remote = {push_to_remote}\n",
        encoding="utf-8",
    )
    return kanban_root, tree


@pytest.mark.parametrize("push_to_remote", ["true", "false"])
@pytest.mark.parametrize("minting", [True, False], ids=["minting", "plain"])
def test_unpushed_release_tag_on_local_main_is_the_last_release(
    tmp_path: pathlib.Path, push_to_remote: str, minting: bool
) -> None:
    """(f) origin/ai_main holds ai_v1.2.0 and local ai_main ai_v1.3.0: the answer is v1.3.0."""
    kanban_root, _tree = _unpushed_release_project(tmp_path, push_to_remote)
    call = "pp_last_released_version --minting unpushed" if minting else "pp_last_released_version unpushed"

    result = _run(tmp_path, kanban_root, call)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == UNPUSHED_RELEASE, result.stdout + result.stderr


@pytest.mark.parametrize("remote_position", ["level", "ahead"])
def test_remote_level_with_or_ahead_of_local_main_answers_the_remote_floor(
    tmp_path: pathlib.Path, remote_position: str
) -> None:
    """(f) Once ai_v1.3.0 is pushed the remote floor is v1.3.0, also when local ai_main is behind it."""
    kanban_root, tree = _unpushed_release_project(tmp_path, "true")
    _tree_git(tree, "push", "-q", "origin", "ai_main", f"ai_{UNPUSHED_RELEASE}")
    if remote_position == "ahead":
        _tree_git(tree, "reset", "-q", "--hard", "ai_v1.2.0")

    result = _run(tmp_path, kanban_root, "pp_last_released_version --minting unpushed")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == UNPUSHED_RELEASE, result.stdout + result.stderr
