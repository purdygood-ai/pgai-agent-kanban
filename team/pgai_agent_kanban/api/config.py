"""
config.py — API service configuration.

Reads the [api] section from the kanban.cfg INI file.  The kanban root is
resolved from the PGAI_AGENT_KANBAN_ROOT_PATH environment variable via the
canonical resolver in :mod:`pgai_agent_kanban.env`, which the api-server
launcher sources from shell-env before invoking uvicorn.

Configuration keys (all in [api] section of kanban.cfg):

    host   — address the uvicorn server binds to.
              Default: 127.0.0.1
              While localhost_only is true this must be a loopback address;
              the startup guard in main.py refuses to start otherwise.

    localhost_only — true (default): bind a loopback address only and answer
              only requests whose Host header names a loopback host.
              false: bind every interface (0.0.0.0), or host when that
              names a non-loopback address, accept any Host header, and
              warn at start that the API has no authentication.
              Accepts exactly true or false. Any other value (True, yes, no,
              on, off, 1, 0, a typo) is refused: the error contract
              api_config.localhost_only.not_a_boolean, naming the value and
              the file, is printed on stderr and the API stays on loopback
              (true); the server still starts. Blank or absent reads as true.

    allowed_origins — browser origins allowed to make cross-origin requests.
              localhost (default): any http(s)://localhost or
              http(s)://127.0.0.1 origin, any port. none: cross-origin
              access off (no access-control-allow-origin header is sent).
              Otherwise a comma- or space-separated list of exact origins
              (scheme://host[:port]), which may include the word localhost.
              An entry that is not an http(s) origin is dropped with a
              one-line warning on stderr.

    port   — TCP port the uvicorn server listens on.
              Default: 8300

    shell_out_timeout_seconds — seconds a route's operator-script run
              (adapter.shell_out) may take before its process group is
              stopped and the route answers the shell_out.timeout refusal
              (HTTP 504). A non-positive or non-integer value reads as the
              default. Default: 300

Port precedence (highest first):

    1. ``PGAI_API_PORT`` environment variable, when set to an integer.
       A blank value reads as unset; a non-integer value is ignored with a
       one-line warning on stderr.
    2. ``[api] port`` in kanban.cfg (a non-integer value reads as absent, with
       one warning line on stderr naming the file, the key and the value).
    3. The built-in default, 8300.

This module is the only implementation of that precedence.  The server
(main.py) binds the port it returns, and team/scripts/api-server.sh asks
this same function which port to probe for status and stop, so the two
can never disagree.

Temp root (``kanban_temp_root``): what every route uses for the files it
writes or reads under the framework temp root. It is
:func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root` for the route's
kanban root -- the same answer ``pgai_temp_dir`` in team/scripts/lib/temp.sh
gives: PGAI_AGENT_KANBAN_TEMP_DIR when set (team/scripts/api-server.sh exports
the value it resolved), else kanban.cfg ``[paths] tmp_root`` / ``tmp_subdir``
under the kanban root, else the resolver's last resort.

Usage:
    from pgai_agent_kanban.api.config import load_api_config, ApiConfig
    cfg = load_api_config()
    # cfg.host -> "127.0.0.1"
    # cfg.port -> 8300

Command line (what team/scripts/api-server.sh runs to learn the port):
    python3 -m pgai_agent_kanban.api.config port
        Print load_api_config().port. A kanban root or kanban.cfg the loader
        cannot resolve exits 1 with the loader's error on stderr.
"""

import os
import pathlib
import re
import sys
from dataclasses import dataclass, field

# Run by file path (``python3 .../config.py``) or loaded from a file outside
# its package, this module has no parent package and the interpreter puts
# only its own directory on sys.path, so the package imports below would not
# resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# imports resolve from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, shell_quote  # noqa: E402
from pgai_agent_kanban.lib import temp_root  # noqa: E402

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8300
_CFG_FILENAME = "kanban.cfg"
_SECTION = "api"
_PORT_ENV_VAR = "PGAI_API_PORT"
_DEFAULT_SHELL_OUT_TIMEOUT_SECONDS = 300
_DEFAULT_LOCALHOST_ONLY = True
# The allowed_origins word that stands for "any localhost or 127.0.0.1
# origin, any port"; "none" switches cross-origin access off.
LOCALHOST_ORIGINS = "localhost"
_ORIGINS_OFF = "none"
_DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (LOCALHOST_ORIGINS,)
#: The error key of a localhost_only value that is neither true nor false.
LOCALHOST_ONLY_NOT_A_BOOLEAN = "api_config.localhost_only.not_a_boolean"
# An exact browser origin: scheme, host and optional port, no path.
_ORIGIN_RE = re.compile(r"^https?://[^/\s?#]+$", re.IGNORECASE)
# The resolver's last-resort temp root, bound here for readers of this module.
_FALLBACK_TEMP_ROOT = temp_root.FALLBACK_TEMP_ROOT


@dataclass
class ApiConfig:
    """Resolved API configuration values."""

    host: str = field(default=_DEFAULT_HOST)
    port: int = field(default=_DEFAULT_PORT)
    kanban_root: pathlib.Path = field(default_factory=lambda: pathlib.Path("."))
    shell_out_timeout_seconds: int = field(default=_DEFAULT_SHELL_OUT_TIMEOUT_SECONDS)
    localhost_only: bool = field(default=_DEFAULT_LOCALHOST_ONLY)
    allowed_origins: tuple[str, ...] = field(default=_DEFAULT_ALLOWED_ORIGINS)


def kanban_temp_root(kanban_root: "pathlib.Path | str") -> pathlib.Path:
    """Return the framework temp root for *kanban_root*, as ``pgai_temp_dir`` resolves it.

    Delegates to :func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root`
    with *kanban_root* as the explicit root, so its kanban.cfg is the one
    read: PGAI_AGENT_KANBAN_TEMP_DIR when set and non-blank, else
    ``[paths] tmp_root`` joined with ``tmp_subdir``, else the last resort.
    The directory is not created.
    """
    return pathlib.Path(temp_root.resolve_temp_root(kanban_root))


def _positive_int(raw: str, default: int) -> int:
    """*raw* as a positive integer, or *default* when it is not one."""
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


def _parse_localhost_only(raw: str, cfg_path: pathlib.Path) -> bool:
    """*raw*, read from *cfg_path*, as the ``localhost_only`` boolean.

    Only ``true`` and ``false`` are accepted; blank reads as true. Any other
    value -- another case such as ``True``, or ``yes``/``no``, ``on``/``off``,
    ``1``/``0`` -- is refused: the three-line error contract
    (:data:`LOCALHOST_ONLY_NOT_A_BOOLEAN`, naming the key, the value and the
    file, with a remedy that sets the key to ``true``) is printed on stderr
    and the answer is true. A refusal fails toward the narrower exposure and
    never stops the server from starting.
    """
    value = raw.strip()
    if value in ("", "true"):
        return True
    if value == "false":
        return False
    message = (
        f"[{_SECTION}] localhost_only in {cfg_path} is {value!r}, which is not an accepted value; "
        "it must be true or false ('True', 'on', 'yes', 'off', 'no', '1' and '0' are not accepted spellings), "
        "so the API stays on loopback (true)."
    )
    section = f"/^[[:space:]]*\\[{_SECTION}\\]/,/^[[:space:]]*\\[/"
    edit = f"{section} s/^[[:space:]]*localhost_only[[:space:]]*=.*/localhost_only = true/"
    remedy = f"sed -i {shell_quote(edit)} {shell_quote(cfg_path)}"
    # CONVERT (docs/blocking-site-census.md): a value that is neither true nor false is
    # not read as consent to bind beyond loopback. The API stays on loopback and starts;
    # the refusal names the value so the operator can set the key to the spelling it means.
    # CENSUS-ANCHOR: api-config-localhost-only-not-a-boolean-01
    emit_error_contract(LOCALHOST_ONLY_NOT_A_BOOLEAN, message, remedy)
    return True


def parse_allowed_origins(raw: str) -> tuple[str, ...]:
    """*raw* (the ``allowed_origins`` value) as a tuple of allowed origins.

    ``localhost`` (any case) is kept as :data:`LOCALHOST_ORIGINS`; ``none``
    returns the empty tuple (cross-origin access off); every other entry is
    an exact origin, compared without a trailing slash. Entries are split on
    commas and whitespace. An entry that is not an ``http(s)://host[:port]``
    origin can never match a browser's ``Origin`` header, so it is dropped
    with a warning on stderr. A blank value reads as the default.
    """
    entries = [entry for entry in re.split(r"[\s,]+", raw.strip()) if entry]
    if not entries:
        return _DEFAULT_ALLOWED_ORIGINS
    if len(entries) == 1 and entries[0].lower() == _ORIGINS_OFF:
        return ()
    origins: list[str] = []
    for entry in entries:
        if entry.lower() == LOCALHOST_ORIGINS:
            origin = LOCALHOST_ORIGINS
        elif _ORIGIN_RE.match(entry.rstrip("/")):
            origin = entry.rstrip("/")
        else:
            print(
                f"kanban.cfg [{_SECTION}] allowed_origins entry {entry!r} is not an origin; ignoring it. "
                "List origins as scheme://host[:port], e.g. allowed_origins = localhost, http://192.168.1.20:3000",
                file=sys.stderr,
            )
            continue
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)


def _find_kanban_cfg(kanban_root: pathlib.Path) -> pathlib.Path | None:
    """Return the path to kanban.cfg, or None when not found.

    Resolution order (highest precedence first):
      1. ``<kanban_root>/kanban.cfg`` — normal live-install path.
      2. ``./kanban.cfg`` — working-directory fallback for development runs.

    Args:
        kanban_root: Resolved kanban root path from the canonical resolver.
    """
    candidate = kanban_root / _CFG_FILENAME
    if candidate.is_file():
        return candidate

    local_candidate = pathlib.Path(".") / _CFG_FILENAME
    if local_candidate.is_file():
        return local_candidate

    return None


def _port_env_override() -> int | None:
    """Return the port named by ``PGAI_API_PORT``, or None when it does not apply.

    None means "no override": the variable is unset, blank, or not an
    integer.  A non-integer value is reported on stderr (naming the value
    and the fallback) so an operator who mistyped it can see why the
    kanban.cfg port was used instead.
    """
    raw = os.environ.get(_PORT_ENV_VAR, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        print(
            f"{_PORT_ENV_VAR}={raw!r} is not an integer port; ignoring it and "
            f"using kanban.cfg [{_SECTION}] port (default {_DEFAULT_PORT}). "
            f"Set it to a number, e.g. {_PORT_ENV_VAR}=8301, or unset it.",
            file=sys.stderr,
        )
        return None


def load_api_config() -> ApiConfig:
    """Read the [api] section of kanban.cfg and return an ApiConfig.

    Resolves the kanban root through the canonical resolver
    (:func:`pgai_agent_kanban.env.resolve_kanban_root`), then reads the
    ``[api]`` section from ``<kanban_root>/kanban.cfg``.

    When kanban.cfg is absent or the [api] section is missing, all keys fall
    back to their defaults.  This makes the service startable with no
    configuration file present (useful for integration tests).

    ``PGAI_API_PORT``, when set to an integer, overrides the port from
    kanban.cfg (see the module docstring for the full precedence).  A
    kanban.cfg ``[api] port`` that is not an integer is ignored with one
    line on stderr naming the file, the key and the value, and 8300 is used;
    the line is not printed when ``PGAI_API_PORT`` overrides it.

    Each key is read line by line (:func:`pgai_agent_kanban.lib.ini.get_value`),
    as the bash scripts read it: a line that is not a setting, a repeated
    section or key, or a byte that is not UTF-8 costs no other setting; the
    first value of each key counts, and one line on stderr names the file
    and the fault.

    Raises:
        RuntimeError: When ``PGAI_AGENT_KANBAN_ROOT_PATH`` is unset or empty.

    Returns:
        ApiConfig with every field populated: host, port, kanban_root,
        shell_out_timeout_seconds, localhost_only and allowed_origins.
    """
    # The canonical resolver reads PGAI_AGENT_KANBAN_ROOT_PATH, absolutizes,
    # and raises RuntimeError with the fail-loud grammar when unset.
    kanban_root = resolve_kanban_root()

    port_override = _port_env_override()

    cfg_path = _find_kanban_cfg(kanban_root)
    if cfg_path is None:
        return ApiConfig(
            host=_DEFAULT_HOST,
            port=_DEFAULT_PORT if port_override is None else port_override,
            kanban_root=kanban_root,
        )

    def read(key: str, fallback: str) -> str:
        return ini.get_value(cfg_path, _SECTION, key, default=fallback)

    host = read("host", _DEFAULT_HOST).strip()
    port_raw = read("port", str(_DEFAULT_PORT)).strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = _DEFAULT_PORT
        # A valid PGAI_API_PORT wins anyway, so the file's typo changes
        # nothing and is not reported.
        if port_override is None:
            print(
                f"{cfg_path} [{_SECTION}] port {port_raw!r} is not an integer port; "
                f"using {_DEFAULT_PORT}. Set it to a number, e.g. port = 8301.",
                file=sys.stderr,
            )
    shell_out_timeout = _positive_int(read("shell_out_timeout_seconds", ""), _DEFAULT_SHELL_OUT_TIMEOUT_SECONDS)
    localhost_only = _parse_localhost_only(read("localhost_only", ""), cfg_path)
    allowed_origins = parse_allowed_origins(read("allowed_origins", ""))

    if port_override is not None:
        port = port_override

    return ApiConfig(
        host=host,
        port=port,
        kanban_root=kanban_root,
        shell_out_timeout_seconds=shell_out_timeout,
        localhost_only=localhost_only,
        allowed_origins=allowed_origins,
    )


def main(argv: "list[str] | None" = None) -> int:
    """Command line: ``port`` prints the resolved API port; see the module docstring."""
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if args != ["port"]:
        print("usage: python3 -m pgai_agent_kanban.api.config port", file=sys.stderr)
        return 2
    print(load_api_config().port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
