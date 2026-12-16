# proposals/

Pending governance-change proposals — the inbox. Agents file proposals here
(direct writes to governance files are hook-blocked); the operator reviews
and applies them with `gc apply-proposal <name>`: they make the target-file
edit, gc verifies a promoted proposal against its committed bytes (a later edit
needs `--edited`), commits exactly the files the `## Edits` headings name +
the archived proposal with the proposal as the message body, and archives
it to `proposals/applied/`. Other uncommitted work in the instance is left
alone (a proposal without `## Edits` falls back to every dirty file outside
`proposals/`, and says so).

## Format

File name `YYYY-MM-DD-<target>-<slug>.md`, frontmatter `status: open`, then:

- `## Edits` — the change itself, as numbered operations in the grammar
  below. This section is what gets applied; nothing outside it is.
- `## Why` — the origin task (stage, round, finding) and the incident that
  taught it.
- `## Not changed` (optional) — text you considered and left alone, so the
  applier knows the omission is deliberate.

(Older proposals use `**What / Where / Why**` bullets. `## Edits` replaces
What and Where: each edit names its own file.)

## The edits grammar

A proposal is applied by someone who has NOT read your round — the operator
with an editor open, or an agent with an Edit tool — and neither will infer the new
sentence from a description of it. "Update the wording where it talks about
X to say Y instead" is a finding; the proposal is the bytes. So every edit
carries two things: the text to FIND, quoted verbatim from the target file as
it is now, and the text to put there. Four operations cover every governance
edit. One numbered item per edit; the item's heading names the file and the
operation (`### N. \`path\` — op`, optionally followed by a note in
parentheses, e.g. `— append (new file)`; `gc apply-proposal` commits exactly
the paths these headings name and refuses a heading it cannot parse):

- **replace** — `Find:` block (current text) + `Replace with:` block (the
  complete new text).
- **insert after** / **insert before** — `Find:` block (the line or item
  the new text goes next to) + `Insert:` block. For a list, the anchor is
  the neighbouring item's text, never "item 3".
- **append** — one block, added at the end of the file. The common
  playbook case.
- **delete** — `Find:` block only.

A repeated substitution across a file or a tree (a renamed flag, a version
literal, a path) is a fifth shape, **sweep**: a `bash` block the operator runs from
the instance root, with the expected match count stated beside it so a wrong
count is loud.

Rules that make an edit appliable:

- **Anchors are text, never line numbers.** `project.md:66` has moved by
  the time the proposal is applied; a quoted line has not. Quote enough
  context that the Find block matches exactly once — if the sentence
  appears twice, widen the block until it doesn't.
- **Find blocks are whole lines.** Start and end each one at a line
  boundary, even when the change starts or ends mid-line, and carry the
  rest of that line in the Replace block. An edit applied by hand goes
  line by line, and a Find that stops mid-line leaves the line's tail
  orphaned.
- **Quote the CURRENT bytes.** Governance files are readable from every
  session; open the target and paste from it. A Find block written from
  memory is the failure this format exists to remove.
- **Give the complete new text.** Not "reword to mention Z", not "tighten
  the paragraph" — the sentence itself, as it should read after the edit.
- **One item per edit.** Seven corrections to one file are seven items,
  each with its own Find; the applier ticks them off and nothing lands
  half-applied.
- **Engine code is not a proposal.** A change to `bin/`, `lib/`, hooks or
  tests that needs a build and a test run is a BACKLOG CANDIDATE — it gets
  a task, a build session and a suite run — not an edit the operator makes
  by hand. A proposal may still touch those files when the edit is a
  constant, a string or a comment: text, applied in a minute.

The prose carries the argument; `## Edits` carries the bytes. A reader
should be able to apply the proposal from `## Edits` alone and understand
it from `## Why` alone.

### Worked example

~~~
## Edits

### 1. `CLAUDE.md` — replace
Find:
```
  private to the container, destroyed with it. What comes back from a spike
  is `shared/facts.md` entries with evidence, never a patch: a diff handed forward
  would turn the gate into a rubber stamp for code written before it.
```
Replace with:
```
  private to the container, destroyed with it. What comes back from a spike
  is `shared/facts.md` entries with evidence — the command run and what it
  printed — never a patch: a diff handed forward would turn the gate into a
  rubber stamp for code written before it.
```

### 2. `domains/acme/projects/billing/playbooks/review.md` — append
```
## Walk each gate decision to the doc its rationale cites.

For every decision in `shared/decisions.md` made during the task, find
the document the decision's justification names and check the delivered
text reflects it.  [origin: invoice-export review r1]
```

### 3. `.claude/skills/gc-review/SKILL.md` — insert after
Find:
```
- Roster gaps: did any dispatch wish for a role that doesn't exist?
```
Insert:
```
- Declared references nobody read → propose dropping them from
  `references.yaml`.
```

### 4. `domains/acme/projects/api/project.md` — delete
Find:
```
Tests: 30 passed in 0.16s.
```

### 5. `domains/acme/projects/api/` — sweep
```bash
grep -rl 'vLLM 0.20.0' domains/acme/projects/api | xargs sed -i '' 's/vLLM 0\.20\.0/vLLM ≥0.23.0/g'
```
Expect 3 files, 4 matches (`grep -rc 'vLLM 0.20.0'` first).
~~~
