#!/usr/bin/env python3
"""
close_marker.py -- read and write a release's close marker.

The close marker is ``<project root>/release-state/<version>.closing``, the
file a release keeps while its post-tag steps run. ``cm/release.sh`` writes it
(through ``team/scripts/lib/cm/release_close_marker.sh``) just before Step 13
cuts the tag, once every pre-tag stop has passed; each post-tag step that runs
adds its name to the marker's finished list when it ends; Step 13c saves the
running-bug snapshot to it when it takes the snapshot, before promoting
anything; and the closing summary removes it. A marker that outlives its
release therefore names a close that was interrupted after the tag, and holds
what a re-run needs to finish it. It shares ``release-state/`` with the per-RC
``<version>.json`` records but never matches their ``*.json`` glob.

Contents (JSON, one object)::

    {
      "format": 1,
      "project": "pgai-agent-kanban",
      "version": "v1.2.3",
      "release_tag": "ai_v1.2.3",
      "written_at": "2026-01-01T00:00:00Z",
      "values": {"_SHIP_POSTURE": "always", "_TESTER_TASK_ID": "TESTER-...", ...},
      "lists": {"_CM_AUTO_SHIP_EVENTS": ["<timestamp>\\t<trigger>\\t<error key>\\t<bug>"]},
      "campaign_spend": {"file": "<project root>/DEFER-LOW-BUGS", "content": "until=v1.2.3\\n"},
      "running_bug_snapshot": null,
      "finished_steps": ["tag-narration", "post-tag-hook"],
      "stranded_report": null
    }

``values`` and ``lists`` are keyed by the release's own shell variable names,
so a re-run restores them as they were (``shell`` below). The bash writer's
header names which variable carries which result: the verification and
ship-posture results, the TESTER task id, the auto-resolve log, the Operator
Override and Auto-Ship events, and, once each step that sets one has ended,
the outcomes the closing summary reads. ``campaign_spend.content`` is the
campaign file's text when the marker was written, or ``null`` when there was
none. ``running_bug_snapshot`` is ``null`` until Step 13c takes it, then
``{"bugs_dir": ..., "ok": true, "bugs": [...]}``. ``finished_steps`` lists
post-tag step names (``cm_release_close_steps``) in the order they ended; a
step that has not run, or is still running, is absent. ``stranded_report`` is
absent until ``report-stranded`` (below) has written the marker's one
operator-inbox entry, then ``{"entry_id": "INBOX-NNNN", "reported_at": ...,
"not_done": [...]}``.

Every write replaces the whole file through
``pgai_agent_kanban.lib.atomic_write``: a writer killed partway leaves the
previous complete marker, or none, and never a partial file (a killed write
may leave a dot-prefixed scratch file beside it, which no reader matches).

Usage (CLI)::

    python3 -m pgai_agent_kanban.cm.close_marker write <marker> --project NAME \\
        --version vX.Y.Z --tag TAG [--campaign-file PATH] \\
        [--value=NAME=VALUE ...] [--list=NAME ...] [--list-item=NAME=VALUE ...]
    python3 -m pgai_agent_kanban.cm.close_marker step-done <marker> <step> [--value=NAME=VALUE ...]
    python3 -m pgai_agent_kanban.cm.close_marker save-bug-snapshot <marker> --bugs-dir DIR \\
        --ok 0|1 [--bug=FILE ...]
    python3 -m pgai_agent_kanban.cm.close_marker finished-steps <marker>
    python3 -m pgai_agent_kanban.cm.close_marker shell <marker>
    python3 -m pgai_agent_kanban.cm.close_marker campaign-content <marker>
    python3 -m pgai_agent_kanban.cm.close_marker remove <marker>
    python3 -m pgai_agent_kanban.cm.close_marker report-stranded <marker> --kanban-root DIR \\
        --project NAME --main-branch M [--main-sha SHA] [--tag-sha SHA] --step STEP [--step STEP ...]

``write`` starts a fresh marker (an empty finished list, no snapshot),
replacing any earlier one. ``step-done`` adds the step (once) and merges the
given values. ``finished-steps`` prints the list, one per line. ``shell``
prints bash assignments that restore the saved values and lists, and the
snapshot as ``_cm_release_bugs_dir``, ``_CM_RUNNING_BUGS_OK`` and
``_CM_RUNNING_BUGS``. ``campaign-content`` prints the saved campaign file
text as it was (nothing when the marker saved none). ``remove`` deletes the
marker; an absent one is not an error.

``report-stranded`` is for a marker whose tag main has moved past: no re-run
can resume that close (the resume needs the tag at main's head), so the
marker gets one operator-inbox entry naming the version, the finished steps
and the steps not done -- every ``--step`` (the run order,
``cm_release_close_steps``) the marker does not list as finished. The entry
is written once per marker: its id is recorded in the marker
(``stranded_report``), and a marker that already records one is answered
with that id and nothing is written, even after the operator closed the
entry. The inbox write itself is ``write_entry --once``, so two callers
racing on the same marker still leave one entry. It prints
``entry_id=INBOX-NNNN``, ``written=yes|no`` and ``not_done=<steps>``.

Success prints nothing (except the three read commands and
``report-stranded``). Exit codes:
0 success; 1 the marker could not be read, parsed or written, or the inbox
entry could not be written (the message names the file); 2 bad arguments (argparse); 3 no marker at that path
(every command but ``write`` and ``remove``).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import shlex
import sys
from typing import Any

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402

FORMAT = 1
MARKER_SUFFIX = ".closing"
_SCRATCH_PREFIX = ".close_marker_tmp_"

# Names become bash assignments under ``shell``, so they are held to a
# shell identifier, and step names to the step-name alphabet.
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_STEP_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_ABSENT = 3


class MarkerError(Exception):
    """A marker that cannot be read, parsed or written, or a bad name."""


class MarkerAbsent(MarkerError):
    """No marker exists at the path given."""


def marker_path(project_root: str | os.PathLike[str], version: str) -> pathlib.Path:
    """The close marker for *version*: ``<project_root>/release-state/<version>.closing``."""
    return pathlib.Path(project_root) / "release-state" / f"{version}{MARKER_SUFFIX}"


def _utc_now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_name(name: str) -> str:
    if not _NAME_RE.match(name):
        raise MarkerError(f"'{name}' is not a shell variable name (letters, digits and _, not starting with a digit)")
    return name


def _check_step(step: str) -> str:
    if not _STEP_RE.match(step):
        raise MarkerError(f"'{step}' is not a post-tag step name (lower-case letters, digits and -)")
    return step


def read_marker(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load the marker at *path*.

    Raises MarkerAbsent when there is no file there, and MarkerError when it
    cannot be read or is not a marker object.
    """
    path = pathlib.Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise MarkerAbsent(f"no close marker at {path}") from exc
    except OSError as exc:
        raise MarkerError(f"could not read the close marker {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MarkerError(f"the close marker {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("finished_steps"), list):
        raise MarkerError(f"the close marker {path} is not a marker object (no finished_steps list)")
    data.setdefault("values", {})
    data.setdefault("lists", {})
    data.setdefault("running_bug_snapshot", None)
    return data


def _store(path: pathlib.Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", prefix=_SCRATCH_PREFIX)
    except OSError as exc:
        raise MarkerError(f"could not write the close marker {path}: {exc}") from exc


def write_marker(
    path: str | os.PathLike[str],
    *,
    project: str,
    version: str,
    release_tag: str,
    values: dict[str, str] | None = None,
    lists: dict[str, list[str]] | None = None,
    campaign_file: str | None = None,
) -> dict[str, Any]:
    """Start a fresh marker at *path*, replacing any earlier one; return it.

    *values* and *lists* are keyed by shell variable name. *campaign_file*,
    when given, is read now: its text (or ``None`` when it does not exist) is
    the campaign-spend state the marker keeps.
    """
    values = {_check_name(k): v for k, v in (values or {}).items()}
    lists = {_check_name(k): list(v) for k, v in (lists or {}).items()}
    campaign: dict[str, Any] | None = None
    if campaign_file:
        try:
            content: str | None = pathlib.Path(campaign_file).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            content = None
        except OSError as exc:
            raise MarkerError(f"could not read the campaign file {campaign_file}: {exc}") from exc
        campaign = {"file": str(campaign_file), "content": content}
    data: dict[str, Any] = {
        "format": FORMAT,
        "project": project,
        "version": version,
        "release_tag": release_tag,
        "written_at": _utc_now(),
        "values": values,
        "lists": lists,
        "campaign_spend": campaign,
        "running_bug_snapshot": None,
        "finished_steps": [],
    }
    _store(pathlib.Path(path), data)
    return data


def mark_step_done(
    path: str | os.PathLike[str], step: str, values: dict[str, str] | None = None
) -> dict[str, Any]:
    """Add *step* to the marker's finished list (once) and merge *values*; return the marker."""
    _check_step(step)
    data = read_marker(path)
    data["values"].update({_check_name(k): v for k, v in (values or {}).items()})
    if step not in data["finished_steps"]:
        data["finished_steps"].append(step)
    _store(pathlib.Path(path), data)
    return data


def save_bug_snapshot(path: str | os.PathLike[str], bugs_dir: str, ok: bool, bugs: list[str]) -> dict[str, Any]:
    """Record Step 13c's running-bug snapshot in the marker; return the marker."""
    data = read_marker(path)
    data["running_bug_snapshot"] = {"bugs_dir": bugs_dir, "ok": bool(ok), "bugs": list(bugs)}
    _store(pathlib.Path(path), data)
    return data


def finished_steps(path: str | os.PathLike[str]) -> list[str]:
    """The post-tag steps the marker records as finished, in the order they ended."""
    return [str(step) for step in read_marker(path)["finished_steps"]]


def shell_assignments(path: str | os.PathLike[str]) -> list[str]:
    """Bash assignment lines restoring the marker's values, lists and bug snapshot."""
    data = read_marker(path)
    lines = []
    for name, value in data["values"].items():
        lines.append(f"{_check_name(name)}={shlex.quote(str(value))}")
    for name, items in data["lists"].items():
        quoted = " ".join(shlex.quote(str(item)) for item in items)
        lines.append(f"{_check_name(name)}=({quoted})")
    snapshot = data.get("running_bug_snapshot")
    if isinstance(snapshot, dict):
        lines.append(f"_cm_release_bugs_dir={shlex.quote(str(snapshot.get('bugs_dir', '')))}")
        lines.append(f"_CM_RUNNING_BUGS_OK={1 if snapshot.get('ok') else 0}")
        bugs = " ".join(shlex.quote(str(bug)) for bug in snapshot.get("bugs") or [])
        lines.append(f"_CM_RUNNING_BUGS=({bugs})")
    return lines


def campaign_content(path: str | os.PathLike[str]) -> str | None:
    """The campaign file text the marker saved when it was written, or None when there was none."""
    campaign = read_marker(path).get("campaign_spend")
    if not isinstance(campaign, dict) or campaign.get("content") is None:
        return None
    return str(campaign["content"])


def remove_marker(path: str | os.PathLike[str]) -> bool:
    """Delete the marker; True when one was removed, False when there was none."""
    try:
        pathlib.Path(path).unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise MarkerError(f"could not remove the close marker {path}: {exc}") from exc
    return True


def _stranded_entry_fields(
    data: dict[str, Any],
    path: pathlib.Path,
    *,
    kanban_root: str,
    project: str,
    main_branch: str,
    main_sha: str,
    tag_sha: str,
    not_done: list[str],
) -> dict[str, str]:
    """The inbox entry for a close marker whose tag main has moved past.

    The question names only what the marker fixes -- version, tag, marker
    path and the steps not done -- so ``write_entry --once`` matches it for
    every caller that meets the same marker.
    """
    from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command

    version = str(data.get("version") or path.name.removesuffix(MARKER_SUFFIX))
    tag = str(data.get("release_tag") or version)
    finished = [str(step) for step in data["finished_steps"]]
    heads = f"{main_branch}'s head is {main_sha or 'unknown'}, the tag's commit {tag_sha or 'unknown'}"
    return {
        "source": f"rc:{version}",
        "question": (
            f"{version} is tagged {tag}, but its close stopped before these post-tag steps ran: "
            f"{' '.join(not_done)}. {main_branch}'s head is no longer the tag's commit, so no run of the "
            f"release can resume them from the close marker {path}. Finish those steps by hand and remove the marker?"
        ),
        "meanwhile": (
            f"No release step ran and no release state changed: the close marker {path} is left in place, "
            f"now recording this entry, so no later release run or OVERWATCH pass asks again. Steps finished "
            f"before the stop: "
            f"{' '.join(finished) or 'none'}. {heads}."
        ),
        "how_to_answer": (
            "Each step is listed, in run order, in the header of scripts/lib/cm/release_close.sh and described in "
            "docs/cm-release-reference.md; run the ones still needed by hand -- the archive, for example, is "
            f"{installed_script_command(kanban_root, 'archive.sh', '--project', project)}. When the close is "
            f"finished, or should not be, remove the marker: rm {shlex.quote(str(path))}. List this entry with "
            f"`{installed_script_command(kanban_root, 'inbox.sh', '--project', project, 'list')}` and close it "
            "with the same script's close command."
        ),
    }


def report_stranded(
    path: str | os.PathLike[str],
    *,
    kanban_root: str,
    project: str,
    known_steps: list[str],
    main_branch: str,
    main_sha: str = "",
    tag_sha: str = "",
) -> tuple[str, bool, list[str]]:
    """Write the one operator-inbox entry for a marker whose tag main has moved past.

    Returns ``(entry_id, written, not_done)``. A marker that already records
    its report returns that entry id with *written* False and writes
    nothing. Raises MarkerAbsent / MarkerError for a marker that cannot be
    read or updated, and MarkerError when the inbox entry cannot be written.
    """
    path = pathlib.Path(path)
    data = read_marker(path)
    finished = {str(step) for step in data["finished_steps"]}
    not_done = [step for step in known_steps if step not in finished]
    recorded = data.get("stranded_report")
    if isinstance(recorded, dict) and recorded.get("entry_id"):
        return str(recorded["entry_id"]), False, [str(step) for step in recorded.get("not_done") or not_done]
    if not not_done:
        raise MarkerError(f"the close marker {path} lists every post-tag step given as finished; nothing to report")

    # Imported here, not at the top: every other command is a plain marker
    # read or write and should not load the inbox and ops packages.
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.ops.errors import ContractError
    from pgai_agent_kanban.overwatch import inbox as operator_inbox

    fields = _stranded_entry_fields(
        data,
        path,
        kanban_root=kanban_root,
        project=project,
        main_branch=main_branch,
        main_sha=main_sha,
        tag_sha=tag_sha,
        not_done=not_done,
    )
    try:
        entry = operator_inbox.write_entry(OpsContext(kanban_root=kanban_root), project, once=True, **fields)
    except ContractError as exc:
        raise MarkerError(f"the operator inbox entry for the close marker {path} was not written: {exc.message}") from exc
    data["stranded_report"] = {"entry_id": entry.entry_id, "reported_at": _utc_now(), "not_done": not_done}
    _store(path, data)
    return entry.entry_id, True, not_done


def _pairs(items: list[str] | None, option: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep:
            raise MarkerError(f"{option} expects NAME=VALUE, got '{item}'")
        pairs[_check_name(name)] = value
    return pairs


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cm.close_marker",
        description="Read and write a release's close marker (release-state/<version>.closing).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    marker_help = "the marker path, <project root>/release-state/<version>.closing"

    write = sub.add_parser("write", help="start a fresh marker, replacing any earlier one")
    write.add_argument("marker", help=marker_help)
    write.add_argument("--project", required=True, help="the project name")
    write.add_argument("--version", required=True, help="the release version, vX.Y.Z")
    write.add_argument("--tag", required=True, help="the release tag about to be cut")
    write.add_argument("--campaign-file", help="the project's DEFER-LOW-BUGS path; its text is saved")
    write.add_argument("--value", action="append", metavar="NAME=VALUE", help="a saved shell value")
    write.add_argument("--list", action="append", metavar="NAME", help="a saved shell array (may be empty)")
    write.add_argument("--list-item", action="append", metavar="NAME=VALUE", help="one item of a saved array")

    done = sub.add_parser("step-done", help="add a finished post-tag step and merge values")
    done.add_argument("marker", help=marker_help)
    done.add_argument("step", help="the post-tag step name that ended")
    done.add_argument("--value", action="append", metavar="NAME=VALUE", help="a value to save or update")

    snap = sub.add_parser("save-bug-snapshot", help="record Step 13c's running-bug snapshot")
    snap.add_argument("marker", help=marker_help)
    snap.add_argument("--bugs-dir", required=True, help="the bugs directory the snapshot read")
    snap.add_argument("--ok", required=True, choices=("0", "1"), help="1 when the snapshot listing succeeded")
    snap.add_argument("--bug", action="append", metavar="FILE", help="one bug file name at 'running'")

    for name, text in (
        ("finished-steps", "print the finished post-tag steps, one per line"),
        ("shell", "print bash assignments restoring the saved state"),
        ("campaign-content", "print the saved campaign file text (nothing when none was saved)"),
        ("remove", "delete the marker (an absent one is not an error)"),
    ):
        sub.add_parser(name, help=text).add_argument("marker", help=marker_help)

    stranded = sub.add_parser(
        "report-stranded", help="write the one operator-inbox entry for a marker whose tag main has moved past"
    )
    stranded.add_argument("marker", help=marker_help)
    stranded.add_argument("--kanban-root", required=True, help="the kanban root holding the project")
    stranded.add_argument("--project", required=True, help="the project name")
    stranded.add_argument("--main-branch", required=True, help="the prefixed main branch, named in the entry")
    stranded.add_argument("--main-sha", default="", help="main's head commit, named in the entry")
    stranded.add_argument("--tag-sha", default="", help="the release tag's commit, named in the entry")
    stranded.add_argument(
        "--step", action="append", required=True, metavar="STEP", help="one post-tag step name, in run order"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one close-marker command; return the exit code (see the module docstring)."""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "write":
            lists: dict[str, list[str]] = {_check_name(name): [] for name in args.list or []}
            for item in args.list_item or []:
                name, sep, value = item.partition("=")
                if not sep:
                    raise MarkerError(f"--list-item expects NAME=VALUE, got '{item}'")
                lists.setdefault(_check_name(name), []).append(value)
            write_marker(
                args.marker,
                project=args.project,
                version=args.version,
                release_tag=args.tag,
                values=_pairs(args.value, "--value"),
                lists=lists,
                campaign_file=args.campaign_file,
            )
        elif args.command == "step-done":
            mark_step_done(args.marker, args.step, _pairs(args.value, "--value"))
        elif args.command == "save-bug-snapshot":
            save_bug_snapshot(args.marker, args.bugs_dir, args.ok == "1", args.bug or [])
        elif args.command == "finished-steps":
            for step in finished_steps(args.marker):
                print(step)
        elif args.command == "shell":
            for line in shell_assignments(args.marker):
                print(line)
        elif args.command == "campaign-content":
            sys.stdout.write(campaign_content(args.marker) or "")
        elif args.command == "remove":
            remove_marker(args.marker)
        elif args.command == "report-stranded":
            entry_id, written, not_done = report_stranded(
                args.marker,
                kanban_root=args.kanban_root,
                project=args.project,
                known_steps=[_check_step(step) for step in args.step],
                main_branch=args.main_branch,
                main_sha=args.main_sha,
                tag_sha=args.tag_sha,
            )
            print(f"entry_id={entry_id}")
            print(f"written={'yes' if written else 'no'}")
            print(f"not_done={' '.join(not_done)}")
    except MarkerAbsent as exc:
        print(f"close_marker: {exc}", file=sys.stderr)
        return EXIT_ABSENT
    except MarkerError as exc:
        print(f"close_marker: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
