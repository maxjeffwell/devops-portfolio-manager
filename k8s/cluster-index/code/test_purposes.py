"""Tests for purpose statements and roles. Run: python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'"""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import purposes, graph, fingerprint


def n(kind, ns, name, links=(), **facts):
    return {"kind": kind, "namespace": ns, "name": name, "facts": dict(facts),
            "links": [{"rel": r, "kind": k, "namespace": s, "name": m} for r, k, s, m in links]}


def nodes():
    app = ("managed by", "Application", "argocd", "shop")
    items = [
        n("Application", "argocd", "shop"), n("Application", "argocd", "blog"),
        n("Deployment", "shop", "web", [app], images="example/web:1"),
        n("Service", "shop", "web", [app, ("exposes", "Deployment", "shop", "web")]),
        n("Deployment", "tools", "helper"), n("Namespace", "", "tools"),
        n("Endpoint", "", "10.0.0.5:5432"), n("Deployment", "other", "loose"),
    ]
    return {(x["kind"], x["namespace"], x["name"]): x for x in items}


def loaded(**entries):
    return {"written": "2026-12-26", "entries": {k.replace("__", "/"): v for k, v in entries.items()}}


SHOP = {"text": "The web shop people buy from.", "written_for": ""}


class Load(unittest.TestCase):
    def _load(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write(content)
        msgs = []
        try:
            return purposes.load(f.name, msgs.append), msgs
        finally:
            os.unlink(f.name)

    def test_missing_file_gives_no_entries_and_one_log_line(self):
        msgs = []
        self.assertEqual(purposes.load("/nonexistent/purposes.json", msgs.append), {"written": None, "entries": {}})
        self.assertEqual(len(msgs), 1)

    def test_malformed_json_gives_no_entries(self):
        for bad in ("{not json", "[]", '{"entries": []}', '{"entries": {"Namespace/x": "just a string"}}', '{"entries": {"Namespace/x": {"text": 5}}}'):
            got, msgs = self._load(bad)
            self.assertEqual(got, {"written": None, "entries": {}}, bad)
            self.assertEqual(len(msgs), 1, bad)

    def test_too_many_entries_is_refused(self):
        got, msgs = self._load(json.dumps({"written": "2026-12-26", "entries": {"Namespace/n%d" % i: {"text": "x", "written_for": ""} for i in range(2001)}}))
        self.assertEqual(got["entries"], {})
        self.assertEqual(len(msgs), 1)

    def test_good_file_loads(self):
        got, msgs = self._load(json.dumps({"written": "2026-12-26", "entries": {"Namespace/tools": {"text": "Helpers.", "written_for": ""}}}))
        self.assertEqual(got["entries"]["Namespace/tools"]["text"], "Helpers.")
        self.assertEqual(msgs, [])


class Assign(unittest.TestCase):
    def test_application_statement_is_inherited_by_its_parts(self):
        g = nodes()
        purposes.assign(g, loaded(Application__argocd__shop=SHOP))
        for k in (("Application", "argocd", "shop"), ("Deployment", "shop", "web"), ("Service", "shop", "web")):
            self.assertEqual(g[k]["purpose"], SHOP["text"], k)
        self.assertNotIn("purpose", g[("Deployment", "other", "loose")])

    def test_namespace_statement_used_when_no_application(self):
        g = nodes()
        purposes.assign(g, loaded(Namespace__tools={"text": "Small helper tools.", "written_for": ""}, Namespace__shop={"text": "ns text", "written_for": ""},
                                  Application__argocd__shop=SHOP))
        self.assertEqual(g[("Deployment", "tools", "helper")]["purpose"], "Small helper tools.")
        self.assertEqual(g[("Namespace", "", "tools")]["purpose"], "Small helper tools.")
        self.assertEqual(g[("Deployment", "shop", "web")]["purpose"], SHOP["text"])      # application beats namespace

    def test_own_statement_wins(self):
        g = nodes()
        own = {"text": "The main PostgreSQL database, outside the cluster.", "written_for": ""}
        purposes.assign(g, loaded(**{"Endpoint__10.0.0.5:5432": own, "Deployment__shop__web": {"text": "Own words.", "written_for": ""}, "Application__argocd__shop": SHOP}))
        self.assertEqual(g[("Endpoint", "", "10.0.0.5:5432")]["purpose"], own["text"])
        self.assertEqual(g[("Deployment", "shop", "web")]["purpose"], "Own words.")

    def test_purpose_is_not_a_fact(self):
        g = nodes()
        before = {k: (dict(v["facts"]), fingerprint.config_hash(v)) for k, v in g.items()}
        purposes.assign(g, loaded(Application__argocd__shop=SHOP, Namespace__tools={"text": "t", "written_for": ""}))
        for k, v in g.items():
            self.assertEqual((v["facts"], fingerprint.config_hash(v)), before[k], k)

    def test_stale_when_membership_changed(self):
        g = nodes()
        h = purposes.membership_hash(["Deployment/shop/web", "Service/shop/web"])
        cov = purposes.assign(g, loaded(Application__argocd__shop=dict(SHOP, written_for=h)))
        self.assertEqual(cov["stale"], [])
        g2 = nodes()
        g2[("ConfigMap", "shop", "extra")] = n("ConfigMap", "shop", "extra", [("managed by", "Application", "argocd", "shop")])
        self.assertEqual(purposes.assign(g2, loaded(Application__argocd__shop=dict(SHOP, written_for=h)))["stale"], ["shop"])

    def test_uncovered_applications_listed(self):
        cov = purposes.assign(nodes(), loaded(Application__argocd__shop=dict(SHOP, written_for=purposes.membership_hash(["Deployment/shop/web", "Service/shop/web"]))))
        self.assertEqual((cov["written"], cov["applications"], cov["covered"], cov["uncovered"], cov["stale"]), ("2026-12-26", 2, 1, ["blog"], []))
        empty = purposes.assign(nodes(), {"written": None, "entries": {}})
        self.assertEqual((empty["covered"], empty["uncovered"]), (0, ["blog", "shop"]))

    def test_generated_name_suffix_does_not_make_a_statement_stale(self):
        def g(suffix):
            x = nodes()
            x[("ConfigMap", "shop", "web-code-" + suffix)] = n("ConfigMap", "shop", "web-code-" + suffix, [("managed by", "Application", "argocd", "shop")])
            return x
        m1, m2 = purposes.members(g("46mdtmtfkb")), purposes.members(g("c9h9gdkk64"))
        self.assertEqual(purposes.membership_hash(m1["shop"]), purposes.membership_hash(m2["shop"]))
        plain = nodes()
        plain[("ConfigMap", "shop", "web-settings")] = n("ConfigMap", "shop", "web-settings", [("managed by", "Application", "argocd", "shop")])
        self.assertIn("ConfigMap/shop/web-settings", purposes.members(plain)["shop"])

    def test_membership_hash_ignores_order(self):
        self.assertEqual(purposes.membership_hash(["b", "a"]), purposes.membership_hash(["a", "b"]))
        self.assertEqual(len(purposes.membership_hash(["a"])), 16)


class Role(unittest.TestCase):
    def test_role_phrases(self):
        r = graph.role_of
        self.assertEqual(r(n("Service", "shop", "web", [("exposes", "Deployment", "shop", "web")])), "the Service in front of Deployment web")
        self.assertEqual(r(n("CronJob", "shop", "dump", schedule="0 2 * * *")), "a scheduled job (0 2 * * *)")
        self.assertEqual(r(n("ExternalSecret", "shop", "web-externalsecret", [("creates", "Secret", "shop", "web-secrets")])), "supplies the credentials in Secret web-secrets")
        self.assertEqual(r(n("PersistentVolumeClaim", "shop", "data", [("mounted by", "StatefulSet", "shop", "db")])), "storage for StatefulSet db")
        self.assertEqual(r(n("Ingress", "shop", "web", hosts=["shop.example.org"])), "the route for shop.example.org")
        self.assertEqual(r(n("IngressRoute", "shop", "web", hosts=["a.example.org", "b.example.org"])), "the route for a.example.org, b.example.org")
        self.assertEqual(r(n("NetworkPolicy", "shop", "web-egress", selects="app=web")), "a network rule for pods app=web")
        self.assertEqual(r(n("ServiceMonitor", "shop", "web", [("scrapes", "Service", "shop", "web")])), "tells Prometheus to scrape Service web")
        self.assertEqual(r(n("PodMonitor", "shop", "web", [("scrapes", "Deployment", "shop", "web")])), "tells Prometheus to scrape Deployment web")

    def test_ingressroute_built_from_a_real_object_gets_its_hosts(self):
        route = {"kind": "IngressRoute", "metadata": {"name": "web", "namespace": "shop"}, "spec": {"entryPoints": ["websecure"], "routes": [
            {"match": "Host(`shop.example.org`) && PathPrefix(`/api`)", "services": [{"name": "web", "port": 80}]},
            {"match": "Host(`www.example.org`) || Host(`shop.example.org`)", "services": [{"name": "web", "port": 80}]}]}}
        g = graph.build([route])
        self.assertEqual(g[("IngressRoute", "shop", "web")]["role"], "the route for shop.example.org, www.example.org")
        no_host = dict(route, spec={"routes": [{"match": "PathPrefix(`/metrics`)", "services": [{"name": "web", "port": 80}]}]})
        self.assertNotIn("role", graph.build([no_host])[("IngressRoute", "shop", "web")])

    def test_no_role_without_the_link_or_for_other_kinds(self):
        for x in (n("Service", "shop", "headless"), n("Deployment", "shop", "web"), n("PersistentVolumeClaim", "shop", "orphan"), n("CronJob", "shop", "x")):
            self.assertIsNone(graph.role_of(x))


if __name__ == "__main__":
    unittest.main()
