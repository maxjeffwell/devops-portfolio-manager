# cluster-index

A searchable, linked description of this cluster's resources, held in the existing
`qdrant-ha` cluster (collection `k8s_resources`, 3 shards, 2 copies) and queried through an
MCP server. Built 2026-12-08.

## How it works

1. **Indexer** (`CronJob indexer`, every 15 minutes) reads workloads, services, ingresses,
   storage, network policies, ArgoCD applications, alert rules, monitors, backup schedules,
   external secrets and nodes.
2. `code/graph.py` extracts the explicit links (mounts, uses secret, exposes, routes to, runs
   on, applies to, may reach, managed by, backs up, ...) and writes a description of each
   resource **that includes its situation**. That text is what gets embedded, so a search
   finds a resource by what it is connected to, not only by what it says.
3. Each point stores a dense vector (`qwen3-embedding-0.6b` from `ovms-embeddings`), a sparse
   exact-word vector, the description and the links. Only new or changed descriptions are
   embedded; resources that are gone are removed.
4. **Server** (`Deployment server`) answers four tools: `search`, `neighbourhood`,
   `more_like`, `index_status`.

## What is never in the index

- **Secret values and ConfigMap contents.** The indexer's account has no permission on
  either kind. Both exist in the index only as names that other resources refer to.
- **Environment variable values.** A value that is a URL or `host:port` is reduced to
  `host:port`; everything else is ignored. See `endpoints_in` and its tests.

## Reaching it

`http://192.168.50.60:8013/mcp` (HAProxy on the three servers, LAN sources only), with
`Authorization: Bearer <token>`. The token is Secret `cluster-index/cluster-index-mcp`, key
`token`, created by hand.

## Notes: the words people use

Live objects rarely say "media server" or "Patroni VIP". An optional ConfigMap
`cluster-index/cluster-index-notes`, key `notes.txt`, adds them, one per line:

    Deployment/jellyfin/jellyfin: The media server: films, TV and live TV.
    Endpoint/192.168.50.60:5000: The PostgreSQL primary of the pg-ha Patroni cluster.

It is deliberately not in this repository (it may describe the network) and is not managed
by ArgoCD. The next indexer run picks it up.

## Limits and traps

- **No reranker, on purpose.** One request reranking 30 long documents hung the integrated
  GPU that `ovms-embeddings` runs on and took every model in that pod down until it was
  restarted (2026-12-08). A search is one short embedding request.
- **The indexer rests between batches.** The first full build embedded 1,758 descriptions
  without a break and held debian-marmoset's CPU at 85-99 C for a quarter of an hour. It now
  pauses 1.5 times as long as each batch took (`EMBED_REST_FACTOR`), so a full rebuild takes
  about 15 minutes instead of 6. The job's deadline is 25 minutes.
- The index describes **configuration**, not live health, and is up to 15 minutes old.
- Qdrant here has no authentication; who may connect is decided by
  `k8s/qdrant/networkpolicy.yaml`. The index is derived data and can be rebuilt by deleting
  the collection and running the indexer.
- A pod that is rescheduled keeps its workload's entry; individual pods are not indexed.

## Working on it

    python3 k8s/cluster-index/code/test_graph.py          # link extraction, no cluster needed
    kubectl create job -n cluster-index --from=cronjob/indexer manual-$(date +%s)
