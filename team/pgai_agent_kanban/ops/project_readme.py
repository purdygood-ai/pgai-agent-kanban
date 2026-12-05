"""
project_readme.py — check one project's README for the template's unfilled placeholders.

``create_project`` and ``add_project`` (``ops/projects.py``) seed
``projects/<name>/README.md`` from the installed template
(``project_readme_template``) and leave the operator to fill it in. Every
role reads that README on every task, so a placeholder left in it hands an
agent ``<...>`` where a command should be. :func:`check_project_readme`
reports such a README; :func:`apply_check` records the result in the
project's operator inbox and, once the README passes, turns the check off
for the project. It only reports: nothing waits on it and nothing refuses
work over it.

Placeholders
------------
Read from the installed template on every run, never hard-coded. A
placeholder is either:

- an inline code span whose whole text starts with ``<`` and ends with
  ``>`` (the template's `` `<path>` ``), or
- a ``<...>`` token outside any code span (the heading's ``<project-name>``).

A ``<...>`` inside a longer code span (the template's
`` `projects/<project-name>/README.md` ``) is not one, and neither is any
``<...>`` the template does not hold, so an operator's own `` `<x>` `` span
passes. Text inside fenced code blocks is code, not a placeholder. Each line
of the README is read by the same rule and a line is reported when it
holds a placeholder text the template holds (runs of whitespace compared
as one space).

The result
----------
One line on stdout: ``ok``, ``no README.md``, or
``N placeholder(s) at line L1, L2, ...`` (N counts placeholders, the lines
are listed once each). Without ``--apply`` nothing else happens and nothing
is written.

With ``--apply``, through :mod:`pgai_agent_kanban.overwatch.inbox` only:

- **fail** -- opens one entry with the Source :data:`SOURCE`, written with
  ``once``: its question names the project and nothing that changes between
  runs, so a later failing run keeps the open entry instead of adding one.
  ``verify_project`` is left as it is.
- **pass** -- closes every open :data:`SOURCE` entry, answering an
  unanswered one ``verified at <UTC time>`` first, then sets
  ``[project] verify_project = false`` in the project's ``project.cfg``
  (``ini.set_line_value`` and an atomic replace that keeps the file's mode;
  every other byte is kept). A project whose only config file is a legacy
  ``PROJECT.cfg`` (bash ``key=value``, no sections) gets the bare line
  ``verify_project=false`` there instead, replacing its first
  ``verify_project=`` line or appended at the end: the file
  ``pp_verify_project`` reads the flag from is the file it is written to
  (``project_cfg.project_cfg_file``). A project with neither file gets no
  config file created (a project.cfg's presence changes what other readers
  do): the pass closes the entries, writes no flag and exits 0, and since
  ``pp_verify_project`` reads true with no file the check runs again on the
  next sweep. When the inbox step fails the flag is not written. Setting
  the flag back to ``true`` by hand re-arms the check.

The line then carries ``; inbox: opened INBOX-0001``,
``; inbox: INBOX-0001 still open`` or ``; inbox: closed INBOX-0001``, and
``; verify_project set false`` when the flag was written, or
``; verify_project not written: no project.cfg or PROJECT.cfg`` on a pass
for a project with neither file.

CLI (``python3 -m pgai_agent_kanban.ops check_project_readme ...``; routed
here by ``ops/__main__.py``)::

    check_project_readme --kanban-root=ROOT --project=NAME [--scripts-dir=DIR] [--apply]

``--scripts-dir`` names the ``scripts/`` directory whose sibling
``templates/project/README-TEMPLATE.md`` is read (default: this package's
own tree, so a live install reads its own template). Exit 0 on pass or
fail; 1 when a file could not be read or written, with one stdout line
saying why and nothing half-written; 2 for a usage error.
"""

import argparse
import dataclasses
import datetime
import os
import pathlib
import re
import shlex
import sys

from pgai_agent_kanban.lib import ini
from pgai_agent_kanban.lib.atomic_write import atomic_write
from pgai_agent_kanban.lib.project_cfg import project_cfg_file
from pgai_agent_kanban.lib.text import one_line
from pgai_agent_kanban.lib.timeutil import format_iso
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.projects import _OWN_TREE, PathLike, project_readme_template
from pgai_agent_kanban.overwatch import inbox

__all__ = [
    "CLI_VERBS",
    "SOURCE",
    "VERIFIED",
    "ApplyOutcome",
    "ReadmeCheck",
    "ReadmeCheckError",
    "apply_check",
    "check_project_readme",
    "find_placeholders",
    "template_placeholders",
]

#: The ops CLI verbs this module serves (``ops/__main__.py`` routes them here).
CLI_VERBS: tuple[str, ...] = ("check_project_readme",)

#: The Source of every inbox entry this module writes, and the one it closes.
SOURCE = "project-readme"
#: The answer recorded on an unanswered entry when the README passes; ``{at}`` is the UTC time.
VERIFIED = "verified at {at}"

_README = "README.md"
_PROJECT_CFG = "project.cfg"
_LEGACY_CFG = "PROJECT.cfg"
_FLAG_SECTION = "project"
_FLAG_KEY = "verify_project"
_GUIDE = '"The project README"'

_EXIT_FAILED = 1
_EXIT_USAGE = 2

# A run of backticks: the opener and closer of an inline code span.
_BACKTICKS_RE = re.compile(r"`+")
# A ``<...>`` token outside code: no nested angle brackets, not starting with
# blank space, and not an HTML comment or declaration (``<!-- -->``).
_ANGLE_TOKEN_RE = re.compile(r"<(?![\s!])[^<>\n]*[^<>\s]>")
# A fenced code block's opening or closing line (up to three spaces of indent).
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# The flag's line in a legacy sectionless PROJECT.cfg, as pp_verify_project's bare-key read matches it.
_LEGACY_FLAG_RE = re.compile(r"^\s*" + re.escape(_FLAG_KEY) + r"\s*=")


class ReadmeCheckError(Exception):
    """A file the check needs could not be read or written; the message says which and why."""


@dataclasses.dataclass(frozen=True)
class ReadmeCheck:
    """What :func:`check_project_readme` found.

    Attributes:
        project:      The project checked.
        readme:       The README path read (it may not exist).
        missing:      True when there is no README.
        placeholders: ``(line number, placeholder text)`` for every placeholder found, in file order.
        lines:        The text of each reported line, by line number.
    """

    project: str
    readme: pathlib.Path
    missing: bool = False
    placeholders: tuple[tuple[int, str], ...] = ()
    lines: dict[int, str] = dataclasses.field(default_factory=dict)

    @property
    def passed(self) -> bool:
        """True when the README exists and holds no placeholder."""
        return not self.missing and not self.placeholders

    @property
    def line_numbers(self) -> list[int]:
        """The reported line numbers, ascending, each once."""
        return sorted({number for number, _text in self.placeholders})

    def line(self) -> str:
        """``ok``, ``no README.md``, or ``N placeholder(s) at line L1, L2, ...``."""
        if self.missing:
            return f"no {_README}"
        if not self.placeholders:
            return "ok"
        listed = ", ".join(str(number) for number in self.line_numbers)
        return f"{len(self.placeholders)} placeholder(s) at line {listed}"


@dataclasses.dataclass(frozen=True)
class ApplyOutcome:
    """What :func:`apply_check` did: the entry opened or kept, the entries closed, whether the flag was written."""

    opened: str | None = None
    kept: str | None = None
    closed: tuple[str, ...] = ()
    flag_written: bool = False
    no_flag_file: bool = False

    def clauses(self) -> str:
        """The ``; inbox: ...`` and ``; verify_project ...`` clauses for the result line, or ``""``."""
        parts = []
        if self.opened:
            parts.append(f"inbox: opened {self.opened}")
        elif self.kept:
            parts.append(f"inbox: {self.kept} still open")
        elif self.closed:
            parts.append(f"inbox: closed {', '.join(self.closed)}")
        if self.flag_written:
            parts.append(f"{_FLAG_KEY} set false")
        elif self.no_flag_file:
            parts.append(f"{_FLAG_KEY} not written: no {_PROJECT_CFG} or {_LEGACY_CFG}")
        return "".join(f"; {part}" for part in parts)


# ---------------------------------------------------------------------------
# Placeholders
# ---------------------------------------------------------------------------


def _same_text(text: str) -> str:
    return " ".join(text.split())


def _split_code_spans(line: str) -> tuple[list[str], str]:
    """``(code span texts, the line with every code span blanked)`` for one line.

    A span opens at a run of backticks and closes at the next run of the same
    length; a run with no closer is literal text. One space at each end of a
    span's text is dropped when both are there (the CommonMark rule).
    """
    spans: list[str] = []
    outside: list[str] = []
    position = 0
    while (opener := _BACKTICKS_RE.search(line, position)) is not None:
        closer = next(
            (run for run in _BACKTICKS_RE.finditer(line, opener.end()) if len(run.group()) == len(opener.group())),
            None,
        )
        if closer is None:
            break
        text = line[opener.end() : closer.start()]
        if len(text) >= 2 and text.startswith(" ") and text.endswith(" ") and text.strip():
            text = text[1:-1]
        spans.append(text)
        outside.append(line[position : opener.start()])
        outside.append(" ")
        position = closer.end()
    outside.append(line[position:])
    return spans, "".join(outside)


def _line_candidates(line: str) -> list[str]:
    """Every placeholder-shaped text on *line*: whole ``<...>`` code spans, then ``<...>`` tokens outside code."""
    spans, outside = _split_code_spans(line)
    found = [_same_text(span) for span in spans if span.strip().startswith("<") and span.strip().endswith(">")]
    found += [_same_text(token) for token in _ANGLE_TOKEN_RE.findall(outside)]
    return found


def _prose_lines(text: str) -> list[tuple[int, str]]:
    """``(line number, line)`` for every line outside a fenced code block, numbered from 1."""
    result: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.removesuffix("\r")
        match = _FENCE_RE.match(line)
        if fence is None:
            if match:
                fence = match.group(1)
                continue
            result.append((number, line))
        elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
            fence = None
    return result


def template_placeholders(template_text: str) -> frozenset[str]:
    """The placeholder texts *template_text* holds (module docstring, "Placeholders")."""
    return frozenset(text for _number, line in _prose_lines(template_text) for text in _line_candidates(line))


def find_placeholders(readme_text: str, wanted: frozenset[str]) -> list[tuple[int, str]]:
    """``(line number, text)`` for every placeholder of *wanted* left in *readme_text*, in file order."""
    return [
        (number, text)
        for number, line in _prose_lines(readme_text)
        for text in _line_candidates(line)
        if text in wanted
    ]


def _read_text(path: pathlib.Path, what: str) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ReadmeCheckError(f"cannot read {what} {path}: {exc.strerror or exc}") from exc


def check_project_readme(kanban_root: PathLike, project: str, *, scripts_dir: PathLike | None = None) -> ReadmeCheck:
    """Read *project*'s README against the installed template's placeholders; write nothing.

    Args:
        kanban_root: The kanban root holding ``projects/<project>/``.
        project:     The project name.
        scripts_dir: The ``scripts/`` directory whose sibling ``templates/project/`` holds the
                     template (default: this package's own tree).

    Raises:
        ReadmeCheckError: the project directory is missing, or the template or an existing README
            could not be read.
    """
    project_dir = pathlib.Path(kanban_root) / "projects" / project
    if not project_dir.is_dir():
        raise ReadmeCheckError(f"project {project} has no directory at {project_dir}")
    scripts = scripts_dir if scripts_dir is not None else _OWN_TREE / "scripts"
    template = pathlib.Path(os.path.normpath(project_readme_template(scripts)))
    wanted = template_placeholders(_read_text(template, "the installed project README template"))
    readme = project_dir / _README
    if not os.path.lexists(readme):
        return ReadmeCheck(project, readme, missing=True)
    lines = _read_text(readme, "the project README").split("\n")
    found = tuple(find_placeholders("\n".join(lines), wanted))
    reported = {number: lines[number - 1].removesuffix("\r") for number, _text in found}
    return ReadmeCheck(project, readme, placeholders=found, lines=reported)


# ---------------------------------------------------------------------------
# --apply: the inbox entry and the flag
# ---------------------------------------------------------------------------


def _entry_fields(kanban: pathlib.Path, check: ReadmeCheck) -> dict[str, str]:
    """The ``source``, ``question``, ``meanwhile`` and ``how_to_answer`` of the entry for a failing *check*."""
    project = check.project
    if check.missing:
        found = f"there is no {_README} at {check.readme}"
    else:
        found = f"{check.line()}: " + "; ".join(
            f"line {number}: {one_line(check.lines[number])}" for number in check.line_numbers
        )
    cfg_file = _flag_file(kanban / "projects" / project)
    if cfg_file is None:
        afterwards = (
            f"closes this entry; the project has no {_PROJECT_CFG} or {_LEGACY_CFG}, so {_FLAG_KEY} is not "
            "written and the check runs again on every sweep."
        )
    else:
        cfg = shlex.quote(str(cfg_file))
        afterwards = f"closes this entry and sets {_FLAG_KEY} = false under [{_FLAG_SECTION}] in {cfg}."
    guide = shlex.quote(str(kanban / "docs" / "OPERATIONS.md"))
    return {
        "source": SOURCE,
        "question": (
            f"The project README of project {project} (projects/{project}/{_README}) is not filled in. "
            "Fill in what the template left for this project?"
        ),
        "meanwhile": f"Agents read the README as it is; nothing waits on this. The check found {found}.",
        "how_to_answer": (
            f"Edit {shlex.quote(str(check.readme))} and replace each placeholder with this project's value; "
            f"{guide}, {_GUIDE}, says what each field controls and what to write. No answer is needed: the "
            f"next OVERWATCH sweep that finds no placeholder {afterwards}"
        ),
    }


def _is_ours(entry: inbox.InboxEntry) -> bool:
    return _same_text(entry.source) == SOURCE


def _flag_file(project_root: pathlib.Path) -> pathlib.Path | None:
    """The file the flag is read from and written to: project.cfg, else a legacy PROJECT.cfg, else None.

    The same choice ``pp_verify_project`` makes (``project_cfg.project_cfg_file``). None means the
    project has no config file: the flag reads true and there is nowhere to write it.
    """
    return project_cfg_file(project_root)


def _flag_set(text: str, cfg_file: pathlib.Path) -> str:
    """*text* with the flag set false: ``[project] verify_project = false``, or a bare line in a legacy file.

    A legacy PROJECT.cfg is bash ``key=value`` with no sections, so its first ``verify_project=`` line is
    replaced by ``verify_project=false`` (the line ``pp_verify_project`` reads), or that line is appended;
    every other line is kept as it was.
    """
    if cfg_file.name != _LEGACY_CFG:
        return ini.set_line_value(text, _FLAG_SECTION, _FLAG_KEY, "false")
    flag_line = f"{_FLAG_KEY}=false"
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if _LEGACY_FLAG_RE.match(line):
            lines[index] = flag_line
            return "\n".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    return f"{text}{flag_line}\n"


def _flag_text(cfg_file: pathlib.Path) -> str:
    """The flag file's text, read before any inbox write so a missing or unreadable file changes nothing."""
    if not cfg_file.is_file():
        raise ReadmeCheckError(f"cannot read {cfg_file}: no such file; {_FLAG_KEY} was not set")
    try:
        return cfg_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReadmeCheckError(f"cannot read {cfg_file}: {exc}; {_FLAG_KEY} was not set") from exc


def apply_check(kanban_root: PathLike, check: ReadmeCheck, *, now: datetime.datetime | None = None) -> ApplyOutcome:
    """Record *check* in the project's inbox and, on a pass, set ``verify_project = false``.

    On a pass for a project with neither project.cfg nor PROJECT.cfg the entries are closed and no
    file is created or written (``ApplyOutcome.no_flag_file``).

    Raises:
        InboxError: the inbox could not be read or written; the flag was not written.
        ReadmeCheckError: the flag file (project.cfg, else a legacy PROJECT.cfg) could not be read or
            written; it is unchanged.
    """
    kanban = pathlib.Path(kanban_root)
    ctx = OpsContext(kanban_root=kanban)
    project = check.project
    if not check.passed:
        before = {entry.entry_id for entry in inbox.list_open(ctx, project)}
        entry = inbox.write_entry(ctx, project, once=True, now=now, **_entry_fields(kanban, check))
        return ApplyOutcome(kept=entry.entry_id) if entry.entry_id in before else ApplyOutcome(opened=entry.entry_id)

    cfg_file = _flag_file(ctx.project_root(project))
    text = None if cfg_file is None else _flag_text(cfg_file)
    answer = VERIFIED.format(at=format_iso(now or datetime.datetime.now(datetime.UTC)))
    closed: list[str] = []
    for entry in inbox.list_open(ctx, project):
        if not _is_ours(entry):
            continue
        if not entry.answer:
            inbox.answer_entry(ctx, project, entry.entry_id, answer, now=now)
        closed.append(inbox.close_entry(ctx, project, entry.entry_id, now=now).entry_id)

    if cfg_file is None or text is None:
        return ApplyOutcome(closed=tuple(closed), no_flag_file=True)
    after = _flag_set(text, cfg_file)
    if after == text:
        return ApplyOutcome(closed=tuple(closed))
    try:
        atomic_write(cfg_file, after, prefix=f".{cfg_file.name}.", preserve_mode=True)
    except OSError as exc:
        raise ReadmeCheckError(f"cannot write {cfg_file}: {exc.strerror or exc}; {_FLAG_KEY} was not set") from exc
    return ApplyOutcome(closed=tuple(closed), flag_written=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser(verb: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"python3 -m pgai_agent_kanban.ops {verb}",
        description=(
            "Check projects/NAME/README.md for the placeholders the installed README-TEMPLATE.md holds and "
            "print one line: ok, no README.md, or 'N placeholder(s) at line L1, L2, ...'. With --apply, a "
            f"failure opens one {SOURCE} operator inbox entry (kept, not repeated, on later failures) and a "
            f"pass closes it and sets [{_FLAG_SECTION}] {_FLAG_KEY} = false in the project's project.cfg "
            f"(or {_FLAG_KEY}=false in a legacy PROJECT.cfg when that is its only config file; a project "
            "with neither file gets no file created, so a pass there closes the entry, writes nothing and "
            "is checked again on the next sweep)."
        ),
        epilog=(
            "Exit 0 on pass or fail; 1 when a file could not be read or written (the line says why); "
            "2 for a usage error.\n"
            f'Example: python3 -m pgai_agent_kanban.ops {verb} --kanban-root="$HOME/pgai_agent_kanban" '
            "--project=pgai-agent-kanban"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--kanban-root", required=True, help="Kanban root holding projects/.")
    parser.add_argument("--project", required=True, help="The project whose README is checked.")
    parser.add_argument(
        "--scripts-dir",
        help="scripts/ directory whose sibling templates/project/ is read (default: this package's own tree).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            f"Record the result in the operator inbox and, on a pass, set {_FLAG_KEY} = false in the project's "
            "config file when it has one; with no config file a pass writes no flag (see the description)."
        ),
    )
    return parser


def _cli_main(argv: list[str] | None = None) -> int:
    """Run ``check_project_readme`` from the command line (see the module docstring)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in CLI_VERBS:
        print(f"project_readme: VERB must be one of: {', '.join(CLI_VERBS)}", file=sys.stderr)
        return _EXIT_USAGE
    parser = _parser(args[0])
    opts = parser.parse_args(args[1:])
    if not ini.is_project_name(opts.project):
        parser.error(f"--project {opts.project!r} is not a project name (lower-case letters, digits and '-')")
    try:
        check = check_project_readme(opts.kanban_root, opts.project, scripts_dir=opts.scripts_dir)
    except ReadmeCheckError as exc:
        print(f"not checked: {exc}")
        return _EXIT_FAILED
    if not opts.apply:
        print(check.line())
        return 0
    try:
        outcome = apply_check(opts.kanban_root, check)
    except inbox.InboxError as exc:
        print(f"{check.line()}; not applied: inbox: {exc.error}: {one_line(exc.message)}; {_FLAG_KEY} was not set")
        return _EXIT_FAILED
    except ReadmeCheckError as exc:
        print(f"{check.line()}; not applied: {one_line(exc)}")
        return _EXIT_FAILED
    print(f"{check.line()}{outcome.clauses()}")
    return 0
