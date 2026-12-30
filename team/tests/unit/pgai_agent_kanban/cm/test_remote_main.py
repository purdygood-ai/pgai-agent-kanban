"""Tests of team/pgai_agent_kanban/cm/remote_main.py: how local main takes the remote's main in."""

from __future__ import annotations

import shlex

import pytest

from pgai_agent_kanban.cm import cancel, remote_main
from pgai_agent_kanban.cm.ignored_files import KEPT_FOLDER, put_back
from pgai_agent_kanban.cm.remote_main import ConflictInbox, ReleaseToSquash, RemoteMainError, take_in_remote_main
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.throwaway_repo import ThrowawayRepo

MAIN = "ai_main"
REMOTE_MAIN = f"origin/{MAIN}"
MERGE_SUBJECT = f"Merge origin/{MAIN} into {MAIN}"
VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
TAG = f"ai_{VERSION}"
THEIRS = "colleague: theirs"


def _take_in(repo: ThrowawayRepo, **options) -> str:
    lines: list[str] = []
    return take_in_remote_main(str(repo.tree), "origin", MAIN, out=lines.append, err=lines.append, **options)


def _state(repo: ThrowawayRepo) -> tuple[str, str]:
    return repo.git("rev-parse", "HEAD"), repo.git("status", "--porcelain")


@pytest.mark.rule("REL-23")
@pytest.mark.parametrize("ours", [False, True], ids=["behind", "ahead"])
def test_a_main_with_no_commit_the_remote_lacks_is_fast_forwarded_without_a_merge_commit(throwaway_repo, ours):
    if ours:
        expected = throwaway_repo.commit("ours.txt", "ours\n", "Release v1.4.0")
    else:
        expected = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", THEIRS)

    outcome = _take_in(throwaway_repo)

    assert outcome == remote_main.FAST_FORWARDED
    assert throwaway_repo.git("rev-parse", MAIN) == expected
    assert throwaway_repo.git("log", "--merges", "--format=%H") == ""


@pytest.mark.rule("REL-23")
def test_a_main_and_a_remote_main_with_commits_of_their_own_are_merged_and_main_then_pushes(throwaway_repo):
    ours = throwaway_repo.commit("work.txt", "work\n", "Release v1.4.0")
    throwaway_repo.git("tag", TAG)
    throwaway_repo.git("push", "-q", "origin", f"refs/tags/{TAG}")
    theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", THEIRS)

    outcome = _take_in(throwaway_repo)

    assert outcome == remote_main.MERGED
    assert throwaway_repo.git("log", "-1", "--format=%s%n%P", MAIN).split("\n") == [MERGE_SUBJECT, f"{ours} {theirs}"]
    throwaway_repo.git("push", "-q", "origin", MAIN)
    assert throwaway_repo.remote_git("rev-parse", MAIN) == throwaway_repo.git("rev-parse", MAIN)
    assert throwaway_repo.remote_git("rev-parse", TAG) == ours


@pytest.mark.rule("REL-23")
def test_a_fast_forward_that_works_runs_one_git_command_through_the_cancel_runner(throwaway_repo, monkeypatch):
    throwaway_repo.commit_on_remote("theirs.txt", "hello\n", THEIRS)
    real, calls = cancel._run_git, []

    def recording(repo, args):
        calls.append(args)
        return real(repo, args)

    monkeypatch.setattr(cancel, "_run_git", recording)

    _take_in(throwaway_repo)

    assert calls == [["merge", "--ff-only", REMOTE_MAIN]]


@pytest.mark.rule("REL-23")
def test_a_merge_that_conflicts_is_aborted_and_writes_one_inbox_entry_once(tmp_path, throwaway_repo):
    throwaway_repo.commit("README.md", "# Demo v1.4.0\n", "Release v1.4.0")
    throwaway_repo.commit_on_remote("README.md", "# Their demo\n", THEIRS)
    before = _state(throwaway_repo)
    sandbox = ArchiveSandbox(tmp_path)
    inbox = ConflictInbox(str(sandbox.root), sandbox.project, "v1.5.0")

    refusals = []
    for _try in range(2):
        with pytest.raises(RemoteMainError) as refusal:
            _take_in(throwaway_repo, inbox=inbox)
        refusals.append(refusal.value)

    assert [(r.error, r.paths, r.exit_code) for r in refusals] == [("remote_main.conflict", ("README.md",), 1)] * 2
    assert all("remedy:" in r.text for r in refusals)
    assert _state(throwaway_repo) == before
    (entry,) = list_open(OpsContext(sandbox.root), sandbox.project)
    assert "README.md" in entry.question
    assert "open-rc.sh" in entry.how_to_answer


@pytest.mark.rule("REL-23")
def test_a_rewritten_remote_main_is_not_merged_and_main_does_not_move(throwaway_repo):
    released = throwaway_repo.commit("work.txt", "work\n", "Release v1.4.0")
    throwaway_repo.git("push", "-q", "origin", MAIN)
    throwaway_repo.git("fetch", "-q", "origin")
    # Somebody resets the remote's main to before the release and commits on it.
    throwaway_repo.git("checkout", "-q", "-b", "rewrite", f"{released}^")
    throwaway_repo.commit("theirs.txt", "hello\n", "colleague: theirs")
    throwaway_repo.git("push", "-q", "--force", "origin", f"rewrite:{MAIN}")
    throwaway_repo.git("checkout", "-q", MAIN)
    throwaway_repo.git("branch", "-q", "-D", "rewrite")
    throwaway_repo.git("fetch", "-q", "origin")
    before = _state(throwaway_repo)

    with pytest.raises(RemoteMainError) as refusal:
        _take_in(throwaway_repo)

    assert refusal.value.error == "remote_main.rewritten"
    assert released[:12] in refusal.value.text
    assert _state(throwaway_repo) == before


@pytest.mark.rule("REL-23")
def test_a_release_takes_its_unfinished_commits_off_main_before_the_merge(throwaway_repo):
    base = throwaway_repo.git("rev-parse", MAIN)
    throwaway_repo.git("checkout", "-q", "-b", RC_BRANCH)
    throwaway_repo.commit("feature.txt", "feature\n", "a feature")
    throwaway_repo.git("checkout", "-q", MAIN)
    throwaway_repo.git("merge", "-q", "--squash", RC_BRANCH)
    throwaway_repo.git("commit", "-q", "-m", f"Release {VERSION}")
    theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", THEIRS)

    outcome = _take_in(throwaway_repo, release=ReleaseToSquash(VERSION, RC_BRANCH, TAG))

    assert outcome == remote_main.FAST_FORWARDED
    assert throwaway_repo.git("rev-parse", MAIN) == theirs
    assert throwaway_repo.git("log", "--format=%s", f"{base}..{MAIN}") == "colleague: theirs"


@pytest.mark.rule("REL-23")
def test_a_conflict_after_an_unfinished_release_came_off_puts_main_back(throwaway_repo):
    throwaway_repo.commit("other.txt", "ours\n", "an unpushed commit the RC was cut from")
    throwaway_repo.git("checkout", "-q", "-b", RC_BRANCH)
    throwaway_repo.commit("feature.txt", "feature\n", "a feature")
    throwaway_repo.git("checkout", "-q", MAIN)
    throwaway_repo.git("merge", "-q", "--squash", RC_BRANCH)
    throwaway_repo.git("commit", "-q", "-m", f"Release {VERSION}")
    throwaway_repo.commit_on_remote("other.txt", "theirs\n", THEIRS)
    before = _state(throwaway_repo)

    with pytest.raises(RemoteMainError) as refusal:
        _take_in(throwaway_repo, release=ReleaseToSquash(VERSION, RC_BRANCH, TAG))

    assert refusal.value.error == "remote_main.conflict"
    assert _state(throwaway_repo) == before


@pytest.mark.rule("REL-23")
def test_a_remote_main_that_cannot_be_read_stops_with_main_unmoved(throwaway_repo):
    throwaway_repo.git("update-ref", "-d", f"refs/remotes/{REMOTE_MAIN}")
    before = _state(throwaway_repo)

    with pytest.raises(RemoteMainError) as refusal:
        _take_in(throwaway_repo)

    assert (refusal.value.error, refusal.value.exit_code) == ("remote_main.git_failed", 1)
    assert _state(throwaway_repo) == before


@pytest.mark.rule("REL-23")
def test_the_command_line_exits_1_with_the_key_on_stderr_when_it_stops(throwaway_repo, capsys):
    throwaway_repo.commit("README.md", "# Ours\n", "Release v1.4.0")
    throwaway_repo.commit_on_remote("README.md", "# Theirs\n", THEIRS)

    code = remote_main.main(["--repo", str(throwaway_repo.tree), "--remote", "origin", "--main-branch", MAIN])

    assert code == 1
    assert "remote_main.conflict" in capsys.readouterr().err


@pytest.mark.rule("REL-35")
def test_an_ignored_file_the_remotes_main_brings_is_copied_before_main_takes_it_in(throwaway_repo):
    throwaway_repo.commit(".gitignore", "local.cfg\n", "each machine keeps its own local.cfg")
    throwaway_repo.git("push", "-q", "origin", MAIN)
    throwaway_repo.commit_on_remote(".gitignore", "", THEIRS)
    throwaway_repo.commit_on_remote("local.cfg", "shipped\n", THEIRS)
    (throwaway_repo.tree / "local.cfg").write_text("host=my-own-machine\n", encoding="utf-8")
    lines: list[str] = []

    _take_in(throwaway_repo)
    put_back(str(throwaway_repo.tree), lines.append)

    (copy,) = [path for path in (throwaway_repo.tree / ".git" / KEPT_FOLDER).rglob("*") if path.is_file()]
    assert copy.read_text(encoding="utf-8") == "host=my-own-machine\n"
    (line,) = lines
    assert shlex.quote(str(copy)) in line
