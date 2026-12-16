---
name: handover
description: Produce a self-contained, paste-ready handover prompt for starting a fresh Claude Code session.
disable-model-invocation: true
allowed-tools: Read, Grep, Glob, Write, Bash(date +%Y-%m-%d-%H%M), Bash(mkdir -p *), Bash(git -C * status *), Bash(git -C * diff *), Bash(git -C * log *), Bash(git -C * check-ignore *)
disallowed-tools: Edit, NotebookEdit, Bash(git add *), Bash(git commit *), Bash(git push *), Bash(gh pr create *)
---

Produce a concise, self-contained handover that the operator can paste as the opening prompt of a fresh Claude Code session.

Two kinds of session run it. A HOST session (plain `claude` at the instance root, outside the pipeline) writes to `handovers/` at the instance root rather than under `.claude/`, because `.claude/` is governance and the hook refuses writes there (H5). A contained PATCH session (`/gc-patch`) writes to the task's `shared/handovers/` instead, because the instance root is read-only in a container — see **In a patch session** below. Stage sessions do not use it: their handoff is the round's `handoff.md`.

Before writing it, inspect relevant Git state and files when needed to distinguish verified current state from conversation recollection. Do not edit existing project files, commit, push, call live APIs, or perform other mutating actions beyond creating the handover directory and new handover file described below.

Include only sections that are relevant:

- Active objective and present state.
- A verification anchor near the top: the verification timestamp and, for each relevant repository, the branch and HEAD commit — followed by the explicit rule that if HEAD or the working tree no longer matches this anchor, work continued after the handover was written; trust Git and the PR over this document and re-verify before acting on it.
- Proven root cause and supporting evidence.
- Decisions made, including rejected alternatives whose rationale still matters.
- Relevant repositories, branches, worktrees, files, and symbols.
- Uncommitted changes, clearly separating changes made by Claude from pre-existing or user-owned changes.
- Tests, validation commands, and exact outcomes; call out anything not run.
- Permissions, safety constraints, and live-org/API approvals that remain required. Never imply that an approval carries into the fresh session.
- Instructions the operator has already given for work not yet executed, quoted in their exact words (e.g. an approved approach awaiting implementation, or a commit instruction not yet acted on). Omit the section when there are none — a fresh session must never infer approval from silence.
- External inputs that pending work depends on and that are not recoverable from the repository — pasted CI output, log excerpts, API responses. Inline the load-bearing excerpt, or name exactly where to re-fetch it (workflow run ID, CI artifact name, URL).
- Unresolved questions, blockers, and risks.
- The exact next action for the new session, plus any files whose exact current shape matters for it — the new session should re-read those before editing rather than working from this document's description of them.

Preserve exact identifiers, paths, commands, errors, issue or PR numbers, and dates when they matter. Never include tokens, keys, secrets, or credential values; refer to credentials by name only. Omit transcript chronology, conversational filler, stale exploration, and facts recoverable trivially from the repository.

Update persistent memory only when information independently satisfies the existing memory policy; generating a handover is not itself a reason to save memory.

Write the handover as an ordinary Markdown document under `<workspace>/handovers/`, where `<workspace>` is the primary working directory for the current session.

Use the filename format `YYYY-MM-DD-HHMM-<topic>.md`:

- Obtain the local timestamp with `date +%Y-%m-%d-%H%M`.
- Derive `<topic>` from the active objective or session name as a short, descriptive kebab-case slug.
- Create `handovers/` with `mkdir -p` if it does not exist.
- Never overwrite an existing file. If the generated path already exists, append `-2`, `-3`, and so on, checking each candidate before writing.
- Write Markdown directly, without wrapping the entire document in a fenced code block.
- Begin the document with a direct instruction to continue the work, not commentary about it being a handover.

When the workspace is inside a Git repository, use `git check-ignore` to determine whether `handovers/` is ignored. Do not edit `.gitignore`. If the directory is not ignored, warn the operator that the handover may appear as an untracked file and should not be committed because it can contain machine paths and transient branch state. If the primary workspace is not itself a Git repository, skip this check rather than probing unrelated child repositories.

**In a patch session** (a contained session running `/gc-patch`):

- `<workspace>/handovers/` becomes the task's `shared/handovers/` (`mkdir -p` it if absent). The filename format and the never-overwrite rule are unchanged.
- Skip the Git-ignore check and its warning: `shared/handovers/` is tracked on purpose. `gc record` commits it into the instance with the patch log.
- Do not edit the patch log yourself (the no-edit rule above holds). When the handover is written, the `/gc-patch` session adds `handover: wrote shared/handovers/<file>` to its patch-log entry.
- The opening instruction is one HOST-terminal line, `gc launch <task> patch --new`: the new patch session picks up the one open handover by itself. Say that a second open handover makes it ask instead, and give `Read shared/handovers/<file> and continue the work from it.` as the answer for that case.
- A handover is spent once a patch-log entry says `handover: picked up` it. Never edit a spent handover; write a new one.

After writing, output only:

1. The absolute path of the new handover file.
2. A ready-to-copy opening instruction in the form: `Read <absolute-path> and continue the work from it.`
3. The Git-ignore warning, only when applicable.
