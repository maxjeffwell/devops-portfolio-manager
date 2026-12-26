# Phoenix parity check (before Lunary is removed)

Since 2026-12-26T16:20 UTC everything that reaches Lunary is also sent to Phoenix:

| Sender | To Lunary | To Phoenix |
|---|---|---|
| Claude Code chats (marmoset) | `~/.claude/hooks/lunary-export.py` | `~/.claude/hooks/phoenix-export.py`, project `claude-code` |
| AI gateway chat requests | `shared-ai-gateway/lunary.js` | `shared-ai-gateway/tracing.js`, project `litellm` |
| LiteLLM model calls | callback `lunary` | callback `arize_phoenix`, project `litellm` |

Design: `docs/superpowers/specs/2026-12-26-phoenix-parity-design.md`.

## Run the comparison

```bash
scripts/phoenix-lunary-compare.py --since 2026-12-26T16:20
```

It reads both databases on the Patroni leader over ssh (read-only) and exits 1 when
something is in one system and not the other. `--settle N` ignores the last N minutes
(default 15), because a chat turn reaches Phoenix only when it has ended.

## Reading the output

- **Count table:** per day, sender and kind. `litellm` and `gateway-cached` are count
  only: those records have no id in common. `gateway-cached` exists only in Phoenix
  (Lunary never got a trace for a semantic-cache hit).
- **In Lunary, not in Phoenix:** the list that matters. Look at
  `~/.local/state/claude-phoenix/export.log` on marmoset for chats, and at the metric
  `ai_gateway_phoenix_export_failures_total` and the gateway log for gateway requests.
  A turn interrupted mid-tool appears in Phoenix at the next prompt or at session end.
- **In Phoenix, not in Lunary:** check `~/.local/state/claude-lunary/export.log`.
- **Turns whose end changed after they were sent:** Phoenix keeps the first copy of a
  span and Lunary the last. Expected now and then, not a parity failure.

## Known differences that are not failures

- In Phoenix, LiteLLM's spans sit under the gateway's span in one trace. Lunary never
  linked them (0 of 850 model runs had a parent before 2026-12-26).
- A subagent is attached to the turn it started in (by time). Lunary attached it to
  the turn that was open when the hook ran.

## When is parity confirmed

After at least three days of overlap with a clean comparison, and after the user has
looked at a chat session and a gateway conversation in `https://phoenix.el-jefe.me`.
Removing Lunary is a separate job and starts only on the user's word.

## Alerts

`helm-charts/monitoring/templates/phoenix-alerts.yaml`: PhoenixDown,
PhoenixSpanIngestFailing, PhoenixInsertsBlocked, PhoenixGatewayExportFailing,
PhoenixLiteLLMCallbackSilent, PhoenixChatExportStuck, PhoenixChatExportMetricsMissing,
PhoenixDatabaseLarge.

Not covered: Phoenix rejecting LiteLLM's spans (a revoked key), and the hook not starting at all
(a broken virtualenv shows as a hook error in Claude Code itself, not as an alert).

The hook's metrics file must exist and belong to the user (the directory is root's):

```bash
sudo install -o maxjeffwell -g maxjeffwell -m 644 /dev/null /var/lib/node_exporter/textfile_collector/claude_phoenix_export.prom
```
