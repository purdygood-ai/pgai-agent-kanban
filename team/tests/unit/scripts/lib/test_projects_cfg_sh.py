"""Tests of team/scripts/lib/projects_cfg.sh and projects.sh: what the project registry says of a disabled project.

The library is loaded the way its header asks, through projects.sh, which sources it. The Python twin of
projects_cfg_enabled answers the same questions in tests/unit/pgai_agent_kanban/lib/test_ini.py.
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import ini
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

LOAD = "set -euo pipefail; source scripts/lib/project_paths.sh; source scripts/lib/projects.sh\n"
# What a loop that does work asks of each project before it touches it.
WORK_LOOP = """for name in subject neighbor; do
    if projects_cfg_enabled "$name"; then echo "$name works"; else echo "$name skipped"; fi
done
"""


def run_registry(tmp_path: pathlib.Path, script: str, registry: str | None) -> BashResult:
    """Run *script* with the registry library loaded over a root whose projects.cfg holds *registry*."""
    if registry is not None:
        (tmp_path / "projects.cfg").write_text(registry, encoding="utf-8")
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)})
    return run_bash(tmp_path, LOAD + script, base_env=env)


def two_projects(subject_lines: str) -> str:
    """A registry of ``subject``, its section holding *subject_lines*, and a plain ``neighbor``."""
    return f"[project:subject]\npriority = 1\n{subject_lines}\n[project:neighbor]\npriority = 2\n"


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "setting",
    [
        pytest.param("enabled = false", id="false"),
        pytest.param("    enabled = false", id="indented"),
        pytest.param("# set enabled = true to resume\nenabled = false", id="comment-line-above"),
        pytest.param("parked by the operator\nenabled = false", id="note-line-above"),
        pytest.param("enabled = false  # parked", id="inline-comment"),
    ],
)
def test_a_disabled_project_is_skipped_without_a_warning_and_its_neighbor_works(tmp_path, setting):
    result = run_registry(tmp_path, WORK_LOOP, two_projects(setting))

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject skipped", "neighbor works"]
    assert result.stderr == ""


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "registry",
    [
        pytest.param("old-project:3\n" + two_projects("enabled = false"), id="colon-line-above"),
        pytest.param("priority = 1\n" + two_projects("enabled = false"), id="setting-above"),
        pytest.param(
            "[project:subject]\npriority = 1\nenabled = false\nold-project:3\n[project:neighbor]\npriority = 2\n",
            id="colon-line-between",
        ),
    ],
)
def test_a_disabled_project_is_skipped_when_a_stray_line_stands_above_the_first_section(tmp_path, registry):
    # docs/projects-cfg.md: a file with one "[" section header is INI, and stray colon lines are ignored.
    result = run_registry(tmp_path, "projects_cfg_list\n" + WORK_LOOP, registry)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject", "neighbor", "subject skipped", "neighbor works"]


@pytest.mark.rule("CFG-08")
def test_a_registry_of_colon_lines_alone_lists_each_project_with_the_deprecation_warning(tmp_path):
    # The colon parser is what prints the warning; projects_cfg_list lists the names without it.
    script = 'projects_cfg_format "$PGAI_AGENT_KANBAN_ROOT_PATH/projects.cfg"\nprojects_cfg_list\n_projects_cfg_load\n'
    result = run_registry(tmp_path, script, "subject:1\nneighbor:2\n")

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["colon-legacy", "subject", "neighbor"]
    assert "deprecat" in result.stderr.lower()


@pytest.mark.rule("CFG-08")
def test_a_registry_of_comments_alone_lists_no_project(tmp_path):
    result = run_registry(tmp_path, "projects_cfg_list || echo none\n", "# nothing yet\n; still nothing\n\n")

    assert result.stdout.splitlines() == ["none"]


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "setting",
    [
        pytest.param("enabled = true", id="true"),
        pytest.param("enabled = true  # running", id="true-inline-comment"),
        pytest.param("enabled =", id="empty"),
        pytest.param("", id="absent"),
    ],
)
def test_a_project_whose_setting_is_true_or_empty_works(tmp_path, setting):
    result = run_registry(tmp_path, WORK_LOOP, two_projects(setting))

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject works", "neighbor works"]
    assert result.stderr == ""


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize("value", ["on", "yes", "True", "False"])
def test_another_spelling_is_refused_once_the_project_is_skipped_and_the_remedy_clears_it(tmp_path, value):
    result = run_registry(tmp_path, WORK_LOOP + WORK_LOOP, two_projects(f"enabled = {value}  # note"))

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject skipped", "neighbor works"] * 2
    cfg = tmp_path / "projects.cfg"
    lines = result.stderr.splitlines()
    assert len(lines) == 3
    assert lines[0].split() == ["error:", "projects_cfg.enabled.not_a_boolean"]
    assert "subject" in lines[1] and f"'{value}'" in lines[1] and str(cfg) in lines[1]
    remedy = lines[2].removeprefix("remedy:").strip()
    assert run_bash(tmp_path, remedy).returncode == 0
    cleared = run_registry(tmp_path, WORK_LOOP, None)
    assert (cleared.stdout.splitlines(), cleared.stderr) == (["subject skipped", "neighbor works"], "")


# What a loop that does work prints for each project it skips.
SKIP_LOOP = """for name in subject neighbor; do
    projects_cfg_enabled "$name" || projects_cfg_disabled_skip_line "$name"
done
"""


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "setting",
    [
        pytest.param("enabled = false", id="false"),
        pytest.param("    enabled = false", id="indented"),
        pytest.param("enabled = false  # parked", id="inline-comment"),
    ],
)
def test_the_skip_line_of_a_project_set_to_false_says_enabled_false(tmp_path, setting):
    result = run_registry(tmp_path, SKIP_LOOP, two_projects(setting))

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["project subject: disabled in projects.cfg (enabled=false) — skipped"]
    assert result.stderr == ""


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize("value", ["True", "yes", "on", "False"])
def test_the_skip_line_of_a_refused_spelling_names_the_value_and_the_refusal_is_not_repeated(tmp_path, value):
    result = run_registry(tmp_path, SKIP_LOOP + SKIP_LOOP, two_projects(f"    enabled = {value}  # unsure"))

    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert len(lines) == 2 and lines[0] == lines[1]
    assert lines[0].startswith("project subject: disabled in projects.cfg (")
    assert lines[0].endswith("— skipped")
    assert f"enabled={value}," in lines[0] and "enabled=false" not in lines[0]
    assert result.stderr.count("projects_cfg.enabled.not_a_boolean") == 1


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "setting",
    ["enabled = true", "enabled = false", "", "enabled =", "enabled = on", "enabled = yes", "enabled = True",
     "enabled = False", "enabled = false  # parked"],
)
def test_the_bash_reader_and_its_python_twin_give_the_same_answer_and_the_same_refusal(tmp_path, capsys, setting):
    result = run_registry(tmp_path, WORK_LOOP, two_projects(setting))
    python_answer = [
        f"{name} works" if ini.project_enabled(tmp_path, name) else f"{name} skipped" for name in ("subject", "neighbor")
    ]

    assert result.stdout.splitlines() == python_answer
    assert result.stderr == capsys.readouterr().err


@pytest.mark.rule("CFG-08")
def test_a_disabled_project_is_still_listed_with_its_color(tmp_path):
    registry = two_projects("enabled = false\ndashboard_color = #1D9E75")

    result = run_registry(tmp_path, "projects_cfg_list; projects_cfg_color subject\n", registry)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject", "neighbor", "#1D9E75"]


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "registry",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param("# no project yet\npriority = 1\nenabled = true\n", id="no-section"),
    ],
)
def test_a_registry_with_no_project_section_lists_none(tmp_path, registry):
    # The second listing, of a registry with a section, shows the first one could have listed a project.
    script = """projects_cfg_list || true
echo "then:"
printf '[project:demo]\\n' > "$PGAI_AGENT_KANBAN_ROOT_PATH/projects.cfg"
projects_cfg_list
"""

    result = run_registry(tmp_path, script, registry)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["then:", "demo"]


@pytest.mark.rule("CFG-08")
def test_a_byte_not_utf8_in_the_comment_behind_the_setting_leaves_the_project_disabled_without_a_warning(tmp_path):
    (tmp_path / "projects.cfg").write_bytes(two_projects("enabled = false  # caf\xe9").encode("latin-1"))

    result = run_registry(tmp_path, WORK_LOOP, None)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["subject skipped", "neighbor works"]
    assert result.stderr == ""
