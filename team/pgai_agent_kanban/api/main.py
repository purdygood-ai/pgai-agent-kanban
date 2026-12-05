"""
main.py — uvicorn entrypoint for the pgai-agent-kanban operator API.

Resolves the bind address from kanban.cfg ``[api]`` before starting uvicorn:

  - ``localhost_only = true`` (the default): the configured ``host`` must be
    a loopback address. Anything else exits non-zero with a message naming
    the offending host and the key that widens the bind.
  - ``localhost_only = false``: the server binds every interface
    (``0.0.0.0``), or ``host`` when that names a non-loopback address, and
    prints one warning on stderr that the API has no authentication.

Intended to be invoked by ``scripts/api-server.sh start``, which manages the
process lifecycle (pidfile, log redirection).  Can also be run directly:

    python3 -m pgai_agent_kanban.api.main [--kanban-root PATH]
    # or (dev tree, with team/ on PYTHONPATH):
    python3 -m team.pgai_agent_kanban.api.main [--kanban-root PATH]

``--kanban-root`` is a label, not a setting: the root the server reads is
``PGAI_AGENT_KANBAN_ROOT_PATH`` as before.  ``api-server.sh start`` passes
it so the root shows on the process's command line, which is how
``api-server.sh stop`` and ``status`` tell this install's server from
another install's on the same port.

Security note: no authentication or TLS.  With the default configuration the
loopback bind and the Host-header check are the access control; with
``localhost_only = false`` anyone who can reach the port can change state.
"""

import argparse
import sys

import uvicorn

from .app import _is_loopback, create_app
from .config import ApiConfig, load_api_config

# Every IPv4 interface: what localhost_only = false binds when host names a
# loopback address (the shipped default host).
_ALL_INTERFACES = "0.0.0.0"


def bind_address(cfg: ApiConfig) -> str:
    """Return the address the server binds for *cfg*.

    ``localhost_only`` true: ``cfg.host`` as configured (the start-up check
    in :func:`main` has already refused a non-loopback one).  False:
    ``cfg.host`` when it names a non-loopback address, else every interface.
    """
    if cfg.localhost_only or not _is_loopback(cfg.host):
        return cfg.host
    return _ALL_INTERFACES


def no_authentication_warning(address: str, port: int) -> str:
    """Return the one-line start-up warning for a server bound beyond loopback."""
    return (
        f"WARNING: [api] localhost_only = false -- the API is listening on {address}:{port} "
        "and has no authentication: anyone who can reach this port can read the kanban and "
        "change its state. Set localhost_only = true in kanban.cfg [api] to bind loopback only."
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the command line: ``--kanban-root`` is accepted as a label and not used."""
    parser = argparse.ArgumentParser(prog="python3 -m pgai_agent_kanban.api.main")
    parser.add_argument(
        "--kanban-root",
        default=None,
        help="label naming the kanban root this server belongs to; the root itself "
        "is read from PGAI_AGENT_KANBAN_ROOT_PATH",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Load config, resolve the bind address, and start the uvicorn server.

    *argv* (the command line after the module name) is parsed when given;
    ``None`` parses nothing.  Exits non-zero when ``localhost_only`` is true
    and the configured host is not a loopback address.
    """
    if argv is not None:
        parse_args(argv)
    cfg = load_api_config()

    # Loopback-only guard, while localhost_only is true (the default): the
    # service never binds a routable address unless the operator opted in.
    if cfg.localhost_only and not _is_loopback(cfg.host):
        print(
            f"ERROR: Refusing to start — configured host '{cfg.host}' is not a "
            "loopback address.  The pgai-agent-kanban API must bind to "
            "127.0.0.1 (or another loopback address) while [api] localhost_only "
            "is true.  Access from remote hosts is by SSH tunnel or SOCKS proxy, "
            "or set localhost_only = false in kanban.cfg [api] to bind this address.",
            file=sys.stderr,
        )
        sys.exit(1)

    host = bind_address(cfg)
    if not cfg.localhost_only:
        print(no_authentication_warning(host, cfg.port), file=sys.stderr, flush=True)

    app = create_app(cfg=cfg)

    uvicorn.run(
        app,
        host=host,
        port=cfg.port,
        # Single-worker: the API is a thin shell-out adapter;
        # concurrency beyond one process is not needed and would complicate
        # pidfile management.
        workers=1,
        # Access log to stdout so api-server.sh can redirect to a log file.
        access_log=True,
        # Disable the uvicorn reload feature; the operator restarts via
        # api-server.sh stop && api-server.sh start.
        reload=False,
    )


if __name__ == "__main__":
    main(sys.argv[1:])
