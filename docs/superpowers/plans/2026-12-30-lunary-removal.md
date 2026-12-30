# Lunary Removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove Lunary completely (senders, service, names, database, secrets, leftovers) while Phoenix keeps receiving everything it receives today.

**Architecture:** Four stages in one sitting, each closed by a check task that must pass before the next stage starts. Network rules that other things rely on are replaced before the Lunary-named policies go. The database drop is last and is the only irreversible step.

**Tech Stack:** k3s + Argo CD (auto-sync, prune), Helm (monitoring release `prometheus` in `monitoring`), Node.js (`shared-ai-gateway`, `node --test`), LiteLLM, Patroni/PgBouncer on three hosts, Doppler + External Secrets, Cloudflare DNS, Python hooks with pytest.

**Spec:** `docs/superpowers/specs/2026-12-30-lunary-removal-design.md`

## Global Constraints

- Three repositories, all on `main`, commit directly, no attribution lines: `~/GitHub_Projects/devops-portfolio-manager` (DPM), `~/GitHub_Projects/shared-ai-gateway` (GW), `~/GitHub_Projects/k3s-cluster-config` (KCC).
- No secret values in any file, commit, command line or output. Name the Doppler key or the Kubernetes Secret.
- **Ask the user at the moment** before each of: `kubectl delete namespace lunary`, deleting the two Cloudflare records, `DROP DATABASE` / `DROP ROLE`, deleting the three Doppler secrets. Approval of this plan is not approval of those moments.
- Monitoring chart changes are live only after `helm upgrade prometheus <chart> -n monitoring --reset-values` (see the monitoring notes in the repo's runbooks for the exact chart path and values files; always pass `-n monitoring`).
- Do not let the job straddle 02:00 UTC (Velero window).
- Patroni hosts: `sudo timeout 20 pg-ha-ctl list`, never bare `patronictl`.
- From the home LAN, check public DNS with the Cloudflare record list or DNS over HTTPS, never plain `dig`.
- Routing in the gateway must not change. The Groq-through-LiteLLM path stays.
- The shared redaction module must redact exactly what it redacts today.
- A failed stage check stops the job. Stages 1 and 2 are reverted with `git revert`; do not improvise past a failed check.

## Review Focus

1. **A gateway request with no `threadId` or no `userId`** must still produce valid LiteLLM metadata and a Phoenix trace (Task 2, test `metadata omits absent fields`).
2. **A gateway request that fails upstream** must return the same HTTP error as before and still close its Phoenix span as an error, now that `errorTrace` is gone (Task 2, test in `tracing.test.js` named in step 2).
3. **A semantic-cache hit** (no model call) must still be traced in Phoenix after the Lunary calls around it are removed (Task 5, check step 4).
4. **LiteLLM starting without `PYTHONPATH=/opt/lunary`**: nothing else may depend on that path, and the `arize_phoenix` callback must still load (Task 3, steps 3 and 4).
5. **A Secret key removed while a pod still references it**: `LUNARY_PUBLIC_KEY` must leave the pod specs (stage 1) before it leaves Secret `ai-gateway-credentials` (stage 2), or the next pod start fails (Task 6, step 1 guard).

---

## Stage 1: senders off

### Task 1: Replacement network policies (additive, changes nothing yet)

**Files:**
- Create: DPM `k8s/network-policies/allow-litellm-egress.yaml`
- Modify: DPM `k8s/network-policies/allow-litellm-to-phoenix.yaml` (header comment only)
- Modify: GW `k8s/deployment.yaml` (add one NetworkPolicy document next to `allow-gateway-to-lunary`)

**Interfaces:**
- Produces: NetworkPolicy `default/allow-litellm-egress` (podSelector `app: litellm`, Egress: UDP 53 to namespace `kube-system`; TCP 443 to any namespace selector, both copied verbatim from `allow-litellm-to-lunary.yaml`, without its port-3333 rule). NetworkPolicy `default/allow-gateway-dns` (podSelector `app: shared-ai-gateway`, Egress: UDP 53 and TCP 53 to `kube-system`, copied from `allow-gateway-to-lunary`).

- [ ] **Step 1:** Write both policies with the same labels as their originals and a header comment saying what they carry and why (date 2026-12-30). In `allow-litellm-to-phoenix.yaml` change "already covered by allow-litellm-to-lunary" to name `allow-litellm-egress`.
- [ ] **Step 2:** `kubectl apply --dry-run=server -f` each new document. Expected: `created (server dry run)`.
- [ ] **Step 3:** Commit and push both repos. Wait until Argo CD apps `network-policies` and `shared-ai-gateway` are `Synced Healthy`.
- [ ] **Step 4:** Verify: `kubectl -n default get networkpolicy allow-litellm-egress allow-gateway-dns` lists both. The old policies still exist.

### Task 2: Gateway stops calling Lunary

**Files:**
- Create: GW `litellmMetadata.js`, GW `litellmMetadata.test.js`
- Delete: GW `lunary.js`
- Modify: GW `server.js` (import block at lines 14-22; call sites near 2153-2217; Lunary-named options, comments and log lines; backend label `'groq (lunary)'`), GW `k8s/deployment.yaml` (env `LUNARY_API_URL`, `LUNARY_PUBLIC_KEY`; NetworkPolicy `allow-gateway-to-lunary`; image pin)

**Interfaces:**
- Produces: `litellmMetadata.js` exporting `generateRunId(): string` (same implementation as today) and `buildLiteLLMMetadata({ traceId, app, userId, threadId }): object` returning the same keys LiteLLM receives today, omitting keys whose value is absent. Option name `lunaryMetadata` becomes `llmMetadata` everywhere in `server.js`. Backend label becomes `'groq (litellm)'`.

- [ ] **Step 1: Failing tests** in `litellmMetadata.test.js` (`node --test`):
  - `metadata carries trace, app, user and thread`: for `{traceId:'t1', app:'a', userId:'u', threadId:'th'}` the result deep-equals what `lunary.js` `buildLiteLLMMetadata` returns for the same input today (copy the expected object from a run of the current function before deleting it).
  - `metadata omits absent fields`: for `{traceId:'t1', app:'a'}` the result has no key whose value is `undefined` or `null`.
  - `generateRunId returns a UUID`: matches `/^[0-9a-f-]{36}$/`.
- [ ] **Step 2:** In `tracing.test.js` add `chat span is closed as an error when the handler throws` if no existing test already asserts it (check first; the Phoenix span must carry error status). Run `npm test`. Expected: the new metadata tests FAIL (module missing).
- [ ] **Step 3:** Create `litellmMetadata.js`; in `server.js` import from it, delete the imports and calls of `startTrace`, `endTrace`, `errorTrace`, `trackChatMessage`, `isLunaryConfigured`, rename `lunaryMetadata` to `llmMetadata`, change the label, and reword Lunary comments and log lines to say "observability" or "Phoenix". Delete `lunary.js`. No change to which backend is chosen when.
- [ ] **Step 4:** `npm test`. Expected: all pass. `grep -rni lunary --include=*.js . --exclude-dir=node_modules` returns nothing.
- [ ] **Step 5:** Commit and push the code. Wait for workflow `docker-build.yml` to finish green and note the image tag (the commit SHA).
- [ ] **Step 6:** In `k8s/deployment.yaml` remove the two `LUNARY_*` env entries and the whole `allow-gateway-to-lunary` NetworkPolicy document, reword the "beside Lunary" comment, and set the image pin to the new SHA. Commit, push, wait for `shared-ai-gateway` `Synced Healthy` and the rollout to complete.

### Task 3: LiteLLM stops calling Lunary

**Files:**
- Modify: GW `k8s/litellm.yaml` (callbacks at lines 56-59; init container `install-lunary` at 162-167; env `PYTHONPATH` at 195-196, `LUNARY_PUBLIC_KEY` and `LUNARY_API_URL` at 202-208; volume mount and volume `lunary-pkg` at 249-250 and 273; comment at 131)

- [ ] **Step 1:** Set `success_callback: ["arize_phoenix"]` and `failure_callback: ["arize_phoenix"]`; replace the two-line comment above them with one line dated 2026-12-30. Remove the init container, the volume, its mount, the `PYTHONPATH` entry and both `LUNARY_*` env entries. Reword the comment at line 131 if it still names `lunary-backend`.
- [ ] **Step 2:** `kubectl apply --dry-run=server -f k8s/litellm.yaml`. Expected: `configured (server dry run)`, no error.
- [ ] **Step 3:** Commit, push, wait for `Synced Healthy` and the LiteLLM rollout. Expected: pods Ready, no init container.
- [ ] **Step 4:** `kubectl -n default logs deploy/litellm --since=5m | grep -iE 'lunary|ModuleNotFound|callback'`. Expected: no Lunary line, no import error.

### Task 4: Chat export hook unregistered

**Files:**
- Modify: `~/.claude/settings.json` (backup `settings.json.bak-20261230-lunary` first)

- [ ] **Step 1:** Remove the `lunary-export.py` entries under `hooks.Stop` and `hooks.SessionEnd`; keep the `phoenix-export.py` entries. Validate the file parses as JSON.
- [ ] **Step 2:** Verify: exactly two hook commands mention `phoenix-export.py`, none mentions `lunary`.

### Task 5: Stage 1 check (gate)

- [ ] **Step 1:** In the gateway pod and the LiteLLM pod, resolve `phoenix.phoenix.svc.cluster.local`. Expected: an address in both.
- [ ] **Step 2:** One request to model `groq-llama` through LiteLLM (key from Secret, never printed). Expected: HTTP 200 with content.
- [ ] **Step 3:** One chat request through the gateway. Expected: HTTP 200; in Phoenix project `litellm` a new trace with the gateway's AGENT span and LiteLLM's spans nested under it.
- [ ] **Step 4:** Repeat the same gateway request so it is served from the semantic cache. Expected: a Phoenix trace for the cached answer too.
- [ ] **Step 5:** After the next finished chat turn, `~/.local/state/claude-phoenix/export.log` shows a successful export and the turn is in Phoenix project `claude-code`.
- [ ] **Step 6:** On the Patroni leader, `select max(created_at) from run` in database `lunary`, twice, ten minutes apart with normal use in between. Expected: unchanged.
- [ ] **Step 7:** Gateway and LiteLLM logs for the last 15 minutes contain no callback, export or DNS error. **Stop here if any step failed.**

---

## Stage 2: service and names removed

### Task 6: Lunary removed from git and from monitoring

**Files (DPM):**
- Delete: `gitops/applications/lunary.yaml`, `helm-charts/lunary/` (whole directory), `.github/workflows/build-and-deploy-lunary.yml`, `k8s/network-policies/allow-litellm-to-lunary.yaml`, `k8s/network-policies/lunary-allow-lunary-backend-egress.yaml`, `k8s/platform-external-secrets/lunary-secrets-external-secret.yaml`, `k8s/platform-external-secrets/pg-ha-ca-lunary-external-secret.yaml`
- Modify: `k8s/platform-external-secrets/ai-gateway-external-secret.yaml` (remove the `LUNARY_PUBLIC_KEY` data entry at lines 25-26 and its mention in the header comment), `helm-charts/monitoring/templates/blackbox-probes.yaml` (remove lines 135-136 and the comment at line 44)

- [ ] **Step 1 (guard):** `kubectl -n default get deploy litellm shared-ai-gateway -o yaml | grep -c LUNARY`. Expected: `0`. If not, stage 1 is not complete: stop.
- [ ] **Step 2:** Make the deletions and edits. If an app-of-apps or kustomization lists any deleted file, remove the entry (search the repo for each deleted file name).
- [ ] **Step 3:** `helm template` the monitoring chart with `-n monitoring` and confirm the rendered `http-ops-auth` probe has no Lunary target and the namespace is `monitoring`.
- [ ] **Step 4:** Commit, push. Wait until Argo CD no longer lists app `lunary` and `kubectl -n lunary get all,ingress,secret,networkpolicy,externalsecret,certificate` returns nothing but service-account defaults.
- [ ] **Step 5:** Roll the monitoring release with `--reset-values`. Verify `kubectl -n monitoring get probe http-ops-auth-probe -o yaml | grep -c lunary` is `0`.
- [ ] **Step 6:** Verify LiteLLM again after the prune of `allow-litellm-to-lunary`: repeat Task 5 steps 1 and 2. Expected: both pass.

### Task 7: Namespace and names

- [ ] **Step 1:** Ask the user, then `kubectl delete namespace lunary`. Expected: gone within a minute.
- [ ] **Step 2:** Before touching local records, confirm nothing still resolves the names: no probe target (Task 6), no pod env or ConfigMap containing `lunary.el-jefe.me` or `lunary-api.el-jefe.me` (`kubectl get deploy,sts,cm -A -o yaml | grep -c 'lunary'`, expected `0` apart from Phoenix comments), and Traefik's access log shows no request for either host in the last 30 minutes.
- [ ] **Step 3:** Ask the user, then delete the two Cloudflare CNAME records `lunary` and `lunary-api` in zone `el-jefe.me`. Verify with DNS over HTTPS: status 3 for both.
- [ ] **Step 4:** BE88U: back up and edit `/jffs/configs/dnsmasq.conf.add` (remove the comment and the two `local=` lines for the Lunary names, lines 62-64) and the two entries in `/jffs/configs/hosts.homearpa`; restart dnsmasq the way that file's other edits were applied. AX86U: remove the same two names from `/opt/share/unbound/configs/unbound.conf.add` and from the running unbound. Leave every Phoenix line untouched.
- [ ] **Step 5:** headscale on debian-marmoset: back up `/etc/headscale/extra-records.json`, remove the two Lunary entries (near lines 28 and 33), keep valid JSON, and let headscale pick the file up as it did on 2026-12-26.
- [ ] **Step 6:** Verify: both names fail to resolve at 192.168.50.1, 192.168.50.103 and 100.100.100.100; `phoenix.el-jefe.me` still resolves at all three as before.

### Task 8: Stage 2 check (gate)

- [ ] **Step 1:** `kubectl get all,ingress,networkpolicy,externalsecret,certificate -A | grep -i lunary`. Expected: nothing.
- [ ] **Step 2:** `kubectl -n default get secret ai-gateway-credentials -o json | jq '.data | keys'` has no `LUNARY_PUBLIC_KEY`; gateway and LiteLLM pods are Ready.
- [ ] **Step 3:** External Secrets: no ExternalSecret in a failed state. Argo CD: every app touched is `Synced Healthy`.
- [ ] **Step 4:** Alertmanager: no alert that started after Task 6 and names Lunary, a probe, External Secrets or LiteLLM. Phoenix health probe still succeeding. **Stop here if any step failed.**

---

## Stage 3: database and secrets (irreversible)

### Task 9: Database, PgBouncer, Doppler

**Files (KCC):**
- Modify: `nodes/common/patroni/pgbouncer.ini.tmpl` (remove the Lunary comment and line 24), `nodes/common/patroni/pgbouncer-role.sh` (remove `lunary` from both lists, lines 56 and 59), `nodes/common/patroni/tests/test_render.sh` (lines 79 and 83), `tests/test_scripts.sh` (line 262: "eight" becomes "seven"), `tests/verify_host.sh` (line 140: "nine" becomes "eight")

- [ ] **Step 1:** Ask the user. State that this is the irreversible step.
- [ ] **Step 2:** On the Patroni leader: `select count(*) from pg_stat_activity where datname='lunary'`. Expected: `0`. Then `DROP DATABASE lunary;` and `DROP ROLE lunary;` (if the role owns nothing else; check with `\du` and reassign nothing).
- [ ] **Step 3:** Update the tests in KCC first, run `tests/test_render.sh` and `tests/test_scripts.sh`. Expected: FAIL on the counts. Edit the template and `pgbouncer-role.sh`. Run again. Expected: PASS.
- [ ] **Step 4:** Apply to elitedesk, m720q and m920s using the repository's own deploy path for the Patroni files (`deploy.sh` / `install.sh`), replicas first and the leader last; PgBouncer is **reloaded**, not restarted. Run `tests/verify_host.sh` on each. Expected: PASS, eight entries.
- [ ] **Step 5:** Commit and push KCC.
- [ ] **Step 6:** Ask the user, then delete Doppler secrets `LUNARY_DATABASE_URL`, `LUNARY_JWT_SECRET`, `LUNARY_PUBLIC_KEY` (project `portfolio`, config `prd`). Verify by name listing only.
- [ ] **Step 7 (gate):** `pg-ha-ctl list` shows one Leader and two streaming members; `psql -l` has no `lunary`; a client of another pooled database (for example LiteLLM) still connects through PgBouncer on each host; no ExternalSecret error within five minutes.

---

## Stage 4: tidy up

### Task 10: Leftovers

**Files:**
- Delete: `~/.claude/hooks/lunary-export.py`, `~/.claude/hooks/lunary-export.py.bak-20261226-redact-move`, `~/.config/claude-lunary/`, `~/.local/state/claude-lunary/`; DPM `scripts/phoenix-lunary-compare.py`, `scripts/test_phoenix_lunary_compare.py`, `docs/runbooks/phoenix-parity-check.md`
- Modify: `~/.claude/hooks/claude_export_redact.py` (docstring lines 1-3; `SECRET_CACHE` file name at line 31 becomes `claude-export-secrets.json`), `~/.claude/hooks/tests/conftest.py` (lines 26 and 67 follow the rename; remove `run_lunary_hook` at lines 63-70 and any test that calls it), docstrings in `phoenix-export.py` and `phoenix_export/spans.py` that name Lunary; DPM `k8s/phoenix/phoenix.yaml`, `gitops/applications/phoenix.yaml`, `helm-charts/monitoring/templates/phoenix-alerts.yaml`, `k8s/network-policies/allow-litellm-to-phoenix.yaml`, `k8s/platform-external-secrets/litellm-external-secret.yaml` (comments only); KCC `docs/runbooks/pg-ha.md` (table row at 192, lines 197 and 216-221), `docs/runbooks/pg-ha-point-in-time-recovery.md` (line 51), `cluster-index/purposes.json`, `cluster-index/questions.json`

- [ ] **Step 1:** Run the hook suite before any change: `~/.local/share/claude-phoenix/venv/bin/pytest ~/.claude/hooks/tests -q`. Record the pass count.
- [ ] **Step 2:** Rename the cache file in module and `conftest.py` together; remove the Lunary hook helper and the tests that only exercise the Lunary hook; fix docstrings. Run the suite. Expected: every remaining test passes, and every redaction test that passed in step 1 still passes.
- [ ] **Step 3:** Delete the hook files and the two `claude-lunary` directories. Remove the stale cache file `$XDG_RUNTIME_DIR/claude-lunary-secrets.json`.
- [ ] **Step 4:** Delete the three parity files; fix the comments listed above; remove Lunary from the two pg-ha runbooks and from the cluster-index files, then remove its entry from the cluster index (`forget`).
- [ ] **Step 5:** Commit and push DPM and KCC.

### Task 11: Final check and notes

- [ ] **Step 1:** `grep -rIil lunary` in DPM, GW and KCC (excluding `.git`, `node_modules`) lists only files under `docs/` that are historical specs and plans. `grep -rIil lunary ~/.claude/hooks` lists nothing.
- [ ] **Step 2:** Repeat Task 5 steps 3 and 5 once more. Expected: both pass.
- [ ] **Step 3:** After the next nightly `pg-ha-dump` run, confirm there is no `lunary` dump file in the newest run directory.
- [ ] **Step 4:** Update the memory notes: Lunary removed (date, commits), the backup ageing-out dates from the spec's table, and the two Phoenix alert gaps still open.
