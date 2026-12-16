/**
 * The left sidebar: domains -> projects (R1's proportionate drill-down
 * for a 1x1 tree), then the kind tabs for whatever project is open.
 *
 * The tabs come from routes.ts (AC13) — this file names no kind.
 */
import { Link, NavLink, useLocation } from "react-router-dom";
import { useFetchOnce } from "../api";
import { KINDS, parseLocation, projectPath } from "../routes";
import type { Tree } from "../types";

export function Nav() {
  const location = useLocation();
  const here = parseLocation(location.pathname);
  const tree = useFetchOnce<Tree>("/api/tree");

  return (
    <nav className="nav">
      <Link to="/" className="nav-brand">ground control</Link>

      {tree.loading ? <p className="muted">loading…</p> : null}
      {tree.error ? <p className="muted">tree unavailable</p> : null}

      {(tree.data?.domains ?? []).map((domain) => (
        <div key={domain.name} className="nav-domain">
          <div className="nav-domain-name">{domain.name}</div>
          <ul className="nav-projects">
            {domain.projects.map((project) => {
              const open = here.domain === domain.name && here.project === project;
              return (
                <li key={project}>
                  <Link
                    to={projectPath(domain.name, project)}
                    className={open ? "nav-project open" : "nav-project"}
                  >
                    {project}
                  </Link>
                  {open ? (
                    <ul className="nav-kinds">
                      {KINDS.map((k) => (
                        <li key={k.kind}>
                          <NavLink
                            to={projectPath(domain.name, project, k.kind)}
                            className={({ isActive }) =>
                              isActive ? "nav-kind active" : "nav-kind"}
                          >
                            {k.label}
                          </NavLink>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}
