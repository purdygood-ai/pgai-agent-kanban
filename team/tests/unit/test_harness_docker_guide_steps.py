"""
test_harness_docker_guide_steps.py
==================================
Behavioral unit tests for team/scripts/harness/lib/docker-guide-steps.sh,
the helpers strangers-path-check.sh uses to adapt and judge the
docs/docker.md steps it runs.

The harness itself is container tier and operator-only, so these tests
drive the sourced helpers directly: no container engine, no tmux, no
operator authorization.

Pinned here:
  - The build command is the shipped guide's own Step 3 command with the
    selected flavor swapped in and the probed engine passed, and the tag
    the harness launches is one docker/build.sh produces for that flavor
    (checked against build.sh --dry-run, which touches no engine).
  - The heartbeat check passes a log with 0 vars loaded and N > 0 jobs
    loaded, and fails only on the faults Step 8 names: an ERROR pseudocron
    line, 0 jobs loaded, or a missing banner line. Each fault cites a
    docs/docker.md line inside Step 8 that names it.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import textwrap

import pytest

from tests.unit.shell_harness import BashResult, run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_LIB = _TEAM_DIR / "scripts" / "harness" / "lib" / "docker-guide-steps.sh"
_EXTRACTOR = _TEAM_DIR / "scripts" / "harness" / "lib" / "doc_step_extract.py"
_DOCKER_GUIDE = _REPO_ROOT / "docs" / "docker.md"
_BUILD_SH = _REPO_ROOT / "docker" / "build.sh"
_IMAGE_MANIFEST = _TEAM_DIR / "config" / "container-images.txt"


def _manifest_flavors() -> list[str]:
    lines = _IMAGE_MANIFEST.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


_FLAVORS = _manifest_flavors()


def _detail(result: BashResult) -> str:
    return f"--- exit {result.returncode} ---\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _call(tmp_path: pathlib.Path, call: str) -> BashResult:
    """Source the lib under strict mode, run *call*, and echo its status."""
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source "{_LIB}"
        set +e
        {call}
        echo "RC=$?"
    """)
    return run_bash(tmp_path, script)


def _step_commands(heading: str) -> list[tuple[int, str]]:
    """(line, command) pairs of the shipped guide's step under *heading*."""
    result = subprocess.run(
        [sys.executable, str(_EXTRACTOR), str(_DOCKER_GUIDE), heading, "--tsv"],
        capture_output=True,
        text=True,
        check=False,
        cwd=_TEAM_DIR,
    )
    assert result.returncode == 0, result.stderr
    pairs = []
    for row in result.stdout.splitlines():
        fields = row.split("\t")
        if fields[0] == "CMD":
            pairs.append((int(fields[1]), fields[2]))
    return pairs


def _heading_line(heading: str) -> int:
    lines = _DOCKER_GUIDE.read_text(encoding="utf-8").splitlines()
    hits = [i + 1 for i, line in enumerate(lines) if line.startswith("### ") and heading in line]
    assert len(hits) == 1, f"docs/docker.md heading {heading!r} found at {hits}"
    return hits[0]


# ---------------------------------------------------------------------------
# Build command and launched tag
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["docker", "podman"])
@pytest.mark.parametrize("flavor", _FLAVORS)
def test_documented_build_command_is_run_for_the_selected_flavor_and_engine(
    tmp_path: pathlib.Path, flavor: str, engine: str
) -> None:
    """The shipped Step 3 command, with the flavor swapped and the engine passed."""
    commands = _step_commands("Step 3 — Build an image")
    assert commands, "docs/docker.md Step 3 has no command"
    _, doc_command = commands[0]
    assert "docker/build.sh debian" in doc_command, doc_command
    result = _call(tmp_path, f'docker_guide_flavor_build_command "{doc_command}" {flavor} {engine}')
    assert "RC=0" in result.stdout, _detail(result)
    expected = doc_command.replace("docker/build.sh debian", f"docker/build.sh {flavor}", 1) + f" --engine {engine}"
    assert result.stdout.splitlines()[0] == expected, _detail(result)


def test_build_command_keeps_options_after_the_flavor(tmp_path: pathlib.Path) -> None:
    """Options the guide passes after the flavor survive the swap."""
    result = _call(tmp_path, 'docker_guide_flavor_build_command "docker/build.sh debian --no-cache" rocky9 podman')
    assert result.stdout.splitlines()[0] == "docker/build.sh rocky9 --no-cache --engine podman", _detail(result)


@pytest.mark.parametrize(
    "doc_command",
    ["docker version", "docker build -t pgai-kanban:debian .", "docker/build.sh --help"],
)
def test_command_without_a_build_script_flavor_is_not_rewritten(tmp_path: pathlib.Path, doc_command: str) -> None:
    """A command that does not run docker/build.sh FLAVOR returns 1 and echoes nothing."""
    result = _call(tmp_path, f'docker_guide_flavor_build_command "{doc_command}" rocky9 docker')
    assert result.stdout.splitlines() == ["RC=1"], _detail(result)


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_launched_tag_is_one_the_documented_build_produces(tmp_path: pathlib.Path, flavor: str) -> None:
    """docker/build.sh --dry-run tags the flavor's image with the tag the harness launches."""
    tag_result = _call(tmp_path, f"docker_guide_flavor_image_tag {flavor}")
    tag = tag_result.stdout.splitlines()[0]
    assert tag == f"pgai-kanban:{flavor}", _detail(tag_result)

    dry_run = run_bash(
        tmp_path,
        f'env -u PGAI_CONTAINER_TIER "{_BUILD_SH}" {flavor} --engine docker --dry-run',
        cwd=tmp_path,
    )
    assert dry_run.returncode == 0, _detail(dry_run)
    assert f"-t {tag} " in dry_run.stdout, _detail(dry_run)


# ---------------------------------------------------------------------------
# Heartbeat fault test
# ---------------------------------------------------------------------------

_JOBS = "pseudocron starting: {n} jobs loaded from /root/pseudocron.cfg"
_VARS = "pseudocron starting: {n} vars loaded from /root/pseudocron.env"


def _write_log(tmp_path: pathlib.Path, lines: list[str]) -> pathlib.Path:
    log = tmp_path / "pseudocron.log"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log


@pytest.mark.parametrize(
    "lines",
    [
        [_JOBS.format(n=3), _VARS.format(n=0)],
        [_JOBS.format(n=10), _VARS.format(n=0)],
        [_JOBS.format(n=1), _VARS.format(n=2), "2026-11-26T10:00:00 fired (minute=00): echo tick"],
    ],
    ids=["zero-vars", "ten-jobs-zero-vars", "vars-and-a-fired-line"],
)
def test_healthy_startup_log_passes_the_heartbeat_check(tmp_path: pathlib.Path, lines: list[str]) -> None:
    """Both banners, N > 0 jobs and any vars count (0 included) is healthy."""
    log = _write_log(tmp_path, lines)
    result = _call(tmp_path, f'docker_guide_heartbeat_fault "{log}"')
    assert result.stdout.splitlines() == ["RC=1"], _detail(result)


@pytest.mark.parametrize(
    ("lines", "doc_text", "reason_part"),
    [
        (["ERROR pseudocron: config file not found: /root/pseudocron.cfg"], "ERROR pseudocron", "config file not found"),
        ([_JOBS.format(n=2), _VARS.format(n=0), "ERROR pseudocron: boom"], "ERROR pseudocron", "ERROR pseudocron: boom"),
        ([_JOBS.format(n=0), _VARS.format(n=0)], "0 jobs loaded", "0 jobs loaded"),
        ([_JOBS.format(n=3)], "vars loaded", "both documented startup banner lines"),
        (None, "vars loaded", "never written"),
    ],
    ids=["error-line-only", "error-after-banners", "zero-jobs", "missing-vars-banner", "no-log"],
)
def test_documented_fault_fails_the_heartbeat_check_citing_step_8(
    tmp_path: pathlib.Path, lines: list[str] | None, doc_text: str, reason_part: str
) -> None:
    """Each fault Step 8 names is reported, with a guide line inside Step 8 that names it."""
    log = _write_log(tmp_path, lines) if lines is not None else tmp_path / "absent.log"
    result = _call(tmp_path, f'docker_guide_heartbeat_fault "{log}"')
    out = result.stdout.splitlines()
    assert out[-1] == "RC=0", _detail(result)
    fault_text, reason = out[0].split("\t", 1)
    assert fault_text == doc_text
    assert reason_part in reason

    step8 = _heading_line("Step 8 — Confirm the heartbeat")
    step9 = _heading_line("Step 9 — Bring the board up")
    line_result = _call(tmp_path, f'docker_guide_doc_line "{_DOCKER_GUIDE}" {step8} "{fault_text}"')
    cited = int(line_result.stdout.splitlines()[0])
    assert step8 < cited < step9, f"cited docs/docker.md:{cited} is outside Step 8 ({step8}-{step9})"
    guide_lines = _DOCKER_GUIDE.read_text(encoding="utf-8").splitlines()
    assert fault_text in guide_lines[cited - 1]


def test_doc_line_falls_back_to_the_start_line_when_the_text_is_absent(tmp_path: pathlib.Path) -> None:
    """A citation always names a real line, even when the guide's wording moved."""
    result = _call(tmp_path, f'docker_guide_doc_line "{_DOCKER_GUIDE}" 7 "no such wording anywhere"')
    assert result.stdout.splitlines()[0] == "7", _detail(result)
