# PM Agent

The PM agent decomposes a requirements document into kanban tickets.

## Files

- `pm_materialize.py` — converts a plan JSON into task folders and queue entries
- `pm_status.py` — dashboard showing the state of all tasks in the kanban
- `lib/acceptance_policy.py` — targeted-test policy applied to CODER and WRITER tickets (see below)
- `lib/ride_along_lint.py` — the plan lint for the `ride_along` field (see below)
- `lib/requirement_settings.py` — the table of the nine requirement settings and which side decides each (see below)

Templates used by this agent live in `team/templates/agent/`:
- `REQUIREMENTS-TEMPLATE.md` — copy this and fill it in to write a project spec
- `BRIEF-TEMPLATE.md` — operator brief template for new work
- `REPORT-TEMPLATE.md` — TESTER verification report template
- `TESTER-PRIORITY-TEMPLATE.md` — TESTER-authored priority requirements template

The entry point is `../scripts/pm-agent.sh`. It invokes the `pm` Claude Code subagent to read your requirements doc and produce a JSON plan, then runs `pm_materialize.py` to create the actual task folders.

## Usage

```bash
# Copy the template
cp templates/agent/REQUIREMENTS-TEMPLATE.md ~/my-project.md

# Edit it with your real requirements
$EDITOR ~/my-project.md

# Preview the plan (no tickets created yet)
scripts/pm-agent.sh ~/my-project.md --dry-run

# Create the tickets
scripts/pm-agent.sh ~/my-project.md

# Review the queues (one per agent role)
cat tasks/queues/coder_backlog.md
cat tasks/queues/writer_backlog.md

# Start work (provider-agnostic; dispatches to the active provider)
scripts/wake.sh --agent=coder         # one task
scripts/wake-batch.sh --agent=coder   # multiple tasks
```

## Plan JSON Schema

The pm subagent outputs JSON in this shape:

```json
{
  "project_name": "short-kebab-case-name",
  "summary": "One sentence summary of the project",
  "tasks": [
    {
      "sequence": 1,
      "slug": "scaffolding",
      "title": "Project Scaffolding and Setup",
      "role": "CODER",
      "goal": "What must be achieved in this task",
      "inputs": ["files or resources needed"],
      "context_paths": ["README files to read for context"],
      "required_output": "Exact deliverables — files, endpoints, configs",
      "constraints": ["specific rules for this task"],
      "acceptance_criteria": ["testable criteria as checklist items"],
      "depends_on": [],
      "notes": "any clarifications"
    }
  ]
}
```

`pm_materialize.py` reads this JSON and creates one task folder per task, with a populated README.md and status.md, and appends entries to the matching per-agent queue (`tasks/queues/<role>_backlog.md`) in dependency order. A single value in a list field is read as a list of one (blank text or `none` as an empty list), a list in a text field as bullets, and a blank, `null` or `none` `role` or `assigned_agent` as absent. A `depends_on` entry waits for every ticket carrying that sequence number.

**Document sections.** A `document` plan may carry a top-level `"sections": ["Introduction", "Installation"]` list: one section-draft ticket per entry, then an integrate ticket. A non-empty list in the plan wins. When it is absent or empty, the requirement's own `## Sections` is read instead: each top-level list item (`-`, `*` or a number such as `1.`) is one entry, in order, with its text as written; an indented sub-item is not an entry, and a `## Sections` heading inside a closed code block is not the section. When neither lists an entry, the short pipeline runs: outline, draft, polish. The log names where the list came from and how many entries it has.

**One plan per PM task.** After a successful run the materializer writes a receipt, `.materialized.<hash of the plan>`, beside the plan, listing the task IDs it created. Running the same plan again creates nothing and exits 2. In a task's own `artifacts/` folder, a different plan beside the receipt of a plan whose tickets are still in use also creates nothing and exits 2, naming that receipt; the wake reads exit 2 as success and leaves the PM task DONE. The tickets are still in use when at least one that has a folder is not DONE or WONT-DO, or when every one that has a folder is DONE. When none has a folder, or none is open and at least one is WONT-DO (the release was cancelled), the new plan is materialized. A plan in any other folder, such as `tasks/queues/plans/`, which can hold the plans of several versions, is not checked against other receipts. A run that stopped before its receipt leaves a journal, `.materializing.<hash of the plan>`, listing its tickets; `reset.sh` on the PM task keeps it. A new plan replaces the unstarted tickets of a stopped run of the same version, whichever PM task it belonged to: a different plan in the same task's `artifacts/`, or any plan of a PM task whose `## Release Version` is the same as that of the task the run belonged to, whether that task is still in `tasks/`, was reset, or was deleted into the archive. When none of the run's tickets has started (each is BACKLOG, WAITING or WONT-DO, or has no `status.md` yet), they are set WONT-DO with their queue lines closed (one that already reads WONT-DO keeps its close note), the run's approval gate is retired as `cancel-rc.sh` retires one (a `## Retired` section, its State left as it is), the new plan's tickets take over their folders, and the journal is removed; when one has started, the run is left as it is. A journal beside the receipt of its own plan belongs to a run that finished and is left alone, and a PM task without a release version reads only its own `artifacts/`.

## Requirement settings: which side decides

Nine settings can be stated by both the requirement (a `## ` heading) and the plan (a top-level field). `pm_materialize.py` reads all nine once, through `lib/requirement_settings.py`, which holds this table as data. Its docstring defines when a side states a value (a heading inside a closed code block, an empty value and `none` state nothing) and what the first word of a value is.

| Setting | Requirement heading | Plan field | Which side decides | When neither states a value |
|---|---|---|---|---|
| Target version | `## Target Version` | `target_version` | the requirement decides (its first word; `auto`, `next-patch` and `vX.Y.Z` state nothing), else the plan | refused on a plan that gets release bookends; `none` on any other |
| Workflow type | `## Workflow Type` | `workflow_type` | the requirement decides (its first word, in lower case), else the plan | `release` |
| Test required | `## Test Required` | `test_required` | the requirement decides (its first word), else the plan; `false`, `0` or `no` in any letter case means no TESTER ticket | yes |
| Parent branch | `## Parent Branch` | `parent_branch` | the requirement decides (its first word), else the plan; read by a feature plan only, which accepts only the project's main branch | `main` |
| Human approval | `## Human Approval Required` | `human_approval_required` | either side: `required` on either wins; an unrecognised value reads as `required`, with a warning | `auto` |
| Sections | `## Sections` | `sections` | the plan's non-empty list, else the requirement's list items (**Document sections.** above) | the short pipeline |
| Source branch | `## Source Branch` | `source_branch` | the plan's value other than `none`, else the requirement's; it is every ticket's default and a feature plan's shared branch | a feature plan uses the active RC, or stops when there is none |
| Artifact name | `## Artifact Name` | `artifact_name` | the plan's value, else the requirement's when it is a single word | the name made from the requirement's file name |
| Source documents | `## Source Documents` | `source_documents` | the plan only; the requirement's section is not read | none |

For target version, workflow type, test required and parent branch, a plan value that differs from the requirement's (letter case aside) is named in one line on stderr before the requirement's value is used, for example:

```
[pm-materialize] target_version: requirements document says 'v1.2.0', plan says 'v1.1.0'; applying 'v1.2.0'
```

With no readable requirement the plan decides alone and no such line is printed. Human approval keeps its own `human approval:` line when the two sides disagree.

## Plan fields: `needs_operator` and `ride_along`

Two optional top-level fields record what the plan leaves out and what it carries extra. A plan without them is checked only for bundled-item coverage (below).

```json
{
  "needs_operator": [
    {"item": "BUG-NNNN", "question": "Which mirror should the installer use?"}
  ],
  "ride_along": ["BUG-NNNN-small-glyph", "BUG-NNNN-help-typo"]
}
```

- **`needs_operator`** — items the plan leaves out of every ticket because a human must answer first. Each entry names the bug or priority (`item`) and the operator's `question`. The materializer sets the item to `needs-operator` and writes the question to the operator inbox (`pgai_agent_kanban.ops.write.set_needs_operator`). Bundling and the release step leave it alone; answering the inbox entry sets it back to `open`, and the next discovery pass bundles it. A plan with an empty `tasks` list whose entries cover every item under the requirement's `## Bundled Items` records the questions, closes the bundle `wont-do` with a close note saying every item waits for the operator, creates no task and exits 0, whatever its workflow type; a re-run finds the bundle closed and exits 0 without a second inbox entry. A plan with an empty `tasks` list for a requirement with no `## Bundled Items` (other than a `document` plan, whose pipeline makes its tasks) records its questions the same way, leaves the requirement's status as it is, creates no task and exits 0; a re-run adds no second inbox entry. With no `needs_operator` entry, an empty plan still prints "Nothing to do" and exits 0.
- **`ride_along`** — deferred bugs ticketed inside this requirement RC, by bug key. `lib/ride_along_lint.py` checks the list against four rules: `[release] bundle_mixing` resolves to `ride-along` (the default `separate` refuses every entry); at most `[release] ride_along_max` bugs; none is `high` or `critical` severity (an unrecognised severity is refused too); none names a file the requirement's `## Deliverables` names. Each accepted bug is listed in the requirement's `## Bundled Items` (``- NAME (`PATH`) — ride-along``) and set to `running` (`pgai_agent_kanban.ops.write.ride_along_item`), so the release promotes it when a DONE task claims it and reports it as carried when none does — exactly as a bundle item.

Both fields are checked before anything is written: a failed check exits 1, names every problem, and writes no task folder, queue line or status. They are recorded after every other materializer check and before the first task folder; both writes are idempotent, so a re-run after a failure repeats nothing. How the lint matches file names (path tokens, suffix and bare-basename matches) is in the module's docstring.

**Bundled-item coverage.** When the requirement carries `## Bundled Items`, every item listed there must be named by at least one ticket that is written or listed under `needs_operator`; a ticket the dedupe step drops does not count, and one that repeats an earlier ticket's role and slug but names a further item is kept, with its position in the plan appended to its slug; an accepted `ride_along` bug counts as covered. A ticket names an item when the item's ID (`BUG-NNNN` or `PRIORITY-NNNN`, any case, `-`, `_` or a space after the prefix; the file stem for any other item) appears in any of its text fields — goal, inputs, notes and the rest. A plan that leaves an item uncovered is refused before anything is written: exit 1, error key `materialize.bundled_item_unassigned`, a message naming every uncovered item, and no task folder, queue line or inbox entry; this holds for a plan with no tasks whose questions cover only some items. A requirement without `## Bundled Items` is not checked. In a `document` plan the pipeline's WRITER tasks list every bundled item under `## Inputs`, so they cover them all; tasks the plan itself carries are left out with a warning.

## Targeted-test policy

Worker tickets run only the tests for the files they change, plus the project's whole-tree pre-merge check before merging; the full gated suites run once per RC in the TESTER task. `pm_materialize.py` enforces this as it writes each plan-authored CODER or WRITER ticket, using `lib/acceptance_policy.py` and the commands the plan's project names in its own `project.cfg` `[testing]` section (`project.cfg_example` documents both keys):

- `targeted_test_command` — a command template; `{files}` marks where the test files go, and the option just before it is the runner's targeted flag. Several runners that take files the same way are joined with `&&`, each with its own `{files}`. When it is set:
  - Any acceptance criterion that asks for a full run of a configured runner is replaced with "`<the first command, {files} reading <the test files this ticket adds or changes>>` exits 0.", with "(and the <name> runner the same way, if <name> tests were touched)" before "exits 0" for each further runner, <name> being its script name without the extension, a `run-` prefix and a `-tests` suffix. Any constraint that asks for one is replaced with the targeted-run constraint below, never with that criterion. Two rewrites that would produce the same line collapse into one. A runner with a targeted flag runs in full when the text asks for it without that flag. A runner whose template has no flag before `{files}` runs in full when the text asks for its script with no file list after it: past any options, the next word is not a path, a file name, a glob or a `<...>` placeholder. Which mentions of the runner's name count follows its place in the command, so a new test runner needs no new word in the code. The name is the test program itself when it is the first word of the command or of its part after `&&`, with settings such as `CI=1` skipped (`pytest`, `cd web && pytest`); the word after `python -m` or `python3 -m`; or the word after a launcher — `npx`, `bunx`, `uvx`, `exec`, `dlx` or `run` (`uv run pytest`, `bundle exec rspec`), where `run` is no launcher in a command that begins with `npm`, `pnpm`, `yarn` or `bun`, since `npm run unit` names a script. A test program's name, and a name holding anything but letters and digits (`run-unit-tests.sh`, `test:unit`), is recognized anywhere in the text. Any other name is a subcommand or target of another program (`run` in `npx vitest run`, `unit` in `make unit`), and so is a plain-word name — `test`, `tests`, `check`, `spec`, `verify`, `run`, `unit` or `integration`, wherever it stands (`npm test`, `go test`, a project's own `bin/run`): it is recognized only where it directly follows the word before it in the command (`npm test`, `make unit`, in prose or a code span) or stands in a code span that opens with the command's first word (`` `npm run test` ``); "a test covers it" and "a second run adds nothing" are left as written.
  - A line is rewritten only when it asks for a run and says nothing else: it holds no negation, and every word of it is a word of the runner's command (whole or its last path part), an option, or a word about running it ("run", "passes", "exits", "0", "suite" and the like). A line that says anything more stays word for word, also when part of it asks for a run: a sentence that forbids running the runner ("Do not run …", "Never run …", "Avoid …"), speaks of its file ("Edit …"), or states a fact about it ("pyproject.toml lists pytest under the dev dependencies.", "The import skips blank rows and pytest passes.") is left as written.
  - The constraint "Run only the tests for the files you changed using `<the targeted flag>`. The full gated suites run once per RC in the TESTER task." (the whole first command in place of the flag when it has none) is always appended, unless the ticket already carries it — also when the plan's only constraints naming a runner are prohibitions or file references, which stay as written ahead of it. Appending it is not a rewrite: it is neither printed nor recorded in `## Notes`.
- `pre_merge_command` — when it is set, the criterion "`<command>` exits 0 before merging." is placed last in the acceptance criteria, exactly once. A plan criterion or constraint that names the command, however it is worded around it, is never rewritten to a targeted run; each such criterion is replaced by that one line. The command counts only when it appears whole with no further option after it. A criterion that asks for a further option is another run of the runner: with its value apart (`--pre-merge --base x`) such a criterion is left as written; in one word (`--pre-merge --base=x`) it is rewritten as above.
- A key that is absent or empty adds nothing, and nothing falls back to the kanban's own commands: a project with neither key gets no runner criterion, no runner constraint and no rewrite. The kanban project's `project.cfg` sets both to its own runners, so its tickets read "`bash team/scripts/run-unit-tests.sh --files <the test files this ticket adds or changes>` (and the integration runner the same way, if integration tests were touched) exits 0." and "`bash team/scripts/run-unit-tests.sh --pre-merge` exits 0 before merging."
- Each rewrite prints an `acceptance-policy:` line on stderr and is recorded, with the original text, in the ticket's `## Notes`. Placing the pre-merge criterion is not a rewrite and is neither printed nor recorded.

Criteria that already pass the targeted flag, or never mention a configured runner, are left as written. TESTER, CM and HUMAN tickets, and the tickets the materializer injects itself (CM bookends, TESTER verify, feature-branch setup, document-pipeline steps), are not touched.
