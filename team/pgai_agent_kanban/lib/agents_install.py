"""
agents_install.py — list the installed version's provider agent files and
compare them with each provider's agent home.

install.sh and upgrade.sh stage the agent files a release ships in the
kanban root's ``subagents/`` directory (``STAGING_DIR``): one
``<name>.md`` per agent and the ``MANIFEST.txt`` naming them, one name per
line (``#`` comments stripped, blank lines skipped). The same files are
deployed to every provider; a provider reads them from its *agent home*,
resolved by ``pgai_agent_kanban.lib.provider_home`` (the one provider-home
rule, shared with the bash deploy in ``scripts/lib/subagent_deploy.sh``)::

    claude  $CLAUDE_CONFIG_DIR/agents when CLAUDE_CONFIG_DIR is set and
            non-empty, otherwise $HOME/.claude/agents
    codex   $CODEX_HOME/agents when CODEX_HOME is set and non-empty,
            otherwise $HOME/.codex/agents

Each staged agent named in the manifest whose ``<name>.md`` exists is
compared with ``<home>/<name>.md``:

* ``new``      — no copy in the home;
* ``same``     — the home copy is byte-identical;
* ``changed``  — the home copy differs (an operator may have edited it).

A home copy that cannot be checked because a directory above it cannot be
searched is refused (``agents_install.home_unsearchable``), never read as
``new``. Any other filesystem error while listing -- a staged or home file
that cannot be read, say -- is refused (``agents_install.path_unreadable``)
naming the path the operating system reported, never raised as a traceback.

Listing only reads. Deploying is ``deploy_provider_wrappers`` in
``scripts/lib/subagent_deploy.sh``, which install.sh, upgrade.sh and the
install-agents verb (``scripts/install-agents.sh``) share; this module
reports what that deploy would do and what it left, so the verb's
``--list``, its post-deploy check and GET /agents read one comparison.

Command line::

    python3 -m pgai_agent_kanban.lib.agents_install list [--json] [OPTIONS]
    python3 -m pgai_agent_kanban.lib.agents_install check [--force] [--dry-run]
                                                    [--rerun-command CMD] [OPTIONS]

    python3 team/pgai_agent_kanban/lib/agents_install.py ...   (same, by path)

``list_agents`` and ``check_agents`` are aliases of ``list`` and ``check``,
named for the function each runs, so an operator script calls
``pp_run_ops pgai_agent_kanban.lib.agents_install list_agents ...``.

OPTIONS (list and check):
    --dir DIR           staging directory (default $KANBAN_ROOT/subagents)
    --provider P        claude, codex or all (default all)
    --claude-home DIR   override the claude agent home
    --codex-home DIR    override the codex agent home
    --skip-missing-cli  leave out each provider whose CLI binary is not on PATH
check only:
    --force             the deploy was asked to overwrite changed files
    --dry-run           the deploy only reported; predict its outcome
    --rerun-command CMD the command that re-runs the caller; the remedy for
                        a changed file left as is appends --force to it

``check`` prints one ``<provider>: <home>`` line per provider and one line
per agent file saying what the deploy did (or, with ``--dry-run``, would
do), then exits 0 when every file is current, 3 when a changed file was
left as is because ``--force`` was not given (``--dry-run`` predicts the
same), and 1 when a file the deploy should have written still differs. A
missing staging directory or manifest lists every provider with no agents;
a staging path that exists but is not a directory, one beneath a path that is
not a directory, one beneath a directory that cannot be searched, a
manifest that cannot be read, a provider agent home beneath a directory
that cannot be searched, and any other path the listing cannot read are
usage errors.

Exit codes: 0 done (``list`` always, after a usage check); 1 a file was not
written; 2 usage error; 3 a changed file was left as is.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import stat
import sys
from collections.abc import Iterable, Mapping

# Started by file path (python3 .../lib/agents_install.py) there is no parent
# package: put the package root this file sits in -- the directory holding
# pgai_agent_kanban/ -- at the front of sys.path so the imports below resolve
# from the same tree, never another. Imported as a package member, sys.path
# is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command, shell_quote  # noqa: E402
from pgai_agent_kanban.lib.provider_home import provider_home_dir  # noqa: E402
from pgai_agent_kanban.lib.provider_install import (  # noqa: E402
    absolute_path,
    emit_usage,
    oserror_refusal,
    probe_path,
    providers_missing_cli,
    render_list_json,
    unsearchable_refusal,
)
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.ops.errors import ContractError  # noqa: E402

__all__ = [
    "AgentEntry",
    "AgentsListing",
    "AgentsUsageError",
    "EXIT_CHANGED_LEFT",
    "EXIT_NOT_WRITTEN",
    "EXIT_OK",
    "EXIT_USAGE",
    "INSTALLED_RECORD",
    "MANIFEST_FILE",
    "PROVIDERS",
    "ProviderListing",
    "STAGING_DIR",
    "STATE_CHANGED",
    "STATE_NEW",
    "STATE_SAME",
    "compare_agent_file",
    "list_agents",
    "main",
    "provider_agents_home",
    "providers_missing_cli",
    "read_manifest_names",
    "render_check_text",
    "render_list_json",
    "render_list_text",
]

PROVIDERS: tuple[str, ...] = ("claude", "codex")
# Directly under a kanban root: the staging directory install and upgrade
# deposit the shipped agent files into, the manifest inside it, and the
# record of the names last deployed to a provider home.
STAGING_DIR = "subagents"
MANIFEST_FILE = "MANIFEST.txt"
INSTALLED_RECORD = ".installed-subagents"

STATE_NEW = "new"
STATE_SAME = "same"
STATE_CHANGED = "changed"

EXIT_OK = 0
EXIT_NOT_WRITTEN = 1
EXIT_USAGE = 2
EXIT_CHANGED_LEFT = 3

_OWN_FILE = pathlib.Path(__file__).resolve()
# The install-agents verb, self-located: team/scripts/ in the dev tree and
# scripts/ in the live install both sit two levels above this file's lib/.
_VERB_SCRIPT = _OWN_FILE.parents[2] / "scripts" / "install-agents.sh"


class AgentsUsageError(ContractError):
    """A request the module cannot act on (a usage error, exit 2), carrying
    its dual-channel ``error``, ``message`` and ``remedy``."""


@dataclasses.dataclass(frozen=True)
class AgentEntry:
    """One staged agent file compared with its copy in a provider home."""

    provider: str
    name: str
    source: pathlib.Path
    dest: pathlib.Path
    state: str

    def to_dict(self) -> dict:
        """The entry as the list output renders it: ``name`` and ``state``."""
        return {"name": self.name, "state": self.state}


@dataclasses.dataclass(frozen=True)
class ProviderListing:
    """Every staged agent file of one provider, compared with its home."""

    provider: str
    home: pathlib.Path
    entries: tuple[AgentEntry, ...]

    def to_dict(self) -> dict:
        """The provider as the list output renders it: ``agents`` (each
        entry's :meth:`AgentEntry.to_dict`), its ``home`` path and its
        ``provider`` name."""
        return {
            "agents": [e.to_dict() for e in self.entries],
            "home": str(self.home),
            "provider": self.provider,
        }


@dataclasses.dataclass(frozen=True)
class AgentsListing:
    """The whole list: the staging directory and one listing per provider,
    providers in ``PROVIDERS`` order, agents in manifest order."""

    source: pathlib.Path
    providers: tuple[ProviderListing, ...]

    def to_dict(self) -> dict:
        """The whole list as JSON-ready data: ``providers`` and ``source`` --
        the object ``--list --json`` prints and GET /agents returns."""
        return {
            "providers": [p.to_dict() for p in self.providers],
            "source": str(self.source),
        }


def provider_agents_home(provider: str, env: Mapping[str, str] | None = None) -> pathlib.Path:
    """Return the directory *provider*'s CLI reads agent files from:
    :func:`pgai_agent_kanban.lib.provider_home.provider_home_dir` with kind
    ``agents``, the directory ``provider_agents_dir`` deploys to."""
    return provider_home_dir(provider, "agents", env)


def _requested_providers(provider: str) -> tuple[str, ...]:
    """``all`` is every known provider; a known name is itself."""
    if provider == "all":
        return PROVIDERS
    if provider in PROVIDERS:
        return (provider,)
    raise AgentsUsageError(
        "agents_install.unknown_provider",
        f"provider {provider!r} is not one of: {', '.join(PROVIDERS)}, all.",
        module_file_command(_OWN_FILE, "list", "--provider", "all"),
    )


def read_manifest_names(path: str | os.PathLike[str]) -> list[str]:
    """Return the agent names *path* lists, in order: ``#`` comments
    stripped, surrounding whitespace trimmed, blank lines skipped -- the
    rule ``deploy_read_names`` applies. A missing file lists nothing.

    Raises:
        AgentsUsageError: *path* cannot be read as UTF-8 text for any
            reason but its absence -- a directory, a path beneath a regular
            file, no read permission (``agents_install.manifest_unreadable``).
    """
    path = pathlib.Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise AgentsUsageError(
            "agents_install.manifest_unreadable",
            f"the agent manifest {path} could not be read ({exc}), so no agent files can be listed.",
            f"ls -ld {shell_quote(str(path))}",
        ) from exc
    names = []
    for line in text.splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            names.append(name)
    return names


def _probe_staging(path: pathlib.Path, source_dir: pathlib.Path) -> os.stat_result | None:
    """``stat`` *path* (a staging path or one of its ancestors): its result,
    or ``None`` when nothing is there. Unlike ``Path.exists()``, an error
    that does not mean absence is refused rather than raised raw.

    Raises:
        AgentsUsageError: *path* cannot be checked -- most often because a
            directory above it cannot be searched
            (``agents_install.source_unsearchable``).
    """
    refusal = unsearchable_refusal(
        AgentsUsageError,
        "agents_install.source_unsearchable",
        f"the agent staging path {source_dir}",
        "no agent files can be listed",
    )
    return probe_path(path, refusal)


def _non_directory_ancestor(path: pathlib.Path) -> pathlib.Path | None:
    """The nearest existing ancestor of *path* when it is not a directory
    (so nothing beneath it can exist), otherwise ``None``.

    Raises:
        AgentsUsageError: an ancestor cannot be checked
            (``agents_install.source_unsearchable``).
    """
    for parent in path.parents:
        found = _probe_staging(parent, path)
        if found is not None:
            return None if stat.S_ISDIR(found.st_mode) else parent
    return None


def compare_agent_file(source: str | os.PathLike[str], installed: str | os.PathLike[str]) -> str:
    """``new`` when *installed* is not a file, ``same`` when it is
    byte-identical to *source*, otherwise ``changed``.

    Raises:
        AgentsUsageError: *installed* cannot be checked -- most often
            because a directory above it, in or above the provider agent
            home, cannot be searched (``agents_install.home_unsearchable``).
    """
    installed = pathlib.Path(installed)
    refusal = unsearchable_refusal(
        AgentsUsageError,
        "agents_install.home_unsearchable",
        f"the provider agent home copy {installed} of the staged {source}",
        "no agent files can be listed",
    )
    found = probe_path(installed, refusal)
    if found is None or not stat.S_ISREG(found.st_mode):
        return STATE_NEW
    return STATE_SAME if pathlib.Path(source).read_bytes() == installed.read_bytes() else STATE_CHANGED


def list_agents(
    source_dir: str | os.PathLike[str],
    *,
    provider: str = "all",
    homes: Mapping[str, str | os.PathLike[str]] | None = None,
    exclude: Iterable[str] = (),
    env: Mapping[str, str] | None = None,
) -> AgentsListing:
    """List every staged agent file per provider with its state in that
    provider's home.

    The agents are the names ``<source_dir>/MANIFEST.txt`` lists whose
    ``<name>.md`` exists in *source_dir* (the files the deploy copies); a
    missing staging directory or manifest lists every requested provider
    with no agents, while a staging path that exists but is not a directory,
    one beneath a path that is not a directory, one beneath a directory that
    cannot be searched, a manifest that cannot be read, a provider agent
    home beneath a directory that cannot be searched, and any other path the
    listing cannot read are refused.
    Listing only reads: nothing is created or written.

    Args:
        source_dir: the staging directory.
        provider:   ``claude``, ``codex`` or ``all``.
        homes:      per-provider agent-home overrides; others resolve
                    through :func:`provider_agents_home` with *env*.
        exclude:    providers to leave out (a provider whose CLI is absent).
        env:        environment for home resolution (default ``os.environ``).

    Raises:
        AgentsUsageError: an unknown provider
            (``agents_install.unknown_provider``), a *source_dir* that
            exists but is not a directory
            (``agents_install.source_not_directory``), a *source_dir*
            beneath an existing path that is not a directory
            (``agents_install.source_beneath_file``), a *source_dir* that
            cannot be checked because a directory above it cannot be
            searched (``agents_install.source_unsearchable``), a manifest
            that exists but cannot be read
            (``agents_install.manifest_unreadable``), a staged agent's
            copy in a provider agent home that cannot be checked because a
            directory above it cannot be searched
            (``agents_install.home_unsearchable``), or any other ``OSError``
            raised while listing -- a staged or home file that cannot be
            read, say -- naming the path the operating system reported, or
            *source_dir* when it reports none
            (``agents_install.path_unreadable``). No ``OSError`` leaves raw.
    """
    with oserror_refusal(
        AgentsUsageError, "agents_install.path_unreadable", source_dir, "no agent files can be listed"
    ):
        requested = _requested_providers(provider)
        source_dir = absolute_path(source_dir)
        found = _probe_staging(source_dir, source_dir)
        if found is not None and not stat.S_ISDIR(found.st_mode):
            raise AgentsUsageError(
                "agents_install.source_not_directory",
                f"the agent staging path {source_dir} exists but is not a directory, so no agent files can be listed.",
                f"ls -ld {shell_quote(str(source_dir))}",
            )
        blocker = _non_directory_ancestor(source_dir)
        if blocker is not None:
            raise AgentsUsageError(
                "agents_install.source_beneath_file",
                f"the agent staging path {source_dir} lies beneath {blocker}, which is not a directory, "
                "so no agent files can be listed.",
                f"ls -ld {shell_quote(str(blocker))}",
            )
        names = [n for n in read_manifest_names(source_dir / MANIFEST_FILE) if (source_dir / f"{n}.md").is_file()]
        excluded = set(exclude)
        homes = homes or {}
        listings = []
        for prov in requested:
            if prov in excluded:
                continue
            home = absolute_path(homes[prov] if homes.get(prov) else provider_agents_home(prov, env))
            entries = tuple(
                AgentEntry(prov, n, src, home / src.name, compare_agent_file(src, home / src.name))
                for n in names
                for src in (source_dir / f"{n}.md",)
            )
            listings.append(ProviderListing(prov, home, entries))
        return AgentsListing(source_dir, tuple(listings))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_list_text(listing: AgentsListing) -> list[str]:
    """The list as text: one ``<provider>: <home>`` header per provider, then
    one ``  <state>  <name>`` line per agent file, or a ``(no agents staged
    in <source>)`` line."""
    lines = []
    for prov in listing.providers:
        lines.append(f"{prov.provider}: {prov.home}")
        if not prov.entries:
            lines.append(f"  (no agents staged in {listing.source})")
        for e in prov.entries:
            lines.append(f"  {e.state:<8} {e.name}")
    return lines


# What the deploy did with a file in each state, (done, dry-run), by whether
# --force was given.
_CHECK_WORDS = {
    (STATE_NEW, False): ("not written", "would install"),
    (STATE_NEW, True): ("not written", "would install"),
    (STATE_SAME, False): ("current", "same"),
    (STATE_SAME, True): ("current", "same"),
    (STATE_CHANGED, False): ("changed, left as is", "changed, would leave as is"),
    (STATE_CHANGED, True): ("not written", "would overwrite"),
}


def render_check_text(listing: AgentsListing, *, force: bool, dry_run: bool) -> list[str]:
    """The deploy's outcome (or, in a dry run, its plan) as text: one
    ``<provider>: <home>`` header per provider, then one ``  <name>: <what
    happened>`` line per agent file."""
    lines = []
    prefix = "[dry-run] " if dry_run else ""
    for prov in listing.providers:
        lines.append(f"{prefix}{prov.provider}: {prov.home}")
        if not prov.entries:
            lines.append(f"  (no agents staged in {listing.source})")
        for e in prov.entries:
            lines.append(f"  {e.name}: {_CHECK_WORDS[(e.state, force)][1 if dry_run else 0]}")
    return lines


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _listing_from_args(args: argparse.Namespace) -> AgentsListing:
    """Build the listing a list or check run asks for."""
    if args.dir:
        source = args.dir
    else:
        try:
            source = str(resolve_kanban_root() / STAGING_DIR)
        except RuntimeError as exc:
            raise AgentsUsageError(
                "agents_install.source_unset",
                f"no --dir was given and the default $KANBAN_ROOT/{STAGING_DIR} cannot be resolved ({exc}).",
                module_file_command(_OWN_FILE, args.verb, "--dir", STAGING_DIR),
            ) from exc
    homes = {p: v for p, v in (("claude", args.claude_home), ("codex", args.codex_home)) if v}
    exclude = providers_missing_cli(_requested_providers(args.provider)) if args.skip_missing_cli else []
    return list_agents(source, provider=args.provider, homes=homes, exclude=exclude)


def _cmd_list(args: argparse.Namespace) -> int:
    try:
        listing = _listing_from_args(args)
    except AgentsUsageError as exc:
        return emit_usage(exc)
    if args.json:
        sys.stdout.write(render_list_json(listing))
    else:
        for line in render_list_text(listing):
            print(line)
    return EXIT_OK


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        listing = _listing_from_args(args)
    except AgentsUsageError as exc:
        return emit_usage(exc)
    for line in render_check_text(listing, force=args.force, dry_run=args.dry_run):
        print(line)
    entries = [e for p in listing.providers for e in p.entries]
    if not args.dry_run:
        unwritten = [e for e in entries if e.state == STATE_NEW or (args.force and e.state == STATE_CHANGED)]
        if unwritten:
            names = ", ".join(f"{e.provider}/{e.name}" for e in unwritten)
            # BLOCK-WORTHY: a deploy that reports success while an agent file
            # it should have written is missing or stale leaves the provider
            # CLI running another version's agent unseen.
            emit_error_contract(
                "agents_install.not_written",
                f"{names} still differ from the staged copy after the deploy; the agent home could not be written.",
                f"ls -ld {shell_quote(str(unwritten[0].dest.parent))}",
            )
            # CENSUS-ANCHOR: agents-install-not-written-01
            return EXIT_NOT_WRITTEN
    left = [] if args.force else [e for e in entries if e.state == STATE_CHANGED]
    if left:
        names = ", ".join(f"{e.provider}/{e.name}" for e in left)
        remedy = (
            f"{args.rerun_command} --force"
            if args.rerun_command
            else f"{shell_quote(str(_VERB_SCRIPT))} --provider {args.provider} --force"
        )
        # BLOCK-WORTHY: an operator may have edited their installed copy; it
        # is overwritten only on an explicit --force. Every other agent file
        # was still deployed.
        emit_error_contract(
            "agents_install.changed_left",
            f"{names} differ from the installed version's copy and were left as is; "
            "re-run with --force to overwrite them.",
            remedy,
        )
        # CENSUS-ANCHOR: agents-install-changed-left-01
        return EXIT_CHANGED_LEFT
    return EXIT_OK


def _add_source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dir",
        metavar="DIR",
        default=None,
        help=f"Staging directory holding {MANIFEST_FILE} and one NAME.md per agent "
        f"(default: $KANBAN_ROOT/{STAGING_DIR}).",
    )
    parser.add_argument(
        "--provider",
        choices=(*PROVIDERS, "all"),
        default="all",
        help="Which provider homes to read (default: all).",
    )
    parser.add_argument("--claude-home", metavar="DIR", default=None, help="Override the claude agent home.")
    parser.add_argument("--codex-home", metavar="DIR", default=None, help="Override the codex agent home.")
    parser.add_argument(
        "--skip-missing-cli",
        action="store_true",
        help="Leave out each provider whose CLI binary is not on PATH.",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agents_install",
        description="List the staged provider agent files and compare them with each provider's agent home. "
        "Exit codes: 0 done, 1 a file was not written, 2 usage error, 3 a changed file was left as is.",
    )
    sub = parser.add_subparsers(dest="verb", metavar="VERB", required=True)

    p_list = sub.add_parser(
        "list", aliases=["list_agents"], help="List each staged agent file per provider as new, same or changed."
    )
    _add_source_options(p_list)
    p_list.add_argument("--json", action="store_true", help="Print the list as JSON (keys sorted).")
    p_list.set_defaults(func=_cmd_list)

    p_check = sub.add_parser(
        "check", aliases=["check_agents"], help="Report what a deploy did with each agent file; refuse what it left."
    )
    _add_source_options(p_check)
    p_check.add_argument("--force", action="store_true", help="The deploy was asked to overwrite changed files.")
    p_check.add_argument("--dry-run", action="store_true", help="The deploy only reported; predict its outcome.")
    p_check.add_argument(
        "--rerun-command",
        metavar="CMD",
        default="",
        help="The command that re-runs the caller; the changed-file remedy appends --force to it.",
    )
    p_check.set_defaults(func=_cmd_check)
    return parser


# Command-line entry point: returns the chosen verb's exit code; argparse
# exits 2 on a usage error and 0 on --help.
main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
