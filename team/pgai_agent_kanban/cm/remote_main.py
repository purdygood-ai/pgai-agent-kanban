"""
remote_main.py — bring the remote's main, already fetched, into the checked-out local main.

Every release command that updates local main from the project's remote
calls :func:`take_in_remote_main`: ``open-rc.sh`` (through the command line
below), Step 5 of ``cm/release.sh`` (``cm_release_squash_to_main``, also
through the command line), ``ship-rc`` (:mod:`pgai_agent_kanban.cm.ship`,
Step 3) and ``cancel-rc`` (:mod:`pgai_agent_kanban.cm.cancel`, in process).

What it does, given ``<remote>/<main>`` (the remote-tracking ref, read
locally -- nothing here fetches):

* First, each ignored file the remote's main tracks a
  file in the place of is copied (:func:`pgai_agent_kanban.cm.ignored_files.set_aside`);
  the calling command puts the copies back when it ends.
* Then ``git merge --ff-only <remote>/<main>``, its output shown as git
  prints it. When local main already holds the remote's main, or is behind
  it, that is all: nothing changes, or main is fast-forwarded with no merge
  commit.
* When each side holds a commit the other lacks, a merge commit
  ``Merge <remote>/<main> into <main>`` (``git merge --ff -m``). A merge and
  not a rebase: a release tag already on the remote names the commits a
  rebase would replace.
* Before that merge, a caller about to squash a release (*release*) has
  what an interrupted run of that same release left on local main taken off
  first (:func:`pgai_agent_kanban.cm.cancel.find_unfinished_release` and
  :func:`~pgai_agent_kanban.cm.cancel.take_unfinished_release_off_main`), so
  the merge commit never sits on top of commits a later ``cancel-rc`` has
  to take off main.
* A merge that conflicts is aborted (``git merge --abort``); main, the
  working tree, and main's commit before any unfinished release was taken
  off, are as they were. :class:`RemoteMainError` ``remote_main.conflict``
  names the conflicting files. With *inbox* given (``open-rc.sh``), one
  operator inbox entry names them and the command to run again; a second
  try finds that entry open and adds none.
* When the remote's main was rewritten -- the reflog of
  ``refs/remotes/<remote>/<main>`` names a commit local main took from it
  that the remote's main no longer holds -- nothing is merged
  (``remote_main.rewritten``): a merge would bring back what somebody took
  out of the remote's main.
* Any other failure of the fast-forward (no such ref, an uncommitted change
  in the way) shows git's output and stops (``remote_main.git_failed``).

Git runs through :func:`pgai_agent_kanban.cm.cancel._run_git`, looked up at
call time, so a stand-in a test puts there sees every git command.

Command line (exit 0 when main holds the remote's main; when it stopped, a
dual-channel block on stderr and exit 1, or git's own exit code when git
failed; argparse exits 2 on a usage error)::

    python3 -m pgai_agent_kanban.cm.remote_main --repo /path/to/dev-tree \\
        --remote origin --main-branch ai_main \\
        [--release-version v1.2.3 --rc-branch ai_rc/v1.2.3 --tag ai_v1.2.3] \\
        [--kanban-root /path/to/kanban --project pgai-agent-kanban --version v1.2.3]

The three ``--release-*``/``--rc-branch``/``--tag`` options name the release
about to squash; the three ``--kanban-root``/``--project``/``--version``
options ask for the inbox entry ``open-rc.sh`` writes on a conflict.
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import shlex
import subprocess
import sys
from collections.abc import Callable

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm import cancel as _cancel  # noqa: E402
from pgai_agent_kanban.cm import ignored_files as _ignored_files  # noqa: E402
from pgai_agent_kanban.lib.error_contract import format_error_contract  # noqa: E402
from pgai_agent_kanban.ops.errors import CliRefusal  # noqa: E402

__all__ = [
    "FAST_FORWARDED",
    "MERGED",
    "ConflictInbox",
    "ReleaseToSquash",
    "RemoteMainError",
    "merge_message",
    "take_in_remote_main",
]

#: Local main held the remote's main already, or was fast-forwarded to it.
FAST_FORWARDED = "fast-forwarded"
#: Local main took the remote's main in with a merge commit.
MERGED = "merged"

Writer = Callable[[str], None]


class RemoteMainError(CliRefusal):
    """Local main did not take the remote's main in; main and the working tree are as they were.

    Attributes:
        error:     ``remote_main.conflict``, ``remote_main.rewritten`` or ``remote_main.git_failed``.
        text:      The dual-channel block to print to stderr.
        exit_code: git's own exit code for ``remote_main.git_failed``, else 1.
        paths:     The conflicting files (``remote_main.conflict`` only).
    """

    def __init__(self, error: str, text: str, paths: tuple[str, ...] = (), exit_code: int = 1) -> None:
        super().__init__(error, text, exit_code)
        self.paths = paths


@dataclasses.dataclass(frozen=True)
class ReleaseToSquash:
    """The release a caller is about to squash into main."""

    version: str
    rc_branch: str
    tag: str


@dataclasses.dataclass(frozen=True)
class ConflictInbox:
    """Where ``open-rc.sh`` records a conflicting merge: one inbox entry for *project*'s open of *version*."""

    kanban_root: str
    project: str
    version: str


def merge_message(remote: str, main_branch: str) -> str:
    """The subject of the merge commit that takes ``<remote>/<main>`` into *main_branch*."""
    return f"Merge {remote}/{main_branch} into {main_branch}"


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return _cancel._run_git(repo, list(args))


def _show(done: subprocess.CompletedProcess, out: Writer, err: Writer) -> None:
    if done.stdout:
        out(done.stdout)
    if done.stderr:
        err(done.stderr)


def _commit_of(repo: str, ref: str) -> str:
    done = _git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    return done.stdout.strip() if done.returncode == 0 else ""


def _rewritten_commit(repo: str, remote_ref: str, target: str) -> str:
    """A commit the remote's main held, local main took, and the remote's main no longer holds; "" when none."""
    seen = _git(repo, "log", "-g", "--format=%H", remote_ref, "--")
    if seen.returncode != 0 or not seen.stdout.strip():
        return ""
    only_local = _git(repo, "rev-list", "HEAD", "--not", target, "--")
    if only_local.returncode != 0:
        return ""
    ours = set(only_local.stdout.split())
    return next((sha for sha in seen.stdout.split() if sha in ours), "")


def _conflict_entry(inbox: ConflictInbox, repo: str, target: str, main_branch: str, paths: tuple[str, ...]) -> str:
    """Write the open's inbox entry once; its ID, or a line saying why it was not written."""
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.ops.errors import ContractError
    from pgai_agent_kanban.overwatch import inbox as operator_inbox
    from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command

    ctx = OpsContext(kanban_root=inbox.kanban_root)
    rerun = installed_script_command(ctx.kanban_root, "cm/open-rc.sh", "--project", inbox.project, inbox.version)
    listing = installed_script_command(ctx.kanban_root, "inbox.sh", "--project", inbox.project, "list")
    merge = f"git -C {shlex.quote(repo)} merge {shlex.quote(target)}"
    try:
        entry = operator_inbox.write_entry(
            ctx,
            inbox.project,
            source=f"rc:{inbox.version}",
            question=(
                f"{main_branch} and {target} each hold commits the other lacks, and taking {target} into "
                f"{main_branch} conflicts in {', '.join(paths)}. How should those files be merged?"
            ),
            meanwhile=(
                f"Did not open {inbox.version}: the merge was aborted, so {main_branch} and the working tree are as "
                "they were, and the open was rolled back."
            ),
            how_to_answer=(
                f"Merge by hand with `{merge}`, resolve {', '.join(paths)}, commit, then run `{rerun}`. "
                f"List this entry with `{listing}` and close it with the same script's close command."
            ),
            once=True,
        )
    except ContractError as exc:
        return f"the operator inbox entry was not written: {exc.error}: {exc.message}"
    return f"operator inbox entry {entry.entry_id}"


def take_in_remote_main(
    repo: str,
    remote: str,
    main_branch: str,
    *,
    out: Writer,
    err: Writer,
    release: ReleaseToSquash | None = None,
    inbox: ConflictInbox | None = None,
) -> str:
    """Bring ``<remote>/<main_branch>`` into the checked-out *main_branch* of *repo* (see the module docstring).

    Args:
        repo:        The repository; *main_branch* is checked out there.
        remote:      The remote whose tracking ref is taken in.
        main_branch: The (prefixed) main branch.
        out, err:    Receive git's stdout / stderr and the narration.
        release:     The release the caller is about to squash, whose
                     unfinished commits come off main before a merge.
        inbox:       Write one operator inbox entry when the merge conflicts.

    Returns:
        :data:`FAST_FORWARDED` or :data:`MERGED`.

    Raises:
        RemoteMainError: the merge conflicted, the remote's main was
            rewritten, or git failed; main and the working tree are as
            they were.
    """
    target = f"{remote}/{main_branch}"
    _ignored_files.set_aside(repo, [target], lambda line: err(line + "\n"), lambda line: out(line + "\n"))
    fast_forward = _git(repo, "merge", "--ff-only", target)
    if fast_forward.returncode == 0:
        _show(fast_forward, out, err)
        return FAST_FORWARDED

    head, theirs = _commit_of(repo, "HEAD"), _commit_of(repo, target)
    diverged = bool(head and theirs) and _git(repo, "merge-base", "--is-ancestor", head, theirs).returncode != 0
    if not diverged:
        _show(fast_forward, out, err)
        # BLOCK-WORTHY (docs/blocking-site-census.md): main could not be
        # updated from the remote for a reason a merge does not cure (no
        # such ref, an uncommitted change in the way); the command stops
        # before it acts on a main that does not hold the remote's.
        # CENSUS-ANCHOR: remote-main-git-failed-01
        raise RemoteMainError(
            "remote_main.git_failed",
            format_error_contract(
                "remote_main.git_failed",
                f"git merge --ff-only {target} failed (exit {fast_forward.returncode}) in {repo}, so {main_branch} "
                f"did not take {target} in and nothing was changed; git's own message is above.",
                f"git -C {shlex.quote(repo)} status",
            )
            + "\n",
            exit_code=fast_forward.returncode,
        )

    gone = _rewritten_commit(repo, f"refs/remotes/{target}", theirs)
    if gone:
        # BLOCK-WORTHY (docs/blocking-site-census.md): the remote's main no
        # longer holds a commit local main took from it; merging would put
        # back what somebody took out, so nothing is merged.
        # CENSUS-ANCHOR: remote-main-rewritten-01
        raise RemoteMainError(
            "remote_main.rewritten",
            format_error_contract(
                "remote_main.rewritten",
                f"{target} was rewritten: it no longer holds commit {gone[:12]}, which {main_branch} took from it, "
                f"so nothing was merged and {main_branch} did not move. Decide which history is right before "
                "running the command again.",
                f"git -C {shlex.quote(repo)} log --oneline --graph {shlex.quote(main_branch)} {shlex.quote(target)}",
            )
            + "\n",
        )

    moved = False
    if release is not None:
        found = _cancel.find_unfinished_release(
            repo, release.version, main_branch, release.rc_branch, release.tag, remote
        )
        moved = _cancel.take_unfinished_release_off_main(
            repo, found, lambda line: out(line + "\n"), lambda line: err(line + "\n")
        )

    merged = _git(repo, "merge", "--ff", "--no-edit", "-m", merge_message(remote, main_branch), target)
    _show(merged, out, err)
    if merged.returncode == 0:
        return FAST_FORWARDED if _commit_of(repo, "HEAD") == theirs else MERGED

    listed = _git(repo, "diff", "--name-only", "--diff-filter=U", "-z")
    paths = tuple(sorted(path for path in listed.stdout.split("\0") if path))
    if _commit_of(repo, "MERGE_HEAD"):
        _git(repo, "merge", "--abort")
    if moved:
        _git(repo, "reset", "--keep", head)
    if not paths:
        # BLOCK-WORTHY (docs/blocking-site-census.md): see
        # remote-main-git-failed-01; the merge stopped before it began.
        # CENSUS-ANCHOR: remote-main-merge-failed-01
        raise RemoteMainError(
            "remote_main.git_failed",
            format_error_contract(
                "remote_main.git_failed",
                f"git merge {target} into {main_branch} failed (exit {merged.returncode}) in {repo}, so nothing was "
                "changed; git's own message is above.",
                f"git -C {shlex.quote(repo)} status",
            )
            + "\n",
            exit_code=merged.returncode,
        )
    where = f"; {_conflict_entry(inbox, repo, target, main_branch, paths)}" if inbox is not None else ""
    # BLOCK-WORTHY (docs/blocking-site-census.md): a conflict is never
    # resolved by the release machinery; the merge is aborted so main and
    # the working tree are as they were, and the files are named.
    # CENSUS-ANCHOR: remote-main-conflict-01
    raise RemoteMainError(
        "remote_main.conflict",
        format_error_contract(
            "remote_main.conflict",
            f"{main_branch} and {target} each hold commits the other lacks, and merging them conflicts in "
            f"{', '.join(paths)}; the merge was aborted, so {main_branch} and the working tree are as they "
            f"were{where}. Merge by hand, resolve those files and commit, then run the command again.",
            f"git -C {shlex.quote(repo)} merge -m {shlex.quote(merge_message(remote, main_branch))} "
            f"{shlex.quote(target)}",
        )
        + "\n",
        paths,
    )


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="remote_main",
        description=(
            "Bring the remote's main, already fetched, into the checked-out local main: a fast-forward when "
            "local main has no commit of its own, otherwise a merge commit. A conflicting merge is aborted "
            "and a rewritten remote main is not merged; both exit 1 with main unmoved."
        ),
    )
    parser.add_argument("--repo", required=True, help="the repository, with the main branch checked out")
    parser.add_argument("--remote", required=True, help="the remote, e.g. origin")
    parser.add_argument("--main-branch", required=True, help="the main branch, e.g. ai_main")
    parser.add_argument("--release-version", default="", help="the release about to squash, e.g. v1.2.3")
    parser.add_argument("--rc-branch", default="", help="that release's RC branch, e.g. ai_rc/v1.2.3")
    parser.add_argument("--tag", default="", help="that release's tag, e.g. ai_v1.2.3")
    parser.add_argument("--kanban-root", default="", help="write the open's inbox entry on a conflict: kanban root")
    parser.add_argument("--project", default="", help="the project of that inbox entry, e.g. pgai-agent-kanban")
    parser.add_argument("--version", default="", help="the version being opened, e.g. v1.2.3")
    return parser


def _flushed(stream) -> Writer:
    """A writer to *stream* that flushes each write, so git's stdout and stderr lines keep their order."""

    def write(text: str) -> None:
        stream.write(text)
        stream.flush()

    return write


def main(argv: list[str] | None = None) -> int:
    """Run :func:`take_in_remote_main` from the command line; 0 on success, else the refusal's exit code."""
    args = _parser().parse_args(argv)
    release = (
        ReleaseToSquash(args.release_version, args.rc_branch, args.tag)
        if args.release_version and args.rc_branch and args.tag
        else None
    )
    inbox = (
        ConflictInbox(args.kanban_root, args.project, args.version)
        if args.kanban_root and args.project and args.version
        else None
    )
    try:
        take_in_remote_main(
            args.repo,
            args.remote,
            args.main_branch,
            out=_flushed(sys.stdout),
            err=_flushed(sys.stderr),
            release=release,
            inbox=inbox,
        )
    except RemoteMainError as exc:
        sys.stderr.write(exc.text)
        return exc.exit_code
    return 0


if __name__ == "__main__":
    sys.exit(main())
