#!/usr/bin/env python3
"""
fake_container_engine.py — a scenario-driven stand-in for docker / podman.

Tests of the container lifecycle scripts must never start a real container.
This file is both:

* **the fake engine** — run as ``docker`` or ``podman`` (through the wrapper
  :class:`FakeEngine` writes onto a test-controlled PATH), it appends every
  invocation to a JSON-lines log and answers from a per-test *scenario*
  file, which it also updates, so a sequence of calls behaves like one
  engine (``run`` creates a container that the next ``container inspect``
  reports running; ``stop`` then ``rm`` make it absent); and
* **the helpers a test imports** to set it up and read it back:
  :class:`FakeEngine`, the scenario builders :func:`container`,
  :func:`bind_mount`, :func:`scheduler_process`, :func:`agent_process` and
  :func:`wake_driver_process`, and :func:`install_fake_crontab`.

Typical use::

    engine = FakeEngine(tmp_path / "engine", scenario={
        "images": ["pgai-kanban:latest"],
        "containers": {"pgai-kanban": container(
            processes=[scheduler_process(40, kanban_root),
                       agent_process(77, task_id, exits_after_polls=2)])},
    })
    env = build_scrubbed_env(home_dir=..., extra_path_dirs=[engine.bin_dir])
    ...run the script under test...
    assert ["stop", "pgai-kanban"] in engine.calls()

Scenario format (JSON; every key optional)::

    {
      "images": ["pgai-kanban:latest"],          # what image inspect / run find
      "containers": {
        "<name>": {
          "status": "running" | "exited" | "created",
          "image": "pgai-kanban:latest",
          "started_at": "2026-10-11T07:00:00Z",
          "processes": [{"pid": 1, "args": "bash -l",
                         "session": "pseudocron",     # tmux session it runs in
                         "exits_after_polls": 2}],    # gone after 2 'ps' polls
          "tmux_sessions": ["pseudocron"],
          "mounts": [{"Type": "bind", "Source": "/h",  # [container] inspect's
                      "Destination": "/h"}],           # Mounts list (default [])
          "env": ["PGAI_AGENT_KANBAN_ROOT_PATH=/k"]    # its Config.Env (a detached
                                                       # run records its -e values)
        }
      },
      "scheduler": {"log": "<kanban root>/logs/pseudocron.log",
                    "fires": true,               # what a scheduler start writes
                    "refused": false},           # true: refused on its lock, exits
      "image_meta": {"pgai-kanban:latest": {"id": "sha256:...",
                                            "created": "2026-10-11T07:00:00Z",
                                            "entrypoint": ["/entrypoint.sh"]}},
      "build_failures": ["rocky9"],              # or {"rocky9": {"exit": 1, "stderr": "...", "untagged": 2}}
      "build_cache": ["<record id>"],            # what buildx du lists and buildx prune removes
      "build_cache_per_build": 2,                # records every build (passing or failing) adds
      "layers_per_build": 2,                     # untagged images a passing build leaves (podman's cache)
      "untagged": [{"id": "sha256:...",          # images with no tag; one no other
                    "parent": "sha256:..."}],    # names as parent is dangling
      "run_stdout": ["{env:HOME}", "OK"],        # what a foreground run prints
      "tmux_new_error": "duplicate session: x",  # every 'tmux new' in a container fails so
      "failures": {"<command>": {"exit": 125, "stderr": "...", "stdout": ""}}
    }

``image_meta`` gives an image its ID, creation time and configured
entrypoint; an image without an entry has an ID derived from its name (so
two names never share one), the creation time ``2026-10-11T07:00:00Z`` and
the kanban entrypoint ``["/entrypoint.sh"]`` (``null`` configures none). Two
tags name the same image when their IDs are equal; ``tag`` carries the
entrypoint to the new name, and an image ``build`` makes has the kanban
entrypoint. ``image inspect`` and ``[container] inspect`` report it as
``Config.Entrypoint`` -- a container's is its image's unless its scenario
entry sets ``"entrypoint"``.

``failures`` forces a command to fail before it does anything. Its keys are
the command as the engine names it, with a leading ``container`` dropped:
``inspect``, ``image inspect``, ``ps``, ``run``, ``stop``, ``rm``,
``start``, ``kill``, ``build``, ``tag``, ``exec`` (every exec) or
``exec <program>`` (one program inside the container, e.g. ``exec ps``).
``build_failures`` fails only the builds of the flavors it names (the
flavor is the folder holding the ``-f`` Dockerfile), with exit 1 unless an
entry says otherwise; an entry's ``untagged: N`` leaves a chain of N
untagged images behind, each the parent of the next, as a failed layered
build does. ``untagged`` holds images with no tag: ``images --filter
dangling=true`` lists the ID of each one no other untagged image names as
its parent (so removing the last of a chain makes its parent dangling), and
``rmi ID`` removes one, refusing one that is still a parent. A foreground
(not detached) ``run`` prints the ``run_stdout`` lines, with ``{env:NAME}``
replaced by the value the run's ``-e NAME=VALUE`` gives (empty when none).

``build_cache`` holds the engine's build cache record IDs. Every ``build``
adds ``build_cache_per_build`` new records (default none), and a passing
build also leaves ``layers_per_build`` untagged images (default none).
``buildx du --format json`` prints one JSON object per record (``ID``,
``Size``); ``buildx prune --force --filter id=ID`` removes the records whose
ID matches every ``id=`` filter, and with no ``id=`` filter removes them all.
``system df --format TEMPLATE`` prints one row each for ``Images``,
``Containers``, ``Local Volumes`` and ``Build Cache`` (``{{.Type}}``,
``{{.Size}}``; each build cache record counts 1MB).

Commands answered: ``[container] inspect`` (also ``--format`` with
``{{.Path}}`` and ``{{json .}}`` templates), ``image inspect``,
``ps`` / ``container ls`` (``-a``, ``-q``, ``--filter name=``,
``--format``), ``images`` / ``image ls`` (``--filter reference=PATTERN``;
``--filter dangling=true``; ``--format`` with ``{{.Repository}}``,
``{{.Tag}}``, ``{{.ID}}`` and ``{{.CreatedAt}}``; ``-q`` with no filter the
ID of each tagged image and each dangling one, ``-a -q`` every untagged one
instead of the dangling ones; otherwise one image name per line),
``run``, ``start``, ``stop``, ``kill``, ``rm``, ``exec``, ``version``,
``info``, ``build`` (adds every ``-t`` tag to ``images`` as one new image,
unless the scenario fails it), ``buildx du`` / ``buildx prune`` / ``system df``
(the build cache, above), ``tag SOURCE TARGET`` (TARGET names
SOURCE's image), ``rmi`` / ``image rm`` (removes the tags) and ``pull``
(only records and succeeds: nothing is fetched). Inside
``exec`` the fake answers ``ps`` (always ``pid args`` rows with no header,
the ``ps -eo pid=,args=`` shape), ``tmux new|new-session -s S CMD``,
``tmux has-session -t S``, ``tmux kill-session -t S``, ``pkill [-f]
PATTERN``, ``kill [-SIG] PID...`` and ``bash|sh -c 'CMD'`` (re-read as
CMD); any other program succeeds with no output. A tmux session whose
command names ``pseudocron.py`` starts a scheduler process and, when the
scenario's ``scheduler.log`` is set, appends pseudocron's startup banner
and -- when ``scheduler.fires`` is true -- one ``fired (minute=NN)`` line.
With ``scheduler.refused`` true the start is refused the way another
scheduler of the root holding the lock refuses it: the log gets a
``pseudocron.already_running`` line, and neither the process nor its session
stays.
Any other engine command fails with exit 125 naming itself, so a script
reaching for something the fake does not model is told so.

Log format: one JSON object per invocation,
``{"engine": "docker", "argv": [...], "command": "inspect"}``.
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shlex
import stat
import sys
import tempfile
from collections.abc import Iterable

ENV_SCENARIO = "PGAI_FAKE_ENGINE_SCENARIO"
ENV_LOG = "PGAI_FAKE_ENGINE_LOG"
ENV_NAME = "PGAI_FAKE_ENGINE_NAME"

UNSUPPORTED_EXIT = 125

# `run` options that take a value (as a separate argument). Anything else
# starting with '-' is a flag, or carries its value after '='.
_RUN_VALUE_OPTIONS = frozenset(
    {
        "-v",
        "--volume",
        "-e",
        "--env",
        "--name",
        "-w",
        "--workdir",
        "-u",
        "--user",
        "--entrypoint",
        "-p",
        "--publish",
        "--mount",
        "--network",
        "--net",
        "--restart",
        "-l",
        "--label",
        "-h",
        "--hostname",
        "--env-file",
        "--tmpfs",
        "--cap-add",
        "--cap-drop",
        "--security-opt",
        "--pid",
        "--ipc",
        "--userns",
        "--add-host",
        "--device",
        "--log-driver",
        "--log-opt",
        "-m",
        "--memory",
        "--cpus",
        "--shm-size",
        "--stop-timeout",
        "--stop-signal",
        "--platform",
        "--pull",
        "--cidfile",
        "--group-add",
        "--ulimit",
        "--health-cmd",
        "--label-file",
    }
)
_EXEC_VALUE_OPTIONS = frozenset({"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file"})


# ---------------------------------------------------------------------------
# Test-side helpers
# ---------------------------------------------------------------------------


def container(
    *,
    status: str = "running",
    image: str = "pgai-kanban:latest",
    started_at: str = "2026-10-11T07:00:00Z",
    processes: Iterable[dict] = (),
    tmux_sessions: Iterable[str] = (),
    mounts: Iterable[dict] = (),
    env: Iterable[str] = (),
) -> dict:
    """A scenario container entry. A running container always has pid 1
    (``bash -l``, what the image's entrypoint leaves running); a scheduler
    process in *processes* puts its tmux session in ``tmux_sessions``.
    *mounts* (built with :func:`bind_mount`) is what ``inspect`` reports as
    the container's ``Mounts``, and *env* (``NAME=value`` strings) as its
    ``Config.Env``; an entry without either carries no key for it."""
    procs = [dict(p) for p in processes]
    if status == "running" and not any(p.get("pid") == 1 for p in procs):
        procs.insert(0, {"pid": 1, "args": "bash -l"})
    sessions = list(tmux_sessions)
    for proc in procs:
        session = proc.get("session")
        if session and session not in sessions:
            sessions.append(session)
    entry = {
        "status": status,
        "image": image,
        "started_at": started_at,
        "processes": procs if status == "running" else [],
        "tmux_sessions": sessions if status == "running" else [],
    }
    if mounts:
        entry["mounts"] = [dict(m) for m in mounts]
    if env:
        entry["env"] = list(env)
    return entry


def bind_mount(destination: os.PathLike | str, source: os.PathLike | str | None = None) -> dict:
    """A ``Mounts`` entry as docker reports a ``-v SOURCE:DESTINATION`` bind
    mount; *source* defaults to *destination* (the same path on both sides)."""
    return {
        "Type": "bind",
        "Source": str(source if source is not None else destination),
        "Destination": str(destination),
        "Mode": "",
        "RW": True,
        "Propagation": "rprivate",
    }


def scheduler_process(pid: int, kanban_root: os.PathLike | str) -> dict:
    """A pseudocron scheduler process running in the ``pseudocron`` tmux session."""
    return {
        "pid": pid,
        "args": f"python3 {pathlib.Path(kanban_root) / 'scripts' / 'pseudocron.py'}",
        "session": "pseudocron",
    }


def agent_process(
    pid: int,
    task_id: str,
    *,
    provider: str = "claude",
    exits_after_polls: int | None = None,
) -> dict:
    """An agent CLI process working *task_id*; with *exits_after_polls* it
    is listed by that many ``exec ... ps`` polls and gone after them."""
    proc = {
        "pid": pid,
        "args": f"{provider} -p Use the subagent to process the kanban task at /k/tasks/{task_id}",
    }
    if exits_after_polls is not None:
        proc["exits_after_polls"] = int(exits_after_polls)
    return proc


def wake_driver_process(
    pid: int,
    kanban_root: os.PathLike | str,
    *,
    script: str = "wake-batch.sh",
    args: str = "--agent=coder --sleep=0",
    exits_after_polls: int | None = None,
) -> dict:
    """A wake script (*script* under ``<kanban_root>/scripts``) running as
    its ``#!/usr/bin/env bash`` line starts it; with *exits_after_polls* it
    is listed by that many ``exec ... ps`` polls and gone after them."""
    proc = {
        "pid": pid,
        "args": f"bash {pathlib.Path(kanban_root) / 'scripts' / script} {args}".rstrip(),
    }
    if exits_after_polls is not None:
        proc["exits_after_polls"] = int(exits_after_polls)
    return proc


def _write_executable(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class FakeEngine:
    """A fake engine installed as ``<root>/bin/<name>``.

    ``root`` holds ``scenario.json`` (the engine's state, rewritten by the
    fake as commands change it) and ``calls.jsonl`` (one line per
    invocation). Put :attr:`bin_dir` first on the subprocess PATH.
    """

    def __init__(self, root: os.PathLike | str, *, name: str = "docker", scenario: dict | None = None):
        self.root = pathlib.Path(root)
        self.name = name
        self.bin_dir = self.root / "bin"
        self.scenario_path = self.root / "scenario.json"
        self.log_path = self.root / "calls.jsonl"
        self.root.mkdir(parents=True, exist_ok=True)
        self.set_scenario(scenario or {})
        _write_executable(
            self.bin_dir / name,
            "#!/usr/bin/env bash\n"
            f"# Fake {name} for tests: answers from {self.scenario_path.name}, logs to {self.log_path.name}.\n"
            f"export {ENV_SCENARIO}={shlex.quote(str(self.scenario_path))}\n"
            f"export {ENV_LOG}={shlex.quote(str(self.log_path))}\n"
            f"export {ENV_NAME}={shlex.quote(name)}\n"
            f'exec {shlex.quote(sys.executable)} {shlex.quote(str(pathlib.Path(__file__).resolve()))} "$@"\n',
        )

    @property
    def executable(self) -> pathlib.Path:
        return self.bin_dir / self.name

    def set_scenario(self, scenario: dict) -> None:
        self.scenario_path.write_text(json.dumps(scenario, indent=2), encoding="utf-8")

    def scenario(self) -> dict:
        return json.loads(self.scenario_path.read_text(encoding="utf-8"))

    def records(self) -> list[dict]:
        """Every logged invocation, oldest first."""
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def calls(self) -> list[list[str]]:
        """The argv (without the engine name) of every invocation, oldest first."""
        return [record["argv"] for record in self.records()]

    def commands(self) -> list[str]:
        """The command key of every invocation (``run``, ``exec ps`` ...)."""
        return [record["command"] for record in self.records()]


def install_fake_crontab(bin_dir: os.PathLike | str, text: str | None) -> pathlib.Path:
    """Install a ``crontab`` stub in *bin_dir* whose ``-l`` prints *text*.

    *text* ``None`` behaves like a user with no crontab (``no crontab for
    <user>`` on stderr, exit 1). Every other use (installing or removing a
    crontab) changes nothing, is refused with exit 1, and is recorded in
    ``<bin_dir>/crontab-calls.log`` beside every ``-l``.
    """
    bin_dir = pathlib.Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    body = bin_dir / "crontab.txt"
    calls = bin_dir / "crontab-calls.log"
    if text is None:
        body.unlink(missing_ok=True)
    else:
        body.write_text(text, encoding="utf-8")
    path = bin_dir / "crontab"
    _write_executable(
        path,
        "#!/usr/bin/env bash\n"
        "# Fake crontab for tests: lists a fixed crontab, changes nothing.\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(calls))}\n"
        'if [[ "$*" == "-l" ]]; then\n'
        f"    if [[ -f {shlex.quote(str(body))} ]]; then cat {shlex.quote(str(body))}; exit 0; fi\n"
        '    echo "no crontab for ${USER:-user}" >&2; exit 1\n'
        "fi\n"
        'echo "fake crontab: only -l is supported; refused: $*" >&2\n'
        "exit 1\n",
    )
    return path


# ---------------------------------------------------------------------------
# Engine side
# ---------------------------------------------------------------------------


class _Exit(Exception):
    def __init__(self, code: int, stdout: str = "", stderr: str = ""):
        super().__init__(code)
        self.code, self.stdout, self.stderr = code, stdout, stderr


def _fake_id(name: str) -> str:
    """A stable 64-hex container ID for *name* (the same in every call)."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


#: The creation time of a scenario image that has no ``image_meta`` entry.
DEFAULT_IMAGE_CREATED = "2026-10-11T07:00:00Z"

#: The entrypoint every kanban image configures; a scenario image has it unless ``image_meta`` says otherwise.
KANBAN_ENTRYPOINT = ["/entrypoint.sh"]


def _split_ref(ref: str) -> tuple[str, str]:
    """The repository and tag of image reference *ref* (tag ``latest`` when none)."""
    head, sep, tag = ref.rpartition(":")
    if not sep or "/" in tag:
        return ref, "latest"
    return head, tag


def _command_key(argv: list[str]) -> tuple[str, list[str]]:
    """The command key for *argv* and the arguments after it."""
    if not argv:
        return "", []
    words = list(argv)
    if words[0] == "container" and len(words) > 1:
        words = words[1:]
        if words[0] in ("ls", "list"):
            words[0] = "ps"
    if words[0] == "image" and len(words) > 1:
        if words[1] in ("ls", "list"):
            return "images", words[2:]
        return f"image {words[1]}", words[2:]
    if words[0] == "exec":
        return "exec", words[1:]
    if words[0] in ("buildx", "builder", "system") and len(words) > 1:
        return f"{words[0]} {words[1]}", words[2:]
    return words[0], words[1:]


def _flag_value(args: list[str], *names: str) -> str | None:
    for i, arg in enumerate(args):
        for name in names:
            if arg == name and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(name + "="):
                return arg[len(name) + 1 :]
    return None


def _positionals(
    args: list[str], value_options: Iterable[str] = ("-f", "--format", "--filter", "-t", "--time", "--type")
) -> list[str]:
    values = set(value_options)
    out, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in values:
            skip = True
        elif not arg.startswith("-"):
            out.append(arg)
    return out


def _render_template(template: str, obj: dict) -> str:
    def field(path: str):
        value = obj
        for part in [p for p in path.split(".") if p]:
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def repl(match: re.Match) -> str:
        expr = match.group(1).strip()
        if expr.startswith("json"):
            return json.dumps(field(expr[4:].strip()))
        value = field(expr)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, list):
            return ",".join(str(v) for v in value)
        return "" if value is None else str(value)

    return re.sub(r"\{\{\s*(.*?)\s*\}\}", repl, template)


class _Engine:
    def __init__(self, scenario: dict):
        self.s = scenario
        self.s.setdefault("containers", {})
        self.s.setdefault("images", [])
        self.out: list[str] = []
        self.err: list[str] = []

    # -- shared -------------------------------------------------------------

    def _container(self, name: str) -> dict:
        found = self.s["containers"].get(name)
        if found is None:
            raise _Exit(1, stderr=f"Error response from daemon: No such container: {name}")
        return found

    def _inspect_obj(self, name: str, c: dict) -> dict:
        running = c.get("status") == "running"
        return {
            "Id": _fake_id(name)[:12],
            "Name": f"/{name}",
            "Image": "sha256:" + "0" * 12,
            "State": {
                "Status": c.get("status", "exited"),
                "Running": running,
                "StartedAt": c.get("started_at") or "0001-01-01T00:00:00Z",
            },
            "Config": {
                "Image": c.get("image", ""),
                "Entrypoint": self._container_entrypoint(c),
                **({"Env": list(c["env"])} if c.get("env") else {}),
            },
            "Mounts": list(c.get("mounts", [])),
        }

    def _container_entrypoint(self, c: dict) -> list[str] | None:
        """A container's configured entrypoint: its own scenario entry's, else its image's."""
        if "entrypoint" in c:
            return c["entrypoint"]
        return self._image_meta(c.get("image", ""))["entrypoint"]

    def _next_pid(self, c: dict) -> int:
        return max([99] + [int(p.get("pid", 0)) for p in c.get("processes", [])]) + 1

    # -- commands -----------------------------------------------------------

    def inspect(self, args: list[str]) -> int:
        fmt = _flag_value(args, "-f", "--format")
        names = _positionals(args)
        objs, missing = [], []
        for name in names:
            c = self.s["containers"].get(name)
            if c is not None:
                objs.append(self._inspect_obj(name, c))
            elif name in self.s["images"]:
                objs.append(self._image_obj(name))
            else:
                missing.append(name)
        if fmt:
            self.out.extend(_render_template(fmt, o) for o in objs)
        else:
            self.out.append(json.dumps(objs, indent=4))
        if missing:
            self.err.append(f"Error: No such object: {missing[0]}")
            return 1
        return 0

    def image_inspect(self, args: list[str]) -> int:
        names = _positionals(args)
        found = [n for n in names if n in self.s["images"]]
        self.out.append(json.dumps([self._image_obj(n) for n in found], indent=4))
        missing = [n for n in names if n not in self.s["images"]]
        if missing:
            self.err.append(f"Error: No such image: {missing[0]}")
            return 1
        return 0

    def _image_meta(self, ref: str) -> dict:
        meta = (self.s.get("image_meta") or {}).get(ref) or {}
        return {
            "id": meta.get("id") or "sha256:" + hashlib.sha256(f"image:{ref}".encode()).hexdigest(),
            "created": meta.get("created") or DEFAULT_IMAGE_CREATED,
            "entrypoint": meta["entrypoint"] if "entrypoint" in meta else list(KANBAN_ENTRYPOINT),
        }

    def _image_obj(self, ref: str) -> dict:
        """What ``image inspect`` reports for scenario image *ref*."""
        entrypoint = self._image_meta(ref)["entrypoint"]
        return {"Id": "sha256:" + "1" * 12, "RepoTags": [ref], "Config": {"Entrypoint": entrypoint}}

    def _add_image(self, ref: str, image_id: str, created: str, entrypoint: list[str] | None = None) -> None:
        if ref not in self.s["images"]:
            self.s["images"].append(ref)
        self.s.setdefault("image_meta", {})[ref] = {
            "id": image_id,
            "created": created,
            "entrypoint": list(KANBAN_ENTRYPOINT) if entrypoint is None else entrypoint,
        }

    def _dangling(self) -> list[str]:
        """The IDs of the untagged images no other untagged image names as its parent."""
        untagged = self.s.get("untagged") or []
        parents = {entry.get("parent") for entry in untagged}
        return [entry["id"] for entry in untagged if entry["id"] not in parents]

    def _leave_untagged(self, flavor: str, count: int) -> None:
        """Add a chain of *count* untagged images, each the parent of the next."""
        untagged = self.s.setdefault("untagged", [])
        parent = None
        for _ in range(count):
            image_id = "sha256:" + hashlib.sha256(f"untagged:{len(untagged)}:{flavor}".encode()).hexdigest()
            untagged.append({"id": image_id, "parent": parent})
            parent = image_id

    def images(self, args: list[str]) -> int:
        refs = list(self.s["images"])
        flt = _flag_value(args, "--filter", "-f")
        if flt == "dangling=true":
            self.out.extend(self._dangling())
            return 0
        if flt and flt.startswith("reference="):
            pattern = flt[len("reference=") :]
            refs = [
                r for r in refs if fnmatch.fnmatchcase(r, pattern) or fnmatch.fnmatchcase(_split_ref(r)[0], pattern)
            ]
        if not flt and any(a in ("-q", "--quiet") for a in args):
            show_all = any(a in ("-a", "--all") for a in args)
            untagged = [entry["id"] for entry in self.s.get("untagged") or []] if show_all else self._dangling()
            ids = [self._image_meta(ref)["id"] for ref in refs] + untagged
            self.out.extend(dict.fromkeys(ids))
            return 0
        fmt = _flag_value(args, "--format")
        if not fmt:
            self.out.extend(refs)
            return 0
        for ref in refs:
            repository, tag = _split_ref(ref)
            meta = self._image_meta(ref)
            row = {"Repository": repository, "Tag": tag, "ID": meta["id"], "CreatedAt": meta["created"]}
            self.out.append(_render_template(fmt, row))
        return 0

    def ps(self, args: list[str]) -> int:
        show_all = any(a in ("-a", "--all") for a in args)
        quiet = any(a in ("-q", "--quiet") for a in args)
        name_filter = None
        flt = _flag_value(args, "--filter", "-f")
        if flt and flt.startswith("name="):
            name_filter = re.compile(flt[len("name=") :])
        fmt = _flag_value(args, "--format")
        rows = []
        for name, c in self.s["containers"].items():
            if not show_all and c.get("status") != "running":
                continue
            if name_filter and not name_filter.search(name):
                continue
            rows.append(
                {
                    "ID": _fake_id(name)[:12],
                    "Names": name,
                    "Image": c.get("image", ""),
                    "State": c.get("status", ""),
                    "Status": "Up" if c.get("status") == "running" else "Exited (0)",
                }
            )
        for row in rows:
            if quiet:
                self.out.append(row["ID"])
            elif fmt:
                self.out.append(_render_template(fmt, row))
            else:
                self.out.append(f"{row['ID']}  {row['Image']}  {row['Status']}  {row['Names']}")
        return 0

    def run(self, args: list[str]) -> int:
        detached = False
        name = None
        env: dict[str, str] = {}
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                i += 1
                break
            if not arg.startswith("-"):
                break
            if arg in _RUN_VALUE_OPTIONS:
                if arg == "--name" and i + 1 < len(args):
                    name = args[i + 1]
                if arg in ("-e", "--env") and i + 1 < len(args):
                    key, _, value = args[i + 1].partition("=")
                    env[key] = value
                i += 2
                continue
            if arg.startswith("--name="):
                name = arg[len("--name=") :]
            elif arg in ("-d", "--detach") or (re.fullmatch(r"-[a-zA-Z]+", arg) and "d" in arg):
                detached = True
            i += 1
        if i >= len(args):
            raise _Exit(UNSUPPORTED_EXIT, stderr="fake container engine: run needs an image")
        image, command = args[i], args[i + 1 :]
        if image not in self.s["images"]:
            raise _Exit(
                UNSUPPORTED_EXIT, stderr=f"Unable to find image '{image}' locally (the fake engine never pulls)"
            )
        if name and name in self.s["containers"]:
            raise _Exit(UNSUPPORTED_EXIT, stderr=f'Conflict. The container name "/{name}" is already in use')
        if not detached:
            for line in self.s.get("run_stdout") or []:
                self.out.append(re.sub(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: env.get(m.group(1), ""), line))
            return 0
        name = name or f"fake_{len(self.s['containers']) + 1}"
        entry = container(image=image, started_at=_now_iso(), env=[f"{k}={v}" for k, v in env.items()])
        entry["processes"][0]["args"] = " ".join(command) or "bash -l"
        entry["run_argv"] = ["run"] + args
        self.s["containers"][name] = entry
        self.out.append(_fake_id(name))
        return 0

    def start(self, args: list[str]) -> int:
        for name in _positionals(args):
            c = self._container(name)
            if c.get("status") != "running":
                c.update(
                    status="running", started_at=_now_iso(), processes=[{"pid": 1, "args": "bash -l"}], tmux_sessions=[]
                )
            self.out.append(name)
        return 0

    def stop(self, args: list[str]) -> int:
        for name in _positionals(args):
            c = self._container(name)
            c.update(status="exited", processes=[], tmux_sessions=[])
            self.out.append(name)
        return 0

    kill = stop

    def rm(self, args: list[str]) -> int:
        force = any(a in ("-f", "--force") or (re.fullmatch(r"-[a-zA-Z]+", a) and "f" in a) for a in args)
        for name in _positionals(args):
            c = self._container(name)
            if c.get("status") == "running" and not force:
                raise _Exit(
                    1,
                    stderr=f'Error response from daemon: cannot remove container "/{name}": container is running: stop the container before removing or force remove',
                )
            del self.s["containers"][name]
            self.out.append(name)
        return 0

    def version(self, args: list[str]) -> int:
        self.out.append("Fake container engine 0.0.0")
        return 0

    info = version

    def build(self, args: list[str]) -> int:
        tags = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in ("-t", "--tag")]
        tags += [arg.split("=", 1)[1] for arg in args if arg.startswith("--tag=")]
        dockerfile = _flag_value(args, "-f", "--file") or ""
        flavor = pathlib.PurePath(dockerfile).parent.name if dockerfile else ""
        self._add_build_cache(flavor)
        failing = self.s.get("build_failures") or []
        if flavor and flavor in failing:
            forced = failing.get(flavor) if isinstance(failing, dict) else None
            forced = forced if isinstance(forced, dict) else {}
            self._leave_untagged(flavor, int(forced.get("untagged", 0)))
            raise _Exit(
                int(forced.get("exit", 1)),
                forced.get("stdout", ""),
                forced.get("stderr", f"fake container engine: the build of {flavor} failed"),
            )
        builds = self.s.setdefault("builds", [])
        image_id = "sha256:" + hashlib.sha256(f"build:{len(builds)}:{flavor}".encode()).hexdigest()
        created = _now_iso()
        builds.append({"flavor": flavor, "tags": tags, "id": image_id})
        for ref in tags:
            self._add_image(ref, image_id, created)
        layers = int(self.s.get("layers_per_build") or 0)
        if layers:
            self._leave_untagged(f"layers:{len(builds)}:{flavor}", layers)
        return 0

    def _add_build_cache(self, flavor: str) -> None:
        count = int(self.s.get("build_cache_per_build") or 0)
        if not count:
            return
        records = self.s.setdefault("build_cache", [])
        for _ in range(count):
            records.append(hashlib.sha256(f"cache:{len(records)}:{flavor}".encode()).hexdigest()[:25])

    def buildx_du(self, args: list[str]) -> int:
        records = self.s.get("build_cache") or []
        if _flag_value(args, "--format") == "json":
            self.out.extend(json.dumps({"ID": record, "Size": "1048576", "Reclaimable": True}) for record in records)
            return 0
        self.out.append("ID\tRECLAIMABLE\tSIZE\tLAST ACCESSED")
        self.out.extend(f"{record}\ttrue\t1MB\t1 second ago" for record in records)
        return 0

    def buildx_prune(self, args: list[str]) -> int:
        filters = [arg for i, arg in enumerate(args[1:], 1) if args[i - 1] == "--filter"]
        ids = [value.split("=", 1)[1] for value in filters if value.startswith("id=")]
        records = self.s.get("build_cache") or []
        removed = [record for record in records if all(record == wanted for wanted in ids)]
        self.s["build_cache"] = [record for record in records if record not in removed]
        self.out.extend(f"ID {record}" for record in removed)
        self.out.append(f"Total:\t{len(removed)}MB")
        return 0

    def system_df(self, args: list[str]) -> int:
        fmt = _flag_value(args, "--format") or "{{.Type}}\t{{.Size}}"
        rows = [
            {"Type": "Images", "Size": f"{len(self.s.get('images') or [])}MB"},
            {"Type": "Containers", "Size": "0B"},
            {"Type": "Local Volumes", "Size": "0B"},
            {"Type": "Build Cache", "Size": f"{len(self.s.get('build_cache') or [])}MB"},
        ]
        self.out.extend(_render_template(fmt, row) for row in rows)
        return 0

    def pull(self, args: list[str]) -> int:
        return 0

    def tag(self, args: list[str]) -> int:
        refs = _positionals(args)
        if len(refs) != 2:
            raise _Exit(UNSUPPORTED_EXIT, stderr="fake container engine: tag needs SOURCE and TARGET")
        source, target = refs
        if source not in self.s["images"]:
            raise _Exit(1, stderr=f"Error response from daemon: No such image: {source}")
        meta = self._image_meta(source)
        self._add_image(target, meta["id"], meta["created"], meta["entrypoint"])
        return 0

    def rmi(self, args: list[str]) -> int:
        force = any(a in ("-f", "--force") for a in args)
        for ref in _positionals(args):
            untagged = self.s.get("untagged") or []
            if any(entry["id"] == ref for entry in untagged):
                if any(entry.get("parent") == ref for entry in untagged):
                    raise _Exit(1, stderr=f"Error: image {ref} has dependent child images")
                self.s["untagged"] = [entry for entry in untagged if entry["id"] != ref]
                self.out.append(f"Deleted: {ref}")
                continue
            if ref not in self.s["images"]:
                if force:
                    continue
                raise _Exit(1, stderr=f"Error response from daemon: No such image: {ref}")
            self.s["images"].remove(ref)
            (self.s.get("image_meta") or {}).pop(ref, None)
            self.out.append(f"Untagged: {ref}")
        return 0

    # -- exec ---------------------------------------------------------------

    def exec(self, args: list[str]) -> int:
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in _EXEC_VALUE_OPTIONS else 1
        if i >= len(args):
            raise _Exit(UNSUPPORTED_EXIT, stderr="fake container engine: exec needs a container and a command")
        name, command = args[i], args[i + 1 :]
        c = self._container(name)
        if c.get("status") != "running":
            raise _Exit(1, stderr=f"Error response from daemon: container {name} is not running")
        return self._in_container(c, command)

    def _in_container(self, c: dict, command: list[str]) -> int:
        if not command:
            raise _Exit(UNSUPPORTED_EXIT, stderr="fake container engine: exec needs a command")
        program = command[0].rsplit("/", 1)[-1]
        rest = command[1:]
        if program in ("bash", "sh") and "-c" in rest:
            script = rest[rest.index("-c") + 1] if rest.index("-c") + 1 < len(rest) else ""
            return self._in_container(c, shlex.split(script))
        if program == "ps":
            return self._ps_in(c)
        if program == "tmux":
            return self._tmux(c, rest)
        if program == "pkill":
            pattern = next((a for a in rest if not a.startswith("-")), "")
            before = len(c["processes"])
            c["processes"] = [
                p for p in c["processes"] if p.get("pid") == 1 or not re.search(pattern, p.get("args", ""))
            ]
            self._sync_sessions(c)
            return 0 if len(c["processes"]) < before else 1
        if program == "kill":
            pids = {int(a) for a in rest if a.isdigit()}
            c["processes"] = [p for p in c["processes"] if int(p.get("pid", 0)) not in pids]
            self._sync_sessions(c)
            return 0
        return 0

    def _ps_in(self, c: dict) -> int:
        for proc in c["processes"]:
            self.out.append(f"{int(proc['pid']):>7} {proc['args']}")
        remaining = []
        for proc in c["processes"]:
            polls = proc.get("exits_after_polls")
            if polls is not None:
                polls -= 1
                if polls <= 0:
                    continue
                proc["exits_after_polls"] = polls
            remaining.append(proc)
        c["processes"] = remaining
        self._sync_sessions(c)
        return 0

    def _sync_sessions(self, c: dict) -> None:
        live = {p.get("session") for p in c["processes"]}
        c["tmux_sessions"] = [s for s in c.get("tmux_sessions", []) if s in live]

    def _tmux(self, c: dict, rest: list[str]) -> int:
        verb = rest[0] if rest else ""
        args = rest[1:]
        sessions = c.setdefault("tmux_sessions", [])
        target = _flag_value(args, "-s") if verb in ("new", "new-session") else _flag_value(args, "-t")
        if verb in ("new", "new-session"):
            target = target or "0"
            if self.s.get("tmux_new_error"):
                raise _Exit(1, stderr=str(self.s["tmux_new_error"]))
            if target in sessions:
                raise _Exit(1, stderr=f"duplicate session: {target}")
            sessions.append(target)
            cmd = " ".join(a for a in args if a not in ("-d", "-s", target))
            if "pseudocron.py" in cmd:
                script = next((t for t in _command_words(cmd) if t.endswith("pseudocron.py")), "pseudocron.py")
                if (self.s.get("scheduler") or {}).get("refused"):
                    sessions.remove(target)
                else:
                    c["processes"].append({"pid": self._next_pid(c), "args": f"python3 {script}", "session": target})
                self._scheduler_started()
            elif cmd:
                c["processes"].append({"pid": self._next_pid(c), "args": cmd, "session": target})
            return 0
        if verb == "has-session":
            return 0 if target in sessions else 1
        if verb == "kill-session":
            if target not in sessions:
                raise _Exit(1, stderr=f"can't find session: {target}")
            c["processes"] = [p for p in c["processes"] if p.get("session") != target]
            sessions.remove(target)
            return 0
        if verb in ("ls", "list-sessions"):
            self.out.extend(f"{s}: 1 windows" for s in sessions)
            return 0 if sessions else 1
        raise _Exit(UNSUPPORTED_EXIT, stderr=f"fake container engine: tmux {verb} is not modelled")

    def _scheduler_started(self) -> None:
        sched = self.s.get("scheduler") or {}
        log = sched.get("log")
        if not log:
            return
        path = pathlib.Path(log)
        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(datetime.UTC)
        lines = [
            f"pseudocron starting: 5 jobs loaded from {path.parent.parent / 'pseudocron.cfg'}",
            f"pseudocron starting: 3 vars loaded from {path.parent.parent / 'pseudocron.env'}",
        ]
        if sched.get("refused"):
            lines.append("error:   pseudocron.already_running")
        elif sched.get("fires"):
            lines.append(
                f"{now.strftime('%Y-%m-%dT%H:%M:%SZ')} fired (minute={now.minute:02d}): scripts/wake-batch.sh --agent=pm --sleep=0"
            )
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    # -- dispatch -----------------------------------------------------------

    def dispatch(self, key: str, args: list[str]) -> int:
        failures = self.s.get("failures") or {}
        candidates = [key]
        if key == "exec":
            program = self._exec_program(args)
            if program:
                candidates.insert(0, f"exec {program}")
        for candidate in candidates:
            forced = failures.get(candidate)
            if forced:
                raise _Exit(int(forced.get("exit", 1)), forced.get("stdout", ""), forced.get("stderr", ""))
        handler = {
            "inspect": self.inspect,
            "image inspect": self.image_inspect,
            "images": self.images,
            "ps": self.ps,
            "run": self.run,
            "start": self.start,
            "stop": self.stop,
            "kill": self.kill,
            "rm": self.rm,
            "exec": self.exec,
            "version": self.version,
            "info": self.info,
            "build": self.build,
            "pull": self.pull,
            "tag": self.tag,
            "rmi": self.rmi,
            "image rm": self.rmi,
            "image tag": self.tag,
            "image build": self.build,
            "buildx du": self.buildx_du,
            "builder du": self.buildx_du,
            "buildx prune": self.buildx_prune,
            "builder prune": self.buildx_prune,
            "system df": self.system_df,
        }.get(key)
        if handler is None:
            raise _Exit(
                UNSUPPORTED_EXIT,
                stderr=f"fake container engine: '{key}' is not modelled; extend tests/fixtures/fake_container_engine.py",
            )
        return handler(args)

    @staticmethod
    def _exec_program(args: list[str]) -> str:
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in _EXEC_VALUE_OPTIONS else 1
        command = args[i + 1 :]
        if not command:
            return ""
        program = command[0].rsplit("/", 1)[-1]
        if program in ("bash", "sh") and "-c" in command:
            idx = command.index("-c") + 1
            inner = shlex.split(command[idx]) if idx < len(command) else []
            return inner[0].rsplit("/", 1)[-1] if inner else program
        return program


def _command_words(cmd: str) -> list[str]:
    """The words of a shell command line, with a ``bash|sh -c 'SCRIPT'``
    wrapper's SCRIPT split into words of its own."""
    words = shlex.split(cmd)
    if len(words) >= 3 and words[0].rsplit("/", 1)[-1] in ("bash", "sh") and words[1] == "-c":
        return words[:2] + shlex.split(words[2])
    return words


@contextlib.contextmanager
def _locked(path: pathlib.Path):
    with open(f"{path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _save(path: pathlib.Path, scenario: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".scenario-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh, indent=2)
    os.replace(tmp, path)


def engine_main(argv: list[str]) -> int:
    """Answer one engine invocation; returns its exit status."""
    scenario_env, log_env = os.environ.get(ENV_SCENARIO), os.environ.get(ENV_LOG)
    if not scenario_env or not log_env:
        print(
            f"fake container engine: {ENV_SCENARIO} and {ENV_LOG} must name the scenario and call-log files",
            file=sys.stderr,
        )
        return UNSUPPORTED_EXIT
    scenario_path, log_path = pathlib.Path(scenario_env), pathlib.Path(log_env)
    key, args = _command_key(argv)
    engine_name = os.environ.get(ENV_NAME) or pathlib.Path(sys.argv[0]).name
    with _locked(scenario_path):
        with open(log_path, "a", encoding="utf-8") as log:
            command = key
            if key == "exec":
                program = _Engine._exec_program(args)
                command = f"exec {program}" if program else key
            log.write(json.dumps({"engine": engine_name, "argv": argv, "command": command}) + "\n")
        scenario = json.loads(scenario_path.read_text(encoding="utf-8")) if scenario_path.exists() else {}
        engine = _Engine(scenario)
        try:
            code = engine.dispatch(key, args)
            stdout, stderr = engine.out, engine.err
        except _Exit as exc:
            code = exc.code
            stdout = engine.out + ([exc.stdout] if exc.stdout else [])
            stderr = engine.err + ([exc.stderr] if exc.stderr else [])
        _save(scenario_path, engine.s)
    if stdout:
        sys.stdout.write("\n".join(stdout) + "\n")
    if stderr:
        sys.stderr.write("\n".join(stderr) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(engine_main(sys.argv[1:]))
