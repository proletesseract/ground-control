"""Rank — Backlog.md's ordinal scheme, band-wise (F7).

Float `order`, step 1000, midpoint insertion; drop at top halves the
first ordinal, drop at bottom appends +1000. A band's display order is
ranked members ascending, then unranked members at the bottom by
created date then filename (D7). All computation runs server-side on
the band's TRUE current members, under the write lock (D12: the
frontend sends where the user dropped; it never does the math).

Anchor validation (RD-M2/R6e): the request carries BOTH neighbors
{preceding, following} as the client displayed them (null = claimed
band extreme). Under the lock the server re-reads the band's true OPEN
members and requires the anchors adjacent in it (the dragged item
excluded) — a null anchor must match the true extreme — else the drop
is refused as "band changed" and the client refreshes. This is what
makes drops onto a FILTERED list safe: hidden neighbors break
adjacency and the server says so, rather than silently reordering.

Format invariant (FM-10): an emitted ordinal must match
schema.ORDER_FORMAT_RE — PyYAML reads exponent forms as strings. Any
candidate that would print otherwise (and any non-positive, non-finite
or epsilon-close midpoint) triggers a band REBALANCE instead:
sequential multiples of 1000 across the band's open members,
needs-repair members skipped, announced to the UI as a toast (AC5's
exemption). The first drag in a band with unranked members backfills
the whole band the same way.
"""
import math
import re

from . import schema, write, yamldoc
from .kinds import backlog

STEP = 1000.0
EPSILON = 1e-6

_ORDER_RE = re.compile(schema.ORDER_FORMAT_RE)


class RankConflict(Exception):
    """The band the client saw is not the band on disk — 409."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def band_members(items, band):
    """The band's OPEN members in display order: ranked ascending, then
    unranked by created/filename. Needs-repair rows are excluded from
    ranking arithmetic but keep their files untouched."""
    member = [i for i in items
              if i["status"] in schema.RANKABLE_STATUSES
              and i["band"] == band
              and not i["needs_repair"]]
    ranked = sorted((i for i in member if i["order"] is not None),
                    key=lambda i: i["order"])
    unranked = sorted((i for i in member if i["order"] is None),
                      key=lambda i: (str(i["fields"].get(
                          schema.F_CREATED, "")), i["filename"]))
    return ranked + unranked


def _format_ok(value):
    return bool(_ORDER_RE.match(yamldoc.format_value(value)))


def _sane(value):
    return (math.isfinite(value) and value > 0 and _format_ok(value))


def rank_drop(project_dir, key, band, preceding, following, base_sha):
    """Apply one drop. Returns {"sha": new sha of the dragged file,
    "announced": bool, "changed": [keys rewritten beyond the dragged
    item]}. Raises RankConflict (409), write.Stale (409),
    write.Tombstone (410), write.RefusedWrite (400)."""
    if band not in schema.PRIORITY_BANDS:
        raise write.RefusedWrite(
            "%r is not a rankable band — give the item a real "
            "priority first" % (band,))

    with write.WRITE_LOCK:
        col = backlog.read_collection(project_dir)
        items = col["items"]
        by_key = {i["key"]: i for i in items}
        item = backlog.require_writable(by_key.get(key), key, "rank")
        if item["status"] not in schema.RANKABLE_STATUSES:
            raise write.RefusedWrite(
                "only %s items rank (this one is %r)"
                % ("/".join(schema.RANKABLE_STATUSES), item["status"]))
        if item["band"] == schema.OTHER_BAND:
            raise write.RefusedWrite(
                "the %r band is render-only — give the item a real "
                "priority first" % schema.OTHER_BAND)
        if item["sha"] != base_sha:
            raise write.Stale(
                *write.read_current(backlog.item_path(project_dir, key)))

        order = band_members(items, band)
        order_wo = [i for i in order if i["key"] != key]
        pos = _anchor_position(order_wo, preceding, following)

        candidate = _candidate(order_wo, pos)
        announced = candidate is None
        changed = []
        if candidate is None:
            # Backfill/rebalance: sequential 1000s across the band with
            # the dragged item at its slot. Each file written through
            # the fresh-read-under-lock path (RD-M3).
            final = order_wo[:pos] + [item] + order_wo[pos:]
            for n, member in enumerate(final):
                value = STEP * (n + 1)
                if member["key"] == key:
                    candidate = value
                    continue
                _set_order(project_dir, member["key"], value)
                changed.append(member["key"])

        changes = {schema.F_ORDER: candidate}
        if item["band"] != band:
            changes[schema.F_PRIORITY] = band  # cross-band drop (R6)
        new_sha = write.update(
            backlog.item_path(project_dir, key), item["sha"], changes)
        return {"sha": new_sha, "announced": announced, "changed": changed}


def _anchor_position(order_wo, preceding, following):
    """The insertion index the anchors name in the band list WITHOUT
    the dragged item, after validating them against it."""
    if preceding is None and following is None:
        if order_wo:
            raise RankConflict(
                "band is not empty — anchors name no position")
        return 0
    if preceding is None:
        if not order_wo or order_wo[0]["key"] != following:
            raise RankConflict("band changed: %r is not at the top"
                               % following)
        return 0
    if following is None:
        if not order_wo or order_wo[-1]["key"] != preceding:
            raise RankConflict("band changed: %r is not at the bottom"
                               % preceding)
        return len(order_wo)
    keys = [i["key"] for i in order_wo]
    try:
        pi = keys.index(preceding)
    except ValueError:
        raise RankConflict("band changed: %r is no longer in the band"
                           % preceding)
    if pi + 1 >= len(keys) or keys[pi + 1] != following:
        raise RankConflict(
            "band changed: %r and %r are no longer adjacent"
            % (preceding, following))
    return pi + 1


def _candidate(order_wo, pos):
    """The insertion ordinal, or None when the band needs a backfill/
    rebalance instead: an unranked neighbor, no headroom, or a value
    the format invariant refuses."""
    prev_o = order_wo[pos - 1]["order"] if pos > 0 else None
    next_o = order_wo[pos]["order"] if pos < len(order_wo) else None
    if pos > 0 and prev_o is None:
        return None  # unranked neighbor -> backfill
    if pos < len(order_wo) and next_o is None:
        # dropping above the unranked block: append-after-last-ranked
        # only when the preceding neighbor is ranked; else backfill
        if prev_o is not None:
            value = prev_o + STEP
            return value if _sane(value) else None
        return None
    if prev_o is None and next_o is None:
        return STEP  # empty band
    if prev_o is None:
        value = next_o / 2
    elif next_o is None:
        value = prev_o + STEP
    else:
        if next_o - prev_o <= EPSILON:
            return None
        value = prev_o + (next_o - prev_o) / 2
    return value if _sane(value) else None


def _set_order(project_dir, key, value):
    """Server-initiated ordinal write during backfill/rebalance: fresh
    read under the (already held) lock, no client sha involved."""
    path = backlog.item_path(project_dir, key)
    _, sha = write.read_current(path)
    write.update(path, sha, {schema.F_ORDER: value})
