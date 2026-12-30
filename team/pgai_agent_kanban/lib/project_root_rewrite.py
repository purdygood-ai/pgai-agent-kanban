#!/usr/bin/env python3
"""
project_root_rewrite.py — point an imported project's work files at its own folder.

A project's work files record absolute paths into the project's own folder:
discovery writes each bundled item of a requirement as an absolute path,
``pm-agent.sh`` writes the absolute ``--team-root`` and
``--requirements-path`` into the PM ticket it queues, and ``project.cfg`` may
name a hook script or a checkout inside the folder. After
``import-project.sh`` places a project under another name or in another
kanban root, those paths still name the folder the project was exported
from, so a release in the copy would change the original's items.

``export-project.sh`` records that folder as ``project_root:`` in the
archive's ``MANIFEST``; ``import-project.sh`` calls this module once the
project is in its final folder, and every occurrence of the old folder is
replaced with the new one in exactly these files:

- ``project.cfg``
- ``requirements/*.md``
- ``tasks/*/README.md`` and ``tasks/*/status.md``
- every ``tasks/*/artifacts/*plan*.json`` -- the files the wake may hand the
  materializer -- except a plan whose own receipt,
  ``.materialized.<hash of its text>``, sits beside it. The materializer
  recognises a finished plan by that hash, so a changed text would be
  materialized again; a receipt of any other text does not hold the plan
  back. When a rewritten plan has an unfinished run's record,
  ``.materializing.<hash of its text>``, the record is renamed to the hash of
  the new text, so the next run resumes where the old one stopped.

In such a plan the top-level ``project_name`` is changed as well when it is
the old folder's own name (its last part): it becomes the new folder's name,
because the materializer creates the plan's tasks in the project that field
names. Any other name is kept, and every other value of the plan stays; a
plan that is not valid JSON has only its paths replaced.

Outside the plans the old folder is also found in the backslash-quoted form
``printf %q`` writes into a ticket's command (``/x/old\\ kanban/...``). A path
found in that form is written in that form, so the command still runs; a
path found in the plain form is written in the plain form.

The old folder matches only where the path ends or continues with ``/``: a
following letter, digit, ``_``, ``-``, or a ``.`` that continues into one,
means a different name, so ``projects/alpha`` never matches inside
``projects/alpha-two`` or ``projects/alpha.bak-1``; a preceding name
character likewise means a longer path that merely ends the same way.
A file is read and written back as bytes in all but the path: a byte that is
not UTF-8 is kept as it is, and line endings are never translated.
Nothing is rewritten when the two folders are the same, and nothing else in
the project -- nor ``archive/<name>/ARCHIVE-LEDGER.tsv``, whose rows are
relative to the kanban root -- is touched. A changed file is replaced
atomically and keeps its permission bits; an unchanged file is not written.

Public API:
    rewrite_project_root(project_dir, old_root, new_root) -> list[pathlib.Path]
    candidate_files(project_dir)                          -> list[pathlib.Path]

CLI (``import-project.sh`` runs it through ``pp_run_ops``):
    python3 -m pgai_agent_kanban.lib.project_root_rewrite \\
        --project-dir DIR --old-root OLD --new-root NEW
        Rewrite DIR's work files and print one line naming how many files
        changed. Exit 0 on success, 1 when a file could not be read or
        written (named on stderr), 2 on a usage error.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import sys

# Run by file path (``python3 .../project_root_rewrite.py``), this module has
# no parent package and the interpreter puts only its own directory on
# sys.path, so the package import below would not resolve. Put this file's
# own package root -- the directory holding the pgai_agent_kanban/ this file
# sits in -- at the front of sys.path so the import resolves from the same
# tree, never another. Imported as a package member, sys.path is untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402

__all__ = ["candidate_files", "rewrite_project_root"]

#: Scratch-file prefix for the atomic replace, naming this writer.
_SCRATCH_PREFIX = ".project_root_rewrite_tmp_"

#: A character that continues a path component's name.
_NAME_CHAR = r"[A-Za-z0-9_-]"

#: Decodes any byte sequence and encodes it back unchanged: a byte that is not
#: UTF-8 becomes a lone surrogate on reading and the same byte on writing.
_BYTE_FAITHFUL = "surrogateescape"

#: A ``"project_name": "<value>"`` member anywhere in a plan's JSON text.
_PROJECT_NAME_MEMBER = re.compile(r'"project_name"\s*:\s*("(?:[^"\\]|\\.)*")')

#: A plan file in a task's ``artifacts/``, as the wake's ``find -name`` matches it.
_PLAN_NAME = "*plan*.json"

#: An ASCII character ``printf %q`` leaves unquoted in a path.
_SHELL_PLAIN = re.compile(r"[A-Za-z0-9_./:@%+=-]")


def _normalised(root: str) -> str:
    """*root* without trailing slashes (``/`` itself stays ``/``)."""
    stripped = root.rstrip("/")
    return stripped or root


def _root_pattern(old_root: str) -> re.Pattern[str]:
    """Match *old_root* only as a whole path, or as the leading part of a longer one.

    Each character may carry a backslash before it, so the form ``printf %q``
    writes (``/x/old\\ kanban``) matches as well as the plain one.
    """
    spelled = "".join(rf"\\?{re.escape(char)}" for char in old_root)
    return re.compile(rf"(?<![A-Za-z0-9._-]){spelled}(?!{_NAME_CHAR}|\.{_NAME_CHAR})")


def _backslash_quoted(path: str) -> str:
    """*path* as one shell word, special characters backslash-quoted the way ``printf %q`` does."""
    return "".join(
        char if ord(char) > 127 or _SHELL_PLAIN.fullmatch(char) else ("'\n'" if char == "\n" else f"\\{char}")
        for char in path
    )


def _is_plan(path: pathlib.Path) -> bool:
    """True for a file the wake may hand the materializer: a ``*plan*.json`` in ``artifacts/``."""
    return path.parent.name == "artifacts" and fnmatch.fnmatchcase(path.name, _PLAN_NAME)


def _plan_record(plan: pathlib.Path, text: str, kind: str) -> pathlib.Path:
    """The path of the ``.<kind>.<hash>`` record beside *plan* for a plan whose text is *text*.

    *kind* is ``materialized`` (the receipt of a finished run) or
    ``materializing`` (the record of an unfinished one). The hash is taken
    as ``compute_plan_hash`` in ``pm-agent/pm_materialize.py`` takes it --
    a script this package cannot import: SHA-256 over the text as Python
    reads it, CRLF and a lone CR read as LF, encoded as UTF-8. A byte that is
    not UTF-8 is hashed as itself, so such a plan never stops the import.
    """
    as_read = text.replace("\r\n", "\n").replace("\r", "\n")
    digest = hashlib.sha256(as_read.encode("utf-8", errors=_BYTE_FAITHFUL)).hexdigest()
    return plan.parent / f".{kind}.{digest}"


def _read_text(path: pathlib.Path) -> str:
    """*path*'s text, every byte that is not UTF-8 kept as a lone surrogate."""
    return path.read_bytes().decode("utf-8", errors=_BYTE_FAITHFUL)


def _renamed_plan(text: str, old_name: str, new_name: str) -> str:
    """*text* with a top-level ``project_name`` equal to *old_name* set to *new_name*.

    Only that one value changes: the member is edited in place, so the rest
    of the text keeps its layout. Text that is not a JSON object, or whose
    ``project_name`` is any other value, is returned unchanged.
    """
    if not old_name or not new_name or old_name == new_name:
        return text
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if not isinstance(data, dict) or data.get("project_name") != old_name:
        return text
    expected = {**data, "project_name": new_name}
    for match in _PROJECT_NAME_MEMBER.finditer(text):
        candidate = text[: match.start(1)] + json.dumps(new_name) + text[match.end(1) :]
        try:
            if json.loads(candidate) == expected:
                return candidate
        except ValueError:
            continue
    # No member could be edited in place (an unusual spelling such as an
    # escaped key): write the plan out again with the one value changed.
    return json.dumps(expected, indent=2) + "\n"


def candidate_files(project_dir: str | pathlib.Path) -> list[pathlib.Path]:
    """The work files of *project_dir* the rewrite may change, in a stable order."""
    base = pathlib.Path(project_dir)
    files = [base / "project.cfg"] if (base / "project.cfg").is_file() else []
    files += sorted(p for p in (base / "requirements").glob("*.md") if p.is_file())
    tasks = sorted(p for p in (base / "tasks").glob("*") if p.is_dir())
    for task in tasks:
        for name in ("README.md", "status.md"):
            if (task / name).is_file():
                files.append(task / name)
        artifacts = task / "artifacts"
        plans = sorted(p for p in artifacts.iterdir() if _is_plan(p) and p.is_file()) if artifacts.is_dir() else []
        files += [plan for plan in plans if not _plan_record(plan, _read_text(plan), "materialized").is_file()]
    return files


def rewrite_project_root(project_dir: str | pathlib.Path, old_root: str, new_root: str) -> list[pathlib.Path]:
    """Replace *old_root* with *new_root* in *project_dir*'s work files.

    Returns the files that changed. Equal roots (trailing slashes aside)
    change nothing. In a plan both roots are matched and written in their
    JSON string form, so the file stays valid JSON, a top-level
    ``project_name`` naming the old folder is set to the new folder's name,
    and an unfinished run's ``.materializing.<hash>`` record is renamed to
    the new text's hash. Elsewhere a match in the backslash-quoted shell form
    is written in that form, and a plain match plainly. Bytes that are not
    UTF-8 are kept as they are.

    Raises:
        ValueError: *old_root* or *new_root* is empty.
        OSError: a file could not be read or replaced; files already
            rewritten stay rewritten, and the rest are untouched.
    """
    old, new = _normalised(old_root), _normalised(new_root)
    if not old or not new:
        raise ValueError("both the old and the new project folder must be non-empty paths")
    if old == new:
        return []
    text_pattern = _root_pattern(old)
    quoted_new = _backslash_quoted(new)
    json_old, json_new = json.dumps(old)[1:-1], json.dumps(new)[1:-1]
    json_pattern = _root_pattern(json_old)
    old_name, new_name = pathlib.PurePosixPath(old).name, pathlib.PurePosixPath(new).name
    changed: list[pathlib.Path] = []
    for path in candidate_files(project_dir):
        text = _read_text(path)
        is_plan = _is_plan(path)
        if is_plan:
            updated = _renamed_plan(json_pattern.sub(lambda _m: json_new, text), old_name, new_name)
        else:
            updated = text_pattern.sub(lambda m: new if m.group(0) == old else quoted_new, text)
        if updated != text:
            atomic_write(path, updated, prefix=_SCRATCH_PREFIX, errors=_BYTE_FAITHFUL, preserve_mode=True)
            changed.append(path)
            unfinished = _plan_record(path, text, "materializing") if is_plan else None
            if unfinished is not None and unfinished.is_file():
                os.replace(unfinished, _plan_record(path, updated, "materializing"))
    return changed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="project_root_rewrite",
        description=(
            "Replace the folder an imported project was exported from with its own folder in "
            "project.cfg, requirements/*.md and its tasks' README.md, status.md and every "
            "artifacts/*plan*.json (a plan whose own .materialized.<hash> receipt sits beside it is "
            "left as it is), and in such a plan a project_name naming the old folder with the new "
            "folder's name."
        ),
    )
    parser.add_argument("--project-dir", required=True, help="the imported project's folder")
    parser.add_argument("--old-root", required=True, help="the folder recorded at export (MANIFEST project_root)")
    parser.add_argument("--new-root", required=True, help="the folder the paths should name now")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the rewrite from the command line; see the module docstring."""
    args = _parser().parse_args(argv)
    old, new = _normalised(args.old_root), _normalised(args.new_root)
    try:
        changed = rewrite_project_root(args.project_dir, old, new)
    except (OSError, ValueError) as exc:
        print(
            f"project_root_rewrite: could not rewrite the project path in {args.project_dir}: {exc}",
            file=sys.stderr,
        )
        return 1
    if old == new:
        print(f"Project path in work files unchanged: the archive was exported from {new}")
    else:
        noun = "file" if len(changed) == 1 else "files"
        print(f"Rewrote the project path in {len(changed)} {noun}: {old} -> {new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
