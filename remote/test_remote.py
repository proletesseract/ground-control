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
        self.assertNotIn(slug, [t["task"] for t in self.d.queue()["tasks"]])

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
        for _ in range(3):
            v = self.d.task(slug)
            self.assertEqual(self.d.send(slug, v["wait"], option="1")[0], 200)
            self.clock.t += demo.REPLY_AFTER
            self.assertEqual(
                [t["task"] for t in self.d.queue()["tasks"]].count(slug), 1)
        last = self.d.task(slug)["turns"][-1]
        self.assertIn("nothing here can close the round", last["text"])
        self.assertIsNone(last["options"])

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
