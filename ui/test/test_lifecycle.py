"""srv/lifecycle.py — every UI status change, as one unit.

D11 is the property under test: the UI writes and relocates ONLY the
statuses it owns (open/resolved/dropped). Any change that let a
promoted/superseded item be written or moved turns the untouched-pointer
cases red.
"""
import contextlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import lifecycle, schema, write  # noqa: E402
from srv.kinds import backlog  # noqa: E402


class LifecycleCase(fixture.FixtureCase):

    def sha(self, key):
        return backlog.read_item(self.proj, key)["sha"]

    def exists(self, rel):
        return (self.inst.backlog / rel).is_file()

    def refusal(self, *args, **kwargs):
        with self.assertRaises(write.RefusedWrite) as cm:
            lifecycle.act(self.proj, *args, **kwargs)
        return cm.exception.reason

    @contextlib.contextmanager
    def planted_after_read(self, rel):
        """Drop a file at `rel` the instant lifecycle finishes its read —
        the read-to-rename window, made deterministic."""
        real_read_item = backlog.read_item
        real_read_collection = backlog.read_collection

        def plant():
            backlog.read_item = real_read_item
            backlog.read_collection = real_read_collection
            self.inst.item(rel, fixture.item_text("dropped", title="twin"))

        def read_item(*a, **k):
            out = real_read_item(*a, **k)
            plant()
            return out

        def read_collection(*a, **k):
            out = real_read_collection(*a, **k)
            plant()
            return out

        backlog.read_item = read_item
        backlog.read_collection = read_collection
        try:
            yield
        finally:
            backlog.read_item = real_read_item
            backlog.read_collection = real_read_collection


class TransitionTableTest(unittest.TestCase):

    def test_the_ui_owns_exactly_the_d11_transitions(self):
        self.assertEqual(lifecycle.TRANSITIONS, {
            "resolve": ("open", "resolved"),
            "drop": ("open", "dropped"),
            "revive": ("dropped", "open")})

    def test_unknown_action_is_refused_and_lists_the_known_ones(self):
        with self.assertRaises(write.RefusedWrite) as cm:
            lifecycle.act("/nowhere", "k", "promote", "sha")
        self.assertIn("unknown lifecycle action 'promote'",
                      cm.exception.reason)
        self.assertIn("drop, resolve, revive", cm.exception.reason)


class ResolveTest(LifecycleCase):

    def setUp(self):
        LifecycleCase.setUp(self)
        self.inst.item("alpha.md", fixture.item_text(
            "open", priority="high", order=1000, title="Alpha"))

    def test_resolve_without_a_note_is_refused_and_writes_nothing(self):
        before = self.inst.read("alpha.md")
        for note in (None, "", "   \n  "):
            self.assertIn("resolution note",
                          self.refusal("alpha", "resolve",
                                       self.sha("alpha"), note=note),
                          repr(note))
        self.assertEqual(self.inst.read("alpha.md"), before)
        self.assertFalse(self.exists("resolved/alpha.md"))

    def test_resolve_moves_the_file_and_appends_the_resolution_section(self):
        r = lifecycle.act(self.proj, "alpha", "resolve", self.sha("alpha"),
                          note="fixed in GC-042")
        self.assertEqual(r["key"], "resolved/alpha")
        self.assertFalse(self.exists("alpha.md"))
        text = self.inst.read("resolved/alpha.md")
        self.assertIn("status: resolved\n", text)
        self.assertIn("priority: high\n", text)   # other fields untouched
        self.assertTrue(text.endswith("## Resolution\n\nfixed in GC-042\n"),
                        repr(text[-60:]))
        self.assertEqual(r["sha"], write.sha256_text(text))

    def test_resolve_keeps_an_inline_comment_on_the_status_line(self):
        self.inst.item("beta.md",
                       "---\nstatus: open   # hand-written\n---\n\n# Beta\n")
        lifecycle.act(self.proj, "beta", "resolve", self.sha("beta"),
                      note="done")
        self.assertIn("status: resolved   # hand-written",
                      self.inst.read("resolved/beta.md"))

    def test_resolve_of_a_non_open_item_is_refused(self):
        self.inst.item("done.md", fixture.item_text("resolved"))
        self.assertIn("resolve applies to open items only",
                      self.refusal("done", "resolve", self.sha("done"),
                                   note="again"))


class DropReviveTest(LifecycleCase):

    def test_drop_moves_to_dropped(self):
        self.inst.item("beta.md", fixture.item_text("open", priority="low"))
        r = lifecycle.act(self.proj, "beta", "drop", self.sha("beta"))
        self.assertEqual(r["key"], "dropped/beta")
        self.assertIn("status: dropped", self.inst.read("dropped/beta.md"))
        self.assertFalse(self.exists("beta.md"))

    def test_drop_appends_no_resolution_section(self):
        self.inst.item("beta.md", fixture.item_text("open", body="Body."))
        lifecycle.act(self.proj, "beta", "drop", self.sha("beta"))
        self.assertNotIn("## Resolution", self.inst.read("dropped/beta.md"))

    def test_revive_returns_to_the_root_and_clears_order(self):
        self.inst.item("dropped/old.md", fixture.item_text(
            "dropped", priority="low", order=500))
        r = lifecycle.act(self.proj, "dropped/old", "revive",
                          self.sha("dropped/old"))
        self.assertEqual(r["key"], "old")
        text = self.inst.read("old.md")
        self.assertIn("status: open", text)
        self.assertNotIn("order", text)
        self.assertIn("priority: low", text)
        self.assertFalse(self.exists("dropped/old.md"))

    def test_revive_of_an_open_item_is_refused(self):
        self.inst.item("live.md", fixture.item_text("open"))
        self.assertIn("revive applies to dropped items only",
                      self.refusal("live", "revive", self.sha("live")))

    def test_drop_of_a_promoted_item_is_refused_and_leaves_it_in_place(self):
        self.inst.item("gone.md", fixture.item_text(
            "promoted", extra=["promoted_to: GC-009"]))
        before = self.inst.read("gone.md")
        self.assertIn("drop applies to open items only",
                      self.refusal("gone", "drop", self.sha("gone")))
        self.assertEqual(self.inst.read("gone.md"), before)
        self.assertTrue(self.exists("gone.md"))

    def test_resolve_of_a_superseded_item_is_refused(self):
        self.inst.item("sup.md", fixture.item_text(
            "superseded", extra=["superseded_by: other"]))
        before = self.inst.read("sup.md")
        self.assertIn("'superseded'",
                      self.refusal("sup", "resolve", self.sha("sup"),
                                   note="x"))
        self.assertEqual(self.inst.read("sup.md"), before)


class GuardTest(LifecycleCase):

    def test_stale_base_sha_raises_stale_and_writes_nothing(self):
        self.inst.item("alpha.md", fixture.item_text("open"))
        before = self.inst.read("alpha.md")
        with self.assertRaises(write.Stale) as cm:
            lifecycle.act(self.proj, "alpha", "drop", "deadbeef")
        self.assertEqual(cm.exception.current_sha, self.sha("alpha"))
        self.assertEqual(self.inst.read("alpha.md"), before)
        self.assertTrue(self.exists("alpha.md"))

    def test_missing_item_is_a_tombstone(self):
        self.assertRaises(write.Tombstone, lifecycle.act,
                          self.proj, "ghost", "drop", "sha")

    def test_duplicate_identity_blocks_the_transition(self):
        self.inst.item("dup.md", fixture.item_text("open"))
        self.inst.item("dropped/dup.md", fixture.item_text("dropped"))
        self.assertIn("duplicate identity",
                      self.refusal("dup", "drop", self.sha("dup")))
        self.assertTrue(self.exists("dup.md"))

    def test_collision_on_the_destination_name(self):
        # A destination that ALREADY exists when the read happens is
        # duplicate identity (refused above), so Collision is reachable
        # only in the window between the read and the rename. Planting
        # the twin inside the read is that window, deterministically.
        self.inst.item("alpha.md", fixture.item_text("open"))
        sha = self.sha("alpha")
        with self.planted_after_read("dropped/alpha.md"):
            with self.assertRaises(lifecycle.Collision) as cm:
                lifecycle.act(self.proj, "alpha", "drop", sha)
        self.assertTrue(cm.exception.target.endswith("dropped/alpha.md"))
        self.assertTrue(self.exists("alpha.md"))  # source not clobbered


class NormalizeTest(LifecycleCase):

    def test_moves_only_ui_owned_mismatches(self):
        self.inst.item("stray.md", fixture.item_text("resolved"))
        self.inst.item("wrong.md", fixture.item_text("dropped"))
        self.inst.item("resolved/live.md", fixture.item_text("open"))
        self.inst.item("gone.md", fixture.item_text(
            "promoted", extra=["promoted_to: GC-009"]))
        self.inst.item("sup.md", fixture.item_text(
            "superseded", extra=["superseded_by: other"]))
        r = lifecycle.normalize(self.proj)
        self.assertEqual(sorted(r["moved"]),
                         [["resolved/live", "live"],
                          ["stray", "resolved/stray"],
                          ["wrong", "dropped/wrong"]])
        self.assertEqual(r["conflicts"], [])
        # gc-stamped statuses stayed exactly where they were (D11)
        self.assertTrue(self.exists("gone.md"))
        self.assertTrue(self.exists("sup.md"))

    def test_is_idempotent(self):
        self.inst.item("stray.md", fixture.item_text("resolved"))
        lifecycle.normalize(self.proj)
        self.assertEqual(lifecycle.normalize(self.proj),
                         {"moved": [], "conflicts": []})

    def test_does_not_rewrite_content(self):
        text = fixture.item_text("resolved", priority="high")
        self.inst.item("stray.md", text)
        lifecycle.normalize(self.proj)
        self.assertEqual(self.inst.read("resolved/stray.md"), text)

    def test_skips_duplicate_identity_pairs_rather_than_conflicting(self):
        self.inst.item("twin.md", fixture.item_text("resolved"))
        self.inst.item("resolved/twin.md", fixture.item_text("resolved"))
        self.assertEqual(lifecycle.normalize(self.proj),
                         {"moved": [], "conflicts": []})
        self.assertTrue(self.exists("twin.md"))

    def test_repairs_the_crash_window(self):
        # Status written, move interrupted: the item still renders under
        # its status, and normalize finishes the job.
        self.inst.item("crashy.md", fixture.item_text("dropped"))
        item = backlog.read_item(self.proj, "crashy")
        self.assertEqual(item["status"], "dropped")
        self.assertTrue(item["location_mismatch"])
        r = lifecycle.normalize(self.proj)
        self.assertEqual(r["moved"], [["crashy", "dropped/crashy"]])
        self.assertTrue(self.exists("dropped/crashy.md"))

    def test_reports_a_collision_instead_of_clobbering(self):
        self.inst.item("stray.md", fixture.item_text("resolved"))
        with self.planted_after_read("resolved/stray.md"):
            r = lifecycle.normalize(self.proj)
        self.assertEqual(r, {"moved": [], "conflicts": ["stray"]})
        self.assertTrue(self.exists("stray.md"))


class StatusFolderTest(unittest.TestCase):

    def test_folders_exist_for_ui_written_statuses_only(self):
        for status in schema.UI_WRITTEN_STATUSES:
            self.assertIsNotNone(schema.status_folder(status), status)
        for status in ("promoted", "superseded"):
            self.assertIsNone(schema.status_folder(status), status)

    def test_open_maps_to_the_backlog_root(self):
        self.assertEqual(schema.status_folder("open"), "")
        self.assertEqual(schema.status_folder("resolved"), "resolved")
        self.assertEqual(schema.status_folder("dropped"), "dropped")


if __name__ == "__main__":
    unittest.main()
