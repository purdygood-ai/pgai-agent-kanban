"""
test_migrate_ship_posture_seed.py
=================================
Integration tests for the upgrade migration that keeps every project's ship
posture when [release] ship_posture becomes the one posture key, and for
the module it calls, pgai_agent_kanban.lib.ship_posture_seed.

The previous rule read two keys: ship_posture (absent meaning always) and,
on a lane not set to push_to_remote = false, ship_posture_confirm_remote =
true before always took effect. The migration computes that posture from
the cfg files and writes the fewest explicit ship_posture lines that make
the one-key resolvers return it.

Each case builds its own kanban root under tmp_path and runs the real
script under bash strict mode with an environment built from an explicit
set: HOME, the kanban root, KANBAN_ROOT and the temp dir all point into the
sandbox, and PGAI_TASKS_DIR, PGAI_PROJECT_ROOT and PGAI_PROJECT_NAME are
absent. The posture afterwards is read through both real resolvers, bash
pp_ship_posture and Python resolve_ship_posture, neither writing an inbox
entry.

Test names describe behavior; the script's own file name carries versions
by the migrations naming convention (team/scripts/migrations/README.md).
"""

from __future__ import annotations

import hashlib
import io
import os
import pathlib
import subprocess
from dataclasses import dataclass

import pytest

from pgai_agent_kanban.lib import ini, ship_posture_seed
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.overwatch.resolution_matrix import resolve_ship_posture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_MIGRATIONS_DIR = _TEAM_DIR / "scripts" / "migrations"
_MIGRATION_SCRIPT = _MIGRATIONS_DIR / "migrate_v3.5.6_to_v3.5.7.sh"
_RUNNER_SCRIPT = _MIGRATIONS_DIR / "run-migrations.sh"
_PROJECT_PATHS = _TEAM_DIR / "scripts" / "lib" / "project_paths.sh"

_KANBAN_HEAD = "[paths]\n\n[release]\ndeferred_bugs = false\n"


def _project_cfg(push: str | None, *release_lines: str) -> str:
    """A project.cfg body: [project] with push_to_remote (None leaves it out), then [release] lines."""
    text = "[project]\nworkflow_type = release\n"
    if push is not None:
        text += f"push_to_remote = {push}\n"
    if release_lines:
        text += "\n[release]\n" + "".join(f"{line}\n" for line in release_lines)
    return text


def _build_root(
    parent: pathlib.Path,
    projects: dict[str, str],
    kanban_cfg: str | None = _KANBAN_HEAD,
) -> pathlib.Path:
    """A kanban root with *kanban_cfg* (None: no file) and *projects* registered in order."""
    root = parent / "kanban_root"
    (root / "tmp").mkdir(parents=True)
    if kanban_cfg is not None:
        (root / "kanban.cfg").write_text(kanban_cfg, encoding="utf-8")
    registry = [f"[project:{name}]\npriority={i}\n" for i, name in enumerate(projects, start=1)]
    (root / "projects.cfg").write_text("\n".join(registry), encoding="utf-8")
    for name, text in projects.items():
        proj = root / "projects" / name
        proj.mkdir(parents=True)
        (proj / "project.cfg").write_text(text, encoding="utf-8")
    return root


def _env(root: pathlib.Path, home: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=home,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        },
    )


def _home(tmp_path: pathlib.Path) -> pathlib.Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return home


def _run(root: pathlib.Path, tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(_MIGRATION_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=_env(root, _home(tmp_path)),
        cwd=str(tmp_path),
        timeout=60,
    )


def _run_range(root: pathlib.Path, tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    """run-migrations.sh over (v3.5.6, v3.5.7], the range that selects this migration alone."""
    return subprocess.run(
        ["bash", str(_RUNNER_SCRIPT), "--from", "v3.5.6", "--to", "v3.5.7", *args],
        capture_output=True,
        text=True,
        env=_env(root, _home(tmp_path)),
        cwd=str(tmp_path),
        timeout=60,
    )


def _bash_posture(root: pathlib.Path, tmp_path: pathlib.Path, project: str) -> str:
    result = subprocess.run(
        ["bash", "-c", f'source "{_PROJECT_PATHS}" && pp_ship_posture --no-inbox "{project}"'],
        capture_output=True,
        text=True,
        env=_env(root, _home(tmp_path)),
        cwd=str(tmp_path),
        timeout=60,
    )
    assert result.returncode == 0, _explain(result)
    return result.stdout.strip()


def _python_posture(root: pathlib.Path, project: str) -> str:
    return resolve_ship_posture(project, str(root), stream=io.StringIO(), inbox=False)


def _hashes(root: pathlib.Path) -> dict[str, str]:
    """sha256 of every cfg file under *root*, keyed by its path relative to it."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*.cfg"))
    }


def _written_state(root: pathlib.Path) -> dict[str, str]:
    """:func:`_hashes` plus the run record, so "writes nothing" covers every file a run can write."""
    state = _hashes(root)
    record = root / ship_posture_seed.RECORD_NAME
    if record.exists():
        state[record.name] = hashlib.sha256(record.read_bytes()).hexdigest()
    return state


def _operator_sets(cfg: pathlib.Path, value: str | None) -> None:
    """Edit ``[release] ship_posture`` in *cfg* as an operator would: set it, or delete it (None)."""
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    if value is None:
        text = ini.remove_line_value(text, "release", "ship_posture")
    else:
        text = ini.set_line_value(text, "release", "ship_posture", value)
    cfg.write_text(text, encoding="utf-8")


def _other(posture: str) -> str:
    return "always" if posture == "matrix" else "matrix"


def _explain(result: subprocess.CompletedProcess) -> str:
    return f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


@dataclass(frozen=True)
class PostureCase:
    """One project under one kanban.cfg, and the posture the previous rule gave it."""

    kanban_cfg: str | None
    project_cfg: str
    previous: str


_CASES = {
    "key absent everywhere on a push_to_remote false lane": PostureCase(
        _KANBAN_HEAD, _project_cfg("false"), "always"
    ),
    "key absent everywhere on a push_to_remote true lane": PostureCase(_KANBAN_HEAD, _project_cfg("true"), "matrix"),
    "key absent everywhere on a lane with no push_to_remote": PostureCase(_KANBAN_HEAD, _project_cfg(None), "matrix"),
    "kanban-wide always on a push_to_remote true lane with no confirm key": PostureCase(
        _KANBAN_HEAD + "ship_posture = always\n", _project_cfg("true"), "matrix"
    ),
    "project always on a push_to_remote true lane with no confirm key": PostureCase(
        _KANBAN_HEAD, _project_cfg("true", "ship_posture = always"), "matrix"
    ),
    "kanban-wide always confirmed kanban-wide": PostureCase(
        _KANBAN_HEAD + "ship_posture = always\nship_posture_confirm_remote = true\n", _project_cfg("true"), "always"
    ),
    "project always confirmed in project.cfg": PostureCase(
        _KANBAN_HEAD, _project_cfg("true", "ship_posture = always", "ship_posture_confirm_remote = true"), "always"
    ),
    "always with a confirm key that is not true": PostureCase(
        _KANBAN_HEAD + "ship_posture = always\n", _project_cfg("true", "ship_posture_confirm_remote = yes"), "matrix"
    ),
    "kanban-wide matrix": PostureCase(_KANBAN_HEAD + "ship_posture = matrix\n", _project_cfg("false"), "matrix"),
    "project matrix under kanban-wide always": PostureCase(
        _KANBAN_HEAD + "ship_posture = always\n", _project_cfg("false", "ship_posture = matrix"), "matrix"
    ),
    "an unrecognized kanban-wide value": PostureCase(
        _KANBAN_HEAD + "ship_posture = sometimes\n", _project_cfg("false"), "matrix"
    ),
    "an unrecognized project value": PostureCase(
        _KANBAN_HEAD, _project_cfg("false", "ship_posture = sometimes"), "matrix"
    ),
    "a blank kanban-wide value on a push_to_remote false lane": PostureCase(
        _KANBAN_HEAD + "ship_posture =\n", _project_cfg("false"), "always"
    ),
    "no kanban.cfg on a push_to_remote false lane": PostureCase(None, _project_cfg("false"), "always"),
}


class TestEveryPostureIsKept:
    @pytest.mark.parametrize("case", list(_CASES.values()), ids=list(_CASES))
    def test_both_resolvers_return_the_previous_posture(self, tmp_path: pathlib.Path, case: PostureCase) -> None:
        root = _build_root(tmp_path, {"lane": case.project_cfg}, kanban_cfg=case.kanban_cfg)
        assert ship_posture_seed.previous_posture(root, "lane")[0] == case.previous

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        assert _bash_posture(root, tmp_path, "lane") == case.previous, _explain(result)
        assert _python_posture(root, "lane") == case.previous, _explain(result)
        assert "WARNING" not in result.stderr, _explain(result)

    @pytest.mark.parametrize("case", list(_CASES.values()), ids=list(_CASES))
    def test_a_second_run_writes_nothing(self, tmp_path: pathlib.Path, case: PostureCase) -> None:
        root = _build_root(tmp_path, {"lane": case.project_cfg}, kanban_cfg=case.kanban_cfg)
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        after_first = _hashes(root)

        second = _run(root, tmp_path)

        assert second.returncode == 0, _explain(second)
        assert _hashes(root) == after_first, _explain(second)
        assert "already applied: no ship posture changes, nothing written" in second.stdout, _explain(second)
        assert "[written]" not in second.stdout, _explain(second)

    @pytest.mark.parametrize("case", list(_CASES.values()), ids=list(_CASES))
    def test_a_rerun_over_the_range_keeps_the_operators_later_edit(
        self, tmp_path: pathlib.Path, case: PostureCase
    ) -> None:
        root = _build_root(tmp_path, {"lane": case.project_cfg}, kanban_cfg=case.kanban_cfg)
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        edited = _other(case.previous)
        _operator_sets(root / "projects/lane/project.cfg", edited)
        assert _python_posture(root, "lane") == edited
        after_edit = _written_state(root)

        rerun = _run_range(root, tmp_path)

        assert rerun.returncode == 0, _explain(rerun)
        assert _written_state(root) == after_edit, _explain(rerun)
        assert "[written]" not in rerun.stdout, _explain(rerun)
        assert _bash_posture(root, tmp_path, "lane") == edited, _explain(rerun)
        assert _python_posture(root, "lane") == edited, _explain(rerun)


def _mixed_root(tmp_path: pathlib.Path) -> pathlib.Path:
    return _build_root(
        tmp_path,
        {
            "local-lane": _project_cfg("false"),
            "remote-lane": _project_cfg("true"),
            "remote-always": _project_cfg("true", "ship_posture = always"),
            "remote-confirmed": _project_cfg("true", "ship_posture_confirm_remote = true"),
        },
    )


class TestWhatIsWritten:
    def test_only_files_whose_posture_would_move_are_written(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        changed = {name for name, digest in _hashes(root).items() if before[name] != digest}
        assert changed == {
            "kanban.cfg",
            "projects/remote-lane/project.cfg",
            "projects/remote-always/project.cfg",
        }, _explain(result)
        assert (root / "kanban.cfg").read_text(encoding="utf-8") == _KANBAN_HEAD + "ship_posture = always\n"
        assert (root / "projects/remote-lane/project.cfg").read_text(encoding="utf-8") == _project_cfg(
            "true", "ship_posture = matrix"
        )
        assert (root / "projects/remote-always/project.cfg").read_text(encoding="utf-8") == _project_cfg(
            "true", "ship_posture = matrix"
        )
        assert "updated: 3 file(s) written" in result.stdout, _explain(result)

    def test_each_written_file_gets_one_line_with_its_revert(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        kanban = root / "kanban.cfg"
        added = root / "projects/remote-lane/project.cfg"
        rewritten = root / "projects/remote-always/project.cfg"

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        written = [line for line in result.stdout.splitlines() if "[written]" in line]
        assert len(written) == 3, _explain(result)
        by_file = {path: [line for line in written if f"{path}:" in line] for path in (kanban, added, rewritten)}
        assert all(len(lines) == 1 for lines in by_file.values()), _explain(result)
        assert "[release] ship_posture = always" in by_file[kanban][0]
        assert f"revert: delete the line 'ship_posture = always' under [release] in {kanban}" in by_file[kanban][0]
        assert "[release] ship_posture = matrix" in by_file[added][0]
        assert f"revert: delete the line 'ship_posture = matrix' under [release] in {added}" in by_file[added][0]
        assert f"revert: put this line back under [release] in {rewritten}: ship_posture = always" in (
            by_file[rewritten][0]
        )

    def test_unchanged_projects_are_named_and_left_byte_identical(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        for name in ("local-lane", "remote-confirmed"):
            cfg = f"projects/{name}/project.cfg"
            assert _hashes(root)[cfg] == before[cfg], _explain(result)
            assert f"[unchanged]  project '{name}': ship posture always before and after" in result.stdout

    def test_the_confirm_key_line_is_kept(self, tmp_path: pathlib.Path) -> None:
        kanban_cfg = _KANBAN_HEAD + "ship_posture = always\nship_posture_confirm_remote = false\n"
        root = _build_root(tmp_path, {"remote-lane": _project_cfg("true")}, kanban_cfg=kanban_cfg)

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        assert (root / "kanban.cfg").read_text(encoding="utf-8") == kanban_cfg
        assert (root / "projects/remote-lane/project.cfg").read_text(encoding="utf-8") == _project_cfg(
            "true", "ship_posture = matrix"
        )

    def test_dry_run_writes_nothing_and_names_each_file(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = _run(root, tmp_path, "--dry-run")

        assert result.returncode == 0, _explain(result)
        assert _hashes(root) == before
        assert result.stdout.count("[would-write]") == 3, _explain(result)
        assert "dry run: 3 file(s) would be written; nothing written" in result.stdout, _explain(result)

    def test_the_record_names_kanban_cfg_and_every_checked_project(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)

        result = _run(root, tmp_path)

        assert result.returncode == 0, _explain(result)
        record = root / ship_posture_seed.RECORD_NAME
        assert f"[recorded]  {record}:" in result.stdout, _explain(result)
        entries = [line for line in record.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
        assert entries == [
            "kanban.cfg",
            "project local-lane",
            "project remote-lane",
            "project remote-always",
            "project remote-confirmed",
        ]
        assert ship_posture_seed.read_record(root) == (
            True,
            frozenset({"local-lane", "remote-lane", "remote-always", "remote-confirmed"}),
        )

    def test_a_rerun_after_the_operator_sets_always_on_a_remote_lane_writes_nothing(
        self, tmp_path: pathlib.Path
    ) -> None:
        root = _build_root(tmp_path, {"demo": _project_cfg("true") + "\n[release]\n"}, kanban_cfg="[release]\n")
        cfg = root / "projects/demo/project.cfg"
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        assert ini.read_line_value(cfg, "release", "ship_posture") == "matrix"
        _operator_sets(cfg, "always")
        cfg_after_edit = cfg.read_bytes()

        rerun = _run_range(root, tmp_path)

        assert rerun.returncode == 0, _explain(rerun)
        assert cfg.read_bytes() == cfg_after_edit, _explain(rerun)
        assert "already applied: no ship posture changes, nothing written" in rerun.stdout, _explain(rerun)
        assert _bash_posture(root, tmp_path, "demo") == "always", _explain(rerun)
        assert _python_posture(root, "demo") == "always", _explain(rerun)

    @pytest.mark.parametrize("edited", [False, True], ids=["not edited", "edited"])
    def test_dry_run_on_a_migrated_install_reports_nothing_to_write(self, tmp_path: pathlib.Path, edited: bool) -> None:
        root = _mixed_root(tmp_path)
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        if edited:
            _operator_sets(root / "projects/remote-lane/project.cfg", "always")
            _operator_sets(root / "projects/local-lane/project.cfg", "matrix")
        before = _written_state(root)

        result = _run_range(root, tmp_path, "--dry-run")

        assert result.returncode == 0, _explain(result)
        assert _written_state(root) == before
        assert "[would-write]" not in result.stdout, _explain(result)
        assert "[would-record]" not in result.stdout, _explain(result)
        assert "already applied: no ship posture changes, nothing written" in result.stdout, _explain(result)

    def test_a_rerun_leaves_a_deleted_kanban_wide_line_deleted(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        _operator_sets(root / "kanban.cfg", None)
        before = _written_state(root)

        rerun = _run(root, tmp_path)

        assert rerun.returncode == 0, _explain(rerun)
        assert _written_state(root) == before, _explain(rerun)
        assert "ship_posture is not set -- settled by an earlier run" in rerun.stdout, _explain(rerun)

    def test_a_project_registered_after_a_run_is_checked_as_on_a_first_run(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        first = _run(root, tmp_path)
        assert first.returncode == 0, _explain(first)
        (root / "projects/newcomer").mkdir()
        (root / "projects/newcomer/project.cfg").write_text(_project_cfg("true"), encoding="utf-8")
        with (root / "projects.cfg").open("a", encoding="utf-8") as registry:
            registry.write("\n[project:newcomer]\npriority=5\n")
        before = _hashes(root)

        rerun = _run(root, tmp_path)

        assert rerun.returncode == 0, _explain(rerun)
        changed = {name for name, digest in _hashes(root).items() if before[name] != digest}
        assert changed == {"projects/newcomer/project.cfg"}, _explain(rerun)
        assert _python_posture(root, "newcomer") == "matrix", _explain(rerun)
        assert "newcomer" in ship_posture_seed.read_record(root)[1]

    @pytest.mark.parametrize("edit", [None, "always"], ids=["not edited", "edited to always"])
    def test_a_recorded_project_keeps_its_posture_when_kanban_cfg_is_first_written(
        self, tmp_path: pathlib.Path, edit: str | None
    ) -> None:
        root = _build_root(tmp_path, {"remote-lane": _project_cfg("true"), "local-lane": _project_cfg("false")})
        alone = _run(root, tmp_path, "--project", "remote-lane")
        assert alone.returncode == 0, _explain(alone)
        assert ship_posture_seed.read_record(root) == (False, frozenset({"remote-lane"}))
        if edit is not None:
            _operator_sets(root / "projects/remote-lane/project.cfg", edit)
        kept = _python_posture(root, "remote-lane")

        full = _run(root, tmp_path)

        assert full.returncode == 0, _explain(full)
        assert ini.read_line_value(root / "kanban.cfg", "release", "ship_posture") == "always"
        assert _bash_posture(root, tmp_path, "remote-lane") == kept, _explain(full)
        assert _python_posture(root, "remote-lane") == kept, _explain(full)
        assert _python_posture(root, "local-lane") == "always", _explain(full)
        assert "WARNING" not in full.stderr, _explain(full)


class TestOneProjectRun:
    def test_project_flag_writes_only_that_project_and_never_kanban_cfg(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = _run(root, tmp_path, "--project", "remote-always")

        assert result.returncode == 0, _explain(result)
        changed = {name for name, digest in _hashes(root).items() if before[name] != digest}
        assert changed == {"projects/remote-always/project.cfg"}, _explain(result)
        assert "is not set -- left for a run over every project" in result.stdout, _explain(result)
        assert _python_posture(root, "remote-always") == "matrix", _explain(result)
        assert "project 'remote-lane'" not in result.stdout, _explain(result)

    def test_a_project_seeded_alone_keeps_its_posture(self, tmp_path: pathlib.Path) -> None:
        root = _build_root(tmp_path, {"local-lane": _project_cfg("false"), "other": _project_cfg("true")})

        result = _run(root, tmp_path, "--project", "local-lane")

        assert result.returncode == 0, _explain(result)
        assert _bash_posture(root, tmp_path, "local-lane") == "always", _explain(result)
        assert (root / "kanban.cfg").read_text(encoding="utf-8") == _KANBAN_HEAD

    def test_an_unregistered_project_is_refused_before_any_write(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = _run(root, tmp_path, "--project", "no-such-project")

        assert result.returncode == 1, _explain(result)
        assert _hashes(root) == before


class TestAFailedWrite:
    def test_kanban_cfg_is_written_last_so_projects_keep_their_posture(self, tmp_path: pathlib.Path) -> None:
        root = _build_root(tmp_path, {"remote-lane": _project_cfg("true")})
        kanban_before = (root / "kanban.cfg").read_bytes()
        os.chmod(root, 0o555)
        try:
            result = _run(root, tmp_path)
        finally:
            os.chmod(root, 0o755)

        assert result.returncode == 4, _explain(result)
        contract = parse_error_contract(result.stderr)
        assert contract is not None, _explain(result)
        assert contract["error"] == "ship_posture_seed.write_failed"
        assert str(_MIGRATION_SCRIPT) in contract["remedy"]
        assert (root / "kanban.cfg").read_bytes() == kanban_before
        assert _python_posture(root, "remote-lane") == "matrix"

    def test_a_record_that_cannot_be_written_is_refused_after_the_cfg_files(self, tmp_path: pathlib.Path) -> None:
        root = _build_root(
            tmp_path, {"remote-lane": _project_cfg("true")}, kanban_cfg=_KANBAN_HEAD + "ship_posture = always\n"
        )
        os.chmod(root, 0o555)
        try:
            result = _run(root, tmp_path)
        finally:
            os.chmod(root, 0o755)

        assert result.returncode == 4, _explain(result)
        contract = parse_error_contract(result.stderr)
        assert contract is not None, _explain(result)
        assert contract["error"] == "ship_posture_seed.write_failed"
        assert ship_posture_seed.RECORD_NAME in contract["message"]
        assert "projects/remote-lane/project.cfg" in contract["message"]
        assert not (root / ship_posture_seed.RECORD_NAME).exists()
        assert _python_posture(root, "remote-lane") == "matrix"


class TestRunnerSelectsTheMigration:
    def _runner(self, root: pathlib.Path, tmp_path: pathlib.Path, to: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(_RUNNER_SCRIPT), "--from", "v3.5.6", "--to", to, "--dry-run"],
            capture_output=True,
            text=True,
            env=_env(root, _home(tmp_path)),
            cwd=str(tmp_path),
            timeout=60,
        )

    def test_an_upgrade_crossing_the_version_selects_it(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)

        result = self._runner(root, tmp_path, "v3.5.7")

        assert result.returncode == 0, _explain(result)
        assert f"[run] {_MIGRATION_SCRIPT.name}" in result.stdout, _explain(result)
        assert "[would-write]" in result.stdout, _explain(result)
        assert _hashes(root) == before

    def test_an_upgrade_short_of_the_version_does_not(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)

        result = self._runner(root, tmp_path, "v3.5.6")

        assert result.returncode == 0, _explain(result)
        assert _MIGRATION_SCRIPT.name not in result.stdout, _explain(result)


class TestArguments:
    def test_help_exits_zero(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        result = _run(root, tmp_path, "--help")
        assert result.returncode == 0, _explain(result)
        assert "--dry-run" in result.stderr, _explain(result)

    def test_an_unknown_flag_is_a_usage_error(self, tmp_path: pathlib.Path) -> None:
        root = _mixed_root(tmp_path)
        before = _hashes(root)
        result = _run(root, tmp_path, "--bogus")
        assert result.returncode == 1, _explain(result)
        assert _hashes(root) == before

    def test_a_missing_kanban_root_is_refused_dual_channel(self, tmp_path: pathlib.Path) -> None:
        result = _run(tmp_path / "no_such_root", tmp_path)

        assert result.returncode == 3, _explain(result)
        contract = parse_error_contract(result.stderr)
        assert contract is not None, _explain(result)
        assert contract["error"] == "migration.kanban_root_missing"
        assert str(_MIGRATION_SCRIPT) in contract["remedy"]
