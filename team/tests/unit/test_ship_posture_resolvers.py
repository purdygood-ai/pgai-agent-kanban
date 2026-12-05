"""
test_ship_posture_resolvers.py
==============================
Unit tests proving the two ship-posture resolvers agree:

  - pp_ship_posture()      in team/scripts/lib/project_paths.sh (bash)
  - resolve_ship_posture() in team/pgai_agent_kanban/overwatch/resolution_matrix.py

Each case builds one synthetic kanban root under tmp_path (a kanban.cfg and
one project's config file) and runs BOTH resolvers against that same root.
The bash side runs as a real subprocess that sources the shipped library;
the Python side is the real function, its warning stream captured. For
every case the two must return the same posture, both must return it
without failing, both must print the same number of warning lines (zero
or one), and a warning's text after its per-language prefix must be
identical.

Cases covered:
  - ship_posture = always or matrix, from either file, takes effect as set
    and silently, on a push_to_remote = false lane, a push_to_remote = true
    lane and a lane with no push_to_remote at all
  - project.cfg overriding kanban.cfg in both directions; a blank
    project.cfg value falling through; an inline comment after the value;
    a legacy PROJECT.cfg (bare key=value) read by both
  - the key absent (no files, empty files, blank values) or unrecognized
    in either file -> matrix, one warning line naming the file(s) and the
    accepted values, and exactly one open operator inbox entry naming the
    project, the file to edit and matrix|always -- the second resolver's
    run adds none, and neither does a later unrecognized value
  - the retired ship_posture_confirm_remote, in project.cfg, kanban.cfg or
    both, with any value -> one NOTE line naming each file and the key as
    retired; the posture is what ship_posture alone says
  - an inbox write that fails -> one more warning line, same text in both,
    and the posture is still matrix

No live kanban root is touched: every case runs in a throwaway root under
tmp_path with KANBAN_ROOT, PGAI_AGENT_KANBAN_ROOT_PATH and
PGAI_AGENT_KANBAN_TEMP_DIR pointed into it and PGAI_TASKS_DIR and
PGAI_PROJECT_ROOT cleared (the project README's live-install sandbox).
"""

from __future__ import annotations

import io
import pathlib
from dataclasses import dataclass

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from pgai_agent_kanban.overwatch.resolution_matrix import (
    SHIP_POSTURE_ALWAYS,
    SHIP_POSTURE_MATRIX,
    resolve_ship_posture,
)
from tests.unit.shell_harness import run_bash

_LIB = "scripts/lib/project_paths.sh"
_PROJECT = "posture-proj"
_BASH_PREFIX = "project_paths.sh: pp_ship_posture: "
_PY_PREFIX = "resolution_matrix: resolve_ship_posture: "

# What the warning for an absent key names; {...} fields are filled from _build_root.
_UNSET = ("WARNING: [release] ship_posture is not set", "{project_cfg_path}", "{kanban_cfg_path}", "matrix|always")
_RETIRED = ("NOTE: [release] ship_posture_confirm_remote", "is retired")


@dataclass(frozen=True)
class PostureCase:
    """One fixture kanban root and what both resolvers must do with it.

    ``project_cfg`` / ``kanban_cfg`` are the file bodies (None = the file
    does not exist). ``project_cfg_name`` selects project.cfg or the legacy
    PROJECT.cfg. ``lines`` holds one tuple per stderr line expected, in
    order, each listing substrings that line must carry; empty means a
    silent resolution. ``inbox_file`` names the file the one operator
    inbox entry must tell the operator to edit; empty means no entry.
    """

    id: str
    project_cfg: str | None
    kanban_cfg: str | None
    expected: str
    lines: tuple = ()
    inbox_file: str = ""
    project_cfg_name: str = "project.cfg"


_LOCAL = "[project]\npush_to_remote = false\n"
_REMOTE = "[project]\npush_to_remote = true\n"

_CASES = [
    # The one key, set: it takes effect as written, silently, on any lane.
    PostureCase("project_always_remote_lane", _REMOTE + "[release]\nship_posture = always\n", None, SHIP_POSTURE_ALWAYS),
    PostureCase("project_always_local_lane", _LOCAL + "[release]\nship_posture = always\n", None, SHIP_POSTURE_ALWAYS),
    PostureCase("kanban_only_always_remote_lane", _REMOTE, "[release]\nship_posture = always\n", SHIP_POSTURE_ALWAYS),
    PostureCase("kanban_only_always_no_push_key", "[project]\n", "[release]\nship_posture = always\n", SHIP_POSTURE_ALWAYS),
    PostureCase("kanban_only_always_no_project_cfg", None, "[release]\nship_posture = always\n", SHIP_POSTURE_ALWAYS),
    PostureCase("project_matrix_local_lane", _LOCAL + "[release]\nship_posture = matrix\n", None, SHIP_POSTURE_MATRIX),
    PostureCase("project_matrix_remote_lane", _REMOTE + "[release]\nship_posture = matrix\n", None, SHIP_POSTURE_MATRIX),
    PostureCase("kanban_only_matrix", _LOCAL, "[release]\nship_posture = matrix\n", SHIP_POSTURE_MATRIX),
    PostureCase(
        "project_always_overrides_kanban_matrix",
        _REMOTE + "[release]\nship_posture = always\n",
        "[release]\nship_posture = matrix\n",
        SHIP_POSTURE_ALWAYS,
    ),
    PostureCase(
        "project_matrix_overrides_kanban_always",
        _LOCAL + "[release]\nship_posture = matrix\n",
        "[release]\nship_posture = always\n",
        SHIP_POSTURE_MATRIX,
    ),
    PostureCase(
        "blank_project_value_falls_through_to_kanban",
        _REMOTE + "[release]\nship_posture =\n",
        "[release]\nship_posture = always\n",
        SHIP_POSTURE_ALWAYS,
    ),
    PostureCase(
        "inline_comment_after_value",
        _LOCAL + "[release]\nship_posture = always   # checkpoint lane\n",
        None,
        SHIP_POSTURE_ALWAYS,
    ),
    PostureCase(
        "legacy_project_cfg_bare_key",
        "push_to_remote=false\nship_posture=always\n",
        None,
        SHIP_POSTURE_ALWAYS,
        project_cfg_name="PROJECT.cfg",
    ),
    PostureCase(
        "legacy_project_cfg_bare_matrix",
        "push_to_remote=false\nship_posture=matrix\n",
        "[release]\nship_posture = always\n",
        SHIP_POSTURE_MATRIX,
        project_cfg_name="PROJECT.cfg",
    ),
    # No built-in value: absent or blank everywhere -> matrix, a warning, one inbox entry.
    PostureCase("absent_everywhere", None, None, SHIP_POSTURE_MATRIX, (_UNSET,), "{project_cfg_path}"),
    PostureCase(
        "absent_with_empty_files", "[project]\n", "[release]\n", SHIP_POSTURE_MATRIX, (_UNSET,), "{project_cfg_path}"
    ),
    PostureCase("absent_local_lane", _LOCAL, None, SHIP_POSTURE_MATRIX, (_UNSET,), "{project_cfg_path}"),
    PostureCase("absent_remote_lane", _REMOTE, "[release]\n", SHIP_POSTURE_MATRIX, (_UNSET,), "{project_cfg_path}"),
    PostureCase(
        "blank_in_both",
        _LOCAL + "[release]\nship_posture =\n",
        "[release]\nship_posture =\n",
        SHIP_POSTURE_MATRIX,
        (_UNSET,),
        "{project_cfg_path}",
    ),
    # Unrecognized -> matrix, a warning naming the file and value, one inbox entry naming that file.
    PostureCase(
        "unrecognized_project_value",
        _LOCAL + "[release]\nship_posture = alwasy\n",
        "[release]\nship_posture = always\n",
        SHIP_POSTURE_MATRIX,
        (("WARNING: unrecognized value 'alwasy'", "{project_cfg_path}", "matrix|always"),),
        "{project_cfg_path}",
    ),
    PostureCase(
        "unrecognized_kanban_value",
        _REMOTE,
        "[release]\nship_posture = Always\n",
        SHIP_POSTURE_MATRIX,
        (("WARNING: unrecognized value 'Always'", "{kanban_cfg_path}", "matrix|always"),),
        "{kanban_cfg_path}",
    ),
    # The retired confirm key changes nothing and draws one NOTE line.
    PostureCase(
        "retired_confirm_false_with_always",
        _REMOTE + "[release]\nship_posture = always\nship_posture_confirm_remote = false\n",
        None,
        SHIP_POSTURE_ALWAYS,
        ((*_RETIRED, "{project_cfg_path}"),),
    ),
    PostureCase(
        "retired_confirm_true_with_matrix_in_kanban",
        _REMOTE + "[release]\nship_posture = matrix\n",
        "[release]\nship_posture_confirm_remote = true\n",
        SHIP_POSTURE_MATRIX,
        ((*_RETIRED, "{kanban_cfg_path}"),),
    ),
    PostureCase(
        "retired_confirm_in_both_files",
        _REMOTE + "[release]\nship_posture_confirm_remote = true\n",
        "[release]\nship_posture = always\nship_posture_confirm_remote = false\n",
        SHIP_POSTURE_ALWAYS,
        ((*_RETIRED, "{project_cfg_path} and {kanban_cfg_path}"),),
    ),
    PostureCase(
        "retired_confirm_true_without_posture",
        _REMOTE + "[release]\nship_posture_confirm_remote = true\n",
        None,
        SHIP_POSTURE_MATRIX,
        ((*_RETIRED, "{project_cfg_path}"), _UNSET),
        "{project_cfg_path}",
    ),
]


@dataclass(frozen=True)
class Resolved:
    """What one resolver produced for one fixture root."""

    posture: str
    lines: list
    returncode: int
    raw: str  # full captured output, for failure messages


@pytest.fixture(autouse=True)
def _no_inherited_project_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear the two pre-resolved live-install paths for every case (live-install sandbox)."""
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)


def _build_root(tmp_path: pathlib.Path, case: PostureCase) -> dict:
    """Write the case's config files under a throwaway root in tmp_path; return the paths used."""
    root = tmp_path / "kanban"
    project_root = root / "projects" / _PROJECT
    project_root.mkdir(parents=True)
    (root / "tmp").mkdir()
    project_cfg_path = project_root / case.project_cfg_name
    kanban_cfg_path = root / "kanban.cfg"
    if case.project_cfg is not None:
        project_cfg_path.write_text(case.project_cfg, encoding="utf-8")
    if case.kanban_cfg is not None:
        kanban_cfg_path.write_text(case.kanban_cfg, encoding="utf-8")
    return {
        "root": root,
        "project_cfg_path": str(project_cfg_path),
        "kanban_cfg_path": str(kanban_cfg_path),
    }


def _sandbox_env(root: pathlib.Path, **extra: str) -> dict:
    """The root names a bash run sees: all pointed into the throwaway *root*."""
    return {
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        **extra,
    }


def _prefixed_lines(text: str, prefix: str) -> list:
    """Every line in *text* carrying the resolver's prefix, with the prefix removed."""
    return [line[len(prefix) :] for line in text.splitlines() if line.startswith(prefix)]


def _run_bash_resolver(tmp_path: pathlib.Path, root: pathlib.Path) -> Resolved:
    result = run_bash(
        tmp_path,
        f"source {_LIB} && pp_ship_posture {_PROJECT}",
        extra_env=_sandbox_env(root, PGAI_PROJECT_NAME=""),
    )
    return Resolved(
        posture=result.stdout.strip(),
        lines=_prefixed_lines(result.stderr, _BASH_PREFIX),
        returncode=result.returncode,
        raw=f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}",
    )


def _run_python_resolver(root: pathlib.Path) -> Resolved:
    stream = io.StringIO()
    posture = resolve_ship_posture(_PROJECT, str(root), stream=stream)
    text = stream.getvalue()
    return Resolved(
        posture=posture,
        lines=_prefixed_lines(text, _PY_PREFIX),
        returncode=0,
        raw=f"--- returned ---\n{posture}\n--- stream ---\n{text}",
    )


def _open_entries(root: pathlib.Path) -> tuple:
    return inbox.list_open(OpsContext(kanban_root=root), _PROJECT)


@pytest.mark.parametrize("case", _CASES, ids=[c.id for c in _CASES])
def test_bash_and_python_ship_posture_resolvers_agree(tmp_path: pathlib.Path, case: PostureCase) -> None:
    """Both resolvers return the expected posture for the same fixture root,
    exit cleanly, print the same lines (or none), and between them leave
    exactly the one inbox entry the case expects (or none)."""
    paths = _build_root(tmp_path, case)
    bash = _run_bash_resolver(tmp_path, paths["root"])
    python = _run_python_resolver(paths["root"])
    entries = _open_entries(paths["root"])
    diag = f"bash:\n{bash.raw}\npython:\n{python.raw}\ninbox: {entries}"

    assert bash.returncode == 0, diag
    assert bash.posture == case.expected, diag
    assert python.posture == case.expected, diag

    assert len(bash.lines) == len(case.lines), diag
    assert bash.lines == python.lines, diag
    for line, needles in zip(bash.lines, case.lines):
        for needle in needles:
            assert needle.format(**paths) in line, diag

    if not case.inbox_file:
        assert entries == (), diag
        return
    assert len(entries) == 1, diag
    entry = entries[0]
    assert f"'{_PROJECT}'" in entry.question, diag
    assert case.inbox_file.format(**paths) in entry.how_to_answer, diag
    assert "matrix|always" in entry.how_to_answer, diag


def test_unset_then_unrecognized_posture_keeps_one_inbox_entry(tmp_path: pathlib.Path) -> None:
    """The entry's source and question name only the project, so a project
    that goes from an absent key to a typo still has one open entry, and
    repeated resolutions add none."""
    case = next(c for c in _CASES if c.id == "absent_local_lane")
    paths = _build_root(tmp_path, case)
    for _ in range(2):
        assert _run_bash_resolver(tmp_path, paths["root"]).posture == SHIP_POSTURE_MATRIX
        assert _run_python_resolver(paths["root"]).posture == SHIP_POSTURE_MATRIX
    pathlib.Path(paths["project_cfg_path"]).write_text(_LOCAL + "[release]\nship_posture = alwasy\n", encoding="utf-8")
    assert _run_python_resolver(paths["root"]).posture == SHIP_POSTURE_MATRIX
    assert len(_open_entries(paths["root"])) == 1


def test_failed_inbox_write_is_narrated_and_still_resolves_to_matrix(tmp_path: pathlib.Path) -> None:
    """With the inbox lock directory unusable (a file where the project's
    locks/ belongs), both resolvers add one warning line saying the entry
    was not written, with the same text, and still answer matrix with status 0."""
    case = next(c for c in _CASES if c.id == "absent_remote_lane")
    paths = _build_root(tmp_path, case)
    lock_dir = inbox.inbox_lock_path(OpsContext(kanban_root=paths["root"]), _PROJECT).parent
    lock_dir.write_text("not a directory\n", encoding="utf-8")
    bash = _run_bash_resolver(tmp_path, paths["root"])
    python = _run_python_resolver(paths["root"])
    diag = f"bash:\n{bash.raw}\npython:\n{python.raw}"

    assert bash.returncode == 0, diag
    assert bash.posture == python.posture == SHIP_POSTURE_MATRIX, diag
    assert len(bash.lines) == 2, diag
    assert bash.lines == python.lines, diag
    assert "could not write the operator inbox entry" in bash.lines[1], diag
    assert _open_entries(paths["root"]) == (), diag


def test_inbox_opt_out_prints_the_same_warning_and_writes_no_entry(tmp_path: pathlib.Path) -> None:
    """pp_ship_posture --no-inbox and resolve_ship_posture(inbox=False) --
    for a caller that writes nothing -- still answer matrix with the same
    warning line, and leave the inbox file uncreated."""
    case = next(c for c in _CASES if c.id == "absent_remote_lane")
    paths = _build_root(tmp_path, case)
    result = run_bash(
        tmp_path,
        f"source {_LIB} && pp_ship_posture --no-inbox {_PROJECT}",
        extra_env=_sandbox_env(paths["root"], PGAI_PROJECT_NAME=""),
    )
    stream = io.StringIO()
    posture = resolve_ship_posture(_PROJECT, str(paths["root"]), stream=stream, inbox=False)
    diag = f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n--- python ---\n{stream.getvalue()}"

    assert result.returncode == 0 and result.stdout == "matrix\n" and posture == SHIP_POSTURE_MATRIX, diag
    bash_lines = _prefixed_lines(result.stderr, _BASH_PREFIX)
    assert len(bash_lines) == 1 and bash_lines == _prefixed_lines(stream.getvalue(), _PY_PREFIX), diag
    assert not inbox.inbox_path(OpsContext(kanban_root=paths["root"]), _PROJECT).exists(), diag


def test_bash_resolver_writes_nothing_but_the_warning_to_stderr(tmp_path: pathlib.Path) -> None:
    """The unrecognized-value fallback is exactly one stderr line in total --
    the inbox write and the rest of the library leak nothing around it --
    and stdout is only the posture."""
    case = next(c for c in _CASES if c.id == "unrecognized_project_value")
    paths = _build_root(tmp_path, case)
    result = run_bash(
        tmp_path,
        f"source {_LIB} && pp_ship_posture {_PROJECT}",
        extra_env=_sandbox_env(paths["root"]),
    )
    diag = f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    assert result.returncode == 0, diag
    assert result.stdout == "matrix\n", diag
    assert len(result.stderr.splitlines()) == 1, diag


def test_python_resolver_defaults_its_warning_stream_to_stderr(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """Without an explicit stream the Python resolver warns on stderr, one
    line, and leaves stdout untouched."""
    case = next(c for c in _CASES if c.id == "unrecognized_kanban_value")
    paths = _build_root(tmp_path, case)
    assert resolve_ship_posture(_PROJECT, str(paths["root"])) == SHIP_POSTURE_MATRIX
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1, captured.err


def test_bash_resolver_uses_pgai_project_name_when_no_argument(tmp_path: pathlib.Path) -> None:
    """Like every pp_* accessor, the project name falls back to
    PGAI_PROJECT_NAME when no argument is passed."""
    case = next(c for c in _CASES if c.id == "project_always_local_lane")
    paths = _build_root(tmp_path, case)
    result = run_bash(
        tmp_path,
        f"source {_LIB} && pp_ship_posture",
        extra_env=_sandbox_env(paths["root"], PGAI_PROJECT_NAME=_PROJECT),
    )
    diag = f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    assert result.returncode == 0, diag
    assert result.stdout.strip() == SHIP_POSTURE_ALWAYS, diag
