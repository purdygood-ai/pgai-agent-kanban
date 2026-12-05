"""
test_rest_container_image_selection.py
======================================
The optional ``image`` body field on POST /operations/cold-build-now: the
REST form of the container tier's ``--image`` flag. POST /operations/deep-verify
takes no ``image`` field; its hook arguments are ``args``, so the same
selection reaches the hook as ``"args": ["--image", "all"]``.

Behaviour exercised:

  1. ``image`` maps onto cold-build-now.sh's argv as one ``--image <entry>``
     pair per entry, in order, after a bare ``--``: ``["debian"]`` gives
     ``-- --image debian``, ``"all"`` gives ``-- --image all``, a two-name
     list gives two pairs. On deep-verify an ``image`` key is an unknown
     field: a warning names it and no ``--image`` is produced.
  2. A name team/config/container-images.txt does not declare is accepted
     when the tree has a docker/<flavor>/Dockerfile for it; a name of
     neither kind is refused before
     anything is spawned -- on a ``dry_run`` and on a real call -- with the
     harness's own machine key ``container_tier.unknown_image`` and a
     message naming the declared and the other buildable flavors.
  3. A body without a selection (no ``image``, an empty list, no ``args``)
     dispatches the plain ``--project`` argv, so the project's own default
     applies; a project with no deep-verify hook runs nothing.
  4. No body field grants the container tier's operator authorization:
     with PGAI_CONTAINER_TIER unset in the server's environment a call
     carrying a selection (and a stray ``operator_approved``) reaches the
     hook without it, and ``--operator-approved`` never reaches the argv --
     on deep-verify an ``args`` entry ``--operator-approved`` is refused.
  5. End to end through the real scripts with a recording project hook,
     the selection reaches the hook as ``--image`` flags, and docker/podman
     stubs on PATH record zero container-engine calls.

The library the routes validate with (pgai_agent_kanban.lib.container_images)
is covered directly as well: the manifest parse rule and the request
vocabulary container_tier.sh uses. A parity test drives the harness's own
``container_tier_select_images`` (sourced from container_tier.sh, no engine,
no script run) and the library with the same ``--image`` entries -- empty
comma slots, leading and trailing commas, whitespace-only entries, tabs --
and asserts the same decision: refused (naming the same undeclared names),
nothing selected, or the same images selected.

Fixture split (as in test_rest_twins_action_verbs.py): the API server's
kanban_root is the real team/ dev tree, so routes dispatch the production
scripts and read the production manifest, while PGAI_AGENT_KANBAN_ROOT_PATH
points every script at a tmp_path sandbox for data.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys
import time
from collections.abc import Generator
from unittest.mock import patch

import pytest

_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # team/
_REPO_ROOT = _TEAM_DIR.parent

_team_str = str(_TEAM_DIR)
if _team_str not in sys.path:
    sys.path.insert(0, _team_str)

from pgai_agent_kanban.lib import container_images  # noqa: E402

_ROUTES = {
    "/operations/deep-verify": "deep-verify.sh",
    "/operations/cold-build-now": "cold-build-now.sh",
}
_COLD_BUILD_NOW = "/operations/cold-build-now"
_DEEP_VERIFY = "/operations/deep-verify"


def _selection(route: str, image) -> dict:
    """The body field that selects *image* on *route*: ``image`` on
    cold-build-now, the hook arguments ``args`` on deep-verify."""
    if route == _COLD_BUILD_NOW:
        return {"image": image}
    entries = [image] if isinstance(image, str) else list(image)
    args: list[str] = []
    for entry in entries:
        args.extend(["--image", entry])
    return {"args": args}


_PROJECT = "proj"
_REFUSAL_KEYS = ("error", "message", "remedy")

# The project's deep-verify hook: records the arguments deep-verify.sh hands
# it and whether the container tier is authorized, then passes. No engine
# command anywhere.
_RECORDING_HOOK = """\
#!/usr/bin/env bash
printf 'argv=%s\\n' "$*" >> "{hook_log}"
printf 'authorized=%s\\n' "${{PGAI_CONTAINER_TIER:-}}" >> "{hook_log}"
exit 0
"""

# docker/podman stand-ins placed first on PATH: any engine call is recorded.
_STUB_ENGINE = """\
#!/usr/bin/env bash
printf '%s %s\\n' "$(basename "$0")" "$*" >> "{engine_log}"
exit 0
"""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sandbox(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, pathlib.Path]:
    """A sandbox kanban root with one registered project, its recording
    deep-verify hook and recording docker/podman stubs, under operator
    authorization."""
    root = tmp_path / "root"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\n\n", encoding="utf-8")

    hook_log = tmp_path / "hook.log"
    hook = root / "projects" / _PROJECT / "hooks" / "deep-verify.sh"
    hook.parent.mkdir(parents=True)
    hook.write_text(_RECORDING_HOOK.format(hook_log=hook_log), encoding="utf-8")
    hook.chmod(0o755)

    engine_log = tmp_path / "engine.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for engine in ("docker", "podman"):
        stub = bin_dir / engine
        stub.write_text(_STUB_ENGINE.format(engine_log=engine_log), encoding="utf-8")
        stub.chmod(0o755)

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path / "tmp"))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    monkeypatch.delenv("PGAI_CONTAINER_IMAGES", raising=False)
    monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(_REPO_ROOT))
    # The operator's authorization in the server's environment, which the
    # hook inherits; never inside an agent wake.
    monkeypatch.setenv("PGAI_CONTAINER_TIER", "1")
    monkeypatch.delenv("PGAI_AGENT_WAKE_ACTIVE", raising=False)
    return {"root": root, "hook": hook, "hook_log": hook_log, "engine_log": engine_log}


@pytest.fixture
def client(sandbox: dict[str, pathlib.Path]) -> Generator:
    """A TestClient whose routes dispatch the real team/ scripts."""
    from fastapi.testclient import TestClient

    from pgai_agent_kanban.api.app import create_app
    from pgai_agent_kanban.api.config import ApiConfig

    cfg = ApiConfig(host="127.0.0.1", port=0, kanban_root=_TEAM_DIR)
    with TestClient(create_app(cfg=cfg), raise_server_exceptions=True) as c:
        yield c


def _log_path_from(stdout: str) -> pathlib.Path:
    """Return the detached run's log file the 'started' narration names."""
    match = re.search(r"captured to (\S+?)\.?$", stdout.strip())
    assert match, f"the started narration names no log file: {stdout!r}"
    return pathlib.Path(match.group(1))


def _wait_for_text(path: pathlib.Path, needle: str, timeout: float = 20.0) -> str:
    """Poll *path* until it contains *needle*; return its text either way."""
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
            if needle in text:
                return text
        time.sleep(0.2)
    return text


def _assert_no_engine_calls(engine_log: pathlib.Path) -> None:
    assert not engine_log.exists(), "a container engine was invoked; recorded calls:\n" + engine_log.read_text(
        encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# 1. image -> --image argv after a bare -- (dry_run reports the planned argv)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("image", "expected_tail"),
    [
        (["debian"], "--image debian"),
        ("all", "--image all"),
        (["debian", "rocky9"], "--image debian --image rocky9"),
        (["claude-abliterated"], "--image claude-abliterated"),
        ("debian,claude-abliterated", "--image debian,claude-abliterated"),
    ],
    ids=["one-name", "all", "two-names", "third-declared", "mixed-entry"],
)
def test_image_field_becomes_one_image_flag_per_entry(client, sandbox, image, expected_tail: str) -> None:
    with patch("subprocess.Popen") as mock_popen, patch("subprocess.run") as mock_run:
        resp = client.post(_COLD_BUILD_NOW, json={"project": _PROJECT, "image": image, "dry_run": True})
        mock_popen.assert_not_called()
        mock_run.assert_not_called()

    assert resp.status_code == 200, resp.json()
    expected = f"dry-run: would execute cold-build-now.sh --project {_PROJECT} -- {expected_tail}"
    assert resp.json()["stdout"] == expected, resp.json()
    _assert_no_engine_calls(sandbox["engine_log"])


@pytest.mark.parametrize("image", [["debian"], "all", ["no-such-image"]], ids=["one-name", "all", "undeclared"])
def test_deep_verify_never_turns_an_image_field_into_an_image_argument(client, sandbox, image) -> None:
    """deep-verify declares no ``image``: the key is an unknown field, a
    warning names it, and the argv carries no ``--image`` (and no ``--``)."""
    with patch("subprocess.Popen") as mock_popen:
        mock_popen.return_value.pid = 4242
        preview = client.post(_DEEP_VERIFY, json={"project": _PROJECT, "image": image, "dry_run": True})
        resp = client.post(_DEEP_VERIFY, json={"project": _PROJECT, "image": image})
        assert mock_popen.call_count == 1
        argv = mock_popen.call_args.args[0]

    assert preview.status_code == 200, preview.json()
    assert preview.json()["stdout"] == f"dry-run: would execute deep-verify.sh --project {_PROJECT}", preview.json()
    assert resp.status_code == 200, resp.json()
    assert argv == [str(_TEAM_DIR / "scripts" / "deep-verify.sh"), "--project", _PROJECT], argv
    for body in (preview.json(), resp.json()):
        assert any(w.startswith("unknown field: image") for w in body["warnings"]), body
    _assert_no_engine_calls(sandbox["engine_log"])


# ---------------------------------------------------------------------------
# 2. Undeclared names are refused before anything is spawned
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", [_COLD_BUILD_NOW])
@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real-call"])
def test_undeclared_image_is_refused_before_dispatch(client, sandbox, route: str, dry_run: bool) -> None:
    body = {"project": _PROJECT, "image": ["debian", "no-such-image"], "dry_run": dry_run}
    with patch("subprocess.Popen") as mock_popen, patch("subprocess.run") as mock_run:
        resp = client.post(route, json=body)
        mock_popen.assert_not_called()
        mock_run.assert_not_called()

    assert resp.status_code == 422, resp.text
    payload = resp.json()
    for key in _REFUSAL_KEYS:
        assert isinstance(payload.get(key), str) and payload[key].strip(), payload
    assert payload["error"] == "container_tier.unknown_image"
    assert "'no-such-image'" in payload["message"], payload["message"]
    assert "'debian'" not in payload["message"], (
        "only the undeclared name should be named as refused: " + payload["message"]
    )
    declared = container_images.declared_container_images(container_images.manifest_path(_TEAM_DIR))
    assert f"Declared images: {' '.join(declared)}." in payload["message"], payload["message"]
    # Every flavor the repository ships is declared, so none is buildable-only.
    assert container_images.buildable_container_images(_REPO_ROOT, declared) == []
    assert "Other buildable flavors (named explicitly only): (none)." in payload["message"], payload["message"]
    assert payload["remedy"].startswith("curl "), payload["remedy"]
    assert route in payload["remedy"] and '"image": "all"' in payload["remedy"], payload["remedy"]
    assert not (sandbox["root"] / "projects" / _PROJECT / "deep-verify-ledger.md").exists()
    _assert_no_engine_calls(sandbox["engine_log"])


@pytest.mark.parametrize("route", [_COLD_BUILD_NOW])
@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real-call"])
@pytest.mark.parametrize(
    "image",
    ["debian,,rocky9", [",debian"]],
    ids=["empty-slot-between-commas", "leading-comma"],
)
def test_entry_with_an_empty_comma_slot_is_refused_before_dispatch(
    client, sandbox, route: str, dry_run: bool, image
) -> None:
    """An empty comma slot is an empty name the harness refuses, so the
    route refuses it too, before anything is spawned."""
    body = {"project": _PROJECT, "image": image, "dry_run": dry_run}
    with patch("subprocess.Popen") as mock_popen, patch("subprocess.run") as mock_run:
        resp = client.post(route, json=body)
        mock_popen.assert_not_called()
        mock_run.assert_not_called()

    assert resp.status_code == 422, resp.text
    payload = resp.json()
    for key in _REFUSAL_KEYS:
        assert isinstance(payload.get(key), str) and payload[key].strip(), payload
    assert payload["error"] == "container_tier.unknown_image"
    assert "''" in payload["message"], payload["message"]
    assert not (sandbox["root"] / "projects" / _PROJECT / "deep-verify-ledger.md").exists()
    _assert_no_engine_calls(sandbox["engine_log"])


@pytest.mark.parametrize("route", [_COLD_BUILD_NOW])
def test_entry_naming_no_image_is_refused(client, route: str) -> None:
    with patch("subprocess.Popen") as mock_popen:
        resp = client.post(route, json={"project": _PROJECT, "image": ""})
        mock_popen.assert_not_called()
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "container_tier.unknown_image"


# ---------------------------------------------------------------------------
# 3. Omitting the selection keeps the argv, and so the script's own fallback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", sorted(_ROUTES))
@pytest.mark.parametrize("empty", [False, True], ids=["omitted", "empty-list"])
def test_body_without_a_selection_dispatches_the_plain_argv(client, route: str, empty: bool) -> None:
    body_extra = _selection(route, []) if empty else {}
    with patch("subprocess.Popen") as mock_popen:
        mock_popen.return_value.pid = 4242
        resp = client.post(route, json={"project": _PROJECT, **body_extra})
        assert mock_popen.call_count == 1
        argv = mock_popen.call_args.args[0]

    assert resp.status_code == 200, resp.json()
    assert resp.json()["warnings"] == [], resp.json()
    assert argv == [str(_TEAM_DIR / "scripts" / _ROUTES[route]), "--project", _PROJECT], argv


@pytest.mark.parametrize("route", sorted(_ROUTES))
def test_omitted_image_for_a_project_with_no_hook_runs_nothing(client, sandbox, route: str) -> None:
    sandbox["hook"].unlink()
    resp = client.post(route, json={"project": _PROJECT})
    assert resp.status_code == 200, resp.json()

    log = _log_path_from(resp.json()["stdout"])
    text = _wait_for_text(log, "none configured")
    assert "deep-verify hook: none configured" in text, text
    assert not (sandbox["root"] / "projects" / _PROJECT / "deep-verify-ledger.md").exists()
    _assert_no_engine_calls(sandbox["engine_log"])


# ---------------------------------------------------------------------------
# 4. No body field grants operator authorization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", sorted(_ROUTES))
def test_a_selection_does_not_authorize_the_container_tier(
    client, sandbox, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    monkeypatch.delenv("PGAI_CONTAINER_TIER", raising=False)
    body = {"project": _PROJECT, **_selection(route, "all"), "operator_approved": True}

    preview = client.post(route, json={**body, "dry_run": True})
    assert preview.status_code == 200, preview.json()
    assert "--operator-approved" not in preview.json()["stdout"], preview.json()

    resp = client.post(route, json=body)
    assert resp.status_code == 200, resp.json()
    assert any("operator_approved" in w for w in resp.json()["warnings"]), resp.json()

    hook_text = _wait_for_text(sandbox["hook_log"], "authorized=")
    assert "argv=--image all\n" in hook_text, hook_text
    assert "authorized=\n" in hook_text, "a body field must not authorize the container tier: " + hook_text
    assert "--operator-approved" not in hook_text, hook_text
    _assert_no_engine_calls(sandbox["engine_log"])


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real-call"])
@pytest.mark.parametrize("word", ["--operator-approved", "--operator-approved=1"])
def test_operator_approval_in_deep_verify_args_is_refused_before_dispatch(
    client, sandbox, monkeypatch: pytest.MonkeyPatch, dry_run: bool, word: str
) -> None:
    """The hook would read --operator-approved as the operator's
    authorization, so the route refuses it before anything is spawned."""
    monkeypatch.delenv("PGAI_CONTAINER_TIER", raising=False)
    body = {"project": _PROJECT, "args": ["--image", "all", word], "dry_run": dry_run}
    with patch("subprocess.Popen") as mock_popen, patch("subprocess.run") as mock_run:
        resp = client.post(_DEEP_VERIFY, json=body)
        mock_popen.assert_not_called()
        mock_run.assert_not_called()

    assert resp.status_code == 422, resp.text
    payload = resp.json()
    for key in _REFUSAL_KEYS:
        assert isinstance(payload.get(key), str) and payload[key].strip(), payload
    assert payload["error"] == "deep_verify.operator_approved_in_args"
    assert "PGAI_CONTAINER_TIER=1" in payload["message"], payload["message"]
    assert payload["remedy"].startswith("curl "), payload["remedy"]
    assert _DEEP_VERIFY in payload["remedy"], payload["remedy"]
    assert '"args": ["--image", "all"]' in payload["remedy"], payload["remedy"]
    assert "operator-approved" not in payload["remedy"], payload["remedy"]
    assert not sandbox["hook_log"].exists()
    _assert_no_engine_calls(sandbox["engine_log"])


# ---------------------------------------------------------------------------
# 5. End to end: the selection reaches the hook, with zero engine calls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "image", "hook_argv"),
    [
        ("/operations/deep-verify", ["debian"], "--image debian"),
        ("/operations/cold-build-now", ["rocky9", "debian"], "--image rocky9 --image debian"),
        ("/operations/cold-build-now", "all", "--image all"),
        ("/operations/deep-verify", ["claude-abliterated"], "--image claude-abliterated"),
    ],
    ids=["deep-verify-one", "cold-build-now-two", "cold-build-now-all", "deep-verify-third-declared"],
)
def test_selected_images_reach_the_hook_and_the_ledger_records_the_run(
    client, sandbox, route: str, image, hook_argv: str
) -> None:
    resp = client.post(route, json={"project": _PROJECT, **_selection(route, image)})
    assert resp.status_code == 200, resp.json()
    assert "started for proj" in resp.json()["stdout"], resp.json()

    hook_text = _wait_for_text(sandbox["hook_log"], "authorized=")
    assert f"argv={hook_argv}\n" in hook_text, hook_text
    assert "authorized=1\n" in hook_text, hook_text

    ledger = sandbox["root"] / "projects" / _PROJECT / "deep-verify-ledger.md"
    ledger_text = _wait_for_text(ledger, "Verdict: passed")
    assert "Verdict: passed" in ledger_text, ledger_text
    _assert_no_engine_calls(sandbox["engine_log"])


# ---------------------------------------------------------------------------
# The shared library: manifest parse rule and request vocabulary
# ---------------------------------------------------------------------------


class TestContainerImagesLibrary:
    def test_manifest_parse_skips_comments_blanks_and_repeats(self, tmp_path: pathlib.Path) -> None:
        manifest = container_images.manifest_path(tmp_path)
        manifest.parent.mkdir(parents=True)
        manifest.write_text("# header\n\n  debian  \nrocky9\n#rocky8\ndebian\n", encoding="utf-8")
        assert container_images.declared_container_images(manifest) == ["debian", "rocky9"]

    def test_missing_manifest_declares_nothing(self, tmp_path: pathlib.Path) -> None:
        manifest = container_images.manifest_path(tmp_path)
        assert container_images.declared_container_images(manifest) == []
        assert container_images.undeclared_image_names(["debian"], []) == ["debian"]

    def test_the_shipped_manifest_is_the_one_the_harness_reads(self) -> None:
        shipped = container_images.manifest_path(_TEAM_DIR)
        assert shipped == _TEAM_DIR / "config" / "container-images.txt"
        assert container_images.declared_container_images(shipped), shipped

    @pytest.mark.parametrize(
        ("entries", "expected"),
        [
            (["debian"], ["debian"]),
            (["debian,rocky9"], ["debian", "rocky9"]),
            (["debian rocky9", "all"], ["debian", "rocky9", "all"]),
            ([""], [""]),
            ([" , "], [""]),
            ([], []),
        ],
    )
    def test_request_entries_split_like_the_harness(self, entries, expected) -> None:
        assert container_images.split_image_request(entries) == expected

    def test_buildable_flavors_are_the_dockerfiles_the_manifest_leaves_out(self, tmp_path: pathlib.Path) -> None:
        for name in ("debian", "extra", "zeta"):
            (tmp_path / "docker" / name).mkdir(parents=True)
            (tmp_path / "docker" / name / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (tmp_path / "docker" / "no-dockerfile").mkdir()
        assert container_images.buildable_container_images(tmp_path, ["debian", "rocky9"]) == ["extra", "zeta"]
        assert container_images.buildable_container_images(None, ["debian"]) == []
        assert container_images.buildable_container_images(tmp_path / "absent", ["debian"]) == []

    def test_unknown_names_are_neither_declared_buildable_nor_all(self) -> None:
        declared, buildable = ["debian", "rocky9"], ["extra"]
        assert container_images.unknown_image_names(["extra", "all,debian"], declared, buildable) == []
        assert container_images.unknown_image_names(["nosuch,extra", ""], declared, buildable) == ["nosuch", ""]

    def test_selection_puts_declared_first_and_all_adds_no_buildable(self) -> None:
        declared, buildable = ["debian", "rocky9"], ["extra"]
        assert container_images.selected_image_names(["extra,rocky9"], declared, buildable) == ["rocky9", "extra"]
        assert container_images.selected_image_names(["all"], declared, buildable) == ["debian", "rocky9"]
        assert container_images.selected_image_names(["all", "extra"], declared, buildable) == [
            "debian",
            "rocky9",
            "extra",
        ]

    def test_all_and_declared_names_are_accepted_others_are_named(self) -> None:
        declared = ["debian", "rocky9"]
        assert container_images.undeclared_image_names(["all"], declared) == []
        assert container_images.undeclared_image_names(["rocky9,debian"], declared) == []
        assert container_images.undeclared_image_names(["debian", "nope,rocky9", ""], declared) == ["nope", ""]


# ---------------------------------------------------------------------------
# Parity: the library decides exactly as the harness's own selection step
# ---------------------------------------------------------------------------

_CONTAINER_TIER_LIB = _TEAM_DIR / "scripts" / "lib" / "container_tier.sh"

# Sources the harness library, optionally points it at a fixture manifest,
# and runs the two functions a container-tier script runs on its argv. No
# script is executed and no engine command exists on this path: the
# selection step either refuses (exit 3), lists the images because nothing
# was selected (exit 0, "nothing was built"), or returns, and the selection
# is printed.
_HARNESS_DRIVER = """\
set -u
source "$CT_LIB"
if [[ -n "${CT_MANIFEST:-}" ]]; then CONTAINER_TIER_MANIFEST="$CT_MANIFEST"; fi
if [[ -n "${CT_DOCKER_DIR:-}" ]]; then CONTAINER_TIER_DOCKER_DIR="$CT_DOCKER_DIR"; fi
container_tier_take_args --project proj "$@"
container_tier_select_images /fake/deep-verify.sh --project proj "$@"
printf 'SELECTED=%s\\n' "${CONTAINER_TIER_IMAGES[*]}"
"""

# One --image entry list per case; "a" and "b" stand for the first and
# second declared image of the manifest under test.
_PARITY_CASES = [
    ["a,,b"],
    [",a"],
    ["a,"],
    [" "],
    [" , "],
    ["a , b"],
    ["a\tb"],
    [""],
    ["a,,"],
    [",,"],
    ["a, ,b"],
    [",a,"],
    ["a  b"],
    ["\ta,b "],
    ["a\nzzz"],
    ["all"],
    ["a,nope"],
    ["a", " "],
    [" ", "\t"],
    ["a,", ",b"],
    ["b", "a"],
    ["claude-abliterated"],
    ["a,claude-abliterated"],
    ["all", "claude-abliterated"],
    ["claude-abliterated,nope"],
]


def _harness_decision(
    entries: list[str], tmp_path: pathlib.Path, manifest: pathlib.Path | None, docker_dir: pathlib.Path | None = None
) -> tuple[str, list[str]]:
    """Run the harness's selection step on *entries*; return its decision.

    ``("refused", names)`` -- exit 3 with ``container_tier.unknown_image``,
    *names* the undeclared names its message quotes; ``("none", [])`` -- the
    nothing-selected listing; ``("selected", images)`` -- the selection.
    """
    import subprocess

    argv: list[str] = []
    for entry in entries:
        argv.extend(["--image", entry])
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "CT_LIB": str(_CONTAINER_TIER_LIB),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "root"),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp"),
    }
    if manifest is not None:
        env["CT_MANIFEST"] = str(manifest)
    if docker_dir is not None:
        env["CT_DOCKER_DIR"] = str(docker_dir)
    proc = subprocess.run(
        ["bash", "-c", _HARNESS_DRIVER, "driver", *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    output = proc.stdout + proc.stderr
    if proc.returncode == 3:
        assert "container_tier.unknown_image" in output, output
        match = re.search(r"names ((?:'[^']*' ?)+), which", output)
        assert match, f"the refusal names no image: {output!r}"
        return "refused", re.findall(r"'([^']*)'", match.group(1))
    assert proc.returncode == 0, f"exit {proc.returncode}: {output!r}"
    if "no container image selected -- nothing was built" in proc.stdout:
        return "none", []
    match = re.search(r"^SELECTED=(.*)$", proc.stdout, re.MULTILINE)
    assert match, f"the selection step neither refused nor selected: {output!r}"
    return "selected", match.group(1).split()


def _library_decision(entries: list[str], declared: list[str]) -> tuple[str, list[str]]:
    """The same decision, computed by pgai_agent_kanban.lib.container_images
    against this checkout's docker/ (the harness library's own default)."""
    buildable = container_images.buildable_container_images(_REPO_ROOT, declared)
    unknown = container_images.unknown_image_names(entries, declared, buildable)
    if unknown:
        return "refused", unknown
    if not container_images.split_image_request(entries):
        return "none", []
    return "selected", container_images.selected_image_names(entries, declared, buildable)


def _case_id(entries: list[str]) -> str:
    return "+".join(repr(entry) for entry in entries)


@pytest.mark.parametrize("entries", _PARITY_CASES, ids=[_case_id(c) for c in _PARITY_CASES])
def test_library_decides_like_the_harness_on_a_fixture_manifest(tmp_path: pathlib.Path, entries: list[str]) -> None:
    manifest = container_images.manifest_path(tmp_path / "fixture")
    manifest.parent.mkdir(parents=True)
    manifest.write_text("a\nb\n", encoding="utf-8")
    declared = container_images.declared_container_images(manifest)

    expected = _harness_decision(entries, tmp_path, manifest)
    assert _library_decision(entries, declared) == expected, entries


@pytest.mark.parametrize("entries", _PARITY_CASES, ids=[_case_id(c) for c in _PARITY_CASES])
def test_library_decides_like_the_harness_on_the_shipped_manifest(tmp_path: pathlib.Path, entries: list[str]) -> None:
    declared = container_images.declared_container_images(container_images.manifest_path(_TEAM_DIR))
    assert len(declared) >= 2, declared
    first, second = declared[0], declared[1]
    # Swap the stand-ins "a" and "b" for the two declared names, leaving
    # words that merely contain those letters ("all", "nope") alone.
    stand_in = re.compile(r"(?<![A-Za-z])([ab])(?![A-Za-z])")
    real = [stand_in.sub(lambda m: first if m.group(1) == "a" else second, entry) for entry in entries]

    expected = _harness_decision(real, tmp_path, None)
    assert _library_decision(real, declared) == expected, real


def test_harness_and_library_refuse_an_undeclared_flavor_the_tree_has_no_dockerfile_for(
    tmp_path: pathlib.Path,
) -> None:
    """Without a docker/<flavor>/Dockerfile the name is unknown to both."""
    declared = container_images.declared_container_images(container_images.manifest_path(_TEAM_DIR))
    bare_tree = tmp_path / "bare-tree"
    (bare_tree / "docker").mkdir(parents=True)
    entries = ["experimental"]
    assert _harness_decision(entries, tmp_path, None, bare_tree / "docker") == ("refused", entries)
    buildable = container_images.buildable_container_images(bare_tree, declared)
    assert container_images.unknown_image_names(entries, declared, buildable) == entries
