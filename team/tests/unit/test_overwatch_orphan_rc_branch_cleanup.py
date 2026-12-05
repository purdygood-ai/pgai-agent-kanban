"""
test_overwatch_orphan_rc_branch_cleanup.py
==========================================
check-orphan-rc-branches.sh deletes an orphan RC branch only when its
release tag provably holds the branch's work, contacts the remote only for
a project that pushes, and reports a branch it will not delete once:

  1. A squash release (the RC tip's tree equals the tagged tree, the tip is
     not an ancestor of main): the local branch is deleted.
  2. push_to_remote = false: no git push is ever run, and the remote delete
     is logged as skipped.
  3. push_to_remote = true: the remote delete names the project's remote
     (git_remote_name) and is leased on the proven commit; with the remote
     tip at that commit the remote branch is deleted (the push is recorded
     by a git stub that models the remote's lease check, never run).
  3a. A remote tip other than the proven commit refuses the lease: the
     remote branch is kept, the output and the action log say so with both
     commits, and one operator-inbox entry names the branch -- not repeated
     by the next sweep. A remote that has no such branch needs no delete.
  4. A branch whose work is not on the tag: one bug report is filed, the
     branch stays, and a second sweep files nothing and attempts nothing.
  5. That report is deposited through intake: it takes a number no live or
     archived bug holds, and no staged draft is left behind.
  6. A re-report of a branch whose bug is still live (its tip moved) is
     refused by intake as the same defect: no second file appears, and the
     marker names the live bug.
  7. Two unprovable branches of different versions each get their own bug.
  8. A report whose deposit fails (intake exits 1) records nothing: the
     branch is not marked reported, and the next sweep runs intake again.
  9. Only the proven commit is deleted: a commit that lands on the branch
     after the proof -- before the repo lock is taken, or after the tip is
     re-read under it -- keeps the branch, and the log says its tip moved.
 10. A proven branch checked out in the dev tree is not deleted.
 11. The remedies printed for a kept local branch and a kept remote branch
     run as printed when the dev tree's path holds a space, and read as
     before when it does not.

The repair runs through the real overwatch_protocol.sh (repo lock and HALT
handling) in a throwaway kanban root; overwatch_log_action is replaced by a
recorder and git by a function that logs every call and answers push and
ls-remote itself from a file holding the remote branch's tip.
Every path lives under tmp_path.
"""

from __future__ import annotations

import pathlib
import subprocess
import textwrap

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.failing_intake import failing_intake
from tests.unit.shell_harness import printed_remedy, run_bash, run_printed_remedy

_CHECK = "scripts/lib/overwatch-checks/check-orphan-rc-branches.sh"
_PROTOCOL = "scripts/lib/overwatch_protocol.sh"
_PROJECT = "orphan-fixture"
_BRANCH = "ai_rc/v1.0.0"
_TAG = "ai_v1.0.0"


@pytest.fixture(autouse=True)
def _require_git() -> None:
    require_binary("git", label="overwatch-orphan-rc-branch-cleanup")


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path: pathlib.Path, *, squash_released: bool) -> pathlib.Path:
    """ai_main plus ai_rc/v1.0.0 one commit ahead; ai_v1.0.0 tags main after the release."""
    repo = tmp_path / "dev"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=ai_main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    _git(repo, "checkout", "-q", "-b", _BRANCH)
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature")
    _git(repo, "checkout", "-q", "ai_main")
    if squash_released:
        _git(repo, "merge", "--squash", _BRANCH)
        _git(repo, "commit", "-m", "Release v1.0.0")
    else:
        (repo / "other.txt").write_text("unrelated\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Release v1.0.0 without the RC's work")
    _git(repo, "tag", _TAG)
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    return repo


def _kanban(tmp_path: pathlib.Path, repo: pathlib.Path, push: str, remote_name: str = "") -> pathlib.Path:
    root = tmp_path / "kanban"
    proj = root / "projects" / _PROJECT
    (proj / "overwatch" / "backups").mkdir(parents=True)
    (proj / "bugs").mkdir()
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority = 1\n", encoding="utf-8")
    remote_line = f"git_remote_name={remote_name}\n" if remote_name else ""
    (proj / "project.cfg").write_text(
        f"[project]\nproject_name={_PROJECT}\ndev_tree_path={repo}\nbranch_prefix=ai_\npush_to_remote={push}\n"
        + remote_line,
        encoding="utf-8",
    )
    (proj / "release-state.md").write_text("# Release State\n\n## Active RC\nnone\n", encoding="utf-8")
    return root


def _sweep(tmp_path: pathlib.Path, root: pathlib.Path, after_source: str = ""):
    """Run one sweep; *after_source* is bash run after the check is sourced."""
    proj = root / "projects" / _PROJECT
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {_PROTOCOL}
        overwatch_log_action() {{
            printf '%s\\t%s\\t%s\\n' "$3" "$2" "$5" >> "{proj}/overwatch/actions.log"
        }}
        overwatch_backup_file() {{ return 0; }}
        git() {{
            printf '%s\\n' "$*" >> "{tmp_path}/git-calls.log"
            case " $* " in
                *" push "*|*" ls-remote "*) _stub_remote "$@"; return ;;
            esac
            command git "$@"
        }}
        # The remote: {tmp_path}/remote-tip holds its branch's tip (no file,
        # no branch). A push leased on another commit is refused as git does.
        _stub_remote() {{
            local tip="" arg lease=""
            [[ -f "{tmp_path}/remote-tip" ]] && tip="$(< "{tmp_path}/remote-tip")"
            case " $* " in
                *" ls-remote "*)
                    [[ -z "${{tip}}" ]] || printf '%s\\trefs/heads/%s\\n' "${{tip}}" "{_BRANCH}"
                    return 0 ;;
            esac
            for arg in "$@"; do
                case "${{arg}}" in --force-with-lease=*:*) lease="${{arg##*:}}" ;; esac
            done
            if [[ -n "${{lease}}" && "${{lease}}" != "${{tip}}" ]]; then
                printf ' ! [rejected]        {_BRANCH} (stale info)\\n' >&2
                return 1
            fi
            rm -f "{tmp_path}/remote-tip"
        }}
        export KANBAN_ROOT="{root}"
        export OVERWATCH_PROJECT="{_PROJECT}"
        export PGAI_AGENT_KANBAN_ROOT_PATH="{root}"
        export PGAI_AGENT_KANBAN_TEMP_DIR="{tmp_path}/tmp"
        source {_CHECK}
        {after_source}
        overwatch_check_orphan_rc_branches
    """)
    result = run_bash(tmp_path, script, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    calls = (tmp_path / "git-calls.log").read_text(encoding="utf-8") if (tmp_path / "git-calls.log").exists() else ""
    log = (
        (proj / "overwatch" / "actions.log").read_text(encoding="utf-8")
        if (proj / "overwatch" / "actions.log").exists()
        else ""
    )
    return result, calls, log


def _branches(repo: pathlib.Path) -> list[str]:
    return _git(repo, "branch", "--list", "--format=%(refname:short)").splitlines()


def test_squash_released_branch_is_deleted_and_a_local_only_project_never_pushes(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "false")
    assert _git(repo, "rev-parse", f"{_BRANCH}^{{tree}}") == _git(repo, "rev-parse", f"{_TAG}^{{tree}}")
    proven = _git(repo, "rev-parse", _BRANCH)

    result, calls, log = _sweep(tmp_path, root)

    assert _BRANCH not in _branches(repo), result.stderr
    assert "local-branch-deleted" in log, log
    assert f"update-ref -d refs/heads/{_BRANCH} {proven}" in calls, calls
    assert "remote-branch-delete-skipped" in log, log
    assert not [c for c in calls.splitlines() if " push " in f" {c} "], calls
    assert not (root / "projects" / _PROJECT / "HALT").exists()


def _inbox_entries(root: pathlib.Path) -> list[str]:
    inbox = root / "projects" / _PROJECT / "operator-inbox.md"
    text = inbox.read_text(encoding="utf-8") if inbox.exists() else ""
    return [line for line in text.splitlines() if line.startswith("### INBOX-")]


@pytest.mark.parametrize("remote_name", ["", "upstream"], ids=["default-origin", "git-remote-name"])
def test_pushing_project_deletes_the_branch_on_its_remote_at_the_proven_tip(
    tmp_path: pathlib.Path, remote_name: str
) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "true", remote_name)
    remote = remote_name or "origin"
    proven = _git(repo, "rev-parse", _BRANCH)
    (tmp_path / "remote-tip").write_text(proven, encoding="utf-8")

    result, calls, log = _sweep(tmp_path, root)

    assert _BRANCH not in _branches(repo), result.stderr
    lease = f"push --force-with-lease=refs/heads/{_BRANCH}:{proven} {remote} :refs/heads/{_BRANCH}"
    assert f"-C {repo} {lease}" in calls, calls
    assert not (tmp_path / "remote-tip").exists(), "the remote branch is deleted"
    assert "remote-branch-deleted" in log and "kept" not in log, log
    assert not _inbox_entries(root)


def test_a_remote_branch_at_another_commit_is_kept_and_reported_once(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "true")
    proven = _git(repo, "rev-parse", _BRANCH)
    later = _git(repo, "commit-tree", f"{proven}^{{tree}}", "-p", proven, "-m", "pushed from another clone")
    (tmp_path / "remote-tip").write_text(later, encoding="utf-8")

    result, calls, log = _sweep(tmp_path, root)

    assert _BRANCH not in _branches(repo), "the proven local branch is still deleted"
    assert f"push --force-with-lease=refs/heads/{_BRANCH}:{proven} origin :refs/heads/{_BRANCH}" in calls, calls
    assert (tmp_path / "remote-tip").read_text(encoding="utf-8") == later, "the remote branch is kept"
    assert "remote-branch-deleted" not in log and "remote-branch-delete-failed" not in log, log
    assert "remote-branch-kept-tip-differs" in log, log
    assert f"kept: the delete was leased on the proven commit {proven} and the remote tip is {later}" in log, log
    assert f"remote branch kept: origin/{_BRANCH} is at {later}, not the proven commit {proven}" in result.stderr
    assert "overwatch.orphan_rc_remote_branch_kept" in result.stderr, result.stderr
    entries = _inbox_entries(root)
    assert entries == ["### INBOX-0001"], result.stderr
    inbox = (root / "projects" / _PROJECT / "operator-inbox.md").read_text(encoding="utf-8")
    assert f"origin/{_BRANCH}" in inbox and later in inbox
    assert "operator inbox INBOX-0001 names it" in log, log
    assert not list((root / "projects" / _PROJECT / "bugs").glob("BUG-*.md")), "a kept remote branch is not a bug"
    assert not (root / "projects" / _PROJECT / "HALT").exists()

    (tmp_path / "git-calls.log").unlink()
    second, second_calls, _second_log = _sweep(tmp_path, root)

    assert " push " not in f" {second_calls} ", second_calls
    assert _inbox_entries(root) == entries, second.stderr


def test_a_remote_without_the_branch_needs_no_delete(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "true")

    result, calls, log = _sweep(tmp_path, root)

    assert _BRANCH not in _branches(repo), result.stderr
    assert f"ls-remote origin refs/heads/{_BRANCH}" in calls, calls
    assert "remote-branch-absent" in log and "kept" not in log and "delete-failed" not in log, log
    assert not _inbox_entries(root)


def test_unprovable_branch_is_reported_once_and_never_retried(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=False)
    root = _kanban(tmp_path, repo, "false")
    bugs = root / "projects" / _PROJECT / "bugs"

    first, first_calls, first_log = _sweep(tmp_path, root)

    assert _BRANCH in _branches(repo), first.stderr
    filed = sorted(p.name for p in bugs.glob("BUG-*.md"))
    assert len(filed) == 1, first.stderr
    assert _BRANCH in (bugs / filed[0]).read_text(encoding="utf-8")
    assert "orphan-rc-branch-reported" in first_log, first_log
    assert "branch -D" not in first_calls and "update-ref -d" not in first_calls

    (tmp_path / "git-calls.log").unlink()
    second, second_calls, _second_log = _sweep(tmp_path, root)

    assert sorted(p.name for p in bugs.glob("BUG-*.md")) == filed, "no second bug"
    assert "already reported at its current tip; not retried" in second.stderr
    assert "branch -D" not in second_calls and "update-ref -d" not in second_calls
    assert _BRANCH in _branches(repo)
    assert not (root / "projects" / _PROJECT / "HALT").exists()


_SLUG = "orphan-rc-branch-ai-rc-v1-0-0-not-deleted"


def _archive_bug(root: pathlib.Path, number: int) -> None:
    """Put a closed bug holding *number* in the project's archive."""
    archived = root / "archive" / _PROJECT / "bugs"
    archived.mkdir(parents=True)
    (archived / f"BUG-{number:04d}-archived-defect.md").write_text(
        f"# BUG-{number:04d}-archived-defect\n\n## Status\ndone\n", encoding="utf-8"
    )


def _commit_on(repo: pathlib.Path, branch: str, name: str) -> None:
    _git(repo, "checkout", "-q", branch)
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", name)
    _git(repo, "checkout", "-q", "ai_main")


def test_unprovable_branch_report_is_deposited_through_intake_past_an_archived_number(
    tmp_path: pathlib.Path,
) -> None:
    repo = _repo(tmp_path, squash_released=False)
    root = _kanban(tmp_path, repo, "false")
    bugs = root / "projects" / _PROJECT / "bugs"
    (bugs / "BUG-0001-earlier-defect.md").write_text("# BUG-0001-earlier-defect\n\n## Status\nopen\n", encoding="utf-8")
    _archive_bug(root, 2)

    result, _calls, log = _sweep(tmp_path, root)

    filed = sorted(p.name for p in bugs.glob("BUG-*.md"))
    assert filed == ["BUG-0001-earlier-defect.md", f"BUG-0003-{_SLUG}.md"], result.stderr
    text = (bugs / filed[1]).read_text(encoding="utf-8")
    assert text.startswith(f"# BUG-0003-{_SLUG}: Orphan RC branch {_BRANCH} not deleted\n"), text
    assert "## Status\nopen\n" in text
    assert "\tBUG-0003\tintake" in (bugs / ".bug-claims.log").read_text(encoding="utf-8")
    assert f"bug filed: {bugs / filed[1]}" in log, log
    assert not list((tmp_path / "tmp").glob("overwatch-bug-draft.*")), "the staged draft is removed"


def test_re_report_of_a_branch_with_a_live_bug_is_refused_as_a_duplicate(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=False)
    root = _kanban(tmp_path, repo, "false")
    bugs = root / "projects" / _PROJECT / "bugs"
    marker = root / "projects" / _PROJECT / "overwatch" / "orphan-rc-reported" / "ai_rc__v1.0.0"
    _archive_bug(root, 1)

    first, _calls, _log = _sweep(tmp_path, root)
    filed = sorted(p.name for p in bugs.glob("BUG-*.md"))
    assert filed == [f"BUG-0002-{_SLUG}.md"], first.stderr

    # The branch moves on, so the next sweep reports it again: the same defect.
    _commit_on(repo, _BRANCH, "later.txt")
    second, second_calls, second_log = _sweep(tmp_path, root)

    assert sorted(p.name for p in bugs.glob("BUG-*.md")) == filed, "no second bug"
    assert "intake.same_defect" in second.stderr
    assert "same defect as BUG-0002" in second.stderr
    assert f"already filed: {bugs / filed[0]}" in second_log, second_log
    tip = _git(repo, "rev-parse", _BRANCH)
    assert marker.read_text(encoding="utf-8").splitlines() == [tip, str(bugs / filed[0])]
    assert "update-ref -d" not in second_calls and _BRANCH in _branches(repo)

    third, _calls, _log = _sweep(tmp_path, root)
    assert "already reported at its current tip; not retried" in third.stderr


def test_unprovable_branches_of_two_versions_each_get_their_own_bug(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=False)
    _git(repo, "branch", "ai_rc/v1.0.1", "ai_main")
    _commit_on(repo, "ai_rc/v1.0.1", "next-feature.txt")
    _commit_on(repo, "ai_main", "next-release.txt")
    _git(repo, "tag", "ai_v1.0.1")
    root = _kanban(tmp_path, repo, "false")
    bugs = root / "projects" / _PROJECT / "bugs"

    result, _calls, _log = _sweep(tmp_path, root)

    assert sorted(p.name for p in bugs.glob("BUG-*.md")) == [
        f"BUG-0001-{_SLUG}.md",
        "BUG-0002-orphan-rc-branch-ai-rc-v1-0-1-not-deleted.md",
    ], result.stderr


def test_failed_deposit_records_nothing_and_the_next_sweep_reports_again(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=False)
    root = _kanban(tmp_path, repo, "false")
    bugs = root / "projects" / _PROJECT / "bugs"
    marker = root / "projects" / _PROJECT / "overwatch" / "orphan-rc-reported" / "ai_rc__v1.0.0"
    stub = failing_intake(tmp_path)

    first, _calls, first_log = _sweep(tmp_path, root, stub.shell_override)

    assert stub.calls() == 1, first.stderr
    assert not marker.exists(), "a report that filed nothing must not mark the branch reported"
    assert "orphan-rc-branch-report-failed" in first_log, first_log
    assert "the next sweep reports it again" in first.stderr
    assert not list(bugs.glob("BUG-*.md"))
    assert _BRANCH in _branches(repo)

    second, _calls, _log = _sweep(tmp_path, root, stub.shell_override)

    assert stub.calls() == 2, f"the next sweep runs intake again\n{second.stderr}"
    assert "already reported at its current tip" not in second.stderr
    assert not marker.exists()
    assert _BRANCH in _branches(repo)


def _late_commit_after(function: str, repo: pathlib.Path) -> str:
    """Bash that wraps *function* so a commit lands on the RC branch right after it returns."""
    return textwrap.dedent(f"""\
        eval "_hooked_{function}() $(declare -f {function} | tail -n +2)"
        {function}() {{
            local hooked_rc=0
            _hooked_{function} "$@" || hooked_rc=$?
            command git -C "{repo}" checkout -q {_BRANCH}
            printf 'late\\n' > "{repo}/late.txt"
            command git -C "{repo}" add late.txt
            command git -C "{repo}" commit -q -m late
            command git -C "{repo}" checkout -q ai_main
            return "${{hooked_rc}}"
        }}
    """)


@pytest.mark.parametrize(
    "hooked",
    ["_corb_release_proven", "_corb_checked_out_at"],
    ids=["moved-before-the-lock", "moved-after-the-re-read"],
)
def test_a_branch_whose_tip_moves_after_the_proof_is_kept(tmp_path: pathlib.Path, hooked: str) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "true")
    proven = _git(repo, "rev-parse", _BRANCH)

    result, calls, log = _sweep(tmp_path, root, _late_commit_after(hooked, repo))

    late = _git(repo, "rev-parse", _BRANCH)
    assert late != proven and _git(repo, "log", "-1", "--format=%s", _BRANCH) == "late", result.stderr
    assert "local-branch-kept-tip-moved" in log and "local-branch-deleted" not in log, log
    assert f"its tip moved from {proven} to {late}" in log, log
    assert "overwatch.orphan_rc_branch_tip_moved" in result.stderr, result.stderr
    assert " push " not in f" {calls} ", "a kept branch is never deleted on the remote"
    # Moved after the re-read, the pinned delete itself is what refuses.
    assert (f"update-ref -d refs/heads/{_BRANCH} {proven}" in calls) == (hooked == "_corb_checked_out_at"), calls
    assert "found 1 orphan(s), deleted 0" in result.stderr, result.stderr
    assert not list((root / "projects" / _PROJECT / "bugs").glob("BUG-*.md")), "a moved tip is not a failure"
    assert not (root / "projects" / _PROJECT / "HALT").exists()


def test_a_proven_branch_checked_out_in_the_dev_tree_is_not_deleted(tmp_path: pathlib.Path) -> None:
    repo = _repo(tmp_path, squash_released=True)
    root = _kanban(tmp_path, repo, "false")
    _git(repo, "checkout", "-q", _BRANCH)

    result, calls, log = _sweep(tmp_path, root)

    assert _BRANCH in _branches(repo) and _git(repo, "branch", "--show-current") == _BRANCH, result.stderr
    assert "update-ref -d" not in calls, calls
    assert f"checked out at {repo}" in log and "local-branch-delete-failed" in log, result.stderr


#: Run before a printed remedy: git -C enters the directory as git would
#: (a split path fails with "No such file or directory"), and ls-remote
#: answers locally instead of contacting a remote.
_LS_REMOTE_STUB = (
    'git() { if [[ "$1" == -C ]]; then cd "$2" || return; shift 2; fi; '
    '[[ "$1" == ls-remote ]] && { echo "$*"; return 0; }; command git "$@"; }'
)


@pytest.mark.parametrize("base_dir", ["plain", "sp ace/k 3"])
def test_the_kept_branch_remedies_run_as_printed_whatever_the_root_path_holds(
    tmp_path: pathlib.Path, base_dir: str
) -> None:
    remote_case = tmp_path / base_dir / "remote"
    remote_case.mkdir(parents=True)
    repo = _repo(remote_case, squash_released=True)
    root = _kanban(remote_case, repo, "true")
    proven = _git(repo, "rev-parse", _BRANCH)
    later = _git(repo, "commit-tree", f"{proven}^{{tree}}", "-p", proven, "-m", "pushed from another clone")
    (remote_case / "remote-tip").write_text(later, encoding="utf-8")

    result, _calls, _log = _sweep(remote_case, root)

    key = "overwatch.orphan_rc_remote_branch_kept"
    if " " not in base_dir:
        assert printed_remedy(result.stderr, key) == f"git -C {repo} ls-remote origin refs/heads/{_BRANCH}"
    ran = run_printed_remedy(tmp_path, result.stderr, key, prelude=_LS_REMOTE_STUB)
    assert ran.returncode == 0 and "No such file or directory" not in ran.stderr, ran.stderr
    assert ran.stdout.strip() == f"ls-remote origin refs/heads/{_BRANCH}", ran.stdout

    moved_case = tmp_path / base_dir / "moved"
    moved_case.mkdir(parents=True)
    repo = _repo(moved_case, squash_released=True)
    root = _kanban(moved_case, repo, "true")

    result, _calls, _log = _sweep(moved_case, root, _late_commit_after("_corb_release_proven", repo))

    key = "overwatch.orphan_rc_branch_tip_moved"
    if " " not in base_dir:
        assert printed_remedy(result.stderr, key) == f"git -C {repo} for-each-ref refs/heads/{_BRANCH}"
    ran = run_printed_remedy(tmp_path, result.stderr, key)
    assert ran.returncode == 0 and "No such file or directory" not in ran.stderr, ran.stderr
    assert f"refs/heads/{_BRANCH}" in ran.stdout, ran.stdout
