"""
configured_rc.py
================
A project with v1.4.0 open, for Python that ships, cancels or unwinds it: its
settings are the test's own, so a test can leave the dev tree out, opt out of
pushing or leave the project unregistered.

    from tests.fixtures.configured_rc import configured_rc, record_remote_contacts

    def test_a_project_that_opted_out_contacts_no_remote(tmp_path, throwaway_repo, recording_shims):
        sandbox = configured_rc(
            tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
        )
        record_remote_contacts(recording_shims, throwaway_repo)
        ...ship, cancel or unwind v1.4.0 of sandbox.project...
        assert recording_shims.calls == []

For a script that ends an RC of a registered project, see open_rc.py.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.throwaway_repo import ThrowawayRepo

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"


def configured_rc(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, *cfg_lines: str, registered: bool = True
) -> ArchiveSandbox:
    """v1.4.0 open with one commit, its branch here and on the remote; the project's config holds *cfg_lines*."""
    sandbox = ArchiveSandbox(tmp_path, active_rc=VERSION, last_released="v1.3.0")
    registry = f"[project:{sandbox.project}]\npriority=1\n" if registered else ""
    (sandbox.root / "projects.cfg").write_text(registry, encoding="utf-8")
    (sandbox.project_root / "project.cfg").write_text(
        "\n".join(["[project]", "branch_prefix = ai_", *cfg_lines]) + "\n", encoding="utf-8"
    )
    repo.git("checkout", "-q", "-b", RC_BRANCH)
    repo.commit("feature.txt", "feature\n")
    repo.git("push", "-q", "origin", RC_BRANCH)
    return sandbox


def record_remote_contacts(shims: RecordingShims, repo: ThrowawayRepo) -> None:
    """Every fetch, listing or push of *repo*'s remote from now on is one call in ``shims.calls``."""
    for key, command in (("uploadpack", "upload-pack"), ("receivepack", "receive-pack")):
        shim = shims.add(command, body=f'exec git {command} "$@"')
        repo.git("config", f"remote.origin.{key}", str(shim.path))
