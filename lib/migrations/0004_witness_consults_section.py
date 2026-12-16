"""Open round docs get a stub `## Witness consults` section.

Witness sessions add `## Witness consults` to the reasoning-family artifact lint,
unconditionally — a round says what it did with its predecessor, and a round
with no witness says that in one line. Unconditional is right going forward,
but it is a BREAKING change for rounds already open: their authors could not
have known about a section that did not exist when they wrote, and on an
approve close `gc round close` would refuse a doc for a shape nobody could
have anticipated.

Worse for a round that is already frozen (its gate doc exists): the author
cannot add the heading at all, so the close has no in-band fix and the only
exit is `gc override`. This migration runs host-side with zero live bindings,
so it can write a frozen doc — the freeze guards contained sessions, not a
migration.

Scope is deliberately narrow: each task's CURRENT round doc, and only when
the section is absent. Frozen rounds of PAST stages are history and are never
touched — nothing will lint them again. Versions (`v2.md`) are not touched
either: the reasoning-family lint reads the v1 `round.md`, so that is the only
file that needs the heading.

New tasks need nothing from this: their sessions run under the updated skills
and constitution and write the section themselves.

Safe to repeat: a doc that already has the section no-ops.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gclib  # noqa: E402

DESCRIPTION = "stub `## Witness consults` in open round docs"

# Written in the exact form the lint and the constitution prescribe — the
# `No witness, because <case>` declaration — rather than an "n/a". This stub
# will be the most-copied example of the section that exists, so it models the
# real thing (critique-rederive 7).
STUB = (
    "\n## Witness consults\n\n"
    "No witness, because this round was already open when witness sessions\n"
    "landed (GC-007): no predecessor was captured while it ran, and the\n"
    "mechanism did not exist to consult one.\n"
)


def _migrate_task(task_dir, report):
    state = gclib.load_state(task_dir)
    stage = state.get("stage")
    if not stage or stage == "closed":
        return  # no open round to lint
    # Built from `round_dir` rather than `round_doc_path`: the latter returns
    # an AgentPath, whose whole point is that it cannot be handed to `open`,
    # and stringifying one to get around that is the escape the io lint
    # exists to catch. A migration runs host-side against a tree with no live
    # bindings, so a plain Path is the honest type here.
    path = gclib.round_dir(task_dir, stage, state.get("round"), state) / "round.md"
    if not path.is_file():
        # Round dir scaffolded, doc not written yet. Usually benign — the
        # author writes it under the new skills, which carry the section. The
        # residual case is a session launched BEFORE the update and still
        # live: it holds the OLD skills, writes its doc after this migration
        # has already run, and meets the new lint at close. That close refuses
        # rather than deadlocks — the message names the literal declaration
        # that satisfies it — so the cost is one line, not a lost round.
        return
    if path.is_symlink():
        report.needs_attention(path, "symlink — not followed")
        return
    text = path.read_text()  # host-io: migrations run with zero live bindings
    if gclib._has_section(text, r"Witness consults"):
        return
    body = text if text.endswith("\n") else text + "\n"
    # BEFORE the Handoff, not appended. The constitution says every round doc
    # ends with its Handoff, and a migration that fixes one rule by breaking
    # another has not finished the job (critique-verify 11). Anchored on the
    # heading at line start — a backtick-quoted `## Handoff` in prose is
    # common in these docs, and matching one would splice the stub into the
    # middle of a sentence.
    m = re.search(r"^##\s+Handoff\b", body, re.MULTILINE | re.IGNORECASE)
    fixed = (body[:m.start()] + STUB.lstrip("\n") + "\n" + body[m.start():]
             if m else body + STUB)
    report.edit(path, fixed,
                "added stub `## Witness consults` (round predates witness sessions)")


def migrate(root, report):
    for task_dir in gclib.iter_task_dirs(Path(root)):
        # Per-TASK fault isolation, 0002's convention: one unreadable
        # state.yaml is that task's attention line, not a mid-sweep
        # traceback that names no task and strands the whole migration.
        try:
            _migrate_task(task_dir, report)
        except Exception as e:
            report.needs_attention(task_dir, "could not migrate (%s) — add a "
                                             "`## Witness consults` section by "
                                             "hand before closing" % e)
