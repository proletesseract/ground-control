"""The write path — every byte that changes on disk changes HERE.

Concurrency contract: one module-global
re-entrant lock serializes ALL mutations (the engine's `state_lock`
precedent, in-process because there is exactly one server). Under the
lock every write starts from a FRESH read and compares the caller's
baseSha against it — a mismatch raises Stale carrying the on-disk
content, which the API renders as the 409 challenge (AC9). The
residual window between our os.replace and an outside writer's is
filesystem reality shared with the engine, stated in ui/README.md.

Atomicity (AC15, closing F9's truncate-on-interrupt hole): write to a
dot-prefixed non-.md tempfile in the SAME directory (stays out of
enumeration), fsync, os.replace.

Lifecycle composes splice+rename as one locked unit by holding
WRITE_LOCK around calls into the locked internals — that is why the
lock is an RLock.
"""
import hashlib
import os
import re
import threading
from pathlib import Path

from . import schema, yamldoc

WRITE_LOCK = threading.RLock()

_ORDER_RE = re.compile(schema.ORDER_FORMAT_RE)


class Stale(Exception):
    """baseSha no longer matches the file — 409, carrying what IS there."""

    def __init__(self, current_text, current_sha):
        super().__init__("stale write: file changed on disk")
        self.current_text = current_text
        self.current_sha = current_sha


class Tombstone(Exception):
    """The file is gone (deleted or moved) — 410."""


class RefusedWrite(Exception):
    """The request is invalid against this file's state — 400, .reason
    says why (needs-repair conditions, forbidden fields, bad values)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_current(path):
    """(raw_text, sha) as the file stands right now. newline="" — no
    newline translation, ever: yamldoc preserves the file's own EOLs by
    byte-splicing, and a universal-newlines read one layer above it
    would silently rewrite every CRLF file to LF on the next edit
    (build r1 test finding). Every sha in the system is over these
    exact bytes."""
    p = Path(path)
    if not p.is_file():
        raise Tombstone(str(path))
    with open(p, "r", encoding="utf-8", newline="") as f:
        raw = f.read()
    return raw, sha256_text(raw)


def atomic_replace(path, text):
    """tmp-in-same-dir + fsync + os.replace. The tmp name is
    dot-prefixed and non-.md so a crash strands nothing a collection
    read or a directory-pathspec commit would pick up. newline="" for
    the same reason read_current reads with it: the text's own EOLs
    land verbatim (a default write would emit os.linesep)."""
    p = Path(path)
    tmp = p.parent / (".%s.tmp" % p.name)
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def _fresh_doc(path, base_sha):
    """Locked internals' common opening move: fresh read, staleness
    challenge, parse (needs-repair refuses)."""
    raw, sha = read_current(path)
    if base_sha != sha:
        raise Stale(raw, sha)
    try:
        return raw, yamldoc.parse(raw)
    except yamldoc.DocError as e:
        raise RefusedWrite(
            "file needs repair, refusing structured write: %s (use the "
            "raw editor)" % e.reason)


def update(path, base_sha, changes=None, body=None):
    """Field edits and/or body replacement, one atomic write.

    `changes` maps field name -> new value (None removes the key).
    Only schema.WRITABLE_FIELDS are accepted: status and its pointer
    fields ride lifecycle (RD-M4), unknown keys are read-only (R7).
    Returns the new sha."""
    changes = changes or {}
    for key in changes:
        if key == schema.F_STATUS:
            raise RefusedWrite(
                "status changes ride lifecycle actions, never field edits")
        if key not in schema.WRITABLE_FIELDS:
            raise RefusedWrite("field %r is not UI-writable" % key)
    if schema.F_ORDER in changes and changes[schema.F_ORDER] is not None:
        v = changes[schema.F_ORDER]
        if not isinstance(v, (int, float)) or isinstance(v, bool) \
                or not _ORDER_RE.match(yamldoc.format_value(v)):
            raise RefusedWrite(
                "order must be a plain decimal number (got %r)" % (v,))
    if schema.F_READINESS in changes and changes[schema.F_READINESS] \
            is not None and changes[schema.F_READINESS] \
            not in schema.READINESS_VALUES:
        raise RefusedWrite(
            "readiness must be one of %s" % (schema.READINESS_VALUES,))

    return _locked_write(path, base_sha, changes, body)


def _locked_write(path, base_sha, changes, body):
    """The ONE splice-and-write: fresh read, staleness challenge,
    splices, post-splice reparse guard, atomic replace. Policy-free —
    update() checks field policy before calling; lifecycle calls this
    directly for the status splice it is allowed that update() refuses
    (critique r1 B1: the previous lifecycle-side copy of this loop had
    dropped the reparse guard and corrupted files update() refused)."""
    with WRITE_LOCK:
        raw, doc = _fresh_doc(path, base_sha)
        splices = []
        for key, value in changes.items():
            if value is None:
                if doc.has(key):
                    splices.append(doc.remove_field(key))
            elif doc.has(key):
                splices.append(doc.replace_value(key, value))
            else:
                splices.append(doc.append_field(key, value))
        if body is not None:
            splices.append(doc.replace_body(body))
        if not splices:
            return sha256_text(raw)
        new_text = doc.apply(splices)
        try:
            yamldoc.parse(new_text)
        except yamldoc.DocError as e:
            # Our own splice must never manufacture a needs-repair file.
            raise RefusedWrite(
                "edit would corrupt the frontmatter (%s) — refused"
                % e.reason)
        atomic_replace(path, new_text)
        return sha256_text(new_text)


def raw_update(path, base_sha, new_text):
    """The needs-repair escape hatch (FM-8): replace the WHOLE file,
    baseSha-guarded, no parse requirement — an unfinished repair is
    still rendered (with its error) rather than refused. Returns the
    new sha."""
    with WRITE_LOCK:
        raw, sha = read_current(path)
        if base_sha != sha:
            raise Stale(raw, sha)
        atomic_replace(path, new_text)
        return sha256_text(new_text)
