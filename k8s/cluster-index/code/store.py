"""Embedding service and Qdrant, over plain HTTP with the standard library."""
import json, os, re, urllib.request, uuid, zlib

EMBED_URL = os.environ.get("EMBED_URL", "http://ovms-embeddings.ovms:8000")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "qwen3-embedding-0.6b")
QDRANT_URL = os.environ.get("QDRANT_URL", "http://qdrant.qdrant:6333")
COLLECTION = os.environ.get("COLLECTION", "k8s_resources")
DIM = int(os.environ.get("EMBED_DIM", "1024"))
ID_SPACE = uuid.UUID("6f1b6c0e-7d2a-4d0b-9a57-5c3c1f8f4a11")
# Qwen3 embedding models take an instruction on the QUERY side only; documents go in bare.
QUERY_INSTRUCTION = ("Instruct: Given a question about a Kubernetes cluster, retrieve the resources "
                     "that answer it or are involved in it\nQuery: ")


def _call(url, body=None, method=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError("%s %s -> %s %s" % (req.get_method(), url, e.code, e.read()[:400].decode("utf8", "replace"))) from None


def point_id(kind, namespace, name):
    return str(uuid.uuid5(ID_SPACE, "%s/%s/%s" % (kind, namespace, name)))


def embed(texts, query=False):
    texts = [(QUERY_INSTRUCTION + t) if query else t for t in texts]
    r = _call(EMBED_URL + "/v3/embeddings", {"model": EMBED_MODEL, "input": texts})
    return [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]


TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.:/_-][a-z0-9]+)*")


def sparse(text):
    """Exact-word vector: whole names (pg-ha, 192.168.50.60:5000) and their parts, hashed to
    indices. Qdrant applies IDF itself (modifier "idf"), so rare names weigh more."""
    counts = {}
    for tok in TOKEN_RE.findall(text.lower()):
        for t in {tok, *re.split(r"[.:/_-]", tok)}:
            if len(t) > 1:
                i = zlib.crc32(t.encode()) & 0x7FFFFFFF
                counts[i] = counts.get(i, 0) + 1
    idx = sorted(counts)
    return {"indices": idx, "values": [float(counts[i]) for i in idx]}


def q(path, body=None, method=None):
    return _call(QDRANT_URL + path, body, method)


def ensure_collection(name=COLLECTION, indexes=("kind", "namespace", "name")):
    try:
        q("/collections/%s" % name)
        return False
    except RuntimeError as e:
        if "404" not in str(e):
            raise
    q("/collections/%s" % name, {
        "vectors": {"dense": {"size": DIM, "distance": "Cosine"}},
        "sparse_vectors": {"words": {"modifier": "idf"}},
        "shard_number": 3, "replication_factor": 2, "write_consistency_factor": 1,
    }, "PUT")
    for field in indexes:
        q("/collections/%s/index" % name, {"field_name": field, "field_schema": "keyword"}, "PUT")
    return True


def existing_hashes():
    out, offset = {}, None
    while True:
        body = {"limit": 1000, "with_payload": ["hash", "kind"], "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        r = q("/collections/%s/points/scroll" % COLLECTION, body)["result"]
        for p in r["points"]:
            pl = p.get("payload") or {}
            out[p["id"]] = {"hash": pl.get("hash"), "kind": pl.get("kind")}
        offset = r.get("next_page_offset")
        if offset is None:
            return out


def upsert(points, collection=COLLECTION):
    q("/collections/%s/points?wait=true" % collection, {"points": points}, "PUT")


def delete(ids, collection=COLLECTION):
    if ids:
        q("/collections/%s/points/delete?wait=true" % collection, {"points": ids})
