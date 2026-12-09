"""Export and restore of cluster_memory, the only ORIGINAL data in Qdrant.

export: every memory's id and payload as JSON lines in <dir>/cluster_memory-YYYYMMDD.jsonl
        (vectors are not saved: restore recomputes them); keeps the newest 14 files.
restore: re-embeds each memory and writes it back under the same id, so running it twice
         changes nothing.

  python -m clusterindex.memory_backup export /backup
  python -m clusterindex.memory_backup restore /backup/cluster_memory-20261209.jsonl [--collection NAME]"""
import json, os, sys, time, urllib.error

from . import memory, store

PREFIX, BATCH = "cluster_memory-", int(os.environ.get("EMBED_BATCH", "8"))


def wait_ready(tries=15, delay=2):
    """A new pod's network-policy allowances take ~2 s to apply (k3s), and until then Qdrant
    refuses the connection. Wait for it instead of failing on the first request."""
    for i in range(tries):
        try:
            store.q("/collections")
            return
        except urllib.error.URLError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def _scroll(collection):
    out, offset = [], None
    while True:
        body = {"limit": 256, "with_payload": True, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        r = store.q("/collections/%s/points/scroll" % collection, body)["result"]
        out += [{"id": p["id"], "payload": p["payload"]} for p in r["points"]]
        offset = r.get("next_page_offset")
        if offset is None:
            return out


def export(dirpath, now, keep=14):
    try:
        points = _scroll(memory.MEMORY_COLLECTION)
    except RuntimeError as e:
        if "404" not in str(e):
            raise
        points = []
    path = os.path.join(dirpath, PREFIX + time.strftime("%Y%m%d", time.gmtime(now)) + ".jsonl")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        for p in points:
            f.write(json.dumps(p, sort_keys=True) + "\n")
    os.replace(tmp, path)
    files = sorted(n for n in os.listdir(dirpath) if n.startswith(PREFIX) and n.endswith(".jsonl"))
    for old in files[:-keep]:
        os.remove(os.path.join(dirpath, old))
    return path


def restore(path, collection=memory.MEMORY_COLLECTION):
    rows = [json.loads(l) for l in open(path, encoding="utf8") if l.strip()]
    store.ensure_collection(collection, memory.INDEXES)
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        vecs = store.embed([memory.doc_text(r["payload"]) for r in chunk])
        store.upsert([{"id": r["id"], "payload": r["payload"],
                       "vector": {"dense": v, "words": store.sparse(memory.words_text(r["payload"]))}}
                      for r, v in zip(chunk, vecs)], collection)
    return len(rows)


def main(argv):
    wait_ready()
    if len(argv) >= 2 and argv[0] == "export":
        print("exported to", export(argv[1], time.time()), flush=True)
    elif len(argv) >= 2 and argv[0] == "restore":
        coll = argv[argv.index("--collection") + 1] if "--collection" in argv else memory.MEMORY_COLLECTION
        print("restored %d memories into %s" % (restore(argv[1], coll), coll), flush=True)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
