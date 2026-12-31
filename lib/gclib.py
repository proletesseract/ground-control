"""Ground Control shared library — used by bin/gc and bin/gc-hook.

Python 3.11+ (the Codex launch path imports tomllib). Only dependency:
PyYAML.
"""
import contextlib
import copy
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

# Lanes (the 2026-07-19 decision, post-critique; `routed` GC-014):
#   full  — Scoping (define + validate the problem; brief) -> Design (recon +
#           options + plan) -> Build (implement + test loop) -> Review
#           (step-back re-derivation + retro)
#   small — Plan (Scoping+Design compressed, one session) -> Build -> Review
#   patch — one ROUND-LESS stage: an informal contained session for an
#           ad-hoc fix (GC-009). No gates, no rounds; `gc done` closes it.
#   routed — what `gc new` creates (GC-014): Plan -> Spike (optional) ->
#           Build -> Review. The operator never names it; the plan gate's
#           `--route` decides whether the spike runs.
# `full` and `small` stay for the tasks created under them: a task's stage
# list is fixed at creation, because stage directory numbers come from it.
# The build gate is `plan` in the small lane, `design` in the full lane and
# `spike` in the routed one — all mean "the implementation contract is
# approved". The patch lane has none: its writability comes from
# PATCH_STAGES, not from a gate.
LANES = {
    "full": ["scoping", "design", "build", "review"],
    "small": ["plan", "build", "review"],
    "patch": ["patch"],
    "routed": ["plan", "spike", "build", "review"],
}
ALL_STAGES = sorted({s for lane in LANES.values() for s in lane})
# Gate that unlocks product-code writes, per lane.
BUILD_GATE = {"full": "design", "small": "plan", "patch": None,
              "routed": "spike"}
# The lane `gc new` creates unless one is typed. NOT the readers' fallback:
# a state file with no `lane:` key predates lanes being optional and was
# created `full`, which is what task_stages still reads it as.
ROUTED_LANE = "routed"
# The plan gate's routes for a routed task (`gc round close --route`).
ROUTES = ("build", "spike", "decompose")


def gate_skipped(stamp):
    """True for a gate `--route build` stamped skipped: `{skipped: <ts>,
    round: <plan round>}`, no `approved`. Truthy like an approval on
    purpose — it is what unlocks build (BUILD_GATE) and freezes the stage
    (_round_closed) — so a reader that DISPLAYS a gate asks this first."""
    return isinstance(stamp, dict) and bool(stamp.get("skipped"))


# The task stages at which a `patch` session may run (GC-009 D1): a
# patch-lane task, or ANY task that has closed — the tail of a task
# (review fixes, CI) without reopening build. A task at a live pipeline
# stage never admits one: that would make every plan gate optional.
PATCH_STAGES = ("patch", "closed")

# The BAR — what must be true before this task's work ships. Orthogonal to
# lane: lane sets how many STAGES a task runs, bar sets how high the finish
# line is inside each of them. A task can be full-lane at `ship`, or small
# lane at `hardened`.
#
# It is a dial on how long agents LOOP, not on how hard they think.
# Reasoning is unchanged at every level; what changes is the critique pass
# budget and which findings BLOCK — the rest are written up as fast-follow
# or forwarded. Nothing is skipped or unexamined — things are deferred, and
# deferral is recorded rather than silent. (2026-09-04: the budget exists
# because unbounded "until dry" loops ran 11-14 passes per round at every
# bar; the rule itself is CLAUDE.md's "The bar".)
BARS = {
    "ship": "only correctness and safety block; everything else is written "
            "up as a fast-follow item and promoted at the gate; "
            "critique: one pass, one lens",
    "solid": "the above, plus tests for the changed surface and any finding "
             "a reviewer calls a real defect; elegance and hardening defer; "
             "critique: at most two passes, up to two lenses",
    "hardened": "nothing defers; three lenses, passes run until one comes "
                "back dry",
}
# Critique pass budget per bar: (max passes, lenses per pass). None = until
# a pass comes back dry. Advisory today: the constitution states it and
# the lint checks only that critique evidence exists (see the proposal's
# open decision 2 for wiring it into the gate lint).
CRITIQUE_BUDGET = {
    "ship": (1, 1),
    "solid": (2, 2),
    "hardened": (None, 3),
}
DEFAULT_BAR = "solid"


def task_stages(state):
    return LANES[state.get("lane") or "full"]


def has_open_round(state):
    """True iff the task sits at a lane stage with a round open. False for
    `closed` and for the round-less patch stage — the one question every
    reader of `state["round"]` asks first, so a round-less task refuses
    with a sentence instead of formatting `r%d` over None."""
    return state.get("stage") in task_stages(state) and bool(state.get("round"))


def stage_admits(state, stage):
    """Whether a session for `stage` may bind/launch on this task. The
    lane's own stages, plus `patch` on any task sitting in PATCH_STAGES.
    Asked at all four walls (gc launch, gc bind, bind_session, the
    container_mounts assertion) so they cannot disagree."""
    if stage == "patch":
        return state.get("stage") in PATCH_STAGES
    return stage in task_stages(state)


def stage_refusal(state, stage):
    """The sentence the four walls die with when stage_admits is False."""
    if stage == "patch":
        return ("a patch session runs only on a patch-lane task or a closed "
                "task; this task is at '%s'. Mid-pipeline changes go through "
                "the stage that owns them." % state.get("stage"))
    return ("unknown stage '%s' for this task's lane (expected one of %s%s)"
            % (stage, ", ".join(task_stages(state)),
               "" if "patch" in task_stages(state)
               else ", or patch once the task has closed"))


# The `NN-<stage>` stage-directory grammar. _ROUNDS_TREE_RE and
# is_final_stage_doc embed this pattern to PARSE it — one spelling for the
# two parsers that used to drift apart exactly the way the round-file
# grammar once did (F6). stage_dirname still FORMATS the shape
# independently; what ties the formatter to this pattern is the suite's
# round-trip assertion (format -> parse only), not shared text (review r4
# C-b).
# The stage name is captured by NAME, not position: interpolating a
# positionally-numbered group into a larger regex couples that regex's group
# indices to this constant, so widening the pattern here would silently
# renumber the groups its consumers read — in a fail-closed classifier for
# the frozen-rounds tree (H4). Named groups cannot renumber.
STAGE_DIRNAME_PAT = r"\d{2}-(?P<stage>[a-z]+)"


def stage_dirname(state, stage):
    stages = task_stages(state)
    return "%02d-%s" % (stages.index(stage) + 1, stage)

# Paths (relative to instance root) that are governance: propose-only for the
# model, applied only via `gc apply-proposal` (H5).
GOVERNANCE_PATTERNS = [
    r"^CLAUDE\.md$",
    r"^README\.md$",
    r"^README-instance\.md$",
    r"^\.claude/",
    # The Codex twins of .claude/: mode files (.codex/<mode>.config.toml)
    # decide a contained Codex session's provider and model, and
    # .agents/skills/ is how Codex finds the stage skills (oob41).
    r"^\.codex/",
    r"^\.agents/",
    r"^bin/",
    r"^lib/",
    r"^tests/",
    # docker/ is enforcement too: managed-settings.json is the credential
    # control (F20), gc-shim becomes /usr/local/bin/gc, and the Dockerfile
    # is the recipe docker/README.md tells the operator to `docker build docker/`
    # from the instance's own copy (build r2 critique 2, reproduced).
    r"^docker/",
    # .gitignore decides what the operator SEES in review; a session that can edit
    # it can hide a planted file from the diff (critique 3). NOT anchored to
    # the root: git honours a .gitignore in any directory, and the bound
    # task dir is writable, so an anchored pattern left the nested case open
    # (critique 5 — payload vanished from git status).
    r"(^|.*/)\.gitignore$",
    r"^proposals/applied/",
    # .gc/ + .env: added by GC-001 review (C1, C3) — bindings.yaml decides
    # gate enforcement and .env selects which credentials enter a
    # container, so both are propose-only like the rest of the stack.
    r"^\.gc/",
    r"^domains/[^/]+/domain\.md$",
    r"^domains/[^/]+/policy\.yaml$",
    r"^domains/[^/]+/repos\.yaml$",
    r"^domains/[^/]+/\.env$",
    r"^domains/[^/]+/projects/[^/]+/project\.md$",
    r"^domains/[^/]+/projects/[^/]+/references\.yaml$",
    r"^domains/[^/]+/projects/[^/]+/\.env$",
    r"^domains/[^/]+/projects/[^/]+/playbooks/",
]

# OS temp locations — always read/writable (tools drop intermediates here).
# GC_DISABLE_TEMP_ZONES exists for the test harness, whose sandbox lives in
# a temp dir and would otherwise see everything as writable.
TEMP_ZONES = [] if os.environ.get("GC_DISABLE_TEMP_ZONES") else [
    Path(tempfile.gettempdir()).resolve(),
    Path("/tmp"), Path("/private/tmp"), Path("/var/folders"),
]

# Claude Code's own per-user working files that a HOST session must be able
# to write for the harness to function: plan mode drafts its plan under
# ~/.claude/plans/ before the model can leave it (a Write the hook used to
# refuse as H0, 2026-09-02). Deliberately NOT ~/.claude/projects/*/memory/ —
# that stays refused by design (see the H0 memory arm in bin/gc-hook). Not
# gated by GC_DISABLE_TEMP_ZONES: it is under HOME, not temp, so the test
# sandbox never sees it as writable by accident.
HARNESS_ZONES = [Path.home() / ".claude" / "plans"]

# gh subcommand allowlist — read-only discovery. Everything else is blocked
# in-instance: mutations to GitHub are the operator's keystrokes on the host.
GH_ALLOWED = {
    "repo": {"list", "view", "clone"},
    "search": None,  # all of gh search is read-only
    "pr": {"list", "view", "diff", "checks", "status"},
    "issue": {"list", "view"},
    "run": {"list", "view", "watch"},
    "release": {"list", "view"},
    "workflow": {"list", "view"},
    "auth": {"status"},
    "api": set(),  # special-cased: GET only (no -X/--method/-f/-F)
}

GIT_MUTATION_VERBS = (
    "commit", "push", "reset", "rebase", "merge", "cherry-pick",
    "am", "filter-branch", "tag", "revert", "restore", "clean",
    "checkout", "switch", "branch", "stash",
)

# Bash tokens that indicate a command mutates the filesystem.
BASH_MUTATION_MARKERS = re.compile(
    r"(>>?|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\btee\b|\btouch\b|\bmkdir\b"
    r"|\btruncate\b|\bln\b|\bchmod\b|\bpatch\b)"
)

MUTATING_HTTP = re.compile(
    r"(-X|--request|--method)\s*=?\s*(POST|PUT|PATCH|DELETE)", re.IGNORECASE)
# curl/wget/httpie with a body or method flag mutate implicitly.
IMPLICIT_POST = re.compile(
    r"\bcurl\b[^|;&]*(\s-(d|F)\b|--data\b|--data-\w+|--form\b|--json\b|--upload-file\b)"
    r"|\bwget\b[^|;&]*(--post-data|--post-file|--body-data|--body-file)"
    r"|\bhttps?\s+(POST|PUT|PATCH|DELETE)\b")
# Interpreters fed code any way OTHER than a plain script file can write
# anywhere without a parseable path — un-analyzable, so bound sessions may
# not use them (H2/H0 defense). Covers -c/-e/--eval, -m, stdin dash,
# heredocs, and piping into the interpreter; bash/sh -c counts too.
INTERPRETER_INLINE = re.compile(
    r"\b(python3?|node|perl|ruby|deno)\b[^|;&]*\s(-c|-e|--eval|-m|-\s|-$|<<)"
    r"|\|\s*(python3?|node|perl|ruby|deno)\b"
    r"|\b(bash|sh|zsh)\s+(-[a-z]*c)\b")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The three universal-newline spellings; `\r` only OUTSIDE a `\r\n`
# pair, so two adjacent delimiter groups cannot split one CRLF between
# them. ONE spelling — the r5 defect took editing three copies.
_NL = r"\r\n|\r(?!\n)|\n"
_FRONTMATTER_RE = re.compile(
    "^---(?:%(nl)s)(.*?)(?:%(nl)s)---(?:%(nl)s|\\Z)" % {"nl": _NL},
    re.DOTALL)


def split_frontmatter(text):
    """(block, body) for a leading --- block; (None, text) if there is none.

    `block` is the RAW text between the delimiters — NOT a line list. An
    earlier r4 shape returned `.splitlines()`, but `str.splitlines` also
    splits on \\v \\f \\x1c-\\x1e, which PyYAML then rejects as non-printable:
    a block that `parse_frontmatter` used to refuse (fail-closed, {}) parsed
    clean after the round-trip (fail-OPEN), in the path that feeds
    `gc new --from-backlog` defaults and the hook's spawned_by rule (refute
    r4 F6). The raw block is the one thing worth sharing — the delimiter
    grammar — and both callers derive from it: `parse_frontmatter` hands it
    to YAML whole, `set_frontmatter` splits it itself.

    The ONE place the delimiter grammar lives (review r1 flagged the
    duplication; r3 left it). All three universal-newline spellings
    (`\\r\\n`, `\\r`, `\\n`) are RECOGNIZED around the delimiters, because
    gc's byte-mode keystroke reads decode without newline translation
    while its text-mode reads repair endings at open() — an LF-only
    grammar made the ONE question ("is this a block?") answer
    differently at gc's two kinds of keystroke reader (F21: a CRLF item
    silently scaffolded a default-everything task while a CRLF
    project.md parsed fine; CR-only splits the same way — build r5
    critique, refute 2). A closing delimiter that ends the file with no
    trailing newline closes the block too (`\\Z` — a well-formed block
    read as "no block", so `gc new` scaffolded defaults and the
    promotion stamp prepended over it; review r5). The `\\r` arm matches
    only when NOT opening a `\\r\\n` pair: a bare `\\r\\n?` straddled the
    pair between two delimiter groups, so an EMPTY block was recognized
    in its CRLF spelling alone — all three spellings now answer
    identically (unrecognized: two adjacent delimiters have no newline
    between them to share; review r5). Recognition IS the whole fix:
    block and body come back byte-exact, `\\r` included — YAML itself
    treats CR and CRLF as line breaks, so the parse needs no
    normalization, and the writers (`set_frontmatter`,
    `delete_frontmatter_keys`) route through this split without any
    risk of a whole file's endings being silently rewritten (their
    splitlines/join rebuilds only the block they edit)."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None, text
    return m.group(1), text[m.end():]


def _frontmatter_mapping(text, where):
    """The leading --- frontmatter block of TEXT as a mapping — {} when
    there is NO block, a ValueError naming `where` when there is one
    that does not parse or parses to a non-mapping (a scalar from a
    dropped colon, a list). This is the ONE frontmatter grammar
    (one-grammar-loud-arms): `parse_frontmatter` is its swallowing
    wrapper for readers that must tolerate anything (the hook's
    fail-open paths); keystroke readers (`gc new`'s item/brief reads,
    `project_work_repo`, migration 0002's project.md read — a broken
    block there routes to needs_attention with the RIGHT diagnosis, not
    a wrong-cause round-trip complaint) let the raise become a die, so a
    broken block is loud at the keystroke instead of silently yielding
    defaults — documented-but-dead config is the pattern GC-006
    deletes, and the swallow-only shape reintroduced it one layer down
    (review r2, blocking 3)."""
    block, _ = split_frontmatter(text)
    if block is None:
        return {}
    try:
        data = yaml.safe_load(block) or {}
    except Exception as e:
        raise ValueError("%s has a frontmatter block that does not parse "
                         "as YAML (%s) — every key in it is dead. Fix the "
                         "block." % (where, e))
    if not isinstance(data, dict):
        # e.g. a dropped colon (`---\nwork_repo\n---`) parses to a bare
        # string; asked before any `in`/`.get`, which on a str are a
        # substring test and an AttributeError (F15).
        raise ValueError("%s has a frontmatter block that parses to a "
                         "YAML %s, not a `key: value` mapping — every key "
                         "in it is dead. Fix the block."
                         % (where, type(data).__name__))
    return data


def parse_frontmatter(text):
    """Parse a leading --- YAML frontmatter block out of TEXT. Returns {}
    both when there is none and when the block is broken (fail-closed —
    a non-dict here was F15's mechanism: a substring `in` test, then an
    AttributeError past the hook's fail-open boundary). Callers that
    hold an artifact's bytes already — because they read it through an
    AgentPath's `.text()` door — use this rather than re-opening the
    path. Callers serving a KEYSTROKE call `_frontmatter_mapping`
    instead, so the operator hears about the broken block."""
    try:
        return _frontmatter_mapping(text, "frontmatter")
    except ValueError:
        return {}


def set_frontmatter(text, updates):
    """Set keys in a leading --- block, appending any that are absent.
    Creates the block when the file has none. Shares the delimiter grammar
    with `parse_frontmatter` via `split_frontmatter` — so the writer
    recognizes exactly the blocks the reader does, CRLF included: an
    LF-only writer PREPENDED a fresh block above an unrecognized CRLF one,
    and the orphaned original's keys read as body text forever after
    (F21, probed at the `--from-backlog` promotion stamp). The rewritten
    BLOCK comes back LF-normalized (splitlines strips the `\\r`; the edit
    is a rewrite of the block anyway); the body is untouched, endings
    included. Lived in bin/gc as _set_frontmatter until migration 0002
    needed it (migrate.py imports gclib only)."""
    block, body = split_frontmatter(text)
    lines = block.splitlines() if block is not None else []
    for key, val in updates.items():
        entry = "%s: %s" % (key, val)
        for i, ln in enumerate(lines):
            if re.match(r"^%s\s*:" % re.escape(key), ln):
                lines[i] = entry
                break
        else:
            lines.append(entry)
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def delete_frontmatter_keys(text, keys):
    """Remove plain single-line `key: value` entries from a leading ---
    block. Returns (new_text, removed, odd): `removed` lists keys whose
    entry was stripped; `odd` lists keys present in a shape this refuses
    to guess at (empty value, block scalar, or an indented continuation —
    i.e. a list or nested mapping). A caller migrating files routes `odd`
    to needs_attention rather than editing blind (GC-006 migration 0002).
    A block emptied by the removal is dropped entirely. CRLF blocks are
    recognized (the shared grammar) and come back LF-normalized when a key
    is removed — the same rewrite-on-edit contract as `set_frontmatter`;
    a CRLF item's `repo:` strips instead of surviving invisibly (F21)."""
    block, body = split_frontmatter(text)
    if block is None:
        return text, [], []
    key_re = re.compile(r"^(%s)\s*:(.*)$"
                        % "|".join(re.escape(k) for k in keys))
    # An indented comment-only line cannot be a YAML value continuation —
    # it is prose documenting the entry above it (the backlog TEMPLATE's
    # shape), so it neither makes a key "odd" nor survives the key's
    # removal.
    comment_re = re.compile(r"^\s+#")
    lines = block.splitlines()
    out, removed, odd = [], [], []
    skipping = False
    for i, ln in enumerate(lines):
        if skipping and comment_re.match(ln):
            continue  # trailing comment block of a just-removed key
        skipping = False
        m = key_re.match(ln)
        if not m:
            out.append(ln)
            continue
        val = m.group(2).strip()
        nxt = ""
        for follow in lines[i + 1:]:
            if not comment_re.match(follow):
                nxt = follow
                break
        if not val or val.startswith(("|", ">")) or nxt[:1] in (" ", "\t"):
            odd.append(m.group(1))
            out.append(ln)
        else:
            removed.append(m.group(1))
            skipping = True
    if not removed:
        return text, [], odd
    # Round-trip verify before anyone writes it, the way 0002's
    # set_frontmatter path already does: the edited block must parse to
    # the same mapping minus exactly the removed keys. A mangled block
    # (a shape the line grammar above did not anticipate) is REFUSED —
    # every removed key comes back as `odd`, so a migrating caller routes
    # the file to needs_attention instead of writing blind (GC-006
    # fast-follow 6). Parse failures on either side count as mismatch.
    try:
        before = yaml.safe_load(block) or {}
        after = yaml.safe_load("\n".join(out)) or {}
        expected = {k: v for k, v in before.items() if k not in removed}
    except yaml.YAMLError:
        before, after, expected = None, {}, {}
    if not isinstance(before, dict) or after != expected:
        return text, [], sorted(set(odd) | set(removed))
    if not any(ln.strip() for ln in out):
        return body, removed, odd
    return "---\n" + "\n".join(out) + "\n---\n" + body, removed, odd


def read_frontmatter(path):
    """Parse a leading --- YAML frontmatter block. Returns {} if none.

    Reads through the guarded door: the one caller is the HOOK deciding
    whether a backlog-item edit is allowed, and a backlog item is
    agent-editable by design — this was the raw `read_text()` the review
    found outside AC9's hand-placed allowlist, the proof that a list of
    guarded call sites always has a forgotten member (D13). A refusal
    raises SystemExit(1); the hook converts that into a block, because in
    hook exit-code semantics only 2 blocks and anything else fails open."""
    return parse_frontmatter(AgentPath(path, "frontmatter source").text())


def find_root(start=None):
    """Walk upward from `start` (or cwd) to the instance/template root,
    identified by CLAUDE.md + domains/ + bin/gc-hook."""
    p = Path(start or os.getcwd()).resolve()
    for candidate in [p] + list(p.parents):
        if (
            (candidate / "CLAUDE.md").is_file()
            and (candidate / "domains").is_dir()
            and (candidate / "bin" / "gc-hook").is_file()
        ):
            return candidate
    return None


def die(msg, code=1):
    print("gc: error: %s" % msg, file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- tasks ----

def iter_task_dirs(root):
    for state in root.glob("domains/*/projects/*/tasks/*/state.yaml"):
        yield state.parent


def find_tasks(root, name):
    """EVERY task dir with this slug. The non-dying half of `find_task`,
    for readers that must render an ambiguity rather than die of one —
    `gc status --epic` follows pointers that are DATA an item carries, so
    one mis-stamped member must not be able to abort the whole report
    (build r1 critique, re-derive B4)."""
    return [d for d in iter_task_dirs(root) if d.name == name]


def resolve_project(root, name):
    """The project directory for a project NAME, or die. One spelling of
    the six-line resolver that was pasted verbatim into three keystrokes
    (`gc new`, `gc backlog add`, `gc backlog supersede`) — the third copy
    was added by the task whose thesis was "check the code the change
    ADDS for the same pattern" (GC-008 fast-follow 1). The two messages
    were already identical at every site, so nothing was flattened.

    `<domain>/<project>` names one exactly — the way to reach a project
    whose bare name two domains share. A slash is the separator because no
    directory name can hold one. Each part must be a plain name: the parts
    are spliced into a glob, and `--project '*'` used to resolve to the only
    project of a single-project instance."""
    parts = name.split("/")
    if len(parts) > 2 or not all(_PLAIN_NAME_RE.match(p) for p in parts):
        die("project '%s' must be <project> or <domain>/<project>, each a "
            "plain name (letters, digits, '.', '_', '-'; no globs)." % name)
    domain = parts[0] if len(parts) == 2 else "*"
    projects = sorted(root.glob("domains/%s/projects/%s" % (domain, parts[-1])))
    projects = [p for p in projects if p.is_dir()]
    if not projects:
        die("unknown project '%s'. Create it first (/gc-new-project)." % name)
    if len(projects) > 1:
        die("project '%s' exists in multiple domains: %s — name one as "
            "<domain>/%s."
            % (name, ", ".join(p.parent.parent.name for p in projects), name))
    return projects[0]


_PLAIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def find_task(root, name):
    """Resolve a task by slug (dir name), unique across all domains/projects."""
    matches = find_tasks(root, name)
    if not matches:
        return None
    if len(matches) > 1:
        die("task slug '%s' is ambiguous across projects: %s"
            % (name, ", ".join(str(m) for m in matches)))
    return matches[0]


# -------------------------------------------------------- backlog items ----

# THE grammar for "where a backlog item lives": any depth under a project's
# `backlog/` directory (status subfolders included — an item moved to
# `backlog/done/x.md` keeps its identity), `.md` files only, with
# TEMPLATE.md/README.md excluded as backlog governance rather than items.
# It used to be spelled three times — the hook's write classifier, the
# add/promote clash check, and `gc new --from-backlog`'s glob — and the
# third copy was stale (immediate children only), so an item in a subfolder
# was findable by the clash checks but unreachable by promotion: refused
# everywhere, reachable nowhere (review r3 S4). One rule, three delegates.
_BACKLOG_ITEM_PATH_RE = re.compile(r".*/backlog/(?:[^/]+/)*[^/]+\.md$")
BACKLOG_GOVERNANCE_NAMES = ("TEMPLATE.md", "README.md")

# The backlog status enum, closed on purpose: one vocabulary, one reading
# for every consumer (GC-003's srv/schema.py encodes it from the
# human-authoritative docs/backlog-item-template.md). Verb-aligned triples
# — promote -> promoted -> promoted_to:, supersede -> superseded ->
# superseded_by: — so the keystroke, the status and the pointer field all
# spell the same word (GC-008 D1, D2).
BACKLOG_STATUSES = ("open", "promoted", "superseded", "resolved", "dropped")
# Dispositions that take an item out of the live set.
BACKLOG_TERMINAL = ("superseded", "resolved", "dropped")
# Grammars that predate the enum and are READ FOREVER, never rewritten: a
# hand-stamped bare `done`, and the compound `merged -> <successor>` value
# on twelve hand-closed items. Normalized at the one helper below, so
# nothing downstream learns a second vocabulary and no migration ever has
# a reason to touch backlog/resolved/ (GC-008 F16, D1).
LEGACY_TERMINAL = ("done",)
# Every "is this item closed?" question. The two tuples stay separate
# because exactly one caller needs the split — `_member_phrase` renders
# a legacy value as `done (legacy)` — and every OTHER caller wants them
# together.
BACKLOG_ALL_TERMINAL = BACKLOG_TERMINAL + LEGACY_TERMINAL
_LEGACY_STATUS_ALIASES = {"merged": "superseded"}
# Which frontmatter FIELD carries the pointer, per status.
BACKLOG_POINTER_FIELDS = {"promoted": "promoted_to",
                          "superseded": "superseded_by"}


def is_backlog_governance_name(name):
    """Case-FOLDED, because the filesystems under gc are not all
    case-sensitive: on a default macOS volume `find_backlog_item(bl,
    "template.md")` finds TEMPLATE.md while `"template.md" in
    BACKLOG_GOVERNANCE_NAMES` says it is an ordinary item — so `gc new
    --from-backlog template` read the template as a brief and stamped
    `status:` back INTO it (build r6 F3, reproduced). Mis-cased governance
    names are refused everywhere instead: a `template.md` that would be a
    distinct file on Linux is a footgun there for the same reason it is a
    bug here. One rule for all four callers (`gc new`, promote's publish
    arm, the hook's write classifier, `gc backlog add`)."""
    return name.casefold() in tuple(
        n.casefold() for n in BACKLOG_GOVERNANCE_NAMES)


def is_backlog_item_path(rel):
    """True if this instance-RELATIVE path names a backlog item (the hook's
    classification question; governance names still match — the hook blocks
    them with a sharper message)."""
    return bool(_BACKLOG_ITEM_PATH_RE.match("/" + str(rel)))


def find_backlog_item(backlog_dir, fname):
    """The file with this FILENAME anywhere under one backlog/, or None.

    Cross-folder on purpose: a check that only looked at immediate children
    would happily create a second `retry-logic.md` beside an existing
    `done/retry-logic.md` — two files, one identity, and promotion picking
    arbitrarily between them (GC-003 F19). Sorted so a duplicate resolves
    deterministically rather than by filesystem order.

    A pure FINDER: it does not filter BACKLOG_GOVERNANCE_NAMES. A version
    that did returned None for TEMPLATE.md, which silently disabled the
    clash check for exactly those names — promotion would then have created
    a `backlog/TEMPLATE.md` out of agent-authored bytes at a path the hook
    treats as governance (build r5 critique-refute F3). Callers that must
    exclude those names say so themselves, where the reason is local."""
    if not Path(backlog_dir).is_dir():
        return None
    for p in sorted(Path(backlog_dir).rglob(fname)):
        if p.is_file():
            return p
    return None


def backlog_stem(name):
    """A backlog item's bare identity: its filename without `.md`.

    The one place that strip is spelled. The keystroke normalizes a typed
    `--by foo.md` through this door and the disposition helper normalizes
    a STORED pointer through the same one, so the two can never disagree
    about what `foo.md` names."""
    name = str(name).strip()
    return name[:-3] if name.endswith(".md") else name


# `status: merged -> retry-logic` — the pointer INSIDE the value.
_COMPOUND_STATUS_RE = re.compile(r"^(\S+)\s*->\s*(.+)$")
# `status: promoted   # -> task GC-005-foo` — the pointer in a trailing
# YAML COMMENT, invisible to safe_load, so it is read off the raw line.
# ANCHORED, no leading-whitespace class: an indented `status:` is a key
# inside a NESTED mapping, not this item's disposition. With `[ \t]*` here,
# `meta:` / `  status: x  # -> task GHOST` handed GHOST back as the
# promotion pointer and `gc new --from-backlog` refused the item as an
# already-promoted double (build r1 critique, simplify 2).
_STATUS_LINE_RE = re.compile(r"^status[ \t]*:(.*)$", re.M)
_COMMENT_POINTER_RE = re.compile(r"#\s*->\s*(?:task\s+)?(\S+)")


def _status_comment_pointer(text):
    """The legacy comment pointer off the frontmatter's `status:` line, or
    None. Read from the BLOCK, not the whole file: a `status:` line in an
    item's prose body is documentation, not frontmatter."""
    block, _ = split_frontmatter(text or "")
    if not block:
        return None
    line = _STATUS_LINE_RE.search(block)
    if line is None:
        return None
    m = _COMMENT_POINTER_RE.search(line.group(1))
    return m.group(1) if m else None


def backlog_disposition(fm, text):
    """(status, pointer) for one backlog item — THE disposition grammar.

    Three grammars have stamped a pointer onto an item over this repo's
    life, and all three are read HERE so that no consumer ever learns a
    second one: the FIELD (`promoted_to:` / `superseded_by:`, what every
    new write uses — GC-008 D1/D2), the legacy trailing COMMENT
    (`# -> task <slug>`, on items `gc new` stamped before the field
    existed), and the legacy COMPOUND value (`merged -> <successor>`, the
    hand-closes). Field wins, then comment, then compound.

    Every new write to a BACKLOG ITEM uses the field. `gc promote` still
    stamps the comment form onto the `shared/` ORIGINAL it consumed, with
    a PATH rather than a task slug — out of this task's scope to change,
    and out of this helper's reach: nothing under `shared/` is a backlog
    item, and no caller here reads one (build r1 critique, simplify 9).

    The returned status is always a bare normalized word — never a
    compound string — with `merged` folded into `superseded` and an absent
    `status:` reading as `open`, so callers compare against
    BACKLOG_STATUSES / LEGACY_TERMINAL and nothing else. A word in neither
    comes back as it stands, for the caller to render as unrecognized:
    that rendering must never be reachable by a form we DO understand,
    which is the whole reason the normalization lives in one place.

    The pointer's namespace is TYPED by the status (GC-008 D2): after
    `promoted` it names a TASK slug, after `superseded` a backlog item's
    bare filename stem — only the task namespace may feed a state.yaml
    read. A status that carries no pointer field of its own can still
    surface one the file records: the legacy grammars (comment,
    compound) have always fallen through status-independently here, and
    an `open` (or absent) status additionally surfaces a stray
    `promoted_to:` — a live promotion record under the wrong status word
    is exactly the state `gc new`'s double-promotion guard must see, and
    a guard reading the field raw would be a consumer learning a second
    grammar (GC-008 D13). It stops there, deliberately: `superseded_by:`
    is never surfaced off-status, because its namespace names backlog
    items, not tasks, so it can never be the promotion record D13 exists
    to catch — and a stray field under a TERMINAL or unrecognized status
    is not surfaced either, so those arms refuse on the status alone
    with their pre-D13 messages (build r2 critique, simplify F3 + refute
    F4). A pointer surfaced under `open` is best-effort evidence for
    guards, not a typed reference.

    Reads only. The legacy bytes are history and nothing here or
    downstream rewrites them (GC-008 F16, pinned by a byte-identity
    test)."""
    raw = fm.get("status")
    status = "" if raw is None else str(raw).strip()
    compound = None
    m = _COMPOUND_STATUS_RE.match(status)
    # Only a KNOWN legacy alias carries its pointer in the value. Firing
    # on any `x -> y` read `status: open->closed` as open-pointing-at-
    # closed; the compound spelling that exists is `merged -> <item>` and
    # nothing else (build r1 critique, re-derive M6).
    if m and m.group(1).lower() in _LEGACY_STATUS_ALIASES:
        status, compound = m.group(1), m.group(2).strip()
    # CASE-FOLDED. `Promoted` is a human writing the same word, and
    # reading it as unrecognized let `_guard_backlog_promotion` fall
    # through and create the second task D10 exists to refuse (build r1 critique,
    # plan-fidelity 5). The POINTER keeps its case — it is a filename or
    # slug, not a keyword.
    status = status.lower()
    status = _LEGACY_STATUS_ALIASES.get(status, status) or "open"

    field = BACKLOG_POINTER_FIELDS.get(status)
    value = fm.get(field) if field else None
    # SCALAR (D1), and typed by isinstance rather than by `str()`: a list
    # or mapping pointer is not a slug, and stringifying one manufactures
    # "['a', 'b']" as a task name that a later read would go looking for.
    # A non-string falls through to the legacy grammars, then to None —
    # the same "refuse to guess" `delete_frontmatter_keys` applies to a
    # shape it will not interpret.
    pointer = value.strip() if isinstance(value, str) and value.strip() else None
    # Only under `open` — which never owns a field, and which an absent
    # `status:` normalizes to — and only `promoted_to:`: the own-field
    # statuses keep their exact behavior, invalid-shape fallthrough
    # included, so `promoted` never reads `superseded_by:`. The D13
    # paragraph above says why it stops there.
    if pointer is None and status == "open":
        v = fm.get("promoted_to")
        if isinstance(v, str) and v.strip():
            pointer = v.strip()
    if pointer is None:
        pointer = _status_comment_pointer(text)
    if pointer is None:
        pointer = compound
    return status, (backlog_stem(pointer) if pointer else None)


def _atomic_write_bytes(path, data):
    """Crash-atomic write for a gc-OWNED plain file (state.yaml, bindings,
    the promoted contract): the destination holds either the old bytes or
    the new bytes, never a truncated prefix (F11 was a bare truncate-then-
    write). Generalizes the credential-write idiom at bin/gc's
    _export_creds (F37): tmp in the destination's directory (os.replace is
    atomic only within one filesystem), O_NOFOLLOW against a pre-planted
    link, fchmod on the HELD fd — never chmod by name.

    The tmp keeps the destination's existing mode; a NEW file gets 0644 —
    a deliberate widening over mkstemp's 0600, because state.yaml must stay
    container-readable (F22). EAFP, not `stat if exists`: a bare
    `mode or 0o644` would also silently widen a 0o000 file.

    On failure only THIS call's own tmp is unlinked — never a stale-sibling
    sweep, which could unlink a live concurrent save's tmp (six of eight
    save call sites run outside state_lock, F30). Crash litter is covered
    by the `.*.gc-tmp.*` .gitignore line instead (F22). Named residual: the
    directory is not fsynced — the replace is old-or-new but not
    power-loss-durable; atomicity, not durability, is the contract."""
    path = Path(path)
    try:
        dest_mode = os.stat(str(path)).st_mode & 0o777
    except OSError:
        # The whole OSError family, not just FileNotFoundError: a
        # symlink loop planted at a gc-owned dest made this stat ELOOP
        # and escaped as a traceback inside a state_lock section
        # (review r2 attack #5). Any unstattable dest degrades to 0644
        # and os.replace below replaces the offending name itself.
        dest_mode = 0o644
    tmp = path.with_name(".%s.gc-tmp.%d" % (path.name, os.getpid()))
    fd = os.open(str(tmp),  # host-io: gc-owned file, tmp+rename in a host-controlled dir
                 os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, dest_mode)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(str(tmp), str(path))  # host-io: the atomic publish of the new bytes
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            tmp.unlink()  # host-io: this call's OWN tmp only — no sibling sweep (F30)
        except OSError:
            pass
        raise


def _atomic_write_text(path, text):
    _atomic_write_bytes(path, text.encode("utf-8"))


def load_state(task_dir):
    with open(task_dir / "state.yaml") as f:  # host-io: gc-written, sealed ro in-container (H3)
        return yaml.safe_load(f)


def save_state(task_dir, state):
    header = ("# Managed by gc — do not edit by hand. Gate stamps and rounds\n"
              "# are written only by gc commands (the operator's keystrokes).\n")
    # Dumped to a string FIRST, then written atomically: a crash mid-dump
    # used to leave state.yaml truncated (F11), and state.yaml is the file
    # every gate and stage decision reads.
    body = yaml.safe_dump(state, sort_keys=False, default_flow_style=False)
    _atomic_write_text(task_dir / "state.yaml", header + body)


def task_repos(state, resolve=True):
    """Declared work repos for a task -> list of (path: Path, scope: str|None).

    `resolve=False` returns the paths AS DECLARED (expanduser only) — the
    mount code validates the declared spelling against its resolution, and
    resolving first is what made that guard vacuous (see load_references).
    expanduser applies in BOTH modes, mirroring load_references: a formerly
    separate raw variant expanded `~` while this one resolved it literally
    (`<cwd>/~/x`), so a hand-written `~/…` repo silently stopped matching
    the hook's H2 product-code rule while the mount validation, reading the
    raw form, saw the correct path (review r3 S3)."""
    out = []
    for entry in state.get("repos") or []:
        if isinstance(entry, str):
            p, scope = entry, None
        else:
            p, scope = entry["path"], entry.get("scope")
        p = Path(os.path.expanduser(p))
        out.append((p.resolve() if resolve else p, scope))
    return out


def all_work_repos(root):
    """Union of declared work repos across every task (for global rules),
    plus every project's `work_repo:` clone SOURCE. Under per-task clones
    (GC-006) no task declares the source itself, but H1/H2 must keep
    guarding it — it is the repo every clone is cut from and every task
    branch is pushed home to. Cost: one project.md parse per project per
    hook call — few projects, accepted (GC-006 plan step 8)."""
    seen = {}
    for task_dir in iter_task_dirs(root):
        try:
            state = load_state(task_dir)
        except Exception:
            continue
        for path, scope in task_repos(state):
            seen.setdefault(path, scope)
    rootp = Path(root).resolve()
    for proj in iter_project_dirs(root):
        # HOOK hot path: a raise here exits non-2 and fails OPEN, so any
        # diagnosable project.md shape is simply "no work repo" — the
        # loud answer lives in `gc new`, which lets the same grammar
        # raise. Matches the load_state swallow above.
        try:
            src = project_work_repo(proj)
        except Exception:
            src = None
        if src is None:
            continue
        # The same containment question every declaration site asks
        # (require_outside_instance), FAIL-OPEN by a skip: this is the
        # hook's hot path, where a raise exits non-2 and fails open —
        # and a source that contains or lies inside the instance
        # surviving here would make H2 block the agent's own instance
        # writes. `except Exception`, like the load_state swallow above:
        # anything escaping here fails open (build r3 critique,
        # simplify 4).
        try:
            require_outside_instance(rootp, src)
        except Exception:
            continue
        seen.setdefault(src, None)
    return list(seen.items())


# -------------------------------------------------------------- bindings ----

def bindings_path(root):
    return root / ".gc" / "bindings.yaml"


def load_bindings(root):
    p = bindings_path(root)
    if not p.is_file():
        return {}
    with open(p) as f:  # host-io: .gc/ is governance, sealed ro in-container
        return yaml.safe_load(f) or {}


def save_bindings(root, bindings):
    p = bindings_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    # Atomic like save_state (F11); its tmp needs no .gitignore line of its
    # own — .gc/* is already ignored (F22).
    _atomic_write_text(p, yaml.safe_dump(bindings, sort_keys=False))


def bind_session(root, session_id, task_name, stage, force=False, model=None,
                 mode=None):
    """Record session -> (task, stage). Called by the hook (which knows the
    session id) when it sees `gc bind`, and mirrored into state.yaml.
    REBINDING an already-bound session requires force (an operator keystroke) —
    otherwise one long session could march itself through every stage,
    defeating the fresh-session-per-stage design (RT F9/AD#5).

    `model` is the orchestrator model `gc launch` resolved for this session,
    and `mode` the launch mode it resolved under (model ids are per
    provider). Round close copies both into `state.witness` so a later
    consult runs on the model that wrote the transcript. Absent (hook binds,
    older launches) the keys are omitted and the witness runs unpinned."""
    task_dir = find_task(root, task_name)
    if task_dir is None:
        return "unknown task '%s'" % task_name
    state = load_state(task_dir)
    if not stage_admits(state, stage):
        return stage_refusal(state, stage)
    bindings = load_bindings(root)
    prior = bindings.get(session_id)
    if prior and not force:
        if (prior.get("task"), prior.get("stage")) != (task_name, stage):
            return ("session already bound to %s/%s — a session serves ONE "
                    "stage of one task. Finish there, or the operator can rebind "
                    "with `! gc bind %s %s --force`."
                    % (prior.get("task"), prior.get("stage"), task_name, stage))
        return None  # idempotent re-bind to same target
    bindings[session_id] = {
        "task": task_name,
        "task_dir": str(task_dir.relative_to(root)),
        "stage": stage,
        # The round this binding serves: a rework opens a new round at the
        # SAME stage without pruning, so task+stage alone cannot tell this
        # round's session from the last one's (`gc launch --resume`).
        "round": state.get("round"),
        "bound_at": now_iso(),
    }
    # Each key on its own value: a null `mode` would match no launch and
    # name "None" in the unpinned notice.
    bindings[session_id].update((k, v) for k, v in (("model", model),
                                                    ("mode", mode)) if v)
    save_bindings(root, bindings)
    state = load_state(task_dir)
    sessions = state.get("sessions") or {}
    sessions[session_id] = stage
    state["sessions"] = sessions
    save_state(task_dir, state)
    return None  # success


# ---------------------------------------------------------------- policy ----

def load_policies(root):
    """Merged safety policy across all domains."""
    merged = {"never_touch_paths": [], "never_mutate_patterns": []}
    for pfile in root.glob("domains/*/policy.yaml"):
        try:
            with open(pfile) as f:  # host-io: policy.yaml is governance (propose-only)
                pol = yaml.safe_load(f) or {}
        except Exception:
            continue
        merged["never_touch_paths"] += pol.get("never_touch_paths") or []
        merged["never_mutate_patterns"] += pol.get("never_mutate_patterns") or []
    merged["never_touch_paths"] = [Path(p).resolve() for p in merged["never_touch_paths"]]
    return merged


# Every key gc reads from a domain policy.yaml: the two above (hook rules)
# and `allowed_aws_profiles` (aws_profile_allowlist). Any other key is read
# by nothing, so a misspelling is a rule that silently does not exist.
POLICY_KEYS = ("never_touch_paths", "never_mutate_patterns",
               "allowed_aws_profiles")


def validate_policy_text(text):
    """Raise ValueError naming the first problem in a drafted policy.yaml.

    The readers above swallow a broken file (the hook's hot path must
    tolerate anything), so they cannot be the check: this is the loud,
    ahead-of-use one `gc create` asks before a policy first lands. It
    refuses exactly what the readers would misread — an unknown key
    (ignored), a non-list value, an entry the hook cannot use: a relative
    or `~` path (load_policies resolves it against the cwd, unexpanded)
    or a pattern that does not compile (the hook's re.search would raise
    on every Bash call)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError("does not parse as YAML (%s)" % e)
    if data is None:
        return
    if not isinstance(data, dict):
        raise ValueError("top level is %s, expected a mapping"
                         % type(data).__name__)
    unknown = sorted(str(k) for k in data if k not in POLICY_KEYS)
    if unknown:
        raise ValueError("unknown key(s) %s — gc reads only %s, so any "
                         "other key is a rule that silently does not exist"
                         % (", ".join(unknown), ", ".join(POLICY_KEYS)))
    for key in POLICY_KEYS:
        val = data.get(key)
        if val is None:
            continue
        if not isinstance(val, list):
            raise ValueError("`%s:` must be a list, got %s"
                             % (key, type(val).__name__))
        for item in val:
            if not isinstance(item, str) or not item:
                raise ValueError("`%s:` entry %r is not a non-empty string "
                                 "(quote it)" % (key, item))
            if key == "never_touch_paths" and not os.path.isabs(item):
                raise ValueError("`never_touch_paths:` entry %r is not an "
                                 "absolute path (`~` is not expanded)"
                                 % item)
            if key == "never_mutate_patterns":
                try:
                    re.compile(item)
                except re.error as e:
                    raise ValueError("`never_mutate_patterns:` entry %r is "
                                     "not a valid regex (%s)" % (item, e))
    # The machine-wide safety hook reads the same two lists with its OWN
    # dependency-free line parser, which sees only block-style `- item`
    # lines. Ask that reader, not a description of it: a flow list, a
    # repeated key or a `#` in an entry reads as fewer (or no) rules there,
    # silently, in every session on the machine (build r1 critique B1).
    seen = _safety_global_parse(text)
    if seen != (data.get("never_touch_paths") or [],
                data.get("never_mutate_patterns") or []):
        raise ValueError(
            "the machine-wide safety hook (bin/gc-safety-global) would read "
            "these rules as never_touch_paths=%r, never_mutate_patterns=%r. "
            "Write both as block lists — one `- item` per line, single "
            "quotes if any, no `#` inside an entry, each key once" % seen)


def _safety_global_parse(text):
    """`parse_policy_lines` from bin/gc-safety-global, loaded by path from
    this engine. It is the engine's copy of the reader: the copy that
    enforces machine-wide is the one installed in ~/.claude/hooks/, which
    `gc update` does not refresh, so the two can drift."""
    import importlib.machinery
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "bin" / "gc-safety-global"
    loader = importlib.machinery.SourceFileLoader("gc_safety_global",
                                                  str(path))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod.parse_policy_lines(text)


# ----------------------------------------------------------- references ----

def project_dir_for_task(root, task_dir):
    return task_dir.parent.parent  # tasks/<slug> -> project dir


def iter_project_dirs(root):
    """Every project directory in the instance (domains/*/projects/*)."""
    for p in sorted(Path(root).glob("domains/*/projects/*")):
        if p.is_dir():
            yield p


def _project_declaration(project_dir, key, bad_value_tail):
    """(pm path, declared string or None, raw text) for one project.md
    frontmatter KEY — the ONE spelling of the read AND the guard for
    every declaration key (invoked per accessor; no caching): the
    grammar raise, the bad-value raise and the near-miss-spelling raise
    live here once, with the key name as the parameter, so the keys
    cannot grow drifting spellings of the same diagnosis (the one
    grammar, F15). (None, "") halves when the file is absent; raises
    with the file named when it cannot be read or its block is broken.
    The near-miss set is DERIVED from the key (normalized spelling +
    plural) — a hand-kept alias tuple per key is the drifting-spellings
    shape this guard exists to prevent, and a containment test
    ("work" in k) false-fired on `network_reporting:`, a legitimate
    unrelated key on a governance file no agent can fix (probed, build
    r2 critique, refute 6). `bad_value_tail` finishes the bad-value
    sentence."""
    pm = Path(project_dir) / "project.md"
    pm_text = ""
    if pm.is_file():
        try:
            with open(pm) as f:  # host-io: project.md is governance (propose-only)
                pm_text = f.read()
        except Exception as e:
            raise ValueError("%s could not be read (%s) — every "
                             "frontmatter key in it is dead. Fix the "
                             "file." % (pm, e))
    pm_fm = _frontmatter_mapping(pm_text, pm)
    if key in pm_fm:
        val = pm_fm[key]
        if not val or not isinstance(val, str):
            raise ValueError("%s has `%s:` but its value (%r) %s"
                             % (pm, key, val, bad_value_tail))
        return pm, val, pm_text
    norm = re.sub(r"[^a-z]", "", key.lower())
    near = [k for k in pm_fm if isinstance(k, str) and k != key
            and re.sub(r"[^a-z]", "", k.lower()) in (norm, norm + "s")]
    if near:
        raise ValueError("%s frontmatter has `%s:` — did you mean "
                         "`%s:`?" % (pm, near[0], key))
    return pm, None, pm_text


def project_work_repo(project_dir):
    """The project's declared work repo: `work_repo:` in project.md's
    frontmatter, as an expanduser'd RESOLVED Path — or None when the
    project genuinely declares none (a repo-less project is a legitimate
    shape: no project.md, or frontmatter without the key and no legacy
    `## Repos` section).

    This is the SOLE source `gc new` clones from (GC-006 D2): there is no
    flag override and no per-item frontmatter. project.md is governance
    (propose-only), so the value is operator-reviewed by construction.

    RAISES, with the operator-facing diagnosis as the message, for every
    documented-but-dead shape — silent ignore would recreate exactly the
    pattern GC-006 deletes (AC1's loud arm). This is the ONE grammar for
    the question: `gc new` converts any raise to a die; the hook's hot
    path (all_work_repos) swallows it inline, where the fail-open stakes
    are visible. A second reader re-deriving the diagnosis is the
    drift-bug factory — it shipped a substring-`in` traceback on a
    scalar frontmatter block within one screen of the pattern done right
    (review r1, F15)."""
    pm, wr, pm_text = _project_declaration(
        project_dir, "work_repo",
        "is not a plain path string. Fix the value.")
    if wr is not None:
        try:
            p = Path(os.path.expanduser(wr))
            # A RELATIVE value is relative to the project that declares
            # it, never to wherever the keystroke happened to run — the
            # hook's guard set must not vary with cwd (GC-006 fast-follow
            # 4). All live values are absolute; this pins the semantics.
            if not p.is_absolute():
                p = Path(project_dir) / p
            return p.resolve()
        except (OSError, RuntimeError) as e:
            # resolve() raising (a symlink loop in the path) is a bad
            # VALUE, not an absent key — diagnosed as itself, not as
            # "not a plain path string" (review r1: the blanket-try
            # shape mis-filed it there).
            raise ValueError("%s `work_repo:` names %s, which cannot "
                             "be resolved (%s). Fix the value."
                             % (pm, wr, e))
    if re.search(r"(?m)^##\s+Repos\b", pm_text):
        raise ValueError("%s declares repos in a `## Repos` section but "
                         "has no `work_repo:` frontmatter — the old "
                         "format. Run `gc update` (migration 0002 writes "
                         "the frontmatter), or add `work_repo:` by hand."
                         % pm)
    return None


def project_push_home(project_dir):
    """The project's declared push home: `push_home:` in project.md's
    frontmatter, beside `work_repo:` — the target `gc push` publishes the
    task branch to. The declaration IS the answer (GC-006 D10): any git
    push target, verbatim — gc holds no opinion about its locality — or
    the literal string "none" in any case, the explicit local-only
    opt-out, returned CANONICALIZED to lowercase "none" (the case-fold
    lives here, the key's one reader, so no caller re-derives it —
    YAML hands `None`/`NONE` over as strings, and a value that says
    "no home" must never become a push target named None). Returns
    the declared string, or None when the project declares nothing:
    a LEGAL state that `gc push` answers loudly with the paste-ready
    remedy (and round close warns about without blocking). Read LIVE at
    push time — project.md is governance (propose-only) and
    host-resident, so there is no snapshot to go stale and no
    live-vs-recorded precedence to get wrong.

    RAISES like `project_work_repo` for documented-but-dead shapes
    (broken block, non-string/empty value, near-miss spellings): a
    declaration that silently reads as "absent" is exactly the pattern
    GC-006 deletes. Declared residuals of the verbatim contract: a
    RELATIVE value resolves against the clone at push time, and a
    remote NAME (`origin`) or `.` re-does the clone's own alias — the
    operator's own geometry, not chased (build r5 critique, refute 4)."""
    _, ph, _ = _project_declaration(
        project_dir, "push_home",
        "is not a plain string. Declare a git push target, or `none` "
        "for local-only.")
    return "none" if ph and ph.strip().lower() == "none" else ph


def project_base_branch(project_dir):
    """The project's declared base branch: `base_branch:` in project.md's
    frontmatter — the branch `gc new` cuts task branches from, and so the
    one `gc refresh` and the round-close drift line measure against (they
    follow the clone's origin/HEAD, which `gc new` points at it). None when
    undeclared: the remote's default branch, as before (GC-V01 AC9).

    For a project whose work repo has a URL origin the branch is the
    REMOTE's; with no URL origin it is the work repo checkout's own local
    branch of that name. Either way, absent means `gc new` dies — it never
    falls back to another base.

    RAISES like the other declaration accessors (one grammar, F12), and on
    a value git would not accept as a branch name — asked of git
    (`check-ref-format`), not re-implemented here."""
    pm, bb, _ = _project_declaration(
        project_dir, "base_branch",
        "is not a plain string. Declare a branch name.")
    if bb is None:
        return None
    r = git(project_dir, "check-ref-format", "refs/heads/%s" % bb,
            check=False)
    if r.returncode != 0:
        raise ValueError("%s has `base_branch: %s`, which is not a valid "
                         "branch name. Fix the value." % (pm, bb))
    return bb


def _reference_entries(ref_file):
    """Raw declared path strings from a references.yaml — the ONE
    extraction grammar (GC-006): RAISES on a file that does not parse,
    a top-level shape that is not a mapping, or an entry with no usable
    `path:`. load_references swallows the raise (it feeds global hook
    rules that must tolerate anything); validate_task_paths converts it
    to a die() naming the file — one grammar, so the loud answer and
    the loaded answer cannot drift (critique r1 simplify F7)."""
    with open(ref_file) as f:  # host-io: references.yaml is governance (propose-only)
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError("top level is %s, expected a mapping with a "
                         "`references:` list" % type(data).__name__)
    refs = data.get("references") or []
    # A scalar or mapping would be ITERATED — a string one character per
    # "path", a mapping one key per path — and every piece would become a
    # read-only mount (GC-015 critique N4, folded at the build r1 gate).
    if not isinstance(refs, list):
        raise ValueError("`references:` is %s, expected a list of entries"
                         % type(refs).__name__)
    out = []
    for entry in refs:
        p = entry.get("path") if isinstance(entry, dict) else entry
        if not isinstance(p, str) or not p:
            raise ValueError("entry with no usable `path:` (%r) — every "
                             "entry after it would be dropped" % (entry,))
        out.append(p)
    return out


def load_references(root, task_dir, state=None, resolve=True):
    """Reference repos for a task = project references.yaml entries plus any
    task-scoped additions recorded by `gc add-reference` in state.yaml.

    `resolve=False` returns the paths AS DECLARED. The mount code needs
    that: resolving before checking is what made the "declared paths must
    not be symlinks" guard vacuous — it compared a resolved path against
    its own resolution, which is true by construction, so a declared path
    later swapped for a symlink was silently mounted at its target."""
    paths = []
    ref_file = project_dir_for_task(root, task_dir) / "references.yaml"
    if ref_file.is_file():
        try:
            for p in _reference_entries(ref_file):
                paths.append(Path(os.path.expanduser(p)))
        except Exception:
            pass
    if state is None:
        try:
            state = load_state(task_dir)
        except Exception:
            state = {}
    for p in state.get("extra_references") or []:
        paths.append(Path(os.path.expanduser(p)))
    return [p.resolve() for p in paths] if resolve else paths


# ------------------------------------------------------------ gc create ----

# The ONLY paths `gc create` writes, per kind: rel path -> required. Fixed
# here, never taken from the drafts — a drafted set holding any other path
# (a `.env`, a `.gitignore`, anything under `tasks/`) is refused whole.
CREATE_MANIFESTS = {
    "domain": {"domain.md": True, "policy.yaml": True, "repos.yaml": False},
    "project": {"project.md": True, "references.yaml": False,
                "playbooks/README.md": False},
}

# Files `gc create` adds itself, from the instance, never from the drafts:
# rel path -> the instance file it copies. backlog/TEMPLATE.md is a copy of
# the backlog item template, so an agent has nothing to draft — and its
# name is one the hook refuses an agent under any backlog/ directory.
CREATE_SUPPLIED = {
    "domain": {},
    "project": {"backlog/TEMPLATE.md": "docs/backlog-item-template.md"},
}


def validate_scaffold(kind, files):
    """Raise ValueError naming the first drafted file that the code which
    reads it in production would refuse or misread. `files` maps manifest
    rel path -> decoded text. The project files are checked by the
    production readers themselves (`project.md`'s declaration accessors,
    `_reference_entries`), run against a private copy — one grammar, so
    what passes here is what `gc new` and `gc launch` accept later.
    `repos.yaml` is read by no code (agents read it), so its check is that
    it parses as a mapping."""
    manifest = CREATE_MANIFESTS[kind]
    for rel, required in manifest.items():
        if required and rel not in files:
            raise ValueError("%s is required for a %s and was not drafted"
                             % (rel, kind))
    for rel in ("domain.md", "project.md"):
        if rel in files and not files[rel].strip():
            raise ValueError("%s is empty" % rel)
    if "policy.yaml" in files:
        try:
            validate_policy_text(files["policy.yaml"])
        except ValueError as e:
            raise ValueError("policy.yaml: %s" % e)
    if "repos.yaml" in files:
        try:
            data = yaml.safe_load(files["repos.yaml"])
        except yaml.YAMLError as e:
            raise ValueError("repos.yaml does not parse as YAML (%s)" % e)
        if data is not None and not isinstance(data, dict):
            raise ValueError("repos.yaml: top level is %s, expected a mapping"
                             % type(data).__name__)
    if kind != "project":
        return
    with tempfile.TemporaryDirectory(prefix="gc-create-") as tmp:
        tmp = Path(tmp).resolve()
        for rel in ("project.md", "references.yaml"):
            if rel in files:
                _atomic_write_bytes(tmp / rel, files[rel].encode("utf-8"))
        try:
            project_work_repo(tmp)
            project_push_home(tmp)
            project_base_branch(tmp)
            if "references.yaml" in files:
                try:
                    _reference_entries(tmp / "references.yaml")
                except Exception as e:
                    raise ValueError("references.yaml: %s" % e)
        except ValueError as e:
            # The readers name the file by its path; name it by the draft.
            raise ValueError(str(e).replace(str(tmp) + os.sep, ""))


def resolve_scope(repo, scope):
    """The declared write scope as a resolved Path inside `repo`, or a
    ValueError whose message is the operator-facing reason it is not
    usable — the ONE predicate for `gc new` (asked of the fresh clone)
    and container_mounts (asked at launch). A second spelling is how the
    gc-new preflight shipped accepting `/abs` and `../` scopes that
    launch then refused, stranding a fully provisioned task (build r2
    critique, refute 5)."""
    rrepo = Path(repo)
    try:
        sub = (rrepo / scope).resolve()
        rroot = rrepo.resolve()
    except (OSError, RuntimeError):
        raise ValueError("write scope '%s' cannot be resolved inside %s "
                         "(a symlink loop?)." % (scope, repo))
    if not (sub.is_dir() and not (rrepo / scope).is_symlink()
            and is_under(sub, rroot)):
        raise ValueError("write scope '%s' does not name a real directory "
                         "inside %s (it resolves to %s). gc does not "
                         "create it — the scope must name a subdirectory "
                         "that exists." % (scope, repo, sub))
    if sub == rroot:
        # `is_under(x, x)` is True, so "." (or "./", or the repo's own
        # name) would make the ro and rw mount entries name ONE path,
        # last-wins dedup keeps the rw one, and the whole repo is
        # writable while state.yaml advertises a narrowed blast radius
        # (F32's blind spot). A scope that names the whole repo is not a
        # scope.
        raise ValueError("write scope '%s' in %s resolves to the repo "
                         "itself. A scope names a SUBDIRECTORY — the "
                         "point is that the rest of the repo stays "
                         "read-only. Drop the scope to declare the whole "
                         "repo writable." % (scope, repo))
    return sub


def require_mountable(path):
    """RAISES ValueError when `path` cannot ride a docker `--mount`
    option: the options are CSV with no escape, so a `,` splits them and
    a `"` fails as a bare quote in a non-quoted field (a newline breaks
    the argument outright). The ONE spelling of launch's MOUNTABILITY
    question (F22) — launch keeps the authoritative ask on every spec it
    emits (_mount_spec), and every keystroke that turns a path into a
    future mount source asks it BEFORE committing anything: `gc new`
    for the task dir, the computed clone path, and the scope path — the
    resolved-prefix join before disk, the in-repo resolution once the
    clone exists to resolve inside; `gc add-reference` before
    persisting. The OPERAND is the resolution launch mounts, never the
    declared spelling. Asked only at launch, a comma declaration
    provisioned a task every later `gc launch` refused — the
    stranded-task class that F18's `--scope` hole and review r2's
    containment blocking already produced twice. Callers prepend their
    keystroke's framing and remedy — launch's "rename the directory" is
    exactly wrong for a gc-derived clone path."""
    bad = [c for c in (",", '"', "\n") if c in str(path)]
    if bad:
        raise ValueError("docker parses --mount options as CSV, and %s "
                         "cannot be escaped inside a path (a comma splits "
                         "the options; a double quote fails as a bare "
                         "quote in a non-quoted field): %s"
                         % (" or ".join(repr(c) for c in bad), path))


def require_frontmatter_scalar(value, label):
    """RAISES ValueError when `value` cannot ride a frontmatter VALUE.

    `set_frontmatter` builds the line by raw interpolation (`"%s: %s"`),
    which is safe for every scalar YAML round-trips as itself and unsafe
    for everything else. `superseded_by: odd: name` is a mapping-in-a-
    mapping and kills the item's entire block; `superseded_by: #x` is a
    comment, so the pointer silently reads back as absent; `no`, `off`,
    `123` and `2026-01-01` come back as a bool, an int, a date — not the
    slug that was written.

THE RULE: every operator-supplied string that reaches a frontmatter
    VALUE is asked this, ONCE, where it is MINTED — never at each door
    that spends it. Asking per-write is both leaky and over-strict: it
    missed `gc promote`'s `spawned_by:` stamp entirely (nested under a
    condition the write does not share) and refused two lookup KEYS that
    are never written at all, which made items `gc backlog add` itself
    creates permanently unpromotable (build r1 critique, refute-pass3 2
    and 3, simplify-pass3 3 and 4).

    The rule is satisfied by CONSTRAINT as readily as by this predicate,
    and both count. `gc backlog add`'s `--priority` and `--lane` reach a
    hand-built frontmatter line, and neither is asked here because
    argparse already admits only a closed set — a guard behind that would
    be unreachable. What must never happen is a third thing: an
    operator-supplied value reaching a VALUE with neither.

    Asked here today: a TASK SLUG at `gc new` (spent as `promoted_to:`,
    and later as `spawned_by:` on every item that task publishes) and a
    SUPERSESSION SUCCESSOR at `gc backlog supersede --by` (spent as
    `superseded_by:`). That list is a consequence of the rule, not the
    rule — a new free-text operand means a new ask beside where it is
    read, not a new door here.

    Deliberately NOT `gc backlog add`'s kebab regex: this instance already
    carries `backlog/_testing-feedback.md`, and a stricter rule would make
    an existing item unsupersedable. The question is "does YAML give this
    back unchanged", nothing more."""
    text = str(value)
    try:
        loaded = yaml.safe_load("k: " + text)
    except Exception:
        loaded = None
    if loaded != {"k": text}:
        # Colon-SPACE, not colon: `a:b` is a legal plain scalar and passes
        # (build r1 critique, refute-pass3 6). This sentence is the only
        # renaming guidance the operator gets, so it must not over-warn.
        raise ValueError(
            "%s '%s' cannot be written as a frontmatter value — YAML reads "
            "it back as something other than the name given. Avoid `: `, "
            "`#`, quotes, leading/trailing spaces, and words YAML types for "
            "you (yes/no/on/off/null, bare numbers and dates)."
            % (label, text))


def require_git_repo(p, declared_in, remedy):
    """Die unless `p` is an existing git repository — the ONE spelling of
    "is this a usable work repo?" for `gc new` (asking it of the clone
    source) and validate_task_paths (asking it of state.yaml's entries).
    The two sites had already drifted once ("is not a git repository" vs
    "does not exist" — review r1, collapse 3). `remedy` is the caller's
    fix-it sentence, since the right remedy depends on which file
    declared the path."""
    where = "work repo %s (declared in %s)" % (p, declared_in)
    if not p.is_dir():
        die("%s does not exist. %s" % (where, remedy))
    if not (p / ".git").exists():
        die("%s is not a git repository (no .git). %s" % (where, remedy))


def require_outside_instance(root, declared):
    """RAISES ValueError unless `declared` resolves to a path cleanly
    OUTSIDE the instance root — the ONE spelling of the containment
    question for work-repo and reference DECLARATIONS. Launch always
    asked it (container_mounts); `gc new` and `gc add-reference` did
    not, so an inside-instance declaration provisioned or persisted a
    task that every later `gc launch` refused — stranded at the NEXT
    keystroke, with no message at the one that caused it, and (for
    references) no remove command to undo it (review r2, blocking 2).
    all_work_repos asks the same question fail-open, being a hook hot
    path. (Honest limit: task_repos entries feeding the hook's global
    rules are NOT asked — a hand-edited state.yaml is host-tier;
    predicate-census territory.)

    Two arms, one question, mechanism-only messages — callers prepend
    their keystroke's framing ("work_repo refused:", "reference
    refused:", "refusing to launch:"). A path that CONTAINS or EQUALS
    the root would cover the instance with a second mount under the
    declared mode (F32's family). A path INSIDE the root is refused for
    two reasons at once: everything there is already readable (the
    instance mounts read-only in full — a read grant is redundant), and
    docker honours nested rw-under-ro, so a WORK-REPO mount there would
    nest a writable hole under the read-only boundary. Raises only
    ValueError — the resolve() failure modes (symlink loop) are
    converted, so an `except ValueError` caller is complete."""
    try:
        rp = Path(declared).resolve()
        rootp = Path(root).resolve()
    except (OSError, RuntimeError) as e:
        raise ValueError("declared path %s cannot be resolved (%s) — a "
                         "symlink loop?" % (declared, e))
    if rp == rootp or rp in rootp.parents:
        raise ValueError("declared path %s resolves to %s, which contains "
                         "or equals the instance root (%s) — mounting it "
                         "would cover the instance under its own mode. "
                         "Declared paths live outside the instance."
                         % (declared, rp, rootp))
    if is_under(rp, rootp):
        raise ValueError("declared path %s resolves inside the instance "
                         "(instance root: %s). Everything there is "
                         "already readable in a contained session — the "
                         "instance mounts read-only in full — and a "
                         "work-repo mount there would nest a writable "
                         "hole under that read-only boundary. Declared "
                         "paths live outside the instance."
                         % (declared, rootp))


def validate_task_paths(root, task_dir, state):
    """Loud read-time validation of every path this task declares (GC-006
    AC3): a typo'd entry dies with gc's own error NAMING the entry and its
    source file, instead of surfacing as docker's `--mount` refusal at
    launch (GC-004 F34).

    Called at the top of `gc launch` (before any docker/AWS host command,
    dry runs included) — never inside the loaders: `task_repos`/
    `load_references` also feed the hook's global zone rules, which must
    tolerate the pruned clone of an archived task. `gc new` does not call
    this (a state.yaml to validate does not exist yet); it asks the same
    work-repo question of its clone source via require_git_repo, and
    `gc new` reads no reference entries at all — references join a task
    only later, via references.yaml edits or `gc add-reference`."""
    state_file = Path(task_dir) / "state.yaml"
    for p, _scope in task_repos(state):
        require_git_repo(p, state_file,
                         remedy="Fix the `repos:` entry, or re-provision "
                                "the clone with a fresh task.")
    # References come from two files; validate each against its source.
    # The parse question is asked of the SAME grammar the loader uses
    # (_reference_entries): what the loader would silently drop to zero
    # mounts, this converts to a die naming the file.
    ref_file = project_dir_for_task(root, task_dir) / "references.yaml"
    entries = []
    if ref_file.is_file():
        try:
            entries = _reference_entries(ref_file)
        except Exception as e:
            die("%s is unusable (%s) — its references would be silently "
                "dropped. Fix the file." % (ref_file, e))
        for p in entries:
            rp = Path(os.path.expanduser(p)).resolve()
            if not rp.is_dir():
                die("reference %s (declared in %s) does not exist or is "
                    "not a directory." % (rp, ref_file))
    for p in state.get("extra_references") or []:
        rp = Path(os.path.expanduser(p)).resolve()
        if not rp.is_dir():
            die("reference %s (declared in %s, via `gc add-reference`) "
                "does not exist or is not a directory." % (rp, state_file))


def read_zones(root, task_dir, state=None):
    """Where a bound session may READ: instance + work repos + references
    + temp. (Home-dir config the harness itself needs is not mediated by
    the hook — this governs tool targets.)"""
    if state is None:
        state = load_state(task_dir)
    zones = [root]
    zones += [p for p, _ in task_repos(state)]
    zones += load_references(root, task_dir, state)
    zones += TEMP_ZONES
    zones += HARNESS_ZONES
    return zones


def in_zones(path, zones):
    return any(is_under(path, z) for z in zones)


# ------------------------------------------------------ container launch ----

# Git paths that decide whether a commit EXECUTES code, or hides what a
# reviewer sees. Applied per WORK REPO now, not to the instance: the
# instance is mounted read-only whole, so its .git needs no per-path seal.
#   hooks/     — a planted pre-commit runs on the host at the operator's next
#                commit, and `gc` itself commits in work repos at every
#                build round close (F25).
#   config     — core.hooksPath reaches the same outcome without touching
#                hooks/.
#   commondir  — names where config, hooks, objects and refs ACTUALLY live.
#                A sealed resource reached through an UNSEALED POINTER is
#                still reachable.
#   info/attributes — `* binary` makes the whole repo review as "Binary
#                files differ": review blinding that needs no config.
#   info/exclude    — .gitignore by another name, hiding a planted file
#                from review AND from the checkpoint sweep.
#   modules/, worktrees/ — the same three surfaces again, one indirection
#                down, for submodules and linked worktrees (F26). Sealed as
#                whole directories rather than per-name, which is both
#                simpler and free of any listdir-derived entry (AC1).
#   objects/   — the object store, sealed for two reasons (GC-006 build
#                r2 gate, D6 rider a). Kernel-tier: no new objects means
#                no commit can be CREATED in-container, whatever the
#                refs say — with in-container hooks scheduled for
#                removal, mounts are the only thing standing between an
#                agent and `git commit` in the rw clone (refs/HEAD/index
#                stay writable; the full no-git-writes wall belongs to
#                the hooks-removal work — this is its object-store
#                piece). Regression insurance: under a hardlinked clone
#                (F14, closed by --no-local) writable objects were a
#                write path into the never-mounted SOURCE via shared
#                inodes. Verified: nothing agent-legit writes objects
#                in-container (read-class git only; `status` touches
#                .git/index, which is outside objects/).
# Each entry carries its creation SEED because launch CREATES an absent
# seal source before mounting it (an absent hooks/ was simply created
# in-container and a pre-commit planted in it): None means "create a
# DIRECTORY"; a string means "create a FILE with exactly this content".
# The kind used to be a hand-maintained suffix test at the creation
# site — a parallel spelling of this tuple, exactly the pattern the
# tuple exists to delete — and it silently mis-created an absent
# `.git/objects` as an empty FILE; the CONTENT decision
# (`endswith("commondir")`) was the same suffix pattern's last survivor,
# three lines below the kind fix. A live path, not a corner:
# under `--template=` every provisioned clone is born without
# `.git/hooks` and `.git/info/exclude` (review r2 rider). commondir's
# seed must be VALID, not empty — it names where config, hooks, objects
# and refs ACTUALLY live, and "." means "right here".
CONTAINER_RO_GIT_PATHS = ((".git/hooks", None),
                          (".git/config", ""),
                          (".git/commondir", ".\n"),
                          (".git/info/exclude", ""),
                          (".git/info/attributes", ""),
                          (".git/modules", None),
                          (".git/worktrees", None),
                          (".git/objects", None))


def inside_instance(root, path):
    """True if `path` is a real path INSIDE the instance — no symlink
    anywhere in it, and still under root once resolved.

    This is the invariant every instance-derived mount must satisfy, and it
    is checked ONCE at emission rather than guarded per call site. Docker
    resolves bind SOURCES host-side, so a symlink planted anywhere in a
    writable part of the tree (a new domain dir, `projects/`, `tasks/`, a
    task dir) otherwise becomes a mount of whatever it points at — build r2
    critique 3 reproduced both host `rw` and a readable host AWS credential
    file that way. Per-site is_symlink() checks were the previous answer and
    were forgotten twice in two iterations; an invariant cannot be
    forgotten in the next function someone adds.

    Work repos and references are exempt: they are operator-declared host
    paths, resolved by their loaders, and being outside the instance is
    their whole purpose."""
    p = Path(path)
    try:
        # resolve() raises RuntimeError (not OSError) on a symlink loop, and
        # a loop is plantable with one `ln -s` — that escaped bin/gc's OSError
        # handler and bricked `gc launch` instance-wide, --dry-run included
        # (build r2 critique 4).
        return p == p.resolve() and rel_to_root(root, p) is not None
    except (OSError, RuntimeError):
        return False


def work_repo_mode(state, stage):
    """'rw' for a build-stage session whose build gate is stamped, and for
    a patch session (a task sitting in PATCH_STAGES — GC-009 D1); 'ro'
    otherwise (AC10b).

    Work repos used to mount rw in EVERY stage, which left the hook as the
    only thing enforcing "no product code before the gate" — and a forged
    binding planted inside a writable work repo subverted exactly that
    check (F33). Both inputs here come from state.yaml, which is inside the
    read-only instance mount, so a contained session cannot influence
    either: the answer is computed on the host before the container exists.
    This is what makes "options before code" physical rather than advisory.

    `stage` is the task's state.yaml stage, never the launch request
    (container_mounts), so the patch arm is decided by state alone: only
    a closed or patch-lane task gets it, and it is asked first because
    the patch lane has no build gate to look up."""
    if stage in PATCH_STAGES:
        return "rw"
    build_gate = BUILD_GATE[state.get("lane") or "full"]
    stamped = bool((state.get("gates") or {}).get(build_gate))
    return "rw" if (stage == "build" and stamped) else "ro"


def shared_source_refusal(root, task_dir, state):
    """The refusal sentence when a declared repo IS the project's
    `work_repo:` source, else None.

    A patch writes the task's repo with no gate in front of it, which is
    safe only because a task's repo is its OWN clone (GC-006). Tasks that
    predate clones declare the source itself — the checkout every clone
    is cut from, shared with live tasks (GC-009 F21) — so a patch there
    would write another task's branch. Asked of project config and state
    only.

    Compared as FILES (samefile), not spellings: a case variant on APFS,
    or any second path to the checkout, is the same checkout (review r1
    S2). A side that does not exist shares nothing.

    Asked by the two patch keystrokes that write a task's repo:
    container_mounts (the rw mount) and `gc commit` (the commit). `gc
    done` does not ask: it is admitted only at stage `patch`, a
    patch-lane task is always created with its own clone, and it commits
    no clone anyway (it refuses a dirty one). Round-close checkpoints sit
    behind a stage gate; `gc push` writes no tree; `gc refresh --merge`
    refuses a dirty tree and only merges the task's own base into its
    branch, so it cannot sweep unrelated work in."""
    try:
        src = project_work_repo(project_dir_for_task(root, task_dir))
    except ValueError as e:
        return str(e)
    if src is None:
        return None
    for p, _ in task_repos(state):
        try:
            same = os.path.samefile(p, src)
        except OSError:
            same = False
        if same:
            return ("%s is the project's `work_repo:` source, not a clone "
                    "of its own — this task predates per-task clones, and a "
                    "patch would write the checkout other tasks share. "
                    "Reopen build instead: gc reopen build %s --reason \"…\""
                    % (p, state.get("task")))
    return None


def work_repo_git_seals(repo, warn=None):
    """Read-only seals for one work repo's git plumbing -> [(path, 'ro')].

    Three shapes, all handled explicitly — the old code tested
    `(.git).is_dir()` and skipped the rest in SILENCE, so a worktree or
    submodule checkout (where `.git` is a FILE) disabled the whole seal
    group with no message (F26):

    - `.git` is a DIRECTORY: seal the hook-execution and review-blinding
      paths, plus modules/ and worktrees/ whole.
    - `.git` is a FILE (linked worktree / submodule): seal the file itself,
      so it cannot be repointed at an agent-writable gitdir. The real gitdir
      it names is NOT mounted, so nothing inside it is reachable from the
      container at all — a stronger property than sealing it would be — but
      it also means in-container git cannot follow the pointer, so say so.
    - no `.git`: nothing to attack, no seals (fabricating one is its own
      defect).

    Emitted unconditionally within a shape, never `if exists()`: an ABSENT
    hooks directory was simply created in-container and a pre-commit hook
    planted in it. cmd_launch creates the sources host-side."""
    repo = Path(repo)
    dotgit = repo / ".git"
    if dotgit.is_symlink():
        die("refusing to launch: %s is a symlink. A work repo's .git decides "
            "what code runs at commit time; it is never followed through a "
            "link." % dotgit)
    if dotgit.is_dir():
        return [(repo / p, "ro") for p, _seed in CONTAINER_RO_GIT_PATHS]
    if dotgit.is_file():
        if warn:
            warn("%s is a linked worktree or submodule — its .git is a FILE "
                 "pointing at a gitdir elsewhere. That gitdir is not mounted "
                 "(nothing outside the mount set is), so the .git file is "
                 "sealed read-only and in-container git reports 'not a git "
                 "repository' for every command. Files are readable; git is "
                 "blind. The provisioned path avoids this: `gc new` clones "
                 "the project's `work_repo:` per task, and a clone's .git is "
                 "a real directory, so log/diff/status work in-container and "
                 "the hook-execution paths seal normally." % repo)
        return [(dotgit, "ro")]
    return []


def _default_warn(msg):
    print("gc: warning — %s" % msg, file=sys.stderr)


def container_mounts(root, task_dir, state=None, stage=None, warn=None):
    """Bind mounts for a contained session -> list of (path: Path, mode).

    DENY BY DEFAULT. The instance mounts READ-ONLY, and exactly two
    directories inside it are writable: the task's `shared/` and its
    CURRENT round directory. Everything else — governance files, other
    tasks, other stages, prior rounds, `.gc/`, every state.yaml, and any
    path that does not exist yet — is read-only because the instance is,
    not because a rule remembered to name it.

    That inversion is the whole task. The previous model mounted the
    instance rw and subtracted ~370 lines of seals and carve-backs from it,
    which failed once per namespace: a forgotten name, an absent one, a
    swapped one, an unsealed pointer. An allowlist of protections inside a
    deny-nothing namespace cannot be completed. The open case it never
    closed was creation — `mkdir docker/` in an instance that has no
    docker/ directory, then the README's own `docker build` runs the
    planted Dockerfile on the host. Instance-root-ro refuses that with no
    rule about `docker/` at all (F22, F30, probed at the container's uid).

    The shape is FIXED (AC1) — 3 fixed entries plus one per declared repo
    (with its git seals) and one per reference. No tree walk, no directory
    listing, and in particular no seal list read out of a directory the
    agent can write: at the last revision such a list was forgeable, and a
    planted `rounds/r7` would have been mounted read-only, blessing a
    forgery as frozen history (F28).

    Nested rw-inside-ro is honoured by docker in both directions, verified
    live at uid 1000, and hardlinking out of a sealed directory fails EXDEV
    (F27, F29, F30). Every path is mounted at its IDENTICAL absolute path,
    so state.yaml paths, `gc bind` and the hook's zone computation work
    unchanged."""
    if state is None:
        state = load_state(task_dir)
    warn = warn or _default_warn
    rootp = Path(root).resolve()
    # Anchored to the RESOLVED root, with the task-relative components kept
    # UN-resolved. The writable leaves are built from this, and
    # inside_instance's invariant is `p == p.resolve()`: a full `.resolve()`
    # here normalised every component before the invariant ran, so it could
    # only ever fire on the final one — a `tasks/fake -> tasks/real` symlink
    # mounted ANOTHER task's leaves rw (review r3 S2, reproduced; F38's own
    # anti-pattern inside the function that cites it). Re-anchoring instead
    # of using the spelling as given keeps ancestors ABOVE the instance
    # normalised (macOS /var -> /private/var is ordinary and must not refuse
    # a launch, F43) while every component below root stays for the
    # invariant to judge. A symlinked task dir now refuses.
    # `relative_to` is LEXICAL, so it raises when the caller spells the root
    # differently from the task dir — the precondition is that both come
    # from the same find_root()/find_task() pair. Through those the root
    # arrives resolved and task_dir is built from it, so for every
    # production caller this re-anchor is an identity and the ValueError
    # arm is defensive depth for a direct caller that breaks the pair
    # precondition (review r4 C-a). Converted rather than left to surface
    # as a traceback out of an operator keystroke, matching every other refusal
    # in this function.
    try:
        task_dirp = rootp / Path(task_dir).relative_to(root)
    except ValueError:
        die("refusing to launch: task dir %s is not under the instance root "
            "%s as spelled. gc computes both from find_root(); a caller "
            "mixing a resolved root with an unresolved task path (or the "
            "reverse) is a bug, not a launch." % (task_dir, root))
    # The stage comes from state.yaml, FULL STOP — never from a caller.
    # It was a parameter defaulting to the state, which meant `gc launch
    # <task> build` on a task sitting at `review` produced a rw work repo
    # AND a rw mount over a CLOSED, promoted round: the mount tier ended up
    # wider than H4, which is the inversion this task exists to remove.
    # `stage` survives as an ASSERTION so a caller that disagrees with the
    # state is a loud error rather than a silent widening.
    # The one exception is a patch session on a closed task: state says
    # `closed`, the launch says `patch`, and the mode below is still
    # computed from `closed` (work_repo_mode's PATCH_STAGES arm).
    declared_stage = stage
    stage = state.get("stage")
    if declared_stage == "patch" and not stage_admits(state, "patch"):
        die("refusing to launch: %s" % stage_refusal(state, "patch"))
    if declared_stage and declared_stage not in ("patch", stage):
        die("refusing to launch: this task is at stage '%s', not '%s'. The "
            "mount set is derived from state.yaml, so launching a different "
            "stage would mount a round the task has already left. Advance or "
            "reopen the stage with a gc keystroke instead."
            % (stage, declared_stage))

    # AC10 — a declared repo or reference that CONTAINS or EQUALS the
    # instance root would re-mount the instance under its own mode. With
    # the instance entry first and dedup last-wins, that silently restored a
    # writable instance and every set-equality test still passed, because
    # the emitted set is exactly what the construction produced (F32).
    # Refuse the launch instead of trying to order our way out of it.
    # Validated AS DECLARED, before resolution. A declaration is only a
    # NAME: whoever can write a declared path's parent decides what gets
    # mounted. Checking the RESOLVED path would compare it against its own
    # resolution — true by construction, and exactly why this guard used to
    # pass a repo that had been swapped for a symlink since it was declared.
    declared = [p for p, _ in task_repos(state, resolve=False)]
    for p in declared + load_references(root, task_dir, state, resolve=False):
        # is_symlink(), not `p != p.resolve()`: the question is whether the
        # declared path ITSELF has been swapped for a link, which is the
        # reachable attack — a session that can write a declared path's
        # parent replaces the directory and the next launch mounts the
        # target instead. Full-path resolution equality would also fire on a
        # symlinked ANCESTOR, which is ordinary on macOS (/var -> /private/var)
        # and for symlinked home directories, and would refuse legitimate
        # launches. Honest limit: an ancestor swapped above a declared repo
        # is NOT caught here — that requires write access outside the
        # instance and outside every declared repo.
        if p.is_symlink():
            die("refusing to launch: declared path %s is a symlink (-> %s). A "
                "work repo or reference must be a real path, or what gets "
                "mounted is decided by whoever can write its parent. "
                "Re-declare it at its resolved location." % (p, p.resolve()))
        # Containment is asked of the RESOLVED path (inside
        # require_outside_instance), because the resolved path is what
        # gets mounted. Asking it of the declared spelling let
        # `<instance>/..` through — it is neither equal to nor a parent of
        # the root as written, and it mounted the instance's parent rw while
        # the instance itself stayed ro, so every set-equality test passed.
        # (The symlink question above is the opposite case and correctly
        # uses the declared form — two different questions, one per line.)
        # The predicate is the same one `gc new` and `gc add-reference`
        # ask at declaration time; this launch-time ask stays
        # authoritative (state.yaml is hand-editable in between).
        try:
            require_outside_instance(rootp, p)
        except ValueError as e:
            die("refusing to launch: %s" % e)

    mode = work_repo_mode(state, stage)
    # A patch session on a task declaring the shared source is refused
    # rather than mounted ro: a patch session that cannot write has
    # nothing to do.
    if stage in PATCH_STAGES:
        refusal = shared_source_refusal(root, task_dir, state)
        if refusal:
            die("refusing to launch: %s" % refusal)
    mounts = [(rootp, "ro")]
    # The two writable leaves. Held as names so they can be validated
    # DIRECTLY below — the only instance-derived sources this design has.
    leaves = [shared_dir(task_dirp)]
    if has_open_round(state):
        leaves.append(round_dir(task_dirp, stage, state["round"], state))
    for leaf in leaves:
        # Asked of the path we CONSTRUCTED, not of a filtered subset.
        # A pre-filter of "mounts under the instance" was worse than
        # nothing here: `is_under` resolves, so a leaf that is (or sits
        # under) a symlink pointing out of the instance resolves outside
        # root, fails the filter, and is dropped from the very check that
        # exists to reject it — then emitted rw. Same shape as F38 one
        # screen earlier: a validity check downstream of normalisation
        # tests the normaliser, not the input.
        if not inside_instance(rootp, leaf):
            die("refusing to launch: %s is not a real path inside the "
                "instance — some component of it is a symlink, so what "
                "would be mounted read-write is decided by whoever can "
                "write that component, not by this task's state." % leaf)
        mounts.append((leaf, "rw"))
    for repo, scope in task_repos(state):
        if mode == "rw" and scope:
            # A declared `scope` is a blast-radius control — "this task
            # writes the API directory, not the whole codebase" — and it
            # was the LAST rule still enforced only by the hook, which the
            # temp-script bypass defeats. Made physical the same way the
            # instance is: the repo mounts READ-ONLY and the declared
            # subtree mounts rw nested inside it, so the rest of the repo
            # stays readable and unwritable at the kernel. The usability
            # predicate is resolve_scope — the same one `gc new` asks —
            # and this launch-time ask stays authoritative (state.yaml is
            # hand-editable between new and launch).
            try:
                sub = resolve_scope(repo, scope)
            except ValueError as e:
                die("refusing to launch: %s" % e)
            mounts.append((repo, "ro"))
            mounts.append((sub, "rw"))
        else:
            mounts.append((repo, mode))
        # Seals go AFTER the repo entry: they are nested paths, and docker
        # applies binds in depth order regardless of argv position, so the
        # seal overlays the repo mount in every mode.
        mounts += work_repo_git_seals(repo, warn=warn)
    mounts += [(p, "ro") for p in load_references(root, task_dir, state)]

    # Dedup: docker refuses duplicate mount points outright. The instance
    # entry is re-asserted read-only AFTER dedup rather than trusted to
    # ordering — last-wins is a footgun pointing at the one mount whose
    # mode the entire boundary depends on (F32).
    out = dict(mounts)
    out[rootp] = "ro"
    return list(out.items())


# Every instance .env location: the two the launcher merges for a task,
# and by the same shape every OTHER domain's and project's, which sit in
# the same read-only instance mount and hold some other task's credentials.
ENV_MASK_GLOBS = ("domains/*/.env", "domains/*/projects/*/.env")


def env_mask_targets(root):
    """Instance .env files to MASK inside a contained session -> sorted
    list of Paths. `gc launch` bind-mounts an empty file from the
    per-launch private dir over each one, read-only, so the container
    sees a zero-byte .env at the path the hook already refuses to read
    (H8) — and where the hook does NOT run: in-container it is
    freeze-only, so H8 never fired there at all.

    The instance mounts read-only at its host path, which put every
    domain's GH_TOKEN (cleartext) and GC_AWS_PROFILE one `cat` away from
    any contained session. The launcher has parsed the two files it
    needs before the container starts, and the merged keys arrive as
    `-e KEY`; the agent never needs the file.

    This IS a glob over the instance, which container_mounts forbids for
    its entries (AC1/F28) — the difference is the failure direction. A
    forged seal list mounted a planted directory and blessed it as
    history; a planted .env here can only ADD a mask: the SOURCE is the
    launcher's own empty file, never a host path, and every TARGET must
    satisfy inside_instance, so nothing outside the instance can be
    covered. Masking more is harmless. Masking less is the only bad
    direction, and the files that matter are governance (H5 on the
    host, domains/ sealed in-container), so only the operator can place one.

    A symlinked .env REFUSES the launch rather than being skipped: the
    launcher read through the link host-side, and a skipped mask would
    leave a readable link in the container — the same posture as a
    symlinked declared repo."""
    rootp = Path(root).resolve()
    out = []
    for pattern in ENV_MASK_GLOBS:
        for p in sorted(rootp.glob(pattern)):
            if p.is_symlink() or not inside_instance(rootp, p):
                die("refusing to launch: %s is a symlink (or is reached "
                    "through one). Instance .env files are masked inside a "
                    "contained session, and a mask over a link would cover "
                    "the link, not what it points at. Replace it with a "
                    "regular file." % p)
            if p.is_file():
                out.append(p)
    return out


_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_env_file(path):
    """KEY=VALUE lines; blanks and # comments skipped; a leading `export `
    tolerated (the idiom is everywhere); matching surrounding quotes
    stripped. Malformed keys are skipped WITH A WARNING — docker's -e flag
    silently forwards nothing for an invalid name, turning a typo into a
    missing credential with no error. Missing file -> {} (same posture as
    references.yaml)."""
    out = {}
    if not path.is_file():
        return out
    for line in path.read_text().splitlines():  # host-io: .env is governance, read-blocked for agents (H8)
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not _ENV_KEY_RE.match(key):
            print("gc: warning: skipping malformed key %r in %s"
                  % (key, path), file=sys.stderr)
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def load_env_files(root, task_dir):
    """Launcher config + secrets for a task: domains/<domain>/.env overlaid
    by projects/<project>/.env (project wins). Both optional, both
    gitignored. Keys read today: GH_TOKEN, GC_AWS_PROFILE,
    GC_CONTAINER_IMAGE — docker/README.md documents them."""
    project_dir = project_dir_for_task(root, task_dir)
    domain_dir = project_dir.parent.parent
    env = {}
    for d in (domain_dir, project_dir):
        env.update(_parse_env_file(d / ".env"))
    return env


DEFAULT_AUTH_MODE = "subscription"


def launch_mode(root, override=None):
    """The auth mode for a contained session, resolved exactly as
    `bin/gc-launch` resolves it for a host session: an explicit override,
    then GC_AUTH_MODE, then `.gc/settings.json`'s "launchMode", then the
    built-in default.

    The mode is a NAME mapping to `.claude/settings.<mode>.json`, which
    carries that mode's env and model. Reading the same key the host
    launcher reads is the point — the operator sets their default once and both
    launchers agree, instead of the container growing a parallel notion of
    which account it bills.

    `.gc/` is governance: propose-only, and read-only inside the container
    under this task's mount model, so a contained session cannot change the
    mode it runs under."""
    if override:
        return override
    if os.environ.get("GC_AUTH_MODE"):
        return os.environ["GC_AUTH_MODE"]
    cfg = Path(root) / ".gc" / "settings.json"
    if cfg.is_file():
        try:
            import json
            mode = (json.loads(cfg.read_text()) or {}).get("launchMode")  # host-io: .gc/settings.json is governance
            if mode:
                return str(mode)
        except Exception:
            pass
    return DEFAULT_AUTH_MODE


def clone_home(root):
    """Where `gc new` provisions per-task clones: `.gc/settings.json`'s
    "cloneHome" as a Path, or None for the built-in placement (beside
    the source repo, `<source>-<slug>`). The same machine-local,
    git-ignored file `launch_mode` reads, for the same reason — a path
    is a fact about THIS machine's disk, not about the instance.

    `~` expands; a relative value resolves against the instance root
    (`../clones` is the natural spelling for "next to the instance").
    Unlike launch_mode this reader RAISES ValueError on an unreadable
    file or a non-string value: the key exists only to move a keystroke's
    disk write, and a setting that silently falls back to the default
    is documented-but-dead config — the class `gc new` refuses
    everywhere else. The containment question (the home must lie
    outside the instance) is the caller's — it owns the keystroke
    framing."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return None
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    val = data.get("cloneHome")
    if val is None or val == "":
        return None
    if not isinstance(val, str):
        raise ValueError("%s: \"cloneHome\" must be a path string, got %r"
                         % (cfg, val))
    home = Path(os.path.expanduser(val))
    if not home.is_absolute():
        home = Path(root) / home
    return home


def branch_prefix(root):
    """`.gc/settings.json`'s "branchPrefix" — what `gc new` puts before
    the slug in a task branch nobody named: "gc/" when unset, and "" (no
    prefix, the bare slug) is a legitimate choice. A typed `--branch` and
    a backlog item's `branch:` still win. RAISES ValueError on an
    unreadable file or a non-string value, like clone_home and for the
    same reason: a setting that silently falls back is dead config."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return "gc/"
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    val = data.get("branchPrefix")
    if val is None:
        return "gc/"
    if not isinstance(val, str):
        raise ValueError("%s: \"branchPrefix\" must be a string, got %r"
                         % (cfg, val))
    return val


# How a task's event log is kept (GC2-001, docs/event-log.md).
EVENT_LOG_STORAGE = ("local", "encrypted", "plain")


def event_log_storage(root):
    """`.gc/settings.json`'s event-log storage, as (mode, recipient).

    "eventLogStorage" is "local" (the plain files stay on this machine),
    "encrypted" (each finished launch's file is also compressed, encrypted
    to "eventLogRecipient" with `age`, and committed) or "plain" (the event
    files themselves are committed — which also needs the engine's
    .gitignore line for `events/` removed). Unset, it is "encrypted" when a
    recipient is named and "local" otherwise. The file lives under the
    instance's `.gc/`, which a contained session cannot write, so a session
    cannot add a recipient. RAISES ValueError on an unreadable file or a
    bad value, like branch_prefix; the logging path catches it, says so in
    one line and keeps the log local (criterion 13)."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return "local", None
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    recipient = data.get("eventLogRecipient")
    if recipient is not None and (
            not isinstance(recipient, str) or not recipient.strip()
            or recipient.startswith("-") or "\n" in recipient):
        raise ValueError("%s: \"eventLogRecipient\" must be one age public "
                         "key (age1…), got %r" % (cfg, recipient))
    mode = data.get("eventLogStorage")
    if mode is None:
        mode = "encrypted" if recipient else "local"
    if mode not in EVENT_LOG_STORAGE:
        raise ValueError("%s: \"eventLogStorage\" must be one of %s, got %r"
                         % (cfg, ", ".join(EVENT_LOG_STORAGE), mode))
    if mode == "encrypted" and not recipient:
        raise ValueError("%s: \"eventLogStorage\" is \"encrypted\" but no "
                         "\"eventLogRecipient\" is named" % cfg)
    return mode, (recipient.strip() if recipient else None)


# Where `gc update` looks for releases unless `.gc/settings.json` names
# another source (a fork, a mirror). https, not ssh: a stamped instance's
# operator may have no key for the public repo, and reading public tags
# needs none.
RELEASE_SOURCE_DEFAULT = "https://github.com/proletesseract/ground-control.git"


def release_source(root):
    """`.gc/settings.json`'s "releaseSource" — the git URL (or local path)
    `gc update` lists release tags from and fetches them by — or
    RELEASE_SOURCE_DEFAULT when unset. Read as a URL, never as a remote:
    the update keeps no remote and no ref for the source (GC-V01 D5).
    RAISES ValueError on an unreadable file or a non-string value, like
    clone_home and for the same reason: a setting that silently falls
    back is documented-but-dead config, and here the fallback would be a
    DIFFERENT engine."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return RELEASE_SOURCE_DEFAULT
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    val = data.get("releaseSource")
    if val is None or val == "":
        return RELEASE_SOURCE_DEFAULT
    if not isinstance(val, str) or val.startswith("-"):
        # A leading `-` would reach ls-remote/fetch as an OPTION.
        raise ValueError("%s: \"releaseSource\" must be a git URL or path, "
                         "got %r" % (cfg, val))
    return val


def agent_cli_setting(root):
    """`.gc/settings.json`'s "cli" — the per-instance agent CLI, beside
    "launchMode": an instance that should run every contained stage on
    Codex says so once here, and another stays on claude. Same
    machine-local, git-ignored file, same reason: which CLI an instance
    runs on is a fact about that instance, not about the engine.

    Returns None when unset. Raises ValueError on a non-string or unknown
    value rather than falling back — a "cli" that silently ran claude would
    be documented-but-dead config. The precedence (`gc launch --cli`, then
    GC_AGENT_CLI in the shell, then in the merged .env, then this key,
    then claude) is the launcher's (`_resolve_cli`)."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return None
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    val = data.get("cli")
    if val is None or val == "":
        return None
    if val not in AGENT_CLIS:
        raise ValueError("%s: \"cli\" must be one of %s, got %r"
                         % (cfg, ", ".join(AGENT_CLIS), val))
    return val


def usage_guard(root, cli):
    """`.gc/settings.json`'s usage guard for `cli` — "codexUsageGuard" or
    "claudeUsageGuard" (USAGE_GUARD_KEYS): the host's usage guard for that
    CLI (a hook script and its state directory), which a launch of that CLI
    mounts into the container so the host's guard sees a contained session
    and can stop it as it does a host one (oob44) — on either CLI a
    cooperative stop the session could get around. Machine-local
    for the reason "cloneHome" is: both values are paths on THIS machine.

        "codexUsageGuard": {"script": "~/.codex/hooks/usage-guard.py",
                            "home": "~/.codex/usage-guard"}
        "claudeUsageGuard": {"script": "~/.claude/hooks/usage-guard.py",
                             "home": "~/.claude/usage-guard"}

    Returns (script, home) as Paths (`~` expanded), or None when unset.
    Raises ValueError on an unreadable file, a malformed value, a script
    that is not a file or a home that is not a directory: a guard that is
    configured but silently not mounted is the failure this key exists
    to prevent."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return None
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    key = USAGE_GUARD_KEYS[cli]
    val = data.get(key)
    if val is None:
        return None
    if (not isinstance(val, dict) or set(val) != {"script", "home"}
            or not all(isinstance(v, str) and v for v in val.values())):
        raise ValueError("%s: \"%s\" must be {\"script\": <path>, "
                         "\"home\": <path>}, got %r" % (cfg, key, val))
    script = Path(os.path.expanduser(val["script"]))
    home = Path(os.path.expanduser(val["home"]))
    if not script.is_absolute() or not script.is_file():
        raise ValueError("%s: \"%s\" script %s is not a file "
                         "(an absolute path, or ~/...)" % (cfg, key, script))
    if not home.is_absolute() or not home.is_dir():
        raise ValueError("%s: \"%s\" home %s is not a directory "
                         "(an absolute path, or ~/...)" % (cfg, key, home))
    return script, home


def codex_write_gate(root):
    """`.gc/settings.json`'s "codexWriteGate" — the host's write gate, a
    Claude Code PreToolUse hook script that answers "ask" for a command
    needing the operator's approval (say, a gate that asks before every
    write to a production org). A Codex launch mounts it into the container, where the image's
    managed hook runs it behind claude-hook-shim and the "ask" becomes
    Codex's own approval prompt (oob47). Machine-local, like
    "codexUsageGuard".

        "codexWriteGate": "~/.codex/hooks/write-gate.py"

    Returns the script as a Path with `~` expanded and symlinks resolved —
    a plugin's stable path is a symlink into a versioned cache, and the
    bind mount carries the file it points at now, so a version bump
    reaches the next launch. None when unset. Raises ValueError on an
    unreadable file, a non-string value or a script that is not a file: a
    gate that is configured but silently not mounted would let every write
    through unprompted."""
    cfg = Path(root) / ".gc" / "settings.json"
    if not cfg.is_file():
        return None
    try:
        import json
        data = json.loads(cfg.read_text()) or {}  # host-io: .gc/settings.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s)" % (cfg, e))
    val = data.get("codexWriteGate")
    if val is None:
        return None
    if not isinstance(val, str) or not val:
        raise ValueError("%s: \"codexWriteGate\" must be a path string, got %r"
                         % (cfg, val))
    script = Path(os.path.expanduser(val))
    if not script.is_absolute() or not script.is_file():
        raise ValueError("%s: \"codexWriteGate\" script %s is not a file "
                         "(an absolute path, or ~/...)" % (cfg, script))
    return script.resolve()


def mode_settings_file(root, mode):
    """`.claude/settings.<mode>.json`, or None. These are machine-local and
    git-ignored; the repo ships `.example` templates. The instance is
    mounted read-only, so the file is already visible in the container at
    its own path — it needs no mount of its own."""
    p = Path(root) / ".claude" / ("settings.%s.json" % mode)
    return p if p.is_file() else None


def _mode_data(root, mode):
    """The mode file parsed, or None when the mode has no file — the ONE
    reader behind every question asked of it (provider, gateway, credential
    keys, per-stage config). A file that exists but is not a JSON object, or
    whose `env` is not an object, raises ValueError naming it: each reader
    used to fall back on its own, silently, so a stray comma launched with
    the gateway, the credential keys and the per-stage config all dropped,
    and the only signal was claude rejecting the same file in-container."""
    f = mode_settings_file(root, mode)
    if f is None:
        return None
    try:
        import json
        data = json.loads(f.read_text())  # host-io: .claude/settings.<mode>.json is governance
    except Exception as e:
        raise ValueError("%s is not readable JSON (%s) — every key in it is "
                         "dead until it is fixed" % (f, e))
    if not isinstance(data, dict) or not isinstance(data.get("env") or {},
                                                    dict):
        raise ValueError("%s must be a JSON object, and its \"env\" an "
                         "object" % f)
    return data


def mode_uses_bedrock(root, mode):
    """True when the mode's settings declare Bedrock.

    Asked of the mode FILE rather than assumed from the mode's name: the
    name is arbitrary (an operator can add as many as they like), and what decides
    the provider is the `env` block. A mode with no Bedrock switch falls
    back to the subscription OAuth account, which is the whole point of
    having modes. Raises ValueError on an unreadable file (`_mode_data`)."""
    data = _mode_data(root, mode)
    if data is None:
        # A file-less mode is Bedrock only under that name. Was `== the
        # default`, which silently re-meant itself when the default moved
        # from bedrock to subscription (setup-single-path).
        return mode == "bedrock"
    env = data.get("env") or {}
    return str(env.get("CLAUDE_CODE_USE_BEDROCK", "")).strip() not in ("", "0", "false")


def mode_declares_gateway(root, mode):
    """True when the mode's settings env declares ANTHROPIC_BASE_URL — an
    Anthropic-compatible API gateway (a company's own proxy, say).

    Same shape as mode_uses_bedrock: asked of the mode FILE, not the name,
    because the env block is what decides the provider. A gateway credential
    is an API key, so it must travel as ANTHROPIC_API_KEY, not
    CLAUDE_CODE_OAUTH_TOKEN — that is the reason to distinguish it from a
    subscription mode. A non-Bedrock mode with no base URL stays a
    subscription mode. Raises ValueError on an unreadable file."""
    data = _mode_data(root, mode)
    if data is None:
        return False
    env = data.get("env") or {}
    return bool(str(env.get("ANTHROPIC_BASE_URL", "")).strip())


def mode_uses_api_key(root, mode):
    """True when the mode file sets Claude Code's "apiKeyHelper": the
    session bills an API key (direct API), not the subscription — the third
    non-subscription shape beside Bedrock and a gateway. Asked of the FILE,
    like the two above. Raises ValueError on an unreadable file."""
    data = _mode_data(root, mode)
    return bool(data and str(data.get("apiKeyHelper") or "").strip())


# Ambient auth variables that must NEVER leak from the operator's shell into a
# container: they decide the provider and therefore the BILLING.
# `bin/gc-launch` unsets exactly these before applying a mode, because
# ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL force metered API billing and would
# silently override a subscription login, and a CLAUDE_CODE_USE_BEDROCK
# exported in ~/.zshrc would point a subscription session at Bedrock. The
# container launcher had no equivalent and forwarded two of them
# unconditionally.
# ANTHROPIC_AUTH_TOKEN joined for the same reason: the CLI
# sends it as a Bearer header, so an env-file or shell copy rode every mode,
# a subscription session included — only a Bearer gateway mode re-adds it.
AMBIENT_AUTH_VARS = ("CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE", "AWS_REGION",
                     "AWS_DEFAULT_PROFILE", "ANTHROPIC_API_KEY",
                     "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")


def mode_credential_keys(root, mode):
    """The mode file's gc-only credential keys, as (token_helper,
    auth_header). Both are optional and machine-local, like
    `awsAuthRefresh`:

    - "gcTokenHelper": a HOST command that prints this mode's credential.
      It replaces the domain .env's literal/helper for this mode only, so
      a domain can hold a subscription token AND a gateway key. It is a
      command, never the secret: the mode file is readable in-container,
      the .env files are masked.
    - "gcAuthHeader": "x-api-key" (default) forwards a gateway credential
      as ANTHROPIC_API_KEY; "bearer" forwards it as ANTHROPIC_AUTH_TOKEN,
      for gateways that only accept `Authorization: Bearer` (vLLM
      --api-key, F37).

    Raises ValueError on a wrong-typed or unknown value — a credential
    key that silently falls back is documented-but-dead config — and on an
    unreadable file."""
    data = _mode_data(root, mode)
    if data is None:
        return None, "x-api-key"
    f = mode_settings_file(root, mode)
    helper = data.get("gcTokenHelper")
    if helper is not None and (not isinstance(helper, str)
                               or not helper.strip()):
        raise ValueError("%s: \"gcTokenHelper\" must be a non-empty command "
                         "string, got %r" % (f, helper))
    header = data.get("gcAuthHeader", "x-api-key")
    if header not in ("x-api-key", "bearer"):
        raise ValueError("%s: \"gcAuthHeader\" must be \"x-api-key\" or "
                         "\"bearer\", got %r" % (f, header))
    return helper or None, header


# The fields a mode file's "gcAgents" may override on a roster role. The
# role's `prompt` and `description` always come from its shipped file.
AGENT_OVERRIDE_FIELDS = ("model", "effort", "tools")
# What `roster_roles` carries into an inline definition. Any other
# frontmatter key refuses: the inline copy OUTRANKS the file (F2), so a key
# this reader dropped would run the role differently from its file. `color`
# is cosmetic (claude's own /agents generator writes it) and is dropped.
_ROLE_FILE_KEYS = ("name", "description", "model", "effort", "tools")
_ROLE_FILE_COSMETIC = ("color",)
_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def _agent_field_ok(name, val):
    """Whether claude accepts VAL for inline agent field NAME (F2). A bad
    value is fatal to the whole session at claude startup (F6), so the
    launcher asks first: a dry run must refuse what the real launch would."""
    if name == "model":
        return isinstance(val, str) and bool(val.strip())
    if name == "effort":
        return val in _EFFORT_LEVELS or type(val) is int
    return isinstance(val, list) and all(isinstance(t, str) and t.strip()
                                         for t in val)


def roster_roles(root):
    """{name: definition} for every `.claude/agents/*.md`, in the shape
    `claude --agents` takes: the body is the `prompt`; frontmatter
    `description`, `model` and `effort` carry over; the `tools` comma list
    becomes an array. Raises ValueError on a file it cannot carry whole."""
    roles = {}
    for p in sorted((Path(root) / ".claude" / "agents").glob("*.md")):
        text = p.read_text()  # host-io: .claude/agents/ role files are governance
        meta = _frontmatter_mapping(text, str(p))
        extra = sorted(set(meta) - set(_ROLE_FILE_KEYS)
                       - set(_ROLE_FILE_COSMETIC))
        if extra:
            raise ValueError("%s: frontmatter key(s) %s cannot be carried into "
                             "an inline --agents definition (only %s)"
                             % (p, ", ".join(extra), ", ".join(_ROLE_FILE_KEYS)))
        name = meta.get("name")
        if not (isinstance(name, str) and name.strip()
                and meta.get("description")):
            raise ValueError("%s: a role file needs a name and a description"
                             % p)
        if name in roles:
            raise ValueError("%s: role %r is already defined by another file "
                             "in .claude/agents/" % (p, name))
        d = {"description": str(meta["description"]),
             "prompt": split_frontmatter(text)[1].strip()}
        tools = meta.get("tools")
        if isinstance(tools, str):
            tools = [t.strip() for t in tools.split(",") if t.strip()]
        if tools is not None:
            d["tools"] = tools
        for k in ("model", "effort"):
            if meta.get(k) is not None:
                d[k] = meta[k]
        # The file's own values are inlined too once any override applies.
        for k in AGENT_OVERRIDE_FIELDS:
            if k in d and not _agent_field_ok(k, d[k]):
                raise ValueError("%s: %s %r is not a value claude accepts in "
                                 "an inline --agents definition" % (p, k, d[k]))
        roles[name] = d
    return roles


def _check_agent_overrides(f, path, overrides, roles):
    """Refuse a "gcAgents" map this launcher would not honour whole. `path`
    is the key path to the map inside mode file `f`, for the message."""
    if not isinstance(overrides, dict):
        raise ValueError("%s: \"%s\" must be an object of role -> overrides, "
                         "got %r" % (f, path, overrides))
    for role, fields in overrides.items():
        key = "%s: \"%s.%s" % (f, path, role)   # closing quote per message
        if role not in roles:
            raise ValueError("%s\" names no role file in .claude/agents/ "
                             "(roles: %s)" % (key, ", ".join(sorted(roles))))
        if not isinstance(fields, dict):
            raise ValueError("%s\" must be an object, got %r" % (key, fields))
        for name, val in fields.items():
            if name not in AGENT_OVERRIDE_FIELDS:
                raise ValueError("%s.%s\" is not overridable — only %s are; "
                                 "prompt and description come from the role "
                                 "file" % (key, name,
                                           ", ".join(AGENT_OVERRIDE_FIELDS)))
            if not _agent_field_ok(name, val):
                raise ValueError("%s.%s\": %r is not a valid %s"
                                 % (key, name, val, name))


def mode_launch_config(root, mode, stage, forwarded_env=None):
    """(settings, agents, model) for a launch of `stage` under `mode`, from
    the mode file's optional "gcStages" and "gcAgents" keys.

    - settings: the document to pass as `--settings` when the mode file has
      a "gcStages.<stage>" entry — the mode file with the entry merged over
      its top level (shallow, except `env`, which merges key-wise) and both
      gc-keys dropped. None means pass the mode file itself, as before.
    - agents: the `--agents` object — every role file's definition with the
      mode-level, then stage-level, "gcAgents" overrides applied — or None
      when no override applies to this stage. None means no flag.
    - model: the orchestrator model this launch runs on short of a
      passthrough `--model` (the caller's), in claude's measured order
      (F8): the settings' own env ANTHROPIC_MODEL, then the one in
      `forwarded_env` (the .env the launcher forwards), then the settings'
      `model`. None when nothing sets one.

    The whole config is validated on every launch, not just this stage's
    slice, so a typo under another stage refuses now rather than on the day
    that stage launches. Raises ValueError on dead config (house rule:
    refused, never ignored)."""
    data = _mode_data(root, mode)
    if data is None:
        return None, None, None
    f = mode_settings_file(root, mode)
    stages = data.get("gcStages", {})
    if not isinstance(stages, dict):
        raise ValueError("%s: \"gcStages\" must be an object of stage -> "
                         "settings, got %r" % (f, stages))
    for name, entry in stages.items():
        key = "%s: \"gcStages.%s\"" % (f, name)
        if name not in ALL_STAGES:
            raise ValueError("%s is not a stage (stages: %s)"
                             % (key, ", ".join(ALL_STAGES)))
        if not isinstance(entry, dict):
            raise ValueError("%s must be an object of settings, got %r"
                             % (key, entry))
        gc_keys = sorted(k for k in entry if k.startswith("gc")
                         and k != "gcAgents")
        if gc_keys:
            raise ValueError("%s sets %s — only gcAgents is per stage; the "
                             "other gc-keys are mode-wide"
                             % (key, ", ".join(gc_keys)))
        env = entry.get("env", {})
        if not isinstance(env, dict):
            raise ValueError("%s: \"env\" must be an object, got %r"
                             % (key, env))
        # The provider and its credential are decided per MODE: the launcher
        # forwards one credential, chosen from the mode file's own env. A
        # stage that re-pointed the provider would get the wrong one.
        provider = sorted(set(env) & set(AMBIENT_AUTH_VARS))
        if provider:
            raise ValueError("%s: \"env\" sets %s — the provider is decided "
                             "per mode; use a separate mode file"
                             % (key, ", ".join(provider)))
    mode_agents = data.get("gcAgents")
    stage_agents = {s: e["gcAgents"] for s, e in stages.items()
                    if "gcAgents" in e}
    roles = {}
    if "gcAgents" in data or stage_agents:
        roles = roster_roles(root)
        if "gcAgents" in data:
            _check_agent_overrides(f, "gcAgents", mode_agents, roles)
        for s, m in stage_agents.items():
            _check_agent_overrides(f, "gcStages.%s.gcAgents" % s, m, roles)

    entry = stages.get(stage)
    settings = None
    if entry is not None:
        settings = {k: v for k, v in data.items()
                    if k not in ("gcStages", "gcAgents")}
        for k, v in entry.items():
            if k == "env":
                base = settings.get("env")
                settings["env"] = dict(base if isinstance(base, dict) else {},
                                       **v)
            elif k != "gcAgents":
                settings[k] = v
    layers = [mode_agents or {}, stage_agents.get(stage) or {}]
    agents = None
    if any(fields for layer in layers for fields in layer.values()):
        agents = {}
        for name, d in roles.items():
            d = dict(d)
            for layer in layers:
                d.update(layer.get(name) or {})
            agents[name] = d
    doc = data if settings is None else settings
    env = doc.get("env") if isinstance(doc.get("env"), dict) else {}
    for model in (env.get("ANTHROPIC_MODEL"),
                  (forwarded_env or {}).get("ANTHROPIC_MODEL"),
                  doc.get("model")):
        if isinstance(model, str) and model.strip():
            return settings, agents, model
    return settings, agents, None


def write_launch_settings(root, mode, stage, settings):
    """Write a (mode, stage) merged settings document and return its path,
    `.gc/launch-settings/<mode>.<stage>.json`. One deterministic name,
    overwritten every launch: the same inputs give the same bytes, so
    concurrent launches cannot disagree and nothing accumulates. Under
    `.gc/`, so git-ignored and read-only in-container."""
    import json
    p = Path(root) / ".gc" / "launch-settings" / ("%s.%s.json" % (mode, stage))
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(p, json.dumps(settings, indent=2) + "\n")
    return p


# ------------------------------------------------------------- codex ----
# A contained session can run Codex CLI instead of Claude Code
# (`gc launch --cli codex`, or GC_AGENT_CLI=codex in the .env / shell).
# Codex reads TOML, has no `--settings`, `--agents`, `--session-id` or
# `--name`, loads profiles only from CODEX_HOME, and `codex exec fork` (the
# witness) takes no profile at all — so the mode file is a Codex-native
# TOML twin of `.claude/settings.<mode>.json`, and the launcher writes ONE
# merged (mode, stage) document that is bind-mounted read-only at
# `$CODEX_HOME/config.toml` in the container: every codex in there — the
# TUI and a witness fork alike — reads the same provider, model and
# roster without a flag. Measured on codex-cli 0.163.0 (oob41).

AGENT_CLIS = ("claude", "codex")
# Where the generated Codex config is mounted: the volume holds
# $CODEX_HOME (auth state, rollouts); the config file is a read-only bind
# nested under it, which docker supports (nested mounts sort by target).
CODEX_HOME_IN_CONTAINER = "/home/node/.codex"
CODEX_CONFIG_VOLUME = "gc-codex-config"
# The Claude path's config dir: the whole of /home/node/.claude, transcripts
# included, is this one named volume.
CLAUDE_HOME_IN_CONTAINER = "/home/node/.claude"
CLAUDE_CONFIG_VOLUME = "gc-claude-config"
# Every launched container is named this prefix + its launch id (the id
# its event log is filed under), so remote/ can find a session's terminal
# from its events file.
CONTAINER_PREFIX = "gc-"
# Each CLI's config volume — the one its sessions' transcripts live in.
CONFIG_VOLUMES = {"claude": CLAUDE_CONFIG_VOLUME, "codex": CODEX_CONFIG_VOLUME}
# Where the SessionStart hook reports the thread id (docker/gc-codex-session):
# Codex has no --session-id, so the launcher binds AFTER start from this slot.
CODEX_SESSION_SLOT = "/run/gc-session"
# The host's usage guard (`.gc/settings.json` "codexUsageGuard", oob44;
# "claudeUsageGuard"). The script mounts read-only at
# USAGE_GUARD_SCRIPT, where docker/gc-usage-guard looks for it; the image's
# managed hooks run that for Codex, the instance's .claude/settings.json
# for Claude. The state of every container on a volume lives in
# <home>/env/<volume>/, one directory per config volume, because the
# containers sharing a volume share its transcripts and (one VM kernel) a
# working flock, while a host <-> container flock over Docker Desktop's
# file sharing does not hold.
# The image label says the image carries the Codex managed hooks (a
# pre-oob44 image would run the session silently unguarded). The Claude
# hooks ride the instance, so they need no label.
USAGE_GUARD_KEYS = {"claude": "claudeUsageGuard", "codex": "codexUsageGuard"}
USAGE_GUARD_IN_CONTAINER = "/opt/usage-guard"
USAGE_GUARD_SCRIPT = USAGE_GUARD_IN_CONTAINER + "/usage-guard.py"
USAGE_GUARD_HOME = USAGE_GUARD_IN_CONTAINER + "/home"
USAGE_GUARD_LABEL = "gc.codex-usage-guard"

def usage_guard_env_dir(home, volume):
    """The host directory the guard state of `volume`'s containers lives in."""
    return Path(home) / "env" / volume


# The host's write gate (`.gc/settings.json` "codexWriteGate", oob47): the
# script mounts read-only at WRITE_GATE_SCRIPT, where docker/gc-write-gate
# looks for it. The label says the image carries that hook, hook-ask and
# the prompt rule; without them a gated session's writes run unprompted.
WRITE_GATE_SCRIPT = "/opt/gc-write-gate/gate.py"
WRITE_GATE_LABEL = "gc.codex-write-gate"

# A contained Codex session's approval policy, unless the mode file sets
# one: execpolicy `prompt` rules reach the operator at the TUI (the write gate's
# hook-ask rule, docker/requirements.toml), and every other approval is
# rejected unasked, as under "never". Under danger-full-access an unmatched
# command still runs unprompted and a dangerous-command prompt is still
# rejected (codex 0.163 exec_policy.rs: render_decision_for_unmatched_command,
# prompt_is_rejected_by_policy). Sub-agents inherit it.
CODEX_CONTAINER_APPROVAL = {"granular": {
    "sandbox_approval": False, "rules": True, "skill_approval": False,
    "request_permissions": False, "mcp_elicitations": False}}


# Codex reasoning efforts (claude's `max` has no Codex spelling).
CODEX_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
# The project-doc budget the launcher sets unless the mode file does:
# Codex's own default (32768) truncates CLAUDE.md, the constitution.
CODEX_PROJECT_DOC_MAX_BYTES = 262144
# Per-role fields a mode file's [gc.agents.<role>] / [gc.stages.<s>.agents.<role>]
# may override. The role's instructions and description come from its file.
CODEX_AGENT_FIELDS = ("model", "model_reasoning_effort")
# Top-level keys the LAUNCHER owns in the generated config, or that have no
# meaning in a file Codex only ever sees mounted (a profile cannot be
# selected, hooks are the image's managed policy, roles come from the
# roster). Set in a mode file they would be silently dead or would fight
# the launcher, so they refuse by name.
_CODEX_RESERVED_TOP = ("projects", "hooks", "profile", "profiles", "gc")
# A stage entry may not re-point the provider: the credential is resolved
# per MODE (the Claude-side rule, mirrored).
_CODEX_PROVIDER_KEYS = ("model_provider", "model_providers")
_CODEX_GC_KEYS = ("auth", "token_helper", "models", "agents", "stages")
# How a Codex session authenticates — `[gc] auth` in the mode file (oob42):
# - "api_key" (the default when absent): a gateway reached with an API key.
#   The mode file names `model_provider` + `[model_providers.X] env_key`,
#   the launcher resolves the key host-side (token helper) and forwards it
#   under env_key. The gateway shape.
# - "chatgpt": Codex's own ChatGPT login. No provider block, no helper,
#   nothing forwarded: the credential is `$CODEX_HOME/auth.json` in the
#   gc-codex-config volume, seeded once by `gc codex-login` and refreshed
#   by Codex itself. The generated config pins `forced_login_method` so a
#   stray API key in the environment cannot flip the account.
CODEX_AUTH_KINDS = ("api_key", "chatgpt")
CODEX_AUTH_FILE = "auth.json"
# Claude tools whose presence makes a role a WRITER; a role without any of
# them gets a read-only instruction, since Codex sub-agents inherit the
# parent's sandbox and `tools:` cannot be enforced there.
_CODEX_WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")
CODEX_READ_ONLY_NOTE = (
    "Harness note (Codex): this role is READ-ONLY by contract. Do not "
    "create, edit, move or delete files and do not run commands that "
    "change repository or org state; report instead.")


def codex_mode_file(root, mode):
    """`.codex/<mode>.config.toml`, or None. Machine-local and git-ignored
    like the Claude mode file; the repo ships `.example` templates. Named
    the way Codex names a profile file because that is what it is: the
    base of the document the launcher mounts as the session's config."""
    p = Path(root) / ".codex" / ("%s.config.toml" % mode)
    return p if p.is_file() else None


def _codex_mode_data(root, mode):
    """The Codex mode file parsed, or None when the mode has none. Raises
    ValueError on a file that is not a TOML table — one reader behind every
    question, as `_mode_data` is for the Claude file."""
    f = codex_mode_file(root, mode)
    if f is None:
        return None
    import tomllib
    try:
        with open(f, "rb") as fh:  # host-io: .codex/<mode>.config.toml is governance
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as e:
        raise ValueError("%s is not readable TOML (%s) — every key in it is "
                         "dead until it is fixed" % (f, e))
    if not isinstance(data, dict):
        raise ValueError("%s must be a TOML table" % f)
    return data


def _codex_role_model(f, role, value, aliases):
    """Resolve a roster role's `model` for Codex: a `[gc.models]` alias, or
    a literal provider id (contains a dot or slash, or is already one of
    the alias table's values). Anything else is an alias the mode file
    does not know — refused, never passed through to a dead session."""
    if value in aliases:
        return aliases[value]
    if value in aliases.values() or "." in value or "/" in value:
        return value
    raise ValueError("%s: role '%s' names model %r, which has no "
                     "[gc.models] entry (aliases: %s). Add one, or set "
                     "[gc.agents.%s] model to a provider id."
                     % (f, role, value, ", ".join(sorted(aliases)) or "none",
                        role))


def _codex_check_role_overrides(f, path, overrides, roles):
    if not isinstance(overrides, dict):
        raise ValueError("%s: [%s] must be a table of role -> overrides, "
                         "got %r" % (f, path, overrides))
    for role, fields in overrides.items():
        key = "%s: [%s.%s]" % (f, path, role)
        if role not in roles:
            raise ValueError("%s names no role file in .claude/agents/ "
                             "(roles: %s)" % (key, ", ".join(sorted(roles))))
        if not isinstance(fields, dict):
            raise ValueError("%s must be a table, got %r" % (key, fields))
        for name, val in fields.items():
            if name not in CODEX_AGENT_FIELDS:
                raise ValueError("%s: %s is not overridable — only %s are; "
                                 "instructions and description come from "
                                 "the role file"
                                 % (key, name, ", ".join(CODEX_AGENT_FIELDS)))
            if name == "model_reasoning_effort" and val not in CODEX_EFFORTS:
                raise ValueError("%s: %r is not a Codex reasoning effort (%s)"
                                 % (key, val, ", ".join(CODEX_EFFORTS)))
            if name == "model" and not (isinstance(val, str) and val.strip()):
                raise ValueError("%s: model must be a non-empty string"
                                 % key)


def codex_launch_config(root, mode, stage):
    """(config, agents, model, token_helper, env_key, auth) for a Codex
    launch of `stage` under `mode`, or None when the mode has no Codex file.

    - config: the document to mount as `$CODEX_HOME/config.toml` — the
      mode file's top level with `[gc.stages.<stage>]` merged over it
      (shallow, like gcStages), the `gc` table dropped, the launcher's
      own keys added: the instance root trusted (so `.agents/skills/`
      and CLAUDE.md load), sandbox and approval pinned to what a
      container needs unless the mode file says otherwise, update checks
      off, and one `[agents.<role>]` registration per roster role.
    - agents: {role: TOML layer} — every `.claude/agents/*.md` carried
      whole (description, instructions, model via `[gc.models]`, effort),
      with the mode-level then stage-level `agents` overrides applied.
      Registered by `config_file`, so no `.codex/agents/` is needed.
    - model: the model this stage runs on (the binding records it; the
      witness pin reads it back).
    - token_helper: `[gc] token_helper`, the host command that prints this
      mode's credential, or None (the .env's GC_TOKEN_HELPER then applies).
      Always None for the "chatgpt" kind.
    - env_key: the provider's `env_key` — the ONE variable the credential
      enters the container under. None for the "chatgpt" kind: nothing is
      forwarded.
    - auth: the credential kind, one of CODEX_AUTH_KINDS (`[gc] auth`,
      "api_key" when absent).

    Validated whole on every launch (a typo under another stage refuses
    now). Raises ValueError on dead config, naming the key."""
    data = _codex_mode_data(root, mode)
    if data is None:
        return None
    f = codex_mode_file(root, mode)
    for key in _CODEX_RESERVED_TOP:
        if key in data and key != "gc":
            raise ValueError("%s sets %r, which the launcher owns in the "
                             "generated config (trust, hooks, roles) or which "
                             "a mounted config cannot use (profiles). Remove "
                             "it." % (f, key))
    gc = data.get("gc", {})
    if not isinstance(gc, dict):
        raise ValueError("%s: [gc] must be a table" % f)
    extra = sorted(set(gc) - set(_CODEX_GC_KEYS))
    if extra:
        raise ValueError("%s: [gc] key(s) %s are not known (known: %s)"
                         % (f, ", ".join(extra), ", ".join(_CODEX_GC_KEYS)))
    auth = gc.get("auth", "api_key")
    if auth not in CODEX_AUTH_KINDS:
        raise ValueError("%s: [gc] auth must be one of %s, got %r"
                         % (f, ", ".join(CODEX_AUTH_KINDS), auth))
    helper = gc.get("token_helper")
    if helper is not None and (not isinstance(helper, str)
                               or not helper.strip()):
        raise ValueError("%s: [gc] token_helper must be a non-empty command "
                         "string, got %r" % (f, helper))
    if auth == "chatgpt":
        # The login kind: Codex's built-in OpenAI provider, authenticated by
        # the ChatGPT login in $CODEX_HOME/auth.json (the volume). A
        # provider block or a token helper would be dead config — refused,
        # never ignored.
        bad = [k for k in _CODEX_PROVIDER_KEYS if k in data]
        if bad:
            raise ValueError("%s sets %s under [gc] auth = \"chatgpt\": the "
                             "ChatGPT login only reaches Codex's built-in "
                             "OpenAI provider, so a provider block is dead "
                             "config. Remove it — or drop the auth line for "
                             "a gateway mode." % (f, ", ".join(bad)))
        if helper is not None:
            raise ValueError("%s: [gc] token_helper would never run under "
                             "auth = \"chatgpt\" — the credential is the "
                             "login in $CODEX_HOME/%s, and nothing is "
                             "forwarded. Remove it." % (f, CODEX_AUTH_FILE))
        env_key = None
    else:
        provider = data.get("model_provider")
        if not (isinstance(provider, str) and provider.strip()):
            raise ValueError("%s must set model_provider (a gateway reached "
                             "with an API key under its env_key) or declare "
                             "the ChatGPT login with [gc] auth = \"chatgpt\": "
                             "the container has no login of its own, so one "
                             "of the two is the only way in" % f)
        providers = data.get("model_providers")
        block = providers.get(provider) if isinstance(providers, dict) else None
        if not isinstance(block, dict):
            raise ValueError("%s: model_provider %r has no [model_providers.%s] "
                             "table" % (f, provider, provider))
        if "auth" in block:
            raise ValueError("%s: [model_providers.%s.auth] runs a HOST command "
                             "(vulcan) that does not exist in the container. Use "
                             "env_key instead — the launcher forwards the mode's "
                             "credential under that name." % (f, provider))
        env_key = block.get("env_key")
        if not (isinstance(env_key, str) and env_key.strip()):
            raise ValueError("%s: [model_providers.%s] must set env_key — the "
                             "variable the launcher forwards the credential "
                             "under" % (f, provider))
    model = data.get("model")
    if not (isinstance(model, str) and model.strip()):
        raise ValueError("%s must set model: the binding records what the "
                         "session ran on, and the witness pin reads it back"
                         % f)
    aliases = gc.get("models", {})
    if not isinstance(aliases, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in aliases.items()):
        raise ValueError("%s: [gc.models] must map alias -> provider model "
                         "id strings" % f)
    stages = gc.get("stages", {})
    if not isinstance(stages, dict):
        raise ValueError("%s: [gc.stages] must be a table of stage -> "
                         "overrides, got %r" % (f, stages))
    for name, entry in stages.items():
        key = "%s: [gc.stages.%s]" % (f, name)
        if name not in ALL_STAGES:
            raise ValueError("%s is not a stage (stages: %s)"
                             % (key, ", ".join(ALL_STAGES)))
        if not isinstance(entry, dict):
            raise ValueError("%s must be a table of settings, got %r"
                             % (key, entry))
        bad = sorted(set(entry) & set(_CODEX_PROVIDER_KEYS + _CODEX_RESERVED_TOP))
        if bad:
            raise ValueError("%s sets %s — the provider is decided per mode "
                             "(use a separate mode file), and the rest the "
                             "launcher owns" % (key, ", ".join(bad)))
        if "model_reasoning_effort" in entry \
                and entry["model_reasoning_effort"] not in CODEX_EFFORTS:
            raise ValueError("%s: %r is not a Codex reasoning effort (%s)"
                             % (key, entry["model_reasoning_effort"],
                                ", ".join(CODEX_EFFORTS)))
    if "model_reasoning_effort" in data \
            and data["model_reasoning_effort"] not in CODEX_EFFORTS:
        raise ValueError("%s: model_reasoning_effort %r is not a Codex "
                         "reasoning effort (%s)"
                         % (f, data["model_reasoning_effort"],
                            ", ".join(CODEX_EFFORTS)))

    roles = roster_roles(root)
    mode_agents = gc.get("agents")
    if mode_agents is not None:
        _codex_check_role_overrides(f, "gc.agents", mode_agents, roles)
    stage_agents = {s: e["agents"] for s, e in stages.items() if "agents" in e}
    for s, m in stage_agents.items():
        _codex_check_role_overrides(f, "gc.stages.%s.agents" % s, m, roles)

    # The roster, carried whole into Codex agent layers.
    agents = {}
    layers = [mode_agents or {}, stage_agents.get(stage) or {}]
    for name, d in roles.items():
        layer = {"name": name, "description": d["description"]}
        if d.get("model") is not None:
            layer["model"] = _codex_role_model(f, name, str(d["model"]),
                                               aliases)
        effort = d.get("effort")
        if effort is not None:
            if effort not in CODEX_EFFORTS:
                raise ValueError("%s: role '%s' has effort %r, which Codex "
                                 "does not spell (%s) — override it in "
                                 "[gc.agents.%s] model_reasoning_effort"
                                 % (f, name, effort, ", ".join(CODEX_EFFORTS),
                                    name))
            layer["model_reasoning_effort"] = effort
        for ov in layers:
            for k, v in (ov.get(name) or {}).items():
                layer[k] = (_codex_role_model(f, name, v, aliases)
                            if k == "model" else v)
        instructions = d["prompt"]
        tools = d.get("tools")
        if tools is not None and not any(t in _CODEX_WRITE_TOOLS
                                         for t in tools):
            instructions += "\n\n" + CODEX_READ_ONLY_NOTE
        layer["developer_instructions"] = instructions
        agents[name] = layer

    # The merged document. Shallow over the top level, like gcStages.
    config = {k: v for k, v in data.items() if k != "gc"}
    for k, v in (stages.get(stage) or {}).items():
        if k != "agents":
            config[k] = v
    # What a container needs and the mode file may still override: the
    # Linux sandbox (bwrap) cannot create namespaces inside docker, so the
    # mounts are the wall — the same posture as the image's managed
    # `defaultMode: auto` for Claude — and the only approval the operator answers
    # is a prompt rule's (CODEX_CONTAINER_APPROVAL). Updates arrive as image
    # rebuilds, never from inside (the npm prefix is root-owned).
    config.setdefault("approval_policy", copy.deepcopy(CODEX_CONTAINER_APPROVAL))
    config.setdefault("sandbox_mode", "danger-full-access")
    config.setdefault("project_doc_fallback_filenames", ["CLAUDE.md"])
    # Codex caps the project-doc chain at 32768 bytes by default and
    # TRUNCATES silently past it; the constitution alone is ~48k. Measured
    # on an instance's first Codex launch (agents_md "exceeds remaining budget").
    config.setdefault("project_doc_max_bytes", CODEX_PROJECT_DOC_MAX_BYTES)
    config["check_for_update_on_startup"] = False
    if auth == "chatgpt":
        # Pin the login kind: an OPENAI_API_KEY that reached the container
        # (a .env key, say) must not switch the session to metered API
        # billing. The mode file may still say otherwise.
        config.setdefault("forced_login_method", "chatgpt")
    catalog = config.get("model_catalog_json")
    if isinstance(catalog, str) and catalog and not os.path.isabs(catalog):
        # Relative to the instance root, which is mounted at its own path.
        config["model_catalog_json"] = str(Path(root) / catalog)
    config["projects"] = {str(root): {"trust_level": "trusted"}}
    agents_table = config.get("agents")
    if not isinstance(agents_table, dict):
        agents_table = {}
    agents_table = {k: v for k, v in agents_table.items()
                    if not isinstance(v, dict)}
    agents_dir = codex_launch_agents_dir(root, mode, stage)
    for name, layer in agents.items():
        agents_table[name] = {"description": layer["description"],
                              "config_file": str(agents_dir / ("%s.toml"
                                                               % name))}
    config["agents"] = agents_table
    return config, agents, config["model"], (helper or None), env_key, auth


def codex_launch_config_path(root, mode, stage):
    return (Path(root) / ".gc" / "launch-settings"
            / ("codex.%s.%s.config.toml" % (mode, stage)))


def codex_launch_agents_dir(root, mode, stage):
    return (Path(root) / ".gc" / "launch-settings"
            / ("codex.%s.%s.agents" % (mode, stage)))


def write_codex_launch_config(root, mode, stage, config, agents):
    """Write the merged Codex config and one TOML layer per role under
    `.gc/launch-settings/`, deterministic names overwritten every launch
    (same inputs, same bytes). Role files that no longer have a role are
    removed, so the directory never accumulates. Returns the config
    path."""
    p = codex_launch_config_path(root, mode, stage)
    d = codex_launch_agents_dir(root, mode, stage)
    d.mkdir(parents=True, exist_ok=True)
    for stale in d.glob("*.toml"):
        if stale.stem not in agents:
            stale.unlink()  # host-io: .gc/launch-settings/, the launcher's own generated layers
    for name, layer in agents.items():
        _atomic_write_text(d / ("%s.toml" % name), toml_dumps(layer))
    _atomic_write_text(p, toml_dumps(config))
    return p


def _toml_key(k):
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _toml_scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        # A JSON string is a valid TOML basic string for every character
        # json emits (\", \\, \n, \t, \uXXXX); non-ASCII is escaped.
        return json.dumps(v)
    if isinstance(v, list):
        if any(isinstance(x, (dict, list)) for x in v):
            raise ValueError("toml_dumps: nested arrays/tables in arrays are "
                             "not supported")
        return "[" + ", ".join(_toml_scalar(x) for x in v) + "]"
    raise ValueError("toml_dumps: unsupported value %r" % (v,))


def toml_dumps(data):
    """A TOML writer for the subset the launcher emits: scalars, arrays of
    scalars, nested tables. Scalars of a table are written BEFORE its
    sub-tables, so no key can land under the wrong header (the TOML
    ordering gotcha the host migration hit)."""
    out = []

    def walk(table, prefix):
        scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
        tables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
        if prefix and (scalars or not tables):
            out.append("[%s]" % ".".join(prefix))
        for k, v in scalars:
            out.append("%s = %s" % (_toml_key(k), _toml_scalar(v)))
        if scalars or (prefix and not tables):
            out.append("")
        for k, v in tables:
            walk(v, prefix + [_toml_key(k)])

    walk(data, [])
    text = "\n".join(out).rstrip("\n") + "\n"
    return text


def aws_profile_allowlist(root, task_dir):
    """`allowed_aws_profiles` from the task's domain policy.yaml, or None
    when no allowlist is declared. GC_AWS_PROFILE selects which AWS role's
    credentials enter a container, and it lives in .env; the allowlist
    lives in policy.yaml — a governance file only the operator edits — so a
    repointed .env cannot widen credential scope on its own (GC-001
    review C3). The launcher fails CLOSED on None: declaring the
    allowlist is a deliberate operator keystroke, not a default."""
    pfile = project_dir_for_task(root, task_dir).parent.parent / "policy.yaml"
    if not pfile.is_file():
        return None
    try:
        with open(pfile) as f:  # host-io: policy.yaml is governance (propose-only)
            pol = yaml.safe_load(f) or {}
    except Exception:
        return None
    profiles = pol.get("allowed_aws_profiles")
    return [str(p) for p in profiles] if profiles else None


# ------------------------------------------------------- classification ----

# Traversing an ANCESTOR directory needs only SEARCH (execute), not READ. The
# resolve()-based door this replaced needed only search too, so a 0311/0711
# ancestor — ordinary for a home directory, and for host-owned mounts read at
# uid 1000 in the container — must not EACCES here (refute r4 F5). O_SEARCH
# (macOS) / O_PATH (Linux) open a directory for traversal without read, and
# both are valid `dir_fd` sources for openat; O_RDONLY is the last-resort
# fallback. O_DIRECTORY + O_NOFOLLOW still refuse a symlinked or non-directory
# ancestor whichever access mode is used, so the race-free property is
# unchanged (an O_PATH fd of a symlink is not a directory -> ENOTDIR).
_DIR_TRAVERSE = getattr(os, "O_SEARCH", 0) or getattr(os, "O_PATH", 0) or os.O_RDONLY


def _walk_open(p, flags):
    """Open `p` one component at a time, each anchored by `dir_fd` to the
    descriptor of the parent we already hold, every component O_NOFOLLOW —
    then return the final component's fd. The caller closes it, and
    converts the OSError this raises into its own clean refusal.

    A single `os.open(path, O_NOFOLLOW)` refuses a link only as the FINAL
    component; every ancestor is still traversed through whatever links it
    contains. The guard this replaced ran `resolve()` and THEN opened the
    name — two independent syscall walks — so between the check and the open
    the still-running container could swap an ANCESTOR directory (rename
    `shared/proposals`, an ordinary directory in the rw `shared/` mount, to a
    symlink) and the open followed it. Reproduced live: escape on invocation
    227, and end to end through real `gc promote` (F53 — the race reopening
    of F31/F43).

    Walking component by component removes the window rather than narrowing
    it: there is no name left to re-resolve, only fds to directories we
    opened ourselves and hold open, so an ancestor swapped after we passed it
    is no longer on our path, and one we reach surfaces as ELOOP at that
    component's open. This is the mount design's lesson (F31) one tier
    further down — remove the re-decision, don't guard it.

    O_DIRECTORY on the intermediates makes an ancestor swapped for a regular
    file or FIFO a clean ENOTDIR. O_NONBLOCK on the final open is what stops
    a FIFO planted as the target from BLOCKING gc on the host while it holds
    the state lock (opening a FIFO read-only blocks at open(), before any
    fstat) — the callers' S_ISREG check on the returned fd is the other half
    of that F31 defence. Because a symlink anywhere is now an ELOOP from the
    kernel, the old `resolve()` and its uncaught RuntimeError on a symlink
    loop (C4) are both gone."""
    p = Path(p)
    # Every path reaching the door is built from find_root() (resolved,
    # absolute) plus fixed suffixes, so a relative path or a `..` component is
    # a bug, not an attack. This is hygiene, not a containment control (the
    # mount tier is that): it preserves the normalized-path rejection the
    # deleted resolve()-check gave for free. Raised as EINVAL so the callers
    # render it through the same clean refusal as any other OSError.
    if not p.is_absolute() or ".." in p.parts:
        raise OSError(errno.EINVAL, "not a normalized absolute path — gc only "
                      "touches paths built from the resolved instance root")
    parts = p.parts
    dir_fd = os.open(parts[0], _DIR_TRAVERSE | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in parts[1:-1]:
            nfd = os.open(name, _DIR_TRAVERSE | os.O_DIRECTORY | os.O_NOFOLLOW,
                          dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = nfd
        fd = os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK,
                     mode=0o644, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    return fd


def _check_regular(fd, p, what, verb):
    """S_ISREG on the held descriptor, BEFORE any read or write — a FIFO or
    directory here would hang or mislead gc, which acts on the host while
    holding the state lock (F31). Returns the fstat result: st_dev/st_ino
    are IMMUTABLE properties of the pinned inode, so the caller can compare
    them against the name at whatever later moment covers its window."""
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        die("refusing to %s %s: %s is not a regular file (a directory, FIFO "
            "or socket here would hang or mislead gc, which reads it on the "
            "host while holding the state lock)." % (verb, what, p))
    return st


def _check_still_named(st, p, what, verb):
    """Refuse to act when the file gc opened is no longer the file at the
    name it was asked about — a save, move or delete completed while gc
    held it open.

    This is a CONCURRENCY-INTEGRITY check, not a defence against a hostile
    session (GC-002 D21). gc runs on the host, as the operator, at a keystroke — while
    the session that owns these directories is still live and still
    writing. `gc round close` is the case that matters: it reads round.md
    and PROMOTES those bytes into the stage's one clean contract, which
    every later stage then reads as settled. If the doc moves under us
    mid-keystroke — an ordinary save from a writer that is not doing
    anything wrong — the descriptor still points at the pre-save inode,
    and gc would act on stale bytes with no sign anything happened.

    One question: does the NAME still resolve to the inode the descriptor
    holds? A plain `os.stat` against the fstat already taken covers every
    loss grammar probed in GC-002 F57 — rename-over (atomic saves), delete,
    mv-aside, and backup-by-rename saves, the grammar where an nlink check
    is blind AND a `replace` write lands in the renamed-aside file (r6
    critique, reproduced) — while an in-place edit, the legitimate live
    read, still passes. The stat is deliberately UNANCHORED (no dir_fd): a
    re-resolved name is worthless against an adversary, and there is none
    in this tier — the r5 parent-fd anchoring was the host-agent hardening
    r6 removed (GC-002 F54/F55 hold that history in that task's ledger;
    the F54/F55 cites in the git-helper and commit region below are
    GC-005's — same numbers, different ledgers, both qualified where
    they collide).

    PLACEMENT is half the property (r6 critique): the read side asks AFTER
    the read loop, the write side immediately before its truncate/write, so
    a refusal is a no-op. And this question is structurally blind to a
    SAME-INODE rewrite — `_check_unmodified` below is that other half; the
    door asks both together. What neither can catch: a save landing after
    the read returns, or during the write syscalls themselves — recorded as
    the honest residual in GC-002 F57, not claimed away."""
    try:
        nst = os.stat(str(p))
        gone = (nst.st_dev, nst.st_ino) != (st.st_dev, st.st_ino)
        why = "the name now resolves to a different file"
    except OSError as e:
        gone, why = True, "the name stopped resolving (%s)" % e.strerror
    if gone:
        die("refusing to %s %s: %s was replaced, moved or removed while gc "
            "held it open — %s; a save completed mid-command. gc acted on "
            "nothing — let the session finish writing and retry."
            % (verb, what, p, why))


def _check_unmodified(fd, st, p, what, verb):
    """The same-inode half of the concurrency question: `_check_still_named`
    cannot see an IN-PLACE rewrite (same file, new bytes), and one
    OVERLAPPING gc's read hands back a TORN read — a prefix of neither
    version, accepted with exit 0 (r6 critique-converge, reproduced with a
    truncate+write landing mid-read-loop; promoted, that is a corrupted
    contract, worse than stale). On the write side the same overlap let gc
    destroy the session's fresh save inside the window the guard claims.
    Size + mtime from a SECOND fstat on the held fd, against the fstat
    taken before the I/O, refuse the overlap; an in-place edit that
    COMPLETED before that first fstat still reads normally — the
    legitimate live-edit case (GC-002 F57 row 3) stays legitimate.

    Unanchored in the same sense as the name re-stat, and trivially
    defeated by an adversary who restores both numbers — fine, there is
    none in this tier (GC-002 D21). Honest partial: a filesystem with
    1-second
    mtimes can miss a same-SIZE rewrite; the size compare still catches
    every truncating writer (GC-002 F57)."""
    nst = os.fstat(fd)
    if (nst.st_size, nst.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
        die("refusing to %s %s: %s was rewritten in place while gc held it "
            "open (its size or mtime changed mid-command). gc acted on "
            "nothing — let the session finish writing and retry."
            % (verb, what, p))


def _safe_read(p, what="artifact"):
    """Read an agent-writable artifact ONCE, through a handle that cannot be
    re-pointed, and return its bytes.

    Validating a PATH and then opening it is check-then-use: between the
    check and the open, the still-running container can replace a component
    with a symlink, and every later `read_text()`/`copyfile()` follows it.
    Round close used to do exactly that — validate, then read the same name
    for the handoff check, two lints, the critique glob, the ledger delta
    and finally the promotion copy, with a work-repo checkpoint commit in
    between that takes seconds on a real repo. That is a wide window, and
    the plan's own honest limit 2 concedes the container is alive for it.

    `_walk_open` refuses a symlink at EVERY component AT open time (F53), and
    fstat asks the descriptor we already hold — not the name — whether it is
    a regular file. The bytes that come back are then the only thing callers
    see, so there is no second lookup to race. Same lesson as the mount
    design one tier up: remove the re-decision rather than guard it (F31)."""
    try:
        fd = _walk_open(p, os.O_RDONLY)
    except OSError as e:
        die("refusing to read %s: %s (%s). Artifacts under a round directory "
            "or shared/ are written by the session, so gc never follows a "
            "link out of one." % (what, Path(p), e.strerror))
    try:
        st = _check_regular(fd, Path(p), what, "read")
        chunks = []
        while True:
            block = os.read(fd, 1 << 16)
            if not block:
                break
            chunks.append(block)
        # Both halves asked AFTER the read loop so the answers cover the
        # read itself: a save completing between a front-placed check and
        # the last os.read handed back stale bytes, and an in-place rewrite
        # overlapping the loop handed back a TORN prefix (r6 critique, both
        # reproduced). A save landing after these lines is the unresolvable
        # residual, stated in GC-002 F57.
        _check_still_named(st, Path(p), what, "read")
        _check_unmodified(fd, st, Path(p), what, "read")
        return b"".join(chunks)
    finally:
        os.close(fd)


# (safe_read_text is gone: AgentPath.text() is the text door now. One
# module-level path-taking wrapper remains — read_frontmatter, kept for the
# hook, which receives bare paths by nature; it constructs the AgentPath
# itself rather than letting call sites keep passing names around.)


_SAFE_WRITE_MODES = {
    # Existence is enforced by the FLAGS, never by a prior exists() check —
    # that check would be exactly the check-then-use this helper removes.
    # 'replace' omits O_CREAT, so a missing file fails ENOENT at the open.
    # NO O_TRUNC anywhere: truncation is a DESTRUCTIVE side effect of the
    # OPEN, so it landed before _check_still_named could refuse — the
    # refusal path itself destroyed the file it was refusing to write.
    # 'replace' truncates explicitly, after the checks pass, so a refusal
    # is always a no-op.
    "create":  os.O_CREAT | os.O_EXCL,
    "replace": 0,
    "append":  os.O_APPEND | os.O_CREAT,
}


def _safe_write(p, text, mode, what="artifact"):
    """Write into a directory the session controls, without following a link.

    The read side of this is `_safe_read`; this is the same argument for
    writes, and it is the sharper half — a bad read leaks, a bad write
    lands. Reproduced before it existed: a session replaces its own
    `shared/decisions.md` with a link to any host file, and `gc reopen`
    (running on the host, as the operator) appends to whatever it points at.

    `_walk_open` answers the symlink question at every component AT the
    syscall (F53), so there is no window between deciding and writing — which
    is what makes this different from validating the path first and writing
    second.

    Modes:
      create   the file must NOT exist. O_EXCL makes that an atomic kernel
               guarantee rather than an `exists()` check followed by a write
               — which is how "promotion never overwrites" is enforced.
      replace  truncate an existing file (the promote write-back).
      append   add to a running log (`shared/decisions.md`).
    """
    if mode not in _SAFE_WRITE_MODES:
        raise ValueError("unknown write mode %r" % mode)
    extra = _SAFE_WRITE_MODES[mode]
    try:
        fd = _walk_open(p, os.O_WRONLY | extra)
    except FileExistsError:
        die("refusing to write %s: %s already exists (it may be a symlink "
            "planted where the destination should be). Nothing was written."
            % (what, Path(p)))
    except OSError as e:
        die("refusing to write %s: %s (%s). gc never follows a link out of a "
            "directory the session writes." % (what, Path(p), e.strerror))
    try:
        st = _check_regular(fd, Path(p), what, "write")
        # The write side is the sharper half of the same checks: a bad read
        # acts on stale bytes, a bad write LANDS — reproduced as gc's
        # `replace` truncating and overwriting a renamed-aside file the
        # caller never named, and as gc destroying the session's fresh
        # in-place save (r6 critique, both). Asked immediately before the
        # truncate/write pair so a refusal is a no-op; a save landing
        # DURING the write syscalls is not detectable here (GC-002 F57's
        # honest residual).
        _check_still_named(st, Path(p), what, "write")
        _check_unmodified(fd, st, Path(p), what, "write")
        # Truncate only NOW, with every check passed — as an O_TRUNC open
        # flag this ran before the guards, so the refusal path itself
        # destroyed the content it was refusing to touch (GC-002 F54
        # history).
        if mode == "replace":
            os.ftruncate(fd, 0)
        # os.write is not guaranteed to write everything in one call — POSIX
        # permits a short write, and a silently truncated round doc or
        # promoted artifact is worse than a refusal. Loop until drained,
        # mirroring the read loop in safe_read.
        data = memoryview(text.encode("utf-8"))
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)


class AgentPath:
    """A path whose CONTENT the agent controls; gc's door to it.

    D13, honestly stated (review r3 S6): the ENFORCEMENT is the io lint in
    the test suite, which refuses the bare primitives (`open(`, `read_text`,
    `copyfile`, …) everywhere in bin/gc + gclib except at `# host-io:`
    annotated sites — a hand-placed allowlist, but a MANDATORY and CHECKED
    one, where the previous shape (~24 unannotated `safe_read`/`safe_write`
    call sites) was silent and already incomplete once (`read_frontmatter`,
    found at review). This type is the complementary half: documentation of
    WHICH paths are agent-controlled, carried in the value rather than in
    the author's head, plus sharper error strings — and a forgotten guard
    on a typed path surfaces as an `AttributeError` at author time, earlier
    than the lint's suite failure, though not more certain.

    COMPOSITION, not a `pathlib.Path` subclass — a subclass would keep
    `open(x)` and `shutil.copyfile(x, ...)` working and defeat the whole
    property. There is deliberately no `__fspath__`: handing the os module
    a way to open this IS the escape being removed, so `open(ap)` raises
    TypeError. `str()` still exists for display and `git add`; the io lint
    in the test suite is what keeps a stringified path from being re-opened
    elsewhere.

    Which paths get the type: agent-WRITABLE locations only — round
    artifacts (round/gate/version/critique docs), `shared/` files, promote
    sources and destinations, backlog items. Host-only paths (`state.yaml`,
    the promoted contract, `.gc/`, launch plumbing) stay plain `Path`:
    guarding them would be churn with no security gain, and it would dilute
    what the type MEANS — "this content is agent-controlled; the guard is
    mandatory".

    Inspection stays available (`name`, `exists`, `is_file`, `relative_to`)
    because stat-level questions were never the escape; `.parent` returns a
    plain `Path` because it names a DIRECTORY gc only ever mkdirs or globs,
    never opens for content.

    The door is `.text()` / `.raw()` / `.write()`, deliberately NOT
    pathlib's `read_text`/`read_bytes` names: the io lint refuses those
    spellings unconditionally, and sharing a name would force it to guess
    which receiver is guarded — the receiver-by-receiver exemption list
    this type exists to delete."""

    __slots__ = ("_p", "what")

    def __init__(self, p, what="artifact"):
        self._p = Path(p)
        self.what = what

    def __repr__(self):
        return "AgentPath(%s)" % self._p

    def __str__(self):
        return str(self._p)

    def __eq__(self, other):
        # AgentPath == AgentPath only. Round close's "read exactly once"
        # (`latest == round_doc` short-circuit) compares two AgentPaths —
        # both round_doc_path and latest_version return this type — so this
        # arm is all it needs. A former `isinstance(other, Path)` arm made
        # `AgentPath == Path` silently True, which hides exactly the
        # plain-Path-where-a-typed-one-belongs substitution the type exists
        # to surface, and never fired at its stated caller anyway (review r2
        # collapse).
        if isinstance(other, AgentPath):
            return self._p == other._p
        return NotImplemented

    def __hash__(self):
        return hash(self._p)

    @property
    def name(self):
        return self._p.name

    @property
    def parent(self):
        return self._p.parent

    def exists(self):
        return self._p.exists()

    def is_file(self):
        return self._p.is_file()

    def relative_to(self, other):
        return self._p.relative_to(other)

    # --- the guarded door: one open, no re-decision (F31/F43) ---

    def raw(self):
        return _safe_read(self._p, self.what)

    def text(self):
        return _safe_read(self._p, self.what).decode("utf-8", "replace")

    def write(self, text, mode):
        """Modes: create (O_EXCL — must not exist), replace, append."""
        _safe_write(self._p, text, mode, self.what)


def is_under(path, ancestor):
    try:
        Path(path).resolve().relative_to(Path(ancestor).resolve())
        return True
    except ValueError:
        return False


def rel_to_root(root, path):
    # RuntimeError: symlink loop; OSError: unreadable path. This is on the
    # hook's hot path, so a plantable loop must not crash it either.
    # BOTH sides are resolved. Comparing a resolved path against an
    # unresolved root made every classification return None for a root with
    # a symlinked ancestor (/var -> /private/var), and everything downstream
    # of it fails OPEN.
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except (ValueError, OSError, RuntimeError):
        return None


def is_governance(root, path):
    rel = rel_to_root(root, path)
    if rel is None:
        return False
    return any(re.match(pat, rel) for pat in GOVERNANCE_PATTERNS)


def is_state_yaml(path):
    return Path(path).name == "state.yaml"


# A round is a DIRECTORY (`rounds/rN/`) whose contents are the round's
# artifacts: round.md (the round doc / v1), v<K>.md (later self-contained
# revisions), gate.md (the live gate-conversation log), critique-<lens>.md
# (critic evidence). The directory is the unit the launcher mounts rw, and
# `rounds/` itself is read-only — which is what makes prior rounds
# physically frozen and stops a session opening or forging one (D5).
#
# ONE regex covers the whole `rounds/` subtree, and everything below it is
# classified by splitting the remainder. Three separate regexes (artifact,
# round directory, rounds/ parent) left a hole between them: a path DIRECTLY
# under `rounds/` that is not a round directory — `rounds/r1.md`,
# `rounds/stray.md` — matched none of them, so it parsed as "not a round
# artifact" and H4 allowed the write. That is F21's fail-open shape in the
# new layout, and migration 0001 manufactures the case every time it leaves
# an unrecognised name in place. Matching the SUBTREE and classifying the
# remainder means a name has to be recognised to be allowed, rather than
# merely unrecognised to be ignored.
_ROUNDS_TREE_RE = re.compile(
    r"^(?P<task>.*)/stages/(%s)/rounds(?:/(?P<rest>.*))?$" % STAGE_DIRNAME_PAT
)
_ROUND_DIR_NAME_RE = re.compile(r"^r(\d+)$")
# The version-doc filename grammar, in ONE place: `_ROUND_FILE_RES` below,
# `frozen_round_reason`'s supersession check and `latest_version` all matched
# `^v(\d+)\.md$` with their own copy (review r2 collapse).
_VERSION_FILE_RE = re.compile(r"^v(\d+)\.md$")
# Filenames a round directory may legitimately contain. Anything else is
# UNKNOWN and refused loudly — never treated as "not a round artifact", the
# fail-open shape that made an unparseable path silently unfrozen (F21).
#
# `amendment-<slug>.md` lives HERE, in the round, and not in shared/. An
# amendment is a proposal to change the task's own contract, and the chain
# of them is the record of how the target moved: brief -> amendment from
# build r1 -> amendment from review r1 -> what we actually built. shared/ is
# writable by EVERY round, so an amendment kept there could be rewritten by
# a later round and the chain would not be evidence of anything. The round
# directory already has exactly the property the record needs — writable
# while the round is open, physically frozen the moment the next one opens.
#
# A FLAT name rather than an `amendments/` subdirectory, deliberately: the
# grammar treats anything nested deeper than a round directory's immediate
# children as `unknown`, and that rule is load-bearing (it is half of what
# closed the fail-open hole). `critique-<lens>.md` already establishes the
# many-files-by-prefix shape, and flat keeps the whole chain visible in one
# directory listing, which is the point.
_ROUND_FILE_RES = (
    ("main", re.compile(r"^round\.md$")),
    ("gate", re.compile(r"^gate\.md$")),
    # The contract, in its own file: `## Handoff` first, then the stage's
    # contract sections. Drafted before the gate (the hook refuses to open
    # a gate without it unless round.md carries the older tail shape),
    # edited IN PLACE through the gate conversation, promoted whole at
    # approval, quoted whole into a rework or reopen stub. Writable until
    # the round closes — the inverse of round.md, which freezes when the
    # gate opens: the record is what the operator was shown, the contract is
    # what they agreed to. This retires the version files for new rounds; v<K>.md
    # stays recognised for rounds that predate it (2026-09-13).
    ("handoff", re.compile(r"^handoff\.md$")),
    ("version", _VERSION_FILE_RE),
    ("critique", re.compile(r"^critique-[A-Za-z0-9._-]+\.md$")),
    # The review stage's diff tour — the operator's reading guide (order, file:line,
    # what to check, accepted residuals). A round artifact like a critique
    # report: written while the round is open, frozen with it (2026-09-09).
    ("tour", re.compile(r"^tour\.md$")),
    ("amendment", re.compile(r"^amendment-[A-Za-z0-9._-]+\.md$")),
)
ROUND_FILE_NAMES = ("round.md, handoff.md, gate.md, v<K>.md, "
                    "critique-<lens>.md, amendment-<slug>.md, tour.md")


_GITHUB_HOME_RE = re.compile(
    r"^(?:git@github\.com:|https://github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def github_compare_url(home, branch):
    """The URL that opens a PR for `branch` at a GitHub-shaped push home,
    or None for any other home. Opening the PR is the operator's keystroke
    (GitHub is read-only for agents); this only saves them the navigation
    after `gc push` (2026-09-09)."""
    m = _GITHUB_HOME_RE.match(home or "")
    if not m or not branch:
        return None
    return "https://github.com/%s/%s/compare/%s?expand=1" % (
        m.group(1), m.group(2), branch)


def _parse_round_artifact(root, path):
    """Classify a path under a stage's `rounds/` tree.

    Returns (task_dir, stage, rnd, kind, v), or None when the path is not
    under a `rounds/` tree at all. `rnd` is None where no round number
    applies. kind is one of:

      'parent'   `rounds/` itself
      'stray'    a name directly under rounds/ that is not a round
                 directory — `rounds/r1.md` (the OLD flat layout, which is
                 exactly what an interrupted or partial migration leaves
                 behind), `rounds/stray.md`
      'dir'      a round directory, `rounds/rN`
      'main'     rN/round.md          'gate'      rN/gate.md
      'handoff'  rN/handoff.md        'version'   rN/v<K>.md (v=K)
      'critique' rN/critique-<lens>.md
      'amendment' rN/amendment-<slug>.md
      'unknown'  anything else inside a round directory

    'stray' and 'unknown' are deliberately not None. Callers must be able
    to tell "this is nothing to do with rounds" from "this is in the rounds
    tree and I do not recognise it" — collapsing those two is what made the
    old parser fail OPEN, silently dropping H4 for any path its grammar
    missed (F21)."""
    p = Path(path).resolve()
    rel = rel_to_root(root, p)
    if rel is None:
        return None
    m = _ROUNDS_TREE_RE.match("/" + rel)
    if not m:
        return None
    task_dir = root / m.group("task").lstrip("/")
    stage, remainder = m.group("stage"), m.group("rest")
    if not remainder:
        return (task_dir, stage, None, "parent", None)
    parts = remainder.split("/")
    dm = _ROUND_DIR_NAME_RE.match(parts[0])
    if not dm:
        return (task_dir, stage, None, "stray", None)
    rnd = int(dm.group(1))
    if len(parts) == 1:
        return (task_dir, stage, rnd, "dir", None)
    # Only a round directory's immediate children are artifacts; anything
    # deeper is unknown rather than silently classified by its basename.
    if len(parts) > 2:
        return (task_dir, stage, rnd, "unknown", None)
    for kind, rx in _ROUND_FILE_RES:
        mm = rx.match(parts[1])
        if mm:
            return (task_dir, stage, rnd, kind,
                    int(mm.group(1)) if kind == "version" else None)
    return (task_dir, stage, rnd, "unknown", None)


def _round_closed(state, stage, rnd):
    """Round is closed once the stage gate is stamped, or it's no longer
    the currently open (stage, round) pair."""
    if (state.get("gates") or {}).get(stage):
        return True
    return not (stage == state.get("stage") and rnd == state.get("round"))


def frozen_round_reason(root, path):
    """Return a short human reason if `path` names a round artifact that may
    not be written, else None. Freeze matrix, within a round directory:
      round.md      frozen when gate.md exists OR round closed
      handoff.md    frozen only when round closed (edited through the gate)
      v<K>.md       frozen when v<K+1>.md exists OR round closed
      gate.md       frozen only when round closed
      critique-*.md frozen only when round closed
    The OPEN round's round.md and gate.md stay writable so agents can draft
    incrementally and log the gate conversation live (constitution, round
    mechanics, "Gate conversation" — cited by NAME because an ordinal into
    that numbered list re-breaks every time a step is inserted, as one was);
    handoff.md stays writable through the gate because it IS what the
    conversation revises.

    Anything in the rounds tree that is not a RECOGNISED artifact is refused
    whether or not it exists — an unknown name inside a round directory, and
    a stray name directly under `rounds/`. The old grammar failed OPEN: a
    path its regex missed was simply "not frozen", so any layout it could
    not parse silently lost H4 (F21). Refusing what it cannot classify is
    what makes that failure loud, and it matters most right after a
    migration, which is precisely when unrecognised names exist."""
    p = Path(path).resolve()
    parsed = _parse_round_artifact(root, p)
    if parsed is None:
        return None
    task_dir, stage, rnd, kind, v = parsed
    # The rounds/ parent and whole round DIRECTORIES named as the target —
    # `rm -rf rounds/r1`, `mv rounds/r1 rounds/r99`. Neither is ever a
    # legitimate agent write: rounds are opened and closed by gc keystrokes.
    if kind == "parent":
        return ("rounds/ holds every round of this stage — it is never a "
                "write target. New rounds open by `gc round close "
                "--verdict rework` (or `next`, between build slices), "
                "which is the operator's keystroke")
    if kind == "stray":
        return ("not a round directory — every artifact lives in "
                "rounds/r<N>/ and holds one of %s. A name directly under "
                "rounds/ is either the old flat layout left behind by a "
                "partial migration or scratch work in the wrong place; "
                "neither is written from here" % ROUND_FILE_NAMES)
    try:
        state = load_state(task_dir)
    except Exception as e:
        # Still fail-closed — refusing to write when state cannot be read is
        # the right call — but SAY what failed. The bare message made a
        # transient bind-mount hiccup, a torn YAML read and a missing file
        # indistinguishable mid-gate (seen in a design round: every gate.md
        # append refused for a session, cause never recoverable).
        return ("state unreadable — treated as frozen (%s: %s reading %s)"
                % (type(e).__name__, e, task_dir / "state.yaml"))
    if kind == "dir":
        if _round_closed(state, stage, rnd):
            return ("frozen: round closed — a round directory is never "
                    "removed or renamed; history is not rewritten")
        return ("the open round's DIRECTORY is not a write target — "
                "write the files inside it, not the round itself")
    if kind == "unknown":
        return ("unrecognised name in a round directory — a round holds only "
                "%s. Rename it, or put scratch work outside rounds/"
                % ROUND_FILE_NAMES)
    # Asked BEFORE existence, deliberately. A closed round is frozen against
    # ADDITION as well as rewriting: the old order returned "not frozen" for
    # any path that did not exist yet, so a new file could be dropped into a
    # frozen round, and a whole FUTURE round (rounds/r99/round.md) could be
    # forged — while "a new round opens only by the operator's keystroke" is
    # supposed to be the rule. In a container the read-only `rounds/` parent
    # refuses both physically; this is the same rule for desktop sessions.
    # The CONDITION is asked once — an earlier shape tested the stage gate
    # inline and then called _round_closed, whose first branch is that same
    # test (review r3 tail). The gate is re-read only to say WHICH of the
    # two closures this is, because a block message the reader cannot act
    # on is half a message.
    if _round_closed(state, stage, rnd):
        if (state.get("gates") or {}).get(stage):
            return "frozen: round closed — the %s gate is stamped" % stage
        return ("frozen: round closed — r%d is not this stage's open round "
                "(currently r%s)" % (rnd, state.get("round")))
    if not p.exists():
        return None
    round_dir_p = p.parent
    if kind == "main":
        if (round_dir_p / "gate.md").exists():
            return ("frozen: its gate doc exists — round.md is the record "
                    "the operator was shown; what the gate changes goes in "
                    "handoff.md, which stays writable")
        return None
    if kind == "version":
        higher = None
        for q in round_dir_p.glob("v*.md"):
            mm = _VERSION_FILE_RE.match(q.name)
            if mm:
                k = int(mm.group(1))
                if k > v and (higher is None or k < higher):
                    higher = k
        if higher is not None:
            return "frozen: superseded by v%d.md" % higher
        return None
    # 'handoff', 'gate', 'critique', 'amendment', 'tour': only frozen once
    # the round is closed (above).
    return None


def version_order_problem(root, path):
    """When creating a NEW v<K>.md, ensure the prior artifact exists:
    v2.md needs gate.md (a version must come out of a logged gate
    conversation); v<K>.md (K>=3) needs v<K-1>.md. Returns a message or
    None. Only applies to the 'version' kind — gate/main creation is
    governed by the ordinary write rules. Names are derived from the round
    directory rather than formatted inline, so this shares one grammar with
    the parser instead of keeping a second copy of it."""
    parsed = _parse_round_artifact(root, path)
    if parsed is None:
        return None
    _task_dir, _stage, rnd, kind, v = parsed
    if kind != "version":
        return None
    round_dir_p = Path(path).resolve().parent
    if not (round_dir_p / "gate.md").exists():
        return ("r%d/v%d.md can't be created before r%d/gate.md exists — a "
                "version comes out of a logged gate conversation. Create "
                "gate.md and log the discussion first." % (rnd, v, rnd))
    if v >= 3:
        if not (round_dir_p / ("v%d.md" % (v - 1))).exists():
            return ("r%d/v%d.md can't be created — v%d.md doesn't exist yet. "
                    "Versions must be created in order." % (rnd, v, v - 1))
    return None


def is_final_stage_doc(root, path):
    """Promoted stage docs (stages/NN-<stage>.md) are written only by gc."""
    p = Path(path)
    rel = rel_to_root(root, p)
    if rel is None or p.suffix != ".md":
        return False
    if "/stages/" not in "/" + rel:
        return False
    return bool(re.match(r"^%s\.md$" % STAGE_DIRNAME_PAT, p.name))


def match_work_repo(path, repos):
    """Return (repo_path, scope) of the deepest declared repo containing path."""
    best = None
    for repo, scope in repos:
        if is_under(path, repo):
            if best is None or len(str(repo)) > len(str(best[0])):
                best = (repo, scope)
    return best


# ------------------------------------------------------------------- git ----

# Env vars stripped from every gc git call — TWO FAMILIES, and the
# criterion is the families, not "vars that change what an invocation
# means" (config-carrying env changes meaning too and deliberately
# STAYS, F49/F52: GIT_CONFIG_GLOBAL drives the test suite, and config
# sensitivity is answered per call, with flags). Repo-SELECTION: with
# GIT_DIR (or GIT_WORK_TREE, …) exported, `git -C <instance>` reports
# the instance as its toplevel while committing into a DIFFERENT
# repository — every guard in gc_commit passes, the keystroke reports
# success, and the instance gets nothing (r3 critique #2, probed).
# Pathspec-RESOLUTION: GIT_ICASE_PATHSPECS silently defeats
# `:(literal)` — gc_commit commits a case-differing FOREIGN sibling
# under gc's message, drops gc's own write, and returns True (F51,
# probed). Its three siblings are stripped with it although today
# LITERAL fails loud and GLOB/NOGLOB are no-ops against `:(literal)`
# (all probed): a loud failure and a no-op are both accidents waiting
# on a git version. These are ordinary operator-environment accidents —
# set in a shell for a one-off and left exported — and one member
# (GIT_INDEX_FILE) is additionally exported into commit-time hooks
# (probed, build r3, twice: checkout/reference hooks get none, and the
# other members are not hook-exported at all; the class is shell
# accidents, not hook leakage). The helper builds its env internally,
# so a future caller that genuinely needs one of these must extend the
# helper deliberately rather than export it. Named non-members of the
# selection family (r4 critique): GIT_CEILING_DIRECTORIES and
# GIT_DISCOVERY_ACROSS_FILESYSTEM bound upward DISCOVERY only — every
# gc call passes -C with an explicit root that is itself a repo, so
# they can make nothing resolve to a DIFFERENT repo, only fail loudly.
# GIT_ALLOW_PROTOCOL is a deliberate non-member too (build r3
# critique): a protocol allowance can only FORBID or PERMIT a
# transport, never repoint a call at a different repo — and the suite's
# hermetic ext:: push fixtures depend on it flowing through (an
# operator grants it the same way). The load-bearing half (review r3):
# stripping it would buy NOTHING while GIT_CONFIG_* deliberately stays
# (F49) — the identical allowance is one env-injected
# `protocol.ext.allow=always` away, so removal is theater, not a wall.
# The desktop-tier flip sides (an operator-granted `ext` allowance
# makes a hostile declared push target command execution at `gc push`;
# a RESTRICTIVE allowance omitting `file` silently kills every hop-1
# courtesy sync, rc 0 — F19 extension) are recorded in GC-006 build
# r3's and r5's round docs.
_GIT_UNSAFE_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                   "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                   # The alternates sibling of GIT_OBJECT_DIRECTORY: left
                   # in the env it re-opens F14's alternates channel
                   # through gc's own calls — `gc new` under it produces
                   # a ZERO-object clone (git elides objects the alternate
                   # already has, --no-local notwithstanding) that dies
                   # "bad object HEAD" the moment the env is gone. Probed
                   # end-to-end at build r2 (critique, refute 2).
                   "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                   # The env spelling of the template channel: a template
                   # dir seeds `.git/hooks` (and info/exclude) into every
                   # repo git creates, i.e. planted hooks at `gc new`'s
                   # clone. The clone entry's `--template=` pin already
                   # outranks BOTH spellings (env and init.templateDir
                   # config); stripped here besides for family
                   # consistency — it repoints what a gc-created repo is
                   # MADE FROM, same class as the repo-selection members
                   # above (review r2 rider).
                   "GIT_TEMPLATE_DIR",
                   "GIT_NAMESPACE", "GIT_ICASE_PATHSPECS",
                   "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
                   "GIT_NOGLOB_PATHSPECS")

# Integrity flags injected by DEFAULT, keyed by subcommand (GC-005
# D22). This
# table amends the F45 doctrine — config sensitivity used to be
# "answered per call, with flags", and three consecutive review rounds
# each found one more call the per-call sweep had missed (F58 -> F62 ->
# F63) — to "answered per SUBCOMMAND, in one table": a new call site is
# safe by ROUTING, and unsafe only by deliberate opt-out. Three
# families:
#
#   status — feeds commit decisions. Under `status.showUntrackedFiles=no`
#   (on-disk config or GIT_CONFIG_COUNT env alike) an untracked-only
#   change reads CLEAN: recovery parked forever (F52), the checkpoint
#   skipped the work it exists to preserve and cmd_apply_proposal
#   falsely refused (F58), and cmd_new's stash gate branched over
#   foreign files that the fixed checkpoint then committed under gc's
#   message (F62). A FLAG, not config policy: a wrong flag spelling
#   errors, a wrong config key is silently ignored (F45).
#
#   commit / merge — CREATE commits. `-c core.hooksPath=/dev/null`
#   (D16; with config-defined hooks silenced too since GC-V01, HOOKS_OFF
#   below): a staging pre-commit hook sweeps foreign files into gc's
#   pathspec-scoped commit (F54) and a post-commit amend hook forges it
#   straight through `--no-verify` (F55) — reachable with zero repo
#   hooks via env-injected core.hooksPath, which this invocation-level
#   config OUTRANKS; hooks also fire through the checkpoint commit
#   (F60) and the update's merge (F63). The pin closes hook DISPATCH
#   only — an env-injected clean FILTER still rewrites the committed
#   bytes through it, and core.fsmonitor still executes at the
#   status/add/commit legs (F61, a named residual: no one-token closure
#   exists, since config-carrying env is deliberately kept, F49/F52).
#   core.hooksPath is a config KEY, so this pin carries a git >= 2.9
#   floor (declared here; nothing asserts it at runtime — the suite
#   runs at 2.39.5). `--no-gpg-sign` (D18): `commit.gpgsign=true` with
#   a broken key killed every keystroke at its commit (F56), killed
#   round close mid-checkpoint-loop (F60), and stranded MERGE_HEAD
#   under cmd_update's merge — which gc's own merge preflight then
#   refused on EVERY keystroke until a human aborted by hand (F63);
#   with a working key it attached the operator's attestation to
#   agent-authored bookkeeping. Hooks or signed commits as a FEATURE
#   remain re-engineerable later (D12/D16/D18's forward condition).
#   merge additionally carries `--no-verify-signatures` (F66:
#   merge.verifySignatures demanded a signature the unsigned upstream
#   commits cannot have — bricked gc update THROUGH the sign-side
#   pin), `--ff` (F67: merge.ff=only refused the ordinary update
#   merge outright — an instance always has local checkpoint commits,
#   so that merge is never a fast-forward), `--strategy=ort` (F68:
#   pull.twohead=ours made gc update RECORD a merge containing none
#   of the engine, rc 0, upstream marked merged forever — the class's
#   first SILENT member; ort floor git ≥2.33), and `--commit` +
#   `--no-squash` (F69: branch.<name>.mergeoptions `--no-commit`
#   stranded MERGE_HEAD at rc 0 and `--squash` faked success; BOTH
#   flags, because `--commit` alone under a squash config is rc 128
#   "cannot be used together"). `--strategy=ort` pins the ALGORITHM
#   to git's current default too — `--strategy=recursive` would close
#   F68 with no version floor, but it selects the pre-2.34 machinery
#   and so would change gc's merge behavior from today's default;
#   ort's git ≥2.33 floor is accepted instead, and below it the merge
#   fails LOUDLY ("Could not find merge strategy 'ort'", HEAD
#   unmoved) — r4 critique round 7. Every non-strategy flag is git's
#   own default — the --untracked-files=normal idiom. All probed at
#   2.39.5. The `-c branch.main.mergeoptions=` blank closes the
#   accumulating CONFIG channel (`-s ours` re-forged F68 through the
#   whole tuple, and `-X ours` silently discarded conflicting
#   upstream hunks, F69) — the CONFIG side only: the census override
#   detector does NOT catch a site-level `-X`/`--strategy-option`
#   (F72), so that token is a NAMED RESIDUAL against a future
#   author — no live site passes it today, and the fix is the
#   deny-by-default detector redesign, deferred to the census
#   backlog item, not another allowlist entry. Mergeoptions key on
#   the CURRENT LOCAL branch (the merge destination). SINCE GC-V01 the
#   update's merge no longer runs through this entry: it is DERIVED from
#   it (update_merge_args), with --no-ff --no-commit (it stops for
#   review) and the blank built from the CURRENT branch — which closes
#   the F73 residual below for the update on any branch whose name has
#   no `=` (git splits a `-c` at its first `=`, so such a name blanks
#   the wrong key; deferred to the update-input-hardening backlog item).
#   What follows is the history
#   of that residual, and still describes this entry's own static
#   blank (`gc refresh --merge` merges on a task branch, where no
#   instance mergeoptions apply). The blank here pins only
#   `branch.main.mergeoptions` — nothing in gc enforces
#   that an instance's branch IS `main` (F73, revising the "renamed
#   away from `main`" framing D28 priced): ANY non-`main` local
#   instance branch — a clone of a `master`-default fork, a
#   `git clone -b`, a maintainer on a feature branch, nobody
#   renaming anything — with `branch.<name>.mergeoptions` set
#   silently re-arms the forge through the full tuple. The CONFIG
#   premise is the residual's true scope; a rename is merely one way
#   to land on a non-`main` branch (returns to the gate with the
#   D28 decline disclosed; fix shapes in F73). The rest of this
#   paragraph is moot since GC-V01 (the update keeps no `upstream`
#   remote and reads release TAGS by URL), kept as the record of why the
#   remote-tracking design was retired. Renaming the UPSTREAM
#   default was a different failure: it leaves a stale
#   remote-tracking ref, quiet UNDER DEFAULT PRUNE CONFIG (r4
#   drycheck rounds 9-10, measured twice — round 8's draft had this
#   side loud, which holds only where the stale ref is gone: a
#   fresh clone, or an instance with fetch.prune/
#   remote.upstream.prune set, where the merge dies rc 1 "not
#   something we can merge"), and gc update reports "Already up to
#   date" forever — a topology change outside this config family,
#   parked as the gc-update-silently-stale-after-upstream-rename
#   backlog candidate. The blank is the
#   table's one BLANKET pin — it erases the whole per-branch key,
#   benign members like --log included — priced deliberately: it
#   scopes to gc's OWN bookkeeping merge on one branch of the
#   instance repo, where F67's argument holds (gc needs only that
#   the merge lands; an operator's merge-message preferences on
#   their other repos and branches are untouched).
#
#   tag — creates a REF, and `tag.gpgSign=true` silently promotes a
#   lightweight tag to a signed annotated one: `gc archive-tag` died
#   rc 128 ("no tag message?", or the gpg failure) under ordinary
#   operator config (F64 — found by this table's own census, the
#   fourth member of the F56 class in four sweeps). `--no-sign` pins
#   the lightweight shape (probed at 2.39.5; the flag's version floor
#   is named, not verified further back). The pin is SIGNING-only:
#   reference-transaction still fires at tag creation (F65).
#
# The pinning rules — the axes DESCRIBE the entries; they have never
# once BOUNDED the exposure (eight live kills in seven sweeps: F63
# and F64 by census instruments, F66 by reading axis (1) as a
# predicate, F67/F68/F69 by per-config probe sweeps — including the
# family's first SILENT member, F68). What bounds it is the census
# instrument plus per-config probes, not this prose. The axes: (1)
# calls a SIGNING config can kill or forge are pinned, in BOTH
# directions — configs that make git SIGN (commit.gpgsign,
# tag.gpgSign: commit, merge, tag — F56/F63/F64) AND configs that
# make git REQUIRE a signature it will not find
# (merge.verifySignatures, F66); (2) calls whose ANSWER feeds a commit decision are
# pinned against config that flips the answer WITHOUT flipping what a
# commit would do (status.showUntrackedFiles — F52/F58/F62; IGNORE
# rules like core.excludesFile also hide files and are deliberately
# NOT pinned, because add and commit agree with the hidden
# answer, probed at 2.39.5 — the decision stays consistent with the
# commit it feeds); (3) HOOK dispatch is silenced only where a COMMIT
# is created — commit and merge (F54/F55/F60), wherever they run,
# instance or work repo, because the checkpoint's commit is exactly
# as forgeable as gc_commit's. A fourth kind exists and is handled
# per member, not as an axis: POLICY-refusal config (merge.ff=only,
# F67 — pinned with git's own default). Everything else keeps its
# hooks: a blanket `-c hooksPath` would silence e.g. post-checkout in
# work repos, outside anything ratified.
# Hook dispatch is NOT confined to commit-time subcommands (F65):
# reference-transaction fires at tag/fetch/push/branch-creation and
# post-index-change at add, so a hostile env-injected ref-hook can
# ABORT archive-tag, update's fetch, or `gc new`'s provisioning cut —
# a loud die at every check=True site. Newer git runs it even where no
# ref moves: update's release fetch writes no ref (F19), yet git 2.56.1
# runs reference-transaction over an EMPTY transaction there (2.39.5
# does not — GC-V01 F24). Exempt by this rule, in writing: it can change
# nothing gc commits, and its only power over the outcome is an abort,
# which is loud and comes before every refusal of the update. The same
# holds for `gc update --abort`'s `merge --abort` (post-index-change,
# reference-transaction for ORIG_HEAD/HEAD): it creates no commit, and
# gc commits nothing after it. The two surviving check=False
# arms carry their real consequences, not a lost hint (GC-006):
# provisioning's fetch swallows its abort and cuts from the clone's
# HEAD — a possibly-stale BASE, with the provenance printed at
# `gc new` — and the route home's pushes swallow theirs as a reported
# per-target failure that never blocks a close. Nothing recorded is
# altered in any of these. The availability residual is declared, not
# closed (closing it would pin hooksPath at work-repo calls, against
# the rule above); raised at the GC-005 r4 gate.
#
# The suite's census asserts this table's exact content and that every
# git() call site carries a WRITTEN JUDGMENT — covered here, reasoned
# no-flags, or opt-out with a written reason. What it cannot assert is
# the judgment's TRUTH: that stays a human's job (this round shipped
# four false hook claims and the census was green; F65).
# Since git 2.54 a hook can also be DEFINED IN CONFIG
# (`hook.<name>.command` + `hook.<name>.event`, env-injectable like any
# config), and `core.hooksPath=/dev/null` does not reach it: on git 2.56.1
# such a hook rewrote `gc update --finish`'s merge commit through the pin
# (GC-V01 F28, build r2 critique-refute 1). Only `hook.<event>.enabled=false`
# silences it, per EVENT — and that key, in turn, does not silence a
# hooksPath script. So every silenced call carries both: HOOKS_OFF. The
# family is EVERY event githooks(5) documents (git 2.56.1), not the ones a
# subcommand is known to fire: disabling an event a call never fires costs
# nothing, and a per-call list is the "members met so far" a sweep misses.
# git before 2.54 accepts the key and ignores it (probed, 2.39.5).
# Declared residual: an event git adds after 2.56.1 is not in the list.
_HOOK_EVENTS = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
    "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
    "update", "proc-receive", "post-receive", "post-update",
    "reference-transaction", "push-to-checkout", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman",
    "p4-changelist", "p4-prepare-changelist", "p4-post-changelist",
    "p4-pre-submit", "post-index-change")
HOOKS_OFF = ("-c", "core.hooksPath=/dev/null") + tuple(
    t for e in _HOOK_EVENTS for t in ("-c", "hook.%s.enabled=false" % e))

# Shape per entry: (flags before the subcommand, flags after it).
_GIT_SUBCOMMAND_DEFAULTS = {
    "status": ((), ("--untracked-files=normal",)),
    # clone.defaultRemoteName (env-injectable like any config) renames the
    # remote a clone creates; `gc new`'s provisioning and `gc push`'s
    # route home both ask for "origin" by name, so an operator-accident
    # rename would silently park every push (the F52 class). A FLAG, not
    # config policy: a wrong flag spelling errors (F45).
    # --no-local (GC-006 review r1, F14 — both channels probed): git's
    # local-clone fast path HARDLINKS the source's object files into the
    # clone — shared inodes cross the container mount wall, so a write
    # through the clone's rw-mounted .git/objects corrupts the never-
    # mounted SOURCE — and copies objects/info/alternates verbatim, so a
    # `--shared`/`--reference` source yields a clone with no objects of
    # its own, dead at the first in-container git command. --no-local
    # forces a real transport: self-contained pack, no alternates file,
    # nlink 1. (NOT --no-hardlinks, which closes only the first channel.)
    # Cost accepted at the review r1 gate: a full object copy per clone.
    # --template= (empty, GC-006 review r2): a template directory seeds
    # hooks and info/exclude into every clone — planted code that runs at
    # gc's own host-side commits. The FLAG outranks both spellings of the
    # channel (GIT_TEMPLATE_DIR env — also stripped, see _GIT_UNSAFE_ENV —
    # and init.templateDir config, which env-injected GIT_CONFIG_* can
    # set), closing it at the one site gc clones; the provisioned clone
    # is then born without .git/hooks or .git/info/exclude, which launch
    # creates as seal sources (seed-carrying CONTAINER_RO_GIT_PATHS).
    "clone": ((), ("--origin", "origin", "--no-local", "--template=")),
    # push is the fourth member of the signing family (axis 1 above):
    # push.gpgSign=true demands a push-cert capability that a local bare
    # hop-1 target (and github.com) does not advertise — probed, rc 128,
    # the whole route home dead. --no-follow-tags pins the OTHER config
    # that widens what the call publishes (push.followTags shipped a
    # gc-archive/* tag alongside the branch, probed), and
    # --recurse-submodules=no pins the POLICY-refusal member (axis 4):
    # push.recurseSubmodules=check refused the branch push outright in
    # a super-repo, and =on-demand pushed an UNASKED-FOR submodule to a
    # third remote (both probed rc 128 without the pin). Declared flag
    # floor: git >= 2.10 (--signed's tri-state); nothing asserts it at
    # runtime — same convention as commit's 2.9 note. No hook pin: the
    # only local hook is pre-push in the PUSHING repo, which can abort —
    # in-container the clone's .git/hooks is sealed ro
    # (CONTAINER_RO_GIT_PATHS); on the host that abort is a reported
    # per-target failure, never a blocked close (GC-006 D3). The
    # receive side's hooks run in the TARGET repo: declared host-tier
    # residual (GC-006 plan step 7).
    "push": ((), ("--signed=false", "--no-follow-tags",
                  "--recurse-submodules=no")),
    "commit": (HOOKS_OFF, ("--no-gpg-sign",)),
    "merge": (HOOKS_OFF + ("-c", "branch.main.mergeoptions="),
              ("--no-gpg-sign", "--no-verify-signatures", "--ff",
               "--strategy=ort", "--commit", "--no-squash")),
    "tag": ((), ("--no-sign",)),
    # update-ref moves a ref, and reference-transaction fires at it
    # (GC-V01 F18): its one caller, `gc update`'s --base link (set and
    # dropped), is gc writing the instance branch, so it is silenced like
    # a commit. In the table, not at the sites, since GC-V01 build r2: the
    # pin grew past one token pair (F28).
    "update-ref": (HOOKS_OFF, ()),
}


def update_merge_args(branch):
    """The argv after `git` for `gc update`'s merge, DERIVED from the
    table's `merge` entry so that a pin added there reaches this site too
    (GC-V01 critique pass 1, simplify N1). Three changes to it: `--ff` and
    `--commit` give way to `--no-ff --no-commit` — the update STOPS with
    the release merged and uncommitted (GC-V01 D7), and a fresh stamp
    whose tip IS the base must not fast-forward; the mergeoptions blank
    names the CURRENT branch, closing F73 for the update on any instance
    branch, not only `main` — except one whose name contains `=`, which
    `-c` splits at the wrong place (deferred: update-input-hardening);
    and `--no-autostash` and
    `--no-rerere-autoupdate` are added — autostash would stash and
    reapply the operator's dirty work around the merge, and rerere would
    silently stage a recorded resolution into the reviewed result."""
    pre, post = _GIT_SUBCOMMAND_DEFAULTS["merge"]
    pre = ["branch.%s.mergeoptions=" % branch
           if a.startswith("branch.") and a.endswith(".mergeoptions=")
           else a for a in pre]
    post = [a for a in post if a not in ("--ff", "--commit")]
    return pre + ["merge"] + post + ["--no-ff", "--no-commit",
                                     "--no-autostash",
                                     "--no-rerere-autoupdate"]


def _git_subcommand(args):
    """(index, subcommand) of the first non-option token, skipping `-c`
    and its value — the only pre-subcommand option gc's call sites use.
    (None, None) when nothing qualifies."""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-c":
            i += 2
            continue
        if isinstance(a, str) and a.startswith("-"):
            i += 1
            continue
        return i, a
    return None, None


def git(repo, *args, check=True, text=True, input=None, no_defaults=None,
        timeout=None):
    """Run git in `repo`. NEVER strict-decodes: the subprocess always
    captures BYTES, and `text=True` (the default) decodes them here with
    `backslashreplace`.

    That inversion is the whole point (F38, build r2 rounds 3-4). Under
    `text=True`, subprocess decodes inside communicate() with the STRICT
    codec, so ANY git output carrying a non-UTF-8 byte — a filename git
    echoes (`commit` prints `create mode 100644 <name>`, `add` and
    `status` print pathnames, and `core.quotepath=false` leaves them
    raw), a branch name, a path in a diff hunk, or the instance's own
    absolute path — raised UnicodeDecodeError past `check=False`. Two of
    those were probed as real defects: `git commit` raised AFTER the
    commit landed (so gc_commit never returned and a successful
    keystroke reported failure), and one stray byte in `shared/facts.md`
    bricked every `gc round close` with no config prerequisite.

    Fixing those per-call-site is whack-a-mole — the class was rediscovered
    at a new call site in three consecutive critique rounds — so the
    guarantee lives HERE: no caller of this helper can raise on decode,
    whatever git prints.

    Callers needing byte-exact output pass `text=False` and get bytes —
    which is REQUIRED wherever the output becomes a path again, since
    `backslashreplace` is lossy and not round-trippable. Text callers
    get lossy-but-safe text, correct for them because they compare,
    regex, test truthiness or print. One text-caller family interpolates
    output back into a later git call (`gc new` feeds the source's
    current branch name into a fetch refspec on the ls-remote fallback
    arm): with a non-UTF-8 branch name that fetch simply fails and the
    cut falls back to clone HEAD with the provenance printed — a stale
    base said out loud, never a wrong action. One further consequence
    of not using subprocess's text mode: universal-newline translation
    is gone (a CRLF file's diff keeps its `\\r`; every consumer here
    uses splitlines()/strip(), which absorb it).

    The integrity flags in _GIT_SUBCOMMAND_DEFAULTS are injected here,
    by subcommand (GC-005 D22 — see the table's comment for the whole
    argument). `no_defaults=<reason>` opts one call out: the reason is
    REQUIRED, a string, written at the call site — the census asserts
    it — because an opt-out is exactly the kind of decision the table
    exists to make visible. `input=` passes bytes to git's stdin
    (hash-object's channel, F59). `timeout=` bounds the call in seconds:
    expiry returns rc 124 with a synthetic stderr through the same
    returncode contract as any failure — under `check=True` that is a
    loud die, under `check=False` a branchable result."""
    args = list(args)
    if no_defaults is not None:
        if not (isinstance(no_defaults, str) and no_defaults.strip()):
            raise ValueError(
                "git(no_defaults=...) requires a written reason string")
    else:
        i, sub = _git_subcommand(args)
        if sub in _GIT_SUBCOMMAND_DEFAULTS:
            pre, post = _GIT_SUBCOMMAND_DEFAULTS[sub]
            args = args[:i] + list(pre) + [sub] + list(post) + args[i + 1:]
    env = {k: v for k, v in os.environ.items() if k not in _GIT_UNSAFE_ENV}
    # Non-interactive pins — the helper's env is built here deliberately
    # (see _GIT_UNSAFE_ENV: extending it is a helper edit, never a
    # per-site parameter). gc runs from keystrokes and hooks; a git call
    # that stops to ask for credentials hangs the keystroke. With these,
    # an auth-needing call FAILS instead — and the network call sites
    # (`gc new` provisioning, `gc push`) pass `timeout=` besides, so even
    # a hanging transport is bounded. GIT_TERMINAL_PROMPT is
    # unconditional (it only suppresses prompting). The ssh pins are
    # setdefault: an operator's own exported GIT_SSH_COMMAND wins, on the
    # non-interactive responsibility that export implies. DECLARED
    # RESIDUAL (family: operator ssh configuration): the BatchMode
    # default still outranks `core.sshCommand` — env beats config in
    # git's precedence — so a deploy key/proxy configured THERE is not
    # used by gc's own calls; the symptom is gc push failing where a
    # hand-typed git push works (critique r1 simplify F4 /
    # refute 5 — raised at the gate).
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("SSH_ASKPASS_REQUIRE", "never")
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
    argv = ["git", "-C", str(repo)] + args
    try:
        result = subprocess.run(
            argv, capture_output=True, text=False, env=env, input=input,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # Absorbed HERE: callers branch on returncode exactly as for any
        # other failure — no new exception type, and `check=False` keeps
        # meaning "does not raise". rc 124 is the shell's timeout
        # convention; stderr is BYTES so it flows through the normal
        # decode below. Declared residual: subprocess.run's internal
        # communicate() can still block past the timeout if an ssh
        # grandchild holds the pipe — host-tier, accepted (GC-006 plan
        # step 3).
        result = subprocess.CompletedProcess(
            argv, 124, b"",
            ("git timed out after %ss" % timeout).encode())
    if text:
        result = subprocess.CompletedProcess(
            result.args, result.returncode,
            result.stdout.decode("utf-8", "backslashreplace"),
            result.stderr.decode("utf-8", "backslashreplace"))
    if check and result.returncode != 0:
        err = result.stderr if text else \
            result.stderr.decode("utf-8", "backslashreplace")
        # An empty stderr here is ORDINARY, not exotic: a pre-commit
        # hook that fails silently produces exactly rc 1 with nothing
        # on stderr (verify4.py F3) — say that, not "not captured".
        # `or`, not a truthiness test on the raw value: whitespace-only
        # stderr strips to empty and belongs in the same message
        # (build r3 critique).
        die("git %s failed in %s:\n%s"
            % (" ".join(args), repo, err.strip() or "(no stderr)"))
    return result


def _pathspec(p):
    """A derived path as a NON-matching pathspec. git pathspecs are wildmatch
    globs (F35): a filename containing `*?[\\` either sweeps sibling files
    into the commit — silent provenance forgery, the sweep defect this
    module's scoping exists to prevent — or fails the commit outright.
    `:(literal)` disables matching at add, status and commit alike;
    `HEAD:<rel>` lookups are object specs, unaffected."""
    return ":(literal)" + str(p)


def _parse_names_z(out):
    """`git ... --name-only -z` BYTES -> list of file names (str).

    Bytes in, `os.fsdecode` per entry, because `-z` output is raw
    filesystem bytes: routed through the text-mode git() helper, a
    non-UTF-8 filename raises UnicodeDecodeError inside communicate(),
    escaping check=False (F38). The decoded names round-trip byte-exact as
    argv (subprocess fsencodes), so they work as pathspecs.

    Empty entries (the trailing NUL) are dropped — load-bearing, not
    cosmetic: an empty name would join to the bare toplevel, and
    `:(literal)<top>/` as a commit pathspec matches everything beneath it,
    the sweep itself."""
    return [os.fsdecode(name) for name in out.split(b"\0") if name]


# The *_HEAD residual map — require_no_merge's third check, for
# NO-CONFLICT sequencer states its two predicates cannot see. The
# LOAD-BEARING entries are REVERT_HEAD (`revert -n`: git allows a scoped
# commit and the commit CONSUMES the sequencer — F41) and rebase-apply
# (mid-`git am`, a directory). MERGE_HEAD and CHERRY_PICK_HEAD are kept
# for PLACEMENT, not just a nicer message: git's own rc-128 refusal
# (F26/F43) fires at the COMMIT, after a keystroke's writes have landed —
# a clean `merge --no-commit` passes both predicates, and without its
# entry promote would write dest+src and die at the commit with the
# marker kept: stranded writes (review r2 collapse #4). The entries keep
# the refusal in front of the write path, and clean at that.
# The map is deliberately INCOMPLETE and does not have to
# be complete — the two predicates in front cover every destructive
# state; the accepted-uncovered pair is `cherry-pick -n` and a clean
# `merge --squash`, where a gc commit consumes the prepared
# MERGE_MSG/SQUASH_MSG (mild: a message is retyped, nothing destroyed).
_MERGE_STATE_HEADS = {
    "MERGE_HEAD": ("merge", "finish or abort the merge"),
    "CHERRY_PICK_HEAD": ("cherry-pick",
                         "finish it or run `git cherry-pick --abort`"),
    "REVERT_HEAD": ("revert", "finish it or run `git revert --abort`"),
    "rebase-apply": ("git am", "finish it or run `git am --abort`"),
}


def require_no_merge(root, strict=True):
    """Refuse commit-bearing work while the instance repo is in an
    in-progress git state a gc commit would damage.

    Three checks, constructions first (F42/F43 — enumerating git's
    in-progress states cannot be completed, review r1):

    1. DETACHED HEAD (`symbolic-ref -q HEAD`): a commit made off-branch
       is destroyed by the detaching operation's cleanup, written files
       included — `rebase --abort`, `bisect reset`, or a plain detached
       checkout's next switch (F42) — and the keystroke's marker is
       already gone because the commit "succeeded": silent loss with no
       record. An UNBORN HEAD is attached (rc 0), so fresh instances are
       not refused.
    2. UNMERGED INDEX ENTRIES (`ls-files -u -- ":/"`, repo-wide):
       covers every CONFLICT
       state by construction — merge, cherry-pick, revert,
       `merge --squash`, `stash pop` — where git commits rc 0 over the
       half-resolved index and/or the commit consumes the operation's
       state (F43; squash conflicts set NO *_HEAD file, so no file map
       can see them).
    3. The *_HEAD residual map (_MERGE_STATE_HEADS above) for the
       no-conflict sequencer states.

    rc discipline (probed, drycheck4 #2): `symbolic-ref -q HEAD` is rc 0
    attached (unborn included), rc 1 detached, rc 128 outside a repo —
    the `-q` is LOAD-BEARING: without it a detached HEAD is rc 128, which
    every leg here treats as "not a repo, fall through", and the refusal
    would vanish silently (mutation-pinned: three fixtures red). The
    detached leg dies on anything outside {0, 128} — fail-closed on an
    rc it cannot read (deliberate: an unknown rc falling through would
    fail OPEN on the destructive class), with the actual rc in the
    message. That branch is deliberately UNPINNED: git returns only
    {0, 1, 128} here, so no fixture can red it — narrowing it to `== 1`
    is a behaviour change no test would catch, which is exactly why it
    stays fail-closed. For `ls-files -u` the
    signal is NON-EMPTY STDOUT on rc 0 — a non-zero rc (128 = not a
    repo) carries no unmerged meaning and falls through, agreeing with
    the map leg: the commit itself will say so. The `":/"` pathspec is
    load-bearing too: ls-files is CWD-scoped, and without the top magic
    an instance that is a plain DIRECTORY INSIDE another repo — sharing
    that repo's index, no `.git` of its own — is blind to conflicts
    elsewhere in it (r2 critique, attack #2), which is the same shape
    that produced the diff.relative defect. "Nested" means precisely
    that shape and not a nested REPO: measured at the build r2 gate,
    an instance with its own `.git` resolves `":/"` to its OWN toplevel,
    so the magic is a no-op there and an enclosing repo's conflicts stay
    invisible — correctly, since that instance has its own index. The
    widening is therefore confined to the case where the shared index
    makes it necessary. These two probes read only an rc and a
    truthiness, so they take git()'s text mode — which cannot raise on
    a non-UTF-8 branch name or conflicted pathname, because the helper
    never strict-decodes. The *_HEAD probe below is the one that needs
    BYTES, and for a different reason: its output becomes a PATH.

    Callers run this at the TOP of every commit-bearing keystroke so the
    refusal fires before any write lands; the call inside gc_commit is a
    backstop that recovery's roll-forward also inherits. Asked of git,
    never the filesystem: `root/.git` does not exist in a nested instance
    and is a file in a linked worktree (F36). Plain `--git-path` (no
    `--path-format`, which sets an undocumented git ≥2.31 floor) returns
    a root-relative or absolute path; `Path(root) / out` absorbs both.
    Returns True when clear; strict=False (recovery's mode) returns False
    instead of dying on every leg."""
    head = git(root, "symbolic-ref", "-q", "HEAD", check=False)
    if head.returncode not in (0, 128):
        if not strict:
            return False
        die("the instance repo %s is on a DETACHED HEAD (or a HEAD state "
            "this probe cannot read: symbolic-ref rc %d) — a commit made "
            "here would be destroyed by the detaching operation's cleanup "
            "(rebase --abort, bisect reset, the next checkout), written "
            "files included. Finish or abort the rebase/bisect, or return "
            "to a branch (git switch -), then re-run."
            % (root, head.returncode))
    unmerged = git(root, "ls-files", "-u", "--", ":/", check=False)
    if unmerged.returncode == 0 and unmerged.stdout.strip():
        if not strict:
            return False
        die("the instance repo %s has unresolved conflicts (unmerged "
            "index entries) — a gc commit would take the half-resolved "
            "state under a gc message and consume the operation's own "
            "record of it. Resolve or abort the conflicted operation, "
            "then re-run." % root)
    # One batched probe: --git-path per name, one line of output each in
    # argument order; rc 128 once when not a repo — the same not-a-repo
    # rule as the legs above, stated once (r2 critique, simplify #2).
    # BYTES because this output becomes a PATH: `backslashreplace` is
    # lossy and NOT round-trippable, so a text read would silently
    # corrupt a non-UTF-8 git-dir path before `.exists()` tests it
    # (F38). Not about raising — git() cannot raise (r5 critique #6).
    probe = git(root, "rev-parse",
                *[a for n in _MERGE_STATE_HEADS for a in ("--git-path", n)],
                check=False, text=False)
    if probe.returncode != 0:
        return True  # not a git repo — the commit itself will say so
    for (head_name, (what, way_out)), raw in zip(
            _MERGE_STATE_HEADS.items(), probe.stdout.splitlines()):
        # `.strip()` is safe HERE, unlike on --show-toplevel (F-r4 #6):
        # every leaf this probe names is a fixed ASCII constant
        # (MERGE_HEAD, rebase-apply, …) and the git-dir prefix cannot
        # lead with whitespace, so there is no real name to eat. The
        # zip is positional and assumes one output line per requested
        # path — true for --git-path, and the accepted residual is a
        # git dir containing a newline or CR (splitlines splits both),
        # which would misalign the map.
        out = os.fsdecode(raw).strip()
        if out and (Path(root) / out).exists():
            if not strict:
                return False
            die("a %s is in progress in %s — a gc commit here is either "
                "refused by git or silently CONSUMES the operation's "
                "prepared state under a gc message. %s, then re-run."
                % (what, root, way_out))
    return True


def gc_commit(root, message, paths, strict=True):
    """Mechanical commit in the ground-control repo, scoped to EXACTLY the
    files changed under `paths`. Callers pass the task dir (or other
    specific paths) so one task's gate commit never sweeps up another tab's
    in-flight files (RT F7) — and the commit itself is pathspec-scoped, so
    the commit names exactly its files: pre-staged foreign content is
    neither committed nor unstaged, and stays staged for whoever staged it.

    `paths` is REQUIRED and must be non-empty — `git commit -- ` with an
    empty pathspec commits the whole index (F18), silently restoring the
    sweep this signature exists to prevent. Anchoring to the ROOT is
    supported, and `""` and `"."` are the same spelling of it
    (`Path("")` stringifies to `"."`; `cmd_apply_proposal` passes
    `["."]`). The commit pathspec is not the caller's raw list but the
    STAGED set: after the add loop, what `git diff --cached` reports
    under `paths` IS "what is there to commit" (F45; the F20
    stale-element hazard is strict=False's alone — for the strict
    callers a stale path already dies at the ADD loop, before any
    derivation exists). That is a claim about which files the commit
    NAMES, not about their content: a pathspec'd commit takes WORKTREE
    bytes (`--only` semantics, F53), so a foreign edit — or delete — of
    a named file in the derive->commit window is committed under gc's
    message. Named residual, sub-millisecond and race-dependent;
    closing it needs a temp-index commit-tree pipeline, disproportionate.
    The narrower question is deliberate — the wider status derivation
    this replaced also swept in a tracked file that was clean at the add
    loop and edited by another tab in the add->derive window (F46).
    Anchoring is explicit (F33): diff output is toplevel-relative, so it
    is joined to the resolved toplevel and passed as absolute
    `:(literal)` pathspecs — a nested instance commits correctly instead
    of failing every keystroke.

    strict=False (recovery's mode, and the launch's event-log commit after
    a session, GC2-001 — both must never die) makes the WHOLE call
    refusal-returning: empty paths, the merge backstop, and every git
    failure return False — nothing raises or dies (drycheck2 #1)."""
    # MATERIALIZED FIRST: `paths` is consumed three times below (guard,
    # anchoring, add loop). Handed a generator, the guard drained it, the
    # anchoring produced [], and the derivation ran with NO pathspec at
    # all — the whole-index sweep this signature exists to prevent, while
    # gc's own write went uncommitted and the call returned True
    # (r4 critique #4, probed). One line, before anything reads it.
    # This guard is also what keeps the DERIVATION off the empty-pathspec
    # cliff: non-empty `paths` makes `anchored` below non-empty by
    # construction (`_pathspec` is always truthy), and `diff --cached`
    # with no pathspec is the whole index again (F18).
    paths = list(paths)
    if not paths:
        if strict:
            raise ValueError(
                "gc_commit: paths is required and must be non-empty — "
                "an empty list commits the whole index (F18); pass '.' "
                "if the whole instance is genuinely intended")
        return False
    if not require_no_merge(root, strict=strict):
        return False
    # BYTES because this output becomes a PATH — it is the derivation's
    # CWD and the join prefix for every committed name. git() cannot
    # raise, but its text mode decodes with `backslashreplace`, which is
    # LOSSY and not round-trippable: a non-UTF-8 byte anywhere in the
    # instance's absolute path would silently corrupt `top` and every
    # pathspec built from it (F38).
    top_r = git(root, "rev-parse", "--show-toplevel", check=strict,
                text=False)
    if top_r.returncode != 0:
        return False
    # rstrip the NEWLINE only: `.strip()` would eat a real trailing space
    # in the toplevel's own directory name, and `top` is now the CWD of
    # the derivation, so a corrupted value kills every commit-bearing
    # keystroke for that instance (r4 critique #6, probed).
    top = os.fsdecode(top_r.stdout.rstrip(b"\n"))
    # BASE-INDEPENDENT pathspecs, computed once for both calls below:
    # the add loop runs at `root` and the derivation at `top`, so a
    # RELATIVE caller path would name two DIFFERENT subtrees — and one
    # caller passes `["."]` (cmd_apply_proposal), which in a nested
    # instance made the derivation sweep the whole enclosing toplevel:
    # foreign staged files committed under gc's message, the F13 defect
    # this module exists to kill (r2 drycheck, probed). Anchoring on
    # root is a no-op for every caller that already passes absolute
    # paths (all but apply-proposal's `["."]`); `abspath` makes
    # base-independence hold by CONSTRUCTION for any root spelling
    # instead of by a prose precondition on find_root() (review r2
    # rederive #4) — it is lexical normpath plus a cwd anchor no
    # absolute join ever uses (never resolve — ANY component may be a
    # symlink the door must judge, so a `..` here would collapse
    # through one and name a different file; no caller constructs one
    # and _marker_rel_ok bars it from recovery), and it collapses the
    # `/.` that `["."]` would otherwise produce; string joins keep
    # AgentPath out of Path.__truediv__ (bin/gc passes one).
    anchored = [_pathspec(os.path.abspath(os.path.join(str(root), str(p))))
                for p in paths]
    for p in anchored:
        # strict=False leaves a stale path's failed add behind on purpose:
        # recovery commits what DID change and reports the rest (drycheck2 #2).
        # Output is never read here, and git() cannot raise on decode
        # whatever pathnames add echoes — the guarantee is the helper's.
        git(root, "add", "--", p, check=strict)
    # `--no-renames` is LOAD-BEARING: with rename detection on,
    # `--name-only` prints only the destination name — and being a FLAG,
    # a wrong spelling errors instead of being silently ignored the way
    # an unknown config key would be (F45). rc 0 on an unborn HEAD.
    # Run AT THE TOPLEVEL, not at root — equally load-bearing (F45
    # revised, r2 critique): diff honors `diff.relative=true` by
    # printing CWD-relative names, and from a nested root the toplevel
    # join below would then rebuild gc's names against the OUTER repo —
    # committing a mirrored foreign path under gc's message, the F13
    # sweep itself. With -C at the toplevel, cwd-relative IS
    # toplevel-relative: true by construction, under any config — and
    # the pathspecs are root-anchored above, so moving the base cannot
    # move what they select.
    staged = git(top, "diff", "--cached", "--name-only", "-z",
                 "--no-renames", "--", *anchored,
                 check=strict, text=False)
    if staged.returncode != 0:
        return False
    files = [os.path.join(top, name) for name in _parse_names_z(staged.stdout)]
    if not files:
        return False
    # `git commit` echoes ` create mode 100644 <name>` per file, raw
    # under `core.quotepath=false` — which in text mode raised AFTER the
    # commit had already landed, so this line never ran and a fully
    # successful keystroke reported failure (F38, r3 critique #1,
    # probed). The fix is not here: git() never strict-decodes, so no
    # call site carries that hazard any more. Only the rc is read.
    # The commit pins arrive from git()'s injection table (GC-005
    # D16/D18, moved by D22). The pathspec-SWEEP arm of F54 is specific
    # to this scoped commit — a staging hook is handed the temp index
    # of git's partial (`--only`) commit — but the forgery (F55) and
    # signing (F56) arms never depended on pathspec scoping, which is
    # why the pins cover every commit-creating call by routing, not
    # this site alone (F60/F63).
    r = git(root, "commit", "-m", message, "--",
            *[_pathspec(f) for f in files], check=strict)
    return r.returncode == 0


_state_lock_depth = 0
_state_lock_path = None


@contextlib.contextmanager
def state_lock(root, nonblocking=False):
    """Serialize the state mutations of the keystrokes that TAKE this
    lock across concurrent tabs (RT F7). Not a commit serializer: only
    `gc round close` and recovery's locked scan commit while holding
    it — every other commit-bearing keystroke commits with no lock
    held. (No counts on purpose: two critique rounds each caught a
    stale numeral here; the structure is the claim. The unification
    question rides the keystroke-commits-outside-state-lock backlog
    fold-in.)

    REENTRANT within a process (gc is single-threaded): a blocking
    LOCK_EX on a second fd of the same file DEADLOCKS in-process — only
    LOCK_NB fails fast — so without the depth guard, nesting (e.g. a
    future refactor calling recover_inflight from inside a locked
    section) would hang silently with no message (build r1 verify #3).
    Reentry is honored for the SAME lock file only; a nested take for a
    different root would otherwise yield with that root's state entirely
    unlocked (drycheck-final #5). Note the wait is unbounded and silent
    across processes — any command taking this lock blocks until the
    holding tab's keystroke finishes. nonblocking=True raises
    BlockingIOError instead of waiting (why a caller would want that is
    the caller's policy — see recover_inflight); reentry is unaffected,
    since the lock is already ours."""
    global _state_lock_depth, _state_lock_path
    lock_path = Path(root) / ".gc" / "lock"
    if _state_lock_depth:
        if lock_path != _state_lock_path:
            raise RuntimeError(
                "state_lock reentry for a different root: %s is held, %s "
                "was requested" % (_state_lock_path, lock_path))
        _state_lock_depth += 1
        try:
            yield
        finally:
            _state_lock_depth -= 1
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as f:  # host-io: .gc/lock, host-side serialization only
        fcntl.flock(f, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        _state_lock_depth, _state_lock_path = 1, lock_path
        try:
            yield
        finally:
            _state_lock_depth, _state_lock_path = 0, None
            fcntl.flock(f, fcntl.LOCK_UN)


# ------------------------------------------------- keystroke transactions ----
#
# A keystroke that writes files and then fails its commit strands a
# half-applied state; one that dies BETWEEN writes can strand a state that
# refuses its own retry (promote's O_EXCL dest, F13). The marker + recovery
# below make either aftermath safe, on one insight (F23): after a failed
# COMMIT the disk already holds the DESIRED state — the only missing thing
# is the commit itself. So recovery rolls FORWARD (completes the recorded
# commit); it deletes only a died keystroke's own observed, hash-verified
# creates; and it never restores anything.
#
# The marker is per-keystroke — `.gc/inflight/<uuid4 hex>/` with a manifest
# and a lock file flock-held for the life of the keystroke, so recovery can
# only act on a marker whose keystroke is DEAD (a live one holds its lock).
# Recovery runs at the top of the commit-bearing keystrokes and NEVER
# raises: a persistent failure warns on every keystroke instead of bricking
# the instance. There is deliberately no in-process recovery branch: the
# scanning entry point's LOCK_NB probe of its own held marker lock fails
# EWOULDBLOCK in-process (F30) — so a same-process scan would silently
# self-skip — and recovery inside __exit__ would mask the keystroke's real
# error. The next keystroke, including an immediate retry, recovers first.


def _display(p):
    """A recorded/derived path as SAFELY printable text. A surrogate-escaped
    (non-UTF-8) filename raises UnicodeEncodeError on a STRICT stream,
    which would turn recovery's never-raises path fatal (F38). stderr's
    default error handler is backslashreplace, so the reports below
    survive without this on a default interpreter — but PYTHONIOENCODING
    makes BOTH streams strict (probed, review r2 collapse #6), which is
    the condition this helper is load-bearing under: every path a report
    prints goes through here, never raw."""
    return os.fsencode(str(p)).decode("utf-8", "backslashreplace")


def _safe_read_or_none(p):
    """The door's component walk, refusal-returning: bytes, or None on any
    OSError. Recovery's verification reads agent-controlled content from a
    host keystroke, so the walk's link-refusal matters — but the dying
    door's three die() checks are SystemExit, not OSError, and recovery
    must never kill its hosting keystroke (F29). The final open is
    O_NONBLOCK, so a planted directory fails at os.read with EISDIR and a
    writerless FIFO reads as EOF — empty bytes are CONTENT (a hash
    mismatch), None means only OSError."""
    try:
        fd = _walk_open(Path(p), os.O_RDONLY)
    except OSError:
        return None
    try:
        chunks = []
        while True:
            block = os.read(fd, 1 << 16)
            if not block:
                break
            chunks.append(block)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _inflight_dir(root):
    return Path(root) / ".gc" / "inflight"


def _inflight_staging_dir(root):
    """The marker STAGING namespace — a SIBLING of inflight/, never inside
    it (a staging dir inside the scanned namespace would itself be scanned
    as a marker). Markers are built here (mkdir -> lock create+flock ->
    atomic manifest write) and enter inflight/ by ONE os.rename, so a
    scanned marker never exists without a manifest and a meaningfully
    lockable lock — the held flock follows the inode across the rename
    (F44) — and marker REMOVAL renames back out before deleting, so a
    crash mid-removal strands debris here too, never a half-deleted dir
    in the scanned namespace. The create-then-lock race does not
    dissolve; it is CONFINED to this namespace, which recovery sweeps by
    REPORT ONLY, age-gated: a live armer mid-__enter__ is
    indistinguishable from crash debris by any by-path probe (F44), so
    deletion is never safe here. Deliberate consequences: debris clears
    only by the operator's hand (the NOTE re-prints each pass — for
    debris that is the honest behavior, not a missing damper), and the
    empty parent dir persists after use (removing it would race a
    concurrent armer's mkdir)."""
    return Path(root) / ".gc" / "inflight-staging"


def _rel_to_root_str(root, p):
    """Manifest paths are stored instance-root-relative and rebuilt against
    root at recovery time — _walk_open EINVALs on non-absolute paths, and
    absolute stored paths would break if the instance moved (F29).

    The LEAF is deliberately not resolved: a symlink planted at the
    destination would otherwise redirect the recorded path out of the
    instance (the door refuses the actual write; the marker must not have
    followed the link either). A parent that resolves outside the root is
    refused cleanly rather than left to traceback."""
    p = Path(p)
    try:
        anchored = p.parent.resolve() / p.name
        return str(anchored.relative_to(Path(root).resolve()))
    except ValueError:
        die("refusing to record %s in a keystroke marker: it does not lie "
            "under the instance root %s." % (_display(p), root))


def _marker_rel_ok(rel):
    """A manifest path is usable only if it is a plain RELATIVE path with
    no `..` — `Path(root) / rel` silently DROPS root when rel is absolute
    (build r1 refute #4: an absolute path in a hand-edited manifest would
    aim recovery's unlink at an arbitrary host file). The write side
    guarantees this shape (_rel_to_root_str); the read side must not
    trust that it did."""
    return (isinstance(rel, str) and rel
            and not os.path.isabs(rel) and ".." not in Path(rel).parts)


class keystroke_txn:
    """Context manager arming an in-progress marker around a keystroke's
    writes + commit. The armer records its planned FILES (an explicit file
    list, never a directory — a dir would make the hash gate vacuous) and
    the commit message up front; O_EXCL creates are recorded INCREMENTALLY
    as they succeed (observed, never planned — a planned-creates list would
    delete a pre-existing published file in the ordinary duplicate-promote
    case, F28); mark_complete() records content hashes from the bytes gc
    itself wrote. On a successful commit __exit__ removes the marker; on
    ANY exception it reports honestly — writes landed or not, marker kept,
    what the next keystroke will do, the manual clear — and re-raises.

    Usage:
        with keystroke_txn(root, "cmd", message, [dest, src]) as txn:
            ...write dest...; txn.created(dest, dest_bytes)
            ...write src...
            txn.mark_complete({dest: dest_bytes, src: src_bytes})
            gc_commit(...)
    """

    def __init__(self, root, command, message, files):
        # Resolved at the boundary: every path built from self.root feeds
        # the O_NOFOLLOW component walk sooner or later, and the walk
        # refuses a symlinked ancestor by design — on macOS /var IS one
        # (/private/var), so an unresolved tempdir spelling would make
        # every read refuse (build r1 gate, a Mac run). The CLI
        # already resolves via find_root; in-process callers get the same
        # invariant here instead of by convention.
        self.root = Path(root).resolve()
        self.command = command
        self.message = message
        self.files = [_rel_to_root_str(self.root, f) for f in files]
        self.id = uuid.uuid4().hex
        self.dir = _inflight_dir(self.root) / self.id
        self._lock_f = None
        self._manifest = {
            "command": command,
            "message": message,
            "files": self.files,
            "created": [],
            "writes_complete": False,
            "hashes": {},
        }

    # -- the delete-authority guard (F31, arm-scoped -> machine-enforced) --
    # Recovery's incomplete branch deletes recorded creates with a PLAIN
    # root-anchored unlink, no door. That is sound only while every
    # deletable path's PARENT is host-controlled — so `created()` accepts
    # only the two destinations _promote_publish can write: the
    # instance's `proposals/` and a project's `backlog/` tree. A POSITIVE
    # POSITIONAL allowlist, checked by path grammar on the root-relative
    # PARENT (resolved parent, unresolved leaf — the F39 rule) — never
    # name-based: a directory NAMED `proposals` under a task's shared/ is
    # agent-writable, the very thing F31 excludes (review r1). This is
    # deliberately NARROWER than F31's "host-controlled parent" condition
    # — fail-closed: the named future armers (round close's round-dir and
    # stage-doc creates, apply-proposal's governance creates,
    # add-reference) WILL trip it, and each must extend the allowlist
    # with a re-derived F31 argument for its destination. A DEVELOPER-
    # TIME assertion: it fires when a future armer records an
    # out-of-scope create, so the violation cannot ship silently — it
    # necessarily runs AFTER the O_EXCL create landed (creates are
    # observed, never planned, F28), so when it fires the create strands
    # unrecorded-and-reported rather than deleted: the fail-safe
    # direction. The check applies to `created` entries only, never to
    # `files`: promote's src is legitimately under shared/ and is never
    # deleted.
    def _refuse_agent_zone_create(self, path):
        # NOTE for whoever hits this raise: the O_EXCL create at `path`
        # has ALREADY LANDED and is deliberately NOT recorded (recording
        # would authorize the forbidden delete) — remove it by hand, and
        # the unwound txn's marker clears itself silently.
        parent = Path(path).parent.resolve()
        try:
            parts = parent.relative_to(self.root).parts
        except ValueError:
            parts = ()  # resolved outside the root — matches neither arm
        # proposals/applied/ joined the allowlist with apply-proposal's
        # arming (apply-proposal-integrity). F31 re-derived for it: its
        # parent chain is proposals/, host-controlled end to end (mounted
        # read-only in every contained session, so no agent can plant a
        # symlink or a foreign file there), and the only create gc ever
        # records under it is the archive whose bytes gc itself wrote —
        # the plain unlink recovery uses is sound for it.
        # `gc create` (GC-015) WIDENS this guard by three exact-depth arms:
        # a domain dir (domain.md, policy.yaml, repos.yaml), a project dir
        # (project.md, references.yaml) and a project's playbooks/. F31
        # re-derived: every one is governance (GOVERNANCE_PATTERNS), mounted
        # read-only in every contained session (deny-by-default mounts:
        # only a task's shared/ and its open round dir are rw), so no agent
        # can plant a link or a foreign file there; and gc records only the
        # files it just O_EXCL-created there, from bytes it holds. The arms
        # are EXACT depth, so a task's rw shared/ — deeper under the same
        # project dir — never matches.
        if parts in (("proposals",), ("proposals", "applied")) or (
                len(parts) >= 5 and parts[0] == "domains"
                and parts[2] == "projects" and parts[4] == "backlog") or (
                parts[:1] == ("domains",) and (
                    len(parts) == 2
                    or (len(parts) == 4 and parts[2] == "projects")
                    or (len(parts) == 5 and parts[2] == "projects"
                        and parts[4] == "playbooks"))):
            return
        raise ValueError(
            "keystroke_txn.created: %s (resolved parent: %s) is not under "
            "a legal armed destination (the instance's proposals/, its "
            "applied/ archive, a project's backlog/ tree, or the files "
            "`gc create` scaffolds) — recovery "
            "deletes creates with a "
            "plain unlink, which is sound only for those host-controlled "
            "parents. To arm a new destination, extend this allowlist "
            "and re-derive the F31 argument for it. The file was "
            "already created and must be removed by hand."
            % (_display(path), _display(parent)))

    def _write_manifest(self, into=None, manifest=None):
        _atomic_write_bytes((into or self.dir) / "manifest.json",
                            json.dumps(self._manifest if manifest is None
                                       else manifest).encode("ascii"))

    def __enter__(self):
        # A recorded file that matches a .gitignore rule can never be
        # committed, so its marker could never resolve — recovery would
        # nag forever (build r1 refute #5: `**/.env.*` matches promotable
        # names). Refused here, in the helper whose invariant it is, so
        # every future armer inherits the refusal — before the marker dir
        # or any keystroke write exists. A TRACKED ignored file is rc 1
        # (not refused), so promote's committed src never trips this.
        # quotePath forced on so this die message is DETERMINISTIC
        # regardless of the operator's config: check-ignore echoes the
        # matched pathname, and quotePath=true C-quotes it to ASCII.
        # (It no longer prevents a raise — git() cannot raise — so the
        # reason is message stability, not safety; r5 critique #6.)
        ign = git(self.root, "-c", "core.quotePath=true", "check-ignore",
                  "--", *[str(self.root / f) for f in self.files],
                  check=False)
        if ign.returncode == 0:
            die("refusing to arm keystroke '%s': %s matches a .gitignore "
                "rule, so it could never be committed and its in-flight "
                "marker could never resolve. Rename it."
                % (self.command, ign.stdout.strip() or "a recorded file"))
        # Built COMPLETE in staging, renamed in — see _inflight_staging_dir
        # for the full argument (review r1 R2).
        staging = _inflight_staging_dir(self.root) / self.id
        staging.mkdir(parents=True, exist_ok=False)
        self._lock_f = open(staging / "lock", "w")  # host-io: .gc/inflight lock, held for the keystroke's life
        fcntl.flock(self._lock_f, fcntl.LOCK_EX)
        self._write_manifest(into=staging)
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        os.rename(str(staging), str(self.dir))  # host-io: atomic marker arm, staging -> scanned namespace (F44)
        return self

    def created(self, path, data):
        """Record an O_EXCL create that just SUCCEEDED, hashing the
        in-memory bytes that were written — one atomic manifest rewrite
        per create, so a crash never leaves a create recorded that didn't
        land (the reverse — landed but unrecorded — strands rather than
        deletes: the safe direction)."""
        self._refuse_agent_zone_create(path)
        self._manifest["created"].append(
            {"path": _rel_to_root_str(self.root, path),
             "sha256": hashlib.sha256(data).hexdigest()})
        self._write_manifest()

    def mark_complete(self, file_bytes):
        """All writes landed; `file_bytes` maps path -> the bytes gc
        itself wrote (never a re-read, F32). Records both hashes
        recovery's three-way classification needs, per file: the sha256
        of the bytes (working-tree side) and the git blob OID (HEAD
        side). The blob OID is GIT'S OWN ANSWER — `hash-object --path
        <rel> --stdin` fed the in-memory bytes — never a recomputation
        outside git (F59): a hand-computed SHA-1 can never equal the
        stored OID on a sha256-object-format repo or under clean-side
        conversion, so D17's clean branch parked a SUCCESSFUL
        keystroke's marker forever. `--path` resolves against the cwd,
        so running at root applies the same attributes HEAD-side
        conversion uses, nested instances included — and it EXECUTES
        any configured clean filter (that is the point: the recorded
        OID is the filtered blob, F61's execution surface unchanged).
        Asked AFTER the writes, deliberately (r4 amendment, refuting
        the review brief's pre-write ordering): a deterministic filter
        that reads the worktree file via %f — git-lfs's classic clean
        spelling — sees at this point exactly what the commit's add
        will see; recorded pre-write it hashed a missing file and the
        marker parked forever, F59 reintroduced. The subprocess ride
        inside the writes-landed window is priced in the amendment. A
        `required=true` filter failure dies HERE, loudly — writes
        landed, marker kept as INCOMPLETE, recovery unlinks the
        observed creates; the src-side stamp of a promote is not
        rolled back (the accepted strand direction of every
        death-between-writes, F25/F28).

        `file_bytes`' keys must be exactly `files` — recovery cannot
        match hashes it holds to files it doesn't (or vice versa); a
        mismatch is an armer developer error, raised loudly, and
        __exit__ then reports writes-INCOMPLETE with the marker kept,
        the fail-safe direction."""
        rels = {_rel_to_root_str(self.root, p): b
                for p, b in file_bytes.items()}
        if set(rels) != set(self.files):
            raise ValueError(
                "keystroke_txn.mark_complete: file_bytes' keys %r are not "
                "exactly the recorded files %r — the marker would record "
                "hashes recovery cannot match to its file list"
                % (sorted(rels), sorted(self.files)))
        self._manifest["hashes"] = {
            rel: {"sha256": hashlib.sha256(b).hexdigest(),
                  "blob": git(self.root, "hash-object", "--path", rel,
                              "--stdin", input=b).stdout.strip()}
            for rel, b in rels.items()}
        # Persist-then-flip (F75d): recovery reads the DISK flag,
        # __exit__ reports from the MEMORY one. Flipping memory first
        # meant a failed persist (the ENOSPC kill AC2 names) had
        # __exit__ promise "complete ... will commit the recorded
        # files" while recovery read False and took the delete arm —
        # the second entrance to F74. The flag reaches disk FIRST and
        # memory flips only once the persist landed; a persist failure
        # now leaves BOTH sides INCOMPLETE, report and recovery
        # agreeing — the same landed-before-recorded direction
        # created() keeps.
        on_disk = dict(self._manifest, writes_complete=True)
        self._write_manifest(manifest=on_disk)
        self._manifest = on_disk

    def __exit__(self, exc_type, exc, tb):
        # __exit__ sees every exception type, SystemExit included — the
        # dominant failure IS SystemExit from die(), and the report below
        # must fire on exactly that path (drycheck8 #5).
        if exc_type is None or (not self._manifest["writes_complete"]
                                and not self._manifest["created"]):
            # Success — or an in-process refusal with nothing recorded
            # (duplicate proposal, a dest-side door refusal): nothing this
            # txn knows of landed, so remove the marker silently rather
            # than raise the half-applied alarm on an ordinary correct
            # refusal (build r1 rederive #4). The residual this trades
            # away: a CRASH between an O_EXCL create and its record never
            # reaches this line, and the scan that later clears the empty
            # marker cannot know about the unrecorded create either — it
            # names the recorded files still on disk so the operator can
            # look (F28's accepted strand-not-delete direction).
            _remove_marker_dir(self.root, self.dir)
        else:
            writes = ("complete but uncommitted"
                      if self._manifest["writes_complete"] else "INCOMPLETE")
            action = ("commit the recorded files"
                      if self._manifest["writes_complete"]
                      else "delete the keystroke's own created files")
            print("gc: keystroke '%s' failed with its writes %s. The "
                  "in-flight marker is KEPT at .gc/inflight/%s — the next "
                  "mutating gc command will recover (%s). Manual clear: "
                  "rm -rf %s"
                  % (self.command, writes, self.id, action,
                     _display(self.dir)),
                  file=sys.stderr)
        if self._lock_f is not None:
            self._lock_f.close()
            self._lock_f = None
        return False


def _classify_file(root, prefix, rel, hashes):
    """One recorded file -> 'landed' | 'matched' | 'unresolved'.

    Ask git FIRST: clean under `git status` AND HEAD holds the RECORDED
    blob -> the commit landed (clean-but-absent is NOT landed — a
    recorded file never committed and since deleted must stay
    unresolved, F34 — and clean-but-different-bytes parks fail-safe,
    GC-005 D1 as amended by D17, GC-005 F57). Pending ->
    disambiguate against the hashes recorded at mark_complete: working-tree
    bytes match the sha256 -> gc's write is on disk uncommitted (commit
    it); HEAD's blob OID matches the recorded blob -> gc's write LANDED
    and the pending change is post-keystroke work (leave it alone);
    neither -> unresolved.

    `prefix` is the root->toplevel offset the caller resolved ONCE; the
    HEAD path is the stored root-relative `rel` joined onto it — never a
    fresh resolve of the leaf, which would follow a planted symlink at the
    recorded name and let the link target decide "landed" (build r1
    rederive #6; the same rule _rel_to_root_str documents)."""
    if not _marker_rel_ok(rel):
        return "unresolved"
    abs_p = Path(root) / rel
    # The untracked-files pin arrives from git()'s injection table (F52:
    # without it, the commit-failed promote dest — ALWAYS untracked at
    # recovery time — read clean and every roll-forward marker parked
    # forever).
    st = git(root, "status", "--porcelain", "-z", "--",
             _pathspec(abs_p), check=False, text=False)
    if st.returncode != 0:
        return "unresolved"
    head_rel = os.path.join(prefix, rel) if prefix else rel
    rec = hashes.get(rel) or {}

    def head_holds_recorded():
        """THE landed predicate, one rule read by both branches below
        (review r3 collapse #2): HEAD holds this path AND its blob is
        exactly the one recorded at mark_complete. Git-to-git on both
        sides (F59): the recorded OID is git's own answer
        (`hash-object --path --stdin`), so the repo's object format and
        DETERMINISTIC clean-side conversion cannot diverge the
        comparison. Non-deterministic filters, or attributes changed
        between record and recovery, still park fail-safe."""
        head = git(root, "rev-parse", "--verify", "--quiet",
                   "HEAD:%s" % head_rel, check=False)
        return bool(head.returncode == 0 and rec.get("blob")
                    and head.stdout.strip() == rec["blob"])

    # No type guards on `hashes`: a malformed shape blows up into the
    # per-marker handler, the same degradation the corrupt-manifest
    # fixture pins for a malformed `files` (review r1 collapse #7).
    # Honest scope (r2 drycheck #5): no fixture supplies a non-dict
    # `hashes`, so this specific collapse is UNPINNED — it is safe in
    # both directions (before: silently classified unmatched; after:
    # per-marker warn, marker kept), which is why it ships unpinned
    # rather than with a fixture written to justify it.
    # _marker_rel_ok above is different and stays: it guards the unlink.
    if not st.stdout.strip(b"\0"):
        # Clean is "landed" only when HEAD also holds the RECORDED blob
        # (GC-005 D1 as amended at the build r3 gate, GC-005 F57):
        # assume-unchanged /
        # skip-worktree make the status probe read clean over an
        # UNCOMMITTED write, and the bare clean+in-HEAD rule then
        # dropped the marker — silent write loss on the success path,
        # the design's one fail-UNSAFE branch. Clean-but-mismatched
        # parks unresolved (cost priced at the gate: a file
        # hand-committed with FURTHER edits parks with the full warning
        # instead of self-clearing — hand-committing the recorded bytes
        # still self-clears — and the git-to-git recording keeps
        # ordinary repos off this branch, F59). Clean-but-absent stays
        # NOT landed (F34).
        return "landed" if head_holds_recorded() else "unresolved"
    data = _safe_read_or_none(abs_p)
    if data is not None and rec.get("sha256") and \
            hashlib.sha256(data).hexdigest() == rec["sha256"]:
        return "matched"
    if head_holds_recorded():
        return "landed"
    return "unresolved"


def _warn_marker(mdir, why):
    """One WARNING shape for the marker shapes recovery leaves in place
    (never delete what gc cannot identify; a silent skip hides them
    forever — review r1 attack #2). The recovery-failed warning in
    _scan_inflight is deliberately NOT a fourth caller: its marker IS
    identified and will be retried, so its message differs. Honest edge
    (build r3 critique): _remove_marker_dir's best-effort in-place
    fallback can unlink `lock` and then fail the rmdir, so the printed
    "gc does not leave this shape" stays conditional, not an accusation."""
    print("gc: WARNING — in-flight marker %s %s (markers arm and retire "
          "atomically, so gc does not leave this shape); left in place. "
          "Manual clear: rm -rf %s"
          % (_display(mdir.name), why, _display(mdir)), file=sys.stderr)


def _recover_one(root, prefix, mdir):
    """Recover a single dead marker."""
    manifest_p = mdir / "manifest.json"
    raw = _safe_read_or_none(manifest_p)
    if raw is None:
        _warn_marker(mdir, "has no readable manifest")
        return
    try:
        m = json.loads(raw.decode("ascii"))
        if not isinstance(m, dict):
            raise ValueError("manifest is not an object")
    except (ValueError, UnicodeDecodeError):
        _warn_marker(mdir, "has an unparseable manifest")
        return

    if m.get("writes_complete"):
        # Roll FORWARD: classify every recorded file, one commit for the
        # matched set, then — only if a commit was attempted — RE-classify
        # to decide the marker's fate on the OUTCOME (drycheck3 #7). With
        # no matched files the first classification already is the
        # outcome, and this path re-runs on every keystroke while a marker
        # is parked, so the saved pass matters.
        hashes = m.get("hashes") or {}
        files = m.get("files") or []
        cls = {f: _classify_file(root, prefix, f, hashes) for f in files}
        matched = [f for f in files if cls[f] == "matched"]
        if matched:
            ok = gc_commit(root, m.get("message") or "(recovered commit)",
                           [Path(root) / f for f in matched], strict=False)
            if ok:
                print("gc: recovered keystroke '%s' — committed %s under "
                      "its recorded message.%s"
                      % (m.get("command"),
                         ", ".join(_display(f) for f in matched),
                         " (partial recovery)"
                         if len(matched) != len(files) else ""),
                      file=sys.stderr)
            cls = {f: _classify_file(root, prefix, f, hashes) for f in files}
        unresolved = [f for f in files if cls[f] != "landed"]
        if not unresolved:
            _remove_marker_dir(root, mdir)
            if not matched:
                print("gc: cleared in-flight marker for '%s' — every "
                      "recorded file already resolved."
                      % m.get("command"), file=sys.stderr)
        else:
            # The manifest narrows to the unresolved subset —
            # bookkeeping, so later passes re-check only what is still
            # open. The narrowing is MONOTONIC: files only leave this
            # list as they resolve, never rejoin it — a later pass
            # re-judges the survivors, not the whole keystroke. The
            # MESSAGE is deliberately not tiered the same way
            # (GC-005 D14, superseding the shipped first-pass-full/
            # repeat-brief design): the gap between two passes is
            # unbounded, and a
            # shorter reminder banks on the operator remembering a
            # report they may never have seen — the FULL warning prints
            # on EVERY pass.
            m["files"] = unresolved
            _atomic_write_bytes(manifest_p, json.dumps(m).encode("ascii"))
            print("gc: WARNING — keystroke '%s' could not be fully "
                  "recovered; unresolved: %s. Marker kept (it re-checks "
                  "on every mutating command and clears itself once "
                  "resolved); work-repo checkpoint commits already made "
                  "are kept. Manual clear: rm -rf %s"
                  % (m.get("command"),
                     ", ".join(_display(f) for f in unresolved),
                     _display(mdir)),
                  file=sys.stderr)
    else:
        # Died (or was refused) BETWEEN writes: delete only the OBSERVED
        # created paths, and only while the on-disk bytes still hash to
        # what gc wrote — the F30f unbrick (dest deleted, src untouched,
        # retry clean). The delete is a plain root-anchored unlink of a
        # FILE: os.unlink never follows the final component, and under the
        # promote-only arm every deletable path's parent is host-controlled
        # (backlog/, proposals/) — kept true for future armers by
        # txn.created's zone refusal, so the residual attacker is
        # uncontained-host (desktop tier, outside the defended set, F31).
        created = [e for e in (m.get("created") or []) if isinstance(e, dict)]
        refused, removed, published = [], [], []
        for entry in created:
            rel, want = entry.get("path"), entry.get("sha256")
            if not _marker_rel_ok(rel):
                refused.append(str(rel))
                continue
            abs_p = Path(root) / rel
            data = _safe_read_or_none(abs_p)
            if data is None or not want or \
                    hashlib.sha256(data).hexdigest() != want:
                refused.append(rel)
                continue
            # A hash match alone is NOT delete authority (F74): after a
            # death BETWEEN the create and a completed persist — a
            # required=true filter dying in mark_complete, or the F75d
            # ENOSPC race — the operator may have COMMITTED the file
            # (gc's own "operator commits" model) and the bytes still
            # match. Ask HEAD first, the same idiom the no-creates arm
            # below uses: in HEAD means published since the keystroke,
            # and the unlink would delete a committed file while
            # reporting "a retry is clean".
            if git(root, "rev-parse", "--verify", "--quiet",
                   "HEAD:%s" % (os.path.join(prefix, rel) if prefix
                                else rel),
                   check=False).returncode == 0:
                published.append(rel)
                continue
            try:
                os.unlink(str(abs_p))  # host-io: root-anchored delete of an observed, hash-verified, not-in-HEAD create (F31, F74)
                removed.append(rel)
            except OSError:
                refused.append(rel)
        if removed or refused or published:
            # ONE report per marker — classify, act, then say what
            # happened once (review r1 collapse #4).
            acted = {e.get("path") for e in created}
            others = [f for f in (m.get("files") or []) if f not in acted]
            parts = []
            if removed:
                # create's directories are not tracked, so its target dir
                # survives and the retry refuses "already exists".
                parts.append("removed its stranded create %s; %s"
                             % (", ".join(_display(f) for f in removed),
                                "remove the leftover directory, then retry"
                                if m.get("command") == "create"
                                else "a retry is clean"))
            if published:
                parts.append("KEPT %s — already in HEAD (published since "
                             "the keystroke), so not gc's to delete"
                             % ", ".join(_display(f) for f in published))
            if refused:
                parts.append("REFUSED to delete: %s (unreadable or changed "
                             "since the keystroke — refusing beats a wrong "
                             "delete)" % ", ".join(_display(f)
                                                   for f in refused))
            if others:
                parts.append("did not touch: %s (never delete candidates); "
                             "work-repo checkpoint commits already made "
                             "are kept" % ", ".join(_display(f)
                                                    for f in others))
            print("gc: recovery of '%s' — %s."
                  % (m.get("command"), "; ".join(parts)), file=sys.stderr)
        else:
            # No dict entries in `created` (every one lands in `removed`,
            # `published` or `refused` above, so reaching here means
            # there were none).
            # Usually a crashed pre-first-write refusal (nothing landed) —
            # but a crash BETWEEN an O_EXCL create and its record leaves a
            # file this marker cannot see (F28's accepted residual), so
            # name any recorded file that is on disk but NOT in HEAD — the
            # ghost shape exactly; an on-disk committed file (promote's
            # src) is innocent and naming it would bury the real strand
            # in a decoy (build r1 verify #1, drycheck-final #2).
            present = [
                f for f in (m.get("files") or [])
                if _marker_rel_ok(f) and (Path(root) / f).exists()
                and git(root, "rev-parse", "--verify", "--quiet",
                        "HEAD:%s" % (os.path.join(prefix, f) if prefix
                                     else f), check=False).returncode != 0]
            print("gc: cleared the in-flight marker for '%s' — it recorded "
                  "no completed writes.%s"
                  % (m.get("command"),
                     (" Recorded paths that exist on disk (check them if "
                      "the keystroke crashed mid-write): %s"
                      % ", ".join(_display(f) for f in present))
                     if present else ""),
                  file=sys.stderr)
        _remove_marker_dir(root, mdir)


def _remove_marker_dir(root, mdir):
    # Removal mirrors arming (r2 critique, rederive #2 / attack #3): ONE
    # rename out of the scanned namespace, then the piecewise delete in
    # staging — so the scanned namespace only ever holds COMPLETE markers
    # and a crash mid-removal strands debris only where the report-only,
    # age-gated sweep owns it, never a half-deleted dir the tampering
    # warns would falsely accuse. Specified removal, never rmtree: the
    # marker's known files (plus any crash-stranded tmp of its own atomic
    # manifest writes), then rmdir. Every caller holds the root the
    # marker lives under — passed in rather than re-derived by counting
    # `.parent`s off the marker path (review r2 collapse #11).
    mdir = Path(mdir)
    target = _inflight_staging_dir(root) / mdir.name
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The retired dir keeps its original mtime, so a marker that sat
        # parked for over an hour is briefly age-eligible for the
        # staging NOTE — a microsecond window, a conditional message,
        # and nothing is ever deleted there: accepted, not fixed with a
        # utime on the happy path.
        os.rename(str(mdir), str(target))  # host-io: atomic marker retire, scanned -> staging (F44)
    except OSError:
        target = mdir  # ro mount: nothing below can write either — best effort in place
    names = ["manifest.json", "lock"]
    try:
        names += [p.name for p in target.glob(".manifest.json.gc-tmp.*")]
    except OSError:
        pass
    for name in names:
        try:
            (target / name).unlink()  # host-io: gc-owned marker file
        except OSError:
            pass
    try:
        os.rmdir(str(target))  # host-io: gc-owned marker dir
    except OSError:
        pass


_STAGING_REPORT_AGE = 60  # seconds; an armer's staging lifetime is milliseconds


def _report_stale_staging(root):
    """REPORT-ONLY, AGE-GATED sweep of the staging namespace (the full
    argument lives on _inflight_staging_dir). The gate keeps healthy
    concurrency (RT F7) from crying wolf (drycheck2 #3); the wording
    stays conditional because even an old dir could in principle be a
    paused live process."""
    try:
        entries = sorted(_inflight_staging_dir(root).iterdir())
    except OSError:
        # Usually ENOENT (no staging dir yet). Any other OSError is also
        # swallowed — report-only, so a missed report is mild by design.
        return
    for sdir in entries:
        try:
            age = time.time() - sdir.stat().st_mtime
        except OSError:
            continue
        if age < _STAGING_REPORT_AGE:
            continue
        print("gc: NOTE — marker staging debris at %s (untouched for "
              "~%d min). IF no gc keystroke is currently running, this "
              "is crash debris: rm -rf %s"
              % (_display(sdir), max(1, int(age // 60)), _display(sdir)),
              file=sys.stderr)


# Errnos that mean "this session cannot write .gc/ at all" — a contained
# session's ro mount, where recovery is host work and silence is correct.
_RO_ERRNOS = (errno.EROFS, errno.EACCES)


def recover_inflight(root):
    """Scan `.gc/inflight/` and recover every DEAD marker (lock takeable).
    Runs at the top of the commit-bearing keystrokes, AFTER
    require_no_merge — the ordering argument lives at the call site
    (_mutation_preflight); this side's half is: recovery must run before
    any write of the hosting keystroke. NEVER raises — any failure is
    reported, the marker kept, and the hosting keystroke proceeds. One
    marker's failure never stops the scan: each is recovered under its
    own guard, so a corrupt manifest degrades to a per-marker warning
    instead of disabling recovery for every marker behind it (build r1
    refute #3).

    The scan runs under state_lock: recovery's roll-forward makes a real
    commit, and a commit from outside the lock races a lock-holding
    keystroke's own git index (index.lock is not retried — build r1
    refute #2). The take is NONBLOCKING (review r1 rederive #5): a
    contended pass is skipped with a note instead of making seven
    previously lock-free commands inherit an unbounded silent wait
    whenever a marker is parked."""
    try:
        # Resolved at the boundary, same reason as keystroke_txn.__init__:
        # recovery's reads walk components with O_NOFOLLOW, and an
        # unresolved root spelling (macOS /var -> /private/var) would make
        # every marker permanently unresolvable when called in-process.
        root = Path(root).resolve()
        # ORDER IS LOAD-BEARING, twice: the staging report runs before
        # the inflight early-returns (staging debris can exist when
        # inflight/ does not), and the empty-`entries` return sits BEFORE
        # the lock take (else a contended instance with nothing to
        # recover would print the skip note on every keystroke).
        _report_stale_staging(root)
        inflight = _inflight_dir(root)
        try:
            entries = sorted(inflight.iterdir())
        except OSError:
            return  # no inflight dir — nothing to recover
        if not entries:
            return
        # A BlockingIOError reaching here is treated as the lock take:
        # marker-level failures are absorbed by the per-marker guard and
        # the git probes are subprocesses (the residual — stderr itself
        # set non-blocking — misreads as contention, which is harmless).
        try:
            with state_lock(root, nonblocking=True):
                _scan_inflight(root, entries)
        except BlockingIOError:
            print("gc: in-flight recovery skipped — another gc command "
                  "holds the state lock; it re-runs on the next mutating "
                  "keystroke.", file=sys.stderr)
    except BaseException as e:  # backstop: recovery must not brick keystrokes
        if isinstance(e, KeyboardInterrupt):
            raise
        if isinstance(e, OSError) and e.errno in _RO_ERRNOS:
            return  # contained session: .gc/ is ro — recovery is host work
        try:
            print("gc: WARNING — in-flight recovery failed (%s); markers "
                  "kept. Manual clear: rm -rf %s/<id>"
                  % (e, _display(_inflight_dir(root))), file=sys.stderr)
        except Exception:
            pass


def _scan_inflight(root, entries):
    """The locked half of recover_inflight — split out only to keep the
    caller's take/skip/backstop structure flat and readable; the caller's
    backstop owns every escape path. Precondition: `entries` was listed
    by the caller BEFORE the lock take (see the ordering comment there)."""
    # BYTES because this output becomes a PATH (`relative_to` below):
    # text mode's lossy backslashreplace would corrupt a non-UTF-8
    # instance path and make every marker permanently unresolvable
    # (F38).
    top_r = git(root, "rev-parse", "--show-toplevel", check=False,
                text=False)
    if top_r.returncode != 0:
        return
    # Newline only (r4 critique #6): a stripped trailing space makes
    # `relative_to` raise below and recovery silently no-op forever.
    top = os.fsdecode(top_r.stdout.rstrip(b"\n"))
    try:
        prefix = str(Path(root).resolve().relative_to(top))
    except ValueError:
        return
    if prefix == ".":
        prefix = ""
    for mdir in entries:
        if not mdir.is_dir():
            continue
        try:
            # In a contained session .gc/ is mounted read-only: this
            # "r+" open EROFSes and the marker is skipped silently —
            # the iterdir above succeeds on a ro mount.
            lock_f = open(mdir / "lock", "r+")  # host-io: gc-owned marker lock, liveness probe
        except OSError as e:
            if e.errno in _RO_ERRNOS:
                continue  # contained session — recovery is host work
            if not mdir.is_dir():
                # Renamed away by another tab's marker removal between
                # the iterdir snapshot and here — healthy, not tampering
                # (r2 critique, rederive #2's two-tab race).
                continue
            # ENOENT etc with the dir still present: a dir without an
            # openable lock is not a shape gc leaves behind.
            _warn_marker(mdir, "has no usable lock")
            continue
        try:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue  # a LIVE keystroke in another tab — untouchable
            _recover_one(root, prefix, mdir)
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            print("gc: WARNING — recovery of marker %s failed "
                  "(%s); it is kept. Manual clear: rm -rf %s"
                  % (_display(mdir.name), e, _display(mdir)),
                  file=sys.stderr)
        finally:
            lock_f.close()


# ---------------------------------------------------------------- stages ----

def stage_dir(task_dir, stage, state=None):
    if state is None:
        state = load_state(task_dir)
    return task_dir / "stages" / stage_dirname(state, stage)


def final_doc_path(task_dir, stage, state=None):
    if state is None:
        state = load_state(task_dir)
    return task_dir / "stages" / (stage_dirname(state, stage) + ".md")


def round_dir(task_dir, stage, n, state=None):
    """One round's directory — the only part of the task tree, besides
    shared/, that a contained session may write (D5). Its `rounds/` parent
    is mounted READ-ONLY in a contained session, which is what freezes
    prior rounds and refuses `mkdir r99`."""
    if n is None:
        # Backstop for has_open_round: a round-less task (patch lane) that
        # reaches here would otherwise TypeError on "r%d" % None.
        die("this task has no open round (stage '%s' is round-less) — "
            "there is no round directory to name" % stage)
    return stage_dir(task_dir, stage, state) / "rounds" / ("r%d" % n)


def round_doc_path(task_dir, stage, n, state=None):
    return AgentPath(round_dir(task_dir, stage, n, state) / "round.md",
                     "round doc")


# Subdirectories of shared/, created at `gc new`, by migration 0001 and by
# launch prep. Kept in one list so those three sites cannot drift — they
# already had, silently, before the constant existed.
#
#   proposals/           governance changes  -> gc promote
#   backlog-candidates/  future work         -> gc promote
#   inbox/               files the operator copies in from the host (bin/gc-drop-hint);
#                        git-ignored, never the task record
#   outbox/              what a session hands back to the operator (ui/check.py run
#                        folders: logs, reports, screenshots); git-ignored
#
# The first two are END-OF-TASK concerns, which is why shared/ is right for
# them: whether an idea deserves elevating to project or governance level is
# a question you answer once, knowing everything the task learned. inbox/ and
# outbox/ are here because shared/ is the one writable mount a host and the
# session see at the same path; inbox/ exists up front so that `cp` is all
# the operator runs, outbox/ so that a session's output is a folder they can
# open.
#
# AMENDMENTS ARE DELIBERATELY NOT HERE. They belong to the round that
# proposed them — see _ROUND_FILE_RES.
SHARED_SUBDIRS = ("proposals", "backlog-candidates", "inbox", "outbox")


def shared_dir(task_dir):
    """Cross-round, cross-stage task artifacts: facts.md, decisions.md, and
    the SHARED_SUBDIRS above. The second (and last) writable mount."""
    return Path(task_dir) / "shared"


def patch_log_path(task_dir):
    """The patch sessions' running record (GC-009): one dated entry per
    session, appended by the /gc-patch skill. Its existence on a closed
    task is what `gc status` reads as `· patched` (D3)."""
    return shared_dir(task_dir) / "patch-log.md"


def next_stage(state, stage):
    stages = task_stages(state)
    i = stages.index(stage)
    return stages[i + 1] if i + 1 < len(stages) else None


def has_handoff(text):
    """Takes the round doc's TEXT, not its path.

    Every one of these predicates used to re-open the file by name. Round
    close alone reopened the same name six times after validating it once —
    handoff check, two lints, the critique glob, the ledger delta and the
    promotion copy — with a work-repo checkpoint commit in the middle taking
    seconds on a real repo, while the container that owns the directory is
    still running. Reading once and passing text removes the re-decision
    instead of guarding it, which is the same lesson as the mount design one
    tier up (F31).

    Delegates to _has_section: a hand-rolled copy here used greedy DOTALL
    with no next-`##` lookahead, so an EMPTY Handoff passed the gate
    whenever any LATER section had content (review r3 S1) — a fail-open in
    the fail-open-elimination task. One predicate, one grammar.

    Two deliberate widenings come with sharing it, both narrower than the
    fail-open removed: the match is case-insensitive, and a decorated
    heading (`## Handoff — <phrase>`) is accepted. Heading TEXT does not
    count as content — see _has_section."""
    return _has_section(text, r"Handoff")


# The optional ordinal agents put in front of a section title — `## 10.
# Critique`, `## 9) Retro`, `## §9 Retro`. A frozen review round.md carried
# `## 10. Critique` and failed the approve-time lint at the operator's keystroke
# for the number alone, the same friction class as the `### Option`
# first-word rule (2026-09-07). Every H2 lint shares this prefix so the
# three regexes cannot drift on it.
H2_ORDINAL = r"(?:§?\d+[.):]?\s+)?"


def _has_section(text, title):
    """Is there a `## <title>` section with substantive CONTENT under it?

    `[^\\n]*\\n?` discards the rest of the heading LINE before the body is
    captured. Without it the heading's own text counted toward the
    threshold, so a decorated heading with an empty body passed every lint
    using this — `## Handoff — everything important is above.` cleared the
    gate with no handoff at all, and `## Test results (verbatim, output
    below)` cleared the build contract lint with no results (build r5
    critique-refute F2, reproduced). Decorated headings are house style
    here, so the fix skips the tail rather than re-anchoring with `\\s*$`,
    which would refuse them outright."""
    m = re.search(r"^##\s+%s%s\b[^\n]*\n?(.*?)(?=^##\s|\Z)"
                  % (H2_ORDINAL, title),
                  text, re.MULTILINE | re.DOTALL | re.IGNORECASE)
    return bool(m and len(re.sub(r"\s", "", m.group(1))) > 20)


# The promoted contract — what the next stage actually reads.
#
# A round doc has two parts. Everything ABOVE its `## Handoff` heading is the
# working record: recon, options, the paths dropped, the critique. Everything
# FROM that heading DOWN is the contract: the Handoff (marching orders) and
# the stage's contract sections, restated slim — plan, acceptance criteria,
# test results, the commit message. Promotion publishes the contract only;
# the record stays in the frozen round directory, readable on demand.
#
# Why: promotion used to copy the latest version WHOLE, so a next-stage
# session's mandatory read was the previous stage's entire reasoning — one
# scoping doc reached 372KB (~103k tokens) before any work started
# (gc-context-load-architecture). The Handoff is where the
# author distils, and it is already the one section every stage must have,
# so it is the boundary — no marker to remember, no per-stage heading list
# to keep in step with how agents actually name their sections.
#
# The LAST `## Handoff` heading is the boundary (a duplicate is noticed at
# close). Both predicates below share the H2 grammar with _has_section.
#
# TRANSITION RULE: a doc whose Handoff is its last H2 — nothing follows it —
# is the pre-split shape, where the contract sections sit above. Such a doc
# is promoted WHOLE (the old behaviour, exactly) with a notice, so no live
# round in either instance needs a v2 for the engine to move. A survey of
# 322 round/version/final docs across both instances (2026-09-11) found
# two with any H2 after the Handoff, neither a live contract.

_H2_HANDOFF_RE = re.compile(r"^##\s+%sHandoff\b[^\n]*$" % H2_ORDINAL,
                            re.MULTILINE | re.IGNORECASE)
_H2_ANY_RE = re.compile(r"^##\s+\S", re.MULTILINE)


def contract_start(data):
    """Where the promoted contract begins in a round doc's BYTES.

    Returns (start, n_handoffs, trailing_h2s):
      start        byte offset of the last `## Handoff` heading line, or
                   None when the doc has no Handoff heading at all;
      n_handoffs   how many Handoff H2s the doc has (>1 is noticed);
      trailing_h2s how many H2 headings FOLLOW the boundary — 0 means the
                   pre-split shape (see the transition rule above).

    Takes bytes and returns a byte offset so the caller can slice the
    original bytes: promotion is byte-exact (a stray non-UTF-8 byte in
    verbatim test output must survive), and text offsets do not map onto
    byte offsets once a decode has replaced anything. The grammar runs on
    a lossless `surrogateescape` decode — one regex spelling, shared with
    _has_section — and the offset is recovered by re-encoding the prefix
    the same way, which round-trips exactly."""
    text = data.decode("utf-8", "surrogateescape")
    heads = list(_H2_HANDOFF_RE.finditer(text))
    if not heads:
        return None, 0, 0
    last = heads[-1]
    trailing = len(_H2_ANY_RE.findall(text[last.end():]))
    start = len(text[:last.start()].encode("utf-8", "surrogateescape"))
    return start, len(heads), trailing


def contract_text(text):
    """The contract slice of a doc's TEXT for the lints — everything from
    the boundary down when the doc has the split shape, else the whole
    doc (transition rule). Text-only twin of contract_start so the lint
    and the promotion cannot disagree about which part is the contract."""
    heads = list(_H2_HANDOFF_RE.finditer(text))
    if not heads:
        return text
    last = heads[-1]
    if not _H2_ANY_RE.search(text[last.end():]):
        return text
    return text[last.start():]


def quoted_contract(data, handoff_file=False):
    """The contract slice of a doc's BYTES — the whole file when it is a
    handoff.md, else from its last `## Handoff` heading down — as
    BLOCKQUOTED text for embedding in a new round doc's frozen brief, or
    None when the doc has no Handoff heading.

    Why a blockquote: the slice starts with a `## Handoff` H2 and may carry
    `## Test results`, `## Plan`, `### Option` … — every heading the lints
    and the promotion boundary key on. Pasted verbatim into the NEW round
    doc, the prior Handoff would be found by has_handoff before the agent
    wrote its own, and promotion would slice from it. Prefixing every line
    with `> ` keeps the text readable as "quoted from the previous round"
    and makes none of it match `^##`. No heading shift, no fence
    awareness needed: a fence inside a blockquote is still a fence.

    Decoded with errors="replace": this is a COPY into an agent-editable
    brief, not the canonical contract — the exact bytes stay frozen in the
    round they came from, which the brief names."""
    start, _n, _trailing = contract_start(data)
    if start is None:
        return None
    if handoff_file:
        start = 0
    text = data[start:].decode("utf-8", "replace").rstrip("\n")
    return "\n".join(("> " + ln) if ln else ">" for ln in text.split("\n")) + "\n"


def promoted_contract(data, provenance, handoff_file=False):
    """(bytes to write as the stage's final doc, kind, n_handoffs).

    `kind` is "handoff" when `data` is a handoff.md (promoted whole under
    the header — the file IS the contract), "contract" when the tail from
    a round doc's Handoff down was promoted under the header, or "whole"
    when the transition rule kept the pre-split behaviour. `provenance`
    is the instance-relative path of the doc promoted, written into the
    header so the next stage knows where the working record is without
    anyone remembering to write the path into the Handoff."""
    if handoff_file:
        header = (
            "# Promoted contract\n\n"
            "_Promoted by `gc round close` from `%s`. The working record "
            "— recon, options, paths dropped, critique — is `round.md` "
            "beside it, frozen; read it on demand, never by default._\n\n"
            % provenance).encode("utf-8")
        return header + data, "handoff", contract_start(data)[1]
    start, n, trailing = contract_start(data)
    if start is None or trailing == 0:
        return data, "whole", n
    header = (
        "# Promoted contract\n\n"
        "_Promoted by `gc round close` from `%s`: everything from its "
        "`## Handoff` heading down. The working record above that heading "
        "— recon, options, paths dropped, critique — is frozen there; "
        "read it on demand, never by default._\n\n" % provenance
    ).encode("utf-8")
    return header + data[start:], "contract", n


ESCAPE_HATCH_MARKER = "Single obvious fix, because"
CRITIQUE_WAIVER_MARKER = "Critique waived, because"
NO_WITNESS_MARKER = "No witness, because"

# Per-stage artifact lints, checked by `gc round close --verdict approve`
# (and `--verdict next`, which closes a build slice).
# The gate physically refuses to stamp without the required shape — the
# system's own make-it-structural philosophy applied to design quality.
# Lints check SHAPE, not rigor: the operator's gate reading is the rigor check.
def next_round_number(stage_dir_path):
    """max+1 over the `rounds/rN` DIRECTORY names.

    The directories live in the read-only `rounds/` parent, so their names
    are not something a contained session can add to or delete; a round
    doc is. Counting round DOCS instead let a deleted (or never-written)
    round.md silently restart numbering onto a frozen round — the same
    silent-failure shape as the old glob returning [] under a changed
    layout (F6)."""
    highest = 0
    for d in Path(stage_dir_path).glob("rounds/r*"):
        m = _ROUND_DIR_NAME_RE.match(d.name)
        # Match on NAME regardless of type: a stray non-directory `r3` must
        # still consume the number 3 rather than let the next round collide
        # with it.
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def lint_open_round(task_dir, state):
    """(problems, round_doc) for the task's CURRENT round, judged the way
    `gc round close --verdict approve` will judge it: reasoning lints on
    round.md, contract lints on the latest version, with the round's
    critique evidence. The contract lints run on `handoff.md` when the
    round has one (else on the latest version's Handoff tail) — it stays
    writable through the gate, so a gate-open pass does not stop it being
    revised after. Two callers share it so they cannot drift:
    `gc lint <task>` (on demand) and the hook's gate-open arm (when
    gate.md is created, while round.md is still editable). The close
    keeps its own hardened read path; the predicate is the same function.

    Missing round.md is reported as a problem, not raised: both callers
    want a sentence, and a gate opened over no doc is the worst shape."""
    stage, rnd = state["stage"], state["round"]
    rd_p = round_dir(task_dir, stage, rnd, state)
    round_doc = round_doc_path(task_dir, stage, rnd, state)
    if not round_doc.is_file():
        return (["no round doc yet at %s — write it before opening the gate"
                 % round_doc], round_doc)
    round_text = round_doc.text()
    evidence = critique_evidence_files(rd_p)
    problems = lint_round_doc(stage, round_text, sections="reasoning",
                              evidence=evidence)
    source, is_handoff = contract_source(rd_p)
    if is_handoff:
        contract_text_ = source.text()
    else:
        contract_text_ = (round_text if source is None or source == round_doc
                          else source.text())
        # A round doc with no Handoff tail is the new shape, and the new
        # shape keeps its contract in handoff.md — which must exist before
        # the gate opens, because the gate conversation is ABOUT it. A doc
        # that still carries the tail is the older shape and opens as it
        # always did.
        if not _H2_HANDOFF_RE.search(contract_text_):
            problems.append(
                "no handoff.md — draft the contract (`## Handoff` first, "
                "then this stage's contract sections) in %s before opening "
                "the gate; it stays writable through the conversation and "
                "is what approval promotes" % (rd_p / "handoff.md"))
    problems += lint_round_doc(stage, contract_text_, sections="contract")
    return problems, round_doc


def latest_version(round_dir_p):
    """The latest doc for a round — the highest v<K>.md, else round.md (v1),
    else None if not even round.md exists yet.

    round.md ranks below every v<K>.md, so a single max() over the globs
    picks the operative doc. This was `round_versions(...)[-1]`, but the full
    ordered list it built had exactly one caller wanting exactly the last
    element (review r2 collapse)."""
    round_dir_p = Path(round_dir_p)
    best = None  # (rank, path); round.md is rank 0, v<K> is rank K
    main = round_dir_p / "round.md"
    if main.exists():
        best = (0, main)
    for p in round_dir_p.glob("v*.md"):
        m = _VERSION_FILE_RE.match(p.name)
        if m and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), p)
    if best is None:
        return None
    return AgentPath(best[1], "round doc" if best[0] == 0 else "version doc")


def handoff_doc(round_dir_p):
    """The round's contract file — `## Handoff` first, then the stage's
    contract sections — as a guarded AgentPath (agent space: read once,
    links refused)."""
    return AgentPath(Path(round_dir_p) / "handoff.md", "handoff doc")


def contract_source(round_dir_p):
    """(doc, is_handoff_file): where this round's CONTRACT is read from.
    handoff.md when it exists — the whole file is the contract — else the
    latest version (round.md if none), whose tail from `## Handoff` down is
    the contract (the older shape, still honoured). None when the round has
    no doc at all. One answer for the close, the gate-open lint, status,
    rework and reopen, so none of them can disagree about which file the
    operator is approving."""
    h = handoff_doc(round_dir_p)
    if h.exists():
        return h, True
    latest = latest_version(round_dir_p)
    return (latest, False) if latest is not None else (None, False)


def gate_doc(round_dir_p):
    """Path to the round's gate.md (existence not required)."""
    return AgentPath(Path(round_dir_p) / "gate.md", "gate doc")


def critique_evidence_files(round_dir_p):
    """Critic sub-agents write their raw reports beside the round doc as
    critique-<lens>.md — the audit trail behind the author's adopt/rebut
    summary. Takes the round DIRECTORY: the one caller (round close) already
    holds it, and the old `doc_path.name != "round.md"` guard was dead code —
    that caller only ever passed round.md (review r2 collapse).

    Plain-file hygiene, not an AC9 guard. Nothing ever OPENS a critique file:
    this list is consumed for truthiness by the lint and for `.name` by one
    print. So a symlink here cannot leak host content, hang gc, or reach the
    promoted contract — and a session that wanted a fake green gate would just
    write a real file named critique-anything.md, since the lint counts names
    and never content."""
    round_dir_p = Path(round_dir_p)
    return [AgentPath(p, "critique evidence")
            for p in sorted(p for p in round_dir_p.glob("critique-*.md")
                            if p.is_file() and not p.is_symlink())]


def lint_round_doc(stage, text, sections="all", evidence=()):
    """Return list of problems (empty = passes). Takes the doc's TEXT and
    the already-gathered critique `evidence` — see has_handoff for why these
    predicates no longer re-open paths themselves.

    `evidence` defaults to EMPTY, which means "no critic reports found", so
    a caller that omits it and asks for the reasoning sections gets the
    critique-evidence complaint. That is fail-closed and deliberate on a
    gate-blocking predicate, but it is not "behaves as before" — callers
    must gather evidence with `critique_evidence_files` and pass it.

    `sections` picks which families to check — the round-versioning model
    splits them:
      'reasoning' — Options/discards or escape hatch; Critique + evidence /
                    waiver; Witness consults. Lives in round.md (v1) where the
                    thinking is done — so a round that produced a v2 keeps its
                    Witness consults in round.md, not in the version.
      'reasoning' also carries Retro and Try-out (review) — the record,
                    not the contract.
      'contract'  — Test results (build); Try-out (plan, design, spike). Lives in
                    handoff.md when the
                    round has one, else in the latest version's CONTRACT
                    slice from `## Handoff` down (see contract_start); a
                    section above the Handoff is not promoted, so it does
                    not satisfy the lint.
      'all'       — both (single-doc rounds)."""
    problems = []
    do_reasoning = sections in ("reasoning", "all")
    do_contract = sections in ("contract", "all")
    if do_reasoning and stage in ("design", "plan"):
        # An H3 whose text CONTAINS the word Option, any case — "### Chain
        # option 1" and "### Shape option A" are how agents actually name
        # them, and the old first-word match refused both at the operator's close
        # keystroke, after the freeze. Shape, not rigor: the count is the
        # evidence that alternatives got ink, whatever the heading says.
        n_options = len(re.findall(r"^###\s+.*\boption\b", text,
                                   re.MULTILINE | re.IGNORECASE))
        m_opt = re.search(r"^##\s+%sOptions\b(.*?)(?=^##\s|\Z)" % H2_ORDINAL, text,
                          re.MULTILINE | re.DOTALL | re.IGNORECASE)
        escape = bool(m_opt and ESCAPE_HATCH_MARKER.lower() in m_opt.group(1).lower())
        if n_options < 2 and not escape:
            problems.append(
                "needs >=2 '### Option ...' headings (an H3 whose text "
                "contains the word Option), or the literal escape hatch "
                "'%s ...'" % ESCAPE_HATCH_MARKER)
        if n_options >= 2 and not _has_section(text, r"Paths considered and dropped"):
            problems.append("needs a substantive '## Paths considered and "
                            "dropped' section — the discards are half the value")
    # Contract-family sections must sit IN the contract — from the Handoff
    # down — because that is all promotion publishes and all the next stage
    # reads. On a pre-split doc (Handoff last) the slice is the whole doc,
    # so the check reads exactly as it did before the split.
    contract = contract_text(text) if do_contract else text
    if do_contract and stage == "build":
        if not _has_section(contract, r"Test results"):
            problems.append(
                "needs a substantive '## Test results' section (commands "
                "run + actual outcomes, failures verbatim)%s"
                % (" BELOW the '## Handoff' heading — the contract is "
                   "everything from the Handoff down, and it is all the "
                   "review stage reads" if _has_section(text, r"Test results")
                   else ""))
    if do_contract and stage in ("plan", "design", "spike"):
        # What the operator will try at review, decided here so review does
        # not relitigate it; "not applicable, because …" is a body like any
        # other — no marker (GC-013 D1). A spike's contract replaces the
        # plan's as build's, so it carries the line forward (GC-014 D14).
        if not _has_section(contract, r"Try-out"):
            problems.append(
                "needs a substantive '## Try-out' section in the contract: "
                "what the operator will try at review, or 'not applicable, "
                "because …'")
    if do_reasoning and stage == "review":
        # Retro is process lessons for the operator and the playbooks — the
        # record, not the contract: nobody downstream of a review needs it
        # (2026-09-13). Checked on round.md with the other reasoning
        # sections.
        if not _has_section(text, r"Retro"):
            problems.append("needs a substantive '## Retro' section (process "
                            "lessons -> playbook/domain proposals)")
        # The record that the try-out ran: the operator's words verbatim,
        # or why it did not apply (GC-013 D2).
        if not _has_section(text, r"Try-out"):
            problems.append("needs a substantive '## Try-out' section (the "
                            "operator's try-out feedback verbatim, or 'not "
                            "applicable, because …')")
    if do_reasoning:
        m_crit = re.search(r"^##\s+%sCritique\b(.*?)(?=^##\s|\Z)" % H2_ORDINAL, text,
                           re.MULTILINE | re.DOTALL | re.IGNORECASE)
        waived = bool(m_crit and CRITIQUE_WAIVER_MARKER.lower() in m_crit.group(1).lower())
        if not _has_section(text, r"Critique"):
            problems.append(
                "needs a substantive '## Critique' section: fresh-context critics "
                "were spawned, their findings listed, each adopted or rebutted in "
                "writing — or the literal waiver '%s X' (the operator rules on it at the "
                "gate). 'Author believes done' triggers critique, not close."
                % CRITIQUE_WAIVER_MARKER)
        elif not waived and not evidence:
            problems.append(
                "critique has no evidence files: critics write their raw reports "
                "to rounds/r<N>/critique-<lens>.md as their final act (the audit "
                "trail behind your adopt/rebut summary). Spawn real critics, or "
                "waive explicitly: '%s X'." % CRITIQUE_WAIVER_MARKER)
        # Unconditional, like Critique above: the round states what it did
        # with its predecessor either way. A round with no witness declares
        # that in one line, so there is no state to consult here and no
        # "only if a witness exists" branch to keep in step with state.yaml.
        # `[^\n]*\n?` discards the rest of the HEADING LINE before the body
        # is captured, exactly as _has_section does. Without it the heading's
        # own text is part of the body, so `## Witness consults — No witness,
        # because r1` with a completely empty section passed — the same defect
        # _has_section's docstring records being fixed at build r5, re-added
        # here by copying the shape of the Critique waiver above, which does
        # not have this problem because it gates only the EVIDENCE check and
        # still runs _has_section first (build r1 critique-verify F2).
        m_wit = re.search(
            r"^##\s+%sWitness consults\b[^\n]*\n?(.*?)(?=^##\s|\Z)" % H2_ORDINAL,
            text, re.MULTILINE | re.DOTALL | re.IGNORECASE)
        # The marker bypasses the length floor, like the escape hatch bypasses
        # the option count. Without it the honest one-liner is REFUSED: the
        # floor is >20 non-whitespace characters and a bare no-witness
        # declaration lands right on it, so the shortest true answer failed
        # the approve close of every task's first round while the message
        # talked about sections (build r1 critique-refute F2, measured).
        # Requiring a reason after "because" is the point: it separates a
        # first round from a capture miss from a degraded consult.
        declared = False
        if m_wit:
            after = re.split(re.escape(NO_WITNESS_MARKER), m_wit.group(1),
                             maxsplit=1, flags=re.IGNORECASE)
            # The marker must be followed by a word — the sentence has to be
            # FINISHED, which is the whole point of choosing "…, because"
            # over a bare "no witness". Deliberately not a character count:
            # the marker is 17 non-whitespace characters and the floor it
            # exists to bypass is 20, so ANY count of 4 or more makes this
            # branch unreachable — it can then only accept documents
            # `_has_section` was going to accept anyway. A first attempt
            # asked for ten and was exactly that dead branch: `declared =
            # False` left the suite at 883/0 (build r1 critique-contract F1).
            # Whether the reason is any GOOD is a gate question, not a
            # length; the lint's job here is to catch the sentence that was
            # started and never finished.
            declared = (len(after) == 2 and bool(re.search(r"\w", after[1])))
        if not declared and not _has_section(text, r"Witness consults"):
            problems.append(
                "needs a '## Witness consults' section: the read-back of the "
                "inherited findings and what it corrected, the divergence "
                "check before close — or, for a round with no witness, the "
                "literal declaration '%s <which case>': finish the sentence "
                "in your own words, naming the case (CLAUDE.md '## Witness "
                "sessions' lists the cases seen so far; the list is open)."
                % NO_WITNESS_MARKER)
    return problems
