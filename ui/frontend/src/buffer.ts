/**
 * ItemView's edit buffer — the poll-without-clobber discipline (FM-14),
 * pure and tested.
 *
 * The rule: a 2s poll may NEVER overwrite something the user typed.
 * While the buffer is clean the poll adopts whatever is on disk; the
 * moment it is dirty, a changed sha only raises a "changed on disk"
 * notice, and the user resolves it — reload (take theirs) or save
 * (which the server answers with the 409 challenge if it is still
 * stale).
 *
 * Field values are held as STRINGS, because that is what the widgets
 * produce. Mapping "" back to null (remove the key) is the only
 * interpretation this module makes, and it is intent, not write
 * semantics: an emptied field means "I do not want this key".
 */

export interface BufferItem {
  sha: string;
  fields: Record<string, unknown>;
  body: string;
}

export interface EditBuffer {
  /** The sha the buffer's edits are based on — every save's baseSha. */
  baseSha: string;
  baseFields: Record<string, string>;
  baseBody: string;
  fields: Record<string, string>;
  body: string;
  /** Sha seen on disk that differs from baseSha while dirty. */
  changedOnDisk: string | null;
}

/** Scalars edit as text; lists/maps (e.g. `related:`) are shown
 * read-only, so they never enter the buffer. */
export function isEditableValue(value: unknown): boolean {
  return value === null || value === undefined
    || typeof value === "string" || typeof value === "number"
    || typeof value === "boolean";
}

export function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function initBuffer(item: BufferItem, names: string[]): EditBuffer {
  const fields: Record<string, string> = {};
  for (const name of names) {
    fields[name] = displayValue(item.fields[name]);
  }
  return {
    baseSha: item.sha,
    baseFields: fields,
    baseBody: item.body,
    fields: { ...fields },
    body: item.body,
    changedOnDisk: null,
  };
}

export function isDirty(buf: EditBuffer): boolean {
  if (buf.body !== buf.baseBody) return true;
  return Object.keys(buf.fields).some((k) => buf.fields[k] !== buf.baseFields[k]);
}

export function setField(
  buf: EditBuffer,
  name: string,
  value: string,
): EditBuffer {
  return { ...buf, fields: { ...buf.fields, [name]: value } };
}

export function setBody(buf: EditBuffer, body: string): EditBuffer {
  return { ...buf, body };
}

/**
 * What a poll (or any fresh read) does to the buffer.
 *
 * - same sha            -> nothing changes (identity preserved)
 * - different, clean    -> adopt the server's version silently
 * - different, dirty    -> flag it; the buffer is untouched
 */
export function observeServer(
  buf: EditBuffer,
  item: BufferItem,
  names: string[],
): EditBuffer {
  if (item.sha === buf.baseSha) {
    return buf.changedOnDisk === null ? buf : { ...buf, changedOnDisk: null };
  }
  if (!isDirty(buf)) return initBuffer(item, names);
  return buf.changedOnDisk === item.sha
    ? buf
    : { ...buf, changedOnDisk: item.sha };
}

/** "Take theirs": drop the buffer and start again from the server. */
export function rebase(item: BufferItem, names: string[]): EditBuffer {
  return initBuffer(item, names);
}

/**
 * A save landed: the draft IS the server's state now, at the sha it
 * returned. Avoids a blank flash while the next poll comes back.
 */
export function commit(buf: EditBuffer, sha: string): EditBuffer {
  return {
    baseSha: sha,
    baseFields: { ...buf.fields },
    baseBody: buf.body,
    fields: { ...buf.fields },
    body: buf.body,
    changedOnDisk: null,
  };
}

/**
 * "Overwrite": keep the edits, but re-base them on the sha the server
 * says is current, so the resend is no longer stale.
 */
export function rebaseKeepingEdits(buf: EditBuffer, sha: string): EditBuffer {
  return { ...buf, baseSha: sha, changedOnDisk: null };
}

/**
 * The `changes` map for a PUT: only fields the user actually altered.
 * An emptied field is sent as null, which the server reads as "remove
 * this key".
 */
export function pendingChanges(buf: EditBuffer): Record<string, unknown> {
  const changes: Record<string, unknown> = {};
  for (const name of Object.keys(buf.fields)) {
    const next = buf.fields[name];
    if (next === buf.baseFields[name]) continue;
    changes[name] = next === "" ? null : next;
  }
  return changes;
}

/** The `body` for a PUT, or undefined when the body is untouched. */
export function pendingBody(buf: EditBuffer): string | undefined {
  return buf.body === buf.baseBody ? undefined : buf.body;
}
