"""
push_decision.py — decide whether an out-of-band push site may publish a
project's refs to its remote.

Out-of-band push sites (the CM push watchdog, OVERWATCH's
check-orphan-rc-branches and check-push-lag checks) push to a project's
remote outside a release. They act only on a real, registered project's own
configuration, so a sandbox root, a half-built config, or an inherited
``PGAI_DEV_TREE_PATH`` can never steer them at a real checkout. Every such
site asks this module whether the project resolves. The CM push watchdog and
check-orphan-rc-branches act on the answer as given; check-push-lag is
stricter and pushes only on an explicit ``push_to_remote = true``, treating
an absent value like ``false``.

The rule
--------
A project resolves only when all three hold:

1. it is registered in ``<kanban_root>/projects.cfg`` (a ``[project:<name>]``
   section, read through :func:`pgai_agent_kanban.lib.ini.projects_registry`);
2. its own config file exists — ``projects/<name>/project.cfg``, or a legacy
   ``PROJECT.cfg`` (:func:`pgai_agent_kanban.lib.project_cfg.project_cfg_file`);
3. that file names a ``dev_tree_path`` under ``[project]``. The dev tree is
   that value and nothing else; ``PGAI_DEV_TREE_PATH`` is never consulted.

A resolved project then reads ``[project] push_to_remote``, one surrounding
double quote stripped from each side: absent, blank or ``true`` is ``push``,
and ``false`` is ``no-push``. Any other value (``True``, ``on``, ``yes``, a
typo) is refused: the answer is ``no-push`` with ``error``, ``message`` and
``remedy`` set, and the three-line error contract
(``push_decision.push_to_remote.not_a_boolean``, naming the key, the value
and the file, with a remedy that sets the key to ``false`` -- the answer
the refusal acted on -- and a message naming ``true`` as the value that
pushes) is printed on stderr, so a mistyped value never pushes a project. The resolver's answer
for a missing key is ``push``, which the CM push watchdog and
check-orphan-rc-branches act on; check-push-lag does not (see above).

The answer
----------
:func:`resolve_push_decision` returns a :class:`PushDecision` whose
``decision`` is exactly one of:

``push``        resolved; the site may push from ``dev_tree``.
``no-push``     resolved; ``push_to_remote = false`` — local-ahead state is
                by design and the site pushes nothing. Also the answer for a
                refused ``push_to_remote`` value, with ``error`` set.
``unresolved``  a condition above failed. The site pushes nothing, contacts
                no remote, and logs ``status_line`` — one line with the
                status ``skipped-unresolved-project`` naming the missing
                piece (``missing`` is its stable token: ``registration``,
                ``project-cfg`` or ``dev-tree-path``).

The dev tree's existence on disk is not part of the decision; each site
keeps its own handling of a configured path that is absent.

:func:`push_to_remote_decision` applies the ``push_to_remote`` part of the
rule alone to one config file, for readers that describe what a release
will do rather than push (create-project's and import-project's next
steps, the ``## Git Repo`` line of a task README): ``push`` or
``no-push``, a refused value ``no-push`` with ``error`` set, and the
refusal printed on stderr only when asked. :func:`resolve_push_decision`
takes its answer from it, so the two never differ.

CLI
---
Bash callers use the wrapper ``team/scripts/lib/push_decision.sh``
(``pp_push_decision``), which runs::

    python3 -m pgai_agent_kanban.lib.push_decision --kanban-root ROOT --project NAME

The CLI prints one ``key=value`` line per field (``decision``, ``project``,
``cfg_file``, ``dev_tree``, ``missing``, ``status_line``, ``error``,
``message``, ``remedy``) and exits 0 whenever it reached a decision,
``unresolved`` and a refused value included; 2 on a usage error.
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import sys
from collections.abc import Sequence

# Run by file path (``python3 .../push_decision.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import ini, project_cfg  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, shell_quote  # noqa: E402
from pgai_agent_kanban.lib.text import breaks_to_spaces  # noqa: E402

__all__ = [
    "PUSH",
    "NO_PUSH",
    "UNRESOLVED",
    "NOT_A_BOOLEAN",
    "SKIP_STATUS",
    "PushDecision",
    "push_to_remote_decision",
    "resolve_push_decision",
    "main",
]

PathLike = str | pathlib.Path

#: The site may push.
PUSH = "push"
#: push_to_remote = false: the site pushes nothing, by design.
NO_PUSH = "no-push"
#: The project did not resolve: the site pushes nothing and contacts no remote.
UNRESOLVED = "unresolved"

#: The status every site logs for an unresolved project.
SKIP_STATUS = "skipped-unresolved-project"

#: The error key of a push_to_remote value that is neither true nor false.
NOT_A_BOOLEAN = "push_decision.push_to_remote.not_a_boolean"

#: Missing-piece tokens carried in ``PushDecision.missing``.
MISSING_REGISTRATION = "registration"
MISSING_PROJECT_CFG = "project-cfg"
MISSING_DEV_TREE_PATH = "dev-tree-path"


@dataclasses.dataclass(frozen=True)
class PushDecision:
    """One push-site decision for one project.

    Attributes:
        decision:    ``push``, ``no-push`` or ``unresolved``.
        project:     The project name asked about.
        cfg_file:    The project's own config file read; ``""`` when none
                     was found (or resolution stopped before looking).
        dev_tree:    ``dev_tree_path`` from that file; ``""`` unless resolved.
        missing:     ``""`` when resolved, else the stable token naming the
                     first failed condition.
        status_line: ``""`` when resolved, else the one log line a site
                     prints: ``skipped-unresolved-project: ...``.
        error:       ``""`` unless ``push_to_remote`` was refused, then
                     :data:`NOT_A_BOOLEAN` (the decision is ``no-push``).
        message:     The refusal's plain-language message, else ``""``.
        remedy:      The refusal's runnable remedy, else ``""``.
        value:       The ``push_to_remote`` value read, one surrounding
                     double quote stripped; ``""`` when absent or blank,
                     or when resolution stopped before reading it. Not
                     one of the CLI's lines.
    """

    decision: str
    project: str
    cfg_file: str = ""
    dev_tree: str = ""
    missing: str = ""
    status_line: str = ""
    error: str = ""
    message: str = ""
    remedy: str = ""
    value: str = ""

    @property
    def may_push(self) -> bool:
        """True only for ``push``."""
        return self.decision == PUSH

    def as_lines(self) -> list[str]:
        """The CLI's ``key=value`` lines, one per field, newlines flattened."""
        fields = (
            ("decision", self.decision),
            ("project", self.project),
            ("cfg_file", self.cfg_file),
            ("dev_tree", self.dev_tree),
            ("missing", self.missing),
            ("status_line", self.status_line),
            ("error", self.error),
            ("message", self.message),
            ("remedy", self.remedy),
        )
        return [f"{key}={breaks_to_spaces(value)}" for key, value in fields]


def _unresolved(project: str, missing: str, detail: str, cfg_file: str = "") -> PushDecision:
    line = f"{SKIP_STATUS}: project '{project}': missing {missing}: {detail}; " "nothing pushed and no remote contacted"
    return PushDecision(
        decision=UNRESOLVED,
        project=project,
        cfg_file=cfg_file,
        missing=missing,
        status_line=line,
    )


def _registration_gap(root: pathlib.Path, project: str) -> str | None:
    """Why *project* is not registered under *root*, or None when it is."""
    registry = root / "projects.cfg"
    if not registry.is_file():
        return f"{registry} does not exist, so no project is registered"
    try:
        names = {entry.name for entry in ini.projects_registry(root)}
    except ini.IniError as exc:
        first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return f"{registry} cannot be read as INI ({first_line})"
    if project not in names:
        return f"project is not registered in {registry} (no [project:{project}] section)"
    return None


def resolve_push_decision(kanban_root: PathLike, project: str) -> PushDecision:
    """Decide whether a push site may push *project*'s refs.

    Args:
        kanban_root: The kanban root holding ``projects.cfg`` and
                     ``projects/<name>/``.
        project:     The project name, exactly as registered.

    Returns:
        A :class:`PushDecision`. Never raises for a missing or unreadable
        project file: every such case is an ``unresolved`` decision naming it.
        A ``push_to_remote`` other than ``true`` or ``false`` is ``no-push``
        with the refusal in ``error``, ``message`` and ``remedy``, which is
        also printed on stderr.

    Raises:
        ini.ProjectNameRuleError: This tree's own project-name rule cannot be
            loaded (an unusable build; the registry readers raise it too).
    """
    name = project or ""
    # The project-name rule (ini.project_name_rule): the registry readers
    # list no other name, so anything else -- a path separator, "..",
    # whitespace, '_' or a capital -- can never name a registered project.
    if not ini.is_project_name(name):
        return _unresolved(
            name,
            MISSING_REGISTRATION,
            f"{name!r} is not a project name (the project-name rule is {ini.project_name_rule().pattern})",
        )

    root = pathlib.Path(kanban_root)
    gap = _registration_gap(root, name)
    if gap is not None:
        return _unresolved(name, MISSING_REGISTRATION, gap)

    project_root = root / "projects" / name
    cfg_path = project_cfg.project_cfg_file(project_root)
    if cfg_path is None:
        return _unresolved(
            name,
            MISSING_PROJECT_CFG,
            f"{project_root / 'project.cfg'} does not exist",
        )

    dev_tree = project_cfg.read_cfg_key(cfg_path, "project", "dev_tree_path").strip()
    if not dev_tree:
        return _unresolved(
            name,
            MISSING_DEV_TREE_PATH,
            f"{cfg_path} names no dev_tree_path (an inherited PGAI_DEV_TREE_PATH is never used for a push)",
            cfg_file=str(cfg_path),
        )

    return dataclasses.replace(push_to_remote_decision(cfg_path, name), dev_tree=dev_tree)


def push_to_remote_decision(cfg_file: PathLike, project: str = "", *, report: bool = True) -> PushDecision:
    """The push decision's answer for the ``push_to_remote`` in *cfg_file* alone.

    Applies only the value part of the rule (the module docstring): one
    surrounding double quote stripped, absent, blank or ``true`` is ``push``
    and ``false`` is ``no-push``; any other value is ``no-push`` with
    ``error``, ``message`` and ``remedy`` set. Registration and
    ``dev_tree_path`` are not checked, so ``dev_tree`` is ``""``; a reader
    that only describes what a release will do can ask about a project that
    is not registered or has no dev tree yet.

    Args:
        cfg_file: The project's config file; an absent file reads as an
                  absent key.
        project:  The project name the answer carries; may be blank.
        report:   Print a refusal's three-line error contract on stderr.

    Returns:
        A :class:`PushDecision` whose ``decision`` is ``push`` or
        ``no-push`` and whose ``value`` is the value read.
    """
    cfg_path = pathlib.Path(cfg_file)
    raw = project_cfg.strip_one_quote_each_side(project_cfg.read_cfg_key(cfg_path, "project", "push_to_remote"), '"')
    if raw in ("", "true", "false"):
        return PushDecision(
            decision=NO_PUSH if raw == "false" else PUSH,
            project=project,
            cfg_file=str(cfg_path),
            value=raw,
        )
    # CONVERT (docs/blocking-site-census.md): a value that is neither true
    # nor false is not read as consent to publish. The site pushes nothing
    # and goes on with its local work; the refusal names the value so the
    # operator can set the key to the spelling it means.
    message = (
        f"push_decision: [project] push_to_remote in {cfg_path} is '{raw}', which is not an accepted value; "
        "it must be true or false ('True', 'on' and 'yes' are not accepted spellings), so nothing is pushed "
        "for this project. To push, write push_to_remote = true instead."
    )
    # The remedy writes the answer the refusal acted on, so running it changes nothing but the spelling.
    remedy = f"sed -i 's/^[[:space:]]*push_to_remote[[:space:]]*=.*/push_to_remote = false/' {shell_quote(cfg_path)}"
    if report:
        # CENSUS-ANCHOR: push-decision-not-a-boolean-01
        emit_error_contract(NOT_A_BOOLEAN, message, remedy)
    return PushDecision(
        decision=NO_PUSH,
        project=project,
        cfg_file=str(cfg_path),
        error=NOT_A_BOOLEAN,
        message=message,
        remedy=remedy,
        value=raw,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.push_decision",
        description=(
            "Decide whether an out-of-band push site may push a project's refs: "
            "prints decision=push|no-push|unresolved and the fields behind it, "
            "one key=value line each. A project resolves only when it is "
            "registered in projects.cfg, its own project.cfg exists, and that "
            "file names a dev_tree_path; push_to_remote = false then gives "
            "no-push, true or no value push, and any other value is refused "
            "on stderr and gives no-push. Exits 0 whenever a decision was "
            "reached, unresolved included."
        ),
    )
    parser.add_argument(
        "--kanban-root",
        required=True,
        help="Kanban root holding projects.cfg and projects/<name>/.",
    )
    parser.add_argument(
        "--project",
        required=True,
        help="Project name, exactly as registered in projects.cfg.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: print the decision's key=value lines; exit 0."""
    args = _parser().parse_args(argv)
    decision = resolve_push_decision(args.kanban_root, args.project)
    sys.stdout.write("\n".join(decision.as_lines()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
