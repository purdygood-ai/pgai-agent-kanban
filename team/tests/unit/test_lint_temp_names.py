"""
test_lint_temp_names.py -- unit tests for team/scripts/lint_temp_names.py.

Most tests build a small repository-shaped tree under ``tmp_path``: a name
list (the real ``temp_names.py`` with its ``TEMP_NAMES`` replaced by a few
fixture entries) and a handful of seeded creator scripts and modules. The
lint is pointed at it with ``--repo-root``. Two tests work on a copy of the
real tree's sources instead, and compare the lint's findings on the copy
before and after one edit, so they hold whatever the real tree's own
findings are.

Coverage:

  1. A ``pgai_mktemp`` call whose name no entry matches is reported by file,
     line and name; one an entry matches is not.
  2. A mention in a comment or in heredoc text is not a creator.
  3. An entry nothing creates is reported; a ``DECLARED`` entry is not.
  4. A name built only from a variable is reported as unresolved, by file
     and line. A variable-name site the name list's VARIABLE_NAME_SITES
     names (file and statement, whitespace and trailing comment aside) is
     accepted; the same statement in another file and another statement in
     the same file are still reported, and an entry matching no site is
     reported as unused. One entry accepts one site: of two identical
     statements in its file it accepts the lower line, whatever the scan
     order, and the other is reported; a second identical entry accepts it.
  5. The creator set: ``pgai_temp_subdir``'s first segment, fixed names
     joined to the temp root (directly, through a root variable, and with
     variable parts), a ``printf '%s/NAME'`` format given the root (its
     arguments on a continuation line), a name in a project subtree
     (``projects/<project>/NAME``), a function's local root variable not
     spoiled by the same name in another function, escaped ``\\$`` text
     not counted; Python ``tempfile``
     calls given ``dir=`` of the temp root, ``/`` and f-string joins, a root
     passed in as a parameter, and a root a bash caller hands to a module's
     ``--base`` option.
  6. On a copy of the real tree: the project temp-folder resolver in
     project_paths.sh is accepted while an added ``printf '%s/%s'`` join of
     the temp root to a variable is reported as unresolved; an added
     ``pgai_mktemp newname`` call is reported naming ``newname``; a ``${dir%/}/NAME`` join through a root
     variable with an empty fallback, a ``printf '%s/NAME'`` join and a
     bare ``pgai_mktemp_d NAME`` command are each reported by file and
     line; an added entry with no creator is reported naming it; the
     creator set includes the unwind backup folder.
  7. The runners' call-site blocks merge the findings per instance and
     exit the same with and without findings; ``--help`` says what the lint
     checks and how to clear a finding; a missing name list exits 2.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent  # team/
_REPO_ROOT = _TEAM_DIR.parent
_SCRIPTS_DIR = _TEAM_DIR / "scripts"
_LINT_SCRIPT = _SCRIPTS_DIR / "lint_temp_names.py"
_NAMES_MODULE = _TEAM_DIR / "pgai_agent_kanban" / "lib" / "temp_names.py"
_GATED_RUNNER_LINT = _SCRIPTS_DIR / "lib" / "gated_runner_lint.sh"

_spec = importlib.util.spec_from_file_location("lint_temp_names", _LINT_SCRIPT)
assert _spec is not None and _spec.loader is not None
_lint = importlib.util.module_from_spec(_spec)
# Registered before it runs: its dataclasses resolve their module through sys.modules.
sys.modules[_spec.name] = _lint
_spec.loader.exec_module(_lint)

#: The source directories a copy of the real tree carries (the ones the lint reads).
_COPIED_DIRS = ("team/scripts", "team/verification", "team/pgai_agent_kanban", "team/pm-agent")


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _fixture_tree(
    tmp_path: pathlib.Path, entries: str, files: dict[str, str], accepted: str = ""
) -> pathlib.Path:
    """A repository root holding a name list with *entries* as TEMP_NAMES, *accepted* as
    VARIABLE_NAME_SITES, and each of *files*."""
    root = tmp_path / "repo"
    real = _NAMES_MODULE.read_text(encoding="utf-8")
    _write(
        root / _lint.NAMES_MODULE,
        f"{real}\n\nTEMP_NAMES = (\n{entries})\nVARIABLE_NAME_SITES = (\n{accepted})\n",
    )
    for rel, text in files.items():
        _write(root / rel, text)
    return root


def _run(root: pathlib.Path, tmp_path: pathlib.Path) -> tuple[int, list[dict]]:
    """Run the lint in process on *root*; return its exit code and findings."""
    findings_file = tmp_path / "findings.json"
    code = _lint.main(["--repo-root", str(root), "--findings-file", str(findings_file)])
    return code, json.loads(findings_file.read_text(encoding="utf-8"))


def _kinds(findings: list[dict], kind: str) -> list[dict]:
    return [f for f in findings if f["kind"] == kind]


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _env(tmp_path: pathlib.Path) -> dict:
    sandbox = tmp_path / "sandbox"
    (sandbox / "tmp").mkdir(parents=True, exist_ok=True)
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(sandbox),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sandbox),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(sandbox / "tmp"),
        },
    )


# ---------------------------------------------------------------------------
# Both sides of the comparison
# ---------------------------------------------------------------------------


def test_an_unlisted_mktemp_call_is_reported_by_file_line_and_name(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(
        tmp_path,
        '    _entry("listed.*", "team/scripts/make.sh", SELF),\n',
        {
            "team/scripts/make.sh": (
                "#!/usr/bin/env bash\n" 'a="$(pgai_mktemp listed)"\n' 'b="$(pgai_mktemp_d newname)"\n'
            )
        },
    )

    code, findings = _run(root, tmp_path)

    assert code == 0
    assert [(f["file"], f["line"], f["name"]) for f in _kinds(findings, "unlisted")] == [
        ("team/scripts/make.sh", 3, "newname.*")
    ], findings
    assert "newname" in findings[0]["cause"]
    assert "_entry('newname.*', 'team/scripts/make.sh', SELF)" in findings[0]["remedy"]
    assert _kinds(findings, "uncreated") == []


def test_mentions_in_comments_and_heredoc_text_are_not_creators(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(
        tmp_path,
        '    _entry("commented.*", "team/scripts/notes.sh", SELF),\n',
        {
            "team/scripts/notes.sh": (
                "#!/usr/bin/env bash\n"
                "# pgai_mktemp commented\n"
                'echo hi  # x="$(pgai_mktemp trailing)"\n'
                "cat <<EOF\n"
                "pgai_mktemp inheredoc\n"
                "\\$(pgai_temp_dir)/inheredoc-too\n"
                "EOF\n"
            )
        },
    )

    code, findings = _run(root, tmp_path)

    assert code == 0
    assert _kinds(findings, "unlisted") == [], findings
    assert [f["name"] for f in _kinds(findings, "uncreated")] == ["commented.*"], findings


def test_an_entry_nothing_creates_is_reported_and_a_declared_one_is_not(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(
        tmp_path,
        '    _entry("made", "team/scripts/make.sh", PURGE),\n'
        '    _entry("orphaned-entry", "team/scripts/make.sh", PURGE),\n'
        '    _entry("left-by-an-earlier-run", DECLARED, PURGE, "nothing makes it today"),\n',
        {"team/scripts/make.sh": '#!/usr/bin/env bash\nd="$(pgai_temp_subdir made)"\n'},
    )

    code, findings = _run(root, tmp_path)

    assert code == 0
    uncreated = _kinds(findings, "uncreated")
    assert [f["name"] for f in uncreated] == ["orphaned-entry"], findings
    assert uncreated[0]["file"] == _lint.NAMES_MODULE
    assert "DECLARED" in uncreated[0]["remedy"]


def test_a_name_built_only_from_a_variable_is_reported_as_unresolved(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(
        tmp_path,
        "",
        {
            "team/scripts/vary.sh": (
                "#!/usr/bin/env bash\n" 'f="$(pgai_mktemp "$prefix")"\n' 'd="$(pgai_temp_dir)/${name}"\n'
            ),
            "team/pgai_agent_kanban/vary.py": (
                "import pathlib\n"
                "from pgai_agent_kanban.lib.temp_root import resolve_temp_root\n"
                "def make(name):\n"
                "    return pathlib.Path(resolve_temp_root()) / name\n"
            ),
        },
    )

    code, findings = _run(root, tmp_path)

    assert code == 0
    unresolved = sorted((f["file"], f["line"]) for f in _kinds(findings, "unresolved"))
    assert unresolved == [
        ("team/pgai_agent_kanban/vary.py", 4),
        ("team/scripts/vary.sh", 2),
        ("team/scripts/vary.sh", 3),
    ], findings
    assert _kinds(findings, "unlisted") == []


def test_only_the_accepted_variable_name_site_is_cleared(tmp_path: pathlib.Path) -> None:
    join = "printf '%s/%s' \"$(pgai_temp_dir)\" \"$var\""
    other = "printf '%s/%s' \"$(pgai_temp_dir)\" \"$other\""
    root = _fixture_tree(
        tmp_path,
        "",
        {
            "team/scripts/lib/resolver.sh": (
                "#!/usr/bin/env bash\n"
                "resolve() {\n"
                f"    {join.replace(' ', '   ', 1)}  # the configured folder\n"
                f"    {other}\n"
                "}\n"
            ),
            "team/scripts/elsewhere.sh": f"#!/usr/bin/env bash\n{join}\n",
        },
        f"    VariableSite('team/scripts/lib/resolver.sh', {join!r}, 'the configured folder'),\n"
        "    VariableSite('team/scripts/lib/resolver.sh', 'printf gone', 'a site since removed'),\n",
    )

    code, findings = _run(root, tmp_path)
    result = _lint.compare(_lint.collect_sites(root), _lint.load_names_module(root))

    assert code == 0
    assert [(s.file, s.line) for s in result.accepted] == [("team/scripts/lib/resolver.sh", 3)], result
    assert sorted((f["file"], f["line"]) for f in _kinds(findings, "unresolved")) == [
        ("team/scripts/elsewhere.sh", 2),
        ("team/scripts/lib/resolver.sh", 4),
    ], findings
    unresolved = next(f for f in findings if f["kind"] == "unresolved" and f["line"] == 4)
    assert "VARIABLE_NAME_SITES" in unresolved["remedy"]
    assert repr(other) in unresolved["remedy"], unresolved
    assert [(f["file"], f["name"]) for f in _kinds(findings, "unused")] == [(_lint.NAMES_MODULE, "printf gone")]
    gone = _kinds(findings, "unused")[0]
    assert "matches no variable-name creator site" in gone["cause"], gone
    assert "remove the entry when the site is gone" in gone["remedy"], gone
    assert "already accepted by another entry" not in gone["cause"], gone
    assert "Remove this surplus entry" not in gone["remedy"], gone


def test_one_entry_accepts_only_the_lowest_line_of_identical_commands_in_its_file(tmp_path: pathlib.Path) -> None:
    join = "printf '%s/%s' \"$(pgai_temp_dir)\" \"$var\""
    entry = f"    VariableSite('team/scripts/lib/resolver.sh', {join!r}, 'the configured folder'),\n"
    files = {
        "team/scripts/lib/resolver.sh": (
            "#!/usr/bin/env bash\n" f"resolve() {{\n    {join}\n}}\n" f"another() {{\n    {join}\n}}\n"
        ),
    }
    root = _fixture_tree(tmp_path, "", files, entry)

    code, findings = _run(root, tmp_path)
    result = _lint.compare(_lint.collect_sites(root), _lint.load_names_module(root))

    assert code == 0
    assert [(s.file, s.line) for s in result.accepted] == [("team/scripts/lib/resolver.sh", 3)], result
    unresolved = _kinds(findings, "unresolved")
    assert [(f["file"], f["line"]) for f in unresolved] == [("team/scripts/lib/resolver.sh", 6)], findings
    assert "VARIABLE_NAME_SITES" in unresolved[0]["remedy"], unresolved
    assert _kinds(findings, "unused") == []
    # Scan order does not decide which copy is accepted.
    reordered = _lint.compare(list(reversed(_lint.collect_sites(root))), _lint.load_names_module(root))
    assert [(s.file, s.line) for s in reordered.accepted] == [("team/scripts/lib/resolver.sh", 3)], reordered

    # A second entry with the same file and statement accepts the next copy.
    twice = _fixture_tree(tmp_path / "twice", "", files, entry * 2)
    result = _lint.compare(_lint.collect_sites(twice), _lint.load_names_module(twice))
    assert [s.line for s in result.accepted] == [3, 6] and result.unresolved == [] and result.unused == [], result

    # Two identical entries and one copy of the command: the second entry is surplus, and is reported as such.
    one_copy = {"team/scripts/lib/resolver.sh": f"#!/usr/bin/env bash\nresolve() {{\n    {join}\n}}\n"}
    surplus_root = _fixture_tree(tmp_path / "surplus", "", one_copy, entry * 2)
    code, findings = _run(surplus_root, tmp_path / "surplus")
    result = _lint.compare(_lint.collect_sites(surplus_root), _lint.load_names_module(surplus_root))
    assert code == 0
    assert [s.line for s in result.accepted] == [3] and result.unresolved == [], result
    assert len(result.unused) == 1 and result.surplus == result.unused, result
    unused = _kinds(findings, "unused")
    assert [(f["file"], f["name"]) for f in unused] == [(_lint.NAMES_MODULE, join)], findings
    assert "already accepted by another entry" in unused[0]["cause"], unused
    assert "can be removed" in unused[0]["cause"], unused
    assert "matches no variable-name creator site" not in unused[0]["cause"], unused
    assert "Remove this surplus entry" in unused[0]["remedy"], unused
    assert "site is gone" not in unused[0]["remedy"], unused


# ---------------------------------------------------------------------------
# The creator set
# ---------------------------------------------------------------------------


def test_bash_creators_cover_subdirs_root_joins_and_root_variables(tmp_path: pathlib.Path) -> None:
    script = (
        "#!/usr/bin/env bash\n"
        'a="$(pgai_temp_subdir "dashboard/logs")"\n'
        'b="$(pgai_temp_dir)/api"\n'
        '_ROOT="$(pgai_temp_dir)"\n'
        'c="${_ROOT}/fixed-name"\n'
        'd="$(pgai_temp_dir)/${PROJECT}-${VERSION}-notes.patch"\n'
        'e="$(mktemp -d "${PGAI_AGENT_KANBAN_TEMP_DIR}/smoke-XXXXXX")"\n'
        'f="$(pgai_project_temp_dir "$p")/doc/${v}"\n'
        'echo "example: \\$PGAI_AGENT_KANBAN_TEMP_DIR/escaped-example.md"\n'
        'g="$(pgai_mktemp)"\n'
        'h="$(pgai_temp_dir)/projects/${p}/in-a-subtree"\n'
        "memo() {\n"
        '    local root=""\n'
        '    root="$(pgai_temp_dir 2>/dev/null)" || root=""\n'
        "    printf '%s/projects/%s/continued/%s' \\\n"
        '        "$root" "$p" "$x"\n'
        "}\n"
        "other() {\n"
        '    local root="${stamp%/*}"\n'
        '    echo "${root}/not-a-temp-name"\n'
        "}\n"
    )
    root = _fixture_tree(tmp_path, "", {"team/scripts/creators.sh": script})

    sites = _lint.collect_sites(root)

    assert sorted(s.name for s in sites) == sorted(
        [
            "dashboard",
            "api",
            "fixed-name",
            "v1-v1-notes.patch",
            "smoke-a1B2c3",
            "doc",
            "pgai_tmp.a1B2c3",
            "in-a-subtree",
            "continued",
        ]
    ), sites


def test_python_creators_cover_tempfile_joins_and_a_root_passed_as_a_parameter(tmp_path: pathlib.Path) -> None:
    module = (
        "import os, pathlib, tempfile\n"
        "from pgai_agent_kanban.lib.temp_root import resolve_temp_root\n"
        "PREFIX = 'constant-prefix-'\n"
        "def _root():\n"
        "    value = resolve_temp_root()\n"
        "    return value\n"
        "def scratch():\n"
        "    tempfile.mkdtemp(prefix='py-scratch-', dir=resolve_temp_root())\n"
        "    tempfile.NamedTemporaryFile(prefix=PREFIX, suffix='.json', dir=_root())\n"
        "    tempfile.mkdtemp(prefix='elsewhere-', dir='/var/tmp')\n"
        "    sub = pathlib.Path(resolve_temp_root()) / 'py-join' / 'deeper'\n"
        "    tempfile.mkdtemp(prefix='under-a-subdir-', dir=sub)\n"
        "    os.path.join(str(resolve_temp_root()), 'os-join')\n"
        "def _backup(say, tmp_root, version):\n"
        "    return f'{tmp_root}/unwind-rc-{version}-backup-stamp'\n"
        "def run(temp_root=None):\n"
        "    tmp_root = temp_root or _root()\n"
        "    return _backup(print, tmp_root, 'v1.2.3')\n"
    )
    root = _fixture_tree(tmp_path, "", {"team/pgai_agent_kanban/creators.py": module})

    names = sorted(s.name for s in _lint.collect_sites(root))

    assert names == sorted(
        [
            "py-scratch-a1B2c3",
            "constant-prefix-a1B2c3.json",
            "py-join",
            "os-join",
            "unwind-rc-v1-backup-stamp",
        ]
    ), names


def test_a_temp_root_handed_to_a_python_module_option_reaches_its_joins(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(
        tmp_path,
        "",
        {
            "team/scripts/start-jobs.sh": (
                "#!/usr/bin/env bash\n"
                '_base="$(pgai_project_temp_dir "${PROJECT:-}")"\n'
                'pp_run_ops pgai_agent_kanban.jobs --base "$_base" start\n'
            ),
            "team/pgai_agent_kanban/jobs.py": (
                "import pathlib\n"
                "def jobs_root(base):\n"
                "    return pathlib.Path(base) / 'jobsdir'\n"
                "def job_dir(base, name):\n"
                "    return jobs_root(base) / name\n"
                "def main(args):\n"
                "    return jobs_root(args.base)\n"
            ),
        },
    )

    assert [s.name for s in _lint.collect_sites(root)] == ["jobsdir"]


# ---------------------------------------------------------------------------
# A copy of the real tree
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def _pristine_copy(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The real tree's source directories the lint reads, copied once."""
    copy = tmp_path_factory.mktemp("pristine") / "repo"
    ignore = shutil.ignore_patterns("__pycache__", "tests", "fixtures", ".venv", "*.pyc")
    for rel in _COPIED_DIRS:
        shutil.copytree(_REPO_ROOT / rel, copy / rel, ignore=ignore, symlinks=True)
    return copy


def _tree_copy(pristine: pathlib.Path, tmp_path: pathlib.Path) -> pathlib.Path:
    copy = tmp_path / "repo"
    shutil.copytree(pristine, copy, symlinks=True)
    return copy


def _finding_keys(findings: list[dict]) -> set[tuple]:
    return {(f["kind"], f.get("file"), f.get("name")) for f in findings}


def test_on_a_tree_copy_the_temp_dir_resolver_is_accepted_and_an_added_variable_join_is_not(
    _pristine_copy: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = _tree_copy(_pristine_copy, tmp_path)
    result = _lint.compare(_lint.collect_sites(copy), _lint.load_names_module(copy))
    assert "team/scripts/lib/project_paths.sh" in {s.file for s in result.accepted}, result.accepted
    assert "team/scripts/lib/project_paths.sh" not in {s.file for s in result.unresolved}, result.unresolved
    assert result.unused == []
    _, before = _run(copy, tmp_path)
    script = copy / "team/scripts/log-filter.sh"
    original = script.read_text(encoding="utf-8").rstrip("\n")
    script.write_text(original + "\n_copy_join() {\n    printf '%s/%s' \"$(pgai_temp_dir)\" \"$var\"\n}\n", encoding="utf-8")

    code, after = _run(copy, tmp_path)

    assert code == 0
    keys = {(f["kind"], f.get("file"), f.get("line")) for f in after}
    added = keys - {(f["kind"], f.get("file"), f.get("line")) for f in before}
    assert added == {("unresolved", "team/scripts/log-filter.sh", len(original.splitlines()) + 2)}, added


def test_on_a_tree_copy_an_added_mktemp_call_is_reported_naming_it(
    _pristine_copy: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = _tree_copy(_pristine_copy, tmp_path)
    _, before = _run(copy, tmp_path)
    script = copy / "team/scripts/log-filter.sh"
    script.write_text(
        script.read_text(encoding="utf-8") + '\n# pgai_mktemp commentonly\n_NEW_SCRATCH="$(pgai_mktemp newname)"\n',
        encoding="utf-8",
    )

    code, after = _run(copy, tmp_path)

    assert code == 0
    added = _finding_keys(after) - _finding_keys(before)
    assert added == {("unlisted", "team/scripts/log-filter.sh", "newname.*")}, added


# (lines appended to a copied script, the 1-based line among them that makes the name, the pattern reported)
_ADDED_CREATORS = [
    pytest.param(
        (
            "_copy_hold_report() {",
            '    local project="$1" dir="${PGAI_AGENT_KANBAN_TEMP_DIR:-}" file',
            '    [[ -n "$dir" ]] || dir="$(pgai_temp_dir 2>/dev/null)" || dir=""',
            '    file="${dir%/}/newname"',
            "}",
        ),
        4,
        "newname",
        id="trimmed-root-variable-join",
    ),
    pytest.param(
        ("_copy_memo() {", "    printf '%s/newname2' \"$(pgai_temp_dir)\"", "}"),
        2,
        "newname2",
        id="printf-join",
    ),
    pytest.param(
        ("_copy_scratch() {", "    pgai_mktemp_d newname3 >/dev/null", "}"),
        2,
        "newname3.*",
        id="bare-helper-call",
    ),
]


@pytest.mark.parametrize("added, making_line, pattern", _ADDED_CREATORS)
def test_on_a_tree_copy_each_added_creator_shape_is_reported_by_file_and_line(
    _pristine_copy: pathlib.Path, tmp_path: pathlib.Path, added: tuple[str, ...], making_line: int, pattern: str
) -> None:
    copy = _tree_copy(_pristine_copy, tmp_path)
    _, before = _run(copy, tmp_path)
    script = copy / "team/scripts/log-filter.sh"
    original = script.read_text(encoding="utf-8").rstrip("\n")
    script.write_text(original + "\n" + "\n".join(added) + "\n", encoding="utf-8")
    line = len(original.splitlines()) + making_line

    code, after = _run(copy, tmp_path)

    assert code == 0
    keys = {(f["kind"], f.get("file"), f.get("line"), f.get("name")) for f in after}
    added_keys = keys - {(f["kind"], f.get("file"), f.get("line"), f.get("name")) for f in before}
    assert added_keys == {("unlisted", "team/scripts/log-filter.sh", line, pattern)}, added_keys
    finding = next(f for f in after if f.get("name") == pattern)
    assert f"team/scripts/log-filter.sh:{line}" in finding["cause"], finding


def test_on_a_tree_copy_an_entry_with_no_creator_is_reported_naming_it(
    _pristine_copy: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = _tree_copy(_pristine_copy, tmp_path)
    _, before = _run(copy, tmp_path)
    names = copy / _lint.NAMES_MODULE
    names.write_text(
        names.read_text(encoding="utf-8")
        + '\nTEMP_NAMES = TEMP_NAMES + (_entry("nothing-makes-this", "team/scripts/log-filter.sh", PURGE),)\n',
        encoding="utf-8",
    )

    code, after = _run(copy, tmp_path)

    assert code == 0
    added = _finding_keys(after) - _finding_keys(before)
    assert added == {("uncreated", _lint.NAMES_MODULE, "nothing-makes-this")}, added


def test_the_creator_set_of_the_tree_includes_each_creator_kind(_pristine_copy: pathlib.Path) -> None:
    sites = _lint.collect_sites(_pristine_copy)
    hows = {s.how for s in sites}
    by_file = {(s.file, s.name) for s in sites}

    assert {"pgai_mktemp", "pgai_mktemp_d", "pgai_temp_subdir", "join"} <= hows, hows
    assert any(h.startswith("tempfile.") for h in hows), hows
    assert ("team/pgai_agent_kanban/cm/unwind.py", "unwind-rc-v1-backup-v1") in by_file


# ---------------------------------------------------------------------------
# Runner wiring and the command line
# ---------------------------------------------------------------------------


def _call_site_block(runner: str) -> str:
    """The runner's lint_temp_names.py call-site block: its findings path through its ``unset``."""
    text = (_SCRIPTS_DIR / runner).read_text(encoding="utf-8")
    match = re.search(r"^(_R[UI]_TEMP_NAMES_FINDINGS)=.*?^unset \1$", text, flags=re.S | re.M)
    assert match is not None, f"{runner} has no lint_temp_names.py call-site block"
    block = match.group(0)
    assert "scripts/lint_temp_names.py" in block and "gated_runner_merge_findings_file" in block, block
    return block


@pytest.mark.parametrize("runner", ["run-unit-tests.sh", "run-integration-tests.sh"])
def test_runner_block_merges_findings_and_exits_the_same_with_and_without_them(
    runner: str, tmp_path: pathlib.Path
) -> None:
    results = {}
    for case, script in (("clean", 'a="$(pgai_mktemp listed)"\n'), ("findings", 'a="$(pgai_mktemp unknown)"\n')):
        root = _fixture_tree(
            tmp_path / case,
            '    _entry("listed.*", "team/scripts/make.sh", SELF),\n',
            {"team/scripts/make.sh": "#!/usr/bin/env bash\n" + script},
        )
        # The copied lint self-locates its package from the fixture's team/:
        # it needs the findings writer there beside the fixture name list.
        shutil.copy2(_LINT_SCRIPT, root / "team/scripts/lint_temp_names.py")
        for rel in ("__init__.py", "lint/__init__.py", "lint/findings.py"):
            _write(root / "team/pgai_agent_kanban" / rel, (_TEAM_DIR / "pgai_agent_kanban" / rel).read_text("utf-8"))
        out = tmp_path / case / "aggregate.json"
        body = (
            "set -euo pipefail\n"
            f'source "{_GATED_RUNNER_LINT}"\n'
            f"{_call_site_block(runner)}\n"
            f'gated_runner_write_findings_file "{out}" fixture-runner\n'
        )
        result = subprocess.run(
            ["bash", "-c", body],
            capture_output=True,
            text=True,
            cwd=str(root / "team"),
            env=_env(tmp_path / case),
            timeout=120,
        )
        assert "quality-class finding(s) (exit" not in result.stderr, _diagnostic(result)
        merged = [f for f in json.loads(out.read_text(encoding="utf-8"))["findings"] if f["lint"] == "temp_names"]
        results[case] = (result.returncode, merged)

    assert results["clean"][0] == results["findings"][0] == 0
    assert results["clean"][1] == []
    assert sorted((f["kind"], f["name"]) for f in results["findings"][1]) == [
        ("uncreated", "listed.*"),
        ("unlisted", "unknown.*"),
    ]


def test_direct_run_exits_zero_and_writes_the_findings_file(tmp_path: pathlib.Path) -> None:
    root = _fixture_tree(tmp_path, "", {"team/scripts/make.sh": '#!/usr/bin/env bash\na="$(pgai_mktemp stray)"\n'})
    findings_file = tmp_path / "out" / "temp_names.json"

    result = subprocess.run(
        [sys.executable, str(_LINT_SCRIPT), "--repo-root", str(root), "--findings-file", str(findings_file)],
        capture_output=True,
        text=True,
        cwd=str(_REPO_ROOT),
        env=_env(tmp_path),
        timeout=120,
    )

    assert result.returncode == 0, _diagnostic(result)
    assert "team/scripts/make.sh:2" in result.stdout, _diagnostic(result)
    findings = json.loads(findings_file.read_text(encoding="utf-8"))
    assert [(f["lint"], f["severity"], f["kind"]) for f in findings] == [("temp_names", "quality", "unlisted")]


def test_help_says_what_is_checked_and_how_to_clear_a_finding(tmp_path: pathlib.Path) -> None:
    result = subprocess.run(
        [sys.executable, str(_LINT_SCRIPT), "--help"],
        capture_output=True,
        text=True,
        cwd=str(_REPO_ROOT),
        env=_env(tmp_path),
        timeout=60,
    )

    assert result.returncode == 0, _diagnostic(result)
    needles = ("pgai_mktemp", "pgai_temp_subdir", "tempfile", "unresolved", "add the name to TEMP_NAMES")
    for needle in (*needles, "VariableSite(file, statement, reason) to VARIABLE_NAME_SITES", "unused", "surplus"):
        assert needle in result.stdout, _diagnostic(result)


def test_a_root_without_a_name_list_exits_two(tmp_path: pathlib.Path) -> None:
    findings_file = tmp_path / "findings.json"

    code = _lint.main(["--repo-root", str(tmp_path / "empty"), "--findings-file", str(findings_file)])

    assert code == 2
    assert not findings_file.exists()
