# Ground Control remote — answer waiting sessions from your phone

A small server on the desktop that serves one page to your phone. The phone
reaches it over Tailscale. From off the desktop only your tailnet devices
can reach it; programs on the desktop itself can too, which is why slice 2
adds a device credential before anything real is behind it.

**Status: demo only (slice 1 of GC2-phone-remote).** The tasks and replies
are fake, and the page says so on every screen. Nothing reaches a session.
The real remote (live sessions, real replies) is slice 2.

## Run it

On the desktop, in a terminal of its own (it holds the terminal), from the
instance root:

```
./bin/gc remote --demo
```

It listens on `127.0.0.1:4527` only (`--port N` to change; there is no
probing upward, because the Tailscale mapping below names the port).

Then share that port on your tailnet, once. On a Windows host with WSL2,
in PowerShell:

```
tailscale serve --bg --https=8443 http://127.0.0.1:4527
```

`tailscale serve status` prints the address; open it on the phone with
Tailscale on. Use `serve`, never `funnel`: funnel puts the page on the
public internet. Undo with `tailscale serve --https=8443 off`.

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

## What the demo shows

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
- The **Demo** pill chooses what the next send does, and resets the demo.

## Files

| File | What it is |
|---|---|
| `server.py` | Stdlib HTTP server: the page, and the JSON API below |
| `demo.py` | The fake backend: three tasks, canned replies |
| `page/` | The phone page: `index.html`, `app.js`, `style.css`, `check.html`. No build step |
| `test_remote.py` | Unit tests; `tests/test_matrix.py` runs them |
| `check.py`, `page_check.mjs` | The page check: drives the page in a headless browser (below) |

## The page check

```
python3 remote/check.py --out <task>/shared/outbox
```

Starts the demo server on a free loopback port and drives the page at
phone size in the headless Chromium the `ground-control-ui` image ships,
over the DevTools protocol from Node (no npm packages). Each run writes a
timestamped folder under the output directory: the log, one line per
check, and screenshots. The last line of output is a one-line summary.
It fails loudly when there is no browser or no Node, so "0 failed" always
means the checks ran. What it cannot check is a real phone: the keyboard,
the voice and the network leg are tried by hand.

## The wire format (v1, agreed in slice 1)

All JSON. Every payload from the demo carries `"demo": true`.

- A task entry is `{task, title, stage, round, kind, line, state, since,
  unseen, can_close, closed_at, progress}`. `state` is `waiting` (on you: a `wait`
  id is set and you may send), `sent` (your message is in the session's
  slot), `working`, `ended`, or `desk` (waiting only for a keystroke at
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
  at, text, say, options}`; `say` is the spoken form (null: speak
  `text`); `options` is `[{n, title, byline, detail, recommended,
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
- Slice 2 fills `byline`, `detail`, `recommended` and `desk` from a fixed
  block at the end of the session's reply, read strictly (missing or
  malformed means plain text, no options); the rest from the event log and
  the message slots.
