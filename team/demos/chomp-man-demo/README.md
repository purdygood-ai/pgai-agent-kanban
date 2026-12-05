# Chomp-Man demo — the release workflow

This demo builds a small arcade game — a Pac-Man-style "Chomp-Man" — feature by
feature, and ships each as a tagged release into a local git repo. Along the
way you deposit **bugs** (fixes) and **priorities** (enhancements) in between
the feature requirements, exactly the way real development goes: build a thing,
notice something's off, fix it, add an improvement, build the next thing.

It shows the **release** workflow end-to-end: requirement → PM decomposes →
CODER builds on a release-candidate branch → TESTER verifies → CM ships a tagged
RC. Everything is local: `push_to_remote = false` means real commits and real
tags, but nothing is ever pushed to a remote.

---

## Setup (once)

**Prerequisite: pytest.** The project README you write in step 4 makes
`python3 -m pytest` the game's test command, so CODER and TESTER run it.
Install it for the `python3` the wakes run (the one `shell-env` puts first on
`PATH`), then check that it answers:

<!-- doc-lint: skip — installs a package into the operator's Python; the harness must not change the host -->
```bash
python3 -m pip install 'pytest>=7' --break-system-packages   # drop the flag inside a venv
python3 -m pytest --version
```

Run every command below from the kanban root. Nothing needs exporting first:
`install.sh` wrote a `shell-env` in the root, and each script under `scripts/`
reads the root from it. Open a shell and change into the root:

<!-- doc-lint: skip — changes into the live kanban root, which the harness tempdir does not provide -->
```bash
cd "${PGAI_AGENT_KANBAN_ROOT_PATH:-$HOME/pgai_agent_kanban}"
```

That is `install.sh`'s default root, `~/pgai_agent_kanban`, unless you exported
another one. The deposits below span several sessions; in each new shell, run
it again before you continue.

### 1. Make a local scratch repo for the game

The release workflow ships real software, so it needs a git repo to build into.
Create an empty local one (no remote).

The block below refuses rather than acts when `~/pgai-chomp-man-src` is already
inside a git repository, and every git command in it is bound to that path with
`git -C` instead of relying on your current directory. That is deliberate: the
empty first commit is only ever wanted in a brand-new scratch repo, and an
unguarded version of this step lands it in whatever checkout you happened to be
standing in. `git rev-parse --git-dir` succeeds whether a directory *is* a repo
or merely sits inside one, so the single check catches both shapes — the same
refusal the project's own test harness makes when it builds a throwaway repo.

<!-- doc-lint: skip — multi-line `if` guard; the harness executes fenced commands one line at a time in separate subshells, which would split the refusal check from the commit it protects -->
```bash
mkdir -p ~/pgai-chomp-man-src
if git -C ~/pgai-chomp-man-src rev-parse --git-dir >/dev/null 2>&1; then
  echo "refusing: ~/pgai-chomp-man-src is already inside a git repository"
  echo "pick a fresh, empty directory for the scratch repo instead"
else
  git -C ~/pgai-chomp-man-src init
  git -C ~/pgai-chomp-man-src commit --allow-empty -m "initial empty commit"
  git -C ~/pgai-chomp-man-src branch ai_main
fi
```

The last line creates `ai_main`, the branch the first release is cut from
(step 3 sets `branch_prefix = ai_`). A project that does not push has nothing
else that creates it.

If it refuses, no repo was created — choose another path, change every
`~/pgai-chomp-man-src` in the block to match, and run it again.

### 2. Create the project

<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/create-project.sh --project pgai-chomp-man --workflow-type release
```

### 3. Wire the project to your scratch repo (edit project.cfg)

<!-- doc-lint: skip — interactive editor invocation ($EDITOR) in a non-TTY environment; harness cannot open an interactive editing session -->
```bash
$EDITOR projects/pgai-chomp-man/project.cfg
#   set:  push_to_remote = false                       (local-only — never push)
#   set:  branch_prefix = ai_                           (isolate the AI's branches)
#   set:  dev_tree_path = /home/<you>/pgai-chomp-man-src   (your scratch repo)
#   set:  git_repo_url =                                (leave empty — local only)
```

`branch_prefix = ai_` keeps all the chain's branches (`ai_main`,
`ai_rc/...`, `ai_`-prefixed tags) in their own lane, so they're easy to see and
never collide with a human `main`. Each RC branches from `ai_main` and
squashes back into it — one hop, no `develop` in the middle.

### 4. Fill in the project README

`create-project.sh` wrote `projects/pgai-chomp-man/README.md` with `<...>`
placeholders. Every agent reads that file on every task, and OVERWATCH writes
an operator-inbox entry while a placeholder is left in it. Replace it with
this project's facts:

<!-- doc-lint: skip — multi-line heredoc; the harness executes fenced commands one line at a time, and the target is a live project directory -->
```bash
cat > projects/pgai-chomp-man/README.md <<'EOF'
# Project: pgai-chomp-man

The Chomp-Man demo project: a small pygame arcade game. Agents read this after their role file and before the task README.

## Identity

| Setting | Value |
|---|---|
| Dev tree | `~/pgai-chomp-man-src` (tasks run in isolated worktrees of it) |
| Branch prefix | `ai_` — `ai_main`, `ai_rc/vX.Y.Z`, tags `ai_vX.Y.Z` |
| Remote | none — `push_to_remote = false`; every release stays local |
| Workflow | `release` |
| Orientation | the repository's own `README.md`, once the first release has written it |

## Tests

- **Targeted run (CODER/WRITER):** `python3 -m pytest` on the test files the change touches; with no test files yet, `python3 -m py_compile` on the changed `.py` files.
- **Certification (TESTER):** `python3 -m pytest -v` once the repository has test files, else `python3 -m py_compile` on every `.py` file.
- **Never:** install packages beyond `requirements.txt`, reach the network, or write outside the repository.

## Coding standard and checks

- **Coding standard:** Python 3.12; pygame is the only dependency, declared in `requirements.txt`; match the existing code.
- **Pre-merge checks:** `python3 -m py_compile` on every changed `.py` file; a failure blocks the merge.
- **Contracts:** none.

## Release notes

CM writes `release-notes/vX.Y.Z.md` in the repository at release time; feature tickets do not edit it.
EOF
```

---

## Run it (deposit in order, watch each ship)

Deposit the items **in the order below**. After each `intake`, watch the
dashboard (or `scripts/kanban-status.sh`): PM decomposes, CODER builds on an
`ai_rc/...` branch, TESTER verifies, CM tags the release into your local repo.

**Let each release fully ship before depositing the next** — the chain runs one
release candidate at a time per project (the Active-RC gate), so the clean
rhythm is one-in, one-out. (You *can* stack several at once and the chain will
work them in sequence — but for a first run, one at a time makes it easy to
watch each step.)

A note before you start: the **bugs and priorities below are realistic examples
from a reference run.** Because the agents are nondeterministic, your build may
not have these exact issues — that's fine. The point is to show *how* you feed a
fix or an enhancement back to the chain. Deposit them where shown; if your build
already does the right thing, the chain will handle it gracefully.

### 1. Bootstrap — v0.0.1
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/v0.0.1-bootstrap.md
```
Sets up the project skeleton. First release.

### 2. Screen and movement — v0.1.0
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/v0.1.0-screen-and-movement.md
```
The maze and the player appear; you can move Chomp-Man around. Watch the full
RC lifecycle for the first time here.

### 3. BUG — movement requires a held key
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/BUG-0001-movement-requires-held-key.md
```
Now that movement exists, here's a movement bug (the character only steps on a
fresh keypress instead of moving while a key is held). Watch the **patch lane**:
the bug is picked up, fixed, and shipped as a patch release. This is how you
report a defect — write it up, drop it with `intake.sh` (the `BUG-` prefix
routes it to `bugs/`).

### 4. PRIORITY — scalable 16:9 HD display
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/PRIORITY-0001-scalable-16x9-hd-display.md
```
An **enhancement** (not a bug): make the display scale to a 16:9 HD window. This
shows how you prioritize an improvement in — same `intake.sh`, the `PRIORITY-`
prefix routes it to the priority lane.

### 5. Dots and scoring — v0.2.0
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/v0.2.0-dots-and-scoring.md
```
Now there are dots to eat and a score.

### 6. PRIORITY — sound effects
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/PRIORITY-0002-sound-effects.md
```
With eating and scoring in place, add sound. Another enhancement through the
priority lane.

### 7. Dragons — v0.3.0
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/v0.3.0-dragons.md
```
The enemies (dragons) arrive and chase Chomp-Man.

### 8. Power pellets — v0.4.0
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/v0.4.0-power-pellets.md
```
Eat a power pellet and the dragons become edible for a while.

### 9. BUG — no color change during the power-pellet window
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/BUG-0002-no-color-change-power-pellet.md
```
Now that power pellets exist, here's a bug against that feature: Chomp-Man's
sprite gives no visual cue that he's in the powered-up (dragon-eating) state.
A fix through the patch lane, reported against a feature that now exists.

### 10. PRIORITY — extra life for every 2 dragons eaten
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man \
  --file demos/chomp-man-demo/intake/PRIORITY-0003-extra-life-per-two-dragons.md
```
An enhancement that only makes sense once you can eat dragons: reward it with an
extra life per two eaten.

### 11–14. The rest of the features
<!-- doc-lint: skip — scripts/ is a relative path requiring $KANBAN_ROOT as cwd; harness runs from an ephemeral tempdir where scripts/ does not exist -->
```bash
scripts/intake.sh --project pgai-chomp-man --file demos/chomp-man-demo/intake/v0.5.0-fruit-bonus.md
scripts/intake.sh --project pgai-chomp-man --file demos/chomp-man-demo/intake/v0.6.0-chompman-dragon-sprites.md
scripts/intake.sh --project pgai-chomp-man --file demos/chomp-man-demo/intake/v0.7.0-chompman-warp-tunnels.md
scripts/intake.sh --project pgai-chomp-man --file demos/chomp-man-demo/intake/v0.8.0-chompman-dragon-personalities.md
```
Fruit bonuses, nicer sprites, warp tunnels at the maze edges, and distinct
dragon personalities — the finishing touches.

---

## What you just learned

- The **release workflow** end-to-end: requirement → PM → CODER (on an
  `ai_rc/...` branch) → TESTER → CM ships a tagged release into your local repo.
- **Three intake types, one command:** requirements (`v*`), bugs (`BUG-*`), and
  priorities (`PRIORITY-*`) are all deposited with `intake.sh` — the filename
  prefix routes each to the right place.
- **The real development rhythm:** build a feature, fix bugs that surface against
  it, fold in enhancements, build the next feature — bugs and priorities ride
  the patch lane between feature releases.
- **`branch_prefix = ai_`** isolates the chain's branches and tags so they never
  touch a human `main`.
- **`push_to_remote = false`** keeps everything local — real tags, no remote.

Inspect any item with `scripts/show.sh --project pgai-chomp-man --key <KEY>`
(e.g. `--key BUG-0001` or `--key v0.4.0`), and watch overall progress on the
dashboard or with `scripts/kanban-status.sh`.

---

## Walkthroughs

Two step-by-step guides take the demo further. Each says what to run and
what you should see at every step.

- **[One release candidate, end to end](release-rc-walkthrough.md)** —
  follow a single RC from `intake.sh` to its `ai_v` tag, with a check for
  each stage: PM decomposition, the RC branch, CODER's commits, TESTER's
  verification, and CM's squash, tag and release notes.
- **[Your own workflow type](custom-workflow-walkthrough.md)** — write a
  small read-only, report-only workflow plugin on your live install,
  validate it, point `pgai-chomp-man` at it, and watch the pipeline route a
  labelled requirement through it.

When you're done, remove the project (`scripts/remove-project.sh --project
pgai-chomp-man`) and delete `~/pgai-chomp-man-src` — it was entirely local.
