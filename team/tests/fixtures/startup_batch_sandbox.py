"""
startup_batch_sandbox.py
========================
Two throwaway kanban installs that each run one real wake batch, and the
readers that turn a batch into a comparable record.

THE TWO INSTALLS
----------------
Both mirror what install.sh lays down -- this tree's scripts/,
pgai_agent_kanban/, workflows/, pm-agent/ and config/ copied flat onto the
root, kanban.cfg from kanban.cfg_example -- with one document-workflow
project registered and a PATH-shadowing ``claude`` stub:

  halted     -- a global HALT at the root. The batch, started directly
                through scripts/wake/claude.sh, loads the start-up path and
                exits at wake_entry.sh's HALT test.
  full-idle  -- no HALT, ``idle_full_pass_minutes = 0``, and a CODER queue
                holding one ``[W]`` entry whose prerequisite is not done,
                one ``[B]`` entry with Needs Human yes and one done entry.
                One CODER batch passes over the queue and starts no task.

A batch is started the way wake-batch.sh starts it: ``--agent=coder`` with
PGAI_WAKE_BATCH_PROJECT naming the one project.

WHAT A BATCH RECORD HOLDS
-------------------------
``run_batch`` returns a ``BatchRecord``: the batch's exit status, its
combined stdout and stderr lines, the name and lines of the batch log file
it wrote under logs/agents/, its exported variables at exit, and the CODER
queue as the batch left it (the marker it settled on for each entry).

The exported variables are read through the install's ``shell-env``, which
the bootstrap sources into the batch's own shell: it defines an ``exit``
function that writes ``declare -px`` to the file STARTUP_EXPORT_DUMP names
when the batch's top-level shell exits, then exits with the same status.
It starts no process, and it removes STARTUP_EXPORT_DUMP from the
environment so no child sees it.

``normalise`` makes two records of one tree equal across sandboxes and
clocks: the sandbox directory and the suite's interpreter directory become
fixed tokens, and timestamps are masked -- ISO-8601 times, the compact
``YYYYmmdd-HHMMSS`` stamp in the log-file name, epoch seconds and the
whole-second durations computed from them. Nothing else is changed: log
text, the log-file name's shape, exported values and exit statuses compare
byte for byte.

RUN SHAPES
----------
``RUN_SHAPES`` names how the entry point and the root are reached:
  absolute        -- absolute paths, from a working directory outside it
  symlinked-root  -- the entry point and the root through a symlink
  relative-path   -- the entry point and the root as paths relative to the
                     working directory
  cdpath          -- relative-path with CDPATH set to the working directory
                     (an empty first entry) and then a directory holding the
                     same relative directory names. The working directory
                     comes first because a CDPATH entry that `cd` takes makes
                     it print the directory, and `$(cd "$(dirname P)" && pwd)`
                     then answers two lines, which this tree's relative entry
                     does not survive.
Each runs under every zone in ``TIME_ZONES``.

Every batch runs in a throwaway root with all five inherited root names set
or cleared together (docs/test-authoring-guidelines.md, "Live-install
safety"); nothing writes to the live install or the operator's crontab.

START-UP THRESHOLDS
-------------------
``halted_threshold_breaches`` holds a halted batch's ``measure-starts.sh
--json`` report against the recorded baseline (``recorded_halted_baseline``):
at most half its process starts and 40% of its programs, no date or tr, no
dirname but the entry script's own self-locating line, at most 2 Python
starts, and -- from the batch's own trace (``trace_batch_execs``,
``awk_reads_per_config_file``) -- at most one awk per configuration file.

RECAPTURING THE GOLDENS
-----------------------
The checked-in goldens under ``startup_batch_goldens/`` describe the release
the start-up work started from, and a change that must not alter start-up
behaviour is compared against them unchanged. They are rewritten only when
a change deliberately alters what a batch logs or exports:

    cd team && python3 -m tests.fixtures.startup_batch_sandbox --write-goldens DIR

The recorded source edges alone are rewritten in place when a change adds
or removes a ``source`` line on purpose (``REWRITE_EDGES_COMMAND``): every
recorded edge the graph still resolves is kept, every lost edge dropped and
every new edge recorded, except a new edge into ALLOWED_NEW_EDGE_TARGET,
which the comparison tolerates unrecorded. On an unchanged tree the file is
left byte-identical.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from pgai_agent_kanban.reports.process_starts import Exec, parse_trace
from tests.fixtures.claude_provider_stub import install_claude_provider_stub
from tests.fixtures.scrubbed_subprocess_env import TEST_RUN_ENV_NAMES, build_scrubbed_env

TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
GOLDENS_DIR = pathlib.Path(__file__).resolve().parent / "startup_batch_goldens"
EDGES_GOLDEN = GOLDENS_DIR / "source-edges.txt"
COUNTS_GOLDEN = GOLDENS_DIR / "baseline-counts.json"

PROJECT = "demo"
AGENT = "coder"
BATCH_KINDS = ("halted", "full-idle")
RUN_SHAPES = ("absolute", "symlinked-root", "relative-path", "cdpath")
TIME_ZONES = ("UTC", "Asia/Kolkata")
BATCH_TIMEOUT_S = 240

# The one library a start-up change may add source edges into.
ALLOWED_NEW_EDGE_TARGET = "lib/path_builtins.sh"

# Rewrites the recorded source edges (EDGES_GOLDEN) to this tree's graph.
REWRITE_EDGES_COMMAND = "cd team && python3 -m tests.fixtures.startup_batch_sandbox --write-source-edges"

_MIRRORED_DIRS = ("scripts", "pgai_agent_kanban", "workflows", "pm-agent", "config")
_STUB_VERSION = "2.1.0 (Claude Code)"

# The queue of the full-idle install: (task id, state, needs human, prerequisites).
IDLE_QUEUE = (
    ("CODER-20260101-001-waiting-on-a-blocked-task", "WAITING", "no", "CODER-20260101-002-blocked-on-a-question"),
    ("CODER-20260101-002-blocked-on-a-question", "BLOCKED", "yes", "none"),
    ("CODER-20260101-003-finished-work", "DONE", "no", "none"),
)

_SHELL_ENV = """\
# shell-env of the start-up batch sandbox: records the batch's exported
# variables when its top-level shell exits. Defines a function only; starts
# no process.
_startup_export_dump="${_startup_export_dump:-${STARTUP_EXPORT_DUMP:-}}"
unset STARTUP_EXPORT_DUMP
exit() {
  local _startup_exit_status=$?
  if [[ -n "${_startup_export_dump:-}" && "${BASHPID}" == "$$" ]]; then
    declare -px > "${_startup_export_dump}" 2>/dev/null || true
    _startup_export_dump=""
  fi
  builtin exit "${1:-$_startup_exit_status}"
}
"""


# ---------------------------------------------------------------------------
# Building an install
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class StartupSandbox:
    """One throwaway install. *base* holds everything; *root* is the kanban root."""

    kind: str
    base: pathlib.Path
    root: pathlib.Path
    home: pathlib.Path
    scratch: pathlib.Path
    stub_bin: pathlib.Path

    @property
    def link(self) -> pathlib.Path:
        """A symlink to the root, for the symlinked-root shape."""
        return self.base / "kanban-link"

    @property
    def foreign_cwd(self) -> pathlib.Path:
        """A working directory outside the root, for the absolute shape."""
        return self.base / "foreign-cwd"

    @property
    def cdpath_dir(self) -> pathlib.Path:
        """The CDPATH entry of the cdpath shape: it holds the same relative
        directory names the entry point and the root are reached by."""
        return self.base / "cdpath-decoy"


def _write_task(tasks: pathlib.Path, task_id: str, state: str, needs_human: str, prerequisites: str) -> None:
    task_dir = tasks / task_id
    (task_dir / "artifacts").mkdir(parents=True)
    (task_dir / "logs").mkdir()
    (task_dir / "README.md").write_text(
        f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\nCODER\n\n"
        "## Workflow Type\ndocument\n\n## Git Repo\nnone\n\n## Working Directory\nnone\n\n"
        f"## Source Branch\nnone\n\n## Prerequisites\n{prerequisites}\n",
        encoding="utf-8",
    )
    (task_dir / "status.md").write_text(
        f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n\n## Summary\nnone\n\n"
        f"## Blockers\nnone\n\n## Needs Human\n{needs_human}\n",
        encoding="utf-8",
    )


def build_startup_sandbox(base: pathlib.Path, kind: str) -> StartupSandbox:
    """Build the *kind* install ("halted" or "full-idle") under *base*."""
    if kind not in BATCH_KINDS:
        raise ValueError(f"unknown batch kind {kind!r}; expected one of {BATCH_KINDS}")
    base = base.resolve()
    root = base / "kanban"
    box = StartupSandbox(
        kind=kind, base=base, root=root, home=base / "home", scratch=base / "scratch", stub_bin=base / "stub-bin"
    )
    for path in (box.home, box.scratch, box.foreign_cwd, root / "logs", root / "locks"):
        path.mkdir(parents=True)
    for name in _MIRRORED_DIRS:
        shutil.copytree(TEAM_DIR / name, root / name, ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)

    cfg = (TEAM_DIR.parent / "kanban.cfg_example").read_text(encoding="utf-8")
    if kind == "full-idle":
        cfg, replaced = re.subn(r"(?m)^idle_full_pass_minutes\s*=.*$", "idle_full_pass_minutes = 0", cfg)
        if replaced != 1:
            raise RuntimeError("kanban.cfg_example no longer carries one idle_full_pass_minutes line to set to 0")
    (root / "kanban.cfg").write_text(cfg, encoding="utf-8")
    (root / "projects.cfg").write_text(f"[project:{PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
    (root / "shell-env").write_text(_SHELL_ENV, encoding="utf-8")

    project = root / "projects" / PROJECT
    queues = project / "tasks" / "queues"
    queues.mkdir(parents=True)
    (project / "project.cfg").write_text(
        f"[project]\nproject_name = {PROJECT}\nworkflow_type = document\n", encoding="utf-8"
    )
    for agent in ("pm", "coder", "writer", "tester", "cm", "overwatch"):
        (queues / f"{agent}_backlog.md").write_text(f"# {agent} backlog\n\n", encoding="utf-8")
    if kind == "halted":
        (root / "HALT").write_text("# operator stopping every project\n", encoding="utf-8")
    else:
        markers = {"WAITING": "W", "BLOCKED": "B", "DONE": "x"}
        lines = []
        for task_id, state, needs_human, prerequisites in IDLE_QUEUE:
            _write_task(project / "tasks", task_id, state, needs_human, prerequisites)
            lines.append(f"- [{markers[state]}] {task_id} — fixture task")
        with (queues / "coder_backlog.md").open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    install_claude_provider_stub(box.stub_bin, base / "stub-control", version=_STUB_VERSION)
    box.link.symlink_to(root, target_is_directory=True)
    for rel in ("kanban/scripts/wake", "kanban/scripts/lib", "scripts/wake", "scripts/lib", "kanban"):
        (box.cdpath_dir / rel).mkdir(parents=True, exist_ok=True)
    return box


# ---------------------------------------------------------------------------
# Running a batch
# ---------------------------------------------------------------------------


def coder_queue(box: StartupSandbox) -> pathlib.Path:
    return box.root / "projects" / PROJECT / "tasks" / "queues" / "coder_backlog.md"


def batch_env(box: StartupSandbox, root_value: str, tz: str, extra: dict | None = None) -> dict:
    """The batch's environment: an explicit set, every root name pointed at
    *root_value*, and the project-scoped names and the test run's own
    names (``TEST_RUN_ENV_NAMES``) absent: the batch's exports are recorded
    in the goldens, and a per-run scratch root would make them differ on
    every run. The batch's temp dir is set explicitly, so nothing rebases."""
    env = build_scrubbed_env(
        home_dir=box.home,
        extra_path_dirs=[box.stub_bin],
        extra_env={
            "KANBAN_ROOT": root_value,
            "PGAI_AGENT_KANBAN_ROOT_PATH": root_value,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(box.scratch),
            "PGAI_WAKE_BATCH_PROJECT": PROJECT,
            "TZ": tz,
            **(extra or {}),
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME", *TEST_RUN_ENV_NAMES):
        env.pop(name, None)
    return env


def _shape(box: StartupSandbox, shape: str) -> tuple[list[str], str, pathlib.Path, dict]:
    """(argv, root value, working directory, extra environment) of *shape*."""
    entry = ["scripts", "wake", "claude.sh"]
    if shape == "absolute":
        return [str(box.root.joinpath(*entry))], str(box.root), box.foreign_cwd, {}
    if shape == "symlinked-root":
        return [str(box.link.joinpath(*entry))], str(box.link), box.foreign_cwd, {}
    if shape == "relative-path":
        return [os.path.join("kanban", *entry)], "kanban", box.base, {}
    if shape == "cdpath":
        return [os.path.join("kanban", *entry)], "kanban", box.base, {"CDPATH": f":{box.cdpath_dir}"}
    raise ValueError(f"unknown run shape {shape!r}; expected one of {RUN_SHAPES}")


@dataclasses.dataclass(frozen=True)
class BatchRecord:
    """What one batch did, as read back from its process and its log file."""

    exit_status: int
    output_lines: tuple[str, ...]
    log_file_name: str
    log_lines: tuple[str, ...]
    exports: tuple[tuple[str, str], ...]
    queue_lines: tuple[str, ...]


_DECLARE_RE = re.compile(r'declare -[a-zA-Z-]+ ([A-Za-z_][A-Za-z0-9_]*)(?:="((?:[^"\\]|\\.)*)")?\n', re.S)


def parse_declare_px(text: str) -> tuple[tuple[str, str], ...]:
    """The (name, value) pairs of ``declare -px`` output, sorted by name.
    A name exported with no value reads as an empty value."""
    pairs = {}
    for match in _DECLARE_RE.finditer(text):
        value = re.sub(r"\\(.)", r"\1", match.group(2) or "", flags=re.S)
        pairs[match.group(1)] = value
    return tuple(sorted(pairs.items()))


def run_batch(box: StartupSandbox, shape: str = "absolute", tz: str = "UTC") -> BatchRecord:
    """Run one batch on *box* the *shape* way under *tz*; return its record.

    Each install runs one batch: a second run on the same install reads the
    state the first one left."""
    argv, root_value, cwd, extra = _shape(box, shape)
    dump = box.base / f"exports-{shape}-{tz.replace('/', '-')}.txt"
    env = batch_env(box, root_value, tz, {**extra, "STARTUP_EXPORT_DUMP": str(dump)})
    logs = box.root / "logs" / "agents"
    before = set(logs.glob("*.log")) if logs.is_dir() else set()
    result = subprocess.run(
        [*argv, f"--agent={AGENT}"],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=BATCH_TIMEOUT_S,
        check=False,
    )
    output = result.stdout.decode("utf-8", errors="replace")
    written = sorted(set(logs.glob("*.log")) - before) if logs.is_dir() else []
    if len(written) != 1:
        raise AssertionError(f"the batch wrote {len(written)} batch log files, expected 1: {written}\n{output}")
    if not dump.is_file():
        raise AssertionError(f"the batch left no export dump at {dump} (did it exit through 'exit'?)\n{output}")
    return BatchRecord(
        exit_status=result.returncode,
        output_lines=tuple(output.splitlines()),
        log_file_name=written[0].name,
        log_lines=tuple(written[0].read_text(encoding="utf-8", errors="replace").splitlines()),
        exports=parse_declare_px(dump.read_text(encoding="utf-8", errors="replace")),
        queue_lines=tuple(coder_queue(box).read_text(encoding="utf-8").splitlines()),
    )


# ---------------------------------------------------------------------------
# Normalising a record
# ---------------------------------------------------------------------------

_ISO_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|Z)?")
_COMPACT_TIME_RE = re.compile(r"(?<!\d)\d{8}-\d{6}(?!\d)")
_EPOCH_RE = re.compile(r"(?<!\d)1\d{9}(?!\d)")
# Durations a batch computes from two clock reads: "elapsed=2s",
# "project_elapsed=2s", "work_delta=0s", "(held 0.85s)".
_DURATION_RE = re.compile(r"\b(\w*elapsed=|work_delta=|held )\d+(?:\.\d+)?s\b")


_INTERPRETER_DIR = str(pathlib.Path(sys.executable).parent)
_STANDARD_DIRS = ("/usr/local/bin", "/usr/bin", "/bin")


def mask_text(text: str, box: StartupSandbox) -> str:
    """*text* with the sandbox and interpreter directories as tokens and
    every timestamp masked."""
    text = text.replace(str(box.base), "<SANDBOX>")
    if _INTERPRETER_DIR not in _STANDARD_DIRS:
        text = text.replace(_INTERPRETER_DIR, "<PYTHON_BIN>")
    text = _ISO_TIME_RE.sub("<TIME>", text)
    text = _COMPACT_TIME_RE.sub("<TIME>", text)
    text = _EPOCH_RE.sub("<EPOCH>", text)
    return _DURATION_RE.sub(r"\1<SECONDS>s", text)


def _mask_path_value(value: str, box: StartupSandbox) -> str:
    """PATH as batch_env built it -- the stub directory, then the suite's
    interpreter directory -- with that second entry a token on every host,
    a standard directory included."""
    entries = value.split(os.pathsep)
    if len(entries) > 1 and entries[0] == str(box.stub_bin) and entries[1] == _INTERPRETER_DIR:
        entries[1] = "<PYTHON_BIN>"
    return mask_text(os.pathsep.join(entries), box)


def normalise(record: BatchRecord, box: StartupSandbox) -> dict:
    """The JSON-ready, sandbox- and clock-independent form of *record*."""
    exports = {
        name: _mask_path_value(value, box) if name == "PATH" else mask_text(value, box)
        for name, value in record.exports
    }
    return {
        "exit_status": record.exit_status,
        "log_file_name": mask_text(record.log_file_name, box),
        "log_lines": [mask_text(line, box) for line in record.log_lines],
        "output_lines": [mask_text(line, box) for line in record.output_lines],
        "exports": exports,
        "queue_lines_after": [mask_text(line, box) for line in record.queue_lines],
    }


def describe_mismatch(expected: dict, actual: dict) -> str:
    """A unified diff of two normalised records; empty when they are equal."""
    if expected == actual:
        return ""
    old = json.dumps(expected, indent=2, ensure_ascii=False, sort_keys=True).splitlines()
    new = json.dumps(actual, indent=2, ensure_ascii=False, sort_keys=True).splitlines()
    return "\n".join(difflib.unified_diff(old, new, "golden", "this tree", lineterm="", n=1))


def capture_case(parent: pathlib.Path, kind: str, shape: str, tz: str) -> dict:
    """Build a fresh *kind* install under *parent* and return the normalised
    record of its one batch run the *shape* way under *tz*."""
    box = build_startup_sandbox(parent, kind)
    return normalise(run_batch(box, shape, tz), box)


def case_key(shape: str, tz: str) -> str:
    return f"{shape} TZ={tz}"


def golden_path(kind: str) -> pathlib.Path:
    return GOLDENS_DIR / f"{kind}-batch.json"


def load_golden(kind: str) -> dict:
    return json.loads(golden_path(kind).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Source edges
# ---------------------------------------------------------------------------


def _load_engine_lint(scripts_dir: pathlib.Path):
    spec = importlib.util.spec_from_file_location("lint_engine_size_dupe", scripts_dir / "lint_engine_size_dupe.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {scripts_dir / 'lint_engine_size_dupe.py'}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_edges(scripts_dir: pathlib.Path = TEAM_DIR / "scripts") -> set[tuple[str, str]]:
    """Every (file, sourced file) edge lint_engine_size_dupe.py's source graph
    resolves over *scripts_dir*, both relative to it."""
    scripts_dir = scripts_dir.resolve()
    lint = _load_engine_lint(scripts_dir)
    graph = lint.build_source_graph(scripts_dir, lint.find_shell_files(scripts_dir))
    return {
        (str(src.relative_to(scripts_dir)), str(dst.relative_to(scripts_dir)))
        for src, targets in graph.items()
        for dst in targets
    }


def format_edges(edges: set[tuple[str, str]]) -> str:
    return "".join(f"{src} -> {dst}\n" for src, dst in sorted(edges))


def edge_drift(
    recorded: set[tuple[str, str]], current: set[tuple[str, str]]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(lost, refused) edges of *current* against *recorded*: every recorded
    edge the graph no longer resolves, and every new edge whose target is
    not ALLOWED_NEW_EDGE_TARGET."""
    lost = sorted(recorded - current)
    refused = sorted(edge for edge in current - recorded if edge[1] != ALLOWED_NEW_EDGE_TARGET)
    return lost, refused


def rerecorded_edges(recorded: set[tuple[str, str]], current: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """The recorded set that leaves *current* with no drift: *recorded* without
    its lost edges, plus every refused edge. A new edge into
    ALLOWED_NEW_EDGE_TARGET stays unrecorded, so an unchanged tree's set is
    *recorded* itself."""
    lost, refused = edge_drift(recorded, current)
    return (recorded - set(lost)) | set(refused)


def write_source_edges(path: pathlib.Path = EDGES_GOLDEN) -> None:
    """Rewrite the recorded source edges at *path* to this tree's graph."""
    path.write_text(format_edges(rerecorded_edges(read_edges(path), source_edges())), encoding="utf-8")


def read_edges(path: pathlib.Path = EDGES_GOLDEN) -> set[tuple[str, str]]:
    edges = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            src, _, dst = line.partition(" -> ")
            edges.add((src.strip(), dst.strip()))
    return edges


# ---------------------------------------------------------------------------
# Process-start counts
# ---------------------------------------------------------------------------


def measure_batch_starts(box: StartupSandbox, runs: int = 3) -> list[dict]:
    """``measure-starts.sh --json`` of *runs* batches on *box*, after one
    unmeasured batch that leaves the install in its steady state (the first
    halted batch also records the HALT in the blocked ledger)."""
    script = box.root / "scripts" / "measure-starts.sh"
    env = batch_env(box, str(box.root), "UTC")
    argv = [
        str(script), "--kanban-root", str(box.root), "--scripts-dir", str(box.root / "scripts"),
        "--batch", AGENT, PROJECT, "--json",
    ]
    reports = []
    for attempt in range(runs + 1):
        result = subprocess.run(
            argv, cwd=box.foreign_cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=BATCH_TIMEOUT_S * 2, check=False,
        )
        if result.returncode != 0:
            raise AssertionError(f"measure-starts.sh exited {result.returncode}:\n{result.stderr}")
        if attempt:
            report = json.loads(result.stdout)
            report["command"] = [mask_text(word, box) for word in report["command"]]
            reports.append(report)
    return reports


def trace_batch_execs(box: StartupSandbox, strace: str = "strace") -> tuple[Exec, ...]:
    """Every program one batch on *box* starts (absolute shape, TZ=UTC),
    with its argv, from an ``strace -f`` process trace (*strace*: the
    binary to run, an absolute path or a name on the batch's PATH)."""
    trace_file = box.base / "batch-trace.txt"
    env = batch_env(box, str(box.root), "UTC")
    subprocess.run(
        [strace, "-f", "-qq", "-s", "4096", "-e", "trace=process", "-o", str(trace_file),
         str(box.root / "scripts" / "wake" / "claude.sh"), f"--agent={AGENT}"],
        cwd=box.foreign_cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=BATCH_TIMEOUT_S, check=False,
    )
    return parse_trace(trace_file.read_text(encoding="utf-8", errors="replace")).execs


def awk_reads_per_config_file(execs: tuple[Exec, ...], root: pathlib.Path) -> dict[str, int]:
    """{configuration file: awk programs that named it}: every ``*.cfg``
    operand of every awk start, relative to *root* when it is under it."""
    reads: dict[str, int] = {}
    for record in execs:
        if record.program != "awk":
            continue
        for operand in record.argv[1:]:
            if operand.endswith(".cfg"):
                path = pathlib.Path(operand)
                name = str(path.relative_to(root)) if path.is_relative_to(root) else operand
                reads[name] = reads.get(name, 0) + 1
    return reads


# ---------------------------------------------------------------------------
# Start-up thresholds
# ---------------------------------------------------------------------------

# A halted batch starts at most these shares of the recorded baseline's
# process starts and programs, and at most this many Python starts.
HALTED_PROCESS_STARTS_SHARE = 0.5
HALTED_PROGRAMS_SHARE = 0.4
HALTED_PYTHON_STARTS_CEILING = 2
# Programs a halted batch starts none of.
HALTED_ABSENT_PROGRAMS = ("date", "tr")
# dirname runs only on the entry script's own self-locating line
# (scripts/wake/claude.sh).
ENTRY_SELF_LOCATING_DIRNAMES = 1


def recorded_halted_baseline() -> dict:
    """The recorded halted-batch counts the thresholds are held against:
    the smallest process-start and program totals of its three runs."""
    runs = json.loads(COUNTS_GOLDEN.read_text(encoding="utf-8"))["halted batch"]
    return min(runs, key=lambda run: (run["process_starts"], run["programs_total"]))


def halted_threshold_breaches(report: dict, baseline: dict, awk_reads: dict[str, int]) -> list[str]:
    """Every way a halted batch's ``measure-starts.sh --json`` *report* and
    its *awk_reads* (awk_reads_per_config_file) exceed the start-up
    thresholds against *baseline*, one line each; empty when none does."""
    breaches = []
    programs = report["programs"]
    process_cap = int(baseline["process_starts"] * HALTED_PROCESS_STARTS_SHARE)
    if report["process_starts"] > process_cap:
        breaches.append(f"process starts {report['process_starts']} > {process_cap} "
                        f"({HALTED_PROCESS_STARTS_SHARE:.0%} of the baseline's {baseline['process_starts']})")
    program_cap = int(baseline["programs_total"] * HALTED_PROGRAMS_SHARE)
    if report["programs_total"] > program_cap:
        breaches.append(f"programs {report['programs_total']} > {program_cap} "
                        f"({HALTED_PROGRAMS_SHARE:.0%} of the baseline's {baseline['programs_total']})")
    for name in HALTED_ABSENT_PROGRAMS:
        if programs.get(name, 0):
            breaches.append(f"{name} started {programs[name]} time(s); expected none")
    if programs.get("dirname", 0) > ENTRY_SELF_LOCATING_DIRNAMES:
        breaches.append(f"dirname started {programs['dirname']} time(s); expected only the entry script's own "
                        f"self-locating line ({ENTRY_SELF_LOCATING_DIRNAMES})")
    if report["python_starts_total"] > HALTED_PYTHON_STARTS_CEILING:
        breaches.append(f"Python starts {report['python_starts_total']} > {HALTED_PYTHON_STARTS_CEILING}: "
                        f"{report['python_starts']}")
    for name, count in sorted(awk_reads.items()):
        if count > 1:
            breaches.append(f"awk started {count} times on {name}; expected at most one per configuration file")
    return breaches


# ---------------------------------------------------------------------------
# Writing the goldens
# ---------------------------------------------------------------------------


def write_goldens(dest: pathlib.Path, scratch: pathlib.Path, *, with_counts: bool = True) -> None:
    """Capture every batch case, the source edges and (with strace) the
    counts of this tree into *dest*, building the installs under *scratch*."""
    dest.mkdir(parents=True, exist_ok=True)
    for kind in BATCH_KINDS:
        cases = {}
        for shape in RUN_SHAPES:
            for tz in TIME_ZONES:
                case_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"{kind}-", dir=scratch))
                cases[case_key(shape, tz)] = capture_case(case_dir, kind, shape, tz)
        (dest / f"{kind}-batch.json").write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n",
                                                encoding="utf-8")
    (dest / EDGES_GOLDEN.name).write_text(format_edges(source_edges()), encoding="utf-8")
    if with_counts:
        counts = {}
        for kind in BATCH_KINDS:
            box = build_startup_sandbox(pathlib.Path(tempfile.mkdtemp(prefix=f"count-{kind}-", dir=scratch)), kind)
            counts[f"{kind} batch"] = measure_batch_starts(box)
        (dest / COUNTS_GOLDEN.name).write_text(json.dumps(counts, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recapture the start-up batch goldens of this tree.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-goldens", metavar="DIR", type=pathlib.Path,
                      help="directory to write the goldens into (the checked-in ones are in "
                           f"{GOLDENS_DIR.relative_to(TEAM_DIR)})")
    mode.add_argument("--write-source-edges", action="store_true",
                      help=f"rewrite only the recorded source edges, {EDGES_GOLDEN.relative_to(TEAM_DIR)}, "
                           "in place; an unchanged tree leaves it byte-identical")
    parser.add_argument("--no-counts", action="store_true", help="skip the strace counts")
    args = parser.parse_args(argv)
    if args.write_source_edges:
        write_source_edges()
        return 0
    scratch_root = os.environ.get("PGAI_AGENT_KANBAN_TEMP_DIR") or None
    with tempfile.TemporaryDirectory(prefix="startup-goldens-", dir=scratch_root) as scratch:
        write_goldens(args.write_goldens, pathlib.Path(scratch), with_counts=not args.no_counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
