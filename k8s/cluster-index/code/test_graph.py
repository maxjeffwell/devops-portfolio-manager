"""Tests for the link extraction. Run: python3 -m unittest k8s/cluster-index/code/test_graph.py"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import graph


def meta(name, ns=None, labels=None, owners=None):
    m = {"name": name}
    if ns: m["namespace"] = ns
    if labels: m["labels"] = labels
    if owners: m["ownerReferences"] = owners
    return m


DEPLOY = {"kind": "Deployment", "metadata": meta("web", "shop"), "spec": {"replicas": 2, "template": {
    "metadata": {"labels": {"app": "web"}},
    "spec": {"containers": [{
        "name": "web", "image": "example/web:1.2",
        "env": [
            {"name": "DATABASE_URL", "value": "postgres://user:hunter2@pg-ha.home.arpa:5000/shop?sslmode=require"},
            {"name": "API_KEY", "valueFrom": {"secretKeyRef": {"name": "web-secrets", "key": "api"}}},
            {"name": "PLAIN", "value": "not a url"},
        ],
        "envFrom": [{"configMapRef": {"name": "web-config"}}],
        "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
        "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "web-data"}},
                    {"name": "tls", "secret": {"secretName": "web-tls"}}]}}}}
RS = {"kind": "ReplicaSet", "metadata": meta("web-5d9", "shop", owners=[{"kind": "Deployment", "name": "web"}])}
POD = {"kind": "Pod", "metadata": meta("web-5d9-abcde", "shop", {"app": "web"}, [{"kind": "ReplicaSet", "name": "web-5d9"}]),
       "spec": {"nodeName": "node-a"}, "status": {"phase": "Running"}}
SVC = {"kind": "Service", "metadata": meta("web", "shop"), "spec": {"selector": {"app": "web"}, "ports": [{"port": 80}]}}
ING = {"kind": "Ingress", "metadata": meta("web", "shop"), "spec": {"rules": [{"host": "shop.example.org", "http": {"paths": [
    {"backend": {"service": {"name": "web", "port": {"number": 80}}}}]}}]}}
PVC = {"kind": "PersistentVolumeClaim", "metadata": meta("web-data", "shop"),
       "spec": {"storageClassName": "fast", "volumeName": "pv-1", "resources": {"requests": {"storage": "5Gi"}}}}
NP = {"kind": "NetworkPolicy", "metadata": meta("web-egress", "shop"), "spec": {
    "podSelector": {"matchLabels": {"app": "web"}}, "policyTypes": ["Egress"],
    "egress": [{"to": [{"ipBlock": {"cidr": "10.9.9.9/32"}}], "ports": [{"port": 5000, "protocol": "TCP"}]}]}}
ES = {"kind": "ExternalSecret", "metadata": meta("web-externalsecret", "shop"), "spec": {
    "target": {"name": "web-secrets"}, "secretStoreRef": {"name": "doppler"},
    "data": [{"secretKey": "api", "remoteRef": {"key": "SHOP_API_KEY"}}]}}
APP = {"kind": "Application", "metadata": meta("shop", "argocd"), "spec": {"source": {"path": "k8s/shop"}},
       "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"},
                  "resources": [{"kind": "Deployment", "namespace": "shop", "name": "web"}]}}
RULE = {"kind": "PrometheusRule", "metadata": meta("shop-alerts", "monitoring"), "spec": {"groups": [{"name": "shop", "rules": [
    {"alert": "ShopDown", "expr": 'up{namespace="shop"} == 0', "labels": {"severity": "critical"},
     "annotations": {"summary": "The shop is down"}}]}]}}
NODE = {"kind": "Node", "metadata": meta("node-a", labels={"kubernetes.io/hostname": "node-a"}),
        "status": {"capacity": {"cpu": "4", "memory": "16Gi"}}}
ALL = [DEPLOY, RS, POD, SVC, ING, PVC, NP, ES, APP, RULE, NODE]


def rels(g, key):
    return {(l["rel"], l["kind"], l["name"]) for l in g[key]["links"]}


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.g = graph.build(ALL)

    def test_workload_references(self):
        r = rels(self.g, ("Deployment", "shop", "web"))
        self.assertIn(("mounts", "PersistentVolumeClaim", "web-data"), r)
        self.assertIn(("uses secret", "Secret", "web-secrets"), r)
        self.assertIn(("uses secret", "Secret", "web-tls"), r)
        self.assertIn(("uses config", "ConfigMap", "web-config"), r)

    def test_workload_runs_on_node_through_owner_chain(self):
        self.assertIn(("runs on", "Node", "node-a"), rels(self.g, ("Deployment", "shop", "web")))
        self.assertIn(("runs", "Deployment", "web"), rels(self.g, ("Node", "", "node-a")))

    def test_service_and_ingress(self):
        self.assertIn(("exposes", "Deployment", "web"), rels(self.g, ("Service", "shop", "web")))
        self.assertIn(("routes to", "Service", "web"), rels(self.g, ("Ingress", "shop", "web")))
        self.assertIn(("exposed by", "Service", "web"), rels(self.g, ("Deployment", "shop", "web")))

    def test_network_policy_selects_and_names_its_endpoint(self):
        r = rels(self.g, ("NetworkPolicy", "shop", "web-egress"))
        self.assertIn(("applies to", "Deployment", "web"), r)
        self.assertIn(("allows egress to", "Endpoint", "10.9.9.9:5000"), r)

    def test_url_in_env_becomes_endpoint_without_credentials(self):
        self.assertIn(("connects to", "Endpoint", "pg-ha.home.arpa:5000"), rels(self.g, ("Deployment", "shop", "web")))
        blob = repr(self.g)
        self.assertNotIn("hunter2", blob)
        self.assertNotIn("user:", blob)
        self.assertNotIn("sslmode", blob)

    def test_secret_is_derived_never_read(self):
        s = self.g[("Secret", "shop", "web-secrets")]
        self.assertIn(("used by", "Deployment", "web"), rels(self.g, ("Secret", "shop", "web-secrets")))
        self.assertIn(("created by", "ExternalSecret", "web-externalsecret"), rels(self.g, ("Secret", "shop", "web-secrets")))
        self.assertIn("SHOP_API_KEY", self.g[("ExternalSecret", "shop", "web-externalsecret")]["text"])
        self.assertIn("values are not indexed", s["text"])

    def test_argocd_and_storage_and_alerts(self):
        self.assertIn(("managed by", "Application", "shop"), rels(self.g, ("Deployment", "shop", "web")))
        self.assertIn(("uses storage class", "StorageClass", "fast"), rels(self.g, ("PersistentVolumeClaim", "shop", "web-data")))
        self.assertIn(("watches namespace", "Namespace", "shop"), rels(self.g, ("Alert", "monitoring", "shop-alerts/ShopDown")))

    def test_description_carries_the_situation(self):
        t = self.g[("NetworkPolicy", "shop", "web-egress")]["text"]
        for want in ("shop", "Deployment web", "10.9.9.9:5000"):
            self.assertIn(want, t)
        t = self.g[("Deployment", "shop", "web")]["text"]
        for want in ("example/web:1.2", "node-a", "web-data", "pg-ha.home.arpa:5000", "Application shop"):
            self.assertIn(want, t)

    def test_resolved_host_and_literal_address_meet_in_one_endpoint(self):
        g = graph.build(ALL + [{"kind": "NetworkPolicy", "metadata": meta("db", "shop"), "spec": {
            "podSelector": {"matchLabels": {"app": "web"}},
            "egress": [{"to": [{"ipBlock": {"cidr": "10.1.2.3/32"}}], "ports": [{"port": 5000}]}]}}],
            resolve=lambda h: "10.1.2.3" if h == "pg-ha.home.arpa" else None)
        r = rels(g, ("Endpoint", "", "10.1.2.3:5000"))
        self.assertIn(("connected from", "Deployment", "web"), r)
        self.assertIn(("egress allowed from", "NetworkPolicy", "db"), r)
        self.assertIn("pg-ha.home.arpa", g[("Endpoint", "", "10.1.2.3:5000")]["text"])

    def test_policy_is_restated_on_the_workload_it_covers(self):
        self.assertIn(("may reach", "Endpoint", "10.9.9.9:5000"), rels(self.g, ("Deployment", "shop", "web")))
        self.assertIn(("reachable from", "Deployment", "web"), rels(self.g, ("Endpoint", "", "10.9.9.9:5000")))
        self.assertIn("10.9.9.9:5000", self.g[("Deployment", "shop", "web")]["text"])

    def test_endpoint_gets_a_usual_service_and_notes_are_embedded(self):
        g = graph.build(ALL + [{"kind": "NetworkPolicy", "metadata": meta("db", "shop"), "spec": {
            "podSelector": {"matchLabels": {"app": "web"}},
            "egress": [{"to": [{"ipBlock": {"cidr": "10.1.2.3/32"}}], "ports": [{"port": 5432}]}]}}],
            notes={"Endpoint/10.1.2.3:5432": "The main database address.", "Deployment/shop/web": "The shop front."})
        t = g[("Endpoint", "", "10.1.2.3:5432")]["text"]
        self.assertIn("PostgreSQL", t)
        self.assertIn("The main database address.", t)
        self.assertIn("The shop front.", g[("Deployment", "shop", "web")]["text"])

    def test_password_with_slash_or_at_never_becomes_a_host(self):
        for bad in ("postgres://u:p@ss/word@db.example.org:5432/x", "postgres://u:pa/ss@db.example.org/x",
                    "redis://:s3cr3t/x@cache:6379", "https://user:tok@en@host.example.org/"):
            got = graph.endpoints_in(bad)
            for piece in ("ss", "pa", "s3cr3t", "tok", "en", "word"):
                self.assertNotIn(piece, [g.lstrip("?").split(":")[0] for g in got], bad)
        self.assertEqual(graph.endpoints_in("postgres://u:pw@db.example.org:5432/x?sslmode=require"), ["db.example.org:5432"])
        self.assertEqual(graph.endpoints_in("mongodb://u:pw@a.example.org:27017,b.example.org:27017/db"),
                         ["a.example.org:27017", "b.example.org:27017"])

    def test_single_label_host_is_used_only_if_it_is_a_service(self):
        d = {"kind": "Deployment", "metadata": meta("api", "shop"), "spec": {"template": {"metadata": {"labels": {"app": "api"}},
             "spec": {"containers": [{"name": "c", "image": "x", "env": [
                 {"name": "A", "value": "http://web:80/"}, {"name": "B", "value": "http://hunter2:80/"}]}]}}}}
        g = graph.build(ALL + [d])
        r = rels(g, ("Deployment", "shop", "api"))
        self.assertIn(("connects to", "Service", "web"), r)
        self.assertFalse([k for k in g if "hunter2" in k[2]])

    def test_configmaps_exist_only_by_reference(self):
        g = graph.build(ALL + [{"kind": "ConfigMap", "metadata": meta("kube-root-ca.crt", "shop")}])
        self.assertNotIn(("ConfigMap", "shop", "kube-root-ca.crt"), g)
        self.assertIn(("ConfigMap", "shop", "web-config"), g)

    def test_pods_and_replicasets_are_not_indexed(self):
        self.assertFalse([k for k in self.g if k[0] in ("Pod", "ReplicaSet")])


if __name__ == "__main__":
    unittest.main()
