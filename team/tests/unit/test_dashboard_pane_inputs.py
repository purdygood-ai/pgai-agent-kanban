"""
test_dashboard_pane_inputs.py
=============================
team/scripts/dashboard/lib/pane_inputs.sh: a pane's input sets, expanded
once through the pp_* resolvers, and the builtin-only answer to "has
anything the pane shows changed since its gather stamp?".

  1. The change rule, per set kind (Control, Work, Attention, Tags, Graph,
     Logs, Metrics), on a fixture kanban root with two projects and
     hand-built git dirs: a member touched, removed, added, or moved in
     with an old modification time reads as changed; so does a change in
     the stamp's own tick (equal times), a removal whose folder keeps its
     old time (the gone rule) and a move-in whose folder keeps its old time
     (the appeared rule). Nothing happening reads as unchanged, and so does
     a change in a kind the pane does not watch.
  2. The members each declaration expands to equal the requirement's
     Definitions, widened where a renderer reads more (the header of
     pane_inputs.sh), computed independently here.
  3. Registering a project in projects.cfg re-expands the sets once, and
     the next answers cover its Control, Work and Attention members; so
     does, for a pane watching Tags, a dev tree that goes, comes back, or
     that a project.cfg edit names instead. Without a change to one of
     those inputs no expansion runs again.
  4. Real git: creating and deleting a tag, loose and packed, reads as
     changed for a pane watching Tags; editing a task README for one
     watching Work.
  5. With python3 and git counting shims on PATH (the redraw harness's
     fixture), a query records no start; under strace -f it creates no
     process.
  6. Every census refresh pane's renderer has a declaration whose kinds
     are the requirement's for its pane, and pane_inputs_report_undeclared
     names a renderer that has none.
  7. The Python twin (pgai_agent_kanban.dashboard.pane_inputs, which a
     board snapshot build uses to list its input set in process) lists
     exactly the members pane_inputs_members prints for column-render.sh,
     each once: a project on the global dev tree, a worktree
     checkout's .git file and commondir, a symlinked folder in the queue
     folder and hidden names included.

Every kanban root here is a throwaway under tmp_path, and every subprocess
environment is built from an explicit set (docs/test-authoring-guidelines.md,
"Live-install safety").
"""

from __future__ import annotations

import glob
import os
import pathlib
import shlex
import shutil
import time
from collections.abc import Iterable
from dataclasses import dataclass

import pytest

from pgai_agent_kanban.codegraph import builder
from tests.fixtures.dashboard_redraw_harness import (
    build_redraw_fixture,
    census_refresh_panes,
    run_command,
    run_under_strace,
)
from tests.fixtures.dashboard_render_fixture import make_valid_dev_tree, run_dashboard_script
from tests.fixtures.git_network_stub import _resolve_unshimmed_git
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "pane_inputs.sh"
_CONFIG_DIR = _TEAM_DIR / "config"
_PROJECTS = ("project-a", "project-b")
_TIMEOUT = 120


# ---------------------------------------------------------------------------
# The fixture board
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Board:
    tmp: pathlib.Path
    root: pathlib.Path
    loop: pathlib.Path
    outside: pathlib.Path
    old: int

    def project(self, name: str = "project-a") -> pathlib.Path:
        return self.root / "projects" / name

    def dev(self, name: str = "project-a") -> pathlib.Path:
        return self.tmp / "dev" / name

    def git(self, name: str = "project-a") -> pathlib.Path:
        return self.dev(name) / ".git"

    def graph_dir(self, name: str = "project-a") -> pathlib.Path:
        return builder.locate(name, self.dev(name), kanban_root=self.root).graph_dir


def _write(path: pathlib.Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _settle(bases: Iterable[pathlib.Path], when: float) -> None:
    """Date every path under *bases* to *when*, so a fixture written just
    now is older than a gather stamp written after it."""
    for base in bases:
        for path in [*base.rglob("*"), base]:
            os.utime(path, (when, when), follow_symlinks=False)


def _hand_built_git_dir(dev: pathlib.Path) -> None:
    git = dev / ".git"
    _write(git / "HEAD", "ref: refs/heads/main\n")
    _write(git / "packed-refs", "# pack-refs with: peeled fully-peeled sorted\n")
    _write(git / "refs" / "tags" / "ai_v1.0.0", "0" * 40 + "\n")
    _write(git / "refs" / "heads" / "main", "0" * 40 + "\n")
    _write(git / "refs" / "heads" / "ai_feature" / "topic", "0" * 40 + "\n")
    _write(git / "refs" / "remotes" / "origin" / "main", "0" * 40 + "\n")


def _board(tmp_path: pathlib.Path) -> _Board:
    root = tmp_path / "kanban"
    board = _Board(
        tmp=tmp_path, root=root, loop=tmp_path / "loop", outside=tmp_path / "outside", old=int(time.time()) - 3600
    )
    for folder in (board.loop, board.outside, tmp_path / "home", tmp_path / "temp", root / "provider-pause"):
        folder.mkdir(parents=True, exist_ok=True)
    _write(root / "projects.cfg", "".join(f"[project:{name}]\npriority=1\nenabled=true\n\n" for name in _PROJECTS))
    _write(root / "kanban.cfg", "[dashboard]\nrefresh_seconds = 5\n")
    _write(root / "VERSION", "v1.0.0\n")
    _write(root / "provider-pause" / "claude.pause", "until=0\n")
    _write(root / "logs" / "cron-coder.log", "[2026-01-01T00:00:00+00:00] done: completed=0\n")
    for name in _PROJECTS:
        proj = board.project(name)
        _hand_built_git_dir(board.dev(name))
        _write(proj / "project.cfg", f"[project]\nproject_name = {name}\ndev_tree_path = {board.dev(name)}\n")
        _write(proj / "release-state.md", "## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n")
        _write(proj / "tasks" / "queues" / "coder_backlog.md", "# coder backlog\n\n- [ ] CODER-20260101-001-a\n")
        _write(proj / "tasks" / "CODER-20260101-001-a" / "README.md", "# Task\n")
        _write(proj / "tasks" / "CODER-20260101-001-a" / "status.md", "## State\nBACKLOG\n")
        _write(proj / "tasks" / "CODER-20260101-001-a" / "artifacts" / "tokens.json", "{}\n")
        _write(proj / "requirements" / "v1.1.0-feature.md", "# R\n")
        _write(proj / "requirements" / ".rejected" / "v1.bad.md", "# R\n")
        _write(proj / "bugs" / "BUG-0001-crash.md", "# Bug\n")
        _write(proj / "bugs" / ".rejected" / "BUG-bad.md", "# Bug\n")
        _write(proj / "priority" / "PRIORITY-0001-x.md", "# P\n")
        _write(proj / "auto-resolutions.md", "# Auto-resolutions\n")
        _write(proj / "rejected" / "BUG-bad-name.md", "# Bug\n")
        _write(proj / ".discovery-state" / "rejected-counts.tsv", "BUG-bad.md\t1\n")
        _write(proj / "overwatch" / "actions.log", "")
        _write(proj / "metrics" / "rc" / "v1.0.0.json", "{}\n")
        _write(proj / "metrics" / "day" / "2026-01-01.json", "{}\n")
        _write(proj / "metrics" / "history.csv", "rc\n")
        _write(proj / "logs" / "training" / "coder" / "20260101-CODER-1.md", "trace\n")
        _write(proj / "codegraph" / "health.json", "{}\n")
        _write(proj / "codegraph" / "roots" / "index.tsv", "root_hash\troot\tcommit\tbuilt_at\n")
        _write(board.graph_dir(name) / "graph.sqlite", "")
    _settle((root, tmp_path / "dev", board.outside), board.old)
    return board


def _env(board: _Board, extra_path: Iterable[pathlib.Path] = ()) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=board.tmp / "home",
        extra_path_dirs=list(extra_path),
        extra_env={
            "KANBAN_ROOT": str(board.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(board.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(board.tmp / "temp"),
        },
    )


_ANSWER = """
answer() {
    if pane_inputs_changed; then
        printf 'ANSWER changed %s\\n' "$PANE_INPUTS_REASON"
    else
        printf 'ANSWER unchanged\\n'
    fi
}
"""


def _run(board: _Board, body: str, *, name: str = "probe") -> tuple[list[str], str]:
    """Run *body* in bash after sourcing the lib under set -euo pipefail;
    return the ANSWER lines and the run's whole output."""
    script = board.tmp / f"{name}.sh"
    script.write_text(
        f"set -euo pipefail\ncd {shlex.quote(str(board.tmp))}\nsource {shlex.quote(str(_LIB))}\n{_ANSWER}\n{body}\n",
        encoding="utf-8",
    )
    result = run_dashboard_script(["bash", str(script)], env=_env(board), timeout=_TIMEOUT)
    output = f"exit {result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    assert result.returncode == 0, output
    answers = [line[len("ANSWER ") :] for line in result.stdout.splitlines() if line.startswith("ANSWER ")]
    return answers, output


def _q(path: pathlib.Path | str) -> str:
    return shlex.quote(str(path))


# ---------------------------------------------------------------------------
# 1. The change rule, per set kind
# ---------------------------------------------------------------------------

# kind -> (a renderer watching it, a member file, a name a new member could
# take in the member's folder)
_KIND_PROBES = {
    "Control": ("next-cron-firings.sh", lambda b: b.root / "provider-pause" / "claude.pause", "codex.pause"),
    "Work": ("column-render.sh", lambda b: b.project() / "bugs" / "BUG-0001-crash.md", "BUG-0002-hang.md"),
    "Attention": ("auto-resolutions.sh", lambda b: b.project() / "rejected" / "BUG-bad-name.md", "PRIORITY-bad.md"),
    "Tags": ("git-recent-tags.sh", lambda b: b.git() / "refs" / "tags" / "ai_v1.0.0", "ai_v1.1.0"),
    "Graph": ("metadata.sh", lambda b: b.graph_dir() / "graph.sqlite", "verdict.json"),
    "Logs": ("status-band.sh", lambda b: b.root / "logs" / "cron-coder.log", "cron-pm.log"),
    "Metrics": ("agent-metrics.sh", lambda b: b.project() / "metrics" / "rc" / "v1.0.0.json", "v1.1.0.json"),
}

# change -> (bash commands; M the member, F its folder, N the new name, OUT a
# folder outside every set, OLD an hour ago, STAMP the gather stamp),
# the expected answer's first word, and a fragment its reason must carry
_CHANGES = {
    "nothing": ("", "unchanged", ""),
    "touched": ('touch "$M"', "changed", "modified at or after the gather stamp"),
    "removed": ('rm "$M"', "changed", ""),
    "added": ('printf "new\\n" > "$F/$N"', "changed", ""),
    "moved-in-with-an-old-time": (
        'printf "new\\n" > "$OUT/$N"; touch -d "@$OLD" "$OUT/$N"; mv "$OUT/$N" "$F/$N"',
        "changed",
        "",
    ),
    "edited-in-the-stamps-own-tick": ('touch -r "$STAMP" "$M"', "changed", "modified at or after the gather stamp"),
    "removed-with-the-folder-time-kept": (
        'touch -r "$F" "$OUT/ref"; rm "$M"; touch -r "$OUT/ref" "$F"',
        "changed",
        "is gone since the last gather",
    ),
    "moved-in-with-the-folder-time-kept": (
        'touch -r "$F" "$OUT/ref"; printf "new\\n" > "$OUT/$N"; touch -d "@$OLD" "$OUT/$N"; '
        'mv "$OUT/$N" "$F/$N"; touch -r "$OUT/ref" "$F"',
        "changed",
        "appeared since the last gather",
    ),
}


def _probe_body(board: _Board, renderer: str, member: pathlib.Path, new_name: str, change: str) -> str:
    stamp = board.loop / "stamp"
    return (
        f"M={_q(member)} F={_q(member.parent)} N={_q(new_name)} OUT={_q(board.outside)} "
        f"OLD={board.old} STAMP={_q(stamp)}\n"
        f"pane_inputs_init {_q(stamp)} {_q(renderer)}\n"
        "pane_inputs_gather\n"
        "answer\n"
        f"{change}\n"
        "answer\n"
    )


@pytest.mark.parametrize("change", list(_CHANGES))
@pytest.mark.parametrize("kind", list(_KIND_PROBES))
def test_each_change_to_a_member_of_each_kind_reads_as_changed_and_nothing_as_unchanged(
    tmp_path: pathlib.Path, kind: str, change: str
) -> None:
    board = _board(tmp_path)
    renderer, member_of, new_name = _KIND_PROBES[kind]
    member = member_of(board)
    commands, expected, reason = _CHANGES[change]
    answers, output = _run(board, _probe_body(board, renderer, member, new_name, commands))
    assert answers[0] == "unchanged", f"a fresh gather must read as unchanged:\n{output}"
    assert answers[1].split(" ", 1)[0] == expected, output
    assert reason in answers[1], output


@pytest.mark.parametrize(
    "renderer, member_of",
    [
        ("git-recent-tags.sh", lambda b: b.project() / "bugs" / "BUG-0001-crash.md"),
        ("auto-resolutions.sh", lambda b: b.git() / "refs" / "tags" / "ai_v1.0.0"),
        ("status-band.sh", lambda b: b.project() / "metrics" / "rc" / "v1.0.0.json"),
        ("agent-metrics.sh", lambda b: b.root / "logs" / "cron-coder.log"),
        ("next-cron-firings.sh", lambda b: b.graph_dir() / "graph.sqlite"),
        ("column-render.sh", lambda b: b.project() / "auto-resolutions.md"),
    ],
    ids=["work-for-tags", "tags-for-attention", "metrics-for-logs", "logs-for-metrics", "graph-for-control", "attention-for-board"],
)
def test_a_change_in_a_kind_the_pane_does_not_watch_reads_as_unchanged(
    tmp_path: pathlib.Path, renderer: str, member_of
) -> None:
    board = _board(tmp_path)
    member = member_of(board)
    answers, output = _run(board, _probe_body(board, renderer, member, "unused", 'touch "$M"'))
    assert answers == ["unchanged", "unchanged"], output


@pytest.mark.parametrize(
    "path_of",
    [
        lambda b: b.root / "kanban.cfg",
        lambda b: b.root / "VERSION",
        lambda b: b.root / "HALT",
        lambda b: b.root / "HALT_OVERWATCH",
        lambda b: b.root / "HALT-AFTER",
        lambda b: b.root / "DEFER-LOW-BUGS",
        lambda b: b.project("project-b") / "HALT",
        lambda b: b.project("project-b") / "HALT-AFTER",
        lambda b: b.project("project-b") / "DEFER-LOW-BUGS",
        lambda b: b.project("project-b") / "project.cfg",
        lambda b: b.project("project-b") / "release-state.md",
        lambda b: b.project("project-b") / "operator-inbox.md",
    ],
    ids=[
        "kanban-cfg",
        "version",
        "halt",
        "halt-overwatch",
        "halt-after",
        "defer-low-bugs",
        "project-halt",
        "project-halt-after",
        "project-defer-low-bugs",
        "project-cfg",
        "release-state",
        "operator-inbox",
    ],
)
def test_every_control_file_written_reads_as_changed_for_every_pane(tmp_path: pathlib.Path, path_of) -> None:
    board = _board(tmp_path)
    path = path_of(board)
    # Written in place with the folder's time kept, so the file's own time
    # (or its appearance) is what the answer must see.
    body = _probe_body(
        board, "next-cron-firings.sh", path, "unused", 'touch -r "$F" "$OUT/ref"; printf "w\\n" >> "$M"; touch -r "$OUT/ref" "$F"'
    )
    answers, output = _run(board, body)
    assert answers[0] == "unchanged", output
    assert answers[1].startswith("changed "), output
    assert str(path) in answers[1], output


def test_a_missing_stamp_an_ungathered_loop_and_a_deleted_stamp_each_read_as_changed(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    stamp = board.loop / "stamp"
    body = (
        f"pane_inputs_init {_q(stamp)} column-render.sh\n"
        "answer\n"
        f": > {_q(stamp)}\n"
        "answer\n"
        "pane_inputs_gather\n"
        "answer\n"
        f"rm {_q(stamp)}\n"
        "answer\n"
    )
    answers, output = _run(board, body)
    assert answers[0] == f"changed there is no gather stamp at {stamp}", output
    assert answers[1] == "changed this loop has recorded no gather", output
    assert answers[2] == "unchanged", output
    assert answers[3] == f"changed there is no gather stamp at {stamp}", output


def test_a_periodic_or_undeclared_renderer_reads_as_changed_after_every_gather(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    body = (
        f"pane_inputs_init {_q(board.loop / 'git')} git-status.sh --kanban-root x\n"
        'echo "KINDS $PANE_INPUTS_KINDS"\n'
        "pane_inputs_gather\n"
        "answer\n"
        f"rc=0; pane_inputs_init {_q(board.loop / 'other')} mystery-pane.sh 2>/dev/null || rc=$?\n"
        'echo "INIT $rc $PANE_INPUTS_KINDS"\n'
        "pane_inputs_gather\n"
        "answer\n"
    )
    answers, output = _run(board, body)
    assert "KINDS periodic" in output and "INIT 1 periodic" in output, output
    assert answers == ["changed the pane is periodic: it renders on every tick"] * 2, output


# ---------------------------------------------------------------------------
# 2. The members each declaration expands to
# ---------------------------------------------------------------------------


def _existing(paths: Iterable[str | pathlib.Path]) -> list[str]:
    return [str(p).rstrip("/") for p in paths if os.path.exists(p)]


def _glob(base: pathlib.Path, pattern: str) -> list[str]:
    # glob.glob, like a bash glob without dotglob, skips names starting with ".".
    return _existing(glob.glob(glob.escape(str(base)) + pattern, recursive=True))


def _expected_members(board: _Board, kinds: set[str], renderer: str) -> set[str]:
    """The sets pane_inputs.sh's header defines, restated without the lib."""
    k = board.root
    out = _existing(
        [k, *(k / n for n in ("HALT", "HALT_OVERWATCH", "HALT-AFTER", "DEFER-LOW-BUGS", "kanban.cfg"))]
        + [k / "projects.cfg", k / "VERSION", k / "projects", k / "provider-pause"]
        + [_CONFIG_DIR, _CONFIG_DIR / "default_palette.txt"]
    )
    out += _glob(k, "/provider-pause/*")
    if renderer in {"status-band.sh", "event-band.sh"}:
        out += _existing([k / "logs"]) + _glob(k, "/logs/cron-*.log")
    for name in _PROJECTS:
        p = board.project(name)
        out += _existing([p, *(p / n for n in ("HALT", "HALT-AFTER", "DEFER-LOW-BUGS", "project.cfg", "PROJECT.cfg"))])
        out += _existing([p / "release-state.md", p / "operator-inbox.md"])
        if "Work" in kinds:
            out += _existing([p / "tasks", p / "tasks" / "queues", p / "requirements", p / "bugs", p / "priority"])
            out += _glob(p, "/tasks/*/") + _glob(p, "/tasks/*/status.md") + _glob(p, "/tasks/*/README.md")
            out += _glob(p, "/tasks/queues/**")
            out += _glob(p, "/requirements/*") + _glob(p, "/bugs/*.md") + _glob(p, "/priority/*")
        if "Attention" in kinds:
            out += _existing([p / "auto-resolutions.md", p / "rejected", p / ".discovery-state"])
            out += _existing([p / ".discovery-state" / "rejected-counts.tsv", p / "overwatch"])
            out += _existing([p / "overwatch" / "actions.log", p / "overwatch" / "resolving.md"])
            out += _glob(p, "/rejected/*")
            for intake in ("bugs", "priority", "requirements"):
                out += _existing([p / intake / ".rejected"]) + _glob(p / intake, "/.rejected/*")
        if "Logs" in kinds and renderer == "training-logs.sh":
            out += _existing([p / "logs" / "training"]) + _glob(p, "/logs/training/**")
        if "Metrics" in kinds:
            metrics = {
                "agent-metrics.sh": ["", "/rc", "/rc/*.json"],
                "metadata.sh": ["", "/rc", "/rc/*.json"],
                "metrics.sh": ["", "/day", "/day/*.json", "/rc", "/rc/*.json", "/reliability.json"],
                "show-metrics.sh": ["", "/history.csv", "/rc", "/rc/*.json"],
            }[renderer]
            for pattern in metrics:
                out += _glob(p / "metrics", pattern) if "*" in pattern else _existing([str(p / "metrics") + pattern])
            if renderer == "metrics.sh":
                out += _glob(p, "/tasks/*/artifacts") + _glob(p, "/tasks/*/artifacts/tokens.json")
        if "Graph" in kinds:
            graph = p / "codegraph"
            out += _existing([graph, graph / "health.json", graph / "roots", graph / "roots" / "index.tsv"])
            out += _existing([board.graph_dir(name)]) + _glob(board.graph_dir(name), "/*")
        if "Tags" in kinds or "Graph" in kinds:
            out += _existing([board.dev(name), board.dev(name) / ".git"])
        if "Tags" in kinds:
            git = board.git(name)
            out += _existing([git, git / "HEAD", git / "packed-refs"])
            for folder in ("tags", "heads", "remotes"):
                out += _glob(git / "refs", f"/{folder}/**")
            out += _existing([git / "config", git / "shallow", git / "refs", git / "info", git / "objects"])
            out += _glob(git, "/info/*") + _glob(git, "/objects/*/") + _glob(git, "/objects/pack/*")
            out += _glob(git, "/objects/info/**") + _existing([board.dev(name) / ".mailmap"])
    return set(out)


@pytest.mark.parametrize(
    "renderer, kinds",
    [
        ("next-cron-firings.sh", {"Work"}),
        ("column-render.sh", {"Work", "Tags"}),
        ("attention.sh", {"Work", "Attention", "Tags"}),
        ("auto-resolutions.sh", {"Attention"}),
        ("metadata.sh", {"Work", "Tags", "Graph", "Metrics"}),
        ("agent-metrics.sh", {"Metrics", "Graph"}),
        ("metrics.sh", {"Work", "Metrics"}),
        ("show-metrics.sh", {"Work", "Metrics"}),
        ("status-band.sh", {"Logs"}),
        ("training-logs.sh", {"Logs"}),
        ("status-bottom.sh", {"Work", "Tags"}),
    ],
)
def test_each_declaration_expands_to_the_members_its_kinds_define(
    tmp_path: pathlib.Path, renderer: str, kinds: set[str]
) -> None:
    board = _board(tmp_path)
    body = (
        f"pane_inputs_init {_q(board.loop / 'stamp')} {_q(renderer)}\n"
        'echo "KINDS $PANE_INPUTS_KINDS"\n'
        'for note in "${PANE_INPUTS_NOTES[@]}"; do echo "NOTE $note"; done\n'
        'pane_inputs_members | sed "s/^/MEMBER /"\n'
    )
    _, output = _run(board, body)
    listed = [line[len("MEMBER ") :] for line in output.splitlines() if line.startswith("MEMBER ")]
    assert "NOTE " not in output, output
    assert len(listed) == len(set(listed)), "a member is listed twice"
    expected = _expected_members(board, kinds, renderer)
    assert set(listed) == expected, f"missing: {sorted(expected - set(listed))}\nextra: {sorted(set(listed) - expected)}"


def test_the_kinds_are_control_then_the_declared_ones(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    body = "".join(
        f"pane_inputs_init {_q(board.loop / 'stamp')} {renderer}\necho \"KINDS {renderer} $PANE_INPUTS_KINDS\"\n"
        for renderer in ("next-cron-firings.sh", "attention.sh", "agent-metrics.sh")
    )
    _, output = _run(board, body)
    kinds = [line for line in output.splitlines() if line.startswith("KINDS ")]
    assert kinds == [
        "KINDS next-cron-firings.sh Control Work",
        "KINDS attention.sh Control Work Attention Tags",
        "KINDS agent-metrics.sh Control Metrics Graph",
    ], output


# ---------------------------------------------------------------------------
# 3. Registering a project re-expands the sets once
# ---------------------------------------------------------------------------


def test_registering_a_project_re_expands_once_and_brings_its_members_in(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    new = board.root / "projects" / "project-c"
    new_bug = new / "bugs" / "BUG-0009-new.md"
    body = (
        f"pane_inputs_init {_q(board.loop / 'stamp')} attention.sh\n"
        "for i in 1 2 3; do pane_inputs_gather; answer; done\n"
        'echo "EXPANSIONS $PANE_INPUTS_EXPANSIONS"\n'
        f"mkdir -p {_q(new / 'bugs')} {_q(new / 'tasks' / 'queues')} {_q(new / 'rejected')}\n"
        f"printf '[project]\\nproject_name = project-c\\n' > {_q(new / 'project.cfg')}\n"
        f"printf '# Bug\\n' > {_q(new_bug)}\n"
        f"printf '# Rejected\\n' > {_q(new / 'rejected' / 'BUG-x.md')}\n"
        f"printf '[project:project-c]\\nenabled=true\\n' >> {_q(board.root / 'projects.cfg')}\n"
        "answer\n"
        'echo "EXPANSIONS $PANE_INPUTS_EXPANSIONS"\n'
        'pane_inputs_members | sed "s/^/MEMBER /"\n'
        "pane_inputs_gather\n"
        "answer\n"
        "answer\n"
        f"touch {_q(new_bug)}\n"
        "answer\n"
        'echo "EXPANSIONS $PANE_INPUTS_EXPANSIONS"\n'
    )
    answers, output = _run(board, body)
    expansions = [line for line in output.splitlines() if line.startswith("EXPANSIONS ")]
    assert expansions == ["EXPANSIONS 1", "EXPANSIONS 2", "EXPANSIONS 2"], output
    assert answers[:3] == ["unchanged"] * 3, output
    assert answers[3].startswith("changed "), output
    members = {line[len("MEMBER ") :] for line in output.splitlines() if line.startswith("MEMBER ")}
    for path in (new, new / "project.cfg", new / "bugs", new_bug, new / "rejected", new / "rejected" / "BUG-x.md"):
        assert str(path) in members, f"{path} is not a member after the registration:\n{output}"
    assert answers[4:] == ["unchanged", "unchanged", f"changed {new_bug} was modified at or after the gather stamp"], output


def test_a_dev_tree_gone_back_or_renamed_in_project_cfg_re_expands_once_and_brings_its_members_in(
    tmp_path: pathlib.Path,
) -> None:
    board = _board(tmp_path)
    dev = board.dev("project-b")
    away = board.outside / "project-b-tree"
    other = board.tmp / "dev" / "other"
    _hand_built_git_dir(other)
    _settle((other,), board.old)
    other_tag = other / ".git" / "refs" / "tags" / "ai_v1.0.0"
    cfg = board.project("project-b") / "project.cfg"
    report = 'echo "EXPANSIONS $PANE_INPUTS_EXPANSIONS"\n'
    settled = "pane_inputs_gather\nanswer\nanswer\n" + report
    body = (
        f"pane_inputs_init {_q(board.loop / 'stamp')} git-recent-tags.sh\n"
        f"{settled}"
        f"mv {_q(dev)} {_q(away)}\n"
        f"answer\n{report}{settled}"
        f"mv {_q(away)} {_q(dev)}\n"
        f"answer\n{report}{settled}"
        f"printf '[project]\\nproject_name = project-b\\ndev_tree_path = %s\\n' {_q(other)} > {_q(cfg)}\n"
        f"answer\n{report}"
        'pane_inputs_members | sed "s/^/MEMBER /"\n'
        f"{settled}"
        f"touch {_q(other_tag)}\n"
        f"answer\n{report}"
    )
    answers, output = _run(board, body)
    expansions = [line for line in output.splitlines() if line.startswith("EXPANSIONS ")]
    # Each change expands once; the settled queries after it expand nothing.
    assert expansions == [f"EXPANSIONS {n}" for n in (1, 2, 2, 3, 3, 4, 4, 4)], output
    assert answers[:2] == ["unchanged"] * 2, output
    for gone_back_renamed in (2, 5, 8):
        assert answers[gone_back_renamed].startswith("changed "), output
        assert answers[gone_back_renamed + 1 : gone_back_renamed + 3] == ["unchanged"] * 2, output
    members = {line[len("MEMBER ") :] for line in output.splitlines() if line.startswith("MEMBER ")}
    assert str(other_tag) in members and str(dev / ".git" / "HEAD") not in members, output
    assert answers[-1] == f"changed {other_tag} was modified at or after the gather stamp", output


# ---------------------------------------------------------------------------
# 4. Real git: tags loose and packed, a task README edited
# ---------------------------------------------------------------------------


def test_creating_and_deleting_a_tag_loose_and_packed_and_editing_a_readme_read_as_changed(
    tmp_path: pathlib.Path,
) -> None:
    board = _board(tmp_path)
    real_git = _resolve_unshimmed_git("dashboard-pane-inputs")
    dev = board.dev("project-a")
    shutil.rmtree(dev)
    make_valid_dev_tree(dev)
    _settle((dev,), board.old)
    git = f"{_q(real_git)} -C {_q(dev)} -c user.name=t -c user.email=t@example.com"
    readme = board.project() / "tasks" / "CODER-20260101-001-a" / "README.md"
    steps = {
        "loose-tag-created": f"{git} tag t-loose",
        "loose-tag-deleted": f"{git} tag -d t-loose >/dev/null",
        "packed-tag-created": f"{git} tag t-packed && {git} pack-refs --all",
        "packed-tag-deleted": f"{git} tag -d t-packed >/dev/null",
    }
    body = f"pane_inputs_init {_q(board.loop / 'tags')} git-recent-tags.sh\n"
    for step, command in steps.items():
        body += f"pane_inputs_gather\nanswer\n{command}\necho STEP {step}\nanswer\n"
    body += f"pane_inputs_init {_q(board.loop / 'work')} column-render.sh\npane_inputs_gather\nanswer\n"
    body += f"printf 'edited\\n' >> {_q(readme)}\nanswer\n"
    answers, output = _run(board, body)
    assert answers[0::2] == ["unchanged"] * 5, output
    assert all(answer.startswith("changed ") for answer in answers[1::2]), output
    assert answers[-1] == f"changed {readme} was modified at or after the gather stamp", output


# ---------------------------------------------------------------------------
# 5. A query starts no program and creates no process
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def harness(tmp_path_factory: pytest.TempPathFactory):
    fixture = build_redraw_fixture(tmp_path_factory.mktemp("pane-inputs-harness"))
    _settle((fixture.kanban_root, fixture.base / "dev"), time.time() - 3600)
    (fixture.base / "loops").mkdir()
    return fixture


def _query_script(fixture, pane_index: int, command: str) -> pathlib.Path:
    """init + gather (which may start programs), then the counted files
    emptied with a builtin and the query between two marker opens."""
    loops = fixture.base / "loops"
    starts = fixture.starts_dir
    script = loops / f"query-{pane_index}.sh"
    script.write_text(
        "set -euo pipefail\n"
        f"cd {_q(fixture.base)}\n"
        f"source {_q(_LIB)}\n"
        f"pane_inputs_init {_q(loops / f'stamp-{pane_index}')} {_q(command)}\n"
        "pane_inputs_gather\n"
        f": >| {_q(starts / 'python3.starts')}; : >| {_q(starts / 'git.starts')}\n"
        f": > {_q(loops / 'query-begin')}; : > {_q(loops / 'query-end')}\n"
        f": < {_q(loops / 'query-begin')}\n"
        "if pane_inputs_changed; then result=changed; else result=unchanged; fi\n"
        f": < {_q(loops / 'query-end')}\n"
        'echo "RESULT $result ${PANE_INPUTS_REASON}"\n',
        encoding="utf-8",
    )
    return script


def _declared_panes() -> list:
    """One census refresh pane per renderer (and show-multi.sh mode), with its standalone command."""
    seen: dict[str, object] = {}
    for index, pane in enumerate(census_refresh_panes()):
        words = pane.standalone_cmd.split()
        key = next((w.rsplit("/", 1)[-1] for w in words if w.endswith(".sh")), "")
        if "--mode" in words:
            key += "-" + words[words.index("--mode") + 1]
        command = pane.standalone_cmd.replace("<name>", "project-a")
        seen.setdefault(key, pytest.param(index, command, id=key))
    return list(seen.values())


@pytest.mark.parametrize("pane_index, command", _declared_panes())
def test_a_query_starts_no_counted_program(harness, pane_index: int, command: str) -> None:
    capture = run_command(harness, ["bash", str(_query_script(harness, pane_index, command))])
    stdout = capture.stdout.decode(errors="replace")
    assert capture.returncode == 0, capture.diagnostic()
    assert "RESULT unchanged" in stdout or "periodic" in stdout, capture.diagnostic()
    assert capture.starts["python3"] == () and capture.starts["git"] == (), capture.starts


@pytest.mark.parametrize("pane_index, command", _declared_panes())
def test_a_query_creates_no_process_under_strace(harness, pane_index: int, command: str) -> None:
    loops = harness.base / "loops"
    run = run_under_strace(harness, ["bash", str(_query_script(harness, pane_index, command))], trace="process,openat")
    assert run.capture.returncode == 0, run.capture.diagnostic()
    lines = run.trace.splitlines()
    begin = next(i for i, line in enumerate(lines) if f'"{loops / "query-begin"}", O_RDONLY' in line)
    end = next(i for i, line in enumerate(lines) if f'"{loops / "query-end"}", O_RDONLY' in line)
    created = [
        line
        for line in lines[begin:end]
        if any(f" {call}(" in line for call in ("clone", "clone3", "fork", "vfork", "execve"))
    ]
    assert begin < end and created == [], "\n".join(created) or run.capture.diagnostic()


# ---------------------------------------------------------------------------
# 6. Declarations cover every census refresh pane
# ---------------------------------------------------------------------------

# The requirement's redraw classes, by the renderer each census pane runs:
# board columns and legend; git recent tags; training logs; main and drill
# header; drill cron; main and drill queues and progress, document drill,
# attention, approvals; auto-resolutions; metadata; agent metrics; RC
# metrics; schedule bands; git status (periodic). The headers, the drill
# cron pane and metadata add Work: their renderers read the task folders;
# metadata adds Metrics for its size rows (test_dashboard_pane_set_coverage.py
# traces each pane's reads). The main header watches the main queues and
# progress panes' set: any of the three may run the shared main-window build.
_REQUIRED_SETS = {
    "column-render.sh": "Work Tags",
    "legend-render.sh": "Work Tags",
    "git-recent-tags.sh": "Tags",
    "training-logs.sh": "Logs",
    "show-multi.sh --mode header": "Work Attention Tags",
    "show-header.sh": "Work Tags",
    "next-cron-firings.sh": "Work",
    "show-multi.sh --mode queues": "Work Attention Tags",
    "show-multi.sh --mode progress": "Work Attention Tags",
    "show-queues.sh": "Work Attention Tags",
    "show-progress.sh": "Work Attention Tags",
    "show-document-drill.sh": "Work Attention Tags",
    "attention.sh": "Work Attention Tags",
    "human-review.sh": "Work Attention Tags",
    "auto-resolutions.sh": "Attention",
    "metadata.sh": "Work Tags Graph Metrics",
    "agent-metrics.sh": "Metrics Graph",
    "metrics.sh": "Work Metrics",
    "show-metrics.sh": "Work Metrics",
    "status-band.sh": "Logs",
    "event-band.sh": "Logs",
    "git-status.sh": "periodic",
}


def test_every_census_refresh_pane_has_the_declaration_its_class_requires(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    panes = census_refresh_panes()
    assert panes, "the census lists no refresh pane"
    body = ""
    for pane in panes:
        body += (
            f"pane_inputs_renderer_key {_q(pane.standalone_cmd)}\n"
            f'printf "SETS %s\\t%s\\t%s\\n" {_q(pane.key)} "$PANE_INPUTS_KEY" '
            '"${PANE_INPUTS_SETS[$PANE_INPUTS_KEY]-undeclared}"\n'
        )
    commands = " ".join(_q(pane.standalone_cmd) for pane in panes)
    body += f"rc=0; pane_inputs_report_undeclared {commands} || rc=$?\necho \"REPORT $rc\"\n"
    _, output = _run(board, body)
    rows = [line.split("\t") for line in output.splitlines() if line.startswith("SETS ")]
    assert len(rows) == len(panes), output
    for pane_key, renderer, sets in rows:
        assert renderer in _REQUIRED_SETS, f"{pane_key}: renderer {renderer!r} is not one the requirement classes"
        assert sets == _REQUIRED_SETS[renderer], f"{pane_key} ({renderer}): declared {sets!r}"
    assert "REPORT 0" in output, output


def test_a_renderer_with_no_declaration_is_reported(tmp_path: pathlib.Path) -> None:
    board = _board(tmp_path)
    body = (
        "rc=0; pane_inputs_report_undeclared 'attention.sh --kanban-root /k' "
        "'PGAI_X=1 mystery-pane.sh --kanban-root /k' 'N/A -- interactive shell' || rc=$?\n"
        'echo "REPORT $rc"\n'
    )
    _, output = _run(board, body)
    lines = output.split("--- stdout ---\n", 1)[1].split("\n--- stderr ---", 1)[0].splitlines()
    assert lines == [
        "mystery-pane.sh\tPGAI_X=1 mystery-pane.sh --kanban-root /k",
        "-\tN/A -- interactive shell",
        "REPORT 1",
    ], output


@pytest.mark.parametrize(
    "words, key",
    [
        (["/k/scripts/dashboard/show-multi.sh", "--mode", "queues", "--kanban-root", "/k"], "show-multi.sh --mode queues"),
        (["/k/scripts/dashboard/cadence-loop.sh", "--interval", "5", "--", "/k x/scripts/dashboard/metrics.sh"], "metrics.sh"),
        (["bash", "-c", "{ /k/scripts/dashboard/column-render.sh input none none 21 29 --label BUGS; echo; }"], "column-render.sh"),
        (["PGAI_DEV_TREE_PATH=/d git-status.sh --kanban-root /k"], "git-status.sh"),
        (["show-multi.sh", "--mode", "unknown"], "show-multi.sh"),
        (["N/A", "--", "interactive", "shell"], ""),
    ],
    ids=["mode", "under-the-loop", "bash-c", "env-assignment", "undeclared-mode", "no-script"],
)
def test_the_renderer_key_comes_from_the_command(tmp_path: pathlib.Path, words: list[str], key: str) -> None:
    board = _board(tmp_path)
    body = f'pane_inputs_renderer_key {" ".join(_q(w) for w in words)}\necho "KEY [$PANE_INPUTS_KEY]"\n'
    _, output = _run(board, body)
    assert f"KEY [{key}]" in output, output


# ---------------------------------------------------------------------------
# 7. The Python twin of the board columns' expansion


@pytest.mark.parametrize("layout", ["own dev trees", "global dev tree, worktree checkout, odd names"])
def test_the_python_twin_lists_the_board_members_pane_inputs_prints(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    from pgai_agent_kanban.dashboard import pane_inputs

    board = _board(tmp_path)
    if layout != "own dev trees":
        # project-b falls back to kanban.cfg's dev tree: a worktree checkout of project-a's repository.
        worktree_git = board.git("project-a") / "worktrees" / "wt"
        _write(worktree_git / "HEAD", "ref: refs/heads/topic\n")
        _write(worktree_git / "commondir", "../..\n")
        _write(tmp_path / "wt" / ".git", f"gitdir: {worktree_git}\n")
        _write(
            board.root / "kanban.cfg",
            f"[dashboard]\nrefresh_seconds = 5\n\n[paths]\ndev_tree_path = {tmp_path / 'wt'}\n",
        )
        _write(board.project("project-b") / "project.cfg", "[project]\nproject_name = project-b\n")
        queues = board.project() / "tasks" / "queues"
        (queues / "linked").symlink_to(board.outside, target_is_directory=True)
        _write(board.outside / "inside-link.md")
        _write(queues / ".hidden" / "skipped.md")
        _write(queues / "nested" / "deep" / "pm_backlog.md")
        _write(board.project() / "bugs" / "notes.txt")
        _write(board.project() / "priority" / ".scratch")
        (board.project() / "tasks" / "not-a-folder.md").write_text("x\n", encoding="utf-8")
    body = (
        f"pane_inputs_init {_q(board.loop / 'stamp')} column-render.sh\n"
        'for note in "${PANE_INPUTS_NOTES[@]}"; do echo "NOTE $note"; done\n'
        'pane_inputs_members | sed "s/^/MEMBER /"\n'
    )
    _, output = _run(board, body)
    listed = [line[len("MEMBER ") :] for line in output.splitlines() if line.startswith("MEMBER ")]
    assert "NOTE " not in output, output

    # The bash ran with PGAI_DEV_TREE_PATH unset (_env); so does the twin.
    monkeypatch.delenv("PGAI_DEV_TREE_PATH", raising=False)
    twin = pane_inputs.input_members(board.root, pane_inputs.BOARD_KINDS, config_dir=_CONFIG_DIR)
    assert len(twin) == len(set(twin)), "the twin lists a member twice"
    missing, extra = sorted(set(listed) - set(twin)), sorted(set(twin) - set(listed))
    assert not missing and not extra, f"missing: {missing}\nextra: {extra}"
    if layout != "own dev trees":
        # The checkout's .git file is a member (Tags watches D/.git); the
        # git dir it names is listed by its own path.
        assert str(tmp_path / "wt" / ".git") in twin
        assert f"{board.git('project-a')}/worktrees/wt/HEAD" in twin
        assert str(queues / "linked") in twin and str(queues / "linked" / "inside-link.md") not in twin


def test_the_python_twin_lists_only_the_kinds_it_mirrors(tmp_path: pathlib.Path) -> None:
    from pgai_agent_kanban.dashboard import pane_inputs

    with pytest.raises(ValueError, match="Attention"):
        pane_inputs.input_members(tmp_path, ("Work", "Attention"))
