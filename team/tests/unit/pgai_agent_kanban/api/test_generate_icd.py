"""Tests of the contract generator: a change of the API never rewrites a contract already published."""

from __future__ import annotations

import dataclasses
import json
import pathlib

import pytest
from fastapi import FastAPI

from pgai_agent_kanban.api import app as api_app
from pgai_agent_kanban.api.generate_icd import generate_icd

PUBLISHED = ("1.9.0", "1.10.0")


@dataclasses.dataclass(frozen=True)
class ContractTree:
    """A small tree with an API contract and two published versions of it."""

    api: pathlib.Path

    @property
    def baselines(self) -> pathlib.Path:
        return self.api / "baselines"

    def baseline(self, version: str) -> pathlib.Path:
        return self.baselines / f"icd-v{version}.json"

    def regenerate(self, version: str, *, refreeze: bool = False) -> None:
        """Regenerate the contract as version *version*."""
        (self.api / "ICD_VERSION").write_text(f"{version}\n", encoding="utf-8")
        generate_icd(
            self.api / "icd.json",
            self.api / "ICD_VERSION",
            None,
            self.baselines,
            refreeze=refreeze,
            canonical_output_path=self.api / "icd.json",
        )

    def contract(self) -> dict:
        return json.loads((self.api / "icd.json").read_text(encoding="utf-8"))

    def snapshot(self) -> dict[str, bytes]:
        """Every file of the baselines folder with its bytes."""
        return {path.name: path.read_bytes() for path in self.baselines.iterdir()}


@pytest.fixture
def tree(tmp_path: pathlib.Path) -> ContractTree:
    made = ContractTree(tmp_path / "api")
    made.baselines.mkdir(parents=True)
    for version in PUBLISHED:
        made.baseline(version).write_text(f'{{"published": "{version}"}}\n', encoding="utf-8")
    (made.baselines / "SUPPORTED").write_text("\n".join(PUBLISHED) + "\n", encoding="utf-8")
    return made


@pytest.fixture(autouse=True)
def _a_small_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """The API the contract is generated from has one route, ``/new``, no published version has."""
    app = FastAPI()
    app.add_api_route("/new", lambda: {}, methods=["GET"])
    monkeypatch.setattr(api_app, "create_app", lambda cfg=None: app)


@pytest.mark.rule("API-08")
def test_an_api_change_under_a_published_version_is_refused_and_no_baseline_changes(
    tree: ContractTree, capsys: pytest.CaptureFixture[str]
) -> None:
    before = tree.snapshot()

    with pytest.raises(SystemExit) as stopped:
        tree.regenerate("1.10.0")

    assert stopped.value.code == 1
    fields = dict(line.split(":", 1) for line in capsys.readouterr().err.splitlines() if ":" in line)
    assert fields["error"].strip() == "generate_icd.published_baseline_immutable"
    assert str(tree.baseline("1.10.0")) in fields["message"]
    assert "generate-icd.sh" in fields["remedy"]
    assert tree.snapshot() == before
    assert list(tree.contract()["paths"]) == ["/new"]


@pytest.mark.rule("API-08")
def test_a_new_version_is_frozen_beside_the_published_ones(tree: ContractTree) -> None:
    before = tree.snapshot()

    tree.regenerate("1.11.0")

    after = tree.snapshot()
    assert after.pop("icd-v1.11.0.json") == (tree.api / "icd.json").read_bytes()
    assert after == before
    assert tree.contract()["info"]["version"] == "1.11.0"


@pytest.mark.rule("API-08")
def test_a_version_below_a_published_one_is_not_frozen(tree: ContractTree, capsys: pytest.CaptureFixture[str]) -> None:
    before = tree.snapshot()

    tree.regenerate("1.9.1")

    assert tree.snapshot() == before
    assert "icd-v1.10.0.json" in capsys.readouterr().err


@pytest.mark.rule("API-08")
def test_a_deliberate_refreeze_rewrites_only_the_version_it_is_for(
    tree: ContractTree, capsys: pytest.CaptureFixture[str]
) -> None:
    before = tree.snapshot()

    tree.regenerate("1.10.0", refreeze=True)

    after = tree.snapshot()
    assert after.pop("icd-v1.10.0.json") == (tree.api / "icd.json").read_bytes()
    before.pop("icd-v1.10.0.json")
    assert after == before
    assert str(tree.baseline("1.10.0")) in capsys.readouterr().err
