"""The remote's real backend: the event log in, the session's keyboard out.

Same API as demo.Demo (queue, task, send, close) and the same payload
shapes, with `"demo": false` (GC2-phone-remote slice 2). Nothing here
runs between requests: every read derives each task's state afresh from
its event files (docs/event-log.md), so the log stays the one record of
what a session did.

What the log cannot hold is the remote's own memory: which tasks Craig
closed, which reply he last opened, and the message he sent and is
waiting on. That is the SERVICE STATE, one JSON file outside the
instance (`state_path`), so no repo — and no container, which mounts
only the instance and its work repos — ever holds a phone message.

A send reaches the session through one door, remote/keyboard.py (D20):
the text is checked there, framed there and typed into the launch's
container there. This file only decides WHETHER a send may go — the
wait it answers is still the current one — and records it.
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))
import demo  # noqa: E402
import events  # noqa: E402
import gclib  # noqa: E402
import richtext  # noqa: E402

# A delivered message no prompt has carried in this long is `late`: the
# page then says to answer at the desk (the typed text may be sitting in
# the box behind a dialog). Judged on the server's clock.
PICKUP_WARN_AFTER = 15
DONE_DAYS = demo.DONE_DAYS

# How a turn ends that leaves the session at its prompt (docs/event-log.md
# "Agent turns"). An API error or the exit cutting the turn off waits on
# nobody the phone can answer.
WAIT_ENDINGS = ("stop", "interrupt")

# ---- the options block (D14, D12, D17) ---------------------------------
#
# The LAST thing in a turn's text, a fenced block with info string
# `gc-phone`. Read strictly: one line that does not match and the whole
# block is ignored — the reply is plain text with no options, never a
# guess at what the agent meant.
BLOCK_RE = re.compile(r"(?:\A|\n)```gc-phone[ \t]*\n(.*?)\n```\s*\Z", re.S)
OPTION_RE = re.compile(r"^([A-H])(\*)? ([^|]*) \| ([^|]*) \| ([^|]*)$")
PROGRESS_RE = re.compile(r"^progress (\d+)/(\d+)$")
DESK_RE = re.compile(r"^desk (.{1,120})$")
# Prompt commands a hook blocks after logging them (no turn follows).
BLOCKED = frozenset({"afk"})
FIELD_MAX = (60, 90, 600)   # title, byline, detail
MAX_PROGRESS = 20
LOCKIN_RE = re.compile(r"^LOCK-IN from the phone: option ([A-H]) \u2014 (.*)$")


def parse_block(text):
    """(text with the block stripped, block) for a well-formed block, else
    (text unchanged, None). block is {"options", "progress", "desk"}:
    options recommended first (the page's order, demo's convention), each
    carrying the exact `line` a lock-in of it sends; progress
    {answered, total} or None; desk the desk line's reason or None."""
    m = BLOCK_RE.search(text or "")
    if m is None:
        return text, None
    lines = m.group(1).split("\n")
    options, progress, desk = [], None, None
    for ln in lines:
        om, pm, dm = OPTION_RE.match(ln), PROGRESS_RE.match(ln), DESK_RE.match(ln)
        if om:
            fields = [f.strip() for f in om.group(3, 4, 5)]
            if not all(1 <= len(f) <= n for f, n in zip(fields, FIELD_MAX)):
                return text, None
            options.append({"n": om.group(1), "title": fields[0],
                            "byline": fields[1], "detail": fields[2],
                            "recommended": om.group(2) == "*"})
        elif pm:
            a, b = int(pm.group(1)), int(pm.group(2))
            if progress is not None or not 1 <= a <= b <= MAX_PROGRESS:
                return text, None
            progress = {"answered": a - 1, "total": b}
        elif dm:
            if len(lines) != 1:
                return text, None
            desk = dm.group(1)
        else:
            return text, None
    if desk is None:
        letters = "".join(o["n"] for o in options)
        if not 2 <= len(options) <= 8 or letters != "ABCDEFGH"[:len(options)]:
            return text, None
        if sum(o["recommended"] for o in options) != 1:
            return text, None
        options.sort(key=lambda o: not o["recommended"])
        options = [dict(o, line=demo.lockin_line(o)) for o in options]
    return text[:m.start()].rstrip(), {"options": options or None,
                                       "progress": progress, "desk": desk}


# ---- small readers -----------------------------------------------------

def _ts(value):
    """An event time (ISO, `Z`) as epoch seconds, or None."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _turn_time(ev):
    d = ev.get("data") or {}
    t = _ts(d.get("ended_at"))
    return t if t is not None else _ts(ev.get("at"))


def _first_sentence(text, n=70):
    flat = " ".join((text or "").split())
    m = re.match(r"(.+?[.!?])(?:\s|$)", flat)
    return demo._clip(m.group(1) if m else flat, n)


def _title(slug):
    """The slug's readable form: the leading task id dropped, words
    spaced. Cheap on purpose; the id is on the row beside it."""
    words = re.sub(r"^[A-Za-z][A-Za-z0-9]*-\d+[-_]", "", slug)
    words = re.sub(r"[-_]+", " ", words).strip() or slug
    return words[:1].upper() + words[1:]


def _keyboard():
    """remote/keyboard.py, imported on first use: the one door to a
    session's keyboard (D20)."""
    import keyboard
    return keyboard


# Claude Code wraps a longer paste as pasted content (F34). Unwrapped only
# when the wrapper is the WHOLE prompt, the condition CLAUDE.md's phone
# section gives for treating it as the operator's message.
PASTED_RE = re.compile(r'\s*<pasted_content id="[^"]*">\n?(.*?)\n?'
                       r'</pasted_content id="[^"]*">\s*', re.S)


def _unwrap(text):
    m = PASTED_RE.fullmatch(text)
    return m.group(1) if m else text


def _via_phone(text):
    kb = _keyboard()
    t = _unwrap(text)
    t = t[1:] if t.startswith("\n") else t
    return t.startswith(kb.HEADER) or t.startswith(kb.LOCKIN_PREFIX)


def _phone_text(text):
    """A phone message's own words, without the frame keyboard.py put
    round them (and the terminal's paste wrapper, F34), and the lock-in it
    was, if it was one."""
    kb = _keyboard()
    t = _unwrap(text)
    t = t[1:] if t.startswith("\n") else t
    if t.startswith(kb.HEADER):
        return t[len(kb.HEADER):].lstrip("\n"), None
    m = LOCKIN_RE.match(t.strip())
    return t, (None if m is None else {"n": m.group(1), "title": m.group(2)})


# ---- one launch, read from its events ----------------------------------

class Launch:
    """One launch's events, digested: its turns (one per turn_key, in turn
    order), its prompts, the sub-agents still running."""

    def __init__(self, lid, evs):
        self.id = lid
        self.started = next((e for e in evs
                             if e.get("type") == "session_started"), None)
        self.ended = any(e.get("type") == "session_ended" for e in evs)
        self.live = self.started is not None and not self.ended
        head = self.started or evs[0]
        self.stage, self.round = head.get("stage"), head.get("round")
        self.prompts = [e for e in evs if e.get("type") == "prompt_submitted"]
        turns = {}
        for e in evs:
            if e.get("type") != "agent_turn_ended":
                continue
            d = e.get("data") or {}
            # One turn, reported again (docs/event-log.md "Agent turns"):
            # the collector writes a second report only over a partial
            # one, so the later report is the fuller.
            turns[d.get("turn_key") or e.get("id")] = e
        self.turns = sorted(turns.values(),
                            key=lambda e: (_turn_time(e) or 0, e.get("id")))
        running = {}
        for e in evs:
            aid = (e.get("data") or {}).get("agent_id")
            if e.get("type") == "subagent_started":
                running[aid] = True
            elif e.get("type") == "subagent_ended":
                running.pop(aid, None)
        self.subagents = len(running)
        self.last_at = max((_ts(e.get("at")) or 0) for e in evs)

    def prompts_after(self, t):
        """Prompts that started a turn after time t. A prompt a hook
        blocks starts no turn, so it never ends a wait: `/afk` is logged
        and then blocked by the same hook (docs/event-log.md, Prompts), and
        it is exactly what he types before reaching for the phone."""
        return [p for p in self.prompts if (_ts(p.get("at")) or 0) > t
                and (p.get("data") or {}).get("command") not in BLOCKED]


def _launches(task_dir):
    """The task's launches, oldest first (a launch id is a UUIDv7, so its
    text sorts by start time). host.jsonl's events carry no session."""
    by = {}
    for e in events.load_events(task_dir):
        if isinstance(e.get("session"), str):
            by.setdefault(e["session"], []).append(e)
    return [Launch(lid, by[lid]) for lid in sorted(by)]


# ---- the service state -------------------------------------------------

def state_path(root, state_dir=None):
    """Where the service state lives: `$XDG_STATE_HOME/gc-remote/<sha256
    of the instance root>[:16]/state.json` (default ~/.local/state).
    Refused inside the instance: a phone message must never be a file a
    repo — or a container, which mounts the instance — can see."""
    base = Path(state_dir or os.environ.get("XDG_STATE_HOME")
                or Path.home() / ".local" / "state")
    key = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
    path = base.resolve() / "gc-remote" / key / "state.json"
    if path.is_relative_to(Path(root).resolve()):
        raise ValueError("the remote's state (%s) must live outside the "
                         "instance" % path)
    return path


class Live:
    """The real backend. One instance per server; thread-safe."""

    def __init__(self, root, keyboard=None, state_dir=None, clock=time.time):
        self.root = Path(root).resolve()
        self._type = keyboard
        self._clock = clock
        self._lock = threading.Lock()
        self.path = state_path(self.root, state_dir)
        self.svc = self._load()

    # ---- service state ---------------------------------------------------
    def _load(self):
        try:
            s = json.loads(self.path.read_text())  # host-io: the remote's own state, outside the instance
        except (OSError, ValueError):
            s = {}
        s = s if isinstance(s, dict) else {}
        return {k: s.get(k) if isinstance(s.get(k), dict) else {}
                for k in ("closed", "seen", "pending")}

    def _save(self):
        """Atomic: a temp beside it, then os.replace."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(".state.json.%d" % os.getpid())
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:  # host-io: the remote's own state, outside the instance
            json.dump(self.svc, f)
        os.replace(tmp, self.path)

    # ---- deriving a task -------------------------------------------------
    def _tasks(self):
        """slug -> task dir, for every task with an event file."""
        out = {}
        for d in sorted(gclib.iter_task_dirs(self.root)):
            if any(events.events_dir(d).glob("*.jsonl")):
                out.setdefault(d.name, d)
        return out

    def _derive(self, slug, task_dir):
        """The task as the page sees it, from its events and the service
        state. None for a task with no launch. Writes the service state
        when the events retire a pending send or undo a close."""
        launches = _launches(task_dir)
        if not launches:
            return None
        live = [la for la in launches if la.live]
        la = (live or launches)[-1]
        last = la.turns[-1] if la.turns else None
        d = (last or {}).get("data") or {}
        text, block = parse_block(d.get("text") or "")
        state, wait = "ended", None
        if la.live:
            state = "working"
            t = _turn_time(last) if last else None
            bg = (d.get("provider_data") or {}).get("background_tasks")
            if (d.get("ended_by") in WAIT_ENDINGS
                    and not la.prompts_after(t or 0)
                    and not la.subagents and not bg):
                if block and block["desk"] is not None:
                    state = "desk"
                else:
                    state = "waiting"
                    wait = "%s:%s" % (la.id, d.get("turn_key") or last["id"])
        since = (_turn_time(last) if last else None) or la.last_at
        dirty = False
        p = self.svc["pending"].get(slug)
        if p is not None:
            p = self._pending(p, la)
            if p is None:
                del self.svc["pending"][slug]
                dirty = True
            elif p["status"] == "delivered" and wait == p["wait"]:
                state, wait, since = "sent", None, p["sent_at"]
        closed = self.svc["closed"].get(slug)
        if closed is not None and any(
                (_ts(e.get("at")) or 0) > closed
                for each in launches for e in each.turns):
            # A close holds only until the session says anything new
            # (D13: a wait must never hide in Done). Judged on `at`, the
            # host's receive time, the same clock as the close: a Stop
            # report that lands after the close reopens the task even
            # when its turn ended earlier, and so does a wait that came
            # and went (answered at the desk) between two reads.
            del self.svc["closed"][slug]
            closed, dirty = None, True
        if dirty:
            self._save()
        return {"slug": slug, "launch": la, "last": last, "text": text,
                "block": block, "state": state, "wait": wait,
                "since": since, "pending": p, "closed_at": closed}

    def _pending(self, p, la):
        """The send in flight, brought up to date, or None once it is
        over: its launch is gone, or a turn ended after it (the answer,
        or the session answered at the desk)."""
        if p.get("launch") != la.id or not la.live:
            return None
        if any((_turn_time(e) or 0) > p["sent_at"] for e in la.turns):
            return None
        mark = p["lockin"] or _keyboard().HEADER
        # An event's `at` is to the millisecond; sent_at is not.
        since = int(p["sent_at"] * 1000) / 1000
        if any((_ts(q.get("at")) or 0) >= since
               and mark in ((q.get("data") or {}).get("text") or "")
               for q in la.prompts):
            p["status"] = "picked_up"
        p["late"] = (p["status"] == "delivered"
                     and self._clock() >= p["sent_at"] + PICKUP_WARN_AFTER)
        return p

    @staticmethod
    def _close_refusal(t):
        """As demo's: a task waiting on Craig or at the desk is never
        hidden, and one with his answer still in flight is not done."""
        if t["closed_at"] is not None:
            return "already_closed"
        if t["state"] in ("waiting", "desk"):
            return "still_waiting"
        if t["pending"] is not None:
            return "in_flight"
        return None

    def _entry(self, t):
        la, d = t["launch"], (t["last"] or {}).get("data") or {}
        mark = t["last"]["id"] if t["last"] else None
        return {"task": t["slug"], "title": _title(t["slug"]),
                "stage": la.stage, "round": la.round,
                "kind": ("gate" if (t["last"] or {}).get("phase") == "gate"
                         else "question"),
                "line": (t["block"]["desk"] if t["state"] == "desk"
                         else _first_sentence(richtext.read(t["text"])[1]) if d else ""),
                "state": t["state"], "since": demo._iso(t["since"]),
                "unseen": mark is not None
                and self.svc["seen"].get(t["slug"]) != mark,
                "can_close": self._close_refusal(t) is None,
                "progress": (t["block"] or {}).get("progress"),
                "closed_at": (None if t["closed_at"] is None
                              else demo._iso(t["closed_at"]))}

    def _turns(self, la):
        """The live launch's conversation: Craig's prompts (machine-fired
        ones are the harness's, not his) and the agent's turns, in time
        order, in demo's turn shape."""
        out = []
        for q in la.prompts:
            qd = q.get("data") or {}
            text = qd.get("text") or ""
            if qd.get("machine_fired"):
                continue
            # The launcher's opening prompt is gc's own text: never phone.
            phone = _via_phone(text)
            shown, lockin = _phone_text(text) if phone else (text, None)
            out.append((_ts(q.get("at")) or 0, {
                "id": q.get("id"), "from": "you",
                "via": "phone" if phone else "desk", "at": q.get("at"),
                "text": shown, "lockin": lockin}))
        for e in la.turns:
            text, block = parse_block((e.get("data") or {}).get("text") or "")
            t = _turn_time(e) or 0
            out.append((t, demo.agent_turn(e.get("id"), demo._iso(t), text,
                                           (block or {}).get("options"))))
        out.sort(key=lambda x: x[0])
        return [x[1] for x in out]

    def _view(self, t):
        p = t["pending"]
        return dict(self._entry(t), demo=False, wait=t["wait"],
                    pending=None if p is None else {
                        "id": p["id"], "status": p["status"],
                        "sent_at": demo._iso(p["sent_at"]),
                        "late": p.get("late", False)},
                    turns=self._turns(t["launch"]))

    def _get(self, slug):
        task_dir = self._tasks().get(slug)
        return None if task_dir is None else self._derive(slug, task_dir)

    # ---- the API the server calls ----------------------------------------
    def queue(self):
        """As demo's: `tasks` (waiting oldest first, then the rest newest
        first), `desk`, and `done` (closed in the last DONE_DAYS days)."""
        with self._lock:
            now = self._clock()
            waiting, answered, desk, done = [], [], [], []
            for slug, task_dir in self._tasks().items():
                t = self._derive(slug, task_dir)
                if t is None:
                    continue
                if t["closed_at"] is not None:
                    if now - t["closed_at"] <= DONE_DAYS * 86400:
                        done.append(t)
                elif t["state"] == "desk":
                    desk.append(t)
                elif t["state"] == "waiting":
                    waiting.append(t)
                else:
                    answered.append(t)
            waiting.sort(key=lambda t: t["since"])
            for group in (answered, desk):
                group.sort(key=lambda t: -t["since"])
            done.sort(key=lambda t: -t["closed_at"])
            return {"demo": False,
                    "tasks": [self._entry(t) for t in waiting + answered],
                    "desk": [self._entry(t) for t in desk],
                    "done": [self._entry(t) for t in done]}

    def task(self, slug):
        """The conversation view. Reading it marks the task seen."""
        with self._lock:
            t = self._get(slug)
            if t is None:
                return None
            if t["last"] is not None \
                    and self.svc["seen"].get(slug) != t["last"]["id"]:
                self.svc["seen"][slug] = t["last"]["id"]
                self._save()
            return self._view(t)

    def close(self, slug):
        """"Mark as done", refused as demo's is (`_close_refusal`)."""
        with self._lock:
            t = self._get(slug)
            if t is None:
                return 404, {"ok": False, "reason": "no_such_task"}
            reason = self._close_refusal(t)
            if reason:
                return 409, {"ok": False, "reason": reason}
            self.svc["closed"][slug] = self._clock()
            self._save()
            return 200, {"ok": True}

    def send(self, slug, wait, text=None, option=None, line=None):
        """A message (text) or a lock-in (option letter, plus the exact
        `line` the page showed for it), typed into the session only while
        `wait` is still the wait it answers and the line still matches. Returns
        (http_status, payload); a refusal echoes the text back."""
        with self._lock:
            t = self._get(slug)
            if t is None:
                return 404, {"ok": False, "reason": "no_such_task"}
            if t["state"] == "ended":
                return 409, {"ok": False, "reason": "session_ended",
                             "text": text}
            if t["state"] != "waiting" or wait != t["wait"]:
                return 409, {"ok": False, "reason": "stale_wait",
                             "text": text}
            kb = _keyboard()
            lockin = None
            try:
                if option is not None:
                    offered = (t["block"] or {}).get("options") or []
                    lockin = next((o for o in offered if o["n"] == option),
                                  None)
                    if lockin is None:
                        return 400, {"ok": False, "reason": "no_such_option"}
                    if line != lockin["line"]:
                        # Bound to the bytes he saw (playbook: bind the
                        # review to the bytes): the page sends the line it
                        # showed, and a turn re-reported under the same
                        # key since (the agent controls its own reports)
                        # cannot retitle the option he pressed.
                        return 409, {"ok": False, "reason": "stale_wait",
                                     "text": None}
                    text = lockin["line"]
                    payload = kb.lockin_bytes(text)
                else:
                    payload = kb.message_bytes(text if isinstance(text, str)
                                               else "")
                # Before typing: the prompt it makes is submitted at the
                # Enter, inside type_into, so a sent_at taken after it
                # could fall later than the pickup it waits for.
                sent_at = self._clock()
                (self._type or kb.type_into)(
                    gclib.CONTAINER_PREFIX + t["launch"].id, payload)
            except kb.Refused as e:
                return 409, {"ok": False, "reason": e.reason, "text": text}
            except kb.MaybeTyped:
                # The text may be in the session's box already: recorded
                # as delivered, so the wait reads "sent" (no second paste
                # behind it) and, unpicked after PICKUP_WARN_AFTER, the
                # page says to answer at the desk and keeps the text.
                pass
            except kb.Unreachable:
                return 503, {"ok": False, "reason": "unreachable",
                             "text": text}
            mid = "m" + uuid.uuid4().hex[:12]
            self.svc["pending"][slug] = {
                "id": mid, "wait": wait, "launch": t["launch"].id,
                "text": text, "sent_at": sent_at,
                "lockin": text if lockin else None,
                "status": "delivered"}
            self._save()
            return 200, {"ok": True, "status": "delivered", "message": mid,
                         "sent": text}
