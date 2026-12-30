# The task event log

Every task keeps a log of what happened in it: each prompt the operator
typed, all the text the agent showed, every tool call, sub-agent and
compaction, the tokens each turn spent, and the `gc` keystrokes that moved
the task. It is captured at the time, mechanically, by hooks and the
launcher. Nothing at capture judges what an event means; that is for tools
that read the log later.

The log exists because transcripts expire and can be rewritten, and every
later Ground Control V2 piece is judged against it. The test it answers:
after one real task, can we say what the operator was shown, what he
replied, how long each gap was and what it cost, by reading the log?

## Where it is

```
domains/<d>/projects/<p>/tasks/<task>/events/host.jsonl         the gc keystrokes
domains/<d>/projects/<p>/tasks/<task>/events/<launch-id>.jsonl  one launch each
domains/<d>/projects/<p>/tasks/<task>/event-backups/            encrypted copies (optional)
```

`gc launch` makes its own id for every launch and names the file after it.
The agent CLI's session id is a field (`provider_session_id`), because it
changes on an in-container resume and Codex reports its id only after it
starts.

The engine's `.gitignore` excludes `events/`, so by default nothing in the
log is committed. See "Storage modes" below.

## Who writes it

- **The `gc` keystrokes** write `transition` events to `host.jsonl`, and
  `gc launch` writes `session_started` and `session_ended` to the launch's
  own file.
- **The collector.** For a Claude launch, `gc launch` opens a Unix socket in
  a private temp directory, mounts that directory read-only into the
  container at `/run/event-log`, and runs one reader thread. The hooks in
  `.claude/settings.json` run `bin/gc-event <type>`, which sends one JSON
  object per hook call. The collector checks the type against the table,
  stamps the envelope, redacts, caps and appends.
- **Nothing inside the container can write an event file.** The task
  directory is read-only there, apart from `shared/` and the current round
  directory, and the event files are in neither.

A sender supplies the payload only. Time, launch id, task, stage, round,
phase and the operator's reply count are always the collector's.

## The line

One JSON object per line:

| Field | Meaning |
|---|---|
| `v` | Schema version (1) |
| `id` | Unique per line (a UUIDv7, its first 48 bits the wall-clock millisecond); strictly increasing within one process |
| `at` | Host receive time, UTC, to the millisecond |
| `type` | One of the declared types below |
| `actor` | `keystroke` (a `gc` command run from a terminal), `prompt_hook`, `agent`, `program` (engine code acting by itself, kept apart so its actions never read as the operator's), `code_check` |
| `task` | The task slug (may be null for later pieces' events) |
| `stage`, `round` | Where the task stood when the launch started. A round can close while its session runs, so these are not re-read |
| `phase` | `gate` once the round's `gate.md` exists, `patch` in a patch session, otherwise `pre-gate`. Read fresh for each event |
| `session` | The launch id (null on `host.jsonl`) |
| `refs` | Earlier event ids this one points back to |
| `data` | Everything the type carries |

Every session event's `data` also holds `provider_session_id` and
`replies`: how many prompts the operator has submitted so far in this
launch. "The agent alone, before first contact" is everything before his
first reply.

**Provider-neutral, provider-complete.** The envelope and the fields every
agent CLI can fill (`text`, `model`, `tokens`, `tool`, …) stay flat in
`data`. A value only one provider supplies (Claude's `prompt_id`,
`permission_mode`, `tool_use_id`, an interrupt's `source`, an API error's
type) goes in `data.provider_data`. A second provider adds its own values
there without touching the shared fields. Firmer rules come when a second
provider is added, or when `gc` starts enforcing anything from these
fields.

## The types

`lib/events.py` `EVENT_TYPES` is the one declaration. `emit` refuses any
other type, or a missing field. The test matrix fails for a declared type it
never emits, and for a session type with no hook wired. A field that could
not be read is null, never guessed.

| Type | Actor | Sent from | `data` |
|---|---|---|---|
| `session_started` | keystroke | `gc launch` | provider, provider_session_id, resumed_provider_session_id, mode, model, image, image_harness_version, engine |
| `session_ended` | keystroke | `gc launch` | provider, provider_session_id, exit_code, duration_s |
| `transition` | keystroke, program | `gc` keystrokes | kind, plus that kind's fields (below) |
| `prompt_submitted` | prompt_hook | UserPromptSubmit | text, command, machine_fired, launcher_opening, counted |
| `agent_turn_ended` | agent | Stop, StopFailure, Interrupt, SessionEnd | text, hook_final, partial, ended_by, turn_key, ended_at, queued, model, effort, harness_version, tokens, context_tokens, context_limit, compact_window |
| `tool_called` | agent | PostToolUse, PostToolUseFailure | tool, ok, result_bytes, agent_id |
| `context_compacted` | agent | PostCompact | trigger, pre_tokens, post_tokens, agent_id |
| `subagent_started` | agent | SubagentStart | agent_id, role |
| `subagent_ended` | agent | SubagentStop | agent_id, role, duration_s, text, tokens |
| `notification` | agent | Notification | kind, message |

Transition kinds: `task_created` (lane, bar, from_backlog),
`reference_added` (path), `round_opened`, `round_closed` (verdict, route,
bar), `reopened` (to_stage, reason), `overridden` (gate, reason),
`task_closed` (outcome). A transition is any change to the task's state. A
launch changes none, so it writes `session_started` / `session_ended`, not a
transition.

### Prompts

- **Not labelled human.** `machine_fired` is true when the text opens with
  the harness's machine wrapper (a background agent's hand-back, a task
  notification). `launcher_opening` marks the prompt `gc launch` itself
  passed. Neither counts as a reply.
- **`command`** is the slash command a prompt starts with, by name. A skill
  command (`/gc-plan …`) reaches the hook as text. Built-in commands such
  as `/compact` do not reach it: a manual compaction shows as
  `context_compacted` with `trigger: manual`.
- **`/afk`** is an optional marker that the operator has stepped away. It is
  logged with its name, does not count as a reply, and the same hook then
  blocks it, so it costs no agent turn. With logging off it runs as a
  one-line skill turn. Nothing in the engine interprets it.
- Dictated and typed prompts look the same: nothing in the payload tells
  them apart.

### Agent turns

One event per turn, sent by whichever hook ends it:

| `ended_by` | When |
|---|---|
| `stop` | The turn finished |
| `interrupt` | The operator pressed Esc (or the harness interrupted it) |
| `api_error` | An API error ended it; `provider_data.error` names the error type |
| `session_end` | The exit cut it off before it ended |

The harness writes a turn's last records to the transcript only after its
Stop hooks finish. So the Stop and StopFailure hooks run in the background,
wait (at most 3 seconds; about 0.1–0.2 s in practice) for the turn's end mark
to reach the transcript, and then read the whole turn. Interrupt hooks
cannot run in the background, but the harness does not hold the transcript
for them, so they wait the same way.

- **`text`** is every text block the agent showed in the turn, not only the
  last. **`hook_final`** is the hook's own copy of the last message; both
  are kept, raw.
- **`partial: true`** means the end mark was not seen within the wait, or
  the transcript read began mid-file with no turn boundary. The start or
  the end of `text` may then be missing; `text` plus `hook_final` together
  are the best record. When `partial` is false and the turn ended with a
  message, `hook_final` repeats the last block of `text`.
- **`turn_key`** is the same from every hook that reports the turn.
  SessionEnd reports the launch's last turn with output again as a
  backstop, because a background hook still running at exit is killed. A
  turn already written complete is not written again, so the backstop
  lands only when the turn's own hook did not get through. A turn written
  only `partial` can be reported again under the same key — complete
  this time, or with the next turn's records joined to it when no end mark
  ever came — and that event's `refs` names the earlier one. Its `tokens`
  count only requests not counted before, so summing every turn event
  never counts a request twice. A turn that ended before the launch began
  (the last turn of a resumed conversation, which the earlier launch
  logged) is not written again.
- **`ended_at`** is when the turn ended, by the harness's own clock (its
  end mark's timestamp; null when none was seen). The Stop report runs in
  the background, so it can reach the collector after the next prompt: `at`
  and the reply count are receipt order, and `ended_at` is turn order.
  `bin/gc-event-report` orders by it (falling back to `at` where it is
  null).
- **`queued`**: messages the operator typed while the agent was working,
  each with its origin. One message arrives twice in the transcript (while
  waiting, then when delivered), so they are deduplicated by text: the same
  text typed twice in one turn is recorded once.
- **`model`, `effort`, `harness_version`**: model and effort from the hook
  payload, the transcript as a fallback; the harness version from the
  turn's own records. `session_started` carries the image's labelled
  version beside it (`image_harness_version`). The two differ only for a
  hand-built image.
- **`tokens`** sums the turn's model requests, each counted once by message
  id (`input_tokens`, `output_tokens`, `cache_read_input_tokens`,
  `cache_creation_input_tokens`, `requests`). On a `partial` turn a
  request the transcript did not yet hold is missing, not guessed.
- **Context and usage are never one field.** *Context* is a level: how full
  the window is at the end of the turn (`context_tokens`, against
  `context_limit` and `compact_window`, the point at which auto-compaction
  starts). *Usage* is a flow: what the turn spent (`tokens`).

### Everything else

- **`tool_called`**: one line per tool call, with its name and the size of
  the result, never content. A failed call has `ok: false` (from
  PostToolUseFailure). `agent_id` is set when a sub-agent made the call.
- **`context_compacted`**: `pre_tokens` / `post_tokens` come from the
  harness's compaction record. `agent_id` is null when the owner cannot be
  told.
- **`subagent_started` / `subagent_ended`**: role, duration, the final
  report's text and the token total from the sub-agent's own transcript.
  Inner turns are not logged. A `subagent_ended` with no start, an empty
  role and no readable transcript is one of the harness's own helpers (the
  compaction summary, a prompt suggestion).
- **`notification`**: a permission prompt arrives with `kind:
  permission_prompt`.

## Redaction and caps

Before anything is written, the collector redacts known secret shapes:
Anthropic keys (the secret guard's own pattern), GitHub tokens (`ghp_`,
`gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`) and AWS access key ids
(`AKIA…`, `ASIA…`). An AWS secret access key has no prefix (40 characters
of `A–Z a–z 0–9 / +`), so it is caught only by its context: right after its
name — `secret access key` or `secret key`, any case, with `_`, `-`, a space
or nothing between the words (`aws_secret_access_key = …`,
`AWS_SECRET_ACCESS_KEY=…`, `"SecretAccessKey": "…"`, `AWS_SECRET_KEY=…`,
Terraform's `secret_key = "…"`, the `aws configure` prompt `AWS Secret
Access Key [None]: …`, `=> '…'`, an escaped `\"…\"`) — or on the same line
as an access key id, within 300 characters before or after it (the
console's CSV, a pasted pair; one secret per id). Only the key is replaced;
its name stays. Each becomes `[REDACTED:<kind>]`
(`anthropic-key`, `github-token`, `aws-secret`, `aws-key`), and
`data.redactions` counts them per kind, e.g. `{"github-token": 1}`. The kind
names what was removed, never any part of it. If the Anthropic pattern
cannot be loaded, nothing is written. This is not a general secret scanner:
a secret access key on its own, with neither its name nor its key id on the
line, is not caught.

Any string longer than 200,000 characters is cut, and `data.truncated`
records the field and its original length. Redaction runs on the whole
string first, so a key is never half-kept at the cut; its patterns are
linear in the string's length (the matrix times every pattern the collector
runs on sender text against long runs of what it repeats). A message over 4 MiB is dropped
whole, because the size check runs before the cut. The drop is logged as a
failure.

## What the log is not

- **Additive only, not proof.** The writer only appends and nothing in the
  engine rewrites a line. A correction is a new event whose `refs` name the
  earlier ids. But a session can send events itself, including by running
  `bin/gc-event` from its Bash tool, which also raises `replies`. A hook can
  fail open, and events are lost if the launcher dies. The log is a record,
  not evidence.
- A nested `claude` that an agent starts inside the container logs too,
  under its own `provider_session_id`. `gc witness` forks do not (they run
  with no settings sources).
- **Codex launches** get `session_started` / `session_ended` only; their
  inner events are not captured yet.
- **The transport is tested on one setup** (Docker under WSL2). Where a
  container cannot reach the socket, the launch goes on and says so in one
  line afterwards. A failure anywhere in logging never stops or blocks a
  session or a keystroke. Failures are counted in `.gc/launches.log`, which
  carries error messages only, never event text: a message the collector
  refuses is logged by the refusal's kind and the message's size.
- **A session can suppress host events.** Every `host.jsonl` write takes a
  bounded lock on the file, and a session can hold that lock through its
  read-only mount, so a keystroke's `transition` is then dropped after the
  wait (the keystroke itself goes on, and its git commit still records it).
- **The transcript is the harness's internal format** and is read
  defensively. Known gaps: an interrupt during a tool call may leave no end
  mark, so that turn is reported `partial` and the next turn's report
  carries its records too, pointing back to it. Two compactions inside one
  turn may report the first one's token counts for the second. A single
  turn larger than the 8 MB the sender reads can be written twice, both
  `partial`.

## Storage modes

`.gc/settings.json` (not in git) names the mode. Every launch prints one
line saying which mode is active, because a fresh clone has no settings
file and would otherwise stop backing up silently. That line scrolls away
when the session starts, so the session's status line carries the same
answer as a marker:

| Marker | Meaning |
|---|---|
| `log: encrypted` | This launch will be backed up when it ends |
| `log: backup waits for age` | Encrypted mode, but the image cannot encrypt yet (below); nothing is lost |
| `log: local only` | Local mode, or a storage setting that cannot be used |
| `log: plain, committed` | Plain mode |
| `log: plain, not committed` | Plain mode, but `.gitignore` still excludes `events/` |
| `log: off` | No event socket: this session's events are not being logged |
| `log: on, mode unknown` | The event socket is there, but the launcher's state word cannot be read |

The launcher classifies the state once and both the line and the marker
read it, so the marker never says "encrypted" for a launch that will not be
backed up. A backup that then fails at session end says so in its own line.
A session on the host (not started by `gc launch`) shows no marker.

| Mode | Setting | What is committed |
|---|---|---|
| Local only (default) | nothing, or `"eventLogStorage": "local"` | Nothing. The plain files stay on this machine |
| Encrypted backup | `"eventLogRecipient": "age1…"` (`"eventLogStorage": "encrypted"` is implied) | One compressed, encrypted copy of each finished launch file |
| Plain commit | `"eventLogStorage": "plain"`, and remove the `events/` line from `.gitignore` | The event files themselves, committed by each launch when it ends and by any commit that sweeps the task |

The writer refuses to write an event file that git would commit unless the
mode is `plain`. So removing the ignore line alone stops the log rather than
committing it, and with `plain` set but the line still there nothing is
committed: the launch's mode line says so.

### The encrypted backup

When a launch ends, `gc launch` gzips this launch's file, and every other
finished launch file of the task that has no backup yet (one an earlier
failure left behind). It encrypts each whole file to the recipient with
[`age`](https://github.com/FiloSottile/age) and writes it to
`event-backups/<launch-id>.jsonl.gz.age`. A backup is written once and never
rewritten. Then it commits the task's `event-backups/`, and nothing else,
because the task's last close may already have run; a backup whose commit
failed is committed by the next launch or close.

`age` runs inside the base image, `ground-control:latest`, so the host needs
nothing installed: the launcher runs `docker run --rm -i --network none
--log-driver none --pull never --entrypoint age ground-control:latest
--encrypt --recipient …`, with the compressed file on its stdin and the
ciphertext on its stdout, and no mount. A host `age` is never used. A base
image built before `age` was added has no `gc.age` label; the launch
rebuilds it (`docker/README.md`). The rebuild needs the npm registry, so
without it there is no rebuild; then, or when a rebuild fails, the launch
says the backup waits until age is available, and nothing is encrypted or
committed. Nothing is lost: the next launch that can encrypt backs up every
finished launch that has none.

It fails closed. If the key is unusable, the encryption fails or its output
is not shaped as age ciphertext of this input (age's header, and exactly
the length age writes for that many bytes), nothing is written at the
backup name, no plain text
is committed, and the launcher says so in one line. Another launch's file counts as finished
only once it ends with `session_ended`, so the file of a launcher that died
stays local only. `host.jsonl` is not backed up:
each transition already leaves a commit.

Key setup, once, with the image's `age-keygen` (it prints "Public key:
age1…"). It writes the key into `~/gc-keys/`, the only folder the container
is given, as your own user; `-o` refuses a key that is already there, and a
run that fails leaves no file. Under rootless or user-namespace-remapped
docker the container cannot write as your user; use the host form below:

```
mkdir -p -m 700 ~/gc-keys && docker run --rm --network none --pull never --user "$(id -u)" --mount type=bind,source="$HOME/gc-keys",target=/keys --entrypoint age-keygen ground-control:latest -o /keys/event-log.key
```

With a host `age` (`sudo apt install age`), the same:

```
mkdir -p -m 700 ~/gc-keys && age-keygen -o ~/gc-keys/event-log.key
```

Put the contents of `~/gc-keys/event-log.key` in your password manager, then
name the public key in the instance's `.gc/settings.json`:

```json
{ "eventLogRecipient": "age1…" }
```

Decrypt one backup, from the task's directory. The plain log is written to
your home directory, outside the instance: anywhere under the task, the next
close or `gc record` would commit it, since they commit the whole task
directory. With the image (the key is mounted read-only, as your own user so
the container can read it; nothing else goes in):

```
(umask 077; docker run --rm -i --network none --log-driver none --pull never --user "$(id -u)" --mount type=bind,source="$HOME/gc-keys/event-log.key",target=/key,readonly --entrypoint age ground-control:latest --decrypt -i /key < event-backups/<launch-id>.jsonl.gz.age | gunzip > ~/<launch-id>.jsonl)
```

or with a host `age`, which also works where the image form cannot read the
key (rootless or user-namespace-remapped docker, as for key setup):

```
(umask 077; age --decrypt -i ~/gc-keys/event-log.key event-backups/<launch-id>.jsonl.gz.age | gunzip > ~/<launch-id>.jsonl)
```

**Losing the private key loses the backup.** Nothing else can decrypt it.
Only add a recipient you control: every later backup is readable by it,
which is why the setting lives where a contained session cannot write it.

## Reading it

`lib/events.py` `load_events(task_dir)` returns every event of a task, from
every file, in time order. Within a file that is the order the lines were
appended, never re-sorted: a file has one writer at a time, while ids from
two processes (two keystrokes in `host.jsonl`) sort by the wall clock, which
can step back. Files are interleaved by id, so across files the order is as
good as the clock. Lines that do not parse are skipped and can be
reported. The tests use it, and the UI, the final-review report and the
post-processing tool are its later callers.

`bin/gc-event-report <task>` prints a row per operator prompt (time, stage,
round, phase, the gap since the agent's last turn ended, how much the agent
had shown since his previous prompt, the length of his reply), then totals:
agent turns, time the gate was open, and tokens. It only reads, so it runs
on the host or inside a session. It computes no estimate. It exists so the
same numbers can be re-read after later V2 tasks.

## What later V2 pieces are expected to add

A V2 plan names, in its acceptance criteria, the event types it adds and the
ones it reads. This is the starting list. Each piece's own plan settles its
types.

- **Sub-agent containers**: each sub-agent's brief, what it was passed, what
  came back, its tokens; how full the orchestrator's context was.
- **Build and review loop**: rounds used, why each was sent back, how the
  loop ended. The actor is `program`, never recorded as the operator's
  approval.
- **Hard-coded checks**: one event per check run, pass or fail. Later,
  whether a fail was a real problem, as a new event pointing back.
- **Early look at the shape**: what the operator changed at the demo.
- **Final review outputs**: reads the log and adds nothing of its own.
- **Automatic filing**: where each find went, the rule used, and whether the
  operator later moved it.
- **Classifier and evals**: its facts and guess, then the operator's
  ruling; which eval cases ran, on which version, with what result.
- **Knowledge store**: what was added, which entries were given to an
  agent, and which clashed or were struck.
