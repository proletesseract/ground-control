---
name: gc-new-task
description: Set up a new Ground Control task — short interview, propose the task slug, then the operator runs gc new. Usage: /gc-new-task [project] [backlog filename or ticket id]
---

# New task setup

Lightweight interview to get a task scaffolded correctly. Keep it quick —
this is minutes, not a stage.

## Gather (ask only what wasn't given or can't be inferred)

1. **Project** — must exist under `domains/*/projects/`. If it doesn't,
   stop and suggest `/gc-new-project` first.
2. **Backlog item?** — if promoting from `backlog/`, that file's frontmatter
   supplies bar/ticket/branch defaults and its body seeds `brief.md`.
   Its FILENAME is the descriptive tail for the slug proposal below.
3. **No sizing now.** Every task runs plan → (spike) → build → review, and
   how big it is — build now, spike first, or decompose into an epic — is
   decided at the plan gate, once the work is understood. Don't ask. The
   one exception is an ad-hoc fix with no pipeline at all: a **patch**
   task (`--patch`), one round-less patch session.
4. **Slug — propose it, the operator decides.** The task slug is
   `<id>-<descriptive>` and is chosen NOW, at promotion (backlog items
   carry no numbers). Scan the project's existing `tasks/` folders, detect
   the numbering scheme in use (e.g. ACME-001, ACME-002 → next is ACME-003), and
   PROPOSE `<next-id>-<descriptive>` — the descriptive tail from the
   backlog filename, or a short kebab name from the conversation. The
   operator edits freely: a different id, a ticket id (`PROJ-1234-roles-lookup`),
   or a reworded tail. No tasks yet? Propose a scheme and ask.
5. **Ticket** — optional; record if there is one.
6. **Work repo** — comes from the project.md's `work_repo:` frontmatter,
   never from a flag or the item: `gc new` clones it to a per-task sibling
   and cuts the branch there. A project without `work_repo:` scaffolds a
   repo-less task (fine for docs-only work). `--scope <subdir>` narrows
   where writes are allowed (e.g. `internal/ops`) — propose one when the
   blast radius is already clear, omit when recon should decide.
7. **Branch** — default `gc/<slug>`, the slug exactly as typed (an
   instance whose `.gc/settings.json` sets `"branchPrefix"` uses that
   prefix instead); confirm it matches the project's convention (see project.md / domain.md).
8. **Bar** — optional. The item's `bar:` (or `solid`) is a default the
   plan gate confirms; pass `--bar` only when the operator already knows.
9. **One-paragraph problem statement** — seeds the first stage (skip if a
   backlog item already carries the braindump).

## Then

`gc new` is a human keystroke (it cuts branches in work repos). The slug is
a REQUIRED positional — present the exact composed command for the operator to run:

**Terse form (promoting a backlog item):**

```
gc new <slug> --from-backlog <filename>
```

e.g. `gc new ACME-003-hook-parsing --from-backlog hook-read-overblock`.
`--from-backlog` finds the item by filename across all projects — its
LOCATION supplies domain+project, its frontmatter supplies
bar/ticket/branch defaults (its `lane:`, if any, is ignored), its body becomes `brief.md`, and gc marks
it promoted. Identity (the slug) is always the explicit positional. (Add
the project name — `gc new <project> <slug> --from-backlog <filename>` —
only if the same filename exists in two projects; gc says so when it does.)

**Full form** when there's no backlog item, or to override:

```
gc new <project> <slug> [--scope <subdir>] [--patch] [--bar <bar>] [--ticket <id>] [--branch <name>] [--brief <file>]
```

**Seeding the brief:** `--from-backlog <filename>` copies the item;
`--brief <file>` copies any file. Either lands at `<task>/brief.md` as
INPUT the first stage interviews against — NOT the round doc. No brief
yet? Fine — the stage session starts the braindump conversationally.
Explicit flags always override frontmatter.

**Working on someone else's PR:** pass its branch as `--branch <name>`
(usually with `--patch`). A typed branch that already exists on the
remote is fetched from there and continued — it need not be on disk —
so `gc push` updates the PR. Main is not merged in — that is a separate
`gc refresh` step afterwards, if wanted.

Preconditions to warn about before they run it: the project.md must carry
`work_repo:` frontmatter naming a real git checkout (run `gc update` to
migrate an old-format project) — the source's working tree can be dirty;
the clone ignores it. The clone carries TRACKED content only: untracked
and ignored files (`.env`, local config) and submodule contents do not
carry over — anything the task needs must be committed in the source
first. If the project declares no `push_home:` (where `gc push` and round
closes publish the task branch), `gc new` proceeds but warns with a
paste-ready suggestion — worth settling then.

After it succeeds, tell them the next step: `gc launch <slug> plan` (gc
prints it), whose session reads `brief.md` (if seeded) as its starting
input. A patch task (`--patch`) has no rounds: its next step is
`gc launch <slug> patch`.
