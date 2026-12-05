"""
test_ops_project_readme.py — the project README check (pgai_agent_kanban.ops.project_readme).

WHAT IS TESTED
--------------
1. **Placeholders come from the template.** Whole ``<...>`` code spans and
   ``<...>`` tokens outside code are placeholders -- in the heading, table
   cells, bullets and a paragraph of their own; a ``<...>`` inside a longer
   code span or a fenced block is not, and neither is a README ``<x>`` span
   the template does not hold.
2. **The result line.** A seeded copy fails listing every placeholder line
   (the heading included), for a hand-built template and for the installed
   one; a filled copy that keeps the long-run line passes; a missing README
   reads ``no README.md``. Without ``--apply`` nothing is written.
3. **--apply on a failure** opens one ``project-readme`` entry and leaves
   ``verify_project`` as it was; a second failing run opens none; an inbox
   write made to fail exits 1 and leaves project.cfg byte-unchanged.
4. **--apply on a pass** closes the open entry (answered ``verified at``),
   sets ``verify_project = false`` and keeps every other byte and the mode
   of project.cfg, with and without the key present; a failed close writes
   no flag. Re-arming by hand makes the next failing run open an entry again.
   A project whose only config file is a legacy PROJECT.cfg gets the bare
   ``verify_project=false`` line there (no project.cfg is created), its
   other keys read back unchanged, and a second pass reports ``ok``.
   A project with no config file at all: a failure opens one entry and a
   second keeps it; a pass closes it, exits 0, creates no config file and
   says ``verify_project not written``, and so does every pass after it.
5. **Exit codes.** An unreadable README or an unwritable project.cfg exits 1
   with one stdout line; a missing or unknown argument, or a bad project
   name, exits 2. The verb is routed by ``python3 -m pgai_agent_kanban.ops``.

SANDBOX
-------
Every kanban root, template and project is a fixture under pytest's
``tmp_path``; the one subprocess gets an environment built by
``build_scrubbed_env``. Nothing reads or writes the live install.
"""

import os
import pathlib
import stat
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.lib import project_cfg  # noqa: E402
from pgai_agent_kanban.ops import project_readme  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.overwatch import inbox  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402

_INSTALLED_TEMPLATE = _TEAM_DIR / "templates" / "project" / "README-TEMPLATE.md"
_PROJECT = "demo"

# A hand-built template: placeholders in the heading, table cells, bullets and
# a paragraph of their own; ``<...>`` inside longer spans and a fence that are not.
_TEMPLATE = """\
# Project: <project-name>

Install it as `projects/<project-name>/README.md`.

| Setting | Value |
|---|---|
| Dev tree | `<path>` (tasks run in worktrees of it) |
| Branch prefix | `<prefix or none>` — branch and tag names |

- **Targeted run:** `<command that runs only named test files>`
- **Long runs:** `run-detached.sh start --name <n> -- <command>`, then `wait <n> --seconds 240`.

```text
<inside a fence>
```

`<where release notes live>`
"""
_TEMPLATE_PLACEHOLDER_LINES = [1, 7, 8, 10, 17]

_FILLED = """\
# Project: demo

Install it as `projects/<project-name>/README.md`.

| Setting | Value |
|---|---|
| Dev tree | `/srv/demo` (tasks run in worktrees of it) |
| Branch prefix | `none` — branch and tag names |

- **Targeted run:** `pytest -q` on the named files, and `<x>` where the operator wants it
- **Long runs:** `run-detached.sh start --name <n> -- <command>`, then `wait <n> --seconds 240`.

```text
<inside a fence>
```

`release-notes/`, written by CM.
"""

_CFG_WITH_KEY = """\
# project.cfg for demo
[project]
workflow_type = release

# OVERWATCH checks the project README while this is true.
verify_project = true
branch_prefix = ai_

[testing]
# targeted runs
workers = 2
"""

_CFG_WITHOUT_KEY = """\
# project.cfg for demo
[project]
workflow_type = release

branch_prefix = ai_

[testing]
# targeted runs
workers = 2
"""

_LEGACY_CFG_WITH_KEY = """\
# PROJECT.cfg for demo
project_name=demo
verify_project=true
branch_prefix=ai_
dev_tree_path="/srv/demo"
"""

_LEGACY_CFG_WITHOUT_KEY = """\
# PROJECT.cfg for demo
project_name=demo
branch_prefix=ai_
dev_tree_path="/srv/demo"
"""


# ---------------------------------------------------------------------------
# Scaffolding
# ---------------------------------------------------------------------------


def _scripts_dir(tmp_path: pathlib.Path, template: str = _TEMPLATE) -> pathlib.Path:
    """An install-shaped ``scripts/`` whose sibling ``templates/project/README-TEMPLATE.md`` is *template*."""
    install = tmp_path / "install"
    (install / "scripts").mkdir(parents=True)
    target = install / "templates" / "project" / "README-TEMPLATE.md"
    target.parent.mkdir(parents=True)
    target.write_text(template, encoding="utf-8")
    return install / "scripts"


def _kanban(
    tmp_path: pathlib.Path, readme: str | None, cfg: str = _CFG_WITH_KEY, cfg_name: str = "project.cfg"
) -> pathlib.Path:
    """A kanban root with one project holding *readme* (none when None) and *cfg* as its *cfg_name*."""
    root = tmp_path / "kanban"
    project_dir = root / "projects" / _PROJECT
    project_dir.mkdir(parents=True)
    (project_dir / cfg_name).write_text(cfg, encoding="utf-8")
    if readme is not None:
        (project_dir / "README.md").write_text(readme, encoding="utf-8")
    return root


def _cfg(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "project.cfg"


def _readme(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "README.md"


def _snapshot(directory: pathlib.Path) -> dict[str, tuple[bytes, int]]:
    """Relative path -> (bytes, mtime) for every file under *directory*."""
    return {
        str(path.relative_to(directory)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _run(capsys: pytest.CaptureFixture[str], root: pathlib.Path, scripts: pathlib.Path, *extra: str) -> tuple[int, str]:
    """Run the verb in-process; return (exit code, stdout)."""
    code = project_readme._cli_main(
        ["check_project_readme", f"--kanban-root={root}", f"--project={_PROJECT}", f"--scripts-dir={scripts}", *extra]
    )
    return code, capsys.readouterr().out


def _open_entries(root: pathlib.Path) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=root), _PROJECT)


# ---------------------------------------------------------------------------
# Placeholders and the result line
# ---------------------------------------------------------------------------


def test_the_template_placeholders_are_whole_angle_spans_and_bare_tokens_only() -> None:
    assert project_readme.template_placeholders(_TEMPLATE) == {
        "<project-name>",
        "<path>",
        "<prefix or none>",
        "<command that runs only named test files>",
        "<where release notes live>",
    }


def test_a_seeded_copy_fails_on_every_placeholder_line_and_writes_nothing(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    before = _snapshot(root)
    code, out = _run(capsys, root, _scripts_dir(tmp_path))
    listed = ", ".join(str(number) for number in _TEMPLATE_PLACEHOLDER_LINES)
    assert (code, out) == (0, f"5 placeholder(s) at line {listed}\n")
    assert _snapshot(root) == before


def test_a_seeded_copy_of_the_installed_template_fails_on_every_placeholder_line(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    template = _INSTALLED_TEMPLATE.read_text(encoding="utf-8")
    expected = [
        number
        for number, line in enumerate(template.split("\n"), start=1)
        if line.startswith("# ")
        and "<" in line
        or any(part.startswith("<") and part.endswith(">") for part in line.split("`")[1::2])
    ]
    assert 1 in expected
    root = _kanban(tmp_path, template)
    code, out = _run(capsys, root, _scripts_dir(tmp_path, template))
    assert code == 0
    assert out.endswith(f" at line {', '.join(map(str, expected))}\n")


def test_a_filled_readme_keeping_the_long_run_line_and_an_own_span_passes(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "`<x>`" in _FILLED and "<n>" in _FILLED
    root = _kanban(tmp_path, _FILLED)
    assert _run(capsys, root, _scripts_dir(tmp_path)) == (0, "ok\n")


@pytest.mark.parametrize(
    ("readme", "line"),
    [
        (_FILLED.replace("`/srv/demo`", "`<path>`"), "1 placeholder(s) at line 7"),
        (_FILLED.replace("# Project: demo", "# Project: <project-name>"), "1 placeholder(s) at line 1"),
        (_FILLED.replace("`pytest -q`", "`<path>` or `<prefix or none>`"), "2 placeholder(s) at line 10"),
        (_FILLED.replace("`/srv/demo`", "`/srv/<project-name>`"), "ok"),
    ],
    ids=["table-cell", "heading", "two-in-a-bullet", "inside-a-longer-span"],
)
def test_each_placeholder_shape_is_found_where_it_is_left(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], readme: str, line: str
) -> None:
    root = _kanban(tmp_path, readme)
    assert _run(capsys, root, _scripts_dir(tmp_path)) == (0, f"{line}\n")


def test_a_missing_readme_fails_and_writes_nothing(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _kanban(tmp_path, None)
    before = _snapshot(root)
    assert _run(capsys, root, _scripts_dir(tmp_path)) == (0, "no README.md\n")
    assert _snapshot(root) == before


# ---------------------------------------------------------------------------
# --apply: a failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("readme", [_TEMPLATE, None], ids=["placeholders", "no-readme"])
def test_a_failing_apply_opens_one_entry_once_and_leaves_the_flag(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], readme: str | None
) -> None:
    root = _kanban(tmp_path, readme)
    scripts = _scripts_dir(tmp_path)
    cfg_before = _cfg(root).read_bytes()
    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 0 and out.endswith("; inbox: opened INBOX-0001\n"), out
    (entry,) = _open_entries(root)
    assert entry.source == project_readme.SOURCE
    assert f"project {_PROJECT}" in entry.question
    assert entry.meanwhile.startswith("Agents read the README as it is; nothing waits on this.")
    if readme is not None:
        assert "line 1: # Project: <project-name>" in entry.meanwhile
    assert 'docs/OPERATIONS.md, "The project README"' in entry.how_to_answer
    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 0 and out.endswith("; inbox: INBOX-0001 still open\n"), out
    assert [e.entry_id for e in _open_entries(root)] == ["INBOX-0001"]
    assert _cfg(root).read_bytes() == cfg_before


def test_a_failing_inbox_write_exits_1_and_leaves_project_cfg(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    cfg_before = _cfg(root).read_bytes()

    def fail(*_args: object, **_kwargs: object) -> None:
        raise inbox.InboxIoError("inbox.write_failed", "the inbox could not be written", "ls /")

    monkeypatch.setattr(inbox, "write_entry", fail)
    code, out = _run(capsys, root, _scripts_dir(tmp_path), "--apply")
    assert code == 1
    assert out.count("\n") == 1 and "not applied: inbox: inbox.write_failed" in out
    assert _cfg(root).read_bytes() == cfg_before


# ---------------------------------------------------------------------------
# --apply: a pass
# ---------------------------------------------------------------------------


def _without_line(text: bytes, line: bytes) -> list[bytes]:
    lines = text.split(b"\n")
    lines.remove(line)
    return lines


@pytest.mark.parametrize("cfg", [_CFG_WITH_KEY, _CFG_WITHOUT_KEY], ids=["key-present", "key-absent"])
def test_a_passing_apply_closes_the_entry_and_sets_only_the_flag(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], cfg: str
) -> None:
    root = _kanban(tmp_path, _TEMPLATE, cfg)
    scripts = _scripts_dir(tmp_path)
    _run(capsys, root, scripts, "--apply")
    os.chmod(_cfg(root), 0o640)
    before = _cfg(root).read_bytes()

    _readme(root).write_text(_FILLED, encoding="utf-8")
    code, out = _run(capsys, root, scripts, "--apply")
    assert (code, out) == (0, "ok; inbox: closed INBOX-0001; verify_project set false\n")

    assert _open_entries(root) == ()
    (closed,) = inbox.read_inbox(OpsContext(kanban_root=root), _PROJECT).done
    assert closed.answer.startswith("verified at ")
    after = _cfg(root).read_bytes()
    assert b"verify_project = false" in after.split(b"\n")
    kept_before = _without_line(before, b"verify_project = true") if "verify_project" in cfg else before.split(b"\n")
    assert _without_line(after, b"verify_project = false") == kept_before
    assert stat.S_IMODE(_cfg(root).stat().st_mode) == 0o640


def _other_lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if not line.startswith("verify_project")]


@pytest.mark.parametrize("cfg", [_LEGACY_CFG_WITH_KEY, _LEGACY_CFG_WITHOUT_KEY], ids=["key-present", "key-absent"])
def test_a_passing_apply_on_a_legacy_project_cfg_sets_the_bare_flag_its_reader_reads(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], cfg: str
) -> None:
    root = _kanban(tmp_path, _TEMPLATE, cfg, cfg_name="PROJECT.cfg")
    project_dir = root / "projects" / _PROJECT
    legacy = project_dir / "PROJECT.cfg"
    scripts = _scripts_dir(tmp_path)
    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 0 and out.endswith("; inbox: opened INBOX-0001\n"), out
    (entry,) = _open_entries(root)
    assert f"in {legacy}." in entry.how_to_answer, entry.how_to_answer
    os.chmod(legacy, 0o640)
    before = legacy.read_text(encoding="utf-8")

    _readme(root).write_text(_FILLED, encoding="utf-8")
    code, out = _run(capsys, root, scripts, "--apply")

    assert (code, out) == (0, "ok; inbox: closed INBOX-0001; verify_project set false\n")
    assert not _cfg(root).exists(), "the pass created a project.cfg beside the legacy PROJECT.cfg"
    after = legacy.read_text(encoding="utf-8")
    assert after.count("verify_project=false\n") == 1, after
    assert _other_lines(after) == _other_lines(before)
    assert project_cfg.project_cfg_file(project_dir) == legacy
    assert project_cfg.read_cfg_key(legacy, "project", "verify_project") == "false"
    for key, value in (("project_name", "demo"), ("branch_prefix", "ai_"), ("dev_tree_path", "/srv/demo")):
        assert project_cfg.read_cfg_key(legacy, "project", key) == value
    assert stat.S_IMODE(legacy.stat().st_mode) == 0o640

    assert _run(capsys, root, scripts, "--apply") == (0, "ok\n")
    assert legacy.read_text(encoding="utf-8") == after


_NO_CFG_CLAUSE = "; verify_project not written: no project.cfg or PROJECT.cfg"


def _kanban_without_cfg(tmp_path: pathlib.Path, readme: str | None) -> pathlib.Path:
    """A kanban root whose one project has neither project.cfg nor PROJECT.cfg."""
    root = _kanban(tmp_path, readme)
    _cfg(root).unlink()
    return root


def _cfg_files(root: pathlib.Path) -> list[str]:
    project_dir = root / "projects" / _PROJECT
    return sorted(path.name for path in project_dir.iterdir() if path.name.lower() == "project.cfg")


@pytest.mark.parametrize("readme", [_TEMPLATE, None], ids=["placeholders", "no-readme"])
def test_a_failing_apply_with_no_config_file_opens_one_entry_and_keeps_it(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], readme: str | None
) -> None:
    root = _kanban_without_cfg(tmp_path, readme)
    scripts = _scripts_dir(tmp_path)
    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 0 and out.endswith("; inbox: opened INBOX-0001\n"), out
    (entry,) = _open_entries(root)
    assert entry.source == project_readme.SOURCE and f"project {_PROJECT}" in entry.question
    assert "has no project.cfg or PROJECT.cfg" in entry.how_to_answer, entry.how_to_answer
    assert "sets verify_project = false" not in entry.how_to_answer, entry.how_to_answer

    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 0 and out.endswith("; inbox: INBOX-0001 still open\n"), out
    assert [e.entry_id for e in _open_entries(root)] == ["INBOX-0001"]
    assert _cfg_files(root) == [], "a failing run created a config file"


def test_a_passing_apply_with_no_config_file_closes_the_entry_and_creates_no_file(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _kanban_without_cfg(tmp_path, _TEMPLATE)
    scripts = _scripts_dir(tmp_path)
    _run(capsys, root, scripts, "--apply")
    assert len(_open_entries(root)) == 1

    _readme(root).write_text(_FILLED, encoding="utf-8")
    code, out = _run(capsys, root, scripts, "--apply")

    assert (code, out) == (0, f"ok; inbox: closed INBOX-0001{_NO_CFG_CLAUSE}\n")
    assert _open_entries(root) == ()
    (closed,) = inbox.read_inbox(OpsContext(kanban_root=root), _PROJECT).done
    assert closed.answer.startswith("verified at ")
    assert _cfg_files(root) == [], "the pass created a config file"
    assert project_cfg.project_cfg_file(root / "projects" / _PROJECT) is None

    check = project_readme.check_project_readme(root, _PROJECT, scripts_dir=scripts)
    outcome = project_readme.apply_check(root, check)
    assert outcome == project_readme.ApplyOutcome(no_flag_file=True)
    assert _run(capsys, root, scripts, "--apply") == (0, f"ok{_NO_CFG_CLAUSE}\n")
    assert _cfg_files(root) == []


def test_an_entry_the_operator_answered_keeps_its_answer_when_closed(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    scripts = _scripts_dir(tmp_path)
    _run(capsys, root, scripts, "--apply")
    inbox.answer_entry(OpsContext(kanban_root=root), _PROJECT, "INBOX-0001", "filling it in")
    _readme(root).write_text(_FILLED, encoding="utf-8")
    _run(capsys, root, scripts, "--apply")
    (closed,) = inbox.read_inbox(OpsContext(kanban_root=root), _PROJECT).done
    assert closed.answer == "filling it in"


def test_a_failing_close_writes_no_flag(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    scripts = _scripts_dir(tmp_path)
    _run(capsys, root, scripts, "--apply")
    _readme(root).write_text(_FILLED, encoding="utf-8")
    cfg_before = _cfg(root).read_bytes()

    def fail(*_args: object, **_kwargs: object) -> None:
        raise inbox.InboxIoError("inbox.write_failed", "the inbox could not be written", "ls /")

    monkeypatch.setattr(inbox, "close_entry", fail)
    code, out = _run(capsys, root, scripts, "--apply")
    assert code == 1 and out.startswith("ok; not applied: inbox: inbox.write_failed")
    assert _cfg(root).read_bytes() == cfg_before


def test_rearming_by_hand_opens_an_entry_again(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    scripts = _scripts_dir(tmp_path)
    _run(capsys, root, scripts, "--apply")
    _readme(root).write_text(_FILLED, encoding="utf-8")
    _run(capsys, root, scripts, "--apply")
    assert b"verify_project = false" in _cfg(root).read_bytes()

    _readme(root).write_text(_FILLED.replace("`/srv/demo`", "`<path>`"), encoding="utf-8")
    _cfg(root).write_text(_cfg(root).read_text(encoding="utf-8").replace("= false", "= true"), encoding="utf-8")
    code, out = _run(capsys, root, scripts, "--apply")
    assert (code, out) == (0, "1 placeholder(s) at line 7; inbox: opened INBOX-0002\n")
    assert b"verify_project = true" in _cfg(root).read_bytes()


# ---------------------------------------------------------------------------
# Exit codes and routing
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_readme_exits_1_with_one_line(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _kanban(tmp_path, _FILLED)
    os.chmod(_readme(root), 0)
    try:
        code, out = _run(capsys, root, _scripts_dir(tmp_path), "--apply")
    finally:
        os.chmod(_readme(root), 0o644)
    assert code == 1
    assert out.count("\n") == 1 and out.startswith("not checked: cannot read the project README")
    assert not (root / "projects" / _PROJECT / "operator-inbox.md").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory write permission")
def test_an_unwritable_project_cfg_exits_1_and_leaves_it(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _kanban(tmp_path, _FILLED)
    project_dir = root / "projects" / _PROJECT
    before = _cfg(root).read_bytes()
    os.chmod(project_dir, 0o555)
    try:
        code, out = _run(capsys, root, _scripts_dir(tmp_path), "--apply")
    finally:
        os.chmod(project_dir, 0o755)
    assert code == 1
    assert out.count("\n") == 1 and out.startswith("ok; not applied: cannot write ")
    assert _cfg(root).read_bytes() == before
    assert sorted(path.name for path in project_dir.iterdir()) == ["README.md", "project.cfg"]


def test_a_missing_template_exits_1_with_one_line(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _kanban(tmp_path, _FILLED)
    code, out = _run(capsys, root, tmp_path / "nowhere" / "scripts")
    assert code == 1
    assert out.count("\n") == 1 and out.startswith("not checked: cannot read the installed project README template")


@pytest.mark.parametrize(
    "argv",
    [
        ["check_project_readme", "--project=demo"],
        ["check_project_readme", "--kanban-root=/x"],
        ["check_project_readme", "--kanban-root=/x", "--project=demo", "--bogus"],
        ["check_project_readme", "--kanban-root=/x", "--project=../demo"],
    ],
    ids=["no-root", "no-project", "unknown-option", "bad-project-name"],
)
def test_a_usage_error_exits_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        project_readme._cli_main(argv)
    assert raised.value.code == 2
    assert capsys.readouterr().out == ""


def test_the_ops_package_routes_the_verb(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path, _TEMPLATE)
    scripts = _scripts_dir(tmp_path)
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR)})
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pgai_agent_kanban.ops",
            "check_project_readme",
            f"--kanban-root={root}",
            f"--project={_PROJECT}",
            f"--scripts-dir={scripts}",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "5 placeholder(s) at line 1, 7, 8, 10, 17\n"), result.stderr
