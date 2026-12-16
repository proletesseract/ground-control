import { describe, expect, it } from "vitest";
import {
  commit,
  initBuffer,
  isDirty,
  observeServer,
  pendingBody,
  pendingChanges,
  rebase,
  rebaseKeepingEdits,
  setBody,
  setField,
} from "./buffer";

const NAMES = ["priority", "lane", "readiness"];

const server = {
  sha: "sha1",
  fields: { priority: "high", lane: "small", readiness: "draft" },
  body: "# Thing\n\noriginal\n",
};

describe("edit buffer", () => {
  it("starts clean with no pending write", () => {
    const buf = initBuffer(server, NAMES);
    expect(isDirty(buf)).toBe(false);
    expect(pendingChanges(buf)).toEqual({});
    expect(pendingBody(buf)).toBeUndefined();
  });

  it("tracks field and body edits as the pending write", () => {
    let buf = initBuffer(server, NAMES);
    buf = setField(buf, "lane", "full");
    buf = setBody(buf, "# Thing\n\nedited\n");
    expect(isDirty(buf)).toBe(true);
    expect(pendingChanges(buf)).toEqual({ lane: "full" });
    expect(pendingBody(buf)).toBe("# Thing\n\nedited\n");
  });

  it("an emptied field is sent as null (remove the key)", () => {
    const buf = setField(initBuffer(server, NAMES), "priority", "");
    expect(pendingChanges(buf)).toEqual({ priority: null });
  });

  it("a field returned to its original value is not a change", () => {
    let buf = setField(initBuffer(server, NAMES), "lane", "full");
    buf = setField(buf, "lane", "small");
    expect(isDirty(buf)).toBe(false);
    expect(pendingChanges(buf)).toEqual({});
  });

  it("a poll at the same sha changes nothing at all", () => {
    const buf = setField(initBuffer(server, NAMES), "lane", "full");
    expect(observeServer(buf, server, NAMES)).toBe(buf);
  });

  it("a poll while CLEAN adopts the server's version", () => {
    const buf = initBuffer(server, NAMES);
    const next = observeServer(
      buf,
      { sha: "sha2", fields: { ...server.fields, lane: "full" }, body: "new\n" },
      NAMES,
    );
    expect(next.baseSha).toBe("sha2");
    expect(next.fields.lane).toBe("full");
    expect(next.body).toBe("new\n");
    expect(next.changedOnDisk).toBeNull();
  });

  it("a poll while DIRTY flags instead of clobbering", () => {
    const buf = setBody(initBuffer(server, NAMES), "mine\n");
    const next = observeServer(
      buf,
      { sha: "sha2", fields: server.fields, body: "theirs\n" },
      NAMES,
    );
    expect(next.changedOnDisk).toBe("sha2");
    expect(next.baseSha).toBe("sha1");
    expect(next.body).toBe("mine\n");
    // repeat polls at the same sha do not churn identity
    expect(observeServer(next, { sha: "sha2", fields: server.fields, body: "theirs\n" }, NAMES))
      .toBe(next);
  });

  it("a disk change that reverts to our base sha clears the notice", () => {
    const dirty = setBody(initBuffer(server, NAMES), "mine\n");
    const flagged = observeServer(
      dirty,
      { sha: "sha2", fields: server.fields, body: "theirs\n" },
      NAMES,
    );
    const cleared = observeServer(flagged, server, NAMES);
    expect(cleared.changedOnDisk).toBeNull();
    expect(cleared.body).toBe("mine\n");
  });

  it("a committed save is clean at the returned sha", () => {
    const buf = commit(setBody(initBuffer(server, NAMES), "mine\n"), "sha9");
    expect(isDirty(buf)).toBe(false);
    expect(buf.baseSha).toBe("sha9");
    expect(buf.body).toBe("mine\n");
    // and a poll reporting that same sha is a no-op
    expect(observeServer(buf, { sha: "sha9", fields: server.fields, body: "mine\n" }, NAMES))
      .toBe(buf);
  });

  it("take theirs drops the buffer; overwrite keeps it on the new sha", () => {
    const dirty = setBody(initBuffer(server, NAMES), "mine\n");
    const theirs = { sha: "sha2", fields: server.fields, body: "theirs\n" };
    expect(rebase(theirs, NAMES).body).toBe("theirs\n");

    const kept = rebaseKeepingEdits(dirty, "sha2");
    expect(kept.baseSha).toBe("sha2");
    expect(kept.body).toBe("mine\n");
    expect(isDirty(kept)).toBe(true);
    expect(kept.changedOnDisk).toBeNull();
  });
});
