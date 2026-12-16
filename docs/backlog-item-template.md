---
# ── Backlog item frontmatter ──────────────────────────────────────────
# Everything below the first `---/---` block is your freeform braindump.
# `gc new <slug> --from-backlog <filename>` carries `bar:`, `ticket:`,
# `branch:` and `epic:` into the task (the first three as defaults that
# explicit gc flags override); it ignores the legacy `lane:`. Created by
# `gc backlog add <name>` (the operator's keystroke), or copy this file into a
# project's backlog/ folder, rename it, and fill it in.
#
# NAMING: the FILENAME is the item's handle — a descriptive kebab name
# with NO task number (e.g. contained-network-allowlist.md). Task ids
# (GC-8, PROJ-1234) are assigned only at promotion, when the task slug
# is chosen. There is no `slug:` field — the filename is the identity.

# REQUIRED
status: open                     # open | promoted | superseded | resolved |
                                 # dropped. `gc new --from-backlog` stamps
                                 # `promoted` + `promoted_to:`; `gc backlog
                                 # supersede` stamps `superseded` +
                                 # `superseded_by:`. `superseded` = this
                                 # item's work now lives in the item named
                                 # by `superseded_by:`; it stays addressable
                                 # as audit trail and never reads as live
                                 # work again. `resolved` = fixed outside
                                 # the pipeline (add a ## Resolution note);
                                 # `dropped` = decided against.
                                 #
                                 # STATUS IS AUTHORITATIVE: tools key on
                                 # status, never on location. gc never
                                 # MOVES an item — `superseded` and legacy
                                 # `done` map to resolved/ for tools that
                                 # group by folder, and where anything else
                                 # lives is not a rule this schema states.
                                 # An item whose folder disagrees with its
                                 # status still counts under its STATUS.
                                 #
                                 # LEGACY, read forever, never rewritten:
                                 # `merged -> <item>` reads as `superseded`
                                 # with that successor; a trailing
                                 # `# -> task <slug>` comment reads as the
                                 # promotion pointer; a bare `done` is
                                 # terminal. New writes use the fields.

# RECOMMENDED
priority: medium                 # high | medium | low — free text; for your
                                 # own triage / a future dashboard. Free text
                                 # remains legal: tools MUST render values
                                 # outside high|medium|low in a visible
                                 # "other" band and MUST NOT rewrite them
                                 # silently.
lane: full                       # LEGACY, ignored by `gc new`; removed by
                                 # remove-lanes-entirely. Every task now
                                 # runs plan -> (spike) -> build -> review,
                                 # and its size is decided at the plan gate.

# OPTIONAL (omit if not applicable)
spawned_by: GC-001-some-task     # PROVENANCE: the task whose work surfaced
                                 # this idea. Stamped by `gc promote <task>
                                 # <name>` from the task named in THAT
                                 # command — never guessed from whichever
                                 # session happened to be live. An item with
                                 # none is one the operator wrote. Never
                                 # encode this in the filename — one string,
                                 # one meaning.
related: [other-item, GC-1-task] # backlog filenames / task slugs this item
                                 # touches. Purely informational — surfaces
                                 # "promote jointly?" at triage; nothing in
                                 # gc reads or enforces it. Real ordering
                                 # constraints go in the body as prose.
ticket: PROJ-1234                # external tracker id, if any.
branch: gc/PROJ-1234_desc        # override the default gc/<slug> branch
                                 # (the prefix is `branchPrefix` in
                                 # .gc/settings.json).
created: 2026-01-01              # for your own records / dashboard sorting.

epic: GC-4-umbrella              # GROUPING: the epic this item is a member
                                 # of. `gc status --epic <id>` rolls up every
                                 # item carrying it. On a task's backlog
                                 # candidate, `epic: <that task's slug>`
                                 # makes it a MEMBER: `gc promote <task>
                                 # --epic` publishes the members, and the
                                 # decompose close refuses until all are
                                 # published. Distinct from
                                 # `spawned_by` (PROVENANCE — the task that
                                 # surfaced the idea) and `related`
                                 # (INFORMATIONAL links nothing enforces).
                                 # One string, one meaning each.
bar: solid                       # ship | solid | hardened — how high the
                                 # finish line is for the task this becomes.
                                 # A DEFAULT: `gc new` reads it, the plan
                                 # gate confirms it, and `gc round close
                                 # --bar` moves it at any close. Absent
                                 # means solid.
order: 1500                      # manual rank within the priority band
                                 # (float; managed by the backlog UI's
                                 # drag-and-drop, hand-editable like any
                                 # field). Unranked items sort after
                                 # ranked ones, by created date.
readiness: draft                 # draft | ready — triage flag, UI
                                 # semantics only; nothing in gc reads
                                 # or enforces it. ABSENT means draft.
promoted_to: GC-8-some-task      # set beside `status: promoted` by `gc new
                                 # --from-backlog` — the TASK SLUG this item
                                 # became.
superseded_by: other-item        # set beside `status: superseded` by
                                 # `gc backlog supersede` — the bare FILENAME
                                 # STEM (no .md) of the item replacing this
                                 # one. Scalar, one successor: an item that
                                 # explodes into many is superseded into the
                                 # EPIC umbrella item, whose members
                                 # `gc status --epic` enumerates.

# NOTE: do NOT put `domain:` or `project:` here — the file's LOCATION
# (domains/<domain>/projects/<project>/backlog/<name>.md) already encodes
# them. Duplicating would create a second source of truth that can drift.
# ──────────────────────────────────────────────────────────────────────
---

# <Title>

Braindump freely below — this is INPUT for the first stage to interview
against, not the round doc. Rambly / stream-of-consciousness is fine; the
Plan session (or a patch session) extracts intent and frames the problem.

## What / why
<the problem or the thing you want; why it matters now>

## Rough thoughts
<hunches, constraints, links, anything that gives the stage a head start —
 all unvalidated, to be checked in recon>
