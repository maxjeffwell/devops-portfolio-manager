"""Tests for the configuration fingerprint. Run: python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'"""
import copy, os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import fingerprint


def node(**facts):
    base = {"kind": "Deployment", "namespace": "shop", "name": "web", "text": "Deployment shop/web.",
            "facts": {"image": "example/web:1.2", "sync": "Synced", "phase": "Bound", "health": "Healthy"},
            "links": [{"rel": "mounts", "kind": "PersistentVolumeClaim", "namespace": "shop", "name": "web-data"},
                      {"rel": "runs on", "kind": "Node", "namespace": "", "name": "node-a"}]}
    base["facts"].update(facts)
    return base


class ConfigHash(unittest.TestCase):
    def test_runtime_fact_change_keeps_hash(self):
        h = fingerprint.config_hash(node())
        for k, v in (("sync", "OutOfSync"), ("phase", "Pending"), ("health", "Degraded")):
            self.assertEqual(fingerprint.config_hash(node(**{k: v})), h, k)

    def test_runs_on_link_change_keeps_hash(self):
        a, b = node(), node()
        b["links"][1]["name"] = "node-b"
        self.assertEqual(fingerprint.config_hash(a), fingerprint.config_hash(b))

    def test_config_change_changes_hash(self):
        h = fingerprint.config_hash(node())
        self.assertNotEqual(fingerprint.config_hash(node(image="example/web:1.3")), h)
        b = node()
        b["links"].append({"rel": "mounts", "kind": "PersistentVolumeClaim", "namespace": "shop", "name": "other"})
        self.assertNotEqual(fingerprint.config_hash(b), h)

    def test_incoming_link_keeps_hash(self):
        # A new resource that points at this one does not change this one (owner, 2026-12-09).
        b = node()
        b["links"].append({"rel": "used by", "kind": "Deployment", "namespace": "shop", "name": "new-app"})
        b["links"].append({"rel": "covered by policy", "kind": "NetworkPolicy", "namespace": "shop", "name": "new-np"})
        self.assertEqual(fingerprint.config_hash(b), fingerprint.config_hash(node()))

    def test_outgoing_link_changes_hash(self):
        b = node()
        b["links"].append({"rel": "uses secret", "kind": "Secret", "namespace": "shop", "name": "new-secret"})
        self.assertNotEqual(fingerprint.config_hash(b), fingerprint.config_hash(node()))

    def test_text_ignored(self):
        b = node()
        b["text"] = "Reworded description."
        self.assertEqual(fingerprint.config_hash(b), fingerprint.config_hash(node()))

    def test_link_order_ignored(self):
        b = node()
        b["links"] = list(reversed(b["links"]))
        self.assertEqual(fingerprint.config_hash(b), fingerprint.config_hash(node()))

    def test_version_in_hash(self):
        h = fingerprint.config_hash(node())
        with mock.patch.object(fingerprint, "CONFIG_HASH_VERSION", fingerprint.CONFIG_HASH_VERSION + 1):
            self.assertNotEqual(fingerprint.config_hash(node()), h)

    def test_input_not_mutated(self):
        n = node()
        before = copy.deepcopy(n)
        fingerprint.config_hash(n)
        self.assertEqual(n, before)


    def test_text_fields_do_not_change_config_hash(self):
        plain = node()
        rich = dict(node(), purpose="The web shop.", role="its web server", text="other words", embed_text="meaning words")
        self.assertEqual(fingerprint.config_hash(plain), fingerprint.config_hash(rich))



class IndexerRemoval(unittest.TestCase):
    def test_points_of_unreadable_kinds_are_kept(self):
        from clusterindex import indexer
        have = {"a": {"hash": "1", "kind": "Application"}, "b": {"hash": "2", "kind": "Service"},
                "c": {"hash": "3", "kind": "Service"}}
        want = {"c": {"hash": "3"}}
        self.assertEqual(sorted(indexer.to_remove(have, want, ["Application"])), ["b"])
        self.assertEqual(sorted(indexer.to_remove(have, want, [])), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
