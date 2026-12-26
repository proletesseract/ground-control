# Ground Control contained-session base image (D4): the HARNESS contract
# only — git, gh, python3+PyYAML (hook stack), node (Claude Code is an
# npm app), Claude Code CLI, plus jq as a convenience the official
# devcontainer also ships (not load-bearing). Workload toolchains (go,
# C++, ...) live in
# derived images (`FROM ground-control:latest` + toolchain) selected by
# GC_CONTAINER_IMAGE in the domain/project .env. No credentials and no repo
# content are baked in — all task specificity arrives via mounts/env at run
# time (gc launch). Build: docker build -t ground-control:latest docker/

# rtk build stage — see the rtk comment in the main stage for why this is
# compiled (glibc) rather than downloaded. rust:1-bookworm matches the
# node:22 (bookworm) runtime glibc exactly.
FROM rust:1-bookworm AS rtk-build
ARG RTK_VERSION=0.45.0
RUN cargo install --git https://github.com/rtk-ai/rtk --tag "v${RTK_VERSION}" --locked rtk

FROM node:22

# gh from Debian's own repo — the official devcontainer's decision (F13);
# bookworm's ~2.23 trails upstream but the harness contract is read-only
# discovery subcommands, all long-stable.
# age is for the event log's encrypted backup (GC2-001 D30, D31): `gc
# launch` encrypts at session end by running THIS image (`docker run …
# --entrypoint age`, plaintext on stdin, ciphertext on stdout, no mount, no
# network), so the host needs nothing installed. The label is how the
# launcher tells a base that has it from one built before it, without
# starting a container; a base without it is rebuilt at launch.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git gh jq python3 python3-yaml age \
    && rm -rf /var/lib/apt/lists/*
LABEL gc.age="1"

# Claude Code >=2.1.207: expiry-driven awsCredentialExport re-execution and
# 403-clears-cache landed there (F20) — the refresh design depends on it.
# The version is a build arg so `gc launch` can rebuild the image at the
# exact latest release it sees on the npm registry; the label is how the
# launcher reads what an existing image carries without starting a
# container. A bare `docker build` (no arg) still works and gets latest,
# but its label reads "latest", which never equals a concrete version —
# the first launch after a bare build rebuilds once and pins exact.
ARG CLAUDE_CODE_VERSION=latest
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"
LABEL gc.claude-code-version="${CLAUDE_CODE_VERSION}"

# Codex CLI beside Claude Code: `gc launch --cli codex` runs the stage
# session on it. PINNED, not latest: the launcher's rebuild-on-
# release check follows Claude Code only (one registry call, one label),
# so a Codex bump is a one-line edit here, like the derived images' tool
# pins. The host runs the same version (standalone package); keep them
# level so a rollout written in-container forks on the host and back.
ARG CODEX_VERSION=0.163.0
RUN npm install -g "@openai/codex@${CODEX_VERSION}"
LABEL gc.codex-version="${CODEX_VERSION}"

# rtk: token-compression proxy for command output (~60-90% on supported
# commands). The instance settings wire it as a PreToolUse Bash hook
# (`rtk hook claude`) that rewrites supported commands to rtk equivalents.
# Policy stays intact two ways: every PreToolUse hook — gc-hook included —
# receives the ORIGINAL pre-rewrite command, and gc-hook additionally
# treats an explicit `rtk` prefix as a transparent wrapper (rtk execs
# unrecognized commands verbatim, so `rtk gc …` IS `gc …`). Compiled from
# the pinned tag rather than downloaded: upstream's aarch64 binary is gnu,
# built on runners with glibc 2.39, and node:22 (bookworm) carries 2.36 —
# the prebuilt binary refuses to start. Building in a bookworm rust stage
# matches glibc by construction, on every arch. COPY --from with a stage
# name keeps this cheap: the stage rebuilds only when RTK_VERSION moves.
COPY --from=rtk-build /usr/local/cargo/bin/rtk /usr/local/bin/rtk

# Managed settings outrank everything the instance mount rides in with
# (F20): credentials come ONLY from the refresher file the launcher mounts
# at /run/gc, and awsAuthRefresh is overridden with a no-op command —
# settings deep-merge, so omission would let the instance
# settings.local.json value (`aws sso login`, a host-only browser flow)
# leak into the container. A JSON null fails schema validation and is
# IGNORED, which re-opens that hole — hence "true" (F20 revised).
COPY managed-settings.json /etc/claude-code/managed-settings.json

# The Codex twin of managed-settings.json: /etc/codex/requirements.toml
# carries the in-container hook stack as MANAGED hooks (trusted by policy —
# no /hooks review in a container nobody types into) and switches the
# instance's host-oriented .codex/hooks.json off (allow_managed_hooks_only).
# The hooks run the same bin/ scripts through claude-hook-shim (Codex's
# apply_patch/spawn_agent payloads -> the Claude shapes gc-hook reads), and
# gc-codex-session reports the thread id to the launcher, which binds the
# session from it (Codex has no --session-id). All root-owned: the policy
# cannot be rewritten by the session it polices.
COPY requirements.toml /etc/codex/requirements.toml
COPY --chmod=0755 claude-hook-shim.py /usr/local/bin/claude-hook-shim
COPY --chmod=0755 gc-codex-session /usr/local/bin/gc-codex-session
COPY --chmod=0755 gc-codex-empty-turn /usr/local/bin/gc-codex-empty-turn
# The host's Codex usage guard, run by managed hooks when `gc launch`
# mounts it (`.gc/settings.json` "codexUsageGuard"); a no-op
# otherwise. The label is how the launcher tells an image that carries
# these hooks from one built before them, which would run unguarded.
COPY --chmod=0755 gc-usage-guard /usr/local/bin/gc-usage-guard
LABEL gc.codex-usage-guard="1"
# The host's write gate, the same way (`.gc/settings.json` "codexWriteGate"),
# plus hook-ask: the root-owned wrapper its "ask" is rewritten
# behind, which requirements.toml's [rules] prompt rule names. Without the
# label a gated session would run its writes unprompted, so the launcher
# refuses an image that lacks it.
COPY --chmod=0755 gc-write-gate /usr/local/bin/gc-write-gate
COPY --chmod=0755 hook-ask /usr/local/bin/hook-ask
LABEL gc.codex-write-gate="1"

# `gc` on PATH: the host-side `gc` is a zsh function that never enters the
# container; the shim replicates its three-marker walk-up and execs the
# instance's own bin/gc.
COPY --chmod=0755 gc-shim /usr/local/bin/gc

# Non-root: the CLI refuses --dangerously-skip-permissions as root (F13).
# Auth/config state lives in a named volume mounted here by gc launch. The
# dir must exist node-owned IN THE IMAGE — docker copies its ownership into
# a fresh named volume; without this the mountpoint is created root-owned
# and uid 1000 can never write it (reproduced, not assumed).
RUN mkdir -p /home/node/.claude /home/node/.codex \
    && chown node:node /home/node/.claude /home/node/.codex
ENV CLAUDE_CONFIG_DIR=/home/node/.claude
# Same story for Codex: the gc-codex-config volume mounts here, and the
# launcher's merged config rides a read-only bind nested under it.
ENV CODEX_HOME=/home/node/.codex
# The root-owned npm prefix is deliberate: an agent that can rewrite its
# own CLI install can rewrite the PreToolUse hook stack that polices it,
# and the install persists across sessions. Updates arrive as launch-time
# image rebuilds (gc launch), so the in-container auto-updater can only
# ever fail — switch it off rather than show a failing attempt every
# session.
ENV DISABLE_AUTOUPDATER=1
USER node
