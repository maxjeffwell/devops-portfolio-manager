#!/usr/bin/env python3
"""Render the monitoring chart and check where Mimir may run and what it stores on.

Run from the repository root:  python3 scripts/monitoring/check-mimir-render.py
"""
import subprocess
import sys

import yaml

out = subprocess.run(["helm", "template", "prometheus", "helm-charts/monitoring", "-n", "monitoring"],
                     capture_output=True, text=True)
if out.returncode != 0:
    sys.exit("helm template failed:\n" + out.stderr[-2000:])
sts = next(d for d in yaml.safe_load_all(out.stdout)
           if d and d.get("kind") == "StatefulSet" and d["metadata"]["name"] == "mimir-monolithic")
pod = sts["spec"]["template"]["spec"]
c = pod["containers"][0]


def check(cond, msg):
    if not cond:
        sys.exit("FAIL: " + msg)


vct = sts["spec"]["volumeClaimTemplates"][0]
# A StatefulSet reuses an existing claim of the same name, so the old name
# ("data") would reattach the node-local volume.
check(vct["metadata"]["name"] == "storage", "claim template is %r, want 'storage'" % vct["metadata"]["name"])
check(vct["spec"]["storageClassName"] == "mayastor-2-thin", "storage class is %r" % vct["spec"]["storageClassName"])
check(vct["spec"]["resources"]["requests"]["storage"] == "20Gi", "volume size changed")
mounts = {m["name"]: m["mountPath"] for m in c["volumeMounts"]}
check(mounts.get("storage") == "/data", "volume is not mounted at /data (the config's tsdb dir)")
check(pod.get("nodeSelector") == {"node-role.kubernetes.io/control-plane": "true"},
      "nodeSelector is %r: must allow all three servers, not one host" % pod.get("nodeSelector"))
na = pod.get("affinity", {}).get("nodeAffinity", {})
check("requiredDuringSchedulingIgnoredDuringExecution" not in na, "Mimir is hard-pinned to a node")
pref = [e["values"] for t in na.get("preferredDuringSchedulingIgnoredDuringExecution", [])
        for e in t["preference"]["matchExpressions"] if e["key"] == "kubernetes.io/hostname"]
check(pref == [["m920s"]], "Mimir does not prefer m920s (got %r)" % pref)
check(c["resources"] == {"requests": {"cpu": "200m", "memory": "3Gi"}, "limits": {"memory": "4Gi"}}, "resources changed")
# The buckets of Mimir, Tempo and Pyroscope are reached through Service
# garage-home. Its address must be a LAN address: the overlay tunnel
# (100.64.0.0/10) also carries the etcd clusters' heartbeats, and bulk block
# traffic through it made them miss their 100 ms mark (2026-12-19).
import ipaddress
docs = [d for d in yaml.safe_load_all(out.stdout) if d]
ep = next(d for d in docs if d.get("kind") == "Endpoints" and d["metadata"]["name"] == "garage-home")
addr = ep["subsets"][0]["addresses"][0]["ip"]
check(ipaddress.ip_address(addr) not in ipaddress.ip_network("100.64.0.0/10"),
      "garage-home points at overlay address %s; bucket traffic would share the tunnel with etcd" % addr)
check(addr == "192.168.50.115", "garage-home points at %s, want elitedesk's LAN address 192.168.50.115" % addr)
print("OK")
