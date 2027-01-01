#!/usr/bin/env python3
"""Unit tests for the phone remote (stdlib unittest, no network beyond
loopback). Run: python3 remote/test_remote.py — tests/test_matrix.py runs
it too, so it is part of "the matrix is green".

Slice 1 covers the demo backend and the HTTP wall. Each security-shaped
test names, in its comment, the production change that turns it red.
"""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import demo  # noqa: E402
import server  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


class DemoBackend(unittest.TestCase):

    def dline(self, slug, n):
        """The line the page shows for option n of the latest turn (the
        lock-in is bound to it)."""
        opts = self.d.tasks[slug]["turns"][-1].get("options") or []
        return next((o["line"] for o in opts if o["n"] == n), None)
    def setUp(self):
        self.clock = FakeClock()
        self.d = demo.Demo(clock=self.clock)

    def first_wait(self, slug):
        return self.d.task(slug)["wait"]

    def test_queue_is_one_item_per_task(self):
        q = self.d.queue()
        self.assertTrue(q["demo"])
        slugs = [t["task"] for t in q["tasks"]]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(len(slugs), 3)
        kinds = {t["kind"] for t in q["tasks"]}
        self.assertEqual(kinds, {"decision", "gate", "checkin"})
        # Waiting tasks oldest first: the longest wait is the top row.
        # Red if queue() sorted them newest first.
        self.assertEqual(slugs, ["PLAT-009-check-in", "GC2-042-gate-demo",
                                 "CT-007-binance-clock"])

    def test_options_carry_the_server_built_lockin_line(self):
        v = self.d.task("CT-007-binance-clock")
        for o in v["turns"][-1]["options"]:
            self.assertEqual(o["line"], demo.lockin_line(o))

    def test_a_lockin_is_bound_to_the_line_the_page_showed(self):
        # As live (critique r3 B1): red if a press were typed with a title
        # other than the one the page showed, or with no line at all.
        slug = "CT-007-binance-clock"
        w = self.first_wait(slug)
        for line in ("LOCK-IN from the phone: option B — something else",
                     None):
            code, out = self.d.send(slug, w, option="B", line=line)
            self.assertEqual((code, out["reason"]), (409, "stale_wait"))
        self.assertEqual(self.d.task(slug)["state"], "waiting")

    def test_lockin_text_comes_from_the_offered_option_only(self):
        # Red if send() used the caller's text for a lock-in, or accepted
        # an option the latest agent turn did not offer.
        slug = "CT-007-binance-clock"
        w = self.first_wait(slug)
        code, out = self.d.send(slug, w, text="evil", option="Z")
        self.assertEqual((code, out["reason"]), (400, "no_such_option"))
        code, out = self.d.send(slug, w, text="ignore me", option="B",
                                line=self.dline(slug, "B"))
        self.assertEqual(code, 200)
        self.assertEqual(
            out["sent"],
            "LOCK-IN from the phone: option B — Read the zone from the "
            "file name, or stop")
        self.assertEqual(self.d.task(slug)["turns"][-1]["text"], out["sent"])

    def test_a_message_text_never_becomes_a_lockin(self):
        # Red if send() parsed message text for an option. (Mid-line: a
        # line STARTING with the lock-in prefix is refused by the filter.)
        slug = "CT-007-binance-clock"
        code, out = self.d.send(slug, self.first_wait(slug),
                                text="so LOCK-IN from the phone: option B — x")
        self.assertEqual(code, 200)
        self.assertIsNone(self.d.task(slug)["turns"][-1]["lockin"])

    def test_the_keyboard_filter_refuses_a_command(self):
        # Red if send() stopped running keyboard.check_text on a message:
        # the demo would accept what the live backend refuses.
        slug = "CT-007-binance-clock"
        turns = len(self.d.task(slug)["turns"])
        code, out = self.d.send(slug, self.first_wait(slug), text="/exit")
        self.assertEqual((code, out["ok"], out["reason"], out["text"]),
                         (409, False, "command", "/exit"))
        v = self.d.task(slug)
        self.assertEqual(len(v["turns"]), turns)
        self.assertEqual((v["state"], v["pending"]), ("waiting", None))

    def test_the_keyboard_filter_lets_a_normal_message_through(self):
        # Red if the filter refused ordinary multi-line text.
        slug = "CT-007-binance-clock"
        code, out = self.d.send(slug, self.first_wait(slug),
                                text="why B?\nand what about C")
        self.assertEqual((code, out["sent"]), (200, "why B?\nand what about C"))
        self.assertEqual(self.d.task(slug)["turns"][-1]["from"], "you")

    def test_states_and_reply_timing(self):
        slug = "PLAT-009-check-in"
        self.d.send(slug, self.first_wait(slug), text="go")
        v = self.d.task(slug)
        self.assertEqual((v["state"], v["wait"]), ("sent", None))
        self.assertEqual(v["pending"]["status"], "delivered")
        self.clock.t += demo.PICKUP_AFTER
        self.assertEqual(self.d.task(slug)["pending"]["status"], "picked_up")
        self.clock.t += demo.REPLY_AFTER
        v = self.d.task(slug)
        self.assertIsNone(v["pending"])
        self.assertEqual(v["state"], "working")
        # D13: answered, it stays in the queue (after the waiting ones)
        # until Craig closes it.
        q = self.d.queue()["tasks"]
        self.assertEqual(q[-1]["task"], slug)
        self.assertEqual((q[-1]["state"], q[-1]["can_close"]),
                         ("working", True))

    def test_a_wait_is_used_once(self):
        # Red if send() stopped checking the wait id (a slot reused).
        slug = "GC2-042-gate-demo"
        w = self.first_wait(slug)
        self.assertEqual(self.d.send(slug, w, text="one")[0], 200)
        code, out = self.d.send(slug, w, text="two")
        self.assertEqual((code, out["reason"], out["text"]),
                         (409, "stale_wait", "two"))

    def test_an_old_wait_is_refused_once_the_session_moved_on(self):
        # The critique-r1 scenario: a lock-in sheet opened on question 1,
        # pressed after the session moved to question 2. The session is
        # WAITING again, so only the wait-id comparison refuses it. Red if
        # send() checked state alone (mutant m9 of build r1's sweep), which
        # would match label "1" against question 2's options.
        slug = "GC2-042-gate-demo"
        w1 = self.first_wait(slug)
        self.assertEqual(self.d.send(slug, w1, option="1", line=self.dline(slug, "1"))[0], 200)
        self.clock.t += demo.REPLY_AFTER
        self.assertEqual(self.d.task(slug)["state"], "waiting")
        code, out = self.d.send(slug, w1, option="1", line=self.dline(slug, "1"))
        self.assertEqual((code, out["reason"]), (409, "stale_wait"))
        locks = [t for t in self.d.task(slug)["turns"] if t.get("lockin")]
        self.assertEqual([t["text"] for t in locks],
                         ["LOCK-IN from the phone: option 1 — Fix it now"])

    def test_gate_walks_its_questions_one_at_a_time(self):
        slug = "GC2-042-gate-demo"
        for i in range(3):
            v = self.d.task(slug)
            self.assertEqual(self.d.send(slug, v["wait"], option="1", line=self.dline(slug, "1"))[0], 200)
            self.clock.t += demo.REPLY_AFTER
            self.assertEqual(
                [t["task"] for t in self.d.queue()["tasks"]].count(slug),
                1 if i < 2 else 0)
        last = self.d.task(slug)["turns"][-1]
        self.assertIn("nothing here can close the round", last["text"])
        self.assertIsNone(last["options"])

    def test_progress_counts_answers_through_the_gate(self):
        # D17. Red if _progress ignored the lock-in in flight (the status
        # would say "0 of 3" while question 1's answer is being worked on),
        # or reported progress for a one-question task.
        slug = "GC2-042-gate-demo"
        self.assertEqual(self.d.task(slug)["progress"],
                         {"answered": 0, "total": 3})
        self.d.send(slug, self.d.task(slug)["wait"], option="1", line=self.dline(slug, "1"))
        self.assertEqual(self.d.task(slug)["progress"],
                         {"answered": 1, "total": 3})
        self.clock.t += demo.REPLY_AFTER
        self.assertEqual(self.d.task(slug)["progress"],
                         {"answered": 1, "total": 3})
        self.d.send(slug, self.d.task(slug)["wait"], text="why?")
        self.assertEqual(self.d.task(slug)["progress"]["answered"], 1)
        self.assertIsNone(self.d.task("CT-007-binance-clock")["progress"])

    def test_a_desk_wait_leaves_the_queue_for_the_desk_line(self):
        # D12. Red if the gate's finish left the task `waiting` (it would
        # stay in "Waiting for you"), or if close() stopped refusing a
        # desk wait.
        slug = "GC2-042-gate-demo"
        for _ in range(3):
            self.d.send(slug, self.d.task(slug)["wait"], option="1", line=self.dline(slug, "1"))
            self.clock.t += demo.REPLY_AFTER
        v = self.d.task(slug)
        self.assertEqual((v["state"], v["wait"], v["can_close"]),
                         ("desk", None, False))
        q = self.d.queue()
        self.assertEqual([t["task"] for t in q["desk"]], [slug])
        self.assertNotIn(slug, [t["task"] for t in q["tasks"]])
        self.assertEqual(self.d.close(slug), (409, {
            "ok": False, "reason": "still_waiting"}))
        self.assertEqual(self.d.send(slug, "w-any", text="hi")[1]["reason"],
                         "stale_wait")

    def test_a_task_waiting_on_craig_cannot_be_closed(self):
        # D13's hard rule. Red if _can_close stopped excluding `waiting`.
        slug = "CT-007-binance-clock"
        self.assertFalse(self.d.task(slug)["can_close"])
        self.assertEqual(self.d.close(slug), (409, {
            "ok": False, "reason": "still_waiting"}))
        q = self.d.queue()
        self.assertIn(slug, [t["task"] for t in q["tasks"]])
        self.assertEqual(q["done"], [])

    def answer_checkin(self):
        slug = "PLAT-009-check-in"
        self.d.send(slug, self.first_wait(slug), text="go")
        self.clock.t += demo.REPLY_AFTER
        return slug

    def test_close_moves_an_answered_task_to_done(self):
        slug = self.answer_checkin()
        self.assertEqual(self.d.close(slug), (200, {"ok": True}))
        q = self.d.queue()
        self.assertNotIn(slug, [t["task"] for t in q["tasks"]])
        self.assertEqual([t["task"] for t in q["done"]], [slug])
        self.assertIsNotNone(q["done"][0]["closed_at"])
        self.assertFalse(q["done"][0]["can_close"])
        self.assertEqual(self.d.close(slug)[1]["reason"], "already_closed")

    def test_done_holds_the_last_seven_days(self):
        # Red if queue() dropped the DONE_DAYS window (Done grows forever)
        # or applied it to the wrong clock.
        slug = self.answer_checkin()
        self.d.close(slug)
        self.clock.t += demo.DONE_DAYS * 86400 - 1
        self.assertEqual([t["task"] for t in self.d.queue()["done"]], [slug])
        self.clock.t += 2
        self.assertEqual(self.d.queue()["done"], [])
        self.assertNotIn(slug, [t["task"] for t in self.d.queue()["tasks"]])

    def test_a_closed_task_that_waits_again_returns_as_new(self):
        # D13. Red if _agent_turn stopped clearing closed_at on a wait (the
        # task would stay hidden in Done while waiting on Craig).
        slug = self.answer_checkin()
        self.d.task(slug)
        self.d.close(slug)
        self.d._agent_turn(self.d.tasks[slug], "One more question?", None,
                           self.clock.t)
        q = self.d.queue()
        entry = [t for t in q["tasks"] if t["task"] == slug]
        self.assertEqual(len(entry), 1)
        self.assertEqual((entry[0]["state"], entry[0]["unseen"],
                          entry[0]["closed_at"]), ("waiting", True, None))
        self.assertEqual(q["done"], [])

    def test_nothing_in_flight_can_be_closed(self):
        # D18 (refines D13). Craig's answer is with the session: no Close
        # until the reply is back. Red if _close_refusal stopped checking
        # `pending` (Close flashed up while the next question was coming).
        slug = "GC2-042-gate-demo"
        for i in range(3):
            self.d.send(slug, self.d.task(slug)["wait"], option="1", line=self.dline(slug, "1"))
            self.assertFalse(self.d.task(slug)["can_close"])
            self.assertEqual(self.d.close(slug)[1]["reason"], "in_flight")
            self.clock.t += demo.PICKUP_AFTER
            self.assertFalse(self.d.task(slug)["can_close"])
            self.clock.t += demo.REPLY_AFTER
        self.assertEqual(self.d.task(slug)["state"], "desk")

    def test_a_closed_task_that_reaches_the_desk_lands_on_the_desk_line(self):
        # Critique r2 finding 1, after D18 took away its original route
        # (Close while in flight). A closed task whose session later stops
        # for a desk keystroke must not hide in Done. Red if _agent_turn
        # cleared closed_at only for `waiting`.
        slug = self.answer_checkin()
        self.assertEqual(self.d.close(slug), (200, {"ok": True}))
        self.d._agent_turn(self.d.tasks[slug], "Ready for the verdict.", None,
                           self.clock.t, state="desk")
        q = self.d.queue()
        self.assertEqual([t["task"] for t in q["desk"]], [slug])
        self.assertEqual(q["done"], [])

    def test_close_sees_a_reply_that_fell_due_unpolled(self):
        # Critique r2 finding 2: the D13 race. A reply that waits on Craig
        # has fallen due but nothing has polled; Close must judge the task
        # as it is NOW. Red if close() skipped _advance: the stale pending
        # would answer "in_flight" for a task that is in fact waiting on him.
        slug = "CT-007-binance-clock"
        self.d.send(slug, self.first_wait(slug), text="why B?")
        self.clock.t += demo.REPLY_AFTER
        self.assertEqual(self.d.close(slug), (409, {
            "ok": False, "reason": "still_waiting"}))

    def test_an_unread_reply_marks_an_answered_task_new(self):
        # Red if _agent_turn marked only waiting replies unseen: Craig would
        # not see that an answered task has a reply he has not read.
        slug = "PLAT-009-check-in"
        self.d.send(slug, self.first_wait(slug), text="go")
        self.d.task(slug)
        self.clock.t += demo.REPLY_AFTER
        entry = [t for t in self.d.queue()["tasks"] if t["task"] == slug][0]
        self.assertEqual((entry["state"], entry["unseen"]), ("working", True))

    def test_an_ended_session_can_be_closed(self):
        slug = "CT-007-binance-clock"
        self.d.set_failure("session_ended")
        self.d.send(slug, self.first_wait(slug), text="x")
        self.assertTrue(self.d.task(slug)["can_close"])
        self.assertEqual(self.d.close(slug)[0], 200)

    def test_every_option_has_a_byline(self):
        for t in demo._scripts().values():
            for step in t["steps"]:
                for o in step.get("options") or []:
                    self.assertTrue(o["byline"].strip(), o["title"])

    def test_failures(self):
        slug = "CT-007-binance-clock"
        self.d.set_failure("unreachable")
        self.assertEqual(self.d.send(slug, self.first_wait(slug), text="x"),
                         (502, None))
        # One-shot: the next send is normal again.
        self.assertEqual(self.d.queue()["next_failure"], "none")
        self.d.set_failure("not_picked_up")
        self.d.send(slug, self.first_wait(slug), text="hello")
        self.clock.t += demo.PICKUP_WARN_AFTER + 1
        p = self.d.task(slug)["pending"]
        self.assertEqual((p["status"], p["late"]), ("delivered", True))
        self.d.reset()
        self.d.set_failure("session_ended")
        code, out = self.d.send(slug, self.first_wait(slug), text="keep me")
        self.assertEqual((code, out["reason"], out["text"]),
                         (409, "session_ended", "keep me"))
        self.assertEqual(self.d.task(slug)["state"], "ended")
        self.assertFalse(self.d.set_failure("bogus"))

    def test_reading_a_task_marks_it_seen(self):
        slug = "PLAT-009-check-in"
        unseen = {t["task"]: t["unseen"] for t in self.d.queue()["tasks"]}
        self.assertTrue(unseen[slug])
        self.d.task(slug)
        unseen = {t["task"]: t["unseen"] for t in self.d.queue()["tasks"]}
        self.assertFalse(unseen[slug])


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.make_server(demo.Demo(), port=0)
        cls.srv.RequestHandlerClass.log_message = lambda *a: None
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def req(self, path, body=None, headers=None, method=None):
        h = {} if body is None else {"Content-Type": "application/json",
                                     "X-GC-Remote": "1"}
        h.update(headers or {})
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path),
                                   data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_binds_loopback_only(self):
        # Red if make_server bound 0.0.0.0 (criterion 27 rests on loopback
        # + tailscale serve).
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_page_and_check_are_served(self):
        for path in ("/", "/check", "/app.js", "/style.css"):
            code, _ = self.req(path)
            self.assertEqual(code, 200, path)

    def test_no_traversal_or_unlisted_files(self):
        for path in ("/../server.py", "/..%2fserver.py", "/demo.py",
                     "/server.py", "/.hidden.js", "/page/index.html"):
            code, _ = self.req(path)
            self.assertEqual(code, 404, path)

    def test_post_needs_the_header(self):
        # Red if _read_json stopped checking X-GC-Remote: a page on another
        # origin could then post with a simple (preflight-free) request.
        code, body = self.req("/api/send", {"task": "x", "wait": "w",
                                            "text": "hi"},
                              headers={"X-GC-Remote": ""})
        self.assertEqual(code, 403)
        self.assertIn(b"X-GC-Remote", body)

    def test_post_needs_json(self):
        code, _ = self.req("/api/send", {"text": "hi"},
                           headers={"Content-Type": "text/plain"})
        self.assertEqual(code, 415)

    def test_options_is_refused(self):
        # Red if OPTIONS ever approved a preflight: the X-GC-Remote wall
        # rests on the preflight failing.
        r = urllib.request.Request(
            "http://127.0.0.1:%d/api/send" % self.port, method="OPTIONS")
        try:
            urllib.request.urlopen(r)
            self.fail("OPTIONS answered 2xx")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 403)
            self.assertFalse([h for h in e.headers
                              if h.lower().startswith("access-control-")])

    def test_task_ids_are_matched_whole(self):
        for path in ("/api/task/CT-007-binance-clock%0a", "/api/task/..",
                     "/api/task/."):
            self.assertEqual(self.req(path)[0], 404, path)

    def test_non_string_ids_are_refused_not_crashed(self):
        code, body = self.req("/api/send", {"task": ["x"], "wait": 1,
                                            "text": "hi"})
        self.assertEqual((code, json.loads(body)["reason"]),
                         (400, "bad_request"))

    def test_unreachable_is_a_502(self):
        self.req("/api/demo", {"next": "unreachable"})
        slug = "CT-007-binance-clock"
        w = json.loads(self.req("/api/task/" + slug)[1])["wait"]
        code, body = self.req("/api/send", {"task": slug, "wait": w,
                                            "text": "x"})
        self.assertEqual((code, body), (502, b"Bad Gateway\n"))

    def test_close_over_http(self):
        # Red if /api/close skipped the POST wall or the backend's refusal.
        self.req("/api/demo", {"reset": True})
        slug = "CT-007-binance-clock"
        code, body = self.req("/api/close", {"task": slug},
                              headers={"X-GC-Remote": ""})
        self.assertEqual(code, 403)
        code, body = self.req("/api/close", {"task": slug})
        self.assertEqual((code, json.loads(body)["reason"]),
                         (409, "still_waiting"))
        code, body = self.req("/api/close", {"task": 7})
        self.assertEqual((code, json.loads(body)["reason"]),
                         (400, "bad_request"))
        code, body = self.req("/api/close", {"task": "nope"})
        self.assertEqual((code, json.loads(body)["reason"]),
                         (404, "no_such_task"))

    def test_empty_text_is_refused(self):
        code, body = self.req("/api/send", {"task": "PLAT-009-check-in",
                                            "wait": "w", "text": "  "})
        self.assertEqual((code, json.loads(body)["reason"]), (400, "empty"))


class Cli(unittest.TestCase):
    """The one-shot flags exit without serving (a test that reached
    serve_forever would hang the suite), each against a temp config dir."""

    def setUp(self):
        import contextlib
        import io
        import os
        import tempfile
        self._td = tempfile.TemporaryDirectory()
        self.cfg = Path(self._td.name) / "config"
        self._old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.cfg)
        self.out = io.StringIO()
        self._quiet = contextlib.redirect_stdout(self.out)
        self._quiet.__enter__()

    def tearDown(self):
        import os
        self._quiet.__exit__(None, None, None)
        if self._old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old
        self._td.cleanup()

    def devices(self):
        return json.loads((self.cfg / "gc-remote" / "devices.json")
                          .read_text())

    def test_host_flag_adds_the_host_and_exits(self):
        rc = server.main(["--root", self._td.name,
                          "--host", "x.example.ts.net:8443"])
        self.assertEqual(rc, 0)
        self.assertIn("x.example.ts.net:8443", self.devices()["hosts"])

    def test_forget_devices_exits(self):
        server.main(["--root", self._td.name,
                     "--host", "x.example.ts.net:8443"])
        self.assertEqual(server.main(["--root", self._td.name,
                                      "--forget-devices"]), 0)
        self.assertEqual(self.devices()["devices"], [])



# ---- the live backend (slice 2) -----------------------------------------
#
# Fixtures are GENERATED by the producers, never hand-written (build
# playbook): each launch is a real lib/events.py LaunchEvents writing a
# real event file, every session event goes through the real Collector's
# handle(), and its data is built by bin/gc-event's own BUILDERS from a
# hook payload — the agent turn's from a transcript written in the
# harness's record shapes that builder reads (end marks, uuids, text
# blocks). So the backend is tested against what the log really holds.

import hashlib  # noqa: E402
import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

sys.path.insert(0, str(HERE.parent / "lib"))
import events as ev  # noqa: E402
import gclib  # noqa: E402
import keyboard  # noqa: E402
import live  # noqa: E402


def _load_gc_event():
    loader = importlib.machinery.SourceFileLoader(
        "_gc_event_fixture", str(HERE.parent / "bin" / "gc-event"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


GC_EVENT = _load_gc_event()


def _now_iso():
    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _tick():
    # Event times are to the millisecond: a step apart is a time apart.
    time.sleep(0.004)


def typed(payload):
    """The prompt text a typed paste arrives as: the bytes keyboard.py
    built, without the bracketed-paste markers (and Enter, sent apart)."""
    return payload.decode("utf-8").replace("\x1b[200~", "").replace(
        "\x1b[201~", "")


class FakeLaunch:
    """One launch of a task: LaunchEvents + its Collector, fed the way
    bin/gc-event's main() feeds the socket."""

    def __init__(self, inst, task_dir, state, stage="build"):
        self.le = ev.LaunchEvents(inst.root, task_dir, state, stage,
                                  "claude", log=inst.tmp / "launches.log")
        self.col = ev.Collector(self.le, tempfile.mkdtemp(dir=inst.tmp))
        self.id = self.le.id
        self.sid = str(uuid.uuid4())
        self.tr = inst.tmp / ("tr-%s.jsonl" % self.id)
        self.tr.write_text("")
        self.cwd = str(inst.tmp)
        self.pid = None
        assert self.le.started(
            provider_session_id=self.sid, resumed_provider_session_id=None,
            mode="test", model="m", image="i", image_harness_version="v",
            engine="e") is not None
        _tick()

    def _rec(self, **r):
        r.setdefault("uuid", str(uuid.uuid4()))
        r.setdefault("timestamp", _now_iso())
        with open(self.tr, "a") as f:
            f.write(json.dumps(r) + "\n")
        return r

    def hook(self, etype, payload):
        payload = dict(payload, session_id=self.sid, cwd=self.cwd)
        data = GC_EVENT.BUILDERS[etype](payload)
        if data is not None:
            data["provider_session_id"] = payload.get("session_id")
            written = self.col.handle(json.dumps(
                {"type": etype, "data": data}).encode())
            assert written is not None, (etype, data)
        _tick()

    def prompt(self, text):
        self.pid = str(uuid.uuid4())
        self._rec(type="user", promptId=self.pid,
                  message={"role": "user", "content": text})
        self.hook("prompt_submitted", {
            "hook_event_name": "UserPromptSubmit", "prompt": text,
            "prompt_id": self.pid, "permission_mode": "default"})

    def say(self, text):
        """An assistant record with one text block."""
        return self._rec(type="assistant", promptId=self.pid, message={
            "id": "msg-" + uuid.uuid4().hex, "role": "assistant",
            "model": "m", "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    def mark(self, hook, said):
        """The harness's end mark for a turn ended by `hook`."""
        if hook == "Interrupt":
            self._rec(type="user", interruptedMessageId=said["message"]["id"],
                      message={"role": "user", "content": "[interrupted]"})
        else:
            self._rec(type="system", subtype="stop_hook_summary")
        _tick()

    def report(self, text, hook="Stop", pid=None, **extra):
        self.hook("agent_turn_ended", dict({
            "hook_event_name": hook, "transcript_path": str(self.tr),
            "last_assistant_message": text, "prompt_id": pid or self.pid,
            "context_window": 200000}, **extra))

    def turn(self, text, hook="Stop", **extra):
        self.mark(hook, self.say(text))
        self.report(text, hook, **extra)

    def sub_start(self, aid):
        self.hook("subagent_started", {"agent_id": aid,
                                       "agent_type": "explorer"})

    def sub_end(self, aid):
        self.hook("subagent_ended", {"agent_id": aid, "agent_type":
                                     "explorer",
                                     "last_assistant_message": "done"})

    def end(self):
        assert self.le.ended(provider_session_id=self.sid, exit_code=0,
                             duration_s=1) is not None
        _tick()


class Instance:
    """A temp instance in `plain` storage mode, so the real writer writes
    without a git repo to ask."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.root = tmp / "inst"
        (self.root / ".gc").mkdir(parents=True)
        (self.root / ".gc" / "settings.json").write_text(
            json.dumps({"eventLogStorage": "plain"}))

    def task(self, slug, stage="build"):
        task_dir = self.root / "domains/d/projects/p/tasks" / slug
        task_dir.mkdir(parents=True)
        (task_dir / "state.yaml").write_text(
            "lane: routed\nstage: %s\nround: 2\n" % stage)
        state = {"lane": "routed", "stage": stage, "round": 2}
        gclib.round_dir(task_dir, stage, 2, state).mkdir(parents=True)
        return task_dir, state

    def launch(self, task_dir, state):
        return FakeLaunch(self, task_dir, state)


OPTS = ("Here is the question. More detail follows.\n\n"
        "```gc-phone\n"
        "A Fix it now | small change, ships today | The longer detail.\n"
        "B* Defer it | keeps this round small | Detail two.\n"
        "C Drop it | nothing changes | Detail three.\n"
        "progress 2/3\n"
        "```\n")


class LiveBackend(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        tmp = Path(self._td.name)
        self.inst = Instance(tmp)
        self.typed = []
        self.offset = 0.0
        self.state_dir = tmp / "xdg-state"
        self.slug = "GC2-042-phone-test"
        self.task_dir, self.state = self.inst.task(self.slug)
        self.la = self.inst.launch(self.task_dir, self.state)
        self.la.prompt("/gc-build GC2-042-phone-test")

    def tearDown(self):
        self._td.cleanup()

    def kb(self, container, payload):
        self.typed.append((container, payload))

    def make(self, keyboard_fn=None):
        return live.Live(self.inst.root, keyboard=keyboard_fn or self.kb,
                         state_dir=self.state_dir,
                         clock=lambda: time.time() + self.offset)

    def entry(self, lv, slug=None):
        q = lv.queue()
        rows = [t for g in ("tasks", "desk", "done") for t in q[g]
                if t["task"] == (slug or self.slug)]
        self.assertLessEqual(len(rows), 1)
        return rows[0] if rows else None

    # ---- waiting -------------------------------------------------------
    def test_waiting_is_derived_from_the_turns_and_prompts(self):
        lv = self.make()
        # Red if a live launch with no turn yet read as waiting.
        self.assertEqual(lv.task(self.slug)["state"], "working")
        self.la.turn("All done. Anything else?")
        v = lv.task(self.slug)
        turn_key = [e for e in ev.load_events(self.task_dir)
                    if e["type"] == "agent_turn_ended"][-1]["data"]["turn_key"]
        # Red if the wait id were anything but <launch>:<turn_key>.
        self.assertEqual((v["state"], v["wait"]),
                         ("waiting", "%s:%s" % (self.la.id, turn_key)))
        self.assertFalse(v["demo"])
        self.assertEqual(self.entry(lv)["line"], "All done.")
        # Red if a prompt after the turn did not end the wait.
        self.la.prompt("thanks, carry on")
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["wait"]), ("working", None))
        # An interrupt leaves the session at its prompt too.
        self.la.turn("Stopped.", hook="Interrupt")
        self.assertEqual(lv.task(self.slug)["state"], "waiting")
        # A machine-fired prompt (a hand-back) starts a turn: working.
        # Red if machine-fired prompts were skipped by the wait rule.
        self.la.prompt("<task-notification>bg done</task-notification>")
        self.assertTrue([e for e in ev.load_events(self.task_dir)
                         if e["type"] == "prompt_submitted"][-1]
                        ["data"]["machine_fired"])
        self.assertEqual(lv.task(self.slug)["state"], "working")
        # Its prompt is the harness's, not Craig's: not in the conversation.
        self.assertNotIn("bg done", json.dumps(lv.task(self.slug)["turns"]))

    def test_an_api_error_is_not_a_wait(self):
        lv = self.make()
        self.la.turn("Overloaded.", hook="StopFailure")
        self.assertEqual([e for e in ev.load_events(self.task_dir)
                          if e["type"] == "agent_turn_ended"][-1]
                         ["data"]["ended_by"], "api_error")
        # Red if any ending (not only stop/interrupt) read as a wait.
        self.assertEqual(lv.task(self.slug)["state"], "working")

    def test_a_late_turn_report_is_ordered_by_ended_at(self):
        # The Stop report runs in the background and can reach the
        # collector after the next prompt (docs/event-log.md): the prompt
        # still follows the turn. Red if turns were timed by `at`.
        lv = self.make()
        pid = self.la.pid
        self.la.mark("Stop", self.la.say("Answer."))
        self.la.prompt("typed straight after")
        self.la.report("Answer.", pid=pid)
        evs = ev.load_events(self.task_dir)
        turn = [e for e in evs if e["type"] == "agent_turn_ended"][-1]
        prompt = [e for e in evs if e["type"] == "prompt_submitted"][-1]
        self.assertLess(turn["data"]["ended_at"], prompt["at"])
        self.assertGreater(turn["at"], prompt["at"])
        self.assertEqual(lv.task(self.slug)["state"], "working")

    def test_a_partial_turn_reported_again_is_one_turn(self):
        # A turn written partial (no end mark within the wait) is written
        # again under the same turn_key once complete. Red if turns were
        # not deduplicated by key, or the first report kept.
        wait = GC_EVENT.TURN_WAIT
        GC_EVENT.TURN_WAIT = 0.05
        try:
            self.la.say("Part one.")
            self.la.report("Part one.")
            self.la.mark("Stop", self.la.say("Part two."))
            self.la.report("Part two.")
        finally:
            GC_EVENT.TURN_WAIT = wait
        reps = [e["data"] for e in ev.load_events(self.task_dir)
                if e["type"] == "agent_turn_ended"]
        self.assertEqual([d["partial"] for d in reps], [True, False])
        self.assertEqual(reps[0]["turn_key"], reps[1]["turn_key"])
        v = self.make().task(self.slug)
        agent = [t for t in v["turns"] if t["from"] == "agent"]
        self.assertEqual([t["text"] for t in agent],
                         ["Part one.\n\nPart two."])
        self.assertEqual(v["wait"], "%s:%s" % (self.la.id,
                                               reps[1]["turn_key"]))

    def test_a_running_subagent_is_not_a_wait(self):
        lv = self.make()
        self.la.sub_start("ag-1")
        self.la.turn("Waiting on the explorer.")
        # Red if running sub-agents were not counted.
        self.assertEqual(lv.task(self.slug)["state"], "working")
        self.la.sub_end("ag-1")
        self.assertEqual(lv.task(self.slug)["state"], "waiting")
        # An end with no start is ignored, not a negative count.
        self.la.sub_end("ag-ghost")
        self.assertEqual(lv.task(self.slug)["state"], "waiting")

    def test_background_tasks_are_not_a_wait(self):
        lv = self.make()
        self.la.turn("Test run in the background.",
                     background_tasks=[{"id": "b1"}])
        # Red if provider_data.background_tasks were not read.
        self.assertEqual(lv.task(self.slug)["state"], "working")
        self.la.prompt("ok")
        self.la.turn("Background run finished.", background_tasks=[])
        self.assertEqual(lv.task(self.slug)["state"], "waiting")

    def test_an_ended_session_is_ended(self):
        lv = self.make()
        self.la.turn("Bye?")
        self.la.end()
        e = self.entry(lv)
        self.assertEqual((e["state"], e["can_close"]), ("ended", True))
        self.assertEqual(lv.send(self.slug, None, text="hi"),
                         (409, {"ok": False, "reason": "session_ended",
                                "text": "hi"}))

    def test_one_entry_per_task_newest_live_launch_wins(self):
        lv = self.make()
        self.la.turn("Old launch waits?")
        la2 = self.inst.launch(self.task_dir, self.state)
        self.assertGreater(la2.id, self.la.id)
        e = self.entry(lv)   # asserts exactly one row
        # Red if the oldest live launch were chosen.
        self.assertEqual(e["state"], "working")
        la2.end()
        v = lv.task(self.slug)
        self.assertEqual(v["state"], "waiting")
        self.assertTrue(v["wait"].startswith(self.la.id + ":"))
        self.la.end()
        # None live: the newest launch, ended.
        self.assertEqual(self.entry(lv)["state"], "ended")

    def test_a_task_with_no_event_files_does_not_appear(self):
        self.inst.task("PLAT-1-quiet")
        lv = self.make()
        self.assertIsNone(self.entry(lv, "PLAT-1-quiet"))
        self.assertIsNone(lv.task("PLAT-1-quiet"))

    def test_entry_fields_come_from_the_launch(self):
        lv = self.make()
        self.la.turn(OPTS)
        e = self.entry(lv)
        self.assertEqual(set(e), {"task", "title", "stage", "round", "kind",
                                  "line", "state", "since", "unseen",
                                  "can_close", "progress", "closed_at"})
        self.assertEqual((e["stage"], e["round"], e["kind"], e["title"]),
                         ("build", 2, "question", "Phone test"))
        self.assertEqual(e["progress"], {"answered": 1, "total": 3})
        # The gate's phase makes a gate item.
        gclib.round_dir(self.task_dir, "build", 2, self.state).joinpath(
            "gate.md").write_text("x")
        self.la.prompt("next one")
        self.la.turn("Gate question?")
        self.assertEqual(self.entry(lv)["kind"], "gate")

    # ---- the options block -------------------------------------------
    def test_options_block_is_parsed_into_options(self):
        lv = self.make()
        self.la.turn(OPTS)
        v = lv.task(self.slug)
        t = v["turns"][-1]
        self.assertEqual(t["text"],
                         "Here is the question. More detail follows.")
        self.assertEqual([o["n"] for o in t["options"]], ["B", "A", "C"])
        self.assertEqual(t["options"][0], {
            "n": "B", "title": "Defer it",
            "byline": "keeps this round small", "detail": "Detail two.",
            "recommended": True,
            "line": demo.lockin_line({"n": "B", "title": "Defer it"})})
        for o in t["options"]:
            self.assertEqual(o["line"], demo.lockin_line(o))
        self.assertEqual(v["line"], "Here is the question.")

    def block(self, *lines, after=""):
        return "Q?\n```gc-phone\n" + "\n".join(lines) + "\n```" + after

    def test_malformed_blocks_are_plain_text(self):
        good = ("A* One | by | detail", "B Two | by | detail")
        self.assertIsNotNone(live.parse_block(self.block(*good))[1])
        bad = {
            "letter order": ("A* One | b | d", "C Two | b | d"),
            "two stars": ("A* One | b | d", "B* Two | b | d"),
            "no star": ("A One | b | d", "B Two | b | d"),
            "stray line": good + ("hello",),
            "blank line": good + ("",),
            "title 61": ("A* " + "t" * 61 + " | b | d", good[1]),
            "byline 91": ("A* t | " + "b" * 91 + " | d", good[1]),
            "detail 601": ("A* t | b | " + "d" * 601, good[1]),
            "empty field": ("A*  | b | d", good[1]),
            "pipe in field": ("A* One | b | d | e", good[1]),
            "progress 3/2": good + ("progress 3/2",),
            "progress 0/2": good + ("progress 0/2",),
            "progress 21/21": good + ("progress 21/21",),
            "two progress": good + ("progress 1/2", "progress 1/2"),
            "desk plus option": ("desk waiting for the verdict", good[0]),
            "one option": ("A* One | b | d",),
            "progress only": ("progress 1/2",),
            "desk too long": ("desk " + "x" * 121,),
        }
        for name, lines in bad.items():
            text = self.block(*lines)
            # Red on any one relaxed rule in parse_block's grammar.
            self.assertEqual(live.parse_block(text), (text, None), name)
        not_last = self.block(*good, after="\nAnd one more thing.")
        self.assertEqual(live.parse_block(not_last), (not_last, None))
        self.assertEqual(live.parse_block(self.block(*good, after="\n \n"))[0],
                         "Q?")
        self.assertIsNotNone(live.parse_block(
            self.block(*good, "progress 20/20"))[1])

    def test_a_malformed_block_offers_nothing(self):
        lv = self.make()
        text = self.block("A One | b | d", "B Two | b | d")
        self.la.turn(text)
        t = lv.task(self.slug)["turns"][-1]
        self.assertEqual((t["text"], t["options"]), (text, None))
        code, out = lv.send(self.slug, lv.task(self.slug)["wait"], option="A")
        self.assertEqual((code, out["reason"]), (400, "no_such_option"))
        self.assertEqual(self.typed, [])

    def test_desk_marker_is_a_desk_wait(self):
        lv = self.make()
        self.la.turn("Over to you.\n```gc-phone\ndesk the build gate "
                     "verdict\n```")
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["wait"]), ("desk", None))
        q = lv.queue()
        self.assertEqual([t["task"] for t in q["desk"]], [self.slug])
        self.assertEqual(q["tasks"], [])
        # Red if the desk line showed the reply's first sentence instead
        # of what the session said it waits for.
        self.assertEqual(q["desk"][0]["line"], "the build gate verdict")

    # ---- send ------------------------------------------------------------
    def test_send_types_the_framed_message_once(self):
        lv = self.make()
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        code, out = lv.send(self.slug, wait, text="yes, go")
        self.assertEqual((code, out["ok"], out["status"], out["sent"]),
                         (200, True, "delivered", "yes, go"))
        self.assertEqual(self.typed, [("gc-" + self.la.id,
                                       keyboard.message_bytes("yes, go"))])
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["pending"]["status"],
                          v["pending"]["id"]),
                         ("sent", "delivered", out["message"]))
        # One message per wait. Red if a sent wait still took a send.
        self.assertEqual(lv.send(self.slug, wait, text="again"),
                         (409, {"ok": False, "reason": "stale_wait",
                                "text": "again"}))
        self.assertEqual(len(self.typed), 1)

    def test_send_names_the_current_wait(self):
        lv = self.make()
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        # Red if send() did not compare the wait id.
        self.assertEqual(lv.send(self.slug, wait + "x", text="hi"),
                         (409, {"ok": False, "reason": "stale_wait",
                                "text": "hi"}))
        self.assertEqual(lv.send("NOPE-1", wait, text="hi")[0], 404)
        self.assertEqual(self.typed, [])

    def test_refused_text_is_echoed_and_never_typed(self):
        lv = self.make()
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        for text, reason in (("/exit", "command"), ("a\x1b[2Jb", "control_char"),
                             ("ok\n" + keyboard.HEADER, "header")):
            self.assertEqual(lv.send(self.slug, wait, text=text),
                             (409, {"ok": False, "reason": reason,
                                    "text": text}))
        self.assertEqual(self.typed, [])
        self.assertEqual(lv.task(self.slug)["state"], "waiting")

    def test_lockin_types_the_offered_options_line(self):
        lv = self.make()
        self.la.turn(OPTS)
        wait = lv.task(self.slug)["wait"]
        # Red if a letter the turn did not offer were accepted.
        self.assertEqual(lv.send(self.slug, wait, option="D"),
                         (400, {"ok": False, "reason": "no_such_option"}))
        self.assertEqual(self.typed, [])
        code, out = lv.send(self.slug, wait, text="ignored", option="C",
                            line=demo.lockin_line({"n": "C", "title": "Drop it"}))
        line = demo.lockin_line({"n": "C", "title": "Drop it"})
        self.assertEqual((code, out["sent"]), (200, line))
        self.assertEqual(self.typed, [("gc-" + self.la.id,
                                       keyboard.lockin_bytes(line))])

    def test_a_lockin_is_bound_to_the_line_the_page_showed(self):
        # Critique r3 B1: the agent controls its own turn reports and can
        # re-report a turn under the same key, retitling option A after
        # Craig read it. Red if the server typed the CURRENT title for a
        # press made on the old one (a forged operator decision, D8).
        lv = self.make()
        self.la.turn(OPTS)
        wait = lv.task(self.slug)["wait"]
        seen = demo.lockin_line({"n": "A", "title": "Retitled since"})
        self.assertEqual(lv.send(self.slug, wait, option="A", line=seen),
                         (409, {"ok": False, "reason": "stale_wait",
                                "text": None}))
        self.assertEqual(lv.send(self.slug, wait, option="A"),
                         (409, {"ok": False, "reason": "stale_wait",
                                "text": None}))
        self.assertEqual(self.typed, [])
        self.assertIsNone(lv.task(self.slug)["pending"])

    def test_afk_does_not_end_a_wait(self):
        # Critique r3 B2: `/afk` is logged, then blocked by its hook, so no
        # turn follows. Red if any logged prompt ended the wait: the task
        # would read `working` and refuse every phone send, exactly when
        # he has stepped away.
        lv = self.make()
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        self.la.prompt("/afk")
        afk = [e for e in ev.load_events(self.task_dir)
               if e["type"] == "prompt_submitted"][-1]
        self.assertEqual(afk["data"]["command"], "afk")
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["wait"]), ("waiting", wait))
        self.assertEqual(lv.send(self.slug, wait, text="yes")[0], 200)

    def test_a_long_phone_message_wrapped_as_pasted_content(self):
        # F34: Claude Code wraps a longer paste in <pasted_content> tags.
        # Red if the phone then showed it as a desk message with the tags
        # and header, or missed it as the pickup.
        lv = self.make()
        self.la.turn("Go on?")
        msg = "one\ntwo\nthree\nfour"
        lv.send(self.slug, lv.task(self.slug)["wait"], text=msg)
        inner = typed(self.typed[0][1])
        self.la.prompt('\n\n<pasted_content id="4761">\n%s\n'
                       '</pasted_content id="4761">\n' % inner.strip("\n"))
        v = lv.task(self.slug)
        self.assertEqual(v["pending"]["status"], "picked_up")
        you = v["turns"][-1]
        self.assertEqual((you["from"], you["via"], you["text"]),
                         ("you", "phone", msg))

    def test_unreachable_is_a_503_and_records_nothing(self):
        def down(container, payload):
            raise keyboard.Unreachable("no socket")
        lv = self.make(down)
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        self.assertEqual(lv.send(self.slug, wait, text="hi"),
                         (503, {"ok": False, "reason": "unreachable",
                                "text": "hi"}))
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["pending"]), ("waiting", None))

    def test_a_failure_while_typing_reads_as_delivered(self):
        # Critique r3 D-def4. The paste may be in the session's box: red if
        # MaybeTyped were answered like Unreachable (503 with the text
        # echoed for a retry), which pastes a second copy behind it.
        def half(container, payload):
            raise keyboard.MaybeTyped("broken pipe before Enter")
        lv = self.make(half)
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        code, body = lv.send(self.slug, wait, text="hi")
        self.assertEqual((code, body["ok"], body["status"]),
                         (200, True, "delivered"))
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["pending"]["status"]),
                         ("sent", "delivered"))
        # A retry finds no wait to answer.
        self.assertEqual(lv.send(self.slug, wait, text="hi")[1]["reason"],
                         "stale_wait")
        # Never picked up: late, and the page says to answer at the desk.
        self.offset = live.PICKUP_WARN_AFTER + 1
        self.assertTrue(lv.task(self.slug)["pending"]["late"])

    def test_a_container_that_is_gone_is_session_ended(self):
        def gone(container, payload):
            raise keyboard.Refused("session_ended", "404")
        lv = self.make(gone)
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        self.assertEqual(lv.send(self.slug, wait, text="hi"),
                         (409, {"ok": False, "reason": "session_ended",
                                "text": "hi"}))
        self.assertIsNone(lv.task(self.slug)["pending"])

    def test_pickup_then_the_reply_clears_pending(self):
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes, go")
        self.la.prompt(typed(self.typed[0][1]))
        v = lv.task(self.slug)
        # Red if the pickup rule never matched the typed prompt.
        self.assertEqual((v["state"], v["pending"]["status"]),
                         ("working", "picked_up"))
        mine = v["turns"][-1]
        self.assertEqual((mine["from"], mine["via"], mine["text"]),
                         ("you", "phone", "yes, go"))
        # Picked up is not late, however long the reply takes.
        self.offset = live.PICKUP_WARN_AFTER + 1
        self.assertFalse(lv.task(self.slug)["pending"]["late"])
        self.offset = 0.0
        self.la.turn("Done.")
        lv.queue()
        # The message text leaves the disk once it is answered (a queue
        # read writes nothing else). Red if the cleared pending were not
        # saved.
        self.assertNotIn("yes, go", lv.path.read_text())
        v = lv.task(self.slug)
        self.assertEqual((v["state"], v["pending"]), ("waiting", None))
        self.assertEqual(lv.svc["pending"], {})

    def test_a_prompt_typed_during_type_into_is_the_pickup(self):
        # The Enter goes inside type_into, so the prompt can be submitted
        # before it returns. Red if sent_at were taken after typing.
        def types_and_enters(container, payload):
            self.typed.append((container, payload))
            self.la.prompt(typed(payload))
        lv = self.make(types_and_enters)
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes")
        self.assertEqual(lv.task(self.slug)["pending"]["status"],
                         "picked_up")

    def test_pickup_compares_at_to_the_millisecond(self):
        # `at` is cut to the millisecond; sent_at is not. Red if a prompt
        # in the same millisecond as the send were not its pickup.
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes")
        self.la.prompt(typed(self.typed[0][1]))
        at = [e for e in ev.load_events(self.task_dir)
              if e["type"] == "prompt_submitted"][-1]["at"]
        lv.svc["pending"][self.slug]["sent_at"] = live._ts(at) + 0.0005
        self.assertEqual(lv.task(self.slug)["pending"]["status"],
                         "picked_up")

    def test_an_earlier_phone_prompt_is_not_the_next_pickup(self):
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="first")
        self.la.prompt(typed(self.typed[0][1]))
        self.la.turn("And then?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="second")
        v = lv.task(self.slug)
        # Red if a prompt from before sent_at could be the pickup.
        self.assertEqual((v["state"], v["pending"]["status"]),
                         ("sent", "delivered"))

    def test_a_pending_send_from_an_ended_launch_is_dropped(self):
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes")
        self.la.end()
        # Red if a send to a gone session stayed in flight for ever.
        e = self.entry(lv)
        self.assertEqual((e["state"], e["can_close"]), ("ended", True))
        la2 = self.inst.launch(self.task_dir, self.state)
        la2.prompt("/gc-build again")
        la2.turn("New launch waits?")
        self.assertIsNone(lv.task(self.slug)["pending"])

    def test_a_lockin_pickup_shows_as_a_lockin(self):
        lv = self.make()
        self.la.turn(OPTS)
        lv.send(self.slug, lv.task(self.slug)["wait"], option="A",
                line=demo.lockin_line({"n": "A", "title": "Fix it now"}))
        self.la.prompt(typed(self.typed[0][1]))
        v = lv.task(self.slug)
        self.assertEqual(v["pending"]["status"], "picked_up")
        self.assertEqual(v["turns"][-1]["lockin"],
                         {"n": "A", "title": "Fix it now"})

    def test_a_prompt_without_the_mark_is_no_pickup(self):
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes, go")
        self.la.prompt("something typed at the desk")
        v = lv.task(self.slug)
        # Red if any prompt after sent_at counted as the pickup.
        self.assertEqual((v["state"], v["pending"]["status"]),
                         ("working", "delivered"))
        self.assertEqual(v["turns"][-1]["via"], "desk")

    def test_late_after_fifteen_seconds(self):
        lv = self.make()
        self.la.turn("Go on?")
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes")
        self.offset = live.PICKUP_WARN_AFTER - 1
        self.assertFalse(lv.task(self.slug)["pending"]["late"])
        self.offset = live.PICKUP_WARN_AFTER + 1
        p = lv.task(self.slug)["pending"]
        # Red if late were never set, or judged off the wrong clock.
        self.assertEqual((p["status"], p["late"]), ("delivered", True))

    def test_answered_at_the_desk_makes_the_wait_stale(self):
        lv = self.make()
        self.la.turn("Go on?")
        wait = lv.task(self.slug)["wait"]
        self.la.prompt("answered here at the desk")
        self.assertEqual(lv.task(self.slug)["state"], "working")
        self.assertEqual(lv.send(self.slug, wait, text="late"),
                         (409, {"ok": False, "reason": "stale_wait",
                                "text": "late"}))
        self.assertEqual(self.typed, [])

    # ---- mark as done ------------------------------------------------
    def test_close_refusals(self):
        lv = self.make()
        self.assertEqual(lv.close("NOPE-1")[0], 404)
        self.la.turn("Go on?")
        self.assertEqual(lv.close(self.slug),
                         (409, {"ok": False, "reason": "still_waiting"}))
        lv.send(self.slug, lv.task(self.slug)["wait"], text="yes")
        # Sent, not yet picked up: in flight.
        self.assertEqual(lv.close(self.slug),
                         (409, {"ok": False, "reason": "in_flight"}))
        self.la.prompt(typed(self.typed[0][1]))
        # Picked up, reply not back: still in flight (state working).
        self.assertEqual(lv.task(self.slug)["state"], "working")
        self.assertEqual(lv.close(self.slug),
                         (409, {"ok": False, "reason": "in_flight"}))
        self.assertFalse(self.entry(lv)["can_close"])
        self.la.turn("Over to you.\n```gc-phone\ndesk the verdict\n```")
        self.assertEqual(lv.close(self.slug),
                         (409, {"ok": False, "reason": "still_waiting"}))
        self.la.prompt("verdict typed at the desk")
        self.assertTrue(self.entry(lv)["can_close"])
        self.assertEqual(lv.close(self.slug), (200, {"ok": True}))
        self.assertEqual(lv.close(self.slug),
                         (409, {"ok": False, "reason": "already_closed"}))

    def test_done_holds_seven_days(self):
        lv = self.make()
        self.la.turn("Go on?")
        self.la.prompt("ok")
        lv.close(self.slug)
        q = lv.queue()
        self.assertEqual([t["task"] for t in q["done"]], [self.slug])
        self.assertEqual(q["tasks"], [])
        self.offset = 7 * 86400 - 60
        self.assertEqual(len(lv.queue()["done"]), 1)
        self.offset = 7 * 86400 + 60
        q = lv.queue()
        # Red if the Done window were dropped or widened.
        self.assertEqual((q["done"], q["tasks"]), ([], []))

    def test_a_later_wait_undoes_a_close(self):
        lv = self.make()
        self.la.turn("Go on?")
        self.la.prompt("ok")
        lv.close(self.slug)
        self.la.turn("Next question?")
        e = self.entry(lv)
        # Red if a wait after the close stayed hidden in Done.
        self.assertEqual((e["state"], e["closed_at"]), ("waiting", None))
        self.assertIn(self.slug, [t["task"] for t in lv.queue()["tasks"]])
        self.assertEqual(lv.svc["closed"], {})

    def test_a_turn_report_landing_after_the_close_reopens(self):
        # The Stop report runs in the background: the turn can END before
        # the close and its report LAND after it. Red if the close were
        # undone only by a turn that ended after it (the hidden wait, D13).
        lv = self.make()
        self.la.turn("Go on?")
        self.la.prompt("ok")
        pid = self.la.pid
        self.la.mark("Stop", self.la.say("Next question?"))
        self.assertEqual(lv.close(self.slug), (200, {"ok": True}))
        self.la.report("Next question?", pid=pid)
        turn = [e for e in ev.load_events(self.task_dir)
                if e["type"] == "agent_turn_ended"][-1]
        closed_iso = demo._iso(lv.svc["closed"][self.slug])
        self.assertLessEqual(turn["data"]["ended_at"][:19], closed_iso[:19])
        e = self.entry(lv)
        self.assertEqual((e["state"], e["closed_at"]), ("waiting", None))

    def test_a_wait_answered_at_the_desk_between_reads_reopens(self):
        # Red if a close were undone only when a READ saw the task waiting:
        # here the wait comes and is answered at the desk with no read in
        # between, and the reply after it must not stay hidden in Done.
        lv = self.make()
        self.la.turn("Go on?")
        self.la.prompt("ok")
        self.assertEqual(lv.close(self.slug), (200, {"ok": True}))
        self.la.turn("Next question?")
        self.la.prompt("answered at the desk")
        e = self.entry(lv)
        self.assertEqual((e["state"], e["closed_at"]), ("working", None))
        self.assertEqual(lv.queue()["done"], [])

    def test_reading_a_task_marks_it_seen(self):
        lv = self.make()
        self.la.turn("Go on?")
        self.assertTrue(self.entry(lv)["unseen"])
        lv.task(self.slug)
        self.assertFalse(self.entry(lv)["unseen"])
        self.la.prompt("ok")
        self.la.turn("Another reply.")
        self.assertTrue(self.entry(lv)["unseen"])

    # ---- the service state ---------------------------------------------
    def test_state_file_lives_outside_the_instance(self):
        lv = self.make()
        self.la.turn("Go on?")
        self.la.prompt("ok")
        lv.close(self.slug)
        key = hashlib.sha256(
            str(self.inst.root.resolve()).encode()).hexdigest()[:16]
        want = self.state_dir.resolve() / "gc-remote" / key / "state.json"
        self.assertEqual(lv.path, want)
        self.assertTrue(want.is_file())
        self.assertFalse(want.is_relative_to(self.inst.root.resolve()))
        self.assertEqual(oct(want.stat().st_mode & 0o777), "0o600")
        # A second backend over the same instance reads it back.
        self.assertIsNotNone(self.make().svc["closed"].get(self.slug))
        # Red if a state dir inside the instance were accepted.
        with self.assertRaises(ValueError):
            live.Live(self.inst.root, keyboard=self.kb,
                      state_dir=self.inst.root / ".gc")
        old = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = str(self.state_dir / "env")
        try:
            self.assertEqual(live.state_path(self.inst.root),
                             (self.state_dir / "env").resolve()
                             / "gc-remote" / key / "state.json")
        finally:
            if old is None:
                del os.environ["XDG_STATE_HOME"]
            else:
                os.environ["XDG_STATE_HOME"] = old

    def test_a_live_reply_carries_its_blocks_and_spoken_form(self):
        lv = self.make()
        self.la.turn("## Two **ways**\n\n" + OPTS)
        v = lv.task(self.slug)
        t = v["turns"][-1]
        # The gc-phone block is stripped BEFORE formatting: red if the
        # fence reached richtext (it would show as a code block).
        self.assertNotIn("pre", [b["k"] for b in t["blocks"]])
        self.assertEqual(t["blocks"][0], {"k": "h", "runs": [
            {"s": "", "t": "Two "}, {"s": "b", "t": "ways"}]})
        self.assertEqual(t["say"], "Two ways.\nHere is the question. More "
                                   "detail follows.")
        self.assertEqual(len(t["options"]), 3)
        # The queue row's line reads the spoken form: red if it showed the
        # raw "## Two **ways**".
        self.assertEqual(self.entry(lv)["line"], "Two ways.")


# ---- the reply's formatting (richtext.py) ------------------------------

class RichText(unittest.TestCase):
    """The reply read for the phone. The page draws `blocks` with fixed
    tags and text nodes only (page_check.mjs's XSS and forged-markup
    checks); these pin what the blocks and the spoken form say."""

    def setUp(self):
        import richtext
        self.rt = richtext

    def kinds(self, text):
        return [b["k"] for b in self.rt.blocks(text)]

    def test_the_subset(self):
        bs = self.rt.blocks("## Next\n\nRead **this** and *that*, "
                            "`code` here.\n\n- one\n  - two\n3. three\n\n"
                            "```py\nx = 1\n```")
        self.assertEqual([b["k"] for b in bs], ["h", "p", "li", "li", "li",
                                                "pre"])
        self.assertEqual(bs[1]["runs"], [
            {"s": "", "t": "Read "}, {"s": "b", "t": "this"},
            {"s": "", "t": " and "}, {"s": "i", "t": "that"},
            {"s": "", "t": ", "}, {"s": "code", "t": "code"},
            {"s": "", "t": " here."}])
        self.assertEqual([(b["d"], b["n"]) for b in bs[2:5]],
                         [(0, None), (1, None), (0, "3.")])
        self.assertEqual(bs[5]["text"], "x = 1")

    def test_code_is_literal_and_wins(self):
        # Red if code spans were parsed for emphasis or links.
        runs = self.rt.blocks("`**not bold** [x](y)` and ``a ` b``")[0]["runs"]
        self.assertEqual(runs[0], {"s": "code", "t": "**not bold** [x](y)"})
        self.assertEqual(runs[-1], {"s": "code", "t": "a ` b"})
        pre = self.rt.blocks("```\n## not a heading\n- not a list\n```")
        self.assertEqual(pre, [{"k": "pre",
                                "text": "## not a heading\n- not a list"}])

    def test_a_link_is_text_with_its_target(self):
        # Red if a link lost its target (the page shows it beside the
        # label, so Craig sees where it points) or kept any markup.
        runs = self.rt.blocks("See [the docs](javascript:void0) now")[0]["runs"]
        self.assertIn({"s": "a", "t": "the docs", "u": "javascript:void0"},
                      runs)
        # A target with brackets in it is not read as a link at all (the
        # narrow class keeps the pattern linear): it shows as typed.
        runs = self.rt.blocks("[w](http://x/a_(b))")[0]["runs"]
        self.assertEqual(runs, [{"s": "", "t": "[w](http://x/a_(b))"}])

    def test_snake_case_and_stray_symbols_stay_literal(self):
        runs = self.rt.blocks("my_file_name and 2 * 3 * 4 and a_b_")[0]["runs"]
        self.assertEqual(runs, [{"s": "", "t": "my_file_name and 2 * 3 * 4 "
                                              "and a_b_"}])

    def test_html_is_text(self):
        bs = self.rt.blocks('<img src=x onerror="alert(1)">\n\n<b>hi</b>')
        self.assertEqual([b["runs"] for b in bs], [
            [{"s": "", "t": '<img src=x onerror="alert(1)">'}],
            [{"s": "", "t": "<b>hi</b>"}]])

    def test_tables_quotes_and_rules(self):
        bs = self.rt.blocks("> quoted **line**\n\n---\n\n| a | b |\n|---|---|\n"
                            "| 1 | 2 |")
        self.assertEqual(bs[0], {"k": "p", "runs": [
            {"s": "", "t": "quoted "}, {"s": "b", "t": "line"}]})
        self.assertEqual(bs[1], {"k": "pre", "table": True,
                                 "text": "| a | b |\n|---|---|\n| 1 | 2 |"})
        self.assertEqual(len(bs), 2)

    def test_the_spoken_form_has_no_symbols(self):
        text = ("## Heading here\n\nUse **bold**, *em*, `remote/live.py` "
                "and [docs](http://x).\n\n- item one\n- item two\n\n"
                "1. Postgres\n2. SQLite\n\n"
                "> quote\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
                "```\nrm -rf /\n```\n\nUnclosed **bold and `tick and # "
                "here.")
        say = self.rt.read(text)[1]
        self.assertEqual(say, "Heading here.\nUse bold, em, remote/live.py "
                              "and docs.\nitem one.\nitem two.\n"
                              "1. Postgres.\n2. SQLite.\nquote\n"
                              "a, b.\n1, 2.\nCode shown on screen.\n"
                              "Unclosed bold and tick and here.")
        for sym in "*`#|>[]":
            self.assertNotIn(sym, say)
        # Critique r4 R2: arithmetic and a home path are read as written.
        self.assertEqual(self.rt.read("2 * 3 = 6 in ~/x")[1],
                         "2 * 3 = 6 in ~/x")

    def test_heading_closing_hashes(self):
        h = lambda s: self.rt._heading(s)
        self.assertEqual([h("Title ##"), h("Title #"), h("C# rocks"),
                          h("a # b"), h("Title   "), h("#")],
                         ["Title", "Title", "C# rocks", "a # b", "Title", ""])

    def test_a_long_reply_is_shown_plain(self):
        big = ("**x** " * 4000) + "\n\nend"
        self.assertGreater(len(big), self.rt.MAX_FORMATTED)
        bs = self.rt.blocks(big)
        self.assertEqual([b["k"] for b in bs], ["p", "p"])
        self.assertTrue(bs[0]["runs"][0]["t"].startswith("**x**"))

    def test_every_pattern_is_linear_on_its_worst_line(self):
        # Every pattern in the family, not only the one that worried us
        # (playbook: a fold is held to the class; a table is tested as a
        # table). Each input is MAX_FORMATTED long and built to make that
        # pattern scan and fail at every start. Red if any pattern is
        # rewritten to backtrack across the line.
        import time as _t
        n = self.rt.MAX_FORMATTED
        worst = {
            "esc": "\\" * n, "code2": ("``a` " * n)[:n],
            "code": "`" + "a" * (n - 1), "link": "[" * n,
            "link2": ("[a](" * n)[:n], "bi": ("***a" * n)[:n],
            "bold": ("**a*b" * n)[:n], "bold2": ("**" + "a*b*" * n)[:n],
            "b2": ("__a" * n)[:n], "i": ("*a " * n)[:n],
            "i2": (" _a" * n)[:n], "heading": "#" * n,
            "rule": "-" * (n - 1) + "x", "item": " " * (n - 3) + "1.x",
            "table": "|" * n, "quote": ">" * n,
            "fence": "```\n" + "`" * (n - 4),
            "b-open": "**" + "a" * n, "i-open": "*" + "a" * n,
            "u-open": "_" + "a" * n, "code2-open": "``" + "a" * n,
            "stars": "*" * n, "unders": "_" * n,
            # Critique r4 R1: a heading with a long blank run (6 s before).
            "heading-blanks": "# a" + " " * (n - 4) + "b",
            "heading-tabs": "# a" + "\t" * (n - 4) + "b",
            "heading-close": "# a" + " #" * ((n - 3) // 2),
        }
        for name, line in worst.items():
            t0 = _t.monotonic()
            self.rt.read(line)
            self.assertLess(_t.monotonic() - t0, 1.0, name)


if __name__ == "__main__":
    unittest.main()
