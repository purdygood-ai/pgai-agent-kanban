"""
project_scripts.py
==================
Run one of the scripts that create, register, export, import or remove a
project, and read the configuration files they write.

    result = run_project_script(tmp_path, two_project_root, "create-project.sh", "--project", "demo")
    assert result.returncode == 0, result.stderr
    assert settings(two_project_root / "projects" / "demo")["branch_prefix"] == "ai_"
    assert "project:demo" in read_ini(two_project_root / "projects.cfg").sections()
"""

from __future__ import annotations

import configparser
import pathlib
import shlex

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def run_project_script(tmp_path: pathlib.Path, root: pathlib.Path, script: str, *arguments: str) -> BashResult:
    """Run scripts/*script* for the kanban root *root*, with ``tmp_path/temp`` as the temp root."""
    extra = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
    }
    env = build_scrubbed_env(home_dir=tmp_path, extra_env=extra)
    return run_bash(tmp_path, f"bash scripts/{script} {shlex.join(arguments)}", base_env=env)


def read_ini(path: pathlib.Path) -> configparser.ConfigParser:
    """Read *path*; a section or a key written twice is an error."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(path.read_text(encoding="utf-8"))
    return parser


def settings(project_dir: pathlib.Path) -> dict[str, str]:
    """Every active key of the project's project.cfg, whatever its section."""
    cfg = read_ini(project_dir / "project.cfg")
    return {key: value for section in cfg.sections() for key, value in cfg[section].items()}
