# Cluster Index: Search by Meaning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A question in the user's own words returns the cluster resources that answer it, and Phoenix's built-in evaluators show by how much each change improved that.

**Architecture:** Purpose statements per application (private file, optional ConfigMap) are inherited by every resource and embedded together with a code-derived role and key facts, in place of the long link lists. A workstation script runs a fixed question set through `search` as a Phoenix experiment; a code evaluator and an LLM judge (`groq-llama` through LiteLLM) score each run. The same judge scores live lookups.

**Tech Stack:** standard-library Python (indexer, server; shipped as a ConfigMap), Qdrant, OVMS embeddings, Phoenix 23.3.0 (datasets, experiments, dataset and project evaluators, custom AI provider), LiteLLM, the `arize-phoenix-client` package in the workstation virtualenv `~/.local/share/claude-phoenix/venv`.

**Spec:** `docs/superpowers/specs/2026-12-26-cluster-index-meaning-design.md` (this repo). Read it first.

## Global Constraints

- This repository is PUBLIC. Purpose statements, the question set and experiment results never enter it. They live in the private repository `k3s-cluster-config` under `cluster-index/`.
- No credential value in any file, statement, question, document, commit message or output. Secrets travel script-file + stdin only.
- Indexer and server stay standard-library Python. No new packages in `k8s/cluster-index/code`.
- Purpose and role are stored outside `facts`. `fingerprint.config_hash` output and `CONFIG_HASH_VERSION` (2) must not change.
- Embedding stays in batches of 8 with rests. Two full rebuilds in total, on separate occasions, never back to back.
- A search stays one short embedding request. No reranker, no model call at search time.
- The baseline experiment runs before any change to the index.
- Judge: `groq-llama` through LiteLLM, with its own key and a daily spending limit.
- Code evaluators use only sandboxes that run inside Phoenix.
- Tool descriptions on the server (`TOOLS` in `server.py`) are not changed.
- Commit to `main`; no attribution lines; neutral commit wording.
- Run tests with `python3 -m unittest discover -s k8s/cluster-index/code -p 'test_*.py'`.

## Review Focus

1. The purposes file is missing, empty, malformed or very large: the indexer still finishes, logs one line, and the index is unchanged for resources it could not label. (Task 4)
2. A purpose statement or question contains a credential-shaped string: the workstation helper refuses to stamp or apply it. (Task 5)
3. A rebuild is cut off by the job's deadline: the next run continues, and search works throughout with a mix of old and new text. (Task 3)
4. A question whose expected resource no longer exists in the cluster: it is reported as a stale question, not counted as a miss. (Task 2)
5. The judge is unavailable or over its budget: the experiment still records the top-5 check; judge scores are missing, never zero. (Task 2)

## File Structure

| File | Responsibility |
|---|---|
| `k8s/cluster-index/code/graph.py` (modify) | `meaning_text`, `display_text`, `role_of`; `build` accepts purposes |
| `k8s/cluster-index/code/purposes.py` (new) | load the purposes file, inheritance, staleness |
| `k8s/cluster-index/code/indexer.py` (modify) | embed meaning text, keep full text for word matching, store purpose fields, write coverage to `_meta` |
| `k8s/cluster-index/code/search.py` (modify) | results show display text; `status()` reports coverage and staleness |
| `k8s/cluster-index/code/test_graph.py`, `test_fingerprint.py` (modify), `test_purposes.py` (new) | tests |
| `k8s/cluster-index/indexer-cronjob.yaml`, `kustomization.yaml` (modify) | optional purposes ConfigMap, new code file |
| `k8s/phoenix/phoenix.yaml`, `k8s/phoenix/networkpolicy.yaml`, `k8s/network-policies/allow-phoenix-to-litellm.yaml` (new) | sandbox setting, egress, ingress |
| `scripts/cluster-index-eval.py`, `scripts/test_cluster_index_eval.py` (new) | question set to Phoenix dataset, experiment run, scoring |
| `scripts/cluster-index-purposes.py`, `scripts/test_cluster_index_purposes.py` (new) | check, stamp and apply the purposes file |
| `docs/runbooks/cluster-index-evaluation.md` (new) | how to run and read an evaluation |
| PRIVATE `k3s-cluster-config/cluster-index/questions.json`, `purposes.json`, `results.md` | content |

---

### Task 1: Phoenix can judge

**Files:**
- Modify: `k8s/phoenix/phoenix.yaml`, `k8s/phoenix/networkpolicy.yaml`
- Create: `k8s/network-policies/allow-phoenix-to-litellm.yaml`
- Create: `docs/superpowers/plans/artifacts/2026-12-26-phoenix-evaluator-setup.md`

**Interfaces:**
- Produces: Doppler `PHOENIX_JUDGE_LITELLM_KEY`; a Phoenix custom AI provider named `litellm`; the setup artifact with four recorded answers that later tasks read: `PROVIDER_ID`, `RELEVANCE_TEMPLATE` (the gallery template used), `CODE_SANDBOX` (which in-Phoenix sandbox works), `SERVER_SCORES_CLIENT_RUNS` (yes/no: do dataset evaluators score an experiment recorded by the Python client).

- [ ] **Step 1: Network.** Add to Phoenix's NetworkPolicy an egress rule to `default/app=litellm` on TCP 4000. Create `allow-phoenix-to-litellm.yaml`: ingress to `app=litellm` in `default` from namespace `phoenix`, pod `app=phoenix`, TCP 4000 (copy the shape of `allow-paperless-to-litellm.yaml`).
- [ ] **Step 2: Sandboxes.** Add env `PHOENIX_ALLOWED_SANDBOX_PROVIDERS` = `WASM,MONTY,DENO` to `phoenix.yaml` with a comment: in-process sandboxes only.
- [ ] **Step 3: Dry-run, commit, push, verify.** `kubectl apply --dry-run=server` on the three files; commit `feat(phoenix): let Phoenix reach LiteLLM for evaluators; in-process sandboxes only`. After sync: `kubectl -n phoenix exec deploy/phoenix -- python -c "import urllib.request;print(urllib.request.urlopen('http://litellm.default.svc.cluster.local:4000/health/liveliness',timeout=5).status)"` prints `200`.
- [ ] **Step 4: Judge key.** A script run inside a LiteLLM pod (master key from the pod's environment) calls `/key/generate` with `key_alias` `phoenix-judge`, `models` `["groq-llama"]`, `max_budget` 0.50, `budget_duration` `1d`, and prints only the key; pipe it into `doppler secrets set PHOENIX_JUDGE_LITELLM_KEY`. Dummy-value test of the pipe first.
- [ ] **Step 5: Custom provider.** Look up the Phoenix 23.3.0 API for custom AI providers (Context7, library `/arize-ai/phoenix`). Create provider `litellm`: OpenAI SDK, base URL `http://litellm.default.svc.cluster.local:4000/v1`, API type chat completions, key from Doppler on stdin. Record `PROVIDER_ID`.
- [ ] **Step 6: Probe.** With a throwaway dataset `eval-probe` of two examples: attach one gallery relevance LLM evaluator using provider `litellm` and model `groq-llama`, and one code evaluator in each in-Phoenix sandbox; record an experiment from the Python client; read back whether scores appear. Record `RELEVANCE_TEMPLATE`, `CODE_SANDBOX`, `SERVER_SCORES_CLIENT_RUNS`. Delete `eval-probe`.
- [ ] **Step 7: Stop condition.** If the LLM evaluator cannot reach `groq-llama` through the provider, or `SERVER_SCORES_CLIENT_RUNS` is no and Phoenix offers no way to run a dataset evaluator over an existing experiment, stop and report: the measurement design depends on it.
- [ ] **Step 8: Commit** the artifact `docs: Phoenix evaluator setup results`.

### Task 2: Question set, runner and baseline

**Files:**
- Create: `scripts/cluster-index-eval.py`, `scripts/test_cluster_index_eval.py`
- Create (private repo): `cluster-index/questions.json`, `cluster-index/results.md`

**Interfaces:**
- Consumes: Task 1's artifact values.
- Produces:
  - `questions.json`: `{"questions": [{"id": str, "question": str, "category": "purpose"|"dependency"|"exposure"|"where-is"|"naming", "expected_any": [ref, ...], "expected_all": [ref, ...]}]}`; refs as `search` returns them (`Kind/namespace/name`).
  - `score(expected_any, expected_all, returned_refs, known_refs, k=5) -> {"status": "hit"|"miss"|"stale", "rank": int | None}`: `stale` when none of the expected refs is in `known_refs`; `hit` when every `expected_all` ref and at least one `expected_any` ref (if given) is within the first `k`; `rank` = position of the first expected ref.
  - `summarize(rows) -> {"questions", "stale", "hit_at_5", "mean_reciprocal_rank", "by_category": {...}}`; stale questions are excluded from the rates.
  - CLI: `cluster-index-eval.py --questions PATH --name EXPERIMENT [--limit 8] [--dry-run]`; exit 0 always, prints the summary table and appends it to `results.md` beside the questions file.

- [ ] **Step 1: Failing tests** in `test_cluster_index_eval.py`:
  - `test_hit_needs_expected_in_top5`: expected at position 5 is a hit with rank 5; at position 6 a miss with rank 6.
  - `test_expected_all_requires_every_ref`.
  - `test_stale_question_is_not_a_miss`: no expected ref in `known_refs` gives `stale`.
  - `test_summary_excludes_stale`: 3 hits, 1 miss, 1 stale gives `hit_at_5 == 0.75`.
  - `test_missing_judge_score_is_none_not_zero`: a row without a judge score leaves the judge mean computed over the rows that have one.
  - `test_questions_file_rejects_unknown_category_and_empty_expected`.
- [ ] **Step 2: Run** `~/.local/share/claude-phoenix/venv/bin/pytest scripts/test_cluster_index_eval.py -v`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement.** The task function calls the index over MCP HTTP (`tools/call`, tool `search`, the question, limit from `--limit`) with the bearer token read from Secret `cluster-index/cluster-index-mcp` at start; it returns refs and texts. `known_refs` comes from one scroll of the collection through the same server (`index_status` plus `search` is not enough: add nothing to the server; read refs with `kubectl exec` into the server pod calling `clusterindex.store`). Evaluators: the code check as recorded in `CODE_SANDBOX`, and `RELEVANCE_TEMPLATE` through provider `litellm`. Install `arize-phoenix-client` into the virtualenv and pin it in `~/.claude/hooks/phoenix_export/requirements.txt`.
- [ ] **Step 4: Run tests.** Expected: 6 passed.
- [ ] **Step 5: Draft the question set.** About 40 questions across the five categories, starting from the three in the spec; expected refs taken from the live cluster. Write to the private repo. Check each expected ref exists (`--dry-run` reports stale ones: expected 0).
- [ ] **Step 6: User review.** Show the user the questions and expected answers (in the conversation, not in this repo) and apply their corrections.
- [ ] **Step 7: Baseline.** `cluster-index-eval.py --questions <private path> --name baseline-2026-12-26`. Expected: a summary table; the experiment visible in Phoenix under dataset `cluster-index-questions` with both evaluators' scores.
- [ ] **Step 8: Commit** the script and tests here (`feat: cluster index evaluation runner`); commit questions and results in the private repo.

### Task 3: Embed meaning, show less

**Files:**
- Modify: `k8s/cluster-index/code/graph.py`, `indexer.py`, `search.py`
- Test: `k8s/cluster-index/code/test_graph.py`

**Interfaces:**
- Produces:
  - `graph.meaning_text(n) -> str`: head line, purpose (if `n.get("purpose")`), role (if `n.get("role")`), the special sentences for Secret/ConfigMap/Endpoint/Alert/Namespace, then key facts. No link lines.
  - `graph.display_text(n) -> str`: purpose and role first, then facts, then direct links; the relations `may reach`, `may be reached by`, `may reach into`, `reachable from`, `egress allowed from`, `ingress allowed to` are each one line with a count ("May reach 27 resources; see neighbourhood.").
  - `graph.describe(n)` unchanged (full text, used for word matching only).
  - Payload: `text` = display text, `embed_text` = meaning text. The dense vector is computed from `embed_text`, the sparse vector from `describe(n)`.

- [ ] **Step 1: Failing tests** in `test_graph.py`:
  - `test_meaning_text_has_no_link_lists`: for the `DEPLOY` fixture with links, `meaning_text` contains the name and its image, and none of `"May reach"`, `"Reachable from"`, `"Covered by policy"`.
  - `test_meaning_text_keeps_alert_summary_and_endpoint_sentence`.
  - `test_display_text_counts_reachability`: 30 `may reach` links render as one line containing `30` and no resource names from that list; a `mounts` link still shows its target.
  - `test_describe_is_unchanged`: `describe(n)` equals a stored expected string for the fixture.
- [ ] **Step 2: Run.** Expected: 3 fail (functions missing), `test_describe_is_unchanged` passes.
- [ ] **Step 3: Implement** the two functions; in `indexer.py` put `text` and `embed_text` in the payload, embed `embed_text`, build the sparse vector from `graph.describe(n)`.
- [ ] **Step 4: Fingerprint guard.** Add to `test_fingerprint.py` `test_text_fields_do_not_change_config_hash`: the hash of a node is equal with and without `purpose`, `role`, `text`, `embed_text` keys. Run all tests: all pass.
- [ ] **Step 5: Interrupted rebuild.** Add `test_partial_rebuild_is_resumable` (in a new `test_indexer.py`, with `store` stubbed): after a run that raises on the third batch, a second run writes exactly the points the first did not; `existing_hashes` is the only state used.
- [ ] **Step 6: Commit, push, first rebuild.** Commit `feat(cluster-index): embed meaning text; show reachability as counts`. After sync, watch the next indexer job: log line `N to write` near the point count, then `done`. If the job hits its deadline, the following run finishes it. Verify `index_status` shows the new run and a search still answers during the rebuild.
- [ ] **Step 7: Memory statuses.** Before the rebuild record, for every memory, its status from `recall` (script over the stored questions); after the rebuild compare: every status identical.
- [ ] **Step 8: Measure.** `cluster-index-eval.py --name slim-text-<date>`. Record the table next to the baseline in the private `results.md`.

### Task 4: Purposes in the index

**Files:**
- Create: `k8s/cluster-index/code/purposes.py`, `test_purposes.py`
- Modify: `graph.py` (`build`), `indexer.py`, `search.py` (`status`), `indexer-cronjob.yaml`, `kustomization.yaml`

**Interfaces:**
- Produces:
  - Purposes file (JSON): `{"written": "YYYY-MM-DD", "entries": {"<ref>": {"text": str, "written_for": str}}}`; refs are `Application/argocd/<name>`, `Namespace/<name>`, or any single resource ref. `written_for` is the membership hash the statement was written against (empty for single resources).
  - `purposes.load(path) -> dict`: missing file, unreadable JSON, wrong shape or more than 2,000 entries returns `{"written": None, "entries": {}}` and reports one message through the `log` argument.
  - `purposes.membership_hash(member_refs) -> str` (sha256 of the sorted refs, first 16 hex).
  - `purposes.assign(nodes, loaded) -> coverage`: sets `n["purpose"]` by own entry, else the entry of the Application in a `managed by` link, else the namespace entry; returns `{"written", "applications": int, "covered": int, "uncovered": [app names], "stale": [app names]}` where stale means the application's current membership hash differs from `written_for`.
  - `graph.role_of(n) -> str | None`: a phrase from kind and direct links (Service: "the Service in front of <workload>"; CronJob: "a scheduled job (<schedule>)"; ExternalSecret: "supplies the credentials in Secret <name>"; PersistentVolumeClaim: "storage for <workload>"; Ingress/IngressRoute: "the route for <host>"; NetworkPolicy: "a network rule for <selector target>"; ServiceMonitor/PodMonitor: "tells Prometheus to scrape <target>"; otherwise none).
  - `graph.build(objects, resolve=None, notes=None, purposes=None)`; coverage is returned through `graph.last_coverage`.
  - `_meta` payload gains `purposes: coverage`; `search.status()` returns it under `purposes`.

- [ ] **Step 1: Failing tests** in `test_purposes.py`:
  - `test_missing_file_gives_no_entries_and_one_log_line`; `test_malformed_json_gives_no_entries`; `test_too_many_entries_is_refused`.
  - `test_application_statement_is_inherited_by_its_parts`; `test_namespace_statement_used_when_no_application`; `test_own_statement_wins` (an `Endpoint` with its own entry).
  - `test_purpose_is_not_a_fact`: after `assign`, no node's `facts` gained a key, and `fingerprint.config_hash` is unchanged for every node.
  - `test_stale_when_membership_changed`; `test_uncovered_applications_listed`.
  - `test_role_phrases`: one assertion per kind listed above.
- [ ] **Step 2: Run.** Expected: FAIL, no module `purposes`.
- [ ] **Step 3: Implement.** In `indexer.py` read `PURPOSES_FILE` (default `/etc/cluster-index-purposes/purposes.json`), pass to `build`, write coverage to `_meta`. Mount ConfigMap `cluster-index-purposes` as optional in `indexer-cronjob.yaml`; add `purposes.py` to the generator in `kustomization.yaml`.
- [ ] **Step 4: Run all tests.** Expected: all pass.
- [ ] **Step 5: Commit, push, verify.** Commit `feat(cluster-index): purpose statements and roles`. With no ConfigMap present the next indexer run logs the one "no purposes" line, writes only points whose role changed, and `index_status` shows `covered: 0` and every application under `uncovered`.

### Task 5: Write the statements, second rebuild, measure

**Files:**
- Create: `scripts/cluster-index-purposes.py`, `scripts/test_cluster_index_purposes.py`
- Create (private repo): `cluster-index/purposes.json`

**Interfaces:**
- Produces: CLI `cluster-index-purposes.py check|stamp|apply --file PATH`: `check` validates shape and refuses any statement containing a credential-shaped string (a `://user:password@` URL, `GK` + 24 hex, 32 or more hex characters, a base64 run of 28 or more) or a value equal to a Doppler secret (compared in memory); `stamp` fills `written_for` from the live index; `apply` runs `check`, then creates or replaces ConfigMap `cluster-index-purposes` from the file.

- [ ] **Step 1: Failing tests:** `test_check_refuses_url_with_password`, `test_check_refuses_long_hex_and_garage_key_id`, `test_check_accepts_plain_sentences`, `test_stamp_fills_written_for_and_keeps_text`, `test_apply_refuses_when_check_fails` (kubectl stubbed).
- [ ] **Step 2: Run.** Expected: FAIL, module not found. **Step 3: Implement. Step 4:** 5 passed. Commit `feat: purposes file helper`.
- [ ] **Step 5: Write the statements.** One per ArgoCD Application (64), one per namespace that has unmanaged resources, and single-resource statements for the external addresses, nodes and storage classes that other things depend on. One or two sentences each, in the user's words: what it is for, its everyday names, what depends on it. Sources: the live cluster, the index's own links, existing private notes. No personal detail beyond what the user's own notes call the service.
- [ ] **Step 6: User review.** Show the statements to the user in the conversation, grouped by area; apply corrections.
- [ ] **Step 7: Stamp, apply, second rebuild.** `stamp`, `apply`; the next indexer run rewrites the points that gained a purpose. Verify `index_status`: `uncovered` empty, `stale` empty, `written` = today. Repeat Task 3 Step 7's memory-status comparison: identical.
- [ ] **Step 8: Measure and compare.** `cluster-index-eval.py --name purposes-<date>`. In Phoenix compare the three experiments. Record the three tables in the private `results.md`. Report to the user: hit-at-5 per run and per category, judged relevance per run, and whether the 80 % target is met. If it is not, list the questions still missed and what they have in common; do not tune further without the user.

### Task 6: Live judging, habit, runbook

**Files:**
- Create: `docs/runbooks/cluster-index-evaluation.md`

- [ ] **Step 1: Project evaluators.** On project `claude-code` create two project evaluators with `RELEVANCE_TEMPLATE`, target `SPAN`, sampling 1, filters `name == 'mcp__cluster-index__search'` and `name == 'mcp__cluster-index__recall'`; input mapping: question from the span's input, documents from its output. Verify the filter syntax on Phoenix's test bench with a real span.
- [ ] **Step 2: Produce and check live traffic.** Ask the index three real questions through the MCP tools; after the session's export, confirm each span has a relevance annotation in Phoenix.
- [ ] **Step 3: Standing rule.** Add a memory note for the assistant: for questions about what uses, reaches, depends on or is exposed by something in the cluster, call `recall` first, then `search` and `neighbourhood`; when deploying a new application, add its purpose statement and re-apply.
- [ ] **Step 4: Runbook.** How to run an evaluation, add a question, add or correct a purpose statement (`check`, `stamp`, `apply`), read `index_status` coverage, and what the judge costs. No private content.
- [ ] **Step 5: Commit** `docs: cluster index evaluation runbook`; update the assistant's project notes with where everything lives.
