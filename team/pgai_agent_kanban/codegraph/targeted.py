"""
targeted.py — resolve ``{tests_for_changes}`` in a project's targeted test command for one checkout.

``project.cfg [testing] targeted_test_command`` may contain the placeholder
:data:`PLACEHOLDER`. At a CODER or WRITER dispatch the wake calls
:func:`resolve` with that template and the task's worktree, and gives the
agent the resolved command in its prompt; the task README keeps the template.

The resolution
--------------
The placeholder becomes the covering test files of the checkout's changes:
:func:`.impact.covering_test_files` of :func:`.impact.impact` asked with no
changed-file list, so the changed files are read from git against impact's
default base (the merge base of ``HEAD`` with the project's RC branch, else
its main branch) at impact's default depth. That is the list
``impact --tests-only`` prints, each path relative to the root and quoted
for a shell, joined with single spaces. Every occurrence is replaced.

When the list is empty the placeholder is removed, together with the blanks
just before it, and the command is otherwise as written. Four cases, each
named by :class:`Case` and in the one log line:

``resolved``           at least one test covers the changes.
``no_covering_tests``  files changed, and no test covers them (or none is indexed).
``no_changes``         nothing changed since the base.
``unavailable``        the graph cannot answer: unavailable, not built, a refusal
                       (no checkout root, not a git checkout, no base), or any failure.

Only ``{tests_for_changes}`` is touched; any other placeholder in the
template (``{files}``) is left for the agent to fill.

Never a gate
------------
Nothing here builds a graph (the dispatch build ran just before), and nothing
raises to the caller: every failure is the ``unavailable`` case with its
reason. Impact is asked in process, never through the agent-facing verb, so
the resolution is not counted under a task's ``codegraph_queries``.

Command line
------------
::

    python3 -m pgai_agent_kanban.codegraph.targeted --project NAME --template TEXT
        [--root PATH | --no-root] [--kanban-root PATH] [--json]

For a template holding the placeholder, stdout carries the one prompt line
(:attr:`Resolution.prompt_line`; ``--json``: :meth:`Resolution.to_dict`) and
stderr the one log line (:attr:`Resolution.log_line`). For a template without
it nothing is printed (``--json``: ``{}``). Exit status 0 whatever the case;
2 only for a command line argparse cannot read.

Public API
----------
``PLACEHOLDER``, ``Case``, ``Resolution``
``has_placeholder(template) -> bool``
``substitute(template, tests) -> str``   the template with the placeholder replaced, or removed for no tests.
``resolve(project, template, root=None, *, kanban_root=None) -> Resolution``
``main(argv=None) -> int``
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import os
import pathlib
import re
import shlex
import sys
from collections.abc import Sequence
from typing import Any

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.codegraph import builder, dispatch, impact, query  # noqa: E402

__all__ = ["PLACEHOLDER", "Case", "Resolution", "has_placeholder", "main", "resolve", "substitute"]

#: The placeholder a targeted test command template may hold.
PLACEHOLDER = "{tests_for_changes}"

_MODULE = "pgai_agent_kanban.codegraph.targeted"
_PROG = f"python3 -m {_MODULE}"
# The placeholder with the blanks before it: what an empty list removes.
_REMOVAL_RE = re.compile(r"[ \t]*" + re.escape(PLACEHOLDER))
_NAMED_LIMIT = 3


class Case(enum.StrEnum):
    """Which way the placeholder was resolved."""

    RESOLVED = "resolved"
    NO_COVERING_TESTS = "no_covering_tests"
    NO_CHANGES = "no_changes"
    UNAVAILABLE = "unavailable"


# How each removal case reads in the log and prompt lines.
_CASE_TEXT = {
    Case.NO_COVERING_TESTS: "no covering tests",
    Case.NO_CHANGES: "no changes",
    Case.UNAVAILABLE: "graph unavailable",
}


def has_placeholder(template: str) -> bool:
    """Whether *template* holds :data:`PLACEHOLDER`."""
    return PLACEHOLDER in (template or "")


def substitute(template: str, tests: Sequence[str]) -> str:
    """*template* with every :data:`PLACEHOLDER` replaced by *tests*, each quoted for a shell, joined by spaces.

    With no *tests* each placeholder is removed with the blanks just before
    it, and the ends are stripped; the rest of the command is unchanged.
    """
    if tests:
        return template.replace(PLACEHOLDER, " ".join(shlex.quote(path) for path in tests))
    return _REMOVAL_RE.sub("", template).strip()


@dataclasses.dataclass(frozen=True)
class Resolution:
    """One resolution of a targeted test command template for one checkout root.

    ``command`` is the resolved command; ``tests`` the covering test files put
    in place of the placeholder (empty for every case but ``resolved``);
    ``reason`` says why, on one line; ``root`` is the checkout root as given
    (``none`` for a dispatch with none).
    """

    project: str
    root: str
    template: str
    command: str
    case: Case
    tests: tuple[str, ...]
    reason: str

    @property
    def log_line(self) -> str:
        """``targeted tests: ...`` naming the case: the one line the wake logs per task."""
        if self.case is Case.RESOLVED:
            named = ", ".join(self.tests[:_NAMED_LIMIT])
            more = len(self.tests) - _NAMED_LIMIT
            named += f" and {more} more" if more > 0 else ""
            what = f"resolved {PLACEHOLDER} to {query._plural(len(self.tests), 'covering test file')}: {named}"
        else:
            what = f"removed {PLACEHOLDER}: {_CASE_TEXT[self.case]} ({self.reason})"
        return f"targeted tests: {what} root={self.root}"

    @property
    def prompt_line(self) -> str:
        """The one line a dispatch prompt carries: the resolved command and what became of the placeholder."""
        if self.case is Case.RESOLVED:
            how = f"{PLACEHOLDER} resolved to the {query._plural(len(self.tests), 'test file')} covering its changes"
        else:
            how = f"{PLACEHOLDER} removed ({_CASE_TEXT[self.case]})"
        return f"Targeted test command for this task, with {how}: {self.command}"

    def to_dict(self) -> dict[str, Any]:
        """The resolution as JSON-ready data, with ``log_line`` and ``prompt_line`` beside the fields."""
        data = dataclasses.asdict(self)
        data["case"] = self.case.value
        data["tests"] = list(self.tests)
        data["log_line"] = self.log_line
        data["prompt_line"] = self.prompt_line
        return data


def _ask(
    project: str, root: str | os.PathLike[str], kanban_root: str | os.PathLike[str] | None
) -> tuple[Case, tuple[str, ...], str]:
    """Ask impact for the checkout's changes; the case, the covering test files and the reason."""
    try:
        result = impact.impact(project, root=root, kanban_root=kanban_root)
    except builder.BuildRefused as refusal:
        return Case.UNAVAILABLE, (), dispatch._reason_text(refusal.message)
    if result["outcome"] in {query.Outcome.UNAVAILABLE.value, query.Outcome.NOT_BUILT.value}:
        return Case.UNAVAILABLE, (), dispatch._reason_text(result["reason"])
    reason = dispatch._reason_text(result["reason"])
    if not result["changed_files"]:
        return Case.NO_CHANGES, (), reason
    tests = tuple(impact.covering_test_files(result))
    return (Case.RESOLVED if tests else Case.NO_COVERING_TESTS), tests, reason


def resolve(
    project: str,
    template: str,
    root: str | os.PathLike[str] | None = None,
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> Resolution:
    """Resolve :data:`PLACEHOLDER` in *template* for checkout *root* of *project*; never raises.

    *root* ``None`` is a dispatch with no checkout root: the ``unavailable``
    case, with no question asked. *kanban_root* defaults as for every
    :mod:`.query` question. A *template* without the placeholder comes back
    unchanged as a ``resolved`` result with no tests; callers check
    :func:`has_placeholder` first.
    """
    root_text = os.fspath(root) if root is not None else "none"
    if not has_placeholder(template):
        return Resolution(project, root_text, template, template, Case.RESOLVED, (), "no placeholder")
    if root is None:
        case, tests, reason = Case.UNAVAILABLE, (), dispatch.NO_ROOT_REASON
    else:
        try:
            case, tests, reason = _ask(project, root, kanban_root)
        except Exception as exc:  # noqa: BLE001 -- never a gate: any failure removes the placeholder
            case, tests, reason = Case.UNAVAILABLE, (), dispatch._reason_text(f"the impact question failed: {exc}")
    return Resolution(project, root_text, template, substitute(template, tests), case, tests, reason)


# -- the command line ------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description=(
            f"Resolve {PLACEHOLDER} in a targeted test command template to the test files that cover a "
            "checkout's changes since impact's default base; with none, remove it."
        ),
        epilog=(
            "stdout: the prompt line (--json: every field). stderr: the one log line "
            f"'targeted tests: ...'. A template without {PLACEHOLDER} prints nothing. Exit status 0.\n"
            f"{PLACEHOLDER} resolves to the test files covering the checkout's changes. The graph counts\n"
            "every indexed file under a tests/ directory as a test file, not only test modules, so that\n"
            "list can hold integration tests, fixtures (shell scripts among them) and conftest.py beside\n"
            "unit tests. The list is not filtered, so the template suits only a runner that accepts every\n"
            "such path; a runner that takes only its own test roots refuses the whole run on the first\n"
            "other path and needs the list filtered to its own paths first.\n"
            "Example, for a project whose tests/ directories hold only files pytest collects:\n"
            f"  {_PROG} --project pgai-agent-kanban --root /srv/checkout "
            f"--template 'pytest {PLACEHOLDER} {{files}}'"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--project", required=True, metavar="NAME", help="the kanban project of the checkout")
    parser.add_argument("--template", required=True, metavar="TEXT", help="the targeted test command template")
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument("--root", metavar="PATH", help="the checkout root whose changes are read")
    roots.add_argument(
        "--no-root", action="store_true", help="the dispatch has no checkout root: remove the placeholder"
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="the kanban root (default: KANBAN_ROOT, else PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    parser.add_argument("--json", action="store_true", help="print every field as JSON instead of the prompt line")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: the prompt line on stdout and the log line on stderr; exit 0."""
    args = _parser().parse_args(argv)
    if not has_placeholder(args.template):
        if args.json:
            print("{}")
        return 0
    root = None if args.no_root or not args.root else args.root
    result = resolve(args.project, args.template, root, kanban_root=args.kanban_root or None)
    print(json.dumps(result.to_dict(), indent=2) if args.json else result.prompt_line)
    print(result.log_line, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
