"""srv/yamldoc.py — the parse/splice engine.

The property under test throughout: bytes nobody edited are byte-identical
after a write. Mutating replace_value into a "reserialize the mapping"
implementation (the obvious wrong way to write this module) turns the
comment-survival cases red, which is the point of them.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402,F401  (also puts ui/ on sys.path)

from srv import yamldoc  # noqa: E402

# An inline comment with load-bearing spacing: the engine writes these
# (`# -> task GC-002`), and no UI write may reflow one.
COMMENTED = ("---\n"
             "status: open\n"
             "priority: high   # -> task GC-002\n"
             "lane: small\n"
             "---\n"
             "\n"
             "# Alpha\n"
             "\n"
             "Body.\n")


class ParseTest(unittest.TestCase):

    def test_splits_frontmatter_body_and_values(self):
        doc = yamldoc.parse(COMMENTED)
        self.assertEqual(doc.value("status"), "open")
        self.assertEqual(doc.value("priority"), "high")
        self.assertEqual(doc.value("lane"), "small")
        self.assertTrue(doc.has("priority"))
        self.assertFalse(doc.has("order"))
        self.assertEqual(doc.body(), "\n# Alpha\n\nBody.\n")
        self.assertEqual(doc.bom, "")
        self.assertEqual(doc.eol, "\n")

    def test_value_default(self):
        doc = yamldoc.parse(COMMENTED)
        self.assertIsNone(doc.value("nope"))
        self.assertEqual(doc.value("nope", 7), 7)


class SpliceIdentityTest(unittest.TestCase):
    """Byte identity of untouched bytes."""

    def test_editing_another_field_leaves_the_comment_line_intact(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.replace_value("lane", "full")])
        self.assertIn("priority: high   # -> task GC-002\n", out)
        self.assertIn("lane: full\n", out)
        # everything except the lane line is byte-identical
        self.assertEqual(out.replace("lane: full", "lane: small"), COMMENTED)

    def test_editing_the_commented_line_keeps_its_comment_and_spacing(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.replace_value("priority", "low")])
        self.assertIn("priority: low   # -> task GC-002\n", out)
        self.assertEqual(out.replace("priority: low", "priority: high"),
                         COMMENTED)

    def test_body_replacement_leaves_frontmatter_untouched(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.replace_body("\n# Alpha\n\nNew body.\n")])
        self.assertTrue(out.startswith(COMMENTED[:COMMENTED.index("\n\n#")]))
        self.assertIn("priority: high   # -> task GC-002\n", out)
        self.assertTrue(out.endswith("New body.\n"))


class AppendRemoveTest(unittest.TestCase):

    def test_append_lands_on_the_last_frontmatter_line(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.append_field("order", 1000)])
        self.assertIn("lane: small\norder: 1000\n---\n", out)

    def test_append_uses_the_files_dominant_eol(self):
        crlf = COMMENTED.replace("\n", "\r\n")
        doc = yamldoc.parse(crlf)
        self.assertEqual(doc.eol, "\r\n")
        out = doc.apply([doc.append_field("order", 1000)])
        self.assertIn("lane: small\r\norder: 1000\r\n---\r\n", out)
        # no bare LF was introduced anywhere
        self.assertEqual(out.count("\n"), out.count("\r\n"))

    def test_remove_takes_the_whole_line_comment_included(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.remove_field("priority")])
        self.assertNotIn("priority", out)
        self.assertNotIn("GC-002", out)
        self.assertIn("status: open\nlane: small\n---\n", out)

    def test_remove_unknown_key_raises_keyerror(self):
        doc = yamldoc.parse(COMMENTED)
        self.assertRaises(KeyError, doc.remove_field, "nope")
        self.assertRaises(KeyError, doc.replace_value, "nope", "x")


class EncodingTest(unittest.TestCase):

    def test_crlf_file_round_trips_crlf(self):
        crlf = COMMENTED.replace("\n", "\r\n")
        doc = yamldoc.parse(crlf)
        out = doc.apply([doc.replace_value("lane", "full")])
        self.assertEqual(out.count("\r\n"), crlf.count("\r\n"))
        self.assertEqual(out.replace("lane: full", "lane: small"), crlf)

    def test_bom_is_preserved(self):
        doc = yamldoc.parse(yamldoc.BOM + COMMENTED)
        self.assertEqual(doc.bom, yamldoc.BOM)
        out = doc.apply([doc.replace_value("lane", "full")])
        self.assertTrue(out.startswith(yamldoc.BOM))
        self.assertEqual(out, yamldoc.BOM
                         + COMMENTED.replace("lane: small", "lane: full"))


class DocErrorTest(unittest.TestCase):
    """Every needs-repair condition, asserted on its REASON — a test that
    accepted any DocError would pass when the wrong arm fired."""

    def _reason(self, raw):
        try:
            yamldoc.parse(raw)
        except yamldoc.DocError as e:
            return e.reason
        self.fail("parse accepted %r" % raw)

    def test_no_frontmatter(self):
        self.assertIn("missing opening ---",
                      self._reason("# Just a heading\n"))

    def test_unclosed_frontmatter(self):
        self.assertIn("never closes",
                      self._reason("---\nstatus: open\n\n# Alpha\n"))

    def test_yaml_parse_error(self):
        self.assertIn("does not parse",
                      self._reason("---\nstatus: [open\n---\n\n# A\n"))

    def test_duplicate_top_level_keys(self):
        self.assertIn("duplicate key 'status'",
                      self._reason("---\nstatus: open\nstatus: dropped\n"
                                   "---\n\n# A\n"))

    def test_anchor(self):
        self.assertIn("anchor (&a)",
                      self._reason("---\nstatus: &a open\nlane: small\n"
                                   "---\n\n# A\n"))

    def test_anchor_plus_alias_refuses_on_the_anchor(self):
        # The anchor EVENT always precedes the alias that uses it, so an
        # anchored-and-aliased document is refused by the anchor arm.
        self.assertIn("anchor (&a)",
                      self._reason("---\nstatus: &a open\nlane: *a\n"
                                   "---\n\n# A\n"))

    def test_dangling_alias(self):
        # The alias arm's own case: an alias with no anchor in this
        # document (the composer would raise; the event stream catches it
        # first, with the pointed message).
        self.assertIn("alias (*a)",
                      self._reason("---\nstatus: open\nlane: *a\n"
                                   "---\n\n# A\n"))

    def test_custom_tag(self):
        self.assertIn("custom tag",
                      self._reason("---\nstatus: !foo open\n---\n\n# A\n"))

    def test_nested_custom_tag(self):
        self.assertIn("custom tag",
                      self._reason("---\nstatus: open\nmeta:\n  x: !foo 1\n"
                                   "---\n\n# A\n"))

    def test_empty_frontmatter(self):
        self.assertIn("empty", self._reason("---\n---\n\n# A\n"))

    def test_frontmatter_that_is_not_a_mapping(self):
        self.assertIn("not a key: value mapping",
                      self._reason("---\n- one\n- two\n---\n\n# A\n"))


class FormatValueTest(unittest.TestCase):

    def test_ints_and_floats(self):
        self.assertEqual(yamldoc.format_value(5), "5")
        self.assertEqual(yamldoc.format_value(500.0), "500.0")
        self.assertEqual(yamldoc.format_value(1000.0), "1000.0")

    def test_bools_and_none(self):
        self.assertEqual(yamldoc.format_value(True), "true")
        self.assertEqual(yamldoc.format_value(False), "false")
        self.assertEqual(yamldoc.format_value(None), "null")

    def test_plain_safe_strings_stay_bare(self):
        for s in ("open", "high", "small", "GC-002", "a b c",
                  "some/path.md"):
            self.assertEqual(yamldoc.format_value(s), s, s)

    def test_strings_that_would_reload_as_another_type_are_quoted(self):
        # "yes"/"no"/"3.0"/"null" all safe_load as non-strings, and a bare
        # date loads as datetime.date — bare emission would silently change
        # the field's type on the next read.
        for s in ("yes", "no", "true", "null", "3.0", "1000",
                  "2026-09-06"):
            self.assertEqual(yamldoc.format_value(s), '"%s"' % s, s)

    def test_strings_needing_quotes(self):
        self.assertEqual(yamldoc.format_value("a # b"), '"a # b"')
        self.assertEqual(yamldoc.format_value("trailing "), '"trailing "')
        self.assertEqual(yamldoc.format_value("two\nlines"), '"two\\nlines"')
        self.assertEqual(yamldoc.format_value(": leading"), '": leading"')

    def test_non_ascii_survives_unescaped(self):
        self.assertEqual(yamldoc.format_value("café #1"),
                         '"café #1"')

    def test_lists_are_flow_lists(self):
        self.assertEqual(yamldoc.format_value(["a-b", "c d"]), "[a-b, c d]")
        self.assertEqual(yamldoc.format_value(["yes"]), '["yes"]')

    def test_quoted_values_reload_as_written(self):
        import yaml
        for s in ("yes", "3.0", "a # b", "two\nlines", "café"):
            self.assertEqual(
                yaml.safe_load(yamldoc.format_value(s)), s, s)


class ApplyTest(unittest.TestCase):

    def test_multiple_splices_apply_back_to_front(self):
        doc = yamldoc.parse(COMMENTED)
        out = doc.apply([doc.replace_value("status", "dropped"),
                         doc.append_field("order", 1000),
                         doc.remove_field("lane")])
        self.assertEqual(
            out,
            "---\nstatus: dropped\npriority: high   # -> task GC-002\n"
            "order: 1000\n---\n\n# Alpha\n\nBody.\n")

    def test_overlapping_splices_are_refused(self):
        doc = yamldoc.parse(COMMENTED)
        with self.assertRaises(ValueError) as cm:
            doc.apply([doc.replace_value("priority", "low"),
                       doc.remove_field("priority")])
        self.assertIn("overlapping", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
