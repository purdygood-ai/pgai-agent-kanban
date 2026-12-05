"""
test_dashboard_session_scoped_state.py
======================================
One dashboard session's create and kill leave every other tmux session --
and every other dashboard -- as it was.

  (A) kill.sh --session A removes A's armed-pane folder and the loop-registry
      entries of A's own panes, and leaves dashboard B's armed folder, loop
      entries and the shared snapshots in place while B is still running.
      Once no dashboard session remains, the shared dashboard folder goes
      and tmux's own prefix+p (previous-window) is restored. Loop-registry
      entries are seeded under the names the cadence loop writes them
      (dashboard_cadence_loop_registry_path: "%12" -> "_12"), on the stub
      and on a private tmux server with real pane ids.
  (C) kill.sh, attach.sh and detach.sh name their session exactly: with
      only a session whose name merely starts with the target alive, none
      of them kills, attaches to or detaches it; create.sh checks for and
      attaches its session as "=NAME" too.
  (B) create.sh's session options are set on its session only: no
      set-option -g for the status options, and terminal-overrides -- a
      server option -- is appended only when missing, so two creates add
      each entry once. Its prefix+p binding is conditional on the session's
      @pgai_dashboard marker, so other sessions keep previous-window.
  (D) create.sh's status bar: on a tmux that expands the T: format
      modifier, status-format[2] reads #{T:@pgai_status_bottom} and the
      status loop runs status-bottom.sh --tmux-format under --redraw
      change+slow; on a tmux reporting a version without T:, or under
      redraw_on_change = false (environment or kanban.cfg), status-format[2]
      and the loop command are exactly the periodic bar's.

  (F) A session create.sh stamped with another install's kanban root
      (@pgai_kanban_root) is refused by create.sh, attach.sh, detach.sh and
      kill.sh -- exit 1, the dual-channel refusal whose remedy names the
      --session option and [dashboard] session_name -- and left running; a
      session stamped with this install's root is acted on as before (an
      unstamped one is, in the (A), (C) and (E) cases). kill.sh removes this
      install's dashboard folder once no dashboard of this install remains,
      and keeps the prefix+p binding while another install's runs. Run on a
      private tmux server, the last case on the stub.
  (E) create.sh attaches to an existing session only when its build
      finished (the @pgai_build_complete marker the build sets last): a
      session without it -- a build that stopped after new-session -- is
      reported incomplete, naming the kill.sh and create.sh commands that
      rebuild it, and is not attached to. attach.sh, the second entry point
      to the session, refuses and attaches the same way. Run on a private
      tmux server.
  (G) create.sh refuses a session name holding '.' or ':' -- from
      --session, PGAI_DASHBOARD_SESSION_NAME or [dashboard] session_name --
      dual-channel, before any tmux call, with a create.sh --session remedy
      naming the name with those characters made '-'. When panes do not
      come up in time, its remedy is kill.sh --session <name> followed by
      create.sh with the same --session and a doubled
      PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS, and runs as printed. On the stub.
  (H) create.sh reads tmux -V through pgai_agent_kanban.lib.tmux_version,
      the reader the cold image test uses: "tmux 3.3a" and "tmux next-3.4"
      pass its 3.1 floor, and "tmux 3.0" is refused naming the version
      read. On the stub.

tmux is a recording bash stub on PATH with just enough state (the
terminal-overrides list, the live sessions) to answer the queries the
scripts make, resolving a session target as tmux does (exact "=NAME", or a
bare name that also prefix-matches), and reporting the version in its
`version` file (none when absent) and answering the T: probe as that
version of tmux would; no tmux server is involved. The one
exception is the real-pane-id kill case, whose `tmux` on PATH is a wrapper
onto a private server (`tmux -L <unique>`), skipped with a narration when
tmux is absent. Dashboard state lives in the fixture kanban root's
logs/dashboard, under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import subprocess
import textwrap
import time
import uuid
from collections.abc import Iterator

import pytest
from tests.fixtures.binary_guard import narrate_binary_skip, teardown_private_tmux, try_resolve_binary

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_CREATE_SH = _TEAM_DIR / "scripts" / "dashboard" / "create.sh"
_KILL_SH = _TEAM_DIR / "scripts" / "dashboard" / "kill.sh"
_CADENCE_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "cadence.sh"
_SESSION_NAME_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "session_name.sh"

_TMUX_STUB = textwrap.dedent("""\
    #!/bin/bash
    # Recording tmux stub. State lives beside it:
    #   calls.log         every invocation, one line each
    #   overrides.txt     the server's terminal-overrides entries
    #   sessions.txt      "<name>\\t<@pgai_dashboard>" per live session
    #   panes-<session>   that session's pane ids
    here="$(dirname "$0")"
    printf '%s\\n' "$*" >> "$here/calls.log"
    # A session target resolves as tmux resolves it: "=NAME" names exactly
    # NAME; a bare NAME names NAME, else the first session it is a prefix of.
    resolve() {
      local name
      while IFS=$'\\t' read -r name _; do
        [[ "$name" == "${1#=}" ]] && { printf '%s' "$name"; return 0; }
      done < "$here/sessions.txt"
      [[ "$1" == =* ]] && return 1
      while IFS=$'\\t' read -r name _; do
        [[ "$name" == "$1"* ]] && { printf '%s' "$name"; return 0; }
      done < "$here/sessions.txt"
      return 1
    } 2>/dev/null
    case "$1" in
      has-session)
        resolve "$3" >/dev/null; exit $? ;;
      list-panes)
        session=""; prev=""
        for arg; do [[ "$prev" == "-t" ]] && session="$arg"; prev="$arg"; done
        cat "$here/panes-${session}" 2>/dev/null; exit 0 ;;
      kill-session)
        target="$(resolve "$3")" || exit 1
        sed -i "/^${target}	/d" "$here/sessions.txt"; exit 0 ;;
      attach-session)
        resolve "$3" > "$here/attached.txt"; exit $? ;;
      detach-client)
        resolve "$3" > "$here/detached.txt"; exit $? ;;
      list-sessions)
        cat "$here/sessions.txt" 2>/dev/null; exit 0 ;;
      show-options)
        [[ "$*" == *"-sv terminal-overrides"* ]] && cat "$here/overrides.txt" 2>/dev/null; exit 0 ;;
      set-option)
        if [[ "$2" == "-sa" && "$3" == "terminal-overrides" ]]; then
          printf '%s\\n' "${4#,}" >> "$here/overrides.txt"
        fi
        exit 0 ;;
      -V)
        [[ -f "$here/version" ]] && printf 'tmux %s\\n' "$(cat "$here/version")"; exit 0 ;;
      display-message)
        # tmux 2.9 and later expand #{T:@pgai_dashboard} to the marker's
        # value (1 once create.sh has set it); an older tmux expands the
        # unknown modifier to nothing.
        if [[ "$*" == *'#{T:@pgai_dashboard}'* && -f "$here/version" ]]; then
          version="$(cat "$here/version")"; major="${version%%.*}"; minor="${version#*.}"
          minor="${minor%%[!0-9]*}"
          (( major > 2 || (major == 2 && ${minor:-0} >= 9) )) && printf '1\\n'
        fi
        exit 0 ;;
    esac
    exit 0
""")


def _install_stub(tmp_path: pathlib.Path) -> pathlib.Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "tmux"
    stub.write_text(_TMUX_STUB, encoding="utf-8")
    stub.chmod(0o755)
    return bin_dir


def _env(tmp_path: pathlib.Path, root: pathlib.Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "TMUX", "TMUX_PANE", "PGAI_DASHBOARD_SESSION_NAME")
    }
    env.update(
        PATH=f"{tmp_path / 'bin'}:{env.get('PATH', '/usr/bin:/bin')}",
        KANBAN_ROOT=str(root),
        PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
        PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp"),
    )
    return env


def _calls(bin_dir: pathlib.Path) -> list[str]:
    log = bin_dir / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# ---------------------------------------------------------------------------
# (A) kill.sh
# ---------------------------------------------------------------------------


def _registry_records(tmp_path: pathlib.Path, root: pathlib.Path, pane_ids: list[str]) -> dict[str, pathlib.Path]:
    """Write a loop-registry record for each pane id, at the path its cadence loop writes it.

    The path comes from the loop's own dashboard_cadence_loop_registry_path,
    under the same state folder kill.sh resolves, so the record names are the
    sanitised ones a running loop leaves ("%12" -> "_12"), never the raw id.
    """
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; shift; for pane; do dashboard_cadence_loop_registry_path "$pane"; done',
            "registry-paths",
            str(_CADENCE_SH),
            *pane_ids,
        ],
        capture_output=True,
        text=True,
        env=_env(tmp_path, root),
        timeout=60,
        check=True,
    )
    records = dict(zip(pane_ids, map(pathlib.Path, result.stdout.splitlines()), strict=True))
    for pane, record in records.items():
        assert record.name != pane, f"the loop names {pane}'s record by its sanitised id: {record}"
        record.write_text("4242\n", encoding="utf-8")
    return records


def _two_dashboards(
    tmp_path: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, dict[str, pathlib.Path]]:
    root = tmp_path / "root"
    root.mkdir()
    bin_dir = _install_stub(tmp_path)
    (bin_dir / "sessions.txt").write_text("dash-a\t1\ndash-b\t1\n", encoding="utf-8")
    (bin_dir / "panes-dash-a").write_text("%1\n%2\n", encoding="utf-8")
    (bin_dir / "panes-dash-b").write_text("%3\n", encoding="utf-8")
    dash = root / "logs" / "dashboard"
    for session, labels in (("dash-a", ["main.0", "main.1"]), ("dash-b", ["main.0"])):
        armed = dash / "armed" / session
        armed.mkdir(parents=True)
        for label in labels:
            (armed / label).touch()
    loops = _registry_records(tmp_path, root, ["%1", "%2", "%3"])
    (dash / "snapshots").mkdir()
    (dash / "snapshots" / "board.snap").write_text("x\n", encoding="utf-8")
    return root, bin_dir, dash, loops


def _kill(tmp_path: pathlib.Path, root: pathlib.Path, session: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(_KILL_SH), "--kanban-root", str(root), "--session", session],
        capture_output=True,
        text=True,
        env=_env(tmp_path, root),
        timeout=60,
    )


def test_killing_one_dashboard_leaves_the_other_dashboards_state(tmp_path: pathlib.Path) -> None:
    root, bin_dir, dash, loops = _two_dashboards(tmp_path)

    result = _kill(tmp_path, root, "dash-a")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (dash / "armed" / "dash-a").exists(), "the killed session's armed folder is removed"
    assert not loops["%1"].exists() and not loops["%2"].exists(), sorted(os.listdir(dash / "loops"))
    assert (dash / "armed" / "dash-b" / "main.0").exists(), "B's armed folder must survive A's kill"
    assert loops["%3"].exists(), "B's loop entry must survive A's kill"
    assert (dash / "snapshots" / "board.snap").exists(), "shared state stays while a dashboard remains"
    assert not any(call.startswith("bind-key") for call in _calls(bin_dir)), _calls(bin_dir)


def test_killing_the_last_dashboard_removes_the_shared_folder_and_restores_prefix_p(tmp_path: pathlib.Path) -> None:
    root, bin_dir, dash, _loops = _two_dashboards(tmp_path)
    assert _kill(tmp_path, root, "dash-a").returncode == 0

    result = _kill(tmp_path, root, "dash-b")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not dash.exists(), "with no dashboard left the shared dashboard folder goes"
    assert "bind-key -T prefix p previous-window" in _calls(bin_dir), _calls(bin_dir)


@pytest.fixture
def private_tmux(tmp_path: pathlib.Path) -> Iterator[pathlib.Path]:
    """A bin dir whose `tmux` runs the real tmux on a private server; the server is killed afterwards."""
    guard = try_resolve_binary("tmux")
    socket_name = f"pgai-session-state-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        if not guard.resolved:
            narrate_binary_skip("tmux", label="dashboard-session-scoped-state")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        wrapper = bin_dir / "tmux"
        wrapper.write_text(
            f'#!/bin/bash\nexec {shlex.quote(guard.path)} -L {shlex.quote(socket_name)} -f /dev/null "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        yield bin_dir
    finally:
        teardown_private_tmux(guard, socket_name)


def test_kill_removes_each_killed_panes_registry_record_on_a_real_tmux_server(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    env = _env(tmp_path, root)

    def tmux(*args: str) -> str:
        return subprocess.run(
            [str(private_tmux / "tmux"), *args], capture_output=True, text=True, env=env, timeout=10, check=True
        ).stdout

    tmux("new-session", "-d", "-s", "dash-a", "-x", "80", "-y", "24")
    tmux("split-window", "-t", "dash-a")
    tmux("new-session", "-d", "-s", "dash-b", "-x", "80", "-y", "24")
    panes = {}
    for session in ("dash-a", "dash-b"):
        tmux("set-option", "-t", session, "@pgai_dashboard", "1")
        panes[session] = tmux("list-panes", "-s", "-t", session, "-F", "#{pane_id}").split()
    assert len(panes["dash-a"]) == 2 and len(panes["dash-b"]) == 1, panes
    loops = _registry_records(tmp_path, root, panes["dash-a"] + panes["dash-b"])
    dash = root / "logs" / "dashboard"

    result = _kill(tmp_path, root, "dash-a")

    assert result.returncode == 0, result.stdout + result.stderr
    left = sorted(os.listdir(dash / "loops"))
    assert not any(loops[pane].exists() for pane in panes["dash-a"]), f"killed panes' records remain: {left}"
    assert all(loops[pane].exists() for pane in panes["dash-b"]), f"the surviving session's records go: {left}"

    result = _kill(tmp_path, root, "dash-b")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not dash.exists(), "with no dashboard left the shared dashboard folder goes"


# ---------------------------------------------------------------------------
# (C) exact session names
# ---------------------------------------------------------------------------

_ATTACH_SH = _TEAM_DIR / "scripts" / "dashboard" / "attach.sh"
_DETACH_SH = _TEAM_DIR / "scripts" / "dashboard" / "detach.sh"


def _only_a_longer_named_session(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    root = tmp_path / "root"
    root.mkdir()
    bin_dir = _install_stub(tmp_path)
    (bin_dir / "sessions.txt").write_text("dash-dev\t1\n", encoding="utf-8")
    (bin_dir / "panes-dash-dev").write_text("%7\n", encoding="utf-8")
    return root, bin_dir


def _session_script(tmp_path: pathlib.Path, root: pathlib.Path, script: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(script), "--kanban-root", str(root), "--session", "dash"],
        capture_output=True,
        text=True,
        env=_env(tmp_path, root),
        timeout=60,
    )


def test_kill_never_kills_a_session_whose_name_only_starts_with_the_target(tmp_path: pathlib.Path) -> None:
    root, bin_dir = _only_a_longer_named_session(tmp_path)

    result = _session_script(tmp_path, root, _KILL_SH)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "does not exist" in result.stdout, result.stdout
    assert (bin_dir / "sessions.txt").read_text(encoding="utf-8") == "dash-dev\t1\n"


def test_attach_and_detach_never_reach_a_session_whose_name_only_starts_with_the_target(
    tmp_path: pathlib.Path,
) -> None:
    root, bin_dir = _only_a_longer_named_session(tmp_path)

    attach = _session_script(tmp_path, root, _ATTACH_SH)
    detach = _session_script(tmp_path, root, _DETACH_SH)

    assert attach.returncode == 1 and "does not exist" in attach.stderr, attach.stdout + attach.stderr
    assert detach.returncode == 0 and "does not exist" in detach.stdout, detach.stdout + detach.stderr
    assert not (bin_dir / "attached.txt").exists() and not (bin_dir / "detached.txt").exists(), _calls(bin_dir)


def test_create_sh_checks_and_attaches_its_session_by_exact_name() -> None:
    text = _CREATE_SH.read_text(encoding="utf-8")
    calls = re.findall(r"tmux (?:has-session|attach-session) -t (\S+)", text)
    assert calls, "create.sh checks for its session"
    assert set(calls) == {'"=$SESSION_NAME"'}, calls
    assert re.findall(r'dashboard_attach_session (\S+)', text) == ['"$SESSION_NAME"', '"$SESSION_NAME"']
    helper = _SESSION_NAME_SH.read_text(encoding="utf-8")
    assert set(re.findall(r"tmux (?:switch-client|attach-session) -t (\S+)", helper)) == {'"=${session_name}"'}


def _create_against_existing_session(tmp_path: pathlib.Path, bin_dir: pathlib.Path) -> dict[str, str]:
    """Start a session named "dash" on the private server, as a build that stopped after new-session leaves it."""
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env = _env(tmp_path, root)
    subprocess.run(
        [str(bin_dir / "tmux"), "new-session", "-d", "-s", "dash", "-x", "80", "-y", "24"],
        env=env,
        timeout=10,
        check=True,
    )
    return env


def test_create_reports_a_session_whose_build_stopped_after_new_session(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path
) -> None:
    env = _create_against_existing_session(tmp_path, private_tmux)
    root = tmp_path / "root"

    result = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(root), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "dashboard_create.session_incomplete" in result.stderr, result.stderr
    assert f"{root}/scripts/dashboard/kill.sh --session dash && {root}/scripts/dashboard/create.sh" in result.stderr
    assert "attaching" not in result.stdout, result.stdout


def test_create_attaches_to_a_session_whose_build_finished(tmp_path: pathlib.Path, private_tmux: pathlib.Path) -> None:
    env = _create_against_existing_session(tmp_path, private_tmux)
    subprocess.run(
        [str(private_tmux / "tmux"), "set-option", "-t", "dash", "@pgai_build_complete", "1"],
        env=env,
        timeout=10,
        check=True,
    )

    result = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(tmp_path / "root"), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    # The attach itself needs a terminal this test does not have; reaching it is the behaviour under test.
    assert "Session 'dash' already exists \u2014 attaching." in result.stdout, result.stdout + result.stderr
    assert "session_incomplete" not in result.stderr, result.stderr


def test_attach_reports_a_session_whose_build_stopped_after_new_session(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path
) -> None:
    env = _create_against_existing_session(tmp_path, private_tmux)
    root = tmp_path / "root"

    result = subprocess.run(
        ["bash", str(_ATTACH_SH), "--kanban-root", str(root), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "dashboard_attach.session_incomplete" in result.stderr, result.stderr
    assert f"{root}/scripts/dashboard/kill.sh --session dash && {root}/scripts/dashboard/create.sh" in result.stderr
    assert "Attaching" not in result.stdout, result.stdout


def test_attach_attaches_to_a_session_whose_build_finished(tmp_path: pathlib.Path, private_tmux: pathlib.Path) -> None:
    env = _create_against_existing_session(tmp_path, private_tmux)
    subprocess.run(
        [str(private_tmux / "tmux"), "set-option", "-t", "dash", "@pgai_build_complete", "1"],
        env=env,
        timeout=10,
        check=True,
    )

    result = subprocess.run(
        ["bash", str(_ATTACH_SH), "--kanban-root", str(tmp_path / "root"), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    # The attach itself needs a terminal this test does not have; reaching it is the behaviour under test.
    assert "Attaching to session 'dash'..." in result.stdout, result.stdout + result.stderr
    assert "session_incomplete" not in result.stderr, result.stderr


@pytest.fixture
def client_in_another_session(tmp_path: pathlib.Path, private_tmux: pathlib.Path) -> Iterator[dict[str, str]]:
    """A finished dashboard session "dash" and a tmux client attached to
    another session, "other", on the private server; yields the environment
    of a shell inside "other" ($TMUX and $TMUX_PANE set)."""
    script_bin = try_resolve_binary("script")
    if not script_bin.resolved:
        narrate_binary_skip("script", label="dashboard-switch-client")
    env = _create_against_existing_session(tmp_path, private_tmux)
    tmux = str(private_tmux / "tmux")
    for args in (("set-option", "-t", "dash", "@pgai_build_complete", "1"), ("new-session", "-d", "-s", "other")):
        subprocess.run([tmux, *args], env=env, timeout=10, check=True)
    client = subprocess.Popen(
        [script_bin.path, "-qfc", f"{shlex.quote(tmux)} attach-session -t =other", str(tmp_path / "client.typescript")],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**env, "TERM": "xterm"},
    )
    try:
        deadline = time.monotonic() + 10
        while _clients(tmux, env) != ["other"]:
            assert time.monotonic() < deadline, "the tmux client never attached to 'other'"
            time.sleep(0.1)
        pane, socket = (_display(tmux, env, fmt) for fmt in ("#{pane_id}", "#{socket_path}"))
        yield {**env, "TMUX": f"{socket},1,0", "TMUX_PANE": pane}
    finally:
        client.kill()
        client.wait(timeout=10)


def _display(tmux: str, env: dict[str, str], fmt: str) -> str:
    result = subprocess.run(
        [tmux, "display-message", "-p", "-t", "=other", fmt], env=env, capture_output=True, text=True, timeout=10
    )
    return result.stdout.strip()


def _clients(tmux: str, env: dict[str, str]) -> list[str]:
    result = subprocess.run(
        [tmux, "list-clients", "-F", "#{client_session}"], env=env, capture_output=True, text=True, timeout=10
    )
    return result.stdout.split()


@pytest.mark.parametrize("script", [_ATTACH_SH, _CREATE_SH], ids=["attach", "create"])
def test_inside_another_tmux_session_the_client_is_switched_to_the_dashboard(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path, client_in_another_session: dict[str, str], script
) -> None:
    env = client_in_another_session

    result = subprocess.run(
        ["bash", str(script), "--kanban-root", str(tmp_path / "root"), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Switching this tmux client to session 'dash'" in result.stdout, result.stdout
    assert "nested" not in result.stderr, result.stderr
    assert _clients(str(private_tmux / "tmux"), env) == ["dash"]


def test_create_sets_the_build_complete_marker_as_its_last_build_step() -> None:
    text = _CREATE_SH.read_text(encoding="utf-8")
    marker = text.index('tmux set-option -t "$SESSION_NAME" @pgai_build_complete 1')
    assert marker > text.rindex("dashboard_install_board_reflow_hook"), "the marker is set after every build step"
    assert text.index('dashboard_attach_session "$SESSION_NAME"', marker) > marker


# ---------------------------------------------------------------------------
# (F) a session of another install
# ---------------------------------------------------------------------------

_DEFAULT_SESSION = "pgai-kanban-dashboard"
_SESSION_SCRIPTS = {"create": _CREATE_SH, "attach": _ATTACH_SH, "detach": _DETACH_SH, "kill": _KILL_SH}


def _default_session_stamped(tmp_path: pathlib.Path, bin_dir: pathlib.Path, stamp: str) -> dict[str, str]:
    """Start a finished dashboard session under the default name on the
    private server, stamped with *stamp* as its install's kanban root."""
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env = _env(tmp_path, root)
    tmux = str(bin_dir / "tmux")
    subprocess.run(
        [tmux, "new-session", "-d", "-s", _DEFAULT_SESSION, "-x", "80", "-y", "24"], env=env, timeout=10, check=True
    )
    for option, value in (("@pgai_kanban_root", stamp), ("@pgai_build_complete", "1"), ("@pgai_dashboard", "1")):
        subprocess.run([tmux, "set-option", "-t", _DEFAULT_SESSION, option, value], env=env, timeout=10, check=True)
    return env


def _default_session_script(script: str, root: pathlib.Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run *script* for *root* with no --session: no environment override and
    no kanban.cfg, so it resolves the default session name."""
    return subprocess.run(
        ["bash", str(_SESSION_SCRIPTS[script]), "--kanban-root", str(root)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize("script", sorted(_SESSION_SCRIPTS))
def test_a_session_stamped_with_another_installs_root_is_refused_and_left_running(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path, script: str
) -> None:
    other_root = tmp_path / "other-install"
    env = _default_session_stamped(tmp_path, private_tmux, str(other_root))
    root = tmp_path / "root"

    result = _default_session_script(script, root, env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert f"error:   dashboard_{script}.session_of_another_install" in result.stderr, output
    assert str(other_root) in result.stderr, output
    (remedy,) = [line for line in result.stderr.splitlines() if line.startswith("remedy:")]
    assert f"{root}/scripts/dashboard/{script}.sh --session {_DEFAULT_SESSION}-root" in remedy, remedy
    assert f"session_name = {_DEFAULT_SESSION}-root under [dashboard] in {root}/kanban.cfg" in remedy, remedy
    assert "<" not in remedy, remedy
    alive = subprocess.run(
        [str(private_tmux / "tmux"), "has-session", "-t", f"={_DEFAULT_SESSION}"], env=env, timeout=10
    )
    assert alive.returncode == 0, "the other install's session must be left running"


@pytest.mark.parametrize(
    ("script", "reached"),
    [
        ("create", "already exists \u2014 attaching."),
        ("attach", f"Attaching to session '{_DEFAULT_SESSION}'..."),
        ("detach", f"Detached all clients from session '{_DEFAULT_SESSION}'."),
        ("kill", f"Killed session '{_DEFAULT_SESSION}'."),
    ],
)
def test_a_session_stamped_with_this_installs_root_is_acted_on(
    tmp_path: pathlib.Path, private_tmux: pathlib.Path, script: str, reached: str
) -> None:
    # The stamp spells the same root with a trailing slash; it is still this install's.
    env = _default_session_stamped(tmp_path, private_tmux, f"{tmp_path / 'root'}/")

    result = _default_session_script(script, tmp_path / "root", env)

    # create and attach end in an attach this test has no terminal for; reaching it is the behaviour under test.
    assert reached in result.stdout, result.stdout + result.stderr
    assert "session_of_another_install" not in result.stderr, result.stderr


def test_killing_this_installs_last_dashboard_keeps_prefix_p_while_another_installs_runs(
    tmp_path: pathlib.Path,
) -> None:
    root, bin_dir, dash, _loops = _two_dashboards(tmp_path)
    (bin_dir / "sessions.txt").write_text(f"dash-a\t1\t{root}\ndash-x\t1\t{tmp_path / 'other-install'}\n", encoding="utf-8")

    result = _kill(tmp_path, root, "dash-a")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not dash.exists(), "with no dashboard of this install left, this install's dashboard folder goes"
    bindings = [call for call in _calls(bin_dir) if call.startswith("bind-key")]
    assert bindings == [], "another install's dashboard still needs the prefix+p toggle"


# ---------------------------------------------------------------------------
# (B) create.sh session options
# ---------------------------------------------------------------------------


def _extract(names: list[str]) -> str:
    alternation = "|".join(re.escape(name) for name in names)
    return textwrap.dedent(f"""\
        eval "$(awk '
            /^({alternation})\\(\\)/ {{ found=1; depth=0 }}
            found {{
                print
                n = split($0, a, "")
                for (i = 1; i <= n; i++) {{
                    if (a[i] == "{{") depth++
                    if (a[i] == "}}") {{ depth--; if (depth == 0) found=0 }}
                }}
            }}
        ' '{_CREATE_SH}')"
    """)


def test_session_options_are_session_scoped_and_overrides_are_added_once(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    bin_dir = _install_stub(tmp_path)
    script = (
        "set -euo pipefail\n"
        "DASHBOARD_TMUX_ACTIVE_WINDOW_STYLE='#[fg=white,bold]'\n"
        + _extract(["dashboard_apply_session_options", "dashboard_apply_window_status_style"])
        + "dashboard_apply_session_options dash-a 5\n"
        + "dashboard_apply_window_status_style dash-a\n"
        + "dashboard_apply_session_options dash-a 5\n"
    )
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=_env(tmp_path, root), timeout=60
    )
    assert result.returncode == 0, result.stderr

    calls = [call for call in _calls(bin_dir) if call.startswith("set-option")]
    assert calls, "the option functions must set options"
    global_sets = [call for call in calls if re.search(r"(^|\s)-g[a-z]*(\s|$)", call)]
    assert global_sets == [], f"no option may be set server-wide with -g: {global_sets}"
    for option in (
        "status 3",
        "status-style",
        "status-interval",
        "status-format[0]",
        "status-format[1]",
        "status-format[2]",
        "default-terminal",
        "@pgai_dashboard 1",
    ):
        assert any(call.startswith(f"set-option -t dash-a {option}") for call in calls), (option, calls)
    overrides = [call for call in calls if "terminal-overrides" in call]
    assert overrides == [
        "set-option -sa terminal-overrides ,xterm-256color:Tc",
        "set-option -sa terminal-overrides ,xterm-256color:RGB",
    ], f"each override is appended once over two runs: {overrides}"


def test_create_sh_sets_no_global_option_and_binds_prefix_p_conditionally() -> None:
    lines = [line for line in _CREATE_SH.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(lines)
    assert not re.search(r"tmux set-option[^\n]*\s-g[a-z]*\s", text), "create.sh must not set a global option"
    binding = re.search(r"tmux bind-key -T prefix p (.*)", text)
    assert binding, "create.sh binds prefix+p"
    assert binding.group(1).startswith("if-shell -F '#{@pgai_dashboard}'"), binding.group(0)
    assert (
        "previous-window" in text[binding.start() : binding.start() + 400]
    ), "outside a dashboard session prefix+p must stay previous-window"


# ---------------------------------------------------------------------------
# (D) create.sh status bar clock
# ---------------------------------------------------------------------------

_CADENCE_REDRAW_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "cadence_redraw.sh"
_PERIODIC_BAR = "#[bg=#1a1a1a,fg=colour250]#{@pgai_status_bottom}#[default]"
_TMUX_CLOCK_BAR = "#[bg=#1a1a1a,fg=colour250]#{T:@pgai_status_bottom}#[default]"


def _status_bar(
    tmp_path: pathlib.Path, version: str, env_value: str | None, cfg_value: str | None
) -> tuple[str, list[str]]:
    """Run create.sh's session-option and status-loop functions against the
    stub tmux reporting *version*; return status-format[2] as set and the
    argv the status loop was started with."""
    root = tmp_path / "root"
    root.mkdir()
    if cfg_value is not None:
        (root / "kanban.cfg").write_text(f"[dashboard]\nredraw_on_change = {cfg_value}\n", encoding="utf-8")
    bin_dir = _install_stub(tmp_path)
    (bin_dir / "version").write_text(f"{version}\n", encoding="utf-8")
    script_dir = tmp_path / "dashboard"
    script_dir.mkdir()
    argv_file = tmp_path / "loop-argv"
    loop = script_dir / "status-bottom-loop.sh"
    loop.write_text(
        f'#!/bin/bash\nprintf "%s\\n" "$@" > {shlex.quote(str(argv_file))}.part\n'
        f"mv {shlex.quote(str(argv_file))}.part {shlex.quote(str(argv_file))}\n",
        encoding="utf-8",
    )
    loop.chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f"source {shlex.quote(str(_CADENCE_REDRAW_SH))}\n"
        f"SCRIPT_DIR={shlex.quote(str(script_dir))}\n"
        "DASHBOARD_TMUX_ACTIVE_WINDOW_STYLE='#[fg=white,bold]'\n"
        "DASHBOARD_STATUS_BAR_CLOCK_BY_TMUX=0\n"
        + _extract(
            ["dashboard_status_bar_clock_by_tmux", "dashboard_apply_session_options", "dashboard_start_status_loop"]
        )
        + "dashboard_apply_session_options dash-a 5\n"
        + 'dashboard_start_status_loop dash-a 5 "$KANBAN_ROOT"\n'
    )
    env = _env(tmp_path, root)
    env.pop("PGAI_DASHBOARD_REDRAW_ON_CHANGE", None)
    if env_value is not None:
        env["PGAI_DASHBOARD_REDRAW_ON_CHANGE"] = env_value
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    deadline = time.monotonic() + 20
    while not argv_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert argv_file.exists(), "create.sh never started the status loop"
    prefix = "set-option -t dash-a status-format[2] "
    formats = [call[len(prefix) :] for call in _calls(bin_dir) if call.startswith(prefix)]
    assert len(formats) == 1, f"status-format[2] is set exactly once: {formats}"
    return formats[0], argv_file.read_text(encoding="utf-8").splitlines()


def _loop_argv(tmp_path: pathlib.Path, *renderer_args: str, redraw: list[str]) -> list[str]:
    return [
        "--session",
        "dash-a",
        "--interval",
        "5",
        "--option",
        "@pgai_status_bottom",
        *redraw,
        "--",
        str(tmp_path / "dashboard" / "status-bottom.sh"),
        *renderer_args,
        str(tmp_path / "root"),
    ]


def test_a_tmux_with_the_t_modifier_draws_the_bar_clock(tmp_path: pathlib.Path) -> None:
    bar, argv = _status_bar(tmp_path, "3.2a", None, None)
    assert bar == _TMUX_CLOCK_BAR
    assert argv == _loop_argv(tmp_path, "--tmux-format", redraw=["--redraw", "change+slow"])


@pytest.mark.parametrize(
    ("version", "env_value", "cfg_value"),
    [
        ("2.8", None, None),
        ("3.2a", "false", None),
        ("3.2a", None, "false"),
    ],
    ids=["tmux-without-t-modifier", "off-switch-in-environment", "off-switch-in-kanban-cfg"],
)
def test_without_the_tmux_clock_the_bar_and_loop_are_the_periodic_ones(
    tmp_path: pathlib.Path, version: str, env_value: str | None, cfg_value: str | None
) -> None:
    bar, argv = _status_bar(tmp_path, version, env_value, cfg_value)
    assert bar == _PERIODIC_BAR
    assert argv == _loop_argv(tmp_path, redraw=[])


# ---------------------------------------------------------------------------
# (G) create.sh session names tmux would rename, and the pane-timeout remedy
# ---------------------------------------------------------------------------


def _stub_root(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, dict[str, str]]:
    """(kanban root, stub bin dir, env): a root whose scripts/ is this tree's,
    so a remedy naming <root>/scripts/dashboard/... runs as printed."""
    bin_dir = _install_stub(tmp_path)
    (bin_dir / "sessions.txt").write_text("", encoding="utf-8")
    (bin_dir / "version").write_text("3.4\n", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    (root / "scripts").symlink_to(_TEAM_DIR / "scripts")
    return root, bin_dir, _env(tmp_path, root)


def _contract_fields(stderr: str) -> dict[str, str]:
    return dict(m.groups() for m in re.finditer(r"^(error|message|remedy):\s+(.*)$", stderr, flags=re.M))


@pytest.mark.parametrize(
    ("name", "source"),
    [("kb.1", "flag"), ("kb:1", "flag"), ("kb.1", "env"), ("a.b:c", "cfg")],
)
def test_create_refuses_a_session_name_tmux_would_rename_before_any_tmux_call(
    tmp_path: pathlib.Path, name: str, source: str
) -> None:
    root, bin_dir, env = _stub_root(tmp_path)
    argv = ["bash", str(_CREATE_SH), "--kanban-root", str(root)]
    if source == "flag":
        argv += ["--session", name]
    elif source == "env":
        env["PGAI_DASHBOARD_SESSION_NAME"] = name
    else:
        (root / "kanban.cfg").write_text(f"[dashboard]\nsession_name = {name}\n", encoding="utf-8")

    result = subprocess.run(argv, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)

    assert result.returncode == 1, result.stdout + result.stderr
    fields = _contract_fields(result.stderr)
    assert fields.get("error") == "dashboard_create.session_name_invalid", result.stderr
    assert f"'{name}'" in fields["message"], fields["message"]
    safe = name.replace(".", "-").replace(":", "-")
    assert fields["remedy"] == f"{root}/scripts/dashboard/create.sh --session {safe}", fields["remedy"]
    assert _calls(bin_dir) == [], "nothing may reach tmux before the name is refused"
    assert not (root / "logs").exists(), "nothing may be created before the name is refused"


def test_pane_timeout_remedy_kills_and_rebuilds_the_same_session_with_a_longer_bound(tmp_path: pathlib.Path) -> None:
    root, bin_dir, env = _stub_root(tmp_path)
    env["PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS"] = "1"

    # The stub runs no pane, so no pane ever reports armed and the build
    # stops at its all-armed handshake.
    first = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(root), "--session", "half"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )

    assert first.returncode == 1, first.stdout + first.stderr
    fields = _contract_fields(first.stderr)
    assert fields.get("error") == "dashboard_create.pane_arm_timeout", first.stderr
    rebuild = (
        f"{root}/scripts/dashboard/kill.sh --session half && "
        f"PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS=2 {root}/scripts/dashboard/create.sh --session half"
    )
    assert fields["remedy"].endswith(rebuild), fields["remedy"]

    # Run as printed against the half-built session: kill.sh removes it and
    # create.sh rebuilds the same session under the doubled bound.
    (bin_dir / "sessions.txt").write_text("half\t1\n", encoding="utf-8")
    (bin_dir / "calls.log").write_text("", encoding="utf-8")
    del env["PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS"]
    second = subprocess.run(
        ["bash", "-c", rebuild], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120
    )

    calls = _calls(bin_dir)
    assert "kill-session -t =half" in calls, calls
    assert any(c.startswith("new-session -d -s half ") for c in calls), calls
    assert calls.index("kill-session -t =half") < next(i for i, c in enumerate(calls) if c.startswith("new-session"))
    assert "session_incomplete" not in second.stderr, second.stderr
    assert "gave up after 2s" in second.stderr, second.stderr


# ---------------------------------------------------------------------------
# (H) create.sh's tmux version floor
# ---------------------------------------------------------------------------

_TMUX_FLOOR_REFUSAL = "tmux >= 3.1 required"


@pytest.mark.parametrize("version", ["3.3a", "next-3.4"], ids=["patch-release", "development-build"])
def test_create_reads_a_tmux_version_above_the_floor_and_carries_on(tmp_path: pathlib.Path, version: str) -> None:
    root, bin_dir, env = _stub_root(tmp_path)
    (bin_dir / "version").write_text(f"{version}\n", encoding="utf-8")
    # The stub runs no pane, so a build past the floor stops at its all-armed handshake.
    env["PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS"] = "1"
    result = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(root), "--session", "floor"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    assert _TMUX_FLOOR_REFUSAL not in result.stderr, result.stderr
    assert any(call.startswith("new-session") for call in _calls(bin_dir)), "past the floor the session is built"


def test_create_refuses_a_tmux_below_the_floor_naming_the_version_read(tmp_path: pathlib.Path) -> None:
    root, bin_dir, env = _stub_root(tmp_path)
    (bin_dir / "version").write_text("3.0\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(root), "--session", "floor"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{_TMUX_FLOOR_REFUSAL} (found 3.0)" in result.stderr, result.stderr
    assert not any(call.startswith("new-session") for call in _calls(bin_dir)), _calls(bin_dir)
