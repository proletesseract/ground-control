#!/usr/bin/env python3
"""Ground Control remote — the phone page's server.

    python3 remote/server.py --root PATH --demo [--port N]

Serves one page (remote/page/) and a small JSON API to Craig's phone.
The phone reaches it over Tailscale: `tailscale serve` on the desktop
proxies HTTPS on the tailnet to this server on loopback. The server binds
127.0.0.1 only, so from off the desktop only tailnet devices can reach
it; any process ON the desktop can (and, through localhost forwarding,
anything on its Windows side). Slice 2 adds a device credential and a
Host allowlist before anything real is behind it.

Slice 1 of GC2-phone-remote: `--demo` only. The backend is
remote/demo.py — fake tasks, canned replies — and every payload says
`"demo": true`. Without `--demo` the server refuses: the real backend
(event log in, message slots out) is slice 2.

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
ROUTES = {"/": "index.html", "/check": "check.html"}
NAME_RE = re.compile(r"^/([a-z0-9][a-z0-9._-]*\.(?:html|js|css|svg|png|json))$")
TASK_RE = re.compile(r"/api/task/([A-Za-z0-9][A-Za-z0-9._-]*)")


def build_handler(backend):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "gc-remote"

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_OPTIONS(self):
            self._send_json(403, {"error": "no cross-origin access"})

        # ---- pipeline -------------------------------------------------
        def _handle(self, method):
            path = unquote(urlsplit(self.path).path)
            if path.startswith("/api/"):
                body = None
                if method == "POST":
                    body = self._read_json()
                    if body is None:
                        return
                self._api(method, path, body)
            elif method == "GET":
                self._static(path)
            else:
                self._send_json(405, {"error": "method not allowed"})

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
                    option = body.get("option")
                    if not isinstance(option, str):
                        return self._send_json(
                            400, {"ok": False, "reason": "no_such_option"})
                    code, out = backend.send(task, wait, option=option)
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
            if path == "/api/demo":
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
        def _send(self, code, ctype, data):
            self.send_response(code)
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


def make_server(backend, port=DEFAULT_PORT):
    """Bind loopback on exactly `port`. No probing upward: the
    `tailscale serve` mapping names this port, so a server that moved
    would be one the phone silently cannot reach."""
    try:
        return ThreadingHTTPServer(("127.0.0.1", port),
                                   build_handler(backend))
    except OSError as e:
        raise SystemExit("gc remote: cannot listen on 127.0.0.1:%d (%s). "
                         "Is another `gc remote` running?" % (port, e))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ground Control remote")
    ap.add_argument("--root", required=True, help="instance root")
    ap.add_argument("--demo", action="store_true",
                    help="fake tasks and canned replies (slice 1)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)
    if not args.demo:
        raise SystemExit(
            "gc remote: only --demo exists so far. The real remote (live "
            "sessions, real replies) is not built yet: it is slice 2 of "
            "GC2-phone-remote. Run: gc remote --demo")
    if not Path(args.root).is_dir():
        raise SystemExit("gc remote: --root %s is not a directory"
                         % args.root)
    server = make_server(demo_mod.Demo(), args.port)
    port = server.server_address[1]
    print("ground-control remote (DEMO: fake tasks, canned replies)")
    print("  listening: http://127.0.0.1:%d/  (loopback only)" % port)
    print("  phone:     through `tailscale serve`, see remote/README.md")
    print("  mic check: /check")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
