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

`/check` on the same address is a connection check: it shows the page is
on HTTPS and records four seconds from the microphone, kept on the phone.

## What the demo shows

- A queue with one item per waiting task. A gate is one item, and the
  agent walks it one question at a time.
- A conversation per task. Type, or dictate with the phone keyboard's own
  microphone; nothing goes until you press Send.
- Options with the recommended one first. Locking one in is two presses,
  pick then confirm, and sends one fixed line built by the server, never
  from what you typed.
- The failure screens: desktop unreachable, session ended, the session
  moved on, delivered but not picked up. Your text is kept in each.
- Read aloud with the browser's voice; voice off hides it all.
- The **Demo** pill chooses what the next send does, and resets the demo.

## Files

| File | What it is |
|---|---|
| `server.py` | Stdlib HTTP server: the page, and the JSON API below |
| `demo.py` | The fake backend: three tasks, canned replies |
| `page/` | The phone page: `index.html`, `app.js`, `style.css`, `check.html`. No build step |
| `test_remote.py` | Unit tests; `tests/test_matrix.py` runs them |

## The wire format (v1, agreed in slice 1)

All JSON. Every payload from the demo carries `"demo": true`.

- `GET /api/queue` → `{tasks: [{task, title, stage, round, kind, line,
  waiting_since, unseen}]}` — only tasks that are waiting on you, one each.
- `GET /api/task/<task>` → `{task, title, stage, round, kind, state, wait,
  pending, turns}`. `state` is `waiting` (a `wait` id is set and you may
  send), `sent` (your message is in the session's slot), `working`, or
  `ended`. `pending` is `{id, status: delivered|picked_up, sent_at, late}`;
  `late` is judged on the server's clock. Each turn is `{id, from:
  agent|you, at, text, say, options}`; `say` is the spoken form (null:
  speak `text`); `options` is `[{n, title, detail, recommended, line}]`,
  where `line` is the exact text a lock-in of it sends. Only the latest
  agent turn's options are live, and only while `state` is `waiting`.
  Your turns add `via` (`phone`, or `desk` from slice 2) and `lockin`.
- `POST /api/send {task, wait, text}` and `POST /api/lockin {task, wait,
  option}` → `200 {ok, status: delivered, message, sent}`, or `409 {ok:
  false, reason: session_ended|stale_wait, text}` (your text echoed back).
  A send names the `wait` it answers; each wait takes one message.
- A `502`, or no answer at all, means the desktop is unreachable.
- POSTs must send `Content-Type: application/json` and `X-GC-Remote: 1`.
