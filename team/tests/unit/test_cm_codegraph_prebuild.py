"""
test_cm_codegraph_prebuild.py
=============================
The open-rc stage that builds the dev tree's code graph at the RC base commit:

  team/scripts/lib/cm/codegraph_prebuild.sh   (cm_prebuild_codegraph)
  team/scripts/cm/open-rc.sh                  (Step 10a, once the RC is open)

Behaviors locked in:

  1. open-rc against a fixture project whose dev tree holds Python and bash
     leaves a built cache for the dev tree root whose recorded commit is the
     commit the RC branch was cut from, prints one
     `[cm-open-rc] codegraph: <state> root=<dev tree> build=<n>s` line, and
     otherwise opens the RC exactly as a run with no code-graph stage does:
     the same exit status, stdout and stderr apart from that line, the same
     release-state.md fields, and the same branches.
  2. A build that fails prints exactly one codegraph line naming the
     failure; open-rc exits 0 and writes release-state.md as always.
  3. A build that sleeps past `dispatch_build_seconds = 1` prints one line
     containing `build exceeded 1 s`, and the RC opens.
  4. `git status --porcelain` in the dev tree is the same before and after
     open-rc, an untracked file included.
  5. A Ctrl-C (SIGINT), a SIGTERM or a SIGHUP to the process group while the
     graph is building, after the RC is open, keeps the RC: open-rc exits
     130, 143 or 129, no rollback runs, the branch, release-state.md and the
     per-RC record stay, and one stderr line says nothing was rolled back.
     So does a stage that exits non-zero after the open.
  6. When the graph module cannot run at all, the step prints one line
     saying the graph call failed and the caller keeps running.
  7. The same three signals sent before the RC is open, while the
     measured-pace stage holds open-rc between creating the rc branch and
     finishing the open, take the rollback: open-rc exits 130, 143 or 129
     with "attempting rollback" on stderr, the rc branch is deleted, the dev
     tree is back on main, release-state.md holds its exact pre-run bytes,
     final newline included, and no per-RC record is left. So does a
     measured-pace stage that returns non-zero there, with stderr on a pipe
     or closed (2>&-), and so does a closed terminal: open-rc on a
     pseudo-terminal as its controlling terminal, whose master is then
     closed, exits 129 having rolled the open back, its messages to the
     dead terminal lost. With stderr closed, a failure after the open still
     keeps the RC and exits non-zero. The same holds later, after the per-RC
     record is written and before the open: a switch back to main that fails
     there, or any of the three signals arriving there, rolls the open back
     and removes the record the run wrote, a stale in_progress record it
     overwrote included, and so does a record write that fails and leaves an
     empty or partial file. A cancelled record the run archived to
     release-state/history/ stays there and the slot is left empty; a record
     in the slot that a run failing before the write never reached is left
     byte for byte.
  8. A cancelled record in the slot is archived before the new record is
     written. With release-state/history/ working, it moves there as
     <version>-cancelled-*.json and the fresh in_progress record fills the
     slot. With history/ unusable, open-rc refuses the open before the write:
     it exits non-zero with the dual-channel refusal
     cm-open-rc.cancelled-record-not-archived, whose message ends
     "Needs Human: yes", the rollback deletes the rc branch and restores
     release-state.md, and the cancelled record stays in its slot byte for
     byte. A run armed to fail in the record window never reaches it and
     rolls back the same way.

open-rc runs from a copy of this tree's scripts/ and pgai_agent_kanban/
inside a throwaway kanban root, so each failing or sleeping build replaces
builder.refresh in that copy (appended to the copied builder.py), "no
code-graph stage" replaces the copy's codegraph_prebuild.sh with a function
that does nothing, and a run held or failed before the open replaces the
copy's measured_pace_refresh.sh with a stage that waits on a sleep or
returns non-zero. A run failed or held once the per-RC record is written
installs a one-shot post-checkout hook in the dev tree that fails or holds
the switch back to main, and a failing record write is appended to the
copy's write_rc_state.py; an unusable history/ is a regular file where the
directory belongs; the production files are unchanged. Every path is under
pytest's tmp_path, every environment is rebuilt with build_scrubbed_env
(the kanban-root variables set together, the pre-resolved exports absent),
push_to_remote = false keeps every run off any remote, and each subprocess
runs in its own session, killed whole on timeout. open-rc starts with SIGINT,
SIGTERM and SIGHUP at their default dispositions, as a terminal starts it,
whatever the runner inherited. Once a marker file shows open-rc has reached
the stage under test, every signal is sent to the process group, and a
hangup is made by closing the pseudo-terminal's master.
"""

from __future__ import annotations

import os
import pathlib
import re
import select
import shutil
import signal
import subprocess
import sys
import time

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_FIXTURE_TREE = _TEAM_DIR / "tests" / "fixtures" / "codegraph" / "pybash"
_STEP_LIB = _TEAM_DIR / "scripts" / "lib" / "cm" / "codegraph_prebuild.sh"

_PROJECT = "graph-prebuild-fixture"
_VERSION = "v0.1.0"
_RC_BRANCH = f"rc/{_VERSION}"
_TASK_ID = "CM-20260101-001-open-rc-0-1-0"
_TIMEOUT_SECONDS = 120
_SLEEP_SECONDS = 60
_LINE_RE = re.compile(
    r"^\[cm-open-rc\] codegraph: (?P<state>.+?) root=(?P<root>\S+) build=(?P<seconds>\d+(?:\.\d+)?)s$"
)
_UNTRACKED = "operator-scratch.txt"

_FAILING_BUILD = """

# --- test fixture: a build that fails ---
def refresh(*_args, **_kwargs):
    raise RuntimeError("fixture build failure")
"""

_SLEEPING_BUILD = f"""

# --- test fixture: a build that runs past the time box ---
def refresh(*_args, **_kwargs):
    import os as _os
    import time as _time

    _marker = _os.environ.get("CODEGRAPH_PREBUILD_TEST_MARKER")
    if _marker:
        open(_marker, "w").close()
    _time.sleep({_SLEEP_SECONDS})
"""

# Exec argv[1:] with SIGINT, SIGTERM and SIGHUP at their default dispositions.
# A runner started as a background job of a non-interactive shell
# (run-gated-suites.sh starts each suite that way) inherits SIGINT ignored, a
# runner under nohup inherits SIGHUP ignored, exec keeps an ignored signal
# ignored, and bash can then neither trap nor act on it. Started on a terminal
# (stdin a tty, in a new session), it first makes that terminal the session's
# controlling terminal, as a login shell's terminal is, so closing the
# terminal hangs the session up.
_DEFAULT_SIGNALS_LAUNCHER = (
    "import os, signal, sys\n"
    "for _sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n"
    "    signal.signal(_sig, signal.SIG_DFL)\n"
    "if os.isatty(0):\n"
    "    import fcntl, termios\n"
    "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "os.execvp(sys.argv[1], sys.argv[1:])\n"
)

# Run argv[1:] with stderr closed, as `open-rc.sh 2>&-` does.
_STDERR_CLOSED = ["bash", "-c", 'exec 2>&- && exec "$@"', "stderr-closed"]

# The status open-rc exits with when each signal stops it (128 + the signal number).
_SIGNAL_EXITS = {signal.SIGINT: 130, signal.SIGTERM: 143, signal.SIGHUP: 129}
_STOP_SIGNALS = pytest.mark.parametrize("sig", list(_SIGNAL_EXITS), ids=lambda sig: sig.name)

# A measured-pace stage that holds open-rc after the rc branch is created and before the RC is open.
# It waits on a background sleep: a hangup signals only the session leader, and bash runs a trap
# at once from `wait`, but only after the foreground command returns.
_HOLDING_MEASURED_PACE = f"""#!/usr/bin/env bash
# test fixture: a measured-pace stage that sleeps
cm_refresh_measured_pace_docs() {{ : > "$PREOPEN_MARKER"; sleep {_SLEEP_SECONDS} & wait $!; return 0; }}
"""

# The status open-rc exits with when a step fails, whatever status that step returned.
_FAILED_STEP_EXIT = 1

# The status the failing measured-pace stage returns; open-rc's `set -e` stops on it and exits _FAILED_STEP_EXIT.
_PREOPEN_FAILURE_EXIT = 4
_FAILING_MEASURED_PACE = f"""#!/usr/bin/env bash
# test fixture: a measured-pace stage that fails
cm_refresh_measured_pace_docs() {{ return {_PREOPEN_FAILURE_EXIT}; }}
"""

# A one-shot post-checkout hook for the dev tree. It acts on the first switch back to main once the rc branch
# and an in_progress per-RC record both exist -- after the record is written and before the RC is open -- and on
# no other checkout, the rollback's own included, even when a cancelled record the run never replaced is left in
# the slot.
_RECORD_WINDOW_HOOK = """#!/bin/sh
[ "$(git branch --show-current)" = main ] || exit 0
git rev-parse --verify --quiet "refs/heads/{rc_branch}" >/dev/null || exit 0
grep -q '"outcome": *"in_progress"' "{record}" 2>/dev/null || exit 0
[ -e "{fired}" ] && exit 0
: > "{fired}"
{action}
"""
# The hook holds the switch on a FIFO nobody writes: blocked in the foreground opening it, the hook dies on the
# signal the test sends, and leaves no background job behind to hold open-rc's output pipes after the run ends.
_RECORD_WINDOW_HOLD = ': > "$PREOPEN_MARKER"; read -r _ < "$RECORD_WINDOW_FIFO"; exit 0'
_RECORD_WINDOW_FAILURE = "exit 7"

# The status a failing per-RC record write exits with; open-rc's `set -e` stops on it and exits _FAILED_STEP_EXIT.
_RECORD_WRITE_FAILURE_EXIT = 5
_FAILING_RECORD_WRITE = """

# --- test fixture: a per-RC record write that fails part-way ---
def write_open_with_attempt(*_args, **_kwargs):
    sys.stdout.write({partial!r})
    sys.stdout.flush()
    sys.exit({status})


"""


def _record_text(outcome: str, closed_at: str | None) -> str:
    """A per-RC record for _VERSION with *outcome*, as an earlier run would have left it in the slot."""
    closed = f'"{closed_at}"' if closed_at else "null"
    return (
        f'{{\n  "attempt": 1,\n  "cargo": [],\n  "closed_at": {closed},\n  "family_key": null,\n'
        f'  "opened_at": "2026-01-01T00:00:00Z",\n  "outcome": "{outcome}",\n  "rc": "{_VERSION}"\n}}\n'
    )


# A cancelled record from an earlier attempt of a bundle family, as a cancel that could not archive it leaves it.
_CANCELLED_FAMILY_RECORD = (
    '{\n  "attempt": 2,\n  "cargo": [],\n  "closed_at": "2026-01-02T00:00:00Z",\n  "family_key": "family-x",\n'
    f'  "opened_at": "2026-01-01T00:00:00Z",\n  "outcome": "cancelled",\n  "rc": "{_VERSION}"\n}}\n'
)

# What stands where release-state/history/ belongs when the archive cannot use it.
_HISTORY_AS_FILE = "not a directory\n"
_ARCHIVE_REFUSAL_KEY = "cm-open-rc.cancelled-record-not-archived"

_NO_STAGE = """#!/usr/bin/env bash
# test fixture: open-rc with no code-graph stage
cm_prebuild_codegraph() { return 0; }
"""


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Every test here drives a real scratch git repository."""
    require_binary("git", label="cm-codegraph-prebuild")


def _git(repo: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=60)
    return done.stdout


class _Sandbox:
    """A throwaway kanban root holding a copy of this tree, one fixture project and its git dev tree."""

    def __init__(self, base: pathlib.Path, *, box_seconds: int | None = None, build_patch: str = "") -> None:
        base.mkdir(parents=True, exist_ok=True)
        self.base = base
        self.root = base / "kanban_root"
        self.repo = base / "dev_tree"
        self.home = base / "home"
        self.proj = self.root / "projects" / _PROJECT
        for path in (self.home, self.root / "logs", self.root / "locks", self.root / "tmp"):
            path.mkdir(parents=True)
        self._init_dev_tree()
        self._write_config(box_seconds)
        for tree in ("scripts", "pgai_agent_kanban"):
            shutil.copytree(_TEAM_DIR / tree, self.root / tree, ignore=shutil.ignore_patterns("__pycache__"))
        if build_patch:
            with (self.root / "pgai_agent_kanban" / "codegraph" / "builder.py").open("a", encoding="utf-8") as fh:
                fh.write(build_patch)

    def _init_dev_tree(self) -> None:
        shutil.copytree(_FIXTURE_TREE, self.repo)
        _git(self.repo.parent, "init", "-q", "--initial-branch=main", str(self.repo))
        _git(self.repo, "config", "--local", "user.email", "test@pgai.local")
        _git(self.repo, "config", "--local", "user.name", "PGAI Test")
        _git(self.repo, "config", "--local", "commit.gpgsign", "false")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Initial commit")
        # An operator's untracked file, so the porcelain comparison is not of two empty strings.
        (self.repo / _UNTRACKED).write_text("not committed\n", encoding="utf-8")

    def _write_config(self, box_seconds: int | None) -> None:
        codegraph = f"\n[codegraph]\ndispatch_build_seconds = {box_seconds}\n" if box_seconds else ""
        (self.root / "kanban.cfg").write_text("[paths]\n\n[chain]\npm_mode = automatic\n" + codegraph, "utf-8")
        (self.root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\nenabled=true\n", "utf-8")
        (self.proj / "tasks" / "queues").mkdir(parents=True)
        (self.proj / "release-state").mkdir()
        (self.proj / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\ndev_tree_path = {self.repo}\nworkflow_type = release\n"
            "is_self_build = false\npush_to_remote = false\n\n"
            "[versioning]\nmax_patch = 99\nmax_minor = 9\nmax_major = 0\n",
            encoding="utf-8",
        )
        self.release_state.write_text(
            "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n"
            "## RC Opened By Task\nnone\n\n## Last Released\nnone\n",
            encoding="utf-8",
        )

    @property
    def release_state(self) -> pathlib.Path:
        return self.proj / "release-state.md"

    @property
    def roots_dir(self) -> pathlib.Path:
        return self.proj / "codegraph" / "roots"

    def remove_stage(self) -> None:
        """Replace the copy's code-graph stage with one that does nothing."""
        (self.root / "scripts" / "lib" / "cm" / "codegraph_prebuild.sh").write_text(_NO_STAGE, encoding="utf-8")

    def hold_before_open(self) -> None:
        """Replace the copy's measured-pace stage with one that touches $PREOPEN_MARKER and sleeps."""
        stage = self.root / "scripts" / "lib" / "cm" / "measured_pace_refresh.sh"
        stage.write_text(_HOLDING_MEASURED_PACE, encoding="utf-8")

    def fail_before_open(self) -> None:
        """Replace the copy's measured-pace stage with one that returns _PREOPEN_FAILURE_EXIT."""
        stage = self.root / "scripts" / "lib" / "cm" / "measured_pace_refresh.sh"
        stage.write_text(_FAILING_MEASURED_PACE, encoding="utf-8")

    @property
    def record(self) -> pathlib.Path:
        """The per-RC record slot for _VERSION."""
        return self.proj / "release-state" / f"{_VERSION}.json"

    @property
    def window_reached(self) -> pathlib.Path:
        """Touched by the record-window hook when it acts."""
        return self.base / "record-window-reached"

    def act_in_the_record_window(self, action: str) -> None:
        """Install the one-shot post-checkout hook that runs the shell *action* on the switch back to main."""
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            _RECORD_WINDOW_HOOK.format(
                rc_branch=_RC_BRANCH, record=self.record, fired=self.window_reached, action=action
            ),
            encoding="utf-8",
        )
        hook.chmod(0o755)

    def fail_the_record_write(self, partial: str) -> None:
        """Make the copy's per-RC record writer print *partial* and exit _RECORD_WRITE_FAILURE_EXIT."""
        writer = self.root / "pgai_agent_kanban" / "cm" / "write_rc_state.py"
        entry = 'if __name__ == "__main__":'
        text = writer.read_text(encoding="utf-8")
        assert text.count(entry) == 1, f"{writer} no longer has one {entry!r} line to patch before"
        patch = _FAILING_RECORD_WRITE.format(partial=partial, status=_RECORD_WRITE_FAILURE_EXIT)
        writer.write_text(text.replace(entry, patch + entry), encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        return build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[pathlib.Path(sys.executable).parent],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "KANBAN_ROOT": str(self.root),
                "TEAM_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root / "tmp"),
                "PGAI_PROJECT_NAME": _PROJECT,
                **extra,
            },
        )

    def start_open_rc(
        self, *, terminal: int | None = None, stderr_closed: bool = False, **extra_env: str
    ) -> subprocess.Popen:
        """Start open-rc in its own session, with SIGINT, SIGTERM and SIGHUP at their defaults as from a terminal.

        stdio is pipes (stdin /dev/null) unless *terminal*, a pseudo-terminal's slave fd, is given: then it is
        all three streams and the session's controlling terminal. *stderr_closed* runs open-rc with fd 2 closed.
        """
        cwd = self.base / "elsewhere"
        cwd.mkdir(exist_ok=True)
        open_rc = ["bash", str(self.root / "scripts" / "cm" / "open-rc.sh"), "--project", _PROJECT, _VERSION, _TASK_ID]
        if stderr_closed:
            open_rc = [*_STDERR_CLOSED, *open_rc]
        stdio = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if terminal is not None:
            stdio = {"stdin": terminal, "stdout": terminal, "stderr": terminal}
        return subprocess.Popen(
            [sys.executable, "-c", _DEFAULT_SIGNALS_LAUNCHER, *open_rc],
            **stdio,
            text=True,
            env=self.env(**extra_env),
            cwd=str(cwd),
            start_new_session=True,
        )

    def open_rc(self, *, stderr_closed: bool = False) -> tuple[int, str, str]:
        return _finish(self.start_open_rc(stderr_closed=stderr_closed))

    def fields(self) -> dict[str, str]:
        """The four release-state.md fields, heading to value."""
        text = self.release_state.read_text(encoding="utf-8")
        return dict(re.findall(r"^## (.+?)\s*\n+(.*\S)\s*$", text, flags=re.MULTILINE))

    def index_lines(self) -> list[list[str]]:
        """index.tsv's data lines, split on tabs; empty when the project has no cache."""
        index = self.roots_dir / "index.tsv"
        if not index.is_file():
            return []
        return [line.split("\t") for line in index.read_text(encoding="utf-8").splitlines()[1:] if line.strip()]


def _finish(proc: subprocess.Popen) -> tuple[int, str, str]:
    try:
        stdout, stderr = proc.communicate(timeout=_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, stdout, stderr


def _signal_once_reached(proc: subprocess.Popen, marker: pathlib.Path, sig: signal.Signals) -> tuple[int, str, str]:
    """Wait until open-rc touches *marker*, send *sig* to its whole process group, and collect the run."""
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if not marker.exists():
        run = _finish(proc)
        raise AssertionError(f"open-rc never reached the stage that touches {marker.name}\n{_diag(run)}")
    # As a terminal delivers Ctrl-C or a hangup, and as `kill -- -PGID` delivers SIGTERM.
    os.killpg(os.getpgid(proc.pid), sig)
    return _finish(proc)


def _hang_up_once_reached(proc: subprocess.Popen, master: int, marker: pathlib.Path) -> tuple[int, str, str]:
    """Drain the terminal *master* until open-rc touches *marker*, close it, and collect the run.

    Closing the master hangs the terminal up, as closing a terminal window or dropping an SSH session does.
    The run's stdout is what open-rc wrote to the terminal before the hangup; its stderr went there too.
    """
    transcript = bytearray()
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    try:
        while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    transcript += os.read(master, 4096)
                except OSError:  # EIO: every slave fd is closed
                    break
    finally:
        os.close(master)
    rc = _finish(proc)[0]
    run = (rc, transcript.decode(errors="replace"), "")
    if not marker.exists():
        raise AssertionError(f"open-rc never reached the stage that touches {marker.name}\n{_diag(run)}")
    return run


def _diag(run: tuple[int, str, str]) -> str:
    rc, stdout, stderr = run
    return f"exit={rc}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"


def _graph_lines(run: tuple[int, str, str]) -> list[str]:
    """Every line of either stream that mentions the code graph."""
    _, stdout, stderr = run
    return [line for line in (stdout + stderr).splitlines() if "codegraph" in line]


def _assert_rc_opened(sb: _Sandbox, run: tuple[int, str, str]) -> None:
    """Exit 0, the release-state.md fields of a fresh open, the RC branch at main, the dev tree on main."""
    assert run[0] == 0, _diag(run)
    fields = sb.fields()
    assert fields["Active RC"] == _VERSION, fields
    assert fields["RC Opened By Task"] == _TASK_ID, fields
    assert fields["Last Released"] == "none", fields
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)?", fields["RC Opened At"]), fields
    assert _git(sb.repo, "branch", "--show-current").strip() == "main"
    assert _git(sb.repo, "merge-base", "main", _RC_BRANCH) == _git(sb.repo, "rev-parse", "main")


# ---------------------------------------------------------------------------
# 1, 4 -- the cache records the RC base commit; the open is otherwise unchanged
# ---------------------------------------------------------------------------


def _normalized(sb: _Sandbox, text: str) -> list[str]:
    """*text*'s lines with the sandbox's paths and the open's timestamp line made comparable."""
    lines = []
    for line in text.replace(str(sb.root), "ROOT").replace(str(sb.repo), "REPO").splitlines():
        lines.append("  Opened at:  TIMESTAMP" if line.startswith("  Opened at:") else line)
    return lines


def test_open_rc_leaves_a_dev_tree_graph_at_the_rc_base_commit_and_opens_as_before(tmp_path):
    sb = _Sandbox(tmp_path / "with-stage")
    plain = _Sandbox(tmp_path / "no-stage")
    plain.remove_stage()
    porcelain_before = _git(sb.repo, "status", "--porcelain")
    assert _UNTRACKED in porcelain_before

    run = sb.open_rc()
    plain_run = plain.open_rc()

    _assert_rc_opened(sb, run)
    _assert_rc_opened(plain, plain_run)
    base = _git(sb.repo, "merge-base", "main", _RC_BRANCH).strip()

    # One line, on stdout, naming the dev tree root; the graph is offered.
    lines = _graph_lines(run)
    assert len(lines) == 1, _diag(run)
    match = _LINE_RE.match(lines[0])
    assert match, lines[0]
    assert match["root"] == str(sb.repo.resolve()), lines[0]
    assert match["state"] in ("available", "partial"), lines[0]
    assert lines[0] in run[1].splitlines(), "the codegraph line belongs on stdout"

    # The cache: one root, the dev tree, recording the commit the RC was cut from.
    entries = sb.index_lines()
    assert len(entries) == 1, entries
    digest, root, commit, _built_at = entries[0]
    assert root == str(sb.repo.resolve()), entries
    assert commit == base, f"cache records {commit}, the RC base commit is {base}"
    assert (sb.roots_dir / digest / "graph.sqlite").is_file()

    # Nothing written inside the dev tree.
    assert _git(sb.repo, "status", "--porcelain") == porcelain_before

    # Apart from that one line, the open reads exactly as one with no code-graph stage.
    rc, stdout, stderr = run
    stdout_without = "\n".join(line for line in stdout.splitlines() if line != lines[0])
    assert _normalized(sb, stdout_without) == _normalized(plain, plain_run[1]), _diag(run) + _diag(plain_run)
    assert _normalized(sb, stderr) == _normalized(plain, plain_run[2]), _diag(run) + _diag(plain_run)
    assert {k: v for k, v in sb.fields().items() if k != "RC Opened At"} == {
        k: v for k, v in plain.fields().items() if k != "RC Opened At"
    }
    assert _git(sb.repo, "branch", "--format=%(refname:short)") == _git(
        plain.repo, "branch", "--format=%(refname:short)"
    )
    assert not plain.roots_dir.exists(), "the run with no stage builds no graph"


# ---------------------------------------------------------------------------
# 2 -- a failing build is one line and the RC opens
# ---------------------------------------------------------------------------


def test_failing_build_prints_one_line_and_the_rc_opens(tmp_path):
    sb = _Sandbox(tmp_path, build_patch=_FAILING_BUILD)
    porcelain_before = _git(sb.repo, "status", "--porcelain")

    run = sb.open_rc()

    _assert_rc_opened(sb, run)
    lines = _graph_lines(run)
    assert len(lines) == 1, _diag(run)
    match = _LINE_RE.match(lines[0])
    assert match, lines[0]
    assert match["state"].startswith("unavailable (the build failed with exit status 1"), lines[0]
    assert "fixture build failure" in lines[0], lines[0]
    assert not list(sb.roots_dir.glob("*/graph.sqlite")), "a failed build leaves no graph"
    assert _git(sb.repo, "status", "--porcelain") == porcelain_before


# ---------------------------------------------------------------------------
# 3 -- a build past the time box is one line and the RC opens
# ---------------------------------------------------------------------------


def test_build_past_the_time_box_prints_build_exceeded_and_the_rc_opens(tmp_path):
    sb = _Sandbox(tmp_path, box_seconds=1, build_patch=_SLEEPING_BUILD)
    porcelain_before = _git(sb.repo, "status", "--porcelain")

    started = time.monotonic()
    run = sb.open_rc()
    elapsed = time.monotonic() - started

    _assert_rc_opened(sb, run)
    lines = _graph_lines(run)
    assert len(lines) == 1, _diag(run)
    assert "build exceeded 1 s" in lines[0], lines[0]
    assert _LINE_RE.match(lines[0]), lines[0]
    # The box stopped the build: open-rc did not wait out the shim's sleep.
    assert elapsed < _SLEEP_SECONDS, f"open-rc took {elapsed:.1f}s; the build was not stopped at the box"
    assert _git(sb.repo, "status", "--porcelain") == porcelain_before


# ---------------------------------------------------------------------------
# 5 -- an interrupt during the build, or a failure after the open, keeps the RC
# ---------------------------------------------------------------------------


def _assert_rc_kept(sb: _Sandbox, run: tuple[int, str, str]) -> None:
    """open-rc stopped non-zero, ran no rollback, and left the RC as it opened it."""
    assert run[0] != 0, _diag(run)
    assert "attempting rollback" not in run[2], _diag(run)
    assert sb.fields()["Active RC"] == _VERSION, sb.fields()
    assert sb.fields()["RC Opened By Task"] == _TASK_ID, sb.fields()
    assert _git(sb.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{_RC_BRANCH}").strip()
    assert (sb.proj / "release-state" / f"{_VERSION}.json").is_file()


@_STOP_SIGNALS
def test_interrupt_during_the_build_keeps_the_opened_rc(tmp_path, sig):
    sb = _Sandbox(tmp_path, box_seconds=30, build_patch=_SLEEPING_BUILD)
    marker = tmp_path / "build-started"

    proc = sb.start_open_rc(CODEGRAPH_PREBUILD_TEST_MARKER=str(marker))
    run = _signal_once_reached(proc, marker, sig)

    _assert_rc_kept(sb, run)
    assert run[0] == _SIGNAL_EXITS[sig], _diag(run)
    # The interrupt, not the time box, ended the build.
    assert not any("build exceeded" in line for line in _graph_lines(run)), _diag(run)
    # The operator is told the RC was kept: exactly one notice line, on stderr.
    notices = [line for line in run[2].splitlines() if f"after {_RC_BRANCH} was opened; nothing rolled back" in line]
    assert len(notices) == 1, _diag(run)
    assert "nothing rolled back" not in run[1], _diag(run)


def test_a_failure_after_the_rc_is_open_rolls_nothing_back(tmp_path):
    sb = _Sandbox(tmp_path)
    # A stage that exits non-zero under open-rc's `set -e`, which the real one never does.
    (sb.root / "scripts" / "lib" / "cm" / "codegraph_prebuild.sh").write_text(
        "#!/usr/bin/env bash\ncm_prebuild_codegraph() { return 3; }\n", encoding="utf-8"
    )

    run = sb.open_rc()

    _assert_rc_kept(sb, run)
    assert run[0] == _FAILED_STEP_EXIT, _diag(run)
    assert f"stopped (exit 1; a step exited 3) after {_RC_BRANCH} was opened; nothing rolled back" in run[2], _diag(run)


# ---------------------------------------------------------------------------
# 6 -- the graph module cannot run: one line, the caller keeps running
# ---------------------------------------------------------------------------


def test_graph_call_that_cannot_run_prints_one_line_and_the_caller_continues(tmp_path):
    # A pp_run_ops whose python3 exits 7, as an interpreter with a broken package would.
    script = (
        "set -euo pipefail\n"
        "pp_run_ops() { echo 'Traceback (most recent call last):' >&2; echo 'ImportError: no codegraph' >&2;"
        " return 7; }\n"
        f'source "{_STEP_LIB}"\n'
        f'cm_prebuild_codegraph "{tmp_path}" "{_PROJECT}" "{tmp_path}"\n'
        "echo CALLER-CONTINUED\n"
    )
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path / "home"),
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        f"[cm-open-rc] codegraph: unavailable (the graph call failed with exit status 7: ImportError: no codegraph)"
        f" root={tmp_path} build=0.0s",
        "CALLER-CONTINUED",
    ], done.stdout
    assert done.stderr == ""


# ---------------------------------------------------------------------------
# 7 -- a signal, a failure or a closed terminal before the RC is open takes the rollback
# ---------------------------------------------------------------------------


def _assert_rolled_back(sb: _Sandbox, run: tuple[int, str, str], state_before: bytes) -> None:
    """The rc branch deleted, the dev tree on main, release-state.md's exact pre-run bytes, no per-RC record."""
    assert _git(sb.repo, "branch", "--list", _RC_BRANCH) == "", _diag(run)
    assert _git(sb.repo, "branch", "--show-current").strip() == "main", _diag(run)
    assert sb.release_state.read_bytes() == state_before, _diag(run)
    assert sb.fields()["Active RC"] == "none", sb.fields()
    assert not (sb.proj / "release-state" / f"{_VERSION}.json").exists(), _diag(run)


@_STOP_SIGNALS
def test_signal_before_the_rc_is_open_rolls_the_open_back(tmp_path, sig):
    sb = _Sandbox(tmp_path)
    sb.hold_before_open()
    marker = tmp_path / "preopen-reached"
    state_before = sb.release_state.read_bytes()
    assert state_before.endswith(b"\n"), "the pre-run file ends in a newline, so its restore is checked"

    proc = sb.start_open_rc(PREOPEN_MARKER=str(marker))
    run = _signal_once_reached(proc, marker, sig)

    assert run[0] == _SIGNAL_EXITS[sig], _diag(run)
    assert f"FAILED (exit {_SIGNAL_EXITS[sig]}) — attempting rollback" in run[2], _diag(run)
    assert "nothing rolled back" not in run[1] + run[2], _diag(run)
    assert "WARNING" not in run[2], _diag(run)
    _assert_rolled_back(sb, run, state_before)


@pytest.mark.parametrize("stderr_closed", [False, True], ids=["stderr-pipe", "stderr-closed"])
def test_a_failure_before_the_rc_is_open_rolls_the_open_back(tmp_path, stderr_closed):
    sb = _Sandbox(tmp_path)
    sb.fail_before_open()
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc(stderr_closed=stderr_closed)

    assert run[0] == _FAILED_STEP_EXIT, _diag(run)
    if stderr_closed:
        assert run[2] == "", _diag(run)
    else:
        assert f"FAILED (exit 1; a step exited {_PREOPEN_FAILURE_EXIT}) — attempting rollback" in run[2], _diag(run)
        assert "WARNING" not in run[2], _diag(run)
    _assert_rolled_back(sb, run, state_before)


def test_a_closed_terminal_before_the_rc_is_open_rolls_the_open_back(tmp_path):
    sb = _Sandbox(tmp_path)
    sb.hold_before_open()
    marker = tmp_path / "preopen-reached"
    state_before = sb.release_state.read_bytes()
    master, slave = os.openpty()

    try:
        proc = sb.start_open_rc(terminal=slave, PREOPEN_MARKER=str(marker))
    finally:
        os.close(slave)
    run = _hang_up_once_reached(proc, master, marker)

    assert run[0] == _SIGNAL_EXITS[signal.SIGHUP], _diag(run)
    _assert_rolled_back(sb, run, state_before)


def test_a_failure_after_the_rc_is_open_with_stderr_closed_keeps_the_rc(tmp_path):
    sb = _Sandbox(tmp_path)
    (sb.root / "scripts" / "lib" / "cm" / "codegraph_prebuild.sh").write_text(
        "#!/usr/bin/env bash\ncm_prebuild_codegraph() { return 3; }\n", encoding="utf-8"
    )

    run = sb.open_rc(stderr_closed=True)

    _assert_rc_kept(sb, run)
    assert run[0] == _FAILED_STEP_EXIT, _diag(run)


# ---------------------------------------------------------------------------
# 7 -- the window between the per-RC record write and the open takes the rollback too
# ---------------------------------------------------------------------------


def _assert_rollback_ran_clean(run: tuple[int, str, str]) -> None:
    """stderr says the rollback ran, removed the per-RC record, and warned of nothing it could not undo."""
    assert "— attempting rollback" in run[2], _diag(run)
    assert "Rolled back: per-RC record" in run[2], _diag(run)
    assert "WARNING: could not" not in run[2], _diag(run)
    assert "nothing rolled back" not in run[1] + run[2], _diag(run)


@pytest.mark.parametrize(
    ("prior", "stderr_closed"),
    [(None, False), ("in_progress", False), (None, True)],
    ids=["empty-slot", "stale-in-progress-slot", "empty-slot-stderr-closed"],
)
def test_a_failure_after_the_record_is_written_rolls_the_open_back(tmp_path, prior, stderr_closed):
    sb = _Sandbox(tmp_path)
    if prior:
        sb.record.write_text(_record_text(prior, None), encoding="utf-8")
    sb.act_in_the_record_window(_RECORD_WINDOW_FAILURE)
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc(stderr_closed=stderr_closed)

    assert sb.window_reached.exists(), "the switch back to main never ran with the record written\n" + _diag(run)
    assert run[0] != 0, _diag(run)
    if stderr_closed:
        assert run[2] == "", _diag(run)
    else:
        _assert_rollback_ran_clean(run)
    _assert_rolled_back(sb, run, state_before)


@_STOP_SIGNALS
def test_signal_after_the_record_is_written_rolls_the_open_back(tmp_path, sig):
    sb = _Sandbox(tmp_path)
    sb.act_in_the_record_window(_RECORD_WINDOW_HOLD)
    marker = tmp_path / "record-window-held"
    hold = tmp_path / "record-window-hold"
    os.mkfifo(hold)
    state_before = sb.release_state.read_bytes()

    proc = sb.start_open_rc(PREOPEN_MARKER=str(marker), RECORD_WINDOW_FIFO=str(hold))
    run = _signal_once_reached(proc, marker, sig)

    assert run[0] == _SIGNAL_EXITS[sig], _diag(run)
    assert f"FAILED (exit {_SIGNAL_EXITS[sig]}) — attempting rollback" in run[2], _diag(run)
    _assert_rollback_ran_clean(run)
    _assert_rolled_back(sb, run, state_before)


@pytest.mark.parametrize("partial", ["", '{\n  "attempt": 1,\n'], ids=["empty-file", "partial-file"])
def test_a_failed_record_write_rolls_the_open_back_and_removes_the_file_it_left(tmp_path, partial):
    sb = _Sandbox(tmp_path)
    sb.fail_the_record_write(partial)
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc()

    assert run[0] == _FAILED_STEP_EXIT, _diag(run)
    _assert_rollback_ran_clean(run)
    _assert_rolled_back(sb, run, state_before)


def test_a_cancelled_record_archived_by_the_failing_run_stays_in_history(tmp_path):
    sb = _Sandbox(tmp_path)
    cancelled = _record_text("cancelled", "2026-01-02T00:00:00Z")
    sb.record.write_text(cancelled, encoding="utf-8")
    sb.act_in_the_record_window(_RECORD_WINDOW_FAILURE)
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc()

    assert sb.window_reached.exists(), "the switch back to main never ran with the record written\n" + _diag(run)
    assert run[0] != 0, _diag(run)
    _assert_rollback_ran_clean(run)
    _assert_rolled_back(sb, run, state_before)
    archived = list((sb.proj / "release-state" / "history").glob(f"{_VERSION}-cancelled-*.json"))
    assert len(archived) == 1, archived
    assert archived[0].read_text(encoding="utf-8") == cancelled


def test_a_failure_before_the_record_is_written_leaves_the_slot_as_it_was(tmp_path):
    sb = _Sandbox(tmp_path)
    stale = _record_text("in_progress", None)
    sb.record.write_text(stale, encoding="utf-8")
    sb.fail_before_open()
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc()

    assert run[0] == _FAILED_STEP_EXIT, _diag(run)
    assert "— attempting rollback" in run[2], _diag(run)
    assert "per-RC record" not in run[2], _diag(run)
    assert _git(sb.repo, "branch", "--list", _RC_BRANCH) == "", _diag(run)
    assert sb.release_state.read_bytes() == state_before, _diag(run)
    assert sb.record.read_text(encoding="utf-8") == stale, _diag(run)


# ---------------------------------------------------------------------------
# 8 -- a cancelled record in the slot is archived, or the open is refused and the record kept
# ---------------------------------------------------------------------------


def test_a_cancelled_record_moves_to_history_and_the_fresh_record_is_written(tmp_path):
    sb = _Sandbox(tmp_path)
    sb.record.write_text(_CANCELLED_FAMILY_RECORD, encoding="utf-8")

    run = sb.open_rc()

    _assert_rc_opened(sb, run)
    assert "WARNING" not in run[2], _diag(run)
    archived = list((sb.proj / "release-state" / "history").glob(f"{_VERSION}-cancelled-*.json"))
    assert len(archived) == 1, archived
    assert archived[0].read_text(encoding="utf-8") == _CANCELLED_FAMILY_RECORD
    assert '"outcome": "in_progress"' in sb.record.read_text(encoding="utf-8"), sb.record.read_text()


@pytest.mark.parametrize("record_window_failure", [False, True], ids=["plain-open", "record-window-failure"])
def test_a_cancelled_record_that_cannot_be_archived_refuses_the_open_and_stays_in_the_slot(
    tmp_path, record_window_failure
):
    sb = _Sandbox(tmp_path)
    sb.record.write_text(_CANCELLED_FAMILY_RECORD, encoding="utf-8")
    history = sb.proj / "release-state" / "history"
    history.write_text(_HISTORY_AS_FILE, encoding="utf-8")
    if record_window_failure:
        sb.act_in_the_record_window(_RECORD_WINDOW_FAILURE)
    state_before = sb.release_state.read_bytes()

    run = sb.open_rc()

    assert run[0] != 0, _diag(run)
    # Refused before the write: the record window is never reached and the slot was never the run's to remove.
    assert not sb.window_reached.exists(), _diag(run)
    assert sb.record.read_text(encoding="utf-8") == _CANCELLED_FAMILY_RECORD, _diag(run)
    assert history.read_text(encoding="utf-8") == _HISTORY_AS_FILE, _diag(run)
    assert "Rolling back: removing per-RC record" not in run[2], _diag(run)
    # The dual-channel refusal: a stable key, a message ending Needs Human, a remedy with no placeholder.
    lines = run[2].splitlines()
    assert f"error:   {_ARCHIVE_REFUSAL_KEY}" in lines, _diag(run)
    messages = [line for line in lines if line.startswith("message: ")]
    remedies = [line for line in lines if line.startswith("remedy:  ")]
    assert len(messages) == 1 and len(remedies) == 1, _diag(run)
    assert messages[0].endswith("Needs Human: yes"), messages[0]
    assert str(sb.record) in messages[0], messages[0]
    assert "<" not in remedies[0] and ">" not in remedies[0], remedies[0]
    assert "archive-cancelled" in remedies[0] and "open-rc.sh" in remedies[0], remedies[0]
    for line in lines:
        if "WARNING" in line:
            assert line.endswith("Needs Human: yes"), _diag(run)
    # The rollback undid the open: the rc branch gone, release-state.md's pre-run bytes.
    assert "— attempting rollback" in run[2], _diag(run)
    assert _git(sb.repo, "branch", "--list", _RC_BRANCH) == "", _diag(run)
    assert _git(sb.repo, "branch", "--show-current").strip() == "main", _diag(run)
    assert sb.release_state.read_bytes() == state_before, _diag(run)
