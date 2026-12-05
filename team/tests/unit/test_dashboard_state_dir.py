"""
test_dashboard_state_dir.py
===========================
The dashboard state folder (team/scripts/dashboard/lib/state_dir.sh):

  1. dashboard_state_dir resolves <kanban root>/logs/dashboard[/<subpath>]
     from PGAI_AGENT_KANBAN_ROOT_PATH, creating it, and creates nothing
     under the temp root; with the root unset it is the install root the
     library sits in (three folders up).
  2. dashboard_state_remove removes the state folder or a path inside it,
     and keeps the kanban root's logs/ folder.
  3. dashboard_state_remove refuses -- error key, message and a remedy that
     runs as printed -- every path outside the state folder: the kanban
     root, logs/, a sibling with the same prefix, a '..' escape, a symlink
     leading out, a blank path; and removes nothing.
  4. A kanban root whose logs/ cannot be created: the state folder moves to
     <temp root>/dashboard-state/<root key> with one stderr line naming the
     folder it could not create, every later call resolves there quietly,
     and create.sh goes on to build the windows after its first.
  5. Live loops on a private tmux server (tmux -L, never the default
     socket): the armed markers, loop registry entries, gather stamps,
     snapshots, pane debug logs and board-reflow lock folder are all under
     <kanban root>/logs/dashboard and nothing is under <temp root>/dashboard;
     removing the whole temp root changes no pane's rendered frame on the
     ticks that follow.
"""

from __future__ import annotations

import os
import pathlib
import shlex
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator

import pytest
from tests.fixtures.binary_guard import narrate_binary_skip, teardown_private_tmux, try_resolve_binary

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_DASHBOARD_DIR = _TEAM_DIR / "scripts" / "dashboard"
_STATE_DIR_SH = _DASHBOARD_DIR / "lib" / "state_dir.sh"
_PANE_READINESS_SH = _DASHBOARD_DIR / "lib" / "pane_readiness.sh"
_SNAPSHOT_SH = _DASHBOARD_DIR / "lib" / "snapshot.sh"
_CADENCE_SH = _DASHBOARD_DIR / "lib" / "cadence.sh"
_CADENCE_LOOP_SH = _DASHBOARD_DIR / "cadence-loop.sh"
_CREATE_SH = _DASHBOARD_DIR / "create.sh"
_BOARD_REFLOW_SH = _DASHBOARD_DIR / "board-reflow.sh"

_REFUSAL_KEY = "dashboard-state.remove-outside-state-folder"
_WAIT_SECONDS = 60


def _env(kanban_root: pathlib.Path | None, temp_root: pathlib.Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_AGENT_KANBAN_ROOT_PATH", "TMUX", "TMUX_PANE")
    }
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    if kanban_root is not None:
        env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    return env


def _bash(
    script: str, env: dict[str, str], *args: str, lib: pathlib.Path = _STATE_DIR_SH
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "$1"; shift; {script}', "state-dir-test", str(lib), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


@pytest.fixture
def roots(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    kanban_root = tmp_path / "kanban"
    temp_root = tmp_path / "temp"
    kanban_root.mkdir()
    temp_root.mkdir()
    return kanban_root, temp_root


# ---------------------------------------------------------------------------
# 1. Resolution
# ---------------------------------------------------------------------------


def test_the_state_folder_is_under_the_kanban_roots_logs_and_nothing_is_made_under_the_temp_root(roots) -> None:
    kanban_root, temp_root = roots
    result = _bash(
        'dashboard_state_root; dashboard_state_dir; dashboard_state_dir armed/s1; dashboard_state_dir /loops/',
        _env(kanban_root, temp_root),
    )
    assert result.returncode == 0, result.stderr
    state = kanban_root / "logs" / "dashboard"
    assert result.stdout.splitlines() == [str(state), str(state), str(state / "armed" / "s1"), str(state / "loops")]
    assert (state / "armed" / "s1").is_dir() and (state / "loops").is_dir()
    assert list(temp_root.iterdir()) == []


def test_the_loop_registry_gather_stamp_and_pane_debug_log_resolve_in_the_state_folder(roots) -> None:
    kanban_root, temp_root = roots
    result = _bash(
        'dashboard_cadence_loop_registry_path "%12"; dashboard_cadence_gather_stamp_path "%12" 4242; '
        "dashboard_cadence_pane_debug_log_path main.3",
        _env(kanban_root, temp_root),
        lib=_CADENCE_SH,
    )
    assert result.returncode == 0, result.stderr
    state = kanban_root / "logs" / "dashboard"
    assert result.stdout.splitlines() == [
        str(state / "loops" / "_12"),
        str(state / "loops" / "_12.4242.gather"),
        str(state / "logs" / "main.3.log"),
    ]
    assert list(temp_root.iterdir()) == []


def test_a_trailing_slash_on_the_kanban_root_is_dropped(roots) -> None:
    kanban_root, temp_root = roots
    result = _bash("dashboard_state_root", _env(pathlib.Path(f"{kanban_root}/"), temp_root))
    assert result.stdout.strip() == str(kanban_root / "logs" / "dashboard"), result.stdout


def test_without_a_kanban_root_the_state_folder_is_the_install_roots(tmp_path: pathlib.Path) -> None:
    install = tmp_path / "install"
    lib = install / "scripts" / "dashboard" / "lib" / "state_dir.sh"
    lib.parent.mkdir(parents=True)
    shutil.copyfile(_STATE_DIR_SH, lib)
    result = _bash("dashboard_state_dir snapshots", _env(None, tmp_path / "temp"), lib=lib)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(install / "logs" / "dashboard" / "snapshots")
    assert (install / "logs" / "dashboard" / "snapshots").is_dir()


# ---------------------------------------------------------------------------
# 2. Removal
# ---------------------------------------------------------------------------


def test_the_remover_removes_a_path_inside_and_then_the_folder_and_keeps_logs(roots) -> None:
    kanban_root, temp_root = roots
    state = kanban_root / "logs" / "dashboard"
    (state / "armed" / "s1").mkdir(parents=True)
    (state / "armed" / "s1" / "main.0").touch()
    (state / "armed" / "s2").mkdir()
    (kanban_root / "logs" / "cron-pm.log").write_text("kept\n", encoding="utf-8")
    env = _env(kanban_root, temp_root)

    inside = _bash('dashboard_state_remove "$1"', env, str(state / "armed" / "s1"))
    assert inside.returncode == 0, inside.stderr
    assert not (state / "armed" / "s1").exists() and (state / "armed" / "s2").is_dir()

    whole = _bash('dashboard_state_remove "$(dashboard_state_root)"', env)
    assert whole.returncode == 0, whole.stderr
    assert not state.exists()
    assert (kanban_root / "logs" / "cron-pm.log").read_text(encoding="utf-8") == "kept\n"


# ---------------------------------------------------------------------------
# 3. Refusal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["kanban root", "logs folder", "prefix sibling", "dot-dot escape", "symlink out", "blank"],
)
def test_the_remover_refuses_a_path_outside_the_state_folder_and_removes_nothing(roots, target: str) -> None:
    kanban_root, temp_root = roots
    state = kanban_root / "logs" / "dashboard"
    (state / "snapshots").mkdir(parents=True)
    (state / "snapshots" / "x.snap").write_text("x\n", encoding="utf-8")
    sibling = kanban_root / "logs" / "dashboard-old"
    sibling.mkdir()
    outside = temp_root / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    (state / "link").symlink_to(outside)
    path = {
        "kanban root": str(kanban_root),
        "logs folder": str(kanban_root / "logs"),
        "prefix sibling": str(sibling),
        "dot-dot escape": f"{state}/snapshots/../..",
        "symlink out": str(state / "link"),
        "blank": "",
    }[target]
    env = _env(kanban_root, temp_root)

    result = _bash('dashboard_state_remove "$1"', env, path)

    assert result.returncode == 1, result.stdout + result.stderr
    lines = dict(line.split(":", 1) for line in result.stderr.splitlines() if ":" in line)
    assert lines.get("error", "").strip() == _REFUSAL_KEY, result.stderr
    assert str(state) in lines.get("message", ""), result.stderr
    remedy = lines.get("remedy", "").strip()
    assert remedy and "<" not in remedy, result.stderr
    ran = subprocess.run(["bash", "-c", remedy], capture_output=True, text=True, env=env, timeout=30)
    assert ran.returncode == 0, f"the remedy {remedy!r} does not run as printed: {ran.stderr}"
    assert (state / "snapshots" / "x.snap").is_file() and sibling.is_dir() and (outside / "keep").exists()
    assert (state / "link").is_symlink()


# ---------------------------------------------------------------------------
# 4. A kanban root whose logs/ cannot be created
# ---------------------------------------------------------------------------

# A recording tmux: every call is logged beside it, `-V` reports a version
# create.sh accepts, no session exists yet, and everything else succeeds.
_RECORDING_TMUX = """#!/bin/bash
printf '%s\\n' "$*" >> "$(dirname "$0")/calls.log"
case "$1" in
  -V) echo "tmux 3.3a" ;;
  has-session) exit 1 ;;
esac
exit 0
"""


@pytest.fixture
def unwritable_logs(roots) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """A kanban root where <root>/logs cannot be created -- a plain file holds
    the name, which refuses mkdir for every user, root included -- and the
    fallback state folder that root resolves to under the temp root."""
    kanban_root, temp_root = roots
    (kanban_root / "logs").write_text("not a folder\n", encoding="utf-8")
    fallback = temp_root / "dashboard-state" / str(kanban_root).replace("/", "_")
    return kanban_root, temp_root, fallback


def _narration(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "cannot create the state folder" in line]


def test_a_root_whose_logs_cannot_be_created_keeps_the_state_in_the_temp_root(unwritable_logs) -> None:
    kanban_root, temp_root, fallback = unwritable_logs
    env = _env(kanban_root, temp_root)

    first = _bash("dashboard_state_dir armed/s1; dashboard_state_dir loops; dashboard_state_root", env)

    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == [str(fallback / "armed" / "s1"), str(fallback / "loops"), str(fallback)]
    lines = _narration(first.stderr)
    assert len(lines) == 1, first.stderr
    assert str(kanban_root / "logs" / "dashboard") in lines[0] and str(fallback) in lines[0], lines[0]
    assert first.stderr.strip() == lines[0], first.stderr

    later = _bash("dashboard_state_dir snapshots", env)
    assert later.returncode == 0, later.stderr
    assert later.stdout.strip() == str(fallback / "snapshots")
    assert later.stderr == "", later.stderr

    removed = _bash('dashboard_state_remove "$(dashboard_state_root)"', env)
    assert removed.returncode == 0, removed.stderr
    assert not fallback.exists()
    assert (kanban_root / "logs").read_text(encoding="utf-8") == "not a folder\n"


def test_create_goes_past_its_first_window_when_the_roots_logs_cannot_be_created(
    unwritable_logs, tmp_path: pathlib.Path
) -> None:
    kanban_root, temp_root, fallback = unwritable_logs
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "tmux").write_text(_RECORDING_TMUX, encoding="utf-8")
    (bin_dir / "tmux").chmod(0o755)
    env = _env(kanban_root, temp_root)
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}",
        KANBAN_ROOT=str(kanban_root),
        PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS="1",
    )
    env.pop("PGAI_DASHBOARD_SESSION_NAME", None)

    # The recording tmux runs no pane, so no pane ever reports armed and the
    # start ends at its all-armed handshake -- after every window is built.
    result = subprocess.run(
        ["bash", str(_CREATE_SH), "--kanban-root", str(kanban_root), "--session", "dash"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )

    calls = (bin_dir / "calls.log").read_text(encoding="utf-8").splitlines()
    windows = [call.split(" -n ", 1)[1].split()[0] for call in calls if call.startswith("new-window") and " -n " in call]
    assert "operator" in windows and "visibility" in windows, result.stderr
    assert "dashboard_create.pane_arm_timeout" in result.stderr, result.stderr
    lines = _narration(result.stderr)
    assert len(lines) == 1, result.stderr
    assert str(kanban_root / "logs" / "dashboard") in lines[0], lines[0]
    assert "mkdir:" not in result.stderr.replace(lines[0], ""), result.stderr
    assert (fallback / "armed" / "dash").is_dir()


# ---------------------------------------------------------------------------
# 5. Live loops on a private tmux server
# ---------------------------------------------------------------------------


@pytest.fixture
def private_tmux(tmp_path: pathlib.Path) -> Iterator[tuple[pathlib.Path, dict[str, str]]]:
    """A `tmux` on PATH that runs the real tmux on a private server, and the
    environment the server and its panes run under; the server is killed
    and its socket file removed afterwards."""
    guard = try_resolve_binary("tmux")
    socket_name = f"pgai-state-dir-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        if not guard.resolved:
            narrate_binary_skip("tmux", label="dashboard-state-dir")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "tmux"
        wrapper.write_text(
            f'#!/bin/bash\nexec {shlex.quote(guard.path)} -L {shlex.quote(socket_name)} -f /dev/null "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        kanban_root = tmp_path / "kanban"
        temp_root = tmp_path / "temp"
        kanban_root.mkdir()
        temp_root.mkdir()
        env = _env(kanban_root, temp_root)
        env.update(
            PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}",
            TERM="xterm-256color",
            PGAI_DASHBOARD_CADENCE_FORCE_STATE="active",
        )
        yield bin_dir / "tmux", env
    finally:
        teardown_private_tmux(guard, socket_name)


def _wait_until(check, what: str, diagnostic) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.2)
    pytest.fail(f"timed out after {_WAIT_SECONDS}s waiting for {what}\n{diagnostic()}")


def test_live_loops_keep_their_state_in_the_kanban_root_and_survive_removing_the_temp_root(private_tmux) -> None:
    tmux_path, env = private_tmux
    kanban_root = pathlib.Path(env["PGAI_AGENT_KANBAN_ROOT_PATH"])
    temp_root = pathlib.Path(env["PGAI_AGENT_KANBAN_TEMP_DIR"])
    state = kanban_root / "logs" / "dashboard"
    session = f"state-{uuid.uuid4().hex[:6]}"

    def tmux(*args: str) -> str:
        return subprocess.run(
            [str(tmux_path), *args], capture_output=True, text=True, env=env, timeout=10, check=True
        ).stdout

    armed = _bash('dashboard_pane_armed_dir "$1" "$2"', env, str(kanban_root), session, lib=_PANE_READINESS_SH)
    assert armed.returncode == 0, armed.stderr
    armed_dir = pathlib.Path(armed.stdout.strip())

    def pane_command(label: str, text: str) -> str:
        renderer = (
            f"source {shlex.quote(str(_SNAPSHOT_SH))}; "
            f"dashboard_snapshot_render state-dir-{text} 3600 {text} -- printf '%s\\n' {text}"
        )
        loop = shlex.join(
            ["bash", str(_CADENCE_LOOP_SH), "--interval", "1", "--jitter-bound", "0", "--", "bash", "-c", renderer]
        )
        wrapped = _bash(
            'dashboard_pane_wrap_cmd "$1" "$2" "$3"', env, str(armed_dir), label, loop, lib=_PANE_READINESS_SH
        )
        assert wrapped.returncode == 0, wrapped.stderr
        return wrapped.stdout.strip()

    tmux("new-session", "-d", "-s", session, "-n", "w", "-x", "100", "-y", "20")
    tmux("split-window", "-t", f"{session}:w")
    texts = {"w.0": "FRAME-ALPHA", "w.1": "FRAME-BETA"}
    for label, text in texts.items():
        tmux("send-keys", "-t", f"{session}:{label}", pane_command(label, text), "Enter")

    def frame(label: str) -> str:
        return tmux("capture-pane", "-p", "-t", f"{session}:{label}").rstrip("\n")

    def diagnostic() -> str:
        listing = "\n".join(str(p) for p in sorted(kanban_root.rglob("*")))
        logs = "\n".join(f"--- {p.name}\n{p.read_text(errors='replace')}" for p in sorted(state.glob("logs/*.log")))
        return "\n".join(f"--- {label}\n{frame(label)}" for label in texts) + f"\n--- state\n{listing}\n{logs}"

    def settled() -> bool:
        return (
            all(text in frame(label) for label, text in texts.items())
            and sorted(p.name for p in armed_dir.iterdir()) == sorted(texts)
            and len([p for p in (state / "loops").glob("*") if not p.name.endswith((".gather", ".expanded"))]) >= 2
            and len(list((state / "snapshots").glob("*.snap"))) >= 2
            and len(list((state / "logs").glob("w.*.log"))) == 2
        )

    _wait_until(settled, "both panes rendering with their state in the kanban root", diagnostic)
    reflow = subprocess.run(
        ["bash", str(_BOARD_REFLOW_SH), "--window", f"{session}:w"], capture_output=True, text=True, env=env, timeout=30
    )
    assert reflow.returncode == 0, reflow.stderr
    # The reflow takes its lock in the state folder's board-reflow/ (and
    # unlinks it on release, so only the folder is left to see).
    assert (state / "board-reflow").is_dir(), diagnostic()
    assert not (temp_root / "dashboard").exists(), sorted(str(p) for p in temp_root.rglob("*"))

    before = {label: frame(label) for label in texts}
    shutil.rmtree(temp_root)
    removed_at = time.time()

    # Three one-second ticks after the removal: every one re-renders (the
    # default periodic class), so a pane that lost a file it needs paints a
    # failure footer in place of its frame.
    _wait_until(lambda: time.time() - removed_at > 3.5, "three ticks after the removal", diagnostic)
    after = {label: frame(label) for label in texts}
    assert after == before, diagnostic()
    assert not (temp_root / "dashboard").exists(), sorted(str(p) for p in temp_root.rglob("*"))
