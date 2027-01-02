# Cutting a release — the maintainer's steps

Instances install releases, not commits. `gc update` lists the tags of
the release source (the public template, or a fork or mirror an instance
names in `.gc/settings.json` `"releaseSource"`), installs the newest one
within the instance's major version, and stops with it merged and
uncommitted for the operator to review. A new instance is stamped from
the template's default branch with GitHub's "Use this template". So what
`main` holds, and which tags exist, is exactly what users receive. These
rules keep that true.

## The rules

1. **A release is a tag on the head of its release line**, which is
   `main` for the current major. Name it `vMAJOR.MINOR.PATCH` exactly
   (`v1.0.0`, `v1.4.2`) and annotate it, for example
   `git tag -a v1.4.2 -m "v1.4.2"`. Then push the tag and publish a
   GitHub release from it. Anything else (`v1.5.0-rc1`,
   `1.5.0`, `release-1.5`) is never chosen by `gc update`, which makes a
   pre-release tag safe for testing.
2. **`main` moves only at a release.** Ongoing work lands on a branch,
   and reaches `main` in the same step that tags it: merge, then tag at
   once, so `main` never sits ahead of its newest tag for users. Ongoing
   2.0 work lands on `v2`, cut from `main` at its newest tag (rule 4 says
   which of it may reach `main` before 2.0 ships). A stamp copies `main`
   as it stands. A stamp taken from a commit past the newest tag
   finds no base until a later tag's history contains that commit: until
   then its operator has to name one with `--base`.
3. **A release never changes `instance.md`.** It ships blank and is the
   instance's own file. The update is a three-way merge, so the operator
   would see a conflict in a file the engine has no business touching.
   The same holds, in spirit, for the README files under `domains/` and
   `proposals/`.
4. **2.0 work reaches a 1.x tag only when it only adds things.** A 2.0
   piece that only adds — new files, a new optional behaviour, a new
   read-only mount — may merge to `main` and is tagged as the next
   `v1.x.0` in the same step (rule 2). A piece that changes what `gc`
   enforces at a gate (stages, stamps, lint) or how a container is walled
   (mount permissions) waits on `v2` for `v2.0.0`. Wording conventions
   for how an agent talks to the operator are not such a change. While
   everything on `v2` only adds, `v2` itself can merge into `main`; once
   it holds a piece that waits, it no longer can, and an additive piece
   reaches `main` only from a branch that carries nothing of `v2` that
   `main` lacks. The template's own Ground Control project is to declare
   `base_branch: v2` in its `project.md` once `v2` exists, so tasks start
   from it, while `main` stays the released 1.x line. When 2.0 ships, it is merged to `main` and
   tagged `v2.0.0`. Instances do not take it until their operator runs
   `gc update --major`. A 1.x fix after that is tagged on a `release/1.x`
   branch cut from the last 1.x tag. `gc update` reads tags, not
   branches, so 1.x instances keep receiving it.
5. **Enable immutable releases** in the repository settings (Settings →
   General → Releases). A tag that can be moved can change what an
   instance installs under a name it already trusts.
6. **The repository is flagged as a template** (Settings → General →
   Template repository). Without the flag there is no "Use this template"
   button, which is the only supported install.

## Before tagging

- `python3 tests/test_matrix.py` is green on the commit being tagged.
- The commit's tree is what a stamp will get, including the files a
  stamped instance carries but does not need (`tests/`, `site/`,
  `trials/`, `.github/`). The workflows only run in
  `proletesseract/ground-control`; a fork that wants CI or a site changes
  the repository name in `.github/workflows/`.
- A release that ships a migration lands it on every instance's next
  update. An update refuses while sessions are bound, so say so in the
  release notes.

## What an instance does with a release

`gc update` finds its **base**. Of every commit on the instance branch
whose tree equals the tree of some commit in the release history, it
takes the one whose matching release commit comes latest in the release
history's own ancestry — never by tag version or date. A fresh stamp's
single commit has exactly the stamped tree, so it matches with no help.
gc then makes one local commit holding the release's tree on top of that
base, and merges it with `--no-ff --no-commit`. When the operator
finishes, that local commit becomes part of the instance's history, and
the next update matches it. Where two matching release commits sit on
separate lines (a `release/1.x` beside `main`), neither contains the
other; gc takes the one matched first in the instance's own topological
order, which is normally the line it last installed from. No commit of the template is ever reachable
from an instance branch. The instance keeps no remote for the template,
no ref, and no `FETCH_HEAD`.

Reverting a finished update (`git revert -m 1` of its merge) does not
uninstall the release. Its engine commit is still in the instance's
history, so gc still counts that release as installed: it will not offer
it again, and the next `gc update` brings only newer releases. That is
how git merges behave.

## The staged record

When an update's merge stops, gc writes `gc-update-staged` in the
instance's git directory: the engine commit's sha, a newline, then every
path the merge staged, joined by NUL bytes. `gc update --finish` and
`--abort` read it to tell the update's own changes from anything the
operator staged during the review. Two releases share this file. The
OUTGOING release's gc writes it, and `--finish` and `--abort` run the
INCOMING release's gc, from the merged tree, which reads it. The format
is frozen within a major. A release that changed it would make
`--finish` and `--abort` refuse its own update at best, or let foreign
staged work through at worst. A change waits for a major and must still
read the old form.
