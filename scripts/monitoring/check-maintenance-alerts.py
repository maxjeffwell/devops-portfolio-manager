#!/usr/bin/env python3
"""Check the storage-backend maintenance alerts against the live Prometheus.

For every rule: it must parse and evaluate, be QUIET right now (the backends are
healthy), and not be quiet for the wrong reason: every metric it reads must
exist, and every "too long since the last success" rule must fire when its
threshold is set to zero.

Run from the repository root:  python3 scripts/monitoring/check-maintenance-alerts.py
Needs kubectl access to the cluster (read-only queries).
"""
import json
import re
import subprocess
import sys
import urllib.parse

import yaml

FILE = "k8s/monitoring/storage-maintenance-alerts.yaml"
EXPECTED = {
    "MimirCompactorNoSuccessfulRun", "MimirCompactorRunsFailing", "MimirBlockCleanupStale",
    "MimirBucketIndexStale", "MimirIngesterBlocksNotShipped", "MimirIngesterUploadsFailing",
    "MimirBucketOperationsFailing",
    "LokiRetentionStale", "LokiCompactionStale", "LokiIndexBuildStale",
    "TempoCompactionFailing", "TempoRetentionFailing", "TempoBlocklistPollFailing",
    "TempoCompactionBacklog", "TempoFlushesFailing",
    "PyroscopeBucketIndexStale", "PyroscopeBucketOperationsFailing",
    "VolumeTrimStale", "VolumeTrimFailedVolumes",
}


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


try:
    doc = yaml.safe_load(open(FILE))
except FileNotFoundError:
    sys.exit("FAIL: %s does not exist" % FILE)
check(doc["metadata"]["labels"].get("release") == "prometheus", "rule object lacks the label Prometheus selects on")
rules = {r["alert"]: r for g in doc["spec"]["groups"] for r in g["rules"]}
check(set(rules) == EXPECTED, "rule set differs: missing %s, extra %s" % (sorted(EXPECTED - set(rules)), sorted(set(rules) - EXPECTED)))

KEYWORDS = {"time", "max", "min", "sum", "count", "increase", "rate", "max_over_time", "and", "or", "on", "by",
            "offset", "job", "operation", "h", "d", "m"}
for name, r in sorted(rules.items()):
    expr = r["expr"]
    check(r["labels"].get("severity") in ("warning", "critical"), name + ": no severity")
    check(len(r["annotations"].get("description", "")) > 60, name + ": description does not say what to do")
    firing = query(expr)
    check(firing == [], "%s is true right now: %s" % (name, [(s["metric"], s["value"][1]) for s in firing][:3]))
    metrics = sorted({m for m in re.findall(r"[a-z][a-z0-9_]{9,}", expr) if m not in KEYWORDS})
    check(metrics, name + ": no metric found in the expression")
    for m in metrics:
        check(query("count(%s)" % m) != [], "%s reads %s, which does not exist (the rule could never fire)" % (name, m))
    if name.endswith("Stale") or name.endswith("NoSuccessfulRun"):
        forced, n = re.subn(r"> \d+ \* (3600|86400)", "> 0", expr)
        check(n >= 1, name + ": no age threshold found")
        check(query(forced) != [], name + ": stays quiet even with its threshold at zero")
print("OK: %d rules quiet now, all metrics present, staleness rules can fire" % len(rules))
