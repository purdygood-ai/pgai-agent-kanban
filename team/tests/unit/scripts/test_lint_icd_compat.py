"""Tests of scripts/lint_icd_compat.py, run over small contracts the test makes."""

from __future__ import annotations

import copy
import json
import pathlib
from collections.abc import Callable

import pytest

from scripts import lint_icd_compat


def _json_body(schema: dict) -> dict:
    return {"content": {"application/json": {"schema": schema}}}


def _named(schema: str) -> dict:
    return {"$ref": f"#/components/schemas/{schema}"}


#: A published contract with one of each thing the promise protects.
PUBLISHED = {
    "info": {"version": "1.0.0"},
    "paths": {
        "/items": {
            "get": {
                "parameters": [
                    {"name": "state", "in": "query", "required": False, "schema": {"enum": ["open", "done"]}},
                ],
                "responses": {"200": _json_body(_named("Page"))},
            },
            "post": {"requestBody": _json_body(_named("NewItem")), "responses": {}},
        },
        "/rows": {"get": {"responses": {"200": _json_body({"type": "array", "items": _named("Row")})}}},
    },
    "components": {
        "schemas": {
            "Page": {
                "type": "object",
                "properties": {
                    "total": {"type": "integer"},
                    "source": {"type": "object", "properties": {"host": {"type": "string"}}},
                    "entries": {"type": "array", "items": _named("Entry")},
                    "grid": {"type": "array", "items": {"type": "array", "items": _named("Cell")}},
                },
            },
            "Cell": {"type": "object", "properties": {"value": {"type": "string"}, "child": _named("Cell")}},
            "Entry": {"type": "object", "properties": {"id": {"type": "string"}, "owner": {"type": "string"}}},
            "Row": {"type": "object", "properties": {"version": {"type": "string"}, "tasks": {"type": "integer"}}},
            "NewItem": {
                "type": "object",
                "required": ["title"],
                "properties": {
                    "title": {"type": "string"},
                    "note": {"type": "string"},
                    "kind": {"type": "string", "enum": ["bug", "task"]},
                },
            },
        }
    },
}

Edit = Callable[[dict], object]


def _operation(contract: dict, method: str) -> dict:
    return contract["paths"]["/items"][method]


def _schema(contract: dict, name: str) -> dict:
    return contract["components"]["schemas"][name]


def _edited(edit: Edit, version: str = "1.1.0") -> dict:
    """The published contract after *edit*, as contract *version*."""
    contract = copy.deepcopy(PUBLISHED)
    contract["info"]["version"] = version
    edit(contract)
    return contract


def _reported(folder: pathlib.Path, current: dict, *baselines: dict, supported: list[str] | None = None) -> list[str]:
    """What the lint reports of *current* against *baselines*, all of them supported unless *supported* says which."""
    folder.mkdir(parents=True)
    versions = supported or [baseline["info"]["version"] for baseline in baselines]
    for baseline in baselines:
        (folder / f"icd-v{baseline['info']['version']}.json").write_text(json.dumps(baseline), encoding="utf-8")
    (folder / "SUPPORTED").write_text("".join(f"{version}\n" for version in versions), encoding="utf-8")
    rows = "".join(f"| {version} | supported |\n" for version in versions)
    (folder / "guide.md").write_text(f"### Support table\n\n| Version | Status |\n|---|---|\n{rows}", encoding="utf-8")
    (folder / "icd.json").write_text(json.dumps(current), encoding="utf-8")
    arguments = {
        "--icd": folder / "icd.json",
        "--baselines-dir": folder,
        "--main-ref": "no-such-branch",
        "--support-doc": folder / "guide.md",
        "--findings-file": folder / "findings.json",
    }
    assert lint_icd_compat.main([str(part) for pair in arguments.items() for part in pair]) == 0
    return [finding["cause"] for finding in json.loads((folder / "findings.json").read_text(encoding="utf-8"))]


@pytest.mark.rule("API-08")
@pytest.mark.parametrize(
    "breaks",
    [
        pytest.param(
            {
                "/rows": lambda icd: icd["paths"].pop("/rows"),
                "POST /items": lambda icd: icd["paths"]["/items"].pop("post"),
            },
            id="path-or-method-removed",
        ),
        pytest.param(
            {
                "total": lambda icd: _schema(icd, "Page")["properties"].pop("total"),
                "host": lambda icd: _schema(icd, "Page")["properties"]["source"]["properties"].pop("host"),
            },
            id="response-field-removed",
        ),
        pytest.param(
            {
                "note": lambda icd: _schema(icd, "NewItem")["required"].append("note"),
                "color": lambda icd: _schema(icd, "NewItem").update(
                    required=["title", "color"],
                    properties=_schema(icd, "NewItem")["properties"] | {"color": {"type": "string"}},
                ),
                "page": lambda icd: _operation(icd, "get")["parameters"].append(
                    {"name": "page", "in": "query", "required": True, "schema": {"type": "integer"}}
                ),
            },
            id="required-request-field-added",
        ),
        pytest.param(
            {
                "task": lambda icd: _schema(icd, "NewItem")["properties"]["kind"]["enum"].remove("task"),
                "done": lambda icd: _operation(icd, "get")["parameters"][0]["schema"]["enum"].remove("done"),
            },
            id="enum-value-removed",
        ),
    ],
)
def test_a_break_of_a_supported_contract_is_reported_by_name(tmp_path: pathlib.Path, breaks: dict[str, Edit]) -> None:
    for number, (name, edit) in enumerate(breaks.items()):
        reported = _reported(tmp_path / str(number), _edited(edit), PUBLISHED)

        assert len(reported) == 1, (name, reported)
        assert f"'{name}'" in reported[0]
        assert "1.0.0" in reported[0]


@pytest.mark.rule("API-08")
@pytest.mark.parametrize(
    ("schema", "field"),
    [("Row", "tasks"), ("Entry", "owner"), ("Cell", "value")],
    ids=["array-answer", "list-in-an-object", "list-of-lists"],
)
def test_a_field_removed_from_the_rows_of_a_response_list_is_reported(
    tmp_path: pathlib.Path, schema: str, field: str
) -> None:
    current = _edited(lambda icd: _schema(icd, schema)["properties"].pop(field))

    reported = _reported(tmp_path / "docs", current, PUBLISHED)

    assert [f"'{field}'" in cause for cause in reported] == [True]


@pytest.mark.rule("API-08")
def test_an_optional_query_parameter_that_became_required_is_reported(tmp_path: pathlib.Path) -> None:
    current = _edited(lambda icd: _operation(icd, "get")["parameters"][0].update(required=True))

    reported = _reported(tmp_path / "docs", current, PUBLISHED)

    assert ["'state'" in cause for cause in reported] == [True]


@pytest.mark.rule("API-08")
def test_additions_that_break_no_consumer_are_not_reported(tmp_path: pathlib.Path) -> None:
    def add(icd: dict) -> None:
        icd["paths"]["/new"] = {"get": {"responses": {}}}
        _operation(icd, "get")["parameters"].append({"name": "page", "in": "query", "schema": {"type": "integer"}})
        _schema(icd, "Page")["properties"]["next"] = {"type": "string"}
        _schema(icd, "NewItem")["properties"]["color"] = {"type": "string"}
        _schema(icd, "NewItem")["properties"]["kind"]["enum"].append("epic")

    assert _reported(tmp_path / "docs", _edited(add), PUBLISHED) == []


@pytest.mark.rule("API-08")
def test_every_supported_baseline_is_compared_and_a_retired_one_is_not(tmp_path: pathlib.Path) -> None:
    newer = _edited(lambda icd: icd["paths"].update({"/new": {"get": {"responses": {}}}}))
    current = _edited(lambda icd: None, version="1.2.0")  # as the first one: the path the second one added is gone

    both = _reported(tmp_path / "both", current, PUBLISHED, newer)
    first = _reported(tmp_path / "first", current, PUBLISHED, newer, supported=["1.0.0"])

    assert [("'/new'" in cause, "1.1.0" in cause) for cause in both] == [(True, True)]
    assert first == []
