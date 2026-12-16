/**
 * One backlog item: read, edit, and the three lifecycle verbs.
 *
 * The contracts this view exists to honour:
 *  - poll never clobbers (FM-14) — buffer.ts owns that logic; a change
 *    on disk under a dirty buffer raises a notice, never an overwrite.
 *  - the 409 challenge (AC9) — a stale save shows what is on disk BESIDE
 *    what you typed, then take-theirs or overwrite. No silent merge.
 *  - status rides lifecycle only (RD-M4) — status and the disposition
 *    pointers render read-only; the buttons are the only way they move.
 *  - the field editor is schema-DRIVEN (AC14/D12): the payload's schema
 *    block says which fields exist, which are enums, which get editors
 *    and which lifecycle actions a status offers. No field name and no
 *    status is spelled in this file — write policy is the server's, read
 *    off the block rather than re-derived here.
 *  - needs-repair opens the raw editor (FM-8) rather than refusing.
 *  - markdown never executes embedded HTML: preview `skipHtml` forced on.
 */
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import MDEditor from "@uiw/react-md-editor";
import {
  ApiError,
  itemUrl,
  postLifecycle,
  putItem,
  putRaw,
  useBacklog,
  useConnection,
  usePoll,
} from "../api";
import { pushToast } from "../components/Toasts";
import {
  commit,
  displayValue,
  initBuffer,
  isDirty,
  isEditableValue,
  observeServer,
  pendingBody,
  pendingChanges,
  rebaseKeepingEdits,
  setBody,
  setField,
  type EditBuffer,
} from "../buffer";
import { readinessEnum } from "../rank";
import { itemPath, projectPath } from "../routes";
import type { Item, SchemaBlock, StalePayload } from "../types";

type Challenge = { text: string; sha: string };

/** One stable empty array, so a schema-less render does not hand the
 * buffer effect a new identity every time. */
const EMPTY_FIELDS: string[] = [];

export function ItemView() {
  const { domain = "", project = "", "*": rawKey = "" } = useParams();
  const key = decodeURIComponent(rawKey);
  const navigate = useNavigate();
  const conn = useConnection();

  const poll = usePoll<{ item: Item }>(itemUrl("backlog", domain, project, key));
  // The schema block rides the COLLECTION payload (it is the client's
  // whole field vocabulary); one read on mount is enough — it cannot
  // change while this server process lives.
  const collection = useBacklog(domain, project);
  const schema = collection.data?.schema;
  const item = poll.data?.item ?? null;

  // Which fields get editors is the SERVER's policy, shipped in the
  // schema block (`order` is already excluded there — rank owns it).
  // The client re-derives none of it.
  const writable = schema?.editable_fields ?? EMPTY_FIELDS;
  const [buffer, setBuffer] = useState<EditBuffer | null>(null);
  const [challenge, setChallenge] = useState<Challenge | null>(null);
  const [busy, setBusy] = useState(false);

  // Navigating to another item never carries a buffer across.
  useEffect(() => {
    setBuffer(null);
    setChallenge(null);
  }, [key]);

  useEffect(() => {
    if (!item || !schema) return;
    setBuffer((prev) => (prev
      ? observeServer(prev, item, writable)
      : initBuffer(item, writable)));
  }, [item, schema, writable]);

  const gone = poll.error?.status === 410;
  if (gone) {
    return (
      <div className="page">
        <div className="banner banner-error">
          <strong>Gone.</strong> This item was deleted or moved while you had
          it open. Nothing here can be saved back.
        </div>
        <Link to={projectPath(domain, project)}>← back to the backlog</Link>
      </div>
    );
  }

  if (!item || !schema || !buffer) {
    return (
      <div className="page">
        <p className="muted">{poll.loading ? "loading…" : "…"}</p>
        {poll.error && poll.error.status !== 0
          ? <div className="banner banner-error">{poll.error.message}</div>
          : null}
      </div>
    );
  }

  if (item.needs_repair) {
    return (
      <RawRepair
        domain={domain}
        project={project}
        itemKey={key}
        reason={item.needs_repair}
        raw={item.raw ?? ""}
        sha={item.sha}
        disabled={conn.disconnected}
        onSaved={() => poll.refetch()}
      />
    );
  }

  const dirty = isDirty(buffer);
  const related = item.related;
  // Anything the schema does not declare at all: rendered read-only with
  // its own hint. The declared-but-uneditable fields (status, the
  // disposition pointers, order) have their own read-only widgets above.
  const declared = new Set([
    ...schema.fields.required,
    ...schema.fields.recommended,
    ...schema.fields.optional,
  ]);
  const unknownFields = Object.keys(item.fields).filter((f) => !declared.has(f));

  async function onSave(baseShaOverride?: string) {
    if (!buffer) return;
    setBusy(true);
    try {
      const res = await putItem(domain, project, key, {
        changes: pendingChanges(buffer),
        body: pendingBody(buffer),
        baseSha: baseShaOverride ?? buffer.baseSha,
      });
      setChallenge(null);
      setBuffer(commit(buffer, res.sha));
      poll.refetch();
      pushToast("saved");
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.code === "stale") {
        setChallenge((e.payload as unknown as StalePayload).current);
      } else if (e instanceof ApiError && e.status === 410) {
        poll.refetch();
      } else if (e instanceof ApiError && e.status !== 0) {
        pushToast(e.reason, "warn");
      }
    } finally {
      setBusy(false);
    }
  }

  async function onLifecycle(action: "resolve" | "drop" | "revive", note?: string) {
    if (!item) return;
    setBusy(true);
    try {
      const result = await postLifecycle(domain, project, key, {
        action,
        note,
        baseSha: item.sha,
      });
      pushToast(`${action}d — now ${result.key}`);
      setBuffer(null);
      navigate(itemPath(domain, project, "backlog", result.key));
    } catch (e) {
      if (e instanceof ApiError && e.status !== 0) pushToast(e.reason, "warn");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <div className="crumbs">
        <Link to={projectPath(domain, project)}>← backlog</Link>
        <span className="row-key">{item.key}</span>
      </div>

      <header className="page-head">
        <h1>{item.label}</h1>
        <span className="chips">
          <span className="chip">{item.status ?? "no status"}</span>
          {item.pointer ? <span className="chip chip-pointer">→ {item.pointer}</span> : null}
          {item.location_mismatch
            ? <span className="chip chip-warn">misfiled in /{item.folder}</span>
            : null}
        </span>
      </header>

      {buffer.changedOnDisk ? (
        <div className="banner banner-warn">
          This item changed on disk while you were editing. Your text is
          untouched — saving will be challenged, and you choose then.
        </div>
      ) : null}

      {challenge ? (
        <StaleChallenge
          challenge={challenge}
          mine={buffer.body}
          onTakeTheirs={() => {
            poll.refetch();
            setBuffer(null);
            setChallenge(null);
          }}
          onOverwrite={() => {
            setBuffer(rebaseKeepingEdits(buffer, challenge.sha));
            void onSave(challenge.sha);
          }}
        />
      ) : null}

      {related.length ? (
        <section className="related">
          <h2>related</h2>
          <ul className="plain">
            {related.map((link) => (
              <li key={link.name}>
                {link.state === "ok" && link.target ? (
                  <Link to={itemPath(domain, project, "backlog", link.target)}>
                    {link.name}
                  </Link>
                ) : (
                  <span className="inert" title={stateHint(link.state)}>
                    {link.name} <span className="chip chip-warn">{link.state}</span>
                  </span>
                )}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="fields">
        <h2>fields</h2>
        <div className="field-grid">
          <ReadOnlyField label="status" value={item.status ?? ""}
            hint="status changes ride the lifecycle buttons" />
          {Object.entries(schema.pointer_fields).map(([status, field]) => (
            item.fields[field] === undefined ? null : (
              <ReadOnlyField
                key={field}
                label={field}
                value={displayValue(item.fields[field])}
                hint={`travels with status: ${status}`}
              />
            )
          ))}
          <ReadOnlyField label="order" value={item.order === null ? "" : String(item.order)}
            hint="rank is owned by drag-and-drop" />
          {writable.map((field) => (
            <FieldEditor
              key={field}
              name={field}
              value={buffer.fields[field] ?? ""}
              current={item.fields[field]}
              enumValues={schema.enums[field]}
              placeholder={defaultFor(schema, field)}
              disabled={conn.disconnected || busy}
              onChange={(v) => setBuffer(setField(buffer, field, v))}
            />
          ))}
          {unknownFields.map((field) => (
            <ReadOnlyField
              key={field}
              label={field}
              value={displayValue(item.fields[field])}
              hint="not a schema field — preserved on disk, read-only here"
            />
          ))}
        </div>
      </section>

      <section className="body" data-color-mode="light">
        <h2>body</h2>
        <MDEditor
          value={buffer.body}
          height={420}
          onChange={(v) => setBuffer(setBody(buffer, v ?? ""))}
          // Raw HTML in an item body is never executed: skipHtml keeps
          // it escaped and rehype-raw is deliberately absent.
          previewOptions={{ skipHtml: true }}
        />
      </section>

      <footer className="actions">
        <button
          type="button"
          className="button primary"
          disabled={!dirty || busy || conn.disconnected}
          onClick={() => void onSave()}
        >
          Save
        </button>
        <LifecycleButtons
          actions={schema.lifecycle_actions[item.status ?? ""] ?? []}
          disabled={busy || conn.disconnected || dirty}
          onAct={(action, note) => void onLifecycle(action, note)}
        />
        {dirty ? <span className="muted">unsaved edits — save before a lifecycle action</span> : null}
      </footer>
    </div>
  );
}

// ------------------------------------------------------------- helpers ----

/** The schema block ships ONE default (`readiness_default`) without
 * naming its field; `readinessEnum` finds the field by that role, so
 * "readiness" is not spelled here either. */
function defaultFor(schema: SchemaBlock, field: string): string {
  return readinessEnum(schema)?.field === field ? schema.readiness_default : "";
}

function stateHint(state: string): string {
  if (state === "dangling") return "no item of that name in this backlog";
  if (state === "ambiguous") return "the name exists in more than one place";
  return "";
}

// -------------------------------------------------------------- widgets ---

function ReadOnlyField(
  { label, value, hint }: { label: string; value: string; hint: string },
) {
  return (
    <label className="field readonly">
      <span className="field-name">{label}</span>
      <input type="text" value={value} readOnly title={hint} />
      <span className="field-hint">{hint}</span>
    </label>
  );
}

function FieldEditor(props: {
  name: string;
  value: string;
  current: unknown;
  enumValues: string[] | undefined;
  placeholder: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const { name, value, current, enumValues, placeholder, disabled, onChange } = props;
  if (!isEditableValue(current)) {
    // Lists and maps (e.g. `related:`) have no honest single-line
    // widget, and guessing one would rewrite the value's SHAPE.
    return (
      <ReadOnlyField
        label={name}
        value={displayValue(current)}
        hint="list/map value — edit it on disk"
      />
    );
  }
  return (
    <label className="field">
      <span className="field-name">{name}</span>
      {enumValues ? (
        <select value={value} disabled={disabled}
          onChange={(e) => onChange(e.target.value)}>
          <option value="">—</option>
          {enumValues.map((v) => <option key={v} value={v}>{v}</option>)}
          {value && !enumValues.includes(value)
            ? <option value={value}>{value} (not in the schema)</option>
            : null}
        </select>
      ) : (
        <input
          type="text"
          value={value}
          placeholder={placeholder}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </label>
  );
}

function StaleChallenge(props: {
  challenge: Challenge;
  mine: string;
  onTakeTheirs: () => void;
  onOverwrite: () => void;
}) {
  return (
    <div className="banner banner-warn challenge">
      <p>
        <strong>Someone else wrote this file.</strong> Your save was refused
        against the version you loaded. Here is what is on disk now, beside
        what you have.
      </p>
      <div className="challenge-panes">
        <div>
          <h3>on disk</h3>
          <pre>{props.challenge.text}</pre>
        </div>
        <div>
          <h3>yours (body)</h3>
          <pre>{props.mine}</pre>
        </div>
      </div>
      <div className="actions">
        <button type="button" className="button" onClick={props.onTakeTheirs}>
          Take theirs (discard my edits)
        </button>
        <button type="button" className="button danger" onClick={props.onOverwrite}>
          Overwrite with mine
        </button>
      </div>
    </div>
  );
}

/** The one action that carries a note: the server appends it as the
 * item's `## Resolution` section and refuses the call without it. The
 * schema block says which ACTIONS a status offers, not which of them
 * prompt, so this stays keyed by the action name — an action name, not
 * a status, and never a rule about who may do what. */
const NOTED_ACTION = "resolve";

/**
 * Whatever the server says this item's status allows — no status is
 * named here, and an action the client has never heard of still renders
 * (the server validates the call it receives).
 */
function LifecycleButtons(props: {
  actions: string[];
  disabled: boolean;
  onAct: (action: "resolve" | "drop" | "revive", note?: string) => void;
}) {
  const [note, setNote] = useState<string | null>(null);
  if (!props.actions.length) return null;

  const act = (action: string, text?: string) =>
    props.onAct(action as "resolve" | "drop" | "revive", text);

  return (
    <>
      {props.actions.map((action) => (
        <button
          key={action}
          type="button"
          className="button"
          disabled={props.disabled}
          onClick={() => (action === NOTED_ACTION ? setNote("") : act(action))}
        >
          {label(action)}{action === NOTED_ACTION ? "…" : ""}
        </button>
      ))}
      {note !== null ? (
        <div className="modal" role="dialog" aria-label={`${NOTED_ACTION} item`}>
          <div className="modal-card">
            <h2>{label(NOTED_ACTION)}</h2>
            <p className="muted">
              Resolved items carry a <code>## Resolution</code> section — the
              server appends this note as one, and refuses without it.
            </p>
            <textarea
              value={note}
              autoFocus
              rows={6}
              onChange={(e) => setNote(e.target.value)}
              placeholder="what actually happened"
            />
            <div className="actions">
              <button type="button" className="button" onClick={() => setNote(null)}>
                Cancel
              </button>
              <button
                type="button"
                className="button primary"
                disabled={!note.trim()}
                onClick={() => { act(NOTED_ACTION, note); setNote(null); }}
              >
                {label(NOTED_ACTION)}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}

/** Display only: the server's verb with a capital on it. */
function label(action: string): string {
  return action.charAt(0).toUpperCase() + action.slice(1);
}

// -------------------------------------------------------- raw repair -----

function RawRepair(props: {
  domain: string;
  project: string;
  itemKey: string;
  reason: string;
  /** Whole-file text, straight off the item payload. */
  raw: string;
  sha: string;
  disabled: boolean;
  onSaved: () => void;
}) {
  // `state` is what the SERVER last told us the file is; `draft` is the
  // textarea. A save writes draft against state.sha; a 409 replaces
  // both with what is on disk now.
  const [state, setState] = useState({ text: props.raw, sha: props.sha });
  const [draft, setDraft] = useState(props.raw);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // A poll (or a repair by someone else) moved the file under us: adopt
  // it while the draft is untouched, flag it once it is not.
  useEffect(() => {
    if (props.sha === state.sha) return;
    if (draft === state.text) {
      setState({ text: props.raw, sha: props.sha });
      setDraft(props.raw);
    } else {
      setError("this file changed on disk while you were editing — saving "
        + "will be refused until you reload");
    }
  }, [props.raw, props.sha, state.sha, state.text, draft]);

  async function save() {
    setBusy(true);
    try {
      const res = await putRaw(props.domain, props.project, props.itemKey,
        draft, state.sha);
      setState({ text: draft, sha: res.sha });
      setError(null);
      pushToast("raw file written");
      props.onSaved();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.code === "stale") {
        const current = (e.payload as unknown as StalePayload).current;
        setState(current);
        setError("the file changed on disk — it is reloaded below; "
          + "re-apply your repair");
        setDraft(current.text);
      } else if (e instanceof ApiError) {
        setError(e.reason);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <div className="crumbs">
        <Link to={projectPath(props.domain, props.project)}>← backlog</Link>
        <span className="row-key">{props.itemKey}</span>
      </div>
      <div className="banner banner-error">
        <strong>This file needs repair.</strong> {props.reason}
      </div>
      <p className="muted">
        Structured editing is refused until it parses — this is the whole
        file, exactly as it is on disk. Fix it and save.
      </p>
      {error ? <div className="banner banner-warn">{error}</div> : null}
      <textarea
        className="raw-editor"
        value={draft}
        spellCheck={false}
        onChange={(e) => setDraft(e.target.value)}
        disabled={props.disabled}
      />
      <div className="actions">
        <button
          type="button"
          className="button primary"
          disabled={busy || props.disabled || draft === state.text}
          onClick={() => void save()}
        >
          Save raw file
        </button>
      </div>
    </div>
  );
}
