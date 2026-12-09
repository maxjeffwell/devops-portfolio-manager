"""Tests for cluster memory. Run: python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import memory

FIELDS = {"kind", "question", "answer", "resources", "refs", "hashes", "snapshots", "visibility",
          "created_at", "source", "supersedes"}


def res(rid, name, h="h1", text="ConfigMap ns/x."):
    return {"id": rid, "payload": {"kind": "ConfigMap", "namespace": "ns", "name": name, "text": text,
                                   "config_hash": h}}


class Model(unittest.TestCase):
    def test_memory_id_stable(self):
        self.assertEqual(memory.memory_id("q", "a"), memory.memory_id("q", "a"))
        self.assertNotEqual(memory.memory_id("q", "a"), memory.memory_id("q", "b"))

    def test_build_payload_fields(self):
        p = memory.build_payload("q?", "a.", [res("id1", "x", "h1", "t" * 2000)], None, 1000)
        self.assertEqual(set(p), FIELDS)
        self.assertEqual((p["kind"], p["visibility"], p["source"]), ("memory", "private", "mcp"))
        self.assertEqual(p["resources"], ["id1"])
        self.assertEqual(p["refs"], ["ConfigMap/ns/x"])
        self.assertEqual(p["hashes"], {"id1": "h1"})
        self.assertEqual(len(p["snapshots"]["id1"]), 1500)
        self.assertEqual(p["created_at"], 1000)

    def test_caps(self):
        p = memory.build_payload("q" * 600, "a" * 5000, [], None, 0)
        self.assertEqual((len(p["question"]), len(p["answer"])), (500, 4000))

    def test_doc_and_words_text(self):
        p = memory.build_payload("Why?", "Because.", [res("id1", "x")], None, 0)
        self.assertEqual(memory.doc_text(p), "Why?\nBecause.")
        self.assertEqual(memory.words_text(p), "Why? Because. ConfigMap/ns/x")

    def _mem(self):
        return memory.build_payload("q", "a", [res("a", "same", "h1", "then-a"), res("b", "diff", "h1", "then-b"),
                                               res("c", "gone", "h1", "then-c")], None, 0)

    def test_classify_unchanged_changed_gone(self):
        now = {"a": res("a", "same", "h1")["payload"], "b": res("b", "diff", "h2", "now-b")["payload"], "c": None}
        r = memory.classify(self._mem(), now, True)
        self.assertEqual(r["status"], "changed")
        st = {x["ref"]: x for x in r["resources"]}
        self.assertEqual(st["ConfigMap/ns/same"]["state"], "unchanged")
        self.assertEqual((st["ConfigMap/ns/diff"]["state"], st["ConfigMap/ns/diff"]["then"], st["ConfigMap/ns/diff"]["now"]),
                         ("changed", "then-b", "now-b"))
        self.assertEqual((st["ConfigMap/ns/gone"]["state"], st["ConfigMap/ns/gone"]["now"]), ("gone", None))

    def test_classify_all_unchanged(self):
        p = memory.build_payload("q", "a", [res("a", "same", "h1")], None, 0)
        self.assertEqual(memory.classify(p, {"a": res("a", "same", "h1")["payload"]}, True)["status"], "current")
        self.assertEqual(memory.classify(memory.build_payload("q", "a", [], None, 0), {}, True)["status"], "current")

    def test_classify_index_unavailable(self):
        r = memory.classify(self._mem(), {"a": None, "b": None, "c": None}, False)
        self.assertEqual(r["status"], "unavailable")
        self.assertTrue(all(x["state"] == "unknown" and x["now"] is None for x in r["resources"]))

    def test_index_ok_window(self):
        self.assertTrue(memory.index_ok({"finished_at": 10000 - 2699}, 10000))
        self.assertFalse(memory.index_ok({"finished_at": 10000 - 2701}, 10000))
        self.assertFalse(memory.index_ok(None, 10000))


if __name__ == "__main__":
    unittest.main()
