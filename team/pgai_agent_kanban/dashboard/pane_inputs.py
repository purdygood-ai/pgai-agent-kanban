"""
pgai_agent_kanban.dashboard.pane_inputs — a dashboard pane's input-set
members, listed in process.

``team/scripts/dashboard/lib/pane_inputs.sh`` declares each pane's input
set kinds and expands them into paths through the bash ``pp_*`` resolvers;
that expansion starts programs (a project with no ``dev_tree_path`` of its
own resolves the global one through Python).  A board snapshot build is
already one Python process, so it lists its input set here instead, with
the Python twins of those resolvers and no child process:

    bash (pane_inputs.sh)                 Python twin used here
    ------------------------------------  -----------------------------------------
    _pp_registered_project_names          ops.projects.registered_project_names
    pp_project_root, pp_tasks_dir,        <kanban_root>/projects/<name>/...
      pp_queue_path, pp_requirements_dir,   (string concatenation, as the bash does)
      pp_bugs_dir, pp_priority_dir,
      pp_release_state
    pp_resolve_dev_tree                   lib.dev_tree.resolve_dev_tree
    git_dir_paths_resolve                 _git_dirs below

:func:`input_members` lists the members of the Control, Work and Tags kinds
-- the set pane_inputs.sh declares for the board columns (column-render.sh)
-- as ``pane_inputs_members`` prints them for the same tree: files plus the
folders holding them, a glob matching no hidden name, ``**`` listing a
folder and everything below it without descending a symlinked folder, and
a path counted only while it exists.  Which paths are listed is the
contract; their order (set order, names sorted by code point) is not.  One
Control member is left out: the wake stop file and its folder when they
sit outside the kanban root (and the old place under the temp root), which
no board column shows.
Other kinds are not listed here (:class:`ValueError`).
"""

from __future__ import annotations

import os
import pathlib
import re
from collections.abc import Iterable

__all__ = ["BOARD_KINDS", "SUPPORTED_KINDS", "input_members"]

#: The kinds pane_inputs.sh declares for the board columns, Control first.
BOARD_KINDS = ("Control", "Work", "Tags")

#: The kinds :func:`input_members` can list.
SUPPORTED_KINDS = frozenset(BOARD_KINDS)

#: A project name the registry readers list (``SOP-core.md``, "Projects Layout").
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")

#: A worktree checkout's ``.git`` file line (git_dir_paths.sh's regex).
_GITDIR_LINE = re.compile(r"gitdir:\s*(.*\S)\s*")

#: This tree's config folder: the folder beside the pgai_agent_kanban package.
_CONFIG_DIR = pathlib.Path(__file__).resolve().parents[2] / "config"


def _entries(folder: str, *, folders_only: bool = False) -> list[str]:
    """``<folder>/*`` (``<folder>/*/`` with *folders_only*): every entry whose name is not hidden."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    paths = [os.path.join(folder, name) for name in names if not name.startswith(".")]
    return [path for path in paths if os.path.isdir(path)] if folders_only else paths


def _tree(folder: str) -> list[str]:
    """``<folder>/**`` under globstar: the folder, then every entry below it whose name is not hidden.

    Depth first, as bash lists it; a symlinked folder is listed but not
    descended, as bash's globstar does.
    """
    if not os.path.isdir(folder):
        return []
    paths = [folder]

    def walk(parent: str) -> None:
        for path in _entries(parent):
            paths.append(path)
            if os.path.isdir(path) and not os.path.islink(path):
                walk(path)

    walk(folder)
    return paths


def _git_dirs(dev_tree: str) -> tuple[str, str] | None:
    """``git_dir_paths_resolve``: (git dir, common dir) for *dev_tree*, or None when it holds no git dir."""
    dot = os.path.join(dev_tree, ".git")
    if os.path.isdir(dot):
        git_dir = dot
    elif os.path.isfile(dot):
        try:
            with open(dot, encoding="utf-8", errors="replace") as handle:
                line = handle.readline().rstrip("\n").removesuffix("\r")
        except OSError:
            return None
        match = _GITDIR_LINE.fullmatch(line)
        if match is None:
            return None
        git_dir = os.path.join(dev_tree, match.group(1))
    elif os.path.isfile(os.path.join(dev_tree, "HEAD")) and os.path.isdir(os.path.join(dev_tree, "refs")):
        git_dir = dev_tree
    else:
        return None
    if not os.path.isdir(git_dir):
        return None
    git_dir = os.path.normpath(os.path.abspath(git_dir))
    common_dir = git_dir
    commondir = os.path.join(git_dir, "commondir")
    if os.path.isfile(commondir):
        try:
            with open(commondir, encoding="utf-8", errors="replace") as handle:
                common = handle.readline().rstrip("\n").removesuffix("\r")
        except OSError:
            common = ""
        if common:
            common = os.path.join(git_dir, common)
            if not os.path.isdir(common):
                return None
            common_dir = os.path.normpath(os.path.abspath(common))
    return git_dir, common_dir


def _candidates(kanban_root: str, kinds: frozenset, config_dir: str) -> Iterable[str]:
    """Every candidate path of *kinds*, in pane_inputs.sh's set order (existence not yet tested)."""
    from pgai_agent_kanban.lib.defer_posture import CAMPAIGN_FILE_NAME
    from pgai_agent_kanban.lib.dev_tree import resolve_dev_tree
    from pgai_agent_kanban.ops.projects import registered_project_names

    k = kanban_root
    yield k
    for name in ("HALT", "HALT_OVERWATCH", "HALT-AFTER", CAMPAIGN_FILE_NAME, "kanban.cfg", "projects.cfg", "VERSION"):
        yield f"{k}/{name}"
    yield f"{k}/projects"
    yield f"{k}/provider-pause"
    yield from _entries(f"{k}/provider-pause")
    yield config_dir
    yield f"{config_dir}/default_palette.txt"

    git_dirs_seen: set = set()
    for project in registered_project_names(k):
        if not _PROJECT_NAME.fullmatch(project):
            continue
        root = f"{k}/projects/{project}"
        yield root
        for name in ("HALT", "HALT-AFTER", CAMPAIGN_FILE_NAME, "project.cfg", "PROJECT.cfg", "operator-inbox.md"):
            yield f"{root}/{name}"
        yield f"{root}/release-state.md"
        if "Work" in kinds:
            tasks = f"{root}/tasks"
            yield tasks
            task_folders = _entries(tasks, folders_only=True)
            yield from task_folders
            yield from (f"{folder}/status.md" for folder in task_folders)
            yield from (f"{folder}/README.md" for folder in task_folders)
            queues = f"{tasks}/queues"
            yield queues
            yield from _tree(queues)
            intake = ((f"{root}/requirements", False), (f"{root}/bugs", True), (f"{root}/priority", False))
            for folder, markdown_only in intake:
                yield folder
                entries = _entries(folder)
                yield from (entry for entry in entries if entry.endswith(".md")) if markdown_only else entries
        if "Tags" not in kinds:
            continue
        dev_tree = resolve_dev_tree(k, root)
        if not dev_tree or not os.path.isdir(dev_tree):
            continue
        yield dev_tree
        yield f"{dev_tree}/.git"
        dirs = _git_dirs(dev_tree)
        if dirs is None or dirs[0] in git_dirs_seen:
            continue
        git_dirs_seen.add(dirs[0])
        git_dir, common_dir = dirs
        yield git_dir
        yield f"{git_dir}/HEAD"
        yield common_dir
        yield f"{common_dir}/packed-refs"
        for refs in ("tags", "heads", "remotes"):
            yield from _tree(f"{common_dir}/refs/{refs}")
        for name in ("config", "shallow", "refs", "info"):
            yield f"{common_dir}/{name}"
        yield from _entries(f"{common_dir}/info")
        yield f"{common_dir}/objects"
        yield from _entries(f"{common_dir}/objects", folders_only=True)
        yield from _entries(f"{common_dir}/objects/pack")
        yield from _tree(f"{common_dir}/objects/info")
        yield f"{dev_tree}/.mailmap"


def input_members(
    kanban_root: str | os.PathLike,
    kinds: Iterable[str] = BOARD_KINDS,
    *,
    config_dir: str | os.PathLike | None = None,
) -> list[str]:
    """The members of *kinds* (Control always included) that exist now, in set order, each once.

    *config_dir* is the tree's config folder holding ``default_palette.txt``
    (default: the one beside this package).  Raises :class:`ValueError` for
    a kind this module does not list.
    """
    wanted = frozenset(kinds) | {"Control"}
    unsupported = sorted(wanted - SUPPORTED_KINDS)
    if unsupported:
        raise ValueError(f"input set kinds {unsupported} are listed only by scripts/dashboard/lib/pane_inputs.sh")
    root = str(pathlib.Path(kanban_root))
    config = str(config_dir) if config_dir is not None else str(_CONFIG_DIR)
    members: list[str] = []
    seen: set = set()
    for path in _candidates(root, wanted, config):
        if path not in seen and os.path.exists(path):
            seen.add(path)
            members.append(path)
    return members
