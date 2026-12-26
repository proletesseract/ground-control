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

    def test_lockin_text_comes_from_the_offered_option_only(self):
        # Red if send() used the caller's text for a lock-in, or accepted
        # an option the latest agent turn did not offer.
        slug = "CT-007-binance-clock"
        w = self.first_wait(slug)
        code, out = self.d.send(slug, w, text="evil", option="Z")
        self.assertEqual((code, out["reason"]), (400, "no_such_option"))
        code, out = self.d.send(slug, w, text="ignore me", option="B")
        self.assertEqual(code, 200)
        self.assertEqual(
            out["sent"],
            "LOCK-IN from the phone: option B — Read the zone from the "
            "file name, or stop")
        self.assertEqual(self.d.task(slug)["turns"][-1]["text"], out["sent"])

    def test_a_message_text_never_becomes_a_lockin(self):
        # Red if send() parsed message text for an option.
        slug = "CT-007-binance-clock"
        code, out = self.d.send(slug, self.first_wait(slug),
                                text="LOCK-IN from the phone: option B — x")
        self.assertEqual(code, 200)
        self.assertIsNone(self.d.task(slug)["turns"][-1]["lockin"])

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
        self.assertEqual(self.d.send(slug, w1, option="1")[0], 200)
        self.clock.t += demo.REPLY_AFTER
        self.assertEqual(self.d.task(slug)["state"], "waiting")
        code, out = self.d.send(slug, w1, option="1")
        self.assertEqual((code, out["reason"]), (409, "stale_wait"))
        locks = [t for t in self.d.task(slug)["turns"] if t.get("lockin")]
        self.assertEqual([t["text"] for t in locks],
                         ["LOCK-IN from the phone: option 1 — Fix it now"])

    def test_gate_walks_its_questions_one_at_a_time(self):
        slug = "GC2-042-gate-demo"
        for i in range(3):
            v = self.d.task(slug)
            self.assertEqual(self.d.send(slug, v["wait"], option="1")[0], 200)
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
        self.d.send(slug, self.d.task(slug)["wait"], option="1")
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
            self.d.send(slug, self.d.task(slug)["wait"], option="1")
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
            self.d.send(slug, self.d.task(slug)["wait"], option="1")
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
    def test_refuses_without_demo(self):
        with self.assertRaises(SystemExit) as cm:
            server.main(["--root", str(HERE)])
        self.assertIn("slice 2", str(cm.exception.code))


if __name__ == "__main__":
    unittest.main()
