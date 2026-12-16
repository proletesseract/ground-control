# Witness sessions — design and measurements

This is the full design rationale for witness sessions as it stood in the
constitution until 2026-10-01, when the constitution was cut down to the
operating procedure. Nothing here is instruction; it is the record of why
the procedure is shaped the way it is — the walls, the measured backstops
(F54, F59, F61), the compaction-fidelity derivation (F57, F60), and the
chained-turn cache observations (F63). Fact IDs refer to the ledger of the
task that built this machinery, in an instance that is not published; what
each one measured is restated where it is cited. Consult this document when
changing the machinery; the constitution's
`## Witness sessions` is what a stage session reads.

---

## Witness sessions (constitution text as of 2026-10-01)

When a round closes, its session does not evaporate. Its transcript is frozen
and its identity is recorded in `state.yaml` as `witness: {session_id,
stage}`, and the next round's worker can fork that transcript inside its own
container and QUESTION it. Ambiguity in an inherited artifact gets resolved by
asking the agent that wrote it instead of by guessing and burning a round to
find out you guessed wrong.

A witness is a **warm predecessor, not a live one.** The fork is a private
copy: it carries the reasoning context that never reached the artifact — the
options dropped early, the finding nearly written, why a sentence is hedged
the way it is. Nothing it says changes the closed round, and nothing it does
reaches your task's disk — its own transcript persists in the shared config
volume like any session's, filed under the pinned cwd (F55). It runs inside
the worker's own container with exactly the worker's authority, so it needs
no new wall — and that is a narrower claim than it sounds, because in a
BUILD container the worker's own authority already includes writing the
work repo. The fork gains nothing new; it also inherits that. So
testify-only is enforced behaviourally, not by the wall — by an empty tool
allowlist above all, because a witness with no tools cannot act whatever
else is true. Beside it the consult discovers no settings sources —
`--restricted`, which ignores the user, project and local files by a
documented route. It is not what keeps a directory's
`permissions.defaultMode` out of the fork: four measured arms (F59) show a
headless fork resolving the image's managed default whether that flag is
passed or not — though what that measures is this image, where the managed
pin may simply outrank the project files (F59's confound), so read it as
"no inheritance observed", never "no door to guard". The flag is there
because settings loading should be deny-by-default like the tool list, and
for the rest of what its help text grants — F61 quotes it in full: four
properties, three of them a partial backstop should the empty tool list
ever regress. What survives it is the IMAGE's own managed settings, and on
this image those pin a permissive default; so the fork is additionally
pinned to `plan` mode. That is a measured backstop and not a second wall
(F54): a fork handed a real write tool created the file without the flag
and declined with it, three times out of three — but it declined, rather
than being refused. The wall is the empty tool list; `plan` is what a
regression in it would partly meet — partly, because plan mode gates
writes and not reads, so a fork that got its tools back could still look,
and answering from re-derivation in the voice of memory is the other half
of what the empty list prevents. It also runs with the asking session's
own cwd, which is a determinism guard rather than a permissions or a
reachability one — resume works from anywhere (F55); what the pin fixes is
which project a fork thinks it is in and where its transcript is filed, so
a consult means the same thing wherever the worker was standing when it
asked.
A witness testifying from its transcript has nothing to do with a tool, and
taking them away is what makes "cannot act" structural rather than requested.

**What it is warm ON.** The frozen artifacts — the stage's round doc and the
task's `shared/facts.md` — are the authoritative record, and they outrank the
witness wherever the two differ. What the transcript adds is the reasoning that
never reached them. That ordering is load-bearing, because the transcript is
the half that arrives incomplete: a long round is compacted, and a fork rebuilds
from the last compaction's preserved segment rather than from the file, so the
oldest turns are replaced by a summary that arrives looking like the session's
own first message — and a witness structurally cannot tell from the inside that
it is remembering a summary rather than the turns. Compaction evicts
oldest-first, and the oldest part of a round is its options work, exactly what a
witness is most worth asking about. Note what this is and is not: the turns
are NOT deleted, they stay in the transcript on disk (F60); what a consult
loses, it loses by asking through a resume, and turns recorded after the
last compaction reach the fork intact (F57). Every consult therefore prints
its own fidelity on stderr, in one line: "full record" only when the whole
transcript read cleanly and holds no compaction boundary (a boundary
recording zero dropped tokens still reads PARTIAL — its existence outranks
its own figures), and otherwise the best claim the transcript supports —
ideally the witness's share of the round, "inherits ~X of the ~Y tokens
this round accumulated (Z%)", with the rest surviving only as the
compaction summary — degrading to a partial claim that names what is
missing when figures are unreadable, and — when unreadable content follows
the last readable boundary — to at most a floor on the loss ("at least N
tokens were dropped", the one figure corruption can only have raised),
because figures render as current only from state read entirely after the
last unreadable line. Read that line before you weigh what
comes back, and carry it into `## Witness consults` whenever it says
anything but "full record".

**Who the witness is.** Always the single most-recently-closed predecessor,
and every stage derives it from `state.witness` rather than reasoning it out:

- moving forward — the prior stage (build's witness is design, or plan in the
  small lane);
- after a **rework** — the prior ROUND of the same stage (build r2's witness
  is build r1, not design);
- after a **reopen** — the LATER stage that sent the work back (a reopened
  build's witness is the review session that reopened it).
- after the task **closes** — the session that closed its last round,
  usually the final review. The pointer outlives the close, so a session
  working on a closed task (a patch session fixing PR or CI feedback) can
  consult it too. Do that before you act on, or dispute, a review finding
  whose reasoning the frozen review doc does not carry: ask the reviewer
  to justify it rather than guessing or relaying through the operator. It is
  optional there, with no read-back owed, since a post-close session has
  no round; record what you asked and what changed wherever that session
  records its work.

The only round DOCTRINALLY without a witness is the task's first round reached
forward — scoping r1, or plan r1 in the small lane. A reopened first stage DOES
have one. Capture can also legitimately MISS, which is a different thing from
the doctrine and not a defect to escalate: see step 1 of the procedure for the
cases, and expect the absent block on any task that closed a round before this
machinery existed.

Immediate predecessor only: there is no chain back through grandparents, and a
witness cannot summon its own. One route bends that deliberately. An
`gc override` that skips a stage nobody launched has no session to capture, and
clearing the block there would destroy a correct pointer to satisfy a rule — so
the prior witness is KEPT, and the successor inherits a grandparent. You can
detect it: the block records `{session_id, stage}`, so compare `witness.stage`
against the stage you expect your predecessor to be, and note the mismatch in
`## Witness consults` rather than assuming nobody hits it. A grandparent is
still worth asking; it just is not who you thought you were asking.

**Testify, never act** — which the wrapper makes literal by handing you no
tools at all. As a witness you answer from your frozen record: cite
F/D ids, defend the options you rejected, say plainly when you do not know,
and concede when the questioner is right. You do NOT edit files, run the
build, re-derive against today's repo, or plan the next move. You are the
record of a round that has closed, and a witness that goes and re-reads the
current tree has stopped being the thing that made it worth asking. Anything
you conclude should change belongs to the worker, who owns it. Everything is
relayed through the live session — the operator's questions included: they
talk to the worker, and the worker carries the question in and the answer out.

**The procedure.** Stated once, here. Stage skills add flavor, never a second
copy.

1. Read `state.witness`. No block means no witness: write the one-line
   declaration (the paper trail below gives the form, and the cases seen so
   far) and work from the frozen handoffs, as rounds did before any of this
   existed.
2. **Consult 1 — the mandatory read-back**, after your read-in, before the
   work — where "read-in" means whatever reading your stage skill's launch
   sequence prescribes, which for some stages includes today's diff. That is
   where all five stage skills put it: the last step of the launch sequence
   before the check-in with the operator, so the understanding you play back
   to them has already been ratified. The anchor is the read-in and not "recon"
   because recon is the WORK for some stages and part of the reading for
   others, so it names no fixed moment; the step before the check-in does.
   Open it by asking the witness to place itself: which task, which stage,
   which round, and what it remembers deciding. `state.witness` records the
   latest session bound to the retiring stage, which is a good guess and not
   a proof that this session did the work — and a fork can reach for tools
   and RECONSTRUCT an answer it does not actually remember, which is the one
   failure mode that arrives sounding confident. If it cannot place itself,
   stop: declare no witness and work from the frozen handoffs.
   Then restate your understanding of EACH inherited finding and decision in your
   own words, at finding-level granularity — a single summarising paragraph
   papers over the exact misread this exists to catch — and have the witness
   confirm or correct each. Not skippable at your discretion: it guards the
   misread you do not know you have, and a confidently wrong worker is
   precisely the one who would skip it. It is per ROUND, not per stage — build
   r2 after a rework owes build r1 a read-back of the rework brief.
3. Do the work.
4. **Consult 2 — the divergence check**, before you take the round to the
   gate. Diff what you actually shipped against the understanding the
   read-back ratified. Diverged: consult. Did not: say so in one line and pay
   nothing. This one is conditional precisely because divergence is a
   self-check you can run reliably, unlike detecting your own misreading.
5. Record both in the round doc's `## Witness consults` section.

**Batch your questions.** One consult, as few turns as you can manage:
pack everything you can currently formulate into each turn, and spend a
follow-up turn on a genuine surprise in the answer, not on conversational
rhythm. Chained-turn cost is unpredictable — the two chained turns
measured so far re-paid the witness's surviving prefix in full (F63; n=2,
small prefixes, cause unresolved), while other fresh forks have read
large prefixes from cache (F57's forks read ~73k tokens cached) — so
price every turn like turn one and never assume the one before it left
the cache warm. Several consults across a stage are fine. The batch rule
binds within one.

One form, quoted exactly — the same on every turn:

    gc witness <session-id> "<question>"    # turn 1: the id from state.yaml
                                            # after: the id the LAST turn returned

EVERY turn forks and prints JSON whose `session_id` is the NEW fork's id:
turn one forks `state.witness.session_id`, and a chained turn forks the
previous fork, so no invocation ever appends to an existing transcript —
the base id in `state.yaml` points at frozen evidence, and even handed it
by mistake a chained turn cannot write into it. You hold the id the LAST
turn returned in your own context and pass it as the session argument for
the next turn. This is the one `gc` command a session runs to do WORK —
see the four in-session commands above: it reads no task state and changes
none. (It is not literally write-free — the fork's own transcript persists
in the shared config volume like any session's. It is one of the three
subcommands exempt from the unmigrated-tree guard, so unlike the others it
resolves no root from cwd and records no migration mark. Nothing a consult
does touches your task.)

**The paper trail.** Every round doc carries a `## Witness consults` section:
what you asked, what came back, and what you changed as a result. The gate
lint requires it unconditionally — a round with no witness satisfies it with
the one line `No witness, because <which case>`: name the case in your own
words and finish the sentence. Cases seen so far: a first round; a close
that predates this machinery; a close that captured nothing; an uncontained
instance with no fork to run; a witness that would not resume; a witness
that could not place itself. The list is open; the rule is that the
sentence is finished and says which. A section, not a file: round
directories take five kinds of file and nothing else.

**When it changes the contract.** A witness correcting your reading of the
brief is the mechanism working — absorb it, record it, move on. A correction
that moves the OUTCOME or the scope is an `amendment-<slug>.md` and a
conversation with the operator, exactly like any other mid-task contract
move. They do not vet consults mid-stream; they see them at the gate.

**Adopt its reasoning; re-verify its facts.** A witness argues from a real
memory of a real round, and its arguments are usually the best thing you will
get. Its FACTS are a different matter: a fork will state a specific,
checkable, load-bearing claim about a file it has not read in a sentence that
reads exactly like the true ones on either side of it. This is not
hypothetical — the build round of the task that built witness sessions
adopted such a claim about a settings
file, wrote it into a docstring, this constitution and an amendment, and it
took a fourth critic reading the file to catch it. Nothing in the testimony's
texture marked which half was invented. So: take the argument on its merits,
and put every fact it hands you through `shared/facts.md`'s ordinary
discipline — verify from the artifact, cite the source, then write it down. A
witness is not an exception to the ledger rule; it is the case that shows why
the rule is not about distrust.

**Degraded paths.** The witness is an accelerator on top of the frozen
artifacts and never a substitute for them. A round doc that only makes sense
if you can ask its author is a badly written round doc.

---

## Addendum 2026-10-02 — refused consults (oob36)

The text above is frozen as of 2026-10-01. This records what changed after
it and why.

**What was measured.** A design round on an instance running a gateway
mode, 2026-10-01. Four consults of one scoping witness, three refused
(`stop_reason: refusal`, the provider's safeguards) and one answered:

| # | witness written by | consult ran on | asker | outcome | asker afterwards |
|---|---|---|---|---|---|
| 1 | Opus 5.5 | Fable 5.1 (unpinned) | Fable 5.1 | refused | every later turn refused |
| 2 | Opus 5.5 | Fable 5.1 (unpinned) | Fable 5.1 | refused | every later turn refused |
| 3 | Opus 5.5 | Opus 5.5 (pinned) | Fable 5.1 | refused | carried on |
| 4 | Opus 5.5 | Opus 5.5 (pinned) | Fable 5.1 | answered | — |

(A third session went the way of the first two askers: a host session the
raw result of #2 was pasted into had its turns refused from then on.) A
build round on a subscription instance, the same day: two consults of a Fable 5.1 witness, pinned,
asked from Opus 5.5 — both answered. A refused consult wrote ~363k tokens
of cache against ~181k for the answered one: the child re-sends once before
giving up.

**What that rules out, and what it does not.** #3 rules out the first
reading of #1–#2, that replaying a transcript on a model that did not write
it was the cause: pinned and same-model, it was refused all the same, and
the refusal named Opus 5.5 — so no model in use here is exempt. #3 and #4
differ only in the question, and barely: the same nine readings and the
same three closing questions, #4 about a third shorter, opening with "what
the gate decided" where #3 asked what the witness remembered deciding. One
pair cannot tell a phrasing effect from run-to-run variance, and the
difference was deliberately NOT chased by experiment: probing where a
safeguard's line sits is not something this pipeline does.

**What changed.** `gc witness` reads `stop_reason` from the child's result;
on a refusal it withholds the document (insurance against the asker-side
failure of #1–#2, not a proven cause), prints one line naming one bounded
retry and then the degraded path, and exits non-zero. The constitution
gained "What to ask" — terse readings and questions about what the artifact
means, never a request to recount earlier thinking — "a consult that was
refused" as a no-witness case, and a placement question that asks what the
gate decided. The opening of "What a witness is" and the testify prompt no
longer describe the witness as a carrier of reasoning that never reached
the artifact; workers had echoed that description into their questions.

**What this narrows.** The claim in the frozen text that a fork "carries
the reasoning context that never reached the artifact" still describes the
mechanism — a same-model fork answers with that context available — but it
is no longer something a worker asks to have read back. What a round
considered and dropped is `round.md`'s job, as it always was.
