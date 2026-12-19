# Pyroscope Compactor Split Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run Pyroscope's compactor as its own Deployment with its own CPU budget, and move the remaining Pyroscope pod off m720q's node-local volume onto replicated storage.

**Architecture:** One chart (`helm-charts/monitoring`), same image/config/bucket/secret, two workloads selected by `-target`. Both join one memberlist cluster through a new headless Service. A values flag switches back to the single pod.

**Tech Stack:** Helm 3 chart templates, Pyroscope 1.18.1, k3s, OpenEBS Mayastor, Prometheus Operator CRDs.

**Spec:** `docs/superpowers/specs/2026-12-19-pyroscope-compactor-split-design.md`

## Global Constraints

- Apply the chart with `helm upgrade prometheus helm-charts/monitoring -n monitoring --reset-values` (plain commits to this chart are not live until then). `k8s/monitoring/*` is applied by ArgoCD app `monitoring-manifests` on push.
- Commit straight to `main`; no attribution trailers.
- Main workload target, verbatim: `distributor,ingester,querier,query-frontend,query-scheduler,store-gateway,tenant-settings,ad-hoc-profiles,admin,feature-flags,overrides-exporter`.
- Compactor target, verbatim: `compactor`.
- Retention flag on both workloads, verbatim: `-compactor.blocks-retention-period=720h`.
- Volume for the main workload: storage class `mayastor-2-thin`, size `10Gi`. The StatefulSet's volume claim template is renamed from `data` to `storage` (new claim `storage-pyroscope-0`), mounted at the same path `/data`, so the old claim `data-pyroscope-0` is not reused and stays untouched until Task 4.
- Compactor resources: requests `cpu: 500m`, `memory: 512Mi`; limits `cpu: "2"`, `memory: 2Gi`; env `GOMAXPROCS=2`, `GOMEMLIMIT=1800MiB`.
- Main workload: no CPU limit, no `GOMAXPROCS`; memory request `1280Mi`, limit `2Gi`, `GOMEMLIMIT=1800MiB` (unchanged).
- Compactor placement: `preferredDuringSchedulingIgnoredDuringExecution` for `kubernetes.io/hostname: m920s` (never required), plus `nodeSelector` `node-role.kubernetes.io/control-plane: "true"`.
- Main workload placement: `nodeSelector` `node-role.kubernetes.io/control-plane: "true"` (the three servers; all mount Mayastor volumes), as Tempo.
- Never run two compactors that do not share a ring: the main pod's target and the compactor Deployment change in the same `helm upgrade`.
- `kubectl delete` is run only for the two objects the owner approved: StatefulSet `monitoring/pyroscope` (Task 3) and, a day later and after asking again, the old PVC `data-pyroscope-0` (Task 4).
- No pod with a PVC is restarted while a Velero backup is `InProgress`.

## Review Focus

1. **Rollback flag.** With `pyroscope.compactor.separate=false` the chart must render today's single pod (`-target` absent or `all`, no compactor Deployment). Pinned by the render check in Task 1.
2. **Two compactors at once.** A partial apply (Deployment created while the StatefulSet still runs `all`) must not be possible from this chart. Pinned in Task 1: the render check asserts the main target excludes `compactor` whenever the Deployment exists.
3. **Compactor pod killed mid-job.** It has no volume; it must come back and continue without manual steps. Pinned in Task 3 step 7 (delete-free: observe after the planned restart that jobs resume and none fail).
4. **Main pod rescheduled to another server.** The point of the replicated volume. Pinned in Task 3 step 6: PV has no single-node affinity.
5. **Alert rule after the split.** `PyroscopeCompactorNoSuccessfulRun` must evaluate against the compactor pod only, and still return a result before the first completed run. Pinned in Task 2.

---

### Task 1: Chart renders two workloads behind a flag

**Files:**
- Create: `scripts/monitoring/check-pyroscope-render.py`
- Create: `helm-charts/monitoring/templates/pyroscope-compactor-deployment.yaml`
- Modify: `helm-charts/monitoring/templates/pyroscope-statefulset.yaml`
- Modify: `helm-charts/monitoring/templates/pyroscope-service.yaml`
- Modify: `helm-charts/monitoring/templates/pyroscope-servicemonitor.yaml`
- Modify: `helm-charts/monitoring/templates/pyroscope-configmap.yaml`
- Modify: `helm-charts/monitoring/values.yaml` (the `pyroscope:` block)

**Interfaces:**
- Produces (object names later tasks use): StatefulSet `pyroscope` (labels `app.kubernetes.io/name: pyroscope`, `app.kubernetes.io/component: monolithic` — unchanged so existing Services keep selecting it); Deployment `pyroscope-compactor` (labels `app.kubernetes.io/name: pyroscope`, `app.kubernetes.io/component: compactor`); Services `pyroscope`, `pyroscope-headless` (unchanged), `pyroscope-compactor` (port `http` 4040), `pyroscope-memberlist` (headless, port `memberlist` 7946, selects `app.kubernetes.io/name: pyroscope` only, `publishNotReadyAddresses: true`).
- Values added: `pyroscope.compactor.separate` (bool, default `true`), `pyroscope.compactor.resources`, `pyroscope.compactor.preferredNode` (`m920s`), `pyroscope.nodeSelector` set to the control-plane selector.

- [ ] **Step 1: Write the render check**

`scripts/monitoring/check-pyroscope-render.py`: runs `helm template prometheus helm-charts/monitoring -n monitoring` twice (default values, and `--set pyroscope.compactor.separate=false`), parses the YAML, and asserts:

```python
MAIN_TARGET = "distributor,ingester,querier,query-frontend,query-scheduler,store-gateway,tenant-settings,ad-hoc-profiles,admin,feature-flags,overrides-exporter"
# separate=true
assert arg(sts, "-target") == MAIN_TARGET
assert "compactor" not in arg(sts, "-target").split(",")
assert env(sts, "GOMAXPROCS") is None and "cpu" not in limits(sts)
assert limits(sts)["memory"] == "2Gi" and env(sts, "GOMEMLIMIT") == "1800MiB"
assert vct(sts)["storageClassName"] == "mayastor-2-thin" and vct(sts)["resources"]["requests"]["storage"] == "10Gi"
assert vct(sts)["metadata"]["name"] == "storage" and mount_path(sts, "storage") == "/data"
assert arg(dep, "-target") == "compactor" and dep["spec"]["replicas"] == 1
assert arg(dep, "-compactor.blocks-retention-period") == "720h" == arg(sts, "-compactor.blocks-retention-period")
assert arg(dep, "-compactor.data-dir") == "/data-compactor"
assert volume(dep, "compactor-scratch")["emptyDir"] is not None and no_pvc(dep)
assert limits(dep) == {"cpu": "2", "memory": "2Gi"} and requests(dep) == {"cpu": "500m", "memory": "512Mi"}
assert env(dep, "GOMAXPROCS") == "2" and env(dep, "GOMEMLIMIT") == "1800MiB"
assert preferred_hostname(dep) == "m920s" and required_node_affinity(dep) is None
for w in (sts, dep):
    assert arg(w, "-memberlist.join") == "dns+pyroscope-memberlist.monitoring.svc.cluster.local:7946"
    assert container_port(w, "memberlist") == 7946
    assert env_from_secret(w) == "garage-pyroscope-credentials"
assert svc("pyroscope-memberlist")["spec"]["clusterIP"] == "None"
assert svc("pyroscope-memberlist")["spec"]["selector"] == {"app.kubernetes.io/name": "pyroscope"}
assert svc("pyroscope")["spec"]["selector"]["app.kubernetes.io/component"] == "monolithic"
assert servicemonitor_selects("pyroscope-compactor")
# separate=false  (rollback)
assert dep is None and arg(sts, "-target") in (None, "all")
assert arg(sts, "-compactor.blocks-retention-period") == "720h"
```

- [ ] **Step 2: Run it, expect failure**

Run: `python3 scripts/monitoring/check-pyroscope-render.py`
Expected: FAIL on the first assertion (`-target` is absent today).

- [ ] **Step 3: Values**

In `values.yaml` under `pyroscope:`: set `nodeSelector` to `node-role.kubernetes.io/control-plane: "true"`; remove `resources.limits.cpu` (keep the comment history, add one line saying it moved to the compactor on 2026-12-19); `persistence.storageClass: mayastor-2-thin`, `persistence.size: 10Gi`; add

```yaml
  compactor:
    separate: true          # false = one pod running everything (rollback)
    preferredNode: m920s
    resources:
      requests: { cpu: 500m, memory: 512Mi }
      limits:   { cpu: "2",  memory: 2Gi }
```

- [ ] **Step 4: Templates**

- `pyroscope-statefulset.yaml`: rename the volume claim template and its mount from `data` to `storage` (mount path stays `/data`); when `separate`, add `-target=<MAIN_TARGET>` and `-memberlist.join=dns+pyroscope-memberlist.{{ .Release.Namespace }}.svc.cluster.local:7946`; add container port `memberlist` 7946; remove the `GOMAXPROCS` env.
- `pyroscope-compactor-deployment.yaml` (rendered only when `enabled` and `separate`): same image, config mount, `envFrom` secret, security context, priority class and probes (`/ready` on `http`) as the StatefulSet; args `-config.file`, `-config.expand-env=true`, `-usage-stats.enabled=false`, `-target=compactor`, `-compactor.blocks-retention-period=720h`, `-compactor.data-dir=/data-compactor`, `-memberlist.join=…`; `emptyDir` volume `compactor-scratch` at `/data-compactor`; `strategy: Recreate`; the `checksum/config` annotation.
- `pyroscope-service.yaml`: add `pyroscope-compactor` and `pyroscope-memberlist` as specified under Interfaces.
- `pyroscope-servicemonitor.yaml`: add a second ServiceMonitor `pyroscope-compactor` selecting `app.kubernetes.io/component: compactor`, same endpoint settings.
- `pyroscope-configmap.yaml`: leave `target: all` (the flag overrides it; it is what the rollback uses). Add a comment saying so.

- [ ] **Step 5: Run the check and the linter, expect pass**

Run: `python3 scripts/monitoring/check-pyroscope-render.py && helm lint helm-charts/monitoring`
Expected: `OK` and `0 chart(s) failed`.

- [ ] **Step 6: Confirm the binary accepts both argument sets**

Run (read-only, in the running pod): `kubectl -n monitoring exec pyroscope-0 -- /usr/bin/pyroscope -target=<MAIN_TARGET> -modules` and the same with `-target=compactor -compactor.data-dir=/tmp/x -memberlist.join=dns+x:7946 -modules`.
Expected: the module list prints; no "flag provided but not defined", no "unknown module".

- [ ] **Step 7: Commit** (not applied yet)

```bash
git add scripts/monitoring/check-pyroscope-render.py helm-charts/monitoring
git commit -m "pyroscope: compactor as its own Deployment, main pod on replicated storage (not applied yet)"
git push
```

### Task 2: Alert rule follows the compactor pod

**Files:**
- Modify: `k8s/monitoring/pyroscope-compactor-alerts.yaml`

**Interfaces:**
- Consumes: pod name prefix `pyroscope-compactor-` from Task 1.

- [ ] **Step 1: Change the selector**

In `PyroscopeCompactorNoSuccessfulRun`, replace `process_start_time_seconds{pod=~"pyroscope-.*"}` with `process_start_time_seconds{pod=~"pyroscope-compactor-.*|pyroscope-0"}` — it must keep working in the rollback layout, where the compactor lives in `pyroscope-0`. Update the header comment with one line on the split.

- [ ] **Step 2: Validate**

Run: `kubectl apply --dry-run=server -f k8s/monitoring/pyroscope-compactor-alerts.yaml`
Expected: `configured (server dry run)`.

- [ ] **Step 3: Commit and push** (ArgoCD applies it; it is correct before and after the cutover)

```bash
git add k8s/monitoring/pyroscope-compactor-alerts.yaml
git commit -m "alerts: compactor start time comes from the compactor pod once it is split out"
git push
```

- [ ] **Step 4: Confirm it evaluates**

Query the rules API for group `pyroscope-compactor`. Expected: all three rules `health=ok`.

### Task 3: Cutover

**Files:** none (cluster operations). Record what was run in the final report.

**Interfaces:**
- Consumes: the pushed chart from Task 1.

- [ ] **Step 1: Pre-checks**

No Velero backup `InProgress`; `git status` clean and `HEAD` pushed; record the bucket's size and object count (`garage bucket info pyroscope-profiles`) and `pyroscope_bucket_blocks_count`.

- [ ] **Step 2: Wait for the hourly flush**

Watch `kubectl -n monitoring logs pyroscope-0 | grep "shipper finished"` until a line reports `uploaded_blocks=1` or more. Proceed within five minutes of it.
Expected: that line appears about once an hour; unflushed data is then at its minimum.

- [ ] **Step 3: Delete the StatefulSet** (approved by the owner 2026-12-19)

Run: `kubectl -n monitoring delete statefulset pyroscope`
Expected: the pod terminates; PVC `data-pyroscope-0` remains.

- [ ] **Step 4: Confirm the old claim is left alone**

The new StatefulSet's volume template is named `storage` (Task 1), so it creates `storage-pyroscope-0` and never touches `data-pyroscope-0`. A StatefulSet reuses an existing claim of the same name whatever its template says, which is why the name changes.
Run: `kubectl -n monitoring get pvc data-pyroscope-0`
Expected: still `Bound`, class `openebs-lvmpv`. Nothing is deleted here.

- [ ] **Step 5: Apply**

Run: `helm upgrade prometheus helm-charts/monitoring -n monitoring --reset-values`
Expected: `STATUS: deployed`; pods `pyroscope-0` and `pyroscope-compactor-…` reach `1/1 Running`.

- [ ] **Step 6: Verify the layout**

Expected, each checked:
- `pyroscope-0` args contain the main target, none contains `compactor`; its PVC is `storage-pyroscope-0`, `mayastor-2-thin`, 10Gi, and its PV has no single-node affinity.
- `pyroscope-compactor` has no PVC and runs on m920s (preferred) or another server.
- `/ring` or `/memberlist` on either pod lists both members.
- Prometheus has targets for both; `count(up{pod=~"pyroscope.*"} == 1)` covers both pods.

- [ ] **Step 7: Verify behaviour**

Expected, each checked:
- Ingestion: `rate(pyroscope_distributor_received_compressed_bytes_sum[3m]) > 0`; no `level=error` in `pyroscope-0`.
- Queries: `/pyroscope/render` for `service_name="ebpf/default/litellm"` over the last 10 minutes returns samples.
- Compaction: `compaction job succeeded` lines appear in the compactor pod within 35 minutes, `compaction job failed` count is 0, and each job takes well under the 9 minutes seen under the old shared cap.
- The main pod logs no compactor lines.
- m720q's and m920s's CPU pressure (`/proc/pressure/cpu`, avg60) are both recorded; neither above 20.
- No alert other than info-level `CPUThrottlingHigh` on the compactor.

- [ ] **Step 8: Rollback, if any check in steps 6-7 fails and cannot be fixed forward**

`helm upgrade … --reset-values --set pyroscope.compactor.separate=false` returns to one pod (on the new volume). State plainly in the report that this was done and why.

### Task 4: Clean up and record

**Files:**
- Modify: `docs/superpowers/specs/2026-12-19-pyroscope-compactor-split-design.md` (status line)
- Modify: `~/.claude/projects/-home-maxjeffwell/memory/project_pyroscope_compactor_stuck_2026_12_19.md`

- [ ] **Step 1: Mark the design implemented**, with the date and the commit of Task 1.

- [ ] **Step 2: Update the memory note**: two workloads, the flag, where the volume lives, and that the old claim `data-pyroscope-0` on m720q is awaiting deletion.

- [ ] **Step 3: A day later, ask the owner, then remove the old volume**

Only after a full day of clean running and a fresh yes: `kubectl -n monitoring delete pvc data-pyroscope-0` (its storage class deletes the LVM volume with it). Verify `lvs` on m720q no longer lists it.
