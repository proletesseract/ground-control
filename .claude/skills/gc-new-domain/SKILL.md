---
name: gc-new-domain
description: Set up a new Ground Control domain via a guided interview — drafts domain.md + policy.yaml (+ repos.yaml) for `gc create`. Usage: /gc-new-domain [name]
---

# New domain setup — interview

(If this is a brand-new sphere of work, consider whether it belongs in the
current instance or its own: instances are ownership boundaries, named
`gc-<domain>` by convention. One instance may hold several domains that
share an owner.)

A domain holds what is true across EVERY project in a sphere of work, and
its policy.yaml is where the sharpest safety rules are written down. Be
exact with the operator about where they hold: in a HOST Claude Code
session in this instance the project's hook (`bin/gc-hook`) enforces
them, and in every other host session on the machine the global safety
hook does, if it is installed (README, "Global safety hook"). Inside a
container the wall is the mount set: a path that is not mounted cannot
be touched, but `policy.yaml` is not read there, so a never-touch path
inside a mounted repo is not blocked, and nothing checks
`never_mutate_patterns`. The bar for domain.md content: *true for every project in the
domain, and dangerous or expensive not to know.* Everything else belongs in
a project.md.


**How to ask and hand over.** Every choice is a numbered list in the
chat ("1. … 2. …"), answered with a number; never the built-in options
picker, which does not behave the same across agent CLIs and can time
out. Give the operator one command per reply, in its own code block,
and wait for its output before giving the next.

## Interview the operator

1. **What sphere of work is this?** (e.g. "platform work at your company",
   "personal projects".) One paragraph.
2. **Safety rules — the hard ones first.** What must NEVER happen here?
   For each, decide together whether a policy rule can express it:
   - Paths that must never be written → `policy.yaml: never_touch_paths`
     (absolute paths).
   - Org/environment identifiers that must never appear in mutating API/CLI
     calls → `policy.yaml: never_mutate_patterns` (regex, matched against
     Bash commands that look like mutations).
   - Rules that need judgment (e.g. "always ask before probing a live API")
     → domain.md prose, stated as MUST with the reason.
   - For any rule that must hold during stage work, the protection is
     what the container is given: don't make the path a work repo or
     reference (so it is never mounted), and don't put the credential
     for the protected system in the domain's `.env`. The `policy.yaml`
     entry guards host sessions only.
3. **Cross-project conventions** — git/branch/commit norms, auth patterns
   (e.g. which token types work where), review culture.
4. **The ecosystem catalog** — `repos.yaml`: every known repo in the sphere
   (`path`, `is`, `use_when`) plus a `github_orgs:` header (org name + one
   `is` line each) so recon can discover what's NOT on disk via
   `gh repo list`/`gh search`. Write `is` and `use_when` as `>-` folded
   blocks, one-liners included — prose in a plain scalar breaks the file
   on a stray `: ` or ` #`. This is the directory projects select their
   `references.yaml` from — the map, not the desk. Prose orientation (the
   cross-repo trails) stays in domain.md.
5. **Memory import** — walk through the operator's existing memories/CLAUDE.md for
   this sphere together; port durable safety rules and conventions, leave
   session-specific state behind.

## Scaffold — you draft, the operator creates

Every file here is governance, and the hook refuses your write to it
whether or not it exists yet. Do not try `domains/<name>/` and do not
ask for hooks to be switched off: draft into a staging directory, and
the operator creates the domain with one `gc create` command.

1. Make the staging directory: `mktemp -d -t gc-create-<name>.XXXXXX`.
2. Write the drafts there, at exactly these names and no others —
   `gc create` refuses the whole set if anything else is in it:

   ```
   <staging>/
     domain.md      ← the interview's output (required)
     policy.yaml    ← required; only these keys, as BLOCK lists (the
                      machine-wide safety hook reads no other form):
                      never_touch_paths:
                        - /absolute/path
                      never_mutate_patterns:
                        - 'regex'
                      allowed_aws_profiles:
                        - profile        (Bedrock launches only)
                      `{}` if the domain has no hard rules yet
     repos.yaml     ← the ecosystem catalog (optional, a mapping)
   ```

3. Show each file in full for conversational sign-off; revise in place.
4. End by giving the operator the command, to run as a `!` line in this
   session (it runs at the instance root):

   ```
   ! bin/gc create <name> --from <staging>
   ```

   It checks the drafts (a misspelt policy key, a relative path, a
   broken regex or a list the safety hook would misread is refused, not
   ignored), prints the exact bytes and a hash, and writes nothing. In a
   terminal it would ask `y`; a `!` line has no terminal, so it prints a
   `--confirm <hash>` line instead, and that second command writes and
   commits ("domain <name> created"). Say BEFORE the first run that this is two commands by design (look,
   then confirm), and give the second, once the first has run, as a ready `!` line
   with the hash filled in.
   If it refuses, fix the draft and print the command again.

If the domain has a `never_touch_paths` entry, verify it here, in this
host session: have the operator watch you attempt a write to that path —
the hook should block it. A safety rule that hasn't been seen firing is a
hope, not a rule. (It proves the host guard only; see the top of this
skill for what holds inside a container.) Next: `/gc-new-project`.
