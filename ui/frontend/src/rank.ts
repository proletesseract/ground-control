/**
 * List logic — which rows show, in what order, and what a drop means.
 * Kept pure so vitest can hold it to being exactly right.
 *
 * D12 line: none of this decides anything the SERVER decides. There are
 * no ordinals computed here. `dropAnchors` reports where the user
 * dropped in terms of the neighbours the user could SEE; the server
 * re-reads the band under its lock, validates those anchors against the
 * true membership and does the arithmetic (rank.py). `sortItems`'s
 * "rank" mode mirrors rank.band_members' ORDER so the anchors we send
 * name the same positions the server will find — a mirror, not a
 * second implementation.
 */
import type { Item, SchemaBlock } from "./types";

/** The D7 tiebreak field. Not in the schema block (which enumerates
 * fields, not roles), so it is spelled here to match rank.py's
 * `schema.F_CREATED` — the one client-side field-name literal, and the
 * comment is the reason it is allowed. */
export const CREATED_FIELD = "created";

/** The lane field name — spelled here for the same reason as
 * CREATED_FIELD: the schema block enumerates fields and enums, not
 * roles, and there is no role key that says which one carries the lane.
 * Its VALUES are never spelled — they come from `enums[LANE_FIELD]`. */
export const LANE_FIELD = "lane";

export type SortMode = "rank" | "name" | "created" | "lane";

export const SORT_MODES: { mode: SortMode; label: string }[] = [
  { mode: "rank", label: "rank" },
  { mode: "name", label: "name" },
  { mode: "created", label: "created" },
  { mode: "lane", label: "lane" },
];

export interface DropAnchors {
  preceding: string | null;
  following: string | null;
}

/**
 * The neighbours of the dropped position, AS DISPLAYED.
 *
 * `displayedKeys` is the list the user was looking at and INCLUDES the
 * dragged key at `fromIndex`; `toIndex` is @dnd-kit's destination index
 * in the post-move array (arrayMove semantics). Null means "the user
 * claims this is the band extreme" — which the server validates against
 * the true extreme rather than trusting.
 */
export function dropAnchors(
  displayedKeys: string[],
  fromIndex: number,
  toIndex: number,
): DropAnchors {
  const without = displayedKeys.slice();
  const [dragged] = without.splice(fromIndex, 1);
  if (dragged === undefined) {
    return { preceding: null, following: null };
  }
  const at = Math.max(0, Math.min(toIndex, without.length));
  return {
    preceding: at > 0 ? without[at - 1] : null,
    following: at < without.length ? without[at] : null,
  };
}

export function createdOf(item: Item): string {
  const raw = item.fields[CREATED_FIELD];
  return raw === undefined || raw === null ? "" : String(raw);
}

export function laneOf(item: Item): string {
  const raw = item.fields[LANE_FIELD];
  return raw === undefined || raw === null ? "" : String(raw);
}

function byName(a: Item, b: Item): number {
  return a.label.localeCompare(b.label, undefined, { sensitivity: "base" })
    || a.filename.localeCompare(b.filename);
}

/**
 * Rank order, mirroring rank.band_members (D7) EXACTLY: ranked members
 * by `order` ascending, then unranked members by (created, filename).
 * The ranked half carries no second key on purpose — band_members sorts
 * ranked rows on `order` alone, and Python's sort and JS's are both
 * stable, so equal orders keep the server's payload order in both. A
 * filename tiebreak here would be a THIRD ordering, and the anchors we
 * send would name positions the server does not have.
 */
function byRank(items: Item[]): Item[] {
  const ranked = items.filter((i) => i.order !== null);
  const unranked = items.filter((i) => i.order === null);
  ranked.sort((a, b) => (a.order as number) - (b.order as number));
  unranked.sort((a, b) => createdOf(a).localeCompare(createdOf(b))
    || a.filename.localeCompare(b.filename));
  return ranked.concat(unranked);
}

/** Non-mutating; the input array is never reordered in place. */
export function sortItems(items: Item[], mode: SortMode): Item[] {
  const copy = items.slice();
  if (mode === "rank") return byRank(copy);
  if (mode === "name") return copy.sort(byName);
  if (mode === "lane") {
    // Lanes group alphabetically — the schema enumerates lane values but
    // states no order over them, so inventing one here would be a policy
    // this file does not own. Laneless items sort last.
    return copy.sort((a, b) => {
      const la = laneOf(a);
      const lb = laneOf(b);
      if (la === lb) return byName(a, b);
      if (!la) return 1;
      if (!lb) return -1;
      return la.localeCompare(lb);
    });
  }
  // created: newest first, undated last (a missing date sorts to "").
  return copy.sort((a, b) => {
    const ca = createdOf(a);
    const cb = createdOf(b);
    if (ca === cb) return byName(a, b);
    if (!ca) return 1;
    if (!cb) return -1;
    return cb.localeCompare(ca);
  });
}

/** Client-side text search over label, key/filename and body (AC3;
 * fine at this collection size — the escape hatch is a server search
 * param behind the same api.ts call). */
export function matchesSearch(item: Item, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return (
    item.label.toLowerCase().includes(q)
    || item.key.toLowerCase().includes(q)
    || item.filename.toLowerCase().includes(q)
    || item.body.toLowerCase().includes(q)
  );
}

/** The needs-repair tab. Not a status — a leading space keeps it out of
 * the status namespace the schema's enum owns. */
export const REPAIR_TAB = " needs-repair";

/** The catch-all tab. An item's `status` is whatever is on disk: legacy
 * vocabulary the engine still reads (`done`), or a typo. Tabs built from
 * the enum alone make those rows unreachable in every tab — visible
 * nowhere, which AC2 forbids. This tab is where they land; the leading
 * space keeps it out of the status namespace, as REPAIR_TAB does. */
export const UNRECOGNIZED_TAB = " unrecognized";

/** The readiness filter's neutral position. Its other values are the
 * schema's readiness enum, never literals (see `readinessEnum`). */
export const READINESS_ALL = "all";

/** The lane filter's neutral position; its other values are the
 * schema's lane enum. */
export const LANE_ALL = "all";

/**
 * The status tabs, in order: the schema's enum, then any terminal status
 * the enum does not already carry (`done` is terminal and legacy — a
 * live item can still hold it). Callers append REPAIR_TAB and
 * UNRECOGNIZED_TAB; those are not statuses.
 */
export function statusTabs(schema: SchemaBlock): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const status of [...(schema.enums.status ?? []),
                        ...(schema.terminal_statuses ?? [])]) {
    if (seen.has(status)) continue;
    seen.add(status);
    out.push(status);
  }
  return out;
}

export interface Filters {
  /** A status from `statusTabs`, or REPAIR_TAB / UNRECOGNIZED_TAB. */
  tab: string;
  query: string;
  /** READINESS_ALL, or a value from the readiness enum. */
  readiness: string;
  /** LANE_ALL, or a value from the lane enum. */
  lane: string;
}

/**
 * The filters compose — status (or needs-repair, or unrecognized) AND
 * readiness AND lane AND search — so "ready full-lane items in dropped/
 * mentioning containers" is one question, not four passes.
 *
 * `knownStatuses` is `statusTabs(schema)`: the only thing it decides is
 * what the catch-all tab catches.
 */
export function filterItems(
  items: Item[],
  filters: Filters,
  knownStatuses: string[],
): Item[] {
  return items.filter((item) => {
    let statusOk: boolean;
    if (filters.tab === REPAIR_TAB) {
      statusOk = Boolean(item.needs_repair);
    } else if (filters.tab === UNRECOGNIZED_TAB) {
      // A null status (an unparseable file) is unrecognized too.
      statusOk = item.status === null || !knownStatuses.includes(item.status);
    } else {
      statusOk = item.status === filters.tab;
    }
    if (!statusOk) return false;
    if (filters.readiness !== READINESS_ALL
      && item.readiness !== filters.readiness) return false;
    if (filters.lane !== LANE_ALL && laneOf(item) !== filters.lane) return false;
    return matchesSearch(item, filters.query);
  });
}

/**
 * Which field carries readiness, and its values — derived, not spelled.
 * The schema block enumerates fields and enums but not ROLES; the one
 * role it does state is `readiness_default`, and exactly one enum
 * contains that value. That enum is readiness.
 */
export function readinessEnum(
  schema: SchemaBlock,
): { field: string; values: string[] } | null {
  for (const [field, values] of Object.entries(schema.enums)) {
    if (values.includes(schema.readiness_default)) return { field, values };
  }
  return null;
}

/** Rows the server will accept a rank write for: a status the SERVER
 * calls rankable, parseable, and in a real priority band. Everything
 * else still RENDERS (AC2) — it just sits outside the sortable list, so
 * the anchors we send name exactly the members rank.band_members will
 * find. Which statuses rank is the server's policy, read off the schema
 * block, never re-derived here. */
export function isRankable(item: Item, schema: SchemaBlock): boolean {
  return item.status !== null
    && schema.rankable_statuses.includes(item.status)
    && !item.needs_repair
    && item.band !== schema.other_band;
}

/** Rows Normalize will actually move: misfiled AND parseable —
 * lifecycle.normalize skips needs-repair items (a file whose identity is
 * broken is never relocated). The banner counts these, so it never offers
 * a Normalize that moves nothing (build r2 gate: a duplicate-identity copy
 * in dropped/ raised the banner alone). A needs-repair row still shows its
 * own "misfiled" label. */
export function isNormalizable(item: Item): boolean {
  return item.location_mismatch && !item.needs_repair;
}
