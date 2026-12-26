# Contained stage sessions

`gc launch <task> <stage>` runs a stage session inside a container whose
filesystem contains ONLY what the task's config grants, each path
bind-mounted at its identical host path so the hook stack works unchanged.
The mount set is **deny by default** (`container_mounts` in `lib/gclib.py`):

- **The instance, read-only.** Governance files, `.gc/`, every
  `state.yaml`, other tasks, prior rounds, and any path that does not
  exist yet are unwritable because the instance is, not because a rule
  remembered to name them — so a governance file cannot be rewritten
  from inside, nor *created* where none exists yet.
- **Exactly two writable directories inside it:** the bound task's
  `shared/` and its CURRENT round directory. A round opened after the
  launch is not in that set; writing it means relaunching.
- **The task's declared work repos**, read-write only in a build session
  whose preceding gate is stamped, or in a patch session; read-only in
  every other stage. A declared `scope` narrows the writable part to that
  subtree, and each repo's git plumbing (`hooks/`, `config`, `info/`,
  `objects/`, `modules/`, `worktrees/`, a `.git` file) is sealed
  read-only on top.
- **Its references**, read-only.
- **Temp** is the container's own: private to it and destroyed with it
  when the session exits.
- **The CLI's config home**, a named Docker volume (`gc-claude-config`,
  or `gc-codex-config` for Codex), read-write and persistent: it outlives
  the container and is shared by every container that mounts it. What
  one session writes there (settings, hooks, memory) later sessions
  load, in any task (see "The Claude path" and "The host's write
  gate" below).
- **Launcher-owned extras**, when configured: Bedrock credentials
  read-only at `/run/gc`, and the usage guard's script read-only with
  its state directory read-write (see "The host's usage guard").

So an agent inside cannot rewrite the hook it runs under, cannot widen
the AWS profile allowlist it is subject to, and cannot forge its session
binding — and every instance `.env` (`domains/<domain>/.env`,
`domains/<domain>/projects/<project>/.env`) is **masked**: an empty file
from the per-launch private dir is mounted read-only over each one, so
the credentials the launcher parsed host-side are not readable as a file
inside (the merged keys still arrive as `-e KEY`; see below). A symlinked
`.env` — or a symlinked task directory, work repo or reference — refuses
the launch.
`gc launch` binds the session on the HOST before the container starts
(`claude --session-id`), so the in-container `gc bind` is an idempotent
no-write and rebinding a contained session means relaunching it.
Nothing else on the host exists in there.

**Gate keystrokes run on the HOST.** `state.yaml`, `.gc/`, `proposals/`
and `backlog/` are read-only inside, and they have to be: every input that decides which host paths a
launch mounts (`repos:`, `extra_references:`, the project's
`references.yaml`, `.gc/settings.json`) lives there, so a session able
to rewrite them could choose its own mounts. Every state-mutating command — `gc round close`, `approve`,
`reopen`, `override`, `new`, `add-reference`, `backlog add`, `promote`, …
— must be run from a host terminal at the instance root. Run one inside a
contained session and `gc` refuses before doing anything, so the
transition never half-completes. Only five `gc` commands run inside —
`gc witness`, `gc status`, `gc help`, `gc lint` and `gc bind`; the constitution's
keystroke roster (`CLAUDE.md`, "… what runs where") is the list. A
backlog idea or a proposal is written into the task's
`shared/backlog-candidates/` or `shared/proposals/`, and published from
the host with `gc promote`.

Append
`-- --dangerously-skip-permissions` (or any other claude args) after the
stage. `--dry-run` prints the argv template (stable placeholders stand in
for the per-launch private dir — creds and the `.env` mask source — and
the session id) and stops.

## Build the base image

```
docker build -t ground-control:latest docker/
```

The base carries the harness contract only: node + Claude Code (>=2.1.207)
+ Codex CLI (pinned `CODEX_VERSION`, for `gc launch --cli codex`), git, gh,
jq, python3+PyYAML. Codex's managed policy — the twin of
`managed-settings.json` — is `requirements.toml` at
`/etc/codex/requirements.toml`: the in-container hook stack as managed
hooks (trusted by policy, no review inside), the instance's own
`.codex/hooks.json` switched off, update checks off, and the prompt rule
for `hook-ask`. `claude-hook-shim.py` runs the `bin/` hooks from Codex's
payload shapes (a hook's "ask" becomes Codex's approval prompt, see "The
host's write gate"), and `gc-codex-session`
reports the thread id the launcher binds from, and `gc-codex-empty-turn`
retries an empty gateway reply once (README, "Running a stage on Codex
CLI"). **v1 targets Docker Desktop** — repos must
live under a file-sharing path (default /Users is fine), and in-container
writes to host mounts depend on Docker Desktop's ownership remapping;
colima/native Linux need a uid story first.

## Derived images for workload toolchains

The base image stays generic. A domain/project that needs a toolchain
derives an image and points its `.env` at it:

```
FROM ground-control:latest
USER root
RUN apt-get update && apt-get install -y golang && rm -rf /var/lib/apt/lists/*
USER node
```

```
docker build -t ground-control-go:latest <dir>/
# domains/<domain>/.env: GC_CONTAINER_IMAGE=ground-control-go:latest
```

Derived images in the tree (build each after the base, then point the
project `.env` at it):

| Dockerfile | Image | Carries | Wanted by |
|---|---|---|---|
| `docker/python-uv.Dockerfile` | `ground-control-python-uv` | uv + a provisioned CPython 3.12 (project deps resolve per-session via `uv sync`) | Python projects |
| `docker/go.Dockerfile` | `ground-control-go` | pinned Go + golangci-lint + golines + the Pulumi CLI with its YAML and Go language hosts, root-owned under /usr/local | infrastructure-as-code projects with a pre-push gauntlet, `pulumi preview`/`up` on YAML specs |
| `docker/python-dev.Dockerfile` | `ground-control-python-dev` | python-uv + Debian pip/venv/pytest, shellcheck, zstd | projects whose scripts run under the Debian python3 |
| `docker/ui.Dockerfile` | `ground-control-ui` | Playwright's headless Chromium + its OS deps and fonts, root-owned under /opt/ms-playwright | projects with a browser UI (`ui/check.py`, screenshots) |

```
docker build -t ground-control-python-uv:latest -f docker/python-uv.Dockerfile docker/
docker build -t ground-control-go:latest        -f docker/go.Dockerfile        docker/
docker build -t ground-control-python-dev:latest -f docker/python-dev.Dockerfile docker/   # needs python-uv first
docker build -t ground-control-ui:latest        -f docker/ui.Dockerfile        docker/
# domains/<domain>/projects/<project>/.env: GC_CONTAINER_IMAGE=ground-control-<name>:latest
```

Versions are `ARG`s (`GO_VERSION`, `GOLANGCI_LINT_VERSION`, `GOLINES_VERSION`,
`PULUMI_VERSION`, `UV_VERSION`, `PLAYWRIGHT_VERSION`) — bump by re-pinning the default in the
Dockerfile: the automatic rebuild below passes no `--build-arg`, so a bump
made only on the command line is undone at the next Claude Code release.
`ui.Dockerfile`'s pin must equal `ui/frontend`'s locked `@playwright/test`
(`ui/check.py` refuses a mismatch). The automatic rebuild reads THIS
instance's `docker/`, so a pin bumped on a task branch and built by hand
from its clone is reverted at the next Claude Code release until the
change reaches the instance. `go.Dockerfile` verifies all three tarballs
against their release checksums and installs root-owned, so the session
that runs the gauntlet cannot rewrite the toolchain it runs under.

`gc launch` keeps images current with Claude Code releases (Codex is a
pin in the Dockerfile, bumped by editing `CODEX_VERSION`; keep it level
with the host's codex so rollouts fork on either side). A derived
image inherits the base's `gc.claude-code-version` label, so when a
Claude Code release makes the base lag, launch rebuilds the base and then
a project image named `ground-control-<name>:latest` from this instance's
`docker/<name>.Dockerfile` — after any derived image its `FROM` names,
base-most first (python-dev after python-uv). The first launch after each
release pays that rebuild, and one that does not exist yet is built the
same way. A failed build warns and launch goes on with the image as it
stands; one that was never built is refused at preflight. Any other
image — another tag, no Dockerfile here, a `FROM` outside this family —
gets a warning naming the lag and is left for you to rebuild by hand.

The trigger is the Claude Code version, with one exception: the base must
also carry `age`, which the event log's encrypted backup runs inside it
(`docs/event-log.md`, "The encrypted backup"). A base built before `age` was
added has no `gc.age` label, and the first `gc launch` after the update
rebuilds the base once for it, at the Claude Code version it already has;
derived images are left alone, since only the base encrypts. If that
rebuild fails, the launch goes on, says the backup waits until age is
available, and the next launch tries again. To do it by hand instead, from
the instance root:

```
docker build -t ground-control:latest docker/
```

Otherwise the version is the only trigger. A change to anything else an
image bakes in — `managed-settings.json`, `gc-shim`, a Dockerfile or its
`ARG` pins — reaches no session until the next release: rebuild by hand,
the base first and then every derived image built on it (the build lines
above). A derived image carries its base's label, so rebuilding only the
base leaves it on the old settings: the next launch relabels the base and
skips the derived image as current.

Always derive FROM the base rather than starting fresh — the harness
contract (Claude Code version, managed settings, hook interpreter) must
ride along. The value is an open string resolved by docker; gc documents
the pattern and never validates it.

## .env files — what the launcher reads

Config and secrets live in gitignored `.env` files: `domains/<domain>/.env`
overlaid by `domains/<domain>/projects/<project>/.env` (project wins).
Keys read by `gc launch`:

| Key | Meaning |
|---|---|
| `GH_TOKEN` | Fine-grained read-only GitHub PAT (below) |
| `GC_AWS_PROFILE` | The ONE SSO profile whose creds enter the container (required, and must be allowlisted — below) |
| `GC_CONTAINER_IMAGE` | Image to run (default `ground-control:latest`) |
| `GC_AGENT_CLI` | `claude` or `codex`: which agent CLI the session runs on (the `gc launch --cli` flag and the shell variable outrank it; `.gc/settings.json` `"cli"` and then `claude` fall below it) |

Every key in the merged `.env` is passed into the container as `-e KEY`
(value inherited from the launcher's environment, never inline in the
argv — the printed command contains no secrets by construction). The
`.env` files themselves are masked with an empty file inside the
container: the agent never needs them (the hook refuses them on the host
too, H8), and the instance mount is otherwise read-only at its host path,
which would leave every domain's file one `cat` away.
Process-behavior keys (`PATH`, `DOCKER_*`, `LD_*`, `DYLD_*`, `PYTHON*`)
are refused outright: they would change how the launcher itself runs,
not what enters the container.

## The GitHub PAT

Mint a **fine-grained PAT** with read-only Contents + Metadata and **zero
repository grants by default**: the token exists for `gh search` and
public-repo discovery, not private access. Work repos arrive as bind
mounts and never consult it; `gh` mutations fail 403 server-side — that
403 IS the read-only contract, enforced where the agent can't reach. A
task that genuinely needs remote API access to a private repo widens the
token's grant deliberately, mirroring the `gc add-reference` ceremony.
Rotate it like any credential. No SSH keys, `~/.config/gh`, or
`.gitconfig` are ever mounted.

## AWS credentials — host-side refresher

`GC_AWS_PROFILE` must name a **narrowly-scoped role** (Bedrock invoke
only — e.g. a `dev` profile), and the launcher refuses any profile not listed in
the domain's `policy.yaml`:

```yaml
# domains/<domain>/policy.yaml
allowed_aws_profiles: [dev]
```

`.env` selects the profile; `policy.yaml` — a governance file only the operator
edits — bounds what it may select, so a repointed `.env` cannot widen
credential scope on its own. No allowlist declared means no launch (fail
closed). Both files sit in the read-only instance mount, so this holds
*inside* the container too, replacements included. The launcher touches ONLY that profile and never mounts `~/.aws`
(its SSO session token can mint credentials for ANY role you hold). At launch, `gc` ensures the SSO session is live (browser on the
host), writes the profile's short-lived credentials to a private per-launch
dir mounted read-only at `/run/gc/`, then supervises: every ~20 minutes it
rewrites `/run/gc/creds.json` atomically, and in-container Claude Code
re-reads it near expiry via the baked managed settings
(`awsCredentialExport`). Sessions run straight through 30-minute token
turnover; if the SSO session itself dies, the browser login pops on the
HOST — Okta/SSO never runs in the container (`awsAuthRefresh` is
overridden with a no-op command, `"true"`, in
`/etc/claude-code/managed-settings.json` — a JSON null fails schema
validation and would be ignored, re-opening the in-container SSO hole).

## Codex on a ChatGPT login (`gc codex-login`)

A Codex launch whose mode file says `[gc] auth = "chatgpt"` (README,
"Running a stage on Codex CLI") forwards no credential. Codex
authenticates from `auth.json` in the `gc-codex-config` named volume — the
container's `$CODEX_HOME`, which also holds the rollouts — and refreshes
the tokens there itself. The volume starts empty, and a real launch
refuses until it holds a login. The container gets a grant of its OWN:

```
gc codex-login --mint
```

runs `codex login` ON THE HOST with `CODEX_HOME` pointed at the instance's
private `.gc/codex-home` (created 0700, git-ignored with the rest of
`.gc/`): a browser opens, you pick the workspace the container should run
in, and the login that lands in that home is copied into the volume as
the image's user (uid 1000, mode 0600; the bytes travel on stdin, never in
an argv). The home is KEPT: the next reseed is `gc codex-login --mint
--replace` from the same place. Never run codex against that home — it is
the volume's twin only until a container refreshes the volume's copy.

`gc codex-login --status` runs `codex login status` in a throwaway
container on the volume and says whether the volume and the mint home
hold a file. The other two seeding forms:

```
gc codex-login                          # device-code flow in a container
gc codex-login --from-host <path>       # copy an explicit auth.json in
```

The no-flag form runs `codex login --device-auth` in a throwaway container
on the volume (URL + one-time code, browser on the host). It is harmless
only on an EMPTY volume, and a workspace may have device codes switched
off, and in one that does the flow never completes.
`--from-host` with NO path would copy the host's own `~/.codex/auth.json`
and is refused unless `--share-host-login` is given: see below.

**The gate (`--replace`).** Every minting or copying form refuses while
the volume already holds an `auth.json`, unless `--replace` is given.
Codex 0.163 (`codex-rs/login/src/auth/`) begins every `codex login`, and
every `codex logout`, by REVOKING the grant it finds in its `CODEX_HOME`:
`clear_existing_auth_before_login` / `logout_with_revoke` post the refresh
token to `https://auth.openai.com/oauth/revoke` (`revoke.rs`,
`CODEX_REVOKE_TOKEN_URL_OVERRIDE`) before the file is touched. A copied
grant is the same grant, so starting a login in a populated home kills
that grant everywhere it is held. Measured 2026-10-19, from the host log
(`~/.codex/logs_2.sqlite`, target `codex_login::auth::manager`): a
`gc codex-login` started the device flow in a container whose volume held
a COPY of the host's `auth.json` (seeded with `--from-host`); at 01:45:19Z
chatgpt.com answered the host with 401 `token_revoked` ("Encountered
invalidated oauth token"), the host's refresh came back
`refresh_token_invalidated` ("Your session has ended"), and the device
flow itself never completed (admin-disabled). A second browser login in
a separate home (`CODEX_HOME=~/.codex-gc codex login`) completed only at
01:47:50Z, AFTER the revocation — and once the host had signed in again,
both grants answered side by side (different `session_id`, same
`client_id`). Grants coexist; a login started where a grant already sits
is what revokes it.

**Why the container owns its grant, not the host's.** A container on the
host's own grant (`--from-host --share-host-login`) runs until either
side signs in or out: `codex logout` typed in a session revokes the host's
login, ChatGPT desktop app included, and a host `codex login` revokes the
container's. Two copies of one grant are also a refresh race: a refresh
ROTATES the refresh token and the old one is then rejected ("your refresh
token was already used"), so whichever copy refreshes first strands the
other, and the host runs a codex of its own all day (the ChatGPT desktop
app's `codex app-server` daemon, the same 0.163 binary). Two designs that
would share the host login were measured and rejected, recorded
here so nobody rebuilds them:

- *Mirror in at launch, copy back at exit, newest `last_refresh` wins.*
  Loses to the rotation race above during any long session: the loser's
  token is dead, not stale, and no copy-back repairs it.
- *Bind-mount the host file read-write at `$CODEX_HOME/auth.json`.*
  Mechanically it works — codex writes `auth.json` in place
  (`FileAuthStorage::save`: truncate + write, mode 0600, no rename;
  measured through a bind on Docker Desktop: same inode, the `fakeowner`
  mount shows the 0600 host file as uid 1000's, rename and unlink on the
  bound file fail with EBUSY), and codex's refresh re-reads the file and
  skips when it changed under it (`AuthManager::refresh_token`, the
  "guarded reload"), so two refreshers serialise. But every session then
  runs on the host's grant, and one `codex logout` in a container — the
  revoke request goes out before the EBUSY — signs the host out. The
  hook rule H10 that came out of this stays: `codex login` (all but
  `login status`) and `codex logout` are blocked in a session, since in
  the container they revoke the grant every later launch needs.

**When codex refreshes** (0.163, `login/src/auth/manager.rs`), for sizing
how long a seeded grant stays quiet: whenever the auth manager is asked
for a token — before an API request — `should_refresh_proactively` fires
when the access token's JWT `exp` is within 5 minutes, or, if the JWT has
no readable `exp`, when `last_refresh` is older than 8 days; a 401 drives
a reload-then-refresh. The access token measured here lives 10 days
(`iat` to `exp`). So a freshly minted grant refreshes on the first request
after about ten days, rotating the refresh token and rewriting the
volume's file; the mint home's copy is stale from that moment, which is
why a reseed is a new `--mint --replace`, never a re-copy.

Two sessions sharing the volume share the grant, as two codex processes
on one host do. The launcher's merged `config.toml` is a read-only bind
nested under the volume mount, so a session cannot repoint the account.

## The host's usage guard (`codexUsageGuard`, `claudeUsageGuard`)

**Set neither key, on any host, until the guard is fixed.** Each wired
container is given its state directory rw, and the host's guard, as it
stands, trusts what it finds there. So a wired
container can:

- **run PowerShell on a WSL host.** The guard turns a container's trip
  and warning events into Windows toasts by building a PowerShell script
  from their text, escaping only the ASCII `'`; PowerShell also ends a
  single-quoted string at U+2018–U+201B (read in PowerShell 7's
  `CharTraits.cs` `IsSingleQuote`; the guard runs Windows PowerShell 5.1,
  whose documentation says it treats smart quotes the same way).
- **overwrite a host file, on any OS.** The guard publishes `host.json`
  into the directory through a temporary file it opens without refusing
  a symlink, so a link planted under that name redirects the write to
  any file the guard's user can write.
- **hang the host's guard, on any OS.** It reads the container's
  `state.json` with a plain `open()`, which blocks on a FIFO put there.

An instance that already sets `codexUsageGuard` carries all three today.
Set a key only once the guard treats the directory as untrusted input:
writes that do not follow links, reads that cannot block, and container
text escaped for wherever it goes.

Either key is a cooperative stop, not enforcement: a trip denies tool
calls and blocks prompts, and the agent is told why, but the session can
write the state directory the host's view rides in, so an agent set on
carrying on is not walled off by it.

A ChatGPT-login session draws on the same weekly allowance as the operator's host
sessions, so it runs under the same usage guard; so does a
subscription Claude session (below). Only subscription sessions
are wired: the guard meters the subscription, and its day and burn trips
stop every wired environment, so a gateway, API-key or Bedrock session
would be stopped by a trip that spends none of its quota. With the key
set, such a launch is not wired and says so in one line on stderr (for
Codex, every mode but the ChatGPT login kind). The guard is a host tool,
never baked into the image: `usage-guard.py` does not ship with Ground
Control — it is a separate tool installed on the host by its own
installer, and gc only mounts the file the key names (what ships here is
`docker/gc-usage-guard`, the hook that runs it). `.gc/settings.json`
names it, one key per CLI:

    "codexUsageGuard": {"script": "~/.codex/hooks/usage-guard.py",
                        "home": "~/.codex/usage-guard"}

and a ChatGPT-login Codex launch then adds:

| What | Where in the container | Why |
|---|---|---|
| the script, read-only | `/opt/usage-guard/usage-guard.py` | the session cannot rewrite what polices it |
| `<home>/env/gc-codex-config/`, rw | `/opt/usage-guard/home` | this volume's state: `state.json`, `index-gc-codex-config.json`, logs |
| `USAGE_GUARD_HOME`, `USAGE_GUARD_ENV=gc-codex-config`, `USAGE_GUARD_PROVIDER=codex` | env | where the state lives, which environment this is, and which CLI's transcripts to read |

The script is a file bind, so a running session keeps the version it
started with: an edit on the host (saved by replace, a new inode) reaches
containers at their next launch.

The image runs it as managed hooks (`requirements.toml`, appended last on
SessionStart, UserPromptSubmit, PreToolUse and PostToolUse) through
`gc-usage-guard`, which runs `python3 -I -S` on the mounted script and is a
silent no-op when nothing is mounted. The image carries the label
`gc.codex-usage-guard`. A real launch with the key set refuses an image
without it, naming the rebuild (base, then each derived image the session
image is built FROM), because such an image would run the session
unguarded.

Measured on Docker Desktop 29.6.1 while building this:

- **`flock` on a bind mount is not coherent between the host and a
  container**, in either direction: each side takes the "exclusive" lock
  at once. Between two containers it holds, since they share the VM's
  kernel. So each environment keeps its own state under its own lock, one
  directory per config volume, shared by every container on it. The
  host's guard is the control plane: it publishes the operator's decisions (allow,
  reset, test-trip, its config) and its meter into the directory as
  `host.json`, and it reads the container state back to list container
  tasks with their heartbeat, to stop everything on a burn or daily trip
  latched on either side, and to relay container trips as notifications (a
  container cannot raise one).
- **The interrupt reaches the right daemon.** The volume's
  `app-server-control/app-server-control.sock` is a symlink to
  `/tmp/codex-daemon-1000/<sha256 of that path>`, which resolves into each
  container's own `/tmp`. So the guard's `turn/interrupt` goes to the
  daemon running that container's threads, never to another container's.
- **A container that never reports is still seen.** The host lists running
  containers that mount the volume (`docker ps`). One that has run for 3
  minutes without a single hook call from its hostname is flagged as not
  guarded, which covers a launch from before the guard and an image without
  the hooks. (A Claude host does not run this check yet: it is guard-side
  work, outside this repo.)

### The Claude path (`claudeUsageGuard`)

**Do not set this key yet** — see the warning at the top of this section.

    "claudeUsageGuard": {"script": "~/.claude/hooks/usage-guard.py",
                         "home": "~/.claude/usage-guard"}

The same parser and the same refusals as the Codex key, and the same
mounts, with the Claude volume's names: `<home>/env/gc-claude-config/` at
`/opt/usage-guard/home`, `USAGE_GUARD_ENV=gc-claude-config` and
`USAGE_GUARD_PROVIDER=claude`. The provider is set because the guard
otherwise infers it from the script's path, and `/opt/usage-guard` is under
neither CLI's home. What differs:

- **Subscription modes only**, as above: a Bedrock, gateway or API-key
  (`apiKeyHelper`) mode is not wired.
- **The hooks ride the instance, not the image.** The instance's
  `.claude/settings.json` runs `docker/gc-usage-guard` from the instance
  root on SessionStart, UserPromptSubmit, PreToolUse and PostToolUse, with
  the guard installer's 15 s timeout. With nothing mounted (a host
  session, an unwired container) it is a silent no-op. No image label, no
  preflight, no rebuild; an instance gets the hooks through `gc update`.
- **The meter rides the status line.** The status line command's input
  carries plan usage (`rate_limits`), so `bin/gc-ctx-guard statusline`
  hands it, as read, to the mounted guard's `statusline --record`. It
  waits at most a second, then kills the guard, and reaps it either way
  (in a container nothing else would), unless gc-ctx-guard is itself
  killed first; the printed line never changes.
- **It needs the host guard to have refreshed.** The container judges from
  the `host.json` the host's guard publishes, which happens on a host hook
  call, `usage-guard status`, `watch`, `check`, or its timer (on WSL the
  timer is installed only with systemd enabled). Until the first one, the
  container allows everything.
- **It sees the whole volume.** Every Claude container mounts
  `gc-claude-config`, whatever its mode, and the guard reads every
  transcript under it. So Bedrock, gateway and witness sessions show up in
  the host's task list as container activity. They run no guard hooks,
  so a trip does not stop them.

## The host's write gate (`codexWriteGate`)

A contained Codex session holds whatever credentials the merged `.env`
forwards, and the network is open (see "Network"), so a hook that wants
the operator's approval for a command must reach them from inside too. Take
an instance whose projects call a production API with tokens in the
environment, and whose host runs a write gate for it (a Claude Code plugin
hook that answers "ask" for every write to that API). Without this, the
contained Codex path would run no such hook while holding those same tokens.
The gate is a host tool, never baked into the image. `.gc/settings.json`
names it:

    "codexWriteGate": "~/.codex/hooks/write-gate.py"

and a Codex launch mounts the file that path resolves to, read-only, at
`/opt/gc-write-gate/gate.py`. A plugin's stable path is a symlink into a
versioned cache, so a version bump reaches the next launch with no
rebuild. The claude path ignores the key: Claude containers take their
hooks from the `gc-claude-config` volume, which wires its own copy.

How an "ask" becomes a prompt:

| Piece | Where | What it does |
|---|---|---|
| `gc-write-gate` | managed PreToolUse hook on `Bash` | runs `claude-hook-shim --ask-wrapper /usr/local/bin/hook-ask -- python3 -I -S` on the mounted gate; a no-op when nothing is mounted |
| `claude-hook-shim` | `/usr/local/bin` | turns the gate's "ask" into "allow" plus an `updatedInput` that rewrites the command to `/usr/local/bin/hook-ask --why '<reason>' -- /bin/bash -c '<command>'` (a patch it cannot rewrite is denied) |
| the prompt rule | `[rules]` in `requirements.toml` | `decision = "prompt"` for `/usr/local/bin/hook-ask`: the operator sees Codex's approval prompt with the reason and the full command, every time |
| `hook-ask` | `/usr/local/bin`, root-owned | once approved, drops the reason and runs the original command |
| `approval_policy` | the launcher's merged config | `granular`: `rules = true`, every other kind `false` |

Codex 0.163 facts this rests on (rust-v0.163.0, read in source; the rule
and the rewrite also run in `tests/test_hook_shim.py`):

- **A bare "allow" and an "ask" both fail open.** Only an `updatedInput`
  has an effect, and the exec policy is evaluated against the rewritten
  command (`tools/registry.rs` runs PreToolUse before the handler builds
  the request `exec_policy.rs` checks).
- **Requirements rules sit above every other layer.** They merge as an
  overlay where the most restrictive decision wins, and `allow` is refused
  there, so no user or project allow rule outranks the prompt. A
  prompt-rule match offers no "don't ask again" amendment. The rule lives
  here, not in `$CODEX_HOME/rules`, because the session can write its
  volume.
- **`granular` changes one thing from `never` under full access.**
  Unmatched commands still run unprompted, a dangerous-command prompt is
  still rejected (`sandbox_approval = false`), and so are MCP elicitations.
  The difference is that a `prompt` rule now reaches the operator instead of being
  rejected. A mode file that sets `approval_policy = "never"` fails closed:
  the rewritten command is rejected and never runs.
- **Sub-agents inherit the policy**, after their role file is applied, and
  their prompt appears in the parent TUI labelled with the agent
  (`agent/child_config.rs`, `tui/src/app/thread_routing.rs`). It waits with
  no timeout, so a session stalls until the operator answers.
- **The model is not told to avoid escalation** (granular has no
  equivalent of never.md's line), but an escalation request is rejected
  before it runs, exactly as under `never`.
- **Hooks now see `permission_mode = "default"`** instead of
  `"bypassPermissions"`. No hook in this stack reads it.

The image carries the label `gc.codex-write-gate`. A real launch with the
key set refuses an image without it, naming the rebuild, because such an
image would run the commands the gate asks about unprompted. A key that
names a missing file refuses every launch, dry runs included.

The witness (`codex exec fork`) is unaffected: it pins
`approval_policy="never"`, and runs with no shell and hooks off.

## Side-channel data

If a task needs data the container can't reach (e.g. Pulumi state from
S3), fetch it on the HOST and drop it into a mounted path (the instance
tree or a work repo). The container's world stays exactly what config
granted.

## Launch log

Every real launch appends one line to `.gc/launches.log` — timestamp,
task, stage, image, full argv (secret values structurally absent). That's
the durable record of what each session ran on, and the comparison target
for a later `--dry-run`. Dry runs don't log.

## Network

v1 is unrestricted outbound. The egress allowlist is deferred whole to
the `contained-network-allowlist` backlog item — nothing here pretends
otherwise.
