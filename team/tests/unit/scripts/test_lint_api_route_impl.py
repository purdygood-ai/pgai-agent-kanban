"""Tests of scripts/lint_api_route_impl.py, run over small trees the test makes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts import lint_api_route_impl
from tests.fixtures.lint_findings import run_main

ROUTER = "team/pgai_agent_kanban/api/routers/operations.py"
SCRIPT = "team/scripts/halt.sh"
MODULE_IMPL = "module:pgai_agent_kanban.ops.write.halt"

HONORED = {
    ROUTER: """\
import subprocess

from fastapi import APIRouter

from pgai_agent_kanban.ops.write import halt

router = APIRouter(prefix="/operations")


@router.post("/halt")
def post_halt(body):
    return halt(body.project)
""",
    SCRIPT: 'source "$here/lib/pp_run_ops.sh"\npp_run_ops pgai_agent_kanban.ops.write halt "$project_root"\n',
}


def _row(verb: str, impl: str) -> str:
    fields = ["V", verb, "active", f"scripts/{verb}.sh", "project|help", "yes", "idempotent", "POST"]
    fields += [f"/operations/{verb}", "Body", "action", "Envelope", impl]
    return "\t".join(fields) + "\n"


@pytest.fixture
def reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run the lint on a tree of the given files; the kind and verb of each finding."""
    monkeypatch.setattr(sys, "path", list(sys.path))  # the lint puts the tree's team folder on it

    def run(rows: str, baseline: int, files: dict[str, str], launchers: str = "") -> list[tuple[str, str]]:
        records = {
            lint_api_route_impl.DEFAULT_MANIFEST: rows,
            lint_api_route_impl.DEFAULT_BASELINE: f"shell_rows\t{baseline}\n",
            lint_api_route_impl.DEFAULT_LAUNCHERS: launchers,
        }
        for name, text in {**files, **records}.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        argv = ["--root", str(tmp_path)]
        code, findings = run_main(lint_api_route_impl.main, argv, tmp_path / "out/api_route_impl.json")
        assert code == 0
        return [(found["kind"], found["verb"]) for found in findings]

    return run


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize("launchers", ["", "wake-now\tonly starts the wake\n"], ids=["none-documented", "one-launcher"])
@pytest.mark.parametrize(
    ("baseline", "expected"),
    [
        pytest.param(1, [("shell-rows-above-baseline", "")], id="above"),
        pytest.param(2, [], id="exactly"),
        pytest.param(3, [("baseline-tighten", "")], id="below"),
    ],
)
def test_only_a_count_of_shell_rows_that_differs_from_the_baseline_is_reported(reported, baseline, expected, launchers):
    rows = _row("halt", MODULE_IMPL) + _row("wake-now", "shell") + _row("reset", "shell")

    assert reported(rows, baseline, HONORED, launchers) == expected


@pytest.mark.rule("LINT-02")
@pytest.mark.parametrize(
    ("name", "old", "new", "kind"),
    [
        pytest.param(ROUTER, '"/halt"', '"/stop"', "route-missing", id="no-route"),
        pytest.param(ROUTER, "return halt(body.project)", "return body", "route-not-calling", id="route-own-copy"),
        pytest.param(
            ROUTER,
            "    return halt(",
            '    subprocess.run(["halt.sh"])\n    return halt(',
            "route-shells-out",
            id="route-starts-a-process",
        ),
        pytest.param(SCRIPT, "pp_run_ops pgai", "# pp_run_ops pgai", "cli-not-reaching", id="script-own-copy"),
    ],
)
def test_a_module_row_the_route_or_the_script_does_not_honor_is_reported(reported, name, old, new, kind):
    broken = {**HONORED, name: HONORED[name].replace(old, new)}

    assert reported(_row("halt", MODULE_IMPL), 0, broken) == [(kind, "halt")]
