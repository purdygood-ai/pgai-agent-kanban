"""
test_ops_projects.py — Unit tests for pgai_agent_kanban.ops.projects: the one
implementation behind team/scripts/create-project.sh, add-project.sh,
remove-project.sh and POST /operations/create-project, /add-project and
/remove-project.

Coverage:

  1. Route/CLI parity (tests/fixtures/route_cli_parity.py): each route calls
     its ops.projects function with no subprocess, each CLI script reaches
     the same function through pp_run_ops, and both surfaces leave the same
     registry bytes on their own board.
  2. CLI behaviour against the committed golden
     (tests/fixtures/golden/registry_verbs_cli.json, captured from the
     scripts before their logic moved to Python, plus the project README
     that create and add seed): for every recorded
     scenario -- create (fresh, dry run, INI / colon-legacy / --no-migrate
     registries, every flag, a fallback-template workflow, every refusal),
     add (new, update, nothing to do, colon-legacy, refusals) and remove
     (unregister only, --force, dry run, absent, colon-legacy) -- stdout,
     stderr, exit code, projects.cfg / release-state.md / queue-file bytes,
     project.cfg's settings (its section headers and active key lines; its
     comments are the project.cfg template's, covered by
     test_project_cfg_template.py) and the directory layout are unchanged.
  3. remove-project's Active-RC guard: refused with and without --force, on
     the CLI and over REST, dual-channel, exit 2, nothing changed; an Active
     RC field that does not validate is refused the same way; an Active RC
     of none lets the call through.
  4. File mode: a rewritten projects.cfg keeps its permission bits.
  5. The functions directly: refusal exit codes, the registry helpers'
     palette and priority answers, the seeded overwatch_resolve block's
     bytes equal the bash seeder's (and no OVERWATCH queue file is seeded),
     and the ops CLI's verb dispatch.
  7. A registry priority that is not a whole number -- a newline that would
     open a [project:...] section of its own above all -- is refused
     (``create_project.priority_invalid`` / ``add_project.priority_invalid``)
     by create-project.sh and add-project.sh and by the functions, and
     nothing is written.
  6. The project README (projects/<name>/README.md): create_project and
     add_project seed it byte-identical to templates/project/README-TEMPLATE.md
     when absent, never overwrite an existing one (a second create or add,
     and refresh_seeded_templates, leave an edited README byte-unchanged),
     a dry run writes none, a missing template only warns, and the create
     output tells the operator to fill it in. Whenever either verb seeds the
     README it prints one line pointing at docs/OPERATIONS.md "The project
     README" (a heading the test checks exists), and never otherwise; every
     project.cfg either verb writes starts with [project] verify_project =
     true, and an existing one is left as it is. Whenever create_project seeds
     the README it also writes projects/<name>/.readme-template.md, a byte
     copy of the same template (for every workflow type); its dry run lists
     that copy, and a README it does not seed gets no snapshot.
  8. The deep-verify hook example: templates/project/hooks/deep-verify.sh.example
     is the same text as the worked hook in docs/OPERATIONS.md "Writing one",
     passes bash -n, and run against a scratch tree of the imaginary project
     prints no fail line when clean and exactly one per seeded failure.
     create_project seeds it, byte-identical and not executable, as
     projects/<name>/hooks/deep-verify.sh.example for every workflow type;
     its dry run lists the copy, and a missing template only warns.

Every board is a throwaway directory under tmp_path; every CLI run gets an
explicit, minimal environment (build_scrubbed_env).
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.lib.error_contract import parse_error_contract  # noqa: E402
from pgai_agent_kanban.lib.palette import load_default_palette  # noqa: E402
from pgai_agent_kanban.ops import projects as ops_projects  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.errors import IoError, OpsError  # noqa: E402
from pgai_agent_kanban.overwatch import inbox  # noqa: E402
from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command  # noqa: E402
from tests.fixtures.binary_guard import require_binary  # noqa: E402
from tests.fixtures.golden_board import build_synthetic_board  # noqa: E402
from tests.fixtures.route_cli_parity import assert_route_cli_parity, build_api_client  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402

_SCRIPTS = _TEAM_DIR / "scripts"
_GOLDEN_FILE = _TEAM_DIR / "tests" / "fixtures" / "golden" / "registry_verbs_cli.json"
_SEED_FILE = _TEAM_DIR / "config" / "overwatch_resolve_seed.txt"

_INI_CFG = "# registry\n[project:old]\npriority=1\ndashboard_color=#378ADD\n\n[project:two]\npriority = 4\n"
_COLON_CFG = "# legacy header\n# more\nold:1:#378ADD\ntwo:2\n"
_INI_NOCOLOR = "[project:a1]\npriority=3\n\n[project:a2]\npriority=1\n"
_RS_ACTIVE = (
    "# Release State\n\n## Active RC\nv1.2.3\n\n## RC Opened At\n2026-01-01T00:00:00Z\n\n"
    "## RC Opened By Task\nCM-1\n\n## Last Released\nnone\n"
)
_RS_NONE = "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"
_RS_INVALID = "# Release State\n\n## Active RC\nNONE\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"

# Workflow plugins under the kanban root, for the workflow-type refusals.
_PLUGINS = {
    "workflows/release/workflow.cfg": "[workflow]\nstatus = ready\n[capabilities]\ngit_mode = rw\nagents = pm,coder\n",
    "workflows/release/workflow.sh": "#!/bin/bash\n",
    "workflows/scaf/workflow.cfg": "[workflow]\nstatus = scaffold\n[capabilities]\ngit_mode = rw\nagents = pm\n",
    "workflows/scaf/workflow.sh": "",
    "workflows/broken/workflow.cfg": "[workflow]\nstatus = ready\n[capabilities]\ngit_mode = zz\nagents = pm\n",
    "workflows/broken/workflow.sh": "",
    "workflows/nosh/workflow.cfg": "[workflow]\nstatus = ready\n[capabilities]\ngit_mode = none\nagents = pm,tester,weird\n",
    "workflows/noagents/workflow.cfg": "[workflow]\nstatus = ready\n[capabilities]\ngit_mode = none\n",
    "workflows/noagents/workflow.sh": "",
    "workflows/custom/workflow.cfg": "[workflow]\nstatus = ready\n[capabilities]\ngit_mode = none\nagents = pm, tester,weird,writer\n",
    "workflows/custom/workflow.sh": "",
}

_DIR = None  # a seed value that makes a directory

# A registered project's own project.cfg: add-project leaves an existing one
# as it is, so these scenarios exercise the registry paths alone.
_OLD_CFG = "[project]\nproject_name = old\n"
_TWO_CFG = "[project]\nproject_name = two\n"

# name -> (seed files, script, args, extra environment)
_SCENARIOS: dict[str, tuple[dict, str, list[str], dict]] = {
    "create-fresh": ({}, "create-project.sh", ["--project", "alpha"], {}),
    "create-fresh-dry": ({}, "create-project.sh", ["--project", "alpha", "--dry-run"], {}),
    "create-ini-dry": ({"projects.cfg": _INI_CFG}, "create-project.sh", ["--project", "alpha", "--dry-run"], {}),
    "create-colon-dry": ({"projects.cfg": _COLON_CFG}, "create-project.sh", ["--project", "alpha", "--dry-run"], {}),
    "create-colon-nomig-dry": (
        {"projects.cfg": _COLON_CFG},
        "create-project.sh",
        ["--project", "alpha", "--dry-run", "--no-migrate"],
        {},
    ),
    "create-ini": ({"projects.cfg": _INI_CFG}, "create-project.sh", ["--project", "alpha"], {}),
    "create-ini-nocolor": ({"projects.cfg": _INI_NOCOLOR}, "create-project.sh", ["--project", "alpha"], {}),
    "create-colon": ({"projects.cfg": _COLON_CFG}, "create-project.sh", ["--project", "alpha"], {}),
    "create-colon-nomig": (
        {"projects.cfg": _COLON_CFG},
        "create-project.sh",
        ["--project", "alpha", "--no-migrate"],
        {},
    ),
    "create-all-flags": (
        {"projects.cfg": _INI_CFG},
        "create-project.sh",
        [
            "--project",
            "beta",
            "--workflow-type",
            "document",
            "--max-patch",
            "3",
            "--max-minor",
            "4",
            "--max-major",
            "1",
            "--git-remote",
            "up",
            "--priority",
            "7",
            "--color",
            "#123456",
            "--dev-tree",
            "/nonexistent/x",
            "--git-repo",
            "git@example:x.git",
        ],
        {},
    ),
    "create-aliases": (
        {},
        "create-project.sh",
        ["--project", "beta", "--dev-tree", "/a", "--dev-tree-path", "/tmp", "--git-repo-url", "u"],
        {},
    ),
    "create-gitrepo-only": ({}, "create-project.sh", ["--project", "beta", "--git-repo", "u"], {}),
    "create-testing-only": ({}, "create-project.sh", ["--project", "gamma", "--workflow-type", "testing-only"], {}),
    "create-document-dry": (
        {},
        "create-project.sh",
        ["--project", "gamma", "--workflow-type", "document", "--dry-run"],
        {},
    ),
    "create-bad-int": ({}, "create-project.sh", ["--project", "alpha", "--max-minor", "x1"], {}),
    "create-bad-int-major": ({}, "create-project.sh", ["--project", "alpha", "--max-major", "-1"], {}),
    "create-bad-color-0x": ({}, "create-project.sh", ["--project", "alpha", "--color", "0x123456"], {}),
    "create-bad-color-short": ({}, "create-project.sh", ["--project", "alpha", "--color", "#abc"], {}),
    "create-bad-color-junk": ({}, "create-project.sh", ["--project", "alpha", "--color", "red"], {}),
    "create-empty-devtree": ({}, "create-project.sh", ["--project", "alpha", "--dev-tree="], {}),
    "create-no-name": ({}, "create-project.sh", [], {}),
    "create-bad-name": ({}, "create-project.sh", ["--project", "My_App"], {}),
    "create-bad-name2": ({}, "create-project.sh", ["--project", "a.b"], {}),
    "create-exists": ({"projects/alpha/x": "x\n"}, "create-project.sh", ["--project", "alpha"], {}),
    "create-unknown-wf": ({}, "create-project.sh", ["--project", "alpha", "--workflow-type", "nope"], {}),
    "create-scaffold-wf": (_PLUGINS, "create-project.sh", ["--project", "alpha", "--workflow-type", "scaf"], {}),
    "create-broken-wf": (_PLUGINS, "create-project.sh", ["--project", "alpha", "--workflow-type", "broken"], {}),
    "create-nosh-wf": (_PLUGINS, "create-project.sh", ["--project", "alpha", "--workflow-type", "nosh"], {}),
    "create-noagents-wf": (_PLUGINS, "create-project.sh", ["--project", "alpha", "--workflow-type", "noagents"], {}),
    "create-custom-wf": (_PLUGINS, "create-project.sh", ["--project", "alpha", "--workflow-type", "custom"], {}),
    "create-help": ({}, "create-project.sh", ["--help"], {}),
    "create-unknown-flag": ({}, "create-project.sh", ["--project", "a", "--bogus"], {}),
    "create-positional": ({}, "create-project.sh", ["alpha"], {}),
    "create-missing-value": ({}, "create-project.sh", ["--project", "a", "--max-minor"], {}),
    "create-env-name": ({}, "create-project.sh", [], {"PGAI_PROJECT_NAME": "envproj"}),
    "add-missing-dir": ({}, "add-project.sh", ["--project", "zed"], {}),
    "add-new-nocfg": ({"projects/zed/": _DIR}, "add-project.sh", ["--project", "zed"], {}),
    "add-new-nocfg-dry": ({"projects/zed/": _DIR}, "add-project.sh", ["--project", "zed", "--dry-run"], {}),
    "add-new-ini": ({"projects/zed/": _DIR, "projects.cfg": _INI_CFG}, "add-project.sh", ["--project", "zed"], {}),
    "add-new-ini-nocolor": (
        {"projects/zed/": _DIR, "projects.cfg": _INI_NOCOLOR},
        "add-project.sh",
        ["--project", "zed"],
        {},
    ),
    "add-new-ini-prio-color": (
        {"projects/zed/": _DIR, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "zed", "--priority", "9", "--color", "#ABCDEF"],
        {},
    ),
    "add-existing-noop": (
        {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "two"],
        {},
    ),
    "add-existing-same": (
        {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "two", "--priority", "4"],
        {},
    ),
    "add-existing-update": (
        {"projects/old/": _DIR, "projects/old/project.cfg": _OLD_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "old", "--priority", "5"],
        {},
    ),
    "add-existing-update-color": (
        {"projects/old/": _DIR, "projects/old/project.cfg": _OLD_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "old", "--priority", "5", "--color", "#000000"],
        {},
    ),
    "add-existing-update-spaced": (
        {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "two", "--priority", "5"],
        {},
    ),
    "add-existing-update-dry": (
        {"projects/old/": _DIR, "projects/old/project.cfg": _OLD_CFG, "projects.cfg": _INI_CFG},
        "add-project.sh",
        ["--project", "old", "--priority", "5", "--dry-run"],
        {},
    ),
    "add-colon": ({"projects/zed/": _DIR, "projects.cfg": _COLON_CFG}, "add-project.sh", ["--project", "zed"], {}),
    "add-colon-nomig": (
        {"projects/zed/": _DIR, "projects.cfg": _COLON_CFG},
        "add-project.sh",
        ["--project", "zed", "--no-migrate"],
        {},
    ),
    "add-colon-update": (
        {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _COLON_CFG},
        "add-project.sh",
        ["--project", "two", "--priority", "8"],
        {},
    ),
    "add-colon-update-nomig": (
        {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _COLON_CFG},
        "add-project.sh",
        ["--project", "two", "--priority", "8", "--no-migrate"],
        {},
    ),
    "add-colon-dry": (
        {"projects/zed/": _DIR, "projects.cfg": _COLON_CFG},
        "add-project.sh",
        ["--project", "zed", "--dry-run"],
        {},
    ),
    "add-bad-color": ({"projects/zed/": _DIR}, "add-project.sh", ["--project", "zed", "--color", "#12"], {}),
    "add-no-name": ({}, "add-project.sh", [], {}),
    "add-help": ({}, "add-project.sh", ["-h"], {}),
    "remove-plain": (
        {"projects/old/x.md": "x\n", "projects.cfg": _INI_CFG},
        "remove-project.sh",
        ["--project", "old"],
        {},
    ),
    "remove-last": (
        {"projects/two/x.md": "x\n", "projects.cfg": _INI_CFG + "# trailing comment\n"},
        "remove-project.sh",
        ["--project", "two"],
        {},
    ),
    "remove-force": (
        {"projects/old/x.md": "x\n", "projects.cfg": _INI_CFG},
        "remove-project.sh",
        ["--project", "old", "--force"],
        {},
    ),
    "remove-force-nodir": ({"projects.cfg": _INI_CFG}, "remove-project.sh", ["--project", "old", "--force"], {}),
    "remove-dry": (
        {"projects/old/x.md": "x\n", "projects.cfg": _INI_CFG},
        "remove-project.sh",
        ["--project", "old", "--dry-run"],
        {},
    ),
    "remove-force-dry": (
        {"projects/old/x.md": "x\n", "projects.cfg": _INI_CFG},
        "remove-project.sh",
        ["--project", "old", "--force", "--dry-run"],
        {},
    ),
    "remove-absent": ({"projects.cfg": _INI_CFG}, "remove-project.sh", ["--project", "nobody"], {}),
    "remove-nocfg": ({}, "remove-project.sh", ["--project", "nobody"], {}),
    "remove-colon": (
        {"projects/two/x.md": "x\n", "projects.cfg": _COLON_CFG},
        "remove-project.sh",
        ["--project", "two"],
        {},
    ),
    "remove-rc-none": (
        {"projects/old/release-state.md": _RS_NONE, "projects.cfg": _INI_CFG},
        "remove-project.sh",
        ["--project", "old"],
        {},
    ),
    "remove-no-name": ({}, "remove-project.sh", [], {}),
    "remove-help": ({}, "remove-project.sh", ["--help"], {}),
}

_SEQUENCES = {
    "create-twice": [
        ("create-project.sh", ["--project", "p1"]),
        ("create-project.sh", ["--project", "p2"]),
        ("add-project.sh", ["--project", "p1", "--priority", "3"]),
        ("remove-project.sh", ["--project", "p1", "--force"]),
        ("create-project.sh", ["--project", "p3"]),
    ],
}

# Files whose bytes the golden records; every other path is recorded by name.
_CONTENT_RE = re.compile(r"(^projects\.cfg$|/project\.cfg$|/release-state\.md$|/tasks/queues/[^/]+\.md$)")
_STAMP_RE = re.compile(r"Generated by create-project.sh on \S+")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _golden() -> dict:
    return json.loads(_GOLDEN_FILE.read_text(encoding="utf-8"))


def _seed(root: pathlib.Path, files: dict) -> None:
    (root / "tmp").mkdir(parents=True)
    for rel, content in files.items():
        path = root / rel
        if content is _DIR:
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")


def _env(tmp_path: pathlib.Path, root: pathlib.Path, extra: dict | None = None) -> dict:
    env_extra = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
    }
    env_extra.update(extra or {})
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env=env_extra,
    )


def _run(tmp_path, root, script, args, extra=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(_SCRIPTS / script), *args],
        capture_output=True,
        text=True,
        env=_env(tmp_path, root, extra),
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        timeout=120,
    )


def _norm(text: str, root: pathlib.Path) -> str:
    text = text.replace(str(_TEAM_DIR), "<TREE>").replace(str(root), "<ROOT>")
    return _STAMP_RE.sub("Generated by create-project.sh on <DATE>", text)


def _cfg_settings(text: str) -> str:
    """A project.cfg's settings: its section headers and active key lines, one per line.

    The golden records these rather than the whole file: the comments are
    the project.cfg template's text, which test_project_cfg_template.py
    checks against the rendered file, so editing a template comment does
    not touch this golden.
    """
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", ";"))]
    return "".join(f"{line}\n" for line in lines)


def _tree(root: pathlib.Path) -> dict:
    """Every path under *root* (scratch excluded); recorded files by normalised content."""
    out: dict = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if rel == "tmp" or rel.startswith("tmp/"):
            continue
        if path.is_dir():
            out[rel + "/"] = None
        elif _CONTENT_RE.search(rel):
            text = _norm(path.read_text(encoding="utf-8"), root)
            out[rel] = _cfg_settings(text) if rel.endswith("/project.cfg") else text
        else:
            out[rel] = None
    return out


def _expected_tree(golden: dict, recorded: dict) -> dict:
    blobs = golden["blobs"]
    return {
        path: (blobs[value[len("blob:") :]] if isinstance(value, str) else None) for path, value in recorded.items()
    }


def _outcome(run: subprocess.CompletedProcess, root: pathlib.Path) -> dict:
    return {"rc": run.returncode, "stdout": _norm(run.stdout, root), "stderr": _norm(run.stderr, root)}


def _ctx(root: pathlib.Path) -> OpsContext:
    return OpsContext(kanban_root=root)


# ---------------------------------------------------------------------------
# 1. Route/CLI parity
# ---------------------------------------------------------------------------


def _parity_boards(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    boards = []
    for name in ("rest-board", "cli-board"):
        board = tmp_path / name
        build_synthetic_board(board)
        boards.append(board)
    return boards[0], boards[1]


def _registry(board: pathlib.Path) -> str:
    return (board / "projects.cfg").read_text(encoding="utf-8")


def test_create_project_route_and_cli_reach_ops_projects_create_project(tmp_path):
    rest_board, cli_board = _parity_boards(tmp_path)
    (cli_board / "tmp").mkdir(exist_ok=True)

    result = assert_route_cli_parity(
        "create-project",
        build_api_client(rest_board),
        json={"project": "newproj", "max_minor": 4, "color": "#123456"},
        cli_args=["--project", "newproj", "--max-minor", "4", "--color", "#123456"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.target.dotted == "pgai_agent_kanban.ops.projects.create_project"
    assert result.response.status_code == 200, result.response.text
    assert result.cli is not None and result.cli.completed.returncode == 0, result.cli.completed.stderr
    rest_out = result.response.json()["stdout"].replace(str(rest_board), "<B>")
    cli_out = result.cli.completed.stdout.replace(str(cli_board), "<B>")
    assert rest_out == cli_out
    assert _registry(rest_board) == _registry(cli_board)
    assert "[project:newproj]" in _registry(cli_board)
    configs = [
        _STAMP_RE.sub("", (b / "projects" / "newproj" / "project.cfg").read_text(encoding="utf-8")).replace(
            str(b), "<B>"
        )
        for b in (rest_board, cli_board)
    ]
    assert configs[0] == configs[1]
    assert "max_minor = 4\n" in configs[0]


def test_add_project_route_and_cli_reach_ops_projects_add_project(tmp_path):
    rest_board, cli_board = _parity_boards(tmp_path)
    for board in (rest_board, cli_board):
        (board / "projects" / "adopted").mkdir(parents=True)

    result = assert_route_cli_parity(
        "add-project",
        build_api_client(rest_board),
        json={"project": "adopted", "priority": 6},
        cli_args=["--project", "adopted", "--priority", "6"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.target.dotted == "pgai_agent_kanban.ops.projects.add_project"
    assert result.response.status_code == 200, result.response.text
    assert result.cli is not None and result.cli.completed.returncode == 0, result.cli.completed.stderr
    assert result.response.json()["stdout"].replace(str(rest_board), "<B>") == (
        result.cli.completed.stdout.replace(str(cli_board), "<B>")
    )
    assert _registry(rest_board) == _registry(cli_board)
    assert "[project:adopted]\npriority=6\n" in _registry(cli_board)


def test_remove_project_route_and_cli_reach_ops_projects_remove_project(tmp_path):
    rest_board, cli_board = _parity_boards(tmp_path)
    for board in (rest_board, cli_board):
        (board / "projects" / "gone").mkdir(parents=True)
        (board / "projects" / "gone" / "README.md").write_text("kept\n", encoding="utf-8")
        with (board / "projects.cfg").open("a", encoding="utf-8") as handle:
            handle.write("\n[project:gone]\npriority=9\n")

    result = assert_route_cli_parity(
        "remove-project",
        build_api_client(rest_board),
        json={"project": "gone"},
        cli_args=["--project", "gone"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.target.dotted == "pgai_agent_kanban.ops.projects.remove_project"
    assert result.response.status_code == 200, result.response.text
    assert result.cli is not None and result.cli.completed.returncode == 0, result.cli.completed.stderr
    for board in (rest_board, cli_board):
        assert "[project:gone]" not in _registry(board)
        assert (
            board / "projects" / "gone" / "README.md"
        ).is_file(), "without force the project directory stays in place"
    assert _registry(rest_board) == _registry(cli_board)


# ---------------------------------------------------------------------------
# 2. CLI behaviour equals the recorded pre-port behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(_SCENARIOS))
def test_cli_matches_the_recorded_behaviour(tmp_path, name):
    golden = _golden()
    recorded = golden["scenarios"][name]
    files, script, args, extra = _SCENARIOS[name]
    root = tmp_path / "root"
    _seed(root, files)

    run = _run(tmp_path, root, script, args, extra)

    assert _outcome(run, root) == {k: recorded[k] for k in ("rc", "stdout", "stderr")}
    assert _tree(root) == _expected_tree(golden, recorded["tree"])


def test_cli_sequence_matches_the_recorded_behaviour(tmp_path):
    golden = _golden()
    recorded = golden["scenarios"]["create-twice"]
    root = tmp_path / "root"
    _seed(root, {})

    outcomes = [_outcome(_run(tmp_path, root, script, args), root) for script, args in _SEQUENCES["create-twice"]]

    assert outcomes == recorded["steps"]
    assert _tree(root) == _expected_tree(golden, recorded["tree"])


def test_every_recorded_scenario_is_exercised():
    recorded = set(_golden()["scenarios"])
    assert recorded == set(_SCENARIOS) | set(_SEQUENCES)


def test_seeded_templates_are_copies_of_the_workflow_templates(tmp_path):
    root = tmp_path / "root"
    _seed(root, {})
    run = _run(tmp_path, root, "create-project.sh", ["--project", "alpha", "--workflow-type", "document"])
    assert run.returncode == 0, run.stderr
    templates = _TEAM_DIR / "templates" / "project" / "document"
    project = root / "projects" / "alpha"
    for source, target in (
        ("BUG-TEMPLATE.md", "bugs/templates/BUG-TEMPLATE.md"),
        ("README-requirements.md", "requirements/README.md"),
        ("BRIEF-EXAMPLE.md", "brief-example.md"),
        ("INTENT-TEMPLATE.md", "INTENT.md"),
    ):
        assert (project / target).read_bytes() == (templates / source).read_bytes(), target


# ---------------------------------------------------------------------------
# 3. remove-project's Active-RC guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("force", [False, True], ids=["unregister-only", "force"])
def test_cli_active_rc_refuses_with_and_without_force_and_changes_nothing(tmp_path, force):
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_ACTIVE, "projects/old/x.md": "x\n", "projects.cfg": _INI_CFG})

    run = _run(tmp_path, root, "remove-project.sh", ["--project", "old"] + (["--force"] if force else []))

    assert run.returncode == 2, run.stdout + run.stderr
    assert run.stdout == ""
    triple = parse_error_contract(run.stderr)
    assert triple is not None and triple["error"] == "remove_project.active_rc", run.stderr
    assert "Active RC = v1.2.3" in triple["message"]
    assert "with or without --force" in triple["message"]
    cancel_rc = installed_script_command(
        root.resolve(), "cm/cancel-rc.sh", "--project", "old", "--key", "v1.2.3", "--yes"
    )
    assert cancel_rc in triple["remedy"]
    assert installed_script_command(root.resolve(), "remove-project.sh", "--project", "old") in triple["remedy"]
    assert (root / "projects.cfg").read_text(encoding="utf-8") == _INI_CFG
    assert (root / "projects" / "old" / "x.md").is_file()


@pytest.mark.parametrize(
    "body",
    [{"project": "old"}, {"project": "old", "force": True, "confirm": "remove-project old"}],
    ids=["unregister-only", "force"],
)
def test_rest_active_rc_refuses_with_and_without_force_and_changes_nothing(tmp_path, body):
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_ACTIVE, "projects/old/x.md": "x\n", "projects.cfg": _INI_CFG})

    response = build_api_client(root).post("/operations/remove-project", json=body)

    payload = response.json()
    assert response.status_code == 409, payload
    assert payload["exit_code"] == 2
    assert payload["error"] == "remove_project.active_rc"
    assert "Active RC = v1.2.3" in payload["message"]
    assert (root / "projects.cfg").read_text(encoding="utf-8") == _INI_CFG
    assert (root / "projects" / "old" / "x.md").is_file()


@pytest.mark.parametrize("force", [False, True], ids=["unregister-only", "force"])
def test_an_active_rc_field_that_does_not_validate_is_refused(tmp_path, force):
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_INVALID, "projects.cfg": _INI_CFG})

    with pytest.raises(ops_projects.ProjectRefusal) as caught:
        ops_projects.remove_project(_ctx(root), "old", force=force)

    triple = parse_error_contract(str(caught.value))
    assert triple is not None and triple["error"] == "remove_project.release_state_invalid"
    assert "Active RC='NONE'" in triple["message"]
    assert "<" not in triple["remedy"]
    assert ops_projects.projects_exit_code(caught.value) == 2
    assert (root / "projects.cfg").read_text(encoding="utf-8") == _INI_CFG
    assert (root / "projects" / "old").is_dir()


def test_an_active_rc_of_none_lets_force_delete_the_project(tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_NONE, "projects.cfg": _INI_CFG})
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "tmp"))

    outcome = ops_projects.remove_project(_ctx(root), "old", force=True)

    assert outcome.deleted and outcome.changed
    assert not (root / "projects" / "old").exists()
    assert "[project:old]" not in (root / "projects.cfg").read_text(encoding="utf-8")
    assert f"  + deleted: {root}/projects/old\n" in capsys.readouterr().out


def test_unregister_only_needs_no_force_and_keeps_the_directory(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/old/x.md": "x\n", "projects.cfg": _INI_CFG})

    outcome = ops_projects.remove_project(_ctx(root), "old")

    assert outcome.changed and not outcome.deleted
    assert (root / "projects" / "old" / "x.md").is_file()
    assert (root / "projects.cfg").read_text(encoding="utf-8") == "# registry\n[project:two]\npriority = 4\n"
    assert "  - directory will be left in place:" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        (
            "[project:alpha]\npriority=1\n\n# about alpha-two\n[project:alpha-two]\npriority=2\n",
            "# about alpha-two\n[project:alpha-two]\npriority=2\n",
        ),
        (
            "[project:alpha]\npriority=1\n# inside alpha\ndashboard_color=#378ADD\n\n# about beta\n\n[project:beta]\n",
            "# about beta\n\n[project:beta]\n",
        ),
        (
            "[project:beta]\npriority=2\n[project:alpha]\npriority=1\n# left at the end\n",
            "[project:beta]\npriority=2\n# left at the end\n",
        ),
    ],
    ids=["comment-above-next", "comment-inside-goes", "comment-at-end"],
)
def test_removal_ends_the_block_at_the_project_s_last_key_line(tmp_path, capsys, cfg, expected):
    root = tmp_path / "root"
    _seed(root, {"projects/alpha/x.md": "x\n", "projects.cfg": cfg})

    ops_projects.remove_project(_ctx(root), "alpha")

    assert (root / "projects.cfg").read_text(encoding="utf-8") == expected


_OWN_TASK, _SHARED_TASK, _OTHER_TASK = (
    "CODER-20260101-001-own",
    "CODER-20260101-002-shared",
    "CODER-20260101-003-other",
)

#: What the kanban keeps for project "old" outside projects/old/, relative to the root.
_OLD_LEFTOVERS = (
    "locks/lock-starvation/old",
    f"locks/task-liveness/{_OWN_TASK}.record",
    "locks/wake-batch-coder-old.record",
    "locks/wake-batch-coder-x-old.record",
    "locks/wake-batch-pm-old.lock",
    "tmp/projects/old",
)

#: Pieces of other projects, and the locks remove-project never touches.
_KEPT = (
    "locks/lock-starvation/two/coder.state",
    f"locks/task-liveness/{_SHARED_TASK}.record",
    f"locks/task-liveness/{_OTHER_TASK}.record",
    "locks/wake-batch-coder-two.record",
    "locks/wake-batch-pm-two.lock",
    "locks/wake-batch-tester-x-old.record",
    "locks/repo-wake-old.lock",
    "projects/two/locks/operator-inbox-two.lock",
    "tmp/projects/two/keep.txt",
)


def _seed_leftovers(root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Project "old" with its temp subtree and locks/ records beside project "two"'s."""

    def batch(agent: str, project: str, family: str = "wake-batch") -> str:
        return f"holder=wake-batch\npid=1\nop={family}:{agent}:{project}\ntask=none\n"

    _seed(
        root,
        {
            "projects.cfg": _INI_CFG,
            f"projects/old/tasks/{_OWN_TASK}/status.md": "x\n",
            f"projects/old/tasks/{_SHARED_TASK}/status.md": "x\n",
            f"projects/two/tasks/{_SHARED_TASK}/status.md": "x\n",
            "tmp/projects/old/worktrees/w/file.txt": "x\n",
            "tmp/projects/two/keep.txt": "x\n",
            "locks/wake-batch-coder-old.record": batch("coder", "old"),
            "locks/wake-batch-coder-x-old.record": batch("coder-x", "old"),
            "locks/wake-batch-tester-x-old.record": batch("tester", "x-old"),
            "locks/wake-batch-coder-two.record": batch("coder", "two"),
            # A guard step lock its batch never released (it died holding it).
            "locks/wake-batch-pm-old.lock": batch("pm", "old", "wake-batch-guard"),
            "locks/wake-batch-pm-two.lock": batch("pm", "two", "wake-batch-guard"),
            "locks/repo-wake-old.lock": "holder=wake\n",
            # Each project's operator inbox lock, left by a writer that died holding it.
            "projects/old/locks/operator-inbox-old.lock": "holder=operator-inbox\n",
            "projects/two/locks/operator-inbox-two.lock": "holder=operator-inbox\n",
            "locks/lock-starvation/old/coder.state": "deferrals=1\n",
            "locks/lock-starvation/two/coder.state": "deferrals=1\n",
            **{f"locks/task-liveness/{t}.record": f"task={t}\n" for t in (_OWN_TASK, _SHARED_TASK, _OTHER_TASK)},
        },
    )
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root / "tmp"))


def test_force_also_deletes_the_projects_temp_subtree_and_locks_records(tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    _seed_leftovers(root, monkeypatch)

    inbox_lock = inbox.inbox_lock_path(_ctx(root), "old")
    assert inbox_lock.is_file()

    outcome = ops_projects.remove_project(_ctx(root), "old", force=True)

    assert outcome.deleted
    # The inbox lock lives inside the project directory, so it goes with it.
    assert inbox_lock.is_relative_to(root / "projects" / "old") and not inbox_lock.exists()
    out = capsys.readouterr().out
    for rel in _OLD_LEFTOVERS:
        assert not (root / rel).exists(), rel
        assert f"  + deleted: {root}/{rel}\n" in out, out
    for rel in _KEPT:
        assert (root / rel).exists(), rel


def test_a_forced_removal_with_no_temp_override_deletes_only_the_sessions_pytest_temp_subtree(tmp_path):
    # The conftest points the temp root at pytest's own temp directory, not
    # the live one the runner exported: a forced removal of a test's fixture
    # project never reaches the live temp root.
    test_temp = pathlib.Path(os.environ["PGAI_AGENT_KANBAN_TEMP_DIR"])
    assert test_temp == tmp_path.parent, test_temp
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_NONE, "projects.cfg": _INI_CFG})
    (test_temp / "projects" / "old").mkdir(parents=True)
    (test_temp / "projects" / "old" / "marker").write_text("x\n", encoding="utf-8")

    outcome = ops_projects.remove_project(_ctx(root), "old", force=True)

    assert outcome.deleted
    assert not (test_temp / "projects" / "old").exists()


def test_dry_run_with_force_lists_the_leftovers_and_deletes_nothing(tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    _seed_leftovers(root, monkeypatch)

    ops_projects.remove_project(_ctx(root), "old", force=True, dry_run=True)

    out = capsys.readouterr().out
    for rel in _OLD_LEFTOVERS:
        assert f"  - will DELETE: {root}/{rel}\n" in out, out
        assert (root / rel).exists(), rel
    assert "repo-wake-old.lock" not in out


def test_without_force_no_leftover_is_listed_or_deleted(tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    _seed_leftovers(root, monkeypatch)

    ops_projects.remove_project(_ctx(root), "old")

    assert "locks/" not in capsys.readouterr().out
    for rel in _OLD_LEFTOVERS + _KEPT:
        assert (root / rel).exists(), rel


def test_a_leftover_that_cannot_be_deleted_is_a_warning_and_the_rest_go(tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    _seed_leftovers(root, monkeypatch)
    locked_parent = root / "tmp" / "projects"
    locked_parent.chmod(0o500)
    try:
        outcome = ops_projects.remove_project(_ctx(root), "old", force=True)
    finally:
        locked_parent.chmod(0o700)

    assert outcome.deleted and not (root / "projects" / "old").exists()
    assert f"WARNING: cannot delete {root}/tmp/projects/old" in capsys.readouterr().err
    assert (root / "tmp" / "projects" / "old").exists()
    for rel in _OLD_LEFTOVERS:
        if not rel.startswith("tmp/"):
            assert not (root / rel).exists(), rel


# ---------------------------------------------------------------------------
# 4. File mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [0o640, 0o644])
@pytest.mark.parametrize(
    "script, args, files",
    [
        ("remove-project.sh", ["--project", "old"], {"projects.cfg": _INI_CFG}),
        ("add-project.sh", ["--project", "old", "--priority", "5"], {"projects/old/": _DIR, "projects.cfg": _INI_CFG}),
        ("add-project.sh", ["--project", "zed"], {"projects/zed/": _DIR, "projects.cfg": _COLON_CFG}),
    ],
    ids=["remove", "update", "migrate"],
)
def test_a_rewritten_projects_cfg_keeps_its_mode(tmp_path, mode, script, args, files):
    root = tmp_path / "root"
    _seed(root, files)
    (root / "projects.cfg").chmod(mode)

    run = _run(tmp_path, root, script, args)

    assert run.returncode == 0, run.stderr
    assert (root / "projects.cfg").read_text(encoding="utf-8") != files["projects.cfg"]
    assert stat.S_IMODE((root / "projects.cfg").stat().st_mode) == mode


# ---------------------------------------------------------------------------
# 5. The functions directly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call, exit_code",
    [
        (lambda ctx: ops_projects.create_project(ctx, ""), 1),
        (lambda ctx: ops_projects.create_project(ctx, "alpha", max_patch=-1), 1),
        (lambda ctx: ops_projects.create_project(ctx, "alpha", color="#abc"), 1),
        (lambda ctx: ops_projects.create_project(ctx, "alpha", dev_tree=""), 1),
        (lambda ctx: ops_projects.create_project(ctx, "alpha", git_repo=""), 1),
        (lambda ctx: ops_projects.create_project(ctx, "exists"), 2),
        (lambda ctx: ops_projects.create_project(ctx, "alpha", workflow_type="nope"), 1),
        (lambda ctx: ops_projects.add_project(ctx, ""), 1),
        (lambda ctx: ops_projects.add_project(ctx, "missing"), 2),
        (lambda ctx: ops_projects.add_project(ctx, "exists", color="red"), 1),
        (lambda ctx: ops_projects.remove_project(ctx, ""), 1),
    ],
    ids=[
        "create-no-name",
        "create-negative-ceiling",
        "create-short-colour",
        "create-empty-dev-tree",
        "create-empty-git-repo",
        "create-existing-dir",
        "create-unknown-workflow",
        "add-no-name",
        "add-missing-dir",
        "add-bad-colour",
        "remove-no-name",
    ],
)
def test_refusals_carry_the_scripts_exit_codes_and_write_nothing(tmp_path, call, exit_code):
    root = tmp_path / "root"
    _seed(root, {"projects/exists/": _DIR})

    with pytest.raises(ops_projects.ProjectRefusal) as caught:
        call(_ctx(root))

    assert ops_projects.projects_exit_code(caught.value) == exit_code
    assert str(caught.value).startswith("ERROR: ")
    assert not (root / "projects.cfg").exists()
    assert sorted(p.name for p in (root / "projects").iterdir()) == ["exists"]


def test_an_io_failure_exits_1():
    assert ops_projects.projects_exit_code(IoError("disk full")) == 1
    assert ops_projects.projects_exit_code(OpsError("other")) == 1


def test_create_project_reports_what_it_registered(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects.cfg": _INI_NOCOLOR})
    palette = load_default_palette()

    outcome = ops_projects.create_project(_ctx(root), "alpha", priority=0)

    assert outcome.changed and not outcome.dry_run
    assert outcome.priority == "0"
    # a2 (priority 1) holds palette slot 0 and a1 (priority 3) slot 1 implicitly.
    assert outcome.color == palette[2]
    assert f"[project:alpha]\npriority=0\ndashboard_color={palette[2]}\n" in (root / "projects.cfg").read_text(
        encoding="utf-8"
    )
    assert "  + registered in projects.cfg (priority=0, color=" in capsys.readouterr().out


def test_create_project_dry_run_writes_nothing(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    outcome = ops_projects.create_project(_ctx(root), "alpha", dry_run=True, scripts_dir=_SCRIPTS)

    assert outcome.dry_run and not outcome.changed
    assert not (root / "projects").exists() and not (root / "projects.cfg").exists()
    out = capsys.readouterr().out
    assert f"  cp {_SCRIPTS}/../templates/project/release/INTENT-TEMPLATE.md -> {root}/projects/alpha/INTENT.md" in out


def test_add_project_with_an_unchanged_priority_has_nothing_to_do(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/two/README.md": "# two\n", "projects/two/project.cfg": _TWO_CFG, "projects.cfg": _INI_CFG})

    outcome = ops_projects.add_project(_ctx(root), "two", priority=4)

    assert not outcome.changed and outcome.priority == "4"
    assert "  Already registered at priority=4; nothing to do." in capsys.readouterr().out
    assert (root / "projects.cfg").read_text(encoding="utf-8") == _INI_CFG


def test_add_project_refuses_a_registered_project_with_no_priority_line(tmp_path):
    root = tmp_path / "root"
    _seed(root, {"projects/bare/": _DIR, "projects.cfg": "[project:bare]\nenabled=true\n"})

    with pytest.raises(ops_projects.ProjectRefusal) as caught:
        ops_projects.add_project(_ctx(root), "bare", priority=3)

    assert "without a priority line" in str(caught.value)
    assert ops_projects.projects_exit_code(caught.value) == 1


def test_an_unknown_workflow_lists_the_ready_plugins_under_the_kanban_root(tmp_path):
    root = tmp_path / "root"
    _seed(root, _PLUGINS)

    with pytest.raises(ops_projects.ProjectRefusal) as caught:
        ops_projects.create_project(_ctx(root), "alpha", workflow_type="nope")

    assert str(caught.value) == (
        "ERROR: unknown workflow type 'nope'; discovered ready types are: " "broken custom noagents nosh release"
    )


def test_seeded_overwatch_resolve_block_equals_the_bash_seeder_and_no_overwatch_queue(tmp_path):
    seeders = _SCRIPTS / "lib"
    resolve = subprocess.run(
        ["bash", "-c", f'source "{seeders}/overwatch_resolve_seed.sh"; overwatch_resolve_seed_comment_block'],
        capture_output=True,
        text=True,
        env=_env(tmp_path, tmp_path),
        check=True,
        timeout=30,
    ).stdout

    assert resolve == _SEED_FILE.read_text(encoding="utf-8")
    assert resolve.rstrip("\n").endswith("# overwatch_resolve = false")

    root = tmp_path / "root"
    _seed(root, {})
    ops_projects.create_project(_ctx(root), "alpha")
    project = root / "projects" / "alpha"
    # OVERWATCH has no model queue: its firings are the sweep and the
    # on-BLOCK nudge, neither of which reads a queue file.
    assert not (project / "tasks" / "queues" / "overwatch_backlog.md").exists()
    # The template carries the seed block verbatim as the close of [release],
    # so a new project.cfg and an upgraded one say the same thing.
    release = (project / "project.cfg").read_text(encoding="utf-8").split("\n[release]\n", 1)[1].split("\n[", 1)[0]
    assert resolve.rstrip("\n") + "\n" in release


def test_the_bash_resolve_seeder_names_a_missing_seed_file(tmp_path):
    lib = tmp_path / "tree" / "scripts" / "lib"
    lib.mkdir(parents=True)
    shutil.copy(_SCRIPTS / "lib" / "overwatch_resolve_seed.sh", lib)

    run = subprocess.run(
        ["bash", "-c", f'source "{lib}/overwatch_resolve_seed.sh"; overwatch_resolve_seed_comment_block'],
        capture_output=True,
        text=True,
        env=_env(tmp_path, tmp_path),
        timeout=30,
    )

    assert run.returncode == 1
    assert "seed block file not found" in run.stderr and "overwatch_resolve_seed.txt" in run.stderr


def test_the_colon_registry_palette_fallback_follows_the_bash_helper(tmp_path):
    # A colon-legacy registry whose entries follow comment lines: the bash
    # palette-index helper only visits the first len(rows) line numbers, so
    # a project without an explicit colour reads palette slot 0.
    root = tmp_path / "root"
    _seed(root, {"projects.cfg": "# header\n# more\nfirst:1\nsecond:2\n"})
    registry = ops_projects._Registry(root)
    palette = load_default_palette()

    assert registry.format() == "colon-legacy"
    assert registry.color("second") == palette[0]
    assert registry.priority("second") == "2"
    assert registry.next_priority() == 3
    # Effective colours count implicit slots: first holds 0, second holds 1.
    assert registry.next_color() == palette[2]


def test_an_ini_header_with_no_sections_reads_as_ini(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    registry = ops_projects._Registry(root)
    registry.ensure()

    assert registry.format() == "ini"
    assert registry.next_priority() == 1
    assert not registry.has("anything")


@pytest.mark.parametrize("verb", ops_projects.CLI_VERBS)
def test_the_ops_entry_point_routes_registry_verbs_here(tmp_path, verb):
    root = tmp_path / "root"
    _seed(root, {})
    env = _env(tmp_path, root, {"PYTHONPATH": str(_TEAM_DIR)})

    run = subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.ops", verb, f"--kanban-root={root}", "--project="],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(root),
        timeout=60,
    )

    assert run.returncode == 1, run.stdout + run.stderr
    assert "ERROR: project name is required (--project <name>)" in run.stderr


def test_the_cli_shim_refuses_an_unknown_verb(capsys):
    assert ops_projects._cli_main(["nonsense"]) == 1
    assert "VERB must be one of: create_project, add_project, remove_project" in capsys.readouterr().err


def test_the_cli_shim_prints_a_dual_channel_refusal_through_the_emitter(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/old/release-state.md": _RS_ACTIVE, "projects.cfg": _INI_CFG})

    code = ops_projects._cli_main(["remove_project", f"--kanban-root={root}", "--project=old", "--force"])

    assert code == 2
    err = capsys.readouterr().err
    assert parse_error_contract(err)["error"] == "remove_project.active_rc"
    assert os.path.isdir(root / "projects" / "old")


# ---------------------------------------------------------------------------
# 6. The project README: seeded once, never overwritten
# ---------------------------------------------------------------------------

_README_TEMPLATE = _TEAM_DIR / "templates" / "project" / "README-TEMPLATE.md"
_EDITED_README = "# Project: alpha\n\nOur own runners and contracts.\n"


def test_create_project_seeds_the_project_readme_from_the_template(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)

    readme = root / "projects" / "alpha" / "README.md"
    assert readme.read_bytes() == _README_TEMPLATE.read_bytes()
    assert "  + seeded README.md from the project README template" in capsys.readouterr().out


def test_the_create_output_tells_the_operator_to_fill_in_the_project_readme(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)

    lines = capsys.readouterr().out.splitlines()
    steps = lines[lines.index("Next steps:") :]
    assert any(line.strip().startswith("2. Fill in the project README") for line in steps), steps
    assert f"     $EDITOR {root}/projects/alpha/README.md" in steps


_GUIDE_HEADING = "The project README"


def _guide_pointer(root: pathlib.Path) -> str:
    return f'     What each field controls and what to write: {root}/docs/OPERATIONS.md, "{_GUIDE_HEADING}"'


def test_the_readme_guide_the_setup_verbs_point_at_is_a_heading_in_operations_md():
    operations = _TEAM_DIR.parent / "docs" / "OPERATIONS.md"
    headings = [line.rstrip() for line in operations.read_text(encoding="utf-8").splitlines()]
    assert f"## {_GUIDE_HEADING}" in headings


@pytest.mark.parametrize(
    ("files", "script", "pointers"),
    [
        ({}, "create-project.sh", 1),
        ({"projects/zed/": _DIR}, "add-project.sh", 1),
        ({"projects/zed/README.md": "# Project: zed\n\nOur own rules.\n"}, "add-project.sh", 0),
    ],
    ids=["create", "add-seeds-readme", "add-keeps-readme"],
)
def test_the_setup_verbs_point_at_the_readme_guide_only_when_they_seed_a_readme(tmp_path, files, script, pointers):
    root = tmp_path / "root"
    _seed(root, files)

    run = _run(tmp_path, root, script, ["--project", "zed"])

    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines().count(_guide_pointer(root)) == pointers, run.stdout
    assert run.stdout.count("docs/OPERATIONS.md") == pointers


def test_the_create_output_points_at_the_guide_right_after_the_readme_step(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)

    lines = capsys.readouterr().out.splitlines()
    editor = lines.index(f"     $EDITOR {root}/projects/alpha/README.md")
    assert lines[editor + 1] == _guide_pointer(root)
    assert lines[editor + 2].startswith("  3. ")


def _project_section_values(cfg: pathlib.Path) -> dict[str, str]:
    """Active ``key = value`` lines under [project] in *cfg*."""
    values: dict[str, str] = {}
    section = ""
    for line in cfg.read_text(encoding="utf-8").splitlines():
        header = re.match(r"^\s*\[\s*([^\]]+?)\s*\]\s*$", line)
        if header:
            section = header.group(1)
        elif section == "project" and not line.lstrip().startswith(("#", ";")) and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


@pytest.mark.parametrize(
    ("files", "script"),
    [({}, "create-project.sh"), ({"projects/zed/": _DIR}, "add-project.sh")],
    ids=["create", "add-without-project-cfg"],
)
def test_a_new_project_cfg_starts_with_verify_project_true(tmp_path, files, script):
    root = tmp_path / "root"
    _seed(root, files)

    run = _run(tmp_path, root, script, ["--project", "zed"])

    assert run.returncode == 0, run.stderr
    assert _project_section_values(root / "projects" / "zed" / "project.cfg")["verify_project"] == "true"
    assert ("project", "verify_project") in ops_projects.PROJECT_CFG_KEYS


def test_add_project_leaves_an_existing_project_cfg_without_verify_project_unchanged(tmp_path):
    root = tmp_path / "root"
    _seed(root, {"projects/two/": _DIR, "projects/two/project.cfg": _TWO_CFG})

    ops_projects.add_project(_ctx(root), "two", scripts_dir=_SCRIPTS)

    assert (root / "projects" / "two" / "project.cfg").read_text(encoding="utf-8") == _TWO_CFG


@pytest.mark.parametrize(
    ("git_remote", "named"),
    [("upstream", "upstream"), (None, "origin"), ("", "origin")],
    ids=["given", "omitted", "blank"],
)
def test_the_create_output_names_the_remote_the_base_branches_go_to(tmp_path, capsys, git_remote, named):
    root = tmp_path / "root"
    _seed(root, {})

    kwargs = {} if git_remote is None else {"git_remote": git_remote}
    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS, **kwargs)

    lines = capsys.readouterr().out.splitlines()
    steps = lines[lines.index("Next steps:") :]
    step3 = next(line for line in steps if line.strip().startswith("3. "))
    assert step3 == f"  3. Push the chain's base branches to {named} (run once, before first release):"
    assert steps[steps.index(step3) + 1] == "     init-project-git-repo.sh --project alpha"


@pytest.mark.parametrize(
    ("kwargs", "edit_step"),
    [
        ({}, "  1. Edit project.cfg to set dev_tree_path and git_repo_url:"),
        ({"dev_tree": "/srv/alpha"}, "  1. Edit project.cfg to set git_repo_url:"),
        ({"git_repo": "git@example.com:org/alpha.git"}, "  1. Edit project.cfg to set dev_tree_path:"),
        ({"dev_tree": "/srv/alpha", "git_repo": "git@example.com:org/alpha.git"}, None),
    ],
    ids=["neither", "dev-tree-only", "git-repo-only", "both"],
)
def test_the_create_output_asks_only_for_the_location_values_not_given(tmp_path, capsys, kwargs, edit_step):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS, **kwargs)

    lines = capsys.readouterr().out.splitlines()
    steps = lines[lines.index("Next steps:") :]
    numbered = [line for line in steps if re.match(r"  \d+\. ", line)]
    assert [line.split(".", 1)[0].strip() for line in numbered] == [str(n) for n in range(1, len(numbered) + 1)]
    if edit_step is None:
        assert not any("Edit project.cfg" in line for line in steps), steps
        assert numbered[0].startswith("  1. Fill in the project README"), steps
    else:
        assert steps[1] == edit_step, steps
        assert steps[2] == f"     $EDITOR {root}/projects/alpha/project.cfg", steps


def _next_steps_from_template(tmp_path, capsys, monkeypatch, edits: dict[str, str], **kwargs) -> list[str]:
    """Create ``alpha`` from a copy of the project.cfg template with *edits* applied; its Next steps lines.

    Each key of *edits* is an active template line, replaced by its value.
    """
    text = ops_projects.PROJECT_CFG_TEMPLATE.read_text(encoding="utf-8")
    for line, replacement in edits.items():
        assert f"\n{line}\n" in text, line
        text = text.replace(f"\n{line}\n", f"\n{replacement}\n")
    template = tmp_path / "project.cfg_example"
    template.write_text(text, encoding="utf-8")
    render = ops_projects.render_project_cfg
    monkeypatch.setattr(ops_projects, "render_project_cfg", lambda **kw: render(**kw, template=template))
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS, **kwargs)

    lines = capsys.readouterr().out.splitlines()
    return lines[lines.index("Next steps:") :]


@pytest.mark.parametrize(
    ("dev_tree", "command"),
    [
        ("/srv/checkouts/alpha", "     git -C /srv/checkouts/alpha branch ai_main"),
        (None, "     cd into the dev_tree_path set in step 1, then: git branch ai_main"),
    ],
    ids=["dev-tree-given", "dev-tree-empty"],
)
@pytest.mark.parametrize("value", ["false", '"false"'], ids=["bare", "quoted"])
def test_a_local_only_project_is_told_to_create_its_base_branch_locally_not_to_push(
    tmp_path, capsys, monkeypatch, value, dev_tree, command
):
    kwargs = {} if dev_tree is None else {"dev_tree": dev_tree}
    edits = {"push_to_remote = true": f"push_to_remote = {value}"}

    steps = _next_steps_from_template(tmp_path, capsys, monkeypatch, edits, **kwargs)

    assert not any("init-project-git-repo.sh" in line or "Push the chain" in line for line in steps), steps
    step3 = steps.index("  3. Create the chain's base branch ai_main in the dev tree (run once, before first")
    assert steps[step3 + 1 : step3 + 3] == ["     release; push_to_remote = false, so nothing is pushed):", command]
    assert steps[step3 + 3].startswith("  4. ")


def test_a_local_only_project_names_the_base_branch_its_own_prefix_forms(tmp_path, capsys, monkeypatch):
    edits = {"push_to_remote = true": "push_to_remote = false", "branch_prefix = ai_": "branch_prefix ="}

    steps = _next_steps_from_template(tmp_path, capsys, monkeypatch, edits, dev_tree="/srv/alpha")

    assert "  3. Create the chain's base branch main in the dev tree (run once, before first" in steps
    assert "     git -C /srv/alpha branch main" in steps


@pytest.mark.parametrize("value", ["true", "", "yes"], ids=["true", "blank", "other"])
def test_a_project_that_pushes_still_gets_the_init_script_push_step(tmp_path, capsys, monkeypatch, value):
    edits = {"push_to_remote = true": f"push_to_remote = {value}".rstrip()}

    steps = _next_steps_from_template(tmp_path, capsys, monkeypatch, edits)

    step3 = steps.index("  3. Push the chain's base branches to origin (run once, before first release):")
    assert steps[step3 + 1] == "     init-project-git-repo.sh --project alpha"
    assert not any("git branch" in line for line in steps), steps


def test_create_project_dry_run_lists_the_readme_copy_and_writes_none(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", dry_run=True, scripts_dir=_SCRIPTS)

    assert not (root / "projects").exists()
    out = capsys.readouterr().out
    assert f"  cp {_SCRIPTS}/../templates/project/README-TEMPLATE.md -> {root}/projects/alpha/README.md" in out
    assert (
        f"  cp {_SCRIPTS}/../templates/project/README-TEMPLATE.md -> {root}/projects/alpha/"
        f"{ops_projects.PROJECT_README_SNAPSHOT}"
    ) in out


@pytest.mark.parametrize("workflow_type", [None, "document"], ids=["default", "document"])
def test_create_project_stores_a_byte_copy_of_the_readme_template_as_the_snapshot(tmp_path, workflow_type):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", workflow_type=workflow_type, scripts_dir=_SCRIPTS)

    project = root / "projects" / "alpha"
    snapshot = project / ".readme-template.md"
    assert ops_projects.PROJECT_README_SNAPSHOT == snapshot.name
    assert snapshot.read_bytes() == _README_TEMPLATE.read_bytes()
    assert snapshot.read_bytes() == (project / "README.md").read_bytes()


def test_a_missing_readme_template_warns_and_create_writes_no_readme_and_no_snapshot(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, _PLUGINS)
    install = tmp_path / "no-readme-template-install"
    bare_scripts = install / "scripts"
    bare_scripts.mkdir(parents=True)
    shutil.copytree(_TEAM_DIR / "templates" / "project" / "release", install / "templates" / "project" / "release")

    outcome = ops_projects.create_project(_ctx(root), "alpha", scripts_dir=bare_scripts)

    project = root / "projects" / "alpha"
    assert outcome.changed
    assert (project / "INTENT.md").is_file()
    assert not (project / "README.md").exists()
    assert not (project / ".readme-template.md").exists()
    assert "[project:alpha]" in (root / "projects.cfg").read_text(encoding="utf-8")
    err = capsys.readouterr().err
    assert f"WARNING: project README template not found: {bare_scripts}/../templates/project/README-TEMPLATE.md" in err


@pytest.mark.parametrize("registry", [None, _INI_CFG], ids=["unregistered", "registered"])
def test_add_project_seeds_a_missing_project_readme(tmp_path, capsys, registry):
    root = tmp_path / "root"
    files = {"projects/two/": _DIR}
    if registry is not None:
        files["projects.cfg"] = registry
    _seed(root, files)

    outcome = ops_projects.add_project(_ctx(root), "two", scripts_dir=_SCRIPTS)

    readme = root / "projects" / "two" / "README.md"
    assert outcome.changed
    assert readme.read_bytes() == _README_TEMPLATE.read_bytes()
    out = capsys.readouterr().out
    assert "  + seeded README.md from the project README template; fill in this project's rules:" in out
    assert f"     $EDITOR {readme}" in out
    assert "[project:two]" in (root / "projects.cfg").read_text(encoding="utf-8")


@pytest.mark.parametrize("registry", [None, _INI_CFG], ids=["unregistered", "registered"])
def test_add_project_leaves_an_existing_project_readme_byte_unchanged(tmp_path, capsys, registry):
    root = tmp_path / "root"
    files = {"projects/two/README.md": _EDITED_README}
    if registry is not None:
        files["projects.cfg"] = registry
    _seed(root, files)
    readme = root / "projects" / "two" / "README.md"
    mtime = readme.stat().st_mtime_ns

    ops_projects.add_project(_ctx(root), "two", scripts_dir=_SCRIPTS)

    assert readme.read_text(encoding="utf-8") == _EDITED_README
    assert readme.stat().st_mtime_ns == mtime
    assert "README" not in capsys.readouterr().out


@pytest.mark.parametrize("registry", [None, _INI_CFG], ids=["unregistered", "registered"])
def test_add_project_stores_the_readme_template_snapshot_beside_a_readme_it_seeds(tmp_path, registry):
    """Like create_project, add_project keeps a byte copy of the template it
    seeded the README from, so the template refresh can report a later
    template change for this project."""
    root = tmp_path / "root"
    files = {"projects/two/": _DIR}
    if registry is not None:
        files["projects.cfg"] = registry
    _seed(root, files)

    ops_projects.add_project(_ctx(root), "two", scripts_dir=_SCRIPTS)

    project = root / "projects" / "two"
    snapshot = project / ops_projects.PROJECT_README_SNAPSHOT
    assert snapshot.read_bytes() == _README_TEMPLATE.read_bytes()
    assert snapshot.read_bytes() == (project / "README.md").read_bytes()


def test_add_project_writes_no_snapshot_when_the_readme_exists(tmp_path):
    root = tmp_path / "root"
    _seed(root, {"projects/two/README.md": _EDITED_README})

    ops_projects.add_project(_ctx(root), "two", scripts_dir=_SCRIPTS)

    assert not (root / "projects" / "two" / ops_projects.PROJECT_README_SNAPSHOT).exists()


def test_add_project_dry_run_writes_no_snapshot(tmp_path):
    root = tmp_path / "root"
    _seed(root, {"projects/two/": _DIR})

    ops_projects.add_project(_ctx(root), "two", dry_run=True, scripts_dir=_SCRIPTS)

    assert not (root / "projects" / "two" / ops_projects.PROJECT_README_SNAPSHOT).exists()


def test_add_project_dry_run_reports_the_readme_seed_and_writes_none(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/two/": _DIR})

    outcome = ops_projects.add_project(_ctx(root), "two", dry_run=True, scripts_dir=_SCRIPTS)

    assert outcome.dry_run and not outcome.changed
    assert not (root / "projects" / "two" / "README.md").exists()
    assert "  Will seed README.md from the project README template (none present)" in capsys.readouterr().out


def test_an_edited_readme_survives_a_second_create_an_add_and_a_refresh(tmp_path):
    from pgai_agent_kanban.ops import seeded_templates

    root = tmp_path / "root"
    _seed(root, {})
    ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)
    readme = root / "projects" / "alpha" / "README.md"
    readme.write_text(_EDITED_README, encoding="utf-8")

    with pytest.raises(ops_projects.ProjectRefusal):
        ops_projects.create_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)
    assert readme.read_text(encoding="utf-8") == _EDITED_README

    ops_projects.add_project(_ctx(root), "alpha", scripts_dir=_SCRIPTS)
    ops_projects.add_project(_ctx(root), "alpha", priority=5, scripts_dir=_SCRIPTS)
    assert readme.read_text(encoding="utf-8") == _EDITED_README

    seeded_templates.refresh_seeded_templates(root, scripts_dir=_SCRIPTS)
    assert readme.read_text(encoding="utf-8") == _EDITED_README
    assert not list(readme.parent.glob("README.md.*"))


def test_a_missing_readme_template_warns_and_the_project_is_still_added(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/two/": _DIR})
    bare_scripts = tmp_path / "bare-install" / "scripts"
    bare_scripts.mkdir(parents=True)

    outcome = ops_projects.add_project(_ctx(root), "two", scripts_dir=bare_scripts)

    assert outcome.changed
    assert not (root / "projects" / "two" / "README.md").exists()
    assert "[project:two]" in (root / "projects.cfg").read_text(encoding="utf-8")
    err = capsys.readouterr().err
    assert f"WARNING: project README template not found: {bare_scripts}/../templates/project/README-TEMPLATE.md" in err


# ---------------------------------------------------------------------------
# 7. A priority that is not a whole number is refused and writes nothing
# ---------------------------------------------------------------------------

_INJECTED_PRIORITY = "2\n[project:injected]\npriority=1"


@pytest.mark.parametrize(
    ("script", "args", "files", "error_key"),
    [
        (
            "create-project.sh",
            ["--project", "fresh", "--priority", _INJECTED_PRIORITY],
            {"projects.cfg": _INI_CFG},
            "create_project.priority_invalid",
        ),
        (
            "add-project.sh",
            ["--project", "two", "--priority", _INJECTED_PRIORITY],
            {"projects/two/": _DIR, "projects.cfg": _INI_CFG},
            "add_project.priority_invalid",
        ),
        (
            "add-project.sh",
            ["--project", "newone", "--priority", "high"],
            {"projects/newone/": _DIR, "projects.cfg": _INI_CFG},
            "add_project.priority_invalid",
        ),
    ],
    ids=["create-newline", "add-newline", "add-word"],
)
def test_cli_refuses_a_priority_that_is_not_a_whole_number(tmp_path, script, args, files, error_key):
    root = tmp_path / "root"
    _seed(root, files)
    before = _tree(root)

    run = _run(tmp_path, root, script, args)

    assert run.returncode == 1, _outcome(run, root)
    assert f"error:   {error_key}" in run.stderr, run.stderr
    assert "remedy:" in run.stderr and "--priority 2" in run.stderr, run.stderr
    assert _tree(root) == before, "a refused priority must write nothing"
    assert "[project:injected]" not in (root / "projects.cfg").read_text(encoding="utf-8")


def test_functions_refuse_a_priority_with_a_newline_before_touching_the_root(tmp_path):
    root = tmp_path / "root"
    _seed(root, {"projects/exists/": _DIR})

    for call, verb in (
        (lambda: ops_projects.create_project(_ctx(root), "fresh", priority=_INJECTED_PRIORITY), "create_project"),
        (lambda: ops_projects.add_project(_ctx(root), "exists", priority=_INJECTED_PRIORITY), "add_project"),
    ):
        with pytest.raises(ops_projects.ProjectValueRefused) as caught:
            call()
        assert caught.value.field == "priority"
        assert caught.value.contract["error"] == f"{verb}.priority_invalid"
        assert ops_projects.projects_exit_code(caught.value) == 1

    assert not (root / "projects.cfg").exists()
    assert sorted(p.name for p in (root / "projects").iterdir()) == ["exists"]


def test_an_integer_priority_is_still_accepted(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {"projects/exists/": _DIR})

    outcome = ops_projects.add_project(_ctx(root), "exists", priority=-3)

    assert outcome.priority == "-3"


# ---------------------------------------------------------------------------
# 8. The deep-verify hook example: the chapter's worked hook, seeded as an example
# ---------------------------------------------------------------------------

_HOOK_EXAMPLE_TEMPLATE = _TEAM_DIR / "templates" / "project" / "hooks" / "deep-verify.sh.example"
_OPERATIONS_MD = _TEAM_DIR.parent / "docs" / "OPERATIONS.md"

# The imaginary project the worked hook checks: `make install` copies the
# acme tool under PREFIX; `acme convert FILE` upper-cases FILE.
_ACME_MAKEFILE = "install:\n\tmkdir -p $(PREFIX)/bin\n\tcp acme $(PREFIX)/bin/acme\n\tchmod +x $(PREFIX)/bin/acme\n"
_ACME_TOOL = (
    '#!/bin/sh\ncase "$1" in\n--version) echo "acme 1.0" ;;\nconvert) tr a-z A-Z <"$2" ;;\n*) exit 2 ;;\nesac\n'
)
_ACME_FILES = {
    "Makefile": _ACME_MAKEFILE,
    "acme": _ACME_TOOL,
    "samples/input.txt": "hello\n",
    "samples/expected.txt": "HELLO\n",
}
# One seeded failure per check the worked hook runs: the file it overrides.
_ACME_SEEDED_FAILURES = {
    "clean-install": {"Makefile": "install:\n\tfalse\n"},
    "version": {"acme": _ACME_TOOL.replace('echo "acme 1.0"', "exit 3")},
    "sample-run": {"samples/expected.txt": "GOODBYE\n"},
}


def _worked_hook_from_the_chapter() -> str:
    """The first ```bash block under "### Writing one" in docs/OPERATIONS.md, with its final newline."""
    text = _OPERATIONS_MD.read_text(encoding="utf-8")
    section = re.search(r"^###\s+Writing one\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    assert section, f'{_OPERATIONS_MD} has no "### Writing one" section'
    block = re.search(r"^```bash[ \t]*\n(.*?)^```[ \t]*$", section.group(1), re.M | re.S)
    assert block, f'{_OPERATIONS_MD} "### Writing one" holds no ```bash block'
    return block.group(1)


def _acme_tree(tmp_path: pathlib.Path, overrides: dict[str, str]) -> pathlib.Path:
    """A one-commit git tree of the imaginary acme project, with *overrides* applied."""
    for binary in ("git", "make", "tar"):
        require_binary(binary, label="deep-verify-hook-example")
    tree = tmp_path / "acme"
    for rel, content in {**_ACME_FILES, **overrides}.items():
        path = tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (tree / "acme").chmod(0o755)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "GIT_AUTHOR_NAME": "Test Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Test Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
    )
    for argv in (["git", "init", "--quiet"], ["git", "add", "-A"], ["git", "commit", "--quiet", "-m", "seed"]):
        subprocess.run(argv, cwd=str(tree), env=env, check=True)
    return tree


def _run_hook_example(tmp_path: pathlib.Path, tree: pathlib.Path) -> subprocess.CompletedProcess:
    logs = tmp_path / "run-logs"
    logs.mkdir()
    return subprocess.run(
        ["bash", str(_HOOK_EXAMPLE_TEMPLATE)],
        cwd=str(tree),
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PGAI_DEEP_VERIFY_LOG_DIR": str(logs)}),
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def _fail_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]


def test_the_hook_example_template_is_the_worked_hook_in_the_operations_chapter():
    assert _HOOK_EXAMPLE_TEMPLATE.read_text(encoding="utf-8") == _worked_hook_from_the_chapter(), (
        f"{_HOOK_EXAMPLE_TEMPLATE} and the worked hook in {_OPERATIONS_MD} \"Writing one\" must be the same "
        "text; change both together"
    )


def test_the_hook_example_template_passes_bash_syntax_check():
    run = subprocess.run(["bash", "-n", str(_HOOK_EXAMPLE_TEMPLATE)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


def test_the_hook_example_on_a_clean_tree_prints_no_fail_line_and_exits_zero(tmp_path):
    run = _run_hook_example(tmp_path, _acme_tree(tmp_path, {}))

    assert run.returncode == 0, run.stdout + run.stderr
    assert _fail_lines(run.stdout) == []


@pytest.mark.parametrize("check", sorted(_ACME_SEEDED_FAILURES))
def test_the_hook_example_prints_exactly_one_fail_line_for_one_seeded_failure(tmp_path, check):
    run = _run_hook_example(tmp_path, _acme_tree(tmp_path, _ACME_SEEDED_FAILURES[check]))

    assert run.returncode == 1, run.stdout + run.stderr
    lines = _fail_lines(run.stdout)
    assert len(lines) == 1, run.stdout
    name, reason, log = (part.strip() for part in lines[0].removeprefix("DEEP-VERIFY-FAIL ").split("::"))
    assert name == check
    assert reason
    assert pathlib.Path(log).is_file(), log


@pytest.mark.parametrize("workflow_type", [None, "document"], ids=["default", "document"])
def test_create_project_seeds_the_hook_example_as_a_copy_that_is_not_executable(tmp_path, capsys, workflow_type):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", workflow_type=workflow_type, scripts_dir=_SCRIPTS)

    hooks = root / "projects" / "alpha" / "hooks"
    seeded = hooks / "deep-verify.sh.example"
    assert ops_projects.DEEP_VERIFY_HOOK_EXAMPLE == "hooks/deep-verify.sh.example"
    assert seeded.read_bytes() == _HOOK_EXAMPLE_TEMPLATE.read_bytes()
    assert not seeded.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    assert sorted(p.name for p in hooks.iterdir()) == ["deep-verify.sh.example"], "no runnable hook is seeded"
    assert "  + seeded hooks/deep-verify.sh.example (an example; it never runs)" in capsys.readouterr().out


def test_create_project_dry_run_lists_the_hook_example_copy_and_writes_none(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, {})

    ops_projects.create_project(_ctx(root), "alpha", dry_run=True, scripts_dir=_SCRIPTS)

    assert not (root / "projects").exists()
    assert (
        f"  cp {_SCRIPTS}/../templates/project/hooks/deep-verify.sh.example -> "
        f"{root}/projects/alpha/hooks/deep-verify.sh.example"
    ) in capsys.readouterr().out


def test_a_missing_hook_example_template_warns_and_the_project_is_still_created(tmp_path, capsys):
    root = tmp_path / "root"
    _seed(root, _PLUGINS)
    install = tmp_path / "no-hook-template-install"
    bare_scripts = install / "scripts"
    bare_scripts.mkdir(parents=True)
    shutil.copytree(_TEAM_DIR / "templates" / "project" / "release", install / "templates" / "project" / "release")

    outcome = ops_projects.create_project(_ctx(root), "alpha", scripts_dir=bare_scripts)

    project = root / "projects" / "alpha"
    assert outcome.changed
    assert (project / "INTENT.md").is_file()
    assert not (project / "hooks").exists()
    assert "[project:alpha]" in (root / "projects.cfg").read_text(encoding="utf-8")
    err = capsys.readouterr().err
    assert (
        f"WARNING: deep-verify hook example template not found: "
        f"{bare_scripts}/../templates/project/hooks/deep-verify.sh.example"
    ) in err
