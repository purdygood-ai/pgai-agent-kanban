"""One run of install.sh or upgrade.sh: a small source tree, an existing install, and the surroundings of the run."""

from __future__ import annotations

import dataclasses
import pathlib
import shutil
from collections.abc import Callable, Iterator

import pytest

from tests.conftest import pgai_mkdtemp
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root
from tests.unit.shell_harness import BashResult, run_bash

_REPO = pathlib.Path(__file__).resolve().parents[3]

# The real files an installer runs or deposits here; the rest of the product adds only copying time.
_REAL_FILES = (
    "install.sh",
    "kanban.cfg_example",
    "claude-env_example",
    "shell-env_example",
    "secrets_example",
    "projects.cfg_example",
    "team/scripts/upgrade.sh",
    "team/scripts/install-crontab.sh",
    "team/scripts/install-pseudocron.sh",
    "team/scripts/install-skills.sh",
    "team/scripts/pseudocron.env.example",
    "team/scripts/migrations/run-migrations.sh",
)
_REAL_FOLDERS = (
    "team/config",
    "team/templates",
    "team/workflows/release",
    "team/workflows/document",
    "team/scripts/lib",
    "team/pgai_agent_kanban",
)
_LEFT_OUT = shutil.ignore_patterns("__pycache__", "tests", "codegraph", "testing", "overwatch-checks")
_SMALL_FILES = {
    "HOW_TO.md": "# How to\n",
    "docs/OPERATIONS.md": "# Operations\n",
    "team/config/docs-manifest.txt": "OPERATIONS.md\n",
    "team/roles/CODER.md": "# CODER\n",
    "subagents/MANIFEST.txt": "coder\n",
    "subagents/coder.md": "# coder\n",
    "skills/claude/shipped-skill/SKILL.md": "---\nname: shipped-skill\ndescription: shipped\n---\n",
}

CRONTAB = "15 2 * * * /usr/bin/operator-backup\n"
_CRONTAB_BODY = """\
case "${1:-}" in
  -l) cat "$HOME/crontab.txt" ;;
  -) cat > "$HOME/crontab.txt" ;;
  *) cp "$1" "$HOME/crontab.txt" ;;
esac"""

# Root-relative path -> text of the files an operator owns in an existing install.
OPERATOR_FILES = {
    "claude-env": "export OPERATOR_TUNING=1\n",
    "shell-env": "# the operator's shell-env\nexport OPERATOR_SHELL=1\n",
    "secrets": "# the operator's credentials file\n",
    "pseudocron.cfg": "# Tier: small\n*/7 * * * * bash /srv/operator/job.sh\n",
    "projects/project-a/README.md": "# The operator's project page\n",
    "projects/project-a/bugs/BUG-0001-first.md": "# BUG-0001\n",
    "logs/agents/coder-1.log": "a finished batch\n",
    "locks/coder.lock": "pid=1\n",
    "skills/claude/operator-skill/SKILL.md": "---\nname: operator-skill\ndescription: mine\n---\n",
    "workflows/operator-flow/workflow.cfg": "# an operator's own workflow plugin\n",
}

# Installed template -> the file of the source tree it is a copy of.
ROOT_TEMPLATES = {
    "kanban.cfg_example": "kanban.cfg_example",
    "claude-env_example": "claude-env_example",
    "shell-env_example": "shell-env_example",
    "secrets_example": "secrets_example",
    "projects.cfg_example": "projects.cfg_example",
    "project.cfg_example": "team/config/project.cfg_example",
}

# A project's seeded template -> (the shipped one under templates/project/, the glob of the kept copy).
SEEDED_TEMPLATES = {
    "bugs/templates/BUG-TEMPLATE.md": ("release/BUG-TEMPLATE.md", "bugs/templates/BUG-TEMPLATE.md.*.bak"),
    "priority/templates/PRIORITY-TEMPLATE.md": (
        "release/PRIORITY-TEMPLATE.md",
        "priority/templates/PRIORITY-TEMPLATE.md.*.bak",
    ),
    "requirements/templates/REQUIREMENTS-TEMPLATE.md": (
        "release/REQUIREMENTS-TEMPLATE.md",
        "requirements/templates/REQUIREMENTS-TEMPLATE.md.*.bak",
    ),
    ".readme-template.md": ("README-TEMPLATE.md", ".readme-template.*.md"),
}


@dataclasses.dataclass(frozen=True)
class InstallerBox:
    """The surroundings of one installer run: a kanban root path, a HOME, a temp root and a fake crontab."""

    base: pathlib.Path
    root: pathlib.Path
    home: pathlib.Path
    shims: RecordingShims
    crontab: Shim

    def run(self, command: str, *, cwd: pathlib.Path | None = None) -> BashResult:
        """Run *command* against the root with no controlling terminal, so no prompt can wait for an answer."""
        temp = str(self.base / "temp")
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": temp,
                "PGAI_TEST_TEMP_PARENT": temp,
                "TMPDIR": temp,
                "PGAI_CRONTAB_CMD": str(self.crontab.path),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",  # the preflight's `pytest --version` loads no plugins
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        return run_bash(self.base, f"setsid -w {command}", base_env=env, cwd=cwd or self.base, timeout=90)


def make_installer_box(base: pathlib.Path) -> InstallerBox:
    """Build the surroundings under *base*; the root itself is not made."""
    for name in ("home", "temp"):
        (base / name).mkdir(parents=True)
    (base / "home/crontab.txt").write_text(CRONTAB, encoding="utf-8")
    shims = RecordingShims(base / "shim-bin")
    return InstallerBox(base, base / "kanban", base / "home", shims, shims.add("crontab", body=_CRONTAB_BODY))


def write_files(root: pathlib.Path, files: dict[str, str]) -> None:
    """Write each root-relative path of *files* with its text."""
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def build_source_tree(tree: pathlib.Path, version: str) -> pathlib.Path:
    """A small product checkout at *tree*, not a git one: the real installers, their libraries and templates."""
    for path in _REAL_FILES:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_REPO / path, tree / path)
    for path in _REAL_FOLDERS:
        shutil.copytree(_REPO / path, tree / path, ignore=_LEFT_OUT)
    write_files(tree, _SMALL_FILES | {"VERSION": f"{version}\n"})
    return tree


def file_bytes(root: pathlib.Path) -> dict[str, bytes]:
    """The bytes of every file under *root*, by relative path."""
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def changed_operator_files(before: dict[str, bytes], after: dict[str, bytes]) -> list[str]:
    """The operator-owned files of *before* that *after* lacks or holds with other bytes."""
    owned = [*OPERATOR_FILES, "kanban.cfg", "projects.cfg", *(p for p in before if p.endswith("/project.cfg"))]
    return [path for path in owned if after.get(path) != before[path]]


def stale_seeded_templates(root: pathlib.Path, shipped: pathlib.Path) -> list[str]:
    """What is wrong with project-a's seeded templates after a refresh from the *shipped* templates/project/ folder."""
    project = root / "projects/project-a"
    wrong = []
    for path, (source, kept_glob) in SEEDED_TEMPLATES.items():
        if (project / path).read_bytes() != (shipped / source).read_bytes():
            wrong.append(f"{path} is not the shipped template")
        if [kept.read_text(encoding="utf-8") for kept in project.glob(kept_glob)] != [f"edited {path}\n"]:
            wrong.append(f"{path} has no copy of the text it held")
    return wrong


def build_existing_install(box: InstallerBox, version: str = "v1.0.0") -> pathlib.Path:
    """An install at the box's root: two projects, the operator's files, stale templates and seeded copies."""
    root = build_two_project_root(box.base, box.root.name)
    write_files(root, OPERATOR_FILES | {"VERSION": f"{version}\n"})
    write_files(root, {template: "an older release's template\n" for template in ROOT_TEMPLATES})
    write_files(root / "projects/project-a", {path: f"edited {path}\n" for path in SEEDED_TEMPLATES})
    return root


@pytest.fixture(scope="module")
def scheduler_box_factory() -> Iterator[Callable[[], InstallerBox]]:
    """Makes boxes outside pytest's own temp folders: the installer sets up no schedule for a root in one."""
    made: list[pathlib.Path] = []

    def make() -> InstallerBox:
        made.append(pathlib.Path(pgai_mkdtemp("-installer")))
        return make_installer_box(made[-1])

    yield make
    for base in made:
        shutil.rmtree(base, ignore_errors=True)
