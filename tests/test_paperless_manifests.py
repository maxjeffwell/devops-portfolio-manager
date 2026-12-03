"""Checks on k8s/paperless (Paperless-ngx, scanservjs, Stirling-PDF, Tika, Gotenberg, Redis).

Design: k3s-cluster-config docs/superpowers/specs/2026-12-03-paperless-stack-design.md.
Run:  python3 tests/test_paperless_manifests.py     (also collected by pytest)
The stack is LAN/Tailscale-only, keeps document text away from hosted models, and shares one
Mayastor SATA volume between two containers; these checks pin those properties.
"""
import glob, os, re, sys, yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")
SERVERS = {"m920s", "elitedesk", "m720q"}
FIXED = {"paperless": ("10.43.80.110", 8000), "scanservjs": ("10.43.80.111", 8080), "stirling-pdf": ("10.43.80.112", 8080)}


def docs():
    out = []
    for f in sorted(glob.glob(os.path.join(ROOT, "k8s/paperless/*.yaml"))):
        out += [d for d in yaml.safe_load_all(open(f)) if d]
    return out


def kind(k):
    return [d for d in docs() if d["kind"] == k]


def named(k, n):
    m = [d for d in kind(k) if d["metadata"]["name"] == n]
    assert len(m) == 1, f"expected exactly one {k}/{n}, found {len(m)}"
    return m[0]


def pod(dep):
    return named("Deployment", dep)["spec"]["template"]["spec"]


def containers(dep):
    return {c["name"]: c for c in pod(dep)["containers"]}


def env(c):
    return {e["name"]: e.get("value") for e in c.get("env", [])}


def test_files_exist():
    assert len(docs()) > 10


def test_nothing_faces_outward():
    for d in docs():
        assert d["kind"] not in ("Ingress", "IngressRoute", "IngressRouteTCP", "Gateway", "HTTPRoute"), d["kind"]
    for s in kind("Service"):
        assert s["spec"].get("type", "ClusterIP") == "ClusterIP", s["metadata"]["name"]
        assert all("nodePort" not in p for p in s["spec"]["ports"])
    for dep in kind("Deployment"):
        sp = dep["spec"]["template"]["spec"]
        assert not sp.get("hostNetwork")
        for c in sp["containers"] + sp.get("initContainers", []):
            assert not (c.get("securityContext") or {}).get("privileged")
            assert all("hostPort" not in p for p in c.get("ports", []))


def test_fixed_service_addresses():
    for name, (ip, port) in FIXED.items():
        s = named("Service", name)["spec"]
        assert s["clusterIP"] == ip and s["ports"][0]["port"] == port, name
    assert named("Service", "scanservjs")["spec"]["selector"] == named("Service", "paperless")["spec"]["selector"]


def test_documents_volume():
    p = named("PersistentVolumeClaim", "paperless-documents")["spec"]
    assert p["storageClassName"] == "mayastor-2-sata"
    assert p["resources"]["requests"]["storage"] == "20Gi"
    assert p["accessModes"] == ["ReadWriteOnce"]


def test_paperless_pod_shares_the_volume():
    d = named("Deployment", "paperless")
    assert d["spec"]["strategy"]["type"] == "Recreate" and d["spec"]["replicas"] == 1
    cs = containers("paperless")
    assert set(cs) == {"paperless", "scanservjs"}
    vol = [v["name"] for v in pod("paperless")["volumes"] if v.get("persistentVolumeClaim", {}).get("claimName") == "paperless-documents"]
    assert len(vol) == 1
    sub = lambda c: {m.get("subPath"): m["mountPath"] for m in cs[c]["volumeMounts"] if m["name"] == vol[0]}
    assert sub("paperless") == {"media": "/usr/src/paperless/media", "data": "/usr/src/paperless/data",
                                "consume": "/usr/src/paperless/consume", "export": "/usr/src/paperless/export"}
    assert list(sub("scanservjs")) == ["consume"]
    sc = pod("paperless")["securityContext"]
    assert sc["runAsUser"] == sc["runAsGroup"] == sc["fsGroup"] == 1000
    for c in cs.values():
        assert "runAsUser" not in (c.get("securityContext") or {}), "both containers use the pod's user"


def test_scanservjs_data_folders_are_prepared():
    # The scratch volume hides the folders the image ships in /var/lib/scanservjs; without
    # preview/ (and its default.jpg), temp/ and thumbnail/ every scan ends in "unable to open image".
    init = {c["name"]: c for c in pod("paperless").get("initContainers", [])}["scanservjs-data"]
    main = containers("paperless")["scanservjs"]
    assert init["image"] == main["image"]
    script = " ".join(init["command"])
    for need in ("preview", "default.jpg", "temp", "thumbnail"):
        assert need in script, need
    work = [m["name"] for m in main["volumeMounts"] if m["mountPath"] == "/var/lib/scanservjs"]
    assert work and any(m["name"] == work[0] and m["mountPath"] != "/var/lib/scanservjs" for m in init["volumeMounts"])


def test_scanner_only_offers_single_file_pdf():
    # Final review C1: any non-PDF format turns a multi-page scan into a .zip, which Paperless
    # ignores without a word; the scan then sits in the consume folder for ever.
    cm = named("ConfigMap", "scanservjs-sane")["data"]["config.local.js"]
    assert "afterConfig" in cm and "config.pipelines" in cm and "filter" in cm
    assert "/^PDF \\(/" in cm, "keep only pipelines whose description starts with 'PDF ('"
    assert "high-quality" in cm, "PDF from high-quality JPG is listed first, so it is the default"
    m = [v for v in containers("paperless")["scanservjs"]["volumeMounts"] if v["mountPath"] == "/etc/scanservjs/config.local.js"]
    assert len(m) == 1 and m[0]["subPath"] == "config.local.js" and m[0]["name"] == "scanservjs-sane"


def test_documents_survive_deleting_the_argocd_application():
    # Final review I1: the Application has a deletion finalizer and its parent prunes, so removing
    # or renaming the Application file would delete the claim and the namespace.
    for d in (named("PersistentVolumeClaim", "paperless-documents"), named("Namespace", "paperless")):
        opts = d["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        assert "Delete=false" in opts and "Prune=false" in opts, d["kind"]


def test_stirling_login_is_on_with_a_seeded_admin():
    # Owner decision 2026-12-03: login on. Its user store is scratch space, so every start must
    # seed the admin from Doppler; otherwise each restart falls back to the well-known default.
    c = containers("stirling-pdf")["stirling-pdf"]; e = env(c)
    assert e["SECURITY_ENABLELOGIN"] == "true" and e["DISABLE_ADDITIONAL_FEATURES"] == "false"
    assert "DOCKER_ENABLE_SECURITY" not in e
    assert e["SECURITY_INITIALLOGIN_USERNAME"] == "admin"
    pw = [x for x in c["env"] if x["name"] == "SECURITY_INITIALLOGIN_PASSWORD"][0]
    assert "value" not in pw and pw["valueFrom"]["secretKeyRef"] == {"name": "stirling-pdf-secrets", "key": "admin-password"}
    es = named("ExternalSecret", "stirling-pdf-secrets")["spec"]
    assert [d["remoteRef"]["key"] for d in es["data"]] == ["STIRLING_ADMIN_PASSWORD"]


def test_stirling_accounts_persist():
    # Owner decision 2026-12-03: Stirling-PDF's accounts and settings (/configs) on a small volume.
    p = named("PersistentVolumeClaim", "stirling-pdf-config")
    assert p["spec"]["storageClassName"] == "mayastor-2-sata" and p["spec"]["resources"]["requests"]["storage"] == "1Gi"
    assert p["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert "Delete=false" in p["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    d = named("Deployment", "stirling-pdf")
    assert d["spec"]["strategy"]["type"] == "Recreate", "RWO volume: old pod must go first"
    vols = {v["name"]: v for v in pod("stirling-pdf")["volumes"]}
    m = [x for x in containers("stirling-pdf")["stirling-pdf"]["volumeMounts"] if x["mountPath"] == "/configs"]
    assert len(m) == 1 and vols[m[0]["name"]]["persistentVolumeClaim"]["claimName"] == "stirling-pdf-config"


def test_stirling_mcp_server_is_on_with_api_keys():
    # Owner decision 2026-12-03: Stirling-PDF's own MCP server, per-user API key, no cloud.
    e = env(containers("stirling-pdf")["stirling-pdf"])
    assert e["MCP_ENABLED"] == "true" and e["MCP_AUTH_MODE"] == "apikey"
    assert e["SECURITY_ENABLELOGIN"] == "true", "API keys belong to accounts: login must stay on"
    assert "AIENGINE_ENABLED" not in e or e["AIENGINE_ENABLED"] == "false"


def test_stirling_keeps_no_files():
    # Owner decision 2026-12-03: Paperless is in charge of storage. Stirling-PDF's server-side file
    # library sits on the container filesystem and would lose its files at every restart: off.
    assert env(containers("stirling-pdf")["stirling-pdf"])["STORAGE_ENABLED"] == "false"


def test_images_pinned_and_resources():
    for dep in kind("Deployment"):
        sp = dep["spec"]["template"]["spec"]
        for c in sp["containers"] + sp.get("initContainers", []):
            assert re.fullmatch(r"[a-z0-9./_-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", c["image"]), c["image"]
            lim = (c.get("resources") or {}).get("limits") or {}
            assert "cpu" not in lim, f"{c['name']}: no CPU limit"
            assert "memory" in lim, f"{c['name']}: memory limit required"
    mem = containers("paperless")["paperless"]["resources"]["limits"]["memory"]
    assert mem.endswith("Gi") and int(mem[:-2]) >= 2


def test_placement():
    for dep in kind("Deployment"):
        na = dep["spec"]["template"]["spec"]["affinity"]["nodeAffinity"]
        req = na["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
        allowed = set()
        for t in req:
            for e in t["matchExpressions"]:
                assert e["key"] == "kubernetes.io/hostname" and e["operator"] == "In"
                allowed |= set(e["values"])
        assert allowed and allowed <= SERVERS, f"{dep['metadata']['name']}: {allowed}"
        pref = na["preferredDuringSchedulingIgnoredDuringExecution"]
        assert any("m920s" in e["values"] for p in pref for e in p["preference"]["matchExpressions"])


def test_paperless_settings():
    e = env(containers("paperless")["paperless"])
    want = {
        "PAPERLESS_DBENGINE": "postgresql", "PAPERLESS_DBHOST": "pg-ha.home.arpa", "PAPERLESS_DBPORT": "5000",
        "PAPERLESS_DBNAME": "paperless", "PAPERLESS_DBUSER": "paperless",
        # v3: the separate DBSSL* variables are deprecated and will be removed
        "PAPERLESS_DB_OPTIONS": "sslmode=verify-full,sslrootcert=/etc/pg-ha/ca.crt",
        "PAPERLESS_URL": "http://paperless.home.arpa:8010",
        "PAPERLESS_TIKA_ENABLED": "1", "PAPERLESS_TIKA_ENDPOINT": "http://tika:9998",
        "PAPERLESS_TIKA_GOTENBERG_ENDPOINT": "http://gotenberg:3000",
        "PAPERLESS_AI_ENABLED": "true", "PAPERLESS_AI_LLM_ALLOW_INTERNAL_ENDPOINTS": "true",
        "PAPERLESS_AI_LLM_EMBEDDING_BACKEND": "openai-like",
        "PAPERLESS_AI_LLM_EMBEDDING_ENDPOINT": "http://ovms-embeddings.ovms.svc.cluster.local:8000/v3",
        "PAPERLESS_AI_LLM_EMBEDDING_MODEL": "qwen3-embedding-0.6b",
        "PAPERLESS_AI_LLM_BACKEND": "openai-like",
        "PAPERLESS_AI_LLM_ENDPOINT": "http://litellm.default.svc.cluster.local:4000/v1",
        "PAPERLESS_AI_LLM_MODEL": "local-llama",
    }
    for k, v in want.items():
        assert e.get(k) == v, f"{k}: {e.get(k)!r} != {v!r}"
    assert "PAPERLESS_DBSSLMODE" not in e and "PAPERLESS_DBSSLROOTCERT" not in e
    assert "192.168.50.60" in e["PAPERLESS_ALLOWED_HOSTS"] and "paperless.home.arpa" in e["PAPERLESS_ALLOWED_HOSTS"]
    assert "http://192.168.50.60:8010" in e["PAPERLESS_CSRF_TRUSTED_ORIGINS"]
    assert "http://paperless.home.arpa:8010" in e["PAPERLESS_CSRF_TRUSTED_ORIGINS"]


def test_no_hosted_model_and_no_secret_values():
    text = "".join(open(f).read() for f in glob.glob(os.path.join(ROOT, "k8s/paperless/*.yaml")))
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    for bad in ("groq", "anthropic", "openai.com", "huggingface", "hf.co", "api.openai"):
        assert bad not in code.lower(), bad
    secret_env = {"PAPERLESS_DBPASS", "PAPERLESS_SECRET_KEY", "PAPERLESS_ADMIN_USER", "PAPERLESS_ADMIN_PASSWORD", "PAPERLESS_AI_LLM_API_KEY"}
    c = containers("paperless")["paperless"]
    for e in c["env"]:
        if e["name"] in secret_env:
            assert "value" not in e and e["valueFrom"]["secretKeyRef"]["name"] == "paperless-secrets", e["name"]
    assert secret_env <= {e["name"] for e in c["env"]}
    assert not kind("Secret"), "secrets come from ExternalSecrets only"


def test_redis_needs_a_password_only_paperless_holds():
    # scanservjs shares the Paperless pod, so a network policy cannot keep it away from Redis.
    cs = containers("paperless")
    r = [e for e in cs["paperless"]["env"] if e["name"] == "PAPERLESS_REDIS"][0]
    assert "value" not in r and r["valueFrom"]["secretKeyRef"] == {"name": "paperless-redis", "key": "url"}
    assert not cs["scanservjs"].get("env") and not cs["scanservjs"].get("envFrom"), "scanservjs gets no secrets"
    rc = containers("redis")["redis"]
    pw = [e for e in rc["env"] if e["name"] == "REDIS_PASSWORD"][0]
    assert pw["valueFrom"]["secretKeyRef"] == {"name": "paperless-redis", "key": "password"}
    start = " ".join(rc.get("command", []) + rc.get("args", []))
    assert "requirepass" in start and "redis-server -" in start, "password reaches redis as config on stdin"
    assert "--requirepass" not in start, "never on the command line"
    es = named("ExternalSecret", "paperless-redis")["spec"]
    assert [d["remoteRef"]["key"] for d in es["data"]] == ["PAPERLESS_REDIS_PASSWORD"]
    assert set(es["target"]["template"]["data"]) == {"password", "url"}
    assert es["target"]["template"]["data"]["url"].startswith("redis://:{{") and es["target"]["template"]["data"]["url"].endswith("@redis:6379")
    probe = rc["readinessProbe"]
    assert "exec" in probe, "readiness must prove the password is enforced path works (authenticated ping)"


def test_external_secrets():
    es = named("ExternalSecret", "paperless-secrets")["spec"]
    assert es["secretStoreRef"] == {"name": "doppler-secret-store", "kind": "ClusterSecretStore"}
    assert sorted(d["remoteRef"]["key"] for d in es["data"]) == sorted(
        ["PAPERLESS_DB_PASSWORD", "PAPERLESS_SECRET_KEY", "PAPERLESS_ADMIN_USER", "PAPERLESS_ADMIN_PASSWORD", "PAPERLESS_LITELLM_KEY"])
    ca = named("ExternalSecret", "pg-ha-ca")["spec"]
    assert [d["remoteRef"]["key"] for d in ca["data"]] == ["PG_HA_TLS_CA_CRT"]
    for f in glob.glob(os.path.join(ROOT, "k8s/paperless/*.yaml")):
        b = os.path.basename(f)
        assert "secret" not in b or b.endswith("-externalsecret.yaml"), f"{b} would be dropped by .gitignore"


def _egress(name):
    return named("NetworkPolicy", name)["spec"].get("egress", [])


def test_network_policies():
    dd = named("NetworkPolicy", "default-deny-all")["spec"]
    assert dd["podSelector"] == {} and set(dd["policyTypes"]) == {"Ingress", "Egress"} and not dd.get("ingress") and not dd.get("egress")
    def targets(name):
        t = set()
        for r in _egress(name):
            ports = tuple(sorted(p["port"] for p in r.get("ports", [])))
            for to in r.get("to", [{}]):
                if "ipBlock" in to:
                    t.add((to["ipBlock"]["cidr"], ports))
                else:
                    ns = (to.get("namespaceSelector") or {}).get("matchLabels", {}).get("kubernetes.io/metadata.name", "paperless")
                    app = (to.get("podSelector") or {}).get("matchLabels", {}).get("app", "*")
                    t.add((f"{ns}/{app}", ports))
        return t
    assert targets("paperless-egress") == {
        ("192.168.50.60/32", (5000,)), ("192.168.50.102/32", (80,)),
        ("paperless/redis", (6379,)), ("paperless/tika", (9998,)), ("paperless/gotenberg", (3000,)),
        ("ovms/*", (8000,)), ("default/litellm", (4000,))}
    # everything else in the namespace reaches DNS only
    eg = [n["metadata"]["name"] for n in kind("NetworkPolicy") if "Egress" in n["spec"].get("policyTypes", []) and n["spec"].get("egress")]
    assert sorted(eg) == ["allow-dns", "paperless-egress"]
    ing = named("NetworkPolicy", "allow-web-from-servers")["spec"]
    cidrs = {f["ipBlock"]["cidr"] for r in ing["ingress"] for f in r["from"]}
    assert cidrs == {f"10.42.{n}.{h}/32" for n in (2, 4, 5) for h in (0, 1)}, cidrs
    assert {p["port"] for r in ing["ingress"] for p in r["ports"]} == {8000, 8080}


def test_backups():
    sched = yaml.safe_load(open(os.path.join(ROOT, "k8s/backups/velero-daily-nas-local-schedule.yaml")))
    assert "paperless" in sched["spec"]["template"]["includedNamespaces"]
    for d in docs():
        meta = dict(d["metadata"].get("labels") or {}); meta.update(d["metadata"].get("annotations") or {})
        tmpl = (d.get("spec", {}).get("template", {}).get("metadata", {}) or {})
        meta.update(tmpl.get("labels") or {}); meta.update(tmpl.get("annotations") or {})
        assert not any("velero.io/exclude" in k or "backup.velero.io/backup-volumes-excludes" in k for k in meta), d["metadata"]["name"]


def test_cross_namespace_allowance_for_litellm():
    p = yaml.safe_load(open(os.path.join(ROOT, "k8s/network-policies/allow-paperless-to-litellm.yaml")))
    assert p["metadata"]["namespace"] == "default" and p["spec"]["podSelector"]["matchLabels"] == {"app": "litellm"}
    f = p["spec"]["ingress"][0]["from"][0]
    assert f["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "paperless"}
    assert f["podSelector"]["matchLabels"] == {"app": "paperless"}
    assert [x["port"] for x in p["spec"]["ingress"][0]["ports"]] == [4000]


if __name__ == "__main__":
    fails = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f(); print("ok   -", n)
            except Exception as e:  # noqa: BLE001
                fails += 1; print("FAIL -", n, "::", type(e).__name__, str(e)[:160])
    sys.exit(1 if fails else 0)
