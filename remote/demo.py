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

# How long the fake session takes, in seconds. Short enough to try on
# the phone without waiting; long enough to see each state go by.
PICKUP_AFTER = 1.5
REPLY_AFTER = 4.0
# A delivered message still unclaimed this long after it was sent is
# reported `late`, and the page says so. Judged here, on the server's
# clock, so the phone's clock never decides it.
PICKUP_WARN_AFTER = 8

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
                        "Two ways to fix it.",
                "options": [
                    {"n": "A", "title": "Always assume UTC+12",
                     "detail": "About 10 lines. Right this year, but a file "
                               "in another zone goes wrong silently.",
                     "recommended": False},
                    {"n": "B", "title": "Read the zone from the file name, "
                                       "or stop",
                     "detail": "About 40 lines. A wrong zone can't slip "
                               "through; a renamed file stops the run.",
                     "recommended": True},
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
                      "detail": "Five lines and one test. Bar is ship, "
                                "but an endless loop is a correctness bug.",
                      "recommended": True},
                     {"n": "2", "title": "Backlog it",
                      "detail": "Ships today; the loop only spins if the "
                                "server is down.",
                      "recommended": False},
                 ],
                 "talk": "Fix it: it's five lines, and a loop that never "
                         "stops is a bug, not polish."},
                {"text": "Second: one backlog candidate, a faster test "
                         "run. Promote it?",
                 "options": [
                     {"n": "1", "title": "Promote it",
                      "detail": "It goes into the backlog for later.",
                      "recommended": False},
                     {"n": "2", "title": "Drop it",
                      "detail": "The run is 3 minutes; it isn't hurting.",
                      "recommended": True},
                 ],
                 "talk": "Drop it. Three minutes isn't worth an item."},
                {"text": "Last: the handoff says the try-out needs your "
                         "phone. Keep that, or try it at the desk?",
                 "options": [
                     {"n": "1", "title": "Keep the phone try-out",
                      "detail": "Tests the real path, about 20 minutes.",
                      "recommended": True},
                     {"n": "2", "title": "Desk only",
                      "detail": "Faster, but misses the network leg.",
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
                "text": "Plan r1 for the backup job. The brief asks for "
                        "nightly backups to Cranny. My first move is a "
                        "look at what's already backed up. Any thoughts "
                        "before I start?",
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
                     "wait": None, "since": now - 60 * (5 + 7 * i)}
                self._agent_turn(t, s["steps"][0]["text"],
                                 s["steps"][0].get("options"), t["since"])
                self.tasks[slug] = t

    # ---- internals -----------------------------------------------------
    def _id(self, prefix):
        return "%s%d" % (prefix, next(self._ids))

    def _agent_turn(self, t, text, options, at):
        if options:
            # Each option carries the exact line a lock-in of it sends, so
            # the page previews the server's bytes rather than its own copy.
            options = [dict(o, line=lockin_line(o)) for o in options]
        t["turns"].append({"id": self._id("t"), "from": "agent",
                           "at": _iso(at), "text": text, "say": None,
                           "options": options})
        t["state"] = "waiting"
        t["wait"] = self._id("w")
        t["since"] = at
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
            t["state"] = "working"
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
                t["turns"].append({"id": self._id("t"), "from": "agent",
                                   "at": _iso(at), "say": None,
                                   "options": None,
                                   "text": "Fake reply. " + s["done"]})
                t["state"], t["wait"] = "working", None
            return
        ack = s["done"].format(n=p["lockin"]["n"])
        t["step"] += 1
        if t["step"] < len(s["steps"]):
            nxt = s["steps"][t["step"]]
            self._agent_turn(t, ack + " " + nxt["text"],
                             nxt.get("options"), at)
        elif s.get("finish"):
            self._agent_turn(t, ack + " " + s["finish"], None, at)
        else:
            t["turns"].append({"id": self._id("t"), "from": "agent",
                               "at": _iso(at), "text": ack, "say": None,
                               "options": None})
            t["state"], t["wait"] = "working", None

    def _view(self, t):
        s = t["script"]
        p = t["pending"]
        return {
            "demo": True,
            "task": t["slug"], "title": s["title"], "stage": s["stage"],
            "round": s["round"], "kind": s["kind"],
            "state": t["state"], "wait": t["wait"],
            "pending": None if p is None else {
                "id": p["id"], "status": p["status"],
                "sent_at": _iso(p["at"]), "late": p.get("late", False)},
            "turns": t["turns"],
        }

    # ---- the API the server calls ----------------------------------------
    def queue(self):
        with self._lock:
            items = []
            for t in self.tasks.values():
                self._advance(t)
                if t["state"] != "waiting":
                    continue
                s = t["script"]
                items.append({"task": t["slug"], "title": s["title"],
                              "stage": s["stage"], "round": s["round"],
                              "kind": s["kind"], "line": s["line"],
                              "waiting_since": _iso(t["since"]),
                              "unseen": not t["seen"]})
            items.sort(key=lambda i: i["waiting_since"])
            return {"demo": True, "next_failure": self.next_failure,
                    "tasks": items}

    def task(self, slug):
        """The conversation view. Reading it marks the task seen."""
        with self._lock:
            t = self.tasks.get(slug)
            if t is None:
                return None
            self._advance(t)
            t["seen"] = True
            return self._view(t)

    def send(self, slug, wait, text=None, option=None):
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
            if fail == "session_ended":
                t["state"], t["wait"] = "ended", None
            if t["state"] == "ended":
                return 409, {"ok": False, "reason": "session_ended",
                             "text": text}
            if t["state"] != "waiting" or wait != t["wait"]:
                return 409, {"ok": False, "reason": "stale_wait",
                             "text": text}
            lockin = None
            if option is not None:
                offered = t["turns"][-1].get("options") or []
                lockin = next((o for o in offered if o["n"] == option), None)
                if lockin is None:
                    return 400, {"ok": False, "reason": "no_such_option"}
                text = lockin_line(lockin)
            now = self._clock()
            mid = self._id("m")
            t["turns"].append({"id": self._id("t"), "from": "you",
                               "via": "phone", "at": _iso(now),
                               "text": text,
                               "lockin": None if lockin is None else
                               {"n": lockin["n"], "title": lockin["title"]}})
            t["pending"] = {"id": mid, "status": "delivered", "at": now,
                            "text": text, "lockin": lockin, "late": False,
                            "stuck": fail == "not_picked_up"}
            t["state"], t["wait"] = "sent", None
            return 200, {"ok": True, "status": "delivered", "message": mid,
                         "sent": text}

    def set_failure(self, kind):
        if kind not in FAILURES:
            return False
        with self._lock:
            self.next_failure = kind
        return True


def _clip(text, n=70):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "\u2026"
