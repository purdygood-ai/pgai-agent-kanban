"""Tests of team/pgai_agent_kanban/lib/version_ceiling.py."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.version_ceiling import CeilingValueError, exceeded_ceiling, read_ceilings

DEFAULTS = {"max_patch": 21, "max_minor": 13, "max_major": 0}


def _config(tmp_path: pathlib.Path, *lines: str) -> pathlib.Path:
    cfg = tmp_path / "project.cfg"
    cfg.write_text("\n".join(["[project]", "project_name = demo", "", "[versioning]", *lines, ""]), encoding="utf-8")
    return cfg


def _limits(cfg: pathlib.Path | None) -> dict[str, int | None]:
    return {key: ceiling.limit for key, ceiling in read_ceilings(cfg).items()}


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    "lines",
    [
        pytest.param([], id="no-lines"),
        pytest.param(["max_patch =", "max_minor = ", 'max_major = ""'], id="empty-values"),
        pytest.param(None, id="no-config-file"),
    ],
)
def test_an_absent_or_empty_ceiling_is_its_default(tmp_path: pathlib.Path, lines: list[str] | None) -> None:
    assert _limits(None if lines is None else _config(tmp_path, *lines)) == DEFAULTS


@pytest.mark.rule("VER-02")
def test_a_whole_number_is_the_ceiling_and_zero_is_a_real_one(tmp_path: pathlib.Path) -> None:
    cfg = _config(tmp_path, "max_patch = 0", "max_minor = 40", 'max_major = "2"')

    assert _limits(cfg) == {"max_patch": 0, "max_minor": 40, "max_major": 2}


@pytest.mark.rule("VER-02")
def test_none_removes_the_cap_of_its_own_key_only(tmp_path: pathlib.Path) -> None:
    assert _limits(_config(tmp_path, "max_minor = none")) == {**DEFAULTS, "max_minor": None}
    assert _limits(_config(tmp_path, "max_major = NONE")) == {**DEFAULTS, "max_major": None}


@pytest.mark.rule("VER-02")
@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("max_major", "O", id="letter-for-a-zero"),
        pytest.param("max_minor", "-1", id="negative"),
        pytest.param("max_patch", "2.5", id="fraction"),
        pytest.param("max_patch", "1_000", id="grouped-digits"),
        pytest.param("max_minor", "\u0661\u0663", id="digits-of-another-script"),
        pytest.param("max_minor", "13 21", id="two-numbers"),
        pytest.param("max_major", "unlimited", id="another-word-for-no-cap"),
        pytest.param("max_major", "none at all", id="none-with-more-text"),
    ],
)
def test_a_malformed_ceiling_is_an_error_naming_its_file_key_and_value(
    tmp_path: pathlib.Path, key: str, value: str
) -> None:
    cfg = _config(tmp_path, f"{key} = {value}")

    with pytest.raises(CeilingValueError) as refusal:
        read_ceilings(cfg)

    (line,) = str(refusal.value).splitlines()
    assert str(cfg) in line
    assert key in line
    assert f"'{value}'" in line


@pytest.mark.rule("VER-02")
def test_a_version_is_over_a_ceiling_only_when_a_component_is_above_it() -> None:
    over = {
        version: exceeded_ceiling(version, DEFAULTS)
        for version in ("v0.13.21", "v0.9.9", "v0.0.22", "v0.14.0", "v0.100.0", "v1.0.0")
    }

    assert over == {
        "v0.13.21": None,
        "v0.9.9": None,
        "v0.0.22": "max_patch",
        "v0.14.0": "max_minor",
        "v0.100.0": "max_minor",
        "v1.0.0": "max_major",
    }
    assert exceeded_ceiling("v7.99.300", dict.fromkeys(DEFAULTS)) is None


@pytest.mark.rule("VER-02")
def test_a_ceiling_in_a_config_file_without_sections_is_read_and_checked(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "PROJECT.cfg"
    cfg.write_text("project_name=demo\nmax_minor=4\n", encoding="utf-8")
    assert _limits(cfg) == {**DEFAULTS, "max_minor": 4}

    cfg.write_text("project_name=demo\nmax_major=O\n", encoding="utf-8")
    with pytest.raises(CeilingValueError, match="max_major"):
        read_ceilings(cfg)
