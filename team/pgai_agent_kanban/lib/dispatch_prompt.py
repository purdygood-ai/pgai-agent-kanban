"""
dispatch_prompt.py -- the prompt files a dispatch hands to its role agent.

A dispatch's prompt (the body) is written to files the role agent reads
itself, instead of travelling through argv. This module owns those files,
the hand-over text the wrapper session is given in their place, the
session ids each provider call carries, and the stack file that carries a
role's instruction stack in one file.

Prompt files
------------
``<DIR>/dispatch-prompt.md``, then ``dispatch-prompt.2.md``,
``dispatch-prompt.3.md`` and so on, as needed. The body is split at line
ends (``\\n``) into parts of at most ``PART_MAX_BYTES`` bytes and
``PART_MAX_LINES`` lines, so each part fits one call of the CLI's Read
tool. A single line longer than ``PART_MAX_BYTES`` is split at a UTF-8
character boundary. Joined in order, the parts are byte-identical to the
body; an empty body gives one empty ``dispatch-prompt.md``.

Each part replaces its file atomically (``lib/atomic_write``), and parts
left by an earlier, longer write are removed, so the folder holds exactly
the parts of the latest body. When any part cannot be written, every
prompt file in DIR is removed (as far as the folder allows) and nothing
is left half-written for a reader to pick up.

Session ids file
----------------
``<DIR>/dispatch-sessions.txt`` has one ``<session id><TAB><start time>``
line per provider call. A Claude call's line names the id it was started
with. A Codex call's line is written with an empty id before launch, and
``fill_session_id`` puts the id the call's stream reported on it once the
call ends, or ``UNKNOWN_SESSION_ID`` when the stream named none. An empty id
(a call that has not finished, or was killed first) and ``unknown`` both
mean the file does not know the call's session; ``parse_session_line``
reads either as an empty id.

Stack file
----------
``OUT`` holds each named file's contents in the order given, each preceded
by a line ``# File: <absolute path>`` (a relative path is recorded as its
absolute path). A file whose contents do not end in ``\\n`` gets one added,
so the next header starts its own line. OUT is replaced atomically; when a
file cannot be read or OUT cannot be written, OUT is removed (as far as its
folder allows), so no partial or stale stack file is left behind.

Usage:
    python3 -m pgai_agent_kanban.lib.dispatch_prompt write DIR < body
    python3 -m pgai_agent_kanban.lib.dispatch_prompt handover ROLE TASK_ID STATUS_FILE FILE [FILE ...]
    python3 -m pgai_agent_kanban.lib.dispatch_prompt session-id
    python3 -m pgai_agent_kanban.lib.dispatch_prompt stack OUT FILE [FILE ...]
    python3 team/pgai_agent_kanban/lib/dispatch_prompt.py --help

Verbs:
  write       Read the body on stdin and write it to DIR's prompt files.
              Prints one ``part <path>`` line per part (absolute paths, in
              order), then ``bytes <N>`` and ``sha256 <hex>`` of the whole
              body, and exits 0. When DIR cannot be written, prints
              ``dispatch_prompt write: cannot write prompt files in <DIR>:
              <error>`` on stderr, leaves no prompt file behind and exits 1.
  handover    Print the hand-over text naming ROLE, TASK_ID, every FILE in
              the order given and STATUS_FILE, as one line; exit 0.
  session-id  Print a fresh random (version 4) UUID; exit 0.
  stack       Write the stack file OUT from every FILE in the order given.
              Prints ``stack <path>`` (OUT's absolute path), then ``bytes
              <N>`` and ``sha256 <hex>`` of what was written, and exits 0.
              When a FILE cannot be read, prints ``dispatch_prompt stack:
              cannot read <FILE>: <error>`` on stderr; when OUT cannot be
              written, ``dispatch_prompt stack: cannot write <OUT>:
              <error>``; either way OUT is left absent and the exit is 1.

``--help`` (on its own or after a verb) prints usage and exits 0.

Public API:
    PART_MAX_BYTES, PART_MAX_LINES
    PromptFiles
    part_file_name(index) -> str
    split_body(body, max_bytes=PART_MAX_BYTES, max_lines=PART_MAX_LINES) -> list[bytes]
    write_prompt_files(directory, body) -> PromptFiles
    handover_text(role, task_id, status_file, files) -> str
    new_session_id() -> str
    UNKNOWN_SESSION_ID
    parse_session_line(line) -> tuple[str, str]
    fill_session_id(sessions_file, started, session_id) -> bool
    StackFile
    stack_text(files) -> bytes
    write_stack_file(out, files) -> StackFile
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import os
import pathlib
import re
import sys
import uuid

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the import below resolves from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402

__all__ = [
    "PART_MAX_BYTES",
    "PART_MAX_LINES",
    "PromptFiles",
    "StackFile",
    "StackFileError",
    "UNKNOWN_SESSION_ID",
    "fill_session_id",
    "handover_text",
    "main",
    "new_session_id",
    "parse_session_line",
    "part_file_name",
    "split_body",
    "stack_text",
    "write_prompt_files",
    "write_stack_file",
]

#: Largest prompt file part, in bytes. Well inside the CLI Read tool's
#: per-call byte and token limits.
PART_MAX_BYTES = 40_000

#: Most lines in one prompt file part. Inside the Read tool's default of
#: 2,000 lines per call.
PART_MAX_LINES = 1_500

_PART_STEM = "dispatch-prompt"
_PART_SUFFIX = ".md"
_PART_NAME_RE = re.compile(r"^dispatch-prompt(?:\.(\d+))?\.md$")
_SCRATCH_PREFIX = ".dispatch_prompt_tmp_"
_STACK_HEADER = "# File: {path}\n"

# The hand-over text given to the wrapper session in place of the body.
# {reads} is "<file 1>[, then <file 2> ...]".
_HANDOVER_TEMPLATE = (
    "Use the {role} subagent for kanban task {task_id}. "
    'Give it exactly this prompt and nothing else: "Read {reads} in full, in order, and follow it." '
    "Do not read those files or do the task yourself. "
    "If the subagent stops on a provider error before {status_file} shows DONE, BLOCKED or WONT-DO, "
    "start it once more with the same prompt. "
    "When it returns, reply with its last message only."
)


@dataclasses.dataclass(frozen=True)
class PromptFiles:
    """What ``write_prompt_files`` wrote: the parts' absolute paths in
    order, and the whole body's length in bytes and sha256 hex digest."""

    paths: list[str]
    byte_count: int
    sha256: str


def part_file_name(index: int) -> str:
    """Return the file name of part *index* (1-based):
    ``dispatch-prompt.md`` for 1, ``dispatch-prompt.<index>.md`` after it."""
    if index < 1:
        raise ValueError(f"part index starts at 1, got {index}")
    if index == 1:
        return f"{_PART_STEM}{_PART_SUFFIX}"
    return f"{_PART_STEM}.{index}{_PART_SUFFIX}"


def _utf8_cut(data: bytes, start: int, limit: int) -> int:
    """Return an end offset in (start, start + limit] that does not fall
    inside a UTF-8 multi-byte character, stepping back over continuation
    bytes. Bytes that are not UTF-8 at all fall back to the plain limit."""
    end = start + limit
    if end >= len(data):
        return len(data)
    cut = end
    while cut > start and (data[cut] & 0xC0) == 0x80:
        cut -= 1
    return cut if cut > start else end


def split_body(body: bytes, max_bytes: int = PART_MAX_BYTES, max_lines: int = PART_MAX_LINES) -> list[bytes]:
    """Split *body* into prompt file parts; see the module docstring.

    Parts break only after a ``\\n``, except inside a line longer than
    *max_bytes*, which is cut into pieces of at most *max_bytes* at UTF-8
    character boundaries; the piece holding that line's end may share its
    part with the lines that follow. ``b"".join(result) == body`` always
    holds, and an empty *body* gives ``[b""]``.
    """
    if max_bytes < 4 or max_lines < 1:
        raise ValueError(f"max_bytes must be at least 4 and max_lines at least 1, got {max_bytes}, {max_lines}")
    parts: list[bytes] = []
    current: list[bytes] = []
    current_bytes = 0
    current_lines = 0

    def flush() -> None:
        nonlocal current, current_bytes, current_lines
        if current:
            parts.append(b"".join(current))
        current, current_bytes, current_lines = [], 0, 0

    pos = 0
    while pos < len(body):
        newline = body.find(b"\n", pos)
        line_end = len(body) if newline < 0 else newline + 1
        line = body[pos:line_end]
        pos = line_end
        if len(line) > max_bytes:
            flush()
            start = 0
            while len(line) - start > max_bytes:
                cut = _utf8_cut(line, start, max_bytes)
                parts.append(line[start:cut])
                start = cut
            line = line[start:]
        if current and (current_bytes + len(line) > max_bytes or current_lines + 1 > max_lines):
            flush()
        current.append(line)
        current_bytes += len(line)
        current_lines += 1
    flush()
    return parts or [b""]


def _existing_part_paths(directory: str) -> list[str]:
    """Return the paths of every prompt file part present in *directory*."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [os.path.join(directory, name) for name in sorted(names) if _PART_NAME_RE.match(name)]


def _remove_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def write_prompt_files(directory: str | os.PathLike[str], body: bytes) -> PromptFiles:
    """Write *body* to *directory*'s prompt files and remove leftover parts.

    *directory* must already exist. Each part is replaced atomically;
    afterwards the folder holds exactly this body's parts.

    Raises:
        OSError: a part could not be written or a leftover part could not
            be removed. Every prompt file in *directory* has been removed
            as far as the folder allows.
    """
    folder = os.path.abspath(os.fspath(directory))
    parts = split_body(body)
    paths = [os.path.join(folder, part_file_name(i)) for i in range(1, len(parts) + 1)]
    try:
        for path, part in zip(paths, parts, strict=True):
            # Latin-1 maps every byte to one character and back, so the part's
            # bytes reach the file unchanged through the text-mode writer.
            atomic_write(path, part.decode("latin-1"), prefix=_SCRATCH_PREFIX, encoding="latin-1")
        for path in _existing_part_paths(folder):
            if path not in paths:
                os.unlink(path)
    except OSError:
        for path in _existing_part_paths(folder):
            _remove_quietly(path)
        raise
    return PromptFiles(paths=paths, byte_count=len(body), sha256=hashlib.sha256(body).hexdigest())


def handover_text(role: str, task_id: str, status_file: str, files: list[str]) -> str:
    """Return the hand-over text (one line, no trailing newline).

    *files* are named in the order given: ``Read <file 1> in full, ...`` for
    one file, ``Read <file 1>, then <file 2>, then <file 3> in full, ...``
    for more.
    """
    if not files:
        raise ValueError("the hand-over names at least one prompt file")
    reads = files[0] + "".join(f", then {name}" for name in files[1:])
    return _HANDOVER_TEMPLATE.format(role=role, task_id=task_id, reads=reads, status_file=status_file)


def new_session_id() -> str:
    """Return a fresh random (version 4) UUID in its canonical text form."""
    return str(uuid.uuid4())


#: The id a session ids file line carries for a call that ended without its
#: provider naming the session (a codex stream with no ``thread.started``
#: event). Readers take it as an empty id (``parse_session_line``).
UNKNOWN_SESSION_ID = "unknown"


def parse_session_line(line: str) -> tuple[str, str]:
    """Return a session ids file line's ``(session id, start time)``, each
    stripped. A line without a tab is an id alone; ``UNKNOWN_SESSION_ID``
    reads as an empty id."""
    session_id, _tab, started = line.partition("\t")
    session_id = session_id.strip()
    if session_id == UNKNOWN_SESSION_ID:
        session_id = ""
    return session_id, started.strip()


def fill_session_id(sessions_file: str | os.PathLike[str], started: str, session_id: str) -> bool:
    """Put *session_id* on the call line of *sessions_file* written with an
    empty id and start time *started*: the last such line, when more than
    one matches. A blank *session_id*, or one holding a tab or line break,
    is written as ``UNKNOWN_SESSION_ID``. The file is replaced atomically.

    Returns False, changing nothing, when no line matches. Raises OSError
    when the file cannot be read or written.
    """
    session_id = session_id.strip()
    if not session_id or any(ch in session_id for ch in "\t\r\n"):
        session_id = UNKNOWN_SESSION_ID
    path = pathlib.Path(sessions_file)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    for index in range(len(lines) - 1, -1, -1):
        line_id, _tab, line_started = lines[index].rstrip("\r\n").partition("\t")
        if not line_id.strip() and line_started.strip() == started.strip():
            lines[index] = f"{session_id}\t{line_started.strip()}\n"
            atomic_write(path, "".join(lines), prefix=_SCRATCH_PREFIX)
            return True
    return False


@dataclasses.dataclass(frozen=True)
class StackFile:
    """What ``write_stack_file`` wrote: OUT's absolute path, the absolute
    paths of the files it holds in order, and its length in bytes and
    sha256 hex digest."""

    path: str
    files: list[str]
    byte_count: int
    sha256: str


class StackFileError(OSError):
    """A stack file could not be built: *path* (absolute) could not be read
    (``action == "read"``) or written (``action == "write"``)."""

    def __init__(self, action: str, path: str, cause: OSError) -> None:
        super().__init__(cause.errno, cause.strerror or str(cause))
        self.action = action
        self.path = path
        self.cause = cause

    def __str__(self) -> str:
        return f"cannot {self.action} {self.path}: {self.cause}"


def stack_text(files: list[str]) -> bytes:
    """Return the stack file's bytes for *files*; see the module docstring.

    Raises:
        StackFileError: a file could not be read (``action == "read"``).
    """
    chunks: list[bytes] = []
    for name in files:
        path = os.path.abspath(name)
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise StackFileError("read", path, exc) from exc
        chunks.append(_STACK_HEADER.format(path=path).encode("utf-8"))
        chunks.append(data)
        if data and not data.endswith(b"\n"):
            chunks.append(b"\n")
    return b"".join(chunks)


def write_stack_file(out: str | os.PathLike[str], files: list[str]) -> StackFile:
    """Write the stack file *out* from *files*, in order, atomically.

    OUT's folder must already exist.

    Raises:
        StackFileError: a file could not be read or *out* could not be
            written. *out* has been removed as far as its folder allows.
    """
    out_path = os.path.abspath(os.fspath(out))
    try:
        body = stack_text(files)
        try:
            # Latin-1 maps every byte to one character and back, so the files'
            # bytes reach OUT unchanged through the text-mode writer.
            atomic_write(out_path, body.decode("latin-1"), prefix=_SCRATCH_PREFIX, encoding="latin-1")
        except OSError as exc:
            raise StackFileError("write", out_path, exc) from exc
    except StackFileError:
        _remove_quietly(out_path)
        raise
    return StackFile(
        path=out_path,
        files=[os.path.abspath(name) for name in files],
        byte_count=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
    )


def _cmd_write(args: argparse.Namespace) -> int:
    body = sys.stdin.buffer.read()
    try:
        written = write_prompt_files(args.dir, body)
    except OSError as exc:
        print(f"dispatch_prompt write: cannot write prompt files in {args.dir}: {exc}", file=sys.stderr)
        return 1
    for path in written.paths:
        print(f"part {path}")
    print(f"bytes {written.byte_count}")
    print(f"sha256 {written.sha256}")
    return 0


def _cmd_handover(args: argparse.Namespace) -> int:
    print(handover_text(args.role, args.task_id, args.status_file, args.files))
    return 0


def _cmd_session_id(_args: argparse.Namespace) -> int:
    print(new_session_id())
    return 0


def _cmd_stack(args: argparse.Namespace) -> int:
    try:
        written = write_stack_file(args.out, args.files)
    except StackFileError as exc:
        print(f"dispatch_prompt stack: {exc}", file=sys.stderr)
        return 1
    print(f"stack {written.path}")
    print(f"bytes {written.byte_count}")
    print(f"sha256 {written.sha256}")
    return 0


def _one_line(value: str) -> str:
    """argparse type: a non-empty value with no line break or other control
    character, so the hand-over and each stack file header stay one
    well-formed line."""
    if not value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise argparse.ArgumentTypeError(f"expected a non-empty value with no control characters, got {value!r}")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.dispatch_prompt",
        description=(
            "Write a dispatch's prompt files, print the hand-over text that points the role agent at them, "
            "print a fresh session id, or write a stack file."
        ),
    )
    verbs = parser.add_subparsers(dest="verb", metavar="VERB")
    verbs.required = True

    write = verbs.add_parser(
        "write",
        help="Write the body on stdin to DIR's prompt files.",
        description=(
            f"Read the body on stdin and write it to DIR/dispatch-prompt.md, dispatch-prompt.2.md, ... in parts of "
            f"at most {PART_MAX_BYTES} bytes and {PART_MAX_LINES} lines, split at line ends; leftover parts of an "
            "earlier write are removed. Prints 'part <path>' per part, then 'bytes <N>' and 'sha256 <hex>'. "
            "Exit 1, naming DIR and the error on stderr and leaving no prompt file, when DIR cannot be written."
        ),
    )
    write.add_argument("dir", metavar="DIR", help="Existing folder for the prompt files, e.g. <task dir>/logs.")
    write.set_defaults(func=_cmd_write)

    handover = verbs.add_parser(
        "handover",
        help="Print the hand-over text for the wrapper session.",
        description="Print the hand-over text naming ROLE, TASK_ID, every FILE in order and STATUS_FILE.",
    )
    handover.add_argument("role", metavar="ROLE", type=_one_line, help="Subagent name, e.g. coder.")
    handover.add_argument("task_id", metavar="TASK_ID", type=_one_line, help="The kanban task id.")
    handover.add_argument("status_file", metavar="STATUS_FILE", type=_one_line, help="The task's status.md path.")
    handover.add_argument(
        "files", metavar="FILE", nargs="+", type=_one_line, help="Prompt file paths, in reading order."
    )
    handover.set_defaults(func=_cmd_handover)

    session_id = verbs.add_parser(
        "session-id",
        help="Print a fresh version 4 UUID.",
        description="Print a fresh random (version 4) UUID for a provider call's --session-id.",
    )
    session_id.set_defaults(func=_cmd_session_id)

    stack = verbs.add_parser(
        "stack",
        help="Write the stack file OUT from every FILE in order.",
        description=(
            "Write OUT with each FILE's contents in the order given, each preceded by a line "
            "'# File: <absolute path>'; a file not ending in a newline gets one. OUT is replaced atomically. "
            "Prints 'stack <path>', then 'bytes <N>' and 'sha256 <hex>'. Exit 1, naming the path and the error "
            "on stderr and leaving no OUT, when a FILE cannot be read or OUT cannot be written."
        ),
    )
    stack.add_argument(
        "out", metavar="OUT", type=_one_line, help="The stack file to write, e.g. <task dir>/logs/governance-stack.md."
    )
    stack.add_argument("files", metavar="FILE", nargs="+", type=_one_line, help="Files to include, in order.")
    stack.set_defaults(func=_cmd_stack)

    return parser


main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
