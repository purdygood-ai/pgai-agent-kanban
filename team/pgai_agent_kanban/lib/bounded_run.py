"""
bounded_run.py -- run a child process in its own process group, under a time limit.

The child starts as the leader of a new process group, so everything it
starts that stays in the group -- a stuck ``git``, a background daemon a
script forked -- can be signalled together. When the limit passes, the whole
group is stopped: SIGTERM, then a grace period in which every member may
finish its SIGTERM cleanup and the output drains -- cut short once the group
is empty -- then SIGKILL to whatever is left. The caller always gets an
answer; a hung child never holds it.

The child is over when its own process exits. A process it left behind --
a server started with ``&`` -- is neither waited for nor signalled, even
while it holds the child's output open: once the child exits, what it wrote
is read for at most a second more and the call returns with the child's
exit status. What such a process writes afterwards is discarded by a
detached reader (``cat`` in a session of its own, holding none of the
caller's output) that ends when the process closes the pipe, so a write
cannot kill it with SIGPIPE. A child that finishes inside the limit is
never signalled.

A stop signal that arrives while the child is being started is noted and
handled as soon as the group can be stopped, so the caller's handler for
it still runs and the group is not left behind (see
:class:`_StopSignalsHeld`).

The limit itself comes from configuration. :func:`parse_timeout_seconds`
reads a configured value liberally -- absent or blank means the caller's
default -- and never answers "no limit": a value that is not a positive
whole number falls back to the default with a warning for the caller to
print, so a typo cannot unbound a child.

Usage (import)::

    from pgai_agent_kanban.lib.bounded_run import parse_timeout_seconds, run_in_process_group
    from pgai_agent_kanban.lib.hook_timeout import hook_timeout_default_seconds

    seconds, warning = parse_timeout_seconds(
        raw, hook_timeout_default_seconds(), setting="[release] hook_timeout_seconds", source=path
    )
    done = run_in_process_group(argv, timeout_seconds=seconds, capture_output=True, text=True)
    if done.timed_out:
        ...  # the group was stopped; done.stdout holds the output read so far

Usage (command line, for shell callers)::

    python3 -m pgai_agent_kanban.lib.bounded_run --timeout-seconds 900 -- COMMAND [ARG...]

The command inherits this process's working directory, environment and
standard input. Its output is passed on to this process's standard output
and standard error as it is written (one stream when both name the same
file, as ``2>&1`` makes them), and this process exits when the command's own
process exits, so a process the command left behind holding the output does
not hold a shell pipeline reading it. The exit status is the command's own, 128+N when signal N ended it, 124 when
the limit passed and its group was stopped (as GNU ``timeout`` reports),
126 when it could not be started and 127 when it was not found. A SIGTERM,
SIGHUP or SIGINT to this process stops the command's group before it exits
with 128+N for that signal (143, 129 or 130), whatever disposition this
process inherited for the signal -- an ignored SIGINT included, as a
background job or cron starts it with.

Public API:
    KILL_GRACE_SECONDS
    TIMED_OUT_EXIT
    BoundedRun
    run_in_process_group(argv, *, timeout_seconds, kill_grace_seconds=..., **popen_kwargs) -> BoundedRun
    parse_timeout_seconds(raw, default, *, setting, source) -> tuple[int, Optional[str]]
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import errno
import locale
import os
import re
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

__all__ = [
    "KILL_GRACE_SECONDS",
    "TIMED_OUT_EXIT",
    "BoundedRun",
    "main",
    "parse_timeout_seconds",
    "run_in_process_group",
]

#: Seconds a stopped group gets after SIGTERM before SIGKILL, and the most
#: spent reading what output remains after SIGKILL.
KILL_GRACE_SECONDS = 5.0

#: Seconds between checks, during the grace period, for a group that has emptied,
#: and while the child runs, for the child's own exit.
_GROUP_POLL_SECONDS = 0.05

#: Seconds the output is still read once the child's own process has exited.
#: What the child wrote before exiting is already in the pipe and arrives at
#: once; a process it left behind holding the pipe cannot extend the run past this.
_DRAIN_SECONDS = 1.0

#: Within that time, reading stops as soon as nothing arrives for this long.
_DRAIN_QUIET_SECONDS = 0.1

#: Bytes read from a pipe at a time.
_READ_SIZE = 65536

#: Hands its standard input to a ``cat`` in the background that discards
#: everything until end of file, then exits at once. A shell without job
#: control gives a background command /dev/null as its input, so the pipe is
#: moved to descriptor 3 and named explicitly.
_DISCARD_SCRIPT = "exec 3<&0 </dev/null; cat <&3 3<&- >/dev/null 2>&1 &"

#: Seconds the shell that starts the discarding reader may take before it is
#: given up on; it only starts ``cat`` in the background and exits.
_DISCARD_START_SECONDS = 5.0

#: Attempts at putting one signal's handler back when a signal arriving
#: meanwhile interrupts the call.
_PUT_BACK_ATTEMPTS = 3

#: Exit status of the command line when the limit passed and the group was
#: stopped -- the status GNU ``timeout`` uses, so shell callers test one value.
TIMED_OUT_EXIT = 124

_WHOLE_NUMBER_RE = re.compile(r"^(\d+)$")


@dataclasses.dataclass(frozen=True)
class BoundedRun:
    """What one :func:`run_in_process_group` call returned.

    Attributes:
        returncode:      The child's exit status, or None when it timed out.
        stdout:          Captured standard output (``str`` or ``bytes``, as
                         the Popen arguments asked), or None when not
                         captured: everything read until the child exited
                         (and briefly after), or after a timeout, until the
                         group stopped.
        stderr:          The same for standard error.
        timed_out:       True when the limit passed and the group was stopped.
        timeout_seconds: The limit the child ran under.
    """

    returncode: int | None
    stdout: Any
    stderr: Any
    timed_out: bool
    timeout_seconds: float


def run_in_process_group(
    argv: Sequence[str],
    *,
    timeout_seconds: float,
    kill_grace_seconds: float = KILL_GRACE_SECONDS,
    **popen_kwargs: Any,
) -> BoundedRun:
    """Run *argv* as the leader of a new process group, stopping the group after *timeout_seconds*.

    *popen_kwargs* go to :class:`subprocess.Popen` (``cwd``, ``env``,
    ``stdin``, ``stdout``/``stderr`` or ``capture_output``, ``text``,
    ``encoding``, ``errors``, ``pass_fds``...); ``process_group`` is always 0.
    Captured output is read here and decoded as ``subprocess.run`` would
    decode it. A ``stdin`` pipe is closed at once: nothing is written to it.

    The run is over when the child's own process exits; output a process it
    left behind writes after that is not waited for and is discarded (see the
    module docstring).

    Raises:
        OSError: the child could not be started (missing file, ENOEXEC...),
            exactly as :func:`subprocess.run` raises it.
    """
    if popen_kwargs.pop("capture_output", False):
        popen_kwargs["stdout"] = subprocess.PIPE
        popen_kwargs["stderr"] = subprocess.PIPE
    decode = _pop_text_mode(popen_kwargs)
    held = _StopSignalsHeld()
    proc = held.start(list(argv), process_group=0, **popen_kwargs)
    captured: dict[str, list[bytes]] = {}
    sinks: dict[int, Callable[[bytes], None]] = {}
    try:
        for name in ("stdout", "stderr"):
            stream = getattr(proc, name)
            if stream is not None:
                captured[name] = []
                sinks[stream.fileno()] = captured[name].append
        if proc.stdin is not None:
            proc.stdin.close()
        timed_out = _supervise(proc, _Pipes(sinks), timeout_seconds, kill_grace_seconds, held)
    finally:
        held.put_back()
        _close_pipes(proc)

    def output(name: str) -> Any:
        if name not in captured:
            return None
        data = b"".join(captured[name])
        return decode(data) if decode else data

    return BoundedRun(
        None if timed_out else proc.returncode, output("stdout"), output("stderr"), timed_out, timeout_seconds
    )


def _pop_text_mode(popen_kwargs: dict[str, Any]) -> Callable[[bytes], str] | None:
    """Remove the text-mode arguments from *popen_kwargs*; return the decoder they asked for.

    The pipes are read as bytes either way; None means the caller wants bytes.
    Text mode decodes as Popen's own text streams do: *encoding* (default the
    locale's), *errors* (default ``strict``) and universal newlines.
    """
    text = bool(popen_kwargs.pop("text", None)) | bool(popen_kwargs.pop("universal_newlines", None))
    encoding = popen_kwargs.pop("encoding", None)
    errors = popen_kwargs.pop("errors", None)
    if not (text or encoding or errors):
        return None

    def decode(data: bytes) -> str:
        decoded = data.decode(encoding or locale.getpreferredencoding(False), errors or "strict")
        return decoded.replace("\r\n", "\n").replace("\r", "\n")

    return decode


def _close_pipes(proc: subprocess.Popen[Any]) -> None:
    """Close this side of *proc*'s pipes.

    A pipe still open at the other end has already been handed to a
    discarding reader (:meth:`_Pipes.discard_rest`) when the run ended inside
    its limit; otherwise a process still writing to it gets SIGPIPE.
    """
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


class _Pipes:
    """A child's output pipes, read as data arrives and handed to one sink per pipe."""

    def __init__(self, sinks: dict[int, Callable[[bytes], None]]) -> None:
        self._sinks = dict(sinks)

    def read(self, deadline: float, *, until: Callable[[], bool] | None = None, quiet: float | None = None) -> None:
        """Read every pipe until each reaches end of file or *deadline* (a :func:`time.monotonic` value) passes.

        *until* is asked between reads and ends the reading when it answers
        True. With *quiet*, reading also ends once nothing has arrived for
        that many seconds.
        """
        if not self._sinks:
            return
        with selectors.DefaultSelector() as selector:
            for fd in self._sinks:
                selector.register(fd, selectors.EVENT_READ)
            while self._sinks:
                if until is not None and until():
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                ready = selector.select(min(remaining, quiet if quiet is not None else _GROUP_POLL_SECONDS))
                if not ready and quiet is not None:
                    return
                for key, _events in ready:
                    fd = key.fd
                    try:
                        chunk = os.read(fd, _READ_SIZE)
                    except OSError:
                        chunk = b""
                    if chunk:
                        self._sinks[fd](chunk)
                    else:
                        selector.unregister(fd)
                        del self._sinks[fd]

    def discard_rest(self) -> None:
        """Hand every pipe that has not reached end of file to a reader that discards the rest.

        A process the child left behind still holds such a pipe; once this
        side is closed, its next write would end it with SIGPIPE. Nothing is
        started when every pipe has reached end of file.
        """
        for fd in list(self._sinks):
            _discard_until_eof(fd)
        self._sinks.clear()


def _discard_until_eof(fd: int) -> None:
    """Leave pipe *fd*'s reading end to a detached ``cat`` that discards what arrives until end of file.

    The reader runs in a session of its own, in ``/``, with the pipe as its
    only open file besides /dev/null: it holds none of this process's output,
    so a shell pipeline reading that output does not wait for it, and it
    ends when the last writer closes the pipe. The shell that starts it exits
    at once and is reaped here; the reader is left to init. A reader that
    cannot be started changes nothing about the run.
    """
    try:
        starter = subprocess.Popen(
            ["/bin/sh", "-c", _DISCARD_SCRIPT],
            stdin=fd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd="/",
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return
    try:
        starter.wait(timeout=_DISCARD_START_SECONDS)
    except subprocess.TimeoutExpired:
        starter.kill()
        starter.wait()


class _StopSignalsHeld:
    """Starts the child with the stop signals noted rather than handled; handles them once the group can be stopped.

    A stop signal (:data:`_STOP_SIGNALS`) whose handler is a Python function
    raises -- ``SystemExit`` or ``KeyboardInterrupt`` -- wherever the code is.
    Between the start of the child and the ``try`` of :func:`_supervise`,
    nothing would stop the group on the way out. So while the child starts,
    each such signal gets a handler that only notes it; :meth:`release`, the
    first thing inside that ``try``, puts the caller's handlers back and
    raises each noted signal again, so the caller's handler runs where the
    group is stopped.

    No signal mask is used: the child would inherit it and ignore the
    SIGTERM meant for it. A signal the caller ignores or leaves at its
    default keeps that setting, and outside the main thread, where Python
    refuses to set a handler, nothing is changed.
    """

    def __init__(self) -> None:
        self._saved: dict[int, Any] = {}
        self._noted: list[int] = []

    def start(self, argv: list[str], **popen_kwargs: Any) -> subprocess.Popen[Any]:
        """Start *argv* with the stop signals held; a start that fails puts them back and raises a noted signal."""
        if threading.current_thread() is threading.main_thread():
            for sig in _STOP_SIGNALS:
                if callable(signal.getsignal(sig)):
                    self._saved[sig] = signal.signal(sig, self._note)
        try:
            return subprocess.Popen(argv, **popen_kwargs)
        except BaseException:
            self.release()
            raise

    def _note(self, signum: int, _frame: Any) -> None:
        if signum not in self._noted:
            self._noted.append(signum)

    def put_back(self) -> None:
        """Put the caller's handlers back, every one, even when a signal arriving meanwhile raises.

        The first exception such a signal raised is re-raised once all are
        back. Calling this again does nothing.
        """
        caught: BaseException | None = None
        while self._saved:
            sig, handler = next(iter(self._saved.items()))
            for _attempt in range(_PUT_BACK_ATTEMPTS):
                try:
                    signal.signal(sig, handler)
                    break
                except BaseException as exc:  # a handler already put back raised
                    if caught is None:
                        caught = exc
            self._saved.pop(sig, None)
        if caught is not None:
            raise caught

    def release(self) -> None:
        """Put the caller's handlers back, then raise each signal noted meanwhile, in the order it arrived."""
        self.put_back()
        noted, self._noted = self._noted, []
        for sig in noted:
            signal.raise_signal(sig)


def _supervise(
    proc: subprocess.Popen[Any],
    pipes: _Pipes,
    timeout_seconds: float,
    grace: float,
    held: _StopSignalsHeld,
) -> bool:
    """Read *proc*'s output until its own process exits or the limit passes; True when it timed out.

    *held* holds the stop signals that arrived while *proc* started; they are
    released first, inside the ``try``. Past the limit, or on any exception
    here (an interrupt included), the whole group is stopped
    (:func:`_stop_group`); the exception is re-raised. Once the child has
    exited inside the limit, its remaining output is read for at most
    _DRAIN_SECONDS, a pipe a leftover process still holds goes to a
    discarding reader (:meth:`_Pipes.discard_rest`), and nothing is signalled.
    """
    deadline = time.monotonic() + timeout_seconds
    try:
        held.release()
        pipes.read(deadline, until=lambda: proc.poll() is not None)
        if proc.poll() is None:
            # Every pipe reached end of file (or there are none) while the child runs.
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _stop_group(proc, pipes, grace)
                return True
        pipes.read(time.monotonic() + _DRAIN_SECONDS, quiet=_DRAIN_QUIET_SECONDS)
        pipes.discard_rest()
        return False
    except BaseException:
        # An interrupt in the caller must not leave the group running.
        _stop_group(proc, pipes, grace)
        raise


def _signal_group(pgid: int, sig: int) -> None:
    """Send *sig* to process group *pgid*; an empty group is not an error."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass


def _group_has_members(pgid: int) -> bool:
    """True while process group *pgid* has a member; one owned by another user counts."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for_group_exit(proc: subprocess.Popen[Any], deadline: float) -> bool:
    """Wait until *proc*'s process group is empty or *deadline* passes; True when it emptied.

    *deadline* is a :func:`time.monotonic` value. The leader is reaped as
    soon as it exits, so its zombie is not counted as a member.
    """
    while True:
        proc.poll()
        if not _group_has_members(proc.pid):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_GROUP_POLL_SECONDS, remaining))


def _stop_group(proc: subprocess.Popen[Any], pipes: _Pipes, grace: float) -> None:
    """Stop *proc*'s whole process group and reap *proc*, reading its output meanwhile.

    SIGTERM goes to the group, which then gets *grace* seconds: the output
    drains, and every member -- the leader and anything it started that is
    still in the group -- may finish its SIGTERM cleanup, even after the
    leader has exited. The wait ends early once the group is empty. SIGKILL
    then goes to whatever is left of the group, whether or not the leader
    has exited, so a member that ignored SIGTERM -- one that does not hold
    the output pipes included -- does not outlive the call. A descendant
    that left the group and still holds the pipes cannot hold the call
    either: reading stops after one more grace period.
    """
    deadline = time.monotonic() + grace
    _signal_group(proc.pid, signal.SIGTERM)
    pipes.read(deadline)
    if not _wait_for_group_exit(proc, deadline):
        _signal_group(proc.pid, signal.SIGKILL)
    pipes.read(time.monotonic() + grace)
    proc.wait()


def parse_timeout_seconds(raw: str | None, default: int, *, setting: str, source: str) -> tuple[int, str | None]:
    """Read a configured timeout: a positive whole number of seconds.

    Args:
        raw:     The value as read from the configuration file, or None when
                 the key is absent.
        default: Seconds used when *raw* is absent, blank or unusable.
        setting: The key as an operator would look for it, for the warning
                 (``[release] hook_timeout_seconds``).
        source:  The file *raw* came from, for the warning.

    Returns:
        ``(seconds, warning)``. *warning* is None for a usable value or an
        absent/blank one; for anything else (``0``, a sign, a unit, a word)
        it is one line saying the default is used, for the caller to print.
        Zero is not "no limit": every child stays bounded.
    """
    text = (raw or "").strip()
    if not text:
        return default, None
    match = _WHOLE_NUMBER_RE.match(text)
    if match and int(match.group(1)) > 0:
        return int(match.group(1)), None
    return default, (
        f"WARNING: {setting} = {text!r} in {source} is not a positive whole number of seconds; "
        f"using the default, {default}s."
    )


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.bounded_run",
        description=(
            "Run COMMAND as the leader of a new process group. When the limit passes, the whole "
            "group is stopped -- SIGTERM, then SIGKILL after the grace period -- including any "
            "background process COMMAND started that ignores SIGTERM. A SIGTERM, SIGHUP or SIGINT "
            "to this command stops the group the same way first. COMMAND is over when its own "
            "process exits: a background process it leaves behind is neither waited for nor "
            "stopped, even while it holds COMMAND's output. COMMAND inherits the working "
            "directory, environment and standard input; its output is passed on to this "
            "command's standard output and standard error."
        ),
        epilog=(
            "Exit status: COMMAND's own; 128+N when signal N ended it; 124 when the limit passed "
            "and its group was stopped; 126 when it could not be started; 127 when it was not found; "
            "143, 129 or 130 when SIGTERM, SIGHUP or SIGINT to this command stopped the group. "
            "Example: python3 -m pgai_agent_kanban.lib.bounded_run --timeout-seconds 900 -- sleep 5"
        ),
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        required=True,
        metavar="SECONDS",
        help="the limit COMMAND runs under; must be greater than zero",
    )
    parser.add_argument(
        "--kill-grace-seconds",
        type=float,
        default=KILL_GRACE_SECONDS,
        metavar="SECONDS",
        help=f"seconds between SIGTERM and SIGKILL once the limit passes (default {KILL_GRACE_SECONDS:g})",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        metavar="-- COMMAND [ARG...]",
        help="the command to run and its arguments, after --; required",
    )
    return parser


#: Signals that end the command line by stopping the command's group first.
#: SIGINT is listed too: Python raises KeyboardInterrupt for it only when it
#: was not ignored at start-up, and a background job, cron or a wake starts
#: this process with SIGINT ignored.
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def _stop_on_signal(signum: int, _frame: Any) -> None:
    """Turn a SIGTERM, SIGHUP or SIGINT into an exit that stops the command's group on the way out."""
    signal.signal(signum, signal.SIG_IGN)  # a second signal must not cut the stop short
    raise SystemExit(128 + signum)


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: run one command under a limit; return the exit status to use."""
    parser = _cli_parser()
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("no COMMAND given; example: --timeout-seconds 900 -- sleep 5")
    if args.timeout_seconds <= 0 or args.kill_grace_seconds < 0:
        parser.error("--timeout-seconds must be greater than zero and --kill-grace-seconds not negative")
    for stop_signal in _STOP_SIGNALS:
        signal.signal(stop_signal, _stop_on_signal)
    try:
        proc, timed_out = _run_forwarding(command, args.timeout_seconds, args.kill_grace_seconds)
    except OSError as exc:
        print(f"bounded_run: cannot run {command[0]}: {exc.strerror}", file=sys.stderr)
        return 127 if exc.errno == errno.ENOENT else 126
    if timed_out:
        return TIMED_OUT_EXIT
    code = proc.returncode
    return 128 - code if code is not None and code < 0 else int(code or 0)


def _run_forwarding(command: list[str], timeout_seconds: float, grace: float) -> tuple[subprocess.Popen[Any], bool]:
    """Run *command* under the limit, passing its output on to this process's own; return it and whether it timed out.

    The command writes into pipes this process reads, so it is this process,
    not the command, that holds the caller's output: when the command's own
    process exits, this one exits too and a reader of its output sees end of
    file, whatever a process the command left behind still holds. When
    standard output and standard error are the same file the command gets
    one pipe for both, keeping their order. When either is closed, the
    command inherits both and nothing is passed on.
    """
    held = _StopSignalsHeld()
    try:
        merged = os.path.samestat(os.fstat(1), os.fstat(2))
    except OSError:
        proc = held.start(command, process_group=0)
        try:
            return proc, _supervise(proc, _Pipes({}), timeout_seconds, grace, held)
        finally:
            held.put_back()
    proc = held.start(
        command,
        process_group=0,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merged else subprocess.PIPE,
    )
    try:
        sinks = {proc.stdout.fileno(): _forward_to(1)}
        if proc.stderr is not None:
            sinks[proc.stderr.fileno()] = _forward_to(2)
        return proc, _supervise(proc, _Pipes(sinks), timeout_seconds, grace, held)
    finally:
        held.put_back()
        _close_pipes(proc)


def _forward_to(fd: int) -> Callable[[bytes], None]:
    """A sink that writes each chunk to *fd*; once nothing reads *fd* any more, the rest is dropped."""
    reader_gone = False

    def write(chunk: bytes) -> None:
        nonlocal reader_gone
        view = memoryview(chunk)
        while view and not reader_gone:
            try:
                view = view[os.write(fd, view) :]
            except OSError:
                reader_gone = True

    return write


if __name__ == "__main__":
    sys.exit(main())
