# Lunary removal (design)

Date: 2026-12-30. Follows `2026-12-26-phoenix-parity-design.md` (job 1 of 3). This is job 2.

## Intent

Arize Phoenix replaced Lunary as the record of LLM activity on 2026-12-26. Since
2026-12-26T16:20 UTC every sender has written to both. The parity gate is met:

- 4.3 days of overlap; `scripts/phoenix-lunary-compare.py --since 2026-12-26T16:20` on
  2026-12-30 reported 0 records in Lunary missing from Phoenix and 0 the other way.
- The user logged in to Phoenix on 2026-12-30 and gave the word to remove Lunary.

Lunary is now a second copy that costs two pods, a database, three secrets, two public
DNS names and a build pipeline, and it holds chat rows (2026-12-18 to 2026-12-26) that an
earlier export hook may have stored without redacting some secrets. Removing it ends all
of that.

## Goals

1. Nothing sends to Lunary: not the Claude Code export hook, not the AI gateway, not LiteLLM.
2. Lunary no longer runs and is no longer reachable or resolvable by name.
3. Lunary's database, role, secrets and configuration entries are gone.
4. Phoenix keeps receiving everything it receives today, unchanged.
5. The repositories no longer describe Lunary as something that exists.

## Non-goals

- The history that exists only in Lunary (12,570 runs, 2026-11-30 onwards; Phoenix starts
  at 2026-12-26T16:20 UTC) is **dropped**. No dump, no backfill. User decision 2026-12-30.
- The Lunary fork in `~/GitHub_Projects/lunary`, its GitHub repository and its published
  container images are left as they are.
- The two alert gaps recorded in the parity work stay open: no alert when LiteLLM's
  Phoenix callback alone fails, and none when the chat export hook cannot start. After this
  job there is no second copy to reveal a silent gap; closing them is a separate job.
- No new Phoenix features (prompt management, agent improvement): that is job 3.
- Historical design and plan documents that mention Lunary are not rewritten.

## Anti-goals

- A window in which LiteLLM or the gateway keeps calling a Lunary that is gone (failed
  callbacks on every request).
- Any change in how the gateway routes requests. In particular the "Groq through LiteLLM"
  path exists so those calls are observed; it must keep working, now for Phoenix.
- Losing or altering anything in Phoenix, or changing WHAT the shared redaction module
  redacts (the Phoenix hook depends on it).
- Removing a network rule that something other than Lunary relies on (see the two
  policies under Inventory).
- Dropping the database before the user confirms at that moment.

## Constraints

- GitOps: cluster changes go through git (`devops-portfolio-manager`, `shared-ai-gateway`,
  `k3s-cluster-config`), committed to `main`, no attribution lines.
- No secret values in any document, commit, command line or chat output. Name the Doppler
  key or the Kubernetes Secret.
- `kubectl delete`, dropping a database, deleting Doppler secrets and deleting DNS records
  are each confirmed with the user when reached; this document approves the plan, not
  those moments.
- Monitoring chart changes are not live until `helm upgrade --reset-values` of the
  monitoring release.
- Do not restart pods that have volumes during the Velero window (02:00 UTC). None of the
  pods this job restarts has a volume, but the job should not straddle the window.
- Never run bare `patronictl` on the Patroni hosts; use `sudo timeout 20 pg-ha-ctl`.
- From the home LAN, plain `dig` shows the router's local records, not public DNS. Check
  public DNS with the Cloudflare record list or DNS over HTTPS.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Staged, in one sitting, a check after each stage; database last | Everything before the database drop can be restored from git; little waiting. **Chosen by the user 2026-12-30.** |
| B | Same stages with days between "service off" and "database dropped" | A fallback copy for longer, but the possibly unredacted rows stay longer and the job sits half done. |
| C | Everything at once | Fastest; a missed dependency is found only after the service is gone. |

The four days of overlap already did what a soak would do, which is why A needs no wait.

## Inventory (what exists on 2026-12-30)

**Senders**

| Sender | Where | What refers to Lunary |
|---|---|---|
| Claude Code export hook | marmoset, `~/.claude/` | `settings.json`: `hooks/lunary-export.py` on `Stop` and `SessionEnd` (listed before `phoenix-export.py`); files `hooks/lunary-export.py`, `hooks/lunary-export.py.bak-20261226-redact-move`; `~/.config/claude-lunary/`, `~/.local/state/claude-lunary/`; tests under `hooks/tests/` mention it |
| AI gateway | `shared-ai-gateway` repo | `lunary.js` (135 lines) imported by `server.js`; env `LUNARY_API_URL`, `LUNARY_PUBLIC_KEY` and NetworkPolicy `allow-gateway-to-lunary` in `k8s/deployment.yaml`; a backend label `'groq (lunary)'` |
| LiteLLM | `shared-ai-gateway/k8s/litellm.yaml` | `success_callback` / `failure_callback` = `["lunary", "arize_phoenix"]`; init container `install-lunary`, volume `lunary-pkg`, a path entry `/opt/lunary`; env `LUNARY_PUBLIC_KEY` (from Secret `ai-gateway-credentials`) and `LUNARY_API_URL` |

**Service** (`devops-portfolio-manager`): `gitops/applications/lunary.yaml` (Argo CD app,
finalizer, prune), `helm-charts/lunary/`, `.github/workflows/build-and-deploy-lunary.yml`,
`k8s/network-policies/allow-litellm-to-lunary.yaml`,
`k8s/network-policies/lunary-allow-lunary-backend-egress.yaml`,
`k8s/platform-external-secrets/lunary-secrets-external-secret.yaml`,
`k8s/platform-external-secrets/pg-ha-ca-lunary-external-secret.yaml`, and the
`LUNARY_PUBLIC_KEY` entry in `k8s/platform-external-secrets/ai-gateway-external-secret.yaml`.
Live: namespace `lunary` with two Deployments, two Services, two Ingresses
(`lunary.el-jefe.me`, `lunary-api.el-jefe.me`), no volumes.

> **Correction, 2026-12-31 (final review):** the claim in this section is wrong. The
> namespace-wide policies `default/allow-dns` and `default/allow-https-external` have an empty
> podSelector and already give every pod in `default` name resolution and outbound HTTPS.
> Deleting the two Lunary-named policies would not have cut either. The replacement policies
> are harmless and mostly redundant. The check that missed this listed only policies whose
> selector named the app.

**Two network policies carry more than their name says** (verified live 2026-12-30):

- `default/allow-litellm-to-lunary` is the ONLY policy that gives LiteLLM DNS (UDP 53 to
  kube-system) and outbound HTTPS (TCP 443 to anywhere, i.e. Groq and the other hosted
  providers). The header of `allow-litellm-to-phoenix.yaml` says so.
- `default/allow-gateway-to-lunary` (in `shared-ai-gateway/k8s/deployment.yaml`) is the
  ONLY policy that gives the gateway DNS (UDP and TCP 53 to kube-system).

Deleting either as-is would cut name resolution, and for LiteLLM every hosted model.

**Database** (Patroni `pg-ha`): database `lunary` (95 MB), role `lunary`; a `lunary` line in
`/etc/pgbouncer-pg-ha/pgbouncer.ini` on m920s, elitedesk and m720q, rendered from
`k3s-cluster-config/nodes/common/patroni/pgbouncer.ini.tmpl`. `pgbouncer-role.sh` in the same
directory names `lunary` twice in its role allowlist (and its tests follow), and the
live pg-ha runbooks in `k3s-cluster-config/docs/runbooks/` list Lunary as a database.

**Secrets** (Doppler `portfolio` / `prd`): `LUNARY_DATABASE_URL`, `LUNARY_JWT_SECRET`,
`LUNARY_PUBLIC_KEY`.

**Names**: Cloudflare zone `el-jefe.me`: proxied CNAMEs `lunary` and `lunary-api` to
`edge.el-jefe.me`. Local records also answer for `lunary.el-jefe.me` on the BE88U
(31.220.98.70) and through headscale (100.64.0.14); `lunary-api` and the AX86U are to be
checked the same way.

**Monitoring**: `helm-charts/monitoring/templates/blackbox-probes.yaml` lists
`https://lunary.el-jefe.me` and `https://lunary-api.el-jefe.me/v1/health` under the
`http-ops-auth` probe (expects 403), plus a comment in the `http-ops` list.

**Only-for-the-overlap artifacts**: `scripts/phoenix-lunary-compare.py`,
`scripts/test_phoenix_lunary_compare.py`, `docs/runbooks/phoenix-parity-check.md`.

**Index**: `k3s-cluster-config/cluster-index/purposes.json` and `questions.json` mention
Lunary.

## Design

Four stages. Each ends with a check that must pass before the next starts.

### Stage 1: senders off

- **Chat hook.** Back up `~/.claude/settings.json`, remove the two `lunary-export.py`
  registrations, keep the two `phoenix-export.py` ones. The hook files and its config and
  state directories are deleted in stage 4, not here, so stage 1 stays a one-line revert.
- **Gateway.** Remove `lunary.js` and its use in `server.js`; remove the two `LUNARY_*`
  env entries. **Replace** NetworkPolicy `allow-gateway-to-lunary` with one that keeps
  only its DNS rule under a name that says so (for example `allow-gateway-dns`); the new
  policy must exist before the old one goes. The per-request metadata
  the gateway hands to LiteLLM (app, user, thread, trace id) keeps flowing: move that
  builder out of `lunary.js` rather than deleting it, and rename Lunary-specific names and
  log lines. Routing does not change.
- **LiteLLM egress.** Before anything else in this stage that touches LiteLLM, add a
  policy that carries the DNS and outbound-HTTPS rules of `allow-litellm-to-lunary` under
  a neutral name (for example `allow-litellm-egress`, `devops-portfolio-manager`,
  `k8s/network-policies/`), and update the comment in `allow-litellm-to-phoenix.yaml`.
  The old policy is deleted in stage 2, when its Lunary rule has nothing left to reach.
- **LiteLLM.** Callback lists become `["arize_phoenix"]`; remove the `install-lunary` init
  container, the `lunary-pkg` volume and mount, the `/opt/lunary` path entry and the two
  `LUNARY_*` env entries.

**Check:** from inside the gateway pod and the LiteLLM pod, a cluster name resolves, and
from LiteLLM a hosted model answers (one request to a Groq-backed model), with both new
policies in place; gateway and LiteLLM pods healthy on the new revision; one request through the
gateway appears in Phoenix project `litellm` with LiteLLM's spans nested under the
gateway's span; one finished chat turn appears in Phoenix project `claude-code`; no
callback or export errors in the LiteLLM log, the gateway log or
`~/.local/state/claude-phoenix/export.log`; Lunary's newest run stops advancing.

### Stage 2: service and names removed

- `devops-portfolio-manager`: delete the Argo CD application file, the chart, the build
  workflow, both network policies (`allow-litellm-to-lunary` only now that
  `allow-litellm-egress` from stage 1 is live), both Lunary ExternalSecrets and the
  `LUNARY_PUBLIC_KEY` entry of the gateway's ExternalSecret; remove the two probe targets
  and the stale comment. Roll the monitoring release so the probe change is live.
- Confirm the Argo CD app and everything in namespace `lunary` are gone, then delete the
  namespace (user confirms).
- DNS: delete the two Cloudflare CNAMEs (user confirms); remove the local records for
  both names from the BE88U, the AX86U and headscale's extra records, after confirming no
  remaining consumer resolves them (the Phoenix lesson: the home prober resolves names
  through these records).

**Check:** no Lunary workload, Service, Ingress, Secret, NetworkPolicy or certificate
remains; the names do not resolve publicly (DNS over HTTPS) or locally; Secret
`ai-gateway-credentials` no longer carries `LUNARY_PUBLIC_KEY` and the gateway and LiteLLM
are still healthy; after `allow-litellm-to-lunary` is pruned, LiteLLM still resolves names
and a hosted model still answers; no probe or alert is firing because of the removal; Argo CD is Synced
and Healthy for every app touched.

### Stage 3: database and secrets (the irreversible stage)

- Ask the user. Then on the Patroni leader: confirm no session is connected to `lunary`,
  drop the database, drop the role.
- Remove the `lunary` line from the PgBouncer template in `k3s-cluster-config` and from
  the live file on all three hosts, with a reload (not a restart) of PgBouncer. Remove
  `lunary` from the role allowlist in `pgbouncer-role.sh` and its tests in the same
  commit, and install the script the way that repository's install path does.
- Delete the three `LUNARY_*` Doppler secrets (user confirms), only after stage 2 has
  removed every ExternalSecret that reads them.

**Check:** database and role absent; `pg-ha-ctl list` healthy; PgBouncer serving the other
databases on all three hosts; External Secrets shows no sync error; the next nightly dump
run has no `lunary` file.

### Stage 4: tidy up

- Delete `~/.claude/hooks/lunary-export.py`, its `.bak` file, `~/.config/claude-lunary/`
  and `~/.local/state/claude-lunary/`; update the hook tests that mention Lunary and run
  the suite. `claude_export_redact.py` stays; its secret cache file
  `$XDG_RUNTIME_DIR/claude-lunary-secrets.json` is renamed to a neutral name (module and
  `tests/conftest.py` together), which only costs one cold cache. What it redacts must not
  change: the full hook test suite must pass before and after.
- Delete the compare script, its test and the parity runbook; fix comments that say
  "beside Lunary" or "until Lunary is removed" in files that remain.
- Remove Lunary from the cluster-index purposes and questions, and forget its entry.
- Remove Lunary from the live pg-ha runbooks in `k3s-cluster-config/docs/runbooks/`.
- Update the memory notes.

**Check:** a search for `lunary` (any case) in the three repositories and under
`~/.claude/hooks` returns only historical documents under `docs/`.

## What stays behind, and for how long

Dropping the database does not remove Lunary's rows from backups already taken:

| Copy | Kept for |
|---|---|
| Base backups and WAL in Garage (`pg-ha-backups`) | 7-day recovery window |
| Off-site mirror in Backblaze B2 | deleted versions kept 90 days |
| Nightly logical dumps on the Synology | 14 nights |
| The same dumps in Cloudflare R2 | 35 days (30-day lock) |
| Velero backups of namespace `lunary` (manifests and Secrets, no volumes) | up to 30 days |

So the last copy of Lunary's data ages out about 90 days after stage 3. Nothing in this
job shortens that.

## Rollback

- Stages 1 and 2: revert the commits; restore `settings.json` from its backup; re-create
  the two DNS records. Lunary comes back with its data.
- After stage 3: none within this design. Recovery would be a point-in-time restore from
  backup.

## Left to the builder

- The exact edits in `server.js` and where the metadata builder moves.
- The order of commits within a stage, as long as each stage's check passes before the
  next begins.
- How the local DNS records are removed on each device (they were added on 2026-12-18
  with backups alongside).
- Wording of comments and of the short note that replaces the parity runbook, if any.
