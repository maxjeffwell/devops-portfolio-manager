# Phoenix ingest behaviour probes (plan task 2)

Run 2026-12-26 from marmoset against Phoenix 23.3.0 (`https://phoenix.el-jefe.me`) with the
system key `claude-code-export`, script `~/.claude/hooks/tests/probe_phoenix.py`, throwaway
project `parity-probe` (deleted afterwards).

| Question | Answer |
|---|---|
| `DUPLICATE_SPAN`: a span id sent a second time with different content | **ignored**. The export answers SUCCESS, one copy is kept, and it holds the FIRST content. |
| `READBACK`: list a trace's spans | `GET /v1/projects/<project>/spans?trace_id=<32 hex>&limit=<n>` returns only that trace's spans; ids are at `data[].context.span_id`; `next_cursor` pages. `GET /v1/spans/<16 hex span id>` also works for one span. |
| `SESSION_OK`: two traces with the same `session.id` | **yes**: one session, two traces (`GET /v1/projects/<project>/sessions`). |

Consequences for the hook: a turn's root span is written once (first send wins), a re-send
after a lost batch is safe, and confirmation uses the `trace_id` filter (one request per trace).
A system API key may read and write spans but not delete a project (403); the admin secret can.
