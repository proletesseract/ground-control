"""srv/rank.py — Backlog.md's ordinal scheme, band-wise.

Two properties carry the module: the ANCHORS the client sent must still
be adjacent on disk (the thing that makes a drop onto a filtered list
safe), and every ordinal ever written must read back as a plain decimal
(FM-10 — PyYAML loads `5e-07` as a string). The 50-drop loop below is the
regression for the second: it drives the halving until the format
invariant would break and asserts a rebalance happened instead.
"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import rank, schema, write  # noqa: E402
from srv.kinds import backlog  # noqa: E402

_ORDER_LINE_RE = re.compile(r"(?m)^order:[ \t]*(.*?)[ \t]*$")


class RankCase(fixture.FixtureCase):

    def put(self, key, band="high", order=None, status="open", created=None):
        extra = [] if created is None else ["created: %s" % created]
        self.inst.item("%s.md" % key,
                       fixture.item_text(status, priority=band, order=order,
                                         extra=extra, title=key))

    def items(self):
        return backlog.read_collection(self.proj)["items"]

    def sha(self, key):
        return backlog.read_item(self.proj, key)["sha"]

    def order_of(self, key):
        return backlog.read_item(self.proj, key)["order"]

    def order_line(self, key):
        text = self.inst.read("%s.md" % key)
        m = _ORDER_LINE_RE.search(text)
        return None if m is None else m.group(1)

    def display(self, band="high"):
        return [i["key"] for i in rank.band_members(self.items(), band)]

    def drop(self, key, band="high", preceding=None, following=None):
        return rank.rank_drop(self.proj, key, band, preceding, following,
                              self.sha(key))


class BandMembersTest(RankCase):

    def test_ranked_ascending_then_unranked_by_created_then_filename(self):
        self.put("c", order=3000)
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("z-old", created="2026-01-01")
        self.put("m-new", created="2026-05-01")
        self.put("no-date")
        # unranked: created ascending, then (absent created sorts first as
        # "") filename
        self.assertEqual(self.display(),
                         ["a", "b", "c", "no-date", "z-old", "m-new"])

    def test_other_band_and_other_statuses_are_not_members(self):
        self.put("a", order=1000)
        self.put("weird", band="URGENT", order=500)
        self.put("closed", order=500, status="resolved")
        # promoted is NOT terminal in gclib, yet never ranks (review r1
        # finding 1) — so it is never a neighbour in the arithmetic either
        self.put("shipped", order=500, status="promoted")
        self.assertEqual(self.display(), ["a"])
        # "other" is a RENDER band — it lists, it just never ranks
        self.assertEqual(self.display(schema.OTHER_BAND), ["weird"])

    def test_needs_repair_members_are_excluded_from_the_arithmetic(self):
        self.put("a", order=1000)
        self.inst.item("broken.md",
                       "---\nstatus: open\npriority: high\norder: 1\n"
                       "order: 2\n---\n\n# broken\n")
        self.assertEqual(self.display(), ["a"])


class PlacementTest(RankCase):

    def test_empty_band_gets_the_step(self):
        self.put("a")
        r = rank.rank_drop(self.proj, "a", "high", None, None, self.sha("a"))
        self.assertFalse(r["announced"])
        self.assertEqual(self.order_of("a"), 1000.0)

    def test_midpoint(self):
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("x", order=5000)
        r = self.drop("x", preceding="a", following="b")
        self.assertFalse(r["announced"])
        self.assertEqual(r["changed"], [])
        self.assertEqual(self.order_of("x"), 1500.0)
        self.assertEqual(self.display(), ["a", "x", "b"])

    def test_top_drop_halves_the_first_ordinal(self):
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("x", order=5000)
        self.drop("x", preceding=None, following="a")
        self.assertEqual(self.order_of("x"), 500.0)
        self.assertEqual(self.display(), ["x", "a", "b"])

    def test_bottom_drop_appends_a_step(self):
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("x", order=500)
        self.drop("x", preceding="b", following=None)
        self.assertEqual(self.order_of("x"), 3000.0)
        self.assertEqual(self.display(), ["a", "b", "x"])

    def test_ordinals_are_written_in_plain_decimal_form(self):
        self.put("a", order=1000)
        self.put("x")
        self.drop("x", preceding="a", following=None)
        self.assertRegex(self.order_line("x"), schema.ORDER_FORMAT_RE)


class AnchorValidationTest(RankCase):

    def setUp(self):
        RankCase.setUp(self)
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("c", order=3000)
        self.put("x", order=4000)

    def conflict(self, **kwargs):
        with self.assertRaises(rank.RankConflict) as cm:
            self.drop("x", **kwargs)
        return cm.exception.reason

    def test_non_adjacent_anchors(self):
        self.assertIn("no longer adjacent",
                      self.conflict(preceding="a", following="c"))
        self.assertEqual(self.order_of("x"), 4000.0)  # nothing written

    def test_vanished_preceding_key(self):
        self.assertIn("no longer in the band",
                      self.conflict(preceding="ghost", following="a"))

    def test_vanished_following_key(self):
        self.assertIn("no longer adjacent",
                      self.conflict(preceding="a", following="ghost"))

    def test_claimed_top_that_is_not_the_top(self):
        self.assertIn("'b' is not at the top",
                      self.conflict(preceding=None, following="b"))

    def test_claimed_bottom_that_is_not_the_bottom(self):
        self.assertIn("'b' is not at the bottom",
                      self.conflict(preceding="b", following=None))

    def test_claimed_empty_band_that_is_not_empty(self):
        self.assertIn("band is not empty",
                      self.conflict(preceding=None, following=None))

    def test_reversed_anchors_are_refused(self):
        self.assertIn("no longer adjacent",
                      self.conflict(preceding="b", following="a"))


class BackfillTest(RankCase):

    def test_drop_next_to_an_unranked_neighbor_backfills_the_band(self):
        self.put("a", order=1000)
        self.put("u1")
        self.put("u2")
        self.put("x", order=5000)
        # display: a, x, u1, u2 -> drop x between u1 and u2
        self.assertEqual(self.display(), ["a", "x", "u1", "u2"])
        r = self.drop("x", preceding="u1", following="u2")
        self.assertTrue(r["announced"])
        self.assertEqual(sorted(r["changed"]), ["a", "u1", "u2"])
        self.assertEqual(self.display(), ["a", "u1", "x", "u2"])
        self.assertEqual([self.order_of(k) for k in ("a", "u1", "x", "u2")],
                         [1000.0, 2000.0, 3000.0, 4000.0])

    def test_backfill_leaves_every_ordinal_in_plain_decimal_form(self):
        self.put("a", order=1000)
        self.put("u1")
        self.put("x", order=5000)
        self.drop("x", preceding="u1", following=None)
        for key in ("a", "u1", "x"):
            self.assertRegex(self.order_line(key), schema.ORDER_FORMAT_RE)

    def test_appending_after_the_last_ranked_item_is_not_a_backfill(self):
        # prev ranked, next unranked -> plain append, no announcement
        self.put("a", order=1000)
        self.put("u1")
        self.put("x", order=5000)
        self.assertEqual(self.display(), ["a", "x", "u1"])
        r = self.drop("x", preceding="a", following="u1")
        self.assertFalse(r["announced"])
        self.assertEqual(self.order_of("x"), 2000.0)

    def test_a_rebalance_never_rewrites_a_file_outside_the_band(self):
        """AC5's blast radius: a backfill renumbers ITS band and nothing
        else. Byte-equality, not order-equality — a rewrite that
        happened to land the same ordinal would still have reflowed the
        file's comments and EOLs."""
        self.put("a", order=1000)
        self.put("u1")
        self.put("x", order=5000)
        self.inst.item("bystander.md",
                       "---\nstatus: open\npriority: low   # keep\n"
                       "order: 1000\n---\n\n# bystander\n")
        before = self.inst.read_bytes("bystander.md")
        r = self.drop("x", preceding="u1", following=None)
        self.assertTrue(r["announced"])  # a rebalance really did run
        self.assertNotIn("bystander", r["changed"])
        self.assertEqual(self.inst.read_bytes("bystander.md"), before)

    def test_epsilon_close_neighbors_rebalance(self):
        self.put("a", order=1000)
        self.put("b", order="1000.0000001")
        self.put("c", order=3000)
        self.put("x", order=5000)
        r = self.drop("x", preceding="a", following="b")
        self.assertTrue(r["announced"])
        self.assertEqual(sorted(r["changed"]), ["a", "b", "c"])
        self.assertEqual(self.display(), ["a", "x", "b", "c"])
        self.assertEqual([self.order_of(k) for k in ("a", "x", "b", "c")],
                         [1000.0, 2000.0, 3000.0, 4000.0])

    def test_fifty_top_drops_never_emit_an_invalid_ordinal(self):
        """Alternating top-drops halve the leading ordinal every time; the
        format invariant must trigger a rebalance long before the value
        prints as an exponent. Mutating rank._sane to drop the
        _format_ok() term turns this red on iteration ~24."""
        self.put("a", order=1000)
        self.put("b", order=2000)
        self.put("c", order=3000)
        rebalances = 0
        for n in range(50):
            order = self.display()
            key = order[-1]
            r = rank.rank_drop(self.proj, key, "high", None, order[0],
                               self.sha(key))
            rebalances += 1 if r["announced"] else 0
            self.assertEqual(self.display()[0], key, "iteration %d" % n)
            for member in ("a", "b", "c"):
                line = self.order_line(member)
                self.assertRegex(line, schema.ORDER_FORMAT_RE,
                                 "iteration %d, %s" % (n, member))
            orders = [self.order_of(k) for k in self.display()]
            self.assertEqual(orders, sorted(orders), "iteration %d" % n)
        self.assertGreater(rebalances, 0)


class RefusalTest(RankCase):

    def test_other_band_target_is_refused(self):
        self.put("x", band="high", order=1000)
        with self.assertRaises(write.RefusedWrite) as cm:
            self.drop("x", band=schema.OTHER_BAND)
        self.assertIn("not a rankable band", cm.exception.reason)

    def test_item_currently_in_the_other_band_is_refused(self):
        self.put("x", band="whatever")
        self.put("a", band="high", order=1000)
        with self.assertRaises(write.RefusedWrite) as cm:
            self.drop("x", band="high", preceding="a", following=None)
        self.assertIn("render-only", cm.exception.reason)

    def test_non_open_item_is_refused(self):
        self.put("x", order=1000, status="resolved")
        with self.assertRaises(write.RefusedWrite) as cm:
            self.drop("x")
        self.assertIn("only open items rank", cm.exception.reason)
        self.assertIn("'resolved'", cm.exception.reason)

    def test_needs_repair_item_is_refused(self):
        self.inst.item("broken.md",
                       "---\nstatus: open\npriority: high\norder: 1\n"
                       "order: 2\n---\n\n# broken\n")
        _, sha = write.read_current(str(self.inst.backlog / "broken.md"))
        with self.assertRaises(write.RefusedWrite) as cm:
            rank.rank_drop(self.proj, "broken", "high", None, None, sha)
        self.assertIn("needs repair", cm.exception.reason)

    def test_missing_item_is_a_tombstone(self):
        self.assertRaises(write.Tombstone, rank.rank_drop,
                          self.proj, "ghost", "high", None, None, "x")

    def test_stale_base_sha_raises_stale(self):
        self.put("a", order=1000)
        self.put("x", order=2000)
        stale = self.sha("x")
        write.update(str(self.inst.backlog / "x.md"), stale,
                     {"lane": "small"})
        with self.assertRaises(write.Stale) as cm:
            rank.rank_drop(self.proj, "x", "high", "a", None, stale)
        self.assertEqual(cm.exception.current_sha, self.sha("x"))
        self.assertEqual(self.order_of("x"), 2000.0)  # nothing moved


class CrossBandTest(RankCase):

    def test_cross_band_drop_writes_the_new_priority(self):
        self.put("x", band="high", order=1000)
        self.put("a", band="low", order=1000)
        r = self.drop("x", band="low", preceding=None, following="a")
        self.assertFalse(r["announced"])
        text = self.inst.read("x.md")
        self.assertIn("priority: low", text)
        self.assertEqual(self.order_of("x"), 500.0)
        self.assertEqual(self.display("low"), ["x", "a"])
        self.assertEqual(self.display("high"), [])

    def test_cross_band_drop_keeps_an_inline_comment_on_the_priority(self):
        self.inst.item("x.md",
                       "---\nstatus: open\npriority: high   # keep me\n"
                       "order: 1000\n---\n\n# x\n")
        self.put("a", band="low", order=1000)
        self.drop("x", band="low", preceding=None, following="a")
        self.assertIn("priority: low   # keep me", self.inst.read("x.md"))


if __name__ == "__main__":
    unittest.main()
