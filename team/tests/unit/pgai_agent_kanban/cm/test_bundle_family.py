"""Tests of ``pgai_agent_kanban/cm/bundle_family.py``: which earlier cancels count as attempts of the same work."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.cm.bundle_family import compute_bundle_family

REQUIREMENT = "# Add the widget\n\n## Goal\nA widget.\n"


@pytest.mark.rule("INTAKE-08")
def test_a_requirements_file_renamed_to_another_version_keeps_the_attempts_it_has_used(tmp_path: pathlib.Path):
    requirements, records = tmp_path / "requirements", tmp_path / "release-state"
    requirements.mkdir()
    records.mkdir()
    planned = requirements / "v1.0.1-add-widget.md"
    planned.write_text(REQUIREMENT, encoding="utf-8")
    first = compute_bundle_family(str(requirements), "v1.0.1", str(records))
    cancelled = {"rc": "v1.0.1", "outcome": "cancelled", "closed_at": "2026-01-15T12:00:00Z"}
    cancelled |= {"attempt": first["attempt"], "family_key": first["family_key"]}
    (records / "v1.0.1.json").write_text(json.dumps(cancelled), encoding="utf-8")

    planned.rename(requirements / "v1.1.0-add-widget.md")
    (requirements / "v1.2.0-add-gadget.md").write_text(REQUIREMENT, encoding="utf-8")
    attempts = {
        version: compute_bundle_family(str(requirements), version, str(records))["attempt"]
        for version in ("v1.1.0", "v1.2.0")
    }

    assert first["attempt"] == 1
    assert attempts == {"v1.1.0": 2, "v1.2.0": 1}, "the renamed file is a retry, the other file is not"
