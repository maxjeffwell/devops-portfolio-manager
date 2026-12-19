#!/usr/bin/env python3
"""Check the Pyroscope compactor alert rules: file content and live evaluation.

Run from the repository root:  python3 scripts/monitoring/check-pyroscope-alerts.py
Needs kubectl access to the cluster (read-only queries against Prometheus).
"""
import json
import re
import subprocess
import sys
import urllib.parse

import yaml

FILE = "k8s/monitoring/pyroscope-compactor-alerts.yaml"
rules = {r["alert"]: r for g in yaml.safe_load(open(FILE))["spec"]["groups"] for r in g["rules"]}


def check(cond, msg):
    if not cond:
        sys.exit("FAIL: " + msg)


def query(expr):
    svc = subprocess.run("kubectl -n monitoring get svc --no-headers | awk '$1 ~ /kube-prometheus-prometheus$/ {print $1}' | head -1",
                         shell=True, capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["kubectl", "get", "--raw",
                          "/api/v1/namespaces/monitoring/services/%s:9090/proxy/api/v1/query?query=%s" % (svc, urllib.parse.quote(expr))],
                         capture_output=True, text=True)
    check(out.returncode == 0, "query failed: %s\n%s" % (expr, out.stderr[:300]))
    d = json.loads(out.stdout)
    check(d["status"] == "success", "query error: %s" % d)
    return d["data"]["result"]


check(set(rules) == {"PyroscopeCompactorRunsFailing", "PyroscopeCompactorNoSuccessfulRun", "PyroscopeBlockCleanupFailing"}, "rule set changed")
for name, r in rules.items():
    d = r["annotations"]["description"]
    # The compactor is its own pod: its log is not in pyroscope-0 any more.
    check("deploy/pyroscope-compactor" in d, name + ": description does not point at the compactor's log")
    query(r["expr"])  # must parse and evaluate

# The start time used for "never completed a run" must be the compactor
# process's own, not the newest of every Pyroscope pod (a restart of the main
# pod would otherwise push the alert out by 36 hours).
expr = rules["PyroscopeCompactorNoSuccessfulRun"]["expr"]
m = re.search(r"max\((process_start_time_seconds[^)]*\band on \(pod, job\) pyroscope_compactor_last_successful_run_timestamp_seconds)\)", expr)
check(m is not None, "start time is not tied to the pod that exports the compactor metric")
series = query(m.group(1))
pods = sorted({s["metric"]["pod"] for s in series})
check(len(pods) == 1 and pods[0].startswith("pyroscope-compactor-"), "start-time selector matches %r, want only the compactor pod" % pods)
print("OK")
