# Phoenix: who sends to it, and what watches that

Phoenix (`https://phoenix.el-jefe.me`, tailnet only) is the only record of LLM activity
since 2026-12-30.

| Sender | How | Phoenix project |
|---|---|---|
| Claude Code chats (marmoset) | hook `~/.claude/hooks/phoenix-export.py` on Stop and SessionEnd | `claude-code` |
| AI gateway chat requests | `shared-ai-gateway/tracing.js` | `litellm` |
| LiteLLM model calls | callback `arize_phoenix` | `litellm` |

LiteLLM's spans sit under the gateway's span in one trace. A chat turn reaches Phoenix when
it has ended; the hook's log is `~/.local/state/claude-phoenix/export.log`.

## Alerts

`helm-charts/monitoring/templates/phoenix-alerts.yaml`: PhoenixDown,
PhoenixSpanIngestFailing, PhoenixInsertsBlocked, PhoenixGatewayExportFailing,
PhoenixLiteLLMCallbackSilent, PhoenixChatExportStuck, PhoenixChatExportMetricsMissing,
PhoenixDatabaseLarge.

Not covered: Phoenix rejecting LiteLLM's spans (a revoked key), and the hook not starting at all
(a broken virtualenv shows as a hook error in Claude Code itself, not as an alert). There is
no second copy of the data any more, so a silent gap in either case is not visible anywhere.

The hook's metrics file must exist and belong to the user (the directory is root's):

```bash
sudo install -o maxjeffwell -g maxjeffwell -m 644 /dev/null /var/lib/node_exporter/textfile_collector/claude_phoenix_export.prom
```
