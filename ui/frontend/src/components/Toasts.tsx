/**
 * Toasts — the channel for server VERDICTS the user did not ask a
 * question to get: "band rebalanced" (rank.announced), a 409 refusal
 * with its reason, what `normalize` moved.
 *
 * A module-level store rather than a context: any view can report a
 * verdict without threading a prop, and the renderer sits once in the
 * app shell beside the disconnected banner.
 */
import { useSyncExternalStore } from "react";

export type ToastKind = "info" | "warn";

export interface Toast {
  id: number;
  kind: ToastKind;
  text: string;
}

const TTL_MS = 6000;

let toasts: Toast[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function publish(next: Toast[]): void {
  toasts = next;
  listeners.forEach((l) => l());
}

export function pushToast(text: string, kind: ToastKind = "info"): void {
  const toast = { id: nextId++, kind, text };
  publish([...toasts, toast]);
  window.setTimeout(() => dismissToast(toast.id), TTL_MS);
}

export function dismissToast(id: number): void {
  const next = toasts.filter((t) => t.id !== id);
  if (next.length !== toasts.length) publish(next);
}

export function Toasts() {
  const list = useSyncExternalStore(
    (onChange) => {
      listeners.add(onChange);
      return () => listeners.delete(onChange);
    },
    () => toasts,
    () => toasts,
  );
  if (!list.length) return null;
  return (
    <div className="toasts">
      {list.map((t) => (
        <button
          key={t.id}
          type="button"
          className={`toast toast-${t.kind}`}
          onClick={() => dismissToast(t.id)}
          title="dismiss"
        >
          {t.text}
        </button>
      ))}
    </div>
  );
}
