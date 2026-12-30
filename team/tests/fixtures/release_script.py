"""
release_script.py
=================
Run the real ``scripts/cm/release.sh`` on a lane of ship_policy_sandbox.py.

    lane = build_lane(tmp_path, "pass", "matrix")
    register_lane(lane)                             # release.sh finds the project and its dev tree
    before = lane_files(lane)
    result = run_release(tmp_path, lane, "--decide-only")
    assert lane_files(lane) == before               # it wrote nothing

A stage of the release on its own, with no TESTER report, is release_lane.py.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import PROJECT, ShipPolicyLane
from tests.unit.shell_harness import BashResult, run_bash


def register_lane(lane: ShipPolicyLane) -> None:
    """Register the lane's project, with its repository as the dev tree, so an entry script finds both."""
    (lane.root / "projects.cfg").write_text(f"[project:{PROJECT}]\nenabled = true\n", encoding="utf-8")
    cfg = lane.project_root / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(
        text.replace("[project]\n", f"[project]\ndev_tree_path = {lane.repo}\n"),
        encoding="utf-8",
    )


def run_release(tmp_path: pathlib.Path, lane: ShipPolicyLane, *flags: str) -> BashResult:
    """Run the real release.sh for a registered lane."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(
        tmp_path,
        f"bash scripts/cm/release.sh --project {PROJECT} {' '.join(flags)}",
        base_env=env,
    )


def lane_files(lane: ShipPolicyLane) -> dict[str, bytes]:
    """Every file of the lane's kanban root and repository (branches, tags and HEAD included), with its content."""
    return {
        str(path.relative_to(base.parent)): path.read_bytes()
        for base in (lane.root, lane.repo)
        for path in base.rglob("*")
        if path.is_file()
    }
