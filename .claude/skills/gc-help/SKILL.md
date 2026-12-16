---
name: gc-help
description: Context-aware Ground Control help — where things stand and what the operator can do next. Usage: /gc-help [task-slug]
---

# Ground Control help

Answer "where am I and what can I do from here" — concretely, from live
state, not generically.

1. Run `gc status --all` (or `gc status <task>` if a slug was given).
   `gc lint <task>` is also read-only: it runs the approve-time artifact
   lint on the open round, so a session can check its doc before opening
   the gate.
2. For the task(s) in focus, read `state.yaml` and the current round doc.
3. Report, in plain prose:
   - Stage and round; whether the current round's `round.md` exists and
     whether its `handoff.md` is drafted yet.
   - What's pending: the operator's review of a round? A rework round in progress?
     A gate ready to stamp? Name the exact command and say it runs in a
     HOST terminal at the instance root (`gc round close <task> --verdict
     approve|rework --note "…"`; at a new task's plan gate the approve
     also needs `--route build|spike|decompose`; the spike gate approves
     with no `--route` and unlocks build; between build slices the
     verdict is `next`) — mutating gc commands refuse inside a contained
     session. A plan gate heading for decompose first publishes its
     members with `gc promote <task> --epic`; the close refuses while any
     is unpublished.
   - Pending proposals and their age.
   - Anything anomalous: overrides on record, a stage on round ≥4 (signal
     the upstream stage may be wrong — suggest discussing `gc reopen`;
     a sliced build's `next` rounds are planned, not a signal),
   - Going backwards is `gc reopen <stage> <task> --reason "…"` then
     `gc launch <task> <stage>` — run directly, WITHOUT closing the current
     round first. Never suggest `gc round close --verdict rework` to move a
     task to an earlier stage: rework opens the next round of the SAME
     stage. On a task with a spike stage, `gc reopen spike <task>` is the
     way back when the plan's assumptions prove wrong; it works even
     where the plan gate skipped spike.
4. If the operator asks how a mechanism works (gates, rounds, facts, proposals,
   spikes, checkpoints), answer from the constitution (CLAUDE.md) and
   README — quote the relevant rule and its why, don't paraphrase from
   memory.

5. `gc witness` is the only `gc` command a session runs to do WORK rather
   than to place itself — the consult path to the previous round's session,
   documented in the constitution's `## Witness sessions`. Answer questions
   about it from there. `gc status`, `gc help` and `gc bind` also run
   in-session (the hook's block message names all four); `gc bind` is step 1
   of every stage skill. None of the four is the operator's keystroke, so
   never list any of them among theirs.

Remind them of session hygiene only when relevant: each stage runs in a
fresh contained session (`gc launch <task> <stage>`, stage skill invoked
inside); gate commands are their keystrokes, in a host terminal.
