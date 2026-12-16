#!/usr/bin/env python3
"""The UI check: dist integrity, then the Playwright smoke suite.

    python3 ui/check.py --out DIR

One command any stage can run. It never writes the checkout, so review's
read-only mount is no obstacle:

1. snapshot — ui/frontend as the working tree has it (tracked files, plus
   untracked ones git does not ignore: what would ship) is copied to a
   temp dir, and `npm ci` runs there.
2. dist — the snapshot is built fresh (vite's outDir, ../dist, lands in
   the temp dir) and compared byte for byte, hashed filenames included,
   with the checkout's ui/dist as git lists it — the snapshot's listing
   rule, so an ignored file there (a host .DS_Store) is not compared: it
   never ships. A frontend change that forgot the rebuild goes red here.
3. browser — the image's baked Playwright (GC_PLAYWRIGHT_VERSION, set by
   docker/ui.Dockerfile) must equal the lockfile's @playwright/test. No
   browser, or the wrong one, fails loudly and names the fix:
   "0 failures" must never mean "nothing ran".
4. smoke — `npm run e2e` from the snapshot. The specs serve the CHECKOUT's
   ui/dist through ui/test/e2e_fixture.py (python3 -B -E), so what they drive
   is what ships.

Each run writes everything to a new timestamped folder under --out: the
log, the dist comparison, the Playwright report, and screenshots and
traces for failures. Point --out at the task's shared/outbox/, which is
git-ignored. Stdout is one line per step and, last, a one-line summary
fit for a round doc. Exits 0 only when every step passed.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent
FRONTEND = "ui/frontend"
DIST = "ui/dist"
BUILD_UI_IMAGE = ("docker build -t ground-control-ui:latest "
                  "-f docker/ui.Dockerfile docker/")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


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
        self.log.write(line + "\n")
        self.log.flush()

    def sh(self, argv, cwd, env=None):
        """A step's command, its output to the log only. Returns the rc."""
        self.log.write("\n$ %s   (in %s)\n" % (" ".join(argv), cwd))
        self.log.flush()
        try:
            return subprocess.run(argv, cwd=str(cwd), env=env,
                                  stdout=self.log,
                                  stderr=subprocess.STDOUT).returncode
        except OSError as e:
            self.log.write("%s\n" % e)
            return 127


def _listed(sub):
    """The checkout's files under `sub` (checkout-relative) as the working
    tree has them: tracked, plus untracked ones git does not ignore — what
    would ship. Asked of git, never re-derived — with the GIT_* family
    stripped, since those variables redirect which repository and index
    answer."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(
        ["git", "-C", str(CHECKOUT), "ls-files", "-z", "--cached",
         "--others", "--exclude-standard", "--", sub],
        capture_output=True, env=env)
    if r.returncode != 0:
        raise RuntimeError("git ls-files failed: %s"
                           % r.stderr.decode(errors="replace").strip())
    return [rel for rel in r.stdout.decode().split("\0")
            # not a tracked file deleted in the tree
            if rel and (CHECKOUT / rel).is_file()]


def snapshot(dest):
    """Copy ui/frontend's working-tree files (_listed) into dest; return the
    copy's ui/frontend. node_modules never comes along, whatever the ignore
    files say."""
    for rel in _listed(FRONTEND):
        if "node_modules" in Path(rel).parts:
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(CHECKOUT / rel), str(dest / rel))
    return dest / FRONTEND


def _shipped(sub):
    """{sub-relative path: file} for the checkout's side of a comparison:
    _listed's file set, so a git-ignored file is not in it."""
    return {Path(rel).relative_to(sub).as_posix(): CHECKOUT / rel
            for rel in _listed(sub)}


def _files(root):
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): p
            for p in root.rglob("*") if p.is_file()}


def _describe(p):
    data = p.read_bytes()
    return "%d bytes, sha256 %s" % (len(data),
                                    hashlib.sha256(data).hexdigest()[:16])


def compare_dist(fresh, tree, report):
    """Byte-compare the fresh build (every file under `fresh`) with the
    checkout's `tree` (checkout-relative, _shipped), names included; write
    the comparison to `report`. Returns the number of paths that differ."""
    a, b = _files(fresh), _shipped(tree)
    lines = []
    for rel in sorted(set(a) | set(b)):
        if rel not in b:
            lines.append("only in the fresh build: %s (%s)"
                         % (rel, _describe(a[rel])))
        elif rel not in a:
            lines.append("only in ui/dist: %s (%s)" % (rel, _describe(b[rel])))
        elif a[rel].read_bytes() != b[rel].read_bytes():
            lines.append("differs: %s (fresh %s; ui/dist %s)"
                         % (rel, _describe(a[rel]), _describe(b[rel])))
    with open(str(report), "w", encoding="utf-8") as f:
        f.write("fresh build: %s\nui/dist:     %s\n\n"
                % (fresh, CHECKOUT / tree))
        f.write("\n".join(lines) + "\n" if lines
                else "identical: %d files\n" % len(a))
    return len(lines)


def browser_problem(frontend):
    """None when the image's baked browser matches the lockfile's
    Playwright, else what is wrong and the command that fixes it."""
    lock = json.loads((frontend / "package-lock.json").read_text())
    want = (lock.get("packages", {})
            .get("node_modules/@playwright/test", {}).get("version"))
    have = os.environ.get("GC_PLAYWRIGHT_VERSION")
    if not want:
        return "the lockfile pins no @playwright/test"
    if not have:
        return ("no browser in this image. The smoke suite runs on "
                "ground-control-ui:latest — on the host, from the checkout: "
                "`%s`, then GC_CONTAINER_IMAGE=ground-control-ui:latest in "
                "the project .env, then relaunch" % BUILD_UI_IMAGE)
    if have != want:
        return ("this image baked Playwright %s but the lockfile pins %s. "
                "Set `ARG PLAYWRIGHT_VERSION=%s` in docker/ui.Dockerfile and "
                "rebuild on the host, from the checkout: `%s`, then relaunch"
                % (have, want, want, BUILD_UI_IMAGE))
    return None


def _failures(suites):
    """(test title, first error line) for every test that did not pass,
    walking Playwright's nested JSON report."""
    out = []
    for suite in suites:
        for spec in suite.get("specs", []):
            for t in spec.get("tests", []):
                if t.get("status") in ("unexpected", "flaky"):
                    errs = [e for r in t.get("results", [])
                            for e in r.get("errors", [])]
                    # Playwright colours its messages even in JSON, and
                    # NO_COLOR does not reach them: strip, or the round
                    # doc's one line is garbled on exactly the failing runs.
                    msg = _ANSI.sub("", errs[0].get("message", "")
                                    if errs else "")
                    out.append((spec.get("title", "?"),
                                (msg.strip().splitlines() or [""])[0]))
        out += _failures(suite.get("suites", []))
    return out


def smoke(run, frontend):
    """Run the suite; returns (ok, summary fragment)."""
    env = dict(os.environ, GC_UI_CHECKOUT=str(CHECKOUT),
               GC_UI_E2E_OUT=str(run.folder))
    rc = run.sh(["npm", "run", "e2e"], frontend, env)
    results = run.folder / "results.json"
    if not results.is_file():
        return False, "smoke FAIL (no results — see check.log)"
    data = json.loads(results.read_text())
    stats = data.get("stats", {})
    passed = stats.get("expected", 0)
    total = passed + sum(stats.get(k, 0)
                         for k in ("unexpected", "flaky", "skipped"))
    failed = _failures(data.get("suites", []))
    ok = rc == 0 and total > 0 and passed == total and not failed
    text = "smoke %d/%d %s" % (passed, total, "ok" if ok else "FAIL")
    if failed:
        text += " (%s: %s)" % failed[0]
    return ok, text


def steps(run):
    """Every step, in order. Returns (ok, summary fragments)."""
    parts, ok = [], True
    with tempfile.TemporaryDirectory(prefix="gc-ui-check-") as tmp:
        try:
            frontend = snapshot(Path(tmp))
        except (RuntimeError, OSError) as e:
            run.say("snapshot: FAIL — %s" % e)
            frontend = None
        if frontend is not None and run.sh(
                ["npm", "ci", "--include=dev", "--no-audit", "--no-fund"],
                frontend) != 0:
            run.say("npm ci: FAIL — see check.log")
            frontend = None
        if frontend is None:
            parts, ok = ["dist not run", "smoke not run"], False
        else:
            # NODE_ENV and VITE_* are the variables Vite folds into a
            # bundle; the committed dist is built without them.
            build_env = {k: v for k, v in os.environ.items()
                         if k != "NODE_ENV" and not k.startswith("VITE_")}
            if run.sh(["npm", "run", "build"], frontend, build_env) != 0:
                run.say("dist: FAIL — the fresh build failed, see check.log")
                parts.append("dist FAIL (build failed)")
                ok = False
            else:
                fresh = frontend.parent / "dist"
                n = compare_dist(fresh, DIST, run.folder / "dist-diff.txt")
                if n:
                    shutil.copytree(str(fresh), str(run.folder / "dist-fresh"))
                    run.say("dist: FAIL — %d path(s) differ from a fresh "
                            "build (dist-diff.txt; fresh copy in dist-fresh/)"
                            % n)
                    parts.append("dist FAIL (%d differ)" % n)
                    ok = False
                else:
                    run.say("dist: ok — ui/dist is byte-identical to a "
                            "fresh build")
                    parts.append("dist ok")
            problem = browser_problem(frontend)
            if problem:
                run.say("browser: FAIL — %s" % problem)
                parts.append("smoke not run (browser FAIL)")
                ok = False
            else:
                smoke_ok, text = smoke(run, frontend)
                run.say(text)
                parts.append(text)
                ok = ok and smoke_ok
    return ok, parts


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="UI dist-integrity check + Playwright smoke suite")
    ap.add_argument("--out", required=True, type=Path,
                    help="where each run's timestamped folder goes — a "
                         "task's shared/outbox/")
    args = ap.parse_args(argv)
    run = Run(args.out.resolve())
    try:
        ok, parts = steps(run)
    except Exception as e:
        # A crash still ends stdout with the summary line; the traceback
        # follows on stderr, where it stays visible.
        run.say("ui/check: FAIL — crashed: %s: %s — %s"
                % (type(e).__name__, e, run.folder))
        run.log.close()
        raise
    run.say("ui/check: %s — %s — %s" % ("PASS" if ok else "FAIL",
                                         ", ".join(parts), run.folder))
    run.log.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
