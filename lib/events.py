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
a keystroke (criterion 13). The launcher routes its failures to
`.gc/launches.log` instead, because the agent's TUI owns the terminal
while it runs, and says once, after the session, how many were lost.

Session events. `gc launch` runs a `Collector`: a Unix socket in a
per-launch temp directory, mounted read-only into the container (F18),
and one reader thread. `bin/gc-event`, wired in-container on the agent
CLI's hooks, sends one JSON object per connection; the collector checks
the type against the table, stamps the envelope (time, launch id, task,
stage and round as at launch, phase as of now) and the operator's reply
count, redacts and caps the text, and appends. No sender supplies those
fields: what a session sends is the payload, never where it stands.
"""
import fcntl
import gzip
import heapq
import importlib.machinery
import importlib.util
import json
import os
import re
import socket
import stat
import string
import subprocess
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
# A session type also names the agent CLI hooks that send it (`hooks`):
# the matrix fails for one with no `bin/gc-event <type>` entry under each of
# them in `.claude/settings.json`. Every session type carries the
# provider's own session id (it changes mid-launch after an in-container
# resume) and `replies`, the count of operator prompts so far in this
# launch, stamped by the collector. Anything only one provider supplies
# goes in `data.provider_data` (D13).
_SESSION_DATA = ("provider_session_id", "replies")

EVENT_TYPES = {
    "session_started": {
        "actors": ("keystroke",),
        "file": "session",
        "data": ("provider", "provider_session_id",
                 "resumed_provider_session_id", "mode", "model", "image",
                 "image_harness_version", "engine"),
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
    # Each prompt the hook sees. Not labelled human: `machine_fired` when
    # the text carries the harness's machine wrapper (F15),
    # `launcher_opening` for the prompt `gc launch` itself passed, and
    # `counted` says whether it moved `replies` (/afk does not, D4).
    "prompt_submitted": {
        "actors": ("prompt_hook",),
        "file": "session",
        "hooks": ("UserPromptSubmit",),
        "data": _SESSION_DATA + ("text", "command", "machine_fired",
                                 "launcher_opening", "counted"),
    },
    # The end of one agent turn: ALL the text it showed since the prompt
    # (read from the transcript once the turn's end mark is in it, F16/F24,
    # F28) beside the hook's own copy of the last message, any message the
    # operator queued mid-turn, the turn's tokens (each model request once),
    # and where the context stood at its end. `ended_by` names how it ended
    # (stop, interrupt, api_error, or session_end for a turn the exit cut
    # off); `turn_key` is the same from every hook that reports the turn: a
    # turn already written complete is not written again (SessionEnd's
    # backstop, F29), and a later report of a turn written partial points
    # back to it in `refs`. `ended_at` is the end mark's own time.
    "agent_turn_ended": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("Stop", "StopFailure", "Interrupt", "SessionEnd"),
        "data": _SESSION_DATA + ("text", "hook_final", "partial",
                                 "ended_by", "turn_key", "ended_at",
                                 "queued", "model",
                                 "effort", "harness_version", "tokens",
                                 "context_tokens", "context_limit",
                                 "compact_window"),
    },
    # One line per tool call: its name and result size, never content.
    "tool_called": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("PostToolUse", "PostToolUseFailure"),
        "data": _SESSION_DATA + ("tool", "ok", "result_bytes", "agent_id"),
    },
    # `agent_id` null: the owner could not be told (main session or not).
    "context_compacted": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("PostCompact",),
        "data": _SESSION_DATA + ("trigger", "pre_tokens", "post_tokens",
                                 "agent_id"),
    },
    "subagent_started": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("SubagentStart",),
        "data": _SESSION_DATA + ("agent_id", "role"),
    },
    # Its final report and token total; inner turns are out of scope.
    "subagent_ended": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("SubagentStop",),
        "data": _SESSION_DATA + ("agent_id", "role", "duration_s", "text",
                                 "tokens"),
    },
    "notification": {
        "actors": ("agent",),
        "file": "session",
        "hooks": ("Notification",),
        "data": _SESSION_DATA + ("kind", "message"),
    },
}

# The types a sender may send over the socket: the session types the
# hooks emit. `session_started`/`session_ended` are the launcher's own.
SENDER_TYPES = tuple(t for t, spec in EVENT_TYPES.items() if spec.get("hooks"))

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


class BackupTimeout(EventError):
    """The encrypt run did not finish in AGE_TIMEOUT: docker itself is not
    answering, so the launcher tries no further backups this launch."""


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


_ignored_ok = set()
_plain = {}


def _plain_mode(root):
    """Whether the instance's settings name the `plain` storage mode — the
    one setting under which an event file may be committed. Read once per
    process (only the operator edits `.gc/settings.json`); an unreadable
    setting is not `plain`, so the writer keeps refusing."""
    key = str(root)
    if key not in _plain:
        try:
            _plain[key] = gclib.event_log_storage(root)[0] == "plain"
        except ValueError:
            _plain[key] = False
    return _plain[key]


def _require_ignored(root, path):
    """Refuse a destination git would commit, unless the instance's
    settings name the `plain` storage mode. Asked of git itself, never
    reimplemented: `check-ignore` exits 0 only for an ignored path, and a
    TRACKED file is reported not ignored (its next change would be
    committed), which is the answer wanted here."""
    if _plain_mode(root):
        return
    key = (str(root), str(path))
    if key in _ignored_ok:
        # Asked once per file per process: a session sends an event per
        # tool call, and whether a path is ignored does not change under
        # a running launch (only an instance update edits .gitignore).
        return
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        rel = str(path)
    r = gclib.git(root, "check-ignore", "-q", "--", rel, check=False)
    if r.returncode == 0:
        _ignored_ok.add(key)
    else:
        raise EventError(
            "%s is not git-ignored here, so an event written to it could be "
            "committed — refused. The engine's .gitignore carries "
            "`domains/*/projects/*/tasks/*/events/`; an instance without "
            "that line has not taken the update that adds it." % rel)


# How long a writer waits for the file's lock before giving up. A
# contained session can READ every event file and `.gc/launches.log`
# through the read-only instance mount, and flock(2) needs only a readable
# fd — so a blocking lock would let a session hang a keystroke or the
# launcher (criterion 13). Bounded, then refused.
LOCK_WAIT = 1.0


def _append_line(path, line):
    """One locked append of one whole line. O_APPEND, never truncate;
    O_NOFOLLOW so a planted link is refused rather than written through.
    The flock keeps two terminals' keystrokes from interleaving bytes; it
    is never waited on for longer than LOCK_WAIT."""
    data = line.encode("utf-8")
    # O_NONBLOCK: a FIFO planted at the name must not hang the keystroke.
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise EventError("%s is not a regular file — refused" % path)
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise EventError("%s stayed locked for %.0fs — not "
                                     "written" % (path, LOCK_WAIT))
                time.sleep(0.02)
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
    time order. Within a file that is the order its lines were appended
    (one locked writer at a time), never re-sorted: an id is time-prefixed
    by the wall clock and strictly increasing only within one process, so
    two keystrokes either side of a backward clock step would sort the
    wrong way round. Files are interleaved by id. A line that does not parse
    as a JSON object is skipped, and when `errors` is a list it gets one
    `(file name, line number, reason)` entry per skipped line — the log
    is read defensively, never trusted to be well-formed."""
    d = events_dir(task_dir)
    if not d.is_dir():
        return []
    files = []
    for path in sorted(d.glob("*.jsonl")):
        if path.is_symlink() or not path.is_file():
            if errors is not None:
                errors.append((path.name, 0, "not a regular file"))
            continue
        out = []
        files.append(out)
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
    return list(heapq.merge(*files, key=lambda ev: str(ev.get("id"))))


# --------------------------------------------------------------- backup ----

# Beside `events/`, not in it: git cannot re-include a file under an
# excluded directory. A contained session cannot write here (F2).
BACKUP_DIR = "event-backups"
BACKUP_SUFFIX = ".jsonl.gz.age"
AGE_TIMEOUT = 120
# The `docker rm -f` of a run that overstayed AGE_TIMEOUT.
RM_TIMEOUT = 30
# `age` runs in the base image, not on the host (D30, D31): the image
# carries this label beside its install, and the launcher reads it from
# the image listing to know whether this launch can encrypt.
AGE_LABEL = "gc.age"
# Every age file starts with this line. Output not shaped as age
# ciphertext of this input (`age_shaped`: header and exact length) is
# never kept (criterion 14: no plain text).
AGE_HEADER = b"age-encryption.org/v1\n"
# The header ends at its first `--- <mac>` line: 43 base64 characters.
_AGE_MAC_CHARS = frozenset(string.ascii_letters.encode()
                           + string.digits.encode() + b"+/")
# age's STREAM payload (C2SP age spec, `### Payload`): a 16-byte nonce,
# then the input in chunks of 64 KiB, each sealed with a 16-byte tag; the
# last chunk is short or full, and empty only when it is the only one.
AGE_CHUNK = 65536
AGE_NONCE = AGE_TAG = 16

# The event log's state for one launch, classified once by the launcher
# (D30) and written to STATE_FILE in the socket directory, which the
# container sees read-only: the status line's marker reads it there.
# "waits": encrypted, but the base image cannot encrypt yet.
# "plain-ignored": plain, but `.gitignore` still excludes `events/`.
LOG_STATES = ("encrypted", "waits", "local", "plain", "plain-ignored")
STATE_FILE = "state"


def backup_path(task_dir, launch_id):
    return Path(task_dir) / BACKUP_DIR / (launch_id + BACKUP_SUFFIX)


def _last_line(path, size=65536):
    with open(path, "rb") as f:  # host-io: the task's own event file, read-only
        f.seek(0, 2)
        f.seek(max(0, f.tell() - size))
        lines = f.read().splitlines()
    return lines[-1] if lines else b""


def finished_unbacked(task_dir):
    """The launch ids whose event file is finished — it ends with
    `session_ended`, after which nothing more is written to it — and has
    no backup yet. A launch whose launcher died has no `session_ended`, so
    its file stays local; any launch picks up a finished one that an
    earlier backup failed on."""
    d = events_dir(task_dir)
    if not d.is_dir():
        return []
    out = []
    for path in sorted(d.glob("*.jsonl")):
        launch_id = path.name[:-len(".jsonl")]
        if (path.name == HOST_FILE or path.is_symlink() or not path.is_file()
                or not _SESSION_ID_RE.match(launch_id)
                or os.path.lexists(backup_path(task_dir, launch_id))):
            continue
        try:
            last = json.loads(_last_line(path))
        except (OSError, ValueError):
            continue
        if isinstance(last, dict) and last.get("type") == "session_ended":
            out.append(launch_id)
    return out


def backup_tmp(task_dir, launch_id):
    """Where a backup is written before it is linked into place: beside
    it, so the hard link never crosses a filesystem, named as every gc
    atomic-write temp is (`.<name>.gc-tmp.<pid>`), which the engine's
    `.gitignore` excludes — so a temp a killed launcher leaves is never
    swept into the commit of `event-backups/` (D32)."""
    dest = backup_path(task_dir, launch_id)
    return dest.parent / (".%s.gc-tmp.%d" % (dest.name, os.getpid()))


def age_argv(image, recipient, name):
    """The one `docker run` that encrypts: `age` in `image`, plaintext in
    on stdin, ciphertext out on stdout. No mount and no network; never
    pulls (a missing image fails, it is not fetched); the entrypoint is
    named, so the image's own cannot reinterpret the arguments; `--name`
    so a run that overstays can be removed (killing the client does not
    stop the container); `--log-driver none`, so the daemon keeps no copy
    of what crosses its stdout, whatever its configured log driver."""
    return ["docker", "run", "--rm", "-i", "--network", "none",
            "--log-driver", "none",
            "--pull", "never", "--name", name, "--entrypoint", "age",
            image, "--encrypt", "--recipient", recipient]


def age_payload_len(n):
    """The exact length of age's payload for an `n`-byte input."""
    return AGE_NONCE + n + AGE_TAG * max(1, -(-n // AGE_CHUNK))


def age_shaped(blob, n):
    """Whether `blob` is shaped as age ciphertext of an `n`-byte input:
    age's first line, a header that ends at its first `--- <mac>` line,
    then a payload of exactly `age_payload_len(n)` bytes. The shape only:
    the host holds no private key, so it cannot check the content. A
    truncated or padded file fails here, not years later at decrypt."""
    if not blob.startswith(AGE_HEADER):
        return False
    i = blob.find(b"\n--- ")
    mac = blob[i + 5:i + 48] if i >= 0 else b""
    if len(mac) != 43 or not _AGE_MAC_CHARS.issuperset(mac) \
            or blob[i + 48:i + 49] != b"\n":
        return False
    return len(blob) - (i + 49) == age_payload_len(n)


def backup_launch(task_dir, launch_id, recipient, image):
    """Compress one launch's finished event file and encrypt the whole of
    it to `recipient` with the `age` in `image` (D30, D31), as
    `event-backups/<id>.jsonl.gz.age`. Written once: the ciphertext goes
    to a temp file (`backup_tmp`) and is hard-linked into place, which
    refuses an existing file, so a backup is never rewritten. Raises
    EventError on any failure, leaving nothing at the final name — fail
    closed: no plain text, and nothing not shaped as age ciphertext of
    this input (`age_shaped`: header and exact length). Run with the
    launcher's own environment, never a launch's `.env`."""
    src = events_dir(task_dir) / (launch_id + ".jsonl")
    dest = backup_path(task_dir, launch_id)
    try:
        fd = os.open(str(src), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:  # host-io: the task's own event file, read-only
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise EventError("%s is not a regular file" % src.name)
            plain = f.read()
        if dest.parent.is_symlink():
            raise EventError("%s is a symlink" % dest.parent)
        dest.parent.mkdir(exist_ok=True)  # host-io: the task's backup dir, host-written only
    except OSError as e:
        raise EventError("could not read %s: %s" % (src.name, e))
    tmp = backup_tmp(task_dir, launch_id)
    name = "gc-event-backup-%s" % uuid.uuid4().hex[:12]
    try:
        try:
            os.unlink(tmp)  # host-io: a temp an earlier launcher of this pid left
        except FileNotFoundError:
            pass
        # O_EXCL: written fresh, never through a file that is already there.
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        # mtime=0 keeps the gzip header free of the time it was made.
        sent = gzip.compress(plain, mtime=0)
        with os.fdopen(fd, "wb") as out:  # host-io: the backup's own temp file, host-written only
            try:
                r = subprocess.run(age_argv(image, recipient, name),
                                   input=sent,
                                   stdout=out, stderr=subprocess.PIPE,
                                   timeout=AGE_TIMEOUT)
            except subprocess.TimeoutExpired:
                # Best effort: a daemon that let the run overstay may not
                # answer the `rm` either, and whatever the cleanup does, a
                # timed-out encrypt ends the catch-up (BackupTimeout).
                try:
                    subprocess.run(["docker", "rm", "-f", name],
                                   capture_output=True, timeout=RM_TIMEOUT)
                except (OSError, subprocess.SubprocessError):
                    pass
                raise BackupTimeout("age did not finish within %ds"
                                    % AGE_TIMEOUT)
        if r.returncode != 0:
            raise EventError("age failed (exit %s): %s" % (
                r.returncode, r.stderr.decode("utf-8", "replace").strip()[:300]
                or "no message"))
        with open(tmp, "rb") as f:  # host-io: the backup's own temp file, host-written only
            if not age_shaped(f.read(), len(sent)):
                raise EventError("age's output is not shaped as age "
                                 "ciphertext of this input (header and "
                                 "exact length)")
        os.link(tmp, dest)
    except FileExistsError:
        raise EventError("%s already exists — a backup is never rewritten"
                         % dest.name)
    except (OSError, subprocess.SubprocessError) as e:
        raise EventError("could not encrypt %s: %s" % (src.name, e))
    finally:
        try:
            os.unlink(tmp)  # host-io: the backup's own temp file, host-written only
        except OSError:
            pass
    return dest


# ------------------------------------------------------- reused patterns ----

_ENGINE_BIN = Path(__file__).resolve().parent.parent / "bin"
_scripts = {}


def _script(name):
    """A hook script in `bin/` loaded as a module, so its patterns are
    reused rather than copied: `gc-ctx-guard`'s `INJECTED` (F15) and
    `gc-secret-guard`'s `KEY` (F14). Both are standalone files (no
    extension; the ctx guard also installs user-level), so they cannot
    import from lib — lib imports from them. Each ends in a `__main__`
    guard, so loading runs no hook. None when it cannot be loaded."""
    if name not in _scripts:
        try:
            path = str(_ENGINE_BIN / name)
            loader = importlib.machinery.SourceFileLoader(
                "_gc_" + name.replace("-", "_"), path)
            spec = importlib.util.spec_from_loader(loader.name, loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            _scripts[name] = mod
        except Exception:
            _scripts[name] = None
    return _scripts[name]


def _pattern(script, attr):
    return getattr(_script(script), attr, None)


# ------------------------------------------------- redaction and the cap ----

# The most text one string field keeps; the rest is cut and the cut
# recorded in `data.truncated` ({field path: original length}).
MAX_TEXT = 200_000

# Secrets these sessions hold, beside the secret guard's Anthropic-key
# pattern (F14, D22): fixed shapes with near-zero false matches, never a
# guess from randomness. Each is replaced by `[REDACTED:<kind>]` — the kind
# names what was removed, never any part of it. Where a pattern has a
# `secret` group, only that group is replaced and the context it was found
# by is kept.
_AWS_ID = r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
# An AWS secret access key has no prefix: 40 characters of this alphabet,
# not inside a longer run of it. It is caught only by its context (D26).
_AWS_SECRET = r"(?<![A-Za-z0-9/+])(?P<secret>[A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])"
_SAME_LINE = r"[^\n]{0,300}?"
EXTRA_SECRETS = (
    # Classic, OAuth, user-to-server, server-to-server and refresh tokens,
    # and fine-grained personal access tokens.
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}"
                                r"|github_pat_[A-Za-z0-9_]{22,})")),
    # Secret access keys, by their name or a key id on the same line
    # (docs/event-log.md lists the forms). They run before `aws-key`, which
    # would remove the id they look for. The same-line gap is bounded: an
    # open-ended one is quadratic on a long line of ids (r4 critique). The
    # separator after the name is an operator with optional blanks, or
    # blanks alone, never blank runs side by side: two adjacent runs that
    # can share a blank are quadratic on a long run of them (review r1, A1).
    ("aws-secret", re.compile(
        r"(?i:secret[_\- ]?(?:access[_\- ]?)?key)\\?[\"']?"
        r"(?:[ \t]*\[[^\]\n]{0,20}\])?"
        r"(?:[ \t]*(?:=>|[:=])[ \t]*|[ \t]+)\\?[\"']?" + _AWS_SECRET)),
    ("aws-secret", re.compile(_AWS_ID + _SAME_LINE + _AWS_SECRET)),
    ("aws-secret", re.compile(_AWS_SECRET + _SAME_LINE + _AWS_ID)),
    # Access key ids, long-lived (AKIA) and temporary (ASIA).
    ("aws-key", re.compile(_AWS_ID)),
)


def _redact(label):
    def sub(m):
        if "secret" not in m.re.groupindex:
            return label
        a, b = m.span("secret")
        return m.string[m.start():a] + label + m.string[b:m.end()]
    return sub


def _scrub(value, path, patterns, cuts, counts):
    if isinstance(value, str):
        for kind, rx in patterns:
            value, n = rx.subn(_redact("[REDACTED:%s]" % kind), value)
            if n:
                counts[kind] = counts.get(kind, 0) + n
        if len(value) > MAX_TEXT:
            cuts[path] = len(value)
            value = value[:MAX_TEXT]
        return value
    if isinstance(value, dict):
        return {k: _scrub(v, "%s.%s" % (path, k) if path else str(k),
                          patterns, cuts, counts)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, "%s[%d]" % (path, i), patterns, cuts, counts)
                for i, v in enumerate(value)]
    return value


def _secret_patterns():
    key_re = _pattern("gc-secret-guard", "KEY")
    if key_re is None:
        raise EventError("the secret guard's key pattern could not be "
                         "loaded, so nothing can be redacted — not written")
    return (("anthropic-key", key_re),) + EXTRA_SECRETS


def sender_text_patterns():
    """Every regex the collector runs on text a session sent, as (name,
    pattern, how): "sub" scans the whole string (redaction), "match" only
    its start. A session chooses that text, and `re` holds the GIL while it
    matches, so one pattern that backtracks without bound on some input
    stalls the launcher's every thread (criterion 13). The matrix times
    each entry on long runs of what it repeats, and fails on an entry it
    has no probe for: a new pattern on sender text belongs here."""
    return ([(kind, rx, "sub") for kind, rx in _secret_patterns()]
            + [("injected", _pattern("gc-ctx-guard", "INJECTED"), "match"),
               ("slash-command", _SLASH, "match")])


def scrub(data):
    """Redact Anthropic keys (the secret guard's own pattern, F14), GitHub
    tokens and AWS access key ids (D22), AWS secret access keys by their
    context (D26), and cap every string at MAX_TEXT,
    before anything is written. Records what it did in `data`:
    `redactions` (a count per kind, e.g. {"github-token": 1}) and
    `truncated`, each only when non-empty. Fails closed: without the
    guard's pattern nothing is written."""
    cuts, counts = {}, {}
    out = _scrub(data, "", _secret_patterns(), cuts, counts)
    if counts:
        out["redactions"] = counts
    if cuts:
        out["truncated"] = cuts
    return out


# ------------------------------------------------------------ the launch ----

class LaunchEvents:
    """One launch's own event file, named by an id gc makes here — never
    the provider's session id, which Codex reports only after it starts
    and Claude changes on an in-container resume (D12); that id is a
    field. Stage and round are stamped as they stood at launch, because a
    round can close while its session runs; phase is read fresh for each
    event (the gate can open mid-session).

    Failures never raise: each is a line in `log` (the launcher's
    `.gc/launches.log`) and `failures` counts them, so the launcher can say
    how many were lost once the TUI has handed the terminal back."""

    def __init__(self, root, task_dir, state, stage, provider, *, log,
                 opening_prompt=None):
        self.root, self.task_dir, self.provider = root, task_dir, provider
        self.id = new_id()
        self.stage, self.state, self.log = stage, state, log
        self.opening_prompt = opening_prompt
        self.failures = 0
        try:
            self.round = (state.get("round")
                          if state.get("stage") == stage
                          and gclib.has_open_round(state) else None)
        except Exception:
            self.round = None

    def phase(self):
        """A fact, not a judgement (D2): `patch` in a patch session, `gate`
        once the launch's round has a gate.md, otherwise `pre-gate`."""
        if self.stage == "patch":
            return "patch"
        if self.round is None:
            return None
        try:
            rd = gclib.round_dir(self.task_dir, self.stage, self.round,
                                 self.state)
            return "gate" if (rd / "gate.md").exists() else "pre-gate"
        except Exception:
            return None

    def note_failure(self, what, err):
        self.failures += 1
        try:
            _append_line(Path(self.log), "%s event-log launch=%s %s not "
                         "recorded — %s\n" % (_at(), self.id, what,
                                              str(err).replace("\n", " ")[:500]))
        except Exception:
            pass

    def emit(self, etype, data, actor, refs=()):
        try:
            return emit(self.root, self.task_dir, etype, data, actor=actor,
                        stage=self.stage, round=self.round,
                        phase=self.phase(), session=self.id, refs=refs)
        except Exception as e:  # noqa: BLE001 — never in the way
            self.note_failure(etype, e)
            return None

    def started(self, **data):
        return self.emit("session_started",
                         dict(provider=self.provider, **data), "keystroke")

    def ended(self, **data):
        return self.emit("session_ended",
                         dict(provider=self.provider, **data), "keystroke")


# --------------------------------------------------------- the collector ----

SOCKET_NAME = "sock"
# Where the launcher mounts the socket's directory, read-only. The hooks
# in settings.json test for the socket there and exit before starting
# Python when it is absent (a host session; a launch whose collector did
# not start). `bin/gc-event` carries the same path as its default.
SOCKET_DIR_IN_CONTAINER = "/run/event-log"
MAX_MESSAGE = 4 * 1024 * 1024
CONN_DEADLINE = 3.0
# The collector keeps state keyed by values a sender chooses (message ids,
# agent ids). Each key is cut to MAX_KEY characters and each table holds
# at most MAX_KEPT keys, oldest dropped — so a session cannot grow the
# launcher's memory until it is the process the system kills.
MAX_KEY = 200
MAX_KEPT = 100_000
_SLASH = re.compile(r"^\s*/([A-Za-z0-9][\w:.-]*)(?=\s|$)")
_TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
               "cache_creation_input_tokens")


def _refusal(err, raw):
    """What `.gc/launches.log` keeps of a message the collector refused:
    the refusal's kind and the message's size, never what was sent
    (docs/event-log.md). The collector's own refusals (EventError) are
    worded without the sender's bytes; any other error raised on them may
    quote them, so only its class is kept."""
    kind = str(err) if isinstance(err, EventError) else type(err).__name__
    return kind if raw is None else "%s (%d bytes)" % (kind, len(raw))


def _command(text):
    """The slash command a prompt starts with, by name, else None."""
    m = _SLASH.match(text or "")
    return m.group(1) if m else None


def _key(value):
    return str(value)[:MAX_KEY]


def _keep(table, key, value=True):
    """Insert into a dict used as a bounded, insertion-ordered table."""
    table[key] = value
    while len(table) > MAX_KEPT:
        del table[next(iter(table))]


def sum_usage(usage_by_message, seen=None):
    """Tokens over model requests, each counted once by message id (F16:
    several transcript lines share one id and its usage). With `seen`,
    ids already counted in an earlier event of the launch are skipped, so
    no request is counted twice."""
    total = dict.fromkeys(_TOKEN_KEYS, 0)
    total["requests"] = 0
    for mid, u in (usage_by_message or {}).items():
        if seen is not None:
            mid = _key(mid)
            if mid in seen:
                continue
            _keep(seen, mid)
        if not isinstance(u, dict):
            continue
        total["requests"] += 1
        for k in _TOKEN_KEYS:
            v = u.get(k)
            if isinstance(v, int):
                total[k] += v
    return total


class Collector:
    """The host end of the session socket. One reader thread accepts one
    connection at a time — so events are stamped and counted in arrival
    order — reads one JSON object, stamps and writes it. It never prints:
    the TUI owns the terminal, so every failure goes to the launch's log
    (`LaunchEvents.note_failure`)."""

    def __init__(self, launch, sock_dir):
        self.launch = launch
        self.path = Path(sock_dir) / SOCKET_NAME
        self.replies = 0
        self._opening_seen = False
        self._usage_seen = {}
        self._turn_keys = {}
        # A turn that ended before this collector started is an earlier
        # launch's — what SessionEnd's backstop finds in a resumed
        # conversation that exits before a turn of its own.
        self._since = datetime.now(timezone.utc)
        self._agent_started = {}
        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        # Connections accepted: zero after a session means the container
        # never reached the socket, which the launcher says (criterion 13).
        self.connections = 0

    def start(self):
        """Bind and start the reader thread; raises EventError when the
        socket cannot be made — the launcher then runs without it."""
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            # No chmod: the directory is the launch's private temp dir (0o700).
            s.bind(str(self.path))
            s.listen(16)
            s.settimeout(0.2)
        except OSError as e:
            raise EventError("could not open the event socket at %s: %s"
                             % (self.path, e))
        self._sock = s
        self._thread = threading.Thread(target=self._serve, daemon=True,
                                        name="gc-event-collector")
        self._thread.start()

    def stop(self, timeout=5.0):
        """Drain what is already queued, then close. Called after the
        container has exited, so no hook is still sending."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                if self._stop.is_set():
                    return
                continue
            except OSError as e:
                self.launch.note_failure("collector", e)
                return
            self.connections += 1
            raw = None
            try:
                raw = self._read(conn)
                if raw is not None:
                    self.handle(raw)
            except Exception as e:  # noqa: BLE001 — never in the way
                self.launch.note_failure("session event", _refusal(e, raw))
            finally:
                conn.close()

    def _read(self, conn):
        """One message, within CONN_DEADLINE in all — a sender that trickles
        bytes cannot hold the one reader thread."""
        chunks, size = [], 0
        deadline = time.monotonic() + CONN_DEADLINE
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise EventError("message not complete within %.0fs — dropped"
                                 % CONN_DEADLINE)
            conn.settimeout(left)
            b = conn.recv(65536)
            if not b:
                break
            size += len(b)
            if size > MAX_MESSAGE:
                raise EventError("message over %d bytes — dropped"
                                 % MAX_MESSAGE)
            chunks.append(b)
        return b"".join(chunks) if chunks else None

    def handle(self, raw):
        """One message from a sender -> one event, or a refusal in the
        log. The sender supplies the type and its payload fields; the
        envelope, `replies` and the prompt flags are the collector's."""
        msg = json.loads(raw.decode("utf-8"))
        if not isinstance(msg, dict):
            raise EventError("message is not a JSON object")
        etype = msg.get("type")
        if etype not in SENDER_TYPES:
            raise EventError("its type is not one a session may send")
        data = dict(msg.get("data") or {})
        # What the host did to the text, never the sender's word (scrub
        # sets them only when it redacted or cut).
        data.pop("redactions", None)
        data.pop("truncated", None)
        # A handler returns False for a message it drops on purpose (a turn
        # already written complete) — not a failure, so nothing is logged —
        # or the earlier event ids the new one refs.
        refs = getattr(self, "_on_" + etype, lambda d: None)(data)
        if refs is False:
            return None
        data["replies"] = self.replies
        spec = EVENT_TYPES[etype]
        written = self.launch.emit(etype, scrub(data), spec["actors"][0],
                                   refs=refs or ())
        if etype == "agent_turn_ended" and written is not None:
            self._note_turn(written)
        return written

    # Per-type stamping: facts the host holds, never the sender's word.

    def _on_prompt_submitted(self, data):
        text = data.get("text") if isinstance(data.get("text"), str) else ""
        injected = _pattern("gc-ctx-guard", "INJECTED")
        # .match, as gc-ctx-guard asks it: the wrapper opens the prompt;
        # a pasted transcript that merely contains one is the operator's.
        machine = bool(injected is not None and injected.match(text))
        opening = (not self._opening_seen
                   and self.launch.opening_prompt is not None
                   and text.strip() == self.launch.opening_prompt.strip())
        if opening:
            self._opening_seen = True
        command = _command(text)
        counted = not (machine or opening or command == "afk")
        if counted:
            self.replies += 1
        data.update(command=command, machine_fired=machine,
                    launcher_opening=opening, counted=counted)

    @staticmethod
    def _turn_id(data):
        key = data.get("turn_key")
        return None if key is None else (
            _key(data.get("provider_session_id")), _key(key))

    def _on_agent_turn_ended(self, data):
        """A turn already written complete is dropped (SessionEnd's
        backstop for a turn its own hook reported), and so is one that
        ended before this launch began (a resumed conversation's last
        turn, which the earlier launch logged). One written only
        partial — its end mark never came, or an interrupt left none, so
        the next turn's records join it under the same key — is written
        again, pointing back to the earlier event."""
        earlier = self._turn_keys.get(self._turn_id(data))
        if earlier is not None and earlier[1]:
            return False
        try:
            ended = datetime.fromisoformat(
                str(data.get("ended_at")).replace("Z", "+00:00"))
        except ValueError:
            ended = None
        if ended is not None and ended.tzinfo is not None \
                and ended < self._since:
            return False
        data["tokens"] = sum_usage(data.pop("usage_by_message", None),
                                   self._usage_seen)
        return [earlier[0]] if earlier is not None else None

    def _note_turn(self, event):
        key = self._turn_id(event["data"])
        if key is not None:
            _keep(self._turn_keys, key,
                  (event["id"], event["data"].get("partial") is False))

    def _on_subagent_started(self, data):
        _keep(self._agent_started, _key(data.get("agent_id")),
              time.monotonic())

    def _on_subagent_ended(self, data):
        t0 = self._agent_started.pop(_key(data.get("agent_id")), None)
        data["duration_s"] = (round(time.monotonic() - t0, 1)
                              if t0 is not None else None)
        data["tokens"] = sum_usage(data.pop("usage_by_message", None))
