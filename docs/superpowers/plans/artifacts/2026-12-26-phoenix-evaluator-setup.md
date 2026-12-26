# Phoenix evaluator setup (plan task 1)

Established 2026-12-26 against Phoenix 23.3.0 by reading its GraphQL schema and running
probes on a throwaway dataset (`eval-probe`, deleted afterwards).

| Name | Value |
|---|---|
| `PROVIDER_ID` | `R2VuZXJhdGl2ZU1vZGVsQ3VzdG9tUHJvdmlkZXI6MQ==`: custom provider `litellm`, OpenAI SDK, base URL `http://litellm.default.svc.cluster.local:4000/v1`, API type `CHAT_COMPLETIONS`, chat model `groq-llama` |
| `RELEVANCE_TEMPLATE` | gallery template `retrieval_relevance` (inputs `input`, `context`; labels `relevant` = 1.0, `irrelevant` = 0.0; default mapping `context: output.documents[*].content`) |
| `CODE_SANDBOX` | not needed: Phoenix's built-in evaluator `contains` (inputs `text`, `words`, `require_all`, `case_sensitive`) does the top-5 check with no sandbox. In-process sandbox configs exist if code is wanted later: `default-monty-python`, `default-wasm-python`, `default-deno-typescript` |
| `SERVER_SCORES_CLIENT_RUNS` | **no**. Runs recorded through the REST API get no annotations by themselves, even with an evaluator attached to the dataset |

## How scoring is done instead

Phoenix still runs the evaluators; the runner asks for it:

1. Record the experiment and its runs: `POST /v1/datasets/<id>/experiments`, then
   `POST /v1/experiments/<id>/runs` per example.
2. For each run, call the GraphQL mutation `previewEvaluator` with the evaluator and a
   subject whose `context` is `{input, output, reference, metadata}`:
   - built-in check: `evaluator: {builtInEvaluatorId: <id of contains>}`, mapping
     `text: output.top5`, `words: reference.expected`;
   - judge: `evaluator: {inlineLlmEvaluator: ...}` built from the gallery template, with
     `modelProvider: OPENAI`, `modelName: groq-llama`, `customProviderId: PROVIDER_ID`.
3. Record each result: `POST /v1/experiment_evaluations` with the run id, name, label,
   score and explanation.

Checked: `contains` returned true/1.0 and false/0.0 on the two probe runs; the judge
returned `relevant`/1.0 and `irrelevant`/0.0 with explanations on a made-up pair.

## Traps

- An LLM evaluator's prompt must carry a tool definition ("Evaluator prompts require
  tools"): one function with `label` (enum of the labels) and `explanation`, tool choice
  `oneOrMore`.
- Groq rejects `strict: null` in a tool definition; set `strict` to `false` explicitly.
- `groq-llama` spends completion tokens on reasoning first: with a small `maxTokens` the
  answer comes back empty. 600 worked.
- `previewEvaluator` with only `datasetEvaluatorId` is treated as a decision evaluator
  and fails for a built-in one; name the evaluator under `evaluator` instead.
- The Phoenix image has no shell: run scripts in the pod with `python -c "$(cat file)"`.
- The judge's LiteLLM key (`phoenix-judge`, Doppler `PHOENIX_JUDGE_LITELLM_KEY`) is limited
  to `groq-llama` and 0.50 per day.
