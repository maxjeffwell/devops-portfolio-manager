"""Read the cluster, describe and link every resource, and bring the Qdrant collection in
line with it: embed what is new or changed, remove what is gone.

Run: python -m clusterindex.indexer   (INDEX_DRY=1 reads and reports, writes nothing)
"""
import hashlib, json, os, socket, sys, time

from . import graph, kube, store, fingerprint, purposes

# Small batches on purpose: the embedding service shares one integrated GPU with other models.
BATCH = int(os.environ.get("EMBED_BATCH", "8"))
# Rest after each batch for REST_FACTOR times as long as the batch took (at most REST_MAX
# seconds). The first full build ran 1,758 descriptions back to back for six minutes and
# held debian-marmoset's CPU at 85-99 C. With 1.5 the embedding model works about 40 % of
# the time. A normal run (a few dozen changes) gains well under a minute.
REST_FACTOR = float(os.environ.get("EMBED_REST_FACTOR", "1.5"))
REST_MAX = float(os.environ.get("EMBED_REST_MAX", "15"))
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


def to_remove(have, want, skipped):
    """Points no longer in the cluster, except those of kinds that could not be read this run:
    a failed list must not look like every resource of that kind was deleted."""
    return [i for i, h in have.items() if i not in want and h.get("kind") not in skipped]


def changed_ids(have, want):
    """Points whose stored hash differs from what the cluster says now. This is the only state a
    run reads, so a run that stopped half way is finished by the next one."""
    return [i for i, p in want.items() if (have.get(i) or {}).get("hash") != p["hash"]]


def write_points(want, words, changed, now, log):
    """Embed and store the changed points in small batches. The dense vector comes from the
    meaning text, the sparse (exact-word) vector from the full description in `words`."""
    for s in range(0, len(changed), BATCH):
        ids = changed[s:s + BATCH]
        t_batch = time.time()
        vecs = store.embed([want[i]["embed_text"] for i in ids])
        rest = min(REST_MAX, (time.time() - t_batch) * REST_FACTOR)
        store.upsert([{"id": i, "vector": {"dense": v, "words": store.sparse(words[i])},
                       "payload": dict(want[i], indexed_at=now)} for i, v in zip(ids, vecs)])
        if (s // BATCH) % 10 == 0:
            log("  wrote %d of %d" % (min(s + BATCH, len(changed)), len(changed)))
        if s + BATCH < len(changed):
            time.sleep(rest)


def main():
    t0 = time.time()
    log = lambda *a: print(*a, flush=True)
    k = kube.Kube()
    objs = k.everything(log)
    skipped = sorted(set(getattr(k, "skipped", [])))
    notes = load_notes()
    loaded = purposes.load(os.environ.get("PURPOSES_FILE", "/etc/cluster-index-purposes/purposes.json"), log)
    nodes = graph.build(objs, resolve=resolve, notes=notes, purposes=loaded)
    cov = graph.last_coverage
    log("purposes: written %s, %d of %d applications covered, %d stale" % (cov["written"], cov["covered"], cov["applications"], len(cov["stale"])))
    log("read %d objects, built %d nodes, %d links, %d notes" % (len(objs), len(nodes), sum(len(n["links"]) for n in nodes.values()), len(notes)))
    want, words = {}, {}
    for (kind, ns, name), n in nodes.items():
        links = [dict(l, id=store.point_id(l["kind"], l["namespace"], l["name"])) for l in n["links"]]
        words[store.point_id(kind, ns, name)] = graph.describe(n)
        payload = {"kind": kind, "namespace": ns, "name": name, "text": n["text"], "embed_text": n["embed_text"],
                   "facts": n["facts"], "links": links,
                   "config_hash": fingerprint.config_hash(n), "config_hash_version": fingerprint.CONFIG_HASH_VERSION}
        payload["hash"] = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        want[store.point_id(kind, ns, name)] = payload
    if os.environ.get("INDEX_DRY"):
        log("dry run: %d points would be current" % len(want)); return
    created = store.ensure_collection()
    have = {} if created else store.existing_hashes()
    changed = changed_ids(have, want)
    gone = to_remove(have, want, skipped)
    log("collection %s: %d present, %d to write, %d to remove" % (store.COLLECTION, len(have), len(changed), len(gone)))
    write_points(want, words, changed, int(time.time()), log)
    store.delete(gone)
    store.upsert([{"id": store.point_id("_meta", "", "last-run"),
                   "vector": {"dense": [0.0] * (store.DIM - 1) + [1.0], "words": {"indices": [], "values": []}},
                   "payload": {"kind": "_meta", "namespace": "", "name": "last-run", "text": "", "links": [], "facts": {},
                               "hash": "meta", "finished_at": int(time.time()), "points": len(want),
                               "written": len(changed), "removed": len(gone), "seconds": round(time.time() - t0, 1),
                               "skipped_kinds": skipped, "purposes": cov}}])
    log("done in %.0fs" % (time.time() - t0))


if __name__ == "__main__":
    sys.exit(main())
