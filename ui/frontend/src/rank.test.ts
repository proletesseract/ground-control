import { describe, expect, it } from "vitest";
import {
  LANE_ALL,
  READINESS_ALL,
  REPAIR_TAB,
  UNRECOGNIZED_TAB,
  dropAnchors,
  filterItems,
  isNormalizable,
  isRankable,
  matchesSearch,
  readinessEnum,
  sortItems,
  statusTabs,
} from "./rank";
import type { Item, SchemaBlock } from "./types";
import SERVER_SCHEMA from "./schema.fixture.json";

/** The schema block the server EMITS — generated from srv/schema.py
 * (`python3 ui/test/test_schema.py --write-fixture`) and asserted equal
 * to it by test_schema.py. Never hand-written: a hand-written copy said
 * rankable_statuses was ["open"] while the server shipped
 * ["open", "promoted"] (review r1 finding 1). */
const SCHEMA = SERVER_SCHEMA as SchemaBlock;

const TABS = statusTabs(SCHEMA);

function item(over: Partial<Item> & { key: string }): Item {
  return {
    filename: `${over.key}.md`,
    stem: over.key,
    folder: "",
    sha: "sha-" + over.key,
    label: over.key,
    fields: {},
    body: "",
    status: "open",
    pointer: null,
    band: "high",
    readiness: "draft",
    order: null,
    needs_repair: null,
    location_mismatch: false,
    related: [],
    ...over,
  };
}

describe("dropAnchors", () => {
  const keys = ["a", "b", "c", "d"];

  it("reports the neighbours around the destination", () => {
    // drag "a" (0) to index 2 of the post-move array: b, c, a, d
    expect(dropAnchors(keys, 0, 2)).toEqual({ preceding: "c", following: "d" });
  });

  it("null preceding means the top of the band", () => {
    expect(dropAnchors(keys, 3, 0)).toEqual({ preceding: null, following: "a" });
  });

  it("null following means the bottom of the band", () => {
    expect(dropAnchors(keys, 0, 3)).toEqual({ preceding: "d", following: null });
  });

  it("a no-op drag names the item's current neighbours", () => {
    expect(dropAnchors(keys, 1, 1)).toEqual({ preceding: "a", following: "c" });
  });

  it("clamps a destination past the end", () => {
    expect(dropAnchors(keys, 1, 99)).toEqual({ preceding: "d", following: null });
  });

  it("a single-item band claims both extremes", () => {
    expect(dropAnchors(["only"], 0, 0)).toEqual({
      preceding: null,
      following: null,
    });
  });

  it("an out-of-range source yields no anchors rather than nonsense", () => {
    expect(dropAnchors(keys, 9, 0)).toEqual({ preceding: null, following: null });
  });
});

describe("sortItems — rank mirrors rank.band_members", () => {
  const ranked1 = item({ key: "r1", order: 1000 });
  const ranked2 = item({ key: "r2", order: 500 });
  const unrankedOld = item({ key: "u-old", fields: { created: "2026-01-01" } });
  const unrankedNew = item({ key: "u-new", fields: { created: "2026-06-01" } });
  const unrankedNone = item({ key: "a-undated" });

  it("ranked ascending, then unranked by created then filename", () => {
    const out = sortItems(
      [unrankedNew, ranked1, unrankedNone, ranked2, unrankedOld],
      "rank",
    );
    expect(out.map((i) => i.key)).toEqual([
      "r2", "r1", "a-undated", "u-old", "u-new",
    ]);
  });

  it("does not mutate its input", () => {
    const input = [ranked1, ranked2];
    sortItems(input, "rank");
    expect(input.map((i) => i.key)).toEqual(["r1", "r2"]);
  });

  it("name sorts by label, case-insensitively", () => {
    const out = sortItems(
      [item({ key: "z", label: "Zebra" }), item({ key: "a", label: "apple" })],
      "name",
    );
    expect(out.map((i) => i.label)).toEqual(["apple", "Zebra"]);
  });

  it("created sorts newest first with undated items last", () => {
    const out = sortItems([unrankedOld, unrankedNone, unrankedNew], "created");
    expect(out.map((i) => i.key)).toEqual(["u-new", "u-old", "a-undated"]);
  });

  it("equal orders keep the server's payload order (N7)", () => {
    // band_members sorts ranked rows on `order` ALONE and Python's sort
    // is stable, so a tie holds the order the payload arrived in — a
    // filename tiebreak here would name positions the server does not
    // have. `z` before `a` on purpose.
    const out = sortItems(
      [item({ key: "z", order: 1000 }), item({ key: "a", order: 1000 })],
      "rank",
    );
    expect(out.map((i) => i.key)).toEqual(["z", "a"]);
  });

  it("lane groups alphabetically with laneless items last", () => {
    const out = sortItems([
      item({ key: "c" }),
      item({ key: "b", fields: { lane: "small" } }),
      item({ key: "a", fields: { lane: "full" } }),
    ], "lane");
    expect(out.map((i) => i.key)).toEqual(["a", "b", "c"]);
  });
});

describe("statusTabs", () => {
  it("is the union of the status enum and the terminal statuses", () => {
    expect(TABS).toEqual([
      "open", "promoted", "superseded", "resolved", "dropped", "done",
    ]);
  });

  it("keeps enum order and never repeats a status", () => {
    expect(TABS.length).toBe(new Set(TABS).size);
    expect(TABS[0]).toBe("open");
  });
});

describe("matchesSearch", () => {
  const it0 = item({
    key: "dropped/thing",
    label: "A Thing",
    body: "# A Thing\n\nmentions WIDGETS in the body",
  });

  it("matches the label case-insensitively", () => {
    expect(matchesSearch(it0, "a thing")).toBe(true);
  });

  it("matches the key/filename", () => {
    expect(matchesSearch(it0, "dropped/")).toBe(true);
  });

  it("matches body text", () => {
    expect(matchesSearch(it0, "widgets")).toBe(true);
  });

  it("an empty query matches everything", () => {
    expect(matchesSearch(it0, "   ")).toBe(true);
  });

  it("misses are misses", () => {
    expect(matchesSearch(it0, "nonsense")).toBe(false);
  });
});

describe("filterItems — status, readiness, lane and search compose", () => {
  const openDraft = item({
    key: "a", readiness: "draft", body: "alpha", fields: { lane: "full" },
  });
  const openReady = item({
    key: "b", readiness: "ready", body: "beta", fields: { lane: "small" },
  });
  const dropped = item({ key: "c", status: "dropped", readiness: "ready" });
  const broken = item({
    key: "d",
    status: null,
    needs_repair: "duplicate key 'status'",
  });
  const all = [openDraft, openReady, dropped, broken];
  const base = {
    tab: "open", query: "", readiness: READINESS_ALL, lane: LANE_ALL,
  };

  it("defaults to every open item", () => {
    expect(filterItems(all, base, TABS).map((i) => i.key)).toEqual(["a", "b"]);
  });

  it("filters by readiness within the status", () => {
    expect(filterItems(all, { ...base, readiness: "ready" }, TABS)
      .map((i) => i.key)).toEqual(["b"]);
    expect(filterItems(all, { ...base, readiness: "draft" }, TABS)
      .map((i) => i.key)).toEqual(["a"]);
  });

  it("filters by lane, and laneless items match no lane", () => {
    expect(filterItems(all, { ...base, lane: "full" }, TABS).map((i) => i.key))
      .toEqual(["a"]);
    expect(filterItems(all, { ...base, lane: "small" }, TABS).map((i) => i.key))
      .toEqual(["b"]);
    expect(filterItems(all, { tab: "dropped", query: "",
      readiness: READINESS_ALL, lane: "full" }, TABS)).toEqual([]);
  });

  it("readiness composes with a non-open status", () => {
    expect(filterItems(all, { ...base, tab: "dropped", readiness: "ready" },
      TABS).map((i) => i.key)).toEqual(["c"]);
    expect(filterItems(all, { ...base, tab: "dropped", readiness: "draft" },
      TABS)).toEqual([]);
  });

  it("readiness composes with search", () => {
    expect(filterItems(all, { ...base, readiness: "ready", query: "beta" },
      TABS).map((i) => i.key)).toEqual(["b"]);
    expect(filterItems(all, { ...base, readiness: "ready", query: "alpha" },
      TABS)).toEqual([]);
  });

  it("the repair tab crosses every status and ignores nothing else", () => {
    expect(filterItems(all, { ...base, tab: REPAIR_TAB }, TABS)
      .map((i) => i.key)).toEqual(["d"]);
    expect(filterItems(all, { ...base, tab: REPAIR_TAB, query: "duplicate" },
      TABS)).toEqual([]);  // search reads label/key/body, not the error text
  });
});

describe("no live item is invisible in every tab (R2)", () => {
  // The bug: tabs built from the status ENUM alone. `done` is legacy
  // vocabulary the engine still reads and the enum does not carry;
  // `nonsense` is a typo on disk. Both used to render nowhere.
  const legacy = item({ key: "legacy", status: "done" });
  const garbage = item({ key: "garbage", status: "nonsense" });
  const open = item({ key: "open-one" });
  const all = [legacy, garbage, open];
  const base = { query: "", readiness: READINESS_ALL, lane: LANE_ALL };

  function reachable(key: string): string[] {
    return [...TABS, UNRECOGNIZED_TAB, REPAIR_TAB].filter(
      (tab) => filterItems(all, { ...base, tab }, TABS)
        .some((i) => i.key === key));
  }

  it("a terminal status outside the enum has its own tab", () => {
    expect(TABS).toContain("done");
    expect(reachable("legacy")).toEqual(["done"]);
  });

  it("a status no list knows falls to the catch-all tab", () => {
    expect(TABS).not.toContain("nonsense");
    expect(reachable("garbage")).toEqual([UNRECOGNIZED_TAB]);
  });

  it("a known status is NOT swept into the catch-all", () => {
    expect(reachable("open-one")).toEqual(["open"]);
  });
});

describe("readinessEnum", () => {
  const schema = {
    enums: {
      status: ["open", "dropped"],
      lane: ["full", "small"],
      readiness: ["draft", "ready"],
    },
    readiness_default: "draft",
  } as unknown as SchemaBlock;

  it("finds the readiness field by the role the schema states", () => {
    expect(readinessEnum(schema)).toEqual({
      field: "readiness",
      values: ["draft", "ready"],
    });
  });

  it("reports nothing rather than guessing when no enum carries it", () => {
    const odd = { ...schema, readiness_default: "nope" } as SchemaBlock;
    expect(readinessEnum(odd)).toBeNull();
  });
});

describe("isRankable — the server's rankable statuses, not ours", () => {
  it("a rankable status, parseable, real band", () => {
    expect(isRankable(item({ key: "a" }), SCHEMA)).toBe(true);
  });

  it("excludes unrankable statuses, needs-repair and other-band rows", () => {
    expect(isRankable(item({ key: "a", status: "dropped" }), SCHEMA)).toBe(false);
    expect(isRankable(item({ key: "a", status: "promoted" }), SCHEMA)).toBe(false);
    expect(isRankable(item({ key: "a", status: "done" }), SCHEMA)).toBe(false);
    expect(isRankable(item({ key: "a", status: null }), SCHEMA)).toBe(false);
    expect(isRankable(item({ key: "a", needs_repair: "boom" }), SCHEMA)).toBe(false);
    expect(isRankable(item({ key: "a", band: "other" }), SCHEMA)).toBe(false);
  });

  it("follows the schema rather than the word 'open'", () => {
    const odd = { ...SCHEMA, rankable_statuses: ["dropped"] } as SchemaBlock;
    expect(isRankable(item({ key: "a" }), odd)).toBe(false);
    expect(isRankable(item({ key: "a", status: "dropped" }), odd)).toBe(true);
  });
});

describe("isNormalizable — what Normalize will actually move", () => {
  it("a parseable misfiled row", () => {
    expect(isNormalizable(item({ key: "a", location_mismatch: true }))).toBe(true);
  });

  it("not a needs-repair row, even misfiled (normalize skips those)", () => {
    // The build r2 gate case: a duplicate-identity copy in dropped/ is
    // misfiled AND needs repair — it must not raise the Normalize banner.
    expect(isNormalizable(item({
      key: "dropped/a", location_mismatch: true,
      needs_repair: "duplicate identity: 'a.md' exists in 2 places",
    }))).toBe(false);
  });

  it("not a row in the right folder", () => {
    expect(isNormalizable(item({ key: "a" }))).toBe(false);
  });
});
