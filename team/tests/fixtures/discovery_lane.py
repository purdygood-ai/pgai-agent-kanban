"""
discovery_lane.py
=================
One idle project whose discovery steps a test runs by name.

:class:`Lane` is a project ``demo`` in a kanban root of its own, last released
v0.1.1, with nothing queued. A test files bugs, priorities and requirements in
it, runs one bash call of the discovery library against it, and reads the
files the call left. The other names here write or read what discovery writes
or reads: a bundle, a section of an item, a refusal in the log.

Usage:

    from tests.fixtures.discovery_lane import bundled, lane  # noqa: F401 -- the fixture

    def test_an_open_bug_is_bundled(lane):  # noqa: F811
        bug = lane.bug(1)
        assert lane.run("discovery_step_bugs demo").returncode == 0
        assert bundled(lane.bundles()[0]) == [str(bug)]
"""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

_LIB = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib"

# Exit status of Lane.run when the call found nothing to do.
_NO_WORK = 9

# What the PM launcher leaves behind: a task folder, its queue line, and the folder on stdout.
_PM_AGENT = """\
tasks={tasks}
mkdir -p "$tasks/PM-001-decompose"
printf '# Status\\n\\n## State\\nBACKLOG\\n' > "$tasks/PM-001-decompose/status.md"
echo "- [ ] PM-001-decompose" >> "$tasks/queues/pm_backlog.md"
echo "  Folder  : $tasks/PM-001-decompose"
"""


def section(path: pathlib.Path, heading: str) -> str:
    """The text under ``## <heading>`` in *path*, stripped."""
    match = re.search(
        rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)",
        path.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    return match.group(1).strip() if match else ""


class Lane:
    """One idle project, last released v0.1.1, whose discovery steps a test runs by name."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.project = add_registered_project(root, "demo")
        for folder in ("bugs", "priority", "requirements"):
            (self.project / folder).mkdir()
        (self.project / "release-state.md").write_text(
            "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv0.1.1\n",
            encoding="utf-8",
        )
        self.configure()

    def configure(
        self,
        *,
        workflow: str = "release",
        project: str = "",
        versioning: str = "",
        release: str = "",
    ) -> None:
        """Write project.cfg; each text is the extra lines of its section."""
        (self.project / "project.cfg").write_text(
            f"[project]\nproject_name = demo\nworkflow_type = {workflow}\n{project}\n\n"
            f"[versioning]\nmax_patch = none\nmax_minor = none\nmax_major = none\n{versioning}\n\n"
            f"[release]\n{release}\n",
            encoding="utf-8",
        )

    def bug(
        self,
        number: int,
        *,
        severity: str | None = "high",
        date: str | None = "2026-01-10",
        status: str = "open",
    ) -> pathlib.Path:
        """File a bug; a severity or date of None leaves that line out."""
        header = "".join(
            f"**{name}:** {value}\n" for name, value in (("Date", date), ("Severity", severity)) if value is not None
        )
        path = self.project / "bugs" / f"BUG-{number:04d}-defect-{'abcdefgh'[number]}.md"
        path.write_text(
            f"# Bug\n\n{header}\n## Status\n{status}\n\n## Symptom\nPart {number} fails in its own way.\n",
            encoding="utf-8",
        )
        return path

    def priority(self, number: int) -> pathlib.Path:
        path = self.project / "priority" / f"PRIORITY-{number:04d}-wish.md"
        path.write_text("# Priority\n\n## Status\nopen\n", encoding="utf-8")
        return path

    def requirement(self, name: str, *, status: str = "open", target: str = "", pm_task: str = "none") -> pathlib.Path:
        path = self.project / "requirements" / name
        path.write_text(
            f"# Requirements\n\n## Status\n{status}\n\n## PM Task\n{pm_task}\n\n"
            f"## Target Version\n{target}\n\n## Summary\nText.\n",
            encoding="utf-8",
        )
        return path

    def pm_task(self, name: str, *, state: str, marker: str, folder: bool = True) -> None:
        """A PM task with its queue line, and its folder unless *folder* is False."""
        if folder:
            (self.project / "tasks" / name).mkdir()
            status = self.project / "tasks" / name / "status.md"
            status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
        with (self.project / "tasks/queues/pm_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {name}\n")

    def bundles(self, kind: str = "bugfix") -> list[pathlib.Path]:
        return sorted((self.project / "requirements").glob(f"*-{kind}-bundle-*.md"))

    def run(self, call: str, *, extra_env: dict[str, str] | None = None, cwd: pathlib.Path | None = None) -> BashResult:
        """Source the pipeline as its callers do and run *call*: exit 0 when it reports work, else 9."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "TEAM_ROOT": str(self.root),
                "DISCOVERY_WRITE_LOCK_HOOK": "true",
                "GIT_CONFIG_GLOBAL": "/dev/null",
            }
            | (extra_env or {}),
        )
        script = (
            f"set -euo pipefail\nsource {_LIB}/project_paths.sh\nsource {_LIB}/discovery.sh\n"
            f"if {call}; then exit 0; else exit {_NO_WORK}; fi"
        )
        return run_bash(self.tmp_path, script, base_env=env, cwd=cwd or self.tmp_path)

    def stub_pm(self, shims: RecordingShims) -> None:
        """Put a stand-in for the PM launcher in the kanban root; its calls are in ``shims.calls``."""
        shims.add(
            "pm-agent.sh",
            at=self.root / "scripts/pm-agent.sh",
            body=_PM_AGENT.format(tasks=self.project / "tasks"),
        )


@pytest.fixture
def lane(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> Lane:
    return Lane(tmp_path, two_project_root)


def write_bundle(lane: Lane, name: str, item: pathlib.Path, *, status: str) -> None:
    """Write the requirements file *name* in *status*, a bundle that lists *item*."""
    (lane.project / "requirements" / name).write_text(
        f"# Bundle\n\n## Status\n{status}\n\n## Bundled Items\n- {item.name} (`{item}`)\n", encoding="utf-8"
    )


def bundled(bundle: pathlib.Path) -> list[str]:
    """The item paths a bundle lists."""
    return re.findall(r"^- .*\(`([^`]+)`\)", section(bundle, "Bundled Items"), re.M)


def refusals(lines: list[str], version: str, ceiling: str) -> list[str]:
    """The log lines that name *version* and *ceiling* (``max_patch=21``); the error contract is not the log."""
    return [line for line in lines if re.match(r"\[[^]]+\] discovery: ", line) and version in line and ceiling in line]
