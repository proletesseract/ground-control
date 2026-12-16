/**
 * The ONLY module in the frontend that calls fetch.
 *
 * Everything HTTP lives here: URL construction, the mutation headers the
 * server's auth wall requires, the 2s conditional-GET poll, and the
 * global disconnected state. Views import typed functions and hooks and
 * never learn what a status code is — except through `ApiError.status`,
 * which is the vocabulary the server's error contract is written in.
 *
 * Mutation contract (srv/auth.py wall 4): every PUT/POST carries
 * `Content-Type: application/json` AND `X-GC-UI: 1`, or the server
 * answers 403. The session rides an HttpOnly cookie the browser sends
 * for us; there is no token handling here by design.
 */
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { CONNECTED, connReducer, type ConnEvent, type ConnState } from "./connection";
import type {
  BacklogCollection,
  CreateResult,
  Item,
  LifecycleResult,
  NormalizeResult,
  RankResult,
  TasksCollection,
  Tree,
} from "./types";

export const POLL_INTERVAL_MS = 2000;

const MUTATION_HEADERS = {
  "Content-Type": "application/json",
  "X-GC-UI": "1",
};

// ---------------------------------------------------------------- errors --

export class ApiError extends Error {
  /** 0 for a failed fetch (server gone, network refused). */
  readonly status: number;
  readonly payload: Record<string, unknown>;

  constructor(status: number, payload: Record<string, unknown>, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }

  /** The server's `error` discriminator: refused/stale/conflict/gone/… */
  get code(): string {
    return typeof this.payload.error === "string" ? this.payload.error : "";
  }

  /** The human-readable half of every error shape the server sends. */
  get reason(): string {
    const r = this.payload.reason;
    return typeof r === "string" ? r : this.message;
  }
}

function messageFor(status: number, payload: Record<string, unknown>): string {
  const parts = [payload.error, payload.reason].filter(
    (p): p is string => typeof p === "string",
  );
  return parts.length ? parts.join(": ") : `HTTP ${status}`;
}

// ----------------------------------------------------- connection state ---

let connState: ConnState = CONNECTED;
const connListeners = new Set<() => void>();

function dispatchConn(event: ConnEvent): void {
  const next = connReducer(connState, event);
  if (next === connState) return;
  connState = next;
  connListeners.forEach((l) => l());
}

/** The shared disconnected flag — StatusBanner renders it, every
 * mutating control disables on it (design V4/W6). */
export function useConnection(): ConnState {
  return useSyncExternalStore(
    (onChange) => {
      connListeners.add(onChange);
      return () => connListeners.delete(onChange);
    },
    () => connState,
    () => connState,
  );
}

// -------------------------------------------------------------- requests --

interface RawResponse {
  status: number;
  etag: string | null;
  text: string;
}

async function send(
  method: string,
  path: string,
  body?: unknown,
  headers?: Record<string, string>,
): Promise<RawResponse> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers: body === undefined ? headers : { ...MUTATION_HEADERS, ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch (e) {
    // A failed fetch is indistinguishable from "the server went away",
    // and both mean the same thing to the user.
    const reason = e instanceof Error ? e.message : String(e);
    dispatchConn({ type: "fail", reason });
    throw new ApiError(0, { error: "unreachable", reason }, reason);
  }
  const text = res.status === 304 ? "" : await res.text();
  if (res.status === 401 || res.status === 403) {
    // 401: the session died with the old process. 403: an auth wall
    // refused us. Either way this page is no longer talking to a
    // server it can use — one global banner, not a per-view error.
    const payload = parse(text);
    const reason = messageFor(res.status, payload);
    dispatchConn({ type: "fail", reason });
    throw new ApiError(res.status, payload, reason);
  }
  dispatchConn({ type: "ok" });
  if (!res.ok && res.status !== 304) {
    const payload = parse(text);
    throw new ApiError(res.status, payload, messageFor(res.status, payload));
  }
  return { status: res.status, etag: res.headers.get("ETag"), text };
}

function parse(text: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(text);
    return value && typeof value === "object"
      ? (value as Record<string, unknown>)
      : { error: String(value) };
  } catch {
    return { error: text.slice(0, 200) || "unreadable response" };
  }
}

async function get<T>(path: string): Promise<T> {
  const res = await send("GET", path);
  return parse(res.text) as T;
}

async function mutate<T>(method: string, path: string, body: unknown): Promise<T> {
  const res = await send(method, path, body);
  return parse(res.text) as T;
}

// ------------------------------------------------------------------ urls --

const seg = encodeURIComponent;

function keyPath(key: string): string {
  // Backlog keys are backlog-relative paths (`dropped/foo`): each
  // SEGMENT is escaped, the slashes stay real path separators.
  return key.split("/").map(seg).join("/");
}

export function collectionUrl(kind: string, domain: string, project: string): string {
  return `/api/kind/${seg(kind)}/${seg(domain)}/${seg(project)}`;
}

export function itemUrl(
  kind: string,
  domain: string,
  project: string,
  key: string,
): string {
  return `${collectionUrl(kind, domain, project)}/item/${keyPath(key)}`;
}

// ----------------------------------------------------------------- reads --

export function getTree(): Promise<Tree> {
  return get<Tree>("/api/tree");
}

export async function getItem(
  kind: string,
  domain: string,
  project: string,
  key: string,
): Promise<Item> {
  const res = await get<{ item: Item }>(itemUrl(kind, domain, project, key));
  return res.item;
}

// ------------------------------------------------------------ mutations ---

export function putItem(
  domain: string,
  project: string,
  key: string,
  body: { changes?: Record<string, unknown>; body?: string; baseSha: string },
): Promise<{ sha: string }> {
  return mutate("PUT", itemUrl("backlog", domain, project, key), body);
}

export function putRaw(
  domain: string,
  project: string,
  key: string,
  raw: string,
  baseSha: string,
): Promise<{ sha: string }> {
  return mutate("PUT", itemUrl("backlog", domain, project, key), { raw, baseSha });
}

export function postRank(
  domain: string,
  project: string,
  key: string,
  body: {
    band: string;
    preceding: string | null;
    following: string | null;
    baseSha: string;
  },
): Promise<RankResult> {
  return mutate("POST", `${itemUrl("backlog", domain, project, key)}/rank`, body);
}

export function postLifecycle(
  domain: string,
  project: string,
  key: string,
  body: { action: "resolve" | "drop" | "revive"; note?: string; baseSha: string },
): Promise<LifecycleResult> {
  return mutate(
    "POST",
    `${itemUrl("backlog", domain, project, key)}/lifecycle`,
    body,
  );
}

export function postCreate(
  domain: string,
  project: string,
  body: { name: string; title: string; priority?: string; lane?: string; body?: string },
): Promise<CreateResult> {
  return mutate("POST", `${collectionUrl("backlog", domain, project)}/create`, body);
}

export function postNormalize(
  domain: string,
  project: string,
): Promise<NormalizeResult> {
  return mutate("POST", `${collectionUrl("backlog", domain, project)}/normalize`, {});
}

// ------------------------------------------------------------- freshness --

export interface Poll<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  /** Fetch now, ignoring the ETag and the tab's visibility. */
  refetch: () => void;
}

/**
 * The 2s conditional-GET poll (R11's blessed freshness mechanism).
 *
 * Only ticks while the tab is visible; sends If-None-Match with the
 * last ETag and does nothing at all on 304. Routes without an ETag
 * (item reads) fall back to comparing the response bytes, so an
 * unchanged item does not re-render every two seconds either.
 */
export function usePoll<T>(path: string | null, intervalMs = POLL_INTERVAL_MS): Poll<T> {
  const [state, setState] = useState<Omit<Poll<T>, "refetch">>({
    data: null,
    error: null,
    loading: path !== null,
  });
  const etag = useRef<string | null>(null);
  const lastText = useRef<string | null>(null);

  const tick = useCallback(async (force: boolean) => {
    if (path === null) return;
    if (!force && document.visibilityState !== "visible") return;
    try {
      const res = await send("GET", path, undefined,
        !force && etag.current ? { "If-None-Match": etag.current } : undefined);
      if (res.status === 304) return;
      etag.current = res.etag;
      if (res.text === lastText.current) {
        // Same bytes as last time: no state change — except clearing a
        // previous error (a 410'd item restored to its old content).
        setState((prev) => (prev.error ? { ...prev, error: null } : prev));
        return;
      }
      lastText.current = res.text;
      setState({ data: parse(res.text) as T, error: null, loading: false });
    } catch (e) {
      const err = e instanceof ApiError
        ? e
        : new ApiError(0, { error: "unreachable" }, String(e));
      setState((prev) => ({ ...prev, error: err, loading: false }));
    }
  }, [path]);

  useEffect(() => {
    etag.current = null;
    lastText.current = null;
    setState({ data: null, error: null, loading: path !== null });
    if (path === null) return;
    void tick(true);
    if (intervalMs <= 0) return;  // one-shot (useFetchOnce)
    const timer = window.setInterval(() => void tick(false), intervalMs);
    const onVisible = () => {
      if (document.visibilityState === "visible") void tick(false);
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, intervalMs, tick]);

  return { ...state, refetch: () => void tick(true) };
}

/** One fetch per path — for data that cannot change while the page is
 * open (the tree; a collection read for its schema block). `refetch()`
 * still works, which is how views reload after a mutation. */
export function useFetchOnce<T>(path: string | null): Poll<T> {
  return usePoll<T>(path, 0);
}

/** Convenience wrappers so views name a kind, not a URL. */
export function useBacklog(domain: string, project: string): Poll<BacklogCollection> {
  return usePoll<BacklogCollection>(collectionUrl("backlog", domain, project));
}

export function useTasks(domain: string, project: string): Poll<TasksCollection> {
  return usePoll<TasksCollection>(collectionUrl("tasks", domain, project));
}
