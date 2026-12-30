# PGAI Agent Kanban

**A software shop in a box.** It ships its own releases, watches itself
through OVERWATCH, serves itself through an operator REST API, and
extends without repo access through workflow-type plugins dropped into a
directory.

Drop a requirements document. Walk away. Come back to a tagged release.

The kanban orchestrates specialized AI agents through a single-threaded,
file-driven pipeline that decomposes structured work — software
releases, prose documents, whatever a plugin declares — into discrete,
verifiable tasks, executes them, verifies the result, and ships it. It
runs unattended on a single VPS, driven by cron.

> **Where you are standing.** This file and [ARCHITECTURE.md](ARCHITECTURE.md)
> are repository documents. `install.sh` deposits a different, shorter
> `README.md` at the kanban root (the one under `team/`), so every link
> below is written for a reader with the repo checked out. See
> [Documentation](#documentation) for what an installed root actually
> receives.

---

## Feature census

One sentence, one link per row. Depth lives in the linked document.

| Capability | What it is | Where to look |
|---|---|---|
| **Pipeline** | Six specialized agents (PO, PM, CODER, WRITER, TESTER, CM) advance one release candidate at a time per project through a file-driven, single-threaded pipeline. | [team/OVERVIEW.md](team/OVERVIEW.md) |
| **Workflow-type plugins** | Every workflow type is a directory under `workflows/` with a manifest, hooks, and an optional pipeline — the engine reads capabilities, never type names, and fails closed on unknown types. | [team/workflows/README.md](team/workflows/README.md) |
| **The Loop + blocking census** | Quality findings become filed bugs, never stops; every gate in the tree is inventoried and classified in a census enforced by lint. | [team/SOP-core.md](team/SOP-core.md) |
| **Read-order manifests** | Each role's governance reading list is a plain-text manifest at `read-order/<role>.txt` — a document not named there is not read by that role, and per-role byte budgets narrate rulebook growth without blocking. | [docs/read-order-manifests.md](docs/read-order-manifests.md) |
| **Resilient verification** | Runners split breakage (fatal) from quality findings (recorded to a findings file, carried into the TESTER report, healed next loop). | [docs/blocking-site-census.md](docs/blocking-site-census.md) |
| **Dual-channel errors** | Every refusal and HALT emits a machine key plus a plain-language message and runnable remedy — error/message/remedy. | [team/SOP-core.md](team/SOP-core.md) |
| **Operator REST API** (experimental — see [status](#operator-rest-api-and-browser-ui-status)) | A FastAPI service (`scripts/api-server.sh`), loopback-only by default, that thin-adapts the operator command surface — a route calls the function its operator script runs, in process, and returns a `{exit_code, stdout, stderr}` envelope; a few routes start the script itself. | [docs/operator-api.md](docs/operator-api.md) |
| **Structured reads** (experimental — see [status](#operator-rest-api-and-browser-ui-status)) | JSON-native reads (`/board`, `/projects/{name}`, `?format=json` on `/metrics` and `/costs`, `/logs/{kind}`, `/traces`) designed for the browser UI, coexisting with the ANSI-pane reads without disturbing them. | [docs/operator-api.md](docs/operator-api.md) |
| **OVERWATCH self-monitor** | A horizontal watchdog with no model wake: one hourly deterministic sweep, plus an on-BLOCK nudge that runs its block triage on a fresh failure instead of at the next sweep. Both run the decision wake, which decides each stop once. | [team/roles/OVERWATCH.md](team/roles/OVERWATCH.md) |
| **Code graph** | An index of each checkout's definitions and of the calls, imports and `source` lines that join them, queried with `scripts/code-graph.sh` or its read-only REST routes; every CODER, WRITER, TESTER and PM dispatch builds or refreshes it and tells the agent what it offers. | [docs/OPERATIONS.md](docs/OPERATIONS.md#code-graph) |
| **Two-phase upgrade** | `upgrade.sh` runs as a small stable Phase-1 bootstrap in the installed tree, then execs into the dev-tree's own `upgrade.sh --phase2` for the real deposit — so upgrades honor the version being installed, not the version already installed. | [team/scripts/upgrade.sh](team/scripts/upgrade.sh) |
| **Provider abstraction** | Two provider wake lanes ship, `wake/claude.sh` and `wake/codex.sh`. Claude is the supported production provider; the Codex lane is exercised and ships experimental. Switching between them is a `switch-provider.sh` call, not a refactor. | [docs/codex-known-issues.md](docs/codex-known-issues.md) |
| **Browser UI (sibling repo)** (experimental — see [status](#operator-rest-api-and-browser-ui-status)) | The kanban ships the API; a separate `pgai-agent-kanban-ui` repository ships the browser dashboard that consumes it — deliberate separation, not delayed. | [docs/operator-api.md](docs/operator-api.md) |

Every capability above is checkable against the tree of the release you
are reading. If a row's link is broken or its file is missing, that is
a bug, not a promise.

### Operator REST API and browser UI status

Experimental — full automated coverage; the interface contract is
published and versioned (`docs/api/icd.json`, with the current version in
`docs/api/ICD_VERSION`); operator field-testing in progress; surfaces may
be refined.

This applies to every reader-facing mention of the REST API and the
sibling browser UI in this document, in [docs/operator-api.md](docs/operator-api.md),
and in the quickstart flows below. The underlying scripts the API
fronts are stable; the HTTP surface is the part still being field-tested.

---

## The agents

Seven role files ship under `team/roles/`, one per agent. Six of them are
the pipeline that advances a release candidate; the seventh watches the
system from outside it and never advances a release.

| Agent | Role file | What it does |
|---|---|---|
| **PO** | [team/roles/PO.md](team/roles/PO.md) | Validates a human-authored brief and expands it into a requirements document. Operator-invoked (`scripts/po-agent.sh`); no cron line ships for it. |
| **PM** | [team/roles/PM.md](team/roles/PM.md) | Decomposes a requirements document into ordered tickets across the agent queues. |
| **CODER** | [team/roles/CODER.md](team/roles/CODER.md) | Implements code changes from decomposed tickets, in a per-task git worktree off the RC branch. |
| **WRITER** | [team/roles/WRITER.md](team/roles/WRITER.md) | Authors standalone documents — guides, role files, SOPs, release notes — under the same git contract as CODER. |
| **TESTER** | [team/roles/TESTER.md](team/roles/TESTER.md) | Verifies the RC against its requirements and files findings as bugs. Observation-only. |
| **CM** | [team/roles/CM.md](team/roles/CM.md) | Opens RC branches, applies ship policy, tags and ships. The only role that touches origin. |
| **OVERWATCH** | [team/roles/OVERWATCH.md](team/roles/OVERWATCH.md) | Horizontal self-monitor on its own schedule. Auto-fixes a whitelist of provably-safe wedges, files bugs for everything else, never advances a release. |

Each of the seven also has a governance reading manifest at
`team/read-order/<role>.txt`. A document not named in a role's manifest is
not read by that role — see [docs/read-order-manifests.md](docs/read-order-manifests.md).

---

## Security

**What this tool is for.** It is for people who want to run agents, not
sit with them. The agents decide from your requirement documents with no
human in the loop; that is the design. An interactive session with an
assistant, where you watch and approve each step, is the other way to
work and has its own benefits; the provider's own tools do that well.
This tool does the unattended way.

**What that means.** Every agent runs with the provider's permission
checks and sandbox switched off — the Claude CLI with
`--dangerously-skip-permissions`, the Codex CLI with
`--dangerously-bypass-approvals-and-sandbox` — because no one is there
to answer a prompt. Each agent has the installing user's rights, and the
wake sources the install's `secrets` file into the environment it
inherits. A file that carries instructions — a requirement, a bug file,
a README, text pasted from an issue tracker — can make an agent run any
command that user can run. The open permissions are how the tool works,
not a defect, and there is no restricted mode.

The `git` shim on every non-CM agent's `PATH` is a guard against
mistakes, such as a push made out of habit. A process that calls git by
its absolute path passes it; it is not a security boundary.

**Your risk, and how to limit it.** You, the operator, accept what the
agents do. Limit it three ways:

1. **Sandbox it.** Run the kanban as a dedicated OS user, in a container,
   or in a VM. The container mounts your home directory;
   [docs/docker.md](docs/docker.md#what-the-container-isolates-and-what-it-does-not)
   says what that does and does not isolate.
2. **Run it on a development box, container or VPS** — never on a
   production server.
3. **Give the agents keys only for what they should reach.** Every
   credential in `secrets` or the user's environment is the agents'
   credential: use scoped tokens and per-repository keys, and leave out
   anything they should not touch.

**The one built-in human check.** A release-workflow requirement whose
`## Human Approval Required` is `required` gets a HUMAN-APPROVE task
before its release, and nothing ships until a person advances it. A
pending approval shows in the dashboard's human-review window, with the
commands to approve or reject it. The default is `auto`: no approval
step. The check gates the release, not the work — the agents have already
run by the time it appears.

**Treat every intake file as code.** Anything put into a project's
`bugs/`, `priority/` or `requirements/` folder is instructions the agents
act on with your rights. Read it before you drop it in.

---

## Prerequisites

- **Read [Security](#security) first.** Agents run with the provider's
  permission checks and sandbox off, as the installing user; choose that
  user and host before you install.
- **A provider CLI, signed in on this host** — the Claude Code CLI
  (`claude`; run it once and log in, or set `ai_auth_mode = apikey` and
  put the key in `secrets`) or the Codex CLI (`codex`, after
  `codex login`). Every agent wake that runs a model spends usage on that
  account — subscription quota or API charges — for as long as the
  schedule runs.
- **tmux ≥ 3.1** — the dashboard's layout uses `split-window -l N%`
  sizing, and the dashboard launcher refuses to start below 3.1, naming
  the version it found.
- **Python 3.12 or newer** — `install.sh` refuses an older interpreter
  before it writes anything, and the wake, the OVERWATCH sweep, the
  cleanup scripts and every operator command refuse to run on one. Also `git`, `bash`, and `curl`.
- **cron** — the pipeline is driven by cron ticks. Container hosts
  without cron can substitute the bundled scheduler, installed with
  `install-pseudocron.sh`; see [docs/pseudocron.md](docs/pseudocron.md).

## Demo spine

The shortest path from empty directory to a running kanban. Every
command is verbatim; adjust the URLs to your fork.

<!-- doc-lint: skip — installation narrative requiring a fresh checkout with no prior kanban install, a registered project, and a live kanban root; the harness cannot establish these prerequisites, and several commands call scripts at absolute install-root paths the ephemeral tempdir does not provide -->
```bash
# 1. Clone the repository.
git clone <this-repo> ~/develop/pgai-agent-kanban
cd ~/develop/pgai-agent-kanban

# 2. Install Python deps before installing the kanban (runtime: PyYAML,
#    FastAPI, pydantic, uvicorn, tree-sitter, tree-sitter-bash;
#    requirements-test.txt adds pytest, pytest-cov and pytest-xdist on top
#    of these).
#    Drop --break-system-packages if the target Python is a venv.
pip install -r requirements.txt --break-system-packages

# 3. Install the kanban (default root: $HOME/pgai_agent_kanban).
#    Pass --add-claude-agents / --add-codex-agents to also deploy the
#    role wrappers, and --add-claude-skills / --add-codex-skills to install
#    the staged skills into the Claude Code and Codex skill homes.
#    ./install.sh --help lists every option and what each writes.
#    It writes ~/pgai_agent_kanban/shell-env exporting the root, and every
#    script under scripts/ reads the root from there, so the commands below
#    need nothing exported, in this shell or a new one.
./install.sh

# 4. Register a project (its repo, dev tree, and workflow type). Make the
#    dev tree a clone no one works in (see below).
~/pgai_agent_kanban/scripts/create-project.sh --project my-app \
    --workflow-type release \
    --dev-tree ~/develop/my-app --git-repo <repo-url>

# 5. One-time git setup for release-workflow projects (pushes base branches).
~/pgai_agent_kanban/scripts/init-project-git-repo.sh --project my-app

# 6. Drop a requirements document and let discovery find it. The version in
#    its name is its target version: a new project's default ceilings
#    (max_major = 0) allow v0.Y.Z, so start at v0.1.0, and set the file's
#    ## Target Version line to v0.1.0 too.
~/pgai_agent_kanban/scripts/intake.sh --project my-app v0.1.0-my-feature.md

# 7. Watch the tmux dashboard while cron drives the pipeline.
~/pgai_agent_kanban/scripts/dashboard/create.sh
```

**The dev tree is the kanban's, not yours.** Register a clone no one works in.
The kanban checks out branches there: before a dispatch the wake moves it off
the task's branch and back after, files that appear in it during a task are
moved to `<temp root>/pollution/`, and CM's release steps check out branches
in it. A tree with uncommitted changes or on a branch the kanban did not create
is left alone by the wake, but the release steps still use it: a release sets
uncommitted changes to tracked files aside in a git stash and puts them back
when it exits, keeping the stash and leaving an operator inbox entry when they
no longer apply. Do your own work in a separate clone.

**What to expect after intake.** Nothing visible happens until the next
wake tick. A default install wakes each pipeline agent every five
minutes (the `small` tier; `--wake-tier medium` or `large` fires more
often), so an idle dashboard immediately after intake is the schedule,
not a failure. Then PM decomposes the document
into tasks and the chain runs unattended. `scripts/dashboard/costs.sh`
and `scripts/cost-report.sh --project <name>` show the real spend as it
accrues. Both are commands, not dashboard panes: run them from the
dashboard's window 1 shell or from any terminal at the kanban root. The
figures below come from this project's own release history.

<!-- MEASURED-PACE-GENERATED:BEGIN -->
<!-- generated by team/scripts/generate_measured_pace_docs.py from
     projects/<project>/metrics/rc/v*.json. Do not hand-edit
     between these markers; run 'python3 team/scripts/
     generate_measured_pace_docs.py' (from the repo root) and
     commit the result instead. -->

**Per-task wall time (measured):** 5.4–272.3 min, median 18.0 min. Sample: 486 RC(s), 4368 task(s), window = every rollup available at render time (v1.27.1 .. v4.3.11). This is an RC's own wall-clock duration spread evenly across its tasks (clock-to-clock, including wake-cadence idle time), not an isolated per-task stopwatch reading -- see this generator's module docstring for why.

**Composed RC cost (estimate, not measured):** ~172 min = 1.0×pm bookend + 4.5×coder + 1.3×writer + 1.0×tester + 1.7×cm bookend, each term the average tasks per RC for that role times the median per-task minutes above.

<!-- MEASURED-PACE-GENERATED:END -->

Those numbers are this project's own RC rollups, not a projection for
yours. The kanban does not currently instrument demo runs, so the demos
below carry no duration claim.

**Fastest first run: the demos.** The repo ships four complete, runnable
examples —
[team/demos/helloworld-demo/README.md](team/demos/helloworld-demo/README.md)
(the smallest correct `release` run: one goal, one unit test, one tagged
`v0.1.0`),
[team/demos/chomp-man-demo/README.md](team/demos/chomp-man-demo/README.md)
(a small arcade game built feature by feature through the `release`
workflow, with bugs and priorities dropped in between, each shipping a
tagged release into a local git repo),
[team/demos/three-bears-demo/README.md](team/demos/three-bears-demo/README.md)
(a children's story evolved across five revisions through the `document`
workflow, publishing an artifact each time), and
[team/demos/testing-only-demo/README.md](team/demos/testing-only-demo/README.md)
(a read-only audit of your Chomp-Man run's latest tag, producing a report
instead of a release). Evaluating the framework? Run a demo first — every
file you need is included. See [team/demos/README.md](team/demos/README.md)
for the recommended order.

To re-check the helloworld flow without the hands-on tour,
`team/scripts/harness/helloworld-flow-check.sh` runs that same demo end
to end against a throwaway, self-registering project root and prints a
pass/fail line for each of the decompose, verify, and ship stages.
Nothing under your live kanban root is read or written.

---

## API quickstart

The REST API is experimental — full automated coverage; a published,
versioned contract; operator field-testing in progress; surfaces may be
refined. See [Operator REST API and browser UI status](#operator-rest-api-and-browser-ui-status)
above.

Three commands that reach a running server. `$KANBAN_ROOT` is your
install root — `~/pgai_agent_kanban` unless you moved it.

<!-- doc-lint: skip — starts a long-running loopback service and then queries it; the harness must not start a background server on the host, and the two curl calls are meaningless without the server the first line starts. The api-server.sh citation itself is checked from the feature census row above. -->
```bash
# 1. Start the API server (it binds a loopback address by default).
$KANBAN_ROOT/scripts/api-server.sh start

# 2. Read the unified kanban board (one JSON call, every project, every column).
curl -sS http://127.0.0.1:8300/board

# 3. Halt a project (an operate verb — mutations are POST).
curl -sS -X POST http://127.0.0.1:8300/operations/halt \
    -H 'Content-Type: application/json' \
    -d '{"project": "my-app"}'
```

Every operate endpoint returns the same envelope — the raw exit code,
stdout, and stderr from the underlying script:

```json
{
  "exit_code": 0,
  "stdout": "halt: HALT signal set for project my-app (…/projects/my-app/HALT)\n",
  "stderr": ""
}
```

HTTP status derives from `exit_code`: `200` on `0`; on a refusal or a
failure, the status the refusal's kind maps to, listed in full under
"The envelope" in [docs/operator-api.md](docs/operator-api.md#the-envelope).
The API never re-interprets script output — a
warning to stderr with exit 0 is a warning in the envelope with HTTP
200. The interactive Swagger UI is at `http://127.0.0.1:8300/docs`; port
8300 is the default and is settable with `PGAI_API_PORT`.

By default the server binds a loopback address and the startup guard
refuses any other. Reach it from your workstation with an SSH tunnel or
a SOCKS proxy. With `[api] localhost_only = false` in `kanban.cfg` it
binds every interface (`0.0.0.0`), or `host` when that names a
non-loopback address; the API has no authentication, so anyone who can
reach the port can read the kanban and change its state. See
[docs/operator-api.md](docs/operator-api.md) for the full model.

---

## Feeding the system

Three intake types, all plain Markdown, all discovered automatically.
`intake.sh` routes on the filename prefix.

| Intake | Filename shape | Lands in | Versioning |
|---|---|---|---|
| Bug | `BUG-NNNN[-YYYYMMDD]-slug.md` | `projects/<name>/bugs/` | bundled into the next patch release |
| Priority | `PRIORITY-NNNN[-YYYYMMDD]-slug.md` | `projects/<name>/priority/` | bundled into the next patch release |
| Requirements | `vX.Y.Z-slug.md` | `projects/<name>/requirements/` | declares its own target version |

The filename rules — including what a malformed file does instead of
being silently dropped — are owned by
[docs/public-contract.md](docs/public-contract.md).

A requirements document carries control fields (`## Target Version`,
`## Workflow Type`, `## Test Required`, `## Source Branch`,
`## Human Approval Required`), goals, deliverables, and testable
acceptance criteria. Discovery processes bugs first, then priorities,
then requirements — exactly one action per iteration, blocked entirely
while a release candidate is in flight.

To have the kanban manage its own source (the self-build pattern),
register the framework's repository the same way you would any other
project — there is no special flag, no special mode:

<!-- doc-lint: skip — self-build registration example requiring a live kanban root and a real git repository URL; <repo-url> is a placeholder the operator replaces with their own fork or clone URL -->
```bash
~/pgai_agent_kanban/scripts/create-project.sh --project pgai-agent-kanban \
    --dev-tree ~/develop/pgai-agent-kanban \
    --git-repo <repo-url>
```

---

## Design principles

- **Files on disk are the source of truth.** No database. Git is the
  history and the safety net.
- **Single-threaded by design.** One release candidate at a time per
  project; one agent of each type at a time. Zero race conditions,
  traded for raw throughput.
- **Six task states, no REVIEW.** BACKLOG → WAITING → WORKING →
  DONE / BLOCKED / WONT-DO. There is deliberately no "needs human
  review" state — accumulating review items is the death of autonomy.
  If a human is needed, the task is BLOCKED with a clear reason.
- **TESTER reports, CM decides.** TESTER categorizes findings (pass,
  gap, bug); CM ships unless verification could not complete. Found
  bugs become intake files for the next iteration.
- **Quality findings never stop the line.** Lint findings ride a
  machine-readable findings file into the TESTER report as non-blocking
  line items — each cites or files a bug, and the next iteration fixes
  it. Only breakage stops a suite.
- **The intake file encodes the human's decision; agents execute it.**
  Requirements, bug, and priority files are where the operator
  constrains the work — file allowlists, must-not-modify guards,
  acceptance tripwires.
- **Per-task git worktrees.** CODER and WRITER work in disposable
  worktrees off the RC branch; TESTER verifies in a detached-HEAD
  worktree. The canonical checkout is never an agent's working
  directory.
- **Local-only git for non-CM agents.** Working agents branch, commit,
  and merge locally, and their role files forbid fetching or pushing; a
  `git` shim on their `PATH` stops the common mistakes but is not a
  security boundary ([Security](#security)). CM touches origin at
  exactly two moments per release.
- **Loopback API by default.** By default the API binds `127.0.0.1`, and
  while `[api] localhost_only` is `true` (the default) it refuses any
  address that is not loopback. SSH does the exposure.

---

## Operating it

- **Dashboard.** A tmux surface showing every project's queues, agent
  activity, progress, HALT state, and next cron firings, side by side.
  The window and pane inventory is in [docs/dashboard.md](docs/dashboard.md).
- **HALT controls.** `touch $KANBAN_ROOT/HALT` stops everything;
  `projects/<name>/HALT` stops one project; a `HALT-AFTER` token drains
  the current release to completion and then halts — the timing-
  agnostic way to say "stop after this one ships."
- **Cost visibility.** Every agent invocation records provider, model,
  and token counts; rollups per day, per release, per agent, per
  provider. `scripts/cost-report.sh` answers "what did today cost"
  with real numbers.
- **Per-project release hooks.** Drop executable hook scripts in
  `projects/<name>/hooks/` and CM runs them at the right moments — bump
  a `pyproject.toml`, regenerate a TOC, whatever your deliverable needs:

  ```
  projects/<name>/hooks/
  ├── cm-release-pre-squash.sh   # before the squash to main
  ├── cm-release-pre-tag.sh      # before the tag
  └── cm-release-post-tag.sh     # after the tag (best-effort)
  ```

  Which hooks belong in the project folder and which in the repository's
  own `.pgai/hooks/` is stated once in
  [docs/OPERATIONS.md, "What lives where: the repository's `.pgai/` folder and the project folder"](docs/OPERATIONS.md#what-lives-where-the-repositorys-pgai-folder-and-the-project-folder).
- **Provider agents and skills.** `install.sh` and `upgrade.sh` deploy
  the role wrappers with `--add-claude-agents` / `--add-codex-agents`.
  Skills — the kanban's own and any you add — are staged in
  `skills/<provider>/<name>/` under the kanban root;
  `scripts/install-skills.sh` installs them into the provider CLI homes,
  and `install.sh` and `upgrade.sh` run it after the deposit with
  `--add-claude-skills` / `--add-codex-skills`. See
  [docs/operator-commands.md, "install-skills"](docs/operator-commands.md#install-skills--install-staged-skills-into-the-provider-cli-homes).

---

## What this doesn't try to be

- **Not a SaaS.** It runs on your VPS, with your data. The API is
  loopback-only by default and there is no HTTP-layer authentication in
  this release — SSH is the authentication.
- **Not multi-tenant.** One operator per install. Any auth story is
  future work, not a shipping feature.
- **Not no-code.** You write requirements documents, YAML pipelines
  and each project's own README (`projects/<name>/README.md`).
- **Not infinitely parallel.** Single-threaded per repository, on
  purpose. One RC at a time is the reliability mechanism.
- **Not TLS-terminated.** Traffic on the loopback socket doesn't leave
  the box; the SSH tunnel encrypts the wire.
- **Not the browser UI.** The UI ships as a sibling repository
  (`pgai-agent-kanban-ui`) that consumes the API; keeping them
  separate is deliberate — the transport is the contract.
- **Not finished.** It is a framework that improves with use; agent
  reasoning traces accumulate into evidence that refines the role
  files.

---

## Documentation

These pages live in the repository checkout. Every link resolves from
the repository root.

| Page | What it covers |
|---|---|
| [HOW_TO.md](HOW_TO.md) | Install, configure, register projects, daily operation |
| [ARCHITECTURE.md](ARCHITECTURE.md) | The system model and the architectural contract |
| [ROADMAP.md](ROADMAP.md) | Where the project is headed: field-driven next steps and the bar for a new provider |
| [docs/operator-api.md](docs/operator-api.md) | The REST API (experimental — see [status](#operator-rest-api-and-browser-ui-status)), envelope, endpoints, and the loopback trust boundary |
| [docs/operator-commands.md](docs/operator-commands.md) | Every operator command, flags, and examples |
| [docs/public-contract.md](docs/public-contract.md) | The stable surface — what changes only with a major version |
| [docs/pseudocron.md](docs/pseudocron.md) | Scheduling without cron (containers) |
| [docs/docker.md](docs/docker.md) | Container workspace (Debian, Rocky Linux 9 and claude-abliterated flavors): build with `scripts/container-build.sh` → launch a shell → start pseudocron and the dashboard yourself |
| [docs/dashboard.md](docs/dashboard.md), [docs/DASHBOARD-PANES.md](docs/DASHBOARD-PANES.md) | The tmux dashboard |
| [docs/projects-cfg.md](docs/projects-cfg.md) | The project registry format |
| [docs/operator-troubleshooting.md](docs/operator-troubleshooting.md) | When something looks wrong |
| [docs/quarantine-recovery.md](docs/quarantine-recovery.md) | Rejected-intake recovery |
| [docs/disk-hygiene.md](docs/disk-hygiene.md) | Log and artifact housekeeping |
| [docs/codex-known-issues.md](docs/codex-known-issues.md) | The experimental Codex lane |
| [docs/hybrid-shop-setup.md](docs/hybrid-shop-setup.md) | Mixed human + agent development |
| [docs/creating-a-workflow.md](docs/creating-a-workflow.md) | Author a new workflow-type plugin end-to-end |
| [docs/read-order-manifests.md](docs/read-order-manifests.md) | Add or remove a document from a role's wake; the governance byte budgets |
| [team/workflows/README.md](team/workflows/README.md) | The plugin surface — manifest, hooks, `pipeline.yaml` |
| [team/demos/README.md](team/demos/README.md) | The four demos and the order to run them in |

**What an installed root receives is narrower.** `install.sh` copies the
governance tree — `SOP-core.md`, `DIRECTIVES.md`, `OVERVIEW.md`,
`roles/`, `read-order/`, `workflows/`, `demos/`, `scripts/` — plus
exactly the `docs/` pages named in `team/config/docs-manifest.txt`. That
manifest is the transitive closure of the `docs/` references the
installed governance files cite; the rest of `docs/` is
repository-checkout material by design. If you are standing on an
installed root and a page above is not under `$KANBAN_ROOT/docs/`, read
it here in the checkout.

---

## License

PGAI Agent Kanban is released under the MIT License. The full text is in
[LICENSE](LICENSE).

---

*The framework that builds itself can build for you.*

See CHANGELOG.md for release history.
