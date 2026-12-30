"""Tests of the suite map: the source-to-test path map and the check of the unit tests against the rules."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.testing import suite_map

_AREA_FILES = {
    "team/tests/rules/README.md": "| ID | Rule |\n|---|---|\n| W-01 | A test rule, not a behavior rule. |\n",
    "team/tests/rules/AAA.md": (
        "# AAA: First area\n\n| ID | Rule | Source | Imp | Regression cases |\n|---|---|---|---|---|\n"
        "| AAA-01 | Must. | `scripts/run-it.sh` | M | a \\| b |\n"
        "| AAA-02 | Should. | `scripts/run-it.sh` | S |  |\n"
        "| AAA-03 | Nice. | `scripts/run-it.sh` | N |  |\n"
    ),
    "team/tests/rules/BBB.md": (
        "# BBB: Second area\n\n| ID | Rule | Source | Imp | Regression cases |\n|---|---|---|---|---|\n"
        "| BBB-01 | Must. | `lib/tool.py` | M |  |\n"
        "| BBB-02 | Must. | `lib/tool.py` | M |  |\n"
    ),
}

# A tree in which every test file has a source file and every test names one to three rules.
_CLEAN_TREE = _AREA_FILES | {
    "team/scripts/run-it.sh": "",
    "team/lib/tool.py": "",
    "team/tests/unit/scripts/__init__.py": "",
    "team/tests/unit/scripts/test_run_it_sh.py": (
        'import pytest\n\n@pytest.mark.rule("AAA-01")\ndef test_runs():\n    assert 1 + 1 == 2\n'
    ),
}


def _write_tree(root: pathlib.Path, files: dict[str, str]) -> pathlib.Path:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _test_naming(name: str, *rules: str) -> str:
    marker = f"@pytest.mark.rule({', '.join(repr(rule) for rule in rules)})\n" if rules else ""
    return f"{marker}def {name}():\n    assert 1 + 1 == 2\n\n"


def _run(capsys: pytest.CaptureFixture[str], repo: pathlib.Path, command: str, *arguments: str) -> list[str]:
    """The lines *command* prints for *repo*; it must exit 0."""
    assert suite_map.main([command, "--repo", str(repo), *arguments]) == 0
    return capsys.readouterr().out.splitlines()


def _findings(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("finding ")]


def _area_figures(lines: list[str], area: str) -> dict[str, float]:
    (line,) = [line for line in lines if line.startswith(f"{area} ")]
    return {key: float(value) for key, value in (pair.split("=") for pair in line.split()[1:])}


@pytest.mark.rule("TEST-27")
@pytest.mark.parametrize(
    ("source", "test_file"),
    [
        pytest.param("team/lib/semver.py", "team/tests/unit/lib/test_semver.py", id="python-file"),
        pytest.param("team/lib/semver.sh", "team/tests/unit/lib/test_semver_sh.py", id="bash-file-of-the-same-name"),
        pytest.param("install.sh", "team/tests/unit/_repo/test_install_sh.py", id="outside-team"),
        pytest.param(
            ".pgai/hooks/deep-verify.sh",
            "team/tests/unit/_repo/_pgai/hooks/test_deep_verify_sh.py",
            id="folder-outside-team",
        ),
        pytest.param("team/pm-agent/plan.py", "team/tests/unit/pm_agent/test_plan.py", id="folder-with-a-hyphen"),
        pytest.param(
            "team/tests/fixtures/halt_header.py",
            "team/tests/unit/tests/fixtures_dir/test_halt_header.py",
            id="below-a-fixtures-folder",
        ),
        pytest.param(
            "team/cold/artifacts/x.py",
            "team/tests/unit/cold_dir/artifacts_dir/test_x.py",
            id="below-cold-and-artifacts-folders",
        ),
    ],
)
def test_a_source_file_and_its_test_file_lead_to_each_other(capsys, tmp_path, source, test_file):
    repo = _write_tree(tmp_path, _AREA_FILES | {source: ""})

    assert _run(capsys, repo, "test-for", source) == [f"{source}\t{test_file}\tmissing"]
    assert _run(capsys, repo, "source-for", test_file) == [f"{test_file}\t{source}"]


@pytest.mark.rule("TEST-27")
def test_each_source_path_gets_one_line_that_says_whether_its_test_file_exists(capsys, tmp_path):
    repo = _write_tree(tmp_path, _CLEAN_TREE)

    assert _run(capsys, repo, "test-for", "team/scripts/run-it.sh", "team/lib/tool.py") == [
        "team/scripts/run-it.sh\tteam/tests/unit/scripts/test_run_it_sh.py\tpresent",
        "team/lib/tool.py\tteam/tests/unit/lib/test_tool.py\tmissing",
    ]


@pytest.mark.rule("TEST-27")
def test_a_line_of_the_exceptions_file_wins_over_the_path_rule(capsys, tmp_path):
    exceptions = "# a comment\nteam/lib/tool.py\tteam/tests/unit/test_old.py\nteam/lib/\tteam/tests/unit/test_all.py\n"
    repo = _write_tree(tmp_path, _CLEAN_TREE | {"team/tests/rules/map-exceptions.tsv": exceptions})

    assert _run(capsys, repo, "test-for", "team/lib/tool.py", "team/lib/") == [
        "team/lib/tool.py\tteam/tests/unit/test_old.py\tmissing",
        "team/lib/\tteam/tests/unit/test_all.py\tmissing",
    ]
    assert _run(capsys, repo, "source-for", "team/tests/unit/test_old.py", "team/tests/unit/test_all.py") == [
        "team/tests/unit/test_old.py\tteam/lib/tool.py",
        "team/tests/unit/test_all.py\tteam/lib/",
    ]


@pytest.mark.rule("TEST-27")
def test_a_test_file_of_no_existing_source_has_no_source(capsys, tmp_path):
    repo = _write_tree(tmp_path, _CLEAN_TREE)

    assert _run(capsys, repo, "source-for", "team/tests/unit/lib/test_gone.py") == [
        "team/tests/unit/lib/test_gone.py\t-"
    ]


@pytest.mark.rule("TEST-28")
def test_a_tree_that_follows_the_rules_has_no_finding(capsys, tmp_path):
    lines = _run(capsys, _write_tree(tmp_path, _CLEAN_TREE), "check")

    assert _findings(lines) == []
    assert [line.split()[0] for line in lines] == ["AAA", "BBB"]


@pytest.mark.rule("TEST-28")
@pytest.mark.parametrize(
    ("added_files", "kind", "named"),
    [
        pytest.param(
            {"team/tests/unit/scripts/test_gone_sh.py": "import pytest\n" + _test_naming("test_a", "AAA-01")},
            "no-source-file",
            ["team/tests/unit/scripts/test_gone_sh.py"],
            id="test-file-without-a-source-file",
        ),
        pytest.param(
            {"team/tests/unit/lib/test_tool.py": "import pytest\n" + _test_naming("test_a", "BBB-01")},
            "no-init-file",
            ["team/tests/unit/lib"],
            id="test-folder-without-an-init-file",
        ),
        pytest.param(
            {"team/tests/unit/scripts/test_run_it_sh.py": _test_naming("test_nameless")},
            "no-rule",
            ["team/tests/unit/scripts/test_run_it_sh.py", "test_nameless"],
            id="test-that-names-no-rule",
        ),
        pytest.param(
            {
                "team/tests/unit/scripts/test_run_it_sh.py": "import pytest\n"
                + _test_naming("test_three", "AAA-01", "AAA-02", "AAA-03")
                + _test_naming("test_four", "AAA-01", "AAA-02", "AAA-03", "BBB-01")
            },
            "too-many-rules",
            ["team/tests/unit/scripts/test_run_it_sh.py", "test_four"],
            id="test-that-names-four-rules",
        ),
        pytest.param(
            {"team/tests/unit/scripts/test_run_it_sh.py": "import pytest\n" + _test_naming("test_a", "AAA-99")},
            "unknown-rule",
            ["AAA-99", "team/tests/unit/scripts/test_run_it_sh.py", "test_a"],
            id="rule-id-no-area-file-has",
        ),
        pytest.param(
            {"team/scripts/run_it.sh": ""},
            "shared-test-file",
            ["team/tests/unit/scripts/test_run_it_sh.py", "team/scripts/run-it.sh", "team/scripts/run_it.sh"],
            id="two-source-files-with-one-test-file",
            marks=pytest.mark.rule("TEST-27"),
        ),
    ],
)
def test_the_check_lists_a_break_of_the_layout_and_still_exits_0(capsys, tmp_path, added_files, kind, named):
    repo = _write_tree(tmp_path, _CLEAN_TREE | added_files)

    (finding,) = _findings(_run(capsys, repo, "check"))

    assert finding.startswith(f"finding {kind}: ")
    assert [name for name in named if name not in finding] == []


@pytest.mark.rule("TEST-28")
def test_a_marker_on_the_class_or_the_module_counts_for_each_test_it_covers(capsys, tmp_path):
    marked_class = (
        'import pytest\n\n@pytest.mark.rule("BBB-01")\nclass TestTool:\n'
        "    def test_a(self):\n        assert 1 + 1 == 2\n\n"
        '    @pytest.mark.rule("BBB-02")\n    def test_b(self):\n        assert 1 + 1 == 2\n'
    )
    marked_module = 'import pytest\n\npytestmark = [pytest.mark.rule("AAA-02")]\n\n' + _test_naming("test_c")
    repo = _write_tree(
        tmp_path,
        _CLEAN_TREE
        | {
            "team/tests/unit/lib/__init__.py": "",
            "team/tests/unit/lib/test_tool.py": marked_class,
            "team/tests/unit/scripts/test_run_it_sh.py": marked_module,
        },
    )

    lines = _run(capsys, repo, "check", "--areas", "AAA,BBB")

    assert _findings(lines) == []
    assert _area_figures(lines, "BBB") == {"rules": 2, "without_test": 0, "test_functions": 2, "files": 1}
    assert [line.strip() for line in lines if line.startswith(" ")] == ["AAA-01"]


@pytest.mark.rule("TEST-28")
def test_the_named_areas_list_their_must_and_should_rules_without_a_test(capsys, tmp_path):
    files = {path: text for path, text in _CLEAN_TREE.items() if "/unit/" not in path}

    lines = _run(capsys, _write_tree(tmp_path, files), "check", "--areas", "AAA")

    assert lines[0].startswith("AAA ")
    assert _area_figures(lines, "AAA") == {"rules": 3, "without_test": 2, "test_functions": 0, "files": 0}
    assert [line.strip() for line in lines[1:]] == ["AAA-01", "AAA-02"]


@pytest.mark.rule("TEST-28")
def test_a_test_file_counts_for_the_area_most_of_its_tests_name_and_brings_its_tests_and_seconds(capsys, tmp_path):
    mostly_b = _test_naming("test_a", "AAA-01") + _test_naming("test_b", "BBB-01") + _test_naming("test_c", "BBB-02")
    tied = _test_naming("test_d", "BBB-01") + _test_naming("test_e", "AAA-02")
    record = {
        "suite": "unit",
        "files": [
            {"file": "tests/unit/lib/test_tool.py", "tests": 7, "seconds": 2.5},
            {"file": "tests/unit/scripts/test_run_it_sh.py", "tests": 4, "seconds": 1.25},
            {"file": "tests/unit/lib/test_more.py", "tests": 2, "seconds": 0.5},
            {"file": "tests/unit/test_not_mapped.py", "tests": 50, "seconds": 90.0},
        ],
    }
    repo = _write_tree(
        tmp_path / "repo",
        _CLEAN_TREE
        | {
            "team/lib/more.py": "",
            "team/tests/unit/lib/__init__.py": "",
            "team/tests/unit/lib/test_more.py": "import pytest\n" + _test_naming("test_f", "BBB-01"),
            "team/tests/unit/lib/test_tool.py": "import pytest\n" + mostly_b,
            "team/tests/unit/scripts/test_run_it_sh.py": "import pytest\n" + tied,
        },
    )
    durations = tmp_path / "durations-files-unit.json"
    durations.write_text(json.dumps(record), encoding="utf-8")

    lines = _run(capsys, repo, "check", "--durations", str(durations))

    first, second = _area_figures(lines, "AAA"), _area_figures(lines, "BBB")
    assert (first["files"], first["collected"], first["seconds"]) == (1, 4, 1.25)
    assert (second["files"], second["collected"], second["seconds"]) == (2, 9, 3.0)


@pytest.mark.rule("TEST-28")
@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        pytest.param(["--bogus"], "--bogus", id="unknown-option"),
        pytest.param(["--areas", "AAA,NOPE"], "NOPE", id="unknown-area"),
        pytest.param(["--durations", "no-such-record.json"], "no-such-record.json", id="missing-durations-file"),
    ],
)
def test_a_wrong_argument_exits_2_with_the_error_on_stderr(capsys, tmp_path, arguments, named):
    repo = _write_tree(tmp_path, _CLEAN_TREE)

    try:
        status = suite_map.main(["check", "--repo", str(repo), *arguments])
    except SystemExit as stopped:
        status = stopped.code

    printed = capsys.readouterr()
    assert status == 2
    assert printed.out == ""
    assert named in printed.err
