# Ground Control remote — answer waiting sessions from your phone

A small server on the desktop that serves one page to your phone. The phone
reaches it over Tailscale. It shows the sessions waiting on you, and what
you send is typed into the waiting session's terminal, as if you had typed
it at the desk (D20). It cannot launch, approve, close or merge anything,
and it runs no `gc` command.

**Status: slice 2 of GC2-phone-remote** — live sessions, real replies.
`--demo` still serves the fake tasks from slice 1. Notifications are slice
3; Cranny's voice and pictures slice 4. The overview — the pieces, how
they connect, the data flows, what is real and what is planned — is
[`docs/phone-remote.md`](../docs/phone-remote.md).

## Run it

On the desktop, in a terminal of its own (it holds the terminal), from the
instance root:

```
./bin/gc remote
```

It listens on `127.0.0.1:4527` only (`--port N` to change; there is no
probing upward, because the Tailscale mapping below names the port).
`./bin/gc remote --demo` serves the fake tasks instead, with no pairing.

**Once: share the port on your tailnet.** On a Windows host with WSL2, in
PowerShell:

```
tailscale serve --bg --https=8443 http://127.0.0.1:4527
```

`tailscale serve status` prints the address. Use `serve`, never `funnel`:
funnel puts the page on the public internet. Undo with
`tailscale serve --https=8443 off`.

**Once: tell the server that address.** Every request must name an allowed
host (a guard against DNS rebinding), and the phone's request names the
tailnet address with its port:

```
./bin/gc remote --host <desktop>.<tailnet>.ts.net:8443
```

(Served on 443 instead, the browser leaves the port out: give the bare
name.) Loopback (`127.0.0.1:<port>`, `localhost:<port>`) is always allowed.

**Once per phone: pair it.** Each `gc remote` start prints a pairing link,
`https://<address>/pair#<code>`. Open it on the phone (Tailscale on): the
phone gets a device cookie and the page opens. The link works once, for 10
minutes, and burns after 5 wrong tries; restart `gc remote` for a new one.
The cookie lasts a year. `./bin/gc remote --forget-devices` unpairs every
phone. Paired devices are kept (as hashes, never the cookie itself) in
`~/.config/gc-remote/devices.json`, outside every repository, so no
session container can read them.

**If the phone has a password manager** (Bitwarden, 1Password and the
like), add this address to its never-fill list once. On Android those apps
fill through the phone's own autofill service, which the page's "don't fill
this box" markers cannot switch off, and an autofill pop-up taking focus
drops the keyboard while you type. In Bitwarden that is the auto-fill block
list in its settings: add the address WITHOUT the port,
`https://<desktop>.<tailnet>.ts.net` (it accepts only an `http` or `https`
address, and the rule then covers every port).

`/check` on the same address is a connection check: it shows the page is
on HTTPS and records four seconds from the microphone, kept on the phone.

## How a message reaches a session

- **Who is waiting** comes from the task event log (`docs/event-log.md`):
  a live launch whose last turn has ended, with no prompt after it, no
  sub-agent and no background task still running. One queue item per task.
- **Sending** types into that session's terminal through Docker's attach
  API: `gc launch` names every container `gc-<launch id>`, the id the
  launch's event file is named after. Your text goes in as one paste,
  under a first line `PHONE MESSAGE FROM THE OPERATOR:`, then Enter. The
  session's constitution (`CLAUDE.md`, "Phone messages") says what that
  line means. A lock-in goes in as its own fixed line, built by the server
  from the option the session offered.
- **One filter is the only way in** (`keyboard.py`). It treats every
  message as untrusted, typed or dictated, and refuses rather than cleans:
  control or invisible characters, a first character `/` (a command) or
  `!` (a shell escape), a line that fakes a lock-in or a phone-message
  header, or more than 4,000 characters. The page keeps your text and says
  why.
- **One message per wait.** Answer at the desk instead, and the phone's
  chance is gone: a late send is refused and your text kept. A message the
  session has not picked up after 15 seconds is marked late: something on
  the desk screen (a dialog) may be in the way, so answer at the desk.
- **Options** come from a `gc-phone` block at the end of the session's
  reply (the format is in `CLAUDE.md`); a block that does not parse shows
  as plain text, with no buttons.
- **Where it keeps its own state** (what you sent, what you marked done,
  what you have read): `~/.local/state/gc-remote/`, outside every
  repository. Nothing the remote handles is committed to git.

## What the page shows (and the demo fakes)

- A queue: one item per task waiting on you (a gate is one item, and the
  agent walks it one question at a time), then the tasks you have answered,
  which stay until you mark them done, so you can read the reply first. A
  task waiting on you, or with your answer still in flight, cannot be
  marked done.
- A **Done** tab: what you closed in the last 7 days, read-only. A closed
  task that waits on you again comes back to the queue as new.
- A quiet "N waiting at the desk" line for tasks waiting only for a
  keystroke at the desk (a gate verdict). They are not waiting on you, so
  they are not in the queue; tap the line to read them, read-only. The
  demo's gate ends there after its third answer.
- A conversation per task, opened at the start of the latest reply. Type,
  or dictate with the phone keyboard's own microphone; nothing goes until
  you press Send.
- **Mark as done** appears at the bottom of a conversation, and as a small
  button on its row in the list, once the reply is back and nothing is in
  flight. Read-only views (the desk line, Done) end with **Back to the list**.
- Options as compact rows, all at once: title and a short line under it,
  the recommended one first; tap a row for the detail. Locking one in is
  two presses, **Pick this** then confirm, and sends one fixed line built
  by the server, never from what you typed.
- The failure screens: desktop unreachable, session ended, the session
  moved on, delivered but not picked up. Your text is kept in each.
- Read aloud with the browser's voice. A reply that waits on you is read
  as it opens, options included; **Settings** turns that off, or turns
  voice off altogether. Every reply keeps its Listen button.
- In the demo only: the **Demo** pill chooses what the next send does,
  and resets the demo.

## Files

| File | What it is |
|---|---|
| `server.py` | Stdlib HTTP server: the page, and the JSON API below; Host allowlist, pairing, the POST wall |
| `live.py` | The real backend: the event log in, typed messages out |
| `keyboard.py` | The only path to a session's keyboard: the filter and the Docker attach |
| `richtext.py` | A reply's Markdown read into blocks for the page, and its spoken form |
| `auth.py` | Device pairing, the device cookie, the Host allowlist |
| `demo.py` | The fake backend: three tasks, canned replies |
| `page/` | The phone page: `index.html`, `app.js`, `style.css`, `check.html`, `pair.html`, `pair.js`. No build step |
| `test_remote.py`, `test_guards.py` | Unit tests, and the walls' property tests; `tests/test_matrix.py` runs both |
| `check.py`, `page_check.mjs` | The page check: drives the page in a headless browser (below) |

## The page check

```
python3 remote/check.py --out <task>/shared/outbox
```

Starts the demo server on a free loopback port, and an unpaired live
server on another (an empty instance root, its device file and state in
temp) for the pairing screens, and drives the page at
phone size in the headless Chromium the `ground-control-ui` image ships,
over the DevTools protocol from Node (no npm packages). Each run writes a
timestamped folder under the output directory: the log, one line per
check, and screenshots. The last line of output is a one-line summary.
It fails loudly when there is no browser or no Node, so "0 failed" always
means the checks ran. What it cannot check is a real phone: the keyboard,
the voice and the network leg are tried by hand.

## The wire format (v1, agreed in slice 1; slice 2 additions at the end)

All JSON. Every payload from the demo carries `"demo": true`; from the live
backend, `"demo": false`.

- A task entry is `{task, title, stage, round, kind, line, state, since,
  unseen, can_close, closed_at, progress}`. `state` is `waiting` (on you: a `wait`
  id is set and you may send), `sent` (your message was typed into the session), `working`, `ended`, or `desk` (waiting only for a keystroke at
  the desk: nothing to send from the phone). `since` is when it entered
  that state. `progress` is `{answered, total}` for a task of several
  questions (a gate), else null. `unseen` means a reply you have not opened. `can_close` is
  the server's ruling: never true while the task waits on you or at the
  desk, or while your message is still with the session. `closed_at` is set once you close it.
- `GET /api/queue` → `{tasks, desk, done}`: `tasks` is every task not
  closed and not at the desk, the waiting ones first (oldest first), then
  the answered ones (newest first); `desk` is the tasks at the desk;
  `done` is what you closed in the last 7 days, newest first.
- `GET /api/task/<task>` → the entry plus `{wait, pending, turns}`.
  `pending` is `{id, status: delivered|picked_up, sent_at, late}`; `late`
  is judged on the server's clock. Each turn is `{id, from: agent|you,
  at, text, say, options}`, and an agent turn adds `blocks`; `say` is the
  spoken form (null: speak `text`); `options` is `[{n, title, byline, detail, recommended,
  line}]`, where `byline` is one short line shown with the title,
  `detail` is shown on a tap, and `line` is the exact text a lock-in of it
  sends. Only the latest agent turn's options are live, and only while
  `state` is `waiting`. Your turns add `via` (`phone`, or `desk` from
  slice 2) and `lockin`.
- `POST /api/send {task, wait, text}` and `POST /api/lockin {task, wait,
  option}` → `200 {ok, status: delivered, message, sent}`, or `409 {ok:
  false, reason: session_ended|stale_wait, text}` (your text echoed back).
  A send names the `wait` it answers; each wait takes one message.
- `POST /api/close {task}` → `200 {ok}`, or `409 {ok: false, reason:
  still_waiting|in_flight|already_closed}`.
- A `502`, or no answer at all, means the desktop is unreachable.
- POSTs must send `Content-Type: application/json` and `X-GC-Remote: 1`.
- Slice 2 additions:
  - An agent turn's `blocks` is its reply (after the `gc-phone` block is
    stripped) read as a small Markdown subset by `richtext.py`: `{k: h|p,
    runs}`, `{k: li, d, n, runs}` (depth 0-3, `n` like `"3."` or null for a
    bullet), `{k: pre, text}` (a code block, or a table shown as one, with
    `table: true`). A run is `{s, t}`, `s` one of `""`, `b`, `i`, `bi`,
    `code`, or `{s: "a", t, u}` for a link, shown as `label (target)` and
    never clickable. The page draws each kind with a fixed tag and every
    string as text, so nothing in a reply becomes markup. `say` is filled
    from the same blocks, without the symbols; a code block is read as
    "Code shown on screen.". A reply over 20,000 characters is plain
    paragraphs.
  - A send that fails after typing began (the paste may be in the box) is
    answered `200 delivered`, not `503`: a retry would paste it twice, and
    the not-picked-up note covers it.
  - `409`/`503` refusals of a send also carry `empty`, `too_long`,
    `control_char`, `command`, `lockin_prefix`, `header` (the filter) and
    `unreachable` (the desktop could not type), always with `text`. The
    demo applies the same filter, so it refuses what the live backend does.
  - `421 {error: "unknown host"}` for a Host not on the allowlist, on every
    path; `401 {error: "not paired"}` for any `/api/*` without a paired
    device cookie (the page then shows "pair this phone").
  - `POST /api/pair {code}` → `200` with the device cookie, or `403`
    `wrong_code` / `no_code`. Live mode only.
  - `/api/demo` exists only under `--demo`.
  - `byline`, `detail`, `recommended`, `progress` and `desk` come from the
    session's `gc-phone` block; everything else from the event log and
    the remote's own state.
