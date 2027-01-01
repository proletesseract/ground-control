#!/usr/bin/env python3
"""Ground Control remote — the phone page's server.

    python3 remote/server.py --root PATH [--demo] [--port N]
    python3 remote/server.py --root PATH --host NAME:PORT
    python3 remote/server.py --root PATH --forget-devices

Serves one page (remote/page/) and a small JSON API to Craig's phone.
The phone reaches it over Tailscale: `tailscale serve` on the desktop
proxies HTTPS on the tailnet to this server on loopback. The server binds
127.0.0.1 only, so from off the desktop only tailnet devices can reach
it; any process ON the desktop can (and, through localhost forwarding,
anything on its Windows side). So every request passes the door in
remote/auth.py first: the Host allowlist (421), then, for /api/* in the
live mode, a paired device's cookie (401).

Live (the default): the backend is remote/live.py, which reads the
sessions' event logs and types answers into their terminals through
remote/keyboard.py. A one-time pairing link is printed at start.
`--demo`: the backend is remote/demo.py — fake tasks, canned replies,
every payload says `"demo": true` — with no pairing, but the Host
allowlist still applies. `/api/demo` exists in the demo only.

`--host NAME:PORT` adds a host to the allowlist and exits;
`--forget-devices` unpairs every phone and exits.

Stdlib only, in the manner of ui/server.py but separate from it: the UI
is loopback-and-token by design, this one is served to another device.

Mutations (POST) must carry `Content-Type: application/json` and the
`X-GC-Remote: 1` header, and OPTIONS is always refused, so a page on
another origin in a browser on this machine cannot post here (a custom
header forces a CORS preflight, which this server never approves).
"""
import argparse
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auth  # noqa: E402
import demo as demo_mod  # noqa: E402

DEFAULT_PORT = 4527
MAX_BODY = 64 * 1024
MUTATION_HEADER = "X-GC-Remote"

PAGE = Path(__file__).resolve().parent / "page"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}
# URL path -> file in PAGE. Anything else is a 404: no directory walk,
# so no traversal question to answer.
ROUTES = {"/": "index.html", "/check": "check.html", "/pair": "pair.html"}
NAME_RE = re.compile(r"^/([a-z0-9][a-z0-9._-]*\.(?:html|js|css|svg|png|json))$")
TASK_RE = re.compile(r"/api/task/([A-Za-z0-9][A-Za-z0-9._-]*)")


def build_handler(backend, demo, store, pairing):
    """`demo`: no pairing, and /api/demo exists. Otherwise `pairing` is
    the one-time code and every /api/* call but /api/pair needs a paired
    device's cookie."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "gc-remote"

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_OPTIONS(self):
            if self._host_ok():
                self._send_json(403, {"error": "no cross-origin access"})

        # ---- pipeline -------------------------------------------------
        # Host check -> device cookie (/api/* but /api/pair, live only) ->
        # the POST wall -> the handler.
        def _handle(self, method):
            if not self._host_ok():
                return
            path = unquote(urlsplit(self.path).path)
            if path.startswith("/api/"):
                if not demo and path != "/api/pair" and not store.is_paired(
                        auth.cookie_token(self.headers.get("Cookie"))):
                    self.close_connection = True   # any body is unread
                    return self._send_json(401, {"error": "not paired"})
                body = None
                if method == "POST":
                    body = self._read_json()
                    if body is None:
                        # A refused body may be unread: read as the next
                        # request it would land in the log (a pairing
                        # code, a message), so the connection ends here.
                        self.close_connection = True
                        return
                self._api(method, path, body)
            elif method == "GET":
                self._static(path)
            else:
                self._send_json(405, {"error": "method not allowed"})

        def _host_ok(self):
            """The Host allowlist, for every request (auth.py). A refusal
            is answered here and closes the connection (any body unread)."""
            if auth.host_allowed(self.headers.get("Host"),
                                 self.server.server_address[1],
                                 store.hosts()):
                return True
            self.close_connection = True
            self._send_json(421, {"error": "unknown host"})
            return False

        def _read_json(self):
            if self.headers.get(MUTATION_HEADER) != "1":
                self._send_json(403, {"error": "missing %s header"
                                      % MUTATION_HEADER})
                return None
            ctype = (self.headers.get("Content-Type") or "").split(";")[0]
            if ctype.strip().lower() != "application/json":
                self._send_json(415, {"error": "JSON only"})
                return None
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._send_json(413, {"error": "body too large"})
                return None
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                self._send_json(400, {"error": "body must be a JSON object"})
                return None
            return body

        # ---- /api -----------------------------------------------------
        def _api(self, method, path, body):
            if method == "POST" and path == "/api/pair" and not demo:
                return self._pair(body)
            if method == "GET" and path == "/api/queue":
                return self._send_json(200, backend.queue())
            m = TASK_RE.fullmatch(path)
            if method == "GET" and m:
                view = backend.task(m.group(1))
                if view is None:
                    return self._send_json(404, {"error": "no such task"})
                return self._send_json(200, view)
            if method == "POST" and path in ("/api/send", "/api/lockin"):
                task, wait = body.get("task"), body.get("wait")
                if not (isinstance(task, str) and isinstance(wait, str)):
                    return self._send_json(
                        400, {"ok": False, "reason": "bad_request"})
                if path == "/api/send":
                    text = body.get("text")
                    if not isinstance(text, str) or not text.strip():
                        return self._send_json(
                            400, {"ok": False, "reason": "empty"})
                    code, out = backend.send(task, wait, text=text)
                else:
                    option, line = body.get("option"), body.get("line")
                    if not isinstance(option, str):
                        return self._send_json(
                            400, {"ok": False, "reason": "no_such_option"})
                    if not isinstance(line, str):
                        return self._send_json(
                            400, {"ok": False, "reason": "bad_request"})
                    code, out = backend.send(task, wait, option=option,
                                             line=line)
                if out is None:
                    # The demo's "desktop unreachable": answer the way
                    # `tailscale serve` does when nothing is listening.
                    return self._send_text(502, "Bad Gateway\n")
                return self._send_json(code, out)
            if method == "POST" and path == "/api/close":
                task = body.get("task")
                if not isinstance(task, str):
                    return self._send_json(
                        400, {"ok": False, "reason": "bad_request"})
                return self._send_json(*backend.close(task))
            if path == "/api/demo" and demo:
                if method == "POST":
                    if body.get("reset"):
                        backend.reset()
                    elif not backend.set_failure(body.get("next")):
                        return self._send_json(
                            400, {"error": "next must be one of %s"
                                  % ", ".join(demo_mod.FAILURES)})
                return self._send_json(
                    200, {"demo": True, "next_failure": backend.next_failure,
                          "failures": list(demo_mod.FAILURES)})
            self._send_json(404, {"error": "no such endpoint"})

        def _pair(self, body):
            """The pairing page posts the code from its link's fragment. A
            right code mints this device's cookie and spends the code."""
            result = pairing.redeem(body.get("code"))
            if result != "ok":
                return self._send_json(403, {"ok": False, "reason": {
                    "wrong": "wrong_code", "gone": "no_code"}[result]})
            token = store.add_device(self.headers.get("User-Agent"))
            self._send(200, "application/json",
                       json.dumps({"ok": True}).encode("utf-8"),
                       {"Set-Cookie": auth.set_cookie(token)})

        # ---- static ---------------------------------------------------
        def _static(self, path):
            name = ROUTES.get(path)
            if name is None:
                m = NAME_RE.match(path)
                name = m.group(1) if m else None
            f = PAGE / name if name else None
            if f is None or not f.is_file():
                return self._send_text(404, "not found\n")
            data = f.read_bytes()
            self._send(200, CONTENT_TYPES.get(f.suffix,
                                              "application/octet-stream"),
                       data)

        # ---- responses ------------------------------------------------
        def _send(self, code, ctype, data, extra=None):
            self.send_response(code)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code, obj):
            self._send(code, "application/json",
                       json.dumps(obj).encode("utf-8"))

        def _send_text(self, code, text):
            self._send(code, "text/plain; charset=utf-8",
                       text.encode("utf-8"))

        def log_message(self, fmt, *args):
            sys.stderr.write("[remote] %s\n" % (fmt % args))

    return Handler


def make_server(backend, port=DEFAULT_PORT, *, demo=None, store=None,
                pairing=None):
    """Bind loopback on exactly `port`. No probing upward: the
    `tailscale serve` mapping names this port, so a server that moved
    would be one the phone silently cannot reach. `demo` defaults to
    whether the backend IS the demo, so anything else gets the pairing
    door, and a live server without a pairing code refuses to start."""
    if demo is None:
        demo = isinstance(backend, demo_mod.Demo)
    if not demo and pairing is None:
        raise ValueError("a live remote needs a pairing code")
    store = store or auth.Store()
    try:
        return ThreadingHTTPServer(("127.0.0.1", port),
                                   build_handler(backend, demo, store,
                                                 pairing))
    except OSError as e:
        raise SystemExit("gc remote: cannot listen on 127.0.0.1:%d (%s). "
                         "Is another `gc remote` running?" % (port, e))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ground Control remote")
    ap.add_argument("--root", required=True, help="instance root")
    ap.add_argument("--demo", action="store_true",
                    help="fake tasks and canned replies, no pairing")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", metavar="NAME:PORT",
                    help="allow this Host (the tailnet address) and exit")
    ap.add_argument("--forget-devices", action="store_true",
                    help="unpair every phone and exit")
    args = ap.parse_args(argv)
    store = auth.Store()
    try:
        store.load(strict=True)
        if args.host is not None:
            if auth.normal_host(args.host) is None:
                raise SystemExit("gc remote: --host wants NAME:PORT, e.g. "
                                 "desktop.tailnet.ts.net:8443 (got %r)"
                                 % args.host)
            added = store.add_host(args.host)
            print("gc remote: %s %s in the Host allowlist (%s)"
                  % ("added" if added else "already had",
                     auth.normal_host(args.host), store.path))
            return 0
        if args.forget_devices:
            n = store.forget_devices()
            print("gc remote: forgot %d paired device(s) (%s); each phone "
                  "pairs again with a new link" % (n, store.path))
            return 0
    except ValueError as e:
        raise SystemExit("gc remote: the device file is damaged (%s). Move "
                         "it aside and pair again." % e)
    root = Path(args.root)
    if not root.is_dir():
        raise SystemExit("gc remote: --root %s is not a directory"
                         % args.root)
    if args.demo:
        server = make_server(demo_mod.Demo(), args.port, store=store)
    else:
        import live as live_mod   # lazily: the demo never needs it
        import keyboard
        try:
            keyboard.socket_path()
        except keyboard.Unreachable as e:
            # Loud, not fatal: pairing still works, and every send says
            # the desktop is unreachable until this is fixed.
            print("gc remote: WARNING: cannot type into sessions: %s"
                  % e.detail, file=sys.stderr)
        pairing = auth.Pairing()
        server = make_server(live_mod.Live(root.resolve()), args.port,
                             demo=False, store=store, pairing=pairing)
    port = server.server_address[1]
    if args.demo:
        print("ground-control remote (DEMO: fake tasks, canned replies)")
    else:
        print("ground-control remote (LIVE: your sessions)")
    print("  listening: http://127.0.0.1:%d/  (loopback only)" % port)
    print("  phone:     through `tailscale serve`, see remote/README.md")
    if not args.demo:
        hosts = store.hosts()
        if hosts:
            print("  pair a phone: https://%s/pair#%s" % (hosts[0],
                                                       pairing.code))
        else:
            print("  pair a phone: first allow its address, once: "
                  "gc remote --host <desktop>.<tailnet>.ts.net:8443")
        print("  (on this desktop: http://127.0.0.1:%d/pair#%s)"
              % (port, pairing.code))
        print("  the link works once, for %d minutes; restart for a new "
              "one" % (auth.CODE_TTL // 60))
    print("  mic check: /check")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
