# ICD Changelog — what each contract version added

The operator REST API is a published, versioned contract: `docs/api/icd.json`
is the OpenAPI document, `docs/api/ICD_VERSION` is its version, and
`docs/api/baselines/icd-v<version>.json` is the frozen artifact for every
version ever published. This file is the human-readable companion to those
artifacts. One entry per contract version, newest first, naming every route
the version added and every additive change it made to a route that already
existed.

Consumers pin on `info.version` (see `docs/operator-api.md`, section 9). When
that number moves, the entry here is the work list: read the routes it names,
diff your vendored `icd.json` against the new one, and extend your client.

## How this file is maintained

- **Append-only.** An entry, once published, is history. A later version adds
  a new entry above it; it never rewrites an earlier one, exactly as a
  published baseline file is never re-frozen.
- **One entry per bump, patch bumps included.** Every move of
  `docs/api/ICD_VERSION` gets an entry. A release bumps the contract at most
  once, however many routes it adds, so one entry lists everything that
  release's bump published. The entry lands with the bump, not after it.
- **Routes and additive changes only.** Each entry names the method and path
  of every route added, the request body model and response schema the verb
  census declares for it, and any new optional parameter or response field on
  an existing route. The text of an edited description is not reproduced
  here — a description edit does not move the contract surface.
- **A description-only patch bump gets a short entry.** When a bump changes
  only descriptions or examples, its entry says so, names each route whose
  description changed with one sentence on what the new text documents, and
  states that no route, request field or response field changed. It carries
  no `Routes added` or `Existing routes extended` subsections. The entry
  tells a consumer pinned on the previous version that the bump brings no
  new surface to extend, and what the reworded descriptions now say. This
  rule is the single statement of whether a description-only bump is
  recorded; `docs/operator-api.md` section 9 points here.
- **A route's authority is its census row or its exempt entry.** Every
  registered route is covered by a row in `team/config/operator_verbs.manifest`,
  the operator verb census, or by a route entry with its reason in
  `team/config/operator_verb_census_exempt.txt`;
  `team/scripts/lint_operator_verb_manifest.py` checks that every route is one
  or the other. A verb named beside a route below is that route's census row.

Entries begin at 1.8.0. The route set of every earlier version is frozen in
its baseline file; to recover what an earlier version added, diff the `paths`
objects of two adjacent baselines.

---

## 1.47.0

Minor bump over 1.46.1: one additive response field on `GET /providers`. No
route was added or removed, no response field was removed or renamed, and no
request field was added or made required.

### Existing routes extended (additive)

- **`GET /providers`** — each entry of `providers` gains `tool_state`:
  `found`, `missing` or `unknown`. `unknown` means the wake environment could
  not be loaded (a syntax error in `claude-env` or `secrets`, or the script
  that loads it not finishing in time), so no CLI was looked for; `installed`
  is then `false`, `login.state` is `unknown` and one `warnings` entry says
  why. `installed` stays a boolean and is `true` exactly when `tool_state` is
  `found`. Census row: `provider-status`.

## 1.46.1

Description-only patch bump over 1.46.0.
**`GET /providers`** now lists `key-provider` among the values of
`login.state`: a Codex provider whose configuration file selects a
`[model_providers.<id>]` table with an `env_key` has no Codex login, its
`login.method` is `null`, and it is `ready` (so `ok` can be `true`) when the
variable `env_key` names is set and non-empty in the wake environment. No
route was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.46.0 has no new surface to extend.

## 1.46.0

Minor bump over 1.45.3: one additive response field on five refusals, and one
on the `GET /verdicts` posture. No route was added or removed, no response
field was removed, and no request field was added or made required.

### Existing routes extended (additive)

- **`GET /projects/{project}/tasks/{key}/readme`** — the `404` body
  (`error: "task readme not found"`) and the `422` body (`error: "invalid path
  parameter"`) gain `warnings`, one entry per unknown query parameter, as every
  other object answer carries. Exempt from the verb census.
- **`GET /traces/{trace_id}`** — both `404` bodies (`detail: {error: "trace not
  found", id}`) gain `warnings`. Exempt from the verb census.
- **`GET /verdicts`** — with `details=true`, the `500` for a deferral posture
  that does not resolve gains `warnings` beside `detail`. Census row: `why`.
- **`GET /verdicts`** — with `details=true`, `posture` gains
  `halt_after_event`, present only when `halt_state` is `halted` and the
  project's own HALT-AFTER is pending beside the HALT: its token, `""` when
  it cannot be read. Census row: `why`.

### Statuses and descriptions

- **`GET /projects/{name}/codegraph/callers`** and
  **`GET /projects/{name}/codegraph/tests-for`** — a symbol no indexed file
  defines answers `outcome: not_indexed`, with the call sites (or tests) the
  graph knows of it in `hits`; it no longer answers `answered`. The status code
  stays `200`.
- **`GET /board`** and **`GET /projects/{name}`** — `halt_text` names every
  stop the project is under: `"HALT, HALT-AFTER <event>"` is also the text of
  a project with its own HALT and HALT-AFTER. A HALT-AFTER at the kanban root
  is ignored and no longer reported.

## 1.45.3

Description-only patch bump over 1.45.2.
**`GET /projects/{name}`** now lists `feature` among the workflow plugins its
`workflow_type` field may name, beside `release`, `document` and
`testing-only`. No route was added or removed, no request or response field
was added, removed, renamed or made required, and no response schema changed.
A client pinned on 1.45.2 has no new surface to extend.

## 1.45.2

Description-only patch bump over 1.45.1.
**`POST /operations/reset`** and its `ResetBody` now state that
`discard_branch` also deletes the saved uncommitted-work patches in the
task's `artifacts/block-evidence/` (`dirty*.patch*`, `untracked*.txt*`) with
the rest of `artifacts/`, which a reset without it keeps. No route was added
or removed, no request or response field was added, removed, renamed or made
required, and no response schema changed. A client pinned on 1.45.1 has no
new surface to extend.

## 1.45.1

Description-only patch bump over 1.45.0.
**`POST /operations/create-project`** and its `CreateProjectBody` now state
that a `git_remote` that is not a valid git remote name (`my remote`,
`my/remote`) is refused `422` under `create_project.git_remote_invalid`, as
well as one holding a newline or other control character.
**`POST /operations/add-project`** now states that "nothing to do" needs the
same priority and the same (or no) `color`, and that a new `priority` or
`color` updates a registered project in place. No route was added or removed,
no request or response field was added, removed, renamed or made required,
and no response schema changed. A client pinned on 1.45.0 has no new surface
to extend.

## 1.45.0

Minor bump over 1.44.0: one additive response field. No route was added or
removed, no response field was removed, and no request field was added or
made required.

### Existing routes extended (additive)

- **`GET /providers`** (`ProvidersResponse`, `ProviderEntry`) — each
  provider gains the response field `paused_until`: the `resumes_at` of its
  usage-limit pause while that pause is in force, else `null`. Census row:
  `provider-status`.

### Statuses and descriptions

- **`GET /providers`** — a provider whose usage-limit pause is in force is
  not `ready`, so the active provider's pause makes `ok` `false`.

## 1.44.0

Minor bump over 1.43.1: one additive response field. No route was added or
removed, no response field was removed, and no request field was added or
made required.

### Existing routes extended (additive)

- **`GET /providers`** (`ProvidersResponse`, new `ProvidersScheduler`) —
  gains the response field `scheduler`, the object behind the text report's
  `scheduler:` line: `kind` (`crontab`, `bundled scheduler` or `none`),
  `running` and `pid` (bundled scheduler only, else `null`),
  `last_fired_at` and `last_fired_age_seconds` (the last `fired` line of
  `logs/pseudocron.log`, `null` when there is none), `path_read` and
  `reason`. Census row: `provider-status`.

### Statuses and descriptions

- **`GET /providers`** — no scheduler set up, and a bundled scheduler set
  up and not running, are now stated in `scheduler` and no longer appear in
  `warnings`; a scheduler `PATH` that cannot be read because the root's
  `shell-env` fails to apply is still a warning. `scheduler_path.found` is
  `null` exactly as before when the `PATH` was not read.

## 1.43.1

Description-only patch bump over 1.43.0. **`POST /operations/deep-verify`**
and its `DeepVerifyBody` now state that an `args` entry holding a NUL
character, which no process argument can carry, is refused `422`
(`deep_verify.nul_in_args`) before anything is spawned, on a real call and a
`dry_run` alike. No route was added or removed, no request or response field
was added, removed, renamed or made required, and no response schema changed.
A client pinned on 1.43.0 has no new surface to extend.

## 1.43.0

Minor bump over 1.42.1: one additive request field, one request field no
longer declared, and descriptions. No route was added or removed, no response
field was removed, and no request field was made required.

### Existing routes extended (additive)

- **`POST /operations/deep-verify`** (`DeepVerifyBody`,
  `DualChannelShellEnvelope`) — gains the optional request field `args`, a
  list of strings: the hook arguments, placed after a bare `--` on
  `deep-verify.sh`'s argv unchanged and in order, which `deep-verify.sh`
  hands to the project's deep-verify hook. The kanban's own hook reads
  `--image NAME` and `--image all` there, so `{"args": ["--image", "all"]}`
  is the REST form of `deep-verify.sh --project <name> -- --image all`. An
  `args` entry `--operator-approved` is refused `422`
  (`deep_verify.operator_approved_in_args`) before anything is spawned. A
  `dry_run` describes the call shell-quoted.

### Existing routes changed

- **`POST /operations/deep-verify`** — the optional request field `image` is
  no longer declared. `deep-verify.sh` runs the project's hook and takes no
  container option of its own; a body that still carries `image` is
  accepted, a warning names the unknown field, and no `--image` argument is
  produced. Move the selection into `args` (`["--image", "all"]`). The
  compatibility gate passes against every supported baseline.

### Statuses and descriptions

- **`POST /operations/cold-build-now`** — keeps `image`; each entry now
  reaches `cold-build-now.sh` as `--image <entry>` after a bare `--`, and
  `cold-build-now.sh` passes it on to `deep-verify.sh` after its own `--`.
- **`GET /deep-verify-status`** — the description lists every record key:
  `hook`, `hook_source`, `hook_args`, `failed_checks`, `partial_reasons` and
  `notes` beside `timestamp`, `project`, `version`, `commit`, `verdict`,
  `detail` and `images`, and a hook run's verdicts `passed`, `failed`,
  `partial` and `timed-out` beside an older record's verdict as written.

## 1.42.1

Description-only patch bump over 1.42.0. **`POST /operations/reset`** now
states that `reset_item` refuses (or, with `force`, removes) any worktree for
the task before it resets anything, for every role, and that neither
`reset.sh` nor the route runs any further teardown after the reset. No route
was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.42.0 has no new surface to extend.

## 1.42.0

Minor bump over 1.41.0: one documented response status. No route was added
or removed, and no request or response field was added, removed, renamed or
made required.

### Existing routes extended (additive)

- **`POST /operations/ship-rc`** (`ShipRcBody`, `DualChannelShellEnvelope`)
  — its documented responses now list `409`: a refusal by design whose body
  carries `exit_code` 1 and `error`, `message` and `remedy`. An RC whose
  `HUMAN-APPROVE` gate is pending or `WONT-DO` answers `409` with
  `cm-release.approval-gate-not-done`, whatever produced the refusal; a
  `DONE` gate answers `200`, and a `dry_run` with a pending gate reports
  the gate and answers `200`.

## 1.41.0

Minor bump over 1.40.0: one additive response field. No route was added or
removed, and no request field was added, removed, renamed or made required.

### Existing routes extended (additive)

- **`GET /providers`** (`ProvidersResponse`) — each provider gains
  `scheduler_path`: `{found, source, remedy}`. `found` says whether the
  provider's CLI is on the `PATH` the scheduled wakes run with (the crontab
  job line's `PATH=` with the root's `shell-env` sourced over it, or the
  bundled scheduler's environment), `null` when that `PATH` cannot be read;
  `source` is `crontab` or `bundled scheduler`; `remedy` is the `shell-env`
  line `export PATH="<folder>:$PATH"` when the CLI is installed but not
  found there. Such a provider is no longer `ready`, so `ok` can now be
  `false` for an active provider that is installed and logged in.

## 1.40.0

Minor bump over 1.39.3: refusal statuses and one additive refusal body. No
route was added or removed, and no request field was added, removed,
renamed or made required.

### Existing routes extended (additive)

- **`GET /test-report`**, **`GET /costs`** (text form) and **`GET /rejected`**
  — a `project` naming no project directory now answers `404`, and the
  envelope gains `error` (`test_report.project_not_found`,
  `costs.project_not_found`, `rejected.project_not_found`), `message` and
  `remedy` beside its `exit_code`, `stdout`, `stderr` and `warnings`.
  `GET /test-report` with a `vX.Y.Z` key now matches the version exactly
  (`v0.93.1` no longer reads `v0.93.10`'s report).

### Statuses and descriptions

- Every action route: a refusal that carries its own key and is not an I/O
  failure answers `404`, `409` or `422`, never `500`
  (`docs/operator-api.md`, "The envelope"). `POST /operations/wontdo` for an
  intake item answers `422` `wontdo.not_a_task`; `POST /operations/intake` of
  a file name already filed, the `unwind-rc` and `cancel-rc` precondition
  refusals, the `archive` restore refusals and `archive.repo_lock_busy`, and
  the `ship-rc` approval-gate refusal and `wake-now`'s foreground
  `unknown_agent` and `agent_all_mutually_exclusive` answer `409`;
  `GET /verify-rc-state` answers `409` for an unset dev tree path. An I/O
  failure (`unwind_rc.state_unreadable`, `archive.run_failed`) stays `500`.
- **`POST /operations/ship-rc`** — a `key` that is not the project's Active
  RC while another version is open is refused `409`
  `ship_rc.active_rc_mismatch` before anything changes.
- **`POST /operations/close`** — `state` `wont-do` on an agent task writes
  `WONT-DO` (as `POST /operations/wontdo` does), the `note` is stored on a
  task too, the `stdout` line names the state written, and an intake file
  with no `## Status` section gets one. The descriptions of `close`,
  `remove-project`, `wake-now`, `test-report`, `costs`, `rejected` and
  `verify-rc-state` say so.

## 1.39.3

Description-only patch bump over 1.39.2. **`GET /agents`** now also names
`agents_install.path_unreadable` (any other path the listing reads, such as a
staged or installed agent file, cannot be read; the message names the path
the operating system reported) in both the route description and the 422
response description. **`GET /skills`** now also names
`skills_install.path_unreadable` (any other path the listing reads, such as
the staging directory, an installed skill or a provider skill home, cannot be
read; the message names that path) in the same two places. Both routes
answer that refusal through the 422 body they already had,
`{error, message, remedy, warnings}`. No route was added or removed, no
request or response field was added, removed, renamed or made required, and
no response schema changed. A client pinned on 1.39.2 has no new surface to
extend.

## 1.39.2

Description-only patch bump over 1.39.1. **`GET /agents`** now also names
`agents_install.home_unsearchable` (a staged agent's copy in a provider home
cannot be checked because a directory above it cannot be searched), and its
422 response description lists every key the route can return.
**`GET /skills`** now names every key its 422 refusal can carry:
`skills_install.flat_needs_one_provider` (skills sit directly under
`skills/`), `skills_install.source_missing` (`skills` is not a directory),
`skills_install.source_unsearchable` (the staging directory or an entry
beneath it cannot be checked because a directory above it cannot be
searched) and `skills_install.shipped_manifest_unreadable` (`.installed-skills`
cannot be read, or cannot be checked because a directory above it cannot be
searched), in both the route description and the 422 response description.
No route was added or removed, no request or response field was added,
removed, renamed or made required, and no response schema changed. A client
pinned on 1.39.1 has no new surface to extend.

## 1.39.1

Description-only patch bump over 1.39.0. **`GET /agents`** now names every
key its 422 refusal can carry: `agents_install.source_not_directory` (the
staging path is not a directory), `agents_install.source_beneath_file` (it
lies beneath a path that is not a directory),
`agents_install.source_unsearchable` (a directory above it cannot be
searched) and `agents_install.manifest_unreadable` (`MANIFEST.txt` cannot be
read), in both the route description and the 422 response description. No
route was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.39.0 has no new surface to extend.

## 1.39.0

The agent staging refusal. Additive minor bump over 1.38.0: one response was
declared on an existing route; no route was added or removed, no request or
response field was removed, renamed or made required, and no schema type
changed.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /agents`** (census verb `install-agents`; response
  `AgentsResponse`, refusal `AgentsRefusal`) — a staging path the agents
  module refuses answers 422 `{error, message, remedy, warnings}` with the
  module's own triple (`agents_install.source_not_directory` when
  `<kanban_root>/subagents` exists but is not a directory). No staging
  directory or manifest still answers 200 with every provider's `agents`
  empty.

## 1.38.0

The provider agent files. Additive minor bump over 1.37.0: one route was
added; no route was removed, no request or response field was removed,
renamed or made required, and no schema type changed.

### Routes added

- **`GET /agents`** (census verb `install-agents`; response
  `AgentsResponse`) — the installed version's provider agent files, staged
  in `<kanban_root>/subagents/`, per provider: `{source, providers,
  warnings}`, each provider `{provider, home, agents}` and each agent
  `{name, state}` with `state` one of `new`, `same` or `changed` against
  that provider's agent home. Listed through
  `pgai_agent_kanban.lib.agents_install.list_agents`, the function
  `install-agents.sh --list --json` prints; read-only. A root with no staged
  agent files lists every provider with `agents: []`.

### Existing routes extended (additive)

None.

## 1.37.0

The provider report. Additive minor bump over 1.36.0: one route was added;
no route was removed, no request or response field was removed, renamed or
made required, and no schema type changed.

### Routes added

- **`GET /providers`** (census verb `provider-status`; response
  `ProvidersResponse`) — each agent provider in `kanban.cfg [providers]
  available` as a wake on the server's root sees it, `{active, available,
  ok, providers, warnings}`, each provider `{name, active, installed, path,
  version, ready, login, model, effort, sessions}`: `login` is `{state,
  method}` with `state` one of `logged-in`, `logged-out`, `unknown` or
  `not-installed`; `model` and `effort` are `{value, source, roles}`;
  `sessions` is `{count, running}`, each running session `{role, task_id,
  pid}`. Reported through
  `pgai_agent_kanban.ops.provider_status.provider_status`, the function
  `provider-status.sh --json` prints; read-only, no model call, and no
  account or credential in any field. Answers 200 whether or not the active
  provider is ready (`ok`).

### Existing routes extended (additive)

None.

## 1.36.0

Container flavors named explicitly, and the images a deep-verify run
covered. Additive minor bump over 1.35.0: one response field was added to
an existing route and two existing request fields accept more values; no
route was added or removed, no request or response field was removed,
renamed or made required, and no schema type changed.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /deep-verify-status`** (census verb `deep-verify-status`; response
  `DeepVerifyStatusResponse`) — each `entries` item, and `latest`, gains
  `images`: the comma-separated list of image flavors the run covered, or
  `null` for a record that does not name them.
- **`POST /operations/deep-verify`** (census verb `deep-verify`; request
  body `DeepVerifyBody`, response `DualChannelShellEnvelope`) and
  **`POST /operations/cold-build-now`** (census verb `cold-build-now`;
  request body `ColdBuildNowBody`, response `DualChannelShellEnvelope`) —
  the `image` field also accepts a flavor
  `team/config/container-images.txt` does not declare when the tree has a
  `docker/<flavor>/Dockerfile` for it; `"all"` still selects the declared
  flavors only. A name of neither kind is refused 422
  (`container_tier.unknown_image`) as before, and the message now names the
  declared and the other buildable flavors. A body that worked under
  1.35.0 dispatches exactly what it did then.

## 1.35.0

The patch ceiling on the set-version-ceiling action. Additive minor bump over
1.34.1: two optional request fields were added to an existing route, no route
was added or removed, no request or response field was removed, renamed or
made required, and no response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/set-version-ceiling`** (census verb
  `set-version-ceiling`; request body `SetVersionCeilingBody`, response
  `DualChannelShellEnvelope`) — new optional body fields `patch` (a
  non-negative integer, the twin of `set-version-ceiling.sh --patch N`: sets
  `max_patch` in the project's `[versioning]` section) and `no_patch` (bool,
  the twin of `--no-patch`: writes `max_patch = none`). A `show` response's
  `stdout` now carries a `max_patch=...` line ahead of the `max_minor=...`
  and `max_major=...` lines. Omitting both fields changes nothing a
  `max_minor` or `max_major` call wrote under 1.34.1.

## 1.34.1

Description-only patch bump over 1.34.0. The API description
(`info.description`) now says the service binds a loopback address and
answers only a loopback `Host` header by default, that `[api] localhost_only
= false` in kanban.cfg binds it beyond loopback, and that it has no
authentication or TLS; it no longer calls the API localhost-only. No route
was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.34.0 has no new surface to extend.

## 1.34.0

A reason on the WONT-DO action. Additive minor bump over 1.33.1: one optional
request field was added to an existing route, no route was added or removed,
no request or response field was removed, renamed or made required, and no
response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/wontdo`** (census verb `wontdo`; request body
  `WontdoBody`, response `DualChannelShellEnvelope`) — new optional body
  field `note`, the twin of `wontdo.sh --note`: the reason the task is
  retired, written to the task's status.md under `## Close Note` (created
  directly after `## State` when absent) in the same write as the state.
  Omitted or empty, the call writes exactly what it wrote under 1.33.1.

## 1.33.1

Description-only patch bump over 1.33.0. The description of
**`GET /projects/{name}`** now says the card's `workflow_type` is the
workflow plugin name under `workflows/` read from `project.cfg` — one of
`release`, `document` or `testing-only`, the plugins that ship — and no
longer lists `feature`, which no project-level workflow provides. No route
was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned
on 1.33.0 has no new surface to extend.

## 1.33.0

Setting a project's integration test level over HTTP: one action route.
Additive minor bump over 1.32.1: one route and its request body model were
added, no route was removed, no request or response field was added to,
removed from or renamed on an existing route, and no response schema
changed.

### Routes added

- **`POST /operations/set-integration-tests`** (census verb
  `set-integration-tests`; request body `SetIntegrationTestsBody`, response
  `DualChannelShellEnvelope`) — reads or sets `[testing]
  integration_tests` in a project's project.cfg through
  `pgai_agent_kanban.ops.write.set_integration_tests`, the function
  `set-integration-tests.sh` reaches. Body fields `project` (required:
  name or unambiguous prefix), `show`, `level` (`off`, `standard` or
  `full`) and `dry_run`. `stdout` carries the lines the script prints:
  for `show`, `off`, `standard`, `full`, `standard (default)` or
  `standard (invalid value '<v>')`. Refusals carry the script's exit code:
  1 for an unknown or ambiguous project, no action or a level outside the
  three (422 `set_integration_tests.invalid_level`), 2 for a project with
  no project.cfg (404).

### Existing routes extended (additive)

None.

## 1.32.1

Description-only patch bump over 1.32.0. The description of
**`POST /operations/switch-provider`** and of its request body model
`SwitchProviderBody` now name `claude` and `codex` as the providers, the two
with a wake script, and no longer list `gemini`, which is refused
`switch_provider.unknown_provider`. The description of
**`POST /operations/wake-now`** now says the `bg`/`all` path refuses an
`agent` outside wake-now.sh's agent list at 422 `wake_now.unknown_agent`
before anything is spawned, and gives each foreground refusal's status by
its error key. The API description (`info.description`) now says which
routes start an operator script and that an in-process route can still run
git. No route was added or removed, no request
or response field was added, removed, renamed or made required, and no
response schema changed. A client pinned on 1.32.0 has no new surface to
extend.

## 1.32.0

Finding a definition by part of its name over HTTP: one read route.
Additive minor bump over 1.31.0: one route was added, no route was
removed, no request or response field was added to, removed from or
renamed on an existing route, and no response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/search`** (`code-graph`'s further
  route, an entry in the census exempt list) — the definitions whose name
  or qualified name contains every whitespace-separated word of a text,
  ASCII letter case ignored, best first, through
  `pgai_agent_kanban.codegraph.search.search`. Query parameters `q` (the
  text; required in practice, though optional in the schema so a missing
  one is refused with the route's own body), `kind` (repeatable: one of
  `function`, `method`, `class`, `test`, `module`, `script`; omitted, all
  of them), `limit` (a whole number from 1 to 200, default 20) and `root`.
  The body is the document `code-graph.sh --project NAME search TEXT
  --json` prints, plus `warnings`: the question fields' common part with
  `matches`, `hits` (each with `signature`), `complete`, `gap`,
  `suggestions`, `kinds`, `limit` and `not_shown`.

Every outcome answers 200, and the route builds, refreshes and rebuilds
nothing: a root with no graph answers `outcome: not_built`, and a text no
definition of the kinds asked matches answers `outcome: not_indexed` as
`GET /projects/{name}/codegraph/where` does for the same text. `root`
follows the other code-graph routes' rule (403
`codegraph_api.root_not_allowed`). A missing or blank `q`, a `kind` not
listed above and a `limit` that is not a whole number from 1 to 200 are
refused 422 `codegraph_api.argument_invalid`, as `{project, error,
message, remedy, warnings}`.

### Existing routes extended (additive)

None.

## 1.31.0

The doc figures and per-role query totals in each `/agent-metrics`
code-graph row, and the doc mentions in each context-pack entry, each now
named in its route's description. Additive minor bump over 1.30.0: two
existing routes' bodies gained fields, no route was added or removed, no
request or response field was removed or renamed, and no response schema
changed.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /agent-metrics`** (`agent-metrics`, read; response
  `AgentMetricsResponse`) — each `code_graph` row gains `docs`, the docs
  object `code-graph.sh --project NAME status --json` reports (`state`
  `indexed`, `off` or `not indexed`, with `reason`, `files`, `skipped`,
  `mentions` and `unresolved`), and `queries_by_role`, the span's
  code-graph query totals by role (`pm`, `coder`, `writer` and `tester`,
  each 0 when no rollup counts one). The route's description now names
  both; no parameter changed.
- **`GET /projects/{name}/codegraph/pack`** (`code-graph`'s further route,
  an entry in the census exempt list) — each `entries` item gains `docs`
  when the graph's docs are indexed and at least one doc mentions the
  definition: every mention, by doc path and line, as `doc`, `line` and
  `token`. An entry no doc mentions carries no `docs` key. The route's
  description now names it; no parameter changed.

## 1.30.0

Which docs mention a definition, a file or a change, over HTTP: one read
route, and the docs object in the code-graph status body, now named in that
route's description. Additive minor bump over 1.29.0: one route was added,
the status body gained `docs`, no route was removed, no request or response
field was removed or renamed, and no response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/docs-for`** (`code-graph`'s further
  route, an entry in the census exempt list) — the doc mentions the graph's
  doc pass recorded, in exactly one of four forms, through
  `pgai_agent_kanban.codegraph.docs_for.docs_for`: `symbol` (the docs that
  mention the definition), `file` (the docs that mention the file or any
  definition in it), `for_changes` (the docs that mention any changed
  symbol or file, with optional repeatable `changed` and `base` read as
  `GET /projects/{name}/codegraph/impact` reads them, plus every unresolved
  mention of a path the change deleted) or `unresolved` (every path a doc
  names that no file in the root has). `for_changes` and `unresolved` are
  flags: `true`, `1`, `yes`, `on` or a blank value ask the form; `false`,
  `0`, `no` or `off` do not. Optional query parameter `root`. The body is the
  document `code-graph.sh --project NAME docs-for ... --json` prints, plus
  `warnings`: the question fields' common part with `form`, `matches`,
  `mentions`, `unresolved`, `changed_files`, `base`, `suggestions` and
  `docs`.

Every outcome answers 200, and the route builds, refreshes and rebuilds
nothing: a root with no graph answers `outcome: not_built`, and docs that
are off or not indexed answer `outcome: unavailable`. `root` follows the
other code-graph routes' rule (403 `codegraph_api.root_not_allowed`). No
form, two forms, `changed` or `base` without `for_changes`, a blank name and
a flag value that is none of the words above are refused 422
`codegraph_api.argument_invalid`, and a change git cannot give 422 with the
`codegraph_changes.*` key, each as `{project, error, message, remedy,
warnings}`.

### Existing routes extended (additive)

- **`GET /projects/{name}/codegraph/status`** (`code-graph`, read; response
  `CodeGraphResponse`) — the body gains `docs`, what the graph's last doc
  pass recorded: `state` (`indexed`, `off` or `not indexed`), `reason`,
  `files`, `skipped`, `mentions` and `unresolved`. The route's description
  now names it; no parameter changed.

## 1.29.0

A project's code-graph health over HTTP: one read route, the same health
object in the code-graph status body, and the health field in each
`/agent-metrics` code-graph row. Additive minor bump over 1.28.0: one route
was added, two existing routes' bodies gained a field each, no route was
removed, no request or response field was removed or renamed, and no
response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/health`** (`code-graph`'s further
  route, an entry in the census exempt list) — the project's last health
  record, `projects/<name>/codegraph/health.json` as stored, read through
  `pgai_agent_kanban.codegraph.health.recorded_health`. No query
  parameters. The body is the object `code-graph.sh --project NAME health
  --json` printed when it wrote the record, plus `warnings`: `project`,
  `root`, `verdict`, `failing_probe`, `reason`, `probes`, `repairs`,
  `repair_allowed`, `cold_build_seconds`, `box_seconds`, `orphans_swept`
  and `checked_at`. A registered project with no record answers
  `{"verdict": "not checked", "warnings": []}`.

The route runs no probe and no repair and builds nothing. A malformed name
(422) and a project with no directory (404) are refused as
`GET /projects/{name}/codegraph/status` refuses them, as `{project, error,
message, remedy, warnings}` with the builder's `codegraph_build.*` key.

### Existing routes extended (additive)

- **`GET /projects/{name}/codegraph/status`** (`code-graph`, read; response
  `CodeGraphResponse`) — the body gains `health`, the same object
  `GET /projects/{name}/codegraph/health` returns (the check of the
  project's dev-tree root, whatever `root` asks about), and
  `cold_build_seconds`, the seconds the graph's last cold build took
  (absent when the graph records none). The route's description now names
  both; no parameter changed.
- **`GET /agent-metrics`** (`agent-metrics`, read; response
  `AgentMetricsResponse`) — each `code_graph` row gains `health`, the
  project's last code-graph health check as the panes print it: `healthy
  <age> ago`, `repaired <age> ago`, `degraded (<reason>)`, `n/a` or `not
  checked`. The route's description now names it; no parameter changed.

## 1.28.0

The code graph's two prepared answers over HTTP: the repo map and the
context pack, two read routes. Additive minor bump over 1.27.0: two routes
were added, no route was removed, no request or response field was added
to, removed from or renamed on an existing route, and no response schema
changed.

### Routes added

- **`GET /projects/{name}/codegraph/map`** (`code-graph`'s further route,
  an entry in the census exempt list) — the repo map: the root's
  most-referenced definitions by the rank stored at build time, grouped by
  file, cut at a line budget, through
  `pgai_agent_kanban.codegraph.repomap.repo_map`. Optional query parameters
  `budget_lines` (a whole number of at least 1; omitted, the project's
  `[codegraph] map_budget_lines` when positive, else 200) and `root`. The
  body is the document `code-graph.sh --project NAME map --json` prints,
  plus `warnings`: the question fields' common part with `budget`,
  `entries`, `definitions`, `truncated`, `complete` and `gap`.
- **`GET /projects/{name}/codegraph/pack`** (`code-graph`'s further route,
  an entry in the census exempt list) — the context pack: for each named
  symbol and each definition in each named file, its signature, doc line,
  direct callers, callees and tests, cut at a line budget, through
  `pgai_agent_kanban.codegraph.pack.pack`. Query parameters `symbol` and
  `file` (each repeatable; at least one of them is required), optional
  `budget_lines` (omitted, the project's `[codegraph] pack_budget_lines`
  when positive, else 150) and `root`. The body is the document
  `code-graph.sh --project NAME pack ... --json` prints, plus `warnings`:
  the question fields' common part with `budget`, `names`, `entries`,
  `not_indexed`, `symbols`, `truncated`, `complete` and `gap`.

Every outcome answers 200, and neither route builds, refreshes or rebuilds:
a root with no graph answers `outcome: not_built`. `root` follows the other
code-graph routes' rule (403 `codegraph_api.root_not_allowed`). A
`budget_lines` that is not a whole number of at least 1, a blank pack name,
and a pack with no `symbol` and no `file` are refused 422
`codegraph_api.argument_invalid`, each as `{project, error, message,
remedy, warnings}`.

### Existing routes extended (additive)

None.

## 1.27.0

Which extractors read a project's checkout, over HTTP: one read route, and
two fields in the code-graph status body, now named in that route's
description. Additive minor bump over 1.26.0: one route was added, the
status body gained a per-language `reason` and `plugin_failures`, no route
was removed, no request or response field was removed or renamed, and no
response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/extractors`** (`code-graph`'s further
  route, an entry in the census exempt list) — the extractors registered for
  the root (shipped or the project's own plugins, with the extensions and
  interpreters each holds), the root's languages no extractor reads with the
  reason, and the plugin modules that failed to load or register, through
  `pgai_agent_kanban.codegraph.extractor_listing.list_extractors`. Optional
  query parameter `root`. The body is the document `code-graph.sh --project
  NAME extractors --json` prints, plus `warnings`: `project`, `root`,
  `extractors`, `uncovered` and `plugin_failures`.

The route answers 200 whatever the graph's state, a root with no graph
included, and builds, refreshes and rebuilds nothing; a project's plugins are
loaded for that request alone. `root` follows the other code-graph routes'
rule (403 `codegraph_api.root_not_allowed`); other refusals are `{project,
error, message, remedy, warnings}` with the builder's `codegraph_build.*` key.

### Existing routes extended (additive)

- **`GET /projects/{name}/codegraph/status`** (`code-graph`, read; response
  `CodeGraphResponse`) — the body gains each `coverage.languages` entry's
  `reason` (why that language's files that are not indexed have no
  extractor, such as `language pack not installed`, else empty) and
  `plugin_failures` (one `{plugin, path, stage, error}` entry per project
  extractor plugin module that failed in the last build, or for a root with
  no graph that fails to load now; empty when none did). The route's
  description now names both; no parameter changed.

## 1.26.0

A change's blast radius from a project's code graph over HTTP: one read
route. Additive minor bump over 1.25.0: one route was added, no route was
removed, no request or response field was added to, removed from or renamed
on an existing route, and no response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/impact`** (`code-graph`'s further route,
  an entry in the census exempt list) — what a change touches: the changed
  symbols, their callers to `depth` and the tests that cover them, through
  `pgai_agent_kanban.codegraph.impact.impact`. Optional query parameters
  `changed` (repeatable, one changed file each), `base`, `depth` (default 2,
  at least 0) and `root`; with no `changed` the changed files are read from
  git in the root against `base` or the default base. The body is the
  document `code-graph.sh --project NAME impact ... --json` prints, plus
  `warnings`: the question fields' common part with `changed`, `callers`,
  `tests`, `changed_files`, `base`, `complete` and `gap`.

Every outcome answers 200, and the route builds, refreshes and rebuilds
nothing. `root` follows the other code-graph routes' rule (403
`codegraph_api.root_not_allowed`). A negative or non-integer `depth` is
refused 422 `codegraph_api.argument_invalid`, and a changed-file list git
cannot give (not a checkout, a base that names no commit) 422 with the
`codegraph_changes.*` key, each as `{project, error, message, remedy,
warnings}`.

### Existing routes extended (additive)

None.

## 1.25.0

`GET /costs?format=json` rows gain the code-graph query count, and
`GET /agent-metrics` gains per-project code-graph rows. Additive minor bump
over 1.24.0: no route was added or removed, a response field was added to each
of two existing routes, no field was removed, renamed or made required, and no
response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /costs`** (an entry in the census exempt list) — with
  `?format=json`, a row gains the optional integer `codegraph_queries`: the
  code-graph verb runs the RC's tasks counted, the `codegraph_queries.total`
  of its `usage/rc/<version>-tokens.json`. It is present only for an RC whose
  roll-up carries that block; a row for any other RC is unchanged. The text
  envelope's `stdout` shows the same total on a `codegraph_queries:` line
  under `Total invocations:` for such a scope, and is byte-identical for any
  other.
- **`GET /agent-metrics`** (`agent-metrics`, read; response
  `AgentMetricsResponse`) — the body gains `code_graph`, one row per project
  `projects.cfg` registers: `{project, root, state, reason, rule,
  files:{indexed,seen}, nodes, edges, coverage, sizes, updated_at, commit,
  census_source, codegraph_queries}` for the project's dev-tree root, read
  from its code-graph cache. `state` is `available`, `partial`, `unavailable`
  or `not built`; `coverage` and `sizes` are `null` when no census is known;
  `codegraph_queries` sums that project's shipped rollups in the requested
  span. Every other key is unchanged.

## 1.24.0

A project's code graph over HTTP: six read routes. Additive minor bump over
1.23.1: six routes were added, no route was removed, no request or response
field was added to, removed from or renamed on an existing route, and no
response schema changed.

### Routes added

- **`GET /projects/{name}/codegraph/status`** (`code-graph`, read; response
  `CodeGraphResponse`) — the graph's state (`available`, `partial` or
  `unavailable`) and reason, root, commit, files indexed and seen, node and
  edge counts, the per-language coverage census, the size census and the
  last build and refresh times; the document `code-graph.sh --project NAME
  status --json` prints, read through
  `pgai_agent_kanban.codegraph.query.status`, plus `warnings`. Optional
  query parameter `root`.
- **`GET /projects/{name}/codegraph/where`**, **`/callers`**, **`/callees`**,
  **`/file`** and **`/tests-for`** (`code-graph`'s further routes, entries in
  the census exempt list) — the answer to the verb's question of the same
  name, through the query function of that name: `symbol` (or `path` for
  `/file`) required, `root` optional, `depth` optional on `/callers`,
  `/callees` and `/tests-for`. The body is the document the verb's `--json`
  prints, plus `warnings`.

Every outcome (`answered`, `not_indexed`, `unavailable`, `not_built`) answers
200; a root with no graph answers `not_built` with the command that builds
it, and no route builds, refreshes or rebuilds. `root` is accepted only for
the project's `dev_tree_path` or a root in its `codegraph/roots/index.tsv`;
any other answers 403 `codegraph_api.root_not_allowed`. Other refusals are
`{project, error, message, remedy, warnings}` with the builder's
`codegraph_build.*` key (422, 404 or 409), `codegraph_api.argument_invalid`
(422) or `codegraph_api.read_failed` (500).

### Existing routes extended (additive)

None.

## 1.23.1

Description-only patch bump over 1.23.0. The description of
**`GET /status`** now says the `ship_posture` field comes from the one
`[release] ship_posture` key (`project.cfg` over `kanban.cfg`) and takes
effect as set whether or not the project pushes to origin; that an absent or
unrecognized value reads `"matrix"`, with the resolver's warning line in
`stderr` and one operator inbox entry for the project; and that a cfg file
still carrying the retired confirmation key draws one `NOTE` line in
`stderr`. It no longer describes a remote-pushing project with `always` set
reading `"matrix"` until a second key confirms it. No route was added or
removed, no request or response field was added, removed, renamed or made
required, and no response schema changed. A client pinned on 1.23.0 has no
new surface to extend.

## 1.23.0

`POST /operations/reset` gains an optional request field that deletes an
agent task's feature branch even when it holds unmerged commits. Additive
minor bump over 1.22.0: no route was added or removed, one optional request
field was added to an existing route, no field was removed, renamed or made
required, and no response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/reset`** (`reset`, action; body `ResetBody`, response
  `DualChannelShellEnvelope`) — new optional body field `discard_branch`
  (boolean, default `false`), the REST twin of `reset.sh --discard-branch`.
  Without it, an agent-task reset whose feature branch holds commits no other
  branch has keeps the branch, names its tip and commit count in `stderr`,
  keeps the task's `logs/progress.log`, and leaves the task to resume from
  the branch on its next dispatch; with it the branch is deleted and
  `stderr` reads `discarding N commits at <hash>`. A fully merged branch is
  deleted either way. Ignored for intake resets.

## 1.22.0

The skill staging directory over HTTP: one read route. Additive minor bump
over 1.21.3: one route was added, no route was removed, no request or
response field was added to, removed from or renamed on an existing route,
and no response schema changed.

### Routes added

- **`GET /skills`** (`install-skills`; response `SkillsResponse`, refusal
  `SkillsRefusal`) — the skills in `<kanban_root>/skills/<provider>/`,
  `{source, providers, warnings}`, each provider `{provider, home, skills}`
  and each skill `{name, state, origin}` with `state` one of `new`, `same`,
  `changed` or `invalid` against that provider's skill home and `origin`
  `shipped` or `operator-added`; an `invalid` skill also carries `error`
  and `message`. Read through
  `pgai_agent_kanban.lib.skills_install.list_skills`, the module
  `install-skills.sh --list --json` prints. No staging directory answers
  200 with every provider's `skills` empty. A staging layout the module
  refuses answers 422 `{error, message, remedy, warnings}`
  (`skills_install.flat_needs_one_provider`,
  `skills_install.source_missing`,
  `skills_install.shipped_manifest_unreadable`). The route takes no query
  parameters.

### Existing routes extended (additive)

None.

## 1.21.3

Description-only patch bump over 1.21.2. The description of
**`POST /operations/add-project`** now says `add_project.project_invalid` is
returned for a `project` that does not satisfy the project-name rule
(lowercase letters, digits and `-`, starting with a lowercase letter or
digit), and no longer describes `_` or capital letters as accepted. No route
was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.21.2 has no new surface to extend.

## 1.21.2

Description-only patch bump over 1.21.1. The description of
**`POST /operations/close`** and of its request body model `CloseBody` now
list `duplicate` beside `done` and `wont-do` as an accepted `state`, and say
that `duplicate` needs a `note` naming the surviving item, without which the
call is refused `close.duplicate_pointer_missing` and nothing is written. No
route was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.21.1 has no new surface to extend.

## 1.21.1

Description-only patch bump over 1.21.0. The description of
**`GET /board`** now lists three more item statuses: `carried` (a running
bug or priority whose every listing bundle is closed), `needs-operator` (a
bug or priority waiting on an operator-inbox answer) and `duplicate` (a bug
or priority closed as a duplicate of another item), and says `working` also
covers a running bug or priority a live bundle still lists. No route was
added or removed, no request or response field was added, removed, renamed
or made required, and no response schema changed. A client pinned on 1.21.0
has no new surface to extend; one that matches on an item's `status` string
should expect the three new values.

## 1.21.0

The operator inbox over HTTP: one read and one write route for the inbox
verb. Additive minor bump over 1.20.1: two routes were added, no route was
removed, no request or response field was added to, removed from or renamed
on an existing route, and no response schema changed.

### Routes added

- **`GET /projects/{name}/inbox`** (`inbox`'s second route, its read; an
  exempt-list route entry, response undeclared) — the project's operator
  inbox, `{project, open, done, warnings}`, each entry `{entry_id, status,
  date, source, question, meanwhile, how_to_answer, answer, answered_at,
  closed_at, extra}`. Read through
  `pgai_agent_kanban.overwatch.inbox.read_inbox`, the function
  `inbox.sh list` reaches; `name` resolves as the CLI's `--project` does. A
  refusal answers `{project, error, message, remedy, warnings}` with the
  triple the CLI prints (`project_resolve.not_found`,
  `project_resolve.ambiguous`, `inbox.unknown_project`,
  `inbox.name_invalid`).
- **`POST /operations/inbox-answer`** (`inbox`; request `InboxAnswerBody`,
  response `DualChannelShellEnvelope`) — records an answer on an open
  entry through `pgai_agent_kanban.overwatch.inbox.answer_entry`, the
  function `inbox.sh answer` reaches. Body: `project` (required), `id`,
  `answer`, `dry_run`. `stdout` is the answered entry; a refusal carries the
  module's own key (`inbox.unknown_entry`, `inbox.entry_closed`,
  `inbox.empty_answer`, `inbox.bad_entry_id`, `inbox.lock_busy`) or
  `inbox.project_required` / `inbox.project_invalid` at `422`.

### Existing routes extended (additive)

None.

## 1.20.1

Description-only patch bump over 1.20.0. The descriptions of
**`POST /operations/halt-after`** (`halt-after`) and
**`POST /operations/defer`** (`defer`), and of their `HaltAfterBody` and
`DeferBody` request schemas, now give the neutral value `v1.2.3` as the
example release boundary for `until` instead of a past kanban release. The
descriptions of **`POST /operations/reset`** (`reset`) and its `ResetBody`
schema now give `v1.2.3` as the example requirement intake version, and
those of **`POST /operations/unwind-rc`** (`unwind-rc`) and its
`UnwindRcBody` schema now give `v1.2.3` as the example RC version for
`key`. No route was added or removed, no request or response field was
added, removed, renamed or made required, no response schema changed, and
no status a route returns changed. A client pinned on 1.20.0 has no new
surface to extend.

## 1.20.0

`GET /projects/{name}/reliability` returns a project's Hands-off and Clean
reliability streaks. Additive minor bump over 1.19.1: one route was added,
no route was removed, no request or response field was added to, removed
from or renamed on an existing route, and no response schema changed.

### Routes added

- **`GET /projects/{name}/reliability`** (project reliability read, an
  in-process read with no verb row; response undeclared) — the project's
  `metrics/reliability.json` as stored, with `warnings` added:
  `schema_version`, `project`, `computed_at`, `first_record_at`,
  `hands_off` and `clean`, each streak `{class, status, rcs, hours, since,
  last_block}`. Read through
  `pgai_agent_kanban.metrics.reliability_view.load_reliability`, the reader
  `metrics-report.sh --reliability --format json` uses; the route never
  computes or writes the file. An unregistered name answers `404`
  `{"error": "project not found", "name", "warnings"}`; a registered project
  with no file yet answers `404` with `error` `"reliability not computed"`,
  `name`, `message`, `remedy` (the refresh command that writes the file)
  and `warnings`; a file that does not parse or lacks a streak field
  answers `422` with the same keys and `error` `"reliability unreadable"`.

### Existing routes extended (additive)

None.

## 1.19.1

Description-only patch bump over 1.19.0. The description of
**`GET /dashboard/{pane}`** and its 200 response description no longer say
the `input` and `queue` panes start no process: they now say those panes
run no script, that the `input` pane's `requirements` column runs `git`
against each project's dev tree (`dev_tree_path`) to read its last release,
that every other column starts no process, and that only the `metrics`,
`attention`, `header` and `status-window` panes run a dashboard script. No
route was added or removed, no request or response field was added,
removed, renamed or made required, no response schema changed, and no
status a route returns changed. A client pinned on 1.19.0 has no new
surface to extend.

## 1.19.0

`GET /board` and `GET /projects/{name}` return each project's dashboard HALT
text as a new `halt_text` response field, and their `halt` flag now matches
the dashboard's, so it is also true under a kanban-wide HALT.
`GET /dashboard/{pane}` renders the `input` and `queue` panes in process.
Additive minor bump over 1.18.5: no route was added or removed, one response
field was added to two existing routes, no response field was removed or
renamed, no request field became required, and no response schema changed
(neither route declares a response model; the field is documented in its
description).

### Routes added

None.

### Existing routes extended (additive)

- **`GET /board`** (board aggregation read, an in-process dashboard read
  with no verb row; response undeclared) — each `projects[]` entry gains
  `halt_text` (string), after `halt`: the dashboard's HALT text, `""`,
  `"HALT"` or `"HALT-AFTER <event>"`. `halt` is now the dashboard's HALT
  flag: true for a project HALT, and also true under the kanban-wide HALT
  when the project has no HALT or HALT-AFTER of its own. Under 1.18.5 it
  read the project's own HALT file only, so a kanban-wide HALT left it
  `false`. A draining project reads `halt` `false` with `halt_text`
  `"HALT-AFTER <event>"`.
- **`GET /projects/{name}`** (project metadata card, an in-process read with
  no verb row; response undeclared) — new response field `halt_text`
  (string), after `halt`, with the same values and the same `halt`
  correction as `GET /board`. The description of `color` now states the
  fallback: `dashboard_color` from projects.cfg, else the default-palette
  entry at the project's ordinal in priority order, the colour `GET /board`
  and the dashboard show.

### Existing routes changed (provenance of response text)

- **`GET /dashboard/{pane}`** (dashboard pane read, a view of the tmux
  dashboard with no verb row; response the shell envelope) — the `input` and
  `queue` panes render in process through
  `pgai_agent_kanban.dashboard.column_render.board_pane` and start no
  `column-render.sh` process; the `project` parameter is not read by them.
  Only `metrics`, `attention`, `header` and `status-window` run their
  dashboard script. When a column pane cannot gather the tree (projects.cfg
  absent, in colon format or registering no project, or the board read
  raising) the route answers `500` with a non-zero `exit_code`, an empty
  `stdout` and the dual-channel `dashboard_pane.gather_unavailable` block on
  `stderr`; nothing falls back to a script. The 200 response description now
  says the same. `info.description` likewise now lists `GET /dashboard/{pane}`
  among the routes that start a process for the four script-backed panes
  only.

## 1.18.5

Description-only patch bump over 1.18.4. The description of
**`GET /verify-rc-state`** (`verify-rc-state`) no longer says the route runs
`verify-rc-state.sh` with a positional argument list: it now documents that
the handler calls `pgai_agent_kanban.ops.rc_state.verify_rc_state` in
process, the same function the script reaches through `pp_run_ops`, so the
envelope matches the CLI's output, and its 200 response description names
that function as the source of `stdout`. The description of
**`GET /board`** now says quarantined items are read from the
project's `rejected/` directory as well as the legacy `bugs/.rejected/`,
`priority/.rejected/` and `requirements/.rejected/` directories, and sit in
the column of the intake directory they came from. No route was added or
removed, no request or response field was added, removed, renamed or made
required, no response schema changed, and no status a route returns
changed. A client pinned on 1.18.4 has no new surface to extend.

## 1.18.4

Description-only patch bump over 1.18.3. The description of
**`POST /operations/delete`** (`delete`) no longer says every refusal
answers 500: it now documents 409 for a non-terminal item without `force`
or a key matching more than one item, 404 for a key matching nothing, the
resolver's 404 / 409 for an unknown or ambiguous `project`, 422 for a
missing or malformed field, and 500 for anything else. The description of
**`GET /verify-rc-state`** (`verify-rc-state`) no longer says every
non-zero exit answers 500: it now documents 500 for the ERROR-findings
outcome and, for a pre-flight refusal, the status the refusal's key names —
404 for an unknown project or a missing project directory, 409 for an
ambiguous prefix, 500 for an unloadable project config or an unset dev tree
path. The description of **`GET /show-queues`** (`show-queues`) no longer
says a compact-mode refusal answers 500: it now documents 404 for an
unknown project or a missing project directory and 409 for an ambiguous
prefix or no project at all. No route was added or removed, no request or
response field was added, removed, renamed or made required, no response
schema changed, and no status a route returns changed. A client pinned on
1.18.3 has no new surface to extend.

This version also publishes, under a new number, two description strings
that release v2.37.13 rewrote in place in the already-published 1.18.3
baseline (`docs/api/baselines/icd-v1.18.3.json`) without a version bump:
`info.description` now says a route calls the shared `pgai_agent_kanban.ops`
function in process and names the four routes that start a process, where
it had said every endpoint shells out to its operator script; and the
description of **`GET /deep-verify-status`** now says the cadence resolves
from project.cfg, then kanban.cfg, then the default `weekly`, where it had
named project.cfg alone. The 1.18.3 baseline is left as v2.37.13 shipped it,
so a client that vendored 1.18.3 before that release holds those two older
strings; no route, field or schema differs between the two copies.

## 1.18.3

Description-only patch bump over 1.18.2. The description of
**`GET /projects/{name}`** now documents what `ceilings.max_major`,
`ceilings.max_minor` and `ceilings.max_patch` carry: the ceiling in effect,
where an absent key (or an absent project.cfg) reads as its documented
default (0, 13 and 21), `null` means no ceiling (`none` in project.cfg), and
a malformed value is also `null` with one `warnings` entry naming the file,
key and value. The descriptions of **`POST /operations/set-version-ceiling`**
(`set-version-ceiling`) and its body model `SetVersionCeilingBody` now say
that `no_minor` / `no_major` write `max_minor = none` / `max_major = none`
instead of removing the line, and that `show` reports the value in effect.
No route was added or removed, no request or response field was added,
removed, renamed or made required, and no response schema changed. A client
pinned on 1.18.2 has no new surface to extend; one that read a `null`
ceiling as "no key in project.cfg" should now read it as "no ceiling".

## 1.18.2

Description-only patch bump over 1.18.1. The description of
**`POST /operations/create-project`** (`create-project`) and its body model
`CreateProjectBody` no longer say that `dev_tree` and `git_repo` get only a
non-empty check: they now document that `workflow_type` must be one plain
name, matched by name against the ready workflow plugins; that `git_remote`,
`dev_tree` and `git_repo` may hold no newline or other control character;
that `dev_tree` must be an absolute path with no `..` segment; and that a
refused value returns 422 with `create_project.<field>_invalid` naming the
field. The description of **`POST /operations/add-project`** (`add-project`)
now documents the 422 `add_project.project_invalid` refusal of a project
name a projects.cfg section cannot hold. No route was added or removed, no
request or response field was added, removed, renamed or made required, and
no response schema changed. A client pinned on 1.18.1 has no new surface to
extend.

## 1.18.1

Description-only patch bump over 1.18.0. The description of
**`POST /operations/add-project`** (`add-project`) no longer says nothing is
created on disk except the registry entry: it now documents that a project
directory with no `README.md` gets one seeded from the project README
template, whether or not the project is already registered, that an existing
`README.md` is never overwritten and nothing else under the project directory
is touched, that `dry_run` only reports the seeding, and that a registered
project at the same priority is "nothing to do" only when its `README.md` is
present. No route was added or removed, no request or response field was
added, removed, renamed or made required, and no response schema changed. A
client pinned on 1.18.0 has no new surface to extend.

## 1.18.0

`POST /operations/archive` gains an optional request field that moves live
queue lines naming items no longer in the live project into the archive's
queue files. Additive minor bump over 1.17.1: no route was added or removed,
one optional request field was added to an existing route, no field was
removed, renamed or made required, and no response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/archive`** (`archive`, action; body `ArchiveBody`,
  response `DualChannelShellEnvelope`) — new optional body field
  `reconcile_queues` (boolean, default `false`), the REST twin of
  `archive.sh --reconcile-queues`. Instead of an archive run, every live
  `tasks/queues/*_backlog.md` line naming a task, bug or priority that is
  archived and not live, or an `[x]` line naming a task whose folder is in
  neither the live project nor the archive, moves to
  `archive/<project>/tasks/queues/<same file>` with its marker and text
  unchanged; a line naming a live item is never touched, and a second call
  moves nothing. With `dry_run` it lists in `stdout` the lines that would
  move and the lines it would leave, with the reason, and moves nothing.
  Combined with `count` or `restore` it is refused `500` with
  `archive.conflicting_options`; a held repo lock returns
  `archive.repo_lock_busy` (exit 3) exactly as an archive run does.

## 1.17.1

Description-only patch bump over 1.17.0. The description of
**`GET /show`** (`show`) now documents the archive fallback: a key matching
nothing live is read from the project's archive
(`<kanban_root>/archive/<project>/`), `stdout` is the archived document
unchanged, `stderr` carries the `archived: <key> ...` line naming the
archive path, the exit code is 0, and a live item always wins over an
archived one. No route was added or removed, no request or response field
was added, removed, renamed or made required, and no response schema
changed. A client pinned on 1.17.0 has no new surface to extend.

## 1.17.0

`POST /operations/archive` moves a project's finished items beyond
`[archive] archive_count` into the kanban root's `archive/<project>/`,
previews that run, or restores one archived item. Additive minor bump over
1.16.1: one route was added, no route was removed, no request or response
field was added to, removed from or renamed on an existing route, and no
response schema changed.

### Routes added

- **`POST /operations/archive`** (`archive`, action; body `ArchiveBody`,
  response `DualChannelShellEnvelope`) — the REST twin of
  `scripts/archive.sh`; both call `pgai_agent_kanban.archive.run.run_archive`.
  Body fields: `project` (string, required by the route: a body without it
  is refused `422` with `archive.project_required`), `dry_run` (boolean,
  default `false`), `count` (integer or digit string, or `null`; items kept
  live per category, overriding `archive_count`) and `restore` (string or
  `null`; an archived ID to move back live). With neither `dry_run` nor
  `restore` the route plans, then moves the selected items and records one
  ledger row per item. `dry_run` returns the planned moves per category in
  `stdout` — the same text `archive.sh --dry-run` prints — and moves
  nothing; unlike the other action routes it does not describe a CLI call.
  Refusals (`project_resolve.not_found`, `archive.invalid_count`,
  `archive.conflicting_options`, `archive.project_missing`,
  `archive.restore_not_archived`, `archive.restore_live_exists`), a run
  stopped at a failing item (`archive.run_failed`) and a run skipped on a
  held repo lock (`archive.repo_lock_busy`) return `500` with `error`,
  `message` and `remedy` lifted to top-level keys, and the CLI's exit code
  (1, 2 or 3) as `exit_code`.

### Existing routes extended (additive)

None.

## 1.16.1

Description-only patch bump over 1.16.0. The description of
**`POST /operations/close`** (`close`) and of its request body `CloseBody`
now name `done` and `wont-do` as the only close states for the `state`
field, and the route description adds that any other value, the retired
`superseded` included, is refused with `close.invalid_state`. The 1.16.0
descriptions still listed `superseded` as a close state. No route was added
or removed, no request or response field was added, removed, renamed or made
required, and no response schema changed. A client pinned on 1.16.0 has no
new surface to extend; one that sends `state: "superseded"` should expect the
refusal.

## 1.16.0

`GET /status` returns the project's resolved ship posture as a
`ship_posture` field beside the shell envelope. Additive minor bump over
1.15.0: no route was added or removed, one response field was added to an
existing route, no response field was removed or renamed, no request field
became required, and no response schema changed (the route declares no
response model; the field is documented in its description).

### Routes added

None.

### Existing routes extended (additive)

- **`GET /status`** (status summary read; response the shell envelope) —
  new response field `ship_posture` (string or `null`), after `warnings`:
  `"matrix"` or `"always"`, what `[release] ship_posture` resolves to for
  the project once the remote-lane guard is applied. A project that pushes
  to origin with `always` set but not confirmed by
  `ship_posture_confirm_remote = true` reads `"matrix"`, and the resolver's
  warning line is in `stderr`. `null` when the read is refused (non-zero
  `exit_code`). The same value is the summary's new last line,
  `Ship posture: <value>`, in `stdout`; every earlier line is unchanged.

## 1.15.0

`GET /dashboard/{pane}` takes a `column_type` query parameter, so the `input`
and `queue` panes render a named board column; `POST /operations/cancel-rc`
takes `force`; and `POST /operations/unwind-rc` accepts `true` as its
confirmation. Nineteen existing routes now call, in process, the function
their CLI script reaches through `pp_run_ops` instead of running the script,
and their descriptions say so. Additive minor bump over 1.14.0: no route was
added or removed, no response field was added, removed or renamed, no request
field became required in the schema, and no response schema changed.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /dashboard/{pane}`** (dashboard pane read; response the shell
  envelope) — new optional query parameter `column_type` (string or
  `null`): the board column the `input` pane (`bugs`, `priorities`,
  `requirements`) or the `queue` pane (`pm`, `coder`, `writer`, `tester`,
  `cm`) renders, matched case-insensitively so a `GET /board` column name
  is accepted. The pane returns one row per item across every registered
  project, coloured by the status `GET /board` reports. An `input` or
  `queue` call with no `column_type`, or one the pane does not render, is
  refused `422` with error `dashboard_pane.column_required` before any
  script runs; under 1.14.0 such a call rendered no board content. The
  other panes ignore the parameter with a warning.
- **`POST /operations/cancel-rc`** (`cancel-rc`, action; body
  `CancelRcBody`, response `DualChannelShellEnvelope`) — new optional
  request field `force` (boolean, default `false`), the CLI's `--force`:
  bypasses only the Active-RC mismatch check. It is never a confirmation;
  `yes` is still required.
- **`POST /operations/unwind-rc`** (`unwind-rc`, action; body
  `UnwindRcBody`, response `DualChannelShellEnvelope`) — request field
  `confirm` now also accepts a boolean. `true`, or the typed phrase
  `unwind-rc <project> <key>` byte-for-byte, confirms the call; missing,
  `false` or empty is refused `422` with `unwind_rc.confirm_required`, any
  other string with `unwind_rc.confirm_mismatch`.

### Existing routes changed (provenance of response text)

Each route below calls the named function in process; the route starts no
script subprocess. `stdout`, `stderr` and `exit_code` carry the text and
exit code the CLI script prints, and refusals keep their stable keys.

- **`POST /operations/add-project`** (`add-project`, `ops.projects.add_project`),
  **`POST /operations/create-project`** (`create-project`, `ops.projects.create_project`),
  **`POST /operations/remove-project`** (`remove-project`, `ops.projects.remove_project`),
  **`POST /operations/defer`** (`defer`, `ops.write.defer`),
  **`POST /operations/undefer`** (`undefer`, `ops.write.undefer`),
  **`POST /operations/set-version-ceiling`** (`set-version-ceiling`, `ops.write.set_version_ceiling`),
  **`POST /operations/switch-provider`** (`switch-provider`, `ops.write.switch_provider`),
  **`POST /operations/release-locks`** (`release-locks`, `ops.locks.release_lock`),
  **`POST /operations/cancel-rc`** (`cancel-rc`, `cm.cancel.cancel_rc`),
  **`POST /operations/ship-rc`** (`ship-rc`, `cm.ship.ship_rc`) and
  **`POST /operations/unwind-rc`** (`unwind-rc`, `cm.unwind.unwind_rc`) —
  action routes with response `DualChannelShellEnvelope`. The descriptions
  now document: `remove-project` refuses a project with an Active RC in
  both modes (`remove_project.active_rc`), `force` included; `release-locks`
  with `force` signals a live holder and waits up to `kill_grace_seconds`
  for it to release, and may refuse with `release_locks.holder_not_released`
  (exit 5); `defer`, `undefer` and `set-version-ceiling` accept an
  unambiguous project prefix; `switch-provider` accepts a provider name in
  any case; a `dry_run` call to `unwind-rc` returns the equivalent CLI call.
- **`GET /costs`** (`lib.metrics.cost_report`), **`GET /metrics`**
  (`rc-metrics`, `lib.metrics.show_metrics`), **`GET /status`**
  (`ops.read.get_status`), **`GET /test-report`**
  (`ops.read.get_test_report`), **`GET /rejected`**
  (`ops.read.list_rejected`), **`GET /release-locks`**
  (`ops.locks.list_locks`) and
  **`GET /projects/{project}/tasks/{key}/readme`**
  (`ops.read.get_task_readme`) — read routes returning the text envelope;
  for `/costs` and `/metrics` this is the output returned when `format` is
  omitted.
- **`GET /verdicts`** (`why`, `ops.verdict.resolve_verdicts`; response
  `VerdictsResponse`) — no script is run or parsed. With `details=true`, a
  deferral posture that does not resolve is a `500` whose `detail` carries
  the resolver's dual-channel block.
- **`GET /board`** — the description names `pgai_agent_kanban.board` as
  the shared classifier; behavior is unchanged.

---

## 1.14.0

`POST /operations/deep-verify` and `POST /operations/cold-build-now` take an
`image` selection, so a REST call chooses the container images its run
builds the way `--image` does on the command line. Additive minor bump over
1.13.1: no route was added or removed, no response field was added, removed
or renamed, no request field became required in the schema, and the
response schema (`DualChannelShellEnvelope`) is unchanged.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/deep-verify`** (`deep-verify`, action; body
  `DeepVerifyBody`, response `DualChannelShellEnvelope`) and
  **`POST /operations/cold-build-now`** (`cold-build-now`, action; body
  `ColdBuildNowBody`, response `DualChannelShellEnvelope`) — new optional
  request field `image`: a list of image names declared in
  `team/config/container-images.txt`, or the string `"all"`. Each entry is
  passed to the script as one `--image <entry>`, in order. A name the
  manifest does not declare is refused `422` before anything is spawned,
  `dry_run` included, with error `container_tier.unknown_image`. Omitted
  (or `null`), the script runs with no `--image`, exactly as before:
  `kanban.cfg [release] container_images` applies, else the script lists
  the images and builds nothing. The field never grants the container
  tier's operator authorization; the API server's own environment must
  still carry it.

---

## 1.13.1

Description-only patch bump over 1.13.0. The description of
**`GET /show-queues`** (`show-queues`) now documents that a compact-mode call
with no `project`, on a server whose environment has no
`PGAI_PROJECT_NAME`, refuses with `show_queues.no_project`: HTTP 500,
`exit_code` 1, empty `stdout`, the dual-channel block in `stderr`, and no
pane. The 1.13.0 description said such a call renders all-zero counters. No
route was added or removed, no request or response field was added, removed,
renamed or made required, and no response schema changed. A client pinned on
1.13.0 has no new surface to extend; one that calls the route without
`project` should expect the refusal.

---

## 1.13.0

Ten action routes now call the `pgai_agent_kanban.ops.write` function their
CLI script reaches through `pp_run_ops`, in process, instead of running the
script: the census `impl` column for each reads `module:<function>`. Their
`stdout` and `stderr` are therefore no longer a pass-through of the script's
own output; the route composes the same narration and refusal text the
script prints, and returns the script's exit code. Two read routes,
`GET /show` and `GET /show-queues`, likewise call the
`pgai_agent_kanban.ops.read` function their CLI script reaches. Minor bump
over 1.12.0: no route was added or removed, no request or response field was
added, removed, renamed or made required, and the response schemas
(`DualChannelShellEnvelope`, `ShellEnvelope`) are unchanged.

### Routes added

None.

### Existing routes changed (provenance of response text)

- **`POST /operations/halt`** (`halt`, `ops.write.halt`),
  **`POST /operations/unhalt`** (`unhalt`, `ops.write.unhalt`),
  **`POST /operations/halt-global`** (`halt-global`, `ops.write.halt_global`),
  **`POST /operations/unhalt-global`** (`unhalt-global`, `ops.write.unhalt_global`),
  **`POST /operations/halt-after`** (`halt-after`, `ops.write.halt_after`),
  **`POST /operations/intake`** (`intake`, `ops.write.deposit_intake`),
  **`POST /operations/close`** (`close`, `ops.write.close_item`),
  **`POST /operations/wontdo`** (`wontdo`, `ops.write.wontdo_item`),
  **`POST /operations/delete`** (`delete`, `ops.write.delete_item`),
  **`POST /operations/reset`** (`reset`, `ops.write.reset_item`) — all
  action routes with response `DualChannelShellEnvelope`. `stdout` carries
  the script's success narration, `stderr` and `exit_code` the script's
  refusal text and code, and the lifted `error`/`message`/`remedy` the same
  triple, as before. One difference: `POST /operations/reset` for a
  `TESTER-` key no longer appends reset.sh's "TESTER worktree: ..." lines,
  because the reset itself refuses, or with `force` removes, any worktree
  for the task before it resets anything, leaving none for that step.
- **`GET /show`** (`show`, `ops.read.get_task_status`) and
  **`GET /show-queues`** (`show-queues`, `ops.read.get_queues`) — read
  routes with response `ShellEnvelope`. `GET /show`'s `stdout` is the
  document show.sh prints, with its line endings as written (the script
  pass-through used to turn CRLF into LF); `stderr` and `exit_code` follow
  show.sh: the ambiguity notice for a key prefix matching several items
  (exit 0), a `project_resolve.*` refusal (1), a key matching nothing (3).
  Compact-mode `GET /show-queues`' `stdout` is the pane the shared renderer
  prints for show-queues.sh; its `stderr` no longer carries the dashboard
  snapshot cache's narration, and a call with no `project` (and no
  `PGAI_PROJECT_NAME` in the server's environment) returns the all-zero
  pane with exit code 0 where the script exited 1. `details=true` is
  unchanged.

---

## 1.12.0

`GET /verdicts?details=true` publishes how long each release lock has been
held, measured from the acquisition time recorded in the lock's provenance,
beside the existing refresh age. Additive minor bump over 1.11.0: no route
was added or removed, no response field was removed or renamed, and no
request field became required in the schema.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /verdicts`** (`why`, read; response `VerdictsResponse`) — each
  `release_locks[]` entry gains `held_seconds` (integer or `null`): now
  minus the lock record's `acquired_at`, the same held time
  `why.sh --details` and `release-locks.sh` render. It is `null` when the record carries no
  `acquired_at` (a pre-upgrade lock) and is never derived from the lock
  file's modification time. The existing `age_seconds` field is unchanged
  in value and is now documented as what it always measured: seconds since
  the lock file was last refreshed (a heartbeat age), not held time.

---

## 1.11.0

`POST /operations/remove-project` and `POST /operations/unwind-rc` take a
`confirm` string that separates confirmation from `force`, so each route
follows its script's own safety ladder: the default call is the
non-destructive path with every script guard honored, `force` is the
explicit escalation, and a destructive or guard-skipping call must also
carry the exact confirm string. Additive minor bump over 1.10.0: no route
was added or removed, no response field was removed or renamed, and no
request field became required in the schema.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/remove-project`** (`remove-project`, action; body
  `RemoveProjectBody`, response `DualChannelShellEnvelope`) — new optional
  request field `confirm` (string). The default call (no `force`) now runs
  the script's safe mode -- unregister from `projects.cfg`, leave the
  directory in place, and surface the script's Active-RC refusal
  dual-channel at `500` -- where it was previously refused `422` for
  lacking `force`. A live `force` call (the `rm -rf`, guard-skipping mode)
  must carry `confirm` equal to `remove-project <project>` byte-for-byte;
  without it the call is refused `422` before any subprocess runs
  (`remove_project.confirm_required` when absent,
  `remove_project.confirm_mismatch` when wrong). A `dry_run` preview needs
  neither `force` nor `confirm`.
- **`POST /operations/unwind-rc`** (`unwind-rc`, action; body
  `UnwindRcBody`, response `DualChannelShellEnvelope`) — new optional
  request field `confirm` (string). Every call that is not a `dry_run`
  preview must carry `confirm` equal to `unwind-rc <project> <key>`
  byte-for-byte; the route then passes the script's new `--confirm` flag,
  which answers its interactive prompt. Without it the call is refused
  `422` before any subprocess runs (`unwind_rc.confirm_required` when
  absent, `unwind_rc.confirm_mismatch` when wrong) -- including a call that
  sends `force: true` alone, which previously ran. `force` still passes
  `--force` and bypasses only the script's Active-RC version-mismatch
  check; it no longer stands in for the confirmation. `dry_run` spawns
  nothing and never forwards `--dry-run` to the script.

## 1.10.0

`GET /agent-metrics` takes the same span choices as `agent-metrics.sh` and
returns the totals and shipped / excluded counts the CLI shows. Additive
minor bump over 1.9.0: no route was added or removed, no response field was
removed or renamed, and no request field became required.

### Routes added

None.

### Existing routes extended (additive)

- **`GET /agent-metrics`** (`agent-metrics`, read; response
  `AgentMetricsResponse`) — three new optional query parameters, mirroring
  the CLI's span flags: `last` (integer, the newest N shipped RCs), `all`
  (boolean, every shipped RC) and `since` (string `vX.Y.Z`, every shipped RC
  at or above that version). `window` is unchanged. At most one of
  `window`, `last`, `all=true` and `since` may be given; a conflict, a
  non-positive `window` or `last`, or a `since` that is not a version is
  `422` with a `detail` naming the parameter. New top-level response keys:
  `span` (`{"kind": "last"|"all"|"since", "count": int|null, "since":
  str|null}`), `shipped_count` and `excluded_count` (the shipped RCs the
  span selected and the non-shipped rollups inside it). Each `agents` entry
  gains `total_tokens` and `total_tasks` (integers). `avg_wall_minutes`,
  `avg_tokens` and `avg_tasks` keep their names and remain JSON numbers,
  now carrying one decimal (`2.5`) by the CLI's rounding rule instead of a
  whole number; `window` remains an integer — the span's RC bound, or
  `shipped_count` for an `all` or `since` span.

---

## 1.9.0

Every action route now refuses dual-channel, and `POST /operations/halt-after`
accepts the CLI's minimal parameter set. Additive minor bump over 1.8.0: no
route was added or removed, no response field was removed, and no request
field became required.

### Routes added

None.

### Existing routes extended (additive)

- **`POST /operations/halt-after`** (`halt-after`, action) — the body field
  `key` is now optional. When the body omits it, no `--key` is passed and the
  script's own default (`rc`) applies, so `{"project": P, "until": "vX.Y.Z"}`
  arms the same sentinel file `halt-after.sh --project P --until vX.Y.Z`
  arms. `project` is declared optional in the schema so that a body without
  it is refused with the dual-channel triple rather than a framework
  validation body; the route still requires it.

- **Response schema on every remaining action route** — the census row of
  each route below moved from `ShellEnvelope` to `DualChannelShellEnvelope`,
  the shape `halt-after`, `cold-build-now`, `cancel-rc`, and `release-locks`
  adopted in 1.8.0: a refused call (non-zero exit) returns the standard
  envelope extended with the top-level keys `error`, `message`, and `remedy`,
  and an API-layer refusal (a missing required field) carries the same three
  keys at `422`. The success shape is unchanged. In the OpenAPI document this
  lands as each operation's description of the refused-call shape, and as
  the request body models in the last column, whose route-required fields
  are now declared optional in the schema for the same reason as
  `HaltAfterBody`'s.

| Method | Route | Verb | Request body fields declared optional |
|---|---|---|---|
| `POST` | `/operations/halt` | `halt` | `HaltBody`: `project` |
| `POST` | `/operations/unhalt` | `unhalt` | `HaltBody`: `project` |
| `POST` | `/operations/halt-global` | `halt-global` | no body |
| `POST` | `/operations/unhalt-global` | `unhalt-global` | no body |
| `POST` | `/operations/defer` | `defer` | `DeferBody`: `project` |
| `POST` | `/operations/undefer` | `undefer` | `UndeferBody`: `project` |
| `POST` | `/operations/deep-verify` | `deep-verify` | `DeepVerifyBody`: unchanged (every field already optional) |
| `POST` | `/operations/wake-now` | `wake-now` | `WakeNowBody`: unchanged (every field already optional) |
| `POST` | `/operations/unwind-rc` | `unwind-rc` | `UnwindRcBody`: `project`, `key` |
| `POST` | `/operations/reset` | `reset` | `ResetBody`: `project` |
| `POST` | `/operations/close` | `close` | `CloseBody`: `project`, `key` |
| `POST` | `/operations/wontdo` | `wontdo` | `WontdoBody`: `project`, `key` |
| `POST` | `/operations/delete` | `delete` | `DeleteBody`: `project`, `key` |
| `POST` | `/operations/intake` | `intake` | `IntakeBody`: `project`, `filename`, `content` |
| `POST` | `/operations/set-version-ceiling` | `set-version-ceiling` | `SetVersionCeilingBody`: `project` |
| `POST` | `/operations/switch-provider` | `switch-provider` | `SwitchProviderBody`: `provider` |
| `POST` | `/operations/create-project` | `create-project` | `CreateProjectBody`: `project` |
| `POST` | `/operations/add-project` | `add-project` | `AddProjectBody`: `project` |
| `POST` | `/operations/remove-project` | `remove-project` | `RemoveProjectBody`: `project` |
| `POST` | `/operations/ship-rc` | `ship-rc` | `ShipRcBody`: `project`, `key`, `confirm` |

Notes on the extended routes:

- **`POST /operations/wake-now`**'s census row moved with the rest, but its
  operation object in the document is byte-identical to 1.8.0's: every
  `WakeNowBody` field was already optional and its description did not
  change. Consumers diffing the two artifacts will see no change on that
  path.
- The four action routes already on `DualChannelShellEnvelope` in 1.8.0
  (`cold-build-now`, `cancel-rc`, `release-locks`, and `halt-after` apart
  from the `key` change above) are unchanged.

### Response shapes introduced

None. `DualChannelShellEnvelope` is unchanged; after this version it is the
declared response schema of every action route in the census.

### Request body models introduced

None. Sixteen existing models changed as the table above records:
`AddProjectBody`, `CloseBody`, `CreateProjectBody`, `DeferBody`,
`DeleteBody`, `HaltAfterBody`, `HaltBody`, `IntakeBody`,
`RemoveProjectBody`, `ResetBody`, `SetVersionCeilingBody`, `ShipRcBody`,
`SwitchProviderBody`, `UndeferBody`, `UnwindRcBody`, `WontdoBody`.

---

## 1.8.0

Closes REST parity across the operator verb set: after this version every
active verb in the census has a REST twin, and the parity gate keeps it that
way. Additive minor bump over 1.7.0.

### Routes added

| Method | Route | Twin of | Request | Response schema |
|---|---|---|---|---|
| `GET` | `/release-state` | `release-state` (read) | query `project` (required) | `ReleaseStateResponse` |
| `GET` | `/deep-verify-status` | `deep-verify-status` (read) | query `project` (required) | `DeepVerifyStatusResponse` |
| `POST` | `/operations/cold-build-now` | `cold-build-now` (action) | body `ColdBuildNowBody`: `project` (required), `dry_run` | `DualChannelShellEnvelope` |
| `POST` | `/operations/cancel-rc` | `cancel-rc` (action) | body `CancelRcBody`: `project`, `key`, `yes` (required unless `dry_run` is true), `dry_run` | `DualChannelShellEnvelope` |
| `POST` | `/operations/release-locks` | `release-locks` (action, `--release` mode) | body `ReleaseLocksBody`: `release` (required), `force`, `dry_run` | `DualChannelShellEnvelope` |

Notes on the added routes:

- **`GET /release-state`** returns the project's `release-state.md` fields —
  `active_rc`, `rc_opened_at`, `rc_opened_by_task`, `last_released` — validated
  through the same loader the CLI verb uses. An unset field is `null`. A
  project that is not registered is `404`; a field that fails validation is
  `422` carrying `error`/`message`/`remedy`, never a guessed value.
- **`GET /deep-verify-status`** returns the project's DEEP-VERIFY cadence
  (`mode`), its ledger `entries`, and the `latest` entry (`null` when the
  project has never been deep-verified). It reads the ledger; it never runs
  the lane — that is `POST /operations/deep-verify`.
- **`POST /operations/cold-build-now`** dispatches the cold-build lane
  detached and returns as soon as the child starts. The response confirms
  the run began; it never carries a verdict.
- **`POST /operations/cancel-rc`** stands the body field `yes` in for the
  CLI's interactive confirmation. A request without `yes: true` and without
  `dry_run: true` is refused `422` before any process runs.
- **`POST /operations/release-locks`** is the mutating half of the
  `release-locks` verb. The read-only listing stays on `GET /release-locks`;
  its `422` refusal of a supplied `release` or `force` names this route as
  the mutating twin.

### Existing routes extended (additive)

- **`GET /verdicts`** gained the optional query parameter `details`. With
  `details=true` (which requires `project`), the response carries three
  additional keys — `posture`, `release_locks`, `queue_tails` — the JSON face
  of the CLI's `why --details` pane, resolved through the same functions.
  Without it, the response shape is unchanged.
- **`POST /operations/halt-after`** joins the dual-channel envelope: a
  refused call returns the standard envelope extended with the script's own
  `error`, `message`, and `remedy` as top-level keys. The success shape is
  unchanged.

### Response shapes introduced

- **`DualChannelShellEnvelope`** — the standard shell envelope
  (`exit_code`, `stdout`, `stderr`, `warnings`) extended on a refused call
  with the top-level keys `error`, `message`, and `remedy`. Returned by the
  four action routes named above. An API-layer refusal on those routes
  (a missing required field, a confirmation not given) carries the same
  three keys at `422`.
- **`ReleaseStateResponse`** — `{project, active_rc, rc_opened_at,
  rc_opened_by_task, last_released, warnings}` on success; `{project, error,
  message, remedy, warnings}` on refusal.
- **`DeepVerifyStatusResponse`** — `{project, mode, entries, latest,
  warnings}` on success; `{project, error, message, remedy, warnings}` on
  refusal.

### Request body models introduced

`CancelRcBody`, `ColdBuildNowBody`, `ReleaseLocksBody`. Required fields on
each are declared optional in the schema so that a missing one is refused
with the dual-channel triple rather than a framework-default validation body.
