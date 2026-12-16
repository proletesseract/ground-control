"""The tasks kind adapter — the walking skeleton's second kind (AC13).

Read-only by design: tasks advance by the operator's gc keystrokes,
never by the UI. Exists to prove the kind contract generalizes — a browsable
list + detail via the same read_collection/read_item shape, state read
through gclib.load_state.
"""
from pathlib import Path

from .. import write
from .. import _LIB  # noqa: F401
import gclib


def read_collection(project_dir):
    items = []
    for task_dir in sorted(Path(project_dir).glob("tasks/*")):
        if not (task_dir / "state.yaml").is_file():
            continue
        items.append(_read_one(task_dir))
    sig = write.sha256_text(
        "\n".join("%s %s" % (i["key"], i["sha"]) for i in items))
    return {"items": items, "sig": sig}


def read_item(project_dir, key):
    task_dir = Path(project_dir) / "tasks" / key
    if not (task_dir / "state.yaml").is_file():
        return None
    return _read_one(task_dir)


def _read_one(task_dir):
    raw = (task_dir / "state.yaml").read_text(encoding="utf-8")
    item = {
        "key": task_dir.name,
        "label": task_dir.name,
        "sha": write.sha256_text(raw),
        "needs_repair": None,
        "fields": {},
    }
    try:
        state = gclib.load_state(task_dir)
    except Exception as e:  # a broken state.yaml renders, never hides
        item["needs_repair"] = " ".join(str(e).split())
        return item
    gates = state.get("gates") or {}
    item["fields"] = {
        "stage": state.get("stage"),
        "round": state.get("round"),
        "lane": state.get("lane"),
        "bar": state.get("bar"),
        "branch": state.get("branch"),
        "gates": sorted(g for g, v in gates.items() if v),
    }
    return item
