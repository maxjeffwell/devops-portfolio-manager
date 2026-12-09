"""A resource's configuration fingerprint: what defines it, not its passing state.

Memories store these fingerprints and compare them later to say which resources changed
since an answer was given. The full `hash` in each point also covers runtime state (the node a
pod landed on, ArgoCD sync and health, PVC phase, versions) and the description's wording, so it
changes for reasons that have nothing to do with an answer.

Raise CONFIG_HASH_VERSION when what is hashed changes on purpose; the memory code migrates the
stored fingerprints instead of reporting every memory as changed."""
import hashlib, json

CONFIG_HASH_VERSION = 1
RUNTIME_FACTS = frozenset({"kubelet", "os", "phase", "sync", "health", "memory"})
RUNTIME_RELS = frozenset({"runs on", "runs"})


def config_hash(node):
    facts = {k: v for k, v in (node.get("facts") or {}).items() if k not in RUNTIME_FACTS}
    links = sorted((l["rel"], l["kind"], l["namespace"], l["name"])
                   for l in node.get("links") or [] if l["rel"] not in RUNTIME_RELS)
    body = {"v": CONFIG_HASH_VERSION, "kind": node["kind"], "namespace": node["namespace"],
            "name": node["name"], "facts": facts, "links": links}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
