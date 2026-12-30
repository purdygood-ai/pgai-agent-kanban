"""
open_rc.py
==========
A project with a release candidate open, for a script that ends one: branch
``ai_rc/v1.1.0`` here and on the remote, the RC fields of release-state.md and
the per-RC record.

    from tests.fixtures.open_rc import open_rc as open_rc

    def test_a_cancel_removes_the_branch(open_rc):
        assert open_rc.cancel("--project demo", "--key v1.1.0", "--yes").returncode == 0
        assert open_rc.branches() == ("", "")

``open_rc`` is a pytest fixture: import it by name into the test file that
uses it. Its git repository is ``open_rc.repo`` (throwaway_repo.py).
"""

from __future__ import annotations

import dataclasses
import json
import pathlib

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.1.0"
RC_BRANCH = f"ai_rc/{VERSION}"
RC_FIELDS = {
    "Active RC": VERSION,
    "RC Opened At": "2026-01-15T12:00:00Z",
    "RC Opened By Task": "CM-20260115-001-open-rc",
}


@dataclasses.dataclass(frozen=True)
class OpenRc:
    """A registered project "demo" that pushes, with VERSION open: branch here and on the remote, fields, record."""

    base: pathlib.Path
    root: pathlib.Path
    repo: ThrowawayRepo

    @property
    def project(self) -> pathlib.Path:
        return self.root / "projects" / "demo"

    @property
    def record(self) -> pathlib.Path:
        return self.project / "release-state" / f"{VERSION}.json"

    def write_fields(self, fields: dict[str, str]) -> None:
        body = "".join(f"## {name}\n{value}\n\n" for name, value in fields.items())
        (self.project / "release-state.md").write_text(
            f"# Release State\n\n{body}## Last Released\nv1.0.0\n", encoding="utf-8"
        )

    def fields(self) -> dict[str, str]:
        return {name: read_state_field(str(self.project / "release-state.md"), name) for name in RC_FIELDS}

    def branches(self) -> tuple[str, str]:
        """The RC branch as listed locally and on the remote; "" where there is none."""
        refs = ("for-each-ref", "--format=%(refname:short)", f"refs/heads/{RC_BRANCH}")
        return self.repo.git(*refs), self.repo.remote_git(*refs)

    def archived(self) -> list[dict]:
        history = self.project / "release-state" / "history"
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(history.glob(f"{VERSION}-*.json"))]

    def snapshot(self) -> tuple:
        """Everything a cancel clears, as it is now."""
        state = (self.project / "release-state.md").read_text(encoding="utf-8")
        record = self.record.read_text(encoding="utf-8")
        return (
            self.branches(),
            state,
            record,
            self.archived(),
            self.repo.git("rev-parse", "HEAD"),
        )

    def cancel(self, *flags: str, stdin: str = "") -> BashResult:
        env = build_scrubbed_env(
            home_dir=self.base,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.base / "temp"),
            },
        )
        return run_bash(
            self.base,
            f"bash scripts/cm/cancel-rc.sh {' '.join(flags)}",
            base_env=env,
            stdin=stdin,
        )


@pytest.fixture
def open_rc(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
) -> OpenRc:
    cfg = add_registered_project(two_project_root, "demo") / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace(
            "dev_tree_path = /dev/null",
            f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_",
        ),
        encoding="utf-8",
    )
    throwaway_repo.git("checkout", "-q", "-b", RC_BRANCH)
    throwaway_repo.commit("feature.txt", "feature\n", "a feature")
    throwaway_repo.git("push", "-q", "origin", RC_BRANCH)
    throwaway_repo.git("checkout", "-q", "ai_main")
    rc = OpenRc(tmp_path, two_project_root, throwaway_repo)
    rc.write_fields(RC_FIELDS)
    rc.record.parent.mkdir(exist_ok=True)
    record = {
        "rc": VERSION,
        "opened_at": RC_FIELDS["RC Opened At"],
        "closed_at": None,
        "outcome": "in_progress",
    }
    rc.record.write_text(json.dumps(record), encoding="utf-8")
    return rc
