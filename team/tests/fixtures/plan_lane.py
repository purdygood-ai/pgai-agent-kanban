"""
plan_lane.py
============
One project of a kanban root, and the PM materializer run on it in this
process: what a plan becomes on disk, read back as tickets.

    from tests.fixtures.plan_lane import Lane, lane as lane, release_plan, work

    def test_a_ticket_is_written(lane: Lane):
        tickets = lane.materialize(release_plan(work(1, "add-login")))
        assert tickets["add-login"].section("Goal") == "Do add-login."

``lane`` is a pytest fixture: import it by name into the test file that uses
it. ``release_plan`` and ``work`` write a plan as PM does. ``pm_materialize``
is the script itself, loaded by its path, for a test that calls one of its
functions.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import shutil
import sys
import types
from dataclasses import dataclass

import pytest

from pgai_agent_kanban.lib.md_sections import read_section, section_value
from tests.fixtures.two_project import add_registered_project

TEAM = pathlib.Path(__file__).resolve().parents[2]
REPO_URL = "git@example.com:demo.git"
VERSION = "v1.2.0"
#: The ID shape of a ticket, for its slug.
TICKET_ID = re.compile(r"[A-Z]+-\d{8}-\d{3,6}-(?P<slug>[a-z0-9]+(?:-[a-z0-9]+)*)")


def _load_materializer() -> types.ModuleType:
    """Import the script by its path: its folder name is not a package name."""
    spec = importlib.util.spec_from_file_location("pm_materialize", TEAM / "pm-agent" / "pm_materialize.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pm_materialize = _load_materializer()


@dataclass(frozen=True)
class Ticket:
    """One task folder as an agent finds it."""

    folder: pathlib.Path
    readme: str

    @property
    def id(self) -> str:
        return self.folder.name

    @property
    def slug(self) -> str:
        """The ID's slug; ``gate`` for the approval gate."""
        shape = TICKET_ID.fullmatch(self.id)
        return shape["slug"] if shape else "gate"

    @property
    def state(self) -> str:
        return section_value((self.folder / "status.md").read_text(encoding="utf-8"), "State")

    @property
    def prerequisites(self) -> set[str]:
        return {line[2:].strip() for line in self.section("Prerequisites").splitlines() if line.startswith("- ")}

    def section(self, heading: str) -> str:
        return (read_section(self.readme, heading) or "").strip()


class Lane:
    """One project of a kanban root, and the materializer run on it."""

    def __init__(self, root: pathlib.Path, project: pathlib.Path, monkeypatch, capsys) -> None:
        self.root, self.project, self.tasks = root, project, project / "tasks"
        self._monkeypatch, self._capsys = monkeypatch, capsys
        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        monkeypatch.setenv("KANBAN_ROOT", str(root))
        monkeypatch.setenv("HOME", str(root / "home"))
        self.configure(f"git_repo_url = {REPO_URL}")

    def configure(self, *lines: str) -> None:
        """Write the project's project.cfg: its name, the branch prefix ``ai_`` and *lines*."""
        text = "\n".join(
            [
                "[project]",
                f"project_name = {self.project.name}",
                "branch_prefix = ai_",
                *lines,
            ]
        )
        (self.project / "project.cfg").write_text(text + "\n", encoding="utf-8")

    def run(
        self,
        plan: dict,
        *,
        task: str = "PM-20260115-900-plan",
        requirement: pathlib.Path | None = None,
        folder: pathlib.Path | None = None,
        dry_run: bool = False,
        team_root: pathlib.Path | bool | None = None,
    ):
        """Materialize *plan*, left by PM task *task* under *folder* (default ``<root>/pm-tasks``).

        Returns ``(exit code, stderr)``; *dry_run* passes ``--dry-run``. ``--team-root`` names
        *team_root*, default the project folder; ``team_root=False`` passes no ``--team-root``.
        """
        artifacts = (folder or self.root / "pm-tasks") / task / "artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts.parent / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
        plan_file = artifacts / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        argv = ["pm_materialize.py", str(plan_file)]
        if team_root is not False:
            argv += ["--team-root", str(team_root or self.project)]
        if requirement:
            argv += ["--requirements-path", str(requirement)]
        if dry_run:
            argv.append("--dry-run")
        self._monkeypatch.setattr(sys, "argv", argv)
        self._capsys.readouterr()
        code = 0
        try:
            pm_materialize.main()
        except SystemExit as stop:
            code = stop.code
        return code, self._capsys.readouterr().err

    def tickets(self) -> dict[str, Ticket]:
        """Every ticket by its slug; the approval gate is ``gate``."""
        found = [
            Ticket(folder, (folder / "README.md").read_text(encoding="utf-8"))
            for folder in sorted(self.tasks.iterdir())
            if folder.name != "queues"
        ]
        by_slug = {ticket.slug: ticket for ticket in found}
        assert len(by_slug) == len(found), f"two tickets of one slug: {[ticket.id for ticket in found]}"
        return by_slug

    def materialize(self, plan: dict, **how) -> dict[str, Ticket]:
        """Run *plan*, which must be accepted, and return the tickets."""
        code, stderr = self.run(plan, **how)
        assert code == 0, stderr
        return self.tickets()

    def queued(self, *, closed: bool = False) -> dict[str, list[str]]:
        """The IDs with an open queue line, by agent (*closed*: the ``[x]`` lines too)."""
        queues = {}
        for path in sorted((self.tasks / "queues").glob("*_backlog.md")):
            lines = re.findall(r"^- \[(.)\] (\S+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
            ids = [task_id for marker, task_id in lines if closed or marker != "x"]
            if ids:
                queues[path.name.removesuffix("_backlog.md")] = ids
        return queues

    def snapshot(self) -> dict[str, bytes | None]:
        """Every file of the project with its content, and every task folder."""
        files = {str(path): path.read_bytes() for path in self.project.rglob("*") if path.is_file()}
        return files | {str(path): None for path in self.tasks.iterdir()}

    def bug(self, key: str) -> pathlib.Path:
        path = self.project / "bugs" / f"{key}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"# {key}\n\n## Status\nopen\n\n## Severity\nlow\n", encoding="utf-8")
        return path

    def requirement(self, **sections: str) -> pathlib.Path:
        """A requirement holding *sections* (``Target_Version`` names ``## Target Version``)."""
        path = self.project / "requirements" / f"{VERSION}-notes.md"
        path.parent.mkdir(exist_ok=True)
        body = [f"## {heading.replace('_', ' ')}\n{value}\n" for heading, value in sections.items()]
        path.write_text("# Release notes\n\n" + "\n".join(body), encoding="utf-8")
        return path

    def workflow(self, name: str, git_mode: str, finalize: str, status: str = "ready") -> None:
        """Install a workflow plugin of the operator's own: its manifest at *status* and its ``workflow.sh``."""
        folder = self.root / "workflows" / name
        folder.mkdir()
        (folder / "workflow.cfg").write_text(
            f"[workflow]\nname = {name}\nstatus = {status}\n\n[capabilities]\nversion_semantics = semver\n"
            f"git_mode = {git_mode}\nfinalize = {finalize}\nagents = pm,coder,writer,tester,cm\n",
            encoding="utf-8",
        )
        (folder / "workflow.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")


@pytest.fixture
def lane(two_project_root: pathlib.Path, monkeypatch, capsys) -> Lane:
    """Project ``demo`` with every shipped workflow installed."""
    monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(two_project_root.parent / "dev-tree"))
    shutil.copytree(TEAM / "workflows", two_project_root / "workflows", dirs_exist_ok=True)
    return Lane(
        two_project_root,
        add_registered_project(two_project_root, "demo"),
        monkeypatch,
        capsys,
    )


def work(sequence: int, slug: str, **fields) -> dict:
    """One ticket as PM writes it."""
    return {
        "sequence": sequence,
        "slug": slug,
        "title": f"Do {slug}",
        "role": "CODER",
        "git_repo": REPO_URL,
        "goal": f"Do {slug}.",
        "required_output": "The change.",
        "acceptance_criteria": ["It works."],
        "depends_on": [],
    } | fields


def release_plan(*tasks: dict, **fields) -> dict:
    """A release plan of *tasks* (two work tickets when none is given)."""
    tasks = tasks or (work(1, "add-login"), work(2, "write-guide", role="WRITER"))
    return {
        "workflow_type": "release",
        "target_version": VERSION,
        "tasks": list(tasks),
    } | fields
