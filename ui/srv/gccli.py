"""Create — shelled out to `gc backlog add`, never hand-rolled (D12).

Item creation is engine behaviour (file layout, frontmatter defaults,
the checkpoint commit): the UI adds no second implementation of it. The
server invokes `<root>/bin/gc backlog add` by ABSOLUTE path with
--project always explicit, then splices the user's body text into the
file gc made, through the same locked write path as every other edit.

Env sensitivity, answered per the build playbook: the subprocess
inherits the server's environment unchanged. The call means "create a
backlog item as the person who launched this server" — gc's commit
identity, PATH-resolved python3 and git config are exactly that
person's shell, which is the same semantics as typing the command. No
scrubbing, no injection.

Partial failure is REPORTED, never rolled back: if gc succeeded (item
exists, checkpoint committed) but the body splice failed, the response
says so and names the committed file — undoing a commit is the
operator's keystroke, not ours.
"""
import re
import subprocess

from . import write
from . import _LIB  # noqa: F401
from .kinds import backlog
import gclib

TIMEOUT = 60  # seconds; a wedged gc must not pin a request thread

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

_H1_RE = re.compile(r"(?m)^#[ \t]+\S")


class CreateError(Exception):
    """gc refused or failed — message carries its output verbatim."""

    def __init__(self, message, partial_path=None):
        super().__init__(message)
        self.partial_path = partial_path


def create(root, project_dir, project_ref, name, title,
           priority=None, lane=None, body=None):
    """Create one backlog item. Returns {"key", "sha"}. Raises
    CreateError (gc failed, or body splice failed post-commit) and
    write.RefusedWrite (bad inputs, refused before gc runs).

    `project_ref` is `<domain>/<project>`: gc's --project names one
    project exactly that way, so a project name two domains share still
    creates where the operator is looking."""
    if not NAME_RE.match(name or ""):
        raise write.RefusedWrite(
            "item name must be kebab-case (%r is not)" % (name,))
    if not (title and title.strip()):
        raise write.RefusedWrite("a title is required")

    # The WHOLE create runs under the write lock — existence check,
    # subprocess, body splice — or two tabs creating one name both pass
    # the check (critique r1 N3: the module's own one-lock thesis).
    # The lock is held across the gc run; a concurrent edit waits, and
    # that is correct for a single-operator tool.
    with write.WRITE_LOCK:
        # The engine's own cross-folder finder, so the pre-check is never
        # narrower than gc's clash guard (review r1 brief item 6).
        bdir = backlog.backlog_dir(project_dir)
        clash = gclib.find_backlog_item(bdir, "%s.md" % name)
        if clash is not None:
            raise write.RefusedWrite("backlog/%s already exists"
                                     % clash.relative_to(bdir).as_posix())
        target = backlog.item_path(project_dir, name)

        cmd = [str(root / "bin" / "gc"), "backlog", "add", name,
               "--project", project_ref, "--title", title.strip()]
        if priority:
            cmd += ["--priority", priority]
        if lane:
            cmd += ["--lane", lane]

        try:
            proc = subprocess.run(
                cmd, cwd=str(root), capture_output=True, text=True,
                timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise CreateError(
                "gc backlog add timed out after %ds — check the working "
                "tree before retrying" % TIMEOUT)
        if proc.returncode != 0:
            raise CreateError(
                "gc backlog add failed (exit %d)\nstdout:\n%s\nstderr:\n%s"
                % (proc.returncode, proc.stdout, proc.stderr))
        if not target.is_file():
            raise CreateError(
                "gc backlog add reported success but backlog/%s.md does "
                "not exist\nstdout:\n%s" % (name, proc.stdout))

        # Body splice — same locked path as every other edit. The H1
        # backstop (V3): the item's display label is its H1, so a body
        # without one gets `# <title>` prepended.
        final_body = (body or "").strip("\n")
        if not _H1_RE.search(final_body):
            final_body = ("# %s\n\n%s"
                          % (title.strip(), final_body)).rstrip()
        try:
            _, sha = write.read_current(target)
            new_sha = write.update(target, sha, {}, body=final_body + "\n")
        except Exception as e:
            raise CreateError(
                "item created and committed by gc as backlog/%s.md, but "
                "writing its body failed (%s) — the file exists without "
                "your text; edit it in the item view" % (name, e),
                partial_path=str(target))
        return {"key": name, "sha": new_sha}
