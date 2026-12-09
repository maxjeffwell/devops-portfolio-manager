"""Read-only Kubernetes API client, standard library only.

In a pod it uses the service account. Outside, set KUBE_API to a `kubectl proxy` address.
Secrets and ConfigMaps are deliberately absent from WANTED: this code never asks for them.
Both are known only by the names other resources use to refer to them.
"""
import json, os, ssl, urllib.request

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
# (API group, plural, kind, metadata_only)
WANTED = [
    ("", "nodes", "Node", False), ("", "namespaces", "Namespace", False),
    ("", "pods", "Pod", False), ("", "services", "Service", False),
    ("", "persistentvolumeclaims", "PersistentVolumeClaim", False),
    ("apps", "deployments", "Deployment", False), ("apps", "statefulsets", "StatefulSet", False),
    ("apps", "daemonsets", "DaemonSet", False), ("apps", "replicasets", "ReplicaSet", True),
    ("batch", "cronjobs", "CronJob", False), ("batch", "jobs", "Job", True),
    ("networking.k8s.io", "ingresses", "Ingress", False),
    ("networking.k8s.io", "networkpolicies", "NetworkPolicy", False),
    ("storage.k8s.io", "storageclasses", "StorageClass", False),
    ("argoproj.io", "applications", "Application", False),
    ("monitoring.coreos.com", "prometheusrules", "PrometheusRule", False),
    ("monitoring.coreos.com", "servicemonitors", "ServiceMonitor", False),
    ("monitoring.coreos.com", "podmonitors", "PodMonitor", False),
    ("monitoring.coreos.com", "scrapeconfigs", "ScrapeConfig", False),
    ("external-secrets.io", "externalsecrets", "ExternalSecret", False),
    ("velero.io", "schedules", "Schedule", False),
    ("traefik.io", "ingressroutes", "IngressRoute", False),
]
META = "application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1"


class Kube:
    def __init__(self):
        self.base = os.environ.get("KUBE_API")
        self.headers, self.ctx = {}, None
        if not self.base:
            self.base = "https://%s:%s" % (os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"])
            self.headers["Authorization"] = "Bearer " + open(SA + "/token").read().strip()
            self.ctx = ssl.create_default_context(cafile=SA + "/ca.crt")

    def get(self, path, accept="application/json"):
        req = urllib.request.Request(self.base + path, headers=dict(self.headers, Accept=accept))
        with urllib.request.urlopen(req, context=self.ctx, timeout=60) as r:
            return json.load(r)

    def versions_of(self, group):
        """API path prefixes for a group, preferred version first. A resource may exist only
        in an older version (ScrapeConfig is v1alpha1 while the group prefers v1)."""
        if not group:
            return ["/api/v1"]
        try:
            g = self.get("/apis/" + group)
        except Exception:
            return []
        pref = g["preferredVersion"]["groupVersion"]
        return ["/apis/" + pref] + ["/apis/" + v["groupVersion"] for v in g["versions"] if v["groupVersion"] != pref]

    def list(self, prefix, plural, kind, metadata_only):
        out, cont = [], ""
        while True:
            page = self.get("%s/%s?limit=500%s" % (prefix, plural, "&continue=" + cont if cont else ""),
                            META if metadata_only else "application/json")
            for o in page.get("items") or []:
                o["kind"] = kind
                (o.get("metadata") or {}).pop("managedFields", None)
                out.append(o)
            cont = (page.get("metadata") or {}).get("continue") or ""
            if not cont:
                return out

    def everything(self, log=print):
        """All wanted objects. Kinds that could not be listed are recorded in self.skipped."""
        objs, prefixes = [], {}
        self.skipped = []
        for group, plural, kind, meta_only in WANTED:
            if group not in prefixes:
                prefixes[group] = self.versions_of(group)
            if not prefixes[group]:
                log("skip %s (API group %s not served)" % (kind, group)); self.skipped.append(kind); continue
            err = None
            for prefix in prefixes[group]:
                try:
                    objs += self.list(prefix, plural, kind, meta_only); err = None; break
                except Exception as e:
                    err = e
            if err:
                log("skip %s: %s" % (kind, err)); self.skipped.append(kind)
        return objs
