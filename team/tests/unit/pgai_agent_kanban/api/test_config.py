"""Tests of the [api] settings: which address the server binds, and which requests it then refuses."""

from __future__ import annotations

import pathlib
import subprocess
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from pgai_agent_kanban.api import main as server
from pgai_agent_kanban.api.app import create_app
from pgai_agent_kanban.api.config import load_api_config
from tests.fixtures.two_project import PROJECT_A

NON_LOOPBACK_HOSTS = ("0.0.0.0", "::", "192.168.1.20", "kanban.example")
#: How a DNS-rebinding page, a remote client or a broken client names the server.
FOREIGN_HOST_HEADERS = (
    "evil.example",
    "evil.example:8300",
    "192.168.1.20:8300",
    "127.0.0.1.evil.example",
    "localhost.evil.example:8300",
    "",
)
LOOPBACK_HOST_HEADERS = (
    "127.0.0.1",
    "127.0.0.1:8300",
    "127.0.0.9",
    "localhost",
    "LocalHost:3000",
    "[::1]",
    "[::1]:8300",
)

Configure = Callable[[str], None]


@pytest.fixture
def configure(two_project_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Configure:
    """A function that writes the lines given as the root's ``[api]`` section."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(two_project_root))
    monkeypatch.delenv("PGAI_API_PORT", raising=False)

    def write(settings: str) -> None:
        (two_project_root / "kanban.cfg").write_text(f"[api]\n{settings}\n", encoding="utf-8")

    return write


@pytest.fixture
def binds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses the server started to listen on; nothing is really bound."""
    addresses: list[str] = []
    monkeypatch.setattr(server.uvicorn, "run", lambda app, *, host, **options: addresses.append(host))
    return addresses


def client_of_the_configured_server() -> TestClient:
    """A client of the app the settings on disk give."""
    return TestClient(create_app(load_api_config()))


# -- the address the server binds ---------------------------------------------


@pytest.mark.rule("API-01")
@pytest.mark.parametrize("setting", ["", "localhost_only = maybe"], ids=["by-default", "unrecognized-value"])
def test_a_loopback_only_server_refuses_to_start_on_any_other_address(
    setting: str,
    configure: Configure,
    binds: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    for host in NON_LOOPBACK_HOSTS:
        configure(f"host = {host}\n{setting}")

        with pytest.raises(SystemExit) as stopped:
            server.main()

        assert stopped.value.code not in (0, None), host
        assert host in capsys.readouterr().err
    assert binds == []


@pytest.mark.rule("API-01")
def test_a_loopback_only_server_starts_on_each_loopback_address(configure: Configure, binds: list[str]) -> None:
    hosts = ["127.0.0.1", "127.0.0.9", "::1"]
    for host in hosts:
        configure(f"host = {host}")
        server.main()

    assert binds == hosts


@pytest.mark.rule("API-01")
@pytest.mark.parametrize(
    ("host", "bound"),
    [("192.168.1.20", "192.168.1.20"), ("127.0.0.1", "0.0.0.0")],
    ids=["configured-address", "every-interface-for-a-loopback-host"],
)
def test_a_server_opened_beyond_loopback_warns_that_it_has_no_authentication(
    host: str,
    bound: str,
    configure: Configure,
    binds: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(f"host = {host}\nlocalhost_only = false\nport = 8399")

    server.main()

    assert binds == [bound]
    warning = capsys.readouterr().err
    assert f"{bound}:8399" in warning
    assert "authentication" in warning


@pytest.mark.rule("API-01")
@pytest.mark.parametrize("config_file", [None, "[wake]\nmax_tasks_per_wake = 1\n"], ids=["no-file", "no-api-section"])
def test_a_server_with_no_api_settings_is_loopback_only(
    config_file: str | None,
    configure: Configure,
    binds: list[str],
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("")
    monkeypatch.chdir(tmp_path)  # a kanban.cfg in the working directory would be read in place of a missing one
    if config_file is None:
        (two_project_root / "kanban.cfg").unlink()
    else:
        (two_project_root / "kanban.cfg").write_text(config_file, encoding="utf-8")

    server.main()
    answer = client_of_the_configured_server().get("/health", headers={"Host": "evil.example"})

    assert binds == ["127.0.0.1"]
    assert (answer.status_code, answer.json()["error"]) == (400, "api.host_not_loopback")


@pytest.mark.rule("API-01")
@pytest.mark.parametrize("value", ["on", "yes", "True", "FALSE", "no", "off", "0", "1"])
def test_a_localhost_only_value_other_than_true_or_false_is_refused_and_the_server_starts_on_loopback(
    value: str,
    configure: Configure,
    binds: list[str],
    two_project_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(f"localhost_only = {value}")

    server.main()

    assert binds == ["127.0.0.1"]
    lines = capsys.readouterr().err.splitlines()
    [error] = [line for line in lines if line.startswith("error:")]
    [message] = [line for line in lines if line.startswith("message:")]
    [remedy] = [line for line in lines if line.startswith("remedy:")]
    assert error.split()[1] == "api_config.localhost_only.not_a_boolean"
    assert repr(value) in message and str(two_project_root / "kanban.cfg") in message

    subprocess.run(["bash", "-c", remedy.removeprefix("remedy:").strip()], check=True)
    config = load_api_config()

    assert config.localhost_only is True
    assert "not_a_boolean" not in capsys.readouterr().err


# -- the Host a request names -------------------------------------------------


@pytest.mark.rule("API-01")
@pytest.mark.parametrize("setting", ["", "localhost_only = maybe"], ids=["by-default", "unrecognized-value"])
def test_a_request_naming_a_foreign_host_is_refused_on_every_kind_of_route(
    setting: str, configure: Configure, two_project_root: pathlib.Path
) -> None:
    configure(setting)
    client = client_of_the_configured_server()

    for host in FOREIGN_HOST_HEADERS:
        headers = {"Host": host}
        answers = [
            client.get("/health", headers=headers),
            client.post("/operations/halt", json={"project": PROJECT_A}, headers=headers),
            client.options(
                "/operations/halt",
                headers={
                    **headers,
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "POST",
                },
            ),
        ]
        assert [(answer.status_code, answer.json()["error"]) for answer in answers] == [
            (400, "api.host_not_loopback")
        ] * 3, host
    assert not (two_project_root / "projects" / PROJECT_A / "HALT").exists()


@pytest.mark.rule("API-01")
def test_a_request_naming_a_loopback_host_is_answered(configure: Configure) -> None:
    configure("")
    client = client_of_the_configured_server()

    answers = {host: client.get("/health", headers={"Host": host}).status_code for host in LOOPBACK_HOST_HEADERS}

    assert answers == dict.fromkeys(LOOPBACK_HOST_HEADERS, 200)


@pytest.mark.rule("API-01")
def test_a_server_opened_beyond_loopback_answers_any_host_name(
    configure: Configure,
) -> None:
    configure("localhost_only = false")

    answer = client_of_the_configured_server().get("/health", headers={"Host": "kanban.example:8300"})

    assert answer.status_code == 200


# -- a mutation is JSON -------------------------------------------------------


@pytest.mark.rule("API-01")
@pytest.mark.parametrize("setting", ["", "localhost_only = false"], ids=["loopback-only", "beyond-loopback"])
def test_a_mutation_not_sent_as_json_is_refused_before_routing(
    setting: str, configure: Configure, two_project_root: pathlib.Path
) -> None:
    configure(setting)
    client = client_of_the_configured_server()
    body = f'{{"project": "{PROJECT_A}"}}'

    answers = {
        "a form": client.post("/operations/halt", data={"project": PROJECT_A}),
        "an upload": client.post("/operations/halt", files={"project": PROJECT_A.encode()}),
        "plain text": client.post("/operations/halt", content=body, headers={"Content-Type": "text/plain"}),
        "no type": client.post("/operations/halt", content=body),
        "no such route": client.post("/no-such-route", data={"project": PROJECT_A}),
        "another method": client.delete("/health"),
    }

    refusals = {name: (answer.status_code, answer.json().get("error")) for name, answer in answers.items()}
    assert refusals == dict.fromkeys(answers, (415, "api.content_type_not_json"))
    assert not (two_project_root / "projects" / PROJECT_A / "HALT").exists()


@pytest.mark.rule("API-01")
def test_a_json_mutation_is_run_whatever_the_case_and_parameters_of_its_type(
    configure: Configure, two_project_root: pathlib.Path
) -> None:
    configure("")

    answer = client_of_the_configured_server().post(
        "/operations/halt",
        content=f'{{"project": "{PROJECT_A}"}}',
        headers={"Content-Type": "Application/JSON; charset=utf-8"},
    )

    assert answer.status_code == 200
    assert (two_project_root / "projects" / PROJECT_A / "HALT").exists()


# -- the browser origins allowed ----------------------------------------------


@pytest.mark.rule("API-01")
@pytest.mark.parametrize(
    ("setting", "allowed"),
    [
        ("", {"http://localhost:3000", "https://127.0.0.1"}),
        ("allowed_origins = none", set()),
        ("allowed_origins = http://ui.example:3000", {"http://ui.example:3000"}),
    ],
    ids=["localhost-by-default", "none", "one-exact-origin"],
)
def test_only_an_allowed_origin_gets_a_cross_origin_answer(
    setting: str, allowed: set[str], configure: Configure
) -> None:
    configure(setting)
    client = client_of_the_configured_server()
    origins = [
        "http://localhost:3000",
        "https://127.0.0.1",
        "http://ui.example:3000",
        "http://ui.example",
        "http://localhost.evil.example",
    ]

    answered = {}
    for origin in origins:
        preflight = {"Origin": origin, "Access-Control-Request-Method": "POST"}
        answered[origin] = [
            client.get("/health", headers={"Origin": origin}).headers.get("access-control-allow-origin"),
            client.options("/operations/halt", headers=preflight).headers.get("access-control-allow-origin"),
        ]

    assert answered == {origin: [origin, origin] if origin in allowed else [None, None] for origin in origins}


# -- a config file with a bad line --------------------------------------------


@pytest.mark.rule("CFG-02")
def test_the_first_of_two_values_of_a_repeated_key_or_section_counts(configure: Configure) -> None:
    configure("port = 8399\nport = 8400\nlocalhost_only = true\n[api]\nlocalhost_only = false\nallowed_origins = none")

    config = load_api_config()

    assert (config.port, config.localhost_only, config.allowed_origins) == (8399, True, ())


@pytest.mark.rule("CFG-02")
def test_a_stray_line_in_the_config_file_loses_no_api_setting(
    configure: Configure,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("port = 8399\nstray\nallowed_origins = none")

    config = load_api_config()

    assert (config.port, config.allowed_origins) == (8399, ())
    [notice] = capsys.readouterr().err.splitlines()
    assert "kanban.cfg" in notice


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(b"ask about the port\n[api]\nport = 8399\n", id="stray-line-above-the-first-header"),
        pytest.param(b"# caf\xe9 hours\n[api]\nport = 8399\n", id="byte-not-utf8-in-a-comment"),
    ],
)
def test_a_flaw_outside_the_api_settings_leaves_the_port_read(
    configure: Configure, two_project_root: pathlib.Path, text: bytes
) -> None:
    configure("")
    (two_project_root / "kanban.cfg").write_bytes(text)

    assert load_api_config().port == 8399
