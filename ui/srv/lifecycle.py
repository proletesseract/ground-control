"""Lifecycle — every UI status change, as one unit (RD-M4).

Scope is D11's: the UI writes and relocates ONLY its own statuses —
resolve (open -> resolved/), drop (open -> dropped/), revive (dropped
-> open, back to the root, order cleared — RD-N5). Statuses gc stamps
(promoted, superseded) are never written or relocated here, wherever
they sit; their placement belongs to staging-and-promote's design
gate.

Order of operations, stated: STATUS FIRST, then the move — a crash
between the two leaves a location-mismatched file that still renders
under its status filter (status authoritative, tolerate-on-read — R7)
and that `normalize` repairs. Normalize is the collection scan the UI
offers when a mismatch is detected, restricted to the same D11 scope.
"""
import os
from pathlib import Path

from . import schema, write
from .kinds import backlog

# action -> (required current status, resulting status). The table
# lives in schema (the vocabulary module ships it to the client in the
# schema block); this alias keeps lifecycle the module that ACTS on it.
TRANSITIONS = schema.LIFECYCLE_TRANSITIONS


class Collision(Exception):
    """The destination filename already exists — 409."""

    def __init__(self, target):
        super().__init__("target exists: %s" % target)
        self.target = target


def act(project_dir, key, action, base_sha, note=None):
    """One lifecycle action. Returns {"key": new key, "sha": new sha}.
    Raises write.Stale/Tombstone/RefusedWrite, Collision."""
    if action not in TRANSITIONS:
        raise write.RefusedWrite(
            "unknown lifecycle action %r (have: %s)"
            % (action, ", ".join(sorted(TRANSITIONS))))
    required, target_status = TRANSITIONS[action]
    if action == "resolve" and not (note and note.strip()):
        raise write.RefusedWrite(
            "resolve needs a resolution note (the template's convention: "
            "resolved items carry a ## Resolution section)")

    with write.WRITE_LOCK:
        item = backlog.require_writable(
            backlog.read_item(project_dir, key), key, "lifecycle")
        path = backlog.item_path(project_dir, key)
        if item["sha"] != base_sha:
            raise write.Stale(*write.read_current(path))
        if item["status"] != required:
            raise write.RefusedWrite(
                "%s applies to %s items only (this one is %r)"
                % (action, required, item["status"]))

        changes = {schema.F_STATUS: target_status}
        body = None
        if action == "resolve":
            # Plain \n composition is fine: Doc.replace_body normalizes
            # the whole new body to the file's dominant EOL.
            body = item["body"].rstrip("\n") + \
                "\n\n## Resolution\n\n%s\n" % note.strip()
        if action == "revive":
            changes[schema.F_ORDER] = None  # revive clears order (RD-N5)

        # Status first, through THE write path — update() refuses the
        # status field by policy, so lifecycle calls the policy-free
        # locked internals directly (write._locked_write carries the
        # post-splice reparse guard; critique r1 B1).
        new_sha = write._locked_write(path, item["sha"], changes, body)
        new_key = _move_for_status(project_dir, path, target_status)
        return {"key": new_key, "sha": new_sha}


def normalize(project_dir):
    """Repair location for UI-owned statuses only (D11): every
    resolved/dropped/open item whose folder disagrees with its status
    moves to where its status says; promoted/superseded are untouched.
    Returns {"moved": [[old_key, new_key]...], "conflicts": [key...]}."""
    moved, conflicts = [], []
    with write.WRITE_LOCK:
        col = backlog.read_collection(project_dir)
        for item in col["items"]:
            if item["needs_repair"] or not item["location_mismatch"]:
                continue
            path = backlog.item_path(project_dir, item["key"])
            try:
                new_key = _move_for_status(project_dir, path,
                                           item["status"])
            except Collision:
                conflicts.append(item["key"])
                continue
            moved.append([item["key"], new_key])
    return {"moved": moved, "conflicts": conflicts}


def _move_for_status(project_dir, path, status):
    """The move half: rename into schema.status_folder(status). Returns
    the item's (possibly unchanged) new key."""
    folder = schema.status_folder(status)
    if folder is None:  # not a UI-owned status; never relocate (D11)
        return backlog.item_key(project_dir, path)
    dest_dir = backlog.backlog_dir(project_dir) / folder \
        if folder else backlog.backlog_dir(project_dir)
    dest = dest_dir / Path(path).name
    if dest == Path(path):
        return backlog.item_key(project_dir, path)
    if dest.exists():
        raise Collision(str(dest))
    dest_dir.mkdir(parents=True, exist_ok=True)
    os.rename(path, dest)
    return backlog.item_key(project_dir, dest)
