/**
 * The global connection state (design V4/W6) as a pure reducer.
 *
 * A failed fetch, a 401 (session gone — the server restarted) or a 403
 * (an auth wall refused us) means the UI is talking to nothing useful:
 * one shared flag, one banner, mutations disabled. Recovery is
 * automatic — the next successful request clears it, and the 2s poll
 * keeps trying.
 *
 * Pure so it can be tested without a DOM; api.ts owns the single
 * instance and publishes it to React.
 */

export interface ConnState {
  disconnected: boolean;
  /** Why, in the banner's words. Null when connected. */
  reason: string | null;
}

export type ConnEvent =
  | { type: "ok" }
  | { type: "fail"; reason: string };

export const CONNECTED: ConnState = { disconnected: false, reason: null };

/**
 * Identity is part of the contract: an event that does not change the
 * state returns the SAME object, so subscribers can skip re-rendering
 * (the poll fires every 2s and almost always reports "ok").
 */
export function connReducer(state: ConnState, event: ConnEvent): ConnState {
  if (event.type === "ok") {
    return state.disconnected ? CONNECTED : state;
  }
  if (state.disconnected && state.reason === event.reason) {
    return state;
  }
  return { disconnected: true, reason: event.reason };
}
