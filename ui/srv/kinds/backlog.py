"""The backlog kind adapter — the read model.

One collection across the backlog ROOT and every status subfolder
(F15, D6), status field authoritative over location (F21). Identity is
the path RELATIVE to backlog/ without the .md suffix (`foo` vs
`dropped/foo` — RD-M6); the same FILENAME appearing in two folders is
a duplicate identity, rendered on BOTH rows as needs-repair (F5/F19).
Structured writes to a needs-repair item — field edit, rank, lifecycle
— are refused by `require_writable`, asked at all three sites; the raw
editor's whole-file write stays open as the repair hatch (FM-8), though
for a duplicate identity the fix is a rename on disk, which it names.

Needs-repair files (parse errors, duplicate keys, anchors/tags — the
yamldoc.DocError set) are ALWAYS rendered, never hidden (AC2), with
their error text; the raw editor is their repair path.

Status semantics come from gclib.backlog_disposition — the engine's
ONE reader of the legacy grammars (`merged -> x`, bare `done`,
trailing `# -> task` comments). This module never learns a second
vocabulary.
"""
import re
from pathlib import Path

from .. import schema, write, yamldoc
from .. import _LIB  # noqa: F401
import gclib

_H1_RE = re.compile(r"(?m)^#[ \t]+(.+?)[ \t]*$")


def backlog_dir(project_dir):
    return Path(project_dir) / schema.BACKLOG_DIR


def item_path(project_dir, key):
    """Filesystem path for a collection key (backlog-relative, no .md).
    The SECOND of two traversal guards, deliberately narrower: api._route
    refuses `.`/`..` segments and absolute keys for every kind before any
    adapter runs (the HTTP wall); this one refuses `..` and absolute keys
    only, as defence for non-HTTP callers, raising the write-path's own
    refusal type so it maps to 400."""
    key = str(key)
    if key.startswith("/") or ".." in key.split("/"):
        raise write.RefusedWrite("bad item key %r" % key)
    return backlog_dir(project_dir) / (key + ".md")


def require_writable(item, key, verb):
    """The structured-write guard, one reader asked at every structured
    mutation site (field PUT, rank, lifecycle — review r1 finding 2: it
    had been asked at two of three). `item` comes from a fresh collection
    read under write.WRITE_LOCK, so the collection-level conditions
    (duplicate identity) are visible alongside the per-file ones. Returns
    the item; raises Tombstone (gone) or RefusedWrite (needs repair)."""
    if item is None:
        raise write.Tombstone(key)
    if item["needs_repair"]:
        raise write.RefusedWrite(
            "item needs repair, refusing %s write: %s"
            % (verb, item["needs_repair"]))
    return item


def item_key(project_dir, path):
    rel = Path(path).relative_to(backlog_dir(project_dir))
    return str(rel)[:-3]  # strip .md


def read_collection(project_dir):
    """The whole backlog as one payload: items (repaired and broken),
    the related-link index, and the collection's freshness signature.

    Returns {"items": [...], "related_index": {...}, "sig": "..."}.
    `sig` is a hash over per-file shas — the collection ETag's input.
    """
    bdir = backlog_dir(project_dir)
    items = []
    if bdir.is_dir():
        for p in sorted(bdir.rglob("*.md")):
            if not p.is_file() or schema.is_non_item_name(p.name):
                continue
            items.append(_read_one(project_dir, p))

    _mark_duplicate_identities(items)
    related_index = _build_related_index(items)
    _resolve_related(items, related_index)

    sig = write.sha256_text(
        "\n".join("%s %s" % (i["key"], i["sha"]) for i in items))
    return {"items": items, "related_index": related_index, "sig": sig}


def read_item(project_dir, key):
    """One item, fresh (detail view + the write path's 409 rendering).
    Returns None if the file is gone (the 410 tombstone contract).

    A collection read and a pick — NOT a second read path (critique r1
    N1: the previous shape read the file twice and copy-pasted the
    duplicate-identity message). The collection is already fresh, has
    related resolved and duplicate identity marked; needs-repair items
    additionally carry `raw`, the raw editor's input."""
    p = item_path(project_dir, key)
    col = read_collection(project_dir)
    item = next((i for i in col["items"] if i["key"] == key), None)
    if item is None:
        return None
    if item["needs_repair"] is not None and "raw" not in item:
        item["raw"] = write.read_current(p)[0]
    return item


def _read_one(project_dir, p):
    # write.read_current is THE item reader (newline="", exact bytes):
    # a translated read here would sha differently than the write path
    # and 409 every edit of a CRLF file.
    raw, _ = write.read_current(p)
    rel = Path(p).relative_to(backlog_dir(project_dir))
    folder = str(rel.parent) if str(rel.parent) != "." else ""
    item = {
        "key": item_key(project_dir, p),
        "filename": p.name,
        "stem": gclib.backlog_stem(p.name),
        "folder": folder,
        "sha": write.sha256_text(raw),
        "label": gclib.backlog_stem(p.name),
        "fields": {},
        "body": "",
        "status": None,
        "pointer": None,
        "band": schema.OTHER_BAND,
        "readiness": schema.READINESS_DEFAULT,
        "order": None,
        "needs_repair": None,
        "location_mismatch": False,
        "related": [],
    }
    try:
        doc = yamldoc.parse(raw)
    except yamldoc.DocError as e:
        item["needs_repair"] = e.reason
        item["raw"] = raw  # the raw editor's input; broken rows are rare
        return item

    fm = dict(doc.values)
    body = doc.body()
    item["fields"] = fm
    item["body"] = body

    m = _H1_RE.search(body)
    if m:
        item["label"] = m.group(1)

    status, pointer = gclib.backlog_disposition(fm, doc.text)
    item["status"] = status
    item["pointer"] = pointer

    pri = fm.get(schema.F_PRIORITY)
    if isinstance(pri, str) and pri in schema.PRIORITY_BANDS:
        item["band"] = pri

    readiness = fm.get(schema.F_READINESS)
    if readiness in schema.READINESS_VALUES:
        item["readiness"] = readiness

    order = fm.get(schema.F_ORDER)
    if isinstance(order, (int, float)) and not isinstance(order, bool):
        item["order"] = float(order)

    rel_val = fm.get(schema.F_RELATED)
    if isinstance(rel_val, list):
        item["related"] = [str(v) for v in rel_val]
    elif isinstance(rel_val, str):
        item["related"] = [rel_val]

    # Location agreement only for statuses the UI owns (D11): a
    # promoted item in the root is the NORM (F40), never a mismatch.
    owned = schema.status_folder(status)
    if owned is not None and folder != owned:
        item["location_mismatch"] = True

    return item


def _mark_duplicate_identities(items):
    by_name = {}
    for i in items:
        by_name.setdefault(i["filename"], []).append(i)
    for name, group in by_name.items():
        if len(group) > 1:
            where = ", ".join(i["key"] for i in group)
            for i in group:
                i["needs_repair"] = (
                    "duplicate identity: %r exists in %d places (%s) — "
                    "the filename is the item's identity, so editing these "
                    "bytes cannot fix it: rename or remove all but one "
                    "copy on disk" % (name, len(group), where))


def _build_related_index(items):
    """stem -> [keys] across the WHOLE collection, terminal folders
    included (V6): one match = link target, zero = dangling, 2+ =
    duplicate identity."""
    idx = {}
    for i in items:
        idx.setdefault(i["stem"], []).append(i["key"])
    return idx


def _resolve_related(items, index):
    for i in items:
        resolved = []
        for name in i["related"]:
            stem = gclib.backlog_stem(name)
            targets = index.get(stem, [])
            state = ("ok" if len(targets) == 1 else
                     "dangling" if not targets else "ambiguous")
            resolved.append({"name": name,
                             "target": targets[0] if len(targets) == 1
                             else None,
                             "state": state})
        i["related"] = resolved
