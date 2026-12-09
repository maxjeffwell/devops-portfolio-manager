# Cluster Memory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the cluster-index MCP server durable memory of past answers (`remember`, `recall`, `forget`) that shows each memory's "then" next to the cluster's "now".

**Architecture:** A second Qdrant collection `cluster_memory` beside `k8s_resources`, written and read by new code in the existing stdlib-only package (`k8s/cluster-index/code`). The indexer gains a configuration-only fingerprint per resource; memories store those fingerprints plus snapshots, and recall compares them with the live index. A nightly CronJob exports memories to a PVC covered by Velero.

**Tech Stack:** Python 3.13 standard library only (urllib, json, hashlib, uuid), Qdrant 1.15 REST (Query API, prefetch + RRF), OVMS `qwen3-embedding-0.6b` (1024 dims), Kustomize via ArgoCD app `cluster-index`.

**Spec:** `docs/superpowers/specs/2026-12-09-cluster-memory-design.md`

## Global Constraints

- Standard library only; code ships as ConfigMap `cluster-index-code` (every new `.py` must be added to `configMapGenerator` in `k8s/cluster-index/kustomization.yaml`).
- Images stay `python:3.13-alpine@sha256:758d04216452bb905dc25d2c34792b88c111eb4306b754a4cabb655293fca8a5`, `runAsUser: 65534`, `readOnlyRootFilesystem: true`.
- **No reranker calls anywhere** (12/08: a reranker batch hung dm's iGPU). Recall = one embedding request + Qdrant queries.
- Embeddings: `store.embed(texts, query=True)` for questions; documents embedded bare (`query=False`).
- New collection: `cluster_memory` (env `MEMORY_COLLECTION`), dense `dense` 1024 Cosine + sparse `words` modifier idf, shard_number 3, replication_factor 2, write_consistency_factor 1.
- Memory payload fields exactly: `kind` (= `"memory"`), `question`, `answer`, `resources`, `refs`, `hashes`, `snapshots`, `visibility` (= `"private"`), `created_at`, `source` (= `"mcp"`), `supersedes`.
- Caps: question 500 chars, answer 4,000, snapshot 1,500 per resource, refs 20 per memory; recall: limit default 5 max 10, top resources N = 8, live results 3.
- Index "unavailable" when `k8s_resources` is missing or `_meta` `finished_at` is older than 2,700 s (45 min).
- Every tool result containing memory or resource text starts with `server.DATA_NOTE`.
- Memories are never deleted automatically; only `forget` or `supersedes` remove one.
- Tests: `python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'` from the repo root (the existing tests import the package via `code/.dev/clusterindex`).
- Commit directly to `main`, no attribution lines.

## Review Focus

- `remember` called before `cluster_memory` exists, or `recall` on an empty/missing collection → `recall` returns live results and "no memories yet", never an error. (Task 3 test `test_recall_without_collection`.)
- Refs whose names contain `/` (alerts, e.g. `Alert/monitoring/KubePodCrashLooping/xyz`) and cluster-scoped refs (`Node/m920s`) must resolve like `search.parse_ref` does. (Task 3 test `test_resolve_refs_slash_and_cluster_scoped`.)
- An answer or question over the cap is truncated, not rejected; a ref list over 20 is rejected with a clear message. (Task 3 test `test_caps`.)
- Restoring the same export twice yields the same point ids and count (idempotent). (Task 5 test `test_restore_idempotent_ids`.)
- A memory referencing a resource that exists but whose indexer is stale (>45 min) reads "present state unavailable", not "gone". (Task 2 test `test_classify_index_unavailable`.)

---

### Task 1: Configuration fingerprint in the indexer

**Files:**
- Create: `k8s/cluster-index/code/fingerprint.py`
- Modify: `k8s/cluster-index/code/indexer.py` (payload construction, around line 53–55)
- Modify: `k8s/cluster-index/kustomization.yaml` (add `fingerprint.py=code/fingerprint.py`)
- Test: `k8s/cluster-index/code/test_fingerprint.py`

**Interfaces:**
- Produces: `fingerprint.CONFIG_HASH_VERSION: int = 1`; `fingerprint.RUNTIME_FACTS: frozenset = {"kubelet", "os", "phase", "sync", "health", "memory"}`; `fingerprint.RUNTIME_RELS: frozenset = {"runs on", "runs"}`; `fingerprint.config_hash(node: dict) -> str` (hex sha256). Payload of every `k8s_resources` point gains `config_hash` and `config_hash_version`.

- [ ] **Step 1: Write the failing tests** in `test_fingerprint.py` (same `sys.path` header as `test_graph.py`, import `from clusterindex import fingerprint`):
  - `test_runtime_fact_change_keeps_hash`: two nodes equal except `facts["sync"]` "Synced" vs "OutOfSync" (and separately `phase`, `health`) → equal `config_hash`.
  - `test_runs_on_link_change_keeps_hash`: links differ only in a `{"rel": "runs on", "kind": "Node", ...}` entry → equal hash.
  - `test_config_change_changes_hash`: `facts["image"]` differs, or a `"mounts"` link is added → different hash.
  - `test_text_ignored`: nodes differing only in `text` → equal hash.
  - `test_link_order_ignored`: same links in different order → equal hash.
  - `test_version_in_hash`: patching `CONFIG_HASH_VERSION` to 2 changes the hash.

- [ ] **Step 2: Run** `python3 -m unittest discover -s k8s/cluster-index/code -p 'test_fingerprint.py'` → FAIL (module missing).

- [ ] **Step 3: Implement `config_hash(node)`**: sha256 over `json.dumps({"v": CONFIG_HASH_VERSION, "kind", "namespace", "name", "facts": facts minus RUNTIME_FACTS, "links": sorted (rel, kind, namespace, name) tuples minus RUNTIME_RELS}, sort_keys=True, default=str)`. In `indexer.main`, set `payload["config_hash"] = fingerprint.config_hash(n)` and `payload["config_hash_version"] = fingerprint.CONFIG_HASH_VERSION` **before** `payload["hash"]` is computed (so the first run rewrites every point once). Add the file to the kustomization.

- [ ] **Step 4: Run all tests** (`discover -p 'test_*.py'`) → PASS, existing `test_graph` included.

- [ ] **Step 5: Commit** `git add k8s/cluster-index && git commit -m "cluster-index: configuration-only fingerprint per resource"`

---

### Task 2: Memory model (pure functions)

**Files:**
- Create: `k8s/cluster-index/code/memory.py`
- Modify: `k8s/cluster-index/kustomization.yaml` (add `memory.py=code/memory.py`)
- Test: `k8s/cluster-index/code/test_memory.py`

**Interfaces:**
- Consumes: `fingerprint.config_hash` values via `payload["config_hash"]` of resource points.
- Produces (pure, no I/O):
  - `memory.MEMORY_COLLECTION: str` (env `MEMORY_COLLECTION`, default `"cluster_memory"`); `memory.STALE_AFTER = 2700`; caps `Q_MAX=500, A_MAX=4000, SNAP_MAX=1500, REFS_MAX=20`.
  - `memory.memory_id(question: str, answer: str) -> str` — uuid5 in a new fixed namespace UUID over `question + "\n" + answer`.
  - `memory.build_payload(question: str, answer: str, resources: list[dict], supersedes: str|None, now: int) -> dict` — `resources` are `k8s_resources` points `{"id", "payload"}`; fills the Global Constraints fields; `refs` via `search.ref_of`; `hashes[id] = payload["config_hash"]`; `snapshots[id] = payload["text"][:SNAP_MAX]`; truncates question/answer to caps.
  - `memory.doc_text(payload: dict) -> str` — `question + "\n" + answer`, embedded for `dense`.
  - `memory.words_text(payload: dict) -> str` — `question + " " + answer + " " + " ".join(refs)`, for `store.sparse`.
  - `memory.classify(payload: dict, now_points: dict[str, dict|None], index_ok: bool) -> dict` — returns `{"status": "current"|"changed"|"unavailable", "resources": [{"ref", "state": "unchanged"|"changed"|"gone"|"unknown", "then": str, "now": str|None}]}`; `index_ok=False` → every state `"unknown"`, status `"unavailable"`; any changed/gone → status `"changed"`; no resources → `"current"`.
  - `memory.index_ok(meta_payload: dict|None, now: int) -> bool` — False when None or `now - finished_at > STALE_AFTER`.

- [ ] **Step 1: Write failing tests** in `test_memory.py`:
  - `test_memory_id_stable`: same inputs → same id; different answer → different id.
  - `test_build_payload_fields`: keys exactly the Global Constraints list; `visibility == "private"`, `source == "mcp"`, `kind == "memory"`; `hashes` maps ids to each resource's `config_hash`; snapshot truncated to 1,500.
  - `test_caps`: 600-char question → 500; 5,000-char answer → 4,000.
  - `test_classify_unchanged_changed_gone`: one resource same hash → `unchanged`, one different → `changed` with `now` text, one missing (`None`) → `gone`; overall `"changed"`.
  - `test_classify_all_unchanged`: → `"current"`.
  - `test_classify_index_unavailable`: `index_ok=False` → `"unavailable"`, states `"unknown"`, `now` None.
  - `test_index_ok_window`: finished 2,699 s ago → True; 2,701 → False; None → False.

- [ ] **Step 2: Run** `... -p 'test_memory.py'` → FAIL.

- [ ] **Step 3: Implement the functions above in `memory.py`** (import `store`, `search` for `ref_of` only). Add to kustomization.

- [ ] **Step 4: Run all tests** → PASS.

- [ ] **Step 5: Commit** `git commit -m "cluster-index: memory payload, then/now classification"`

---

### Task 3: Memory storage, recall and the MCP tools

**Files:**
- Modify: `k8s/cluster-index/code/memory.py` (I/O functions)
- Modify: `k8s/cluster-index/code/store.py` (collection-parametric helpers)
- Modify: `k8s/cluster-index/code/search.py` (`search()` accepts a precomputed vector)
- Modify: `k8s/cluster-index/code/server.py` (3 tools + formatting)
- Test: `k8s/cluster-index/code/test_memory.py` (mocked `store.q` / `store.embed`)

**Interfaces:**
- Consumes: Task 2 functions; `search.parse_ref(ref) -> id`; `search.status()["last_run"]` (the `_meta` payload).
- Produces:
  - `store.ensure_collection(name: str = COLLECTION, indexes=("kind","namespace","name")) -> bool` (existing behaviour for the default; `cluster_memory` uses indexes `("kind","visibility","resources")`).
  - `store.upsert(points, collection=COLLECTION)`, `store.delete(ids, collection=COLLECTION)`.
  - `search.search(query, kinds=None, namespace=None, limit=8, qvec=None)` — uses `qvec` instead of embedding when given; returns items with an added `"id"` key.
  - `memory.remember(question: str, answer: str, refs: list[str], supersedes: str|None = None) -> dict` → `{"id", "refs": n, "superseded": id|None}`; raises `ValueError` on unknown refs or > 20 refs.
  - `memory.forget(id: str) -> dict` → `{"deleted": id, "question": str}` or `{"error": "no such memory"}`.
  - `memory.recall(question: str, limit: int = 5) -> dict` → `{"live": [search items, 3], "index_ok": bool, "memories": [{"id", "question", "answer", "age_s", **classify(...)}]}`.
  - Server tools `recall` (`question` required, `limit` 1–10), `remember` (`question`, `answer` required; `refs` array; `supersedes` string), `forget` (`id` required).

- [ ] **Step 1: Write failing tests** (mock `store.q` with a small fake that records calls and serves canned Qdrant responses; mock `store.embed` returning a fixed 1024 vector):
  - `test_remember_rejects_unknown_ref`: fake returns no point for a ref → `ValueError` naming the ref.
  - `test_resolve_refs_slash_and_cluster_scoped`: `Alert/monitoring/Foo/bar` and `Node/m920s` resolve to `search.parse_ref` ids and are fetched.
  - `test_remember_supersedes_deletes_old`: upsert call carries `supersedes`; a delete call for the old id follows.
  - `test_recall_query_shape`: one `/points/query` on `cluster_memory` with three prefetches (`using: dense`, `using: words`, `using: dense` with filter `resources` match any of the top-8 live ids), all with filter `visibility == private`, `query: {fusion: rrf}`; `store.embed` called exactly once.
  - `test_recall_without_collection`: memory query raises 404 → result has `live` items and `memories == []`.
  - `test_recall_marks_changed`: candidate whose stored hash differs from the live point → status `"changed"` with then/now.
  - `test_server_tools_listed`: `server.TOOLS` names include `recall`, `remember`, `forget`; `server.call("recall", ...)` output starts with `DATA_NOTE`.

- [ ] **Step 2: Run** → FAIL.

- [ ] **Step 3: Implement.** `remember`: validate count, resolve ids, fetch points from `k8s_resources` (`/points` with ids), reject missing, `ensure_collection(MEMORY_COLLECTION, ...)`, embed `doc_text` (bare), sparse `words_text`, upsert, delete `supersedes`. `recall`: embed question once (query side), `search.search(question, limit=8, qvec=v)`, memory query as in the test, batch-fetch referenced resources, `index_ok(search.status()["last_run"], now)`, classify each. Tool descriptions per spec "Tool descriptions". Formatting: live results first (`[ref] text`), then each memory as `MEMORY <id> (<age>, <status>)\nQ: …\nA: …` and per resource `  <ref>: <state>` with `then:`/`now:` text when changed.

- [ ] **Step 4: Run all tests** → PASS.

- [ ] **Step 5: Commit** `git commit -m "cluster-index: remember / recall / forget tools over cluster_memory"`

---

### Task 4: Deploy and verify live

**Files:** none new (ArgoCD syncs Tasks 1–3).

- [ ] **Step 1:** `git push origin main`; wait for ArgoCD app `cluster-index` Synced/Healthy and the server pod restarted on the new ConfigMap hash.
- [ ] **Step 2:** Trigger an indexer run (`kubectl -n cluster-index create job --from=cronjob/indexer idx-memtest`); its log shows ~all points "to write" once (`config_hash` rollout); the next scheduled run shows the usual 10–20.
- [ ] **Step 3:** Through the MCP endpoint (`mcp__cluster-index__*` tools or curl with the bearer token): `remember` a short answer about a throwaway ConfigMap `cluster-index/memtest` (create it first, wait one indexer run); `recall` with a paraphrase → memory returned, status `current`.
- [ ] **Step 4:** Add a label to `memtest`, wait for an indexer run, `recall` again → status `changed`, then/now shown. Confirm a pod reschedule elsewhere does **not** mark a memory changed (pick a memory about a Deployment, delete its pod, wait one run).
- [ ] **Step 5:** `forget` the test memory, delete `memtest`. Record results in memory note `reference_cluster_memory_2026_12_09.md`.

---

### Task 5: Durable export, restore and documentation

**Files:**
- Create: `k8s/cluster-index/code/memory_backup.py`
- Create: `k8s/cluster-index/memory-export.yaml` (PVC `cluster-memory-export` 1Gi default StorageClass, RWO; CronJob `memory-export`, schedule `30 1 * * *` UTC, before Velero's `daily-backup` at 02:00; same pod hardening as the indexer; label `app: cluster-index-memory-export`)
- Create: `k8s/cluster-index/ops/memory-restore.yaml` (Job, **not** in the kustomization; mounts the PVC; command `python -m clusterindex.memory_backup restore /backup/<file>`)
- Modify: `k8s/cluster-index/kustomization.yaml` (resource + `memory_backup.py`)
- Modify: `k8s/cluster-index/README.md`, `k8s/qdrant/README.md` (cluster_memory is original data: never drop; how to restore)
- Test: `k8s/cluster-index/code/test_memory_backup.py`

**Interfaces:**
- Consumes: `memory.MEMORY_COLLECTION`, `memory.doc_text`, `memory.words_text`, `store.ensure_collection`, `store.upsert`.
- Produces: `memory_backup.export(dirpath: str, now: int, keep: int = 14) -> str` (writes `cluster_memory-YYYYMMDD.jsonl`, one `{"id", "payload"}` per line, prunes beyond `keep` newest; returns the path); `memory_backup.restore(path: str, collection: str = MEMORY_COLLECTION) -> int` (re-embeds, upserts with the same ids, returns count); CLI `python -m clusterindex.memory_backup export|restore [path] [--collection NAME]`.

- [ ] **Step 1: Write failing tests:** `test_export_writes_jsonl_and_prunes` (fake scroll of 3 points → 3 lines; 16 existing files → 14 kept); `test_restore_idempotent_ids` (restore twice → same ids upserted, count 3 each time, embed called with `doc_text`).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** export (scroll with payload, no vectors) and restore (batches of 8 to the embedder, like the indexer's `EMBED_BATCH`). Write the manifests and README sections.
- [ ] **Step 4: Run all tests** → PASS; `kubectl apply --dry-run=server -k k8s/cluster-index` clean.
- [ ] **Step 5: Commit and push**; `kubectl -n cluster-index create job --from=cronjob/memory-export memexp-test` → file present; apply `ops/memory-restore.yaml` with `--collection cluster_memory_restoretest` → same count; delete the scratch collection. Update the memory note.
