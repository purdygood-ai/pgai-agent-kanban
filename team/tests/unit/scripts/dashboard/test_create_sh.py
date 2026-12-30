"""Tests of ``scripts/dashboard/create.sh``: what a build may touch, and whose session it is."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import pathlib
import signal
from collections.abc import Iterator

import pytest

from pgai_agent_kanban.dashboard.window_census import load_census, load_pane_cadence
from pgai_agent_kanban.lib.sandbox_env import LIVE_NAMES
from tests.fixtures.binary_guard import short_tmux_tmpdir
from tests.fixtures.dashboard_host import Host, build_host, host_fixture  # noqa: F401
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import private_tmux_server
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

DEFAULT_SESSION = "pgai-kanban-dashboard"
INSTALL_ROOT_NAMES = ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")
#: The terminal type the other sessions on the server start their panes with.
OTHER_TERMINAL = "screen-256color"
#: The one line of the user's own shell history before the dashboard is built.
OWN_HISTORY = "echo my own command\n"
#: The comment every line the dashboard types into a pane ends with.
TYPED_TAG = "# pgai-agent-kanban-dashboard"
#: The folder of the install that started the tmux server, under the module's temp folder.
OTHER_INSTALL = "other-install"


def _kanban_state(root: pathlib.Path) -> dict[str, bytes]:
    """Every task, queue, release, HALT and config file of the root, by path, with its bytes."""
    files = [path for path in root.iterdir() if path.is_file()]
    for folder in ("projects", "tasks", "locks"):
        files += [path for path in (root / folder).rglob("*") if path.is_file()]
    return {str(path.relative_to(root)): path.read_bytes() for path in files}


def _add_work(root: pathlib.Path) -> None:
    """A running task with its queue line, an open bug, an open RC and a pending HALT-AFTER."""
    project = root / "projects" / "demo"
    task = project / "tasks" / "CODER-20260115-001-example"
    task.mkdir()
    (task / "status.md").write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    with (project / "tasks" / "queues" / "coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write("- [A] CODER-20260115-001-example\n")
    (project / "bugs" / "BUG-0007-example.md").write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")
    (project / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    state = project / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("none", "v1.2.0", 1), encoding="utf-8")


def _environments_under(pid: str) -> list[dict[str, str]]:
    """The environment of the process *pid* and of each of its descendants, of those that show one."""
    found, pending = [], [pid]
    while pending:
        process = pathlib.Path("/proc", pending.pop())
        try:
            entries = (process / "environ").read_bytes().decode(errors="replace").split("\0")
            pending += (process / "task" / process.name / "children").read_text().split()
        except OSError:
            continue
        # A process that is starting its program, or has just ended, shows an empty environment for a moment.
        if environment := dict(entry.split("=", 1) for entry in entries if "=" in entry):
            found.append(environment)
    return found


def _end_processes_of(root: pathlib.Path) -> int:
    """End what a build started outside its panes; the status loop outlives its session by one interval.

    Returns how many processes it ended: a loop that forked while the pass ran is ended by the next pass.
    """
    ended = 0
    for process in pathlib.Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            if f"={root}\0".encode() in (process / "environ").read_bytes():
                os.kill(int(process.name), signal.SIGKILL)
                ended += 1
    return ended


def _end_session_server(host: Host) -> None:
    """Stop the tmux server the scripts reach, then every process of the install still running."""
    host.tmux("kill-server")
    wait_until(lambda: _end_processes_of(host.root) == 0, what="the end of every process of the install")


@dataclasses.dataclass(frozen=True)
class BuiltDashboard:
    """One whole dashboard as create.sh left it, on a tmux server another install started."""

    host: Host
    created: BashResult
    state_before: dict[str, bytes]


@pytest.fixture(scope="module")
def built_dashboard(tmp_path_factory: pytest.TempPathFactory) -> Iterator[BuiltDashboard]:
    """The one full build this file makes: it starts some forty panes, so its tests only look at it."""
    tmp_path = tmp_path_factory.mktemp("built")
    with short_tmux_tmpdir() as sockets, private_tmux_server(sockets) as server:
        # tmux hands the environment of the client that starts a server to every pane: here another install's
        # root and every live path of it, as a wake of that install exports them.
        other_root = str(tmp_path / OTHER_INSTALL)
        other_live = {name: f"{other_root}/{name.lower()}" for name in LIVE_NAMES}
        theirs_env = {**server.env, **dict.fromkeys(INSTALL_ROOT_NAMES, other_root), **other_live}
        theirs = dataclasses.replace(server, env=theirs_env)
        theirs.run("new-session", "-d", "-s", "theirs", "exec cat", default_socket=True)
        theirs.run("set-option", "-s", "default-terminal", OTHER_TERMINAL, default_socket=True)
        host = build_host(tmp_path, server)
        _add_work(host.root)
        before = _kanban_state(host.root)
        yield BuiltDashboard(host, host.dashboard("create.sh --session ours"), before)
    wait_until(lambda: _end_processes_of(host.root) == 0, what="the end of every process of the install")


@pytest.mark.rule("DASH-01")
def test_building_a_dashboard_and_drawing_its_panes_changes_no_kanban_state(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    assert built_dashboard.created.returncode == 0, built_dashboard.created.stderr
    for pane, text in (("visibility.0", "BUG-0007"), ("main.0", "demo")):
        wait_until(
            lambda pane=pane, text=text: text in host.tmux("capture-pane", "-p", "-t", f"=ours:{pane}"),
            limit=10,
            what=f"the first drawing of pane {pane}",
        )
    assert _kanban_state(host.root) == built_dashboard.state_before


@pytest.mark.rule("DASH-01")
def test_killing_a_dashboard_changes_no_kanban_state(host: Host):
    _add_work(host.root)
    host.session_of(str(host.root))
    before = _kanban_state(host.root)

    done = host.dashboard("kill.sh")

    assert done.returncode == 0, done.stderr
    assert host.sessions() == []
    assert _kanban_state(host.root) == before


@pytest.mark.rule("DASH-18")
def test_every_pane_runs_with_its_own_installs_root(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    assert "other-install" in host.tmux("show-environment", "-g", "KANBAN_ROOT")
    panes = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{pane_pid} #{window_name}.#{pane_index}").splitlines()
    roots = {}
    for line in panes:
        pid, pane = line.split(maxsplit=1)
        wait_until(pathlib.Path("/proc", pid, "environ").read_bytes, what=f"the environment of pane {pane}")
        roots[pane] = {env.get(name, "") for env in _environments_under(pid) for name in INSTALL_ROOT_NAMES}

    assert len(roots) > 14, "fewer panes than the dashboard has fixed windows"
    assert {pane: seen for pane, seen in roots.items() if seen != {str(host.root)}} == {}


@pytest.mark.rule("DASH-18")
def test_no_pane_runs_with_a_live_path_of_the_install_that_started_the_tmux_server(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    other_root = str(host.tmp_path / OTHER_INSTALL)
    assert other_root in host.tmux("show-environment", "-g", "PGAI_PROJECT_ROOT")
    panes = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{pane_pid} #{window_name}.#{pane_index}").splitlines()
    foreign = {}
    for line in panes:
        pid, pane = line.split(maxsplit=1)
        wait_until(pathlib.Path("/proc", pid, "environ").read_bytes, what=f"the environment of pane {pane}")
        seen = {f"{name}={env[name]}" for env in _environments_under(pid) for name in LIVE_NAMES if name in env}
        foreign[pane] = {entry for entry in seen if other_root in entry}

    assert len(foreign) > 14, "fewer panes than the dashboard has fixed windows"
    assert {pane: entries for pane, entries in foreign.items() if entries} == {}


@pytest.mark.rule("DASH-07")
def test_every_pane_has_the_truecolor_terminal_type_and_other_sessions_keep_theirs(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    assert host.tmux("show-options", "-s", "-v", "default-terminal").strip() == OTHER_TERMINAL
    panes = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{pane_pid} #{window_name}.#{pane_index}").splitlines()
    terms = {}
    for line in panes:
        pid, pane = line.split(maxsplit=1)
        wait_until(pathlib.Path("/proc", pid, "environ").read_bytes, what=f"the environment of pane {pane}")
        terms[pane] = {env.get("TERM", "") for env in _environments_under(pid)[:1]}

    assert len(terms) > 14, "fewer panes than the dashboard has fixed windows"
    assert {pane: seen for pane, seen in terms.items() if seen != {"tmux-256color"}} == {}


def _typing_shells(host: Host) -> dict[str, str]:
    """The tmux pane id of each of the three shells the user types in, by window.pane."""
    shown = "#{pane_id} #{window_name}.#{pane_index} #{pane_title}"
    shells = {}
    for line in host.tmux("list-panes", "-s", "-t", "=ours", "-F", shown).splitlines():
        pane_id, pane, title = (line.split(maxsplit=2) + ["", ""])[:3]
        if pane == "terminal.1" or (pane.startswith("operator.") and title in ("operator", "workbench")):
            shells[pane] = pane_id
    return shells


@pytest.mark.rule("DASH-19")
def test_every_pane_that_only_shows_something_starts_with_an_empty_histfile_and_one_opened_by_hand_with_none(
    built_dashboard: BuiltDashboard,
):
    host = built_dashboard.host
    typing = _typing_shells(host)
    panes = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{pane_pid} #{window_name}.#{pane_index}").splitlines()
    histfiles = {}
    for pid, pane in (line.split(maxsplit=1) for line in panes):
        if pane not in typing:
            wait_until(pathlib.Path("/proc", pid, "environ").read_bytes, what=f"the environment of pane {pane}")
            histfiles[pane] = _environments_under(pid)[0].get("HISTFILE", "unset")

    assert len(typing) == 3, typing
    assert len(histfiles) > 14, "fewer panes than the dashboard has fixed windows"
    assert {pane: value for pane, value in histfiles.items() if value != ""} == {}
    opened = host.tmux("new-window", "-d", "-t", "=ours:", "-n", "by-hand", "-P", "-F", "#{pane_pid} #{window_id}")
    pid, window = opened.split()
    try:
        environ = wait_until(pathlib.Path("/proc", pid, "environ").read_bytes, what="the window opened by hand")
        assert b"\0HISTFILE=" not in b"\0" + environ
    finally:
        host.tmux("kill-window", "-t", window)


def _build_with_history(host: Host, startup_files: dict[str, str]) -> pathlib.Path:
    """Build the session ``ours`` for a user whose history file holds one line; return that file."""
    for name, text in startup_files.items():
        (host.tmp_path / name).write_text(text, encoding="utf-8")
    history_file = host.tmp_path / ".bash_history"
    history_file.write_text(OWN_HISTORY, encoding="utf-8")
    created = host.dashboard("create.sh --session ours")
    assert created.returncode == 0, created.stderr
    return history_file


@pytest.mark.rule("DASH-19")
def test_the_shells_the_user_types_in_keep_the_users_history_and_save_no_line_of_the_dashboard(host: Host):
    history_file = _build_with_history(host, {})
    shells = _typing_shells(host)
    assert len(shells) == 3, shells
    shown = {pane: host.tmp_path / f"history-of-{pane}" for pane in shells}

    try:
        for pane, pane_id in shells.items():
            host.tmux("send-keys", "-t", pane_id, f"history > {shown[pane]}", "Enter", "exit", "Enter")
        typed = [f"history > {path}" for path in shown.values()]
        wait_until(lambda: all(line in history_file.read_text() for line in typed), what="the typed commands saved")
    finally:
        _end_session_server(host)

    for pane, path in shown.items():
        listed = path.read_text()
        assert listed.count(OWN_HISTORY.strip()) == 1, (pane, listed)
        assert TYPED_TAG not in listed, (pane, listed)
    saved = history_file.read_text().splitlines()
    assert saved[0] == OWN_HISTORY.strip()
    assert [line for line in saved if TYPED_TAG in line] == []


@pytest.mark.rule("DASH-19")
def test_building_and_ending_a_dashboard_leaves_a_history_saved_at_every_prompt_unchanged(host: Host):
    # A start-up file that names the history file again and saves to it after every command.
    history_file = _build_with_history(
        host,
        {
            ".bashrc": 'HISTFILE="$HOME/.bash_history"\nPROMPT_COMMAND="history -a"\n',
            ".bash_profile": '. "$HOME/.bashrc"\n',
        },
    )
    pids = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{pane_pid}").split()
    assert len(pids) > 14, "fewer panes than the dashboard has fixed windows"

    host.tmux("kill-server")
    try:
        wait_until(lambda: not any(pathlib.Path("/proc", pid).exists() for pid in pids), what="the end of every pane")
    finally:
        wait_until(lambda: _end_processes_of(host.root) == 0, what="the end of every process of the install")

    assert history_file.read_bytes() == OWN_HISTORY.encode()
    assert list(host.tmp_path.glob(".bash_history-*.tmp")) == []


@pytest.mark.rule("DASH-18")
@pytest.mark.parametrize("script", ["create", "attach", "detach"])
def test_the_default_session_of_another_install_is_refused_and_left_alone(host: Host, script: str):
    other_root = str(host.tmp_path / "other-install")
    host.session_of(other_root)

    done = host.dashboard(f"{script}.sh")

    assert done.returncode == 1
    assert f"dashboard_{script}.session_of_another_install" in done.stderr
    assert other_root in done.stderr
    assert str(host.root) in done.stderr
    acting = {"attach-session", "switch-client", "detach-client", "new-session", "kill-session"}
    assert host.tmux_verbs().isdisjoint(acting)
    assert host.sessions() == [DEFAULT_SESSION]


@pytest.mark.rule("DASH-18")
@pytest.mark.parametrize("stamped", [True, False], ids=["own-stamp", "no-stamp"])
def test_a_session_of_this_install_is_attached_to(host: Host, stamped: bool):
    host.session_of(str(host.root) if stamped else None)

    done = host.dashboard("create.sh")

    assert done.returncode == 0, done.stderr
    assert "attach-session" in host.tmux_verbs()
    assert host.sessions() == [DEFAULT_SESSION]


@pytest.mark.rule("DASH-18")
@pytest.mark.parametrize("name", ["board.1", "board:1"])
def test_a_session_name_tmux_cannot_address_is_refused_before_any_session_exists(host: Host, name: str):
    done = host.dashboard(f"create.sh --session {name}")

    assert done.returncode == 1
    assert "dashboard_create.session_name_invalid" in done.stderr
    assert name in done.stderr
    assert "new-session" not in host.tmux_verbs()
    assert host.sessions() == []


# The built dashboard against the window census, and its status bar's loop.

#: The layouts a default install with one release project builds, of the windows that have two.
BUILT_VARIANTS = {"operator": "merged", "drill-N": "release"}


def _command_lines_under(pid: str) -> list[list[str]]:
    """The command line of the process *pid* and of each of its descendants still alive."""
    found, pending = [], [pid]
    while pending:
        process = pathlib.Path("/proc", pending.pop())
        try:
            found.append((process / "cmdline").read_text(errors="replace").split("\0")[:-1])
            pending += (process / "task" / process.name / "children").read_text().split()
        except OSError:
            continue
    return found


def _refresh_loops_under(pid: str) -> set[tuple[str, str, str]]:
    """Each refresh loop below *pid*, as (seconds or ``stream``, redraw class, script it runs)."""
    loops = set()
    for argv in _command_lines_under(pid):
        if not any(arg.endswith("/cadence-loop.sh") for arg in argv[:2]) or "--" not in argv:
            continue
        options, command = argv[: argv.index("--")], argv[argv.index("--") + 1 :]
        cadence = "stream" if "--stream" in options else options[options.index("--interval") + 1]
        redraw = options[options.index("--redraw") + 1] if "--redraw" in options else "-"
        script = next(pathlib.Path(arg).name for arg in command if arg.endswith(".sh"))
        loops.add((cadence, redraw, script))
    return loops


@pytest.mark.rule("DASH-14")
def test_the_windows_and_their_pane_counts_are_those_of_the_census(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    variants = " ".join(f"[{name}]={variant}" for name, variant in BUILT_VARIANTS.items())
    script = (
        f"set -e; source scripts/lib/dashboard_window_census.sh; declare -A variants=({variants}); index=0; "
        "for name in $(dwc_window_names | uniq); do "
        'echo "$index $name $(dwc_pane_count "$index" "${variants[$name]:--}")"; index=$((index + 1)); done'
    )
    census = run_bash(host.tmp_path, script, base_env=build_scrubbed_env(home_dir=host.tmp_path))
    assert census.returncode == 0, census.stderr

    built = host.tmux("list-windows", "-t", "=ours", "-F", "#{window_index} #{window_name} #{window_panes}")

    assert built.replace("drill-1: demo", "drill-N").splitlines() == census.stdout.splitlines()


@pytest.mark.rule("DASH-14")
def test_each_pane_runs_its_census_script_under_its_census_cadence(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    cadences = load_pane_cadence()
    expected = {}
    for window in load_census():
        if window.variant != BUILT_VARIANTS.get(window.name, "-"):
            continue
        for pane in window.panes:
            declared = cadences[window.tmux_index, window.variant, pane.pane_seq]
            # "refresh" is [dashboard] refresh_seconds, 5 by default; "-" is a shell, which nothing refreshes.
            cadence = "5" if declared.cadence == "refresh" else declared.cadence
            loop = {(cadence, declared.redraw, pane.script)} if cadence != "-" else set()
            expected[f"{window.tmux_index}.{pane.pane_seq}"] = loop

    def built() -> dict[str, set[tuple[str, str, str]]]:
        listed = host.tmux("list-panes", "-s", "-t", "=ours", "-F", "#{window_index}.#{pane_index} #{pane_pid}")
        return {pane: _refresh_loops_under(pid) for pane, pid in map(str.split, listed.splitlines())}

    # A pane reports itself ready just before it starts its loop.
    refreshed = [pane for pane, loop in expected.items() if loop]
    wait_until(lambda: all(map(built().get, refreshed)), what="a loop in every pane the census has refreshed")
    assert built() == expected


def _status_loops(root: pathlib.Path) -> list[str]:
    """The pid of every status bar loop of the install at *root*, without the children it forks to render."""
    parents = {}
    for process in pathlib.Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            argv = (process / "cmdline").read_text(errors="replace").split("\0")
            ours = f"={root}\0".encode() in (process / "environ").read_bytes()
            if ours and any(arg.endswith("/status-bottom-loop.sh") for arg in argv[:2]):
                parents[process.name] = (process / "stat").read_text().rpartition(")")[2].split()[1]
    return [pid for pid, parent in parents.items() if parent not in parents]


@pytest.mark.rule("DASH-15")
def test_a_session_has_one_status_bar_loop_and_attaching_again_starts_no_second(built_dashboard: BuiltDashboard):
    host = built_dashboard.host
    loops = _status_loops(host.root)
    assert len(loops) == 1

    again = host.dashboard("create.sh --session ours")

    assert again.returncode == 0, again.stderr
    assert _status_loops(host.root) == loops
