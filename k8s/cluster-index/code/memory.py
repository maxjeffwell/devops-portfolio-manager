"""Memory of past answers about the cluster, kept next to the live index.

A memory is what the assistant found then: the question, the answer, and the resources it relied
on with their configuration fingerprints and descriptions at that moment. Recall puts that "then"
next to the "now" from k8s_resources and says which resources changed in between. Nothing is
hidden or deleted because the cluster changed; only `forget` or `supersedes` remove a memory.

Memories are ORIGINAL data (no other copy): never drop the collection as routine maintenance.
See memory_backup.py for the nightly export."""
import os, time, uuid

from . import search, store

MEMORY_COLLECTION = os.environ.get("MEMORY_COLLECTION", "cluster_memory")
STALE_AFTER = 2700          # seconds since the last indexer run before "now" is unknown
Q_MAX, A_MAX, SNAP_MAX, REFS_MAX = 500, 4000, 1500, 20
MEMORY_SPACE = uuid.UUID("2d4f8e3a-91c7-4b5e-a0d2-7c6b1e9f3a58")


def memory_id(question, answer):
    return str(uuid.uuid5(MEMORY_SPACE, question + "\n" + answer))


def build_payload(question, answer, resources, supersedes, now):
    """`resources`: k8s_resources points as {"id", "payload"}."""
    return {
        "kind": "memory", "question": question[:Q_MAX], "answer": answer[:A_MAX],
        "resources": [r["id"] for r in resources],
        "refs": [search.ref_of(r["payload"]) for r in resources],
        "hashes": {r["id"]: r["payload"].get("config_hash") for r in resources},
        "hash_versions": {r["id"]: r["payload"].get("config_hash_version") for r in resources},
        "snapshots": {r["id"]: r["payload"].get("text", "")[:SNAP_MAX] for r in resources},
        "visibility": "private", "created_at": int(now), "source": "mcp", "supersedes": supersedes,
    }


def doc_text(p):
    return p["question"] + "\n" + p["answer"]


def words_text(p):
    return " ".join([p["question"], p["answer"], *p["refs"]])


def index_ok(meta, now):
    return bool(meta) and meta.get("finished_at") is not None and now - meta["finished_at"] <= STALE_AFTER


def classify(p, now_points, ok, skipped_kinds=()):
    """`now_points`: {resource id: current payload or None}. Returns the then/now comparison.

    State per resource: unchanged / changed (configuration fingerprint differs) / gone, or
    unknown when the present cannot be compared: index unavailable, the resource's kind could not
    be read in the last index run, or the fingerprint version changed since (fingerprint.py).
    Memory status: untracked (no resources), unavailable, changed, partly-unknown, unchanged."""
    out = []
    versions = p.get("hash_versions") or {}
    for rid, ref in zip(p["resources"], p["refs"]):
        cur = now_points.get(rid) if ok else None
        reason = None
        if not ok:
            state, reason = "unknown", "present state unavailable"
        elif ref.split("/", 1)[0] in skipped_kinds:
            state, reason = "unknown", "its kind could not be read in the last index run"
        elif cur is None:
            state = "gone"
        elif (cur.get("config_hash_version") or 1) != (versions.get(rid) or 1):
            state, reason = "unknown", "fingerprint version changed since; compare then and now by reading them"
        elif cur.get("config_hash") != p["hashes"].get(rid):
            state = "changed"
        else:
            state = "unchanged"
        out.append({"ref": ref, "state": state, "reason": reason, "then": p["snapshots"].get(rid, ""),
                    "now": cur.get("text", "")[:SNAP_MAX] if cur else None})
    states = {x["state"] for x in out}
    if not out:
        status = "untracked"
    elif not ok:
        status = "unavailable"
    elif states & {"changed", "gone"}:
        status = "changed"
    elif "unknown" in states:
        status = "partly-unknown"
    else:
        status = "unchanged"
    return {"status": status, "resources": out}


# ------------------------------------------------------------------ storage and recall (Qdrant I/O)
MC = MEMORY_COLLECTION
INDEXES = ("kind", "visibility", "resources")
TOP_RESOURCES, LIVE_RESULTS, LIMIT_MAX = 8, 3, 10
PRIVATE = {"key": "visibility", "match": {"value": "private"}}


def _is_id(x):
    try:
        return str(uuid.UUID(str(x))) == str(x).lower()
    except ValueError:
        return False


def _points(collection, ids):
    if not ids:
        return {}
    r = store.q("/collections/%s/points" % collection, {"ids": list(ids), "with_payload": True, "with_vector": False})
    return {p["id"]: p["payload"] for p in r["result"]}


def remember(question, answer, refs, supersedes=None):
    refs = list(refs or [])
    if supersedes and not _is_id(supersedes):
        raise ValueError("supersedes must be a memory id as recall shows it")
    if len(refs) > REFS_MAX:
        raise ValueError("at most %d refs per memory (got %d)" % (REFS_MAX, len(refs)))
    ids = [search.parse_ref(r) for r in refs]
    found = _points(store.COLLECTION, ids)
    missing = [r for r, i in zip(refs, ids) if i not in found]
    if missing:
        raise ValueError("not in the index: %s (use refs exactly as search returns them)" % ", ".join(missing))
    p = build_payload(question, answer, [{"id": i, "payload": found[i]} for i in ids], supersedes, time.time())
    mid = memory_id(p["question"], p["answer"])
    store.ensure_collection(MC, INDEXES)
    store.upsert([{"id": mid, "vector": {"dense": store.embed([doc_text(p)])[0], "words": store.sparse(words_text(p))},
                   "payload": p}], MC)
    if supersedes and supersedes != mid:
        store.delete([supersedes], MC)
    return {"id": mid, "refs": len(ids), "superseded": supersedes}


def forget(mid):
    if not _is_id(mid):
        return {"error": "no such memory"}
    try:
        got = _points(MC, [mid])
    except RuntimeError as e:
        if "404" not in str(e):
            raise
        got = {}
    if mid not in got:
        return {"error": "no such memory"}
    store.delete([mid], MC)
    return {"deleted": mid, "question": got[mid].get("question")}


def recall(question, limit=5):
    limit = max(1, min(int(limit), LIMIT_MAX))
    now = time.time()
    v = store.embed([question], query=True)[0]
    try:
        live = search.search(question, limit=TOP_RESOURCES, qvec=v)
    except RuntimeError:
        live = []
    try:
        meta = next(iter(_points(store.COLLECTION, [store.point_id("_meta", "", "last-run")]).values()), None)
        ok = index_ok(meta, now)
    except RuntimeError:
        meta, ok = None, False
    skipped = (meta or {}).get("skipped_kinds") or []
    pool = max(20, limit * 4)
    pre = [{"query": v, "using": "dense", "limit": pool, "filter": {"must": [PRIVATE]}},
           {"query": store.sparse(question), "using": "words", "limit": pool, "filter": {"must": [PRIVATE]}}]
    top = [x["id"] for x in live]
    if top:
        pre.append({"query": v, "using": "dense", "limit": pool,
                    "filter": {"must": [PRIVATE, {"key": "resources", "match": {"any": top}}]}})
    try:
        hits = store.q("/collections/%s/points/query" % MC, {"prefetch": pre, "query": {"fusion": "rrf"},
                                                             "limit": limit, "with_payload": True})["result"]["points"]
    except RuntimeError as e:
        hits = []
        if "404" not in str(e):          # memory supplements search: keep the live results
            return {"live": live[:LIVE_RESULTS], "index_ok": ok, "memories": [], "memories_error": str(e)[:300]}
    wanted = {rid for h in hits for rid in h["payload"].get("resources", [])}
    try:
        current = _points(store.COLLECTION, wanted) if (ok and wanted) else {}
    except RuntimeError:
        current, ok = {}, False
    memories = []
    for h in hits:
        p = h["payload"]
        c = classify(p, {rid: current.get(rid) for rid in p.get("resources", [])}, ok, skipped)
        memories.append({"id": h["id"], "question": p["question"], "answer": p["answer"],
                         "age_s": int(now - p.get("created_at", now)), **c})
    return {"live": live[:LIVE_RESULTS], "index_ok": ok, "memories": memories}
