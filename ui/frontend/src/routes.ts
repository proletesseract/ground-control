/**
 * THE KIND REGISTRY (design AC13, the frontend half).
 *
 * Adding a browsable artifact kind is: one view file, one adapter +
 * one line in `srv/kinds/registry.py` server-side, and ONE ENTRY HERE.
 * No other existing file changes — App.tsx builds its router from this
 * table and Nav renders its tabs from it, so neither of them ever
 * spells a kind name. `tasks` exists to prove that (it is read-only and
 * has no detail view; the table says so rather than the router
 * assuming it).
 */
import type { ComponentType } from "react";
import { BacklogView } from "./views/BacklogView";
import { CreateView } from "./views/CreateView";
import { ItemView } from "./views/ItemView";
import { TasksStubView } from "./views/TasksStubView";

export interface KindRoute {
  /** URL segment AND the server's kind name — one string, one meaning. */
  kind: string;
  label: string;
  /** /:domain/:project/:kind */
  list: ComponentType;
  /** /:domain/:project/:kind/item/* — omitted for list-only kinds. */
  detail?: ComponentType;
  /** Extra kind-owned pages, e.g. backlog's /create. */
  extra?: { segment: string; element: ComponentType }[];
}

export const KINDS: KindRoute[] = [
  {
    kind: "backlog",
    label: "Backlog",
    list: BacklogView,
    detail: ItemView,
    extra: [{ segment: "create", element: CreateView }],
  },
  {
    kind: "tasks",
    label: "Tasks",
    list: TasksStubView,
  },
];

export const DEFAULT_KIND = KINDS[0].kind;

export function projectPath(domain: string, project: string, kind = DEFAULT_KIND): string {
  return `/${encodeURIComponent(domain)}/${encodeURIComponent(project)}/${kind}`;
}

export function itemPath(
  domain: string,
  project: string,
  kind: string,
  key: string,
): string {
  const encoded = key.split("/").map(encodeURIComponent).join("/");
  return `${projectPath(domain, project, kind)}/item/${encoded}`;
}

/** Which project/kind the URL is pointing at — Nav needs it and lives
 * outside the routed tree. */
export function parseLocation(pathname: string): {
  domain: string | null;
  project: string | null;
  kind: string | null;
} {
  const parts = pathname.split("/").filter(Boolean).map(decodeURIComponent);
  return {
    domain: parts[0] ?? null,
    project: parts[1] ?? null,
    kind: parts[2] ?? null,
  };
}
