"""Portability and robustness of the write path.

Three questions the other modules do not ask: does a file that is not
plain LF/ASCII survive an edit, does an instance root with a space in it
work end to end, and does the write lock actually hold under concurrent
writers. Plus the language-level floor: srv must stay Python 3.9 source
(the engine's stated dependency budget — project.md).
"""
import ast
import os
import re
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import (gccli, instance, lifecycle, schema,  # noqa: E402
                 write, yamldoc)
from srv.kinds import backlog  # noqa: E402

CRLF_ITEM = ("---\r\n"
             "status: open\r\n"
             "priority: high   # keep\r\n"
             "lane: small\r\n"
             "---\r\n"
             "\r\n"
             "# Alpha\r\n"
             "\r\n"
             "Body.\r\n")

BOM = "﻿"


class EncodingTest(fixture.FixtureCase):

    def edit(self, rel, changes):
        path = str(self.inst.backlog / rel)
        _, sha = write.read_current(path)
        write.update(path, sha, changes)
        return self.inst.read_bytes(rel)

    def test_bom_survives_a_field_edit(self):
        self.inst.item_bytes(
            "alpha.md", (BOM + CRLF_ITEM.replace("\r\n", "\n"))
            .encode("utf-8"))
        out = self.edit("alpha.md", {"priority": "low"})
        self.assertTrue(out.startswith(b"\xef\xbb\xbf"), repr(out[:8]))
        self.assertEqual(
            out.decode("utf-8"),
            BOM + CRLF_ITEM.replace("\r\n", "\n")
            .replace("priority: high", "priority: low"))

    def test_bom_file_reads_and_ranks_normally(self):
        self.inst.item_bytes(
            "alpha.md",
            (BOM + "---\nstatus: open\npriority: high\n---\n\n# A\n")
            .encode("utf-8"))
        item = backlog.read_item(self.proj, "alpha")
        self.assertIsNone(item["needs_repair"])
        self.assertEqual(item["status"], "open")
        self.assertEqual(item["band"], "high")

    def test_crlf_file_stays_parseable_and_keeps_its_content(self):
        self.inst.item_bytes("alpha.md", CRLF_ITEM.encode("utf-8"))
        out = self.edit("alpha.md", {"priority": "low"}).decode("utf-8")
        doc = yamldoc.parse(out)
        self.assertEqual(doc.value("priority"), "low")
        self.assertEqual(doc.value("status"), "open")
        self.assertIn("priority: low   # keep", out)
        # content-identical once line endings are normalized
        self.assertEqual(
            out.replace("\r\n", "\n"),
            CRLF_ITEM.replace("\r\n", "\n")
            .replace("priority: high", "priority: low"))

    def assertNoBareLF(self, data):
        """Every \\n in `data` is preceded by \\r — a mixed-EOL file is
        what a caller-supplied \\n body leaks in as."""
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""),
                         "bare LF in %r" % data)

    def test_body_edit_on_a_crlf_file_stays_pure_crlf(self):
        """Doc.replace_body normalizes the caller's body to the file's
        dominant EOL: an editor buffer arrives spelled with \\n and must
        not turn a CRLF item into a mixed-EOL one. The frontmatter is
        the caller's business only through `changes`, so it comes back
        byte-identical."""
        self.inst.item_bytes("alpha.md", CRLF_ITEM.encode("utf-8"))
        path = str(self.inst.backlog / "alpha.md")
        _, sha = write.read_current(path)
        write.update(path, sha, body="\n# Alpha\n\nNew body.\n")
        out = self.inst.read_bytes("alpha.md")
        self.assertNoBareLF(out)
        head = CRLF_ITEM.split("---\r\n")[1]
        self.assertIn(head.encode("utf-8"), out)  # frontmatter untouched
        self.assertIn(b"New body.\r\n", out)

    def test_resolve_on_a_crlf_file_appends_a_crlf_resolution(self):
        """The composed resolution note is plain \\n in lifecycle.act —
        the same normalization has to carry it, section heading and
        all."""
        self.inst.item_bytes("alpha.md", CRLF_ITEM.encode("utf-8"))
        item = backlog.read_item(self.proj, "alpha")
        lifecycle.act(self.proj, "alpha", "resolve", item["sha"],
                      note="shipped")
        out = self.inst.read_bytes("resolved/alpha.md")
        self.assertNoBareLF(out)
        self.assertIn(b"\r\n## Resolution\r\n\r\nshipped\r\n", out)
        self.assertIn(b"status: resolved\r\n", out)

    def test_crlf_file_survives_a_field_edit_byte_for_byte(self):
        """read_current/atomic_replace use newline="" (no translation),
        so a CRLF item survives a field edit byte-for-byte — was an
        expectedFailure pinning the universal-newlines defect until the
        fix landed in build r1."""
        self.inst.item_bytes("alpha.md", CRLF_ITEM.encode("utf-8"))
        out = self.edit("alpha.md", {"priority": "low"})
        self.assertEqual(
            out,
            CRLF_ITEM.replace("priority: high", "priority: low")
            .encode("utf-8"))


class SpacedRootTest(fixture.FixtureCase):
    """An instance root whose name contains a space — end to end."""

    DIRNAME = "gc test"

    def test_root_validates(self):
        self.assertEqual(instance.validate_root(str(self.inst.root)),
                         self.inst.root.resolve())
        self.assertEqual(
            list(instance.iter_projects(self.inst.root)),
            [(fixture.DOMAIN, fixture.PROJECT, self.proj)])

    def test_read_edit_rank_and_lifecycle_all_work(self):
        from srv import rank
        self.inst.item("alpha.md", fixture.item_text(priority="high"))
        self.inst.item("beta.md", fixture.item_text(priority="high",
                                                    order=1000))
        item = backlog.read_item(self.proj, "alpha")
        self.assertIsNone(item["needs_repair"])

        write.update(str(self.inst.backlog / "alpha.md"), item["sha"],
                     {"lane": "small"})
        self.assertIn("lane: small", self.inst.read("alpha.md"))

        sha = backlog.read_item(self.proj, "alpha")["sha"]
        r = rank.rank_drop(self.proj, "alpha", "high", None, "beta", sha)
        self.assertEqual(r["sha"], backlog.read_item(self.proj,
                                                     "alpha")["sha"])

        sha = backlog.read_item(self.proj, "alpha")["sha"]
        moved = lifecycle.act(self.proj, "alpha", "resolve", sha, note="done")
        self.assertEqual(moved["key"], "resolved/alpha")

    def test_create_shells_out_through_a_spaced_path(self):
        out = gccli.create(self.inst.root, self.proj, fixture.PROJECT,
                           "spaced-idea", "Spaced idea", priority="low",
                           body="prose")
        self.assertEqual(out["key"], "spaced-idea")
        text = self.inst.read("spaced-idea.md")
        self.assertIn("# Spaced idea", text)
        self.assertIn("prose", text)


class SourceLevelTest(unittest.TestCase):
    """srv stays 3.9 source: the engine's dependency budget is stdlib +
    PyYAML on the oldest interpreter it supports (project.md)."""

    def sources(self):
        ui = Path(fixture.UI)
        return sorted(ui.glob("server.py")) + sorted((ui / "srv").rglob(
            "*.py"))

    def test_every_module_compiles(self):
        for path in self.sources():
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec")

    def test_every_module_parses_under_the_3_9_grammar(self):
        # feature_version rejects grammar newer than 3.9 (match statements
        # and the like) at parse time — the floor, checked by the parser
        # rather than by a wordlist.
        for path in self.sources():
            source = path.read_text(encoding="utf-8")
            try:
                ast.parse(source, str(path), feature_version=(3, 9))
            except SyntaxError as e:
                self.fail("%s is not 3.9 source: %s" % (path.name, e))

    def test_no_match_statements(self):
        stmt = re.compile(r"(?m)^\s*(match|case)\b.*:\s*$")
        for path in self.sources():
            m = stmt.search(path.read_text(encoding="utf-8"))
            self.assertIsNone(m, "%s: %s" % (path.name, m and m.group(0)))

    def test_no_f_string_equals_specifiers(self):
        # `f"{x=}"` is 3.8+, so it is legal here — but it is also the
        # marker of debug-print leftovers, and the engine's style has no
        # f-strings at all. Both questions, one grep.
        spec = re.compile(r"""f["'][^"']*\{[^{}]*=[!:}]""")
        for path in self.sources():
            m = spec.search(path.read_text(encoding="utf-8"))
            self.assertIsNone(m, "%s: %s" % (path.name, m and m.group(0)))


class ConcurrentWriterTest(fixture.FixtureCase):
    """The write lock's contract: eight writers, fresh read per attempt,
    a parseable file with one complete value at the end. Removing
    write.WRITE_LOCK turns this red (interleaved splices against stale
    offsets) rather than merely flaky."""

    THREADS = 8
    ROUNDS = 5

    def test_eight_writers_leave_a_coherent_file(self):
        self.inst.item("alpha.md", fixture.item_text(
            priority="high", extra=["ticket: start"], body="Body."))
        path = str(self.inst.backlog / "alpha.md")
        written = set()
        errors = []
        lock = threading.Lock()
        start = threading.Barrier(self.THREADS)

        def worker(idx):
            try:
                start.wait(timeout=10)
                for n in range(self.ROUNDS):
                    value = "t%d-%d" % (idx, n)
                    for _ in range(200):  # bounded retry on staleness
                        _, sha = write.read_current(path)
                        try:
                            write.update(path, sha, {"ticket": value})
                        except write.Stale:
                            continue
                        with lock:
                            written.add(value)
                        break
                    else:
                        raise AssertionError("never won a write: %s" % value)
            except Exception as e:  # reported, never swallowed
                with lock:
                    errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(self.THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errors, [])
        self.assertEqual(len(written), self.THREADS * self.ROUNDS)

        text = self.inst.read("alpha.md")
        doc = yamldoc.parse(text)  # parseable: no torn frontmatter
        self.assertIn(doc.value("ticket"), written)
        self.assertEqual(doc.value("status"), "open")
        self.assertEqual(doc.value("priority"), "high")
        self.assertEqual(text.count("ticket:"), 1)
        self.assertIn("Body.", doc.body())
        # and no tempfile survived the storm
        self.assertEqual(sorted(p.name
                                for p in self.inst.backlog.iterdir()),
                         ["alpha.md"])

    def test_concurrent_lifecycle_and_field_edits_stay_consistent(self):
        """One resolver racing seven editors: the item ends up in exactly
        one place, with frontmatter that parses."""
        self.inst.item("alpha.md", fixture.item_text(
            priority="high", extra=["ticket: start"]))
        path = str(self.inst.backlog / "alpha.md")
        errors = []
        lock = threading.Lock()

        def editor(idx):
            try:
                for n in range(self.ROUNDS):
                    try:
                        _, sha = write.read_current(path)
                        write.update(path, sha, {"ticket": "e%d-%d"
                                                 % (idx, n)})
                    except (write.Stale, write.Tombstone):
                        return  # resolved out from under us: fine
            except Exception as e:
                with lock:
                    errors.append(e)

        def resolver():
            try:
                for _ in range(200):
                    item = backlog.read_item(self.proj, "alpha")
                    if item is None:
                        return
                    try:
                        lifecycle.act(self.proj, "alpha", "resolve",
                                      item["sha"], note="raced")
                        return
                    except write.Stale:
                        continue
            except Exception as e:
                with lock:
                    errors.append(e)

        threads = [threading.Thread(target=editor, args=(i,))
                   for i in range(self.THREADS - 1)]
        threads.append(threading.Thread(target=resolver))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errors, [])

        names = sorted(str(p.relative_to(self.inst.backlog))
                       for p in self.inst.backlog.rglob("*.md"))
        self.assertEqual(names, ["resolved/alpha.md"])
        doc = yamldoc.parse(self.inst.read("resolved/alpha.md"))
        self.assertEqual(doc.value("status"), "resolved")
        self.assertIn(schema.F_TICKET, doc.fields)


if __name__ == "__main__":
    unittest.main()
