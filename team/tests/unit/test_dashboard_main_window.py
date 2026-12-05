"""
test_dashboard_main_window.py — ``pgai_agent_kanban.dashboard.main_window``,
the one gather behind the main window's header, queues and progress panes.

What is proven here:

  1. The last-shipped list equals data.sh's ``LAST_SHIPPED_*`` keys for the
     same project -- tags with a prefix, more than five tags, annotated and
     lightweight tags, a repository with no release tag, a repository whose
     tag list cannot be read, and an unconfigured, missing or non-git dev
     tree -- and the task counts equal data.sh's.
  2. For a three-project root, the header, queues and progress text drawn
     from one snapshot equals what ``show-multi.sh`` prints in each mode,
     including a pending HALT-AFTER at the kanban root and at project
     scope, and a halt at either scope.
  3. Under a recording git shim the build makes no network git call, and it
     writes nothing under the kanban root.
  4. The verb runs by file path and through ``pp_run_ops``; it refuses a
     missing kanban root dual-channel with nothing on stdout.
  5. The halt summary, the shipped ages and the document reader, case by case.
  6. ``show-multi.sh`` draws its three modes from one shared snapshot: after
     a change to a watched file one build serves the header, queues and
     progress panes, whichever runs first, and each prints what the
     per-mode gather (``redraw_on_change = false``) prints, in colour and
     without, with a pending HALT-AFTER, a project with no release tag and
     a dev tree with an unreadable tag list. The header still reads the
     crontab; one registered project and the off-switch run no build.

Every kanban root and repository is built under tmp_path; every script run
gets a PATH-shadowing git stub that records any network git call.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.dashboard import main_window
from tests.fixtures.dashboard_render_fixture import (
    build_dashboard_project_root,
    clean_subprocess_env,
    run_dashboard_script,
)
from tests.fixtures.git_network_stub import install_git_network_stub

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_DASHBOARD_DIR = _TEAM_DIR / "scripts" / "dashboard"
_MODULE_FILE = _TEAM_DIR / "pgai_agent_kanban" / "dashboard" / "main_window.py"
_TIMEOUT_SECONDS = 60
_OLD_DATE = "2026-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _git(repo: pathlib.Path, *args: str, dated: bool = False) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": _OLD_DATE, "GIT_COMMITTER_DATE": _OLD_DATE} if dated else None
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env)


def _empty_repo(path: pathlib.Path) -> pathlib.Path:
    path.mkdir(parents=True)
    _git(path, "init", "--initial-branch=main")
    _git(path, "config", "user.email", "fixture@example.com")
    _git(path, "config", "user.name", "Main Window Fixture")
    _git(path, "commit", "--allow-empty", "-m", "initial", dated=True)
    return path


def _unreadable_tag_list(path: pathlib.Path) -> pathlib.Path:
    """A repository git opens but whose refs (and so its tag list) it cannot read."""
    _empty_repo(path)
    _git(path, "tag", "v0.1.0")
    _git(path, "pack-refs", "--all")
    with (path / ".git" / "packed-refs").open("a", encoding="utf-8") as handle:
        handle.write("not a packed ref line\n")
    return path


def _set_cfg(project_dir: pathlib.Path, **values: str) -> None:
    cfg = project_dir / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    for key, value in values.items():
        text = re.sub(rf"(?m)^{key}\s*=.*\n", "", text)
        text = text.replace("[project]\n", f"[project]\n{key} = {value}\n", 1)
    cfg.write_text(text, encoding="utf-8")


def _task(tasks: pathlib.Path, task_id: str, state: str, role: str) -> None:
    folder = tasks / task_id
    folder.mkdir(parents=True)
    (folder / "README.md").write_text(f"# Task\n\n## Role\n{role}\n", encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def _add_project(root: pathlib.Path, template: str, name: str, dev_tree: pathlib.Path, priority: str | None) -> None:
    """Register a copy of *template*'s project folder as *name*, reading *dev_tree*."""
    dest = root / "projects" / name
    shutil.copytree(root / "projects" / template, dest)
    shutil.rmtree(dest / "tasks")
    (dest / "tasks" / "queues").mkdir(parents=True)
    for queue in (root / "projects" / template / "tasks" / "queues").glob("*_backlog.md"):
        shutil.copyfile(queue, dest / "tasks" / "queues" / queue.name)
    _set_cfg(dest, project_name=name, dev_tree_path=str(dev_tree))
    section = f"\n[project:{name}]\n" + (f"priority={priority}\n" if priority is not None else "") + "enabled=true\n"
    with (root / "projects.cfg").open("a", encoding="utf-8") as handle:
        handle.write(section)


@pytest.fixture()
def fleet_root(tmp_path):
    """Three registered projects: tagged releases, an unreadable tag list, and no tag at all."""
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="valid")
    root = fixture.kanban_root
    tagged = fixture.project_name
    _set_cfg(root / "projects" / tagged, branch_prefix="ai_")
    for index, tag in enumerate(("ai_v0.2.0", "ai_v0.10.0", "ai_v0.9.1", "ai_v1.0.0", "ai_v1.1.0", "ai_v1.2.0")):
        args = ("tag", "-a", tag, "-m", tag) if index % 2 else ("tag", tag)
        _git(fixture.dev_tree_path, *args, dated=True)
    (root / "projects" / tagged / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nv1.3.0\n\n## RC Opened At\n2026-01-01T00:00:00Z\n\n"
        "## RC Opened By Task\nnone\n\n## Last Released\nnone\n",
        encoding="utf-8",
    )
    tasks = root / "projects" / tagged / "tasks"
    _task(tasks, "CODER-20260101-001-first", "DONE", "CODER")
    _task(tasks, "WRITER-20260101-002-second", "BLOCKED", "WRITER")
    _task(tasks, "TESTER-20260101-003-third", "WAITING", "TESTER")
    _task(tasks, "CM-20260101-004-fourth", "BACKLOG", "CM")
    _add_project(root, tagged, "zz-unreadable-tags", _unreadable_tag_list(tmp_path / "unreadable"), "2")
    _add_project(root, tagged, "mm-no-tags", _empty_repo(tmp_path / "untagged"), None)
    return root


def _env(kanban_root: pathlib.Path, tmp_path: pathlib.Path) -> tuple[dict[str, str], pathlib.Path]:
    env = clean_subprocess_env(kanban_root=kanban_root)
    log_file = tmp_path / "network-calls.log"
    env.update(install_git_network_stub(tmp_path / "stub-bin", log_file))
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "scratch")
    env["PGAI_CRONTAB_CMD"] = "false"
    env.pop("PYTHONPATH", None)
    return env, log_file


def _run(argv: list[str], kanban_root: pathlib.Path, tmp_path: pathlib.Path) -> subprocess.CompletedProcess:
    env, log_file = _env(kanban_root, tmp_path)
    result = run_dashboard_script(argv, env=env, timeout=_TIMEOUT_SECONDS)
    assert not log_file.exists(), log_file.read_text(encoding="utf-8")
    return result


def _script(name: str, kanban_root: pathlib.Path, tmp_path: pathlib.Path, *args: str) -> str:
    result = _run(["bash", str(_DASHBOARD_DIR / name), *args], kanban_root, tmp_path)
    assert result.returncode == 0, result.stderr
    return result.stdout


def _build(kanban_root: pathlib.Path, tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return _run(
        [sys.executable, str(_MODULE_FILE), "build", "--kanban-root", str(kanban_root), *args], kanban_root, tmp_path
    )


def _snapshot(kanban_root: pathlib.Path, tmp_path: pathlib.Path) -> dict:
    result = _build(kanban_root, tmp_path)
    assert result.returncode == 0, result.stderr
    return main_window.parse_snapshot(result.stdout)


def _data_fields(kanban_root: pathlib.Path, tmp_path: pathlib.Path, project: str) -> dict[str, str]:
    out = _script("data.sh", kanban_root, tmp_path, "--project", project, "--kanban-root", str(kanban_root))
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


# ---------------------------------------------------------------------------
# The panes, drawn from a snapshot as show-multi.sh draws them (no colour)
# ---------------------------------------------------------------------------

_GLOBAL_WORDS = {"GLOBAL": "HALT GLOBAL", "PROJECT": "HALT PROJECT", "none": "HALT: off", "unknown": "HALT: unknown"}


def _header(snapshot: dict) -> list[str]:
    window = snapshot["window"]
    summary = window["HALT_SUMMARY"]
    halt = window["HALT_GLOBAL_DRAIN"] if summary == "draining" else _GLOBAL_WORDS[summary]
    lines = [f"framework: {window['KANBAN_VERSION']}    <time>    {halt}", ""]
    for name, project in snapshot["projects"].items():
        local = {
            "unknown": "HALT(local): unknown",
            "halted": "HALT(local): YES",
            "draining": "HALT(local): HALT-AFTER"
            + (f" {project['HALT_LOCAL_EVENT']}" * bool(project["HALT_LOCAL_EVENT"])),
            "off": "HALT(local): off",
        }[project["HALT_LOCAL"]]
        lines += [
            f"═══ {name} (priority {project['PRIORITY']}) ═══",
            f"  RC: {project['ACTIVE_RC']}    Last Released: {project['LAST_RELEASED']}    {local}",
            "",
        ]
    return lines


def _queues(snapshot: dict) -> list[str]:
    lines = []
    for name, project in snapshot["projects"].items():
        lines += [f"═══ {name} ═══", *project["QUEUES_LINE"], ""]
    return lines


def _progress(snapshot: dict) -> list[str]:
    lines = []
    for name, project in snapshot["projects"].items():
        total, done = int(project["TOTAL_TICKETS"]), int(project["DONE_COUNT"])
        working, blocked = int(project["WORKING_COUNT"]), int(project["BLOCKED_COUNT"])
        filled = done * 20 // total if total else 0
        detail = (
            f"{done}/{total} done" + f", {working} working" * (working > 0) + f", {blocked} blocked" * (blocked > 0)
        )
        pct = done * 100 // total if total else 0
        lines += [f"═══ {name} ═══", f"Progress: {'#' * filled}{'.' * (20 - filled)} {pct}%  ({detail})", ""]
    return lines


def _mask_time(lines: list[str]) -> list[str]:
    return [re.sub(r"    \d\d:\d\d:\d\d \S+    ", "    <time>    ", line) for line in lines]


# ---------------------------------------------------------------------------
# 1. Last shipped and task counts equal data.sh's
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("project", ["dash-fixture-project", "zz-unreadable-tags", "mm-no-tags"])
def test_last_shipped_and_task_counts_equal_data_sh(fleet_root, tmp_path, project):
    data = _data_fields(fleet_root, tmp_path, project)
    snap = _snapshot(fleet_root, tmp_path)["projects"][project]
    keys = [key for key in data if key.startswith(("LAST_SHIPPED", "TOTAL_TICKETS", "QUEUE_", "LAST_DONE"))]
    keys += [key for key in data if key.endswith("_COUNT") or key.startswith("WORKING_TASK")]
    assert keys, data
    assert {key: snap[key] for key in keys} == {key: data[key] for key in keys}


def test_tagged_project_lists_five_prefixed_tags_newest_version_first(fleet_root, tmp_path):
    snap = _snapshot(fleet_root, tmp_path)["projects"]["dash-fixture-project"]
    assert [snap[f"LAST_SHIPPED_{i}"] for i in range(1, 6)] == [
        "ai_v1.2.0",
        "ai_v1.1.0",
        "ai_v1.0.0",
        "ai_v0.10.0",
        "ai_v0.9.1",
    ]
    assert all(snap[f"LAST_SHIPPED_AGO_{i}"].endswith("d ago") for i in range(1, 6)), snap
    assert snap["LAST_SHIPPED_NOTE"] == ""


@pytest.mark.parametrize("dev_tree_mode", ["unconfigured", "missing", "not_a_repo"])
def test_an_unreadable_dev_tree_reads_the_note_data_sh_prints(tmp_path, dev_tree_mode):
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode=dev_tree_mode)
    data = _data_fields(fixture.kanban_root, tmp_path, fixture.project_name)
    snap = _snapshot(fixture.kanban_root, tmp_path)["projects"][fixture.project_name]
    keys = [key for key in data if key.startswith("LAST_SHIPPED")]
    assert {key: snap[key] for key in keys} == {key: data[key] for key in keys}
    assert snap["LAST_SHIPPED_NOTE"].startswith("git tree not available: ")


# ---------------------------------------------------------------------------
# 2. The three panes equal show-multi.sh's output
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentinels",
    [
        {},
        {"HALT-AFTER": "rc:v9.9.9\n", "projects/zz-unreadable-tags/HALT-AFTER": "coder\n"},
        {"projects/mm-no-tags/HALT-AFTER": "rc:v1.2.3\n"},
        {"projects/dash-fixture-project/HALT": "rc\n", "HALT-AFTER": "rc\n"},
        {"HALT": "\n", "projects/zz-unreadable-tags/HALT-AFTER": "tester\n"},
    ],
    ids=["none", "pending-both-scopes", "pending-project", "project-halt", "global-halt"],
)
def test_header_from_the_snapshot_equals_show_multi(fleet_root, tmp_path, sentinels):
    for relative, body in sentinels.items():
        (fleet_root / relative).write_text(body, encoding="utf-8")
    (fleet_root / "VERSION").write_text("v9.8.7\n", encoding="utf-8")
    printed = _script("show-multi.sh", fleet_root, tmp_path, "--kanban-root", str(fleet_root), "--mode", "header")
    assert _mask_time(printed.splitlines()) == _header(_snapshot(fleet_root, tmp_path))


def test_pending_halt_after_reads_the_draining_state_and_event_at_both_scopes(fleet_root, tmp_path):
    (fleet_root / "HALT-AFTER").write_text("rc:v9.9.9\n", encoding="utf-8")
    (fleet_root / "projects" / "mm-no-tags" / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    snapshot = _snapshot(fleet_root, tmp_path)
    assert snapshot["window"]["HALT_SUMMARY"] == "draining"
    assert snapshot["window"]["HALT_GLOBAL_DRAIN"] == "HALT-AFTER GLOBAL until v9.9.9"
    assert snapshot["halt_rows"] == [("draining", "GLOBAL", "until v9.9.9"), ("draining", "mm-no-tags", "coder")]
    project = snapshot["projects"]["mm-no-tags"]
    assert (project["HALT_LOCAL"], project["HALT_LOCAL_EVENT"]) == ("draining", "coder")


def test_queues_and_progress_from_the_snapshot_equal_show_multi(fleet_root, tmp_path):
    snapshot = _snapshot(fleet_root, tmp_path)
    queues = _script("show-multi.sh", fleet_root, tmp_path, "--kanban-root", str(fleet_root), "--mode", "queues")
    progress = _script("show-multi.sh", fleet_root, tmp_path, "--kanban-root", str(fleet_root), "--mode", "progress")
    assert queues.splitlines() == _queues(snapshot)
    assert progress.splitlines() == _progress(snapshot)
    assert list(snapshot["projects"]) == ["dash-fixture-project", "zz-unreadable-tags", "mm-no-tags"]
    assert snapshot["projects"]["mm-no-tags"]["PRIORITY"] == "?"
    assert snapshot["projects"]["dash-fixture-project"]["ACTIVE_RC"] == "v1.3.0"


# ---------------------------------------------------------------------------
# 3. No network, no writes
# ---------------------------------------------------------------------------


def _tree_state(root: pathlib.Path) -> dict[str, tuple[int, int]]:
    state = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        state[str(path.relative_to(root))] = (info.st_mtime_ns, info.st_size if path.is_file() else 0)
    return state


def test_the_build_contacts_no_remote_and_writes_nothing_under_the_kanban_root(fleet_root, tmp_path):
    (fleet_root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")
    before = _tree_state(fleet_root)
    result = _build(fleet_root, tmp_path)  # _run asserts the shim logged no network call
    assert result.returncode == 0, result.stderr
    assert _tree_state(fleet_root) == before


# ---------------------------------------------------------------------------
# 4. Command line
# ---------------------------------------------------------------------------


def test_help_runs_by_file_path_and_exits_zero(tmp_path):
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    for argv in (["--help"], ["build", "--help"]):
        result = subprocess.run(
            [sys.executable, str(_MODULE_FILE), *argv], cwd=tmp_path, env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
        assert "usage:" in result.stdout


def test_build_runs_through_pp_run_ops_and_json_carries_the_same_values(fleet_root, tmp_path):
    lib = _TEAM_DIR / "scripts" / "lib" / "pp_run_ops.sh"
    command = f'source "{lib}" && pp_run_ops pgai_agent_kanban.dashboard.main_window build --kanban-root "$1" "$2"'
    text = _run(["bash", "-c", command, "bash", str(fleet_root), "--json"], fleet_root, tmp_path)
    assert text.returncode == 0, text.stderr
    document = json.loads(text.stdout)
    snapshot = _snapshot(fleet_root, tmp_path)
    assert document["format"] == main_window.SNAPSHOT_FORMAT
    assert [project["name"] for project in document["projects"]] == list(snapshot["projects"])
    assert document["kanban_version"] == snapshot["window"]["KANBAN_VERSION"]


def test_a_missing_kanban_root_is_refused_dual_channel_with_nothing_on_stdout(tmp_path):
    no_root = ("PYTHONPATH", "PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT")
    env = {key: value for key, value in os.environ.items() if key not in no_root}
    env.pop("PGAI_PROJECT_NAME", None)
    cases = {
        (): "main_window.no_kanban_root",
        ("--kanban-root", str(tmp_path / "absent")): "main_window.kanban_root_missing",
    }
    for args, key in cases.items():
        result = subprocess.run(
            [sys.executable, str(_MODULE_FILE), "build", *args], cwd=tmp_path, env=env, capture_output=True, text=True
        )
        assert result.returncode == 1, result.stderr
        assert result.stdout == ""
        assert f"error:   {key}" in result.stderr
        assert "remedy:  python3 " in result.stderr


# ---------------------------------------------------------------------------
# 5. Case by case
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "summary", "drain", "local"),
    [
        ([("normal", "", "")], "none", "", ("off", "")),
        ([("unknown", "", "")], "unknown", "", ("unknown", "")),
        ([("halted", "GLOBAL", ""), ("halted", "p", "")], "GLOBAL", "", ("halted", "")),
        ([("halted", "p", "")], "PROJECT", "", ("halted", "")),
        (
            [("draining", "GLOBAL", "until v1.2.3"), ("draining", "p", "coder")],
            "draining",
            "HALT-AFTER GLOBAL until v1.2.3",
            ("draining", "coder"),
        ),
        ([("draining", "GLOBAL", "")], "draining", "HALT-AFTER GLOBAL", ("off", "")),
        ([("draining", "p", "rc")], "draining", "HALT-AFTER PROJECT", ("draining", "rc")),
        ([("draining", "GLOBAL", "rc"), ("halted", "p", "")], "PROJECT", "HALT-AFTER GLOBAL rc", ("halted", "")),
    ],
)
def test_fleet_halt_summarises_rows_as_the_header_does(rows, summary, drain, local):
    fleet = main_window.fleet_halt(rows)
    assert (fleet.summary, fleet.global_drain, fleet.project_state("p")) == (summary, drain, local)


@pytest.mark.parametrize(
    ("age", "text"),
    [
        (0, "0s ago"),
        (59, "59s ago"),
        (60, "1m ago"),
        (3599, "59m ago"),
        (3600, "1h ago"),
        (86399, "23h ago"),
        (86400, "1d ago"),
        (-5, "-5s ago"),
    ],
)
def test_shipped_age_wording(age, text):
    assert main_window.shipped_age(str(1_000_000 - age), 1_000_000) == text


@pytest.mark.parametrize("epoch", ["", "abc", "12a", "-3"])
def test_shipped_age_is_empty_for_an_unreadable_time(epoch):
    assert main_window.shipped_age(epoch, 1_000_000) == ""


def test_halt_scope_projects_keeps_registered_folders_or_every_folder(tmp_path):
    for name in ("b", "a", "c"):
        (tmp_path / "projects" / name).mkdir(parents=True)
    assert main_window.halt_scope_projects(tmp_path, ["c", "a", "gone"]) == ["a", "c"]
    assert main_window.halt_scope_projects(tmp_path, []) == ["a", "b", "c"]
    assert main_window.halt_scope_projects(tmp_path / "nowhere", ["a"]) == []


def test_parse_snapshot_reads_back_what_format_snapshot_writes(fleet_root):
    snapshot = main_window.build_snapshot(fleet_root, now=2_000_000_000)
    parsed = main_window.parse_snapshot(main_window.format_snapshot(snapshot))
    assert parsed["window"]["BUILD_STARTED_AT"] == "2000000000"
    assert parsed["window"]["PROJECTS"] == "dash-fixture-project zz-unreadable-tags mm-no-tags"
    for project in snapshot.projects:
        section = parsed["projects"][project.name]
        assert section["QUEUES_LINE"] == project.queues_stdout.splitlines()
        assert section["QUEUES_EXIT"] == "0"
        assert dict(project.last_shipped.fields()) == {k: v for k, v in section.items() if k.startswith("LAST_SHIPPED")}


# ---------------------------------------------------------------------------
# 6. show-multi.sh reads one shared snapshot
# ---------------------------------------------------------------------------

_MODES = ("header", "queues", "progress")
#: What dashboard_snapshot_render narrates when the main-window build runs.
_BUILD_RAN = re.compile(r"\[dashboard-snapshot(?:-debug)?\] main_window build: .*rendering directly")
#: A colour terminal: the queue slices' text and the progress bar carry escapes.
_COLOUR = {"TERM": "xterm-256color", "NO_COLOR": ""}


def _pane(
    kanban_root: pathlib.Path, tmp_path: pathlib.Path, mode: str, **extra: str
) -> subprocess.CompletedProcess:
    """``show-multi.sh --mode <mode>`` on *kanban_root*, sharing its dashboard state folder with every other run."""
    env, log_file = _env(kanban_root, tmp_path)
    # The off-switch is each test's own choice, never the caller's environment.
    env.pop("PGAI_DASHBOARD_REDRAW_ON_CHANGE", None)
    env.update(extra)
    argv = ["bash", str(_DASHBOARD_DIR / "show-multi.sh"), "--mode", mode, "--kanban-root", str(kanban_root)]
    result = run_dashboard_script(argv, env=env, timeout=_TIMEOUT_SECONDS)
    assert not log_file.exists(), log_file.read_text(encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return result


def _main_window_snapshots(kanban_root: pathlib.Path) -> list[pathlib.Path]:
    folder = kanban_root / "logs" / "dashboard" / "snapshots"
    return [path for path in folder.glob("*.snap") if path.read_bytes().startswith(b"SNAPSHOT_FORMAT=")]


def _masked(result: subprocess.CompletedProcess) -> str:
    return "\n".join(_mask_time(result.stdout.split("\n")))


@pytest.mark.parametrize("order", [_MODES, tuple(reversed(_MODES))], ids=["header-first", "progress-first"])
@pytest.mark.parametrize("colour", [{}, _COLOUR], ids=["no-colour", "colour"])
def test_one_build_after_a_change_serves_the_three_panes_with_the_per_mode_output(fleet_root, tmp_path, order, colour):
    (fleet_root / "HALT-AFTER").write_text("rc:v9.9.9\n", encoding="utf-8")
    (fleet_root / "projects" / "mm-no-tags" / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    per_mode = {
        mode: _masked(_pane(fleet_root, tmp_path, mode, PGAI_DASHBOARD_REDRAW_ON_CHANGE="false", **colour))
        for mode in _MODES
    }
    for mode in order:
        _pane(fleet_root, tmp_path, mode, **colour)
    status = fleet_root / "projects" / "dash-fixture-project" / "tasks" / "CODER-20260101-001-first" / "status.md"
    status.write_text("# Status\n\n## State\nBLOCKED\n", encoding="utf-8")
    per_mode_after = {
        mode: _masked(_pane(fleet_root, tmp_path, mode, PGAI_DASHBOARD_REDRAW_ON_CHANGE="false", **colour))
        for mode in _MODES
    }
    assert per_mode_after != per_mode, "the change to a watched file shows in no pane"

    shared = {mode: _pane(fleet_root, tmp_path, mode, **colour) for mode in order}
    builds = {mode: len(_BUILD_RAN.findall(result.stderr)) for mode, result in shared.items()}
    assert builds == {mode: int(mode == order[0]) for mode in order}, {m: r.stderr for m, r in shared.items()}
    assert {mode: _masked(result) for mode, result in shared.items()} == per_mode_after
    assert len(_main_window_snapshots(fleet_root)) == 1


def test_the_header_reads_the_crontab_on_every_render_and_the_others_build_nothing_while_current(fleet_root, tmp_path):
    crontab = tmp_path / "crontab-stub"
    crontab.write_text("#!/bin/bash\necho '*/5 * * * * /opt/kanban/scripts/wake-coder.sh'\n", encoding="utf-8")
    crontab.chmod(0o755)
    parser = fleet_root / "pm-agent" / "lib" / "cron_parser.py"
    parser.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_TEAM_DIR / "pm-agent" / "lib" / "cron_parser.py", parser)
    renders = [_pane(fleet_root, tmp_path, "header", PGAI_CRONTAB_CMD=str(crontab)) for _ in range(2)]
    renders += [_pane(fleet_root, tmp_path, mode) for mode in ("queues", "progress", "queues", "progress")]
    assert [len(_BUILD_RAN.findall(result.stderr)) for result in renders] == [1, 0, 0, 0, 0, 0]
    for header in renders[:2]:
        assert "Next cron firings:" in header.stdout, header.stdout


@pytest.mark.parametrize("switch", ["environment", "kanban.cfg"])
def test_the_off_switch_gathers_per_mode_and_writes_no_main_window_snapshot(fleet_root, tmp_path, switch):
    extra = {"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "false"} if switch == "environment" else {}
    if switch == "kanban.cfg":
        cfg = fleet_root / "kanban.cfg"
        text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        if "[dashboard]\n" in text:
            text = text.replace("[dashboard]\n", "[dashboard]\nredraw_on_change = false\n", 1)
        else:
            text += "\n[dashboard]\nredraw_on_change = false\n"
        cfg.write_text(text, encoding="utf-8")
    for mode in _MODES:
        result = _pane(fleet_root, tmp_path, mode, **extra)
        assert not _BUILD_RAN.search(result.stderr), result.stderr
    assert _main_window_snapshots(fleet_root) == []
    assert _queues(_snapshot(fleet_root, tmp_path)) == _pane(fleet_root, tmp_path, "queues", **extra).stdout.splitlines()


@pytest.mark.parametrize(("mode", "drill"), [(m, f"show-{m}.sh") for m in _MODES])
def test_one_registered_project_hands_over_to_the_drill_renderer(tmp_path, mode, drill):
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="valid")
    root, project = fixture.kanban_root, fixture.project_name
    drill_args = ("--kanban-root", str(root), "--project", project)
    handed = _pane(root, tmp_path, mode)
    clock = re.compile(r"\d\d:\d\d:\d\d")
    assert clock.sub("<time>", handed.stdout) == clock.sub("<time>", _script(drill, root, tmp_path, *drill_args))
    assert not _BUILD_RAN.search(handed.stderr), handed.stderr
    assert _main_window_snapshots(root) == []
