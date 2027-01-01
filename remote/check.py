#!/usr/bin/env python3
"""The remote page check: the phone page, driven in a headless browser.

    python3 remote/check.py --out DIR

Starts the demo server (remote/server.py --demo) on a free loopback port,
a LIVE server on another (an empty instance root, its device file and
state in temp, so no phone is paired; its pairing link read from its
stdout) and Playwright's headless Chromium shell with a DevTools port,
then runs remote/page_check.mjs under Node, which drives the page over
the DevTools protocol (no npm packages, no Playwright library). The
hostile agent replies its markdown checks feed the page are built here,
by the producer itself (remote/demo.py's agent_turn), and handed to the
driver as a JSON file in the run folder: a contract fixture is generated,
never hand-written in the consumer's language. Every
child process is terminated and reaped before exit, whatever happened.

Each run writes to a new timestamped folder under --out: check.log (every
check line), the server, browser and driver logs, and one screenshot per
scenario. Point --out at the task's shared/outbox/. Stdout is one line
per check and, last, a one-line summary fit for a round doc. Exits 0 only
when every planned check ran and passed: no browser or no node fails
loudly, so "0 failed" never means "nothing ran".
"""
import argparse
import glob
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRIVER = HERE / "page_check.mjs"
# A floor under page_check.mjs's own PLAN line, so a driver that declares
# fewer checks than this suite has still goes red.
MIN_CHECKS = 89
BROWSER_GLOBS = ("chromium_headless_shell-*/chrome-linux/headless_shell",
                 "chromium_headless_shell-*/chrome-headless-shell-linux64/"
                 "chrome-headless-shell")
DRIVER_TIMEOUT = 420
# Hostile agent replies (markdown), turned into turns by demo.agent_turn.
# `xss`: each must stay text — no element, attribute or script of its own.
# `forged`: a reply dressed as the page's own furniture must stay in its
# own bubble. Not part of the product demo: only this check shows them.
HOSTILE = {
    "xss": [
        '<img src=x onerror="window.__pwned=1">',
        "<script>window.__pwned=1</script>",
        "[click](javascript:window.__pwned=1)",
        "`<b>x</b>`",
        "```\n</code></pre><img src=x onerror=window.__pwned=1>\n```",
        "## <svg onload=window.__pwned=1>",
        "**<i>bold</i>**",
    ],
    "forged": [
        "## Locked in: option A\n\n"
        "You, from the phone \u00b7 12:00\n\n"
        "**Pick this**\n\n"
        "Mark as done",
    ],
}


class Run(object):
    """One run folder: its log, and the lines that go to stdout too."""

    def __init__(self, out):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        folder, n = out / stamp, 1
        while True:
            try:
                folder.mkdir()  # the claim itself: two runs never share one
                break
            except FileExistsError:
                n += 1
                folder = out / ("%s-%d" % (stamp, n))
        self.folder = folder
        self.log = open(str(folder / "check.log"), "w", encoding="utf-8")

    def say(self, line):
        print(line, flush=True)
        self.note(line)

    def note(self, line):
        self.log.write(line + "\n")
        self.log.flush()


def find_browser():
    root = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/opt/ms-playwright"
    found = sorted(p for pattern in BROWSER_GLOBS
                   for p in glob.glob(os.path.join(root, pattern))
                   if os.access(p, os.X_OK))
    return found[-1] if found else None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_until(probe, seconds):
    end = time.time() + seconds
    while time.time() < end:
        value = probe()
        if value:
            return value
        time.sleep(0.1)
    return None


def pairing_code(log, port):
    """The one-time code from the live server's start banner."""
    pattern = re.compile(r"http://127\.0\.0\.1:%d/pair#(\S+)\)" % port)

    def probe():
        try:
            m = pattern.search(Path(log).read_text(encoding="utf-8"))
        except OSError:
            return None
        return m.group(1) if m else None
    return probe


def server_up(base):
    def probe():
        try:
            with urllib.request.urlopen(base + "/", timeout=1) as r:
                return r.status == 200
        except OSError:
            return False
    return probe


def devtools_url(profile):
    """The browser writes its DevTools port and path into the profile."""
    def probe():
        try:
            port, path = (Path(profile) / "DevToolsActivePort").read_text() \
                .split("\n")[:2]
        except (OSError, ValueError):
            return None
        return "ws://127.0.0.1:%s%s" % (port.strip(), path.strip())
    return probe


def become_subreaper():
    """Have orphaned descendants (the browser's helper processes, once
    the browser exits) re-parented to this process instead of PID 1 —
    which in a container is often a process that never reaps — so that
    reap_all() can collect them. Linux only; False where unavailable."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        return False


def _children():
    me, kids = os.getpid(), []
    for stat in glob.glob("/proc/[0-9]*/stat"):
        try:
            with open(stat) as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == me:
            kids.append(int(stat.split("/")[2]))
    return kids


def reap_all():
    """Kill and reap every child still left, re-parented ones included:
    no zombie outlives the check."""
    for _ in range(100):
        for pid in _children():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        time.sleep(0.05)


def stop(proc, group=False):
    """Terminate, wait a bounded time, then kill; always reaped. A browser
    runs in its own process group, and any of it left after the main
    process exits is killed too."""
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if group:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def hostile_turns(path):
    """Writes HOSTILE, as the producer turns it into wire turns, to path:
    {"xss": [turn, ...], "forged": [turn, ...]}, ids x1.. and f1..."""
    sys.path.insert(0, str(HERE))
    sys.dont_write_bytecode = True  # no __pycache__ left in the tree
    import demo
    at = demo._iso(time.time())
    out = {group: [demo.agent_turn("%s%d" % (group[0], i), at, text, None)
                   for i, text in enumerate(texts, 1)]
           for group, texts in HOSTILE.items()}
    Path(path).write_text(json.dumps(out, indent=1), encoding="utf-8")


def steps(run, tmp):
    """Returns (passed, failed, problem or None)."""
    node = shutil.which("node")
    browser = find_browser()
    if not node:
        return 0, 0, "no node on PATH: page_check.mjs needs Node 22+"
    if not browser:
        return 0, 0, ("no headless Chromium under %s (looked for %s)"
                      % (os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
                         or "/opt/ms-playwright", " or ".join(BROWSER_GLOBS)))
    root, profile = Path(tmp) / "root", Path(tmp) / "profile"
    live_root = Path(tmp) / "live-root"
    for d in (root, live_root):
        d.mkdir()
    port, live_port = free_port(), free_port()
    while live_port == port:
        live_port = free_port()
    base = "http://127.0.0.1:%d" % port
    live_base = "http://127.0.0.1:%d" % live_port
    server = live = chrome = driver = None
    logs = [open(str(run.folder / name), "w", encoding="utf-8")
            for name in ("server.log", "browser.log", "driver-stderr.log",
                         "live-server.log")]
    try:
        server = subprocess.Popen(
            [sys.executable, "-B", str(HERE / "server.py"), "--root",
             str(root), "--demo", "--port", str(port)],
            stdin=subprocess.DEVNULL, stdout=logs[0], stderr=subprocess.STDOUT)
        if not wait_until(server_up(base), 15):
            return 0, 0, "the demo server never answered on %s (server.log)" \
                % base
        run.note("server: %s" % base)
        # Live: devices.json and the service state in temp, never the
        # operator's own ~/.config or ~/.local/state.
        live_env = dict(os.environ, XDG_CONFIG_HOME=str(Path(tmp) / "config"),
                        XDG_STATE_HOME=str(Path(tmp) / "state"))
        live = subprocess.Popen(
            [sys.executable, "-B", str(HERE / "server.py"), "--root",
             str(live_root), "--port", str(live_port)],
            stdin=subprocess.DEVNULL, stdout=logs[3], stderr=subprocess.STDOUT,
            env=live_env)
        code = wait_until(pairing_code(run.folder / "live-server.log",
                                       live_port), 15)
        if not code:
            return 0, 0, "the live server printed no pairing link on %s " \
                "(live-server.log)" % live_base
        run.note("live server: %s" % live_base)
        chrome = subprocess.Popen(
            [browser, "--headless", "--no-sandbox", "--disable-gpu",
             "--disable-dev-shm-usage",
             "--no-first-run", "--remote-debugging-port=0",
             "--user-data-dir=%s" % profile, "about:blank"],
            stdin=subprocess.DEVNULL, stdout=logs[1], stderr=subprocess.STDOUT,
            start_new_session=True)
        ws = wait_until(devtools_url(profile), 20)
        if not ws:
            return 0, 0, "the browser never opened a DevTools port " \
                "(browser.log): %s" % browser
        run.note("browser: %s (%s)" % (browser, ws))
        fixture = run.folder / "hostile-turns.json"
        hostile_turns(fixture)
        driver = subprocess.Popen(
            [node, str(DRIVER), base, ws, str(run.folder), live_base, code,
             str(fixture)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=logs[2], text=True, encoding="utf-8")
        plan, passed, failed = None, 0, 0
        # A driver that hangs is killed, which ends its stdout and this loop.
        fired = []
        watchdog = threading.Timer(
            DRIVER_TIMEOUT, lambda: (fired.append(True), driver.kill()))
        watchdog.start()
        try:
            for line in driver.stdout:
                line = line.rstrip("\n")
                if line.startswith("PLAN "):
                    plan = int(line.split()[1])
                    run.note(line)
                elif line.startswith(("PASS ", "FAIL ", "# scenario")):
                    passed += line.startswith("PASS ")
                    failed += line.startswith("FAIL ")
                    run.say(line)
                else:
                    run.note(line)
        finally:
            watchdog.cancel()
        if fired:
            return passed, failed, "the driver ran past %d s and was killed" \
                % DRIVER_TIMEOUT
        rc = driver.wait(30)
        if plan is None:
            return passed, failed, ("the driver declared no checks (exit %d, "
                                    "driver-stderr.log)" % rc)
        ran = passed + failed
        if ran != plan or plan < MIN_CHECKS:
            return passed, failed, ("%d of %d planned checks ran (at least %d "
                                    "expected; exit %d, driver-stderr.log)"
                                    % (ran, plan, MIN_CHECKS, rc))
        if rc not in (0, 1) or (rc == 1) != bool(failed):
            return passed, failed, "the driver exited %d (driver-stderr.log)" \
                % rc
        return passed, failed, None
    finally:
        stop(driver)
        stop(chrome, group=True)
        stop(server)
        stop(live)
        reap_all()
        for f in logs:
            f.close()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="the remote phone page, driven in a headless browser")
    ap.add_argument("--out", required=True, type=Path,
                    help="where each run's timestamped folder goes — a "
                         "task's shared/outbox/")
    args = ap.parse_args(argv)
    run = Run(args.out.resolve())
    if not become_subreaper():
        run.note("note: not a child subreaper; browser helpers that "
                 "outlive the browser are re-parented to PID 1")
    try:
        with tempfile.TemporaryDirectory(prefix="gc-remote-check-") as tmp:
            passed, failed, problem = steps(run, tmp)
    except Exception as e:
        run.say("remote page check: FAIL — crashed: %s: %s (run folder %s)"
                % (type(e).__name__, e, run.folder))
        run.log.close()
        raise
    ok = problem is None and failed == 0 and passed > 0
    line = "remote page check: %d passed, %d failed" % (passed, failed)
    if problem:
        line += " — FAIL: %s" % problem
    run.say("%s (run folder %s)" % (line, run.folder))
    run.log.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
