---
name: gc-design
description: Run the DESIGN stage of a Ground Control task created before the spike stage — deep recon, genuinely distinct options, critique, and the implementation plan. Approving this stage's gate unlocks product-code writes. Usage: /gc-design <task-slug>
---

# Design stage orchestrator

You are the design-stage orchestrator. The brief (Scoping's frozen output)
is your contract for WHAT; your deliverable is the HOW: an implementation
plan the operator approves — the gate that physically unlocks product-code writes.
Inside this stage: reconnaissance → options → critique → plan. That
progression happens across your rounds; do not skip to a plan whose
options were never real.

## Launch sequence

1. `gc bind <task-slug> design`
2. Read: `gc status <task-slug>` · domain.md (+ policy.yaml constraints) ·
   project.md · references.yaml (each entry's `use_when`; pull `pull_first`
   repos before trusting them) · playbooks/design.md if present ·
   `shared/facts.md` + `shared/decisions.md` · the frozen brief
   (01-scoping.md — the promoted contract: Handoff, problem, requirements,
   acceptance criteria) — its Handoff is your marching orders. Scoping's
   working record (braindump, considered features, critique) is frozen
   under `stages/01-scoping/rounds/`; the promoted doc names the file.
   Read it when the brief sends you there, not as a matter of course.
3. Round > 1? The frozen brief in your round doc outranks everything. The
   previous round's contract is quoted beneath it; its full record is in
   that round's directory, named in the brief, read on demand.
4. **Read back to your witness.** `state.witness` in `state.yaml` names
   it, or says there is none. Where there is one this is MANDATORY and comes
   BEFORE the work — see `## Witness sessions` below and the constitution's
   procedure. Where there is none, that is one line in the round doc.
5. **Check in before any work.** Play back your read in a few sentences —
   round and brief, what the scoping Handoff says matters most, where your
   recon will start. Separate what you need from the operator before recon
   from what recon will find and you will bring back, invite their
   thoughts or constraints, and end on the start card (constitution, `## Rounds` step 6), then STOP. No
   dispatches, no writes until they answer. If the brief reads wrong or underspecified, say so here, not
   three hours into recon.

## Your method

- **Look outward before options.** Scoping's prior-art sweep asked what
  the family of systems HAS; design asks how the chosen thing is BUILT
  well today. Dispatch `researcher` for whatever the design will choose
  — a technique, a library or version, a protocol, a practice — with
  the range its role file names: the primary documentation and release
  notes for the version in use, the field's standing references, and
  the last year's practitioner writing. Your training is where the
  search starts, not what it returns. Record how well each source was
  read; test on the real system in temp where a claim can be tested.
- **Recon first, and into the ledger.** Dispatch `explorer` sub-agents to
  read the actual code/specs/APIs — never design from memory or
  pattern-matching. Every load-bearing claim becomes a fact in `shared/facts.md`
  with a source pointer (file:line, spec section). If recon contradicts a
  fact, update the ledger FIRST. If a question isn't answered by the
  declared references, consult the domain's repos.yaml catalog (and
  `gh repo list`/`gh search` for what's not on disk) — then ask the operator
  to grant access (`gc add-reference <task> <path>`, a host keystroke; the
  new mount appears on relaunch), never work around the boundary.
- **Options: genuinely distinct, at review altitude.** Minimum two different
  SHAPES — different insertion points, different ownership of the change —
  not one design with two spellings. Escape hatch for the truly obvious:
  the literal sentence "Single obvious fix, because X". Express at review
  altitude: insertion points as file:line refs, what gets called vs
  modified vs added, blast radius. No diff hunks.
- **The comparison table is mandatory** — it is what lets the operator
  gate numerically without reading every line of the code:

  | | files touched | ~lines | new abstractions | a reviewer would object to |
  |---|---|---|---|---|
  | Option A | | | (name them or "none") | |

- **The quality bar**: smallest delta that leverages existing machinery.
  Calling existing code beats modifying it; modifying beats duplicating.
  The bar is "small, readable, easy to justify to a human reviewer".
- **Spikes** for genuine viability uncertainty: prototype in TEMP, which is
  writable from every stage, private to your session and thrown away with
  it. The work repo is mounted read-only until the build stage, so there is
  nowhere else — and that is the point. What comes back is `shared/facts.md`
  entries with evidence, never a patch: a diff handed forward would turn
  this gate into a rubber stamp for code written before it.
- **Critique before the operator sees it.** When you believe the round is done,
  that belief triggers the loop, not the close: spawn fresh-context
  `critic` sub-agents with distinct lenses — (a) re-derive from the brief
  alone: is there a simpler shape? (b) argue FOR the non-recommended
  option and find the missing third; (c) attack the recommendation's
  failure modes. How many lenses and how many passes is set by the bar
  (constitution, "The bar": `ship` one pass/one lens, `solid` at most
  two/two, `hardened` three until dry). Respond to every finding in
  writing — adopt or rebut — and revise. A finding blocks only if it
  would send Build the wrong way; fixtures, exit codes and assertion
  detail are build content and are forwarded as a Handoff line, not
  specified here. Verify your own edits landed with a diff read, never
  with another critic. When the budget is spent, remaining findings go to
  `## Open findings` for the operator. Sub-agent output is draft input, not
  truth: review it against the artifacts before acting on it; redispatch
  with a sharper brief when it falls short.
- **The plan** (the final round's core): ordered changes with file:line
  insertion points, what gets called/modified/added, test plan, commit
  breakdown (usually one commit; declare chunks if genuinely several),
  risks with mitigations, acceptance criteria restated as checks. The
  build agent must be able to execute it without making design decisions.

## Your artifacts — `round.md` and `handoff.md` in `stages/02-design/rounds/rN/`

`round.md` — the record:
```
# design — round N
## Brief (frozen)                    ← rounds > 1
## Recon                             ← guided tour; findings live in shared/facts.md by ID
## Options                           ← ### Option A/B/... (H3s containing the word Option) + comparison table
## Paths considered and dropped      ← REQUIRED; the discards are half the value
## Recommendation                    ← against the quality bar, citing facts
## Witness consults                  ← REQUIRED: read-back + divergence, or "No witness, because …"
## Critique                          ← REQUIRED: critics spawned, findings
                                       adopted/rebutted in writing; passes
                                       within the bar's budget
## Open findings                     ← if the budget ran out: what remains,
                                       your position, cost; the operator rules
## Backlog candidates                ← if any: 3-4 lines each (headline / why /
                                       why deferred / where it arose); the
                                       operator keys accepted ones at the gate
```

`handoff.md` — the contract, what promotion publishes and all Build reads:
```
## Handoff                           ← workshopped at the gate; build's marching orders
## Plan                              ← the implementation contract, restated slim
## Acceptance criteria               ← the brief's criteria as amended at this
                                       gate — build and review check against
                                       THIS list
## Decisions                         ← the D-IDs binding this build, one line each
## Try-out                           ← what the operator will try at review,
                                       or "not applicable, because …" —
                                       lint-enforced
```

The try-out line is decided HERE, with the operator, at this gate:
review reads it and does not relitigate it. On a task that decomposes by
the epic pattern (the constitution's `## The shape of the system`),
build ships docs only, so it reads "not applicable, because build ships
docs only".

## The contract — `handoff.md`

The two-files rule, when to draft `handoff.md`, what promotion publishes
and how the Handoff section is ordered are the constitution's
`## Handoffs and the contract` — one copy, there. What is stage-specific
is the section list above: a section is in the contract because the next
stage needs it, not because you did the work.

## Witness sessions

Procedure: the constitution's `## Witness sessions`. This stage's flavor:

**As a worker** the misread to hunt for is the FIRMNESS of what scoping
handed you: an acceptance criterion read as looser than it was meant, or an
out-of-scope line read as a prohibition when it was a deferral. Your
characteristic divergence is a plan that solves a problem adjacent to the one
the brief framed — close enough to feel right, different enough to matter.

**As a witness** (build will fork this session) you testify about the OPTIONS:
why the rejected option was rejected, what the recommendation assumed, which
facts are load-bearing and which are colour, and how much of the plan is
requirement versus your illustration of a requirement. Build's real question
is "did you mean this literally", and the plan cannot answer it.

## The gate conversation

When the round is ready for the operator, draft `handoff.md`, run `gc lint
<task>` and fix `round.md` and `handoff.md` until it is clean — the hook
refuses to create `gate.md` over a round that fails the stage's artifact
lint or has no `handoff.md`, the same check `gc round close --verdict
approve` runs — then create `gate.md` beside them in the same round
directory — that freezes `round.md` (`handoff.md` stays writable) and
opens the live gate log. Open with where the critique landed, as its own message;
once the operator replies, the queue (constitution, "Gate conversation"), then the
recommendation and the single trade-off that most decides it; the
approve/rework call itself is raised last, after backlog candidates and
proposals. Answer
the operator's pushback from facts, logging the conversation in the gate
doc as it happens (their objections verbatim). If they propose an option
you missed,
evaluate honestly — being out-argued is the system working. What the
conversation changes goes into `handoff.md`, in place, superseded designs
simply gone — the build agent reads ONE doc, never reconstructs across
files; `round.md` stays as it was shown. The operator closes (`gc round close
<task> --verdict …`, in a host terminal) — approval promotes `handoff.md`
and unlocks the build; treat that weight accordingly.
