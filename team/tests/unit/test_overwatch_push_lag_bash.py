"""
test_overwatch_push_lag_bash.py
================================
Behavioral unit tests for check-push-lag.sh and the prefix-aware branch
reasoning in check-stale-active-rc.sh / check-orphan-rc-branches.sh.

Fixtures exercised:
  (A) push_to_remote=false + local-ahead state:
      No push invoked. Action log contains a 'staged-by-design' entry.
  (B) push_to_remote=true + local-ahead state (dry-run):
      Push path entered. Action log contains 'dry-run-push-lag-detected'.
  (C) prefix_branch=ai_ + orphan branch named ai_rc/v1.0.0:
      check-orphan-rc-branches detects the orphan with the prefixed pattern.
  (D) prefix_branch=ai_ + stale rc with ai_rc/v1.0.0 absent, ai_v1.0.0 tag present:
      check-stale-active-rc detects stale state correctly.
  (F) branch_prefix=ai_ in a repository shared with an unprefixed lane: local
      tags v9.0.0 and ai_v9.0.0, main and ai_main both ahead of the fixture
      origin. With push_to_remote = true the check pushes only ai_v9.0.0 and
      ai_main; with push_to_remote unset or false it pushes nothing.
  (G) A release whose push the remote refused (a pre-receive hook on the
      fixture origin): main ahead and the release tag missing there. While
      the remote refuses, the check records push-main-failed and
      push-tag-failed, changes nothing on the remote and returns non-zero;
      once the remote accepts, the next run pushes main and the tag.
      The release states the retry by the same rule
      (cm_release_push_lag_retry, release_resolve.sh): with
      push_to_remote = true it promises the push the check then makes; with
      the key absent the check pushes nothing once the remote accepts, and
      the release promises no retry and names push-watchdog.sh instead.
  (H) A remote that cannot be read (its URL names a missing repository):
      main ahead and a local release tag. The check writes one
      remote-unreachable row carrying git's error, pushes nothing and
      returns 0.
  (I) The real overwatch_protocol.sh logger (no stub): a reason holding
      newlines, carriage returns or tabs -- git's multi-line push output
      from a refusing remote among them -- is written as one physical,
      six-field row, and a one-line reason has its spacing collapsed the
      same way.
  (J) The stale Active RC of fixture (D) with a close marker for v1.0.0, run
      through the real overwatch_protocol.sh: while the CM release task for
      v1.0.0 is open the check changes no file; with it DONE, WONT-DO,
      archived or absent the check writes one operator-inbox entry naming the
      marker and resets release-state.md exactly as without a marker, and a
      later pass adds no second entry; --dry-run writes nothing either way.
  (L) A real close marker for released v1.0.0 whose tag ai_main has moved
      past: whatever Active RC reads, one operator-inbox entry names the
      version and the steps not done, once per marker (a later pass, even
      after the entry is closed, writes nothing); with a closed release task
      it replaces (J)'s entry and the reset still runs. A tag still at main's
      head, and --dry-run, write nothing.
  (K) An Active RC open and main's tip a release commit with no release tag
      (a release stopped between its squash and its tag): main is not pushed
      and one held-untagged-release row says why, while a finished release's
      tag is still pushed. An operator's own commit at the tip is held the
      same way, and the row claims no release commit, only that the tip has
      no release tag and main is pushed after the release closes. With no
      Active RC, or a tagged tip, main is pushed.

All tests run against synthetic environments and never touch the live kanban root.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import textwrap

import pytest

from pgai_agent_kanban.cm import close_marker
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox as operator_inbox
from tests.unit.shell_harness import run_bash
from tests.fixtures.binary_guard import require_binary


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="overwatch-push-lag-bash")


# ---------------------------------------------------------------------------
# Paths to the check modules.
# When pytest is run from the team/ directory (the standard invocation via
# run-unit-tests.sh), paths are relative to team/.  All shell_harness.py
# invocations run bash from the process cwd, which is team/ in that case.
# ---------------------------------------------------------------------------
_CHECK_PUSH_LAG = "scripts/lib/overwatch-checks/check-push-lag.sh"
_CHECK_ORPHAN_RC = "scripts/lib/overwatch-checks/check-orphan-rc-branches.sh"
_CHECK_STALE_RC = "scripts/lib/overwatch-checks/check-stale-active-rc.sh"
_PROTOCOL_SH = "scripts/lib/overwatch_protocol.sh"


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git(repo: pathlib.Path, *args: str) -> str:
    """Run a git command inside repo; return stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_git_repo(repo: pathlib.Path) -> None:
    """Initialise a git repo with an initial commit."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("test\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")


def _make_commit(repo: pathlib.Path, msg: str = "bump") -> str:
    """Add a file and commit; return the commit SHA."""
    (repo / f"{msg}.txt").write_text(f"{msg}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _make_tag(repo: pathlib.Path, tag: str) -> None:
    """Create a lightweight tag on HEAD."""
    _git(repo, "tag", tag)


def _make_branch(repo: pathlib.Path, branch: str) -> None:
    """Create a local branch pointing at HEAD (no-op if already exists)."""
    try:
        _git(repo, "branch", branch)
    except subprocess.CalledProcessError:
        pass


# ---------------------------------------------------------------------------
# Kanban fixture builder
# ---------------------------------------------------------------------------


def _build_kanban(
    kanban_root: pathlib.Path,
    project_name: str,
    dev_tree: pathlib.Path,
    push_to_remote: str | None = "true",
    branch_prefix: str = "",
) -> pathlib.Path:
    """
    Build a minimal synthetic kanban root with one registered project.

    The project is registered in projects.cfg: check-push-lag acts only on a
    registered project whose own project.cfg names its dev tree.

    Returns the project directory path.
    """
    kanban_root.mkdir(parents=True, exist_ok=True)
    (kanban_root / "projects.cfg").write_text(f"[project:{project_name}]\npriority = 1\n", encoding="utf-8")
    proj_dir = kanban_root / "projects" / project_name
    (proj_dir / "overwatch" / "backups").mkdir(parents=True)
    (proj_dir / "overwatch" / "actions.log").write_text("", encoding="utf-8")
    (proj_dir / "logs" / "overwatch").mkdir(parents=True)

    # Minimal project.cfg
    cfg_lines = [
        "[project]\n",
        f"project_name={project_name}\n",
        f"dev_tree_path={dev_tree}\n",
    ]
    if push_to_remote is not None:
        cfg_lines.append(f"push_to_remote={push_to_remote}\n")
    if branch_prefix:
        cfg_lines.append(f"branch_prefix={branch_prefix}\n")
    (proj_dir / "project.cfg").write_text("".join(cfg_lines), encoding="utf-8")

    # Minimal release-state.md
    (proj_dir / "release-state.md").write_text("# Release State\n\n## Active RC\nnone\n", encoding="utf-8")

    return proj_dir


def _action_log(proj_dir: pathlib.Path) -> str:
    """Read the overwatch action log for the project."""
    log_path = proj_dir / "overwatch" / "actions.log"
    if log_path.exists():
        return log_path.read_text(encoding="utf-8")
    return ""


# ---------------------------------------------------------------------------
# (A) push_to_remote=false + local-ahead state → staged-by-design, no push
# ---------------------------------------------------------------------------


def test_push_lag_local_mode_staged_by_design(tmp_path: pathlib.Path) -> None:
    """
    Fixture (A): push_to_remote=false + local main ahead of origin/main.

    Expected: no git push is invoked; action log contains 'staged-by-design'.
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    # Build the dev tree: origin repo + clone with one local-ahead commit.
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")

    _make_git_repo(dev_tree)
    # Point dev_tree at origin as remote and push once so origin/main exists.
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _git(dev_tree, "push", "origin", "HEAD:main")
    _git(dev_tree, "branch", "-M", "main")

    # Add a local-only commit so local main is ahead of origin/main.
    _make_commit(dev_tree, "local-only")

    project_name = "test-project"
    proj_dir = _build_kanban(
        kanban_root,
        project_name,
        dev_tree,
        push_to_remote="false",
        branch_prefix="",
    )

    # Source check-push-lag and invoke it with --dry-run to avoid needing
    # a live overwatch_protocol (which requires the state dir to be set up).
    # In the local mode path, the check exits before reaching the push code
    # regardless of --dry-run, but we include --dry-run as a safety net.
    script = textwrap.dedent(f"""\
        set -euo pipefail

        # Stub overwatch_log_action to append to the project's action log.
        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            echo "${{name}}\t${{action}}\t${{reason}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ return 0; }}

        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"

        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag
    """)

    result = run_bash(tmp_path, script)
    assert result.returncode == 0, f"check-push-lag should exit 0 in local mode\nstderr={result.stderr}"

    log = _action_log(proj_dir)
    assert "staged-by-design" in log, f"Expected 'staged-by-design' in action log, got:\n{log}\nstderr={result.stderr}"
    # Verify no git push was attempted (origin should still be behind).
    local_sha = _git(dev_tree, "rev-parse", "main")
    origin_sha = _git(dev_tree, "rev-parse", "origin/main")
    assert local_sha != origin_sha, "origin/main should not have been updated (push_to_remote=false)"


# ---------------------------------------------------------------------------
# (B) push_to_remote=true + local-ahead state → push path entered (dry-run)
# ---------------------------------------------------------------------------


def test_push_lag_remote_mode_enters_push_path(tmp_path: pathlib.Path) -> None:
    """
    Fixture (B): push_to_remote=true + local main ahead of origin/main.

    Expected: the push path is entered; action log contains
    'dry-run-push-lag-detected' when --dry-run is passed.
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")

    _make_git_repo(dev_tree)
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _git(dev_tree, "push", "origin", "HEAD:main")
    _git(dev_tree, "branch", "-M", "main")

    # Add a local-only commit.
    _make_commit(dev_tree, "local-ahead")

    project_name = "test-remote-project"
    proj_dir = _build_kanban(
        kanban_root,
        project_name,
        dev_tree,
        push_to_remote="true",
        branch_prefix="",
    )

    script = textwrap.dedent(f"""\
        set -euo pipefail

        # Stub overwatch_log_action to append to the project's action log.
        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            echo "${{name}}\t${{action}}\t${{reason}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ return 0; }}

        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"

        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag --dry-run
    """)

    result = run_bash(tmp_path, script)
    assert result.returncode == 0, f"check-push-lag --dry-run should exit 0\nstderr={result.stderr}"

    log = _action_log(proj_dir)
    assert "dry-run-push-lag-detected" in log, (
        f"Expected 'dry-run-push-lag-detected' in action log, got:\n{log}" f"\nstderr={result.stderr}"
    )
    # The staged-by-design path must NOT have been taken.
    assert "staged-by-design" not in log, f"push_to_remote=true should not trigger staged-by-design; log:\n{log}"


# ---------------------------------------------------------------------------
# (C) branch_prefix=ai_ → check-orphan-rc-branches detects ai_rc/* branch
# ---------------------------------------------------------------------------


def test_orphan_rc_branches_prefix_aware(tmp_path: pathlib.Path) -> None:
    """
    Fixture (C): branch_prefix=ai_ + orphan branch ai_rc/v1.0.0 with tag ai_v1.0.0.

    Expected: check-orphan-rc-branches detects the orphan via the ai_rc/* pattern.
    Uses --dry-run so no actual git branch deletion is attempted.
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    # Create the orphan branch and matching prefixed tag.
    _make_branch(dev_tree, "ai_rc/v1.0.0")
    _make_tag(dev_tree, "ai_v1.0.0")

    project_name = "prefix-project"
    proj_dir = _build_kanban(
        kanban_root,
        project_name,
        dev_tree,
        push_to_remote="false",
        branch_prefix="ai_",
    )
    # release-state.md: Active RC = none (so ai_rc/v1.0.0 is not the active RC)
    (proj_dir / "release-state.md").write_text("# Release State\n\n## Active RC\nnone\n", encoding="utf-8")

    script = textwrap.dedent(f"""\
        set -euo pipefail

        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            echo "${{name}}\t${{action}}\t${{target}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ return 0; }}

        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"

        source {_CHECK_ORPHAN_RC}
        overwatch_check_orphan_rc_branches --dry-run
    """)

    result = run_bash(tmp_path, script)
    assert result.returncode == 0, f"check-orphan-rc-branches --dry-run should exit 0\nstderr={result.stderr}"

    log = _action_log(proj_dir)
    assert "dry-run-orphan-rc-branch-detected" in log, (
        f"Expected 'dry-run-orphan-rc-branch-detected' in action log, got:\n{log}" f"\nstderr={result.stderr}"
    )
    # The detected branch should be ai_rc/v1.0.0 (prefixed form)
    assert "ai_rc/v1.0.0" in log, f"Expected 'ai_rc/v1.0.0' in action log target, got:\n{log}"


# ---------------------------------------------------------------------------
# (D) branch_prefix=ai_ → check-stale-active-rc detects stale state
# ---------------------------------------------------------------------------


def test_stale_active_rc_prefix_aware(tmp_path: pathlib.Path) -> None:
    """
    Fixture (D): branch_prefix=ai_ + release-state.md Active RC=v1.0.0,
    tag ai_v1.0.0 exists, branch ai_rc/v1.0.0 absent.

    Expected: check-stale-active-rc detects stale state with prefixed tag/branch.
    Uses --dry-run so no release-state.md modification is made.
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    _make_git_repo(dev_tree)
    # Tag exists (prefixed): ai_v1.0.0
    _make_tag(dev_tree, "ai_v1.0.0")
    # Branch ai_rc/v1.0.0 does NOT exist (orphan condition)

    project_name = "stale-rc-project"
    proj_dir = _build_kanban(
        kanban_root,
        project_name,
        dev_tree,
        push_to_remote="false",
        branch_prefix="ai_",
    )
    # Set Active RC in release-state.md to v1.0.0 (bare version, not prefixed)
    (proj_dir / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nv1.0.0\n\n## RC Opened At\nnone\n",
        encoding="utf-8",
    )

    script = textwrap.dedent(f"""\
        set -euo pipefail

        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            echo "${{name}}\t${{action}}\t${{reason}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ return 0; }}

        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"

        source {_CHECK_STALE_RC}
        overwatch_check_stale_active_rc --dry-run
    """)

    result = run_bash(tmp_path, script)
    assert result.returncode == 0, f"check-stale-active-rc --dry-run should exit 0\nstderr={result.stderr}"

    log = _action_log(proj_dir)
    assert "dry-run-stale-active-rc-detected" in log, (
        f"Expected 'dry-run-stale-active-rc-detected' in action log, got:\n{log}" f"\nstderr={result.stderr}"
    )


# ---------------------------------------------------------------------------
# (E) push_to_remote=false + no local-ahead state → exits clean, no log entry
# ---------------------------------------------------------------------------


def test_push_lag_local_mode_no_lag_exits_clean(tmp_path: pathlib.Path) -> None:
    """
    Fixture (E): push_to_remote=false + local matches origin.

    Expected: exits 0 with no action log entry (no lag detected at all).
    """
    kanban_root = tmp_path / "kanban"
    dev_tree = tmp_path / "dev"

    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")

    _make_git_repo(dev_tree)
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _git(dev_tree, "push", "origin", "HEAD:main")
    _git(dev_tree, "branch", "-M", "main")
    # No local-ahead commit — local matches origin.

    project_name = "synced-project"
    proj_dir = _build_kanban(
        kanban_root,
        project_name,
        dev_tree,
        push_to_remote="false",
        branch_prefix="",
    )

    script = textwrap.dedent(f"""\
        set -euo pipefail

        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            echo "${{name}}\t${{action}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ return 0; }}

        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"

        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag
    """)

    result = run_bash(tmp_path, script)
    assert result.returncode == 0, f"check-push-lag should exit 0 when no lag\nstderr={result.stderr}"
    # No action log entry expected — local matches origin, nothing to do.
    log = _action_log(proj_dir)
    assert "staged-by-design" not in log, f"No 'staged-by-design' expected when local matches origin; log:\n{log}"


# ---------------------------------------------------------------------------
# (F) A shared repository: the ai_ lane pushes only its own main and tags
# ---------------------------------------------------------------------------


def _shared_lane_repo(tmp_path: pathlib.Path) -> tuple:
    """A dev tree shared by two lanes, both mains ahead of a fixture origin.

    Returns (dev_tree, origin, {ref: sha before the check}).
    """
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _git(dev_tree, "branch", "-M", "main")
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _make_branch(dev_tree, "ai_main")
    _git(dev_tree, "push", "origin", "main", "ai_main")
    _make_commit(dev_tree, "bare-lane-work")
    _make_tag(dev_tree, "v9.0.0")
    _git(dev_tree, "checkout", "-q", "ai_main")
    _make_commit(dev_tree, "ai-lane-work")
    _make_tag(dev_tree, "ai_v9.0.0")
    before = {ref: _git(origin, "rev-parse", ref) for ref in ("refs/heads/main", "refs/heads/ai_main")}
    return dev_tree, origin, before


def _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir):
    script = textwrap.dedent(f"""\
        set -euo pipefail
        overwatch_log_action() {{
            local name="$1" target="$2" action="$3" backup="$4" reason="$5"
            printf '%s\\t%s\\t%s\\t%s\\n' "${{name}}" "${{action}}" "${{target}}" "${{reason}}" \
                >> "{proj_dir}/overwatch/actions.log"
        }}
        overwatch_halt_first_fix() {{ "$1"; }}
        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"
        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag
    """)
    return run_bash(tmp_path, script)


def _origin_tags(origin: pathlib.Path) -> set:
    out = _git(origin, "tag", "--list")
    return set(out.split()) if out else set()


def test_push_lag_pushes_only_the_prefixed_lanes_main_and_release_tag(tmp_path: pathlib.Path) -> None:
    dev_tree, origin, before = _shared_lane_repo(tmp_path)
    kanban_root = tmp_path / "kanban"
    project_name = "ai-lane"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote="true", branch_prefix="ai_")

    result = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert result.returncode == 0, result.stderr
    assert _origin_tags(origin) == {"ai_v9.0.0"}, "only the lane's own release tag is published"
    assert _git(origin, "rev-parse", "refs/heads/ai_main") == _git(dev_tree, "rev-parse", "ai_main")
    assert (
        _git(origin, "rev-parse", "refs/heads/main") == before["refs/heads/main"]
    ), "the other lane's main is never pushed"
    log = _action_log(proj_dir)
    assert "pushed-main-to-origin\tai_main" in log and "pushed-tag-to-origin\tai_v9.0.0" in log, log
    assert "v9.0.0\t" not in log.replace("ai_v9.0.0\t", "")


@pytest.mark.parametrize("push_to_remote", [None, "false"], ids=["unset", "false"])
def test_push_lag_pushes_nothing_unless_push_to_remote_is_true(tmp_path: pathlib.Path, push_to_remote) -> None:
    dev_tree, origin, before = _shared_lane_repo(tmp_path)
    kanban_root = tmp_path / "kanban"
    project_name = "ai-lane"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote=push_to_remote, branch_prefix="ai_")

    result = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert result.returncode == 0, result.stderr
    assert _origin_tags(origin) == set()
    for ref, sha in before.items():
        assert _git(origin, "rev-parse", ref) == sha
    assert "staged-by-design" in _action_log(proj_dir)


# ---------------------------------------------------------------------------
# (G) a release push the remote refused is pushed once the remote accepts
# ---------------------------------------------------------------------------


def _release_behind_a_refusing_origin(tmp_path: pathlib.Path) -> tuple:
    """A dev tree whose main is one release commit ahead of its origin, with
    the release tag v1.0.0 local only, and an origin whose pre-receive hook
    refuses every push (ls-remote still reads it).

    Returns (dev_tree, origin, the hook's path, origin's main before the release).
    """
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _git(dev_tree, "branch", "-M", "main")
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _git(dev_tree, "push", "origin", "main")
    origin_main_before = _git(origin, "rev-parse", "refs/heads/main")
    # The release: one commit and its tag, cut locally while the remote refuses pushes.
    _make_commit(dev_tree, "release-commit")
    _make_tag(dev_tree, "v1.0.0")
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'fixture remote: rejected' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    return dev_tree, origin, hook, origin_main_before


def test_push_lag_left_by_a_refused_release_push_is_pushed_once_the_remote_accepts(tmp_path: pathlib.Path) -> None:
    dev_tree, origin, hook, origin_main_before = _release_behind_a_refusing_origin(tmp_path)
    kanban_root = tmp_path / "kanban"
    project_name = "release-lane"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote="true")

    refused = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert refused.returncode != 0, refused.stderr
    assert "local main is 1 commit(s) ahead of origin/main" in refused.stderr
    assert "unpushed tag: v1.0.0" in refused.stderr
    log = _action_log(proj_dir)
    assert "push-main-failed\tmain" in log and "push-tag-failed\tv1.0.0" in log, log
    assert _git(origin, "rev-parse", "refs/heads/main") == origin_main_before
    assert _origin_tags(origin) == set()

    hook.unlink()
    accepted = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert accepted.returncode == 0, accepted.stderr
    assert _git(origin, "rev-parse", "refs/heads/main") == _git(dev_tree, "rev-parse", "main")
    assert _origin_tags(origin) == {"v1.0.0"}
    log = _action_log(proj_dir)
    assert "pushed-main-to-origin\tmain" in log and "pushed-tag-to-origin\tv1.0.0" in log, log


_RELEASE_RESOLVE = "scripts/lib/cm/release_resolve.sh"


@pytest.mark.parametrize("push_to_remote", ["true", None], ids=["true", "absent"])
def test_release_promises_a_retry_only_when_the_check_makes_it(tmp_path: pathlib.Path, push_to_remote) -> None:
    dev_tree, origin, hook, origin_main_before = _release_behind_a_refusing_origin(tmp_path)
    kanban_root = tmp_path / "kanban"
    project_name = "release-lane"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote=push_to_remote)
    hook.unlink()  # the remote accepts again
    script = textwrap.dedent(f"""\
        set -euo pipefail
        overwatch_log_action() {{ printf '%s\\t%s\\t%s\\n' "$1" "$3" "$2" >> "{proj_dir}/overwatch/actions.log"; }}
        overwatch_halt_first_fix() {{ "$1"; }}
        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"
        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag
        source {_RELEASE_RESOLVE}
        pp_push_decision "{project_name}"
        PROJECT_NAME="{project_name}" MAIN_BRANCH=main
        echo "RETRY: $(cm_release_push_lag_retry origin)"
    """)

    result = run_bash(tmp_path, script)

    assert result.returncode == 0, result.stderr
    retry = [line for line in result.stdout.splitlines() if line.startswith("RETRY: ")]
    assert len(retry) == 1, result.stdout
    pushed = _git(origin, "rev-parse", "refs/heads/main") == _git(dev_tree, "rev-parse", "main")
    if push_to_remote == "true":
        assert pushed and _origin_tags(origin) == {"v1.0.0"}
        assert retry[0] == "RETRY: the push-lag check pushes main and the tag once origin accepts"
    else:
        assert not pushed and _git(origin, "rev-parse", "refs/heads/main") == origin_main_before
        assert _origin_tags(origin) == set()
        assert "staged-by-design" in _action_log(proj_dir)
        assert retry[0].startswith("RETRY: nothing retries the push automatically "), retry[0]
        assert "this project's is unset" in retry[0], retry[0]
        assert retry[0].endswith(
            f"once origin accepts, run {kanban_root}/scripts/cm/push-watchdog.sh --project {project_name}"
        ), retry[0]


# ---------------------------------------------------------------------------
# (H) an unreadable remote is one remote-unreachable row, never a push
# ---------------------------------------------------------------------------


def test_push_lag_unreadable_remote_records_one_row_and_pushes_nothing(tmp_path: pathlib.Path) -> None:
    missing = tmp_path / "missing-origin.git"
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _git(dev_tree, "branch", "-M", "main")
    _git(dev_tree, "remote", "add", "origin", str(missing))
    _git(dev_tree, "update-ref", "refs/remotes/origin/main", "HEAD")
    _make_commit(dev_tree, "release-commit")
    _make_tag(dev_tree, "v1.0.0")
    kanban_root = tmp_path / "kanban"
    project_name = "unreadable-remote"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote="true")

    result = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert result.returncode == 0, result.stderr
    assert not missing.exists(), "nothing may be pushed to the unreadable remote"
    rows = [line.split("\t") for line in _action_log(proj_dir).splitlines() if line]
    assert [row[:3] for row in rows] == [["check-push-lag", "remote-unreachable", "origin"]], rows
    assert str(missing) in rows[0][3] and "main ahead=1" in rows[0][3], rows[0][3]
    assert "unpushed tag:" not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# (I) the real logger writes one physical, six-field row per action
# ---------------------------------------------------------------------------

_ROW_START_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\t")


def _action_log_rows(proj_dir: pathlib.Path) -> list:
    """The action log split on LF only -- one entry per physical line --
    after checking that each line starts with a timestamp and has exactly
    six tab-separated fields. Read as bytes: universal newlines would turn
    a written CR into LF."""
    log = (proj_dir / "overwatch" / "actions.log").read_bytes().decode("utf-8")
    assert log.endswith("\n") and "\r" not in log, repr(log)
    lines = log[:-1].split("\n")
    for line in lines:
        assert _ROW_START_RE.match(line), f"a line that is not a record: {line!r}\nlog:\n{log}"
        assert len(line.split("\t")) == 6, f"a record without exactly six fields: {line!r}"
    return [line.split("\t") for line in lines]


def test_push_lag_refused_by_the_remote_logs_one_row_per_action_through_the_real_logger(
    tmp_path: pathlib.Path,
) -> None:
    dev_tree, _origin, _hook, _before = _release_behind_a_refusing_origin(tmp_path)
    kanban_root = tmp_path / "kanban"
    project_name = "refused-lane"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote="true")
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL_SH}
        overwatch_halt_first_fix() {{ "$@"; }}
        export KANBAN_ROOT="{kanban_root}"
        export OVERWATCH_PROJECT="{project_name}"
        source {_CHECK_PUSH_LAG}
        overwatch_check_push_lag
    """)

    result = run_bash(tmp_path, script)

    assert result.returncode != 0, result.stderr
    rows = _action_log_rows(proj_dir)
    assert [(row[1], row[2], row[3]) for row in rows] == [
        ("check-push-lag", "main", "push-main-failed"),
        ("check-push-lag", "v1.0.0", "push-tag-failed"),
    ], rows
    for row in rows:
        assert "[remote rejected]" in row[5], row[5]
        assert "fixture remote: rejected" in row[5], row[5]


_MULTI_LINE_REASON = (
    "remote: pushes are frozen\r\n"
    "To /srv/origin.git\n"
    " ! [remote rejected] main -> main (pre-receive hook declined)\n"
    "error:\tfailed to push some refs\n"
)
_ONE_LINE_REASON = " already one line,  doubled  spacing "


@pytest.mark.parametrize(
    ("reason", "written"),
    [
        (
            _MULTI_LINE_REASON,
            "remote: pushes are frozen To /srv/origin.git ! [remote rejected] main -> main "
            "(pre-receive hook declined) error: failed to push some refs",
        ),
        (_ONE_LINE_REASON, "already one line, doubled spacing"),
    ],
    ids=["newline-cr-tab-flattened", "one-line-spacing-collapsed"],
)
def test_overwatch_log_action_writes_one_six_field_row_whatever_the_reason_holds(
    tmp_path: pathlib.Path, reason: str, written: str
) -> None:
    proj_dir = tmp_path / "kanban" / "projects" / "demo"
    (proj_dir / "overwatch").mkdir(parents=True)
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL_SH}
        export KANBAN_ROOT="{tmp_path / "kanban"}"
        export OVERWATCH_PROJECT="demo"
        overwatch_log_action check-push-lag main push-main-failed none "$REASON"
    """)

    result = run_bash(tmp_path, script, extra_env={"REASON": reason})

    assert result.returncode == 0, result.stderr
    rows = _action_log_rows(proj_dir)
    assert len(rows) == 1, rows
    assert rows[0][1:5] == ["check-push-lag", "main", "push-main-failed", "none"]
    assert rows[0][5] == written
    assert rows[0][5].split() == reason.split(), "every word of every original line is kept, in order"


_BROKEN_FIELD = "first\tpart\r\nsecond  part\n"
_FLATTENED_FIELD = "first part second part"
_WRITER_ARGS = {"name": "check-push-lag", "target": "main", "action": "push-main-failed", "backup_path": "none"}


@pytest.mark.parametrize("field", list(_WRITER_ARGS))
def test_overwatch_log_action_writes_one_six_field_row_whatever_any_field_holds(
    tmp_path: pathlib.Path, field: str
) -> None:
    proj_dir = tmp_path / "kanban" / "projects" / "demo"
    (proj_dir / "overwatch").mkdir(parents=True)
    args = dict(_WRITER_ARGS, **{field: _BROKEN_FIELD})
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL_SH}
        export KANBAN_ROOT="{tmp_path / "kanban"}"
        export OVERWATCH_PROJECT="demo"
        overwatch_log_action "$NAME" "$TARGET" "$ACTION" "$BACKUP_PATH" "one line"
    """)

    result = run_bash(tmp_path, script, extra_env={key.upper(): value for key, value in args.items()})

    assert result.returncode == 0, result.stderr
    rows = _action_log_rows(proj_dir)
    assert len(rows) == 1, rows
    expected = dict(args, **{field: _FLATTENED_FIELD})
    assert rows[0][1:] == [expected[key] for key in _WRITER_ARGS] + ["one line"]


# ---------------------------------------------------------------------------
# (J) check-stale-active-rc and a close marker for the stale Active RC
# ---------------------------------------------------------------------------

_CLOSING_PROJECT = "closing-rc-project"
_CLOSING_RELEASE_TASK = "CM-20261116-011-release-1-0-0"
_CLOSING_RELEASE_STATE = (
    "# Release State\n\n## Active RC\nv1.0.0\n\n## RC Opened At\n2026-11-16T08:00:00+00:00\n\n"
    "## RC Opened By Task\nCM-20261116-001-open-rc-1-0-0\n\n## Last Released\nv0.9.0\n"
)


def _closing_rc_fixture(tmp_path: pathlib.Path, task: str | None, *, marker: bool = True) -> pathlib.Path:
    """A stale Active RC v1.0.0 (tag ai_v1.0.0, no ai_rc/v1.0.0 branch) on a throwaway kanban root.

    *marker* adds ``release-state/v1.0.0.closing``. *task* places the CM release
    task for v1.0.0: a ``## State`` value puts it in the project's tasks/ folder,
    ``"archived"`` puts it, DONE, in the project's archive, and ``None`` leaves it out.
    Returns the project directory.
    """
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _make_tag(dev_tree, "ai_v1.0.0")
    kanban_root = tmp_path / "kanban"
    proj_dir = _build_kanban(kanban_root, _CLOSING_PROJECT, dev_tree, push_to_remote="false", branch_prefix="ai_")
    (proj_dir / "release-state.md").write_text(_CLOSING_RELEASE_STATE, encoding="utf-8")
    if marker:
        (proj_dir / "release-state").mkdir()
        (proj_dir / "release-state" / "v1.0.0.closing").write_text('{"finished": []}\n', encoding="utf-8")
    if task is not None:
        tasks_dir = kanban_root / "archive" / _CLOSING_PROJECT / "tasks" if task == "archived" else proj_dir / "tasks"
        task_dir = tasks_dir / _CLOSING_RELEASE_TASK
        task_dir.mkdir(parents=True)
        state = "DONE" if task == "archived" else task
        (task_dir / "status.md").write_text(f"# Status\n\n## State\n{state}\n\n## Summary\nnone\n", encoding="utf-8")
    return proj_dir


def _run_stale_rc_check(tmp_path: pathlib.Path, *args: str):
    """Run check-stale-active-rc through the real overwatch_protocol.sh against the fixture root."""
    kanban_root = tmp_path / "kanban"
    script = textwrap.dedent(f"""\
        set -euo pipefail
        unset PGAI_TASKS_DIR PGAI_PROJECT_ROOT
        export KANBAN_ROOT="{kanban_root}"
        export PGAI_AGENT_KANBAN_ROOT_PATH="{kanban_root}"
        export OVERWATCH_PROJECT="{_CLOSING_PROJECT}"
        source {_CHECK_STALE_RC}
        overwatch_check_stale_active_rc {" ".join(args)}
    """)
    (tmp_path / "scratch").mkdir(exist_ok=True)
    return run_bash(tmp_path, script, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch")}, timeout=60)


def _tree_snapshot(root: pathlib.Path) -> dict[str, bytes | None]:
    """Every path under *root*, a file mapped to its bytes and a directory to None."""
    return {
        str(path.relative_to(root)): (path.read_bytes() if path.is_file() else None) for path in sorted(root.rglob("*"))
    }


def _open_inbox_entries(proj_dir: pathlib.Path) -> list[str]:
    """The text of each entry under the inbox's ``## Open`` heading, in file order."""
    inbox = proj_dir / "operator-inbox.md"
    if not inbox.exists():
        return []
    open_section = inbox.read_text(encoding="utf-8").split("\n## Done", 1)[0]
    return re.split(r"^(?=### INBOX-\d+)", open_section, flags=re.M)[1:]


@pytest.mark.parametrize("state", ["BACKLOG", "WAITING", "WORKING", "BLOCKED"])
def test_stale_active_rc_leaves_a_closing_rc_alone_while_its_release_task_is_open(
    tmp_path: pathlib.Path, state: str
) -> None:
    proj_dir = _closing_rc_fixture(tmp_path, state)
    before = _tree_snapshot(tmp_path / "kanban")

    result = _run_stale_rc_check(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _tree_snapshot(tmp_path / "kanban") == before, "an open release task's closing RC changes no file"
    assert _open_inbox_entries(proj_dir) == []
    assert f"release task {_CLOSING_RELEASE_TASK} is {state}" in result.stderr, result.stderr
    assert "left as is" in result.stderr, result.stderr


@pytest.mark.parametrize("task", ["DONE", "WONT-DO", "archived", None], ids=["done", "wont-do", "archived", "no-task"])
def test_stale_active_rc_with_a_closed_release_task_writes_one_inbox_entry_and_resets(
    tmp_path: pathlib.Path, task: str | None
) -> None:
    # The previous release's reset, on the same fixture without a marker.
    plain = tmp_path / "plain"
    plain.mkdir()
    plain_proj = _closing_rc_fixture(plain, task, marker=False)
    plain_result = _run_stale_rc_check(plain)
    assert plain_result.returncode == 0, plain_result.stderr
    assert _open_inbox_entries(plain_proj) == [], "with no marker the check writes no inbox entry"
    expected_state = (plain_proj / "release-state.md").read_text(encoding="utf-8")
    assert "## Active RC\nnone\n" in expected_state

    closing = tmp_path / "closing"
    closing.mkdir()
    proj_dir = _closing_rc_fixture(closing, task)
    marker = proj_dir / "release-state" / "v1.0.0.closing"

    first = _run_stale_rc_check(closing)

    assert first.returncode == 0, first.stderr
    assert (proj_dir / "release-state.md").read_text(encoding="utf-8") == expected_state
    assert list((proj_dir / "overwatch" / "backups").rglob("release-state.md")), "the reset backs up first"
    assert marker.exists(), "the marker is left in place"
    entries = _open_inbox_entries(proj_dir)
    assert len(entries) == 1, entries
    assert str(marker) in entries[0], entries[0]
    assert "rc:v1.0.0" in entries[0], entries[0]
    rows = _action_log_rows(proj_dir)
    assert [row[3] for row in rows] == ["active-rc-reset-to-none"], rows
    assert str(marker) in rows[0][5], rows[0][5]

    second = _run_stale_rc_check(closing)
    assert second.returncode == 0, second.stderr
    assert len(_open_inbox_entries(proj_dir)) == 1, "a second pass adds no second entry"

    # A pass that meets the same marker and stale Active RC again reuses the open entry.
    (proj_dir / "release-state.md").write_text(_CLOSING_RELEASE_STATE, encoding="utf-8")
    third = _run_stale_rc_check(closing)
    assert third.returncode == 0, third.stderr
    assert _open_inbox_entries(proj_dir) == entries
    assert (proj_dir / "release-state.md").read_text(encoding="utf-8") == expected_state


@pytest.mark.parametrize(
    ("task", "decision"),
    [
        ("WORKING", "the close is in progress, Active RC v1.0.0 left as is"),
        ("DONE", "[dry-run] would write one operator-inbox entry naming"),
        ("archived", "[dry-run] would write one operator-inbox entry naming"),
    ],
    ids=["open", "done", "archived"],
)
def test_stale_active_rc_dry_run_with_a_close_marker_writes_nothing_and_narrates(
    tmp_path: pathlib.Path, task: str, decision: str
) -> None:
    _closing_rc_fixture(tmp_path, task)
    before = _tree_snapshot(tmp_path / "kanban")

    result = _run_stale_rc_check(tmp_path, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert _tree_snapshot(tmp_path / "kanban") == before, "--dry-run writes nothing, no inbox entry included"
    assert decision in result.stderr, result.stderr


def _stranded_marker_fixture(tmp_path: pathlib.Path, *, active_rc: str, main_moved: bool) -> pathlib.Path:
    """A released v1.0.0 (tag ai_v1.0.0 on ai_main, no RC branch) whose close stopped after two steps.

    The close marker is a real one (close_marker write and step-done). With
    *main_moved* a later commit sits on ai_main, so the tag is no longer at
    main's head. Returns the project directory.
    """
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _git(dev_tree, "branch", "-M", "ai_main")
    _make_tag(dev_tree, "ai_v1.0.0")
    if main_moved:
        _make_commit(dev_tree, "later work on main")
    proj_dir = _build_kanban(tmp_path / "kanban", _CLOSING_PROJECT, dev_tree, push_to_remote="false", branch_prefix="ai_")
    (proj_dir / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{active_rc}\n\n## RC Opened At\nnone\n\n"
        "## RC Opened By Task\nnone\n\n## Last Released\nv1.0.0\n",
        encoding="utf-8",
    )
    marker = close_marker.marker_path(proj_dir, "v1.0.0")
    close_marker.write_marker(marker, project=_CLOSING_PROJECT, version="v1.0.0", release_tag="ai_v1.0.0")
    for step in ("tag-narration", "post-tag-hook"):
        close_marker.mark_step_done(marker, step)
    return proj_dir


def test_stale_active_rc_reports_a_marker_main_moved_past_once_with_active_rc_none(tmp_path: pathlib.Path) -> None:
    proj_dir = _stranded_marker_fixture(tmp_path, active_rc="none", main_moved=True)
    marker = proj_dir / "release-state" / "v1.0.0.closing"
    release_state = (proj_dir / "release-state.md").read_text(encoding="utf-8")

    first = _run_stale_rc_check(tmp_path)

    assert first.returncode == 0, first.stderr
    entries = _open_inbox_entries(proj_dir)
    assert len(entries) == 1, entries
    assert "rc:v1.0.0" in entries[0] and str(marker) in entries[0], entries[0]
    # The steps not done are named, the finished ones are not among them.
    assert "post-tag steps ran: finalization-narration rc-branch-remote-delete" in entries[0], entries[0]
    assert "archive summary." in entries[0], entries[0]
    assert "Steps finished before the stop: tag-narration post-tag-hook." in entries[0], entries[0]
    assert "cannot be resumed" in first.stderr, first.stderr
    assert (proj_dir / "release-state.md").read_text(encoding="utf-8") == release_state
    assert _action_log(proj_dir) == "", "no action row: nothing was repaired"
    assert marker.exists(), "the marker is left in place"

    # Once per marker: a later pass adds nothing, even after the operator closed the entry.
    second = _run_stale_rc_check(tmp_path)
    assert second.returncode == 0, second.stderr
    assert _open_inbox_entries(proj_dir) == entries
    entry_id = re.match(r"### (INBOX-\d+)", entries[0]).group(1)
    operator_inbox.close_entry(OpsContext(kanban_root=tmp_path / "kanban"), _CLOSING_PROJECT, entry_id)
    inbox = (proj_dir / "operator-inbox.md").read_text(encoding="utf-8")
    third = _run_stale_rc_check(tmp_path)
    assert third.returncode == 0, third.stderr
    assert (proj_dir / "operator-inbox.md").read_text(encoding="utf-8") == inbox


@pytest.mark.parametrize(
    ("active_rc", "main_moved", "args"),
    [("none", False, ()), ("none", True, ("--dry-run",))],
    ids=["tag-at-main-head", "dry-run"],
)
def test_stale_active_rc_leaves_a_resumable_marker_and_a_dry_run_unwritten(
    tmp_path: pathlib.Path, active_rc: str, main_moved: bool, args: tuple[str, ...]
) -> None:
    proj_dir = _stranded_marker_fixture(tmp_path, active_rc=active_rc, main_moved=main_moved)
    before = _tree_snapshot(tmp_path / "kanban")

    result = _run_stale_rc_check(tmp_path, *args)

    assert result.returncode == 0, result.stderr
    assert _tree_snapshot(tmp_path / "kanban") == before
    assert _open_inbox_entries(proj_dir) == []
    assert ("would write its one operator-inbox entry" in result.stderr) is main_moved, result.stderr


def test_stale_active_rc_with_a_closed_release_task_and_main_moved_writes_only_the_steps_entry(
    tmp_path: pathlib.Path,
) -> None:
    proj_dir = _stranded_marker_fixture(tmp_path, active_rc="v1.0.0", main_moved=True)
    marker = proj_dir / "release-state" / "v1.0.0.closing"

    first = _run_stale_rc_check(tmp_path)

    assert first.returncode == 0, first.stderr
    assert "## Active RC\nnone\n" in (proj_dir / "release-state.md").read_text(encoding="utf-8")
    entries = _open_inbox_entries(proj_dir)
    assert len(entries) == 1 and "archive summary." in entries[0], entries
    rows = _action_log_rows(proj_dir)
    assert [row[3] for row in rows] == ["active-rc-reset-to-none"], rows
    assert str(marker) in rows[0][5] and "INBOX-0001" in rows[0][5], rows[0][5]

    # The next pass, Active RC now none, meets the same marker and asks nothing more.
    second = _run_stale_rc_check(tmp_path)
    assert second.returncode == 0, second.stderr
    assert _open_inbox_entries(proj_dir) == entries


# ---------------------------------------------------------------------------
# (K) an untagged release commit on main is held while an Active RC is open
# ---------------------------------------------------------------------------


def _release_stopped_before_its_tag(
    tmp_path: pathlib.Path, *, tip_tagged: bool, tip_subject: str = "Release v1.1.0"
) -> tuple:
    """A dev tree whose main carries the finished release v1.0.0 (tagged, not
    yet on origin) and then a commit with *tip_subject* (by default the v1.1.0
    release commit), tagged v1.1.0 only when *tip_tagged*. Returns (dev_tree,
    origin, origin's main before the check)."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare")
    dev_tree = tmp_path / "dev"
    _make_git_repo(dev_tree)
    _git(dev_tree, "branch", "-M", "main")
    _git(dev_tree, "remote", "add", "origin", str(origin))
    _git(dev_tree, "push", "origin", "main")
    _make_commit(dev_tree, "Release v1.0.0")
    _make_tag(dev_tree, "v1.0.0")
    _make_commit(dev_tree, tip_subject)
    if tip_tagged:
        _make_tag(dev_tree, "v1.1.0")
    return dev_tree, origin, _git(origin, "rev-parse", "refs/heads/main")


@pytest.mark.parametrize(
    "active_rc, tip_tagged, tip_subject, held",
    [
        ("v1.1.0", False, "Release v1.1.0", True),
        ("v1.1.0", False, "Fix a typo in the operator notes", True),
        ("none", False, "Release v1.1.0", False),
        ("v1.1.0", True, "Release v1.1.0", False),
    ],
    ids=["open-rc-untagged-tip-held", "open-rc-operator-commit-held", "no-rc-pushed", "open-rc-tagged-tip-pushed"],
)
def test_push_lag_holds_an_untagged_release_on_main_while_an_rc_is_open(
    tmp_path: pathlib.Path, active_rc: str, tip_tagged: bool, tip_subject: str, held: bool
) -> None:
    dev_tree, origin, origin_main_before = _release_stopped_before_its_tag(
        tmp_path, tip_tagged=tip_tagged, tip_subject=tip_subject
    )
    kanban_root = tmp_path / "kanban"
    project_name = "held-release"
    proj_dir = _build_kanban(kanban_root, project_name, dev_tree, push_to_remote="true")
    (proj_dir / "release-state.md").write_text(f"# Release State\n\n## Active RC\n{active_rc}\n", encoding="utf-8")

    result = _run_live_push_lag(tmp_path, kanban_root, project_name, proj_dir)

    assert result.returncode == 0, result.stderr
    log = _action_log(proj_dir)
    assert "v1.0.0" in _origin_tags(origin), "a finished release's tag is pushed either way"
    if held:
        assert _git(origin, "rev-parse", "refs/heads/main") == origin_main_before, result.stderr
        assert "held-untagged-release\tmain" in log and "pushed-main-to-origin" not in log, log
        assert "Active RC v1.1.0 is open" in log, log
        assert "not pushing main: Active RC v1.1.0 is open" in result.stderr, result.stderr
        # The hold states what it checked, never what the tip commit is.
        tip = _git(dev_tree, "rev-parse", "--short", "main")
        assert f"tip {tip} carries no release tag" in log, log
        assert "it is pushed after the release closes" in log, log
        assert "main is pushed after the release closes" in result.stderr, result.stderr
        for text in (log, result.stderr):
            assert "release commit" not in text and "unfinished release" not in text, text
    else:
        assert _git(origin, "rev-parse", "refs/heads/main") == _git(dev_tree, "rev-parse", "main")
        assert "pushed-main-to-origin\tmain" in log and "held-untagged-release" not in log, log
