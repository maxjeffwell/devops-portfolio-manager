# Phoenix parity with Lunary: design

Date: 2026-12-26. Status: awaiting approval.

## Intent

Arize Phoenix replaces Lunary as the one place LLM activity is recorded. Lunary has no
upstream any more (last upstream commit 2025-01-08) and carries 82 vulnerable packages
that will not be patched.

The work is three jobs, in this order (user, 2026-12-26):

1. **Parity** (this document): everything that reaches Lunary today also reaches Phoenix.
2. **Remove Lunary**: its own design, after parity is confirmed.
3. **New uses**: prompt management and agent improvement. Its own design, after removal.

## Where things stand

Phoenix 23.3.0 runs in namespace `phoenix` (`k8s/phoenix/phoenix.yaml`, ArgoCD app
`phoenix`), one stateless replica, data in the Patroni database `phoenix`, reachable at
`https://phoenix.el-jefe.me` from home and the tailnet only, with its own login.

Three senders feed Lunary. Share is of Lunary's 8,400 runs.

| Sender | Where | Share | Reaches Phoenix today |
|---|---|---|---|
| Claude Code chat export hook | marmoset, `~/.claude/hooks/lunary-export.py` | about 89 % | no |
| LiteLLM callback | `shared-ai-gateway/k8s/litellm.yaml` | 867 model calls | yes (callback `arize_phoenix`, project `litellm`) |
| AI gateway parent traces and chat threads | `shared-ai-gateway/lunary.js`, called from `server.js` | 57 parent traces | no |

Lunary's prompt templates, datasets, evaluators, checklists and feedback are all empty.
Only tracing has to carry over.

Tested 2026-12-26: a request sent to LiteLLM with a `traceparent` header arrives in
Phoenix under that trace id, and LiteLLM's top span (`litellm_proxy_request`) has the
header's span id as its parent.

## Goals

- Every chat turn, model response, tool call and subagent that the hook sends to Lunary
  is also in Phoenix, with the same content and the same redaction.
- Every gateway request that produces a parent trace in Lunary produces a span in
  Phoenix, with LiteLLM's spans nested under it in the same trace.
- Conversations stay grouped: a Claude Code session and a gateway chat thread each
  appear as one Phoenix session.
- Phoenix, and each sender's path into it, cannot stop silently.
- Lunary keeps receiving everything, unchanged, until the user says parity is confirmed.

## Non-goals

- Moving Lunary's history into Phoenix. A dump of the `lunary` database is kept in the
  removal job; Phoenix starts fresh.
- Removing or changing anything of Lunary's (job 2). That includes the dashboard link,
  the LLM map on the orchestration platform, the Lunary probes, DNS records and secrets.
- Prompt management, evaluations, datasets, annotations (job 3).
- Cost figures for Claude models. Lunary shows none today.
- Reissuing the Patroni CA. Phoenix's `sitecustomize.py` workaround stays.
- More than one Phoenix replica.

## Anti-goals

- A Doppler secret value stored in Phoenix. The user's rule of 2026-12-18 ("don't store
  doppler secrets in the chats") applies to Phoenix exactly as it does to Lunary.
- A chat that is slowed down or blocked by the export, or a gateway request that fails
  or slows because Phoenix is down.
- Lost chat turns when Phoenix is unreachable.
- Each model call recorded twice in Phoenix.
- Phoenix reachable from the public internet, or TLS verification weakened anywhere.

## Constraints

- GitOps: cluster changes go through `devops-portfolio-manager` and
  `shared-ai-gateway`, committed to `main`. Secrets live in Doppler `portfolio/prd` and
  arrive through ExternalSecrets. No secret value on a command line or in chat output.
- Phoenix's NetworkPolicy admits only Traefik and `default/app=litellm` on port 6006.
- marmoset reaches Phoenix through the tailnet record for `phoenix.el-jefe.me`.
- The export must not depend on Patroni or the cluster to keep chats working: when
  Phoenix is down the hook waits and catches up.
- No Anthropic API key exists. Test LiteLLM with `local-llama` or `groq-llama`.

## Approaches

**A. Phoenix's JSON span endpoint for both senders.** No new dependencies; the hook
stays standard-library Python and the gateway keeps `fetch`. A whole batch is rejected
when one span in it is a duplicate, so retries need care, and trace nesting is done by
hand.

**B. OpenTelemetry libraries in both senders (chosen by the user).** The standard route
into Phoenix, with trace context carried by the libraries. Costs: the hook needs a
virtualenv on marmoset, and the gateway gains a handful of packages.

**C. JSON for the hook, OpenTelemetry for the gateway.** Rejected: two mechanisms to
maintain for one job.

## Design

### 1. Claude Code export hook (marmoset)

A new hook, `~/.claude/hooks/phoenix-export.py`, registered for Stop and SessionEnd
beside the existing Lunary hook. Each has its own state, so one failing does not hold
back the other. The Lunary hook's behaviour does not change; its only edit is the
redaction move described below.

- **Runtime:** a virtualenv owned by the hook (for example
  `~/.local/share/claude-phoenix/venv`) holding the OpenTelemetry SDK, the OTLP HTTP
  exporter and the OpenInference semantic-convention constants. Versions pinned in a
  requirements file kept beside the hook.
- **Speed:** as today, the hook forks and returns at once. The OpenTelemetry imports
  happen only in the detached child.
- **Config** `~/.config/claude-phoenix/config.json` (mode 0600): endpoint
  `https://phoenix.el-jefe.me/v1/traces`, API key, project name `claude-code`, user id,
  `max_field_bytes` 262144, `enabled`. **State** `~/.local/state/claude-phoenix/`.
- **Key:** a Phoenix system API key named `claude-code-export`, also stored in Doppler
  as `PHOENIX_CLAUDE_CODE_API_KEY` so the redactor hides it like every other secret.
- **Redaction:** the existing `redact()`, secret loading and secret cache move out of
  `lunary-export.py` into one module that both hooks import, so the two can never
  drift. The Lunary hook is edited only to import it. Before and after that edit, run
  the Lunary hook in the foreground over the same recorded transcript against a local
  dummy receiver and require identical output. Every string that becomes a span
  attribute passes through `redact()`. It stays fail-closed: no secret values available
  means nothing is exported and the read position does not move. The shared module must
  outlive job 2, so it does not live inside the Lunary hook's file.

Mapping, with OpenInference attribute names:

| Transcript | Phoenix |
|---|---|
| Session | `session.id` on every span of the session |
| Turn (a prompt and everything done to answer it) | one trace; root span kind `AGENT`, name `claude-code`, `input.value` = prompt, `output.value` = final reply |
| Model response | child span kind `LLM`: `llm.model_name`, `llm.provider` = `anthropic`, input and output messages, token counts including cache read and cache write, stop reason and effort in metadata |
| Tool call | child span kind `TOOL`: `tool.name`, full input and output (clipped at `max_field_bytes`), error status when the tool failed |
| Subagent | span kind `AGENT`, name `subagent`, under the turn that started it, with its own LLM and tool children |
| Working directory, git branch, version, entrypoint | metadata on the root span; directory name also as a tag |
| User | `user.id` |

- **Times and ids:** spans carry the transcript's own timestamps, not the time of
  export. Trace and span ids are derived from the same stable keys the Lunary hook uses
  (session + message uuid, tool-use id, message id), so exporting the same lines twice
  produces the same ids.
- **Delivery:** the hook builds the spans for the new transcript lines, sends them with
  the OTLP exporter, and checks the result itself. It must not hand spans to a
  background batch processor that hides failures.
- **Accepted is not stored:** Phoenix answers 200 when spans are queued in memory and
  writes them to the database afterwards, so a Phoenix restart or a Patroni failover in
  between can drop them. The hook therefore confirms on its next run: state keeps the
  previous read position and the ids sent from it; the next run first asks Phoenix
  whether those spans exist (the system key may read), and if any is missing it goes
  back to the previous position and sends again. The position counts as final only
  once confirmed. SessionEnd gets the same check a short wait after sending, and
  anything still unconfirmed is picked up by the next session's first run.
- **A span is written once:** a turn's root span is sent at Stop, when the turn is
  complete, and is not sent again. Child spans are sent only when they have ended. A
  piece that is still open (a subagent still running in the background, a tool without
  its result) is held in state and sent by a later run, and it still nests under its
  turn because the ids are derived. Whatever is open at SessionEnd is closed with the
  last timestamp seen and marked as cut short. A session already in progress when the
  hook is installed starts at its current turn, as the Lunary hook did.
- **Known difference from Lunary:** if a turn's final text changes after Stop, Lunary
  shows the later text and Phoenix the first. The comparison script reports such turns
  separately; they are not parity failures.

To be confirmed by a test early in the plan: what Phoenix does with a span whose id it
already holds (expected: ignores it, without a second copy and without rejecting the
batch). The design above only needs "no second copy". If Phoenix replaces the span
instead, the root span may be re-sent and the known difference disappears.

### 2. AI gateway (`shared-ai-gateway`)

A new module `tracing.js` beside `lunary.js`. `lunary.js` and its calls stay as they
are until job 2.

- **Packages:** OpenTelemetry API, the Node trace SDK, the OTLP HTTP trace exporter and
  the OpenInference semantic conventions. Manual spans only. No auto-instrumentation:
  instrumenting the OpenAI client would record each model call a second time beside
  LiteLLM's span.
- **Export:** a batch processor sending to
  `http://phoenix.phoenix.svc.cluster.local:6006/v1/traces`, project `litellm` (the same
  project as LiteLLM's spans, since they share a trace), authenticated with a new
  Phoenix system key `ai-gateway` (Doppler `PHOENIX_GATEWAY_API_KEY`, through
  `ai-gateway-external-secret`). Unconfigured means tracing is off, as with
  `isLunaryConfigured()`.
- **Span per chat request:** kind `AGENT`, name `<app>-chat`, opened where
  `startTrace` is called and closed where `endTrace` / `errorTrace` are called.
  Attributes: `input.value` (last user message), `output.value`, `session.id` =
  `threadId` when given, `user.id`, tags `[app, "gateway"]`, metadata `app`, `source`,
  chosen backend, and token counts when the backend returned them.
- **Nesting:** the span's context is written as a `traceparent` header on every call
  the gateway makes to LiteLLM for that request.
- **Requests that never reach LiteLLM:** still get the gateway span, standing alone.
- **Semantic-cache hits:** today these send only thread messages to Lunary. Phoenix
  builds sessions from spans, so a cache hit gets a span too (same shape, metadata
  `cached: semantic`); otherwise it would vanish from the conversation.
- **Failure behaviour:** export errors are logged and counted, never thrown. The
  processor's queue is bounded. Spans are flushed on SIGTERM.
- **Metrics:** a prom-client counter for export failures, on the existing `/metrics`.
- **Network:** Phoenix's NetworkPolicy admits `default/app=shared-ai-gateway` on 6006;
  an egress rule for the gateway to Phoenix beside the existing Lunary one.

### 3. Phoenix itself

- **Retention:** unlimited, as Lunary has today. Stated explicitly in the manifest
  (`PHOENIX_DEFAULT_RETENTION_POLICY_DAYS=0`) so it is a recorded decision.
- **Manifest comments:** the header of `phoenix.yaml` and the comment in
  `litellm.yaml` call Phoenix a trial to be removed. Rewrite them to the new status.
- **Replicas:** stays at one, `Recreate`.

### 4. Nothing stops silently

- Phoenix up: an inside probe on its health endpoint, and
  `https://phoenix.el-jefe.me` added to the home-and-tailnet-only probe group (403 from
  outside is the healthy answer).
- Gateway: alert on the export-failure counter.
- LiteLLM: alert on callback failures to Phoenix, from its logs in Loki.
- Hook: alert when exported turns are pending for more than 24 hours. The hook records
  its last success and its backlog where the existing monitoring on marmoset can read it.
- Database: alert when `phoenix` grows past a size threshold, since retention is
  unlimited.
- Backups: confirm the `phoenix` database is inside the Patroni backups and that a
  restore test covers it.

### 5. Confirming parity

Both systems receive everything for at least three days. A comparison script, run on
request, counts per day and per sender what Lunary and Phoenix each hold (turns, model
responses, tool calls, gateway traces) and lists any id present in one and not the
other. Parity is confirmed when the user has seen a clean comparison and looked at a
chat session and a gateway conversation in the Phoenix UI. Job 2 starts on their word.

### 6. Steps the builder performs on the user's systems

Approval of this design covers these, done the way the trial was set up:

- Create two Phoenix system API keys (`claude-code-export`, `ai-gateway`) with a script
  that runs inside the Phoenix pod, uses the admin secret from the pod's environment,
  and prints only the key, piped straight into `doppler secrets set` on stdin. No key
  on a command line or in chat output. Dummy-value test of the pipe first.
- Write `~/.config/claude-phoenix/config.json` (0600) on marmoset from Doppler.
- Register the new hook in `~/.claude/settings.json` (backup first).
- Anything on marmoset that needs sudo is handed to the user as one command to run.

## Calls made by the designer, not decided by the user

- Projects: `claude-code` for chats, `litellm` for the gateway.
- A second hook beside the Lunary hook, and `tracing.js` beside `lunary.js`, in place of
  one sender writing to both.
- Unlimited retention with a size alert.
- Three days of overlap.
- A span for semantic-cache hits.
- One replica.
- The hook confirms on its next run that Phoenix stored what it sent, and re-sends if not.
- Redaction moves to a shared module; the Lunary hook is edited only to import it.
- A span is written once, so a turn whose final text changes after Stop shows the first
  text in Phoenix.

## Left to the builder

- Exact package versions, and the virtualenv's location and how it is created.
- How the shared redaction module is laid out.
- The mechanism for each alert, following the patterns already in
  `helm-charts/monitoring` (and remembering that monitoring chart commits go live only
  with `helm upgrade --reset-values`).
- Thresholds for the size and backlog alerts.
- Where the comparison script lives.
- The order of rollout, as long as the gateway change ships behind "unconfigured means
  off" and the secrets exist before the code that reads them.
