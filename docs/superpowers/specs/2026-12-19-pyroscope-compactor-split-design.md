# Pyroscope: run the compactor as its own workload

Date: 2026-12-19. Status: implemented 2026-12-19 09:15 UTC (chart commit `893501f8`, Helm revision 392).

One change from this design, found while planning: the main workload's volume claim template is named `storage`, not `data`. A StatefulSet reuses an existing claim of the same name, so keeping `data` would have reattached the old m720q volume. New claim: `storage-pyroscope-0`. The old claim `data-pyroscope-0` is kept until the owner approves deleting it.

## Why

Pyroscope runs as one pod (`target: all`) on m720q, tied there by a node-local
volume. On 2026-12-19 two things followed from that:

- Its compactor, unblocked after being stuck since 2026-09-08, took 2.9 of
  m720q's 6 cores and starved the node (CPU pressure 36 %, normally 5 %). The only
  lever was a CPU limit on the whole pod, which also throttled ingestion and
  slowed compaction about a hundredfold (5 s per job to 9 min).
- The pod cannot move off m720q, because its volume (`openebs-lvmpv`) exists only
  there.

## Goals

- Compaction can no longer starve ingestion and queries, or the node they run on.
- No Pyroscope workload is tied to one node's disk.

## Non-goals

- Redundancy. One instance of each workload; a brief profiling gap when a node
  dies is accepted (owner, 2026-12-19: "isolating the compactor is enough").
- Mimir and Tempo. Both stay monolithic (owner, 2026-12-19).
- Pyroscope's v2 storage design.

## Anti-goals

- More pods than the problem needs.
- Losing stored profiles. Flushed blocks live in Garage and must be untouched.

## Approaches considered

| | What | Verdict |
|---|---|---|
| A | Split off the compactor only: two workloads | **Chosen.** Changes exactly the two things that went wrong. |
| B | Full microservices: seven components | Not chosen: 7+ pods and about twice the memory for isolation A already gives. A is a step toward it, not a detour. |
| C | v2 storage (segment-writer, metastore, ...) | Not chosen: documented only in the project's internal migration guide, still needs a volume for its metastore, and drops readability of older data. |
| D | Three all-in-one replicas | Not chosen: adds redundancy, but compaction still shares a process and a CPU limit with ingestion in every replica. |

## Design

Two workloads from the existing chart (`helm-charts/monitoring`), same image,
same config file, same bucket, same credentials secret.

**`pyroscope` (StatefulSet, 1 replica): everything except compaction.**

- `-target=distributor,ingester,querier,query-frontend,query-scheduler,store-gateway,tenant-settings,ad-hoc-profiles,admin,feature-flags,overrides-exporter`
  (the modules `-modules` lists under `all` in 1.18.1, minus `compactor` and
  `usage-stats`, which is disabled today anyway).
- Volume: 10 Gi on `mayastor-2-thin` (replicated; what Tempo uses) instead of
  20 Gi on m720q's local LVM. It holds only profiles not yet flushed (0.12 Gi
  used today).
- The CPU limit and `GOMAXPROCS=2` added this morning are removed: they existed
  only to contain the compactor. Memory stays 1280 Mi request / 2 Gi limit,
  `GOMEMLIMIT=1800MiB`.
- Keeps the `pyroscope` Service, so Alloy, Grafana and the trace link are
  unaffected.

**`pyroscope-compactor` (Deployment, 1 replica): compaction, retention, cleanup.**

- `-target=compactor`, with `-compactor.blocks-retention-period=720h`.
- No persistent volume. `-compactor.data-dir` on an `emptyDir` (the docs: "not
  required to be persisted between restarts").
- CPU: request 500m, limit 2 cores, `GOMAXPROCS=2`. Memory: request 512 Mi,
  limit 2 Gi, `GOMEMLIMIT=1800MiB`.
- Prefers m920s (preferred, not required), per the standing rule that CPU-heavy
  work prefers that node.

**Shared**

- Both join one memberlist cluster through a headless Service on port 7946, as
  Pyroscope's docs recommend on Kubernetes.
- A values flag, `pyroscope.compactor.separate` (default true), switches between
  this layout and today's single pod. Setting it false is the rollback.
- The ServiceMonitor scrapes both. `PyroscopeCompactorNoSuccessfulRun` reads the
  start time of the compactor pod instead of any `pyroscope-*` pod.
- Retention also stays set on the main workload, since it is a limit the read
  path consults.

## What needs the owner's explicit go-ahead

A StatefulSet's volume template cannot be edited in place. Moving the volume
means, once:

1. `kubectl -n monitoring delete statefulset pyroscope` (the pod goes with it),
2. the chart upgrade, which recreates it on the new volume,
3. later, `kubectl -n monitoring delete pvc data-pyroscope-0-old…` — the old
   local volume, once the new layout has run cleanly for a day.

Deletes are not something the assistant runs unasked.

## Risks

- **Profiling gap of a few minutes** during the switch, as with any restart.
- **Up to about an hour of recent profiles may be lost**: whatever the ingester
  has not flushed when the old pod stops lives only on the old volume. Whether
  1.18 flushes on shutdown is not confirmed. Mitigation: do the switch just
  after an hourly flush, and keep the old volume for a day.
- **Two compactors must never run at once without sharing a ring.** The main
  pod's target and the new Deployment change in the same upgrade.
- `CPUThrottlingHigh` (info, not routed) may show on the compactor while it
  clears what is left of the backlog.

## Left to the builder

Template layout, label names, probe settings for the compactor, the exact
rollout commands and the verification queries.

## Calls made by the assistant (not decided by the owner)

- Module list for the main workload.
- `mayastor-2-thin`, 10 Gi for the volume.
- The compactor's CPU and memory figures, and its preference for m920s.
- Removing this morning's CPU limit from the main workload.
- The `pyroscope.compactor.separate` flag as the rollback path.
- Doing the switch now rather than after tonight's block deletion.
