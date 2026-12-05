"""
ship_posture_seed.py — keep every project's ship posture when the posture rule changes.

The previous rule read two ``[release]`` keys. ``ship_posture`` (project.cfg
over kanban.cfg) defaulted to ``always`` when absent, and on a lane whose
project.cfg did not set ``[project] push_to_remote = false``, ``always``
took effect only when ``ship_posture_confirm_remote`` was exactly ``true``
through the same chain; anything short of that was ``matrix``. The current
rule reads ``ship_posture`` alone: ``matrix`` and ``always`` take effect as
written, and an absent or unrecognized value is ``matrix``.

This module reads the cfg files itself, computes each project's posture
under the previous rule, and writes the fewest explicit ``ship_posture``
lines that make the current rule give the same answer:

* kanban.cfg, when it exists and its ``[release] ship_posture`` is absent
  or blank, gets ``ship_posture = always`` -- what the absent key meant
  under the previous rule. kanban.cfg is never created and a value already
  set is never changed.
* A project's own config file gets ``ship_posture = <previous posture>``
  only when the current rule, after the kanban.cfg line above, would give
  that project a different posture: typically ``matrix`` for a
  remote-pushing lane that ran ``matrix`` because ``always`` was not
  confirmed. A line already in its ``[release]`` section is rewritten in
  place; otherwise one is added (a ``[release]`` section is appended when
  there is none, and a project directory without a config file gets a new
  ``project.cfg``). A project whose posture does not change is not written.
* ``ship_posture_confirm_remote`` lines are never removed or edited.
* Project files are written before kanban.cfg, so a write that fails part
  way never leaves a project running a posture it did not run before.
* With ``--only NAME`` only that project is checked and only its file can
  be written; kanban.cfg is left for a run over every project, because its
  line moves every project that inherits it.

A run that completes records what it settled in ``ship_posture_seed.applied``
at the kanban root: ``kanban.cfg`` after a run over every project, and
``project NAME`` for each project it checked. A later run reads every
recorded item as the operator last set it, under the current rule, and
never by the previous rule: a second run writes nothing, including after
the operator edited ``ship_posture`` between the runs, and ``--dry-run``
reports nothing to write. The one exception keeps a posture rather than
changing one: when that run writes kanban.cfg's line for the first time, a
recorded project that inherits it gets its current posture written
explicitly. A project the record does not name -- one registered since, or
a line deleted from the record -- is checked as on a first run. The record
is written after every cfg file, only when it gains a line, and existing
lines keep their bytes.

Every written file is named on one output line with the value written and
the edit that reverts it. Edits use
:func:`pgai_agent_kanban.lib.ini.set_line_value` (every other line keeps its
bytes) and land with :func:`pgai_agent_kanban.lib.atomic_write.atomic_write`,
keeping the file's permission bits. Values are read by the bash
``read_ini`` rules (:mod:`pgai_agent_kanban.lib.project_cfg`), the same
rules both posture resolvers read by.

Command line (what the migration script calls)::

    python3 -m pgai_agent_kanban.lib.ship_posture_seed --kanban-root DIR \\
        [--project NAME ...] [--only NAME] [--rerun-command CMD] [--dry-run]

Exit codes: 0 success (including nothing to write), 2 usage error, 4 a file
could not be read or written (the files named as written before it were
written; nothing after it was).

Public API:
    ProjectPosture, CfgWrite, SeedPlan, SeedWriteError, RECORD_NAME
    read_record(kanban_root) -> tuple[bool, frozenset[str]]
    previous_posture(kanban_root, project) -> tuple[str, str]
    one_key_posture(kanban_root, project, *, kanban_value=None) -> str
    plan_seed(kanban_root, projects, *, only=None) -> SeedPlan
    apply_plan(plan) -> None
    unpreserved(plan) -> list[ProjectPosture]
    render_plan(plan, *, dry_run=False) -> list[str]
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import shlex
import sys
from collections.abc import Sequence

# Started by file path (python3 .../lib/ship_posture_seed.py) there is no
# parent package: put the package root this file sits in -- the directory
# holding pgai_agent_kanban/ -- at the front of sys.path so the imports below
# resolve from the same tree, never another. Imported as a package member,
# sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import ini, project_cfg  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract  # noqa: E402

__all__ = [
    "ALWAYS",
    "CfgWrite",
    "EXIT_OK",
    "EXIT_USAGE",
    "EXIT_WRITE_FAILED",
    "MATRIX",
    "ProjectPosture",
    "RECORD_NAME",
    "SeedPlan",
    "SeedWriteError",
    "apply_plan",
    "main",
    "one_key_posture",
    "plan_seed",
    "previous_posture",
    "read_record",
    "render_plan",
    "unpreserved",
]

MATRIX = "matrix"
ALWAYS = "always"

SECTION = "release"
KEY = "ship_posture"
#: The second key the previous rule read; this module reads it, never writes it.
CONFIRM_KEY = "ship_posture_confirm_remote"
#: What an absent kanban-wide ship_posture meant under the previous rule.
KANBAN_SEED_VALUE = ALWAYS

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_WRITE_FAILED = 4

_WRITE_PREFIX = ".ship_posture_seed_tmp_"

#: The file at the kanban root naming what completed runs settled.
RECORD_NAME = "ship_posture_seed.applied"
_RECORD_KANBAN = "kanban.cfg"
_RECORD_PROJECT = "project"
_RECORD_HEADER = (
    "# What earlier runs of the ship-posture migration settled; a later run leaves\n"
    "# each item named here as it is then set. Delete a line to have the next run\n"
    "# check that item again by the previous two-key rule.\n"
)


@dataclasses.dataclass(frozen=True)
class ProjectPosture:
    """One project's posture before and after the rule change.

    Attributes:
        project:  Project name.
        previous: The posture the run keeps: what the previous two-key rule
                  gave it, or, for a project an earlier run recorded, what
                  the current rule gives it now.
        why:      A short phrase saying where that posture comes from.
        current:  Its posture under the current rule once the planned
                  kanban.cfg line (if any) is in place, before any write to
                  the project's own file.
        recorded: Whether an earlier run recorded the project as settled.
    """

    project: str
    previous: str
    why: str
    current: str
    recorded: bool = False


@dataclasses.dataclass(frozen=True)
class CfgWrite:
    """One planned ``[release] ship_posture`` write to one cfg file.

    Attributes:
        path:     The file written (created when it does not exist).
        value:    The value written.
        found:    The value of the line rewritten, or ``None`` when a line
                  is added.
        text:     The file's full text after the write.
        reason:   What the line keeps, for the output line.
        project:  The project the write is for; ``""`` for kanban.cfg.
    """

    path: pathlib.Path
    value: str
    found: str | None
    text: str
    reason: str
    project: str = ""

    @property
    def revert(self) -> str:
        """The edit that undoes this write, as the output line states it."""
        if self.found is None:
            return f"delete the line '{KEY} = {self.value}' under [{SECTION}] in {self.path}"
        restored = f"{KEY} = {self.found}" if self.found else f"{KEY} ="
        return f"put this line back under [{SECTION}] in {self.path}: {restored}"


@dataclasses.dataclass(frozen=True)
class SeedPlan:
    """Everything one run would write, and why.

    Attributes:
        kanban_root:    The kanban root.
        kanban_cfg:     ``<kanban_root>/kanban.cfg``.
        kanban_found:   Its ``[release] ship_posture`` value, ``None`` when
                        absent (or the file is).
        kanban_write:   The planned kanban.cfg write, or ``None``.
        only:           The one project an ``--only`` run is narrowed to.
        projects:       Every checked project, in the order given.
        project_writes: The planned project file writes, in that order.
        no_directory:   Projects whose posture would change but which have
                        no project directory to write into.
        record:         ``<kanban_root>/ship_posture_seed.applied``.
        kanban_recorded: Whether an earlier run recorded kanban.cfg as settled.
        record_text:    The record's full text after the run, or ``None``
                        when it gains no line.
    """

    kanban_root: pathlib.Path
    kanban_cfg: pathlib.Path
    kanban_found: str | None
    kanban_write: CfgWrite | None
    only: str | None
    projects: tuple[ProjectPosture, ...]
    project_writes: tuple[CfgWrite, ...]
    no_directory: tuple[ProjectPosture, ...]
    record: pathlib.Path | None = None
    kanban_recorded: bool = False
    record_text: str | None = None

    @property
    def writes(self) -> tuple[CfgWrite, ...]:
        """Every planned cfg write, in the order :func:`apply_plan` makes them (the record follows)."""
        return self.project_writes + ((self.kanban_write,) if self.kanban_write else ())


class SeedWriteError(OSError):
    """A cfg file could not be read or written; *path* names it, *written* what landed first."""

    def __init__(self, path: pathlib.Path, cause: Exception, written: Sequence[pathlib.Path] = ()) -> None:
        super().__init__(f"{path}: {cause}")
        self.path = path
        self.cause = cause
        self.written = tuple(written)


def _project_root(kanban_root: pathlib.Path, project: str) -> pathlib.Path:
    return kanban_root / "projects" / project


def _read_record_text(record: pathlib.Path) -> str:
    """The record's text, ``""`` when it does not exist; raises OSError when it cannot be read."""
    if not record.exists():
        return ""
    return record.read_text(encoding="utf-8", errors="replace")


def _parse_record(text: str) -> tuple[bool, frozenset[str]]:
    kanban = False
    projects = set()
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words == [_RECORD_KANBAN]:
            kanban = True
        elif len(words) == 2 and words[0] == _RECORD_PROJECT:
            projects.add(words[1])
    return kanban, frozenset(projects)


def read_record(kanban_root: str | pathlib.Path) -> tuple[bool, frozenset[str]]:
    """Return ``(kanban_settled, settled_projects)`` from the record at *kanban_root*.

    A missing record settles nothing. Blank lines, ``#`` comments and lines
    that are neither ``kanban.cfg`` nor ``project NAME`` (blanks around
    words are free) are skipped.

    Raises:
        OSError: the record exists but cannot be read.
    """
    return _parse_record(_read_record_text(pathlib.Path(kanban_root) / RECORD_NAME))


def _record_after(original: str, kanban: bool, projects: Sequence[str]) -> str | None:
    """The record's text with *kanban* and *projects* added, or ``None`` when it gains no line."""
    had_kanban, had_projects = _parse_record(original)
    lines = [_RECORD_KANBAN] if kanban and not had_kanban else []
    lines += [f"{_RECORD_PROJECT} {name}" for name in dict.fromkeys(projects) if name not in had_projects]
    if not lines:
        return None
    head = original if original else _RECORD_HEADER
    if not head.endswith("\n"):
        head += "\n"
    return head + "".join(f"{line}\n" for line in lines)


def _pushes_to_remote(project_root: pathlib.Path) -> bool:
    """The previous rule's remote-lane test: only ``[project] push_to_remote = false`` is False.

    An absent config file, an absent or blank key, and any other value count
    as a remote-pushing lane; one surrounding double quote is stripped from
    each side first.
    """
    cfg = project_cfg.project_cfg_file(project_root)
    if cfg is None:
        return True
    raw = project_cfg.read_cfg_key(cfg, "project", "push_to_remote")
    return project_cfg.strip_one_quote_each_side(raw, '"') != "false"


def previous_posture(kanban_root: str | pathlib.Path, project: str) -> tuple[str, str]:
    """Return ``(posture, why)`` for *project* under the previous two-key rule.

    Read from the cfg files directly: ``[release] ship_posture`` through
    project.cfg (or a legacy PROJECT.cfg) then kanban.cfg, absent meaning
    ``always``; ``matrix`` and unrecognized values are ``matrix``;
    ``always`` holds on a ``push_to_remote = false`` lane, and elsewhere
    only with ``[release] ship_posture_confirm_remote = true`` through the
    same chain.
    """
    root = pathlib.Path(kanban_root)
    project_root = _project_root(root, project)
    found = project_cfg.resolve_tiered_cfg_value(root, project_root, SECTION, KEY)
    if found.value == MATRIX:
        return MATRIX, f"{KEY} = matrix in {found.source}"
    if found.value not in ("", ALWAYS):
        return MATRIX, f"unrecognized {KEY} '{found.value}' in {found.source}"
    if not _pushes_to_remote(project_root):
        return ALWAYS, "push_to_remote = false lane"
    confirm = project_cfg.resolve_tiered_cfg_value(root, project_root, SECTION, CONFIRM_KEY)
    if confirm.value == "true":
        return ALWAYS, f"{CONFIRM_KEY} = true in {confirm.source}"
    return MATRIX, f"remote-pushing lane with always not confirmed by {CONFIRM_KEY} = true"


def one_key_posture(kanban_root: str | pathlib.Path, project: str, *, kanban_value: str | None = None) -> str:
    """Return *project*'s posture under the current one-key rule.

    ``[release] ship_posture`` through the project's config file, then
    kanban.cfg -- or *kanban_value* in place of kanban.cfg's value when
    given -- with ``matrix`` and ``always`` taken as written and anything
    else (absent included) ``matrix``.
    """
    root = pathlib.Path(kanban_root)
    if kanban_value is None:
        raw = project_cfg.resolve_tiered_cfg_value(root, _project_root(root, project), SECTION, KEY).value
    else:
        cfg = project_cfg.project_cfg_file(_project_root(root, project))
        raw = (project_cfg.read_cfg_key(cfg, SECTION, KEY) if cfg is not None else "") or kanban_value
    return raw if raw in (MATRIX, ALWAYS) else MATRIX


def _planned_write(path: pathlib.Path, value: str, reason: str, project: str = "") -> CfgWrite:
    """Plan ``[release] ship_posture = value`` in *path*; raises OSError when it cannot be read."""
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    text = ini.set_line_value(original, SECTION, KEY, value)
    if original and not original.endswith("\n") and text.endswith("\n"):
        text = text[:-1]
    added = len(ini.split_lines(text)) > len(ini.split_lines(original))
    found = None if added else (ini.read_line_value(path, SECTION, KEY) or "")
    return CfgWrite(path, value, found, text, reason, project)


def plan_seed(kanban_root: str | pathlib.Path, projects: Sequence[str], *, only: str | None = None) -> SeedPlan:
    """Work out every write a run makes, writing nothing.

    *projects* is every registered project. With *only*, just that project
    is checked and kanban.cfg is never planned for a write. An item the
    record names is read as it is set now (see the module docstring).

    Raises:
        OSError: the record, or a cfg file a write is planned for, could not
            be read (``UnicodeDecodeError`` for a cfg file that is not UTF-8).
    """
    root = pathlib.Path(kanban_root)
    kanban_cfg = root / "kanban.cfg"
    kanban_found = ini.read_line_value(kanban_cfg, SECTION, KEY)
    record = root / RECORD_NAME
    record_original = _read_record_text(record)
    kanban_recorded, recorded = _parse_record(record_original)

    kanban_write = None
    kanban_value = None
    if only is None and kanban_cfg.is_file() and not kanban_found and not kanban_recorded:
        kanban_write = _planned_write(
            kanban_cfg,
            KANBAN_SEED_VALUE,
            f"an absent kanban-wide {KEY} meant {KANBAN_SEED_VALUE} under the previous rule",
        )
        kanban_value = KANBAN_SEED_VALUE

    checked = []
    writes = []
    no_directory = []
    for name in [only] if only is not None else projects:
        current = one_key_posture(root, name, kanban_value=kanban_value)
        if name in recorded:
            kept = one_key_posture(root, name)
            posture = ProjectPosture(name, kept, f"as set now; settled by an earlier run, see {record}", current, True)
        else:
            previous, why = previous_posture(root, name)
            posture = ProjectPosture(name, previous, why, current)
        checked.append(posture)
        if posture.previous == posture.current:
            continue
        project_root = _project_root(root, name)
        target = project_cfg.project_cfg_file(project_root)
        if target is None and not project_root.is_dir():
            no_directory.append(posture)
            continue
        target = target if target is not None else project_root / "project.cfg"
        reason = f"keeps project '{name}' on {posture.previous} ({posture.why})"
        writes.append(_planned_write(target, posture.previous, reason, name))

    missing = {p.project for p in no_directory}
    settled = [p.project for p in checked if p.project not in missing]
    return SeedPlan(
        kanban_root=root,
        kanban_cfg=kanban_cfg,
        kanban_found=kanban_found,
        kanban_write=kanban_write,
        only=only,
        projects=tuple(checked),
        project_writes=tuple(writes),
        no_directory=tuple(no_directory),
        record=record,
        kanban_recorded=kanban_recorded,
        record_text=_record_after(record_original, only is None, settled),
    )


def apply_plan(plan: SeedPlan) -> None:
    """Make every planned write: the project files first, then kanban.cfg, then the record.

    The record goes last, so a run that fails part way records nothing and
    the next run checks every item again.

    Raises:
        SeedWriteError: a file could not be written; it is unchanged, the
            files before it were written, and nothing after it was.
    """
    pending = [(write.path, write.text) for write in plan.writes]
    if plan.record is not None and plan.record_text is not None:
        pending.append((plan.record, plan.record_text))
    written: list[pathlib.Path] = []
    for path, text in pending:
        try:
            atomic_write(path, text, prefix=_WRITE_PREFIX, preserve_mode=True)
        except OSError as exc:
            raise SeedWriteError(path, exc, written) from exc
        written.append(path)


def unpreserved(plan: SeedPlan) -> list[ProjectPosture]:
    """The checked projects whose current-rule posture, read from disk now, is not their previous one."""
    return [p for p in plan.projects if one_key_posture(plan.kanban_root, p.project) != p.previous]


def _write_line(tag: str, write: CfgWrite) -> str:
    return f"  [{tag}]  {write.path}: [{SECTION}] {KEY} = {write.value} -- {write.reason}; revert: {write.revert}"


def render_plan(plan: SeedPlan, *, dry_run: bool = False) -> list[str]:
    """Return the operator-facing lines for *plan*: one per file written, one per unchanged project."""
    tag = "would-write" if dry_run else "written"
    lines = []
    cfg = plan.kanban_cfg
    if plan.kanban_write is not None:
        lines.append(_write_line(tag, plan.kanban_write))
    elif not cfg.is_file():
        lines.append(f"  [absent]  no kanban.cfg at {cfg} -- not created; each project's own file keeps its posture")
    elif plan.kanban_found:
        lines.append(f"  [kept]  {cfg}: [{SECTION}] {KEY} = {plan.kanban_found} -- already set, not changed")
    elif plan.kanban_recorded:
        lines.append(
            f"  [kept]  {cfg}: [{SECTION}] {KEY} is not set -- settled by an earlier run (see {plan.record}),"
            " not changed"
        )
    else:
        lines.append(
            f"  [skip]  {cfg}: [{SECTION}] {KEY} is not set -- left for a run over every project,"
            f" since this run is limited to project '{plan.only}'"
        )

    by_project = {w.project: w for w in plan.project_writes}
    missing = {p.project for p in plan.no_directory}
    for posture in plan.projects:
        write = by_project.get(posture.project)
        if write is not None:
            lines.append(_write_line(tag, write))
        elif posture.project in missing:
            path = _project_root(plan.kanban_root, posture.project) / "project.cfg"
            lines.append(
                f"  [no-directory]  project '{posture.project}': its posture moves from {posture.previous} to"
                f" {posture.current} and it has no project directory to write into -- add"
                f" '[{SECTION}]' and '{KEY} = {posture.previous}' to {path}"
            )
        else:
            lines.append(
                f"  [unchanged]  project '{posture.project}': ship posture {posture.previous} before and after"
                f" ({posture.why}) -- nothing written"
            )

    if plan.record_text is not None:
        record_tag = "would-record" if dry_run else "recorded"
        lines.append(
            f"  [{record_tag}]  {plan.record}: what this run settled -- a later run leaves it as then set;"
            " delete a line there to have it checked again"
        )

    count = len(plan.writes)
    if count and dry_run:
        lines.append(f"dry run: {count} file(s) would be written; nothing written")
    elif count:
        lines.append(f"updated: {count} file(s) written")
    elif plan.record_text is not None:
        lines.append("no ship posture changes; no cfg file " + ("would be written" if dry_run else "written"))
    else:
        lines.append("already applied: no ship posture changes, nothing written")
    return lines


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.ship_posture_seed",
        description=(
            "Write the fewest explicit [release] ship_posture lines that keep every project's ship posture "
            "what the previous two-key rule (ship_posture plus ship_posture_confirm_remote on a "
            "remote-pushing lane) gave it, now that ship_posture alone decides."
        ),
    )
    parser.add_argument("--kanban-root", required=True, help="Kanban root holding kanban.cfg and projects/.")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        metavar="NAME",
        help="A registered project to check. Repeatable; pass every registered project.",
    )
    parser.add_argument(
        "--only",
        default=None,
        metavar="NAME",
        help="Check and write only this project; kanban.cfg is never written.",
    )
    parser.add_argument(
        "--rerun-command",
        default="",
        metavar="CMD",
        help="The command that re-runs the caller, appended to the remedy when a file cannot be written.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print what would be written; write nothing.")
    return parser


def _refuse_unwritable(path: pathlib.Path, cause: Exception, written: Sequence[pathlib.Path], rerun: str) -> int:
    # BLOCK-WORTHY: an upgrade that reports success while a project's posture
    # file is unwritten lets that project run a posture it did not run
    # before, with nothing telling the operator; the file named is unchanged.
    remedy = f"ls -ld {shlex.quote(str(path.parent))} {shlex.quote(str(path))}"
    if rerun:
        remedy += f" && {rerun}"
    landed = f" Already written: {', '.join(str(p) for p in written)}." if written else " Nothing was written."
    emit_error_contract(
        "ship_posture_seed.write_failed",
        f"{path} could not be read or written ({cause}); it was left unchanged.{landed}",
        remedy,
    )
    # CENSUS-ANCHOR: ship-posture-seed-write-01
    return EXIT_WRITE_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point; returns the exit code."""
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE

    try:
        plan = plan_seed(args.kanban_root, args.project, only=args.only)
    except (OSError, UnicodeDecodeError) as exc:
        path = pathlib.Path(getattr(exc, "filename", None) or args.kanban_root)
        return _refuse_unwritable(path, exc, (), args.rerun_command)

    if not args.dry_run:
        try:
            apply_plan(plan)
        except SeedWriteError as exc:
            return _refuse_unwritable(exc.path, exc.cause, exc.written, args.rerun_command)

    for line in render_plan(plan, dry_run=args.dry_run):
        print(line)

    if not args.dry_run:
        for posture in unpreserved(plan):
            print(
                f"WARNING: project '{posture.project}' now resolves to"
                f" {one_key_posture(plan.kanban_root, posture.project)}, not its previous {posture.previous};"
                f" set [{SECTION}] {KEY} = {posture.previous} in its project.cfg to keep it.",
                file=sys.stderr,
            )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
