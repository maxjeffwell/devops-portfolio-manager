#!/usr/bin/env python3
"""Start PMM Real-Time Analytics sessions for every MongoDB server that has none.

Percona Monitoring and Management creates a real-time agent (rta_mongodb_agent)
for a database server only once a Real-Time Analytics session has been started
for it. Sessions are state inside the PMM server, not part of the cluster's
configuration: the operator's `pmm:` block installs the client sidecar and
nothing more. After a PMM server is rebuilt from an empty volume, run this
again.

Safe to re-run: servers that already have a session are left alone.

Usage:
    scripts/pmm/start-realtime-sessions.py --dry-run   # list what would start
    scripts/pmm/start-realtime-sessions.py             # start them, then verify
    ... --url https://host:port [--cacert ca.pem]      # use an existing route to PMM

Needs kubectl access to the cluster. Without --url it opens its own
port-forward to the PMM service. The admin password is read from the Secret
pmm/pmm-secret into memory; it is never printed or passed on a command line.

TLS: PMM serves a self-signed certificate. It is accepted unverified only on
the script's own loopback port-forward. With --url the certificate IS
verified, because the admin password travels over that connection: pass
--cacert with PMM's certificate (or its CA) if the system trust store does not
know it. There is no option to skip verification for a remote address.
"""
import argparse
import base64
import json
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter

NAMESPACE, SERVICE, SECRET = "pmm", "monitoring-service", "pmm-secret"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def open_port_forward():
    port = free_port()
    proc = subprocess.Popen(
        ["kubectl", "-n", NAMESPACE, "port-forward", f"svc/{SERVICE}", f"{port}:443"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return proc, f"https://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.25)
    proc.terminate()
    sys.exit("could not open a port-forward to the PMM service")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="list what would be started, change nothing")
    ap.add_argument("--url", help="PMM base URL, certificate verified (default: open a port-forward)")
    ap.add_argument("--cacert", help="CA or certificate file to verify --url against")
    args = ap.parse_args()
    if args.cacert and not args.url:
        ap.error("--cacert only applies together with --url")
    if args.url and not args.url.startswith("https://"):
        ap.error("--url must be https:// (the admin password is sent over it)")

    secret = json.loads(subprocess.run(
        ["kubectl", "-n", NAMESPACE, "get", "secret", SECRET, "-o", "json"],
        capture_output=True, text=True, check=True).stdout)
    password = base64.b64decode(secret["data"]["PMM_ADMIN_PASSWORD"]).decode()
    auth = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()

    if args.url:
        # A caller-supplied address: verify the certificate and the host name.
        forward, base = None, args.url.rstrip("/")
        ctx = ssl.create_default_context(cafile=args.cacert)
    else:
        # Our own port-forward on 127.0.0.1: the hop already runs inside the
        # API server's TLS tunnel, and PMM's self-signed certificate cannot be
        # verified against a loopback address. Unverified here, and only here.
        forward, base = open_port_forward()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    def call(method, path, body=None):
        req = urllib.request.Request(
            base + path, method=method,
            headers={"Authorization": auth, "Content-Type": "application/json"},
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=30) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as err:
            return err.code, {"error": err.read().decode()[:300]}

    def sessions():
        code, out = call("GET", "/v1/realtimeanalytics/sessions")
        if code != 200:
            sys.exit(f"listing sessions failed: HTTP {code} {out}")
        return out.get("sessions", [])

    try:
        code, out = call("GET", "/v1/realtimeanalytics/services")
        if code != 200:
            sys.exit(f"listing services failed: HTTP {code} {out}")
        services = sorted(out.get("mongodb", []), key=lambda s: s["service_name"])
        running = {s["service_id"] for s in sessions()}
        todo = [s for s in services if s["service_id"] not in running]
        print(f"MongoDB servers PMM can watch in real time: {len(services)} | "
              f"sessions running: {len(running)} | to start: {len(todo)}")

        failed = 0
        for s in todo:
            if args.dry_run:
                print(f"  would start: {s['service_name']}")
                continue
            code, out = call("POST", "/v1/realtimeanalytics/sessions:start", {"service_id": s["service_id"]})
            print(f"  start {s['service_name']}: HTTP {code}" + ("" if code == 200 else f" {out}"))
            failed += code != 200
        if args.dry_run:
            return 0

        if todo:
            time.sleep(20)  # agents take a few seconds to report in
        print("\nsessions now:")
        for x in sorted(sessions(), key=lambda x: x["service_name"]):
            print(f"  {x['service_name']:56} {x.get('status')} every {x.get('collect_interval')}")
        code, out = call("GET", "/v1/inventory/agents")
        agents = out.get("rta_mongodb_agent", []) if code == 200 else []
        states = dict(Counter(a.get("status") for a in agents))
        print(f"real-time agents: {len(agents)} {states}")
        ok = failed == 0 and len(agents) == len(services) and set(states) <= {"AGENT_STATUS_RUNNING"}
        print("OK: every server has a running real-time agent" if ok else "NOT OK: see above")
        return 0 if ok else 1
    finally:
        if forward:
            forward.terminate()


if __name__ == "__main__":
    sys.exit(main())
