"""
test_image_catalog.py
=====================
pgai_agent_kanban.container.image_catalog answers scripts/container-build.sh:

  * the catalog is the declared flavors in manifest order, then the other
    docker/<flavor>/Dockerfile folders by name;
  * a selection keeps the order given, each flavor once; --all puts the
    declared flavors first; an unknown name is refused naming the known ones;
  * an engine listing is reduced to the pgai-kanban tags (podman's
    localhost/ prefix dropped), and the default tag names the flavor whose
    image ID it shares;
  * the --list report has one line per flavor with its four facts;
  * an inspected image or container is a kanban image only when it
    configures the entrypoint ["/entrypoint.sh"]; for one that is not, the
    flavor whose Dockerfile's last FROM line names it is reported.

Every checkout is a scratch tree under tmp_path.
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.container import image_catalog
from pgai_agent_kanban.container.image_catalog import Flavor, StoredImage


@pytest.fixture
def checkout(tmp_path: pathlib.Path) -> pathlib.Path:
    """A checkout declaring rocky9 then debian, with an undeclared 'extra' and a folder with no Dockerfile."""
    repo = tmp_path / "checkout"
    for flavor in ("debian", "rocky9", "extra"):
        (repo / "docker" / flavor).mkdir(parents=True)
        (repo / "docker" / flavor / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (repo / "docker" / "not-a-flavor").mkdir()
    (repo / "team" / "config").mkdir(parents=True)
    (repo / "team" / "config" / "container-images.txt").write_text("# declared\nrocky9\ndebian\n", encoding="utf-8")
    return repo


def test_catalog_lists_declared_flavors_first_then_the_rest_by_name(checkout: pathlib.Path) -> None:
    assert image_catalog.flavor_catalog(checkout) == [
        Flavor("rocky9", True),
        Flavor("debian", True),
        Flavor("extra", False),
    ]


@pytest.mark.parametrize(
    "names,build_all,expected",
    [
        (["debian", "rocky9", "debian"], False, ["debian", "rocky9"]),
        ([], True, ["rocky9", "debian"]),
        (["extra", "debian"], True, ["rocky9", "debian", "extra"]),
    ],
    ids=["named-order-once", "all", "all-plus-undeclared"],
)
def test_selection_order(checkout: pathlib.Path, names: list[str], build_all: bool, expected: list[str]) -> None:
    assert image_catalog.select_flavors(checkout, names, build_all=build_all) == expected


def test_unknown_names_are_refused_naming_the_known_flavors(checkout: pathlib.Path) -> None:
    with pytest.raises(image_catalog.UnknownFlavorsError) as raised:
        image_catalog.select_flavors(checkout, ["debian", "not-a-flavor", "nope"])
    assert raised.value.unknown == ["not-a-flavor", "nope"]
    assert raised.value.known == ["rocky9", "debian", "extra"]


def test_listing_keeps_only_kanban_tags_and_reads_created_with_spaces() -> None:
    text = (
        "pgai-kanban|debian|sha256:a|2026-11-30 09:15:00 +0000 UTC\n"
        "localhost/pgai-kanban|latest|sha256:a|2026-11-30 09:15:00 +0000 UTC\n"
        "pgai-kanban|<none>|sha256:c|2026-11-01\n"
        "debian|bookworm|sha256:d|2026-10-01\n"
        "garbage\n"
    )
    assert image_catalog.parse_image_listing(text) == {
        "debian": StoredImage("debian", "sha256:a", "2026-11-30 09:15:00 +0000 UTC"),
        "latest": StoredImage("latest", "sha256:a", "2026-11-30 09:15:00 +0000 UTC"),
    }


@pytest.mark.parametrize(
    "images,expected",
    [
        ({}, "absent"),
        ({"latest": StoredImage("latest", "x", "")}, "present -"),
        ({"latest": StoredImage("latest", "x", ""), "rocky9": StoredImage("rocky9", "x", "")}, "present rocky9"),
    ],
    ids=["absent", "no-flavor", "rocky9"],
)
def test_default_tag_answer(images: dict, expected: str) -> None:
    assert image_catalog.default_tag_answer(images, ["rocky9", "debian"]) == expected


def test_list_lines_give_each_flavors_four_facts_and_the_default_flavor(checkout: pathlib.Path) -> None:
    images = {
        "debian": StoredImage("debian", "sha256:a", "2026-11-30T09:15:00Z"),
        "latest": StoredImage("latest", "sha256:a", "2026-11-30T09:15:00Z"),
    }
    lines = image_catalog.list_lines(image_catalog.flavor_catalog(checkout), images)
    rows = [line.split() for line in lines[1:-1]]

    assert rows == [
        ["rocky9", "yes", "absent", "no", "-"],
        ["debian", "yes", "present", "yes", "2026-11-30T09:15:00Z"],
        ["extra", "no", "absent", "no", "-"],
    ]
    assert lines[-1] == "pgai-kanban:latest names: debian"


def test_cli_select_exits_3_on_an_unknown_flavor(checkout: pathlib.Path, capsys) -> None:
    assert (
        image_catalog.main(["select", "--repo-root", str(checkout), "--", "nope"]) == image_catalog.EXIT_UNKNOWN_FLAVOR
    )
    assert "nope" in capsys.readouterr().err
    assert image_catalog.main(["select", "--repo-root", str(checkout)]) == image_catalog.EXIT_USAGE


@pytest.mark.parametrize(
    "inspect,expected",
    [
        ('[{"Config": {"Entrypoint": ["/entrypoint.sh"]}}]', "yes"),
        ('{"Config": {"Entrypoint": "/entrypoint.sh"}}', "yes"),
        ('[{"Config": {"Entrypoint": null, "Cmd": ["python3"]}}]', "no"),
        ('[{"Config": {"Entrypoint": ["docker-entrypoint.sh"]}}]', "no"),
        ('[{"Config": {"Entrypoint": ["/entrypoint.sh", "--extra"]}}]', "no"),
        ("[]", "unknown"),
        ("not json", "unknown"),
    ],
    ids=["list", "podman-string", "none", "other", "extra-argument", "empty", "unreadable"],
)
def test_entrypoint_verdict(inspect: str, expected: str) -> None:
    assert image_catalog.entrypoint_lines(inspect)[0] == f"kanban={expected}"


@pytest.mark.parametrize(
    "image,flavor",
    [
        ("python:3.12-bookworm", "debian"),
        ("docker.io/library/python:3.12-bookworm", "debian"),
        ("quay.io/rockylinux/rockylinux:9", "rocky9"),
        ("alpine", "extra"),
        ("node:20-bookworm", ""),
    ],
    ids=["last-from", "hub-prefix", "registry", "implicit-latest", "build-stage-only"],
)
def test_entrypoint_names_the_flavor_built_on_the_image(checkout: pathlib.Path, image: str, flavor: str) -> None:
    dockerfiles = {
        "debian": "FROM node:20-bookworm AS nodejs\nFROM --platform=linux/amd64 python:3.12-bookworm\n",
        "rocky9": "FROM quay.io/rockylinux/rockylinux:9\n",
        "extra": "from alpine:latest\n",
    }
    for name, text in dockerfiles.items():
        (checkout / "docker" / name / "Dockerfile").write_text(text, encoding="utf-8")
    inspect = '[{"Config": {"Entrypoint": null}}]'

    assert image_catalog.entrypoint_lines(inspect, image, checkout) == ["kanban=no", "entrypoint=null", f"flavor={flavor}"]


def test_cli_entrypoint_prints_the_three_lines(tmp_path: pathlib.Path, capsys) -> None:
    inspect = tmp_path / "inspect.json"
    inspect.write_text('[{"Config": {"Entrypoint": ["/entrypoint.sh"]}}]', encoding="utf-8")

    assert image_catalog.main(["entrypoint", "--inspect", str(inspect), "--image", "pgai-kanban:debian"]) == 0
    assert capsys.readouterr().out.splitlines() == ["kanban=yes", 'entrypoint=["/entrypoint.sh"]', "flavor="]
