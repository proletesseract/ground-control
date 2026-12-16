"""Backlog TEMPLATE.md: the `bar:`, `lane:` and `epic:` comments say what GC-014 made true.

GC-014 moved sizing out of `gc new`. An item's `bar:` is now a DEFAULT that
the plan gate confirms and `gc round close --bar` can move, and its `lane:`
is no longer read by `gc new` at all. The schema contract every instance
carries — `backlog/TEMPLATE.md`, a one-time copy taken at project creation
(0003's docstring has the why) — still says the opposite of two of them, and too little about the third:

    bar:   "Read by `gc new`, and re-examined at promotion. Defaults to
            hardened."  The default is `solid` (gclib.DEFAULT_BAR), and
            the bar is decided at the plan gate.
    lane:  "full = scoping/design/build/review, small = plan/build/review"
            — a choice `gc new` no longer asks for.
    epic:  "`gc status --epic <id>` rolls up every item carrying it" —
            and nothing more, though on a task's candidate the field now
            makes it a MEMBER that `gc promote --epic` publishes and the
            decompose close waits on.

Each block is replaced ONLY where it still equals what we shipped — 0003's
equality rule, on 0003's own `key_entry` and `replace_key_block` (loaded
from that frozen module, never restated). A block a human edited is
reported and left alone; a block already canonical is a silent no-op, so a
re-run changes nothing. A missing key is reported: every block is part of
the contract, and 0003 inserted `bar:` and `epic:` where they were absent.

TEMPLATE.md only — never an item, never `backlog/resolved/` (0002's frozen
history). An item's own `lane:` value is history that `gc new` ignores and
`remove-lanes-entirely` removes.

The engine's `docs/backlog-item-template.md` carries exactly these blocks;
the matrix pins both against `TEMPLATE_BLOCKS`, overlaid on 0003's.
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gclib  # noqa: E402

DESCRIPTION = ("backlog TEMPLATE.md: bar is a plan-gate default; lane is "
               "ignored; epic makes a candidate a member")

_spec = importlib.util.spec_from_file_location(
    "gc_migration_0003", str(Path(__file__).with_name("0003_backlog_schema.py")))
_m3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m3)

BAR_BLOCK = """\
bar: solid                       # ship | solid | hardened — how high the
                                 # finish line is for the task this becomes.
                                 # A DEFAULT: `gc new` reads it, the plan
                                 # gate confirms it, and `gc round close
                                 # --bar` moves it at any close. Absent
                                 # means solid."""

LANE_BLOCK = """\
lane: full                       # LEGACY, ignored by `gc new`; removed by
                                 # remove-lanes-entirely. Every task now
                                 # runs plan -> (spike) -> build -> review,
                                 # and its size is decided at the plan gate."""

EPIC_BLOCK = """\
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
                                 # One string, one meaning each."""

SHIPPED_LANE = """\
lane: full                       # full  = scoping/design/build/review
                                 # small = plan/build/review (bug fixes,
                                 #         small well-understood changes)"""

# key, the canonical block, the one shipped entry it may replace. ONE
# table (0003's lesson: two tables for one set of keys drift).
ARMS = (
    ("bar", BAR_BLOCK, dict(_m3.NEW_FIELDS)["bar"]),
    ("lane", LANE_BLOCK, SHIPPED_LANE),
    ("epic", EPIC_BLOCK, dict(_m3.NEW_FIELDS)["epic"]),
)

# The canonical blocks this migration writes, by key. The matrix overlays
# them on 0003's set: the doc and every migrated instance carry these.
TEMPLATE_BLOCKS = tuple((k, b) for k, b, _ in ARMS)


def _entry_of(block):
    return _m3._entry(block.splitlines())


def _migrate_template(tmpl, report):
    if tmpl.is_symlink():
        report.needs_attention(tmpl, "symlink — not followed")
        return
    text = tmpl.read_text()  # host-io: migrations run with zero live bindings
    if gclib.split_frontmatter(text)[0] is None:
        report.needs_attention(
            tmpl, "no leading `---` frontmatter block — update the `bar:`, "
                  "`lane:` and `epic:` comments by hand")
        return
    done = []
    for key, block, shipped in ARMS:
        entry = _m3.key_entry(text, key)
        if entry is None:
            report.needs_attention(
                tmpl, "no `%s:` line — the schema contract's %s block must "
                      "be restored by hand from docs/backlog-item-template.md"
                      % (key, key))
            continue
        if entry == _entry_of(block):
            continue
        if entry != _entry_of(shipped):
            report.needs_attention(
                tmpl, "`%s:` does not match the entry gc shipped — it has "
                      "been edited, so it is left alone; bring it in line "
                      "with docs/backlog-item-template.md by hand" % key)
            continue
        text = _m3.replace_key_block(text, key, block)
        done.append("%s: comment" % key)
    if done:
        report.edit(tmpl, text, "; ".join(done))


def migrate(root, report):
    for proj in gclib.iter_project_dirs(Path(root)):
        tmpl = proj / "backlog" / "TEMPLATE.md"
        # Absence was 0003's to report (it ran first, in the same update);
        # saying it twice adds nothing.
        if not (tmpl.is_file() or tmpl.is_symlink()):
            continue
        try:
            _migrate_template(tmpl, report)
        except Exception as e:
            report.needs_attention(tmpl, "could not migrate (%s) — fix the "
                                         "`bar:`/`lane:`/`epic:` comments by "
                                         "hand" % e)
