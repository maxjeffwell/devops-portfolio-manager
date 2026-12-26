"""Turn a list of Kubernetes objects into described, linked nodes.

build(objects) returns {(kind, namespace, name): {"kind", "namespace", "name", "facts",
"links", "text"}}. `links` are the explicit relationships (owns, selects, mounts, ...);
`text` is the description that gets embedded, and it includes the node's situation, so a
search can find a resource by what it is connected to and not only by what it says.

Pure functions, standard library only, no cluster access: see test_graph.py.

Secrets are never read. A Secret node exists only because something refers to it by name.
Environment variable VALUES are never stored either; a value that is a URL or host:port is
reduced to "host:port" (no user, password, path or query) and becomes an Endpoint node.
"""
import re
from urllib.parse import urlsplit

from . import purposes as _purposes

WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet", "CronJob")
NOT_INDEXED = ("Pod", "ReplicaSet", "Job")
INVERSE = {
    "mounts": "mounted by", "uses secret": "used by", "uses config": "used by",
    "runs on": "runs", "exposes": "exposed by", "routes to": "routed from",
    "applies to": "covered by policy", "allows egress to": "egress allowed from",
    "allows ingress from": "ingress allowed to", "connects to": "connected from",
    "created by": "creates", "managed by": "manages", "uses storage class": "provisions",
    "bound to": "bound by", "watches namespace": "watched by alert", "part of": "contains",
    "scrapes": "scraped by", "backs up": "backed up by",
    "may reach": "reachable from", "may be reached by": "may reach into",
}
DEFAULT_PORTS = {"postgres": 5432, "postgresql": 5432, "mongodb": 27017, "mongodb+srv": 27017,
                 "redis": 6379, "rediss": 6379, "http": 80, "https": 443, "amqp": 5672,
                 "amqps": 5671, "mysql": 3306, "nats": 4222, "s3": 443, "kafka": 9092}
URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*://\S+$", re.I)
HOSTPORT_RE = re.compile(r"^([a-z0-9]([a-z0-9.-]*[a-z0-9])?):(\d{2,5})$", re.I)
NS_MATCHER_RE = re.compile(r'\bnamespace\s*(=~|=)\s*"([^"]+)"')
MAX_LISTED = 40


def _md(o): return o.get("metadata") or {}
def _key(o): return (o["kind"], _md(o).get("namespace") or "", _md(o)["name"])


def _matches(selector, labels):
    """Kubernetes label selector against a label dict. None/empty selector matches everything."""
    labels = labels or {}
    selector = selector or {}
    if "matchLabels" not in selector and "matchExpressions" not in selector and selector:
        selector = {"matchLabels": selector}          # a plain map, as in Service.spec.selector
    for k, v in (selector.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in selector.get("matchExpressions") or []:
        k, op, vals = e.get("key"), e.get("operator"), e.get("values") or []
        if op == "In" and labels.get(k) not in vals: return False
        if op == "NotIn" and labels.get(k) in vals: return False
        if op == "Exists" and k not in labels: return False
        if op == "DoesNotExist" and k in labels: return False
    return True


def _selector_text(selector):
    selector = selector or {}
    if "matchLabels" not in selector and "matchExpressions" not in selector:
        selector = {"matchLabels": selector}
    parts = ["%s=%s" % kv for kv in sorted((selector.get("matchLabels") or {}).items())]
    parts += ["%s %s %s" % (e.get("key"), e.get("operator"), ",".join(e.get("values") or []))
              for e in selector.get("matchExpressions") or []]
    return ", ".join(parts) or "all pods"


def _pod_spec(o):
    s = o.get("spec") or {}
    if o["kind"] == "CronJob":
        s = ((s.get("jobTemplate") or {}).get("spec") or {})
    return ((s.get("template") or {}).get("spec") or {})


def _template_labels(o):
    s = o.get("spec") or {}
    if o["kind"] == "CronJob":
        s = ((s.get("jobTemplate") or {}).get("spec") or {})
    return ((s.get("template") or {}).get("metadata") or {}).get("labels") or {}


def endpoints_in(value):
    """host:port strings named by an env value. Credentials, paths and queries are dropped.

    Careful with passwords that contain "/" or "@": for "postgres://u:p@ss/word@db:5432/x" a
    URL parser ends the host part at the first "/", which would turn a piece of the password
    ("ss") into a "host". So: if an "@" appears after the parsed host part, the value is not
    trusted at all, and a host must look like a DNS name or an IP address (contain a dot).
    Single-label names are returned with a leading "?" and are only used if they turn out
    to be a Service of this cluster.
    """
    value = (value or "").strip()
    out = []

    def host_ok(host):
        if not re.match(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", host):
            return None
        return host if "." in host else "?" + host

    if URL_RE.match(value):
        try:
            u = urlsplit(value)
        except ValueError:
            return out
        rest = value.split("://", 1)[1]
        if "@" in rest[len(u.netloc):]:
            return out
        netloc = u.netloc.rsplit("@", 1)[-1]
        for hp in netloc.split(","):
            host, _, port = hp.partition(":")
            host = host_ok(host.strip("[]").lower())
            if not host:
                continue
            port = port if port.isdigit() else str(DEFAULT_PORTS.get(u.scheme.lower(), ""))
            out.append(host + (":" + port if port else ""))
    else:
        for part in value.split(","):
            m = HOSTPORT_RE.match(part.strip())
            host = host_ok(m.group(1).lower()) if m else None
            if host:
                out.append(host + ":" + m.group(3))
    return out


class _Graph:
    def __init__(self):
        self.nodes = {}

    def node(self, kind, ns, name, **facts):
        k = (kind, ns or "", name)
        n = self.nodes.setdefault(k, {"kind": kind, "namespace": ns or "", "name": name,
                                      "facts": {}, "links": [], "_seen": set()})
        n["facts"].update({a: b for a, b in facts.items() if b not in (None, "", [], {})})
        return k

    def link(self, a, rel, b):
        if a == b or a not in self.nodes or b not in self.nodes:
            return
        for src, r, dst in ((a, rel, b), (b, INVERSE[rel], a)):
            sig = (r, dst)
            n = self.nodes[src]
            if sig not in n["_seen"]:
                n["_seen"].add(sig)
                n["links"].append({"rel": r, "kind": dst[0], "namespace": dst[1], "name": dst[2]})


WELL_KNOWN = {"53": "DNS", "80": "HTTP", "443": "HTTPS", "5432": "PostgreSQL database", "6432": "PgBouncer (PostgreSQL pooler)",
              "3306": "MySQL database", "27017": "MongoDB database", "6379": "Redis", "9092": "Kafka", "2049": "NFS file share",
              "111": "NFS portmapper", "3260": "iSCSI storage", "9000": "S3 object storage", "3900": "S3 object storage (Garage)",
              "2379": "etcd", "6443": "Kubernetes API", "9100": "node exporter metrics", "25": "SMTP mail", "587": "SMTP mail"}


last_coverage = None        # the purposes coverage report of the most recent build()


def build(objects, resolve=None, notes=None, purposes=None):
    """resolve: optional host -> IP function, so pg-ha.home.arpa:5000 and 192.168.50.60:5000
    become one Endpoint node instead of two that never meet.
    notes: optional {"Kind/namespace/name": "plain words"}: what a person calls the thing and
    what it is for. Live objects rarely say "media server" or "Patroni VIP"; a note does, and
    it is embedded with the description."""
    g = _Graph()
    by_kind = {}
    for o in objects:
        if o.get("kind") and _md(o).get("name"):
            by_kind.setdefault(o["kind"], []).append(o)

    for o in objects:                                   # every namespace that holds something
        ns = _md(o).get("namespace")
        if ns:
            g.node("Namespace", "", ns)
    for o in by_kind.get("Namespace", []):
        g.node("Namespace", "", _md(o)["name"])

    # ---- nodes -------------------------------------------------------------------------
    for o in by_kind.get("Node", []):
        st, lab = o.get("status") or {}, _md(o).get("labels") or {}
        roles = sorted(k.split("/", 1)[1] for k in lab if k.startswith("node-role.kubernetes.io/"))
        taints = ["%s=%s:%s" % (t.get("key"), t.get("value", ""), t.get("effect"))
                  for t in (o.get("spec") or {}).get("taints") or []]
        cap = st.get("capacity") or {}
        g.node("Node", "", _md(o)["name"], roles=roles, taints=taints, cpu=cap.get("cpu"),
               memory=cap.get("memory"), kubelet=(st.get("nodeInfo") or {}).get("kubeletVersion"),
               os=(st.get("nodeInfo") or {}).get("osImage"))

    # ---- workloads and what their pod template refers to -------------------------------
    workloads = [o for k in WORKLOADS for o in by_kind.get(k, [])]
    for o in workloads:
        kind, ns, name = _key(o)
        spec, ps = o.get("spec") or {}, _pod_spec(o)
        containers = (ps.get("initContainers") or []) + (ps.get("containers") or [])
        w = g.node(kind, ns, name,
                   images=sorted({c.get("image") for c in containers if c.get("image")}),
                   replicas=spec.get("replicas"), schedule=spec.get("schedule"),
                   suspended=spec.get("suspend") or None,
                   host_network=ps.get("hostNetwork") or None,
                   node_selector=ps.get("nodeSelector"),
                   ports=sorted({"%s/%s" % (p.get("containerPort"), p.get("protocol", "TCP"))
                                 for c in containers for p in c.get("ports") or []}))
        for v in ps.get("volumes") or []:
            if v.get("persistentVolumeClaim"):
                g.link(w, "mounts", g.node("PersistentVolumeClaim", ns, v["persistentVolumeClaim"]["claimName"]))
            if v.get("secret"):
                g.link(w, "uses secret", g.node("Secret", ns, v["secret"]["secretName"]))
            if v.get("configMap"):
                g.link(w, "uses config", g.node("ConfigMap", ns, v["configMap"]["name"]))
            for src in (v.get("projected") or {}).get("sources") or []:
                if src.get("secret"):
                    g.link(w, "uses secret", g.node("Secret", ns, src["secret"]["name"]))
                if src.get("configMap"):
                    g.link(w, "uses config", g.node("ConfigMap", ns, src["configMap"]["name"]))
            if v.get("nfs"):
                g.link(w, "connects to", g.node("Endpoint", "", "%s:%s" % (v["nfs"].get("server"), v["nfs"].get("path")), type="NFS export"))
        for t in spec.get("volumeClaimTemplates") or []:   # StatefulSet: <template>-<name>-<n>
            w_claims = g.nodes[w]["facts"].setdefault("claim_templates", [])
            w_claims.append(_md(t).get("name"))
        for s in ps.get("imagePullSecrets") or []:
            g.link(w, "uses secret", g.node("Secret", ns, s["name"]))
        for c in containers:
            for ef in c.get("envFrom") or []:
                if ef.get("secretRef"):
                    g.link(w, "uses secret", g.node("Secret", ns, ef["secretRef"]["name"]))
                if ef.get("configMapRef"):
                    g.link(w, "uses config", g.node("ConfigMap", ns, ef["configMapRef"]["name"]))
            for e in c.get("env") or []:
                vf = e.get("valueFrom") or {}
                if vf.get("secretKeyRef"):
                    g.link(w, "uses secret", g.node("Secret", ns, vf["secretKeyRef"]["name"]))
                if vf.get("configMapKeyRef"):
                    g.link(w, "uses config", g.node("ConfigMap", ns, vf["configMapKeyRef"]["name"]))
                for ep in endpoints_in(e.get("value")):
                    g.nodes[w].setdefault("_endpoints", set()).add(ep)

    # ---- pods: where each workload runs --------------------------------------------------
    owner_of = {}
    for kind in ("ReplicaSet", "Job"):
        for o in by_kind.get(kind, []):
            for ref in _md(o).get("ownerReferences") or []:
                owner_of[(kind, _md(o).get("namespace") or "", _md(o)["name"])] = (ref["kind"], _md(o).get("namespace") or "", ref["name"])
    for p in by_kind.get("Pod", []):
        ns, node = _md(p).get("namespace") or "", (p.get("spec") or {}).get("nodeName")
        if not node or (p.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        for ref in _md(p).get("ownerReferences") or []:
            top = (ref["kind"], ns, ref["name"])
            top = owner_of.get(top, top)
            if top in g.nodes and ("Node", "", node) in g.nodes:
                g.link(top, "runs on", ("Node", "", node))
    # StatefulSet claims are named <template>-<statefulset>-<ordinal>
    for o in by_kind.get("StatefulSet", []):
        k = _key(o)
        for t in g.nodes[k]["facts"].get("claim_templates", []):
            pat = re.compile(r"^%s-%s-\d+$" % (re.escape(t), re.escape(k[2])))
            for c in by_kind.get("PersistentVolumeClaim", []):
                if _md(c).get("namespace") == k[1] and pat.match(_md(c)["name"]):
                    g.link(k, "mounts", g.node("PersistentVolumeClaim", k[1], _md(c)["name"]))

    # ---- storage -------------------------------------------------------------------------
    for o in by_kind.get("StorageClass", []):
        g.node("StorageClass", "", _md(o)["name"], provisioner=o.get("provisioner"),
               reclaim=o.get("reclaimPolicy"), parameters=o.get("parameters"),
               default=((_md(o).get("annotations") or {}).get("storageclass.kubernetes.io/is-default-class") == "true") or None)
    for o in by_kind.get("PersistentVolumeClaim", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        c = g.node(kind, ns, name, size=((s.get("resources") or {}).get("requests") or {}).get("storage"),
                   access=s.get("accessModes"), phase=(o.get("status") or {}).get("phase"))
        if s.get("storageClassName"):
            g.link(c, "uses storage class", g.node("StorageClass", "", s["storageClassName"]))

    # ---- services, ingresses ---------------------------------------------------------------
    def service_for(host):
        """A cluster-internal host name -> Service node key, if that Service is known."""
        labels = host.split(".")
        for o in by_kind.get("Service", []):
            n, ns = _md(o)["name"], _md(o).get("namespace") or ""
            if labels[0] == n and (len(labels) == 1 or labels[1] == ns):
                if len(labels) == 1 or len(labels) == 2 or labels[2:3] == ["svc"]:
                    return ("Service", ns, n)
        return None

    for o in by_kind.get("Service", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        sv = g.node(kind, ns, name, type=s.get("type"), cluster_ip=s.get("clusterIP"),
                    ports=["%s/%s" % (p.get("port"), p.get("protocol", "TCP")) +
                           ("→nodePort %s" % p["nodePort"] if p.get("nodePort") else "") for p in s.get("ports") or []],
                    external_name=s.get("externalName"),
                    selector=_selector_text(s.get("selector")) if s.get("selector") else None)
        if s.get("selector"):
            for w in workloads:
                if _md(w).get("namespace") == ns and _matches(s["selector"], _template_labels(w)):
                    g.link(sv, "exposes", _key(w))
    for o in by_kind.get("Ingress", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        hosts = sorted({r.get("host") for r in s.get("rules") or [] if r.get("host")})
        ig = g.node(kind, ns, name, hosts=hosts, ingress_class=s.get("ingressClassName"),
                    tls=bool(s.get("tls")) or None)
        backends = [s.get("defaultBackend")] + [p.get("backend") for r in s.get("rules") or []
                                                for p in (r.get("http") or {}).get("paths") or []]
        for b in backends:
            svc = ((b or {}).get("service") or {}).get("name")
            if svc:
                g.link(ig, "routes to", g.node("Service", ns, svc))
    for o in by_kind.get("IngressRoute", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        ig = g.node(kind, ns, name, matches=[r.get("match") for r in s.get("routes") or [] if r.get("match")],
                    entry_points=s.get("entryPoints"))
        for r in s.get("routes") or []:
            for sv in r.get("services") or []:
                if sv.get("name") and sv.get("kind", "Service") == "Service":
                    g.link(ig, "routes to", g.node("Service", sv.get("namespace") or ns, sv["name"]))

    # env URLs: a known Service, or an outside endpoint
    for k, n in list(g.nodes.items()):
        for ep in sorted(n.pop("_endpoints", ())):
            unsure = ep.startswith("?")              # single-label name: a Service or nothing
            ep = ep.lstrip("?")
            host = ep.split(":")[0]
            svc = service_for(host) if not re.match(r"^\d+\.\d+\.\d+\.\d+$", host) else None
            if svc is None and "." not in host:
                svc = service_for(host + "." + k[1])
            if svc in g.nodes:
                g.link(k, "connects to", svc); continue
            if unsure:
                continue
            ip = resolve(host) if (resolve and not re.match(r"^\d+\.\d+\.\d+\.\d+$", host)) else None
            e = g.node("Endpoint", "", (ip + ep[len(host):]) if ip else ep)
            if ip:
                names = g.nodes[e]["facts"].setdefault("known_as", [])
                if host not in names: names.append(host)
            g.link(k, "connects to", e)

    # ---- network policies ------------------------------------------------------------------
    for o in by_kind.get("NetworkPolicy", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        sel = s.get("podSelector") or {}
        rules_txt = []
        np = g.node(kind, ns, name, policy_types=s.get("policyTypes"), selects=_selector_text(sel))
        if sel.get("matchLabels") or sel.get("matchExpressions"):
            for w in workloads:
                if _md(w).get("namespace") == ns and _matches(sel, _template_labels(w)):
                    g.link(np, "applies to", _key(w))
        else:
            g.link(np, "applies to", ("Namespace", "", ns))
        for direction, rel, peers_key in (("ingress", "allows ingress from", "from"), ("egress", "allows egress to", "to")):
            for rule in s.get(direction) or []:
                ports = sorted({"%s" % p.get("port") for p in rule.get("ports") or [] if p.get("port") is not None})
                peers = rule.get(peers_key) or []
                if not peers:
                    rules_txt.append("%s: any peer on ports %s" % (direction, ", ".join(ports) or "any"))
                for peer in peers:
                    if peer.get("ipBlock"):
                        cidr = peer["ipBlock"]["cidr"]
                        if cidr.endswith("/32"):
                            for port in ports or [""]:
                                g.link(np, rel, g.node("Endpoint", "", cidr[:-3] + (":" + port if port else "")))
                        else:
                            rules_txt.append("%s: network %s ports %s" % (direction, cidr, ", ".join(ports) or "any"))
                        continue
                    nsel, psel = peer.get("namespaceSelector"), peer.get("podSelector")
                    peer_ns = ((nsel or {}).get("matchLabels") or {}).get("kubernetes.io/metadata.name") if nsel is not None else ns
                    where = ("namespace %s" % peer_ns) if peer_ns else ("namespaces matching %s" % _selector_text(nsel) if nsel else "any namespace")
                    rules_txt.append("%s: %s in %s ports %s" % (direction, "pods " + _selector_text(psel) if psel else "all pods",
                                                               where, ", ".join(ports) or "any"))
                    if peer_ns and psel:
                        for w in workloads:
                            if _md(w).get("namespace") == peer_ns and _matches(psel, _template_labels(w)):
                                g.link(np, rel, _key(w))
                    elif peer_ns and ("Namespace", "", peer_ns) in g.nodes and peer_ns != ns:
                        g.link(np, rel, ("Namespace", "", peer_ns))
        g.nodes[np]["facts"]["rules"] = rules_txt
        # What the policy says, restated for the workloads it covers: similarity search on a
        # workload should find the addresses and peers it is allowed to talk to.
        covered = [(l["kind"], l["namespace"], l["name"]) for l in g.nodes[np]["links"] if l["rel"] == "applies to" and l["kind"] in WORKLOADS]
        for l in list(g.nodes[np]["links"]):
            peer = (l["kind"], l["namespace"], l["name"])
            if l["rel"] == "allows egress to" and l["kind"] != "Namespace":
                for w in covered: g.link(w, "may reach", peer)
            if l["rel"] == "allows ingress from" and l["kind"] in WORKLOADS:
                for w in covered: g.link(w, "may be reached by", peer)

    # ---- external secrets ------------------------------------------------------------------
    for o in by_kind.get("ExternalSecret", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        keys = sorted({(d.get("remoteRef") or {}).get("key") for d in s.get("data") or []} |
                      {(d.get("extract") or {}).get("key") for d in s.get("dataFrom") or []} - {None})
        es = g.node(kind, ns, name, store=(s.get("secretStoreRef") or {}).get("name"),
                    remote_keys=[k for k in keys if k], refresh=s.get("refreshInterval"))
        g.link(g.node("Secret", ns, (s.get("target") or {}).get("name") or name), "created by", es)

    # ---- ArgoCD ------------------------------------------------------------------------------
    for o in by_kind.get("Application", []):
        kind, ns, name = _key(o)
        s, st = o.get("spec") or {}, o.get("status") or {}
        srcs = s.get("sources") or ([s["source"]] if s.get("source") else [])
        app = g.node(kind, ns, name,
                     sources=["%s %s" % (x.get("repoURL", "").rsplit("/", 1)[-1], x.get("path") or x.get("chart") or "") for x in srcs],
                     destination_namespace=(s.get("destination") or {}).get("namespace"),
                     sync=(st.get("sync") or {}).get("status"), health=(st.get("health") or {}).get("status"),
                     automated=bool((s.get("syncPolicy") or {}).get("automated")) or None)
        for r in st.get("resources") or []:
            k = (r.get("kind"), r.get("namespace") or "", r.get("name"))
            if k in g.nodes:
                g.link(k, "managed by", app)

    # ---- monitoring ----------------------------------------------------------------------------
    for o in by_kind.get("PrometheusRule", []):
        kind, ns, name = _key(o)
        alerts, recording = [], 0
        rule = g.node(kind, ns, name)
        for grp in (o.get("spec") or {}).get("groups") or []:
            for r in grp.get("rules") or []:
                if not r.get("alert"):
                    recording += 1
                    continue
                alerts.append(r["alert"])
                ann = r.get("annotations") or {}
                a = g.node("Alert", ns, "%s/%s" % (name, r["alert"]), alert=r["alert"], group=grp.get("name"),
                           expr=" ".join(str(r.get("expr", "")).split())[:600],
                           severity=(r.get("labels") or {}).get("severity"), wait=r.get("for"),
                           summary=(ann.get("summary") or "")[:300], description=(ann.get("description") or "")[:400])
                g.link(a, "part of", rule)
                for op, val in NS_MATCHER_RE.findall(str(r.get("expr", ""))):
                    for target in (val.split("|") if op == "=~" else [val]):
                        if ("Namespace", "", target) in g.nodes:
                            g.link(a, "watches namespace", ("Namespace", "", target))
        g.nodes[rule]["facts"].update(alerts=alerts, recording_rules=recording or None)
    for mk in ("ServiceMonitor", "PodMonitor"):
        for o in by_kind.get(mk, []):
            kind, ns, name = _key(o)
            s = o.get("spec") or {}
            nss = (s.get("namespaceSelector") or {})
            target_ns = None if nss.get("any") else (nss.get("matchNames") or [ns])
            m = g.node(kind, ns, name, selects=_selector_text(s.get("selector")),
                       endpoints=[e.get("port") or e.get("targetPort") for e in s.get("endpoints") or s.get("podMetricsEndpoints") or []])
            pool = by_kind.get("Service", []) if mk == "ServiceMonitor" else workloads
            for t in pool:
                labels = (_md(t).get("labels") or {}) if mk == "ServiceMonitor" else _template_labels(t)
                if (target_ns is None or _md(t).get("namespace") in target_ns) and (s.get("selector") or {}) and _matches(s["selector"], labels):
                    g.link(m, "scrapes", _key(t))
    for o in by_kind.get("ScrapeConfig", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        m = g.node(kind, ns, name, job=s.get("jobName"), metrics_path=s.get("metricsPath"))
        for sc in s.get("staticConfigs") or []:
            for t in sc.get("targets") or []:
                t = str(t)
                for ep in (endpoints_in(t) if "://" in t else [t.split("/")[0]]):
                    if not ep.startswith("?"):
                        g.link(m, "scrapes", g.node("Endpoint", "", ep))

    # ---- backups -----------------------------------------------------------------------------
    for o in by_kind.get("Schedule", []):
        kind, ns, name = _key(o)
        s = o.get("spec") or {}
        t = s.get("template") or {}
        b = g.node(kind, ns, name, schedule=s.get("schedule"), ttl=t.get("ttl"), paused=s.get("paused") or None,
                   storage_location=t.get("storageLocation"), excluded_namespaces=t.get("excludedNamespaces"),
                   volumes_by_file_copy=t.get("defaultVolumesToFsBackup"))
        inc = t.get("includedNamespaces") or []
        for target in ([n[2] for n in g.nodes if n[0] == "Namespace"] if (not inc or "*" in inc) else inc):
            if target not in (t.get("excludedNamespaces") or []) and ("Namespace", "", target) in g.nodes:
                g.link(b, "backs up", ("Namespace", "", target))

    # ---- config maps given as metadata only ---------------------------------------------------
    for k, n in g.nodes.items():
        if k[0] == "Endpoint":
            host, _, port = k[2].partition(":")
            if port in WELL_KNOWN:
                n["facts"]["usual_service"] = WELL_KNOWN[port]
    for k, n in g.nodes.items():
        n.pop("_seen", None); n.pop("_endpoints", None)
    for k in [k for k in g.nodes if k[0] in NOT_INDEXED]:
        del g.nodes[k]
    counts = {}
    for (kind, ns, _name) in g.nodes:
        if ns:
            counts.setdefault(ns, {}).setdefault(kind, 0)
            counts[ns][kind] += 1
    global last_coverage
    last_coverage = _purposes.assign(g.nodes, purposes)
    for k, n in g.nodes.items():
        ref = "/".join(x for x in k if x)
        if notes and notes.get(ref):
            n["facts"]["note"] = notes[ref]
        if k[0] == "Namespace":
            n["facts"]["holds"] = counts.get(k[2], {})
        role = role_of(n)
        if role:
            n["role"] = role
        n["text"] = display_text(n)
        n["embed_text"] = meaning_text(n)
    return g.nodes


def role_of(n):
    """A phrase for what this resource does for its application, from its kind and direct links.
    None when the kind has no fixed role or the link that would name it is missing."""
    kind, f = n["kind"], n["facts"]
    def first(rel, kinds=None):
        hits = sorted((l["kind"], l["name"]) for l in n["links"] if l["rel"] == rel and (kinds is None or l["kind"] in kinds))
        return "%s %s" % hits[0] if hits else None
    if kind == "Service":
        t = first("exposes")
        return "the Service in front of %s" % t if t else None
    if kind == "CronJob":
        return "a scheduled job (%s)" % f["schedule"] if f.get("schedule") else None
    if kind == "ExternalSecret":
        t = first("creates", ("Secret",))
        return "supplies the credentials in %s" % t if t else None
    if kind == "PersistentVolumeClaim":
        t = first("mounted by")
        return "storage for %s" % t if t else None
    if kind in ("Ingress", "IngressRoute"):
        # An Ingress has `hosts`; an IngressRoute has match rules such as Host(`a.example.org`) && PathPrefix(`/x`).
        hosts = list(f.get("hosts") or []) or sorted({h for m in f.get("matches") or [] for h in re.findall(r"Host(?:SNI)?\(`([^`]+)`\)", str(m))})
        return "the route for %s" % ", ".join(hosts[:3]) if hosts else None
    if kind == "NetworkPolicy":
        return "a network rule for pods %s" % f["selects"] if f.get("selects") else None
    if kind in ("ServiceMonitor", "PodMonitor"):
        t = first("scrapes")
        return "tells Prometheus to scrape %s" % t if t else None
    return None


def _ref(l, home_ns):
    ns = " in %s" % l["namespace"] if l["namespace"] and l["namespace"] != home_ns else ""
    return "%s %s%s" % (l["kind"], l["name"], ns)


# Relations that say what the network policies would allow, not what a resource is. A busy
# namespace gives every workload dozens of them, all alike; shown as a count.
REACH_RELS = frozenset({"may reach", "may be reached by", "may reach into", "reachable from",
                        "egress allowed from", "ingress allowed to"})


def _head(n):
    kind, ns, name = n["kind"], n["namespace"], n["name"]
    return "%s %s" % (kind, name) + (" in namespace %s." % ns if ns else ".")


def _meaning(n):
    """Plain-words lines: the application's purpose and this resource's role in it."""
    lines = []
    if n.get("purpose"):
        lines.append(n["purpose"])
    if n.get("role"):
        lines.append("Role: %s." % n["role"].rstrip("."))
    return lines


def _what(n):
    """Note and the sentences particular to a kind."""
    kind, f, lines = n["kind"], n["facts"], []
    if f.get("note"):
        lines.append(f["note"])
    if kind == "Secret":
        lines.append("A Secret known only by name, from the resources that refer to it. Its values are not indexed.")
    if kind == "ConfigMap":
        lines.append("A ConfigMap known only by name, from the resources that refer to it. Its contents are not indexed.")
    if kind == "Endpoint":
        lines.append("An address outside the cluster's own resources (%s) that resources here connect to, scrape or allow." % f.get("type", "host and port"))
    if kind == "Alert":
        lines.append("Alert %s, severity %s%s. Fires when: %s" % (f.get("alert"), f.get("severity", "unset"),
                     ", after %s" % f["wait"] if f.get("wait") else "", f.get("expr", "")))
        for a in ("summary", "description"):
            if f.get(a): lines.append(f[a])
    if kind == "Namespace" and f.get("holds"):
        lines.append("Holds " + ", ".join("%d %s" % (c, k) for k, c in sorted(f["holds"].items())) + ".")
    return lines


def _facts(n):
    lines = []
    skip = {"note", "alert", "expr", "summary", "description", "holds", "wait", "severity", "claim_templates", "type"}
    for a, v in n["facts"].items():
        if a in skip or v in (None, "", [], {}):
            continue
        if isinstance(v, dict):
            v = ", ".join("%s=%s" % kv for kv in sorted(v.items()))
        elif isinstance(v, (list, tuple)):
            v = "; ".join(str(x) for x in v[:MAX_LISTED]) + (" and %d more" % (len(v) - MAX_LISTED) if len(v) > MAX_LISTED else "")
        lines.append("%s: %s" % (a.replace("_", " "), v))
    return lines


def _links(n, count_reach=False):
    groups, lines = {}, []
    for l in n["links"]:
        groups.setdefault(l["rel"], []).append(_ref(l, n["namespace"]))
    for rel in sorted(groups):
        refs = sorted(groups[rel])
        if count_reach and rel in REACH_RELS:
            lines.append("%s %d resource%s; see neighbourhood." % (rel.capitalize(), len(refs), "" if len(refs) == 1 else "s"))
            continue
        more = " and %d more" % (len(refs) - MAX_LISTED) if len(refs) > MAX_LISTED else ""
        lines.append("%s %s%s." % (rel.capitalize(), ", ".join(refs[:MAX_LISTED]), more))
    return lines


def describe(n):
    """The full text: what the resource is, its facts, and every connection. Used for exact-word
    matching (the sparse vector); it is neither shown nor embedded."""
    return "\n".join([_head(n)] + _what(n) + _facts(n) + _links(n))


def meaning_text(n):
    """The text that is embedded: what the resource is and is for. No connections: the lists of
    what a workload may reach are nearly the same for every workload in a namespace, and with
    them in the text every resource looked like its neighbours."""
    return "\n".join([_head(n)] + _meaning(n) + _what(n) + _facts(n))


def display_text(n):
    """The text a search result shows: meaning first, then facts, then direct connections, with
    reachability as counts."""
    return "\n".join([_head(n)] + _meaning(n) + _what(n) + _facts(n) + _links(n, count_reach=True))
