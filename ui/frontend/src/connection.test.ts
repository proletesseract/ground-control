import { describe, expect, it } from "vitest";
import { CONNECTED, connReducer } from "./connection";

describe("connReducer", () => {
  it("starts connected and stays that way on ok", () => {
    expect(connReducer(CONNECTED, { type: "ok" })).toBe(CONNECTED);
  });

  it("a failure disconnects with the reason", () => {
    const s = connReducer(CONNECTED, { type: "fail", reason: "no session" });
    expect(s).toEqual({ disconnected: true, reason: "no session" });
  });

  it("repeating the same failure does not churn state identity", () => {
    const s = connReducer(CONNECTED, { type: "fail", reason: "boom" });
    expect(connReducer(s, { type: "fail", reason: "boom" })).toBe(s);
  });

  it("a different failure reason replaces the message", () => {
    const s = connReducer(CONNECTED, { type: "fail", reason: "boom" });
    const t = connReducer(s, { type: "fail", reason: "no session" });
    expect(t.reason).toBe("no session");
  });

  it("recovers on the next success", () => {
    const s = connReducer(CONNECTED, { type: "fail", reason: "boom" });
    expect(connReducer(s, { type: "ok" })).toBe(CONNECTED);
  });
});
