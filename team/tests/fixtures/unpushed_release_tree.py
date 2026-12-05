"""
unpushed_release_tree.py
========================
A dev tree whose newest release tag never reached its remote.

The remote is a bare repository under the test's own ``tmp_path``, never a
network remote. It holds ``<prefix>main`` and the release tag
``<prefix>v1.2.0``; local ``<prefix>main`` is one commit further on and
carries ``<prefix>v1.3.0``, which was never pushed -- the state a refused
release push leaves, or a ``push_to_remote = false`` project beside a remote
the operator pushes by hand. ``<remote>/<prefix>main`` is the remote-tracking
ref the push left, so it exists and points at the v1.2.0 commit.

Usage:

    from tests.fixtures.unpushed_release_tree import build_unpushed_release_tree

    tree, origin = build_unpushed_release_tree(tmp_path)
    # every last-released lookup on *tree* should answer UNPUSHED_RELEASE

``cut_unpushed_release`` does the same to a tree the caller already built,
whose ``<prefix>main`` is checked out and whose *remote* is configured.
"""

from __future__ import annotations

import pathlib
import subprocess

#: The release the remote holds.
PUSHED_RELEASE = "v1.2.0"

#: The release only local ``<prefix>main`` carries.
UNPUSHED_RELEASE = "v1.3.0"

_IDENTITY = (
    "-c",
    "user.email=test@example.invalid",
    "-c",
    "user.name=Test",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "tag.gpgsign=false",
)


def git(repo: pathlib.Path, *args: str) -> str:
    """Run ``git -C <repo> <args>`` with a throwaway identity; its stripped stdout."""
    return subprocess.run(
        ["git", *_IDENTITY, "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def cut_unpushed_release(tree: pathlib.Path, prefix: str = "ai_", remote: str = "origin") -> None:
    """Release ``PUSHED_RELEASE`` to *remote*, then cut ``UNPUSHED_RELEASE`` on local main only.

    *tree* has ``<prefix>main`` checked out and *remote* configured.
    """
    main = f"{prefix}main"
    git(tree, "tag", "-a", f"{prefix}{PUSHED_RELEASE}", "-m", f"release {PUSHED_RELEASE}")
    git(tree, "push", "-q", remote, main, f"{prefix}{PUSHED_RELEASE}")
    git(tree, "commit", "-q", "--allow-empty", "-m", f"release {UNPUSHED_RELEASE}")
    git(tree, "tag", "-a", f"{prefix}{UNPUSHED_RELEASE}", "-m", f"release {UNPUSHED_RELEASE}")


def build_unpushed_release_tree(parent: pathlib.Path, prefix: str = "ai_") -> tuple[pathlib.Path, pathlib.Path]:
    """Build ``<parent>/dev-tree`` and its bare remote ``<parent>/origin.git``; returns both.

    The remote is named ``origin``; see the module docstring for the refs.
    """
    tree = parent / "dev-tree"
    origin = parent / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], capture_output=True, check=True)
    subprocess.run(["git", "init", "-q", "-b", f"{prefix}main", str(tree)], capture_output=True, check=True)
    git(tree, "commit", "-q", "--allow-empty", "-m", "initial")
    git(tree, "remote", "add", "origin", str(origin))
    cut_unpushed_release(tree, prefix)
    return tree, origin
