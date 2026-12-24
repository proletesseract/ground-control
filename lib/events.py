"""The task event log (GC2-001): one declared table of event types, the
one function that writes an event (`emit`), and the one that reads a
task's events back (`load_events`).

Shape. Each event is one JSON line with a fixed envelope:

    v, id, at, type, actor, task, stage, round, phase, session, refs, data

`id` is time-ordered (a UUIDv7) and unique per line; `at` is the host's
receive time. Everything a type carries beyond the envelope lives in
`data`. The envelope stays provider-neutral; a value only one agent CLI
supplies is still worth recording, and goes inside `data` (D13).

Files. `tasks/<task>/events/host.jsonl` holds the `gc` keystrokes'
transitions; `tasks/<task>/events/<launch-id>.jsonl` holds one launch,
named by the id `gc launch` makes for it, never by the provider's own
session id (D12). The directory is git-ignored by the engine, and the
writer refuses to write anywhere git would NOT ignore, so a fresh install
commits none of it (criterion 2).

Additive only. The writer opens for append and nothing here rewrites a
line; a correction is a new event whose `refs` name the earlier ids.
That is a property of this code, not proof: a hook can fail open, and a
session can send a false event. The log is a record, not evidence.

Never in the way. `emit` raises `EventError` when it refuses or fails —
the loud core. Keystrokes call `emit_quietly`, which turns any failure
into one line on stderr and returns, so logging can never stop or block
a keystroke (criterion 13).
"""
import fcntl
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import gclib

SCHEMA_VERSION = 1

EVENTS_DIR = "events"
HOST_FILE = "host.jsonl"

# Who caused an event. `keystroke` is a `gc` command run from a terminal —
# a fact about how the event arose, not a claim about who typed it (D11);
# `program` is reserved for engine code acting on its own (a later V2
# loop), so its closes can never read as the operator's approval.
ACTORS = ("prompt_hook", "agent", "program", "code_check", "keystroke")

# THE table. Every type an event file may hold, who may emit it, which
# file it goes to, and the `data` keys it must carry (present, even when
# the value is null: a value that could not be read is recorded as
# missing, never guessed). `emit` refuses anything not declared here, and
# the test matrix fails for a declared type it never emits.
#
# Slice 1 declares the host types only; the session types arrive with the
# collector that emits them.
EVENT_TYPES = {
    "session_started": {
        "actors": ("keystroke",),
        "file": "session",
        "data": ("provider", "provider_session_id",
                 "resumed_provider_session_id", "mode", "model", "image",
                 "engine"),
    },
    "session_ended": {
        "actors": ("keystroke",),
        "file": "session",
        "data": ("provider", "provider_session_id", "exit_code",
                 "duration_s"),
    },
    "transition": {
        "actors": ("keystroke", "program"),
        "file": "host",
        "data": ("kind",),
    },
}

# A transition is any change to the task's state (D14, D16): one type, told
# apart by `kind`, each kind with the keys it must carry. Its stage and
# round are where the task stood when the keystroke ran, except on
# `round_opened`, which names the round it opened.
TRANSITION_KINDS = {
    "task_created": ("lane", "bar", "from_backlog"),
    "reference_added": ("path",),
    "round_opened": (),
    "round_closed": ("verdict", "route", "bar"),
    "reopened": ("to_stage", "reason"),
    "overridden": ("gate", "reason"),
    "task_closed": ("outcome",),
}

# A launch id names a file, so it is held to a filename-safe shape.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{7,63}$")


class EventError(Exception):
    """An event was refused (undeclared, malformed, unsafe destination)
    or could not be written."""


# ------------------------------------------------------------------ ids ----

_id_lock = threading.Lock()
_last_id = 0


def new_id():
    """A UUIDv7 string: 48 bits of Unix milliseconds, then random bits —
    so ids sort by time as plain strings. Python 3.11 has no uuid7. Within
    one process each id is strictly greater than the last, so two events
    in the same millisecond still sort in the order they were made."""
    global _last_id
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    val = ((ms & ((1 << 48) - 1)) << 80) | (0x7 << 76) \
        | (((rand >> 62) & 0xFFF) << 64) | (0b10 << 62) \
        | (rand & ((1 << 62) - 1))
    with _id_lock:
        if val <= _last_id:
            val = _last_id + 1
        _last_id = val
    return str(uuid.UUID(int=val))


def _at():
    """The host receive time, UTC, to the millisecond."""
    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


# ------------------------------------------------------------ validation ----

def _validate(etype, actor, data, session):
    spec = EVENT_TYPES.get(etype)
    if spec is None:
        raise EventError("undeclared event type %r" % (etype,))
    if actor not in spec["actors"]:
        raise EventError("%s may not be emitted by actor %r (allowed: %s)"
                         % (etype, actor, ", ".join(spec["actors"])))
    if not isinstance(data, dict):
        raise EventError("%s data must be an object" % etype)
    missing = [k for k in spec["data"] if k not in data]
    if etype == "transition":
        kind = data.get("kind")
        if kind not in TRANSITION_KINDS:
            raise EventError("undeclared transition kind %r" % (kind,))
        missing += [k for k in TRANSITION_KINDS[kind] if k not in data]
    if missing:
        raise EventError("%s is missing required data: %s"
                         % (etype, ", ".join(missing)))
    if spec["file"] == "session":
        if not isinstance(session, str) or not _SESSION_ID_RE.match(session):
            raise EventError("%s needs a launch id that is safe as a file "
                             "name, got %r" % (etype, session))
    elif session is not None:
        raise EventError("%s is a host event and carries no session"
                         % etype)
    return spec


# --------------------------------------------------------------- writer ----

def events_dir(task_dir):
    return Path(task_dir) / EVENTS_DIR


def _require_ignored(root, path):
    """Refuse a destination git would commit. Asked of git itself, never
    reimplemented: `check-ignore` exits 0 only for an ignored path, and a
    TRACKED file is reported not ignored (its next change would be
    committed), which is the answer wanted here. The plain-commit storage
    mode, which lifts this, arrives with the storage setting (slice 3)."""
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        rel = str(path)
    r = gclib.git(root, "check-ignore", "-q", "--", rel, check=False)
    if r.returncode != 0:
        raise EventError(
            "%s is not git-ignored here, so an event written to it could be "
            "committed — refused. The engine's .gitignore carries "
            "`domains/*/projects/*/tasks/*/events/`; an instance without "
            "that line has not taken the update that adds it." % rel)


def _append_line(path, line):
    """One locked append of one whole line. O_APPEND, never truncate;
    O_NOFOLLOW so a planted link is refused rather than written through.
    The flock keeps two terminals' keystrokes from interleaving bytes."""
    data = line.encode("utf-8")
    # O_NONBLOCK: a FIFO planted at the name must not hang the keystroke.
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise EventError("%s is not a regular file — refused" % path)
        fcntl.flock(fd, fcntl.LOCK_EX)
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)  # closing releases the lock


def emit(root, task_dir, etype, data, *, actor, stage=None, round=None,
         phase=None, session=None, refs=()):
    """Write one event and return it. Raises EventError on any refusal or
    failure — callers that must never fail use `emit_quietly`.

    `stage`, `round` and `phase` are stamped by the caller as facts it
    holds; any may be None. A host event (`file: host`) goes to
    `host.jsonl` and carries no session; a session event goes to
    `<session>.jsonl`, where `session` is the launch id."""
    spec = _validate(etype, actor, data, session)
    task_dir = Path(task_dir)
    event = {
        "v": SCHEMA_VERSION,
        "id": new_id(),
        "at": _at(),
        "type": etype,
        "actor": actor,
        "task": task_dir.name,
        "stage": stage,
        "round": round,
        "phase": phase,
        "session": session,
        "refs": list(refs),
        "data": data,
    }
    try:
        line = json.dumps(event, ensure_ascii=False,
                          separators=(",", ":")) + "\n"
    except (TypeError, ValueError) as e:
        raise EventError("%s data is not JSON-serialisable: %s" % (etype, e))
    d = events_dir(task_dir)
    try:
        if d.is_symlink():
            raise EventError("%s is a symlink — refused" % d)
        d.mkdir(mode=0o700, exist_ok=True)
        name = HOST_FILE if spec["file"] == "host" else session + ".jsonl"
        path = d / name
        _require_ignored(root, path)
        _append_line(path, line)
    except OSError as e:
        raise EventError("could not write %s: %s" % (d, e))
    return event


def emit_quietly(root, task_dir, etype, data, **kw):
    """`emit`, for keystrokes and the launcher: any failure becomes ONE
    line on stderr and None, never an exception — a failure anywhere in
    logging never stops or blocks a keystroke (criterion 13)."""
    try:
        return emit(root, task_dir, etype, data, **kw)
    except Exception as e:  # noqa: BLE001 — the guarantee is "anything"
        print("gc: event log: %s not recorded — %s (the command itself is "
              "unaffected)" % (etype, e), file=sys.stderr)
        return None


# --------------------------------------------------------------- reader ----

def load_events(task_dir, errors=None):
    """Every event of a task, from every file in its events directory, in
    time order (by id, which is unique and time-prefixed). A line that does not parse
    as a JSON object is skipped, and when `errors` is a list it gets one
    `(file name, line number, reason)` entry per skipped line — the log
    is read defensively, never trusted to be well-formed."""
    d = events_dir(task_dir)
    if not d.is_dir():
        return []
    out = []
    for path in sorted(d.glob("*.jsonl")):
        if path.is_symlink() or not path.is_file():
            if errors is not None:
                errors.append((path.name, 0, "not a regular file"))
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:  # host-io: the task's own event file, read-only
            for n, raw in enumerate(fh, 1):
                if not raw.strip():
                    continue
                try:
                    ev = json.loads(raw)
                except ValueError as e:
                    if errors is not None:
                        errors.append((path.name, n, str(e)))
                    continue
                if not isinstance(ev, dict) or "id" not in ev:
                    if errors is not None:
                        errors.append((path.name, n, "not an event object"))
                    continue
                out.append(ev)
    out.sort(key=lambda ev: str(ev.get("id")))
    return out
