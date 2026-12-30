# Coding Standards

This document is the authoritative list of coding standards for the
shop. Every code-producing role — human or AI agent — must follow it,
in the kanban itself and in every project the kanban builds. The
directives are written in imperative voice. Each one is followed by a
single-line rationale naming the failure mode it prevents.

If a specific requirement says otherwise, the requirement wins for
that ticket and the deviation is documented in the ticket. Silence
means these directives apply.

## Directives

1. **Split code by concern; one implementation per operation.**
   Duplicated implementations of the same operation drift out of sync
   and turn every bug into two bugs.

2. **Keep surfaces thin.** CLIs, dashboards, and API handlers are
   adapters over shared logic — they parse input, call into the core,
   and format output; they must not carry business rules of their own.
   Business rules embedded in a surface cannot be reused by the next
   surface without being copied.

3. **Put shared code in a `lib/` package and import it; never copy
   it.** Copy-paste sharing forks behavior the first time either copy
   changes and there is no compiler or test that will tell you.

4. **Write shared code generic enough that a future REST API (or
   another surface) can consume it unchanged.** Shared code shaped
   around one caller becomes private code the moment a second caller
   needs it, and the next surface pays the cost of extracting it.

5. **No hardcoded operational values.** Anything an operator might
   change lives in a config file with a commented `_example` companion;
   no hardcoded paths; missing required config fails loud and names the
   key. Hardcoded values hide the moving parts and make every
   deployment a code edit.

6. **Every script and CLI entry point ships a `--help` that describes
   every argument it accepts.** `--help` is the contract between the
   operator and the tool; a missing or stale `--help` is a silent lie
   to the next person who runs it.

7. **Scaffolding and documentation ship with the feature, in the same
   RC.** Config examples, README sections, and generators land in the
   same release as the code they describe. A feature that ships
   without its scaffolding and docs is a feature the next operator
   cannot adopt.

8. **Comments, docstrings, help text, log lines, and output strings
   describe behavior, never process history.** Do not cite bug IDs,
   ticket IDs, requirement versions, or internal framework versions
   in the code or its runtime output. Exceptions carry over from prior
   practice: format or usage examples that use bug- or version-shaped
   values, skip annotations that cite an OPEN follow-up bug, and
   references to EXTERNAL constraints such as upstream issues, CVEs,
   or RFCs. Anything else kept deliberately is suppressed in the
   allowlist sidecar with a justification, never with a marker comment
   written into the file — see "One hygiene lint enforces directive 8"
   below. Git history and task state hold the "why"; the code holds
   the meaning, and process residue in shipped code pollutes every
   downstream reader's context.

9. **Any REST API serves interactive contract docs (Swagger, OpenAPI,
   or equivalent) and a versioned contract file.** Without published,
   pinnable contract docs, every client integrates by reading server
   source, and every server change is a silent break.

10. **Default stack: Python 3.12+ for logic, bash for orchestration.**
    Deviate only when the requirement says otherwise and name the
    reason in the ticket. A consistent default stack is what lets one
    reader debug code written by another.

11. **Ship Docker and compose deployment artifacts where
    containerization makes operational sense, to the fail-loud
    entrypoint standard.** Entrypoints that swallow startup failures
    turn a broken deployment into a silently degraded one — fail loud
    at start so the operator sees the problem before traffic does.

12. **No inline Python in bash.** A bash script calls a Python module
    through `pp_run_ops` or `python3 -m`; it never carries the logic
    in a heredoc, a `python3 -c` string or a here-string. Put the logic
    in a function in a Python module — in the kanban, under
    `pgai_agent_kanban/` — and have the script call it.
    `team/scripts/lint_inline_python.py` counts each shape in every
    non-test script under `team/scripts` and in `install.sh` against
    `team/config/inline-python-allowlist.txt`. That allowlist is empty,
    so any inline Python in a scanned file is a finding: move it into a
    module, never add an entry for it. Python inside a heredoc cannot
    be imported, reused, or unit tested, so the next caller who needs
    it copies it.

13. **A helper lives in exactly one module, and every caller imports
    it.** Before you write an atomic file writer, a `status.md`
    section reader, a version or timestamp parser, an INI reader, or a
    path-traversal check, import the owning one — the table under
    "Four ratchet lints enforce directives 12–14" names each owner. If
    no owner exists yet, the first copy becomes the owner, in a
    `lib/` module (directive 3). `team/scripts/lint_python_duplicates.py`
    reports a deny-listed helper defined outside its owner and any
    function whose body matches another's, against
    `team/config/python-duplicates-allowlist.txt`; when you replace a
    copy with an import, lower or remove its entry in the same change.
    A private copy is invisible to whoever fixes the original, so the
    bug lives on in the copy.

    A `## ` field in a markdown file is read only through
    `read_section` from `pgai_agent_kanban.lib.md_sections` (Python;
    `pgai_agent_kanban.task_status` re-exports it unchanged) or
    `read_md_field` and `read_md_fields` from
    `team/scripts/lib/md_field.sh` (bash, which run the same reader);
    never find a section by matching its heading yourself.
    `team/scripts/lint_section_parsers.py` reports code that does.

14. **An API route and its CLI script call the same Python function.**
    The route imports the function and calls it; the bash script
    reaches the same function through `pp_run_ops`; neither shells out
    to the other or carries its own copy. Declare the function in the
    verb's `impl` column in `team/config/operator_verbs.manifest` as
    `module:<dotted.module.function>` — `shell` marks a verb not yet
    converted. `team/scripts/lint_api_route_impl.py` checks every
    `module:` row and holds the number of `shell` rows to
    `team/config/api-route-impl-baseline.txt`; when you flip a row to
    `module:`, lower the baseline in the same change. A route and a
    CLI that reach one operation by two paths give two answers the
    first time either path changes.

## A help path prints completely and exits 0

Directive 6 says every entry point ships a `--help`. This is how that
help path must behave: it MUST print its complete help text and then
exit 0, on every invocation, including under `set -euo pipefail`.
Determinism is part of the requirement, not a refinement of it. A help
path that exits 0 almost every time is a failing help path, because a
documentation check that runs the command and reads its exit status
will reach different verdicts on an unchanged tree.

**The obvious shape does not guarantee it.** A script that builds its
help text out of its own leading comment block invites a pipeline
ending in a reader that stops early:

```bash
# Do not write this.
grep '^#' "$0" | sed 's/^# \{0,1\}//' | head -40
```

`head -40` closes its read end the moment it has forty lines. When the
header is longer than that, the upstream stages are still writing into
a pipe with no reader, so they are killed by SIGPIPE and exit 141.
`pipefail` promotes that 141 to the status of the whole pipeline and
`set -e` terminates the script on it — before the `exit 0` on the next
line ever runs. The help text has already been printed, completely and
correctly; only the status is wrong. Whether it happens at all is a
scheduling race between the reader exiting and the writer's next
`write()`, so the same command exits 0 nearly every time and non-zero
once in a while. A single successful run proves nothing about this
shape.

**Print a header with the shared helper.** A script whose help is its
leading comment block calls `header_help_print` from
`team/scripts/lib/header_help.sh`:

```bash
    -h|--help)
      # shellcheck source=lib/header_help.sh
      source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/header_help.sh"
      header_help_print "${BASH_SOURCE[0]}"
      exit 0
      ;;
```

The script path goes through `readlink -f` before `dirname`, so the lookup
lands in the real `scripts/` directory when the script is invoked through a
symlink on an operator's PATH. Every entry script under `team/scripts` uses
this form; `team/tests/unit/test_entry_scripts_symlink_safe.py` pins it.

A script one directory deeper, such as one under `team/scripts/dashboard/`,
reaches the same `team/scripts/lib/header_help.sh` one level up:

```bash
      # shellcheck source=../lib/header_help.sh
      source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
```

Inside the helper, one `awk` reads the script file and writes straight to
stdout, so no pipe stage sits between extraction and output. It prints from after the shebang to
the first non-comment line, strips the `# ` prefix and leaves out
`# shellcheck` directives, so there is no line count to keep in step
with the header.

**Any other extraction drains, then slices.** Help text built some other
way captures the extraction to end of input first, then narrows it
locally. `mapfile` reading a process substitution always consumes its
producer to EOF, so nothing downstream can close the pipe early, and an
array slice cannot signal anything. Narrow by an offset found in the
captured lines, such as the `Usage:` line, never by a hand-typed line
count, which goes stale the moment the header changes. What the rule
fixes is the order: capture all of it, then cut.

**The rule is checkable by reading the script.** Look at the help
branch and ask one question: can anything downstream of the extraction
stop before its input ends? If the text reaches stdout through a pipe
whose final stage is `head`, an `awk` or `sed` that quits at a line
count, or a `read` loop that breaks early, the help path does not
comply — regardless of the status it returned the last time anyone ran
it. A compliant help path calls `header_help_print`, or holds the whole
text in an array or variable between extraction and output; whatever
narrows it works on that captured copy rather than on a live pipe, and
the branch ends in an explicit `exit 0`.

Apply this whether or not the script sets `pipefail` today. Written
the compliant way, a help path cannot be broken by someone adding
`set -o pipefail` later, or by a header that grows past a limit
nobody remembers choosing; written the other way it is latent, and
becomes live on the day a line is added to the comment block above it.

## Start-up files use builtins and read each config file once

The start-up path is what every wake batch sources before its first pass:
the wake shims `team/scripts/wake/claude.sh` and `wake/codex.sh`;
`wake_entry.sh`, `script_common.sh`, `active_provider.sh`,
`wake_common.sh`, `wake_bootstrap.sh`, `config_loader.sh`,
`ini_parser.sh`, `pp_run_ops.sh` and `env_bootstrap.sh` in
`team/scripts/lib/`; and every library they source. It runs on every firing of every role for every project, so a file
on it takes paths, timestamps and case changes from the builtin helpers
below rather than from `dirname`, `date` or `tr`, and reads a config file
through a load scope rather than one `awk` per key. `measure-starts.sh`
counts what it starts (`docs/OPERATIONS.md`, "Measuring what a batch or a
pane starts").

### The start-up helpers

`team/scripts/lib/path_builtins.sh` defines these functions and nothing
else. Each answers what the command beside it prints, without starting a
process:

| Helper | Answers |
|---|---|
| `path_dirname_into VAR PATH` | `dirname -- PATH`: trailing slashes ignored, `.` for a path with no slash or an empty one, `/` for slashes only |
| `path_abs_dir_into VAR PATH` | `$(cd "$(dirname PATH)" && pwd)`: the logical absolute directory holding PATH. `CDPATH` is never searched; `PWD`, `OLDPWD` and `CDPATH` are as they were afterwards. A directory it cannot enter sets VAR to `""` and returns 1 |
| `clock_epoch_into VAR` | `date +%s` |
| `clock_iso_seconds_into VAR [EPOCH]` | `date -Iseconds`, the offset with its colon (`+05:30`, `+00:00`) |
| `clock_compact_stamp_into VAR [EPOCH]` | `date +%Y%m%d-%H%M%S` |
| `clock_format_into VAR FORMAT [EPOCH]` | `date +FORMAT` for every conversion strftime shares with `date` (not `date`'s own `%N` or `%:z`); FORMAT holds no `)` |
| `ascii_lower_into VAR VALUE`, `ascii_upper_into VAR VALUE` | `tr '[:upper:]' '[:lower:]'` and its upper-case twin, for ASCII values only: keys, enumeration values, role and state names |

Every helper writes its answer into the variable VAR names, never to
stdout, so call it as a plain command: `_dir="$(path_dirname_into ...)"`
forks and defeats it. VAR must not start with `_pb_`, nor be `OLDPWD` or
`CDPATH` for `path_abs_dir_into`. To take several stamps of one second, read
the clock once with `clock_epoch_into` and pass that EPOCH to each. The
file's header is the full contract.

### When a start-up file sources them

Before its first path or time computation. A library has no helper to find
its own directory with yet, so it takes it from `BASH_SOURCE[0]` by
parameter expansion, sources the helpers from there, then makes it absolute
if it needs to:

```bash
_EXAMPLE_LIB_DIR="${BASH_SOURCE[0]%/*}"
[[ "${_EXAMPLE_LIB_DIR}" == "${BASH_SOURCE[0]}" ]] && _EXAMPLE_LIB_DIR="."
# shellcheck source=path_builtins.sh
source "${_EXAMPLE_LIB_DIR}/path_builtins.sh"
path_abs_dir_into _EXAMPLE_LIB_DIR "${BASH_SOURCE[0]}"
```

- **Keep the `source "${VAR}/file.sh"` form**, double quotes and braces:
  it is the form `lint_engine_size_dupe.py`'s source graph resolves.
- **`env_bootstrap.sh` sources the helpers above its early return** for a
  preset root, so a caller that presets the root still has them.
  `wake_entry.sh` sources them itself, because it computes paths before it
  first sources `env_bootstrap.sh`.
- **An entry script's own self-locating line stays as it is.** It runs
  before any helper exists and goes through `readlink -f` for a symlinked
  invocation ("A help path prints completely and exits 0", above);
  `team/tests/unit/test_entry_scripts_symlink_safe.py` pins it.
- **The kanban root keeps `realpath -m`** in `env_bootstrap.sh`. It
  resolves symlinks, which `cd` and `pwd` do not, and accepts a root that
  does not exist yet.

### The config load scope

Outside a scope every `read_ini` runs one `awk` over the file.
`team/scripts/lib/ini_parser.sh`'s load scope reads the file once, with one
`awk`, into the shell's memory, and `read_ini_into` answers from that copy
with no subshell and no program:

```bash
ini_scope_open "$cfg"
read_ini_into lock_wait "$cfg" wake lock_wait_seconds 120 || :
read_ini_into pm_mode "$cfg" chain pm_mode automatic || :
ini_scope_close "$cfg"
```

- **`ini_scope_open FILE` opens it.** Until the matching `ini_scope_close
  FILE`, `read_ini`, `read_ini_into`, `list_ini_sections` and
  `list_ini_keys` answer for FILE from the copy, with the output, messages
  and status they give reading the file. Opens nest; the close matching the
  first open forgets the copy. Name the file by the same path string,
  absolute, in every call.
- **`read_ini_into VAR FILE SECTION KEY [DEFAULT]` reads in it.** It sets VAR
  to what `read_ini` prints for the same arguments and returns its status;
  on status 1 VAR is `""` and `read_ini`'s message goes to stderr. Outside a
  scope it runs `read_ini` in a command substitution.
- **`write_ini` drops the file from the scope** of the shell that wrote it
  (`ini_scope_drop`), so a later read there sees what was written: reads go
  to the file until a later `ini_scope_open` reads it again.
- **A scope lasts one operation, not a script.** Open it around one
  function's or one block's reads and close it on every return path; a
  missed close leaves the shell answering from the copy. An edit to the
  file while a scope is open is not seen until the copy is closed or
  dropped, and outside a scope every read goes to the file, so
  a long-running process still sees an edit between two reads. A subshell
  answers from the copy it inherited, and another script starts with none.
- **The environment still wins.** Where a read was `X="${X:-$(read_ini ...)}"`,
  test the variable and read only when it is empty:

  ```bash
  [[ -n "${PGAI_DASHBOARD_COLOR_OK:-}" ]] || read_ini_into PGAI_DASHBOARD_COLOR_OK "$cfg" dashboard color_ok green
  ```

`load_config`, `config_startup_prelude` and `config_export_tunables` each
open one scope on `kanban.cfg` for their own duration, and
`config_loader.sh`'s `_config_loader_env_first` is the environment-wins read
with its export. The header of `ini_parser.sh` is the full contract.

## Several reads share one Python start

Every `read_md_field` call and every queue scan starts `python3`, and a
Python start costs far more than a builtin. Code that makes several reads
together makes them in one start.

### Several fields: `read_md_fields`

`read_md_fields` in `team/scripts/lib/md_field.sh` reads any number of
sections of any number of files in one start and fills a bash array:

```bash
local -a fields=()
read_md_fields fields --section=State --value --section=Summary \
    -- "$status_file" || return 1
[[ "${fields[0]}" == 0 ]] && state="${fields[1]}"
summary="${fields[3]}"
```

- **Call shape:** `read_md_fields ARRAY [--section=HEADING [OPTION...]]... -- FILE...`.
  OPTION is `--value`, `--raw` (body mode, the default), `--drop-comments`
  or any `read_md_field` reading option (`--exact-heading`,
  `--free-spacing`, `--comments`, `--end-at-subheading`, `--end-at-rule`,
  `--closed-fences`),
  and applies to the `--section` before it, so one call mixes modes and
  readings.
- **Result:** two elements per (file, section) pair, files in the order
  named and each file's sections in the order named. `ARRAY[2k]` is the
  status a single `read_md_field` of that pair returns (0 present, 3
  absent, 1 file missing or unreadable); `ARRAY[2k+1]` is what
  `"$(read_md_field ...)"` captures for it. Check each status: the call
  itself returns 1 only for a usage error or a reader that could not run,
  and then leaves ARRAY empty.
- **Underneath** it runs `python3 -m pgai_agent_kanban.lib.md_sections read
  --records`, which prints one `STATUS<TAB>BODY` record per pair, each
  ended by a NUL, with STATUS and BODY exactly what a single read of that
  pair returns and prints.

**When to use which.** One field read once is `read_md_field`: it costs the
same one start and reads more plainly. A function that reads a second
field of the same file, or the same field of several files, reads them with
one `read_md_fields`. Batch only reads that happen at the same point: a
field the code reads after it writes the file, or only when an earlier
field says to, is still read where it is needed. The header of
`md_field.sh` is the full contract.

### The queue snapshot

The wake reads an agent backlog four ways each pass (pending, waiting,
blocked and active tasks) and checks it four times for malformed lines.
All eight come from one start,
`python3 -m pgai_agent_kanban.lib.queue_scan snapshot QUEUE TASKS_ROOT ID_PATTERN`,
which `team/scripts/lib/wake_queue_snapshot.sh` keeps for the pass. Wake
code reads them through its two functions, never by calling
`ops scan_queue` on a backlog itself:

- `wake_queue_snapshot_scan VAR SECTION QUEUE TASKS_ROOT` — SECTION is
  `pending`, `waiting`, `blocked` or `active`;
- `wake_queue_snapshot_malformed VAR QUEUE MARKER_CLASS`.

Each sets VAR to what the separate call it stands for would set it to and
prints that call's stderr, byte for byte; `wake_queue_snapshot_scan` also
returns that call's exit status. A caller decides and logs as it would from
the separate call.

**When it is refreshed.** A stamp file is written by builtin redirection
before each snapshot is taken. A later use with the same working
directory, QUEUE, TASKS_ROOT and id pattern is served from the kept
snapshot only while the stamp still holds that snapshot's token, and the
queue file, the folder of every task a non-done queue line names, and each
such folder's `status.md` when it exists are strictly older than the stamp
(bash's `-ot`). Anything else takes a new snapshot at that use: any write
by the wake or another process, and a queue file, task folder or stamp that
is missing. Its limits:

- A file rewritten with a modification time older than the stamp (`cp -p`,
  `touch -d`) is not seen.
- A snapshot taken in a subshell ends with that subshell.
- With no temp root, a stamp that cannot be written, or a queue line bash
  cannot split as Python does, nothing is kept: every use takes a new
  snapshot.
- When the snapshot call fails, each use makes the separate call it stands
  for.

The header of `wake_queue_snapshot.sh` is the full contract; the
docstring of `pgai_agent_kanban/lib/queue_scan.py` lists the eight sections
and the separate call each reproduces.

## A command-line verb imports only what it uses

A Python start is mostly imports. A command-line entry point imports the
one module that serves the verb it was given, and that module imports what
the verb runs: nothing loaded for another verb, and no writer for a verb
that only reads.

- **A package facade resolves its names on first use.** Importing
  `pgai_agent_kanban.ops` loads none of its submodules: each facade name
  and each submodule name (`write`, `read`, ...) is imported the first time
  it is read, through the module `__getattr__`, and any other name raises
  `AttributeError`. `from pgai_agent_kanban.ops import X` works as before.
  A new facade name goes in `_FACADE` and `__all__` in
  `team/pgai_agent_kanban/ops/__init__.py`; a new submodule in
  `_SUBMODULES`.
- **Verbs dispatch from a fixed table.** The package's `__main__` module,
  which `python3 -m pgai_agent_kanban.ops VERB` runs, maps each verb to the
  module that serves it (`VERB_MODULES`) and imports only that one.
  A new verb goes in its module's `CLI_VERBS` and in `VERB_MODULES` in the
  same change; `tests/unit/test_ops_core.py` keeps the two equal and checks
  that a verb loads no `ops` module its own module does not.
- **A hot read lives in a light module.** `pgai_agent_kanban.lib.md_sections`
  holds the section readers and imports no atomic writer, `dataclasses` or
  error-contract emitter; `pgai_agent_kanban.lib.queue_scan` holds the queue
  scans and imports no `ops` verb module. `task_status` and `ops` re-export
  them unchanged, so existing imports keep working, but a command that only
  reads imports the light module rather than the module that re-exports it.
- **Count imports with `-X importtime`.** Count the `pgai_agent_kanban`
  modules a run reports: that count does not depend on the environment.
  Unit tests hold the hot paths to it: `md_sections read` imports no
  `tempfile`, `inspect` or `dataclasses` and at most four package modules
  (`tests/unit/test_md_sections.py`); `ops scan_queue` and
  `queue_scan snapshot` import at most eight (`test_ops_core.py`,
  `test_queue_scan.py`).

## One hygiene lint enforces directive 8

`team/scripts/lint_hygiene.py` is the shop's single hygiene-lint entry
point. It is a registry of named classes; each finding names its class,
its `file`, its line, and a runnable remedy. Four classes ship today:

| Class | What it flags |
|---|---|
| `provenance` | A bug, priority, task or requirement ID, or a version cited as history (shapes such as `since vN.N`, `(vN.N.N)`, `added in vN` and `vN.N.N+`), in the code surface, the test tree or shipped prose; wording is not checked. |
| `version-named-test` | A test module or test function named for the release that produced it rather than for the behavior it exercises. Test tree only. |
| `comment-drift` | A comment or single-line docstring stating an argument count the adjacent single-line `def` signature contradicts. |
| `operator-literal` | A literal that only resolves on one operator's machine: a `/home/` path naming a real account (label `home-path`), an scp-style `git@<host>:` remote whose host is a private `~/.ssh/config` alias (label `ssh-host-alias`), or an operator's own forge login outside the organisation name the clone URL and licence carry (label `operator-handle`). Scanned across every git-tracked file — see below. |

`operator-literal` reads its own surface, not the directory surfaces the
other three read: every file `git ls-files` lists at `--repo-root`, of
any type, except `release-notes/` and the root `CHANGELOG.md`. The test
tree, `team/tests/`, is scanned for the `operator-handle` label only — the
handle is a finding in a fixture or a test docstring as anywhere else —
while `home-path` and `ssh-host-alias` skip it; its `artifacts/` subtree
takes every label, because those archived snapshots ship as they are. A
`--repo-root` that is not itself the top of a git work tree scans
nothing. Neutral forms are never
findings: `$HOME/...` and `~/...`; an angle-bracket or variable segment
(`/home/<user>/`, `/home/$USER/`); the placeholder account names `you`,
`user`, `youruser`, `username` and `op`, compared ignoring case and
`-`/`_`; `git@github.com:`; and the reserved example domains. Write
shipped examples in those forms — `$HOME/pgai_agent_kanban`,
`~/develop/<project>`, `git@github.com:<org>/<repo>.git` — and use
`/home/<user>/` only where the format expands no variable, such as a
JSON value or a systemd unit.

The lint's version-shaped matchers are anchored against mid-identifier
embedding: a version-shaped token sitting immediately after a `.` is
part of a longer dotted name, not a citation, and is not a candidate.

**It never blocks, without exception.** Both gated runners merge its
per-instance findings into the quality-class findings file and carry on to
pytest, then file at most one aggregated bug per class per run for the next
loop to heal. A malformed allowlist sidecar is one of those findings, not a
case apart — see "The allowlist sidecar" below.

### The allowlist sidecar

Suppression lives in a checked-in, line-level sidecar at
`team/scripts/hygiene-lint-allowlist.json` (override with `--sidecar`).
The lint reads no allowlist directive out of a scanned file, so a marker
comment pasted into the code or the prose suppresses nothing and is
itself the litter directive 8 forbids. A whole-file exemption cannot be
expressed — every entry suppresses exactly one line.

Each entry carries five fields: the hygiene `class` it suppresses, the
repo-relative `file`, a `content_hash` fingerprint of the flagged line's
own text, a `line_hint` for a human reader, and a non-empty
`justification`. The fingerprint is the match key, so an edit elsewhere
in the file never invalidates an entry; editing the suppressed line's
own text does, and the finding reappears on purpose — a changed line is
a line nobody has re-reviewed. A blank or missing `justification`
refuses the whole sidecar load rather than being honoured quietly — as
does an unreadable file, invalid JSON, or an entry of the wrong shape. A
refused load is reported as its own `SIDECAR-MALFORMED` finding naming the
sidecar, the reason it was refused, and the entry at fault where one entry
is at fault; the file then supplies no suppression for that run, so nothing
it would have hidden stays hidden. The lint still exits 0.

Do not hand-author an entry. The lint writes it, and the same command is
the remedy it prints beside every finding:

```bash
python3 team/scripts/lint_hygiene.py \
    --add-suppression <file> <line> <class> "<justification>"
```

The printed form spells `--sidecar` and `--repo-root` out in full; the
defaults resolve to the same two values when you run the lint from the
dev tree. Re-run the lint afterwards to prove the finding cleared — that
re-check is step 2 of the remedy block the lint prints.

## Four ratchet lints enforce directives 12–14

Directives 12 and 14 have one lint each; directive 13 has two, one for
copied helpers and one for hand-rolled `## ` section parsers. Each
compares the tree against a checked-in record of what it holds, and the
record may only fall. The inline-python record is empty, so that lint
demands zero: any inline Python in a scanned file is a finding.

| Directive | Lint | Record it ratchets against |
|---|---|---|
| 12 | `team/scripts/lint_inline_python.py` | `team/config/inline-python-allowlist.txt` — empty; its format is one `<path> <blocks> <python_lines>` line per script. Scans `team/scripts` and `install.sh` |
| 13 | `team/scripts/lint_python_duplicates.py` | `team/config/python-duplicates-allowlist.txt` — one `<family> <path> <symbol> <count>` line per finding key |
| 13 | `team/scripts/lint_section_parsers.py` | `team/config/section-parser-allowlist.txt` — one tab-separated `<path> <class> <reason> <code>` line per site that detects a `## ` heading but reads no value (a section writer, a heading counter); a value-reading site is never listed |
| 14 | `team/scripts/lint_api_route_impl.py` | `team/config/api-route-impl-baseline.txt` — one `shell_rows <count>` line |

**All four are quality class.** Each narrates one line per finding,
writes its findings to the gated runners' quality findings file, and
exits 0 whatever it found. None ever blocks a runner or a release;
TESTER files the findings like any other quality finding, and the next
loop heals them.

### The ratchet, in both directions

The same three outcomes apply to the three lints that count:

- **Something new** — a script with inline Python that has no entry, a
  copy of a helper with no entry, a `module:` row the route or the
  script does not honour — is a finding. Fix the code; never add an
  entry for it.
- **Something above its record** — a script with more blocks or lines
  than its entry, a key counted more often than its entry, more `shell`
  rows than the baseline — is a finding. Fix the code; never raise the
  entry.
- **Something below its record** is a finding too, so the record is
  tightened in the same change that improved the file. Lower the entry
  to the measured value, or remove it when the measured value is zero.
  An entry left loose lets the next change regress back up to it
  unreported.

`lint_section_parsers.py` records sites, not counts. A new site that
reads a value is a finding: read it through the reader instead. A new
site that reads no value gets an entry naming its class — the classes
are in the allowlist's header and the lint's `--help`. An entry whose
site is gone or changed is a finding too, and is removed in the same
change. `--list-sites` prints every site the lint finds.

`lint_inline_python.py` also reports a Python heredoc opened with an
unquoted delimiter (`<<PY` rather than `<<'PY'`) even when its script is
within its counts: bash expands `$` and backticks in that body before
Python sees it.

### Tightening an entry

Each counting lint prints its measured values in its own record's
format, so a tightened entry is copied from the lint, never computed by
hand. The inline-python allowlist is empty and has nothing to tighten.
The duplicates allowlist is edited line by line — its emit mode prints
the measured lines without the file's header comment, so never redirect
it over the allowlist; filter for what you changed instead. For example,
for the duplicated function `_make_envelope`:

```bash
python3 team/scripts/lint_python_duplicates.py --emit-allowlist | grep -F '_make_envelope'
```

Replace the matching line in the allowlist with the printed one, or
delete it when nothing is printed. The baseline's emit mode prints the
whole file, header included, so it may be redirected:

```bash
python3 team/scripts/lint_api_route_impl.py --emit-baseline > team/config/api-route-impl-baseline.txt
```

Re-run the lint afterwards; it reports nothing for the file you
improved. An emit mode prints what the tree measures, not what it
should measure — it is never a licence to raise or add an entry.

### Owning modules

Directive 13's deny-list names the helpers that may be defined only in
their owner, named here as the module you import from (the package
lives under `team/` in the repository). A definition anywhere else,
under any number of leading underscores, is a finding; import from the
owner instead.

| Helper | Owning module |
|---|---|
| `atomic_write` | `pgai_agent_kanban.lib.atomic_write` |
| `has_traversal` | `pgai_agent_kanban.api.validation` |
| `parse_version` | `pgai_agent_kanban.lib.semver` |
| `parse_iso` | `pgai_agent_kanban.lib.timeutil` |
| `read_section` | `pgai_agent_kanban.lib.md_sections` |
| Any regex matching a `## State` heading | `pgai_agent_kanban.task_status` |
| `configparser` parser instantiation (`ConfigParser(`, `RawConfigParser(`, ...) | `pgai_agent_kanban.lib.ini` |

The lint's own module docstring is the authoritative copy of this list
and of the body-normalisation rule behind its `duplicate-body` family.

## One lint caps engine file size

The kanban's shell engines are thin drivers composing single-concern
`lib/` stages (directive 1). `team/scripts/lint_engine_size_dupe.py`
holds every file in its `ENGINE_FILES` manifest under 800 lines
(`--max-lines`); a stage that needs more room becomes a new stage file.
The lint is quality class and exits 0; `run-unit-tests.sh --pre-merge`
fails on a manifest file over the ceiling.

**The ceiling covers the manifest only.** It is not a tree-wide size
limit, and nothing outside `team/scripts/` is checked. These known
files are over 800 lines and outside the manifest:

| File or module | Why it is outside the manifest |
|---|---|
| `team/pm-agent/pm_materialize.py` | The PM plan materializer, the largest module in the tree; it lives outside `team/scripts/` and is not one of the decomposed engines, so its size is unpoliced |
| `pgai_agent_kanban.api.routers.operations` | The REST mutation router, one handler per operator verb; package code outside `team/scripts/` |
| `pgai_agent_kanban.ops.write` | The ops library's write operations; package code outside `team/scripts/` |
| `team/scripts/lib/project_paths.sh`, `lib/projects.sh`, `lib/temp.sh` | Pre-existing utility libraries, not part of the decomposed engines |
| The standalone lints and test runners (`lint_*.py`, `run-unit-tests.sh`, `run-integration-tests.sh`) | Single-purpose tools, not engine drivers or stages |

The lint's module docstring ("CHECK 1: ENGINE SIZE") is the
authoritative copy of the manifest's scope and of this list.

## Gates prescribe, not just diagnose

A deterministic gate that only reports what is wrong forces the reader to
rediscover the fix that was already knowable at the moment of failure.
Every deterministic gate — every lint, freshness check, pre-flight abort,
release-script guard, and pre-tag hook — MUST, on failure, prescribe its own
remedy, not merely diagnose. The test is concrete: a stranger reading only
the gate's failure output, with no other guidance, must be able to clear the
gate.

A "deterministic gate" is any check whose passing condition and whose fix are
both computable from the state the gate inspects. The hygiene lint
(`team/scripts/lint_hygiene.py`) is the seed pattern: on a finding
it prints the offending `file:line`, the exact token that tripped it, the
one-line rule it enforces, and the precise way to clear it. Generalize that
shape to every gate.

### The remedy block: three required parts

On failure a deterministic gate MUST print, in this order:

1. **Cause(s), each with its concrete location.** Name the exact path, line
   number, config key, or field that tripped the check. "Something is stale"
   is a diagnosis of nothing; "`CHANGELOG.md` is missing the `## v1.27.2`
   section" names the file and the field. List every cause when there is more
   than one — the reader fixes what they can see.

2. **A numbered fix block of verbatim-runnable commands.** The commands must
   be copy-paste runnable exactly as printed, in the order printed, with no
   editing required to run them. Number them so the reader follows a sequence,
   not a paragraph. End the block with the re-check command that proves the
   fix worked (typically re-running the gate).

3. **The one-line rule the gate enforces.** State the single standing
   invariant the gate exists to protect, in one sentence, so the reader learns
   *why* the gate fired and not only *how* to silence it. This is what stops
   the reader from defeating the gate instead of satisfying it.

### The house placeholder law

The fix commands carry no angle-bracket placeholders. Never print `<path>`,
`<version>`, `<repo-root>`, or any other bracketed stand-in for a value the
gate could resolve. Where a value is site-specific, the gate derives it at
detection time and prints the actual literal: the gate already knows the
offending path, the current version, the resolved repo root at the moment it
fails, so it emits them. A placeholder the gate could have resolved is a
defect in the gate, not a convenience for the reader.

The only slot that may remain textual is genuinely free-form input that only
a human can author — a justification string, a chosen name — which the gate
cannot know. Even then, print a concrete, filled-in example line the reader
can adapt, never a bare `<slot>`.

### Remedy text lives beside the check

The remedy text is maintained in the same file as the check it describes.
When the check moves, its message moves with it; when a reviewer changes the
check, the now-stale remedy is in the same diff and is caught in review.
Remedy text stored apart from its check drifts silently until the day a reader
runs the printed commands and they no longer clear the gate.

### The non-deterministic exemption

Failures whose fix is not knowable at detection time are exempt from the
numbered command block. Real test-assertion failures, provider or API errors,
and network faults have no verbatim command that clears them — prescribing one
would be a lie.

They are NOT exempt from direction. Each such failure MUST still
name the next diagnostic step: point the reader at the specific evidence to
read next and what to look for in it — for example, "the failing test is
`test_release_gate.py::test_fidelity`; read the assertion tail printed above."
Exempt from prescription, never exempt from telling the reader where to look
next.

### The shape, generically

Gate-specific command text belongs beside each gate, not here. The generic
shape a compliant remedy block fills is:

```
FAIL: <one-line statement of what failed>

Cause(s):
  - <derived path/line/field 1> — <what is wrong with it>
  - <derived path/line/field 2> — <what is wrong with it>

To fix:
  1. <verbatim command, site-specific values already substituted>
  2. <verbatim command>
  3. <re-run the gate to confirm>

Rule: <the one-line invariant this gate enforces>
```

The angle brackets above mark the slots a gate author fills; a compliant gate
never prints them at runtime — by the placeholder law it prints the derived
literals in their place.
