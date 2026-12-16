---
name: gc-patch
description: Run a PATCH session on a Ground Control task — an informal, contained session for a small fix on a closed task (PR review, CI) or an ad-hoc patch task (`gc new --patch`). No rounds, no gates; ends with a patch-log entry and the commit/push lines for the operator. Usage: /gc-patch <task-slug>
---

# Patch session

A patch session is the informal counterpart of the stage skills: a small
change, made inside the container, with a record of what was done. It runs
on a **patch task** (ad-hoc work, created with `gc new --patch`) or on a **closed task** (the tail of
a task — Copilot, peer-review and CI fixes after review approved). The
task's clone is mounted writable, `shared/` is writable, and there is no
round directory — so there is no round doc, no critique loop, no gate.

What does not relax: you never change git state (the operator commits and
pushes), governance files stay propose-only, and the fix is the one the
operator asked for.
A patch that turns out to need a design decision is not a patch — say so,
and recommend `gc reopen` (closed pipeline task) or a new task.

## Launch sequence

1. `gc bind <task-slug> patch` — confirms the pre-bound session.
2. Read `gc status <task-slug>`, the domain's `domain.md`, the project's
   `project.md` (build/test commands live here), the task's
   `shared/facts.md` and `shared/decisions.md`, and
   `shared/patch-log.md` if it exists — earlier patch sessions on this
   task. An entry still headed `(in progress)` is a session that ended
   without finishing its entry: tell the operator. List `shared/handovers/` if
   it exists; a handover no patch-log entry names as picked up is OPEN.
   Do not read an open handover yet — step 4 says when. For a closed pipeline task, the promoted final docs under
   `stages/` are context; read them when the fix touches what they
   decided, not by default.
3. Confirm the clone is on the task branch (`state.yaml` names it).
4. What are we patching?
   - **Exactly one open handover**: that is the answer, so the launch
     command is all the operator types. Do not ask. Read it, verify its anchor,
     say in one line that you picked it up (its file name), and carry on
     from it. It tells you what comes next; if that is their
     feedback, ask for it.
   - **None, or more than one**: ask the operator what to patch, naming
     any open handovers, and STOP until they answer. If they pick a
     handover, read it and verify its anchor before acting on it.

   Then open this session's patch-log entry (below) before any other
   work.

## The work

- Make the change, match the surrounding code, run the project's tests
  (or the slice that covers the change) and report results honestly.
- **Critique is on demand.** There is no mandatory critic. When the
  change warrants one — it touches a boundary, a guard, or anything the
  review stamp covered — offer a `critic` dispatch and run it only when
  the operator says yes.
- Out-of-scope ideas go to `shared/backlog-candidates/` as usual; a fact
  you learn goes to `shared/facts.md`.
- **Commit as the code lands.** When a change is ready (tests run),
  give the operator its two HOST lines then, not at the end — they may
  commit and push several times in one session:

      gc commit <task> -m "<conventional commit message>"
      gc push <task>

  The message is for the WORK REPO only: describe the code change, never
  the task record — no fact or decision ids, no patch-log talk. A change
  that touched only `shared/` (the log, the ledger, a handover) has no
  commit line at all.

## The patch log is live

As soon as the operator has said what to patch, append this session's
dated entry to `shared/patch-log.md` (create it with a
`# Patch log — <task>` heading if absent), headed `(in progress)`, and
keep it current as the work lands — a file changed, a test run, a
critic dispatched, a fact or decision written — the way you keep
`facts.md` and `decisions.md`. Edit only your own entry; never rewrite
earlier ones. A session that crashes or compacts then leaves an entry
that is true up to its last landed step. After a compaction, catch the
entry up from the preserved turns before continuing. A second ask in
the same session is a second entry.

```
## <YYYY-MM-DD> — <one-line ask> (in progress)
- ask: <what the operator asked for, in their words where possible>
- handover: <picked up shared/handovers/<file> | wrote shared/handovers/<file> | none>
- changed: <files>
- tests: <commands run, result>
- critic: yes/no (<lens, outcome> if yes)
- candidates/proposals: <names written to shared/, or none>
- commits: <each `gc commit` message given this session, or none>
```

The operator runs `/handover` themselves when they want one (it is never
model-invoked); it writes to `shared/handovers/`, and you then add
the `handover: wrote …` line to this entry.

## Ending the session

Finish the entry and drop `(in progress)` from its heading. If code
changed since the last commit line you gave, give that `gc commit` /
`gc push` pair now. Then, ONCE, the instance line:

    gc record <task>

It commits the task record (this log, the ledger, `shared/`) into the
instance with a message gc writes from this entry's heading, and ends
the session's binding — so it is the last keystroke of the session.
Don't repeat it after each log edit: the operator may also commit the record
by hand, and a forgotten record costs nothing the next `gc record`
won't pick up.

Add one `gc promote <task> <name>` per backlog candidate or proposal
written this session — there is no gate to raise them at, so this list
is the only place the operator sees them. On a patch task, when the work
is finished, `gc done <task>` closes it; it stays patchable.
