"""THE kind registry — one of the two designated registries (AC13;
the frontend's routes.ts is the other).

The operational rule, stated once: adding a new artifact kind with a
browsable list + detail = its adapter module + ONE line here, plus its
view component + one line in routes.ts. No other existing file
changes. Every adapter implements read_collection(project_dir) and
read_item(project_dir, key); mutating surfaces are kind-specific
routes by design (W4) and are NOT part of this contract.
"""
from . import backlog, tasks

KINDS = {
    "backlog": backlog,
    "tasks": tasks,
}
