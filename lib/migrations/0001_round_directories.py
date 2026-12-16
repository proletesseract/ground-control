"""Rounds become DIRECTORIES; facts/decisions move to shared/.

    stages/<NN-stage>/rounds/rN.md              -> rounds/rN/round.md
    stages/<NN-stage>/rounds/rN-gate.md         -> rounds/rN/gate.md
    stages/<NN-stage>/rounds/rN-v<K>.md         -> rounds/rN/v<K>.md
    stages/<NN-stage>/rounds/rN-critique-<x>.md -> rounds/rN/critique-<x>.md
    <task>/facts.md, <task>/decisions.md        -> <task>/shared/

and creates shared/{proposals,backlog-candidates}/.

Per FILE by pattern, never per task (F13). GC-000 is the case that settles
this: it has no facts.md or decisions.md and carries legacy `braindump/`
and `plan/` directories, but its round file matches the pattern and moves
like any other. A per-task special case would have had to know about it;
a per-file rule does not.

Everything else keeps today's path — brief.md, state.yaml, and the
promoted `stages/<NN-stage>.md` contracts, which are already read-only
siblings of the round directories (D2).

Safe to repeat: a file already at its destination no longer matches the old
pattern, so a fully-migrated tree gives a no-op run. A HALF-migrated tree —
what an interrupted run leaves — can still have a stale flat `r1.md` beside
a good `r1/round.md`, and there `Report.move` refuses rather than renaming
over it. Idempotence is not assumed; the destination check enforces it.
"""
import re
import sys
from pathlib import Path

# The runner puts lib/ on sys.path before loading this module; import the
# subdirectory list rather than repeating it, so a fourth shared/ folder
# added later cannot be created for new tasks but missed for migrated ones.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gclib import SHARED_SUBDIRS  # noqa: E402

DESCRIPTION = "rounds become directories; facts/decisions move to shared/"

# The OLD flat grammar. Anchored to the whole filename so a name it does not
# recognise is reported rather than moved somewhere arbitrary — an
# unrecognised artifact under rounds/ is exactly the case the new grammar
# refuses loudly rather than treating as unfrozen (F21).
_OLD_RE = re.compile(r"^r(\d+)(?:-(gate|v(\d+)|critique-[A-Za-z0-9._-]+))?\.md$")
# A directory already in the new shape. Anything else under rounds/ — a
# stray directory, a symlink, an unrecognised filename — is REPORTED rather
# than skipped, because after this migration the new grammar refuses writes
# to it, and a path that has silently become unwritable is the kind of
# surprise a migration exists to prevent.
_ROUND_DIR_RE = re.compile(r"^r(\d+)$")


def _dest_name(m):
    """New filename inside rounds/rN/ for an old flat artifact."""
    suffix = m.group(2)
    if suffix is None:
        return "round.md"
    if suffix == "gate":
        return "gate.md"
    if suffix.startswith("critique-"):
        return suffix + ".md"
    return "v%d.md" % int(m.group(3))


def migrate(root, report):
    root = Path(root)
    for state_file in sorted(root.glob("domains/*/projects/*/tasks/*/state.yaml")):
        task_dir = state_file.parent

        # --- shared/: facts.md + decisions.md, and the two new subdirs ---
        shared = task_dir / "shared"
        for name in ("facts.md", "decisions.md"):
            src = task_dir / name
            if src.is_symlink():
                # Never followed, and never silent. A migration that skips a
                # path without saying so is indistinguishable from one that
                # had nothing to do — and this is the ledger, the task's
                # source of truth. Moving it would relocate the LINK, leaving
                # facts.md pointing out of the instance from its new home.
                report.needs_attention(src, "symlink — not followed; the fact ledger "
                                 "must be a real file, resolve it by hand")
            elif src.is_file():
                report.move(src, shared / name)
        for sub in SHARED_SUBDIRS:
            d = shared / sub
            if not d.exists():
                report.add(d)

        # --- rounds: flat files -> per-round directories ---
        for rounds_dir in sorted(task_dir.glob("stages/*/rounds")):
            if not rounds_dir.is_dir():
                continue
            for p in sorted(rounds_dir.iterdir()):
                if p.is_symlink():
                    report.needs_attention(p, "symlink — not followed; a round artifact "
                                   "is a real file")
                    continue
                if p.is_dir():
                    if not _ROUND_DIR_RE.match(p.name):
                        report.needs_attention(p, "directory under rounds/ that is not "
                                       "r<N> — the new layout has no place "
                                       "for it")
                    continue  # already a round directory — nothing to do
                m = _OLD_RE.match(p.name)
                if not m:
                    report.needs_attention(p, "not a recognised round artifact name — "
                                   "move it by hand or delete it")
                    continue
                dest = rounds_dir / ("r%d" % int(m.group(1))) / _dest_name(m)
                report.move(p, dest)
