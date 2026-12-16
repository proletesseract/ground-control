"""Integration over real HTTP — a live ThreadingHTTPServer on a scratch
instance, walked with urllib.

The auth walls are the reason this suite is HTTP rather than in-process:
Host allowlist, token-for-cookie exchange, cookie gate and the mutation
triple (exact Origin + X-GC-UI + JSON content type) are handler-level and
only a real request exercises them. Deleting any one wall from
server.py/auth.py turns a case here red.
"""
import json
import os
import random
import shutil
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.client import HTTPConnection

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

import server as ui_server  # noqa: E402


# The one origin the --dev-origin pair is argued over: refused by the
# default server, accepted by the one launched with the flag. Same
# value both sides, so the flag is the only variable.
PAIRED_DEV_ORIGIN = "http://localhost:5174"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def start(root, dev_origin=None, port=None, probes=50):
    """Bind a live server on a random high port (or the one given —
    the restart case needs the SAME port, since the cookie name embeds
    it). Returns (server, auth, base_url, thread)."""
    port = random.randint(20000, 60000) if port is None else port
    server, auth = ui_server.make_server(root, port=port,
                                         dev_origin=dev_origin,
                                         probes=probes)
    # The access log is the server's, not the suite's — silenced so a
    # verbose run reads as test results.
    server.RequestHandlerClass.log_message = lambda *a, **k: None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, auth, "http://127.0.0.1:%d" % server.server_address[1], \
        thread


def stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def token_exchange(base, token):
    """Walk the ?token= exchange and return the `name=value` cookie pair
    (the redirect is not followed — the Set-Cookie header is the point)."""
    opener = urllib.request.build_opener(NoRedirect)
    try:
        headers = dict(opener.open(base + "/?token=" + token).headers)
    except urllib.error.HTTPError as e:
        headers = dict(e.headers)
    return headers["Set-Cookie"].split(";")[0]


def plain_get(base, port, path, cookie=None):
    """One GET, no fixture state — (status, body) for the standalone
    (second-server) cases."""
    h = {"Host": "127.0.0.1:%d" % port}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(base + path, headers=h, method="GET")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class ServerCase(unittest.TestCase):
    """One server for the class; every method starts from the same tree."""

    DEV_ORIGIN = None

    @classmethod
    def setUpClass(cls):
        cls.inst = fixture.Instance()
        cls.server, cls.auth, cls.base, cls.thread = start(
            cls.inst.root, dev_origin=cls.DEV_ORIGIN)
        cls.cookie = None

    @classmethod
    def tearDownClass(cls):
        stop(cls.server, cls.thread)
        cls.inst.cleanup()

    def setUp(self):
        self.inst.clear_backlog()
        self.inst.item("alpha.md",
                       "---\nstatus: open\npriority: high   # keep\n"
                       "order: 1000\n---\n\n# Alpha\n\nBody.\n")
        self.inst.item("beta.md",
                       "---\nstatus: open\npriority: high\norder: 2000\n"
                       "---\n\n# Beta\n")
        self.inst.item("TEMPLATE.md", "---\nstatus: open\n---\n\n# T\n")
        if type(self).cookie is None:
            type(self).cookie = self.exchange()

    # -- client ----------------------------------------------------------

    def exchange(self):
        return token_exchange(self.base, self.auth.token)

    def raw(self, method, path, headers=None, body=None, cookie=True):
        """One request with the path and headers sent VERBATIM.

        urllib re-quotes and can normalize what it is given; a
        hostile-input case must reach the server unsanitized by its own
        client, and must be read back as a RESPONSE (a dropped
        connection would raise here instead).
        """
        conn = HTTPConnection("127.0.0.1", self.server.server_address[1])
        h = {"Host": "127.0.0.1:%d" % self.server.server_address[1]}
        if cookie and self.cookie:
            h["Cookie"] = self.cookie
        h.update(headers or {})
        try:
            conn.request(method, path, body=body, headers=h)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def req(self, method, path, body=None, headers=None, host=None,
            cookie=True):
        h = dict(headers or {})
        if cookie and self.cookie:
            h["Cookie"] = self.cookie
        if host:
            h["Host"] = host
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, headers=h,
                                   method=method)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def jreq(self, method, path, body=None, origin=None, marker="1",
             ctype="application/json"):
        h = {"X-GC-UI": marker, "Origin": origin or self.base}
        if ctype:
            h["Content-Type"] = ctype
        status, _, raw = self.req(method, path, body, h)
        return status, (json.loads(raw) if raw else None)

    def get(self, path):
        status, headers, raw = self.req("GET", path)
        return status, (json.loads(raw) if raw else None), headers

    # -- shorthands ------------------------------------------------------

    API = "/api/kind/backlog/testdom/testproj"

    def item(self, key):
        return self.get(self.API + "/item/" + key)[1]["item"]

    def sha(self, key):
        return self.item(key)["sha"]


class AuthWallTest(ServerCase):

    def test_bad_host_is_403_before_anything_else(self):
        status, _, raw = self.req("GET", "/api/tree",
                                  host="evil.example:%d"
                                       % self.server.server_address[1])
        self.assertEqual(status, 403)
        self.assertIn(b"bad Host header", raw)

    def test_no_cookie_is_401_json_on_api(self):
        status, headers, raw = self.req("GET", "/api/tree", cookie=False)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw), {"error": "no session"})
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_no_cookie_is_401_text_elsewhere(self):
        status, headers, raw = self.req("GET", "/index.html", cookie=False)
        self.assertEqual(status, 401)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn(b"?token=", raw)

    def test_wrong_cookie_value_is_401(self):
        status, _, _ = self.req("GET", "/api/tree", cookie=False, headers={
            "Cookie": "%s=nope" % self.auth.cookie_name})
        self.assertEqual(status, 401)

    def test_a_shadowing_cookie_does_not_lock_out_the_session(self):
        # Any localhost page can set a cookie under our name (cookies are
        # not port-scoped); a browser then sends BOTH. Accepting only the
        # first would be a 401 lockout (review r1 critique B6).
        name = self.auth.cookie_name
        status, _, _ = self.req("GET", "/api/tree", cookie=False, headers={
            "Cookie": "%s=planted; %s" % (name, self.cookie)})
        self.assertEqual(status, 200)

    def test_bad_token_is_403(self):
        status, _, raw = self.req("GET", "/?token=wrong", cookie=False)
        self.assertEqual(status, 403)
        self.assertIn(b"Bad token", raw)

    def test_token_exchange_sets_an_httponly_lax_cookie_and_redirects(self):
        opener = urllib.request.build_opener(NoRedirect)
        try:
            resp = opener.open(self.base + "/?token=" + self.auth.token)
            status, headers = resp.status, dict(resp.headers)
        except urllib.error.HTTPError as e:
            status, headers = e.code, dict(e.headers)
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/")
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith(self.auth.cookie_name + "="))
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)  # plain-http loopback, stated

    def test_cookie_name_embeds_port_and_root_hash(self):
        self.assertTrue(self.auth.cookie_name.startswith(
            "gcui_%d_" % self.server.server_address[1]))


class MutationWallTest(ServerCase):

    def body(self):
        return {"changes": {"priority": "low"}, "baseSha": self.sha("alpha")}

    def test_missing_marker_header_is_403(self):
        status, payload = self.jreq("PUT", self.API + "/item/alpha",
                                    self.body(), marker="")
        self.assertEqual(status, 403)
        self.assertIn("missing X-GC-UI header", payload["error"])

    def test_foreign_origin_is_403(self):
        status, payload = self.jreq("PUT", self.API + "/item/alpha",
                                    self.body(),
                                    origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertIn("is not this UI", payload["error"])

    def test_non_json_content_type_is_403(self):
        status, payload = self.jreq("PUT", self.API + "/item/alpha",
                                    self.body(), ctype="text/plain")
        self.assertEqual(status, 403)
        self.assertIn("application/json only", payload["error"])

    def test_options_is_403_with_no_cors_headers(self):
        status, headers, _ = self.req("OPTIONS", "/api/tree")
        self.assertEqual(status, 403)
        for name in headers:
            self.assertFalse(name.lower().startswith("access-control-"),
                             name)

    def test_refused_mutations_wrote_nothing(self):
        before = self.inst.read("alpha.md")
        self.jreq("PUT", self.API + "/item/alpha", self.body(), marker="")
        self.jreq("PUT", self.API + "/item/alpha", self.body(),
                  origin="http://evil.example")
        self.assertEqual(self.inst.read("alpha.md"), before)

    def test_a_dev_origin_is_not_allowlisted_by_default(self):
        # --dev-origin is off unless passed: this server was built
        # without it, and DevOriginTest runs the SAME origin against one
        # that was. The flag is the only difference between the two.
        before = self.inst.read("alpha.md")
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha", self.body(),
            origin=PAIRED_DEV_ORIGIN)
        self.assertEqual(status, 403)
        self.assertIn("is not this UI", payload["error"])
        self.assertEqual(self.inst.read("alpha.md"), before)


class HostileInputTest(ServerCase):
    """Malformed input earns a RESPONSE, never a dropped connection.

    Every case here is a value the handler reads before it trusts
    anything — a header, a query parameter, a path segment. The
    assertion that matters in all of them is that `self.raw` returned at
    all: a TypeError out of compare_digest or an int() traceback closes
    the socket, and the client sees a reset rather than a refusal
    (critique r1 R3).
    """

    def mutation_headers(self):
        return {"Origin": self.base, "X-GC-UI": "1",
                "Content-Type": "application/json"}

    def test_non_numeric_content_length_is_400(self):
        headers = self.mutation_headers()
        headers["Content-Length"] = "abc"
        status, raw = self.raw("PUT", self.API + "/item/alpha", headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {"error": "bad Content-Length"})

    def test_negative_content_length_is_400(self):
        # A negative length must never become rfile.read(-1), which
        # blocks until the client goes away.
        headers = self.mutation_headers()
        headers["Content-Length"] = "-1"
        status, raw = self.raw("PUT", self.API + "/item/alpha", headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw), {"error": "bad Content-Length"})

    def test_a_non_ascii_token_is_403(self):
        # compare_digest raises TypeError on non-ASCII str; auth.token_ok
        # refuses on isascii() first. `café`, UTF-8 percent-encoded.
        status, raw = self.raw("GET", "/?token=caf%C3%A9", cookie=False)
        self.assertEqual(status, 403)
        self.assertIn(b"Bad token", raw)

    def test_a_non_ascii_cookie_value_is_401(self):
        # Any localhost page can set a cookie under our name (cookies
        # are not port-scoped), including a non-ASCII one.
        status, raw = self.raw(
            "GET", "/api/tree", cookie=False,
            headers={"Cookie": "%s=caf\xe9" % self.auth.cookie_name})
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw), {"error": "no session"})

    def test_percent_encoded_traversal_in_an_item_key_is_400(self):
        # The segment is unquoted BEFORE the key guard, so %2e%2e%2f
        # arrives as `../` and is refused with the same reason a literal
        # one gets — no second spelling to forget.
        status, raw = self.raw("GET", self.API + "/item/%2e%2e%2fsecret")
        self.assertEqual(status, 400)
        self.assertIn(b"bad item key", raw)


class ReadRouteTest(ServerCase):

    def test_tree(self):
        status, payload, _ = self.get("/api/tree")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"domains": [
            {"name": "testdom", "projects": ["testproj"]}]})

    def test_collection_carries_items_and_the_schema_block(self):
        status, payload, headers = self.get(self.API)
        self.assertEqual(status, 200)
        self.assertEqual(sorted(i["key"] for i in payload["items"]),
                         ["alpha", "beta"])
        self.assertIn("schema", payload)
        self.assertIn("ETag", headers)

    def test_template_is_not_an_item(self):
        _, payload, _ = self.get(self.API)
        self.assertTrue(all(i["key"] != "TEMPLATE" for i in payload["items"]))

    def test_etag_then_304(self):
        _, _, headers = self.get(self.API)
        etag = headers["ETag"]
        status, _, raw = self.req("GET", self.API,
                                  headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(raw, b"")

    def test_etag_changes_when_an_item_changes(self):
        _, _, headers = self.get(self.API)
        self.inst.item("gamma.md", "---\nstatus: open\n---\n\n# G\n")
        _, _, after = self.get(self.API)
        self.assertNotEqual(after["ETag"], headers["ETag"])

    def test_tasks_collection_has_no_schema_block(self):
        self.inst.task("GC-100", "stage: build\nround: 1\n")
        self.addCleanup(shutil.rmtree,
                        str(self.inst.project_dir / "tasks"))
        status, payload, _ = self.get("/api/kind/tasks/testdom/testproj")
        self.assertEqual(status, 200)
        self.assertNotIn("schema", payload)
        self.assertEqual([i["key"] for i in payload["items"]], ["GC-100"])

    def test_item_detail(self):
        item = self.item("alpha")
        self.assertEqual(item["label"], "Alpha")
        self.assertEqual(item["order"], 1000.0)


class PutTest(ServerCase):

    def test_field_edit_keeps_the_inline_comment(self):
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "low"}, "baseSha": self.sha("alpha")})
        self.assertEqual(status, 200)
        text = self.inst.read("alpha.md")
        self.assertIn("priority: low   # keep", text)
        self.assertEqual(payload["sha"], self.sha("alpha"))

    def test_stale_put_is_409_carrying_the_current_bytes(self):
        stale = self.sha("alpha")
        self.jreq("PUT", self.API + "/item/alpha",
                  {"changes": {"priority": "low"}, "baseSha": stale})
        current = self.inst.read("alpha.md")
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "medium"}, "baseSha": stale})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "stale")
        self.assertEqual(payload["current"]["text"], current)
        self.assertEqual(payload["current"]["sha"], self.sha("alpha"))

    def test_status_via_put_is_400(self):
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"status": "resolved"}, "baseSha": self.sha("alpha")})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "refused")
        self.assertIn("lifecycle", payload["reason"])

    def test_missing_base_sha_is_400(self):
        status, payload = self.jreq("PUT", self.API + "/item/alpha",
                                    {"changes": {"priority": "low"}})
        self.assertEqual(status, 400)
        self.assertIn("baseSha", payload["reason"])

    def test_put_on_a_missing_item_is_410(self):
        status, payload = self.jreq("PUT", self.API + "/item/ghost",
                                    {"changes": {}, "baseSha": "x"})
        self.assertEqual(status, 410)
        self.assertEqual(payload, {"error": "gone"})

    def test_raw_repair_round_trip(self):
        self.inst.item("broken.md",
                       "---\nstatus: open\nstatus: open\n---\n\n# B\n")
        item = self.item("broken")
        self.assertIsNotNone(item["needs_repair"])
        status, _ = self.jreq(
            "PUT", self.API + "/item/broken",
            {"raw": "---\nstatus: open\n---\n\n# B\n",
             "baseSha": item["sha"]})
        self.assertEqual(status, 200)
        self.assertIsNone(self.item("broken")["needs_repair"])

    def test_structured_put_on_a_duplicate_identity_item_is_400(self):
        # Duplicate identity is a COLLECTION-level condition the file's
        # own parse never sees — the PUT path asks the same guard rank
        # and lifecycle ask (review r1 finding 2).
        self.inst.item("dup.md", "---\nstatus: open\n---\n\n# D\n")
        self.inst.item("dropped/dup.md", "---\nstatus: dropped\n---\n\n# D\n")
        before = self.inst.read("dup.md")
        status, payload = self.jreq(
            "PUT", self.API + "/item/dup",
            {"changes": {"priority": "low"}, "baseSha": self.sha("dup")})
        self.assertEqual(status, 400)
        self.assertIn("duplicate identity", payload["reason"])
        self.assertEqual(self.inst.read("dup.md"), before)

    def test_raw_put_on_a_duplicate_identity_item_stays_open(self):
        # The raw editor is FM-8's repair hatch; the guard above covers
        # structured writes only (review r1 critique B2).
        self.inst.item("dup.md", "---\nstatus: open\n---\n\n# D\n")
        self.inst.item("dropped/dup.md", "---\nstatus: dropped\n---\n\n# D\n")
        status, _ = self.jreq(
            "PUT", self.API + "/item/dup",
            {"raw": "---\nstatus: open\n---\n\n# D2\n",
             "baseSha": self.sha("dup")})
        self.assertEqual(status, 200)
        self.assertIn("# D2", self.inst.read("dup.md"))

    def test_order_via_put_is_400(self):
        # order is rank-owned: a PUT would bypass every rank guard
        # (review r1 critique B3).
        before = self.inst.read("alpha.md")
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"order": 1500}, "baseSha": self.sha("alpha")})
        self.assertEqual(status, 400)
        self.assertIn("rank-owned", payload["reason"])
        self.assertEqual(self.inst.read("alpha.md"), before)

    def test_raw_must_be_a_string(self):
        status, payload = self.jreq("PUT", self.API + "/item/alpha",
                                    {"raw": 5, "baseSha": self.sha("alpha")})
        self.assertEqual(status, 400)
        self.assertIn("raw must be a string", payload["reason"])

    def test_invalid_json_body_is_400(self):
        conn = HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request("PUT", self.API + "/item/alpha", body=b"{not json",
                     headers={"Host": "127.0.0.1:%d"
                                      % self.server.server_address[1],
                              "Cookie": self.cookie, "X-GC-UI": "1",
                              "Origin": self.base,
                              "Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        conn.close()
        self.assertEqual(resp.status, 400)
        self.assertEqual(payload, {"error": "invalid JSON"})


class RankRouteTest(ServerCase):

    def test_cross_band_drop(self):
        self.jreq("PUT", self.API + "/item/alpha",
                  {"changes": {"priority": "low"},
                   "baseSha": self.sha("alpha")})
        status, payload = self.jreq(
            "POST", self.API + "/item/beta/rank",
            {"band": "low", "preceding": None, "following": "alpha",
             "baseSha": self.sha("beta")})
        self.assertEqual(status, 200)
        self.assertFalse(payload["announced"])
        text = self.inst.read("beta.md")
        self.assertIn("order: 500", text)
        self.assertIn("priority: low", text)

    def test_stale_anchor_is_409_conflict(self):
        status, payload = self.jreq(
            "POST", self.API + "/item/beta/rank",
            {"band": "high", "preceding": None, "following": "ghost",
             "baseSha": self.sha("beta")})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "conflict")
        self.assertIn("not at the top", payload["reason"])

    def test_missing_band_is_400(self):
        status, payload = self.jreq("POST", self.API + "/item/beta/rank",
                                    {"baseSha": self.sha("beta")})
        self.assertEqual(status, 400)
        self.assertIn("band", payload["reason"])


class LifecycleRouteTest(ServerCase):

    def test_resolve_moves_the_file_and_tombstones_the_old_key(self):
        status, payload = self.jreq(
            "POST", self.API + "/item/alpha/lifecycle",
            {"action": "resolve", "note": "done",
             "baseSha": self.sha("alpha")})
        self.assertEqual(status, 200)
        self.assertEqual(payload["key"], "resolved/alpha")
        self.assertTrue((self.inst.backlog / "resolved/alpha.md").is_file())
        self.assertEqual(self.get(self.API + "/item/alpha")[0], 410)
        self.assertEqual(self.item("resolved/alpha")["status"], "resolved")

    def test_resolve_without_a_note_is_400(self):
        status, payload = self.jreq(
            "POST", self.API + "/item/alpha/lifecycle",
            {"action": "resolve", "baseSha": self.sha("alpha")})
        self.assertEqual(status, 400)
        self.assertIn("resolution note", payload["reason"])

    def test_normalize_route(self):
        self.inst.item("stray.md", "---\nstatus: resolved\n---\n\n# S\n")
        status, payload = self.jreq("POST", self.API + "/normalize", {})
        self.assertEqual(status, 200)
        self.assertEqual(payload,
                         {"moved": [["stray", "resolved/stray"]],
                          "conflicts": []})


class CreateRouteTest(ServerCase):

    def test_create_shells_out_to_gc_and_splices_the_body(self):
        status, payload = self.jreq(
            "POST", self.API + "/create",
            {"name": "new-idea", "title": "A new idea", "priority": "medium",
             "body": "Some body text."})
        self.assertEqual(status, 200)
        self.assertEqual(payload["key"], "new-idea")
        text = self.inst.read("new-idea.md")
        self.assertIn("priority: medium", text)
        self.assertIn("# A new idea", text)
        self.assertIn("Some body text.", text)

    def test_body_without_an_h1_gets_the_title_as_one(self):
        self.jreq("POST", self.API + "/create",
                  {"name": "no-heading", "title": "Titled",
                   "body": "just prose"})
        text = self.inst.read("no-heading.md")
        self.assertIn("# Titled\n\njust prose\n", text)

    def test_supplied_h1_is_left_alone(self):
        self.jreq("POST", self.API + "/create",
                  {"name": "own-heading", "title": "Titled",
                   "body": "# Mine\n\nprose"})
        text = self.inst.read("own-heading.md")
        self.assertIn("# Mine", text)
        self.assertNotIn("# Titled", text)

    def test_non_kebab_name_is_refused_before_gc_runs(self):
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "Bad Name!", "title": "x"})
        self.assertEqual(status, 400)
        self.assertIn("kebab-case", payload["reason"])

    def test_missing_title_is_refused(self):
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "titleless", "title": "  "})
        self.assertEqual(status, 400)
        self.assertIn("title is required", payload["reason"])

    def test_duplicate_name_is_refused(self):
        self.jreq("POST", self.API + "/create",
                  {"name": "dupe-me", "title": "First"})
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "dupe-me", "title": "Second"})
        self.assertEqual(status, 400)
        self.assertIn("already exists", payload["reason"])

    def test_a_name_taken_in_a_status_folder_is_refused_before_gc_runs(self):
        # The pre-check is the engine's own finder (gclib.find_backlog_item,
        # cross-folder), not a root-only exists() — so this is a clean 400
        # naming the clash rather than gc's refusal surfacing as a 502
        # (review r1 brief item 6).
        self.inst.item("dropped/taken.md", "---\nstatus: dropped\n---\n\n# T\n")
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "taken", "title": "Again"})
        self.assertEqual(status, 400)
        self.assertIn("dropped/taken.md already exists", payload["reason"])
        self.assertFalse((self.inst.backlog / "taken.md").exists())

    def test_create_names_the_domain_so_a_shared_project_name_resolves(self):
        # gc's --project takes <domain>/<project> (engine ade3ec7); the UI
        # knows the domain, so a project name two domains share must
        # still create in the one the operator is looking at.
        twin = (self.inst.root / "domains" / "otherdom" / "projects"
                / fixture.PROJECT / "backlog")
        twin.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, str(twin.parent.parent.parent))
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "twinned", "title": "Twin"})
        self.assertEqual(status, 200, payload)
        self.assertTrue((self.inst.backlog / "twinned.md").is_file())
        self.assertFalse((twin / "twinned.md").exists())


class RoutingTest(ServerCase):

    def test_tasks_kind_is_read_only(self):
        status, _ = self.jreq("PUT", "/api/kind/tasks/testdom/testproj"
                                     "/item/x", {"baseSha": "x"})
        self.assertEqual(status, 405)

    def test_tasks_kind_has_no_create_route(self):
        status, _ = self.jreq("POST", "/api/kind/tasks/testdom/testproj"
                                      "/create", {"name": "a", "title": "b"})
        self.assertEqual(status, 405)

    def test_unknown_project_is_404(self):
        status, payload, _ = self.get("/api/kind/backlog/testdom/nope")
        self.assertEqual(status, 404)
        self.assertIn("no such project", payload["error"])

    def test_unknown_kind_is_404(self):
        status, payload, _ = self.get("/api/kind/nope/testdom/testproj")
        self.assertEqual(status, 404)
        self.assertIn("unknown kind", payload["error"])

    def test_unknown_route_is_404(self):
        self.assertEqual(self.get("/api/nonsense")[0], 404)
        self.assertEqual(self.get(self.API + "/item")[0], 404)

    def test_post_to_the_tree_is_405(self):
        status, _ = self.jreq("POST", "/api/tree", {})
        self.assertEqual(status, 405)

    def test_traversal_in_the_project_segments(self):
        # `..` as a domain/project segment never joins a path:
        # instance.project_dir existence-checks the glob shape and
        # returns None, which is the ordinary unknown-project 404.
        status, payload, _ = self.get("/api/kind/backlog/../../etc/item"
                                      "/passwd")
        self.assertEqual(status, 404)
        self.assertIn("no such project", payload["error"])

    def test_traversal_in_the_item_key_never_reaches_the_filesystem(self):
        """The containment property: a `..` key is refused in
        api._route (once, for every kind) before any path is joined, so
        nothing outside backlog/ is ever read — and the refusal is an
        HttpError, so the caller gets a 400 naming the reason rather
        than a dropped connection.
        """
        status, raw = self.raw("GET",
                               self.API + "/item/../../../../etc/passwd")
        self.assertEqual(status, 400)
        self.assertIn(b"bad item key", raw)
        self.assertNotIn(b"root:", raw)

    def test_traversal_in_a_tasks_item_key_is_the_same_400(self):
        # The guard is api._route's, not the backlog adapter's — the
        # read-only axis is behind exactly the same wall (critique r1
        # B2: tasks.py had forgotten its own copy).
        status, raw = self.raw(
            "GET", "/api/kind/tasks/testdom/testproj/item/../../etc/passwd")
        self.assertEqual(status, 400)
        self.assertIn(b"bad item key", raw)
        self.assertNotIn(b"root:", raw)

    def test_encoded_slash_traversal_in_a_tasks_key_is_refused(self):
        """Regression: %2e%2e%2f%2e%2e decodes to '../..' inside ONE
        URL segment (the server unquotes per segment, after splitting),
        so a guard over URL segments never fires and tasks.py joined it
        blind — a state.yaml outside the project was served. The guard
        now splits the JOINED key, which sees the decoded slashes.
        """
        status, raw = self.raw(
            "GET", "/api/kind/tasks/testdom/testproj/item/%2e%2e%2f%2e%2e")
        self.assertEqual(status, 400)
        self.assertIn(b"bad item key", raw)


class StaticTest(ServerCase):

    @unittest.skipIf(ui_server.DIST.is_dir(),
                     "ui/dist exists — the missing-build hint cannot fire")
    def test_missing_dist_answers_503_with_the_build_hint(self):
        status, headers, raw = self.req("GET", "/")
        self.assertEqual(status, 503)
        self.assertIn(b"npm run build", raw)
        self.assertIn("text/plain", headers["Content-Type"])

    @unittest.skipUnless((ui_server.DIST / "index.html").is_file(),
                         "ui/dist is not built")
    def test_built_dist_is_served_with_the_spa_fallback(self):
        status, headers, raw = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(headers["Cache-Control"], "no-cache")
        # a client-side route falls back to the same document
        self.assertEqual(self.req("GET", "/backlog/testdom/testproj")[2], raw)

    @unittest.skipUnless(ui_server.DIST.is_dir(), "ui/dist is not built")
    def test_hashed_assets_are_cached_hard(self):
        assets = sorted((ui_server.DIST / "assets").glob("*"))
        if not assets:
            self.skipTest("no built assets")
        status, headers, _ = self.req(
            "GET", "/assets/" + assets[0].name)
        self.assertEqual(status, 200)
        self.assertIn("immutable", headers["Cache-Control"])

    @unittest.skipUnless((ui_server.DIST / "index.html").is_file(),
                         "ui/dist is not built")
    def test_static_traversal_falls_back_to_the_app(self):
        # ../ out of dist/ must never serve a file from the repo
        conn = HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request("GET", "/../server.py",
                     headers={"Host": "127.0.0.1:%d"
                                      % self.server.server_address[1],
                              "Cookie": self.cookie})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        self.assertNotIn(b"build_handler", raw)

    def test_static_post_is_405(self):
        status, _ = self.jreq("POST", "/index.html", {})
        self.assertEqual(status, 405)


class DevOriginTest(ServerCase):
    """--dev-origin widens the mutation allowlist by exactly one entry.

    The accepted origin is the one MutationWallTest watches the default
    server refuse: paired that way, the two cases together say "off
    unless asked for", which neither says alone.
    """

    DEV_ORIGIN = PAIRED_DEV_ORIGIN

    def test_dev_origin_is_accepted_on_mutations(self):
        status, _ = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "low"}, "baseSha": self.sha("alpha")},
            origin=self.DEV_ORIGIN)
        self.assertEqual(status, 200)
        self.assertIn("priority: low   # keep", self.inst.read("alpha.md"))

    def test_other_origins_are_still_refused(self):
        # exactly one entry: the neighbouring dev port is not it
        status, payload = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "low"}, "baseSha": self.sha("alpha")},
            origin="http://localhost:5173")
        self.assertEqual(status, 403)
        self.assertIn("is not this UI", payload["error"])

    def test_own_origin_still_works(self):
        status, _ = self.jreq(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "low"}, "baseSha": self.sha("alpha")})
        self.assertEqual(status, 200)


class RestartTest(unittest.TestCase):
    """A restart is a re-login (auth.py wall 2): both secrets die with
    the process, so nothing minted by the old one is worth anything to
    the new one. Same root and same PORT, so the cookie NAME still
    matches — otherwise the second server would reject the old cookie
    for the uninteresting reason that it never looked at it.
    """

    def test_a_restart_invalidates_the_old_cookie_and_token(self):
        inst = fixture.Instance()
        self.addCleanup(inst.cleanup)
        inst.item("alpha.md", "---\nstatus: open\n---\n\n# Alpha\n")

        server, auth, base, thread = start(inst.root)
        port = server.server_address[1]
        cookie = token_exchange(base, auth.token)
        self.assertEqual(plain_get(base, port, "/api/tree", cookie)[0], 200)
        stop(server, thread)

        server, auth2, base, thread = start(inst.root, port=port, probes=1)
        self.addCleanup(stop, server, thread)
        self.assertEqual(auth2.cookie_name, auth.cookie_name)
        self.assertNotEqual(auth2.token, auth.token)

        status, raw = plain_get(base, port, "/api/tree", cookie)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw), {"error": "no session"})

        status, raw = plain_get(base, port, "/?token=" + auth.token)
        self.assertEqual(status, 403)
        self.assertIn(b"Bad token", raw)

        # and the freshly printed URL still works
        self.assertEqual(
            plain_get(base, port, "/api/tree",
                      token_exchange(base, auth2.token))[0], 200)


class SecretLeakTest(ServerCase):
    """No error response carries a secret or the instance's absolute
    paths — the three classes, greped over a spread of failure shapes.

    Documented exemptions, both deliberate:
    - the 502 gc-failed payload, which carries gc's own output verbatim
      and (on a partial create) names the committed file by absolute
      path, because the operator has to go look at it;
    - the startup banner in server.main, which prints the root it bound.
    Neither ever carries the token or the session — that half of the
    assertion holds everywhere, exemptions included.
    """

    def error_responses(self):
        """(label, body bytes) for a spread of failure shapes."""
        out = []

        def note(label, status, raw, expect):
            self.assertEqual(status, expect, label)
            out.append((label, raw))

        status, _, raw = self.req("GET", "/api/tree", cookie=False)
        note("401 no session", status, raw, 401)
        status, _, raw = self.req("GET", "/index.html", cookie=False)
        note("401 text", status, raw, 401)
        status, _, raw = self.req("GET", "/?token=wrong", cookie=False)
        note("403 bad token", status, raw, 403)
        status, _, raw = self.req("GET", "/api/tree",
                                  host="evil.example:1")
        note("403 bad host", status, raw, 403)
        status, raw = self.raw("GET", self.API + "/item/../../etc/passwd")
        note("400 bad item key", status, raw, 400)
        status, _, raw = self.req("GET", self.API + "/item/ghost")
        note("410 gone", status, raw, 410)
        status, _, raw = self.req("GET", "/api/kind/backlog/testdom/nope")
        note("404 no project", status, raw, 404)

        h = {"X-GC-UI": "1", "Origin": self.base,
             "Content-Type": "application/json"}
        status, _, raw = self.req(
            "PUT", self.API + "/item/alpha",
            {"changes": {"status": "resolved"}, "baseSha": self.sha("alpha")},
            h)
        note("400 refused", status, raw, 400)
        status, _, raw = self.req(
            "PUT", self.API + "/item/alpha",
            {"changes": {"priority": "low"}, "baseSha": "stale"}, h)
        note("409 stale", status, raw, 409)
        return out

    def test_no_error_response_carries_the_token_or_the_session(self):
        token = self.auth.token.encode("utf-8")
        session = self.cookie.split("=", 1)[1].encode("utf-8")
        for label, raw in self.error_responses():
            self.assertNotIn(token, raw, label)
            self.assertNotIn(session, raw, label)

    def test_no_error_response_carries_an_absolute_instance_path(self):
        root = str(self.inst.root).encode("utf-8")
        for label, raw in self.error_responses():
            self.assertNotIn(root, raw, label)

    def test_the_gc_failure_exemption_is_the_only_path_carrying_payload(self):
        # Named rather than merely allowed: gc's output rides the 502
        # verbatim (srv/gccli.py's stated stance), absolute paths and
        # all — but the secrets still must not.
        gc = self.inst.root / "bin" / "gc"
        original = gc.read_bytes()
        self.addCleanup(gc.write_bytes, original)
        gc.write_text("#!/usr/bin/env python3\n"
                      "import sys\n"
                      "sys.stderr.write('boom in %s\\n' % __file__)\n"
                      "sys.exit(3)\n", encoding="utf-8")
        status, payload = self.jreq("POST", self.API + "/create",
                                    {"name": "doomed", "title": "Doomed"})
        self.assertEqual(status, 502)
        self.assertIn("boom in", payload["reason"])
        self.assertIn(str(self.inst.root), payload["reason"])  # exempt
        raw = json.dumps(payload).encode("utf-8")
        self.assertNotIn(self.auth.token.encode("utf-8"), raw)
        self.assertNotIn(self.cookie.split("=", 1)[1].encode("utf-8"), raw)


if __name__ == "__main__":
    unittest.main()
