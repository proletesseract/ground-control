"""srv/schema.py — the UI's owned vocabulary — plus the layering greps.

Two jobs. First, that the vocabulary is gclib's and not a second copy:
every enum below must BE the engine's tuple, so a status added to gclib
shows up here without an edit. Second, the discipline the design's AC14
states as a layering contract — routing opens no files, the status-folder
mapping lives in exactly one module, the frontend fetches from one module
— asserted by reading the source as text, because those are properties of
where code lives and no runtime check can see them.
"""
import json
import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import rank, schema, write  # noqa: E402
from srv.kinds import backlog  # noqa: E402
import gclib  # noqa: E402  (importing srv performed the lib/ bootstrap)

SRV = Path(fixture.UI) / "srv"
FRONTEND_SRC = Path(fixture.UI) / "frontend" / "src"
FIXTURE = FRONTEND_SRC / "schema.fixture.json"


def srv_sources():
    return sorted(SRV.rglob("*.py"))


def code_only(path):
    """A module's source with comments and string literals blanked out.

    The layering greps need this: srv/api.py's own docstring SAYS
    "opens NO files" and names `open()`/`read_text` as the things a grep
    must not find, so a raw text search matches the promise instead of a
    violation.
    """
    import io
    import tokenize
    source = path.read_text(encoding="utf-8")
    out = []
    readline = io.StringIO(source).readline
    for tok in tokenize.generate_tokens(readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        out.append(tok.string)
    return "\n".join(out)


class VocabularyTest(unittest.TestCase):

    def test_enums_are_gclibs_own_tuples(self):
        self.assertEqual(schema.STATUSES, tuple(gclib.BACKLOG_STATUSES))
        self.assertEqual(schema.TERMINAL_STATUSES,
                         tuple(gclib.BACKLOG_ALL_TERMINAL))
        self.assertEqual(schema.POINTER_FIELDS,
                         dict(gclib.BACKLOG_POINTER_FIELDS))
        # Minus the internal routed key: the UI offers exactly what
        # `gc backlog add --lane` accepts.
        self.assertEqual(schema.LANES, tuple(
            l for l in gclib.LANES if l != gclib.ROUTED_LANE))
        self.assertNotIn(gclib.ROUTED_LANE, schema.LANES)
        self.assertEqual(schema.BARS, tuple(gclib.BARS))

    def test_writable_fields_exclude_status_and_the_pointer_fields(self):
        pointers = tuple(gclib.BACKLOG_POINTER_FIELDS.values())
        for field in ("status",) + pointers:
            self.assertIn(field, schema.ALL_FIELDS, field)
            self.assertNotIn(field, schema.WRITABLE_FIELDS, field)

    def test_writable_fields_are_everything_else(self):
        self.assertEqual(
            set(schema.ALL_FIELDS) - set(schema.WRITABLE_FIELDS),
            {schema.F_STATUS, schema.F_PROMOTED_TO, schema.F_SUPERSEDED_BY})

    def test_field_tiers_do_not_overlap(self):
        tiers = (schema.REQUIRED_FIELDS, schema.RECOMMENDED_FIELDS,
                 schema.OPTIONAL_FIELDS)
        self.assertEqual(len(schema.ALL_FIELDS),
                         len(set(schema.ALL_FIELDS)))
        self.assertEqual(sum(len(t) for t in tiers),
                         len(set(schema.ALL_FIELDS)))

    def test_ui_written_statuses_are_real_statuses(self):
        for status in schema.UI_WRITTEN_STATUSES:
            self.assertIn(status, schema.STATUSES, status)

    def test_status_folders_exist_for_ui_written_statuses_only(self):
        for status in schema.STATUSES:
            folder = schema.status_folder(status)
            if status in schema.UI_WRITTEN_STATUSES:
                self.assertIsNotNone(folder, status)
            else:
                self.assertIsNone(folder, status)
        # the statuses gc stamps, named explicitly
        self.assertIsNone(schema.status_folder("promoted"))
        self.assertIsNone(schema.status_folder("superseded"))
        self.assertIsNone(schema.status_folder("nonsense"))

    def test_other_band_is_not_a_priority_band(self):
        self.assertNotIn(schema.OTHER_BAND, schema.PRIORITY_BANDS)
        self.assertEqual(schema.ALL_BANDS,
                         schema.PRIORITY_BANDS + (schema.OTHER_BAND,))

    def test_readiness_default_is_a_readiness_value(self):
        self.assertIn(schema.READINESS_DEFAULT, schema.READINESS_VALUES)

    def test_order_format_re_accepts_plain_decimals_only(self):
        rx = re.compile(schema.ORDER_FORMAT_RE)
        for good in ("0", "1000", "1000.5", "0.5"):
            self.assertTrue(rx.match(good), good)
        for bad in ("5e-07", "-1", "1e3", "+1", "1.", ".5", "1000.5.5"):
            self.assertFalse(rx.match(bad), bad)

    def test_governance_names_are_excluded_case_insensitively(self):
        for name in ("TEMPLATE.md", "template.md", "README.md", "readme.MD",
                     "_notes.md"):
            self.assertTrue(schema.is_non_item_name(name), name)
        for name in ("real-item.md", "templates.md", "readme-notes.md"):
            self.assertFalse(schema.is_non_item_name(name), name)


class SchemaBlockTest(unittest.TestCase):
    """The client's ENTIRE field vocabulary ships here — the frontend
    hardcodes no field name, so anything it needs must be in this dict."""

    def setUp(self):
        self.block = schema.schema_block()

    def test_is_json_serializable(self):
        import json
        self.assertEqual(json.loads(json.dumps(self.block)), self.block)

    def test_carries_the_field_tiers(self):
        self.assertEqual(self.block["fields"], {
            "required": list(schema.REQUIRED_FIELDS),
            "recommended": list(schema.RECOMMENDED_FIELDS),
            "optional": list(schema.OPTIONAL_FIELDS)})

    def test_carries_every_enum_the_widgets_need(self):
        self.assertEqual(self.block["enums"], {
            "status": list(schema.STATUSES),
            "lane": list(schema.LANES),
            "bar": list(schema.BARS),
            "readiness": list(schema.READINESS_VALUES)})

    def test_carries_bands_defaults_and_the_ui_written_set(self):
        self.assertEqual(self.block["bands"], list(schema.ALL_BANDS))
        self.assertEqual(self.block["priority_bands"],
                         list(schema.PRIORITY_BANDS))
        self.assertEqual(self.block["other_band"], schema.OTHER_BAND)
        self.assertEqual(self.block["readiness_default"],
                         schema.READINESS_DEFAULT)
        self.assertEqual(self.block["terminal_statuses"],
                         list(schema.TERMINAL_STATUSES))
        self.assertEqual(self.block["pointer_fields"], schema.POINTER_FIELDS)
        self.assertEqual(self.block["ui_written_statuses"],
                         list(schema.UI_WRITTEN_STATUSES))

    def test_carries_the_write_roles(self):
        # The three keys the client reads its WRITE policy off — the ones
        # review r1 found untested (finding 1).
        self.assertEqual(self.block["editable_fields"],
                         [f for f in schema.WRITABLE_FIELDS
                          if f != schema.F_ORDER])
        self.assertEqual(self.block["lifecycle_actions"],
                         {"open": ["drop", "resolve"], "dropped": ["revive"]})
        self.assertEqual(self.block["rankable_statuses"],
                         list(schema.RANKABLE_STATUSES))

    @unittest.skipUnless(FRONTEND_SRC.is_dir(),
                         "frontend/src does not exist yet")
    def test_the_frontend_fixture_is_the_real_block(self):
        # rank.test.ts asserts against this file, so it must be what the
        # server EMITS, not what a test author believes it emits (review
        # r1 finding 1: a hand-written fixture said ["open"] while the
        # server shipped ["open", "promoted"]). Regenerate with:
        #   python3 ui/test/test_schema.py --write-fixture
        on_disk = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, json.loads(json.dumps(self.block)),
                         "%s is stale — regenerate it (see comment)"
                         % FIXTURE.name)


class RankableStatusesAgreeTest(fixture.FixtureCase):
    """The block's rankable set is BEHAVIOUR, not a mirror: every status
    the engine knows ranks iff the block says it does. A constant-equality
    test passes whether or not rank.py agrees; this one is the test that
    would have caught review r1 finding 1."""

    def test_rank_drop_refuses_exactly_the_statuses_the_block_omits(self):
        rankable = schema.schema_block()["rankable_statuses"]
        for status in schema.STATUSES:
            with self.subTest(status=status):
                self.inst.clear_backlog()
                self.inst.item("x.md", fixture.item_text(
                    status, priority="high", order=1000))
                item = backlog.read_item(self.proj, "x")
                self.assertEqual(item["status"], status)  # not vacuous
                try:
                    rank.rank_drop(self.proj, "x", "high", None, None,
                                   item["sha"])
                    refused = False
                except write.RefusedWrite as e:
                    self.assertIn("items rank", e.reason)
                    refused = True
                self.assertEqual(refused, status not in rankable)


class LayeringTest(unittest.TestCase):
    """Where code LIVES — greps, because that is the only lens that sees
    it. Each of these turns red the moment the layer is crossed."""

    def test_api_opens_no_files(self):
        source = code_only(SRV / "api.py")
        for needle in ("open(", "read_text", "write_text", "Path("):
            self.assertNotIn(needle, source,
                             "srv/api.py routes; it must not do file I/O "
                             "(%s)" % needle)

    def test_the_status_folder_map_exists_in_schema_py_only(self):
        owners = [p.name for p in srv_sources()
                  if "_STATUS_FOLDERS" in code_only(p)]
        self.assertEqual(owners, ["schema.py"])

    def test_status_folder_names_are_literals_in_schema_py_only(self):
        # `"resolved"` / `"dropped"` as FOLDER names belong to the mapping.
        # Other modules may name the STATUSES (lifecycle's transition
        # table does), so this asserts the mapping's own literal shape.
        literal = re.compile(r"""["'](resolved|dropped)["']\s*:""")
        owners = [p.name for p in srv_sources()
                  if literal.search(p.read_text(encoding="utf-8"))
                  and p.name != "__init__.py"]
        self.assertEqual(owners, ["schema.py"])

    def test_srv_modules_import_gclib_only_through_the_package_bootstrap(self):
        # `from . import _LIB` (or the package's own __init__) must precede
        # any `import gclib`, so no module resolves gclib off the served
        # data tree.
        for path in srv_sources():
            source = path.read_text(encoding="utf-8")
            if "import gclib" not in source:
                continue
            self.assertIn("_LIB", source, path.name)
            self.assertLess(source.index("_LIB"), source.index("import gclib"),
                            path.name)

    @unittest.skipUnless(FRONTEND_SRC.is_dir(),
                         "frontend/src does not exist yet")
    def test_frontend_schema_literals_are_the_declared_exemptions_only(self):
        """The grep srv/schema.py's docstring promises (critique r1 B3):
        no schema field name, status, band, readiness, lane or bar value
        appears as an exact quoted literal in frontend src outside the
        exemption table below. The scan is text, not a TS parse —
        comments count — so each exemption names a file's FULL allowed
        set, and the assertion is two-sided: an undeclared literal fails,
        and a stale exemption (word no longer present) fails too.
        Test files are excluded: fixtures legitimately spell server
        vocabulary to assert against it.
        """
        words = (set(schema.ALL_FIELDS) | set(schema.STATUSES)
                 | set(schema.TERMINAL_STATUSES)
                 | set(schema.PRIORITY_BANDS) | {schema.OTHER_BAND}
                 | set(schema.READINESS_VALUES) | set(schema.LANES)
                 | set(schema.BARS))
        exempt = {
            # CREATED_FIELD/LANE_FIELD (documented in-file: the schema
            # block enumerates fields but no role key names which field
            # is the lane/created) + the sort MODES named after them.
            "rank.ts": {"created", "lane"},
            # Display labels ("status", "order" — rank is drag-owned),
            # a CSS class name, and a comment mentioning readiness.
            "views/ItemView.tsx": {"status", "order", "related",
                                   "readiness"},
            # An aria-label, the dim-draft row style (keyed to the
            # VALUE draft, not to write policy), and the pre-schema
            # fallback for other_band + a comment naming the band.
            "views/BacklogView.tsx": {"readiness", "draft", "other"},
        }
        for path in sorted(FRONTEND_SRC.rglob("*.ts*")):
            if ".test." in path.name:
                continue
            rel = str(path.relative_to(FRONTEND_SRC))
            text = path.read_text(encoding="utf-8")
            found = {w for w in words
                     if re.search(r"""["']%s["']""" % re.escape(w), text)}
            allowed = exempt.get(rel, set())
            self.assertEqual(
                found - allowed, set(),
                "%s: undeclared schema literal(s) — consume the schema "
                "block instead, or declare the exemption here" % rel)
            self.assertEqual(
                allowed - found, set(),
                "%s: stale exemption(s) — the literal is gone, so the "
                "exemption should go too" % rel)

    @unittest.skipUnless(FRONTEND_SRC.is_dir(),
                         "frontend/src does not exist yet")
    def test_the_frontend_fetches_only_from_api_ts(self):
        # `fetch(` as its own identifier — `poll.refetch()` in a view is
        # a call INTO api.ts, which is the arrangement this pins.
        call = re.compile(r"(?<![\w.$])fetch\s*\(")
        callers = sorted(
            str(p.relative_to(FRONTEND_SRC))
            for p in FRONTEND_SRC.rglob("*.ts*")
            if call.search(p.read_text(encoding="utf-8")))
        self.assertEqual(callers, ["api.ts"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-fixture"]:
        FIXTURE.write_text(json.dumps(schema.schema_block(), indent=2) + "\n",
                           encoding="utf-8")
        print("wrote %s" % FIXTURE)
    else:
        unittest.main()
