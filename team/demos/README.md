# Demos — four worked examples

These are four complete, runnable examples that show how the kanban drives real
work end-to-end. You run them yourself, entirely on your own machine — nothing
here auto-runs, nothing pushes to any remote, nothing is seeded for you. You
create the project, you deposit the work, you watch the chain build it.

The demos span from a one-goal proof-of-life to full workflow tours:

- **`helloworld-demo/`** — **start here if you're in a hurry.** The fastest
  possible proof the pipeline works: drop in a one-goal requirements doc
  ([team/demos/helloworld-demo/README.md](helloworld-demo/README.md)), let the
  chain run, then find a tagged `v0.1.0` and a `hello.py` that prints exactly
  `Hello, World!` in your local repo. Same `release` workflow as Chomp-Man, but
  reduced to the smallest imaginable Python program.
- **`chomp-man-demo/`** — the **release** workflow. Builds a small arcade game
  (a Pac-Man-style "Chomp-Man") feature by feature, with bugs and enhancements
  dropped in between, each shipping a tagged release into a local git repo.
- **`three-bears-demo/`** — the **document** workflow. Writes a children's
  bedtime story, evolving it across several revisions, each publishing a
  document artifact.
- **`testing-only-demo/`** — the **testing-only** workflow. Audits something
  that already shipped: a read-only verification of your Chomp-Man run's
  latest tag, producing a report instead of a release. Requires a completed
  `chomp-man-demo/` first (it needs a shipped tag to point at).

The hello-world, Chomp-Man and testing-only demos run their tests with pytest
(`python3 -m pip install 'pytest>=7'`); each of those READMEs gives the full
install step. Every demo has a step that fills in its project README, so the
run leaves no placeholder for OVERWATCH to report.

## Which to run first

Start with **`helloworld-demo/`**. It's the smallest proof-of-life: one goal,
one unit test, one tagged release — the whole `release` workflow reduced to its
smallest correct example, so you see the chain wake, decompose, build, verify,
and tag without any surrounding complexity. Then do **`three-bears-demo/`** for
the **document** workflow — no git repo to set up, no code to build, the fastest
way to see the chain evolve a document across revisions. Then **`chomp-man-demo/`**
for the full release lifecycle (RC branches, tests, tagged releases) and to see
bugs and priorities flow through the patch lane. Finish with **`testing-only-demo/`**
— it audits the tag your Chomp-Man run just shipped, which closes the loop: you
will have watched the system build software, write prose, and then verify its
own earlier output. If the audit finds a genuine defect, it files a bug back
onto the Chomp-Man lane — and whether Chomp-Man acts on it autonomously is
governed by that project's own configuration. That last chapter is the suite
behaving as a system, and it is worth letting run.

## Everything is local and safe

All four demos run without touching any remote — the chain produces real
commits, real tags, real reports, and real artifacts, but never pushes
(**`push_to_remote = false`** on the build lanes; the testing-only demo goes
further and never writes to the target repository at all — its worktree is
read-only and detached, and its report attests the target tree is
byte-identical before and after). You can delete the demo projects and their
scratch repos afterward with no trace. You are in control of every step; the
chain only acts on what you deposit.

## How you drive the system (the operator commands)

You use the same operator commands for the demos that you'd use for real work:

- **`create-project.sh`** — register a new project
- **`intake.sh`** — deposit a requirement, bug, or priority (routed by filename)
- the **dashboard** (or `kanban-status.sh`) — watch the chain work
- **`show.sh`** — inspect any item
- **`close.sh`** — close a completed intake item

Each demo's `README.md` gives the exact commands, in order, with notes on what to
watch at each step.

## A note on the bugs and priorities

The bugs and enhancements in the Chomp-Man demo are realistic examples drawn from
an actual run. Because the agents are nondeterministic, **your build may or may
not have the exact issues the bug files describe** — that's expected. The point
of including them is to teach the *reactive loop*: when you play the game and
notice something wrong (or think of an enhancement), this is how you write it up
and feed it back to the chain. Treat them as "here's how you'd handle it," not
"this will definitely happen." The same applies to the testing-only demo's
audit: its findings depend on what your particular Chomp-Man build actually
shipped — a clean report and a report with filings are both correct outcomes.
