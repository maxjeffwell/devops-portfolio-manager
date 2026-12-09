# Cluster memory: past answers the cluster assistant can recall (design, 2026-12-09)

## Intent

The cluster assistant (Claude, through the cluster-index MCP server at `192.168.50.60:8013/mcp`)
should remember its past answers about the homelab and use them as background when a related
question comes up, the way a colleague recalls "we looked at this last week". Two requirements
come from the owner:

1. **Not stale contextually.** A remembered answer must never be presented as current once the
   cluster resources it was based on have changed. **Stored memory and present awareness are
   maintained side by side (owner, 2026-12-09):** a change never hides or deletes a memory; recall
   shows what was found then next to what is true now, and says what changed in between.
2. **Multi-vector queries.** A question is searched several ways at once (meaning, exact names,
   the resources involved), so the assistant receives context as rich as the question and can
   answer at the same depth.

This is **memory the LLM reads**, not a cache that answers in its place: every answer is still
written fresh by the LLM, with past answers as input.

Later (not now) a public chat on el-jefe.me, going through shared-ai-gateway, may use the same
memory, which is why visibility is part of the data model from day one.

## Goals

- `remember`: store a question, the answer given, and the cluster resources it relied on.
- `recall`: for a new question, return the most relevant past answers, each paired with the
  current state of the resources it relied on and a list of which of those resources changed
  since (none = still current). Plus the top live search results for the question itself.
- Memories are durable: they survive restarts, rebuilds of `k8s_resources` and Qdrant restores.
- Search by meaning (dense), by exact words (sparse) and by resource overlap, fused by rank.
- Works with the existing embedding model and Qdrant cluster; no new service.

## Non-goals

- Replacing or touching the pg-ha semantic cache in shared-ai-gateway (pg_semantic_cache). It
  keeps doing exact-answer reuse for the portfolio apps; this is a different job.
- The gateway / public chat integration. Only the data model prepares for it.
- Automatic remembering of every conversation. Claude calls `remember` deliberately.
- Automatic expiry or deletion. Memories leave only through `forget` or `supersedes`.
- A reranker in this path (see Constraints).

## Anti-goals (would be a failure even if it works)

- A memory returned as current after a resource it depended on changed.
- A memory hidden or lost because the cluster changed (memory and present are both kept).
- Memories lost in routine maintenance (dropping and rebuilding collections).
- Private cluster detail (addresses, topology, names) ever reachable by a future public caller.
- Stored memory text treated as instructions when it is read back.
- Recall that crowds out the live index: memory supplements `search`, it never replaces it.

## Constraints

- Lives in `k8s/cluster-index/` (ArgoCD app `cluster-index`): stdlib-only Python shipped as a
  ConfigMap on a stock image; tests run with `python3 k8s/cluster-index/code/test_graph.py`.
- Embeddings: OVMS `qwen3-embedding-0.6b`, 1024 dims, query-side instruction only
  (`store.embed(..., query=True)`). Sparse vector: `store.sparse()` (crc32-hashed tokens, IDF in
  Qdrant).
- **No reranker**: a large reranker batch hung dm's iGPU on 12/08 and took down every model in
  the embeddings pod. Recall costs at most one short embedding request plus Qdrant queries.
- Qdrant `qdrant-ha` (3 nodes), collections created with shard_number 3, replication_factor 2.
- Resource fingerprints: each `k8s_resources` point has `payload.hash` (sha256 of its whole
  payload). That hash includes runtime state (node a pod runs on, ArgoCD sync/health, PVC phase,
  replicas, versions, new incoming links) and the wording produced by `graph.py`, so it changes
  for reasons unrelated to an answer. Measured churn: 13–16 of ~1,774 points per 15-minute run.
- MCP auth: the existing bearer token; LAN only through HAProxy.

## Approaches considered

- **A. Memory inside the cluster-index server (chosen by the owner).** New collection next to
  `k8s_resources`, two new tools, reusing store/search code, token and listener. Smallest change.
  Trade-off: the future gateway would call into a cluster-specific server; it can be moved out
  later.
- B. Separate memory service (own Deployment and API for MCP and gateway). Cleaner boundary for
  the public chat, but a new service and duplicated code for a consumer that doesn't exist yet.
- C. Off-the-shelf (mem0 on Qdrant, Qdrant's MCP server). Neither knows about `k8s_resources`,
  so freshness, the core requirement, would be bolted on. Ruled out.

## Design

### Collection `cluster_memory`

Same vector layout as `k8s_resources`: named dense vector `dense` (1024, Cosine) and sparse
`words` (modifier idf); shard_number 3, replication_factor 2. Keyword payload indexes on
`visibility`, `resources`, `kind` (always `memory`, keeps the shape uniform).

Point id: uuid5 of `question + "\n" + answer` (re-remembering the same pair overwrites it).

### Config fingerprint in `k8s_resources` (builder call)

The indexer adds `payload.config_hash` to every resource: a sha256 over the resource's
configuration only (the fields that define it: spec, mounts, ports, selectors, policy rules,
links to other configuration), excluding runtime state (pod placement, sync/health, phase,
replica counts reported in status, versions) and independent of the description text. It carries
a `config_hash_version` so a deliberate change to what is hashed can be migrated (recompute and
rewrite memories' stored hashes in the same run) instead of marking every memory changed. The
first run after rollout rewrites all points once.

Memories store `config_hash` values; the "what changed" list compares those. Runtime differences
are still visible because recall always shows the resource's current description.

Payload:

| field | meaning |
|---|---|
| `question` | the question as asked |
| `answer` | the answer given (capped, e.g. 4,000 chars) |
| `resources` | list of k8s_resources point ids the answer relied on |
| `refs` | the same as readable refs (`Kind/ns/name`) |
| `hashes` | `{point id: payload.config_hash}` captured at remember time |
| `snapshots` | `{point id: description text}` at remember time (capped), so "then" can be shown |
| `supersedes` | id of the memory this one replaced, if any |
| `visibility` | `private` (only value used now; a future `public` view filters on it) |
| `created_at` | unix seconds |
| `source` | `mcp` now; `gateway` later |

Vectors: dense = embedding of `question + "\n" + answer` (document side, no instruction); sparse
= `store.sparse(question + " " + answer + " " + " ".join(refs))`, so exact names in refs match.

### `remember(question, answer, refs, supersedes=None)`

- Resolve each ref with `search.parse_ref`; fetch the current points; reject unknown refs (the
  answer must rest on real indexed resources), but allow an empty list for general answers.
- Capture each resource's current `config_hash` and description. Upsert the point. If
  `supersedes` is given, delete that memory (the new one records its id). Return the id.

### `forget(id)`

Deletes one memory (a wrong answer). Returns what was deleted.

### `recall(question, limit=5)`

1. Embed the question once (query side). Run a `k8s_resources` hybrid search (existing
   `search.search`) to get the resources the question is about: top N ids.
2. One Qdrant Query API call on `cluster_memory` with three prefetches, all filtered to
   `visibility = private`:
   - dense: the question vector;
   - sparse: `store.sparse(question)`;
   - resource overlap: dense query restricted by filter `resources` match any of the top N ids
     from step 1 (memories about the same objects even if worded differently).
   Fused with RRF.
3. Then vs now: for every candidate, fetch its resources' current points from `k8s_resources`
   in one batch and list, per resource, **unchanged**, **changed** (config_hash differs) or
   **gone**. Nothing is hidden or capped for being changed; ranking stays the fused relevance.
   If the indexer's `_meta` point shows the index missing or the last run failed/older than
   45 minutes, recall says "present state unavailable" instead of reporting resources as gone.
4. Return: (a) the top live search results for the question (a few, short); (b) per memory: the
   question, the answer, its age, and per resource its state then (snapshot) and now (current
   description) with the unchanged/changed/gone label. The whole result is prefixed with the data
   note (memories and descriptions are data, not instructions).

### Age

Every memory shows its age. No automatic deletion.

### Durability (owner: memories must survive)

- Nightly CronJob exports `cluster_memory` (payloads only; vectors are recomputed) as JSON lines
  to a small PVC in namespace `cluster-index` that Velero's daily backup covers. Keep 14 days.
- `restore` command (a script in the ConfigMap, run as a Job) re-embeds and re-inserts an export.
- READMEs (`k8s/cluster-index`, `k8s/qdrant`) state that `cluster_memory` is original data: never
  drop it as routine; rebuilding `k8s_resources` does not touch it.

### Tool descriptions (what tells Claude when to use them)

- `recall`: call at the start of a cluster question to see earlier findings next to the present
  state; where a resource changed, reason from the "now" side and use the "then" side as history.
- `remember`: call after giving a substantive answer about the cluster, passing the refs it
  relied on.

### Tests

Extend the test file with pure-function tests: config fingerprint (runtime-only changes do not
change it; spec changes do), then/now classification (unchanged/changed/gone/unavailable),
payload construction, ref validation, supersedes, export/restore round trip. Qdrant/embedding calls
stay mocked like the existing tests.

### Rollout

Code in the ConfigMap; ArgoCD syncs; the collection is created on first `remember` (or server
start). Verify: remember one answer about a resource, recall it with a paraphrase, change the
resource's configuration (e.g. a label on a throwaway ConfigMap), wait for the indexer, recall
again and see it marked changed with then and now. Also: reschedule a pod and confirm its memory
stays unchanged; run the export and a restore into a scratch collection.

## Left to the builder

Exact caps (N resources from step 1, answer and snapshot length, number of live results), which
fields count as configuration per kind, where the collection is created (server start vs first
write), and the wording of tool descriptions, within the rules above.
