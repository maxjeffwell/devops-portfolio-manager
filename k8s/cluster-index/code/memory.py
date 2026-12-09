"""Memory of past answers about the cluster, kept next to the live index.

A memory is what the assistant found then: the question, the answer, and the resources it relied
on with their configuration fingerprints and descriptions at that moment. Recall puts that "then"
next to the "now" from k8s_resources and says which resources changed in between. Nothing is
hidden or deleted because the cluster changed; only `forget` or `supersedes` remove a memory.

Memories are ORIGINAL data (no other copy): never drop the collection as routine maintenance.
See memory_backup.py for the nightly export."""
import os, uuid

from . import search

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
        "snapshots": {r["id"]: r["payload"].get("text", "")[:SNAP_MAX] for r in resources},
        "visibility": "private", "created_at": int(now), "source": "mcp", "supersedes": supersedes,
    }


def doc_text(p):
    return p["question"] + "\n" + p["answer"]


def words_text(p):
    return " ".join([p["question"], p["answer"], *p["refs"]])


def index_ok(meta, now):
    return bool(meta) and meta.get("finished_at") is not None and now - meta["finished_at"] <= STALE_AFTER


def classify(p, now_points, ok):
    """`now_points`: {resource id: current payload or None}. Returns the then/now comparison."""
    out, any_change = [], False
    for rid, ref in zip(p["resources"], p["refs"]):
        cur = now_points.get(rid) if ok else None
        if not ok:
            state = "unknown"
        elif cur is None:
            state = "gone"
        elif cur.get("config_hash") != p["hashes"].get(rid):
            state = "changed"
        else:
            state = "unchanged"
        any_change |= state in ("changed", "gone")
        out.append({"ref": ref, "state": state, "then": p["snapshots"].get(rid, ""),
                    "now": cur.get("text") if cur else None})
    status = "unavailable" if not ok and out else ("changed" if any_change else "current")
    return {"status": status, "resources": out}
