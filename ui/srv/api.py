"""The API surface — routing and JSON shapes, nothing else.

Filesystem discipline (AC14): this module opens NO files. Reads go
through the kind adapters, writes through write/rank/lifecycle/gccli —
`test_schema.py` greps this file for open()/read_text/write_text and
must find none.

Routes (all under /api, all behind the session cookie; mutations
additionally behind auth.mutation_ok):

  GET  /api/tree                                   domains -> projects
  GET  /api/kind/<kind>/<dom>/<proj>               collection (ETag/304)
  GET  /api/kind/<kind>/<dom>/<proj>/item/<key..>  one item, fresh
  PUT  /api/kind/backlog/<d>/<p>/item/<key..>      field/body edit, or
                                                   {raw} repair write
  POST /api/kind/backlog/<d>/<p>/item/<key..>/rank      drop
  POST /api/kind/backlog/<d>/<p>/item/<key..>/lifecycle resolve/drop/revive
  POST /api/kind/backlog/<d>/<p>/create             gc backlog add
  POST /api/kind/backlog/<d>/<p>/normalize          D11-scoped repair

Error contract (design §4): 400 RefusedWrite/bad request, 404 unknown
route/kind/project, 405 wrong method (tasks is read-only), 409 stale
{current} / conflict {reason}, 410 tombstone, 502 gc failure.

Mutating routes are BACKLOG routes, not generic kind routes, on
purpose (W4): the kind registry's contract is read-only browsing; every
write surface is owned by the kind that defines its semantics.
"""
from . import gccli, instance, lifecycle, rank, schema, write
from .kinds import registry


class HttpError(Exception):
    def __init__(self, status, payload):
        super().__init__(str(payload))
        self.status = status
        self.payload = payload


def _err(status, error, **extra):
    payload = {"error": error}
    payload.update(extra)
    return HttpError(status, payload)


def dispatch(root, method, segments, body, if_none_match=None):
    """Handle one /api request. `segments` is the path split after
    /api/. Returns (status, payload_dict, headers_dict); raises
    HttpError for every error shape."""
    try:
        return _route(root, method, segments, body, if_none_match)
    except HttpError:
        raise
    except write.Stale as e:
        raise _err(409, "stale", current={
            "text": e.current_text, "sha": e.current_sha})
    except write.Tombstone:
        raise _err(410, "gone")
    except write.RefusedWrite as e:
        raise _err(400, "refused", reason=e.reason)
    except rank.RankConflict as e:
        raise _err(409, "conflict", reason=e.reason)
    except lifecycle.Collision as e:
        raise _err(409, "conflict",
                   reason="target exists: %s" % e.target)
    except gccli.CreateError as e:
        raise _err(502, "gc-failed", reason=str(e),
                   partial_path=e.partial_path)


def _route(root, method, segments, body, if_none_match):
    if segments == ["tree"]:
        if method != "GET":
            raise _err(405, "method not allowed")
        return 200, _tree(root), {}

    if not segments or segments[0] != "kind" or len(segments) < 4:
        raise _err(404, "no such route")
    kind_name, dom, proj = segments[1], segments[2], segments[3]
    rest = segments[4:]

    kind = registry.KINDS.get(kind_name)
    if kind is None:
        raise _err(404, "unknown kind %r" % kind_name)
    pdir = instance.project_dir(root, dom, proj)
    if pdir is None:
        raise _err(404, "no such project %s/%s" % (dom, proj))

    if not rest:  # collection
        if method != "GET":
            raise _err(405, "method not allowed")
        return _collection(kind, kind_name, pdir, if_none_match)

    mutable = kind_name == "backlog"

    if rest == ["create"]:
        if not (method == "POST" and mutable):
            raise _err(405, "method not allowed")
        return 200, _create(root, pdir, "%s/%s" % (dom, proj), body), {}

    if rest == ["normalize"]:
        if not (method == "POST" and mutable):
            raise _err(405, "method not allowed")
        return 200, lifecycle.normalize(pdir), {}

    if rest[0] != "item" or len(rest) < 2:
        raise _err(404, "no such route")

    action = None
    key_segments = rest[1:]
    if key_segments[-1] in ("rank", "lifecycle"):
        action = key_segments[-1]
        key_segments = key_segments[:-1]
    key = "/".join(key_segments)
    if not key:
        raise _err(404, "no such route")
    # The HTTP traversal wall, on the key, for EVERY kind — every adapter
    # joins this key onto a directory, and a guard re-litigated per
    # adapter is the guard the third adapter forgets (critique r1 B2:
    # tasks.py had forgotten it, and still has none of its own — this is
    # its only guard). backlog.item_path keeps a narrower second copy as
    # non-HTTP defence; this one is the wall. Split the JOINED key, not
    # the URL segments: the server percent-decodes per URL segment, so an
    # encoded slash (%2e%2e%2f%2e%2e) lands "../.." inside ONE segment
    # and a per-URL-segment comparison never sees it.
    if any(seg in ("..", ".") for seg in key.split("/")) \
            or key.startswith("/"):
        raise _err(400, "refused", reason="bad item key %r" % key)

    if action is None and method == "GET":
        item = kind.read_item(pdir, key)
        if item is None:
            raise _err(410, "gone")
        return 200, {"item": item}, {}
    if not mutable:
        raise _err(405, "method not allowed")
    if action is None and method == "PUT":
        return 200, _put_item(pdir, key, body), {}
    if action == "rank" and method == "POST":
        b = _need(body, "band", "baseSha")
        return 200, rank.rank_drop(
            pdir, key, b["band"], body.get("preceding"),
            body.get("following"), b["baseSha"]), {}
    if action == "lifecycle" and method == "POST":
        b = _need(body, "action", "baseSha")
        return 200, lifecycle.act(
            pdir, key, b["action"], b["baseSha"],
            note=body.get("note")), {}
    raise _err(405, "method not allowed")


def _tree(root):
    domains = {}
    for dom, proj, _ in instance.iter_projects(root):
        domains.setdefault(dom, []).append(proj)
    return {"domains": [
        {"name": d, "projects": ps} for d, ps in domains.items()]}


def _collection(kind, kind_name, pdir, if_none_match):
    col = kind.read_collection(pdir)
    etag = '"%s"' % col["sig"]
    if if_none_match == etag:
        return 304, None, {"ETag": etag}
    payload = dict(col)
    if kind_name == "backlog":
        payload["schema"] = schema.schema_block()
    return 200, payload, {"ETag": etag}


def _put_item(pdir, key, body):
    b = _need(body, "baseSha")
    from .kinds import backlog
    path = backlog.item_path(pdir, key)
    if "raw" in body:  # the needs-repair escape hatch (FM-8)
        if not isinstance(body["raw"], str):
            raise _err(400, "refused", reason="raw must be a string")
        sha = write.raw_update(path, b["baseSha"], body["raw"])
    else:
        changes = body.get("changes")
        if isinstance(changes, dict) and schema.F_ORDER in changes:
            # order stays in WRITABLE_FIELDS for rank's own writes; the
            # route is what makes editable_fields' "read-only" true.
            raise _err(400, "refused",
                       reason="order is rank-owned — use the rank route")
        with write.WRITE_LOCK:
            backlog.require_writable(
                backlog.read_item(pdir, key), key, "field")
            sha = write.update(path, b["baseSha"], changes=changes,
                               body=body.get("body"))
    return {"sha": sha}


def _need(body, *keys):
    if not isinstance(body, dict):
        raise _err(400, "refused", reason="a JSON object body is required")
    missing = [k for k in keys if k not in body]
    if missing:
        raise _err(400, "refused",
                   reason="missing field(s): %s" % ", ".join(missing))
    return body


def _create(root, pdir, project_ref, body):
    b = _need(body, "name", "title")
    return gccli.create(
        root, pdir, project_ref, b["name"], b["title"],
        priority=body.get("priority"), lane=body.get("lane"),
        body=body.get("body"))
