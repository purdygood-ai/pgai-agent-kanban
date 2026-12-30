"""Tests of team/scripts/lib/workflow.sh: loading a workflow type's plugin, and failing closed on one that cannot load."""

from __future__ import annotations

import pathlib
import shutil

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SHIPPED_WORKFLOWS = pathlib.Path(__file__).resolve().parents[4] / "workflows"

# Prints the load's return code, its error, and whether errexit is still on,
# each on its own line, from the lines after the call.
REPORT = 'echo "rc=$_rc"; echo "error=$WF_LOAD_ERROR"; [[ $- == *e* ]] && echo "errexit=on" || echo "errexit=off"'


@pytest.fixture
def workflows(tmp_path: pathlib.Path) -> pathlib.Path:
    """A workflows root holding the shipped ``release`` plugin and ``nightly``, its copy marked ``scaffold``."""
    root = tmp_path / "workflows"
    shutil.copytree(SHIPPED_WORKFLOWS / "release", root / "release")
    shutil.copytree(SHIPPED_WORKFLOWS / "release", root / "nightly")
    manifest = root / "nightly" / "workflow.cfg"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("status = ready", "status = scaffold"), encoding="utf-8"
    )
    return root


def run(tmp_path: pathlib.Path, script: str, path_dirs: tuple = ()) -> BashResult:
    """Run *script* with the library loaded, in a shell started with ``set -euo pipefail``."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "root")},
    )
    return run_bash(tmp_path, f"set -euo pipefail\nsource scripts/lib/workflow.sh\n{script}", base_env=env)


def report(result: BashResult) -> dict[str, str]:
    """The ``key=value`` lines *result* printed, as a mapping."""
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


@pytest.mark.rule("PM-12")
@pytest.mark.parametrize(
    ("end_of_options", "type_name", "error_part"),
    [
        pytest.param("", "relese", "no plugin directory", id="misspelled-type"),
        pytest.param("", "release (the default)", "no plugin directory", id="words-after-the-name"),
        pytest.param("", "nightly", "scaffold", id="scaffold-manifest"),
        pytest.param("--", "--workflows-dir", "no plugin directory", id="dash-leading-type-after-end-of-options"),
    ],
)
def test_a_type_that_cannot_load_returns_1_and_the_callers_next_line_runs_with_errexit_still_off(
    tmp_path, workflows, end_of_options, type_name, error_part
):
    result = run(
        tmp_path,
        f"""
        set +e
        wf_load_plugin --workflows-dir "{workflows}" {end_of_options} "{type_name}"
        _rc=$?
        {REPORT}
        """,
    )

    assert result.returncode == 0, result.stderr
    found = report(result)
    assert (found["rc"], found["errexit"]) == ("1", "off")
    assert f"'{type_name}'" in found["error"] and error_part in found["error"]


@pytest.mark.rule("PM-12")
def test_a_workflows_folder_that_does_not_exist_is_refused_and_the_callers_next_line_runs(tmp_path):
    result = run(
        tmp_path,
        f"""
        set +e
        wf_load_plugin --workflows-dir "{tmp_path / 'absent'}" release
        _rc=$?
        {REPORT}
        """,
    )

    assert result.returncode == 0, result.stderr
    found = report(result)
    assert (found["rc"], found["errexit"]) == ("1", "off")
    assert "cannot resolve workflows root" in found["error"]


@pytest.mark.rule("PM-12")
@pytest.mark.parametrize(
    ("arguments", "error_part", "stderr"),
    [
        pytest.param('-x', "unknown option: -x", "wf_load_plugin: unknown option: -x\n", id="unknown-option"),
        pytest.param("release --workflows-dir", "--workflows-dir needs a value", "", id="workflows-dir-with-no-value"),
    ],
)
def test_an_option_error_returns_1_with_its_error_set_and_the_callers_next_line_runs_under_nounset(
    tmp_path, workflows, recording_shims, arguments, error_part, stderr
):
    # Only the shims are on PATH during the load: any command it started would
    # fail with "command not found" on stderr.
    result = run(
        tmp_path,
        f"""
        set +e
        PATH="{recording_shims.bin_dir}"
        wf_load_plugin --workflows-dir "{workflows}" {arguments}
        _rc=$?
        {REPORT}
        echo "plugin=$WF_PLUGIN_DIR"
        """,
    )

    assert (result.returncode, result.stderr) == (0, stderr)
    found = report(result)
    assert (found["rc"], found["errexit"], found["plugin"]) == ("1", "off", "")
    assert error_part in found["error"]
    assert recording_shims.calls == []


@pytest.mark.rule("PM-12")
@pytest.mark.parametrize(
    "end_of_options",
    [
        pytest.param("", id="type-alone"),
        pytest.param("--", id="type-after-end-of-options"),
    ],
)
def test_a_ready_type_loads_its_capabilities_under_errexit_and_leaves_errexit_on(tmp_path, workflows, end_of_options):
    result = run(
        tmp_path,
        f"""
        wf_load_plugin --workflows-dir "{workflows}" {end_of_options} release
        _rc=$?
        {REPORT}
        echo "type=$WF_TYPE"
        echo "git_mode=$(wf_git_mode)"
        echo "agents=$WF_MANIFEST_AGENTS"
        echo "plugin=$WF_PLUGIN_DIR"
        """,
    )

    assert result.returncode == 0, result.stderr
    found = report(result)
    assert (found["rc"], found["error"], found["errexit"]) == ("0", "", "on")
    assert (found["git_mode"], found["agents"]) == ("rw", "pm,coder,writer,tester,cm")
    assert found["plugin"] == str(workflows / "release")
    assert found["type"] == "release"


@pytest.mark.rule("PM-12")
@pytest.mark.parametrize(
    ("type_name", "manifest_reads"),
    [
        pytest.param("release", 1, id="ready-type"),
        pytest.param("relese", 0, id="missing-plugin"),
    ],
)
def test_a_load_starts_no_process_but_the_one_manifest_read(
    tmp_path, workflows, recording_shims, type_name, manifest_reads
):
    awk = recording_shims.add("awk", passthrough=True)

    # Only the shims are on PATH during the load: any other command it started
    # would fail with "command not found" on stderr.
    result = run(
        tmp_path,
        f"""
        set +e
        PATH="{recording_shims.bin_dir}"
        wf_load_plugin --workflows-dir "{workflows}" "{type_name}"
        _rc=$?
        {REPORT}
        """,
    )

    assert (result.returncode, result.stderr) == (0, "")
    assert report(result)["rc"] == ("0" if manifest_reads else "1")
    assert [call[-1] for call in awk.calls] == [str(workflows / type_name / "workflow.cfg")] * manifest_reads
    assert len(recording_shims.calls) == manifest_reads
