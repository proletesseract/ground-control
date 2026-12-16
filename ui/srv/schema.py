"""The UI's owned field knowledge — and nothing else's.

Layering contract: frontmatter-schema and
status-folder knowledge lives HERE, once. Every other srv module
imports these constants, and the client's vocabulary — fields, enums,
bands, WRITE ROLES (editable fields, lifecycle actions, rankable
statuses) — arrives in the collection payload's schema block
(`schema_block()`), so the frontend re-derives no server policy.
What `test_schema.py` enforces by grep: the status-folder literals
live here only, api.py opens no files, fetch lives in api.ts only,
and no field-name/enum literal appears in frontend src outside its
documented display-label exemptions (critique r1 B3 — the earlier
claim here was broader than the instrument; both now say the same
thing).

Drift stance: the schema is HUMAN-authoritative — the distributed
template is `docs/backlog-item-template.md` (instances carry it as
`backlog/TEMPLATE.md`), and this module mirrors it. Where the two ever
disagree, the template wins and this file is the bug. Unknown/legacy keys in real items are always preserved
untouched on read AND write (R7, F13).

Status semantics are the ENGINE's, not ours: the enum, terminal sets,
legacy grammars (`merged -> x`, bare `done`, trailing `# -> task`
comments) and pointer fields all come from gclib — one vocabulary, one
reading, every consumer (gclib.backlog_disposition is the one reader of
the legacy grammars).
"""
from . import _LIB  # noqa: F401  (package import performs the gclib bootstrap)
import gclib

# ---------------------------------------------------------------- fields ----

F_STATUS = "status"
F_PRIORITY = "priority"
F_LANE = "lane"
F_SPAWNED_BY = "spawned_by"
F_RELATED = "related"
F_TICKET = "ticket"
F_BRANCH = "branch"
F_CREATED = "created"
F_EPIC = "epic"
F_BAR = "bar"
F_ORDER = "order"
F_READINESS = "readiness"
F_PROMOTED_TO = "promoted_to"
F_SUPERSEDED_BY = "superseded_by"

# Tiered exactly as the template tiers them (F39).
REQUIRED_FIELDS = (F_STATUS,)
RECOMMENDED_FIELDS = (F_PRIORITY, F_LANE)
OPTIONAL_FIELDS = (
    F_SPAWNED_BY, F_RELATED, F_TICKET, F_BRANCH, F_CREATED,
    F_EPIC, F_BAR, F_ORDER, F_READINESS, F_PROMOTED_TO, F_SUPERSEDED_BY,
)
ALL_FIELDS = REQUIRED_FIELDS + RECOMMENDED_FIELDS + OPTIONAL_FIELDS

# What a field-edit PUT may touch. Status changes ride lifecycle only
# (RD-M4), and the DISPOSITION POINTERS travel with the status they
# annotate (verb-aligned pairs — a hand-split pair like
# `status: open` + `superseded_by: x` is exactly the incoherent state
# gc's grammar exists to prevent), so all three are excluded. Unknown
# keys are preserved on disk and read-only in the UI (R7/F13).
WRITABLE_FIELDS = tuple(
    f for f in ALL_FIELDS
    if f not in (F_STATUS, F_PROMOTED_TO, F_SUPERSEDED_BY))

# The rank invariant (FM-10): an emitted `order:` value must read back
# as a plain decimal — PyYAML loads exponent forms like `5e-7` as
# STRINGS. Shared by rank.py (which rebalances instead of emitting a
# violator) and write.py (which refuses a direct edit that would).
ORDER_FORMAT_RE = r"^\d+(\.\d+)?$"

# ----------------------------------------------------------------- enums ----

STATUSES = tuple(gclib.BACKLOG_STATUSES)
TERMINAL_STATUSES = tuple(gclib.BACKLOG_ALL_TERMINAL)
POINTER_FIELDS = dict(gclib.BACKLOG_POINTER_FIELDS)
# Exactly what `gc backlog add --lane` accepts: the routed key is internal
# and argparse refuses it, so offering it here fails the create.
LANES = tuple(l for l in gclib.LANES if l != gclib.ROUTED_LANE)
BARS = tuple(gclib.BARS)

# Priority is FREE TEXT by the template's own stance: values outside the
# bands render in a visible "other" band and are never rewritten silently.
PRIORITY_BANDS = ("high", "medium", "low")
OTHER_BAND = "other"
ALL_BANDS = PRIORITY_BANDS + (OTHER_BAND,)

READINESS_VALUES = ("draft", "ready")
READINESS_DEFAULT = "draft"  # ABSENT means draft (D8)

# ---------------------------------------------------------- names, paths ----

BACKLOG_DIR = "backlog"


def is_non_item_name(name):
    """Name-based exclusion (F3): backlog governance files (TEMPLATE.md /
    README.md, case-folded — gclib's rule) and `_`-prefixed notes are not
    items. Name-based on purpose: TEMPLATE.md PARSES as a conforming open
    item, so a parse-based filter renders the template as a row."""
    return gclib.is_backlog_governance_name(name) or name.startswith("_")


# ------------------------------------------------------- status folders ----

# Lifecycle vocabulary: action -> (required current status, resulting
# status). Lives HERE, not in lifecycle.py, so schema_block can ship
# which actions apply to which status without an import cycle — the
# client renders buttons from the block, never from its own status
# knowledge (critique r1 B3).
LIFECYCLE_TRANSITIONS = {
    "resolve": ("open", "resolved"),
    "drop": ("open", "dropped"),
    "revive": ("dropped", "open"),
}

# The UI keeps location in agreement ONLY for statuses it writes (D11):
# resolve -> resolved/, drop -> dropped/, revive -> the root. Statuses gc
# stamps (promoted, superseded) are NEVER relocated by the UI, wherever
# they sit — stamp-in-place is current engine behaviour (F40), and the
# placement rule for those belongs to staging-and-promote's design gate.
UI_WRITTEN_STATUSES = ("open", "resolved", "dropped")
_STATUS_FOLDERS = {"open": "", "resolved": "resolved", "dropped": "dropped"}

# Which statuses rank. STATED, never derived: the earlier "every status
# but the terminal ones" derivation shipped `promoted` too (gclib keeps it
# out of BACKLOG_TERMINAL on purpose) while rank.py refused it — a drag
# affordance whose every drop 400'd (review r1 finding 1). rank.py
# membership-tests THIS and schema_block ships it verbatim.
RANKABLE_STATUSES = ("open",)


def status_folder(status):
    """The backlog-relative folder the UI keeps this status in, or None
    for statuses whose placement the UI does not own. `""` is the root."""
    return _STATUS_FOLDERS.get(status)


# ------------------------------------------------------- client payload ----

def schema_block():
    """The client's entire field vocabulary, shipped in every collection
    payload. Widgets render from THIS — the frontend hardcodes no field
    name, enum value, band or default (AC14; D12's logic-stays-server-side
    line)."""
    return {
        "fields": {
            "required": list(REQUIRED_FIELDS),
            "recommended": list(RECOMMENDED_FIELDS),
            "optional": list(OPTIONAL_FIELDS),
        },
        "enums": {
            F_STATUS: list(STATUSES),
            F_LANE: list(LANES),
            F_BAR: list(BARS),
            F_READINESS: list(READINESS_VALUES),
        },
        "bands": list(ALL_BANDS),
        "priority_bands": list(PRIORITY_BANDS),
        "other_band": OTHER_BAND,
        "readiness_default": READINESS_DEFAULT,
        "terminal_statuses": list(TERMINAL_STATUSES),
        "pointer_fields": POINTER_FIELDS,
        "ui_written_statuses": list(UI_WRITTEN_STATUSES),
        # Write ROLES, stated by the server so the client never
        # re-derives policy (critique r1 B3): which fields get editors
        # (order is server-writable but rank-owned, so it is stated
        # read-only here), which lifecycle actions apply per status,
        # and which statuses rank at all.
        "editable_fields": [f for f in WRITABLE_FIELDS if f != F_ORDER],
        "lifecycle_actions": {
            status: sorted(a for a, (req, _) in
                           LIFECYCLE_TRANSITIONS.items() if req == status)
            for status in sorted({req for req, _ in
                                  LIFECYCLE_TRANSITIONS.values()})},
        "rankable_statuses": list(RANKABLE_STATUSES),
    }
