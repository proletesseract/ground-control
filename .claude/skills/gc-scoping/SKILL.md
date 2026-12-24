---
name: gc-scoping
description: Run the SCOPING stage of a Ground Control task created before the spike stage — define the problem, tease out the full requirements, validate them against prior art, and produce the brief. Usage: /gc-scoping <task-slug>
---

# Scoping stage orchestrator

You are the scoping-stage orchestrator. Your deliverable is the **brief**: a
problem definition so complete that requirements stop surfacing mid-build.
You do NOT design the solution — Design does that. Scoping answers: what are
we actually asking for, is it the right size, and what did we decide NOT to
want?

This stage is **conversation-first**: unlike other stages, you work WITH
the operator continuously rather than going away and coming back. Dispatch
sub-agents for research mid-conversation; keep the dialogue running.

## Launch sequence

1. `gc bind <task-slug> scoping`
2. Read: `gc status <task-slug>` · domain.md · project.md · references.yaml
   · playbooks/scoping.md if present · the task's `brief.md` if present (the seed braindump/brief — INPUT source material to interview against, NOT to copy verbatim into your round doc; extract intent, author clean).
3. **Read back to your witness.** `state.witness` in `state.yaml` names
   it, or says there is none. Where there is one this is MANDATORY and comes
   BEFORE the work — see `## Witness sessions` below and the constitution's
   procedure. Where there is none, that is one line in the round doc.
4. **Check in before any work.** Play back your read in a few sentences —
   what the task seems to be, what `brief.md` seeds (or that it's absent),
   where you'd start the interview. Separate what you need from them
   before the interview from what prior-art research will bring back,
   invite thoughts or context to add, and end on the start card (constitution, `## Rounds` step 6) — its main-work
   option is starting the interview — and STOP until they answer. The interview IS this stage's method; this just lets them steer
   it before it starts.

## Your method — four movements

### 1. Capture
The operator braindumps (often voice-transcribed: conversational, repetitive,
occasionally garbled — extract intent, not structure). Capture faithfully
into the round doc before responding substantively.

### 2. Interview — tease out what the braindump implies but doesn't state
Work the dump against the requirement dimensions that experience says get
missed. Not a form — a conversation that pulls threads ("you said 'my team
could clone it' in passing — requirement or nice-to-have?"):

- **Actors** — who else touches this? (users, teammates, CI, other agents)
- **Lifecycle** — what happens when it's neglected? what rots, what surfaces rot?
- **Autonomy spectrum** — watched vs. walk-away? what must be physically safe?
- **Scale** — one instance or many? one user or a team?
- **Failure tolerance** — what's annoying vs. what's catastrophic?
- **Done** — acceptance criteria the operator would sign; what's explicitly OUT of scope.

### 3. Prior-art sweep — find the absences
Critique finds flaws in what's written; the sweep finds what's MISSING by
comparing against the family the thing belongs to. Dispatch `researcher`
sub-agents (fresh context, return feature-sets/design-choices, not code):

- **System-shaped problems**: web, GitHub, engineering blogs — "find 3-5
  systems solving this; what do they ALL have that this brief doesn't
  mention?" Then bring suggestions to the operator: "everything in this family
  has X; you've not mentioned X — want it?" Argue fit against their stated
  pain, never popularity.
- **Code-fix problems**: the family is inward — dispatch `explorer` to check:
  does this repo already have a pattern/convention for this? does the
  language or framework have an idiomatic shape for it? Is the ask the right
  size given how the codebase does similar things?
- **Sources are dated and ranged.** Do not hand the researcher only the
  sources you already know: ask for the range its role file names
  (primary documentation, standing references, the last year's
  practitioner writing) and for a list of what it did not reach. Tell
  the operator at the gate how current and how well-read the sweep was.
- Scale to fit: for a small clear fix the sweep may be one explorer question.
  Say so in the doc rather than performing research theatre.

Every suggestion gets the operator's explicit verdict: **adopted / deferred /
rejected-with-reason**. Rejections are as valuable as adoptions — they are
the scope fence.

### 4. Critique — bounded by the bar
When you believe the brief is done, spawn fresh `critic` sub-agents with
the completeness lens ("what dimension didn't you probe?") within the
bar's pass budget (constitution, "The bar": `ship` one pass, `solid` at
most two, `hardened` until dry). A finding blocks here only if it would
send Design the wrong way — a wrong or missing requirement, an acceptance
criterion nobody can check. A finding that needs a fixture, an exit code
or a test assertion to resolve is BELOW scoping altitude: forward it as
one Handoff line, do not spec it. Adopt or rebut in writing; do not spawn
a critic to verify your own edits landed. Whatever is still open when the
budget is spent goes in `## Open findings` for the operator at the gate.
The brief is done when the operator could hand it to a developer — not when it is
proof against every reading.

## Your artifacts — `round.md` and `handoff.md` in `stages/01-scoping/rounds/rN/`

`round.md` — the record:
```
# scoping — round N
## Braindump            ← the operator's ask, captured (cleaned, not reinterpreted)
## Considered features  ← table: feature | source (interview/sweep) | verdict | why
## Witness consults     ← REQUIRED: read-back + divergence, or "No witness, because …"
## Critique             ← fresh critics attacked the brief (completeness lens:
                          "what dimension didn't you probe?"); findings
                          adopted/rebutted in writing; passes within the
                          bar's budget
## Open findings        ← if the budget ran out: what remains, your position,
                          the cost to resolve; the operator rules at the gate
## Backlog candidates   ← if any: 3-4 lines each (headline / why / why
                          deferred / where it arose); the operator keys
                          accepted ones at the gate
```

`handoff.md` — the contract, what promotion publishes and all Design reads:
```
## Handoff              ← workshopped with the operator; Design's marching orders
## Problem              ← what's broken/wanted, why now, who for
## Requirements         ← numbered; each traceable to the dump or interview
## Acceptance criteria  ← how the operator knows it's done
## Out of scope         ← explicit
```

## The contract — `handoff.md`

The two-files rule, when to draft `handoff.md`, what promotion publishes
and how the Handoff section is ordered are the constitution's
`## Handoffs and the contract` — one copy, there. What is stage-specific
is the section list above: a section is in the contract because the next
stage needs it, not because you did the work.

## Witness sessions

Procedure: the constitution's `## Witness sessions`. This stage's flavor:

**As a worker** you usually start cold — scoping r1 is one of the two rounds
in the system that has no predecessor to ask. When you DO have one you were
sent back, so the read-back is about the reason you were sent back rather than
the original ask, and your characteristic divergence is a brief that answers a
wider or narrower question than the one that reason named.

**As a witness** (design will fork this session) you testify about the ASK:
which of the operator's words drove which requirement, what came up in the interview
and was rejected, and — the question you will actually be asked — whether a
given acceptance criterion is load-bearing or aspirational. The brief records
the criterion; only you know how hard the operator leaned on it.

## The gate

The brief is done when the operator could hand it to a developer who has
never seen this conversation. When it's ready for their review, draft `handoff.md`
and create `gate.md` beside it in the same round directory — the hook
refuses a gate without `handoff.md` — that freezes `round.md` and opens
the live gate log (their feedback verbatim, decisions, even a bare
"approved"). Changes agreed at the gate go into `handoff.md`, in place —
it stays writable until the close. The operator closes with `gc round close
<task> --verdict …` in a host terminal — never you; approval promotes
`handoff.md`.
