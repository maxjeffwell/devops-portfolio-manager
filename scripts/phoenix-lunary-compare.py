#!/usr/bin/env python3
"""Does Phoenix hold everything Lunary holds? (parity check before Lunary is removed)

Both systems receive the same Claude Code chats and AI gateway requests. Their ids are
related by construction (see ~/.claude/hooks/phoenix_export/spans.py and
shared-ai-gateway/tracing.js):

  Lunary run UUID without dashes      = Phoenix trace id   (chat turns, gateway requests)
  first 16 hex digits of the run UUID = Phoenix span id    (model responses, tool calls, subagents)

LiteLLM's own runs/spans and the gateway's semantic-cache hits have no shared id, so
they are only counted.

usage:  scripts/phoenix-lunary-compare.py --since 2026-12-26T17:00
        --since   start of the overlap, UTC (date or date+time)
        --settle  ignore the last N minutes (default 15): a turn reaches Phoenix when it ends
        --host    Patroni leader to query over ssh (default m920s); read-only queries

Exit code 1 when something is in one system and not the other.
"""
import argparse
import datetime
import json
import re
import subprocess
import sys

COUNT_ONLY = {"litellm", "gateway-cached"}
END_TOLERANCE_SECONDS = 1.0

LUNARY_SQL = """
select coalesce(json_agg(x), '[]') from (
  select r.id::text as id,
         case when p.name = 'Claude Code' and r.type = 'agent' and r.name = 'claude-code' then 'turn'
              when p.name = 'Claude Code' and r.type = 'agent' then 'subagent'
              when p.name = 'Claude Code' then r.type
              when r.type = 'agent' then 'gateway'
              else 'litellm' end as kind,
         to_char(r.created_at at time zone 'UTC', 'YYYY-MM-DD') as day,
         case when p.name = 'Claude Code' then 'claude-code' else 'gateway' end as sender,
         r.ended_at as "end"
  from run r join project p on p.id = r.project_id
  where r.type in ('agent', 'llm', 'tool')
    and r.created_at >= '{since}' and r.created_at < now() - interval '{settle} minutes'
) x;
"""

PHOENIX_SQL = """
select coalesce(json_agg(x), '[]') from (
  select case when s.span_kind = 'AGENT' and s.name <> 'subagent' then t.trace_id else s.span_id end as id,
         case when p.name = 'claude-code' and s.span_kind = 'AGENT' and s.name = 'claude-code' then 'turn'
              when p.name = 'claude-code' and s.span_kind = 'AGENT' then 'subagent'
              when p.name = 'claude-code' and s.span_kind = 'LLM' then 'llm'
              when p.name = 'claude-code' and s.span_kind = 'TOOL' then 'tool'
              when p.name = 'litellm' and s.span_kind = 'AGENT' and (s.attributes #>> '{{metadata,cached}}') is not null then 'gateway-cached'
              when p.name = 'litellm' and s.span_kind = 'AGENT' then 'gateway'
              when p.name = 'litellm' and s.name = 'litellm_request' then 'litellm' end as kind,
         to_char(s.start_time at time zone 'UTC', 'YYYY-MM-DD') as day,
         case when p.name = 'claude-code' then 'claude-code' else 'gateway' end as sender,
         s.end_time as "end"
  from spans s join traces t on t.id = s.trace_rowid join projects p on p.id = t.project_rowid
  where p.name in ('claude-code', 'litellm')
    and s.start_time >= '{since}' and s.start_time < now() - interval '{settle} minutes'
) x where kind is not null;
"""


def lunary_id(run_id, kind):
    """The Phoenix id that corresponds to a Lunary run id of this kind."""
    h = run_id.replace("-", "").lower()
    return h if kind in ("turn", "gateway") else h[:16]


def _seconds(iso):
    if not iso:
        return None
    dt = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def compare(lunary, phoenix):
    """Rows are {"id", "kind", "day", "sender", "end"}; ids already in Phoenix form.

    Returns per-day counts and, for kinds with shared ids, what is missing on either
    side. A turn present in both whose end time differs is reported separately: Phoenix
    keeps the first copy of a span, Lunary the last (a known difference, not a miss).
    """
    by_day = {}

    def count(r, side):
        by_day.setdefault(r["day"], {}).setdefault(r["sender"], {}).setdefault(r["kind"], [0, 0])[side] += 1

    for r in lunary:
        count(r, 0)
    for r in phoenix:
        count(r, 1)

    def keyed(rows):
        return {(r["kind"], r["id"]): r for r in rows if r["kind"] not in COUNT_ONLY}

    lun, pho = keyed(lunary), keyed(phoenix)

    def brief(r):
        return {k: r[k] for k in ("id", "kind", "day", "sender")}

    changed = []
    for key in sorted(lun.keys() & pho.keys()):
        if key[0] != "turn":
            continue
        a, b = _seconds(lun[key].get("end")), _seconds(pho[key].get("end"))
        if a is not None and b is not None and abs(a - b) > END_TOLERANCE_SECONDS:
            changed.append(brief(lun[key]))
    return {
        "by_day": {d: by_day[d] for d in sorted(by_day)},
        "only_lunary": [brief(lun[k]) for k in sorted(lun.keys() - pho.keys())],
        "only_phoenix": [brief(pho[k]) for k in sorted(pho.keys() - lun.keys())],
        "changed_after_send": changed,
    }


def _query(host, db, sql):
    out = subprocess.run(["ssh", "-o", "ConnectTimeout=10", host, "sudo -u postgres psql -XAt -d %s" % db],
                         input=sql, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        sys.exit("query on %s/%s failed: %s" % (host, db, out.stderr.strip()[:300]))
    return json.loads(out.stdout)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", required=True)
    ap.add_argument("--settle", type=int, default=15)
    ap.add_argument("--host", default="m920s")
    args = ap.parse_args()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?", args.since):
        sys.exit("--since must look like 2026-12-26 or 2026-12-26T17:00 (UTC)")
    since = args.since.replace("T", " ") + "+00"

    lunary = _query(args.host, "lunary", LUNARY_SQL.format(since=since, settle=args.settle))
    for r in lunary:
        r["id"] = lunary_id(r["id"], r["kind"])
    phoenix = _query(args.host, "phoenix", PHOENIX_SQL.format(since=since, settle=args.settle))
    out = compare(lunary, phoenix)

    print("since %s UTC, ignoring the last %d minutes" % (args.since, args.settle))
    print("%-11s %-12s %-15s %8s %8s" % ("day", "sender", "kind", "lunary", "phoenix"))
    for day, senders in out["by_day"].items():
        for sender in sorted(senders):
            for kind in sorted(senders[sender]):
                a, b = senders[sender][kind]
                note = "" if a == b else ("   (count only)" if kind in COUNT_ONLY else "   <-- differs")
                print("%-11s %-12s %-15s %8d %8d%s" % (day, sender, kind, a, b, note))
    for title, key in (("In Lunary, not in Phoenix", "only_lunary"), ("In Phoenix, not in Lunary", "only_phoenix"),
                       ("Turns whose end changed after they were sent (known difference)", "changed_after_send")):
        rows = out[key]
        print("\n%s: %d" % (title, len(rows)))
        for r in rows[:20]:
            print("  %s %-8s %s %s" % (r["day"], r["kind"], r["sender"], r["id"]))
        if len(rows) > 20:
            print("  ... and %d more" % (len(rows) - 20))
    sys.exit(1 if out["only_lunary"] or out["only_phoenix"] else 0)


if __name__ == "__main__":
    main()
