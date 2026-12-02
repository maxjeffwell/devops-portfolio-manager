# Reclaim policy: Retain for data, Delete for the clone classes (2026-09-30, corrected 2026-12-02)

Volumes that hold data are `Retain`: deleting a PVC must not destroy them. Before
2026-09-30 all Mayastor classes and `openebs-lvmpv-vg0` were `Delete`, which meant
deleting a PVC destroyed the volume immediately: the Neon pageservers/safekeepers,
vaultwarden, garage, channels-dvr and the Mayastor etcd member sat one
`kubectl delete pvc` away from relying on backups.

## State as of 2026-12-02

| Class | reclaimPolicy | Why |
|---|---|---|
| mayastor-1, mayastor-2, mayastor-sata, mayastor-2-sata, mayastor-ovms-models | Retain | data classes |
| mayastor-1-thin, mayastor-2-thin, mayastor-sata-thin, mayastor-2-sata-thin, mayastor-single-replica-thin | **Delete** | Velero's data mover makes its temporary snapshot clones from these (backupPVC). With Retain every snapshot backup would leave a clone behind, and Mayastor's orphan-volume GC is off (`--enable-orphan-vol-gc=false`) |
| mayastor-single-replica | Delete | rendered by the openebs chart, no reclaim knob |

- **mayastor-2-thin is the cluster default** and several real volumes live on the thin
  classes. A real volume created from a `Delete` class gets a `Delete` PV: patch it.
  `kubectl patch pv <pv> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'`
- **All 21 Mayastor PVs are `Retain`** (10 were found `Delete` and patched on 2026-12-02).
  Check: `kubectl get pv -o custom-columns=N:.metadata.name,R:.spec.persistentVolumeReclaimPolicy,C:.spec.storageClassName | grep mayastor`
- **What went wrong between 09-30 and 12-02:** this file and the manifests said
  "Retain everywhere", but every Mayastor class in the cluster had been re-created on
  2026-10-06 with `Delete` (their last-applied annotation said Delete too) and nobody
  noticed: `kubectl apply` cannot change an immutable field, and one manifest
  (thin-backup-clone-storageclasses.yaml) did not even parse. Diff git against the
  cluster after touching these files: `kubectl diff -f .`

## Facts

- `reclaimPolicy` is **immutable** on a StorageClass. Changing it = `kubectl delete -f`
  then `kubectl apply -f` the file. PVs reference the class by name only, so existing
  volumes are unaffected by the recreation; the only cost is that a PVC created in the
  few-second gap fails to bind until the class is back.
- The class only sets the policy for **future** PVs. Existing PVs carry their own
  `spec.persistentVolumeReclaimPolicy`; all 29 live `Delete` PVs were patched to
  `Retain` on 2026-09-30.
- `mayastor-single-replica` is rendered by the openebs umbrella chart (release
  `mayastor`) with no reclaim knob, so it stays `Delete`. Its single PV
  (monitoring/crowdsec-lapi-data) was patched to Retain. Prefer
  `mayastor-single-replica-thin` (ours, Retain) for new single-replica volumes.
- This directory and `k8s/openebs-lvm-localpv/storageclasses.yaml` are applied **by
  hand** (`kubectl diff -f` first, then `kubectl apply -f`); no ArgoCD app covers them.

## What Retain changes operationally

Deleting a PVC now leaves the PV in `Released`. To actually free space:

- Mayastor: `kubectl delete pv <name>` is documented here (2026-09-30) as removing the
  Mayastor volume. NOT re-verified on 2026-12-02, and orphan-volume GC is off, so check
  afterwards with `kubectl mayastor -n openebs get volumes` and delete a leftover with
  the plugin if needed.
- lvm-localpv: `kubectl delete pv <name>` does **not** free the LV; also delete the
  `lvmvolume` CR in namespace `openebs`, or let the snapshot janitor / a manual
  `lvremove` do it. See memory note on the immich ml-cache move (2026-09-30).

To reuse a Released PV, clear `spec.claimRef` and bind a new PVC to it.
