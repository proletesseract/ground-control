# The phone remote — overview

What it is, what it is built from, how the pieces connect, where each
piece lives, and what is real today versus planned. How to run it, and
the wire format between page and server, are in
[`remote/README.md`](../remote/README.md).

**In one line:** a small server on the desktop serves one page to the
phone over Tailscale. The page shows the sessions waiting on you; what you
send is typed into the waiting session's terminal, as if you had typed
it at the desk.

It can only type into a session that is already waiting. It cannot launch,
approve, close or merge anything, and it runs no `gc` command.

## The pieces

**On the phone**

- Chrome, with Tailscale on.
- The page: plain HTML, CSS and JavaScript, with no build step
  (`remote/page/`). It polls the server every 2–3 seconds.
- Dictation is the phone keyboard's own microphone. Reading aloud is the
  browser's own voice.

**Between them**

- Tailscale, on Windows. `tailscale serve` takes the phone's HTTPS on port
  8443 and forwards it to the server in WSL on `127.0.0.1:4527`. Tailscale
  holds the certificate. The server itself listens on loopback only.

**On the desktop (host, outside every container)**

- `gc remote` starts `remote/server.py`: Python's standard library HTTP
  server, with no other dependency.
- Three walls before anything happens:
  - **The Host allowlist**: a request must name an allowed address, which
    guards against DNS rebinding.
  - **The device cookie**: an API call needs a cookie from a one-time
    pairing link. The cookie is stored only as a hash, in
    `~/.config/gc-remote/`.
  - **The POST wall**: a POST must send JSON with a custom header.
- `remote/live.py` reads the task event logs and decides who is waiting.
- `remote/keyboard.py` is the one door to a session's keyboard: a filter,
  then the Docker Engine API, on the socket the docker CLI names
  (`DOCKER_HOST`, else `docker context inspect`) — the same daemon
  `gc launch` uses.
- `remote/richtext.py` reads a reply's Markdown into blocks for the page,
  and into a spoken form with the symbols removed.
- The service's own state: what you sent, what you marked done, what you
  have read. It lives in `~/.local/state/gc-remote/`, outside every
  repository and every container mount.

**In the session's container**

- Claude Code, started by `gc launch` in a container named
  `gc-<launch id>`.
- Hooks report each prompt and each turn end to the launch's collector
  (`bin/gc-event`, from the logging task).
- `CLAUDE.md`, "Phone messages", tells the session what a phone message
  is and how to offer options (a `gc-phone` block).
- The question picker is denied (`.claude/settings.json`), because a
  session waiting in the picker never ends its turn.

## How they connect

```
 phone (Chrome)
    |  HTTPS, tailnet only
    v
 Windows: tailscale serve :8443
    |  HTTP, loopback
    v
 WSL host: gc remote  (server.py)
    |  reads                         |  types
    v                                v
 tasks/<task>/events/*.jsonl    Docker Engine API
    ^                           (unix socket, attach)
    |  collector (gc launch)         |
    |                                v
 hooks in the container  <----  the session's terminal
 (gc-event)                     (Claude Code)
```

The server never writes into the instance or into a container mount. It
reaches a session through one route only: typing into its terminal.

## The data flows

**Who is waiting.** The server reads each task's event files
(`docs/event-log.md`). A task is waiting when its live launch's last turn
has ended, no prompt has come after it, and no sub-agent or background
task is still running. Each task is one queue item.

**A reply reaches the phone.**

1. The session's turn ends.
2. The Stop hook sends the turn's text to the collector, which appends it
   to the launch's event file.
3. On its next poll, the server reads that file and strips any `gc-phone`
   block into option rows.
4. It reads the rest into blocks, plus a spoken form.
5. The page draws the blocks. Every string goes in as text, never as
   markup.

**A message reaches the session.**

1. You press Send.
2. The server checks that the wait you answered is still the current one.
3. The filter refuses (never cleans) control or invisible characters, a
   leading `/` or `!`, a forged header or lock-in line, or more than 4,000
   characters.
4. The text is pasted into `gc-<launch id>`'s terminal through Docker's
   attach API, under the line `PHONE MESSAGE FROM THE OPERATOR:`. Enter
   follows 0.3 seconds later.
5. The session sees an ordinary typed prompt. Its prompt hook logs it, and
   that log entry is how the server knows the message was picked up.

**A lock-in.**

1. The page sends the option's letter together with the exact line it
   showed you.
2. The server checks that line against the option the session offered,
   so a reply rewritten since then cannot change what you pressed.
3. It types one fixed line: `LOCK-IN from the phone: option <X> — <title>`.

**Answered at the desk instead.** Your desk prompt ends the wait. The
phone then refuses a late send and keeps your text.

**Pairing.**

1. `gc remote` prints a link carrying a one-time code. It works for 10
   minutes, once, and burns after 5 wrong tries.
2. Opening the link gives the phone a cookie that lasts a year. The server
   keeps only a hash of it.

## Real and planned

**Real (slices 1–2):**

- The page, with its queue, conversations, option rows, lock-in, and Mark
  as done.
- The failure screens.
- Live sessions read from the event log.
- Typing into the terminal.
- Pairing.
- Markdown in replies.
- Read-aloud in the browser's voice.
- `--demo` with fake tasks.

**Slice 3 (planned):**

- Notifications from the installed page itself, using Web Push with a
  service worker. Sending them needs the `cryptography` package on the
  host, imported only by `remote/`.
- Marking a task as seen moves to a POST.
- Checks that a message still arrives after a two-hour wait and after the
  context is compacted.

**Slice 4 (planned):**

- A record button whose audio Cranny turns into text.
- Replies spoken in Cranny's voice.
- One picture per reply.
- The findings note for V2's early-shape step.

**Not yet** (none of these is planned in this task): hands-free use, gate
verdicts from the phone, launching sessions, permission prompts, a view of
the running containers, an Android app, Codex sessions, and "seen" shared
across two devices.

**Changed from the plan.** The plan woke a session with a hook that
watched a message folder. Building it showed that Claude Code caps such
wakes at about eight in a row, and that a wake can lapse silently. Typing
into the terminal has neither problem, so it replaced the hook (decision
D20 of GC2-phone-remote).
