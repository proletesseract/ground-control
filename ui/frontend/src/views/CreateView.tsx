/**
 * Create — a form over `gc backlog add` (D12: the engine creates items,
 * the UI never hand-rolls the file).
 *
 * The kebab check here is UX only: the same rule is enforced server-side
 * (gccli.NAME_RE) and that is the one that decides. The body is seeded
 * with `# <title>` because the H1 is the item's LABEL (V3) — kept in
 * sync with the title until the user touches the body, and the server
 * prepends one anyway as the backstop.
 */
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import MDEditor from "@uiw/react-md-editor";
import { ApiError, postCreate, useBacklog, useConnection } from "../api";
import { pushToast } from "../components/Toasts";
import { itemPath, projectPath } from "../routes";

const KEBAB = /^[a-z0-9]+(-[a-z0-9]+)*$/;

export function CreateView() {
  const { domain = "", project = "" } = useParams();
  const navigate = useNavigate();
  const conn = useConnection();
  const collection = useBacklog(domain, project);
  const schema = collection.data?.schema;

  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [priority, setPriority] = useState("");
  const [lane, setLane] = useState("");
  const [body, setBody] = useState("");
  const [bodyTouched, setBodyTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const nameOk = KEBAB.test(name);
  const seeded = bodyTouched ? body : (title ? `# ${title}\n\n` : "");

  function onTitle(next: string) {
    setTitle(next);
    if (!bodyTouched) setBody(next ? `# ${next}\n\n` : "");
  }

  async function submit() {
    setBusy(true);
    setFailure(null);
    try {
      const res = await postCreate(domain, project, {
        name,
        title,
        priority: priority || undefined,
        lane: lane || undefined,
        body: seeded,
      });
      pushToast(`created ${res.key}`);
      navigate(itemPath(domain, project, "backlog", res.key));
    } catch (e) {
      if (e instanceof ApiError && e.status !== 0) {
        // 502 gc-failed may name a PARTIALLY created file — show the
        // server's words verbatim, never a summary.
        setFailure(e.reason);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <div className="crumbs">
        <Link to={projectPath(domain, project)}>← backlog</Link>
      </div>
      <h1>New backlog item</h1>

      {failure ? (
        <div className="banner banner-error">
          <strong>gc refused or failed.</strong>
          <pre>{failure}</pre>
        </div>
      ) : null}

      <div className="field-grid">
        <label className="field">
          <span className="field-name">name (the filename, kebab-case)</span>
          <input
            type="text"
            value={name}
            autoFocus
            placeholder="contained-network-allowlist"
            onChange={(e) => setName(e.target.value)}
          />
          {name && !nameOk ? (
            <span className="field-hint error">
              lowercase words joined by single hyphens, no task number
            </span>
          ) : (
            <span className="field-hint">
              the filename is the item's identity — no task number
            </span>
          )}
        </label>

        <label className="field">
          <span className="field-name">title</span>
          <input
            type="text"
            value={title}
            onChange={(e) => onTitle(e.target.value)}
          />
          <span className="field-hint">becomes the body's H1 — the label</span>
        </label>

        <label className="field">
          <span className="field-name">priority</span>
          <select value={priority} onChange={(e) => setPriority(e.target.value)}>
            <option value="">—</option>
            {(schema?.priority_bands ?? []).map((b) => (
              <option key={b} value={b}>{b}</option>
            ))}
          </select>
        </label>

        <label className="field">
          <span className="field-name">lane</span>
          <select value={lane} onChange={(e) => setLane(e.target.value)}>
            <option value="">—</option>
            {(schema?.enums.lane ?? []).map((l) => (
              <option key={l} value={l}>{l}</option>
            ))}
          </select>
        </label>
      </div>

      <section className="body" data-color-mode="light">
        <h2>body</h2>
        <MDEditor
          value={seeded}
          height={360}
          onChange={(v) => { setBodyTouched(true); setBody(v ?? ""); }}
          previewOptions={{ skipHtml: true }}
        />
      </section>

      <div className="actions">
        <button
          type="button"
          className="button primary"
          disabled={!nameOk || !title.trim() || busy || conn.disconnected}
          onClick={() => void submit()}
        >
          Create
        </button>
        <span className="muted">
          runs <code>gc backlog add</code> — it makes the file and its
          checkpoint commit
        </span>
      </div>
    </div>
  );
}
