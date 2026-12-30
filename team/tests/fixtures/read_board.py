"""A kanban root on which every GET route of the operator API finds something to read, and a request for each route."""

from __future__ import annotations

import pathlib
import re

from fastapi.testclient import TestClient

from tests.fixtures.golden_board import seed_board_content, task_ids_by_state
from tests.fixtures.two_project import PROJECT_A, build_two_project_root

TASKS = task_ids_by_state()
#: A bug of the board whose file holds a byte that is not UTF-8.
STRAY_BYTE_BUG = "BUG-0042-stray-byte"
TRACE = "20260101T120000-CODER-20260101-005-golden-done"

#: The value a GET request gives each parameter its route requires, by parameter name.
REQUIRED_VALUES = {
    "project": PROJECT_A,
    "name": PROJECT_A,
    "key": TASKS["WORKING"],
    "symbol": "helper",
    "path": "tool.py",
    "trace_id": TRACE,
}
#: The requests of a GET route whose required values alone do not show all it does.
GET_VARIANTS: dict[str, list[dict]] = {
    "/show": [{"key": key} for key in (TASKS["WORKING"], STRAY_BYTE_BUG)],
    "/test-report": [{"key": "v9.9.9"}],
    "/metrics": [
        {},
        {"project": PROJECT_A, "per_agent": "true"},
        {"project": PROJECT_A, "format": "json"},
    ],
    "/costs": [{"project": PROJECT_A}, {"project": PROJECT_A, "format": "json"}],
    "/dashboard/{pane}": [
        {"pane": "input", "column_type": "requirements"},
        {"pane": "queue", "column_type": "coder"},
        *({"pane": pane, "project": PROJECT_A} for pane in ("metrics", "attention", "header", "status-window")),
    ],
    "/verdicts": [{}, {"project": PROJECT_A, "details": "true"}],
    "/show-queues": [{"project": PROJECT_A}, {"details": "true"}],
    "/verify-rc-state": [{"verbose": "true"}],
    "/logs/{kind}": [
        {"kind": "wake", "agent": "coder"},
        {"kind": "cm"},
        {"kind": "agent", "project": PROJECT_A, "agent": "coder"},
        {"kind": "debug", "project": PROJECT_A, "agent": "coder"},
        {"kind": "overwatch", "project": "global"},
        {"kind": "api-server"},
    ],
    "/projects/{name}/codegraph/search": [{"q": "helper"}],
    "/projects/{name}/codegraph/pack": [{"symbol": "helper"}],
    "/projects/{name}/codegraph/docs-for": [{"unresolved": "true"}],
}


def build_read_board(parent: pathlib.Path, dev_tree: pathlib.Path) -> pathlib.Path:
    """A kanban root on which the GET routes find something to read: tasks, bugs, logs, a trace, a dev tree.

    It holds no scripts; a test links the real ones in or puts shims there.
    """
    root = build_two_project_root(parent)
    project = seed_board_content(root, PROJECT_A, with_queues=True)
    cfg = project / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("/dev/null", str(dev_tree)),
        encoding="utf-8",
    )
    with cfg.open("a", encoding="utf-8") as text:
        text.write("\n[release]\nship_posture = matrix\n")
    files = {
        project / "tasks" / TASKS["WORKING"] / "README.md": b"# The task\n",
        project / "bugs" / f"{STRAY_BYTE_BUG}.md": b"# Stray byte\n\n## Status\nopen\n\nbefore \xff after\n",
        project / "logs/training/coder" / f"{TRACE}.md": b"# A trace\n",
        project / "logs/debug/coder.log": b"debug line\n",
        root / "logs/cron-coder.log": b"wake line\n",
        root / "logs/cron-cm.log": b"cm line\n",
        root / "logs/cron-overwatch-sweep.log": b"sweep line\n",
        root / "logs/agents" / f"coder-batch-20260101-120000-{PROJECT_A}.log": b"batch line\n",
        root / "temp/api/api-server.log": b"server line\n",
    }
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


def get_requests(client: TestClient) -> list[tuple[str, dict]]:
    """At least one request, as URL and query, for every GET route the server registers."""
    requests = []
    for route, methods in client.app.openapi()["paths"].items():
        if "get" not in methods:
            continue
        declared = methods["get"].get("parameters", [])
        required = {p["name"]: REQUIRED_VALUES.get(p["name"], "") for p in declared if p.get("required")}
        for variant in GET_VARIANTS.get(route, [{}]):
            query = required | variant
            in_path = re.findall(r"{(\w+)}", route)
            requests.append((route.format(**{name: query.pop(name) for name in in_path}), query))
    return requests
