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


check(set(rules) == {"PyroscopeCompactorRunsFailing", "PyroscopeCompactorNoSuccessfulRun",
                     "PyroscopeBlockCleanupFailing", "PyroscopeCompactorAbsent"}, "rule set is %r" % sorted(rules))
for name, r in rules.items():
    d = r["annotations"]["description"]
    # The compactor is its own pod: its log is not in pyroscope-0 any more.
    check("deploy/pyroscope-compactor" in d, name + ": description does not point at the compactor's log")
    query(r["expr"])  # must parse and evaluate

# "No successful run" must survive restarts: the timestamp lives in the process
# and is 0 after every restart, and a new pod name starts a new series. So the
# rule has to look back over time and across pods, not at the current value or
# at a process start time (which every restart resets).
expr = rules["PyroscopeCompactorNoSuccessfulRun"]["expr"]
check("process_start_time_seconds" not in expr, "rule still depends on a process start time (a restart resets its clock)")
m = re.search(r"max\(max_over_time\(pyroscope_compactor_last_successful_run_timestamp_seconds\[7d\]\)\)", expr)
check(m is not None, "rule does not look back over time for the last success")
seen = query(m.group(0))
check(seen and float(seen[0]["value"][1]) > 0, "no success found in 7 days by the look-back (expected the 2026-12-19 09:11 UTC run)")
# The absence rule must be quiet while the compactor is up.
check(query(rules["PyroscopeCompactorAbsent"]["expr"]) == [], "PyroscopeCompactorAbsent is true although the compactor is running")
print("OK")
