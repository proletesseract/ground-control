---
name: gc-setup
description: First-time Ground Control setup — walks a fresh clone all the way to a launched first stage in this one session (prerequisites, the launch mode, a domain and project, the first task, the token). Runs the safe steps itself after a yes; the operator runs the rest as `!` lines, one at a time; only the final `gc launch` (which also mints the token) runs in a separate terminal. Usage: /gc-setup
---

# First-time setup

The reader has never seen Ground Control, and this skill is the whole of
their setup: the README sends them here straight after cloning. Carry
them from a fresh clone to a launched first stage, in this one session.
Be conversational: before each step, say in a sentence or two what it is
for and why it exists, then do it, then wait for them before moving on.
A step that already passes is one line ("Docker: running — skipping").

## 0. First: what is already set up?

Before any welcome or overview, say one line ("Checking what is already
set up…") and look, read-only and fast, at what exists:
`domains/*/domain.md`, `domains/*/projects/*/project.md` and
`domains/*/projects/*/tasks/*/state.yaml`. No prerequisite checks yet.
Then fork:

- **Nothing** (a fresh clone): this reply is the overview, and it ENDS
  the turn. Run no check in it: not a prerequisite, not `type gc`, not
  `docker info`. A one-line "starting with the prerequisites" is not the
  overview. The reply is, in order:
  1. "Nothing is set up here yet — this is a fresh clone."
  2. Two or three sentences on what this walk does: from this clone to
     a running first stage, in this one session, with one command at
     the very end in a separate terminal.
  3. The steps, as a short numbered list, one line each: prerequisites;
     the remotes; `gc` on your PATH; the launch mode; a trial or
     your real work; creating it; the first task and the launch.
  4. The points in "How commands run in this walk" below, in your own
     words.
  5. Ask if they are ready to start, and STOP. Step 1 begins on their
     answer, in the next reply.
- **Partly set up** (a domain with no project, or a project with no
  task): say what exists, and offer to carry on from the first missing
  step. Run step 1's checks on the way, briefly; skip the steps that
  already pass.
- **Already set up**: SAY so first, the same way: one line of what exists (e.g. "1 domain (trial),
  1 project (demo), 1 task (hello, at plan)"), then ask:

  1. A health check: prerequisites, `gc` on PATH, the launch mode, the
     container image. Read-only; I report, and offer fixes.
  2. Add a domain
  3. Add a project to an existing domain
  4. Start a new task
  5. Something else: tell me what you need

  For 1, run steps 1, 3 and 4 as checks only, and say whether the
  image exists (`docker image inspect ground-control:latest`; a missing
  one is not a fault, since the next `gc launch` builds it). Say plainly that you
  cannot check a container token (the hook keeps you out of every
  `.env`) and that `gc launch` reports a missing one and offers to mint
  it. For 2–4, follow the method in `.claude/skills/gc-new-domain/`,
  `gc-new-project/` or `gc-new-task/` here, in this session, with this
  skill's rules for asking and handing over.

## How commands run in this walk

Say this once, near the start, in your own words:

- **You run the safe ones yourself, after a yes**: read-only checks,
  and the setup commands that touch nothing governed (the remote
  rename, the `gc` link). Name
  the command, ask, run it, report. If a hook refuses one, give it to
  the operator as a `!` line instead and do not look for a way around.
- **The operator's keystrokes are `!` lines in this same prompt.** A
  line starting with `!` runs in their own shell, at the instance
  root, and its output lands in the conversation, so you can read it.
  Domain and project files are governance, which an agent cannot write;
  `gc create` is the operator's keystroke for them.
- **In `!` lines, write `bin/gc`, not `gc`.** This session's shell
  started before any PATH change, and an oh-my-zsh `gc` alias
  (`git commit`) would win over PATH.
- **One command per reply.** Give exactly one command for the operator
  to run, in its own code block, then stop and wait for its output.
  Never give the next command ahead of time (not a `--confirm` line, not
  the project's create): once one runs, the others scroll off screen. And
  never a command inline in a sentence: it gets skipped.
- **Every choice is a numbered list in the chat**, answered with a
  number ("1. … 2. …"). Never the built-in options picker: it does not
  behave the same across agent CLIs, and it can time out.
- **One command, at the very end, runs outside this session**: `gc
  launch`, in a separate terminal. It opens an interactive session that
  needs a real terminal, and on a first launch it mints the containers'
  token, which must never land in this conversation. It refuses to run
  as a `!` line.

Never edit `~/.claude/`, shell profiles, `.gc/`, or anything under
`domains/` yourself; never read, ask for or echo a token; never suggest
switching hooks off. Nothing here needs any of that.

## 1. Prerequisites

Check each with its read-only command and report pass or fail. Stop at
the first failure and give the fix; do not walk a machine with a broken
prerequisite through the rest.

| Need | Check | Why |
|---|---|---|
| Linux, macOS, or Windows inside WSL2 | `uname -s` (and `/proc/version` mentioning `microsoft` for WSL2) | the commands are bash; there is no native Windows path |
| python3 3.11+ | `python3 -c "import sys; print(sys.version)"` | `gc` and its hooks are Python, and nothing else checks the version; macOS's bundled `/usr/bin/python3` is older |
| PyYAML | `python3 -c "import yaml"` | **Without it the hook crashes on import and blocks NOTHING.** Fix it first: `sudo apt install python3-yaml` on Debian/Ubuntu, `python3 -m pip install pyyaml` elsewhere; if pip says `externally-managed-environment`, a venv with a 3.11+ Python |
| git, with an identity | `git config user.name` and `git config user.email` | `gc create` and `gc new` commit into the instance |
| Docker Desktop, running | `docker info` | every stage runs in a container; Docker Desktop is the tested target (`docker/README.md`) |
| Claude Code, logged in | this session is running | the host login runs this setup; the containers get their own token, minted by the first launch in step 7 |
| gh, logged in (optional) | `gh auth status` | read-only GitHub discovery; a missing login is a note, not a stop |

## 2. The instance and its remote

This repo is the operator's **instance**: the engine, plus (soon) their
own private domain content. The supported install is a stamp: on GitHub,
**Use this template → Create a new repository** (private), then a clone
of THAT repo. Check `git remote -v` and explain what you find:

- **`origin` is their own repo.** That is the whole setup: there is no
  second remote. `gc update` fetches releases from the template by URL,
  keeps no remote or branch for it, and never makes a template commit
  part of the instance's history.
- **`origin` is the public template** (`github.com/proletesseract/
  ground-control`): they cloned the template instead of stamping it.
  Explain why that is not the supported path. The instance will hold
  private content that must never be pushed to the template, and a
  stamped instance's history is its own. Recommend stamping a private
  repo from the template, cloning that, and starting `/gc-setup` again
  there; this clone can then be deleted. Do not offer to rename remotes.
- **No `origin`** (a throwaway trial): fine. One can be added any time
  with `git remote add origin <url>`.
- **An `upstream` remote** (an instance set up before 1.0): nothing uses
  it any more. Once `gc update` has run on this instance, it can be
  removed with `git remote remove upstream`.

If the instance was stamped from a fork or a mirror rather than the
public template, `gc update` must be told where releases come from: a
`"releaseSource": "<git url>"` key in `.gc/settings.json`. Step 4
creates that file; add the key there, beside `"launchMode"`, once it
exists (the file is machine-local and git-ignored, and an agent may not
write it, so it is the operator's edit).

## 3. `gc` on PATH, for the terminal

The walk itself uses `bin/gc`, but day to day the operator types `gc`
in a terminal. Check `bash -lc 'type gc'`:

- **It resolves to some instance's `bin/gc`** (this one or another):
  leave it, and say so. `gc` finds its instance from the directory it
  is run in, so one link serves every instance; repointing it at this
  clone would make every other instance run this clone's engine, and
  break `gc` if this clone is a trial that gets deleted.
- **It resolves to nothing, or to something that is not Ground Control**
  (Graphviz ships a `/usr/bin/gc`): offer to run

  ```bash
  mkdir -p ~/.local/bin && ln -s "$PWD/bin/gc" ~/.local/bin/gc
  ```

  and check `~/.local/bin` is on their PATH ahead of `/usr/bin` (on
  most distros a new terminal adds it once the directory exists).
- **It is an alias** (oh-my-zsh's git plugin defines `gc` as
  `git commit`, and an alias wins over PATH): ask them to add this to
  their `~/.zshrc`, after the plugin line:

  ```bash
  unalias gc 2>/dev/null
  ```

Then run `bin/gc status` once (on a fresh instance it records the
migration level). Do not report it unless it says something unexpected.

## 4. Launch mode

What the containers run on. This walk sets up ONE mode, the operator's
Claude subscription: it is the only one tested end to end. Do not ask
which; say so in a sentence, and that an Anthropic API key, Amazon
Bedrock or a gateway are set up by hand afterwards (README, "Launching
a session"). If they say they need one of those now, point them there
and carry on with the subscription so the walk still ends in a launch.

Two files set the mode up. The built-in default only makes a launch
work: it pins no models, so a session would run on whatever Claude Code
defaults to. Neither file is one an agent may write, so it is ONE `!`
line:

```bash
! cp -n .claude/settings.subscription.json.example .claude/settings.subscription.json && echo '{"launchMode": "subscription"}' > .gc/settings.json
```

Say what it does in a sentence: the first file carries the models,
stage by stage (plan on one model, build on another), copied from the
template's example; the second names the mode as this instance's
default. Both are git-ignored and theirs to edit.

Check first that `.gc/settings.json` does not already exist (a fresh
clone has only `.gc/settings.json.example`). If it does, do not
overwrite it: give only the `cp -n` half, and say which `"launchMode"`
the file names.

## 5. Trial, or your real work?

Ask this first, before any names or checks, as a numbered choice in
your own voice (you are the one who interviews and drafts):

1. A trial: a ready-made throwaway project, to see how Ground Control
   works. One command sets it all up.
2. Your real work: I interview you about it, then draft your domain and
   project files for you to check and create.

**Trial.** The trial ships with the template, in `trials/one-page-site/`
(see `trials/README.md`): a one-page website whose subject, sections and
look they choose, with the plan stage bringing at least two design
directions to pick between. `gc trial` installs all of it — the work
repo `~/gc-trial`, the domain `trial`, the project `demo` and the task
`hello` at bar `ship` (one critique pass per round, so it stays quick).
No show-then-confirm: the files are the template's own, already in git,
and it refuses if they were edited.

Check the default names are free first (`~/gc-trial`,
`~/gc-trial-hello`, `domains/trial/`; an earlier try-out leaves them).
Say what it will create, in one short list, and that any name can
change; then give the one line:

```bash
! bin/gc trial
```

If a name is taken, or they want others, give it with flags instead,
with free names filled in (`--project` and `--task` too, as needed):

```bash
! bin/gc trial --work-repo ~/gc-trial2 --domain trial2
```

Its `Next:` line is the launch in step 7 — go straight there. Steps 6 and 7's `gc new` are for real
work only.

**Real work.** Read `.claude/skills/gc-new-domain/SKILL.md` and follow
its interview and staging method here, in this session; then the same
for `.claude/skills/gc-new-project/SKILL.md`. Stop each at its drafts:
step 6 creates them, step 7 the task and the launch. Those skills stay
for adding a second domain or project later; the operator does not run
them now. Show the drafts in full, file by file, and get a yes before
step 6.

## 6. Create them (real work) — two `!` lines each, on purpose

Before the first one, say: `gc create` is look-then-confirm. The first
line writes nothing: it prints the exact files and a hash. A `!` line
has no terminal to answer y/N in, so it ends by printing a `--confirm`
line instead of asking; the second line writes and commits exactly what
was shown. Two commands is the design, not a failure: the files are
ones you drafted, and this is where they are seen as they will land.

```bash
! bin/gc create <domain> --from <domain staging dir>
```

Wait for it. Read its output, check the bytes are the drafts, and say
so in a sentence (these are the files they approved, there to re-read if
they want). Then give the second line, alone, with the hash filled in:

```bash
! bin/gc create <domain> --from <the same dir> --confirm <hash>
```

Then, one reply at a time, the same pair for `<domain>/<project>`. If
`gc create` refuses, fix the draft and give the first line again. Each
create ends on a `Next:` line (`/gc-new-project …`, `gc new …`); during
this walk, say to ignore it: you are already on it.

## 7. The first task, then the launch — the one step outside this session

For real work, first create the task here (the trial's `gc trial`
already did):

```bash
! bin/gc new <project> <slug>
```

No brief: the plan session asks what the task is. It clones the work
repo beside itself (`<work repo>-<slug>`) and cuts the task branch
there. Its `Next:` line names `gc launch`, which is the step
below, and it is NOT a `!` line.

Then the launch, the only command that leaves this session. Say why
first, in two sentences: `gc launch` opens an interactive session, which
needs a real terminal; and on a first launch it mints the token the
containers run on (they never use this host login), which must never
land in this conversation. Then give it under its own heading, in a
plain code block with no `!` anywhere near it, with the instance's
absolute path filled in:

> **In a separate terminal — not here, and no `!`.** On Windows, a new
> tab for your WSL distro (e.g. Ubuntu), not PowerShell.

```
cd <instance root> && ./bin/gc launch <task> plan
```

On a machine with no `ground-control:latest` image yet, the launch
first builds it, which takes a few minutes, once; say so. On a first
launch it says the domain has no container token yet and offers to
mint one: they answer `y`, a browser opens to authorise
`claude setup-token`, and they paste the token it prints, hidden. Then
the first stage opens, already running `/gc-plan <task>` (the trial's
task is `hello`). Typed here as a
`!` line by mistake, it refuses before doing anything: say so, and give
the same line again under the same heading.

Never check the domain's `.env` yourself, not even whether it exists:
the hook refuses it, and the launch reports a missing token itself. A
token pasted into this conversation by mistake is normally blocked
before you see it (`bin/gc-secret-guard`), and the block message tells
them what to do. If one reaches you anyway, say so plainly: it is in
the transcript now, so they mint a new one (`gc token <domain>
--replace` in their terminal) and use that.

Tell them what comes next: the plan session asks them what the task is
(for the trial: what the site is for) and works it to a gate, where it
brings the design directions to choose between; they close each gate with `gc round close` in a
host terminal (README, "Task lifecycle"). This setup session is done,
and they can close it.

## Afterwards — optional, once the first launch works (real work only)

**On a trial, skip this section and say nothing about it**: none of it
is needed for a trial, and a list of optional extras at the end is
noise.

For real work, mention these in one short list; do none of them unasked.

- **A read-only GitHub token** as `GH_TOKEN` in the same `.env`, for
  `gh` inside sessions; without it a launch only warns
  (`docker/README.md`, "The GitHub PAT").
- **`instance.md`** at the root: notes on how they work, which every
  session reads. It ships blank.
- **Domain safety rules** (`policy.yaml`), and where they hold: in a
  HOST Claude Code session in this instance, the project's hook
  enforces them; in every other host session on the machine, the
  global safety hook does, if they install it (README, "Global safety
  hook"). Inside a container the wall is what is mounted: a path that
  is not mounted cannot be touched, and `policy.yaml` is not read
  there.
- **Another launch mode** (an API key, Bedrock, a gateway): set up by
  hand, README "Launching a session". **Bedrock:** `allowed_aws_profiles` in the domain's
  `policy.yaml` and `GC_AWS_PROFILE` in its `.env`; without the
  allowlist every Bedrock launch refuses. **A gateway:** its key comes
  from the gateway, through the mode file's `gcTokenHelper`.
- **A git identity inside sessions**, if a project's tests make
  commits: the image has none. Set it from git CONFIG (a throwaway
  `GIT_CONFIG_GLOBAL` file), never `GIT_AUTHOR_*` env vars, and record
  how in that project's `project.md`.
