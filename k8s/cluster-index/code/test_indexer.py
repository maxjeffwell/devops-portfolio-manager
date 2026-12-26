"""Tests for the indexer's write loop. Run: python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'"""
import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import indexer


class FakeStore:
    DIM = 4
    def __init__(self, fail_on_batch=None):
        self.points, self.batches, self.fail_on_batch, self.embedded, self.sparsed = {}, 0, fail_on_batch, [], []
    def embed(self, texts, query=False):
        self.batches += 1
        if self.fail_on_batch and self.batches == self.fail_on_batch:
            raise RuntimeError("embedding service went away")
        self.embedded += texts
        return [[0.0] * 4 for _ in texts]
    def sparse(self, text):
        self.sparsed.append(text)
        return {"indices": [], "values": []}
    def upsert(self, pts):
        for p in pts:
            self.points[p["id"]] = p["payload"]
    def existing_hashes(self):
        return {i: {"hash": p["hash"], "kind": p["kind"]} for i, p in self.points.items()}


def want(n):
    return {"id%02d" % i: {"kind": "Service", "hash": "h%d" % i, "text": "shown %d" % i, "embed_text": "meaning %d" % i} for i in range(n)}


class WriteLoop(unittest.TestCase):
    def test_partial_rebuild_is_resumable(self):
        w, words = want(40), {"id%02d" % i: "words %d" % i for i in range(40)}
        fake = FakeStore(fail_on_batch=3)
        with mock.patch.object(indexer, "store", fake), mock.patch.object(indexer, "BATCH", 8), mock.patch.object(indexer.time, "sleep"):
            first = indexer.changed_ids(fake.existing_hashes(), w)
            self.assertEqual(len(first), 40)
            with self.assertRaises(RuntimeError):
                indexer.write_points(w, words, first, 1, lambda *a: None)
            done = set(fake.points)
            self.assertEqual(len(done), 16)
            fake.fail_on_batch = None
            second = indexer.changed_ids(fake.existing_hashes(), w)
            self.assertEqual(set(second), set(w) - done)
            indexer.write_points(w, words, second, 2, lambda *a: None)
            self.assertEqual(indexer.changed_ids(fake.existing_hashes(), w), [])

    def test_dense_vector_from_meaning_and_sparse_from_words(self):
        w, words = want(2), {"id00": "words 0", "id01": "words 1"}
        fake = FakeStore()
        with mock.patch.object(indexer, "store", fake), mock.patch.object(indexer.time, "sleep"):
            indexer.write_points(w, words, sorted(w), 1, lambda *a: None)
        self.assertEqual(fake.embedded, ["meaning 0", "meaning 1"])
        self.assertEqual(fake.sparsed, ["words 0", "words 1"])
        self.assertEqual(fake.points["id00"]["text"], "shown 0")


if __name__ == "__main__":
    unittest.main()
