"""Tests of tests/conftest.py, loaded into a pytest session of its own that inherits a live install's names."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pgai_agent_kanban.lib.sandbox_env import LIVE_NAMES
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

TEAM = Path(__file__).resolve().parents[3]

PROBE = """
import json, os, pathlib, subprocess

OUT = pathlib.Path(os.environ["PROBE_OUT"])


def test_names(tmp_path):
    (OUT / "names.json").write_text(json.dumps(dict(os.environ)))
    (OUT / "own_tree").write_text(str(tmp_path.parent))


def test_crontab(tmp_path):
    own_home = {**os.environ, "HOME": str(tmp_path)}
    seen = []
    for env in (None, own_home):
        for command in (["crontab"], [os.environ["PGAI_CRONTAB_CMD"]]):
            subprocess.run([*command, "-"], input="1 2 3 4 5 job\\n", text=True, env=env)
            seen.append(subprocess.run([*command, "-l"], capture_output=True, text=True, env=env).stdout)
            subprocess.run([*command, "-r"], env=env)
    (OUT / "crontab.json").write_text(json.dumps(seen))
"""


def _run_session(base: Path, probe: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run *probe* as the one test file of a pytest session with the real conftest."""
    (base / "test_probe.py").write_text(probe, encoding="utf-8")
    scrubbed = build_scrubbed_env(
        home_dir=base / "home",
        extra_path_dirs=[base / "real-bin"],
        extra_env={
            "PYTHONPATH": str(TEAM),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            **env,
        },
    )
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.conftest"]
    return subprocess.run(
        [*command, "--basetemp", str(base / "session"), "--rootdir", str(base), str(base / "test_probe.py")],
        capture_output=True,
        text=True,
        cwd=base,
        env=scrubbed,
        timeout=30,
    )


@dataclasses.dataclass(frozen=True)
class Session:
    """What the tests of one session saw, and the live install its shell named."""

    live: Path
    names: dict[str, str]
    own_tree: Path
    crontabs: list[str]
    real_crontab: Shim


@pytest.fixture(scope="module")
def session(tmp_path_factory) -> Session:
    """One session started from a shell that names a live install and has the real crontab on PATH."""
    base = tmp_path_factory.mktemp("conftest")
    live, out = base / "live", base / "out"
    for folder in (live / "projects/demo/tasks", live / "temp/projects/demo", out, base / "home"):
        folder.mkdir(parents=True)
    real_crontab = RecordingShims(base / "real-bin").add("crontab")
    # Every live name is inherited; the ones a wake exports get the value it gives them.
    inherited = {name: str(live / "inherited" / name) for name in LIVE_NAMES} | {
        "PGAI_TASKS_DIR": str(live / "projects/demo/tasks"),
        "PGAI_PROJECT_ROOT": str(live / "projects/demo"),
        "PP_TEMP_DIR": str(live / "temp/projects/demo"),
        "STOP_FILE": str(live / "STOP"),
        "PGAI_QUEUE_DIR": str(live / "projects/demo/tasks/queues"),
        "PGAI_RELEASE_STATE_PATH": str(live / "projects/demo/release-state.md"),
    }
    done = _run_session(
        base,
        PROBE,
        PROBE_OUT=str(out),
        PGAI_AGENT_KANBAN_ROOT_PATH=str(live),
        KANBAN_ROOT=str(live),
        PGAI_AGENT_KANBAN_TEMP_DIR=str(live / "temp"),
        PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE=str(live / "projects/demo/tasks/CODER-1/logs/git-boundary-guard.jsonl"),
        **inherited,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return Session(
        live=live,
        names=json.loads((out / "names.json").read_text(encoding="utf-8")),
        own_tree=Path((out / "own_tree").read_text(encoding="utf-8")),
        crontabs=json.loads((out / "crontab.json").read_text(encoding="utf-8")),
        real_crontab=real_crontab,
    )


@pytest.mark.rule("TEST-01")
@pytest.mark.parametrize(
    "name",
    [
        "PGAI_AGENT_KANBAN_ROOT_PATH",
        "KANBAN_ROOT",
        "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE",
        "PYTEST_DEBUG_TEMPROOT",
    ],
)
def test_no_name_a_test_inherits_leads_to_the_live_install(session, name):
    value = session.names.get(name)
    assert value is None or Path(value).is_relative_to(session.own_tree)


@pytest.mark.rule("TEST-01", "TEST-33")
def test_every_live_name_is_kept_from_a_test_and_from_a_command_the_sandbox_command_starts(session, tmp_path):
    outside = tmp_path / "live"
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **{name: str(outside / name) for name in LIVE_NAMES},
        },
    )
    sandbox_run = TEAM / "scripts" / "sandbox-run.sh"
    made = subprocess.run(["bash", str(sandbox_run), "--new"], capture_output=True, text=True, env=env, timeout=30)
    assert made.returncode == 0, made.stderr
    ran = subprocess.run(
        ["bash", str(sandbox_run), "--root", made.stdout.strip(), "--", "env", "-0"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert ran.returncode == 0, ran.stderr
    sandboxed = dict(entry.split("=", 1) for entry in ran.stdout.split("\0") if entry)

    assert "PGAI_REQUIREMENTS_DIR" in LIVE_NAMES
    in_sandbox = [name for name in LIVE_NAMES if name in sandboxed]
    in_test = [
        name
        for name in LIVE_NAMES
        if name in session.names and not Path(session.names[name]).is_relative_to(session.own_tree)
    ]
    assert (in_sandbox, in_test) == ([], [])


@pytest.mark.rule("TEST-01")
def test_a_stop_file_a_test_sets_itself_is_the_one_it_reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("STOP_FILE", str(tmp_path / "STOP"))
    assert os.environ["STOP_FILE"] == str(tmp_path / "STOP")


@pytest.mark.rule("TEST-01", "TEST-02")
def test_the_temp_root_a_test_sees_is_its_own_so_a_forced_removal_never_reaches_the_live_one(session):
    assert Path(session.names["PGAI_AGENT_KANBAN_TEMP_DIR"]).is_relative_to(session.own_tree)


@pytest.mark.rule("TEST-01", "WAKE-08")
def test_the_real_crontab_is_never_read_or_written(session):
    assert session.crontabs == ["1 2 3 4 5 job\n"] * 4
    assert session.real_crontab.calls == []


@pytest.mark.rule("TEST-01")
@pytest.mark.parametrize("root_name", ["PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"])
def test_a_project_folder_made_under_the_live_root_fails_the_run_and_is_named(tmp_path, root_name):
    live = tmp_path / "live"
    (live / "projects/before").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    # Made while the file is collected, before any test's own names are set.
    probe = (
        f'import os, pathlib\n(pathlib.Path(os.environ["{root_name}"]) / "projects/stray").mkdir()\n'
        "def test_passes():\n    pass\n"
    )
    done = _run_session(tmp_path, probe, **{root_name: str(live)})
    assert done.returncode == 1
    assert str(live / "projects/stray") in done.stdout + done.stderr
    assert str(live / "projects/before") not in done.stdout + done.stderr


@pytest.mark.rule("TEST-02")
def test_a_session_with_no_temp_root_of_its_own_resolves_one_under_the_runs_scratch_root(tmp_path):
    (tmp_path / "home").mkdir()
    probe = (
        "import os, pathlib\nfrom tests import conftest\n\n\n"
        "def test_root():\n"
        '    pathlib.Path(os.environ["PROBE_OUT"]).write_text(conftest._resolve_pgai_temp_via_shell())\n'
    )
    scratch, answer = tmp_path / "scratch", tmp_path / "answer"
    done = _run_session(tmp_path, probe, PROBE_OUT=str(answer), PGAI_TEST_TEMP_PARENT=str(scratch))
    assert done.returncode == 0, done.stdout + done.stderr
    assert Path(answer.read_text(encoding="utf-8")).is_relative_to(scratch)
