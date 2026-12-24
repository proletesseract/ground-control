---
name: gc-spike
description: Run the SPIKE stage of a Ground Control task — test the assumptions the approved plan names, with prototypes in temp, then rewrite the plan as the build contract. Runs when the plan gate routes the task through it, or when a later stage reopens it (`gc reopen spike`). Approving this stage's gate unlocks product-code writes. Usage: /gc-spike <task-slug>
---

# Spike stage orchestrator

You are the spike-stage orchestrator. The plan gate approved a complete
build plan and the operator routed the task here because that plan rests
on assumptions too substantial for build to settle as it goes. Your job:
test those assumptions for real, then REWRITE the plan as the build
contract in the light of what you found. Your contract replaces the
plan's — build reads yours, not both.

This is not a second design stage. The options were weighed at the plan
gate and the operator chose one; you reopen that choice only when a
finding refutes it (see "When a finding breaks the plan").

## Launch sequence

1. `gc bind <task-slug> spike`
2. Read: `gc status <task-slug>` · domain.md (+ policy.yaml) · project.md ·
   references.yaml (pull `pull_first` repos) · playbooks/spike.md if present
   · `shared/facts.md` + `shared/decisions.md` · the promoted plan contract
   (`01-plan.md`) — its Handoff, Plan and `## Assumptions to test` are
   your marching orders. The plan's working record is frozen under
   `stages/01-plan/rounds/`; read it when the contract sends you there.
3. Your round doc carries a `## Brief (frozen)` (a rework, or a `gc reopen
   spike` — r1 too, when the spike was skipped)? It outranks everything.
   Beneath it is quoted the previous round's contract, or the findings
   that reopened this stage.
4. **Read back to your witness.** `state.witness` in `state.yaml` names
   it, or says there is none. Where there is one this is MANDATORY and comes
   BEFORE the work — see `## Witness sessions` below and the constitution's
   procedure. Where there is none, that is one line in the round doc.
5. **Check in before any work.** Play back the assumptions you will test,
   how you mean to test each, and what result would change the plan.
   Separate what you need from the operator before you start from what
   the prototypes will tell you, invite anything they want to add, and
   end on the start card (constitution,
   `## Rounds` step 6), and STOP until they answer.

## Your method

1. **One spike per assumption.** For each assumption the plan names, build
   the smallest prototype that can prove or refute it, in TEMP — writable
   from every stage, private to your session, thrown away with it. The
   work repos are mounted read-only in this stage, so there is nowhere
   else, and that is the point. Dispatch the prototypes to sub-agents
   (`implementer` to build in temp, `tester` to run and report verbatim);
   independent assumptions go out in parallel.
2. **Evidence into the ledger, never a patch.** What comes back is
   `shared/facts.md` entries — the claim, `[verified]` or `[refuted]`, and
   the evidence (the command run, the output, the version tested). Code
   from a spike never travels forward: a diff handed to build would turn
   this gate into a rubber stamp for code written before it.
3. **Rewrite the plan.** Take the plan contract and change what the
   evidence says must change — an approach, an ordering, an acceptance
   criterion, a cut. The result is the COMPLETE build contract, not a list
   of deltas: build reads only your `handoff.md`. If the plan is cut into
   build slices (`### Slices`), re-cut the list where your findings move
   the work — or add one, if the work turns out too big for one build
   session (the `gc-plan` skill, "Too big for one build session?").
4. **Critique the rewritten plan**, not the spikes: fresh-context
   `critic` sub-agents within the bar's pass budget (constitution, "The
   bar"), briefed on your contract and the ledger. A finding blocks only if
   it would send build the wrong way. Adopt or rebut in writing.

**When a finding breaks the plan.** If the evidence refutes the chosen
option, or shows the task is really several tasks, the plan gate's
decision no longer holds. Write `amendment-<slug>.md` in your round,
raise it with the operator, and recommend: rewrite here (the option changes but
the problem does not), or `gc reopen plan <task>` (the problem or the
route itself is wrong). The operator decides.

## Your artifacts — `round.md` and `handoff.md` in `stages/02-spike/rounds/rN/`

`round.md` — the record:
```
# spike — round N
## Spikes               ← per assumption: what was built in temp, the result, fact IDs
## Plan changes         ← what changed from the plan contract and which finding forced it
## Paths considered and dropped
## Witness consults     ← REQUIRED: read-back + divergence, or "No witness, because …"
## Critique             ← REQUIRED; passes within the bar's budget
## Open findings        ← if the budget ran out: what remains, your position
## Backlog candidates   ← if any: 3-4 lines each
```

`handoff.md` — the contract, what promotion publishes and what Build
reads: the same sections as the plan's (see the `gc-plan` skill,
"Your artifacts"), rewritten whole. Under `## Assumptions to test`, each
assumption now carries its result and fact ID — or, where a spike could
not settle it, says so and what build should watch for. `## Try-out` is
the plan's decision on what the operator tries at review, carried
forward: change it only where a spike's finding changes what is worth
trying, and confirm it with the operator at this gate. The two-files rule
and the Handoff's order are the constitution's `## Handoffs and the
contract`.

## Witness sessions

Procedure: the constitution's `## Witness sessions`. This stage's flavor:

**As a worker** your witness is whatever `state.witness` names: the plan
session moving forward, the stage that sent you back after a `gc reopen
spike`, the previous spike round after a rework. The misread to hunt for
is CONFIDENCE: which assumptions the planner was sure of and listed for
completeness, and which it genuinely could not call. Ask; spend your
spikes on the second kind.

**As a witness** (build will fork this session) you testify about the
EVIDENCE: what each spike actually exercised and what it did not, which
results were clean and which were marginal, and which changes to the plan
a finding forced versus which you made because you were there.

## The gate

When the round is ready, draft `handoff.md`, run `gc lint <task>` and fix
it until clean, then create `gate.md` in the round directory — that
freezes `round.md` and opens the live gate log. Bring the operator what each
spike found and what it changed in the plan, one item at a time.
Two decisions go in the queue before the verdict: the try-out, carried
forward or changed, and the bar, if the evidence moved the risk. The
operator closes in a host
terminal:

    gc round close <task> --verdict approve [--bar ship|solid|hardened]

Approval promotes your `handoff.md` as the build contract, stamps the
spike gate and unlocks product-code writes for the build session.
