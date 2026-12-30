"""
project_dev_tree.py
===================
Give a project of the ``two_project_root`` fixture a dev tree of its own.

    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

The projects that fixture builds name ``/dev/null`` as their dev tree and no
branch prefix; every other setting of project.cfg stays as it was.
"""

from __future__ import annotations

import pathlib


def use_dev_tree(root: pathlib.Path, project: str, tree: pathlib.Path, branch_prefix: str) -> None:
    """Name *tree* and *branch_prefix* in *project*'s own project.cfg."""
    cfg = root / "projects" / project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    own = f"dev_tree_path = {tree}\nbranch_prefix = {branch_prefix}"
    cfg.write_text(text.replace("dev_tree_path = /dev/null", own), encoding="utf-8")
