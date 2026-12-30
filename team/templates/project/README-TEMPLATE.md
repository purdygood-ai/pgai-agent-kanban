# Project: <project-name>

Layer 3 of the instruction stack: the rules that apply only when a task belongs to **this** project. Agents read it after their role file and before the task README (`OVERVIEW.md`, "How to read the kanban's instruction stack"). Install it as `projects/<project-name>/README.md`. Keep it to this project's facts: generic procedure belongs in `SOP-core.md` and the role files, never here. Which of this project's files belong in its repository's `.pgai/` folder and which in this project folder is stated once in `docs/OPERATIONS.md`, "What lives where: the repository's `.pgai/` folder and the project folder".

## Identity

| Setting | Value |
|---|---|
| Dev tree | `<path>` (tasks run in isolated worktrees of it) |
| Branch prefix | `<prefix or none>` — main branch, RC branch and tag names |
| Remote | `<origin and push_to_remote>` |
| Workflow | `<release / feature / document>` |
| Orientation | `<the repo's own README / architecture docs>` |

## Tests

- **Targeted run (CODER/WRITER):** `<command that runs only named test files>`
- **Certification (TESTER):** `<per integration level (off, standard, full), the gated runner command(s) whose exit codes are the verdict>`, or one command when one runner covers every test or the command reads the level itself. Never name a second runner for tests the first already runs.
- **Long runs (targeted, pre-merge):** a run that may pass two minutes goes through `bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" start --name <n> --wait --seconds 240 -- <command>`, then the same script's `wait <n> --seconds 240` until the state line no longer reads `running`, each call with a 300-second tool timeout; never one call over five minutes. The certification run is not bound by this: TESTER starts it through the same script and waits up to an hour a call (TESTER role file, Step 5a).
- **Never:** `<anything that costs money, needs a container engine, or touches shared state>`

## Coding standard and checks

- **Coding standard:** `<file, or "match the existing code">`
- **Pre-merge checks:** `<lints or generators to run before merging, and whether they block>` (long runs as in Tests)
- **Contracts:** `<API/ICD versions, generated files, schema rules — who updates what>`

## Release notes

`<where release notes live and who writes them>`
