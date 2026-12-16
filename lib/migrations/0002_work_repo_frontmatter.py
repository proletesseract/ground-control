"""project.md grows `work_repo:` frontmatter; per-item `repo:` keys die.

GC-006 replaces per-task repo declarations (`--repo`, backlog-item
`repo:`/`repos:` frontmatter) with ONE source: the project's `work_repo:`
frontmatter, which `gc new` clones per task. This migration completes the
format cut (D1 — eliminated, not deprecated):

    project.md with a `## Repos` table   -> `work_repo:` frontmatter written
                                            from the table's single backticked
                                            path; the section heading is
                                            marked superseded
    backlog/<item>.md with `repo:`/
    `repos:` frontmatter                 -> key stripped (TEMPLATE.md too)
    backlog/resolved/                    -> untouched, frozen history

Per FILE by pattern, never per task (0001's convention). Anything this
cannot parse — zero or several backticked paths under `## Repos`, a
`repos:` list value, a symlinked file — is flagged `needs_attention`
rather than guessed at. In-flight tasks are grandfathered in place: their
state.yaml already names its repo, and the runner refuses to run with
live bindings anyway.

Safe to repeat: a project.md that already has `work_repo:` and an item
with no `repo:` key both no-op.

Line endings, declared (F21): both readers here are TEXT-mode
(`read_text`, universal newlines), so a CRLF file is repaired at read —
its frontmatter is recognized — and any file this migration EDITS is
written back LF-normalized (the project.md arm additionally rebuilds
lines via splitlines + join). Pre-existing behavior, now said out loud;
files the migration does not edit keep their endings byte-exact.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gclib  # noqa: E402

DESCRIPTION = "project work_repo: frontmatter; per-item repo: keys stripped"

# A backticked token under `## Repos` that reads as a filesystem path.
# Deliberately no markdown-table grammar: the ONE thing this extracts is
# "the single path the section names", and a section it cannot read that
# way is a human's call.
_TICKED_RE = re.compile(r"`([^`\n]+)`")


def _repos_section(text):
    """(start, end) line indexes of the `## Repos` section, or None."""
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if start is None:
            if re.match(r"^##\s+Repos\b", ln):
                start = i
        elif ln.startswith("## "):
            return start, i
    return (start, len(lines)) if start is not None else None


def _migrate_project_md(pm, report):
    # Checked here AS WELL AS in Report.edit's shared predicate: a
    # DANGLING link is not is_file(), so without this arm it would be
    # skipped in SILENCE — the one outcome a migration must never have.
    if pm.is_symlink():
        report.needs_attention(pm, "symlink — not followed")
        return
    text = pm.read_text()  # host-io: migrations run with zero live bindings — no agent to race
    # The RAISING grammar, not the swallowing wrapper: a broken/scalar
    # block would otherwise read as {} here, the migration would append
    # `work_repo:` into the still-broken block, and the round-trip check
    # below would blame the PATH ("quote it") for a defect of the BLOCK
    # — a wrong-cause diagnosis at the one moment the right one is free
    # (build r3 critique, simplify 5).
    try:
        fm = gclib._frontmatter_mapping(text, pm)
    except ValueError as e:
        report.needs_attention(pm, str(e))
        return
    if fm.get("work_repo"):
        return  # already in the new shape
    span = _repos_section(text)
    if span is None:
        return  # no `## Repos` — a repo-less project is a legitimate shape
    lines = text.splitlines()
    section = "\n".join(lines[span[0]:span[1]])
    paths = [t for t in _TICKED_RE.findall(section)
             if "/" in t or t.startswith("~")]
    if len(paths) != 1:
        report.needs_attention(
            pm, "`## Repos` names %d backticked path(s) — write "
                "`work_repo:` frontmatter by hand (1 project = 1 work repo)"
                % len(paths))
        return
    lines[span[0]] = "## Repos (superseded — see `work_repo:` frontmatter)"
    new_text = gclib.set_frontmatter(
        "\n".join(lines) + ("\n" if text.endswith("\n") else ""),
        {"work_repo": paths[0]})
    # The path came out of a human-written table cell; set_frontmatter
    # emits it raw. VERIFY the round trip rather than enumerating YAML's
    # significant characters (an allowlist inside a permissive grammar is
    # the pattern this task deletes): if the written line would not parse
    # back to the same value, the config would be present, look right,
    # and be DEAD — refuse rather than guess (build r1 critique,
    # simplify F13 / refute 6).
    if gclib.parse_frontmatter(new_text).get("work_repo") != paths[0]:
        report.needs_attention(
            pm, "the table path %r does not survive a YAML frontmatter "
                "round trip — write `work_repo:` by hand (quote it)"
                % paths[0])
        return
    report.edit(pm, new_text, "work_repo: %s" % paths[0])


def _migrate_backlog_item(item, report):
    # Same dangling-link rationale as _migrate_project_md.
    if item.is_symlink():
        report.needs_attention(item, "symlink — not followed")
        return
    text = item.read_text()  # host-io: migrations run with zero live bindings — no agent to race
    new_text, removed, odd = gclib.delete_frontmatter_keys(
        text, ("repo", "repos"))
    if odd:
        report.needs_attention(
            item, "`%s:` frontmatter is not a plain single-line key — "
                  "delete it by hand (the work repo now comes from the "
                  "project's `work_repo:`)" % "`/`".join(odd))
    if removed:
        report.edit(item, new_text,
                    "stripped retired `%s:` key(s)" % "`/`".join(removed))


def migrate(root, report):
    root = Path(root)
    for proj in gclib.iter_project_dirs(root):
        pm = proj / "project.md"
        if pm.is_file() or pm.is_symlink():
            _one_file(pm, _migrate_project_md, report)
        backlog = proj / "backlog"
        if backlog.is_dir():
            # Top level only: backlog/resolved/ is frozen history.
            for item in sorted(backlog.glob("*.md")):
                _one_file(item, _migrate_backlog_item, report)


def _one_file(path, fn, report):
    # Per-FILE fault isolation: an unreadable file (bad encoding, perms)
    # is that file's attention line, never a mid-sweep traceback that
    # names no file and strands the whole migration.
    try:
        fn(path, report)
    except Exception as e:
        report.needs_attention(path, "could not migrate (%s) — fix by "
                                     "hand" % e)
