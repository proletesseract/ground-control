#!/usr/bin/env python3
"""A live fixture instance for the Playwright smoke suite.

    python3 -B -E ui/test/e2e_fixture.py   # one JSON line on stdin

Reads ONE line of JSON — {backlog-relative path: file text} — writes each
file into a fresh fixture.Instance, starts ui/server.py's make_server on
it, and prints ONE line of JSON: {"url": <token URL>, "base": <origin>}.
Data-driven, so a new smoke test never needs an edit here.

Serves until its stdin closes — the spec that spawned it exited, however
it exited — or it is killed, which is how the disconnect flow takes the
server away. Run it with -B -E. -B because it imports srv and gclib from
the checkout, and ui/check.py's contract is that a run never writes the
checkout. -E because PYTHONPATH and its family can run startup code
(sitecustomize) and shadow the stdlib and PyYAML underneath srv and gclib.

Not named test_*.py on purpose: unittest discovery must not collect it.
"""
import json
import random
import signal
import sys
import threading

import fixture  # noqa: E402  (also puts ui/ on sys.path)

import server as ui_server  # noqa: E402


def main():
    files = json.loads(sys.stdin.readline())
    inst = fixture.Instance()
    try:
        for rel, text in files.items():
            inst.item(rel, text)
        # A random high port, as ui/test/test_server.py's start() does:
        # the auth walls pin the port into Host and the cookie name, so an
        # ephemeral port 0 is not an option.
        server, auth = ui_server.make_server(
            inst.root, port=random.randint(20000, 60000), probes=50)
        server.RequestHandlerClass.log_message = lambda *a, **k: None
        base = "http://127.0.0.1:%d" % server.server_address[1]
        print(json.dumps({"url": "%s/?token=%s" % (base, auth.token),
                          "base": base}), flush=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
        sys.stdin.read()
    finally:
        inst.cleanup()


if __name__ == "__main__":
    main()
