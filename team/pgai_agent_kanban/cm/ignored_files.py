"""
ignored_files.py — the operator's ignored files outlast the release commands' branch switches.

git treats an ignored file as expendable: ``checkout``, ``merge``, ``merge
--squash`` and ``reset --keep`` overwrite or remove one without a word when the
branch they write tracks a file in its place. ``open-rc.sh``, ``release.sh``,
``ship-rc.sh``, ``cancel-rc.sh`` and ``unwind-rc.sh`` call this module once
before their first switch and once when they end, so a file such as a
machine's own ``local.cfg`` is never lost.

:func:`set_aside` (before the switch) finds each ignored file that one of the
given refs tracks a file in the place of -- the file itself, every file in an
ignored folder where a ref tracks a file, or an ignored file where a ref
tracks a folder -- and copies it, as it is, to
``<git dir>/kept-ignored-files/set-aside/<path>``. The files are found from
git: one ``ls-tree`` per ref, less ``ls-files``, then one ``check-ignore``;
there is no list of names to keep and never one git process per file. A copy
already there (made earlier in the same command) is kept; one that differs
from the file (left by a killed run) is first kept as below. A copy that
cannot be made is one WARNING. With nothing to copy no folder is made and
nothing is printed.

:func:`put_back` (when the command ends) settles every copy in that folder,
also one a killed run left:

* the file is gone: the copy is put back in its place, with one line;
* the file is unchanged: the copy goes, with no line;
* the branch replaced the file: the copy is kept in
  ``<git dir>/kept-ignored-files/<UTC stamp>-<suffix>/<path>`` and one line
  names it in a form that can be pasted into a shell.

Neither ever refuses, stops a command or changes its exit status.
:func:`kept` is the two around a ``with`` block, and :func:`kept_through_release`
that block for the RC branch and main of a release (``ship-rc``,
``cancel-rc`` and ``unwind-rc`` hold it inside their release lock).

Command line, for the shell scripts (always exits 0)::

    python3 -m pgai_agent_kanban.cm.ignored_files set-aside --repo /path/to/dev-tree \\
        [--label '[cm-release]'] ai_rc/v1.2.3 ai_main
    python3 -m pgai_agent_kanban.cm.ignored_files put-back --repo /path/to/dev-tree [--label '[cm-release]']

The lines go to stdout and a WARNING to stderr, each after ``--label``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import filecmp
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.timeutil import compact_utc_stamp  # noqa: E402
from pgai_agent_kanban.ops.errors import CliRefusal  # noqa: E402

__all__ = ["KEPT_FOLDER", "kept", "kept_through_release", "put_back", "set_aside"]

#: The folder under the repository's git dir that holds the copies.
KEPT_FOLDER = "kept-ignored-files"
_SET_ASIDE = "set-aside"

Say = Callable[[str], None]


def _git(top: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    """``git -C <top> <args>``, output captured as text; a missing git reads as exit 127."""
    try:
        return subprocess.run(
            ["git", "-C", top, *args],
            input=stdin,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            check=False,
            stdin=None if stdin is not None else subprocess.DEVNULL,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(["git", *args], 127, "", str(exc))


def _locate(repo: str) -> tuple[pathlib.Path, pathlib.Path] | None:
    """The work tree's top and the absolute git dir of *repo*; None when it is not a work tree."""
    done = _git(repo, "rev-parse", "--show-toplevel", "--absolute-git-dir")
    lines = done.stdout.splitlines()
    if done.returncode != 0 or len(lines) != 2:
        return None
    return pathlib.Path(lines[0]), pathlib.Path(lines[1])


def _is_folder(path: pathlib.Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _files_under(top: pathlib.Path, folder: str) -> Iterator[str]:
    """Every file and symlink below *folder* (relative to *top*), as paths relative to *top*."""
    for root, dirs, files in os.walk(top / folder):
        rel = pathlib.Path(root).relative_to(top)
        for name in files + [d for d in dirs if (pathlib.Path(root) / d).is_symlink()]:
            yield (rel / name).as_posix()


def _in_the_way(top: pathlib.Path, ref_paths: set[str]) -> set[str]:
    """The paths in the work tree that a switch to a tree holding *ref_paths* would write over."""
    found: set[str] = set()
    checked: dict[str, bool] = {}
    for path in ref_paths:
        full = top / path
        if _is_folder(full):
            found.update(_files_under(top, path))
            continue
        if os.path.lexists(full):
            found.add(path)
            continue
        parts = path.split("/")
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            if parent not in checked:
                checked[parent] = os.path.lexists(top / parent) and not _is_folder(top / parent)
            if checked[parent]:
                found.add(parent)
                break
    return found


def _ignored_in_the_way(top: pathlib.Path, refs: Iterable[str]) -> list[str]:
    """The ignored, untracked files in *top* that a ref in *refs* tracks a file in the place of."""
    ref_paths: set[str] = set()
    for ref in refs:
        listed = _git(str(top), "ls-tree", "-r", "-z", "--full-tree", ref)
        if listed.returncode != 0:
            continue
        for entry in listed.stdout.split("\0"):
            meta, _, path = entry.partition("\t")
            if path and meta.split(" ")[1:2] == ["blob"]:
                ref_paths.add(path)
    if not ref_paths:
        return []
    tracked = _git(str(top), "ls-files", "-z")
    ref_paths.difference_update(tracked.stdout.split("\0") if tracked.returncode == 0 else ())
    candidates = sorted(_in_the_way(top, ref_paths))
    if not candidates:
        return []
    ignored = _git(str(top), "check-ignore", "-z", "--stdin", stdin="\0".join(candidates) + "\0")
    return sorted(path for path in ignored.stdout.split("\0") if path) if ignored.returncode == 0 else []


def _same(copy: pathlib.Path, path: pathlib.Path) -> bool:
    """True when *path* holds what *copy* holds: the same symlink target, or a regular file with the same bytes."""
    if copy.is_symlink() or path.is_symlink():
        return copy.is_symlink() and path.is_symlink() and os.readlink(copy) == os.readlink(path)
    return path.is_file() and filecmp.cmp(copy, path, shallow=False)


def _keep(folder: pathlib.Path, kept_dir: list[pathlib.Path], rel: str, copy: pathlib.Path) -> pathlib.Path:
    """Move *copy* into this call's kept folder (made on first use); the new path."""
    if not kept_dir:
        stamp = compact_utc_stamp(datetime.datetime.now(datetime.UTC))
        kept_dir.append(pathlib.Path(tempfile.mkdtemp(prefix=f"{stamp}-", dir=folder)))
    target = kept_dir[0] / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(copy), str(target))
    return target


def _kept_line(rel: str, target: pathlib.Path, why: str) -> str:
    return f"Kept a copy of the ignored file {shlex.quote(rel)}, {why}: {shlex.quote(str(target))}"


def _prune(folder: pathlib.Path) -> None:
    """Remove the empty folders left under *folder*, then *folder* and its parent when empty."""
    for root, dirs, _files in os.walk(folder, topdown=False):
        for name in dirs:
            with contextlib.suppress(OSError):
                (pathlib.Path(root) / name).rmdir()
    for empty in (folder, folder.parent):
        with contextlib.suppress(OSError):
            empty.rmdir()


def set_aside(repo: str, refs: Iterable[str], warn: Say, say: Say | None = None) -> int:
    """Copy each ignored file of *repo* that a ref in *refs* tracks a file in the place of (see the module docstring).

    Args:
        repo: The work tree, or a folder in it.
        refs: The branches (or other refs) the command is about to write into the work tree; one that does
              not exist is passed over.
        warn: Receives one WARNING line per copy that could not be made.
        say:  Receives the line for a copy a killed run left that differs from the file; *warn* when None.

    Returns:
        The number of files copied.
    """
    located = _locate(repo)
    if located is None:
        return 0
    top, git_dir = located
    folder = git_dir / KEPT_FOLDER
    copied, kept_dir = 0, []
    for rel in _ignored_in_the_way(top, refs):
        source, copy = top / rel, folder / _SET_ASIDE / rel
        try:
            if os.path.lexists(copy):
                if _same(copy, source):
                    continue
                target = _keep(folder, kept_dir, rel, copy)
                (say or warn)(_kept_line(rel, target, "set aside by a run that did not finish"))
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, copy, follow_symlinks=False)
            copied += 1
        except OSError as exc:
            warn(
                f"WARNING: could not keep a copy of the ignored file {shlex.quote(rel)} in {shlex.quote(str(folder))} "
                f"({exc}); a branch switch may write over it."
            )
    return copied


def put_back(repo: str, say: Say, warn: Say | None = None) -> None:
    """Settle every copy :func:`set_aside` made in *repo*, also one a killed run left (see the module docstring).

    Args:
        repo: The work tree, or a folder in it.
        say:  Receives one line per file put back and per copy kept.
        warn: Receives one WARNING line per copy that could be neither put back nor kept; *say* when None.
    """
    located = _locate(repo)
    if located is None:
        return
    top, git_dir = located
    folder = git_dir / KEPT_FOLDER
    pending = folder / _SET_ASIDE
    if not _is_folder(pending):
        return
    kept_dir: list[pathlib.Path] = []
    for rel in sorted(_files_under(pending, ".")):
        rel = rel.removeprefix("./")
        copy, path = pending / rel, top / rel
        try:
            if os.path.lexists(path) and _same(copy, path):
                copy.unlink()
                continue
            parents = [p for p in pathlib.PurePosixPath(rel).parents if str(p) != "."]
            if not os.path.lexists(path) and all(_is_folder(top / p) or not os.path.lexists(top / p) for p in parents):
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(copy), str(path))
                say(f"Put back the ignored file {shlex.quote(rel)}, which a branch switch had removed.")
                continue
            target = _keep(folder, kept_dir, rel, copy)
            say(_kept_line(rel, target, "which a branch replaced"))
        except OSError as exc:
            (warn or say)(
                f"WARNING: could not put back the ignored file {shlex.quote(rel)} ({exc}); its copy stays at "
                f"{shlex.quote(str(copy))}."
            )
    _prune(pending)


@contextlib.contextmanager
def kept(repo: str, refs: Iterable[str], say: Say, warn: Say) -> Iterator[None]:
    """:func:`set_aside` before the ``with`` block and :func:`put_back` after it, however it ends."""
    set_aside(repo, refs, warn, say)
    try:
        yield
    finally:
        put_back(repo, say, warn)


def kept_through_release(
    resolve: Callable[[], tuple[str, str]], version: str, out: Say, err: Say
) -> contextlib.AbstractContextManager[None]:
    """:func:`kept` for a release command of *version*: the RC branch and main of the repository *resolve* names.

    Args:
        resolve:  Returns the repository and the branch prefix; a refusal it raises keeps nothing here, and
                  the command raises the same refusal at its own place.
        version:  The release version, e.g. ``v1.2.3``.
        out, err: Receive the lines and the WARNINGs, each with its newline.
    """
    try:
        repo, prefix = resolve()
    except CliRefusal:
        return contextlib.nullcontext()
    refs = [f"{prefix}rc/{version}", f"{prefix}main"]
    return kept(repo, refs, lambda line: out(line + "\n"), lambda line: err(line + "\n"))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ignored_files",
        description=(
            "Keep the ignored files of a work tree that a branch switch would write over: set-aside copies them "
            "before the switch, put-back puts back the ones that are gone and names the copies of the ones the "
            "branch replaced. Always exits 0."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    aside = commands.add_parser("set-aside", help="copy the ignored files the refs track a file in the place of")
    aside.add_argument("refs", nargs="+", help="the branches the command is about to write, e.g. ai_rc/v1.2.3 ai_main")
    back = commands.add_parser("put-back", help="settle the copies set-aside made")
    for sub in (aside, back):
        sub.add_argument("--repo", required=True, help="the work tree, e.g. ~/develop/project")
        sub.add_argument("--label", default="", help="put before each line, e.g. [cm-release]")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run ``set-aside`` or ``put-back``; 0 whatever happened, a usage error included."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit:
        return 0
    label = f"{args.label} " if args.label else ""

    def say(line: str) -> None:
        print(f"{label}{line}", flush=True)

    def warn(line: str) -> None:
        print(f"{label}{line}", file=sys.stderr, flush=True)

    try:
        if args.command == "set-aside":
            set_aside(args.repo, args.refs, warn, say)
        else:
            put_back(args.repo, say, warn)
    except Exception as exc:  # noqa: BLE001 -- the command line never stops the release command that runs it
        warn(f"WARNING: ignored_files {args.command} stopped early ({type(exc).__name__}: {exc}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
