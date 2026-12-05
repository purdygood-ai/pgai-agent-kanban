"""
test_projects.py — Tests for GET /projects/{name} metadata card endpoint.

Acceptance criteria verified:
  1. GET /projects/<fixture> returns 200 with every required field present.
  2. last_released in the response equals the value read by
     pgai_agent_kanban.board.get_last_released_for_project (behavioral cross-check:
     the endpoint and the helper use the same source).
  3. queue_counts includes all five agent roles with {open, working, done}
     counts matching the fixture.
  4. GET /projects/does-not-exist returns 404 with the name echoed in the body.
  5. active_rc is null (JSON null) when release-state.md has "Active RC = none".
  6. branch_prefix reads the same for ``ai_``, a quoted ``"ai_"`` and an empty
     prefix (``test_branch_prefix_spellings``).
  7. halt / halt_text equal ``dashboard.halt_state.halt_flag_and_text``: a
     kanban-wide HALT halts, a project HALT-AFTER drains without halting.
     A kanban-wide HALT-AFTER drains a project with no sentinel of its own
     and no kanban-wide HALT (``effective_halt_flag_and_text``), and on the
     golden board halt / halt_text are what GET /dashboard/header draws.
  8. A colourless project's colour is the same on GET /board, GET
     /projects/{name} and the dashboard's registry reader, and both routers
     bind one colour function; queue_counts is
     ``dashboard.task_counts.agent_queue_counts``.

Test structure:
  - ``TestProjectMetadataEndpoint`` — acceptance-criteria tests.
  - Fixtures are materialised under pytest's tmp_path (no live kanban state).
  - No shell-outs, except the dashboard-header comparison, which runs
    show-header.sh on a throwaway golden board; all state is file-based.
"""

from __future__ import annotations

import pathlib
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.board import get_last_released_for_project
from tests.fixtures.golden_board import PROJECT_NAME as GOLDEN_PROJECT
from tests.fixtures.halt_header import (
    HEADER_HALT_CASES,
    build_halt_board,
    header_halt_pair,
    write_sentinels,
)
from tests.fixtures.route_cli_parity import build_api_client

# ---------------------------------------------------------------------------
# Fixture constants
# ---------------------------------------------------------------------------

_PROJECT_NAME = "meta-test-project"
_PROJECT_COLOR = "#639922"
_PROJECT_PRIORITY = 5

_ACTIVE_RC_VERSION = "v1.6.0"
_LAST_RELEASED_VERSION = "v1.5.0"

# Task IDs designed to exercise all three queue-count buckets.
_WORKING_TASK = "CODER-20260707-001-working"
_DONE_TASK_1 = "CODER-20260707-002-done"
_DONE_TASK_2 = "PM-20260707-003-done"
_WONT_DO_TASK = "WRITER-20260707-004-wontdo"
_OPEN_TASK_1 = "CODER-20260707-005-open"
_OPEN_TASK_2 = "TESTER-20260707-006-open"
_BLOCKED_TASK = "CODER-20260707-007-blocked"


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    """Write text to path, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _materialise_project_fixture(root: pathlib.Path) -> None:
    """Materialise a single-project kanban root under *root*.

    The project ``meta-test-project`` is configured with:
      - project.cfg: workflow_type=release, branch_prefix=ai_,
                     dev_tree_path, git_repo_url, version ceilings.
      - projects.cfg: priority=5, color=#639922.
      - release-state.md: Active RC = v1.6.0, Last Released = v1.5.0.
      - CODER queue: 1 working, 2 done (including 1 wont-do), 2 open, 1 blocked.
      - PM queue: 1 done.
      - Other agent queues: empty.
    """
    # projects.cfg
    _write(
        root / "projects.cfg",
        f"[project:{_PROJECT_NAME}]\n"
        f"priority={_PROJECT_PRIORITY}\n"
        f"dashboard_color={_PROJECT_COLOR}\n"
        f"dashboard_max_rows=20\n",
    )

    project_dir = root / "projects" / _PROJECT_NAME

    # project.cfg
    _write(
        project_dir / "project.cfg",
        f"[project]\n"
        f"project_name = {_PROJECT_NAME}\n"
        f"dev_tree_path = /tmp/fake-dev-tree\n"
        f"git_repo_url = git@github.com:example/meta-test.git\n"
        f"workflow_type = release\n"
        f"branch_prefix = ai_\n"
        f"\n"
        f"[versioning]\n"
        f"max_major = 0\n"
        f"max_minor = 13\n"
        f"max_patch = 21\n",
    )

    # release-state.md
    _write(
        project_dir / "release-state.md",
        f"# Release State\n\n"
        f"## Active RC\n{_ACTIVE_RC_VERSION}\n\n"
        f"## Last Released\n{_LAST_RELEASED_VERSION}\n\n"
        f"## State\nWORKING\n",
    )

    # CODER backlog: 1 working, 2 done, 1 wont-do (counted as done), 2 open, 1 blocked
    coder_backlog = (
        "# CODER Backlog\n\n"
        f"- [A] {_WORKING_TASK}\n"
        f"- [X] {_DONE_TASK_1}\n"
        f"- [ ] {_OPEN_TASK_1}\n"
        f"- [B] {_BLOCKED_TASK}\n"
        f"- [ ] {_OPEN_TASK_2}\n"
    )
    _write(project_dir / "tasks" / "queues" / "coder_backlog.md", coder_backlog)

    # Task status.md files for CODER tasks (confirms state override from status.md)
    _write(
        project_dir / "tasks" / _WORKING_TASK / "status.md",
        f"# Status\n\n## Task\n{_WORKING_TASK}\n\n## State\nWORKING\n",
    )
    _write(
        project_dir / "tasks" / _DONE_TASK_1 / "status.md",
        f"# Status\n\n## Task\n{_DONE_TASK_1}\n\n## State\nDONE\n",
    )
    _write(
        project_dir / "tasks" / _BLOCKED_TASK / "status.md",
        f"# Status\n\n## Task\n{_BLOCKED_TASK}\n\n## State\nBLOCKED\n",
    )
    # _OPEN_TASK_1, _OPEN_TASK_2: no status.md — falls back to queue marker.

    # PM backlog: 1 done task (_DONE_TASK_2)
    pm_backlog = "# PM Backlog\n\n" f"- [X] {_DONE_TASK_2}\n"
    _write(project_dir / "tasks" / "queues" / "pm_backlog.md", pm_backlog)
    _write(
        project_dir / "tasks" / _DONE_TASK_2 / "status.md",
        f"# Status\n\n## Task\n{_DONE_TASK_2}\n\n## State\nDONE\n",
    )

    # WRITER backlog: 1 wont-do task
    writer_backlog = "# WRITER Backlog\n\n" f"- [X] {_WONT_DO_TASK}\n"
    _write(project_dir / "tasks" / "queues" / "writer_backlog.md", writer_backlog)
    _write(
        project_dir / "tasks" / _WONT_DO_TASK / "status.md",
        f"# Status\n\n## Task\n{_WONT_DO_TASK}\n\n## State\nWONT-DO\n",
    )

    # Empty queues for tester and cm.
    for agent in ("tester", "cm"):
        _write(
            project_dir / "tasks" / "queues" / f"{agent}_backlog.md",
            f"# {agent.upper()} Backlog\n\n",
        )


# ---------------------------------------------------------------------------
# pytest fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def project_fixture_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """Materialise the single-project fixture root under tmp_path."""
    root = tmp_path / "meta_test_root"
    _materialise_project_fixture(root)
    return root


@pytest.fixture
def meta_client(
    project_fixture_root: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    """Create a TestClient bound to the single-project fixture root."""
    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(project_fixture_root))
    monkeypatch.setenv("KANBAN_ROOT", str(project_fixture_root))

    cfg = ApiConfig(
        host="127.0.0.1",
        port=0,
        kanban_root=project_fixture_root,
    )
    app = create_app(cfg=cfg)
    with TestClient(app, raise_server_exceptions=True) as client:
        yield client


# ---------------------------------------------------------------------------
# TestProjectMetadataEndpoint
# ---------------------------------------------------------------------------


class TestProjectMetadataEndpoint:
    """Acceptance-criteria tests for GET /projects/{name}."""

    # -----------------------------------------------------------------------
    # AC1: 200 with all required fields present
    # -----------------------------------------------------------------------

    def test_returns_200_for_known_project(self, meta_client: TestClient) -> None:
        """GET /projects/<fixture> returns 200."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"

    def test_all_required_fields_present(self, meta_client: TestClient) -> None:
        """Response carries every Goal-2 field."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        assert resp.status_code == 200
        body = resp.json()

        required_top = {
            "name",
            "workflow_type",
            "branch_prefix",
            "dev_tree_path",
            "git_repo",
            "priority",
            "color",
            "ceilings",
            "last_released",
            "active_rc",
            "halt",
            "queue_counts",
        }
        missing = required_top - set(body.keys())
        assert not missing, f"Response missing top-level fields: {missing}"

        # ceilings sub-fields
        ceilings = body["ceilings"]
        required_ceilings = {"max_major", "max_minor", "max_patch"}
        missing_ceilings = required_ceilings - set(ceilings.keys())
        assert not missing_ceilings, f"ceilings missing: {missing_ceilings}"

        # queue_counts sub-fields
        queue_counts = body["queue_counts"]
        required_agents = {"PM", "CODER", "WRITER", "TESTER", "CM"}
        missing_agents = required_agents - set(queue_counts.keys())
        assert not missing_agents, f"queue_counts missing agents: {missing_agents}"

        # Each agent bucket must have open/working/done
        for agent, counts in queue_counts.items():
            required_buckets = {"open", "working", "done"}
            missing_buckets = required_buckets - set(counts.keys())
            assert not missing_buckets, f"queue_counts[{agent!r}] missing buckets: {missing_buckets}"

    def test_field_values_match_fixture(self, meta_client: TestClient) -> None:
        """Field values match the fixture configuration."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        assert resp.status_code == 200
        body = resp.json()

        assert body["name"] == _PROJECT_NAME
        assert body["workflow_type"] == "release"
        assert body["branch_prefix"] == "ai_"
        assert body["dev_tree_path"] == "/tmp/fake-dev-tree"
        assert body["git_repo"] == "git@github.com:example/meta-test.git"
        assert body["priority"] == _PROJECT_PRIORITY
        assert body["color"] == _PROJECT_COLOR

    def test_ceilings_match_fixture(self, meta_client: TestClient) -> None:
        """Version ceiling values match project.cfg [versioning]."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()
        ceilings = body["ceilings"]

        assert ceilings["max_major"] == 0
        assert ceilings["max_minor"] == 13
        assert ceilings["max_patch"] == 21

    # -----------------------------------------------------------------------
    # AC2: last_released cross-check against the pgai_agent_kanban.board helper
    # -----------------------------------------------------------------------

    def test_last_released_matches_classifier_helper(
        self,
        meta_client: TestClient,
        project_fixture_root: pathlib.Path,
    ) -> None:
        """last_released equals the value pgai_agent_kanban.board.get_last_released_for_project returns.

        This is the behavioral cross-check: the endpoint and the helper share the
        same resolution path (release-state.md ## Last Released), so they must
        always agree.
        """
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        assert resp.status_code == 200
        body = resp.json()

        project_dir = project_fixture_root / "projects" / _PROJECT_NAME
        helper_value = get_last_released_for_project(project_dir)
        # Helper returns "" for sentinels; endpoint emits null in that case.
        expected = helper_value if helper_value else None

        assert body["last_released"] == expected, (
            f"last_released mismatch: endpoint={body['last_released']!r}, " f"helper={expected!r}"
        )
        # Also verify the concrete value from the fixture.
        assert body["last_released"] == _LAST_RELEASED_VERSION

    # -----------------------------------------------------------------------
    # AC3: queue_counts match the fixture
    # -----------------------------------------------------------------------

    def test_coder_queue_counts_match_fixture(self, meta_client: TestClient) -> None:
        """CODER queue counts match the fixture: 1 working, 1 done, 3 open (2 open + 1 blocked).

        Fixture CODER queue:
          _WORKING_TASK  → status.md: WORKING  → working
          _DONE_TASK_1   → status.md: DONE     → done
          _OPEN_TASK_1   → no status.md, marker ' ' → BACKLOG → open
          _BLOCKED_TASK  → status.md: BLOCKED  → open (blocked counts as open)
          _OPEN_TASK_2   → no status.md, marker ' ' → BACKLOG → open
        """
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        assert resp.status_code == 200
        body = resp.json()

        coder_counts = body["queue_counts"]["CODER"]
        assert coder_counts["working"] == 1, f"Expected 1 working CODER task, got {coder_counts['working']}"
        assert coder_counts["done"] == 1, f"Expected 1 done CODER task, got {coder_counts['done']}"
        assert (
            coder_counts["open"] == 3
        ), f"Expected 3 open CODER tasks (2 open + 1 blocked), got {coder_counts['open']}"

    def test_pm_queue_counts_match_fixture(self, meta_client: TestClient) -> None:
        """PM queue counts: 0 working, 1 done, 0 open."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()

        pm_counts = body["queue_counts"]["PM"]
        assert pm_counts["working"] == 0
        assert pm_counts["done"] == 1
        assert pm_counts["open"] == 0

    def test_writer_wont_do_task_counted_as_done(self, meta_client: TestClient) -> None:
        """WONT-DO tasks are counted in the 'done' bucket (completed, not active)."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()

        writer_counts = body["queue_counts"]["WRITER"]
        assert writer_counts["done"] == 1, f"WONT-DO task should count as 'done'; got {writer_counts['done']}"
        assert writer_counts["working"] == 0
        assert writer_counts["open"] == 0

    def test_empty_queue_agents_have_zero_counts(self, meta_client: TestClient) -> None:
        """Agents with empty queues (tester, cm) report all-zero counts."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()

        for agent in ("TESTER", "CM"):
            counts = body["queue_counts"][agent]
            assert counts == {"open": 0, "working": 0, "done": 0}, f"{agent} expected all-zero counts, got {counts}"

    # -----------------------------------------------------------------------
    # AC4: 404 for unknown project name
    # -----------------------------------------------------------------------

    def test_unknown_project_returns_404(self, meta_client: TestClient) -> None:
        """GET /projects/does-not-exist returns 404."""
        resp = meta_client.get("/projects/does-not-exist")
        assert resp.status_code == 404, f"Expected 404 for unknown project, got {resp.status_code}: {resp.text}"

    def test_404_echoes_name_in_body(self, meta_client: TestClient) -> None:
        """404 response echoes the requested name in the body."""
        bad_name = "does-not-exist"
        resp = meta_client.get(f"/projects/{bad_name}")
        assert resp.status_code == 404
        body = resp.json()
        assert "name" in body, f"404 body must include 'name' field: {body}"
        assert body["name"] == bad_name, f"404 body must echo the requested name; got {body['name']!r}"

    # -----------------------------------------------------------------------
    # AC5: active_rc is null when release-state.md has "none"
    # -----------------------------------------------------------------------

    def test_active_rc_is_set_when_release_state_has_version(self, meta_client: TestClient) -> None:
        """active_rc is the vX.Y.Z string when release-state.md has a valid version."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()
        assert (
            body["active_rc"] == _ACTIVE_RC_VERSION
        ), f"Expected active_rc={_ACTIVE_RC_VERSION!r}, got {body['active_rc']!r}"

    def test_active_rc_is_null_when_release_state_has_none(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """active_rc is JSON null (Python None) when release-state.md has 'none'."""
        root = tmp_path / "no_rc_root"
        proj_name = "no-rc-project"

        _write(
            root / "projects.cfg",
            f"[project:{proj_name}]\npriority=1\ndashboard_color=#378ADD\n",
        )
        proj_dir = root / "projects" / proj_name
        _write(
            proj_dir / "project.cfg",
            f"[project]\nproject_name = {proj_name}\n",
        )
        _write(
            proj_dir / "release-state.md",
            "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n",
        )
        # Empty queues
        for agent in ("pm", "coder", "writer", "tester", "cm"):
            _write(
                proj_dir / "tasks" / "queues" / f"{agent}_backlog.md",
                f"# {agent.upper()} Backlog\n\n",
            )

        from pgai_agent_kanban.api.app import create_app
        from pgai_agent_kanban.api.config import ApiConfig

        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=root)
        app = create_app(cfg=cfg)

        with TestClient(app, raise_server_exceptions=True) as client:
            resp = client.get(f"/projects/{proj_name}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["active_rc"] is None, (
            f"active_rc must be null (not 'none') when release-state has 'none'; " f"got {body['active_rc']!r}"
        )

    def test_last_released_is_null_when_release_state_has_none(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """last_released is JSON null when release-state.md has 'none'."""
        root = tmp_path / "no_lr_root"
        proj_name = "no-lr-project"

        _write(
            root / "projects.cfg",
            f"[project:{proj_name}]\npriority=1\ndashboard_color=#378ADD\n",
        )
        proj_dir = root / "projects" / proj_name
        _write(
            proj_dir / "project.cfg",
            f"[project]\nproject_name = {proj_name}\n",
        )
        _write(
            proj_dir / "release-state.md",
            "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n",
        )
        for agent in ("pm", "coder", "writer", "tester", "cm"):
            _write(
                proj_dir / "tasks" / "queues" / f"{agent}_backlog.md",
                f"# {agent.upper()} Backlog\n\n",
            )

        from pgai_agent_kanban.api.app import create_app
        from pgai_agent_kanban.api.config import ApiConfig

        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=root)
        app = create_app(cfg=cfg)

        with TestClient(app, raise_server_exceptions=True) as client:
            resp = client.get(f"/projects/{proj_name}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["last_released"] is None, (
            f"last_released must be null when release-state has 'none'; " f"got {body['last_released']!r}"
        )

    # -----------------------------------------------------------------------
    # Additional: halt flag, color, the ceilings in effect
    # -----------------------------------------------------------------------

    def test_halt_false_when_no_halt_file(self, meta_client: TestClient) -> None:
        """halt is false when the HALT file is absent."""
        resp = meta_client.get(f"/projects/{_PROJECT_NAME}")
        body = resp.json()
        assert body["halt"] is False, f"halt must be False when HALT file absent; got {body['halt']!r}"

    def test_halt_true_when_halt_file_present(
        self,
        project_fixture_root: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """halt is true when the HALT file exists in the project directory."""
        halt_path = project_fixture_root / "projects" / _PROJECT_NAME / "HALT"
        halt_path.write_text("halted\n", encoding="utf-8")

        from pgai_agent_kanban.api.app import create_app
        from pgai_agent_kanban.api.config import ApiConfig

        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(project_fixture_root))
        cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=project_fixture_root)
        app = create_app(cfg=cfg)

        with TestClient(app, raise_server_exceptions=True) as client:
            resp = client.get(f"/projects/{_PROJECT_NAME}")

        body = resp.json()
        assert body["halt"] is True, f"halt must be True when HALT file exists; got {body['halt']!r}"

    @pytest.mark.parametrize(
        "versioning, expected, warned",
        [
            pytest.param(
                None,
                {"max_major": 0, "max_minor": 13, "max_patch": 21},
                False,
                id="no-project-cfg-reads-the-defaults",
            ),
            pytest.param(
                "",
                {"max_major": 0, "max_minor": 13, "max_patch": 21},
                False,
                id="no-versioning-section-reads-the-defaults",
            ),
            pytest.param(
                "[versioning]\nmax_minor = 5\nmax_major = none\n",
                {"max_major": None, "max_minor": 5, "max_patch": 21},
                False,
                id="none-reports-unlimited",
            ),
            pytest.param(
                "[versioning]\nmax_major = O\n",
                {"max_major": None, "max_minor": 13, "max_patch": 21},
                True,
                id="malformed-reports-null-with-a-warning",
            ),
        ],
    )
    def test_ceilings_report_the_ceiling_in_effect(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        versioning: str | None,
        expected: dict,
        warned: bool,
    ) -> None:
        """Each ceiling is the number in effect: an absent key (or project.cfg)
        reads as its default, ``none`` is null (unlimited), and a malformed
        value is null with one warning naming the file, key and value."""
        root = tmp_path / "ceiling_root"
        proj_name = "ceiling-project"

        _write(
            root / "projects.cfg",
            f"[project:{proj_name}]\npriority=1\ndashboard_color=#378ADD\n",
        )
        proj_dir = root / "projects" / proj_name
        if versioning is not None:
            _write(
                proj_dir / "project.cfg",
                f"[project]\nproject_name = {proj_name}\n\n{versioning}",
            )
        _write(
            proj_dir / "release-state.md",
            "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n",
        )
        for agent in ("pm", "coder", "writer", "tester", "cm"):
            _write(
                proj_dir / "tasks" / "queues" / f"{agent}_backlog.md",
                f"# {agent.upper()} Backlog\n\n",
            )

        from pgai_agent_kanban.api.app import create_app
        from pgai_agent_kanban.api.config import ApiConfig

        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=root)
        app = create_app(cfg=cfg)

        with TestClient(app, raise_server_exceptions=True) as client:
            resp = client.get(f"/projects/{proj_name}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ceilings"] == expected
        ceiling_warnings = [w for w in body["warnings"] if "version ceiling" in w]
        if warned:
            assert len(ceiling_warnings) == 1, body["warnings"]
            assert str(proj_dir / "project.cfg") in ceiling_warnings[0]
            assert "max_major = 'O'" in ceiling_warnings[0]
        else:
            assert ceiling_warnings == [], body["warnings"]

    def test_color_uses_palette_fallback_when_absent_in_registry(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """color uses the deterministic palette fallback when not set in projects.cfg."""
        root = tmp_path / "palette_root"
        proj_name = "palette-project"

        # No dashboard_color in projects.cfg
        _write(
            root / "projects.cfg",
            f"[project:{proj_name}]\npriority=1\n",
        )
        proj_dir = root / "projects" / proj_name
        _write(proj_dir / "project.cfg", f"[project]\nproject_name = {proj_name}\n")
        _write(
            proj_dir / "release-state.md",
            "# Release State\n\n## Active RC\nnone\n\n## Last Released\nnone\n",
        )
        for agent in ("pm", "coder", "writer", "tester", "cm"):
            _write(
                proj_dir / "tasks" / "queues" / f"{agent}_backlog.md",
                f"# {agent.upper()} Backlog\n\n",
            )

        from pgai_agent_kanban.api.app import create_app
        from pgai_agent_kanban.api.config import ApiConfig

        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
        cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=root)
        app = create_app(cfg=cfg)

        with TestClient(app, raise_server_exceptions=True) as client:
            resp = client.get(f"/projects/{proj_name}")

        assert resp.status_code == 200
        body = resp.json()
        # Should be the first palette color (index 0) since it's the first project.
        assert body["color"] == "#378ADD", f"Expected first palette color '#378ADD', got {body['color']!r}"


@pytest.mark.parametrize(
    ("written", "expected"),
    [("ai_", "ai_"), ('"ai_"', "ai_"), ("", "")],
    ids=["bare", "double-quoted", "empty"],
)
def test_branch_prefix_spellings(
    meta_client: TestClient,
    project_fixture_root: pathlib.Path,
    written: str,
    expected: str,
) -> None:
    """branch_prefix in the card is the configured prefix, surrounding double quotes stripped."""
    cfg = project_fixture_root / "projects" / _PROJECT_NAME / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("branch_prefix = ai_\n", f"branch_prefix = {written}\n"),
        encoding="utf-8",
    )
    assert f"branch_prefix = {written}\n" in cfg.read_text(encoding="utf-8")

    resp = meta_client.get(f"/projects/{_PROJECT_NAME}")

    assert resp.status_code == 200
    assert resp.json()["branch_prefix"] == expected


# ---------------------------------------------------------------------------
# HALT state: halt / halt_text are the dashboard's pair
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sentinels", "halt", "halt_text"),
    [
        pytest.param({"HALT": "halted\n"}, True, "HALT", id="kanban-wide-halt"),
        pytest.param(
            {f"projects/{_PROJECT_NAME}/HALT-AFTER": "rc\n"},
            False,
            "HALT-AFTER rc",
            id="project-halt-after-drains-without-halting",
        ),
        pytest.param({}, False, "", id="no-sentinel"),
    ],
)
def test_halt_matches_the_dashboard_halt_pair(
    meta_client: TestClient,
    project_fixture_root: pathlib.Path,
    sentinels: dict[str, str],
    halt: bool,
    halt_text: str,
) -> None:
    """halt / halt_text equal halt_state.halt_flag_and_text for the same roots."""
    from pgai_agent_kanban.dashboard.halt_state import halt_flag_and_text

    for rel_path, text in sentinels.items():
        _write(project_fixture_root / rel_path, text)

    resp = meta_client.get(f"/projects/{_PROJECT_NAME}")

    assert resp.status_code == 200
    body = resp.json()
    assert (body["halt"], body["halt_text"]) == (halt, halt_text)
    flag, text = halt_flag_and_text(project_fixture_root / "projects" / _PROJECT_NAME, project_fixture_root)
    assert (body["halt"], body["halt_text"]) == (flag == "yes", text)


@pytest.mark.parametrize(
    ("sentinels", "halt", "halt_text"),
    [
        pytest.param({"HALT-AFTER": "rc\n"}, False, "HALT-AFTER rc", id="kanban-wide-halt-after"),
        pytest.param(
            {"HALT-AFTER": "rc\n", f"projects/{_PROJECT_NAME}/HALT-AFTER": "pm\n"},
            False,
            "HALT-AFTER pm",
            id="project-halt-after-beats-kanban-wide-halt-after",
        ),
        pytest.param(
            {"HALT-AFTER": "rc\n", f"projects/{_PROJECT_NAME}/HALT": "halted\n"},
            True,
            "HALT",
            id="project-halt-beats-kanban-wide-halt-after",
        ),
        pytest.param(
            {"HALT": "halted\n", "HALT-AFTER": "rc\n"},
            True,
            "HALT",
            id="kanban-wide-halt-beats-kanban-wide-halt-after",
        ),
        pytest.param(
            {"HALT": "halted\n", f"projects/{_PROJECT_NAME}/HALT-AFTER": "rc\n"},
            True,
            "HALT, HALT-AFTER rc",
            id="kanban-wide-halt-halts-a-draining-project",
        ),
        pytest.param({"HALT-AFTER": "not a token\n"}, False, "", id="invalid-kanban-wide-halt-after"),
    ],
)
def test_halt_follows_the_halt_precedence(
    meta_client: TestClient,
    project_fixture_root: pathlib.Path,
    sentinels: dict[str, str],
    halt: bool,
    halt_text: str,
) -> None:
    """A kanban-wide HALT-AFTER reaches halt_text below every other sentinel."""
    from pgai_agent_kanban.dashboard.halt_state import effective_halt_flag_and_text

    write_sentinels(project_fixture_root, sentinels)

    resp = meta_client.get(f"/projects/{_PROJECT_NAME}")

    assert resp.status_code == 200
    body = resp.json()
    assert (body["halt"], body["halt_text"]) == (halt, halt_text)
    flag, text = effective_halt_flag_and_text(project_fixture_root / "projects" / _PROJECT_NAME, project_fixture_root)
    assert (body["halt"], body["halt_text"]) == (flag == "yes", text)


@pytest.mark.parametrize("sentinels, expected", HEADER_HALT_CASES)
def test_halt_matches_the_dashboard_header(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    sentinels: dict[str, str],
    expected: tuple[bool, str],
) -> None:
    """On the golden board, GET /projects/{name} reports the HALT the dashboard header draws."""
    root = build_halt_board(tmp_path, monkeypatch)
    write_sentinels(root, sentinels)

    with build_api_client(root) as client:
        resp = client.get(f"/projects/{GOLDEN_PROJECT}")
        header = header_halt_pair(client, GOLDEN_PROJECT)

    assert resp.status_code == 200
    body = resp.json()
    assert (body["halt"], body["halt_text"]) == expected
    assert (body["halt"], body["halt_text"]) == header


# ---------------------------------------------------------------------------
# Colour: one rule for GET /board, GET /projects/{name} and the dashboard
# ---------------------------------------------------------------------------

# Registered first but second in priority order, and the reverse; neither
# sets dashboard_color.
_COLOURLESS_CFG = "[project:first-registered]\npriority=5\n\n" "[project:second-registered]\npriority=1\n"
# Palette slot each project holds: its ordinal in priority order.
_PRIORITY_ORDINAL = {"second-registered": 0, "first-registered": 1}


def test_colourless_projects_share_one_colour_rule(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A colourless project's colour is the same on GET /board, GET /projects/{name}
    and the dashboard's own registry reader: the default-palette entry at the
    project's ordinal in priority order, as projects_cfg_color assigns it."""
    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig
    from pgai_agent_kanban.lib.palette import load_default_palette
    from pgai_agent_kanban.ops.projects import dashboard_registry_rows

    root = tmp_path / "colour_root"
    _write(root / "projects.cfg", _COLOURLESS_CFG)
    for name in _PRIORITY_ORDINAL:
        (root / "projects" / name / "tasks" / "queues").mkdir(parents=True)

    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    app = create_app(cfg=ApiConfig(host="127.0.0.1", port=0, kanban_root=root))
    with TestClient(app, raise_server_exceptions=True) as client:
        board = client.get("/board")
        cards = {name: client.get(f"/projects/{name}") for name in _PRIORITY_ORDINAL}

    assert board.status_code == 200
    board_colours = {p["name"]: p["color"] for p in board.json()["projects"]}
    dashboard_colours = {name: colour for name, colour, _rows in dashboard_registry_rows(root, "20")}
    palette = load_default_palette()
    for name, ordinal in _PRIORITY_ORDINAL.items():
        assert cards[name].status_code == 200
        expected = palette[ordinal]
        assert board_colours[name] == cards[name].json()["color"] == dashboard_colours[name] == expected, name
    assert board_colours["first-registered"] != board_colours["second-registered"]


def test_routers_share_the_colour_and_count_functions() -> None:
    """The project card binds the one colour function and the board takes its
    rows (colour included) from the dashboard's registry reader, both in
    ops.projects; projects.py binds the one backlog counter."""
    from pgai_agent_kanban.api.routers import board as board_router
    from pgai_agent_kanban.api.routers import projects as projects_router
    from pgai_agent_kanban.dashboard import task_counts
    from pgai_agent_kanban.ops import projects as ops_projects

    assert projects_router.project_color is ops_projects.project_color
    assert board_router.dashboard_registry_rows is ops_projects.dashboard_registry_rows
    assert projects_router.agent_queue_counts is task_counts.agent_queue_counts


def test_queue_counts_are_the_task_counts_backlog_counts(
    meta_client: TestClient,
    project_fixture_root: pathlib.Path,
) -> None:
    """queue_counts is task_counts.agent_queue_counts for every agent's backlog."""
    from pgai_agent_kanban.dashboard.task_counts import agent_queue_counts

    resp = meta_client.get(f"/projects/{_PROJECT_NAME}")

    assert resp.status_code == 200
    tasks_dir = project_fixture_root / "projects" / _PROJECT_NAME / "tasks"
    expected = {
        agent.upper(): agent_queue_counts(tasks_dir, agent) for agent in ("pm", "coder", "writer", "tester", "cm")
    }
    assert resp.json()["queue_counts"] == expected
    assert expected["CODER"] != {"open": 0, "working": 0, "done": 0}
