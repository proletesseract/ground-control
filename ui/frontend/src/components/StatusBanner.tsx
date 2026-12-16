/**
 * The disconnected banner (design V4/W6). One banner, top of the app,
 * driven by api.ts's shared connection state: a failed fetch, a dead
 * session (401) or an auth refusal (403) puts it up, and the next
 * successful poll takes it down without anyone reloading anything.
 */
import { useConnection } from "../api";

export function StatusBanner() {
  const conn = useConnection();
  if (!conn.disconnected) return null;
  return (
    <div className="banner banner-error" role="alert">
      <strong>Disconnected</strong> — the server is unavailable or was
      restarted. Relaunch it and open the printed <code>?token=</code> URL;
      editing is disabled until it answers again.
      {conn.reason ? <span className="banner-detail"> ({conn.reason})</span> : null}
    </div>
  );
}
