"""Instance-tree knowledge — root validation and domain/project
enumeration. Deliberately thin: this is the ONLY
srv module that knows the tree's shape, and it knows no kind semantics.

Everything here rides gclib where gclib exports the question
(find_root's marker triple); the one glob gclib does not export —
domain/project enumeration — is mirrored here and nowhere else.
"""
from pathlib import Path

from . import _LIB  # noqa: F401
import gclib


def validate_root(path):
    """The marker-triple check (CLAUDE.md + domains/ + bin/gc-hook) for an
    explicitly passed --root, same test gclib.find_root walks for. Returns
    the resolved Path or raises ValueError naming what is missing."""
    p = Path(path).resolve()
    missing = [m for m, ok in (
        ("CLAUDE.md", (p / "CLAUDE.md").is_file()),
        ("domains/", (p / "domains").is_dir()),
        ("bin/gc-hook", (p / "bin" / "gc-hook").is_file()),
    ) if not ok]
    if missing:
        raise ValueError(
            "%s is not a ground-control instance root (missing: %s)"
            % (p, ", ".join(missing)))
    return p


def find_root(start=None):
    """gclib's upward marker walk, re-exported so callers outside srv
    never import gclib directly for it."""
    return gclib.find_root(start)


def iter_projects(root):
    """Yield (domain_name, project_name, project_dir) for every project.
    The one mirrored glob (design §2: lib/gclib.py exports task iteration
    but not domain/project enumeration)."""
    for p in sorted(Path(root).glob("domains/*/projects/*")):
        if p.is_dir():
            yield p.parent.parent.name, p.name, p


def project_dir(root, domain, project):
    """The project directory for URL path segments, or None. Existence-
    checked against the same glob shape (never joined blind — the
    segments come from URLs)."""
    for seg in (domain, project):
        if not seg or "/" in seg or seg in (".", ".."):
            return None
    p = Path(root) / "domains" / domain / "projects" / project
    return p if p.is_dir() else None


def require_projects(root):
    """Fail-loud guard for launch (critique FM-M4): the empty template
    repo itself resolves as a root — a server pointed there would render
    a convincing empty UI over nothing. Returns the non-empty project
    list or raises ValueError."""
    projects = list(iter_projects(root))
    if not projects:
        raise ValueError(
            "%s contains no domains/*/projects/* — this looks like an "
            "empty template checkout, not a working instance" % root)
    return projects
