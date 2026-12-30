"""Tests of scripts/lint_env_bootstrap.py, run over small trees the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_env_bootstrap

SHEBANG = "#!/usr/bin/env bash\n"
STRICT = SHEBANG + "set -euo pipefail\n"
SOURCE = 'source "$(dirname "${BASH_SOURCE[0]}")/lib/env_bootstrap.sh"'
READ = 'ls "${PGAI_AGENT_KANBAN_ROOT_PATH}/tasks"\n'
PY_READ = 'import os\n\nROOT = os.environ["PGAI_AGENT_KANBAN_ROOT_PATH"]\n'


def _reported(team: Path, files: dict[str, str]) -> list[str]:
    """Write *files* below *team*, run the lint and return the sorted files its findings name, relative to *team*."""
    (team / "scripts").mkdir(parents=True)
    for name, text in files.items():
        path = team / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    findings = team.parent / "out/env_bootstrap.json"
    assert lint_env_bootstrap.main(["--team-dir", str(team), "--findings-file", str(findings)]) == 0
    entries = json.loads(findings.read_text(encoding="utf-8"))
    return sorted(entry["file"].removeprefix("team/") for entry in entries)


@pytest.fixture
def team(tmp_path: Path) -> Path:
    """The path of a team folder the test fills."""
    return tmp_path / "team"


@pytest.mark.rule("LINT-05")
def test_a_script_that_reads_the_root_without_a_prelude_is_reported_in_each_folder(
    team,
):
    names = ["scripts/cm/job.sh", "scripts/dashboard/job.sh", "scripts/job.sh"]
    assert _reported(team, {name: STRICT + READ for name in names}) == names


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            f"{STRICT}# {SOURCE}\n{READ}{SOURCE}\n",
            id="only-a-comment-before-the-first-read",
        ),
        pytest.param(f"{SHEBANG}{SOURCE}\n{READ}", id="runs-on-after-a-refusal"),
    ],
)
def test_a_script_whose_prelude_does_not_guard_the_read_is_reported(team, text):
    assert _reported(team, {"scripts/job.sh": text}) == ["scripts/job.sh"]


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(f"{STRICT}set +e\n{SOURCE}\n{READ}", id="errexit-turned-off-again"),
        pytest.param(f'{SHEBANG}{SOURCE} || echo "no prelude" >&2\n{READ}', id="refusal-only-printed"),
    ],
)
def test_a_script_that_runs_on_after_the_prelude_refuses_is_reported(team, text):
    assert _reported(team, {"scripts/job.sh": text}) == ["scripts/job.sh"]


@pytest.mark.rule("LINT-05")
def test_the_task_status_command_whose_python_reads_the_root_is_reported_without_a_prelude(team):
    text = f'{STRICT}python3 "$(dirname "$0")/../pgai_agent_kanban/task_status.py" "$@"\n'
    assert _reported(team, {"scripts/task-status.sh": text}) == ["scripts/task-status.sh"]


@pytest.mark.rule("LINT-05")
def test_scripts_that_follow_the_contract_are_not_reported(team):
    files = {
        "scripts/exits.sh": f"{SHEBANG}{SOURCE} || exit 1\n{READ}",
        "scripts/strict.sh": f"{STRICT}{SOURCE}\n{READ}",
        "scripts/wake.sh": f'{STRICT}source "$(dirname "$0")/lib/wake_common.sh"\n{READ}',
        "scripts/no_root.sh": f"{STRICT}# PGAI_AGENT_KANBAN_ROOT_PATH is not needed here\ntrue\n",
        "scripts/help_first.sh": f"{STRICT}cat <<'HELP'\nReads PGAI_AGENT_KANBAN_ROOT_PATH.\nHELP\n{SOURCE}\n{READ}",
    }
    assert _reported(team, files) == []


@pytest.mark.rule("LINT-05")
def test_a_prelude_sourced_with_the_dot_command_is_not_reported(team):
    text = f"{STRICT}{SOURCE.replace('source', '.', 1)} || exit 1\n{READ}"
    assert _reported(team, {"scripts/job.sh": text}) == []


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    "folder",
    ["cleanup", "migrate", "migrations"],
)
def test_an_entry_point_in_a_cleanup_or_migration_folder_is_reported(team, folder):
    name = f"scripts/{folder}/job.sh"
    assert _reported(team, {name: STRICT + READ}) == [name]


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            f"{STRICT}{SOURCE} || true\n{READ}",
            id="failure-ignored-under-errexit",
        ),
        pytest.param(
            f"{SHEBANG}main() {{\n    {SOURCE}\n    {READ}}}\nmain\n",
            id="indented-source-runs-on",
        ),
        pytest.param(
            f'{STRICT}echo "source lib/env_bootstrap.sh first"\n{READ}',
            id="prelude-only-named-in-a-message",
        ),
    ],
)
def test_a_prelude_that_cannot_stop_the_script_is_reported(team, text):
    assert _reported(team, {"scripts/job.sh": text}) == ["scripts/job.sh"]


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    ("name", "text"),
    [
        pytest.param(
            "scripts/job.sh",
            f'{STRICT}ls "${{KANBAN_ROOT}}/tasks"\n',
            id="bash",
        ),
        pytest.param(
            "pgai_agent_kanban/job.py",
            'import os\n\nROOT = os.environ["KANBAN_ROOT"]\n',
            id="python",
        ),
    ],
)
def test_a_read_of_the_older_root_variable_is_reported(team, name, text):
    assert _reported(team, {name: text}) == [name]


@pytest.mark.rule("LINT-05")
def test_python_that_reads_the_root_variable_itself_is_reported(team):
    files = {
        "pgai_agent_kanban/deep/job.py": PY_READ,
        "scripts/job.py": 'import os\n\nROOT = os.environ.get("PGAI_AGENT_KANBAN_ROOT_PATH", "")\n',
    }
    assert _reported(team, files) == sorted(files)


@pytest.mark.rule("LINT-05")
def test_the_resolver_its_callers_and_the_tests_are_not_reported(team):
    files = {
        "pgai_agent_kanban/env.py": PY_READ,
        "pgai_agent_kanban/job.py": "from pgai_agent_kanban.env import resolve_kanban_root\n\nresolve_kanban_root()\n",
        "pgai_agent_kanban/api/tests/helper.py": PY_READ,
        "scripts/job.py": f"# {PY_READ.splitlines()[-1]}\nprint(1)\n",
    }
    assert _reported(team, files) == []


@pytest.mark.rule("LINT-05")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            'import os\n\nROOT = os.getenv("PGAI_AGENT_KANBAN_ROOT_PATH")\n',
            id="getenv",
        ),
        pytest.param(
            'from os import environ\n\nROOT = environ["PGAI_AGENT_KANBAN_ROOT_PATH"]\n',
            id="environ-imported-by-name",
        ),
        pytest.param(
            'import os\n\nROOT = os.environ.get(\n    "PGAI_AGENT_KANBAN_ROOT_PATH",\n    "",\n)\n',
            id="over-several-lines",
        ),
    ],
)
def test_a_python_read_in_any_spelling_is_reported(team, text):
    assert _reported(team, {"scripts/job.py": text}) == ["scripts/job.py"]


@pytest.mark.rule("LINT-05")
def test_a_python_read_below_a_scripts_folder_is_reported(team):
    assert _reported(team, {"scripts/lib/job.py": PY_READ}) == ["scripts/lib/job.py"]


@pytest.mark.rule("LINT-05")
def test_getenv_imported_by_name_below_a_scripts_folder_is_reported(team):
    text = 'from os import getenv\n\nROOT = getenv("PGAI_AGENT_KANBAN_ROOT_PATH")\n'
    assert _reported(team, {"scripts/lib/job.py": text}) == ["scripts/lib/job.py"]


@pytest.mark.rule("LINT-05")
def test_a_parameter_named_environ_is_not_the_environment(team):
    text = 'def run(environ: dict) -> str:\n    return environ["PGAI_AGENT_KANBAN_ROOT_PATH"]\n'
    assert _reported(team, {"pgai_agent_kanban/job.py": text}) == []


@pytest.mark.rule("LINT-05")
def test_a_script_that_sources_the_prelude_only_when_no_root_is_given_is_not_reported(team):
    text = (
        f'{STRICT}KANBAN_ROOT="${{PGAI_AGENT_KANBAN_ROOT_PATH:-}}"\n'
        '[[ "${1:-}" == --kanban-root ]] && KANBAN_ROOT="$2"\n'
        'if [[ -z "$KANBAN_ROOT" ]]; then\n'
        f"  {SOURCE} || exit 1\n"
        '  KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH"\n'
        "fi\n"
        'ls "$KANBAN_ROOT/tasks"\n'
    )
    assert _reported(team, {"scripts/cleanup/job.sh": text}) == []


@pytest.mark.rule("LINT-05")
def test_python_that_sets_the_root_for_a_child_is_not_reported(team):
    text = 'import os\n\nos.environ["PGAI_AGENT_KANBAN_ROOT_PATH"] = "/srv/root"\n'
    assert _reported(team, {"scripts/job.py": text}) == []
