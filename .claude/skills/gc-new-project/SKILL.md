---
name: gc-new-project
description: Set up a new Ground Control project via a guided interview — drafts project.md, references.yaml and playbooks/README.md under an existing domain, for `gc create`. Usage: /gc-new-project [domain] [name]
---

# New project setup — interview

A project file is only useful if it makes a fresh stage session effective on
day one. The scaffold is trivial; the interview is the work. Don't stop at a
template with blanks — dig until the answers would actually orient a
stranger.


**How to ask and hand over.** Every choice is a numbered list in the
chat ("1. … 2. …"), answered with a number; never the built-in options
picker, which does not behave the same across agent CLIs and can time
out. Give the operator one command per reply, in its own code block,
and wait for its output before giving the next.

## Interview the operator for project.md

Work through these, proposing drafts from what you can verify on disk
(read the repos!) so they correct rather than dictate:

1. **What is this project?** One paragraph: the deliverable, its repo(s),
   where it fits in the domain.
2. **Repo map** — split into two homes:
   - THE repo tasks WRITE to → `work_repo: <path>` in project.md's
     FRONTMATTER (1 project = 1 work repo). This is the sole source
     `gc new` reads: it clones the repo to a per-task sibling and cuts
     the task branch there. A project with no `work_repo:` scaffolds
     repo-less tasks (fine for docs-only projects) — omit it only
     deliberately.
   - WHERE finished work lands → `push_home: <url>` beside it: any git
     push target — `gc push` and every round close publish the task
     branch there, and the declaration IS the answer (gc holds no
     opinion about the target's locality) — or the literal `none`
     (any case) for a deliberately local-only project. Left absent,
     `gc push` fails loud with a paste-ready remedy and round closes
     warn: legal, but settle it in the interview.
   - WHICH branch tasks start from → `base_branch: <name>`, only when
     it is not the remote's default branch (a release line kept apart
     from ongoing work, say). `gc new` cuts task branches from it and
     `gc refresh` measures against it; a declared branch missing from
     the remote makes `gc new` refuse. With no URL origin it names the
     work repo checkout's own branch. A clone made before the
     declaration keeps the base it was cut from.
   - Repos tasks READ (specs, upstream services, examples) →
     `references.yaml`, one entry each: `path`, `is` (what it contains),
     `use_when` (the trigger for reaching for it — the judgment you'd give
     a new teammate), `pull_first: true` if it must be fresh. These
     become the container's read-only mounts, so
     curate honestly: five repos with sharp `use_when` lines beat fifteen
     "maybe useful" entries. The domain's `repos.yaml` catalog is the
     safety net for everything not declared. Write `is` and `use_when`
     as `>-` folded blocks, one-liners included: they are prose, and a
     plain scalar turns a stray `: ` or ` #` in the text into a parse
     error that blocks every launch of the project (`path` and
     `pull_first` stay plain).
3. **Build / test / lint commands** — the exact invocations, verified by
   running them if safe. Include formatting gotchas (e.g. a CI fmt-check
   that differs from the default formatter).
4. **Conventions** — branch naming, commit format, PR expectations, review
   flow (who reviews, what they care about).
5. **Domain truths** — durable facts a task shouldn't have to rediscover:
   architecture quirks, known traps, "X lies about Y" gotchas. These are
   facts with sources, same discipline as a task ledger.
6. **Standing constraints** — anything a stage session must never do here
   beyond domain policy. If it's hard (never touch path X, never mutate org
   Y), it belongs in the DOMAIN's policy.yaml — flag it to the operator rather
   than burying it in prose.
7. **Memory import** — if the operator has existing memories/notes about this
   project, go through them together: port the durable ones in, leave the
   rest.

## Scaffold — you draft, the operator creates

project.md and references.yaml are governance, and the hook refuses your
write to them whether or not they exist yet. Do not try
`domains/<domain>/projects/<name>/` and do not ask for hooks to be
switched off: draft into a staging directory, and the operator creates
the project with one `gc create` command.

1. Make the staging directory: `mktemp -d -t gc-create-<name>.XXXXXX`.
2. Write the drafts there, at exactly these names and no others —
   `gc create` refuses the whole set if anything else is in it (no
   `tasks/`, no `.env`; `gc new` makes tasks):

   ```
   <staging>/
     project.md            ← the interview's output (required). Starts
                             with frontmatter:
                             ---
                             work_repo: /abs/path/to/the/work/repo
                             push_home: git@github.com:org/repo.git
                             ---
     references.yaml       ← the read-only repos from step 2 (optional)
     playbooks/README.md   ← one line: playbooks accumulate via retro
                             proposals; a playbook is a page, not a scroll
   ```

   Do not draft `backlog/TEMPLATE.md`: `gc create` writes it into the
   new project itself, from the instance's
   `docs/backlog-item-template.md`, and refuses a drafted one.

3. Show the operator project.md (and references.yaml) in full for
   conversational sign-off; revise in place. Rule check: does every
   statement in it belong at PROJECT scope? Domain-wide rules → point to
   domain.md; process lessons → belong in playbooks later, not here.
4. End by giving the operator the command, to run as a `!` line in this
   session (it runs at the instance root):

   ```
   ! bin/gc create <domain>/<name> --from <staging>
   ```

   It checks the drafts with the readers `gc new` and `gc launch` use (a
   near-miss frontmatter key or a references entry without `path:` is
   refused), prints the exact bytes and a hash, and on `y` writes and
   commits them ("[<name>] project created"). Run as a `!` line
   it has no terminal to answer `y` in, so it shows the bytes and prints
   a `--confirm <hash>` line. Say BEFORE the first run that this is two
   commands by design, and give the second, once the first has run, as a
   ready `!` line. If it refuses, fix the
   draft and print the command again. Next: `/gc-new-task`.
