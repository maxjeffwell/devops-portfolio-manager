# Cluster index: measuring and improving search

The cluster index (`k8s/cluster-index`) is measured with a fixed set of questions, scored
in Phoenix. The questions, the purpose statements and the results describe the cluster
and are kept in the private repository `k3s-cluster-config`, folder `cluster-index/`.
Nothing from them belongs in this repository.

## Run an evaluation

```bash
scripts/cluster-index-eval.py --questions <private>/cluster-index/questions.json --name <label>-<date>
```

- Each run is an experiment on the Phoenix dataset `cluster-index-questions`; compare runs there.
- A table is printed and appended to `results.md` beside the questions file.
- `--dry-run` searches and scores locally, records nothing and calls no judge.
- Scores: `expected_in_top5` (Phoenix's built-in `contains`), `reciprocal_rank`, and
  `retrieval_relevance` (Phoenix's template, judged by `groq-llama` through LiteLLM).
- The judge is lenient: it says "relevant" for results that are on topic. The top-5 check is
  the strict number. A judge call that fails is counted as missing, not as zero.
- A question that cannot be asked, or a score Phoenix cannot make, is listed under problems and
  left out; the run always finishes and prints its table.
- The printed table uses the runner's own top-5 check. Phoenix's `contains` verdict is recorded
  beside it; a disagreement is listed under problems.
- A question whose expected resource no longer exists is reported as stale: fix the question.

## Add or change a question

Edit `questions.json`: `id`, `question`, `category` (`purpose`, `dependency`, `exposure`,
`where-is`, `naming`), and `expected_any` and/or `expected_all` as `Kind/namespace/name`.
New ids are added to the Phoenix dataset on the next run. A changed question keeps its old
example in Phoenix; give it a new id instead.

## Add or correct a purpose statement

A statement says in plain words what an application is for, the everyday names for it and
what depends on it. Everything the application manages inherits it. Keys:
`Application/argocd/<name>`, `Namespace/<name>` (for resources no application manages), or
one resource (`StatefulSet/monitoring/<name>`) when it needs words of its own.

```bash
scripts/cluster-index-purposes.py check --file <private>/cluster-index/purposes.json
scripts/cluster-index-purposes.py stamp --file <private>/cluster-index/purposes.json
scripts/cluster-index-purposes.py apply --file <private>/cluster-index/purposes.json
```

- `check` refuses a URL with a password, long hex or encoded strings, and any value equal to a
  stored secret. A short password that is not in Doppler would pass: do not write credentials in.
- `stamp` records, for statements not stamped yet, which parts each application has now. A
  statement whose application has changed since is listed as stale and left alone: reread it,
  correct it if needed, then stamp it with `--ref Application/argocd/<name>` (`--all` for every one).
- `apply` writes ConfigMap `cluster-index/cluster-index-purposes`. The next indexer run (every
  15 minutes) rewrites the affected resources; a full rewrite takes about nine minutes.
- When a new application is deployed, add its statement, then stamp and apply.

## Read coverage

The `index_status` tool (or `search.status()` in the server pod) shows under `purposes`: the
date written, how many applications are covered, which are uncovered, and which are stale.

## Live judging

Project `claude-code` in Phoenix has the evaluator `cluster_index_relevance`. It judges every
`mcp__cluster-index__search` and `mcp__cluster-index__recall` span with the same template.

## Cost

The judge uses the LiteLLM key `phoenix-judge` (Doppler `PHOENIX_JUDGE_LITELLM_KEY`), limited
to `groq-llama` and 0.50 per day. One evaluation run is one judge call per question.

Setup details and traps: `docs/superpowers/plans/artifacts/2026-12-26-phoenix-evaluator-setup.md`.
