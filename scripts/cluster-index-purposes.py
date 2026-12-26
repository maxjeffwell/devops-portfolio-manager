#!/usr/bin/env python3
"""Check, stamp and apply the cluster index's purpose statements.

The statements file is PRIVATE and lives outside this repository (see
k8s/cluster-index/code/purposes.py for its format).

  check  --file PATH   validate the shape; refuse any statement that contains something shaped
                       like a credential, or a value equal to a Doppler secret
  stamp  --file PATH   record, for each application statement not stamped yet, which parts the
                       application has now. A stale statement is listed and left alone until it
                       is named with --ref (or --all) after someone has reread it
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

# The name part may itself contain slashes (an NFS export is Endpoint/<server>:/<path>).
REF = re.compile(r"^[A-Z][A-Za-z]+(/[^/\s]+)(/\S+)?$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HASH = re.compile(r"^([0-9a-f]{16})?$")
_ENCODED = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{28,}={0,2}(?![A-Za-z0-9+/=_-])")


_K8S_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _plain_segment(seg):
    return seg.isalpha() or seg.isdigit() or len(seg) <= 10


def _encoded(text):
    """Any long run of key-like characters, unless it reads as a Kubernetes name: lower-case
    words joined by hyphens, where no word is a long mix of letters and digits
    (prometheus-prometheus-kube-prometheus-prometheus passes, a 32-character token does not)."""
    return any(not (_K8S_NAME.match(m) and all(_plain_segment(x) for x in m.split("-"))) for m in _ENCODED.findall(text))


SHAPES = [
    ("a URL with a password", re.compile(r"[a-z][a-z0-9+.-]*://[^\s/:@]*:[^\s@]+@", re.I).search),
    ("a storage key id", re.compile(r"\bGK[0-9a-f]{24}\b").search),
    ("a long hex string", re.compile(r"\b[0-9a-fA-F]{32,}\b").search),
    ("a long encoded string", _encoded),
]
MIN_SECRET = 8
# Doppler keys whose values are not secrets: Doppler's own labels, and values that are built
# into browser bundles (public by construction). Their values are ordinary words ("portfolio").
PUBLIC_NAME = re.compile(r"^(DOPPLER_|VITE_|NEXT_PUBLIC_|REACT_APP_|GATSBY_)")


def comparable(values):
    """({name: value} worth comparing, {reason: how many were left out})."""
    kept, skipped = {}, {}
    for name, v in values.items():
        if not isinstance(v, str):
            continue
        why = "public by name" if PUBLIC_NAME.match(name) else "shorter than %d characters" % MIN_SECRET if len(v) < MIN_SECRET else None
        if why:
            skipped[why] = skipped.get(why, 0) + 1
        else:
            kept[name] = v
    return kept, skipped


def _findings(text, secrets):
    out = ["contains %s" % label for label, hit in SHAPES if hit(text)]
    out += ["contains the value of stored secret %s" % name if name else "contains the value of a stored secret"
            for name, v in secrets if v in text]
    return out


def check(doc, secret_values=()):
    """A list of problems (empty = fine). A problem names the entry and the kind of finding,
    never the text that matched. Every string that would be published is scanned: the date,
    each ref, each text, each written_for. secret_values is {name: value} or a list of values."""
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), dict):
        return ["the file must be {written, entries: {ref: {text, written_for}}}"]
    pairs = list(secret_values.items()) if isinstance(secret_values, dict) else [(None, v) for v in secret_values]
    secrets = [(n, v) for n, v in pairs if isinstance(v, str) and len(v) >= MIN_SECRET]
    problems = ["unknown top-level key %r" % str(k)[:40] for k in doc if k not in ("written", "entries")]
    if not (isinstance(doc.get("written"), str) and DATE.match(doc["written"])):
        problems.append("written must be a date, YYYY-MM-DD")
    for n, (ref, e) in enumerate(doc["entries"].items(), 1):
        if not (isinstance(ref, str) and REF.match(ref)) or "://" in ref:
            problems.append("entry %d: its key is not a resource ref (Kind/namespace/name)" % n); continue
        # Scanned part by part: the slashes of a ref would otherwise join it into one long run.
        # Shapes part by part (the slashes of a ref would otherwise join it into one long run);
        # stored values against the whole ref, so a value that spans a slash is still found.
        problems += ["entry %d: its key %s" % (n, f) for f in dict.fromkeys(
            [f for part in ref.split("/") for f in _findings(part, ())]
            # the shapes that do not depend on slashes, against the whole ref as well
            + [f for f in _findings(ref, ()) if "encoded" not in f]
            + _findings(ref, secrets)[len(_findings(ref, ())):])]
        if not (isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"].strip() and isinstance(e.get("written_for", ""), str)):
            problems.append("%s: needs a non-empty text and a written_for string" % ref); continue
        problems += ["%s: unknown key %r" % (ref, str(k)[:40]) for k in e if k not in ("text", "written_for")]
        if not HASH.match(e.get("written_for", "")):
            problems.append("%s: written_for must be empty or 16 hex characters" % ref)
        if len(e["text"]) > 1000:
            problems.append("%s: longer than 1000 characters" % ref)
        problems += ["%s: %s" % (ref, f) for f in _findings(e["text"], secrets)]
    return problems


def clean(doc):
    """Only the fields that check() validated, for publishing."""
    return {"written": doc["written"], "entries": {r: {"text": e["text"], "written_for": e.get("written_for", "")} for r, e in doc["entries"].items()}}


def _app(ref):
    parts = ref.split("/")
    return parts[2] if parts[0] == "Application" and len(parts) == 3 else None


def stale(doc, hashes):
    """Refs of application statements that were written against different parts than the
    application has now. These need rereading before they are stamped again."""
    return sorted(r for r, e in doc["entries"].items()
                  if _app(r) in hashes and e.get("written_for") and e["written_for"] != hashes[_app(r)])


def stamp(doc, hashes, today=None, refs=(), all_=False):
    """A copy with written_for set for application statements that have none yet. A statement
    that is already stamped is left alone, so a stale one stays visibly stale until someone has
    reread it: name it in `refs` (or pass all_) to stamp it again."""
    out = copy.deepcopy(doc)
    changed = False
    for ref, e in out["entries"].items():
        app = _app(ref)
        if app is None:
            e["written_for"] = ""
        elif all_ or ref in refs or not e.get("written_for"):
            new = hashes.get(app, "")
            changed = changed or new != e.get("written_for", "")
            e["written_for"] = new
    if changed or not out.get("written"):
        out["written"] = today or time.strftime("%Y-%m-%d", time.gmtime())
    return out


def _run(*cmd, stdin=None):
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("%s failed: %s" % (cmd[0], r.stderr.strip()[-300:]))
    return r.stdout


def doppler_values():
    """{name: value} of the stored secrets worth comparing; says how many were left out and why."""
    kept, skipped = comparable(json.loads(_run("doppler", "secrets", "download", "-p", "portfolio", "-c", "prd", "--no-file", "--format", "json")))
    print("comparing against %d stored secrets (not compared: %s)" % (len(kept), ", ".join("%d %s" % (n, w) for w, n in sorted(skipped.items())) or "none"))
    return kept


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
                           "data": {"purposes.json": json.dumps(clean(doc), indent=1, sort_keys=True)}})
    run("kubectl", "apply", "-f", "-", stdin=manifest)
    print("applied %d statements" % len(doc["entries"]))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("check", "stamp", "apply"))
    ap.add_argument("--file", required=True)
    ap.add_argument("--ref", action="append", help="stamp: also stamp this already-stamped statement again (after rereading it)")
    ap.add_argument("--all", action="store_true", help="stamp: stamp every application statement again")
    a = ap.parse_args()
    if a.command == "apply":
        return apply(a.file)
    doc = json.load(open(a.file))
    if a.command == "check":
        problems = check(doc, doppler_values())
        print("\n".join(problems) if problems else "ok: %d statements" % len(doc["entries"]))
        return 1 if problems else 0
    problems = check(doc, {})
    if problems:
        print("not stamped:\n  " + "\n  ".join(problems))
        return 1
    hashes = live_hashes()
    out = stamp(doc, hashes, refs=a.ref or (), all_=a.all)
    text = json.dumps(out, indent=1, sort_keys=True)
    with open(a.file, "w") as f:
        f.write(text)
    apps = [_app(r) for r in out["entries"] if _app(r)]
    print("stamped: %d application statements are current; applications without a statement: %s" % (
        sum(1 for r, e in out["entries"].items() if _app(r) in hashes and e["written_for"] == hashes[_app(r)]),
        ", ".join(sorted(set(hashes) - set(apps))) or "none"))
    still = stale(out, hashes)
    if still:
        print("stale, NOT stamped (the application's parts changed; reread, then stamp with --ref):\n  " + "\n  ".join(still))
    unknown = sorted(set(apps) - set(hashes))
    if unknown:
        print("statements for applications that do not exist: %s" % ", ".join(unknown))
    return 0


if __name__ == "__main__":
    sys.exit(main())
