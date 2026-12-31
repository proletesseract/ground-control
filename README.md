# Ground Control

[proletesseract.github.io/ground-control](https://proletesseract.github.io/ground-control/)

**Agents do the work. You make the calls.**

A gated engineering pipeline for coding agents, built on Claude Code.
Autonomous within each stage, with a human at every transition: agents
plan, test, build and review on their own, then stop at each gate for
the decisions that need your judgement and taste. Nothing moves forward
until you close the gate.
Every stage runs in a container that sees only what is mounted, and every
state transition is a keystroke you type in a terminal.

**The conversation is the engine; Ground Control is the flight recorder.**

## Why this exists

**Nobody writes the perfect brief.** Real software is never one-shot:
the decisions that matter turn up along the way. You shouldn't have to
sit in every turn of a chat to make them, either. Ground Control keeps
you in the loop where it matters, and spends your attention only at the
gates.

There are two common ways to work with coding agents, and each fails in
its own way:

- **One long chat.** You are in every turn. The first idea gets built
  because no alternative ever existed; fixes get patched on patches
  because nobody stepped back; rules fall out of context as the session
  grows; and the reasoning, with the abandoned attempts, is lost when the
  session ends.
- **One-shot build.** An agent builds the whole thing from one brief,
  which has to be perfect, with every detail decided up front. The
  decisions nobody foresaw get guessed, and the result is found to be
  off target at the end, when the whole run starts again.

Ground Control sits between them:

- **Course-correct early.** The plan is checked before any code exists,
  and so is every stage after it. A wrong turn is caught at the next
  gate, before anything is built on top of it.
- **Taste stays yours.** Production software has house rules and nuance
  that an agent cannot guess. The gates are where you apply them.
- **Bounded cost.** Critique loops run on a budget set by the task's
  bar, and the gate settles what is left.
- **You stay the engineer.** You see the options, the trade-offs and the
  dropped paths, so you keep learning the system you are responsible
  for.

Three rules carry it:

- **Options before code.** No product code is written until a plan
  comparing at least two approaches, or a written reason why there is
  only one, has been approved at a gate.
- **Walls, not willpower.** A stage's container sees only what is
  mounted. The code stays read-only until the gate that allows writing
  has been stamped.
- **Nothing is lost.** Findings, dropped options, your words at each
  gate and the code at each checkpoint are committed to a private
  record.

## Quickstart

Three steps from nothing to your first stage session. Setup itself is
one Claude Code session, `/gc-setup`, plus one extra terminal near the
end.

**Platforms.** The commands are bash. Ground Control runs on Linux, on
macOS, and on Windows only inside WSL2; there is no native Windows path.
Docker Desktop is the stated requirement (native Linux Docker and colima
are not supported yet; see `docker/README.md`). The fresh-clone run on
record is on WSL2.

1. **Prerequisites.** `/gc-setup` checks all of these again, but it
   needs the first and last ones to start at all.

   | Need | How to check | How to install | Why |
   |---|---|---|---|
   | Python 3.11+ | `python3 -V` | your OS package manager, or python.org; macOS's bundled `/usr/bin/python3` is too old | `gc` and its hooks are Python |
   | PyYAML | `python3 -c "import yaml"` | Debian/Ubuntu: `sudo apt install python3-yaml`; elsewhere `python3 -m pip install pyyaml` (if pip says `externally-managed-environment`, use a venv with a 3.11+ Python) | without it the hooks crash on import and guard nothing |
   | git, with an identity | `git config user.name` and `git config user.email` | your OS package manager; then `git config --global user.name …` and `user.email …` | `gc` commits your setup and every gate into the instance |
   | Docker Desktop, running | `docker info` | [docker.com](https://www.docker.com/products/docker-desktop/); on Windows, with WSL2 integration on for your distro | every stage runs in a container |
   | Claude Code | `claude --version` | [Claude Code](https://docs.claude.com/en/docs/claude-code) | runs `/gc-setup` on your machine, and every stage inside its container |

   The guided setup is tested end to end with Claude Code in a terminal
   (the `claude` CLI, not the desktop app or an IDE extension), on a
   Claude subscription. API keys, Bedrock and a gateway are set up by hand; see
   [Launching a session](#launching-a-session-auth-modes). Stages can
   also run on OpenAI's Codex CLI; see "Running a stage on Codex CLI"
   below.

2. **Make your instance from the template, then clone it** (on WSL2,
   in your Linux home, not under `/mnt/c`). On GitHub, open
   [the template](https://github.com/proletesseract/ground-control) and
   choose **Use this template → Create a new repository**. Make it
   **private**: it will hold your rules, projects and task records.
   ```bash
   git clone <your-new-repo-url> gc-<name>
   cd gc-<name>
   ```
   Your instance starts as one commit holding the template's latest
   release, and shares no history with the template. `gc update` brings
   later releases in without connecting the two; see
   [Template and instances](#template-and-instances). Your repo is the
   instance's `origin`; there is no other remote to set up.

3. **Start Claude Code in the clone, running `/gc-setup`:**
   ```bash
   claude '/gc-setup'
   ```
   **If it asks you to log in, do:** setup starts as soon as you are
   in. Setup runs on your own Claude login; the containers get a token
   of their own later.

   It walks you through the rest and explains each step as it goes: it
   runs the safe steps itself after you say yes, and gives you the others
   as `!` lines to run in the same session, one at a time. At the end
   it gives you one command for a separate terminal, `gc launch`: it
   opens your first stage, and on that first launch it mints the token
   your containers run on (they never use your host login), so the
   token never passes through a Claude session.

   Choose the trial if you just want to see it work: a throwaway work
   repo and a one-page website whose subject and look you decide,
   shipped ready-made in `trials/one-page-site/` and installed by one
   command, `gc trial`. Run on an instance
   that is already set up, `/gc-setup` offers a health check instead,
   or adds a domain, a project or a task.

When a stage is ready, you close its gate from a terminal with
`gc round close`; see [Task lifecycle](#task-lifecycle) and
[Commands](#commands).

### What `/gc-setup` does

For reference, if you want to see the steps or do them by hand. Run them
from the clone's root, in one shell.

1. **`gc` on PATH.** `gc` runs the first `python3` on your PATH:
   ```bash
   mkdir -p ~/.local/bin && ln -s "$PWD/bin/gc" ~/.local/bin/gc
   type gc                    # must be this clone's bin/gc
   ```
   If `gc` already resolves to another instance's `bin/gc`, leave it:
   `gc` finds its instance from the directory you run it in, so one link
   serves them all. Under oh-my-zsh, the git plugin aliases `gc` to
   `git commit`, and the alias wins over PATH; add this to your
   `~/.zshrc`, after the plugin line:
   ```bash
   unalias gc 2>/dev/null
   ```
2. **The container image.** Nothing to do: the first `gc launch` builds
   `ground-control:latest` if this machine has none (a few minutes,
   once). To build it ahead of time:
   ```bash
   docker build -t ground-control:latest docker/
   ```
3. **Launch mode.** Copy the mode's settings (its models, stage by
   stage) and make it this instance's default. `/gc-setup` sets up
   `subscription`, the one mode tested end to end:
   ```bash
   cp -n .claude/settings.subscription.json.example .claude/settings.subscription.json
   echo '{"launchMode": "subscription"}' > .gc/settings.json
   ```
   With neither file a launch still works, on the built-in default
   `subscription`, but it pins no models: every stage runs on Claude
   Code's own default. An API key, Bedrock and a gateway are set up
   by hand; see
   [Launching a session](#launching-a-session-auth-modes).
4. **For the trial, steps 4 to 6 are one command.** It makes a
   throwaway work repo (`~/gc-trial`), the `trial` domain, the `demo`
   project and the task `hello` from the committed files in
   `trials/one-page-site/`:
   ```bash
   gc trial
   ```
   For real work: a work repo is any git repo outside the instance with
   at least one commit (it needs no remote), and then steps 5 and 6.
5. **A domain and a project.** Their files are governance, which an
   agent cannot write, so an agent drafts them into a staging directory
   (`/gc-setup` does it, or later `/gc-new-domain` and `/gc-new-project`)
   and you create them with `gc create`. It is two commands by design:
   the first shows the exact bytes and a hash and writes nothing; in a
   terminal it then asks `y`, and anywhere else (a `!` line) it prints
   the confirm command:
   ```bash
   gc create <domain> --from <staging directory>
   gc create <domain> --from <staging directory> --confirm <hash>
   ```
   and the same for `<domain>/<project>`.
6. **A task:**
   ```bash
   gc new <project> <slug>
   ```
7. **Its first stage**, in a terminal of its own (`gc launch` refuses a
   `!` line in a Claude session: it opens an interactive session):
   ```bash
   gc launch hello plan
   ```
   Containers never use your host login. On the first launch in a
   domain with no token, it offers to mint one: it runs `claude
   setup-token`, asks you to paste the token it printed (hidden as you
   type), and stores it as `CLAUDE_CODE_OAUTH_TOKEN` in the domain's
   `.env`, which git ignores. `gc token <domain>` does the same on its
   own, e.g. to replace a token. Then the session opens, already
   running `/gc-plan hello`.

Optional, afterwards: a fine-grained read-only GitHub token (`GH_TOKEN`
in the same `.env`; see `docker/README.md`); the
[global safety hook](#global-safety-hook-install-once-per-machine); and
`instance.md` at the root: notes on how you work (how you phrase
requests, what you want from a session), which every Claude Code
session reads through `CLAUDE.md`. It ships blank; see
[The hierarchy](#the-hierarchy).

## Template and instances

This repo is the **template** — the domain-agnostic engine (constitution,
skills, `gc` CLI, hooks). It never contains work content: `domains/` is empty
here by design.

Real work happens in **instances**, stamped from this template. Naming
convention: **`gc-<domain>`** — e.g. `gc-work` (work), `gc-home`
(personal). Short, sorts together, and leaves room for per-person stamps
later (`gc-<domain>-<user>`) if a team ever shares a domain instance.

The [Quickstart](#quickstart) stamps one. An instance holds your `domains/`
content (rules, projects, playbooks, tasks) and pushes to a private remote
wherever that content is allowed to live.
Optionally, after stamping, add the instance root to
`~/.claude/gc-instances` so the global safety hook enforces its policies
machine-wide. The first
`gc status` records the migration level for you (a fresh instance has
nothing to migrate); from then on `gc update` keeps layout and engine in
step.
**Updates.** `gc update` installs the newest release (a `vX.Y.Z` tag) of
the major version you run, in three steps:

1. **Fetch.** It fetches the release from the template by URL. The
   instance keeps no remote and no branch for it, and no template commit
   ever becomes part of your history.
2. **Review.** It makes one local commit holding the release's files, on
   top of the release you last installed, and merges that into your
   working tree WITHOUT committing. `git diff --cached` shows what the
   release changes.
3. **Finish or abort.** `gc update --finish` commits the update and runs
   any pending migrations. Plain `git commit` followed by `gc update`
   does the same. `gc update --abort` (or `git merge --abort`) puts
   everything back.

Keep a finished update's merge as a merge: do not rebase across it (a
`git pull` set to rebase does). A rebase flattens it, the next update can no
longer see which release you have, and it offers one over the wrong base.

Your domains (`domains/<name>/`) never conflict, because the only file
the template ships under `domains/` is its `README.md`. An engine file
you have edited can conflict, and so can that README if you edit it; you
resolve the conflict before you finish. A new major release is never
installed by a routine update: you ask for it with `gc update --major`.
Releases come from the public template unless `.gc/settings.json` sets
`"releaseSource"` to a fork or a mirror. If gc cannot tell which release
your instance came from, it changes nothing and asks you to name it with
`gc update --base <tag>`. When unsure, name an older release: an older
base shows more of the engine as changed and asks you to review it, while
a newer one silently drops changes you never received. Engine
improvements harvested in an instance flow back: proposal commits touching
engine files are tagged `upstreamable` and cherry-pick cleanly onto a
template PR.

## The hierarchy

```
constitution (CLAUDE.md)      the process, domain-agnostic, rarely changes
├── instance file (instance.md)
│   imported by CLAUDE.md: how you, the operator, work across every
│   domain; the template ships it blank, yours to fill in or leave
└── domain (domains/<name>/domain.md + policy.yaml)
    cross-cutting rules for a sphere of work (safety rules, conventions);
    policy.yaml is enforced by hooks in host sessions (see Global safety
    hook); inside a container the mounts are the wall
    └── project (projects/<name>/project.md + playbooks/)
        repo map, build/test commands, domain truths; playbooks hold
        accumulated per-stage process lessons, harvested at retros
        └── task (tasks/<slug>/)
            state.yaml · brief.md · shared/ · stages/
```

Inside a task:

```
tasks/<slug>/
  state.yaml                          gc-managed; gate stamps live here
  brief.md                            the seed input
  shared/                             WRITABLE by the session
    facts.md · decisions.md
    proposals/ · backlog-candidates/
    inbox/ · outbox/                  git-ignored working material
  stages/01-plan.md                   the promoted contract (read-only):
                                        the approved round's handoff.md
  stages/01-plan/rounds/r1/           WRITABLE only while it is the
    round.md · handoff.md · gate.md     current round
    critique-<lens>.md
    amendment-<slug>.md                 proposed changes to the contract,
                                        frozen with the round that made them
```

Those two directories are the entire write surface of a contained session.
Everything else in the instance — other tasks, other stages, previous
rounds, promoted contracts, governance files, and any path that does not
exist yet — is read-only because the instance is, not because a rule
remembered to name it.

A session never picks a domain from a menu — the task determines project,
project determines domain, and the load chain follows. You can't load the
wrong rules by forgetting.

## Task lifecycle

One workflow. How big a task is gets decided at the plan gate, once the
work is understood — not when the task is created:

```
plan → spike (optional) → build → review → closed
patch → closed (gc done)                            (gc new --patch)
```

- **Plan** — frame the problem, recon, genuinely-distinct options,
  critique → a complete build plan plus the assumptions it still needs
  tested. At the gate the operator picks the route: `build` (skip the
  spike), `spike`, or `decompose` (the work becomes backlog items under
  an epic and the task closes). Options-before-code never compresses.
- **Spike** — test the plan's assumptions with prototypes in temp, then
  rewrite the plan as the build contract. Approving it unlocks
  product-code writes (as does `--route build`, which skips it).
- **Build** — implement per the plan; internal build/test/critique loop.
  Work too big for one session is planned as slices: one build round
  each, closed with `--verdict next` until the last is approved.
- **Review** — step-back re-derivation (fresh session = fresh eyes), collapse
  proposals, contract check, and the retro that feeds playbooks — while the
  operator tries the build out. Code and try-out findings go back to build
  as one brief (`gc reopen build`), looping until both are dry.
- **Patch** — an informal contained session (`gc launch <task> patch`,
  `/gc-patch`): clone writable, no rounds, gates or mandatory critique; each
  session keeps its entry in `shared/patch-log.md` current as it works, and
  a `/handover` from one lands in `shared/handovers/`. Runs on a patch task (an
  ad-hoc fix) or on any closed task (PR review / CI fixes after review),
  never at a live stage. A patched closed task reads `closed · patched`.

Tasks created before this workflow keep the stage order they were created
with (`scoping → design → build → review`, run by `/gc-scoping` and
`/gc-design`, or `plan → build → review`) and close as before.

Each stage: fresh session, launched with a `/gc-*` skill, bound to the stage.
To restart a contained session mid-round (a `.env` change, a new reference)
without losing its context, use `gc launch <task> <stage> --resume`. It forks
the round's latest session into a new container, and the launcher prints this
exact line when a container exits. Don't launch and then `/resume` inside the
container: the fresh, empty session stays bound and gets recorded as the
next round's witness. Claude's own exit hint, `claude --resume <id>`, runs on
the host, where the transcript isn't. A plain relaunch while the round
already has a session refuses and offers `--resume` or `--new`.
Inside a stage, work happens in **rounds**:

```
brief → work → round.md → CRITIQUE LOOP → gate.md (live gate log) → verdict
                                             │
                          changes agreed? →  edit handoff.md in place …
                                             │
                              ┌──────────────┴──────────────────────────────────────┐
                   rework: co-written brief · next: the next planned slice   approve: handoff.md
                   opens round N+1                                           promoted whole as
                                                                             stage doc, gate
                                                                             stamps
```

A round is a DIRECTORY, `rounds/rN/`, holding exactly these kinds of
file: `round.md`, `handoff.md`, `gate.md`, `critique-<lens>.md`,
`amendment-<slug>.md`, `tour.md`, and `v<K>.md` on rounds that predate
`handoff.md`. Creating the gate doc freezes `round.md`; the gate log captures the
conversation verbatim (even a bare "approved"). `handoff.md` is the
contract — `## Handoff` first, then the stage's contract sections — drafted
before the gate, revised in place through it, promoted whole at approval.
`round.md` is the record, written once. The next stage reads one clean
contract, never reconstructs it across files.

Frozen history is physical rather than policed: only the current round's
directory is writable, and the `rounds/` parent above it is not — so an
earlier round cannot be rewritten, extended, deleted or renamed, and a new
round cannot be opened from inside a session at all.

All three verdicts run through `gc round close` — YOUR keystroke — which commits
the ground-control artifacts and (in build) a work-repo code checkpoint, in
lockstep, before anything proceeds. A checkpoint is **preservation, not
endorsement**: round 3's code survives even when round 4 replaces it.

Going backwards is first-class: `gc reopen <stage>` re-opens an earlier stage
with everything learned since (facts ledger updated, handoff explaining what
changed). Grep stage docs for a refuted fact ID to get the re-planning agenda
for free.

## Key rules and their why

| Rule | Why |
|---|---|
| Options before code (≥2 distinct designs, or a written "single obvious fix, because X") — artifact SHAPE lint-enforced at gate close | The first idea usually works and is rarely best. The escape hatch keeps small fixes honest without ceremony theatre. Lints check structure, not rigor — the operator's gate reading is the rigor check. |
| Critique before close: fresh-context critics attack every round doc within a pass budget set by the bar (ship 1 / solid 2 / hardened until dry); author responds adopt-or-rebut in writing — section presence lint-enforced | Self-review from inside the authoring context inherits its blind spots; "I believe I'm done" is a trigger, not a conclusion. The lint enforces the paperwork exists; the constitution + the operator's gate reading enforce that it's real. |
| Safety rules also live in a GLOBAL user-level hook | Bypassing GC ceremony must never bypass the org-safety net. The guards fire in every host Claude Code session on the machine. Inside a container the wall is the mount set instead: `policy.yaml` is not read there. |
| Facts live once, in `shared/facts.md`; stage docs cite IDs | Copied facts desync. One ledger, revised in place, means every stage reads the same truth — and refuted facts are greppable. |
| Rounds are immutable once frozen | The reasoning trail is the point. History that can be quietly rewritten isn't history. |
| Gates/stamps are human keystrokes (`gc approve`, `gc round close`) | If the model could stamp gates, a sufficiently convinced model would. The physical act of approval belongs to a person. |
| Agents never run git in work repos | Public history is curated by you. `gc` makes mechanical checkpoints; you press every button that matters. |
| Governance files are propose-only | These files shape every future session — an unreviewed edit is the model rewriting its own instructions. Proposals make learning cheap and applying deliberate. |
| Loud override, not no override (`gc override --reason`) | Rules you can never break get worked around invisibly. Overrides are logged and the retro must examine them. |
| Deny-by-default zones: writes only in instance/work-repos/temp; bound reads limited to declared references (on the host the structured tools only — Bash reads are unmediated; in a contained session, where stage work runs, the mounts close that gap) | Sessions launched from an instance see nothing implicitly. Declared references (with an `is` + `use_when` per entry) beat an everything-map: less wandering, and the declaration doubles as the container's mount list. |
| `gh` is read-only (list/view/search/diff/GET) | GitHub mutations are outward-facing and the operator's alone. In contained mode a read-only fine-grained PAT enforces this server-side; the hook keeps desktop sessions to the same contract. |
| One workflow for everything; ceremony scales down, never off | Small fixes are where "I know how to fix this" is most tempting — and exactly where options-before-code earns its keep. |

## Git strategy

**Work repos** (your product code): agents never commit. `gc round close`
makes local checkpoint commits (`wip: [TASK] build rN`) on the task branch.
At PR time you push the chain as-is — reviewers and handovers see everything —
and squash-merge keeps main clean. `gc archive-tag` preserves the chain before
any tidying.

**This repo**: commits are mechanical and meaningful — round freeze, gate
approval, proposal apply. `git log` on a task's files reads as the story of
the pipeline.

## Commands

| Command | What |
|---|---|
| `gc new <project> <slug> [--patch] [--bar <bar>] [--scope <subdir>] [--branch <name>]` | Scaffold task at plan (`--patch`: a round-less patch task), clone the project's `work_repo:` per task (beside the source, or under `.gc/settings.json` `cloneHome`), cut the branch in the clone from the remote's default branch, or from project.md's `base_branch:` (default `gc/<slug>`; the prefix is `.gc/settings.json` `branchPrefix`). A `--branch` that already exists on the remote (a PR's) is fetched and continued instead |
| `gc push <task>` | Push the task branch to the project's declared `push_home:` (also runs at every round close) |
| `gc refresh <task> [--merge]` | Fetch the base branch (origin's default, or `base_branch:`) into the task clone and show the drift; `--merge` merges it into the task branch (clean clone only) |
| `gc add-reference <task> <path>` | Grant a read-only reference repo, task-scoped |
| `gc launch <task> <stage> [--resume [<id>] \| --new] [--mode <mode>] [--cli claude\|codex] [--dry-run]` | Start the contained session for a stage (host only). `gc launch <task> patch` starts a patch session (patch or closed tasks only) |
| `gc bind <task> <stage>` | Bind current session to a stage (skills do this) |
| `gc round close <task> --verdict approve\|rework\|next [--note "…"] [--route build\|spike\|decompose] [--bar <bar>]` | THE transition: checkpoint + freeze + stamp or new round. `next` (build only) closes one build slice: approve's lint, a new build round, no gate stamp. `--route` is required when approving the plan gate (not on older tasks, which approve as before); `--bar` sets the bar at any close |
| `gc approve <stage> <task>` | Shorthand approve close (not at a plan gate that needs a route) |
| `gc reopen <stage> <task>` | Go back a stage, preserving everything |
| `gc override <gate> <task> --reason "…"` | Emergency bypass, loudly logged |
| `gc apply-proposal <name>` | Apply a governance proposal (yours alone; verified against its promote-time commit, `--edited` for a deliberate later edit) |
| `gc status [--all] [--epic <id>]` | Where things stand; pending proposals; stale tasks. Closed tasks are hidden unless `--all`. `--epic` rolls up one epic's backlog members |
| `gc lint <task>` | Read-only, agent-runnable: the approve-time artifact lint on the open round. Run it before creating `gate.md`, which the hook refuses over a doc that fails it |
| `gc trial [<name>] [--work-repo <path>] [--domain <d>] [--project <p>] [--task <t>]` | Install a shipped trial from `trials/` (default `one-page-site`) in one go: a throwaway work repo, a domain, a project and the first task with its brief, at bar `ship`. No confirm step, because the files are committed template content; refuses if they were edited, or if a name is taken |
| `gc token <domain> [--no-mint] [--replace]` | Mint a container token (`claude setup-token`) and store it in the domain's `.env`, hidden as you paste it. Runs only in a terminal of its own: as a `!` line in a Claude session it refuses before minting, so the token never lands in a transcript. `--no-mint` stores one you minted already; `--replace` swaps an existing one |
| `gc create <domain>[/<project>] --from <dir> [--confirm <hash>]` | Create a domain or project from the files `/gc-new-domain` or `/gc-new-project` drafted: shows the exact bytes + hash, writes only on your confirmation, and commits exactly those files. Refuses an existing target or any file outside its fixed list |
| `gc promote <task> <name>\|--epic [--project <p>] [--confirm <hash>]` | Publish a task's backlog candidate or proposal; without `--confirm` it only shows the bytes + hash. `--epic` publishes every unpublished epic member under one hash; a set that changed since the show publishes nothing. `--project` files a candidate in another project of this instance. Any `--project` takes `<project>` or `<domain>/<project>` |
| `gc backlog add\|supersede <name> --project <p> [--by <new>]` | Create a backlog item, or retire one into the item that replaces it |
| `gc commit <task> -m "…"` | Commit a patch session's code: the task clone(s) on the task branch with your message, nothing else. Run it per change; `gc push` follows. Patch or closed tasks only |
| `gc record <task>` | Commit a patch task's record (patch log, `shared/`) into the instance with a gc-written message; never touches a work repo. Ends the session's bindings — run it once, at the end |
| `gc done <task>` | Close a patch task (`outcome: patched`); refuses a dirty clone. It stays patchable |
| `gc archive-tag <task>` | Tag checkpoint chain before branch tidying |
| `gc ui [--port N] [--no-browser]` | Open the backlog UI over this instance in your browser (host only) |
| `gc remote [--demo] [--port N] [--host NAME:PORT] [--forget-devices]` | Serve the phone remote to your paired phone over Tailscale: answer waiting sessions from the phone (host only; `--demo` for fake replies — `remote/README.md`) |
| `gc codex-login [--mint \| --from-host [path] \| --status] [--replace] [--share-host-login]` | Give the container its OWN ChatGPT login for Codex launches of a `[gc] auth = "chatgpt"` mode: `--mint` signs in on the host into the instance's private `.gc/codex-home` and copies it into the `gc-codex-config` volume; no flag runs the device-code flow in a container; `--from-host <path>` copies an explicit file. Refuses while the volume already holds a grant unless `--replace` (a login started in a populated home revokes that grant). `--status` shows what the volume holds (host only) |
| `gc update [--finish \| --abort] [--major] [--base <tag>]` | Install the newest release of your major into the working tree, NOT committed; `--finish` commits it and runs pending migrations, `--abort` restores the tree |
| `gc help` | Context-aware "where am I, what can I do" |
| `gc witness <session-id> "<question>"` | Ask the previous round's session (later turns pass the id the last turn returned); runs INSIDE a session, not a keystroke |

Skills: `/gc-plan` `/gc-spike` `/gc-build` `/gc-review` · `/gc-scoping`
`/gc-design` (tasks created before the spike stage) · `/gc-patch` (patch
sessions) · `/gc-setup` (first-time setup) · `/gc-new-domain` `/gc-new-project` `/gc-new-task`
(guided setup interviews) · `/gc-help` · `/handover` (a paste-ready prompt for a
fresh session: a host session writes it to `handovers/`, a patch session
to the task's `shared/handovers/`) · `/afk` (marks in the task's event log
that you have stepped away; see `docs/event-log.md`)

Event log: every contained Claude session writes what was said and done,
with times and tokens, to the task's git-ignored `events/` folder.
`bin/gc-event-report <task>` prints its per-prompt numbers. The format, the
limits and the storage modes are in `docs/event-log.md`.

Backlog UI: `gc ui` launches the browser UI over the backlog folders;
`ui/README.md` documents it.

Role roster (`.claude/agents/`): `researcher` · `explorer` · `implementer` ·
`tester` · `critic` · `triage`. Skills reference roles, never models. The
agent files are ENGINE files and carry the default tiers: implementer + critic
on Opus, triage on Haiku, the rest Sonnet. Stage orchestrators run the launch
mode's model. To retune an instance, don't edit the role files, which
would merge-conflict on every `gc update`. Set the tier in the mode file's
`gcAgents` instead (see "Per-stage settings and roster tiers" below).

## Origin

Designed 2026-07-18 from a voice braindump + workshop session.

## Global safety hook (install once per machine)

`bin/gc-safety-global` enforces every instance's `domains/*/policy.yaml`
(never-touch paths, never-mutate patterns) in EVERY Claude Code session on
the machine — not just GC sessions — so bypassing GC ceremony never
bypasses the safety net. Install:

1. `cp bin/gc-safety-global ~/.claude/hooks/gc-safety-global.py`
2. List your instance root(s), one per line, in `~/.claude/gc-instances`
3. Register in `~/.claude/settings.json` under `hooks.PreToolUse` (matcher
   `.*`): `{"type": "command", "command": "~/.claude/hooks/gc-safety-global.py"}`

The script contains no rules itself — it relays whatever policies your
instances declare, so it is domain-neutral and safe on personal machines.

**Where each guard holds.** In a host session in an instance, the
instance's own hook (`bin/gc-hook`) enforces the policies; this global
hook adds every OTHER host session on the machine. Neither runs the
policy checks inside a container: there the wall is what `gc launch`
mounts. A path that is not mounted cannot be touched at all, but a
never-touch path inside a mounted repo is not blocked, and
`never_mutate_patterns` is not checked. `allowed_aws_profiles` is
different: `gc launch` checks it on the host before any container
starts.

## Compaction warning for host sessions (`bin/gc-ctx-guard`)

A host session — plain `claude` at the instance root — has no rounds to break
its work up, so auto-compaction can arrive unnoticed. `.claude/settings.json`
wires `bin/gc-ctx-guard` to warn you first, in absolute tokens against the
effective window (`autoCompactWindow`, else the model's):

- under ~60k to compact, and again under ~25k, your next prompt is **blocked
  once** with the headroom and your prompt echoed back. Resend to carry on
  (compacting is sometimes the right call), or run `/handover`, or finish the
  stage. Each level fires once per compaction cycle and re-arms afterwards.
- `Stop` and mid-turn tool calls only raise a transcript line + a desktop
  notification; the statusline shows `142k to compact`. Nothing is ever sent
  to the model, and subagents are never paused — they compact on their own.
- Off: `CTX_GUARD=off claude`, or send `guard off` / `guard on` mid-session.
  `CTX_GUARD_NOTIFY=off` keeps the warnings without desktop notifications.

In a container only the statusline runs: every hook command exits on
`/.dockerenv` before python starts — stage sessions hand off through
`handoff.md`, and there is no desktop to notify — but `142k to compact` is
still shown.
For folders that are not GC instances, install the same file user-level:
`cp bin/gc-ctx-guard ~/.claude/hooks/ctx-guard.py` and register it in
`~/.claude/settings.json` for the same events (`… ctx-guard.py prompt`, `stop`,
`tool`, `postcompact`, and `statusLine` → `statusline`). That copy
defers to an instance's own, so a block never fires twice.

## Busy/idle dot on the terminal tab (`bin/gc-tab-status`)

Every session — host and container — keeps its terminal tab titled
`<dot> <session name>`, so a row of tabs shows at a glance which ones want you:

- 🟢 the main agent is working
- 🟠 the main agent has stopped, subagents are still running
- 🔴 everything has stopped, or a permission prompt is waiting — your turn

The name is the session's title (`gc launch` names it `<task>_<STAGE>_r<N>`;
`/rename` overrides; else Claude's own), so ticket numbers stay readable.
The dot never times out or clears on focus. Claude Code's own ◐/✳ title is
switched off (`CLAUDE_CODE_DISABLE_TERMINAL_TITLE` in `.claude/settings.json`'s `env`) so
the two don't fight. Works in any terminal that honours the standard title
sequence — VS Code's needs `terminal.integrated.tabs.title` set to
`${sequence}`, tmux needs `set-titles on`. Off: `GC_TAB_STATUS=off claude`.

## Dropping a file into a contained session (`bin/gc-drop-hint`)

Dragging a file into the terminal pastes its host path, which does not exist
inside the container. When a contained session's prompt names such a path,
the session shows you the host command that copies it into the task's
`shared/inbox/`, for example:

    cp -R '/Users/you/Desktop/shot.png' …/tasks/<task>/shared/inbox/

Paste that into a host terminal. `shared/` is mounted at the same path in the
container, so the agent then reads the file from there. `gc new` and `gc launch`
create `shared/inbox/`; it is git-ignored. The hint only runs in containers.

## A pasted key is refused (`bin/gc-secret-guard`)

Setup has you paste a container token into `gc token`, and it stays in your
clipboard afterwards. If a prompt in a host session contains a Claude
subscription token (`sk-ant-oat…`), an Anthropic API key (`sk-ant-api…`) or
any other `sk-ant-` key, the prompt is blocked before the model sees it. The
message names what it found and never repeats it. Nothing of the prompt is
written to disk, so the key is still good. The text is put back in the input
box: clear it, and copy something else over your clipboard.

Limits: host sessions only, for now. It reads prompts, so a key printed by a
`!` line or a tool is out of its reach. `claude -p` records a prompt in the
transcript before any hook runs, so there the key is blocked from the model
but must be replaced. On a Claude Code too old to know
`suppressOriginalPrompt`, the block notice ends with an "Original prompt:"
line, and that line is in the transcript too: replace the key.

## Re-anchoring after a compaction (`bin/gc-rehydrate`)

A long round auto-compacts, and the summary that replaces the oldest turns
is one the session cannot tell from its own memory. Measured over 36
compactions, the summaries keep the ledger ids and the operator's rulings but
usually drop the witness fork id, the uncommitted files and whatever was
running in the background — and workers almost never re-read anything
afterwards. The summariser's prompt cannot be shaped by a hook, so this
one runs the moment a compaction finishes (`SessionStart`, matcher
`compact`) and appends ground truth read from disk right then, as context
the worker sees beside the summary:

- where the task stands — task, stage, round, bar, gates, the
  witness block — from `state.yaml`;
- the inheritance as paths, in launch-sequence order: the promoted
  predecessor doc (or the brief), the ledgers, the open round's own
  `round.md`, and for a rework or next-slice round the previous round's gate;
- the contract sections of the predecessor doc verbatim (acceptance
  criteria, requirements, decisions, out of scope), clipped with a pointer;
- the round doc's `## Witness consults` verbatim — the fork id lives
  nowhere else — and the ledgers' highest F/D ids;
- each work repo's uncommitted files (a short-form `git status`), read-only;
- one instruction: re-read before the next edit, and treat anything that
  was in flight when compaction fired as unknown until checked.

Silent for every other `SessionStart` source, for a session bound to no
task (a host session has ctx-guard and `/handover`), and on any failure.

## Launching a session (auth modes)

Stage sessions start with `gc launch <task> <stage>`, which runs Claude
inside a container (see the [Quickstart](#quickstart)). Every launch has
an **auth mode**: a name that maps to `.claude/settings.<mode>.json`.
Each mode file carries that mode's provider `env` + `model`;
`settings.local.json` holds shared permissions and loads in every mode.
All of these are machine-local (git-ignored). The repo ships `.example`
templates, never live config or credentials.

A contained launch needs no mode file. Without one, the mode named
`bedrock` runs on Bedrock, and any other name takes the subscription
token from the domain's `.env` (see below). Copy a mode file when you
want its model, per-stage settings, or a gateway or API-key provider.

`bin/gc-launch` starts an *uncontained* Claude session on the host in a
chosen mode. It is a bootstrapping fallback, not the supported way to
run stage work. The `claude login` and API-key steps below are for this
host path; a container never uses the host's login.

Per-instance setup, once:

1. Copy the templates you need and fill in your values:
   ```
   cp .claude/settings.subscription.json.example .claude/settings.subscription.json
   cp .claude/settings.api.json.example          .claude/settings.api.json
   cp .claude/settings.bedrock.json.example      .claude/settings.bedrock.json
   cp .claude/settings.gateway.json.example      .claude/settings.gateway.json
   ```
2. Subscription mode: log Claude Code into your account once — `claude login`.
   API mode: store the key the `apiKeyHelper` reads (see the `.example`), e.g.
   `security add-generic-password -U -a "$USER" -s claude-code-api-key -w`.
3. Optional — set this instance's default mode:
   ```
   cp .gc/settings.json.example .gc/settings.json   # then edit "launchMode"
   ```

Then:

```
./bin/gc-launch                 # resolved default mode
./bin/gc-launch --mode bedrock  # any mode by name; extra args pass to claude
```

Mode resolution, highest priority first: `--mode` flag → `GC_AUTH_MODE` env →
`.gc/settings.json` `launchMode` → built-in default `subscription`.

The same file takes an optional `"cli"` (`claude` or `codex`): which agent
CLI this instance's contained sessions run on, below the `gc launch --cli`
flag and `GC_AGENT_CLI` (see "Running a stage on Codex CLI").

It also takes an optional `"cloneHome"`: the directory `gc new`
provisions per-task clones under (`<cloneHome>/<source>-<slug>`). Absent, a
clone lands beside its source repo. `~` expands, a relative path resolves
against the instance root, the directory is created on demand, and it must
lie outside the instance (a writable clone under the read-only instance
mount is refused). Tasks already created keep the path their state.yaml
records.

And an optional `"branchPrefix"`: what `gc new` puts before the task slug
to name a task's branch when none is given. Absent, it is `gc/` (so a task
`ACME-123-fix` gets the branch `gc/ACME-123-fix`); `""` means no prefix,
the bare slug. A branch named on the command line, or in a backlog item's
`branch:`, still wins.

And an optional `"eventLogStorage"` (`"local"`, `"encrypted"` or
`"plain"`) with `"eventLogRecipient"` (an `age` public key): where a task's
event log is kept. Absent, it stays local only; naming a recipient turns
on an encrypted backup that each launch commits. Every launch says in one
line which mode is active. Setup and the decrypt command are in
`docs/event-log.md`.

And an optional `"codexUsageGuard"` (`{"script": …, "home": …}`, both
host paths): the usage guard a Codex launch mounts into the container (see
"Running a stage on Codex CLI"). Its twin, `"claudeUsageGuard"`, does the
same for a Claude launch in a subscription mode; a Bedrock, gateway or
API-key launch is not wired, and says so. Set neither key yet: the guard
trusts the state directory a container writes, which today lets a wired
container reach the host (see the warning in `docker/README.md`). Either
is a cooperative stop that needs the host's guard to have refreshed once
since launch.
Likewise an optional `"codexWriteGate"` (a host path): a Claude Code
PreToolUse hook whose "ask" a Codex launch turns into Codex's own approval
prompt.

Adding a mode is just dropping in a new `settings.<name>.json` — no script
edits. `gc-launch` clears ambient auth env (`CLAUDE_CODE_USE_BEDROCK`,
`ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL`, …) before launch so only the chosen
mode's file decides the provider and billing; if a mode declares
`awsAuthRefresh`, it runs first (guarded by an AWS creds check) so SSO happens
before the session.

For contained sessions (`gc launch`), a non-Bedrock credential comes from the
domain/project `.env` (`CLAUDE_CODE_OAUTH_TOKEN` or `GC_TOKEN_HELPER`), shared
by every non-Bedrock mode of the domain. Two optional mode-file keys scope it
to one mode instead, so a domain can run subscription and a gateway side by
side: `"gcTokenHelper"` is a host command that prints this mode's credential
(a command, never the secret — the mode file is readable in-container), and
`"gcAuthHeader": "bearer"` forwards a gateway credential as
`ANTHROPIC_AUTH_TOKEN` (`Authorization: Bearer`, e.g. vLLM `--api-key`)
instead of `ANTHROPIC_API_KEY` (`x-api-key`). `gc launch --dry-run` prints
which source a real launch would use. `ANTHROPIC_AUTH_TOKEN` in a `.env` or
the shell reaches no mode.

### Per-stage settings and roster tiers (`gcStages`, `gcAgents`)

A contained session runs under its mode file, so by default every stage gets
the same model and effort. Two optional keys in the mode file change that:

```json
{
  "env": { "ANTHROPIC_BASE_URL": "https://gateway.example" },
  "model": "claude-opus-5-5[1m]",
  "effortLevel": "high",

  "gcAgents": {
    "critic": { "model": "claude-opus-5-5", "effort": "high" }
  },

  "gcStages": {
    "plan":    { "model": "claude-fable-5-2[1m]", "gcAgents": { "critic": { "effort": "xhigh" } } },
    "spike":   { "model": "claude-fable-5-2[1m]",
                 "gcAgents": { "critic": { "effort": "xhigh" } } },
    "review":  { "effortLevel": "xhigh" },
    "patch":   { "effortLevel": "medium" }
  }
}
```

- **`gcStages.<stage>`** can set any Claude Code settings key for launches of
  that stage. It merges over the top level shallowly, except `env`, which
  merges key by key. Stages are `plan`, `spike`, `build`, `review` and
  `patch` (`scoping` and `design` on older tasks). When a stage has an entry, `gc launch` writes the
  merged document to `.gc/launch-settings/<mode>.<stage>.json` and passes
  that file as `--settings`. The file is overwritten on every launch and
  never accumulates. A stage with no entry gets the mode file itself, as
  before.
- **`gcAgents.<role>`** overrides a roster role's `model`, `effort` or
  `tools`. A mode-level entry applies to every stage, and a
  `gcStages.<stage>.gcAgents` entry applies on top of it for that stage. A
  role's `prompt` and `description` always come from its file. When any
  override applies, `gc launch` passes the whole roster as one
  `--agents '<json>'` argument, because an inline definition outranks the
  role file of the same name. Without overrides there is no `--agents` flag.
- Both keys are optional, and without them the settings and roster are
  exactly what they were before. A misconfigured key refuses the launch,
  dry runs included, and the error names the key. So does a mode file that
  is not valid JSON. A stage `env` may not
  set the provider variables the launcher manages (`CLAUDE_CODE_USE_BEDROCK`,
  `ANTHROPIC_BASE_URL` and the rest). Use a separate mode for a different
  provider.
- Model ids differ by provider, which is why this configuration lives in
  each mode file.
- `effortLevel` in the mode file is the mode's default and outranks the
  tracked `.claude/settings.json`. The tracked value stays as the fallback
  for host sessions. `bin/gc-launch` passes the raw mode file, so
  `gcStages` and `gcAgents` apply to contained launches only.

A session's witness is pinned to the model its session ran on, because on a
different model a forked transcript loses its thinking blocks. `gc launch`
records the resolved model and mode in the session's binding, and round
close copies them into `state.witness`. The next launch passes the model to
the container as `-e GC_WITNESS_MODEL=<model>`, shown literally in the argv,
and `gc witness` adds `--model <model>`. The witness still inherits the
current session's `--settings`, so it runs at the current stage's effort.
The recorded model is the one the session ran on, in the order claude reads
it (measured on claude 2.1.286): a passthrough `--model`, then
`ANTHROPIC_MODEL` from the settings file's `env`, then `ANTHROPIC_MODEL`
forwarded from a `.env`, then the settings file's `model`. There is no pin
when the block has no `model:`, or when the next launch uses a different mode
(model ids are per provider).

### Running a stage on Codex CLI (`gc launch --cli codex`)

A contained session can run OpenAI's Codex CLI instead of Claude Code. The
image carries both (pinned `CODEX_VERSION` in `docker/Dockerfile`); the
switch is per launch — the `--cli` flag, then `GC_AGENT_CLI` in the shell,
then `GC_AGENT_CLI` in the merged domain/project `.env`, then `"cli"` in
`.gc/settings.json` (the per-instance answer, beside `"launchMode"`: one
instance runs every stage on Codex, another stays on Claude) — and the
default stays `claude`. An unknown value at any level refuses the launch.
Nothing on the Claude path changes when the switch is off.

A Codex launch reads its own mode file, `.codex/<mode>.config.toml`, beside
the Claude one: the same mode NAME and the same account, with Codex's own
keys (`model`, `model_reasoning_effort`, `model_providers`, …) rather than
a translation of the JSON. Copy `.codex/gateway.config.toml.example` (a
gateway) or `.codex/chatgpt.config.toml.example` (the ChatGPT login) to get
started; the file is git-ignored. A mode may exist on the Codex side alone:
with no `.claude/settings.<mode>.json` the launcher treats the mode as plain
(not Bedrock, not a gateway) and a Codex launch reads only the TOML. Its
`[gc]` table is the launcher's:

- `auth` — how the session authenticates, one of two kinds:
  - `"api_key"` (the default when absent): a gateway reached with an API
    key. The file names `model_provider` and a `[model_providers.<name>]`
    block with `env_key`; the launcher resolves the key host-side and
    forwards it under that one variable (an `auth` command block in the
    provider table is refused, since it would run a host tool
    in-container).
  - `"chatgpt"`: Codex's own ChatGPT login — a grant of the CONTAINER's
    own. No provider block and no token helper (each refuses as dead
    config), and NOTHING is forwarded: codex authenticates from
    `auth.json` in the `gc-codex-config` volume — its `$CODEX_HOME` —
    minted once with `gc codex-login --mint` (a browser sign-in on the
    host into the instance's private Codex home, copied into the volume)
    and refreshed by codex itself. Not the host's own login: `codex login`
    and `codex logout` revoke the grant they find in their home before
    anything else, so a shared grant dies on either side's next sign-in,
    and the hook blocks both commands in a session (H10). A real launch
    refuses while the volume holds no login, naming that keystroke; the
    generated config pins `forced_login_method = "chatgpt"` so a stray
    `OPENAI_API_KEY` cannot switch the account. The rest — the gate on a
    populated volume, the 2026-10-19 revocation, the designs that were
    measured and rejected — is in `docker/README.md`.
- `token_helper` — for the `api_key` kind, the host command that prints
  this mode's credential. Absent, the Claude mode file's `gcTokenHelper`
  applies, then the `.env`'s `GC_TOKEN_HELPER`.
- `[gc.models]` — alias → provider id, for the roster roles that name
  `opus`, `sonnet`, `haiku` or `fable`. A role whose alias is unmapped
  refuses the launch.
- `[gc.stages.<stage>]` — the per-stage twin of `gcStages`: any top-level
  key, merged shallowly over the mode's. `[gc.stages.<stage>.agents.<role>]`
  and the mode-wide `[gc.agents.<role>]` override a role's `model` or
  `model_reasoning_effort`, as `gcAgents` does.

What `gc launch` writes and mounts: the merged document goes to
`.gc/launch-settings/codex.<mode>.<stage>.config.toml` with one TOML layer
per `.claude/agents/*.md` role beside it, and is bind-mounted read-only as
the container's `~/.codex/config.toml` on top of the `gc-codex-config`
volume. One file, no profile flag — so the TUI and every witness fork read
the same provider, model and roster, and the session cannot rewrite them.
The launcher adds what a container needs unless the mode file sets it:
the instance root trusted (so `.agents/skills/` — symlinks to
`.claude/skills/` — and `CLAUDE.md` load), `sandbox_mode` full access
(the mounts are the wall; Codex's own bwrap sandbox cannot start inside
docker) with a granular `approval_policy` that lets only execpolicy
`prompt` rules reach the operator and rejects every other approval unasked (so
everything else runs as under `never`), update checks off, and
`project_doc_max_bytes` raised to 262144 — Codex's own 32768 truncates
`CLAUDE.md` silently, and the constitution alone is larger than that.

What differs from a Claude launch, and why:

- **Binding happens after start.** Codex has no session-id flag, so the
  image's managed SessionStart hook writes the thread id into a per-launch
  slot the launcher mounts at `/run/gc-session`, and the launcher binds the
  session from it within seconds. The session's own `gc bind` stays the
  in-container no-write it already is. A session that ends before
  reporting an id is named as unbound on exit.
- **Resume forks.** `gc launch <task> <stage> --resume` runs `codex fork
  <id>`; the fork's new id is bound the same way. Codex names threads from
  inside only, so the `<task>_<STAGE>_r<N>` display name is not carried.
- **Hooks are managed policy.** `docker/requirements.toml` (baked at
  `/etc/codex/requirements.toml`) runs the same `bin/` scripts through
  `claude-hook-shim`, trusted by policy — no hook review inside the
  container — and skips the instance's host-oriented `.codex/hooks.json`.
  Not wired there: rtk (no codex mode), the host-only compaction guard,
  and the dispatch hook (nothing to strip from a Codex spawn).
- **An empty gateway reply is retried once.** Seen on the first real
  launch: after a tool result the gateway returned one empty message with
  zero output tokens, and Codex ended the turn on it. A managed Stop hook
  (`gc-codex-empty-turn`) continues the turn with a "continue where you
  were" prompt when the rollout confirms that shape; the retry's own Stop
  is marked, so a genuinely empty answer never loops.
- **The witness forks with `codex exec fork`.** Same contract: every turn
  forks, the printed JSON's `session_id` is the new fork's id, the
  fidelity line prints first on stderr. The fork runs with the shell,
  sub-agents, hooks and web search switched off under a read-only sandbox,
  and the witness model pin rides as Codex's model flag. Codex records no
  cumulative dropped-token total, so the fidelity line stops at "compacted
  N times; the fork inherits ~X tokens".
- **Bedrock modes refuse** on the Codex path (no credential-process
  reader in codex 0.163); the Codex path is a gateway key under `env_key`
  or the ChatGPT login (`[gc] auth`, above).
- **A host usage guard can ride along — but do not set it yet.** When
  `.gc/settings.json` names one — `"codexUsageGuard": {"script": "~/.codex/hooks/usage-guard.py",
  "home": "~/.codex/usage-guard"}` — a ChatGPT-login Codex launch (a
  gateway mode is not wired, and says so) mounts the script
  read-only and `<home>/env/gc-codex-config/` rw for its state, and the
  image's managed hooks run it (`docker/gc-usage-guard`, a no-op when
  nothing is mounted). So a contained session is held, cooperatively, to
  the same weekly limits as a host one, and the host's guard CLI lists it.
  Do not set the key yet: the guard trusts the state directory a container
  writes, which today lets a wired container reach the host (see the
  warning in `docker/README.md`). A
  configured guard that is missing refuses the launch, and a real launch
  refuses an image built before the hooks, naming the rebuild. The Claude
  path's twin is `"claudeUsageGuard"`. Details in `docker/README.md`.
- **A host write gate can ride along too.** When `.gc/settings.json`
  names one — `"codexWriteGate": "~/.codex/hooks/write-gate.py"` —
  a Codex launch mounts the file it resolves to read-only, and the image's
  managed hook runs it through `claude-hook-shim` (`docker/gc-write-gate`,
  a no-op when nothing is mounted). The gate's "ask" rewrites the command
  behind `/usr/local/bin/hook-ask`, which a prompt rule in
  `requirements.toml` matches, so the operator answers Codex's own approval prompt
  in the TUI (a sub-agent's routes there too, per the codex 0.163 source).
  The same missing-file and image-label refusals apply. Details in
  `docker/README.md`.

## Licence

MIT — see [LICENSE](LICENSE).
