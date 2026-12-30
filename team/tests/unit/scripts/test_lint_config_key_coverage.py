"""Tests of scripts/lint_config_key_coverage.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_config_key_coverage

LOADER = "team/scripts/lib/config_loader.sh"
PROJECT_PATHS = "team/scripts/lib/project_paths.sh"
KANBAN_EXAMPLE = "kanban.cfg_example"
PROJECT_EXAMPLE = "team/config/project.cfg_example"
SHELL_READER = "team/scripts/reader.sh"
PYTHON_READER = "team/pgai_agent_kanban/reader.py"

# The runaway detector's keys with the defaults docs/overwatch.md states.
RUNAWAY = {
    "runaway_releases_per_hour": "5",
    "runaway_rc_cycles_per_day": "2",
    "runaway_reason_repeats": "3",
    "runaway_inbox_entries_per_day": "20",
}


def registry(section: str, defaults: dict[str, str]) -> str:
    """A key registry comment for *defaults*, in columns, so the longest key has one blank after it."""
    width = max(map(len, defaults))
    rows = "".join(f"#   {key:<{width}} OPTIONAL  {default}\n" for key, default in defaults.items())
    return f"# Key Registry\n# ------------\n# [{section}]\n{rows}#            (read by the detector;\n#            0 turns it off)\n"


def loader(section: str, defaults: dict[str, str]) -> str:
    known = "".join(f"    {section}:{key}\n" for key in defaults)
    return f"{registry(section, defaults)}\n_CONFIG_LOADER_KNOWN_KEYS=(\n{known})\n"


def template(section: str, defaults: dict[str, str]) -> str:
    """An example file's *section*, each key with a comment stating its default and a line showing it."""
    return f"[{section}]\n" + "".join(f"\n# Default: {value}\n{key} = {value}\n" for key, value in defaults.items())


def run_lint(tree: Path, files: dict[str, str]) -> list[tuple[str, str, str]]:
    """Write *files* below *tree*, run the lint, and return the kind, section and key of each finding."""
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    findings = tree / "out/config_key_coverage.json"
    assert lint_config_key_coverage.main(["--root", str(tree), "--findings-file", str(findings)]) == 0
    return [(found["kind"], found["section"], found["key"]) for found in json.loads(findings.read_text("utf-8"))]


@pytest.mark.rule("CFG-06")
@pytest.mark.parametrize(
    ("reader", "code"),
    [
        pytest.param(
            SHELL_READER, 'pp_resolve_tiered_cfg_value "$root" "$project" chain limit 3\n', id="shell-tier-resolver"
        ),
        pytest.param(
            SHELL_READER,
            'read_limit() {\n    local key="$2"\n    read_ini "$1/kanban.cfg" chain "$key" 3\n}\n'
            'read_limit "$root" limit\n',
            id="shell-function",
        ),
        pytest.param(
            PYTHON_READER,
            "def limit(root, project):\n"
            '    return project_cfg.resolve_tiered_cfg_value(root, project, "chain", "limit")\n',
            id="python-tier-resolver",
        ),
        pytest.param(
            PYTHON_READER,
            "def _tiered(root, key):\n    return resolve_tiered_cfg_value(root, None, SECTION, key)\n\n\n"
            'SECTION = "chain"\n\n\ndef limit(root):\n    return _tiered(root, "limit")\n',
            id="python-function",
        ),
    ],
)
def test_a_key_read_through_a_resolver_counts_as_read_and_must_be_shown(tmp_path, reader, code):
    files = {LOADER: loader("chain", {"limit": "3"}), reader: code}

    shown = run_lint(tmp_path, {**files, KANBAN_EXAMPLE: template("chain", {"limit": "3"})})
    hidden = run_lint(tmp_path, {**files, KANBAN_EXAMPLE: "[chain]\n"})

    assert shown == []
    assert hidden == [("read_not_scaffolded", "chain", "limit")]


@pytest.mark.rule("CFG-06")
@pytest.mark.parametrize(
    ("example", "kinds"),
    [
        pytest.param("[hooks]\n# Default: 2\nretries = 2\n", [], id="shown-with-its-default"),
        pytest.param("[hooks]\n", ["project_cfg_read_not_scaffolded"], id="not-shown"),
        pytest.param("[hooks]\n# Default: 9\nretries = 2\n", ["default_mismatch"], id="another-default-stated"),
        pytest.param("[hooks]\n# Default: 2\n# retries = 9\n", ["commented_value_not_default"], id="another-shown"),
        pytest.param("[hooks]\nretries = 2\n", ["missing_default"], id="no-default-stated"),
    ],
)
def test_a_project_cfg_key_must_be_shown_with_its_registered_default_too(tmp_path, example, kinds):
    reader = 'retries="$(_pp_read_cfg_key "$cfg" hooks retries 2)"\n'
    files = {
        KANBAN_EXAMPLE: "",
        PROJECT_PATHS: f"{registry('hooks', {'retries': '2'})}\n{reader}",
        PROJECT_EXAMPLE: example,
    }

    assert run_lint(tmp_path, files) == [(kind, "hooks", "retries") for kind in kinds]


def runaway_tree(stated: dict[str, str]) -> dict[str, str]:
    """A tree whose detector reads each runaway key from a table row, and whose examples state *stated*."""
    rows = "".join(f'    Counter("{key}", cfg_key="{key}"),\n' for key in RUNAWAY)
    detector = (
        "@dataclass\nclass Counter:\n    name: str\n    cfg_key: str\n\n\n"
        f'SECTION = "overwatch"\nCOUNTERS = (\n{rows})\n\n\n'
        "def _tiered(root, project, key):\n"
        "    return project_cfg.resolve_tiered_cfg_value(root, project, SECTION, key)\n\n\n"
        "def thresholds(root, project):\n"
        "    for counter in COUNTERS:\n        yield _tiered(root, project, counter.cfg_key)\n"
    )
    return {
        LOADER: loader("overwatch", RUNAWAY),
        PYTHON_READER: detector,
        KANBAN_EXAMPLE: template("overwatch", stated),
        PROJECT_EXAMPLE: template("overwatch", stated),
    }


@pytest.mark.rule("CFG-06", "OVW-11")
def test_the_runaway_keys_read_from_a_table_are_not_called_unread(tmp_path):
    assert run_lint(tmp_path, runaway_tree(RUNAWAY)) == []


@pytest.mark.rule("CFG-06", "OVW-11")
def test_each_runaway_default_is_read_from_the_registry_and_compared_with_both_examples(tmp_path):
    stated = {key: f"{default}0" for key, default in RUNAWAY.items()}

    assert run_lint(tmp_path, runaway_tree(stated)) == [("default_mismatch", "overwatch", key) for key in RUNAWAY] * 2
