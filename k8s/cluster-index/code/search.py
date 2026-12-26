"""Queries over the collection: search, neighbourhood, search by example, status."""
from . import store

C = store.COLLECTION
NOT_META = {"must_not": [{"key": "kind", "match": {"value": "_meta"}}]}


def _filter(kinds=None, namespace=None):
    f = {"must_not": list(NOT_META["must_not"]), "must": []}
    if kinds:
        f["must"].append({"key": "kind", "match": {"any": list(kinds)}})
    if namespace:
        f["must"].append({"key": "namespace", "match": {"value": namespace}})
    return f


def _brief(p, score=None):
    pl = p["payload"]
    out = {"id": p["id"], "ref": ref_of(pl), "text": pl["text"]}
    if score is not None:
        out["score"] = round(score, 4)
    return out


def ref_of(pl):
    return "%s/%s/%s" % (pl["kind"], pl["namespace"], pl["name"]) if pl["namespace"] else "%s/%s" % (pl["kind"], pl["name"])


def parse_ref(ref):
    """'Kind/namespace/name' or 'Kind/name' -> point id. Names may contain '/' (alerts)."""
    kind, _, rest = ref.partition("/")
    cluster_scoped = kind in ("Node", "Namespace", "StorageClass", "Endpoint")
    ns, name = ("", rest) if cluster_scoped else rest.partition("/")[::2]
    return store.point_id(kind, ns, name)


def search(query, kinds=None, namespace=None, limit=8, qvec=None):
    """Meaning (dense vector) and exact words (sparse vector), fused by rank.

    No reranker: on 2026-12-08 one request reranking 30 long documents hung the GPU that the
    shared embedding service runs on and took every model in it down. A search costs one
    short embedding request and nothing more.

    Unless `kinds` is given, no single kind may take more than half of the results: there
    are several hundred alerts, and they would otherwise crowd out everything else."""
    f = _filter(kinds, namespace)
    pool = max(40, limit * 6)
    r = store.q("/collections/%s/points/query" % C, {
        "prefetch": [
            {"query": qvec or store.embed([query], query=True)[0], "using": "dense", "limit": pool, "filter": f},
            {"query": store.sparse(query), "using": "words", "limit": pool, "filter": f},
        ],
        "query": {"fusion": "rrf"}, "limit": pool, "with_payload": True,
    })["result"]["points"]
    out, per_kind, cap = [], {}, (limit if kinds else max(2, (limit + 1) // 2))
    for p in r:
        k = p["payload"]["kind"]
        if per_kind.get(k, 0) < cap:
            per_kind[k] = per_kind.get(k, 0) + 1
            out.append(_brief(p, p.get("score")))
        if len(out) >= limit:
            break
    return out


def _get(ids):
    if not ids:
        return {}
    r = store.q("/collections/%s/points" % C, {"ids": list(ids), "with_payload": True, "with_vector": False})["result"]
    return {p["id"]: p for p in r}


def neighbourhood(ref, depth=1, limit=80):
    """The resource and everything linked to it, `depth` steps out (1 or 2)."""
    root = parse_ref(ref)
    seen = _get([root])
    if root not in seen:
        return {"error": "no such resource: %s. Use search to find the exact reference." % ref}
    center = seen[root]["payload"]
    edges, frontier = [], [root]
    for step in range(max(1, min(int(depth), 2))):
        nxt = []
        for pid in frontier:
            pl = seen[pid]["payload"]
            for l in pl["links"]:
                edges.append({"from": ref_of(pl), "rel": l["rel"],
                              "to": ref_of({"kind": l["kind"], "namespace": l["namespace"], "name": l["name"]})})
                if l["id"] not in seen and l["id"] not in nxt:
                    nxt.append(l["id"])
        nxt = nxt[:max(0, limit - len(seen))]
        seen.update(_get(nxt))
        frontier = [i for i in nxt if i in seen]
    uniq, out_edges = set(), []
    for e in edges:
        k = (e["from"], e["rel"], e["to"])
        if k not in uniq:
            uniq.add(k); out_edges.append(e)
    return {"resource": {"ref": ref_of(center), "text": center["text"]},
            "links": out_edges[:400],
            "neighbours": [{"ref": ref_of(p["payload"]), "text": p["payload"]["text"][:600]}
                           for i, p in seen.items() if i != root],
            "truncated": len(seen) >= limit}


def more_like(like, unlike=None, query=None, kinds=None, namespace=None, limit=8):
    """Search by example. With a query: Qdrant discovery (query as target, each like/unlike
    pair as context). Without: recommendation from the examples alone."""
    pos, neg = [parse_ref(r) for r in like or []], [parse_ref(r) for r in unlike or []]
    if not pos:
        return {"error": "give at least one resource to be like"}
    if query and neg:
        qd = {"discover": {"target": store.embed([query], query=True)[0],
                           "context": [{"positive": p, "negative": n} for p, n in zip(pos, neg)]}}
    else:
        qd = {"recommend": {"positive": pos, "negative": neg}}
    r = store.q("/collections/%s/points/query" % C, {"query": qd, "using": "dense", "limit": limit,
                                                    "filter": _filter(kinds, namespace), "with_payload": True})
    return [_brief(p, p.get("score")) for p in r["result"]["points"]]


def status():
    info = store.q("/collections/%s" % C)["result"]
    meta = _get([store.point_id("_meta", "", "last-run")])
    kinds = store.q("/collections/%s/facet" % C, {"key": "kind", "limit": 50})["result"]["hits"]
    last = next(iter(meta.values()))["payload"] if meta else {}
    return {"collection": C, "status": info["status"], "points": info["points_count"],
            "shards": info["config"]["params"]["shard_number"],
            "replicas": info["config"]["params"]["replication_factor"],
            "last_run": {k: last.get(k) for k in ("finished_at", "points", "written", "removed", "seconds")},
            "purposes": last.get("purposes"),
            "by_kind": {h["value"]: h["count"] for h in kinds if h["value"] != "_meta"}}
