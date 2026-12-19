#!/usr/bin/env python3
"""Render the monitoring chart and check how Pyroscope is laid out.

Two layouts must both render correctly:
  separate=true   (default) the compactor is its own Deployment
  separate=false  one pod runs everything (the rollback)

Run from the repository root:  python3 scripts/monitoring/check-pyroscope-render.py
"""
import subprocess
import sys

import yaml

CHART = "helm-charts/monitoring"
MAIN_TARGET = ("distributor,ingester,querier,query-frontend,query-scheduler,store-gateway,"
               "tenant-settings,ad-hoc-profiles,admin,feature-flags,overrides-exporter")
JOIN = "dns+pyroscope-memberlist.monitoring.svc.cluster.local:7946"


def render(*extra):
    out = subprocess.run(["helm", "template", "prometheus", CHART, "-n", "monitoring", *extra],
                         capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("helm template failed:\n" + out.stderr[-2000:])
    return [d for d in yaml.safe_load_all(out.stdout) if d]


def find(docs, kind, name):
    hits = [d for d in docs if d.get("kind") == kind and d["metadata"]["name"] == name]
    return hits[0] if hits else None


def pod(w):
    return w["spec"]["template"]["spec"]


def container(w):
    return pod(w)["containers"][0]


def arg(w, flag):
    """Value of -flag=value, True for a bare -flag, None when absent."""
    for a in container(w).get("args", []):
        if a == flag:
            return True
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def env(w, name):
    return next((e.get("value") for e in container(w).get("env", []) if e["name"] == name), None)


def limits(w):
    return container(w).get("resources", {}).get("limits", {})


def requests(w):
    return container(w).get("resources", {}).get("requests", {})


def port(w, name):
    return next((p["containerPort"] for p in container(w).get("ports", []) if p["name"] == name), None)


def mount_path(w, name):
    return next((m["mountPath"] for m in container(w).get("volumeMounts", []) if m["name"] == name), None)


def secret(w):
    return next((e["secretRef"]["name"] for e in container(w).get("envFrom", []) if "secretRef" in e), None)


def preferred_hostname(w):
    terms = (pod(w).get("affinity", {}).get("nodeAffinity", {})
             .get("preferredDuringSchedulingIgnoredDuringExecution", []))
    for t in terms:
        for e in t["preference"].get("matchExpressions", []):
            if e["key"] == "kubernetes.io/hostname":
                return e["values"][0]
    return None


def check(cond, msg):
    if not cond:
        sys.exit("FAIL: " + msg)


def check_separate():
    docs = render()
    sts = find(docs, "StatefulSet", "pyroscope")
    dep = find(docs, "Deployment", "pyroscope-compactor")
    check(sts is not None, "StatefulSet pyroscope is missing")
    check(arg(sts, "-target") == MAIN_TARGET, "main -target is %r" % arg(sts, "-target"))
    check("compactor" not in str(arg(sts, "-target")).split(","), "main target still runs the compactor")
    check(dep is not None, "Deployment pyroscope-compactor is missing")

    # main workload: no CPU cap, unchanged memory, replicated volume under a new claim name
    check(env(sts, "GOMAXPROCS") is None, "main pod still sets GOMAXPROCS")
    check("cpu" not in limits(sts), "main pod still has a CPU limit")
    # 3Gi since 2026-12-19: a wide historical query got it OOM-killed at 2Gi.
    check(limits(sts).get("memory") == "3Gi" and requests(sts).get("memory") == "1280Mi", "main pod memory is %r" % limits(sts))
    check(env(sts, "GOMEMLIMIT") == "2700MiB", "main pod GOMEMLIMIT is %r (must sit below the 3Gi limit)" % env(sts, "GOMEMLIMIT"))
    vct = sts["spec"]["volumeClaimTemplates"][0]
    check(vct["metadata"]["name"] == "storage", "volume claim template is %r, want 'storage'" % vct["metadata"]["name"])
    check(vct["spec"]["storageClassName"] == "mayastor-2-thin", "main volume class is %r" % vct["spec"]["storageClassName"])
    check(vct["spec"]["resources"]["requests"]["storage"] == "10Gi", "main volume size is wrong")
    check(mount_path(sts, "storage") == "/data", "main volume is not mounted at /data")
    check(pod(sts).get("nodeSelector") == {"node-role.kubernetes.io/control-plane": "true"}, "main pod nodeSelector")
    # Owner's placement (2026-12-19): main pod on m720q, compactor on m920s.
    # Preferred, never required: the replicated volume lets it move if m720q is down.
    check(preferred_hostname(sts) == "m720q", "main pod does not prefer m720q (got %r)" % preferred_hostname(sts))
    check("requiredDuringSchedulingIgnoredDuringExecution" not in pod(sts).get("affinity", {}).get("nodeAffinity", {}),
          "main pod is hard-pinned to a node")

    # compactor: own budget, no persistent volume, prefers (never requires) m920s
    check(arg(dep, "-target") == "compactor", "compactor -target is %r" % arg(dep, "-target"))
    check(dep["spec"]["replicas"] == 1, "compactor replicas")
    check(dep["spec"].get("strategy", {}).get("type") == "Recreate", "compactor must never run two copies during a rollout")
    check(arg(dep, "-compactor.data-dir") == "/data-compactor", "compactor data dir")
    # Parallel block downloads/uploads per job. The default (8) moved blocks in
    # bursts over 100 Mbit/s; 2 spreads the same bytes out (owner, 2026-12-19).
    check(arg(dep, "-compactor.block-sync-concurrency") == "2",
          "compactor block-sync-concurrency is %r, want 2" % arg(dep, "-compactor.block-sync-concurrency"))
    check(arg(sts, "-compactor.block-sync-concurrency") is None, "block-sync-concurrency belongs on the compactor only")
    scratch = next((v for v in pod(dep).get("volumes", []) if v["name"] == "compactor-scratch"), None)
    check(scratch is not None and "emptyDir" in scratch, "compactor scratch volume is not an emptyDir")
    check(mount_path(dep, "compactor-scratch") == "/data-compactor", "compactor scratch mount")
    check(not any("persistentVolumeClaim" in v for v in pod(dep).get("volumes", [])), "compactor has a persistent volume")
    # 3Gi since 2026-12-19 (owner: more headroom than 2Gi). GOMEMLIMIT must stay
    # below the limit, or Go will not collect before the kernel kills the pod.
    check(limits(dep) == {"cpu": "4", "memory": "3Gi"}, "compactor limits are %r" % limits(dep))
    check(requests(dep) == {"cpu": "1", "memory": "512Mi"}, "compactor requests are %r" % requests(dep))
    # GOMAXPROCS is the real ceiling: Go never runs more threads than this, so it
    # must equal the CPU limit (less wastes the limit, more gets throttled in bursts).
    check(env(dep, "GOMAXPROCS") == limits(dep)["cpu"] == "4", "compactor GOMAXPROCS %r does not match its CPU limit" % env(dep, "GOMAXPROCS"))
    check(env(dep, "GOMEMLIMIT") == "2700MiB", "compactor GOMEMLIMIT is %r" % env(dep, "GOMEMLIMIT"))
    check(preferred_hostname(dep) == "m920s", "compactor does not prefer m920s")
    na = pod(dep).get("affinity", {}).get("nodeAffinity", {})
    check("requiredDuringSchedulingIgnoredDuringExecution" not in na, "compactor is hard-pinned to a node")
    check(pod(dep).get("nodeSelector") == {"node-role.kubernetes.io/control-plane": "true"}, "compactor nodeSelector")

    # shared
    for name, w in (("main", sts), ("compactor", dep)):
        check(arg(w, "-compactor.blocks-retention-period") == "720h", name + ": retention flag")
        check(arg(w, "-memberlist.join") == JOIN, name + ": memberlist join is %r" % arg(w, "-memberlist.join"))
        check(port(w, "memberlist") == 7946 and port(w, "http") == 4040, name + ": ports")
        check(secret(w) == "garage-pyroscope-credentials", name + ": credentials secret")
        check(arg(w, "-usage-stats.enabled") == "false", name + ": usage stats must stay off")
        check(mount_path(w, "config") == "/etc/pyroscope", name + ": config mount")
        # Mimir gossips on the same port in the same namespace, also unlabelled: a
        # reused pod address could otherwise merge the two clusters' rings.
        check(arg(w, "-memberlist.cluster-label") == "pyroscope", name + ": memberlist cluster label")
    check(container(sts)["image"] == container(dep)["image"], "the two workloads run different images")
    # Velero backs up every pod volume by default; the scratch directory's files
    # are deleted mid-merge, which breaks or bloats the nightly backup.
    ann = dep["spec"]["template"]["metadata"].get("annotations", {})
    check(ann.get("backup.velero.io/backup-volumes-excludes") == "compactor-scratch",
          "compactor scratch volume is not excluded from Velero backups")

    ml = find(docs, "Service", "pyroscope-memberlist")
    check(ml is not None and ml["spec"].get("clusterIP") == "None", "memberlist Service missing or not headless")
    check(ml["spec"]["selector"] == {"app.kubernetes.io/name": "pyroscope"}, "memberlist Service must select both workloads")
    check(ml["spec"].get("publishNotReadyAddresses") is True, "memberlist Service must publish not-ready pods")
    main_svc = find(docs, "Service", "pyroscope")
    check(main_svc["spec"]["selector"].get("app.kubernetes.io/component") == "monolithic",
          "Service pyroscope must keep selecting only the main pod")
    # The headless Service fronts the same pod: if the ServiceMonitor matched it
    # too, every metric of pyroscope-0 would exist twice (two jobs) and sums double.
    want = find(docs, "ServiceMonitor", "pyroscope")["spec"]["selector"]["matchLabels"]
    matched = [d["metadata"]["name"] for d in docs if d.get("kind") == "Service"
               and all(d["metadata"].get("labels", {}).get(k) == v for k, v in want.items())]
    check(matched == ["pyroscope"], "ServiceMonitor pyroscope matches Services %r, want only 'pyroscope'" % matched)
    csvc = find(docs, "Service", "pyroscope-compactor")
    check(csvc is not None and csvc["spec"]["selector"].get("app.kubernetes.io/component") == "compactor", "compactor Service")
    sm = find(docs, "ServiceMonitor", "pyroscope-compactor")
    check(sm is not None and sm["spec"]["selector"]["matchLabels"].get("app.kubernetes.io/component") == "compactor",
          "ServiceMonitor for the compactor")


def check_rollback():
    docs = render("--set", "pyroscope.compactor.separate=false")
    sts = find(docs, "StatefulSet", "pyroscope")
    check(find(docs, "Deployment", "pyroscope-compactor") is None, "rollback still renders the compactor Deployment")
    check(arg(sts, "-target") in (None, "all"), "rollback main target is %r, want all" % arg(sts, "-target"))
    check(arg(sts, "-compactor.blocks-retention-period") == "720h", "rollback lost the retention flag")
    check(find(docs, "ServiceMonitor", "pyroscope-compactor") is None, "rollback still renders the compactor ServiceMonitor")
    for name in ("pyroscope-compactor", "pyroscope-memberlist"):
        check(find(docs, "Service", name) is None, "rollback still renders Service " + name)
    # One pod again means the compactor shares it again: it must come back with
    # the CPU cap it had (2.9 cores of a 6-core server without it).
    check(limits(sts).get("cpu") == "1500m", "rollback pod has no CPU limit (got %r)" % limits(sts))
    check(env(sts, "GOMAXPROCS") == "2", "rollback pod does not set GOMAXPROCS=2")
    check(limits(sts).get("memory") == "3Gi", "rollback pod memory limit changed")
    check(sts["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "storage", "rollback changes the claim name")


if __name__ == "__main__":
    check_separate()
    check_rollback()
    print("OK")
