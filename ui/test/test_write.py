"""srv/write.py — the one place bytes change on disk.

Refusals are asserted on their REASON, not merely on RefusedWrite: a
test that accepted any refusal would stay green if the wrong guard fired
(build playbook, "tests defend a property by ruling out a mutation").
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import schema, write, yamldoc  # noqa: E402

ITEM = ("---\n"
        "status: open\n"
        "priority: high   # -> task GC-002\n"
        "lane: small\n"
        "---\n"
        "\n"
        "# Alpha\n"
        "\n"
        "Body.\n")


class WriteCase(fixture.FixtureCase):

    def setUp(self):
        fixture.FixtureCase.setUp(self)
        self.path = self.inst.item("alpha.md", ITEM)

    def sha(self):
        return write.read_current(str(self.path))[1]

    def text(self):
        return self.inst.read("alpha.md")

    def refusal(self, **kwargs):
        with self.assertRaises(write.RefusedWrite) as cm:
            write.update(str(self.path), self.sha(), **kwargs)
        return cm.exception.reason


class ForbiddenFieldTest(WriteCase):

    def test_status_is_refused_by_name(self):
        self.assertIn("status changes ride lifecycle actions",
                      self.refusal(changes={"status": "resolved"}))
        self.assertEqual(self.text(), ITEM)

    def test_pointer_fields_are_refused(self):
        for field in ("promoted_to", "superseded_by"):
            self.assertIn("is not UI-writable",
                          self.refusal(changes={field: "GC-009"}))
        self.assertEqual(self.text(), ITEM)

    def test_unknown_field_is_refused(self):
        self.assertIn("'wibble' is not UI-writable",
                      self.refusal(changes={"wibble": 1}))

    def test_pointer_fields_are_excluded_from_the_writable_set(self):
        for field in (schema.F_STATUS, schema.F_PROMOTED_TO,
                      schema.F_SUPERSEDED_BY):
            self.assertNotIn(field, schema.WRITABLE_FIELDS)


class FieldEditTest(WriteCase):

    def test_replacing_a_value_keeps_the_inline_comment(self):
        new_sha = write.update(str(self.path), self.sha(),
                               {"priority": "low"})
        self.assertIn("priority: low   # -> task GC-002\n", self.text())
        self.assertEqual(new_sha, write.sha256_text(self.text()))

    def test_none_removes_the_key(self):
        write.update(str(self.path), self.sha(), {"lane": None})
        self.assertNotIn("lane", self.text())
        self.assertIn("priority: high   # -> task GC-002\n", self.text())

    def test_removing_an_absent_key_is_a_no_op(self):
        before = self.text()
        write.update(str(self.path), self.sha(), {"order": None})
        self.assertEqual(self.text(), before)

    def test_missing_field_is_appended_as_the_last_frontmatter_line(self):
        write.update(str(self.path), self.sha(), {"order": 1000})
        self.assertIn("lane: small\norder: 1000\n---\n", self.text())

    def test_empty_changes_returns_the_current_sha_without_writing(self):
        before = self.text()
        sha = write.update(str(self.path), self.sha(), {})
        self.assertEqual(sha, write.sha256_text(before))
        self.assertEqual(self.text(), before)

    def test_body_replacement(self):
        write.update(str(self.path), self.sha(), body="\n# Alpha\n\nNew.\n")
        self.assertTrue(self.text().endswith("\n# Alpha\n\nNew.\n"))
        self.assertIn("priority: high   # -> task GC-002\n", self.text())

    def test_every_write_leaves_a_parseable_file(self):
        # The post-splice reparse guard's contract, from the outside: a
        # field edit plus a hostile body must not manufacture a
        # needs-repair file.
        write.update(str(self.path), self.sha(),
                     {"priority": "medium"},
                     body="\n---\nnot: frontmatter\n---\n\n# Alpha\n")
        doc = yamldoc.parse(self.text())
        self.assertEqual(doc.value("priority"), "medium")
        self.assertEqual(doc.value("status"), "open")


class ValueGuardTest(WriteCase):

    def test_order_rejects_exponent_forms(self):
        # 5e-07 prints as an exponent, which PyYAML reads back as a
        # STRING — the FM-10 invariant this guard exists for.
        self.assertIn("plain decimal", self.refusal(changes={"order": 5e-07}))

    def test_order_rejects_negatives_and_zero_sign(self):
        self.assertIn("plain decimal", self.refusal(changes={"order": -1}))
        self.assertIn("plain decimal", self.refusal(changes={"order": -0.5}))

    def test_order_rejects_bools(self):
        self.assertIn("plain decimal", self.refusal(changes={"order": True}))

    def test_order_rejects_strings(self):
        self.assertIn("plain decimal",
                      self.refusal(changes={"order": "1000"}))

    def test_order_accepts_plain_decimals(self):
        for value in (0, 7, 1000, 1500.5):
            write.update(str(self.path), self.sha(), {"order": value})
            line = [ln for ln in self.text().splitlines()
                    if ln.startswith("order:")][0]
            self.assertRegex(line.split(":", 1)[1].strip(),
                             schema.ORDER_FORMAT_RE)

    def test_order_none_is_allowed_it_clears_the_field(self):
        write.update(str(self.path), self.sha(), {"order": 1000})
        write.update(str(self.path), self.sha(), {"order": None})
        self.assertNotIn("order", self.text())

    def test_readiness_enum(self):
        self.assertIn("readiness must be one of",
                      self.refusal(changes={"readiness": "nearly"}))
        for value in schema.READINESS_VALUES:
            write.update(str(self.path), self.sha(), {"readiness": value})
            self.assertIn("readiness: %s" % value, self.text())


class StalenessTest(WriteCase):

    def test_mismatched_base_sha_raises_stale_carrying_current(self):
        stale = self.sha()
        write.update(str(self.path), stale, {"lane": "full"})
        current = self.text()
        with self.assertRaises(write.Stale) as cm:
            write.update(str(self.path), stale, {"lane": "small"})
        self.assertEqual(cm.exception.current_text, current)
        self.assertEqual(cm.exception.current_sha, write.sha256_text(current))
        self.assertEqual(self.text(), current)  # nothing written

    def test_raw_update_is_base_sha_guarded_too(self):
        stale = self.sha()
        write.raw_update(str(self.path), stale, "---\nstatus: open\n---\n")
        with self.assertRaises(write.Stale) as cm:
            write.raw_update(str(self.path), stale, "clobbered")
        self.assertEqual(cm.exception.current_text, self.text())


class TombstoneTest(WriteCase):

    def test_update_on_a_missing_file(self):
        missing = str(self.inst.backlog / "nope.md")
        self.assertRaises(write.Tombstone, write.update, missing, "x", {})

    def test_raw_update_on_a_missing_file(self):
        missing = str(self.inst.backlog / "nope.md")
        self.assertRaises(write.Tombstone, write.raw_update, missing,
                          "x", "text")

    def test_read_current_on_a_missing_file(self):
        self.assertRaises(write.Tombstone, write.read_current,
                          str(self.inst.backlog / "nope.md"))


class NeedsRepairTest(WriteCase):

    def setUp(self):
        WriteCase.setUp(self)
        self.broken = self.inst.item(
            "broken.md", "---\nstatus: open\nstatus: dropped\n---\n\n# B\n")

    def test_structured_write_is_refused_and_names_the_raw_editor(self):
        _, sha = write.read_current(str(self.broken))
        with self.assertRaises(write.RefusedWrite) as cm:
            write.update(str(self.broken), sha, {"lane": "small"})
        self.assertIn("needs repair", cm.exception.reason)
        self.assertIn("duplicate key", cm.exception.reason)
        self.assertIn("raw editor", cm.exception.reason)

    def test_raw_update_is_the_repair_vehicle(self):
        _, sha = write.read_current(str(self.broken))
        repaired = "---\nstatus: open\n---\n\n# B\n"
        new_sha = write.raw_update(str(self.broken), sha, repaired)
        self.assertEqual(self.inst.read("broken.md"), repaired)
        self.assertEqual(new_sha, write.sha256_text(repaired))
        # and the file is structurally writable again
        write.update(str(self.broken), new_sha, {"lane": "small"})

    def test_raw_update_accepts_a_still_broken_repair(self):
        # An unfinished repair is still rendered, never refused (FM-8).
        _, sha = write.read_current(str(self.broken))
        write.raw_update(str(self.broken), sha, "still broken\n")
        self.assertEqual(self.inst.read("broken.md"), "still broken\n")

    def test_flow_style_frontmatter_refuses_a_structured_write(self):
        # A line-scoped remover cannot edit `{a: 1, b: 2}` — the file is
        # needs-repair, so the raw editor is the only way in.
        flow = self.inst.item("flow.md", "---\n{a: 1, b: 2}\n---\n\n# F\n")
        _, sha = write.read_current(str(flow))
        with self.assertRaises(write.RefusedWrite) as cm:
            write.update(str(flow), sha, {"lane": "small"})
        self.assertIn("needs repair", cm.exception.reason)
        self.assertIn("flow-style mapping", cm.exception.reason)
        self.assertEqual(self.inst.read("flow.md"),
                         "---\n{a: 1, b: 2}\n---\n\n# F\n")


class AtomicityTest(WriteCase):

    def test_tmp_name_is_dot_prefixed_and_not_dot_md(self):
        seen = []
        real_replace = write.os.replace

        def spy(src, dst):
            seen.append(os.path.basename(str(src)))
            return real_replace(src, dst)

        write.os.replace = spy
        try:
            write.update(str(self.path), self.sha(), {"lane": "full"})
        finally:
            write.os.replace = real_replace
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].startswith("."), seen)
        self.assertFalse(seen[0].endswith(".md"), seen)

    def test_a_failing_os_replace_leaves_the_target_byte_identical(self):
        """AC15's fault injection: the swap is the only step that can
        change the target, so an OSError there must leave the file as it
        was — not a truncated or half-written one — and must surface
        rather than be swallowed into a success sha."""
        before = self.inst.read_bytes("alpha.md")
        real_replace = write.os.replace

        def boom(src, dst):
            raise OSError(28, "No space left on device")

        write.os.replace = boom
        self.addCleanup(setattr, write.os, "replace", real_replace)
        with self.assertRaises(OSError) as cm:
            write.update(str(self.path), self.sha(), {"lane": "full"})
        self.assertEqual(cm.exception.errno, 28)
        self.assertEqual(self.inst.read_bytes("alpha.md"), before)

    def test_no_stray_files_survive_a_write(self):
        write.update(str(self.path), self.sha(), {"lane": "full"})
        write.raw_update(str(self.path), self.sha(), ITEM)
        self.assertEqual(sorted(p.name for p in self.inst.backlog.iterdir()),
                         ["alpha.md"])


if __name__ == "__main__":
    unittest.main()
