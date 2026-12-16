/**
 * The payload shapes the server sends — mirrored from ui/srv, nothing
 * invented here.
 *
 * The client's FIELD VOCABULARY is not in this file on purpose (design
 * AC14/D12): field names, enums, bands and defaults arrive at runtime in
 * every backlog collection's `schema` block, and widgets render from
 * that. What lives here is only the envelope shape.
 */

/** `related:` entry after the server resolved it against the collection.
 * Both read routes resolve identically — the item route included. */
export type RelatedState = "ok" | "dangling" | "ambiguous";

export interface RelatedLink {
  name: string;
  target: string | null;
  state: RelatedState;
}

export interface Item {
  key: string;
  filename: string;
  stem: string;
  folder: string;
  sha: string;
  label: string;
  fields: Record<string, unknown>;
  body: string;
  status: string | null;
  pointer: string | null;
  band: string;
  readiness: string;
  order: number | null;
  needs_repair: string | null;
  location_mismatch: boolean;
  related: RelatedLink[];
  /** Whole-file text — present only when `needs_repair` is set. The raw
   * editor's input; a broken file has no usable `fields`/`body`. */
  raw?: string;
}

export interface SchemaBlock {
  fields: {
    required: string[];
    recommended: string[];
    optional: string[];
  };
  enums: Record<string, string[]>;
  bands: string[];
  priority_bands: string[];
  other_band: string;
  readiness_default: string;
  terminal_statuses: string[];
  pointer_fields: Record<string, string>;
  ui_written_statuses: string[];
  /** Write ROLES, stated by the server so the client re-derives no
   * policy: which fields get editors (`order` is excluded — rank owns
   * it), which lifecycle actions apply to an item in a given status,
   * and which statuses rank at all. */
  editable_fields: string[];
  lifecycle_actions: Record<string, string[]>;
  rankable_statuses: string[];
}

export interface BacklogCollection {
  items: Item[];
  related_index: Record<string, string[]>;
  sig: string;
  schema: SchemaBlock;
}

export interface TaskItem {
  key: string;
  label: string;
  sha: string;
  needs_repair: string | null;
  fields: {
    stage?: string | null;
    round?: number | null;
    lane?: string | null;
    bar?: string | null;
    branch?: string | null;
    gates?: string[];
  };
}

export interface TasksCollection {
  items: TaskItem[];
  sig: string;
}

export interface Tree {
  domains: { name: string; projects: string[] }[];
}

/** POST .../rank */
export interface RankResult {
  sha: string;
  announced: boolean;
  changed: string[];
}

/** POST .../lifecycle — the key CHANGES when the file moves. */
export interface LifecycleResult {
  key: string;
  sha: string;
}

/** POST .../create */
export interface CreateResult {
  key: string;
  sha: string;
}

/** POST .../normalize */
export interface NormalizeResult {
  moved: [string, string][];
  conflicts: string[];
}

/** 409 {error:"stale"} — what IS on disk, for the save challenge. */
export interface StalePayload {
  error: "stale";
  current: { text: string; sha: string };
}
