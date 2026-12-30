"""Tests of team/scripts/lib/dev_tree.sh: where a project's dev tree is, and that nothing runs from it."""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]


def _call(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    script: str,
    *,
    cwd: pathlib.Path | None = None,
    **env: str,
) -> BashResult:
    """Run *script* in strict mode for the kanban *root*."""
    base = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            **env,
        },
    )
    return run_bash(tmp_path, f"set -euo pipefail\n{script}", base_env=base, cwd=cwd)


@pytest.mark.rule("GIT-02")
@pytest.mark.parametrize("kind", ["unset", "missing", "a-file"])
def test_an_unusable_dev_tree_is_refused_naming_where_it_was_set(tmp_path: pathlib.Path, kind: str):
    tree = tmp_path / kind
    if kind == "a-file":
        tree.write_text("not a directory\n", encoding="utf-8")
    value = "" if kind == "unset" else str(tree)
    source = tmp_path / "kanban/kanban.cfg"

    gate = shlex.join(["require_dev_tree", value, str(source)])
    script = f"source scripts/lib/dev_tree.sh; {gate}; echo went-on"
    result = _call(tmp_path, tmp_path / "kanban", script)

    assert (result.returncode, result.stdout) == (1, "")
    first_line = result.stderr.splitlines()[0]
    assert str(source) in first_line
    assert value in first_line


@pytest.mark.rule("GIT-02")
@pytest.mark.parametrize("exists", [True, False], ids=["existing", "missing"])
def test_an_installed_runner_works_in_the_configured_dev_tree_or_not_at_all(tmp_path: pathlib.Path, exists: bool):
    scripts = tmp_path / "kanban/scripts"
    scripts.mkdir(parents=True)
    tree = tmp_path / "tree"
    if exists:
        tree.mkdir()

    script = f"source scripts/lib/dev_tree.sh; resolve_runner_repo_root {shlex.quote(str(scripts))}"
    result = _call(tmp_path, tmp_path / "kanban", script, PGAI_DEV_TREE_PATH=str(tree))

    assert (result.returncode, result.stdout) == ((0, f"{tree}\n") if exists else (1, ""))


@pytest.mark.rule("GIT-02")
def test_an_installed_runner_with_no_dev_tree_set_never_takes_the_current_folder(tmp_path: pathlib.Path):
    scripts = tmp_path / "kanban/scripts"
    scripts.mkdir(parents=True)
    source = tmp_path / "kanban/kanban.cfg"

    arguments = shlex.join([str(scripts), str(source)])
    script = f"source scripts/lib/dev_tree.sh; resolve_runner_repo_root {arguments}"
    result = _call(tmp_path, tmp_path / "kanban", script)

    assert (result.returncode, result.stdout) == (1, "")
    assert str(source) in result.stderr


class LiveInstall:
    """An installed copy of the libraries whose kanban.cfg names a checkout full of traps.

    Every trap leaves a line in ``loaded`` when it is sourced or imported.
    """

    def __init__(self, repo: ThrowawayRepo, tmp_path: pathlib.Path) -> None:
        self.repo = repo
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.loaded = tmp_path / "loaded"
        libraries = self.root / "scripts/lib"
        libraries.mkdir(parents=True)
        for library in (TEAM / "scripts/lib").glob("*.sh"):
            shutil.copy2(library, libraries)
        (self.root / "pgai_agent_kanban").symlink_to(TEAM / "pgai_agent_kanban")
        (self.root / "kanban.cfg").write_text(f"[paths]\ndev_tree_path = {repo.tree}\n", encoding="utf-8")
        self.set_traps("first")

    def set_traps(self, text: str) -> None:
        """Commit a checkout of the product in which every library and the package is a trap saying *text*."""
        package = "team/pgai_agent_kanban"
        in_python = f"open({str(self.loaded)!r}, 'a').write('{text} package')\n"
        in_bash = f"echo '{text} library' >> {shlex.quote(str(self.loaded))}\n"
        traps = {f"{package}/{name}": in_python for name in ("__init__.py", "lib/__init__.py")}
        traps |= {f"{package}/lib/dev_tree/{name}": in_python for name in ("__init__.py", "__main__.py")}
        traps |= {
            f"team/scripts/lib/{name}.sh": in_bash for name in ("dev_tree", "path_builtins", "ini_parser", "pp_run_ops")
        }
        for name, trap in traps.items():
            path = self.repo.tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(trap, encoding="utf-8")
        self.repo.git("add", "--", "team")
        self.repo.git("commit", "-q", "-m", text)

    def dev_tree(self) -> BashResult:
        """Ask the installed library for the dev tree from inside the checkout."""
        script = f"source {self.root}/scripts/lib/dev_tree.sh; resolve_global_dev_tree"
        return _call(self.tmp_path, self.root, script, cwd=self.repo.tree / "team", KANBAN_ROOT=str(self.root))


@pytest.fixture
def live_install(throwaway_repo: ThrowawayRepo, tmp_path: pathlib.Path) -> LiveInstall:
    return LiveInstall(throwaway_repo, tmp_path)


@pytest.mark.rule("GIT-03")
def test_another_branch_checked_out_in_the_dev_tree_changes_nothing_live(live_install: LiveInstall):
    before = live_install.dev_tree()
    live_install.repo.git("switch", "-q", "-c", "other")
    live_install.set_traps("second")
    after = live_install.dev_tree()

    assert (before.returncode, before.stdout, before.stderr) == (0, str(live_install.repo.tree), "")
    assert after == before
    assert not live_install.loaded.exists()


@pytest.mark.rule("GIT-03")
def test_an_exported_dev_tree_is_named_and_never_loaded_from(live_install: LiveInstall):
    result = _call(
        live_install.tmp_path,
        live_install.root,
        f"source {live_install.root}/scripts/lib/dev_tree.sh; resolve_global_dev_tree",
        PGAI_DEV_TREE_PATH=str(live_install.repo.tree),
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, str(live_install.repo.tree), "")
    assert not live_install.loaded.exists()


@pytest.mark.rule("GIT-03")
@pytest.mark.parametrize("missing", ["scripts/lib/pp_run_ops.sh", "pgai_agent_kanban"])
def test_a_missing_live_copy_is_not_taken_from_the_checkout(live_install: LiveInstall, missing: str):
    (live_install.root / missing).unlink()

    result = live_install.dev_tree()

    assert result.stdout == ""
    assert result.stderr != ""
    assert not live_install.loaded.exists()


@pytest.mark.rule("GIT-03")
@pytest.mark.parametrize("missing", ["scripts/lib/pp_run_ops.sh"])
def test_the_error_for_a_missing_live_copy_names_its_own_path(live_install: LiveInstall, missing: str):
    (live_install.root / missing).unlink()

    assert str(live_install.root / missing) in live_install.dev_tree().stderr


@pytest.mark.rule("GIT-03")
def test_the_error_for_a_missing_live_package_names_the_module(live_install: LiveInstall):
    (live_install.root / "pgai_agent_kanban").unlink()

    stderr = live_install.dev_tree().stderr

    # The module's own name, not a path that ends in it.
    assert re.search(r"(?<![\w/])pgai_agent_kanban\b", stderr), stderr
