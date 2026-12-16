# Ground Control UI

A localhost web UI over a Ground Control instance. v1 scope: the
backlog — browse, edit, rank, resolve/drop/revive, create — plus a
read-only tasks stub proving the second-kind contract. The server is
Python stdlib + PyYAML (the dependency the engine already carries);
the frontend is a committed static build, so **running the UI needs no
node** — node is a build-time toolchain only.

## Launch

    gc ui                           # from anywhere inside the instance
    gc ui --no-browser --port 5000

`gc ui` pins `--root` to the instance gc resolved and execs the server,
so it refuses where every other gc command refuses (outside an
instance, or on an unmigrated tree — run `gc update`). It is a human
keystroke: the hook blocks it for agent sessions, since the UI's
create path runs `gc backlog add`. The server is still runnable
directly, e.g. to serve another instance from this checkout:

    python3 ui/server.py --root ~/my-instance

The server binds 127.0.0.1 only, probes upward from port 4517 if
taken, prints the instance root it resolved and a URL carrying a
one-time token, and opens your browser at it. Open that exact URL —
it exchanges the token for a session cookie and the address bar drops
the token. Both secrets die with the process: after a restart the old
tab shows the disconnected banner and you sign back in via the freshly
printed URL.

A root with no `domains/*/projects/*` is refused at launch — an empty
template checkout would otherwise render a convincing UI over nothing.

## What the UI writes (and what it never does)

- Field and body edits, rank drags, and resolve/drop/revive land as
  **working-tree edits only** — the UI never runs git. You review the
  diff and commit, exactly as with an agent session's output.
- **Create** shells out to `bin/gc backlog add` (which makes the
  engine's checkpoint commit), then splices your body text in as a
  working-tree edit. The UI adds no second implementation of item
  creation — and no promotion path exists in it at all.
- All write logic lives in the Python server (`ui/srv/`); the frontend
  sends intent and renders verdicts (D12). Porting these writes behind
  `gc` commands is a tracked follow-up (backlog:
  `ui-writes-port-to-gc-commands`).
- Status moves its file: resolve → `backlog/resolved/`, drop →
  `backlog/dropped/`, revive → the root. The UI relocates **only the
  statuses it writes** — items gc stamps (`promoted`, `superseded`)
  are never moved, wherever they sit (task decision D11). "Normalize
  locations" repairs open/resolved/dropped items whose folder
  disagrees with their status; it, too, leaves gc's statuses alone.
- Two roots, one sentence: the server's own code and `lib/gclib.py`
  come from the checkout the server runs from, while create runs the
  SERVED instance's `bin/gc` — the same commit when you serve the
  instance you run from (both arrive through `gc update`); with
  `--root` at another instance, that instance's engine must be as new
  as the UI's, or create fails loudly (502) rather than guessing.

## Concurrency & durability

Every mutation is serialized through one in-process lock and starts
from a fresh read. Every edit of an EXISTING item — field/body edit,
raw repair, rank drop, lifecycle action — must present the file sha it
was based on (`baseSha`); a mismatch is a 409 challenge showing what's
on disk now — take theirs or overwrite, your call. Create and
normalize carry none: create refuses a name that already exists, and
normalize acts only on what it reads under the lock. Each file write
is atomic (tempfile + fsync + rename) — per FILE, not per operation: a
rank drop that rebalances a band rewrites several files, and a crash
mid-rebalance leaves some rewritten and some not (every file still
valid; the band's order partly renumbered). Edits from outside the UI
(editor, agent, engine) show up within the 2s poll. The residual race — an
outside writer landing between our rename and its own — is shared
filesystem reality, same as two editors on one file; last write wins
there, and the poll surfaces it.

Frontmatter edits are **byte-splices** at parsed value ranges:
untouched bytes never pass through a serializer, so comments (the
engine's `# -> task …` annotations included), key order, spacing,
CRLF and BOM all survive by construction. Files the parser cannot
handle safely (missing or unclosed frontmatter, broken YAML, a
non-mapping or flow-style `{...}` frontmatter, duplicate keys, anchors
or aliases, custom tags, over-deep nesting — `ui/srv/yamldoc.py` is
the full list) are always **rendered** — flagged needs-repair with the
error — and their only write path is the raw whole-file editor. The
same holds for a **duplicate identity** (one filename in two backlog
folders): structured writes are refused on both copies, and since the
filename IS the identity, the fix is renaming or removing a copy on
disk — the row's message names both.

## Auth — the threat model, honestly

The adversary is a **hostile website in your browser** (drive-by
localhost scans, DNS rebinding, CSRF) — not a hostile local user: any
local process can already edit the instance files directly, so the UI
adds nothing to defend there.

Walls, in request order (`ui/srv/auth.py`):

1. **Host allowlist** — only `127.0.0.1:<port>` / `localhost:<port>`;
   kills DNS rebinding.
2. **Token → cookie exchange** — per-launch token in the printed URL,
   swapped for an HttpOnly SameSite=Lax cookie scoped by port + root
   hash (two instances never share a session).
3. **Cookie on everything** — static files included; no session, no
   bytes.
4. **Mutations** additionally require Origin exactly equal to the
   UI's own origin, the custom `X-GC-UI: 1` header (forces a CORS
   preflight, which the server always refuses), and a JSON content
   type.

**Accepted consequences**, named rather than hidden:

- Plain HTTP on loopback — no TLS; anyone who can read your loopback
  traffic already owns the machine.
- The token appears once in the launch URL (and your terminal
  scrollback); it mints a cookie and is useless cross-origin.
- No CSRF token per request — SameSite=Lax + exact-Origin + forced
  preflight are the layered substitute, which is the current Jupyter
  posture.
- `--dev-origin <url>` (default **off**) additionally accepts that one
  Origin on mutations, for the vite dev server only. Don't run it
  outside frontend development.
- npm supply chain is a build-time exposure (design D10): exact
  version pins + committed lockfile + committed `dist/`, so runtime
  never touches the registry.

## Dev workflow (frontend changes)

    npm --prefix ui/frontend ci          # once, exact lockfile install
    npm --prefix ui/frontend run dev     # vite dev server :5173
    python3 ui/server.py --dev-origin http://localhost:5173

    npm --prefix ui/frontend run test    # vitest logic units
    npm --prefix ui/frontend run build   # tsc strict + vite → ui/dist/

Server tests:

    python3 -m unittest discover -s ui/test -v

**Rule:** any frontend source change regenerates `ui/dist/` in the
same commit series — the committed dist must always match its source
(`ui/check.py`'s dist step is the check).

## Checks — the dist and the browser, from any stage

    python3 ui/check.py --out <task>/shared/outbox

One command, two halves, run from a temp snapshot of `ui/frontend` (so
it never writes the checkout, and review's read-only mount is fine):

- **dist** — rebuilds the working tree's frontend source fresh and
  requires it byte-identical to `ui/dist/`, content-hashed filenames
  included. The `ui/dist/` side is the files git would ship, so an
  ignored file there (a `.DS_Store`) is not compared.
- **smoke** — the Playwright suite in `ui/frontend/e2e/` (`*.e2e.ts`,
  which Vitest never collects), driving the checkout's committed
  `ui/dist/` through `ui/test/e2e_fixture.py`: a fixture instance per
  test, built from the `{backlog path: file text}` the test spells out.

The smoke half needs a browser, which only the `ground-control-ui` image
carries (`docker/ui.Dockerfile`; a project opts in with
`GC_CONTAINER_IMAGE=ground-control-ui:latest` in its `.env`). With no
browser, or one baked at a different Playwright version than
`package-lock.json` pins, the command fails and prints the rebuild — it
never skips, so a green run always means the suite ran. The dist half
still reports its own result.

Each run gets a timestamped folder under `--out`: `check.log`,
`dist-diff.txt` (plus `dist-fresh/` on a mismatch), `results.json`, the
HTML `playwright-report/`, and screenshots and traces for failures in
`test-results/`. A task's `shared/outbox/` is git-ignored, and it is the
place the operator looks. Stdout ends with one summary line for the round doc,
e.g. `ui/check: PASS — dist ok, smoke 4/4 ok — <run folder>`.

A run folder is agent-written. Open its HTML report and traces as
untrusted content, never in a browser profile or behind a server that
carries credentials.

A round that adds or changes UI behaviour adds a smoke test for it.

**Screenshots** — for LOOKING at a change rather than asserting on it.
On the ui image, with the CLI at the baked browser's version:

    PW="npx -y playwright@$GC_PLAYWRIGHT_VERSION"
    OUT=<task>/shared/outbox/shots; mkdir -p "$OUT"
    FIX=$(mktemp); AUTH=$(mktemp)
    # the helper serves until its stdin closes; the sleep holds it open
    (echo '{"alpha.md": "---\nstatus: open\npriority: high\n---\n\n# Alpha\n"}'; sleep 600) \
      | python3 -B -E ui/test/e2e_fixture.py > "$FIX" &
    until [ -s "$FIX" ]; do sleep 0.2; done
    URL=$(jq -r .url "$FIX"); BASE=$(jq -r .base "$FIX")
    $PW screenshot --save-storage="$AUTH" "$URL" "$OUT/home.png"
    $PW screenshot --load-storage="$AUTH" --wait-for-selector=.row \
      --wait-for-timeout=1000 "$BASE/testdom/testproj/backlog" "$OUT/backlog.png"
    kill %1; rm -f "$FIX" "$AUTH"

The first call walks the token exchange and saves the cookie; the
second loads it and opens any route. The selector wait fires on the
FIRST row, while other panels (the nav tree) may still be fetching —
the extra second lets the page settle, or the capture shows "loading…"
where nothing is wrong. Then read the PNG back (the Read
tool shows an image). To look at a real instance instead, serve it with
`python3 -B ui/server.py --root <instance> --no-browser` and use the
URL it prints. Screenshots gate nothing: only the suite's assertions do.

## Demo checklist (build gate, real instance)

`ui/check.py` now covers step 9 whole, and parts of steps 2, 5, 7 and 8
on fixture data (marked below); the rest stays a human walk.

1. Launch from the template checkout with `--root <instance>`;
   resolved root printed; browser opens authed (AC1).
2. List: exactly the open items; TEMPLATE.md/README.md/`_`-notes
   absent; needs-repair rows visible with errors; sorts by rank,
   created and lane; filters by status, priority, lane and readiness;
   search hitting body text (AC2, AC3). *Smoke covers: a duplicate
   identity's two needs-repair rows, and the raw-repair message naming
   both keys.*
3. Detail render incl. a `related:` link into `resolved/` followed,
   and a dangling link inert (AC4, AC17).
4. Readiness: default-draft, toggle, filter (AC11).
5. Drags on a fixture copy where the diff is the instrument: in-band
   byte-minimal splice, cross-band priority rewrite, and the
   filter-hiding-neighbors case refused with a 409 toast (AC5, AC6).
   *Smoke covers only the affordance: drag handles on the open tab's
   bands, none on the promoted tab.*
6. Create: demo + code inspection of the landed `bin/gc` showing no
   stamp path exists; `git status` before/after → exactly the
   engine's pathspec-scoped commit plus the body edit in the working
   tree (AC8, AC16).
7. Freshness: terminal edit appears ≤2s; stale save challenged with
   diff; delete-while-open → tombstone; server restart →
   disconnected banner, mutations disabled, recovery via new URL
   (AC9). *Smoke covers: server gone → the banner, with Normalize and
   drag disabled.*
8. Location repair, D11-scoped: put a `status: resolved` item in the
   backlog root, watch the banner, Normalize moves it — and the
   promoted-in-root items (the engine's stamp-in-place norm) are
   untouched by it. *Smoke covers: the banner's count excludes
   needs-repair rows, in singular and plural wording.*
9. Rebuild check — **run `python3 ui/check.py --out <dir>`**: its dist
   step requires a fresh build byte-identical to the committed dist
   (D10's integrity check).
10. Strip node from PATH → gc, the hook, and the served UI all fully
    functional (AC19).

## Adding a kind (the AC13 contract)

A new browsable artifact kind = its adapter module + one line in
`ui/srv/kinds/registry.py`, plus its view component + one line in
`ui/frontend/src/routes.ts`. Nothing else changes. Adapters implement
`read_collection(project_dir)` / `read_item(project_dir, key)`;
write surfaces are kind-specific routes by design, not part of the
registry contract.
