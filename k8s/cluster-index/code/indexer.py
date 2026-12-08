"""Read the cluster, describe and link every resource, and bring the Qdrant collection in
line with it: embed what is new or changed, remove what is gone.

Run: python -m clusterindex.indexer   (INDEX_DRY=1 reads and reports, writes nothing)
"""
import hashlib, json, os, socket, sys, time

from . import graph, kube, store

# Small batches on purpose: the embedding service shares one integrated GPU with other models.
BATCH = int(os.environ.get("EMBED_BATCH", "8"))
_dns = {}


def resolve(host):
    if host not in _dns:
        try:
            _dns[host] = socket.gethostbyname(host)
        except OSError:
            _dns[host] = None
    return _dns[host]


def load_notes(path=os.environ.get("NOTES_FILE", "/etc/cluster-index/notes.txt")):
    """Optional file of "Kind/namespace/name: plain words" lines. Missing file = no notes."""
    notes = {}
    try:
        for line in open(path, encoding="utf8"):
            line = line.strip()
            if line and not line.startswith("#") and ": " in line:
                ref, text = line.split(": ", 1)
                notes[ref.strip()] = text.strip()
    except OSError:
        pass
    return notes


def main():
    t0 = time.time()
    log = lambda *a: print(*a, flush=True)
    objs = kube.Kube().everything(log)
    notes = load_notes()
    nodes = graph.build(objs, resolve=resolve, notes=notes)
    log("read %d objects, built %d nodes, %d links, %d notes" % (len(objs), len(nodes), sum(len(n["links"]) for n in nodes.values()), len(notes)))
    want = {}
    for (kind, ns, name), n in nodes.items():
        links = [dict(l, id=store.point_id(l["kind"], l["namespace"], l["name"])) for l in n["links"]]
        payload = {"kind": kind, "namespace": ns, "name": name, "text": n["text"], "facts": n["facts"], "links": links}
        payload["hash"] = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        want[store.point_id(kind, ns, name)] = payload
    if os.environ.get("INDEX_DRY"):
        log("dry run: %d points would be current" % len(want)); return
    created = store.ensure_collection()
    have = {} if created else store.existing_hashes()
    changed = [i for i, p in want.items() if have.get(i) != p["hash"]]
    gone = [i for i in have if i not in want]
    log("collection %s: %d present, %d to write, %d to remove" % (store.COLLECTION, len(have), len(changed), len(gone)))
    now = int(time.time())
    for s in range(0, len(changed), BATCH):
        ids = changed[s:s + BATCH]
        vecs = store.embed([want[i]["text"] for i in ids])
        store.upsert([{"id": i, "vector": {"dense": v, "words": store.sparse(want[i]["text"])},
                       "payload": dict(want[i], indexed_at=now)} for i, v in zip(ids, vecs)])
        if (s // BATCH) % 10 == 0:
            log("  wrote %d of %d" % (min(s + BATCH, len(changed)), len(changed)))
    store.delete(gone)
    store.upsert([{"id": store.point_id("_meta", "", "last-run"),
                   "vector": {"dense": [0.0] * (store.DIM - 1) + [1.0], "words": {"indices": [], "values": []}},
                   "payload": {"kind": "_meta", "namespace": "", "name": "last-run", "text": "", "links": [], "facts": {},
                               "hash": "meta", "finished_at": int(time.time()), "points": len(want),
                               "written": len(changed), "removed": len(gone), "seconds": round(time.time() - t0, 1)}}])
    log("done in %.0fs" % (time.time() - t0))


if __name__ == "__main__":
    sys.exit(main())
