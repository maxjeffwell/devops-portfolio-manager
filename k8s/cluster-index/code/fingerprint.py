"""A resource's configuration fingerprint: what defines it, not its passing state.

Memories store these fingerprints and compare them later to say which resources changed
since an answer was given. The full `hash` in each point also covers runtime state (the node a
pod landed on, ArgoCD sync and health, PVC phase, versions) and the description's wording, so it
changes for reasons that have nothing to do with an answer.

Raise CONFIG_HASH_VERSION when what is hashed changes on purpose. Memories store the version
they were taken with; after a bump, recall reports their resources as "unknown (fingerprint
version changed)" rather than "changed", and shows then and now for the reader to compare.
There is no automatic migration of stored fingerprints."""
import hashlib, json

from .graph import INVERSE

CONFIG_HASH_VERSION = 2       # 2 (2026-12-09): incoming links no longer count
RUNTIME_FACTS = frozenset({"kubelet", "os", "phase", "sync", "health", "memory"})
RUNTIME_RELS = frozenset({"runs on", "runs"})
# Links other resources make TO this one (the inverse side of each relationship). A new resource
# that points at this one does not change this one (owner, 2026-12-09); only what this resource
# itself declares counts.
INCOMING_RELS = frozenset(INVERSE.values())


def config_hash(node):
    facts = {k: v for k, v in (node.get("facts") or {}).items() if k not in RUNTIME_FACTS}
    links = sorted((l["rel"], l["kind"], l["namespace"], l["name"])
                   for l in node.get("links") or [] if l["rel"] not in RUNTIME_RELS | INCOMING_RELS)
    body = {"v": CONFIG_HASH_VERSION, "kind": node["kind"], "namespace": node["namespace"],
            "name": node["name"], "facts": facts, "links": links}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
