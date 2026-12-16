#!/usr/bin/env python3
"""Ground Control UI server — the entrypoint.

    python3 ui/server.py [--root PATH] [--port N] [--dev-origin URL]
                         [--no-browser]

Serves the committed frontend build (ui/dist/) and the /api surface
over loopback only, stdlib http.server + the srv package (design §2:
no web framework — the dependency budget is PyYAML, which the engine
already carries).

Request pipeline, in wall order (srv/auth.py has the threat model):
Host allowlist -> token-for-cookie exchange on /?token= -> session
cookie on EVERYTHING else -> for mutations, exact-Origin + X-GC-UI +
JSON content type -> route (/api -> srv.api.dispatch, else static).

OPTIONS is answered 403 with no CORS headers, ever — that refusal is
what makes the forced preflight a wall.
"""
import argparse
import json
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srv import api, auth as auth_mod, instance  # noqa: E402

DEFAULT_PORT = 4517
PORT_PROBES = 20
MAX_BODY = 10 * 1024 * 1024

DIST = Path(__file__).resolve().parent / "dist"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".map": "application/json",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


def build_handler(root, auth):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # ---- verbs ----------------------------------------------------
        def do_GET(self):
            self._handle("GET")

        def do_PUT(self):
            self._handle("PUT")

        def do_POST(self):
            self._handle("POST")

        def do_OPTIONS(self):
            # Never CORS-approve anything: this refusal is the wall the
            # X-GC-UI header forces every cross-origin caller into.
            self._send_json(403, {"error": "no cross-origin access"})

        # ---- pipeline -------------------------------------------------
        def _handle(self, method):
            url = urlsplit(self.path)
            if not auth.host_ok(self.headers.get("Host")):
                self._send_json(403, {"error": "bad Host header"})
                return

            if method == "GET" and url.path == "/" and url.query:
                presented = parse_qs(url.query).get(
                    auth_mod.TOKEN_QUERY, [None])[0]
                if presented is not None:
                    self._exchange(presented)
                    return

            if not auth.session_ok(self.headers.get("Cookie")):
                if url.path.startswith("/api/"):
                    self._send_json(401, {"error": "no session"})
                else:
                    self._send_text(
                        401, "Not signed in. Open the exact URL "
                        "(with ?token=...) printed by the server.\n")
                return

            if url.path == "/api" or url.path.startswith("/api/"):
                self._api(method, url)
            elif method == "GET":
                self._static(url.path)
            else:
                self._send_json(405, {"error": "method not allowed"})

        def _exchange(self, presented):
            if not auth.token_ok(presented):
                self._send_text(403, "Bad token. Use the exact URL "
                                     "printed by the server.\n")
                return
            self.send_response(303)
            self.send_header("Set-Cookie", auth.session_cookie())
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        # ---- /api -----------------------------------------------------
        def _api(self, method, url):
            body = None
            if method in ("PUT", "POST"):
                ok, reason = auth.mutation_ok(
                    self.headers.get("Origin"),
                    self.headers.get(auth_mod.MUTATION_HEADER),
                    self.headers.get("Content-Type"))
                if not ok:
                    self._send_json(403, {"error": reason})
                    return
                # Header values are network input: int() must refuse,
                # not traceback, and a negative length must not become
                # rfile.read(-1) pinning the thread (critique r1 R3).
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    self._send_json(400, {"error": "bad Content-Length"})
                    return
                if length < 0:
                    self._send_json(400, {"error": "bad Content-Length"})
                    return
                if length > MAX_BODY:
                    # Refused WITHOUT draining: close the connection so
                    # the undrained body can't parse as the next
                    # keep-alive request.
                    self.close_connection = True
                    self._send_json(413, {"error": "body too large"},
                                    {"Connection": "close"})
                    return
                try:
                    body = json.loads(
                        self.rfile.read(length).decode("utf-8") or "{}")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid JSON"})
                    return

            # unquote per segment: the client escapes with
            # encodeURIComponent, so an item named "my item.md" must
            # round-trip (critique r1 N4). Decoding happens BEFORE the
            # key guard in api._route, so %2e%2e arrives there as ".."
            # and is refused.
            segments = [unquote(s)
                        for s in url.path.split("/")[2:] if s]
            try:
                status, payload, headers = api.dispatch(
                    root, method, segments, body,
                    if_none_match=self.headers.get("If-None-Match"))
            except api.HttpError as e:
                self._send_json(e.status, e.payload)
                return
            if status == 304:
                self.send_response(304)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(status, payload, headers)

        # ---- static ---------------------------------------------------
        def _static(self, path):
            rel = path.lstrip("/") or "index.html"
            target = (DIST / rel).resolve()
            if not str(target).startswith(str(DIST) + "/"):
                self._send_json(404, {"error": "not found"})
                return
            if not target.is_file():
                # SPA fallback: client-side routes resolve to the app
                target = DIST / "index.html"
                if not target.is_file():
                    self._send_text(
                        503, "ui/dist is missing — run `npm run build` "
                        "in ui/frontend (see ui/README.md)\n")
                    return
            data = target.read_bytes()
            ctype = CONTENT_TYPES.get(
                target.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            if "/assets/" in str(target):
                # vite content-hashes asset names -> safe to cache hard
                self.send_header("Cache-Control",
                                 "public, max-age=31536000, immutable")
            else:
                self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        # ---- plumbing -------------------------------------------------
        def _send_json(self, status, payload, headers=None):
            # default=str: frontmatter values arrive as what PyYAML made
            # of them — an unquoted `created: 2026-07-31` is a
            # datetime.date, and it must serialize, not 500.
            data = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_text(self, status, text):
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            sys.stderr.write("[ui] %s %s\n"
                             % (self.address_string(), fmt % args))

    return Handler


def make_server(root, port=DEFAULT_PORT, dev_origin=None, probes=PORT_PROBES):
    """Bind loopback, probing upward from `port`. Returns (server, auth)."""
    last_err = None
    for candidate in range(port, port + probes):
        auth = auth_mod.Auth(root, candidate, dev_origin=dev_origin)
        try:
            server = ThreadingHTTPServer(
                ("127.0.0.1", candidate), build_handler(root, auth))
        except OSError as e:
            last_err = e
            continue
        return server, auth
    raise SystemExit("no free port in %d..%d (%s)"
                     % (port, port + probes - 1, last_err))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Ground Control UI server")
    ap.add_argument("--root", help="instance root (default: walk up "
                                   "from the current directory)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--dev-origin",
                    help="ADDITIONALLY accept this Origin on mutations "
                         "(vite dev server only, e.g. "
                         "http://localhost:5173) — off by default")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    try:
        if args.root:
            root = instance.validate_root(args.root)
        else:
            root = instance.find_root(Path.cwd())
            if root is None:
                raise SystemExit(
                    "not inside a ground-control instance — pass --root")
        instance.require_projects(root)
    except ValueError as e:
        # Loud AND legible: the refusal message, not a traceback.
        raise SystemExit(str(e))

    server, auth = make_server(root, args.port,
                               dev_origin=args.dev_origin)
    port = server.server_address[1]
    url = "http://127.0.0.1:%d/?token=%s" % (port, auth.token)
    print("ground-control ui")
    print("  root: %s" % root)
    print("  url:  %s" % url)
    if not args.no_browser:
        # Best effort: a headless host just prints the URL instead.
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
