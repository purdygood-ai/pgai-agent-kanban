"""Tests of tests/fixtures/configured_rc.py."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.configured_rc import configured_rc, record_remote_contacts

pytestmark = pytest.mark.rule("TEST-29")


@pytest.mark.parametrize("registered", [True, False])
def test_the_rc_is_open_with_its_branch_on_the_remote_and_the_settings_given(tmp_path, throwaway_repo, registered):
    sandbox = configured_rc(tmp_path, throwaway_repo, "push_to_remote = false", registered=registered)

    assert read_state_field(str(sandbox.project_root / "release-state.md"), "Active RC") == "v1.4.0"
    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_rc/v1.4.0"
    assert throwaway_repo.remote_git("rev-parse", "ai_rc/v1.4.0") == throwaway_repo.git("rev-parse", "HEAD")
    assert "push_to_remote = false\n" in (sandbox.project_root / "project.cfg").read_text(encoding="utf-8")
    registry = (sandbox.root / "projects.cfg").read_text(encoding="utf-8")
    assert (f"[project:{sandbox.project}]" in registry) == registered


def test_each_contact_with_the_remote_is_recorded_and_still_works(throwaway_repo, recording_shims):
    record_remote_contacts(recording_shims, throwaway_repo)
    throwaway_repo.git("status")
    assert recording_shims.calls == []

    throwaway_repo.git("ls-remote", "origin")
    assert len(recording_shims.calls) == 1

    throwaway_repo.git("push", "-q", "origin", "ai_main:refs/heads/other")
    assert len(recording_shims.calls) == 2
    assert throwaway_repo.remote_git("rev-parse", "other") == throwaway_repo.git("rev-parse", "ai_main")
