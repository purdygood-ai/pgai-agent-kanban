"""
provider_refusal.py — recognise a provider refusal an operator must fix, and
keep each project's record of the newest wake that ended in one.

A provider that refuses a run because the login or API key is not accepted,
because it forbids the request (an HTTP 403: the model or resource is not one
the login or key may use), or because it does not know the model it was asked
for, refuses every run the same way until an operator fixes it. The wake still treats the task by its
usual rules (a zero-progress cycle); this module supplies what the operator
sees: the notice text, the label's remedy, and the per-project record.

Recognising it
--------------
:func:`detect` reads the provider's own error lines from an agent log tail —
the lines ``agent_block_provider_lines`` (``scripts/lib/wake_agent_block_scan.sh``)
selects, and :func:`~pgai_agent_kanban.lib.provider_signatures.provider_lines`
in Python, never the agent's prose — and classes them against the signature
table (:mod:`pgai_agent_kanban.lib.provider_signatures`). A notice is raised
only when those lines class ``refusal`` as a whole (a ``billing`` line still
outranks it) and one of them matches a refusal signature whose label is in
:data:`REMEDIES`. The ``usage_limit`` label is not: the provider pause
(:mod:`pgai_agent_kanban.lib.provider_pause`) owns it.

Remedies
--------
:data:`REMEDIES` is the one label-to-remedy mapping. Each entry is a
:class:`LabelNotice`: what the label means (for the notice's question) and a
remedy template formatted with ``provider``, ``model``, ``role`` and
``role_upper``. Adding a label to the notice is one entry here.

A key-based setup has no login to repeat: a Codex provider whose
configuration file selects a model provider with an ``env_key``
(:func:`key_variable`, which asks
:func:`pgai_agent_kanban.lib.codex_provider.key_provider_variable`). For it
a label with a ``key_remedy`` (``auth``) uses that template and its
``key_meaning`` instead, formatted with ``key_variable`` and ``key_files``
(the kanban root's ``secrets`` and ``claude-env``), so the notice names the
variable and advises no login. Only the variable's name is read, never its
value.

The record
----------
One file per project, ``<kanban_root>/projects/<project>/provider-refusal.state``,
plain ``key=value`` lines, each value on one line::

    provider=claude
    label=model_not_found
    line=API Error: 404 {"type":"error","error":{"type":"not_found_error",...}}
    remedy=the wake asked claude for model 'claude-nope' for role coder; ...
    model=claude-nope
    role=coder
    task=CODER-20261011-001-example
    recorded_at=2026-10-11T12:00:00+00:00

The wake writes it when a wake of the project ends in a refusal
(``settle``) and removes it when a later wake of the project dispatches an
agent that runs (``settle`` without a refusal, or ``clear``). So while the
file exists, the newest wake of the project that ran an agent ended in the
refusal it names. :func:`read_record` is the reader for every other surface
(``why.sh`` among them); it never writes.

Usage (CLI; ``scripts/lib/wake_provider_refusal.sh`` calls it through
pp_run_ops)::

    python3 -m pgai_agent_kanban.lib.provider_refusal settle \\
        --kanban-root ROOT [--project NAME] --provider NAME \\
        [--role ROLE] [--model MODEL] [--task ID] [--now ISO] < PROVIDER_LINES
    python3 -m pgai_agent_kanban.lib.provider_refusal clear --kanban-root ROOT --project NAME
    python3 -m pgai_agent_kanban.lib.provider_refusal read --kanban-root ROOT --project NAME

``settle`` reads the provider's lines on standard input. On a refusal it
writes the record (when ``--project`` names one) and prints ``provider=``,
``label=``, ``line=``, ``remedy=``, ``question=`` and ``meanwhile=`` lines,
plus ``record=`` (or ``record_error=`` when the write failed), and exits 0.
Without one it removes the project's record, printing ``cleared=<path>``
when there was one, and exits 1. ``clear`` does that removal alone, exit 0.
``read`` prints the record's lines and exits 0, or prints nothing and exits
1 when there is none. Usage errors and an unreadable signature table exit 2.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import os
import pathlib
import re
import sys
from collections.abc import Mapping

# Run by file path, this module has no parent package; put its own package
# root first on sys.path so the imports below resolve from the same tree.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import provider_signatures  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402
from pgai_agent_kanban.lib.timeutil import format_iso, try_parse_iso  # noqa: E402

__all__ = [
    "LINE_CHARS",
    "RECORD_NAME",
    "REMEDIES",
    "LabelNotice",
    "Refusal",
    "RefusalRecord",
    "detect",
    "key_variable",
    "remedy_text",
    "build_refusal",
    "record_path",
    "write_record",
    "read_record",
    "clear_record",
    "main",
]

EXIT_REFUSAL = 0
EXIT_NONE = 1
EXIT_USAGE = 2

#: The record's file name inside ``<kanban_root>/projects/<project>/``.
RECORD_NAME = "provider-refusal.state"

#: The matched line is quoted up to this many characters.
LINE_CHARS = 200

_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_RECORD_LINE_RE = re.compile(r"^\s*([a-z_]+)\s*=(.*)$")


@dataclasses.dataclass(frozen=True)
class LabelNotice:
    """What a refusal label means, and the remedy template the notice prints.

    *key_meaning* and *key_remedy*, when set, replace them for a key-based
    setup (see the module docstring).
    """

    meaning: str
    remedy: str
    key_meaning: str = ""
    key_remedy: str = ""


#: The one label-to-remedy mapping: a refusal label raises the operator
#: notice only when it has an entry here.
REMEDIES: dict[str, LabelNotice] = {
    "auth": LabelNotice(
        meaning="the login or API key is not accepted",
        remedy=(
            "run scripts/provider-status.sh to see {provider}'s login state, then log in to "
            "{provider} again or correct the API key in the kanban root's secrets file"
        ),
        key_meaning="the API key read from {key_variable} is not accepted",
        key_remedy=(
            "the {provider} model provider reads its API key from {key_variable} (the env_key of its "
            "configuration): set {key_variable} to a key the provider accepts in {key_files}, then run "
            "scripts/provider-status.sh to check that it is set"
        ),
    ),
    "forbidden": LabelNotice(
        meaning="the provider forbids the request: the model is not one the login or key may use, "
        "or the login or key lacks access",
        remedy=(
            "the wake asked {provider} for model {model!r} for role {role} and {provider} answered "
            "forbidden (403); either set that role's model in kanban.cfg [models.{provider}] (or the "
            "PGAI_{role_upper}_MODEL override) to a model this login or key may use, or give the login "
            "or API key access to that model (or log in to {provider} with an account that has it), "
            "then check it with scripts/provider-status.sh"
        ),
    ),
    "model_not_found": LabelNotice(
        meaning="the model the wake asked for is not one it accepts",
        remedy=(
            "the wake asked {provider} for model {model!r} for role {role}; set that role's model "
            "in kanban.cfg [models.{provider}] (or the PGAI_{role_upper}_MODEL override) to a model "
            "{provider} accepts, then check it with scripts/provider-status.sh"
        ),
    ),
}


@dataclasses.dataclass(frozen=True)
class Refusal:
    """One refusal the notice reports."""

    provider: str
    label: str
    line: str
    remedy: str
    model: str
    role: str
    task: str
    key_variable: str = ""

    @property
    def question(self) -> str:
        """The operator-inbox question: the same text for every refusal of one provider, label and key variable."""
        meaning = _notice_meaning(self.label, self.key_variable)
        return (
            f"Provider {self.provider} refuses the wake's runs ({self.label}): {meaning}. "
            f"Every dispatch to {self.provider} fails the same way until it is fixed."
        )

    @property
    def meanwhile(self) -> str:
        """What the wake did instead of waiting, naming the task and the line."""
        task = f"Task {self.task}" if self.task else "The task"
        return (
            f"{task} was left to the zero-progress rule (requeued below its ceiling, blocked at it); "
            f"each later wake that meets the same refusal adds nothing to this entry. "
            f"Provider line: {self.line}"
        )


@dataclasses.dataclass(frozen=True)
class RefusalRecord:
    """A project's newest-wake refusal, as :func:`read_record` reads it."""

    provider: str
    label: str
    line: str
    remedy: str
    model: str
    role: str
    task: str
    recorded_at: datetime.datetime | None
    path: pathlib.Path


def detect(
    provider_lines: str,
    table: tuple[provider_signatures.Signature, ...] | None = None,
) -> tuple[str, str] | None:
    """The ``(label, line)`` of a refusal the notice reports, or ``None``.

    *provider_lines* is the provider's own error lines only. They must class
    ``refusal`` as a whole; the label is the first refusal signature in table
    order whose label is in :data:`REMEDIES`, and the line the last provider
    line it matches, cut to :data:`LINE_CHARS` characters. Raises
    :class:`~pgai_agent_kanban.lib.provider_signatures.SignatureTableError`
    when the table cannot be read.
    """
    rows = table if table is not None else provider_signatures.load_table()
    if provider_signatures.classify(provider_lines, rows) != "refusal":
        return None
    lines = [one_line(raw) for raw in provider_lines.splitlines() if raw.strip()]
    for signature in rows:
        if signature.klass != "refusal" or signature.label not in REMEDIES:
            continue
        matched = [line for line in lines if signature.regex.search(line)]
        if matched:
            return signature.label, matched[-1][:LINE_CHARS]
    return None


def key_variable(provider: str, env: Mapping[str, str] | None = None) -> str:
    """The variable a key-based *provider* setup reads its API key from, or "".

    Only ``codex`` can be key-based: its configuration file in *env*
    (default ``os.environ``) selects a model provider with an ``env_key``
    (:func:`pgai_agent_kanban.lib.codex_provider.key_provider_variable`, the
    one reader of it). A file that is not valid TOML reads as "". The
    variable's value is never read.
    """
    if provider.strip().lower() != "codex":
        return ""
    from pgai_agent_kanban.lib.codex_provider import ConfigFileError, codex_config_path, key_provider_variable

    try:
        return key_provider_variable(codex_config_path(env))
    except ConfigFileError:
        return ""


def _notice_meaning(label: str, variable: str) -> str:
    notice = REMEDIES.get(label)
    if notice is None:
        return label
    if variable and notice.key_meaning:
        return notice.key_meaning.format(key_variable=variable)
    return notice.meaning


def remedy_text(
    label: str,
    provider: str,
    role: str = "",
    model: str = "",
    *,
    key_variable: str = "",
    kanban_root: str | os.PathLike[str] = "",
) -> str:
    """*label*'s remedy, formatted for *provider*, *role* and *model*.

    An empty *model* reads as the provider's default; an empty *role* as
    ``the role``. A *key_variable* (a key-based setup) picks the label's
    ``key_remedy`` when it has one, naming the variable and *kanban_root*'s
    ``secrets`` and ``claude-env``. Raises ``KeyError`` for a label
    :data:`REMEDIES` lacks.
    """
    notice = REMEDIES[label]
    role_name = role.strip().lower() or "the role"
    role_upper = re.sub(r"[^A-Z0-9]+", "_", role.strip().upper()) or "ROLE"
    root = str(kanban_root).rstrip("/")
    template = notice.key_remedy if key_variable and notice.key_remedy else notice.remedy
    return template.format(
        provider=provider,
        model=model.strip() or "(the provider default; no model configured)",
        role=role_name,
        role_upper=role_upper,
        key_variable=key_variable,
        key_files=f"{root}/secrets or {root}/claude-env" if root else "the kanban root's secrets or claude-env",
    )


def build_refusal(
    provider_lines: str,
    provider: str,
    role: str = "",
    model: str = "",
    task: str = "",
    table: tuple[provider_signatures.Signature, ...] | None = None,
    kanban_root: str | os.PathLike[str] = "",
    env: Mapping[str, str] | None = None,
) -> Refusal | None:
    """The :class:`Refusal` *provider_lines* carry, or ``None`` (see :func:`detect`).

    For a label with a ``key_remedy`` the setup is asked whether it is
    key-based (:func:`key_variable`, with *env*); only then, so a run with
    no such refusal reads no configuration file.
    """
    found = detect(provider_lines, table)
    if found is None:
        return None
    label, line = found
    variable = key_variable(provider, env) if REMEDIES[label].key_remedy else ""
    return Refusal(
        provider=provider,
        label=label,
        line=line,
        remedy=remedy_text(label, provider, role, model, key_variable=variable, kanban_root=kanban_root),
        model=model.strip(),
        role=role.strip().lower(),
        task=task.strip(),
        key_variable=variable,
    )


def record_path(kanban_root: str | os.PathLike[str], project: str) -> pathlib.Path:
    """``<kanban_root>/projects/<project>/provider-refusal.state``.

    Raises ``ValueError`` for a name that is not a project name.
    """
    if not _PROJECT_RE.match(project or ""):
        raise ValueError(f"project name {project!r} must match {_PROJECT_RE.pattern}")
    return pathlib.Path(kanban_root) / "projects" / project / RECORD_NAME


def write_record(
    kanban_root: str | os.PathLike[str],
    project: str,
    refusal: Refusal,
    now: datetime.datetime | None = None,
) -> pathlib.Path:
    """Write *refusal* as *project*'s record, atomically; return its path.

    The project directory must exist. Raises ``OSError`` when it cannot be
    written and ``ValueError`` for a bad project name.
    """
    path = record_path(kanban_root, project)
    if not path.parent.is_dir():
        raise FileNotFoundError(f"project directory {path.parent} does not exist")
    fields = {
        "provider": refusal.provider,
        "label": refusal.label,
        "line": refusal.line,
        "remedy": refusal.remedy,
        "model": refusal.model,
        "role": refusal.role,
        "task": refusal.task,
        "recorded_at": format_iso(now if now is not None else datetime.datetime.now(datetime.UTC)),
    }
    atomic_write(path, "".join(f"{key}={one_line(value)}\n" for key, value in fields.items()), prefix=".provider-refusal-")
    return path


def read_record(kanban_root: str | os.PathLike[str], project: str) -> RefusalRecord | None:
    """*project*'s newest-wake refusal, or ``None`` when it has none.

    Read liberally: blank and unrecognised lines are skipped. A record
    without a provider, label or remedy, an unreadable file, or a bad
    project name reads as ``None``. Never writes.
    """
    try:
        path = record_path(kanban_root, project)
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    values: dict[str, str] = {}
    for raw in text.splitlines():
        match = _RECORD_LINE_RE.match(raw)
        if match:
            values[match.group(1)] = match.group(2).strip()
    if not all(values.get(key) for key in ("provider", "label", "remedy")):
        return None
    return RefusalRecord(
        provider=values["provider"],
        label=values["label"],
        line=values.get("line", ""),
        remedy=values["remedy"],
        model=values.get("model", ""),
        role=values.get("role", ""),
        task=values.get("task", ""),
        recorded_at=try_parse_iso(values.get("recorded_at", "")),
        path=path,
    )


def clear_record(kanban_root: str | os.PathLike[str], project: str) -> pathlib.Path | None:
    """Remove *project*'s record; return its path when one was removed, else ``None``."""
    try:
        path = record_path(kanban_root, project)
        path.unlink()
    except (FileNotFoundError, ValueError):
        return None
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provider_refusal",
        description=(
            "Recognise a provider refusal (auth, forbidden, unknown model) in the provider's own error lines "
            "and keep the project's newest-wake refusal record "
            f"(<kanban_root>/projects/<project>/{RECORD_NAME})."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    settle = sub.add_parser(
        "settle",
        help="read provider lines on stdin; record and print a refusal (exit 0) or clear the record (exit 1)",
    )
    settle.add_argument("--kanban-root", required=True, help="the kanban root")
    settle.add_argument("--project", default="", help="the project whose record is written or cleared")
    settle.add_argument("--provider", required=True, help="the provider the wake dispatched to")
    settle.add_argument("--role", default="", help="the role the wake ran (for the model remedy)")
    settle.add_argument("--model", default="", help="the model the wake asked for (empty: provider default)")
    settle.add_argument("--task", default="", help="the task the wake ran")
    settle.add_argument("--now", default="", help="the record's time, ISO-8601 (default: now)")

    for name, help_text in (
        ("clear", "remove the project's record (exit 0 either way)"),
        ("read", "print the project's record (exit 1 when there is none)"),
    ):
        command = sub.add_parser(name, help=help_text, description=help_text)
        command.add_argument("--kanban-root", required=True, help="the kanban root")
        command.add_argument("--project", required=True, help="the project")
    return parser


def _settle(args: argparse.Namespace) -> int:
    try:
        refusal = build_refusal(
            sys.stdin.read(), args.provider, args.role, args.model, args.task, kanban_root=args.kanban_root
        )
    except provider_signatures.SignatureTableError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    if refusal is None:
        if args.project:
            try:
                cleared = clear_record(args.kanban_root, args.project)
            except OSError as exc:
                print(f"clear_error={one_line(exc)}")
            else:
                if cleared is not None:
                    print(f"cleared={cleared}")
        return EXIT_NONE
    for key in ("provider", "label", "line", "remedy", "question", "meanwhile"):
        print(f"{key}={one_line(getattr(refusal, key))}")
    if args.project:
        now = try_parse_iso(args.now) if args.now else None
        try:
            print(f"record={write_record(args.kanban_root, args.project, refusal, now)}")
        except (OSError, ValueError) as exc:
            print(f"record_error={one_line(exc)}")
    return EXIT_REFUSAL


def main(argv: list[str] | None = None) -> int:
    """Run the CLI; exit codes as the module docstring states."""
    args = _parser().parse_args(argv)
    if args.command == "settle":
        return _settle(args)
    if args.command == "clear":
        try:
            cleared = clear_record(args.kanban_root, args.project)
        except OSError as exc:
            print(f"provider_refusal: cannot remove the record: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if cleared is not None:
            print(f"cleared={cleared}")
        return EXIT_REFUSAL
    record = read_record(args.kanban_root, args.project)
    if record is None:
        return EXIT_NONE
    for key in ("provider", "label", "line", "remedy", "model", "role", "task"):
        print(f"{key}={getattr(record, key)}")
    print(f"recorded_at={format_iso(record.recorded_at) if record.recorded_at else ''}")
    return EXIT_REFUSAL


if __name__ == "__main__":
    raise SystemExit(main())
