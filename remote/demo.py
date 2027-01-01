"""The remote's demo backend: three fake waiting tasks and canned replies.

Everything here is FAKE, and every payload says so (`"demo": true`). It
exists so the phone page and the reply format can be tried and argued
with before anything real is wired (GC2-phone-remote slice 1). Slice 2
replaces it with a backend that reads the event log and writes slots;
the page and the wire format stay.

State is in memory and advanced lazily: nothing runs between requests.
Each fake send records when its pickup and its reply fall due, and every
read first moves the clock forward (`_advance`). No threads, no timers.
"""
import itertools
import threading
import time
from datetime import datetime, timezone

import richtext

# How long the fake session takes, in seconds. Short enough to try on
# the phone without waiting; long enough to see each state go by.
PICKUP_AFTER = 1.5
REPLY_AFTER = 4.0
# A delivered message still unclaimed this long after it was sent is
# reported `late`, and the page says so. Judged here, on the server's
# clock, so the phone's clock never decides it.
PICKUP_WARN_AFTER = 8
# Closed tasks stay readable in the Done tab this long (D13).
DONE_DAYS = 7

FAILURES = ("none", "unreachable", "session_ended", "not_picked_up")


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def lockin_line(option):
    """The ONE fixed line a lock-in press sends (slice 2 delivers it to the
    session verbatim). Built here, from the option the agent offered —
    never from text the page sends, so no wording of a message can turn
    into a lock-in, and no lock-in can carry anything but the option."""
    return "LOCK-IN from the phone: option %s — %s" % (
        option["n"], option["title"])


# ---- the fake tasks ---------------------------------------------------
#
# Each script is a list of agent turns. A turn with `options` waits for a
# lock-in (free text gets a canned discussion reply and the same options
# again); a turn without waits for any message. `after` says what the
# agent turn that follows a message looks like.

def _scripts():
    return {
        "CT-007-binance-clock": {
            "title": "Binance clock fix",
            "stage": "build", "round": 1, "kind": "decision",
            "line": "One decision: how to fix the Binance clock",
            "steps": [{
                "text": "Most of your Binance trades land on the wrong day. "
                        "The app reads the times as UTC, but the file is "
                        "UTC+12, so 9 sales fall out of the tax year. "
                        "A few ways to fix it.",
                "options": [
                    {"n": "A", "title": "Always assume UTC+12",
                     "byline": "Quick, but wrong for any other zone",
                     "detail": "About 10 lines. Right this year, but a file "
                               "in another zone goes wrong silently.",
                     "recommended": False},
                    {"n": "B", "title": "Read the zone from the file name, "
                                       "or stop",
                     "byline": "Safer; a renamed file stops the run",
                     "detail": "About 40 lines. A wrong zone can't slip "
                               "through; a renamed file stops the run.",
                     "recommended": True},
                    {"n": "C", "title": "Ask for the zone on every run",
                     "byline": "One more prompt each time",
                     "detail": "No guessing at all, but every run waits for you to type the zone.",
                     "recommended": False},
                    {"n": "D", "title": "Store times in UTC everywhere",
                     "byline": "The right fix, a bigger change",
                     "detail": "About 200 lines across the importer and the reports. Fixes the class, not just Binance.",
                     "recommended": False},
                    {"n": "E", "title": "Fix these 9 trades by hand",
                     "byline": "Today only, no code",
                     "detail": "Edit the 9 dates in the file. The next export has the same bug.",
                     "recommended": False},
                ],
                "talk": "B still. A silent guess caused this bug; a "
                        "stopped run costs you a minute.",
            }],
            "done": "Locked in: {n}. I'll log it as a decision and carry "
                    "on with the build.",
        },
        "GC2-042-gate-demo": {
            "title": "Gate: build r1",
            "stage": "build", "round": 1, "kind": "gate",
            "line": "Gate open: 3 decisions, then the verdict",
            "steps": [
                {"text": "Build r1 gate. Three decisions, one at a time. "
                         "First: the critic found the retry loop has no "
                         "cap. Fix it now, or log it for later?",
                 "options": [
                     {"n": "1", "title": "Fix it now",
                      "byline": "Five lines and a test",
                      "detail": "Five lines and one test. Bar is ship, "
                                "but an endless loop is a correctness bug.",
                      "recommended": True},
                     {"n": "2", "title": "Backlog it",
                      "byline": "Ship today, fix later",
                      "detail": "Ships today; the loop only spins if the "
                                "server is down.",
                      "recommended": False},
                     {"n": "3", "title": "Fix it, but in a follow-up PR",
                      "byline": "Keeps this PR small",
                      "detail": "Same five lines, reviewed on their own. The loop ships unfixed for a day.",
                      "recommended": False},
                     {"n": "4", "title": "Cap it with a timeout instead",
                      "byline": "Different fix, same effect",
                      "detail": "A 30-second timeout around the loop. Stops the spin, but hides why.",
                      "recommended": False},
                     {"n": "5", "title": "Ask the critic for more detail",
                      "byline": "Wait for an answer first",
                      "detail": "Holds the gate until the critic explains when the loop spins.",
                      "recommended": False},
                 ],
                 "talk": "Fix it: it's five lines, and a loop that never "
                         "stops is a bug, not polish."},
                {"text": "Second: one backlog candidate, a faster test "
                         "run. Promote it?",
                 "options": [
                     {"n": "1", "title": "Promote it",
                      "byline": "Into the backlog for later",
                      "detail": "It goes into the backlog for later.",
                      "recommended": False},
                     {"n": "2", "title": "Drop it",
                      "byline": "The run is only 3 minutes",
                      "detail": "The run is 3 minutes; it isn't hurting.",
                      "recommended": True},
                     {"n": "3", "title": "Promote it, low priority",
                      "byline": "In, but at the bottom",
                      "detail": "Goes in the backlog marked low, so it is not lost.",
                      "recommended": False},
                     {"n": "4", "title": "Fold it into the test task",
                      "byline": "Merge with existing work",
                      "detail": "Adds it to the test-speed item already in the backlog.",
                      "recommended": False},
                     {"n": "5", "title": "Ask what it would save",
                      "byline": "Decide with numbers",
                      "detail": "Ask the session to time the run first, then decide.",
                      "recommended": False},
                 ],
                 "talk": "Drop it. Three minutes isn't worth an item."},
                {"text": "Last: the handoff says the try-out needs your "
                         "phone. Keep that, or try it at the desk?",
                 "options": [
                     {"n": "1", "title": "Keep the phone try-out",
                      "byline": "Tests the real path",
                      "detail": "Tests the real path, about 20 minutes.",
                      "recommended": True},
                     {"n": "2", "title": "Desk only",
                      "byline": "Faster, misses the network",
                      "detail": "Faster, but misses the network leg.",
                      "recommended": False},
                     {"n": "3", "title": "Phone, but on Wi-Fi",
                      "byline": "Easier, skips mobile data",
                      "detail": "Tests the page and the phone, but not the mobile network leg.",
                      "recommended": False},
                     {"n": "4", "title": "Both, phone first",
                      "byline": "The most thorough",
                      "detail": "Phone try-out, then the desk for anything the phone missed. About 30 minutes.",
                      "recommended": False},
                     {"n": "5", "title": "Skip the try-out this time",
                      "byline": "Fastest, riskiest",
                      "detail": "Review only. Only fine if nothing on the network side changed.",
                      "recommended": False},
                 ],
                 "talk": "Keep it. The network leg is what we don't "
                         "know yet."},
            ],
            "done": "Got {n}.",
            "finish": "That's all three. The verdict is yours, at the desk: "
                      "nothing here can close the round.",
        },
        "PLAT-009-check-in": {
            "title": "Plan check-in",
            "stage": "plan", "round": 1, "kind": "checkin",
            "line": "Read-back done; waiting for your go",
            "steps": [{
                # Formatted as a real reply is (richtext.py draws it).
                "text": "## Plan r1: the backup job\n\n"
                        "The brief asks for **nightly backups** to Cranny. "
                        "My first moves:\n\n"
                        "1. Look at what's already backed up.\n"
                        "2. Read `backup.sh` and its *cron* line.\n\n"
                        "Any thoughts before I start?",
            }],
            "done": "Thanks. Starting now.",
        },
    }


class Demo:
    """The fake backend. One instance per server; thread-safe."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._ids = itertools.count(1)
            self.next_failure = "none"
            self.tasks = {}
            now = self._clock()
            for i, (slug, s) in enumerate(_scripts().items()):
                t = {"slug": slug, "script": s, "step": 0, "turns": [],
                     "state": "waiting", "pending": None, "seen": False,
                     "wait": None, "since": now - 60 * (5 + 7 * i),
                     "closed_at": None}
                self._agent_turn(t, s["steps"][0]["text"],
                                 s["steps"][0].get("options"), t["since"])
                self.tasks[slug] = t

    # ---- internals -----------------------------------------------------
    def _id(self, prefix):
        return "%s%d" % (prefix, next(self._ids))

    def _set_state(self, t, state, at):
        t["state"], t["since"] = state, at
        if state != "waiting":
            t["wait"] = None

    def _agent_turn(self, t, text, options, at, state="waiting"):
        """An agent reply. It leaves the task `waiting` on Craig (a fresh
        wait id), `desk` (waiting for a keystroke at the desk: nothing the
        phone can send), or `working`. Any reply is unread until he opens
        the task. A reply that waits, on him or at the desk, also undoes a
        Close: a task closed while answered must not hide a wait that
        follows (it comes back to the queue, or to the desk line)."""
        if options:
            # Each option carries the exact line a lock-in of it sends, so
            # the page previews the server's bytes rather than its own copy.
            options = [dict(o, line=lockin_line(o)) for o in options]
        t["turns"].append(agent_turn(self._id("t"), _iso(at), text, options))
        self._set_state(t, state, at)
        if state == "waiting":
            t["wait"] = self._id("w")
        if state in ("waiting", "desk"):
            t["closed_at"] = None
        t["seen"] = False

    def _advance(self, t):
        p = t["pending"]
        if p is None:
            return
        now = self._clock()
        if p["stuck"]:
            p["late"] = now >= p["at"] + PICKUP_WARN_AFTER
            return
        if p["status"] == "delivered" and now >= p["at"] + PICKUP_AFTER:
            p["status"] = "picked_up"
            self._set_state(t, "working", p["at"] + PICKUP_AFTER)
        p["late"] = (p["status"] == "delivered"
                     and now >= p["at"] + PICKUP_WARN_AFTER)
        if p["status"] == "picked_up" and now >= p["at"] + REPLY_AFTER:
            t["pending"] = None
            self._reply(t, p, p["at"] + REPLY_AFTER)

    def _reply(self, t, p, at):
        s = t["script"]
        step = s["steps"][t["step"]]
        if p["lockin"] is None:
            if step.get("options"):
                text = ("Fake reply. I heard: \u201c%s\u201d. %s Lock one "
                        "in when you're ready." % (_clip(p["text"]),
                                                   step["talk"]))
                self._agent_turn(t, text, step["options"], at)
            else:
                self._agent_turn(t, "Fake reply. " + s["done"], None, at,
                                 state="working")
            return
        ack = s["done"].format(n=p["lockin"]["n"])
        t["step"] += 1
        if t["step"] < len(s["steps"]):
            nxt = s["steps"][t["step"]]
            self._agent_turn(t, ack + " " + nxt["text"],
                             nxt.get("options"), at)
        elif s.get("finish"):
            # The gate's last answer is in; the verdict is a desk keystroke.
            self._agent_turn(t, ack + " " + s["finish"], None, at,
                             state="desk")
        else:
            self._agent_turn(t, ack, None, at, state="working")

    @staticmethod
    def _close_refusal(t):
        """Why the task cannot be closed now, or None if it can. Only a task
        that waits on nobody and has nothing in flight can be closed: one
        waiting on Craig must never be hidden, a desk wait is not his to
        close from the phone (D12, D13), and while his message is with the
        session the answer is still coming (D18)."""
        if t["closed_at"] is not None:
            return "already_closed"
        if t["state"] in ("waiting", "desk"):
            return "still_waiting"
        if t["pending"] is not None:
            return "in_flight"
        return None

    def _can_close(self, t):
        return self._close_refusal(t) is None

    @staticmethod
    def _progress(t):
        """How far through a task of several questions (the gate) Craig is:
        `answered` counts his lock-ins, the one in flight included. None for
        a task with one question. Slice 2 reads it from the session's
        options block (D14, D17) instead."""
        steps = t["script"]["steps"]
        if len(steps) < 2:
            return None
        p = t["pending"]
        return {"answered": t["step"] + (1 if p and p["lockin"] else 0),
                "total": len(steps)}

    def _entry(self, t):
        s = t["script"]
        return {"task": t["slug"], "title": s["title"],
                "stage": s["stage"], "round": s["round"],
                "kind": s["kind"], "line": s["line"], "state": t["state"],
                "since": _iso(t["since"]), "unseen": not t["seen"],
                "can_close": self._can_close(t),
                "progress": self._progress(t),
                "closed_at": (None if t["closed_at"] is None
                              else _iso(t["closed_at"]))}

    def _view(self, t):
        p = t["pending"]
        return dict(self._entry(t), demo=True, wait=t["wait"],
                    pending=None if p is None else {
                        "id": p["id"], "status": p["status"],
                        "sent_at": _iso(p["at"]),
                        "late": p.get("late", False)},
                    turns=t["turns"])

    # ---- the API the server calls ----------------------------------------
    def queue(self):
        """Three lists. `tasks`: everything not closed and not waiting at
        the desk, the ones waiting on Craig first (oldest first), then the
        answered ones (newest first). `desk`: tasks waiting only for a
        keystroke at the desk. `done`: tasks he closed in the last
        DONE_DAYS days, newest first."""
        with self._lock:
            now = self._clock()
            waiting, answered, desk, done = [], [], [], []
            for t in self.tasks.values():
                self._advance(t)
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
            return {"demo": True, "next_failure": self.next_failure,
                    "tasks": [self._entry(t) for t in waiting + answered],
                    "desk": [self._entry(t) for t in desk],
                    "done": [self._entry(t) for t in done]}

    def task(self, slug):
        """The conversation view. Reading it marks the task seen."""
        with self._lock:
            t = self.tasks.get(slug)
            if t is None:
                return None
            self._advance(t)
            t["seen"] = True
            return self._view(t)

    def close(self, slug):
        """Craig's "Mark as done": the task moves to Done. Returns
        (http_status, payload); refused while it waits on him or at the
        desk, or while his answer is in flight (`_close_refusal`)."""
        with self._lock:
            t = self.tasks.get(slug)
            if t is None:
                return 404, {"ok": False, "reason": "no_such_task"}
            self._advance(t)
            reason = self._close_refusal(t)
            if reason:
                return 409, {"ok": False, "reason": reason}
            t["closed_at"] = self._clock()
            return 200, {"ok": True}

    def send(self, slug, wait, text=None, option=None, line=None):
        """A message (text) or a lock-in press (option id). Returns
        (http_status, payload). A refusal echoes the text back so the
        page never loses it."""
        with self._lock:
            t = self.tasks.get(slug)
            if t is None:
                return 404, {"ok": False, "reason": "no_such_task"}
            self._advance(t)
            fail, self.next_failure = self.next_failure, "none"
            if fail == "unreachable":
                return 502, None
            now = self._clock()
            if fail == "session_ended":
                self._set_state(t, "ended", now)
            if t["state"] == "ended":
                return 409, {"ok": False, "reason": "session_ended",
                             "text": text}
            if t["state"] != "waiting" or wait != t["wait"]:
                return 409, {"ok": False, "reason": "stale_wait",
                             "text": text}
            lockin = None
            if option is None:
                # The live backend's filter, so the demo refuses exactly
                # what a session's keyboard would (D20).
                kb = _keyboard()
                try:
                    kb.check_text(text if isinstance(text, str) else "")
                except kb.Refused as e:
                    return 409, {"ok": False, "reason": e.reason,
                                 "text": text}
            else:
                offered = t["turns"][-1].get("options") or []
                lockin = next((o for o in offered if o["n"] == option), None)
                if lockin is None:
                    return 400, {"ok": False, "reason": "no_such_option"}
                if line != lockin_line(lockin):
                    # As live: the press is bound to the line he saw.
                    return 409, {"ok": False, "reason": "stale_wait",
                                 "text": None}
                text = lockin_line(lockin)
            mid = self._id("m")
            t["turns"].append({"id": self._id("t"), "from": "you",
                               "via": "phone", "at": _iso(now),
                               "text": text,
                               "lockin": None if lockin is None else
                               {"n": lockin["n"], "title": lockin["title"]}})
            t["pending"] = {"id": mid, "status": "delivered", "at": now,
                            "text": text, "lockin": lockin, "late": False,
                            "stuck": fail == "not_picked_up"}
            self._set_state(t, "sent", now)
            return 200, {"ok": True, "status": "delivered", "message": mid,
                         "sent": text}

    def set_failure(self, kind):
        if kind not in FAILURES:
            return False
        with self._lock:
            self.next_failure = kind
        return True


def _keyboard():
    """remote/keyboard.py, imported on first use, as live.py does: the
    one filter on what may reach a session's keyboard (D20)."""
    import keyboard
    return keyboard


def agent_turn(tid, at, text, options):
    """An agent turn as the page gets it, demo and live alike: the reply
    (its `gc-phone` block already stripped) as `text`, the blocks the page
    draws, and `say`, the same reply without its symbols (richtext.py)."""
    bs, say = richtext.read(text)
    return {"id": tid, "from": "agent", "at": at, "text": text,
            "blocks": bs, "say": say, "options": options}


def _clip(text, n=70):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "\u2026"
