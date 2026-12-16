"""srv/kinds/ — the read model.

The backlog adapter's job is to render EVERYTHING (broken files included)
and to learn no second status vocabulary: the disposition assertions below
pin it to gclib.backlog_disposition's three grammars.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import schema, write  # noqa: E402
from srv.kinds import backlog, registry, tasks  # noqa: E402


class BacklogCase(fixture.FixtureCase):

    def items(self):
        return {i["key"]: i
                for i in backlog.read_collection(self.proj)["items"]}


class CollectionShapeTest(BacklogCase):

    def test_reads_root_and_status_subfolders(self):
        self.inst.item("alpha.md", fixture.item_text())
        self.inst.item("resolved/beta.md", fixture.item_text("resolved"))
        self.inst.item("dropped/gamma.md", fixture.item_text("dropped"))
        self.inst.item("dropped/deep/delta.md", fixture.item_text("dropped"))
        self.assertEqual(sorted(self.items()),
                         ["alpha", "dropped/deep/delta", "dropped/gamma",
                          "resolved/beta"])

    def test_missing_backlog_dir_is_an_empty_collection(self):
        self.inst.backlog.rmdir()
        col = backlog.read_collection(self.proj)
        self.assertEqual(col["items"], [])

    def test_governance_and_note_names_are_excluded_case_insensitively(self):
        for name in ("TEMPLATE.md", "template.md", "README.md", "readme.MD",
                     "_notes.md", "_scratch.md"):
            self.inst.item(name, fixture.item_text())
        self.inst.item("real.md", fixture.item_text())
        self.assertEqual(sorted(self.items()), ["real"])

    def test_sig_changes_when_any_file_changes(self):
        self.inst.item("alpha.md", fixture.item_text())
        self.inst.item("resolved/beta.md", fixture.item_text("resolved"))
        first = backlog.read_collection(self.proj)["sig"]
        self.assertEqual(backlog.read_collection(self.proj)["sig"], first)
        self.inst.item("resolved/beta.md",
                       fixture.item_text("resolved", body="edited"))
        self.assertNotEqual(backlog.read_collection(self.proj)["sig"], first)

    def test_sig_changes_when_an_item_appears(self):
        self.inst.item("alpha.md", fixture.item_text())
        first = backlog.read_collection(self.proj)["sig"]
        self.inst.item("beta.md", fixture.item_text())
        self.assertNotEqual(backlog.read_collection(self.proj)["sig"], first)


class LabelTest(BacklogCase):

    def test_h1_wins(self):
        self.inst.item("alpha.md", fixture.item_text(title="A Real Title"))
        self.assertEqual(self.items()["alpha"]["label"], "A Real Title")

    def test_stem_is_the_fallback(self):
        self.inst.item("alpha-item.md",
                       "---\nstatus: open\n---\n\nNo heading here.\n")
        self.assertEqual(self.items()["alpha-item"]["label"], "alpha-item")

    def test_broken_file_falls_back_to_the_stem(self):
        self.inst.item("broken.md",
                       "---\nstatus: open\nstatus: open\n---\n\n# Hi\n")
        self.assertEqual(self.items()["broken"]["label"], "broken")


class DispositionTest(BacklogCase):
    """Status grammar — all of it gclib's (schema.py's stated stance)."""

    def test_status_field(self):
        self.inst.item("alpha.md", fixture.item_text("open"))
        item = self.items()["alpha"]
        self.assertEqual(item["status"], "open")
        self.assertIsNone(item["pointer"])

    def test_absent_status_reads_as_open(self):
        self.inst.item("alpha.md", "---\npriority: high\n---\n\n# A\n")
        self.assertEqual(self.items()["alpha"]["status"], "open")

    def test_pointer_field(self):
        self.inst.item("alpha.md", fixture.item_text(
            "promoted", extra=["promoted_to: GC-009-thing"]))
        item = self.items()["alpha"]
        self.assertEqual(item["status"], "promoted")
        self.assertEqual(item["pointer"], "GC-009-thing")

    def test_legacy_comment_pointer_after_the_status_value(self):
        self.inst.item(
            "alpha.md",
            "---\nstatus: promoted   # -> task GC-002\n---\n\n# A\n")
        item = self.items()["alpha"]
        self.assertEqual(item["status"], "promoted")
        self.assertEqual(item["pointer"], "GC-002")

    def test_legacy_compound_merged_folds_to_superseded(self):
        self.inst.item(
            "alpha.md",
            "---\nstatus: merged -> other-item\n---\n\n# A\n")
        item = self.items()["alpha"]
        self.assertEqual(item["status"], "superseded")
        self.assertEqual(item["pointer"], "other-item")

    def test_legacy_bare_done_is_reported_as_itself(self):
        self.inst.item("alpha.md", fixture.item_text("done"))
        self.assertEqual(self.items()["alpha"]["status"], "done")


class FieldReadingTest(BacklogCase):

    def test_known_priority_sets_the_band(self):
        for pri in schema.PRIORITY_BANDS:
            self.inst.item("%s.md" % pri, fixture.item_text(priority=pri))
        items = self.items()
        for pri in schema.PRIORITY_BANDS:
            self.assertEqual(items[pri]["band"], pri)

    def test_unknown_or_absent_priority_lands_in_other(self):
        self.inst.item("weird.md", fixture.item_text(priority="URGENT!!"))
        self.inst.item("none.md", fixture.item_text())
        items = self.items()
        self.assertEqual(items["weird"]["band"], schema.OTHER_BAND)
        self.assertEqual(items["none"]["band"], schema.OTHER_BAND)
        # the odd value is preserved, never rewritten
        self.assertEqual(items["weird"]["fields"]["priority"], "URGENT!!")

    def test_readiness_defaults_to_draft(self):
        self.inst.item("a.md", fixture.item_text())
        self.inst.item("b.md", fixture.item_text(extra=["readiness: ready"]))
        self.inst.item("c.md", fixture.item_text(extra=["readiness: soon"]))
        items = self.items()
        self.assertEqual(items["a"]["readiness"], schema.READINESS_DEFAULT)
        self.assertEqual(items["b"]["readiness"], "ready")
        self.assertEqual(items["c"]["readiness"], schema.READINESS_DEFAULT)

    def test_order_is_read_only_when_numeric(self):
        self.inst.item("num.md", fixture.item_text(order="1500"))
        self.inst.item("float.md", fixture.item_text(order="1500.5"))
        self.inst.item("str.md", fixture.item_text(order='"1500"'))
        self.inst.item("bool.md", fixture.item_text(order="true"))
        items = self.items()
        self.assertEqual(items["num"]["order"], 1500.0)
        self.assertEqual(items["float"]["order"], 1500.5)
        self.assertIsNone(items["str"]["order"])
        self.assertIsNone(items["bool"]["order"])

    def test_unknown_keys_are_preserved_in_fields(self):
        self.inst.item("alpha.md",
                       fixture.item_text(extra=["wibble: 42"]))
        self.assertEqual(self.items()["alpha"]["fields"]["wibble"], 42)


class DuplicateIdentityTest(BacklogCase):

    def test_same_filename_in_two_folders_marks_both(self):
        self.inst.item("dup.md", fixture.item_text())
        self.inst.item("dropped/dup.md", fixture.item_text("dropped"))
        self.inst.item("clean.md", fixture.item_text())
        items = self.items()
        for key in ("dup", "dropped/dup"):
            self.assertIn("duplicate identity", items[key]["needs_repair"])
            self.assertIn("dropped/dup", items[key]["needs_repair"])
            # The raw editor cannot fix this; the message says what can
            # (review r1 finding 2).
            self.assertIn("rename", items[key]["needs_repair"])
        self.assertIsNone(items["clean"]["needs_repair"])

    def test_read_item_recomputes_duplicate_identity(self):
        self.inst.item("dup.md", fixture.item_text())
        self.inst.item("resolved/dup.md", fixture.item_text("resolved"))
        item = backlog.read_item(self.proj, "dup")
        self.assertIn("duplicate identity", item["needs_repair"])

    def test_broken_file_reports_its_parse_error(self):
        self.inst.item("broken.md", "---\nstatus: [open\n---\n\n# B\n")
        self.assertIn("does not parse",
                      self.items()["broken"]["needs_repair"])

    def test_top_level_flow_mapping_renders_as_needs_repair(self):
        # Valid YAML, unspliceable shape: keys share a line, so the
        # adapter must still RENDER it (FM-8) with the reason that sends
        # the user to the raw editor.
        self.inst.item("flow.md", "---\n{a: 1, b: 2}\n---\n\n# F\n")
        reason = self.items()["flow"]["needs_repair"]
        self.assertIn("flow-style mapping", reason)
        self.assertEqual(self.items()["flow"]["label"], "flow")  # stem


class LocationTest(BacklogCase):

    def test_resolved_in_root_is_a_mismatch(self):
        self.inst.item("stray.md", fixture.item_text("resolved"))
        self.assertTrue(self.items()["stray"]["location_mismatch"])

    def test_dropped_in_root_is_a_mismatch(self):
        self.inst.item("stray.md", fixture.item_text("dropped"))
        self.assertTrue(self.items()["stray"]["location_mismatch"])

    def test_open_in_a_status_folder_is_a_mismatch(self):
        self.inst.item("resolved/live.md", fixture.item_text("open"))
        self.assertTrue(self.items()["resolved/live"]["location_mismatch"])

    def test_promoted_in_root_is_the_norm_not_a_mismatch(self):
        # D11: the UI owns placement only for the statuses it writes.
        self.inst.item("gone.md", fixture.item_text(
            "promoted", extra=["promoted_to: GC-009"]))
        self.inst.item("sup.md", fixture.item_text(
            "superseded", extra=["superseded_by: other"]))
        items = self.items()
        self.assertFalse(items["gone"]["location_mismatch"])
        self.assertFalse(items["sup"]["location_mismatch"])

    def test_items_in_their_own_folder_agree(self):
        self.inst.item("resolved/done.md", fixture.item_text("resolved"))
        self.inst.item("dropped/nope.md", fixture.item_text("dropped"))
        self.inst.item("live.md", fixture.item_text("open"))
        for item in self.items().values():
            self.assertFalse(item["location_mismatch"], item["key"])


class RelatedTest(BacklogCase):

    def test_single_match_resolves_ok_across_folders(self):
        self.inst.item("alpha.md",
                       fixture.item_text(extra=["related: [beta, gamma.md]"]))
        self.inst.item("beta.md", fixture.item_text())
        self.inst.item("resolved/gamma.md", fixture.item_text("resolved"))
        rel = self.items()["alpha"]["related"]
        self.assertEqual([r["state"] for r in rel], ["ok", "ok"])
        self.assertEqual([r["target"] for r in rel],
                         ["beta", "resolved/gamma"])

    def test_no_match_is_dangling(self):
        self.inst.item("alpha.md",
                       fixture.item_text(extra=["related: [nowhere]"]))
        rel = self.items()["alpha"]["related"]
        self.assertEqual(rel, [{"name": "nowhere", "target": None,
                                "state": "dangling"}])

    def test_two_matches_are_ambiguous(self):
        self.inst.item("alpha.md",
                       fixture.item_text(extra=["related: [dup]"]))
        self.inst.item("dup.md", fixture.item_text())
        self.inst.item("dropped/dup.md", fixture.item_text("dropped"))
        rel = self.items()["alpha"]["related"]
        self.assertEqual(rel[0]["state"], "ambiguous")
        self.assertIsNone(rel[0]["target"])

    def test_scalar_related_is_accepted(self):
        self.inst.item("alpha.md", fixture.item_text(extra=["related: beta"]))
        self.inst.item("beta.md", fixture.item_text())
        self.assertEqual([r["name"] for r in self.items()["alpha"]["related"]],
                         ["beta"])

    def test_related_index_spans_terminal_folders(self):
        self.inst.item("alpha.md", fixture.item_text())
        self.inst.item("dropped/beta.md", fixture.item_text("dropped"))
        idx = backlog.read_collection(self.proj)["related_index"]
        self.assertEqual(idx, {"alpha": ["alpha"], "beta": ["dropped/beta"]})


class ItemPathTest(BacklogCase):

    def test_read_item_returns_none_for_a_missing_key(self):
        self.assertIsNone(backlog.read_item(self.proj, "nope"))
        self.assertIsNone(backlog.read_item(self.proj, "dropped/nope"))

    def test_read_item_reads_a_subfolder_key(self):
        self.inst.item("resolved/beta.md", fixture.item_text("resolved"))
        item = backlog.read_item(self.proj, "resolved/beta")
        self.assertEqual(item["key"], "resolved/beta")
        self.assertEqual(item["folder"], "resolved")

    def test_item_path_refuses_traversal_keys(self):
        # RefusedWrite, not ValueError: the refusal must map to a 400
        # like every other bad-input write refusal (critique r1 B2).
        for key in ("../secret", "a/../../b", "/etc/passwd"):
            self.assertRaises(write.RefusedWrite,
                              backlog.item_path, self.proj, key)

    def test_item_key_round_trips(self):
        p = self.inst.item("dropped/beta.md", fixture.item_text("dropped"))
        self.assertEqual(backlog.item_key(self.proj, p), "dropped/beta")


class TasksKindTest(fixture.FixtureCase):

    def test_reads_state_yaml_fields(self):
        self.inst.task("GC-100-thing",
                       "stage: build\nround: 2\nlane: full\nbar: solid\n"
                       "branch: operator/GC-100\n"
                       "gates:\n  scoping: true\n  design: true\n"
                       "  build: false\n")
        col = tasks.read_collection(self.proj)
        self.assertEqual([i["key"] for i in col["items"]], ["GC-100-thing"])
        item = col["items"][0]
        self.assertIsNone(item["needs_repair"])
        self.assertEqual(item["fields"], {
            "stage": "build", "round": 2, "lane": "full", "bar": "solid",
            "branch": "operator/GC-100", "gates": ["design", "scoping"]})

    def test_directory_without_state_yaml_is_not_a_task(self):
        (self.proj / "tasks" / "not-a-task").mkdir(parents=True)
        self.assertEqual(tasks.read_collection(self.proj)["items"], [])

    def test_broken_state_yaml_renders_as_needs_repair(self):
        self.inst.task("GC-101-broken", "stage: [build\n")
        item = tasks.read_item(self.proj, "GC-101-broken")
        self.assertIsNotNone(item["needs_repair"])
        self.assertIn("while parsing a flow sequence",
                      item["needs_repair"])
        self.assertNotIn("\n", item["needs_repair"])  # collapsed to one line
        self.assertEqual(item["fields"], {})

    def test_read_item_returns_none_for_a_missing_task(self):
        self.assertIsNone(tasks.read_item(self.proj, "nope"))

    def test_registry_maps_both_kinds(self):
        self.assertEqual(registry.KINDS,
                         {"backlog": backlog, "tasks": tasks})


if __name__ == "__main__":
    unittest.main()
