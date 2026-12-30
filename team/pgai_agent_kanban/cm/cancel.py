"""
cancel.py — the ``cancel-rc`` operator verb: cleanly abandon an active
release candidate.

One implementation behind ``team/scripts/cm/cancel-rc.sh`` (which reaches
:func:`cancel_rc` through ``pp_run_ops pgai_agent_kanban.cm cancel_rc``) and
``POST /operations/cancel-rc`` (which calls :func:`cancel_rc` in process).
The script keeps flag parsing, ``--help`` and the project-name fallback to
``PGAI_PROJECT_NAME``; everything it prints and every change it makes happen
here, so both surfaces refuse alike, narrate alike and leave the same bytes
on disk.

What a cancel touches
---------------------
- ``<prefix>main``'s index and working tree, before any checkout (a
  checkout deletes git's squash message): the uncommitted squash of
  ``<prefix>rc/<version>`` a ``release.sh`` killed before its squash commit
  staged there (:func:`find_uncommitted_squash`,
  :func:`take_uncommitted_squash_off_main`). It is found only when git's
  ``SQUASH_MSG`` in the worktree that has main names the RC branch's tip. A
  staged file the RC changed goes back with ``git restore --source=HEAD
  --staged --worktree`` when it is exactly the RC branch's file, named in
  one line; one changed since stays, named in one WARNING, and every other
  uncommitted change stays as it is. The confirmation question names it.
- The repository's checkout: switched to ``<prefix>main`` (when it is on
  the RC branch or release-state.md will be reset) before main is moved and
  before any worktree or branch is removed, so a switch git refuses
  (another worktree has main, an uncommitted change in the way) stops the
  cancel with git's message and exit code, both branches, main and
  release-state.md as they were.
- ``<prefix>main`` locally, before any branch is deleted: the commits a
  killed ``release.sh`` of the version left on it go
  (:func:`find_unfinished_release`, :func:`take_unfinished_release_off_main`),
  main going back with ``git reset --keep`` to the commit before them, and
  one line names the old and the new commit. Main stays as it is when the
  version's tag holds them, and stays with one WARNING when they cannot be
  told from other work or the reset is refused; the cancel goes on either
  way. The confirmation question names the reset.
- ``<prefix>rc/<version>`` on the project's remote: deleted with ``git
  push <remote> --delete`` when it exists there and the project pushes (see
  "Push decision and the remote boundary" below). ``<remote>`` is
  ``project.cfg [project] git_remote_name``, ``origin`` when absent or
  blank (:func:`git_remote_name`); every remote step, ref and narration line
  below names it.
- Linked worktrees checked out on ``<prefix>rc/<version>``: each is removed
  with ``git worktree remove --force`` before any branch is deleted, local
  or remote, one narrated line per worktree (the rule release close's Step
  10.5 applies). The main worktree, and the repository the cancel runs in,
  are never removed. A worktree that cannot be removed stops the cancel
  before it deletes anything (``cancel_rc.worktree_remove_failed``,
  dual-channel, exit 1), so git never refuses the branch delete half way.
- ``<prefix>rc/<version>`` locally: deleted with ``git branch -D`` when it
  exists.
- ``release-state.md``: Active RC, RC Opened At and RC Opened By Task are
  reset to ``none`` through :mod:`pgai_agent_kanban.cm.write_rc_state`;
  ``## Last Released`` is read first, as a section ending at the next
  heading, and written back unchanged — an absent heading is written as
  ``none``, and a heading present with no value is left exactly as written
  (with a warning) rather than given any other field's value — and every
  appended block is kept byte-for-byte. The repository is then on
  ``<prefix>main``; when the project pushes, ``<remote>/<prefix>main`` is
  brought into it (:mod:`pgai_agent_kanban.cm.remote_main`: a fast-forward,
  or a ``Merge <remote>/<prefix>main into <prefix>main`` commit when local
  main holds commits of its own; a conflict or a rewritten remote main
  stops the cancel with main unmoved). The same happens before the local
  branch delete when the cancel started on the RC branch.
- ``release-state/<version>.json``: marked cancelled, then archived to
  ``release-state/history/<version>-cancelled-<timestamp>.json``, freeing the
  version for a later open. A failure here is a warning, never a failed
  cancel. A re-run that finds the cancel otherwise complete (Active RC
  ``none``, no RC branch anywhere) still closes a record left in the slot
  by an earlier run that stopped part-way, and reports
  ``already_cancelled``; a slot that is empty (the record already archived)
  stays empty. A record that reads ``"outcome": "shipped"`` is the record of
  a release that shipped, and is left byte for byte as it is: the cancel
  says the version was shipped and goes on (:func:`_archive_rc_record`).

- Approval gates: every ``HUMAN-APPROVE-<version>-NNN`` task of the
  cancelled version is retired (:func:`pgai_agent_kanban.cm.approval_gate.retire_gates`):
  its README gains a ``## Retired`` section naming the moment and the RC
  branch, so neither ``release.sh`` nor the wake's prerequisite check,
  why.sh's verdict or the human-review window counts it for a later cut of
  the version. Its status.md and State are left as they are, a gate already
  retired is left alone, and each gate retired is narrated with its State.
  It runs once the RC is no longer active (after the release-state.md
  reset, or after the branch deletes when that reset is skipped), so a
  cancel that stops earlier leaves the active cut's gate in force; a run
  that finishes it, finding only the per-RC record still open, retires them
  as it closes that record. A README that cannot be written is a warning,
  never a failed cancel.

Every other task folder, every status.md, queue files, requirements,
priority and bug files, tags and the main branch on the remote are never
changed. Tasks whose README names the version and whose ``## State`` is not
DONE or WONT-DO are listed as pending so the operator can close them.

Gates, in order
---------------
0. The project name is one plain name (``api.validation.require_component``:
   no ``/``, ``..``, control character, glob character or leading ``-``).
   Anything else refuses (``cancel_rc.project_invalid``, dual-channel,
   exit 1) before any projects.cfg or project.cfg is read and before any
   git command runs, so a traversal name never chooses the repository the
   branch deletes act on.
1. Confirmation: ``yes=True``, or a *prompt* that answers yes. With neither,
   the call refuses before reading anything (``cancel_rc.confirmation_required``).
2. The push decision (:func:`push_decision`), taken before the repository
   is resolved, so an unresolved project's skip line is printed even when
   the next gate refuses. It never refuses.
3. Project configuration: ``project.cfg`` (or a legacy ``PROJECT.cfg``) with
   a ``dev_tree_path``, unless *repo_root* names the repository directly; a
   ``branch_prefix`` that forms a branch name; a ``git_remote_name`` that is
   absent, blank or a valid remote name (anything else refuses
   dual-channel, ``git_remote_name.invalid``).
4. The version is ``vX.Y.Z``. Every refusal up to here is decided before
   any git command runs. Only then does a cancel that holds the release
   lock set aside the ignored files the RC branch and main track a file in
   the place of (:func:`~pgai_agent_kanban.cm.ignored_files.kept_through_release`),
   settled when the cancel ends.
5. The repository is on ``<prefix>main`` or ``<prefix>rc/<version>``.
6. ``release-state.md`` exists.
7. Nothing left to cancel (Active RC ``none``, no RC branch locally or --
   for a project that pushes -- on the remote): a clean no-op, exit 0. A
   remote asked here that does not answer refuses first
   (``cancel_rc.remote_unanswered``, exit 1; see "Push decision and the
   remote boundary").
8. Active RC is ``none`` (partial-cancel recovery) or the version being
   cancelled. ``force=True`` bypasses this one check and nothing else: the
   branch and the per-RC record of *version* are cleaned up, and
   ``release-state.md``, which describes a different RC, is left unchanged.
   ``force`` never stands in for confirmation.

The refusals in steps 3-6 and 8 print plain ``ERROR:`` lines to stderr and
exit 1, which the REST twin lifts under its fallback key
``cancel_rc.refused``. A failing git command ends the cancel with git's own
exit code, its stderr passed through unchanged.

Push decision and the remote boundary
-------------------------------------
Whether the cancel may touch the remote is decided by the shared push-decision
resolver (:func:`pgai_agent_kanban.lib.push_decision.resolve_push_decision`),
the one rule every push site applies: the project must be registered in
``projects.cfg``, its own ``project.cfg`` (or legacy ``PROJECT.cfg``) must
exist, and that file must name a ``dev_tree_path``. *repo_root* and an
inherited ``PGAI_DEV_TREE_PATH`` never make a project pushable.

- ``push``: a resolved project whose ``push_to_remote`` is absent, blank or
  ``true`` -- the default is unchanged. Narrated
  ``[cm-cancel-rc] Push policy: push_to_remote=true — <remote> branch delete
  will proceed.`` under the cm role or with no role set; under any other
  ``PGAI_AGENT_ROLE`` it reads ``... push_to_remote=true — <remote> branch
  delete skipped under PGAI_AGENT_ROLE=<role> (only the cm role touches the
  remote).``, since that role never contacts the remote (below).
- ``no-push``: a resolved project with ``push_to_remote = false``, or with
  any other value, which the resolver refuses on stderr. Narrated
  ``[cm-cancel-rc] Push policy: push_to_remote=false ...``.
- ``unresolved``: one line, ``[cm-cancel-rc] skipped-unresolved-project:
  project '<name>': missing <piece>: <detail>; nothing pushed and no remote
  contacted`` (``<piece>`` is ``registration``, ``project-cfg`` or
  ``dev-tree-path``), in place of the Push policy line. The cancel then runs
  exactly as for ``no-push``.

A project that does not push (``no-push`` or ``unresolved``) contacts no
remote at all: no fetch, no ``ls-remote`` remote branch check, no remote
branch delete and no merge from the remote. For a project that pushes,
the fetch and the ``ls-remote`` remote branch check are still skipped, each
with a narrated line, when ``PGAI_AGENT_ROLE`` names a role other than
``cm``; only the cm role touches the remote. The remote branch is then
unknown: it is not deleted, and the run says so.

A remote that is asked and does not answer (``git ls-remote --exit-code``
exits with anything but 0, listed, or 2, not there; read by
:func:`remote_listing_answer`) stops the cancel before it changes anything
(``cancel_rc.remote_unanswered``, dual-channel, exit 1): an unanswered
question is never read as a remote without the branch, so a run once the
remote answers does the whole job.

Output
------
Narration goes to the *out* callback and diagnostics to *err* (defaults:
this process's stdout and stderr), each receiving text exactly as the CLI
prints it, so a route collects both without capturing the server's streams.
A refusal is raised as :class:`CancelRcError`, whose ``text`` is what is
still to be printed to stderr and whose ``exit_code`` the CLI exits with.

CLI (``python3 -m pgai_agent_kanban.cm cancel_rc ...``; ``cm/__main__.py``
routes :data:`CLI_VERBS` here)::

    cancel_rc --kanban-root=ROOT --project=NAME --key=vX.Y.Z
              [--yes] [--force] [--repo-root=PATH]
    take_unfinished_release_off_main --repo=PATH --version=vX.Y.Z
              --main-branch=NAME --rc-branch=NAME --tag=NAME --remote=NAME

The second verb is Step 6 of ``cm/release.sh`` taking an interrupted run's
commits off main before it squashes a changed RC (:func:`_take_off_main_cli`).

Without ``--yes`` the CLI asks ``Proceed with cancellation of <branch>?
[y/N]`` on stdin (the prompt itself is shown only when stdin is a terminal).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
from collections.abc import Callable

from pgai_agent_kanban.api.validation import ComponentRefused, require_component
from pgai_agent_kanban.cm import write_rc_state
from pgai_agent_kanban.cm.approval_gate import retire_gates
from pgai_agent_kanban.cm.ignored_files import kept_through_release
from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.cm.release_lock import held_release_lock
from pgai_agent_kanban.lib.dev_tree import project_dev_tree
from pgai_agent_kanban.lib import branch_prefix as _branch_prefix
from pgai_agent_kanban.lib import git_remote as _git_remote
from pgai_agent_kanban.lib import push_decision as _push_decision
from pgai_agent_kanban.lib.error_contract import format_error_contract, record_refusal_text
from pgai_agent_kanban.lib.stdio import write_stderr as _write_stderr
from pgai_agent_kanban.lib.stdio import write_stdout as _write_stdout
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import CliRefusal, OpsError
from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command
from pgai_agent_kanban.overwatch.worktree_residue import list_worktrees
from pgai_agent_kanban.task_status import first_value_line, read_section, read_state

__all__ = [
    "CLI_VERBS",
    "WORKTREE_REMOVED_LINE",
    "CancelOutcome",
    "CancelRcError",
    "branch_prefix",
    "cancel_exit_code",
    "cancel_rc",
    "git_remote_name",
    "pending_tasks",
    "pinned_worktrees",
    "push_decision",
    "push_to_remote",
    "remote_listing_answer",
    "remove_worktree",
]

#: The CLI verbs this module serves (``cm/__main__.py`` routes them here).
CLI_VERBS: tuple[str, ...] = ("cancel_rc", "take_unfinished_release_off_main")

EXIT_REFUSED = 1
#: ``take_unfinished_release_off_main``'s exit status when the version's tag holds the commits.
EXIT_TAG_HOLDS_THEM = 3

#: The operator script, relative to the installed ``<kanban root>/scripts/``.
_SCRIPT = "cm/cancel-rc.sh"
_SITE_TAG = "[cm-cancel-rc]"
_VERSION_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
_BRANCH_PREFIX_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_FINISHED_STATES = ("DONE", "WONT-DO")
_YES_ANSWERS = ("y", "yes")

Writer = Callable[[str], None]
Prompt = Callable[[str], str | None]


@dataclasses.dataclass(frozen=True)
class CancelOutcome:
    """What one :func:`cancel_rc` call did.

    Attributes:
        rc_branch:       The (prefixed) RC branch name.
        outcome:         ``cancelled``, or ``already_cancelled`` for the
                         nothing-to-do run.
        pending:         ``"<task id> (<state>)"`` for every task naming the
                         version that is not DONE or WONT-DO.
        release_state_reset: True when release-state.md's RC fields were reset.
        retired_gates: ``"<gate id> (<state>)"`` for every approval gate
                         this cancel retired.
    """

    rc_branch: str
    outcome: str
    pending: tuple[str, ...] = ()
    release_state_reset: bool = False
    retired_gates: tuple[str, ...] = ()


class CancelRcError(CliRefusal):
    """The cancel stopped; nothing after the stopping point was changed.

    Attributes:
        error:     A stable machine key (``cancel_rc.<reason>``, or
                   ``remote_main.conflict`` / ``remote_main.rewritten`` when
                   main could not take the remote's main in).
        exit_code: The code ``cancel-rc.sh`` exits with (default 1).
        text:      What remains to be printed to stderr (the plain ``ERROR:``
                   lines, a dual-channel block, or ``""`` when the cause --
                   a failing git command's own stderr -- was already printed).
    """


def cancel_exit_code(exc: OpsError) -> int:
    """Return the exit code ``cancel-rc.sh`` exits with for *exc* (1 when it names none)."""
    return getattr(exc, "exit_code", EXIT_REFUSED)


# ---------------------------------------------------------------------------
# project.cfg -- the same answers project_paths.sh gives for the same file
# (pgai_agent_kanban.lib.project_cfg, imported above)
# ---------------------------------------------------------------------------


def push_decision(ctx: OpsContext, project: str) -> _push_decision.PushDecision:
    """The shared push-site decision for *project* under *ctx*'s kanban root.

    :func:`pgai_agent_kanban.lib.push_decision.resolve_push_decision`: ``push``
    only for a project registered in ``projects.cfg`` whose own project.cfg
    names ``dev_tree_path`` and whose ``push_to_remote`` is absent, blank or
    ``true``; ``no-push`` for ``false`` and for a refused value other than
    ``true`` or ``false``; ``unresolved`` (with the
    ``skipped-unresolved-project`` line in ``status_line``) otherwise.
    """
    return _push_decision.resolve_push_decision(ctx.kanban_root, project)


def push_to_remote(ctx: OpsContext, project: str) -> bool:
    """True only when :func:`push_decision` answers ``push``.

    A resolved project with ``push_to_remote`` absent, blank or ``true``
    (one surrounding double quote stripped from each side) is True.
    ``push_to_remote = false`` is False, as is any other value (refused on
    stderr by the resolver), and so is every
    unresolved project: no project.cfg, a project not registered in
    projects.cfg, or a project.cfg without ``dev_tree_path`` -- an inherited
    ``PGAI_DEV_TREE_PATH`` never counts.
    """
    return push_decision(ctx, project).may_push


def branch_prefix(ctx: OpsContext, project: str) -> str:
    """``project.cfg [project] branch_prefix`` (``""`` when unset or no config file).

    Read by :func:`pgai_agent_kanban.lib.branch_prefix.branch_prefix_for_project_root`
    (``pp_branch_prefix``'s rules); the validation below is this verb's own.

    Raises:
        CancelRcError: the configured prefix holds a character other than
            a letter, digit, ``_`` or ``-`` (exit 1, the two
            ``project_paths.sh`` lines naming it).
    """
    raw = _branch_prefix.branch_prefix_for_project_root(ctx.project_root(project))
    if not raw or _BRANCH_PREFIX_RE.match(raw):
        return raw
    # BLOCK-WORTHY (docs/blocking-site-census.md): a prefix that cannot form
    # a valid branch name would point every git step at the wrong branch.
    # CENSUS-ANCHOR: cancel-branch-prefix-01
    raise CancelRcError(
        "cancel_rc.refused",
        f"project_paths.sh: validate_branch_prefix: invalid branch_prefix '{raw}' (allowed "
        "characters: a-z A-Z 0-9 _ -; spaces, slashes, dots, and other special characters "
        "are not permitted)\n"
        f"project_paths.sh: pp_branch_prefix: invalid branch_prefix in config for project '{project}'\n",
    )


def git_remote_name(ctx: OpsContext, project: str) -> str:
    """The git remote *project*'s release steps name (``pp_git_remote_name``).

    ``project.cfg [project] git_remote_name`` (or a legacy ``PROJECT.cfg``),
    ``origin`` when absent, blank or when the project has no config file
    (:func:`pgai_agent_kanban.lib.git_remote.resolve_git_remote_name`).

    Raises:
        CancelRcError: the configured value is not a valid remote name (exit
            1, ``git_remote_name.invalid``, the resolver's dual-channel block).
    """
    try:
        return _git_remote.resolve_git_remote_name(ctx.project_root(project), project)
    except _git_remote.InvalidRemoteName as exc:
        # BLOCK-WORTHY (docs/blocking-site-census.md): a value that cannot
        # name a remote would point the fetch, the RC-branch delete and the
        # fast-forward at a destination nobody configured.
        # CENSUS-ANCHOR: cancel-git-remote-name-01
        raise CancelRcError(exc.error, exc.text) from exc


def _dev_tree_path(ctx: OpsContext, project: str) -> str:
    """``dev_tree_path`` from project.cfg / PROJECT.cfg (the ``pp_load_config`` read).

    Raises:
        CancelRcError: neither config file exists, or the value is empty.
    """
    project_root = ctx.project_root(project)
    new_cfg = project_root / "project.cfg"
    old_cfg = project_root / "PROJECT.cfg"
    if new_cfg.is_file() or old_cfg.is_file():
        # The project's own tree only: an RC branch lives in no other.
        value = project_dev_tree(project_root)
    else:
        # BLOCK-WORTHY (docs/blocking-site-census.md): with no project
        # configuration there is no repository to cancel the RC in.
        # CENSUS-ANCHOR: cancel-project-cfg-missing-01
        raise CancelRcError(
            "cancel_rc.refused",
            f"project_paths.sh: PROJECT.cfg not found at {old_cfg} (and project.cfg not found at {new_cfg})\n"
            f"ERROR: could not load project.cfg for project '{project}'\n"
            f"  Expected: {new_cfg}\n",
        )
    if not value:
        # BLOCK-WORTHY (docs/blocking-site-census.md): no dev tree configured,
        # so no repository to cancel the RC in.
        # CENSUS-ANCHOR: cancel-dev-tree-unset-01
        raise CancelRcError(
            "cancel_rc.refused",
            f"ERROR: dev_tree_path is not set in project.cfg for project '{project}'\n"
            f"  Add 'dev_tree_path=<path>' to {project_root}/project.cfg\n",
        )
    return value


def _agent_role_is_non_cm() -> bool:
    """True when ``PGAI_AGENT_ROLE`` names a role other than cm (``pp_agent_role_is_non_cm``)."""
    role = os.environ.get("PGAI_AGENT_ROLE", "").lower()
    return bool(role) and role != "cm"


def role_remote_skip_line(command: str) -> str:
    """``""`` when this process may ask the remote, else the line narrating why *command* is skipped.

    The twin of ``pp_agent_role_may_contact_remote`` (project_paths.sh):
    under a ``PGAI_AGENT_ROLE`` other than cm the remote is not asked, and
    the caller treats its answer as unknown. Under cm, or with no role set,
    the answer is ``""`` and the remote is asked as before.
    """
    if not _agent_role_is_non_cm():
        return ""
    return (
        f"PGAI_AGENT_ROLE={os.environ.get('PGAI_AGENT_ROLE', '')} — skipping {command} "
        "(only the cm role touches the remote; its answer is treated as unknown)."
    )


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def _run_git(repo: str, args: list[str]) -> subprocess.CompletedProcess:
    """Run ``git -C <repo> <args>`` and capture its output as text.

    A missing git binary reads as the shell's exit 127, so every caller
    treats it as the failing command it would be in bash. A ``git checkout``
    passes :func:`checkout_result`, so a checkout git made reads as made when
    only the repository's post-checkout hook failed.
    """
    try:
        done = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(["git", *args], 127, "", "git: command not found\n")
    return checkout_result(repo, args, done)


#: git's own refusal; never a hook's status passed on.
_GIT_REFUSED = 128

#: The ``git status`` that tells where a checkout ended: the branch HEAD is on and any unmerged path.
_CHECKOUT_STATUS_ARGS = ("--porcelain=v2", "--branch", "--untracked-files=no", "--ignore-submodules=all")


def _checkout_wanted(args: list[str]) -> tuple[str, bool] | None:
    """The branch a ``git checkout`` asks for and whether it asks for ``--detach``.

    None when the arguments restore files (``--`` or more than one path or
    branch argument) or name nothing to check out.
    """
    wanted, detach, positionals = "", False, 0
    rest = iter(args[1:])
    for arg in rest:
        if arg == "--":
            return None
        if arg == "--detach":
            detach = True
        elif arg in ("-b", "-B", "--orphan"):
            wanted = next(rest, "")
            if not wanted:
                return None
        elif not arg.startswith("-"):
            positionals += 1
            if not wanted and not detach:
                wanted = arg
    if positionals > 1:
        return None
    if detach:
        return "", True
    return (wanted, False) if wanted else None


def checkout_result(repo: str, args: list[str], done: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    """The result of ``git -C <repo> <args>``, a checkout counting as made when git made it.

    git runs a repository's ``post-checkout`` hook after the checkout is
    complete and returns the hook's failure as its own exit status (1 for a
    ``git checkout``). Every Python checkout of cancel-rc, ship-rc and
    unwind-rc passes here (through :func:`_run_git`, and unwind's own git
    runner). When *args* is a ``git checkout`` that exited with a status
    other than 0 and 128 (git's own refusal: a locked index, a branch
    another worktree holds), one ``git status`` start looks at where git
    ended: HEAD on the wanted branch (the branch argument, or the name given
    to ``-b``, ``-B`` or ``--orphan``), or detached when ``--detach`` was
    asked, and no unmerged path in the index. Then the result has exit
    status 0, git's output, and one more line naming the post-checkout hook
    and git's exit status, at the end of stderr (of stdout when stderr was
    sent there). Every other result, a call that restores files included,
    is *done* unchanged; nothing else is started when git exited 0.

    Args:
        repo: The repository git ran in.
        args: The arguments given after ``git -C <repo>``.
        done: What git returned.

    Returns:
        *done*, or a copy of it with exit status 0 and the hook line added.
    """
    if done.returncode in (0, _GIT_REFUSED) or not args or args[0] != "checkout":
        return done
    wanted = _checkout_wanted(args)
    if wanted is None:
        return done
    branch, detach = wanted
    status = _run_git(repo, ["--no-optional-locks", "status", *_CHECKOUT_STATUS_ARGS])
    if status.returncode != 0:
        return done
    head, unmerged = "", False
    for line in status.stdout.splitlines():
        if line.startswith("# branch.head "):
            head = line[len("# branch.head "):]
        elif line.startswith("u "):
            unmerged = True
    if unmerged or head != ("(detached)" if detach else branch):
        return done
    note = (
        f"'git {' '.join(args)}' in {repo} exited {done.returncode} after the checkout was made: "
        "the repository's post-checkout hook failed; going on with the checkout\n"
    )
    if done.stderr is None:
        return subprocess.CompletedProcess(done.args, 0, (done.stdout or "") + note, None)
    return subprocess.CompletedProcess(done.args, 0, done.stdout, done.stderr + note)


#: ``git ls-remote --exit-code`` exits 2 when the remote answered and lists no matching ref.
_LS_REMOTE_NOT_LISTED = 2


def remote_listing_answer(listed: subprocess.CompletedProcess) -> bool | None:
    """What one ``git ls-remote --exit-code --heads <remote> <branch>`` run said about the branch.

    Returns:
        True when the remote lists it (exit 0), False when the remote
        answered and has no such branch (exit 2), and None when there was no
        answer: the remote could not be reached or read (128, or any other
        exit). None is never "not there"; each caller decides what an
        unanswered question means for it.
    """
    if listed.returncode == 0:
        return True
    if listed.returncode == _LS_REMOTE_NOT_LISTED:
        return False
    return None


def remote_unanswered_line(listed: subprocess.CompletedProcess, remote: str, branch: str) -> str:
    """The plain line naming a ``git ls-remote`` question about *branch* that *remote* did not answer."""
    detail = (listed.stderr or "").strip().splitlines()
    reason = f": {detail[-1]}" if detail else ""
    return f"{remote} did not answer whether it has {branch} (git ls-remote exit {listed.returncode}{reason})"


class _Git:
    """The git steps of a cancel, with output passed through to *out* / *err*."""

    def __init__(self, repo: str, out: Writer, err: Writer) -> None:
        self.repo = repo
        self.out = out
        self.err = err

    def quiet(self, *args: str) -> subprocess.CompletedProcess:
        """Run a probe whose output is discarded (the script's ``>/dev/null 2>&1``)."""
        return _run_git(self.repo, list(args))

    def step(self, *args: str) -> None:
        """Run a step whose output is shown; a failure ends the cancel with git's exit code."""
        done = _run_git(self.repo, list(args))
        if done.stdout:
            self.out(done.stdout)
        if done.stderr:
            self.err(done.stderr)
        if done.returncode != 0:
            raise CancelRcError("cancel_rc.git_failed", "", exit_code=done.returncode)

    def current_branch(self) -> str:
        done = self.quiet("symbolic-ref", "--short", "HEAD")
        branch = done.stdout.rstrip("\n") if done.returncode == 0 else ""
        return branch or "DETACHED"


#: The line both cancel-rc and unwind-rc print for each worktree they remove.
WORKTREE_REMOVED_LINE = "  Removed worktree {path} (it was checked out on the RC branch)."


def pinned_worktrees(repo: str, rc_branch: str) -> list[str]:
    """Paths of the linked worktrees of *repo* checked out on *rc_branch*.

    The main worktree and *repo* itself are left out: neither can be
    removed, and the caller switches its own checkout to the main branch
    itself. An unreadable worktree list is empty: the branch delete then
    fails loud as it always has. Shared by cancel-rc and unwind-rc.
    """
    entries = list_worktrees(pathlib.Path(repo)) or []
    own = os.path.realpath(repo)
    return [
        str(entry.path)
        for entry in entries
        if entry.branch == rc_branch and not entry.main and os.path.realpath(entry.path) != own
    ]


def remove_worktree(repo: str, path: str) -> subprocess.CompletedProcess:
    """Remove the linked worktree at *path* (``git worktree remove --force``), discarding uncommitted files.

    A locked worktree is not removed: git refuses it, and the caller reads
    the non-zero exit. Shared by cancel-rc and unwind-rc.
    """
    return _run_git(repo, ["worktree", "remove", "--force", path])


def clear_worktree_command(repo: str, path: str, *, locked: bool) -> str:
    """The shell command that clears the worktree at *path* so a re-run can remove it.

    A locked worktree is unlocked (``git worktree prune`` skips a locked
    entry even once its directory is gone, so git would still refuse the
    branch delete); the re-run's ``git worktree remove --force`` then
    removes it. Any other worktree is deleted and pruned. Shared by
    cancel-rc and unwind-rc for their ``worktree_remove_failed`` remedies.
    """
    if locked:
        return f"git -C {shlex.quote(repo)} worktree unlock {shlex.quote(path)}"
    return f"rm -rf -- {shlex.quote(path)} && git -C {shlex.quote(repo)} worktree prune"


def _worktree_is_locked(repo: str, path: str) -> bool:
    """True when git lists the worktree at *path* as locked (``git worktree lock``)."""
    target = os.path.realpath(path)
    return any(e.locked and os.path.realpath(e.path) == target for e in list_worktrees(pathlib.Path(repo)) or [])


def _remove_pinned_worktrees(
    ctx: OpsContext, project: str, version: str, git: _Git, paths: list[str], say: Callable[[str], None]
) -> None:
    """Remove each worktree in *paths*, narrating one line per worktree removed.

    Raises:
        CancelRcError: a worktree could not be removed (nothing deleted yet).
    """
    for path in paths:
        done = remove_worktree(git.repo, path)
        if done.returncode == 0:
            say(WORKTREE_REMOVED_LINE.format(path=path))
            continue
        git.err(done.stdout + done.stderr)
        cancel_cmd = installed_script_command(ctx.kanban_root, _SCRIPT, "--project", project, "--key", version, "--yes")
        clear = clear_worktree_command(git.repo, path, locked=_worktree_is_locked(git.repo, path))
        # BLOCK-WORTHY (docs/blocking-site-census.md): git refuses to delete a
        # branch a worktree has checked out; going on would delete the remote
        # RC branch and leave the local one, release-state.md and the gates
        # half cancelled. Stopped before any branch is deleted.
        # CENSUS-ANCHOR: cancel-worktree-remove-failed-01
        raise CancelRcError(
            "cancel_rc.worktree_remove_failed",
            format_error_contract(
                "cancel_rc.worktree_remove_failed",
                f"The worktree at {path} is checked out on the RC branch for {version} and "
                f"'git worktree remove --force' could not remove it (exit {done.returncode}); "
                "nothing was deleted and release-state.md is unchanged.",
                f"{clear} && {cancel_cmd}",
            )
            + "\n",
        )


# ---------------------------------------------------------------------------
# A release left unfinished on main
# ---------------------------------------------------------------------------

#: Files a release commits on main besides the RC's own content (its release
#: notes, ``release-notes/<version>.md``, are added by :func:`_release_paths`).
_RELEASE_WRITTEN_FILES = ("CHANGELOG.md", "VERSION", "README.md")


def release_commit_subjects(version: str) -> tuple[str, ...]:
    """The subjects of the six commits a release of *version* writes on main, the squash first.

    The same six, in the same order, as ``_cm_release_own_commit_subjects`` in
    ``team/scripts/lib/cm/release_squash.sh``; a change to one list is made
    in the other. Every subject but the last names the version.
    """
    return (
        f"Release {version}",
        f"Add release notes for {version}",
        f"Polish release notes for {version}",
        f"Update CHANGELOG.md for {version}",
        f"Add committed VERSION for {version}",
        "Add CHANGELOG.md reference to README.md",
    )


@dataclasses.dataclass(frozen=True)
class UnfinishedRelease:
    """The commits an unfinished release of a version left on main.

    Attributes:
        version:        The release's version, ``vX.Y.Z``.
        main_branch:    The (prefixed) main branch they are on.
        old:            Main's tip, the commit that brings them back.
        new:            The commit main goes back to: the parent of the
                        oldest of them that names the version.
        new_subject:    The subject of *new*.
        release_commit: The ``Release <version>`` commit among them (the
                        oldest of them when there is none).
        release_subject: The subject of *release_commit*.
        commits:        Their ids, newest first.
        keep_reason:    Why main stays as it is (``""`` when it can go back).
        released:       True when the version's tag holds them: the release
                        finished, and main stays as it is.
    """

    version: str
    main_branch: str
    old: str
    new: str
    new_subject: str
    release_commit: str
    release_subject: str
    commits: tuple[str, ...]
    keep_reason: str = ""
    released: bool = False

    @property
    def resettable(self) -> bool:
        """True when main goes back to :attr:`new`."""
        return not self.keep_reason and not self.released


def _git_out(repo: str, *args: str) -> str | None:
    """The stdout of ``git -C <repo> <args>``, or None when git fails."""
    done = _run_git(repo, list(args))
    return done.stdout if done.returncode == 0 else None


def _changed_paths(repo: str, *diff_args: str) -> set[str] | None:
    """The paths ``git diff --name-only`` names for *diff_args* (read with -z); None when git fails."""
    listed = _git_out(repo, "diff", "--no-renames", "--name-only", "-z", *diff_args, "--")
    return None if listed is None else {path for path in listed.split("\0") if path}


def _rc_paths(repo: str, new: str, rc_branch: str) -> set[str] | None:
    """The paths *rc_branch* counts as its own since *new*; None when git fails.

    They are the paths of its present difference (``<new>...<rc_branch>``)
    and every path one of its commits in ``<new>..<rc_branch>`` touched, also
    one the RC has taken back since: an interrupted release squashed the RC
    as it was then, not as it is now.
    """
    present = _changed_paths(repo, f"{new}...{rc_branch}")
    touched = _git_out(repo, "log", "--no-renames", "--format=", "--name-only", "-z", f"{new}..{rc_branch}", "--")
    if present is None or touched is None:
        return None
    return present | {path.strip("\n") for path in touched.split("\0") if path.strip("\n")}


def _release_paths(version: str) -> set[str]:
    """The files a release of *version* writes on main besides the RC's own content."""
    return {*_RELEASE_WRITTEN_FILES, f"release-notes/{version}.md"}


def find_unfinished_release(
    repo: str, version: str, main_branch: str, rc_branch: str, tag: str, remote: str
) -> UnfinishedRelease | None:
    """The commits a release of *version* left on *main_branch* without finishing, or None.

    They are the commits on main's first-parent line and not on *rc_branch*,
    from main's tip down to the oldest of them whose subject is one of the
    five of :func:`release_commit_subjects` that name the version. None when
    there is no such commit (no release started), or when *rc_branch* or
    *main_branch* cannot be read: a cancel whose RC branch is already gone
    has nothing to compare against.

    Main stays as it is (:attr:`UnfinishedRelease.released`) when the tag
    *tag* holds the oldest of them: the release finished. It also stays, with
    :attr:`UnfinishedRelease.keep_reason` saying why, when they cannot be told
    from other work: a commit whose subject is none of the six is on top of
    them or between them, the remote's main (``refs/remotes/<remote>/<main>``,
    read locally) has them, or one of them changes a file that no commit of
    the RC branch touched (also one the RC has taken back since,
    :func:`_rc_paths`) and a release does not write.
    """
    listed = _git_out(repo, "log", "--first-parent", "--format=%H%x09%s", f"{rc_branch}..{main_branch}", "--")
    if not listed:
        return None
    log = [tuple(line.split("\t", 1)) for line in listed.splitlines() if "\t" in line]
    subjects = release_commit_subjects(version)
    naming = subjects[:-1]
    oldest = max((i for i, (_, subject) in enumerate(log) if subject in naming), default=None)
    if oldest is None:
        return None
    run = log[: oldest + 1]
    start = run[-1][0]
    parent = _git_out(repo, "log", "-1", "--format=%H%x09%s", f"{start}^", "--")
    if not parent or "\t" not in parent:
        return None
    new, new_subject = parent.rstrip("\n").split("\t", 1)
    release_commit, release_subject = next((c for c in run if c[1] == subjects[0]), run[-1])
    found = UnfinishedRelease(
        version=version,
        main_branch=main_branch,
        old=run[0][0],
        new=new,
        new_subject=new_subject,
        release_commit=release_commit,
        release_subject=release_subject,
        commits=tuple(sha for sha, _ in run),
    )
    if _run_git(repo, ["merge-base", "--is-ancestor", start, f"refs/tags/{tag}"]).returncode == 0:
        return dataclasses.replace(found, released=True)
    foreign = [sha for sha, subject in run if subject not in subjects]
    if foreign:
        reason = f"commit {foreign[0][:12]} is not one a release writes and sits on top of or between them"
        return dataclasses.replace(found, keep_reason=reason)
    remote_main = f"refs/remotes/{remote}/{main_branch}"
    if _run_git(repo, ["merge-base", "--is-ancestor", start, remote_main]).returncode == 0:
        return dataclasses.replace(found, keep_reason=f"{remote}/{main_branch} already has them")
    allowed = _rc_paths(repo, new, rc_branch)
    if allowed is None:
        return dataclasses.replace(found, keep_reason=f"git could not list what {rc_branch} changed")
    allowed |= _release_paths(version)
    for sha in found.commits:
        changed = _changed_paths(repo, f"{sha}^", sha)
        stray = sorted((changed or set()) - allowed) if changed is not None else ["(unreadable)"]
        if stray:
            reason = (
                f"commit {sha[:12]} changes {stray[0]}, which no commit of {rc_branch} touched nor a release writes"
            )
            return dataclasses.replace(found, keep_reason=reason)
    return found


def _main_checkout(repo: str, main_branch: str) -> str | None:
    """The worktree of *repo* that has *main_branch* checked out, or None when none has."""
    for entry in list_worktrees(pathlib.Path(repo)) or []:
        if entry.branch == main_branch:
            return str(entry.path)
    return None


def unfinished_release_plan_line(found: UnfinishedRelease) -> str:
    """The plan's line naming the reset of main (for a resettable *found*)."""
    return (
        f"Reset {found.main_branch} to {found.new[:12]} ({found.new_subject}), taking the unfinished "
        f"release of {found.version} off it (git reset --keep)"
    )


def take_unfinished_release_off_main(
    repo: str, found: UnfinishedRelease | None, say: Callable[[str], None], warn: Callable[[str], None]
) -> bool:
    """Put main back where it was before the unfinished release *found*; return whether it moved.

    Main goes back with ``git reset --keep`` in the worktree that has it
    checked out, which keeps every uncommitted change (git refuses when one
    is in a file the reset changes), or, when no worktree has it checked
    out, with ``git update-ref`` against its old tip. One line names the old
    and the new commit. A *found* that cannot be reset, or a refused reset,
    is one WARNING naming the ``Release <version>`` commit that stays, and
    main is left as it is; nothing here stops the caller. None does nothing
    and prints nothing.
    """
    if found is None:
        return False
    if found.released:
        say(f"  {found.main_branch} keeps the release commits of {found.version}: its tag holds them.")
        return False
    keeps = (
        f"WARNING: {found.main_branch} keeps the unfinished release of {found.version}, so its commit "
        f"'{found.release_subject}' ({found.release_commit[:12]}) stays on {found.main_branch}"
    )
    if found.keep_reason:
        warn(f"{keeps}: {found.keep_reason}. Take it off by hand before the next RC is opened.")
        return False
    checkout = _main_checkout(repo, found.main_branch)
    if checkout is not None:
        done = _run_git(checkout, ["reset", "--keep", found.new])
    else:
        done = _run_git(
            repo,
            ["update-ref", "-m", f"cancel {found.version}", f"refs/heads/{found.main_branch}", found.new, found.old],
        )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        cause = detail[0] if detail else f"exit {done.returncode}"
        warn(f"{keeps}: git refused to move it ({cause}). Take it off by hand before the next RC is opened.")
        return False
    say(
        f"  Took the unfinished release of {found.version} off {found.main_branch}: "
        f"it was at {found.old[:12]}, now at {found.new[:12]} ({found.new_subject})."
    )
    return True


@dataclasses.dataclass(frozen=True)
class UncommittedSquash:
    """The squash of an RC a killed release staged on main and never committed.

    Attributes:
        checkout:    The worktree that has the main branch checked out.
        main_branch: The (prefixed) main branch.
        rc_branch:   The (prefixed) RC branch it squashed.
        message:     git's squash message in *checkout* (``SQUASH_MSG``).
        paths:       The staged files that are exactly the RC branch's: they go back.
        changed:     The staged RC files changed since the squash: they stay.
    """

    checkout: str
    main_branch: str
    rc_branch: str
    message: str
    paths: tuple[str, ...]
    changed: tuple[str, ...]


def _literal(paths: set[str] | tuple[str, ...]) -> list[str]:
    """*paths* as git pathspecs that match only the file of that name."""
    return [f":(literal){path}" for path in sorted(paths)]


def find_uncommitted_squash(repo: str, main_branch: str, rc_branch: str) -> UncommittedSquash | None:
    """The uncommitted squash of *rc_branch* on *main_branch*, or None.

    There is one when the worktree that has main checked out
    (:func:`_main_checkout`) holds git's squash message (``SQUASH_MSG``)
    naming the tip commit of *rc_branch*, and its index holds a change to a
    file the RC changed. Such a file goes back (:attr:`UncommittedSquash.paths`)
    only when its staged content is exactly the RC branch's and nothing in the
    working tree changed it since; any other one stays
    (:attr:`UncommittedSquash.changed`). A staged file the RC did not change
    is never one of them. Read only: nothing is changed.
    """
    checkout = _main_checkout(repo, main_branch)
    tip = _git_out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{rc_branch}^{{commit}}")
    if checkout is None or not tip:
        return None
    where = _git_out(checkout, "rev-parse", "--git-path", "SQUASH_MSG")
    message = os.path.join(checkout, where.strip()) if where else ""
    try:
        named = f"commit {tip.strip()}" in pathlib.Path(message).read_text(encoding="utf-8", errors="replace")
    except OSError:
        named = False
    staged = _changed_paths(checkout, "--cached", "HEAD") if named else None
    rc_changed = _changed_paths(checkout, f"HEAD...{rc_branch}") if staged else None
    candidates = (staged or set()) & (rc_changed or set())
    if not candidates:
        return None
    spec = _literal(candidates)
    not_rc = _git_out(checkout, "diff", "--no-renames", "--name-only", "-z", "--cached", rc_branch, "--", *spec)
    unstaged = _git_out(checkout, "diff", "--no-renames", "--name-only", "-z", "--", *spec)
    if not_rc is None or unstaged is None:
        changed = candidates
    else:
        changed = candidates & {path for path in (not_rc + "\0" + unstaged).split("\0") if path}
    return UncommittedSquash(
        checkout, main_branch, rc_branch, message, tuple(sorted(candidates - changed)), tuple(sorted(changed))
    )


def uncommitted_squash_plan_line(found: UncommittedSquash) -> str:
    """The plan's line naming the files the cancel puts back on main."""
    return (
        f"Take the uncommitted squash of {found.rc_branch} off {found.main_branch}: "
        f"{', '.join(found.paths)} (git restore --source=HEAD --staged --worktree)"
    )


def take_uncommitted_squash_off_main(
    found: UncommittedSquash | None, say: Callable[[str], None], warn: Callable[[str], None]
) -> bool:
    """Put back on main the files of the uncommitted squash *found*; return whether any went back.

    Runs before any ``git checkout``, which deletes git's squash message even
    when the branch stays the same. The files of :attr:`UncommittedSquash.paths`
    go back to main's commit (``git restore --source=HEAD --staged
    --worktree``), named in one line; once every file of the squash is back,
    the squash message goes too. The files of
    :attr:`UncommittedSquash.changed` stay as they are, named in one WARNING,
    as does every file when git refuses the restore. Nothing here stops the
    caller. None does nothing and prints nothing.
    """
    if found is None:
        return False
    if found.changed:
        warn(
            f"WARNING: {found.main_branch} keeps {', '.join(found.changed)} of the uncommitted squash of "
            f"{found.rc_branch}: changed since the squash. Put back by hand what is not yours: "
            f"git -C {shlex.quote(found.checkout)} restore --source=HEAD --staged --worktree -- "
            f"{' '.join(shlex.quote(path) for path in found.changed)}"
        )
    if not found.paths:
        return False
    restore = ["restore", "--source=HEAD", "--staged", "--worktree", "--", *_literal(found.paths)]
    done = _run_git(found.checkout, restore)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        warn(
            f"WARNING: {found.main_branch} keeps the uncommitted squash of {found.rc_branch}: git refused to "
            f"put back {', '.join(found.paths)} ({detail[0] if detail else f'exit {done.returncode}'})."
        )
        return False
    if not found.changed:
        pathlib.Path(found.message).unlink(missing_ok=True)
    say(f"  Took the uncommitted squash of {found.rc_branch} off {found.main_branch}: {', '.join(found.paths)}.")
    return True


# ---------------------------------------------------------------------------
# Pending tasks
# ---------------------------------------------------------------------------


def pending_tasks(ctx: OpsContext, project: str, version: str, err: Writer | None = None) -> list[str]:
    """``"<task id> (<state>)"`` for each task naming *version* that is not finished.

    A task is a candidate when its folder holds both ``status.md`` and a
    ``README.md`` that matches *version* (as the script's ``grep`` pattern,
    where ``.`` matches any character). Its ``## State`` is read through
    :func:`pgai_agent_kanban.task_status.read_state`; DONE and WONT-DO are
    finished. Folders are taken in code-point order, hidden ones skipped.
    """
    emit_err = err or _write_stderr
    tasks_dir = ctx.tasks_dir(project)
    try:
        names = sorted(n for n in os.listdir(tasks_dir) if not n.startswith("."))
    except OSError:
        return []
    pattern = re.compile(version.encode("ascii", errors="replace"))
    pending: list[str] = []
    for name in names:
        folder = tasks_dir / name
        if not folder.is_dir():
            continue
        status_file = f"{folder}//status.md"
        readme = folder / "README.md"
        if not os.path.isfile(status_file) or not readme.is_file():
            continue
        try:
            if not pattern.search(readme.read_bytes()):
                continue
        except OSError:
            continue
        try:
            state = read_state(status_file)
        except Exception:  # noqa: BLE001 -- an unreadable state never hides live work
            emit_err(f"WARNING: could not read ## State from {status_file}; listing the task as pending.\n")
            state = ""
        if state in _FINISHED_STATES:
            continue
        pending.append(f"{name} ({state})")
    return pending


# ---------------------------------------------------------------------------
# The verb
# ---------------------------------------------------------------------------


def cancel_rc(
    ctx: OpsContext,
    project: str,
    version: str,
    *,
    yes: bool = False,
    force: bool = False,
    prompt: Prompt | None = None,
    repo_root: str | None = None,
    out: Writer | None = None,
    err: Writer | None = None,
) -> CancelOutcome:
    """Cancel *project*'s active RC *version* (see the module docstring).

    Args:
        ctx:       Kanban root.
        project:   Project name, used as given (no prefix matching).
        version:   The RC version, ``vX.Y.Z``.
        yes:       The confirmation: proceed without asking.
        force:     Bypass only the Active-RC mismatch check. Never a
                   confirmation.
        prompt:    Asked when *yes* is False, after the plan is printed;
                   receives the question and returns the answer line, or
                   None at end of input. With neither *yes* nor *prompt*
                   the call refuses before doing anything.
        repo_root: The repository to act on, instead of project.cfg's
                   ``dev_tree_path`` (the script's ``REPO_ROOT``).
        out, err:  Receive stdout / stderr text as it is produced (default:
                   this process's streams).

    Returns:
        The :class:`CancelOutcome`.

    Raises:
        CancelRcError: a gate refused (the first, before anything is read:
            *project* is not one plain name, ``cancel_rc.project_invalid``),
            the prompt was declined or unanswered, another command still held
            the project's release lock after the wait
            (``cancel_rc.release_lock_busy``), a git step failed, or
            release-state.md could not be written. Nothing after the
            stopping point was changed.

    The question, when one is asked, is asked without the project's release
    lock (:mod:`pgai_agent_kanban.cm.release_lock`); the lock is then taken
    and the plan read and printed again before anything is changed, so an
    unanswered question never holds up a release, and a cancel that waited
    for a release that finished says there is nothing to do.
    """
    say_raw = out or _write_stdout
    warn_raw = err or _write_stderr

    try:
        require_component(project, "project")
    except ComponentRefused as exc:
        registry = ctx.kanban_root / "projects.cfg"
        # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design.
        # The project name picks the project.cfg whose dev_tree_path is the
        # repository the cancel deletes branches in; a name that is not one
        # plain name could point that read -- and the git steps -- outside
        # the kanban root. Refused before any file is read or git runs.
        # CENSUS-ANCHOR: cancel-project-not-component-01
        raise CancelRcError(
            "cancel_rc.project_invalid",
            exc.block("cancel_rc", f"grep -o '^\\[project:[^]]*\\]' {shlex.quote(str(registry))}") + "\n",
        ) from exc

    if not yes and prompt is None:
        # BLOCK-WORTHY (docs/blocking-site-census.md): an approval by design.
        # Cancelling deletes the RC branch and resets release-state.md; a
        # caller that neither confirmed nor can be asked is refused before
        # anything is read or changed.
        # CENSUS-ANCHOR: cancel-confirmation-required-01
        raise CancelRcError(
            "cancel_rc.confirmation_required",
            format_error_contract(
                "cancel_rc.confirmation_required",
                f"cancel-rc would delete the RC branch for {version} in project {project} and "
                "reset its release-state.md, and the call carried no confirmation.",
                installed_script_command(ctx.kanban_root, _SCRIPT, "--project", project, "--key", version),
            )
            + "\n",
        )

    def body(ask: Prompt | None, guard: contextlib.ExitStack | None = None) -> CancelOutcome | None:
        return _cancel_rc(
            ctx,
            project,
            version,
            force=force,
            ask=ask,
            guard=guard,
            repo_root=repo_root,
            say_raw=say_raw,
            warn_raw=warn_raw,
        )

    if not yes:
        planned = body(prompt)
        if planned is not None:
            return planned
    rerun = ["--project", project, "--key", version, "--yes", *(["--force"] if force else [])]
    with held_release_lock(
        ctx,
        project,
        command="cm/cancel-rc",
        verb="cancel_rc",
        rerun=installed_script_command(ctx.kanban_root, _SCRIPT, *rerun),
        refusal=CancelRcError,
        say=lambda line: say_raw(line + "\n"),
    ), contextlib.ExitStack() as guard:
        return body(None, guard)


def _cancel_rc(
    ctx: OpsContext,
    project: str,
    version: str,
    *,
    force: bool,
    ask: Prompt | None,
    guard: contextlib.ExitStack | None,
    repo_root: str | None,
    say_raw: Writer,
    warn_raw: Writer,
) -> CancelOutcome | None:
    """The cancel itself, from the push decision on (see :func:`cancel_rc`).

    With *ask*, the plan is printed and the question asked, and the call
    returns None once it is answered yes, having changed nothing; it returns
    the outcome only when there is nothing to cancel and nothing to close.
    Without *ask*, the cancel proceeds unasked; the caller holds the
    project's release lock. With *guard*, the ignored-file guard is entered
    on it once the arguments are valid, just before the first git command,
    and is settled when the caller closes *guard*.
    """

    def say(line: str = "") -> None:
        say_raw(line + "\n")

    # Decided before the repository is resolved, so an unresolved project's
    # skip line is printed even when the dev-tree gate below refuses.
    decision = push_decision(ctx, project)
    if decision.decision == _push_decision.UNRESOLVED:
        say(f"{_SITE_TAG} {decision.status_line}")
    push = decision.may_push

    if not repo_root:
        repo_root = _dev_tree_path(ctx, project)
    prefix = branch_prefix(ctx, project)
    main_branch = f"{prefix}main"
    remote = git_remote_name(ctx, project)
    if push and _agent_role_is_non_cm():
        say(
            f"{_SITE_TAG} Push policy: push_to_remote=true — {remote} branch delete skipped under "
            f"PGAI_AGENT_ROLE={os.environ.get('PGAI_AGENT_ROLE', '')} (only the cm role touches the remote)."
        )
    elif push:
        say(f"{_SITE_TAG} Push policy: push_to_remote=true — {remote} branch delete will proceed.")
    elif decision.decision == _push_decision.NO_PUSH:
        say(f"{_SITE_TAG} Push policy: push_to_remote=false — skipping {remote} operations. Local cleanup only.")
    release_state = ctx.release_state_path(project)

    if not _VERSION_RE.match(version):
        # BLOCK-WORTHY (docs/blocking-site-census.md): a malformed version
        # names no RC branch; refused before any git or file work.
        # CENSUS-ANCHOR: cancel-version-format-01
        raise CancelRcError(
            "cancel_rc.refused",
            f"ERROR: invalid version format: '{version}'\nExpected format: vX.Y.Z (e.g. v0.15.4)\n",
        )
    if guard is not None:
        # Entered only now, so every refusal above starts no process and copies nothing.
        guard.enter_context(kept_through_release(lambda: (repo_root, prefix), version, say_raw, warn_raw))
    rc_branch = f"{prefix}rc/{version}"
    git = _Git(repo_root, say_raw, warn_raw)

    if not push:
        say(f"push_to_remote=false — skipping git fetch {remote} (local-only install).")
    elif _agent_role_is_non_cm():
        say(
            f"PGAI_AGENT_ROLE={os.environ.get('PGAI_AGENT_ROLE', '')} — skipping git fetch {remote} "
            "(only the cm role touches the remote; local refs are used as-is)."
        )
    else:
        say(f"Fetching {remote}...")
        git.step("fetch", remote)

    current = git.current_branch()
    if current not in (main_branch, rc_branch):
        # BLOCK-WORTHY (docs/blocking-site-census.md): deleting or switching
        # branches from an unrelated checkout could discard someone's work.
        # CENSUS-ANCHOR: cancel-current-branch-01
        raise CancelRcError(
            "cancel_rc.refused",
            f"ERROR: must be on '{main_branch}' or '{rc_branch}' to cancel this RC\n"
            f"Current branch: {current}\n"
            f"Please checkout {main_branch} or {rc_branch} first.\n",
        )

    if not release_state.is_file():
        # BLOCK-WORTHY (docs/blocking-site-census.md): without release-state.md
        # there is no record of which RC is active to check or reset.
        # CENSUS-ANCHOR: cancel-release-state-missing-01
        raise CancelRcError(
            "cancel_rc.refused",
            f"ERROR: project-scoped release-state.md not found: {release_state}\n"
            "Expected path: $KANBAN_ROOT/projects/<name>/release-state.md\n",
        )
    active = read_state_field(str(release_state), "Active RC")
    # Carried forward unchanged by the reset below; never computed or cleared.
    # Read as a section ending at the next heading, so an empty field is ""
    # (left as written) and never the value of a block after it.
    last_released = _last_released(release_state)

    local_exists = git.quiet("rev-parse", "--verify", f"refs/heads/{rc_branch}").returncode == 0
    # Only a project that pushes asks its remote; one that does not contacts none.
    # Under a role other than cm the remote is not asked either: its answer
    # is unknown, read as absent here, and the remote delete below is skipped.
    role_skip = role_remote_skip_line(f"git ls-remote --heads {remote} {rc_branch}") if push else ""
    if role_skip:
        say(role_skip)
    remote_exists = False
    if push and not role_skip:
        listed = git.quiet("ls-remote", "--exit-code", "--heads", remote, rc_branch)
        answer = remote_listing_answer(listed)
        if answer is None:
            unanswered = remote_unanswered_line(listed, remote, rc_branch)
            rerun = ["--project", project, "--key", version, *(["--force"] if force else [])]
            # BLOCK-WORTHY (docs/blocking-site-census.md): verification unable
            # to run. A remote that did not answer may still hold the RC
            # branch; deleting the local branch and clearing Active RC on that
            # guess would leave the version unopenable. Nothing is changed.
            # CENSUS-ANCHOR: cancel-remote-unanswered-01
            raise CancelRcError(
                "cancel_rc.remote_unanswered",
                f"ERROR: {unanswered}; nothing was changed.\n"
                + format_error_contract(
                    "cancel_rc.remote_unanswered",
                    f"cancel-rc stopped before changing anything: {unanswered}, and a remote that did not "
                    f"answer may still hold the branch. Run the cancel again once {remote} answers.",
                    f"git -C {shlex.quote(repo_root)} ls-remote --heads {shlex.quote(remote)} "
                    f"{shlex.quote(rc_branch)} && {installed_script_command(ctx.kanban_root, _SCRIPT, *rerun)}",
                )
                + "\n",
            )
        remote_exists = answer

    if active == "none" and not local_exists and not remote_exists:
        warn_raw("INFO: RC cancellation already complete (idempotent run).\n")
        say("  Active RC on main: none")
        if role_skip:
            say(f"  {rc_branch}: not found locally; {remote} not asked")
        else:
            say(f"  {rc_branch}: not found locally or on {remote}")
        # An earlier run that stopped after the release-state reset (a
        # failed fast-forward of main, say) never reached the per-RC record:
        # close it now so it reads cancelled and the attempt count holds. A
        # record already archived to history/ has left its slot and is not
        # touched; no record is ever created here. Closing it is a change,
        # made only under the release lock: a cancel that asks re-reads first.
        # The earlier run may also have stopped before it retired the
        # version's approval gates; they are retired with the record closed.
        record = _rc_record_path(ctx, project, version)
        retired: tuple[str, ...] = ()
        if record.is_file():
            shipped = _rc_record_shipped(record)
            if ask is not None and not shipped:
                return None
            if not shipped:
                say("  Per-RC record still open from an earlier run; marking it cancelled.")
                retired = _retire_approval_gates(ctx, project, version, rc_branch, say, warn_raw)
            _archive_rc_record(ctx, project, version, say, warn_raw)
            say()
            say("Nothing else to do. Exiting cleanly.")
        else:
            say()
            say("Nothing to do. Exiting cleanly.")
        return CancelOutcome(rc_branch, "already_cancelled", retired_gates=retired)

    if active not in ("none", version):
        if not force:
            # BLOCK-WORTHY (docs/blocking-site-census.md): cancelling an RC
            # other than the active one is almost always a typo and hard to
            # undo; force is the deliberate override.
            # CENSUS-ANCHOR: cancel-active-rc-mismatch-01
            raise CancelRcError(
                "cancel_rc.refused",
                "ERROR: Active RC mismatch.\n"
                f"  release-state.md shows Active RC = '{active}'\n"
                f"  You requested cancel of: '{version}'\n"
                "  Only the active RC can be cancelled.\n",
            )
        warn_raw(
            "WARNING: Active RC mismatch (--force bypassing check).\n"
            f"  release-state.md shows Active RC = '{active}'\n"
            f"  Cancelling: '{version}'; release-state.md describes another RC and is left unchanged.\n"
        )
    reset_release_state = active == version
    # Found while the RC branch is still there to compare against; a cancel
    # cut short after this reset and before the branch deletes is finished
    # by a re-run, which finds the RC branch still in place.
    unfinished = (
        find_unfinished_release(git.repo, version, main_branch, rc_branch, f"{prefix}{version}", remote)
        if local_exists
        else None
    )
    squash = find_uncommitted_squash(git.repo, main_branch, rc_branch) if local_exists else None

    say()
    say(f"RC to cancel: {rc_branch}")
    say(f"Current Active RC on main: {active}")
    say()
    pinned = pinned_worktrees(git.repo, rc_branch) if local_exists else []
    pending = pending_tasks(ctx, project, version, warn_raw)
    if pending:
        say(f"Pending tasks for {version}:")
        for task in pending:
            say(f"  - {task}")
        say()
        say("NOTE: These tasks will NOT be automatically cancelled by this script.")
        say("      You should manually set them to WONT-DO after cancellation.")
        say()
    else:
        say(f"No pending tasks found for {version} in kanban root.")
        say()

    if ask is not None:
        restores_main = squash is not None and bool(squash.paths)
        resets_main = unfinished is not None and unfinished.resettable
        say("This will:")
        if restores_main:
            say(f"  - {uncommitted_squash_plan_line(squash)}")
        if resets_main:
            say(f"  - {unfinished_release_plan_line(unfinished)}")
        for path in pinned:
            say(f"  - Remove worktree {path} (checked out on {rc_branch})")
        if remote_exists:
            say(f"  - Delete {rc_branch} from {remote}")
        if local_exists:
            say(f"  - Delete local branch {rc_branch}")
        if reset_release_state:
            say("  - Reset release-state.md: Active RC -> none")
        say(f"  - Retire the approval gates of {version}, so no later cut of it counts them")
        say()
        if resets_main or restores_main:
            say(f"This does NOT move {main_branch} otherwise, does NOT delete any tags.")
        else:
            say("This does NOT touch main, does NOT delete any tags.")
        say()
        answer = ask(f"Proceed with cancellation of {rc_branch}? [y/N] ")
        if answer is None:
            raise CancelRcError("cancel_rc.declined", "")
        if answer.strip(" \t").lower() not in _YES_ANSWERS:
            say("Cancelled. No changes made.")
            raise CancelRcError("cancel_rc.declined", "")
        say()
        return None

    # The uncommitted squash goes first: any checkout deletes git's squash
    # message, which is how it is told from the operator's own staged work.
    # The switch to main comes next, ahead of every delete, so a switch git
    # refuses (another worktree has main, a change it would overwrite) stops
    # the cancel with both branches and release-state.md as they were.
    take_uncommitted_squash_off_main(squash, say, lambda line: warn_raw(line + "\n"))
    if current == rc_branch or reset_release_state:
        say(f"Switching to {main_branch}...")
        git.step("checkout", main_branch)
    take_unfinished_release_off_main(git.repo, unfinished, say, lambda line: warn_raw(line + "\n"))

    if pinned:
        say(f"Removing worktrees checked out on {rc_branch}...")
        _remove_pinned_worktrees(ctx, project, version, git, pinned, say)

    if push and role_skip:
        say(f"  {rc_branch} on {remote} is unknown (not asked) — skipping remote delete; only the cm role touches it.")
    elif push:
        if remote_exists:
            say(f"Deleting {rc_branch} from {remote}...")
            git.step("push", remote, "--delete", rc_branch)
            say(f"  Deleted {rc_branch} from {remote}.")
        else:
            say(f"  {rc_branch} not found on {remote} — skipping remote delete (idempotent).")
    else:
        say(
            f"[push_to_remote=false] skipping {remote} push for {project}: "
            f"git push {remote} --delete {rc_branch} (Step 8)"
        )

    if local_exists:
        if current == rc_branch and push:
            _take_in_remote_main(git, remote, main_branch)
        say(f"Deleting local branch {rc_branch}...")
        git.step("branch", "-D", rc_branch)
        say(f"  Deleted local branch {rc_branch}.")
    else:
        say(f"  Local branch {rc_branch} not found — skipping local delete (idempotent).")

    if reset_release_state:
        say("Resetting project-scoped release-state.md (Active RC -> none)...")
        if last_released == "":
            warn_raw(
                "WARNING: the Last Released field has no value in release-state.md; it is left as written.\n"
                f"  Set it to 'none' or the last shipped vX.Y.Z version in {release_state}.\n"
            )
        _reset_release_state(release_state, last_released)
        say("  release-state.md reset.")
        say(f"  Path: {release_state}")
        retired = _retire_approval_gates(ctx, project, version, rc_branch, say, warn_raw)
        if push:
            if _take_in_remote_main(git, remote, main_branch) == "merged":
                say(f"  {main_branch} took {remote}/{main_branch} in with a merge commit.")
            else:
                say(f"  {main_branch} fast-forward updated from {remote}.")
        else:
            say(
                f"[push_to_remote=false] skipping {remote} pull for {project}: "
                f"merge --ff-only {remote}/{main_branch} (Step 10)"
            )
            say(f"  {main_branch} checked out locally; no pull (push_to_remote=false).")
    elif active == "none":
        say("  Active RC already none — skipping release-state.md reset (idempotent).")
        retired = _retire_approval_gates(ctx, project, version, rc_branch, say, warn_raw)
    else:
        say(f"  Active RC is {active}, not {version} — release-state.md left unchanged (--force).")
        retired = _retire_approval_gates(ctx, project, version, rc_branch, say, warn_raw)

    _archive_rc_record(ctx, project, version, say, warn_raw)

    say()
    say("RC cancellation complete.")
    say(f"  Cancelled: {rc_branch}")
    say(f"  Cancelled at: {datetime.datetime.now().astimezone().isoformat(timespec='seconds')}")
    say()
    if pending:
        say("Reminder: mark these tasks as WONT-DO in the kanban:")
        for task in pending:
            say(f"  - {task}")
        say()
    say("Reminder: close the requirements bundle intake item to prevent re-selection:")
    say(f"  close.sh --project {project} --key {version}-bugfix-bundle-<YYYYMMDD> --state wont-do")
    say("  (replace <YYYYMMDD> with the date suffix on the bundle file in requirements/)")
    say("  Leaving the bundle live re-arms the discovery re-selection path.")
    say()
    say(
        "The chain opens the next RC itself when PM decomposes the next requirement; "
        f"to start one, run scripts/intake.sh --project {project} vX.Y.Z-<name>.md."
    )
    return CancelOutcome(rc_branch, "cancelled", tuple(pending), reset_release_state, retired)


def _take_in_remote_main(git: _Git, remote: str, main_branch: str) -> str:
    """Bring ``<remote>/<main_branch>`` into the checked-out main (:mod:`pgai_agent_kanban.cm.remote_main`).

    Returns ``"fast-forwarded"`` or ``"merged"``. Imported here, not at the
    top, because that module imports this one.
    """
    from pgai_agent_kanban.cm import remote_main

    try:
        return remote_main.take_in_remote_main(git.repo, remote, main_branch, out=git.out, err=git.err)
    except remote_main.RemoteMainError as exc:
        # BLOCK-WORTHY (docs/blocking-site-census.md): the refusal is
        # remote_main's own (remote-main-*-01); main and the working tree
        # are as they were, and the cancel stops there. A failing git
        # command ends the cancel as any other git step does: its own
        # message, already shown, and its exit code.
        if exc.error == "remote_main.git_failed":
            raise CancelRcError("cancel_rc.git_failed", "", exit_code=exc.exit_code) from exc
        raise CancelRcError(exc.error, exc.text, exit_code=exc.exit_code) from exc


def _retire_approval_gates(
    ctx: OpsContext, project: str, version: str, rc_branch: str, say: Callable[[str], None], warn: Writer
) -> tuple[str, ...]:
    """Retire *version*'s approval gates, narrating each; ``"<gate id> (<state>)"`` per gate retired.

    Never fails the cancel: a README that cannot be written is one warning line.
    """
    retired, failures = retire_gates(str(ctx.tasks_dir(project)), version, rc_branch)
    for gate_id, state in retired:
        say(f"  Retired approval gate {gate_id} (State {state}): no later cut of {version} counts it.")
    for failure in failures:
        warn(f"  WARNING: {failure}; a later cut still counts it only if it is that cut's own gate.\n")
    if not retired and not failures:
        say(f"  No approval gate of {version} to retire.")
    return tuple(f"{gate_id} ({state})" for gate_id, state in retired)


def _last_released(release_state: pathlib.Path) -> str | None:
    """Return release-state.md's ``## Last Released`` value, keeping absent and empty apart.

    The section is read by :func:`read_section` with the release-state
    reading (``exact_heading`` and ``comments``, as ``cm/read_state_field``
    reads every release-state field) and its value by
    :func:`first_value_line`. Returns ``None`` when the heading is absent,
    ``""`` when it holds no value, otherwise the value (which may be the
    literal ``none``).
    """
    body = read_section(release_state.read_text(encoding="utf-8"), "Last Released", exact_heading=True, comments=True)
    return None if body is None else first_value_line(body)


def _reset_release_state(release_state: pathlib.Path, last_released: str | None) -> None:
    """Reset the three RC fields to none, writing Last Released back unchanged.

    *last_released* is the field as ``_last_released`` read it: a value
    is written back as it was, ``None`` (no heading) is written as ``none``,
    and ``""`` (a heading with no value) is not named to the writer at all,
    so the empty field is left exactly as written.
    """
    updates = {"Active RC": "none", "RC Opened At": "none", "RC Opened By Task": "none"}
    if last_released is None:
        updates["Last Released"] = "none"
    elif last_released:
        updates["Last Released"] = last_released
    try:
        write_rc_state.update_release_state_fields(str(release_state), updates)
    except ValueError as exc:
        raise CancelRcError(
            "cancel_rc.write_failed", f"write_rc_state.py release-state: error: {exc}\n", exit_code=2
        ) from exc
    except OSError as exc:
        raise CancelRcError("cancel_rc.write_failed", f"ERROR: could not rewrite {release_state}: {exc}\n") from exc


def _rc_record_path(ctx: OpsContext, project: str, version: str) -> pathlib.Path:
    """The per-RC record slot, ``<project root>/release-state/<version>.json``."""
    return ctx.project_root(project) / "release-state" / f"{version}.json"


def _rc_record_shipped(record: pathlib.Path) -> bool:
    """True when the per-RC record at *record* reads ``"outcome": "shipped"``.

    A record that is missing, unreadable or not a JSON object is not shipped,
    so a cancel still closes it as it always has.
    """
    try:
        state = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    return isinstance(state, dict) and state.get("outcome") == "shipped"


def _archive_rc_record(ctx: OpsContext, project: str, version: str, say: Callable[[str], None], warn: Writer) -> None:
    """Mark ``release-state/<version>.json`` cancelled, then archive it to history/.

    The record of a version that shipped (:func:`_rc_record_shipped`) is left
    byte for byte as it is, with one line saying so: a release that shipped
    is never turned into a cancelled one. Never fails the cancel: a write or
    archive failure is one warning line.
    """
    state_dir = ctx.project_root(project) / "release-state"
    if _rc_record_shipped(_rc_record_path(ctx, project, version)):
        say(f"  {version} was shipped; its per-RC record is left as it is.")
        return
    record = str(_rc_record_path(ctx, project, version))
    closed_at = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        write_rc_state.write_cancel(record, version, closed_at, say=say)
    except Exception:  # noqa: BLE001 -- non-blocking by contract
        warn(f"  WARNING: could not update per-RC release-state JSON at {record}\n")
    try:
        write_rc_state.archive_cancelled(record, version, closed_at, say=say)
    except Exception:  # noqa: BLE001 -- non-blocking by contract
        warn(f"  WARNING: could not archive per-RC release-state JSON from {record}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _stdin_prompt(question: str) -> str | None:
    """Ask on stdin as bash ``read -r -p`` does; None when no full line arrives.

    The question is shown (on stderr) only when stdin is a terminal. An
    answer cut off by end of input counts as no answer.
    """
    if sys.stdin is None:
        return None
    if sys.stdin.isatty():
        _write_stderr(question)
    line = sys.stdin.readline()
    if not line.endswith("\n"):
        return None
    return line[:-1]


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m pgai_agent_kanban.cm cancel_rc", add_help=False)
    parser.add_argument(
        "--kanban-root",
        required=True,
        help="kanban root holding projects.cfg and projects/ (required)",
    )
    parser.add_argument(
        "--project",
        required=True,
        help="project name, used as given with no prefix matching (required)",
    )
    parser.add_argument(
        "--key",
        required=True,
        help="the active RC version to cancel, vX.Y.Z (required)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="proceed without asking for confirmation",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="bypass only the Active-RC mismatch check; never a confirmation",
    )
    parser.add_argument(
        "--repo-root",
        default="",
        help="repository to act on (default: project.cfg's dev_tree_path)",
    )
    return parser


def _take_off_main_cli(argv: list[str]) -> int:
    """Run ``take_unfinished_release_off_main`` from the command line, as Step 6 of ``cm/release.sh`` does.

    Takes the commits an interrupted release of ``--version`` left on
    ``--main-branch`` off it (:func:`find_unfinished_release`,
    :func:`take_unfinished_release_off_main`): their line goes to stdout,
    a WARNING that main keeps them to stderr. Exit 0 when main is ready
    for the squash (nothing found, taken off, or kept with the WARNING),
    :data:`EXIT_TAG_HOLDS_THEM` when the tag ``--tag`` holds them, 2 on a
    usage error.
    """
    parser = argparse.ArgumentParser(prog="python3 -m pgai_agent_kanban.cm take_unfinished_release_off_main")
    parser.add_argument("--repo", required=True, help="the repository, e.g. /path/to/dev-tree")
    parser.add_argument("--version", required=True, help="the release, e.g. v1.2.3")
    parser.add_argument("--main-branch", required=True, help="the main branch, e.g. ai_main")
    parser.add_argument("--rc-branch", required=True, help="the release's RC branch, e.g. ai_rc/v1.2.3")
    parser.add_argument("--tag", required=True, help="the release's tag, e.g. ai_v1.2.3")
    parser.add_argument("--remote", required=True, help="the remote whose main is read locally, e.g. origin")
    opts = parser.parse_args(argv)
    found = find_unfinished_release(opts.repo, opts.version, opts.main_branch, opts.rc_branch, opts.tag, opts.remote)
    take_unfinished_release_off_main(
        opts.repo, found, lambda line: _write_stdout(line + "\n"), lambda line: _write_stderr(line + "\n")
    )
    return EXIT_TAG_HOLDS_THEM if found is not None and found.released else 0


def _cli_main(argv: list[str] | None = None) -> int:
    """Run ``cancel_rc`` from the command line (see the module docstring).

    Prints the narration to stdout; a refusal's remaining text goes to
    stderr and the exit code is :func:`cancel_exit_code`'s. A refusal whose
    text carries a dual-channel block is also recorded in the refusal
    ledger of the ``--project`` it names; the printed text is not altered.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in CLI_VERBS:
        _write_stderr(f"cm: VERB must be one of: {', '.join(CLI_VERBS)}\n")
        return EXIT_REFUSED
    if args[0] == "take_unfinished_release_off_main":
        return _take_off_main_cli(args[1:])
    opts = _cli_parser().parse_args(args[1:])
    ctx = OpsContext(kanban_root=pathlib.Path(opts.kanban_root))
    try:
        cancel_rc(
            ctx,
            opts.project,
            opts.key,
            yes=opts.yes,
            force=opts.force,
            prompt=_stdin_prompt,
            repo_root=opts.repo_root or None,
        )
    except CancelRcError as exc:
        record_refusal_text(exc.text, project=opts.project, kanban_root=ctx.kanban_root, surface="cancel.py:cancel_rc")
        if exc.text:
            _write_stderr(exc.text)
        return cancel_exit_code(exc)
    return 0
