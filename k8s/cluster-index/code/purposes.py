"""Purpose statements: what an application is for, in plain words, inherited by its parts.

The statements are written by a person (or with one) and kept OUTSIDE this repository, in the
ConfigMap `cluster-index-purposes`: they describe the cluster in more detail than its manifests
do. Without the file the index works as before, with no purposes.

File: {"written": "YYYY-MM-DD", "entries": {"<ref>": {"text": "...", "written_for": "<hash>"}}}
A ref is `Application/argocd/<name>` (inherited by everything the application manages),
`Namespace/<name>` (inherited by everything in the namespace that has no application), or any
single resource. `written_for` is the membership hash the statement was written against, so a
statement can be reported as stale when the application's parts change.

A purpose is stored on the node beside `facts`, never inside it: facts feed the configuration
fingerprint that memories compare, and wording must not make a memory look changed."""
import hashlib, json, re

MAX_ENTRIES = 2000
MAX_TEXT = 1000
EMPTY = {"written": None, "entries": {}}


def load(path, log=lambda m: None):
    """The file's content, or no entries (with one message) when it is missing or not usable."""
    def none(why):
        log("no purposes: %s" % why)
        return {"written": None, "entries": {}}
    try:
        with open(path, encoding="utf8") as f:
            d = json.load(f)
    except OSError:
        return none("%s not present" % path)
    except ValueError as e:
        return none("%s is not JSON (%s)" % (path, str(e)[:80]))
    entries = d.get("entries") if isinstance(d, dict) else None
    if not isinstance(entries, dict):
        return none("%s has no entries map" % path)
    if len(entries) > MAX_ENTRIES:
        return none("%s has %d entries, more than %d" % (path, len(entries), MAX_ENTRIES))
    for ref, e in entries.items():
        if not (isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"].strip() and len(e["text"]) <= MAX_TEXT
                and isinstance(e.get("written_for", ""), str)):
            return none("%s: entry %s is not {text, written_for}" % (path, str(ref)[:80]))
    return {"written": d.get("written") if isinstance(d.get("written"), str) else None,
            "entries": {r: {"text": e["text"].strip(), "written_for": e.get("written_for", "")} for r, e in entries.items()}}


def membership_hash(member_refs):
    return hashlib.sha256("\n".join(sorted(member_refs)).encode()).hexdigest()[:16]


def ref_of(key):
    return "/".join(x for x in key if x)


# kustomize's configMapGenerator and secretGenerator end a name with "-" and ten characters that
# change with the content. Every deploy of such an application renamed one of its parts, and
# its statement showed as stale for a change nobody needs to reread it for.
_GENERATED = re.compile(r"-(?=[a-z0-9]{10}$)(?=[a-z0-9]*[0-9])(?=[a-z0-9]*[a-z])[a-z0-9]{10}$")


def stable_ref(key):
    kind, ns, name = key
    if kind in ("ConfigMap", "Secret"):
        name = _GENERATED.sub("", name)
    return ref_of((kind, ns, name))


def members(nodes):
    """{application name: [refs of the resources it manages]}, for every Application node.
    Generated name suffixes are left out (see stable_ref)."""
    out = {k[2]: [] for k in nodes if k[0] == "Application"}
    for k, n in nodes.items():
        for l in n["links"]:
            if l["rel"] == "managed by" and l["kind"] == "Application" and l["name"] in out:
                out[l["name"]].append(stable_ref(k))
    return out


def assign(nodes, loaded):
    """Set n["purpose"] on every node a statement reaches: its own, else its application's, else
    its namespace's. Returns the coverage report."""
    entries = (loaded or EMPTY)["entries"]
    for k, n in nodes.items():
        own = entries.get(ref_of(k))
        app = next((entries.get("Application/%s/%s" % (l["namespace"], l["name"])) for l in n["links"]
                    if l["rel"] == "managed by" and l["kind"] == "Application"
                    and entries.get("Application/%s/%s" % (l["namespace"], l["name"]))), None)
        ns = entries.get("Namespace/%s" % (k[2] if k[0] == "Namespace" else k[1])) if (k[1] or k[0] == "Namespace") else None
        e = own or app or ns
        if e:
            n["purpose"] = e["text"]
    m = members(nodes)
    app_keys = {k[2]: k for k in nodes if k[0] == "Application"}
    covered = sorted(a for a, k in app_keys.items() if entries.get(ref_of(k)))
    return {"written": (loaded or EMPTY).get("written"), "applications": len(app_keys), "covered": len(covered),
            "uncovered": sorted(set(app_keys) - set(covered)),
            "stale": [a for a in covered if entries[ref_of(app_keys[a])]["written_for"] != membership_hash(m[a])]}
