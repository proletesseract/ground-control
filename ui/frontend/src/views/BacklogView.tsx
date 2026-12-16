/**
 * The backlog list: status tabs, band sections, drag-to-rank.
 *
 * Two rules carry most of this file's weight:
 *
 * 1. D12 — no write semantics here. A drop reports the neighbours the
 *    user SAW (rank.ts `dropAnchors`); the server validates them against
 *    the true band under its lock and does the arithmetic. We render its
 *    verdict: `announced` becomes a toast, a 409 becomes a toast plus an
 *    immediate refetch.
 * 2. AC2 — nothing is hidden. Needs-repair rows render with their error
 *    badge; they just sit OUTSIDE the sortable list, because the server's
 *    band membership excludes them and anchors have to name the same
 *    positions the server will find.
 */
import { useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  DndContext,
  PointerSensor,
  closestCenter,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { ApiError, postNormalize, postRank, useBacklog, useConnection } from "../api";
import { pushToast } from "../components/Toasts";
import { itemPath, projectPath } from "../routes";
import {
  LANE_ALL,
  LANE_FIELD,
  READINESS_ALL,
  REPAIR_TAB,
  SORT_MODES,
  UNRECOGNIZED_TAB,
  createdOf,
  dropAnchors,
  filterItems,
  isNormalizable,
  isRankable,
  laneOf,
  readinessEnum,
  sortItems,
  statusTabs,
  type SortMode,
} from "../rank";
import type { Item, SchemaBlock } from "../types";

const BAND_DROP_PREFIX = "band:";

export function BacklogView() {
  const { domain = "", project = "" } = useParams();
  const poll = useBacklog(domain, project);
  const conn = useConnection();
  const navigate = useNavigate();

  // Null until the schema arrives: the first tab is the first status the
  // SERVER lists, not a status this file knows the name of.
  const [tab, setTab] = useState<string | null>(null);
  const [sort, setSort] = useState<SortMode>("rank");
  const [query, setQuery] = useState("");
  const [readiness, setReadiness] = useState(READINESS_ALL);
  const [lane, setLane] = useState(LANE_ALL);
  const [busy, setBusy] = useState(false);

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
  );

  const items = poll.data?.items ?? [];
  const schema = poll.data?.schema;
  const repairCount = items.filter((i) => i.needs_repair).length;
  const mismatched = items.filter(isNormalizable);

  const readinessValues = schema ? readinessEnum(schema)?.values ?? [] : [];
  const laneValues = schema?.enums[LANE_FIELD] ?? [];

  const tabs = useMemo(() => (schema ? statusTabs(schema) : []), [schema]);
  const active = tab ?? tabs[0] ?? "";
  const unrecognizedCount = items.filter(
    (i) => i.status === null || !tabs.includes(i.status)).length;

  const visible = useMemo(
    () => filterItems(items, { tab: active, query, readiness, lane }, tabs),
    [items, active, query, readiness, lane, tabs],
  );

  // Drag is live only in the exact situation the server can validate
  // cheaply: a rankable status (the server's list, not ours), rank
  // order, and NOTHING hidden — search, readiness and lane filters all
  // take rows out of the middle of a band. Stricter than the server
  // needs (it would accept still-adjacent anchors) — a deliberate UX
  // choice over inviting 409s.
  const rankableTab = Boolean(schema?.rankable_statuses.includes(active));
  const dragEnabled = rankableTab && sort === "rank" && !query.trim()
    && readiness === READINESS_ALL && lane === LANE_ALL
    && !conn.disconnected && !busy;

  const bands = schema ? [...schema.priority_bands, schema.other_band] : [];
  const otherBand = schema?.other_band ?? "other";

  /** band -> the rankable rows in display order (what anchors index). */
  const bandLists = useMemo(
    () => bandRows(bands, visible, sort, schema, true),
    [visible, sort, bands.join(","), schema]);

  /** band -> rows that render but never rank (repair, terminal, other). */
  const bandExtras = useMemo(
    () => bandRows(bands, visible, sort, schema, false),
    [visible, sort, bands.join(","), schema]);

  async function onDragEnd(event: DragEndEvent) {
    const activeKey = String(event.active.id);
    const overId = event.over ? String(event.over.id) : null;
    if (!overId || overId === activeKey) return;

    const item = items.find((i) => i.key === activeKey);
    if (!item) return;

    let targetBand: string;
    let insertIndex: number;
    if (overId.startsWith(BAND_DROP_PREFIX)) {
      targetBand = overId.slice(BAND_DROP_PREFIX.length);
      insertIndex = (bandLists[targetBand] ?? []).length;
    } else {
      const over = items.find((i) => i.key === overId);
      if (!over) return;
      targetBand = over.band;
      insertIndex = (bandLists[targetBand] ?? []).findIndex((i) => i.key === overId);
      if (insertIndex < 0) return;
    }
    if (targetBand === otherBand) {
      pushToast(`the ${otherBand} band is render-only — give the item a `
        + "real priority first", "warn");
      return;
    }

    let anchors;
    if (targetBand === item.band) {
      const keys = (bandLists[targetBand] ?? []).map((i) => i.key);
      const from = keys.indexOf(activeKey);
      if (from < 0 || from === insertIndex) return;
      anchors = dropAnchors(keys, from, insertIndex);
    } else {
      // Cross-band: the target list does not contain the dragged item,
      // so splice it in at the drop position and read the anchors off
      // that — same function, same meaning.
      const keys = (bandLists[targetBand] ?? []).map((i) => i.key);
      const synthetic = [
        ...keys.slice(0, insertIndex),
        activeKey,
        ...keys.slice(insertIndex),
      ];
      anchors = dropAnchors(synthetic, insertIndex, insertIndex);
    }

    setBusy(true);
    try {
      const result = await postRank(domain, project, activeKey, {
        band: targetBand,
        preceding: anchors.preceding,
        following: anchors.following,
        baseSha: item.sha,
      });
      if (result.announced) {
        pushToast(`band rebalanced (${result.changed.length} other `
          + `item${result.changed.length === 1 ? "" : "s"} renumbered)`);
      }
    } catch (e) {
      reportError(e, "the drop was refused");
    } finally {
      setBusy(false);
      poll.refetch();
    }
  }

  async function onNormalize() {
    setBusy(true);
    try {
      const result = await postNormalize(domain, project);
      const moved = result.moved.map(([from, to]) => `${from} → ${to}`);
      pushToast(
        result.moved.length
          ? `normalized ${result.moved.length}: ${moved.join(", ")}`
            + (result.conflicts.length
              ? ` — refused (name taken): ${result.conflicts.join(", ")}`
              : "")
          : "nothing to normalize",
        result.conflicts.length ? "warn" : "info",
      );
    } catch (e) {
      reportError(e, "normalize failed");
    } finally {
      setBusy(false);
      poll.refetch();
    }
  }

  return (
    <div className="page">
      <header className="page-head">
        <h1>{domain} / {project} — backlog</h1>
        <Link
          className="button"
          to={`${projectPath(domain, project, "backlog")}/create`}
        >
          New item
        </Link>
      </header>

      {poll.loading ? <p className="muted">loading…</p> : null}
      {poll.error && poll.error.status !== 0 ? (
        <div className="banner banner-error">{poll.error.message}</div>
      ) : null}

      {mismatched.length ? (
        <div className="banner banner-warn">
          {mismatched.length === 1
            ? "1 item sits in a folder that disagrees with its status"
            : `${mismatched.length} items sit in folders that disagree with their status`}
          {" "}(status is authoritative — misfiled items still render under
          their status).
          <button
            type="button"
            className="button"
            disabled={busy || conn.disconnected}
            onClick={() => void onNormalize()}
          >
            Normalize locations
          </button>
        </div>
      ) : null}

      <div className="toolbar">
        <div className="tabs">
          {tabs.map((status) => (
            <button
              key={status}
              type="button"
              className={active === status ? "tab active" : "tab"}
              onClick={() => setTab(status)}
            >
              {status}
            </button>
          ))}
          {/* The catch-all: a live item carrying a status no list knows —
              legacy `done`, or a typo — is reachable here or nowhere. */}
          <button
            type="button"
            className={active === UNRECOGNIZED_TAB ? "tab active" : "tab"}
            onClick={() => setTab(UNRECOGNIZED_TAB)}
          >
            unrecognized
            {unrecognizedCount
              ? <span className="badge">{unrecognizedCount}</span> : null}
          </button>
          <button
            type="button"
            className={active === REPAIR_TAB ? "tab active" : "tab"}
            onClick={() => setTab(REPAIR_TAB)}
          >
            needs repair
            {repairCount ? <span className="badge">{repairCount}</span> : null}
          </button>
        </div>
        <div className="toolbar-right">
          {/* Readiness (AC11): the values are the schema's enum, found
              by the role the schema states — never spelled here. */}
          {readinessValues.length ? (
            <div className="segmented" role="group" aria-label="readiness">
              {[READINESS_ALL, ...readinessValues].map((value) => (
                <button
                  key={value}
                  type="button"
                  className={readiness === value ? "seg active" : "seg"}
                  onClick={() => setReadiness(value)}
                >
                  {value}
                </button>
              ))}
            </div>
          ) : null}
          {/* Lane (R1): the options are the schema's lane enum — this
              file names the FIELD, never a lane. */}
          {laneValues.length ? (
            <label className="sort">
              lane
              <select value={lane} onChange={(e) => setLane(e.target.value)}>
                <option value={LANE_ALL}>all</option>
                {laneValues.map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
          ) : null}
          <input
            className="search"
            type="search"
            placeholder="search label, name, body…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <label className="sort">
            sort
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as SortMode)}
            >
              {SORT_MODES.map((m) => (
                <option key={m.mode} value={m.mode}>{m.label}</option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {!dragEnabled && rankableTab ? (
        <p className="muted hint">
          drag-to-rank is off while {sort !== "rank" ? "another sort is chosen"
            : query.trim() ? "a search is active"
            : readiness !== READINESS_ALL ? "a readiness filter is active"
            : lane !== LANE_ALL ? "a lane filter is active"
            : "the server is unavailable"}
        </p>
      ) : null}

      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={(e) => void onDragEnd(e)}
      >
        {bands.map((band) => (
          <BandSection
            key={band}
            band={band}
            isOther={band === otherBand}
            rows={bandLists[band] ?? []}
            extras={bandExtras[band] ?? []}
            dragEnabled={dragEnabled && band !== otherBand}
            tab={active}
            onOpen={(key) => navigate(itemPath(domain, project, "backlog", key))}
          />
        ))}
      </DndContext>

      {!poll.loading && !visible.length ? (
        <p className="muted">nothing here</p>
      ) : null}
    </div>
  );
}

/**
 * band -> its rows in display order, split by whether the SERVER would
 * take a rank write for them (`isRankable`, which reads the schema's
 * rankable statuses). Without a schema there is no policy to apply, so
 * there are no bands and nothing to place.
 */
function bandRows(
  bands: string[],
  visible: Item[],
  sort: SortMode,
  schema: SchemaBlock | undefined,
  rankable: boolean,
): Record<string, Item[]> {
  const out: Record<string, Item[]> = {};
  if (!schema) return out;
  for (const band of bands) {
    out[band] = sortItems(
      visible.filter((i) => i.band === band
        && isRankable(i, schema) === rankable),
      sort,
    );
  }
  return out;
}

/** `created` as written on disk (ISO-ish) trimmed to the date — never
 * re-parsed into a Date, which would guess a timezone for a value the
 * item may not even hold in that shape. */
function shortDate(raw: string): string {
  return raw.slice(0, 10);
}

function reportError(e: unknown, fallback: string) {
  if (e instanceof ApiError) {
    if (e.status === 0 || e.status === 401 || e.status === 403) return;  // banner has it
    pushToast(e.reason || fallback, "warn");
    return;
  }
  pushToast(fallback, "warn");
}

// ------------------------------------------------------------- sections ---

interface BandProps {
  band: string;
  isOther: boolean;
  rows: Item[];
  extras: Item[];
  dragEnabled: boolean;
  /** The active tab, so a row only shows a status chip when its status
   * is not the one the tab already states (the repair and unrecognized
   * tabs cross statuses, so there every row shows one). */
  tab: string;
  onOpen: (key: string) => void;
}

function BandSection(props: BandProps) {
  const { band, isOther, rows, extras, dragEnabled, tab, onOpen } = props;
  // The "other" band accepts no drops at all (AC18): it is a render of
  // priorities the schema does not know, not a rankable band.
  const { setNodeRef } = useDroppable({
    id: `${BAND_DROP_PREFIX}${band}`,
    disabled: !dragEnabled,
  });

  if (!rows.length && !extras.length) return null;

  return (
    <section className={isOther ? "band band-other" : "band"}>
      <h2>
        {band}
        <span className="count">{rows.length + extras.length}</span>
        {isOther ? <span className="note">render-only — not rankable</span> : null}
      </h2>
      <div className="rows" ref={setNodeRef}>
        <SortableContext
          items={rows.map((i) => i.key)}
          strategy={verticalListSortingStrategy}
          disabled={!dragEnabled}
        >
          {rows.map((item) => (
            <SortableRow
              key={item.key}
              item={item}
              draggable={dragEnabled}
              tab={tab}
              onOpen={onOpen}
            />
          ))}
        </SortableContext>
        {extras.map((item) => (
          <Row key={item.key} item={item} tab={tab} onOpen={onOpen} />
        ))}
      </div>
    </section>
  );
}

function SortableRow(
  { item, draggable, tab, onOpen }:
  { item: Item; draggable: boolean; tab: string; onOpen: (key: string) => void },
) {
  const { attributes, listeners, setNodeRef, transform, isDragging } =
    useSortable({ id: item.key, disabled: !draggable });
  const style = transform
    ? { transform: `translate3d(${transform.x}px, ${transform.y}px, 0)` }
    : undefined;
  return (
    <div ref={setNodeRef} style={style} className={isDragging ? "dragging" : ""}>
      <Row
        item={item}
        tab={tab}
        onOpen={onOpen}
        handle={draggable ? (
          <span className="grip" {...attributes} {...listeners} title="drag to rank">
            ⠿
          </span>
        ) : null}
      />
    </div>
  );
}

function Row(
  { item, tab, onOpen, handle }:
  { item: Item; tab: string; onOpen: (key: string) => void; handle?: ReactNode },
) {
  const classes = ["row"];
  if (item.readiness === "draft") classes.push("draft");
  if (item.needs_repair) classes.push("broken");
  const lane = laneOf(item);
  const created = shortDate(createdOf(item));
  return (
    <div
      className={classes.join(" ")}
      onClick={() => onOpen(item.key)}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => { if (e.key === "Enter") onOpen(item.key); }}
    >
      <span className="row-handle" onClick={(e) => e.stopPropagation()}>
        {handle}
      </span>
      <span className="row-label">{item.label}</span>
      <span className="row-meta">
        {lane ? <span className="chip chip-lane">{lane}</span> : null}
        {created ? <span className="row-created">{created}</span> : null}
        <span className={`chip chip-${item.readiness}`}>{item.readiness}</span>
        {item.status && item.status !== tab
          ? <span className="chip">{item.status}</span> : null}
        {item.pointer ? <span className="chip chip-pointer">→ {item.pointer}</span> : null}
        {item.location_mismatch
          ? <span className="chip chip-warn" title={`file sits in /${item.folder}`}>
              misfiled
            </span>
          : null}
        {item.needs_repair
          ? <span className="chip chip-error" title={item.needs_repair}>
              needs repair
            </span>
          : null}
        <span className="row-key">{item.key}</span>
      </span>
    </div>
  );
}
