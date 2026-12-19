#!/usr/bin/env python3
"""Ground Control migration runner — versioned, sequential, dumb.

Run as a SUBPROCESS by `gc update --finish` immediately after it commits
the reviewed release (and by `gc update` when a finish by plain `git
commit` left them pending), never as a function call: `cmd_update` is
executed by an interpreter that parsed bin/gc BEFORE the release replaced
it, so migration code arriving with it cannot run in that same invocation
as a call (F24). A fresh interpreter is what lets the finish migrate in
the same keystroke — the whole point, because updating without migrating
leaves the installed instance broken (D1); until then every command but
`gc update`, `gc help` and `gc witness` refuses the unmigrated tree.

Versioning is deliberately dumb: sequential integers, one file per
migration in lib/migrations/, no semver, no compatibility matrix.

Usage: python3 lib/migrate.py <instance-root> [--dry-run]
"""
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gclib  # noqa: E402

MARK_NAME = "migrations.yaml"
_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.py$")


class Report:
    """What a migration DID, so `gc update` can be clear-eyed about whether
    the change lost fidelity (D1: preservation is REPORTED, not enforced —
    one user, early project; enforcement is more code and becomes correct
    when there are other users).

    There is no content-hash comparison across a move, deliberately. The
    first version hashed each file before `rename` and after — but a rename
    changes the directory entry, not the data, so both hashes read the SAME
    bytes and the check could not fire under any input. It answered D1's
    fidelity question with a constant. A rename is also atomic: it happens
    or it does not, so there is no half-moved state to detect.

    Files NOT migrated are the thing that actually costs fidelity, and they
    come in three kinds that deserve different volume:

      ok          nothing to do — the destination already holds identical
                  content. Informational; no decision needed.
      attention   left alone because the migration would not guess: a
                  symlink, an unrecognised name, a stray directory. These
                  stay at paths the new layout refuses writes to, so they
                  need a human eventually.
      CONFLICT    both the source and destination exist and their content
                  DIFFERS. Two versions of one artifact and no safe way to
                  pick — the git-merge-conflict case. Blocks the run.

    Collapsing these under one "left in place" label was the reporting bug:
    a benign duplicate and an unresolvable conflict read identically."""

    def __init__(self, dry_run=False):
        # dry_run lives on the Report, not threaded through every move/add
        # call: it was passed to the constructor by the runner AND to each
        # mutator AND through every migration's own signature — seven sites
        # for one flag, plus a comment asking migration authors to remember
        # to forward it (review r2 collapse).
        self.dry_run = dry_run
        self.moved = []      # (src, dest)
        self.added = []      # dest
        self.edited = []     # (path, why) — content rewritten in place
        self.ok = []         # (src, why) — benign, no action needed
        self.attention = []  # (src, why) — needs a human, does not block
        self.conflicts = []  # (src, dest) — needs a decision, BLOCKS
        self._claimed = {}   # dest -> first src, so a dry run sees the
                             # destination a PRIOR move in this same run
                             # would have occupied (r3 critique, finding 2)

    @staticmethod
    def _symlink_escape(dest):
        """The ONE symlink rule for every destination migrate writes, move
        or create: return a reason string if writing `dest` would cross a
        link, else None.

        A destination is unsafe if its final component is a symlink OR any
        ancestor is — `rename`/`mkdir(parents=True)` follow a symlinked
        parent and deposit the artifact OUTSIDE the instance while the
        report says `moved`/`added` (reproduced by the r3 refute and verify
        critics, one write-path apart). This lived inline in `move`, then
        again in `add`, then the same class survived in whichever path the
        last fix missed — so the rule is a single predicate now, and both
        mutators (and any future one) go through it. Strict `resolve()`
        comparison is safe because every path here derives from a resolved
        instance root (`main` resolves argv[0]), so any inequality means a
        link below the root."""
        if Path(dest).is_symlink():
            return "%s is a symlink — not followed" % Path(dest).name
        parent = Path(dest).parent
        if parent != parent.resolve():
            return ("directory %s is (or is under) a symlink — not followed"
                    % parent.name)
        return None

    def move(self, src, dest):
        # `Path.rename` REPLACES an existing destination silently on POSIX.
        # Reproduced: a tree with an already-migrated `rounds/r1/round.md`
        # and a stale flat `rounds/r1.md` beside it ends up with the STALE
        # content, reported as `moved`.
        #
        # Not hypothetical. It needs a half-migrated tree, and an update
        # merges the release BEFORE migrating, so a branch carrying
        # old-layout artifacts reintroduces flat names beside migrated
        # directories.
        # The guard lives here rather than in each migration so every future
        # one inherits it.
        escape = self._symlink_escape(dest)
        if escape:
            self.attention.append((src, "destination " + escape))
            return
        # Who already holds dest? In a REAL run a prior migration's file (or a
        # prior move THIS run, which really renamed onto dest, so dest.exists()
        # is True). In a DRY run nothing was renamed, so dest.exists() is False
        # but `_claimed` remembers the source a prior move would have put there
        # — the `r01.md` beside `r1.md` case, where without this the preview
        # said "both moved" while the real run blocks (r3 critique, finding 2).
        # Either way the question is identical, and it is where hashing earns
        # its keep — two real files, two paths: same content is a leftover to
        # delete (ok); different is two versions of one artifact, a CONFLICT.
        occupant = dest if dest.exists() else self._claimed.get(dest)
        if occupant is not None:
            if src.is_file() and occupant.is_file() and _sha(src) == _sha(occupant):
                self.ok.append(
                    (src, "already at %s with identical content; this copy is "
                          "a leftover and is safe to delete" % dest.name))
            else:
                self.conflicts.append((src, dest))
            return
        if not self.dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dest)
        self._claimed[dest] = src
        self.moved.append((src, dest))

    def add(self, p):
        # The CREATE side of the SAME rule as move, through the SAME
        # predicate: mkdir(parents=True) follows a symlinked ancestor and
        # builds the tree OUTSIDE the instance while the report prints an
        # in-instance path (r3 verify critic, fixture G). The mkdir lives
        # here, not in each migration, so every future one inherits it.
        escape = self._symlink_escape(p)
        if escape:
            self.attention.append((p, "destination " + escape))
            return
        if not self.dry_run:
            Path(p).mkdir(parents=True, exist_ok=True)
        self.added.append(p)

    def edit(self, path, new_text, why):
        # The CONTENT-EDIT side of the same rule, through the same
        # predicate (GC-006). Performs the write exactly as move/add
        # perform theirs: honors dry_run internally and routes the
        # symlink-escape guard — a migration never touches report.dry_run
        # or writes a file itself. The final-component symlink case is
        # caught by _symlink_escape's first arm (an edit "destination" is
        # the file, and writing through a link deposits content outside
        # the instance while the report says `edited`).
        escape = self._symlink_escape(path)
        if escape:
            self.attention.append((path, "destination " + escape))
            return
        if not self.dry_run:
            # Atomic like move's rename: an interrupted run must never
            # leave a truncated governance file behind.
            gclib._atomic_write_text(Path(path), new_text)
        self.edited.append((path, why))

    def needs_attention(self, p, why):
        self.attention.append((p, why))

    def print(self, root, prefix=""):
        for src, dest in self.moved:
            print("%s  moved     %s -> %s" % (prefix, _rel(root, src), _rel(root, dest)))
        for p in self.added:
            print("%s  added     %s" % (prefix, _rel(root, p)))
        for p, why in self.edited:
            print("%s  edited    %s  (%s)" % (prefix, _rel(root, p), why))
        for p, why in self.ok:
            print("%s  ok        %s  (%s)" % (prefix, _rel(root, p), why))
        for p, why in self.attention:
            print("%s  ATTENTION %s  (%s)" % (prefix, _rel(root, p), why))
        for src, dest in self.conflicts:
            print("%s  CONFLICT  %s\n%s            and %s\n%s            both "
                  "exist and differ — neither was touched"
                  % (prefix, _rel(root, src), prefix, _rel(root, dest), prefix))
        print("%s  %d moved, %d added, %d edited, %d ok, %d needing "
              "attention, %d conflicts"
              % (prefix, len(self.moved), len(self.added), len(self.edited),
                 len(self.ok), len(self.attention), len(self.conflicts)))
        if self.attention:
            # Two buckets share the row kind and not the advice. The
            # sentence below was written for files that EXIST (symlinks,
            # unrecognised names, stray directories — the docstring's own
            # definition); 0003's S5 routes an ABSENT prerequisite through
            # the same list, and "move or delete it by hand" is impossible
            # advice about a file that is not there (GC-008 build r2
            # critique, refute F5). Keyed on existence rather than a second
            # bucket: the row already carries the per-file remedy.
            present = [p for p, _ in self.attention
                       if Path(p).exists() or Path(p).is_symlink()]
            absent = len(self.attention) - len(present)
            if present:
                print("%s  ⚠ %d file(s) were NOT migrated. They stay at "
                      "paths the new layout does not recognise, where "
                      "writes are refused rather than silently allowed — "
                      "move or delete them by hand." % (prefix, len(present)))
            if absent:
                print("%s  ⚠ %d expected file(s) are ABSENT. A migration "
                      "creates nothing it would have to guess at; each row "
                      "above names what to create." % (prefix, absent))
        if self.conflicts:
            print("%s  ✗ %d CONFLICT(S). Two versions of the same artifact "
                  "exist and this cannot choose between them. Compare the "
                  "pairs above, keep one, delete the other, then re-run "
                  "`gc update`."
                  % (prefix, len(self.conflicts)))


def _sha(p):
    """Content hash. Used ONLY to compare two real files that both exist —
    never across a rename, where it would be the same bytes twice."""
    import hashlib
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _rel(root, p):
    try:
        return str(Path(p).relative_to(root))
    except ValueError:
        return str(p)


def mark_path(root):
    return Path(root) / ".gc" / MARK_NAME


def applied_level(root):
    """Highest migration id recorded as RUN, or 0.

    Two separate questions, and only the first was written down before.

    Mark vs PRESENCE-detection (D1's argument): the mark records what has
    EXECUTED, not what is on disk. Presence-of-file conflates "I have the
    code" with "I ran the code", so a `git pull` outside `gc update`, an
    interrupted run or a half-failed migration would mark a migration
    applied that never ran — a silent skip, the outcome this framework
    exists to surface.

    Mark vs NOTHING (the question r1's critique actually asked, and the
    reason these ~35 lines earn their place): without it `pending` is never
    empty, so every `gc update` reaches the live-bindings hard refusal and
    updating becomes impossible while any session is bound. Verified by
    neutering this function to `return 0` — the suite goes red on exactly
    that case.

    The mark is deliberately conservative, so a migration CAN run twice.
    That is not free: `Report.move` refuses an existing destination rather
    than trusting each migration to be idempotent, because a half-migrated
    tree is precisely what an interrupted run leaves behind."""
    p = mark_path(root)
    if not p.is_file():
        return 0
    try:
        import yaml
        data = yaml.safe_load(p.read_text()) or {}
        return int(data.get("applied") or 0)
    except Exception:
        return 0


def record(root, level, dry_run=False):
    if dry_run:
        return
    import yaml
    p = mark_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# Managed by gc — highest migration id applied to this\n"
                 "# instance. Written only by lib/migrate.py.\n"
                 + yaml.safe_dump({"applied": level}, sort_keys=False))


def discover(engine_root):
    """[(id, name, module_path)] for lib/migrations/NNNN_*.py, in order."""
    out = []
    d = Path(engine_root) / "migrations"
    if not d.is_dir():
        return out
    for p in sorted(d.iterdir()):
        m = _MIGRATION_RE.match(p.name)
        if m:
            out.append((int(m.group(1)), p.stem, p))
    return out


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def live_bindings(root):
    """Sessions still bound — a hard error, not a warning.

    A running session holds paths that migration is about to move, and a
    contained one has them as MOUNTS, which do not follow a rename. Listing
    the sessions is the actionable part."""
    return gclib.load_bindings(root)


def bound_sessions_refusal(bindings, unmigrated, header):
    """The 'sessions are still bound' refusal, with a remedy that RUNS.

    The old text said "close them" — but exiting a session never clears
    its binding (only `gc bind --force` and round close do), and which
    command works depends on the tree. On a tree that is already
    UNMIGRATED the dispatch guard in bin/gc refuses every keystroke but
    update/help, `gc bind --force` included: naming it there is naming
    the one command the refusal's own precondition has disabled, and the
    only exit is the file itself. That is why `gc update` now asks this
    question BEFORE its merge, while the tree is still migrated and the
    keystroke still works (backlog: gc-update-locks-out-its-own-unbinding)."""
    lines = [header]
    for sid, b in sorted(bindings.items()):
        lines.append("  %s  %s/%s" % (sid, b.get("task"), b.get("stage")))
    lines.append("A live session holds paths a migration moves (a contained "
                 "one holds them as MOUNTS, which do not follow a rename). "
                 "Exiting a session does NOT clear its binding.")
    if unmigrated:
        lines.append("This tree already has migrations pending, so `gc bind "
                     "--force` is refused here by the unmigrated-tree guard. "
                     "Delete the entries above from .gc/bindings.yaml by "
                     "hand, then re-run `gc update`.")
    else:
        lines.append("Clear each binding, then re-run `gc update`:")
        for sid, b in sorted(bindings.items()):
            lines.append("  gc bind %s %s --force" % (b.get("task"), b.get("stage")))
    return "\n".join(lines)


def main(argv):
    if not argv:
        print("usage: migrate.py <instance-root> [--dry-run]", file=sys.stderr)
        return 2
    root = Path(argv[0]).resolve()
    dry_run = "--dry-run" in argv[1:]
    engine_root = Path(__file__).resolve().parent

    pending = [(i, n, p) for i, n, p in discover(engine_root)
               if i > applied_level(root)]
    if not pending:
        print("migrations: up to date (applied through %d)" % applied_level(root))
        return 0

    bindings = live_bindings(root)
    if bindings and not dry_run:
        # Reached here, the tree is by definition unmigrated (migrations
        # are pending), so the remedy is the by-hand one — see the helper.
        print(bound_sessions_refusal(
            bindings, unmigrated=True,
            header="migrations: REFUSING — %d session(s) are still bound:"
            % len(bindings)), file=sys.stderr)
        return 1

    print("migrations: %d pending%s" % (len(pending),
                                        " (DRY RUN — nothing is written)"
                                        if dry_run else ""))
    for mid, name, path in pending:
        mod = _load(path)
        print("\n%04d %s — %s" % (mid, name, getattr(mod, "DESCRIPTION", "")))
        report = Report(dry_run)
        try:
            mod.migrate(root, report)
        except Exception as e:
            report.print(root, prefix="   ")
            print("migrations: %04d FAILED: %s" % (mid, e), file=sys.stderr)
            print("The applied mark is NOT advanced, so re-running `gc "
                  "update` retries this migration. Migrations are written to "
                  "be idempotent — a partial run is safe to repeat.",
                  file=sys.stderr)
            return 1
        report.print(root, prefix="   ")
        if report.conflicts:
            # A conflict BLOCKS, the way a merge conflict does: two versions
            # of one artifact exist and only a human can choose. The mark is
            # NOT advanced, so `gc update` retries after the resolution
            # rather than declaring itself done over the top of it. Safe to
            # retry — everything that did move is already moved, and
            # Report.move refuses a destination that now exists.
            print("migrations: %04d BLOCKED by %d conflict(s) — resolve the "
                  "pairs listed above and re-run `gc update`. The applied "
                  "mark was not advanced, so nothing is skipped."
                  % (mid, len(report.conflicts)), file=sys.stderr)
            return 1
        record(root, mid, dry_run=dry_run)
    print("\nmigrations: %s through %04d"
          % ("would apply" if dry_run else "applied", pending[-1][0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
