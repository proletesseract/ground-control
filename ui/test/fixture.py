"""The shared fixture: a miniature instance root in a tempdir.

Every module imports this FIRST — it is also the suite's one sys.path
bootstrap (ui/ on the path, so `from srv import ...` resolves; srv's own
__init__ then bootstraps lib/gclib). The instance carries the marker
triple gclib.find_root walks for (CLAUDE.md + domains/ + bin/gc-hook),
one domain/project with a backlog tree, and a stub `bin/gc` standing in
for the one gc arm the UI shells out to.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

UI = str(Path(__file__).resolve().parent.parent)
if UI not in sys.path:
    sys.path.insert(0, UI)

DOMAIN = "testdom"
PROJECT = "testproj"

# Stands in for `gc backlog add` (srv/gccli.py's only subprocess). It
# asserts the server's contract — --project ALWAYS explicit, never
# inferred from cwd — so a regression there fails the create tests with
# the reason rather than a mystery exit code.
STUB_GC = r'''#!/usr/bin/env python3
"""Test stub for `gc backlog add`."""
import pathlib
import sys

args = sys.argv[1:]
assert args[0:2] == ["backlog", "add"], "unexpected gc call: %r" % (args,)
name = args[2]
opts = dict(zip(args[3::2], args[4::2]))
assert "--project" in opts, "gc backlog add without --project: %r" % (args,)
assert "--title" in opts, "gc backlog add without --title: %r" % (args,)

parts = opts["--project"].split("/")  # <project> or <domain>/<project>
found = sorted(pathlib.Path("domains").glob(
    "%s/projects/%s" % (parts[0] if len(parts) == 2 else "*", parts[-1])))
assert len(found) == 1, "no unique project %r: %r" % (opts["--project"], found)
bdir = found[0] / "backlog"
bdir.mkdir(parents=True, exist_ok=True)

fm = ["---", "status: open"]
if "--priority" in opts:
    fm.append("priority: " + opts["--priority"])
if "--lane" in opts:
    fm.append("lane: " + opts["--lane"])
fm += ["created: 2026-09-06", "---", "", "# " + opts["--title"], ""]
(bdir / (name + ".md")).write_text("\n".join(fm), encoding="utf-8")
print("created backlog/%s.md" % name)
'''


class Instance(object):
    """One throwaway instance root. `dirname` is the root's own directory
    name — the portability tests hand it one with a space in it."""

    def __init__(self, dirname="inst"):
        self.tmp = Path(tempfile.mkdtemp(prefix="gc-ui-test-"))
        self.root = self.tmp / dirname
        self.project_dir = (self.root / "domains" / DOMAIN
                            / "projects" / PROJECT)
        self.backlog = self.project_dir / "backlog"
        self.backlog.mkdir(parents=True)
        (self.root / "bin").mkdir(parents=True)
        (self.root / "CLAUDE.md").write_text("# test instance\n",
                                             encoding="utf-8")
        (self.root / "bin" / "gc-hook").write_text("#!/bin/sh\n",
                                                   encoding="utf-8")
        gc = self.root / "bin" / "gc"
        gc.write_text(STUB_GC, encoding="utf-8")
        os.chmod(str(gc), 0o755)

    def cleanup(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    # -- backlog items ---------------------------------------------------

    def item(self, rel, text):
        """Write backlog/<rel> (subfolders created). Returns the Path."""
        p = self.backlog / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        # newline="" so a fixture that spells \r\n gets \r\n on disk
        # (Path.write_text grew the kwarg in 3.10; this is the 3.9 form).
        with open(str(p), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return p

    def item_bytes(self, rel, data):
        """Byte-exact variant — the CRLF/BOM fixtures need it."""
        p = self.backlog / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def read(self, rel):
        return (self.backlog / rel).read_text(encoding="utf-8")

    def read_bytes(self, rel):
        return (self.backlog / rel).read_bytes()

    def clear_backlog(self):
        """Reset to an empty backlog/ — lets a server-bound fixture give
        every test method the same starting tree."""
        shutil.rmtree(str(self.backlog), ignore_errors=True)
        self.backlog.mkdir(parents=True)

    # -- tasks -----------------------------------------------------------

    def task(self, name, state_text):
        """Write tasks/<name>/state.yaml verbatim (broken YAML welcome)."""
        d = self.project_dir / "tasks" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.yaml").write_text(state_text, encoding="utf-8")
        return d


class FixtureCase(unittest.TestCase):
    """Base for the module-level tests: one fresh Instance per method."""

    DIRNAME = "inst"

    def setUp(self):
        self.inst = Instance(self.DIRNAME)
        self.addCleanup(self.inst.cleanup)
        self.proj = self.inst.project_dir


def item_text(status="open", priority=None, order=None, extra=(),
              title="Item", body="Body text."):
    """A conforming item, assembled the way the template lays one out."""
    lines = ["---", "status: %s" % status]
    if priority is not None:
        lines.append("priority: %s" % priority)
    if order is not None:
        lines.append("order: %s" % order)
    lines.extend(extra)
    lines += ["---", "", "# %s" % title, "", body, ""]
    return "\n".join(lines)
