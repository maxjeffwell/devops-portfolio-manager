"""Tests for the memory export/restore. Run: python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'"""
import json, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".dev"))
from clusterindex import memory, memory_backup, store

NOW = 1_800_000_000   # 2027-01-15 UTC


def mem(i):
    p = memory.build_payload("question %d" % i, "answer %d" % i, [], None, NOW)
    return {"id": "0000000%d-0000-4000-8000-000000000000" % i, "payload": p}


class FakeScroll:
    def __init__(self, points, exists=True):
        self.points, self.exists, self.calls = points, exists, []

    def __call__(self, path, body=None, method=None):
        self.calls.append((path, body, method))
        if not self.exists:
            raise RuntimeError("POST %s -> 404 Not found" % path)
        if path.endswith("/points/scroll"):
            return {"result": {"points": self.points, "next_page_offset": None}}
        return {"result": True}


class Backup(unittest.TestCase):
    def tearDown(self):
        mock.patch.stopall()

    def test_export_writes_jsonl_and_prunes(self):
        mock.patch.object(store, "q", FakeScroll([mem(1), mem(2), mem(3)])).start()
        with tempfile.TemporaryDirectory() as d:
            for day in range(1, 17):
                open(os.path.join(d, "cluster_memory-202612%02d.jsonl" % day), "w").close()
            path = memory_backup.export(d, NOW)
            self.assertEqual(os.path.basename(path), "cluster_memory-20270115.jsonl")
            lines = [json.loads(l) for l in open(path)]
            self.assertEqual([l["id"] for l in lines], [mem(i)["id"] for i in (1, 2, 3)])
            self.assertEqual(lines[0]["payload"]["question"], "question 1")
            self.assertEqual(len([f for f in os.listdir(d) if f.startswith("cluster_memory-")]), 14)
            self.assertIn("cluster_memory-20270115.jsonl", os.listdir(d))

    def test_export_without_collection_writes_empty_file(self):
        mock.patch.object(store, "q", FakeScroll([], exists=False)).start()
        with tempfile.TemporaryDirectory() as d:
            path = memory_backup.export(d, NOW)
            self.assertEqual(open(path).read(), "")

    def test_export_refuses_a_collapse(self):
        mock.patch.object(store, "q", FakeScroll([])).start()
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "cluster_memory-20261208.jsonl")
            with open(good, "w") as f:
                for i in range(10):
                    f.write(json.dumps(mem(1)) + "\n")
            with self.assertRaises(memory_backup.SuspiciousExport):
                memory_backup.export(d, NOW)
            self.assertTrue(os.path.exists(good))
            self.assertIn("cluster_memory-20270115.suspect.jsonl", os.listdir(d))
            self.assertNotIn("cluster_memory-20270115.jsonl", os.listdir(d))

    def test_next_run_and_due(self):
        day = 1_796_774_400                      # 2026-12-09 00:00 UTC
        self.assertEqual(memory_backup.next_run(day), day + 5400)            # 01:30 same day
        self.assertEqual(memory_backup.next_run(day + 7200), day + 86400 + 5400)
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(memory_backup.due(d, day + 3600))               # before 01:30
            self.assertTrue(memory_backup.due(d, day + 7200))                # missed today: catch up
            open(os.path.join(d, "cluster_memory-20261209.jsonl"), "w").close()
            self.assertFalse(memory_backup.due(d, day + 7200))

    def test_restore_idempotent_ids(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.jsonl")
            with open(path, "w") as f:
                for i in (1, 2, 3):
                    f.write(json.dumps(mem(i)) + "\n")
            embed = mock.patch.object(store, "embed", side_effect=lambda t, query=False: [[0.0] * 1024 for _ in t]).start()
            ensure = mock.patch.object(store, "ensure_collection").start()
            ups = mock.patch.object(store, "upsert").start()
            self.assertEqual(memory_backup.restore(path, "scratch"), 3)
            self.assertEqual(memory_backup.restore(path, "scratch"), 3)
            ensure.assert_called_with("scratch", memory.INDEXES)
            ids = [[p["id"] for p in c.args[0]] for c in ups.call_args_list]
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(ids[0], [mem(i)["id"] for i in (1, 2, 3)])
            self.assertTrue(all(c.args[1] == "scratch" for c in ups.call_args_list))
            self.assertEqual(embed.call_args_list[0].args[0], ["question 1\nanswer 1", "question 2\nanswer 2", "question 3\nanswer 3"])

    def test_wait_ready_retries_until_qdrant_answers(self):
        import urllib.error
        calls = {"n": 0}
        def flaky(path, body=None, method=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise urllib.error.URLError("[Errno 111] Connection refused")
            return {"result": {"collections": []}}
        mock.patch.object(store, "q", flaky).start()
        sleep = mock.patch.object(memory_backup.time, "sleep").start()
        memory_backup.wait_ready(tries=5, delay=2)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(sleep.call_count, 2)

    def test_wait_ready_gives_up(self):
        import urllib.error
        def down(path, body=None, method=None):
            raise urllib.error.URLError("[Errno 111] Connection refused")
        mock.patch.object(store, "q", down).start()
        mock.patch.object(memory_backup.time, "sleep").start()
        with self.assertRaises(urllib.error.URLError):
            memory_backup.wait_ready(tries=3, delay=2)


if __name__ == "__main__":
    unittest.main()
