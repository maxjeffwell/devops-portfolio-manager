# Phoenix Parity with Lunary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything that reaches Lunary today (Claude Code chats, AI gateway traces, LiteLLM calls) also reaches Phoenix, with alerts, while Lunary keeps receiving it unchanged.

**Architecture:** A second Claude Code hook on marmoset builds OpenTelemetry spans from the transcript and sends them over OTLP/HTTP, confirming on its next run that Phoenix stored them. The AI gateway gets a `tracing.js` module that opens one span per chat request and passes its context to LiteLLM in a `traceparent` header. Lunary's senders stay as they are.

**Tech Stack:** Python 3.12 + `opentelemetry-sdk` + `opentelemetry-exporter-otlp-proto-http` + `openinference-semantic-conventions` (hook, in a uv virtualenv); Node 24 ESM + `@opentelemetry/api`, `@opentelemetry/sdk-trace-node`, `@opentelemetry/exporter-trace-otlp-proto`, `@opentelemetry/resources`, `@arizeai/openinference-semantic-conventions` (gateway); Phoenix 23.3.0; kube-prometheus-stack + Loki ruler.

**Spec:** `docs/superpowers/specs/2026-12-26-phoenix-parity-design.md` (this repo). Read it first.

## Global Constraints

- Three places change: `~/.claude/hooks/` on marmoset (not a git repo), `/home/maxjeffwell/GitHub_Projects/shared-ai-gateway`, and this repo. Commit to `main` in both repos. No `Co-Authored-By` or other attribution lines.
- No secret value on a command line, in a file under git, or in any output. Secrets go script-file + stdin, with a dummy-value test of the pipe first. Never run with `bash -c "$(cat)"`.
- The user's rule "don't store doppler secrets in the chats" applies to Phoenix: every string that becomes a span attribute in the hook passes through `redact()`. Fail-closed.
- TLS verification is never weakened. Phoenix stays home + tailnet only.
- `lunary.js`, the Lunary callback and the Lunary hook's behaviour do not change. Nothing of Lunary's is removed.
- Phoenix endpoint from marmoset: `https://phoenix.el-jefe.me/v1/traces`. In cluster: `http://phoenix.phoenix.svc.cluster.local:6006/v1/traces`.
- Projects: `claude-code` (hook), `litellm` (gateway). Field clip: 262144 bytes.
- No Anthropic key exists: test LiteLLM with `local-llama` or `groq-llama` only.
- Monitoring chart commits are live only after `helm upgrade --reset-values` of the monitoring release.
- No pod restarts of PVC-backed pods during the Velero window (daily 02:00 UTC). Phoenix, LiteLLM and the gateway have no PVC.
- A step that needs sudo on marmoset is handed to the user as one command (`! sudo ...`).

## Review Focus

1. A tool output of several MB: the span attribute is clipped at 262144 bytes and one oversized span never blocks the rest of the turn. (Task 4, Task 5)
2. Phoenix answers 401 or 403 (key revoked, or marmoset off the tailnet gets Traefik's 403): the hook treats it as a failure, keeps its position, records the backlog, and does not retry in a tight loop. (Task 5)
3. Stop and SessionEnd fire together, or two sessions run at once: one export per session at a time, no span sent twice with different content, no position advanced twice. (Task 5)
4. A transcript line of a shape the mapper has not seen (string content, image blocks, missing `message`): the line is skipped and logged, the turn still exports. (Task 4)
5. Phoenix is down for hours while the gateway serves requests: requests are unaffected, the span queue stays bounded, the failure counter rises. (Task 7)

## File Structure

| File | Responsibility |
|---|---|
| `~/.claude/hooks/claude_export_redact.py` (new) | `redact()`, secret loading and cache, shared by both hooks |
| `~/.claude/hooks/lunary-export.py` (modify) | imports redaction from the shared module; nothing else changes |
| `~/.claude/hooks/phoenix_export/spans.py` (new) | transcript lines to span records; pure, no network, no OpenTelemetry import |
| `~/.claude/hooks/phoenix_export/delivery.py` (new) | span records to OTLP, read-back confirmation, state, backlog metrics |
| `~/.claude/hooks/phoenix-export.py` (new) | hook entry: fork, lock, call the two modules |
| `~/.claude/hooks/phoenix_export/requirements.txt` (new) | pinned packages for the virtualenv |
| `~/.claude/hooks/tests/` (new) | pytest tests and a recorded sample transcript |
| `shared-ai-gateway/tracing.js`, `tracing.test.js` (new) | provider setup, chat span, `traceparent`, failure counter |
| `shared-ai-gateway/server.js`, `k8s/deployment.yaml`, `k8s/litellm.yaml` (modify) | call sites, env, policy, comments |
| `k8s/phoenix/phoenix.yaml`, `k8s/network-policies/allow-ai-gateway-to-phoenix.yaml`, `k8s/platform-external-secrets/ai-gateway-external-secret.yaml` (this repo) | retention, ingress rule, egress rule, key |
| `helm-charts/monitoring/templates/phoenix-alerts.yaml` (new), `blackbox-probes*.yaml` (modify) | alerts and probes |
| `scripts/phoenix-lunary-compare.py`, `scripts/test_phoenix_lunary_compare.py` (new, this repo) | parity comparison |

Ids are shared across systems so the comparison is a join: a Lunary run id is a UUID; the matching Phoenix **trace id is that UUID's 32 hex digits**, and a Phoenix **span id is the first 16 hex digits of the UUID** the Lunary hook derives for the same thing (`rid(...)` with the same namespace and key parts).

---

### Task 1: Keys, secrets, network and Phoenix manifest

**Files:**
- Modify: `k8s/phoenix/phoenix.yaml` (header comment, env, NetworkPolicy ingress)
- Create: `k8s/network-policies/allow-ai-gateway-to-phoenix.yaml`
- Modify: `k8s/platform-external-secrets/ai-gateway-external-secret.yaml`

**Interfaces:**
- Produces: Doppler `portfolio/prd` secrets `PHOENIX_CLAUDE_CODE_API_KEY` and `PHOENIX_GATEWAY_API_KEY`; key `PHOENIX_API_KEY` in Secret `default/ai-gateway-credentials`; Phoenix reachable from `default/app=shared-ai-gateway` on 6006.

- [ ] **Step 1: Write the key-minting script** at `/tmp/claude-1000/s/809870862616/scratchpad/mint-phoenix-key.py`: reads the key name from `sys.argv[1]`, reads `PHOENIX_ADMIN_SECRET` from its own environment, calls GraphQL `createSystemApiKey` on `http://127.0.0.1:6006/graphql`, prints only the key (the JWT) on stdout. With `--dummy` it prints the literal `dummy-value` and calls nothing.
- [ ] **Step 2: Test the pipe with the dummy.** Run: `kubectl -n phoenix exec -i deploy/phoenix -- python - x --dummy < mint-phoenix-key.py | doppler secrets set PHOENIX_PIPE_TEST -p portfolio -c prd --no-interactive --silent`, then `doppler secrets get PHOENIX_PIPE_TEST -p portfolio -c prd --plain` prints `dummy-value`; delete `PHOENIX_PIPE_TEST`.
- [ ] **Step 3: Mint both keys** the same way with names `claude-code-export` and `ai-gateway` into `PHOENIX_CLAUDE_CODE_API_KEY` and `PHOENIX_GATEWAY_API_KEY`. Verify with `doppler secrets --only-names -p portfolio -c prd | grep PHOENIX_`: both names listed.
- [ ] **Step 4: ExternalSecret.** Add to `ai-gateway-external-secret.yaml` a data entry `remoteRef.key: PHOENIX_GATEWAY_API_KEY` to `secretKey: PHOENIX_API_KEY`, with a dated comment.
- [ ] **Step 5: Network.** In `phoenix.yaml`'s NetworkPolicy add an ingress peer `namespaceSelector kubernetes.io/metadata.name=default` + `podSelector app=shared-ai-gateway` on TCP 6006. Create `allow-ai-gateway-to-phoenix.yaml` as a copy of `allow-litellm-to-phoenix.yaml` with `podSelector app=shared-ai-gateway`, name `allow-ai-gateway-to-phoenix`, labels `app: shared-ai-gateway`.
- [ ] **Step 6: Phoenix manifest.** Add env `PHOENIX_DEFAULT_RETENTION_POLICY_DAYS: "0"` with the comment "unlimited on purpose, as Lunary; size alert in monitoring chart". Rewrite the file's header: Phoenix is the LLM tracing system replacing Lunary (parity phase, 2026-12-26), no longer "a trial"; drop the "to remove the trial" paragraph.
- [ ] **Step 7: Verify rendering.** Run: `kubectl apply --dry-run=server -f k8s/phoenix/phoenix.yaml -f k8s/network-policies/allow-ai-gateway-to-phoenix.yaml -f k8s/platform-external-secrets/ai-gateway-external-secret.yaml`. Expected: every object `configured` or `created (server dry run)`, no error.
- [ ] **Step 8: Commit, push, verify live.** Commit `feat(phoenix): gateway access, retention, keys for parity`. After ArgoCD syncs: `kubectl -n default get secret ai-gateway-credentials -o jsonpath='{.data.PHOENIX_API_KEY}' | wc -c` is greater than 100; `kubectl -n phoenix get deploy phoenix -o jsonpath='{.status.readyReplicas}'` is `1`.

### Task 2: Virtualenv and Phoenix behaviour probes

**Files:**
- Create: `~/.claude/hooks/phoenix_export/requirements.txt`
- Create: `~/.claude/hooks/tests/probe_phoenix.py`
- Create: `docs/superpowers/plans/artifacts/2026-12-26-phoenix-probe-results.md` (this repo)

**Interfaces:**
- Produces: virtualenv at `~/.local/share/claude-phoenix/venv`; the probe-results file, whose three answers Tasks 4 and 5 read: `DUPLICATE_SPAN` = `ignored` | `replaced` | `rejected`; `READBACK` = the GET request that lists a trace's span ids; `SESSION_OK` = yes/no.

- [ ] **Step 1: Create the virtualenv.** `uv venv ~/.local/share/claude-phoenix/venv --python 3.12`; write `requirements.txt` with `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`, `openinference-semantic-conventions`, `pytest`, each pinned to the version `uv pip install` resolves today (`uv pip freeze`).
- [ ] **Step 2: Write `probe_phoenix.py`.** It reads the key from stdin, builds `ReadableSpan` objects directly (no tracer), and sends to project `parity-probe` with `OTLPSpanExporter(endpoint, headers={"authorization": "Bearer <key>"})`. Three probes, each printing one result line:
  - send one span; send the same span id again with a different `output.value`; read back: one copy? which value?
  - try `GET /v1/projects/parity-probe/spans?trace_id=<hex>` and `GET /v1/spans/<span id hex>`; print which returns the span and its JSON shape (`context.span_id`).
  - send two traces with the same `session.id`; `GET /v1/projects/parity-probe/sessions`; print whether one session holds both.
- [ ] **Step 3: Run it.** `doppler secrets get PHOENIX_CLAUDE_CODE_API_KEY -p portfolio -c prd --plain | ~/.local/share/claude-phoenix/venv/bin/python ~/.claude/hooks/tests/probe_phoenix.py`. Expected: three result lines, `export result: SUCCESS` for every send.
- [ ] **Step 4: Record** the three answers in the probe-results file, delete project `parity-probe` in Phoenix (`DELETE /v1/projects/parity-probe`), commit the results file `docs: Phoenix ingest behaviour probes`.
- [ ] **Step 5: Stop condition.** If `DUPLICATE_SPAN` is `rejected`, or neither read-back request works, stop and report to the user: the spec's delivery design depends on both.

### Task 3: Shared redaction module

**Files:**
- Create: `~/.claude/hooks/claude_export_redact.py`
- Modify: `~/.claude/hooks/lunary-export.py` (the block from the `# -- Doppler secrets never leave this machine` comment through `redact()`)
- Test: `~/.claude/hooks/tests/test_redact_move.py`, `~/.claude/hooks/tests/fixtures/sample-session.jsonl`

**Interfaces:**
- Produces: `claude_export_redact.redact(text: str) -> str`, `claude_export_redact.load_secrets()`, `claude_export_redact.SecretsUnavailable`, `claude_export_redact.set_logger(fn)`. The secret cache path stays `$XDG_RUNTIME_DIR/claude-lunary-secrets.json` (both hooks share one cache).

- [ ] **Step 1: Record the fixture and the baseline.** Copy about 60 lines of a real transcript covering a prompt, two model responses, three tool calls (one failed) and one subagent into `fixtures/sample-session.jsonl`; replace any secret-looking value by hand. With the unmodified hook, run it `--foreground` against a local `http.server` receiver that stores request bodies, with `load_secrets` fed a fixed fake set (`{"s3cr3t-value-123456": "FAKE_SECRET"}` through a pre-written cache file in a temp `XDG_RUNTIME_DIR`). Save the received bodies as `fixtures/lunary-baseline.json`.
- [ ] **Step 2: Write the failing test** `test_lunary_output_unchanged_after_redaction_move`: same run, assert received bodies `==` `lunary-baseline.json`; and `test_redact_replaces_value_and_base64`: `redact("x s3cr3t-value-123456 y")` contains `[REDACTED:FAKE_SECRET]` and not the value, same for its base64 form. Add the string `s3cr3t-value-123456` to one tool output in the fixture so the baseline proves redaction.
- [ ] **Step 3: Run.** `~/.local/share/claude-phoenix/venv/bin/pytest ~/.claude/hooks/tests/test_redact_move.py -v`. Expected: FAIL, `No module named claude_export_redact`.
- [ ] **Step 4: Move the code.** Cut the redaction block into `claude_export_redact.py` unchanged (constants, `_doppler`, `_fetch_secrets`, `load_secrets`, `redact`, `SecretsUnavailable`); `log` calls go through `set_logger`. In `lunary-export.py` add `sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))` and `from claude_export_redact import redact, load_secrets, SecretsUnavailable`, and call `set_logger(log)`. Back up the hook first as `lunary-export.py.bak-20261226-redact-move`.
- [ ] **Step 5: Run.** Same command. Expected: 2 passed. Then one real check: `tail -3 ~/.local/state/claude-lunary/export.log` after the next Stop shows no error.

### Task 4: Transcript to span records

**Files:**
- Create: `~/.claude/hooks/phoenix_export/__init__.py`, `~/.claude/hooks/phoenix_export/spans.py`
- Test: `~/.claude/hooks/tests/test_spans.py`

**Interfaces:**
- Consumes: `claude_export_redact.redact`; `DUPLICATE_SPAN` from Task 2.
- Produces:
  - `SpanRecord` dataclass: `trace_id: str` (32 hex), `span_id: str` (16 hex), `parent_id: str | None`, `name: str`, `kind: str` (`AGENT` | `LLM` | `TOOL`), `start: str`, `end: str` (ISO timestamps from the transcript), `ok: bool`, `status_message: str`, `attributes: dict[str, str | int | list[str]]`.
  - `Mapper(cfg: dict, redact: Callable[[str], str])` with `feed(line: dict, st: dict, session: str, is_main: bool, parent: tuple[str, str] | None) -> None`, `finish(st: dict, final: bool) -> None` and `records: list[SpanRecord]`. `st` is JSON-serialisable and carries open pieces between runs. `final=True` (SessionEnd) closes whatever is open with the last timestamp seen and sets `metadata` key `cut_short` to `true`.
  - `ids(kind: str, *parts: str) -> tuple[str, str]` returning `(uuid hex, first 16 hex)` from `uuid5(NS, ":".join((kind, *parts)))` with `NS = 6c1d7e0a-5b2f-4c53-9d0e-2f1a7c9b4e11` (the Lunary hook's namespace).

Mapping (attribute names from `openinference.semconv.trace`): root `AGENT` span named `claude-code` per turn with `input.value`, `output.value`, `session.id`, `user.id`, `tag.tags` = `[basename(cwd)]`, `metadata` = JSON of `cwd`, `gitBranch`, `version`, `entrypoint`; trace id = `ids("turn", session, uuid)[0]`, span id = `ids("turn", session, uuid)[1]`. `LLM` span per message id (`ids("llm", message_id)`), name = model, `llm.model_name`, `llm.provider` = `anthropic`, `llm.input_messages.{i}.message.role/content`, `llm.output_messages.0.message.*` including tool calls, `llm.token_count.prompt` = input + cache read + cache creation, `llm.token_count.completion`, `llm.token_count.prompt_details.cache_read`, `llm.token_count.prompt_details.cache_write`, `metadata` with `stopReason` and `effort`. `TOOL` span per tool-use id (`ids("tool", tool_use_id)`), `tool.name`, `input.value`, `output.value`, `ok=False` when `is_error`. Subagent: `AGENT` span named `subagent`, parent = the turn's span, in the turn's trace.

- [ ] **Step 1: Write the failing tests** (fixture from Task 3, `redact` = a fake that replaces `s3cr3t-value-123456`):
  - `test_turn_becomes_one_trace`: all records of the first turn share one `trace_id`; exactly one has `parent_id is None`, kind `AGENT`, name `claude-code`, `attributes["session.id"] == session`.
  - `test_ids_match_lunary`: root `trace_id == uuid.UUID(lunary_rid("turn", session, first_uuid)).hex`.
  - `test_llm_tokens`: `llm.token_count.prompt == input + cache_read + cache_creation` for the fixture's first response.
  - `test_failed_tool_is_error`: the failed tool's record has `ok is False` and its output in `status_message` or `output.value`.
  - `test_every_string_is_redacted`: no attribute value in any record contains `s3cr3t-value-123456`.
  - `test_clip`: a 3 MB tool output yields `len(attributes["output.value"].encode()) <= 262144 + 64` and ends with `bytes kept]`.
  - `test_open_tool_is_held`: feeding lines up to a tool call without its result, then `finish(st, final=False)`, yields no record for that tool and none for the root; feeding the rest in a second `Mapper` with the same `st` yields both, with the same ids.
  - `test_final_closes_open_pieces`: `finish(st, final=True)` yields the held records with `cut_short`.
  - `test_unknown_shapes_are_skipped`: lines with string content, an image block, no `message`, and `{"type": "system"}` raise nothing and the surrounding turn still yields its root.
  - `test_same_lines_same_records`: two fresh runs over the fixture produce equal record lists.
- [ ] **Step 2: Run.** `pytest ~/.claude/hooks/tests/test_spans.py -v`. Expected: FAIL, no module `phoenix_export.spans`.
- [ ] **Step 3: Implement `spans.py`.** Port the control flow of `Exporter.handle`, `flush_group` and `close_turn` from `lunary-export.py`; the difference is that a record is emitted only when its end is known, and the root only at `finish`. If `DUPLICATE_SPAN` is `replaced`, the root may be emitted again when the turn's text changed; if `ignored`, emit it once and remember that in `st`.
- [ ] **Step 4: Run.** Expected: 10 passed.

### Task 5: Delivery, confirmation, state and the hook entry

**Files:**
- Create: `~/.claude/hooks/phoenix_export/delivery.py`, `~/.claude/hooks/phoenix-export.py`
- Test: `~/.claude/hooks/tests/test_delivery.py`

**Interfaces:**
- Consumes: `SpanRecord`, `Mapper` (Task 4); `READBACK` (Task 2); `redact`, `SecretsUnavailable` (Task 3).
- Produces:
  - `send(records: list[SpanRecord], cfg: dict) -> bool`: converts to `ReadableSpan` (resource `openinference.project.name` = `cfg["project"]`, `openinference.span.kind` attribute from `kind`), exports in batches of at most 40 spans or 600000 bytes, returns `True` only when every batch returned `SpanExportResult.SUCCESS`.
  - `missing(sent: dict[str, list[str]], cfg: dict) -> set[str]`: span ids from `sent` (`{trace_id: [span_id]}`) that Phoenix does not hold, using the `READBACK` request. Raises `OSError` when Phoenix cannot be asked.
  - `run(hook: dict, cfg: dict) -> None`: one export pass for `hook["session_id"]` / `hook["transcript_path"]` / `hook["hook_event_name"]`.
  - State file `~/.local/state/claude-phoenix/<session>.json`: `{"offset", "st", "unconfirmed": {"offset_before", "st_before", "sent"} | null, "subagents": {...}}`. Log `~/.local/state/claude-phoenix/export.log`.
  - Metrics file path `cfg["metrics_file"]` (default `/var/lib/node_exporter/textfile_collector/claude_phoenix_export.prom`), written in place: `claude_phoenix_export_last_success_timestamp_seconds`, `claude_phoenix_export_pending_bytes`, `claude_phoenix_export_oldest_pending_timestamp_seconds` (0 when nothing is pending). A write failure is logged and ignored.
  - Config `~/.config/claude-phoenix/config.json`: `enabled`, `endpoint`, `api_key`, `project`, `user_id`, `max_field_bytes`, `timeout_seconds` (15), `metrics_file`.

`run` in order: take an exclusive non-blocking `fcntl` lock on `<session>.lock` (already held: exit quietly); if `unconfirmed` is set, call `missing`; any missing: restore `offset_before`/`st_before`; none missing: clear it and record success. Then read new lines, map, `send`. On success store the new offset with `unconfirmed` filled; on failure keep the old offset. On SessionEnd, after a successful send wait 5 seconds and confirm once in the same pass. A turn whose export fails is not retried within the pass.

Two behaviours carried over from the Lunary hook's `run()`: a session with no state file whose transcript already has content starts at the offset of its last prompt (port `last_prompt_offset`), not at byte 0; and subagent transcripts (`<session>/subagents/*.jsonl`) are read with their own offsets under `subagents`, mapped with `is_main=False` and `parent` = the ids of the turn that was open when the subagent started.

`phoenix-export.py`: shebang `~/.local/share/claude-phoenix/venv/bin/python` (absolute path), reads hook JSON on stdin, forks and returns immediately unless `--foreground`; only the child imports `phoenix_export.delivery`.

- [ ] **Step 1: Write the failing tests** against a fake Phoenix (`http.server` thread: `POST /v1/traces` decodes `ExportTraceServiceRequest` and stores span ids, answers a status the test sets; the read-back route answers from the store):
  - `test_success_leaves_unconfirmed`: after one `run`, state has the new offset and `unconfirmed["sent"]` lists every sent span id.
  - `test_next_run_confirms`: a second `run` with no new lines clears `unconfirmed` and writes a non-zero `last_success` metric.
  - `test_lost_spans_are_resent`: empty the fake's store, run again: the same span ids arrive again and state ends unconfirmed at the same offset as before.
  - `test_server_error_keeps_position`: fake answers 503: offset unchanged, `pending_bytes > 0`, `oldest_pending > 0`.
  - `test_401_and_403_are_failures`: for each status: offset unchanged, exactly one POST made in the pass.
  - `test_secrets_unavailable_sends_nothing`: `redact` raising `SecretsUnavailable`: zero POSTs, offset unchanged.
  - `test_locked_session_is_skipped`: with the lock held by the test, `run` returns and makes zero POSTs.
  - `test_oversized_turn_is_split`: a turn with 100 tool calls arrives in at least 3 POSTs, all span ids present.
  - `test_session_in_progress_starts_at_last_prompt`: no state file, a transcript with three turns: only the third turn's spans are sent.
  - `test_subagent_spans_join_the_turn`: with the fixture's subagent file present, its spans arrive with the parent turn's trace id.
  - `test_hook_returns_fast`: running `phoenix-export.py` as a subprocess with a fake endpoint that sleeps 5 s returns in under 1 s.
- [ ] **Step 2: Run.** `pytest ~/.claude/hooks/tests/test_delivery.py -v`. Expected: FAIL, no module `phoenix_export.delivery`.
- [ ] **Step 3: Implement** `delivery.py` and `phoenix-export.py`. Timestamps: ISO string to integer nanoseconds. `ReadableSpan` takes `context=SpanContext(trace_id=int(hex,16), span_id=int(hex,16), is_remote=False, trace_flags=TraceFlags(1))` and `parent=` the same for the parent.
- [ ] **Step 4: Run.** Expected: 11 passed. Then the whole suite: `pytest ~/.claude/hooks/tests -v`, all passed.

### Task 6: Install the hook and verify live

**Files:**
- Create: `~/.config/claude-phoenix/config.json` (0600)
- Modify: `~/.claude/settings.json` (Stop and SessionEnd hook lists)

**Interfaces:**
- Consumes: everything from Tasks 2 to 5.

- [ ] **Step 1: Write the config** with a script that reads the key on stdin (`doppler secrets get PHOENIX_CLAUDE_CODE_API_KEY ... --plain | python write-config.py`), sets `endpoint` `https://phoenix.el-jefe.me/v1/traces`, `project` `claude-code`, `user_id` copied from `~/.config/claude-lunary/config.json`, `max_field_bytes` 262144, `enabled` true; file mode 0600. Verify: `stat -c %a ~/.config/claude-phoenix/config.json` prints `600`.
- [ ] **Step 2: Hand the user one command** for the metrics file: `! sudo install -o maxjeffwell -g maxjeffwell -m 644 /dev/null /var/lib/node_exporter/textfile_collector/claude_phoenix_export.prom`. Continue without it if declined; the hook only logs the failed write.
- [ ] **Step 3: Foreground run on a finished session.** Pick a transcript of an ended session; run `phoenix-export.py --foreground` with hook JSON for it (`hook_event_name: SessionEnd`). Expected in `export.log`: one line with the number of spans sent and `confirmed`. In Phoenix, project `claude-code` shows the session with one trace per turn; open one and check the tool spans carry input and output.
- [ ] **Step 4: Redaction check on live data.** Through the Phoenix API, fetch the spans just sent and search every attribute value for each Doppler secret value using `claude_export_redact.load_secrets()`'s pattern. Expected: 0 matches. Print only the count.
- [ ] **Step 5: Register the hook.** Back up `settings.json` as `settings.json.bak-20261226-phoenix`; add `"$HOME/.claude/hooks/phoenix-export.py"` with `timeout: 10` after the Lunary entry in both the Stop and SessionEnd lists. Verify: `python3 -c "import json;json.load(open('/home/maxjeffwell/.claude/settings.json'))"` exits 0.
- [ ] **Step 6: Verify on the next real turn.** After one turn in a new session: `export.log` has a line for it, the trace is in Phoenix, and `~/.local/state/claude-lunary/export.log` shows the Lunary export of the same turn succeeded.

### Task 7: Gateway tracing module

**Files:**
- Create: `shared-ai-gateway/tracing.js`, `shared-ai-gateway/tracing.test.js`
- Modify: `shared-ai-gateway/package.json`, `package-lock.json`

**Interfaces:**
- Produces (all exports of `tracing.js`):
  - `initTracing({ endpoint, apiKey, project, exporter, register }) -> boolean`: `false` and inert when `endpoint` or `apiKey` is missing. `exporter` overrides the OTLP exporter (tests). Batch processor with `maxQueueSize: 2048`.
  - `isTracingConfigured() -> boolean`
  - `startChatSpan({ traceId, app, userId, threadId, input, cached }) -> ChatSpan | null`: `traceId` is the UUID the gateway already generates; the span's OTel trace id is that UUID without dashes. Kind `AGENT`, name `` `${app || 'gateway'}-chat` ``, attributes `input.value`, `session.id` (only when `threadId`), `user.id` (only when `userId`, as string), `tag.tags` = `[app, 'gateway']`, `metadata` = JSON `{ app, source: 'shared-ai-gateway', cached }`. Values over 262144 bytes are clipped.
  - `ChatSpan.traceparent() -> string` (`00-<trace id>-<span id>-01`), `ChatSpan.end({ output, usage, backend, model })`, `ChatSpan.fail(error)`. Each ends the span exactly once; later calls do nothing.
  - `shutdownTracing() -> Promise<void>`: flush, at most 3 seconds.
  - `exportFailures`: prom-client `Counter` `ai_gateway_phoenix_export_failures_total`, incremented once per failed export call.

- [ ] **Step 1: Install packages.** `npm install @opentelemetry/api @opentelemetry/sdk-trace-node @opentelemetry/sdk-trace-base @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources @arizeai/openinference-semantic-conventions`. Then `npm audit --omit=dev`: record the count before and after in the commit message; it must not rise in the critical or high rows.
- [ ] **Step 2: Write the failing tests** (`node --test`, `InMemorySpanExporter`):
  - `unconfigured is inert`: `initTracing({})` is `false`; `startChatSpan({...})` is `null`.
  - `span carries the conversation`: after `end({ output: 'hi', usage: { prompt_tokens: 3, completion_tokens: 2 }, backend: 'groq', model: 'm' })` the exported span has `openinference.span.kind` `AGENT`, `input.value`, `output.value` `hi`, `session.id`, `llm.token_count.prompt` 3, `llm.token_count.completion` 2, and `metadata` containing `groq`.
  - `trace id is the gateway's run id`: exported `traceId === uuid.replaceAll('-', '')`.
  - `traceparent matches the span`: equals `` `00-${traceId}-${spanId}-01` `` of the exported span.
  - `fail marks an error`: status code ERROR, exception message recorded.
  - `end twice exports once`.
  - `missing thread and odd inputs`: `threadId` undefined, `userId` a number, `input` undefined: a span is exported, no `session.id`, `user.id` is a string.
  - `long input is clipped`: a 1 MB input exports at most 262144 bytes plus the marker.
  - `failing exporter never throws and is counted`: an exporter whose `export` reports FAILED: 5000 start/end cycles complete, `exportFailures` is above 0, and the processor's queue never exceeds 2048.
- [ ] **Step 3: Run.** `node --test tracing.test.js`. Expected: FAIL, cannot find `./tracing.js`.
- [ ] **Step 4: Implement `tracing.js`.** Do not register a global provider or any instrumentation. The provider's `idGenerator` returns the pending `traceId` for the next `generateTraceId()` call (set synchronously inside `startChatSpan`), random otherwise. Wrap the real exporter to count failures.
- [ ] **Step 5: Run.** `npm test`. Expected: the 34 existing tests and the 9 new ones pass.
- [ ] **Step 6: Commit** `feat: Phoenix tracing module (not wired yet)`.

### Task 8: Wire the gateway and deploy

**Files:**
- Modify: `shared-ai-gateway/server.js` (chat handler around lines 2054 to 2220; the OpenAI calls at about 650 to 700; the local-model call; SIGTERM handler at 3019)
- Modify: `shared-ai-gateway/k8s/deployment.yaml`, `shared-ai-gateway/k8s/litellm.yaml` (comment only)

**Interfaces:**
- Consumes: Task 7's exports; `PHOENIX_API_KEY` in `ai-gateway-credentials` (Task 1).

- [ ] **Step 1: Start-up and shutdown.** Call `initTracing({ endpoint: process.env.PHOENIX_COLLECTOR_HTTP_ENDPOINT, apiKey: process.env.PHOENIX_API_KEY, project: process.env.PHOENIX_PROJECT_NAME || 'litellm' })` once at start and log whether it is on. Call `await shutdownTracing()` in the SIGTERM handler before exit.
- [ ] **Step 2: Chat handler.** Beside each existing Lunary call, without removing it: `startChatSpan` where `startTrace` is called; `span?.end(...)` where `endTrace` is; `span?.fail(error)` where `errorTrace` is. In the semantic-cache-hit branch: `startChatSpan({ ..., cached: 'semantic' })?.end({ output: hit.response, model: hit.model, backend: 'semantic-cache' })`.
- [ ] **Step 3: Pass the context to LiteLLM.** Add `traceparent` to the options object that already carries `lunaryMetadata` (`callGroq`, `chatInference`, `callOvmsLlm`, `callLocalLlm`), and send it as a request header on every call whose base URL is LiteLLM (OpenAI SDK: second argument `{ headers: { traceparent } }`; `localLlm.js`: the fetch headers). Do not send it to non-LiteLLM backends.
- [ ] **Step 4: Test.** Add to `localLlm.test.js` (or the nearest existing test of the LiteLLM call path) `forwards traceparent to LiteLLM`: with a stub server, the received request has the header value passed in options. Run `npm test`: all pass.
- [ ] **Step 5: Deployment.** In `k8s/deployment.yaml` add env `PHOENIX_COLLECTOR_HTTP_ENDPOINT` = `http://phoenix.phoenix.svc.cluster.local:6006/v1/traces`, `PHOENIX_PROJECT_NAME` = `litellm`, `PHOENIX_API_KEY` from `ai-gateway-credentials` key `PHOENIX_API_KEY`. In `k8s/litellm.yaml` rewrite the "trial" comment above the callbacks: both receive everything until Lunary is removed.
- [ ] **Step 6: Commit, push, roll out** following the pattern of commit `d9f123e` (`git show d9f123e --stat`) for how the new image tag reaches `k8s/deployment.yaml`. Verify: both gateway pods Ready, log line says tracing is on.
- [ ] **Step 7: Verify live.** Send one chat request through the gateway with `app` set to an app routed to `local-llama` and a `threadId`. In Phoenix project `litellm`: one trace whose root is `<app>-chat` with `litellm_proxy_request` as its child; the session view shows the thread. In Lunary: the same request appears as before. `ai_gateway_phoenix_export_failures_total` is 0.

### Task 9: Probes, alerts and backup coverage

**Files:**
- Create: `helm-charts/monitoring/templates/phoenix-alerts.yaml`
- Modify: `helm-charts/monitoring/templates/blackbox-probes.yaml` (the `http-ops-auth` target list that holds the Lunary entries), `helm-charts/monitoring/templates/blackbox-probes-home.yaml`
- Modify if needed: `k8s/backups/pg-ha-dump-restore-test.yaml`

**Interfaces:**
- Consumes: metric names from Tasks 5 and 7.

- [ ] **Step 1: Probes.** Add `https://phoenix.el-jefe.me/healthz` to the `http-ops-auth` group (403 from outside is healthy) with a dated comment, and the same URL to an HTTP probe in `blackbox-probes-home.yaml` expecting 200 (follow the nearest existing HTTP home probe; add one if the file has only DNS probes).
- [ ] **Step 2: Write `phoenix-alerts.yaml`** as a `PrometheusRule` (structure of `pg-ha-alerts.yaml`, label `release: prometheus`), group `phoenix`:
  - `PhoenixDown`: `kube_deployment_status_replicas_available{namespace="phoenix",deployment="phoenix"} < 1` for 5m, critical.
  - `PhoenixGatewayExportFailing`: `increase(ai_gateway_phoenix_export_failures_total[15m]) > 0` for 15m, warning.
  - `PhoenixChatExportStuck`: `claude_phoenix_export_pending_bytes > 0 and (time() - claude_phoenix_export_oldest_pending_timestamp_seconds) > 86400`, warning. Description names `~/.local/state/claude-phoenix/export.log`.
  - `PhoenixLiteLLMCallbackFailing`: from LiteLLM's logs through the Loki ruler. First confirm the stream selector with one Loki query for the litellm pods; then follow the definition behind the live rule `monitoring/log-pipeline-alerts` (`grep -rn log-pipeline-alerts helm-charts/monitoring k8s`). Expression: `sum(count_over_time({<selector>} |~ "(?i)(arize|phoenix|otlp|opentelemetry)" |~ "(?i)(failed to export|exception|error)" [15m])) > 0` for 15m, warning.
  - `PhoenixDatabaseLarge`: query Prometheus for a per-database size series for `phoenix` (`pg_database_size_bytes{datname="phoenix"}`). If it exists: alert above 5 GiB for 1h, warning. If no exporter provides it, do not build one: leave the rule out, and report that to the user as an open item.
- [ ] **Step 3: Lint.** `helm template monitoring helm-charts/monitoring -n monitoring > /dev/null` exits 0, and the rendered `phoenix-alerts` passes `promtool check rules`.
- [ ] **Step 4: Backups.** Confirm `phoenix` is covered: the Patroni base backup is cluster-wide (state the evidence), and `k8s/backups/pg-ha-dump-restore-test.yaml` lists or discovers databases. If it uses a fixed list without `phoenix`, add it.
- [ ] **Step 5: Commit, push, and apply** the monitoring chart with `helm upgrade --reset-values` (check `velero get backup | grep InProgress` first; the release has PVC-backed pods). Verify: `kubectl -n monitoring get prometheusrule phoenix-alerts`; in Prometheus every rule is `health: ok`; the two probes report `probe_success 1`.
- [ ] **Step 6: Prove one alert fires.** Temporarily write the metrics file with `pending_bytes 1` and an `oldest_pending` 2 days old; confirm `PhoenixChatExportStuck` goes pending/firing in Prometheus; let the next hook run overwrite the file and confirm it clears.

### Task 10: Parity comparison

**Files:**
- Create: `scripts/phoenix-lunary-compare.py`, `scripts/test_phoenix_lunary_compare.py`
- Create: `docs/runbooks/phoenix-parity-check.md`

**Interfaces:**
- Produces: `compare(lunary: list[dict], phoenix: list[dict]) -> dict` (pure): input rows `{"id": hex, "kind": "turn"|"llm"|"tool"|"gateway", "day": "YYYY-MM-DD", "sender": "claude-code"|"gateway", "end": iso}`; output `{"by_day": {day: {sender: {kind: [lunary_count, phoenix_count]}}}, "only_lunary": [...], "only_phoenix": [...], "changed_after_send": [...]}`. `changed_after_send` holds turns present in both whose end time differs (the spec's known difference); they are not in either `only_` list.
- CLI: `phoenix-lunary-compare.py --since YYYY-MM-DD`; reads Lunary rows from `ssh m920s sudo -u postgres psql -d lunary` (read-only query on `run`) and Phoenix rows from the same host and database `phoenix` (tables `spans`, `traces`); prints the per-day table and the first 20 ids of each list; exit code 1 when either `only_` list is non-empty.

- [ ] **Step 1: Write the failing tests:** `test_matching_sets_are_clean`, `test_missing_in_phoenix_is_listed`, `test_end_time_difference_is_not_a_miss`, `test_counts_group_by_day_sender_kind`, with literal rows.
- [ ] **Step 2: Run.** `~/.local/share/claude-phoenix/venv/bin/pytest scripts/test_phoenix_lunary_compare.py -v`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement.** Lunary id to hex: UUID without dashes for turns and gateway traces; first 16 hex digits for llm and tool runs (they are span ids in Phoenix). Only rows created after the hook was registered and after the gateway rollout are compared (`--since`).
- [ ] **Step 4: Run.** Expected: 4 passed. Then a live run with `--since` today: the table prints; investigate any `only_` entry before going on.
- [ ] **Step 5: Runbook and commit.** The runbook says how to run it, what the three lists mean, and that parity is the user's call after at least three days. Commit `feat: Phoenix/Lunary parity comparison`.
- [ ] **Step 6: Hand over.** Tell the user the date overlap started, how to run the comparison, and that Lunary's removal waits for their word. Update the memory note `project_phoenix_trial_beside_lunary_2026_12_26.md` to the new status.
