#!/usr/bin/env python3
"""Measure the cluster index: run a fixed set of questions through `search` and let
Phoenix's built-in evaluators score the results.

The questions file is PRIVATE (it describes the cluster) and lives outside this repository:

  {"questions": [{"id": "...", "question": "...", "category": "purpose|dependency|exposure|where-is|naming",
                  "expected_any": ["Kind/namespace/name", ...], "expected_all": [...]}]}

A question is a hit when every `expected_all` ref and at least one `expected_any` ref (when
given) is within the first five results. A question whose expected resources no longer
exist is reported as stale, not as a miss.

Each run becomes a Phoenix experiment on dataset `cluster-index-questions`. Phoenix does
not score runs recorded from outside by itself, so this script asks Phoenix to run its
evaluators (mutation `previewEvaluator`) and records the scores on the runs:

  expected_in_top5     Phoenix's built-in `contains` evaluator
  retrieval_relevance  Phoenix's gallery template, judged by groq-llama through LiteLLM
  reciprocal_rank      computed here (1 / rank of the first expected resource)

usage: cluster-index-eval.py --questions PATH --name EXPERIMENT [--limit 8] [--dry-run]
Standard library only. Reads the Phoenix key from Doppler and the index token from the cluster.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

CATEGORIES = ("purpose", "dependency", "exposure", "where-is", "naming")
# The name part may itself contain slashes (an NFS export is Endpoint/<server>:/<path>).
REF = re.compile(r"^[A-Z][A-Za-z]+(/[^/\s]+)(/\S+)?$")
PHOENIX = os.environ.get("PHOENIX_URL", "https://phoenix.el-jefe.me")
INDEX = os.environ.get("CLUSTER_INDEX_URL", "http://192.168.50.60:8013/mcp")
DATASET = "cluster-index-questions"
PROVIDER_ID = "R2VuZXJhdGl2ZU1vZGVsQ3VzdG9tUHJvdmlkZXI6MQ=="   # custom provider `litellm` (see the setup artifact)
JUDGE_MODEL = "groq-llama"
DOC_CHARS = 1200       # per result, as shown to the judge


# -- pure functions (tested) -----------------------------------------------------
def _credential_findings(text):
    """What the purposes helper's credential shapes find in a text (labels only, never the match).
    Questions are stored in Phoenix and sent to the judge, so they get the same check."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("cluster_index_purposes", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cluster-index-purposes.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [label for label, hit in mod.SHAPES if hit(text)]


def top5_text(refs):
    """The first results as one string for Phoenix's `contains`. Each ref is bracketed, so
    Deployment/default/litellm is not found inside Deployment/default/litellm-valkey."""
    return "".join("[%s]" % r for r in refs)


def words_text(refs):
    return ",".join("[%s]" % r for r in refs)


def load_questions(path):
    qs = json.load(open(path))["questions"]
    seen = set()
    for q in qs:
        if q.get("category") not in CATEGORIES:
            raise ValueError("%s: unknown category %r" % (q.get("id"), q.get("category")))
        refs = list(q.get("expected_any") or []) + list(q.get("expected_all") or [])
        if not refs:
            raise ValueError("%s: no expected resources" % q.get("id"))
        for r in refs:
            if not REF.match(r):
                raise ValueError("%s: %r is not a resource ref (Kind/namespace/name)" % (q.get("id"), r))
        if not q.get("id") or q["id"] in seen or not q.get("question"):
            raise ValueError("question ids must be present and unique, with a question: %r" % q.get("id"))
        found = _credential_findings("%s %s" % (q["id"], q["question"]))
        if found:
            raise ValueError("question %d: %s" % (len(seen) + 1, "; ".join("contains %s" % f for f in found)))
        seen.add(q["id"])
    return qs


def parse_results(text):
    """[(ref, description)] from the text the `search` tool returns."""
    out, ref, lines = [], None, []
    for line in text.splitlines():
        m = re.fullmatch(r"\[([A-Z][A-Za-z]+/[^\]]+)\]", line.strip())
        if m:
            if ref:
                out.append((ref, "\n".join(lines).strip()))
            ref, lines = m.group(1), []
        elif ref is not None:
            lines.append(line)
    if ref:
        out.append((ref, "\n".join(lines).strip()))
    return out


def score(expected_any, expected_all, returned_refs, known_refs, k=5):
    expected = list(expected_all) + list(expected_any)
    if any(r not in known_refs for r in expected_all) or (expected_any and not any(r in known_refs for r in expected_any)):
        return {"status": "stale", "rank": None}
    ranks = [returned_refs.index(r) + 1 for r in expected if r in returned_refs]
    top = returned_refs[:k]
    hit = all(r in top for r in expected_all) and (not expected_any or any(r in top for r in expected_any))
    return {"status": "hit" if hit else "miss", "rank": min(ranks) if ranks else None}


def summarize(rows):
    """Stale questions and questions that could not be asked (status error) are counted apart
    and left out of every rate."""
    def part(rs):
        live = [r for r in rs if r["status"] in ("hit", "miss")]
        judged = [r["judge"] for r in live if r.get("judge") is not None]
        return {
            "questions": len(rs), "stale": sum(r["status"] == "stale" for r in rs), "errors": sum(r["status"] == "error" for r in rs),
            "hit_at_5": (sum(r["status"] == "hit" for r in live) / len(live)) if live else None,
            "mean_reciprocal_rank": (sum(1.0 / r["rank"] if r["rank"] else 0.0 for r in live) / len(live)) if live else None,
            "judged": len(judged), "judge_relevant": (sum(judged) / len(judged)) if judged else None,
        }
    s = part(rows)
    s["by_category"] = {c: part([r for r in rows if r["category"] == c]) for c in sorted({r["category"] for r in rows})}
    return s


def run_questions(questions, exist, search, ph, exp, example_of, contains, judge, limit, log=print):
    """Ask every question and, when `ph` is given, record and score it in Phoenix.
    Returns (rows, problems). One question's failure never ends the run: a search that fails
    makes the question an error; a Phoenix or judge failure leaves that one score out (missing,
    never zero) and is listed in problems."""
    now = lambda: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    rows, problems = [], []
    for q in questions:
        any_, all_ = q.get("expected_any") or [], q.get("expected_all") or []
        row = {"id": q["id"], "category": q["category"], "status": "error", "rank": None, "judge": None}
        rows.append(row)
        t0 = now()
        try:
            results = search(q["question"], limit)
        except Exception as e:
            problems.append("%s: search failed (%s)" % (q["id"], str(e)[:120]))
            log("  %-28s error" % q["id"][:28])
            continue
        refs = [r for r, _ in results]
        sc = score(any_, all_, refs, exist)
        row.update(status=sc["status"], rank=sc["rank"])
        if ph and sc["status"] != "stale":
            try:
                out = {"top5": top5_text(refs[:5]), "refs": refs, "documents": [{"ref": r, "content": t[:DOC_CHARS]} for r, t in results[:5]]}
                run = ph.rest("POST", "/v1/experiments/%s/runs" % exp, {"dataset_example_id": example_of[q["id"]], "output": out, "repetition_number": 1,
                                                                     "start_time": t0, "end_time": now()})["data"]["id"]
                ctx = {"input": q["question"], "output": out, "reference": {"all": words_text(all_), "any": words_text(any_)}, "metadata": {}}
            except Exception as e:
                problems.append("%s: could not record the run (%s)" % (q["id"], str(e)[:120]))
                continue
            # Phoenix's built-in `contains`: every expected_all ref, and any one expected_any ref, in the top five.
            try:
                verdicts = []
                for key, require_all in (("all", True), ("any", False)):
                    if ctx["reference"][key]:
                        a, err = ph.preview({"builtInEvaluatorId": contains}, {"text": "output.top5", "words": "reference." + key}, {"require_all": require_all, "case_sensitive": True}, ctx)
                        if a is None:
                            raise RuntimeError(err)
                        verdicts.append(bool(a.get("score")))
                ok = bool(verdicts) and all(verdicts)
                ph.record(run, "expected_in_top5", "CODE", label="true" if ok else "false", score=1.0 if ok else 0.0)
                if ok != (sc["status"] == "hit"):
                    problems.append("%s: Phoenix's top-5 check (%s) and the local one (%s) disagree; the table uses the local one" % (q["id"], ok, sc["status"]))
            except Exception as e:
                problems.append("%s: top-5 check not recorded in Phoenix (%s)" % (q["id"], str(e)[:120]))
            try:
                ph.record(run, "reciprocal_rank", "CODE", score=(1.0 / sc["rank"]) if sc["rank"] else 0.0)
                a, err = ph.preview(judge, {"input": "input", "context": "output.documents[*].content"}, {}, ctx)
                if a is None:
                    raise RuntimeError(err)
                row["judge"] = a.get("score")
                ph.record(run, "retrieval_relevance", "LLM", label=a.get("label"), score=a.get("score"), explanation=a.get("explanation"))
            except Exception as e:
                problems.append("%s: no judge score (%s)" % (q["id"], str(e)[:120]))
        log("  %-28s %-5s rank %-4s judge %s" % (q["id"][:28], sc["status"], sc["rank"], row["judge"]))
    return rows, problems


# -- talking to the index and to Phoenix ------------------------------------------
def retry(fn, tries=4, wait=3):
    """Call fn; repeat on a gateway error or a dropped connection (Phoenix restarting). Other errors pass through."""
    for i in range(tries):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code not in (502, 503, 504) or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == tries - 1:
                raise
        time.sleep(wait)


def _sh(*a):
    return subprocess.run(a, capture_output=True, text=True, check=True).stdout


def index_token():
    return base64.b64decode(json.loads(_sh("kubectl", "-n", "cluster-index", "get", "secret", "cluster-index-mcp", "-o", "json"))["data"]["token"]).decode().strip()


def index_search(token, question, limit):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": {"query": question, "limit": limit}}}
    req = urllib.request.Request(INDEX, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=60) as r:
        res = json.load(r)["result"]
    if res.get("isError"):
        raise RuntimeError(res["content"][0]["text"][:200])
    return parse_results(res["content"][0]["text"])


def known(refs):
    """Which of these refs exist in the index right now (asked inside the server pod)."""
    code = ("import json,sys\nfrom clusterindex import search\nrefs=json.load(sys.stdin)\n"
            "ids={r: search.store.point_id(*search.parse_ref(r)) if not isinstance(search.parse_ref(r), str) else search.parse_ref(r) for r in refs}\n"
            "have=search._get(list(ids.values()))\nprint(json.dumps([r for r,i in ids.items() if i in have]))\n")
    out = subprocess.run(["kubectl", "-n", "cluster-index", "exec", "-i", "deploy/server", "--", "python", "-c",
                          "import sys; exec(sys.argv[1])", code], input=json.dumps(sorted(refs)), capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("could not ask the index which resources exist: %s" % out.stderr.strip()[-300:])
    return set(json.loads(out.stdout.strip().splitlines()[-1]))


class Phoenix:
    def __init__(self):
        key = _sh("doppler", "secrets", "get", "PHOENIX_CLAUDE_CODE_API_KEY", "-p", "portfolio", "-c", "prd", "--plain").strip()
        self.h = {"Content-Type": "application/json", "Authorization": "Bearer " + key}

    def gql(self, q, v=None):
        req = urllib.request.Request(PHOENIX + "/graphql", data=json.dumps({"query": q, "variables": v or {}}).encode(), headers=self.h)
        def go():
            with urllib.request.urlopen(req, timeout=240) as r:
                return json.load(r)
        d = retry(go)
        if d.get("errors"):
            raise RuntimeError("Phoenix: %s" % json.dumps(d["errors"])[:400])
        return d["data"]

    def rest(self, method, path, body=None):
        req = urllib.request.Request(PHOENIX + path, data=json.dumps(body).encode() if body is not None else None, headers=self.h, method=method)
        def go():
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        return retry(go)

    def dataset(self, questions):
        """Create the dataset on first use; add examples for questions it does not have yet."""
        found = [e["node"] for e in self.gql("{ datasets(first: 100) { edges { node { id name } } } }")["datasets"]["edges"] if e["node"]["name"] == DATASET]
        if found:
            ds = found[0]["id"]
        else:
            ds = self.gql("mutation($i: CreateDatasetInput!) { createDataset(input: $i) { dataset { id } } }",
                          {"i": {"name": DATASET, "description": "Questions for measuring the cluster index"}})["createDataset"]["dataset"]["id"]
        have = self._examples(ds)
        new = [q for q in questions if q["id"] not in have]
        if new:
            self.gql("mutation($i: AddExamplesToDatasetInput!) { addExamplesToDataset(input: $i) { dataset { id } } }", {"i": {"datasetId": ds, "examples": [
                {"input": {"id": q["id"], "question": q["question"], "category": q["category"]},
                 "output": {"expected_any": q.get("expected_any") or [], "expected_all": q.get("expected_all") or []}, "metadata": {}} for q in new]}})
            have = self._examples(ds)
        return ds, have

    def _examples(self, ds):
        """{question id: example id}. A dataset with no examples yet answers 404."""
        try:
            rows = self.rest("GET", "/v1/datasets/%s/examples" % ds)["data"]["examples"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            rows = []
        return {e["input"].get("id"): e["id"] for e in rows}

    def evaluators(self):
        contains = [e["id"] for e in self.gql("{ builtInEvaluators { id name } }")["builtInEvaluators"] if e["name"] == "contains"][0]
        t = [c for c in self.gql("{ evaluatorGalleryConfigs { name optimizationDirection choices messages { role content { ... on TextContentPart { text { text } } } } } }")["evaluatorGalleryConfigs"]
             if c["name"] == "retrieval_relevance"][0]
        judge = {"inlineLlmEvaluator": {"name": "retrieval_relevance", "promptVersion": {
            "templateFormat": "MUSTACHE",
            "template": {"messages": [{"role": m["role"], "content": [{"text": {"text": p["text"]["text"]}} for p in m["content"]]} for m in t["messages"]]},
            "invocationParameters": {"openai": {"temperature": 0, "maxTokens": 600}},
            # An evaluator prompt must carry a tool; Groq rejects `strict: null`.
            "tools": {"tools": [{"function": {"name": "retrieval_relevance", "description": "Record the judgment.", "strict": False, "parameters": {
                "type": "object", "properties": {"label": {"type": "string", "enum": list(t["choices"].keys())}, "explanation": {"type": "string"}},
                "required": ["explanation", "label"]}}}], "toolChoice": {"oneOrMore": True}},
            "modelProvider": "OPENAI", "modelName": JUDGE_MODEL, "customProviderId": PROVIDER_ID},
            "outputConfigs": [{"categorical": {"name": "retrieval_relevance", "optimizationDirection": t["optimizationDirection"],
                                               "values": [{"label": k, "score": float(v)} for k, v in t["choices"].items()]}}]}}
        return contains, judge

    def preview(self, evaluator, mapping, literal, context):
        q = "mutation($i: EvaluatorPreviewInput!) { previewEvaluator(input: $i) { results { error results { status error annotation { label score explanation } } } } }"
        r = self.gql(q, {"i": {"evaluator": evaluator, "inputMapping": {"literalMapping": literal, "pathMapping": mapping}, "subjects": [{"key": "run", "context": context}]}})
        res = r["previewEvaluator"]["results"][0]
        one = (res.get("results") or [{}])[0]
        if res.get("error") or one.get("error") or not one.get("annotation"):
            return None, (res.get("error") or one.get("error") or "no annotation")[:200]
        return one["annotation"], None

    def record(self, run_id, name, kind, label=None, score=None, explanation=None):
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        self.rest("POST", "/v1/experiment_evaluations", {"experiment_run_id": run_id, "name": name, "annotator_kind": kind, "start_time": now, "end_time": now,
                                                        "result": {"label": label, "score": score, "explanation": explanation}})


def table(name, s):
    pct = lambda v: "  n/a" if v is None else "%4.0f%%" % (100 * v)
    lines = ["### %s (%s UTC)" % (name, time.strftime("%Y-%m-%d %H:%M", time.gmtime())), "",
             "| Category | Questions | Stale | Errors | Hit at 5 | Mean reciprocal rank | Judged relevant |", "|---|---|---|---|---|---|---|"]
    for label, p in [("all", s)] + sorted(s["by_category"].items()):
        mrr = "n/a" if p["mean_reciprocal_rank"] is None else "%.2f" % p["mean_reciprocal_rank"]
        lines.append("| %s | %d | %d | %d | %s | %s | %s (%d judged) |" % (label, p["questions"], p["stale"], p["errors"], pct(p["hit_at_5"]), mrr, pct(p["judge_relevant"]), p["judged"]))
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--questions", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true", help="search and score here; record nothing in Phoenix, call no judge")
    args = ap.parse_args()
    questions = load_questions(args.questions)
    exist = known({r for q in questions for r in (q.get("expected_any") or []) + (q.get("expected_all") or [])})
    token = index_token()
    ph = None if args.dry_run else Phoenix()
    if ph:
        ds, example_of = ph.dataset(questions)
        contains, judge = ph.evaluators()
        exp = ph.rest("POST", "/v1/datasets/%s/experiments" % ds, {"name": args.name, "description": "search limit %d" % args.limit, "metadata": {"limit": args.limit}})["data"]["id"]
    if not ph:
        exp = example_of = contains = judge = None
    rows, problems = run_questions(questions, exist, lambda question, limit: index_search(token, question, limit),
                                   ph, exp, example_of, contains, judge, args.limit)
    s = summarize(rows)
    text = table(args.name + (" (dry run)" if args.dry_run else ""), s)
    print("\n" + text)
    if problems:
        print("%d problem(s); a score that could not be made is missing, not zero:\n  %s" % (len(problems), "\n  ".join(problems)))
    errors = [r["id"] for r in rows if r["status"] == "error"]
    if errors:
        print("questions that could not be asked (left out of the rates):", ", ".join(errors))
    missed = [r["id"] for r in rows if r["status"] == "miss"]
    stale = [r["id"] for r in rows if r["status"] == "stale"]
    if stale:
        print("stale questions (expected resource no longer exists):", ", ".join(stale))
    if not args.dry_run:
        with open(os.path.join(os.path.dirname(os.path.abspath(args.questions)), "results.md"), "a") as f:
            f.write("\n" + text + ("\nMissed: %s\n" % ", ".join(missed) if missed else "\nMissed: none\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
