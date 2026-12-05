"""
test_release_squash.py
======================
cm_release_squash_to_main (team/scripts/lib/cm/release_squash.sh) runs here
for real under set -euo pipefail against a local repository with no remote:
main, and an RC branch cut from it. git_step runs its command, cm_halt is a
stub that records its error key and exits 1, and pp_git_remote_name answers
origin (no remote-tracking ref exists, so Step 5 skips its pull).

The post-squash fidelity gate (Step 7a):

- compares the RC and main trees on a first run even when the RC branch
  already carries release-notes/<RC>.md, which the squash brings to main;
  a foreign commit on main then HALTs on trigger 11, and without one the
  gate prints OK and records ``passed``;
- is skipped only when a prior run of this release left its own release
  artifact commits on main (notes, CHANGELOG, VERSION for this version), and
  records ``skipped-resume``.

A squash whose only conflict is modify/delete runs the real
_cm_autoresolve_ud_conflicts (release_preflight.sh): it keeps the RC's side
and its lines and auto-resolve record name the RC branch.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.unit.shell_harness import run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[2]
_STAGE = _TEAM / "scripts" / "lib" / "cm" / "release_squash.sh"
_PREFLIGHT = _TEAM / "scripts" / "lib" / "cm" / "release_preflight.sh"
_VERSION = "v1.0.0"
_RC = f"rc/{_VERSION}"
_TRIGGER_11 = "cm-release.trigger-11.fidelity-gate-divergence"


@pytest.fixture
def _git() -> None:
    require_binary("git", label="release-squash")


def _q(value) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def _git_in(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit_file(repo: pathlib.Path, rel: str, text: str, message: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git_in(repo, "add", "-A")
    _git_in(repo, "commit", "-q", "-m", message)


def _repo(tmp_path: pathlib.Path) -> pathlib.Path:
    """main with one commit; the RC branch carrying feature work and its release notes."""
    repo = tmp_path / "dev_repo"
    repo.mkdir()
    _git_in(repo, "init", "-q", "-b", "main")
    _git_in(repo, "config", "user.name", "Fixture")
    _git_in(repo, "config", "user.email", "fixture@example.invalid")
    _commit_file(repo, "README.md", "fixture\n", "initial")
    _git_in(repo, "checkout", "-q", "-b", _RC)
    _commit_file(repo, "feature.txt", "feature\n", "feat: feature work")
    _commit_file(repo, f"release-notes/{_VERSION}.md", "# notes\n", f"Stamp release notes for {_VERSION}")
    _git_in(repo, "checkout", "-q", "main")
    return repo


def _squash(tmp_path: pathlib.Path, repo: pathlib.Path, *, real_autoresolve: bool = False):
    """Run the stage; *real_autoresolve* sources the real modify/delete resolver instead of a refusing stub."""
    halt_log = tmp_path / "halt.log"
    autoresolve = f"source {_q(_PREFLIGHT)}" if real_autoresolve else "_cm_autoresolve_ud_conflicts() { return 1; }"
    script = "\n".join(
        [
            "set -euo pipefail",
            f"source {_q(_STAGE)}",
            'git_step() { shift; "$@"; }',
            "pp_git_remote_name() { echo origin; }",
            autoresolve,
            f'cm_halt() {{ echo "$1" >> {_q(halt_log)}; exit 1; }}',
            f"PROJECT_NAME=squash-lane ACTIVE_RC={_q(_VERSION)} REPO_ROOT={_q(repo)}",
            f"MAIN_BRANCH=main RC_BRANCH={_q(_RC)}",
            "cm_release_squash_to_main",
            'echo "OUTCOME=${_CM_FIDELITY_GATE_OUTCOME}"',
            'printf "AUTORESOLVE_LOG=%s" "${_CM_AUTORESOLVE_LOG:-}"',
        ]
    )
    result = run_bash(tmp_path, script, timeout=60)
    halts = halt_log.read_text(encoding="utf-8") if halt_log.exists() else ""
    return result, halts


def _diag(result, halts: str) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n--- cm_halt calls ---\n{halts}"


def test_notes_on_the_rc_and_a_foreign_commit_on_main_halt_on_trigger_11(tmp_path, _git):
    repo = _repo(tmp_path)
    _commit_file(repo, "hotfix.txt", "hotfix\n", "hotfix: landed on main mid-RC")

    result, halts = _squash(tmp_path, repo)

    assert result.returncode != 0, _diag(result, halts)
    assert halts.strip() == _TRIGGER_11, _diag(result, halts)
    assert "Fidelity gate: DIVERGENCE DETECTED" in result.stderr, _diag(result, halts)
    assert "skipped (resume)" not in result.stdout, _diag(result, halts)


def test_notes_on_the_rc_without_a_foreign_commit_run_the_gate_and_pass(tmp_path, _git):
    repo = _repo(tmp_path)

    result, halts = _squash(tmp_path, repo)

    assert result.returncode == 0, _diag(result, halts)
    assert halts == "", _diag(result, halts)
    assert f"Fidelity gate: OK — rc/{_VERSION} and main are identical." in result.stdout, _diag(result, halts)
    assert "OUTCOME=passed" in result.stdout, _diag(result, halts)


def test_a_rerun_after_a_prior_run_committed_its_artifacts_skips_the_gate(tmp_path, _git):
    repo = _repo(tmp_path)
    # What a prior run of this release left on main: its squash, then its
    # CHANGELOG and VERSION commits (the notes came with the squash).
    _git_in(repo, "merge", "--squash", _RC)
    _git_in(repo, "commit", "-q", "-m", f"Release {_VERSION}")
    _commit_file(repo, "CHANGELOG.md", f"# {_VERSION}\n", f"Update CHANGELOG.md for {_VERSION}")
    _commit_file(repo, "VERSION", f"{_VERSION}\n", f"Add committed VERSION for {_VERSION}")
    head_before = _git_in(repo, "rev-parse", "main")

    result, halts = _squash(tmp_path, repo)

    assert result.returncode == 0, _diag(result, halts)
    assert halts == "", "no false trigger 11 on a genuine re-run\n" + _diag(result, halts)
    assert "Fidelity gate: skipped (resume)" in result.stdout, _diag(result, halts)
    assert "OUTCOME=skipped-resume" in result.stdout, _diag(result, halts)
    assert _git_in(repo, "rev-parse", "main") == head_before, "the re-run adds no squash commit"


def test_a_prior_release_of_another_version_is_no_resume_evidence(tmp_path, _git):
    repo = _repo(tmp_path)
    _commit_file(repo, "CHANGELOG.md", "# v0.9.0\n", "Update CHANGELOG.md for v0.9.0")

    result, halts = _squash(tmp_path, repo)

    assert result.returncode != 0, _diag(result, halts)
    assert halts.strip() == _TRIGGER_11, _diag(result, halts)


@pytest.mark.parametrize(
    "main_change, rc_change, side, path_exists",
    [("modify", "delete", "deletion", False), ("delete", "modify", "version", True)],
    ids=["rc-deletes", "rc-modifies"],
)
def test_a_modify_delete_conflict_keeps_the_rc_side_and_names_the_rc_branch(
    tmp_path, _git, main_change: str, rc_change: str, side: str, path_exists: bool
):
    repo = _repo(tmp_path)
    _commit_file(repo, "shared.txt", "base\n", "add shared file")
    _git_in(repo, "branch", "-f", _RC, "main")
    _git_in(repo, "checkout", "-q", _RC)
    _commit_file(repo, "feature.txt", "feature\n", "feat: feature work")
    _commit_file(repo, f"release-notes/{_VERSION}.md", "# notes\n", f"Stamp release notes for {_VERSION}")
    for branch, change in ((_RC, rc_change), ("main", main_change)):
        _git_in(repo, "checkout", "-q", branch)
        if change == "delete":
            _git_in(repo, "rm", "-q", "shared.txt")
            _git_in(repo, "commit", "-q", "-m", f"delete shared on {branch}")
        else:
            _commit_file(repo, "shared.txt", f"changed on {branch}\n", f"modify shared on {branch}")

    result, halts = _squash(tmp_path, repo, real_autoresolve=True)

    assert result.returncode == 0, _diag(result, halts)
    assert halts == "", _diag(result, halts)
    line = f"cm-release: auto-resolved modify/delete: shared.txt (took {_RC}'s {side})"
    assert line in result.stdout.splitlines(), _diag(result, halts)
    assert f"  - shared.txt (took {_RC}'s {side})" in result.stdout, _diag(result, halts)
    assert "main's" not in result.stdout, _diag(result, halts)
    # The side kept is the RC's: main's tree matches the RC's, so the fidelity gate passes.
    assert "OUTCOME=passed" in result.stdout, _diag(result, halts)
    assert (repo / "shared.txt").exists() is path_exists, _diag(result, halts)
    if path_exists:
        assert (repo / "shared.txt").read_text(encoding="utf-8") == f"changed on {_RC}\n"
