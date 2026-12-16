/**
 * Tasks — the walking skeleton's second kind (AC13).
 *
 * Read-only on purpose: tasks advance by the operator's gc keystrokes,
 * never from a browser. Its whole cost is this file plus one entry in
 * routes.ts — which is the structural claim AC13 makes.
 */
import { useParams } from "react-router-dom";
import { useTasks } from "../api";

export function TasksStubView() {
  const { domain = "", project = "" } = useParams();
  const poll = useTasks(domain, project);
  const items = poll.data?.items ?? [];

  return (
    <div className="page">
      <h1>{domain} / {project} — tasks</h1>
      <p className="muted">
        read-only: stage transitions are host keystrokes (<code>gc</code>),
        never UI writes.
      </p>

      {poll.loading ? <p className="muted">loading…</p> : null}
      {poll.error && poll.error.status !== 0 ? (
        <div className="banner banner-error">{poll.error.message}</div>
      ) : null}

      <table className="table">
        <thead>
          <tr>
            <th>task</th>
            <th>stage</th>
            <th>round</th>
            <th>lane</th>
            <th>bar</th>
            <th>gates</th>
          </tr>
        </thead>
        <tbody>
          {items.map((task) => (
            <tr key={task.key} className={task.needs_repair ? "broken" : ""}>
              <td>
                {task.label}
                {task.needs_repair ? (
                  <span className="chip chip-error" title={task.needs_repair}>
                    unreadable state.yaml
                  </span>
                ) : null}
                {task.fields.branch
                  ? <div className="muted">{task.fields.branch}</div>
                  : null}
              </td>
              <td>{task.fields.stage ?? "—"}</td>
              <td>{task.fields.round ?? "—"}</td>
              <td>{task.fields.lane ?? "—"}</td>
              <td>{task.fields.bar ?? "—"}</td>
              <td>
                {(task.fields.gates ?? []).map((gate) => (
                  <span key={gate} className="chip">{gate}</span>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {!poll.loading && !items.length ? (
        <p className="muted">no tasks in this project</p>
      ) : null}
    </div>
  );
}
