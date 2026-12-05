# Three Bears demo — the document workflow

This demo writes a children's bedtime story, "The Three Bears," and evolves it
across five revisions. It shows the **document** workflow: you deposit a
requirement, the chain decomposes it, a WRITER produces the prose, and CM
finalizes it to a published artifact. No code, no git repo to build — the
deliverable is the document itself.

It also shows something real about iterating on a deliverable: midway through,
we add a fox character, then remove it, then bring it back — because that's how
real editing goes (you try something, change your mind, restore it).

---

## Setup (once)

This demo needs no pytest: the document workflow builds no code and runs no
tests.

Create the project as a **document**-workflow project:

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/create-project.sh --project pgai-three-bears --workflow-type document
```

Then open its config and set it to local-only (the document workflow does not
push anywhere, but set this for consistency and so nothing ever touches a
remote):

<!-- doc-lint: skip — interactive editor invocation ($EDITOR) in a non-TTY environment; harness cannot open an interactive editing session -->
```bash
$EDITOR projects/pgai-three-bears/project.cfg
#   set:  push_to_remote = false
```

Then fill in the project README. `create-project.sh` wrote
`projects/pgai-three-bears/README.md` with `<...>` placeholders. Every agent
reads that file on every task, and OVERWATCH writes an operator-inbox entry
while a placeholder is left in it. Replace it with this project's facts:

<!-- doc-lint: skip — multi-line heredoc; the harness executes fenced commands one line at a time, and the target is a live project directory -->
```bash
cat > projects/pgai-three-bears/README.md <<'EOF'
# Project: pgai-three-bears

The Three Bears demo project: a children's bedtime story revised across versions. Agents read this after their role file and before the task README.

## Identity

| Setting | Value |
|---|---|
| Dev tree | none — the document workflow needs no repository |
| Branch prefix | none used — this workflow creates no branches or tags |
| Remote | none — `push_to_remote = false` |
| Workflow | `document` |
| Orientation | the requirement documents under `projects/pgai-three-bears/requirements/` |

## Tests

- **Targeted run (CODER/WRITER):** none — the project has no code and no tests.
- **Certification (TESTER):** none — a TESTER task, when the plan has one, checks the draft against its outline.
- **Never:** run code or reach the network.

## Coding standard and checks

- **Coding standard:** none — prose only; follow the requirement's notes on tone and length.
- **Pre-merge checks:** none.
- **Contracts:** CM publishes each version under `projects/pgai-three-bears/artifacts/`.

## Release notes

None — each version's published document is its record.
EOF
```

That's the whole setup — document projects need no code dev tree and no git repo.

---

## Run it (deposit each requirement, watch it publish)

Deposit the revisions **in order**. After each `intake`, watch the dashboard
(or `scripts/kanban-status.sh`): the chain wakes, PM decomposes the requirement,
a WRITER produces the story text, and CM finalizes it. The published document
lands under `projects/pgai-three-bears/artifacts/`.

**Let each revision fully finish (you'll see it published) before depositing the
next** — the chain runs one release candidate at a time per project, so a clean
sequence is one-in, one-out.

### 1. The story — v0.0.1

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-three-bears \
  --file demos/three-bears-demo/intake/v0.0.1-three-bears-story.md
```
Watch: PM decomposes → WRITER writes the bedtime story → CM finalizes. Check
`projects/pgai-three-bears/artifacts/` for the first published version.

### 2. Add a friendly fox at the stream — v0.0.2

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-three-bears \
  --file demos/three-bears-demo/intake/v0.0.2-three-bears-friendly-fox-at-the-stream.md
```
Watch: the story is revised to introduce the fox. A new artifact version
publishes.

### 3. Add an interior scene — v0.0.3

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-three-bears \
  --file demos/three-bears-demo/intake/v0.0.3-bears-add-interior-scene.md
```

### 4. Remove the fox — v0.0.4

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-three-bears \
  --file demos/three-bears-demo/intake/v0.0.4-bears-remove-fox.md
```
This is the "changed my mind" step — the fox from the v0.0.2 revision comes back out.
A real document evolves like this.

### 5. Restore the fox — v0.0.5

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-three-bears \
  --file demos/three-bears-demo/intake/v0.0.5-bears-restore-fox.md
```
And back in again. By the end you have five published versions in
`artifacts/`, each a snapshot of the story at that revision.

---

## What you just learned

- The **document workflow** end-to-end: requirement → decomposition → WRITER →
  finalize → published artifact.
- Each requirement is a versioned revision (`vX.Y.Z`), deposited with
  `intake.sh` (routed to `requirements/` by the `v*` filename prefix).
- The deliverable **evolves** across revisions — you can add, remove, and
  restore content, and each change is its own published version with full
  history.
- Where published documents land: `projects/pgai-three-bears/artifacts/`.

---

## Walkthrough

**[One document version, end to end](document-workflow-walkthrough.md)**
follows a single revision from `intake.sh` to its published file. It says
what to run and what you should see at every stage: PM decomposition, each
WRITER deliverable, CM's publish step, and how a second version lands beside
the first without changing it.

When you're done, you can remove the project (`scripts/remove-project.sh
--project pgai-three-bears`) and delete its directory — it was entirely local.
