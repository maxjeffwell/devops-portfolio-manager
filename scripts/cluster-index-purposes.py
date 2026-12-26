#!/usr/bin/env python3
"""Check, stamp and apply the cluster index's purpose statements.

The statements file is PRIVATE and lives outside this repository (see
k8s/cluster-index/code/purposes.py for its format).

  check  --file PATH   validate the shape; refuse any statement that contains something shaped
                       like a credential, or a value equal to a Doppler secret
  stamp  --file PATH   record, for each application's statement, which parts the application
                       has now (so the index can say when a statement has gone stale)
  apply  --file PATH   check, then create or replace ConfigMap cluster-index/cluster-index-purposes

Standard library only. Secret values are compared in memory and never printed.
"""
import argparse
import copy
import json
import re
import subprocess
import sys
import time

REF = re.compile(r"^[A-Z][A-Za-z]+(/[^/\s]+){1,2}$")
SHAPES = [
    ("a URL with a password", re.compile(r"[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@", re.I)),
    ("a storage key id", re.compile(r"\bGK[0-9a-f]{24}\b")),
    ("a long hex string", re.compile(r"\b[0-9a-fA-F]{32,}\b")),
    ("a long encoded string", re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{28,}={0,2}(?![A-Za-z0-9+/=_-])")),
]
MIN_SECRET = 8


def check(doc, secret_values=()):
    """A list of problems (empty = fine). A problem names the entry and the kind of finding,
    never the text that matched."""
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), dict):
        return ["the file must be {written, entries: {ref: {text, written_for}}}"]
    problems = []
    secrets = [v for v in secret_values if isinstance(v, str) and len(v) >= MIN_SECRET]
    for ref, e in doc["entries"].items():
        if not REF.match(ref):
            problems.append("%r is not a resource ref (Kind/namespace/name)" % ref[:60]); continue
        if not (isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"].strip() and isinstance(e.get("written_for", ""), str)):
            problems.append("%s: needs a non-empty text and a written_for string" % ref); continue
        if len(e["text"]) > 1000:
            problems.append("%s: longer than 1000 characters" % ref)
        for label, rx in SHAPES:
            if rx.search(e["text"]):
                problems.append("%s: contains %s" % (ref, label))
        if any(v in e["text"] for v in secrets):
            problems.append("%s: contains the value of a stored secret" % ref)
    return problems


def stamp(doc, hashes, today=None):
    """A copy with written_for set for every application statement whose application exists now."""
    out = copy.deepcopy(doc)
    for ref, e in out["entries"].items():
        parts = ref.split("/")
        e["written_for"] = hashes.get(parts[2], "") if parts[0] == "Application" and len(parts) == 3 else ""
    out["written"] = today or time.strftime("%Y-%m-%d", time.gmtime())
    return out


def _run(*cmd, stdin=None):
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("%s failed: %s" % (cmd[0], r.stderr.strip()[-300:]))
    return r.stdout


def doppler_values():
    return [v for v in json.loads(_run("doppler", "secrets", "download", "-p", "portfolio", "-c", "prd", "--no-file", "--format", "json")).values() if isinstance(v, str)]


def live_hashes():
    """{application name: membership hash}, computed in the index's own pod from the stored links."""
    code = ("import json\nfrom clusterindex import purposes, store\nnodes, off = {}, None\n"
            "while True:\n"
            "    body = {'limit': 500, 'with_payload': ['kind', 'namespace', 'name', 'links']}\n"
            "    if off: body['offset'] = off\n"
            "    r = store.q('/collections/%s/points/scroll' % store.COLLECTION, body)['result']\n"
            "    for p in r['points']:\n"
            "        pl = p['payload']\n"
            "        if pl.get('kind') != '_meta': nodes[(pl['kind'], pl.get('namespace') or '', pl['name'])] = {'links': pl.get('links') or []}\n"
            "    off = r.get('next_page_offset')\n"
            "    if not off: break\n"
            "print(json.dumps({a: purposes.membership_hash(m) for a, m in purposes.members(nodes).items()}))\n")
    return json.loads(_run("kubectl", "-n", "cluster-index", "exec", "deploy/server", "--", "python", "-c", code).strip().splitlines()[-1])


def apply(path, run=_run, secret_values=None):
    doc = json.load(open(path))
    problems = check(doc, doppler_values() if secret_values is None else secret_values)
    if problems:
        print("not applied:\n  " + "\n  ".join(problems))
        return 1
    manifest = json.dumps({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cluster-index-purposes", "namespace": "cluster-index"},
                           "data": {"purposes.json": json.dumps(doc, indent=1, sort_keys=True)}})
    run("kubectl", "apply", "-f", "-", stdin=manifest)
    print("applied %d statements" % len(doc["entries"]))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("check", "stamp", "apply"))
    ap.add_argument("--file", required=True)
    a = ap.parse_args()
    if a.command == "apply":
        return apply(a.file)
    doc = json.load(open(a.file))
    if a.command == "check":
        problems = check(doc, doppler_values())
        print("\n".join(problems) if problems else "ok: %d statements" % len(doc["entries"]))
        return 1 if problems else 0
    hashes = live_hashes()
    out = stamp(doc, hashes)
    json.dump(out, open(a.file, "w"), indent=1, sort_keys=True)
    apps = [r.split("/")[2] for r in out["entries"] if r.startswith("Application/")]
    print("stamped %d application statements; applications without a statement: %s" % (
        sum(1 for x in apps if x in hashes), ", ".join(sorted(set(hashes) - set(apps))) or "none"))
    unknown = sorted(set(apps) - set(hashes))
    if unknown:
        print("statements for applications that do not exist: %s" % ", ".join(unknown))
    return 0


if __name__ == "__main__":
    sys.exit(main())
