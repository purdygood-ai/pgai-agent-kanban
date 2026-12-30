"""Tests of team/pgai_agent_kanban/container/image_catalog.py: declared flavors and the one the default tag names."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.container import image_catalog

DECLARED = ["rocky9", "debian", "claude-abliterated"]  # deliberately not in name order


def _root(tmp_path: pathlib.Path, layout: str) -> pathlib.Path:
    """A checkout (manifest under team/config/) or an installed root (config/ directly), declaring DECLARED."""
    root = tmp_path / layout
    config = root / ("team/config" if layout == "checkout" else "config")
    config.mkdir(parents=True)
    (config / "container-images.txt").write_text("# flavors\n" + "\n".join(DECLARED) + "\n", encoding="utf-8")
    return root


@pytest.mark.rule("PROJ-15")
@pytest.mark.parametrize("layout", ["checkout", "install"])
def test_the_declared_flavors_of_a_checkout_or_an_install_come_in_manifest_order(tmp_path, layout):
    assert image_catalog.declared_flavors(_root(tmp_path, layout)) == DECLARED


@pytest.mark.rule("PROJ-11")
@pytest.mark.parametrize("layout", ["checkout", "install"])
def test_the_default_tag_names_its_declared_flavor_over_another_tag_of_the_same_image(tmp_path, capsys, layout):
    listing = tmp_path / "images.out"
    image_id = "sha256:" + "a" * 64
    tags = ("latest", "rocky9", "a-backup")  # a-backup sorts before rocky9 and is no flavor
    lines = [f"pgai-kanban|{tag}|{image_id}|2026-01-01 00:00:00 +0000 UTC\n" for tag in tags]
    listing.write_text("".join(lines), encoding="utf-8")

    code = image_catalog.main(["default-tag", "--repo-root", str(_root(tmp_path, layout)), "--images", str(listing)])

    assert (code, capsys.readouterr().out.strip()) == (image_catalog.EXIT_OK, "present rocky9")
